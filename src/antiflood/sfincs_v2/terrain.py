"""Reconstruct a 5 m terrain for the Seoul SFINCS domain from NGII 1:5,000 contours and spot heights.

The surface is QGIS TIN interpolation (qgis:tininterpolation, linear) with contours as structure lines and spot
heights as points, run tile by tile through qgis_process. It is an interpolation of map heights, not a 5 m survey
DEM. FABDEM fills only pixels without TIN support (outside the triangulation, inside river water polygons far from
any input, or far from all inputs) and every such pixel is marked in the source mask. No depression filling.

Run in WSL with the SFINCS venv and QGIS installed (qgis_process on PATH):
    python -m antiflood.sfincs_v2.terrain
"""

import hashlib
import json
import os
import resource
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin, rowcol

from .config import CELL_M, CRS_EPSG, raw_root, static_root

PIXEL_M = 5.0
INPUT_MARGIN_M = 1000.0  # inputs beyond the domain edge, so edge triangles rest on real data
TILE_PX = 1000  # 5 km core
PAD_PX = 400  # 2 km of inputs around each core; only the core is kept. 600 m left seams on the flat west side
SUPPORT_MAX_M = 300.0  # TIN pixels farther than this from every input fall back to FABDEM
RIVER_SUPPORT_M = 30.0  # inside river water polygons, TIN needs an input this close
VALUE_RANGE_M = (-10.0, 1000.0)
NODATA = -9999.0
SOURCE_NODATA, SOURCE_TIN, SOURCE_FABDEM = 0, 1, 2
SRC_CRS = "EPSG:5179"
HOLDOUT_FRACTION = 0.1
HOLDOUT_SEED = 20221208
# Representative places for comparison (WGS 84 lon, lat).
PLACES = {
    "Gangnam Station": (127.0276, 37.4979),
    "Daerim lowland (Dorimcheon)": (126.8958, 37.4925),
    "Han River at Banpo": (126.9960, 37.5130),
    "Gwanaksan": (126.9637, 37.4446),
}
PLACE_HALF_M = 1500.0


def out_dir(dataset):
    return static_root(dataset) / "terrain"


def work_dir():
    # SQLite (GeoPackage) on a Windows mount is unreliable, so intermediates stay on the Linux file system.
    return Path(os.getenv("ANTIFLOOD_TERRAIN_WORK", Path.home() / ".cache" / "antiflood" / "terrain"))


def sha256(path, chunk=1 << 24):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def sources(dataset):
    raw = raw_root(dataset)
    return {"contours": sorted((raw / "contours").glob("*.zip")),
            "spot_heights": sorted((raw / "spot_heights").glob("*.zip")),
            "river": sorted((raw / "river").glob("N3A_E0032111*.zip"))}


def shp_in(zip_path):
    import zipfile

    name = next(n for n in zipfile.ZipFile(zip_path).namelist() if n.lower().endswith(".shp"))
    return f"/vsizip/{zip_path}/{name}"


class Grid5m:
    """5 m lattice sharing the origin of the 30 m WCA2D/SFINCS grid, so 6 x 6 pixels make one cell."""

    def __init__(self, coarse):
        factor = int(round(CELL_M / PIXEL_M))
        self.west, self.south = coarse.x0, coarse.y0
        self.nx, self.ny = coarse.nx * factor, coarse.ny * factor
        self.north = self.south + self.ny * PIXEL_M
        self.east = self.west + self.nx * PIXEL_M
        self.transform = from_origin(self.west, self.north, PIXEL_M, PIXEL_M)
        self.coarse = coarse

    def window_bounds(self, row0, col0, rows, cols):
        x0 = self.west + col0 * PIXEL_M
        y1 = self.north - row0 * PIXEL_M
        return x0, y1 - rows * PIXEL_M, x0 + cols * PIXEL_M, y1


def domain():
    from .prepare import domain_grid

    coarse, region = domain_grid()
    return Grid5m(coarse), region


# --------------------------------------------------------------------------- inputs

def _read(path, bbox, columns):
    import geopandas as gpd

    frame = gpd.read_file(shp_in(path), bbox=bbox, columns=columns, encoding="cp949", engine="pyogrio")
    return frame.set_crs(SRC_CRS, allow_override=True)


def _key_xy(geoms):
    import shapely

    xy = shapely.get_coordinates(geoms)
    return np.round(xy, 2)


