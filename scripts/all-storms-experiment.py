"""Fair Reference against Optimized on every storm candidate of the frozen input (run in WSL).

    ANTIFLOOD_OUTPUT=<out> python scripts/all-storms-experiment.py run
    ANTIFLOOD_OUTPUT=<out> python scripts/all-storms-experiment.py repeat
    ANTIFLOOD_OUTPUT=<out> python scripts/all-storms-experiment.py report --out docs/results/all-storms

The five representative events were chosen by type, and four of them leave almost no water on the grid. This
experiment removes that choice: the population is the fixed list dataset-audit/frozen_event_windows.csv (211 storms
split by three dry hours at all 47 gauges, made before any timing). Each storm is replayed over TCP from its first
rain to three hours after its last rain, or to the next rain if that comes sooner, from depth 0, with the facility
drainage, open boundary, 4 threads and 16x16 blocks of the representative runs. Both modes run once per storm and the
order alternates by storm. Only the last frame is stored; it and the event maximum depth must be byte-identical
between the modes, after which the frames are deleted.

Fixed before the first measurement, after an independent review of the design (the analysis may not change after it):
- Update time: the physics time of each 10-minute input, as p50, p95 and maximum over all inputs of all storms, per
  mode. This is the quantity the research question asks about (how fast one input updates Seoul).
- Per-storm reduction 1 - T_optimized / T_fair: median, quartiles, minimum, the number of storms where Optimized was
  slower, and a bootstrap 95% interval of the median over storms (10,000 resamples, seed 0). Storms whose Fair time
  is under 1 s are also reported separately, since timer and setup noise dominate them.
- Total reduction 1 - sum(T_optimized) / sum(T_fair), with a bootstrap interval; it is dominated by the heaviest storms.
- Per-storm reduction by step-weighted active block ratio: 0-10%, 10-30%, over 30%.
- Order and drift: mean reduction when Fair ran first against Optimized first, and in the first against second half of
  the run.
- Repeats: `repeat` runs the 15 storms with the longest Fair time and every storm whose reduction was under 10% two
  more times in alternating order; the report uses the median of the three runs for those storms.
- Refutation: the representative claim (about 80% less time when little water is left, about 27% in the extreme
  storm) is withdrawn if the total reduction is under 50%, or if Optimized is slower in more than 5% of the storms
  whose Fair time is at least 1 s.
- Expectation written before measuring: the median reduction is near the 78 to 83% of the sparse representative
  events, and the total is lower because a few heavy storms dominate the time.
- Stated limits: each storm starts from depth 0, so water left by an earlier storm is not carried over and active
  ratios are optimistic for clustered storms. Windows end three hours after the rain or at the next rain while water
  may remain; the Seoul area still at 5 cm or more in the last input is recorded for each storm.
- A storm measured while the laptop was not on AC power is not recorded and is measured again on the next run.
"""

import argparse
import csv
from datetime import datetime, timedelta
import hashlib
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

CANDIDATES = ROOT / "dataset-audit/frozen_event_windows.csv"
FOLDER = se.OUTPUT / "experiments" / "all-storms"
RECORDS = FOLDER / "storms.jsonl"
MODES = ("fair", "optimized")
FOLLOW_UP = timedelta(hours=3)
SHORT_FAIR_SECONDS = 1.0
REPEATS = FOLDER / "repeats.jsonl"
REPEAT_HEAVIEST = 15
REPEAT_BELOW = 0.10


def storms():
    rows = list(csv.DictReader(CANDIDATES.open(encoding="utf-8")))
    result = []
    for row in rows:
        start = datetime.fromisoformat(row["start_kst"])
        end = min(datetime.fromisoformat(row["rain_end_exclusive_kst"]) + FOLLOW_UP,
                  datetime.fromisoformat(row["dry_followup_end_exclusive_kst"]))
        result.append({"period": int(row["period"]), "start": start, "end": end,
                       "intervals": int((end - start) / timedelta(minutes=10)),
                       "peak_60min_mm": float(row["peak_60min_mm"]),
                       "mean_wet_station_fraction": float(row["mean_wet_station_fraction"])})
    return result


