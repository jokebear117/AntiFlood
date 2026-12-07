"""Q1: synthetic terrain through the production engine, checked against physical expectations and a
Python restatement of WCA2Dv1. Writes outputs/audit/independent/q1_terrain_synthetic.json."""

import math

import numpy as np

from common import AREA, Grid, MANNING, cfl_dt, py_step, write

MODES = ("reference", "fair", "optimized")


def run(grid, depth0, steps, rain=None, mode="reference", dt=None, block_record=False):
    st = grid.state()
    st["depth"][:] = np.ravel(depth0)
    rain = np.zeros(grid.elevation.size) if rain is None else np.ravel(rain)
    deepest, flows = float(st["depth"].max()), []
    for _ in range(steps):
        step_dt = dt or cfl_dt(deepest, float(rain.max()), 600.0)
        b = grid.step(mode, st, rain, step_dt)
        deepest = b[4]
        flows.append(st["outflow"].copy())
    return st, flows


def python_matches(grid, depth0, steps, dt):
    """Engine Reference against the Python restatement, step by step, bitwise."""
    st = grid.state()
    st["depth"][:] = np.ravel(depth0)
    py = list(map(float, np.ravel(depth0)))
    elev = list(map(float, grid.elevation))
    ext = grid.ext.tolist()
    nb = grid.nb.tolist()
    zero = [0.0] * len(py)
    worst = 0.0
    for _ in range(steps):
        grid.step("reference", st, np.zeros(len(py)), dt)
        py, *_ = py_step(elev, ext, py, zero, zero, nb, grid.cells.tolist(), dt)
        worst = max(worst, float(np.max(np.abs(st["depth"] - np.array(py)))))
    return worst


def modes_identical(grid, depth0, steps, rain=None):
    finals = {}
    for mode in MODES:
        st, _ = run(grid, depth0, steps, rain, mode)
        finals[mode] = st["depth"].copy()
    return all(np.array_equal(finals["reference"], finals[m]) for m in MODES)


