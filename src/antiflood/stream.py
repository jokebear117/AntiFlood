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
