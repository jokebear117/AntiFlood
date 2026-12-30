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
from antiflood.sfincs_v2.coarsened_model import CommonGridMap
from antiflood.sfincs_v2.config import DETAIL_M, FLOOD_THRESHOLD_M, INTERVAL_S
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


def storage_check(stack, path, frames, rows, cols):
    """Compare rendered 2.5 m pixels with their parent face's recorded volume, without reallocating it."""
    if "water_volume_m3" in frames.variables:
        merged = np.zeros(len(rows), dtype=bool)

        def volumes(i):
            return frames["water_volume_m3"][i][rows, cols]
    else:
        static = Path(read_json(path / "run_manifest.json")["static_model"])
        _, grid, mask = load_static(static)
        mapping = CommonGridMap(static, grid)
        native = path / "model/sfincs_map.nc"
        # This also checks face order, coordinates and mask codes.
        native_mask, _ = mapping.native_volume_masks(native, load_sumps(static, mask.shape))
        faces = mapping.basis_face[rows, cols]
        if (faces < 0).any():
            raise ValueError("Missing native face beneath a Seoul analysis cell")
        merged = np.bincount(mapping.basis_face[mask > 0])[faces] == 4
        if len(native_mask) != len(mapping.active):
            faces = (np.cumsum(mapping.active) - 1)[faces]
        nc = stack.enter_context(netCDF4.Dataset(native))
        if nc["subgrid_volume"].units != "m3" or not np.array_equal(nc["time"][1:], frames["time"][:]):
            raise ValueError("Expected aligned native volumes in cubic metres")

        def volumes(i):
            # A parent may contain four basis cells. Use volume only as a test, never sum it four times.
            return nc["subgrid_volume"][i + 1].filled(np.nan)[faces]

    result = dict(merged_seoul_cells=int(merged.sum()), wet_pixels=0, extra=0, missing=0, extra_in_merged=0,
                  missing_in_merged=0, wet_below_one_pixel_volume=0, extra_below_one_pixel_volume=0)

    def update(i, wet, reference):
        vol = volumes(i)
        if not np.isfinite(vol).all():
            raise ValueError("Missing volume on an active analysis face")
        # The entire face holds less than the volume of one fully flooded 5 cm pixel.
        small = vol < DETAIL_M ** 2 * FLOOD_THRESHOLD_M
        extra, missing = np.maximum(wet - reference, 0), np.maximum(reference - wet, 0)
        result["wet_pixels"] += int(wet.sum())
        result["extra"] += int(extra.sum())
        result["missing"] += int(missing.sum())
        result["extra_in_merged"] += int(extra[merged].sum())
        result["missing_in_merged"] += int(missing[merged].sum())
        result["wet_below_one_pixel_volume"] += int(wet[small].sum())
        result["extra_below_one_pixel_volume"] += int(extra[small].sum())

    return result, update


def compare_frames(paths, first, rows, cols, counts, *, storage=None):
    labels = [label for label in paths if label != "reference"]
    blank = {"count": 0, "abs_sum": 0.0, "square_sum": 0.0, "max": 0.0}
    depths = {label: [blank.copy(), blank.copy()] for label in labels}
    jaccard = {label: [] for label in labels}
    areas = {label: [] for label in paths}
    totals = {label: [0, 0] for label in labels}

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
        checks = {}
        if storage is not None:
            for name, nc in files.items():
                storage[name], checks[name] = storage_check(stack, paths[name], nc, rows, cols)
        for i in range(first, len(times)):
            zref, wref = read_frame(ref, i)
            if checks:
                checks["reference"](i, wref, wref)
            areas["reference"].append(float(wref.sum()) * DETAIL_M**2)
            for label in labels:
                depth, wet = read_frame(files[label], i)
                if checks:
                    checks[label](i, wet, wref)
                diff = depth - zref
                update_error(depths[label][0], diff)
                union_mask = (wet > 0) | (wref > 0)
                update_error(depths[label][1], diff[union_mask])
                # Both footprints threshold the same elevations with a single zs per basis cell.
                # Wet sets are nested within the cell, so min/max gives exact overlap.
                union = int(np.maximum(wet, wref).sum())
                intersect = int(np.minimum(wet, wref).sum())
                jaccard[label].append(intersect / union if union else 1.0)
                totals[label][0] += intersect
                totals[label][1] += union
                areas[label].append(float(wet.sum()) * DETAIL_M**2)
    out = {}
    for label in labels:
        areadiff = np.subtract(areas[label], areas["reference"])
        out[label] = {
            "all_open_land_cells": error_summary(depths[label][0]), "wet_union_cells_5cm": error_summary(depths[label][1]),
            "jaccard_5cm": {"mean": float(np.mean(jaccard[label])), "minimum": float(np.min(jaccard[label])),
                            "pooled": totals[label][0] / totals[label][1] if totals[label][1] else 1.0},
            "seoul_area_abs_difference_m2": distribution(np.abs(areadiff)),
            "seoul_peak_5cm_area_m2": max(areas[label]), "reference_seoul_peak_5cm_area_m2": max(areas["reference"]),
        }
        if storage is not None:
            # Use the same timestamps in each size class for every model, regardless of its errors.
            reference_area = np.asarray(areas["reference"])
            order = np.argsort(reference_area, kind="stable")
            out[label]["by_reference_area"] = {
                name: {"intervals": len(group), "mean_area_m2": float(reference_area[group].mean()),
                       "mean_jaccard": float(np.asarray(jaccard[label])[group].mean())}
                for name, group in zip(("smaller_half", "larger_half"), np.array_split(order, 2), strict=True)
            }
    return out


