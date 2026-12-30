"""Compare incremental regional analysis with two recomputing baselines on a saved SFINCS run, and record events.

    python scripts/sfincs-stream-analysis.py final_extreme [--sample 7] [--write-run]
    python scripts/sfincs-stream-analysis.py final_extreme --controls  # read only, JSON to stdout
    python scripts/sfincs-stream-analysis.py final_extreme --crossed  # file access, history and spatial reduction
    python scripts/sfincs-stream-analysis.py final_extreme --detail-cost  # lossy net-area control

All three methods answer the same questions for each interval i (definitions: antiflood.sfincs_v2.stream_analysis):
regional flooded area, 10-minute change, new and receded pixels, Jaccard, mean and max depth, 10/30/60-minute and
event rainfall, event max depth, and the standing queries.
- Baseline A (frames): keeps nothing; reads the stored frames it needs (i, i-1, i-3) and, for the event maximum,
  every frame 0..i.
- Baseline B (summary table): stores each frame's regional values once (the usual cache); per interval it reads the
  table rows it needs (all rows for event totals) plus frames i and i-1 for the pixel overlap.
- Optimized: folds frame i into the fixed-size FloodAnalysis state; reads frame i only.
Frames are read from frames.nc in every method, after one untimed pass over all frames so that every method sees
the same warm file cache; reading and computing are timed apart. Each frame read takes the two variables at that
time only. The timed span is the same for the optimized path and Baseline B: frame reads, regional statistics, the
interval's values, the standing-query decisions and the rounded per-region summary. Times exclude the static setup
shared by all (subgrid pixels, keys). Baseline A makes no event decisions.
Baseline A runs on --sample evenly spaced intervals only, because its cost grows with i.
"""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import time
import tracemalloc

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from antiflood import data as legacy  # noqa: E402
from antiflood.sfincs_v2.run import load_static, load_sumps, open_pixel_blocks, sorted_subpixels  # noqa: E402
from antiflood.sfincs_v2.stream_analysis import (PIXEL_M2, RAIN_EPS_MM, SHORT, WINDOW, FloodAnalysis, RegionKeys, Trigger,  # noqa: E402
                                                 QueryConfig, regional_stats, rounded, wet_pixels)

FIELDS = ("flooded_m2", "change_m2", "new_m2", "receded_m2", "jaccard", "mean_depth_m", "max_depth_m", "rain_mm",
          "rain_30min_mm", "rain_60min_mm", "event_rain_mm", "event_max_depth_m")


class Frames:
    def __init__(self, path, rows, cols, open_count):
        import netCDF4

        self.nc = netCDF4.Dataset(path)
        self.rows, self.cols, self.open_count = rows, cols, open_count
        self.frame_bytes = 2 * int(np.prod(self.nc["water_surface_elevation_m"].shape[1:])) * 4  # shape only, no read
        self.reads = 0
        self.bytes = 0
        self.read_s = 0.0

    def __len__(self):
        return len(self.nc["time"])

    def read(self, i):
        start = time.perf_counter()
        zs = self.nc["water_surface_elevation_m"][i].filled(np.nan)[self.rows, self.cols].astype(np.float64)
        fraction = self.nc["flooded_open_fraction"][i].filled(0)[self.rows, self.cols]
        self.reads += 1
        self.bytes += self.frame_bytes
        self.read_s += time.perf_counter() - start
        return zs, np.rint(fraction.astype(np.float64) * self.open_count).astype(np.int64)


