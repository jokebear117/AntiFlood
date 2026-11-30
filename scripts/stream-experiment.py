"""Run the stream experiments as separate producer and consumer processes, then build tables and figures.

Run from the repository root in the prepared WSL environment, one CPU-heavy command at a time:
    python scripts/stream-experiment.py events   # RQ2: selected events x {reference, optimized} x 3 runs, unthrottled
    python scripts/stream-experiment.py rates    # RQ3: one heavy window at fixed arrival rates, both modes
    python scripts/stream-experiment.py year     # whole 2022 archive streamed into Optimized, summary metrics only
    python scripts/stream-experiment.py report   # tables, per-interval CSVs and figures from the recorded runs
Raw per-interval metrics stay in outputs/streams/<id>/; docs/results/stream/ keeps the small files the report uses.
Run order alternates modes (Reference first in runs 1 and 3, Optimized first in run 2). No randomness is used.
"""

import csv
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs/results/stream"
EVENTS = ROOT / "docs/results/eda/selected_events.json"
OUTPUT = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs"))
PYTHON = sys.executable
THREADS = 4
RATE_WINDOW = ("2022-08-08T16:00", "2022-08-09T00:00")
SPEEDS = (150, 300, 600, 1200, 2400)


def source_digest():
    """SHA-256 of the Python sources and the native engine, so uncommitted code is still identifiable."""
    from hashlib import sha256
    digest = sha256()
    for path in sorted((ROOT / "src/antiflood").glob("*.py")) + [ROOT / "engine/wca2d.cpp", ROOT / "build/engine-linux/antiflood_engine.so"]:
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        # WSL may have no git; the HEAD file still names the checked-out commit.
        head = (ROOT / ".git/HEAD").read_text().strip()
        if args[0] == "rev-parse" and head.startswith("ref: "):
            ref = ROOT / ".git" / head[5:]
            return ref.read_text().strip() if ref.exists() else None
        return None


def git_commit():
    return git("rev-parse", "HEAD")


def git_dirty():
    status = git("status", "--porcelain", "src", "engine", "scripts")
    return None if status is None else bool(status)


def stream_run(start, end, mode, speed, save_every, port=8770, queue=4):
    env = {**os.environ, "ANTIFLOOD_OUTPUT": str(OUTPUT)}
    consumer = subprocess.Popen([PYTHON, "-m", "antiflood.consumer", "--mode", mode, "--queue", str(queue),
                                 "--threads", str(THREADS), "--save-every", str(save_every), "--port", str(port)],
                                cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    ready = json.loads(consumer.stdout.readline())
    producer = subprocess.run([PYTHON, "-m", "antiflood.producer", "--start", start, "--end", end,
                               "--speed", str(speed), "--port", str(port),
                               "--log", str(OUTPUT / "streams" / ready["stream_id"] / "producer.ndjson")],
                              cwd=ROOT, env=env, capture_output=True, text=True)
    out, _ = consumer.communicate()
    summary = json.loads(out.strip().splitlines()[-1])
    status = json.loads((OUTPUT / "streams" / ready["stream_id"] / "stream.json").read_text(encoding="utf-8"))
    return {"start": start, "end": end, "mode": mode, "speed": speed, "save_every": save_every, "queue": queue,
            "threads": THREADS, "producer_exit": producer.returncode, "run_ids": [s["run_id"] for s in status["segments"]],
            **summary}


def record(name, row):
    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(RESULTS / f"{name}.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({**row, "git_commit": git_commit(), "git_dirty": git_dirty(),
                                 "source_sha256": source_digest(), "host_os": platform.platform(),
                                 "cpu": platform.processor() or platform.machine(), "logical_cpus": os.cpu_count(),
                                 "recorded_at": time.time()}, ensure_ascii=False) + "\n")


def kst(label):
    return label.replace(" ", "T")


