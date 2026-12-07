"""Q6: the consumer computes only from what it has received. An independent NDJSON sender (not antiflood.producer)
drives the real consumer process. Writes outputs/audit/independent/q6_stream.json."""

import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

from common import OUT, write
from antiflood.data import KST, dataset_dir, iter_rain_intervals, load_gauges, load_grid
from antiflood.rainfall import RainfallArchive
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid

BOUNDS = (127.015, 37.485, 127.045, 37.505)
START = datetime(2022, 8, 8, 19, 0, tzinfo=KST)
COUNT = 14
SPLIT = 8
STREAM_OUT = OUT / "stream"
YEAR = datetime(2022, 1, 1, tzinfo=KST)


def z(t):
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def rows(scale_after=None, missing_at=None):
    archive = RainfallArchive(dataset_dir())
    first = int((START - YEAR) / timedelta(minutes=10))
    out = []
    for k in range(COUNT):
        mm = archive.rows["mm"][first + k].copy()
        q = archive.rows["quality"][first + k].copy()
        if scale_after is not None and k >= SPLIT:
            mm = mm * scale_after + 1.0
        if missing_at is not None and k == missing_at:
            q[:] = 0
            mm[:] = np.nan
        out.append((mm, q))
    return archive, out


class Sender:
    def __init__(self, port, archive):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.archive = archive

    def send(self, message):
        self.sock.sendall((json.dumps(message, allow_nan=False) + "\n").encode())

    def hello(self):
        self.send({"type": "hello", "source": "audit", "rainfall_sha256": self.archive.identity, "start": z(START),
                   "end": z(START + COUNT * timedelta(minutes=10)), "interval_count": COUNT, "speed": 0,
                   "interval_seconds": 600, "period_seconds": 0, "clock_start": time.time()})

    def interval(self, seq, mm, q):
        start = START + seq * timedelta(minutes=10)
        observed = z(start + timedelta(minutes=9))
        readings = [[code, observed, float(a), int(f)] for code, a, f in zip(self.archive.codes, mm, q) if f]
        now = time.time()
        self.send({"type": "interval", "seq": seq, "interval_start": z(start),
                   "interval_end": z(start + timedelta(minutes=10)), "readings": readings,
                   "scheduled_at": now, "sent_at": now})

    def end(self, count):
        self.send({"type": "end", "seq": count, "interval_count": count})

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_WR)
            self.sock.recv(1)
        except OSError:
            pass
        self.sock.close()


