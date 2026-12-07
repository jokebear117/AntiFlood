"""Summarize verified OpenMP trials and render figures from their raw records."""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
from statistics import median, quantiles

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs/results/openmp"
FIGURES = ROOT / "docs/figures"
EVENTS = {"extreme": "Extreme rain", "localized": "Localized rain", "dry": "No rain", "weak": "Light rain"}
MODES = {"fair": ("Fair Reference", "#234b77", "o"), "optimized": ("Optimized", "#b14823", "s")}
SCHEDULES = ("static", "dynamic", "guided")
TIMES = ("calculation_seconds", "native_seconds", "wall_seconds")
PROFILE_COLUMNS = (
    "outflow_assigned_blocks", "outflow_executed_blocks", "outflow_kernel_calls", "wet_kernel_cells",
    "flux_assigned_blocks", "flux_updated_cells", "outflow_barrier_thread_seconds", "flux_barrier_thread_seconds",
)


def read_records(path):
    if path.exists():
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return []


def spread(values):
    values = list(values)
    return {"count": len(values), "median": median(values), "min": min(values), "max": max(values)}


def interval_statistics(run, name):
    samples = [row[name] for row in run["intervals"]]
    return median(samples), quantiles(samples, n=20, method="inclusive")[-1] if len(samples) > 1 else samples[0]


def nominal_engine_gbs(row):
    """Source-level proxy for selected arrays, with no cache or write-allocate model."""
    run = row["run"]
    # Source scan: cell index, rain, and depth. Outflow: cell index, own depth, four zeroed flux slots.
    # Flux: cell index, four neighbour indices, read/write depth, and read maximum depth.
    # Extra wet-cell stencil reads, flux reads, reductions, and conditional stores are omitted.
    byte_count = (20 * run["step_count"] * run["valid_cell_count"] + 44 * run["cumulative_cell_updates"]
                  + 44 * run["cumulative_flux_updates"])
    return byte_count / row["native_seconds"] / 1e9


def summarize_timing(trials):
    result = {name: spread(row[name] for row in trials) for name in TIMES}
    for name in TIMES[:2]:
        interval_times = [interval_statistics(row, name) for row in trials]
        for index, percentile in enumerate((50, 95)):
            result[f"interval_{name}_p{percentile}"] = spread(values[index] for values in interval_times)
    result.update({
        "intervals": len(trials[0]["intervals"]),
        "steps": trials[0]["run"]["step_count"],
        "nominal_engine_GB_s": spread(nominal_engine_gbs(row) for row in trials),
        "outside_native_in_calculation_seconds": spread(
            row["calculation_seconds"] - row["native_seconds"] for row in trials
        ),
        "outside_calculation_in_wall_seconds": spread(row["wall_seconds"] - row["calculation_seconds"] for row in trials),
        "intervals_per_wall_second": spread(len(row["intervals"]) / row["wall_seconds"] for row in trials),
        "simulated_steps_per_calculation_second": spread(
            row["run"]["step_count"] / row["calculation_seconds"] for row in trials
        ),
        "outflow_kernel_calls": spread(row["run"]["cumulative_cell_updates"] for row in trials),
        "flux_updated_cells": spread(row["run"]["cumulative_flux_updates"] for row in trials),
        "step_weighted_active_block_ratio": spread(row["run"]["step_weighted_active_block_ratio"] for row in trials),
    })
    return result


def summarize_profile(trials):
    counts = [dict(zip(PROFILE_COLUMNS, zip(*row["profile"], strict=True), strict=True)) for row in trials]
    result = {}
    for column in PROFILE_COLUMNS:
        values = [run[column] for run in counts]
        totals = [sum(team) for team in values]
        result[column] = {"total": spread(totals)}
        ratios = [max(team) / (sum(team) / len(team)) for team in values if sum(team) > 0]
        if ratios:
            result[column]["max_over_mean"] = spread(ratios)
        if column.endswith("barrier_thread_seconds"):
            result[column]["mean_us_per_thread_step"] = spread(
                total * 1e6 / (row["threads"] * row["run"]["step_count"])
                for total, row in zip(totals, trials, strict=True)
            )
    return result


