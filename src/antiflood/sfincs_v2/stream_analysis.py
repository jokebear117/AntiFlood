"""Incremental analysis of SFINCS frames: key-based regional aggregation, sliding windows, Jaccard and standing queries.

Each 10-minute frame is reduced once to administrative dongs (the key) and folded into a fixed-size state; no past
frame is read again. Working memory is O(N + G k): one byte per engine cell for the previous flooded pixel count,
and G regions times a k = 6 interval ring buffer. SFINCS memory and the files written for replay are not part of it.

Definitions (all on 2.5 m detail pixels of open ground, i.e. not building and not permanent water):
- a pixel is flooded when the water level is at least FLOOD_THRESHOLD_M above it (as run.flooded_fraction);
- flooded area = flooded pixels x 6.25 m2; virtual sumps and cells outside Seoul are left out;
- mean depth = flooded water volume above those pixels / flooded area (area weighted, flooded pixels only);
- max depth = water level - lowest open pixel of the cell, over cells with a flooded pixel;
- rainfall = mean over the region's cells of the IDW gauge rainfall the engine received (mm per 10 min).
In one cell the flooded pixels are always the lowest ones, so a higher level floods a superset of a lower one.
Hence the pixel sets of two frames intersect in min(k_prev, k_now) pixels per cell and their union is
max(k_prev, k_now): the Jaccard index below is exact on 2.5 m pixels, not an approximation from 30 m cells.
"""

from collections import deque
from dataclasses import asdict, dataclass
import json

import numpy as np
from rasterio import Affine

from .. import data as legacy
from .. import regions
from .config import DETAIL_M, FLOOD_THRESHOLD_M, INTERVAL_S
from .model import MSK_ACTIVE
from .rainfall import idw_weights

PIXEL_M2 = DETAIL_M ** 2
WINDOW = 6  # intervals kept per region: 60 minutes
SHORT = 3  # 30 minutes
RAIN_EPS_MM = 1e-6  # running window sums keep float residue after subtraction; below this counts as no rain


@dataclass(frozen=True)
class QueryConfig:
    """Standing query thresholds. Screening values chosen before looking at results, not calibrated risk levels."""

    rapid_growth_m2: float = 50_000.0  # dong flooded area gained within 30 min (5 ha)
    after_rain_growth_m2: float = 10_000.0  # gained within 30 min although rainfall fell
    rain_decline_ratio: float = 0.5  # last 30 min rainfall below this share of the 30 min before
    new_flood_m2: float = 20_000.0  # newly flooded pixels in one dong within one interval
    shift_jaccard: float = 0.8  # city-wide overlap with the previous interval below this
    shift_union_m2: float = 1_000_000.0  # only when the union is at least 1 km2
    rearm_intervals: int = 3  # a fired query stays quiet until its condition was false this many intervals


QUERIES = {
    "rapid_growth": "Flooded area grew at least {rapid_growth_m2:.0f} m2 within 30 minutes",
    "growth_after_rain_decline": ("Flooded area grew at least {after_rain_growth_m2:.0f} m2 within 30 minutes "
                                  "while rainfall of the last 30 minutes fell below {rain_decline_ratio:.0%} "
                                  "of the 30 minutes before"),
    "new_flooding": "At least {new_flood_m2:.0f} m2 flooded that was dry in the previous interval",
    "spatial_shift": ("City-wide flooded pixels overlap the previous interval by Jaccard below {shift_jaccard} "
                      "with a union of at least {shift_union_m2:.0f} m2"),
}


class Trigger:
    """Edge-triggered alarm per key: fires when a condition becomes true, re-arms after rearm false intervals."""

    def __init__(self, size, rearm):
        self.armed = np.ones(size, dtype=bool)
        self.quiet = np.zeros(size, dtype=np.int16)
        self.rearm = rearm

    def update(self, condition):
        fire = condition & self.armed
        self.armed &= ~condition
        self.quiet = np.where(condition, 0, np.minimum(self.quiet + 1, self.rearm)).astype(np.int16)
        self.armed |= self.quiet >= self.rearm
        return np.flatnonzero(fire)

    @property
    def nbytes(self):
        return self.armed.nbytes + self.quiet.nbytes


