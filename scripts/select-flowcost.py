"""Choose one protected subset by terrain-weighted sibling variance."""
import json
from pathlib import Path

import numpy as np

from antiflood.sfincs_v2.coarsening import merge_cost, seoul_candidates, select_merges, siblings

root = Path("Dataset/processed/sfincs_v2")
mask, features, protected = seoul_candidates(root / "seoul_final", root / "spatial_model")
old, eligible, cost, reasons = select_merges(mask, features, protected)
if (int(old.sum()), int(eligible.sum())) != (6071, 102103):
    raise ValueError("Frozen selection differs from the published model")

# Protect four-neighbour sinks in the lowest open ground, including across parent edges.
z = features[..., 0] * 5 - features[..., 1] * 2
p = np.pad(z, 1, constant_values=np.nan)
rim = np.minimum.reduce([p[2:, 1:-1], p[:-2, 1:-1], p[1:-1, 2:], p[1:-1, :-2]])
sink = siblings((z < rim) | ~np.isfinite(rim)).any(axis=2)
allowed = eligible & ~sink
weighted = merge_cost(features * [2, 2, 1, 1, 1])
target = round(0.70 * int(eligible.sum()))
k = min(target, int(allowed.sum()))
threshold = np.partition(weighted[allowed], k - 1)[k - 1]
selected = allowed & (weighted <= threshold)
if not np.all(eligible[selected]) or not np.isfinite(threshold):
    raise ValueError("Invalid protected selection")

report = {"eligible": int(eligible.sum()), "sink_or_unknown_excluded": int((sink & eligible).sum()),
          "threshold": float(threshold), "parents": int(selected.sum()),
          "expected_faces": int(np.count_nonzero(mask) - 3 * selected.sum()),
          "protected": reasons, "sse_quantiles": {}}
for q in (0.1, 0.25, 0.5, 0.7, 0.9, 1):
    report["sse_quantiles"][str(q)] = {
        "original": float(np.quantile(cost[eligible], q)),
        "weighted_after_protection": float(np.quantile(weighted[allowed], q))}
with open("h1.npz", "xb") as f:
    np.savez_compressed(f, mixed=selected)
print(json.dumps(report, indent=2))
