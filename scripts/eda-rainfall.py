"""Profile the full 2022 Seoul rainfall archive and select representative events by fixed rules.

Run from the repository root in the prepared environment:
    python scripts/eda-rainfall.py
Writes docs/results/eda/{summary.json, events.csv, stations.csv, selected_events.json, *.png}.
No randomness is used. Only the regular ten-minute readings (minute ending in 9, zero seconds) enter
the slot matrix, exactly as the simulation reader accepts them.
"""

from collections import Counter
import csv
from datetime import timedelta
import hashlib
import json
from pathlib import Path

import numpy as np

from antiflood.data import (INTERVAL, MAX_SUBSTITUTED_GAUGES, RAIN_ARCHIVE, YEAR_END, YEAR_START, dataset_dir,
                            iter_rain_records, nearest_gauge_order, read_gauge_points, regular_interval_start)

OUT = Path("docs/results/eda")
SLOTS = int((YEAR_END - YEAR_START) / INTERVAL)
DRY_GAP_SLOTS = 36  # Events are separated by at least six dry hours (inter-event time definition).
TAIL_SLOTS = 18     # Simulate three hours past the last wet interval to see water that stays.


def slot_time(index):
    return YEAR_START + INTERVAL * int(index)


def label(index):
    return f"{slot_time(index):%Y-%m-%d %H:%M}"


def read_matrix(dataset):
    """Stream every row once into a gauge x slot float32 matrix; NaN means no regular reading."""
    located = [gauge[0] for gauge in read_gauge_points(dataset)]
    codes = list(located)
    matrix = {}
    quality = Counter()
    minutes = Counter()
    previous = None
    for observed_at, code, text in iter_rain_records(dataset):
        quality["rows"] += 1
        if previous is not None and observed_at < previous:
            quality["out_of_order_rows"] += 1
        previous = observed_at
        start = regular_interval_start(observed_at)
        if start is None:
            quality["irregular_rows"] += 1
            minutes[f"minute%10={observed_at.minute % 10},seconds={observed_at.second}"] += 1
            continue
        if not text:
            quality["empty_value_rows"] += 1
            continue
        amount = float(text)
        if not np.isfinite(amount) or amount < 0:
            quality["invalid_value_rows"] += 1
            continue
        if code not in matrix:
            matrix[code] = np.full(SLOTS, np.nan, dtype=np.float32)
            if code not in codes:
                codes.append(code)
        slot = int((start - YEAR_START) / INTERVAL)
        if not 0 <= slot < SLOTS:
            quality["outside_year_rows"] += 1
            continue
        current = matrix[code][slot]
        if np.isnan(current):
            matrix[code][slot] = amount
        elif current == amount:
            quality["duplicate_same_value_rows"] += 1
        else:
            quality["duplicate_conflicting_rows"] += 1
    quality["regular_rows_kept"] = int(sum(np.isfinite(row).sum() for row in matrix.values()))
    rain = np.stack([matrix.get(code, np.full(SLOTS, np.nan, dtype=np.float32)) for code in codes])
    return codes, located, rain, quality, minutes


def runs(mask):
    """(start, length) of consecutive True runs."""
    padded = np.r_[False, mask, False].astype(np.int8)
    change = np.flatnonzero(np.diff(padded))
    return list(zip(change[::2], change[1::2] - change[::2]))


def events_from(rain):
    observed = np.isfinite(rain)
    wet_any = np.nanmax(np.where(observed, rain, 0), axis=0) > 0
    wet_slots = np.flatnonzero(wet_any)
    events = []
    if wet_slots.size:
        start = previous = wet_slots[0]
        for slot in wet_slots[1:]:
            if slot - previous > DRY_GAP_SLOTS:
                events.append((start, previous + 1))
                start = slot
            previous = slot
        events.append((start, previous + 1))
    hourly = hourly_totals(rain)
    return [event_stats(rain, hourly, number, start, end) for number, (start, end) in enumerate(events, 1)]


def hourly_totals(rain):
    return np.lib.stride_tricks.sliding_window_view(np.nan_to_num(rain), 6, axis=1).sum(axis=2)