def setup(run_dir):
    manifest = json.loads((run_dir / "run_manifest.json").read_text())
    static_dir = Path(manifest["static_model"])
    if not static_dir.is_dir():
        static_dir = legacy.dataset_dir() / "processed/sfincs_v2" / static_dir.name
    model, grid, mask = load_static(static_dir)
    import netCDF4

    with netCDF4.Dataset(run_dir / "frames.nc") as nc:
        first = nc["water_surface_elevation_m"][0].filled(np.nan)
    rows, cols = np.nonzero(np.isfinite(first))
    sorted_dep = sorted_subpixels(static_dir / "model", grid, rows, cols,
                                  open_pixel_blocks(static_dir, model, grid, rows, cols))
    open_count = np.isfinite(sorted_dep).sum(axis=1)
    keys = RegionKeys(grid, rows, cols, mask[rows, cols], load_sumps(static_dir, mask.shape), open_count,
                      legacy.read_gauge_points(legacy.dataset_dir()))
    tref = datetime.fromisoformat(manifest["tref"])
    event_start = datetime.fromisoformat(manifest["event_start"])
    gauges, times = [], []
    with (run_dir / "forcing.ndjson").open() as source:
        for i, row in enumerate(map(json.loads, source)):
            if (row["start_s"] != i * 600 or row["end_s"] != (i + 1) * 600
                    or datetime.fromisoformat(row["label"]) != tref + timedelta(seconds=row["start_s"])):
                raise ValueError(f"Rainfall timestamp mismatch at interval {i}")
            gauges.append(np.asarray(row["gauge_mm"]))
            times.append(tref + timedelta(seconds=row["end_s"]))
    if len(times) != manifest["intervals_completed"]:
        raise ValueError("Rainfall count differs from the run manifest")
    return keys, sorted_dep, open_count, rows, cols, gauges, times, event_start


def full_stats(frames, keys, sorted_dep, gauges, i):
    zs, wet = frames.read(i)
    return regional_stats(keys, zs, wet, sorted_dep, gauges[i])


def max_only(frames, keys, sorted_dep, i):
    zs, wet = frames.read(i)
    cells = keys.cells
    return keys.region_max(np.where(wet[cells] > 0, zs[cells] - sorted_dep[cells, 0], 0.0))


def overlap(keys, previous, current):
    """Four independent reductions as in the submission, also used by the historical baselines."""
    inter_cell = np.minimum(previous, current).astype(np.float64)
    union_cell = np.maximum(previous, current).astype(np.float64)
    inter = np.bincount(keys.key, weights=inter_cell, minlength=keys.size)
    union = np.bincount(keys.key, weights=union_cell, minlength=keys.size)
    new = np.bincount(keys.key, weights=current - inter_cell, minlength=keys.size)
    receded = np.bincount(keys.key, weights=previous - inter_cell, minlength=keys.size)
    return inter, union, new, receded


def assemble(keys, now, before, back, rain_rows, event_rain, event_max, i):
    """Same outputs as FloodAnalysis.add, from explicitly re-read inputs."""
    inter, union, new, receded = overlap(keys, before["wet"] if before else np.zeros_like(now["wet"]), now["wet"])
    filled = min(i + 1, WINDOW)
    rain_short = rain_rows[-SHORT:].sum(axis=0) if filled >= SHORT else None
    rain_long = rain_rows[-WINDOW:].sum(axis=0) if filled >= WINDOW else None
    return {
        "flooded_m2": now["flooded_m2"], "change_m2": now["flooded_m2"] - (before["flooded_m2"] if before else 0),
        "new_m2": new * PIXEL_M2, "receded_m2": receded * PIXEL_M2,
        "jaccard": np.divide(inter, union, out=np.ones(keys.size), where=union > 0),
        "mean_depth_m": now["mean_depth_m"], "max_depth_m": now["max_depth_m"], "rain_mm": now["rain_mm"],
        "rain_30min_mm": rain_short, "rain_60min_mm": rain_long, "event_rain_mm": event_rain,
        "event_max_depth_m": event_max,
        "_gain": now["flooded_m2"] - back["flooded_m2"] if back is not None else None,
        "_rain_prev": rain_long - rain_short if rain_long is not None else None,
        "_city": (float(inter.sum()), float(union.sum())),
    }


def baseline_a(frames, keys, sorted_dep, gauges, i):
    now = full_stats(frames, keys, sorted_dep, gauges, i)
    before = full_stats(frames, keys, sorted_dep, gauges, i - 1) if i >= 1 else None
    back = full_stats(frames, keys, sorted_dep, gauges, i - SHORT) if i >= SHORT else None
    event_max = now["max_depth_m"].copy()
    for k in range(i):
        event_max = np.maximum(event_max, max_only(frames, keys, sorted_dep, k))
    rain_rows = np.array([keys.rain_matrix @ g for g in gauges[max(0, i - WINDOW + 1): i + 1]])
    event_rain = sum(keys.rain_matrix @ g for g in gauges[: i + 1])
    return assemble(keys, now, before, back, rain_rows, event_rain, event_max, i)


