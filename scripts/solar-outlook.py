"""Exploratory, isolated 30-minute outlook on saved 10-minute dong summaries. No simulation.

Predefined protocol for 5602e4e. At the first briefing trigger and then the first trigger >=60 min later,
stop at the published event end minus 30 min. Up to 15 extreme and five localized snapshots. No peeking,
retries or date/run hints. Collected forecasts are closed before the separate scoring pass opens outcomes.
City target: original 3% rule. One watch dong: positive 30-min net gain among the top three of all 426,
ties included. Also report the established 5 ha rapid-growth threshold. When there is no positive gain
exclude the watch question for every method. The program's visible dong is a proxy, not a forecast.
Decision rule: >=2 more hits than the best baseline on one target, no loss on the other. No credit for
withheld directions. Check support and no loss to trend on rain-matched cases before considering adoption.
Exploration only, not a significance test. No training or fitting.
"""
import argparse
from collections import Counter, deque
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
from time import perf_counter

from dotenv import dotenv_values

from antiflood.sfincs_v2 import briefing as b

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = {"extreme": 15, "localized": 5}
HORIZON = timedelta(minutes=30)
MODEL = "solar-mini4"
METHODS = ("persistence", "trend", "program", "solar")
DIRECTIONS = ("increase", "hold", "ease")
SYSTEM = """You rank simulated changes over the next 30 minutes. Use only the numeric history supplied.
At t+30 choose the most likely citywide flooded area direction. Increase or ease if net change exceeds
+3% or is below -3% of max(current area,100000 m2), otherwise hold. Mark uncertain true if the best
direction is too ambiguous to publish. Independently pick ONE watch dong likely to gain the most flooded
area in absolute m2 by t+30. Consider recent rain, growing or receding area, depth and spread across dongs.
A large present area alone does not imply future growth. No future inputs are known. The assumed city rain
is a scenario for the next 30 min, not a known outcome or a local forecast.
area_m2, rain_mm_h and depth_m run from t-30, t-20, t-10 to now. rain_blocks_mm compares the preceding
30 minutes with the most recent 30 minutes. new_m2 and receded_m2 refer to the last 10 minutes.
Cite two different measured signals for each decision using exact tags. area30, area10 and depth30 compare
now to 30 or 10 min earlier. rain30 compares the two blocks, rain10 the last two rates. up/down/same
mean strict increase/decrease/equality of the shown numbers, not the forecast tolerance. Use city signals
for the direction, only that dong's signals for the watch. No damage, cause or safety claims."""


def tags(names):
    options = [f"{name}_{sign}" for name in names for sign in ("up", "down", "same")]
    return {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "string", "enum": options}}


def tool(ids):
    signals = ["area30", "area10", "rain30", "rain10"]
    fields = {"direction": {"type": "string", "enum": list(DIRECTIONS)}, "uncertain": {"type": "boolean"},
              "watch": {"type": "string", "enum": ids}, "city_evidence": tags(signals),
              "watch_evidence": tags(signals + ["depth30"])}
    return {"type": "function", "function": {"name": "submit_outlook",
            "parameters": {"type": "object", "properties": fields, "required": list(fields)}}}


