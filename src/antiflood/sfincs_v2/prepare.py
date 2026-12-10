"""Build the Seoul SFINCS static model (§5, §7, §8) in one of two configurations.

integrated (default): the reconstructed 5 m terrain, building walls, roads, WorldCover surfaces, real-width rivers,
observed river stage where it can be joined, and pump facilities, each layer applied on its own when its files
exist (see integrated.py). coarse_fallback: the §4.1 model kept for comparison: FABDEM 30 m (EGM2008), no buildings,
uniform n = 0.04, no infiltration, river_disabled_scenario. Both write to their own folder; neither overwrites the other.

    python -m antiflood.sfincs_v2.prepare --name seoul_integrated
    python -m antiflood.sfincs_v2.prepare --config coarse_fallback --name seoul_coarse
"""

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import transform_geom

from .. import data as legacy
from ..observed import seoul_administrative_boundary
from . import facilities as fac
from .config import CELL_M, CRS_EPSG, DOMAIN_BUFFER_M, FALLBACK_MANNING, SPINUP_S, Quality, static_root
from .manifest import inventory, write_manifest
from .model import MSK_ACTIVE, MSK_INACTIVE, MSK_OUTFLOW, GridSpec, ModelInputs, write_model

# Origin of the WCA2D Seoul grid (Dataset/processed/seoul_drainage_capacity_30m.tif), so cells coincide.
LEGACY_WEST, LEGACY_NORTH = 177870.06, 467841.23
FLOW_MARGIN_CELLS = 34  # ~1 km of extra terrain to judge flow across the domain edge
EVENT_START = datetime(2022, 8, 7, 22, 10)  # KST, the extreme event of the WCA2D study
EVENT_END = datetime(2022, 8, 8, 23, 10)


def seoul_polygon():
    from shapely.geometry import shape

    geometry = seoul_administrative_boundary()["features"][0]["geometry"]
    return shape(transform_geom("EPSG:4326", f"EPSG:{CRS_EPSG}", geometry))


def domain_grid(buffer_m=DOMAIN_BUFFER_M, bbox=None):
    """30 m grid on the WCA2D lattice covering Seoul + buffer (or a bbox in EPSG:5181), with one spare cell."""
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


def prepare(dataset=None, *, config="integrated", bbox=None, name=None, event_start=EVENT_START, event_end=EVENT_END,
            quiet=True, force_spatial=False):
    if config == "integrated":
        from .integrated import prepare_integrated

        return prepare_integrated(dataset, bbox=bbox, name=name, event_start=event_start, event_end=event_end,
                                  quiet=quiet, force_spatial=force_spatial)
    if config != "coarse_fallback":
        raise ValueError(f"unknown configuration {config!r}")
    return prepare_coarse(dataset, bbox=bbox, name=name, event_start=event_start, event_end=event_end, quiet=quiet)


