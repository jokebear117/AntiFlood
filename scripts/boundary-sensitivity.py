"""Compare two completed Seoul runs in which only the external drainage assumption changes."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path

import numpy as np

from antiflood import analysis, regions
from antiflood.data import DEFAULT_BOUNDS, INTERVAL, ROOT, RainInterval, dataset_dir, load_gauges, load_grid, parse_utc
from antiflood.rainfall import RainfallArchive
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid

THRESHOLD = analysis.FLOOD_M
KM2 = analysis.CELL_AREA_M2 / 1e6


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_pair(a, b):
    scenario = a.info["scenario"]
    for key in ("start", "end", "rainfall_sha256", "interval_count"):
        require(scenario.get(key) is not None and scenario[key] == b.info["scenario"].get(key), f"Different event {key}.")
    for key in ("mode", "engine", "manning", "gauges", "block_cells", "threads_requested", "save_every"):
        require(a.info.get(key) is not None and a.info[key] == b.info.get(key), f"Different {key}.")
    require(a.mode == "optimized" and a.info["save_every"] == 1, "Use Optimized runs with every interval saved.")
    require(a.id != b.id and all(run.info["status"] == "completed" and not run.info.get("kind") for run in (a, b)),
            "Use two distinct completed event runs.")
    start, end = map(parse_utc, (scenario["start"], scenario["end"]))
    require(a.times == b.times and len(a.times) == scenario["interval_count"] == (end - start) / INTERVAL
            and all(parse_utc(t) == start + (i + 1) * INTERVAL for i, t in enumerate(a.times)),
            "Incomplete or different frame times.")
    for run in (a, b):
        require(tuple(run.info["map"]["bounds"]) == DEFAULT_BOUNDS, "Use the full Seoul calculation domain.")
    require(a.crs == b.crs and a.affine == b.affine and np.array_equal(a.valid, b.valid)
            and np.array_equal(a.gauge_map(), b.gauge_map()), "Different grid or station assignment.")
    settings_a, settings_b = analysis.run_settings(a.info), analysis.run_settings(b.info)
    rates = [settings.pop("drain_mm_h") for settings in (settings_a, settings_b)]
    require(rates == [5., 78.7] and settings_a == settings_b and settings_a["drainage"] == "facility",
            "Expected facility settings differing only in the external 5 and 78.7 mm/h rates.")
    rate_a, source_a = a.drainage()
    rate_b, source_b = b.drainage()
    external = a.valid & ~a.seoul
    require(np.array_equal(source_a, source_b) and np.array_equal(rate_a[a.seoul], rate_b[a.seoul])
            and np.all(rate_a[external] == rates[0]) and np.all(rate_b[external] == rates[1]),
            "Saved drainage arrays disagree with the expected geographic scope of the intervention.")
    for f, g in zip(a.frames, b.frames, strict=True):
        require(all(f[key] == g[key] for key in ("rain_interval_mm", "rain_quality", "rain_observed_at")),
                f"Different rainfall at {f['time']}.")
    return {**settings_a, "external_drainage_mm_h": rates, "mode": a.mode, "engine": a.info["engine"],
            "manning": a.info["manning"], "save_every": 1, "initial_depth_m": 0,
            "saved_input_fingerprint": [r.info["conditions"].get("input_sha256") for r in (a, b)]}


def area_pair(a, b, mask):
    counts = [int(np.count_nonzero(mask & flooded)) for flooded in (a, b)]
    return {"cells": int(mask.sum()), "flooded_km2": [round(n * KM2, 4) for n in counts],
            "flooded_change_km2": round((counts[1] - counts[0]) * KM2, 4),
            "flooded_share": [n / mask.sum() for n in counts]}


def analyze(a, b, destination):
    conditions = verify_pair(a, b)
    seoul, external = a.seoul, a.valid & ~a.seoul
    peak_a, peak_b = a.maximum(), b.maximum()
    flooded_a, flooded_b = peak_a >= THRESHOLD, peak_b >= THRESHOLD
    delta = np.where(a.valid, peak_b - peak_a, np.nan)
    flips = np.where(a.valid, flooded_b.astype(np.int8) - flooded_a, 0)
    sensitive = seoul & ((np.abs(delta) >= THRESHOLD) | (flips != 0))
    frame_delta = np.zeros_like(delta)
    frame_rows, records = [], [[], []]
    for i, time in enumerate(a.times):
        f, g = a.depth(i), b.depth(i)
        frame_diff = np.abs(g - f)
        np.maximum(frame_delta, frame_diff, out=frame_delta)
        frame_rows.append({"time": time, "frame_ids": [a.frames[i]["id"], b.frames[i]["id"]],
                           "seoul": area_pair(f >= THRESHOLD, g >= THRESHOLD, seoul),
                           "buffer": area_pair(f >= THRESHOLD, g >= THRESHOLD, external),
                           "seoul_max_abs_depth_change_m": float(frame_diff[seoul].max())})
        for run, record in zip((a, b), records):
            run._cache.pop(("depth", i), None)
            stem = run.stem(i)
            record.append({name: digest(run.directory / name) for name in (stem + ".npz", stem + ".json")})

    ids = regions.run_index(a, "district")
    old_ids = regions.dong_index(tuple(a.affine)[:6], a.valid.shape, a.crs)
    metrics = {}
    for field in ("step_count", "step_weighted_active_block_ratio", "calculation_seconds"):
        values = [r.info[field] for r in (a, b)]
        metrics[field] = {"values": values, "change": values[1] - values[0]}
    residual = [float(x[external].sum(dtype=np.float64) * analysis.CELL_AREA_M2) for x in (f, g)]
    summary = {
        "schema": 1, "run_ids": [a.id, b.id], "scenario": a.info["scenario"], "conditions": conditions,
        "grid": {"crs": a.crs, "shape": list(a.valid.shape), "transform": list(a.affine)[:6]},
        "seoul_mask": "SGIS 2025 city, cell center, intersected with the run's valid mask",
        "district_mask": "SGIS 2022-07-01 dong, cell center, clipped to the Seoul mask",
        "threshold_m": THRESHOLD, "delta_direction": "78.7 minus 5 mm/h",
        "rule": "Seoul cell: absolute event maximum depth difference >= 0.05 m or 5 cm flood status changes.",
        "sensitive_cells": int(sensitive.sum()), "sensitive_km2": round(int(sensitive.sum()) * KM2, 4),
        "seoul_wet_to_dry_cells": int(np.count_nonzero(seoul & (flips == -1))),
        "seoul_dry_to_wet_cells": int(np.count_nonzero(seoul & (flips == 1))),
        "seoul_max_abs_event_peak_change_m": float(np.abs(delta[seoul]).max()),
        "seoul_max_abs_saved_frame_change_m": float(frame_delta[seoul].max()),
        "largest_saved_frame_change": max(frame_rows, key=lambda row: row["seoul_max_abs_depth_change_m"]),
        "seoul": area_pair(flooded_a, flooded_b, seoul),
        "buffer": {**area_pair(flooded_a, flooded_b, external), "end_residual_m3": residual,
                   "end_residual_change_m3": residual[1] - residual[0]},
        "city_cells_without_dong": int(np.count_nonzero(seoul & (old_ids < 0))),
        "old_dong_cells_outside_city": int(np.count_nonzero(external & (old_ids >= 0))),
        "districts": [{"code": item["code"], "name": item["name"], **area_pair(flooded_a, flooded_b, ids == i),
                       "sensitive_cells": int(np.count_nonzero(sensitive & (ids == i)))}
                      for i, item in enumerate(regions.catalog().items["district"]) if np.any(ids == i)],
        "engine_metrics": metrics,
    }
    provenance = {run.id: {"artifacts": {name: digest(run.directory / name) for name in
                  ("run.json", "maximum.npz", "valid.npy", "gauge_map.npy", "drainage.npz")},
                  "frames": record} for run, record in zip((a, b), records)}
    destination.mkdir(parents=True, exist_ok=False)
    np.savez_compressed(destination / "cells.npz", valid=a.valid, seoul=seoul, district_index=ids, sensitive=sensitive,
                        peak_5_m=np.where(a.valid, peak_a, np.nan), peak_78_7_m=np.where(a.valid, peak_b, np.nan),
                        peak_delta_m=delta, flood_class_change=flips, max_saved_frame_abs_delta_m=np.where(a.valid, frame_delta, np.nan),
                        final_5_m=np.where(a.valid, f, np.nan), final_78_7_m=np.where(a.valid, g, np.nan))
    for name, values in (("frames.json", frame_rows), ("source-sha256.json", provenance), ("summary.json", summary)):
        (destination / name).write_text(json.dumps(values, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def replay(run):
    """Recompute frozen input and integrate modelled volumes at the city mask's cell faces."""
    settings = analysis.run_settings(run.info)
    grid = load_grid(run.dataset, bounds=tuple(settings["bounds"]), boundary=settings["boundary"],
                     drain_mm_h=settings["drain_mm_h"], drainage=settings["drainage"],
                     drainage_scale=settings["drainage_scale"], use_drain_raster=False)
    gauges, gauge_map = load_gauges(run.dataset, grid)
    saved_rates, saved_sources = run.drainage()
    require(np.array_equal(grid.valid, run.valid) and grid.affine == run.affine
            and np.array_equal(gauge_map, run.gauge_map()) and np.array_equal(grid.drain_mm_h, saved_rates)
            and np.array_equal(grid.drain_class, saved_sources), "Current spatial input differs from the saved run.")
    scenario = run.info["scenario"]
    start, end = map(parse_utc, (scenario["start"], scenario["end"]))
    archive = RainfallArchive(run.dataset)
    require(archive.identity == scenario["rainfall_sha256"], "Current rainfall differs from the saved run.")
    tiles = TileGrid(grid)
    session = SimulationSession(grid, tiles, NativeEngine(), gauge_map, len(gauges), start,
                                settings["threads"], run.mode, run.block_size)
    city = run.seoul.ravel()
    neighbors = tiles.neighbours
    internal_faces = (neighbors >= 0) & tiles.valid[:, None]
    neighbor_city = city[np.maximum(neighbors, 0)]
    faces = [np.nonzero(internal_faces & ~city[:, None] & neighbor_city),
             np.nonzero(internal_faces & city[:, None] & ~neighbor_city),
             np.nonzero((neighbors < 0) & tiles.valid[:, None])]
    donor_blocks = [session.blocks.cell_block[cells] for cells, _ in faces]
    max_difference = 0.0
    unequal = []
    flows = []
    for i, (time, amounts, quality) in enumerate(archive.intervals(start, end, [g[0] for g in gauges])):
        frame = run.frames[i]
        require(np.array_equal(amounts, frame["rain_interval_mm"]) and np.array_equal(quality, frame["rain_quality"]),
                f"Prepared rain differs from frame {frame['id']}.")
        session.set_rain(RainInterval(time, time + INTERVAL, parse_utc(frame["rain_observed_at"]), amounts, (), tuple(quality)))
        volumes = np.zeros(len(faces))
        while True:
            finished = session.advance_step()
            # Skipped/receiver blocks can retain stale slots. Only active donors emitted flow this step.
            for side, (cell_faces, blocks) in enumerate(zip(faces, donor_blocks, strict=True)):
                volumes[side] += np.sum(session.outflow[cell_faces], where=session.blocks.active[blocks] != 0)
            if finished:
                break
        water, _ = session.verify()
        flows.append({"time": frame["time"], "into_seoul_m3": volumes[0], "out_of_seoul_m3": volumes[1],
                      "outer_edge_m3": volumes[2], "domain_water_m3": water})
        session.interval = None
        depth = session.depth.reshape(run.valid.shape).astype(np.float32)
        saved = run.depth(i)
        run._cache.pop(("depth", i), None)
        if not np.array_equal(depth, saved):
            unequal.append(frame["id"])
            max_difference = max(max_difference, float(np.abs(depth - saved).max()))
    maximum = session.maximum_depth.reshape(run.valid.shape).astype(np.float32)
    into, out, outer = [sum(row[key] for row in flows) for key in ("into_seoul_m3", "out_of_seoul_m3", "outer_edge_m3")]
    require(np.isclose(outer, session.boundary_outflow_m3, rtol=1e-10, atol=1e-6),
            "Python face-volume sum disagrees with the native outer boundary outflow.")
    return {"run_id": run.id, "frames_checked": len(run.frames), "unequal_frames": unequal,
            "modelled_city_boundary_flow": {"into_seoul_m3": into, "out_of_seoul_m3": out, "net_into_seoul_m3": into - out,
                                            "outer_edge_m3": outer, "native_outer_edge_m3": session.boundary_outflow_m3,
                                            "frames": flows},
            "max_saved_frame_abs_error_m": max_difference, "event_maximum_equal": bool(np.array_equal(maximum, run.maximum())),
            "step_count": session.steps, "saved_step_count": run.info["step_count"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_5")
    parser.add_argument("run_78_7")
    parser.add_argument("--frames", type=Path, default=ROOT / "outputs/frames")
    parser.add_argument("--out", type=Path, required=True, help="A new directory for the derived measurement files.")
    parser.add_argument("--replay", action="store_true", help="Also replay the frozen event and compare each saved grid.")
    args = parser.parse_args()
    runs = [analysis.RunData(args.frames, dataset_dir(), run_id) for run_id in (args.run_5, args.run_78_7)]
    summary = analyze(*runs, args.out)
    if args.replay:
        results = [replay(run) for run in runs]
        (args.out / "replay.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        if any(r["unequal_frames"] or not r["event_maximum_equal"] or r["step_count"] != r["saved_step_count"] for r in results):
            raise RuntimeError("Current physics replay differs from saved results. See replay.json.")
    print(json.dumps({key: summary[key] for key in ("run_ids", "seoul", "buffer", "sensitive_cells", "engine_metrics")},
                     indent=2))


if __name__ == "__main__":
    main()