class SummaryTable:
    """Baseline B: one row of regional values per frame, appended once and re-read by each query."""

    def __init__(self):
        self.rows = []

    def append(self, stats):
        self.rows.append({k: stats[k] for k in ("flooded_m2", "mean_depth_m", "max_depth_m", "rain_mm")})

    def nbytes(self):
        return sum(v.nbytes for row in self.rows for v in row.values())


def baseline_b(frames, keys, sorted_dep, gauges, i, table):
    now = full_stats(frames, keys, sorted_dep, gauges, i)
    previous_wet = frames.read(i - 1)[1][keys.cells] if i >= 1 else None
    table.append(now)
    rows = table.rows
    before = {**rows[i - 1], "wet": previous_wet.astype(np.uint8)} if i >= 1 else None
    back = rows[i - SHORT] if i >= SHORT else None
    rain_rows = np.array([row["rain_mm"] for row in rows[max(0, i - WINDOW + 1): i + 1]])
    event_rain = np.sum([row["rain_mm"] for row in rows], axis=0)
    event_max = np.max([row["max_depth_m"] for row in rows], axis=0)
    return assemble(keys, now, before, back, rain_rows, event_rain, event_max, i)


def events_from(values, i, spinup, triggers, config):
    """Standing query decisions from assembled values, with the same edge-trigger as the incremental path."""
    if spinup or i == 0:
        return []
    out = []
    checks = {"new_flooding": values["new_m2"] >= config.new_flood_m2}
    if values["_gain"] is not None:
        checks["rapid_growth"] = values["_gain"] >= config.rapid_growth_m2
    if values["_rain_prev"] is not None:
        checks["growth_after_rain_decline"] = ((values["_rain_prev"] > RAIN_EPS_MM)
                                               & (values["rain_30min_mm"] < config.rain_decline_ratio * values["_rain_prev"])
                                               & (values["_gain"] >= config.after_rain_growth_m2))
    for name in ("rapid_growth", "growth_after_rain_decline", "new_flooding"):
        if name in checks:
            out += [(i, name, int(r)) for r in triggers[name].update(checks[name])]
    inter, union = values["_city"]
    shift = union * PIXEL_M2 >= config.shift_union_m2 and (inter / union if union else 1.0) < config.shift_jaccard
    if triggers["spatial_shift"].update(np.array([shift])).size:
        out.append((i, "spatial_shift", -1))
    return out


def verify_saved(run_dir, frames, keys, sorted_dep, times, spin):
    """Check the online footprint against stored fractions and a second thresholding of rounded levels."""
    cells = keys.cells
    ground = sorted_dep[cells]
    previous = np.zeros(len(cells), dtype=np.int64)
    changed = pixel_diff = 0
    with (run_dir / "analysis.ndjson").open(encoding="utf-8") as source:
        for i, (line, when) in enumerate(zip(source, times, strict=True)):
            row = json.loads(line)
            if row["interval"] != i or datetime.fromisoformat(row["time"]) != when or row["spinup"] != spin[i]:
                raise ValueError(f"Analysis timestamp mismatch at interval {i}")
            zs, wet = frames.read(i)
            counts = wet[cells]
            for field, values in (("flooded_m2", counts), ("new_m2", np.maximum(counts - previous, 0))):
                area = np.bincount(keys.key, weights=values, minlength=keys.size) * PIXEL_M2
                if not np.array_equal(area, row["regions"][field]):
                    raise ValueError(f"Stored fractions disagree with {field} at interval {i}")
            if not spin[i]:
                diff = int(np.abs(wet_pixels(ground, zs[cells]) - counts).sum())
                changed += int(diff > 0)
                pixel_diff += diff
            previous = counts
    return {"verified_intervals": len(times), "regions": keys.size, "event_intervals": spin.count(False),
            "rethresholded_event_frames_changed": changed, "rethresholded_event_pixel_differences": pixel_diff}


def compare(ref, other, errors):
    for field in FIELDS:
        a, b = ref[field], other[field]
        if a is None or b is None:
            if (a is None) != (b is None):
                raise ValueError(f"Inconsistent window availability for {field}")
            continue
        if np.shape(a) != np.shape(b) or not np.isfinite(a).all() or not np.isfinite(b).all():
            raise ValueError(f"Invalid comparison values for {field}")
        errors[field] = max(errors.get(field, 0.0), float(np.max(np.abs(np.asarray(a, float) - np.asarray(b, float)))))