def normalize_inputs(dataset, region, cache):
    """Read, reproject and clean contours and spot heights; cache them as a GeoPackage keyed on the source hashes."""
    import geopandas as gpd
    import pandas as pd
    import shapely
    from shapely.geometry import box
    from rasterio.warp import transform_bounds

    files = sources(dataset)
    hashes = {kind: [{"file": p.name, "bytes": p.stat().st_size, "sha256": sha256(p)} for p in paths]
              for kind, paths in files.items()}
    key = hashlib.sha256(json.dumps([hashes, INPUT_MARGIN_M, VALUE_RANGE_M, region.wkt[:2000]]).encode()).hexdigest()[:16]
    gpkg, qc_path = cache / f"inputs_{key}.gpkg", cache / f"inputs_{key}.json"
    if gpkg.exists() and qc_path.exists():
        qc = json.loads(qc_path.read_text())
        return (gpd.read_file(gpkg, layer="contours"), gpd.read_file(gpkg, layer="spot_heights"),
                gpd.read_file(gpkg, layer="river"), qc)

    area = region.buffer(INPUT_MARGIN_M)
    bbox = transform_bounds(f"EPSG:{CRS_EPSG}", SRC_CRS, *area.bounds, densify_pts=50)
    qc = {"sources": hashes, "input_area": f"domain + {INPUT_MARGIN_M:.0f} m", "value_range_m": VALUE_RANGE_M}

    def clean(frame, field, kind):
        stats = {"read": int(len(frame))}
        frame = frame.to_crs(epsg=CRS_EPSG)
        frame = frame[frame.intersects(area)]
        stats["in_area"] = int(len(frame))
        frame = frame.explode(index_parts=False, ignore_index=True)
        frame = frame[~(frame.geometry.isna() | frame.geometry.is_empty)]
        bad_geom = ~frame.geometry.is_valid
        if kind == "contours":  # a line needs two distinct vertices
            bad_geom |= shapely.length(frame.geometry.values) <= 0
        stats["invalid_geometry_dropped"] = int(bad_geom.sum())
        frame = frame[~bad_geom]
        value = pd.to_numeric(frame[field], errors="coerce")
        bad_value = ~np.isfinite(value) | (value < VALUE_RANGE_M[0]) | (value > VALUE_RANGE_M[1])
        stats["invalid_value_dropped"] = int(bad_value.sum())
        stats["zero_value_kept"] = int((value == 0).sum())
        frame = frame[~bad_value].assign(z=value[~bad_value].astype("float64"))
        wkb = shapely.to_wkb(shapely.normalize(frame.geometry.values), output_dimension=2)
        frame = frame.assign(_g=[hashlib.md5(b).digest() for b in wkb])
        groups = frame.groupby("_g")["z"].agg(["nunique", "size"])
        conflict = groups.index[groups["nunique"] > 1]
        stats["duplicate_geometry_removed"] = int((groups["size"] - 1)[groups["nunique"] == 1].sum())
        stats["conflicting_duplicates_dropped"] = int(groups.loc[conflict, "size"].sum())
        frame = frame[~frame["_g"].isin(set(conflict))].drop_duplicates("_g").drop(columns="_g")
        stats["kept"] = int(len(frame))
        return frame.reset_index(drop=True), stats

    contours = []
    for path in files["contours"]:
        contours.append(_read(path, bbox, ["CONT", "DIVI", "SCLS"]))
    contours, qc["contours"] = clean(pd.concat(contours, ignore_index=True), "CONT", "contours")
    qc["contours"]["by_type"] = {str(k): int(v) for k, v in contours["DIVI"].value_counts().items()}
    qc["contours"]["off_2_5m_interval"] = int((np.abs(contours["z"] / 2.5 - np.round(contours["z"] / 2.5)) > 1e-6).sum())
    spots = pd.concat([_read(p, bbox, ["NUME"]) for p in files["spot_heights"]], ignore_index=True)
    spots, qc["spot_heights"] = clean(spots, "NUME", "spot_heights")

    # Vertices shared by inputs with different heights (touching contours, spot height on a contour).
    xy_c = _key_xy(contours.geometry.values)
    counts = shapely.get_num_coordinates(contours.geometry.values)
    z_c = np.repeat(contours["z"].to_numpy(), counts)
    xy_s = _key_xy(spots.geometry.values)
    vertices = pd.DataFrame({"x": np.r_[xy_c[:, 0], xy_s[:, 0]], "y": np.r_[xy_c[:, 1], xy_s[:, 1]],
                             "z": np.r_[z_c, spots["z"].to_numpy()]})
    spread = vertices.groupby(["x", "y"])["z"].agg(["min", "max"])
    clash = spread[(spread["max"] - spread["min"]) > 0.01]
    qc["conflicting_vertices"] = {"locations": int(len(clash)),
                                  "max_difference_m": float((clash["max"] - clash["min"]).max()) if len(clash) else 0.0,
                                  "handling": "kept; the TIN keeps the first height inserted at a location"}
    qc["vertices"] = {"contour": int(len(xy_c)), "spot": int(len(xy_s))}

    river = pd.concat([_read(p, bbox, []) for p in files["river"]], ignore_index=True) if files["river"] else None
    if river is not None:
        river = river.to_crs(epsg=CRS_EPSG)
        river = river[river.intersects(area)].reset_index(drop=True)
        river = river.assign(geometry=river.geometry.make_valid())
        qc["river_polygons"] = int(len(river))

    cache.mkdir(parents=True, exist_ok=True)
    contours[["z", "DIVI", "SCLS", "geometry"]].to_file(gpkg, layer="contours", engine="pyogrio")
    spots[["z", "geometry"]].to_file(gpkg, layer="spot_heights", engine="pyogrio")
    (river if river is not None else gpd.GeoDataFrame(geometry=[], crs=CRS_EPSG)).to_file(gpkg, layer="river", engine="pyogrio")
    qc_path.write_text(json.dumps(qc, indent=1))
    return gpd.read_file(gpkg, layer="contours"), gpd.read_file(gpkg, layer="spot_heights"), gpd.read_file(gpkg, layer="river"), qc


