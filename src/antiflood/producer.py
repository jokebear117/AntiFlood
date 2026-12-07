"""Send prepared Seoul research rainfall over TCP as NDJSON on a replay clock.

    python -m antiflood.producer --experiment-window extreme --speed 60

Each message carries one ten-minute accumulation and its quality flags. The replay clock starts at the
first interval's start and releases the accumulation at its end. Speed zero skips wall-clock waiting while
preserving observation order. Queue saturation applies backpressure without dropping inputs.
"""

import argparse
import json
import math
import socket
import sys
import time

from .data import INTERVAL, YEAR_END, YEAR_START, dataset_dir, parse_kst, utc
from .experiment_windows import load_config
from .rainfall import RainfallArchive, SOURCE

SOCKET_BUFFER_BYTES = 4096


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
    data = (json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    began = time.time()
    connection.sendall(data)
    return began, time.time(), len(data)


def run(args):
    start, end = parse_kst(args.start), parse_kst(args.end)
    if (not YEAR_START <= start < end <= YEAR_END or (start - YEAR_START) % INTERVAL
            or (end - YEAR_START) % INTERVAL):
        raise ValueError("재생 구간은 2022년 안의 10분 경계여야 합니다.")
    if not math.isfinite(args.speed) or args.speed < 0:
        raise ValueError("재생 배속은 0 이상의 유한한 값이어야 합니다.")
    period = 600.0 / args.speed if args.speed > 0 else 0.0
    count = (end - start) // INTERVAL
    if not math.isfinite(period * count):
        raise ValueError("재생 배속이 너무 작습니다.")
    archive = RainfallArchive(dataset_dir())
    if getattr(args, "expected_rainfall_sha256", None) not in (None, archive.identity):
        raise ValueError("The selected period requires the frozen 2022 research rainfall.")
    log = open(args.log, "w", encoding="utf-8") if args.log else None
    connection = connect(args.host, args.port)
    totals = {"rows": 0, "blocked_seconds": 0.0, "max_lateness_seconds": 0.0, "bytes": 0}
    try:
        clock = time.time()
        monotonic_start = time.monotonic()
        send(connection, {"type": "hello", "source": SOURCE, "rainfall_sha256": archive.identity,
                          "start": utc(start), "end": utc(end), "interval_count": count, "speed": args.speed,
                          "interval_seconds": 600, "period_seconds": period, "clock_start": clock})
        seq = 0
        for interval, amounts, quality in archive.intervals(start, end):
            release_offset = (seq + 1) * period
            scheduled = clock + release_offset
            wait = monotonic_start + release_offset - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            interval_end = interval + INTERVAL
            observed_at = utc(interval_end - INTERVAL / 10)
            readings = [[code, observed_at, float(amount), int(flag)]
                        for code, amount, flag in zip(archive.codes, amounts, quality) if flag or not math.isnan(amount)]
            message = {"type": "interval", "seq": seq, "interval_start": utc(interval),
                       "interval_end": utc(interval_end), "readings": readings,
                       "scheduled_at": scheduled, "sent_at": time.time()}
            began, finished, size = send(connection, message)
            lateness = began - scheduled
            totals["rows"] += len(readings)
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
    config = load_config()
    windows = {window["id"]: window for window in config["windows"]}
    parser.add_argument("--experiment-window", choices=windows, help="대표 기간 ID (기본: extreme)")
    parser.add_argument("--start", help="사용자 지정 시작, KST 10분 경계")
    parser.add_argument("--end", help="사용자 지정 종료, KST 10분 경계 (포함하지 않음)")
    parser.add_argument("--speed", type=float, default=1.0, help="원본 대비 재생 배속. 0은 대기 없이 전송")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--log", help="메시지별 예정, 송신 시작과 끝 시각을 남길 NDJSON 경로")
    parser.add_argument("--expected-rainfall-sha256", help="선택한 범위에서 사용할 강우 배열의 SHA-256")
    args = parser.parse_args(argv)
    if args.experiment_window and (args.start or args.end):
        parser.error("--experiment-window cannot be combined with --start or --end.")
    if bool(args.start) != bool(args.end):
        parser.error("--start and --end are required together.")
    if not args.start:
        window = windows[args.experiment_window or "extreme"]
        args.start, args.end = window["start_kst"], window["end_exclusive_kst"]
        if args.expected_rainfall_sha256 not in (None, config["rainfall_sha256"]):
            parser.error("The given rainfall SHA-256 differs from the configured experiment identity.")
        args.expected_rainfall_sha256 = config["rainfall_sha256"]
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
