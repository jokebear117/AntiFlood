"""Evaluate the loss from replacing newly flooded pixels with positive net area change.

Read-only. Requires analysis-regions.json and analysis.ndjson, as in the briefing archive.
If events.ndjson is present, also check the reconstructed reference alarms against it.
With --depth-sensitivity also read the uniform run's water surfaces and frozen terrain.
"""

import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import runpy

import numpy as np

from antiflood.experiment_windows import load_config
from antiflood.sfincs_v2.stream_analysis import PIXEL_M2, Trigger, wet_pixels


def first_signals(exact, proxy, minutes):
    def first(alarms):
        result = {}
        for i, code in sorted(alarms):
            result.setdefault(code, i)
        return result
    a, b = first(exact), first(proxy)
    if b.keys() - a.keys() or any(b[k] < a[k] for k in b):
        raise ValueError("Net gain cannot reach the threshold before newly flooded area.")
    return {"dongs": len(a), "never_in_net": sorted(a.keys() - b.keys()),
            "delay_minutes": dict(sorted(Counter((b[k] - a[k]) * minutes for k in b).items()))}


def sensitivity(new, change, threshold, rearm, codes, minutes):
    exact, proxy = Trigger(len(codes), rearm), Trigger(len(codes), rearm)
    hits, net = new >= threshold, change >= threshold
    fired, approx = set(), set()
    for i, condition in enumerate(hits):
        fired.update((i, codes[j]) for j in exact.update(condition))
        approx.update((i, codes[j]) for j in proxy.update(net[i]))
    return {"threshold_m2": threshold, "hits": int(hits.sum()), "missed_hits": int((hits & ~net).sum()),
            "nonpositive_change_hits": int((hits & (change <= 0)).sum()),
            "affected_intervals": int(np.any(hits & ~net, axis=1).sum()),
            "alarms": {"pixel": len(fired), "net": len(approx), "both": len(fired & approx),
                       "pixel_only": len(fired - approx), "net_only": len(approx - fired)},
            "first_signals": first_signals(fired, approx, minutes)}, fired


def two_examples(new, change, threshold):
    """Same two slots. Compare reporting the largest areas with reserving one slot for a contrast."""
    totals = {k: {"slots": 0, "sum_new_m2": 0., "nonpositive_hits": 0}
              for k in ("largest", "contrast")}
    for area, net in zip(new, change, strict=True):
        ranked = [i for i in np.argsort(-area, kind="stable") if area[i] >= threshold]
        contrast = ranked[:2]
        if len(contrast) == 2:
            contrast[1] = next((i for i in ranked[1:] if net[i] <= 0), contrast[1])
        for name, selected in (("largest", ranked[:2]), ("contrast", contrast)):
            totals[name]["slots"] += len(selected)
            totals[name]["sum_new_m2"] += float(area[selected].sum())
            totals[name]["nonpositive_hits"] += int((net[selected] <= 0).sum())
    return totals


