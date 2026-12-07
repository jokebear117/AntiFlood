"""Q5: Original Reference, Fair Reference and Optimized compute the same float64 state at every physical step.

Targeted counterexamples, a random fuzz, and a full Seoul run on real rainfall, all compared step by step.
Writes outputs/audit/independent/q5_equivalence.json."""

import sys
from datetime import datetime, timedelta

import numpy as np

from common import Grid, cfl_dt, write
from antiflood.data import KST, dataset_dir, iter_rain_intervals, load_gauges, load_grid
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid

MODES = ("reference", "fair", "optimized")


def lockstep(elev, depth0, steps, *, valid=None, ghost=None, drain=None, rain=None, rain_steps=None, block=16,
             threads=(4,), dt=None):
    """Run every mode (and Optimized at several thread counts) together; return mismatch counts and coverage."""
    runs = {m: Grid(elev, valid=valid, ghost=ghost, drain=drain, block=block) for m in MODES}
    for t in threads[1:]:
        runs[f"optimized@{t}"] = Grid(elev, valid=valid, ghost=ghost, drain=drain, block=block)
    states = {k: g.state() for k, g in runs.items()}
    for st in states.values():
        st["depth"][:] = np.ravel(depth0)
    n = runs["reference"].elevation.size
    rain = np.zeros(n) if rain is None else np.ravel(rain).astype(float)
    mismatches = {"depth": 0, "maximum": 0, "budget": 0}
    receiver_steps = active_ratio = 0.0
    deepest = float(np.max(depth0))
    for step in range(steps):
        r = rain if (rain_steps is None or step < rain_steps) else np.zeros(n)
        step_dt = dt or cfl_dt(deepest, float(r.max()), 600.0)
        budgets = {}
        for key, g in runs.items():
            mode = key.split("@")[0]
            thr = int(key.split("@")[1]) if "@" in key else threads[0]
            budgets[key] = g.step(mode, states[key], r, step_dt, thr)
        deepest = budgets["reference"][4]
        ref = states["reference"]
        for key in runs:
            if key == "reference":
                continue
            mismatches["depth"] += int(not np.array_equal(ref["depth"], states[key]["depth"]))
            mismatches["maximum"] += int(not np.array_equal(ref["maximum"], states[key]["maximum"]))
            # Rain and drain are reductions whose summation order depends on the loop; compare them to 1e-12.
            same = (np.allclose(budgets[key][:2], budgets["reference"][:2], rtol=1e-12, atol=1e-12)
                    and np.isclose(budgets[key][2], budgets["reference"][2], rtol=1e-12, atol=1e-12)
                    and budgets[key][4] == budgets["reference"][4])
            mismatches["budget"] += int(not same)
        b = budgets["optimized"]
        receiver_steps += b[6]
        active_ratio += b[5] / runs["optimized"].blocks.count
    return {"steps": steps, "mismatches": mismatches, "receiver_block_steps": int(receiver_steps),
            "mean_active_block_ratio": active_ratio / steps,
            "final_max_depth_m": float(states["reference"]["depth"].max()),
            "pass": not any(mismatches.values())}


def targeted():
    out = {}
    size = 48
    flat = np.zeros((size, size))
    slope_east = np.tile(-0.01 * np.arange(size), (size, 1))

    # Active block water flowing into a dry block across a block edge; the receiver activates later.
    d = np.zeros((size, size))
    d[20:28, 12:16] = 0.5
    out["active_into_inactive"] = lockstep(slope_east, d, 300)

    # Threshold cases in an otherwise dry block, on a block edge, with a lower neighbour across it.
    for name, h in (("just_below_1mm", np.nextafter(0.001, 0)), ("exactly_1mm", 0.001),
                    ("just_above_1mm", np.nextafter(0.001, 1))):
        d = np.zeros((size, size))
        d[20, 15] = h
        d[5, 31] = h
        d[40, 32] = h
        out[f"threshold_{name}"] = lockstep(slope_east, d, 50)

    # Stale outflow buffers: a block wets, then its high drainage dries it while its neighbours stay wet.
    drain = np.zeros((size, size))
    drain[16:32, 16:32] = 400 / 3_600_000
    d = np.full((size, size), 0.004)
    out["stale_outflow_buffer"] = lockstep(slope_east + 0.001 * np.random.default_rng(0).random((size, size)), d, 400,
                                           drain=drain)

    # NoData along and inside block boundaries, an irregular domain, and open edges.
    valid = np.ones((size, size), bool)
    valid[:, 16] = False
    valid[8:40, 32] = False
    valid[30:34, 5:9] = False
    valid[0:6, 40:48] = False
    valid[16, 20:24] = False
    rng = np.random.default_rng(1)
    terrain = np.cumsum(np.cumsum(rng.normal(size=(size, size)), 0), 1) * 0.02
    ghost = np.full((size + 2, size + 2), np.nan)
    ghost[1:-1, 0] = terrain[:, 0] - 0.2
    ghost[0, 1:-1] = terrain[0] - 0.2
    d = np.where(valid, 0.0, 0.0)
    d[10:14, 12:20] = 0.3
    d[35:38, 28:36] = 0.2
    out["nodata_on_block_edges_open"] = lockstep(np.where(valid, terrain, 0), d, 300, valid=valid, ghost=ghost)

    # Every block active.
    out["all_blocks_active"] = lockstep(terrain, np.full((size, size), 0.01), 150)

    # Rain on one corner for 40 steps, then residual water only.
    rain = np.zeros((size, size))
    rain[:12, :12] = 0.030 / 600
    out["rain_then_residual"] = lockstep(terrain, np.zeros((size, size)), 400, rain=rain, rain_steps=40)

    # Block sizes and thread counts on the edge-crossing case.
    for block in (8, 32):
        d = np.zeros((size, size))
        d[20:28, 4:8] = 0.5
        out[f"block_{block}"] = lockstep(slope_east, d, 200, block=block)
    d = np.zeros((size, size))
    d[20:28, 12:16] = 0.5
    out["threads_1_4_16"] = lockstep(slope_east, d, 200, threads=(4, 1, 16))
    return out