def event_stats(rain, hourly, number, start, end):
    block = rain[:, start:end]
    seen = np.isfinite(block)
    totals = np.where(seen.any(axis=1), np.nansum(block, axis=1), np.nan)
    wet = np.nan_to_num(block) > 0
    wet_columns = wet.any(axis=0)
    fraction = wet.sum(axis=0) / np.maximum(seen.sum(axis=0), 1)
    hour_end = min(end - 5, hourly.shape[1])
    peak_hour = float(hourly[:, start:hour_end].max()) if hour_end > start else float(np.nansum(block, axis=1).max())
    finite = totals[np.isfinite(totals)]
    return {
        "event": number,
        "start_kst": label(start), "end_kst": label(end),
        "start_slot": int(start), "end_slot": int(end),
        "duration_h": (end - start) / 6,
        "wet_intervals": int(wet_columns.sum()),
        "mean_total_mm": float(finite.mean()) if finite.size else None,
        "max_gauge_total_mm": float(finite.max()) if finite.size else None,
        "spatial_cv": float(finite.std() / finite.mean()) if finite.size and finite.mean() > 0 else None,
        "peak_10min_mm": float(np.nanmax(block)),
        "peak_60min_mm": peak_hour,
        "mean_wet_gauge_fraction": float(fraction[wet_columns].mean()) if wet_columns.any() else 0.0,
        "observed_fraction": float(seen.mean()),
    }


def candidates(rain, rows, usable, minimum_slots=36):
    """Fully usable events, plus the longest usable span (at least six hours) of every other event."""
    missing = (~np.isfinite(rain)).sum(axis=0)
    hourly = hourly_totals(rain)
    pool = [row for row in rows if row["usable_with_substitution"]]
    for row in rows:
        if row["usable_with_substitution"]:
            continue
        end = min(SLOTS, row["end_slot"] + TAIL_SLOTS)
        spans = [(row["start_slot"] + offset, size) for offset, size in runs(usable[row["start_slot"]:end])]
        if not spans:
            continue
        begin, size = (int(v) for v in max(spans, key=lambda span: span[1]))
        if size < minimum_slots:
            continue
        segment = event_stats(rain, hourly, f"{row['event']}s", begin, begin + size)
        segment.update(complete_with_tail=bool((missing[begin:begin + size] == 0).all()), usable_with_substitution=True,
                       substituted_gauge_intervals=int(missing[begin:begin + size].sum()), simulation_intervals=size,
                       segment_of_event=row["event"])
        pool.append(segment)
    return pool


def complete_runs(rain, rows):
    """Annotate each event with how its intervals (event plus tail) fare under the strict and nearest-gauge policies."""
    missing = (~np.isfinite(rain)).sum(axis=0)
    complete = missing == 0
    usable = (missing <= MAX_SUBSTITUTED_GAUGES) & (missing < rain.shape[0])
    for row in rows:
        end = min(SLOTS, row["end_slot"] + TAIL_SLOTS)
        span = slice(row["start_slot"], end)
        row["complete_with_tail"] = bool(complete[span].all())
        row["usable_with_substitution"] = bool(usable[span].all())
        row["substituted_gauge_intervals"] = int(missing[span].sum()) if row["usable_with_substitution"] else None
        row["simulation_intervals"] = end - row["start_slot"]
    return complete, usable