def window(event):
    """Event start to start + simulation_intervals, which includes the three-hour tail after the last rain."""
    from datetime import datetime, timedelta
    start = datetime.fromisoformat(kst(event["start_kst"]))
    return start.isoformat(timespec="minutes"), (start + timedelta(minutes=10 * event["simulation_intervals"])).isoformat(timespec="minutes")


def events():
    selected = json.loads(EVENTS.read_text(encoding="utf-8"))
    for repeat in range(3):
        order = ("reference", "optimized") if repeat != 1 else ("optimized", "reference")
        for event in selected:
            for mode in order:
                # Frames are stored in the first run for the accuracy comparison and the dashboard.
                row = stream_run(*window(event), mode, 0, 1 if repeat == 0 else 0)
                record("events", {**row, "event": event["kind"], "repeat": repeat + 1})
                print(event["kind"], mode, repeat + 1, round(row["calculation_seconds"], 2), flush=True)


def rates():
    for speed in SPEEDS:
        for mode in ("reference", "optimized") if speed != 600 else ("optimized", "reference"):
            row = stream_run(*RATE_WINDOW, mode, speed, 1)
            record("rates", {**row, "window": list(RATE_WINDOW)})
            print(speed, mode, row["deadline_miss_rate"], row["queue_length_max"], flush=True)


def year():
    row = stream_run("2022-01-01T00:00", "2023-01-01T00:00", "optimized", 0, 0)
    record("year", row)
    print(json.dumps(row, ensure_ascii=False))


def load(name):
    path = RESULTS / f"{name}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def intervals(stream_id):
    path = OUTPUT / "streams" / stream_id / "metrics.ndjson"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def accuracy(reference_run, optimized_run):
    from antiflood.comparison import FLOOD_THRESHOLD_M
    frames = OUTPUT / "frames"
    valid = np.load(frames / reference_run / "valid.npy")
    worst_rmse = worst_abs = 0.0
    worst_iou = 1.0
    count = 0
    for path in sorted((frames / reference_run).glob("[0-9]*.npz")):
        with np.load(path) as a, np.load(frames / optimized_run / path.name) as b:
            r, o = a["depth"][valid], b["depth"][valid]
        difference = o.astype(np.float64) - r
        worst_rmse = max(worst_rmse, float(np.sqrt(np.mean(difference ** 2))))
        worst_abs = max(worst_abs, float(np.abs(difference).max()))
        wet_r, wet_o = r >= FLOOD_THRESHOLD_M, o >= FLOOD_THRESHOLD_M
        union = (wet_r | wet_o).sum()
        worst_iou = min(worst_iou, float((wet_r & wet_o).sum() / union) if union else 1.0)
        count += 1
    return {"frames": count, "max_rmse_m": worst_rmse, "max_abs_diff_m": worst_abs, "min_iou": worst_iou,
            "bitwise_equal": worst_abs == 0.0}


def link(reference_run, optimized_run):
    """Point the stored Optimized run at the Reference run of the same input, as the dashboard comparison does."""
    from antiflood import comparison, history
    frames = OUTPUT / "frames"
    reference = json.loads((frames / reference_run / "run.json").read_text(encoding="utf-8"))
    path = frames / optimized_run / "run.json"
    optimized = json.loads(path.read_text(encoding="utf-8"))
    if reference["conditions"]["input_sha256"] != optimized["conditions"]["input_sha256"]:
        raise ValueError("두 실행의 입력 지문이 달라 연결하지 않습니다.")
    optimized.update(reference_id=reference_run, performance=comparison.performance(reference, optimized))
    history.write_json(path, optimized)


def spread(values):
    values = np.asarray(values, dtype=np.float64)
    return {"median": float(np.median(values)), "min": float(values.min()), "max": float(values.max())}


