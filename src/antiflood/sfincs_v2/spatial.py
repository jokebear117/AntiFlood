"""Integrated static spatial model on the 2.5 m detail grid (§5.1 to §5.3, §6.3, §7.2 step 1).

Each layer is built from the files that exist, independently of the others: reconstructed terrain, building
footprints, road polygons, ESA WorldCover and real-width river polygons. All 2.5 m rasters share one north-up
transform aligned to the 30 m grid (12 × 12 pixels per cell), so a cell owns pixels [r*12:(r+1)*12, c*12:(c+1)*12].
Resampling the 5 m terrain to 2.5 m aligns it with the footprints; it adds no 2.5 m terrain information.

    python -m antiflood.sfincs_v2.spatial            # build or reuse Dataset/processed/sfincs_v2/spatial_model/
"""

import hashlib
import json
import time
import zipfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.warp import reproject, transform_bounds
from rasterio.windows import Window, from_bounds

from . import buildings as bld
from .config import BUILDING_WALL_M, CELL_M, CRS_EPSG, DETAIL_M, SUBGRID_PIXELS, SURFACE_CLASSES, SURFACE_ORDER
from .config import raw_root, static_root

S = SUBGRID_PIXELS
TILE_CELLS = 256
VERSION = 2
NODATA_F = -9999.0
SURFACE_CODE = {name: code for code, name in enumerate(SURFACE_ORDER)}  # value in surface_class_2p5m.tif
WORLDCOVER_CLASS = {10: "forest", 20: "grassland", 30: "grassland", 40: "cropland", 50: "impervious", 60: "bare",
                    70: "unknown", 80: "water", 90: "wetland", 95: "wetland", 100: "grassland"}
# Column codes of AL_D010 follow the national open-data column definition (GIS건물통합정보조회서비스, A0 to A22):
# A1 GIS building id, A9 use name, A13 approval date, A16 height. A23 to A28 are not defined there and are not read.
BUILDING_COLUMNS = {"A1": "building_uid", "A9": "use_name", "A13": "approval_date", "A16": "height_raw"}
HISTORY_CUTOFF = "20220831"  # buildings approved after the last experiment day are left out of the 2022 city
ROOF_HALO_PX = 400  # 1 km search margin for the nearest open pixel of a roof pixel
MAJOR_RIVERS = ("한강", "중랑천", "안양천", "탄천", "양재천", "우이천", "목감천", "홍제천", "불광천", "도림천", "청계천",
                "성내천", "고덕천", "정릉천", "당현천", "묵동천", "방학천", "도봉천", "반포천", "여의천")


def detail_transform(grid):
    return from_origin(grid.x0, grid.y0 + grid.ny * grid.dx, DETAIL_M, DETAIL_M)


def detail_shape(grid):
    return grid.ny * S, grid.nx * S


def tiles(grid):
    """North-up (row0, row1, col0, col1) cell ranges."""
    for r0 in range(0, grid.ny, TILE_CELLS):
        for c0 in range(0, grid.nx, TILE_CELLS):
            yield r0, min(r0 + TILE_CELLS, grid.ny), c0, min(c0 + TILE_CELLS, grid.nx)


def tile_window(r0, r1, c0, c1):
    return Window(c0 * S, r0 * S, (c1 - c0) * S, (r1 - r0) * S)


def tile_bounds(grid, r0, r1, c0, c1):
    north = grid.y0 + grid.ny * grid.dx
    return grid.x0 + c0 * grid.dx, north - r1 * grid.dx, grid.x0 + c1 * grid.dx, north - r0 * grid.dx


# ---------------------------------------------------------------- inputs

def sources(dataset):
    raw = raw_root(dataset)
    terrain = static_root(dataset) / "terrain"
    one = lambda folder, pattern: next(iter(sorted((raw / folder).glob(pattern))), None)  # noqa: E731
    return {
        "terrain": terrain / "dem_reconstructed_5m.tif" if (terrain / "dem_reconstructed_5m.tif").is_file() else None,
        "terrain_source": terrain / "terrain_source_mask_5m.tif" if (terrain / "terrain_source_mask_5m.tif").is_file() else None,
        "buildings": sorted((raw / "buildings").glob("AL_D010_*.zip")),
        "roads": sorted((raw / "roads").glob("*도로경계_면_*.zip")),
        "river": one("river", "N3A_E0032111.zip"),
        "river_names": one("river", "river_centerlines_*.zip"),
        "worldcover": sorted((raw / "worldcover").glob("ESA_WorldCover_10m_2021_v200_*_Map.tif")),
    }


def file_identity(paths):
    out = []
    for path in paths:
        if path is None:
            continue
        st = Path(path).stat()
        out.append({"file": Path(path).name, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns})
    return out


