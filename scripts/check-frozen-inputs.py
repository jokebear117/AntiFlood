"""Check the pinned rainfall and static inputs without writing to the dataset."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path

from antiflood.data import dataset_dir

ROOT = Path(__file__).resolve().parents[1]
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
    sources = [*static["dem"]["sources"], static["gauges"]["default_grid_mapping"], static["drainage"],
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
    report = json.dumps(evidence, indent=2) + "\n"
    if args.evidence:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(report, encoding="utf-8")
    print(report, end="")
    return 0 if all(item["match"] for item in evidence.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())

