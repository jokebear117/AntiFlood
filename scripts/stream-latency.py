"""Aggregate the per-interval latency of a TCP stream run from its raw rows, and keep the rows beside the result.

    python scripts/stream-latency.py <run_id> [--reference final_extreme]

Reads outputs/runs/<run_id>/stream.ndjson (one row per interval, Unix seconds), stream-summary.json and budgets.csv.
Writes docs/results/sfincs-v2/stream-dashboard-<run_id>.json and copies the raw rows to
docs/results/sfincs-v2/stream-dashboard-<run_id>.ndjson, so every figure can be recomputed with this script.
Percentiles are linear (numpy default). With --reference, flooded area and external inflow per interval are compared
with the budgets.csv of a run that read the same rainfall directly.
"""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PERIOD_S = 600.0


def stats(values):
    v = np.asarray(values, dtype=np.float64)
    return {"mean": round(float(v.mean()), 3), "p95": round(float(np.quantile(v, 0.95)), 3),
            "max": round(float(v.max()), 3)}


def budgets(path):
    with path.open(encoding="utf-8") as source:
        return [(row["end_kst"], float(row["flooded_area_m2"]), float(row["qext_m3"])) for row in csv.DictReader(source)]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run")
    parser.add_argument("--reference")
    parser.add_argument("--runs-root", type=Path, help="directory containing run IDs")
    parser.add_argument("--summary-only", action="store_true", help="keep raw rows in the original run directory")
    args = parser.parse_args()
    runs = args.runs_root or Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "runs"
    run = runs / args.run
    raw = run / "stream.ndjson"
    rows = [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines() if line.strip()]
    summary = json.loads((run / "stream-summary.json").read_text(encoding="utf-8"))
    manifest = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))

    def span(end, start):
        return [r[end] - r[start] for r in rows]

    sent = span("published_at", "sent_at")
    result = {
        "run": args.run, "intervals": len(rows), "seq": [rows[0]["seq"], rows[-1]["seq"]],
        "settings": {"speed": summary.get("speed"), "queue_size": summary.get("queue_size"),
                     "threads": manifest.get("threads"), "window": manifest.get("window"),
                     "note": "speed 0 sends as fast as backpressure allows; 600 s is the period a real-time 10-minute "
                             "feed would allow"},
        "per_interval_s": {
            "sent_to_published": stats(sent), "received_to_published": stats(span("published_at", "received_at")),
            "dequeued_to_published": stats(span("published_at", "dequeued_at")),
            "queue_wait": stats(span("dequeued_at", "queued_at")),
            "physics": stats([r["physics_s"] for r in rows]), "frame": stats([r["frame_s"] for r in rows]),
            "analysis": stats([r["analysis_s"] for r in rows]), "display": stats([r["display_s"] for r in rows])},
        f"over_{int(PERIOD_S)}s_period": int(sum(s > PERIOD_S for s in sent)),
        "wall_s": {"stream_total": round(rows[-1]["published_at"] - rows[0]["sent_at"], 1)},
        "queue_length_max": max(r["queue_length_after_put"] for r in rows),
        "receiver_blocked_s_total": round(sum(r["receiver_blocked_s"] for r in rows), 1),
        "producer": {"blocked_s": round(summary["end"]["blocked_seconds"], 1),
                     "max_lateness_s": round(summary["end"]["max_lateness_seconds"], 1)},
        "input_checks": {**summary["consumer"], **summary["receiver"]},
        "peak_parent_rss_mb": max(r.get("parent_rss_mb") or 0 for r in rows),
    }
    for key in ("engine_s", "grid_map_s"):
        if all(key in row for row in rows):
            result["per_interval_s"][key.removesuffix("_s")] = stats([r[key] for r in rows])
    if args.reference:
        mine, ref = budgets(run / "budgets.csv"), budgets(runs / args.reference / "budgets.csv")
        same = [(a, b) for a, b in zip(mine, ref) if a[0] == b[0]]
        result["equal_to_direct_run"] = {
            "reference": args.reference, "intervals_compared": len(same),
            "max_abs_flooded_area_m2": max(abs(a[1] - b[1]) for a, b in same),
            "max_abs_qext_m3": max(abs(a[2] - b[2]) for a, b in same)}
    target = ROOT / "docs/results/sfincs-v2" / f"stream-dashboard-{args.run}"
    if not args.summary_only:
        shutil.copyfile(raw, target.with_suffix(".ndjson"))
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    result["provenance"] = {
        "raw_rows": str(raw) if args.summary_only else target.with_suffix(".ndjson").name,
        "raw_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
        "rainfall_sha256": summary.get("hello", {}).get("rainfall_sha256"),
        "git_commit_at_aggregation": commit,
        "aggregate": f"python scripts/stream-latency.py {args.run}"
                     + (f" --reference {args.reference}" if args.reference else "")
                     + (f" --runs-root {args.runs_root}" if args.runs_root else "")
                     + (" --summary-only" if args.summary_only else ""),
        "definitions": "sent_to_published = published_at - sent_at; received/dequeued likewise; queue_wait = "
                       "dequeued_at - queued_at; all per interval, Unix seconds",
    }
    target.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
