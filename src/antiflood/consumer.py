"""Receive a Historical Stream Replay over TCP, queue it in a bounded queue, and advance the physics.

    python -m antiflood.consumer --mode optimized --queue 4
    python -m antiflood.producer --start 2022-08-07T22:10 --end 2022-08-09T07:10 --speed 60

A receiver thread reads NDJSON, validates order and values, and blocks on a full queue; blocked reads fill the
small socket buffers, which blocks the producer (lossless backpressure). The main thread takes one interval
at a time, applies the explicit missing-reading policy (nearest reporting gauge for at most
MAX_SUBSTITUTED_GAUGES gauges, otherwise a gap that ends the segment), runs Reference or Optimized, and
publishes the frame in the dashboard's saved-run format. Every timestamp of the path is recorded.
"""

import argparse
from array import array
from collections import deque
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import queue
import resource
import signal
import socket
from threading import Event, Thread
import time
from uuid import uuid4

import numpy as np

from . import history
from .data import (INTERVAL, KST, MAX_SUBSTITUTED_GAUGES, RainInterval, ROOT, dataset_dir, fill_missing, load_gauges,
                   load_grid, nearest_gauge_order, parse_utc, utc)
from .frames import MapRasters
from .producer import SOCKET_BUFFER_BYTES
from .replay import CALCULATION, gauge_list, publish_frame
from .simulation import BLOCK_CELLS, MODES, NativeEngine, SimulationSession
from .stream import FloodPersistence
from .tiles import TileGrid

CHECKPOINT_EVERY = 36


def rss_mb():
    with open("/proc/self/statm") as handle:
        return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20


class StreamError(Exception):
    pass


class Receiver(Thread):
    """Accept one producer, validate each line, and hand intervals to a bounded queue in order."""

    def __init__(self, listener, inbox, gauge_codes, stop):
        super().__init__(daemon=True)
        self.listener = listener
        self.inbox = inbox
        self.index = {code: i for i, code in enumerate(gauge_codes)}
        self.stop = stop
        self.counts = {"duplicate_messages": 0, "unknown_station_readings": 0, "invalid_readings": 0,
                       "conflicting_readings": 0, "irregular_readings": 0, "malformed_lines": 0}
        self.hello = None

    def put(self, item):
        began = time.time()
        while not self.stop.is_set():
            try:
                self.inbox.put(item, timeout=0.2)
                break
            except queue.Full:
                continue
        item["queued_at"] = time.time()
        item["put_wait_seconds"] = item["queued_at"] - began
        item["queue_length_after_put"] = self.inbox.qsize()

    def interval(self, message, received):
        amounts = np.full(len(self.index), np.nan)
        conflicted = set()
        invalid = []
        for code, _observed_at, text in message["readings"]:
            gauge = self.index.get(code)
            if gauge is None:
                self.counts["unknown_station_readings"] += 1
                continue
            if text == "":
                continue
            try:
                amount = float(text)
            except ValueError:
                amount = math.nan
            if not math.isfinite(amount) or amount < 0:
                self.counts["invalid_readings"] += 1
                invalid.append(code)
            elif not np.isnan(amounts[gauge]) and amounts[gauge] != amount:
                self.counts["conflicting_readings"] += 1
                conflicted.add(gauge)
            else:
                amounts[gauge] = amount
        # Two different values for one gauge and interval: neither is trusted, the gauge counts as missing.
        amounts[list(conflicted)] = np.nan
        self.counts["irregular_readings"] += len(message["irregular"])
        return {"type": "interval", "seq": message["seq"], "start": parse_utc(message["interval_start"]),
                "end": parse_utc(message["interval_end"]), "amounts": amounts, "invalid": invalid,
                "scheduled_at": message["scheduled_at"], "sent_at": message["sent_at"], "received_at": received,
                "irregular": len(message["irregular"])}

    def run(self):
        try:
            self.listener.settimeout(0.5)
            while not self.stop.is_set():
                try:
                    connection, _ = self.listener.accept()
                    break
                except socket.timeout:
                    continue
            else:
                return
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_BYTES)
            expected_seq = 0
            previous_end = None
            with connection, connection.makefile("rb") as lines:
                for line in lines:
                    received = time.time()
                    if self.stop.is_set():
                        return
                    try:
                        message = json.loads(line)
                        kind = message["type"]
                    except (ValueError, KeyError, TypeError):
                        self.counts["malformed_lines"] += 1
                        raise StreamError("해석할 수 없는 스트림 메시지를 받았습니다.")
                    if kind == "hello":
                        self.hello = message
                        self.put({"type": "hello", **message, "received_at": received})
                        continue
                    if kind == "error":
                        raise StreamError("송신기 오류: " + str(message.get("message")))
                    if kind == "end":
                        if message.get("seq") != expected_seq:
                            raise StreamError("종료 메시지의 순번이 받은 구간 수와 다릅니다.")
                        self.put({"type": "end", **message, "received_at": received})
                        return
                    seq = message.get("seq")
                    if not isinstance(seq, int) or seq > expected_seq:
                        raise StreamError(f"구간 순번이 끊겼습니다. 기대 {expected_seq}, 수신 {seq}")
                    if seq < expected_seq:
                        self.counts["duplicate_messages"] += 1
                        continue
                    item = self.interval(message, received)
                    if previous_end is not None and item["start"] != previous_end:
                        raise StreamError("구간 시각이 이전 구간과 이어지지 않습니다.")
                    if item["end"] - item["start"] != INTERVAL:
                        raise StreamError("구간 길이가 10분이 아닙니다.")
                    previous_end = item["end"]
                    expected_seq += 1
                    self.put(item)
            raise StreamError("송신기가 종료 메시지 없이 연결을 닫았습니다.")
        except Exception as exc:
            self.put({"type": "error", "message": str(exc)})


