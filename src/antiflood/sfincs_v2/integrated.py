"""Integrated Seoul SFINCS model: every acquired layer applied on its own (§5 to §8).

Cell mask. Domain = Seoul + 2 km on the WCA2D lattice. Edge cells open (msk=3) where D8 flow crosses the edge
(FABDEM outside the domain, reconstructed 30 m mean inside). Cells fully covered by buildings are excluded (msk=0).

River. Rivers with matched HRFCO stations get a water-level boundary: cells fully inside the real-width water
polygon that touch the active city become msk=2 (one band), deeper water cells are left out of the computation (msk=0,
the river acts as a reservoir with the observed level), and the remaining water cells are active receivers. Inside
those boundary and receiver cells the water pixels get a virtual bed 1 m below the lowest stage of the cell
(virtual_boundary_bed): a numerical floor, not a surveyed bed. Banks keep the terrain. A river with no cell fully
inside water keeps its channel as ordinary terrain (stage_unavailable). Cross-section lines around the boundary
band and the open edge cells let SFINCS report the river exchange and the edge outflow separately.

Drainage (an approximation without a sewer network). facilities.py rules: intake within 90 m, outfall into an
active water cell (msk=1) of the facility's own river within 500 m, never a boundary cell, where SFINCS solves no
continuity. Zones follow the district and the DEM drainage basin of the intake and drain to it by urban drainage.
"""

import json
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.windows import Window
from scipy import ndimage

from .. import data as legacy
from . import buildings as bld
from . import facilities as fac
from . import spatial
from . import stage as stg
from .config import (CELL_M, CRS_EPSG, DOMAIN_BUFFER_M, FALLBACK_MANNING, SPINUP_S, SUBGRID_PIXELS, SURFACE_ORDER,
                     VIRTUAL_BED_OFFSET_M, Quality, static_root)
from .manifest import write_manifest
from .model import MSK_ACTIVE, MSK_INACTIVE, MSK_OUTFLOW, MSK_STAGE, ModelInputs, write_model
from .prepare import EVENT_END, EVENT_START, FLOW_MARGIN_CELLS, classify_edge, domain_grid, north_affine, read_dem

S = SUBGRID_PIXELS
EIGHT = np.ones((3, 3), dtype=bool)


def cell_centres(grid):
    xs = grid.x0 + (np.arange(grid.nx) + 0.5) * CELL_M
    ys = grid.y0 + grid.ny * CELL_M - (np.arange(grid.ny) + 0.5) * CELL_M
    return np.stack(np.meshgrid(xs, ys), -1).reshape(-1, 2)  # north-up flat order


def ring_lines(cells_north, grid, name):
    """Closed polylines around a set of cells, counter-clockwise outside, clockwise around holes."""
    from shapely.geometry import box
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union

    north = grid.y0 + grid.ny * CELL_M
    rows, cols = np.nonzero(cells_north)
    union = unary_union([box(grid.x0 + c * CELL_M, north - (r + 1) * CELL_M, grid.x0 + (c + 1) * CELL_M, north - r * CELL_M)
                         for r, c in zip(rows, cols)])
    parts = list(union.geoms) if hasattr(union, "geoms") else [union]
    lines = []
    for k, part in enumerate(parts):
        part = orient(part, sign=1.0)
        lines.append((f"{name}_{k:03d}_out", np.asarray(part.exterior.coords)))
        for h, hole in enumerate(part.interiors):
            lines.append((f"{name}_{k:03d}_hole{h:02d}", np.asarray(hole.coords)))
    return lines


def district_cells(grid):
    from shapely.geometry import shape
    from rasterio.warp import transform_geom

    from ..regions import collection

    features = [f for f in collection()["features"] if f["properties"].get("level") == "district"]
    names = [f["properties"]["name"] for f in features]
    shapes = ((transform_geom("EPSG:4326", f"EPSG:{CRS_EPSG}", f["geometry"]), i + 1) for i, f in enumerate(features))
    ids = rasterize(shapes, out_shape=(grid.ny, grid.nx), transform=north_affine(grid), fill=0, dtype="int32")
    lookup = np.array([None] + names, dtype=object)
    return lookup[ids.reshape(-1)]


