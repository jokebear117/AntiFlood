"""Run the Solar analysis agent once per question type on a saved run and keep the full transcript.

Run from the repository root with UPSTAGE_API_KEY in .env (real API calls, a few cents of credit):
    python scripts/solar-cases.py <optimized run id linked to a Reference> [--out final] [case ...]
Writes docs/results/solar[/<out>]/<case>.json and summary.json. The paraphrased cases (suffix _alt) ask the same
kind of question in other words, to check that nothing is tied to the wording of the six original questions. Each case runs once; this is a record of real behaviour,
not a success-rate benchmark. Numbers in each answer are checked against the numbers in that case's tool results.
"""

import json
import os
from pathlib import Path
import re
import sys
import time

import httpx
from dotenv import load_dotenv

from antiflood import analysis
from antiflood.agent import Analysis as Agent, MAX_REQUESTS, MAX_TOOL_CALLS
from antiflood.data import ROOT, dataset_dir

OUT = ROOT / "docs/results/solar"
CASES = {
    "simple_lookup": "이 실행에서 서울 전역 최대 수심은 얼마였고 언제였어?",
    "multi_condition_regions": "사건 누적 강우가 많았는데 침수 면적 비율이 작았던 자치구와, 누적 강우가 적었는데 침수 면적 비율이 "
                               "높았던 자치구를 찾아 비교해줘. 두 경우의 표고와 배수능력 차이도 확인해줘.",
    "adaptive_persistence": "비가 그친 뒤에도 침수가 오래 남은 행정동을 찾고, 왜 그런지 수심 변화와 표고, 배수능력으로 설명해줘.",
    "performance_cause": "Optimized가 Reference보다 크게 빨라지지 않은 시간대를 찾아 이유를 분석해줘.",
    "insufficient_evidence": "이 모델이 2022년 8월 8일 강남역의 실제 침수 깊이를 얼마나 정확하게 맞혔는지 알려줘.",
    "drainage_sensitivity": "배수능력에 대한 현재 가정이 최적화 성능에 얼마나 영향을 주는지 확인하고 싶어.",
}
PARAPHRASED = {
    "simple_lookup_alt": "물이 가장 깊게 찼던 순간의 수심과 시각만 알려줘.",
    "multi_condition_regions_alt": "비는 적게 왔는데 물에 잠긴 면적 비율이 컸던 구가 어디인지 알려줘.",
    "drainage_sensitivity_alt": "빗물 배수 시설이 추정치의 절반만 작동했다면 계산 속도 개선 효과는 어떻게 달라져?",
}
NUMBER = re.compile(r"(?<![\w.])-?\d+(?:,\d{3})*(?:\.\d+)?")


def numbers(text):
    return [float(value.replace(",", "")) for value in NUMBER.findall(text)]


def supported(value, pool):
    """A number is supported if a tool result holds it, allowing display rounding and m<->cm/%/km² rescaling."""
    for source in pool:
        for scale in (1, 100, 0.01, 1e-6, 1e6, 1000, 0.001):
            target = source * scale
            if target == 0 and value == 0:
                return True
            if target and abs(value - target) <= max(abs(target) * 0.006, 0.051 if abs(value) < 100 else 0.51):
                return True
    return False


def run_case(name, goal, run_id, out=OUT):
    load_dotenv(ROOT / ".env")
    session = analysis.Session(ROOT / "outputs/frames", dataset_dir(), run_id, {"layer": "depth"})
    agent = Agent(goal, session)
    calls = []

    with httpx.Client() as client:
        def request(body, timeout):
            began = time.perf_counter()
            data = agent._post(client, body, timeout)
            message = data["choices"][0]["message"]
            calls.append({"seconds": round(time.perf_counter() - began, 2), "tools_offered": "tools" in body,
                          "tool_calls": [{"name": c["function"]["name"], "arguments": c["function"].get("arguments")}
                                         for c in message.get("tool_calls") or []],
                          "usage": data.get("usage")})
            return data

        began = time.perf_counter()
        agent.run(request)
        wall = time.perf_counter() - began
    pool = [n for text in agent.results.values() for n in numbers(text)]
    pool += numbers(agent.context_message())
    answer = agent.answer or ""
    checked = [n for n in numbers(answer) if not (float(n).is_integer() and 0 <= n <= 12)]
    unsupported = sorted({n for n in checked if not supported(n, pool)})
    record = {
        "case": name, "goal": goal, "run_id": run_id, "model": os.getenv("UPSTAGE_MODEL", "solar-mini4"),
        "status": agent.status, "ended_by": agent.ended_by, "error": agent.error, "wall_seconds": round(wall, 2),
        "requests": agent.requests, "tool_calls": agent.tool_calls, "usage": agent.usage,
        "budget": {"requests": MAX_REQUESTS, "tool_calls": MAX_TOOL_CALLS},
        "steps": agent.steps, "solar_requests": calls, "answer": answer,
        "visualization": session.actions, "proposal": session.proposal,
        "answer_numbers_checked": len(checked), "answer_numbers_not_in_tool_results": unsupported,
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return record


def main():
    args = sys.argv[2:]
    out = OUT
    if args[:1] == ["--out"]:
        out, args = OUT / args[1], args[2:]
    run_id = sys.argv[1]
    cases = {**CASES, **PARAPHRASED}
    only = args or list(cases)
    summary = []
    for name in only:
        record = run_case(name, cases[name], run_id, out)
        row = {key: record[key] for key in ("case", "status", "ended_by", "wall_seconds", "requests", "tool_calls",
                                            "usage", "answer_numbers_checked", "answer_numbers_not_in_tool_results")}
        row["tools"] = [step["tool"] for step in record["steps"]]
        row["tool_errors"] = sum(step["status"] == "error" for step in record["steps"])
        row["map_actions"] = [a["type"] for a in (record["visualization"] or {}).get("actions", [])]
        row["proposal"] = bool(record["proposal"])
        summary.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    path = out / "summary.json"
    previous = {row["case"]: row for row in json.loads(path.read_text(encoding="utf-8"))} if path.exists() else {}
    previous.update({row["case"]: row for row in summary})
    path.write_text(json.dumps(list(previous.values()), ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
