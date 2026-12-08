"""Sustainable input period of Fair Reference and Optimized on the frozen input (RQ3, run in WSL).

    ANTIFLOOD_OUTPUT=<out> python scripts/rate-experiment.py run
    ANTIFLOOD_OUTPUT=<out> python scripts/rate-experiment.py report --out docs/results/input-rate

Fixed before the first measurement, after an independent review of the design (the analysis may not change after it):

A. Live TCP. The frozen "extreme" window (2022-08-07 22:10 to 08-08 23:10 KST, 150 inputs, from depth 0) is replayed
   with a frame stored for every input, as the dashboard does, 4 threads, 16x16 blocks, queue 4, flood windows on.
   Periods 4 s (once, a reference where both modes are expected to keep up) and 2, 1.5, 1, 0.5 s (three repeats each).
   The mode order alternates by run. Before each run the page cache is synced and the CPU idles 20 s; CPU clock is
   recorded. A run is excluded only when the laptop left AC power or one input has over 10 s of wall time that
   calculation and storage do not explain (a host suspend); excluded runs are kept in excluded.jsonl and measured
   again. Reported per mode and period over the repeats (minimum, median, maximum): deadline-miss rate (published
   minus scheduled send over the period), latency p50, p95 and maximum, and the longest producer send wait (the
   backlog). The queue maximum is not a result: it saturates at 4 once a mode falls behind.

B. Queue model. One consumer serves inputs in order and never idles while work waits, so the producer blocks only
   when the consumer is busy and the publication time of input i is the unbounded-queue Lindley recursion
       done_i = max(scheduled_i + transit, done_(i-1)) + service_i
   where service_i is published minus dequeued, and transit the median dequeued minus scheduled, both taken from the
   4 s run of the same mode. The model is accepted only if, for every mode and every faster period, the median over
   repeats meets all three: p95 of the absolute error of published minus scheduled per input at most max(0.1 s,
   25% of the period), deadline-miss rate within 3 percentage points, latency p95 within 15%. The overhead term may
   not be refitted after seeing the faster runs. If the model fails, C is not reported.

C. The year. The model is applied to the 8,375 storm inputs of 2022 (results/all-storms/storms.jsonl, first pass,
   physics time per input), each storm from an empty queue and depth 0, with service = physics time + overhead in
   two variants: no overhead (lower bound, no frames stored) and the largest overhead (service minus physics time)
   seen in the mode's A runs (upper bound). Periods 0.01 to 3 s in 0.01 s steps. For each mode and variant: the
   shortest period from which every longer period keeps the yearly miss rate at or under 1% and 5%, keeps the worst
   storm at or under 5%, and misses nothing. Primary metrics are the worst storm and the maximum latency, since a
   yearly rate can hide one extreme storm. Dry hours between storms are not counted, and starting every storm dry
   favours Optimized; inputs far from the extreme window are outside the range A validated.

Refutation. The claim that Optimized sustains a shorter input period than Fair Reference is withdrawn if
  (a) with the upper-bound overhead, Optimized's shortest period for a yearly miss rate of 1% is not at most 0.8 times
      Fair Reference's, or
  (b) no period in A has all three Optimized repeats with no miss and all three Fair Reference repeats over 5%.
Expectation written before measuring: the longest single input is about the same in both modes (1.76 s and 1.65 s
in the all-storms run), so under the miss-nothing criterion the two shortest periods should be close.
"""

import argparse
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from statistics import median

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("stream_experiment", ROOT / "scripts/stream-experiment.py")
se = importlib.util.module_from_spec(spec)
spec.loader.exec_module(se)

FOLDER = se.OUTPUT / "experiments" / "input-rate"
RECORDS = FOLDER / "runs.jsonl"
EXCLUDED = FOLDER / "excluded.jsonl"
MODES = ("fair", "optimized")
WINDOW = "extreme"
REFERENCE_PERIOD = 4.0
PLAN = [(REFERENCE_PERIOD, 1)] + [(period, repeat) for repeat in (1, 2, 3) for period in (2.0, 1.5, 1.0, 0.5)]
COOLDOWN_SECONDS = 20
SUSPEND_SECONDS = 10
ALL_STORMS = ROOT / "docs/results/all-storms/storms.jsonl"
GRID = np.round(np.arange(0.01, 3.0001, 0.01), 2)


