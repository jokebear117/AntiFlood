"""Compare Original Reference, Fair Reference, and Optimized on a sloped grid.

Run from the repository root with the prepared Python environment:
    python scripts/check-blocks.py
Check dry, partial and full activation, residual water, NoData, and an open boundary.
Run with --pilot to time a small synthetic dry and fully active case.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
from time import perf_counter
from types import SimpleNamespace

import numpy as np
from affine import Affine

from antiflood.simulation import BLOCK_SIZES, MODES, NativeEngine, SimulationSession
from antiflood.tiles import TileGrid


def sloped_grid(shape):
    valid = np.ones(shape, dtype=bool)
    valid[:3, :5] = False  # Partial blocks along an irregular edge.
    elevation = np.tile(np.linspace(3.0, 0.0, shape[1]), (shape[0], 1)).ravel()
    boundary = np.full((valid.size, 4), np.nan)
    boundary[np.arange(shape[0]) * shape[1] + shape[1] - 1, 0] = -0.05  # Open downslope edge.
    return SimpleNamespace(valid=valid, elevation=elevation, affine=Affine(30, 0, 0, 0, -30, 0),
                           drain=np.full(valid.size, 1 / 3_600_000), boundary_elevation=boundary)


def rain_interval(start, amounts):
    return SimpleNamespace(start=start, end=start + timedelta(seconds=600),
                           gauge_mm=np.array(amounts, dtype=np.float64))


def check(engine, size, threads):
    shape = (40, 70)
    grid = sloped_grid(shape)
    valid = grid.valid
    tiles = TileGrid(grid)
    gauges = np.zeros(shape, dtype=np.int32)
    gauges[:, :16] = 1
    start = datetime(2022, 8, 8, tzinfo=timezone.utc)
    sessions = [SimulationSession(grid, tiles, engine, gauges, 2, start, threads, mode, size)
                for mode in MODES]
    reference, fair, optimized = sessions
    blocks = optimized.blocks
    downslope = np.unique(blocks.cell_block[np.flatnonzero(valid.ravel() & (np.indices(shape)[1].ravel() >= 32))])
    woke = False
    rainfall = ([0, 0], [0, 30], [0, 30], [0, 0], [0, 0], [0, 0], [0, 0], [30, 30])
    for index, amounts in enumerate(rainfall):
        interval = rain_interval(start + timedelta(seconds=600 * index), amounts)
        for session in sessions:
            session.set_rain(interval)
        while True:
            done = reference.advance_step()
            for session in (fair, optimized):
                assert session.advance_step() == done
                assert session.last_step_seconds == reference.last_step_seconds
                assert session.budget[4] == reference.budget[4]
            if index < len(rainfall) - 1:
                woke |= bool((blocks.state[downslope] == 2).any())
            if done:
                break
        for session in sessions:
            session.verify()
            assert not session.depth[~valid.ravel()].any()
        for session in (fair, optimized):
            assert np.array_equal(reference.depth, session.depth), np.abs(reference.depth - session.depth).max()
            assert np.array_equal(reference.maximum_depth, session.maximum_depth)
        if index == 0:
            assert optimized.metrics()["active_block_ratio"] == 0
            assert not optimized.depth.any()
        elif index == 1:
            assert 0 < optimized.metrics()["active_block_ratio"] < 1
        elif index == len(rainfall) - 2:
            assert optimized.depth.reshape(shape)[:, 32:].max() > 0.001, "Water did not cross block edges"
        elif index == len(rainfall) - 1:
            assert optimized.metrics()["active_block_count"] == blocks.count
    assert woke, "Dry downslope blocks never became active"
    assert optimized.boundary_outflow_m3 > 0
    assert fair.metrics()["skipped_outflow_calls"] == fair.metrics()["skipped_flux_updates"] == 0
    metrics = optimized.metrics()
    print(f"OK {size}x{size}, {threads} thread(s), identical depths.", metrics["cumulative_cell_updates"], "of",
          metrics["cumulative_cell_updates"] + metrics["skipped_outflow_calls"], "outflow calls and",
          metrics["cumulative_flux_updates"], "flux updates computed")


def pilot(engine):
    grid = sloped_grid((384, 384))
    tiles = TileGrid(grid)
    gauges = np.zeros(grid.valid.shape, dtype=np.int32)
    start = datetime(2022, 8, 8, tzinfo=timezone.utc)
    report = {"valid_cells": int(tiles.cells.size), "threads": 4, "block_cells": 16,
              "warmup_intervals": 1, "timed_intervals": 2, "results": {}}
    for condition, amount in (("dry", 0), ("fully_active", 30)):
        report["results"][condition] = measurements = {}
        for mode in MODES:
            session = SimulationSession(grid, tiles, engine, gauges, 1, start, report["threads"], mode)
            session.set_rain(rain_interval(start, [amount]))
            while not session.advance_step():
                pass
            steps_before = session.steps
            began = perf_counter()
            for _ in range(report["timed_intervals"]):
                session.set_rain(rain_interval(session.time, [amount]))
                while not session.advance_step():
                    pass
            seconds = perf_counter() - began
            active = session.metrics()["active_block_ratio"]
            if mode == "optimized":
                assert active == (1 if amount else 0)
            measurements[mode] = {"seconds": seconds, "steps": session.steps - steps_before,
                                  "workers": session.worker_count, "last_interval_computed_block_ratio": active}
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    engine = NativeEngine()
    if args.pilot:
        pilot(engine)
        return
    for size in BLOCK_SIZES:
        for threads in (1, 4):
            check(engine, size, threads)


if __name__ == "__main__":
    main()