def river_boundaries(grid, cells, river_table, inside, stations, log):
    """Boundary band, deep water and receivers per gauged river; stage interpolation weights per water cell."""
    names = {r["river_id"]: r["name"] for r in river_table}
    by_river = {}
    for s in stations:
        if s["status"] == "matched":
            by_river.setdefault(s["river"], []).append(s)
    water_all = cells["water_fraction"] >= 0.5
    full_all = cells["water_fraction"] >= 0.999
    rivers = {}
    interior_all = np.zeros_like(inside)
    for river, river_stations in sorted(by_river.items()):
        ids = [i for i, n in names.items() if n == river]
        on_river = np.isin(cells["river_id"], ids) & inside
        water = on_river & water_all
        full = on_river & full_all
        info = {"stations": [s["name"] for s in river_stations], "water_cells": int(water.sum()), "full_cells": int(full.sum())}
        if not full.any():
            info["status"] = "stage_unavailable: no 30 m cell lies fully inside the real-width water polygon"
            rivers[river] = info
            continue
        interior = ndimage.binary_erosion(full, structure=EIGHT, border_value=1)
        info["layers"] = "two_layer" if interior.any() else "single_layer"
        if not interior.any():
            interior = full
        rivers[river] = dict(info, water=water, interior=interior, status="observed_boundary")
        interior_all |= interior
    active_land = inside & ~interior_all
    band_all = interior_all & ndimage.binary_dilation(active_land, structure=EIGHT)
    for river, info in rivers.items():
        if "interior" not in info:
            continue
        band = info["interior"] & band_all
        deep = info["interior"] & ~band_all
        receivers = info["water"] & ~info["interior"] & ndimage.binary_dilation(band, structure=EIGHT)
        info.update(band=band, deep=deep, receivers=receivers, band_cells=int(band.sum()), deep_cells=int(deep.sum()),
                    receiver_cells=int(receivers.sum()))
        # Interpolation over every water cell of the river, along the channel.
        cells_rc = np.argwhere(info["water"] | info["interior"])
        mask = info["water"] | info["interior"]
        order, i, j, w, flag, st = stg.interpolation(cells_rc, mask, by_river[river], grid)
        info.update(cells_rc=cells_rc, i=i, j=j, w=w, flag=flag, station_order=order,
                    snap_m={s["name"]: s["snap_distance_m"] for s in st})
        log(f"river {river}: {info['band_cells']} boundary, {info['deep_cells']} deep, {info['receiver_cells']} "
            f"receivers, stations {order}, {info['layers']}")
    return rivers


def stage_series(stations, names):
    """Common 10-minute axis over all observations and EL.m per named station (NaN where undefined)."""
    use = [s for s in stations if s["name"] in names]
    start = min(s["series"]["time"][0] for s in use)
    end = max(s["series"]["time"][-1] for s in use)
    axis = None
    values = []
    for name in names:
        s = next(x for x in use if x["name"] == name)
        axis, v = stg.regular(s["series"], start.astype(object), end.astype(object))
        values.append(v)
    return axis, np.stack(values)  # (stations, times)


def write_model_elevation(spatial_dir, out_path, grid, bed_cells):
    """Physics DEM with the virtual bed in the water pixels of boundary and receiver cells; other pixels unchanged."""
    profile = spatial.profile(grid, "float32", spatial.NODATA_F)
    with rasterio.open(spatial_dir / "physics_dem_2p5m.tif") as phys, rasterio.open(spatial_dir / "river_mask_2p5m.tif") as riv, \
            rasterio.open(out_path.with_suffix(".tif.part"), "w", **profile) as dst:
        for r0, r1, c0, c1 in spatial.tiles(grid):
            window = spatial.tile_window(r0, r1, c0, c1)
            z = phys.read(1, window=window)
            water = riv.read(1, window=window) > 0
            bed = np.kron(bed_cells[r0:r1, c0:c1], np.ones((S, S), dtype=np.float32))
            z = np.where(water & np.isfinite(bed), np.minimum(z, bed), z).astype(np.float32)
            dst.write(z, 1, window=window)
    out_path.with_suffix(".tif.part").replace(out_path)


