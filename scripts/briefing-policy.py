"""Compare Solar request policies on one finished run by replaying its interval summaries (no engine, no reruns).

Policies, all fed the same analysis.ndjson:
- periodic_all: one request every event interval with every dong that has water or rain;
- periodic_top3: one request every event interval with the three dongs whose flooded area changed most in 10 min;
- decaying_window: the briefing monitor (decaying window + change detection), a request only after a detected change,
  with up to three ranked dongs, a possible additional example and the aggregate by type;
- decaying_window_top3: the same monitor and requests with the earlier plain top-3 choice by score.
Major events are the run's standing query events (events.ndjson: rapid growth, growth after rain decline, new
flooding), defined before this comparison. An event counts as delivered when its dong is in a request sent within
30 minutes before or after it. Payload bytes are compact UTF-8 JSON of what would be sent, prompt excluded.

Delivery of an individual event (its dong was sent in detail) and preservation of its change type in the aggregate
are reported separately: a type in the aggregate does not mean any of its dongs was analysed by Solar.

usage: python scripts/briefing-policy.py <run_id> [--llm]
  --llm  also send the decaying-window requests to Solar and write outputs/runs/<run_id>/briefing.ndjson for Replay.
  Without it the run gets briefing-policy.json with program results only. Solar runs use briefing-policy-solar.json.
"""

from collections import Counter
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from antiflood.sfincs_v2 import briefing  # noqa: E402

WINDOW = timedelta(minutes=30)


def load_env(path):
    try:
        from dotenv import load_dotenv
    except ImportError:
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        for line in lines:
            name, sep, value = line.partition("=")
            if sep and not name.lstrip().startswith("#"):
                os.environ.setdefault(name.strip(), value.strip())
        return
    load_dotenv(path)


def region_rows(summary, indices, codes):
    r = summary["regions"]
    return [{"region_id": codes[i], "flooded_m2": r["flooded_m2"][i], "change_m2": r["change_m2"][i],
             "mean_depth_m": r["mean_depth_m"][i], "max_depth_m": r["max_depth_m"][i],
             "rain_mm_h": round(r["rain_mm"][i] * 6, 3)} for i in indices]


def periodic(summaries, codes, top=None):
    calls = []
    for summary in summaries:
        r = summary["regions"]
        if top is None:
            indices = [i for i, (a, rain) in enumerate(zip(r["flooded_m2"], r["rain_mm"])) if a > 0 or rain > 0]
        else:
            indices = sorted(range(len(codes)), key=lambda i: -abs(r["change_m2"][i]))[:top]
        payload = {"time": summary["time"], "city": summary["city"], "regions": region_rows(summary, indices, codes)}
        calls.append({"time": summary["time"], "regions": {codes[i] for i in indices},
                      "bytes": briefing.payload_bytes(payload)})
    return calls


def coverage(calls, events):
    times = [(datetime.fromisoformat(c["time"]), c["regions"]) for c in calls]
    delivered, early = 0, 0
    for event in events:
        t = datetime.fromisoformat(event["time"])
        hits = [when for when, regions in times if abs(when - t) <= WINDOW and event["region"]["code"] in regions]
        delivered += bool(hits)
        early += bool(hits) and min(hits) <= t
    # The same events grouped by interval: was anything sent within 30 minutes of an interval with major events?
    moments = sorted({datetime.fromisoformat(e["time"]) for e in events})
    reached = sum(any(abs(when - t) <= WINDOW for when, _ in times) for t in moments)
    return {"delivered": delivered, "share": round(delivered / len(events), 4) if events else None,
            "delivered_by_event_time": early, "event_intervals": len(moments), "event_intervals_reached": reached}


def describe(calls, events):
    sizes = [c["bytes"] for c in calls]
    return {"requests": len(calls), "payload_bytes_total": sum(sizes),
            "payload_bytes_mean": round(statistics.mean(sizes)) if sizes else 0,
            "payload_bytes_max": max(sizes, default=0), "major_events": coverage(calls, events)}


def selection(records, districts):
    """Diversity of the ranked slots only. The independent example has no ranked change type."""
    analyses = [r for r in records if r["kind"] == "analysis"]
    regions = {}
    detected_since, type_share, district_counts, type_counts, repeats, previous = [], [], [], {}, 0, set()
    pending = set()
    for record in records:
        if record["kind"] == "detections":
            # A repeated new_flooding report is growth of a known flood; the aggregate counts it that way too.
            pending |= {"flood_growth" if d["type"] == "new_flooding" and d["escalated"] else d["type"]
                        for d in record["detections"] if d["region"]}
            continue
        if record["kind"] != "analysis":
            continue
        detail = record["detected"]
        dongs = [code for code in detail if code != briefing.CITY]
        shown = {t for code in dongs for t in detail[code]}
        kept = {t["type"] for t in record["aggregate"]["by_type"] if t["new"]}
        if pending:
            type_share.append((len(shown & pending) / len(pending), len(kept & pending) / len(pending)))
        detected_since.append(len(pending))
        for code in dongs:
            main = detail[code][0]
            type_counts[main] = type_counts.get(main, 0) + 1
            regions[code] = regions.get(code, 0) + 1
        district_counts.append(len({districts[code] for code in dongs}))
        repeats += len(set(dongs) & previous)
        previous, pending = set(dongs), set()
    slots = sum(type_counts.values())
    return {"requests": len(analyses), "detailed_dongs": slots, "distinct_dongs": len(regions),
            "main_type_of_detailed_dongs": dict(sorted(type_counts.items(), key=lambda kv: -kv[1])),
            "mean_distinct_main_types_per_request": round(statistics.mean(
                len({r["detected"][c][0] for c in r["detected"] if c != briefing.CITY}) for r in analyses), 3),
            "mean_districts_per_request": round(statistics.mean(district_counts), 3),
            "dongs_repeated_from_previous_request": repeats,
            "change_types_since_previous_request_mean": round(statistics.mean(detected_since), 3),
            "type_share_in_detail_mean": round(statistics.mean(a for a, _ in type_share), 4),
            "type_share_in_aggregate_mean": round(statistics.mean(b for _, b in type_share), 4)}


