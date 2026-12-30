"""Regression checks for replay evidence. No model, network, or downloaded data needed."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from antiflood.sfincs_v2 import dashboard_api
from antiflood.sfincs_v2.dashboard import FrameGrid, dong_history, new_flood_count, read_analysis
from antiflood.sfincs_v2.briefing import PENDING
from antiflood.sfincs_v2.rainfall import RainfallPartitioner, SurfaceTable
from antiflood.sfincs_v2.stream_analysis import PIXEL_M2, overlap, wet_pixels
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
        phase = measure(rows, start, event, end, [])["phases"]["event"]
        self.assertEqual(phase["count"], 1)
        self.assertEqual(phase["components_s"]["display"]["mean"], round(rows[1]["display_s"], 3))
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

    def test_city_counts_drive_both_the_map_and_region_totals(self):
        # Engine order differs from raster order and two active cells are outside Seoul.
        location = (np.array([1, 0, 1, 0, 1, 0]), np.array([0, 0, 1, 1, 2, 2]))
        cells = np.array([0, 2, 3, 5])
        before = np.array([144, 0, 3, 7], dtype=np.uint8)
        now = np.array([0, 144, 3, 8], dtype=np.uint8)
        keys = SimpleNamespace(size=2, key=np.array([0, 0, 1, 1]))
        result = overlap(keys, before, now, np.array([144, 10]) * PIXEL_M2, np.array([144, 11]) * PIXEL_M2)
        np.testing.assert_array_equal(result, [[0, 10], [288, 11], [144, 1], [144, 0]])
        grid = SimpleNamespace(valid=np.ones((2, 3), dtype=bool), affine=None)
        with patch("antiflood.sfincs_v2.dashboard.array_png", side_effect=lambda raster, *_: raster):
            live = FrameGrid.change_png(grid, before, now, location=location, cells=cells)
            np.testing.assert_array_equal(live, [[0, 0, 1], [-1, 1, 0]])
            replay = FrameGrid.change_png(grid, np.array([[0, 3, 7], [144, 0, 0]]) / 144,
                                         np.array([[0, 3, 8], [0, 144, 0]]) / 144)
            np.testing.assert_array_equal(live, replay)

    def test_analysis_offsets_follow_complete_rows_and_file_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            path = directory / "analysis.ndjson"
            (directory / "analysis-regions.json").write_text('{"regions":[]}')
            first = '{"interval":0,"name":"공항동"}\r\n'
            second = '{"interval":1,"name":"내곡동"}\n'
            path.write_bytes((first + second).encode()[:-4])
            self.assertIsNone(read_analysis(directory, 1))
            self.assertEqual(read_analysis(directory)["name"], "공항동")
            with path.open("ab") as out:
                out.write(second.encode()[-4:])
            self.assertEqual(read_analysis(directory)["name"], "내곡동")
            self.assertEqual(read_analysis(directory, 0)["name"], "공항동")
            replacement = directory / "new"
            replacement.write_text('{"interval":0,"name":"replaced record"}\n' + second, encoding="utf-8")
            replacement.replace(path)
            self.assertEqual(read_analysis(directory, 0)["name"], "replaced record")
            path.write_text('{"interval":0}\n')
            self.assertIsNone(read_analysis(directory, 1))
            self.assertEqual(read_analysis(directory)["interval"], 0)

    def test_history_is_bounded_by_dong_time_and_phase(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            start = datetime.fromisoformat("2022-08-08T12:00:00+09:00")
            (directory / "analysis-regions.json").write_text('{"regions":[{"code":"a"},{"code":"b"}]}')
            rows = [dict(time=(start + i * timedelta(minutes=10)).isoformat(), interval=i, spinup=i < 2,
                         regions={"flooded_m2": [123, i * 6.25]}) for i in range(12)]
            path = directory / "analysis.ndjson"
            path.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"interval":12')
            self.assertEqual(len(dong_history(directory, 2, "b")["points"]), 1)
            self.assertEqual([r["flooded_m2"] for r in dong_history(directory, 10, "b")["points"]],
                             [i * 6.25 for i in range(4, 11)])
            self.assertEqual(dong_history(directory, 7, "b")["points"][-1]["time"], rows[7]["time"])
            self.assertIsNone(dong_history(directory, 12, "a"))
            self.assertIsNone(dong_history(directory, 11, "c"))
            rows[5]["time"] = rows[4]["time"]
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            self.assertIsNone(dong_history(directory, 7, "b"))

    def test_new_flood_events_use_recorded_query_and_matching_frame(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            path = directory / "events.ndjson"
            when = "2022-08-08T18:00:00+09:00"
            event = {"interval": 262, "time": "2022-08-08T09:00:00Z", "query": "new_flooding"}
            self.assertIsNone(new_flood_count(directory, 262, when))
            path.write_text(json.dumps({**event, "query": "rapid_growth"}) + "\n" + json.dumps(event))
            self.assertEqual(new_flood_count(directory, 262, when), 0)
            with path.open("a") as out:
                out.write("\n" + json.dumps({**event, "interval": 263}) + "\n")
            self.assertEqual(new_flood_count(directory, 262, when), 1)
            self.assertEqual(new_flood_count(directory, 262, "2022-08-08T18:10:00+09:00"), 0)
            path.write_text("")
            self.assertEqual(new_flood_count(directory, 262, when), 0)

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
            (directory / "analysis-regions.json").write_text('{"regions":[]}')
            (directory / "analysis.ndjson").write_text('{"interval":0}\n{"interval":1}\n')
            with (directory / "events.ndjson").open("w") as events:
                events.write(json.dumps({"time": first}) + "\n" + json.dumps({"time": second}) + "\n{")
            self.assertEqual(dashboard_api.analysis(request, "live", directory.name)["interval"], 0)
            with patch.object(dashboard_api, "dong_history") as history:
                with self.assertRaises(dashboard_api.HTTPException) as unpublished:
                    dashboard_api.history(request, "live", directory.name, 1, "a")
                self.assertEqual(unpublished.exception.status_code, 404)
                history.assert_not_called()
            with self.assertRaises(dashboard_api.HTTPException) as rejected:
                dashboard_api.analysis(request, "live", directory.name, 1)
            self.assertEqual(rejected.exception.status_code, 404)
            self.assertEqual(dashboard_api.events(request, "live", directory.name, second), [{"time": first}])
            publish(first, second)
            self.assertEqual(dashboard_api.analysis(request, "live", directory.name)["interval"], 1)
            self.assertEqual(len(dashboard_api.events(request, "live", directory.name)), 2)
            publish(first)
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
