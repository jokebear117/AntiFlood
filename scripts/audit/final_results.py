"""Seoul and district results of one extreme-rain run against the same run before the FABDEM fix.

    PYTHONPATH=src python scripts/audit/final_results.py <run before fix> <run after fix>
Writes docs/results/final-review/representative.json. Uses the same Seoul and district masks as the dashboard.
"""

import argparse
import json

import numpy as np

from antiflood import analysis, regions
from antiflood.data import ROOT, dataset_dir

KM2 = analysis.CELL_AREA_M2 / 1e6


def summarize(run):
    seoul, valid = run.seoul, run.valid
    peak = run.maximum()
    areas = []
    for i in range(len(run.frames)):
        depth = run.depth(i)
        areas.append(int(np.count_nonzero(seoul & (depth >= analysis.FLOOD_M))))
        run._cache.pop(("depth", i), None)
    top = int(np.argmax(areas))
    ids = regions.run_index(run, "district")
    names = regions.catalog().items["district"]
    flooded = peak >= analysis.FLOOD_M
    districts = sorted(({"name": item["name"], "event_flooded_km2": round(int(np.count_nonzero(flooded & (ids == i))) * KM2, 4),
                         "event_max_depth_m": round(float(peak[ids == i].max()), 3)}
                        for i, item in enumerate(names) if np.any(ids == i)), key=lambda r: -r["event_flooded_km2"])
    deepest = np.unravel_index(np.argmax(np.where(seoul, peak, -1)), peak.shape)
    return {
        "run_id": run.id, "terrain": run.info["conditions"].get("terrain", "before 7d51146 (not recorded)"),
        "input_sha256": run.info["conditions"]["input_sha256"], "step_count": run.info["step_count"],
        "calculation_seconds": run.info["calculation_seconds"],
        "domain_event_max_depth_m": float(peak[valid].max()), "seoul_event_max_depth_m": float(peak[seoul].max()),
        "seoul_deepest_cell": [int(deepest[0]), int(deepest[1])],
        "seoul_event_flooded_km2": round(int(np.count_nonzero(seoul & flooded)) * KM2, 4),
        "buffer_event_flooded_km2": round(int(np.count_nonzero(valid & ~seoul & flooded)) * KM2, 4),
        "seoul_peak_simultaneous_km2": round(areas[top] * KM2, 4), "seoul_peak_time": run.frames[top]["time"],
        "seoul_cells_2m_or_deeper": int(np.count_nonzero(seoul & (peak >= 2))),
        "districts_top10": districts[:10], "districts": districts,
    }, flooded & seoul


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before")
    parser.add_argument("after")
    args = parser.parse_args()
    runs = [analysis.RunData(ROOT / "outputs/frames", dataset_dir(), r) for r in (args.before, args.after)]
    if not np.array_equal(runs[0].valid, runs[1].valid) or runs[0].info["scenario"] != runs[1].info["scenario"]:
        raise ValueError("Use two runs of the same event on the same grid.")
    (before, a), (after, b) = (summarize(r) for r in runs)
    out = {"before_fix": before, "after_fix": after,
           "seoul_event_flood_iou": float((a & b).sum() / max(1, (a | b).sum())),
           "note": "Same rainfall input, settings and engine; only the FABDEM merge window differs."}
    path = ROOT / "docs/results/final-review/representative.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for key in ("domain_event_max_depth_m", "seoul_event_max_depth_m", "seoul_event_flooded_km2", "buffer_event_flooded_km2",
                "seoul_peak_simultaneous_km2", "seoul_peak_time", "seoul_cells_2m_or_deeper", "step_count", "calculation_seconds"):
        print(key, before[key], after[key])
    print("iou", out["seoul_event_flood_iou"])
    print([(d["name"], d["event_flooded_km2"]) for d in before["districts_top10"][:5]])
    print([(d["name"], d["event_flooded_km2"]) for d in after["districts_top10"][:5]])


if __name__ == "__main__":
    main()
