"""Automatic regression checks for the SFINCS engine on small synthetic terrains.

Use the optional model-building environment in docs/RUNNING.md (hydromt_sfincs, xarray, rioxarray):
    python scripts/check-sfincs.py [check numbers...]

Each check builds its own model under $ANTIFLOOD_SFINCS_CHECKS (default ~/sfincs/checks), runs it through the XMI
worker, and prints the measured values next to the target. Targets are regression thresholds for this
implementation, not physical accuracy criteria.
"""

import json
import os
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from antiflood.sfincs_v2 import buildings as bld  # noqa: E402
from antiflood.sfincs_v2 import facilities as fac  # noqa: E402
from antiflood.sfincs_v2.config import SURFACE_ORDER, SUBGRID_PIXELS as S  # noqa: E402
from antiflood.sfincs_v2.engine import Interval, SfincsEvent, read_native_map  # noqa: E402
from antiflood.sfincs_v2.model import (MSK_ACTIVE, MSK_STAGE, GridSpec, ModelInputs,  # noqa: E402
                                       write_model)
from antiflood.sfincs_v2.rainfall import RainfallPartitioner, SurfaceTable  # noqa: E402

ROOT = Path(os.getenv("ANTIFLOOD_SFINCS_CHECKS", Path.home() / "sfincs/checks"))
T0 = datetime(2022, 8, 7, 0, 0)
DX = 30.0
PIX = DX / S
RESULTS = {}
HIS_DT = float(os.getenv("CHECK_HIS_DT", 10.0))
DRY_TOL_M3 = 1e-3  # native volumes are float32: a dry cell carries ~1e-6 m3 of representation error


def detail_array(values, grid):
    """North-up detail raster (ny*S, nx*S) → xarray in EPSG:5181."""
    import rioxarray  # noqa: F401  (registers .rio)
    import xarray as xr

    ny, nx = values.shape
    x = grid.x0 + (np.arange(nx) + 0.5) * PIX
    y = grid.y0 + grid.ny * DX - (np.arange(ny) + 0.5) * PIX
    da = xr.DataArray(values.astype(np.float32), coords={"y": y, "x": x}, dims=("y", "x"), name="elevtn")
    return da.rio.write_crs(5181).rio.write_nodata(-9999.0)


def build(name, detail_dem_north, mask_north, hours=2, **kwargs):
    grid = GridSpec(200000.0, 550000.0, mask_north.shape[1], mask_north.shape[0], DX)
    root = ROOT / name
    shutil.rmtree(root, ignore_errors=True)
    initial = kwargs.pop("initial_north", None)
    inputs = ModelInputs(
        grid=grid, elevation=detail_array(detail_dem_north, grid), mask=np.flipud(mask_north).copy(),
        tref=T0, tstart=T0, tstop=T0 + timedelta(hours=hours),
        initial_zs=None if initial is None else np.flipud(initial).copy(), **kwargs,
    )
    write_model(root, inputs)
    return root, grid, np.flipud(mask_north).copy()


def uniform_surfaces(n, surface="unknown"):
    return SurfaceTable.uniform(n, DX * DX, surface)


def one_gauge(n):
    return np.zeros((n, 1), dtype=np.int32), np.ones((n, 1))


def land_volume(native, mask_south, index=-1):
    v = native["subgrid_volume"][index]
    return float(np.nansum(v[mask_south == MSK_ACTIVE]))


def center(grid, row_north, col):
    return grid.x0 + (col + 0.5) * DX, grid.y0 + (grid.ny - row_north - 0.5) * DX


def region_volume(native, region_south, index=-1):
    return float(np.nansum(native["subgrid_volume"][index][region_south]))


def engine_select(event, region_south):
    return region_south[event.cells.rows, event.cells.cols]


def dry_run(event, count, start=0):
    for i in range(start, start + count):
        event.step(Interval(i * 600.0, (i + 1) * 600.0, None))


def report(number, title, measured, target, ok):
    RESULTS[number] = {"title": title, "measured": measured, "target": target, "pass": bool(ok)}
    print(f"[{'PASS' if ok else 'FAIL'}] {number}. {title}: {measured} (target {target})", flush=True)


