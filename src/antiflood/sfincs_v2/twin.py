"""Map layers of the 3D view for SFINCS runs on the integrated model.

Static layers are built once from the spatial model (python -m antiflood.sfincs_v2.twin):
  display/terrain_5m.tif   reconstructed ground, Cloud Optimized GeoTIFF with overviews, served as Terrarium tiles
  display/buildings.mbtiles  footprints (zoom 13 to 16) with recorded A16 height, height source and the 6 m model wall
Run layers are computed per request for one tile, never for the whole city:
  local depth   h = max(zs - ground, 0) on the 2.5 m pixels, buildings and permanent water excluded, kept only where
                the wet pixels connect to the lowest open pixel of a wet cell (no isolated hollows filled by a level)
  river level   observed stage of each river cell at the frame time, as its position between the lowest and highest
                value of the August 2022 record for that cell
  flow          native SFINCS u, v at wet cell centres
"""

import json
import math
import sqlite3
import threading
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from rasterio import Affine
from rasterio.warp import Resampling, reproject, transform, transform_bounds

from .. import data as legacy
from ..frames import DEPTH_BINS, DEPTH_COLORS
from .config import CELL_M, CRS_EPSG, SUBGRID_PIXELS, static_root

S = SUBGRID_PIXELS
DETAIL_M = CELL_M / S
TILE = 256
WORLD_EDGE = 20037508.342789244
MERCATOR = "EPSG:3857"
GRID_CRS = f"EPSG:{CRS_EPSG}"
DEPTH_MIN_ZOOM = 13
FLOW_MIN_SPEED = 0.01
FLOW_MIN_DEPTH = 0.02
FLOW_MAX_ARROWS = 1500
RIVER_RGB = ((205, 226, 238), (8, 48, 107))  # lowest to highest stage of the record
# GDAL and HDF5 handles are not thread safe, and the API serves tiles from a thread pool.
_IO_LOCK = threading.RLock()


def display_dir(dataset=None):
    return static_root(dataset or legacy.dataset_dir()) / "spatial_model" / "display"


def tile_bounds(z, x, y):
    size = 2 * WORLD_EDGE / 2 ** z
    left = -WORLD_EDGE + x * size
    top = WORLD_EDGE - y * size
    return left, top - size, left + size, top


def tile_affine(z, x, y):
    left, bottom, right, top = tile_bounds(z, x, y)
    return Affine((right - left) / TILE, 0, left, 0, -(top - bottom) / TILE, top)


def png(rgba):
    buffer = BytesIO()
    Image.fromarray(rgba).save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()


EMPTY_PNG = png(np.zeros((TILE, TILE, 4), dtype=np.uint8))


def terrarium(elevation):
    code = np.rint((np.nan_to_num(elevation, nan=0.0) + 32768) * 256).clip(0, 2 ** 24 - 1).astype(np.uint32)
    return png(np.stack((code >> 16, (code >> 8) & 255, code & 255), axis=-1).astype(np.uint8))


# Static layers.

class StaticLayers:
    def __init__(self, dataset=None):
        self.dir = display_dir(dataset)
        self.terrain_path = self.dir / "terrain_5m.tif"
        self.buildings_path = self.dir / "buildings.mbtiles"
        self._terrain = None
        self._db = None

    @property
    def available(self):
        return {"terrain": self.terrain_path.is_file(), "buildings": self.buildings_path.is_file()}

    def terrain_png(self, z, x, y):
        import rasterio

        out = np.full((TILE, TILE), np.nan, dtype=np.float32)
        with _IO_LOCK:
            if self._terrain is None:
                self._terrain = rasterio.open(self.terrain_path)
            reproject(rasterio.band(self._terrain, 1), out, dst_transform=tile_affine(z, x, y), dst_crs=MERCATOR,
                      dst_nodata=np.nan, resampling=Resampling.bilinear)
        if not np.isfinite(out).any():
            return None
        return terrarium(out)

    def building_tile(self, z, x, y):
        if self._db is None:
            self._db = sqlite3.connect(f"file:{self.buildings_path}?mode=ro&immutable=1", uri=True,
                                       check_same_thread=False)
        row = self._db.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                               (z, x, 2 ** z - 1 - y)).fetchone()
        return row[0] if row else None


# Run layers.

