"""Q3 water balance and Q4 state continuity, checked from depth arrays and independently computed fluxes.
Writes outputs/audit/independent/q3_q4_balance_state.json."""

import io
from datetime import datetime, timedelta

import numpy as np
from rasterio.transform import from_origin

from common import AREA, Grid, cfl_dt, write
from antiflood.data import KST, GridData, RainInterval, dataset_dir, iter_rain_intervals, load_gauges, load_grid
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid

PATCH = (127.015, 37.485, 127.045, 37.505)


def patch_grid(drain_mm_h=5.0):
    return load_grid(dataset_dir(), bounds=PATCH, boundary="open", drainage="uniform", use_drain_raster=False,
                     drain_mm_h=drain_mm_h)


def q3_dry_stays_dry(grid):
    g = Grid(np.where(grid.valid, grid.elevation, 0), valid=grid.valid, ext=grid.boundary_elevation, drain=grid.drain)
    st = g.state()
    for _ in range(100):
        g.step("reference", st, np.zeros(g.elevation.size), 15.0)
    return {"steps": 100, "max_depth_m": float(st["depth"].max()), "pass": bool(st["depth"].max() == 0.0)}


def q3_drain_cap():
    g = Grid(np.zeros((1, 1)), drain=np.full((1, 1), 100 / 3_600_000))
    st = g.state()
    st["depth"][0] = 0.0004
    b = g.step("reference", st, np.zeros(1), 15.0)
    return {"depth_before_m": 0.0004, "drain_capacity_m": 100 / 3_600_000 * 15, "depth_after_m": float(st["depth"][0]),
            "drained_m3": float(b[1]), "pass": bool(st["depth"][0] == 0.0 and abs(b[1] - 0.0004 * AREA) < 1e-15)}


def q3_open_balance(grid):
    """Each step: change in stored volume equals independent rain - drain - boundary outflow."""
    g = Grid(np.where(grid.valid, grid.elevation, 0), valid=grid.valid, ext=grid.boundary_elevation, drain=grid.drain)
    st = g.state()
    cells = g.cells
    boundary_slots = g.nb[cells] < 0
    rng = np.random.default_rng(5)
    rain = np.zeros(g.elevation.size)
    rain[cells] = rng.uniform(0, 30, cells.size) / 1000 / 600
    worst, total_rain, total_drain, total_out, deepest = 0.0, 0.0, 0.0, 0.0, 0.0
    bad = 0
    for step in range(400):
        r = rain if step < 200 else 0 * rain
        dt = cfl_dt(deepest, float(r.max()), 600.0)
        before = st["depth"].copy()
        available = before[cells] + np.where((r[cells] == 0) & (before[cells] == 0), 0, r[cells] * dt)
        drained = np.minimum(available, g.drain[cells] * dt)
        deepest = g.step("reference", st, r, dt)[4]
        out = float((st["outflow"][cells] * boundary_slots).sum())
        rain_m3 = float((r[cells] * dt).sum() * AREA)
        change = float((st["depth"][cells] - before[cells]).sum() * AREA)
        residual = change - (rain_m3 - float(drained.sum() * AREA) - out)
        worst = max(worst, abs(residual) / max(1.0, rain_m3 + float(before.sum() * AREA)))
        total_rain += rain_m3
        total_drain += float(drained.sum() * AREA)
        total_out += out
        d = st["depth"]
        bad += int((~np.isfinite(d)).sum() + (d < 0).sum())
    final = float(st["depth"].sum() * AREA)
    return {"steps": 400, "rain_m3": total_rain, "drain_m3": total_drain, "boundary_outflow_m3": total_out,
            "final_volume_m3": final, "closing_error_m3": final - (total_rain - total_drain - total_out),
            "worst_step_relative_residual": worst, "negative_or_nonfinite_cells": bad,
            "pass": bool(worst < 1e-12 and bad == 0 and total_out > 0)}