def check_1():
    """Flat closed area: gross rain = Δ surface volume + infiltration + micro-storage."""
    n = 8
    dem = np.full((n * S, n * S), 10.0)
    mask = np.ones((n, n), dtype=np.uint8)
    root, grid, mask_s = build("c1_flat", dem, mask)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    count = len(event.cells.msk)
    area = np.zeros((count, len(SURFACE_ORDER)))
    half = event.cells.cols < n // 2
    area[half, SURFACE_ORDER.index("forest")] = DX * DX
    area[~half, SURFACE_ORDER.index("impervious")] = DX * DX
    event.partitioner = RainfallPartitioner(SurfaceTable(area, *(np.zeros(0, int),) * 2, np.zeros(0)), *one_gauge(count))
    totals = {"gross": 0.0, "loss": 0.0}
    for i, mm in enumerate([10, 10, 5, 0, 0, 0]):
        record = event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([mm])))
        totals["gross"] += record.budget["gross_land_m3"]
        totals["loss"] += record.budget["infiltration_m3"]
        if not np.all(np.isfinite(record.zs)) or np.any(record.zs < event.worker.info["zmin"] - 1e-9):
            report(1, "flat closed area", "NaN or negative depth", "none", False)
            event.close()
            return
    storage = float((event.partitioner.storage * area).sum())
    event.close()
    native = read_native_map(root)
    dv = land_volume(native, mask_s, -1) - land_volume(native, mask_s, 0)
    residual = totals["gross"] - dv - totals["loss"] - storage
    rel = abs(residual) / totals["gross"]
    report(1, "flat closed area mass balance", f"gross {totals['gross']:.3f} m3, dV {dv:.3f}, loss {totals['loss']:.3f}, "
           f"storage {storage:.3f}, residual {residual:.5f} m3 ({rel:.4%})", "<= 0.5%", rel <= 0.005)


def check_2():
    """One-way slope: weak rain moves before the 5 cm label, and keeps moving after rain stops."""
    ny, nx = 4, 12
    cols = np.arange(nx * S)
    dem = np.tile(10.0 - 0.005 * cols * PIX, (ny * S, 1))
    mask = np.ones((ny, nx), dtype=np.uint8)
    root, grid, mask_s = build("c2_slope", dem, mask, hours=2)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    count = len(event.cells.msk)
    event.partitioner = RainfallPartitioner(uniform_surfaces(count, "impervious"), *one_gauge(count))
    zs = []
    for i, mm in enumerate([2, 2, 0, 0, 0, 0]):
        zs.append(event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([mm]))).zs)
    zmin = event.worker.info["zmin"]
    east = event.cells.cols == nx - 1
    event.close()
    native = read_native_map(root)
    depth = np.array(zs) - zmin
    speed = np.hypot(native["u"], native["v"]) if "u" in native else None
    rows, cols = event.cells.rows, event.cells.cols
    shallow = depth[1] < 0.05  # engine depth at 20 min, the end of the rain
    shallow_speed = float(np.nanmax(speed[2][rows[shallow], cols[shallow]])) if speed is not None else 0.0
    moving_shallow = shallow_speed > 0
    max_depth_rain = float(depth[1][shallow].max())
    after = float(np.abs(zs[5][east] - zs[3][east]).max())
    report(2, "weak rain on a slope", f"{int(shallow.sum())} of {len(shallow)} cells below 5 cm at 20 min "
           f"(deepest {max_depth_rain:.4f} m) with peak speed {shallow_speed:.4f} m/s; east-edge level change after rain "
           f"{after:.5f} m", "speed > 0 where depth < 0.05 m, change after rain > 0", moving_shallow and after > 0)


def check_7():
    """Three 10-minute intervals: absolute updates, qext units, reset in a dry interval, index join."""
    n = 6
    dem = np.full((n * S, n * S), 5.0)
    dem[: 2 * S, : 2 * S] = 7.0  # north-west 2x2 cells higher, to test the coordinate join
    mask = np.ones((n, n), dtype=np.uint8)
    root, grid, mask_s = build("c7_stream", dem, mask, hours=1)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    count = len(event.cells.msk)
    event.partitioner = RainfallPartitioner(uniform_surfaces(count, "impervious"), *one_gauge(count))
    joined = event.worker.info["zmin"]
    north_west = (event.cells.rows >= n - 2) & (event.cells.cols < 2)
    join_ok = np.allclose(joined[north_west], 7.0, atol=1e-3) and np.allclose(joined[~north_west], 5.0, atol=1e-3)
    times, inputs = [], []
    for i, mm in enumerate([6, 0, 3]):
        record = event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([mm])))
        times.append(record.t)
        inputs.append(record.budget["qext_m3"])
    event.close()
    native = read_native_map(root)
    vol = [land_volume(native, mask_s, k) for k in range(len(native["time_s"]))]
    dv = np.diff(vol)
    expected = [count * DX * DX * (mm - 1 if i == 0 else mm) / 1000 for i, mm in enumerate([6, 0, 3])]
    # impervious: 1 mm micro-storage fills in the first interval
    # Native volumes are float32 per cell: allow 1e-6 of the stored volume as rounding.
    tolerance = 1e-6 * max(vol)
    ok = (times == [600.0, 1200.0, 1800.0] and list(native["time_s"]) == [0.0, 600.0, 1200.0, 1800.0]
          and join_ok and abs(dv[1]) <= tolerance and np.allclose(dv, expected, rtol=1e-5, atol=tolerance)
          and np.allclose(inputs, expected))
    report(7, "10-minute stream", f"engine times {times}, map times {list(native['time_s'])}, dV {np.round(dv, 4).tolist()} "
           f"vs input {np.round(expected, 4).tolist()} m3, coordinate join {'ok' if join_ok else 'wrong'}",
           "exact interval ends, dV = qext*600, 0 in the dry interval", ok)


