"""Feed saved summaries forward. No timestamps, region names or future labels drive an investigation.

Without --solar, check the input boundary and the alert lifecycle with an injected tool response.
--solar samples the first occurrence of each of three signals to bound paid calls. This sampling
is only a verification budget. The live worker wakes on changes, independently of these examples.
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
    incoming.commit(dict(time=right.time, status="watch", plan=plan, row=row))
    current = incoming.snapshot
    assert current.overview["previous"]["time"] == right.time
    assert current.overview["active"] == incoming.view["selection"]
    assert current.overview["active"]["row"] in current.search(plan)[1]
    incoming.commit(dict(time=current.time, status="clear"))
    assert "active" not in incoming.snapshot.overview and "selection" not in incoming.view
    assert "active" in current.overview and left == right
    print("PASS delayed decision rechecked at arrival, visible to next investigation, then cleared")


def signal(overview):
    if overview["dongs_new_2ha_net_nonpositive"]:
        return "new-inside-decline"
    if overview["city_10min"]["onsets"] >= b.WIDESPREAD:
        return "simultaneous-onsets"
    if overview["detections"].get("growth_after_rain_decline"):
        return "rain-and-extent"
    return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path)
    p.add_argument("--solar", action="store_true", help="Use Upstage for at most three cycles, nine requests")
    p.add_argument("--output", type=Path, help="Optional new Solar log. Existing files are never overwritten.")
    args = p.parse_args()
    if args.output and not args.solar:
        p.error("--output requires --solar")
    if args.solar:
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        if not b.solar_configured():
            p.error("Set UPSTAGE_API_KEY for --solar")
    regions = b.read_regions(args.run)
    source = args.run / "analysis.ndjson"
    if not args.solar:
        with source.open(encoding="utf-8") as f:
            prefix = []
            for line in f:
                prefix.append(line)
                frame = json.loads(line)
                if not frame["spinup"] and max(frame["regions"]["new_m2"]) >= b.DetectConfig().new_pixels_m2:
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
