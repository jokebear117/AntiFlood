"""Autonomous situation briefing on top of the per-interval dong summaries that stream_analysis writes.

The briefing never touches the engine: it reads analysis.ndjson as the run appends it, keeps fixed-size state per dong,
detects state changes, and asks Solar to interpret only when a change was detected. The program computes every fact
(rain falling, extent growing, below the event peak, ...) from the simulated values; Solar picks an insight type that
those facts support and writes a title and an optional one-sentence detail. Region names, numbers, units, times, the
rain scenario and state colours stay with the program. A reply item whose insight lacks its facts, or whose wording
claims what the facts do not hold, is replaced by a program message built from the same facts; Solar is never asked
twice for one interval.

Decaying window: S = (1 - a) S + a x per stream record (10 minutes). When records are dt seconds apart the weight is
1 - (1 - a)^(dt / 600), so the half-life stays fixed in simulated time. Fast a = 0.5 (half-life 10 min), slow a = 0.1
(about 66 min); trend = fast - slow, a summary of the recent direction rather than a rate. Current values, the last
three intervals, the event onset and peak are kept beside the averages, so smoothing never hides the latest state.

Each briefing sends at most MAX_FOCUS dongs in detail. The first is the highest-scoring change; the remaining slots
prefer, at similar scores, a different change type, another district, and dongs whose state moved since they were
last briefed. Every change detected since the previous briefing is also sent as a compact per-type aggregate.

The 30-minute outlook is conditional on one Seoul-wide rain scenario (held or trend extended, never negative, at most
1.5 times the present rate). No future state is simulated: the outlook is a direction (increase, hold, ease or
uncertain) chosen from the directions the observed trends allow, valid for 30 simulated minutes.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request

import numpy as np

REFERENCE_S = 600.0
FAST_ALPHA = 0.5
SLOW_ALPHA = 0.1
HORIZON_MIN = 30
MAX_FOCUS = 3
RECENT = 3  # intervals of rain, area and depth kept per dong
CANDIDATE_TTL_S = 1800.0  # a change left out of a full request waits at most 30 simulated minutes for the next one
MIN_GAP_S = 20.0  # wall-clock seconds between Solar requests, whatever the replay speed
TIMEOUT_S = 30.0
ENDPOINT = "https://api.upstage.ai/v1/chat/completions"
CITY = "seoul"
NEW_WINDOW_S = 1800.0  # flooding counts as new for 30 simulated minutes after its onset
PERSIST_S = 3600.0
SAME_TYPE = 0.6  # score factor for a later slot whose main change type is already in the request
SAME_DISTRICT = 0.85
STALE = 0.5  # factor for a dong briefed before whose area and depth have hardly moved since
CITY_SHIFT_M2 = 100_000.0  # Seoul-wide extent trend that counts as growth or recovery
WIDESPREAD = 10  # dongs with new flooding since the last briefing
UNEVEN = 3  # dongs growing or deepening (or receding) now that count as a Seoul-wide pattern


@dataclass(frozen=True)
class DetectConfig:
    """Screening thresholds, set before looking at the comparison results; not calibrated warning levels."""

    flooded_m2: float = 20_000.0  # a dong counts as flooded from 2 ha (same size as the new_flooding query)
    dry_m2: float = 5_000.0  # and as dry again below 0.5 ha
    growth_m2: float = 30_000.0  # fast average of flooded area above the slow one by 3 ha
    after_rain_m2: float = 10_000.0  # smaller growth still counts when rain is falling off
    recede_m2: float = 20_000.0
    recede_share: float = 0.8  # and the area is below this share of its event peak
    depth_m: float = 0.05  # fast average of mean depth above the slow one by 5 cm
    rain_drop: float = 0.3  # local rain fast average below slow by this share
    rain_min_mm_h: float = 2.0  # of a slow average of at least this rate
    rain_shift_mm_h: float = 10.0  # city-wide rain fast vs slow average
    escalate: float = 2.0  # an ongoing event is reported again once its flooded area grew by this factor
    rearm: int = 3  # an event ends after its condition was false this many intervals
    depth_fact_m: float = 0.02  # mean depth trend that counts as rising or falling in a fact
    heavy_mm_h: float = 30.0
    shallow_m: float = 0.15


EVENT_TYPES = ("new_flooding", "flood_growth", "deepening", "growth_after_rain_decline", "receding",
               "rain_rising", "rain_easing", "regrowth", "cleared")
WEIGHT = {"growth_after_rain_decline": 3.0, "rain_rising": 2.5, "regrowth": 2.5, "new_flooding": 2.0,
          "deepening": 2.0, "rain_easing": 2.0, "flood_growth": 1.5, "receding": 1.0, "cleared": 0.5}
EPISODES = ("new_flooding", "flood_growth", "deepening", "growth_after_rain_decline", "receding",
            "rain_rising", "rain_easing")
REGION_TYPES = ("new_flooding", "flood_growth", "deepening", "growth_after_rain_decline", "regrowth", "receding",
                "cleared")

# Insight types and the facts each needs, all of them, in the scope of the item (a dong or Seoul).
INSIGHTS = {
    "regrowth": ("regrowth",),
    "growth_after_rain_decline": ("rainfall_declining", "flood_area_expanding"),
    "local_worsening": ("local_worsening",),
    "uneven_recovery": ("flood_area_contracting", "dongs_worsening"),
    "mixed_local_changes": ("dongs_worsening", "dongs_receding"),
    "depth_rising_as_extent_contracts": ("flood_area_contracting", "mean_depth_rising"),
    "widespread_new_flooding": ("widespread_new_flooding",),
    "new_flooding": ("new_flooding",),
    "extent_and_depth_rising": ("flood_area_expanding", "mean_depth_rising"),
    "growth_with_rain": ("rainfall_rising", "flood_area_expanding"),
    "flood_growth": ("flood_area_expanding",),
    "deepening": ("mean_depth_rising",),
    "recovery_from_peak": ("below_event_peak", "flood_area_contracting"),
    "flood_receding": ("flood_area_contracting",),
    "persistent_flooding": ("persistent_flooding", "rain_light"),
    "flooding_cleared": ("flooding_cleared",),
    "scattered_worsening": ("dongs_worsening",),
    "steady": (),
}
FLAT = {"mixed_local_changes", "scattered_worsening", "steady"}  # need Seoul's extent to neither grow nor contract
CITY_ONLY = {"uneven_recovery", "widespread_new_flooding", "mixed_local_changes", "scattered_worsening", "steady"}
REGION_ONLY = {"local_worsening", "new_flooding", "flooding_cleared", "persistent_flooding"}
# Labels the dashboard shows beside each item; a title that only restates its label is rejected.
LABELS = {"regrowth": "Spreading again", "growth_after_rain_decline": "Growth after rain eases",
          "local_worsening": "Local worsening", "uneven_recovery": "Uneven recovery",
          "mixed_local_changes": "Mixed changes", "scattered_worsening": "Local worsening",
          "depth_rising_as_extent_contracts": "Deeper, smaller extent", "widespread_new_flooding": "New flooding",
          "new_flooding": "New flooding", "extent_and_depth_rising": "Extent and depth rising",
          "growth_with_rain": "Growth with rain", "flood_growth": "Spreading", "deepening": "Deepening",
          "recovery_from_peak": "Below peak", "flood_receding": "Receding", "persistent_flooding": "Persisting", "flooding_cleared": "Cleared",
          "steady": "Stable", "increase": "Flooding grows", "hold": "Flooding holds", "ease": "Flooding eases",
          "uncertain": "Uncertain"}
# Program messages used when a reply item fails its checks or no reply came.
TEMPLATES = {"regrowth": "Flooding expands again after receding",
             "growth_after_rain_decline": "Flood growth persists after rainfall eases",
             "local_worsening": "Flooding worsens here while Seoul recovers",
             "uneven_recovery": "Recovery remains uneven across Seoul",
             "mixed_local_changes": "Growth and recovery coexist across Seoul",
             "scattered_worsening": "Some dongs worsen as Seoul's extent holds",
             "depth_rising_as_extent_contracts": "Mean depth rises as flood extent contracts",
             "widespread_new_flooding": "New flooding appears in many dongs",
             "new_flooding": "Flooding begins in this dong",
             "extent_and_depth_rising": "Flood extent and depth rise together",
             "growth_with_rain": "Flood extent grows with heavier rain",
             "flood_growth": "Flood extent keeps expanding",
             "deepening": "Mean depth keeps rising",
             "recovery_from_peak": "Flood extent falls from its earlier peak",
             "flood_receding": "Flood extent keeps contracting",
             "persistent_flooding": "Flooding persists with little rain",
             "flooding_cleared": "Flooding has cleared",
             "steady": "No major change across Seoul"}
DIRECTIONS = ("increase", "hold", "ease", "uncertain")
OUTLOOK_TEMPLATES = {"increase": "Risk of continued flood growth", "hold": "Flood extent likely to hold",
                     "ease": "Potential recovery if rain eases", "uncertain": "Outlook uncertain"}


class DecayingWindow:
    """Fast and slow exponential averages per key; memory is O(keys) however long the stream runs."""

    def __init__(self, size, fast=FAST_ALPHA, slow=SLOW_ALPHA):
        self.alpha = (fast, slow)
        self.fast = np.zeros(size)
        self.slow = np.zeros(size)
        self.last = None

    def update(self, values, when):
        values = np.asarray(values, dtype=np.float64)
        if self.last is None:
            self.fast[:] = values
            self.slow[:] = values
        else:
            dt = max((when - self.last).total_seconds(), 0.0)
            for average, alpha in zip((self.fast, self.slow), self.alpha):
                average += (1 - (1 - alpha) ** (dt / REFERENCE_S)) * (values - average)
        self.last = when

    @property
    def trend(self):
        return self.fast - self.slow

    @property
    def nbytes(self):
        return self.fast.nbytes + self.slow.nbytes


class Episode:
    """Per-key event state: fires once when a condition starts, again only when it clearly worsens."""

    def __init__(self, size, rearm):
        self.active = np.zeros(size, dtype=bool)
        self.quiet = np.zeros(size, dtype=np.int16)
        self.reported = np.zeros(size)
        self.rearm = rearm

    def update(self, fire, keep, level, escalate=None, step=0.0):
        self.quiet = np.where(keep, 0, np.minimum(self.quiet + 1, self.rearm)).astype(np.int16)
        self.active &= self.quiet < self.rearm
        fresh = fire & ~self.active
        more = np.zeros_like(fresh)
        if escalate is not None:
            more = fire & self.active & (level >= self.reported * escalate) & (level - self.reported >= step)
        fired = fresh | more
        self.active |= fired
        self.reported[fired] = level[fired]
        return fresh, more

    @property
    def nbytes(self):
        return self.active.nbytes + self.quiet.nbytes + self.reported.nbytes


def rounded(value, digits=3):
    value = float(value)
    return None if math.isnan(value) else round(value, digits)


def minutes_since(now_s, then_s):
    return None if math.isnan(then_s) else int(round((now_s - then_s) / 60))


class SituationMonitor:
    """Decaying windows, change detection, facts and candidate selection for one run. Not thread safe on its own."""

    def __init__(self, regions, config=DetectConfig(), diverse=True):
        self.items = [{"code": r["code"], "name": r["name"], "district": r["district"]} for r in regions]
        self.index = {item["code"]: i for i, item in enumerate(self.items)}
        self.config = config
        self.diverse = diverse
        g = len(self.items)
        self.rain, self.area, self.depth = DecayingWindow(g), DecayingWindow(g), DecayingWindow(g)
        self.city_rain, self.city_area = DecayingWindow(1), DecayingWindow(1)
        self.peak = np.zeros(g)
        self.peak_at = np.full(g, np.nan)
        self.onset = np.full(g, np.nan)
        self.receded = np.zeros(g, dtype=bool)
        self.recent = np.full((3, RECENT, g), np.nan)  # rain mm/h, flooded m2, mean depth m; oldest first
        self.city_recent = np.full((2, RECENT), np.nan)  # rain mm/h, flooded m2
        self.city_peak, self.city_peak_at = 0.0, math.nan
        self.sent = np.full((2, g), np.nan)  # flooded m2 and mean depth when the dong was last briefed
        self.sent_at = np.full(g, np.nan)
        self.episodes = {name: Episode(1 if name.startswith("rain_") else g, config.rearm) for name in EPISODES}
        self.candidates = {}
        self.since = {}  # every change detected since the previous briefing, for the aggregate
        self.since_time = None
        self.latest = None
        self.event_intervals = 0
        self.previous = None
        self.dirty = False

    def state_bytes(self):
        windows = (self.rain, self.area, self.depth, self.city_rain, self.city_area)
        arrays = (self.peak, self.peak_at, self.onset, self.receded, self.recent, self.city_recent, self.sent,
                  self.sent_at)
        return int(sum(w.nbytes for w in windows) + sum(a.nbytes for a in arrays)
                   + sum(e.nbytes for e in self.episodes.values()))

    def add(self, summary):
        """Fold one interval summary into the state; returns the changes detected in it (empty during spin-up)."""
        when = datetime.fromisoformat(summary["time"])
        now_s = when.timestamp()
        r, city = summary["regions"], summary["city"]
        rain = np.asarray(r["rain_mm"], dtype=np.float64) * 3600 / REFERENCE_S
        area = np.asarray(r["flooded_m2"], dtype=np.float64)
        depth = np.asarray(r["mean_depth_m"], dtype=np.float64)
        city_rain = city["rain_mm"] * 3600 / REFERENCE_S
        self.rain.update(rain, when)
        self.area.update(area, when)
        self.depth.update(depth, when)
        self.city_rain.update([city_rain], when)
        self.city_area.update([city["flooded_m2"]], when)
        # The peak belongs to one flood episode: it starts again once the dong has been dry.
        wet = self.episodes["new_flooding"].active | (area >= self.config.dry_m2)
        higher = wet & (area > self.peak)
        self.peak_at = np.where(higher, now_s, np.where(wet, self.peak_at, np.nan))
        self.peak = np.where(wet, np.maximum(self.peak, area), 0.0)
        if city["flooded_m2"] > self.city_peak:
            self.city_peak, self.city_peak_at = city["flooded_m2"], now_s
        self.recent = np.roll(self.recent, -1, axis=1)
        self.recent[:, -1] = (rain, area, depth)
        self.city_recent = np.roll(self.city_recent, -1, axis=1)
        self.city_recent[:, -1] = (city_rain, city["flooded_m2"])
        self.latest = {"time": summary["time"], "seconds": now_s, "interval": summary["interval"], "rain": rain,
                       "area": area, "depth": depth, "change": np.asarray(r["change_m2"], dtype=np.float64),
                       "max_depth": np.asarray(r["max_depth_m"], dtype=np.float64), "city": city}
        if self.since_time is None:
            self.since_time = summary["time"]
        if summary["spinup"]:
            self.event_intervals = 0
            return []
        self.event_intervals += 1
        if self.event_intervals < 2:
            return []
        detections = self.detect()
        for item in detections:
            key = (item["region"]["code"] if item["region"] else CITY, item["type"])
            self.candidates[key] = item
            self.since[key] = item
        self.dirty = self.dirty or bool(detections)
        return detections

    def detect(self):
        c, now = self.config, self.latest
        area, depth = now["area"], now["depth"]
        ta, td, tr = self.area.trend, self.depth.trend, self.rain.trend
        flooded = area >= c.flooded_m2
        e = self.episodes
        found = {}
        was_wet = e["new_flooding"].active.copy()
        found["new_flooding"] = e["new_flooding"].update(flooded, area >= c.dry_m2, area, c.escalate, c.flooded_m2)
        ended = was_wet & ~e["new_flooding"].active
        self.onset[found["new_flooding"][0]] = now["seconds"]
        self.onset[ended] = np.nan
        found["flood_growth"] = e["flood_growth"].update(ta >= c.growth_m2, ta >= c.growth_m2, area, c.escalate,
                                                         c.flooded_m2)
        found["deepening"] = e["deepening"].update((td >= c.depth_m) & flooded, td >= c.depth_m, depth, c.escalate, 0.1)
        falling = (self.rain.slow >= c.rain_min_mm_h) & (tr <= -c.rain_drop * self.rain.slow)
        after = falling & (ta >= c.after_rain_m2)
        found["growth_after_rain_decline"] = e["growth_after_rain_decline"].update(after, after, area, c.escalate,
                                                                                   c.flooded_m2)
        receding = (ta <= -c.recede_m2) & (area <= c.recede_share * self.peak)
        found["receding"] = e["receding"].update(receding, receding, area)
        rising_now = np.array([self.city_rain.trend[0] >= max(c.rain_shift_mm_h, 0.5 * self.city_rain.slow[0])])
        easing_now = np.array([(self.city_rain.slow[0] >= c.rain_shift_mm_h)
                               & (self.city_rain.trend[0] <= -max(c.rain_shift_mm_h, 0.5 * self.city_rain.slow[0]))])
        city_level = self.city_rain.fast
        found["rain_rising"] = e["rain_rising"].update(rising_now, rising_now, city_level)
        found["rain_easing"] = e["rain_easing"].update(easing_now, easing_now, city_level)
        # Growth and recession end each other, so the turn from one to the other is reported.
        grew = found["new_flooding"][0] | found["flood_growth"][0] | found["growth_after_rain_decline"][0]
        e["receding"].active &= ~grew
        for name in ("flood_growth", "growth_after_rain_decline", "deepening"):
            e[name].active &= ~found["receding"][0]
        e["rain_easing"].active &= ~rising_now
        e["rain_rising"].active &= ~easing_now
        regrow = grew & self.receded & ~found["new_flooding"][0]
        self.receded = (self.receded & ~regrow & ~ended) | found["receding"][0]
        none = np.zeros_like(regrow)
        found["regrowth"] = (regrow, none)
        found["cleared"] = (ended, none)
        out = []
        for name, (fresh, more) in found.items():
            for i in np.flatnonzero(fresh | more):
                out.append(self.detection(name, None if name.startswith("rain_") else int(i), bool(more[i])))
        return out

    def detection(self, name, i, escalated):
        now = self.latest
        if i is None:
            city = now["city"]
            values = {"flooded_m2": city["flooded_m2"], "rain_mm_h": city["rain_mm"] * 6,
                      "rain_trend_mm_h": self.city_rain.trend[0], "area_trend_m2": self.city_area.trend[0]}
            region, magnitude = None, abs(self.city_rain.trend[0]) / 10
        else:
            values = {"flooded_m2": now["area"][i], "change_10min_m2": now["change"][i],
                      "area_trend_m2": self.area.trend[i], "mean_depth_m": now["depth"][i],
                      "depth_trend_m": self.depth.trend[i], "rain_mm_h": now["rain"][i],
                      "rain_trend_mm_h": self.rain.trend[i], "peak_m2": self.peak[i]}
            region = self.items[i]
            magnitude = abs(self.area.trend[i]) / 1e5 + abs(self.depth.trend[i]) / 0.1
        return {"time": now["time"], "interval": now["interval"], "type": name, "region": region,
                "escalated": escalated, "score": rounded(WEIGHT[name] * (1 + magnitude)),
                "values": {k: rounded(v, 4) for k, v in values.items()}}

    # Facts: checked statements about the latest interval, each with the values it compares.

    def worsening(self):
        c, now = self.config, self.latest
        return (self.area.trend >= c.growth_m2) | ((self.depth.trend >= c.depth_m) & (now["area"] >= c.flooded_m2))

    def city_facts(self, aggregate):
        c, now = self.config, self.latest
        facts = {}

        def put(name, current, compare, unit, basis):
            facts[name] = {"current": rounded(current), "compare": rounded(compare), "unit": unit, "basis": basis}

        rain, slow, trend = now["city"]["rain_mm"] * 6, self.city_rain.slow[0], self.city_rain.trend[0]
        self.rain_facts(put, rain, slow, trend, self.city_rain.fast[0], self.city_recent[0, -2])
        area, before = now["city"]["flooded_m2"], self.city_recent[1, -2]
        change = area - before if not math.isnan(before) else 0.0
        if self.city_area.trend[0] >= CITY_SHIFT_M2 and change > 0:
            put("flood_area_expanding", area, before, "m2", "now vs 10 min earlier")
        if self.city_area.trend[0] <= -CITY_SHIFT_M2 and change < 0:
            put("flood_area_contracting", area, before, "m2", "now vs 10 min earlier")
        if self.city_peak >= 1e6:
            if area >= 0.98 * self.city_peak:
                put("at_event_peak", area, self.city_peak, "m2", "now vs event peak")
            elif area <= c.recede_share * self.city_peak:
                put("below_event_peak", area, self.city_peak, "m2", "now vs event peak")
        new = next((t["new"] for t in aggregate if t["type"] == "new_flooding"), 0)
        if new >= WIDESPREAD:
            put("widespread_new_flooding", new, WIDESPREAD, "dongs", "new flooding since the last briefing")
        worse = int(self.worsening().sum())
        if worse >= UNEVEN:
            put("dongs_worsening", worse, UNEVEN, "dongs", "dongs growing or deepening now")
        receding = int(self.episodes["receding"].active.sum())
        if receding >= UNEVEN:
            put("dongs_receding", receding, UNEVEN, "dongs", "dongs receding now")
        return facts

    def rain_facts(self, put, rain, slow, trend, fast, before):
        """The averages give the recent direction; the last interval and the current level must agree with it."""
        c = self.config
        before = rain if math.isnan(before) else before
        if slow >= c.rain_min_mm_h and trend <= -c.rain_drop * slow and rain <= before and rain < slow:
            put("rainfall_declining", rain, slow, "mm/h", "now vs last hour average")
        if fast >= c.rain_min_mm_h and trend >= max(c.rain_min_mm_h, c.rain_drop * slow) and rain >= before \
                and rain > slow:
            put("rainfall_rising", rain, slow, "mm/h", "now vs last hour average")
        if rain >= c.heavy_mm_h:
            put("heavy_rain", rain, c.heavy_mm_h, "mm/h", "now vs threshold")
        if rain < c.rain_min_mm_h:
            put("rain_light", rain, c.rain_min_mm_h, "mm/h", "now vs threshold")

    def region_facts(self, i, types, city):
        c, now = self.config, self.latest
        facts = {}

        def put(name, current, compare, unit, basis):
            facts[name] = {"current": rounded(current), "compare": rounded(compare), "unit": unit, "basis": basis}

        self.rain_facts(put, now["rain"][i], self.rain.slow[i], self.rain.trend[i], self.rain.fast[i],
                        self.recent[0, -2, i])
        area, depth, change = now["area"][i], now["depth"][i], now["change"][i]
        if self.area.trend[i] >= c.after_rain_m2 and change > 0:
            put("flood_area_expanding", area, area - change, "m2", "now vs 10 min earlier")
        if self.area.trend[i] <= -c.after_rain_m2 and change < 0:
            put("flood_area_contracting", area, area - change, "m2", "now vs 10 min earlier")
        before = self.recent[2, -2, i]
        if area >= c.dry_m2 and not math.isnan(before):
            if self.depth.trend[i] >= c.depth_fact_m and depth > before:
                put("mean_depth_rising", depth, before, "m", "mean over flooded cells, now vs 10 min earlier")
            if self.depth.trend[i] <= -c.depth_fact_m and depth < before:
                put("mean_depth_falling", depth, before, "m", "mean over flooded cells, now vs 10 min earlier")
            if depth < c.shallow_m:
                put("shallow_water", depth, c.shallow_m, "m", "mean over flooded cells vs threshold")
        peak = self.peak[i]
        if peak >= c.flooded_m2:
            if area >= 0.98 * peak:
                put("at_event_peak", area, peak, "m2", "now vs event peak")
            elif area <= c.recede_share * peak:
                put("below_event_peak", area, peak, "m2", "now vs event peak")
        age = now["seconds"] - self.onset[i]
        if age <= NEW_WINDOW_S:
            put("new_flooding", area, 0.0, "m2", "since onset")
        if age >= PERSIST_S and area >= c.flooded_m2 and "flood_area_contracting" not in facts:
            put("persistent_flooding", age / 60, PERSIST_S / 60, "min", "since onset")
        if "regrowth" in types:
            put("regrowth", area, area - change, "m2", "growth after a recession in this event")
        if "cleared" in types:
            put("flooding_cleared", area, c.dry_m2, "m2", "below the dry threshold for three intervals")
        if ("flood_area_expanding" in facts or "mean_depth_rising" in facts) and "flood_area_contracting" in city:
            put("local_worsening", area, area - change, "m2", "dong worsens while Seoul's extent contracts")
        return facts

    def aggregate(self):
        """Every change since the previous briefing per type: dongs detected, still active, districts, extent."""
        now, out = self.latest, []
        detected = [d for d in self.since.values() if d["region"]]
        for name in REGION_TYPES:
            # A repeated new_flooding report means the flood doubled: it counts as growth.
            codes = list(dict.fromkeys(d["region"]["code"] for d in detected if name == (
                "flood_growth" if d["type"] == "new_flooding" and d["escalated"] else d["type"])))
            idx = [self.index[code] for code in codes]
            if name == "new_flooding":
                active = (now["seconds"] - self.onset) <= NEW_WINDOW_S
            elif name in self.episodes:
                active = self.episodes[name].active
            else:
                active = None
            active_n = int(active.sum()) if active is not None else len(idx)
            if not idx and not active_n:
                continue
            districts = {}
            for i in idx:
                districts[self.items[i]["district"]] = districts.get(self.items[i]["district"], 0) + 1
            top = sorted(districts.items(), key=lambda kv: -kv[1])
            biggest = max(idx, key=lambda i: now["area"][i]) if idx else None
            ongoing = int(active[idx].sum()) if active is not None and idx else len(idx)
            out.append({"type": name, "new": len(idx), "ongoing": ongoing, "active": active_n,
                        "districts": len(districts), "top_district_share": rounded(top[0][1] / len(idx), 2)
                        if top else None, "area_change_m2": rounded(now["change"][idx].sum() if idx else 0.0, 0),
                        "top_districts": [district for district, _ in top[:3]],
                        "representative": self.items[biggest] if biggest is not None else None})
        affected = len({d["region"]["code"] for d in detected})
        return out, affected

    def scenario(self):
        """One conditional rain scenario for the next 30 minutes from the city-wide window."""
        now = self.latest["city"]["rain_mm"] * 3600 / REFERENCE_S
        fast, slow = self.city_rain.fast[0], self.city_rain.slow[0]
        projected = float(np.clip(now + (fast - slow), 0.0, 1.5 * max(now, fast)))
        if max(now, fast) < 0.5 and projected < 0.5:
            return {"id": "S1", "kind": "none", "rain_mm_h": 0.0,
                    "text": f"No rain over the next {HORIZON_MIN} min"}
        if self.event_intervals < 3 or abs(projected - now) < max(2.0, 0.2 * now):
            return {"id": "S1", "kind": "hold", "rain_mm_h": rounded(now, 1),
                    "text": f"Rain holds near {now:.0f} mm/h for {HORIZON_MIN} min"}
        kind = "rise" if projected > now else "ease"
        verb = "rises" if kind == "rise" else "eases"
        return {"id": "S1", "kind": kind, "rain_mm_h": rounded(projected, 1),
                "text": f"Rain {verb} toward {projected:.0f} mm/h, following the last hour's trend"}

    def directions(self, city, scenario):
        """Outlook directions the observed Seoul-wide trends allow under the scenario, most supported first.

        A direction is put first only when Seoul's extent already moves that way (or rain rises onto growing
        flooding). Without a clear extent trend the evidence is thin and "uncertain" comes first.
        """
        if self.event_intervals < 3:
            return ["uncertain"]
        up, down = "flood_area_expanding" in city, "flood_area_contracting" in city
        kind = scenario["kind"]
        if kind == "rise" or (kind == "hold" and scenario["rain_mm_h"] >= self.config.rain_shift_mm_h):
            return ["increase", "uncertain", "hold"] if up else ["uncertain", "hold", "increase"] if down \
                else ["uncertain", "increase", "hold"]
        # Light, easing or no rain: falling rain does not mean flooding eases at once.
        if up:
            return ["increase", "uncertain", "hold"]
        if down:
            return ["ease", "uncertain", "hold"]
        return ["uncertain", "hold", "ease"]

    def stale(self, i):
        c = self.config
        if math.isnan(self.sent_at[i]):
            return False
        return (abs(self.latest["area"][i] - self.sent[0, i]) < c.growth_m2
                and abs(self.latest["depth"][i] - self.sent[1, i]) < c.depth_m)

    def select(self, regions):
        """Keep the top change, then fill slots preferring other change types, districts and moved dongs."""
        if not self.diverse:
            return regions[:MAX_FOCUS]
        regions = [r for r in regions if r[0] != CITY]  # Seoul-wide rain changes go into the overview
        chosen, rest = regions[:1], regions[1:]
        while rest and len(chosen) < MAX_FOCUS:
            types = {r[2][0] for r in chosen}
            districts = {r[1]["region"]["district"] for r in chosen}

            def effective(entry):
                code, item, kinds = entry
                score = item["score"] * (STALE if self.stale(self.index[code]) else 1.0)
                score *= SAME_TYPE if kinds[0] in types else 1.0
                return score * (SAME_DISTRICT if item["region"]["district"] in districts else 1.0)

            best = max(rest, key=effective)
            chosen.append(best)
            rest.remove(best)
        return chosen

    def take(self):
        """Pick up to MAX_FOCUS waiting changes, build the briefing context, and remove what was picked."""
        if self.latest is None:
            return None
        limit = datetime.fromisoformat(self.latest["time"])
        self.candidates = {key: item for key, item in self.candidates.items()
                           if (limit - datetime.fromisoformat(item["time"])).total_seconds() <= CANDIDATE_TTL_S}
        self.dirty = False
        if not self.candidates:
            return None
        ranked = sorted(self.candidates.items(), key=lambda kv: (-kv[1]["score"], kv[1]["time"]))
        regions, seen = [], set()
        for key, item in ranked:
            if key[0] in seen:
                continue
            seen.add(key[0])
            # A repeated new_flooding report means the flood doubled: growth, not a new onset.
            kinds = ["flood_growth" if k[1] == "new_flooding" and other["escalated"] else k[1]
                     for k, other in ranked if k[0] == key[0]]
            regions.append((key[0], item, list(dict.fromkeys(kinds))))
        focus = self.select(regions)
        for code, _, _ in focus:
            for name in EVENT_TYPES:
                self.candidates.pop((code, name), None)
        context = self.context(focus)
        for code, _, _ in focus:
            if code != CITY:
                i = self.index[code]
                self.sent[:, i] = (self.latest["area"][i], self.latest["depth"][i])
                self.sent_at[i] = self.latest["seconds"]
        self.since, self.since_time = {}, self.latest["time"]
        return context

    def context(self, focus):
        now, evidence = self.latest, {}
        now_s = now["seconds"]

        def add(prefix, name, value, digits):
            key = f"{prefix}.{name}"
            evidence[key] = rounded(value, digits)
            return key

        def series(values, digits):
            return [rounded(v, digits) for v in values]

        def change(values):
            return values[-1] - values[-2] if not math.isnan(values[-2]) else 0.0

        aggregate, affected = self.aggregate()
        city = now["city"]
        city_facts = self.city_facts(aggregate)
        city_ids = [add("c", "rain_mm_h", city["rain_mm"] * 6, 1),
                    add("c", "rain_hour_mm_h", self.city_rain.slow[0], 1),
                    add("c", "area_m2", city["flooded_m2"], 0),
                    add("c", "change_m2", change(self.city_recent[1]), 0),
                    add("c", "peak_m2", self.city_peak, 0)]
        facts = {"c": city_facts}
        regions = []
        for n, (code, item, types) in enumerate(focus, 1):
            if code == CITY:
                regions.append({"region_id": code, "prefix": "c", "detected": types, "ids": city_ids,
                                "region": None, "values": {}})
                continue
            i, p = self.index[code], f"r{n}"
            ids = [add(p, "area_m2", now["area"][i], 0), add(p, "change_m2", now["change"][i], 0),
                   add(p, "peak_m2", self.peak[i], 0), add(p, "depth_m", now["depth"][i], 2),
                   add(p, "depth_change_m", change(self.recent[2, :, i]), 2),
                   add(p, "rain_mm_h", now["rain"][i], 1), add(p, "rain_hour_mm_h", self.rain.slow[i], 1)]
            facts[p] = self.region_facts(i, types, city_facts)
            last = None
            if not math.isnan(self.sent_at[i]):
                last = {"min_ago": minutes_since(now_s, self.sent_at[i]), "area_m2": rounded(self.sent[0, i], 0),
                        "depth_m": rounded(self.sent[1, i], 2)}
            regions.append({
                "region_id": code, "prefix": p, "detected": types, "ids": ids, "region": item["region"],
                "values": {"flooded_m2": rounded(now["area"][i], 0), "change_m2": rounded(now["change"][i], 0),
                           "mean_depth_m": rounded(now["depth"][i]), "rain_mm_h": rounded(now["rain"][i], 1),
                           "peak_m2": rounded(self.peak[i], 0)},
                "payload": {"region_id": code, "detected": types, "values": {k: evidence[k] for k in ids},
                            "facts": [f"{p}.{name}" for name in facts[p]],
                            "insights": supported(facts[p], code),
                            "onset_min_ago": minutes_since(now_s, self.onset[i]),
                            "peak_min_ago": minutes_since(now_s, self.peak_at[i]),
                            "recent": {"rain_mm_h": series(self.recent[0, :, i], 1),
                                       "area_m2": series(self.recent[1, :, i], 0),
                                       "depth_m": series(self.recent[2, :, i], 2)},
                            "last_briefed": last}})
        scenario = self.scenario()
        directions = self.directions(city_facts, scenario)
        payload = {
            "time_kst": now["time"][:16].replace("T", " "),
            "city": {"values": {k: evidence[k] for k in city_ids}, "facts": [f"c.{name}" for name in city_facts],
                     "insights": supported(city_facts, CITY),
                     "peak_min_ago": minutes_since(now_s, self.city_peak_at),
                     "recent": {"rain_mm_h": series(self.city_recent[0], 1),
                                "area_m2": series(self.city_recent[1], 0)}},
            "aggregate": {"since_kst": self.since_time[11:16], "dongs_with_changes": affected,
                          "by_type": [{k: t[k] for k in ("type", "new", "ongoing", "active", "districts",
                                                         "area_change_m2")} for t in aggregate]},
            "regions": [r["payload"] for r in regions if r["region_id"] != CITY],
            "rain_scenario": {"id": scenario["id"], "text": scenario["text"]},
            "outlook_directions": directions,
            "previous": self.previous,
        }
        return {"time": now["time"], "interval": now["interval"], "payload": payload, "evidence": evidence,
                "facts": facts, "regions": {r["region_id"]: r for r in regions}, "city_ids": city_ids,
                "scenario": scenario, "directions": directions, "aggregate": aggregate, "affected": affected,
                "since": self.since_time}

    def remember(self, briefing):
        self.previous = {"overview": briefing["overview"]["title"],
                         "developments": [{k: d[k] for k in ("region_id", "insight_type", "title")}
                                          for d in briefing["developments"]],
                         "outlook": briefing["outlook"]["direction"]}


INSIGHT_TABLE = "\n".join(f"  {name}: {' + '.join(needs) or 'no other change'}"
                          + (", Seoul's extent neither expanding nor contracting" if name in FLAT else "")
                          + (" (overview only)" if name in CITY_ONLY else " (developments only)"
                             if name in REGION_ONLY else "") for name, needs in INSIGHTS.items())

SYSTEM = f"""You write the analysis panel of a flood control display for Seoul, driven by a hydraulic simulation
that reports every 10 minutes.