def start_consumer(run_id):
    env = {**os.environ, "ANTIFLOOD_OUTPUT": str(STREAM_OUT)}
    proc = subprocess.Popen([sys.executable, "-m", "antiflood.consumer", "--port", "0", "--save-every", "1",
                             "--threads", "4", "--queue", "2", "--run-id", run_id, "--bounds", *map(str, BOUNDS)],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = json.loads(proc.stdout.readline())
    return proc, ready


def finish(proc):
    out, err = proc.communicate(timeout=600)
    return proc.returncode, out.strip().splitlines()[-1] if out.strip() else "", err[-2000:]


def frames(run_id):
    d = STREAM_OUT / "frames" / run_id
    return [np.load(p)["depth"] for p in sorted(d.glob("[0-9][0-9][0-9][0-9][0-9].npz"))]


def status(ready):
    return json.loads((STREAM_OUT / "streams" / ready["stream_id"] / "stream.json").read_text(encoding="utf-8"))


def metric_lines(ready):
    path = STREAM_OUT / "streams" / ready["stream_id"] / "metrics.ndjson"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def run_stream(run_id, data, archive, pause_after=None):
    proc, ready = start_consumer(run_id)
    sender = Sender(ready["port"], archive)
    sender.hello()
    paused = None
    for seq, (mm, q) in enumerate(data):
        if pause_after is not None and seq == pause_after:
            time.sleep(4.0)
            first = (metric_lines(ready), status(ready)["processed_intervals"], len(frames(run_id)))
            time.sleep(4.0)
            second = (metric_lines(ready), status(ready)["processed_intervals"], len(frames(run_id)))
            paused = {"after_sent": pause_after, "at_4s": first, "at_8s": second}
        sender.interval(seq, mm, q)
    sender.end(len(data))
    sender.close()
    code, last, err = finish(proc)
    return {"returncode": code, "status": status(ready)["status"], "paused": paused, "ready": ready}, frames(run_id)


def direct(data):
    """The same inputs without TCP: SimulationSession fed in order, float32 depth per interval like a frame."""
    from antiflood.data import make_rain_interval
    dataset = dataset_dir()
    grid = load_grid(dataset, bounds=BOUNDS, use_drain_raster=False)
    gauges, gauge_map = load_gauges(dataset, grid)
    archive = RainfallArchive(dataset)
    columns = [archive.index[g[0]] for g in gauges]
    s = SimulationSession(grid, TileGrid(grid), NativeEngine(), gauge_map, len(gauges), START, 4)
    out = []
    for k, (mm, q) in enumerate(data):
        interval = make_rain_interval(START + k * timedelta(minutes=10), mm[columns], q[columns])
        s.set_rain(interval)
        while not s.advance_step():
            pass
        s.interval = None
        out.append(s.depth.reshape(grid.valid.shape).astype(np.float32))
    return out


def protocol_errors(archive, data):
    results = {}
    # Duplicate with identical content is dropped; duplicate with different content stops the run.
    for name, tamper in (("duplicate_same", False), ("duplicate_conflict", True)):
        run_id = os.urandom(16).hex()
        proc, ready = start_consumer(run_id)
        s = Sender(ready["port"], archive)
        s.hello()
        for seq in range(3):
            s.interval(seq, *data[seq])
        mm, q = data[1]
        s.interval(1, mm + (5.0 if tamper else 0.0), q)
        for seq in range(3, COUNT):
            s.interval(seq, *data[seq])
        s.end(COUNT)
        s.close()
        code, last, err = finish(proc)
        st = status(ready)
        summary = st.get("summary") or {}
        results[name] = {"returncode": code, "status": st["status"], "frames": len(frames(run_id)),
                         "duplicate_messages": summary.get("duplicate_messages"),
                         "conflicting_messages": summary.get("conflicting_messages"),
                         "error": st.get("error")}
    # A sequence gap is rejected before any physics for the missing interval.
    run_id = os.urandom(16).hex()
    proc, ready = start_consumer(run_id)
    s = Sender(ready["port"], archive)
    s.hello()
    for seq in (0, 1, 3):
        s.interval(seq, *data[seq])
    time.sleep(2)
    s.close()
    code, last, err = finish(proc)
    st = status(ready)
    results["sequence_gap"] = {"returncode": code, "status": st["status"], "frames": len(frames(run_id)),
                               "error": st.get("error")}
    results["pass"] = bool(results["duplicate_same"]["status"] == "completed"
                           and results["duplicate_same"]["frames"] == COUNT
                           and results["duplicate_same"]["duplicate_messages"] == 1
                           and results["duplicate_conflict"]["status"] == "error"
                           and results["duplicate_conflict"]["frames"] == 3
                           and results["sequence_gap"]["status"] == "error" and results["sequence_gap"]["frames"] == 2)
    return results


def main():
    STREAM_OUT.mkdir(parents=True, exist_ok=True)
    archive, base = rows()
    _, changed = rows(scale_after=3.0)
    _, gap = rows(missing_at=10)
    results = {"bounds": BOUNDS, "start": START.isoformat(), "intervals": COUNT, "future_change_from": SPLIT}

    a_info, a = run_stream(os.urandom(16).hex(), base, archive, pause_after=5)
    b_info, b = run_stream(os.urandom(16).hex(), changed, archive)
    same_prefix = all(np.array_equal(a[k], b[k]) for k in range(SPLIT))
    differs_after = all(not np.array_equal(a[k], b[k]) for k in range(SPLIT, COUNT))
    reference = direct(base)
    tcp_equals_direct = len(a) == COUNT and all(np.array_equal(a[k], reference[k]) for k in range(COUNT))
    paused = a_info["paused"]
    results["future_independence"] = {
        "frames": [len(a), len(b)], "identical_before_change": same_prefix, "different_from_change": differs_after,
        "tcp_equals_direct_session_float32": tcp_equals_direct, "status": [a_info["status"], b_info["status"]],
        "pass": bool(same_prefix and differs_after and tcp_equals_direct)}
    results["sender_pause"] = {**paused, "pass": bool(paused["at_4s"] == paused["at_8s"] == (5, 5, 5))}

    g_info, g = run_stream(os.urandom(16).hex(), gap, archive)
    results["missing_interval"] = {"status": g_info["status"], "returncode": g_info["returncode"], "frames": len(g),
                                   "prefix_equals_full_run": all(np.array_equal(g[k], a[k]) for k in range(len(g))),
                                   "checkpoint_exists": (STREAM_OUT / "streams" / g_info["ready"]["stream_id"]
                                                         / "checkpoint.npz").is_file()}
    results["missing_interval"]["pass"] = bool(g_info["status"] == "input_gap" and len(g) == 10
                                               and results["missing_interval"]["prefix_equals_full_run"]
                                               and results["missing_interval"]["checkpoint_exists"])
    results["protocol_errors"] = protocol_errors(archive, base)
    results["all_pass"] = all(v["pass"] for v in results.values() if isinstance(v, dict) and "pass" in v)
    write("q6_stream.json", results)
    for k, v in results.items():
        print(k, v)


if __name__ == "__main__":
    main()