def check_3():
    """Low area: inflow, storage and overflow; subgrid and uniform-z volume differ at the same level."""
    n = 7
    dem = np.full((n * S, n * S), 10.0)
    dem[2 * S:5 * S, 2 * S:5 * S] = 9.0  # 3x3 cell depression, 1 m deep
    trench = (3, 3)  # centre cell: west half at 8 m
    dem[trench[0] * S:(trench[0] + 1) * S, trench[1] * S:trench[1] * S + S // 2] = 8.0
    mask = np.ones((n, n), dtype=np.uint8)
    initial = np.full((n, n), np.nan)
    initial[trench] = 8.5
    root, grid, mask_s = build("c3_depression", dem, mask, hours=2, initial_north=initial)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    pit_south = np.zeros((n, n), dtype=bool)
    pit_south[2:5, 2:5] = True  # symmetric, same in both orientations
    pit_engine = engine_select(event, pit_south)
    source = np.zeros(len(event.cells.msk))
    source[pit_engine] = 9000.0 / 600 / pit_engine.sum()  # 9,000 m3 in 10 min > 8,550 m3 depression
    event.step(Interval(0.0, 600.0, None), extra_source=source)
    dry_run(event, 3, start=1)
    event.close()
    native = read_native_map(root)
    trench_south = (n - 1 - trench[0], trench[1])
    v_subgrid = float(native["subgrid_volume"][0][trench_south])
    mean_z = 0.5 * 8.0 + 0.5 * 9.0
    v_uniform = DX * DX * max(0.0, 8.5 - mean_z)
    outside = region_volume(native, ~pit_south)
    stored = region_volume(native, pit_south)
    total = outside + stored - v_subgrid
    ok = abs(v_subgrid - 225.0) < 0.5 and v_uniform == 0.0 and outside > 0 and abs(total - 9000.0) / 9000 < 0.005
    report(3, "depression storage and overflow", f"trench cell at H=8.5 m: subgrid {v_subgrid:.1f} m3 vs uniform-z "
           f"{v_uniform:.1f} m3; after 9,000 m3 inflow: {stored:.0f} m3 in the depression, {outside:.0f} m3 spilled; "
           f"added water {total:.1f} m3", "subgrid 225 vs uniform 0, spill > 0, volume conserved", ok)


def _wall_case(name, open_row):
    ny, nx = 6, 10
    dem = np.full((ny * S, nx * S), 10.0)
    building = np.zeros_like(dem, dtype=bool)
    rows = [r for r in range(ny) if r != open_row]
    for r in rows:  # 2+2 pixels astride the face between columns 4 and 5
        building[r * S:(r + 1) * S, 5 * S - 2:5 * S + 2] = True
    summary = bld.coarse_summary(building)
    mask = np.ones((ny, nx), dtype=np.uint8)
    grid = GridSpec(200000.0, 550000.0, nx, ny, DX)
    lines = bld.thin_dam_lines(summary["east_blocked"], summary["south_blocked"], grid.x0, grid.y0 + ny * DX, DX,
                               mask.astype(bool))
    root, grid, mask_s = build(name, bld.physics_elevation(dem, building), mask, hours=2, thin_dams=lines)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    west = np.zeros((ny, nx), dtype=bool)
    west[:, :2] = True
    source = np.zeros(len(event.cells.msk))
    source[engine_select(event, west)] = 2000.0 / 600 / west.sum()
    event.step(Interval(0.0, 600.0, None), extra_source=source)
    dry_run(event, 8, start=1)
    event.close()
    native = read_native_map(root)
    east = np.zeros((ny, nx), dtype=bool)
    east[:, 5:] = True
    return region_volume(native, east) - region_volume(native, east, 0), int(summary["east_blocked"].sum()), len(lines)


def check_4():
    """Buildings: no flow through blocked faces, detour along an open street, roof rain conserved."""
    blocked_east, blocked_faces, dams = _wall_case("c4_wall_closed", open_row=None)
    detour_east, _, _ = _wall_case("c4_wall_open", open_row=5)
    # Roof transfer and connectivity on a synthetic block.
    ny, nx = 4, 4
    building = np.zeros((ny * S, nx * S), dtype=bool)
    building[S:2 * S, S:3 * S] = True  # two full cells
    building[2 * S + 5:2 * S + 7, 3 * S:4 * S] = True  # strip splitting cell (2, 3) into north and south parts
    active = np.ones((ny, nx), dtype=bool)
    ground = ~building & np.kron(active, np.ones((S, S), dtype=bool))
    src, dst, area = bld.roof_transfers(building, ground, pixel_area=PIX * PIX)
    roof_area = building.sum() * PIX * PIX
    warning = bld.connectivity_warning(building)
    summary = bld.coarse_summary(building)
    targets_open = not summary["fully_covered"].ravel()[dst].any()
    ok = (abs(blocked_east) <= DRY_TOL_M3 and blocked_faces == 6 and dams == 6 and detour_east > 0
          and abs(area.sum() - roof_area) < 1e-9 and targets_open
          and warning[2, 3] and warning.sum() == 1)
    report(4, "building obstacles", f"wall closed: {blocked_faces} blocked faces, {dams} thin dams, east volume "
           f"change {blocked_east:.2e} m3; one street open: east volume {detour_east:.1f} m3; roof {area.sum():.2f} of "
           f"{roof_area:.2f} m2 routed to open cells; connectivity warning cells {np.argwhere(warning).tolist()}",
           "0 through the wall, > 0 by the detour, roof area conserved, warning only at (2, 3)", ok)


def _river_case(name, stage, rain_mm):
    ny, nx = 4, 10
    cols = np.arange(nx * S)
    dem = np.tile(np.where(cols < 7 * S, 12.0 - 3.0 * cols / (7 * S), 5.0), (ny * S, 1))
    mask = np.ones((ny, nx), dtype=np.uint8)
    mask[:, 8:] = MSK_STAGE
    initial = np.full((ny, nx), np.nan)
    initial[:, 7:] = stage
    grid = GridSpec(200000.0, 550000.0, nx, ny, DX)
    points = np.array([center(grid, r, c) for r in range(ny) for c in range(8, nx)])
    times = np.array([0.0, 7200.0])
    values = np.full((2, len(points)), stage)
    root, grid, mask_s = build(name, dem, mask, hours=2, initial_north=initial,
                               stage_points=points, stage_times=times, stage_values=values)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    count = len(event.cells.msk)
    event.partitioner = RainfallPartitioner(uniform_surfaces(count, "water"), *one_gauge(count))
    rain = 0.0
    for i in range(6):
        record = event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([rain_mm if i < 3 else 0.0])))
        rain += record.budget["qext_m3"]
    event.close()
    native = read_native_map(root)
    land = np.zeros((ny, nx), dtype=bool)
    land[:, :7] = True  # city control volume: land cells, not the river receiver column
    dv_land = region_volume(native, land, -1) - region_volume(native, land, 0)
    rain_land = rain * 7 / 8  # qext is uniform over the 8 active columns; 7 are land
    return rain_land - dv_land  # Q_river_exchange integral: positive = city → river