Input JSON:
- city: Seoul-wide values, facts and the last three intervals (oldest first). A value id ends in its unit (m2, m,
  mm_h); change = the last 10 minutes, hour = last hour average, peak = largest this event, depth = mean depth over
  the flooded cells of a dong.
- aggregate: every change the program detected since the previous briefing, by type. new = dongs where it was detected
  in this window, ongoing = of those, still holding now, active = dongs where it holds now. A dong can appear under
  several types, so counts do not add up to dongs_with_changes.
- regions: up to {MAX_FOCUS} representative dongs, each with detected types, values, facts, recent intervals,
  minutes since flood onset and since the event peak, and its values when last briefed (null if never).
- rain_scenario: one Seoul-wide rain assumption for the next {HORIZON_MIN} minutes, not a forecast for any dong.
- outlook_directions: the outlook directions the data allows, most supported first.
- previous: your previous briefing.

Facts are computed by the program from the data and are the only basis for any claim. A fact id is "<prefix>.<fact>".

Call submit_briefing with:
- overview: the message that best explains Seoul's situation now, from the city facts and the aggregate: areas moving
  differently, a pattern shared by many dongs, rain and flooding moving apart, a turn from growth to recovery. Never
  generalise one dong to Seoul. Use the insight "steady" only when nothing changed citywide.
