"""Verify saved final_extreme decisions offline. --llm NEW_FILE uses paid Solar requests.

The final arm uses the installed project. For earlier stages select the archived code on PYTHONPATH
as shown in docs/RUNNING.md. The three cases and reference observations are defined in docs/RESULTS.md.
"""

import argparse
from collections import Counter
from copy import copy
from hashlib import sha256
import json
import os
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from dotenv import dotenv_values
from antiflood.sfincs_v2 import briefing as b

CASES = (229, 246, 268)
ROOT = Path(__file__).resolve().parents[1]


RESULTS = ROOT / "docs/results/sfincs-v2"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def one_shot(context):
    """Offer the same detail and validation as a full lookup, with just the submission tool."""
    def ask(payload, inspector):
        if "lookup" in context:
            extra = context["lookup"]
            if not extra:
                return b.ask_solar(payload)
            inspector.seen.append(extra)  # eligibility only, no inspect_regions call
            row = {**context["details"][extra], "district": context["example_region"]["district"]}
            return b.ask_solar(dict(payload, candidates=[*payload["candidates"], row]))
        inspector.seen.extend(context["details"])  # already supplied, not counted as a lookup
        start, rest = b.SYSTEM.split("Tools:\n", 1)
        _, end = rest.split("- submit_briefing:", 1)
        system = (start + "- details: all candidate dongs, keyed by region_id, with facts, values, supported "
                  "insights, recent intervals, onset, peak and last briefing.\n\nTools:\n- submit_briefing:"
                  + end.replace("inspected dongs", "candidate dongs"))
        with patch.object(b, "SYSTEM", system):
            return b.ask_solar(dict(payload, details=context["details"]))
    return ask


def measure(monitor, context, mode, replay=None):
    post = b.post
    requests = []

    def capture(messages, tools, choice, timeout):
        body = json.dumps([messages, tools, choice], ensure_ascii=False, sort_keys=True)
        for message in messages:
            for call in message.get("tool_calls", []):
                body = body.replace(call["id"], "anonymous")
        # Provider ids vary across runs. They are irrelevant to the decision.
        sig = sha256(body.encode()).hexdigest()
        if replay is None:
            data = post(messages, tools, choice, timeout)
            message = data["choices"][0]["message"]
            row = {"input_sha256": sig, "usage": data["usage"],
                   "calls": [c["function"] for c in message.get("tool_calls") or []]}
            if message.get("content") and not any(c["name"] == "submit_briefing" for c in row["calls"]):
                row["content"] = message["content"]
        else:
            row = replay["http"][len(requests)]
            assert sig == row["input_sha256"], "model input changed"
        requests.append(row)
        if replay is None:
            return data
        # Deterministic ids for offline playback; only the model's structured output is used.
        calls = [{"id": f"call_{len(requests)}_{i}", "type": "function", "function": f}
                 for i, f in enumerate(row["calls"])]
        return {"choices": [{"message": {"content": row.get("content"), "tool_calls": calls}}],
                "usage": row["usage"]}

    ask = {"program": None, "direct": one_shot(context), "agent": b.ask_solar}[mode]
    with patch.object(b, "post", capture):
        monitor = copy(monitor)
        start = perf_counter()
        r = b.analyse(monitor, context, ask)
        elapsed = round(1000 * (perf_counter() - start), 3)
    if r["status"] in ("failed", "invalid"):
        raise SystemExit(f'{mode} {context["interval"]}: {r["status"]} {r.get("error","")}')
    shown = {k: r[k] for k in ("status", "source", "overview", "developments", "outlook", "dropped")}
    inspected = [code for step in r.get("steps", []) for code in step["returned"]]
    report = {"http": requests, "inspected": inspected, "accepted": shown,
              "elapsed_ms": elapsed if replay is None else replay["elapsed_ms"]}
    if replay is not None:
        if "extra_region" in context:
            # The deployed UI adds a local numeric caption after the model decision.
            local = []
            for item in shown["developments"]:
                assert item["detail"]
                local.append(dict(item, detail=""))
            assert dict(report, accepted=dict(shown, developments=local)) == replay
        else:
            assert report == replay, (mode, context["interval"])
    return report



