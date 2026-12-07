"""Compare a stream run's incremental flood counters (persistence.npz) with one pass over its stored frames.

Run from the repository root in WSL, for a stream run saved with --save-every 1:
    python scripts/check-persistence.py outputs/frames/<run id>
The pass recomputes the 60-minute rain sum from the stored per-interval rain, not from the running sum.
"""
import json
import sys
from pathlib import Path

import numpy as np

from antiflood.experiment_windows import require_completed_window

run = Path(sys.argv[1])
experiment = require_completed_window(json.loads((run / "run.json").read_text(encoding="utf-8")))
valid = np.load(run / "valid.npy")
gauges = np.load(run / "gauge_map.npy")
known = gauges >= 0
frames = sorted(run.glob("[0-9][0-9][0-9][0-9][0-9].json"))
if len(frames) != experiment["interval_count"]:
    raise ValueError("Stream mining verification requires one saved frame per configured interval.")

wet = np.zeros(valid.shape, np.int64)
after = np.zeros(valid.shape, np.int64)
last = np.full(valid.shape, -1, np.int64)
recent = np.zeros(valid.shape, np.int64)
window = []
after_by_index = []
warmup_after = 0
near_threshold = 0
total_bytes = 0
for i, path in enumerate(frames):
    meta = json.loads(path.read_text(encoding="utf-8"))
    with np.load(path.with_suffix(".npz")) as arrays:
        depth = arrays["depth"]
    total_bytes += depth[valid].nbytes
    rain = np.asarray(meta["rain_interval_mm"], dtype=np.float64)
    window.append(rain)
    hour = np.sum(window[-6:], axis=0)  # recomputed from the full rain history, not the running sum
    flooded = depth >= 0.05
    near_threshold += int((np.abs(depth[valid].astype(np.float64) - 0.05) < 1e-6).sum())
    dry = np.zeros_like(flooded)
    dry[known] = hour[gauges[known]] == 0
    wet += flooded
    hit = flooded & dry
    if i < 5:
        # Before six intervals fill the window the consumer makes no dry call; count what an unguarded rule would add.
        warmup_after += int(hit.sum())
        hit[:] = False
    after += hit
    after_by_index.append(int(hit.sum()))
    last[flooded] = i
    recent = ((recent << 1) | flooded) & 63

with np.load(run / "persistence.npz") as p:
    stored = {k: p[k] for k in p.files}

def diff(a, b):
    return int((a[valid] != b[valid]).sum())

state_bytes = sum(stored[k][valid].nbytes for k in ("wet_intervals", "after_rain_intervals", "last_wet_interval", "recent_wet_bits"))
print(json.dumps({
    "experiment_window": experiment["id"],
    "frames": len(frames), "counter_intervals": int(stored["intervals"]), "valid_cells": int(valid.sum()),
    "mismatched_cells": {"wet": diff(wet, stored["wet_intervals"]), "after_rain": diff(after, stored["after_rain_intervals"]),
                         "last_wet": diff(last, stored["last_wet_interval"]), "recent_bits": diff(recent, stored["recent_wet_bits"])},
    "cells_within_1e-6_of_5cm_in_float32_frames": near_threshold,
    "total_wet_cell_intervals": int(wet.sum()), "total_after_rain_cell_intervals": int(after.sum()),
    "unguarded_after_rain_in_first_5_intervals": warmup_after,
    "first_interval_with_after_rain": next((i for i, v in enumerate(after_by_index) if v), None),
    "summary_state_bytes": int(state_bytes), "bytes_per_cell": state_bytes / int(valid.sum()),
    "stored_float32_depth_bytes": int(total_bytes),
    "gauge_rain_equal": bool(np.allclose(np.sum(window, axis=0), stored["gauge_rain_mm"])),
}, indent=2))