def open_raster(path, name):
    import rioxarray

    da = rioxarray.open_rasterio(path, chunks={"x": 4096, "y": 4096}, masked=False).squeeze("band", drop=True)
    return da.rename(name)


def prepare_integrated(dataset=None, *, bbox=None, name=None, event_start=EVENT_START, event_end=EVENT_END, quiet=True,
                       force_spatial=False, log=print):
    t_start = time.perf_counter()
    timing = {}
    dataset = Path(dataset or legacy.dataset_dir())
    grid, region = domain_grid(bbox=bbox)
    name = name or ("seoul_integrated" if bbox is None else "integrated_bbox_" + "_".join(f"{v:.0f}" for v in bbox))
    out = static_root(dataset) / name
    model_dir = out / "model"
    out.mkdir(parents=True, exist_ok=True)
    spatial_dir = static_root(dataset) / ("spatial_model" if bbox is None else f"spatial_model_{name}")
    t = time.perf_counter()
    spatial_dir, smanifest = spatial.build(dataset, grid, region, spatial_dir, force=force_spatial, log=log)
    timing["spatial_model_s"] = time.perf_counter() - t
    cells = dict(np.load(spatial_dir / "cells_30m.npz", allow_pickle=False))
    river_table = smanifest["codes"]["river_mask"]
    layers = smanifest["layers"]

    # Mask and edges.
    t = time.perf_counter()
    margin = FLOW_MARGIN_CELLS
    dem_margin = read_dem(dataset, grid, margin)
    core = (slice(margin, margin + grid.ny), slice(margin, margin + grid.nx))
    ground30 = cells["ground_mean"]
    dem_margin[core] = np.where(np.isfinite(ground30), ground30, dem_margin[core])
    affine_margin = north_affine(grid, margin)
    inside_margin = rasterize([region], out_shape=dem_margin.shape, transform=affine_margin).astype(bool)
    inside_margin &= np.isfinite(dem_margin)
    edge_out, flw = classify_edge(dem_margin, inside_margin, affine_margin)
    inside = inside_margin[core]
    mask = np.where(inside, MSK_ACTIVE, MSK_INACTIVE).astype(np.uint8)
    mask[inside & edge_out[core]] = MSK_OUTFLOW
    building_cells = inside & cells["fully_covered"]
    mask[building_cells] = MSK_INACTIVE
    basins = flw.basins().reshape(dem_margin.shape)[core].reshape(-1)

    # River stage boundary.
    stations = stg.stations(dataset)
    rivers = river_boundaries(grid, cells, river_table, inside & ~building_cells, stations, log)
    gauged = {r: i for r, i in rivers.items() if "band" in i}
    station_names = sorted({n for i in gauged.values() for n in i["station_order"]})
    stage = None
    bed_cells = np.full((grid.ny, grid.nx), np.nan, np.float32)
    if gauged:
        axis, values = stage_series(stations, station_names)
        index_of = {n: k for k, n in enumerate(station_names)}
        cell_flat, cell_i, cell_j, cell_w, cell_flag, cell_river, cell_kind = [], [], [], [], [], [], []
        for river, info in gauged.items():
            gi = np.array([index_of[n] for n in info["station_order"]])
            si, sj = gi[info["i"]], gi[info["j"]]
            series = (1 - info["w"])[:, None] * values[si] + info["w"][:, None] * values[sj]
            lowest = np.nanmin(series, axis=1)
            r, c = info["cells_rc"][:, 0], info["cells_rc"][:, 1]
            kind = np.where(info["band"][r, c], "boundary", np.where(info["deep"][r, c], "deep",
                            np.where(info["receivers"][r, c], "receiver", "channel")))
            bedded = (kind == "boundary") | (kind == "receiver")
            bed_cells[r[bedded], c[bedded]] = lowest[bedded] - VIRTUAL_BED_OFFSET_M
            mask[info["band"]] = MSK_STAGE
            mask[info["deep"]] = MSK_INACTIVE
            cell_flat.append(r * grid.nx + c)
            cell_i.append(si)
            cell_j.append(sj)
            cell_w.append(info["w"])
            cell_flag.append(info["flag"].astype(str))
            cell_river.append(np.full(len(r), river, dtype=object).astype(str))
            cell_kind.append(kind.astype(str))
        stage = {"axis": axis, "values": values, "flat": np.concatenate(cell_flat), "i": np.concatenate(cell_i),
                 "j": np.concatenate(cell_j), "w": np.concatenate(cell_w), "flag": np.concatenate(cell_flag),
                 "river": np.concatenate(cell_river), "kind": np.concatenate(cell_kind)}
    timing["mask_and_river_s"] = time.perf_counter() - t

    # Model elevation (virtual bed only inside gauged water) and roughness.
    t = time.perf_counter()
    elevation_path = out / "model_elevation_2p5m.tif"
    write_model_elevation(spatial_dir, elevation_path, grid, bed_cells)
    timing["model_elevation_s"] = time.perf_counter() - t

    # Buildings: thin dams between active cells.
    active = mask == MSK_ACTIVE
    north = grid.y0 + grid.ny * CELL_M
    dams = bld.thin_dam_lines(cells["east_blocked"], cells["south_blocked"], grid.x0, north, CELL_M, active)

    # Roof rain: every roof pixel in a cell where rain falls goes to the nearest open pixel of an active land cell.
    t = time.perf_counter()
    rain_cells = inside & ((mask == MSK_ACTIVE) | (mask == MSK_OUTFLOW) | building_cells)
    src_cell, dst_cell, roof_area = spatial.roof_table(spatial_dir, grid, rain_cells, active)
    timing["roof_transfers_s"] = time.perf_counter() - t
    class_area = cells["class_area"]
    np.savez_compressed(out / "roof_transfers.npz", source=src_cell, target=dst_cell, area_m2=roof_area,
                        class_area=class_area, surface_order=np.array(SURFACE_ORDER), nx=grid.nx, ny=grid.ny,
                        order="north-up flat cell index r*nx+c")

    # Facilities.
    t = time.perf_counter()
    facility_list = fac.facilities(dataset)
    flat_xy = cell_centres(grid)
    land = (active & (cells["water_fraction"] < 0.5)).reshape(-1)
    elevation30 = np.nan_to_num(cells["ground_min_open"], nan=1e9).reshape(-1)
    districts = district_cells(grid)
    river_names = {r["river_id"]: r["name"] for r in river_table}
    lookup = np.array([None] + [river_names.get(i) for i in range(1, int(cells["river_id"].max()) + 1)], dtype=object)
    named_water = inside & ~building_cells & (cells["water_fraction"] >= 0.5) & (cells["river_id"] > 0)
    water_name = np.where(named_water, lookup[np.clip(cells["river_id"], 0, None)], None).reshape(-1)
    outfall_ok = (named_water & (mask == MSK_ACTIVE)).reshape(-1)
    links = fac.link(facility_list, grid, flat_xy, land, water_name, outfall_ok, elevation30,
                     district_of=districts, basins=basins)
    pumps, zones = [], []
    for entry in links:
        if not entry["active"]:
            continue
        ix, iy = flat_xy[entry["intake"]]
        ox, oy = flat_xy[entry["outfall"]]
        pumps.append({"name": entry["id"], "type": "pump", "src_1": [float(ix), float(iy)], "src_2": [float(ox), float(oy)],
                      "q": float(entry["q_max_m3s"])})
        cells_z = entry.get("zone_cells")
        if cells_z is not None and len(cells_z):
            r_n, c_n = np.divmod(cells_z, grid.nx)
            south = (grid.ny - 1 - r_n) * grid.nx + c_n
            rings = fac.zone_polygon(south, grid, grid.nx)
            total = sum(abs(_ring_area(rg)) for rg in rings)
            for k, ring in enumerate(rings):
                zones.append({"name": f"{entry['id']}_z{k}", "polygon": ring, "outfall": (float(ix), float(iy)),
                              "max_outfall_rate": entry["zone_q_max_m3s"] * abs(_ring_area(ring)) / total,
                              "h_threshold": entry["h_threshold"], "dh_design_min": entry["dh_design_min"]})
    timing["facilities_s"] = time.perf_counter() - t

    # Measurement lines.
    cross = []
    stage_cells = mask == MSK_STAGE
    for river, info in gauged.items():
        cross += [(f"river_{_ascii(river)}_{n}", line) for n, line in ring_lines(info["band"], grid, "ring")]
    if (mask == MSK_OUTFLOW).any():
        cross += [(f"edge_{n}", line) for n, line in ring_lines(mask == MSK_OUTFLOW, grid, "ring")]

    # Quality flags.
    river_mode = "observed_boundary_replay" if gauged else "river_disabled_scenario"
    drainage = "experimental_zone_drainage" if zones else ("point_pumps_only" if pumps else "unavailable")
    quality = Quality(terrain="reconstructed_5m_provisional",
                      buildings=layers["buildings"], landcover=layers["landcover"], river=river_mode,
                      drainage=drainage, roads=layers["roads"], river_geometry=layers["river_geometry"],
                      model_status="provisional")

    # Model.
    t = time.perf_counter()
    tref = event_start - timedelta(seconds=SPINUP_S)
    initial = None
    points = None
    times = values_bzs = None
    placeholder = None
    if stage is not None:
        boundary = stage["kind"] == "boundary"
        points = flat_xy[stage["flat"][boundary]]
        try:
            times, values_bzs = boundary_series(stage, tref, event_end, boundary)
            initial = initial_levels(stage, grid, tref)
        except ValueError:
            # run.py rewrites the boundary series and initial levels for each window; the stored model only needs
            # a complete series of the same length, taken from the first such stretch of the record.
            p_start, p_end = complete_stretch(stage, boundary, event_end - tref)
            times, values_bzs = boundary_series(stage, p_start, p_end, boundary)
            initial = initial_levels(stage, grid, p_start)
            placeholder = {"start": str(p_start), "end": str(p_end),
                           "reason": "observed stage incomplete for the default event; replaced per window by run.py"}
    inputs = ModelInputs(
        grid=grid, elevation=open_raster(elevation_path, "elevtn"), mask=np.flipud(mask).copy(), tref=tref, tstart=tref,
        tstop=event_end, manning=open_raster(spatial_dir / "manning_2p5m.tif", "manning"), manning_default=FALLBACK_MANNING,
        stage_points=points, stage_times=times, stage_values=values_bzs, thin_dams=dams, pumps=pumps, zones=zones,
        initial_zs=None if initial is None else np.flipud(initial).copy(), cross_sections=cross,
        max_output_s=(event_end - event_start).total_seconds(),
        extra_config={"dthisout": 10.0} if cross else {},
    )
    write_model(model_dir, inputs, quiet=quiet)
    timing["hydromt_s"] = time.perf_counter() - t

    np.savez_compressed(out / "cell_mapping.npz", mask_south=np.flipud(mask), x0=grid.x0, y0=grid.y0, nx=grid.nx,
                        ny=grid.ny, dx=grid.dx)
    if stage is not None:
        np.savez_compressed(out / "river_cells.npz", axis=stage["axis"].astype("datetime64[m]").astype(np.int64),
                            axis_unit="minutes since 1970-01-01 KST", values=stage["values"], flat=stage["flat"],
                            i=stage["i"], j=stage["j"], w=stage["w"], flag=stage["flag"], river=stage["river"],
                            kind=stage["kind"], stations=np.array(station_names), bed=bed_cells)
    link_table = [{k: (v.tolist() if isinstance(v, np.ndarray) else v) for k, v in e.items() if k != "zone_cells"}
                  for e in links]
    (out / "facility_links.json").write_text(json.dumps(link_table, ensure_ascii=False, indent=2, default=str),
                                             encoding="utf-8")
    (out / "cross_sections.json").write_text(json.dumps([n for n, _ in cross], ensure_ascii=False))
    counts = {int(k): int(v) for k, v in zip(*np.unique(mask, return_counts=True))}
    station_table = [{k: v for k, v in s.items() if k != "series"} for s in stations]
    river_report = {r: {k: v for k, v in i.items() if isinstance(v, (int, float, str, list, dict))} for r, i in rivers.items()}
    timing["total_s"] = time.perf_counter() - t_start
    manifest = write_manifest(out / "manifest.json", dataset, quality=quality, extra={
        "configuration": "integrated", "spatial_hash": out.name, "spatial_model": str(spatial_dir.relative_to(dataset)),
        "spatial_model_cache_key": smanifest["cache_key"],
        "grid": {"crs": f"EPSG:{CRS_EPSG}", **grid.__dict__, "lattice": "WCA2D Seoul grid origin", "cells_by_mask": counts,
                 "subgrid_pixels": S, "subgrid_levels": 40},
        "domain": f"Seoul administrative boundary + {DOMAIN_BUFFER_M:.0f} m" + (f", clipped to {bbox}" if bbox else ""),
        "edge_rule": "msk=3 where D8 flow (Priority-Flood conditioned copy of FABDEM outside, reconstructed 30 m mean "
                     "inside) crosses the edge; closed on divides. Inflow from outside is not modelled.",
        "time": {"zone": "KST", "tref": str(tref), "event_start": str(event_start), "event_end": str(event_end),
                 "spinup_s": SPINUP_S},
        "vertical_datum": "Reconstructed terrain and HRFCO EL.m: national orthometric height (Incheon mean sea level), "
                          "by the survey law; the files do not name the datum. FABDEM fill pixels (EGM2008, not "
                          "converted) stay where terrain_source_mask_5m = 2; inside gauged water they are replaced by "
                          "the virtual bed. Provisional.",
        "terrain": "5 m TIN, bilinear to 2.5 m (alignment only); physics DEM = ground + 6 m wall in footprints",
        "buildings": {"status": layers["buildings"], "fully_covered_cells_excluded": int(building_cells.sum()),
                      "thin_dams": len(dams), "connectivity_warning_cells": int(cells["connectivity_warning"][inside].sum()),
                      "roof_area_m2": float(roof_area.sum()),
                      "rule": "6 m virtual wall above the ground, not a building height; roof rain to the nearest open "
                              "pixel of an active land cell, no loss"},
        "surface": {"status": layers["landcover"], "roads": layers["roads"],
                    "rule": "building > river > road > WorldCover > unknown; parameters of config.SURFACE_CLASSES are "
                            "initial assumptions, not measured for Seoul. Losses are computed in AntiFlood only "
                            "(SFINCS native infiltration and precipitation are off)."},
        "surface_table": "roof_transfers.npz",
        "river": {"mode": river_mode, "stations": station_table, "rivers": river_report,
                  "rule": "virtual_boundary_bed = lowest interpolated stage of the cell over the observed record - 1 m, "
                          "in water pixels of boundary and receiver cells only; not a surveyed bed"},
        "stage_file": "river_cells.npz" if stage is not None else None,
        "stored_stage_window": placeholder,
        "drainage": {"mode": drainage, "pumps": len(pumps), "zones": len(zones),
                     "facilities": len(links), "active": sum(e["active"] for e in links),
                     "recorded": sum(e["active"] and e["q_source"] == fac.RECORDED for e in links),
                     "estimated": sum(e["active"] and e["q_source"] == fac.ESTIMATED for e in links),
                     "capacity": f"{fac.RECORDED}; otherwise {fac.ESTIMATED}",
                     "approximation": "no sewer network: zones drain by SFINCS urban drainage to the pump intake"},
        "cross_sections": {"count": len(cross), "file": "cross_sections.json",
                           "rule": "river_* rings enclose the stage band (positive sign to be read from the check); "
                                   "edge_* rings enclose open edge cells"},
        "timing_s": timing,
    })
    return out, manifest