# --------------------------------------------------------------------------- TIN tiles

def tiles(grid):
    out = []
    for row0 in range(0, grid.ny, TILE_PX):
        for col0 in range(0, grid.nx, TILE_PX):
            out.append((row0, col0, min(TILE_PX, grid.ny - row0), min(TILE_PX, grid.nx - col0)))
    return out


def padded(grid, tile):
    row0, col0, rows, cols = tile
    return grid.window_bounds(row0 - PAD_PX, col0 - PAD_PX, rows + 2 * PAD_PX, cols + 2 * PAD_PX)


def write_tile_inputs(path, contours, spots, bounds, exclude=None):
    """Contours clipped to the padded tile as LineString Z and spot heights as Point Z (z = map height)."""
    import geopandas as gpd
    import shapely

    xmin, ymin, xmax, ymax = bounds
    lines = contours.iloc[contours.sindex.query(shapely.box(*bounds))]
    clipped = shapely.clip_by_rect(lines.geometry.values, xmin, ymin, xmax, ymax)
    keep = ~shapely.is_empty(clipped)
    clipped = shapely.force_3d(clipped[keep], lines["z"].to_numpy()[keep])
    parts = gpd.GeoDataFrame(geometry=clipped, crs=CRS_EPSG).explode(index_parts=False, ignore_index=True)
    parts = parts[parts.geom_type == "LineString"]
    points = spots.iloc[spots.sindex.query(shapely.box(*bounds))]
    if exclude is not None:
        points = points[~points.index.isin(exclude)]
    points = gpd.GeoDataFrame(geometry=shapely.force_3d(points.geometry.values, points["z"].to_numpy()), crs=CRS_EPSG)
    if path.exists():
        path.unlink()
    if len(parts):
        parts.to_file(path, layer="contours", engine="pyogrio")
    if len(points):
        points.to_file(path, layer="spot_heights", engine="pyogrio")
    return len(parts), len(points)


def qgis_env():
    """QGIS embeds the system Python; a venv on PATH or PYTHONPATH hides its qgis package."""
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME")}
    venv = os.environ.get("VIRTUAL_ENV")
    if venv:
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if not p.startswith(venv))
    env["QT_QPA_PLATFORM"] = "offscreen"
    return env


def run_tin(inputs, bounds, output, n_lines, n_points):
    """qgis:tininterpolation; value from geometry Z (valueSource 1); contours as structure lines (type 1).

    QGIS 3.34 writes an ESRI ASCII grid with pixel values at cell centres, whatever the extension.
    """
    layers = []
    if n_lines:
        layers.append(f"{inputs}|layername=contours::~::1::~::-1::~::1")
    if n_points:
        layers.append(f"{inputs}|layername=spot_heights::~::1::~::-1::~::0")
    xmin, ymin, xmax, ymax = bounds
    cmd = ["qgis_process", "run", "qgis:tininterpolation", "--",
           f"INTERPOLATION_DATA={'::|::'.join(layers)}", "METHOD=0",
           f"EXTENT={xmin},{xmax},{ymin},{ymax} [EPSG:{CRS_EPSG}]", f"PIXEL_SIZE={PIXEL_M}", f"OUTPUT={output}"]
    done = subprocess.run(cmd, capture_output=True, text=True, env=qgis_env())
    if done.returncode != 0 or not Path(output).exists():
        raise RuntimeError(f"qgis_process failed for {output}:\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")


def read_tile(path, grid, bounds):
    """Read a TIN tile and check that its pixels sit on the 5 m lattice."""
    with rasterio.open(path) as src:
        values = src.read(1).astype(np.float32)
        t = src.transform
        nodata = src.nodata
    xmin, ymin, xmax, ymax = bounds
    if abs(t.a - PIXEL_M) > 1e-6 or abs(t.c - xmin) > 1e-3 or abs(t.f - ymax) > 1e-3:
        raise ValueError(f"{path}: transform {t} is not on the 5 m lattice at {bounds}")
    if nodata is not None:
        values[values == nodata] = np.nan
    values[(values < VALUE_RANGE_M[0] - 1) | (values > VALUE_RANGE_M[1] + 1)] = np.nan
    return values


