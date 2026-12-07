"""Q1 on the real FABDEM: input fidelity, neighbour and ghost wiring, map placement, and whether the physics
depends on terrain (original versus flattened). Writes outputs/audit/independent/q1_real_dem.json."""

from io import BytesIO

import numpy as np
from PIL import Image
from rasterio.warp import transform

from common import AREA, Grid, advance_interval, dem_sampler, neighbours_of, py_step, write
from antiflood.data import CELL_M, SEOUL_CRS, dataset_dir, load_grid
from antiflood.frames import MapRasters, array_png
from antiflood.tiles import TileGrid

PATCH = (127.015, 37.485, 127.045, 37.505)  # Gangnam station area


def centres(grid, rows, cols):
    a = grid.affine
    x = a.c + (cols + 0.5) * CELL_M
    y = a.f - (rows + 0.5) * CELL_M
    lon, lat = transform(SEOUL_CRS, "EPSG:4326", x.tolist(), y.tolist())
    return np.array(lon), np.array(lat)


def aligned_elevation(dataset, shape, affine):
    """The same bilinear reprojection as the product, but from the full tiles merged on their own pixel grid."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.merge import merge
    from rasterio.warp import reproject
    from antiflood.data import dem_paths
    sources = [rasterio.open(p) for p in dem_paths(dataset)]
    try:
        mosaic, mosaic_affine = merge(sources, nodata=-9999)
        out = np.full(shape, np.nan)
        reproject(mosaic[0], out, src_transform=mosaic_affine, src_crs=sources[0].crs, src_nodata=-9999,
                  dst_transform=affine, dst_crs=SEOUL_CRS, dst_nodata=np.nan, resampling=Resampling.bilinear)
    finally:
        for s in sources:
            s.close()
    return out


def dem_fidelity(dataset, sample):
    grid = load_grid(dataset)
    aligned = aligned_elevation(dataset, grid.valid.shape, grid.affine)
    v = grid.valid
    whole = np.abs(grid.elevation[v] - aligned[v])
    gy, gx = np.gradient(np.where(v, aligned, np.nan), CELL_M)
    slope = np.hypot(gx, gy)[v]
    flat = slope < 0.02
    rng = np.random.default_rng(1)
    rows, cols = np.nonzero(grid.valid)
    pick = rng.choice(rows.size, 3000, replace=False)
    lon, lat = centres(grid, rows[pick], cols[pick])
    seam = np.abs(lon - 127.0) < 0.003
    diff = grid.elevation[rows[pick], cols[pick]] - sample(lon, lat)
    aligned_diff = aligned[rows[pick], cols[pick]] - sample(lon, lat)
    # Ghost elevations outside the domain edge: compare with the DEM at the outside neighbour's centre.
    ext = grid.boundary_elevation
    r, c, k = np.nonzero(np.isfinite(ext) & grid.valid[..., None])
    take = rng.choice(r.size, min(2000, r.size), replace=False)
    r, c, k = r[take], c[take], k[take]
    dr = np.array([0, -1, 0, 1])[k]
    dc = np.array([1, 0, -1, 0])[k]
    glon, glat = centres(grid, r + dr, c + dc)
    gdiff = ext[r, c, k] - sample(glon, glat)
    outside_ok = not grid.valid[np.clip(r + dr, 0, grid.valid.shape[0] - 1), np.clip(c + dc, 0, grid.valid.shape[1] - 1)].any()
    # A valid neighbour must never carry a ghost elevation.
    nb_valid = np.zeros_like(ext, dtype=bool)
    v = grid.valid
    nb_valid[:, :-1, 0] = v[:, 1:]
    nb_valid[1:, :, 1] = v[:-1, :]
    nb_valid[:, 1:, 2] = v[:, :-1]
    nb_valid[:-1, :, 3] = v[1:, :]
    ghost_on_valid = int((np.isfinite(ext) & nb_valid & v[..., None]).sum())
    return grid, {
        "grid_shape": list(grid.valid.shape), "valid_cells": int(grid.valid.sum()), "crs": str(SEOUL_CRS),
        "cell_m": float(grid.affine.a), "row_m": float(-grid.affine.e),
        "sampled_cells": int(pick.size), "seam_cells": int(seam.sum()),
        "abs_diff_m": {"max": float(np.abs(diff).max()), "mean": float(np.abs(diff).mean()),
                       "p99": float(np.quantile(np.abs(diff), 0.99))},
        "seam_abs_diff_max_m": float(np.abs(diff[seam]).max()) if seam.any() else None,
        "aligned_merge_abs_diff_max_m": float(np.abs(aligned_diff).max()),
        "product_vs_aligned_all_valid_cells_m": {
            "mean": float(whole.mean()), "p50": float(np.median(whole)), "p99": float(np.quantile(whole, 0.99)),
            "max": float(whole.max()), "share_over_1m": float((whole > 1).mean()),
            "flat_cells_share": float(flat.mean()), "flat_cells_mean": float(whole[flat].mean()),
            "flat_cells_p99": float(np.quantile(whole[flat], 0.99))},
        "ghost_sampled": int(take.size), "ghost_abs_diff_max_m": float(np.abs(gdiff).max()),
        "ghost_neighbour_outside_domain": bool(outside_ok), "ghost_on_valid_neighbour": ghost_on_valid,
        "elevation_range_m": [float(np.nanmin(grid.elevation[grid.valid])), float(np.nanmax(grid.elevation[grid.valid]))],
        # GDAL bilinear widens its kernel where the source spacing (about 24.5 m east-west) is finer than 30 m, so the
        # point bilinear sample is not the target; a pixel-aligned merge with the same reproject is.
        "pass": bool(whole.max() < 0.05 and np.abs(gdiff).max() <= np.abs(aligned_diff).max() + 0.05
                     and outside_ok and ghost_on_valid == 0),
    }


def dem_shift_diagnosis(dataset, sample):
    """(1) read_elevation on a destination equal to the source sample grid must return source samples or their
    bilinear averages; (2) the shift that best explains the Seoul grid's elevations."""
    from rasterio.transform import from_origin
    from antiflood.data import read_elevation
    res = 1 / 3600
    identity = {}
    west, north = 127.0 + 100 * res, 37.6  # destination centres fall half way between source samples
    dst = np.full((50, 60), np.nan)
    read_elevation(dataset, dst, from_origin(west, north, res, res), "EPSG:4326")
    rows, cols = np.indices(dst.shape)
    lon, lat = west + (cols + .5) * res, north - (rows + .5) * res
    identity["abs_diff_to_bilinear_max_m"] = float(np.abs(dst - sample(lon, lat)).max())
    for name, (dr, dc) in {"nearest_sample_north_east": (-0.5, 0.5), "nearest_sample_south_west": (0.5, -0.5),
                           "nearest_sample_north_west": (-0.5, -0.5), "nearest_sample_south_east": (0.5, 0.5)}.items():
        identity[name] = float(np.abs(dst - sample(lon + dc * res, lat - dr * res)).max())
    grid = load_grid(dataset)
    r, c = np.nonzero(grid.valid)
    p = np.random.default_rng(1).choice(r.size, 4000, replace=False)
    glon, glat = centres(grid, r[p], c[p])
    v = grid.elevation[r[p], c[p]]
    fits = sorted((float(np.mean(np.abs(v - sample(glon + sc * res, glat - sr * res)))), float(sr), float(sc))
                  for sr in np.arange(-1, 1.01, 0.25) for sc in np.arange(-1, 1.01, 0.25))
    return {"identity_destination": identity,
            "seoul_grid_best_shift": {"mean_abs_m": fits[0][0], "rows_south_px": fits[0][1], "cols_east_px": fits[0][2]},
            "seoul_grid_no_shift_mean_abs_m": next(f[0] for f in fits if f[1] == 0 and f[2] == 0)}