def select(rows):
    """Fixed selection rules over `candidates`, written before any performance run.

    Eligible spans keep every interval of the event and its tail within the nearest-gauge policy
    (at most MAX_SUBSTITUTED_GAUGES missing gauges, never all). Requiring zero missing readings would
    exclude all ten events with the largest 60-minute peaks, which biases toward weak rain.
    """
    pool = rows
    chosen = {}

    def take(kind, candidates, key, rule):
        candidates = [row for row in candidates if row["event"] not in {c["event"] for c in chosen.values()}]
        if candidates:
            row = max(candidates, key=key)
            chosen[kind] = {**row, "kind": kind, "rule": rule}

    take("extreme", pool, lambda r: r["peak_60min_mm"], "largest peak 60-minute gauge total")
    take("localized", [r for r in pool if r["peak_60min_mm"] >= 20],
         lambda r: -r["mean_wet_gauge_fraction"],
         "lowest mean wet-gauge fraction among events with a 60-minute peak of at least 20 mm")
    take("widespread_long", [r for r in pool if r["duration_h"] >= 12],
         lambda r: r["mean_wet_gauge_fraction"],
         "highest mean wet-gauge fraction among events lasting at least 12 hours")
    weak = sorted((r for r in pool if 1 <= (r["mean_total_mm"] or 0) < 10 and r["duration_h"] >= 3),
                  key=lambda r: r["mean_total_mm"])
    weak = [r for r in weak if r["event"] not in {c["event"] for c in chosen.values()}]
    if weak:
        chosen["weak"] = {**weak[len(weak) // 2], "kind": "weak",
                          "rule": "median mean total among events of 1-10 mm lasting at least 3 hours"}
    return list(chosen.values())


def substitution_error(rain, order):
    """Leave-one-out check of the nearest-gauge policy on complete wet intervals."""
    complete = np.isfinite(rain).all(axis=0)
    wet = complete & (np.nan_to_num(rain).max(axis=0) > 0)
    block = rain[:, wet]
    nearest = order[:, 0]
    error = block[nearest] - block
    totals = block.sum(axis=1)
    relative = np.abs(error.sum(axis=1)) / np.maximum(totals, 1e-9)
    wet_mask = block > 0
    return {
        "intervals": int(wet.sum()),
        "mae_10min_mm_on_wet_readings": float(np.abs(error[wet_mask]).mean()),
        "median_abs_error_10min_mm_on_wet_readings": float(np.median(np.abs(error[wet_mask]))),
        "max_abs_error_10min_mm": float(np.abs(error).max()),
        "gauge_total_relative_error_median": float(np.median(relative)),
        "gauge_total_relative_error_max": float(relative.max()),
        "wet_dry_disagreement_share": float(((block[nearest] > 0) != wet_mask).mean()),
    }


def dry_window(rain, complete, hours=6):
    """First complete all-dry window in August, used as the no-rain stream case."""
    length = hours * 6
    dry = complete & (np.nan_to_num(rain).max(axis=0) == 0)  # no substitution needed for the no-rain case
    august = int((YEAR_START.replace(month=8) - YEAR_START) / INTERVAL)
    for start, size in runs(dry):
        if start >= august and size >= length:
            return {"kind": "dry", "rule": f"first complete all-dry {hours} h window from 1 August",
                    "start_kst": label(start), "end_kst": label(start + length),
                    "start_slot": int(start), "end_slot": int(start + length), "simulation_intervals": length}
    return None


def figures(rain, located_rows, rows, selected):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    daily = np.nanmean(np.nan_to_num(rain[located_rows]).reshape(len(located_rows), -1, 144).sum(axis=2), axis=0)
    coverage = np.isfinite(rain[located_rows]).reshape(len(located_rows), -1, 144).mean(axis=(0, 2))
    fig, axes = plt.subplots(2, 1, figsize=(10, 5), sharex=True)
    axes[0].bar(np.arange(daily.size), daily, width=1.0, color="#3b6ea8")
    axes[0].set_ylabel("gauge-mean daily rain (mm)")
    for item in selected:
        if "start_slot" in item:
            axes[0].axvline(item["start_slot"] / 144, color="#c0392b", lw=0.8)
            axes[0].text(item["start_slot"] / 144, daily.max() * 0.9, item["kind"], rotation=90, fontsize=7)
    axes[1].plot(coverage, color="#555")
    axes[1].set_ylabel("regular reading coverage")
    axes[1].set_xlabel("day of 2022")
    fig.tight_layout()
    fig.savefig(OUT / "daily_rain_and_coverage.png", dpi=130)
    plt.close(fig)

    values = np.nan_to_num(rain[located_rows]).ravel()
    positive = values[values > 0]
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.6))
    bins = np.r_[0.5, 1, 2, 5, 10, 20, 30, 50]
    counts = [(positive >= low).sum() for low in bins]
    axes[0].bar([str(b) for b in bins], counts, color="#3b6ea8")
    axes[0].set_yscale("log")
    axes[0].set_xlabel("10-minute gauge rain >= (mm)")
    axes[0].set_ylabel("gauge-intervals")
    fraction = [r["mean_wet_gauge_fraction"] for r in rows]
    peak = [r["peak_60min_mm"] for r in rows]
    axes[1].scatter(fraction, peak, s=10, color="#3b6ea8")
    for item in selected:
        if "mean_wet_gauge_fraction" in item:
            axes[1].scatter(item["mean_wet_gauge_fraction"], item["peak_60min_mm"], s=40, color="#c0392b")
            axes[1].annotate(item["kind"], (item["mean_wet_gauge_fraction"], item["peak_60min_mm"]), fontsize=7)
    axes[1].set_xlabel("mean wet-gauge fraction while raining")
    axes[1].set_ylabel("peak 60-minute gauge rain (mm)")
    fig.tight_layout()
    fig.savefig(OUT / "intensity_and_spatial_extent.png", dpi=130)
    plt.close(fig)


