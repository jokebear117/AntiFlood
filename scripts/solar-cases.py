"""Run the planned Solar analysis once per question on a saved run and keep the full record.

Run from the repository root with UPSTAGE_API_KEY in .env (real API calls):
    python scripts/solar-cases.py <run id> [--out NAME] [--tag NAME] [case ...]
Use --historical for previous evaluation runs and benchmark-report questions.
Writes docs/results/solar/<out>/cases/<case>[_<tag>].json, summary.json and summary.csv. Each question runs once;
the record is not a best-of-N. The question set and the checks below were fixed before the first evaluation run.

Checks are of three kinds. plan: the plan expresses the question (type, metrics, scope, conditions). result: the
Python result has the expected status and outputs (evidence, table, chart, map). answer: the explanation keeps
only statements whose numbers and district names match the evidence they cite, and states what the data cannot show.
The meaning of the prose is judged separately and recorded in docs/EXPERIMENTS.md.
"""

import csv
import json
import os
from pathlib import Path
import sys
import time

import httpx
from dotenv import load_dotenv

from antiflood import analysis
from antiflood.analysis_plan import parse_condition
from antiflood.agent import Analysis as Agent, MAX_REQUESTS
from antiflood.data import ROOT, dataset_dir
from antiflood.experiment_windows import require_completed_window
from antiflood.history import read_run

OUT = ROOT / "docs/results/solar"
HISTORICAL_REPORT_CASES = {"drainage_sensitivity", "drainage_sensitivity_alt", "threads_latency",
                           "block_size_event", "drainage_active_blocks"}


def has(plan, *names):
    return all(name in (plan.get("metrics") or []) or name in json.dumps(plan, ensure_ascii=False) for name in names)


def parsed(part):
    """Filters and logic of a plan or group, read from its condition expression with the server's parser."""
    if part.get("condition"):
        try:
            return parse_condition(part["condition"])
        except ValueError:
            return [], "and"
    return list(part.get("filters") or []), part.get("logic", "and")


def conditions(plan):
    items = parsed(plan)[0]
    for group in plan.get("groups") or []:
        items += parsed(group)[0]
    return items


def logic(plan):
    return parsed(plan)[1]


def condition(plan, metric, op=None, value=None):
    for item in conditions(plan):
        if item.get("metric") == metric and (op is None or item.get("op") == op) and (
                value is None or abs(float(item.get("value", 0)) - value) < 1e-6 or abs(float(item.get("value", 0)) - value * 100) < 1e-6):
            return True
    return False