def signals(path):
    """Compare decisions on the common dong grid, before and after the rearm rule."""
    meta = read_json(path / "analysis-regions.json")
    codes = [r["code"] for r in meta["regions"]]
    cutoff = meta["config"]["new_flood_m2"]
    hits = set()
    with (path / "analysis.ndjson").open(encoding="utf-8") as src:
        for row in map(json.loads, src):
            if not row["spinup"]:
                hits.update((row["interval"], code) for code, area in
                            zip(codes, row["regions"]["new_m2"], strict=True) if area >= cutoff)
    with (path / "events.ndjson").open(encoding="utf-8") as src:
        alarms = {(row["interval"], row["region"]["code"]) for row in map(json.loads, src)
                  if row["query"] == "new_flooding"}
    if not alarms <= hits:
        raise ValueError("A new-flooding event did not meet the area threshold")
    return {"hits": hits, "alarms": alarms}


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
    parser.add_argument("--matched-elevation", action="store_true", help="same-count Extreme experiment")
    args = parser.parse_args()
    models = ("reference", "elevation", "mixed") if args.matched_elevation else MODELS
    windows = ("extreme",) if args.matched_elevation else WINDOWS
    all_cases = {case["run_id"]: case for case in read_json(args.runs / "execution.json")}
    if args.matched_elevation and "eval-extreme-balanced" in all_cases:
        models = (*models, "balanced")
    expected = {case["id"]: case["interval_count"] for case in load_config()["windows"]}
    experiments = {
        window: {label: experiment(args.runs, all_cases[f"eval-{window}-{label}"], expected[window]) for label in models}
        for window in windows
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
        if args.matched_elevation:
            markers = signals(runs["reference"][0])
            if len({r[1]["active_faces"] for label, r in runs.items() if label != "reference"}) != 1:
                raise ValueError("Mismatched active face counts")
        storage = {} if args.matched_elevation else None
        frame_metrics = compare_frames({label: r[0] for label, r in runs.items()}, ref["spinup_intervals"],
                                       rows, cols, counts, storage=storage)
        if "balanced" in runs and storage["balanced"]["merged_seoul_cells"] != storage["mixed"]["merged_seoul_cells"]:
            raise ValueError("Balanced control merged a different number of Seoul analysis cells")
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
            if args.matched_elevation:
                stats["static_model"] = Path(stats["static_model"]).name
                stats["footprint_pixel_intervals"] = storage[label]
                actual = signals(path) if label != "reference" else markers
                stats["new_flooding"] = {
                    name: {"common": len(reference & actual[name]), "only_reference": len(reference - actual[name]),
                           "only_model": len(actual[name] - reference)}
                    for name, reference in markers.items()
                }
        report["windows"][window] = {label: r[1] for label, r in runs.items()}
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2, allow_nan=False)
        output.write("\n")


if __name__ == "__main__":
    main()
