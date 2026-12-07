"""Receive a Historical Stream Replay over TCP, queue it in a bounded queue, and advance the physics.

    python -m antiflood.consumer --mode optimized --queue 4
    python -m antiflood.producer --start 2022-08-07T22:10 --end 2022-08-09T07:10 --speed 60

A receiver thread reads NDJSON, validates order and values, and blocks on a full queue; blocked reads fill the
small socket buffers, which blocks the producer (lossless backpressure). The main thread takes one interval
at a time, stops with a checkpoint if a required input is unresolved, runs Reference or Optimized, and
publishes the frame in the dashboard's saved-run format. Every timestamp of the path is recorded.
"""

import argparse
from collections import deque
from hashlib import sha256
import fcntl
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

from . import history, regions
from .data import (CELL_M, INTERVAL, TERRAIN_VERSION, KST, ROOT, SEOUL_CRS, YEAR_END, YEAR_START, dataset_dir, load_gauges, load_grid,
                   make_rain_interval, parse_utc, read_gauge_points, regular_interval_start, utc)
from .flood_windows import DONG_MAPPING, SEOUL_MAPPING, SNAPSHOT, FloodWindows
from .frames import MapRasters
from .producer import SOCKET_BUFFER_BYTES
from .rainfall import QUALITY, SOURCE
from .frame_records import CALCULATION, gauge_list, publish_frame
from .simulation import BLOCK_CELLS, BLOCK_SIZES, MODES, NativeEngine, SimulationSession
from .stream import FLOOD_DEPTH_M, FloodPersistence, StreamStats
from .tiles import TileGrid

CHECKPOINT_EVERY = 36
CHECKPOINT_VERSION = 4
RECENT_SEGMENTS = 5
MESSAGE_BYTES = 64 * 1024
DIGEST_BYTES = sha256().digest_size
# Settings a resumed stream must share with the stopped one.
RESUME_SETTINGS = ("mode", "threads", "block_cells", "drainage_scale", "save_every")


def rss_mb():
    with open("/proc/self/statm") as handle:
        return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 2**20


class StreamError(Exception):
    pass


def wire_time(value):
    parsed = parse_utc(value)
    if parsed.tzinfo is None:
        raise StreamError("Stream timestamps require a UTC offset.")
    return parsed


def number(value, minimum=0):
    return type(value) in (int, float) and math.isfinite(value) and value >= minimum


class Inbox(queue.Queue):
    def _put(self, pending):
        # Queue calls this while holding its mutex and before notifying the reader.
        # A full queue measures its wait here, and the consumer sees a complete item.
        item, began = pending
        queued = time.time()
        super()._put({**item, "queued_at": queued, "put_wait_seconds": time.monotonic() - began,
                      "queue_length_after_put": len(self.queue) + 1})