def main():
    dataset = dataset_dir()
    OUT.mkdir(parents=True, exist_ok=True)
    archive = dataset / RAIN_ARCHIVE
    codes, located, rain, quality, minutes = read_matrix(dataset)
    located_rows = [codes.index(code) for code in located if code in codes]
    unlocated = [code for code in codes if code not in located]
    sub = rain[located_rows]
    observed = np.isfinite(sub)
    complete, usable = complete_runs(sub, [])
    values = np.nan_to_num(sub)
    any_wet = values.max(axis=0) > 0
    wet_fraction = (values > 0).sum(axis=0) / np.maximum(observed.sum(axis=0), 1)
    positive = values[values > 0]
    rows = events_from(sub)
    complete_runs(sub, rows)
    selected = select(candidates(sub, rows, usable))
    dry = dry_window(sub, complete)
    if dry:
        selected.append(dry)
    dry_runs = [size for start, size in runs(~any_wet & complete)]
    wet_runs = [size for start, size in runs(any_wet)]
    complete_spans = runs(complete)

    with open(OUT / "stations.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["station_id", "located", "regular_coverage", "longest_gap_h", "annual_total_mm", "wet_interval_share"])
        for index, code in enumerate(codes):
            seen = np.isfinite(rain[index])
            gaps = [size for _, size in runs(~seen)]
            writer.writerow([code, code in located, round(float(seen.mean()), 4),
                             round(max(gaps, default=0) / 6, 1), round(float(np.nansum(rain[index])), 1),
                             round(float((np.nan_to_num(rain[index]) > 0).sum() / max(seen.sum(), 1)), 4)])
    with open(OUT / "events.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()} for row in rows)
    (OUT / "selected_events.json").write_text(json.dumps(selected, indent=2, ensure_ascii=False), encoding="utf-8")

    durations = np.array([r["duration_h"] for r in rows])
    summary = {
        "source": {"file": "Dataset/" + RAIN_ARCHIVE,
                   "bytes": archive.stat().st_size, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()},
        "quality": dict(quality),
        "irregular_timestamp_patterns_top": dict(minutes.most_common(8)),
        "stations_in_records": len(codes), "stations_located": len(located),
        "stations_in_records_without_location": unlocated,
        "slot_count": SLOTS,
        "regular_coverage_located": float(observed.mean()),
        "slots_with_all_located_gauges": int(complete.sum()),
        "slots_with_all_located_gauges_share": float(complete.mean()),
        "slots_usable_with_substitution_share": float(usable.mean()),
        "substitution_leave_one_out": substitution_error(sub, nearest_gauge_order(read_gauge_points(dataset))),
        "first_complete_slot_kst": label(np.flatnonzero(complete)[0]) if complete.any() else None,
        "longest_complete_span_h": max((size for _, size in complete_spans), default=0) / 6,
        "complete_span_count": len(complete_spans),
        "slots_any_gauge_wet_share": float(any_wet[observed.any(axis=0)].mean()),
        "slots_any_gauge_wet": int(any_wet.sum()),
        "gauge_intervals_positive_share": float(positive.size / observed.sum()),
        "positive_10min_quantiles_mm": {q: float(np.quantile(positive, q / 100)) for q in (50, 90, 99, 99.9)},
        "positive_10min_max_mm": float(positive.max()),
        "rain_volume_share_from_top_1pct_gauge_intervals":
            float(np.sort(positive)[::-1][:max(1, positive.size // 100)].sum() / positive.sum()),
        "wet_slot_wet_gauge_fraction_quantiles": {q: float(np.quantile(wet_fraction[any_wet], q / 100)) for q in (10, 25, 50, 75, 90)},
        "wet_slots_with_under_25pct_gauges_wet_share": float((wet_fraction[any_wet] < 0.25).mean()),
        "event_definition": f"any located gauge > 0 mm; events split by >= {DRY_GAP_SLOTS // 6} dry hours",
        "event_count": len(rows),
        "event_duration_h_quantiles": {q: float(np.quantile(durations, q / 100)) for q in (50, 90)},
        "events_complete_with_tail": sum(r["complete_with_tail"] for r in rows),
        "events_usable_with_substitution": sum(r["usable_with_substitution"] for r in rows),
        "dry_run_h_quantiles": {q: float(np.quantile(dry_runs, q / 100)) / 6 for q in (50, 90)} if dry_runs else None,
        "wet_run_h_quantiles": {q: float(np.quantile(wet_runs, q / 100)) / 6 for q in (50, 90)} if wet_runs else None,
        "selected_events": [{k: item.get(k) for k in ("kind", "start_kst", "end_kst", "simulation_intervals")} for item in selected],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    figures(rain, located_rows, rows, selected)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