def build_tin(grid, contours, spots, work, workers):
    tdir = work / f"tiles_{TILE_PX}_{PAD_PX}"
    tdir.mkdir(parents=True, exist_ok=True)
    tin = np.full((grid.ny, grid.nx), np.nan, dtype=np.float32)
    all_tiles = tiles(grid)
    padded_tiles = {}

    def one(index_tile):
        index, tile = index_tile
        bounds = padded(grid, tile)
        inputs, output = tdir / f"t{index:03d}.gpkg", tdir / f"t{index:03d}.asc"
        if not output.exists():
            n_lines, n_points = write_tile_inputs(inputs, contours, spots, bounds)
            if n_lines + n_points < 3:
                return index, tile, bounds, None, 0.0
            start = time.perf_counter()
            run_tin(inputs, bounds, output.with_suffix(".part.asc"), n_lines, n_points)
            os.replace(output.with_suffix(".part.asc"), output)
            return index, tile, bounds, output, time.perf_counter() - start
        return index, tile, bounds, output, 0.0

    seconds = []
    with ThreadPoolExecutor(workers) as pool:
        for index, tile, bounds, output, elapsed in pool.map(one, enumerate(all_tiles)):
            seconds.append(elapsed)
            if output is None:
                continue
            values = read_tile(output, grid, bounds)
            padded_tiles[index] = (tile, values)
            row0, col0, rows, cols = tile
            tin[row0:row0 + rows, col0:col0 + cols] = values[PAD_PX:PAD_PX + rows, PAD_PX:PAD_PX + cols]
            print(f"tile {index + 1}/{len(all_tiles)} {elapsed:.0f} s", flush=True)
    seams = seam_check(grid, padded_tiles)
    return tin, {"tiles": len(all_tiles), "tile_core_px": TILE_PX, "pad_px": PAD_PX,
                 "tin_seconds_total": round(sum(seconds), 1), "seams": seams}


def seam_check(grid, padded_tiles):
    """Where a tile's padding overlaps a neighbour's core, both TINs were computed; compare them near the edge."""
    by_pos = {(t[0], t[1]): (t, v) for t, v in padded_tiles.values()}
    diffs = []
    band = 20  # pixels on each side of the shared edge
    for (row0, col0), (tile, values) in by_pos.items():
        rows, cols = tile[2], tile[3]
        right = by_pos.get((row0, col0 + TILE_PX))
        if right is not None:
            # right edge of this core: this tile's padding vs the neighbour's core
            mine = values[PAD_PX:PAD_PX + rows, PAD_PX + cols:PAD_PX + cols + band]
            theirs = right[1][PAD_PX:PAD_PX + rows, PAD_PX:PAD_PX + band]
            diffs.append(np.abs(mine - theirs)[np.isfinite(mine) & np.isfinite(theirs)])
        below = by_pos.get((row0 + TILE_PX, col0))
        if below is not None:
            mine = values[PAD_PX + rows:PAD_PX + rows + band, PAD_PX:PAD_PX + cols]
            theirs = below[1][PAD_PX:PAD_PX + band, PAD_PX:PAD_PX + cols]
            diffs.append(np.abs(mine - theirs)[np.isfinite(mine) & np.isfinite(theirs)])
    d = np.concatenate(diffs) if diffs else np.array([0.0])
    return {"compared_pixels": int(d.size), "band_px": band, "max_abs_m": float(d.max()),
            "p99_abs_m": float(np.percentile(d, 99)), "share_above_1cm": float((d > 0.01).mean())}


# --------------------------------------------------------------------------- support, fallback, outputs

def support_distance(grid, contours, spots):
    """Distance (m) from each pixel centre to the nearest pixel holding a contour or spot height."""
    from scipy.ndimage import distance_transform_edt

    shapes = [(g, 1) for g in contours.geometry.values] + [(g, 1) for g in spots.geometry.values]
    hit = rasterize(shapes, out_shape=(grid.ny, grid.nx), transform=grid.transform, all_touched=True, dtype="uint8")
    return (distance_transform_edt(hit == 0) * PIXEL_M).astype(np.float32)


def fabdem_5m(dataset, grid):
    from .. import data as legacy

    out = np.full((grid.ny, grid.nx), np.nan)
    legacy.read_elevation(Path(dataset), out, grid.transform, legacy.SEOUL_CRS)
    return out.astype(np.float32)


def write_tif(path, array, grid, dtype, nodata, tags):
    profile = {"driver": "GTiff", "dtype": dtype, "nodata": nodata, "width": grid.nx, "height": grid.ny, "count": 1,
               "crs": f"EPSG:{CRS_EPSG}", "transform": grid.transform, "compress": "deflate", "tiled": True,
               "blockxsize": 512, "blockysize": 512, "BIGTIFF": "IF_SAFER"}
    if dtype == "float32":
        profile["predictor"] = 3
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(array.astype(dtype), 1)
        dst.update_tags(**{k: str(v) for k, v in tags.items()})


def sample(array, grid, xy):
    rows, cols = rowcol(grid.transform, xy[:, 0], xy[:, 1])
    rows, cols = np.asarray(rows), np.asarray(cols)
    ok = (rows >= 0) & (rows < grid.ny) & (cols >= 0) & (cols < grid.nx)
    values = np.full(len(xy), np.nan, dtype=np.float64)
    values[ok] = array[rows[ok], cols[ok]]
    return values


