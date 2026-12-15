"""Check a pair of Localized runs against the frozen spatial and water-budget gates."""
from hashlib import file_digest
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import sys

import rasterio
import netCDF4
import numpy as np

scripts = Path(__file__).resolve().parent
spec = spec_from_file_location("depth", scripts / "compare-sfincs-depth.py")
depth = module_from_spec(spec)
spec.loader.exec_module(depth)
root = Path("runs")
candidate = sys.argv[1]
depth.MODELS = ("reference", candidate)


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def hotspots(paths, rows, cols, counts):
    # Rank by reference wet pixel-intervals alone, before reading candidate errors.
    blocks, inverse = np.unique(np.column_stack((rows // 20, cols // 20)), axis=0, return_inverse=True)
    totals = np.zeros(len(blocks))
    with netCDF4.Dataset(paths["reference"] / "frames.nc") as ref, netCDF4.Dataset(
            paths[candidate] / "frames.nc") as alt:
        for nc in (ref, alt):
            nc.set_auto_mask(False)
        for i in range(144, 176):
            pixels = np.rint(ref["flooded_open_fraction"][i][rows, cols] * counts)
            totals += np.bincount(inverse, weights=pixels, minlength=len(blocks))
        top = np.argsort(-totals, kind="stable")[:5]
        indices = np.flatnonzero(np.isin(inverse, top))
        rc = rows[indices], cols[indices]
        errors = {b: [] for b in top}
        for i in range(144, 176):
            wet = np.zeros(len(indices), dtype=bool)
            for nc in (ref, alt):
                wet |= np.rint(nc["flooded_open_fraction"][i][rc] * counts[indices]) > 0
            diff = alt["max_local_depth_m"][i][rc].astype(float) - ref["max_local_depth_m"][i][rc]
            for b in top:
                errors[b].extend(diff[wet & (inverse[indices] == b)])
    return [dict(block_row_col=blocks[b].tolist(), reference_pixel_intervals=int(totals[b]),
                 rmse_m=float(np.sqrt(np.mean(np.square(errors[b])))),
                 max_abs_m=float(np.max(np.abs(errors[b])))) for b in top]


def check_grid(model):
    # Measure the active footprint, not the padded box requested by the builder.
    with netCDF4.Dataset(model / "sfincs.nc") as nc:
        active = np.asarray(nc["mask"][:]) > 0
        x, y = [np.asarray(nc[k][:])[active] for k in ("mesh2d_face_x", "mesh2d_face_y")]
        radius = nc.dx / np.exp2(np.asarray(nc["level"][:])[active].astype(float))
        bounds = [(x-radius).min(), (y-radius).min(), (x+radius).max(), (y+radius).max()]
    with netCDF4.Dataset(model / "sfincs_subgrid.nc") as bed, netCDF4.Dataset(model / "sfincs_ini.nc") as ini:
        z = np.asarray(bed["z_zmin"][:])[active]
        zs = np.asarray(ini["zs"][:])[active]
        if not np.isfinite(zs - z).all():
            raise ValueError("Non-finite initial depth")
        wet = zs > z
    return list(map(float, bounds)), np.sort(np.rec.fromarrays([x[wet], y[wet], zs[wet]]))


def diagnose(paths, basis, model):
    rows, cols, counts = basis
    with np.load(model / "face_mapping.npz") as lookup:
        faces = lookup["basis_face"][rows, cols]
    with netCDF4.Dataset(model / "model/sfincs.nc") as mesh:
        merged = np.asarray(mesh["level"][:])[faces] == 1
    with netCDF4.Dataset(model / "model/sfincs_subgrid.nc") as table:
        floor = np.asarray(table["z_zmin"][:])[faces]
    totals = np.zeros(5, dtype=np.int64)
    with netCDF4.Dataset(paths["reference"] / "frames.nc") as ref, netCDF4.Dataset(
            paths[model.name] / "frames.nc") as alt:
        for nc in (ref, alt):
            nc.set_auto_mask(False)
        for i in range(144, 176):
            a, b = [np.rint(nc["flooded_open_fraction"][i][rows, cols] * counts).astype(int)
                    for nc in (ref, alt)]
            zs = alt["water_surface_elevation_m"][i][rows, cols]
            extra = np.maximum(b - a, 0)
            at_bed = merged & (np.abs(zs - floor) <= 1e-4)
            totals += [extra.sum(), extra[merged].sum(), extra[at_bed].sum(),
                       np.maximum(a - b, 0).sum(), np.maximum(a, b).sum()]
    return dict(zip(("extra", "extra_merged", "extra_merged_at_bed_0.1mm",
                     "missing", "union"), totals.tolist()))


def bed_sensitivity(simple, model):
    from antiflood.sfincs_v2.coarsening import siblings

    def floors(directory):
        with np.load(directory / "face_mapping.npz") as f:
            ids = siblings(f["basis_face"])
            low = siblings(f["basis_zmin"]).min(axis=-1)
        coarse = (ids[..., 0] >= 0) & (ids == ids[..., :1]).all(axis=-1)
        with netCDF4.Dataset(directory / "model/sfincs_subgrid.nc") as table:
            bed = np.asarray(table["z_zmin"][:])[ids[..., 0]]
        return coarse, bed - low

    all_parents, delta = floors(simple)
    selected, actual = floors(model)
    if all_parents.sum() != 102103 or not all_parents[selected].all():
        raise ValueError("Simple model is not the protected superset")
    return dict(simple_table_sha256=digest(simple / "model/sfincs_subgrid.nc"),
                shared_max_delta_difference_m=float(np.max(np.abs(delta[selected] - actual[selected]))),
                parents_by_upper_bound_m={str(t): int((all_parents & (delta <= t)).sum())
                                          for t in [0, .005, .01, .025, .05, .1]})


paths, stats, flows, initial = {}, {}, {}, {}
for label in depth.MODELS:
    case = depth.read_json(root / f"{label}.json")
    path, s, flows[label] = depth.experiment(root, case, 32)
    if s["threads"] != 8 or s["spinup_intervals"] != 144:
        raise ValueError("Unexpected threads or spin-up")
    log = (root / f"{label}.log").read_text()
    s["avg_step_s"] = float(re.search(r"Average time step \(s\)\s*:\s*([\d.]+)", log)[1])
    stream = [json.loads(x) for x in (path / "stream.ndjson").read_text().splitlines()]
    s["interval_s"]["to_publish"] = depth.distribution([r["published_at"] - r["dequeued_at"] for r in stream])
    s["bzs_sha256"] = digest(path / "model/sfincs.bzs")
    s["static_model"] = Path(s["static_model"]).name
    s["active_bounds"], initial[label] = check_grid(path / "model")
    s["initial_wet_faces"] = len(initial[label])
    s["mesh_sha256"] = digest(path / "model/sfincs.nc")
    s["subgrid_sha256"] = digest(path / "model/sfincs_subgrid.nc")
    paths[label], stats[label] = path, s

a, b = stats.values()
if (a["event_start"] != b["event_start"] or a["bzs_sha256"] != b["bzs_sha256"]
        or not np.array_equal(*flows.values())):
    raise ValueError("Boundary, rainfall runoff or timing mismatch")
if not np.array_equal(*initial.values()):
    raise ValueError("Initial wet face locations or levels differ")
with rasterio.open("Dataset/processed/sfincs_v2/seoul_final/model_elevation_2p5m.tif") as dem:
    l, bottom, r, t = dem.bounds
    for s in stats.values():
        x0, y0, x1, y1 = s["active_bounds"]
        s["dem_margin_m"] = min(x0-l, y0-bottom, r-x1, t-y1)
basis = depth.basis_cells(Path("Dataset/processed/sfincs_v2/seoul_final"))
frames = depth.compare_frames(paths, 144, *basis)[candidate]
local = hotspots(paths, *basis)
residual = [s["event_flows_m3"]["unresolved_residual_m3"]["signed_sum"] for s in stats.values()]
gates = dict(jaccard=frames["jaccard_5cm"]["mean"] >= .95,
             mae=frames["all_open_land_cells"]["mae_m"] <= .0005,
             rmse=frames["all_open_land_cells"]["rmse_m"] <= .006,
             wet=frames["wet_union_cells_5cm"]["rmse_m"] <= .05,
             area=frames["seoul_area_abs_difference_m2"]["mean"] <= 20000,
             water=abs(residual[1] - residual[0]) <= 5000,
             local=all(region["rmse_m"] <= .05 for region in local))
result = dict(runs=stats, qext_equal=True, initial_wet_levels_equal=True, frames=frames, hotspots=local, gates=gates,
              engine_reduction=1 - b["interval_s"]["engine_s"]["sum"] / a["interval_s"]["engine_s"]["sum"],
              wall_reduction=1 - b["wall_s"] / a["wall_s"])
result["pixel_intervals"] = diagnose(paths, basis, Path(candidate))
if len(sys.argv) > 2:
    result["bed_sensitivity"] = bed_sensitivity(Path(sys.argv[2]), Path(candidate))
print(json.dumps(result, indent=2, allow_nan=False))
