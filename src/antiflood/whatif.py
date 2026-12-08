"""Deterministic what-if runs branched from one completed interval of a saved or running simulation.

    python -m antiflood.whatif <run_id>_<frame> --horizon 120 --policy continue_current --rain-scale 1.2

A branch reads only the snapshot frame (depth and the rainfall of its interval), so it never sees rainfall the
original stream has not delivered. It runs the existing WCA2D Zero-flow Block Skipping engine in its own
SimulationSession and writes a normal saved run (kind "what_if") that the map, region statistics and analysis
tools read unchanged. Results are keyed by their inputs, so the same request returns the stored result.
"""

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import shutil
from threading import BoundedSemaphore, Lock, get_native_id
from time import monotonic, perf_counter, time

import numpy as np

from . import analysis, drainage, history, regions
from .data import CELL_M, INTERVAL, ROOT, SEOUL_CRS, TERRAIN_VERSION, terrain_current, RainInterval, dataset_dir, load_grid, parse_utc, utc
from .frame_records import publish_frame
from .simulation import BLOCK_CELLS, NativeEngine, SimulationSession
from .stream import FLOOD_DEPTH_M
from .tiles import TileGrid

LOG = logging.getLogger("antiflood.whatif")
POLICIES = ("no_rain", "continue_current")
MAX_HORIZON_MINUTES = int(os.getenv("ANTIFLOOD_WHATIF_MAX_MINUTES", "180"))
RAIN_SCALE_RANGE = (0.0, 3.0)
FORMAT = 3
CELL_KM2 = CELL_M * CELL_M / 1e6
# Perturbed twins run with every baseline; the perturbation is the size of the snapshot's float32 rounding. Single
# twins changed the Seoul flooded area by up to 0.0117 km2 at two wet snapshots (8 seeds each), so the noise is twice
# the largest change of three twins, which covered all sixteen (docs/results/whatif-sensitivity/).
TWIN_SEEDS = (1, 2, 3)
TWIN_PERTURBATION = 2.0 ** -24
NOISE_FACTOR = 2.0
# Depth changes below the kernel's flow threshold (1 mm) are not reported as effects.
DEPTH_NOISE_FLOOR_M = 0.001


class WhatIfError(ValueError):
    """A request the executor refuses; the message can be shown as is."""


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class WhatIfRequest:
    snapshot_id: str
    horizon_minutes: int
    rainfall_policy: str
    rain_scale: float = 1.0
    drainage_scale: float = 1.0

    def normalized(self):
        """Validated copy; without rain the rain scale has no effect and is stored as 1 so equal runs share a key."""
        if not history.RUN_ID.fullmatch(self.snapshot_id[:32]) or not self.snapshot_id[33:].isdigit() \
                or self.snapshot_id[32:33] != "_":
            raise WhatIfError("snapshot_id must be a saved frame ID (<run_id>_<frame>).")
        if self.rainfall_policy not in POLICIES:
            raise WhatIfError(f"rainfall_policy must be one of {', '.join(POLICIES)}.")
        minutes = int(self.horizon_minutes)
        if minutes != self.horizon_minutes or minutes % 10 or not 10 <= minutes <= MAX_HORIZON_MINUTES:
            raise WhatIfError(f"horizon_minutes must be a multiple of 10 between 10 and {MAX_HORIZON_MINUTES}.")
        rain = float(self.rain_scale)
        if not np.isfinite(rain) or not RAIN_SCALE_RANGE[0] <= rain <= RAIN_SCALE_RANGE[1]:
            raise WhatIfError(f"rain_scale must be between {RAIN_SCALE_RANGE[0]:g} and {RAIN_SCALE_RANGE[1]:g}.")
        drain = float(self.drainage_scale)
        if not np.isfinite(drain) or not 0 < drain <= 1:
            raise WhatIfError("drainage_scale must be greater than 0 and at most 1 (the facility estimate is an upper bound).")
        if self.rainfall_policy == "no_rain":
            rain = 1.0
        return WhatIfRequest(self.snapshot_id, minutes, self.rainfall_policy, round(rain, 4), round(drain, 4))

    def baseline(self):
        """Same snapshot, horizon and rainfall policy with the observed intensity and the current drainage."""
        return replace(self, rain_scale=1.0, drainage_scale=1.0)

    def is_baseline(self):
        return self == self.baseline()

    def key(self):
        return sha256(json.dumps({"format": FORMAT, **asdict(self)}, sort_keys=True).encode()).hexdigest()[:32]