def sha256(path, chunk=1 << 22):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def read_vectors(zip_path, bbox, columns=None):
    """Polygons of the first shapefile in a zip that touch bbox (EPSG:5181), returned in EPSG:5181."""
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import box

    names = zipfile.ZipFile(zip_path).namelist()
    shp = next(n for n in names if n.lower().endswith(".shp"))
    src = f"/vsizip/{zip_path}/{shp}"
    cpg = next((n for n in names if n.lower().endswith(".cpg")), None)
    declared = zipfile.ZipFile(zip_path).read(cpg).decode("ascii", "ignore").upper() if cpg else ""
    encoding = "utf-8" if "UTF" in declared else "cp949"  # Korean public shapefiles without a UTF-8 .cpg are CP949
    info = pyogrio.read_info(src, encoding=encoding)
    if not info["crs"]:
        raise ValueError(f"{zip_path.name}: no coordinate reference system")
    native = gpd.GeoSeries([box(*bbox)], crs=CRS_EPSG).to_crs(info["crs"]).total_bounds
    frame = pyogrio.read_dataframe(src, bbox=tuple(native), columns=columns, encoding=encoding)
    return frame.to_crs(CRS_EPSG)


def polygonal(geometries):
    """make_valid and keep only the polygonal parts (MultiPolygon per feature)."""
    import shapely

    fixed = shapely.make_valid(np.asarray(geometries))
    out = []
    for geom in fixed:
        if geom is None or geom.is_empty:
            out.append(None)
            continue
        if geom.geom_type in ("Polygon", "MultiPolygon"):
            out.append(geom)
            continue
        parts = [p for p in shapely.get_parts(geom) if p.geom_type in ("Polygon", "MultiPolygon")]
        out.append(shapely.union_all(parts) if parts else None)
    return out


def clean(frame, region):
    frame = frame.iloc[frame.sindex.query(region, predicate="intersects")].copy()
    frame["geometry"] = polygonal(frame.geometry.values)
    frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty]
    return frame.reset_index(drop=True)


def load_buildings(paths, region, bbox):
    import pandas as pd

    frames = []
    for path in paths:
        part = read_vectors(path, bbox, columns=list(BUILDING_COLUMNS))
        part = part.rename(columns=BUILDING_COLUMNS)
        part["source_file"] = path.name
        frames.append(part)
    frame = clean(pd.concat(frames, ignore_index=True), region)
    raw_count = len(frame)
    frame["building_uid"] = frame["building_uid"].astype(str).str.strip()
    duplicated_uid = frame["building_uid"].ne("") & frame["building_uid"].duplicated()
    wkb = frame.geometry.to_wkb()
    duplicated_shape = wkb.duplicated()
    frame = frame[~(duplicated_uid | duplicated_shape)].reset_index(drop=True)
    date = frame["approval_date"].astype(str).str.replace(r"\D", "", regex=True).str[:8]
    frame["approval_date"] = date.where(date.str.len() == 8, None)
    frame["in_2022"] = ~(frame["approval_date"].fillna("0") > HISTORY_CUTOFF)
    height = pd.to_numeric(frame.pop("height_raw"), errors="coerce")
    frame["height_m"] = height.where(height > 0)
    frame["height_source"] = np.where(frame["height_m"].notna(), "recorded_A16", "unknown")
    frame["building_id"] = np.arange(1, len(frame) + 1, dtype=np.int64)
    stats = {"features_in_domain": raw_count, "duplicates_removed": int(raw_count - len(frame)),
             "kept": int(len(frame)), "approved_after_cutoff": int((~frame["in_2022"]).sum()),
             "with_recorded_height": int(frame["height_m"].notna().sum())}
    return frame, stats


def load_roads(paths, region, bbox):
    import pandas as pd

    frame = pd.concat([read_vectors(p, bbox, columns=["SCLS"]) for p in paths], ignore_index=True)
    frame = clean(frame, region)
    return frame, {"features_in_domain": int(len(frame))}