def stream(storm, mode):
    env = {**se.os.environ, "ANTIFLOOD_OUTPUT": str(se.OUTPUT)}
    consumer = subprocess.Popen([se.PYTHON, "-m", "antiflood.consumer", "--mode", mode, "--queue", "4",
                                 "--threads", "4", "--save-every", str(storm["intervals"]), "--port", "0",
                                 "--block-cells", "16", "--drainage-scale", "1", "--no-flood-windows"],
                                cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    try:
        ready = json.loads(consumer.stdout.readline())
        producer = subprocess.run([se.PYTHON, "-m", "antiflood.producer", "--start", storm["start"].isoformat(),
                                   "--end", storm["end"].isoformat(), "--speed", "0", "--port", str(ready["port"])],
                                  cwd=ROOT, env=env, capture_output=True, text=True)
        out, _ = consumer.communicate()
    finally:
        if consumer.poll() is None:
            consumer.terminate()
            consumer.wait()
    if producer.returncode or consumer.returncode:
        raise RuntimeError(f"Storm {storm['period']} {mode} failed: {producer.stderr.strip()}\n{out.strip()}")
    summary = json.loads(out.strip().splitlines()[-1])
    if summary["intervals_computed"] != storm["intervals"] or summary["segments"] != 1:
        raise RuntimeError(f"Storm {storm['period']} {mode} did not run as one complete segment.")
    stream_dir = se.OUTPUT / "streams" / ready["stream_id"]
    status = json.loads((stream_dir / "stream.json").read_text(encoding="utf-8"))
    run_id = status["segments"][0]["run_id"]
    info = json.loads((se.OUTPUT / "frames" / run_id / "run.json").read_text(encoding="utf-8"))
    metrics = [json.loads(line) for line in (stream_dir / "metrics.ndjson").read_text(encoding="utf-8").splitlines()]
    metrics = [m for m in metrics if not m.get("gap")]
    return {"mode": mode, "run_id": run_id, "stream_id": ready["stream_id"],
            "calculation_seconds": summary["calculation_seconds"], "step_count": info["step_count"],
            "interval_seconds": [round(m["calculation_seconds"], 6) for m in metrics],
            "last_seoul_flooded_km2": metrics[-1]["seoul_flooded_km2"],
            "step_weighted_active_block_ratio": info.get("step_weighted_active_block_ratio"),
            "maximum_depth_m": info.get("maximum_depth_m"), "rainfall_sha256": status["hello"]["rainfall_sha256"]}


def same_arrays(first, second):
    frames = [se.OUTPUT / "frames" / run for run in (first, second)]
    for name in ("00000.npz", "maximum.npz"):
        with np.load(frames[0] / name) as a, np.load(frames[1] / name) as b:
            keys = [k for k in a.files if k != "block_state"]
            if any(a[k].tobytes() != b[k].tobytes() for k in keys):
                return False
    return True


def identity():
    return {"git_commit": se.git_commit(), "git_dirty": se.git_dirty(), "source_sha256": se.source_digest(),
            "candidates_sha256": hashlib.sha256(CANDIDATES.read_bytes()).hexdigest()}


def run():
    start_identity = identity()
    if start_identity["git_dirty"] is not False:
        raise RuntimeError("Commit the source first so the measurement is tied to one revision.")
    FOLDER.mkdir(parents=True, exist_ok=True)
    done = set()
    if RECORDS.exists():
        done = {json.loads(line)["start_kst"] for line in RECORDS.read_text(encoding="utf-8").splitlines()}
    (FOLDER / "environment.json").write_text(json.dumps(se.environment(), indent=1, default=str), encoding="utf-8")
    for index, storm in enumerate(storms()):
        if storm["start"].isoformat() in done:
            continue
        se.wait_for_ac()
        ac_before = se.on_ac_power()
        order = MODES if index % 2 == 0 else MODES[::-1]
        results = {mode: stream(storm, mode) for mode in order}
        if identity() != start_identity:
            raise RuntimeError("Source changed during timing.")
        fair, optimized = results["fair"], results["optimized"]
        row = {"period": storm["period"], "start_kst": storm["start"].isoformat(), "end_kst": storm["end"].isoformat(),
               "intervals": storm["intervals"], "peak_60min_mm": storm["peak_60min_mm"],
               "mean_wet_station_fraction": storm["mean_wet_station_fraction"], "order": list(order),
               "fair": fair, "optimized": optimized, "steps_equal": fair["step_count"] == optimized["step_count"],
               "arrays_identical": same_arrays(fair["run_id"], optimized["run_id"]),
               "ac_power": [ac_before, se.on_ac_power()], "measured_at": time.time(), **start_identity}
        clean(results)
        if not all(row["ac_power"]):
            print(storm["period"], "not on AC power; measured again on the next run", flush=True)
            continue
        with RECORDS.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        print(storm["period"], storm["intervals"], round(fair["calculation_seconds"], 2),
              round(optimized["calculation_seconds"], 2), row["arrays_identical"], flush=True)


def clean(results):
    for result in results.values():
        shutil.rmtree(se.OUTPUT / "frames" / result["run_id"])
        shutil.rmtree(se.OUTPUT / "streams" / result["stream_id"])


def repeat():
    start_identity = identity()
    rows = [json.loads(line) for line in RECORDS.read_text(encoding="utf-8").splitlines()]
    if start_identity["git_dirty"] is not False:
        raise RuntimeError("Commit the source first so the measurement is tied to one revision.")
    # The timed code is identified by source_sha256; this script is not part of it.
    if {r["source_sha256"] for r in rows} != {start_identity["source_sha256"]}:
        raise RuntimeError("Repeat with the timed source of the first pass.")
    reduction = {r["start_kst"]: 1 - r["optimized"]["calculation_seconds"] / r["fair"]["calculation_seconds"] for r in rows}
    heaviest = sorted(rows, key=lambda r: -r["fair"]["calculation_seconds"])[:REPEAT_HEAVIEST]
    chosen = {r["start_kst"] for r in heaviest} | {k for k, v in reduction.items() if v < REPEAT_BELOW}
    done = set()
    if REPEATS.exists():
        done = {(json.loads(l)["start_kst"], json.loads(l)["repeat"]) for l in REPEATS.read_text(encoding="utf-8").splitlines()}
    by_start = {storm["start"].isoformat(): storm for storm in storms()}
    for number in (2, 3):
        for start in sorted(chosen):
            if (start, number) in done:
                continue
            storm = by_start[start]
            period = storm["period"]
            se.wait_for_ac()
            ac_before = se.on_ac_power()
            order = MODES if number == 3 else MODES[::-1]
            results = {mode: stream(storm, mode) for mode in order}
            if identity() != start_identity:
                raise RuntimeError("Source changed during timing.")
            row = {"period": period, "start_kst": start, "repeat": number, "order": list(order),
                   "fair": results["fair"], "optimized": results["optimized"],
                   "arrays_identical": same_arrays(results["fair"]["run_id"], results["optimized"]["run_id"]),
                   "ac_power": [ac_before, se.on_ac_power()], "measured_at": time.time(), **start_identity}
            clean(results)
            if not all(row["ac_power"]):
                continue
            with REPEATS.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row) + "\n")
            print("repeat", number, period, round(row["fair"]["calculation_seconds"], 2),
                  round(row["optimized"]["calculation_seconds"], 2), row["arrays_identical"], flush=True)