def _falling_stage_case(name):
    """Stage band forced from 9 m down to 6 m over the first hour: level of the band column next to land at 30 and 60 min."""
    ny, nx = 4, 10
    cols = np.arange(nx * S)
    dem = np.tile(np.where(cols < 7 * S, 12.0 - 3.0 * cols / (7 * S), 5.0), (ny * S, 1))
    mask = np.ones((ny, nx), dtype=np.uint8)
    mask[:, 8:] = MSK_STAGE
    initial = np.full((ny, nx), np.nan)
    initial[:, 7:] = 9.0
    grid = GridSpec(200000.0, 550000.0, nx, ny, DX)
    points = np.array([center(grid, r, c) for r in range(ny) for c in range(8, nx)])
    values = np.repeat(np.array([[9.0], [6.0], [6.0]]), len(points), axis=1)
    root, grid, mask_s = build(name, dem, mask, hours=2, initial_north=initial, stage_points=points,
                               stage_times=np.array([0.0, 3600.0, 7200.0]), stage_values=values)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    count = len(event.cells.msk)
    event.partitioner = RainfallPartitioner(uniform_surfaces(count, "water"), *one_gauge(count))
    for i in range(6):
        event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([0.0])))
    event.close()
    native = read_native_map(root)
    times = list(native["time_s"])
    half = float(np.nanmean(native["zs"][times.index(1800.0)][:, 8]))
    hour = float(np.nanmean(native["zs"][times.index(3600.0)][:, 8]))
    native.close()
    return half, hour


def check_5():
    """Stage boundary: follows a time-varying stage; outflow at a low stage, reverse exchange at a high stage."""
    half, hour = _falling_stage_case("c5_falling_stage")
    low = _river_case("c5_low_stage", stage=6.0, rain_mm=20.0)
    high = _river_case("c5_high_stage", stage=11.0, rain_mm=0.0)
    follows = abs(half - 7.5) < 0.05 and abs(hour - 6.0) < 0.05
    report(5, "river stage boundary exchange", f"stage 9 to 6 m over 1 h: band {half:.3f} m at 30 min, {hour:.3f} m at "
           f"60 min; low stage 6 m with rain: net city→river {low:.1f} m3; high stage 11 m without rain: net "
           f"city→river {high:.1f} m3", "band 7.5 and 6.0 m (within 5 cm), low > 0, high < 0",
           follows and low > 0 and high < 0)


