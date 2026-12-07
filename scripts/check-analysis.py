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

from antiflood import agent, analysis, analysis_executor, analysis_plan, regions
from antiflood.data import ROOT, dataset_dir, seoul_mask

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

    # Independently count flooded cells and area-weighted rain for the post-rain ranking.
    post_result = run(session, {"type": "regional", "group_by": "dong", "time": {"type": "full_event"},
                                "metrics": ["post_rain_flood_h", "rain_end_flooded_area_m2", "post_rain_remaining_share"],
                                "sort": {"metric": "post_rain_flood_h", "order": "desc"}, "limit": 5})
    masks = [regions.region_mask(run_data, "dong", row["code"]) for row in post_result["table"]["rows"]]
    counts = [[] for _ in masks]
    for i in range(len(run_data.frames)):
        depth = np.asarray(run_data.depth(i))
        for mask, series in zip(masks, counts):
            series.append(int((depth[mask] >= 0.05).sum()))
    for row, mask, series in zip(post_result["table"]["rows"], masks, counts):
        rain_series = np.array([np.asarray(f["rain_interval_mm"])[gauges[mask]].mean() for f in run_data.frames])
        cumulative = rain_series.cumsum()
        end = next(i for i, value in enumerate(cumulative) if value >= cumulative[-1] * .95)
        below = next((i for i in range(end, len(series)) if series[i] <= series[end] * .1), None)
        stop = below if below is not None else len(series) - 1
        duration = (analysis.parse_time(run_data.frames[stop]["time"]) - analysis.parse_time(run_data.frames[end]["time"])).total_seconds() / 3600
        check(f"{row['label']} post-rain duration", row["post_rain_flood_h"], duration, 1e-3)
        check(f"{row['label']} rain-end area", row["rain_end_flooded_area_m2"], series[end] * 900)
        check(f"{row['label']} remaining share", row["post_rain_remaining_share"], series[-1] / series[end], 1e-3)
        check(f"{row['label']} censored", row["post_rain_censored"], below is None)

    # A valid first sentence must survive an unsupported or repetitive second sentence.
    evidence = post_result["evidence"]
    duration = next(e for e in evidence if e["metric"] == "post_rain_flood_h" and e.get("censored"))
    lead = "기록이 끝나 실제 지속 시간 순위는 확정할 수 없습니다."
    raw_answer = {"answer": lead + f" 지속 시간은 {duration['display']}입니다.", "answer_evidence_ids": [duration["id"]]}
    checked = agent.check_answer(raw_answer, post_result, "침수 지속 시간을 알려줘")
    check("kept valid first sentence", checked["answer"]["text"] == lead, True)
    check("rejected unqualified duration", len(checked["rejected"]), 1)
    raw_answer["answer"] = f"지속 시간은 {duration['display']} 이상입니다."
    check("kept duration lower bound", agent.check_answer(raw_answer, post_result, "")['answer'] is not None, True)

    # Seoul event and simultaneous flooded areas.
    result = run(session, {"type": "regional", "group_by": "none", "metrics": ["event_flooded_area_m2", "peak_simultaneous_flooded_area_m2"]})
    seoul = run_data.valid & seoul_mask(run_data.valid.shape, run_data.affine, all_touched=False, crs=run_data.crs)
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

    # Preserve both modes and only the explicitly requested experiment metrics, including asks.
    goal = "CPU 스레드 수를 바꾸면 Reference와 Optimized의 계산 시간과 속도 배율이 어떻게 달라져?"
    raw = {"type": "experiment", "experiment": "resource_scaling", "x": "threads", "where": {"mode": "optimized"},
           "metrics": ["calculation_seconds", "speedup", "end_to_end_latency_p95_s", "deadline_miss_ratio", "throughput_per_s"],
           "asks": [{"text": "계산 시간", "kind": "series", "metrics": ["calculation_seconds"]},
                    {"text": "속도 배율", "kind": "series", "metrics": ["speedup"]},
                    {"text": "지연", "kind": "series", "metrics": ["end_to_end_latency_p95_s"]}]}
    plan = analysis_plan.validate(session, raw, goal)
    result = analysis_executor.execute(session, plan)
    check("explicit metrics only", set(plan["metrics"]) == {"calculation_seconds", "speedup"}, True)
    check("no unrelated asks", len(plan["asks"]), 2)
    keys = {c["key"] for c in result["table"]["columns"]}
    check("both experiment modes", {"calculation_seconds|reference", "calculation_seconds|optimized"} <= keys, True)
    check("speedup chart retained", any(s["unit"] == "x" for c in result["charts"] for s in c.get("series", [])), True)
    check("natural experiment units", " s" not in analysis_executor.experiment_direction(result), True)
    lead = "스레드 수를 늘리면 두 방식 모두 계산 시간이 줄어듭니다."
    raw_answer = {"answer": lead + " Reference는 150.8초에서 59.08초로, Optimized는 121.4초에서 42.71초로 감소합니다.",
                  "answer_evidence_ids": [e["id"] for e in result["evidence"]]}
    checked = agent.check_answer(raw_answer, result, goal)
    check("kept experiment first sentence", checked["answer"]["text"] == lead, True)
    check("rejected table reread", len(checked["rejected"]), 1)

    # What the question names but the plan left out: added when computable, otherwise reported, never silently lost.
    goal = "비가 그친 뒤에도 침수가 오래 남은 행정동 5곳을 찾아 수심 변화와 배수능력을 보여줘."
    raw = {"type": "regional", "group_by": "dong", "selection": "rank_all", "metrics": ["post_rain_flood_h"],
           "sort": {"metric": "post_rain_flood_h", "order": "desc"}, "limit": 10,
           "asks": [{"text": "강우 종료 후 침수 지속", "kind": "value", "metrics": ["post_rain_flood_h"]},
                    {"text": "수심 변화", "kind": "series", "metrics": ["max_depth_m"]}]}
    plan = analysis_plan.validate(session, raw, goal)
    check("named drainage added", "drainage_mean_mm_h" in plan["metrics"], True)
    check("asked count applied", plan["limit"], 5)
    check("depth series kept", plan.get("series_metric") == "max_depth_m", True)
    raw = {"type": "run_summary", "metrics": ["calculation_seconds"]}
    plan = analysis_plan.validate(session, raw, "계산 시간을 시각화해줘")
    check("'시각화' is not a time question", plan["gaps"] == [], True)
    raw = {"type": "run_summary", "metrics": ["max_depth_m"]}
    try:
        analysis_plan.validate(session, raw, "최대 수심은 언제였어?")
        check("doubt sent back on first plan", 0, 1)
    except analysis_plan.PlanErrors as exc:
        check("doubt sent back on first plan", exc.retry, True)
    plan = analysis_plan.validate(session, raw, "최대 수심은 언제였어?", final=True)
    check("final plan runs with the doubt as a gap", [gap["text"] for gap in plan["gaps"]] == ["질문한 시각이나 시간 변화"], True)
    result = analysis_executor.execute(session, plan)
    check("gap reported as unanswered", any(not item["done"] and item["text"] == "질문한 시각이나 시간 변화" for item in result["coverage"]), True)
    raw = {"type": "regional", "group_by": "dong", "selection": "rank_all", "metrics": ["event_flooded_share"]}
    plan = analysis_plan.validate(session, raw, "강남구 행정동 중 침수 비율이 높은 3곳", final=True)
    check("unscoped district reported", [gap["text"] for gap in plan["gaps"]] == ["강남구"], True)
    raw = {"type": "regional", "group_by": "district", "selection": "rank_all", "metrics": ["event_flooded_share"]}
    plan = analysis_plan.validate(session, raw, "강남구와 서초구의 침수 비율을 비교해줘")
    check("district named in a district table is covered", plan["gaps"] == [], True)

    raw = {"type": "experiment", "experiment": "block_size", "x": "block_cells", "where": {"event": "extreme"},
           "metrics": ["runtime_reduction_pct"]}
    plan = analysis_plan.validate(session, raw, "Block 크기에 따라 극한 호우와 국지성 호우에서 계산 시간 단축률이 어떻게 달라졌어?")
    check("named events kept in the comparison", set(plan["where"]["event"]) == {"extreme", "localized"}, True)
    plan = analysis_plan.validate(session, raw, "극한 호우에서 Block 크기에 따라 단축률이 어떻게 달라졌어?")
    check("one named event stays fixed", plan["where"]["event"] == ["extreme"], True)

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
