"""Recalculate threshold crossings and alarms from compact event records using only Python."""
import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs/results/sfincs-v2"
RECORDS = RESULTS / "review-area-intervals.ndjson"


def extract(directory, minimum):
    meta = json.loads((directory / "analysis-regions.json").read_bytes())
    codes = [r["code"] for r in meta["regions"]]
    with (directory / "analysis.ndjson").open(encoding="utf-8") as source:
        for row in map(json.loads, source):
            if row["spinup"]:
                continue
            region = row["regions"]
            # Net gain is bounded above by newly flooded area. No other row can cross any tested threshold.
            values = zip(codes, region["new_m2"], region["receded_m2"], strict=True)
            changes = {code: [new, receded] for code, new, receded in values if new >= minimum}
            yield {"time": row["time"], "new_receded_m2": changes}


def alarms(hits, rearm):
    """An alarm requires a gap of at least 'rearm' non-hit intervals since the previous hit."""
    last, fired, first = {}, set(), {}
    for i, code in sorted(hits):
        if code not in last or i - last[code] > rearm:
            fired.add((i, code))
            first.setdefault(code, i)
        last[code] = i
    return fired, first


def compare(rows, threshold, rearm):
    exact, net, nonpositive = set(), set(), 0
    for i, row in enumerate(rows):
        for code, (new, receded) in row["new_receded_m2"].items():
            if not 0 <= receded or not 0 <= new:
                raise ValueError("Areas must be nonnegative")
            if new >= threshold:
                exact.add((i, code))
                nonpositive += new <= receded
            if new - receded >= threshold:
                net.add((i, code))
    a, first_a = alarms(exact, rearm)
    b, first_b = alarms(net, rearm)
    delays = Counter(str((i - first_a[code]) * 10) for code, i in first_b.items())
    return {"threshold_m2": threshold, "hits": len(exact), "missed_hits": len(exact - net),
            "nonpositive_change_hits": nonpositive, "affected_intervals": len({i for i, _ in exact - net}),
            "alarms": {"pixel": len(a), "net": len(b), "both": len(a & b),
                       "pixel_only": len(a - b), "net_only": len(b - a)},
            "first_signals": {"dongs": len(first_a), "never_in_net": sorted(first_a.keys() - first_b.keys()),
                              "delay_minutes": dict(delays)}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, help="also check records against the complete regional Replay")
    parser.add_argument("--export", type=Path, help="write the verified subset of --run to a new file")
    args = parser.parse_args()
    if args.export and not args.run:
        parser.error("--export requires --run")
    summary = json.loads((RESULTS / "review-area.json").read_bytes())
    config = json.loads((ROOT / "EXPERIMENT_WINDOWS.json").read_bytes())
    window = next(w for w in config["windows"] if w["id"] == summary["window"])
    start = datetime.fromisoformat(window["start_kst"])
    if args.run:
        minimum = min(test["threshold_m2"] for test in summary["sensitivity"])
        rows = list(extract(args.run, minimum))
    if not args.export:
        archived = [json.loads(line) for line in RECORDS.read_bytes().splitlines()]
        if args.run and rows != archived:
            raise ValueError("Regional changes differ from the compact record")
        rows = archived
    if (len(rows) != window["interval_count"] or
            any(datetime.fromisoformat(row["time"]) != start + (i + 1) * timedelta(minutes=10)
                for i, row in enumerate(rows))):
        raise ValueError("Missing or misaligned intervals")
    for test in summary["sensitivity"]:
        result = compare(rows, test["threshold_m2"], summary["rearm_intervals"])
        if result != test:
            raise ValueError(f"Different threshold results: {result}")
        print(json.dumps(result, ensure_ascii=False))
    if args.export:
        with args.export.open("x", encoding="utf-8", newline="\n") as out:
            for row in rows:
                out.write(json.dumps(row, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