def main(run_id, use_llm):
    load_env(ROOT / ".env")
    directory = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "runs" / run_id
    with (directory / "analysis.ndjson").open(encoding="utf-8") as source:
        summaries = [json.loads(line) for line in source if line.strip()]
    with (directory / "events.ndjson").open(encoding="utf-8") as source:
        events = [e for e in (json.loads(line) for line in source if line.strip()) if e["region"]]
    codes = [r["code"] for r in briefing.read_regions(directory)]
    districts = {r["code"]: r["district"] for r in briefing.read_regions(directory)}
    event_summaries = [s for s in summaries if not s["spinup"]][1:]

    ask = None
    target = directory / ("briefing-policy-solar.json" if use_llm else "briefing-policy.json")
    if use_llm:
        if target.exists() or (directory / "briefing.ndjson").exists():
            raise SystemExit("Solar evidence already exists. Use a fresh run directory.")
        if not briefing.solar_configured():
            raise SystemExit("UPSTAGE_API_KEY is not set.")
        ask = briefing.ask_solar
    records, timings, monitor = briefing.replay(directory, ask)
    plain, _, _ = briefing.replay(directory, None, diverse=False)
    plain_calls = [{"time": r["time"], "regions": set(r["regions_sent"]), "bytes": r["request_bytes"]}
                   for r in plain if r["kind"] == "analysis"]
    sent = [r for r in records if r["kind"] == "analysis"]
    window_calls = [{"time": r["time"], "regions": set(r["regions_sent"]), "bytes": r["request_bytes"]} for r in sent]
    detections = [d for r in records if r["kind"] == "detections" for d in r["detections"]]
    detected = coverage([{"time": d["time"], "regions": {d["region"]["code"]}} for d in detections if d["region"]],
                        events)
    manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    physics_p95 = manifest["timing_s"]["interval_p95"]
    ordered = sorted(timings)
    result = {
        "run": run_id, "mode": "solar" if use_llm else "program", "intervals": len(summaries), "event_intervals": len(event_summaries),
        "major_event_definition": "standing queries in events.ndjson (rapid_growth, growth_after_rain_decline, "
                                  "new_flooding), covered if the dong is selected within +/-30 min of the event",
        "payload_definition": "initial JSON only, excluding prompts, tools and subsequent messages",
        "major_events": len(events),
        "config": {**briefing.DetectConfig().__dict__, "fast_alpha": briefing.FAST_ALPHA,
                   "slow_alpha": briefing.SLOW_ALPHA, "reference_s": briefing.REFERENCE_S,
                   "max_focus": briefing.MAX_FOCUS, "candidate_ttl_s": briefing.CANDIDATE_TTL_S,
                   "min_gap_s": briefing.MIN_GAP_S},
        "policies": {
            "periodic_all": describe(periodic(event_summaries, codes), events),
            "periodic_top3": describe(periodic(event_summaries, codes, 3), events),
            "decaying_window": {**describe(window_calls, events), "major_events_detected": detected,
                                "detections": len(detections),
                                "detections_escalated": sum(d["escalated"] for d in detections),
                                "selection": selection(records, districts)},
            "decaying_window_top3": {**describe(plain_calls, events), "selection": selection(plain, districts)},
        },
        "monitor_cost": {"intervals": len(timings), "mean_ms": round(1000 * statistics.mean(timings), 3),
                         "p95_ms": round(1000 * ordered[int(0.95 * (len(ordered) - 1))], 3),
                         "max_ms": round(1000 * ordered[-1], 3), "state_bytes": monitor.state_bytes(),
                         "physics_interval_p95_s": physics_p95,
                         "p95_share_of_physics_p95": round(ordered[int(0.95 * (len(ordered) - 1))] / physics_p95, 6),
                         "note": "monitor update and request selection per interval on this machine, "
                                 "measured in this offline replay; Solar requests run in a separate thread"},
        "llm": None,
        "sources": {s: sum(r["source"] == s for r in sent) for s in ("llm", "mixed", "program")},
        "note": "decaying_window and decaying_window_top3 send the same payload format; they differ only in which "
                "dongs fill the three ranked slots (top3 can include a Seoul rain change). Selection describes "
                "those slots only. Coverage and bytes include the additional example when present.",
    }
    if use_llm:
        analyses = [r for r in sent if r["kind"] == "analysis"]
        ok = [r for r in analyses if r["status"] == "ok"]
        result["llm"] = {
            "model": os.getenv("UPSTAGE_MODEL", "solar-mini4"), "requests_sent": len(analyses), "succeeded": len(ok),
            "failed": len(analyses) - len(ok),
            "items_dropped": sum(len(r["dropped"]) for r in ok),
            "drop_reasons": dict(sorted(Counter(d.split(":")[0] + ": " + d.split(":")[1].split(" lacks ")[0].strip()
                                                for r in ok for d in r["dropped"]).items())),
            "latency_s_mean": round(statistics.mean(r["latency_s"] for r in analyses), 2) if analyses else None,
            "tokens": {k: sum(int((r.get("usage") or {}).get(k) or 0) for r in ok)
                       for k in ("prompt_tokens", "completion_tokens")},
        }
        with (directory / "briefing.ndjson").open("x", encoding="utf-8") as out:
            for record in records:
                out.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("policies", "monitor_cost", "llm")}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], "--llm" in sys.argv[2:])