def _ring_area(ring):
    x, y = np.asarray(ring)[:, 0], np.asarray(ring)[:, 1]
    return 0.5 * np.sum(x[:-1] * y[1:] - x[1:] * y[:-1])


def _ascii(text):
    return text.encode("utf-8").hex()[:12]


def boundary_series(stage, tref, tstop, boundary):
    """(times since tref in s, (t, k) EL.m) of the boundary cells for [tref, tstop] on the 10-minute axis."""
    axis = stage["axis"] if stage["axis"].dtype.kind == "M" else stage["axis"].astype("datetime64[m]")
    t0, t1 = np.datetime64(tref.replace(tzinfo=None), "m"), np.datetime64(tstop.replace(tzinfo=None), "m")
    sel = (axis >= t0) & (axis <= t1)
    if not sel.any() or axis[sel][0] != t0 or axis[sel][-1] != t1:
        raise ValueError(f"observed stage does not cover {tref} to {tstop}")
    v = stage["values"][:, sel]
    w = stage["w"][boundary]
    cells = (1 - w)[:, None] * v[stage["i"][boundary]] + w[:, None] * v[stage["j"][boundary]]
    if not np.isfinite(cells).all():
        bad = axis[sel][~np.isfinite(cells).all(axis=0)]
        raise ValueError(f"stage gap longer than 20 minutes at {bad[:3]}")
    seconds = (axis[sel] - t0).astype("timedelta64[s]").astype(float)
    return seconds, cells.T