- developments: 0 to {MAX_FOCUS} items, at most one per listed region, each saying something the overview and the
  previous briefing did not. Never give two developments the same insight_type: a pattern several regions share
  belongs in the overview. Leave a region out when it adds nothing new.
- outlook: a direction from outlook_directions for Seoul as a whole if the rain scenario happens. Use "uncertain" when
  evidence is thin or signals conflict. Falling rain does not mean flooding eases at once. The display shows the
  scenario: the outlook detail names the observation behind the direction, never the scenario itself. The outlook
  title states the expected direction, for example "Risk of continued flood growth", "Flood extent likely to hold",
  "Potential recovery if rain eases", "Outlook uncertain".

insight_type must come from the insights list of the item's scope (city for the overview, that region for a
development): the program lists there the types whose facts all hold. A fact not listed is false. Requirements:
{INSIGHT_TABLE}
evidence_ids: the fact and value ids the item rests on.

Writing: terse control room English.
- title: 3 to 8 words, finding first, no period. Do not restate the insight label shown beside it.
- detail: usually "". Only when a relation the title lacks matters, one sentence of at most 12 words. Never
  restate the title, the facts list or the values.
- The display shows place names, numbers, units, times, the rain scenario and state labels: never write them, in
  digits or words.
- Describe relations between observed values only. No causes (drainage, sewers, pumps, rivers, terrain), no
  "because" or "due to", no rankings (largest, deepest, most), no speed words (fast, rapid, slow), no advice, no
  filler, no exclamation marks. Mean depth is an average over the flooded part of a dong, which itself changes: write
  mean depth, never water level. Do not call a peak or an end before the facts show it. ASCII only.