def load_rivers(river_zip, names_zip, region, bbox):
    """Real-width water polygons cut by the named river polygons (DS07 list).

    A real-width polygon often joins a main river and the mouths of its tributaries; cutting it by the named river
    polygons keeps each tributary's water under its own name. Where named polygons overlap, the larger river keeps
    the overlap. Water outside every named polygon stays unnamed."""
    import geopandas as gpd
    import pandas as pd
    from shapely.ops import unary_union

    water = clean(read_vectors(river_zip, bbox, columns=["UFID"]), region)
    water["river_name"] = None
    water["river_grade"] = None
    if names_zip is not None:
        named = clean(read_vectors(names_zip, bbox, columns=["rivnm", "rivgrd2"]), region.buffer(5000))
        named = named[named["rivnm"].notna()].dissolve(by="rivnm", aggfunc="first").reset_index()
        named = named.assign(area=named.geometry.area).sort_values("area", ascending=False)
        claimed, own = None, []
        for geom in named.geometry.values:
            own.append(geom if claimed is None else geom.difference(claimed))
            claimed = geom if claimed is None else claimed.union(geom)
        named = named.set_geometry(own, crs=named.crs)
        named = named[~named.geometry.is_empty]
        pieces = gpd.overlay(water, named[["rivnm", "rivgrd2", "geometry"]], how="intersection", keep_geom_type=True)
        pieces["river_name"], pieces["river_grade"] = pieces["rivnm"], pieces["rivgrd2"]
        rest = water.copy()
        rest["geometry"] = rest.geometry.difference(unary_union(named.geometry.values))
        rest = rest[~rest.geometry.is_empty]
        water = gpd.GeoDataFrame(pd.concat([pieces[["UFID", "river_name", "river_grade", "geometry"]],
                                            rest[["UFID", "river_name", "river_grade", "geometry"]]], ignore_index=True),
                                 crs=water.crs)
        water["geometry"] = polygonal(water.geometry.values)
        water = water[water.geometry.notna()]
        water = water[water.geometry.area > 1.0].reset_index(drop=True)
    names = sorted({n for n in water["river_name"] if n})
    water["river_id"] = [names.index(n) + 1 if n else len(names) + 1 for n in water["river_name"]]
    table = [{"river_id": i + 1, "name": n} for i, n in enumerate(names)] + [{"river_id": len(names) + 1, "name": None}]
    stats = {"polygons": int(len(water)), "named": int(water["river_name"].notna().sum()), "rivers": len(names),
             "named_area_km2": float(water.loc[water["river_name"].notna()].geometry.area.sum() / 1e6),
             "unnamed_area_km2": float(water.loc[water["river_name"].isna()].geometry.area.sum() / 1e6)}
    return water, table, stats


# ---------------------------------------------------------------- rasters

def profile(grid, dtype, nodata):
    height, width = detail_shape(grid)
    return {"driver": "GTiff", "dtype": dtype, "nodata": nodata, "width": width, "height": height, "count": 1,
            "crs": f"EPSG:{CRS_EPSG}", "transform": detail_transform(grid), "compress": "deflate",
            "predictor": 3 if dtype == "float32" else 2, "tiled": True, "blockxsize": 512, "blockysize": 512,
            "BIGTIFF": "IF_SAFER"}


def burn(frame, values, out_shape, transform, bounds):
    from shapely.geometry import box

    if frame is None or not len(frame):
        return np.zeros(out_shape, dtype=np.uint16)
    hits = frame.sindex.query(box(*bounds), predicate="intersects")
    if not len(hits):
        return np.zeros(out_shape, dtype=np.uint16)
    shapes = ((frame.geometry.values[i], int(values[i])) for i in hits)
    # Pixel centre inside the polygon (all_touched=False), so narrow gaps between footprints stay open.
    return rasterize(shapes, out_shape=out_shape, transform=transform, fill=0, dtype="uint16", all_touched=False)


def read_terrain(src, bounds, out_shape, transform, resampling):
    out = np.full(out_shape, np.nan, dtype=np.float32)
    window = from_bounds(*bounds, transform=src.transform).round_offsets().round_lengths()
    window = Window(window.col_off - 2, window.row_off - 2, window.width + 4, window.height + 4)
    data = src.read(1, window=window, boundless=True, fill_value=src.nodata if src.nodata is not None else NODATA_F,
                    masked=False).astype(np.float32)
    nodata = src.nodata
    if nodata is not None:
        data = np.where(data == nodata, np.nan, data)
    reproject(data, out, src_transform=src.window_transform(window), src_crs=src.crs, dst_transform=transform,
              dst_crs=src.crs, resampling=resampling, src_nodata=np.nan, dst_nodata=np.nan)
    return out


def read_worldcover(paths, bounds, out_shape, transform):
    out = np.zeros(out_shape, dtype=np.uint8)
    for path in paths:
        with rasterio.open(path) as src:
            left, bottom, right, top = transform_bounds(f"EPSG:{CRS_EPSG}", src.crs, *bounds, densify_pts=21)
            pad = 4 * src.res[0]
            window = from_bounds(left - pad, bottom - pad, right + pad, top + pad, transform=src.transform)
            window = window.round_offsets().round_lengths().intersection(Window(0, 0, src.width, src.height))
            data = src.read(1, window=window)
            part = np.zeros(out_shape, dtype=np.uint8)
            reproject(data, part, src_transform=src.window_transform(window), src_crs=src.crs, dst_transform=transform,
                      dst_crs=f"EPSG:{CRS_EPSG}", resampling=Resampling.nearest, src_nodata=0, dst_nodata=0)
            out = np.where(out == 0, part, out)
    return out


