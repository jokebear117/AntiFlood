"""Incremental per-gauge rainfall history at the native ten-minute cadence."""

from collections import deque
import numpy as np

# Summaries for the dashboard only. Neither value selects or changes any physical calculation.
DECAY_FACTOR = 0.8
WINDOW_INTERVALS = 6


class RainHistory:
    def __init__(self, count):
        self.window = deque()
        self.hour_mm = np.zeros(count)
        self.decay_mm = np.zeros(count)

    def add(self, amount_mm):
        if len(self.window) == WINDOW_INTERVALS:
            self.hour_mm -= self.window.popleft()
        # Own the bounded display buffer so it cannot retain the input interval array.
        self.window.append(amount_mm.copy())
        self.hour_mm += amount_mm
        self.decay_mm *= DECAY_FACTOR
        self.decay_mm += amount_mm

    def full_hour_mm(self):
        """The 60-minute sums, or None while fewer than six intervals have been observed."""
        return self.hour_mm if len(self.window) == WINDOW_INTERVALS else None


FLOOD_DEPTH_M = 0.05
RECENT_INTERVALS = 6


class FloodPersistence:
    """Exact per-cell counters over every computed interval since the run started (a landmark window).

    wet counts intervals ending at or above FLOOD_DEPTH_M; after_rain counts those whose gauge had no rain in the
    trailing 60-minute Sliding Window, only once the window holds six observed intervals of the segment (hour_mm is
    None before that); recent keeps the last RECENT_INTERVALS wet flags as bits. Memory stays at
    about 13 bytes per cell however long the stream runs. A DGIM summary would need more bits than this exact
    6-bit window, and no analysis here asks for a long sliding window, so none is kept.
    """

    def __init__(self, size, gauge_count):
        self.wet = np.zeros(size, dtype=np.uint32)
        self.after_rain = np.zeros(size, dtype=np.uint32)
        self.last_wet = np.full(size, -1, dtype=np.int32)
        self.recent = np.zeros(size, dtype=np.uint8)
        self.gauge_rain_mm = np.zeros(gauge_count)
        self.intervals = 0

    def state(self):
        return {"wet": self.wet, "after_rain": self.after_rain, "last_wet": self.last_wet, "recent": self.recent,
                "gauge_rain_mm": self.gauge_rain_mm, "intervals": np.array(self.intervals)}

    def restore(self, arrays):
        for name in ("wet", "after_rain", "last_wet", "recent", "gauge_rain_mm"):
            getattr(self, name)[:] = arrays[name]
        self.intervals = int(arrays["intervals"])

    def add(self, depth, gauge_map, interval_mm, hour_mm, *, wet=None):
        """Count one computed interval; returns (flooded cells, flooded cells whose gauge had no rain for 60 min)."""
        if wet is None:
            wet = depth >= FLOOD_DEPTH_M
        self.wet += wet
        dry = np.zeros_like(wet)
        if hour_mm is not None:
            known = gauge_map >= 0
            dry[known] = hour_mm[gauge_map[known]] == 0
        self.after_rain += wet & dry
        self.last_wet[wet] = self.intervals
        self.recent = ((self.recent << 1) | wet).astype(np.uint8) & ((1 << RECENT_INTERVALS) - 1)
        self.gauge_rain_mm += interval_mm
        self.intervals += 1
        return int(wet.sum()), int((wet & dry).sum())

    def arrays(self, shape):
        return {"wet_intervals": self.wet.reshape(shape), "after_rain_intervals": self.after_rain.reshape(shape),
                "last_wet_interval": self.last_wet.reshape(shape), "recent_wet_bits": self.recent.reshape(shape),
                "gauge_rain_mm": self.gauge_rain_mm, "intervals": np.array(self.intervals),
                "interval_seconds": np.array(600), "flood_depth_m": np.array(FLOOD_DEPTH_M)}