def with_scaling_metrics(rows):
    index = {(row["window"], row["mode"], row["threads"]): row for row in rows}
    for row in rows:
        event, mode, threads = (row[key] for key in ("window", "mode", "threads"))
        baseline = index.get((event, mode, 1))
        two_threads = index.get((event, mode, 2))
        fair = index.get((event, "fair", threads))
        row["scaling"] = {}
        for name in TIMES:
            elapsed = row[name]["median"]
            metrics = row["scaling"][name] = {}
            if baseline:
                speedup = baseline[name]["median"] / elapsed
                metrics.update(speedup=speedup, parallel_efficiency=speedup / threads)
                if threads > 1:
                    metrics["karp_flatt"] = (1 / speedup - 1 / threads) / (1 - 1 / threads)
                if two_threads:
                    # Illustrative Amdahl curve fitted at p=2, where e(2) = 2*T(2)/T(1) - 1.
                    fitted_fraction = 2 * two_threads[name]["median"] / baseline[name]["median"] - 1
                    if 0 <= fitted_fraction <= 1:
                        metrics["amdahl_speedup_from_p2"] = 1 / (fitted_fraction + (1 - fitted_fraction) / threads)
            if mode == "optimized" and fair:
                metrics["block_skipping_time_reduction"] = 1 - elapsed / fair[name]["median"]


def summarize(runs, triad):
    groups = defaultdict(list)
    unverified = []
    rejected = []
    seen = set()
    for row in runs:
        keys = ("experiment", "window", "mode", "threads", "schedule")
        key = tuple(row[name] for name in keys)
        identity = dict(zip(keys, key), repeat=row["repeat"])
        if row["verified"] is not True:
            unverified.append(identity)
            continue
        experiment = row["experiment"]
        if experiment not in ("scaling", "scheduling", "profile"):
            continue
        if experiment == "profile":
            stream = row["stream"]
            if stream.get("ac_power_before") is not True or stream.get("ac_power_after") is not True:
                rejected.append(dict(identity, reason="profile AC status unconfirmed"))
                continue
        elif row.get("timing_valid") is not True:
            rejected.append(dict(identity, reason="timing not accepted by experiment runner"))
            continue
        trial = (*key, row["repeat"])
        if trial in seen:
            raise ValueError(f"Duplicate accepted trial: {trial}")
        seen.add(trial)
        groups[key].append(row)

    summary = {"scaling": [], "scheduling": [], "profile": [], "triad": [], "unverified": unverified,
               "rejected": rejected}
    for (experiment, window, mode, threads, schedule), trials in sorted(groups.items()):
        if experiment == "profile":
            stats = {"work": summarize_profile(trials)}
        else:
            stats = summarize_timing(trials)
        summary[experiment].append(dict(window=window, mode=mode, threads=threads, schedule=schedule,
                                        repeats=len(trials), **stats))
    with_scaling_metrics(summary["scaling"])
    dynamic = {(row["window"], row["mode"], row["threads"]): row for row in summary["scheduling"]
               if row["schedule"] == "dynamic"}
    for row in summary["scheduling"]:
        baseline = dynamic.get((row["window"], row["mode"], row["threads"]))
        if baseline:
            row["time_reduction_vs_dynamic"] = {
                name: 1 - row[name]["median"] / baseline[name]["median"] for name in TIMES
            }

    by_team = defaultdict(list)
    sizes = set()
    for row in triad:
        trial = ("triad", row["requested_threads"], row["repeat"])
        identity = dict(experiment=trial[0], threads=trial[1], repeat=trial[2])
        if row.get("ac_power_before") is not True or row.get("ac_power_after") is not True:
            rejected.append(dict(identity, reason="Triad AC status unconfirmed"))
            continue
        seconds = row["sample_seconds"]
        if (row["threads"] != row["requested_threads"] or row["mismatches"] != 0 or not seconds
                or not all(math.isfinite(sec) and sec > 0 for sec in seconds)
                or row["elements"] <= 0 or row["bytes_per_sample"] != row["elements"] * 24):
            rejected.append(dict(identity, reason="invalid Triad result"))
            continue
        if trial in seen:
            raise ValueError(f"Duplicate accepted trial: {trial}")
        seen.add(trial)
        by_team[row["threads"]].append(row)
        sizes.add((row["elements"], len(seconds)))
    if len(sizes) > 1:
        raise ValueError("Triad trials used different array sizes or sample counts")
    for threads, trials in sorted(by_team.items()):
        gbs = spread(row["bytes_per_sample"] / 1e9 * median(1 / sec for sec in row["sample_seconds"])
                     for row in trials)
        summary["triad"].append({"threads": threads, "repeats": len(trials), "GB_s": gbs})
    if summary["triad"] and summary["triad"][0]["threads"] == 1:
        baseline = summary["triad"][0]["GB_s"]["median"]
        for row in summary["triad"]:
            row["relative_throughput"] = row["GB_s"]["median"] / baseline
    return summary