def surface_classes(building, river, road, worldcover):
    """Priority: building > real-width river > road > WorldCover > unknown (§8.2 of the integration brief)."""
    lookup = np.full(256, SURFACE_CODE["unknown"], dtype=np.uint8)
    for code, name in WORLDCOVER_CLASS.items():
        lookup[code] = SURFACE_CODE[name]
    cls = lookup[worldcover]
    cls = np.where(road, SURFACE_CODE["impervious"], cls)
    cls = np.where(river, SURFACE_CODE["water"], cls)
    return np.where(building, SURFACE_CODE["roof"], cls).astype(np.uint8)


def class_tables():
    manning = np.array([SURFACE_CLASSES[n][0] if SURFACE_CLASSES[n][0] is not None else SURFACE_CLASSES["impervious"][0]
                        for n in SURFACE_ORDER], dtype=np.float32)  # roof pixels sit 6 m up; n only needs a value
    infiltration = np.array([SURFACE_CLASSES[n][1] for n in SURFACE_ORDER], dtype=np.float32)
    storage = np.array([SURFACE_CLASSES[n][2] for n in SURFACE_ORDER], dtype=np.float32)
    return manning, infiltration, storage


# ---------------------------------------------------------------- build

LAYERS = ("ground_dem_2p5m", "physics_dem_2p5m", "building_mask_2p5m", "road_mask_2p5m", "river_mask_2p5m",
          "surface_class_2p5m", "manning_2p5m", "infiltration_2p5m", "microstorage_2p5m")


