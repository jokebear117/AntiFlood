"""Check the four 12-interval TCP runs and report their paired publication times."""
import argparse
import json
from pathlib import Path

import netCDF4
import numpy as np


def records(run, key):
    with (run / (key + ".ndjson")).open(encoding="utf-8") as rows:
        return [json.loads(line) for line in rows]


def measurements(run):
    clocks = {"latency_s", "engine_s", "grid_map_s", "frame_ready_s"}
    return [{k: v for k, v in row.items() if k not in clocks} for row in records(run, "intervals")]


def check_outputs(ref, run):
    observed = measurements(run)
    if len(observed) != 12 or observed != measurements(ref):
        raise ValueError(f"Interval count or water budget differs at {run.name}")
    files = ["analysis.ndjson", "events.ndjson", "forcing.ndjson", "dashboard/index.json"]
    files.extend(f"dashboard/{i}-{field}.png" for i in range(12) for field in ("depth", "rain"))
    for file in files:
        if (ref / file).read_bytes() != (run / file).read_bytes():
            raise ValueError(f"{run.name}: {file} differs")
    with netCDF4.Dataset(ref / "frames.nc") as a, netCDF4.Dataset(run / "frames.nc") as b:
        a.set_auto_mask(False)
        b.set_auto_mask(False)
        if len(a["time"]) != 12 or not np.array_equal(a["time"][:], b["time"][:]):
            raise ValueError("Frame timestamps differ")
        for key in ("water_surface_elevation_m", "max_local_depth_m", "flooded_open_fraction"):
            for i in range(12):
                if not np.array_equal(a[key][i], b[key][i], equal_nan=True):
                    raise ValueError(f"{run.name}: {key} differs at {i}")


def compare(root):
    # Original run labels, in execution order (baseline, final, final, baseline).
    names = ["base3", "current1", "current2", "base2"]
    means = []
    for name in names:
        run = root / name
        if name != names[0]:
            check_outputs(root / names[0], run)
        rows = records(run, "stream")
        if (len(rows) != 12 or len(records(run, "forcing")) != 12
                or any(r["seq"] != i or not r["published_at"] >= r["dequeued_at"] >= r["sent_at"]
                       for i, r in enumerate(rows))):
            raise ValueError(f"{name}: invalid trace")
        means.append(np.mean([[r["published_at"] - r[k] for k in ("dequeued_at", "sent_at")] for r in rows], axis=0))
        print(name, "dequeue / send to publication (s)", *means[-1])
    before = (means[0] + means[3]) / 2
    after = (means[1] + means[2]) / 2
    print("baseline", *before, "final", *after, "reduction (%)", *(100 * (1 - after / before)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    compare(parser.parse_args().runs)
