"""Run the stream experiments as separate producer and consumer processes, then build tables and figures.

Run from the repository root in the prepared WSL environment, one CPU-heavy command at a time:
    python scripts/stream-experiment.py fair-pilot  # one extreme run per mode; compare every frame and event maximum
    python scripts/stream-experiment.py capture localized weak widespread_long  # Optimized frames for analysis
Historical experiment commands (the Original Reference baseline):
    python scripts/stream-experiment.py events   # historical RQ2 protocol using Original Reference
    python scripts/stream-experiment.py rates    # RQ3: one heavy window at fixed arrival rates, both modes
    python scripts/stream-experiment.py report   # tables, per-interval CSVs and figures from the recorded runs
Supplementary experiments, each followed by its own report (`report` also rebuilds every one that has records):
    python scripts/stream-experiment.py threads  # RQ3: primary extreme window at a 2 s period, 1, 2, 4 threads
    python scripts/stream-experiment.py blocks   # RQ2: extreme and localized events with 8, 16, 32-cell blocks
    python scripts/stream-experiment.py drainage # RQ2: extreme event with drainage scale 0.25, 0.50, 0.75
    python scripts/stream-experiment.py memory   # bounded working memory during the primary extreme window
Raw per-interval metrics stay in outputs/streams/<id>/. Reports go in outputs/experiments/representative-2022/.
Run order alternates modes (Reference first in runs 1 and 3, Optimized first in run 2). No randomness is used.
"""

import argparse
import csv
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import numpy as np

from antiflood.experiment_windows import CONFIG, load_config

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs"))
RESULT_ROOT = OUTPUT / "experiments/representative-2022"
RESULTS = RESULT_ROOT / "stream"
WINDOWS = {window["id"]: window for window in load_config()["windows"]}
PYTHON = sys.executable
ENGINE = Path(os.getenv("ANTIFLOOD_ENGINE", ROOT / "build/engine-linux/antiflood_engine.so")).resolve()
THREADS = 4
RATE_WINDOW = (WINDOWS["extreme"]["start_kst"], WINDOWS["extreme"]["end_exclusive_kst"])
SPEEDS = (150, 300, 600, 1200, 2400)


DATA_FILES = ("raw/rainfall/rainfall_2022.zip", "raw/dem/N37E126_FABDEM_V1-2.tif", "raw/dem/N37E127_FABDEM_V1-2.tif",
              "processed/seoul_drainage_capacity_30m.tif", "processed/seoul_boundary_2025.geojson",
              "processed/seoul_admin_regions_20220701.geojson",
              "processed/spatial_mapping/seoul_gauges_30m.npz")


def file_sha256(path):
    from hashlib import sha256
    digest = sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_digest():
    """SHA-256 of the Python sources and the native engine, so uncommitted code is still identifiable."""
    from hashlib import sha256
    digest = sha256()
    for path in sorted((ROOT / "src/antiflood").glob("*.py")) + [ROOT / "engine/wca2d.cpp", ROOT / "engine/CMakeLists.txt", ENGINE, Path(__file__)]:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def git(*args):
    # Windows-created linked worktrees may need Windows Git to resolve their metadata in WSL.
    for program in ("git", "git.exe"):
        try:
            result = subprocess.run([program, *args], cwd=ROOT, capture_output=True, text=True)
        except OSError:
            continue
        if result.returncode == 0:
            return result.stdout.strip()
    return None


def git_commit():
    return git("rev-parse", "HEAD")


def git_dirty():
    status = git("status", "--porcelain", "src", "engine", "scripts")
    return None if status is None else bool(status)


def environment():
    """Run provenance captured before the run starts, so later edits cannot be attributed to it."""
    import numpy, rasterio
    cpu = next((line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name")), None) \
        if Path("/proc/cpuinfo").exists() else platform.processor()
    dataset = Path(os.getenv("ANTIFLOOD_DATASET", ROOT / "Dataset"))
    rainfall = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))["rainfall"]
    inputs = (*DATA_FILES, "manifest.json", rainfall["path"], rainfall["station_mapping"]["path"])
    return {"git_commit": git_commit(), "git_dirty": git_dirty(), "source_sha256": source_digest(),
            "engine_sha256": file_sha256(ENGINE),
            "experiment_windows_sha256": file_sha256(CONFIG),
            "data_sha256": {name: file_sha256(dataset / name) for name in inputs if (dataset / name).exists()},
            "host_os": platform.platform(), "cpu": cpu, "logical_cpus": os.cpu_count(),
            "python": platform.python_version(), "numpy": numpy.__version__, "rasterio": rasterio.__version__,
            "command": " ".join(sys.argv), "started_at": time.time()}


PROVENANCE = {}