def dem_shift_impact(dataset, patch):
    """Same rain, closed edges, no drainage: the product DEM against the pixel-aligned bilinear DEM."""
    aligned = aligned_elevation(dataset, patch.valid.shape, patch.affine)
    valid = patch.valid
    rain = np.where(valid, 0.020 / 600, 0.0)
    finals = {}
    for name, elev in (("product", patch.elevation), ("aligned", aligned)):
        g = Grid(np.where(valid, elev, 0.0), valid=valid)
        st, deepest = g.state(), 0.0
        for interval in range(6):
            deepest, _ = advance_interval(g, st, "reference", rain if interval < 3 else 0 * rain, deepest)
        finals[name] = st["depth"].reshape(valid.shape)[valid]
    a, b = finals["product"] >= 0.05, finals["aligned"] >= 0.05
    return {"elevation_abs_diff_m": {"mean": float(np.abs(patch.elevation - aligned)[valid].mean()),
                                     "max": float(np.abs(patch.elevation - aligned)[valid].max())},
            "flooded_cells_5cm": {"product": int(a.sum()), "aligned": int(b.sum())},
            "flooded_iou_5cm": float((a & b).sum() / max(1, (a | b).sum())),
            "max_depth_m": {k: float(v.max()) for k, v in finals.items()},
            "cell_depth_abs_diff_p99_m": float(np.quantile(np.abs(finals["product"] - finals["aligned"]), 0.99))}


