"""Compare Optimized against Reference on a small sloped grid; no server writes.

Run from the repository root with the prepared Python environment:
    python scripts/check-blocks.py
Rain falls only on the upslope blocks, so water must cross block edges and wake dry blocks. Every supported block
size (8, 16, 32 cells) is checked against the same Reference.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
from affine import Affine

from antiflood.simulation import BLOCK_SIZES, NativeEngine, SimulationSession
from antiflood.tiles import TileGrid


def check(size):
    shape = (40, 70)
    valid = np.ones(shape, dtype=bool)
    valid[:3, :5] = False  # Partial blocks along an irregular edge.
    elevation = np.tile(np.linspace(3.0, 0.0, shape[1]), (shape[0], 1)).ravel()
    boundary = np.full((valid.size, 4), np.nan)
    boundary[np.arange(shape[0]) * shape[1] + shape[1] - 1, 0] = -0.05  # Open downslope edge.
    grid = SimpleNamespace(valid=valid, elevation=elevation, affine=Affine(30, 0, 0, 0, -30, 0),
                           drain=np.full(valid.size, 1 / 3_600_000), boundary_elevation=boundary)
    tiles = TileGrid(grid)
    gauges = np.zeros(shape, dtype=np.int32)
    gauges[:, :16] = 1
    start = datetime(2022, 8, 8, tzinfo=timezone.utc)
    engine = NativeEngine()
    reference = SimulationSession(grid, tiles, engine, gauges, 2, start, 4, "reference")
    optimized = SimulationSession(grid, tiles, engine, gauges, 2, start, 4, "optimized", size)
    blocks = optimized.blocks
    downslope = np.unique(blocks.cell_block[np.flatnonzero(valid.ravel() & (np.indices(shape)[1].ravel() >= 32))])
    woke = False
    for index, amounts in enumerate(([0, 30], [0, 30], [0, 0], [0, 0], [0, 0], [0, 0])):
        interval = SimpleNamespace(start=start + timedelta(seconds=600 * index),
                                   end=start + timedelta(seconds=600 * (index + 1)),
                                   gauge_mm=np.array(amounts, dtype=np.float64))
        for session in (reference, optimized):
            session.set_rain(interval)
        while True:
            done = reference.advance_step()
            assert optimized.advance_step() == done
            woke |= bool((blocks.state[downslope] == 2).any())
            if done:
                break
        for session in (reference, optimized):
            session.verify()
        assert np.array_equal(reference.depth, optimized.depth), np.abs(reference.depth - optimized.depth).max()
        assert np.array_equal(reference.maximum_depth, optimized.maximum_depth)
    assert woke, "Dry downslope blocks never became active"
    assert optimized.depth.reshape(shape)[:, 32:].max() > 0.001, "Water did not cross block edges"
    metrics = optimized.metrics()
    print(f"OK {size}x{size} identical depths;", metrics["cumulative_cell_updates"], "of",
          metrics["cumulative_cell_updates"] + metrics["skipped_outflow_calls"], "outflow calls and",
          metrics["cumulative_flux_updates"], "flux updates computed")


def main():
    for size in BLOCK_SIZES:
        check(size)


if __name__ == "__main__":
    main()
