"""Historical Stream Replay: send the 2022 Seoul rainfall archive over TCP as NDJSON on its own clock.

    python -m antiflood.producer --start 2022-08-07T22:10 --end 2022-08-09T07:10 --speed 60

One message per ten-minute interval, in source order, holding every raw reading of that interval with its
original observation time and gauge code. Intervals without any reading are still sent (empty), so the
receiver sees a gap instead of silence. The send time of interval i is start_clock + i * 600 / speed and never
depends on the receiver: when the receiver stops reading, sendall blocks, and that blocked time is recorded
as backpressure. Nothing is dropped. Only one interval is held in memory at a time.
"""

import argparse
import json
import socket
import sys
import time

from .data import INTERVAL, YEAR_END, YEAR_START, dataset_dir, iter_rain_records, parse_kst, utc

SOCKET_BUFFER_BYTES = 4096


def slot_start(observed_at):
    """Interval [start, start + 10 min) a reading belongs to; a regular reading closes it at minute 9."""
    return observed_at.replace(minute=observed_at.minute - observed_at.minute % 10, second=0, microsecond=0)


def iter_interval_messages(dataset, start, end):
    """Yield (interval_start, readings, irregular) for every slot in [start, end), empty slots included."""
    current = start
    readings, irregular = [], []
    for observed_at, code, text in iter_rain_records(dataset, start, end):
        slot = slot_start(observed_at)
        if slot < current:
            if slot < start:
                continue
            raise ValueError(f"원본 관측 시각이 시간순이 아닙니다: {observed_at}")
        while slot > current:
            yield current, readings, irregular
            readings, irregular = [], []
            current += INTERVAL
            if current >= end:
                return
        regular = observed_at.minute % 10 == 9 and not observed_at.second
        (readings if regular else irregular).append([code, observed_at.isoformat(), text])
    while current < end:
        yield current, readings, irregular
        readings, irregular = [], []
        current += INTERVAL


def connect(host, port, attempts=100):
    for _ in range(attempts):
        try:
            connection = socket.create_connection((host, port))
            break
        except ConnectionRefusedError:
            time.sleep(0.1)
    else:
        raise ConnectionRefusedError(f"수신기에 연결할 수 없습니다: {host}:{port}")
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_BUFFER_BYTES)
    connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return connection


def send(connection, message):
    data = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    began = time.time()
    connection.sendall(data)
    return began, time.time(), len(data)


def run(args):
    start, end = parse_kst(args.start), parse_kst(args.end)
    if not (YEAR_START <= start < end <= YEAR_END) or (start - YEAR_START) % INTERVAL:
        raise ValueError("재생 구간은 2022년 안의 10분 경계여야 합니다.")
    period = 600.0 / args.speed if args.speed > 0 else 0.0
    count = int((end - start) / INTERVAL)
    log = open(args.log, "w", encoding="utf-8") if args.log else None
    connection = connect(args.host, args.port)
    totals = {"rows": 0, "irregular_rows": 0, "blocked_seconds": 0.0, "max_lateness_seconds": 0.0, "bytes": 0}
    try:
        clock = time.time()
        send(connection, {"type": "hello", "source": "Seoul OA-1168 rainfall 2022 (historical stream replay)",
                          "start": utc(start), "end": utc(end), "interval_count": count, "speed": args.speed,
                          "interval_seconds": 600, "period_seconds": period, "clock_start": clock})
        seq = 0
        for interval, readings, irregular in iter_interval_messages(dataset_dir(), start, end):
            scheduled = clock + seq * period
            wait = scheduled - time.time()
            if wait > 0:
                time.sleep(wait)
            message = {"type": "interval", "seq": seq, "interval_start": utc(interval),
                       "interval_end": utc(interval + INTERVAL), "readings": readings, "irregular": irregular,
                       "scheduled_at": scheduled, "sent_at": time.time()}
            began, finished, size = send(connection, message)
            lateness = began - scheduled
            totals["rows"] += len(readings) + len(irregular)
            totals["irregular_rows"] += len(irregular)
            totals["blocked_seconds"] += finished - began
            totals["max_lateness_seconds"] = max(totals["max_lateness_seconds"], lateness)
            totals["bytes"] += size
            if log:
                log.write(json.dumps({"seq": seq, "scheduled_at": scheduled, "send_start": began,
                                      "send_end": finished, "bytes": size}) + "\n")
            seq += 1
        send(connection, {"type": "end", "seq": seq, "interval_count": seq, **totals,
                          "finished_at": time.time()})
        connection.shutdown(socket.SHUT_WR)
        connection.recv(1)  # Wait until the receiver closes, so the end message is not lost on exit.
    except (BrokenPipeError, ConnectionResetError):
        print("수신기가 연결을 먼저 닫았습니다.", file=sys.stderr)
        return 1
    except Exception as exc:
        try:
            send(connection, {"type": "error", "message": str(exc)})
        except OSError:
            pass
        raise
    finally:
        connection.close()
        if log:
            log.close()
    print(json.dumps({"intervals": seq, **totals}, ensure_ascii=False))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="2022 서울시 강우 Historical Stream Replay 송신기")
    parser.add_argument("--start", default="2022-01-01T00:00", help="KST, 10분 경계")
    parser.add_argument("--end", default="2023-01-01T00:00", help="KST, 포함하지 않음")
    parser.add_argument("--speed", type=float, default=1.0, help="원본 대비 재생 배속. 0은 대기 없이 전송")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--log", help="메시지별 예정, 송신 시작과 끝 시각을 남길 NDJSON 경로")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
