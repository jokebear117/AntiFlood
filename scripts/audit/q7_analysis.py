"""Q7: analysis and display values recomputed from the saved depth arrays.

Usage: q7_analysis.py <seoul run id> <optimized run id with reference> [<small run id for NetCDF>]
Writes outputs/audit/independent/q7_analysis.json."""

import json
import shutil
import sys

import numpy as np
from rasterio.warp import transform, transform_geom

from common import OUT, ROOT, write
from antiflood import analysis, comparison, history, netcdf_storage
from antiflood.data import dataset_dir

FRAMES = ROOT / "outputs/frames"
STREAMS = ROOT / "outputs/streams"
THRESHOLD = 0.05


def scanline_inside(geometry, valid, affine):
    """Cell-centre membership in a WGS84 polygon by an even-odd scanline, written independently of rasterio."""
    h, w = valid.shape
    x0, y0 = affine.c, affine.f
    row_y = y0 - (np.arange(h) + 0.5) * 30.0
    geom = transform_geom("EPSG:4326", "EPSG:5181", geometry)
    polygons = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    toggles = np.zeros((h, w + 1), np.int32)
    for polygon in polygons:
        for ring in polygon:
            ring = np.asarray(ring)
            xi, yi, xj, yj = ring[:-1, 0], ring[:-1, 1], ring[1:, 0], ring[1:, 1]
            for a, b, c, d in zip(xi, yi, xj, yj):
                lo, hi = min(b, d), max(b, d)
                rows = np.flatnonzero((row_y >= lo) & (row_y < hi)) if b != d else []
                for r in rows:
                    py = row_y[r]
                    if (b > py) == (d > py):
                        continue
                    xc = (c - a) * (py - b) / (d - b) + a
                    cut = int(np.clip(np.ceil((xc - x0) / 30.0 - 0.5), 0, w))  # cells whose centre x < xc
                    toggles[r, 0] += 1
                    toggles[r, cut] -= 1
    return (np.cumsum(toggles, axis=1)[:, :w] % 2 == 1) & valid


def city_mask(valid, affine):
    """2025 Seoul municipal boundary, cell-centre rule, the scope the product uses for Seoul statistics."""
    data = json.loads((dataset_dir() / "processed/seoul_boundary_2025.geojson").read_text(encoding="utf-8"))
    return scanline_inside(data["features"][0]["geometry"], valid, affine)


def district_index(valid, affine, city=None):
    """2022 district per cell centre; with `city`, only cells whose centre is also inside the 2025 city count."""
    data = json.loads((dataset_dir() / "processed/seoul_admin_regions_20220701.geojson").read_text(encoding="utf-8"))
    districts = [f for f in data["features"] if f["properties"]["level"] == "district"]
    index = np.full(valid.shape, -1, np.int16)
    overlap = 0
    for k, feature in enumerate(districts):
        inside = scanline_inside(feature["geometry"], valid, affine)
        overlap += int((inside & (index >= 0)).sum())
        index[inside] = k
    if city is not None:
        index[~city] = -1
    return index, [f["properties"]["code"] for f in districts], overlap


def stats(depth, index, k):
    values = depth[index == k]
    return {"cells": int(values.size), "max_depth_m": float(values.max()), "mean_depth_m": float(values.mean()),
            "flooded_area_m2": float((values >= THRESHOLD).sum() * 900.0)}


def close(a, b, rel=6e-4):
    return a is not None and abs(a - b) <= rel * max(abs(b), 1e-12)