def summary(values):
    v = np.asarray(values, dtype=np.float64)
    return {"count": int(v.size), "mean": float(v.mean()), "p95": float(np.quantile(v, 0.95)), "max": float(v.max())}


class FourReductions(FloodAnalysis):
    def _overlap(self, current, previous_area, area):
        return overlap(self.keys, self.previous_wet, current)


class Submitted(FourReductions):
    def __init__(self, keys):
        super().__init__(keys)
        self.depth_ring = np.zeros_like(self.area_ring)

    def _advance(self, stats):
        super()._advance(stats)
        self.depth_ring[self.head] = stats["mean_depth_m"]

    def state_bytes(self):
        return super().state_bytes() + self.depth_ring.nbytes


class CachedTable(FourReductions):
    """Favour the table: known length, contiguous NumPy arrays, no unused columns or frame rereads."""
    def __init__(self, keys, count):
        super().__init__(keys)
        self.rain_ring = np.empty((count, keys.size))
        self.area_ring = np.empty_like(self.rain_ring)
        self.maxima = np.empty_like(self.rain_ring)

    def _advance(self, stats):
        self.head += 1
        n = self.head + 1
        self.filled = min(n, WINDOW)
        self.rain_ring[self.head] = stats["rain_mm"]
        self.area_ring[self.head] = stats["flooded_m2"]
        self.maxima[self.head] = stats["max_depth_m"]
        self.rain_short = self.rain_ring[max(0, n - SHORT):n].sum(axis=0)
        self.rain_long = self.rain_ring[max(0, n - WINDOW):n].sum(axis=0)
        self.event_rain = self.rain_ring[:n].sum(axis=0)
        self.event_max_depth = self.maxima[:n].max(axis=0)

    def slot(self, back):
        return self.head - back

    def state_bytes(self):
        return super().state_bytes() + self.maxima.nbytes


class TableWithIntersection(CachedTable):
    """Apply the same spatial shortcut to a full history as to an incremental summary."""
    _overlap = FloodAnalysis._overlap


class AreaOnly(FloodAnalysis):
    """Give the estimate its best possible overlap within each dong, discarding all prior locations."""
    def _overlap(self, current, previous_area, area):
        before, now = previous_area / PIXEL_M2, area / PIXEL_M2
        inter = np.minimum(before, now)
        return inter, np.maximum(before, now), now - inter, before - inter