Style examples, valid only when their facts hold: "Flood growth persists after rainfall eases", "Recovery remains
uneven across Seoul", "Mean depth rises as flood extent contracts", "Risk of continued flood growth",
"Outlook uncertain".
"""

ITEM = {"insight_type": {"type": "string", "enum": list(INSIGHTS)},
        "evidence_ids": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"}, "detail": {"type": "string"}}
TOOL = {"type": "function", "function": {
    "name": "submit_briefing", "description": "Submit the briefing for this interval.",
    "parameters": {"type": "object", "properties": {
        "overview": {"type": "object", "properties": ITEM, "required": list(ITEM)},
        "developments": {"type": "array", "items": {
            "type": "object", "properties": {"region_id": {"type": "string"}, **ITEM},
            "required": ["region_id", *ITEM]}},
        "outlook": {"type": "object", "properties": {
            "direction": {"type": "string", "enum": list(DIRECTIONS)},
            "evidence_ids": ITEM["evidence_ids"], "title": ITEM["title"], "detail": ITEM["detail"]},
            "required": ["direction", "evidence_ids", "title", "detail"]}},
        "required": ["overview", "developments", "outlook"]}}}

BANNED = re.compile(r"\b(overall|comprehensive|notably|worth noting|it appears|appears to|seems|monitor\w*|attention"
                    r"|caution|recommend\w*|should|in summary|drain\w*|sewer\w*|pump\w*|river\w*|inflow|outflow"
                    r"|overflow\w*|backflow|terrain|clog\w*|block(ed|age)|forecast\w*|simulat\w*|predict\w*"
                    r"|water level\w*|largest|biggest|widest|deepest|highest|worst|most|fast\w*|rapid\w*|quick\w*"
                    r"|sharp\w*|steep\w*|slow\w*|gradual\w*|because|due to|caus\w*|therefore|as a result"
                    r"|leads? to|result(s|ing)? in|driv\w*|drove|trigger\w*|fuel\w*|push\w*)\b", re.I)
NUMBER_WORDS = re.compile(r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty"
                          r"|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|half|percent"
                          r"|mm|cm|km|m2|meters?|millimet\w*|hectares?|minutes?|hours?)\b", re.I)
RAIN = r"(rain|rainfall|showers?)"
GROW_WORDS = r"(grow\w*|spread\w*|expand\w*|widen\w*|extend\w*|enlarg\w*)"
SHRINK_CORE = r"(reced\w*|recover\w*|shrink\w*|contract\w*|retreat\w*|subsid\w*)"
SHRINK_WORDS = r"(reced\w*|recover\w*|shrink\w*|contract\w*|retreat\w*|subsid\w*|fall\w*|drop\w*|declin\w*)"
# Wording that states a fact: allowed only when one of the listed facts holds in the item's scope.
CLAIMS = (
    (rf"\b{RAIN}\s+(\w+\s+)?(eas\w*|fall\w*|drop\w*|declin\w*|subsid\w*|weaken\w*|lighten\w*|stop\w*|end\w*"
     rf"|lessen\w*|taper\w*|pass\w*)|\b(lighter|easing|falling|declining|weaker|weakening|reduced|less)\s+{RAIN}"
     rf"|\bafter\s+(the\s+)?{RAIN}\b", ("rainfall_declining", "rain_light")),
    (rf"\b{RAIN}\s+(\w+\s+)?(ris\w*|intensif\w*|strengthen\w*|increas\w*|climb\w*|heavier|picks?\s+up)"
     rf"|\b(heavier|intensifying|rising|stronger|increasing)\s+{RAIN}", ("rainfall_rising",)),
    (rf"\b(heavy|intense|torrential|downpour)\b", ("heavy_rain",)),
    (rf"\b(no|without|little|light)\s+{RAIN}|\bdry\s+(spell|conditions?)", ("rain_light",)),
    (r"\b(deepen\w*|deeper)\b|\bdepths?\s+(\w+\s+)?(ris\w*|increas\w*|climb\w*|grow\w*)"
     r"|\b(rising|increasing|growing)\s+(mean\s+)?depth", ("mean_depth_rising",)),
    (r"\b(shallow\w*)\b|\bdepths?\s+(\w+\s+)?(fall\w*|drop\w*|declin\w*|decreas\w*|eas\w*)"
     r"|\b(falling|dropping|declining|lower)\s+(mean\s+)?depth", ("mean_depth_falling", "shallow_water")),
    # A change of extent needs the extent facts of the scope; growth or recovery in general may rest on dong counts.
    (rf"\b(extent|area)\s+(\w+\s+)?{GROW_WORDS}|{GROW_WORDS}\s+(\w+\s+)?(extent|area)\b",
     ("flood_area_expanding", "new_flooding", "regrowth")),
    (rf"\b(extent|area)\s+(\w+\s+)?{SHRINK_WORDS}|{SHRINK_WORDS}\s+(\w+\s+)?(extent|area)\b",
     ("flood_area_contracting", "flooding_cleared")),
    (rf"\b{GROW_WORDS}|\b(flooding|floods?)\s+(\w+\s+)?(ris\w*|increas\w*|climb\w*)",
     ("flood_area_expanding", "new_flooding", "regrowth", "widespread_new_flooding", "local_worsening",
      "dongs_worsening")),
    (rf"\b{SHRINK_CORE}|\b(flooding|floods?)\s+(\w+\s+)?(fall\w*|drop\w*|declin\w*|decreas\w*|eas\w*)",
     ("flood_area_contracting", "below_event_peak", "flooding_cleared", "regrowth", "dongs_receding")),
    (r"\bpeak\w*\b", ("below_event_peak", "at_event_peak")),
    (r"\bnew(ly)?\b|\bonset\b|\bbegin\w*|\bbegan\b|\bstart\w*", ("new_flooding", "widespread_new_flooding")),
    (r"\b(clear\w*|dried|gone)\b|\bflood\w*\s+(has\s+)?ended", ("flooding_cleared",)),
    (r"\b(again|resum\w*|renew\w*|re-?(grow|expand|spread|flood)\w*)\b", ("regrowth",)),
    (r"\b(persist\w*|linger\w*)\b", ("persistent_flooding", "flood_area_expanding", "local_worsening")),
    (r"\b(uneven\w*|mixed|coexist\w*|while\s+seoul|elsewhere|other\s+dongs?|some\s+dongs?)\b",
     ("local_worsening", "dongs_worsening")),
)
CITYWIDE = re.compile(r"\b(seoul|city\w*|citywide|across|widespread|elsewhere|many|several|uneven\w*|other dongs?)\b",
                      re.I)
CERTAIN = re.compile(r"\b(will|certain\w*|definitely|sure\w*|guarantee\w*)\b", re.I)
GROWS = re.compile(CLAIMS[8][0], re.I)
SHRINKS = re.compile(CLAIMS[9][0], re.I)
STOP = {"the", "a", "an", "of", "in", "on", "at", "as", "and", "but", "while", "after", "with", "is", "are", "its",
        "to", "from", "still", "keeps", "keep", "this", "here", "than", "for", "by", "it", "remains", "remain"}


def stems(text):
    return {w[:5] for w in re.findall(r"[a-z]+", text.lower()) if w not in STOP}


def unsupported(text, facts, scope):
    """First claim in the text that the scope's facts do not hold, or None."""
    for pattern, needs in CLAIMS:
        if re.search(pattern, text, re.I) and not any(n in facts for n in needs):
            return "unsupported claim: " + re.search(pattern, text, re.I).group(0).lower()
    if scope != CITY and CITYWIDE.search(text) and "local_worsening" not in facts:
        return "citywide wording in a development"
    return None


