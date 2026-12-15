"""Feed SFINCS from a rainfall stream: producer process -> TCP -> bounded queue -> SFINCS consumer.

    python -m antiflood.sfincs_v2.rain_stream --window extreme --speed 0 --queue 4 --intervals 48

The producer (antiflood.producer) replays the frozen 2022 archive. The receiver thread and the
bounded queue (antiflood.stream_transport) validate order, interval length and station values, and block when the
queue is full, so the socket buffers fill and the producer's send blocks: no input is dropped or skipped. The SFINCS
loop (run.run_event) takes one interval at a time and keeps the engine state between them.

This is a Historical Stream Replay that the system can slow down. Backpressure on it says nothing about controlling
a real observation feed; there, a slow consumer would show up as lateness, which is recorded per interval.
"""

import argparse
from collections import OrderedDict
import json
from pathlib import Path
import queue
import socket
import subprocess
import sys
from threading import Event
import time

from .. import data as legacy
from ..producer import SOCKET_BUFFER_BYTES
from ..stream_transport import Inbox, Receiver, StreamError

DUPLICATE_MEMORY = 64  # digests kept to tell a harmless retransmission from a conflicting one


class RainStream:
    """Callable input source for run.run_event: source(start, end) yields (RainInterval or None, timestamps)."""

    def __init__(self, out, *, speed=0.0, queue_size=4, host="127.0.0.1"):
        if queue_size < 1:
            raise ValueError("--queue must be positive to bound buffered intervals")
        self.out, self.speed, self.queue_size, self.host = out, speed, queue_size, host
        self.counts = {"duplicates": 0, "gaps": 0}

    def __call__(self, start, end):
        dataset = legacy.dataset_dir()
        codes = [gauge[0] for gauge in legacy.read_gauge_points(dataset)]
        stop = Event()
        inbox = Inbox(maxsize=self.queue_size)
        self.out.mkdir(parents=True, exist_ok=True)
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_BYTES)
            listener.bind((self.host, 0))
            listener.listen(1)
            receiver = Receiver(listener, inbox, codes, frozenset(codes), stop)
            receiver.start()
            kst = "%Y-%m-%dT%H:%M"
            with (self.out / "producer.log").open("wb") as log:
                producer = subprocess.Popen(
                    [sys.executable, "-m", "antiflood.producer", "--start", f"{start.astimezone(legacy.KST):{kst}}",
                     "--end", f"{end.astimezone(legacy.KST):{kst}}", "--speed", str(self.speed),
                     "--host", self.host, "--port", str(listener.getsockname()[1]),
                     "--log", str(self.out / "producer.ndjson")],
                    cwd=legacy.ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            try:
                yield from self.consume(inbox, receiver, producer)
            finally:
                stop.set()
                receiver.disconnect()
                if producer.poll() is None:
                    producer.terminate()
                try:
                    producer.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    producer.kill()
                receiver.join(timeout=5)
                self.write_summary(receiver)

    def consume(self, inbox, receiver, producer):
        next_seq = 0
        digests = OrderedDict()
        while True:
            try:
                item = inbox.get(timeout=0.5)
            except queue.Empty:
                if producer.poll() not in (None, 0) and inbox.empty():
                    raise StreamError(f"the rainfall producer exited with code {producer.returncode}")
                continue
            kind = item["type"]
            if kind == "hello":
                self.hello = {k: v for k, v in item.items() if k != "type"}
                continue
            if kind == "error":
                raise StreamError(item["message"])
            if kind == "end":
                self.end = {k: v for k, v in item.items() if k != "type"}
                return
            seq = item["seq"]
            if seq < next_seq:
                if digests.get(seq) != item["digest"]:
                    raise StreamError(f"conflicting or too old retransmission of interval {seq}")
                self.counts["duplicates"] += 1
                continue
            digests[seq] = item["digest"]
            if len(digests) > DUPLICATE_MEMORY:
                digests.popitem(last=False)
            next_seq += 1
            dequeued = time.time()
            start = item["start"].astimezone(legacy.KST)
            interval = legacy.make_rain_interval(start, item["amounts"], item["quality"])
            if interval is None:
                self.counts["gaps"] += 1
            yield interval, {
                "seq": seq, "interval_start": start.isoformat(), "scheduled_at": item["scheduled_at"],
                "sent_at": item["sent_at"], "received_at": item["received_at"], "queued_at": item["queued_at"],
                "dequeued_at": dequeued, "receiver_blocked_s": item["put_wait_seconds"],
                "queue_length_after_put": item["queue_length_after_put"],
                "substituted": [] if interval is None else list(interval.substituted)}

    def write_summary(self, receiver):
        summary = {"speed": self.speed, "queue_size": self.queue_size, "consumer": self.counts,
                   "receiver": receiver.counts, "hello": getattr(self, "hello", None), "end": getattr(self, "end", None)}
        (self.out / "stream-summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")


def main(argv=None):
    from .run import run_event

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--static-dir", default=str(legacy.dataset_dir() / "processed/sfincs_v2/seoul_final"))
    parser.add_argument("--window", default="extreme", help="representative period id in EXPERIMENT_WINDOWS.json")
    parser.add_argument("--run-id")
    parser.add_argument("--speed", type=float, default=0.0, help="replay speed; 0 sends as fast as backpressure allows")
    parser.add_argument("--queue", type=int, default=4, help="bounded queue length (intervals)")
    parser.add_argument("--intervals", type=int, help="stop after this many intervals")
    parser.add_argument("--threads", type=int)
    parser.add_argument("--out-root", type=Path, help="directory under which to create the run")
    parser.add_argument("--display", action="store_true", help="also publish dashboard frames, as a live run does")
    args = parser.parse_args(argv)
    run_id = args.run_id or f"stream-{args.window}-{time.strftime('%Y%m%d-%H%M%S')}"
    out = (args.out_root or legacy.ROOT / "outputs/runs") / run_id
    stream = RainStream(out, speed=args.speed, queue_size=args.queue)
    on_frame = None
    if args.display:
        from .dashboard import LiveFrames

        on_frame = LiveFrames(out / "dashboard").append
    directory, manifest = run_event(args.static_dir, run_id=run_id, window=args.window, threads=args.threads,
                                    stop_after=args.intervals, source=stream, on_frame=on_frame, out_root=args.out_root)
    print(directory)
    print(json.dumps({k: manifest[k] for k in ("intervals_completed", "stopped", "timing_s", "peak_rss_mb")}, indent=1))


if __name__ == "__main__":
    main()
