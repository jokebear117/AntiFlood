"""Evaluate the loss from replacing newly flooded pixels with positive net area change.

Read-only. Requires analysis-regions.json and analysis.ndjson, as in the briefing archive.
If events.ndjson is present, also check the reconstructed reference alarms against it.
"""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path

import numpy as np

from antiflood.experiment_windows import load_config
from antiflood.sfincs_v2.stream_analysis import Trigger


def compare(directory, window):
    meta = json.loads((directory / "analysis-regions.json").read_text(encoding="utf-8"))
    codes = [r["code"] for r in meta["regions"]]
    threshold = meta["config"]["new_flood_m2"]
    rearm = meta["config"]["rearm_intervals"]
    exact, net = Trigger(len(codes), rearm), Trigger(len(codes), rearm)
    fired, proxy = set(), set()
    hits = missed = count = 0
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
                hits += int(np.count_nonzero(new >= threshold))
                hidden = (new >= threshold) & (gain < threshold)
                missed += int(hidden.sum())
                if hidden.any():
                    j = np.argmax(np.where(hidden, new - gain, -1))
                    if largest_miss is None or new[j] - gain[j] > largest_miss["hidden_m2"]:
                        largest_miss = {"time": row["time"], "code": codes[j], "name": meta["regions"][j]["name"],
                                        "new_m2": float(new[j]), "change_m2": float(change[j]),
                                        "hidden_m2": float(new[j] - gain[j])}
                total += float(new.sum())
                lost += float((new - gain).sum())
                fired.update((i, codes[j]) for j in exact.update(new >= threshold))
                proxy.update((i, codes[j]) for j in net.update(gain >= threshold))
                count += 1
            previous, previous_time = area, when
    if previous_time != end or count != window["interval_count"]:
        raise ValueError("Incomplete event or wrong window")
    events = directory / "events.ndjson"
    if events.exists():
        with events.open(encoding="utf-8") as source:
            logged = [(e["interval"], e["region"]["code"]) for e in map(json.loads, source)
                      if e["query"] == "new_flooding"]
        if sorted(fired) != sorted(logged):
            raise ValueError("Reference alarms disagree with events.ndjson")
    return {"window": window["id"], "event_intervals": count, "regions": len(codes),
            "threshold_m2": threshold, "rearm_intervals": rearm, "sum_new_m2": total,
            "sum_hidden_m2": lost, "threshold_hits": hits, "missed_hits": missed,
            "alarms": {"pixel": len(fired), "net": len(proxy), "both": len(fired & proxy),
                       "pixel_only": len(fired - proxy), "net_only": len(proxy - fired)},
            "largest_missed_hit": largest_miss, "checked_against_events": events.exists()}


if __name__ == "__main__":
    windows = {w["id"]: w for w in load_config()["windows"]}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--window", choices=windows, default="extreme")
    args = parser.parse_args()
    print(json.dumps(compare(args.directory, windows[args.window]), indent=2, ensure_ascii=False, allow_nan=False))