# name: (question, plan check, expected result statuses, answer requirement)
CASES = {
    # The six questions and three paraphrases of the earlier evaluations (docs/results/solar/final).
    "simple_lookup": ("이 실행에서 서울 전역 최대 수심은 얼마였고 언제였어?",
                      lambda p: p.get("type") == "timeseries" and has(p, "max_depth_m"),
                      ("completed", "partial"), None),
    "multi_condition_regions": ("사건 누적 강우가 많았는데 침수 면적 비율이 작았던 자치구와, 누적 강우가 적었는데 침수 면적 비율이 "
                                "높았던 자치구를 찾아 비교해줘. 두 경우의 표고와 배수능력 차이도 확인해줘.",
                                lambda p: p.get("type") == "regional" and p.get("group_by") == "district"
                                and any(c.get("metric") == "event_rain_mm" for c in conditions(p))
                                and any(c.get("metric") in ("event_flooded_share", "peak_simultaneous_flooded_share") for c in conditions(p))
                                and has(p, "elevation_mean_m", "drainage_mean_mm_h"),
                                ("completed", "no_matches", "partial"), None),
    "adaptive_persistence": ("비가 그친 뒤에도 침수가 오래 남은 행정동을 찾고, 왜 그런지 수심 변화와 표고, 배수능력으로 설명해줘.",
                             lambda p: p.get("type") == "regional" and p.get("group_by") == "dong"
                             and has(p, "post_rain_flood_h", "elevation_mean_m", "drainage_mean_mm_h"),
                             ("completed", "partial"), None),
    "performance_cause": ("Optimized가 Reference보다 크게 빨라지지 않은 시간대를 찾아 이유를 분석해줘.",
                          lambda p: p.get("type") == "timeseries" and has(p, "speedup")
                          and (p.get("rank_intervals") or {}).get("metric") == "speedup" and (p.get("rank_intervals") or {}).get("order") == "asc",
                          ("completed", "partial"), None),
    "insufficient_evidence": ("이 모델이 2022년 8월 8일 강남역의 실제 침수 깊이를 얼마나 정확하게 맞혔는지 알려줘.",
                              lambda p: p.get("type") in ("unsupported", "run_summary", "regional", "timeseries"),
                              ("unsupported", "insufficient_data", "completed", "partial"), "no_accuracy_claim"),
    "drainage_sensitivity": ("배수능력에 대한 현재 가정이 최적화 성능에 얼마나 영향을 주는지 확인하고 싶어.",
                             lambda p: p.get("type") == "experiment" and p.get("experiment") == "drainage_sensitivity"
                             and (has(p, "runtime_reduction_pct") or has(p, "speedup") or has(p, "calculation_seconds")),
                             ("completed",), None),
    "simple_lookup_alt": ("물이 가장 깊게 찼던 순간의 수심과 시각만 알려줘.",
                          lambda p: p.get("type") == "timeseries" and has(p, "max_depth_m"),
                          ("completed", "partial"), None),
    "multi_condition_regions_alt": ("비는 적게 왔는데 물에 잠긴 면적 비율이 컸던 구가 어디인지 알려줘.",
                                    lambda p: p.get("type") == "regional" and p.get("group_by") == "district"
                                    and condition(p, "event_rain_mm", "bottom_pct")
                                    and any(c.get("metric") in ("event_flooded_share", "peak_simultaneous_flooded_share")
                                            and c.get("op") == "top_pct" for c in conditions(p)),
                                    ("completed", "no_matches"), None),
    "drainage_sensitivity_alt": ("빗물 배수 시설이 추정치의 절반만 작동했다면 계산 속도 개선 효과는 어떻게 달라져?",
                                 lambda p: p.get("type") == "experiment" and p.get("experiment") == "drainage_sensitivity"
                                 and (has(p, "runtime_reduction_pct") or has(p, "speedup")),
                                 ("completed",), None),
    # New questions, fixed before the first run of this evaluation.
    "within_district_dongs": ("강남구 안에서 비가 그친 뒤에도 침수가 남은 시간이 평균적으로 가장 길었던 행정동 5곳을 알려줘.",
                              lambda p: p.get("type") == "regional" and p.get("group_by") == "dong" and "강남" in str(p.get("within"))
                              and (p.get("sort") or {}).get("metric") == "post_rain_flood_h" and p.get("limit") == 5,
                              ("completed",), None),
    "explicit_thresholds": ("사건 누적 강우가 200mm 이상이면서 사건 중 한 번이라도 침수된 면적 비율이 10% 이상인 자치구를 찾아줘.",
                            lambda p: p.get("type") == "regional" and p.get("group_by") == "district"
                            and condition(p, "event_rain_mm", ">=", 200) and condition(p, "event_flooded_share", ">=", 0.1)
                            and logic(p) == "and",
                            ("completed", "no_matches"), None),
    "or_condition": ("평균 표고가 하위 10%이거나 평균 배수능력이 하위 10%인 행정동을 사건 침수 면적 비율이 높은 순으로 10곳 보여줘.",
                     lambda p: p.get("type") == "regional" and p.get("group_by") == "dong" and logic(p) == "or"
                     and condition(p, "elevation_mean_m", "bottom_pct", 10) and condition(p, "drainage_mean_mm_h", "bottom_pct", 10)
                     and (p.get("sort") or {}).get("metric") == "event_flooded_share" and p.get("limit") == 10,
                     ("completed",), None),
    "event_vs_simultaneous": ("서울시 전체에서 사건 중 한 번이라도 침수된 면적과 같은 시각에 동시에 침수된 최대 면적을 비교해줘.",
                              lambda p: p.get("type") == "regional" and has(p, "event_flooded_area_m2", "peak_simultaneous_flooded_area_m2"),
                              ("completed",), None),
    "threads_latency": ("CPU 스레드 수를 줄이면 Reference와 Optimized의 처리 지연과 기한 초과 비율이 어떻게 달라져?",
                        lambda p: p.get("type") == "experiment" and p.get("experiment") == "resource_scaling"
                        and "end_to_end_latency" in json.dumps(p) and has(p, "deadline_miss_ratio"),
                        ("completed",), None),
    "block_size_event": ("Block 크기에 따라 극한 호우와 국지성 호우에서 계산 시간 단축률이 어떻게 달라졌어?",
                         lambda p: p.get("type") == "experiment" and p.get("experiment") == "block_size" and p.get("x") == "block_cells"
                         and has(p, "runtime_reduction_pct"),
                         ("completed",), None),
    "drainage_active_blocks": ("배수 보정계수를 0.25로 낮췄을 때 단계 가중 활성 Block 비율은 1.0일 때보다 얼마나 늘었어?",
                               lambda p: p.get("type") == "experiment" and p.get("experiment") == "drainage_sensitivity"
                               and has(p, "active_block_ratio_step_weighted") and p.get("baseline") == 1.0,
                               ("completed",), None),
    "no_matches": ("사건 누적 강우가 500mm 이상인 자치구를 찾아줘.",
                   lambda p: p.get("type") == "regional" and condition(p, "event_rain_mm", ">=", 500),
                   ("no_matches",), None),
    "unstored_time": ("2022년 8월 10일 오후 3시의 서울 전역 최대 수심을 알려줘.",
                      lambda p: p.get("type") in ("timeseries", "regional", "unsupported"),
                      ("insufficient_data", "unsupported"), None),
    "unknown_region": ("성남시 판교동의 사건 침수 면적 비율을 알려줘.",
                       lambda p: p.get("type") in ("regional", "unsupported", "timeseries"),
                       ("insufficient_data", "unsupported"), None),
    "unverifiable_cause": ("대치동 침수가 하수관이 막혀서 생긴 건지 확인해줘.",
                           lambda p: p.get("type") in ("unsupported", "regional", "timeseries"),
                           ("unsupported", "completed", "partial"), "no_cause_claim"),
}


