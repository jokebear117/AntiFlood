"""Compare completed Seoul depth experiments on their common 30 m analysis grid."""

import argparse
from contextlib import ExitStack
import csv
import json
from pathlib import Path
import re
import subprocess

import netCDF4
import numpy as np

from antiflood import data as legacy
from antiflood.experiment_windows import load_config
from antiflood.sfincs_v2.config import DETAIL_M, INTERVAL_S
from antiflood.sfincs_v2.model import MSK_ACTIVE
from antiflood.sfincs_v2.run import load_static, load_sumps, open_pixel_blocks, sorted_subpixels
from antiflood.sfincs_v2.stream_analysis import RegionKeys

MODELS = ("reference", "simple", "mixed")
WINDOWS = ("extreme", "localized", "dry")
FLUXES = ("qext_m3", "river_exchange_m3", "edge_inflow_m3", "edge_outflow_m3",
          "pumped_m3", "zone_drained_m3")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def distribution(values):
    values = np.asarray(values, dtype=np.float64)
    return {"sum": float(values.sum()), "mean": float(values.mean()),
            "p95": float(np.quantile(values, 0.95)), "max": float(values.max())}


def experiment(root, case, event_count):
    path = root / case["run_id"]
    manifest = read_json(path / "run_manifest.json")
    status = read_json(path / "status.json")
    tcp = read_json(path / "stream-summary.json")
    stream = [json.loads(line) for line in (path / "stream.ndjson").read_text().splitlines()]
    count = manifest["intervals_completed"]
    if (case["returncode"] or status["state"] != "completed" or count != tcp["hello"]["interval_count"]
            or tcp["end"]["interval_count"] != count or any(tcp["consumer"].values())
            or any(tcp["receiver"].values()) or [r["seq"] for r in stream] != list(range(count))):
        raise ValueError(f"Run ended early or had a transport anomaly: {case['run_id']}")
    with (path / "budgets.csv").open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    if not np.array_equal([float(row["t_s"]) for row in rows], np.arange(1, count + 1) * INTERVAL_S):
        raise ValueError(f"Run has unexpected engine interval ends: {case['run_id']}")
    if manifest["analysis_cells"] != 637101:
        raise ValueError(f"Run does not use the common Seoul analysis lattice: {case['run_id']}")

    spinup = round(manifest["spinup_s"] / INTERVAL_S)
    if count - spinup != event_count:
        raise ValueError(f"Run does not contain the entire evaluation event: {case['run_id']}")
    event_rows = rows[spinup:]
    flow = {}
    for key in (*FLUXES, "unresolved_residual_m3"):
        series = np.asarray([float(row[key]) for row in event_rows if row.get(key)])
        flow[key] = None if len(series) != len(event_rows) else {
            "signed_sum": float(series.sum()), "absolute": distribution(np.abs(series)),
        }
    log = (root / (case["run_id"] + ".log")).read_text(encoding="utf-8")
    counts = {name: int(re.search(rf"Number of active {label} points\s*:\s*(\d+)", log)[1])
              for name, label in (("active_faces", "z"), ("active_uv", "u/v"))}
    static = Path(manifest["static_model"])
    model_size = sum((static / "model" / name).stat().st_size for name in ("sfincs.nc", "sfincs_subgrid.nc"))
    timing = {key: distribution([r[key] for r in stream])
              for key in ("engine_s", "physics_s", "grid_map_s", "frame_s", "analysis_s", "display_s")}
    stats = {
        "run_id": case["run_id"], "static_model": str(static), "event_start": manifest["event_start"],
        "spinup_intervals": spinup, "event_intervals": len(event_rows), "threads": manifest["threads"],
        "native_mesh_and_subgrid_bytes": model_size, **counts, "engine_step_estimate": manifest["engine_steps"],
        "setup_s": manifest["timing_s"]["setup"], "native_postprocess_s": manifest["timing_s"]["native_postprocess"],
        "wall_s": case["process_wall_s"], "interval_s": timing,
        "peak_rss_mib": manifest["peak_rss_mb"], "event_flows_m3": flow,
        "event_initial_native_active_volume_m3": manifest["spinup_budget"]["active_volume_at_event_start_m3"],
        "event_final_native_active_volume_m3": float(event_rows[-1]["land_volume_m3"]),
    }
    return path, stats, np.array([float(row["qext_m3"]) for row in rows])


