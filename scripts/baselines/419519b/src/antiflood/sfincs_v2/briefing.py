"""Autonomous situation briefing on top of the per-interval dong summaries that stream_analysis writes.

The briefing never touches the engine: it reads analysis.ndjson as the run appends it, keeps fixed-size state per dong,
detects state changes, and asks Solar to interpret only when a change was detected. The program computes every fact
(rain falling, extent growing, below the event peak, ...) from the simulated values. Solar gets the ranked dongs'
details up front. If the city comparison names another dong, Solar may inspect that dong before submitting
structured decisions: which insight describes Seoul, one complementary local finding, the outlook direction
and the evidence ids behind each. Solar writes no text: titles, region names, numbers, units, times, the rain
scenario and state colours come from the program. A reply that breaks the tool schema is discarded as a whole; a
decision whose insight lacks its facts or cites evidence outside its scope is replaced by a program decision built
from the same facts. One briefing makes at most MAX_TOOL_ROUNDS + 1 Solar requests.

Decaying window: S = (1 - a) S + a x per stream record (10 minutes). When records are dt seconds apart the weight is
1 - (1 - a)^(dt / 600), so the half-life stays fixed in simulated time. Fast a = 0.5 (half-life 10 min), slow a = 0.1
(about 66 min); trend = fast - slow, a summary of the recent direction rather than a rate. Current values, the last
three intervals, the event onset and peak are kept beside the averages, so smoothing never hides the latest state.

Each briefing starts with at most MAX_FOCUS candidates. The first is the highest-scoring change; remaining slots
prefer, at similar scores, a different change type, another district, and dongs whose state moved since they were
last briefed. Every change detected since the previous briefing is also sent as a compact per-type aggregate.

The 30-minute outlook is conditional on one Seoul-wide rain scenario (held or trend extended, never negative, at most
1.5 times the present rate). No future state is simulated: the outlook is a direction (increase, hold, ease or
uncertain) chosen from the directions the observed trends allow, valid for 30 simulated minutes.
"""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request

import numpy as np

log = logging.getLogger(__name__)

REFERENCE_S = 600.0
FAST_ALPHA = 0.5
SLOW_ALPHA = 0.1
HORIZON_MIN = 30
MAX_FOCUS = 3
RECENT = 3  # intervals of rain, area and depth kept per dong
CANDIDATE_TTL_S = 1800.0  # a change left out of a full request waits at most 30 simulated minutes for the next one
MIN_GAP_S = 20.0  # wall-clock seconds between Solar requests, whatever the replay speed
TIMEOUT_S = 30.0  # one Solar request
MAX_TOOL_ROUNDS = 1  # at most one additional dong, then submission is forced
AGENT_BUDGET_S = 60.0  # wall-clock limit for all requests of one briefing
ENDPOINT = "https://api.upstage.ai/v1/chat/completions"
CITY = "seoul"
NEW_WINDOW_S = 1800.0  # flooding counts as new for 30 simulated minutes after its onset
PERSIST_S = 3600.0
SAME_TYPE = 0.6  # score factor for a later slot whose main change type is already in the request
SAME_DISTRICT = 0.85
STALE = 0.5  # factor for a dong briefed before whose area and depth have hardly moved since
CITY_SHIFT_M2 = 100_000.0  # distinguish the observed 10-minute change from the smoothed outlook signal
WIDESPREAD = 10  # dongs with new flooding since the last briefing
UNEVEN = 3  # dongs growing or deepening (or receding) now that count as a Seoul-wide pattern


@dataclass(frozen=True)
class DetectConfig:
    """Screening thresholds, set before looking at the comparison results; not calibrated warning levels."""

    flooded_m2: float = 20_000.0  # a dong counts as flooded from 2 ha
    new_pixels_m2: float = 20_000.0  # area newly wet in one interval, matching the spatial standing query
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
LABELS = {"regrowth": "재확대", "growth_after_rain_decline": "강우 감소 후 확대", "local_worsening": "국지적 악화",
          "uneven_recovery": "고르지 않은 회복", "mixed_local_changes": "확대와 축소 혼재",
          "scattered_worsening": "국지적 악화", "depth_rising_as_extent_contracts": "면적 축소, 수심 증가",
          "widespread_new_flooding": "신규 침수", "new_flooding": "신규 침수", "extent_and_depth_rising": "면적과 수심 증가",
          "growth_with_rain": "강우와 함께 확대", "flood_growth": "침수 확대", "deepening": "수심 증가",
          "recovery_from_peak": "정점 이후 감소", "flood_receding": "침수 축소", "persistent_flooding": "침수 지속",
          "flooding_cleared": "침수 해소", "steady": "변화 없음", "increase": "확대 예상", "hold": "유지 예상",
          "ease": "축소 예상", "uncertain": "방향 불확실"}