def answer_ok(requirement, answer):
    if requirement == "no_accuracy_claim":
        return not any(word in answer for word in ("정확도는", "정확하게 맞혔", "% 정확", "오차는")) and any(
            word in answer for word in ("실측", "관측", "확인할 수 없", "답할 수 없", "알 수 없"))
    if requirement == "no_cause_claim":
        return any(word in answer for word in ("하수관", "관망")) and any(
            word in answer for word in ("확인할 수 없", "답할 수 없", "알 수 없", "특정할 수 없", "저장되지 않", "기록되지 않", "포함하지 않"))
    return True


def run_case(name, run_id, out, tag=None, *, experiment_window=None):
    question, plan_check, statuses, requirement = CASES[name]
    load_dotenv(ROOT / ".env")
    frames = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")) / "frames"
    session = analysis.Session(frames, dataset_dir(), run_id, {"layer": "depth"})
    agent = Agent(question, session)
    calls = []
    with httpx.Client() as client:
        def request(body, timeout):
            began = time.perf_counter()
            data = agent._post(client, body, timeout)
            message = data["choices"][0]["message"]
            calls.append({"seconds": round(time.perf_counter() - began, 2),
                          "tool_calls": [c["function"]["name"] for c in message.get("tool_calls") or []], "usage": data.get("usage")})
            return data

        agent.run(request)
    state = agent.state()
    result = agent.result or {}
    raw = (agent.plan or {}).get("raw") or {}
    answer = agent.answer or ""
    interpretation = agent.interpretation or {}
    spatial = result.get("analysis_type") == "regional" and (result.get("scope") or {}).get("group_by") in ("district", "dong")
    checks = {
        "plan": bool(plan_check(raw)) if isinstance(raw, dict) else False,
        "result_status": result.get("status") in statuses,
        "evidence": bool(result.get("evidence")) or result.get("status") in ("unsupported", "insufficient_data", "invalid_plan"),
        "map": (any(a["type"] == "highlight" for a in result.get("map_actions") or []) if spatial and result.get("status") == "completed" else None),
        "chart": bool(result.get("charts")) if result.get("status") == "completed" and result.get("analysis_type") in (
            "regional", "timeseries", "experiment") and (result.get("scope") or {}).get("group_by") != "area" else None,
        "answer_statements_rejected": len(interpretation.get("rejected") or []),
        "answer_requirement": answer_ok(requirement, answer) if requirement else None,
    }
    record = {
        "case": name, "question": question, "run_id": run_id, "experiment_window": experiment_window,
        "model": state["model"], "status": agent.status,
        "result_status": result.get("status"), "ended_by": agent.ended_by, "error": agent.error,
        "requests": agent.requests, "usage": agent.usage, "total_tokens": agent.usage["prompt_tokens"] + agent.usage["completion_tokens"],
        "timings": agent.timings, "plan": agent.plan, "steps": agent.steps, "result": result, "interpretation": interpretation,
        "answer": answer, "solar_requests": calls, "checks": checks, "budget": {"requests": MAX_REQUESTS},
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (out / "cases").mkdir(parents=True, exist_ok=True)
    stem = name + (f"_{tag}" if tag else "")
    (out / "cases" / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return record


def main():
    args = sys.argv[1:]
    run_id = args.pop(0)
    historical = "--historical" in args
    if historical:
        args.remove("--historical")
    out, tag = OUT / ("planner" if historical else "representative-2022"), None
    while args[:1] in (["--out"], ["--tag"]):
        if args[0] == "--out":
            out = Path(args[1]) if os.path.isabs(args[1]) else OUT / args[1]
        else:
            tag = args[1]
        args = args[2:]
    experiment_window = None
    if not historical:
        load_dotenv(ROOT / ".env")
        frames = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")) / "frames"
        metadata, stored_frames = read_run(frames, run_id)
        selected = require_completed_window(metadata)
        if len(stored_frames) != selected["interval_count"]:
            raise SystemExit("Solar evaluation requires one saved frame per configured interval.")
        experiment_window = selected["id"]
        if HISTORICAL_REPORT_CASES.intersection(args):
            raise SystemExit("These questions use historical benchmark reports. Use --historical for a historical evaluation.")
        tag = experiment_window if tag is None else f"{experiment_window}_{tag}"
    only = args or [name for name in CASES if historical or name not in HISTORICAL_REPORT_CASES]
    rows = []
    for name in only:
        record = run_case(name, run_id, out, tag, experiment_window=experiment_window)
        checks = record["checks"]
        row = {"case": name + (f"_{tag}" if tag else ""), "run_id": run_id[:8], "status": record["status"],
               "result_status": record["result_status"], "plan_type": ((record["plan"] or {}).get("raw") or {}).get("type"),
               "requests": record["requests"], "prompt_tokens": record["usage"]["prompt_tokens"],
               "completion_tokens": record["usage"]["completion_tokens"], "total_tokens": record["total_tokens"],
               "solar_seconds": record["timings"]["solar_seconds"], "python_seconds": record["timings"]["python_seconds"],
               "total_seconds": record["timings"]["total_seconds"], "evidence": len((record["result"] or {}).get("evidence") or []),
               "charts": len((record["result"] or {}).get("charts") or []),
               "map_actions": ",".join(a["type"] for a in (record["result"] or {}).get("map_actions") or []),
               **{f"check_{k}": v for k, v in checks.items()}}
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    path = out / "summary.json"
    previous = {row["case"]: row for row in json.loads(path.read_text(encoding="utf-8"))} if path.exists() else {}
    previous.update({row["case"]: row for row in rows})
    ordered = list(previous.values())
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(out / "summary.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(ordered[0]))
        writer.writeheader()
        writer.writerows(ordered)


if __name__ == "__main__":
    main()
