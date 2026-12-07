"""Q3: where the deepest cells of a saved Seoul-wide extreme run are, what the terrain there looks like, how much
of the flooded area lies on flat water surfaces of the DEM, and what the deepest cell does to the global time step.
Usage: q3_deep_cells.py <run id>. Writes outputs/audit/independent/q3_deep_cells.json."""

import json
import sys

import numpy as np
from rasterio.warp import transform
from rasterio.features import shapes, sieve

from common import ROOT, write
from antiflood.data import CELL_M, dataset_dir, load_grid, seoul_mask

run_id = sys.argv[1]
run = ROOT / "outputs/frames" / run_id
info = json.loads((run / "run.json").read_text(encoding="utf-8"))
valid = np.load(run / "valid.npy")
maximum = np.load(run / "maximum.npz")["depth"].astype(np.float64)
grid = load_grid(dataset_dir())
assert grid.valid.shape == valid.shape and np.array_equal(grid.valid, valid)
elev = np.where(valid, grid.elevation, np.nan)
seoul = seoul_mask(valid.shape, grid.affine, all_touched=False) & valid

# Flat water surfaces: Copernicus/FABDEM flattens water bodies, so in the 1-arcsecond source a large connected set
# of samples whose 3x3 neighbourhood has exactly one elevation is a lake or river surface. It is mapped to the grid
# by nearest neighbour. This is a heuristic mask, not survey data.
import rasterio
from rasterio.enums import Resampling
from rasterio.merge import merge
from rasterio.warp import reproject
from antiflood.data import dem_paths, SEOUL_CRS
sources = [rasterio.open(p) for p in dem_paths(dataset_dir())]
mosaic, mosaic_affine = merge(sources, nodata=-9999)
src = mosaic[0]
flat = np.ones(src.shape, bool)
for dr in (-1, 0, 1):
    for dc in (-1, 0, 1):
        flat &= np.roll(np.roll(src, dr, 0), dc, 1) == src
flat = sieve(flat.astype(np.uint8), size=400, connectivity=4).astype(bool) & flat
water = np.zeros(valid.shape, np.uint8)
reproject(flat.astype(np.uint8), water, src_transform=mosaic_affine, src_crs=sources[0].crs,
          dst_transform=grid.affine, dst_crs=SEOUL_CRS, resampling=Resampling.nearest)
water = water.astype(bool) & valid


def spill_depth(r, c, half=150):
    """Priority-flood fill of a window with its edge as outlet: depth of water the cell holds before spilling."""
    import heapq
    r0, c0 = max(0, r - half), max(0, c - half)
    win = np.where(valid, grid.elevation, -1e9)[r0:r + half + 1, c0:c + half + 1].copy()
    h, w = win.shape
    filled = np.full(win.shape, np.inf)
    heap = []
    for i in range(h):
        for j in range(w):
            if i in (0, h - 1) or j in (0, w - 1) or win[i, j] < -1e8:
                filled[i, j] = max(win[i, j], -1e8)
                heapq.heappush(heap, (filled[i, j], i, j))
    while heap:
        z, i, j = heapq.heappop(heap)
        for di, dj in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            a, b = i + di, j + dj
            if 0 <= a < h and 0 <= b < w and filled[a, b] == np.inf:
                filled[a, b] = max(z, win[a, b])
                heapq.heappush(heap, (filled[a, b], a, b))
    depth = filled - win
    sink = depth[r - r0, c - c0]
    return float(sink), int(((depth > 0.5) & (win > -1e8)).sum())


def describe(r, c):
    x = grid.affine.c + (c + .5) * CELL_M
    y = grid.affine.f - (r + .5) * CELL_M
    lon, lat = transform("EPSG:5181", "EPSG:4326", [x], [y])
    win = elev[max(0, r - 3):r + 4, max(0, c - 3):c + 4]
    ring = np.concatenate([win[0], win[-1], win[1:-1, 0], win[1:-1, -1]])
    return {"row": int(r), "col": int(c), "lon": round(lon[0], 6), "lat": round(lat[0], 6),
            "max_depth_m": float(maximum[r, c]), "ground_m": float(elev[r, c]),
            "lowest_ground_on_7x7_ring_m": float(np.nanmin(ring)), "pit_depth_below_ring_m": float(np.nanmin(ring) - elev[r, c]),
            "dem_sink_spill_depth_m": spill_depth(r, c)[0],
            "inside_seoul": bool(seoul[r, c]), "on_flat_water_surface": bool(water[r, c]),
            "drain_mm_h": float(grid.drain[r, c] * 3_600_000)}

order = np.argsort(np.where(valid, maximum, -1), axis=None)[::-1][:6]
deepest = [describe(*np.unravel_index(i, valid.shape)) for i in order]
deep = valid & (maximum >= 2.0)
n = sum(1 for _, v in shapes(deep.astype(np.uint8), mask=deep, connectivity=4))