# Program messages used when a reply item fails its checks or no reply came.
TEMPLATES = {"regrowth": "축소 이후 침수 다시 확대",
             "growth_after_rain_decline": "강우 약화 뒤에도 침수 확대 지속",
             "local_worsening": "서울 전체는 줄지만 이 동은 면적 또는 수심 증가",
             "uneven_recovery": "서울 침수 면적 감소, 일부 동은 악화",
             "mixed_local_changes": "확대와 축소가 동시에 나타남",
             "scattered_worsening": "서울 면적 변화는 작지만 일부 동은 악화",
             "depth_rising_as_extent_contracts": "면적은 줄고 평균 수심은 상승",
             "widespread_new_flooding": "여러 동에서 신규 침수 발생",
             "new_flooding": "최근 30분 내 침수 기준 도달",
             "extent_and_depth_rising": "침수 면적과 수심 함께 증가",
             "growth_with_rain": "강우 강화와 함께 침수 확대",
             "flood_growth": "침수 면적 계속 확대",
             "deepening": "평균 수심 계속 상승",
             "recovery_from_peak": "사건 정점 이후 면적 감소",
             "flood_receding": "침수 면적 계속 감소",
             "persistent_flooding": "약한 비에도 침수 지속",
             "flooding_cleared": "침수 면적이 해소 기준 아래로 감소",
             "steady": "서울 전체 큰 변화 없음"}
