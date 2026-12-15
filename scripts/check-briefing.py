"""Offline regression checks for the Solar briefing: structured decisions, evidence and the live worker.

Solar is replaced at the HTTP layer (briefing.post), so ask_solar, analyse and LiveBriefing run unchanged. Contexts come
from the representative Replay (outputs/runs/final_extreme). Prints one line per check and exits 1 on any failure.

  python scripts/check-briefing.py [--run-dir PATH]
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from antiflood.sfincs_v2 import briefing as b  # noqa: E402

DEFAULT_RUN = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "runs" / "final_extreme"
REQUIRED_FILES = ("analysis.ndjson", "analysis-regions.json")
failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def contexts(run_dir):
    monitor = b.SituationMonitor(b.read_regions(run_dir))
    out = []
    with (run_dir / "analysis.ndjson").open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                monitor.add(json.loads(line))
                context = monitor.take() if monitor.dirty else None
                if context is not None:
                    out.append(context)
                    b.analyse(monitor, context, None)
    return out


def response(*calls, usage=None):
    tool_calls = [{"id": f"call_{n}", "type": "function",
                   "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}
                  for n, (name, args) in enumerate(calls)]
    return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": tool_calls}}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5}}


class Script:
    """Stands in for briefing.post: returns scripted responses in order and keeps every request."""

    def __init__(self, *responses):
        self.responses, self.requests = list(responses), []

    def __call__(self, messages, tools, choice, timeout):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": [t["function"]["name"] for t in tools],
                              "choice": choice})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def run(context, script):
    b.post = script
    return b.analyse(b.SituationMonitor.__new__(b.SituationMonitor), context, b.ask_solar)


def good_reply(context, region):
    info = context["details"][region]
    city = context["payload"]["city"]
    insight = info["insights"][0]
    outlook = context["directions"][0]
    return {"overview": {"insight_type": city["insights"][0], "evidence_ids": city["facts"][:1]},
            "developments": [{"region_id": region, "insight_type": insight, "evidence_ids": info["facts"][:1]}],
            "outlook": {"direction": outlook, "evidence_ids": ["c.area_m2"]}}


def main(run_dir):
    original_post, original_configured, original_gap = b.post, b.solar_configured, b.MIN_GAP_S
    every = contexts(run_dir)
    # A comparison dong outside the ranked three, now present from the start.
    context = next(c for c in every if c["extra_region"] and "flood_area_expanding" in c["facts"]["c"]
                   and c["details"][c["extra_region"]]["insights"])
    region = context["extra_region"]

    # P1-A: well-formed JSON with wrong field types never raises and falls back to the program.
    malformed = {
        "region_id_list": {"overview": {"insight_type": "steady", "evidence_ids": []},
                           "developments": [{"region_id": [region], "insight_type": "flood_growth",
                                             "evidence_ids": []}], "outlook": {"direction": "hold", "evidence_ids": []}},
        "evidence_ids_nested": {"overview": {"insight_type": "steady", "evidence_ids": [[1]]}, "developments": [],
                                "outlook": {"direction": "hold", "evidence_ids": []}},
        "insight_type_list": {"overview": {"insight_type": ["a"], "evidence_ids": []}, "developments": [],
                              "outlook": {"direction": "hold", "evidence_ids": []}},
        "developments_dict": {"overview": {"insight_type": "steady", "evidence_ids": []}, "developments": {"a": 1},
                              "outlook": {"direction": "hold", "evidence_ids": []}},
        "direction_list": {"overview": {"insight_type": "steady", "evidence_ids": []}, "developments": [],
                           "outlook": {"direction": ["increase"], "evidence_ids": []}},
        "missing_outlook": {"overview": {"insight_type": "steady", "evidence_ids": []}, "developments": []},
    }
    for name, reply in malformed.items():
        try:
            record = run(context, Script(response(("submit_briefing", reply))))
            check(f"P1-A {name}: invalid, program fallback", record["status"] == "invalid"
                  and record["source"] == "program", f"{record['status']} {record['source']}")
        except Exception as exc:
            check(f"P1-A {name}: invalid, program fallback", False, f"raised {type(exc).__name__}: {exc}")
        try:
            b.compose(reply, context)  # compose itself must tolerate the same input
            check(f"P1-A {name}: compose does not raise", True)
        except Exception as exc:
            check(f"P1-A {name}: compose does not raise", False, f"{type(exc).__name__}: {exc}")

    # P1-B: another tool name, non-object arguments or no tool call are not a success.
    for name, data in {"other_tool": response(("other_tool", "{}")),
                       "list_arguments": response(("submit_briefing", "[1,2]")),
                       "bad_json": response(("submit_briefing", "{oops")),
                       "no_tool_call": {"choices": [{"message": {"content": "text only"}}]}}.items():
        record = run(context, Script(data))
        check(f"P1-B {name}: status invalid", record["status"] == "invalid", record["status"])
    record = run(context, Script(b.SolarError("HTTP 503")))
    check("P1-B transport failure: status failed", record["status"] == "failed", record["status"])
    rejected = {"overview": {"insight_type": "flooding_cleared", "evidence_ids": []}, "developments": [],
                "outlook": {"direction": "not-a-direction", "evidence_ids": []}}
    record = run(context, Script(response(("submit_briefing", rejected))))
    check("P1-B all decisions rejected: status rejected, not ok", record["status"] == "rejected"
          and record["source"] == "program", f"{record['status']} {record['source']}")

    reply = good_reply(context, region)
    script = Script(response(("submit_briefing", reply)))
    record = run(context, script)
    request = script.requests[0]
    candidates = json.loads(request["messages"][1]["content"])["candidates"]
    check("agent: one request containing the comparison dong", len(script.requests) == record["requests"] == 1
          and request["tools"] == ["submit_briefing"] and request["choice"]["function"]["name"] == "submit_briefing"
          and candidates[-1]["region_id"] == region and candidates[-1]["recent"] == context["details"][region]["recent"])
    check("agent: report on comparison dong accepted", record["status"] == "ok"
          and any(d["region_id"] == region and d["source"] == "llm" for d in record["developments"]))
    check("agent: unrequested lookup rejected", run(context, Script(
          response(("inspect_regions", {"region_ids": [region]}))))["status"] == "invalid")
    check("agent: multiple submissions rejected", run(context, Script(
          response(("submit_briefing", reply), ("submit_briefing", reply))))["status"] == "invalid")
    reply["outlook"]["evidence_ids"] = ["r1.area_m2"]
    record = run(context, Script(response(("submit_briefing", reply))))
    check("agent: regional evidence cannot support city outlook", record["source"] == "mixed"
          and record["outlook"]["source"] == "program" and record["overview"]["source"] == "llm")
    check("snapshot: at most three ranked dongs and one independent comparison",
          all(len(c["details"]) <= b.MAX_FOCUS + 1 and
              (not c["payload"]["aggregate"]["example"] or
               c["payload"]["aggregate"]["example"]["region_id"] in c["details"]) for c in every))
    check("snapshot: a large observed change cannot be labelled flat",
          all(not set(c["payload"]["city"]["insights"]) & b.FLAT for c in every
              if abs(c["evidence"]["c.change_m2"]) >= b.CITY_SHIFT_M2))

    # P1-C: Solar writes no text, and a decision against the facts or outside its scope is rejected.
    reply = good_reply(context, region)
    reply["overview"]["title"] = "침수 면적 확대 멈춤"
    reply["developments"][0]["title"] = "강남구 침수 확대"
    record = run(context, Script(response(("submit_briefing", reply))))
    titles = [record["overview"]["title"], record["outlook"]["title"], *(d["title"] for d in record["developments"])]
    check("P1-C free text from Solar never reaches the display", not any(
        word in t for t in titles for word in ("멈춤", "강남구", "없음")), json.dumps(titles, ensure_ascii=False))
    for insight in ("steady", "flood_receding", "recovery_from_peak"):
        item, reason = b.check_insight({"insight_type": insight, "evidence_ids": []}, b.CITY, context["facts"]["c"],
                                       "c", set(context["evidence"]))
        check(f"P1-C '{insight}' while the extent expands is rejected", item is None, reason or "accepted")
    pair = next(c for c in every if len(c["details"]) >= 2 and next(iter(c["details"].values()))["insights"])
    first, second = list(pair["details"])[:2]
    p1, p2 = pair["regions"][first]["prefix"], pair["regions"][second]["prefix"]
    allowed = set(pair["evidence"]) | {f"{p}.{n}" for p, f in pair["facts"].items() for n in f}
    item, reason = b.check_insight({"insight_type": pair["details"][first]["insights"][0],
                                    "evidence_ids": [f"{p2}.area_m2"]}, first, pair["facts"][p1], p1, allowed)
    check("P1-C evidence from another dong is rejected", item is None, reason or "accepted")

    # Live worker: a malformed reply and an internal fault leave the next briefing working.
    directory = Path(tempfile.mkdtemp(prefix="antiflood-briefing-"))
    try:
        shutil.copy(run_dir / "analysis-regions.json", directory)
        lines = [line for line in (run_dir / "analysis.ndjson").read_text(encoding="utf-8").splitlines() if line.strip()]
        b.solar_configured, b.MIN_GAP_S = (lambda: True), 0.0
        state = {"n": 0}
        waiting, release = threading.Event(), threading.Event()
        original_compose = b.compose

        def flaky_compose(reply, ctx):
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("injected internal fault")
            return original_compose(reply, ctx)

        def live_post(messages, tools, choice, timeout):
            if state["n"] == 1:
                waiting.set()
                release.wait(10)
                return response(("query_flood", {"action": "invalid"}))
            return response(("query_flood", {"action": "quiet"}))

        b.post, b.compose = live_post, flaky_compose
        done = {"flag": False}
        live = b.LiveBriefing(directory)
        live.start(lambda: done["flag"])
        with (directory / "analysis.ndjson").open("w", encoding="utf-8") as out:
            first, second = every[:2]
            for line in lines:
                out.write(line + "\n")
                out.flush()
                if first["time"] in line:
                    check("worker: first HTTP response held", waiting.wait(5))
                if second["time"] in line:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        latest = b.read_briefing(directory)
                        if any(e["time"] == second["time"] for e in latest["events"]):
                            break
                        time.sleep(0.02)
                    cursor = b.BriefingCursor()
                    earlier = b.read_briefing(directory, first["time"], cursor=cursor)
                    check("worker: new detections while Solar waits", latest["pending"] and
                          latest["event_count"] > earlier["event_count"] > 0 and
                          latest["notices"]["time"] == second["time"] and
                          earlier["notices"]["time"] == first["time"])
                    check("map: hides future events and pending marker on rewind",
                          earlier["pending"] and all(e["time"] <= first["time"] for e in earlier["events"])
                          and not b.read_briefing(directory, json.loads(lines[0])["time"], cursor=cursor)["pending"])
                    release.set()
                time.sleep(0.002)
        deadline = time.time() + 60
        while time.time() < deadline:
            kinds = [json.loads(r).get("agent", {}).get("status") or json.loads(r)["kind"]
                     for r in (directory / "briefing.ndjson").read_text(encoding="utf-8").splitlines()
                     if '"kind":"analysis"' in r or '"kind":"error"' in r] if (directory / "briefing.ndjson").is_file() else []
            if len(kinds) >= 4:
                break
            time.sleep(0.5)
        done["flag"] = True
        live.close()
        b.compose = original_compose
        alive = [t.name for t in live.threads if t.is_alive()]
        check("worker: invalid reply, then internal fault, then later briefings", kinds[:2] == ["invalid", "error"]
              and len(kinds) >= 4 and all(k == "quiet" for k in kinds[2:]), f"{kinds[:6]}")
        check("worker: threads ended cleanly", not alive, f"alive {alive}")
        records = [json.loads(r) for r in (directory / "briefing.ndjson").read_text(encoding="utf-8").splitlines()]
        analyses = [r for r in records if r["kind"] == "analysis"]
        newest = max(analyses, key=lambda r: r["time"])
        with (directory / "briefing.ndjson").open("a", encoding="utf-8") as out:  # an older briefing arriving late
            out.write(json.dumps(analyses[0], ensure_ascii=False) + "\n")
        past = b.read_briefing(directory, analyses[0]["time"], cursor=cursor)
        check("map: hides newer analyses, includes a delayed reply", past["briefing"]["time"] == analyses[0]["time"]
              and all(e["time"] <= analyses[0]["time"] for e in past["events"]))
        shown = b.read_briefing(directory)["briefing"]
        check("latest: a late older briefing does not replace the newest", shown["time"] == newest["time"],
              f"{shown['time']} vs {newest['time']}")
    finally:
        b.post, b.solar_configured, b.MIN_GAP_S = original_post, original_configured, original_gap
        shutil.rmtree(directory, ignore_errors=True)

    # Every context must also work with no key.
    try:
        for ctx in every:
            b.compose(None, ctx)
        check(f"program path: {len(every)} contexts compose", True)
    except Exception as exc:
        check("program path composes", False, f"{type(exc).__name__}: {exc}")
    print(f"{len(failures)} failed" if failures else "All briefing checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN, help="completed extreme-rain analysis directory")
    args = parser.parse_args()
    missing = [args.run_dir / name for name in REQUIRED_FILES if not (args.run_dir / name).is_file()]
    if missing:
        paths = "\n".join(f"  {path}" for path in missing)
        parser.exit(1, f"""Missing briefing inputs:
{paths}

Extract AntiFlood_Briefing_Replay.zip and pass its extracted directory with --run-dir.
To generate both files, follow docs/RUNNING.md to install the frozen inputs and SFINCS,
then run these commands from the repository root in the activated WSL environment:

  repro_root=$(mktemp -d)
  python -m antiflood.sfincs_v2.run Dataset/processed/sfincs_v2/seoul_final \\
    --window extreme --threads 8 --run-id final_extreme --out-root "$repro_root"
  python scripts/check-briefing.py --run-dir "$repro_root/final_extreme"
""")
    sys.exit(main(args.run_dir))