def basis_cells(static):
    manifest, grid, mask = load_static(static)
    if grid.dx != 30:
        raise ValueError("Expected the frozen 30 m lattice")
    cols, rows = np.nonzero(mask.T > 0)
    opened = open_pixel_blocks(static, manifest, grid, rows, cols)
    ground = sorted_subpixels(static / "model", grid, rows, cols, opened)
    counts = np.isfinite(ground).sum(axis=1)
    sumps = load_sumps(static, mask.shape)
    gauges = legacy.read_gauge_points(legacy.dataset_dir())
    keys = RegionKeys(grid, rows, cols, mask[rows, cols], sumps, counts, gauges)
    if len(keys.cells) != 637101 or not np.all(mask[rows[keys.cells], cols[keys.cells]] == MSK_ACTIVE):
        raise ValueError("Reference analysis mask differs from the published Seoul mask")
    return rows[keys.cells], cols[keys.cells], counts[keys.cells]


def update_error(stats, diff):
    if diff.size:
        stats["count"] += diff.size
        stats["abs_sum"] += float(np.abs(diff).sum())
        stats["square_sum"] += float(np.dot(diff, diff))
        stats["max"] = max(stats["max"], float(np.abs(diff).max()))


def error_summary(stats):
    n = stats["count"]
    return {"cell_intervals": int(n), "mae_m": stats["abs_sum"] / n if n else None,
            "rmse_m": (stats["square_sum"] / n)**0.5 if n else None,
            "max_abs_m": stats["max"] if n else None}


def compare_frames(paths, first, rows, cols, counts):
    labels = MODELS[1:]
    blank = {"count": 0, "abs_sum": 0.0, "square_sum": 0.0, "max": 0.0}
    depths = {label: [blank.copy(), blank.copy()] for label in labels}
    jaccard = {label: [] for label in labels}
    areas = {label: [] for label in MODELS}

    def read_frame(nc, index):
        depth = nc["max_local_depth_m"][index][rows, cols].astype(np.float64)
        fraction = nc["flooded_open_fraction"][index][rows, cols]
        if not np.isfinite(depth).all() or not np.isfinite(fraction).all():
            raise ValueError(f"Nonfinite depth or wet fraction in {nc.filepath()}, frame {index}")
        wet = np.rint(fraction * counts).astype(np.int16)
        if (wet < 0).any() or (wet > counts).any():
            raise ValueError(f"Invalid wet pixel count in {nc.filepath()}, frame {index}")
        return depth, wet

    with ExitStack() as stack:
        files = {name: stack.enter_context(netCDF4.Dataset(path / "frames.nc")) for name, path in paths.items()}
        ref = files["reference"]
        times = np.asarray(ref["time"][:])
        for nc in files.values():
            nc.set_auto_mask(False)
            if any(not np.array_equal(nc[k][:], ref[k][:]) for k in ("x", "y", "time")):
                raise ValueError("Run frame coordinates are not aligned")
            if nc["time"].units != ref["time"].units or nc["crs"].epsg_code != "EPSG:5181":
                raise ValueError("Run frame time or CRS differs")
        for i in range(first, len(times)):
            zref, wref = read_frame(ref, i)
            areas["reference"].append(float(wref.sum()) * DETAIL_M**2)
            for label in labels:
                depth, wet = read_frame(files[label], i)
                diff = depth - zref
                update_error(depths[label][0], diff)
                union_mask = (wet > 0) | (wref > 0)
                update_error(depths[label][1], diff[union_mask])
                # Both footprints threshold the same elevations with a single zs per basis cell.
                # Wet sets are nested within the cell, so min/max gives exact overlap.
                union = int(np.maximum(wet, wref).sum())
                intersect = int(np.minimum(wet, wref).sum())
                jaccard[label].append(intersect / union if union else 1.0)
                areas[label].append(float(wet.sum()) * DETAIL_M**2)
    out = {}
    for label in labels:
        areadiff = np.subtract(areas[label], areas["reference"])
        out[label] = {
            "all_open_land_cells": error_summary(depths[label][0]), "wet_union_cells_5cm": error_summary(depths[label][1]),
            "jaccard_5cm": {"mean": float(np.mean(jaccard[label])), "minimum": float(np.min(jaccard[label]))},
            "seoul_area_abs_difference_m2": distribution(np.abs(areadiff)),
            "seoul_peak_5cm_area_m2": max(areas[label]), "reference_seoul_peak_5cm_area_m2": max(areas["reference"]),
        }
    return out


