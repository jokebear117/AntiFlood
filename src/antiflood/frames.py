"""Render computed depth and FABDEM elevation in Web Mercator."""

from functools import lru_cache
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image
from rasterio.enums import Resampling
from rasterio.transform import array_bounds, from_bounds
from rasterio.warp import reproject, transform_bounds

from .data import SEOUL_CRS, read_elevation

MERCATOR = "EPSG:3857"
WORLD_EDGE = 20037508.342789244
TILE_PIXELS = 256
DEPTH_BINS = (0.05, 0.15, 0.30)
RAIN_BINS = (0.0001, 2, 10, 30, 60)
RAIN_COLORS = ((0, 0, 0, 0), (183, 224, 140, 220), (52, 153, 84, 225),
               (233, 199, 53, 235), (238, 138, 37, 240), (196, 55, 44, 245))
DEPTH_COLORS = (
    (0, 0, 0, 0),
    (30, 137, 210, 225),
    (40, 78, 180, 240),
    (115, 47, 152, 245),
)
CHANGE_COLORS = ((0, 0, 0, 0), (207, 75, 12, 242), (30, 111, 153, 238))
FABDEM = "FABDEM V1-2 © University of Bristol and Fathom (CC BY-NC-SA 4.0)"


def png(array):
    buffer = BytesIO()
    Image.fromarray(array).save(buffer, format="PNG")
    return buffer.getvalue()


class MapRasters:
    def __init__(self, dataset: Path):
        self.dataset = dataset

    @lru_cache(maxsize=384)
    def terrain_png(self, zoom, x, y):
        tile_m = 2 * WORLD_EDGE / (2 ** zoom)
        left = -WORLD_EDGE + x * tile_m
        top = WORLD_EDGE - y * tile_m
        affine = from_bounds(left, top - tile_m, left + tile_m, top, TILE_PIXELS, TILE_PIXELS)
        elevation = np.full((TILE_PIXELS, TILE_PIXELS), np.nan, dtype=np.float32)
        read_elevation(self.dataset, elevation, affine, MERCATOR)
        elevation = np.nan_to_num(elevation, nan=0)
        code = np.rint((elevation + 32768) * 256).clip(0, 2**24 - 1).astype(np.uint32)
        return png(np.stack((code >> 16, code >> 8, code), axis=-1).astype(np.uint8))

def array_png(values, valid, affine, layer="depth"):
    height, width = valid.shape
    bounds = transform_bounds(SEOUL_CRS, MERCATOR, *array_bounds(height, width, affine))
    destination = from_bounds(*bounds, width, height)
    nodata = -9999
    warped = np.full(valid.shape, nodata, dtype=np.float32)
    reproject(
        np.where(valid, values.astype(np.float32, copy=False), nodata), warped,
        src_transform=affine, src_crs=SEOUL_CRS,
        dst_transform=destination, dst_crs=MERCATOR, src_nodata=nodata, dst_nodata=nodata,
        resampling=Resampling.nearest,
    )
    if layer == "rain":
        colors = RAIN_COLORS
        indices = np.digitize(warped, RAIN_BINS)
    elif layer == "change":
        colors = CHANGE_COLORS
        indices = np.where(warped > 0, 1, np.where(warped == -1, 2, 0))
    else:
        colors = DEPTH_COLORS
        indices = np.digitize(warped, DEPTH_BINS)
    return png(np.asarray(colors, dtype=np.uint8)[indices])
