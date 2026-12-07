"""Final Fair Reference against Optimized timing on the frozen input, five primary windows, three repeats.

Differences from q8_fair_events.py: every repeat saves every frame, the order alternates F-O, O-F, F-O inside each
window, other processes' CPU is sampled every second during each run, and both bitwise and numerical equality are
recorded for every repeat. The source is identified by source_sha256 and the hash of `git diff HEAD`, so the
measurement is tied to exact code even before it is committed. Run in WSL with nothing else CPU-heavy:
    ANTIFLOOD_OUTPUT=<out> python scripts/audit/final_timing.py run
    ANTIFLOOD_OUTPUT=<out> python scripts/audit/final_timing.py report
"""

import hashlib
import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("stream_experiment", ROOT / "scripts/stream-experiment.py")
se = importlib.util.module_from_spec(spec)
spec.loader.exec_module(se)

FOLDER = se.OUTPUT / "experiments" / "final-timing"
RECORDS = FOLDER / "events.jsonl"
MODES = ("fair", "optimized")
TICK = os.sysconf("SC_CLK_TCK")


def tree(root):
    children = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = stat.read_text().rsplit(")", 1)[1].split()
            children.setdefault(int(fields[1]), []).append(int(stat.parent.name))
        except (OSError, IndexError, ValueError):
            pass
    found, todo = set(), [root]
    while todo:
        pid = todo.pop()
        found.add(pid)
        todo.extend(children.get(pid, []))
    return found


def cpu_ticks():
    ticks = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            text = stat.read_text()
            name = text[text.index("(") + 1:text.rindex(")")]
            fields = text.rsplit(")", 1)[1].split()
            ticks[int(stat.parent.name)] = (int(fields[11]) + int(fields[12]), name)
        except (OSError, IndexError, ValueError):
            pass
    return ticks


def steal():
    return int(Path("/proc/stat").read_text().split("\n", 1)[0].split()[8])


class Sampler(threading.Thread):
    """Per-second CPU percent of Linux processes outside this script's process tree, plus VM steal time."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.samples = []

    def run(self):
        before, steal_before, at = cpu_ticks(), steal(), time.monotonic()
        while not self.stop.wait(1.0):
            now, steal_now, t = cpu_ticks(), steal(), time.monotonic()
            mine = tree(os.getpid())
            busy = {pid: (now[pid][0] - before[pid][0]) / TICK / (t - at) * 100 for pid in now
                    if pid in before and pid not in mine and now[pid][0] > before[pid][0]}
            self.samples.append({"other_cpu_percent": round(sum(busy.values()), 1),
                                 "steal_percent": round((steal_now - steal_before) / TICK / (t - at) * 100, 1),
                                 "top": sorted(((round(v, 1), now[p][1]) for p, v in busy.items()), reverse=True)[:3]})
            before, steal_before, at = now, steal_now, t

    def summary(self):
        other = [s["other_cpu_percent"] for s in self.samples] or [0.0]
        return {"samples": len(self.samples), "other_cpu_mean_percent": round(sum(other) / len(other), 2),
                "other_cpu_max_percent": max(other), "seconds_over_50_percent": sum(v > 50 for v in other),
                "steal_max_percent": max((s["steal_percent"] for s in self.samples), default=0.0),
                "busiest": max(self.samples, key=lambda s: s["other_cpu_percent"])["top"] if self.samples else []}


def code_identity():
    diff = se.git("diff", "HEAD", "--", "src", "engine", "scripts") or ""
    return {"git_commit": se.git_commit(), "git_dirty": se.git_dirty(), "source_sha256": se.source_digest(),
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(), "diff": diff}


def run():
    identity = code_identity()
    windows = [w for w in se.WINDOWS.values() if w["tier"] == "primary"]
    FOLDER.mkdir(parents=True, exist_ok=True)
    (FOLDER / "working-tree.diff").write_text(identity.pop("diff"), encoding="utf-8")
    for repeat in (1, 2, 3):
        order = MODES if repeat != 2 else MODES[::-1]
        for window in windows:
            for mode in order:
                sampler = Sampler()
                sampler.start()
                row = se.stream_run(window["id"], mode, 0, 1)
                sampler.stop.set()
                sampler.join()
                now = code_identity()
                now.pop("diff")
                if now != identity:
                    raise RuntimeError("Source changed during timing.")
                row = {**row, **identity, "event": window["kind"], "repeat": repeat, "order": list(order),
                       "other_cpu_during": sampler.summary()}
                se.record("events", row, FOLDER)
                print(window["kind"], mode, repeat, round(row["calculation_seconds"], 2),
                      row["other_cpu_during"]["other_cpu_max_percent"], flush=True)


def report():
    from antiflood.comparison import verify_runs
    rows = [json.loads(l) for l in RECORDS.read_text(encoding="utf-8").splitlines()]
    out = {key: sorted({r[key] for r in rows}) for key in ("git_commit", "source_sha256", "diff_sha256", "threads",
                                                           "save_every", "block_cells")}
    out["events"] = {}
    for kind in dict.fromkeys(r["event"] for r in rows):
        by = {m: sorted((r for r in rows if r["event"] == kind and r["mode"] == m), key=lambda r: r["repeat"]) for m in MODES}
        fair, opt = (median(r["calculation_seconds"] for r in by[m]) for m in MODES)
        checks = [verify_runs(se.OUTPUT / "frames" / f["run_ids"][0], se.OUTPUT / "frames" / o["run_ids"][0])
                  for f, o in zip(by["fair"], by["optimized"], strict=True)]
        frame = json.loads(sorted((se.OUTPUT / "frames" / by["optimized"][0]["run_ids"][0]).glob("[0-9]*.json"))[-1]
                           .read_text(encoding="utf-8"))
        out["events"][kind] = {
            "intervals": by["fair"][0]["intervals_computed"], "repeats": [len(by[m]) for m in MODES],
            "fair_s": [round(r["calculation_seconds"], 3) for r in by["fair"]],
            "optimized_s": [round(r["calculation_seconds"], 3) for r in by["optimized"]],
            "fair_median_s": fair, "optimized_median_s": opt,
            "reduction_pct": 100 * (1 - opt / fair), "speedup_x": fair / opt,
            "per_repeat_speedup_x": [f["calculation_seconds"] / o["calculation_seconds"]
                                     for f, o in zip(by["fair"], by["optimized"])],
            "step_weighted_active_block_pct": 100 * frame["cumulative_active_block_steps"]
            / (frame["step_count"] * frame["block_count"]),
            "bitwise_equal_every_repeat": all(c["bitwise_equal"] for c in checks),
            "numerically_equal_every_repeat": all(c["numerically_equal"] for c in checks),
            "frames_compared": [c["frames_compared"] for c in checks],
            "other_cpu_max_percent": max(r["other_cpu_during"]["other_cpu_max_percent"] for r in by["fair"] + by["optimized"]),
            "other_cpu_mean_percent_max": max(r["other_cpu_during"]["other_cpu_mean_percent"] for r in by["fair"] + by["optimized"]),
            "steal_max_percent": max(r["other_cpu_during"]["steal_max_percent"] for r in by["fair"] + by["optimized"]),
        }
    path = FOLDER / "report.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    {"run": run, "report": report}[sys.argv[1]]()
