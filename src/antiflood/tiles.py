"""Map every valid cell to metric 100 m display tiles and four-neighbour cell links."""

import numpy as np
from .data import CELL_M


class TileGrid:
    def __init__(self, grid):
        rows, cols = np.indices(grid.valid.shape)
        x = np.floor((grid.affine.c + (cols + 0.5) * CELL_M) / 100).astype(np.int32)
        y = np.floor((grid.affine.f - (rows + 0.5) * CELL_M) / 100).astype(np.int32)
        self.valid = grid.valid.ravel()
        self.cells = np.flatnonzero(self.valid).astype(np.int32)
        pairs, cell_tiles = np.unique(np.column_stack((x.ravel()[self.cells], y.ravel()[self.cells])),
                                      axis=0, return_inverse=True)
        self.ids = tuple(f"{tx}_{ty}" for tx, ty in pairs)
        self.lookup = {tile_id: index for index, tile_id in enumerate(self.ids)}
        self.by_cell = np.full(self.valid.size, -1, dtype=np.int32)
        self.by_cell[self.cells] = cell_tiles.ravel()
        valid_tiles = self.by_cell[self.cells]
        ordered_cells = self.cells[np.argsort(valid_tiles, kind="stable")]
        starts = np.cumsum(np.bincount(valid_tiles))[:-1]
        self.members = tuple(np.split(ordered_cells, starts))

        flat = np.arange(self.valid.size, dtype=np.int32).reshape(grid.valid.shape)
        padded = np.pad(np.where(grid.valid, flat, -1), 1, constant_values=-1)
        self.neighbours = np.ascontiguousarray(np.stack((
            padded[1:-1, 2:], padded[:-2, 1:-1], padded[1:-1, :-2], padded[2:, 1:-1],
        ), axis=-1).reshape(-1, 4), dtype=np.int32)