def q3_time_step_refinement(grid):
    """Same 30 minutes of rain and 30 dry minutes with the production step, half and quarter of it."""
    valid = grid.valid
    finals = {}
    for scale in (1.0, 0.5, 0.25):
        g = Grid(np.where(valid, grid.elevation, 0), valid=valid, ext=grid.boundary_elevation, drain=grid.drain)
        st, deepest, steps = g.state(), 0.0, 0
        rain = np.where(valid.ravel(), 0.020 / 600, 0.0)
        for interval in range(6):
            r = rain if interval < 3 else 0 * rain
            remaining = 600.0
            while remaining > 0:
                dt = min(remaining, cfl_dt(deepest, float(r.max()), 600.0) * scale)
                deepest = g.step("reference", st, r, dt)[4]
                remaining = max(0.0, remaining - dt)
                steps += 1
        finals[scale] = (st["depth"].reshape(valid.shape)[valid].copy(), steps)
    ref = finals[0.25][0]
    out = {}
    for scale in (1.0, 0.5):
        d = finals[scale][0]
        out[f"scale_{scale}"] = {"steps": finals[scale][1], "mean_abs_diff_to_quarter_m": float(np.abs(d - ref).mean()),
                                 "max_abs_diff_to_quarter_m": float(np.abs(d - ref).max()),
                                 "flooded_5cm_cells": int((d >= 0.05).sum())}
    out["scale_0.25"] = {"steps": finals[0.25][1], "flooded_5cm_cells": int((ref >= 0.05).sum())}
    out["pass"] = bool(out["scale_0.5"]["mean_abs_diff_to_quarter_m"] < out["scale_1.0"]["mean_abs_diff_to_quarter_m"])
    return out


def single_cell_session():
    affine = from_origin(200000.0, 550000.0, 30.0, 30.0)
    grid = GridData(np.zeros((1, 1)), np.ones((1, 1), bool), affine, np.full((1, 1, 4), np.nan), "closed",
                    np.zeros((1, 1)), "assumed", 0.0, None, 0, (0, 0, 0, 0))
    start = datetime(2022, 8, 8, 20, tzinfo=KST)
    return SimulationSession(grid, TileGrid(grid), NativeEngine(), np.zeros((1, 1), np.int32), 1, start, 1), start


def q4_single_cell():
    session, start = single_cell_session()
    depths, volumes, steps = [], [], []
    for k, mm in enumerate((30.0, 20.0, 0.0)):
        t = start + k * timedelta(minutes=10)
        before = session.rain_m3
        session.set_rain(RainInterval(t, t + timedelta(minutes=10), t + timedelta(minutes=9), np.array([mm])))
        while not session.advance_step():
            pass
        depths.append(float(session.depth[0]))
        volumes.append(session.rain_m3 - before)
        steps.append(session.interval_steps)
    rejected = {}
    try:
        t = start + timedelta(minutes=50)
        session.set_rain(RainInterval(t, t + timedelta(minutes=10), t, np.array([1.0])))
        rejected["out_of_order"] = False
    except ValueError:
        rejected["out_of_order"] = True
    t = session.time
    session.set_rain(RainInterval(t, t + timedelta(minutes=10), t, np.array([5.0])))
    session.advance_step()
    try:
        session.set_rain(RainInterval(t, t + timedelta(minutes=10), t, np.array([5.0])))
        rejected["mid_interval"] = False
    except ValueError:
        rejected["mid_interval"] = True
    # Variable step: 4 m of standing water makes dt about 2.39 s, which does not divide 600 s.
    deep, start2 = single_cell_session()
    deep.depth[0] = 4.0
    deep.budget[4] = 4.0
    deep.set_rain(RainInterval(start2, start2 + timedelta(minutes=10), start2, np.array([20.0])))
    dts = []
    while True:
        done = deep.advance_step()
        dts.append(deep.last_step_seconds)
        if done:
            break
    variable = {"steps": len(dts), "first_dt_s": dts[0], "last_dt_s": dts[-1], "sum_dt_s": float(np.sum(dts)),
                "rain_m3": deep.rain_m3, "depth_increase_m": float(deep.depth[0] - 4.0)}
    return {"interval_end_depth_m": depths, "interval_rain_m3": volumes, "steps_per_interval": steps,
            "rejections": rejected, "variable_step_20mm": variable,
            "pass": bool(np.allclose(depths, [0.03, 0.05, 0.05], rtol=0, atol=1e-15)
                         and abs(volumes[1] - 18.0) < 1e-12 and all(rejected.values())
                         and abs(variable["rain_m3"] - 18.0) < 1e-9 and abs(variable["depth_increase_m"] - 0.02) < 1e-12
                         and variable["first_dt_s"] != variable["last_dt_s"])}


