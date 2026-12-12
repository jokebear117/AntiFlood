"""Score briefings before and after the refinement on representative intervals, and check outlooks afterwards.

Representative briefing times are picked from the program's own facts in a replay of the run: the heaviest Seoul
rain, the most new flooding, rain falling while flooding grows, recovery below the event peak, mixed local changes,
and the calmest briefing. The earlier briefing (outputs/runs/<run>/briefing-before.ndjson) and the current one at the
same time are scored against the same facts: claims the facts do not hold, banned wording, change types the facts do
not support, repeated types or titles across regions, details that repeat their title, and length.

Outlook check: every briefing's outlook is compared afterwards with Seoul's flooded area 30 minutes later and with the
rain that actually fell, read from analysis.ndjson. Those later values are read here only, never while briefing.

usage: python scripts/briefing-quality.py <run_id> [--llm]
  --llm  send only the representative intervals to Solar (no other request) and score those replies, with each
         request's lookups (docs/results/sfincs-v2/briefing-quality-sample-<run>.json);
         without it the current briefing.ndjson of the run is scored.
"""

from collections import Counter
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import re
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from antiflood.sfincs_v2 import briefing as b  # noqa: E402

spec = importlib.util.spec_from_file_location("policy", ROOT / "scripts" / "briefing-policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

OLD_REQUIRES = {"new_flooding": ("new_flooding",), "flood_growth": ("flood_area_expanding",),
                "deepening": ("mean_depth_rising",), "receding": ("flood_area_contracting",),
                "growth_after_rain_decline": ("rainfall_declining", "flood_area_expanding")}
OLD_DIRECTION = {"flood_rise": "increase", "flood_hold": "hold", "flood_ease": "ease"}


def read(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def pick(records):
    """Representative briefing times, chosen from facts and aggregates the program computed at that time."""
    analyses = [r for r in records if r["kind"] == "analysis"]

    def city(r):
        return r["facts"]["c"]

    def new(r):
        return next((t["new"] for t in r["aggregate"]["by_type"] if t["type"] == "new_flooding"), 0)

    def first(rule):
        return next((r for r in analyses if rule(r)), None)

    chosen = {
        "extreme_rain": max(analyses, key=lambda r: (city(r).get("heavy_rain") or {}).get("current") or 0),
        "new_flooding": max(analyses, key=new),
        "growth_after_rain_decline": first(lambda r: {"rainfall_declining", "flood_area_expanding"} <= set(city(r)))
        or max(analyses, key=lambda r: sum(t["new"] for t in r["aggregate"]["by_type"]
                                           if t["type"] == "growth_after_rain_decline")),
        "recovery": first(lambda r: {"flood_area_contracting", "below_event_peak"} <= set(city(r)))
        or first(lambda r: "flood_area_contracting" in city(r)),
        "mixed_changes": first(lambda r: {"dongs_worsening", "dongs_receding"} <= set(city(r))
                               and not {"flood_area_expanding"} & set(city(r))),
        "calm": min(analyses, key=lambda r: (r["aggregate"]["dongs"], len(city(r)))),
    }
    return {name: r["time"] for name, r in chosen.items() if r is not None}


def items_of(record):
    """(scope, type, title, detail) of the situation items of a briefing record in either format."""
    if "overview" in record:
        out = [(b.CITY, record["overview"]["insight_type"], record["overview"]["title"], record["overview"]["detail"])]
        out += [(d["region_id"], d["insight_type"], d["title"], d["detail"]) for d in record["developments"]]
        return out
    return [(i["region_id"], i["event_type"], i["title"], i["summary"]) for i in record.get("items", [])
            if i["type"] == "situation"]


def outlook_of(record):
    if "outlook" in record:
        return record["outlook"]["direction"], record["outlook"]["title"], record["outlook"]["detail"]
    found = [i for i in record.get("items", []) if i["type"] == "outlook"]
    return (OLD_DIRECTION[found[0]["event_type"]], found[0]["title"], found[0]["summary"]) if found else None


def score(record, facts):
    """Checks of one briefing against the facts of its time; the same checks for both formats."""
    rows, problems = [], Counter()
    items = items_of(record)
    for scope, kind, title, detail in items:
        scope_facts = facts.get(scope) or {}
        claim = b.unsupported(title, scope_facts, scope) or (b.unsupported(detail, scope_facts, scope)
                                                              if detail else None)
        word = b.wording(title) or (b.wording(detail) if detail else None)
        needs = b.INSIGHTS.get(kind) if "overview" in record else OLD_REQUIRES.get(kind, ())
        typed = all(n in scope_facts for n in (needs or ()))
        repeat = bool(detail) and len(b.stems(detail) - b.stems(title)) < 2
        problems.update({"unsupported_claim": bool(claim), "banned_wording": bool(word),
                         "type_without_facts": not typed, "detail_repeats_title": repeat})
        rows.append({"scope": scope, "type": kind, "title": title, "detail": detail, "unsupported": claim,
                     "wording": word, "type_supported": typed, "title_words": len(title.split()),
                     "detail_words": len((detail or "").split())})
    regional = [r for r in rows if r["scope"] != b.CITY]
    same_type = sum(1 for i, r in enumerate(regional) for o in regional[i + 1:] if r["type"] == o["type"])
    same_title = sum(1 for i, r in enumerate(regional) for o in regional[i + 1:]
                     if len(b.stems(r["title"]) & b.stems(o["title"])) >= 0.6 * max(1, len(b.stems(r["title"]))))
    problems.update({"repeated_type_across_regions": same_type, "similar_title_across_regions": same_title})
    return rows, problems


def facts_for(monitor, codes):
    city = monitor.city_facts([])
    out = {b.CITY: city}
    for code in codes:
        if code in monitor.index:
            out[code] = monitor.region_facts(monitor.index[code], [], city)
    return out


def nearest(records, when):
    earlier = [r for r in records if r["kind"] == "analysis" and r["time"] <= when]
    return earlier[-1] if earlier else None


def outlook_check(records, summaries):
    """Direction of each outlook against Seoul's flooded area 30 minutes later; rain match split out."""
    by_time = {s["time"]: s for s in summaries}
    rows = []
    for record in records:
        if record["kind"] != "analysis":
            continue
        found = outlook_of(record)
        if found is None:
            continue
        t = datetime.fromisoformat(record["time"])
        later = [by_time.get((t + timedelta(minutes=10 * k)).isoformat()) for k in (1, 2, 3)]
        if any(s is None for s in later):
            continue
        a0, a30 = by_time[record["time"]]["city"]["flooded_m2"], later[-1]["city"]["flooded_m2"]
        rel = (a30 - a0) / max(a0, 1e5)
        observed = "increase" if rel > 0.03 else "ease" if rel < -0.03 else "hold"
        rain = statistics.mean(s["city"]["rain_mm"] * 6 for s in later)
        scenario = record["outlook"]["rain_mm_h"] if "outlook" in record else None
        match = None if scenario is None else abs(rain - scenario) <= max(2.0, 0.3 * scenario)
        rows.append({"time": record["time"], "direction": found[0], "observed": observed, "rain_match": match})

    def summary(subset):
        directed = [r for r in subset if r["direction"] != "uncertain"]
        return {"outlooks": len(subset), "uncertain": len(subset) - len(directed),
                "directed": len(directed), "agree": sum(r["direction"] == r["observed"] for r in directed),
                "by_direction": {d: {"n": sum(r["direction"] == d for r in directed),
                                     "agree": sum(r["direction"] == d == r["observed"] for r in directed)}
                                 for d in ("increase", "hold", "ease")},
                "observed": dict(Counter(r["observed"] for r in subset))}

    result = {"all": summary(rows)}
    if rows and rows[0]["rain_match"] is not None:
        result["rain_matched"] = summary([r for r in rows if r["rain_match"]])
        result["rain_differed"] = summary([r for r in rows if not r["rain_match"]])
    return result


def aggregate_scores(samples, side):
    problems = Counter()
    titles, details, items = [], [], 0
    for sample in samples.values():
        part = sample.get(side)
        if not part:
            continue
        problems.update(part["problems"])
        for row in part["items"]:
            items += 1
            titles.append(row["title_words"])
            if row["detail_words"]:
                details.append(row["detail_words"])
    return {"items": items, **dict(problems), "title_words_mean": round(statistics.mean(titles), 2) if titles else None,
            "detail_words_mean": round(statistics.mean(details), 2) if details else None,
            "items_with_detail": len(details)}


def main(run_id, use_llm):
    policy.load_env(ROOT / ".env")
    directory = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "runs" / run_id
    summaries = read(directory / "analysis.ndjson")
    before = read(directory / "briefing-before.ndjson") if (directory / "briefing-before.ndjson").is_file() else []
    program, _, _ = b.replay(directory)
    chosen = pick(program)
    wanted = set(chosen.values())
    old_at = {t: nearest(before, t) for t in wanted}
    codes = {t: {code for r in [old_at[t]] if r for code, *_ in items_of(r)} for t in wanted}
    facts = {}

    def observe(monitor, summary):
        if summary["time"] in wanted:
            facts[summary["time"]] = facts_for(monitor, codes[summary["time"]] | set(monitor.index))

    if use_llm:
        if not b.solar_configured():
            raise SystemExit("UPSTAGE_API_KEY is not set.")
        current, _, _ = b.replay(directory, b.ask_solar, send=lambda context: context["time"] in wanted,
                                 observe=observe)
    else:
        b.replay(directory, observe=observe)
        current = read(directory / "briefing.ndjson")
    samples = {}
    for name, when in chosen.items():
        new = next((r for r in current if r["kind"] == "analysis" and r["time"] == when), None)
        old = old_at[when]
        entry = {"time": when}
        for side, record in (("before", old), ("after", new)):
            if record is None:
                continue
            known = facts[when]
            if "facts" in record:  # the facts this briefing was actually checked against
                known = {**known, b.CITY: record["facts"]["c"],
                         **{code: record["facts"][f"r{n}"] for n, code in enumerate(record["regions_sent"], 1)}}
            rows, problems = score(record, known)
            entry[side] = {"time": record["time"], "source": record.get("source", "llm"), "items": rows,
                           "problems": dict(problems), "outlook": outlook_of(record),
                           "dropped": record.get("dropped"), "reply": record.get("reply"),
                           "status": record.get("status"), "requests": record.get("requests"),
                           "steps": record.get("steps"), "usage": record.get("usage")}
        samples[name] = entry
    result = {"run": run_id, "samples": samples,
              "totals": {"before": aggregate_scores(samples, "before"), "after": aggregate_scores(samples, "after")},
              "outlook_check": {"definition": "observed = Seoul flooded area 30 min later vs now: above +3 % "
                                              "increase, below -3 % ease, else hold (relative to max(area, 0.1 km2)); "
                                              "rain matched when the next 30 min mean is within max(2 mm/h, 30 %) of "
                                              "the scenario rate",
                                "before": outlook_check(before, summaries) if before else None,
                                "program": outlook_check(program, summaries),
                                "current": outlook_check(current, summaries)}}
    name = "briefing-quality-sample" if use_llm else "briefing-quality"
    target = ROOT / "docs/results/sfincs-v2" / f"{name}-{run_id}.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["totals"], indent=1))
    print(json.dumps({k: v["all"] for k, v in result["outlook_check"].items() if isinstance(v, dict)}, indent=1))
    for key, sample in samples.items():
        print("==", key, sample["time"][11:16])
        for side in ("before", "after"):
            part = sample.get(side)
            if part:
                print(" ", side, part["time"][11:16], part["source"], part["problems"], part["outlook"])
                for row in part["items"]:
                    print("    ", row["scope"][-4:], row["type"], "|", row["title"], "|", row["detail"],
                          "|", row["unsupported"] or "", row["wording"] or "", "" if row["type_supported"] else "NOFACT")
                if part.get("dropped"):
                    print("     dropped:", part["dropped"])


if __name__ == "__main__":
    main(sys.argv[1], "--llm" in sys.argv[2:])
