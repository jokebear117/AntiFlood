"""Does the active block ratio alone predict the Block Skipping saving when drainage changes? (run in WSL)

    ANTIFLOOD_OUTPUT=<out> python scripts/drainage-experiment.py run
    ANTIFLOOD_OUTPUT=<out> python scripts/drainage-experiment.py report --out docs/results/drainage-frozen

Fixed before the first measurement (the analysis may not change after it):
- Over the 211 storms of 2022 (results/all-storms) the saving followed 83.23% - 1.4631 x active ratio (in percentage
  points), with a residual RMS of 1.9 points and at most 4.0 points among the 54 storms whose Fair time was 10 s or
  more. Those storms differ by rain. This experiment changes the water left on the grid another way, by scaling the
  drainage inside Seoul, and asks whether the same line still predicts the saving from the measured active ratio.
- The frozen "extreme" window (150 inputs from depth 0), drainage scale 1.0, 0.5 and 0.25, Fair Reference and
  Optimized three times each, the order alternating by run, 4 threads, 16x16 blocks, no flood windows, as fast as
  possible, one stored frame at the end. AC power is required; a run off AC is not recorded and is measured again.
- Per drainage scale: the median Fair and Optimized physics time, the saving from the two medians, the median
  step-weighted active ratio of the Optimized runs, the prediction of the line at that ratio, and the residual.
- Supported if the residual is within 4 percentage points at every drainage scale; otherwise the claim that the
  active ratio alone sets the saving is rejected for drainage changes. Both outcomes are reported.
- Expectation written before measuring: lower drainage leaves more water, raises the active ratio and lowers the
  saving, and the earlier Original Reference run on the earlier input fell to 5.6% at 0.25.
- The last frame and the event maximum must be byte-identical between the modes in every run.
"""

import argparse
import importlib.util
import json
from pathlib import Path
import shutil
import time
from statistics import median

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("stream_experiment", ROOT / "scripts/stream-experiment.py")
se = importlib.util.module_from_spec(spec)
spec.loader.exec_module(se)

FOLDER = se.OUTPUT / "experiments" / "drainage-frozen"
RECORDS = FOLDER / "runs.jsonl"
MODES = ("fair", "optimized")
WINDOW = "extreme"
SCALES = (1.0, 0.5, 0.25)
REPEATS = (1, 2, 3)
INTERCEPT, SLOPE = 83.23224832443374, -1.4630884677107332
TOLERANCE_POINTS = 4.0


def identity():
    return {"git_commit": se.git_commit(), "git_dirty": se.git_dirty(), "source_sha256": se.source_digest()}


def measure(mode, scale):
    while True:
        row = se.stream_run(WINDOW, mode, 0, se.WINDOWS[WINDOW]["interval_count"], drainage_scale=scale,
                            flood_windows=False)
        series = [s for s in se.intervals(row["stream_id"]) if not s["gap"]]
        result = {"stream_id": row["stream_id"], "run_id": row["run_ids"][-1], "rainfall_sha256": row["rainfall_sha256"],
                  "calculation_seconds": float(sum(s["calculation_seconds"] for s in series)),
                  "steps": int(sum(s["steps"] for s in series)), **se.active_ratios(series),
                  "max_depth_m": max(s["max_depth_m"] for s in series),
                  "ac_power": [row["ac_power_before"], row["ac_power_after"]]}
        if all(result["ac_power"]):
            return result
        cleanup(result)


def same_arrays(first, second):
    folders = [se.OUTPUT / "frames" / run for run in (first, second)]
    for name in ("00000.npz", "maximum.npz"):
        with np.load(folders[0] / name) as a, np.load(folders[1] / name) as b:
            if any(a[k].tobytes() != b[k].tobytes() for k in a.files if k != "block_state"):
                return False
    return True


def cleanup(result):
    shutil.rmtree(se.OUTPUT / "frames" / result["run_id"], ignore_errors=True)
    shutil.rmtree(se.OUTPUT / "streams" / result["stream_id"], ignore_errors=True)


def run():
    start_identity = identity()
    if start_identity["git_dirty"] is not False:
        raise RuntimeError("Commit the source first so the measurement is tied to one revision.")
    FOLDER.mkdir(parents=True, exist_ok=True)
    done = set()
    if RECORDS.exists():
        done = {(r["drainage_scale"], r["repeat"]) for r in map(json.loads, RECORDS.read_text(encoding="utf-8").splitlines())}
    (FOLDER / "environment.json").write_text(json.dumps(se.environment(), indent=1, default=str), encoding="utf-8")
    plan = [(scale, repeat) for repeat in REPEATS for scale in SCALES]
    for index, (scale, repeat) in enumerate(plan):
        if (scale, repeat) in done:
            continue
        order = MODES if index % 2 == 0 else MODES[::-1]
        results = {mode: measure(mode, scale) for mode in order}
        if identity() != start_identity:
            raise RuntimeError("Source changed during timing.")
        record = {"drainage_scale": scale, "repeat": repeat, "order": list(order), **results,
                  "steps_equal": results["fair"]["steps"] == results["optimized"]["steps"],
                  "arrays_identical": same_arrays(results["fair"]["run_id"], results["optimized"]["run_id"]),
                  "measured_at": time.time(), **start_identity}
        for result in results.values():
            cleanup(result)
        with RECORDS.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        print(scale, repeat, round(results["fair"]["calculation_seconds"], 2),
              round(results["optimized"]["calculation_seconds"], 2),
              round(results["optimized"]["step_weighted_active_block_ratio"], 3), record["arrays_identical"], flush=True)


def report(out):
    records = [json.loads(line) for line in RECORDS.read_text(encoding="utf-8").splitlines()]
    rows = []
    for scale in SCALES:
        runs = [r for r in records if r["drainage_scale"] == scale]
        fair = median(r["fair"]["calculation_seconds"] for r in runs)
        optimized = median(r["optimized"]["calculation_seconds"] for r in runs)
        active = 100 * median(r["optimized"]["step_weighted_active_block_ratio"] for r in runs)
        saving = 100 * (1 - optimized / fair)
        predicted = INTERCEPT + SLOPE * active
        rows.append({"drainage_scale": scale, "runs": len(runs), "fair_s": fair, "optimized_s": optimized,
                     "fair_range_s": [min(r["fair"]["calculation_seconds"] for r in runs),
                                      max(r["fair"]["calculation_seconds"] for r in runs)],
                     "optimized_range_s": [min(r["optimized"]["calculation_seconds"] for r in runs),
                                           max(r["optimized"]["calculation_seconds"] for r in runs)],
                     "steps": runs[0]["fair"]["steps"], "max_depth_m": runs[0]["fair"]["max_depth_m"],
                     "active_ratio_pct": active, "saving_pct": saving, "predicted_saving_pct": predicted,
                     "residual_points": saving - predicted})
    summary = {"rows": rows, "tolerance_points": TOLERANCE_POINTS,
               "supported": all(abs(r["residual_points"]) <= TOLERANCE_POINTS for r in rows),
               "all_arrays_identical": all(r["arrays_identical"] for r in records),
               "all_steps_equal": all(r["steps_equal"] for r in records),
               "single_revision": len({(r["git_commit"], r["source_sha256"]) for r in records}) == 1}
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("runs.jsonl", "environment.json"):
        shutil.copy2(FOLDER / name, out / name)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("run", "report"))
    parser.add_argument("--out", default="docs/results/drainage-frozen")
    args = parser.parse_args()
    run() if args.command == "run" else report(args.out)