class RegionKeys:
    """Static map from engine cells to administrative dongs (the aggregation key), built once per model."""

    def __init__(self, grid, rows, cols, msk, sump_south, open_count, gauges):
        affine = Affine(grid.dx, 0, grid.x0, 0, -grid.dx, grid.y0 + grid.ny * grid.dx)
        shape = (grid.ny, grid.nx)
        north = grid.ny - 1 - rows
        dong = regions.dong_index(tuple(affine)[:6], shape, str(legacy.SEOUL_CRS))[north, cols]
        city = regions.city_index(tuple(affine)[:6], shape, str(legacy.SEOUL_CRS))[north, cols]
        catalog = regions.catalog()
        self.items = [{"code": item["code"], "name": item["name"], "district": item["district_name"]}
                      for item in catalog.items["dong"]]
        self.size = len(self.items)
        use = (msk == MSK_ACTIVE) & ~sump_south[rows, cols] & city & (dong >= 0) & (open_count > 0)
        self.cells = np.flatnonzero(use)
        self.key = dong[self.cells].astype(np.intp)
        self.cell_count = np.bincount(self.key, minlength=self.size)
        self.open_m2 = np.bincount(self.key, weights=open_count[self.cells], minlength=self.size) * PIXEL_M2
        # Regional mean IDW rainfall is linear in the gauge values: fold the weights into a (G, gauges) matrix once.
        x = grid.x0 + (cols[self.cells] + 0.5) * grid.dx
        y = grid.y0 + (rows[self.cells] + 0.5) * grid.dx
        index, weight = idw_weights(x, y, [g[1] for g in gauges], [g[2] for g in gauges])
        count = len(gauges)
        flat = np.bincount((self.key[:, None] * count + index).ravel(), weights=weight.ravel(),
                           minlength=self.size * count).reshape(self.size, count)
        self.rain_matrix = np.divide(flat, self.cell_count[:, None], out=np.zeros_like(flat),
                                     where=self.cell_count[:, None] > 0)
        # Cells sorted by key, for per-region maxima with one reduceat.
        self.order = np.argsort(self.key, kind="stable")
        present = np.flatnonzero(self.cell_count)
        self.present = present
        self.starts = np.concatenate([[0], np.cumsum(self.cell_count[present])[:-1]])

    def region_max(self, values):
        out = np.zeros(self.size)
        if len(self.present):
            out[self.present] = np.maximum.reduceat(values[self.order], self.starts)
        return out

    def regions(self):
        return [{**item, "open_area_m2": round(float(area), 1)} for item, area in zip(self.items, self.open_m2)]


def wet_pixels(sorted_dep, zs, threshold=FLOOD_THRESHOLD_M):
    """Flooded open pixels per cell, equal to run.flooded_fraction x open pixels."""
    # The first pixel is the lowest. Only cells reaching it need the other 143 comparisons.
    level = zs - threshold
    candidates = np.flatnonzero(sorted_dep[:, 0] <= level)
    wet = np.zeros(len(zs), dtype=np.intp)
    # Bound the temporary copy even at peak flooding.
    for start in range(0, len(candidates), 20_000):
        cells = candidates[start:start + 20_000]
        wet[cells] = (sorted_dep[cells] <= level[cells, None]).sum(axis=1)
    return wet


def wet_volume(sorted_dep, zs, wet, cells, chunk=20_000):
    """Water volume (m3) above the flooded pixels of each listed cell, summed in float64 chunk by chunk.

    Only flooded cells are read from sorted_dep, a chunk at a time, so no copy of the (cells, 144) array is made.
    """
    volume = np.zeros(len(cells))
    flooded = np.flatnonzero(wet[cells] > 0)
    lanes = np.arange(sorted_dep.shape[1])
    for start in range(0, len(flooded), chunk):
        local = flooded[start:start + chunk]
        rows = cells[local]
        depth = zs[rows, None].astype(np.float64) - sorted_dep[rows].astype(np.float64)
        volume[local] = np.where(lanes < wet[rows, None], depth, 0.0).sum(axis=1) * PIXEL_M2
    return volume


def regional_stats(keys, zs, wet, sorted_dep, gauge_mm):
    """Map (engine cells -> dong key) and reduce one frame to per-region values. Stateless."""
    cells = keys.cells
    k = wet[cells]
    flooded = np.bincount(keys.key, weights=k, minlength=keys.size) * PIXEL_M2
    volume = np.bincount(keys.key, weights=wet_volume(sorted_dep, zs, wet, cells), minlength=keys.size)
    depth = np.where(k > 0, zs[cells] - sorted_dep[cells, 0], 0.0)
    return {"wet": k.astype(np.uint8), "flooded_m2": flooded,
            "mean_depth_m": np.divide(volume, flooded, out=np.zeros(keys.size), where=flooded > 0),
            "max_depth_m": keys.region_max(depth), "rain_mm": keys.rain_matrix @ np.asarray(gauge_mm, dtype=np.float64)}


