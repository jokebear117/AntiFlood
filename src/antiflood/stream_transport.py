"""Receive a rainfall stream over TCP into a bounded queue, shared by the WCA2D and SFINCS consumers.

A receiver thread reads NDJSON, validates order and values, and blocks on a full queue; blocked reads fill the
small socket buffers, which blocks the producer (lossless backpressure). Nothing here depends on a physics engine.
"""

from hashlib import sha256
import json
import math
import os
import queue
import socket
from threading import Thread
import time

import numpy as np

from .data import INTERVAL, YEAR_END, YEAR_START, parse_utc, regular_interval_start, utc
from .producer import SOCKET_BUFFER_BYTES
from .rainfall import QUALITY

MESSAGE_BYTES = 64 * 1024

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
