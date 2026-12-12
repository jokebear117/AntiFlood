"""Project SFINCS frames for the dashboard."""
import numpy as np
from rasterio import Affine
from rasterio.features import shapes
from rasterio.transform import array_bounds
from rasterio.warp import transform_bounds, transform_geom

from .. import data as legacy
from ..frames import DEPTH_BINS, DEPTH_COLORS, FABDEM, MERCATOR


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