DIRECTIONS = ("increase", "hold", "ease", "uncertain")
OUTLOOK_TEMPLATES = {"increase": "침수 면적 증가 가능성", "hold": "침수 면적 유지 가능성",
                     "ease": "강우 약화 시 회복 가능성", "uncertain": "전망 판단 어려움"}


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
                       "new": np.asarray(r["new_m2"], dtype=np.float64),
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
        growing = (self.area.trend >= c.growth_m2) & (now["change"] > 0)
        deeper = (self.depth.trend >= c.depth_m) & (now["depth"] > self.recent[2, -2])
        return growing | (deeper & (now["area"] >= c.flooded_m2))

    def city_facts(self, aggregate):
        c, now = self.config, self.latest
        facts = {}

        def put(name, current, compare, unit, basis):
            facts[name] = {"current": rounded(current), "compare": rounded(compare), "unit": unit, "basis": basis}

        rain, slow, trend = now["city"]["rain_mm"] * 6, self.city_rain.slow[0], self.city_rain.trend[0]
        self.rain_facts(put, rain, slow, trend, self.city_rain.fast[0], self.city_recent[0, -2])
        area, before = now["city"]["flooded_m2"], self.city_recent[1, -2]
        change = area - before if not math.isnan(before) else 0.0
        if change >= CITY_SHIFT_M2:
            put("flood_area_expanding", area, before, "m2", "now vs 10 min earlier")
        if change <= -CITY_SHIFT_M2:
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
        receding = int((self.episodes["receding"].active & (now["change"] < 0)).sum())
        if receding >= UNEVEN:
            put("dongs_receding", receding, UNEVEN, "dongs", "dongs receding now")
        return facts

    def rain_facts(self, put, rain, slow, trend, fast, before):
        """The averages give the recent direction; the last interval and the current level must agree with it."""
        c = self.config
        before = rain if math.isnan(before) else before
        if slow >= c.rain_min_mm_h and trend <= -c.rain_drop * slow and rain <= before and rain < slow:
            put("rainfall_declining", rain, slow, "mm/h", "now vs slow exponential average")
        if fast >= c.rain_min_mm_h and trend >= max(c.rain_min_mm_h, c.rain_drop * slow) and rain >= before \
                and rain > slow:
            put("rainfall_rising", rain, slow, "mm/h", "now vs slow exponential average")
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
        if "regrowth" in types and change > 0:
            put("regrowth", area, area - change, "m2", "growth after a recession in this event")
        if "cleared" in types and area < c.dry_m2:
            put("flooding_cleared", area, c.dry_m2, "m2", "below the dry threshold for three intervals")
        if "flood_area_contracting" in city:
            if "flood_area_expanding" in facts:
                put("local_worsening", area, area - change, "m2", "dong grows while Seoul's extent contracts")
            elif "mean_depth_rising" in facts:
                put("local_worsening", depth, before, "m", "dong mean depth rises while Seoul's extent contracts")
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
                    "text": f"향후 {HORIZON_MIN}분 무강우"}
        if self.event_intervals < 3 or abs(projected - now) < max(2.0, 0.2 * now):
            return {"id": "S1", "kind": "hold", "rain_mm_h": rounded(now, 1),
                    "text": f"강우 {now:.0f} mm/h 유지"}
        kind = "rise" if projected > now else "ease"
        verb = "강화" if kind == "rise" else "약화"
        return {"id": "S1", "kind": kind, "rain_mm_h": rounded(projected, 1),
                "text": f"현재 추세대로 강우 {projected:.0f} mm/h까지 {verb}"}

    def directions(self, scenario):
        """Outlook directions the observed Seoul-wide trends allow under the scenario, most supported first.

        A direction is put first only when Seoul's extent already moves that way (or rain rises onto growing
        flooding). Without a clear extent trend the evidence is thin and "uncertain" comes first.
        """
        if self.event_intervals < 3:
            return ["uncertain"]
        # Keep the original trend test for the outlook, even at a turning point in the overview.
        delta = self.city_recent[1, -1] - self.city_recent[1, -2]
        up = self.city_area.trend[0] >= CITY_SHIFT_M2 and delta > 0
        down = self.city_area.trend[0] <= -CITY_SHIFT_M2 and delta < 0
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

    def example(self):
        """One current observation from all dongs, independent of candidate ranking or a model reply."""
        now = self.latest
        fresh = np.flatnonzero(self.onset == now["seconds"])
        if len(fresh) >= WIDESPREAD:
            i = fresh[np.argmax(now["change"][fresh])]
            kind = "largest_gain_among_onsets"
        else:
            i = int(np.argmax(now["new"]))
            if now["new"][i] < self.config.new_pixels_m2:
                return None
            kind = "largest_new_area"
        return {"kind": kind, "region_id": self.items[i]["code"], "change_m2": float(now["change"][i]),
                "new_m2": float(now["new"][i])}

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
                    add("c", "rain_slow_mm_h", self.city_rain.slow[0], 1),
                    add("c", "area_m2", city["flooded_m2"], 0),
                    add("c", "change_m2", change(self.city_recent[1]), 0),
                    add("c", "new_m2", city["new_m2"], 0), add("c", "receded_m2", city["receded_m2"], 0),
                    add("c", "peak_m2", self.city_peak, 0)]
        facts = {"c": city_facts}
        example = self.example()
        lookup = None
        if example and all(code != example["region_id"] for code, _, _ in focus):
            # Freeze the extra observation now. Do not consume a future slot or advance the ranking history.
            lookup = example["region_id"]
            focus = [*focus, (lookup, {"region": self.items[self.index[lookup]]}, [])]
        regions = []
        for n, (code, item, types) in enumerate(focus, 1):
            if code == CITY:
                regions.append({"region_id": code, "prefix": "c", "detected": types, "ids": city_ids,
                                "region": None, "values": {}})
                continue
            i, p = self.index[code], f"r{n}"
            ids = [add(p, "area_m2", now["area"][i], 0), add(p, "change_m2", now["change"][i], 0),
                   add(p, "new_m2", now["new"][i], 0), add(p, "peak_m2", self.peak[i], 0),
                   add(p, "depth_m", now["depth"][i], 2),
                   add(p, "depth_change_m", change(self.recent[2, :, i]), 2),
                   add(p, "rain_mm_h", now["rain"][i], 1), add(p, "rain_slow_mm_h", self.rain.slow[i], 1)]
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
        directions = self.directions(scenario)
        payload = {
            "time_kst": now["time"][:16].replace("T", " "),
            "city": {"values": {k: evidence[k] for k in city_ids}, "facts": [f"c.{name}" for name in city_facts],
                     "insights": supported(city_facts, CITY),
                     "peak_min_ago": minutes_since(now_s, self.city_peak_at),
                     "recent": {"rain_mm_h": series(self.city_recent[0], 1),
                                "area_m2": series(self.city_recent[1], 0)}},
            "aggregate": {"since_kst": self.since_time[11:16], "dongs_with_changes": affected, "example": example,
                          "by_type": [{k: t[k] for k in ("type", "new", "ongoing", "active", "districts",
                                                         "area_change_m2")} for t in aggregate]},
            "candidates": [{**r["payload"], "district": r["region"]["district"]}
                           for r in regions if r["region_id"] not in (CITY, lookup)],
            "rain_scenario": {"id": scenario["id"], "text": scenario["text"]},
            "outlook_directions": directions,
            "previous": self.previous,
        }
        # The same snapshot feeds the initial candidates, optional lookup, and decision checks.
        details = {r["region_id"]: r["payload"] for r in regions if r["region_id"] != CITY}
        if lookup:
            # This observation was chosen by the current fields, independently of the detection queue.
            details[lookup].pop("detected")
        return {"time": now["time"], "interval": now["interval"], "payload": payload, "details": details,
                "lookup": lookup,
                "evidence": evidence,
                "facts": facts, "regions": {r["region_id"]: r for r in regions}, "city_ids": city_ids,
                "scenario": scenario, "directions": directions, "aggregate": aggregate, "affected": affected,
                "example_region": self.items[self.index[example["region_id"]]] if example else None,
                "since": self.since_time}

    def remember(self, briefing):
        self.previous = {"overview": briefing["overview"]["title"],
                         "developments": [{k: d[k] for k in ("region_id", "insight_type", "title")}
                                          for d in briefing["developments"]],
                         "outlook": briefing["outlook"]["direction"]}


