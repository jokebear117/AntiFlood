"""Measure server publication latency for a complete TCP replay with --display.

python scripts/stream-latency.py stream_extreme --reference final_extreme
python scripts/stream-latency.py eval-extreme-reference --archive --periods 600 6
python scripts/stream-latency.py wsl-revised --archive --figure event.svg

Archive mode needs only NumPy and the checked-in rows. It verifies the recorded
latency aggregates, not the separate input counters or the direct-run budgets.
"""

import argparse
import csv
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PERIOD = timedelta(minutes=10)


def stats(values):
    v = np.asarray(values, dtype=np.float64)
    if not np.isfinite(v).all() or (v < 0).any():
        raise ValueError("Expected finite non-negative durations")
    return {"mean": round(float(v.mean()), 3), "p95": round(float(np.quantile(v, 0.95)), 3),
            "max": round(float(v.max()), 3)}


def compare_direct(run, reference, ends):
    def read(directory):
        with (directory / "budgets.csv").open(encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
        if [datetime.fromisoformat(row["end_kst"]) for row in rows] != ends:
            raise ValueError(f"{directory.name}: budget timestamps must match every stream interval in order")
        values = np.array([[float(row["flooded_area_m2"]), float(row["qext_m3"])] for row in rows])
        if not np.isfinite(values).all():
            raise ValueError(f"{directory.name}: non-finite flooded area or inflow")
        return values

    area, inflow = np.abs(read(run) - read(reference)).max(axis=0)
    if (reference / "stream.ndjson").exists():
        raise ValueError("Expected a direct file run as the reference")
    stations = json.loads((ROOT / "EXPERIMENT_WINDOWS.json").read_text(encoding="utf-8"))["station_count"]
    with (run / "forcing.ndjson").open() as tcp, (reference / "forcing.ndjson").open() as direct:
        for i, (a, b, end) in enumerate(zip(map(json.loads, tcp), map(json.loads, direct), ends, strict=True)):
            if (datetime.fromisoformat(a["label"]) + PERIOD != end
                    or any(a[k] != b[k] for k in ("label", "start_s", "end_s", "quality", "gauge_mm"))
                    or len(a["gauge_mm"]) != stations or len(a["quality"]) != stations):
                raise ValueError(f"Rainfall inputs differ or are incomplete at interval {i}")
    return {"reference": reference.name, "intervals_compared": len(ends),
            "identical_gauge_values_and_flags": len(ends) * stations,
            "max_abs_flooded_area_m2": float(area), "max_abs_qext_m3": float(inflow)}


def replay(service, period):
    """Single FIFO consumer, scheduled arrivals, no drops. Waiting includes upstream backlog."""
    if not np.isfinite(period) or period <= 0:
        raise ValueError("The arrival period must be finite and positive")
    delays = []
    delay = 0.0
    for duration in service:
        delay = max(0.0, delay - period) + duration
        delays.append(delay)
    return {"period_s": period, "missed": sum(d > period for d in delays),
            "arrival_to_publish_s": stats(delays), "last_delay_s": round(delays[-1], 3)}


def measure(rows, start, event, end, periods):
    if not rows or start + len(rows) * PERIOD != end or not start <= event < end:
        raise ValueError("Expected a complete replay, including spin-up")
    previous = None
    for i, row in enumerate(rows):
        if (row["seq"] != i or datetime.fromisoformat(row["interval_start"]) != start + i * PERIOD
                or datetime.fromisoformat(row["interval_end"]) != start + (i + 1) * PERIOD):
            raise ValueError(f"Missing or misaligned interval at sequence {i}")
        times = [row[k] for k in ("sent_at", "received_at", "queued_at", "dequeued_at",
                                  "compute_started_at", "computed_at", "published_at")]
        if (not np.isfinite(times).all() or times != sorted(times) or times[-1] <= times[3]
                or (previous is not None and times[3] < previous)):
            raise ValueError(f"Invalid transport or publication timestamps at sequence {i}")
        previous = times[-1]

    def span(a, b):
        return [r[a] - r[b] for r in rows]

    sent = span("published_at", "sent_at")
    service = span("published_at", "dequeued_at")
    metrics = {"sent_to_published": stats(sent), "received_to_published": stats(span("published_at", "received_at")),
               "dequeued_to_published": stats(service), "queue_wait": stats(span("dequeued_at", "queued_at"))}
    for name in ("physics", "frame", "analysis", "display", "engine", "grid_map"):
        key = name + "_s"
        if name in ("engine", "grid_map") and all(key not in r for r in rows):
            continue
        metrics[name] = stats([r[key] for r in rows])
    split = (event - start) // PERIOD
    phases = {}
    for label, part in (("spinup", slice(0, split)), ("event", slice(split, None))):
        phase = rows[part]
        if phase:
            phases[label] = {
                "count": len(phase), "dequeued_to_published_s": stats(service[part]),
                "sent_to_published_s": stats(sent[part]),
                "components_s": {name: stats([r[name + "_s"] for r in phase])
                                 for name in ("physics", "engine", "grid_map", "frame", "analysis", "display")
                                 if name in metrics},
            }
    return {
        "intervals": len(rows), "seq": [rows[0]["seq"], rows[-1]["seq"]], "per_interval_s": metrics,
        "over_600s_period": sum(s > PERIOD.total_seconds() for s in sent),
        "wall_s": {"stream_total": round(rows[-1]["published_at"] - rows[0]["sent_at"], 1)},
        "queue_length_max": max(r["queue_length_after_put"] for r in rows),
        "receiver_blocked_s_total": round(sum(r["receiver_blocked_s"] for r in rows), 1),
        "peak_parent_rss_mb": max(r.get("parent_rss_mb") or 0 for r in rows),
        "phases": phases, "estimated_station_values": sum(len(r["substituted"]) for r in rows),
        "simulated_fifo": [replay(service, p) for p in periods],
    }


def event_chart(rows):
    """Plot each completed event interval separately to retain peaks and consecutive delays."""
    service = np.array([row["published_at"] - row["dequeued_at"] for row in rows])
    engine = np.array([row["engine_s"] for row in rows])
    if (engine > service).any():
        raise ValueError("Engine time exceeds the measured publication span")
    top = max(10, int(np.ceil(service.max() / 5)) * 5)
    def y(s):
        return 232 - 206 * s / top

    width = 760 / len(rows)
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" role="img" viewBox="0 0 840 290">',
           '<title>본 사건에서 대기열 인출부터 지도 게시까지 걸린 시간(초)</title>',
           f'<desc>가장 오래 걸린 구간은 {service.max():.2f}초다. 짙은 부분은 SFINCS 계산 시간이다.</desc>',
           '<g font-family="Dream,Malgun Gothic,sans-serif" font-size="17" fill="#344e5e">']
    for tick in range(0, top + 1, 5):
        svg.append(f'<path d="M60 {y(tick):.2f}h760" stroke="#cfdbdf"/>')
        svg.append(f'<text x="48" y="{y(tick):.2f}" dy=".34em" text-anchor="end">{tick}</text>')
    for values, fill in ((service, "#8ec9bf"), (engine, "#126761")):
        bars = "".join(f"M{60+i*width:.2f} 232V{y(v):.2f}h{width+.02:.2f}V232Z"
                       for i, v in enumerate(values))
        svg.append(f'<path fill="{fill}" shape-rendering="crispEdges" d="{bars}"/>')
    svg.append(f'<path d="M60 {y(10):.2f}h760" stroke="#b03b0b" stroke-width="2" stroke-dasharray="7 5"/>')
    step = max(1, round(len(rows) / 24))  # About four ticks, on the hour.
    for n, row in enumerate(rows, start=1):
        when = datetime.fromisoformat(row["interval_end"])
        if when.minute or when.hour % step or not .16 < n / len(rows) < .84:
            continue
        x = 60 + n * width
        svg.append(f'<path d="M{x:.1f} 232v9" stroke="#647d86"/>')
        svg.append(f'<text x="{x:.1f}" y="271" text-anchor="middle">{when:%H:%M}</text>')
    start, end = (datetime.fromisoformat(rows[i][k]) for i, k in ((0, "interval_start"), (-1, "interval_end")))
    svg.extend([f'<text x="60" y="271">{start:%H:%M}</text>',
                f'<text x="820" y="271" text-anchor="end">{end:%H:%M}</text>', '</g></svg>'])
    return "\n".join(svg) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run")
    parser.add_argument("--reference")
    parser.add_argument("--runs-root", type=Path, help="directory containing run IDs")
    parser.add_argument("--summary-only", action="store_true", help="print only, without writing files")
    parser.add_argument("--archive", action="store_true", help="verify published rows against their summary, read-only")
    parser.add_argument("--periods", nargs="+", type=float, default=[], help="simulate scheduled arrivals in seconds")
    parser.add_argument("--figure", type=Path, help="also write a new event-only SVG, requires engine timings")
    args = parser.parse_args()
    if args.archive:
        if args.reference or args.runs_root:
            parser.error("--archive uses only the checked-in timing data")
        base = ROOT / "docs/results/sfincs-v2" / f"stream-dashboard-{args.run}"
        saved = json.loads(base.with_suffix(".json").read_text(encoding="utf-8"))
        raw = base.with_suffix(".ndjson").read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(raw).hexdigest() != saved["provenance"]["raw_sha256"]:
            raise ValueError("Archived timing rows differ from the recorded SHA-256")
        config = json.loads((ROOT / "EXPERIMENT_WINDOWS.json").read_text(encoding="utf-8"))
        window = next(w for w in config["windows"] if w["id"] == saved["settings"]["window"])
        event, end = map(datetime.fromisoformat, (window["start_kst"], window["end_exclusive_kst"]))
        start = end - saved["intervals"] * PERIOD
    else:
        runs = args.runs_root or Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "runs"
        run = runs / args.run
        manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
        summary = json.loads((run / "stream-summary.json").read_text(encoding="utf-8"))
        if manifest["stopped"] or not summary["end"]:
            raise ValueError("Incomplete TCP run: use a full event for latency aggregation")
        if not manifest.get("display", True) or not (run / "dashboard/index.json").is_file():
            raise ValueError("Server publication latency requires a run with --display")
        start, event, end = (datetime.fromisoformat(manifest[k]) for k in ("tref", "event_start", "end"))
        raw = (run / "stream.ndjson").read_bytes()

    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    result = measure(rows, start, event, end, args.periods)
    result["run"] = args.run
    if args.archive:
        for key in ("run", "intervals", "seq", "per_interval_s", "over_600s_period", "wall_s", "queue_length_max"):
            if result[key] != saved[key]:
                raise ValueError(f"Archived aggregate mismatch: {key}")
        for label, archived in saved.get("phases", {}).items():
            if any(result["phases"][label][key] != value for key, value in archived.items()):
                raise ValueError(f"Archived phase mismatch: {label}")
        result["verified_sha256"] = saved["provenance"]["raw_sha256"]
    else:
        ends = [datetime.fromisoformat(r["interval_end"]) for r in rows]
        frames = json.loads((run / "dashboard/index.json").read_text(encoding="utf-8"))["frames"]
        if (not len(rows) == manifest["intervals_completed"] == summary["end"]["interval_count"]
                or ends != [datetime.fromisoformat(f["time"]) for f in frames]):
            raise ValueError("Stream, manifest and published frames do not cover the same intervals")
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
        result.update(
            settings={"speed": summary["speed"], "queue_size": summary["queue_size"],
                      "threads": manifest["threads"], "window": manifest["window"]},
            producer={"blocked_s": round(summary["end"]["blocked_seconds"], 1),
                      "max_lateness_s": round(summary["end"]["max_lateness_seconds"], 1)},
            input_checks={**summary["consumer"], **summary["receiver"]},
            provenance={"git_commit_at_aggregation": commit.stdout.strip() or None,
                        "raw_rows": "stream.ndjson", "raw_sha256": hashlib.sha256(raw).hexdigest(),
                        "rainfall_sha256": summary["hello"]["rainfall_sha256"]})
        if args.reference:
            result["equal_to_direct_run"] = compare_direct(run, runs / args.reference, ends)
    output = json.dumps(result, ensure_ascii=False, indent=1, allow_nan=False)
    if args.figure:
        if "engine" not in result["per_interval_s"]:
            parser.error("--figure needs rows with engine_s")
        chart = event_chart(rows[(event - start) // PERIOD:])
        with args.figure.open("x", encoding="utf-8", newline="\n") as target:
            target.write(chart)
    if not args.archive and not args.summary_only:
        with (run / "stream-latency.json").open("x", encoding="utf-8") as target:
            target.write(output + "\n")
    print(output)


if __name__ == "__main__":
    main()