def identity():
    return {"git_commit": se.git_commit(), "git_dirty": se.git_dirty(), "source_sha256": se.source_digest()}


def cpu_mhz():
    try:
        values = [float(line.split(":")[1]) for line in Path("/proc/cpuinfo").read_text().splitlines()
                  if line.startswith("cpu MHz")]
        return {"min": min(values), "max": max(values)} if values else None
    except OSError:
        return None


def per_input(row):
    series = [s for s in se.intervals(row["stream_id"]) if not s["gap"]]
    return [{"scheduled": s["scheduled_at"], "dequeued": s["dequeued_at"], "published": s["published_at"],
             "calculation": s["calculation_seconds"], "storage": s["storage_seconds"],
             "put_wait": s["put_wait_seconds"], "steps": s["steps"]} for s in series]


def suspended(inputs):
    return max(i["published"] - i["dequeued"] - i["calculation"] - i["storage"] for i in inputs) > SUSPEND_SECONDS


def same_arrays(first, second):
    folders = [se.OUTPUT / "frames" / run for run in (first, second)]
    last = sorted(p.name for p in folders[0].glob("[0-9]*.npz"))[-1]
    for name in (last, "maximum.npz"):
        with np.load(folders[0] / name) as a, np.load(folders[1] / name) as b:
            keys = [k for k in a.files if k != "block_state"]
            if any(a[k].tobytes() != b[k].tobytes() for k in keys):
                return False
    return True


def run():
    start_identity = identity()
    if start_identity["git_dirty"] is not False:
        raise RuntimeError("Commit the source first so the measurement is tied to one revision.")
    FOLDER.mkdir(parents=True, exist_ok=True)
    done = set()
    if RECORDS.exists():
        done = {(r["period"], r["repeat"]) for r in map(json.loads, RECORDS.read_text(encoding="utf-8").splitlines())}
    (FOLDER / "environment.json").write_text(json.dumps(se.environment(), indent=1, default=str), encoding="utf-8")
    for index, (period, repeat) in enumerate(PLAN):
        if (period, repeat) in done:
            continue
        order = MODES if index % 2 == 0 else MODES[::-1]
        results = {}
        for mode in order:
            while True:
                subprocess.run(["sync"], check=False)
                time.sleep(COOLDOWN_SECONDS)
                clock = cpu_mhz()
                row = se.stream_run(WINDOW, mode, 600 / period, 1)
                inputs = per_input(row)
                if all((row["ac_power_before"], row["ac_power_after"])) and not suspended(inputs):
                    break
                with EXCLUDED.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"period": period, "repeat": repeat, "mode": mode, "inputs": inputs,
                                             "ac_power": [row["ac_power_before"], row["ac_power_after"]]}) + "\n")
                cleanup(row)
            results[mode] = {"row": row, "inputs": inputs, "cpu_mhz_before": clock, "cpu_mhz_after": cpu_mhz()}
        if identity() != start_identity:
            raise RuntimeError("Source changed during timing.")
        record = {"period": period, "repeat": repeat, "order": list(order),
                  "arrays_identical": same_arrays(results["fair"]["row"]["run_ids"][-1],
                                                  results["optimized"]["row"]["run_ids"][-1]),
                  "steps_equal": [i["steps"] for i in results["fair"]["inputs"]]
                  == [i["steps"] for i in results["optimized"]["inputs"]],
                  "measured_at": time.time(), **start_identity}
        for mode in MODES:
            row = results[mode]["row"]
            record[mode] = {"stream_id": row["stream_id"], "run_ids": row["run_ids"],
                            "rainfall_sha256": row["rainfall_sha256"], "inputs": results[mode]["inputs"],
                            "cpu_mhz_before": results[mode]["cpu_mhz_before"],
                            "cpu_mhz_after": results[mode]["cpu_mhz_after"]}
        for mode in MODES:
            cleanup(results[mode]["row"])
        with RECORDS.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        print(period, repeat, {m: round(miss_rate(record[m]["inputs"], period), 3) for m in MODES},
              record["arrays_identical"], flush=True)