# Flooded area by event maximum at 5 cm, split by Seoul / buffer and flat water surface.
flooded = valid & (maximum >= 0.05)
km2 = lambda m: float(m.sum() * CELL_M ** 2 / 1e6)
split = {"flooded_event_max_5cm_km2_all_cells": km2(flooded), "inside_seoul_km2": km2(flooded & seoul),
         "outside_seoul_buffer_km2": km2(flooded & ~seoul), "on_flat_water_surface_inside_seoul_km2": km2(flooded & seoul & water),
         "flat_water_surface_inside_seoul_km2": km2(seoul & water)}

# The time step depends on the deepest cell of the whole grid (simulation.advance_step).
def dt(h):
    return min(15.0, 0.5 * CELL_M / max(min(10.0, 3.132 * np.sqrt(h)), 1.0))
frames = sorted(run.glob("[0-9][0-9][0-9][0-9][0-9].json"))
records = [json.loads(p.read_text(encoding="utf-8")) for p in frames]
steps = sum(r.get("interval_steps", 0) for r in records) or info.get("step_count")
second = np.sort(np.where(valid, maximum, -1), axis=None)[::-1]
result = {"run_id": run_id, "scenario": info["scenario"]["title"], "step_count": info.get("step_count"),
          "maximum_depth_m": info.get("maximum_depth_m"), "deepest_cells": deepest,
          "cells_at_least_2m": int(deep.sum()), "components_at_least_2m": int(n),
          "cells_at_least_2m_on_flat_water": int((deep & water).sum()),
          "cells_at_least_2m_outside_seoul": int((deep & ~seoul).sum()),
          "area_split": split,
          "dt_seconds_at": {f"{h}m": dt(h) for h in (0.5, 1.0, 2.0, 4.0, 9.66)},
          "depth_quantiles_of_event_max_m": {q: float(np.quantile(maximum[valid], q)) for q in (0.99, 0.999, 0.9999)}}

# Fill every closed DEM depression of the grid (outlets: the domain edge) and estimate the step count the global
# time-step rule would give if only cells outside depressions deeper than 0.5 m set the deepest depth.
import heapq
z = np.where(valid, grid.elevation, -np.inf)
h, w = z.shape
filled = np.full(z.shape, np.inf)
heap = []
edge = ~valid
nbv = np.zeros_like(valid)
nbv[1:] |= edge[:-1]; nbv[:-1] |= edge[1:]; nbv[:, 1:] |= edge[:, :-1]; nbv[:, :-1] |= edge[:, 1:]
seeds = valid & (nbv | (np.indices(z.shape)[0] % (h - 1) == 0) | (np.indices(z.shape)[1] % (w - 1) == 0))
for i, j in zip(*np.nonzero(seeds)):
    filled[i, j] = z[i, j]
    heap.append((z[i, j], i, j))
heapq.heapify(heap)
while heap:
    level, i, j = heapq.heappop(heap)
    for a, b in ((i, j + 1), (i + 1, j), (i, j - 1), (i - 1, j)):
        if 0 <= a < h and 0 <= b < w and valid[a, b] and filled[a, b] == np.inf:
            filled[a, b] = max(level, z[a, b])
            heapq.heappush(heap, (filled[a, b], a, b))
sink = np.where(valid, filled - z, 0.0)
shallow = valid & (sink < 0.5)
actual, all_cells, outside_sinks = [], 0.0, 0.0
previous = 0
for p in frames:
    record = json.loads(p.read_text(encoding="utf-8"))
    depth = np.load(p.with_suffix(".npz"))["depth"]
    actual.append(record["step_count"] - previous)
    previous = record["step_count"]
    all_cells += 600 / dt(float(depth[valid].max()))
    outside_sinks += 600 / dt(float(depth[shallow].max()))
result["dem_depressions"] = {
    "cells_in_depressions_over_0_5m": int((valid & (sink >= 0.5)).sum()),
    "cells_in_depressions_over_2m": int((valid & (sink >= 2)).sum()),
    "deepest_depression_m": float(sink.max()),
    "event_max_depth_over_2m_cells_in_depressions_over_0_5m": int((deep & (sink >= 0.5)).sum()),
}
result["time_step_effect_estimate"] = {
    "actual_steps": int(sum(actual)), "estimate_from_frame_max_depth": round(all_cells),
    "estimate_if_depressions_over_0_5m_did_not_set_dt": round(outside_sinks),
    "note": "Estimates use the depth at each saved interval end, not the per-step deepest cell.",
}
write("q3_deep_cells.json", result)
print(json.dumps(result, indent=1, ensure_ascii=False, default=float))