def _ring_case(name, stage, rain_mm):
    """River case with a cross-section ring around the stage band: (volume-based, his-based) exchange in m3."""
    import netCDF4

    from antiflood.sfincs_v2.integrated import ring_lines

    ny, nx = 4, 10
    cols = np.arange(nx * S)
    dem = np.tile(np.where(cols < 7 * S, 12.0 - 3.0 * cols / (7 * S), 5.0), (ny * S, 1))
    mask = np.ones((ny, nx), dtype=np.uint8)
    mask[:, 8:] = MSK_STAGE
    initial = np.full((ny, nx), np.nan)
    initial[:, 7:] = stage
    grid = GridSpec(200000.0, 550000.0, nx, ny, DX)
    points = np.array([center(grid, r, c) for r in range(ny) for c in range(8, nx)])
    rings = [(f"river_{n}", line) for n, line in ring_lines(mask == MSK_STAGE, grid, "ring")]
    root, grid, mask_s = build(name, dem, mask, hours=2, initial_north=initial, stage_points=points,
                               stage_times=np.array([0.0, 7200.0]), stage_values=np.full((2, len(points)), stage),
                               cross_sections=rings, extra_config={"dthisout": HIS_DT})
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    count = len(event.cells.msk)
    event.partitioner = RainfallPartitioner(uniform_surfaces(count, "water"), *one_gauge(count))
    rain = 0.0
    for i in range(6):
        rain += event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([rain_mm if i < 3 else 0.0]))).budget["qext_m3"]
    event.close()
    native = read_native_map(root)
    active = np.zeros((ny, nx), dtype=bool)
    active[:, :8] = True
    by_volume = rain - (region_volume(native, active, -1) - region_volume(native, active, 0))
    with netCDF4.Dataset(root / "sfincs_his.nc") as nc:
        t = np.asarray(nc["time"][:], dtype=float)
        q = np.asarray(nc["crosssection_discharge"][:], dtype=float)
    q = (q if q.shape[0] == len(t) else q.T).sum(axis=1)
    return by_volume, float(np.trapezoid(q, t))


def check_9():
    """Cross-section rings around the stage band report the river exchange, city→river positive."""
    low = _ring_case("c9_low_stage", 6.0, 20.0)
    high = _ring_case("c9_high_stage", 11.0, 0.0)
    close = all(abs(v - c) <= 0.15 * max(abs(v), 1.0) for v, c in (low, high))  # sampled, not cumulative
    report(9, "cross-section river exchange", f"low stage with rain: volume {low[0]:.1f} m3, ring {low[1]:.1f} m3; high "
           f"stage: volume {high[0]:.1f} m3, ring {high[1]:.1f} m3", "same sign, within 15 % (instantaneous discharge sampled every 10 s)",
           close and low[1] > 0 and high[1] < 0)


def _drainage_case(name, pump_q, zone_rate, inject, check_valve=False, intake_initial=None):
    ny, nx = 4, 10
    dem = np.full((ny * S, nx * S), 10.0)
    dem[:, 5 * S:6 * S] = 20.0  # ridge between the west and east basins
    intake = (1, 4)  # outside the zone polygon (columns 0-2): no self-transfer
    dem[:, 3 * S:5 * S] = 20.0  # high cells isolate the intake from the zone at the surface
    dem[intake[0] * S:(intake[0] + 1) * S, intake[1] * S:(intake[1] + 1) * S] = 10.0
    mask = np.ones((ny, nx), dtype=np.uint8)
    grid = GridSpec(200000.0, 550000.0, nx, ny, DX)
    ix, iy = center(grid, *intake)
    receiver = center(grid, 2, 8)
    west = [(grid.x0, grid.y0), (grid.x0 + 3 * DX, grid.y0), (grid.x0 + 3 * DX, grid.y0 + ny * DX),
            (grid.x0, grid.y0 + ny * DX), (grid.x0, grid.y0)]
    zones = [{"name": "zone_001", "polygon": west, "outfall": (ix, iy), "max_outfall_rate": zone_rate,
              "h_threshold": 0.01, "dh_design_min": 0.1}]
    pumps = [{"name": "pump_001", "type": "pump", "src_1": [ix, iy], "src_2": list(receiver), "q": pump_q}] if pump_q else []
    initial = None
    if intake_initial is not None:
        initial = np.full((ny, nx), np.nan)
        initial[intake] = intake_initial
    root, grid, mask_s = build(name, dem, mask, hours=2, zones=zones, pumps=pumps, initial_north=initial)
    if check_valve:
        text = (root / "sfincs.urb").read_text().replace("check_valve = false", "check_valve = true")
        (root / "sfincs.urb").write_text(text)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    zone_cells = np.zeros((ny, nx), dtype=bool)
    zone_cells[:, :3] = True
    zone_engine = engine_select(event, zone_cells)
    dry_run(event, 1)
    source = np.zeros(len(event.cells.msk))
    if inject:
        source[zone_engine] = inject / 600 / zone_engine.sum()
    event.step(Interval(600.0, 1200.0, None), extra_source=source if inject else None)
    dry_run(event, 6, start=2)
    event.close()
    native = read_native_map(root)
    east = np.zeros((ny, nx), dtype=bool)
    east[:, 6:] = True
    intake_south = np.zeros((ny, nx), dtype=bool)
    intake_south[ny - 1 - intake[0], intake[1]] = True
    series = {key: [region_volume(native, region, k) for k in range(len(native["time_s"]))]
              for key, region in (("zone", zone_cells), ("intake", intake_south), ("east", east))}
    return series, native["time_s"]