def cleanup(row):
    for run_id in row["run_ids"]:
        shutil.rmtree(se.OUTPUT / "frames" / run_id, ignore_errors=True)
        shutil.rmtree(se.OUTPUT / "runs" / run_id, ignore_errors=True)
    shutil.rmtree(se.OUTPUT / "streams" / row["stream_id"], ignore_errors=True)


def latencies(inputs):
    return np.array([i["published"] - i["scheduled"] for i in inputs])


def miss_rate(inputs, period):
    return float(np.mean(latencies(inputs) > period))


def lindley(service, period, transit):
    """Publication time minus scheduled send time of each input sent every `period` seconds."""
    done, latency = -np.inf, np.empty(len(service))
    for i, s in enumerate(service):
        scheduled = i * period
        done = max(scheduled + transit, done) + s
        latency[i] = done - scheduled
    return latency


def shortest(values, limit):
    """Shortest grid period from which every longer period meets the limit, or None if even 3 s does not."""
    failing = np.nonzero(np.asarray(values) > limit)[0]
    if not len(failing):
        return float(GRID[0])
    return float(GRID[failing[-1] + 1]) if failing[-1] + 1 < len(GRID) else None


def spread(values):
    return {"min": float(min(values)), "median": float(median(values)), "max": float(max(values))}