def error_stats(error):
    error = error[np.isfinite(error)]
    if not error.size:
        return {"n": 0}
    return {"n": int(error.size), "mean_m": float(error.mean()), "rmse_m": float(np.sqrt((error ** 2).mean())),
            "mae_m": float(np.abs(error).mean()), "p95_abs_m": float(np.percentile(np.abs(error), 95)),
            "max_abs_m": float(np.abs(error).max())}


def place_xy(name):
    from pyproj import Transformer

    lon, lat = PLACES[name]
    return Transformer.from_crs("EPSG:4326", f"EPSG:{CRS_EPSG}", always_xy=True).transform(lon, lat)


def holdout(grid, contours, spots, work, fabdem):
    """Leave 10 % of spot heights out of the tiles holding the comparison places and compare at those points.

    Same-source check of the reconstruction, not an independent accuracy assessment.
    """
    rng = np.random.default_rng(HOLDOUT_SEED)
    hdir = work / "holdout"
    hdir.mkdir(parents=True, exist_ok=True)
    result = {}
    for name in PLACES:
        x, y = place_xy(name)
        row, col = rowcol(grid.transform, x, y)
        tile = next(t for t in tiles(grid) if t[0] <= row < t[0] + t[2] and t[1] <= col < t[1] + t[3])
        core = grid.window_bounds(*tile)
        bounds = padded(grid, tile)
        sx, sy = spots.geometry.x.to_numpy(), spots.geometry.y.to_numpy()
        inside = np.flatnonzero((sx >= core[0]) & (sx < core[2]) & (sy >= core[1]) & (sy < core[3]))
        held = rng.choice(inside, size=max(1, int(len(inside) * HOLDOUT_FRACTION)), replace=False)
        stem = hdir / f"{name.split()[0].lower()}_{tile[0]}_{tile[1]}"
        n_lines, n_points = write_tile_inputs(stem.with_suffix(".gpkg"), contours, spots, bounds, exclude=set(held))
        output = stem.with_suffix(".asc")
        run_tin(stem.with_suffix(".gpkg"), bounds, output, n_lines, n_points)
        values = read_tile(output, grid, bounds)
        local = from_origin(bounds[0], bounds[3], PIXEL_M, PIXEL_M)
        r, c = rowcol(local, sx[held], sy[held])
        predicted = values[np.asarray(r), np.asarray(c)]
        truth = spots["z"].to_numpy()[held]
        xy = np.c_[sx[held], sy[held]]
        result[name] = {"tile_rows_cols": list(tile), "spot_heights_in_tile": int(len(inside)),
                        "held_out": int(len(held)), "tin_minus_spot": error_stats(predicted - truth),
                        "fabdem_minus_spot": error_stats(sample(fabdem, grid, xy) - truth)}
    return result


def input_agreement(grid, dem, source, contours, spots):
    """DEM value at the pixel holding each input vertex minus the input height (inputs inside the domain)."""
    import shapely

    xy_s = np.c_[spots.geometry.x.to_numpy(), spots.geometry.y.to_numpy()]
    xy_c = shapely.get_coordinates(contours.geometry.values)
    z_c = np.repeat(contours["z"].to_numpy(), shapely.get_num_coordinates(contours.geometry.values))
    out = {}
    for label, xy, z in (("spot_heights", xy_s, spots["z"].to_numpy()), ("contour_vertices", xy_c, z_c)):
        on_tin = sample(source.astype(np.float32), grid, xy) == SOURCE_TIN
        out[label] = error_stats(sample(dem, grid, xy)[on_tin] - z[on_tin])
    return out


def compare_fabdem(grid, dem, source, fabdem, inside):
    """Block means of the 5 m DEM on the 30 m grid against FABDEM read onto the same 30 m grid."""
    f = int(round(CELL_M / PIXEL_M))
    ny, nx = grid.ny // f, grid.nx // f

    def block(a):
        return np.nanmean(a[:ny * f, :nx * f].reshape(ny, f, nx, f), axis=(1, 3))

    tin_only = np.where(source == SOURCE_TIN, dem, np.nan)
    with np.errstate(all="ignore"):
        dem30, fab30 = block(tin_only), block(fabdem)
        full = block((source == SOURCE_TIN).astype(np.float32)) == 1
    inside30 = inside[::f, ::f][:ny, :nx]
    diff = (fab30 - dem30)[full & inside30 & np.isfinite(fab30)]
    stats = {"cells": int(diff.size), "mean_m": float(diff.mean()), "median_m": float(np.median(diff)),
             "std_m": float(diff.std()), "p05_m": float(np.percentile(diff, 5)), "p95_m": float(np.percentile(diff, 95)),
             "mean_abs_m": float(np.abs(diff).mean())}
    return stats, dem30, fab30


# --------------------------------------------------------------------------- previews

def hillshade(z, cell, azimuth=315.0, altitude=45.0):
    gy, gx = np.gradient(np.where(np.isfinite(z), z, np.nanmean(z)), cell)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gx, gy)
    az, alt = np.radians(360.0 - azimuth + 90.0), np.radians(altitude)
    shade = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect)
    return np.where(np.isfinite(z), shade, np.nan)


