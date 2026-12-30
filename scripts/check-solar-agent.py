"""Feed saved summaries forward. No timestamps, region names or future labels drive an investigation.

Without --solar, check the input boundary and the alert lifecycle with an injected tool response.
--solar samples the first occurrence of each of three signals to bound paid calls. This sampling
is only a verification budget. The live worker wakes on changes, independently of these examples.
--contrast compares one extra slot on each Extreme interval with new flooding despite no net gain.
--paired replays the linked evidence experiment. Add --solar --output to request a new paired run.
"""

import argparse
from contextlib import nullcontext
from itertools import islice
import json
from pathlib import Path

from dotenv import load_dotenv

from antiflood.sfincs_v2 import briefing as b, solar_agent as a


def stream(lines, regions):
    monitor = b.SituationMonitor(regions)
    agent = a.OnlineAgent(monitor.items)
    for line in lines:
        frame = json.loads(line)
        changes = monitor.add(frame)
        agent.observe(frame, monitor, changes)
        if monitor.dirty:
            monitor.take()
        if agent.view is not None:
            yield agent, bool(changes)


def cut(lines, regions, count):
    # The consumer never pulls a record past the boundary, even when a suffix exists.
    for agent, _ in stream(islice(lines, count), regions):
        pass
    return agent.snapshot


def check_boundary(prefix, regions):
    changed = json.loads(prefix[-1])
    changed["time"] = (a.datetime.fromisoformat(changed["time"]) + a.query.STEP).isoformat()
    changed["regions"]["new_m2"][0] = 1e12
    left = cut(prefix, regions, len(prefix))
    feed = stream([*prefix, json.dumps(changed)], regions)
    for incoming, _ in feed:
        if incoming.snapshot.time == left.time:
            right = incoming.snapshot
            break
    next(feed)  # even a delayed tool operation must still see the captured prefix only
    assert left == right
    requests = []

    def fake(messages, tools, choice, timeout):
        requests.append((messages, tools))
        arg = (dict(action="inspect", metric="new", net="any", rain="any", scope="all", minutes=10)
               if len(requests) % 2 else {"action": "quiet"})
        fn = {"name": choice["function"]["name"], "arguments": json.dumps(arg)}
        return {"choices": [{"message": {"tool_calls": [{"function": fn}]}}]}

    for snapshot in (left, right):
        assert a.decide(snapshot, post=fake)["status"] == "quiet"
    assert len(requests) == 4 and requests[:2] == requests[2:]
    try:
        a.Snapshot(left.time, left.regions, (changed, *left.frames[:6]), left.overview)
    except ValueError:
        pass
    else:
        raise AssertionError("Accepted a future frame")
    print("PASS same retained columns, tool schema, prompts and query results with altered or absent future")
    plan = dict(scope="all", metric="new", minutes=10, rain="any", net="any")
    row = right.search(plan)[1][0]
    incoming.commit(dict(time=right.time, status="watch", plan=plan, row=row, basis={"kind": "new"}))
    current = incoming.snapshot
    assert current.overview["previous"]["time"] == right.time
    assert current.overview["active"] == incoming.view["selection"]
    assert current.overview["active"]["row"] in current.search(plan)[1]
    assert current.overview["active"]["basis"] == {"kind": "new"}
    incoming.commit(dict(time=current.time, status="failed"))
    assert incoming.view["attempt"] == "failed" and incoming.view["source"] == "solar"
    assert incoming.view["selection"] == current.overview["active"]
    incoming.commit(dict(time=current.time, status="clear"))
    assert "active" not in incoming.snapshot.overview and "selection" not in incoming.view
    incoming.commit(dict(time=current.time, status="failed"))
    assert incoming.view["source"] == "fallback" and "selection" not in incoming.view
    assert "active" in current.overview and left == right
    print("PASS delayed evidence rechecked at arrival, failed refresh distinguished from fallback, then cleared")


def signal(overview):
    if overview["dongs_new_2ha_net_nonpositive"]:
        return "new-inside-decline"
    if overview["city_10min"]["onsets"] >= b.WIDESPREAD:
        return "simultaneous-onsets"
    if overview["detections"].get("growth_after_rain_decline"):
        return "rain-and-extent"
    return None