def depth_sensitivity(directory, window, reference):
    """Vary pixel depth alone. Re-threshold the same stored water levels even for the 5 cm control."""
    manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    if manifest["window"] != window["id"] or manifest["stopped"] or manifest.get("coarsening"):
        raise ValueError("Expected a complete uniform run for the requested event")
    frame_tools = runpy.run_path(str(Path(__file__).with_name("sfincs-stream-analysis.py")))
    keys, ground, _, rows, cols, _, times, start = frame_tools["setup"](directory)
    first = times.index(start)  # Last spin-up frame is the baseline of the first event change.
    if len(times) - first - 1 != window["interval_count"] or start != datetime.fromisoformat(window["start_kst"]):
        raise ValueError("Water surface times do not cover the event")
    codes = [r["code"] for r in keys.items]
    meta = json.loads((directory / "analysis-regions.json").read_text(encoding="utf-8"))
    if codes != [r["code"] for r in meta["regions"]]:
        raise ValueError("Different administrative regions or ordering")
    land = ground[keys.cells]
    del ground
    y, x = rows[keys.cells], cols[keys.cells]
    depths = (5, 10, 15, 30)
    samples = {cm: [] for cm in depths}
    previous = {}
    import netCDF4
    with netCDF4.Dataset(directory / "frames.nc") as nc:
        if not np.array_equal(nc["time"][:], np.arange(1, len(times) + 1) * meta["interval_s"]):
            raise ValueError("Frame sequence does not match the forcing")
        for i in range(first, len(times)):
            level = nc["water_surface_elevation_m"][i].filled(np.nan)[y, x].astype(np.float64)
            if not np.isfinite(level).all():
                raise ValueError(f"Missing water surface at frame {i}")
            for cm in depths:
                wet = wet_pixels(land, level, threshold=cm / 100)
                if i > first:
                    # Positive cell changes must be taken before the regional sum.
                    delta = np.subtract(wet, previous[cm], dtype=np.int16)
                    samples[cm].append([np.bincount(keys.key, weights=v, minlength=keys.size) * PIXEL_M2
                                        for v in (np.maximum(delta, 0), delta)])
                previous[cm] = wet
    cases = []
    for cm, sample in samples.items():
        new, change = np.asarray(sample).transpose(1, 0, 2)
        result, _ = sensitivity(new, change, reference["threshold_m2"], reference["rearm_intervals"],
                                codes, meta["interval_s"] // 60)
        if window["id"] == "extreme":
            i = times.index(datetime.fromisoformat("2022-08-08T13:10:00+09:00")) - first - 1
            j = codes.index("1150062000")
            result["gonghang_1310_m2"] = {"new": float(new[i, j]), "net": float(change[i, j])}
        cases.append({"cutoff_cm": cm, **result})
    return {"window": window["id"], "event_intervals": len(times) - first - 1, "cells": len(x),
            "source": "stored float32 water surface, fixed open terrain and regional mask",
            "online_5cm": reference["sensitivity"][1], "depths": cases}


def compare(directory, window):
    meta = json.loads((directory / "analysis-regions.json").read_text(encoding="utf-8"))
    codes = [r["code"] for r in meta["regions"]]
    threshold = meta["config"]["new_flood_m2"]
    rearm = meta["config"]["rearm_intervals"]
    count = 0
    all_new, all_change = [], []
    total = lost = 0.0
    step = timedelta(seconds=meta["interval_s"])
    start = datetime.fromisoformat(window["start_kst"])
    end = datetime.fromisoformat(window["end_exclusive_kst"])
    previous = previous_time = largest_miss = None
    with (directory / "analysis.ndjson").open(encoding="utf-8") as source:
        for i, line in enumerate(source):
            row = json.loads(line)
            when = datetime.fromisoformat(row["time"])
            if (row["interval"] != i or row["spinup"] != (when <= start)
                    or (previous_time is not None and when != previous_time + step)):
                raise ValueError(f"Invalid analysis sequence at interval {i}")
            regions = row["regions"]
            area = np.asarray(regions["flooded_m2"])
            if area.shape != (len(codes),) or not np.isfinite(area).all():
                raise ValueError(f"Invalid regional areas at interval {i}")
            if not row["spinup"]:
                if previous is None or when != start + (count + 1) * step:
                    raise ValueError("Expected the last spin-up frame and the full event")
                new = np.asarray(regions["new_m2"])
                change = area - previous
                # All areas are exact multiples of 6.25 m².
                if not np.array_equal(change, new - regions["receded_m2"]):
                    raise ValueError(f"Inconsistent pixel balance at interval {i}")
                gain = np.maximum(change, 0)
                all_new.append(new)
                all_change.append(change)
                hidden = (new >= threshold) & (gain < threshold)
                if hidden.any():
                    j = np.argmax(np.where(hidden, new - gain, -1))
                    if largest_miss is None or new[j] - gain[j] > largest_miss["hidden_m2"]:
                        largest_miss = {"time": row["time"], "code": codes[j], "name": meta["regions"][j]["name"],
                                        "new_m2": float(new[j]), "change_m2": float(change[j]),
                                        "hidden_m2": float(new[j] - gain[j])}
                total += float(new.sum())
                lost += float((new - gain).sum())
                count += 1
            previous, previous_time = area, when
    if previous_time != end or count != window["interval_count"]:
        raise ValueError("Incomplete event or wrong window")
    new, change = np.stack(all_new), np.stack(all_change)
    tests = [sensitivity(new, change, threshold * ratio, rearm, codes, int(meta["interval_s"] / 60))
             for ratio in (.5, 1, 1.5)]
    primary, fired = tests[1]
    offset = i + 1 - count
    events = directory / "events.ndjson"
    if events.exists():
        with events.open(encoding="utf-8") as source:
            logged = [(e["interval"], e["region"]["code"]) for e in map(json.loads, source)
                      if e["query"] == "new_flooding"]
        if sorted((n + offset, code) for n, code in fired) != sorted(logged):
            raise ValueError("Reference alarms disagree with events.ndjson")
    return {"window": window["id"], "event_intervals": count, "regions": len(codes),
            "threshold_m2": threshold, "rearm_intervals": rearm, "sum_new_m2": total,
            "sum_hidden_m2": lost, "threshold_hits": primary["hits"], "missed_hits": primary["missed_hits"],
            "alarms": primary["alarms"],
            "largest_missed_hit": largest_miss, "checked_against_events": events.exists(),
            "sensitivity": [result for result, _ in tests],
            "two_examples": two_examples(new, change, threshold)}


if __name__ == "__main__":
    windows = {w["id"]: w for w in load_config()["windows"]}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--window", choices=windows, default="extreme")
    parser.add_argument("--depth-sensitivity", action="store_true",
                        help="recount new wet pixels at 5, 10, 15 and 30 cm on the same saved water surfaces")
    args = parser.parse_args()
    window = windows[args.window]
    result = compare(args.directory, window)
    if args.depth_sensitivity:
        result = depth_sensitivity(args.directory, window, result)
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
