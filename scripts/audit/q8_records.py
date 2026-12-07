"""Q8: recount the published performance numbers from the raw records and saved run frames.
Writes outputs/audit/independent/q8_records.json. No timing is re-measured here."""

import csv
import json
from statistics import median

import numpy as np

from common import ROOT, write

RESULTS = ROOT / "docs/results"
FRAMES = ROOT / "outputs/frames"
PUBLISHED = {  # docs/RESEARCH.md 4.3 and README: reference s, optimized s, reduction %
    "2022-08-07T22:10": ("extreme", 152.28, 102.72, 32.5),
    "2022-06-13T12:40": ("localized", 11.86, 2.19, 81.6),
    "2022-08-30T01:00": ("widespread_long", 17.74, 3.56, 79.9),
    "2022-08-15T18:20": ("weak", 21.97, 4.73, 78.5),
    "2022-08-01T10:50": ("dry", 3.81, 0.71, 81.3),
}


def last_frame(run_id):
    matches = list(FRAMES.glob(run_id + "*"))
    if not matches:
        return None
    frames = sorted(matches[0].glob("[0-9][0-9][0-9][0-9][0-9].json"))
    return json.loads(frames[-1].read_text(encoding="utf-8")) if frames else None


def events():
    rows = [json.loads(line) for line in (RESULTS / "stream/events.jsonl").read_text(encoding="utf-8").splitlines()]
    out = {}
    for start, (name, ref_pub, opt_pub, red_pub) in PUBLISHED.items():
        ref = [r for r in rows if r["start"] == start and r["mode"] == "reference" and r["status"] == "completed"]
        opt = [r for r in rows if r["start"] == start and r["mode"] == "optimized" and r["status"] == "completed"]
        rm, om = median(r["calculation_seconds"] for r in ref), median(r["calculation_seconds"] for r in opt)
        item = {"repeats": [len(ref), len(opt)], "reference_median_s": rm, "optimized_median_s": om,
                "reduction_pct": 100 * (1 - om / rm), "speedup_x": rm / om,
                "published": {"reference_s": ref_pub, "optimized_s": opt_pub, "reduction_pct": red_pub},
                "threads": sorted({r["threads"] for r in ref + opt}), "git_commits": sorted({r["git_commit"][:7] for r in ref + opt}),
                "git_dirty": sorted({bool(r["git_dirty"]) for r in ref + opt})}
        # Kernel work from the saved frames of the first repeat.
        run_ids = {r["mode"]: (r["run_ids"] or [None])[0] for r in ref + opt if r["repeat"] == 1}
        o = last_frame(run_ids.get("optimized") or "") if run_ids.get("optimized") else None
        r = last_frame(run_ids.get("reference") or "") if run_ids.get("reference") else None
        if o and r:
            possible = o["step_count"] * o["valid_cell_count"]
            item["kernel_work"] = {
                "steps": [r["step_count"], o["step_count"]],
                "outflow_calls_reduction_pct": 100 * (1 - o["cumulative_cell_updates"] / possible),
                "flux_updates_reduction_pct": 100 * (1 - o["cumulative_flux_updates"] / possible),
                "step_weighted_active_block_pct": (100 * o["cumulative_active_block_steps"] / (o["step_count"] * o["block_count"])
                                                   if "cumulative_active_block_steps" in o else None),
                "reference_outflow_calls": r["cumulative_cell_updates"]}
        item["matches_published"] = bool(abs(rm - ref_pub) < 0.01 and abs(om - opt_pub) < 0.01
                                         and abs(item["reduction_pct"] - red_pub) < 0.05)
        out[name] = item
    return out


def extreme_intervals():
    def read(mode):
        with (RESULTS / f"stream/intervals_extreme_{mode}.csv").open(encoding="utf-8") as f:
            return list(csv.DictReader(f))
    ref, opt = read("reference"), read("optimized")
    ratio = np.array([float(a["calculation_seconds"]) / float(b["calculation_seconds"]) for a, b in zip(ref, opt)])
    active = np.array([float(b["active_block_ratio"]) for b in opt])
    steps = np.array([int(b["steps"]) for b in opt])
    return {"intervals": len(ratio), "median_speedup_x": float(np.median(ratio)), "min_speedup_x": float(ratio.min()),
            "corr_speedup_vs_active": float(np.corrcoef(ratio, active)[0, 1]),
            "intervals_slower_than_reference": int((ratio < 1).sum()),
            "steps_share_when_active_over_40pct": float(steps[active > 0.4].sum() / steps.sum())}


def fair_pilot():
    data = json.loads((RESULTS / "system-audit/REGRESSION_RESULTS.json").read_text(encoding="utf-8"))
    found = {}

    def walk(node, path=""):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, (int, float)) and "calculation" in path and any(m in path for m in ("reference", "fair", "optimized", "original")):
            found[path] = node
    walk(data)
    return found


def main():
    ev = events()
    results = {"events_old_input": ev, "extreme_interval_records": extreme_intervals(), "fair_pilot_numbers": fair_pilot()}
    results["all_published_numbers_reproduced"] = all(v["matches_published"] for v in ev.values())
    write("q8_records.json", results)
    print(json.dumps(results, indent=1, ensure_ascii=False, default=float))


if __name__ == "__main__":
    main()
