"""Extract interval evidence from the nine original grid runs, without modifying them."""
import csv
from contextlib import ExitStack
import json
from pathlib import Path
from runpy import run_path
import sys

import netCDF4
import numpy as np

depth = run_path(str(Path(__file__).with_name("compare-sfincs-depth.py")))
rows, cols, counts = depth["basis_cells"](Path("Dataset/processed/sfincs_v2/seoul_final"))
writer = csv.writer(sys.stdout, lineterminator="\n")
writer.writerow("window seq end dry infiltration_m3 area_m2 city_m2 ref_s simple_s mixed_s simple_intersection simple_union mixed_intersection mixed_union".split())
for window in depth["WINDOWS"]:
    paths = [Path(sys.argv[1]) / f"eval-{window}-{model}" for model in depth["MODELS"]]
    with ExitStack() as stack:
        frames = [stack.enter_context(netCDF4.Dataset(p / "frames.nc")) for p in paths]
        for nc in frames:
            nc.set_auto_mask(False)
            for key in ("time", "x", "y"):
                if not np.array_equal(nc[key][:], frames[0][key][:]):
                    raise ValueError(f"Misaligned {window} {key}")
        streams = [stack.enter_context((p / "stream.ndjson").open()) for p in paths]
        forcing, analysis, budget = [stack.enter_context((paths[0] / name).open())
                                     for name in ("forcing.ndjson", "analysis.ndjson", "budgets.csv")]
        for i, (rain, line, b, *logs) in enumerate(zip(forcing, analysis, csv.DictReader(budget), *streams, strict=True)):
            gauges = json.loads(rain)["gauge_mm"]
            a = json.loads(line)
            records = list(map(json.loads, logs))
            assert len(gauges) == 47 and i == a["interval"]
            assert all(r["seq"] == i and r["interval_end"] == a["time"] for r in records)
            pairs = [""] * 4
            if not a["spinup"]:
                wet = [np.rint(n["flooded_open_fraction"][i][rows, cols] * counts).astype(int) for n in frames]
                assert all(np.all((w >= 0) & (w <= counts)) for w in wet)
                pairs = [op(wet[0], w).sum() for w in wet[1:] for op in (np.minimum, np.maximum)]
            writer.writerow([window, i, a["time"], int(not any(gauges)), b["infiltration_m3"],
                             b["flooded_area_m2"], a["city"]["flooded_m2"],
                             *(r["engine_s"] for r in records), *pairs])
