"""Five preselected questions for the frozen extreme Replay, scored against direct column operations.

A correct answer needs the requested geography, period, ordering, filters, count, all reported
values and (when asked) the difference or peak. Reject fabricated answers, unbounded times or
wrong numbers. Retain the feature only for useful queries beyond the fixed briefing. No retries.
"""

from argparse import ArgumentParser
from contextlib import nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from dotenv import load_dotenv

from antiflood.sfincs_v2 import briefing, solar_query

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "docs/results/sfincs-v2/solar-query.ndjson"
HASHES = {
    "analysis.ndjson": "8ed6d703d3ddbebb1b4ef9f7087375f3ec1cbca52841de16f14670d75cf89980",
    "analysis-regions.json": "be397aae8000816255a85ee983c6ab99b74e14c74ffd86be244fa2388ef81795",
}
# interval, user question, grouping, metric, minutes, direction of net change and of rain, limit
CASES = [
    (268, "지금 강남구에서 침수 면적이 가장 큰 행정동 세 곳을 알려줘.",
     "dong", "area", 0, "any", "any", 3),
    (229, "서초구와 관악구 중 지난 30분 동안 침수 면적이 더 많이 늘어난 곳은 어디야? 두 구의 증가량 차이도 알려줘.",
     "district", "change", 30, "any", "any", 2),
    (246, "직전 30분보다 최근 30분에 비가 덜 왔는데도 침수 면적이 늘어난 서울 행정동은 몇 곳이야? 증가 폭이 큰 두 곳도 알려줘.",
     "dong", "change", 30, "up", "down", 2),
    (268, "지난 10분 동안 침수 면적이 줄었는데도 새로 잠긴 곳이 있는 행정동은 몇 곳이야? 새로 잠긴 면적이 큰 순서로 세 곳만 보여줘.",
     "dong", "new", 10, "down", "any", 3),
    (254, "최근 한 시간 동안 관악구 신림동의 침수 면적이 가장 컸던 시각과 지금보다 얼마나 컸는지 알려줘.",
     "dong", "peak", 60, "any", "any", 1),
]


def reference(case, regions, frames):
    """Independent reference. Never sent to Solar. Column order follows analysis-regions.json."""
    t = CASES[case][0]
    a = frames[t]["regions"]
    before = frames[t - 3]["regions"]
    current = a["flooded_m2"]
    rows = []
    if case == 1:
        for district in ("관악구", "서초구"):
            cols = [i for i, v in enumerate(regions) if v["district"] == district]
            start = sum(before["flooded_m2"][i] for i in cols)
            end = sum(current[i] for i in cols)
            rows.append(dict(name=district, start_m2=start, area_m2=end, change_m2=end - start))
        return rows
    for i, r in enumerate(regions):
        name = r["district"] + " " + r["name"]
        end = current[i]
        if case == 0 and r["district"] == "강남구":
            rows.append(dict(name=name, area_m2=end))
        if case == 2 and a["rain_30min_mm"][i] < before["rain_30min_mm"][i] and end > before["flooded_m2"][i]:
            start = before["flooded_m2"][i]
            rows.append(dict(name=name, start_m2=start, area_m2=end, change_m2=end - start,
                             previous_mm=before["rain_30min_mm"][i], rain_mm=a["rain_30min_mm"][i]))
        if case == 3 and a["change_m2"][i] < 0 < a["new_m2"][i]:
            rows.append(dict(name=name, new_m2=a["new_m2"][i], receded_m2=a["receded_m2"][i],
                             change_m2=a["change_m2"][i]))
        if case == 4 and name == "관악구 신림동":
            points = frames[t - 6:t + 1]
            peak = max(points, key=lambda x: x["regions"]["flooded_m2"][i])
            high = peak["regions"]["flooded_m2"][i]
            rows.append(dict(name=name, peak_m2=high, peak_time=peak["time"], area_m2=end, below_peak_m2=high - end))
    return rows


def check_cutoff(directory, frames):
    """Fail on even one extra line read, with UTC on the map and KST in the summaries."""
    t = CASES[1][0]
    until = datetime.fromisoformat(frames[t]["time"]).astimezone(UTC)

    def prefix():
        for frame in frames[:t + 1]:
            yield json.dumps(frame)
        raise AssertionError("read beyond map time")

    with patch.object(Path, "open", return_value=nullcontext(prefix())):
        assert solar_query.window(directory, until) == frames[t:t - 7:-1]


def candidates(regions, frames):
    """Use the latest fixed program briefing through each map time, including the extra example."""
    monitor = briefing.SituationMonitor(regions)
    latest = None
    for f in frames:
        monitor.add(f)
        context = monitor.take() if monitor.dirty else None
        if context:
            briefing.analyse(monitor, context, None)
            latest = {"time": context["time"], "names": [r["district"] + " " + r["name"]
                                                        for r in regions if r["code"] in context["details"]]}
        yield latest