def fuzz(cases=150):
    rng = np.random.default_rng(2026)
    failures, receivers, worst = [], 0, None
    for case in range(cases):
        h, w = rng.integers(10, 70, 2)
        block = int(rng.choice((8, 16, 32)))
        terrain = np.cumsum(np.cumsum(rng.normal(size=(h, w)), 0), 1) * rng.uniform(0.005, 0.05)
        valid = rng.random((h, w)) > rng.uniform(0, 0.15)
        depth = np.where(rng.random((h, w)) < rng.uniform(0.01, 0.2),
                         rng.choice((rng.uniform(0, 0.002), 0.001, rng.uniform(0, 0.5))), 0.0)
        depth = np.where(valid, depth, 0.0)
        ghost = None
        if rng.random() < 0.5:
            ghost = np.full((h + 2, w + 2), np.nan)
            ghost[1:-1, -1] = terrain[:, -1] - rng.uniform(0, 1)
        drain = np.where(rng.random((h, w)) < 0.3, rng.uniform(0, 300) / 3_600_000, 0.0)
        rain = np.where(rng.random((h, w)) < 0.2, rng.uniform(0, 40) / 1000 / 600, 0.0)
        res = lockstep(np.where(valid, terrain, 0), depth, 60, valid=valid, ghost=ghost, drain=drain, rain=rain,
                       rain_steps=int(rng.integers(0, 60)), block=block)
        receivers += res["receiver_block_steps"]
        if not res["pass"]:
            failures.append({"case": case, **res})
    return {"cases": cases, "failures": failures, "receiver_block_steps": receivers, "pass": not failures}


def seoul_real(window_start, intervals, threads=8):
    dataset = dataset_dir()
    grid = load_grid(dataset)
    gauges, gauge_map = load_gauges(dataset, grid)
    tiles, engine = TileGrid(grid), NativeEngine()
    codes = tuple(g[0] for g in gauges)
    rain = list(iter_rain_intervals(dataset, codes, window_start, window_start + intervals * timedelta(minutes=10)))
    sessions = {m: SimulationSession(grid, tiles, engine, gauge_map, len(gauges), window_start, threads, m) for m in MODES}
    mismatches, steps, active, receivers = 0, 0, 0.0, 0
    max_dt_diff = 0.0
    for interval in rain:
        for s in sessions.values():
            s.set_rain(interval)
        done = False
        while not done:
            flags = [s.advance_step() for s in sessions.values()]
            done = flags[0]
            assert len(set(flags)) == 1
            ref = sessions["reference"]
            for m in ("fair", "optimized"):
                s = sessions[m]
                mismatches += int(not np.array_equal(ref.depth, s.depth) or not np.array_equal(ref.maximum_depth, s.maximum_depth))
                max_dt_diff = max(max_dt_diff, abs(ref.last_step_seconds - s.last_step_seconds))
            steps += 1
            active += sessions["optimized"].budget[5] / sessions["optimized"].blocks.count
            receivers += int(sessions["optimized"].budget[6])
    o = sessions["optimized"].metrics()
    return {"window_start": window_start.isoformat(), "intervals": len(rain), "steps": steps,
            "step_mismatches": mismatches, "max_dt_difference_s": max_dt_diff,
            "mean_active_block_ratio": active / steps, "receiver_block_steps": receivers,
            "max_depth_m": float(sessions["reference"].depth.max()),
            "skipped_outflow_share": o["skipped_outflow_calls"] / (o["step_count"] * o["valid_cell_count"]),
            "pass": mismatches == 0 and max_dt_diff == 0.0}


def main():
    results = {"targeted": targeted()}
    results["fuzz"] = fuzz()
    if "--no-seoul" not in sys.argv:
        results["seoul_localized"] = seoul_real(datetime(2022, 8, 17, 13, 10, tzinfo=KST), 18)
        results["seoul_extreme_peak"] = seoul_real(datetime(2022, 8, 8, 20, 0, tzinfo=KST), 6)
    results["all_pass"] = (all(v["pass"] for v in results["targeted"].values())
                           and all(v["pass"] for k, v in results.items() if k not in ("targeted", "all_pass")))
    write("q5_equivalence.json", results)
    for k, v in results["targeted"].items():
        print(k, v)
    for k, v in results.items():
        if k != "targeted":
            print(k, v if k != "fuzz" else {a: b for a, b in v.items() if a != "failures"} | {"failures": len(v["failures"])})


if __name__ == "__main__":
    main()
