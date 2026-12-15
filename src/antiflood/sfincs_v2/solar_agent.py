"""Online Solar investigator. Its only data capability is a bounded snapshot of received summaries."""

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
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


SYSTEM = """You monitor a Seoul flood SIMULATION. Decide what is worth investigating now.
Only the latest situation, recent summary windows and your previous selection exist. No prediction,
causality, safety advice or free text. The general city change and anchor are already covered.
Look for a consequential contrast or a sustained change that the aggregate or anchor conceals.
Choose your own metric, net area filter, rain filter, duration and scope. Use query_flood to inspect.
scope all = every dong in Seoul, districts = district totals, or a district name = dongs inside it.
change ranks area gains (net down ranks losses). relative ranks growth % from at least 5000 m2.
new ranks newly inundated pixels, 10 min only, independent of net area change.
depth ranks rising mean depth, dongs only. persistent ranks minimum area still near peak, 30/60 min.
A rain filter compares this window with the preceding equal one, dongs only, 10/30 min,
requires twice the duration in available_minutes. Areas in m2, depth in m, rainfall in mm.
After seeing evidence, decide if another distinct query would materially resolve ambiguity.
Pick ONE returned row by its id: report = important current fact, watch = specific change to
follow next, quiet = nothing new, clear = withdraw the active selection. Avoid repeating the anchor
or an active finding. Use quiet if already covered. Keep only demonstrable changes."""


def tool(snapshot, rows, can_query):
    actions = ["quiet"]
    if snapshot.overview.get("active"):
        actions.append("clear")
    actions += [f"{action}:{i}" for i in range(1, len(rows) + 1) for action in ("watch", "report")]
    options = {"action": actions}
    if can_query:
        actions.append("inspect")
        options.update(metric=METRICS, minutes=[m for m in (10, 30, 60) if m <= snapshot.overview["available_minutes"]],
                       scope=["all", "districts", *sorted({r["district"] for r in snapshot.regions})],
                       net=["any", "up", "down"], rain=["any", "up", "down"])
    props = {k: {"type": "integer" if k == "minutes" else "string", "enum": v} for k, v in options.items()}
    # Make the first investigation explicit. Follow-ups may omit filters, and a delivery
    # decision never needs to invent parameters for an unused tool.
    required = list(props) if can_query and not rows else ["action"]
    return {"type": "function", "function": {
        "name": "query_flood" if can_query else "select_notice",
        "description": "inspect requires metric and minutes. scope defaults to all, net and rain to any. Otherwise supply only action.",
        "parameters": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}}


def decide(snapshot, *, post=None):
    """One investigation, one optional follow-up and a single deadline for the whole exchange."""
    started = time.monotonic()
    requests, evidence, results = [], [], []
    audit = {"time": snapshot.time, "requests": requests, "status": "quiet"}
    for step in range(3):
        schema = tool(snapshot, evidence, step < 2)
        name = schema["function"]["name"]
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": json.dumps(
                        {"now": snapshot.overview, "results": results}, ensure_ascii=False, separators=(",", ":"))}]
        left = b.TIMEOUT_S - (time.monotonic() - started)
        if left <= 0:
            audit["status"] = "timeout"
            break
        call = {}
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
                intent, idx = action.split(":")
                plan, row = evidence[int(idx) - 1]
                audit.update(status=intent, plan=plan, row=row)
                break
            args = {"scope": "all", "net": "any", "rain": "any", **args}
            call["query"] = args
            if len(args) != 5:
                raise ValueError("Incomplete query")
            if any(item["query"] == args for item in results):
                # A repeated tool call consumes the follow-up, never another scan.
                call["reused"] = True
                if not evidence:
                    break
                continue
            examined, matches = snapshot.search(args)
            # Don't spend a choice on a 10-minute comparison already visible on the dock.
            anchor = snapshot.overview.get("anchor")
            covered = anchor["region"]["code"] if anchor and args["minutes"] == 10 else None
            alternatives = [r for r in matches if r["key"] != covered]
            shortlist = alternatives[:TOP]
            # A pure top-k can hide newly wet pixels in dongs whose *total* area shrank.
            if args["metric"] == "new" and args["net"] == "any":
                contrast = next((r for r in alternatives if r["change_m2"] <= 0), None)
                if contrast and contrast not in shortlist:
                    shortlist.append(contrast)
            rows = []
            for row in shortlist:
                evidence.append((args, row))
                rows.append({"id": len(evidence), **{k: round(v, 4) if isinstance(v, float) else v
                                                 for k, v in row.items() if k != "key"}})
            result = {"query": args, "examined": examined, "matched": len(matches), "rows": rows}
            results.append(result)
            call.update(examined=examined, matched=len(matches), returned=[r["name"] for r in rows])
            if step == 1 and not evidence:
                break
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
                         "new_m2": r["new_m2"][i], "depth_m": r["mean_depth_m"][i],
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
            self.view["source"] = "fallback" if status in ("failed", "invalid", "timeout") else "solar"

    def refresh(self):
        current = self.snapshot
        self.view.pop("selection", None)
        self.view["source"] = "program"
        if self.active:
            age = datetime.fromisoformat(current.time) - datetime.fromisoformat(self.active["since"])
            if timedelta(0) <= age < timedelta(seconds=b.CANDIDATE_TTL_S):
                _, rows = current.search(self.active["plan"])
                row = next((r for r in rows if r["key"] == self.active["key"]), None)
                if row is not None:
                    self.view.update(selection={**self.active, "row": row}, source="solar")
                    return
            self.active = None
