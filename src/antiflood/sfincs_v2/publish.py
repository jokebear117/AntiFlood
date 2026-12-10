"""Publish a finished SFINCS run in the dashboard's saved-run format (outputs/frames/<id>/).

The map value is the engine's own cell storage: native subgrid volume / cell area (equivalent depth), the quantity
WCA2D also stores per cell. Nothing is recomputed from water levels, so the dashboard shows what the engine wrote.
"""

import csv
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from rasterio import Affine
from rasterio.features import shapes
from rasterio.transform import array_bounds
from rasterio.warp import transform_bounds, transform_geom

from .. import data as legacy
from .. import observed
from ..frame_records import gauge_list
from ..frames import DEPTH_BINS, DEPTH_COLORS, FABDEM, MERCATOR
from ..history import write_json
from .config import ENGINE, repo_root
from .engine import read_native_map
from .run import load_sumps, load_static

PROFILE_TEXT = {
    "terrain": {"coarse_fallback": "coarse terrain (FABDEM 30 m)", "precise": "detailed terrain",
                "reconstructed_5m_provisional": "terrain reconstructed at 5 m (provisional)"},
    "buildings": {"unavailable": "no buildings", "applied": "buildings as walls", "footprints": "buildings as walls"},
    "landcover": {"fallback_uniform": "uniform surface", "applied": "land cover losses",
                  "worldcover_10m": "land cover losses (WorldCover classes)", "unknown_only": "uniform surface"},
    "river": {"river_disabled_scenario": "no river levels", "observed_boundary_replay": "observed river levels"},
    "drainage": {"unavailable": "no drainage", "experimental_zone_drainage": "zone drainage (experimental)",
                 "point_pumps_only": "pumping stations only"},
}


MISSING_TEXT = {"buildings": "buildings", "landcover": "land cover losses", "river": "river levels", "drainage": "drainage"}
TERRAIN_TEXT = {
    "coarse_fallback": "FABDEM 30 m, interpolated to the 2.5 m detail grid",
    "reconstructed_5m_provisional": "reconstructed at 5 m from 1:5,000 contours and spot heights, with FABDEM where they "
                                    "leave gaps; its vertical datum is not yet confirmed",
}


def assumptions(quality):
    """Model note shown under Model information; it states only what this run used."""
    terrain = TERRAIN_TEXT.get(quality.get("terrain"), "the 5 m digital terrain model")
    missing = [text for key, text in MISSING_TEXT.items() if quality.get(key) in
               ("unavailable", "fallback_uniform", "river_disabled_scenario", "unknown_only")]
    parts = [
        "Water depth is simulated, not observed.",
        f"SFINCS subgrid model on a 30 m grid with 2.5 m terrain detail; terrain is {terrain}.",
        "Each cell receives the 10 minute rainfall of the 4 nearest Seoul gauges, weighted by inverse squared distance "
        "and spread evenly over the interval.",
    ]
    if quality.get("buildings") in ("footprints", "applied"):
        parts.append("Buildings are 6 m walls that water cannot enter; rain on roofs goes to the nearest open ground.")
    if quality.get("landcover") == "worldcover_10m":
        parts.append("Infiltration and surface storage follow WorldCover 2021 classes and road areas; their values are "
                     "initial assumptions, not measured for Seoul.")
    if quality.get("river") == "observed_boundary_replay":
        parts.append("Rivers with a water level gauge hold the observed 10 minute level; below it the channel bed is "
                     "set 1 m under the lowest level of the record, not surveyed.")
    if missing:
        parts.append("Not included: " + ", ".join(missing[:-1]) + (" and " if len(missing) > 1 else "") + missing[-1] + ".")
    parts.append("Water leaves the computed area only where the terrain drains past its edge.")
    parts.append("The map shows the water stored in each cell divided by the cell area.")
    return " ".join(parts)


def data_profile(quality):
    return ", ".join(PROFILE_TEXT[key].get(quality.get(key), quality.get(key)) for key in PROFILE_TEXT if key in quality)


def map_metadata(grid, valid):
    affine = Affine(grid.dx, 0, grid.x0, 0, -grid.dx, grid.y0 + grid.ny * grid.dx)
    height, width = valid.shape
    native = array_bounds(height, width, affine)
    west, south, east, north = transform_bounds(legacy.SEOUL_CRS, "EPSG:4326", *native)
    mw, ms, me, mn = transform_bounds(MERCATOR, "EPSG:4326", *transform_bounds(legacy.SEOUL_CRS, MERCATOR, *native))
    polygons = [g["coordinates"] for g, _ in shapes(valid.astype(np.uint8), mask=valid, transform=affine)]
    domain = transform_geom(legacy.SEOUL_CRS, "EPSG:4326", {"type": "MultiPolygon", "coordinates": polygons}, precision=6)
    return affine, {
        "bounds": [round(west, 6), round(south, 6), round(east, 6), round(north, 6)],
        "domain": domain,
        "frame_coordinates": [[mw, mn], [me, mn], [me, ms], [mw, ms]],
        "grid_crs": str(legacy.SEOUL_CRS), "grid_transform": tuple(affine)[:6], "grid_shape": list(valid.shape),
        "cell_m": grid.dx, "tile_m": 100,
        "legend": [{"min_m": bound, "rgb": color[:3]} for bound, color in zip(DEPTH_BINS, DEPTH_COLORS[1:])],
        "terrain_attribution": FABDEM, "drainage_source": "none", "drainage": None, "valid_cell_count": int(valid.sum()),
        "boundary": "sfincs_mask",
    }