def summarize(values):
    data = np.asarray(values, dtype=np.float64)
    if not data.size:
        return None
    return {"median": float(np.median(data)), "p95": float(np.quantile(data, 0.95)), "max": float(data.max()),
            "mean": float(data.mean())}


class StreamConsumer:
    def __init__(self, args):
        self.args = args
        self.dataset = dataset_dir()
        self.grid = load_grid(self.dataset)
        self.gauges, self.gauge_map = load_gauges(self.dataset, self.grid)
        self.codes = [gauge[0] for gauge in self.gauges]
        self.order = nearest_gauge_order(self.gauges)
        self.tiles = TileGrid(self.grid)
        self.engine = NativeEngine()
        self.rasters = MapRasters(self.grid, self.dataset)
        output = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve()
        self.frame_root = output / "frames"
        self.stream_root = output / "streams"
        self.stop = Event()
        # Only the last few interval records stay in memory; summaries keep 8-byte values per interval.
        self.recent_records = deque(maxlen=6)
        self.tally = {name: array("d") for name in ("calculation", "storage", "e2e_scheduled", "e2e_received",
                                                    "queue_wait", "persistence", "lateness")}
        self.counts = {"received": 0, "computed": 0, "queue_max": 0, "substituted": 0}
        self.span = {}
        self.segments = []
        self.session = self.directory = None
        self.frame_index = 0
        self.digest = sha256()
        self.calculation = 0.0
        self.began = time.time()

    def stream_directory(self):
        if self.args.resume:
            directory = self.stream_root / self.args.resume
            if not (directory / "checkpoint.json").is_file():
                raise FileNotFoundError("재개할 스트림 상태가 없습니다.")
            return directory
        directory = self.stream_root / uuid4().hex
        directory.mkdir(parents=True)
        return directory

    def write_status(self, status, **extra):
        history.write_json(self.out / "stream.json", {
            "id": self.out.name, "status": status, "mode": self.args.mode, "queue_capacity": self.args.queue,
            "save_every": self.args.save_every, "threads": self.args.threads, "hello": self.hello,
            "missing_policy": {"rule": "nearest reporting gauge", "max_substituted_gauges": MAX_SUBSTITUTED_GAUGES,
                               "beyond": "gap: end segment, next usable interval starts a new segment at zero depth"},
            "segments": self.segments, "processed_intervals": self.counts["received"],
            "latest": self.recent_records[-1] if self.recent_records else None, "recent": self.recent(), "updated_at": time.time(), **extra,
        })

    def recent(self, count=6):
        done = [r for r in list(self.recent_records)[-count:] if not r["gap"]]
        if len(done) < 2:
            return None
        return {"intervals": len(done),
                "input_rate_per_s": (len(done) - 1) / max(1e-9, done[-1]["received_at"] - done[0]["received_at"]),
                "throughput_per_s": (len(done) - 1) / max(1e-9, done[-1]["published_at"] - done[0]["published_at"]),
                "calculation_seconds_mean": float(np.mean([r["calculation_seconds"] for r in done])),
                "end_to_end_seconds_max": max(r["published_at"] - r["scheduled_at"] for r in done)}

    def open_segment(self, start):
        self.session = SimulationSession(self.grid, self.tiles, self.engine, self.gauge_map, len(self.gauges),
                                         start, self.args.threads, self.args.mode)
        self.frame_index = 0
        self.directory = None
        self.persistence = FloodPersistence(self.grid.valid.size, len(self.gauges))
        if self.args.save_every:
            self.directory = self.frame_root / uuid4().hex
            self.directory.mkdir(parents=True)
            np.save(self.directory / "valid.npy", self.grid.valid)
            np.save(self.directory / "gauge_map.npy", self.gauge_map)
            if self.grid.drain_mm_h is not None:
                np.savez_compressed(self.directory / "drainage.npz", rate=self.grid.drain_mm_h,
                                    source=self.grid.drain_class)
            if self.args.mode == "optimized":
                np.save(self.directory / "block_map.npy", self.session.blocks.map(self.grid.valid.shape))
        self.segments.append({"start": utc(start), "end": None, "intervals": 0, "frames": 0,
                              "run_id": self.directory.name if self.directory else None, "end_reason": None})
        self.write_run("streaming")

    def write_run(self, status):
        if not self.directory:
            return
        segment = self.segments[-1]
        start = parse_utc(segment["start"])
        end = parse_utc(segment["end"]) if segment["end"] else start + INTERVAL * max(1, segment["intervals"])
        metadata = {
            "scenario": {"id": f"stream_{self.out.name[:6]}", "title": f"스트림 {start.astimezone(KST):%m.%d %H:%M} ~ "
                         f"{end.astimezone(KST):%m.%d %H:%M} KST", "start": utc(start), "end": utc(end),
                         "interval_count": segment["frames"], "rainfall_source": "서울시 OA-1168 · 10분 우량 (Historical Stream Replay)"},
            "settings": None, "status": status, "mode": self.args.mode, "calculation": CALCULATION[self.args.mode],
            "block_cells": BLOCK_CELLS, "reference_id": None, "stream_id": self.out.name,
            "map": self.rasters.metadata(), "gauges": gauge_list(self.gauges),
            "rainfall_distribution": "nearest_station; constant_within_observed_interval; nearest reporting gauge for "
                                     f"at most {MAX_SUBSTITUTED_GAUGES} missing gauges",
            "engine": "CADDIES outflowWCA2Dv1", "manning": 0.04, "threads_requested": self.args.threads,
            "save_every": self.args.save_every, "conditions": {"input_sha256": self.digest.hexdigest(),
                                                               "bounds": list(self.grid.wgs_bounds),
                                                               "boundary": self.grid.boundary_mode, "threads": self.args.threads},
        }
        if status == "completed":
            metadata.update(calculation_seconds=self.calculation, **{key: value for key, value in self.session.metrics().items()
                            if key in ("valid_cell_count", "block_count", "step_count", "cumulative_cell_updates",
                                       "skipped_outflow_calls", "cumulative_flux_updates", "skipped_flux_updates")},
                            active_block_ratio=self.session.active_block_steps / max(1, self.session.steps * self.session.blocks.count),
                            maximum_depth_m=float(self.session.maximum_depth.max()))
            np.savez_compressed(self.directory / "maximum.npz",
                                depth=self.session.maximum_depth.reshape(self.grid.valid.shape).astype(np.float32))
        history.write_json(self.directory / "run.json", metadata)

    def close_segment(self, reason):
        if self.session is None:
            return
        self.segments[-1].update(end=utc(self.session.time), end_reason=reason)
        if self.directory:
            np.savez_compressed(self.directory / "persistence.npz", **self.persistence.arrays(self.grid.valid.shape))
        self.write_run("completed")
        self.session = None

    def save_checkpoint(self):
        if self.session is None:
            return
        np.savez(self.out / "checkpoint.tmp.npz", **self.session.checkpoint(),
                 **{f"persistence_{k}": v for k, v in self.persistence.state().items()})
        os.replace(self.out / "checkpoint.tmp.npz", self.out / "checkpoint.npz")
        history.write_json(self.out / "checkpoint.json", {
            "next_interval_start": utc(self.session.time), "frame_index": self.frame_index,
            "run_id": self.directory.name if self.directory else None, "segments": self.segments,
            "calculation_seconds": self.calculation,
        })

    def restore(self):
        state = json.loads((self.out / "checkpoint.json").read_text(encoding="utf-8"))
        self.segments = state["segments"]
        start = parse_utc(state["next_interval_start"])
        self.session = SimulationSession(self.grid, self.tiles, self.engine, self.gauge_map, len(self.gauges),
                                         start, self.args.threads, self.args.mode)
        self.persistence = FloodPersistence(self.grid.valid.size, len(self.gauges))
        with np.load(self.out / "checkpoint.npz") as arrays:
            self.session.restore(arrays)
            self.persistence.restore({k[12:]: arrays[k] for k in arrays.files if k.startswith("persistence_")})
        self.frame_index = state["frame_index"]
        self.calculation = state["calculation_seconds"]
        self.directory = self.frame_root / state["run_id"] if state["run_id"] else None
        if self.directory:
            # Frames published after the checkpoint are recomputed and overwritten.
            for path in self.directory.glob("[0-9][0-9][0-9][0-9][0-9].*"):
                if int(path.stem) >= self.frame_index:
                    path.unlink()
        return start

    def process(self, item):
        dequeued = time.time()
        filled, substituted = fill_missing(item["amounts"], self.order)
        missing_codes = [self.codes[i] for i in substituted]
        if filled is None:
            self.close_segment("gap")
            self.remember({"seq": item["seq"], "interval_start": utc(item["start"]), "gap": True,
                           "missing": missing_codes, "scheduled_at": item["scheduled_at"], "sent_at": item["sent_at"],
                           "received_at": item["received_at"], "dequeued_at": dequeued, "published_at": None})
            return
        if self.session is None:
            self.open_segment(item["start"])
        elif item["start"] != self.session.time:
            raise StreamError("수신 구간이 계산 상태의 시각과 이어지지 않습니다.")
        interval = RainInterval(item["start"], item["end"], item["start"] + (item["end"] - item["start"]) * 0.9,
                                filled, substituted)
        self.digest.update(utc(interval.start).encode())
        self.digest.update(memoryview(np.ascontiguousarray(filled)).cast("B"))
        started = time.perf_counter()
        session = self.session
        session.set_rain(interval)
        while not session.advance_step():
            pass
        latency = time.perf_counter() - started
        self.calculation += latency
        counted = time.perf_counter()
        flooded, after_rain = self.persistence.add(session.depth, session.gauge_map, filled, session.history.hour_mm)
        counted = time.perf_counter() - counted
        computed = time.time()
        segment = self.segments[-1]
        segment["intervals"] += 1
        stream = {"seq": item["seq"], "scheduled_at": item["scheduled_at"], "sent_at": item["sent_at"],
                  "received_at": item["received_at"], "queued_at": item["queued_at"], "dequeued_at": dequeued,
                  "computed_at": computed, "queue_length_after_put": item["queue_length_after_put"],
                  "put_wait_seconds": item["put_wait_seconds"], "substituted": missing_codes,
                  "invalid": item["invalid"], "irregular": item["irregular"]}
        storage = 0.0
        if self.directory and segment["intervals"] % self.args.save_every == 0:
            frame, storage, _ = publish_frame(self.directory, self.grid.valid, session, self.frame_index, latency,
                                              self.calculation, None, time.time() - self.began, {"stream": stream})
            self.frame_index += 1
            segment["frames"] = self.frame_index
        else:
            session.verify()
        published = time.time()
        metrics = session.metrics()
        record = {**stream, "interval_start": utc(item["start"]), "gap": False, "published_at": published,
                  "calculation_seconds": latency, "storage_seconds": storage, "missing": missing_codes,
                  "steps": session.interval_steps, "active_block_ratio": metrics["active_block_ratio"],
                  "rain_max_mm": float(filled.max()), "max_depth_m": float(session.depth.max()), "rss_mb": rss_mb(),
                  "flooded_km2": flooded * 900 / 1e6, "flooded_after_rain_km2": after_rain * 900 / 1e6,
                  "persistence_update_seconds": counted}
        self.remember(record)
        with open(self.out / "metrics.ndjson", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        session.interval = None
        if segment["intervals"] % CHECKPOINT_EVERY == 0:
            self.save_checkpoint()
        self.write_status("running")

    def remember(self, record):
        self.recent_records.append(record)
        self.counts["received"] += 1
        self.tally["lateness"].append(record["sent_at"] - record["scheduled_at"])
        self.span.setdefault("first_received", record["received_at"])
        self.span["last_received"] = record["received_at"]
        if record["gap"]:
            return
        self.counts["computed"] += 1
        self.counts["queue_max"] = max(self.counts["queue_max"], record["queue_length_after_put"])
        self.counts["substituted"] += len(record["missing"])
        for name, value in (("calculation", record["calculation_seconds"]), ("storage", record["storage_seconds"]),
                            ("e2e_scheduled", record["published_at"] - record["scheduled_at"]),
                            ("e2e_received", record["published_at"] - record["received_at"]),
                            ("queue_wait", record["dequeued_at"] - record["queued_at"]),
                            ("persistence", record["persistence_update_seconds"])):
            self.tally[name].append(value)
        self.span.setdefault("first_dequeued", record["dequeued_at"])
        self.span["last_published"] = record["published_at"]
        self.span.setdefault("rss_first", record["rss_mb"])
        self.span["rss_last"] = record["rss_mb"]

    def summary(self, end_message):
        period = (self.hello or {}).get("period_seconds") or 0
        received, computed, span, tally = self.counts["received"], self.counts["computed"], self.span, self.tally
        duration = span.get("last_received", 0) - span.get("first_received", 0)
        busy = span.get("last_published", 0) - span.get("first_dequeued", 0)
        result = {
            "intervals_received": received, "intervals_computed": computed,
            "gap_intervals": received - computed, "segments": len(self.segments),
            "arrival_rate_per_s": 1 / period if period else None,
            "actual_input_rate_per_s": (received - 1) / duration if duration > 0 else None,
            "throughput_per_s": computed / busy if busy > 0 else None,
            "processing_latency_s": summarize(tally["calculation"]),
            "storage_s": summarize(tally["storage"]),
            "end_to_end_from_scheduled_s": summarize(tally["e2e_scheduled"]),
            "end_to_end_from_received_s": summarize(tally["e2e_received"]),
            "queue_wait_s": summarize(tally["queue_wait"]),
            "queue_length_max": self.counts["queue_max"],
            "producer_lateness_s": summarize(tally["lateness"]),
            "deadline_seconds": period or None,
            "deadline_miss_rate": float(np.mean(np.asarray(tally["e2e_scheduled"]) > period)) if period and computed else None,
            "backpressure_blocked_seconds": (end_message or {}).get("blocked_seconds"),
            "producer_max_lateness_seconds": (end_message or {}).get("max_lateness_seconds"),
            "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
            "rss_mb_first_last": [span["rss_first"], span["rss_last"]] if computed else None,
            "substituted_gauge_intervals": self.counts["substituted"],
            "dropped_intervals": 0,
            "calculation_seconds": float(sum(tally["calculation"])),
            "persistence_update_s": summarize(tally["persistence"]),
            "wall_seconds": time.time() - self.began,
        }
        result.update(self.receiver.counts)
        return result

    def run(self):
        self.out = self.stream_directory()
        self.hello = None
        expected_start = self.restore() if self.args.resume else None
        inbox = queue.Queue(maxsize=self.args.queue)
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_BYTES)
        listener.bind((self.args.host, self.args.port))
        listener.listen(1)
        self.receiver = Receiver(listener, inbox, self.codes, self.stop)
        self.receiver.start()
        for name in ("SIGINT", "SIGTERM"):
            signal.signal(getattr(signal, name), lambda *_: self.stop.set())
        print(json.dumps({"stream_id": self.out.name, "listening": f"{self.args.host}:{self.args.port}",
                          "mode": self.args.mode}), flush=True)
        self.write_status("waiting")
        end_message = None
        status = "completed"
        self.metrics_file = open(self.out / "metrics.ndjson", "a", encoding="utf-8")
        try:
            while True:
                try:
                    item = inbox.get(timeout=0.5)
                except queue.Empty:
                    if self.stop.is_set():
                        status = "stopped"
                        break
                    continue
                if item["type"] == "hello":
                    self.hello = {k: v for k, v in item.items() if k != "type"}
                    if expected_start and parse_utc(item["start"]) != expected_start:
                        raise StreamError("재개 시각과 송신 시작 시각이 다릅니다. --start를 checkpoint 시각으로 맞춰 주세요.")
                    continue
                if item["type"] == "error":
                    raise StreamError(item["message"])
                if item["type"] == "end":
                    end_message = item
                    break
                self.process(item)
                if self.stop.is_set():
                    status = "stopped"
                    break
        except Exception as exc:
            status = "error"
            self.write_status("error", error=str(exc), summary=self.summary(end_message))
            raise
        finally:
            self.stop.set()
            listener.close()
            self.metrics_file.close()
        if status == "stopped":
            self.save_checkpoint()
            if self.directory:
                self.write_run("stopped")
        else:
            self.close_segment("end")
        result = self.summary(end_message)
        self.write_status(status, summary=result)
        print(json.dumps({"stream_id": self.out.name, "status": status, **result}, ensure_ascii=False), flush=True)
        return 0 if status == "completed" else 2


def main(argv=None):
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="강우 스트림 수신기와 침수 계산 소비자")
    parser.add_argument("--mode", choices=MODES, default="optimized")
    parser.add_argument("--queue", type=int, default=4, help="수신 후 계산을 기다릴 수 있는 최대 구간 수")
    parser.add_argument("--threads", type=int, default=int(os.getenv("ANTIFLOOD_THREADS", "4")))
    parser.add_argument("--save-every", type=int, default=1,
                        help="몇 구간마다 전체 수심을 저장할지. 0은 지표만 기록")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--resume", help="재개할 스트림 ID (outputs/streams/<ID>)")
    args = parser.parse_args(argv)
    if args.queue < 1 or args.save_every < 0:
        parser.error("--queue는 1 이상, --save-every는 0 이상이어야 합니다.")
    return StreamConsumer(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
