"""Re-check read_elevation against a numpy mosaic that does not use rasterio.merge.

Writes docs/results/final-review/dem.json. Run from the repository root in the project environment:
    python scripts/audit/final_dem.py
"""

import json
import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.merge import merge
from rasterio.transform import Affine, from_origin
from rasterio.warp import Resampling, reproject, transform_bounds

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from antiflood import data  # noqa: E402

OUT = ROOT / "docs/results/final-review/dem.json"


def tiles(dataset):
    meta, arrays = [], []
    for path in data.dem_paths(dataset):
        with rasterio.open(path) as src:
            meta.append({"name": path.name, "crs": str(src.crs), "shape": src.shape, "transform": list(src.transform)[:6],
                         "res": src.res, "nodata": src.nodata, "dtype": src.dtypes[0],
                         "area_or_point": src.tags().get("AREA_OR_POINT"),
                         "first_center_lon": src.transform.c + src.transform.a / 2,
                         "first_center_lat": src.transform.f + src.transform.e / 2})
            arrays.append(src.read(1).astype(np.float64))
    return meta, arrays


def numpy_mosaic(meta, arrays):
    """Tiles side by side on the shared grid; checks they share it instead of assuming."""
    a, _, c0, _, e, f0 = meta[0]["transform"]
    for item in meta[1:]:
        ia, _, c, _, ie, f = item["transform"]
        assert ia == a and ie == e and f == f0, "tiles do not share rows"
        offset = (c - c0) / a
        assert abs(offset - round(offset)) < 1e-6, "tiles are not on one column grid"
    cols = [round((m["transform"][2] - c0) / a) for m in meta]
    width = max(col + arr.shape[1] for col, arr in zip(cols, arrays))
    mosaic = np.full((arrays[0].shape[0], width), np.nan)
    for col, arr, m in zip(cols, arrays, meta):
        block = np.where(arr == m["nodata"], np.nan, arr)
        mosaic[:, col:col + arr.shape[1]] = block
    return mosaic, Affine(a, 0, c0, 0, e, f0), cols


def bilinear(mosaic, affine, lon, lat):
    col = (lon - affine.c) / affine.a - 0.5
    row = (lat - affine.f) / affine.e - 0.5
    c0, r0 = np.floor(col).astype(int), np.floor(row).astype(int)
    fc, fr = col - c0, row - r0
    v = lambda r, c: mosaic[r, c]
    return ((1 - fr) * ((1 - fc) * v(r0, c0) + fc * v(r0, c0 + 1))
            + fr * ((1 - fc) * v(r0 + 1, c0) + fc * v(r0 + 1, c0 + 1)))


def stats(diff):
    diff = np.abs(diff[np.isfinite(diff)])
    return {"cells": int(diff.size), "mean_m": float(diff.mean()), "p99_m": float(np.percentile(diff, 99)),
            "max_m": float(diff.max()), "over_1m_share": float((diff > 1).mean())}


def native_shift_tests(dataset, mosaic, affine, cols):
    """Destination at the native 1 arc-second spacing, shifted by a fraction of a pixel.

    At equal resolution GDAL bilinear uses the 2x2 neighbours, so the result must equal the numpy bilinear value.
    Fractions are chosen so each of the four window edges lands off the source grid in both directions.
    """
    seam_col = cols[1] if len(cols) > 1 else mosaic.shape[1] // 2
    windows = {"gangnam": (2100, seam_col + 300), "seam_127E": (1700, seam_col - 40), "west_126E": (1500, seam_col - 900)}
    results = []
    for name, (row0, col0) in windows.items():
        for dx, dy in ((0, 0), (0.25, 0.5), (0.7, 0.1), (0.5, 0.5), (0.9, 0.95), (-0.3, -0.6)):
            h, w = 80, 120
            left = affine.c + (col0 + dx) * affine.a
            top = affine.f + (row0 + dy) * affine.e
            dst_affine = Affine(affine.a, 0, left, 0, affine.e, top)
            product = np.full((h, w), np.nan)
            data.read_elevation(dataset, product, dst_affine, "EPSG:4326")
            rr, cc = np.indices((h, w))
            lon = left + (cc + 0.5) * affine.a
            lat = top + (rr + 0.5) * affine.e
            expected = bilinear(mosaic, affine, lon, lat)
            diff = product - expected
            results.append({"window": name, "shift_px": [dx, dy], "max_abs_m": float(np.nanmax(np.abs(diff))),
                            "nan_mismatch": int((np.isnan(product) != np.isnan(expected)).sum())})
    return results