def slope_deg(z, cell):
    gy, gx = np.gradient(z, cell)
    return np.degrees(np.arctan(np.hypot(gx, gy)))


def previews(path, grid, dem, source, support, fabdem, dem30, fab30, region, contours, spots):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    path.mkdir(parents=True, exist_ok=True)
    step = 4  # 20 m display pixels for the whole domain
    view = dem[::step, ::step]
    extent_km = [grid.west / 1000, grid.east / 1000, grid.south / 1000, grid.north / 1000]
    outline = region.boundary

    def draw_outline(ax):
        for line in getattr(outline, "geoms", [outline]):
            x, y = line.xy
            ax.plot(np.asarray(x) / 1000, np.asarray(y) / 1000, color="black", lw=0.6)

    def save(fig, name):
        fig.savefig(path / name, dpi=150, bbox_inches="tight")
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 8.5))
    im = ax.imshow(view, extent=extent_km, cmap="terrain", vmin=0, vmax=np.nanpercentile(view, 99.5))
    draw_outline(ax)
    ax.set(title="Reconstructed terrain, 5 m (shown at 20 m)", xlabel="Easting (km, EPSG:5181)", ylabel="Northing (km)")
    fig.colorbar(im, ax=ax, shrink=0.8, label="Elevation (m)")
    save(fig, "elevation.png")

    fig, ax = plt.subplots(figsize=(10, 8.5))
    ax.imshow(hillshade(dem, PIXEL_M)[::step, ::step], extent=extent_km, cmap="gray", vmin=-0.2, vmax=1)
    draw_outline(ax)
    ax.set(title="Hillshade of the reconstructed terrain (5 m, shown at 20 m)", xlabel="Easting (km)", ylabel="Northing (km)")
    save(fig, "hillshade.png")

    fig, ax = plt.subplots(figsize=(10, 8.5))
    im = ax.imshow(slope_deg(dem, PIXEL_M)[::step, ::step], extent=extent_km, cmap="magma", vmin=0, vmax=30)
    draw_outline(ax)
    ax.set(title="Slope of the reconstructed terrain", xlabel="Easting (km)", ylabel="Northing (km)")
    fig.colorbar(im, ax=ax, shrink=0.8, label="Slope (degrees)")
    save(fig, "slope.png")

    fig, axes = plt.subplots(1, 2, figsize=(16, 7))
    im = axes[0].imshow(fab30 - dem30, extent=extent_km, cmap="RdBu_r", vmin=-10, vmax=10)
    draw_outline(axes[0])
    axes[0].set(title="FABDEM minus reconstructed terrain (30 m block means, TIN pixels only)", xlabel="Easting (km)")
    fig.colorbar(im, ax=axes[0], shrink=0.8, label="Difference (m)")
    colors = np.array([[1, 1, 1], [0.75, 0.75, 0.75], [0.85, 0.35, 0.1]])
    axes[1].imshow(colors[source[::step, ::step]], extent=extent_km)
    draw_outline(axes[1])
    axes[1].set(title="Source: grey TIN, orange FABDEM fallback, white no data", xlabel="Easting (km)")
    save(fig, "difference_fabdem.png")

    fig, axes = plt.subplots(1, 2, figsize=(16, 7))
    im = axes[0].imshow(np.minimum(support[::step, ::step], 500), extent=extent_km, cmap="viridis")
    draw_outline(axes[0])
    axes[0].set(title="Distance to the nearest height input (m, capped at 500)", xlabel="Easting (km)")
    fig.colorbar(im, ax=axes[0], shrink=0.8)
    import shapely

    xy = np.r_[shapely.get_coordinates(contours.geometry.values)[::5], np.c_[spots.geometry.x, spots.geometry.y]]
    km = 1000.0
    h, xe, ye = np.histogram2d(xy[:, 0], xy[:, 1], bins=[np.arange(grid.west, grid.east + km, km),
                                                        np.arange(grid.south, grid.north + km, km)])
    im = axes[1].imshow(np.log10(h.T[::-1] + 1), extent=extent_km, cmap="cividis")
    draw_outline(axes[1])
    axes[1].set(title="Input density, log10(1 + inputs per km²)\n(every 5th contour vertex + spot heights)", xlabel="Easting (km)")
    fig.colorbar(im, ax=axes[1], shrink=0.8)
    save(fig, "input_support.png")

    fig, axes = plt.subplots(len(PLACES), 3, figsize=(15, 5 * len(PLACES)))
    for row, name in enumerate(PLACES):
        x, y = place_xy(name)
        r, c = rowcol(grid.transform, x, y)
        half = int(PLACE_HALF_M / PIXEL_M)
        win = (slice(max(r - half, 0), r + half), slice(max(c - half, 0), c + half))
        z5, f5 = dem[win], fabdem[win]
        lo, hi = np.nanpercentile(np.r_[z5.ravel(), f5.ravel()], [1, 99])
        ext = [-PLACE_HALF_M / 1000, PLACE_HALF_M / 1000, -PLACE_HALF_M / 1000, PLACE_HALF_M / 1000]
        for col, (title, z) in enumerate((("FABDEM 30 m (EGM2008), resampled", f5), ("Reconstructed 5 m (TIN)", z5))):
            ax = axes[row, col]
            ax.imshow(hillshade(z, PIXEL_M), extent=ext, cmap="gray", vmin=-0.2, vmax=1)
            im = ax.imshow(z, extent=ext, cmap="terrain", vmin=lo, vmax=hi, alpha=0.55)
            ax.set(title=f"{name}: {title}", xlabel="km from centre")
            fig.colorbar(im, ax=ax, shrink=0.75, label="m")
        im = axes[row, 2].imshow(f5 - z5, extent=ext, cmap="RdBu_r", vmin=-8, vmax=8)
        axes[row, 2].set(title=f"{name}: FABDEM minus reconstructed")
        fig.colorbar(im, ax=axes[row, 2], shrink=0.75, label="m")
    save(fig, "comparison_fabdem.png")


