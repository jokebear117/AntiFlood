"""Regression checks for replay evidence. No model, network, or downloaded data needed."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from antiflood.sfincs_v2 import dashboard_api
from antiflood.sfincs_v2.briefing import PENDING
from antiflood.sfincs_v2.rainfall import RainfallPartitioner, SurfaceTable
from antiflood.sfincs_v2.stream_analysis import wet_pixels
from antiflood.sfincs_v2.rain_stream import RainStream
from antiflood.sfincs_v2.run import run_event

latency = runpy.run_path(str(Path(__file__).with_name("stream-latency.py")))


class StreamResults(unittest.TestCase):
    def test_run_id_is_exclusive_before_model_setup(self):
        with tempfile.TemporaryDirectory() as root:
            sentinel = Path(root) / "final_extreme/model/original"
            sentinel.parent.mkdir(parents=True)
            sentinel.touch()
            with self.assertRaises(FileExistsError):
                run_event("unused", out_root=root, run_id="final_extreme")
            self.assertTrue(sentinel.exists())
            with self.assertRaises(ValueError):
                RainStream(Path(root), queue_size=0)

    def test_compare_requires_every_interval_and_station(self):
        with tempfile.TemporaryDirectory() as root:
            run, ref = Path(root) / "tcp", Path(root) / "direct"
            step = timedelta(minutes=10)
            ends = [datetime.fromisoformat("2022-08-07T22:20+09:00") + i * step for i in range(2)]
            header = "end_kst,flooded_area_m2,qext_m3\n"
            first, last = [f"{t.isoformat()},6.25,1\n" for t in ends]
            inputs = [{"label": (t - step).isoformat(), "start_s": i * 600, "end_s": (i + 1) * 600,
                       "gauge_mm": [0] * 47, "quality": [1] * 47} for i, t in enumerate(ends)]
            for directory in (run, ref):
                directory.mkdir()
                (directory / "budgets.csv").write_text(header + first + last)
                (directory / "forcing.ndjson").write_text("\n".join(map(json.dumps, inputs)))
            compare = latency["compare_direct"]
            self.assertEqual(compare(run, ref, ends)["identical_gauge_values_and_flags"], 94)
            for rows in (first, first + first, last + first, first + last + last, first + last.replace("6.25", "nan")):
                (ref / "budgets.csv").write_text(header + rows)
                with self.assertRaises(ValueError):
                    compare(run, ref, ends)
            (ref / "budgets.csv").write_text(header + first + last)
            inputs[1]["quality"][0] = 5
            (ref / "forcing.ndjson").write_text("\n".join(map(json.dumps, inputs)))
            with self.assertRaises(ValueError):
                compare(run, ref, ends)

    def test_fifo_includes_wait_and_recovers(self):
        # At t=0,6,12,18 finish at 9,16,18,19. A deadline tie is on time.
        trial = latency["replay"]([9, 7, 2, 1], 6)
        self.assertEqual(trial["missed"], 2)
        self.assertEqual(trial["arrival_to_publish_s"]["max"], 10)
        self.assertEqual(trial["last_delay_s"], 1)

    def test_time_and_sequence_checks(self):
        raw = Path(__file__).resolve().parents[1] / "docs/results/sfincs-v2/stream-dashboard-eval-extreme-reference.ndjson"
        rows = [json.loads(line) for line in raw.read_bytes().splitlines()[:2]]
        start = datetime.fromisoformat(rows[0]["interval_start"])
        event = datetime.fromisoformat(rows[1]["interval_start"])
        end = datetime.fromisoformat(rows[1]["interval_end"])
        measure = latency["measure"]
        self.assertEqual(measure(rows, start, event, end, [])["phases"]["event"]["count"], 1)
        for bad in (rows[:1], rows[::-1], [rows[0], rows[0]], [rows[0], dict(rows[1], published_at=0)]):
            with self.assertRaises(ValueError):
                measure(bad, start, event, end, [])


class OnlineUpdate(unittest.TestCase):
    def test_zero_rain_is_not_zero_infiltration(self):
        surfaces = SurfaceTable.uniform(2, 900, "wetland")
        partition = RainfallPartitioner(surfaces, np.array([[0], [1]]), np.ones((2, 1)))
        partition.step([20, 0])
        _, budget = partition.step([0, 0])
        self.assertGreater(budget["infiltration_m3"], 0)
        self.assertAlmostEqual(budget["micro_storage_change_m3"], -budget["infiltration_m3"])
        for _ in range(10):
            partition.step([0, 0])
        stored = partition.state()
        q, budget = partition.step([0, 0])
        self.assertFalse(q.any() or any(budget.values()))
        np.testing.assert_array_equal(partition.storage, stored)
        self.assertTrue(stored.any())  # impervious classes can retain water
        self.assertGreater(partition.step([0, 20])[0][1], 0)

    def test_lowest_pixel_filter_keeps_threshold_ties(self):
        dep = np.tile(np.array([0, 0, 1, np.inf], dtype=np.float32), (20_005, 1))
        for dtype in (np.float32, np.float64):
            zs = np.ones(len(dep), dtype=dtype)
            zs[:4] = [0.05, 0.049, 1.05, np.nan]
            dense = (dep <= (zs[:, None] - 0.05)).sum(axis=1)
            np.testing.assert_array_equal(wet_pixels(dep, zs), dense)

    def test_briefing_respects_published_and_visible_time(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / "runs/dashboard-test"
            index = directory / "dashboard/index.json"
            index.parent.mkdir(parents=True)
            log = directory / "briefing.ndjson"
            first, second = "2022-08-08T08:40:00+09:00", "2022-08-08T08:50:00+09:00"
            def publish(*times):
                index.write_text(json.dumps({"total": 2, "frames": [{"time": t} for t in times]}))
            def append(record, end="\n"):
                with log.open("a") as out:
                    out.write(json.dumps(record) + end)
            publish(first)
            simulation = dashboard_api.LiveSimulation(Path(root), Path(root))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(sfincs_live=simulation)))
            def read(until=None):
                return dashboard_api.briefing(request, "live", directory.name, until)
            for t in (first, second):
                append({"kind": "detections", "time": t, "detections": [{"time": t, "type": "rise"}]})
            (directory / PENDING).write_text(second)
            self.assertEqual(read(second)["event_count"], 1)
            self.assertFalse(read()["pending"])
            late = {"kind": "analysis", "time": first, "interval": 1, "source": "program", "overview": {},
                    "outlook": {"valid_until": second}, "aggregate": {}, "developments": []}
            append(late, end="")
            self.assertIsNone(read()["briefing"])
            with log.open("a") as out:
                out.write("\n")
            self.assertEqual(read()["briefing"]["time"], first)
            publish(first, second)
            self.assertTrue(read()["pending"])
            self.assertEqual(read()["event_count"], 2)
            self.assertEqual(read("2022-08-07T23:40:00Z")["event_count"], 1)
            self.assertEqual(read()["event_count"], 2)


if __name__ == "__main__":
    unittest.main()