def real_intervals(grid, start, count):
    gauges, gauge_map = load_gauges(dataset_dir(), grid)
    codes = tuple(g[0] for g in gauges)
    end = start + count * timedelta(minutes=10)
    return gauges, gauge_map, list(iter_rain_intervals(dataset_dir(), codes, start, end))


def q4_checkpoint_and_recession(grid):
    start = datetime(2022, 8, 8, 20, 0, tzinfo=KST)
    gauges, gauge_map, intervals = real_intervals(grid, start, 10)
    dry = [RainInterval(i.start + timedelta(minutes=100), i.end + timedelta(minutes=100), i.observed_at,
                        np.zeros_like(i.gauge_mm)) for i in intervals[:4]]
    tiles, engine = TileGrid(grid), NativeEngine()

    def session():
        return SimulationSession(grid, tiles, engine, gauge_map, len(gauges), start, 4)

    def advance(s, interval):
        s.set_rain(interval)
        while not s.advance_step():
            pass
        s.interval = None

    continuous = session()
    for interval in intervals + dry:
        advance(continuous, interval)

    first = session()
    for interval in intervals[:5]:
        advance(first, interval)
    buffer = io.BytesIO()
    np.savez(buffer, **first.checkpoint())
    buffer.seek(0)
    resumed = session()
    with np.load(buffer) as arrays:
        resumed.restore(arrays)
    for interval in intervals[5:] + dry:
        advance(resumed, interval)

    # Recession: after rain stops, water keeps moving and draining.
    after_rain = session()
    for interval in intervals:
        advance(after_rain, interval)
    wet_end = after_rain.depth.copy()
    volumes = []
    for interval in dry:
        advance(after_rain, interval)
        volumes.append(float(after_rain.depth.sum() * AREA))
    moved = float(np.abs(after_rain.depth - wet_end).max())
    return {
        "checkpoint": {"depth_identical": bool(np.array_equal(continuous.depth, resumed.depth)),
                       "maximum_identical": bool(np.array_equal(continuous.maximum_depth, resumed.maximum_depth)),
                       "steps": [continuous.steps, resumed.steps],
                       "rain_m3": [continuous.rain_m3, resumed.rain_m3],
                       "time": [continuous.time.isoformat(), resumed.time.isoformat()]},
        "recession": {"rain_mm_max_last_wet_interval": float(intervals[-1].gauge_mm.max()),
                      "volume_after_each_dry_interval_m3": volumes,
                      "max_cell_change_after_rain_m": moved},
        "pass": bool(np.array_equal(continuous.depth, resumed.depth)
                     and np.array_equal(continuous.maximum_depth, resumed.maximum_depth)
                     and continuous.steps == resumed.steps and moved > 0 and volumes[-1] < volumes[0]),
    }


def main():
    grid = patch_grid()
    results = {"q3_dry_stays_dry": q3_dry_stays_dry(grid), "q3_drain_cap": q3_drain_cap(),
               "q3_open_balance": q3_open_balance(grid), "q3_time_step_refinement": q3_time_step_refinement(grid),
               "q4_single_cell": q4_single_cell(), "q4_checkpoint_and_recession": q4_checkpoint_and_recession(grid)}
    results["all_pass"] = all(v["pass"] for v in results.values() if isinstance(v, dict))
    write("q3_q4_balance_state.json", results)
    for k, v in results.items():
        print(k, v)


if __name__ == "__main__":
    main()
