"""Keep one continuous depth grid and advance it with the native WCA2D kernel."""

import ctypes
from datetime import datetime, timedelta
import os
from pathlib import Path
import shutil
import sys

import numpy as np
from numpy.ctypeslib import ndpointer

from .data import CELL_M, ROOT
from .stream import RainHistory

BLOCK_CELLS = 16
BLOCK_SIZES = (8, 16, 32)
MODES = ("reference", "fair", "optimized")


class NativeEngine:
    def __init__(self):
        extension = {"win32": "dll", "darwin": "dylib"}.get(sys.platform, "so")
        directory = "engine" if sys.platform == "win32" else "engine-linux"
        default = ROOT / f"build/{directory}/antiflood_engine.{extension}"
        library = Path(os.getenv("ANTIFLOOD_ENGINE", default)).resolve()
        if not library.is_file():
            raise FileNotFoundError(f"계산 엔진을 찾을 수 없습니다. README의 빌드 명령을 실행해 주세요. ({library.name})")
        dll_dir = None
        if sys.platform == "win32":
            gcc = shutil.which("g++")
            runtime = os.getenv("ANTIFLOOD_DLL_DIR", str(Path(gcc).parent) if gcc else "")
            if runtime:
                dll_dir = os.add_dll_directory(runtime)
        try:
            self.library = ctypes.CDLL(str(library))
        finally:
            if dll_dir:
                dll_dir.close()
        f64 = ndpointer(dtype=np.float64, flags="C_CONTIGUOUS")
        i32 = ndpointer(dtype=np.int32, flags="C_CONTIGUOUS")
        u8 = ndpointer(dtype=np.uint8, flags="C_CONTIGUOUS")
        real, integer = ctypes.c_double, ctypes.c_int
        self.reference = self.library.wca_reference_step
        self.reference.argtypes = [
            f64, f64, f64, f64, f64, i32, i32, integer,
            real, real, real, integer, f64, f64, f64,
        ]
        self.reference.restype = integer
        self.fair = self.library.wca_fair_step
        self.fair.argtypes = [
            f64, f64, f64, f64, f64, i32, i32, i32, integer,
            real, real, real, integer, f64, f64, f64,
        ]
        self.fair.restype = integer
        self.blocks = self.library.wca_block_step
        self.blocks.argtypes = [
            f64, f64, f64, f64, f64, i32, i32, i32, i32, i32, i32, i32, integer,
            real, real, real, integer, f64, f64, u8, u8, f64,
        ]
        self.blocks.restype = integer


