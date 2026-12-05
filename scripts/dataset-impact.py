"""Compare historical and prepared rainfall, and the physics on three representative events."""

import argparse
from datetime import datetime
import json
from pathlib import Path

import numpy as np

from antiflood.comparison import FLOOD_THRESHOLD_M
from antiflood.data import (CELL_M, INTERVAL, KST, MAX_SUBSTITUTED_GAUGES, YEAR_END, YEAR_START, RainInterval,
                            dataset_dir, iter_rain_records, load_gauges, load_grid, nearest_gauge_order,
                            parse_kst, regular_interval_start, utc)
from antiflood.rainfall import RainfallArchive
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid

EVENTS = {
    "extreme": ("2022-08-07T22:10", "2022-08-09T07:10"),
    "localized": ("2022-06-13T12:40", "2022-06-13T18:40"),
    "dry": ("2022-08-01T10:50", "2022-08-01T16:50"),
}


def slot(time):
    return (time - YEAR_START) // INTERVAL


def old_rainfall(dataset, gauges, shape):
    by_code = {gauge[0]: index for index, gauge in enumerate(gauges)}
    observations = np.full(shape, np.nan)
    for observed, code, value in iter_rain_records(dataset):
        begin = regular_interval_start(observed)
        if begin is None or code not in by_code:
            continue
        amount = float(value)
        index = (slot(begin), by_code[code])
        if not np.isfinite(amount) or amount < 0 or not (np.isnan(observations[index]) or observations[index] == amount):
            raise ValueError(f"Unexpected historical observation at {observed} for {code}.")
        observations[index] = amount
    old = observations.copy()
    absent = np.isnan(observations).sum(axis=1)
    old[absent > MAX_SUBSTITUTED_GAUGES] = np.nan
    order = nearest_gauge_order(gauges)
    for column, donor_order in enumerate(order):
        needs = np.flatnonzero(np.isnan(old[:, column]) & (absent <= MAX_SUBSTITUTED_GAUGES))
        donors = observations[needs[:, None], donor_order]
        old[needs, column] = donors[np.arange(len(needs)), np.argmax(np.isfinite(donors), axis=1)]
    return old


def rain_stats(amounts, weights):
    complete = np.isfinite(amounts).all(axis=1)
    rain = amounts[complete]
    wet = (rain > 0).any(axis=1)
    wet_cells = (rain[wet] > 0) @ weights if wet.any() else np.array([])
    return {
        "total_intervals": len(amounts),
        "complete_intervals": int(complete.sum()),
        "wet_intervals": int(wet.sum()),
        "wet_interval_fraction": float(wet.mean()) if wet.size else None,
        "mean_raining_cell_fraction_in_wet_intervals": float(wet_cells.mean()) if wet_cells.size else None,
        "area_weighted_rain_mm_over_complete_intervals": float(rain.sum(axis=0) @ weights),
        "max_gauge_10min_mm": float(rain.max()) if wet.size else None,
    }


def consecutive_runs(complete):
    return int(np.count_nonzero(complete & ~np.r_[False, complete[:-1]]))