def complete_stretch(stage, boundary, length):
    """(start, end) of the first stretch of the given length where every boundary cell has a level."""
    from datetime import datetime

    KST = legacy.KST
    v = stage["values"]
    cells = (1 - stage["w"][boundary])[:, None] * v[stage["i"][boundary]] + \
        stage["w"][boundary][:, None] * v[stage["j"][boundary]]
    ok = np.isfinite(cells).all(axis=0)
    need = int(length.total_seconds() // 600) + 1
    run = 0
    for k, good in enumerate(ok):
        run = run + 1 if good else 0
        if run >= need:
            axis = stage["axis"] if stage["axis"].dtype.kind == "M" else stage["axis"].astype("datetime64[m]")
            start = datetime.fromisoformat(str(axis[k - need + 1])).replace(tzinfo=KST)
            return start, start + length
    raise ValueError("no stretch of the observed stage record covers a whole run")


def initial_levels(stage, grid, tref):
    """Water level at tref in every water cell of a gauged river (north-up, NaN elsewhere)."""
    axis = stage["axis"] if stage["axis"].dtype.kind == "M" else stage["axis"].astype("datetime64[m]")
    k = np.searchsorted(axis, np.datetime64(tref.replace(tzinfo=None), "m"))
    v = stage["values"][:, k]
    level = (1 - stage["w"]) * v[stage["i"]] + stage["w"] * v[stage["j"]]
    out = np.full(grid.ny * grid.nx, np.nan)
    out[stage["flat"]] = level
    return out.reshape(grid.ny, grid.nx)
