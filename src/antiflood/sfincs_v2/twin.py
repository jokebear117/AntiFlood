"""Map layers of the 3D view for SFINCS runs on the integrated model.

Static layers are built once from the spatial model (python -m antiflood.sfincs_v2.twin):
  display/terrain_5m.tif   reconstructed ground, Cloud Optimized GeoTIFF with overviews, served as Terrarium tiles
  display/buildings.mbtiles  footprints (zoom 13 to 16) with recorded A16 height, height source and the 6 m model wall
"""

import json
import sqlite3
import threading
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from rasterio import Affine
from rasterio.warp import Resampling, reproject

from .. import data as legacy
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
        self._db_lock = threading.Lock()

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
        # FastAPI workers share this connection. Keep statement binding and fetch
        # together so a concurrent request cannot return another tile's bytes.
        with self._db_lock:
            if self._db is None:
                self._db = sqlite3.connect(f"file:{self.buildings_path}?mode=ro&immutable=1", uri=True,
                                           check_same_thread=False)
            row = self._db.execute("SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                                   (z, x, 2 ** z - 1 - y)).fetchone()
        return row[0] if row else None


# Run layers.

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