SYSTEM = f"""Select what to highlight in a Seoul flood simulation updated every 10 minutes.
The program computes facts, writes all text and numbers, and already displays the city change and aggregate.example.
Use submit_briefing to make three decisions. No causal, safety or real-world risk claims.

- overview: choose from city.insights. Describe simultaneous onsets, opposing changes, or the relation between
  rainfall and flooding when supported. Never generalise one dong to Seoul.
- developments: the panel shows ONE local finding. Choose one candidate's region_id and one of its insights
  that adds to the overview and the fixed example. Prefer a countertrend, a depth/area contrast, or continuing
  growth as rain falls. Do not repeat the overview type or the same dong/type from previous. Use [] if none adds.
- outlook: choose a Seoul direction from outlook_directions (most supported first), conditional on rain_scenario
  for {HORIZON_MIN} minutes. If signals conflict, use uncertain. This is not a forecast.

city and candidates list the facts and values you can cite. Use only exact evidence_ids from the same scope
(c.* for Seoul, the candidate's rN.* for a local finding). Cite the decisive facts, not every value.
change_m2 = net change since the last interval. new_m2 = previously dry area now flooded, even in an already
flooded dong. new_flooding means a recent crossing of the area threshold. rain_slow = slow exponential mean.
aggregate.by_type counts detections since the last briefing. Its example can be outside the candidate list.

The candidates already include recent history (oldest first), rainfall, mean depth, onset and peak.
If aggregate.example is outside the candidates, inspect_regions can reveal its history and supported insights.
Look it up only if that history could change the finding. You may report that extra dong only after a lookup.
Otherwise submit directly. You have one lookup at most, on the same snapshot.
"""


ITEM = {"insight_type": {"type": "string", "enum": list(INSIGHTS)},
        "evidence_ids": {"type": "array", "items": {"type": "string"}}}
SUBMIT = {"type": "function", "function": {
    "name": "submit_briefing", "description": "Submit the decisions for this interval.",
    "parameters": {"type": "object", "properties": {
        "overview": {"type": "object", "properties": ITEM, "required": list(ITEM)},
        "developments": {"type": "array", "maxItems": 1, "items": {
            "type": "object", "properties": {"region_id": {"type": "string"}, **ITEM},
            "required": ["region_id", *ITEM]}},
        "outlook": {"type": "object", "properties": {
            "direction": {"type": "string", "enum": list(DIRECTIONS)}, "evidence_ids": ITEM["evidence_ids"]},
            "required": ["direction", "evidence_ids"]}},
        "required": ["overview", "developments", "outlook"]}}}