def on_ac_power():
    """True on mains power or when the host has no battery. Battery runs are throttled by charge level on this laptop,
    which made repeated measurements differ by up to 40%, so timing runs wait for mains power."""
    command = ["powershell.exe", "-NoProfile", "-Command", "(Get-CimInstance Win32_Battery).BatteryStatus"]
    try:
        status = subprocess.run(command, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    # Win32_Battery.BatteryStatus 2 means mains power; no battery prints nothing.
    return status in ("", "2")


def wait_for_ac():
    if os.getenv("ANTIFLOOD_ALLOW_BATTERY") == "1":
        return
    announced = False
    while on_ac_power() is False:
        if not announced:
            print("waiting for mains power before the next timing run", flush=True)
            announced = True
        time.sleep(60)


def stream_run(window_id, mode, speed, save_every, port=0, queue=4, threads=THREADS, block_cells=16,
               drainage_scale=1.0, flood_windows=True, consumer_command=None):
    if not PROVENANCE:
        PROVENANCE.update(environment())
    wait_for_ac()
    ac_before = on_ac_power()
    env = {**os.environ, "ANTIFLOOD_OUTPUT": str(OUTPUT)}
    began = time.time()
    process_started = time.perf_counter()
    consumer_args = [*(consumer_command or [PYTHON, "-m", "antiflood.consumer"]), "--mode", mode, "--queue", str(queue),
                     "--threads", str(threads), "--save-every", str(save_every), "--port", str(port),
                     "--block-cells", str(block_cells), "--drainage-scale", str(drainage_scale)]
    if not flood_windows:
        consumer_args.append("--no-flood-windows")
    consumer = subprocess.Popen(consumer_args, cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    try:
        ready = json.loads(consumer.stdout.readline())
        producer = subprocess.run([PYTHON, "-m", "antiflood.producer", "--experiment-window", window_id,
                                   "--speed", str(speed), "--port", str(ready["port"]),
                                   "--log", str(OUTPUT / "streams" / ready["stream_id"] / "producer.ndjson")],
                                  cwd=ROOT, env=env, capture_output=True, text=True)
        if producer.returncode and consumer.poll() is None:
            consumer.terminate()
        out, _ = consumer.communicate()
        process_wall = time.perf_counter() - process_started
    finally:
        if consumer.poll() is None:
            consumer.terminate()
            consumer.wait()
    if producer.returncode or consumer.returncode:
        raise RuntimeError(f"Stream failed for {window_id}: {producer.stderr.strip()}\n{out.strip()}")
    summary = json.loads(out.strip().splitlines()[-1])
    directory = OUTPUT / "streams" / ready["stream_id"]
    status = json.loads((directory / "stream.json").read_text(encoding="utf-8"))
    segments = directory / "segments.ndjson"
    # Consumers keep only recent segments in stream.json; the closed ones are all in segments.ndjson.
    run_ids = ([json.loads(line)["run_id"] for line in segments.read_text(encoding="utf-8").splitlines()]
               if segments.exists() else [s["run_id"] for s in status["segments"]])
    window = WINDOWS[window_id]
    if summary["status"] != "completed" or summary["intervals_computed"] != window["interval_count"]:
        raise RuntimeError(f"Stream did not complete the configured {window_id} period.")
    return {"start": window["start_kst"], "end": window["end_exclusive_kst"], "experiment_window": window_id,
            "rainfall_sha256": status["hello"]["rainfall_sha256"], "mode": mode, "speed": speed,
            "save_every": save_every, "queue": queue, "flood_windows": flood_windows,
            "threads": threads, "block_cells": block_cells, "drainage_scale": drainage_scale,
            "producer_exit": producer.returncode, "run_ids": run_ids, "run_started_at": began,
            "ac_power_before": ac_before, "ac_power_after": on_ac_power(),
            "process_wall_seconds": process_wall, **summary}


def fair_pilot(window):
    """Run the original engine and a controlled pair once, with the same storage policy."""
    from antiflood.comparison import verify_runs

    revision = git_commit()
    if not revision or git_dirty() is not False:
        raise RuntimeError("The pilot requires a clean, identifiable source checkout.")
    expected_source = source_digest()
    results = []
    for mode in ("reference", "fair", "optimized"):
        row = stream_run(window, mode, 0, 1, flood_windows=False)
        if git_commit() != revision or source_digest() != expected_source or git_dirty() is not False:
            raise RuntimeError("Source changed during the pilot. Do not compare its timings.")
        results.append(row)
        print(json.dumps({"window": window, "mode": mode, "stream_id": row["stream_id"],
                          "calculation_seconds": row["calculation_seconds"]}), flush=True)
    paths = [OUTPUT / "frames" / row["run_ids"][0] for row in results]
    input_hashes = [json.loads((path / "run.json").read_text(encoding="utf-8"))["conditions"]["input_sha256"]
                    for path in paths]
    checks = {"original_vs_fair": verify_runs(paths[0], paths[1]),
              "fair_vs_optimized": verify_runs(paths[1], paths[2])}
    report = {"provenance": PROVENANCE, "window": window, "runs": results, "input_hashes": input_hashes,
              "checks": checks,
              "fair_to_optimized_calculation_ratio": results[1]["calculation_seconds"] / results[2]["calculation_seconds"]}
    output = OUTPUT / "experiments" / "fair-pilot.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if len(set(input_hashes)) != 1 or not all(check["numerically_equal"] for check in checks.values()):
        raise RuntimeError(f"Fair Reference validation failed. See {output}")


def capture(windows, flood_windows):
    """Save each chosen event for causal, frame-by-frame analysis experiments."""
    for window in windows:
        row = stream_run(window, "optimized", 0, 1, flood_windows=flood_windows)
        record(window, row, OUTPUT / "experiments" / "captures")
        print(json.dumps({"window": window, "stream_id": row["stream_id"], "run_ids": row["run_ids"]}), flush=True)


def record(name, row, folder=RESULTS):
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{name}.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({**row, **PROVENANCE, "recorded_at": time.time()}, ensure_ascii=False) + "\n")


def events():
    selected = [window for window in WINDOWS.values() if window["tier"] == "primary"]
    for repeat in range(3):
        order = ("reference", "optimized") if repeat != 1 else ("optimized", "reference")
        for event in selected:
            for mode in order:
                # Frames are stored in the first run for the accuracy comparison and the dashboard.
                row = stream_run(event["id"], mode, 0, 1 if repeat == 0 else 0)
                record("events", {**row, "event": event["kind"], "repeat": repeat + 1})
                print(event["kind"], mode, repeat + 1, round(row["calculation_seconds"], 2), flush=True)


def rates():
    for speed in SPEEDS:
        for mode in ("reference", "optimized") if speed != 600 else ("optimized", "reference"):
            row = stream_run("extreme", mode, speed, 1)
            record("rates", {**row, "window": list(RATE_WINDOW)})
            print(speed, mode, row["deadline_miss_rate"], row["queue_length_max"], flush=True)


def load(name):
    path = RESULTS / f"{name}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def intervals(stream_id):
    path = OUTPUT / "streams" / stream_id / "metrics.ndjson"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def accuracy(reference_run, optimized_run):
    from antiflood.comparison import verify_runs
    return verify_runs(OUTPUT / "frames" / reference_run, OUTPUT / "frames" / optimized_run)


def active_ratios(computed):
    """Two different questions: how often blocks are active per input interval, and how much work the engine does.

    Each interval record holds active block-steps / (steps x blocks) of that interval, so weighting by steps recovers
    the run total exactly.
    """
    ratios = np.array([s["active_block_ratio"] for s in computed], dtype=np.float64)
    steps = np.array([s["steps"] for s in computed], dtype=np.float64)
    return {"interval_averaged_active_block_ratio": float(ratios.mean()) if ratios.size else None,
            "step_weighted_active_block_ratio": float((ratios * steps).sum() / steps.sum()) if steps.sum() else None}


def spread(values):
    values = np.asarray(values, dtype=np.float64)
    return {"median": float(np.median(values)), "min": float(values.min()), "max": float(values.max())}


def report():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    RESULTS.mkdir(parents=True, exist_ok=True)
    summary = {}
    rows = load("events")
    kinds = list(dict.fromkeys(row["event"] for row in rows))
    table = []
    for kind in kinds:
        entry = {"event": kind}
        for mode in ("reference", "optimized"):
            runs = [r for r in rows if r["event"] == kind and r["mode"] == mode]
            if not runs:
                continue
            first = next(r for r in runs if r["repeat"] == 1)
            series = intervals(first["stream_id"])
            computed = [s for s in series if not s["gap"]]
            latencies = [exact_run(r)["interval_calculation_s"] for r in runs]
            entry[mode] = {
                "runs": len(runs), "intervals": first["intervals_computed"],
                "calculation_seconds": spread([r["calculation_seconds"] for r in runs]),
                "interval_latency_median_s": spread([s["median"] for s in latencies]),
                "interval_latency_p95_s": spread([s["p95"] for s in latencies]),
                "interval_latency_max_s": spread([s["max"] for s in latencies]),
                "throughput_per_s": spread([r["throughput_per_s"] for r in runs]),
                "peak_rss_mb": spread([r["peak_rss_mb"] for r in runs]),
                **active_ratios(computed),
                "steps": int(sum(s["steps"] for s in computed)),
            }
            with open(RESULTS / f"intervals_{kind}_{mode}.csv", "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["interval_start", "calculation_seconds", "steps", "active_block_ratio",
                                 "rain_max_mm", "max_depth_m", "substituted_gauges"])
                for s in computed:
                    writer.writerow([s["interval_start"], round(s["calculation_seconds"], 6), s["steps"],
                                     round(s["active_block_ratio"], 6), s["rain_max_mm"], round(s["max_depth_m"], 6),
                                     len(s["missing"])])
        if "reference" in entry and "optimized" in entry:
            ref = entry["reference"]["calculation_seconds"]["median"]
            opt = entry["optimized"]["calculation_seconds"]["median"]
            entry["time_reduction"] = 1 - opt / ref if ref else None
            first = {m: next(r for r in rows if r["event"] == kind and r["mode"] == m and r["repeat"] == 1)
                     for m in ("reference", "optimized")}
            if first["reference"]["run_ids"][0] and first["optimized"]["run_ids"][0]:
                entry["accuracy"] = accuracy(first["reference"]["run_ids"][0], first["optimized"]["run_ids"][0])
        table.append(entry)
    summary["events"] = table

    rate_rows = load("rates")
    summary["rates"] = [{
        "speed": r["speed"], "period_s": 600 / r["speed"], "mode": r["mode"],
        "deadline_miss_rate": r["deadline_miss_rate"], "queue_length_max": r["queue_length_max"],
        "end_to_end_from_scheduled_s": exact_run(r)["end_to_end_from_scheduled_s"], "throughput_per_s": r["throughput_per_s"],
        "backpressure_blocked_seconds": r["backpressure_blocked_seconds"],
        "producer_max_lateness_seconds": r["producer_max_lateness_seconds"], "peak_rss_mb": r["peak_rss_mb"],
        "processing_latency_s": r["processing_latency_s"],
    } for r in rate_rows]
    (RESULTS / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    if table:
        fig, ax = plt.subplots(figsize=(8, 3.6))
        x = np.arange(len(table))
        for offset, mode, color in ((-0.2, "reference", "#888"), (0.2, "optimized", "#3b6ea8")):
            values = [t[mode]["calculation_seconds"] for t in table if mode in t]
            ax.bar(x + offset, [v["median"] for v in values], 0.4, label=mode, color=color,
                   yerr=[[v["median"] - v["min"] for v in values], [v["max"] - v["median"] for v in values]])
        ax.set_xticks(x, [t["event"] for t in table])
        ax.set_ylabel("calculation seconds (median of 3, range)")
        ax.legend()
        fig.tight_layout()
        fig.savefig(RESULTS / "events_calculation.png", dpi=130)
        plt.close(fig)
        extreme = RESULTS / "intervals_extreme_reference.csv"
        if extreme.exists():
            ref = list(csv.DictReader(open(extreme, encoding="utf-8")))
            opt = list(csv.DictReader(open(RESULTS / "intervals_extreme_optimized.csv", encoding="utf-8")))
            fig, axes = plt.subplots(2, 1, figsize=(10, 5), sharex=True)
            axes[0].plot([float(r["calculation_seconds"]) for r in ref], color="#888", label="reference")
            axes[0].plot([float(r["calculation_seconds"]) for r in opt], color="#3b6ea8", label="optimized")
            axes[0].set_ylabel("seconds per interval")
            axes[0].legend()
            axes[1].plot([float(r["active_block_ratio"]) for r in opt], color="#3b6ea8", label="active block ratio")
            axes[1].bar(range(len(opt)), [float(r["rain_max_mm"]) / 30 for r in opt], color="#c9d8ea",
                        label="max gauge rain / 30 mm")
            axes[1].set_xlabel("ten-minute interval (extreme event)")
            axes[1].legend()
            fig.tight_layout()
            fig.savefig(RESULTS / "extreme_intervals.png", dpi=130)
            plt.close(fig)
    if summary["rates"]:
        fig, ax = plt.subplots(figsize=(7, 3.6))
        for mode, color in (("reference", "#888"), ("optimized", "#3b6ea8")):
            points = sorted((r["period_s"], r["end_to_end_from_scheduled_s"]["p95"]) for r in summary["rates"] if r["mode"] == mode)
            ax.plot(*zip(*points), marker="o", color=color, label=f"{mode} P95")
        ax.plot([0.2, 4.2], [0.2, 4.2], ls="--", color="#c0392b", lw=0.8, label="deadline = period")
        ax.set_xscale("log")
        ax.set_yscale("log")
        periods = sorted({r["period_s"] for r in summary["rates"]})
        ax.set_xticks(periods, [f"{p:g}" for p in periods])
        ax.minorticks_off()
        ax.set_xlabel("arrival period (s per ten-minute input)")
        ax.set_ylabel("end-to-end latency from scheduled arrival (s)")
        ax.legend()
        fig.tight_layout()
        fig.savefig(RESULTS / "rates_latency.png", dpi=130)
        plt.close(fig)
    for name, build in (("threads", report_threads), ("blocks", report_blocks), ("drainage", report_drainage),
                        ("memory", report_memory)):
        if build(plt) is not None:
            print("report", name, "written", flush=True)
    print(json.dumps(summary, indent=2, ensure_ascii=False)[:3000])


# Supplementary experiments. Conditions are fixed here before any run; see docs/RESEARCH.md.
THREAD_COUNTS = (1, 2, 4)
THREAD_SPEED = 300  # one ten-minute input every 2 s, the period where only Optimized met every deadline at 4 threads
BLOCK_SIZES = (8, 16, 32)
BLOCK_EVENTS = ("extreme", "localized")
# 1.00 is not rerun: the extreme-event runs of the block-size experiment at 16x16 are the same condition.
DRAINAGE_SCALES = (0.25, 0.5, 0.75)
FOLDERS = {"threads": RESULT_ROOT / "resource-scaling", "blocks": RESULT_ROOT / "block-size",
           "drainage": RESULT_ROOT / "drainage-sensitivity", "memory": RESULT_ROOT / "stream"}
COLORS = {"reference": "#888", "optimized": "#3b6ea8"}


def threads():
    for repeat in range(3):
        order = ("reference", "optimized") if repeat != 1 else ("optimized", "reference")
        for count in THREAD_COUNTS:
            for mode in order:
                row = stream_run("extreme", mode, THREAD_SPEED, 1, threads=count)
                record("runs", {**row, "repeat": repeat + 1, "window": list(RATE_WINDOW)}, FOLDERS["threads"])
                print("threads", count, mode, repeat + 1, round(row["calculation_seconds"], 2), row["deadline_miss_rate"],
                      flush=True)


def blocks():
    for repeat in range(3):
        for kind in BLOCK_EVENTS:
            runs = [("reference", 16)] + [("optimized", size) for size in BLOCK_SIZES]
            if repeat == 1:
                runs.reverse()
            for mode, size in runs:
                # Frames are stored in the first run for the equality check and the depth analysis.
                row = stream_run(kind, mode, 0, 1 if repeat == 0 else 0, block_cells=size)
                record("runs", {**row, "event": kind, "repeat": repeat + 1}, FOLDERS["blocks"])
                print("blocks", kind, mode, size, repeat + 1, round(row["calculation_seconds"], 2), flush=True)


def drainage():
    for repeat in range(3):
        order = ("reference", "optimized") if repeat != 1 else ("optimized", "reference")
        for scale in DRAINAGE_SCALES:
            for mode in order:
                row = stream_run("extreme", mode, 0, 1 if repeat == 0 else 0, drainage_scale=scale)
                record("runs", {**row, "event": "extreme", "repeat": repeat + 1}, FOLDERS["drainage"])
                print("drainage", scale, mode, repeat + 1, round(row["calculation_seconds"], 2), flush=True)


def memory():
    row = stream_run("extreme", "optimized", 0, 0)
    record("window_memory", row, FOLDERS["memory"])
    print(json.dumps({k: row[k] for k in ("intervals_received", "segments", "peak_rss_mb", "summary_state_bytes")}))


def load_rows(folder, name="runs"):
    """Recorded runs minus the ones listed in excluded.jsonl, each with the reason the measurement failed."""
    path = folder / f"{name}.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    excluded = folder / "excluded.jsonl"
    skip = {json.loads(line)["stream_id"] for line in excluded.read_text(encoding="utf-8").splitlines()}         if excluded.exists() else set()
    # A run that started or ended on battery power is not comparable with the mains-powered runs.
    return [row for row in rows if row["stream_id"] not in skip
            and row.get("ac_power_before") is not False and row.get("ac_power_after") is not False]


def threads_rerun():
    """Repeat one thread-count condition whose recorded run failed (see excluded.jsonl):
    python scripts/stream-experiment.py threads-rerun <threads> <mode> <repeat>"""
    count, mode, repeat = int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
    row = stream_run("extreme", mode, THREAD_SPEED, 1, threads=count)
    record("runs", {**row, "repeat": repeat, "window": list(RATE_WINDOW), "rerun": True}, FOLDERS["threads"])
    print("threads rerun", count, mode, repeat, round(row["calculation_seconds"], 2), row["deadline_miss_rate"], flush=True)


def exact_run(row):
    """Exact per-run statistics recomputed offline from the interval records on disk."""
    from antiflood.stream import exact_summary
    series = [s for s in intervals(row["stream_id"]) if not s["gap"]]
    period = 600 / row["speed"] if row["speed"] else None
    e2e = [s["published_at"] - s["scheduled_at"] for s in series]
    # Wall time between dequeue and publish that calculation and storage do not explain, e.g. a host suspend.
    unexplained = max((s["published_at"] - s["dequeued_at"] - s["calculation_seconds"] - s["storage_seconds"]
                       - s.get("persistence_update_seconds", 0) for s in series), default=0)
    if unexplained > 10:
        print(f"WARNING run {row['stream_id']} has {unexplained:.0f} s of unexplained wall time in one interval", flush=True)
    return {
        "unexplained_wall_seconds_max": unexplained,
        "intervals": len(series),
        "calculation_seconds": float(sum(s["calculation_seconds"] for s in series)),
        "interval_calculation_s": exact_summary([s["calculation_seconds"] for s in series]),
        "end_to_end_from_scheduled_s": exact_summary(e2e) if period else None,
        "end_to_end_from_received_s": exact_summary([s["published_at"] - s["received_at"] for s in series]),
        "deadline_miss_rate": float(np.mean(np.asarray(e2e) > period)) if period else None,
        "steps": int(sum(s["steps"] for s in series)),
        **active_ratios(series),
        "max_flooded_km2": max((s.get("flooded_km2", 0) for s in series), default=None),
    }


def run_info(row):
    return json.loads((OUTPUT / "frames" / row["run_ids"][0] / "run.json").read_text(encoding="utf-8"))


def first(rows, **match):
    return next(r for r in rows if r["repeat"] == 1 and all(r.get(k) == v for k, v in match.items()))


def verify(reference_row, optimized_row):
    return accuracy(reference_row["run_ids"][0], optimized_row["run_ids"][0])


def plain(value):
    """Keep JSON small and readable: round floats, recurse into containers."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def write_table(folder, name, rows):
    with open(folder / f"{name}.csv", "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(plain(rows))


def report_threads(plt):
    folder = FOLDERS["threads"]
    rows = load_rows(folder)
    if not rows:
        return None
    result, table = {"conditions": {"window_kst": list(RATE_WINDOW), "period_s": 600 / THREAD_SPEED, "queue": 4,
                                    "block_cells": 16, "drainage_scale": 1.0, "save_every": 1}}, []
    for count in THREAD_COUNTS:
        entry = {"threads": count}
        for mode in ("reference", "optimized"):
            runs = [r for r in rows if r["threads"] == count and r["mode"] == mode]
            if not runs:
                continue
            exact = [exact_run(r) for r in runs]
            entry[mode] = {
                "runs": len(runs),
                "calculation_seconds": spread([e["calculation_seconds"] for e in exact]),
                "interval_calculation_median_s": spread([e["interval_calculation_s"]["median"] for e in exact]),
                "interval_calculation_p95_s": spread([e["interval_calculation_s"]["p95"] for e in exact]),
                "e2e_median_s": spread([e["end_to_end_from_scheduled_s"]["median"] for e in exact]),
                "e2e_p95_s": spread([e["end_to_end_from_scheduled_s"]["p95"] for e in exact]),
                "e2e_max_s": spread([e["end_to_end_from_scheduled_s"]["max"] for e in exact]),
                "deadline_miss_rate": spread([e["deadline_miss_rate"] for e in exact]),
                "throughput_per_s": spread([r["throughput_per_s"] for r in runs]),
                "queue_length_max": spread([r["queue_length_max"] for r in runs]),
                "backpressure_blocked_seconds": spread([r["backpressure_blocked_seconds"] or 0 for r in runs]),
                "producer_max_lateness_seconds": spread([r["producer_max_lateness_seconds"] or 0 for r in runs]),
                "peak_rss_mb": spread([r["peak_rss_mb"] for r in runs]),
                "steps": exact[0]["steps"],
            }
        if "reference" in entry and "optimized" in entry:
            ref, opt = entry["reference"]["calculation_seconds"]["median"], entry["optimized"]["calculation_seconds"]["median"]
            entry["speedup"] = ref / opt
            entry["time_reduction"] = 1 - opt / ref
            entry["equality"] = verify(first(rows, threads=count, mode="reference"), first(rows, threads=count, mode="optimized"))
        table.append(entry)
        for mode in ("reference", "optimized"):
            if mode in entry:
                m = entry[mode]
                result.setdefault("csv", []).append({
                    "threads": count, "mode": mode, "calculation_s_median": m["calculation_seconds"]["median"],
                    "calculation_s_min": m["calculation_seconds"]["min"], "calculation_s_max": m["calculation_seconds"]["max"],
                    "interval_p95_s": m["interval_calculation_p95_s"]["median"], "e2e_median_s": m["e2e_median_s"]["median"],
                    "e2e_p95_s": m["e2e_p95_s"]["median"], "e2e_max_s": m["e2e_max_s"]["median"],
                    "deadline_miss_rate": m["deadline_miss_rate"]["median"], "deadline_miss_rate_max": m["deadline_miss_rate"]["max"],
                    "throughput_per_s": m["throughput_per_s"]["median"], "queue_max": m["queue_length_max"]["max"],
                    "backpressure_s": m["backpressure_blocked_seconds"]["median"], "peak_rss_mb": m["peak_rss_mb"]["median"]})
    reference_by_threads = {c: first(rows, threads=c, mode="reference") for c in THREAD_COUNTS
                            if any(r["threads"] == c and r["mode"] == "reference" and r["repeat"] == 1 for r in rows)}
    if 1 in reference_by_threads and 4 in reference_by_threads:
        # Each cell's update reads only fluxes and its own depth, so the result should not depend on the thread split.
        result["reference_1_vs_4_threads"] = verify(reference_by_threads[1], reference_by_threads[4])
    result["table"] = table
    write_table(folder, "summary", result.pop("csv"))
    (folder / "summary.json").write_text(json.dumps(plain(result), indent=2, ensure_ascii=False), encoding="utf-8")
    fig, axes = plt.subplots(2, 2, figsize=(9, 6))
    x = np.array(THREAD_COUNTS)
    for mode in ("reference", "optimized"):
        values = [t[mode] for t in table if mode in t]
        for ax, key, label in ((axes[0, 0], "calculation_seconds", "total calculation (s)"),
                               (axes[0, 1], "e2e_p95_s", "P95 end-to-end latency (s)"),
                               (axes[1, 0], "deadline_miss_rate", "deadline miss rate")):
            med = np.array([v[key]["median"] for v in values])
            ax.errorbar(x, med, yerr=[med - [v[key]["min"] for v in values], [v[key]["max"] for v in values] - med],
                        marker="o", color=COLORS[mode], label=mode, capsize=3)
            ax.set_ylabel(label)
    axes[0, 1].axhline(600 / THREAD_SPEED, ls="--", lw=0.8, color="#c0392b", label="deadline = period")
    axes[1, 1].bar(x, [t["time_reduction"] * 100 for t in table], color=COLORS["optimized"], width=0.6)
    axes[1, 1].set_ylabel("Optimized time reduction vs Reference (%)")
    for ax in axes.ravel():
        ax.set_xticks(x)
        ax.set_xlabel("OpenMP threads")
    axes[0, 0].legend()
    axes[0, 1].legend()
    fig.suptitle("Primary extreme window, one input every 2 s (median of 3 runs, range)")
    fig.tight_layout()
    fig.savefig(folder / "threads.png", dpi=130)
    plt.close(fig)
    return result


def block_structure(sizes):
    """Bytes of the per-run block arrays for each block size on the default Seoul grid."""
    from antiflood.data import dataset_dir, load_grid
    from antiflood.simulation import BlockGrid
    from antiflood.tiles import TileGrid
    grid = load_grid(dataset_dir())
    tiles = TileGrid(grid)
    result = {}
    for size in sizes:
        blocks = BlockGrid(grid.valid, tiles.neighbours, size)
        arrays = (blocks.cells, blocks.start, blocks.cell_block, blocks.neighbours, blocks.boundary_cells,
                  blocks.boundary_start, blocks.active, blocks.state)
        result[size] = {"blocks": int(blocks.count), "boundary_cells": int(blocks.boundary_cells.size),
                        "boundary_share": blocks.boundary_cells.size / blocks.cells.size,
                        "block_arrays_mb": sum(a.nbytes for a in arrays) / 2**20}
    return result


def wet_share_in_active(run_id):
    """Share of cells at or above 1 mm inside Active blocks, sampled at stored frames (last step's classification)."""
    directory = OUTPUT / "frames" / run_id
    block_map = np.load(directory / "block_map.npy").ravel()
    inside = block_map >= 0
    active = wet = 0
    for path in sorted(directory.glob("[0-9]*.npz")):
        with np.load(path) as arrays:
            state = arrays["block_state"]
            depth = arrays["depth"].ravel()
        cells = inside.copy()
        cells[inside] = state[block_map[inside]] == 2
        active += int(cells.sum())
        wet += int((cells & (depth >= 0.001)).sum())
    return wet / active if active else None


def report_blocks(plt):
    folder = FOLDERS["blocks"]
    rows = load_rows(folder)
    if not rows:
        return None
    structure = block_structure(BLOCK_SIZES)
    result, csv_rows = {"block_structure": structure}, []
    for kind in BLOCK_EVENTS:
        reference_runs = [r for r in rows if r["event"] == kind and r["mode"] == "reference"]
        ref_time = spread([r["calculation_seconds"] for r in reference_runs])
        entry = {"event": kind, "reference": {"calculation_seconds": ref_time, "peak_rss_mb": spread([r["peak_rss_mb"] for r in reference_runs]),
                                              "outflow_calls": run_info(first(rows, event=kind, mode="reference"))["cumulative_cell_updates"]}}
        for size in BLOCK_SIZES:
            runs = [r for r in rows if r["event"] == kind and r["mode"] == "optimized" and r["block_cells"] == size]
            if not runs:
                continue
            one = first(rows, event=kind, mode="optimized", block_cells=size)
            info = run_info(one)
            exact = exact_run(one)
            time = spread([r["calculation_seconds"] for r in runs])
            boundary_updates = info["cumulative_flux_updates"] - info["cumulative_cell_updates"]
            entry[f"optimized_{size}"] = {
                "calculation_seconds": time, "time_reduction": 1 - time["median"] / ref_time["median"],
                "speedup": ref_time["median"] / time["median"], "blocks": info["block_count"], "steps": info["step_count"],
                "interval_averaged_active_block_ratio": exact["interval_averaged_active_block_ratio"],
                "step_weighted_active_block_ratio": exact["step_weighted_active_block_ratio"],
                "active_block_steps": info.get("cumulative_active_block_steps"),
                "receiver_block_steps": info.get("cumulative_receiver_block_steps"),
                "outflow_calls": info["cumulative_cell_updates"],
                "outflow_call_reduction": 1 - info["cumulative_cell_updates"] / entry["reference"]["outflow_calls"],
                "receiver_boundary_updates": boundary_updates,
                "wet_share_in_active_blocks_at_frames": wet_share_in_active(one["run_ids"][0]),
                "peak_rss_mb": spread([r["peak_rss_mb"] for r in runs]),
                "per_step_ms": time["median"] / info["step_count"] * 1000,
                "equality": verify(first(rows, event=kind, mode="reference"), one),
            }
            o = entry[f"optimized_{size}"]
            csv_rows.append({"event": kind, "block_cells": size, "blocks": o["blocks"],
                             "calculation_s_median": time["median"], "calculation_s_min": time["min"], "calculation_s_max": time["max"],
                             "reference_s_median": ref_time["median"], "time_reduction": o["time_reduction"],
                             "step_weighted_active_ratio": o["step_weighted_active_block_ratio"],
                             "interval_averaged_active_ratio": o["interval_averaged_active_block_ratio"],
                             "outflow_calls": o["outflow_calls"], "receiver_boundary_updates": boundary_updates,
                             "receiver_block_steps": o["receiver_block_steps"], "wet_share_in_active": o["wet_share_in_active_blocks_at_frames"],
                             "peak_rss_mb": o["peak_rss_mb"]["median"], "bitwise_equal": o["equality"]["bitwise_equal"]})
        result[kind] = entry
    write_table(folder, "summary", csv_rows)
    (folder / "summary.json").write_text(json.dumps(plain(result), indent=2, ensure_ascii=False), encoding="utf-8")
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.8))
    for ax, kind in zip(axes[:2], BLOCK_EVENTS):
        entry = result[kind]
        sizes = [s for s in BLOCK_SIZES if f"optimized_{s}" in entry]
        values = [entry[f"optimized_{s}"]["calculation_seconds"] for s in sizes]
        med = np.array([v["median"] for v in values])
        ax.bar(range(len(sizes)), med, color=COLORS["optimized"],
               yerr=[med - [v["min"] for v in values], [v["max"] for v in values] - med], capsize=3)
        ax.axhline(entry["reference"]["calculation_seconds"]["median"], color=COLORS["reference"], ls="--", label="Reference")
        ax.set_xticks(range(len(sizes)), [f"{s}x{s}" for s in sizes])
        ax.set_title(f"{kind} event")
        ax.set_ylabel("calculation seconds (median of 3, range)")
        ax.legend()
    for kind, marker in zip(BLOCK_EVENTS, ("o", "s")):
        entry = result[kind]
        sizes = [s for s in BLOCK_SIZES if f"optimized_{s}" in entry]
        axes[2].plot(sizes, [entry[f"optimized_{s}"]["outflow_calls"] / entry["reference"]["outflow_calls"] * 100 for s in sizes],
                     marker=marker, label=f"{kind}: outflow calls (% of Reference)")
        axes[2].plot(sizes, [entry[f"optimized_{s}"]["receiver_boundary_updates"] / entry["reference"]["outflow_calls"] * 100 for s in sizes],
                     marker=marker, ls=":", label=f"{kind}: receiver edge updates (%)")
    axes[2].set_xscale("log", base=2)
    axes[2].set_xticks(BLOCK_SIZES, [f"{s}x{s}" for s in BLOCK_SIZES])
    axes[2].set_ylabel("% of Reference cell updates")
    axes[2].legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(folder / "block_size.png", dpi=130)
    plt.close(fig)
    return result