def map_placement(grid):
    """Draw single wet cells, decode the product PNG, and locate them with the corners the map uses."""
    raster = MapRasters(grid, dataset_dir())
    shape = grid.valid.shape
    picks = [(5, 5), (shape[0] // 2, shape[1] // 2), (shape[0] - 6, shape[1] - 6), (5, shape[1] - 6)]
    corners = np.array(raster.corners)  # [[west, north], [east, north], [east, south], [west, south]]
    mx, my = transform("EPSG:4326", "EPSG:3857", corners[:, 0].tolist(), corners[:, 1].tolist())
    west, east, north, south = mx[0], mx[1], my[0], my[2]
    errors = []
    for r, c in picks:
        depth = np.zeros(shape)
        depth[r, c] = 1.0
        image = np.asarray(Image.open(BytesIO(array_png(depth, grid.valid, grid.affine))))
        ys, xs = np.nonzero(image[..., 3] > 0)
        h, w = image.shape[:2]
        px = west + (xs.mean() + 0.5) * (east - west) / w
        py = north - (ys.mean() + 0.5) * (north - south) / h
        lon, lat = transform("EPSG:3857", "EPSG:4326", [px], [py])
        clon, clat = centres(grid, np.array([r]), np.array([c]))
        ground = np.hypot((lon[0] - clon[0]) * 111320 * np.cos(np.radians(clat[0])), (lat[0] - clat[0]) * 110540)
        errors.append(float(ground))
    return {"cells": [list(p) for p in picks], "placement_error_m": errors, "pass": bool(max(errors) < CELL_M)}


def terrain_dependence(grid):
    valid = grid.valid
    elevation = np.where(valid, grid.elevation, 0.0)
    flat = np.where(valid, float(grid.elevation[valid].mean()), 0.0)
    rain = np.where(valid, 0.020 / 600, 0.0)
    out = {}
    for name, elev in (("original", elevation), ("flattened", flat)):
        g = Grid(elev, valid=valid)  # closed edges, no drainage: only terrain differs
        st, deepest = g.state(), 0.0
        for interval in range(6):
            deepest, _ = advance_interval(g, st, "reference", rain if interval < 3 else 0 * rain, deepest)
        d = st["depth"].reshape(valid.shape)[valid]
        e = grid.elevation[valid]
        low = e <= np.quantile(e, 0.1)
        rank = lambda x: np.argsort(np.argsort(x))
        out[name] = {"volume_m3": float(d.sum() * AREA), "expected_m3": float(valid.sum() * 0.060 * AREA),
                     "depth_std_m": float(d.std()), "max_depth_m": float(d.max()),
                     "share_of_volume_in_lowest_10pct_ground": float(d[low].sum() / d.sum()),
                     "spearman_depth_vs_ground": float(np.corrcoef(rank(d), rank(e))[0, 1]),
                     "final_depth": d}
    diff = np.abs(out["original"].pop("final_depth") - out["flattened"].pop("final_depth"))
    out["max_abs_difference_m"] = float(diff.max())
    o, f = out["original"], out["flattened"]
    out["pass"] = bool(o["spearman_depth_vs_ground"] < -0.3 and f["depth_std_m"] < 1e-9
                       and o["share_of_volume_in_lowest_10pct_ground"] > 0.3
                       and abs(o["volume_m3"] - o["expected_m3"]) < 1e-6 * o["expected_m3"])
    return out


def python_on_real_patch(grid):
    """Engine against the Python restatement on real terrain with the product's open ghost edges."""
    valid = grid.valid
    g = Grid(np.where(valid, grid.elevation, 0.0), valid=valid, ext=grid.boundary_elevation.reshape(-1, 4),
             drain=grid.drain)
    tiles = TileGrid(grid)
    # The engine reads neighbour rows of valid cells only.
    rows = np.flatnonzero(valid.ravel())
    same_neighbours = bool(np.array_equal(tiles.neighbours[rows], neighbours_of(valid)[rows]))
    st = g.state()
    rng = np.random.default_rng(3)
    st["depth"][g.cells] = rng.uniform(0, 0.05, g.cells.size)
    py = st["depth"].tolist()
    elev, ext, nb, cells = g.elevation.tolist(), g.ext.tolist(), g.nb.tolist(), g.cells.tolist()
    rain = np.where(valid.ravel(), 0.015 / 600, 0.0)
    worst, boundary_engine, boundary_py = 0.0, 0.0, 0.0
    for _ in range(25):
        b = g.step("reference", st, rain, 2.0)
        py, _, _, bnd, _ = py_step(elev, ext, py, rain.tolist(), g.drain.tolist(), nb, cells, 2.0)
        worst = max(worst, float(np.abs(st["depth"] - np.array(py)).max()))
        boundary_engine += b[2]
        boundary_py += bnd
    return {"cells": int(g.cells.size), "steps": 25, "tiles_neighbours_equal_independent": same_neighbours,
            "max_abs_difference_m": worst, "boundary_outflow_engine_m3": boundary_engine,
            "boundary_outflow_python_m3": boundary_py,
            "pass": bool(same_neighbours and worst == 0.0 and abs(boundary_engine - boundary_py) <= 1e-12 * boundary_py and boundary_py > 0)}


def main():
    dataset = dataset_dir()
    sample = dem_sampler(dataset)
    _, fidelity = dem_fidelity(dataset, sample)
    patch = load_grid(dataset, bounds=PATCH, boundary="open", drainage="uniform", use_drain_raster=False)
    results = {"dem_fidelity": fidelity, "patch_bounds": PATCH, "patch_shape": list(patch.valid.shape),
               "map_placement": map_placement(patch), "terrain_dependence": terrain_dependence(patch),
               "python_on_real_patch": python_on_real_patch(patch),
               "dem_shift_diagnosis": dem_shift_diagnosis(dataset, sample),
               "dem_shift_impact_on_patch": dem_shift_impact(dataset, patch)}
    results["all_pass"] = all(v["pass"] for v in results.values() if isinstance(v, dict) and "pass" in v)
    write("q1_real_dem.json", results)
    for key, value in results.items():
        print(key, value)


if __name__ == "__main__":
    main()
