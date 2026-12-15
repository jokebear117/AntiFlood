"""Time the old and filtered pixel counts on identical saved levels, excluding model setup and I/O."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from time import perf_counter

import netCDF4
import numpy as np

from antiflood.data import dataset_dir
from antiflood.sfincs_v2.config import FLOOD_THRESHOLD_M, INTERVAL_S
from antiflood.sfincs_v2.run import load_static, open_pixel_blocks, sorted_subpixels
from antiflood.sfincs_v2.stream_analysis import wet_pixels


def dense(ground, level):
    return (ground <= (level[:, None] - FLOOD_THRESHOLD_M)).sum(axis=1)


def compare(path, model, rows, cols, ground, opened):
    run = json.loads((path / "run_manifest.json").read_text())
    start, event, end = (datetime.fromisoformat(run[k]) for k in ("tref", "event_start", "end"))
    if "coarsening" in run or "coarsening" in model or run["spatial_hash"] != model["spatial_hash"] or run["stopped"]:
        raise ValueError("Expected a completed uniform reference run")
    elapsed = {"dense": [], "filtered": []}
    candidates, mismatches, rounded = [], 0, 0
    with netCDF4.Dataset(path / "frames.nc") as nc:
        times = np.asarray(nc["time"][:])
        if not np.array_equal(times, np.arange(INTERVAL_S, (end - start).total_seconds() + 1, INTERVAL_S)):
            raise ValueError("Incomplete frame sequence")
        for i in np.flatnonzero(times > (event - start).total_seconds()):
            raw = nc["water_surface_elevation_m"][i].filled(np.nan)[rows, cols]
            level = raw.astype(np.float64)  # XMI zs is double. The archive has already lost low bits.
            outputs = {}
            methods = [("dense", dense), ("filtered", wet_pixels)]
            for name, compute in methods if i % 2 else reversed(methods):
                tick = perf_counter()
                outputs[name] = compute(ground, level)
                elapsed[name].append(perf_counter() - tick)
            if not np.array_equal(outputs["dense"], outputs["filtered"]):
                raise ValueError(f"Pixel counts differ at interval {i}")
            candidates.append(np.count_nonzero(outputs["filtered"]) / len(rows))
            saved = nc["flooded_open_fraction"][i].filled(0)[rows, cols]
            counts = np.rint(saved.astype(float) * opened)
            mismatches += int(np.count_nonzero(counts != outputs["dense"]))
            rounded += int(np.count_nonzero(counts != wet_pixels(ground, raw)))
    return {"window": run["window"], "event_frames": len(candidates), "cells": len(rows),
            "candidate_mean": float(np.mean(candidates)), "candidate_max": max(candidates),
            "dense_vs_filtered_differences": 0, "float64_vs_archived_cell_differences": mismatches,
            "float32_vs_archived_cell_differences": rounded,
            "mean_ms": {k: float(np.mean(t) * 1000) for k, t in elapsed.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--static", type=Path, default=dataset_dir() / "processed/sfincs_v2/seoul_final")
    args = parser.parse_args()
    model, grid, mask = load_static(args.static)
    cols, rows = np.nonzero(mask.T > 0)
    ground = sorted_subpixels(args.static / "model", grid, rows, cols,
                              open_pixel_blocks(args.static, model, grid, rows, cols))
    opened = np.isfinite(ground).sum(axis=1)
    print(json.dumps([compare(p, model, rows, cols, ground, opened) for p in args.runs], indent=2))