def digest(obj):
    return sha256(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def direction(change, start):
    band = 0.03 * max(start, 100_000)
    return "increase" if change > band else "ease" if change < -band else "hold"


def history(rows, index=None):
    def series(field):
        return [r["city"][field] if index is None else r["regions"][field][index] for r in rows]

    rain = series("rain_mm")
    result = {"area_m2": series("flooded_m2")[-4:], "rain_mm_h": [round(x * 6, 3) for x in rain[-4:]],
              "rain_blocks_mm": [round(sum(rain[:3]), 3), round(sum(rain[3:]), 3)],
              "new_m2": series("new_m2")[-1], "receded_m2": series("receded_m2")[-1]}
    if index is not None:
        result["depth_m"] = series("mean_depth_m")[-4:]
    return result


def origins(path, window):
    """A streaming generator: the caller finishes the current decision before reading another row."""
    config = json.loads((ROOT / "EXPERIMENT_WINDOWS.json").read_text(encoding="utf-8"))
    end = next(w["end_exclusive_kst"] for w in config["windows"] if w["id"] == window)
    cutoff = datetime.fromisoformat(end) - HORIZON
    monitor = b.SituationMonitor(b.read_regions(path))
    recent, last, count = deque(maxlen=6), None, 0
    with (path / "analysis.ndjson").open(encoding="utf-8") as stream:
        for row in map(json.loads, stream):
            now = datetime.fromisoformat(row["time"])
            recent.append(row)
            begin = perf_counter()
            monitor.add(row)
            c = monitor.take() if monitor.dirty else None
            if c:
                program = b.analyse(monitor, c, None)
            if c and (last is None or now - last >= timedelta(hours=1)):
                assert len(recent) == 6 and now <= cutoff
                last, count = now, count + 1
                program_ms = 1e3 * (perf_counter() - begin)
                yield snapshot(monitor, list(recent), c, program, program_ms)
            if now >= cutoff or count == WINDOWS[window]:
                break


def snapshot(m, rows, c, program, program_ms):
    begin = perf_counter()
    r = rows[-1]["regions"]
    area = r["flooded_m2"]
    biggest = max(range(len(area)), key=area.__getitem__)
    persisted = perf_counter()
    gain = [a - p for a, p in zip(area, rows[-4]["regions"]["flooded_m2"])]
    fastest = max(range(len(gain)), key=gain.__getitem__)
    start = rows[-1]["city"]["flooded_m2"]
    trend = direction(start - rows[-4]["city"]["flooded_m2"], start)
    trended = perf_counter()
    wettest = max(range(len(area)), key=r["rain_mm"].__getitem__)
    indices = sorted({m.index[k] for k in c["details"]} | {biggest, fastest, wettest})
    ids = {chr(65 + i): j for i, j in enumerate(indices)}
    code = {k: m.items[i]["code"] for k, i in ids.items()}
    city = history(rows)
    scenario = c["scenario"]["rain_mm_h"]
    payload = {"assumed_city_rain_mm_h": scenario, "city": city, "dong_count": len(area),
               "dongs_gaining_2ha_30min": sum(v >= 20_000 for v in gain),
               "dongs_losing_2ha_30min": sum(v <= -20_000 for v in gain),
               "dongs": {k: history(rows, i) for k, i in ids.items()}}
    focus = next((x["region_id"] for x in program["developments"]), None)
    base = {"persistence": ["hold", m.items[biggest]["code"]],
            "trend": [trend, m.items[fastest]["code"]],
            "program": [program["outlook"]["direction"], focus]}
    cpu = {"persistence": (persisted - begin)*1000, "trend": (trended - persisted)*1000,
           "program": program_ms, "solar_extra": (perf_counter() - trended)*1000}
    return {"processing_ms": {k: round(v, 4) for k, v in cpu.items()}, "time": c["time"], "interval": c["interval"], "regions": code, "baseline": base,
            "snapshot": payload}


def request(origin):
    snap = origin["snapshot"]
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": json.dumps(snap, separators=(",", ":"))}]
    tools = [tool(list(snap["dongs"]))]
    choice = {"type": "function", "function": {"name": "submit_outlook"}}
    return messages, tools, choice


def collect(paths, output):
    if not b.solar_configured():
        os.environ["UPSTAGE_API_KEY"] = dotenv_values(ROOT / ".env").get("UPSTAGE_API_KEY") or ""
    if not b.solar_configured():
        raise SystemExit("No API key. Use score for offline evaluation.")
    os.environ["UPSTAGE_MODEL"] = MODEL
    with output.open("x", encoding="utf-8") as log:
        for window, path in paths.items():
            for origin in origins(path, window):
                args = request(origin)
                record = dict(origin, window=window, model=MODEL, temperature=0.1, input_sha256=digest(args))
                start = perf_counter()
                try:
                    data = b.post(*args, timeout=b.TIMEOUT_S)
                    record["usage"] = data.get("usage", {})
                    record["calls"] = [call["function"] for call in data["choices"][0]["message"].get("tool_calls", [])]
                except b.SolarError as exc:
                    record["error"] = str(exc)
                record["seconds"] = round(perf_counter() - start, 4)
                log.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
                log.flush()
                print(window, origin["interval"], "captured" if "calls" in record else "failed", flush=True)
                if "error" in record:
                    raise SystemExit("API failure. Partial log preserved.")


def signs(row):
    pairs = {"area30": row["area_m2"], "area10": row["area_m2"][-2:],
             "rain30": row["rain_blocks_mm"], "rain10": row["rain_mm_h"][-2:]}
    if "depth_m" in row:
        pairs["depth30"] = row["depth_m"]
    return {name + ("_up" if y > x else "_down" if y < x else "_same")
            for name, values in pairs.items() for x, y in [(values[0], values[-1])]}


def decode(item):
    calls, snap = item.get("calls", []), item["snapshot"]
    if len(calls) != 1 or calls[0]["name"] != "submit_outlook":
        return {}, False, False
    try:
        choice = json.loads(calls[0]["arguments"])
    except (ValueError, TypeError):
        return {}, False, False
    if not isinstance(choice, dict):
        return {}, False, False

    def supported(field, row):
        cited = choice.get(field)
        return (isinstance(cited, list) and len(cited) == 2 and all(isinstance(x, str) for x in cited)
                and len(set(cited)) == 2 and set(cited) <= signs(row))

    city = (choice.get("direction") in DIRECTIONS and isinstance(choice.get("uncertain"), bool)
            and supported("city_evidence", snap["city"]))
    watch = choice.get("watch")
    local = (isinstance(watch, str) and watch in snap["dongs"]
             and supported("watch_evidence", snap["dongs"][watch]))
    return choice, city, local


def score(paths, record):
    """Only this pass joins the already committed forecasts to the three subsequent observations."""
    with record.open(encoding="utf-8") as f:
        logs = list(map(json.loads, f))
    scores = []
    for window, path in paths.items():
        items = [item for item in logs if item["window"] == window]
        if not items:
            raise ValueError("Missing window")
        for origin, item in zip(origins(path, window), items, strict=True):
            assert all(item[k] == v for k, v in origin.items() if k != "processing_ms")
            assert item["input_sha256"] == digest(request(origin))
        with (path / "analysis.ndjson").open(encoding="utf-8") as f:
            times = {datetime.fromisoformat(s["time"]): s for s in map(json.loads, f)}
        codes = [r["code"] for r in b.read_regions(path)]
        for item in items:
            t = datetime.fromisoformat(item["time"])
            start = times[t]
            later = [times[t + timedelta(minutes=m)] for m in (10, 20, 30)]
            end = later[-1]
            rain = sum(s["city"]["rain_mm"] for s in later) * 2
            assumed = item["snapshot"]["assumed_city_rain_mm_h"]
            a0 = start["city"]["flooded_m2"]
            a30 = end["city"]["flooded_m2"]
            gain = {k: a - p for k, a, p in zip(codes, end["regions"]["flooded_m2"], start["regions"]["flooded_m2"])}
            cutoff = sorted(gain.values(), reverse=True)[2]
            top = {k for k, v in gain.items() if v > 0 and v >= cutoff}
            choice, city_ok, local_ok = decode(item)
            selected = item["regions"][choice["watch"]] if local_ok else None
            issued = choice["direction"] if city_ok and not choice["uncertain"] else "uncertain"
            forecasts = dict(item["baseline"], solar=[issued, selected])
            scores.append(dict(window=window, time=item["time"], delta_m2=a30 - a0,
                               target=direction(a30 - a0, a0), assumed=assumed, realized=rain,
                               matched=abs(rain - assumed) <= max(2.0, 0.3 * assumed),
                               top=sorted(top), largest=max(gain.values()), city_ok=city_ok, local_ok=local_ok,
                               reachable=bool(top.intersection(item["regions"].values())),
                               guess=choice.get("direction"), unsure=choice.get("uncertain"), forecasts=forecasts,
                               watch_gain={k: gain.get(v[1]) for k, v in forecasts.items()}))
    assert len(scores) == len(logs)
    return logs, scores


def report(logs, rows):
    result = {}
    for method in METHODS:
        counts = Counter()
        for s in rows:
            d, w = s["forecasts"][method]
            issued, hit = d != "uncertain", d == s["target"]
            counts.update(n=1, issued=issued, correct=hit, wrong=issued and not hit, matched=s["matched"],
                          matched_correct=s["matched"] and hit, watchable=bool(s["top"]), top3=w in s["top"],
                          rapid=s["largest"] >= 50_000, rapid_hit=(s["watch_gain"][method] or 0) >= 50_000)
        result[method] = dict(counts)
    result["audit"] = dict(targets=dict(Counter(s["target"] for s in rows)),
                           reachable=sum(s["reachable"] for s in rows),
                           city_supported=sum(s["city_ok"] for s in rows),
                           watch_supported=sum(s["local_ok"] for s in rows),
                           best_guess_correct=sum(s["guess"] == s["target"] for s in rows),
                           low_confidence=sum(s["unsure"] is True for s in rows),
                           low_confidence_correct=sum(s["unsure"] is True and s["guess"] == s["target"] for s in rows))
    result["processing_ms"] = {k: round(sum(s["processing_ms"][k] for s in logs), 3)
                               for k in logs[0]["processing_ms"]}
    result["solar_cost"] = dict(requests=len(logs), calls=sum(len(s["calls"]) for s in logs),
        seconds=round(sum(s["seconds"] for s in logs), 4),
        **{k: sum(s["usage"][k] for s in logs) for k in ("prompt_tokens", "completion_tokens")})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("collect", "score"))
    parser.add_argument("extreme", type=Path)
    parser.add_argument("localized", type=Path)
    parser.add_argument("record", type=Path)
    args = parser.parse_args()
    paths = {"extreme": args.extreme, "localized": args.localized}
    if args.mode == "collect":
        collect(paths, args.record)
    else:
        logs, rows = score(paths, args.record)
        print(json.dumps(report(logs, rows), indent=2))


if __name__ == "__main__":
    main()