def wording(text):
    if not text.isascii() or re.search(r"\d", text) or NUMBER_WORDS.search(text):
        return "numbers, units or non-ASCII text"
    if BANNED.search(text):
        return "banned wording: " + BANNED.search(text).group(0).lower()
    return None


def check_title(title, label):
    words = title.split()
    if not 3 <= len(words) <= 8 or len(title) > 64:
        return "title length"
    if re.search(r"[.!?;:]$", title):
        return "title punctuation"
    if not stems(title) - stems(label) - {"flood", "water"}:
        return "title repeats the label"
    return wording(title)


def check_detail(detail, title):
    if not detail:
        return None
    if len(re.findall(r"[.!?](\s|$)", detail)) > 2 or len(detail.split()) > 16 or len(detail) > 110:
        return "detail length"
    if len(stems(detail) - stems(title)) < 2:
        return "detail repeats the title"
    return wording(detail)


def entry_ids(item, allowed):
    ids = item.get("evidence_ids") if isinstance(item, dict) else None
    if not isinstance(ids, list) or any(i not in allowed for i in ids):
        return None
    return ids


def check_insight(item, scope, facts, prefix, allowed):
    """Checked item fields or a rejection reason. The insight must rest on facts present in its scope."""
    if not isinstance(item, dict):
        return None, "not an object"
    insight = item.get("insight_type")
    if insight not in INSIGHTS:
        return None, "unknown insight"
    if (scope == CITY and insight in REGION_ONLY) or (scope != CITY and insight in CITY_ONLY):
        return None, "insight not valid for this scope"
    missing = [need for need in INSIGHTS[insight] if need not in facts]
    if missing:
        return None, f"{insight} lacks {missing[0]}"
    if insight in FLAT and ({"flood_area_expanding", "flood_area_contracting"} & set(facts)):
        return None, f"{insight} while Seoul's extent moves"
    ids = entry_ids(item, allowed)
    if ids is None:
        return None, "unknown evidence id"
    title, detail = str(item.get("title") or "").strip(), str(item.get("detail") or "").strip()
    reason = check_title(title, LABELS[insight]) or unsupported(title, facts, scope)
    if reason:
        return None, reason
    note = check_detail(detail, title) or (unsupported(detail, facts, scope) if detail else None)
    needed = [f"{prefix}.{need}" for need in INSIGHTS[insight]]
    return {"insight_type": insight, "title": title, "detail": "" if note else detail,
            "evidence_ids": list(dict.fromkeys(needed + ids)), "detail_dropped": note}, None


