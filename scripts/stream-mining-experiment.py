"""Compare bounded flood-state summaries on verified, stored TCP runs.

Run with the same Python environment as the Consumer. This experiment times
updates and queries after loading each frame. It does not time the physical engine.
"""

import argparse
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import platform
import tempfile
from time import perf_counter_ns
import tracemalloc

import numpy as np

from antiflood import history, regions
from antiflood.data import INTERVAL, parse_utc
from antiflood.experiment_windows import require_completed_window
from antiflood.flood_windows import FloodWindows, WINDOWS
from antiflood.stream import FLOOD_DEPTH_M, FloodPersistence, RainHistory
from flood_window_candidates import SparseFloodWindows

SELECTION_WINDOWS = ("dry", "localized", "weak", "extreme")
HOLDOUT = "widespread_long"
QUERIES = ((36, 1), (72, 1), (144, 12))
RATES = (1, 5, 10, 20)
STRATIFIED_RATES = (5, 20)
SEEDS = (11, 23, 47)
GATES = {
    "global_absolute_error_pp": 0.25,
    "global_relative_error": 0.10,
    "relative_error_when_truth_pct_at_least": 0.10,
    "max_dong_absolute_error_pp": 2.0,
    "missed_positive_dongs": 0,
    "min_top10_overlap": 0.80,
    "min_memory_reduction": 0.25,
    "max_median_time_ratio": 1.10,
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_source(output, window):
    metadata = output / "experiments"
    if window == "extreme":
        pilot = read_json(metadata / "fair-pilot.json")
        row = next(run for run in pilot["runs"] if run["mode"] == "optimized")
        provenance = pilot["provenance"]
    else:
        records = (metadata / "captures" / f"{window}.jsonl").read_text(encoding="utf-8").splitlines()
        row = provenance = json.loads(records[-1])
    if row["mode"] != "optimized" or row["save_every"] != 1 or len(row["run_ids"]) != 1:
        raise ValueError(f"{window} requires one completed Optimized run with every frame.")
    run_id, = row["run_ids"]
    directory = history.run_directory(output / "frames", run_id)
    saved = history.read_metadata(directory)
    if require_completed_window(saved)["id"] != window or saved["mode"] != "optimized":
        raise ValueError(f"{run_id} is not a completed {window} capture.")
    if (saved["threads_requested"], saved["block_cells"], saved["drainage_scale"],
            saved["conditions"]["boundary"]) != (4, 16, 1.0, "open"):
        raise ValueError(f"{run_id} has different physical or execution settings.")
    return directory, saved, provenance["engine_sha256"]


def timings(values):
    if not values:
        return None
    p50, p95 = np.percentile(values, (50, 95))
    return {"observations": len(values), "median_ms": float(p50) / 1e6, "p95_ms": float(p95) / 1e6}


def histogram(values):
    return {str(i): int(count) for i, count in enumerate(values) if count}


def rank(shares):
    positive = np.flatnonzero(shares > 0)
    return positive[np.lexsort((positive, -shares[positive]))[:10]]


@dataclass
class Query:
    global_pct: float
    shares: np.ndarray
    ranking: np.ndarray


class Candidate:
    def __init__(self, dong, region_count, positions=None, *, population=None, kind=FloodWindows):
        self.positions = positions
        # Index 0 denotes the valid cells outside the administrative boundaries.
        self.groups = dong if positions is None else dong[positions]
        self.group_sizes = np.bincount(self.groups, minlength=region_count + 1)
        self.sizes = self.group_sizes[1:]
        self.weights = (np.divide(population, self.group_sizes, out=np.zeros(population.shape),
                                  where=self.group_sizes > 0) / population.sum()
                        if population is not None else None)
        self.windows = kind(self.groups.size)
        self.peak_nbytes = self.nbytes
        self.updates = []
        self.queries = []

    def add(self, wet):
        self.windows.add(wet if self.positions is None else wet[self.positions])

    def query(self, intervals, minimum):
        counts = self.windows.counts(intervals)
        if counts is None:
            return None
        qualifies = counts >= minimum
        wet_by_group = np.bincount(self.groups[qualifies], minlength=self.group_sizes.size)
        shares = np.divide(wet_by_group[1:] * 100.0, self.sizes,
                           out=np.full(self.sizes.shape, np.nan), where=self.sizes > 0)
        fraction = (wet_by_group @ self.weights if self.weights is not None
                    else np.count_nonzero(qualifies) / qualifies.size)
        return Query(float(fraction * 100.0), shares, rank(shares))

    def arrays(self):
        values = {**self.windows.state(), "dong": self.groups, "dong_sizes": self.group_sizes}
        if self.positions is not None:
            values["positions"] = self.positions
        if self.weights is not None:
            values["weights"] = self.weights
        return values

    @property
    def nbytes(self):
        return (self.windows.nbytes + self.groups.nbytes + self.group_sizes.nbytes + (self.weights.nbytes if self.weights is not None else 0)
                + (self.positions.nbytes if self.positions is not None else 0))

    def measurements(self, folder, label, wet):
        compressed = serialized(folder, label, self.arrays())
        # Repeat the last observed mask for one untimed allocation probe after
        # the measured pass and accuracy checks are finished.
        tracemalloc.start()
        try:
            self.add(wet)
            for intervals, minimum in QUERIES:
                self.query(intervals, minimum)
            _, transient = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        return {"entities": int(self.groups.size), "working_array_bytes": self.peak_nbytes,
                "measured_transient_peak_bytes": transient, "serialized_npz_bytes": compressed,
                "update": timings(self.updates), "query": timings(self.queries)}


@dataclass
class Errors:
    evaluations: int = 0
    max_global_absolute_error_pp: float = 0
    sum_global_absolute_error_pp: float = 0
    max_global_relative_error: float = 0
    relative_error_evaluations: int = 0
    max_dong_absolute_error_pp: float = 0
    min_top10_overlap: float = 1
    ranked_evaluations: int = 0
    missed_positive_dongs: set = field(default_factory=set)
    sample_empty_dongs: set = field(default_factory=set)
    worst_global_at: dict | None = None
    worst_dong_at: dict | None = None

    def add(self, truth, estimate, frame, window):
        self.evaluations += 1
        error = abs(truth.global_pct - estimate.global_pct)
        self.sum_global_absolute_error_pp += error
        if error > self.max_global_absolute_error_pp:
            self.max_global_absolute_error_pp = error
            self.worst_global_at = {"frame": frame, "window_intervals": window, "exact_pct": truth.global_pct,
                                    "estimated_pct": estimate.global_pct}
        if truth.global_pct >= GATES["relative_error_when_truth_pct_at_least"]:
            self.relative_error_evaluations += 1
            self.max_global_relative_error = max(self.max_global_relative_error, error / truth.global_pct)
        both = np.isfinite(truth.shares) & np.isfinite(estimate.shares)
        errors = np.where(both, np.abs(truth.shares - estimate.shares), 0)
        region = int(np.argmax(errors))
        if errors[region] > self.max_dong_absolute_error_pp:
            self.max_dong_absolute_error_pp = float(errors[region])
            self.worst_dong_at = {"frame": frame, "window_intervals": window, "dong_index": region,
                                  "exact_pct": float(truth.shares[region]), "estimated_pct": float(estimate.shares[region])}
        self.sample_empty_dongs.update(map(int, np.flatnonzero(np.isfinite(truth.shares) & ~np.isfinite(estimate.shares))))
        missed = (truth.shares > 0) & ~(estimate.shares > 0)
        self.missed_positive_dongs.update(map(int, np.flatnonzero(missed)))
        if truth.ranking.size:
            overlap = np.intersect1d(truth.ranking, estimate.ranking).size / truth.ranking.size
            self.ranked_evaluations += 1
            self.min_top10_overlap = min(self.min_top10_overlap, overlap)

    def report(self, dong_codes):
        passed = {
            "global_absolute_error": self.max_global_absolute_error_pp <= GATES["global_absolute_error_pp"],
            "global_relative_error": self.max_global_relative_error <= GATES["global_relative_error"],
            "worst_dong_error": self.max_dong_absolute_error_pp <= GATES["max_dong_absolute_error_pp"],
            "missed_positive_dongs": len(self.missed_positive_dongs) <= GATES["missed_positive_dongs"],
            "ranking": self.min_top10_overlap >= GATES["min_top10_overlap"],
        }
        worst_dong = self.worst_dong_at
        if worst_dong is not None:
            worst_dong = {**worst_dong, "dong_code": dong_codes[worst_dong["dong_index"]]}
        return {
            "evaluations": self.evaluations,
            "max_global_absolute_error_pp": self.max_global_absolute_error_pp if self.evaluations else None,
            "mean_global_absolute_error_pp": self.sum_global_absolute_error_pp / self.evaluations
            if self.evaluations else None,
            "max_global_relative_error": self.max_global_relative_error if self.relative_error_evaluations else None,
            "relative_error_evaluations": self.relative_error_evaluations,
            "max_dong_absolute_error_pp": self.max_dong_absolute_error_pp if self.evaluations else None,
            "missed_positive_dongs": [dong_codes[i] for i in sorted(self.missed_positive_dongs)],
            "sample_empty_dongs": [dong_codes[i] for i in sorted(self.sample_empty_dongs)],
            "min_top10_overlap": self.min_top10_overlap if self.ranked_evaluations else None,
            "ranked_evaluations": self.ranked_evaluations,
            "worst_dong_at": worst_dong, "worst_global_at": self.worst_global_at,
            "passes_accuracy": passed if self.evaluations else None,
        }


def serialized(folder, label, arrays):
    path = folder / f"{label}.npz"
    np.savez_compressed(path, **arrays)
    return path.stat().st_size


def stratified_sample(groups, total, seed):
    population = np.bincount(groups)
    protected = np.minimum(population, min(50, total // np.count_nonzero(population)))
    capacity = population - protected
    leftover = total - protected.sum()
    shares = (capacity * leftover / capacity.sum()) if capacity.sum() else np.zeros(capacity.shape)
    take = protected + shares.astype(np.intp)
    short = total - take.sum()
    # Largest fractional remainder, breaking ties in the same order as the dong indices.
    leftover_order = np.argsort(-(shares % 1), kind="stable")
    take[leftover_order[:short]] += 1
    in_group_order = np.argsort(groups, kind="stable")
    offsets = np.concatenate(([0], np.cumsum(population)))
    rng = np.random.default_rng(seed)
    return np.sort(np.concatenate([
        rng.choice(in_group_order[offsets[group]:offsets[group + 1]], size=count, replace=False)
        for group, count in enumerate(take) if count
    ]))


def candidate_set(groups, region_count, designs, sparse_enabled):
    exact = Candidate(groups, region_count)
    sparse = Candidate(groups, region_count, kind=SparseFloodWindows) if sparse_enabled else None
    samples = {}
    population = np.bincount(groups, minlength=region_count + 1)
    for seed in SEEDS if designs else ():
        # "groups" follows stable valid cell IDs in row-major order.
        order = np.random.default_rng(seed).permutation(groups.size)
        for design, rate in designs:
            size = max(1, (groups.size * rate + 50) // 100)
            if design == "uniform":
                positions = np.sort(order[:size])
                samples[design, rate, seed] = Candidate(groups, region_count, positions)
            else:
                positions = stratified_sample(groups, size, seed)
                samples[design, rate, seed] = Candidate(groups, region_count, positions, population=population)
    return exact, sparse, samples


def dense_oracle(rows, width, size):
    totals = np.zeros(size, dtype=np.uint16)
    for packed in rows[-width:]:
        totals += np.unpackbits(packed, count=size)
    return totals


def candidate_resource_metrics(results):
    reference = results["exact"]
    compared = results["sampling"] + ([results["sparse_exact"]] if results["sparse_exact"] else [])
    for measured in compared:
        reduction = 1 - measured["working_array_bytes"] / reference["working_array_bytes"]
        update_ratio = measured["update"]["median_ms"] / reference["update"]["median_ms"]
        query_ratio = (measured["query"]["median_ms"] / reference["query"]["median_ms"]
                       if measured["query"] is not None else None)
        measured.update(memory_reduction=reduction, median_update_time_ratio=update_ratio,
                        median_query_time_ratio=query_ratio)
        measured["passes_resources"] = {
            "resident_memory": reduction >= GATES["min_memory_reduction"],
            "update": update_ratio <= GATES["max_median_time_ratio"],
            "query": query_ratio <= GATES["max_median_time_ratio"] if query_ratio is not None else None,
        }


def summarize(event, output, source, designs, sparse_enabled, temporary):
    directory, run, engine = source
    valid = np.load(directory / "valid.npy")
    size = int(np.count_nonzero(valid))
    if size != 837154:
        raise ValueError("The research experiments require the frozen Seoul-wide grid.")
    map_meta = run["map"]
    grid = regions.dong_index(tuple(map_meta["grid_transform"]), valid.shape, map_meta["grid_crs"])
    dong_codes = [item["code"] for item in regions.catalog().items["dong"]]
    region_count = len(dong_codes)
    groups = grid[valid] + 1
    gauge = np.load(directory / "gauge_map.npy")[valid]
    baseline = FloodPersistence(size, len(run["gauges"]))
    rain_history = RainHistory(len(run["gauges"]))
    exact, sparse, samples = candidate_set(groups, region_count, designs, sparse_enabled)
    candidates = (exact, sparse, *samples.values()) if sparse is not None else (exact, *samples.values())
    errors = {key: {window: Errors() for window in WINDOWS} for key in samples}
    available = {window: 0 for window in WINDOWS}
    updates, series, packed_rows = [], [], []
    oracle_checks, query_snapshots = [], []
    transitions = 0
    prior = np.zeros(size, dtype=bool)
    lengths = np.zeros(size, dtype=np.uint16)
    count = run["scenario"]["interval_count"]
    metrics_path = output / "streams" / run["stream_id"] / "metrics.ndjson"
    metrics = [json.loads(line) for line in metrics_path.read_text(encoding="utf-8").splitlines()]
    if len(metrics) != count:
        raise ValueError("Capture does not have one physical metric record per frame.")
    ended = np.zeros(count + 1, dtype=np.int64)
    dong_peak = np.zeros(region_count, dtype=np.int64)
    last_rain = None
    as_of = parse_utc(run["scenario"]["start"])
    digest = sha256()
    block_ratios = []
    calc = []
    wet = None
    for i in range(count):
        stem = f"{i:05d}"
        meta = history.read_frame(directory, stem)
        as_of += INTERVAL
        if parse_utc(meta["time"]) != as_of:
            raise ValueError(f"{directory.name}/{stem} is not at the next ten-minute boundary.")
        depth = history.load_depth(directory, stem)[valid]
        if not np.isfinite(depth).all():
            raise ValueError(f"{directory.name}/{stem} contains nonfinite depths on valid cells.")
        wet = depth >= FLOOD_DEPTH_M
        packed = np.packbits(wet)
        digest.update(packed)
        packed_rows.append(packed)
        rainfall = np.array(meta["rain_interval_mm"])
        rain_history.add(rainfall)
        hour = rain_history.full_hour_mm()
        start = perf_counter_ns()
        flooded, after_dry = baseline.add(depth, gauge, rainfall, hour)
        updates.append(perf_counter_ns() - start)
        if (metrics[i]["seq"], metrics[i]["gap"], round(metrics[i]["flooded_km2"] / 0.0009)) != (i, False, flooded):
            raise ValueError(f"{stem} float32 snapshot wet count differs from the live physical metric.")
        transitions += int(np.count_nonzero(prior != wet)) if i else 0
        ended_runs = lengths[prior & ~wet]
        ended += np.bincount(ended_runs, minlength=count + 1)
        lengths[~wet] = 0
        lengths[wet] += 1
        prior = wet
        per_dong = np.bincount(groups[wet], minlength=region_count + 1)[1:]
        np.maximum(dong_peak, per_dong, out=dong_peak)
        specified = meta["active_block_ratio"]
        block_ratios.append(specified)
        calc.append(metrics[i]["calculation_seconds"])
        if np.any(rainfall > 0):
            last_rain = i
        series.append({"as_of": meta["time"], "step_weighted_active_block_ratio": specified,
                       "flooded_share_pct": flooded * 100.0 / size,
                       "flooded_after_1h_without_local_rain": after_dry if hour is not None else None})
        # Rotate order by frame so a candidate is not consistently first after
        # loading the mask. Other work and disk I/O are outside the timings.
        ordered = candidates[i % len(candidates):] + candidates[:i % len(candidates)]
        for candidate in ordered:
            start = perf_counter_ns()
            candidate.add(wet)
            candidate.updates.append(perf_counter_ns() - start)
            candidate.peak_nbytes = max(candidate.peak_nbytes, candidate.nbytes)

        for window, threshold in QUERIES:
            if exact.windows.counts(window) is None:
                continue
            available[window] += 1
            queries = {}
            for candidate in ordered:
                start = perf_counter_ns()
                query = candidate.query(window, threshold)
                candidate.queries.append(perf_counter_ns() - start)
                queries[candidate] = query
            truth = queries[exact]
            if sparse is not None:
                np.testing.assert_array_equal(sparse.windows.counts(window), exact.windows.counts(window))
            for key, candidate in samples.items():
                errors[key][window].add(truth, queries[candidate], i + 1, window)
            if i + 1 in (window, window + 1, count):
                reference = dense_oracle(packed_rows, window, size)
                np.testing.assert_array_equal(exact.windows.counts(window), reference)
                for candidate in samples.values():
                    np.testing.assert_array_equal(candidate.windows.counts(window), reference[candidate.positions])
                oracle_checks.append({"frame": i + 1, "window_intervals": window,
                                      "verified_valid_cells": size, "verified_sampling_variants": len(samples)})
            if i + 1 in (window, count):
                query_snapshots.append({"frame": i + 1, "as_of": meta["time"], "window_intervals": window,
                                        "minimum_flooded_intervals": threshold, "global_pct": truth.global_pct,
                                        "positive_dongs": int(np.count_nonzero(truth.shares > 0)),
                                        "top_dongs": [{"code": dong_codes[g], "share_pct": float(truth.shares[g])}
                                                      for g in truth.ranking]})

    if as_of != parse_utc(run["scenario"]["end"]):
        raise ValueError("Capture time does not meet the configured exclusive input end.")
    expected_baseline = dense_oracle(packed_rows, count, size)
    np.testing.assert_array_equal(baseline.wet, expected_baseline)
    prior_6 = np.zeros(size, dtype=np.uint8)
    for packed in packed_rows[-6:]:
        prior_6 = (prior_6 << 1) | np.unpackbits(packed, count=size)
    np.testing.assert_array_equal(baseline.recent, prior_6)
    censored = np.bincount(lengths[lengths > 0], minlength=count + 1)
    ever_wet = int(np.count_nonzero(baseline.wet))
    positive_ever = np.bincount(groups[baseline.wet > 0], minlength=region_count + 1)[1:]
    longest_end = int(lengths.max())
    post_rain = None
    if last_rain is not None:
        trailing = series[last_rain + 1:]
        post_rain = {"last_nonzero_rain_interval_end_utc": series[last_rain]["as_of"],
                     "observed_trailing_intervals": len(trailing),
                     "final_flooded_share_pct": series[-1]["flooded_share_pct"],
                     "wet_cells_at_end": int(np.count_nonzero(lengths)),
                     "longest_observed_streak_at_end_intervals": longest_end,
                     "cells_flooded_at_last_rain_and_still_flooded": int(np.count_nonzero(lengths > len(trailing)))}
    baseline_state = baseline.state()
    measured = {
        "window": event, "run_id": directory.name, "stream_id": run["stream_id"],
        "engine_sha256": engine, "rainfall_sha256": run["scenario"]["rainfall_sha256"],
        "input_sha256": run["conditions"]["input_sha256"], "wet_mask_stream_sha256": digest.hexdigest(),
        "frames": count, "valid_cells": size, "wet_counts_equal_from_live_metrics": count,
        "full_windows": {str(window): available[window] for window in WINDOWS},
        "query_snapshots": query_snapshots, "oracle_checks": oracle_checks,
        "eda": {
            "per_interval": series,
            "ever_flooded_cells": ever_wet,
            "transition_count_between_successive_observations": transitions,
            "transition_rate_per_cell_per_interval_pair": transitions / (size * (count - 1)) if count > 1 else None,
            "ended_flood_streak_intervals": histogram(ended),
            "right_censored_flood_streak_intervals": histogram(censored),
            "post_rain": post_rain,
            "last_active_block_ratio": block_ratios[-1],
            "max_active_block_ratio": max(block_ratios),
            "dong_distribution": [{"code": code, "grid_cells": int(n), "ever_flooded_cells": int(ever),
                                   "peak_instantaneous_flooded_cells": int(peak)}
                                  for code, n, ever, peak in zip(dong_codes, exact.sizes, positive_ever, dong_peak, strict=True)],
        },
        "existing": {
            "supported": ["landmark per-cell flood incidence", "last six per-cell flags", "flooded after local dry hour"],
            "unsupported": ["6-hour window", "12-hour window", "24-hour window"],
            "working_array_bytes": sum(array.nbytes for array in baseline_state.values()),
            "serialized_npz_bytes": serialized(temporary, "landmark", baseline_state),
            "update": timings(updates), "query": None, "verified_landmark_and_last_six": True,
        },
        "physical_calculation_ms_median_from_capture": float(np.median(calc)) * 1000,
        "exact": exact.measurements(temporary, "exact", wet),
        "sparse_exact": sparse.measurements(temporary, "sparse-exact", wet) if sparse is not None else None,
        "sampling": [
            {"design": design, "rate_pct": rate, "seed": seed,
             "sample_ordered_cell_positions_sha256": sha256(candidate.positions.tobytes()).hexdigest(),
             **candidate.measurements(temporary, f"{design}-{rate}-{seed}", wet),
             "errors_by_window": {str(window): errors[design, rate, seed][window].report(dong_codes)
                                  for window in WINDOWS}}
            for (design, rate, seed), candidate in samples.items()
        ],
    }
    candidate_resource_metrics(measured)
    return measured


def sampling_qualification(events, designs):
    options = {}
    for design, rate in designs:
        issues = {}
        for event in events:
            for sample in event["sampling"]:
                if (sample["design"], sample["rate_pct"]) != (design, rate):
                    continue
                problems = [f"resource:{name}" for name, passes in sample["passes_resources"].items()
                            if passes is False]
                for window, error in sample["errors_by_window"].items():
                    if error["passes_accuracy"]:
                        problems.extend(f"{window}:{name}" for name, passes in error["passes_accuracy"].items()
                                        if passes is False)
                if problems:
                    issues[f'{event["window"]}/seed-{sample["seed"]}'] = problems
        options[f"{design}-{rate}%"] = {"eligible": not issues, "rejections": issues}
    return options


def sparse_qualification(events):
    checked = [event for event in events if event["sparse_exact"] is not None]
    issues = {event["window"]: [name for name, passes in event["sparse_exact"]["passes_resources"].items()
                                if passes is False] for event in checked}
    if not checked:
        return None
    return {"eligible": not any(issues.values()), "rejections": {event: problems for event, problems in issues.items()
                                                               if problems}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="ANTIFLOOD_OUTPUT directory with verified TCP runs")
    parser.add_argument("output", type=Path, help="JSON report to produce")
    parser.add_argument("--holdout", type=Path, metavar="SELECTION_JSON",
                        help="Use the independent holdout after freezing the selection report")
    args = parser.parse_args()
    report = {"query_threshold_depth_m": FLOOD_DEPTH_M,
              "queries": [{"intervals": interval, "min_flooded_intervals": threshold} for interval, threshold in QUERIES],
              "sampling_seeds": list(SEEDS), "gates": GATES,
              "runtime": {"platform": platform.platform(), "python": platform.python_version(),
                          "numpy": np.__version__},
              "memory_scope": "Peak owned NumPy arrays including per-candidate sampled positions and dong lookup. "
                              "Transient peak is measured separately with tracemalloc, after one additional update and query.",
              "stratified_allocation": "Up to 50 cells per populated dong and the outside area first, "
                                       "remaining target allocated proportionally to remaining populations. "
                                       "Whole-area values use population weights."
    }
    if args.holdout:
        selection = read_json(args.holdout)
        if ([event["window"] for event in selection["events"]] != list(SELECTION_WINDOWS)
                or selection["gates"] != GATES):
            raise ValueError("Holdout requires the frozen selection results and identical evaluation gates.")
        chosen = selection["selected"]
        designs = ((chosen["design"], chosen["rate_pct"]),) if chosen["algorithm"] == "entity_sampling" else ()
        sparse_enabled = chosen["algorithm"] == "sparse_exact"
        windows = (HOLDOUT,)
        report["selection_report_sha256"] = sha256(args.holdout.read_bytes()).hexdigest()
    else:
        designs = tuple(("uniform", rate) for rate in RATES) + tuple(("stratified", rate) for rate in STRATIFIED_RATES)
        sparse_enabled = True
        windows = SELECTION_WINDOWS
    sources = {event: run_source(args.input, event) for event in windows}
    if len({source[2] for source in sources.values()}) != 1:
        raise ValueError("The source runs have different engine binaries.")
    if args.holdout and sources[HOLDOUT][2] != selection["events"][0]["engine_sha256"]:
        raise ValueError("The holdout run has a different engine binary.")
    with tempfile.TemporaryDirectory(prefix="antiflood-mining-state-") as folder:
        events = [summarize(event, args.input, sources[event], designs, sparse_enabled, Path(folder)) for event in windows]
    options = sampling_qualification(events, designs)
    sparse_result = sparse_qualification(events)
    if not args.holdout:
        eligible = sorted((rate, design) for design, rate in designs if options[f"{design}-{rate}%"]["eligible"])
        if sparse_result["eligible"]:
            chosen = {"algorithm": "sparse_exact"}
        elif eligible:
            rate, design = eligible[0]
            chosen = {"algorithm": "entity_sampling", "rate_pct": rate, "design": design}
        else:
            chosen = {"algorithm": "exact_bit_buffer"}
    report.update(events=events, sampling_qualification=options, sparse_qualification=sparse_result, selected=chosen)
    if args.holdout:
        report["holdout_passed"] = (all(option["eligible"] for option in options.values())
                                    and (sparse_result is None or sparse_result["eligible"]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"selected": chosen, "output": str(args.output), "windows": list(windows)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