def compare_choices(source, regions, logs):
    """Compare saved choices to one simple extra slot, with the same exclusions and no paid calls."""
    samples = {}
    for path in logs:
        with path.open(encoding="utf-8") as f:
            samples[path.name] = {r["time"]: r for r in map(json.loads, f) if r["kind"] == "agent"}
    if len(samples) != len(logs) or not all(samples.values()):
        raise ValueError("Use distinct analysis logs containing agent decisions.")
    times = set().union(*(rows.keys() for rows in samples.values()))
    plan = dict(scope="all", metric="new", minutes=10, net="any", rain="any")
    report = []
    with source.open(encoding="utf-8") as lines:
        for agent, _ in stream(lines, regions):
            snap = agent.snapshot
            if snap.time not in times:
                continue
            anchor = snap.overview["anchor"]
            covered = anchor["region"]["code"] if anchor else None
            baseline = next((r for r in snap.search(plan)[1] if r["key"] != covered), None)
            choices = {}
            for name, rows in samples.items():
                decision = rows.get(snap.time)
                if not decision:
                    raise ValueError("The logs did not sample the same intervals")
                row, selection = decision.get("row"), decision.get("plan")
                if row and row not in snap.search(selection)[1]:
                    raise ValueError(f"Cannot reproduce {name} evidence at {snap.time}")
                choices[name] = {"region": row["name"] if row else None, "plan": selection,
                                 "same_region_and_metric": bool(row and baseline and row["key"] == baseline["key"]
                                                               and selection["metric"] == "new"),
                                 "requests": len(decision["requests"]), "elapsed_s": decision["elapsed_s"]}
            report.append({"time": snap.time, "largest_new_after_anchor": baseline["name"] if baseline else None,
                           "choices": choices})
    if len(report) != len(times):
        raise ValueError("An agent decision did not match this run")
    return report


def legacy_replay(snapshot, saved):
    """Rebuild the ranked v1 queries/rows without sending the retired prompts."""
    rows = []
    for call in saved["requests"]:
        if "query" in call:
            query = call["query"]
            examined, matched, returned = snapshot.shortlist(query)
            if (examined, matched, [r["name"] for r in returned]) != (
                call["examined"], call["matched"], call["returned"]
            ):
                raise ValueError(f"Historical query mismatch at {snapshot.time}")
            rows.extend((query, row) for row in returned)
        else:
            action, ordinal = call["action"].split(":")
            if (action != saved["status"] or not 1 <= int(ordinal) <= len(rows)
                    or rows[int(ordinal) - 1] != (saved["plan"], saved["row"])):
                raise ValueError(f"Historical selection mismatch at {snapshot.time}")
    if saved["time"] != snapshot.time or "query" in saved["requests"][-1]:
        raise ValueError("Missing historical selection")
    return saved


def echo(step, choice):
    arguments = {"action": step["action"], **step.get("query", {})}
    if "choice" in step:
        arguments["choice"] = step["choice"]
    fn = {"name": choice["function"]["name"], "arguments": json.dumps(arguments)}
    return {"choices": [{"message": {"tool_calls": [{"function": fn}]}}]}


def replay_tools(snapshot, saved, *, reverse=False, query=None):
    """Rebuild the model inputs, schema, names and evidence from saved tool arguments only."""
    steps = iter(([query] if query else []) + saved["requests"])

    def post(messages, tools, choice, timeout):
        return echo(next(steps), choice)

    result = a.decide(snapshot, post=post, reverse=reverse)
    if query and result["requests"].pop(0)["input_sha256"] != query["input_sha256"]:
        raise ValueError("The reversed comparison used a different initial query")
    for key in ("protocol", "time", "status", "plan", "row", "basis"):
        if result.get(key) != saved.get(key):
            raise ValueError(f"{key} changed at {snapshot.time}")
    for left, right in zip(result["requests"], saved["requests"], strict=True):
        for key in ("input_sha256", "action", "query", "examined", "matched", "returned", "bases", "choice"):
            if left.get(key) != right.get(key):
                raise ValueError(f"{key} changed at {snapshot.time}")
    return saved


def repeat_selection(snap, query, reverse):
    def reuse(messages, tools, choice, timeout):
        if choice["function"]["name"] == "query_flood":
            return echo(query, choice)
        return b.post(messages, tools, choice, timeout)

    decision = a.decide(snap, post=reuse, reverse=reverse)
    repeated = decision["requests"].pop(0)
    step = -1 if reverse else 1
    if (repeated["input_sha256"] != query["input_sha256"]
            or repeated["returned"] != query["returned"][::step] or repeated["bases"] != query["bases"][::step]):
        raise ValueError("Query or evidence changed")
    return decision