def old_read(dataset, destination, affine, crs):
    """read_elevation as it was at 2df76d9, kept to show the size of the fixed shift."""
    height, width = destination.shape
    bounds = transform_bounds(crs, "EPSG:4326", *rasterio.transform.array_bounds(height, width, affine))
    pad = 2 / 3600
    bounds = (bounds[0] - pad, bounds[1] - pad, bounds[2] + pad, bounds[3] + pad)
    sources = [rasterio.open(p) for p in data.dem_paths(dataset)]
    try:
        mosaic, mosaic_affine = merge(sources, bounds=bounds, nodata=-9999)
        reproject(mosaic[0], destination, src_transform=mosaic_affine, src_crs=sources[0].crs, src_nodata=-9999,
                  dst_transform=affine, dst_crs=crs, dst_nodata=np.nan, resampling=Resampling.bilinear)
    finally:
        for s in sources:
            s.close()


def full_reference(mosaic, affine, destination, dst_affine, crs):
    """Reproject the whole numpy mosaic with the same GDAL bilinear, no merge window at all."""
    source = np.where(np.isnan(mosaic), -9999, mosaic).astype(np.float32)
    reproject(source, destination, src_transform=affine, src_crs="EPSG:4326", src_nodata=-9999,
              dst_transform=dst_affine, dst_crs=crs, dst_nodata=np.nan, resampling=Resampling.bilinear)


def seoul_grid_test(dataset, mosaic, affine):
    west, south, east, north = transform_bounds("EPSG:4326", data.SEOUL_CRS, *data.DEFAULT_BOUNDS)
    width = int(np.ceil((east - west) / data.CELL_M)) + 2
    height = int(np.ceil((north - south) / data.CELL_M)) + 2
    padded = from_origin(west, north, data.CELL_M, data.CELL_M) * Affine.translation(-1, -1)
    product, reference, before = (np.full((height, width), np.nan) for _ in range(3))
    data.read_elevation(dataset, product, padded, data.SEOUL_CRS)
    full_reference(mosaic, affine, reference, padded, data.SEOUL_CRS)
    old_read(dataset, before, padded, data.SEOUL_CRS)
    grid = data.load_grid(dataset)
    valid = np.pad(grid.valid, 1)
    ghost = np.zeros_like(valid)
    ghost[1:-1, 1:-1] = ~grid.valid
    near = np.zeros_like(valid)
    for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        near |= np.roll(valid, (dr, dc), axis=(0, 1))
    ghost = (~valid) & near
    flat = valid.copy()
    gy, gx = np.gradient(np.where(np.isfinite(reference), reference, 0), data.CELL_M)
    flat &= np.hypot(gx, gy) < 0.01
    return {
        "shape": [height, width],
        "valid_cells": int(valid.sum()),
        "product_matches_load_grid": bool(np.array_equal(product[1:-1, 1:-1][grid.valid], grid.elevation[grid.valid])),
        "after_fix_vs_full_mosaic": {"valid": stats((product - reference)[valid]),
                                      "ghost_ring": stats((product - reference)[ghost]),
                                      "flat_cells": stats((product - reference)[flat])},
        "before_fix_vs_full_mosaic": {"valid": stats((before - reference)[valid]),
                                       "ghost_ring": stats((before - reference)[ghost])},
        "nan_in_valid": int(np.isnan(product[valid]).sum()),
    }