def check_6():
    """Drainage zone, intake and pump: transfers bounded by capacity, nothing removed when dry, directions."""
    q_pump, q_zone = 0.5, 0.3
    s, t = _drainage_case("c6_zone_pump", q_pump, q_zone, inject=3000.0)
    dry_moved = (s["east"][1] - s["east"][0]) + (s["intake"][1] - s["intake"][0])  # before any water arrives
    pumped = s["east"][-1] - s["east"][0]
    pump_limit = q_pump * (t[-1] - t[1])
    zone_limit = q_zone * (t[-1] - t[1])
    moved_from_zone = 3000.0 - s["zone"][-1]
    total = s["zone"][-1] + s["intake"][-1] + s["east"][-1]
    monotone = bool(np.all(np.diff(s["east"]) >= -1e-6))
    r, _ = _drainage_case("c6_reverse_open", 0.0, q_zone, inject=0.0, intake_initial=10.8)
    c, _ = _drainage_case("c6_reverse_valve", 0.0, q_zone, inject=0.0, intake_initial=10.8, check_valve=True)
    ok = (abs(dry_moved) <= DRY_TOL_M3 and 0 < pumped <= pump_limit + 1e-6 and moved_from_zone <= zone_limit + 1e-6
          and abs(total - 3000.0) / 3000 < 0.005 and monotone and r["zone"][-1] - r["zone"][0] > 1.0 and abs(c["zone"][-1] - c["zone"][0]) <= DRY_TOL_M3)
    report(6, "drainage zone and pump", f"dry start moved {dry_moved:.2e} m3; zone→intake {moved_from_zone:.1f} m3 "
           f"(limit {zone_limit:.0f}); pumped {pumped:.1f} m3 (limit {pump_limit:.0f}); total {total:.1f} of 3000 m3; "
           f"pump one-way {monotone}; reverse into zone from a high intake: {r['zone'][-1]:.2f} m3 without check valve, "
           f"{c['zone'][-1]:.2f} m3 with check valve",
           "0 when dry, within capacities, conserved, reverse only without check valve", ok)


def _sump_case(name, sump):
    """Zone at 10 m, intake on a 12 m embankment; a pond beside the intake. With sump: intake is a virtual sump."""
    ny, nx = 4, 10
    dem = np.full((ny * S, nx * S), 10.0)
    dem[:, 3 * S:6 * S] = 20.0  # embankment block between the zone (columns 0-2) and the river side
    intake, pond = (1, 4), (2, 4)
    grid = GridSpec(200000.0, 550000.0, nx, ny, DX)
    ix, iy = center(grid, *intake)
    zone_low = 10.0
    bed = fac.sump_bed(zone_low, 12.0) if sump else 12.0
    dem[intake[0] * S:(intake[0] + 1) * S, intake[1] * S:(intake[1] + 1) * S] = bed
    dem[pond[0] * S:(pond[0] + 1) * S, pond[1] * S:(pond[1] + 1) * S] = 10.0
    west = [(grid.x0, grid.y0), (grid.x0 + 3 * DX, grid.y0), (grid.x0 + 3 * DX, grid.y0 + ny * DX),
            (grid.x0, grid.y0 + ny * DX), (grid.x0, grid.y0)]
    zones = [{"name": "zone_001", "polygon": west, "outfall": (ix, iy), "max_outfall_rate": 0.3,
              "h_threshold": 0.01, "dh_design_min": 0.1}]
    pumps = [{"name": "pump_001", "type": "pump", "src_1": [ix, iy], "src_2": list(center(grid, 2, 8)), "q": 0.5}]
    initial = np.full((ny, nx), np.nan)
    initial[pond] = 10.8
    dams = [fac.sump_ring(ix, iy, DX)] if sump else []
    root, grid, mask_s = build(name, dem, np.ones((ny, nx), dtype=np.uint8), hours=2, zones=zones, pumps=pumps,
                               initial_north=initial, thin_dams=dams)
    event = SfincsEvent(root, grid, mask_s, None, threads=2)
    zone_cells = np.zeros((ny, nx), dtype=bool)
    zone_cells[:, :3] = True
    zone_engine = engine_select(event, zone_cells)
    dry_run(event, 1)
    source = np.zeros(len(event.cells.msk))
    source[zone_engine] = 3000.0 / 600 / zone_engine.sum()
    event.step(Interval(600.0, 1200.0, None), extra_source=source)
    dry_run(event, 6, start=2)
    event.close()
    native = read_native_map(root)
    regions = {"zone": zone_cells, "east": np.zeros((ny, nx), dtype=bool), "intake": np.zeros((ny, nx), dtype=bool),
               "pond": np.zeros((ny, nx), dtype=bool)}
    regions["east"][:, 6:] = True
    regions["intake"][ny - 1 - intake[0], intake[1]] = True
    regions["pond"][ny - 1 - pond[0], pond[1]] = True
    return {k: [region_volume(native, r, i) for i in range(len(native["time_s"]))] for k, r in regions.items()}