def check_outlook(item, directions, facts, allowed):
    if not isinstance(item, dict):
        return None, "outlook not an object"
    direction = item.get("direction")
    if direction not in directions:
        return None, "outlook direction not supported by the data"
    ids = entry_ids(item, allowed)
    if ids is None:
        return None, "unknown evidence id"
    title, detail = str(item.get("title") or "").strip(), str(item.get("detail") or "").strip()
    words = title.split()
    if not 2 <= len(words) <= 8 or len(title) > 64 or re.search(r"[.!?;:]$", title):
        return None, "outlook title form"
    reason = wording(title) or (CERTAIN.search(title) and "certain wording")
    if not reason and direction in ("increase", "hold") and SHRINKS.search(title):
        reason = "outlook title contradicts its direction"
    if not reason and direction in ("ease", "hold") and GROWS.search(title):
        reason = "outlook title contradicts its direction"
    if not reason and direction == "uncertain" and (GROWS.search(title) or SHRINKS.search(title)) \
            and not re.search(r"\b(uncertain\w*|unclear|mixed)\b", title, re.I):
        reason = "uncertain outlook states a direction"
    if reason:
        return None, reason
    note = check_detail(detail, title) or (wording(detail) or (CERTAIN.search(detail) and "certain wording")
                                           if detail else None)
    return {"direction": direction, "title": title, "detail": "" if note else detail, "evidence_ids": ids,
            "detail_dropped": note or None}, None