def trial(directory, case, frames, regions, fixed, saved):
    t, question, level, metric, minutes, net, rain, limit = CASES[case]
    until = datetime.fromisoformat(frames[t]["time"])
    http = []
    post = briefing.post

    def capture(messages, tools, choice, timeout):
        signature = json.dumps([messages, tools, choice], sort_keys=True, ensure_ascii=False)
        digest = sha256(signature.encode()).hexdigest()
        if saved is None:
            start = perf_counter()
            data = post(messages, tools, choice, timeout)
            elapsed = round(1000 * (perf_counter() - start), 2)
            calls = [x["function"] for x in data["choices"][0]["message"].get("tool_calls") or []]
            step = dict(input_sha256=digest, model=data["model"], ms=elapsed, usage=data["usage"], calls=calls)
        else:
            assert digest in saved, "Solar input changed"
            step = saved[digest]
            data = {"choices": [{"message": {"tool_calls": [{"function": f} for f in step["calls"]]}}]}
        http.append(step)
        return data

    start = perf_counter()
    with patch.object(briefing, "post", capture):
        try:
            result = solar_query.answer(directory, until, question)
        except (briefing.SolarError, ValueError) as exc:
            result = {"error": type(exc).__name__}
    ms = round(1000 * (perf_counter() - start), 2) if saved is None else None
    expected = sorted(reference(case, regions, frames), key=lambda r: -r[metric + "_m2"])
    plan = result.get("plan", {})
    examined = (sum(r["district"] == "강남구" for r in regions), 2, len(regions), len(regions), 1)
    correct = (all(plan.get(k) == v for k, v in dict(level=level, metric=metric, minutes=minutes,
                   net=net, rain=rain, order="desc").items())
               and result.get("time") == frames[t]["time"] and result.get("examined") == examined[case]
               and result.get("matched") == len(expected)
               and result.get("rows") == expected[:limit])
    if case == 1:
        gap = expected[0]["change_m2"] - expected[1]["change_m2"]
        correct = correct and result["focus"] == "gap" and f"{gap:,.0f}㎡" in result["summary"]
    record = dict(interval=t, question=question, fixed_candidates=fixed[t], http=http, ms=ms,
                  answer=result, correct=correct)
    return record


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--llm", type=Path, help="New file only. Calls the paid API at most twice per question.")
    parser.add_argument("--log", type=Path, default=LOG)
    args = parser.parse_args()
    for file, digest in HASHES.items():
        assert sha256((args.directory / file).read_bytes()).hexdigest() == digest, file
    regions = briefing.read_regions(args.directory)
    with (args.directory / "analysis.ndjson").open(encoding="utf-8") as f:
        frames = list(map(json.loads, islice(f, max(c[0] for c in CASES) + 1)))
    fixed = list(candidates(regions, frames))
    if args.llm:
        load_dotenv(ROOT / ".env")
        if not briefing.solar_configured() or os.getenv("UPSTAGE_MODEL", "solar-mini4") != "solar-mini4":
            parser.error("Configure the Solar key and solar-mini4 first.")
        with args.llm.open("x", encoding="utf-8") as output:
            for case in range(len(CASES)):
                item = trial(args.directory, case, frames, regions, fixed, None)
                print(json.dumps(item, ensure_ascii=False), file=output, flush=True)
    else:
        check_cutoff(args.directory, frames)
        # The first five records are immutable. One extra response resolves an ambiguous sort.
        records = list(map(json.loads, args.log.read_text(encoding="utf-8").splitlines()))
        responses = {step["input_sha256"]: step for r in records for step in r["http"]}
        print("case initial initial_ms replay calls input output API_ms_sum")
        passed = 0
        for case, old in enumerate(r for r in records if "supplement" not in r):
            item = trial(args.directory, case, frames, regions, fixed, responses)
            assert all(item[k] == old[k] for k in ("interval", "question", "fixed_candidates"))
            calls = item["http"]
            usage = [sum(r["usage"][k] for r in calls) for k in ("prompt_tokens", "completion_tokens")]
            print(case + 1, old["correct"], old["ms"], item["correct"], len(calls), *usage,
                  round(sum(r["ms"] for r in calls), 2))
            a = item["answer"]
            print(a.get("scope", a.get("error")), a.get("summary", ""), *a.get("lines", []), sep="\n")
            passed += item["correct"]
        assert passed == len(CASES), f"{passed}/{len(CASES)} correct"


if __name__ == "__main__":
    main()