class Receiver(Thread):
    """Accept one producer, validate each line, and hand intervals to a bounded queue in order."""

    def __init__(self, listener, inbox, gauge_codes, known_codes, stop):
        super().__init__(daemon=True)
        self.listener = listener
        self.inbox = inbox
        self.index = {code: i for i, code in enumerate(gauge_codes)}
        self.known_codes = known_codes
        self.stop = stop
        self.connection = None
        self.counts = {"duplicate_messages": 0, "unmapped_station_readings": 0,
                       "invalid_readings": 0, "conflicting_readings": 0, "malformed_lines": 0,
                       "conflicting_messages": 0}

    def put(self, item):
        pending = (item, time.monotonic())
        while not self.stop.is_set():
            try:
                self.inbox.put(pending, timeout=0.2)
                return
            except queue.Full:
                continue

    def disconnect(self):
        connection = self.connection
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def interval(self, message, received):
        start = wire_time(message["interval_start"])
        end = wire_time(message["interval_end"])
        readings = message["readings"]
        scheduled_at, sent_at = message["scheduled_at"], message["sent_at"]
        if not isinstance(readings, list) or not number(scheduled_at) or not number(sent_at):
            raise StreamError("Invalid interval readings or transport timestamps.")
        amounts = np.full(len(self.index), np.nan)
        quality = np.zeros(len(self.index), dtype=np.uint8)
        seen = {}
        for reading in readings:
            if not isinstance(reading, list) or len(reading) != 4:
                self.counts["invalid_readings"] += 1
                raise StreamError("Invalid station reading format.")
            code, observed_at, amount, flag = reading
            if (not isinstance(code, str) or code not in self.known_codes or not isinstance(observed_at, str)
                    or regular_interval_start(wire_time(observed_at)) != start or type(flag) is not int
                    or flag not in QUALITY or flag == 0 or not number(amount)):
                self.counts["invalid_readings"] += 1
                raise StreamError(f"Invalid reading for station {code} in {utc(start)}.")
            if code in seen:
                self.counts["conflicting_readings"] += 1
                raise StreamError(f"Duplicate reading for station {code} in {utc(start)}.")
            seen[code] = (float(amount), flag)
            gauge = self.index.get(code)
            if gauge is None:
                self.counts["unmapped_station_readings"] += 1
                continue
            amounts[gauge] = amount
            quality[gauge] = flag
        # Since dates and readings' observation times are fixed by the interval, hash the
        # normalized station values and flags. Delivery timestamps may differ on a retry.
        digest = sha256(json.dumps(seen, sort_keys=True, separators=(",", ":")).encode()).digest()
        return {"type": "interval", "seq": message["seq"], "start": start, "end": end, "digest": digest,
                "amounts": amounts, "quality": quality,
                "scheduled_at": scheduled_at, "sent_at": sent_at, "received_at": received}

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
            self.connection = connection
            expected_seq = 0
            stream_start = stream_end = None
            with connection, connection.makefile("rb") as lines:
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_BYTES)
                while not self.stop.is_set():
                    line = lines.readline(MESSAGE_BYTES + 1)
                    if not line:
                        break
                    received = time.time()
                    if self.stop.is_set():
                        return
                    try:
                        if len(line) > MESSAGE_BYTES or not line.endswith(b"\n"):
                            raise ValueError("Incomplete or oversized message.")
                        message = json.loads(line)
                        kind = message["type"]
                    except (ValueError, KeyError, TypeError):
                        self.counts["malformed_lines"] += 1
                        raise StreamError("해석할 수 없는 스트림 메시지를 받았습니다.")
                    if kind == "hello":
                        if stream_start is not None:
                            raise StreamError("Duplicate stream header.")
                        stream_start, stream_end = wire_time(message["start"]), wire_time(message["end"])
                        interval_count = (stream_end - stream_start) // INTERVAL
                        if (not YEAR_START <= stream_start < stream_end <= YEAR_END
                                or (stream_start - YEAR_START) % INTERVAL or (stream_end - YEAR_START) % INTERVAL
                                or type(message["interval_count"]) is not int
                                or message["interval_count"] != interval_count
                                or type(message["interval_seconds"]) is not int
                                or message["interval_seconds"] != INTERVAL.total_seconds()
                                or not number(message.get("period_seconds", 0))):
                            raise StreamError("Invalid stream range or interval count.")
                        identity = message["rainfall_sha256"]
                        if not (isinstance(identity, str) and len(identity) == 64
                                and all(c in "0123456789abcdef" for c in identity)):
                            raise StreamError("Invalid research rainfall identity.")
                        self.put({"type": "hello", **message, "received_at": received})
                        continue
                    if kind == "error":
                        raise StreamError("송신기 오류: " + str(message.get("message")))
                    if stream_start is None:
                        raise StreamError("Missing stream header.")
                    if kind == "end":
                        if (type(message.get("seq")) is not int or type(message.get("interval_count")) is not int
                                or message["seq"] != expected_seq or message["interval_count"] != expected_seq
                                or expected_seq != interval_count):
                            raise StreamError("종료 메시지의 순번이 받은 구간 수와 다릅니다.")
                        self.put({"type": "end", **message, "received_at": received})
                        return
                    if kind != "interval":
                        raise StreamError("Unknown stream message.")
                    seq = message.get("seq")
                    if type(seq) is not int or seq < 0 or seq > expected_seq:
                        raise StreamError(f"구간 순번이 끊겼습니다. 기대 {expected_seq}, 수신 {seq}")
                    if seq >= interval_count:
                        raise StreamError("Interval is outside the declared stream range.")
                    item = self.interval(message, received)
                    if item["start"] != stream_start + seq * INTERVAL:
                        raise StreamError("구간 시각이 순번에 해당하는 시각과 다릅니다.")
                    if item["end"] - item["start"] != INTERVAL:
                        raise StreamError("구간 길이가 10분이 아닙니다.")
                    if seq == expected_seq:
                        expected_seq += 1
                    self.put(item)
            raise StreamError("송신기가 종료 메시지 없이 연결을 닫았습니다.")
        except Exception as exc:
            self.put({"type": "error", "message": str(exc)})


