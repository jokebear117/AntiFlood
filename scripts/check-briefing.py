"""Offline regression checks for the Solar briefing: reply validation, fact checks, the lookup loop and the live worker.

Solar is replaced at the HTTP layer (briefing.post), so ask_solar, analyse and LiveBriefing run unchanged. Contexts come
from the representative Replay (outputs/runs/final_extreme). Prints one line per check and exits 1 on any failure.

  python scripts/check-briefing.py
"""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from antiflood.sfincs_v2 import briefing as b  # noqa: E402

RUN = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "runs" / "final_extreme"
failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def contexts():
    monitor = b.SituationMonitor(b.read_regions(RUN))
    out = []
    with (RUN / "analysis.ndjson").open(encoding="utf-8") as source:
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
            "outlook": {"direction": outlook, "evidence_ids": []}}


def main():
    original_post, original_configured, original_gap = b.post, b.solar_configured, b.MIN_GAP_S
    every = contexts()
    # A context whose first candidate has a supported insight and whose city extent is expanding (P1-C cases).
    context = next(c for c in every if c["details"] and "flood_area_expanding" in c["facts"]["c"]
                   and next(iter(c["details"].values()))["insights"])
    region = next(iter(context["details"]))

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

    # Bounded tool use: lookup, observation returned, decision on the inspected dong.
    script = Script(response(("inspect_regions", {"region_ids": [region]})),
                    response(("submit_briefing", good_reply(context, region))))
    record = run(context, script)
    tool_messages = [m for m in script.requests[1]["messages"] if m["role"] == "tool"]
    observed = json.loads(tool_messages[0]["content"]) if tool_messages else {}
    check("agent: two requests, lookup then submission", len(script.requests) == 2 and record["requests"] == 2
          and script.requests[0]["choice"] == "required" and record["steps"][0]["returned"] == [region],
          json.dumps(record.get("steps")))
    check("agent: observation carries the snapshot detail", observed.get("regions", {}).get(region)
          == json.loads(json.dumps(context["details"][region])))
    check("agent: decision on the inspected dong shown", record["status"] == "ok"
          and any(d["region_id"] == region and d["source"] == "llm" for d in record["developments"]),
          json.dumps(record["dropped"], ensure_ascii=False))
    check("agent: usage summed over requests", record["usage"].get("prompt_tokens") == 20, json.dumps(record["usage"]))
    record = run(context, Script(response(("submit_briefing", good_reply(context, region)))))
    check("agent: development without a lookup is rejected", "development: region not inspected"
          in record["dropped"] and not any(d["source"] == "llm" for d in record["developments"]))
    loop = Script(response(("inspect_regions", {"region_ids": [region]})),
                  response(("inspect_regions", {"region_ids": [region]})),
                  response(("submit_briefing", good_reply(context, region))))
    record = run(context, loop)
    check("agent: lookups capped, submission forced", len(loop.requests) == b.MAX_TOOL_ROUNDS + 1
          and loop.requests[-1]["tools"] == ["submit_briefing"]
          and loop.requests[-1]["choice"]["function"]["name"] == "submit_briefing"
          and loop.requests[0]["tools"] == ["inspect_regions", "submit_briefing"]
          and record["steps"][1]["returned"] == [], json.dumps(record.get("steps")))
    record = run(context, Script(response(("inspect_regions", {"region_ids": "x"}))))
    check("agent: malformed lookup arguments are invalid", record["status"] == "invalid", record["status"])

    # P1-C: Solar writes no text, and a decision against the facts or outside its scope is rejected.
    reply = good_reply(context, region)
    reply["overview"]["title"] = "침수 면적 확대 멈춤"
    reply["developments"][0]["title"] = "강남구 침수 확대"
    record = run(context, Script(response(("inspect_regions", {"region_ids": [region]})),
                                 response(("submit_briefing", reply))))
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
        shutil.copy(RUN / "analysis-regions.json", directory)
        lines = [line for line in (RUN / "analysis.ndjson").read_text(encoding="utf-8").splitlines() if line.strip()]
        b.solar_configured, b.MIN_GAP_S = (lambda: True), 0.0
        state = {"n": 0}
        original_compose = b.compose

        def flaky_compose(reply, ctx, inspected=None):
            state["n"] += 1
            if state["n"] == 2:
                raise RuntimeError("injected internal fault")
            return original_compose(reply, ctx, inspected)

        def live_post(messages, tools, choice, timeout):
            if state["n"] == 0:
                return response(("submit_briefing", {"overview": {"insight_type": ["x"]}}))
            return response(("submit_briefing", {"overview": {"insight_type": "steady", "evidence_ids": []},
                                                 "developments": [], "outlook": {"direction": "uncertain",
                                                                                 "evidence_ids": []}}))

        b.post, b.compose = live_post, flaky_compose
        done = {"flag": False}
        live = b.LiveBriefing(directory)
        live.start(lambda: done["flag"])
        with (directory / "analysis.ndjson").open("w", encoding="utf-8") as out:
            for line in lines:
                out.write(line + "\n")
                out.flush()
                time.sleep(0.002)
        deadline = time.time() + 60
        while time.time() < deadline:
            kinds = [json.loads(r).get("status") or json.loads(r)["kind"]
                     for r in (directory / "briefing.ndjson").read_text(encoding="utf-8").splitlines()
                     if '"kind":"detections"' not in r] if (directory / "briefing.ndjson").is_file() else []
            if len(kinds) >= 4:
                break
            time.sleep(0.5)
        done["flag"] = True
        live.close()
        b.compose = original_compose
        alive = [t.name for t in live.threads if t.is_alive()]
        check("worker: invalid reply, then internal fault, then later briefings", kinds[:2] == ["invalid", "error"]
              and len(kinds) >= 4 and all(k in ("ok", "rejected", "invalid", "error") for k in kinds)
              and bool({"ok", "rejected"} & set(kinds[2:])), f"{kinds[:6]}")
        check("worker: threads ended cleanly", not alive, f"alive {alive}")
        records = [json.loads(r) for r in (directory / "briefing.ndjson").read_text(encoding="utf-8").splitlines()]
        analyses = [r for r in records if r["kind"] == "analysis"]
        newest = max(analyses, key=lambda r: r["time"])
        with (directory / "briefing.ndjson").open("a", encoding="utf-8") as out:  # an older briefing arriving late
            out.write(json.dumps(analyses[0], ensure_ascii=False) + "\n")
        shown = b.read_briefing(directory)["briefing"]
        check("latest: a late older briefing does not replace the newest", shown["time"] == newest["time"],
              f"{shown['time']} vs {newest['time']}")
    finally:
        b.post, b.solar_configured, b.MIN_GAP_S = original_post, original_configured, original_gap
        shutil.rmtree(directory, ignore_errors=True)

    # Program path unchanged in shape: every context composes without Solar.
    try:
        for ctx in every:
            b.compose(None, ctx)
        check(f"program path: {len(every)} contexts compose", True)
    except Exception as exc:
        check("program path composes", False, f"{type(exc).__name__}: {exc}")
    print(f"{len(failures)} failed" if failures else "All briefing checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
