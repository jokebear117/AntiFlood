"""Prepare the integrated Seoul model."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

import numpy as np
from rasterio.transform import from_origin
from rasterio.warp import transform_geom

from .. import data as legacy
from ..observed import seoul_administrative_boundary
from .config import CELL_M, CRS_EPSG, DOMAIN_BUFFER_M
from .model import GridSpec

# Origin of the Seoul grid (Dataset/processed/seoul_drainage_capacity_30m.tif), so cells coincide.
LEGACY_WEST, LEGACY_NORTH = 177870.06, 467841.23
FLOW_MARGIN_CELLS = 34  # ~1 km of extra terrain to judge flow across the domain edge
EVENT_START = datetime(2022, 8, 7, 22, 10)  # KST, the extreme event of the study
EVENT_END = datetime(2022, 8, 8, 23, 10)


def seoul_polygon():
    from shapely.geometry import shape

    geometry = seoul_administrative_boundary()["features"][0]["geometry"]
    return shape(transform_geom("EPSG:4326", f"EPSG:{CRS_EPSG}", geometry))


def domain_grid(buffer_m=DOMAIN_BUFFER_M, bbox=None):
    """30 m grid on the lattice covering Seoul + buffer (or a bbox in EPSG:5181), with one spare cell."""
    region = seoul_polygon().buffer(buffer_m)
    if bbox is not None:
        from shapely.geometry import box

        region = region.intersection(box(*bbox))
    minx, miny, maxx, maxy = region.bounds
    west = LEGACY_WEST + (np.floor((minx - LEGACY_WEST) / CELL_M) - 1) * CELL_M
    north = LEGACY_NORTH + (np.ceil((maxy - LEGACY_NORTH) / CELL_M) + 1) * CELL_M
    nx = int(np.ceil((maxx - west) / CELL_M)) + 1
    ny = int(np.ceil((north - miny) / CELL_M)) + 1
    grid = GridSpec(float(west), float(north - ny * CELL_M), nx, ny, CELL_M)
    return grid, region


def north_affine(grid, margin=0):
    return from_origin(grid.x0 - margin * grid.dx, grid.y0 + (grid.ny + margin) * grid.dx, grid.dx, grid.dx)


def read_dem(dataset, grid, margin):
    out = np.full((grid.ny + 2 * margin, grid.nx + 2 * margin), np.nan)
    legacy.read_elevation(Path(dataset), out, north_affine(grid, margin), legacy.SEOUL_CRS)
    return out


def classify_edge(dem_margin, inside_margin, affine_margin):
    """Outflow (msk=3) where D8 flow crosses the domain edge in either direction, closed where the edge is a divide.

    Flow directions come from a Priority-Flood conditioned copy of the DEM; the engine keeps the original DEM.
    """
    import pyflwdir

    filled = np.where(np.isfinite(dem_margin), dem_margin, -9999.0).astype(np.float32)
    flw = pyflwdir.from_dem(filled, nodata=-9999.0, transform=affine_margin, latlon=False)
    downstream = flw.idxs_ds.reshape(-1)
    inside = inside_margin.reshape(-1)
    valid = downstream >= 0
    out_edge = np.zeros_like(inside)
    flows_out = inside & valid & ~inside[np.where(valid, downstream, 0)]
    out_edge |= flows_out
    from_outside = ~inside & valid & inside[np.where(valid, downstream, 0)]
    out_edge[downstream[from_outside]] = True
    return out_edge.reshape(inside_margin.shape), flw


def spatial_hash(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def prepare(dataset=None, *, bbox=None, name=None, event_start=EVENT_START, event_end=EVENT_END,
            quiet=True, force_spatial=False):
    from .integrated import prepare_integrated

    return prepare_integrated(dataset, bbox=bbox, name=name, event_start=event_start, event_end=event_end,
                              quiet=quiet, force_spatial=force_spatial)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bbox", type=float, nargs=4, help="clip the domain (EPSG:5181 minx miny maxx maxy)")
    parser.add_argument("--name")
    parser.add_argument("--force-spatial", action="store_true", help="rebuild the 2.5 m spatial layers")
    args = parser.parse_args()
    out, manifest = prepare(bbox=args.bbox, name=args.name, quiet=False,
                            force_spatial=args.force_spatial)
    print(out)
    print(json.dumps(manifest["grid"], indent=1))