def controls(run_dir, frames, keys, sorted_dep, gauges, times, spin, detail_cost=False, trial=None):
    """Share current input and regional reductions. Rotate update order, verify after timing."""
    if not trial:  # Warm once before the first pass.
        for i in range(len(times)):
            frames.read(i)
    empty = np.empty(0, dtype=np.uint8)
    if detail_cost:
        arms = {"area_only": AreaOnly(keys), "single": FloodAnalysis(keys)}
        proxy = {"hits": 0, "missed_hits": 0, "alarms": 0}
    elif trial is not None:
        # A single change within each pair. Even the non-caching arm uses the same contiguous table.
        arms = {"reread_table": CachedTable(keys, len(times)), "cached_table": CachedTable(keys, len(times)),
                "four": FourReductions(keys), "table_single": TableWithIntersection(keys, len(times)),
                "single": FloodAnalysis(keys)}
    else:
        arms = {"cached_table": CachedTable(keys, len(times)), "submitted": Submitted(keys),
                "four": FourReductions(keys), "single": FloodAnalysis(keys)}
    samples = {name: [] for name in ("read_current", "stats", *arms)}
    if not detail_cost:
        samples["reread_previous"] = []
    errors = {name: {} for name in arms if name != "area_only"}
    fired = []
    clock = time.perf_counter_ns
    with (run_dir / "analysis.ndjson").open(encoding="utf-8") as source:
        for i, (when, line) in enumerate(zip(times, source, strict=True)):
            t = clock()
            zs, wet = frames.read(i)
            t1 = clock()
            stats = regional_stats(keys, zs, wet, sorted_dep, gauges[i])
            t2 = clock()
            samples["read_current"].append((t1 - t) / 1e6)
            samples["stats"].append((t2 - t1) / 1e6)
            # Time restoration separately so that the matched comparisons share the same current input.
            if detail_cost:
                totals = {**stats, "wet": empty}
            elif i:
                t = clock()
                prev = frames.read(i - 1)[1][keys.cells].astype(np.uint8)
                samples["reread_previous"].append((clock() - t) / 1e6)
                if not np.array_equal(prev, arms["cached_table"].previous_wet):
                    raise ValueError(f"Bad previous-frame cache at {i}")
                if trial is not None:
                    arms["reread_table"].previous_wet = prev
            else:
                samples["reread_previous"].append(0.0)
            order = list(arms)
            shift = (i + (trial or 0)) % len(order)
            results = {}
            label = when.isoformat()
            for name in order[shift:] + order[:shift]:
                inputs = totals if name == "area_only" else stats
                t = clock()
                results[name] = arms[name].add(inputs, time=label, index=i, spinup=spin[i])
                if name == "reread_table":
                    arms[name].previous_wet = empty  # No previous cell counts carried to the next step.
                samples[name].append((clock() - t) / 1e6)
            ref, events = results["single"]
            saved = json.loads(line)
            if saved["time"] != label or saved["interval"] != i or saved["spinup"] != spin[i]:
                raise ValueError(f"Bad online sequence at {i}")
            for field in ("flooded_m2", "change_m2", "new_m2", "receded_m2", "jaccard"):
                if saved["regions"][field] != ref["regions"][field]:
                    raise ValueError(f"Online mismatch for {field} at {i}")
            for name, (result, decisions) in results.items():
                if name == "area_only":
                    estimate = np.asarray(result["regions"]["new_m2"])
                    exact = np.asarray(ref["regions"]["new_m2"])
                    if (not np.array_equal(estimate, np.maximum(ref["regions"]["change_m2"], 0))
                            or np.any(estimate > exact)):
                        raise ValueError(f"Invalid net area estimate at {i}")
                    if not spin[i]:
                        threshold = arms[name].config.new_flood_m2
                        proxy["hits"] += int(np.sum(estimate >= threshold))
                        proxy["missed_hits"] += int(np.sum((estimate < threshold) & (exact >= threshold)))
                        proxy["alarms"] += sum(e["query"] == "new_flooding" for e in decisions)
                    continue
                compare(arms["single"].last, arms[name].last, errors[name])
                if (ref["city"] != result["city"] or decisions != events
                        or max(errors[name].values()) > 1e-6):
                    raise ValueError(f"Different results in {name} at {i}")
            fired.extend((i, e["time"], e["query"], e["region"]["code"] if e["region"] else None) for e in events)
    with (run_dir / "events.ndjson").open(encoding="utf-8") as source:
        logged = [(e["interval"], e["time"], e["query"], e["region"]["code"] if e["region"] else None)
                  for e in map(json.loads, source)]
    if sorted(fired) != sorted(logged):
        raise ValueError("Standing-query events differ from the online run")
    event = ~np.array(spin)
    return {"run": run_dir.name, "intervals": len(times), "event_intervals": int(event.sum()),
            "cells": len(keys.cells), "regions": keys.size,
            **({"area_only": proxy} if detail_cost else {"fields_compared": list(FIELDS)}),
            "max_abs_difference": {name: max(v.values()) for name, v in errors.items()},
            "verified_events": len(fired), "state_bytes": {k: a.state_bytes() for k, a in arms.items()},
            "event_ms": {k: summary(np.asarray(v)[event]) for k, v in samples.items()},
            "interval_ms": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run")
    parser.add_argument("--sample", type=int, default=7, help="intervals measured with Baseline A")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-saved", action="store_true", help="check online areas against frames without benchmarking")
    mode.add_argument("--write-run", action="store_true", help="create missing analysis files in a fresh run")
    mode.add_argument("--controls", action="store_true", help="compare cached history and overlap methods, read only")
    mode.add_argument("--crossed", action="store_true",
                      help="repeat the comparison with and without caching, crossing two histories and two reductions")
    mode.add_argument("--detail-cost", action="store_true", help="measure the cost of retaining the previous wet counts")
    args = parser.parse_args()
    run_dir = ROOT / "outputs/runs" / args.run
    if args.write_run and any((run_dir / f).exists() for f in ("analysis.ndjson", "events.ndjson", "analysis-regions.json")):
        parser.error("Analysis files already exist. Use --verify-saved to check them without overwriting.")
    t0 = time.perf_counter()
    keys, sorted_dep, open_count, rows, cols, gauges, times, event_start = setup(run_dir)
    setup_s = time.perf_counter() - t0
    frames = Frames(run_dir / "frames.nc", rows, cols, open_count)
    count = len(frames)
    config = QueryConfig()
    spin = [t <= event_start for t in times]
    if not count or count != len(times) or not np.array_equal(frames.nc["time"][:], np.arange(1, count + 1) * 600):
        raise ValueError("Frame times do not match the rainfall intervals")
    if args.controls or args.detail_cost or args.crossed:
        try:
            if args.crossed:
                import hashlib
                import netCDF4
                import os
                import platform

                digests = {}
                for file in ("frames.nc", "forcing.ndjson", "analysis.ndjson", "events.ndjson"):
                    with (run_dir / file).open("rb") as source:
                        digests[file] = hashlib.file_digest(source, "sha256").hexdigest()
                if any(spin[spin.count(True):]):
                    parser.error("Warm-up must precede all event frames.")
                result = {"python": platform.python_version(), "numpy": np.__version__,
                          "netCDF4": netCDF4.__version__, "system": platform.system(),
                          "openblas_threads": os.getenv("OPENBLAS_NUM_THREADS"), "input_sha256": digests,
                          "trials": [controls(run_dir, frames, keys, sorted_dep, gauges, times, spin, trial=k)
                                     for k in range(3)]}
            else:
                result = controls(run_dir, frames, keys, sorted_dep, gauges, times, spin, args.detail_cost)
            print(json.dumps(result, indent=1, allow_nan=False))
        finally:
            frames.nc.close()
        return
    if args.verify_saved:
        print(json.dumps(verify_saved(run_dir, frames, keys, sorted_dep, times, spin), indent=1))
        frames.nc.close()
        return
    sample = sorted(set(np.linspace(1, count - 1, args.sample).astype(int))) if count > 1 else [0]

    for i in range(count):  # warm the file cache equally for all methods
        frames.read(i)

    # Optimized (and the run's analysis files).
    analysis = FloodAnalysis(keys, config)
    opt_time, opt_read, opt_out, opt_events = [], [], {}, []
    writer = None
    if args.write_run:
        from antiflood.sfincs_v2.stream_analysis import AnalysisWriter

        writer = AnalysisWriter(run_dir, keys, config)
        analysis = writer.analysis
    reads_before = frames.reads
    for i in range(count):
        t = time.perf_counter()
        r0 = frames.read_s
        zs, wet = frames.read(i)
        opt_read.append(frames.read_s - r0)
        stats = regional_stats(keys, zs, wet, sorted_dep, gauges[i])
        if writer:
            result, events = writer.add(stats, time=times[i].isoformat(), index=i, spinup=spin[i])
        else:
            result, events = analysis.add(stats, time=times[i].isoformat(), index=i, spinup=spin[i])
        opt_time.append(time.perf_counter() - t)
        opt_out[i] = {k: None if v is None else np.array(v, dtype=np.float64) for k, v in analysis.last.items()}
        opt_out[i]["_city_jaccard"] = result["city"]["jaccard"]
        opt_events += [(i, e["query"], keys.items.index(e["region"]) if e["region"] else -1) for e in events]
    if writer:
        writer.close()
    opt_reads = frames.reads - reads_before
    state_bytes = analysis.state_bytes()

    # Baseline B over every interval.
    table = SummaryTable()
    b_time, b_read, b_reads, b_errors, b_events = [], [], [], {}, []
    b_triggers = {name: Trigger(1 if name == "spatial_shift" else keys.size, config.rearm_intervals)
                  for name in ("rapid_growth", "growth_after_rain_decline", "new_flooding", "spatial_shift")}
    for i in range(count):
        r0, s0 = frames.reads, frames.read_s
        t = time.perf_counter()
        values = baseline_b(frames, keys, sorted_dep, gauges, i, table)
        b_events += events_from(values, i, spin[i], b_triggers, config)
        {k: rounded(values[k]) for k in FIELDS}  # the same per-region summary the optimized path returns
        b_time.append(time.perf_counter() - t)
        b_read.append(frames.read_s - s0)
        b_reads.append(frames.reads - r0)
        compare(opt_out[i], values, b_errors)
    table_bytes = table.nbytes()

    # Baseline A on sampled intervals.
    a_rows, a_errors = [], {}
    for i in sample:
        r0, s0 = frames.reads, frames.read_s
        t = time.perf_counter()
        values = baseline_a(frames, keys, sorted_dep, gauges, i)
        a_rows.append({"interval": int(i), "seconds": time.perf_counter() - t, "read_seconds": frames.read_s - s0,
                       "frames_read": frames.reads - r0})
        compare(opt_out[i], values, a_errors)

    # Working memory: traced allocation peak of one interval, on the sampled intervals (separate pass).
    memory = {"optimized": [], "baseline_b": [], "baseline_a": []}
    probe = FloodAnalysis(keys, config)
    probe_table = SummaryTable()
    for i in range(count):
        tracemalloc.start()
        zs, wet = frames.read(i)
        probe.add(regional_stats(keys, zs, wet, sorted_dep, gauges[i]), time="", index=i, spinup=True)
        memory["optimized"].append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
        tracemalloc.start()
        baseline_b(frames, keys, sorted_dep, gauges, i, probe_table)
        memory["baseline_b"].append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    for i in sample[:3]:
        tracemalloc.start()
        baseline_a(frames, keys, sorted_dep, gauges, i)
        memory["baseline_a"].append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()

    by_query = {}
    for _, name, _ in opt_events:
        by_query[name] = by_query.get(name, 0) + 1
    event_frames = sorted({i for i, _, _ in opt_events})
    jac = [(i, opt_out[i]["_city_jaccard"]) for i in range(1, count) if not spin[i]]
    frame_mb = frames.frame_bytes / 2**20
    result = {
        "run": args.run, "intervals": count, "event_intervals": int(sum(not s for s in spin)),
        "regions": keys.size, "regions_with_cells": int((keys.cell_count > 0).sum()), "cells": int(len(keys.cells)),
        "window_intervals": WINDOW, "static_setup_s": setup_s, "frame_mb_uncompressed": frame_mb,
        "optimized": {"seconds": summary(opt_time), "read_seconds": summary(opt_read),
                      "compute_seconds": summary(np.subtract(opt_time, opt_read)), "frames_read": opt_reads, "frames_per_interval": opt_reads / count,
                      "state_bytes": state_bytes, "traced_peak_mb": summary(np.array(memory["optimized"]) / 2**20)},
        "baseline_b": {"seconds": summary(b_time), "read_seconds": summary(b_read),
                       "compute_seconds": summary(np.subtract(b_time, b_read)), "frames_read": int(sum(b_reads)),
                       "frames_per_interval": float(np.mean(b_reads)), "table_bytes_at_end": table_bytes,
                       "traced_peak_mb": summary(np.array(memory["baseline_b"]) / 2**20),
                       "seconds_first_last_10": [float(np.mean(b_time[:10])), float(np.mean(b_time[-10:]))]},
        "baseline_a": {"sampled": a_rows, "traced_peak_mb_first3": [m / 2**20 for m in memory["baseline_a"]]},
        "max_abs_difference": {"baseline_b": b_errors, "baseline_a": a_errors},
        "tolerance": "1e-6 in each unit (m2, m, mm, Jaccard); both paths sum the same float64 values in a different order",
        "events_identical_b": sorted(opt_events) == sorted(b_events),
        "events": {"total": len(opt_events), "by_query": by_query, "intervals_with_events": len(event_frames)},
        "city_jaccard_event_period": {"min": min(v for _, v in jac), "median": float(np.median([v for _, v in jac])),
                                      "below_0.8": int(sum(v < 0.8 for _, v in jac))} if jac else None,
        "config": QueryConfig().__dict__,
        "per_interval": {"optimized_s": opt_time, "baseline_b_s": b_time, "baseline_b_frames_read": b_reads,
                         "table_row_bytes": table_bytes / count},
    }
    out = run_dir / "stream-analysis.json"
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False, default=float))
    print(json.dumps(result, indent=1, ensure_ascii=False, default=float))


if __name__ == "__main__":
    main()