def mercator_tile_test(dataset, mosaic, affine):
    from antiflood.frames import MERCATOR, TILE_PIXELS, WORLD_EDGE

    results = []
    for zoom, x, y in ((11, 1746, 793), (12, 3493, 1587), (13, 6987, 3174), (13, 6983, 3172), (10, 873, 396)):
        tile_m = 2 * WORLD_EDGE / (2 ** zoom)
        left, top = -WORLD_EDGE + x * tile_m, WORLD_EDGE - y * tile_m
        dst = rasterio.transform.from_bounds(left, top - tile_m, left + tile_m, top, TILE_PIXELS, TILE_PIXELS)
        product, reference, before = (np.full((TILE_PIXELS, TILE_PIXELS), np.nan) for _ in range(3))
        data.read_elevation(dataset, product, dst, MERCATOR)
        full_reference(mosaic, affine, reference, dst, MERCATOR)
        old_read(dataset, before, dst, MERCATOR)
        both = np.isfinite(product) & np.isfinite(reference)
        results.append({"tile": [zoom, x, y], "cells": int(both.sum()),
                        "after_fix_max_abs_m": float(np.abs(product - reference)[both].max()) if both.any() else None,
                        "before_fix_max_abs_m": float(np.nanmax(np.abs(before - reference)[both])) if both.any() else None,
                        "nan_mismatch": int((np.isnan(product) != np.isnan(reference)).sum())})
    return results


def resolution_test(dataset, mosaic, affine):
    """Exact point bilinear against read_elevation on EPSG:5181 grids finer and coarser than the source.

    FABDEM spacing is about 24.5 m east-west and 30.9 m north-south here. If the 30 m difference were a position
    error it would remain at 10 m and 15 m; if it comes from GDAL widening the kernel when downsampling it vanishes.
    """
    from rasterio.warp import transform

    out = []
    x0, y0 = transform("EPSG:4326", data.SEOUL_CRS, [127.03], [37.50])
    for cell in (10.0, 15.0, 20.0, 30.0, 60.0):
        n = int(3000 / cell)
        dst = from_origin(x0[0], y0[0], cell, cell)
        product = np.full((n, n), np.nan)
        data.read_elevation(dataset, product, dst, data.SEOUL_CRS)
        rr, cc = np.indices((n, n))
        xs = (dst.c + (cc + 0.5) * cell).ravel()
        ys = (dst.f - (rr + 0.5) * cell).ravel()
        lon, lat = transform(data.SEOUL_CRS, "EPSG:4326", xs, ys)
        exact = bilinear(mosaic, affine, np.asarray(lon), np.asarray(lat)).reshape(n, n)
        out.append({"cell_m": cell, **stats(product - exact)})
    return out


def main():
    dataset = data.dataset_dir()
    meta, arrays = tiles(dataset)
    mosaic, affine, cols = numpy_mosaic(meta, arrays)
    region = mosaic[1000:2700, cols[1] - 1200:cols[1] + 1200] if len(cols) > 1 else mosaic
    report = {
        "rasterio": rasterio.__version__, "gdal": rasterio.__gdal_version__,
        "tiles": meta,
        "nodata_cells_near_seoul": int(np.isnan(region).sum()),
        "native_shift_tests": native_shift_tests(dataset, mosaic, affine, cols),
        "seoul_grid_5181": seoul_grid_test(dataset, mosaic, affine),
        "map_tiles_3857": mercator_tile_test(dataset, mosaic, affine),
        "resolution_vs_exact_bilinear": resolution_test(dataset, mosaic, affine),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("nodata_cells_near_seoul",)}, indent=2))
    print("native max", max(r["max_abs_m"] for r in report["native_shift_tests"]))
    print(json.dumps(report["seoul_grid_5181"], indent=2))
    print(json.dumps(report["map_tiles_3857"], indent=2))
    print(json.dumps(report["resolution_vs_exact_bilinear"], indent=2))


if __name__ == "__main__":
    main()
