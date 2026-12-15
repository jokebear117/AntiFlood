"""Replay scheduled arrivals against a single measured service trace, without TCP."""
from hashlib import file_digest
import json
from pathlib import Path
import sys

import numpy as np


def replay(service, period, capacity=4):
    arrival = np.arange(len(service))*period
    start = np.empty(len(service))
    finish = np.empty(len(service))
    free = 0.
    for i, duration in enumerate(service):
        start[i] = max(free, arrival[i])
        free = finish[i] = start[i]+duration
    delay = finish-arrival
    # Starts at an arrival instant precede counting waiting jobs. Exclude the one in service.
    waiting = np.arange(1, len(service)+1)-np.searchsorted(start, arrival, side="right")
    peak = int(np.argmax(waiting))
    clear = np.flatnonzero((waiting == 0) & (np.arange(len(service)) > peak))
    recovered = float(arrival[clear[0]]-arrival[peak]) if clear.size else None
    upstream = np.maximum(waiting-capacity, 0)
    return dict(period_s=period, missed=int((delay > period).sum()),
                latency_mean_s=float(delay.mean()), latency_p95_s=float(np.quantile(delay,.95)),
                latency_max_s=float(delay.max()), wait_sum_s=float((start-arrival).sum()),
                queue_peak=int(min(capacity, waiting.max())), upstream_peak=int(upstream.max()),
                arrivals_over_capacity=int((upstream > 0).sum()),
                first_peak_seq=peak if waiting.max() else None,
                next_zero_wait_arrival_after_peak_s=recovered if waiting.max() else 0.,
                drain_after_last_arrival_s=float(delay[-1]),
                published_per_s=float(len(service)/finish[-1]))


def trace(run):
    raw = run/"stream.ndjson"
    with raw.open("rb") as f:
        digest = file_digest(f, "sha256").hexdigest()
    rows = [json.loads(line) for line in raw.read_text().splitlines()]
    info = json.loads((run/"stream-summary.json").read_text())
    manifest = json.loads((run/"run_manifest.json").read_text())
    if (manifest["window"] != "extreme" or manifest["threads"] != 8 or info["queue_size"] != 4
            or any(info["consumer"].values()) or any(info["receiver"].values())
            or [r["seq"] for r in rows] != list(range(294))):
        raise ValueError("Expected a complete 8-thread Extreme trace with queue size four")
    service = np.array([r["published_at"]-r["dequeued_at"] for r in rows])
    if not np.isfinite(service).all() or (service <= 0).any():
        raise ValueError("Invalid service time")
    gaps = np.array([b["dequeued_at"]-a["published_at"] for a,b in zip(rows,rows[1:])])
    return dict(sha256=digest, omitted_gaps_s=float(gaps.sum()), service_s=service.tolist())


def simulate(data):
    service = np.asarray(data["service_s"])
    if len(service) != 294 or not np.isfinite(service).all() or (service <= 0).any():
        raise ValueError("Invalid service trace")
    return dict(sha256=data["sha256"], count=len(service), service_mean_s=float(service.mean()),
                          service_p95_s=float(np.quantile(service,.95)), service_max_s=float(service.max()),
                          omitted_gaps_s=data["omitted_gaps_s"], busy_per_s=float(1/service.mean()),
                          scenarios=[replay(service,p) for p in (600,60,10,6,3)])


if __name__ == "__main__":
    if len(sys.argv) == 3:
        records = [trace(Path(arg)) for arg in sys.argv[1:]]
        with Path("service.json").open("x") as f:
            json.dump(records, f)
            f.write("\n")
    elif len(sys.argv) == 2:
        records = json.loads(Path(sys.argv[1]).read_text())
    else:
        sys.exit("Pass two raw run directories or one service.json")
    print(json.dumps([simulate(data) for data in records], indent=2, allow_nan=False))
