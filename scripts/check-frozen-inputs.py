"""Check the pinned rainfall and static inputs without writing to the dataset.

The default grid station mapping (processed/spatial_mapping/seoul_gauges_30m.npz) is derived: the run recomputes it
from the DEM and the station locations, both checked here by hash. Its recorded file hash is kept but cannot be
reproduced, since the original bytes were lost and the ZIP bytes of an .npz depend on the NumPy version. It is
checked by content instead: the mapping the run uses must name the nearest station for every valid cell.
"""

import argparse
from hashlib import file_digest
import json
from pathlib import Path

import numpy as np

from antiflood import data
from antiflood.data import dataset_dir

ROOT = Path(__file__).resolve().parents[1]
DERIVED_MAPPING = "processed/spatial_mapping/seoul_gauges_30m.npz"
FROZEN_RAINFALL = "dd29a864a4248c24213333fd8f08494fbe5d1f1dfcbceec877f61f87cc3e5aa7"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    dataset = dataset_dir()
    rainfall = json.loads((ROOT / "Dataset/manifest.json").read_text(encoding="utf-8"))["rainfall"]
    static = json.loads((ROOT / "dataset-audit/spatial_consistency.json").read_text(encoding="utf-8"))
    checks = {rainfall["path"]: FROZEN_RAINFALL,
              rainfall["station_mapping"]["path"]: rainfall["station_mapping"]["sha256"]}
    sources = [*static["dem"]["sources"], static["gauges"]["source"], static["drainage"],
               static["regions"]["processed_2022"], static["regions"]["processed_2025"]]
    checks.update({item["path"].removeprefix("Dataset/"): item["sha256"] for item in sources})
    evidence = {}
    for relative, expected in checks.items():
        try:
            with (dataset / relative).open("rb") as handle:
                observed = file_digest(handle, "sha256").hexdigest()
        except FileNotFoundError:
            observed = None
        evidence[relative] = {"expected_sha256": expected, "observed_sha256": observed, "match": observed == expected}
    if all(item["match"] for item in evidence.values()):
        evidence[DERIVED_MAPPING] = mapping_evidence(dataset, static["gauges"]["default_grid_mapping"]["sha256"])
    report = json.dumps(evidence, indent=2) + "\n"
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(report, encoding="utf-8")
    print(report, end="")
    return 0 if all(item["match"] for item in evidence.values()) else 1


def mapping_evidence(dataset, recorded_sha256):
    grid = data.load_grid(dataset, bounds=data.DEFAULT_BOUNDS, drainage="uniform", drain_mm_h=5,
                          use_drain_raster=False, drainage_scale=1, boundary="open")
    rows, cols = np.nonzero(grid.valid)
    x, y = grid.affine * (cols + 0.5, rows + 0.5)
    points = data.read_gauge_points(dataset)
    nearest, nearest_index = np.full(len(rows), np.inf), np.full(len(rows), -1)
    for index, (_, gx, gy, _) in enumerate(points):
        distance = np.hypot(x - gx, y - gy)
        closer = distance < nearest
        nearest_index[closer], nearest[closer] = index, distance[closer]
    selected, mapping = data.load_gauges(dataset, grid)
    used = np.array([points.index(point) for point in selected])[mapping[grid.valid]]
    mismatched = int(np.count_nonzero(used != nearest_index))
    return {"checked_by": "content", "recorded_sha256": recorded_sha256, "valid_cells": int(len(rows)),
            "stations_used": len(selected), "mismatched_nearest_cells": mismatched, "match": mismatched == 0}


if __name__ == "__main__":
    raise SystemExit(main())
