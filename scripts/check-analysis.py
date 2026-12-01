"""Check the plan executor against values computed independently from the stored arrays and result files.

Run from the repository root (no Solar call):
    python scripts/check-analysis.py <optimized run id linked to a Reference>
Each check runs a fixed plan through analysis_plan.validate and analysis_executor.execute, then recomputes the same
numbers with direct per-region masks, frame loops and the csv module instead of the executor's bincount reductions.
"""

import csv
import json
import sys

import numpy as np

from antiflood import analysis, analysis_executor, analysis_plan, regions
from antiflood.data import ROOT, dataset_dir

failures = []


def check(name, got, expected, tolerance=1e-6):
    ok = (got is None and expected is None) or (got is not None and expected is not None
                                                 and abs(float(got) - float(expected)) <= tolerance * max(1.0, abs(float(expected))))
    print(f"{'ok  ' if ok else 'FAIL'} {name}: {got} vs {expected}")
    if not ok:
        failures.append(name)


def run(session, raw):
    return analysis_executor.execute(session, analysis_plan.validate(session, raw))


def main():
    session = analysis.Session(ROOT / "outputs/frames", dataset_dir(), sys.argv[1], {})
    run_data = session.run
    catalog = regions.catalog()
    maximum = run_data.maximum()
    gauges = run_data.gauge_map()
    rain_total = np.sum([np.asarray(f["rain_interval_mm"], dtype=np.float64) for f in run_data.frames], axis=0)
    with np.load(run_data.directory / "persistence.npz") as arrays:
        after = arrays["after_rain_intervals"] * float(arrays["interval_seconds"]) / 3600
    elevation = run_data.elevation()
    rate = run_data.drainage()[0]

    # District table with two condition groups.
    result = run(session, {"type": "regional", "group_by": "district", "time": {"type": "full_event"},
                           "metrics": ["event_rain_mm", "event_flooded_share", "elevation_mean_m", "drainage_mean_mm_h"],
                           "groups": [{"name": "A", "condition": "event_rain_mm top 25% and event_flooded_share bottom 25%"},
                                      {"name": "B", "condition": "event_rain_mm bottom 50% and event_flooded_share top 50%"}]})
    values = {}
    for item in catalog.items["district"]:
        mask = regions.region_mask(run_data, "district", item["code"])
        if not mask.any():
            continue
        values[item["code"]] = {"event_rain_mm": float(rain_total[gauges[mask]].mean()),
                                "event_flooded_share": float((maximum[mask] >= 0.05).mean()),
                                "elevation_mean_m": float(np.nanmean(elevation[mask])), "drainage_mean_mm_h": float(rate[mask].mean())}
    rain = np.array([v["event_rain_mm"] for v in values.values()])
    share = np.array([v["event_flooded_share"] for v in values.values()])
    codes = list(values)
    expected_a = {c for c, r, f in zip(codes, rain, share) if r >= np.percentile(rain, 75) and f <= np.percentile(share, 25)}
    expected_b = {c for c, r, f in zip(codes, rain, share) if r <= np.percentile(rain, 50) and f >= np.percentile(share, 50)}
    rows = result["table"]["rows"]
    check("group A members", len({r["code"] for r in rows if r["group"] == "A"} ^ expected_a), 0)
    check("group B members", len({r["code"] for r in rows if r["group"] == "B"} ^ expected_b), 0)
    for row in rows:
        for metric in ("event_rain_mm", "event_flooded_share", "elevation_mean_m", "drainage_mean_mm_h"):
            check(f"{row['label']} {metric}", row[metric], values[row["code"]][metric], 1e-3)

    # Dong ranking inside one district by the after-rain duration.
    result = run(session, {"type": "regional", "group_by": "dong", "within": "강남구", "metrics": ["after_rain_duration_mean_h"],
                           "sort": {"metric": "after_rain_duration_mean_h", "order": "desc"}, "limit": 3})
    expected = []
    for item in catalog.items["dong"]:
        if item["district_name"] != "강남구":
            continue
        mask = regions.region_mask(run_data, "dong", item["code"])
        if mask.any():
            expected.append((float(after[mask].mean()), item["code"]))
    expected.sort(key=lambda pair: -pair[0])
    for row, (value, code) in zip(result["table"]["rows"], expected):
        check(f"강남구 rank {row['rank']} code", row["code"], code) if row["code"] == code else check(f"강남구 rank {row['rank']} code", 0, 1)
        check(f"강남구 rank {row['rank']} after-rain mean", row["after_rain_duration_mean_h"], value, 1e-3)

    # Seoul event and simultaneous flooded areas.
    result = run(session, {"type": "regional", "group_by": "none", "metrics": ["event_flooded_area_m2", "peak_simultaneous_flooded_area_m2"]})
    seoul = regions.run_index(run_data, "district") >= 0
    peak = max(int(((np.asarray(run_data.depth(i)) >= 0.05) & seoul).sum()) for i in range(len(run_data.frames)))
    row = result["table"]["rows"][0]
    check("Seoul event flooded area", row["event_flooded_area_m2"], float(((maximum >= 0.05) & seoul).sum()) * 900, 1e-3)
    check("Seoul peak simultaneous area", row["peak_simultaneous_flooded_area_m2"], peak * 900, 1e-3)

    # Explicit threshold with no match.
    result = run(session, {"type": "regional", "group_by": "district", "metrics": ["event_rain_mm"], "condition": "event_rain_mm >= 500"})
    check("no district at 500 mm", result["counts"]["matched"], int((rain >= 500).sum()))
    check("no-match status", result["status"] == "no_matches", (rain >= 500).sum() == 0)

    # Whole-area maximum over stored frames and the interval with the lowest speedup.
    result = run(session, {"type": "timeseries", "metrics": ["max_depth_m"]})
    depths = [f["max_depth_m"] for f in run_data.frames]
    peak_evidence = next(e for e in result["evidence"] if e["label"].endswith("최고값"))
    check("stored-frame maximum depth", peak_evidence["value"], max(depths), 1e-3)
    reference = {f["time"]: f["update_latency_seconds"] for f in run_data.reference().frames}
    speedups = [reference[f["time"]] / f["update_latency_seconds"] for f in run_data.frames]
    result = run(session, {"type": "timeseries", "metrics": ["speedup"], "rank_intervals": {"metric": "speedup", "order": "asc", "limit": 3}})
    for row, value in zip(result["table"]["rows"], sorted(speedups)):
        check(f"lowest speedup rank {row['rank']}", row["speedup"], value, 1e-3)

    # Experiment values read straight from the result CSV files.
    result = run(session, {"type": "experiment", "experiment": "drainage_sensitivity",
                           "metrics": ["calculation_seconds", "runtime_reduction_pct", "active_block_ratio_step_weighted"]})
    with open(ROOT / "docs/results/drainage-sensitivity/summary.csv", encoding="utf-8") as handle:
        table = {float(r["drainage_scale"]): r for r in csv.DictReader(handle)}
    for row in result["table"]["rows"]:
        source = table[row["drainage_scale"]]
        check(f"drainage {row['drainage_scale']} reference s", row["calculation_seconds|reference"], float(source["reference_s"]), 1e-3)
        check(f"drainage {row['drainage_scale']} optimized s", row["calculation_seconds|optimized"], float(source["optimized_s"]), 1e-3)
        check(f"drainage {row['drainage_scale']} reduction %", row["runtime_reduction_pct|optimized"], float(source["time_reduction"]) * 100, 1e-3)
        check(f"drainage {row['drainage_scale']} active", row["active_block_ratio_step_weighted|optimized"],
              float(source["step_weighted_active_ratio"]), 1e-3)
    result = run(session, {"type": "experiment", "experiment": "resource_scaling", "metrics": ["deadline_miss_ratio", "end_to_end_latency_p95_s"]})
    with open(ROOT / "docs/results/resource-scaling/summary.csv", encoding="utf-8") as handle:
        table = {(int(r["threads"]), r["mode"]): r for r in csv.DictReader(handle)}
    for row in result["table"]["rows"]:
        for mode in ("reference", "optimized"):
            source = table[(row["threads"], mode)]
            check(f"threads {row['threads']} {mode} deadline", row[f"deadline_miss_ratio|{mode}"], float(source["deadline_miss_rate"]), 1e-3)
            check(f"threads {row['threads']} {mode} e2e p95", row[f"end_to_end_latency_p95_s|{mode}"], float(source["e2e_p95_s"]), 1e-3)

    # Invalid plans are stopped before execution.
    for name, raw in {"frame metric over the whole event": {"type": "regional", "metrics": ["flooded_share"], "time": {"type": "full_event"}},
                      "unknown metric": {"type": "regional", "metrics": ["rainfall"]},
                      "field of another plan type": {"type": "regional", "metrics": ["event_rain_mm"], "x": "drainage_scale"},
                      "mixed and/or": {"type": "regional", "metrics": ["event_rain_mm"], "condition": "event_rain_mm > 1 and a > 1 or b > 1"},
                      "time outside the run": {"type": "timeseries", "metrics": ["max_depth_m"], "time_range": {"start": "2022-08-20T00:00+09:00"}},
                      "region outside Seoul": {"type": "regional", "group_by": "none", "metrics": ["event_flooded_share"],
                                               "region": {"type": "dong", "name": "판교동"}}}.items():
        try:
            analysis_plan.validate(session, raw)
            check(f"rejected: {name}", 0, 1)
        except analysis_plan.PlanErrors as exc:
            print(f"ok   rejected: {name} ({exc.status}: {exc.errors[0]['code']})")
    print(json.dumps({"failures": failures}, ensure_ascii=False))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
