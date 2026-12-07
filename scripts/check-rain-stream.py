"""Check bounded rainfall ownership without changing the serving process.

Run from the repository root: python scripts/check-rain-stream.py
This checks rainfall ingestion and UI summaries, not native physics or performance.
"""

import gc
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import weakref

import numpy as np

from antiflood.data import INTERVAL, RAIN_START, YEAR_END, YEAR_START, load_scenarios
from antiflood.rainfall import DTYPE, QUALITY
from antiflood.stream import RainHistory


def check():
    with TemporaryDirectory() as temporary:
        dataset = Path(temporary)
        path = dataset / "processed/rainfall/test.npy"
        path.parent.mkdir(parents=True)
        rows = np.zeros(((YEAR_END - YEAR_START) // INTERVAL, 2), dtype=DTYPE)
        rows["mm"] = np.nan
        first = (RAIN_START - YEAR_START) // INTERVAL
        rows["mm"][first:first + 3] = [[1, 2], [3, np.nan], [4, 5]]
        rows["quality"][first:first + 3] = [[1, 1], [2, 0], [1, 5]]
        def write():
            np.save(path, rows)
            (dataset / "manifest.json").write_text(json.dumps({"rainfall": {
                "schema": 1, "station_codes": ["a", "b"], "quality": QUALITY,
                "path": path.relative_to(dataset).as_posix(), "sha256": sha256(path.read_bytes()).hexdigest(),
            }}))

        write()
        gauges = [("a",), ("b",)]
        scenarios = load_scenarios(dataset, gauges)
        assert len(scenarios) == 2
        assert all(item.interval_count == 1 for item in scenarios)
        assert scenarios[0].start.minute == 20  # Largest peak remains the default.
        reader = scenarios[0].iter_intervals()
        interval = next(reader)
        np.testing.assert_array_equal(interval.gauge_mm, [4, 5])
        assert interval.quality == (1, 5) and interval.substituted == (1,)
        history = RainHistory(2)
        history.add(interval.gauge_mm)
        reference = weakref.ref(interval.gauge_mm)
        del interval
        gc.collect()
        assert reference() is None, "Reader/history retained the processed input array"
        reader.close()
        assert reader.gi_frame is None, "Rainfall reader did not close on cancellation"
        for _ in range(6):
            history.add(np.zeros(2))
        assert len(history.window) == 6
        np.testing.assert_array_equal(history.hour_mm, [0, 0])
        np.testing.assert_allclose(history.decay_mm, np.array([4, 5]) * 0.8 ** 6)

        for label, amount, quality in (
            ("negative", -1, 1), ("nonfinite", np.inf, 1), ("unflagged value", 1, 0),
            ("missing value marked as observed", np.nan, 1), ("unknown quality", 1, 255),
        ):
            rows[first, 0] = (amount, quality)
            write()
            try:
                load_scenarios(dataset, gauges)
            except ValueError:
                pass
            else:
                raise AssertionError(f"Accepted {label} rainfall")
    return {"scenario_gaps_and_peak": True, "processed_input_released": True,
            "cancel_closes_reader": True, "bounded_ui_hour_and_decay": True,
            "invalid_amounts_and_quality_rejected": True}


if __name__ == "__main__":
    print(json.dumps(check(), indent=2))
