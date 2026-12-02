"""Check the TCP stream path against direct file reading on a small grid; writes only to a temporary folder.

Run from the repository root in the prepared WSL environment:
    python scripts/check-stream.py
1. Depths received through producer -> TCP -> bounded queue -> consumer equal a direct SimulationSession fed by
   iter_rain_intervals with the same nearest-gauge policy, bit for bit.
2. Stopping the consumer mid-stream and resuming from its checkpoint gives the same depths, and the running
   statistics and interval records count every interval exactly once.
3. An interval with more missing gauges than the policy allows ends the segment instead of being filled.
4. Duplicate messages are dropped and counted; a sequence gap and an invalid reading are reported.
"""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np

BOUNDS = "127.005,37.470,127.065,37.535"
PYTHON = sys.executable


def environment(output):
    return {**os.environ, "ANTIFLOOD_BOUNDS": BOUNDS, "ANTIFLOOD_OUTPUT": str(output)}


def consumer(output, port, *extra):
    return subprocess.Popen([PYTHON, "-m", "antiflood.consumer", "--port", str(port), "--save-every", "1", *extra],
                            env=environment(output), stdout=subprocess.PIPE, text=True)


def producer(output, port, start, end):
    return subprocess.run([PYTHON, "-m", "antiflood.producer", "--start", start, "--end", end, "--speed", "0",
                           "--port", str(port)], env=environment(output), capture_output=True, text=True)


def finish(process):
    out, _ = process.communicate(timeout=300)
    return json.loads(out.strip().splitlines()[-1])


def frames(output, run_id):
    directory = output / "frames" / run_id
    result = []
    for path in sorted(directory.glob("[0-9]*.npz")):
        with np.load(path) as arrays:
            result.append(arrays["depth"])
    return result


def direct(start, end):
    os.environ["ANTIFLOOD_BOUNDS"] = BOUNDS
    from antiflood.data import dataset_dir, iter_rain_intervals, load_gauges, load_grid, nearest_gauge_order, parse_kst
    from antiflood.simulation import NativeEngine, SimulationSession
    from antiflood.tiles import TileGrid

    dataset = dataset_dir()
    grid = load_grid(dataset)
    gauges, gauge_map = load_gauges(dataset, grid)
    session = SimulationSession(grid, TileGrid(grid), NativeEngine(), gauge_map, len(gauges), parse_kst(start), 4)
    depths = []
    for interval in iter_rain_intervals(dataset, tuple(g[0] for g in gauges), parse_kst(start), parse_kst(end),
                                        nearest_gauge_order(gauges)):
        session.set_rain(interval)
        while not session.advance_step():
            pass
        depths.append(session.depth.reshape(grid.valid.shape).astype(np.float32))
    return depths, [g[0] for g in gauges]


def crafted(port, messages):
    with socket.create_connection(("127.0.0.1", port)) as connection:
        for message in messages:
            connection.sendall((json.dumps(message) + "\n").encode())
        connection.shutdown(socket.SHUT_WR)
        try:
            connection.recv(1)
        except OSError:
            pass


def interval(seq, start, readings):
    from antiflood.data import INTERVAL, parse_kst, utc
    begin = parse_kst(start) + INTERVAL * seq
    return {"type": "interval", "seq": seq, "interval_start": utc(begin), "interval_end": utc(begin + INTERVAL),
            "readings": readings, "irregular": [], "scheduled_at": time.time(), "sent_at": time.time()}


