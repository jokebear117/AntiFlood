"""Online Solar investigator. Its only data capability is a bounded snapshot of received summaries."""

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import hashlib
import json
import time

import numpy as np

from . import briefing as b, solar_query as query


# Seven endpoints cover an hour, including the start of a 60 minute comparison.
# Keep analysis columns only. No path, run id, future event list or unbounded lookup.
COLUMNS = ("flooded_m2", "new_m2", "receded_m2", "rain_mm", "rain_30min_mm",
           "mean_depth_m", "jaccard")
METRICS = ("change", "relative", "new", "depth", "persistent")
TOP = 3


@dataclass(frozen=True)
class Snapshot:
    time: str
    regions: tuple
    frames: tuple  # newest first
    overview: dict

    def __post_init__(self):
        now = datetime.fromisoformat(self.time)
        if not 1 <= len(self.frames) <= 7 or any(
            datetime.fromisoformat(f["time"]) != now - i * query.STEP
            for i, f in enumerate(self.frames)
        ):
            raise ValueError("Non-contiguous or out-of-time Solar window")

    def search(self, plan):
        """Apply a data operation to this snapshot only. A tool has no 'until' parameter."""
        metric, scope, minutes = plan["metric"], plan["scope"], plan["minutes"]
        district = scope == "districts"
        if metric not in METRICS or minutes not in (10, 30, 60) or (district and metric == "depth"):
            raise ValueError("Unsupported resolution")
        if metric == "persistent" and minutes == 10:
            raise ValueError("Persistence needs at least 30 minutes")
        q = query.Query(level="district" if district else "dong",
                        places=[] if scope in ("all", "districts") else [scope],
                        metric={"new": "new", "persistent": "peak"}.get(metric, "change"),
                        minutes=minutes, rain=plan["rain"], net=plan["net"], limit=TOP, order="desc")
        examined, rows = query.calculate(q, self.regions, self.frames)
        # Index by full administrative name so dongs sharing a short name never merge.
        members = query.groups(self.regions, q, None)
        span = self.frames[:minutes // 10 + 1]
        current, start = span[0]["regions"], span[-1]["regions"]
        thresholds = b.DetectConfig()
        found = []
        for row in rows:
            cols = members[row["name"]]
            i = cols[0]
            region = self.regions[i]
            row["key"] = row["name"] if district else region["code"]
            if not district:
                row.update(depth_m=current["mean_depth_m"][i], start_depth_m=start["mean_depth_m"][i])
            if metric == "new":
                if row["new_m2"] < thresholds.new_pixels_m2:
                    continue
                if not district:
                    row["jaccard"] = current["jaccard"][i]
            elif metric == "persistent":
                low = min(sum(f["regions"]["flooded_m2"][j] for j in cols) for f in span)
                if low < thresholds.flooded_m2 or row["area_m2"] < thresholds.recede_share * row["peak_m2"]:
                    continue
                row["minimum_m2"] = low
            elif metric == "depth":
                row["depth_gain_m"] = row["depth_m"] - row["start_depth_m"]
                if (row["area_m2"] < thresholds.flooded_m2 or row["start_m2"] < thresholds.dry_m2
                        or row["depth_gain_m"] < thresholds.depth_m):
                    continue
            else:
                if abs(row["change_m2"]) < thresholds.after_rain_m2:
                    continue
                if metric == "relative":
                    if row["start_m2"] < thresholds.dry_m2 or row["change_m2"] <= 0:
                        continue
                    row["growth_pct"] = 100 * row["change_m2"] / row["start_m2"]
                elif plan["net"] != "down" and row["change_m2"] <= 0:
                    continue
            found.append(row)
        key = {"change": "change_m2", "new": "new_m2", "depth": "depth_gain_m",
               "relative": "growth_pct", "persistent": "minimum_m2"}[metric]
        order = "asc" if metric == "change" and plan["net"] == "down" else "desc"
        return examined, query.ranked(found, key, len(found), order)


    def shortlist(self, plan):
        examined, matches = self.search(plan)
        anchor = self.overview.get("anchor")
        covered = anchor["region"]["code"] if anchor and plan["minutes"] == 10 else None
        alternatives = [r for r in matches if r["key"] != covered]
        rows = alternatives[:TOP]
        # The maximum alone can hide newly wet pixels where the total shrank.
        if plan["metric"] == "new" and plan["net"] == "any":
            other = next((r for r in alternatives if r["change_m2"] <= 0), None)
            if other and other not in rows:
                rows.append(other)
        return examined, len(matches), rows

    def comparisons(self, plan, row):
        """Facts about one place, recalculated on each arrival. No row from another dong or time."""
        facts = {plan["metric"]: {}}
        if plan["scope"] == "districts":
            return facts
        i = next(j for j, region in enumerate(self.regions) if region["code"] == row["key"])
        now, prior = (f["regions"] for f in self.frames[:2])
        limit = b.DetectConfig()
        extent = now["flooded_m2"][i]
        delta = extent - prior["flooded_m2"][i]
        fresh, out = now["new_m2"][i], now["receded_m2"][i]
        if fresh >= limit.new_pixels_m2 and delta <= 0:
            facts["offset"] = dict(new_m2=fresh, receded_m2=out, change_m2=delta)
        city = self.overview["city_10min"]["change_m2"]
        if delta >= limit.after_rain_m2:
            if city <= -b.CITY_SHIFT_M2:
                facts["local"] = dict(city_m2=city, change_m2=delta)
            rain, before = now["rain_mm"][i], prior["rain_mm"][i]
            if before * 6 >= limit.rain_min_mm_h and rain <= before * (1 - limit.rain_drop):
                facts["easing"] = dict(previous_mm=before, rain_mm=rain, change_m2=delta)
        if delta <= 0 and extent >= limit.flooded_m2:
            depth, before = now["mean_depth_m"][i], prior["mean_depth_m"][i]
            if depth - before >= limit.depth_m:
                facts["deeper"] = dict(start_depth_m=before, depth_m=depth, change_m2=delta)
        # Prefer the requested duration. Otherwise use the longest available, never sum new pixels.
        for minutes in ([plan["minutes"]] if plan["minutes"] > 10 else [60, 30]):
            n = minutes // 10
            if len(self.frames) > n:
                long = extent - self.frames[n]["regions"]["flooded_m2"][i]
                if delta * long < 0 and min(abs(delta), abs(long)) >= limit.after_rain_m2:
                    facts["turn"] = dict(minutes=minutes, long_m2=long, change_m2=delta)
                    break
        return facts


SYSTEM = """You monitor a Seoul flood SIMULATION. The dashboard already gives city change, an anchor
and a map with all 10-minute gains and losses. Find one useful additional observation. No prediction,
causality, risk rating, advice or free text. Use only received data. Areas in m2, depths in m, rain in mm.
Choose a search for a meaningful difference or sustained trend, or stay quiet if already covered.
scope all = dongs, districts = district totals, a district name = dongs inside it.
change ranks area gains (net down ranks losses). relative ranks growth % from at least 5000 m2.
new ranks newly wet pixels, 10 min only. depth ranks rising mean depth, dongs only.
persistent ranks minimum area still near peak, 30/60 min. rain compares consecutive equal windows,
dongs only, 10/30 min and needs twice that history. A single query returns linked comparisons.
When results arrive compare the places, not their order. Select the place AND the most informative
verified basis. A metric alone repeats the query. If available, offset = new flooding despite no net gain,
turn = opposite short and longer net changes, local = local growth as Seoul shrinks, easing = growth
with less rain, deeper = rising mean depth without area growth. These facts compare the latest 10 min
unless marked otherwise. Choose what the aggregate or anchor would conceal, not simply the largest.
report = current observation, watch = follow a change, quiet = keep current view, clear = withdraw it."""


def tool(snapshot, choices=None):
    actions = ["quiet"]
    if snapshot.overview.get("active"):
        actions.append("clear")
    options = {"action": actions}
    if choices is None:
        actions.append("inspect")
        options.update(metric=METRICS, minutes=[m for m in (10, 30, 60) if m <= snapshot.overview["available_minutes"]],
                       scope=["all", "districts", *sorted({r["district"] for r in snapshot.regions})],
                       net=["any", "up", "down"], rain=["any", "up", "down"])
    else:
        actions.extend(("report", "watch"))
        # Keep the enum identical when a comparison run reverses only the evidence table.
        options["choice"] = sorted(choices)
    props = {k: {"type": "integer" if k == "minutes" else "string", "enum": v} for k, v in options.items()}
    return {"type": "function", "function": {
        "name": "query_flood" if choices is None else "select_notice",
        "description": ("For inspect give metric, minutes, scope, net and rain. Otherwise only action."
                        if choices is None else "For report/watch give one exact choice (basis:place). Otherwise only action."),
        "parameters": {"type": "object", "properties": props, "required": ["action"], "additionalProperties": False}}}


def decide(snapshot, *, post=None, reverse=False):
    """One query and one grounded selection share a deadline. Never expose future rows or free text."""
    started = time.monotonic()
    requests = []
    audit = {"time": snapshot.time, "protocol": "linked-v1", "requests": requests, "status": "quiet"}
    if len(snapshot.frames) < 2:
        return audit
    payload = {"now": snapshot.overview}
    choices = None
    for _ in range(2):
        schema = tool(snapshot, choices)
        name = schema["function"]["name"]
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}]
        left = b.TIMEOUT_S - (time.monotonic() - started)
        if left <= 0:
            audit["status"] = "timeout"
            break
        # A digest lets a saved decision verify its exact evidence and allowed choices offline.
        raw = json.dumps([messages, schema], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        call = {"input_sha256": hashlib.sha256(raw.encode()).hexdigest()}
        requests.append(call)
        begin = time.monotonic()
        try:
            data = (post or b.post)(messages, [schema], {"type": "function", "function": {"name": name}}, left)
            usage = data.get("usage") or {}
            call.update(model=data.get("model"), input=usage.get("prompt_tokens"), output=usage.get("completion_tokens"))
            (invocation,) = data["choices"][0]["message"]["tool_calls"]
            fn = invocation["function"]
            args = json.loads(fn["arguments"])
            props = schema["function"]["parameters"]["properties"]
            if (fn["name"] != name or not isinstance(args, dict) or "action" not in args
                    or any(k not in props or v not in props[k]["enum"] for k, v in args.items())):
                raise ValueError("Invalid tool arguments")
            action = args.pop("action")
            call["action"] = action
            if action in ("quiet", "clear"):
                audit["status"] = action
                break
            if action != "inspect":
                call["choice"] = args["choice"]
                row, basis = choices[args["choice"]]
                audit.update(status=action, plan=plan, row=row, basis=basis)
                break
            plan = {"scope": "all", "net": "any", "rain": "any", **args}
            call["query"] = plan
            if len(plan) != 5:
                raise ValueError("Incomplete query")
            examined, matched, rows = snapshot.shortlist(plan)
            rows.sort(key=lambda r: r["name"], reverse=reverse)
            call.update(examined=examined, matched=matched, returned=[r["name"] for r in rows])
            if not rows:
                break
            choices = {}
            offered = []
            for row in rows:
                facts = snapshot.comparisons(plan, row)
                for kind, values in facts.items():
                    choices[kind + ":" + row["name"]] = (row, {"kind": kind, **values})
                offered.append({**{k: v for k, v in row.items() if k != "key"}, "bases": facts})
            payload.update(query=plan, examined=examined, matched=matched, places=offered)
            call["bases"] = [list(r["bases"]) for r in offered]
        except b.SolarError:
            audit["status"] = "failed"
            break
        except (ValueError, KeyError, TypeError, IndexError):
            audit["status"] = "invalid"
            break
        finally:
            call["seconds"] = round(time.monotonic() - begin, 3)
    audit["elapsed_s"] = round(time.monotonic() - started, 3)
    return audit


class OnlineAgent:
    """One per run. Ingest and commit under the monitor lock, do network work outside it."""

    def __init__(self, regions):
        self.regions = tuple(regions)
        self.history = deque(maxlen=7)
        self.snapshot = self.active = self.previous = self.view = None

    def observe(self, frame, monitor, detections):
        if frame["spinup"]:
            return
        t, r = frame["time"], frame["regions"]
        if self.history and datetime.fromisoformat(t) - datetime.fromisoformat(self.history[0]["time"]) != query.STEP:
            self.history.clear()
            self.active = self.previous = None
        # Copy only derived columns. Future appends, mutable detector state and files are not exposed to a tool.
        self.history.appendleft({"time": t, "regions": {k: tuple(r[k]) if r[k] is not None else None for k in COLUMNS}})
        now, c = monitor.latest, monitor.config
        change = float(now["change"].sum())
        onsets = sum(d["type"] == "new_flooding" and not d["escalated"] for d in detections)
        example = monitor.example()
        focus = None
        if len(self.history) > 1:
            i = monitor.index[example["region_id"]] if example else int(now["change"].argmax())
            if example or now["change"][i] >= c.growth_m2:
                before = self.history[1]["regions"]
                focus = {"region": self.regions[i], "change_m2": float(now["change"][i]),
                         "new_m2": r["new_m2"][i], "receded_m2": r["receded_m2"][i],
                         "depth_m": r["mean_depth_m"][i],
                         "start_depth_m": before["mean_depth_m"][i], "rain_mm": r["rain_mm"][i],
                         "previous_mm": before["rain_mm"][i]}
        major = abs(change) >= b.CITY_SHIFT_M2 or onsets >= b.WIDESPREAD
        city = {"change_m2": change, "onsets": onsets, "widespread": onsets >= b.WIDESPREAD,
                "threshold_m2": c.flooded_m2}
        self.view = {"kind": "notices", "time": t, "interval": frame["interval"],
                     "city": city if major else None, "anchor": focus, "source": "program"}
        if major:
            scenario = monitor.scenario()
            direction = monitor.directions(scenario)[0]
            if direction != "uncertain":
                self.view["outlook"] = {"direction": direction, "scenario": scenario["kind"],
                                        "rain_mm_h": scenario["rain_mm_h"], "horizon_min": b.HORIZON_MIN,
                                        "time": t, "valid_until": (datetime.fromisoformat(t)
                                                                  + timedelta(minutes=b.HORIZON_MIN)).isoformat()}
        counts = {}
        for d in detections:
            key = "flood_growth" if d["type"] == "new_flooding" and d["escalated"] else d["type"]
            counts[key] = counts.get(key, 0) + 1
        # Scope cues, never a prescribed investigation. In particular a shrinking city
        # does not imply that every dong is shrinking or that water is getting shallower.
        variation = {}
        if len(self.history) > 1:
            depth_gain = now["depth"] - self.history[1]["regions"]["mean_depth_m"]
            for name, mask in (("net_gain", now["change"] > 0), ("net_loss", now["change"] < 0)):
                wet = mask & (now["area"] >= c.flooded_m2)
                variation[name] = {"dongs": int(wet.sum()),
                                   "mean_depth_up_5cm": int((wet & (depth_gain >= c.depth_m)).sum()),
                                   "rain_easing": int((wet & (monitor.rain.trend < 0)).sum()),
                                   "new_2ha": int((wet & (now["new"] >= c.new_pixels_m2)).sum())}
        overview = {"time": t, "available_minutes": (len(self.history) - 1) * 10,
                    "city_10min": {**city, **{k: frame["city"][k] for k in
                                              ("flooded_m2", "new_m2", "receded_m2", "jaccard", "rain_mm")}},
                    "detections": counts, "anchor": focus, "wet_dongs_10min": variation,
                    "dongs_new_2ha_net_nonpositive": int(((now["new"] >= c.new_pixels_m2) & (now["change"] <= 0)).sum()),
                    "city_recent_area_m2": [b.rounded(v, 0) for v in monitor.city_recent[1]],
                    "city_recent_rain_mm_h": [b.rounded(v, 2) for v in monitor.city_recent[0]],
                    "previous": self.previous}
        self.snapshot = Snapshot(t, self.regions, tuple(self.history), overview)
        self.refresh()
        if "selection" in self.view:
            overview["active"] = self.view["selection"]

    def commit(self, decision):
        """Never publish an old reading as current, including when a network call spans multiple arrivals."""
        if not any(f["time"] == decision["time"] for f in self.history):
            return  # The run lost continuity or the entire decision window has passed.
        status = decision["status"]
        if status in ("report", "watch"):
            self.active = {"since": decision["time"], "intent": status, "plan": decision["plan"],
                           "key": decision["row"]["key"]}
            if decision.get("basis"):
                self.active["basis_kind"] = decision["basis"]["kind"]
                if decision["basis"]["kind"] == "turn":
                    self.active["basis_minutes"] = decision["basis"]["minutes"]
        elif status == "clear":
            self.active = None
        self.previous = {"time": decision["time"], "decision": status, "region": decision.get("row", {}).get("name")}
        self.refresh()
        # A new interval can arrive while Solar is responding. Rebind the latest context
        # without changing either the in-flight input or a previously returned snapshot.
        overview = {**self.snapshot.overview, "previous": self.previous}
        overview.pop("active", None)
        if "selection" in self.view:
            overview["active"] = self.view["selection"]
        self.snapshot = replace(self.snapshot, overview=overview)
        if self.snapshot.time == decision["time"]:
            self.view["attempt"] = status
            if status in ("failed", "invalid", "timeout") and not self.active:
                self.view["source"] = "fallback"

    def refresh(self):
        current = self.snapshot
        self.view.pop("selection", None)
        self.view.pop("attempt", None)
        self.view["source"] = "program"
        if self.active:
            age = datetime.fromisoformat(current.time) - datetime.fromisoformat(self.active["since"])
            if timedelta(0) <= age < timedelta(seconds=b.CANDIDATE_TTL_S):
                _, rows = current.search(self.active["plan"])
                row = next((r for r in rows if r["key"] == self.active["key"]), None)
                if row is not None:
                    selected = {**self.active, "row": row}
                    if kind := self.active.get("basis_kind"):
                        facts = current.comparisons(self.active["plan"], row)
                        if kind not in facts or facts[kind].get("minutes") != self.active.get("basis_minutes"):
                            self.active = None
                            return
                        selected["basis"] = {"kind": kind, **facts[kind]}
                    self.view.update(selection=selected, source="solar")
                    return
            self.active = None