def deep_cells(maximum, grid, limit=1.0):
    """Where the event maximum exceeds `limit` metres and whether the deepest cell is a closed DEM depression."""
    from rasterio.warp import transform as warp
    depth = np.where(grid.valid, maximum, 0)
    row, col = np.unravel_index(int(np.argmax(depth)), depth.shape)
    window = grid.elevation[max(0, row - 3):row + 4, max(0, col - 3):col + 4].copy()
    centre = grid.elevation[row, col]
    window[min(3, row), min(3, col)] = np.nan
    x, y = grid.affine * (col + 0.5, row + 0.5)
    lon, lat = warp("EPSG:5181", "EPSG:4326", [x], [y])
    valid_cells = int(grid.valid.sum())
    deep = depth >= limit
    return {"max_depth_m": float(depth.max()), "lon": round(lon[0], 5), "lat": round(lat[0], 5),
            "elevation_m": float(centre), "surrounding_min_elevation_m": float(np.nanmin(window)),
            "closed_depression_within_3_cells": bool(centre < np.nanmin(window)),
            "cells_at_least_1m": int(deep.sum()), "area_at_least_1m_km2": float(deep.sum() * 900 / 1e6),
            "share_of_valid_cells_at_least_1m": float(deep.sum() / valid_cells),
            "cells_at_least_3m": int((depth >= 3).sum())}