# --------------------------------------------------------------------------- pipeline

def software_versions():
    versions = {"qgis_process": subprocess.run(["qgis_process", "--version"], capture_output=True, text=True,
                                                env=qgis_env()).stdout.strip().splitlines()[:5]}
    import geopandas
    import pyogrio
    import scipy
    import shapely

    versions.update({"gdal": rasterio.__gdal_version__, "rasterio": rasterio.__version__, "geopandas": geopandas.__version__,
                     "pyogrio": pyogrio.__version__, "shapely": shapely.__version__, "numpy": np.__version__,
                     "scipy": scipy.__version__})
    return versions


def build(dataset=None, *, workers=6, skip_holdout=False):
    from .. import data as legacy

    started = time.perf_counter()
    dataset = Path(dataset or legacy.dataset_dir())
    out, work = out_dir(dataset), work_dir()
    out.mkdir(parents=True, exist_ok=True)
    grid, region = domain()
    print(f"grid {grid.nx} x {grid.ny} px at {PIXEL_M} m; origin {grid.west}, {grid.north}", flush=True)

    t0 = time.perf_counter()
    contours, spots, river, qc = normalize_inputs(dataset, region, work)
    timing = {"inputs_s": round(time.perf_counter() - t0, 1)}
    if len(river):
        # Spot heights inside river water polygons sit on bridge decks and piers, not on the ground.
        on_water = spots.geometry.within(river.geometry.union_all())
        qc["spot_heights"]["inside_river_polygon_excluded"] = int(on_water.sum())
        spots = spots[~on_water].reset_index(drop=True)
    print(f"inputs: {len(contours)} contour lines, {len(spots)} spot heights", flush=True)

    t0 = time.perf_counter()
    tin, tin_info = build_tin(grid, contours, spots, work, workers)
    timing["tin_s"] = round(time.perf_counter() - t0, 1)

    t0 = time.perf_counter()
    support = support_distance(grid, contours, spots)
    fabdem = fabdem_5m(dataset, grid)
    in_river = np.zeros_like(support, dtype=bool)
    if len(river):
        in_river = rasterize([(g, 1) for g in river.geometry.values], out_shape=support.shape,
                             transform=grid.transform, dtype="uint8").astype(bool)
    use_tin = np.isfinite(tin) & (support <= SUPPORT_MAX_M) & ~(in_river & (support > RIVER_SUPPORT_M))
    source = np.where(use_tin, SOURCE_TIN, np.where(np.isfinite(fabdem), SOURCE_FABDEM, SOURCE_NODATA)).astype(np.uint8)
    dem = np.where(source == SOURCE_TIN, tin, np.where(source == SOURCE_FABDEM, fabdem, np.nan)).astype(np.float32)
    inside = rasterize([region], out_shape=dem.shape, transform=grid.transform).astype(bool)
    timing["support_fallback_s"] = round(time.perf_counter() - t0, 1)

    t0 = time.perf_counter()
    agreement = input_agreement(grid, dem, source, contours, spots)
    fab_stats, dem30, fab30 = compare_fabdem(grid, dem, source, fabdem, inside)
    held = {} if skip_holdout else holdout(grid, contours, spots, work, fabdem)
    timing["evaluation_s"] = round(time.perf_counter() - t0, 1)

    counts = {k: int(((source == v) & inside).sum()) for k, v in
              (("nodata", SOURCE_NODATA), ("tin", SOURCE_TIN), ("fabdem", SOURCE_FABDEM))}
    total = int(inside.sum())
    fallback_reason = {
        "tin_nodata": int((~np.isfinite(tin) & inside).sum()),
        "support_beyond_max": int((np.isfinite(tin) & (support > SUPPORT_MAX_M) & inside).sum()),
        "river_without_input": int((np.isfinite(tin) & (support <= SUPPORT_MAX_M) & in_river & (support > RIVER_SUPPORT_M) & inside).sum()),
    }
    support_in = support[inside]
    t0 = time.perf_counter()
    tags = {"units": "m", "horizontal_crs": f"EPSG:{CRS_EPSG}",
            "vertical_datum": "TIN pixels: NGII map heights (datum not stated in the source; presumed Korean MSL, unconfirmed). "
                              "FABDEM pixels: EGM2008. See terrain_source_mask_5m.tif",
            "method": "QGIS qgis:tininterpolation linear; contours structure lines, spot heights points",
            "note": "interpolated from 1:5,000 map contours and spot heights; not a 5 m survey DEM"}
    write_tif(out / "dem_reconstructed_5m.tif", np.where(np.isfinite(dem), dem, NODATA), grid, "float32", NODATA, tags)
    write_tif(out / "terrain_source_mask_5m.tif", source, grid, "uint8", None,
              {"values": "0 no data, 1 TIN from contours and spot heights, 2 FABDEM V1-2 bilinear fallback"})
    write_tif(out / "terrain_support_distance_5m.tif", support, grid, "float32", None,
              {"units": "m", "meaning": "distance from pixel centre to nearest 5 m pixel holding a contour or spot height; "
                                        "not an error or accuracy estimate"})
    previews(out / "previews", grid, dem, source, support, fabdem, dem30, fab30, region, contours, spots)
    timing["outputs_s"] = round(time.perf_counter() - t0, 1)
    timing["total_s"] = round(time.perf_counter() - started, 1)

    peak = {"self_max_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
            "qgis_process_max_rss_mb": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 1)}
    metadata = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "product": "dem_reconstructed_5m.tif",
        "description": "5 m terrain interpolated from NGII 1:5,000 continuous digital topographic map contours and spot heights",
        "grid": {"crs": f"EPSG:{CRS_EPSG}", "pixel_m": PIXEL_M, "width": grid.nx, "height": grid.ny,
                 "west": grid.west, "north": grid.north, "east": grid.east, "south": grid.south,
                 "alignment": "same origin as the 30 m SFINCS/WCA2D grid (6 x 6 pixels per cell)",
                 "domain": "Seoul administrative boundary + 2000 m (prepare.domain_grid)"},
        "vertical": {"units": "m", "tin_pixels": "NGII map heights; the data manual (v5.1.1) states no vertical datum or unit; "
                                                 "Korean MSL (Incheon) presumed, not confirmed",
                     "fabdem_pixels": "EGM2008 (EPSG:3855), not converted"},
        "parameters": {"algorithm": "qgis:tininterpolation", "method": "Linear", "contours": "structure lines, value from Z",
                       "spot_heights": "points, value from Z", "pixel_size_m": PIXEL_M,
                       "input_margin_m": INPUT_MARGIN_M, "tile_core_px": TILE_PX, "tile_pad_px": PAD_PX,
                       "support_max_m": SUPPORT_MAX_M, "river_support_m": RIVER_SUPPORT_M,
                       "value_range_m": VALUE_RANGE_M, "depression_filling": "none",
                       "holdout": {"fraction": HOLDOUT_FRACTION, "seed": HOLDOUT_SEED}},
        "inputs": qc,
        "software": software_versions(),
        "results": {"domain_pixels": total, "pixels_by_source": counts,
                    "share_by_source": {k: v / total for k, v in counts.items()},
                    "fallback_reason_pixels": fallback_reason,
                    "support_distance_m": {"median": float(np.median(support_in)), "p90": float(np.percentile(support_in, 90)),
                                           "p99": float(np.percentile(support_in, 99)), "max": float(support_in.max())},
                    "elevation_m": {"min": float(np.nanmin(dem[inside])), "max": float(np.nanmax(dem[inside]))},
                    "tin": tin_info, "agreement_with_inputs": agreement, "fabdem_minus_tin_30m": fab_stats,
                    "holdout": held},
        "timing_s": timing, "peak_memory": peak,
        "outputs": {name: {"bytes": (out / name).stat().st_size, "sha256": sha256(out / name)} for name in
                    ("dem_reconstructed_5m.tif", "terrain_source_mask_5m.tif", "terrain_support_distance_5m.tif")},
        "work_dir": str(work),
    }
    (out / "terrain_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=1))
    return out, metadata


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workers", type=int, default=6, help="parallel qgis_process runs")
    parser.add_argument("--skip-holdout", action="store_true")
    parser.add_argument("--clean", action="store_true", help="delete cached tiles before running")
    args = parser.parse_args()
    if args.clean and work_dir().exists():
        for folder in [*work_dir().glob("tiles_*"), work_dir() / "tiles"]:
            shutil.rmtree(folder, ignore_errors=True)
    out, meta = build(workers=args.workers, skip_holdout=args.skip_holdout)
    print(json.dumps({k: meta["results"][k] for k in ("share_by_source", "fabdem_minus_tin_30m")}, indent=1))
    print(json.dumps({"timing_s": meta["timing_s"], "peak_memory": meta["peak_memory"]}, indent=1))
    print(out)