def prepare_coarse(dataset=None, *, bbox=None, name=None, event_start=EVENT_START, event_end=EVENT_END, quiet=True):
    """The §4.1 coarse_fallback model, chosen explicitly; it ignores the detailed layers even when they exist."""
    dataset = Path(dataset or legacy.dataset_dir())
    quality = Quality("coarse_fallback", "unavailable", "fallback_uniform", "river_disabled_scenario", "unavailable")

    grid, region = domain_grid(bbox=bbox)
    margin = FLOW_MARGIN_CELLS
    dem_margin = read_dem(dataset, grid, margin)
    affine_margin = north_affine(grid, margin)
    inside_margin = rasterize([region], out_shape=dem_margin.shape, transform=affine_margin).astype(bool)
    inside_margin &= np.isfinite(dem_margin)
    edge_out, flw = classify_edge(dem_margin, inside_margin, affine_margin)
    core = (slice(margin, margin + grid.ny), slice(margin, margin + grid.nx))
    inside = inside_margin[core]
    dem = dem_margin[core]
    mask_north = np.where(inside, MSK_ACTIVE, MSK_INACTIVE).astype(np.uint8)
    mask_north[inside & edge_out[core]] = MSK_OUTFLOW

    # Facilities: kept for display and the link table; without river water cells none is connected.
    facility_list = fac.facilities(dataset)
    flat_xy = np.stack(np.meshgrid(grid.x0 + (np.arange(grid.nx) + 0.5) * CELL_M,
                                   grid.y0 + grid.ny * CELL_M - (np.arange(grid.ny) + 0.5) * CELL_M), -1).reshape(-1, 2)
    count = grid.nx * grid.ny
    links = fac.link(facility_list, grid, flat_xy, (mask_north == MSK_ACTIVE).reshape(-1),
                     np.full(count, None, dtype=object), np.zeros(count, dtype=bool), np.nan_to_num(dem, nan=1e9).reshape(-1))

    tag = spatial_hash({"grid": grid.__dict__, "buffer": DOMAIN_BUFFER_M, "bbox": bbox, "quality": quality.as_dict(),
                        "dem": [f["sha256"] for f in inventory(dataset)[0]["files"]] or "fabdem-v1-2",
                        "event": [str(event_start), str(event_end)]})
    out = static_root(dataset) / (name or tag)
    model_dir = out / "model"
    out.mkdir(parents=True, exist_ok=True)

    profile = {"driver": "GTiff", "dtype": "float32", "nodata": -9999.0, "width": grid.nx, "height": grid.ny,
               "count": 1, "crs": f"EPSG:{CRS_EPSG}", "transform": north_affine(grid), "compress": "deflate",
               "tiled": True}
    with rasterio.open(out / "dem_30m_fabdem.tif", "w", **profile) as dst:
        dst.write(np.where(np.isfinite(dem), dem, -9999.0).astype(np.float32), 1)
        dst.update_tags(source="FABDEM V1-2 merged, bilinear to 30 m", vertical_datum="EGM2008 (EPSG:3855)",
                        note="coarse_fallback; not 5 m survey data")
    with rasterio.open(out / "mask.tif", "w", **{**profile, "dtype": "uint8", "nodata": 255}) as dst:
        dst.write(mask_north, 1)

    import rioxarray  # noqa: F401
    import xarray as xr

    margin2 = 2
    dem_pad = dem_margin[margin - margin2: margin + grid.ny + margin2, margin - margin2: margin + grid.nx + margin2]
    xs = grid.x0 + (np.arange(grid.nx + 2 * margin2) - margin2 + 0.5) * CELL_M
    ys = grid.y0 + grid.ny * CELL_M - (np.arange(grid.ny + 2 * margin2) - margin2 + 0.5) * CELL_M
    da = xr.DataArray(np.where(np.isfinite(dem_pad), dem_pad, -9999.0).astype(np.float32),
                      coords={"y": ys, "x": xs}, dims=("y", "x"), name="elevtn")
    da = da.rio.write_crs(CRS_EPSG).rio.write_nodata(-9999.0)

    tref = event_start - timedelta(seconds=SPINUP_S)
    inputs = ModelInputs(
        grid=grid, elevation=da, mask=np.flipud(mask_north).copy(), tref=tref, tstart=tref, tstop=event_end,
        manning=None, manning_default=FALLBACK_MANNING,
        max_output_s=(event_end - event_start).total_seconds(),
    )
    write_model(model_dir, inputs, quiet=quiet)
    np.savez_compressed(out / "cell_mapping.npz", mask_south=np.flipud(mask_north), x0=grid.x0, y0=grid.y0,
                        nx=grid.nx, ny=grid.ny, dx=grid.dx)
    link_table = [{k: (v.tolist() if isinstance(v, np.ndarray) else v) for k, v in e.items() if k != "zone_cells"}
                  for e in links]
    (out / "facility_links.json").write_text(json.dumps(link_table, ensure_ascii=False, indent=2))
    counts = {int(k): int(v) for k, v in zip(*np.unique(mask_north, return_counts=True))}
    manifest = write_manifest(out / "manifest.json", dataset, quality=quality, extra={
        "spatial_hash": out.name,
        "grid": {"crs": f"EPSG:{CRS_EPSG}", **grid.__dict__, "lattice": "WCA2D Seoul grid origin",
                 "cells_by_mask": counts},
        "domain": f"Seoul administrative boundary + {DOMAIN_BUFFER_M:.0f} m" + (f", clipped to {bbox}" if bbox else ""),
        "edge_rule": "msk=3 where D8 flow (Priority-Flood conditioned copy) crosses the edge; closed on divides. "
                     "Inflow from outside the domain is not modelled.",
        "time": {"zone": "KST", "tref": str(tref), "event_start": str(event_start), "event_end": str(event_end),
                 "spinup_s": SPINUP_S},
        "vertical_datum": "EGM2008 (FABDEM); not converted to the Korean datum, so observed EL.m stages are not combined",
        "river": "river_disabled_scenario: no stage boundary; channel cells are ordinary FABDEM terrain",
        "drainage": "unavailable: pumps need an active river receiver (§8.2); locations and links in facility_links.json",
        "buildings": "unavailable: not used in the coarse_fallback configuration",
        "surface": "fallback_uniform: n = 0.04, infiltration 0, micro-storage 1 mm (class 'unknown')",
    })
    return out, manifest


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bbox", type=float, nargs=4, help="clip the domain (EPSG:5181 minx miny maxx maxy)")
    parser.add_argument("--name")
    parser.add_argument("--config", choices=("integrated", "coarse_fallback"), default="integrated")
    parser.add_argument("--force-spatial", action="store_true", help="rebuild the 2.5 m spatial layers")
    args = parser.parse_args()
    out, manifest = prepare(config=args.config, bbox=args.bbox, name=args.name, quiet=False,
                            force_spatial=args.force_spatial)
    print(out)
    print(json.dumps(manifest["grid"], indent=1))
