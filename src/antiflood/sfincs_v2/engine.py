"""Stream rainfall intervals into SFINCS through the XMI worker (§9.2).

The engine advances to absolute interval ends, qext carries only the net runoff of the current interval, and every
input sent to the engine is logged so a branch can replay it exactly (§9.3).
"""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import INTERVAL_S
from .model import MSK_ACTIVE, GridSpec
from .worker import SfincsWorker


@dataclass
class CellMap:
    """Engine cell order (0-based) ↔ grid (row from south, col from west), joined on engine coordinates."""

    rows: np.ndarray
    cols: np.ndarray
    msk: np.ndarray

    @classmethod
    def from_engine(cls, info, grid: GridSpec, mask):
        rows, cols = grid.cell_of(info["x"], info["y"])
        if (rows < 0).any():
            raise RuntimeError("engine cell outside the grid")
        flat = rows * grid.nx + cols
        if len(np.unique(flat)) != len(flat):
            raise RuntimeError("two engine cells map to one grid cell")
        return cls(rows, cols, mask[rows, cols])

    @property
    def land(self):
        return self.msk == MSK_ACTIVE


@dataclass
class Interval:
    start_s: float  # model seconds since tref
    end_s: float
    gauge_mm: np.ndarray | None  # None or zeros → no rain
    label: str = ""
    quality: tuple = ()


@dataclass
class StepRecord:
    t: float
    zs: np.ndarray
    budget: dict
    forcing: dict = field(default_factory=dict)
    engine_s: float = 0.0
    grid_map_s: float = 0.0


class SfincsEvent:
    def __init__(self, model_dir, grid, mask, partitioner, threads=None, log_path=None, face_map=None):
        self.worker = SfincsWorker(model_dir, threads)
        self.face_map = face_map
        try:
            self.cells = (face_map.bind(self.worker.info, mask) if face_map is not None
                          else CellMap.from_engine(self.worker.info, grid, mask))
        except Exception:
            self.worker.close()
            raise
        self.partitioner = partitioner
        if partitioner is not None and partitioner.n != len(self.cells.msk):
            self.worker.close()
            raise ValueError("partitioner cells differ from engine cells")
        self.log = open(log_path, "a") if log_path else None
        self.t = self.worker.t

    @property
    def zs0(self):
        zs = self.worker.info["zs"]
        return self.face_map.expand(zs) if self.face_map is not None else zs

    def step(self, interval: Interval, extra_source=None):
        if interval.start_s != self.t:
            raise ValueError(f"interval starts at {interval.start_s}, engine is at {self.t}")
        if interval.end_s - interval.start_s != INTERVAL_S and self.partitioner is not None:
            raise ValueError("rain intervals must be 600 s")
        source = np.zeros(len(self.cells.msk), dtype=np.float64)
        budget = {"gross_land_m3": 0.0, "gross_roof_m3": 0.0, "infiltration_m3": 0.0,
                  "micro_storage_change_m3": 0.0, "net_runoff_m3": 0.0}
        if self.partitioner is not None:
            # A dry interval still runs the partitioner so stored micro-depression water keeps infiltrating.
            gauge = interval.gauge_mm if interval.gauge_mm is not None else np.zeros(self.partitioner.gauge_index.max() + 1)
            q, budget = self.partitioner.step(gauge)
            source[self.cells.land] = q[self.cells.land]
            lost = float(q[~self.cells.land].sum() * INTERVAL_S)
            budget["net_runoff_m3"] -= lost
            budget["runoff_on_boundary_cells_m3"] = lost
        if extra_source is not None:
            source += extra_source
        grid_map_s = 0.0
        if self.face_map is None:
            zs = self.worker.step(interval.end_s, source)
        else:
            tick = time.perf_counter()
            native = self.face_map.aggregate(source)
            grid_map_s = time.perf_counter() - tick
            zs = self.worker.step(interval.end_s, native)
            tick = time.perf_counter()
            zs = self.face_map.expand(zs)
            grid_map_s += time.perf_counter() - tick
        budget["qext_m3"] = float(source.sum() * (interval.end_s - interval.start_s))
        self.t = interval.end_s
        record = {"start_s": interval.start_s, "end_s": interval.end_s, "label": interval.label,
                  "gauge_mm": None if interval.gauge_mm is None else [float(v) for v in interval.gauge_mm],
                  "quality": list(interval.quality), "qext_m3": budget["qext_m3"]}
        if self.log:
            self.log.write(json.dumps(record) + "\n")
            self.log.flush()
        return StepRecord(self.t, zs, budget, record, self.worker.engine_s, grid_map_s)

    def close(self):
        self.worker.close()
        if self.log:
            self.log.close()


NATIVE_VARIABLES = ("zs", "subgrid_volume", "u", "v", "zsmax", "zvolmax", "vmax", "qmax", "msk", "average_dt",
                    "total_runtime")


class _LazyVariable:
    """Reads only the requested time slices (a full Seoul map stack does not fit in memory as float64)."""

    def __init__(self, variable):
        self.variable = variable
        self.shape = variable.shape
        self.size = int(np.prod(self.shape)) if self.shape else 1

    def __len__(self):
        return self.shape[0]

    def __getitem__(self, index):
        return np.ma.filled(np.ma.asarray(self.variable[index]).astype(np.float64), np.nan)

    def __array__(self, dtype=None, copy=None):
        values = self[...]
        return values if dtype is None else values.astype(dtype)


class NativeMap(dict):
    """Native map output on the (n, m) grid (row 0 = south): time_s, lazily read variables and their units."""

    def __init__(self, path):
        import netCDF4

        self.nc = netCDF4.Dataset(path)
        super().__init__(time_s=np.asarray(self.nc["time"][:], dtype=np.float64), time_units=self.nc["time"].units)
        for name in NATIVE_VARIABLES:
            if name in self.nc.variables:
                self[name] = _LazyVariable(self.nc[name])
                self[name + "_units"] = getattr(self.nc[name], "units", "")

    def close(self):
        self.nc.close()


def read_native_map(model_dir):
    return NativeMap(Path(model_dir) / "sfincs_map.nc")