def changed_variables(request, baseline):
    names = []
    if request.rain_scale != baseline.rain_scale:
        names.append("rain_scale")
    if request.drainage_scale != baseline.drainage_scale:
        names.append("drainage_scale")
    return names


def flooded_km2(depth, cells):
    return float(np.count_nonzero(depth[cells] >= FLOOD_DEPTH_M) * CELL_KM2) if cells.size else None


class WhatIfExecutor:
    """Runs branches one at a time (by default) with a small thread budget so the original stream keeps priority."""

    def __init__(self, frame_root, dataset, engine=None, *, threads=None, concurrent=None, save_every=None):
        self.frame_root = frame_root
        self.dataset = dataset
        self.engine = engine or NativeEngine()
        self.threads = threads or int(os.getenv("ANTIFLOOD_WHATIF_THREADS", "2"))
        self.save_every = save_every or int(os.getenv("ANTIFLOOD_WHATIF_SAVE_EVERY", "3"))
        self.slots = BoundedSemaphore(concurrent or int(os.getenv("ANTIFLOOD_WHATIF_CONCURRENT", "1")))
        self.grid_lock = Lock()
        self.grids = {}
        self.key_locks = {}

    # Inputs ------------------------------------------------------------------------------------------------------

    def snapshot(self, snapshot_id):
        """Metadata and depth of one completed interval. Nothing after it is read."""
        run_id, stem = snapshot_id.split("_")
        try:
            directory = history.run_directory(self.frame_root, run_id)
            info = history.read_metadata(directory)
            frame = history.read_frame(directory, stem)
        except (FileNotFoundError, ValueError) as exc:
            raise WhatIfError("The snapshot frame does not exist.") from exc
        if info.get("kind") == "what_if":
            raise WhatIfError("Branch from a frame of an original simulation, not from another what-if run.")
        if not terrain_current(info):
            raise WhatIfError("This run was computed with an earlier terrain version. Branch from a run computed with the current terrain.")
        depth = np.asarray(history.load_depth(directory, stem), dtype=np.float64)
        return directory, info, frame, depth

    def grid_for(self, info, directory, scale):
        """Grid and tiles of the source run with the facility drainage multiplied by `scale` (relative to that run)."""
        settings = analysis.run_settings(info)
        base_scale = float(settings.get("drainage_scale") or 1.0)
        key = json.dumps([settings["bounds"], settings["drain_mm_h"], settings["boundary"], settings["drainage"]])
        with self.grid_lock:
            cached = self.grids.get(key)
            if cached is None:
                grid = load_grid(self.dataset, bounds=tuple(settings["bounds"]), drain_mm_h=settings["drain_mm_h"],
                                 boundary=settings["boundary"], use_drain_raster=False,
                                 drainage=settings["drainage"], drainage_scale=1.0)
                cached = self.grids[key] = (grid, TileGrid(grid))
                while len(self.grids) > 2:
                    self.grids.pop(next(iter(self.grids)))
        base, tiles = cached
        if not np.array_equal(base.valid, np.load(directory / "valid.npy")):
            raise WhatIfError("The source run's grid no longer matches the prepared terrain.")
        effective = base_scale * scale
        if effective != 1 and base.drainage_source != "facility":
            raise WhatIfError("drainage_scale applies only to runs with facility-based drainage.")
        grid = base
        if effective != 1:
            # Same rule as load_grid: the facility cells inside Seoul are scaled, the assumed rate outside is not.
            facility = base.valid & (base.drain_class != drainage.ASSUMED)
            mm_h = np.where(facility, base.drain_mm_h * np.float32(effective), base.drain_mm_h).astype(base.drain_mm_h.dtype)
            grid = replace(base, drain=np.ascontiguousarray(mm_h, dtype=np.float64) / 3_600_000, drain_mm_h=mm_h,
                           drainage_scale=effective)
        if scale == 1 and (directory / "drainage.npz").is_file():
            with np.load(directory / "drainage.npz") as saved:
                if not np.array_equal(saved["rate"], grid.drain_mm_h):
                    raise WhatIfError("The source run's drainage differs from the prepared drainage capacity.")
        return grid, tiles, effective

    @staticmethod
    def rainfall(request, frame, gauge_count):
        """Rain of each future interval (mm per gauge). It is built from the snapshot interval only."""
        if request.rainfall_policy == "no_rain":
            return np.zeros(gauge_count)
        observed = np.asarray(frame["rain_interval_mm"], dtype=np.float64)
        if observed.shape != (gauge_count,):
            raise WhatIfError("The snapshot rainfall does not match the run's gauges.")
        return observed * request.rain_scale

    # Run ---------------------------------------------------------------------------------------------------------

    def path(self, request):
        return self.frame_root / request.key()

    def stored(self, request):
        path = self.path(request) / "whatif.json"
        if path.is_file():
            result = json.loads(path.read_text(encoding="utf-8"))
            info_path = self.path(request) / "run.json"
            # Earlier results stay on disk but are not served once their terrain version is outdated.
            if (result.get("format") == FORMAT and info_path.is_file()
                    and terrain_current(json.loads(info_path.read_text(encoding="utf-8")))):
                return {**result, "reused": True}
        return None

    def run(self, request, cancelled=lambda: False, progress=None):
        request = request.normalized()
        with self.grid_lock:
            key_lock = self.key_locks.setdefault(request.key(), Lock())
        with key_lock:
            stored = self.stored(request)
            if stored:
                return stored
            # Waiting runs queue for a slot; the number of slots bounds concurrent branches.
            while not self.slots.acquire(timeout=0.5):
                if cancelled():
                    raise Cancelled()
            try:
                return self._run(request, cancelled, progress)
            finally:
                self.slots.release()

    def branch(self, snapshot_id, drainage_scale=1.0):
        """A new SimulationSession holding the snapshot state; the source run is only read."""
        directory, info, frame, depth = self.snapshot(snapshot_id)
        grid, tiles, effective = self.grid_for(info, directory, drainage_scale)
        gauge_map = np.load(directory / "gauge_map.npy")
        session = SimulationSession(grid, tiles, self.engine, gauge_map, len(info["gauges"]), parse_utc(frame["time"]),
                                    self.threads, "optimized", int(info.get("block_cells") or BLOCK_CELLS))
        if depth.shape != grid.valid.shape:
            raise WhatIfError("The snapshot depth does not match the source grid.")
        session.depth[:] = np.where(grid.valid.ravel(), depth.ravel(), 0.0)
        session.maximum_depth[:] = session.depth
        # The CFL step of the first interval is bounded by the deepest cell, as after the snapshot's last step.
        session.budget[4] = session.depth.max()
        session.initial_m3 = float(session.depth.sum() * CELL_M ** 2)
        return session, {"directory": directory, "info": info, "frame": frame, "grid": grid,
                         "gauge_map": gauge_map, "effective_scale": effective}

    def _run(self, request, cancelled, progress):
        began = monotonic()
        session, source = self.branch(request.snapshot_id, request.drainage_scale)
        directory, info, frame, grid = source["directory"], source["info"], source["frame"], source["grid"]
        gauge_map, effective = source["gauge_map"], source["effective_scale"]
        gauge_count = len(info["gauges"])
        rain_mm = self.rainfall(request, frame, gauge_count)
        start = session.time
        intervals = request.horizon_minutes // 10
        seoul = regions.seoul_cells(grid.valid, grid.affine, SEOUL_CRS)
        cells = np.flatnonzero(seoul.ravel())
        initial = {"time": frame["time"], "flooded_area_km2": flooded_km2(session.depth, cells),
                   "max_depth_m": float(session.depth[cells].max()) if cells.size else None, "water_m3": session.initial_m3}

        out = self.path(request)
        if out.exists():
            shutil.rmtree(out)  # An unfinished earlier attempt with the same key; finished ones returned above.
        out.mkdir(parents=True)
        np.save(out / "valid.npy", grid.valid)
        np.save(out / "gauge_map.npy", gauge_map)
        np.savez_compressed(out / "drainage.npz", rate=grid.drain_mm_h, source=grid.drain_class,
                            scale=np.float32(effective))
        np.save(out / "block_map.npy", session.blocks.map(grid.valid.shape))
        self._lower_priority()

        quality = tuple(int(q) for q in frame.get("rain_quality") or [1] * gauge_count)
        series = []
        frame_ids = []
        calculation = 0.0
        index = 0
        for i in range(intervals):
            interval_start = start + i * INTERVAL
            session.set_rain(RainInterval(interval_start, interval_start + INTERVAL,
                                          interval_start + timedelta(minutes=9), rain_mm, (), quality))
            started = perf_counter()
            while not session.advance_step():
                if cancelled():
                    shutil.rmtree(out, ignore_errors=True)
                    raise Cancelled()
            latency = perf_counter() - started
            calculation += latency
            series.append({"time": utc(session.time), "minutes": (i + 1) * 10,
                           "flooded_area_km2": flooded_km2(session.depth, cells),
                           "max_depth_m": float(session.depth[cells].max()) if cells.size else None, "rain_max_mm": float(rain_mm.max())})
            if (i + 1) % self.save_every == 0 or i + 1 == intervals:
                saved, _ = publish_frame(out, grid.valid, session, index, latency, calculation, monotonic() - began,
                                         {"what_if": True, "seoul_max_depth_m": series[-1]["max_depth_m"]})
                frame_ids.append(saved["id"])
                index += 1
            else:
                session.verify()
            session.interval = None
            if progress:
                progress((i + 1) / intervals)

        water, error = session.verify()
        maximum = session.maximum_depth.reshape(grid.valid.shape).astype(np.float32)
        np.savez_compressed(out / "maximum.npz", depth=maximum)
        source_scenario = info.get("scenario") or {}
        metadata = {
            "kind": "what_if", "status": "completed", "mode": "optimized", "calculation": "zero_flow_block_skipping",
            "scenario": {"id": "what_if", "title": f"What-if from {source_scenario.get('title', 'saved run')}",
                         "start": frame["time"], "end": utc(session.time), "interval_count": intervals,
                         "rainfall_source": f"synthetic: {request.rainfall_policy}",
                         "rainfall_sha256": source_scenario.get("rainfall_sha256")},
            "settings": {**analysis.run_settings(info), "drainage_scale": effective},
            "drainage_scale": effective, "block_cells": session.blocks.size, "reference_id": None, "stream_id": None,
            "map": info["map"], "gauges": info["gauges"], "engine": info.get("engine", "CADDIES outflowWCA2Dv1"),
            "manning": session.manning, "threads_requested": self.threads, "save_every": self.save_every,
            "conditions": {"bounds": list(grid.wgs_bounds), "boundary": grid.boundary_mode, "threads": self.threads,
                           "input_sha256": request.key(), "terrain": TERRAIN_VERSION},
            "what_if": {**asdict(request), "source_run_id": directory.name},
            "calculation_seconds": calculation, "maximum_depth_m": float(maximum.max()),
        }
        history.write_json(out / "run.json", metadata)

        run = analysis.RunData(self.frame_root, self.dataset, out.name)
        try:
            districts = analysis.region_table(run, "district", len(run.frames) - 1, FLOOD_DEPTH_M)["rows"]
            peaks = analysis.region_table(run, "district", "event_maximum", FLOOD_DEPTH_M)["rows"]
            regional = [{"code": row["code"], "name": row["name"], "flooded_area_km2": row["flooded_area_m2"] / 1e6
                         if row["flooded_area_m2"] is not None else None, "flooded_share": row["flooded_share"],
                         "max_depth_m": peak["max_depth_m"],
                         "ever_flooded_area_km2": peak["flooded_area_m2"] / 1e6 if peak["flooded_area_m2"] is not None else None}
                        for row, peak in zip(districts, peaks) if row["cells"]]
        except (FileNotFoundError, analysis.AnalysisError) as exc:
            LOG.warning("Region statistics unavailable for what-if %s (%s)", out.name, exc)
            regional = []
        sensitivity = None
        if request.is_baseline() and cells.size and regional:
            district_ids = regions.run_index(run, "district").ravel()
            codes = {row["code"]: regions.catalog().get("district", row["code"])[0] for row in regional}
            sensitivity = self._sensitivity(request, session, [item["flooded_area_km2"] for item in series], rain_mm,
                                            quality, intervals, cells, district_ids, codes, cancelled)
        peak = max(series, key=lambda item: item["flooded_area_km2"]) if cells.size else None
        result = {
            "format": FORMAT, "id": out.name, "snapshot_id": request.snapshot_id, "source_run_id": directory.name,
            "parameters": asdict(request), "baseline": request.is_baseline(),
            "baseline_id": request.baseline().key(), "horizon_minutes": request.horizon_minutes,
            "start": frame["time"], "end": utc(session.time),
            "rainfall": {"policy": request.rainfall_policy, "rain_scale": request.rain_scale,
                         "gauge_mm_per_10min_max": float(rain_mm.max()),
                         "gauge_mm_per_10min_mean": float(rain_mm.mean()),
                         "basis": "none" if request.rainfall_policy == "no_rain"
                         else f"rainfall of the snapshot interval ({frame['time']}) repeated every 10 minutes"},
            "drainage": {"relative_scale": request.drainage_scale, "effective_scale": effective},
            "initial": initial, "series": series,
            "final": {"flooded_area_km2": series[-1]["flooded_area_km2"], "max_depth_m": series[-1]["max_depth_m"],
                      "water_m3": water},
            "peak": {"flooded_area_km2": peak["flooded_area_km2"] if peak else None, "time": peak["time"] if peak else None,
                     "max_depth_m": float(maximum[seoul].max()) if cells.size else None,
                     "ever_flooded_area_km2": flooded_km2(session.maximum_depth, cells)},
            "districts": regional,
            "sensitivity": sensitivity,
            "map": {"run_id": out.name, "frame_ids": frame_ids, "final_frame_id": frame_ids[-1],
                    "maximum_image": f"/api/runs/{out.name}/maximum.png"},
            "water_balance": {"initial_m3": session.initial_m3, "rain_m3": session.rain_m3,
                              "drain_m3": session.drain_m3, "boundary_outflow_m3": session.boundary_outflow_m3,
                              "final_m3": water, "error_m3": error},
            "runtime": {"wall_seconds": round(monotonic() - began, 3), "calculation_seconds": round(calculation, 3),
                        "steps": session.steps, "threads": self.threads, "intervals": intervals,
                        "finished_at": time()},
            "flood_threshold_m": FLOOD_DEPTH_M,
            "flood_scope": "seoul", "seoul_cells": int(cells.size), "water_balance_scope": "calculation_domain",
            "note": "Simulated with the approximate WCA2D model; not a forecast of real flooding.",
            "reused": False,
        }
        history.write_json(out / "whatif.json", result)
        return result

    def _sensitivity(self, request, session, areas, rain_mm, quality, intervals, cells, district_ids, codes, cancelled):
        """Spread of the outputs when the snapshot depth is perturbed by its own float32 rounding.

        The WCA2D update amplifies perturbations of 1e-9 m to centimetres at a few hundred cells within 30 minutes,
        so a scenario difference no larger than this spread is numerical noise, not an effect of the scenario."""
        def outputs(state, area_series):
            depth = state.depth
            flooded = depth >= FLOOD_DEPTH_M
            return {"final_flooded_area_km2": area_series[-1], "peak_flooded_area_km2": max(area_series),
                    "ever_flooded_area_km2": flooded_km2(state.maximum_depth, cells),
                    "max_depth_m": float(state.maximum_depth[cells].max()),
                    "districts": {code: float(np.count_nonzero(flooded & (district_ids == i)) * CELL_KM2)
                                  for code, i in codes.items()}}

        began = perf_counter()
        reference = outputs(session, areas)
        spread = {key: 0.0 for key in reference if key != "districts"}
        district_spread = 0.0
        for seed in TWIN_SEEDS:
            twin, _ = self.branch(request.snapshot_id, request.drainage_scale)
            wet = twin.depth > 0
            signs = np.random.default_rng(seed).choice((-1.0, 1.0), int(wet.sum()))
            twin.depth[wet] *= 1 + signs * TWIN_PERTURBATION
            twin.maximum_depth[:] = twin.depth
            twin.budget[4] = twin.depth.max()
            start = twin.time
            twin_areas = []
            for i in range(intervals):
                interval_start = start + i * INTERVAL
                twin.set_rain(RainInterval(interval_start, interval_start + INTERVAL,
                                           interval_start + timedelta(minutes=9), rain_mm, (), quality))
                while not twin.advance_step():
                    if cancelled():
                        raise Cancelled()
                twin.interval = None
                twin_areas.append(flooded_km2(twin.depth, cells))
            member = outputs(twin, twin_areas)
            for key in spread:
                spread[key] = max(spread[key], abs(member[key] - reference[key]))
            district_spread = max([district_spread] + [abs(member["districts"][c] - reference["districts"][c])
                                                       for c in codes])
        return {**spread, "district_flooded_area_km2": district_spread, "members": len(TWIN_SEEDS),
                "relative_perturbation": TWIN_PERTURBATION, "calculation_seconds": round(perf_counter() - began, 3),
                "noise_factor": NOISE_FACTOR,
                "method": "largest change of each output over twins whose snapshot depth was scaled by 1 +/- 2^-24 "
                          "per wet cell; a scenario difference counts as an effect when it exceeds noise_factor times "
                          "this change"}

    @staticmethod
    def _lower_priority():
        """Linux threads carry their own nice value; OpenMP workers started from this thread inherit it."""
        try:
            os.setpriority(os.PRIO_PROCESS, get_native_id(), 10)
        except (AttributeError, OSError):
            pass