def supported(facts, scope):
    """Insight types whose facts all hold in the scope, most specific first."""
    out = []
    for name, needs in INSIGHTS.items():
        if (scope == CITY and name in REGION_ONLY) or (scope != CITY and name in CITY_ONLY):
            continue
        if name in FLAT and ({"flood_area_expanding", "flood_area_contracting"} & set(facts)):
            continue
        if all(need in facts for need in needs):
            out.append(name)
    return out


def choose_insight(facts, scope, avoid=()):
    return next((name for name in supported(facts, scope) if name not in avoid), None)


def program_item(insight, prefix):
    title = TEMPLATES[insight]
    return {"insight_type": insight, "title": title, "detail": "", "source": "program",
            "evidence_ids": [f"{prefix}.{need}" for need in INSIGHTS[insight]]}


def program_overview(context):
    insight = choose_insight(context["facts"]["c"], CITY)
    item = program_item(insight, "c")
    item["title"] = {"flood_growth": "Flood extent expands across Seoul",
                     "flood_receding": "Flood extent contracts across Seoul",
                     "deepening": "Mean depth rises across Seoul",
                     "recovery_from_peak": "Flood extent falls from its event peak"}.get(insight, item["title"])
    return item


def program_outlook(context):
    direction = context["directions"][0]
    detail = "Too few intervals to judge the trend" if context["directions"] == ["uncertain"] else ""
    return {"direction": direction, "title": OUTLOOK_TEMPLATES[direction] if direction != "ease"
            or context["scenario"]["kind"] in ("ease", "none") else "Flood extent likely to ease",
            "detail": detail, "evidence_ids": [f"c.{name}" for name in context["facts"]["c"]][:4],
            "source": "program"}


def compose(reply, context):
    """Checked briefing from a Solar reply (None: no reply). Failing parts are rebuilt by the program."""
    dropped = []
    reply = reply if isinstance(reply, dict) else {}
    allowed = set(context["evidence"]) | {f"{p}.{name}" for p, facts in context["facts"].items() for name in facts}
    overview = None
    if "overview" in reply:
        overview, reason = check_insight(reply["overview"], CITY, context["facts"]["c"], "c", allowed)
        if reason:
            dropped.append("overview: " + reason)
    if overview is None:
        overview = program_overview(context)
    else:
        overview["source"] = "llm"
    developments, used, titles = [], {overview["insight_type"]}, [stems(overview["title"])]
    previous = {(d["region_id"], d["insight_type"]) for d in (context["payload"]["previous"] or {}).get(
        "developments", [])}
    failed = []
    items = reply.get("developments") if isinstance(reply.get("developments"), list) else []
    seen = set()
    for raw in items:
        region = raw.get("region_id") if isinstance(raw, dict) else None
        info = context["regions"].get(region)
        if info is None or region == CITY or region in seen:
            dropped.append("development: unknown or repeated region")
            continue
        seen.add(region)
        item, reason = check_insight(raw, region, context["facts"][info["prefix"]], info["prefix"], allowed)
        if reason is None and item["insight_type"] in used:
            item, reason = None, "same insight as another item"
        if reason is None and (region, item["insight_type"]) in previous:
            item, reason = None, "already reported for this region"
        if reason is None and any(len(stems(item["title"]) & t) >= 0.7 * len(stems(item["title"])) for t in titles):
            item, reason = None, "title repeats another item"
        if reason:
            dropped.append("development: " + reason)
            if not reason.startswith(("same insight", "already reported", "title repeats")):
                failed.append(region)
            continue
        item["source"] = "llm"
        developments.append({"region_id": region, **item})
        used.add(item["insight_type"])
        titles.append(stems(item["title"]))
    if not reply:
        failed = [code for code in context["regions"] if code != CITY]
    for region in failed:
        if len(developments) >= MAX_FOCUS:
            break
        info = context["regions"][region]
        insight = choose_insight(context["facts"][info["prefix"]], region, avoid=used)
        if insight is None or (region, insight) in previous:
            continue
        developments.append({"region_id": region, **program_item(insight, info["prefix"])})
        used.add(insight)
    outlook = None
    if "outlook" in reply:
        outlook, reason = check_outlook(reply["outlook"], context["directions"], context["facts"]["c"], allowed)
        if reason:
            dropped.append("outlook: " + reason)
    if outlook is None:
        outlook = program_outlook(context)
    else:
        outlook["source"] = "llm"
    details = []
    for part in [overview, outlook, *developments]:
        if part.get("detail") and any(len(stems(part["detail"]) & d) >= 0.6 * len(stems(part["detail"]))
                                      for d in details):
            part["detail"], part["detail_dropped"] = "", "detail repeats another item"
        if part.get("detail"):
            details.append(stems(part["detail"]))
        if part.get("detail_dropped"):
            dropped.append("detail: " + part["detail_dropped"])
        part.pop("detail_dropped", None)
    return {"overview": overview, "developments": developments, "outlook": outlook}, dropped


def display(briefing, context):
    """Attach program-owned names, values, the scenario and the outlook's validity to a checked briefing."""
    for item in briefing["developments"]:
        info = context["regions"][item["region_id"]]
        item["region"] = info["region"]
        item["values"] = info["values"]
    when = datetime.fromisoformat(context["time"])
    briefing["outlook"].update({"assumption": context["scenario"]["text"], "scenario": context["scenario"]["kind"],
                                "rain_mm_h": context["scenario"]["rain_mm_h"], "horizon_min": HORIZON_MIN,
                                "basis": "trend", "directions": context["directions"],
                                "valid_until": (when + timedelta(minutes=HORIZON_MIN)).isoformat()})
    briefing["aggregate"] = {"since": context["since"], "dongs": context["affected"],
                             "by_type": [{k: t[k] for k in ("type", "new", "ongoing", "active", "districts",
                                                            "top_districts", "representative", "area_change_m2")}
                                         for t in context["aggregate"]]}
    briefing["facts"] = context["facts"]
    return briefing