def main():
    start, end = "2022-08-08T18:00", "2022-08-08T22:00"
    expected, codes = direct(start, end)
    results = {}
    with TemporaryDirectory() as temporary:
        output = Path(temporary)
        process = consumer(output, 8801)
        producer(output, 8801, start, end)
        summary = finish(process)
        run_id = json.loads((output / "streams" / summary["stream_id"] / "stream.json").read_text())["segments"][0]["run_id"]
        received = frames(output, run_id)
        assert len(received) == len(expected), (len(received), len(expected))
        assert all(np.array_equal(a, b) for a, b in zip(received, expected)), "stream depth differs from direct reading"
        assert summary["queue_length_max"] <= 4
        results["stream_equals_direct_bitwise"] = len(expected)
        uninterrupted_sha = json.loads((output / "frames" / run_id / "run.json").read_text())["conditions"]["input_sha256"]

        process = consumer(output, 8802)
        stream_id = json.loads(process.stdout.readline())["stream_id"]
        metrics = output / "streams" / stream_id / "metrics.ndjson"
        sender = subprocess.Popen([PYTHON, "-m", "antiflood.producer", "--start", start, "--end", end, "--speed", "600",
                                   "--port", "8802"], env=environment(output), stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        while not metrics.exists() or len(metrics.read_text().splitlines()) < 10:
            time.sleep(0.2)
        process.send_signal(signal.SIGTERM)
        stopped = finish(process)
        sender.wait(timeout=60)
        checkpoint = json.loads((output / "streams" / stream_id / "checkpoint.json").read_text())
        resume_at = checkpoint["next_interval_start"]
        from antiflood.data import KST, parse_utc
        resume_kst = parse_utc(resume_at).astimezone(KST).strftime("%Y-%m-%dT%H:%M")
        process = consumer(output, 8803, "--resume", stream_id)
        producer(output, 8803, resume_kst, end)
        resumed = finish(process)
        run_id = checkpoint["run_id"]
        received = frames(output, run_id)
        assert stopped["intervals_computed"] < len(expected) and resumed["status"] == "completed"
        assert len(received) == len(expected) and all(np.array_equal(a, b) for a, b in zip(received, expected)), \
            "resumed depth differs"
        lines = [json.loads(line) for line in (output / "streams" / stream_id / "metrics.ndjson").read_text().splitlines()]
        assert resumed["intervals_computed"] == len(expected) == len(lines), (resumed["intervals_computed"], len(lines))
        assert len({line["interval_start"] for line in lines}) == len(lines) and resumed["segments"] == 1
        assert abs(resumed["calculation_seconds"] - sum(line["calculation_seconds"] for line in lines)) < 1e-6
        resumed_run = json.loads((output / "frames" / run_id / "run.json").read_text())
        assert resumed_run["conditions"]["input_sha256"] == uninterrupted_sha, "resumed input fingerprint differs"
        results["stop_resume_bitwise"] = {"stopped_after": stopped["intervals_computed"], "resumed_from": resume_kst,
                                          "statistics_counted_once": resumed["intervals_computed"],
                                          "input_fingerprint_continues": True}

        assert len(codes) > 4, "the check needs more gauges than the substitution limit"
        full = [[code, "2022-08-08T18:09:00+09:00", "0.5"] for code in codes]
        process = consumer(output, 8804)
        process.stdout.readline()
        crafted(8804, [{"type": "hello", "start": interval(0, start, [])["interval_start"], "period_seconds": 0},
                       interval(0, start, full), interval(1, start, full[:1]), interval(2, start, full),
                       {"type": "end", "seq": 3}])
        gap = finish(process)
        assert gap["status"] == "completed" and gap["gap_intervals"] == 1 and gap["segments"] == 2, gap
        closed = (output / "streams" / gap["stream_id"] / "segments.ndjson").read_text().splitlines()
        assert len(closed) == 2 and [json.loads(line)["end_reason"] for line in closed] == ["gap", "end"], closed
        computed = [json.loads(line) for line in (output / "streams" / gap["stream_id"] / "metrics.ndjson").read_text().splitlines()]
        computed = [line for line in computed if not line["gap"]]
        runs = [json.loads((output / "frames" / json.loads(line)["run_id"] / "run.json").read_text()) for line in closed]
        # Each segment's run describes only its own intervals.
        assert all(abs(run["calculation_seconds"] - line["calculation_seconds"]) < 1e-9 for run, line in zip(runs, computed))
        assert runs[0]["conditions"]["input_sha256"] != runs[1]["conditions"]["input_sha256"]
        results["gap_splits_segments"] = {"gap_intervals": gap["gap_intervals"], "segments": gap["segments"],
                                          "per_segment_calculation_and_fingerprint": True}

        process = consumer(output, 8805, "--save-every", "0")
        stream_id = json.loads(process.stdout.readline())["stream_id"]
        good = [[codes[0], "2022-08-08T18:09:00+09:00", "1.5"], [codes[1], "2022-08-08T18:09:00+09:00", "-3"]]
        first = interval(0, start, good)
        crafted(8805, [{"type": "hello", "start": first["interval_start"], "period_seconds": 0},
                       first, first, interval(2, start, good)])
        process.communicate(timeout=120)
        status = json.loads((output / "streams" / stream_id / "stream.json").read_text())
        assert status["status"] == "error" and "순번" in status["error"], status
        assert status["summary"]["duplicate_messages"] == 1 and status["summary"]["invalid_readings"] >= 1
        results["duplicate_gap_invalid_detected"] = True
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