def overlap(keys, previous, current, previous_area=None, area=None):
    """Reduce only the intersection. Regional totals are already known in the live path."""
    inter = np.bincount(keys.key, weights=np.minimum(previous, current), minlength=keys.size)
    # The areas are exact multiples of 6.25 m². Subtract after reduction to avoid uint8 wraparound.
    before = (np.bincount(keys.key, weights=previous, minlength=keys.size)
              if previous_area is None else previous_area / PIXEL_M2)
    now = np.bincount(keys.key, weights=current, minlength=keys.size) if area is None else area / PIXEL_M2
    receded = before - inter
    return inter, now + receded, now - inter, receded


def jaccard(inter, union):
    """|A n B| / |A u B|; two empty sets are identical (1.0) and reported as empty."""
    return float(inter / union) if union > 0 else 1.0


class FloodAnalysis:
    """Fixed-size state updated by one frame at a time; see the module docstring for the definitions."""

    def __init__(self, keys, config=QueryConfig()):
        self.keys = keys
        self.config = config
        g = keys.size
        self.previous_wet = np.zeros(len(keys.cells), dtype=np.uint8)
        self.rain_ring = np.zeros((WINDOW, g))
        self.area_ring = np.zeros((WINDOW, g))
        self.rain_short = np.zeros(g)
        self.rain_long = np.zeros(g)
        self.filled = 0
        self.head = -1
        self.event_rain = np.zeros(g)
        self.event_max_depth = np.zeros(g)
        self.triggers = {name: Trigger(1 if name == "spatial_shift" else g, config.rearm_intervals) for name in QUERIES}
        self.count = 0

    def state_bytes(self):
        arrays = (self.previous_wet, self.rain_ring, self.area_ring, self.rain_short, self.rain_long,
                  self.event_rain, self.event_max_depth)
        return int(sum(a.nbytes for a in arrays) + sum(t.nbytes for t in self.triggers.values()))

    def slot(self, back):
        """Ring index of the interval `back` steps before the newest one."""
        return (self.head - back) % WINDOW

    def _advance(self, stats):
        rain, area = stats["rain_mm"], stats["flooded_m2"]
        self.head = (self.head + 1) % WINDOW
        if self.filled >= SHORT:
            self.rain_short -= self.rain_ring[self.slot(SHORT)]
        if self.filled >= WINDOW:
            self.rain_long -= self.rain_ring[self.head]
        self.rain_ring[self.head], self.area_ring[self.head] = rain, area
        self.rain_short += rain
        self.rain_long += rain
        self.filled = min(self.filled + 1, WINDOW)
        self.event_rain += rain
        self.event_max_depth = np.maximum(self.event_max_depth, stats["max_depth_m"])

    def _overlap(self, current, previous_area, area):
        return overlap(self.keys, self.previous_wet, current, previous_area, area)

    def add(self, stats, *, time, index, spinup):
        """Fold one frame's regional stats into the state; returns (summary, events)."""
        keys, c = self.keys, self.config
        rain, area = stats["rain_mm"], stats["flooded_m2"]
        self._advance(stats)
        first = self.count == 0
        previous_area = self.area_ring[self.slot(1)] if not first else np.zeros(keys.size)
        inter, union, new, receded = self._overlap(stats["wet"], previous_area, area)
        self.previous_wet = stats["wet"]
        self.count += 1
        full_short, full_long = self.filled > SHORT, self.filled >= WINDOW
        gain_short = area - self.area_ring[self.slot(SHORT)] if full_short else None
        rain_prev = self.rain_long - self.rain_short if full_long else None
        city_inter, city_union = float(inter.sum()), float(union.sum())
        city = {
            "flooded_m2": float(area.sum()), "new_m2": float(new.sum()) * PIXEL_M2,
            "receded_m2": float(receded.sum()) * PIXEL_M2, "union_m2": city_union * PIXEL_M2,
            "jaccard": None if first else jaccard(city_inter, city_union), "both_empty": city_union == 0,
            "max_depth_m": float(stats["max_depth_m"].max()), "rain_mm": float(rain @ keys.cell_count / keys.cell_count.sum()),
        }
        regions_out = {
            "flooded_m2": area, "flooded_share": np.divide(area, keys.open_m2, out=np.zeros(keys.size),
                                                           where=keys.open_m2 > 0),
            "change_m2": area - previous_area, "new_m2": new * PIXEL_M2, "receded_m2": receded * PIXEL_M2,
            "jaccard": np.divide(inter, union, out=np.ones(keys.size), where=union > 0),
            "mean_depth_m": stats["mean_depth_m"], "max_depth_m": stats["max_depth_m"], "rain_mm": rain,
            "rain_30min_mm": self.rain_short if self.filled >= SHORT else None,
            "rain_60min_mm": self.rain_long if full_long else None,
            "event_rain_mm": self.event_rain, "event_max_depth_m": self.event_max_depth,
        }
        self.last = regions_out
        events = []
        if not spinup and not first:
            checks = {
                "rapid_growth": gain_short >= c.rapid_growth_m2 if full_short else None,
                "growth_after_rain_decline": ((rain_prev > RAIN_EPS_MM) & (self.rain_short < c.rain_decline_ratio * rain_prev)
                                              & (gain_short >= c.after_rain_growth_m2)) if full_long else None,
                "new_flooding": new * PIXEL_M2 >= c.new_flood_m2,
            }
            for name, condition in checks.items():
                if condition is None:
                    continue
                for r in self.triggers[name].update(condition):
                    evidence = {"flooded_m2": area[r], "change_10min_m2": area[r] - previous_area[r],
                                "new_m2": new[r] * PIXEL_M2, "mean_depth_m": stats["mean_depth_m"][r],
                                "max_depth_m": stats["max_depth_m"][r], "rain_10min_mm": rain[r],
                                "rain_30min_mm": self.rain_short[r]}
                    if gain_short is not None:
                        evidence["change_30min_m2"] = gain_short[r]
                    if rain_prev is not None:
                        evidence["rain_previous_30min_mm"] = rain_prev[r]
                    events.append(self.event(name, time, index, keys.items[r], evidence))
            shift = (city_union * PIXEL_M2 >= c.shift_union_m2) and city["jaccard"] < c.shift_jaccard
            if self.triggers["spatial_shift"].update(np.array([shift])).size:
                events.append(self.event("spatial_shift", time, index, None, {
                    "jaccard": city["jaccard"], "union_m2": city["union_m2"], "new_m2": city["new_m2"],
                    "receded_m2": city["receded_m2"], "flooded_m2": city["flooded_m2"]}))
        summary = {"interval": index, "time": time, "spinup": spinup, "window_intervals": self.filled,
                   "city": city, "regions": {k: rounded(v) for k, v in regions_out.items()}}
        return summary, events

    def event(self, name, time, index, region, evidence):
        return {"time": time, "interval": index, "query": name,
                "condition": QUERIES[name].format(**asdict(self.config)), "region": region,
                "evidence": {k: round(float(v), 4) for k, v in evidence.items()}}


