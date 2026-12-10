"""Numerical sensitivity of WCA2D continuations to perturbations the size of a float32 snapshot (run in WSL).

    python scripts/probes/whatif_sensitivity.py <run_id> --snapshots 90 100 --out docs/results/whatif-sensitivity/<run_id>.json

1. Replay: the run is recomputed from depth 0 with its recorded rainfall, which must reproduce the saved snapshot
   frame. From that float64 state the next intervals are continued four ways: unchanged, rounded to float32 (what a
   what-if branch starts from), and with relative noise of 1e-9 m and 1e-6 m on wet cells. Each is compared with the
   saved frames of the original run.
2. Twin spread: single what-if twins (seeds 1 to 8) of a 60-minute baseline with the current rain continuing, each
   reporting how far the Seoul flooded area, deepest water and district areas moved.
The source run folder is only read; what-if results are written to a temporary folder.
"""

import argparse
from datetime import timedelta
import json
from pathlib import Path
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from antiflood import history, regions, whatif  # noqa: E402
from antiflood.data import ROOT, SEOUL_CRS, RainInterval, dataset_dir, parse_utc  # noqa: E402
from antiflood.simulation import SimulationSession  # noqa: E402
from antiflood.whatif import WhatIfExecutor, WhatIfRequest, flooded_km2  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run_id")
    parser.add_argument("--snapshots", type=int, nargs="+", default=[90, 100])
    parser.add_argument("--intervals", type=int, default=3)
    parser.add_argument("--seeds", type=int, default=8)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = (ROOT / "outputs/frames").resolve()
    source = root / args.run_id
    executor = WhatIfExecutor(root, dataset_dir(), threads=4)
    info = history.read_metadata(source)
    grid, tiles, _ = executor.grid_for(info, source, 1.0)
    gauge_map = np.load(source / "gauge_map.npy")
    cells = np.flatnonzero(regions.seoul_cells(grid.valid, grid.affine, SEOUL_CRS).ravel())

    def session_at(time):
        return SimulationSession(grid, tiles, executor.engine, gauge_map, len(info["gauges"]), time, 4, "optimized",
                                 int(info.get("block_cells") or 16))

    def feed(session, k):
        frame = history.read_frame(source, f"{k:05d}")
        session.set_rain(RainInterval(session.time, parse_utc(frame["time"]), parse_utc(frame["rain_observed_at"]),
                                      np.asarray(frame["rain_interval_mm"]), (), tuple(frame.get("rain_quality") or ())))
        while not session.advance_step():
            pass
        session.interval = None

    report = {"run_id": args.run_id, "intervals": args.intervals, "replay": {}, "twins": {}}
    replay = session_at(parse_utc(history.read_frame(source, "00000")["time"]) - timedelta(minutes=10))
    done = -1
    for snapshot in sorted(args.snapshots):
        for k in range(done + 1, snapshot + 1):
            feed(replay, k)
        done = snapshot
        saved = np.asarray(history.load_depth(source, f"{snapshot:05d}")).ravel()
        exact, deepest = replay.depth.copy(), replay.budget[4]
        rng = np.random.default_rng(0)
        starts = {"float64": exact, "float32": exact.astype(np.float32).astype(np.float64)}
        for size in (1e-9, 1e-6):
            starts[f"noise_{size:g}_m"] = np.where(exact > 0, exact + rng.uniform(-size, size, exact.size), 0).clip(0)
        result = {"replayed_frame_matches_saved": bool(np.array_equal(exact.astype(np.float32), saved)), "variants": {}}
        for name, depth in starts.items():
            branch = session_at(replay.time)
            branch.depth[:] = depth
            branch.budget[4] = deepest
            rows = []
            for k in range(snapshot + 1, snapshot + 1 + args.intervals):
                feed(branch, k)
                original = np.asarray(history.load_depth(source, f"{k:05d}"), dtype=np.float64).ravel()
                difference = np.abs(branch.depth - original)
                rows.append({"frame": k, "max_abs_difference_m": float(difference.max()),
                             "cells_over_1mm": int((difference > 1e-3).sum()),
                             "cells_over_1cm": int((difference > 1e-2).sum()),
                             "seoul_flooded_km2": [flooded_km2(branch.depth, cells), flooded_km2(original, cells)],
                             "seoul_max_depth_m": [float(branch.depth[cells].max()), float(original[cells].max())]})
            result["variants"][name] = rows
        report["replay"][f"{snapshot:05d}"] = result

        members = []
        for seed in range(1, args.seeds + 1):
            whatif.TWIN_SEEDS = (seed,)
            with tempfile.TemporaryDirectory() as temporary:
                (Path(temporary) / args.run_id).symlink_to(source)
                sensitivity = WhatIfExecutor(Path(temporary), dataset_dir(), threads=4).run(
                    WhatIfRequest(f"{args.run_id}_{snapshot:05d}", 60, "continue_current", 1.0, 1.0))["sensitivity"]
            members.append({"seed": seed, **{key: sensitivity[key] for key in (
                "final_flooded_area_km2", "peak_flooded_area_km2", "ever_flooded_area_km2", "max_depth_m",
                "district_flooded_area_km2")}})
        report["twins"][f"{snapshot:05d}"] = members
        print(json.dumps({"snapshot": snapshot, "replay": result["replayed_frame_matches_saved"],
                          "float32_max_diff": max(r["max_abs_difference_m"] for r in result["variants"]["float32"]),
                          "twin_final_max": max(m["final_flooded_area_km2"] for m in members)}), flush=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
