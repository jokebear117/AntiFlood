"""Check the TCP stream path against direct file reading on a small grid; writes only to a temporary folder.

Run from the repository root in the prepared WSL environment:
    python scripts/check-stream.py
1. Depths received through producer -> TCP -> bounded queue -> consumer equal a direct SimulationSession fed by
   iter_rain_intervals with the same prepared input, bit for bit.
2. Stopping the consumer mid-stream and resuming from its checkpoint gives the same depths, and the running
   statistics and interval records count every interval exactly once.
3. Unresolved rainfall stops calculation at the last valid state and preserves the checkpoint.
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
                            env=environment(output), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def producer(output, port, start, end):
    return subprocess.run([PYTHON, "-m", "antiflood.producer", "--start", start, "--end", end, "--speed", "0",
                           "--port", str(port)], env=environment(output), capture_output=True, text=True)


def finish(process):
    out, error = process.communicate(timeout=300)
    assert process.returncode in (0, 2), error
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
    from antiflood.data import dataset_dir, iter_rain_intervals, load_gauges, load_grid, parse_kst
    from antiflood.simulation import NativeEngine, SimulationSession
    from antiflood.tiles import TileGrid

    dataset = dataset_dir()
    grid = load_grid(dataset)
    gauges, gauge_map = load_gauges(dataset, grid)
    session = SimulationSession(grid, TileGrid(grid), NativeEngine(), gauge_map, len(gauges), parse_kst(start), 4)
    depths = []
    for interval in iter_rain_intervals(dataset, tuple(g[0] for g in gauges), parse_kst(start), parse_kst(end)):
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
    observed = utc(begin + INTERVAL * 0.9)
    return {"type": "interval", "seq": seq, "interval_start": utc(begin), "interval_end": utc(begin + INTERVAL),
            "readings": [[code, observed, amount, 1] for code, amount in readings],
            "scheduled_at": time.time(), "sent_at": time.time()}


def hello(start, count):
    return {"type": "hello", "start": interval(0, start, [])["interval_start"],
            "end": interval(count, start, [])["interval_start"], "interval_count": count,
            "period_seconds": 0, "interval_seconds": 600, "rainfall_sha256": "0" * 64}


def main():
    start, end = "2022-08-08T18:00", "2022-08-08T22:00"
    expected, codes = direct(start, end)
    results = {}
    with TemporaryDirectory() as temporary:
        output = Path(temporary)
        process = consumer(output, 8801)
        producer(output, 8801, start, end).check_returncode()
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
        deadline = time.monotonic() + 120
        while not metrics.exists() or len(metrics.read_text().splitlines()) < 10:
            assert time.monotonic() < deadline and process.poll() is None and sender.poll() is None
            time.sleep(0.2)
        process.send_signal(signal.SIGTERM)
        stopped = finish(process)
        sender.wait(timeout=60)
        checkpoint = json.loads((output / "streams" / stream_id / "checkpoint.json").read_text())
        resume_at = checkpoint["next_interval_start"]
        from antiflood.data import KST, parse_utc
        resume_kst = parse_utc(resume_at).astimezone(KST).strftime("%Y-%m-%dT%H:%M")
        process = consumer(output, 8803, "--resume", stream_id)
        producer(output, 8803, resume_kst, end).check_returncode()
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

        assert len(codes) > 1
        full = [[code, 25.0] for code in codes]
        process = consumer(output, 8804)
        process.stdout.readline()
        crafted(8804, [hello(start, 3),
                       interval(0, start, full), interval(1, start, full[:1]), interval(2, start, full),
                       {"type": "end", "seq": 3, "interval_count": 3}])
        gap = finish(process)
        assert gap["status"] == "input_gap" and gap["gap_intervals"] == 1 and gap["segments"] == 1, gap
        directory = output / "streams" / gap["stream_id"]
        checkpoint = json.loads((directory / "checkpoint.json").read_text())
        assert checkpoint["next_interval_start"] == interval(1, start, [])["interval_start"]
        saved = frames(output, checkpoint["run_id"])
        assert len(saved) == 1 and saved[0].max() > 0
        with np.load(directory / "checkpoint.npz") as arrays:
            assert np.array_equal(arrays["depth"].astype(np.float32), saved[0].ravel())
        results["gap_preserves_nonzero_state"] = True

        process = consumer(output, 8805, "--save-every", "0")
        stream_id = json.loads(process.stdout.readline())["stream_id"]
        first = interval(0, start, full)
        crafted(8805, [hello(start, 3), first, first, interval(2, start, full)])
        process.communicate(timeout=120)
        stopped_directory = output / "streams" / stream_id
        status = json.loads((stopped_directory / "stream.json").read_text())
        assert status["status"] == "error" and "순번" in status["error"], status
        assert status["summary"]["duplicate_messages"] == 1
        saved_state = json.loads((stopped_directory / "checkpoint.json").read_text())
        assert saved_state["next_interval_start"] == interval(1, start, [])["interval_start"]
        process = consumer(output, 8806, "--save-every", "0")
        stream_id = json.loads(process.stdout.readline())["stream_id"]
        invalid = interval(0, start, full)
        invalid["readings"][0][1] = interval(1, start, full)["readings"][0][1]
        crafted(8806, [hello(start, 1), invalid])
        process.communicate(timeout=120)
        status = json.loads((output / "streams" / stream_id / "stream.json").read_text())
        assert status["status"] == "error" and status["summary"]["invalid_readings"] == 1
        results["duplicate_sequence_gap_and_future_reading_detected"] = True
        results["protocol_error_preserves_last_valid_state"] = True
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