def build(dataset, grid, region, out_dir=None, *, force=False, log=print):
    """Build (or reuse) the spatial model; returns (out_dir, manifest)."""
    dataset = Path(dataset)
    out = Path(out_dir or static_root(dataset) / "spatial_model")
    src = sources(dataset)
    if src["terrain"] is None:
        raise FileNotFoundError("reconstructed terrain missing: run python -m antiflood.sfincs_v2.terrain first")
    key_parts = {"version": VERSION, "grid": grid.__dict__, "tile_cells": TILE_CELLS, "history_cutoff": HISTORY_CUTOFF,
                 "surface_classes": SURFACE_CLASSES, "worldcover_map": WORLDCOVER_CLASS,
                 "wall_m": BUILDING_WALL_M,
                 "inputs": {k: file_identity(v if isinstance(v, list) else [v]) for k, v in src.items()}}
    key = hashlib.sha256(json.dumps(key_parts, sort_keys=True, default=str).encode()).hexdigest()[:16]
    manifest_path = out / "spatial_model_manifest.json"
    if not force and manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("cache_key") == key and all((out / f"{n}.tif").is_file() for n in LAYERS):
            log(f"spatial model reused ({key})")
            return out, manifest
    out.mkdir(parents=True, exist_ok=True)
    (out / "previews").mkdir(exist_ok=True)
    timing = {}
    t0 = time.perf_counter()
    bounds = (grid.x0, grid.y0, grid.x0 + grid.nx * grid.dx, grid.y0 + grid.ny * grid.dx)
    layers = {}

    t = time.perf_counter()
    buildings, building_stats = (load_buildings(src["buildings"], region, bounds) if src["buildings"] else (None, None))
    timing["read_buildings_s"] = time.perf_counter() - t
    log(f"buildings: {building_stats}")
    t = time.perf_counter()
    roads, road_stats = load_roads(src["roads"], region, bounds) if src["roads"] else (None, None)
    timing["read_roads_s"] = time.perf_counter() - t
    log(f"roads: {road_stats}")
    t = time.perf_counter()
    rivers, river_table, river_stats = (load_rivers(src["river"], src["river_names"], region, bounds)
                                        if src["river"] else (None, [], None))
    timing["read_rivers_s"] = time.perf_counter() - t
    log(f"rivers: {river_stats}")
    layers["buildings"] = "footprints" if buildings is not None else "unavailable"
    layers["roads"] = "road_polygons" if roads is not None else "unavailable"
    layers["river_geometry"] = "real_width_polygons" if rivers is not None else "unavailable"
    layers["landcover"] = "worldcover_10m" if src["worldcover"] else "unknown_only"
    layers["terrain"] = "reconstructed_5m_provisional"

    physics_in = buildings[buildings["in_2022"]] if buildings is not None else None
    manning_t, infil_t, store_t = class_tables()
    ny, nx = grid.ny, grid.nx
    cells = {
        "building_fraction": np.zeros((ny, nx), np.float32), "fully_covered": np.zeros((ny, nx), bool),
        "east_blocked": np.zeros((ny, nx - 1), bool), "south_blocked": np.zeros((ny - 1, nx), bool),
        "east_open_fraction": np.ones((ny, nx - 1), np.float32), "south_open_fraction": np.ones((ny - 1, nx), np.float32),
        "connectivity_warning": np.zeros((ny, nx), bool), "water_fraction": np.zeros((ny, nx), np.float32),
        "river_id": np.zeros((ny, nx), np.uint16), "ground_mean": np.full((ny, nx), np.nan, np.float32),
        "ground_min_open": np.full((ny, nx), np.nan, np.float32),
        "class_area": np.zeros((ny, nx, len(SURFACE_ORDER)), np.float32),
    }
    overlap = {"building_on_road_px": 0, "road_on_river_px": 0, "building_on_river_px": 0, "worldcover_missing_px": 0}
    px_area = DETAIL_M * DETAIL_M
    t = time.perf_counter()
    dst = {name: rasterio.open(out / f"{name}.tif.part", "w", **profile(grid, dtype, nodata))
           for name, dtype, nodata in (("ground_dem_2p5m", "float32", NODATA_F), ("physics_dem_2p5m", "float32", NODATA_F),
                                       ("building_mask_2p5m", "uint8", None), ("road_mask_2p5m", "uint8", None),
                                       ("river_mask_2p5m", "uint16", None), ("surface_class_2p5m", "uint8", 255),
                                       ("manning_2p5m", "float32", NODATA_F), ("infiltration_2p5m", "float32", NODATA_F),
                                       ("microstorage_2p5m", "float32", NODATA_F))}
    try:
        with rasterio.open(src["terrain"]) as terrain:
            for k, (r0, r1, c0, c1) in enumerate(tiles(grid)):
                window = tile_window(r0, r1, c0, c1)
                shape = (int(window.height), int(window.width))
                tb = tile_bounds(grid, r0, r1, c0, c1)
                tr = rasterio.windows.transform(window, detail_transform(grid))
                ground = read_terrain(terrain, tb, shape, tr, Resampling.bilinear)
                building = burn(physics_in, np.ones(len(physics_in), np.uint16) if physics_in is not None else [], shape, tr, tb) > 0
                road = burn(roads, np.ones(len(roads), np.uint16) if roads is not None else [], shape, tr, tb) > 0
                river_id = burn(rivers, rivers["river_id"].values if rivers is not None else [], shape, tr, tb)
                river = river_id > 0
                wc = read_worldcover(src["worldcover"], tb, shape, tr) if src["worldcover"] else np.zeros(shape, np.uint8)
                overlap["building_on_road_px"] += int((building & road).sum())
                overlap["road_on_river_px"] += int((road & river).sum())
                overlap["building_on_river_px"] += int((building & river).sum())
                overlap["worldcover_missing_px"] += int((wc == 0).sum())
                cls = surface_classes(building, river, road, wc)
                valid = np.isfinite(ground)
                physics = bld.physics_elevation(np.where(valid, ground, NODATA_F), building & valid)
                physics = np.where(valid, physics, NODATA_F)
                dst["ground_dem_2p5m"].write(np.where(valid, ground, NODATA_F).astype(np.float32), 1, window=window)
                dst["physics_dem_2p5m"].write(physics.astype(np.float32), 1, window=window)
                dst["building_mask_2p5m"].write(building.astype(np.uint8), 1, window=window)
                dst["road_mask_2p5m"].write(road.astype(np.uint8), 1, window=window)
                dst["river_mask_2p5m"].write(river_id.astype(np.uint16), 1, window=window)
                dst["surface_class_2p5m"].write(cls, 1, window=window)
                dst["manning_2p5m"].write(manning_t[cls], 1, window=window)
                dst["infiltration_2p5m"].write(infil_t[cls], 1, window=window)
                dst["microstorage_2p5m"].write(store_t[cls], 1, window=window)

                # 30 m summaries: building faces are taken one cell beyond the tile, so read a one-cell margin.
                summary = bld.coarse_summary(building)
                cs = (slice(r0, r1), slice(c0, c1))
                cells["building_fraction"][cs] = summary["building_fraction"]
                cells["fully_covered"][cs] = summary["fully_covered"]
                cells["east_blocked"][r0:r1, c0:c1 - 1] = summary["east_blocked"]
                cells["south_blocked"][r0:r1 - 1, c0:c1] = summary["south_blocked"]
                cells["east_open_fraction"][r0:r1, c0:c1 - 1] = summary["east_open_fraction"]
                cells["south_open_fraction"][r0:r1 - 1, c0:c1] = summary["south_open_fraction"]
                cells["connectivity_warning"][cs] = bld.connectivity_warning(building)
                blocks = lambda a: bld.blocks(a)  # noqa: E731
                cells["water_fraction"][cs] = blocks(river).mean(axis=(2, 3))
                ids = blocks(river_id).reshape(r1 - r0, c1 - c0, S * S)
                cells["river_id"][cs] = _majority(ids)
                with np.errstate(all="ignore"):
                    gb = blocks(ground)
                    cells["ground_mean"][cs] = np.nanmean(gb, axis=(2, 3))
                    open_ground = np.where(building, np.nan, ground)
                    cells["ground_min_open"][cs] = np.nanmin(blocks(open_ground), axis=(2, 3))
                cb = blocks(cls)
                for code, name in enumerate(SURFACE_ORDER):
                    if name != "roof":
                        cells["class_area"][cs + (slice(code, code + 1),)] = ((cb == code).sum(axis=(2, 3)) * px_area)[..., None]
                log(f"tile {k + 1}: rows {r0}-{r1}, cols {c0}-{c1}")
        # Faces on tile seams.
        _seam_faces(out, grid, dst, cells)
    finally:
        for handle in dst.values():
            handle.close()
    for name in dst:
        (out / f"{name}.tif.part").replace(out / f"{name}.tif")
    timing["rasters_s"] = time.perf_counter() - t

    with rasterio.open(out / "building_fraction_30m.tif", "w", driver="GTiff", dtype="float32", nodata=NODATA_F,
                       width=nx, height=ny, count=1, crs=f"EPSG:{CRS_EPSG}",
                       transform=from_origin(grid.x0, grid.y0 + ny * grid.dx, grid.dx, grid.dx), compress="deflate") as f:
        f.write(cells["building_fraction"], 1)
    np.savez_compressed(out / "cells_30m.npz", surface_order=np.array(SURFACE_ORDER), **cells)

    t = time.perf_counter()
    if buildings is not None:
        export = buildings[["building_id", "building_uid", "use_name", "approval_date", "in_2022", "height_m",
                            "height_source", "source_file", "geometry"]].copy()
        export["physics_wall_m"] = np.where(export["in_2022"], BUILDING_WALL_M, np.nan)
        write_gpkg(export, out / "buildings.gpkg", "buildings")
    if rivers is not None:
        write_gpkg(rivers, out / "river_network.gpkg", "water_polygons")
    timing["vector_export_s"] = time.perf_counter() - t
    timing["total_s"] = time.perf_counter() - t0
    previews(out, grid)

    manifest = {
        "cache_key": key, "version": VERSION, "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "grid": {"crs": f"EPSG:{CRS_EPSG}", "cell_m": CELL_M, "detail_m": DETAIL_M, "subgrid_pixels": S,
                 **grid.__dict__, "detail_shape": list(detail_shape(grid)),
                 "detail_transform": list(detail_transform(grid))[:6]},
        "layers": layers,
        "inputs": {k: [{"path": str(Path(p).relative_to(dataset)), "bytes": Path(p).stat().st_size, "sha256": sha256(p)}
                       for p in (v if isinstance(v, list) else [v]) if p is not None] for k, v in src.items()},
        "rules": {
            "terrain": "5 m TIN reconstruction (contours as breaklines, spot heights), bilinear to 2.5 m; "
                       "FABDEM fill where terrain_source_mask_5m = 2. Resampling adds no 2.5 m information.",
            "vertical_datum": "TIN part: national orthometric height (Incheon mean sea level) by the survey law, not "
                              "stated in the file; FABDEM part: EGM2008, not converted. Mixed, so provisional.",
            "buildings": f"AL_D010 footprints, pixel centre inside, A13 approval date after {HISTORY_CUTOFF} left out; "
                         f"physics DEM = ground + {BUILDING_WALL_M} m virtual wall, not a building height",
            "roads": "N3A_A0010000 road polygons → impervious; no road lowering, no kerbs",
            "landcover": "ESA WorldCover 2021 v200 10 m, nearest; built-up is a class approximation, not imperviousness",
            "surface_priority": "building > real-width river > road > WorldCover > unknown",
            "river": "N3A_E0032111 real-width polygons; names from the DS07 river area list by largest overlap",
        },
        "codes": {"surface_class": SURFACE_CODE, "river_mask": river_table,
                  "surface_parameters": {n: {"manning": v[0], "infiltration_mm_h": v[1], "micro_storage_mm": v[2]}
                                         for n, v in SURFACE_CLASSES.items()}},
        "stats": {"buildings": building_stats, "roads": road_stats, "rivers": river_stats, "overlap_px": overlap,
                  "fully_covered_cells": int(cells["fully_covered"].sum()),
                  "blocked_faces": int(cells["east_blocked"].sum() + cells["south_blocked"].sum()),
                  "connectivity_warning_cells": int(cells["connectivity_warning"].sum()),
                  "surface_area_km2": {n: float(cells["class_area"][..., i].sum() / 1e6)
                                       for i, n in enumerate(SURFACE_ORDER)}},
        "timing_s": timing,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return out, manifest