class LogHistogram:
    """Fixed-size running summary of one non-negative measurement (seconds or MB).

    Count, sum, minimum and maximum are exact. Quantiles come from BINS_PER_DECADE log-spaced bins between LOW and
    HIGH, plus one underflow bin (values below LOW, including 0 and small negative clock offsets) and one overflow
    bin. A quantile is the geometric centre of the bin holding the nearest-rank value, clamped to the exact minimum
    and maximum, so its relative error is at most 10**(1 / (2 * BINS_PER_DECADE)) - 1 (5.9%) inside [LOW, HIGH).
    The state is 2 + DECADES * BINS_PER_DECADE integers whatever the stream length.
    """

    LOW = 1e-4
    DECADES = 8
    BINS_PER_DECADE = 20
    HIGH = LOW * 10**DECADES

    def __init__(self, state=None):
        self.bins = np.zeros(self.DECADES * self.BINS_PER_DECADE + 2, dtype=np.int64)
        self.count = 0
        self.total = 0.0
        self.minimum = self.maximum = None
        if state:
            self.bins[:] = state["bins"]
            self.count, self.total, self.minimum, self.maximum = state["count"], state["total"], state["min"], state["max"]

    def add(self, value):
        value = float(value)
        if value < self.LOW:
            index = 0
        elif value >= self.HIGH:
            index = self.bins.size - 1
        else:
            index = 1 + min(int(np.log10(value / self.LOW) * self.BINS_PER_DECADE), self.bins.size - 3)
        self.bins[index] += 1
        self.count += 1
        self.total += value
        self.minimum = value if self.minimum is None else min(self.minimum, value)
        self.maximum = value if self.maximum is None else max(self.maximum, value)

    def quantile(self, q):
        if not self.count:
            return None
        rank = max(1, int(np.ceil(q * self.count)))
        index = int(np.searchsorted(np.cumsum(self.bins), rank))
        if index == 0:
            return self.minimum
        if index == self.bins.size - 1:
            return self.maximum
        centre = self.LOW * 10 ** ((index - 0.5) / self.BINS_PER_DECADE)
        return float(min(max(centre, self.minimum), self.maximum))

    def summary(self):
        if not self.count:
            return None
        return {"count": self.count, "mean": self.total / self.count, "min": self.minimum, "max": self.maximum,
                "median_approx": self.quantile(0.5), "p95_approx": self.quantile(0.95)}

    def state(self):
        return {"bins": self.bins.tolist(), "count": self.count, "total": self.total, "min": self.minimum,
                "max": self.maximum}


class StreamStats:
    """Incremental totals of a stream consumer; no per-interval value is kept, so memory does not grow with length."""

    MEASURES = ("calculation", "storage", "e2e_scheduled", "e2e_received", "queue_wait", "persistence", "lateness",
                "rss_mb")
    COUNTS = ("received", "computed", "queue_max", "substituted", "deadline_misses", "gaps")

    def __init__(self, state=None):
        state = state or {}
        self.measures = {name: LogHistogram((state.get("measures") or {}).get(name)) for name in self.MEASURES}
        self.counts = {name: int((state.get("counts") or {}).get(name, 0)) for name in self.COUNTS}
        self.span = dict(state.get("span") or {})

    def add(self, record, deadline_seconds=None):
        self.counts["received"] += 1
        self.measures["lateness"].add(record["sent_at"] - record["scheduled_at"])
        self.span.setdefault("first_received", record["received_at"])
        self.span["last_received"] = record["received_at"]
        if record["gap"]:
            self.counts["gaps"] += 1
            return
        self.counts["computed"] += 1
        self.counts["queue_max"] = max(self.counts["queue_max"], record["queue_length_after_put"])
        self.counts["substituted"] += len(record["missing"])
        e2e = record["published_at"] - record["scheduled_at"]
        if deadline_seconds and e2e > deadline_seconds:
            self.counts["deadline_misses"] += 1
        for name, value in (("calculation", record["calculation_seconds"]), ("storage", record["storage_seconds"]),
                            ("e2e_scheduled", e2e), ("e2e_received", record["published_at"] - record["received_at"]),
                            ("queue_wait", record["dequeued_at"] - record["queued_at"]),
                            ("persistence", record["persistence_update_seconds"]), ("rss_mb", record["rss_mb"])):
            self.measures[name].add(value)
        self.span.setdefault("first_dequeued", record["dequeued_at"])
        self.span["last_published"] = record["published_at"]
        self.span.setdefault("rss_first", record["rss_mb"])
        self.span["rss_last"] = record["rss_mb"]

    def state(self):
        return {"measures": {name: m.state() for name, m in self.measures.items()}, "counts": dict(self.counts),
                "span": dict(self.span)}


def exact_summary(values):
    """Exact offline statistics of values read back from metrics.ndjson, for reported results."""
    data = np.asarray(values, dtype=np.float64)
    if not data.size:
        return None
    return {"count": int(data.size), "median": float(np.median(data)), "p95": float(np.quantile(data, 0.95)),
            "max": float(data.max()), "min": float(data.min()), "mean": float(data.mean())}