def report(out):
    records = [json.loads(line) for line in RECORDS.read_text(encoding="utf-8").splitlines()]
    excluded = len(EXCLUDED.read_text(encoding="utf-8").splitlines()) if EXCLUDED.exists() else 0
    reference = {r["period"]: r for r in records}[REFERENCE_PERIOD]
    periods = sorted({r["period"] for r in records}, reverse=True)
    live = {}
    for mode in MODES:
        for period in periods:
            runs = [r[mode]["inputs"] for r in records if r["period"] == period]
            live[f"{mode} {period}"] = {
                "runs": len(runs),
                "miss_rate": spread([miss_rate(x, period) for x in runs]),
                "latency_p50_s": spread([float(np.percentile(latencies(x), 50)) for x in runs]),
                "latency_p95_s": spread([float(np.percentile(latencies(x), 95)) for x in runs]),
                "latency_max_s": spread([float(latencies(x).max()) for x in runs]),
                "send_wait_max_s": spread([max(i["put_wait"] for i in x) for x in runs]),
                "calculation_max_s": spread([max(i["calculation"] for i in x) for x in runs]),
                "storage_median_s": spread([float(median(i["storage"] for i in x)) for x in runs]),
            }

    model, overhead_max = {}, {}
    for mode in MODES:
        base = reference[mode]["inputs"]
        service = np.array([i["published"] - i["dequeued"] for i in base])
        transit = float(median(i["dequeued"] - i["scheduled"] for i in base))
        overhead_max[mode] = max(max(i["published"] - i["dequeued"] - i["calculation"] for i in r[mode]["inputs"])
                                 for r in records)
        for period in periods:
            if period == REFERENCE_PERIOD:
                continue
            predicted = lindley(service, period, transit)
            errors, miss_diffs, p95_errors = [], [], []
            for r in (r for r in records if r["period"] == period):
                measured = latencies(r[mode]["inputs"])
                errors.append(float(np.percentile(np.abs(predicted - measured), 95)))
                miss_diffs.append(abs(float(np.mean(predicted > period)) - float(np.mean(measured > period))))
                p95_errors.append(abs(np.percentile(predicted, 95) / np.percentile(measured, 95) - 1))
            entry = {"abs_error_p95_s": median(errors), "miss_rate_difference": median(miss_diffs),
                     "latency_p95_relative_error": float(median(p95_errors)),
                     "predicted_miss_rate": float(np.mean(predicted > period))}
            entry["accepted"] = bool(entry["abs_error_p95_s"] <= max(0.1, 0.25 * period)
                                     and entry["miss_rate_difference"] <= 0.03
                                     and entry["latency_p95_relative_error"] <= 0.15)
            model[f"{mode} {period}"] = entry
    model_accepted = all(e["accepted"] for e in model.values())

    year = None
    if model_accepted:
        storms = [json.loads(line) for line in ALL_STORMS.read_text(encoding="utf-8").splitlines()]
        year = {}
        for mode in MODES:
            transit = float(median(i["dequeued"] - i["scheduled"] for i in reference[mode]["inputs"]))
            for variant, extra in (("physics only", 0.0), ("largest overhead", overhead_max[mode])):
                yearly, worst, latency_max = [], [], []
                for period in GRID:
                    misses, count, storm_rates, storm_max = 0, 0, [], 0.0
                    for storm in storms:
                        lat = lindley(np.array(storm[mode]["interval_seconds"]) + extra, period, transit)
                        missed = int(np.count_nonzero(lat > period))
                        misses, count = misses + missed, count + len(lat)
                        storm_rates.append(missed / len(lat))
                        storm_max = max(storm_max, float(lat.max()))
                    yearly.append(misses / count)
                    worst.append(max(storm_rates))
                    latency_max.append(storm_max)

                year[f"{mode} {variant}"] = {
                    "overhead_s": extra,
                    "shortest_period_yearly_1pct_s": shortest(yearly, 0.01),
                    "shortest_period_yearly_5pct_s": shortest(yearly, 0.05),
                    "shortest_period_worst_storm_5pct_s": shortest(worst, 0.05),
                    "shortest_period_no_miss_s": shortest(yearly, 0.0),
                    "curve": [{"period_s": float(p), "yearly_miss_rate": y, "worst_storm_miss_rate": w,
                               "latency_max_s": m} for p, y, w, m in zip(GRID, yearly, worst, latency_max)],
                }

    clean_a = [p for p in periods if p != REFERENCE_PERIOD
               and live[f"optimized {p}"]["miss_rate"]["max"] == 0 and live[f"fair {p}"]["miss_rate"]["min"] > 0.05]
    refutation = {"live_separating_periods": clean_a, "b_withdrawn": not clean_a}
    if year:
        fair = year["fair largest overhead"]["shortest_period_yearly_1pct_s"]
        optimized = year["optimized largest overhead"]["shortest_period_yearly_1pct_s"]
        refutation["a_ratio"] = optimized / fair
        refutation["a_withdrawn"] = not optimized <= 0.8 * fair

    clocks = [r[m][k]["min"] for r in records for m in MODES for k in ("cpu_mhz_before", "cpu_mhz_after") if r[m][k]]
    summary = {
        "runs": len(records), "excluded_runs": excluded,
        "all_arrays_identical": all(r["arrays_identical"] for r in records),
        "all_steps_equal": all(r["steps_equal"] for r in records),
        "single_revision": len({(r["git_commit"], r["source_sha256"]) for r in records}) == 1,
        "cpu_mhz_min": spread(clocks) if clocks else None,
        "live": live, "model": model, "model_accepted": model_accepted, "overhead_max_s": overhead_max,
        "year": {k: {kk: vv for kk, vv in v.items() if kk != "curve"} for k, v in (year or {}).items()},
        "refutation": refutation,
    }
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("runs.jsonl", "excluded.jsonl", "environment.json"):
        if (FOLDER / name).exists():
            shutil.copy2(FOLDER / name, out / name)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    if year:
        (out / "year_curves.json").write_text(json.dumps({k: v["curve"] for k, v in year.items()}), encoding="utf-8")
        plot(year, out / "year_miss_rate.png")
    print(json.dumps(summary, indent=1))


def plot(year, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(7, 4), dpi=150)
    styles = {"fair": "#7f7f7f", "optimized": "#1f1f1f"}
    for key, value in year.items():
        mode, variant = key.split(" ", 1)
        curve = value["curve"]
        ax.plot([c["period_s"] for c in curve], [c["yearly_miss_rate"] * 100 for c in curve], color=styles[mode],
                ls="-" if variant == "largest overhead" else ":", label=f"{mode.capitalize()}, {variant}")
    ax.set_xlabel("Input period (s)")
    ax.set_ylabel("Inputs published after the next input (%)")
    ax.set_title("Modelled deadline misses over the 8,375 storm inputs of 2022")
    ax.set_xlim(0, 3)
    ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("run", "report"))
    parser.add_argument("--out", default="docs/results/input-rate")
    args = parser.parse_args()
    run() if args.command == "run" else report(args.out)