def rounded(values, digits=4):
    if values is None:
        return None
    return [round(float(v), digits) for v in values]


class AnalysisWriter:
    """Runs FloodAnalysis inside the SFINCS loop and appends its output to disk; keeps only the latest summary."""

    def __init__(self, out, keys, config=QueryConfig()):
        self.analysis = FloodAnalysis(keys, config)
        out.mkdir(parents=True, exist_ok=True)
        (out / "analysis-regions.json").write_text(json.dumps({
            "level": "dong", "source": regions.SOURCE["attribution"], "regions": keys.regions(),
            "queries": {name: text.format(**asdict(config)) for name, text in QUERIES.items()},
            "config": asdict(config), "interval_s": INTERVAL_S, "window_intervals": WINDOW,
            "flood_threshold_m": FLOOD_THRESHOLD_M}, ensure_ascii=False), encoding="utf-8")
        self.summaries = (out / "analysis.ndjson").open("w", encoding="utf-8")
        self.events = (out / "events.ndjson").open("w", encoding="utf-8")
        self.recent_events = deque(maxlen=20)

    def add(self, stats, **kwargs):
        summary, events = self.analysis.add(stats, **kwargs)
        self.summaries.write(json.dumps(summary, ensure_ascii=False, separators=(",", ":")) + "\n")
        self.summaries.flush()
        for event in events:
            self.events.write(json.dumps(event, ensure_ascii=False) + "\n")
            self.recent_events.append(event)
        self.events.flush()
        return summary, events

    def close(self):
        self.summaries.close()
        self.events.close()