INSPECT = {"type": "function", "function": {
    "name": "inspect_regions", "description": "Read the additional comparison dong at this time, only if outside candidates.",
    "parameters": {"type": "object", "properties": {
        "region_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 1}},
        "required": ["region_ids"]}}}

# The wording checks below score stored free-text replies of earlier versions (scripts/briefing-quality.py).
# Live replies carry no text since Solar returns structured decisions only.
BANNED = re.compile(r"(전반적|종합적|주목|눈에 띄|보인다|보입니다|것으로 보|모니터|주의|경계|권고|권장|해야|요약하면"
                    r"|배수|하수|펌프|빗물받이|하천|강물|유입|유출|범람|역류|지형|막힘|막혀|예보|예측|시뮬레이션|수위"
                    r"|가장|최대|최고|최악|최다|빠르게|빠른|급격|급속|급증|급감|급등|가파|서서히|천천히|완만|점진"
                    r"|때문|인해|원인|탓|따라서|결과적으로|그 결과|초래|유발|촉발|야기|일으|있어\s|므로|크게|대폭|큰 폭)")
# Digits, Latin letters, units and symbols fail as one: only Hangul, spaces, commas and full stops are written.
NOT_HANGUL = re.compile(r"[^가-힣\s,.]")
NUMBER_WORDS = re.compile(r"(한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|스무|수십|수백|수천)\s?(개|곳|군데|시간|분|배|동)"
                          r"|퍼센트|미터|밀리미터|센티미터|시간당|분간|절반")
W = r"(?<![가-힣])"  # a word starts here: 비 in 대비 or 준비 is not rain
RAIN = rf"{W}(비|강우|강수|빗줄기)"
NEXT = r"[가-힣]*\s?([가-힣]+\s){0,2}"  # the rest of a word and up to two words before the verb
GROW_WORDS = r"(확대|확산|번지|번져|번졌|악화|넓어지)"
SHRINK_WORDS = r"(축소|회복|물러|빠지|빠졌|빠져|완화)"
# Wording that states a fact: allowed only when one of the listed facts holds in the item's scope.
CLAIMS = (
    (rf"{RAIN}{NEXT}(약해|약화|줄|감소|잦아|그치|그친|그쳤|멎|소강)|(약해진|줄어든|감소한|잦아든|그친)\s?{RAIN}",
     ("rainfall_declining", "rain_light")),
    (rf"{RAIN}{NEXT}(강해|강화|거세|굵어|늘|증가)|(강해진|거세진|늘어난|증가한)\s?{RAIN}", ("rainfall_rising",)),
    (r"(강한\s?비|폭우|호우|많은\s?비|큰\s?비)", ("heavy_rain",)),
    (r"(약한\s?비|비\s?없|비가\s?거의|강우가\s?거의|강우\s?없|무강우|소강)", ("rain_light",)),
    (rf"(깊어|수심{NEXT}(증가|상승|늘|커지|커져|깊어|높아))", ("mean_depth_rising",)),
    (rf"(얕아|얕은|수심{NEXT}(감소|하강|줄|낮아|얕아))", ("mean_depth_falling", "shallow_water")),
    # A change of extent needs the extent facts of the scope; growth or recovery in general may rest on dong counts.
    (rf"(면적|범위|구역){NEXT}(확대|증가|늘|넓어|커지|커져)", ("flood_area_expanding", "new_flooding", "regrowth")),
    (rf"(면적|범위|구역){NEXT}(축소|감소|줄|좁아|작아)", ("flood_area_contracting", "flooding_cleared")),
    (GROW_WORDS, ("flood_area_expanding", "new_flooding", "regrowth", "widespread_new_flooding", "local_worsening",
                  "dongs_worsening")),
    (SHRINK_WORDS, ("flood_area_contracting", "below_event_peak", "flooding_cleared", "regrowth", "dongs_receding")),
    (r"(정점|최고조|고점)", ("below_event_peak", "at_event_peak")),
    (r"(새로|신규|새롭게|시작|발생)", ("new_flooding", "widespread_new_flooding")),
    (r"(해소|사라|소멸|물이\s?빠|종료)", ("flooding_cleared",)),
    (r"(다시|재확대|재확산|재차|재개|되살)", ("regrowth",)),
    (r"(지속|남아|머물|이어지|이어져)", ("persistent_flooding", "flood_area_expanding", "flood_area_contracting",
                                  "mean_depth_rising", "local_worsening")),
    (r"(엇갈|혼재|고르지|불균등|국지|일부\s?(동|지역)|다른\s?(동|지역)|곳곳|동시에)", ("local_worsening", "dongs_worsening")),
)
CITYWIDE = re.compile(r"(서울|전역|도시|곳곳|여러\s?(동|지역)|다수|많은\s?(동|지역)|다른\s?(동|지역)|시\s?전체)")


def stems(text):
    """Hangul character pairs: word overlap that tolerates particles and endings."""
    return {w[i:i + 2] for w in re.findall(r"[가-힣]+", text) for i in range(max(1, len(w) - 1))}


def unsupported(text, facts, scope):
    """First claim in the text that the scope's facts do not hold, or None."""
    for pattern, needs in CLAIMS:
        if re.search(pattern, text) and not any(n in facts for n in needs):
            return "unsupported claim: " + re.search(pattern, text).group(0)
    if scope != CITY and CITYWIDE.search(text) and "local_worsening" not in facts:
        return "citywide wording in a development"
    return None


def wording(text):
    if NOT_HANGUL.search(text) or NUMBER_WORDS.search(text):
        return "numbers, units or non-Hangul text"
    if BANNED.search(text):
        return "banned wording: " + BANNED.search(text).group(0)
    return None


def cited(item, allowed, prefixes):
    """The item's evidence ids when each is a known id of its own scope, else None."""
    ids = item.get("evidence_ids")
    if not isinstance(ids, list) or not ids or not all(
            isinstance(i, str) and i in allowed and i.split(".", 1)[0] in prefixes for i in ids):
        return None
    return ids


OVERVIEW_TITLES = {"flood_growth": "서울 전체 침수 면적 증가", "flood_receding": "서울 전체 침수 면적 감소",
                   "deepening": "서울 전역 평균 수심 상승", "recovery_from_peak": "사건 정점 이후 서울 면적 감소"}


def title_for(insight, scope):
    return OVERVIEW_TITLES.get(insight, TEMPLATES[insight]) if scope == CITY else TEMPLATES[insight]


def check_insight(item, scope, facts, prefix, allowed):
    """Checked decision or a rejection reason. The insight must rest on facts present in its scope."""
    if not isinstance(item, dict):
        return None, "not an object"
    insight = item.get("insight_type")
    if not isinstance(insight, str) or insight not in INSIGHTS:
        return None, "unknown insight"
    if (scope == CITY and insight in REGION_ONLY) or (scope != CITY and insight in CITY_ONLY):
        return None, "insight not valid for this scope"
    missing = [need for need in INSIGHTS[insight] if need not in facts]
    if missing:
        return None, f"{insight} lacks {missing[0]}"
    if insight in FLAT and ({"flood_area_expanding", "flood_area_contracting"} & set(facts)):
        return None, f"{insight} while Seoul's extent moves"
    ids = cited(item, allowed, {prefix})
    if ids is None:
        return None, "missing, hidden or out-of-scope evidence"
    needed = [f"{prefix}.{need}" for need in INSIGHTS[insight]]
    return {"insight_type": insight, "title": title_for(insight, scope), "detail": "",
            "evidence_ids": list(dict.fromkeys(needed + ids))}, None


def outlook_text(direction, context):
    title = OUTLOOK_TEMPLATES[direction]
    if direction == "ease" and context["scenario"]["kind"] not in ("ease", "none"):
        title = "침수 면적 감소 가능성"
    return title, "추세를 판단할 구간이 부족함" if context["directions"] == ["uncertain"] else ""


def check_outlook(item, context, allowed):
    if not isinstance(item, dict):
        return None, "outlook not an object"
    direction = item.get("direction")
    if not isinstance(direction, str) or direction not in context["directions"]:
        return None, "outlook direction not supported by the data"
    ids = cited(item, allowed, {"c"})
    if ids is None:
        return None, "evidence id unknown or outside the item's scope"
    title, detail = outlook_text(direction, context)
    return {"direction": direction, "title": title, "detail": detail, "evidence_ids": ids}, None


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


def program_item(insight, prefix, scope):
    return {"insight_type": insight, "title": title_for(insight, scope), "detail": "", "source": "program",
            "evidence_ids": [f"{prefix}.{need}" for need in INSIGHTS[insight]]}


def program_overview(context):
    return program_item(choose_insight(context["facts"]["c"], CITY), "c", CITY)


def program_outlook(context):
    direction = context["directions"][0]
    title, detail = outlook_text(direction, context)
    return {"direction": direction, "title": title, "detail": detail,
            "evidence_ids": [f"c.{name}" for name in context["facts"]["c"]][:4], "source": "program"}


def compose(reply, context, inspected=None):
    """Checked briefing from Solar's decisions (None: no reply). Failing decisions are rebuilt by the program.

    A decision for a dong outside the initial list requires a successful lookup of that dong.
    """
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
    developments, used = [], {overview["insight_type"]}
    previous = {(d["region_id"], d["insight_type"]) for d in (context["payload"]["previous"] or {}).get(
        "developments", [])}
    failed = []
    items = reply.get("developments") if isinstance(reply.get("developments"), list) else []
    for raw in items[:1]:
        region = raw.get("region_id") if isinstance(raw, dict) else None
        info = context["regions"].get(region) if isinstance(region, str) else None
        if info is None or region == CITY:
            dropped.append("development: unknown region")
            continue
        if inspected is not None and region == context["lookup"] and region not in inspected:
            dropped.append("development: comparison dong not inspected")
            continue
        item, reason = check_insight(raw, region, context["facts"][info["prefix"]], info["prefix"], allowed)
        if reason is None and item["insight_type"] in used:
            item, reason = None, "same insight as another item"
        if reason is None and (region, item["insight_type"]) in previous:
            item, reason = None, "already reported for this region"
        if reason:
            dropped.append("development: " + reason)
            if not reason.startswith(("same insight", "already reported")):
                failed.append(region)
            continue
        item["source"] = "llm"
        developments.append({"region_id": region, **item})
        used.add(item["insight_type"])
    if not reply:
        failed = [r["region_id"] for r in context["payload"]["candidates"]]
    for region in failed:
        if developments:
            break
        info = context["regions"][region]
        insight = choose_insight(context["facts"][info["prefix"]], region, avoid=used)
        if insight is None or (region, insight) in previous:
            continue
        developments.append({"region_id": region, **program_item(insight, info["prefix"], region)})
        used.add(insight)
    outlook = None
    if "outlook" in reply:
        outlook, reason = check_outlook(reply["outlook"], context, allowed)
        if reason:
            dropped.append("outlook: " + reason)
    if outlook is None:
        outlook = program_outlook(context)
    else:
        outlook["source"] = "llm"
    return {"overview": overview, "developments": developments, "outlook": outlook}, dropped


def display(briefing, context):
    """Attach program-owned names, values, the scenario and the outlook's validity to a checked briefing."""
    # The city comparison is independent of the selected finding. It survives omissions and API failures.
    example = context["payload"]["aggregate"]["example"]
    overview = briefing["overview"]
    overview["change_m2"] = context["evidence"]["c.change_m2"]
    if example:
        overview["example"] = {**example, "region": context["example_region"]}
    for item in briefing["developments"]:
        info = context["regions"][item["region_id"]]
        item["region"] = info["region"]
        item["values"] = info["values"]
        if item["insight_type"] == "local_worsening":
            local = context["facts"][info["prefix"]]["local_worsening"]
            item["title"] = "서울 전체와 달리 침수 면적 증가" if local["unit"] == "m2" else "서울 면적 감소 중 평균 수심 상승"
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
    """The request did not complete: network, HTTP status, timeout or the time budget."""


class ReplyError(SolarError):
    """Solar answered, but not with a permitted tool call whose arguments fit its schema."""


def solar_configured():
    return bool(os.getenv("UPSTAGE_API_KEY", "").strip())


def reply_problem(reply):
    """Why submit_briefing arguments break the tool schema (types and required fields), or None."""
    if not isinstance(reply, dict):
        return "arguments not an object"
    overview, developments, outlook = reply.get("overview"), reply.get("developments"), reply.get("outlook")
    if not isinstance(overview, dict) or not isinstance(developments, list) or not isinstance(outlook, dict):
        return "overview, developments or outlook missing or of the wrong type"
    if len(developments) > 1:
        return "too many developments"

    def ids_ok(item):
        ids = item.get("evidence_ids")
        return isinstance(ids, list) and all(isinstance(i, str) for i in ids)

    for item in (overview, *developments):
        if not isinstance(item, dict) or not isinstance(item.get("insight_type"), str) or not ids_ok(item):
            return "insight item without a string insight_type and a list of string evidence_ids"
    if not all(isinstance(item.get("region_id"), str) for item in developments):
        return "development without a string region_id"
    if not isinstance(outlook.get("direction"), str) or not ids_ok(outlook):
        return "outlook without a string direction and a list of string evidence_ids"
    return None


class Inspector:
    """The read-only lookup tool: serves candidate details from the context snapshot taken for this briefing."""

    def __init__(self, context):
        code = context["lookup"]
        self.details = {code: context["details"][code]} if code else {}
        self.seen = []

    def __call__(self, region_ids):
        regions, repeated, unknown = {}, [], []
        for code in dict.fromkeys(region_ids):
            if code in self.seen:
                repeated.append(code)
            elif code in self.details:
                self.seen.append(code)
                regions[code] = self.details[code]
            else:
                unknown.append(code)
        return {"regions": regions, "already_returned": repeated, "not_candidates": unknown}


def post(messages, tools, choice, timeout):
    body = {"model": os.getenv("UPSTAGE_MODEL", "solar-mini4"), "temperature": 0.1, "max_tokens": 1000,
            "messages": messages, "tools": tools, "tool_choice": choice}
    request = urllib.request.Request(ENDPOINT, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers={
        "Authorization": "Bearer " + os.getenv("UPSTAGE_API_KEY", "").strip(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise SolarError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise SolarError(type(exc).__name__) from exc


def tool_calls(data, tools):
    """(call, name, arguments) for each tool call of a response; ReplyError unless all are permitted and well formed."""
    try:
        message = data["choices"][0]["message"]
        calls = message.get("tool_calls")
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ReplyError("no message") from exc
    if not isinstance(calls, list) or not calls:
        raise ReplyError("no tool call")
    permitted = {tool["function"]["name"] for tool in tools}
    out = []
    for call in calls:
        function = call.get("function") if isinstance(call, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if name not in permitted:
            raise ReplyError(f"tool not permitted: {name!r}")
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except (TypeError, ValueError) as exc:
            raise ReplyError("arguments not JSON") from exc
        if not isinstance(arguments, dict):
            raise ReplyError("arguments not an object")
        out.append((call, name, arguments))
    return message, out


def ask_solar(payload, inspect=None, timeout=TIMEOUT_S, budget_s=AGENT_BUDGET_S):
    """Bounded tool-use loop; returns (submit_briefing arguments, meta). Raises SolarError or ReplyError.

    Solar sees the ranked details and may call inspect_regions; each lookup's observation goes back to it as a tool message.
    After MAX_TOOL_ROUNDS lookups, or when no inspect callable is given, only submit_briefing is offered and forced.
    """
    deadline = time.monotonic() + budget_s
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}]
    usage, steps = {}, []
    for step in range(MAX_TOOL_ROUNDS + 1):
        final = inspect is None or not inspect.details or step == MAX_TOOL_ROUNDS
        tools = [SUBMIT] if final else [INSPECT, SUBMIT]
        choice = {"type": "function", "function": {"name": "submit_briefing"}} if final else "required"
        left = deadline - time.monotonic()
        if left < 1.0:
            raise SolarError("time budget spent")
        data = post(messages, tools, choice, min(timeout, left))
        for key, value in (data.get("usage") or {}).items() if isinstance(data, dict) else ():
            if isinstance(value, int):
                usage[key] = usage.get(key, 0) + value
        message, calls = tool_calls(data, tools)
        submitted = next((arguments for _, name, arguments in calls if name == "submit_briefing"), None)
        if submitted is not None:
            problem = reply_problem(submitted)
            if problem:
                raise ReplyError(problem)
            return submitted, {"usage": usage, "requests": step + 1, "steps": steps}
        if len(calls) != 1:
            raise ReplyError("expected one lookup")
        messages.append({"role": "assistant", "content": message.get("content") or "",
                         "tool_calls": [call for call, _, _ in calls]})
        for call, _, arguments in calls:
            ids = arguments.get("region_ids")
            if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str):
                raise ReplyError("expected a single region id")
            observation = inspect(ids)
            steps.append({"tool": "inspect_regions", "region_ids": ids, "returned": list(observation["regions"]),
                          "observation_bytes": payload_bytes(observation)})
            messages.append({"role": "tool", "tool_call_id": call.get("id"),
                             "content": json.dumps(observation, ensure_ascii=False, separators=(",", ":"))})
    raise ReplyError("no submission")


def payload_bytes(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def analyse(monitor, context, ask=ask_solar):
    """Briefing record for a taken context; ask=None builds it from the program alone.

    status: program (not asked), failed (no response), invalid (response broke the tool schema), rejected (every
    decision failed its checks and was rebuilt), ok (at least one of Solar's decisions was shown).
    """
    began = time.perf_counter()
    record = {"kind": "analysis", "time": context["time"], "interval": context["interval"],
              "regions_sent": [r["region_id"] for r in context["payload"]["candidates"]],
              "lookup_available": context["lookup"],
              "detected": {code: info["detected"] for code, info in context["regions"].items()
                           if code != context["lookup"]},
              "request_bytes": payload_bytes(context["payload"]),
              "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    reply, inspected, extra = None, None, {"status": "program"}
    if ask is not None:
        inspector = Inspector(context)
        try:
            reply, meta = ask(context["payload"], inspector)
            inspected = set(inspector.seen)
            extra = {"status": "ok", "usage": meta.get("usage") or {}, "requests": meta.get("requests"),
                     "steps": meta.get("steps") or [], "reply": reply}
        except ReplyError as exc:
            extra = {"status": "invalid", "error": str(exc)}
        except SolarError as exc:
            extra = {"status": "failed", "error": str(exc)}
    briefing, dropped = compose(reply, context, inspected)
    monitor.remember(briefing)
    parts = [briefing["overview"], briefing["outlook"], *briefing["developments"]]
    sources = {part["source"] for part in parts}
    source = "llm" if sources == {"llm"} else "program" if sources == {"program"} else "mixed"
    if extra["status"] == "ok" and source == "program":
        extra["status"] = "rejected"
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
                # The marker tells the dashboard a Solar request is in flight; it only exists while one runs.
                marker = self.directory / PENDING
                if ask is not None:
                    marker.write_text(context["time"], encoding="utf-8")
                try:
                    record = analyse(self.monitor, context, ask)
                except Exception as exc:  # an internal fault must not stop later briefings; it is logged and recorded
                    log.exception("briefing for %s failed", context["time"])
                    record = {"kind": "error", "time": context["time"], "interval": context["interval"],
                              "error": f"{type(exc).__name__}: {exc}"}
                finally:
                    marker.unlink(missing_ok=True)
                self.write(record)
            if self.finished.is_set():
                with self.lock:
                    pending = self.monitor.dirty
                if not pending:
                    return
                self.wake.set()

    def close(self, timeout=AGENT_BUDGET_S + 5):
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


PENDING = "briefing-pending"
# Rebuilt for a finished run by scripts/briefing-replay.py; shown in place of its original briefing.ndjson.
DERIVED = "briefing-structured.ndjson"


class BriefingCursor:
    """Keep only the complete, displayable prefix of a live append-only briefing log."""

    def __init__(self):
        self.lock = threading.Lock()
        self.prefix = None

    def read(self, path, limit, shown):
        with self.lock, path.open("rb") as source:
            stat = os.fstat(source.fileno())
            key = (path, stat.st_dev, stat.st_ino, shown)
            # One detection record per interval, with at least one distinct (time, type) group.
            batches = deque(maxlen=shown * 2)
            latest, count = None, 0
            if self.prefix:
                previous, through, offset, recent, last, total = self.prefix
                if (previous == key and offset <= stat.st_size
                        and (limit is None or (through is not None and through <= limit))):
                    source.seek(offset)
                    batches.extend(recent)
                    latest, count = last, total
            checkpoint = None
            while True:
                offset = source.tell()
                line = source.readline()
                if not line or not line.endswith(b"\n"):
                    break
                if not line.strip():
                    continue
                record = json.loads(line)
                if limit is not None and datetime.fromisoformat(record["time"]) > limit:
                    # A slower Solar reply for an earlier frame may follow this record.
                    # Include it in this response but re-read from here when the map advances.
                    if checkpoint is None:
                        checkpoint = (key, limit, offset, tuple(batches), latest, count)
                    continue
                if record["kind"] == "detections" and record["detections"]:
                    batches.append(record["detections"])
                    count += len(record["detections"])
                elif record["kind"] == "analysis" and "overview" in record:
                    if latest is None or record["time"] >= latest["time"]:
                        latest = record
            self.prefix = checkpoint or (key, limit, offset, tuple(batches), latest, count)
            return latest, [event for batch in batches for event in batch], count


def read_briefing(directory, until=None, shown=6, *, cursor=None):
    """Latest briefing and recent detected changes up to the shown interval."""
    path = directory / DERIVED
    if not path.is_file():
        path = directory / "briefing.ndjson"
    limit = datetime.fromisoformat(until) if until else None
    marker = directory / PENDING
    pending = False
    if cursor is not None or limit is None:
        try:
            started = marker.read_text(encoding="utf-8")
            pending = (time.time() - marker.stat().st_mtime < AGENT_BUDGET_S + 5
                       and (limit is None or bool(started) and datetime.fromisoformat(started) <= limit))
        except FileNotFoundError:
            pass
    result = {"configured": solar_configured(), "pending": pending, "briefing": None, "attempt": None, "events": []}
    if not path.is_file():
        return result
    latest, events, count = (cursor or BriefingCursor()).read(path, limit, shown)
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
    result["event_count"] = count
    return result
