"""Manage the dashboard's Producer and Consumer processes and read their committed results."""

import json
import logging
import os
import signal
import subprocess
import sys
from threading import Condition, Event, Thread
from time import monotonic, time
from types import SimpleNamespace
from uuid import uuid4
from zipfile import BadZipFile

import numpy as np
from rasterio import Affine
import shapefile

from . import comparison, history, observed
from .data import ROOT

LOG = logging.getLogger("antiflood.dashboard_runs")
STARTUP_TIMEOUT = 60
STOP_TIMEOUT = 20


class RunConflict(Exception):
    pass


class DashboardRuns:
    def __init__(self, output, dataset):
        self.output = output
        self.dataset = dataset
        self.condition = Condition()
        self.cancelled = Event()
        self.worker = None
        self.producer = None
        self.status = "ready"
        self.error = self.scenario = self.settings = self.speed = None
        self.run_id = self.stream_id = self.phase = None

    def start(self, scenario, settings, mode, speed):
        with self.condition:
            if self.worker and self.worker.is_alive():
                raise RunConflict("Stop the current simulation before starting another.")
            self.cancelled.clear()
            self.status, self.error = "running", None
            self.scenario, self.settings, self.speed = scenario, settings, speed
            self.run_id = self.stream_id = self.phase = None
            self.worker = Thread(target=self._run, args=(mode,), name="dashboard-stream", daemon=True)
            self.worker.start()
            return self.state()

    def pause(self):
        with self.condition:
            if self.status != "running":
                raise RunConflict("Only a running simulation can be paused.")
            if self.producer and self.producer.poll() is None:
                self.producer.send_signal(signal.SIGSTOP)
            self.status = "paused"
            return self.state()

    def resume(self):
        with self.condition:
            if self.status != "paused":
                raise RunConflict("Only a paused simulation can be resumed.")
            if self.producer and self.producer.poll() is None:
                self.producer.send_signal(signal.SIGCONT)
            self.status = "running"
            self.condition.notify_all()
            return self.state()

    def reset(self):
        with self.condition:
            self.cancelled.set()
            self.condition.notify_all()
            worker = self.worker
        if worker:
            worker.join()
        with self.condition:
            self.worker = None
            self.status = "ready"
            self.error = self.scenario = self.settings = self.speed = None
            self.run_id = self.stream_id = self.phase = None
            return self.state()

    def _directory(self):
        directory = self.output / "frames" / self.run_id if self.run_id else None
        return directory if directory and (directory / "run.json").is_file() else None

    def state(self):
        with self.condition:
            directory = self._directory()
            count = history.frame_count(directory) if directory else 0
            info = history.read_metadata(directory) if directory else {}
            latest = history.read_frame(directory, f"{count - 1:05d}", history.frame_comparisons(directory, info)) if count else {}
            return {
                "status": self.status, "mode": self.phase, "settings": self.settings, "speed": self.speed,
                "scenario_id": self.scenario.id if self.scenario else None,
                "run_id": directory.name if directory else None, "stream_id": self.stream_id,
                "reference_id": info.get("reference_id"),
                "progress": count / self.scenario.interval_count if self.scenario else 0,
                "simulated_time_utc": latest.get("time"), "latest_frame_id": latest.get("id"),
                "latest_frame": latest, "frame_count": count, "frame_source": "computed" if latest else None,
                "active_block_ratio": latest.get("active_block_ratio"), "max_depth_m": latest.get("max_depth_m"),
                "error": self.error,
            }

    def list_frames(self, offset):
        with self.condition:
            directory = self._directory()
            if not directory:
                return {"run_id": None, "frames": []}
            return {"run_id": directory.name, "frames": history.list_frames(directory, offset=offset)}

    def present_run(self, run_id, info):
        with self.condition:
            if run_id == self.run_id:
                return {**info, "scenario": self.scenario.summary(), "settings": self.settings,
                        "speed": self.speed, "status": self.status}
        if info.get("status") in ("running", "paused"):
            return {**info, "status": "interrupted"}
        return info

    def _run(self, mode):
        reference = None
        directory = stage = None
        try:
            for current in ("fair", "optimized") if mode == "compare" else (mode,):
                run_id = uuid4().hex
                directory = self.output / "frames" / run_id
                with self.condition:
                    self.phase, self.run_id, self.stream_id = current, run_id, None
                stage = self._run_pair(current, run_id)
                if self.cancelled.is_set():
                    self._finalize_run(directory, "stopped" if stage != "completed" else stage)
                    return
                if stage != "completed":
                    raise RuntimeError(f"Stream finished with status {stage}.")
                self._finalize_run(directory, stage)
                if current == "fair":
                    reference = directory
                elif reference:
                    self._link_comparison(reference, directory)
            with self.condition:
                self.status = "completed"
        except Exception:
            LOG.exception("Dashboard stream failed (run %s, stream %s)", self.run_id, self.stream_id)
            if directory:
                try:
                    self._finalize_run(directory, "stopped" if stage == "input_gap" else "error")
                except (OSError, ValueError):
                    LOG.exception("Could not save the final run status")
            with self.condition:
                self.status = "error"
                self.error = ("Rainfall is missing. The last calculated state was kept." if stage == "input_gap"
                              else "The simulation stopped unexpectedly. Check the local server log.")

    def _run_pair(self, mode, run_id):
        stage_logs = self.output / "dashboard" / run_id
        stage_logs.mkdir(parents=True)
        env = os.environ.copy()
        env.update(
            ANTIFLOOD_DATASET=str(self.dataset), ANTIFLOOD_OUTPUT=str(self.output),
            PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT / "src"), env.get("PYTHONPATH")))),
        )
        settings = self.settings
        consumer_args = [
            "--port", "0", "--run-id", run_id, "--mode", mode, "--save-every", "1",
            "--threads", str(settings["threads"]), "--bounds", *map(str, settings["bounds"]),
            "--drain-mm-h", str(settings["drain_mm_h"]), "--drainage", settings["drainage"],
            "--boundary", settings["boundary"], "--drainage-scale", str(settings["drainage_scale"]),
        ]
        producer = None
        consumer_log = stage_logs / "consumer.log"
        with consumer_log.open("wb") as consumer_out, (stage_logs / "producer.log").open("wb") as producer_out:
            consumer = self._spawn("consumer", consumer_args, consumer_out, env)
            ready = None
            try:
                ready = self._await_listener(consumer, consumer_log)
                if not ready:
                    return "stopped"
                with self.condition:
                    self.stream_id = ready["stream_id"]
                    self.condition.wait_for(lambda: self.status != "paused" or self.cancelled.is_set())
                    if self.cancelled.is_set():
                        return "stopped"
                    producer_args = [
                        "--port", str(ready["port"]), "--start", self.scenario.start.isoformat(),
                        "--end", self.scenario.end.isoformat(), "--speed", str(self.speed),
                        "--expected-rainfall-sha256", self.scenario.rainfall_sha256,
                        "--log", str(stage_logs / "sent.ndjson"),
                    ]
                    producer = self.producer = self._spawn("producer", producer_args, producer_out, env)
                producer_exited = None
                while consumer.poll() is None:
                    if self.cancelled.wait(0.1):
                        return "stopped"
                    if producer.poll() is not None:
                        producer_exited = producer_exited or monotonic()
                        if producer.returncode != 0 and monotonic() - producer_exited > STOP_TIMEOUT:
                            break
                status_file = self.output / "streams" / ready["stream_id"] / "stream.json"
                status = json.loads(status_file.read_text(encoding="utf8")) if status_file.is_file() else {}
                if self.cancelled.is_set():
                    return "stopped"
                if consumer.returncode == 0 and status.get("status") == "completed":
                    with self.condition:
                        if self.status == "paused":
                            producer.send_signal(signal.SIGCONT)
                    try:
                        if producer.wait(timeout=STOP_TIMEOUT) == 0:
                            return "completed"
                    except subprocess.TimeoutExpired:
                        pass
                return status.get("status") if status.get("status") in ("input_gap", "error") else "error"
            finally:
                # Let Consumer commit the last completed interval before ending the sender.
                try:
                    self._terminate(consumer)
                finally:
                    try:
                        if producer is not None:
                            self._terminate(producer, may_be_paused=True)
                    finally:
                        with self.condition:
                            self.producer = None
                        if ready:
                            self._finalize_stream_status(ready["stream_id"], consumer.returncode)

    def _finalize_stream_status(self, stream_id, returncode):
        path = self.output / "streams" / stream_id / "stream.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if state.get("status") in ("waiting", "running"):
                stopped = self.cancelled.is_set()
                state.update(
                    status="stopped" if stopped else "error",
                    error=None if stopped else f"Consumer exited unexpectedly ({returncode}).",
                    updated_at=time(),
                )
                history.write_json(path, state)
        except (OSError, ValueError):
            LOG.exception("Could not finalize the status of stream %s", stream_id)

    @staticmethod
    def _spawn(module, args, output, env):
        return subprocess.Popen(
            [sys.executable, "-m", f"antiflood.{module}", *args],
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, cwd=ROOT, env=env,
        )

    def _await_listener(self, process, log):
        deadline = monotonic() + STARTUP_TIMEOUT
        with log.open("rb") as output:
            while not self.cancelled.is_set():
                while True:
                    offset = output.tell()
                    line = output.readline()
                    if not line.endswith(b"\n"):
                        output.seek(offset)
                        break
                    try:
                        message = json.loads(line)
                    except (UnicodeError, ValueError):
                        continue
                    if isinstance(message, dict) and {"stream_id", "port", "listening"} <= message.keys():
                        return message
                if process.poll() is not None:
                    raise RuntimeError(f"Consumer exited before opening its listener. See {log}")
                if monotonic() > deadline:
                    raise TimeoutError(f"Consumer did not open its listener within {STARTUP_TIMEOUT}s. See {log}")
                self.cancelled.wait(0.1)
        return None

    @staticmethod
    def _terminate(process, *, may_be_paused=False):
        if process.poll() is not None:
            return
        process.terminate()
        if may_be_paused:
            process.send_signal(signal.SIGCONT)
        try:
            process.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def _finalize_run(self, directory, status):
        path = directory / "run.json"
        if not path.is_file():
            return
        info = history.read_metadata(directory)
        info.update(scenario=self.scenario.summary(), settings=self.settings, speed=self.speed, status=status)
        stream = self.output / "streams" / info["stream_id"] / "stream.json"
        if stream.is_file():
            summary = json.loads(stream.read_text(encoding="utf8")).get("summary", {})
            info["elapsed_seconds"] = summary.get("wall_seconds")
            storage = summary.get("storage_s") or {}
            info["storage_seconds"] = storage["mean"] * storage["count"] if storage.get("mean") is not None else None
        maximum_path = directory / "maximum.npz"
        if status == "completed" and maximum_path.is_file():
            valid = np.load(directory / "valid.npy", mmap_mode="r")
            grid = SimpleNamespace(valid=valid, affine=Affine(*info["map"]["grid_transform"]),
                                   wgs_bounds=info["map"]["bounds"])
            try:
                with np.load(maximum_path) as maximum:
                    info["observed_overlap"] = observed.observed_overlap(self.dataset, grid, maximum["depth"])
            except (OSError, ValueError, BadZipFile, shapefile.ShapefileException) as exc:
                LOG.warning("Observed footprint unavailable (%s)", type(exc).__name__)
        history.write_json(path, info)

    def _link_comparison(self, reference, optimized):
        began = monotonic()
        ref, ref_frames = history.read_run(reference.parent, reference.name)
        opt, opt_frames = history.read_run(optimized.parent, optimized.name)
        if (ref["conditions"] != opt["conditions"] or ref["scenario"] != opt["scenario"]
                or ref["block_cells"] != opt["block_cells"]
                or len(ref_frames) != len(opt_frames) or len(ref_frames) != self.scenario.interval_count):
            raise ValueError("Comparison requires matching inputs and calculation settings.")
        valid = np.load(optimized / "valid.npy", mmap_mode="r")
        if not np.array_equal(valid, np.load(reference / "valid.npy", mmap_mode="r")):
            raise ValueError("Comparison requires matching grid masks.")
        result = {}
        for match, frame in zip(ref_frames, opt_frames, strict=True):
            if self.cancelled.is_set():
                return
            if (match["time"] != frame["time"] or match["worker_count"] != frame["worker_count"]):
                raise ValueError("Comparison requires the same interval times and worker counts.")
            stem = frame["id"].rsplit("_", 1)[1]
            result[stem] = {
                "reference_frame_id": match["id"],
                "comparison": {
                    **comparison.accuracy(history.load_depth(reference, stem), history.load_depth(optimized, stem), valid),
                    **comparison.performance(match, frame),
                    "reference_seconds": match["calculation_seconds"],
                    "reference_cell_updates": match["cumulative_cell_updates"],
                    "reference_flux_updates": match.get("cumulative_flux_updates"),
                },
            }
        history.write_json(optimized / "comparison.json", result)
        opt.update(reference_id=reference.name, reference_reused=False, comparison_seconds=monotonic() - began,
                   performance=comparison.performance(ref, opt))
        history.write_json(optimized / "run.json", opt)