def write_gpkg(frame, path, layer, mode="w"):
    """GeoPackage written on the Linux file system first: SQLite locking fails on mounted Windows drives."""
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / path.name
        if mode == "a" and path.is_file():
            shutil.copy2(path, local)
        frame.to_file(local, layer=layer, driver="GPKG", mode=mode)
        shutil.copy2(local, path)


def _majority(ids):
    """Most frequent non-zero id per cell (0 where none)."""
    out = np.zeros(ids.shape[:2], dtype=np.uint16)
    flat = ids.reshape(-1, ids.shape[-1])
    nonzero = (flat > 0).any(axis=1)
    for index in np.nonzero(nonzero)[0]:
        values, counts = np.unique(flat[index][flat[index] > 0], return_counts=True)
        out.flat[index] = values[np.argmax(counts)]
    return out


def _seam_faces(out, grid, dst, cells):
    """Recompute blocked faces that straddle tile seams from the written building mask."""
    dst["building_mask_2p5m"].close()
    with rasterio.open(out / "building_mask_2p5m.tif.part") as src:
        for c in range(TILE_CELLS, grid.nx, TILE_CELLS):
            strip = src.read(1, window=Window((c - 1) * S, 0, 2 * S, grid.ny * S)).astype(bool)
            s = bld.coarse_summary(strip)
            cells["east_blocked"][:, c - 1] = s["east_blocked"][:, 0]
            cells["east_open_fraction"][:, c - 1] = s["east_open_fraction"][:, 0]
        for r in range(TILE_CELLS, grid.ny, TILE_CELLS):
            strip = src.read(1, window=Window(0, (r - 1) * S, grid.nx * S, 2 * S)).astype(bool)
            s = bld.coarse_summary(strip)
            cells["south_blocked"][r - 1, :] = s["south_blocked"][0, :]
            cells["south_open_fraction"][r - 1, :] = s["south_open_fraction"][0, :]