def physical_stats(grid, tiles, engine, gauge_map, start, amounts):
    if not np.isfinite(amounts).all():
        return {"status": "unresolved", "first_gap_utc": utc(start + int(np.flatnonzero(
            ~np.isfinite(amounts).all(axis=1))[0]) * INTERVAL)}
    session = SimulationSession(grid, tiles, engine, gauge_map, amounts.shape[1], start, 4, "optimized")
    valid = grid.valid.ravel()
    wet_counts = np.zeros(grid.valid.size, dtype=np.uint16)
    dry_wet_counts = np.zeros_like(wet_counts)
    largest_area = 0
    indices = gauge_map.ravel()[valid]
    for row in amounts:
        time = session.time
        session.set_rain(RainInterval(time, time + INTERVAL, time + INTERVAL * 0.9, row))
        while not session.advance_step():
            pass
        flooded = session.depth[valid] >= FLOOD_THRESHOLD_M
        wet_counts[valid] += flooded
        full_hour = session.history.full_hour_mm()
        if full_hour is not None:
            dry_wet_counts[valid] += flooded & (full_hour[indices] == 0)
        largest_area = max(largest_area, int(flooded.sum()))
        session.verify()
    km2_per_cell = CELL_M**2 / 1e6
    return {
        "status": "completed",
        "step_weighted_active_block_fraction": session.active_block_steps / (session.steps * session.blocks.count),
        "max_depth_m": float(session.maximum_depth.max()),
        "event_footprint_km2_at_5cm": float((wet_counts > 0).sum() * km2_per_cell),
        "peak_simultaneous_flooded_km2_at_5cm": largest_area * km2_per_cell,
        "end_flooded_km2_at_5cm": float(((session.depth >= FLOOD_THRESHOLD_M) & valid).sum() * km2_per_cell),
        "flooded_km2_minutes_at_5cm": float(wet_counts.sum() * km2_per_cell * 10),
        "flooded_km2_minutes_after_an_hour_without_rain": float(dry_wet_counts.sum() * km2_per_cell * 10),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("dataset-audit/dataset_impact.json"))
    parser.add_argument("--rain-only", action="store_true")
    args = parser.parse_args()
    dataset = dataset_dir()
    archive = RainfallArchive(dataset)
    grid = load_grid(dataset)
    gauges, gauge_map = load_gauges(dataset, grid)
    codes = tuple(gauge[0] for gauge in gauges)
    mapped = np.bincount(gauge_map[grid.valid], minlength=len(codes))
    weights = mapped / mapped.sum()
    new = archive.rows["mm"][:, [archive.index[code] for code in codes]]
    old = old_rainfall(dataset, gauges, new.shape)
    old_complete = np.isfinite(old).all(axis=1)
    new_complete = np.isfinite(new).all(axis=1)
    common = old_complete & new_complete
    months = [slot(datetime(2022, month, 1, tzinfo=KST)) for month in range(1, 13)]
    ranges = {"annual": slice(None)}
    ranges.update({f"2022-{month:02}": slice(a, b) for month, (a, b) in enumerate(
        zip(months, [*months[1:], slot(YEAR_END)]), 1)})
    result = {
        "rainfall_sha256": archive.identity, "valid_cells": int(grid.valid.sum()), "station_count": len(codes),
        "old_internal_reset_boundaries": max(0, consecutive_runs(old_complete) - 1),
        "new_automatic_state_resets": 0,
        "new_contiguous_complete_periods": consecutive_runs(new_complete),
        "rainfall": {name: {
            "old_available": rain_stats(old[rows], weights),
            "new_available": rain_stats(new[rows], weights),
            "old_common_support": rain_stats(old[rows][common[rows]], weights),
            "new_common_support": rain_stats(new[rows][common[rows]], weights),
        } for name, rows in ranges.items()}, "events": {},
    }
    if not args.rain_only:
        tiles, engine = TileGrid(grid), NativeEngine()
        for name, bounds in EVENTS.items():
            start, end = map(parse_kst, bounds)
            rows = slice(slot(start), slot(end))
            same = np.array_equal(old[rows], new[rows])
            print(f"{name}: {bounds}, identical rainfall = {same}", flush=True)
            old_stats = physical_stats(grid, tiles, engine, gauge_map, start, old[rows])
            new_stats = old_stats if same else physical_stats(grid, tiles, engine, gauge_map, start, new[rows])
            result["events"][name] = {"start_kst": bounds[0], "end_kst_exclusive": bounds[1],
                                      "same_rainfall": same, "old_rainfall": rain_stats(old[rows], weights),
                                      "new_rainfall": rain_stats(new[rows], weights),
                                      "old": old_stats, "new": new_stats}
    args.out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