def compare(baseline, scenario):
    """Deterministic differences of a what-if from its baseline (same snapshot, horizon and rainfall policy)."""
    keys = ("snapshot_id", "horizon_minutes")
    if any(baseline["parameters"][k] != scenario["parameters"][k] for k in keys) \
            or baseline["parameters"]["rainfall_policy"] != scenario["parameters"]["rainfall_policy"]:
        raise WhatIfError("Compare runs from the same snapshot, horizon and rainfall policy.")
    scope = baseline.get("flood_scope", "calculation_domain")
    if scope != scenario.get("flood_scope", "calculation_domain"):
        raise WhatIfError("Compare results with the same flood analysis area.")
    first = WhatIfRequest(**baseline["parameters"])
    second = WhatIfRequest(**scenario["parameters"])
    changed = changed_variables(second, first)

    sensitivity = baseline.get("sensitivity")

    def noise_of(key, floor):
        return max(NOISE_FACTOR * sensitivity[key], floor) if sensitivity else None

    def resolved(difference, noise):
        return abs(difference) > noise if difference is not None and noise is not None else None

    def delta(a, b, noise=None):
        difference = b - a if a is not None and b is not None else None
        return {"baseline": a, "scenario": b, "difference": difference,
                "relative": difference / a if a and difference is not None else None,
                "noise": noise, "resolved": resolved(difference, noise)}

    district_noise = noise_of("district_flooded_area_km2", CELL_KM2)

    series = [{"time": b["time"], "minutes": b["minutes"], "baseline_km2": b["flooded_area_km2"],
               "scenario_km2": s["flooded_area_km2"], "difference_km2": delta(b["flooded_area_km2"], s["flooded_area_km2"])["difference"]}
              for b, s in zip(baseline["series"], scenario["series"], strict=True)]
    by_code = {row["code"]: row for row in baseline["districts"]}
    districts = []
    for row in scenario["districts"]:
        base = by_code.get(row["code"])
        if base is None or row["flooded_area_km2"] is None or base["flooded_area_km2"] is None:
            continue
        difference = row["flooded_area_km2"] - base["flooded_area_km2"]
        districts.append({"code": row["code"], "name": row["name"], "baseline_km2": base["flooded_area_km2"],
                          "scenario_km2": row["flooded_area_km2"], "difference_km2": difference,
                          "resolved": resolved(difference, district_noise)})
    districts.sort(key=lambda row: -abs(row["difference_km2"]))
    return {
        "baseline_id": baseline["id"], "scenario_id": scenario["id"], "changed": changed, "flood_scope": scope,
        "attribution": "single_variable" if len(changed) == 1 else ("none" if not changed else "combined"),
        "attribution_note": None if len(changed) <= 1 else
        "Rain and drainage both changed, so the difference is their combined effect, not either one alone.",
        "final_flooded_area_km2": delta(baseline["final"]["flooded_area_km2"], scenario["final"]["flooded_area_km2"],
                                        noise_of("final_flooded_area_km2", CELL_KM2)),
        "peak_flooded_area_km2": delta(baseline["peak"]["flooded_area_km2"], scenario["peak"]["flooded_area_km2"],
                                       noise_of("peak_flooded_area_km2", CELL_KM2)),
        "ever_flooded_area_km2": delta(baseline["peak"]["ever_flooded_area_km2"], scenario["peak"]["ever_flooded_area_km2"],
                                       noise_of("ever_flooded_area_km2", CELL_KM2)),
        "max_depth_m": delta(baseline["peak"]["max_depth_m"], scenario["peak"]["max_depth_m"],
                             noise_of("max_depth_m", DEPTH_NOISE_FLOOR_M)),
        "final_water_m3": delta(baseline["final"]["water_m3"], scenario["final"]["water_m3"]),
        "series": series, "districts": districts[:8], "district_noise_km2": district_noise,
        "unresolved_districts": sum(1 for row in districts if row["resolved"] is False),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run one what-if branch from a saved frame")
    parser.add_argument("snapshot_id")
    parser.add_argument("--horizon", type=int, default=60)
    parser.add_argument("--policy", choices=POLICIES, default="continue_current")
    parser.add_argument("--rain-scale", type=float, default=1.0)
    parser.add_argument("--drainage-scale", type=float, default=1.0)
    parser.add_argument("--threads", type=int)
    args = parser.parse_args(argv)
    output = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve()
    executor = WhatIfExecutor(output / "frames", dataset_dir(), threads=args.threads)
    result = executor.run(WhatIfRequest(args.snapshot_id, args.horizon, args.policy, args.rain_scale,
                                        args.drainage_scale))
    print(json.dumps({k: result[k] for k in ("id", "parameters", "initial", "final", "peak", "runtime", "reused")},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