def publish(run_dir, frame_root=None):
    run_dir = Path(run_dir)
    summary = json.loads((run_dir / "run_manifest.json").read_text())
    manifest, grid, mask_south = load_static(summary["static_model"])
    dataset = legacy.dataset_dir()
    tref = datetime.fromisoformat(summary["tref"])
    event_start = datetime.fromisoformat(summary["event_start"])
    spinup_s = (event_start - tref).total_seconds()
    native = read_native_map(run_dir / "model")
    forcing = [json.loads(line) for line in (run_dir / "forcing.ndjson").read_text().splitlines() if line.strip()]
    by_end = {round(f["end_s"]): f for f in forcing}
    latency = {}
    with open(run_dir / "budgets.csv") as handle:
        for row in csv.DictReader(handle):
            latency[round(float(row["t_s"]))] = row

    sumps = np.flipud(load_sumps(summary["static_model"], mask_south.shape))  # numerical device, not a street
    valid = np.flipud(mask_south > 0) & ~sumps
    permanent = np.zeros(valid.shape, dtype=bool)  # north-up; cells whose area is mostly river or other water
    if manifest.get("spatial_model"):
        cells = np.load(dataset / manifest["spatial_model"] / "cells_30m.npz")
        permanent = cells["water_fraction"] >= 0.5
    affine, meta = map_metadata(grid, valid)
    meta["assumptions"] = assumptions(summary["quality"])
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, f"antiflood-sfincs:{summary['run_id']}").hex
    out = Path(frame_root or repo_root() / "outputs/frames") / run_id
    out.mkdir(parents=True, exist_ok=True)
    np.save(out / "valid.npy", valid)

    area = grid.dx * grid.dx
    frames = []
    maximum = np.zeros(valid.shape, dtype=np.float32)
    for k, t in enumerate(native["time_s"]):
        if t <= spinup_s or round(t) not in by_end:
            continue
        depth = np.flipud(np.nan_to_num(native["subgrid_volume"][k], nan=0.0) / area).astype(np.float32)
        depth = np.where(valid, np.maximum(depth, 0.0), 0.0).astype(np.float32)
        river_m3 = float(depth[permanent & valid].sum() * area)
        depth = np.where(permanent, 0.0, depth).astype(np.float32)
        maximum = np.maximum(maximum, depth)
        stem = f"{len(frames):05d}"
        end = tref + _seconds(t)
        f = by_end[round(t)]
        rain = [float(v) for v in (f["gauge_mm"] or [])]
        row = latency.get(round(t), {})
        frame = {
            "id": f"{run_id}_{stem}", "mode": "sfincs", "calculation": "sfincs_subgrid",
            "time": legacy.utc(end), "rain_observed_at": legacy.utc(end - _seconds(60)),
            "rain_interval_mm": rain, "rain_max_mm": max(rain) if rain else 0.0,
            "max_depth_m": float(depth.max()), "valid_cell_count": int(valid.sum()),
            "water_m3": float(depth[valid].sum() * area), "permanent_water_m3": river_m3,
            "flooded_area_m2": float(row["flooded_area_m2"]) if row else None,
            "calculation_seconds": float(row["latency_s"]) if row else None,
            "update_latency_seconds": float(row["latency_s"]) if row else None,
            "frame_source": "computed", "worker_count": int(summary["threads"]),
        }
        np.savez_compressed(out / f"{stem}.npz", depth=depth)
        write_json(out / f"{stem}.json", frame)
        frames.append(frame)
    native.close()
    np.savez_compressed(out / "maximum.npz", depth=maximum)

    gauges = legacy.read_gauge_points(dataset)
    scenario = {
        "id": f"sfincs_{summary['run_id']}", "title": f"SFINCS {summary['run_id']}",
        "start": legacy.utc(event_start), "end": frames[-1]["time"] if frames else legacy.utc(event_start),
        "interval_count": len(frames), "rainfall_source": "Seoul 2022 research rainfall",
    }
    grid_ns = SimpleNamespace(valid=valid, affine=affine, wgs_bounds=meta["bounds"])
    try:
        overlap = observed.observed_overlap(dataset, grid_ns, maximum)
    except (OSError, ValueError) as exc:
        overlap = {"error": type(exc).__name__}
    info = {
        "scenario": scenario, "settings": None,
        "status": "completed" if summary["stopped"] is None else "stopped",
        "mode": "sfincs", "calculation": "sfincs_subgrid", "engine": f"SFINCS {ENGINE['tag']}",
        "engine_profile": "SFINCS subgrid", "data_profile": data_profile(summary["quality"]),
        "quality": summary["quality"], "map": meta, "gauges": gauge_list(gauges),
        "rainfall_distribution": "inverse_distance_4_nearest_p2; constant_within_observed_interval",
        "depth_definition": "native SFINCS subgrid volume / 900 m2 (equivalent depth)" + (
            "; cells mostly covered by river or other permanent water are left out and their water is reported as "
            "permanent_water_m3" if permanent.any() else "") + (
            "; virtual pump sumps (a numerical device) are not valid map cells" if sumps.any() else ""),
        "maximum_definition": "largest equivalent depth among the 10-minute frames",
        "calculation_seconds": summary["timing_s"]["physics_total"], "step_count": summary.get("engine_steps"),
        "threads_requested": summary["threads"], "valid_cell_count": int(valid.sum()),
        "maximum_depth_m": float(maximum.max()), "observed_overlap": overlap,
        "sfincs_run": str(run_dir), "published_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    write_json(out / "run.json", info)
    return out, info


def _seconds(value):
    return timedelta(seconds=float(value))


if __name__ == "__main__":
    import sys

    path, info = publish(sys.argv[1])
    print(path)
    print(json.dumps({k: info[k] for k in ("data_profile", "maximum_depth_m", "observed_overlap")}, indent=1,
                     ensure_ascii=False))
