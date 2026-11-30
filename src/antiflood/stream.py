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


FLOOD_DEPTH_M = 0.05
RECENT_INTERVALS = 6


class FloodPersistence:
    """Exact per-cell counters over every computed interval since the run started (a landmark window).

    wet counts intervals ending at or above FLOOD_DEPTH_M; after_rain counts those whose gauge had no rain in the
    trailing 60-minute Sliding Window; recent keeps the last RECENT_INTERVALS wet flags as bits. Memory stays at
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

    def add(self, depth, gauge_map, interval_mm, hour_mm):
        """Count one computed interval; returns (flooded cells, flooded cells whose gauge had no rain for 60 min)."""
        wet = depth >= FLOOD_DEPTH_M
        self.wet += wet
        dry = np.zeros_like(wet)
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
