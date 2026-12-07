"""Q8: Fair Reference against Optimized on the frozen input, five primary windows, three repeats.

Run from a clean checkout in WSL, with nothing else CPU-heavy running:
    ANTIFLOOD_DATASET=<repo>/Dataset ANTIFLOOD_OUTPUT=<out> python scripts/audit/q8_fair_events.py run
    ANTIFLOOD_OUTPUT=<out> python scripts/audit/q8_fair_events.py report
Each run uses stream-experiment.stream_run, so the protocol matches the historical events table except that the
baseline is Fair Reference. Other processes' CPU use is sampled around every run so a contaminated run is visible."""

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("stream_experiment", ROOT / "scripts/stream-experiment.py")
se = importlib.util.module_from_spec(spec)
spec.loader.exec_module(se)

FOLDER = se.OUTPUT / "experiments" / "fair-events"
RECORDS = FOLDER / "events.jsonl"
MODES = ("fair", "optimized")


def other_cpu():
    """CPU percent of every process not started by this run, from two ps samples one second apart."""
    def sample():
        out = subprocess.run(["ps", "-eo", "pid=,times=,args="], capture_output=True, text=True).stdout
        return {int(p[0]): (int(p[1]), p[2] if len(p) > 2 else "") for p in (l.split(None, 2) for l in out.splitlines())}
    mine = os.getpid()
    a = sample()
    time.sleep(1.0)
    b = sample()
    busy = {pid: (b[pid][0] - a[pid][0]) * 100 for pid in b if pid in a and pid != mine and b[pid][0] > a[pid][0]}
    return {"cpu_percent": sum(busy.values()), "processes": [b[p][1][:80] for p in busy],
            "loadavg": Path("/proc/loadavg").read_text().split()[:3]}


def run():
    revision = se.git_commit()
    if not revision or se.git_dirty() is not False:
        raise RuntimeError("Timing needs a clean, identifiable checkout.")
    source = se.source_digest()
    windows = [w for w in se.WINDOWS.values() if w["tier"] == "primary"]
    FOLDER.mkdir(parents=True, exist_ok=True)
    for repeat in (1, 2, 3):
        order = MODES if repeat != 2 else MODES[::-1]
        for window in windows:
            for mode in order:
                before = other_cpu()
                row = se.stream_run(window["id"], mode, 0, 1 if repeat == 1 else 0)
                after = other_cpu()
                if se.git_commit() != revision or se.source_digest() != source or se.git_dirty() is not False:
                    raise RuntimeError("Source changed during timing.")
                row = {**row, "event": window["kind"], "repeat": repeat, "other_cpu_before": before,
                       "other_cpu_after": after}
                se.record("events", row, FOLDER)
                print(window["kind"], mode, repeat, round(row["calculation_seconds"], 2),
                      before["cpu_percent"], after["cpu_percent"], flush=True)


def report():
    from antiflood.comparison import verify_runs
    rows = [json.loads(l) for l in RECORDS.read_text(encoding="utf-8").splitlines()]
    out = {"commit": sorted({r["git_commit"] for r in rows}), "dirty": sorted({bool(r["git_dirty"]) for r in rows}),
           "threads": sorted({r["threads"] for r in rows}), "events": {}}
    for kind in dict.fromkeys(r["event"] for r in rows):
        by = {m: [r for r in rows if r["event"] == kind and r["mode"] == m] for m in MODES}
        fair, opt = (median(r["calculation_seconds"] for r in by[m]) for m in MODES)
        first = {m: next(r for r in by[m] if r["repeat"] == 1) for m in MODES}
        check = verify_runs(se.OUTPUT / "frames" / first["fair"]["run_ids"][0],
                            se.OUTPUT / "frames" / first["optimized"]["run_ids"][0])
        frame = json.loads(sorted((se.OUTPUT / "frames" / first["optimized"]["run_ids"][0]).glob("[0-9]*.json"))[-1]
                           .read_text(encoding="utf-8"))
        out["events"][kind] = {
            "intervals": first["fair"]["intervals_computed"], "repeats": [len(by[m]) for m in MODES],
            "fair_s": [round(r["calculation_seconds"], 3) for r in by["fair"]],
            "optimized_s": [round(r["calculation_seconds"], 3) for r in by["optimized"]],
            "fair_median_s": fair, "optimized_median_s": opt,
            "reduction_pct": 100 * (1 - opt / fair), "speedup_x": fair / opt,
            "step_weighted_active_block_pct": 100 * frame["cumulative_active_block_steps"]
            / (frame["step_count"] * frame["block_count"]) if "cumulative_active_block_steps" in frame else None,
            "frames_numerically_equal": check.get("numerically_equal"),
            "max_other_cpu_percent": max(max(r["other_cpu_before"]["cpu_percent"], r["other_cpu_after"]["cpu_percent"])
                                         for r in by["fair"] + by["optimized"])}
    path = FOLDER / "report.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    {"run": run, "report": report}[sys.argv[1]]()