def report_drainage(plt):
    folder = FOLDERS["drainage"]
    rows = load_rows(folder)
    base = [{**r, "drainage_scale": 1.0} for r in load_rows(FOLDERS["blocks"])
            if r["event"] == "extreme" and (r["mode"] == "reference" or r["block_cells"] == 16)]
    if not rows:
        return None
    from antiflood import observed
    from antiflood.data import dataset_dir, load_grid
    dataset = dataset_dir()
    grid = load_grid(dataset)
    all_rows = rows + base
    result, csv_rows = {"conditions": {"event": "extreme", "threads": 4, "block_cells": 16,
                                       "scale_1_source": "extreme 16x16 and Reference runs of the block-size experiment"}}, []
    for scale in sorted({r["drainage_scale"] for r in all_rows}):
        entry = {"drainage_scale": scale}
        for mode in ("reference", "optimized"):
            runs = [r for r in all_rows if r["drainage_scale"] == scale and r["mode"] == mode]
            entry[mode] = {"calculation_seconds": spread([r["calculation_seconds"] for r in runs]), "runs": len(runs),
                           "peak_rss_mb": spread([r["peak_rss_mb"] for r in runs])}
        ref_row = next(r for r in all_rows if r["drainage_scale"] == scale and r["mode"] == "reference" and r["repeat"] == 1)
        opt_row = next(r for r in all_rows if r["drainage_scale"] == scale and r["mode"] == "optimized" and r["repeat"] == 1)
        info, exact = run_info(opt_row), exact_run(opt_row)
        directory = OUTPUT / "frames" / opt_row["run_ids"][0]
        with np.load(directory / "maximum.npz") as arrays:
            maximum = arrays["depth"]
        with np.load(directory / "persistence.npz") as arrays:
            wet_intervals = arrays["wet_intervals"]
        flooded = grid.valid & (maximum >= 0.05)
        ref_s, opt_s = entry["reference"]["calculation_seconds"]["median"], entry["optimized"]["calculation_seconds"]["median"]
        overlap = observed.observed_overlap(dataset, grid, maximum, 0.05)
        entry.update({
            "applied_drainage_mean_mm_h_all_valid_cells": info["map"].get("drainage", {}).get("mean_mm_h"),
            "event_max_depth_m": float(maximum[grid.valid].max()),
            "ever_flooded_area_km2": float(flooded.sum() * 900 / 1e6),
            "max_concurrent_flooded_km2": exact["max_flooded_km2"],
            "flood_cell_hours": float(wet_intervals.sum() / 6),
            "mean_flood_duration_h_of_ever_flooded": float(wet_intervals[flooded].mean() / 6) if flooded.any() else None,
            "interval_averaged_active_block_ratio": exact["interval_averaged_active_block_ratio"],
            "step_weighted_active_block_ratio": exact["step_weighted_active_block_ratio"],
            "steps": info["step_count"], "outflow_calls": info["cumulative_cell_updates"],
            "time_reduction": 1 - opt_s / ref_s, "speedup": ref_s / opt_s,
            "reference_per_step_ms": ref_s / info["step_count"] * 1000, "optimized_per_step_ms": opt_s / info["step_count"] * 1000,
            "equality": verify(ref_row, opt_row),
            "observed": {"observed_area_km2": overlap["observed_area_m2"] / 1e6,
                         "modeled_area_km2": overlap["modeled_cells"] * 900 / 1e6,
                         "overlap_area_km2": overlap["overlap_area_m2"] / 1e6,
                         "overlap_over_observed": overlap["observed_coverage"], "threshold_m": 0.05},
            "deep_cells": deep_cells(maximum, grid),
        })
        result[str(scale)] = entry
        csv_rows.append({"drainage_scale": scale, "reference_s": ref_s, "optimized_s": opt_s, "time_reduction": entry["time_reduction"],
                         "steps": entry["steps"], "step_weighted_active_ratio": entry["step_weighted_active_block_ratio"],
                         "interval_averaged_active_ratio": entry["interval_averaged_active_block_ratio"],
                         "event_max_depth_m": entry["event_max_depth_m"], "ever_flooded_km2": entry["ever_flooded_area_km2"],
                         "max_concurrent_flooded_km2": entry["max_concurrent_flooded_km2"],
                         "flood_cell_hours": entry["flood_cell_hours"], "overlap_over_observed": entry["observed"]["overlap_over_observed"],
                         "cells_at_least_1m": entry["deep_cells"]["cells_at_least_1m"], "bitwise_equal": entry["equality"]["bitwise_equal"]})
    write_table(folder, "summary", csv_rows)
    (folder / "summary.json").write_text(json.dumps(plain(result), indent=2, ensure_ascii=False), encoding="utf-8")
    scales = [r["drainage_scale"] for r in csv_rows]
    fig, axes = plt.subplots(2, 3, figsize=(13, 7))
    axes[0, 0].plot(scales, [r["ever_flooded_km2"] for r in csv_rows], marker="o", label="flooded at any time (event max)")
    axes[0, 0].plot(scales, [r["max_concurrent_flooded_km2"] for r in csv_rows], marker="s", label="max flooded at one time")
    axes[0, 0].set_ylabel("area with depth >= 5 cm (km2)")
    axes[0, 0].legend(fontsize=8)
    axes[0, 1].plot(scales, [r["step_weighted_active_ratio"] * 100 for r in csv_rows], marker="o", label="step-weighted")
    axes[0, 1].plot(scales, [r["interval_averaged_active_ratio"] * 100 for r in csv_rows], marker="s", label="interval-averaged")
    axes[0, 1].set_ylabel("active block ratio (%)")
    axes[0, 1].legend(fontsize=8)
    for mode in ("reference", "optimized"):
        values = [result[str(s)][mode]["calculation_seconds"] for s in scales]
        med = np.array([v["median"] for v in values])
        axes[0, 2].errorbar(scales, med, yerr=[med - [v["min"] for v in values], [v["max"] for v in values] - med],
                            marker="o", color=COLORS[mode], label=mode, capsize=3)
    axes[0, 2].set_ylabel("calculation seconds (median of 3, range)")
    axes[0, 2].legend(fontsize=8)
    events = json.loads((RESULTS / "summary.json").read_text(encoding="utf-8")).get("events", [])
    axes[1, 0].scatter([e["optimized"]["step_weighted_active_block_ratio"] * 100 for e in events if "time_reduction" in e],
                       [e["time_reduction"] * 100 for e in events if "time_reduction" in e], color="#999", label="RQ2 events")
    axes[1, 0].scatter([r["step_weighted_active_ratio"] * 100 for r in csv_rows], [r["time_reduction"] * 100 for r in csv_rows],
                       color=COLORS["optimized"], label="extreme, drainage scale")
    for r in csv_rows:
        axes[1, 0].annotate(f"{r['drainage_scale']:g}", (r["step_weighted_active_ratio"] * 100, r["time_reduction"] * 100), fontsize=8)
    axes[1, 0].set_xlabel("step-weighted active block ratio (%)")
    axes[1, 0].set_ylabel("time reduction vs Reference (%)")
    axes[1, 0].legend(fontsize=8)
    axes[1, 1].plot(scales, [r["overlap_over_observed"] * 100 for r in csv_rows], marker="o")
    axes[1, 1].set_ylabel("observed footprint covered by model (%)")
    axes[1, 1].set_ylim(0, 100)
    axes[1, 2].plot(scales, [r["steps"] for r in csv_rows], marker="o", color="#555")
    axes[1, 2].set_ylabel("physical steps")
    for ax in (*axes[0], axes[1, 1], axes[1, 2]):
        ax.set_xlabel("drainage scale (x facility estimate inside Seoul)")
        ax.set_xticks(scales)
    fig.suptitle("Extreme event, drainage capacity sensitivity (16x16 blocks, 4 threads)")
    fig.tight_layout()
    fig.savefig(folder / "drainage_sensitivity.png", dpi=130)
    plt.close(fig)
    return result