def check_10():
    """Virtual sump: a zone below its intake drains only through the sump, which has no surface link."""
    blocked = _sump_case("c10_no_sump", sump=False)
    s = _sump_case("c10_sump", sump=True)
    moved_blocked = 3000.0 - blocked["zone"][-1]
    moved = 3000.0 - s["zone"][-1]
    pumped = s["east"][-1] - s["east"][0]
    pond0 = s["pond"][0]
    total = s["zone"][-1] + s["intake"][-1] + s["east"][-1] + s["pond"][-1]
    sump_low = min(s["intake"])
    ok = (moved_blocked < 1.0 and moved > 1000.0 and pumped > 0 and abs(s["pond"][-1] - pond0) <= 0.01 * pond0
          and abs(total - 3000.0 - pond0) / 3000 < 0.005 and sump_low >= -DRY_TOL_M3)
    report(10, "virtual sump", f"zone→intake {moved_blocked:.1f} m3 with the intake on the embankment (the dry intake "
           f"backflows into the zone and its storage ends at {blocked['intake'][-1]:.1f} m3), {moved:.1f} m3 with the "
           f"sump, lowest sump storage {sump_low:.2f} m3; pumped {pumped:.1f} m3; pond beside the sump {pond0:.1f} → "
           f"{s['pond'][-1]:.1f} m3; total {total:.1f} of {3000.0 + pond0:.1f} m3",
           "no drainage without sump, drains with it, sump storage never negative, no surface exchange with the "
           "sump, conserved", ok)


def check_8():
    """Replay branch vs continuous run: maximum water-level difference at the same time and cell."""
    ny, nx = 5, 8
    cols = np.arange(nx * S)
    dem = np.tile(10.0 - 0.004 * cols * PIX, (ny * S, 1))
    dem[2 * S:3 * S, 3 * S:5 * S] -= 0.6
    mask = np.ones((ny, nx), dtype=np.uint8)
    rain = [4, 12, 7, 0, 3, 0]
    root, grid, mask_s = build("c8_replay", dem, mask, hours=1)
    results = []
    for branch in ("continuous", "replay"):
        event = SfincsEvent(root, grid, mask_s, None, threads=2, log_path=root / f"forcing_{branch}.ndjson")
        count = len(event.cells.msk)
        area = np.zeros((count, len(SURFACE_ORDER)))
        area[:, SURFACE_ORDER.index("grassland")] = DX * DX
        event.partitioner = RainfallPartitioner(SurfaceTable(area, *(np.zeros(0, int),) * 2, np.zeros(0)), *one_gauge(count))
        if branch == "replay":
            logged = [json.loads(line) for line in (root / "forcing_continuous.ndjson").read_text().splitlines()][:3]
            for item in logged:
                event.step(Interval(item["start_s"], item["end_s"], np.array(item["gauge_mm"])))
            start = 3
        else:
            start = 0
        for i in range(start, len(rain)):
            last = event.step(Interval(i * 600.0, (i + 1) * 600.0, np.array([rain[i]])))
        results.append(last.zs)
        event.close()
    diff = float(np.max(np.abs(results[0] - results[1])))
    report(8, "replay branch vs continuous", f"max |zs difference| {diff:.3e} m" + (" (bit-identical)" if diff == 0 else ""),
           "<= 1e-5 m", diff <= 1e-5)