def regional(run_id):
    run = analysis.RunData(FRAMES, dataset_dir(), run_id)
    valid = run.valid
    # The product counts a cell for Seoul and its districts only if its centre is inside the 2025 city (BOUNDARY.md).
    seoul = city_mask(valid, run.affine)
    legacy_index, codes, _ = district_index(valid, run.affine)
    index, codes, overlap = district_index(valid, run.affine, city=seoul)
    product_index = analysis.regions.run_index(run, "district")
    catalog_codes = [item["code"] for item in analysis.regions.catalog().items["district"]]
    remap = np.array([catalog_codes.index(c) for c in codes])
    mine = np.where(index >= 0, remap[np.maximum(index, 0)], -1)
    legacy = np.where(legacy_index >= 0, remap[np.maximum(legacy_index, 0)], -1)
    agreement = float((mine == product_index)[valid].mean())
    legacy_agreement = float((legacy == product_index)[valid].mean())
    seoul_agreement = float((seoul == run.seoul)[valid].mean())

    n = len(run.frames)
    flooded_all, flooded_seoul = [], []
    for i in range(n):
        d = run.depth(i)
        run._cache.pop(("depth", i), None)
        flooded_all.append(int(((d >= THRESHOLD) & valid).sum()))
        flooded_seoul.append(int(((d >= THRESHOLD) & seoul).sum()))
    peak = int(np.argmax(flooded_seoul))
    tables = {}
    worst = []
    for when in (peak, "event_maximum"):
        table = analysis.region_table(run, "district", when, THRESHOLD)
        depth = run.maximum() if when == "event_maximum" else run.depth(when)
        rows = {r["code"]: r for r in table["rows"]}
        bad = 0
        for k, code in enumerate(codes):
            m, p = stats(depth, index, k), rows[code]
            for key in ("max_depth_m", "mean_depth_m", "flooded_area_m2"):
                ok = close(p[key], m[key], rel=5e-3 if key != "max_depth_m" else 6e-4)
                bad += int(not ok)
                worst.append(abs(p[key] - m[key]) / max(abs(m[key]), 1e-9))
        tables[str(when)] = {"district_value_mismatches": bad}
    maximum = run.maximum()
    event_area = float(((maximum >= THRESHOLD) & seoul).sum() * 900 / 1e6)
    # metrics.ndjson keeps flooded_km2 over every valid cell and, since the boundary fix, seoul_flooded_km2.
    stream_id = run.info.get("stream_id")
    live = None
    if stream_id and (STREAMS / stream_id / "metrics.ndjson").is_file():
        lines = [json.loads(x) for x in (STREAMS / stream_id / "metrics.ndjson").read_text(encoding="utf-8").splitlines()]
        live = {"stream_flooded_km2_at_peak": lines[peak]["flooded_km2"],
                "stream_seoul_flooded_km2_at_peak": lines[peak].get("seoul_flooded_km2"),
                "recount_all_valid_km2_float32": flooded_all[peak] * 900 / 1e6,
                "recount_seoul_only_km2": flooded_seoul[peak] * 900 / 1e6}
    return run, index, seoul, {
        "run_id": run_id, "district_rule": "2022 district centre inside the 2025 city centre mask",
        "district_membership_agreement": agreement, "district_overlap_cells": overlap,
        "district_membership_agreement_pre_boundary_rule": legacy_agreement,
        "seoul_mask_agreement": seoul_agreement,
        "seoul_cells": int(seoul.sum()), "buffer_cells": int((valid & ~seoul).sum()),
        "peak_frame": peak, "peak_time": run.frames[peak]["time"],
        "seoul_flooded_km2_at_peak": flooded_seoul[peak] * 900 / 1e6,
        "all_valid_flooded_km2_at_peak": flooded_all[peak] * 900 / 1e6,
        "max_simultaneous_seoul_flooded_km2": max(flooded_seoul) * 900 / 1e6,
        "event_maximum_seoul_flooded_km2": event_area,
        "tables": tables, "max_relative_difference": float(max(worst)), "live_stream_panel": live,
        "pass": bool(agreement > 0.999 and seoul_agreement > 0.999
                     and all(t["district_value_mismatches"] == 0 for t in tables.values())),
    }


def persistence_and_windows(run, valid_flat_order):
    out = {}
    path = run.directory / "persistence.npz"
    frames = [np.asarray(run.depth(i)) for i in range(len(run.frames))]
    if path.is_file():
        with np.load(path) as p:
            wet = p["wet_intervals"]
        recount = np.sum([f >= THRESHOLD for f in frames], axis=0)
        diff = (wet != recount) & run.valid
        out["persistence_float64_counter_vs_float32_frames"] = {"cells_differing": int(diff.sum()),
                                                                "max_count_difference": int(np.abs(wet - recount)[run.valid].max())}
    stream_id = run.info.get("stream_id")
    snapshot = STREAMS / str(stream_id) / "flood-windows.npz"
    if snapshot.is_file():
        with np.load(snapshot) as s:
            result = {"as_of": str(s["as_of"]), "intervals": int(s["intervals"])}
            for width in (36, 72, 144):
                key = f"counts_{width}"
                if key not in s.files:
                    continue
                recount = np.sum([f[run.valid] >= THRESHOLD for f in frames[-width:]], axis=0)
                result[f"{width // 6}h_cells_differing"] = int((s[key] != recount).sum())
                result[f"{width // 6}h_cells_with_any"] = int((recount > 0).sum())
        out["flood_windows_vs_frames"] = result
    out["pass"] = all(v.get("cells_differing", 0) == 0 for v in out.values() if isinstance(v, dict)) and all(
        v == 0 for k, v in out.get("flood_windows_vs_frames", {}).items() if k.endswith("differing"))
    return out