def block_ids(valid, size):
    """Raw row-major block number of each valid cell and the number of block columns, for size x size blocks."""
    if size not in BLOCK_SIZES:
        raise ValueError(f"Block 크기는 {', '.join(map(str, BLOCK_SIZES))} 중 하나여야 합니다.")
    rows, cols = np.nonzero(valid)
    block_cols = -(-valid.shape[1] // size)
    return rows, cols, (rows // size) * block_cols + cols // size, block_cols


class BlockGrid:
    """Fixed square blocks (16x16 cells by default) over the valid cells, built once per run."""

    def __init__(self, valid, cell_neighbours, size=BLOCK_CELLS):
        self.size = size
        rows, cols, raw, block_cols = block_ids(valid, size)
        width = valid.shape[1]
        cells = (rows * width + cols).astype(np.int32)
        order = np.argsort(raw, kind="stable")
        ids, index, counts = np.unique(raw, return_inverse=True, return_counts=True)
        self.count = ids.size
        self.cells = np.ascontiguousarray(cells[order])
        self.start = np.r_[0, np.cumsum(counts)].astype(np.int32)
        self.cell_block = np.full(valid.size, -1, dtype=np.int32)
        self.cell_block[cells] = index.ravel()
        block_rows, block_cols_of = np.divmod(ids, block_cols)
        neighbours = np.full((ids.size, 4), -1, dtype=np.int32)
        for k, (dr, dc) in enumerate(((0, 1), (-1, 0), (0, -1), (1, 0))):
            r, c = block_rows + dr, block_cols_of + dc
            target = np.where((c >= 0) & (c < block_cols), r * block_cols + c, -1)
            found = np.searchsorted(ids, target)
            hit = (found < ids.size) & (ids[np.minimum(found, ids.size - 1)] == target)
            neighbours[hit, k] = found[hit]
        self.neighbours = np.ascontiguousarray(neighbours)
        # Cells with a valid four-neighbour in another block, grouped by block like self.cells.
        links = cell_neighbours[self.cells]
        linked = np.where(links >= 0, self.cell_block[np.maximum(links, 0)], -1)
        own = self.cell_block[self.cells][:, None]
        on_edge = ((linked >= 0) & (linked != own)).any(axis=1)
        self.boundary_cells = np.ascontiguousarray(self.cells[on_edge])
        self.boundary_start = np.r_[0, np.cumsum(np.add.reduceat(on_edge.astype(np.int32), self.start[:-1]))].astype(np.int32)
        self.active = np.zeros(ids.size, dtype=np.uint8)
        self.state = np.zeros(ids.size, dtype=np.uint8)

    def map(self, shape):
        return self.cell_block.reshape(shape)


class SimulationSession:
    def __init__(self, grid, tiles, engine, gauge_map, gauge_count, start, threads, mode="optimized",
                 block_cells=BLOCK_CELLS):
        if mode not in MODES:
            raise ValueError(f"알 수 없는 계산 모드입니다: {mode}")
        self.grid = grid
        self.tiles = tiles
        self.engine = engine
        self.mode = mode
        self.gauge_map = np.ascontiguousarray(gauge_map.ravel(), dtype=np.int32)
        self.history = RainHistory(gauge_count)
        self.cells = tiles.cells
        self.depth = np.zeros(grid.valid.size)
        self.maximum_depth = np.zeros_like(self.depth)
        self.rain = np.zeros_like(self.depth)
        self.outflow = np.zeros((self.depth.size, 4))
        # rain, drain, boundary outflow (m3), outflow kernel cells, deepest cell (m), active, receiver blocks,
        # cells whose depth took the horizontal flux update
        self.budget = np.zeros(8)
        self.blocks = BlockGrid(grid.valid, tiles.neighbours, block_cells)
        self.rain_m3 = self.drain_m3 = self.boundary_outflow_m3 = 0.0
        # Water already on the grid when a branch starts from a saved state; zero for a fresh run.
        self.initial_m3 = 0.0
        self.threads = threads
        self.worker_count = 0
        self.steps = self.outflow_calls = self.flux_updates = self.active_block_steps = self.receiver_block_steps = 0
        self.interval_steps = self.interval_active_blocks = self.interval_receiver_blocks = 0
        self.last_step_seconds = 0.0
        self.manning = 0.04
        self.time = start
        self.interval = None
        self.remaining = 0.0
        self.max_rain_rate = 0.0

    def set_rain(self, interval):
        if interval.start != self.time or self.remaining > 0:
            raise ValueError("강우 구간이 현재 계산 시각과 이어지지 않습니다.")
        self.interval = interval
        self.remaining = (interval.end - interval.start).total_seconds()
        self.rain[self.cells] = interval.gauge_mm[self.gauge_map[self.cells]] / (1_000 * self.remaining)
        self.history.add(interval.gauge_mm)
        self.max_rain_rate = self.rain.max()
        self.interval_steps = self.interval_active_blocks = self.interval_receiver_blocks = 0

    def advance_step(self):
        if not self.remaining:
            raise ValueError("계산할 강우 구간이 없습니다.")
        # One CFL step for the whole grid, bounded by the deepest cell of the previous step.
        max_depth = self.budget[4] + self.max_rain_rate * 15
        speed = min(10.0, 3.132 * np.sqrt(max_depth))
        dt = min(self.remaining, 15.0, 0.5 * CELL_M / max(speed, 1.0))
        grid = self.grid
        blocks = self.blocks
        if self.mode == "reference":
            team = self.engine.reference(
                grid.elevation, grid.boundary_elevation, self.depth, self.rain, grid.drain,
                self.tiles.neighbours, self.cells, self.cells.size,
                CELL_M, dt, self.manning, self.threads, self.outflow, self.budget, self.maximum_depth,
            )
        elif self.mode == "fair":
            team = self.engine.fair(
                grid.elevation, grid.boundary_elevation, self.depth, self.rain, grid.drain,
                self.tiles.neighbours, blocks.cells, blocks.start, blocks.count,
                CELL_M, dt, self.manning, self.threads, self.outflow, self.budget, self.maximum_depth,
            )
        else:
            team = self.engine.blocks(
                grid.elevation, grid.boundary_elevation, self.depth, self.rain, grid.drain,
                self.tiles.neighbours, blocks.cells, blocks.start, blocks.boundary_cells, blocks.boundary_start,
                blocks.neighbours, blocks.cell_block,
                blocks.count, CELL_M, dt, self.manning, self.threads, self.outflow, self.budget,
                blocks.active, blocks.state, self.maximum_depth,
            )
        self.worker_count = max(team, self.worker_count)
        self.rain_m3 += self.budget[0]
        self.drain_m3 += self.budget[1]
        self.boundary_outflow_m3 += self.budget[2]
        self.outflow_calls += int(self.budget[3])
        self.flux_updates += self.cells.size if self.mode == "reference" else int(self.budget[7])
        active = self.blocks.count if self.mode == "reference" else int(self.budget[5])
        self.active_block_steps += active
        self.interval_active_blocks += active
        receivers = 0 if self.mode == "reference" else int(self.budget[6])
        self.receiver_block_steps += receivers
        self.interval_receiver_blocks += receivers
        self.steps += 1
        self.interval_steps += 1
        self.last_step_seconds = dt
        self.remaining = max(0.0, self.remaining - dt)
        self.time = self.interval.end - timedelta(seconds=self.remaining)
        return self.remaining == 0

    def metrics(self):
        blocks = self.blocks.count
        possible = self.steps * self.cells.size
        return {
            "valid_cell_count": int(self.cells.size),
            "block_count": int(blocks),
            "active_block_count": int(blocks if self.mode == "reference" else self.budget[5]),
            "receiver_block_count": int(0 if self.mode == "reference" else self.budget[6]),
            "block_cells": self.blocks.size,
            # Active block-steps of this interval over its steps x blocks: step-weighted within the interval.
            "active_block_ratio": self.interval_active_blocks / (self.interval_steps * blocks)
            if self.interval_steps else None,
            "interval_active_block_steps": int(self.interval_active_blocks),
            "interval_receiver_block_steps": int(self.interval_receiver_blocks),
            "cumulative_active_block_steps": int(self.active_block_steps),
            "cumulative_receiver_block_steps": int(self.receiver_block_steps),
            "step_count": int(self.steps),
            "cumulative_cell_updates": int(self.outflow_calls),
            "skipped_outflow_calls": int(possible - self.outflow_calls),
            "cumulative_flux_updates": int(self.flux_updates),
            "skipped_flux_updates": int(possible - self.flux_updates),
        }

    COUNTERS = ("rain_m3", "drain_m3", "boundary_outflow_m3", "steps", "outflow_calls", "flux_updates",
                "active_block_steps", "worker_count", "last_step_seconds", "receiver_block_steps")

    def checkpoint(self):
        """Arrays that fully determine the next interval; outflow is rewritten before it is read each step."""
        if self.remaining:
            raise ValueError("강우 구간 도중에는 상태를 저장할 수 없습니다.")
        window = np.array(self.history.window) if self.history.window else np.zeros((0, self.history.hour_mm.size))
        return {
            "depth": self.depth, "maximum_depth": self.maximum_depth, "budget": self.budget,
            "block_state": self.blocks.state, "block_active": self.blocks.active,
            "window": window, "hour_mm": self.history.hour_mm, "decay_mm": self.history.decay_mm,
            "counters": np.array([float(getattr(self, name)) for name in self.COUNTERS]),
            "time_unix": np.array(self.time.timestamp()), "mode": np.array(self.mode),
            "block_cells": np.array(self.blocks.size),
        }

    def restore(self, arrays):
        if str(arrays["mode"]) != self.mode or arrays["depth"].shape != self.depth.shape:
            raise ValueError("저장된 상태의 계산 모드 또는 격자가 현재 설정과 다릅니다.")
        if "block_cells" not in arrays.files or int(arrays["block_cells"]) != self.blocks.size:
            raise ValueError("저장된 상태의 Block 크기가 현재 설정과 다르거나 기록되지 않았습니다.")
        for name in ("depth", "maximum_depth", "budget"):
            getattr(self, name)[:] = arrays[name]
        self.blocks.state[:] = arrays["block_state"]
        self.blocks.active[:] = arrays["block_active"]
        self.history.window.clear()
        self.history.window.extend(row.copy() for row in arrays["window"])
        self.history.hour_mm[:] = arrays["hour_mm"]
        self.history.decay_mm[:] = arrays["decay_mm"]
        for name, value in zip(self.COUNTERS, arrays["counters"]):
            setattr(self, name, value if name in ("rain_m3", "drain_m3", "boundary_outflow_m3", "last_step_seconds") else int(value))
        self.time = datetime.fromtimestamp(float(arrays["time_unix"]), self.time.tzinfo)
        self.remaining = 0.0

    def verify(self):
        total = self.depth.sum() * CELL_M ** 2
        error = total - (self.initial_m3 + self.rain_m3 - self.drain_m3 - self.boundary_outflow_m3)
        tolerance = max(1e-7, (self.initial_m3 + self.rain_m3) * 1e-10)
        if not np.isfinite(total) or self.depth.min() < 0 or abs(error) > tolerance:
            raise RuntimeError(f"수량 또는 수심 검증에 실패했습니다. (수량 오차 {error:.6g} m³)")
        return float(total), float(error)
