"""Find the sensitivity result of a specific completed observed event run."""

from functools import lru_cache
import json

import numpy as np

from .data import ROOT


def for_run(run_id, info):
    if info.get("kind") or info.get("status") != "completed":
        return None
    scenario, grid = info["scenario"], info["map"]
    for path in sorted((ROOT / "docs/results/boundary").glob("*/summary.json")):
        try:
            comparison = json.loads(path.read_text(encoding="utf-8"))
            cells = path.with_name("cells.npz")
            if (comparison["schema"] == 1 and run_id in comparison["run_ids"]
                    and comparison["scenario"] == scenario
                    and comparison["grid"] == {"crs": grid["grid_crs"], "shape": grid["grid_shape"],
                                                "transform": grid["grid_transform"]}
                    and cells.is_file()):
                return cells, {key: comparison[key] for key in
                               ("run_ids", "threshold_m", "sensitive_km2", "conditions", "rule")}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


@lru_cache(maxsize=4)
def sensitive_mask(path):
    with np.load(path, allow_pickle=False) as arrays:
        mask = arrays["sensitive"]
    mask.setflags(write=False)
    return mask
