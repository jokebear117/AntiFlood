"""Check the what-if executor on one saved run (run in WSL or Linux).

    python scripts/check-whatif.py <run_id>_<frame> [--intervals 3]

1. Isolation: the source run's files are byte-identical before and after branching.
2. Same-condition branch: feeding the branch the source run's own next intervals reproduces its saved depths
   (the snapshot is stored as float32, so the check reports the largest difference rather than requiring zero).
3. No future data: the same request against a copy holding only frames up to the snapshot gives an identical result.
4. Reuse and determinism: a repeated request is served from storage, and a recomputation is bitwise identical.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from antiflood import history  # noqa: E402
from antiflood.data import ROOT, RainInterval, dataset_dir, parse_utc  # noqa: E402
from antiflood.whatif import WhatIfExecutor, WhatIfRequest  # noqa: E402


def digest(directory):
    hashed = sha256()
    for path in sorted(directory.iterdir()):
        hashed.update(path.name.encode() + path.read_bytes())
    return hashed.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot_id")
    parser.add_argument("--intervals", type=int, default=3)
    args = parser.parse_args()
    root = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "frames"
    run_id, stem = args.snapshot_id.split("_")
    source = root / run_id
    before = digest(source)
    executor = WhatIfExecutor(root, dataset_dir())
    report = {}

    # 2. Same-condition branch with the source's own following rainfall (verification only).
    session, _ = executor.branch(args.snapshot_id)
    start = int(stem)
    for k in range(start + 1, start + 1 + args.intervals):
        frame = history.read_frame(source, f"{k:05d}")
        session.set_rain(RainInterval(session.time, parse_utc(frame["time"]), parse_utc(frame["rain_observed_at"]),
                                      np.asarray(frame["rain_interval_mm"]), (), tuple(frame.get("rain_quality") or ())))
        while not session.advance_step():
            pass
        session.interval = None
        saved = np.asarray(history.load_depth(source, f"{k:05d}"), dtype=np.float64).ravel()
        difference = np.abs(session.depth - saved)
        wet_a, wet_b = session.depth >= 0.05, saved >= 0.05
        report.setdefault("same_condition", []).append({
            "frame": k, "time": frame["time"], "time_matches": session.time == parse_utc(frame["time"]),
            "max_abs_difference_m": float(difference.max()),
            "flood_iou": float((wet_a & wet_b).sum() / max(1, (wet_a | wet_b).sum())),
        })

    # 1, 3, 4. Executor request against the full run and against a copy without future frames.
    request = WhatIfRequest(args.snapshot_id, args.intervals * 10, "continue_current", 1.3, 0.6).normalized()
    result = executor.run(request)
    with tempfile.TemporaryDirectory(dir=root.parent) as temporary:
        partial_root = Path(temporary) / "frames"
        partial = partial_root / run_id
        partial.mkdir(parents=True)
        for path in source.iterdir():
            if path.name[:5].isdigit() and int(path.name[:5]) > start:
                continue
            shutil.copy2(path, partial / path.name)
        isolated = WhatIfExecutor(partial_root, dataset_dir()).run(request)
        same = all(np.array_equal(history.load_depth(root / result["id"], f), history.load_depth(partial_root / isolated["id"], f))
                   for f in (p.stem for p in sorted((root / result["id"]).glob("[0-9][0-9][0-9][0-9][0-9].json"))))
        report["no_future_data"] = {"identical_series": result["series"] == isolated["series"], "identical_depths": same}
    first_depth = history.load_depth(root / result["id"], f"{len(result['map']['frame_ids']) - 1:05d}").copy()
    repeated = executor.run(request)
    shutil.rmtree(root / result["id"])
    recomputed = executor.run(request)
    report["reuse"] = {"second_request_reused": repeated["reused"],
                       "recomputed_bitwise_identical": bool(np.array_equal(
                           first_depth, history.load_depth(root / recomputed["id"], f"{len(recomputed['map']['frame_ids']) - 1:05d}")))}
    report["isolation"] = {"source_unchanged": digest(source) == before}
    report["mass_error_m3"] = recomputed["water_balance"]["error_m3"]
    print(json.dumps(report, indent=1))
    ok = (report["isolation"]["source_unchanged"] and all(r["time_matches"] for r in report["same_condition"])
          and max(r["max_abs_difference_m"] for r in report["same_condition"]) < 1e-4
          and all(report["no_future_data"].values()) and all(report["reuse"].values()))
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