def paired_decision(snap, saved, *, live=False):
    """Reuse the one chosen query. Only the table order changes, including no change to enum order."""
    if not live and (not isinstance(saved, dict) or not saved.get("decision")):
        raise ValueError(f"Missing archived decision at {snap.time}")
    decision = a.decide(snap) if live else replay_tools(snap, saved["decision"])
    query = decision["requests"][0]
    reverse = None
    if len(query.get("returned", [])) > 1:
        if not live:
            reverse = replay_tools(snap, saved["reversed"], reverse=True, query=query)
        else:
            reverse = repeat_selection(snap, query, True)
    return decision, reverse


def check_reanalysis(source, regions, folder):
    """Replay the three signal-driven decisions with prior state and verify every displayed interval."""
    observed = set()
    with source.open(encoding="utf-8") as lines, (folder / "solar-linked-live.ndjson").open(encoding="utf-8") as log:
        for agent, changed in stream(lines, regions):
            snap = agent.snapshot
            reason = signal(snap.overview)
            if changed and reason and reason not in observed:
                observed.add(reason)
                saved = json.loads(log.readline())
                if saved.pop("kind") != "agent":
                    raise ValueError(f"Expected a decision at {snap.time}")
                agent.commit(replay_tools(snap, saved))
            if json.loads(log.readline()) != {**agent.view, "sample": "reanalysis"}:
                raise ValueError(f"Incorrect reanalysis at {snap.time}")
        if len(observed) != 3 or log.readline():
            raise ValueError("Incomplete reanalysis")
    print("PASS three saved investigations with state and the complete timeline of notices")