def save(fig, directory, name):
    directory.mkdir(parents=True, exist_ok=True)
    fig.savefig(directory / name, dpi=180, facecolor="white")
    plt.close(fig)


def series(ax, x, values, label, color, marker, linestyle="-"):
    mid = [value["median"] for value in values]
    edges = [[value["median"] - value["min"] for value in values],
             [value["max"] - value["median"] for value in values]]
    ax.errorbar(x, mid, yerr=edges, marker=marker, color=color, label=label, capsize=3, linestyle=linestyle)


def style_threads(ax, rows):
    ax.set_xticks(sorted({row["threads"] for row in rows}))
    ax.set_xlabel("OpenMP threads")
    ax.set_ylim(bottom=0)


def repeats_caption(rows, expected=3):
    counts = {r["repeats"] for r in rows}
    if counts == {expected}:
        runs = "run" if expected == 1 else "runs"
        return f"{expected} {runs} per plotted condition"
    if counts:
        return f"{', '.join(map(str, sorted(counts)))} runs per plotted condition (target {expected})"
    return "No accepted runs"


def runtime_figure(rows, directory):
    windows = [window for window in EVENTS if any(row["window"] == window for row in rows)]
    if not windows:
        return
    fig, axes = plt.subplots(2, len(windows), figsize=(4.2 * len(windows), 6.9), squeeze=False, layout="constrained")
    for col, window in enumerate(windows):
        condition = [row for row in rows if row["window"] == window]
        axes[0, col].set_title(f"{EVENTS[window]} ({condition[0]['intervals']} intervals)", loc="left", fontweight="bold")
        for index, (name, ylabel) in enumerate((("calculation_seconds", "Physics time (s)"),
                                                  ("wall_seconds", "End-to-end time (s)"))):
            ax = axes[index, col]
            for mode, (label, color, marker) in MODES.items():
                trials = [row for row in condition if row["mode"] == mode]
                if trials:
                    series(ax, [r["threads"] for r in trials], [r[name] for r in trials], label, color, marker)
            ax.set_ylabel(ylabel)
            style_threads(ax, condition)
    axes[0, 0].legend(loc="best")
    fig.suptitle(f"Runtime by thread count\nMedians and observed ranges, {repeats_caption(rows)}", fontweight="bold")
    save(fig, directory, "openmp-runtime.png")


def scaling_figure(rows, directory):
    extreme = [row for row in rows if row["window"] == "extreme"
               and "speedup" in row["scaling"]["calculation_seconds"]]
    if not extreme:
        return
    fig, axes = plt.subplots(1, 2, figsize=(10.2, 4.2), layout="constrained")
    for ax, metric, label in zip(axes, ("speedup", "parallel_efficiency"),
                                 ("Speedup vs own 1-thread run", "Parallel efficiency"), strict=True):
        counts = sorted({row["threads"] for row in extreme})
        target = counts if metric == "speedup" else [1] * len(counts)
        ax.plot(counts, target, linestyle="--", color="#68727d", label="Ideal linear scaling")
        for mode, (name, color, marker) in MODES.items():
            trials = [row for row in extreme if row["mode"] == mode]
            if trials:
                ax.plot([r["threads"] for r in trials], [r["scaling"]["calculation_seconds"][metric] for r in trials],
                        label=name, color=color, marker=marker)
        ax.set_ylabel(label)
        style_threads(ax, extreme)
    axes[1].yaxis.set_major_formatter(PercentFormatter(1))
    axes[0].legend(loc="best")
    fig.suptitle(f"Extreme rain strong scaling from median physics times\n{repeats_caption(extreme)}", fontweight="bold")
    save(fig, directory, "openmp-scaling.png")