def check_11():
    """Native static 30/60 m quadtree: both levels receive conservative XMI forcing."""
    import geopandas as gpd
    import netCDF4
    from hydromt_sfincs import SfincsModel
    from shapely.geometry import box

    from antiflood.sfincs_v2.coarsened_model import CommonGridMap, face_lookup
    from antiflood.sfincs_v2.worker import SfincsWorker

    grid = GridSpec(200000.0, 550000.0, 8, 8, DX)
    extent = grid.nx * DX
    root = ROOT / "c11_mixed"
    model_dir = root / "model"
    model_dir.mkdir(parents=True, exist_ok=True)
    model = SfincsModel(root=str(model_dir), mode="w+", write_gis=False)
    refined = gpd.GeoDataFrame(
        {"refinement_level": [1]},
        geometry=[box(grid.x0 + 1, grid.y0 + 1, grid.x0 + 119, grid.y0 + 119)],
        crs=5181,
    )
    model.quadtree_grid.create(
        x0=grid.x0, y0=grid.y0, nmax=4, mmax=4, dx=60, dy=60, rotation=0, epsg=5181,
        refinement_polygons=refined,
    )
    dem = detail_array(np.full((grid.ny * S, grid.nx * S), 10.0), grid)
    elevation = [{"elevation": dem}]
    model.quadtree_elevation.create(elevation_list=elevation)
    model.quadtree_mask.create_active(zmin=-1e6)
    model.quadtree_subgrid.create(
        elevation_list=elevation, nr_subgrid_pixels=S, write_dep_tif=False, quiet=True,
    )
    model.config.set("tref", T0.strftime("%Y%m%d %H%M%S"))
    model.config.set("tstart", T0.strftime("%Y%m%d %H%M%S"))
    model.config.set("tstop", (T0 + timedelta(seconds=600)).strftime("%Y%m%d %H%M%S"))
    model.config.set("dtmapout", 600)
    model.config.set("storezvolume", 1)
    model.write()

    parents = np.ones((4, 4), dtype=bool)
    parents[:2, :2] = False
    mask = np.ones((grid.ny, grid.nx), dtype=np.uint8)
    with netCDF4.Dataset(model_dir / "sfincs.nc") as written:
        lookup = face_lookup({k: written[k][:] for k in ("mask", "level", "n", "m")}, grid, mask, parents)
    np.savez_compressed(root / "face_mapping.npz", basis_face=lookup, basis_zmin=np.full(mask.shape, 10.0))
    mapping = CommonGridMap(root, grid)
    with SfincsWorker(model_dir, threads=2) as worker:
        x, y = worker.info["x"], worker.info["y"]
        fine = (x < grid.x0 + 120) & (y < grid.y0 + 120)
        mapping.bind(worker.info, mask)
        initial = mapping.expand(worker.info["zs"])
        source = mapping.aggregate(np.full(mask.size, DX**2 * 0.01 / 600))
        final = mapping.expand(worker.step(600, source))

    native_mask, _ = mapping.native_volume_masks(model_dir / "sfincs_map.nc", np.zeros(mask.shape, dtype=bool))
    native = read_native_map(model_dir)
    volume = float(np.nansum(native["subgrid_volume"][-1][native_mask == MSK_ACTIVE]))
    native.close()
    expected = extent**2 * 0.01
    ok = (
        int(fine.sum()) == 16 and int((~fine).sum()) == 12
        and np.allclose(final - initial, 0.01, rtol=0, atol=1e-5)
        and abs(source.sum() * 600 - expected) < 1e-9
        and abs(volume - expected) < 0.005 * expected
    )
    report(11, "native mixed 30/60 m quadtree", {
        "30m_cells": int(fine.sum()), "60m_cells": int((~fine).sum()),
        "t_s": worker.t, "stored_m3": volume, "expected_m3": expected,
    }, "16 fine, 12 coarse, 600 s, 10 mm per cell and volume within 0.5%", ok)


def check_12():
    """BFR moments match direct SSE; protection and parent alignment are deterministic."""
    from antiflood.sfincs_v2.coarsening import MERGE_THRESHOLD, merge_cost, select_merges, siblings

    rng = np.random.default_rng(71)
    noisy = 1e8 + rng.normal(size=(5, 7, 5))
    children = siblings(noisy)
    centered = children - children[:, :, :1]
    deviations = centered - centered.mean(axis=2, keepdims=True)
    direct_sse = np.square(deviations).sum(axis=(2, 3))
    difference = float(np.max(np.abs(merge_cost(noisy) - direct_sse)))

    mask = np.full((5, 7), MSK_ACTIVE, dtype=np.uint8)
    features = np.zeros((5, 7, 5))
    sump = np.zeros(mask.shape, dtype=bool)
    sump[2, 2] = True
    mask[0, 2] = 0
    mask[0, 4] = MSK_STAGE
    features[2, 0, 0] = np.nan
    features[2, 4, 0] = 2.0
    mixed, simple, cost, reasons = select_merges(mask, features, {"sump": sump})
    repeat = select_merges(mask, features, {"sump": sump})[0]
    ok = (
        difference < 1e-12 and cost[1, 2] > MERGE_THRESHOLD and np.array_equal(mixed, repeat)
        and np.array_equal(mixed, [[True, False, False], [False, False, False]])
        and np.array_equal(simple, [[True, False, False], [False, False, True]])
        and reasons == {"missing_feature": 1, "sump": 1}
    )
    report(12, "static coarsening candidates", {"sse_max_difference": difference, "mixed": mixed.tolist()},
           "direct SSE < 1e-12 difference; odd margins, masks, threshold and protected cells respected", ok)


CHECKS = {1: check_1, 2: check_2, 3: check_3, 4: check_4, 5: check_5, 6: check_6, 7: check_7, 8: check_8, 9: check_9,
          10: check_10, 11: check_11, 12: check_12}

if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    selected = [int(a) for a in sys.argv[1:]] or sorted(CHECKS)
    for number in selected:
        try:
            CHECKS[number]()
        except Exception as error:  # report and continue with the other checks
            import traceback

            traceback.print_exc()
            report(number, CHECKS[number].__doc__.splitlines()[0], f"error: {error}", "runs", False)
    (ROOT / "results.json").write_text(json.dumps(RESULTS, indent=2))
    sys.exit(0 if all(r["pass"] for r in RESULTS.values()) else 1)