def contrast(source, regions, output, paired):
    """Observe the unchanged stream without committing a prior selection. One independent decision per snapshot."""
    name = "solar-linked.ndjson" if paired else "solar-contrast.ndjson"
    archive = Path(__file__).resolve().parents[1] / "docs/results/sfincs-v2" / name
    repeats = {}
    if paired and not output:
        extra = archive.with_name("solar-linked-repeat.ndjson")
        repeats = {r["time"]: r for r in map(json.loads, extra.read_bytes().splitlines())}
    plan = dict(scope="all", metric="new", minutes=10, net="any", rain="any")
    count = 0
    with source.open(encoding="utf-8") as lines, (
        output.open("x", encoding="utf-8", newline="\n") if output else archive.open(encoding="utf-8")
    ) as log:
        for agent, _ in stream(lines, regions):
            snap = agent.snapshot
            if not snap.overview["dongs_new_2ha_net_nonpositive"]:
                continue
            count += 1
            if count > 11:
                raise ValueError("Unexpected sample count, stopping at 11 investigations")
            anchor = (snap.overview.get("anchor") or {}).get("region", {}).get("code")
            choices = [r for r in snap.search(plan)[1] if r["key"] != anchor]
            hidden = [r for r in choices if r["change_m2"] <= 0]
            if not hidden:
                raise ValueError(f"No eligible extra row at {snap.time}")
            record = None if output else json.loads(log.readline())
            if paired:
                decision, reverse = paired_decision(snap, record, live=output is not None)
                if (not output and reverse and decision["requests"][-1].get("choice")
                        != reverse["requests"][-1].get("choice")):
                    repeat = repeats.pop(snap.time)
                    replay_tools(snap, repeat, query=decision["requests"][0])
                    if repeat["requests"][0]["input_sha256"] != decision["requests"][1]["input_sha256"]:
                        raise ValueError("Repeat used another input")
            else:
                decision = legacy_replay(snap, record["decision"])
            selected = decision.get("row", {})
            hidden_names = [r["name"] for r in hidden]
            result = {"time": snap.time, "anchor": anchor, "eligible": hidden_names,
                      "largest_new": choices[0]["name"], "contrast_first": hidden[0]["name"],
                      "offered": any(name in hidden_names for req in decision["requests"]
                                     if req.get("query", {}).get("metric") == "new"
                                     and req["query"]["minutes"] == 10 for name in req.get("returned", [])),
                      "selected_new": selected.get("name") in hidden_names and decision["plan"]["metric"] == "new",
                      "decision": decision}
            if paired:
                result["reversed"] = reverse
            if output:
                print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), file=log, flush=True)
            elif record != result:
                raise ValueError(f"Choice mismatch at {snap.time}")
            print(snap.time, result["largest_new"], result["contrast_first"], selected.get("name", "-"),
                  result["offered"], result["selected_new"], decision.get("basis", {}).get("kind", "-"),
                  (reverse or {}).get("requests", [{}])[-1].get("choice") if paired else "", flush=True)
            if output and any(r and r["status"] in ("failed", "timeout") for r in (decision, reverse)):
                raise RuntimeError(f"Upstage unavailable at {snap.time}, stopping paid calls")
        if count != 11 or (not output and log.readline()):
            raise ValueError("Expected every qualifying interval of the Extreme run exactly once")
    if paired and not output:
        if repeats:
            raise ValueError("Unmatched repeat")
        check_reanalysis(source, regions, archive.parent)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--solar", action="store_true", help="Use Upstage for up to 6 requests (33 with --paired and --output)")
    mode.add_argument("--compare", type=Path, nargs="+", help="audit recorded choices against a rule, no network")
    experiment = p.add_mutually_exclusive_group()
    experiment.add_argument("--contrast", action="store_true", help="audit the 11 original investigations offline")
    experiment.add_argument("--paired", action="store_true", help="linked evidence and reversed rows at the same times")
    p.add_argument("--output", type=Path, help="Optional new Solar log. Existing files are never overwritten.")
    args = p.parse_args()
    if args.output and not args.solar:
        p.error("--output requires --solar")
    if args.contrast and (args.compare or args.solar):
        p.error("--contrast replays the original archive offline.")
    if args.paired and (args.compare or (args.solar and not args.output)):
        p.error("Use --paired alone for offline verification, or with --solar and --output for a new experiment.")
    if args.solar:
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        if not b.solar_configured():
            p.error("Set UPSTAGE_API_KEY for --solar")
    regions = b.read_regions(args.run)
    source = args.run / "analysis.ndjson"
    if args.contrast or args.paired:
        contrast(source, regions, args.output, args.paired)
        return
    if args.compare:
        print(json.dumps(compare_choices(source, regions, args.compare), ensure_ascii=False, indent=2))
        return
    if not args.solar:
        with source.open(encoding="utf-8") as f:
            prefix = []
            for line in f:
                prefix.append(line)
                frame = json.loads(line)
                if not frame["spinup"] and sum(v >= b.DetectConfig().new_pixels_m2
                                               for v in frame["regions"]["new_m2"]) >= 2:
                    break
        check_boundary(prefix, regions)
    observed = set()
    prior = None
    with source.open(encoding="utf-8") as lines, (
        args.output.open("x", encoding="utf-8") if args.output else nullcontext()
    ) as out:
        for agent, changed in stream(lines, regions):
            snap = agent.snapshot
            reason = signal(snap.overview)
            if prior and agent.active:
                row = agent.view["selection"]["row"]
                assert row in snap.search(agent.active["plan"])[1]
                if prior["row"] != row:
                    print("Updated", snap.time, row["name"])
            elif prior:
                print("Released", snap.time, prior["row"]["name"])
            if changed and reason and reason not in observed:
                observed.add(reason)
                if args.solar:
                    decision = a.decide(snap)
                    print(reason, json.dumps(decision, ensure_ascii=False), flush=True)
                    if out:
                        print(json.dumps({"kind": "agent", **decision}, ensure_ascii=False), file=out)
                    if decision["status"] in ("failed", "timeout"):
                        raise RuntimeError("Upstage unavailable, stopping paid calls")
                else:
                    plan = dict(scope="all", metric="change", minutes=30, net="up", rain="any")
                    _, rows = snap.search(plan)
                    if not rows:
                        continue
                    decision = dict(status="watch", plan=plan, row=rows[0], time=snap.time)
                agent.commit(decision)
                selected = agent.view.get("selection")
                if selected:
                    assert selected["row"] == decision["row"]
            prior = agent.view.get("selection")
            if out:
                print(json.dumps({**agent.view, "sample": "reanalysis"},
                                 ensure_ascii=False, separators=(",", ":")), file=out)
            if len(observed) == 3 and not prior and not out:
                break
    assert observed, "No relevant changes reached the agent"
    print("Observed", sorted(observed))


if __name__ == "__main__":
    main()