def scheduling_figure(timing, profiles, directory):
    windows = [window for window in EVENTS if any(row["window"] == window for row in timing)]
    if not windows:
        return
    fig, axes = plt.subplots(2, len(windows), figsize=(6.0 * len(windows), 6.8), squeeze=False, layout="constrained")
    for col, window in enumerate(windows):
        event_timing = [row for row in timing if row["window"] == window]
        event_profiles = [row for row in profiles if row["window"] == window]
        counts = sorted({row["threads"] for row in event_timing})
        configs = [(threads, schedule) for threads in counts for schedule in SCHEDULES]
        axes[0, col].set_title(f"{EVENTS[window]} ({event_timing[0]['intervals']} intervals)", loc="left", fontweight="bold")
        for idx, (data, duration) in enumerate(((event_timing, True), (event_profiles, False))):
            ax = axes[idx, col]
            for shift, (mode, (label, color, marker)) in enumerate(MODES.items()):
                index = {(row["threads"], row["schedule"]): row for row in data if row["mode"] == mode}
                positions, values = [], []
                for pos, config in enumerate(configs):
                    if config not in index:
                        continue
                    row = index[config]
                    value = (row["calculation_seconds"] if duration
                             else row["work"]["wet_kernel_cells"].get("max_over_mean"))
                    if value:
                        positions.append(pos + (shift - 0.5) * 0.25)
                        values.append(value)
                if values:
                    series(ax, positions, values, label, color, marker, linestyle="none")
            for group in range(1, len(counts)):
                ax.axvline(group * len(SCHEDULES) - 0.5, color="#cfd5dc", lw=1)
            ax.set_xticks(range(len(configs)), [f"{s.capitalize()}\n{p} threads" for p, s in configs])
            ax.grid(axis="x", visible=False)
            if duration:
                ax.set_ylabel("Physics time (s)")
                ax.set_ylim(bottom=0)
            else:
                ax.set_ylabel("Outflow cells ≥ 1 mm\nmax / mean across threads")
                ax.axhline(1, color="#68727d", ls="--", lw=0.8)
                ax.set_ylim(bottom=0.95)
                if not event_profiles:
                    ax.text(0.5, 0.5, "No verified profile", transform=ax.transAxes, ha="center")
    axes[0, 0].legend(loc="best")
    fig.suptitle(f"Scheduling and outflow workload\nChunk 4 (guided minimum), {repeats_caption(timing)}\n"
                 f"Work counts from separate profiling, {repeats_caption(profiles, expected=1)}",
                 fontweight="bold")
    save(fig, directory, "openmp-scheduling.png")


def bandwidth_figure(rows, triad, directory):
    if not triad:
        return
    extreme = [row for row in rows if row["window"] == "extreme"]
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.4), layout="constrained")
    threads = [row["threads"] for row in triad]
    series(axes[0], threads, [row["GB_s"] for row in triad], "Triad measured", "#31423c", "D")
    if "relative_throughput" in triad[0]:
        axes[1].plot(threads, [row["relative_throughput"] for row in triad], marker="D", color="#31423c",
                     label="Triad relative throughput")
    for mode, (name, color, marker) in MODES.items():
        trials = [row for row in extreme if row["mode"] == mode]
        if trials:
            series(axes[0], [row["threads"] for row in trials], [row["nominal_engine_GB_s"] for row in trials],
                   f"{name} estimate", color, marker, linestyle="--")
        scaling = [row for row in trials if "speedup" in row["scaling"]["native_seconds"]]
        if scaling:
            axes[1].plot([row["threads"] for row in scaling],
                         [row["scaling"]["native_seconds"]["speedup"] for row in scaling], color=color,
                         marker=marker, label=f"{name} native speedup")
    axes[0].set_ylabel("Nominal throughput (GB/s)")
    axes[1].set_ylabel("Throughput relative to 1 thread")
    for ax in axes:
        style_threads(ax, extreme + triad)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(loc="best")
    fig.suptitle(f"STREAM Triad-style probe and extreme rain engine scaling\nTriad {repeats_caption(triad)}. "
                 "Engine byte rates estimate selected array accesses.", fontweight="bold")
    save(fig, directory, "openmp-bandwidth.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=RESULTS, help="directory containing runs.jsonl and triad.jsonl")
    parser.add_argument("--figures", type=Path, default=FIGURES, help="figure output directory")
    args = parser.parse_args()
    runs, triad = (read_records(args.results / name) for name in ("runs.jsonl", "triad.jsonl"))
    if not runs and not triad:
        parser.error("no OpenMP run records found")
    summary = summarize(runs, triad)
    (args.results / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.color": "#e4e9ef", "axes.axisbelow": True})
    runtime_figure(summary["scaling"], args.figures)
    scaling_figure(summary["scaling"], args.figures)
    scheduling_figure(summary["scheduling"], summary["profile"], args.figures)
    bandwidth_figure(summary["scaling"], summary["triad"], args.figures)


if __name__ == "__main__":
    main()