def roof_table(spatial_dir, grid, rain_cells, target_cells):
    """Roof transfers for the whole grid, tile by tile with a 1 km halo (§5.3 step 5).

    rain_cells: (ny, nx) north-up cells where rain is applied (roof pixels elsewhere are ignored);
    target_cells: cells that may receive roof runoff (active land). Receivers are open, non-water pixels.
    Returns flat north-up (source, target, area_m2) and the roof area that had no receiver within the halo.
    """
    from scipy import ndimage

    spatial_dir = Path(spatial_dir)
    px_area = DETAIL_M * DETAIL_M
    keys = []
    counts = []
    height, width = detail_shape(grid)
    with rasterio.open(spatial_dir / "building_mask_2p5m.tif") as bsrc, \
            rasterio.open(spatial_dir / "surface_class_2p5m.tif") as csrc:
        for r0, r1, c0, c1 in tiles(grid):
            row0, row1 = max(0, r0 * S - ROOF_HALO_PX), min(height, r1 * S + ROOF_HALO_PX)
            col0, col1 = max(0, c0 * S - ROOF_HALO_PX), min(width, c1 * S + ROOF_HALO_PX)
            window = Window(col0, row0, col1 - col0, row1 - row0)
            building = bsrc.read(1, window=window).astype(bool)
            cls = csrc.read(1, window=window)
            pr = np.arange(row0, row1) // S
            pc = np.arange(col0, col1) // S
            target_px = target_cells[np.ix_(pr, pc)]
            ground_ok = ~building & (cls != SURFACE_CODE["water"]) & target_px
            core = np.zeros_like(building)
            core[r0 * S - row0:r1 * S - row0, c0 * S - col0:c1 * S - col0] = True
            roof = building & core & rain_cells[np.ix_(pr, pc)]
            if not roof.any():
                continue
            if not ground_ok.any():
                raise ValueError("no open ground in a roof tile window")
            dist, (nr, nc) = ndimage.distance_transform_edt(~ground_ok, return_indices=True)
            rr, cc = np.nonzero(roof)
            if (dist[rr, cc] >= ROOF_HALO_PX - S).any():
                raise ValueError("a roof pixel has no open ground within the halo; enlarge ROOF_HALO_PX")
            source = (pr[rr]) * grid.nx + pc[cc]
            target = pr[nr[rr, cc]] * grid.nx + pc[nc[rr, cc]]
            key, count = np.unique(source.astype(np.int64) * (grid.nx * grid.ny) + target, return_counts=True)
            keys.append(key)
            counts.append(count)
    if not keys:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty, np.zeros(0)
    key = np.concatenate(keys)
    count = np.concatenate(counts)
    unique, inverse = np.unique(key, return_inverse=True)
    total = np.bincount(inverse, weights=count)
    n = grid.nx * grid.ny
    return unique // n, unique % n, total * px_area