def report():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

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
            entry[mode] = {
                "runs": len(runs), "intervals": first["intervals_computed"],
                "calculation_seconds": spread([r["calculation_seconds"] for r in runs]),
                "interval_latency_median_s": spread([r["processing_latency_s"]["median"] for r in runs]),
                "interval_latency_p95_s": spread([r["processing_latency_s"]["p95"] for r in runs]),
                "interval_latency_max_s": spread([r["processing_latency_s"]["max"] for r in runs]),
                "throughput_per_s": spread([r["throughput_per_s"] for r in runs]),
                "peak_rss_mb": spread([r["peak_rss_mb"] for r in runs]),
                "mean_active_block_ratio": float(np.mean([s["active_block_ratio"] for s in computed])),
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
                link(first["reference"]["run_ids"][0], first["optimized"]["run_ids"][0])
        table.append(entry)
    summary["events"] = table

    rate_rows = load("rates")
    summary["rates"] = [{
        "speed": r["speed"], "period_s": 600 / r["speed"], "mode": r["mode"],
        "deadline_miss_rate": r["deadline_miss_rate"], "queue_length_max": r["queue_length_max"],
        "end_to_end_from_scheduled_s": r["end_to_end_from_scheduled_s"], "throughput_per_s": r["throughput_per_s"],
        "backpressure_blocked_seconds": r["backpressure_blocked_seconds"],
        "producer_max_lateness_seconds": r["producer_max_lateness_seconds"], "peak_rss_mb": r["peak_rss_mb"],
        "processing_latency_s": r["processing_latency_s"],
    } for r in rate_rows]
    year_rows = load("year")
    if year_rows:
        y = year_rows[-1]
        series = intervals(y["stream_id"])
        computed = [s for s in series if not s["gap"]]
        ratios = np.array([s["active_block_ratio"] for s in computed])
        rain = np.array([s["rain_max_mm"] for s in computed])
        summary["year"] = {key: y[key] for key in ("intervals_received", "intervals_computed", "gap_intervals", "segments",
                                                   "calculation_seconds", "wall_seconds", "peak_rss_mb", "rss_mb_first_last",
                                                   "processing_latency_s", "throughput_per_s", "substituted_gauge_intervals",
                                                   "invalid_readings", "irregular_readings", "unknown_station_readings")}
        summary["year"]["active_block_ratio"] = {
            "mean": float(ratios.mean()), "median": float(np.median(ratios)), "p95": float(np.quantile(ratios, 0.95)),
            "max": float(ratios.max()), "share_below_1pct": float((ratios < 0.01).mean()),
            "share_of_intervals_without_rain": float((rain == 0).mean()),
            "share_without_rain_but_active_over_1pct": float(((rain == 0) & (ratios >= 0.01)).mean()),
        }
        with open(RESULTS / "year_intervals.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["interval_start", "calculation_seconds", "steps", "active_block_ratio", "rain_max_mm", "max_depth_m"])
            for s in computed:
                writer.writerow([s["interval_start"], round(s["calculation_seconds"], 6), s["steps"],
                                 round(s["active_block_ratio"], 6), s["rain_max_mm"], round(s["max_depth_m"], 6)])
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
    if year_rows:
        from datetime import datetime
        days = np.array([(datetime.fromisoformat(s["interval_start"].replace("Z", "+00:00")) -
                          datetime.fromisoformat("2021-12-31T15:00:00+00:00")).total_seconds() / 86400 for s in computed])
        fig, axes = plt.subplots(2, 1, figsize=(10, 4.6), sharex=True)
        axes[0].scatter(days, rain, s=1, color="#3b6ea8")
        axes[0].set_ylabel("max gauge rain (mm/10 min)")
        axes[1].scatter(days, ratios, s=1, color="#c0392b")
        axes[1].set_ylabel("active block ratio")
        axes[1].set_xlabel("day of 2022 (KST); gaps are intervals beyond the missing-gauge limit")
        fig.tight_layout()
        fig.savefig(RESULTS / "year_active_blocks.png", dpi=130)
        plt.close(fig)
    print(json.dumps(summary, indent=2, ensure_ascii=False)[:6000])


if __name__ == "__main__":
    {"events": events, "rates": rates, "year": year, "report": report}[sys.argv[1]]()
