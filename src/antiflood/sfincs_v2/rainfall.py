"""Rainfall partitioning for the SFINCS engine (§6.2, §6.3).

Gross 10-minute rain at each gauge → IDW (4 nearest gauges, p = 2) per active cell → per surface class:
infiltration cap and micro-storage → net runoff volume rate in m³/s per cell, written to the engine's qext.
Roof rain is moved to the cell of the nearest open ground pixel without losses. This is a conceptual loss model,
not a Green-Ampt or soil-moisture model, and it uses only the interval it is given (no future rainfall).
"""

from dataclasses import dataclass

import numpy as np

from .config import INTERVAL_S, SURFACE_CLASSES, SURFACE_ORDER


def idw_weights(cell_x, cell_y, gauge_x, gauge_y, count=4, power=2.0):
    """Indices (n, count) of the nearest gauges and their weights w = d^-p / Σ d^-p; a zero distance takes weight 1."""
    gx = np.asarray(gauge_x, dtype=np.float64)
    gy = np.asarray(gauge_y, dtype=np.float64)
    count = min(count, len(gx))
    index = np.empty((len(cell_x), count), dtype=np.int32)
    weight = np.empty((len(cell_x), count), dtype=np.float64)
    for start in range(0, len(cell_x), 200_000):
        stop = start + 200_000
        dx = np.asarray(cell_x[start:stop], dtype=np.float64)[:, None] - gx[None, :]
        dy = np.asarray(cell_y[start:stop], dtype=np.float64)[:, None] - gy[None, :]
        distance = np.hypot(dx, dy)
        nearest = np.argsort(distance, axis=1, kind="stable")[:, :count]
        d = np.take_along_axis(distance, nearest, axis=1)
        exact = d == 0
        w = np.where(exact, 1.0, 1.0 / np.where(exact, 1.0, d) ** power)
        w = np.where(exact.any(axis=1, keepdims=True), exact.astype(float), w)
        index[start:stop] = nearest
        weight[start:stop] = w / w.sum(axis=1, keepdims=True)
    return index, weight


@dataclass
class SurfaceTable:
    """Per active cell: open-ground area of each surface class (m²) and roof transfers."""

    class_area: np.ndarray  # (n, k) m², columns in SURFACE_ORDER, roof column = 0 (roofs handled by transfer)
    roof_source: np.ndarray  # (r,) cell index where the roof pixels lie (rain intensity taken there)
    roof_target: np.ndarray  # (r,) cell index that receives the roof runoff
    roof_area: np.ndarray  # (r,) m²
    roof_gauge_index: np.ndarray | None = None  # (r, 4) IDW gauges of the roof's own cell, when it is not an engine
    roof_gauge_weight: np.ndarray | None = None  # cell (a cell fully covered by buildings); else rain of roof_source

    @classmethod
    def uniform(cls, n, cell_area, surface="unknown"):
        area = np.zeros((n, len(SURFACE_ORDER)))
        area[:, SURFACE_ORDER.index(surface)] = cell_area
        empty = np.zeros(0, dtype=np.int64)
        return cls(area, empty, empty, np.zeros(0))


class RainfallPartitioner:
    def __init__(self, surfaces: SurfaceTable, gauge_index, gauge_weight, dt=INTERVAL_S, classes=SURFACE_CLASSES):
        self.surfaces = surfaces
        self.gauge_index = gauge_index
        self.gauge_weight = gauge_weight
        self.dt = float(dt)
        self.infiltration = np.array([classes[name][1] for name in SURFACE_ORDER]) / 1000 / 3600  # m/s
        self.capacity = np.array([classes[name][2] for name in SURFACE_ORDER]) / 1000  # m
        self.storage = np.zeros_like(surfaces.class_area)  # micro-storage depth s_k (m), starts at 0
        self.n = surfaces.class_area.shape[0]
        self._dry_fixed = True  # starting storage is empty

    def cell_depth(self, gauge_mm):
        gauge_m = np.asarray(gauge_mm, dtype=np.float64) / 1000
        return (gauge_m[self.gauge_index] * self.gauge_weight).sum(axis=1)

    def step(self, gauge_mm):
        """Return (qext m³/s per cell, budget dict in m³) for one interval of gauge rainfall (mm per 10 min)."""
        dry = not np.any(gauge_mm)
        if dry and self._dry_fixed:
            return np.zeros(self.n), {"gross_land_m3": 0.0, "gross_roof_m3": 0.0, "infiltration_m3": 0.0,
                                      "micro_storage_change_m3": 0.0, "net_runoff_m3": 0.0}
        p = self.cell_depth(gauge_mm)[:, None]
        area = self.surfaces.class_area
        before = (self.storage * area).sum()
        a = self.storage + p
        loss = np.minimum(a, self.infiltration[None, :] * self.dt)
        stored = np.minimum(self.capacity[None, :], a - loss)
        runoff = a - loss - stored
        self.storage = stored
        # A dry step can still drain storage. Once loss is zero everywhere, another
        # dry step leaves every class unchanged, including water on impervious ground.
        self._dry_fixed = dry and not np.any(loss)
        q = (area * runoff).sum(axis=1) / self.dt
        if self.surfaces.roof_gauge_index is not None:
            gauge_m = np.asarray(gauge_mm, dtype=np.float64) / 1000
            roof_depth = (gauge_m[self.surfaces.roof_gauge_index] * self.surfaces.roof_gauge_weight).sum(axis=1)
        else:
            roof_depth = p[self.surfaces.roof_source, 0]
        roof_volume = self.surfaces.roof_area * roof_depth
        np.add.at(q, self.surfaces.roof_target, roof_volume / self.dt)
        budget = {
            "gross_land_m3": float((area * p).sum()),
            "gross_roof_m3": float(roof_volume.sum()),
            "infiltration_m3": float((area * loss).sum()),
            "micro_storage_change_m3": float((stored * area).sum() - before),
            "net_runoff_m3": float(q.sum() * self.dt),
        }
        return q, budget

    def state(self):
        return self.storage.copy()