class StreamConsumer:
    def __init__(self, args):
        self.args = args
        self.dataset = dataset_dir()
        self.grid = load_grid(self.dataset, bounds=args.bounds, drain_mm_h=args.drain_mm_h, boundary=args.boundary,
                              use_drain_raster=args.bounds is None, drainage=args.drainage,
                              drainage_scale=args.drainage_scale)
        self.gauges, self.gauge_map = load_gauges(self.dataset, self.grid)
        self.codes = [gauge[0] for gauge in self.gauges]
        self.known_codes = frozenset(gauge[0] for gauge in read_gauge_points(self.dataset))
        self.tiles = TileGrid(self.grid)
        self.engine = NativeEngine()
        self.rasters = MapRasters(self.grid, self.dataset)
        output = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve()
        self.frame_root = output / "frames"
        self.stream_root = output / "streams"
        self.stop = Event()
        # Bounded working memory: the last six interval records, fixed-size running statistics, the open segment
        # and a few closed ones. Every interval record and closed segment is appended to disk instead.
        self.recent_records = deque(maxlen=6)
        self.stats = StreamStats()
        self.segment = None
        self.recent_segments = deque(maxlen=RECENT_SEGMENTS)
        self.segment_count = 0
        self.receiver_counts_before = {}
        self.session = self.directory = self.flood_windows = None
        self.valid_cells = self.grid.valid.ravel()
        self.seoul_cells = regions.seoul_cells(self.grid.valid, self.grid.affine, SEOUL_CRS).ravel()
        self.frame_index = 0
        # Both describe the open segment only and are reset when a segment opens.
        self.fingerprint = None
        self.calculation = 0.0
        self.began = time.time()
        self.origin = self.stream_end = self.rainfall_sha256 = None
        self.next_seq = self.sequence_offset = 0

    def stream_directory(self):
        if self.args.resume:
            directory = self.stream_root / self.args.resume
            if not (directory / "checkpoint.npz").is_file():
                raise FileNotFoundError("재개할 스트림 상태가 없습니다.")
            return directory
        directory = self.stream_root / uuid4().hex
        directory.mkdir(parents=True)
        return directory

    def write_status(self, status, **extra):
        history.write_json(self.out / "stream.json", {
            "id": self.out.name, "status": status, "mode": self.args.mode, "queue_capacity": self.args.queue,
            "save_every": self.args.save_every, "threads": self.args.threads, "hello": self.hello,
            "block_cells": self.args.block_cells, "drainage_scale": self.args.drainage_scale,
            "missing_policy": "Stop before unresolved rainfall and preserve the prior physics state.",
            "segments": self.segments_in_memory(), "segment_count": self.segment_count,
            "segments_file": "segments.ndjson", "processed_intervals": self.stats.counts["received"],
            "latest": self.recent_records[-1] if self.recent_records else None, "recent": self.recent(), "updated_at": time.time(), **extra,
        })

    def segments_in_memory(self):
        return list(self.recent_segments) + ([self.segment] if self.segment else [])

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
        self.session = self.new_session(start)
        self.frame_index = 0
        self.calculation = 0.0
        self.fingerprint = ""
        self.directory = None
        self.persistence = FloodPersistence(self.grid.valid.size, len(self.gauges))
        self.flood_windows = self.new_flood_windows()
        if self.args.save_every:
            self.directory = self.frame_root / (self.args.run_id or uuid4().hex)
            self.directory.mkdir(parents=True)
            np.save(self.directory / "valid.npy", self.grid.valid)
            np.save(self.directory / "gauge_map.npy", self.gauge_map)
            if self.grid.drain_mm_h is not None:
                np.savez_compressed(self.directory / "drainage.npz", rate=self.grid.drain_mm_h,
                                    source=self.grid.drain_class, scale=np.float32(self.grid.drainage_scale))
            if self.args.mode == "optimized":
                np.save(self.directory / "block_map.npy", self.session.blocks.map(self.grid.valid.shape))
        self.segment_count += 1
        self.segment = {"index": self.segment_count - 1, "start": utc(start), "end": None, "intervals": 0, "frames": 0,
                        "run_id": self.directory.name if self.directory else None, "end_reason": None}
        self.write_run("streaming")

    def new_flood_windows(self):
        return FloodWindows(int(np.count_nonzero(self.valid_cells))) if self.args.flood_windows else None

    def publish_flood_windows(self):
        if self.flood_windows is None or not self.flood_windows.intervals:
            (self.out / SNAPSHOT).unlink(missing_ok=True)
            return
        city_mapping = self.out / SEOUL_MAPPING
        if not city_mapping.is_file():
            pending = self.out / "flood-window-seoul.tmp.npy"
            np.save(pending, self.seoul_cells[self.valid_cells])
            pending.replace(city_mapping)
        mapping = self.out / DONG_MAPPING
        if not mapping.is_file():
            ids = regions.dong_index(tuple(self.grid.affine)[:6], self.grid.valid.shape, str(SEOUL_CRS))
            pending = self.out / "flood-window-dongs.tmp.npy"
            np.save(pending, ids[self.grid.valid])
            pending.replace(mapping)
        self.flood_windows.publish(self.out, utc(self.session.time))

    def new_session(self, start):
        return SimulationSession(self.grid, self.tiles, self.engine, self.gauge_map, len(self.gauges), start,
                                 self.args.threads, self.args.mode, self.args.block_cells)

    def write_run(self, status):
        if not self.directory:
            return
        segment = self.segment
        start = parse_utc(segment["start"])
        end = parse_utc(segment["end"]) if segment["end"] else start + INTERVAL * max(1, segment["intervals"])
        metadata = {
            "scenario": {"id": f"stream_{self.out.name[:6]}", "title": f"스트림 {start.astimezone(KST):%m.%d %H:%M} ~ "
                         f"{end.astimezone(KST):%m.%d %H:%M} KST", "start": utc(start), "end": utc(end),
                         "interval_count": segment["frames"], "rainfall_source": SOURCE,
                         "rainfall_sha256": self.hello["rainfall_sha256"]},
            "settings": None, "status": status, "mode": self.args.mode, "calculation": CALCULATION[self.args.mode],
            "block_cells": self.args.block_cells, "drainage_scale": self.grid.drainage_scale,
            "reference_id": None, "stream_id": self.out.name,
            "map": self.rasters.metadata(), "gauges": gauge_list(self.gauges),
            "rainfall_distribution": "nearest_station; constant_within_interval; offline research input",
            "engine": "CADDIES outflowWCA2Dv1", "manning": 0.04, "threads_requested": self.args.threads,
            "save_every": self.args.save_every, "conditions": {"input_sha256": self.fingerprint,
                                                               "bounds": list(self.grid.wgs_bounds),
                                                               "boundary": self.grid.boundary_mode, "threads": self.args.threads,
                                                               "terrain": TERRAIN_VERSION, "static_sha256": self.static_sha256},
        }
        if status == "completed":
            metadata.update(calculation_seconds=self.calculation, **{key: value for key, value in self.session.metrics().items()
                            if key in ("valid_cell_count", "block_count", "step_count", "cumulative_cell_updates",
                                       "skipped_outflow_calls", "cumulative_flux_updates", "skipped_flux_updates")},
                            active_block_ratio=self.session.active_block_steps / max(1, self.session.steps * self.session.blocks.count),
                            step_weighted_active_block_ratio=self.session.active_block_steps
                            / max(1, self.session.steps * self.session.blocks.count),
                            cumulative_active_block_steps=self.session.active_block_steps,
                            cumulative_receiver_block_steps=self.session.receiver_block_steps,
                            maximum_depth_m=float(self.session.maximum_depth.max()))
            np.savez_compressed(self.directory / "maximum.npz",
                                depth=self.session.maximum_depth.reshape(self.grid.valid.shape).astype(np.float32))
        history.write_json(self.directory / "run.json", metadata)

    def close_segment(self, reason):
        if self.session is None:
            return
        self.segment.update(end=utc(self.session.time), end_reason=reason)
        if self.directory:
            np.savez_compressed(self.directory / "persistence.npz", **self.persistence.arrays(self.grid.valid.shape))
        self.write_run("completed")
        # A closed segment leaves memory for an append-only file; only a few stay for the dashboard.
        with open(self.out / "segments.ndjson", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(self.segment, ensure_ascii=False) + "\n")
        self.recent_segments.append(self.segment)
        self.segment = None
        self.session = None

    def file_size(self, name):
        path = self.out / name
        return path.stat().st_size if path.exists() else 0

    def static_identity(self):
        digest = sha256(json.dumps([self.grid.wgs_bounds, list(self.grid.affine), self.grid.boundary_mode,
                                    self.gauges]).encode())
        for array in (self.grid.elevation, self.grid.valid, self.grid.boundary_elevation, self.grid.drain, self.gauge_map):
            digest.update(memoryview(np.ascontiguousarray(array)).cast("B"))
        return digest.hexdigest()

    def save_checkpoint(self):
        if self.session is None:
            return
        state = {
            "version": CHECKPOINT_VERSION, "settings": {key: getattr(self.args, key) for key in RESUME_SETTINGS},
            "rainfall_sha256": self.rainfall_sha256, "static_sha256": self.static_sha256,
            "stream_start": utc(self.origin), "stream_end": utc(self.stream_end),
            "next_seq": self.next_seq, "last_processed_seq": self.next_seq - 1 if self.next_seq else None,
            "next_interval_start": utc(self.session.time), "frame_index": self.frame_index,
            "run_id": self.directory.name if self.directory else None, "segment": self.segment,
            "recent_segments": list(self.recent_segments), "segment_count": self.segment_count,
            "calculation_seconds": self.calculation, "input_sha256": self.fingerprint, "stats": self.stats.state(),
            "receiver_counts": {k: self.receiver_counts_before.get(k, 0) + v for k, v in self.receiver.counts.items()},
            # Lines written after this point are recomputed on resume, so the files are cut back to these sizes.
            "metrics_bytes": self.file_size("metrics.ndjson"), "segments_bytes": self.file_size("segments.ndjson"),
        }
        # The commit is a single atomic replacement. JSON remains a human-readable mirror
        # and may lag if the process dies between the two replacements.
        flood_state = self.flood_windows.state() if self.flood_windows is not None else {}
        np.savez(self.out / "checkpoint.tmp.npz", **self.session.checkpoint(),
                 **{f"flood_window_{k}": v for k, v in flood_state.items()},
                 **{f"persistence_{k}": v for k, v in self.persistence.state().items()},
                 metadata=np.array(json.dumps(state, ensure_ascii=False)))
        os.replace(self.out / "checkpoint.tmp.npz", self.out / "checkpoint.npz")
        history.write_json(self.out / "checkpoint.json", state)

    def restore(self):
        status = self.out / "stream.json"
        if status.exists() and json.loads(status.read_text(encoding="utf-8"))["status"] == "completed":
            raise StreamError("A completed stream cannot be resumed.")
        with np.load(self.out / "checkpoint.npz") as arrays:
            if "metadata" not in arrays.files:
                raise StreamError("This checkpoint predates atomic metadata and input verification. Start a new run.")
            state = json.loads(str(arrays["metadata"]))
            if state["version"] != CHECKPOINT_VERSION:
                raise StreamError(f"Unsupported checkpoint version {state['version']}.")
            if state["settings"] != {key: getattr(self.args, key) for key in RESUME_SETTINGS}:
                raise StreamError("Resume settings differ from the checkpoint.")
            if state["static_sha256"] != self.static_sha256:
                raise StreamError("Resume grid, drainage, or gauge mapping differs from the checkpoint.")
            self.origin, self.stream_end = parse_utc(state["stream_start"]), parse_utc(state["stream_end"])
            self.rainfall_sha256 = state["rainfall_sha256"]
            self.next_seq = state["next_seq"]
            start = parse_utc(state["next_interval_start"])
            if start != self.origin + self.next_seq * INTERVAL:
                raise StreamError("Checkpoint sequence and simulation time disagree.")
            self.session = self.new_session(start)
            self.persistence = FloodPersistence(self.grid.valid.size, len(self.gauges))
            if abs(float(arrays["time_unix"]) - start.timestamp()) > 1e-6:
                raise StreamError("checkpoint 배열과 메타데이터의 저장 시각이 다릅니다. 저장 도중 중단된 것으로 보입니다.")
            self.session.restore(arrays)
            self.persistence.restore({k[12:]: arrays[k] for k in arrays.files if k.startswith("persistence_")})
            self.flood_windows = self.new_flood_windows()
            if self.flood_windows is not None and "flood_window_ring" in arrays:
                prefix = "flood_window_"
                self.flood_windows.restore({k.removeprefix(prefix): arrays[k] for k in arrays.files
                                            if k.startswith(prefix)})
                if self.flood_windows.intervals > self.next_seq:
                    raise StreamError("Flood window state exceeds the committed input sequence.")
        self.segment, self.segment_count = state["segment"], state["segment_count"]
        self.recent_segments.extend(state["recent_segments"])
        self.stats = StreamStats(state["stats"])
        self.receiver_counts_before = state["receiver_counts"]
        lengths = {"metrics.ndjson": state["metrics_bytes"], "segments.ndjson": state["segments_bytes"],
                   "input-digests.bin": self.next_seq * DIGEST_BYTES}
        if any(self.file_size(name) < size for name, size in lengths.items()):
            raise StreamError("An output committed with the checkpoint is missing or truncated.")
        for name, size in lengths.items():
            if self.file_size(name) > size:
                os.truncate(self.out / name, size)
        self.frame_index = state["frame_index"]
        self.calculation = state["calculation_seconds"]
        self.fingerprint = state["input_sha256"]
        self.directory = self.frame_root / state["run_id"] if state["run_id"] else None
        if self.directory:
            # Frames published after the checkpoint are recomputed and overwritten.
            for path in self.directory.glob("[0-9][0-9][0-9][0-9][0-9].*"):
                if int(path.stem) >= self.frame_index:
                    path.unlink()
        self.publish_flood_windows()
        history.write_json(self.out / "checkpoint.json", state)

    def begin_stream(self, item):
        first, last = wire_time(item["start"]), wire_time(item["end"])
        if self.args.resume:
            if (not self.origin <= first <= self.session.time or last != self.stream_end
                    or item["rainfall_sha256"] != self.rainfall_sha256):
                raise StreamError("Resume requires the same rainfall dataset, end time, and a known start boundary.")
            self.sequence_offset = (first - self.origin) // INTERVAL
        else:
            self.origin, self.stream_end = first, last
            self.rainfall_sha256 = item["rainfall_sha256"]
        self.hello = {k: v for k, v in item.items() if k != "type"}
        self.hello.update(start=utc(self.origin), end=utc(self.stream_end),
                          interval_count=(self.stream_end - self.origin) // INTERVAL)

    def process(self, item):
        dequeued = time.time()
        interval = make_rain_interval(item["start"], item["amounts"], item["quality"])
        if interval is None:
            self.save_checkpoint()
            self.remember({"seq": item["seq"], "interval_start": utc(item["start"]), "gap": True,
                           "missing": [code for code, flag in zip(self.codes, item["quality"]) if flag == 0],
                           "scheduled_at": item["scheduled_at"], "sent_at": item["sent_at"],
                           "received_at": item["received_at"], "dequeued_at": dequeued, "published_at": None})
            return False
        filled = interval.gauge_mm
        missing_codes = [self.codes[i] for i in interval.substituted]
        if self.session is None:
            self.open_segment(item["start"])
        elif item["start"] != self.session.time:
            raise StreamError("수신 구간이 계산 상태의 시각과 이어지지 않습니다.")
        if self.fingerprint is not None:
            # A hash chain, so a checkpoint can carry the fingerprint as one string across a resume.
            self.fingerprint = sha256(self.fingerprint.encode() + utc(interval.start).encode()
                                      + memoryview(np.ascontiguousarray(filled)).cast("B")).hexdigest()
        started = time.perf_counter()
        session = self.session
        session.set_rain(interval)
        while not session.advance_step():
            pass
        latency = time.perf_counter() - started
        self.calculation += latency
        counted = time.perf_counter()
        wet = session.depth >= FLOOD_DEPTH_M
        seoul_max_depth = float(session.depth[self.seoul_cells].max()) if self.seoul_cells.any() else None
        flooded, after_rain = self.persistence.add(session.depth, session.gauge_map, filled,
                                                     session.history.full_hour_mm(), wet=wet)
        counted = time.perf_counter() - counted
        window_update_time = window_publication_time = 0.0
        if self.flood_windows is not None:
            started = time.perf_counter()
            self.flood_windows.add(wet[self.valid_cells])
            window_update_time = time.perf_counter() - started
        computed = time.time()
        segment = self.segment
        segment["intervals"] += 1
        stream = {"seq": item["seq"], "scheduled_at": item["scheduled_at"], "sent_at": item["sent_at"],
                  "received_at": item["received_at"], "queued_at": item["queued_at"], "dequeued_at": dequeued,
                  "computed_at": computed, "queue_length_after_put": item["queue_length_after_put"],
                  "put_wait_seconds": item["put_wait_seconds"], "substituted": missing_codes}
        storage = 0.0
        if self.directory and segment["intervals"] % self.args.save_every == 0:
            _, storage = publish_frame(self.directory, self.grid.valid, session, self.frame_index, latency,
                                       self.calculation, time.time() - self.began,
                                       {"stream": stream, "seoul_max_depth_m": seoul_max_depth})
            self.frame_index += 1
            segment["frames"] = self.frame_index
        else:
            session.verify()
        if self.flood_windows is not None:
            started = time.perf_counter()
            self.publish_flood_windows()
            window_publication_time = time.perf_counter() - started
        published = time.time()
        metrics = session.metrics()
        record = {**stream, "interval_start": utc(item["start"]), "gap": False, "published_at": published,
                  "calculation_seconds": latency, "storage_seconds": storage, "missing": missing_codes,
                  "steps": session.interval_steps, "active_block_ratio": metrics["active_block_ratio"],
                  "active_block_steps": metrics["interval_active_block_steps"],
                  "receiver_block_steps": metrics["interval_receiver_block_steps"],
                  "outflow_calls": int(session.outflow_calls), "flux_updates": int(session.flux_updates),
                  "rain_max_mm": float(filled.max()), "max_depth_m": float(session.depth.max()), "rss_mb": rss_mb(),
                  "flooded_km2": flooded * 900 / 1e6, "flooded_after_rain_km2": after_rain * 900 / 1e6,
                  "seoul_flooded_km2": int(np.count_nonzero(wet & self.seoul_cells)) * CELL_M ** 2 / 1e6,
                  "seoul_max_depth_m": seoul_max_depth,
                  "persistence_update_seconds": counted,
                  "flood_window_update_seconds": window_update_time,
                  "flood_window_publication_seconds": window_publication_time,
                  "flood_window_array_bytes": self.flood_windows.nbytes if self.flood_windows is not None else 0}
        with open(self.out / "metrics.ndjson", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        session.interval = None
        self.input_digests.seek(self.next_seq * DIGEST_BYTES)
        self.input_digests.write(item["digest"])
        self.remember(record)
        self.next_seq += 1
        if self.next_seq == 1 or self.next_seq % CHECKPOINT_EVERY == 0:
            self.save_checkpoint()
        self.write_status("running")
        return True

    def remember(self, record):
        self.recent_records.append(record)
        self.stats.add(record, (self.hello or {}).get("period_seconds"))

    def summary(self, end_message):
        """Live summary from the fixed-size statistics. Quantiles are approximate (see stream.LogHistogram); exact
        offline values come from metrics.ndjson (stream.exact_summary)."""
        period = (self.hello or {}).get("period_seconds") or 0
        counts, span, measures = self.stats.counts, self.stats.span, self.stats.measures
        received, computed = counts["received"], counts["computed"]
        duration = span.get("last_received", 0) - span.get("first_received", 0)
        busy = span.get("last_published", 0) - span.get("first_dequeued", 0)
        result = {
            "intervals_received": received, "intervals_computed": computed,
            "gap_intervals": received - computed, "segments": self.segment_count,
            "stopped_at_unresolved_input": bool(counts["gaps"]),
            "arrival_rate_per_s": 1 / period if period else None,
            "actual_input_rate_per_s": (received - 1) / duration if duration > 0 else None,
            "throughput_per_s": computed / busy if busy > 0 else None,
            "statistics": "running summary: exact count, mean, min, max; median and P95 from a fixed log histogram",
            "processing_latency_s": measures["calculation"].summary(),
            "storage_s": measures["storage"].summary(),
            "end_to_end_from_scheduled_s": measures["e2e_scheduled"].summary(),
            "end_to_end_from_received_s": measures["e2e_received"].summary(),
            "queue_wait_s": measures["queue_wait"].summary(),
            "queue_length_max": counts["queue_max"],
            "producer_lateness_s": measures["lateness"].summary(),
            "deadline_seconds": period or None,
            "deadline_misses": counts["deadline_misses"] if period else None,
            "deadline_miss_rate": counts["deadline_misses"] / computed if period and computed else None,
            "rss_mb": measures["rss_mb"].summary(),
            "backpressure_blocked_seconds": (end_message or {}).get("blocked_seconds"),
            "producer_max_lateness_seconds": (end_message or {}).get("max_lateness_seconds"),
            "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
            "rss_mb_first_last": [span["rss_first"], span["rss_last"]] if computed else None,
            "substituted_gauge_intervals": counts["substituted"],
            "dropped_intervals": 0,
            "calculation_seconds": measures["calculation"].total,
            "persistence_update_s": measures["persistence"].summary(),
            "segments_in_memory": len(self.segments_in_memory()),
            "summary_state_bytes": len(json.dumps(self.stats.state())),
            "block_cells": self.args.block_cells, "drainage_scale": self.grid.drainage_scale,
            "wall_seconds": time.time() - self.began,
        }
        result.update({k: self.receiver_counts_before.get(k, 0) + v for k, v in self.receiver.counts.items()})
        return result

    def run(self):
        self.out = self.stream_directory()
        self.static_sha256 = self.static_identity()
        with (self.out / ".lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise StreamError("This stream is already running.") from exc
            if self.args.resume:
                self.restore()
            mode = "r+b" if self.args.resume else "w+b"
            with socket.socket() as listener, (self.out / "input-digests.bin").open(mode, buffering=0) as digests:
                self.input_digests = digests
                return self.receive(listener)

    def receive(self, listener):
        self.hello = None
        inbox = Inbox(maxsize=self.args.queue)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_BYTES)
        listener.bind((self.args.host, self.args.port))
        listener.listen(1)
        host, port = listener.getsockname()
        self.receiver = Receiver(listener, inbox, self.codes, self.known_codes, self.stop)
        for name in ("SIGINT", "SIGTERM"):
            signal.signal(getattr(signal, name), lambda *_: self.stop.set())
        self.write_status("waiting")
        self.receiver.start()
        print(json.dumps({"stream_id": self.out.name, "listening": f"{host}:{port}", "host": host, "port": port,
                          "run_id": self.args.run_id or (self.directory.name if self.directory else None),
                          "mode": self.args.mode}), flush=True)
        end_message = None
        status = "stopped"
        try:
            while not self.stop.is_set():
                try:
                    item = inbox.get(timeout=0.5)
                except queue.Empty:
                    continue
                if self.stop.is_set():
                    break
                if item["type"] == "hello":
                    self.begin_stream(item)
                    if self.args.resume:
                        self.write_run("streaming")
                    continue
                if item["type"] == "error":
                    if self.hello is not None:
                        self.save_checkpoint()
                        self.write_run("stopped")
                    raise StreamError(item["message"])
                if item["type"] == "end":
                    end_message = item
                    status = "completed"
                    break
                transport_seq = item["seq"]
                item["seq"] += self.sequence_offset
                if item["seq"] < self.next_seq:
                    self.input_digests.seek(item["seq"] * DIGEST_BYTES)
                    if self.input_digests.read(DIGEST_BYTES) != item["digest"]:
                        self.receiver.counts["conflicting_messages"] += 1
                        self.save_checkpoint()
                        self.write_run("stopped")
                        raise StreamError(f"Conflicting retransmission for input {item['seq']} (message {transport_seq}).")
                    self.receiver.counts["duplicate_messages"] += 1
                    continue
                if not self.process(item):
                    status = "input_gap"
                    break
            if status == "completed":
                self.close_segment("end")
            elif self.hello is not None:
                if status == "stopped":
                    self.save_checkpoint()
                self.write_run("stopped")
        except Exception as exc:
            if self.directory:
                # Do not checkpoint a potentially partial interval. The last committed checkpoint
                # determines the recovery boundary even when a newer frame was published.
                run_path = self.directory / "run.json"
                if run_path.is_file():
                    run = json.loads(run_path.read_text(encoding="utf-8"))
                    run.update(status="stopped", error=str(exc))
                    history.write_json(run_path, run)
            self.write_status("error", error=str(exc), summary=self.summary(end_message))
            raise
        finally:
            self.stop.set()
            self.receiver.disconnect()
            self.receiver.join()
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
    parser.add_argument("--no-flood-windows", action="store_false", dest="flood_windows",
                        help="최근 6·12·24시간 침수 분석을 끕니다.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--resume", help="재개할 스트림 ID (outputs/streams/<ID>)")
    parser.add_argument("--run-id", help="저장할 결과의 32자리 실행 ID")
    parser.add_argument("--bounds", type=float, nargs=4, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    parser.add_argument("--drain-mm-h", type=float)
    parser.add_argument("--boundary", choices=("open", "closed"))
    parser.add_argument("--drainage", choices=("facility", "uniform"))
    parser.add_argument("--block-cells", type=int, choices=BLOCK_SIZES, default=BLOCK_CELLS,
                        help="Zero-flow Block Skipping의 Block 한 변 격자 수 (Reference 계산에는 영향 없음)")
    parser.add_argument("--drainage-scale", type=float, default=float(os.getenv("ANTIFLOOD_DRAINAGE_SCALE", "1")),
                        help="서울 내부 시설 기반 배수능력에 곱할 민감도 보정계수 (0 초과 1 이하)")
    args = parser.parse_args(argv)
    if args.queue < 1 or args.save_every < 0:
        parser.error("--queue는 1 이상, --save-every는 0 이상이어야 합니다.")
    if any(value and not history.RUN_ID.fullmatch(value) for value in (args.resume, args.run_id)):
        parser.error("--resume and --run-id require a 32-character lowercase hexadecimal ID.")
    if args.run_id and (args.resume or not args.save_every):
        parser.error("--run-id requires saved frames and cannot be used with --resume.")
    return StreamConsumer(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