def main():
    results = {}

    # 1. Slope rising to the east, uniform 0.1 m of water: flow must go west only.
    elev = np.tile(np.arange(8) * 0.5, (8, 1))
    g = Grid(elev)
    st, flows = run(g, np.full((8, 8), 0.1), 1, dt=1.0)
    f = flows[0].reshape(8, 8, 4)
    results["slope_west_only"] = {
        "east_flux_m3": float(f[..., 0].sum()), "north_flux_m3": float(f[..., 1].sum()),
        "west_flux_m3": float(f[..., 2].sum()), "south_flux_m3": float(f[..., 3].sum()),
        "pass": bool(f[..., 2].sum() > 0 and f[..., 0].sum() == 0 and f[..., 1].sum() == 0 and f[..., 3].sum() == 0),
    }
    st, _ = run(g, np.full((8, 8), 0.1), 400)
    depth = st["depth"].reshape(8, 8)
    results["slope_west_only"].update(
        west_column_mean_m=float(depth[:, 0].mean()), east_column_mean_m=float(depth[:, -1].mean()),
        pass_after_400_steps=bool(depth[:, 0].mean() > 0.1 > depth[:, -1].mean()))

    # 2. Flat ground and uniform depth: nothing moves, bit for bit.
    g = Grid(np.zeros((8, 8)))
    st, flows = run(g, np.full((8, 8), 0.1), 50)
    results["flat_uniform_still"] = {"max_flux_m3": float(max(x.max() for x in flows)),
                                     "max_depth_change_m": float(np.abs(st["depth"] - 0.1).max()),
                                     "pass": bool(max(x.max() for x in flows) == 0 and np.all(st["depth"] == 0.1))}

    # 3. Closed bowl with 20 mm of rain in 10 minutes then one hour dry: water collects at the centre.
    r = np.hypot(*np.meshgrid(np.arange(21) - 10, np.arange(21) - 10))
    g = Grid(0.05 * r ** 2)
    rain = np.full((21, 21), 0.020 / 600)
    st = g.state()
    deepest, t, remaining = 0.0, 0.0, 600.0
    while remaining > 0:
        dt = cfl_dt(deepest, rain.max(), remaining)
        deepest = g.step("reference", st, rain, dt)[4]
        remaining -= dt
    for _ in range(400):
        deepest = g.step("reference", st, np.zeros(441), cfl_dt(deepest, 0, 600))[4]
    d = st["depth"].reshape(21, 21)
    results["closed_bowl"] = {
        "centre_depth_m": float(d[10, 10]), "deepest_cell": list(map(int, np.unravel_index(d.argmax(), d.shape))),
        "rim_mean_depth_m": float(d[r > 8].mean()), "volume_m3": float(d.sum() * AREA),
        "rain_volume_m3": 441 * 0.020 * AREA,
        "pass": bool(tuple(np.unravel_index(d.argmax(), d.shape)) == (10, 10)
                     and abs(d.sum() * AREA - 441 * 0.020 * AREA) < 1e-9 and d[10, 10] > 10 * d[r > 8].mean()),
    }

    # 4. Barrier: water at level 1.0 m left of a 2.0 m wall never crosses. Control: a 0.5 m wall is overtopped.
    for wall in (2.0, 0.5):
        elev = np.zeros((5, 11))
        elev[:, 5] = wall
        depth0 = np.zeros((5, 11))
        depth0[:, :5] = 1.0
        g = Grid(elev)
        st, _ = run(g, depth0, 300)
        right = st["depth"].reshape(5, 11)[:, 6:]
        key = "barrier_blocks" if wall == 2.0 else "barrier_control_overtopped"
        results[key] = {"wall_m": wall, "right_side_volume_m3": float(right.sum() * AREA),
                        "pass": bool(right.sum() == 0) if wall == 2.0 else bool(right.sum() > 0)}

    # 5. Same water level, different ground: no flow. 6. Same ground, different level: flow from high to low.
    g = Grid(np.array([[0.0, 0.5]]))
    st, flows = run(g, np.array([[1.0, 0.5]]), 1, dt=1.0)
    results["same_level_different_ground"] = {"flux_m3": flows[0].tolist(), "pass": bool(flows[0].max() == 0)}
    g = Grid(np.zeros((1, 2)))
    st, flows = run(g, np.array([[0.2, 0.1]]), 1, dt=1.0)
    # Hand calculation of the kernel for this two-cell case (see report): east flux = max_vh * 0.2 * dt * 30 * 180/90 * 90/180.
    factor = min((1 / MANNING) * math.sqrt(0.1 / 30), 3.132)
    expected = min(10.0, factor * math.sqrt(0.2)) * 0.2 * 1.0 * 30
    results["different_level_same_ground"] = {
        "flux_m3": flows[0].tolist(), "hand_east_flux_m3": expected,
        "depths_after_m": st["depth"].tolist(),
        "pass": bool(abs(flows[0][0, 0] - expected) < 1e-12 and flows[0][1].max() == 0
                     and abs(st["depth"][0] - (0.2 - expected / AREA)) < 1e-15),
    }

    # 7. Mirror and rotation symmetry of an asymmetric terrain and asymmetric water.
    rng = np.random.default_rng(7)
    terrain = np.cumsum(np.cumsum(rng.normal(size=(17, 17)), 0), 1) * 0.05
    water = np.zeros((17, 17))
    water[3:7, 9:14] = 0.4
    base = run(Grid(terrain), water, 200)[0]["depth"].reshape(17, 17)
    sym = {}
    for name, fwd in (("left_right", np.fliplr), ("up_down", np.flipud), ("transpose", np.transpose),
                      ("rotate_90", np.rot90)):
        other = run(Grid(fwd(terrain).copy()), fwd(water).copy(), 200)[0]["depth"].reshape(17, 17)
        sym[name] = float(np.abs(fwd(base) - other).max())
    results["symmetry"] = {"max_abs_difference_m": sym, "base_max_depth_m": float(base.max()),
                           "pass": bool(max(sym.values()) < 1e-12)}

    # Adapter against the Python restatement, bitwise, on the asymmetric case with an open east/south edge.
    ghost = np.full((19, 19), np.nan)
    ghost[1:-1, -1] = terrain[:, -1] - 0.3
    ghost[-1, 1:-1] = terrain[-1] - 0.3
    g = Grid(terrain, ghost=ghost)
    worst = python_matches(g, water + 0.02, 60, 1.5)
    results["python_restatement_bitwise"] = {"steps": 60, "max_abs_difference_m": worst, "pass": worst == 0.0}

    # All three modes agree on every synthetic case above.
    results["three_modes_identical"] = {"pass": all(modes_identical(Grid(e), w, 120) for e, w in (
        (np.tile(np.arange(20) * 0.5, (20, 1)), np.full((20, 20), 0.1)),
        (terrain, water),
        (0.05 * np.hypot(*np.meshgrid(np.arange(40) - 20, np.arange(40) - 20)) ** 2, np.full((40, 40), 0.0015)),
    ))}

    results["all_pass"] = all(v.get("pass", True) and v.get("pass_after_400_steps", True)
                              for v in results.values() if isinstance(v, dict))
    write("q1_terrain_synthetic.json", results)
    for key, value in results.items():
        print(key, value if not isinstance(value, dict) else {k: v for k, v in value.items() if "pass" in k})


if __name__ == "__main__":
    main()