def audit(directory, original):
    """Use the actual prior Solar decision here; experimental arms below use a shared program history."""
    history = RESULTS / "briefing-replay-final_extreme.ndjson"
    with history.open(encoding="utf-8") as f:
        records = [r for r in map(json.loads, f) if r["kind"] == "analysis"]
    monitor = b.SituationMonitor(b.read_regions(directory))
    counts = Counter()
    with (directory / "analysis.ndjson").open(encoding="utf-8") as source:
        for summary in map(json.loads, source):
            monitor.add(summary)
            c = monitor.take() if monitor.dirty else None
            if not original and not summary["spinup"]:
                # Spatial pixel transitions, before event rearming. Count only the exact interval.
                areas = summary["regions"]["new_m2"]
                hits = {monitor.items[i]["code"] for i, value in enumerate(areas) if value >= 20_000}
                if hits:
                    leader = monitor.items[areas.index(max(areas))]["code"]
                    available = set(c["details"]) if c else set()
                    ranked = available - {c["extra_region"]} if c else set()
                    counts.update(hit_frames=1, hits=len(hits), ranked_hits=len(hits & ranked),
                                  full_hits=len(hits & available), ranked_max=leader in ranked,
                                  full_max=leader in available)
                    if abs(sum(summary["regions"]["change_m2"])) < b.CITY_SHIFT_M2:
                        counts.update(small_frames=1, small_ranked_max=leader in ranked, small_full_max=leader in available)
            if c is None:
                continue
            old = records[counts["analyses"]]
            assert old["time"] == c["time"] and c["directions"] == old["outlook"]["directions"]
            ranked = [k for k in c["details"] if k != c.get("extra_region")]
            assert ranked == old["regions_sent"]
            counts.update(analyses=1, ranked=len(ranked), three=int(len(ranked) == 3))
            delta = sum(summary["regions"]["change_m2"])
            if original:
                assert c["payload"] == old["context"]
                program = b.compose(None, c)[0]
                counts["overview_equal"] += old["overview"]["insight_type"] == program["overview"]["insight_type"]
                counts["without_insights"] += sum(not r["insights"] for r in c["details"].values())
                seen = {i for step in old["steps"] for i in step["returned"]}
                counts["all_inspected"] += seen == set(ranked)
                counts["false_hold"] += old["overview"]["insight_type"] == "scattered_worsening" and delta <= -100_000
                monitor.remember(old)
            else:
                assert abs(delta) < b.CITY_SHIFT_M2 or not b.FLAT.intersection(c["payload"]["city"]["insights"])
                r = b.analyse(monitor, c, None)
                example = r["overview"].get("example")
                counts["additional"] += bool(c["extra_region"])
                counts["examples"] += bool(example)
                if example:
                    if summary["interval"] in CASES:
                        order = sorted(c["payload"]["candidates"], key=lambda v: v["region_id"] != example["region_id"])
                        other = dict(c, payload=dict(c["payload"], candidates=order))
                        decision = b.compose(None, other)[0]["developments"]
                        print("Example first", c["time"], [(v["region_id"], v["insight_type"]) for v in decision])
                    i = monitor.index[example["region_id"]]
                    assert example["new_m2"] == summary["regions"]["new_m2"][i]
                    assert example["change_m2"] == summary["regions"]["change_m2"][i]
                    assert example["region_id"] in r["regions_sent"]
    assert counts["analyses"] == len(records)
    print("Historical replay", dict(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--stage", choices=("original", "summary", "comparison", "final"), default="final")
    parser.add_argument("--llm", type=Path, metavar="NEW_FILE", help="send real requests and save to a new file")
    args = parser.parse_args()
    stage = args.stage
    fixture = "comparison" if stage == "final" else stage
    archive = json.loads((RESULTS / f"solar-{fixture}.json").read_text(encoding="utf-8"))
    inputs = {f: digest(args.directory / f) for f in ("analysis.ndjson", "analysis-regions.json")}
    if inputs != archive["inputs"]:
        raise SystemExit("Use the archived final_extreme inputs. The hashes do not match.")
    if args.llm:
        if args.llm.exists() or not args.llm.parent.is_dir():
            raise SystemExit("Choose an unused file in an existing directory.")
        if not b.solar_configured():
            os.environ["UPSTAGE_API_KEY"] = dotenv_values(ROOT / ".env").get("UPSTAGE_API_KEY") or ""
        if not b.solar_configured():
            raise SystemExit("UPSTAGE_API_KEY is not set.")
        os.environ["UPSTAGE_MODEL"] = "solar-mini4"
    if stage in ("original", "final"):
        audit(args.directory, stage == "original")
    data = {"model": "solar-mini4", "temperature": 0.1, "inputs": inputs, "cases": {}}
    totals = {}
    monitor = b.SituationMonitor(b.read_regions(args.directory))
    with (args.directory / "analysis.ndjson").open(encoding="utf-8") as source:
        for s in map(json.loads, source):
            monitor.add(s)
            c = monitor.take() if monitor.dirty else None
            if not c:
                continue
            if s["interval"] in CASES:
                t = c["time"]
                known = archive["cases"][t]
                case = data["cases"][t] = {"interval": c["interval"],
                                           "candidates": [row["region_id"] for row in c["payload"]["candidates"]]}
                modes = ["program", "agent"]
                if stage == "original":
                    modes.insert(2 if c["interval"] == 246 else 1, "direct")
                if stage == "comparison":
                    case["lookup"] = c["lookup"]
                    if c["lookup"]:
                        modes.append("direct")
                for mode in modes:
                    key = "direct" if stage == "final" and mode == "agent" and "direct" in known else mode
                    r = case[mode] = measure(monitor, c, mode, None if args.llm else known[key])
                    a = r["accepted"]
                    print(t[11:16], mode, a["overview"]["title"],
                          [(d["region"]["name"], d["title"]) for d in a["developments"]],
                          a["outlook"]["direction"], a["dropped"])
                # With no fourth dong the paired arms send the exact same request. Count it once in each arm.
                for mode in modes + (["direct"] if stage == "comparison" and not c["lookup"] else []):
                    r = case.get(mode, case["agent"])
                    counts = totals.setdefault(mode, Counter())
                    counts.update(http=len(r["http"]), inspected=len(r["inspected"]), ms=r["elapsed_ms"])
                    for q in r["http"]:
                        counts.update({k: q["usage"][k] for k in ("prompt_tokens", "completion_tokens")})
                        counts.update(call["name"] for call in q["calls"])
            # Only program decisions feed the next snapshot. Never mix histories between arms.
            b.analyse(monitor, c, None)
    assert len(data["cases"]) == len(CASES)
    if args.llm:
        with args.llm.open("x", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
    elif stage != "final":
        assert data == archive
    for row in totals.values():
        row["ms"] = round(row["ms"], 3)
    print(json.dumps(totals))


if __name__ == "__main__":
    main()