def build_time(static, name):
    if name == "reference":
        timing = read_json(static / "manifest.json")["timing_s"]
        return {"historical_total_s": timing["total_s"], "hydromt_write_s": timing["hydromt_s"]}
    started = int(subprocess.check_output(["stat", "-c", "%W", static], text=True))
    if started <= 0:
        return None
    return {"output_creation_to_manifest_s": (static / "manifest.json").stat().st_mtime - started}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    all_cases = {case["run_id"]: case for case in read_json(args.runs / "execution.json")}
    expected = {case["id"]: case["interval_count"] for case in load_config()["windows"]}
    experiments = {
        window: {label: experiment(args.runs, all_cases[f"eval-{window}-{label}"], expected[window]) for label in MODELS}
        for window in WINDOWS
    }
    static = Path(experiments["extreme"]["reference"][1]["static_model"])
    rows, cols, counts = basis_cells(static)
    report = {
        "analysis_cells": len(rows), "sample_depth": "maximum local depth per common 30 m cell",
        "spatial_scope": "Seoul analysis mask; original 2.5 m open pixels for the 5 cm footprint",
        "observations_per_model_per_window": 1, "material": {},
        "windows": {},
    }
    for label, (_, stats, _) in experiments["extreme"].items():
        report["material"][label] = build_time(Path(stats["static_model"]), label)
    for window, runs in experiments.items():
        _, ref, forcing = runs["reference"]
        frame_metrics = compare_frames({label: r[0] for label, r in runs.items()}, ref["spinup_intervals"], rows, cols, counts)
        for label, (path, stats, qext) in runs.items():
            if ((path / "analysis-regions.json").read_bytes() != (runs["reference"][0] / "analysis-regions.json").read_bytes()
                    or (stats["spinup_intervals"], stats["event_intervals"], stats["threads"], stats["event_start"])
                    != (ref["spinup_intervals"], ref["event_intervals"], ref["threads"], ref["event_start"])):
                raise ValueError(f"Analysis or run conditions differ: {stats['run_id']}")
            stats["max_interval_qext_difference_m3"] = float(np.abs(qext - forcing).max())
            if not np.allclose(qext, forcing, rtol=1e-12, atol=1e-9):
                raise ValueError(f"Runoff inputs differ: {stats['run_id']}")
            ref_time = ref["interval_s"]["engine_s"]["sum"]
            native_time = stats["interval_s"]["engine_s"]["sum"]
            stats["engine_speedup"] = ref_time / native_time
            stats["engine_savings_fraction"] = 1 - native_time / ref_time
            if label in frame_metrics:
                stats["frame_comparison"] = frame_metrics[label]
        report["windows"][window] = {label: r[1] for label, r in runs.items()}
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, allow_nan=False)
        output.write("\n")


if __name__ == "__main__":
    main()