def _wsl_path(text):
    """Run folders are recorded with the path of the machine that ran them."""
    path = Path(text)
    if path.is_dir():
        return path
    parts = Path(text).parts
    if len(parts) > 3 and parts[1] == "mnt":
        alt = Path(f"{parts[2].upper()}:/", *parts[3:])
        if alt.is_dir():
            return alt
    return path


class RunLayers:
    """One published SFINCS run on an integrated static model."""

    def __init__(self, published_dir):
        import netCDF4

        info = json.loads((Path(published_dir) / "run.json").read_text(encoding="utf-8"))
        self.run_dir = _wsl_path(info["sfincs_run"])
        summary = json.loads((self.run_dir / "run_manifest.json").read_text())
        self.static_dir = _wsl_path(summary["static_model"])
        self.manifest = json.loads((self.static_dir / "manifest.json").read_text(encoding="utf-8"))
        if not self.manifest.get("spatial_model"):
            raise LookupError("this run used a model without the 2.5 m spatial layers")
        self.spatial_dir = legacy.dataset_dir() / self.manifest["spatial_model"]
        g = self.manifest["grid"]
        self.x0, self.y0, self.nx, self.ny = g["x0"], g["y0"], g["nx"], g["ny"]
        self.north = self.y0 + self.ny * CELL_M
        self.detail = Affine(DETAIL_M, 0, self.x0, 0, -DETAIL_M, self.north)
        mapping = np.load(self.static_dir / "cell_mapping.npz")
        self.mask = np.flipud(mapping["mask_south"]).copy()  # north-up
        if "sump_south" in mapping:  # virtual pump sumps are a numerical device: never drawn or probed as water
            self.mask[np.flipud(mapping["sump_south"])] = 0
        cells = np.load(self.spatial_dir / "cells_30m.npz")
        self.ground_min_open = cells["ground_min_open"]
        self.nc = netCDF4.Dataset(self.run_dir / "model" / "sfincs_map.nc")
        self.time_s = np.asarray(self.nc["time"][:], dtype=np.float64)
        from datetime import datetime

        self.tref = datetime.fromisoformat(summary["tref"])
        self.quality = summary["quality"]
        self.stage = None
        if self.manifest.get("stage_file"):
            z = np.load(self.static_dir / self.manifest["stage_file"], allow_pickle=True)
            values, i, j, w = z["values"], z["i"], z["j"], z["w"]
            series = (1 - w)[:, None] * values[i] + w[:, None] * values[j]
            self.stage = {"axis": z["axis"].astype("datetime64[m]"), "flat": z["flat"], "series": series,
                          "low": np.nanmin(series, axis=1), "high": np.nanmax(series, axis=1),
                          "river": z["river"], "kind": z["kind"], "flag": z["flag"]}
        import rasterio

        self.ground = rasterio.open(self.spatial_dir / "ground_dem_2p5m.tif")
        self.building = rasterio.open(self.spatial_dir / "building_mask_2p5m.tif")
        self.river = rasterio.open(self.spatial_dir / "river_mask_2p5m.tif")
        self.surface = rasterio.open(self.spatial_dir / "surface_class_2p5m.tif")
        self.surface_codes = json.loads((self.spatial_dir / "spatial_model_manifest.json").read_text(
            encoding="utf-8"))["codes"]["surface_class"]

    def index_of(self, time_utc):
        from datetime import datetime

        t = datetime.fromisoformat(time_utc.replace("Z", "+00:00"))
        seconds = (t - self.tref).total_seconds()
        k = int(np.argmin(np.abs(self.time_s - seconds)))
        if abs(self.time_s[k] - seconds) > 1.0:
            raise LookupError("the engine map has no output at this time")
        return k

    @lru_cache(maxsize=6)
    def field(self, name, k):
        with _IO_LOCK:
            values = np.ma.filled(np.ma.asarray(self.nc[name][k]).astype(np.float32), np.nan)
        return np.flipud(values)  # north-up (ny, nx)

    def stage_at(self, time_utc):
        """Stage (EL.m) of every recorded river cell at the frame time, and its position in the cell's record."""
        t = np.datetime64(time_utc.replace("Z", "").replace("+00:00", ""), "m") + np.timedelta64(9 * 60, "m")
        k = int(np.searchsorted(self.stage["axis"], t))
        k = min(max(k, 0), len(self.stage["axis"]) - 1)
        level = self.stage["series"][:, k]
        span = np.maximum(self.stage["high"] - self.stage["low"], 1e-3)
        return level, np.clip((level - self.stage["low"]) / span, 0, 1)

    def _cell_window(self, z, x, y, halo):
        left, bottom, right, top = transform_bounds(MERCATOR, GRID_CRS, *tile_bounds(z, x, y))
        c0 = max(int(math.floor((left - self.x0) / CELL_M)) - halo, 0)
        c1 = min(int(math.ceil((right - self.x0) / CELL_M)) + halo, self.nx)
        r0 = max(int(math.floor((self.north - top) / CELL_M)) - halo, 0)
        r1 = min(int(math.ceil((self.north - bottom) / CELL_M)) + halo, self.ny)
        return (r0, r1, c0, c1) if r1 > r0 and c1 > c0 else None

    def _read(self, dataset, r0, r1, c0, c1):
        from rasterio.windows import Window

        with _IO_LOCK:
            return dataset.read(1, window=Window(c0 * S, r0 * S, (c1 - c0) * S, (r1 - r0) * S))

    def _pixel(self, dataset, pr, pc):
        with _IO_LOCK:
            return dataset.read(1, window=((pr, pr + 1), (pc, pc + 1)))[0, 0]

    def _to_tile(self, array, r0, c0, z, x, y, nodata):
        src = self.detail * Affine.translation(c0 * S, r0 * S)
        out = np.full((TILE, TILE), nodata, dtype=array.dtype)
        reproject(array, out, src_transform=src, src_crs=GRID_CRS, src_nodata=nodata, dst_transform=tile_affine(z, x, y),
                  dst_crs=MERCATOR, dst_nodata=nodata, resampling=Resampling.nearest)
        return out

    def local_depth(self, k, r0, r1, c0, c1):
        """2.5 m depth over a cell window (north-up), connected to the wet cells' lowest open pixels."""
        from scipy import ndimage

        zs = self.field("zs", k)[r0:r1, c0:c1]
        ground = self._read(self.ground, r0, r1, c0, c1).astype(np.float32)
        closed = (self._read(self.building, r0, r1, c0, c1) > 0) | (self._read(self.river, r0, r1, c0, c1) > 0)
        active = np.isin(self.mask[r0:r1, c0:c1], (1, 3))
        level = np.kron(np.where(active, zs, np.nan), np.ones((S, S), dtype=np.float32))
        depth = level - ground
        wet = np.isfinite(depth) & (depth > 0) & ~closed & (ground > -1000)
        ny, nx = zs.shape
        open_ground = np.where(closed | ~np.isfinite(ground), np.inf, ground)
        blocks = open_ground.reshape(ny, S, nx, S).swapaxes(1, 2).reshape(ny, nx, S * S)
        lowest = blocks.argmin(axis=2)
        cell_wet = active & np.isfinite(zs) & (zs > self.ground_min_open[r0:r1, c0:c1])
        rows, cols = np.nonzero(cell_wet)
        seed_r = rows * S + lowest[rows, cols] // S
        seed_c = cols * S + lowest[rows, cols] % S
        labels, _ = ndimage.label(wet)
        keep = np.unique(labels[seed_r, seed_c])
        keep = keep[keep > 0]
        return np.where(np.isin(labels, keep), depth, 0.0).astype(np.float32)

    def depth_png(self, time_utc, z, x, y):
        if z < DEPTH_MIN_ZOOM:
            return EMPTY_PNG
        window = self._cell_window(z, x, y, halo=3)
        if window is None:
            return EMPTY_PNG
        r0, r1, c0, c1 = window
        depth = self.local_depth(self.index_of(time_utc), r0, r1, c0, c1)
        tile = self._to_tile(depth, r0, c0, z, x, y, np.float32(0))
        rgba = np.zeros((TILE, TILE, 4), dtype=np.uint8)
        for bound, color in zip(DEPTH_BINS, DEPTH_COLORS[1:]):
            rgba[tile >= bound] = color
        return png(rgba)

    def river_png(self, time_utc, z, x, y):
        if self.stage is None:
            return EMPTY_PNG
        window = self._cell_window(z, x, y, halo=0)
        if window is None:
            return EMPTY_PNG
        r0, r1, c0, c1 = window
        _, position = self.stage_at(time_utc)
        cell = np.full(self.ny * self.nx, np.nan, dtype=np.float32)
        cell[self.stage["flat"]] = position
        cell = cell.reshape(self.ny, self.nx)[r0:r1, c0:c1]
        water = self._read(self.river, r0, r1, c0, c1) > 0
        value = np.where(water, np.kron(cell, np.ones((S, S), dtype=np.float32)), np.nan).astype(np.float32)
        tile = self._to_tile(value, r0, c0, z, x, y, np.float32(np.nan))
        lo, hi = (np.array(c, dtype=np.float32) for c in RIVER_RGB)
        rgb = lo + np.nan_to_num(tile)[..., None] * (hi - lo)
        alpha = np.where(np.isfinite(tile), 215, 0)
        return png(np.dstack((rgb, alpha)).astype(np.uint8))

    def flow(self, time_utc, bbox, zoom):
        """GeoJSON points at wet cell centres inside bbox (lon/lat) with speed (m/s) and bearing (deg from north)."""
        if "u" not in self.nc.variables or "v" not in self.nc.variables:
            return None
        k = self.index_of(time_utc)
        west, south, east, north = bbox
        (xa, xb), (ya, yb) = transform("EPSG:4326", GRID_CRS, [west, east], [south, north])
        c0, c1 = max(int((min(xa, xb) - self.x0) // CELL_M), 0), min(int((max(xa, xb) - self.x0) // CELL_M) + 1, self.nx)
        r0, r1 = max(int((self.north - max(ya, yb)) // CELL_M), 0), min(int((self.north - min(ya, yb)) // CELL_M) + 1, self.ny)
        if r1 <= r0 or c1 <= c0:
            return {"type": "FeatureCollection", "features": []}
        u = self.field("u", k)[r0:r1, c0:c1]
        v = self.field("v", k)[r0:r1, c0:c1]
        zs = self.field("zs", k)[r0:r1, c0:c1]
        depth = zs - self.ground_min_open[r0:r1, c0:c1]
        speed = np.hypot(u, v)
        stride = max(1, int(math.ceil(math.sqrt((r1 - r0) * (c1 - c0) / FLOW_MAX_ARROWS))))
        eligible = np.isfinite(speed) & (speed >= FLOW_MIN_SPEED) & (depth >= FLOW_MIN_DEPTH) & \
            np.isin(self.mask[r0:r1, c0:c1], (1, 3))
        rows, cols = np.nonzero(eligible)
        if stride > 1 and len(rows):
            # One arrow per stride x stride block: its fastest eligible cell.
            block = (rows // stride) * ((c1 - c0) // stride + 1) + cols // stride
            order = np.lexsort((-speed[rows, cols], block))
            first = np.r_[True, block[order][1:] != block[order][:-1]]
            rows, cols = rows[order][first], cols[order][first]
        xs = self.x0 + (c0 + cols + 0.5) * CELL_M
        ys = self.north - (r0 + rows + 0.5) * CELL_M
        lon, lat = transform(GRID_CRS, "EPSG:4326", xs.tolist(), ys.tolist())
        features = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [round(a, 6), round(b, 6)]},
                     "properties": {"speed": round(float(speed[r, c]), 3),
                                    "bearing": round(float(math.degrees(math.atan2(u[r, c], v[r, c]))) % 360, 1)}}
                    for a, b, r, c in zip(lon, lat, rows, cols)]
        return {"type": "FeatureCollection", "features": features, "stride_cells": stride}

    def point(self, time_utc, lon, lat):
        (x,), (y,) = transform("EPSG:4326", GRID_CRS, [lon], [lat])
        c, r = int((x - self.x0) // CELL_M), int((self.north - y) // CELL_M)
        if not (0 <= r < self.ny and 0 <= c < self.nx):
            return None
        pr, pc = int((self.north - y) // DETAIL_M), int((x - self.x0) // DETAIL_M)
        k = self.index_of(time_utc)
        zs = float(self.field("zs", k)[r, c])
        ground = float(self._pixel(self.ground, pr, pc))
        building = bool(self._pixel(self.building, pr, pc))
        river = int(self._pixel(self.river, pr, pc))
        surface_code = int(self._pixel(self.surface, pr, pc))
        surface = next((name for name, code in self.surface_codes.items() if code == surface_code), None)
        mask = int(self.mask[r, c])
        out = {"cell": [r, c], "mask": mask, "ground_m": ground if ground > -1000 else None, "building": building,
               "surface": surface, "permanent_water": river > 0,
               "water_surface_m": zs if np.isfinite(zs) and mask in (1, 3) else None}
        if "subgrid_volume" in self.nc.variables and mask in (1, 3):
            volume = float(self.field("subgrid_volume", k)[r, c])
            out["equivalent_depth_m"] = volume / (CELL_M * CELL_M) if np.isfinite(volume) else None
        if mask in (1, 3) and np.isfinite(zs) and not building and river == 0 and out["ground_m"] is not None:
            depth = self.local_depth(k, max(r - 2, 0), min(r + 3, self.ny), max(c - 2, 0), min(c + 3, self.nx))
            out["local_depth_m"] = float(depth[(pr - max(r - 2, 0) * S), (pc - max(c - 2, 0) * S)])
        if "u" in self.nc.variables:
            u, v = float(self.field("u", k)[r, c]), float(self.field("v", k)[r, c])
            out["speed_ms"] = math.hypot(u, v) if np.isfinite(u) and np.isfinite(v) else None
        if self.stage is not None:
            hit = np.flatnonzero(self.stage["flat"] == r * self.nx + c)
            if hit.size:
                level, _ = self.stage_at(time_utc)
                h = hit[0]
                out["river_stage"] = {"level_m": float(level[h]), "river": str(self.stage["river"][h]),
                                      "role": str(self.stage["kind"][h]), "interpolation": str(self.stage["flag"][h]),
                                      "record_low_m": float(self.stage["low"][h]), "record_high_m": float(self.stage["high"][h])}
        return out


@lru_cache(maxsize=4)
def run_layers(published_dir):
    return RunLayers(published_dir)


# Building the static display layers.

def build_display(dataset=None, log=print):
    """terrain_5m.tif (COG with overviews) and buildings.mbtiles from the Seoul spatial model; WSL with GDAL tools."""
    import shutil
    import subprocess
    import tempfile

    dataset = Path(dataset or legacy.dataset_dir())
    out = display_dir(dataset)
    out.mkdir(parents=True, exist_ok=True)
    terrain = static_root(dataset) / "terrain" / "dem_reconstructed_5m.tif"
    buildings = static_root(dataset) / "spatial_model" / "buildings.gpkg"
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        log("terrain: COG with overviews")
        subprocess.run(["gdal_translate", "-q", "-of", "COG", "-co", "COMPRESS=DEFLATE", "-co", "PREDICTOR=FLOATING_POINT",
                        "-co", "OVERVIEWS=IGNORE_EXISTING", "-co", "RESAMPLING=AVERAGE", "-co", "BIGTIFF=IF_SAFER",
                        str(terrain), str(tmp / "terrain_5m.tif")], check=True)
        shutil.copy2(tmp / "terrain_5m.tif", out / "terrain_5m.tif")
        log("buildings: vector tiles 13 to 16")
        sql = ("SELECT building_id AS id, CAST(height_m AS REAL) AS height, height_source AS source, "
               "CAST(in_2022 AS INTEGER) AS in_2022, CAST(physics_wall_m AS REAL) AS wall, geom FROM buildings")
        subprocess.run(["ogr2ogr", "-q", "-f", "MVT", str(tmp / "buildings.mbtiles"), str(buildings), "-dialect", "SQLITE",
                        "-sql", sql, "-nln", "buildings", "-t_srs", "EPSG:3857", "-dsco", "MINZOOM=13", "-dsco", "MAXZOOM=16",
                        "-dsco", "FORMAT=MBTILES", "-dsco", "MAX_SIZE=2000000", "-dsco", "MAX_FEATURES=400000",
                        "-dsco", "SIMPLIFICATION=0.5"], check=True)
        shutil.copy2(tmp / "buildings.mbtiles", out / "buildings.mbtiles")
    info = {"terrain": {"file": "terrain_5m.tif", "source": str(terrain.relative_to(dataset)),
                        "note": "reconstructed 5 m ground; FABDEM fill where terrain_source_mask_5m = 2; no building walls"},
            "buildings": {"file": "buildings.mbtiles", "source": str(buildings.relative_to(dataset)), "zoom": [13, 16],
                          "fields": {"height": "AL_D010 A16 in metres where above 0, else empty",
                                     "source": "recorded_A16 or unknown", "wall": "6 m model wall (2022 buildings)"}}}
    (out / "display_manifest.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    print(build_display())