def report(out):
    rows = [json.loads(line) for line in RECORDS.read_text(encoding="utf-8").splitlines()]
    repeats = [json.loads(line) for line in REPEATS.read_text(encoding="utf-8").splitlines()] if REPEATS.exists() else []
    for row in rows:
        runs = [row] + [r for r in repeats if r["start_kst"] == row["start_kst"]]
        row["runs"] = len(runs)
        for mode in MODES:
            row[f"{mode}_s"] = median(r[mode]["calculation_seconds"] for r in runs)
        row["reduction"] = 1 - row["optimized_s"] / row["fair_s"]
        row["first_reduction"] = 1 - row["optimized"]["calculation_seconds"] / row["fair"]["calculation_seconds"]
        row["active_ratio"] = row["optimized"]["step_weighted_active_block_ratio"]
    rng = np.random.default_rng(0)
    fair = np.array([r["fair_s"] for r in rows])
    optimized = np.array([r["optimized_s"] for r in rows])
    reduction = np.array([r["reduction"] for r in rows])
    ratio = np.array([r["active_ratio"] for r in rows])
    picks = rng.integers(0, len(rows), size=(10_000, len(rows)))
    median_ci = np.percentile(np.median(reduction[picks], axis=1), [2.5, 97.5])
    total_ci = np.percentile(1 - optimized[picks].sum(axis=1) / fair[picks].sum(axis=1), [2.5, 97.5])
    long_rows = [r for r in rows if r["fair_s"] >= SHORT_FAIR_SECONDS]

    def spread(items):
        values = sorted(r["reduction"] for r in items)
        if not values:
            return None
        return {"count": len(values), "median": median(values), "q1": float(np.percentile(values, 25)),
                "q3": float(np.percentile(values, 75)), "min": values[0], "max": values[-1],
                "optimized_slower": sum(v < 0 for v in values)}

    def latency(mode):
        values = np.array([v for r in rows for v in r[mode]["interval_seconds"]])
        return {"inputs": int(values.size), "p50": float(np.percentile(values, 50)),
                "p95": float(np.percentile(values, 95)), "max": float(values.max())}

    bins = {}
    for name, low, high in (("0-10%", 0, 0.1), ("10-30%", 0.1, 0.3), ("over 30%", 0.3, 1.01)):
        bins[name] = spread([r for r in rows if low <= r["active_ratio"] < high])
    order = {first: float(np.mean([r["first_reduction"] for r in long_rows if r["order"][0] == first] or [np.nan]))
             for first in MODES}
    chronological = sorted(long_rows, key=lambda r: r["measured_at"])
    half = len(chronological) // 2
    total = 1 - optimized.sum() / fair.sum()
    slower_share = (sum(r["reduction"] < 0 for r in long_rows) / len(long_rows)) if long_rows else None
    heavy = sorted(rows, key=lambda r: -r["fair_s"])[:10]
    summary = {
        "storms": len(rows), "intervals": sum(r["intervals"] for r in rows),
        "all_arrays_identical": all(r["arrays_identical"] for r in rows + repeats),
        "all_steps_equal": all(r["steps_equal"] for r in rows),
        "all_on_ac": all(all(r["ac_power"]) for r in rows + repeats),
        "single_timed_source": len({r["source_sha256"] for r in rows + repeats}) == 1,
        "harness_commits": sorted({r["git_commit"] for r in rows + repeats}),
        "repeated_storms": sum(r["runs"] == 3 for r in rows),
        "update_time_seconds": {mode: latency(mode) for mode in MODES},
        "fair_total_seconds": float(fair.sum()), "optimized_total_seconds": float(optimized.sum()),
        "total_reduction": float(total), "total_reduction_ci95": total_ci.tolist(),
        "per_storm": spread(rows), "per_storm_median_ci95": median_ci.tolist(),
        "per_storm_fair_at_least_1s": spread(long_rows),
        "by_active_ratio": bins,
        "correlation_reduction_active_ratio": float(np.corrcoef(ratio, reduction)[0, 1]),
        "order_mean_first_run_reduction_fair_at_least_1s": order,
        "drift_mean_reduction_first_second_half": [float(np.mean([r["first_reduction"] for r in chronological[:half]])),
                                                   float(np.mean([r["first_reduction"] for r in chronological[half:]]))],
        "storms_ending_with_flooding_5cm": sum(r["optimized"]["last_seoul_flooded_km2"] > 0 for r in rows),
        "share_of_fair_time_in_top10": float(sum(r["fair_s"] for r in heavy) / fair.sum()),
        "refutation": {"total_reduction_under_50pct": bool(total < 0.5),
                       "slower_share_over_5pct": bool(slower_share is not None and slower_share > 0.05),
                       "slower_share": slower_share},
        "top10_by_fair_time": [{"period": r["period"], "start_kst": r["start_kst"], "intervals": r["intervals"],
                                "peak_60min_mm": r["peak_60min_mm"], "fair_s": r["fair_s"],
                                "optimized_s": r["optimized_s"], "reduction": r["reduction"],
                                "active_ratio": r["active_ratio"], "runs": r["runs"]} for r in heavy],
    }
    out.mkdir(parents=True, exist_ok=True)
    for path in (RECORDS, REPEATS, FOLDER / "environment.json"):
        if path.exists():
            shutil.copy2(path, out / path.name)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "top10_by_fair_time"}, indent=1))
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    fig, ax = plt.subplots(figsize=(6.4, 4))
    ax.scatter(ratio * 100, reduction * 100, s=8 + 60 * fair / fair.max(), color="#202020", alpha=0.6, linewidths=0)
    ax.axhline(0, color="#B4B4B4", linewidth=0.8)
    ax.set_xlabel("Active blocks, step-weighted (%)")
    ax.set_ylabel("Physics time saved vs Fair Reference (%)")
    ax.set_title(f"{len(rows)} storms of 2022, marker area by Fair Reference time")
    fig.tight_layout()
    fig.savefig(out / "reduction_vs_active.png", dpi=160)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "repeat", "report"))
    parser.add_argument("--out", type=Path, default=ROOT / "docs/results/all-storms")
    args = parser.parse_args()
    {"run": run, "repeat": repeat}.get(args.command, lambda: report(args.out))()


if __name__ == "__main__":
    sys.exit(main())