def point_queries(run):
    rng = np.random.default_rng(4)
    r, c = np.nonzero(run.valid)
    pick = rng.choice(r.size, 30, replace=False)
    stem = run.stem(len(run.frames) // 2)
    depth = history.load_depth(run.directory, stem)
    bad = 0
    for i in pick:
        x, y = run.affine * (c[i] + 0.5, r[i] + 0.5)
        lon, lat = transform("EPSG:5181", "EPSG:4326", [x], [y])
        result = history.saved_point(run.directory, stem, lon[0], lat[0])
        bad += int(result is None or result["depth_m"] != float(depth[r[i], c[i]]))
    return {"queries": 30, "mismatches": bad, "pass": bad == 0}


def reference_comparison(run_id):
    run = analysis.RunData(FRAMES, dataset_dir(), run_id)
    ref = run.reference()
    identical = 0
    worst = 0.0
    for i in range(len(run.frames)):
        a, b = run.depth(i), ref.depth(i)
        identical += int(a.tobytes() == b.tobytes())
        worst = max(worst, float(np.abs(a.astype(np.float64) - b)[run.valid].max()))
        run._cache.clear(), ref._cache.clear()
    product = comparison.verify_runs(ref.directory, run.directory)
    # Synthetic check of the accuracy formula.
    valid = np.ones((2, 2), bool)
    acc = comparison.accuracy(np.array([[0.0, 0.1], [0.04, 0.2]]), np.array([[0.0, 0.1], [0.06, 0.1]]), valid)
    expected_rmse = float(np.sqrt((0.02 ** 2 + 0.1 ** 2) / 4))
    return {"optimized": run_id, "reference": ref.id, "frames": len(run.frames), "bitwise_identical_frames": identical,
            "max_abs_difference_m": worst, "product_verify_summary": {k: v for k, v in product.items() if not isinstance(v, list)}
            if isinstance(product, dict) else str(product)[:500],
            "synthetic_accuracy": acc, "expected_rmse": expected_rmse, "expected_iou": 2 / 3,
            "pass": bool(identical == len(run.frames) and abs(acc["rmse_m"] - expected_rmse) < 1e-12
                         and abs(acc["iou"] - 2 / 3) < 1e-12)}


def netcdf_roundtrip(run_id):
    import netCDF4
    source = FRAMES / run_id
    copy = OUT / "netcdf" / run_id
    if copy.exists():
        shutil.rmtree(copy)
    shutil.copytree(source, copy, ignore=shutil.ignore_patterns("*.nc", ".*.tmp"))
    path = netcdf_storage.export_run(copy)
    info = history.read_metadata(copy)
    valid = np.load(copy / "valid.npy")
    a = info["map"]["grid_transform"]
    bad = 0
    with netCDF4.Dataset(path) as ds:
        names = list(ds.variables)
        depth = ds["depth"] if "depth" in ds.variables else ds[[n for n in names if "depth" in n][0]]
        x = ds["x"][:] if "x" in ds.variables else None
        y = ds["y"][:] if "y" in ds.variables else None
        for i in range(depth.shape[0]):
            saved = history.load_legacy_depth(copy, f"{i:05d}")
            stored = np.ma.filled(depth[i], np.nan)
            bad += int(not np.array_equal(stored[valid], saved[valid]))
        coord_ok = x is not None and np.allclose(x, a[2] + (np.arange(valid.shape[1]) + 0.5) * a[0]) and np.allclose(
            y, a[5] + (np.arange(valid.shape[0]) + 0.5) * a[4])
        crs = " ".join(str(getattr(ds[v], "spatial_ref", "") or getattr(ds[v], "crs_wkt", "")) for v in names)
    return {"run_id": run_id, "frames": len(info and history.list_frames(copy, info=info)), "variables": names,
            "frame_mismatches": bad, "cell_centre_coordinates": bool(coord_ok), "crs_mentions_5181": "5181" in crs,
            "pass": bool(bad == 0 and coord_ok)}


def main():
    seoul_id, pair_id = sys.argv[1], sys.argv[2]
    small_id = sys.argv[3] if len(sys.argv) > 3 else None
    run, index, seoul, regional_result = regional(seoul_id)
    results = {"regional": regional_result, "persistence_and_windows": persistence_and_windows(run, None),
               "point_queries": point_queries(run), "reference_comparison": reference_comparison(pair_id)}
    if small_id:
        results["netcdf"] = netcdf_roundtrip(small_id)
    results["all_pass"] = all(v["pass"] for v in results.values() if isinstance(v, dict) and "pass" in v)
    write("q7_analysis.json", results)
    for k, v in results.items():
        print(k, v)


if __name__ == "__main__":
    main()