def report_memory(plt):
    folder = FOLDERS["memory"]
    rows = load_rows(folder, "window_memory")
    if not rows:
        return None
    from antiflood.stream import exact_summary
    row = rows[-1]
    series = intervals(row["stream_id"])
    computed = [s for s in series if not s["gap"]]
    rss = np.array([s["rss_mb"] for s in computed])
    tenth = max(1, rss.size // 10)
    exact = {"interval_calculation_s": exact_summary([s["calculation_seconds"] for s in computed]),
             "end_to_end_from_received_s": exact_summary([s["published_at"] - s["received_at"] for s in computed])}
    approx = {"interval_calculation_s": row["processing_latency_s"], "end_to_end_from_received_s": row["end_to_end_from_received_s"]}
    error = {name: {q: (approx[name][f"{q}_approx"] - exact[name][q]) / exact[name][q] for q in ("median", "p95")}
             for name in exact}
    slope = float(np.polyfit(np.arange(rss.size), rss, 1)[0] * 10_000) if rss.size > 1 else None
    result = {
        "intervals_received": row["intervals_received"], "intervals_computed": row["intervals_computed"],
        "segments": row["segments"], "segments_in_memory_at_end": row["segments_in_memory"],
        "queue_length_max": row["queue_length_max"], "summary_state_bytes": row["summary_state_bytes"],
        "peak_rss_mb": row["peak_rss_mb"],
        "rss_mb": {"first_10pct_median": float(np.median(rss[:tenth])), "last_10pct_median": float(np.median(rss[-tenth:])),
                   "max": float(rss.max()), "min": float(rss.min()), "linear_trend_mb_per_10k_intervals": slope},
        "approximate": approx, "exact": exact, "approximate_relative_error": error,
        "calculation_seconds": row["calculation_seconds"], "wall_seconds": row["wall_seconds"],
        "backpressure_blocked_seconds": row["backpressure_blocked_seconds"],
    }
    (folder / "memory.json").write_text(json.dumps(plain(result), indent=2, ensure_ascii=False), encoding="utf-8")
    fig, ax = plt.subplots(figsize=(10, 3.4))
    ax.plot(np.arange(rss.size), rss, lw=0.5, color="#3b6ea8")
    ax.set_xlabel("ten-minute interval in the primary extreme window (Optimized, 4 threads, queue 4)")
    ax.set_ylabel("consumer RSS (MB)")
    fig.tight_layout()
    fig.savefig(folder / "window_memory.png", dpi=130)
    plt.close(fig)
    return result


if __name__ == "__main__":
    historical = {"events": events, "rates": rates, "report": report, "threads": threads, "blocks": blocks,
                  "drainage": drainage, "memory": memory, "threads-rerun": threads_rerun}
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for command in historical:
        commands.add_parser(command, help="Historical Original Reference protocol")
    commands.add_parser("fair-pilot").add_argument("window", nargs="?", choices=WINDOWS, default="extreme")
    capture_args = commands.add_parser("capture")
    capture_args.add_argument("windows", nargs="+", choices=WINDOWS)
    capture_args.add_argument("--no-flood-windows", action="store_false", dest="flood_windows")
    args = parser.parse_args()
    if args.command == "fair-pilot":
        fair_pilot(args.window)
    elif args.command == "capture":
        capture(args.windows, args.flood_windows)
    else:
        historical[args.command]()