def previews(out, grid, step=8):
    """Small overview images; every 8th pixel (20 m) so a whole layer fits in memory."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap

    def thin(name):
        with rasterio.open(out / f"{name}.tif") as src:
            h, w = src.height // step, src.width // step
            return src.read(1, out_shape=(h, w), resampling=Resampling.nearest)

    cls = thin("surface_class_2p5m")
    colors = {"impervious": "#9e9e9e", "roof": "#3b3b3b", "bare": "#d9c7a3", "cropland": "#e6d96b", "grassland": "#a8d08d",
              "forest": "#3f7f3f", "wetland": "#6fb7b7", "water": "#3d7cc9", "unknown": "#ffffff"}
    cmap = ListedColormap([colors[n] for n in SURFACE_ORDER])
    fig, ax = plt.subplots(figsize=(12, 10), dpi=110)
    ax.imshow(np.where(cls == 255, np.nan, cls), cmap=cmap, vmin=-0.5, vmax=len(SURFACE_ORDER) - 0.5, interpolation="nearest")
    handles = [plt.Rectangle((0, 0), 1, 1, color=colors[n]) for n in SURFACE_ORDER]
    ax.legend(handles, SURFACE_ORDER, loc="lower left", fontsize=8)
    ax.set_title("Surface class (2.5 m, shown every 20 m)")
    ax.set_axis_off()
    fig.savefig(out / "previews/surface_class.png", bbox_inches="tight")
    plt.close(fig)
    # Zoom: Gangnam station area at full 2.5 m resolution.
    from pyproj import Transformer

    x, y = Transformer.from_crs("EPSG:4326", f"EPSG:{CRS_EPSG}", always_xy=True).transform(127.0276, 37.4979)  # Gangnam stn
    col = int((x - grid.x0) / DETAIL_M)
    row = int((grid.y0 + grid.ny * grid.dx - y) / DETAIL_M)
    half = 400
    height, width = detail_shape(grid)
    col, row = min(max(col, half), width - half), min(max(row, half), height - half)
    win = Window(col - half, row - half, 2 * half, 2 * half)
    with rasterio.open(out / "ground_dem_2p5m.tif") as g, rasterio.open(out / "surface_class_2p5m.tif") as c, \
            rasterio.open(out / "physics_dem_2p5m.tif") as p:
        ground, zcls, phys = g.read(1, window=win, masked=True), c.read(1, window=win), p.read(1, window=win, masked=True)
    fig, axes = plt.subplots(1, 3, figsize=(18, 6.5), dpi=110)
    axes[0].imshow(ground, cmap="terrain")
    axes[0].set_title("Ground DEM 2.5 m (5 m TIN, bilinear)")
    axes[1].imshow(phys - ground, cmap="gray_r")
    axes[1].set_title("Physics DEM minus ground (6 m virtual walls)")
    axes[2].imshow(zcls, cmap=cmap, vmin=-0.5, vmax=len(SURFACE_ORDER) - 0.5, interpolation="nearest")
    axes[2].set_title("Surface class")
    for a in axes:
        a.set_axis_off()
    fig.suptitle("Gangnam station, 2 km x 2 km")
    fig.savefig(out / "previews/gangnam_layers.png", bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    import argparse

    from .. import data as legacy
    from .prepare import domain_grid

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="rebuild even when inputs and settings are unchanged")
    parser.add_argument("--bbox", type=float, nargs=4, help="clip the domain (EPSG:5181 minx miny maxx maxy) for a test")
    parser.add_argument("--out", help="output folder (default Dataset/processed/sfincs_v2/spatial_model)")
    args = parser.parse_args()
    grid, region = domain_grid(bbox=args.bbox)
    path, manifest = build(legacy.dataset_dir(), grid, region, args.out, force=args.force)
    print(path)
    print(json.dumps(manifest["stats"], ensure_ascii=False, indent=1))