class SolarError(RuntimeError):
    pass


def solar_configured():
    return bool(os.getenv("UPSTAGE_API_KEY", "").strip())


def ask_solar(payload, timeout=TIMEOUT_S):
    """One Solar request; returns (reply arguments, usage). Raises SolarError on any failure."""
    body = {"model": os.getenv("UPSTAGE_MODEL", "solar-mini4"), "temperature": 0.1, "max_tokens": 700,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
            "tools": [TOOL], "tool_choice": {"type": "function", "function": {"name": "submit_briefing"}}}
    request = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode("utf-8"), headers={
        "Authorization": "Bearer " + os.getenv("UPSTAGE_API_KEY", "").strip(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SolarError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise SolarError(type(exc).__name__) from exc
    try:
        call = data["choices"][0]["message"]["tool_calls"][0]
        return json.loads(call["function"]["arguments"] or "{}"), data.get("usage") or {}
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise SolarError("no structured reply") from exc


def payload_bytes(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def analyse(monitor, context, ask=ask_solar):
    """Briefing record for a taken context; ask=None builds it from the program alone. Never raises on Solar errors."""
    began = time.perf_counter()
    record = {"kind": "analysis", "time": context["time"], "interval": context["interval"],
              "regions_sent": [code for code in context["regions"] if code != CITY],
              "detected": {code: info["detected"] for code, info in context["regions"].items()},
              "request_bytes": payload_bytes(context["payload"]),
              "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    reply, extra = None, {"status": "program"}
    if ask is not None:
        try:
            reply, usage = ask(context["payload"])
            extra = {"status": "ok", "usage": usage, "reply": reply}
        except SolarError as exc:
            extra = {"status": "failed", "error": str(exc)}
    briefing, dropped = compose(reply, context)
    monitor.remember(briefing)
    parts = [briefing["overview"], briefing["outlook"], *briefing["developments"]]
    sources = {part["source"] for part in parts}
    source = "llm" if sources == {"llm"} else "program" if sources == {"program"} else "mixed"
    return {**record, **extra, "source": source, **display(briefing, context), "dropped": dropped,
            "latency_s": rounded(time.perf_counter() - began, 2)}


def read_regions(directory):
    return json.loads((directory / "analysis-regions.json").read_text(encoding="utf-8"))["regions"]


def detection_record(summary, detections):
    return {"kind": "detections", "time": summary["time"], "interval": summary["interval"],
            "detections": [{k: v for k, v in d.items() if k != "score"} for d in detections]}


class LiveBriefing:
    """Follows analysis.ndjson of a live run in a thread and builds at most one briefing at a time in another.

    The simulation never waits for either thread. Changes that arrive while a request runs or during the wall-clock
    gap wait in the monitor and go out together with the newest state in the next request. Without an API key the
    briefings are built by the program alone.
    """

    def __init__(self, directory, config=DetectConfig()):
        self.directory = directory
        self.config = config
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.finished = threading.Event()
        self.monitor = None
        self.output = None
        self.threads = []

    def start(self, done):
        self.done = done
        self.threads = [threading.Thread(target=self.follow, name="briefing-follow", daemon=True),
                        threading.Thread(target=self.respond, name="briefing-solar", daemon=True)]
        for thread in self.threads:
            thread.start()

    def write(self, record):
        with self.lock:
            self.output.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.output.flush()

    def follow(self):
        source = self.directory / "analysis.ndjson"
        try:
            while not (source.is_file() and (self.directory / "analysis-regions.json").is_file()):
                if self.done():
                    return
                time.sleep(0.5)
            monitor = SituationMonitor(read_regions(self.directory), self.config)
            self.output = (self.directory / "briefing.ndjson").open("a", encoding="utf-8")
            self.monitor = monitor
            buffer = ""
            with source.open(encoding="utf-8") as stream:
                while True:
                    line = stream.readline()
                    if line:
                        buffer += line
                        if not buffer.endswith("\n"):
                            continue
                        summary, buffer = json.loads(buffer), ""
                        with self.lock:
                            detections = self.monitor.add(summary)
                        if detections:
                            self.write(detection_record(summary, detections))
                            self.wake.set()
                    elif self.done():
                        break
                    else:
                        time.sleep(0.5)
        finally:
            self.finished.set()
            self.wake.set()

    def respond(self):
        ask = ask_solar if solar_configured() else None
        gap_s = MIN_GAP_S if ask else 0.0
        last = -gap_s
        while True:
            self.wake.wait()
            self.wake.clear()
            gap = gap_s - (time.monotonic() - last)
            if gap > 0:
                self.finished.wait(gap)
            if self.monitor is None:
                if self.finished.is_set():
                    return
                continue
            with self.lock:
                context = self.monitor.take() if self.monitor.dirty else None
            if context is not None:
                last = time.monotonic()
                self.write(analyse(self.monitor, context, ask))
            if self.finished.is_set():
                with self.lock:
                    pending = self.monitor.dirty
                if not pending:
                    return
                self.wake.set()

    def close(self, timeout=TIMEOUT_S + 5):
        for thread in self.threads:
            thread.join(timeout)
        if self.output is not None:
            self.output.close()


def replay(directory, ask=None, config=DetectConfig(), diverse=True, send=None, observe=None):
    """Run the same monitor over a finished run's summaries in order.

    ask=None builds every briefing from the program; send(context) -> bool limits Solar requests to chosen intervals.
    observe(monitor, summary) runs after each interval is folded in, before a briefing is taken (evaluation only).
    Returns (records, timings, monitor): briefing records and per-interval monitor seconds.
    """
    monitor = SituationMonitor(read_regions(directory), config, diverse)
    records, timings = [], []
    with (directory / "analysis.ndjson").open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            summary = json.loads(line)
            began = time.perf_counter()
            detections = monitor.add(summary)
            context = monitor.take() if monitor.dirty else None
            timings.append(time.perf_counter() - began)
            if observe is not None:
                observe(monitor, summary)
            if detections:
                records.append(detection_record(summary, detections))
            if context is None:
                continue
            use = ask if ask is not None and (send is None or send(context)) else None
            record = analyse(monitor, context, use)
            record["context"] = context["payload"] if use is not None else None
            records.append(record)
    return records, timings, monitor


def read_briefing(directory, until=None, shown=6):
    """Latest briefing, the latest attempt and recent detected changes up to a time."""
    path = directory / "briefing.ndjson"
    result = {"configured": solar_configured(), "briefing": None, "attempt": None, "events": []}
    if not path.is_file():
        return result
    limit = datetime.fromisoformat(until) if until else None
    events, latest = [], None
    with path.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            record = json.loads(line)
            if limit is not None and datetime.fromisoformat(record["time"]) > limit:
                continue
            if record["kind"] == "detections":
                events.extend(record["detections"])
            elif record["kind"] == "analysis" and "overview" in record:
                if latest is None or record["time"] >= latest["time"]:
                    latest = record
    if latest is not None:
        result["attempt"] = {k: latest.get(k) for k in ("time", "status", "source", "created_utc")}
        outlook = dict(latest["outlook"])
        outlook["time"] = latest["time"]
        if limit is not None:
            outlook["expired"] = limit > datetime.fromisoformat(outlook["valid_until"])
        result["briefing"] = {"time": latest["time"], "interval": latest["interval"], "source": latest["source"],
                              "overview": latest["overview"], "developments": latest["developments"],
                              "aggregate": latest["aggregate"], "outlook": outlook}
    # Recent changes: one entry per interval and type; repeats of a type in back-to-back intervals merge in the UI.
    groups = list(dict.fromkeys((e["time"], e["type"]) for e in events))[-shown * 2:]
    keep = set(groups)
    result["events"] = [e for e in events if (e["time"], e["type"]) in keep]
    result["event_count"] = len(events)
    return result
