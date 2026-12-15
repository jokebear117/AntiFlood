"""Offline dry-face sensitivity. Does not write any Replay or model files."""
from hashlib import file_digest
import json
from pathlib import Path
from runpy import run_path

import netCDF4
import numpy as np

depth = run_path(str(Path(__file__).with_name("compare-sfincs-depth.py")))
rows, cols, counts = depth["basis_cells"](Path("Dataset/processed/sfincs_v2/seoul_final"))
paths = [Path("runs")/name/"frames.nc" for name in ("reference", "h1")]
with np.load("h1/face_mapping.npz") as f:
    faces = f["basis_face"][rows, cols]
with netCDF4.Dataset("h1/model/sfincs.nc") as mesh:
    merged = np.asarray(mesh["level"][:])[faces] == 1
with netCDF4.Dataset("h1/model/sfincs_subgrid.nc") as table:
    bed = np.asarray(table["z_zmin"][:])[faces]
stats = {label: [] for label in ("raw", "filtered")}
with netCDF4.Dataset(paths[0]) as ref, netCDF4.Dataset(paths[1]) as alt:
    for nc in (ref, alt):
        nc.set_auto_mask(False)
    if len(ref["time"]) != 176 or any(not np.array_equal(ref[k][:], alt[k][:]) for k in ("time","x","y")):
        raise ValueError("Expected aligned Localized frames")
    for i in range(144,176):
        a,b = [np.rint(nc["flooded_open_fraction"][i][rows,cols]*counts).astype(int) for nc in (ref,alt)]
        x,y = [nc["max_local_depth_m"][i][rows,cols].astype(float) for nc in (ref,alt)]
        zs = alt["water_surface_elevation_m"][i][rows,cols]
        dry = merged & (np.abs(zs-bed) <= 1e-4)
        for label in stats:
            if label == "filtered":
                b, y = np.where(dry,0,b), np.where(dry,0,y)
            union = np.maximum(a,b)
            delta = y-x
            stats[label].append([np.minimum(a,b).sum()/union.sum(), abs(b.sum()-a.sum())*6.25,
                                 np.maximum(b-a,0).sum(), np.maximum(a-b,0).sum(),
                                 np.abs(delta).sum(), np.square(delta).sum(),
                                 np.square(delta[union>0]).sum(), (union>0).sum()])
result = {}
for label, values in stats.items():
    j, area, extra, missing, absolute, squared, wet_sq, n = np.asarray(values).T
    result[label] = dict(jaccard=j.mean(), area_mae_m2=area.mean(), extra=int(extra.sum()),
                         missing=int(missing.sum()), mae_m=absolute.sum()/(32*len(rows)),
                         rmse_m=np.sqrt(squared.sum()/(32*len(rows))),
                         wet_rmse_m=np.sqrt(wet_sq.sum()/n.sum()), wet_cell_intervals=int(n.sum()))
for path in paths + [Path("h1/face_mapping.npz"), Path("h1/model/sfincs_subgrid.nc")]:
    with path.open("rb") as f:
        result.setdefault("sha256", {})[str(path)] = file_digest(f, "sha256").hexdigest()
print(json.dumps(result, indent=2, allow_nan=False))
