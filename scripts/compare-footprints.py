"""Read-only check against Seoul OA-15636, using the original Extreme run and optional trace archive."""
import argparse
import csv
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import ZipFile

import netCDF4
import numpy as np
import shapefile
from rasterio import Affine
from rasterio.crs import CRS
from rasterio.features import rasterize
from rasterio.warp import transform_geom
from scipy.ndimage import uniform_filter

from antiflood import data, regions
from antiflood.sfincs_v2.model import MSK_ACTIVE
from antiflood.sfincs_v2.run import load_static, load_sumps


def traces(archive, start, end, affine, shape):
    with ZipFile(archive, metadata_encoding="cp949") as z:
        base = next(p[:-4] for p in z.namelist() if p.lower().endswith('.shp'))
        crs = CRS.from_wkt(z.read(base + ".prj").decode("ascii"))
        pieces = {k: BytesIO(z.read(base + "." + k)) for k in ("shp", "shx", "dbf")}
    targets = []
    with shapefile.Reader(**pieces, encoding="cp949", encodingErrors="replace") as src:
        for feature in src.iterShapeRecords(fields=["F_SAT_YMD", "F_YR", "F_SAT_TM", "TYPE"]):
            r = feature.record
            date = re.match(r"^(\d{4})[-./]?(\d{2})[-./]?(\d{2})(?!\d)", r["F_SAT_YMD"].strip())
            day = "".join(date.groups()) if date else ""
            if r["F_YR"] != "2022" or day not in {"20220808", "20220809"}:
                continue
            tm = r["F_SAT_TM"].strip()
            hour_only = tm.isdigit() and len(tm) <= 2
            if hour_only:
                tm = tm.zfill(2) + "00"
            # Some records have no usable start time. Never infer it from the flood map.
            valid = re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d", tm)
            within = bool(valid and start.strftime("%Y%m%d%H%M") <= day + tm <= end.strftime("%Y%m%d%H%M"))
            targets.append((feature.shape.__geo_interface__, within, r["TYPE"], hour_only))
    geometries = transform_geom(crs, data.SEOUL_CRS, {
        "type": "GeometryCollection", "geometries": [t[0] for t in targets]})["geometries"]
    for label, kind in (("original_dates", None), ("city_dates", None), ("by_end", ""),
                        ("road", "도로"), ("house", "주택")):
        selected = [(g, hour_only) for g, (_, within, purpose, hour_only) in zip(geometries, targets, strict=True)
                    if kind is None or (within and (not kind or kind == purpose))]
        shapes, hour_flags = zip(*selected)
        mask = rasterize(shapes, out_shape=shape, transform=affine, all_touched=False, dtype="uint8")
        yield label, len(selected), sum(hour_flags), mask.astype(bool)


def lowest_cells(domain, heights, count):
    """Match the model's coverage without using trace locations. Break ties in row-major order."""
    eligible = np.flatnonzero(domain)
    if not np.isfinite(heights.flat[eligible]).all():
        raise ValueError("Missing ground height inside comparison domain")
    result = np.zeros_like(domain)
    result.flat[eligible[np.argsort(heights.flat[eligible], kind="stable")[:count]]] = True
    return result


def lowest_within_dongs(domain, heights, dongs, modeled):
    """Give the terrain rule the model's exact count in each dong. Only the within-dong locations vary."""
    indices = np.flatnonzero(domain)
    keys = dongs.flat[indices]
    if (keys < 0).any() or not np.isfinite(heights.flat[indices]).all():
        raise ValueError("Missing region or elevation on comparison domain")
    sizes = np.bincount(keys)
    quota = np.bincount(dongs[domain & modeled], minlength=len(sizes))
    order = indices[np.lexsort((heights.flat[indices], keys))]
    starts = np.cumsum(sizes) - sizes
    result = np.zeros_like(domain)
    for start, count in zip(starts, quota, strict=True):
        result.flat[order[start:start + count]] = True
    if not np.array_equal(np.bincount(dongs[result], minlength=len(sizes)), quota):
        raise ValueError("Different selected area within a dong")
    return result


def local_relief(domain, heights, width):
    """Cell mean elevation relative to the valid land in a centred square, leaving water and gaps out."""
    weights = uniform_filter(domain.astype(float), size=width, mode="constant")
    sums = uniform_filter(np.where(domain, heights, 0.).astype(float), size=width, mode="constant")
    return heights - np.divide(sums, weights, out=np.zeros_like(sums), where=domain)


def check(run):
    root = data.dataset_dir()
    static = root / "processed/sfincs_v2/seoul_final"
    model, grid, mask = load_static(static)
    meta = json.loads((run / "run_manifest.json").read_text(encoding="utf-8"))
    end, start, tref = (datetime.fromisoformat(meta[k]) for k in ("end", "event_start", "tref"))
    if meta["window"] != "extreme" or meta["stopped"] or meta.get("coarsening") or end.date().isoformat() != "2022-08-08":
        raise ValueError("Use the complete uniform 30 m Extreme run.")
    land = ((mask == MSK_ACTIVE) & ~load_sumps(static, mask.shape))[::-1]
    affine = Affine(grid.dx, 0, grid.x0, 0, -grid.dx, grid.y0 + grid.ny * grid.dx)
    args = (tuple(affine)[:6], land.shape, str(data.SEOUL_CRS))
    dongs = regions.dong_index(*args)
    city = regions.city_index(*args) & (dongs >= 0)
    with np.load(root / model["spatial_model"] / "cells_30m.npz") as cells:
        ground = cells["ground_min_open"]
        heights = cells["ground_mean"]
        water = cells["water_fraction"]
        valid = land & (water < 0.5) & np.isfinite(ground)
    with (run / "budgets.csv").open(encoding="utf-8") as source:
        rain = list(csv.DictReader(source))
    scope = {}
    with netCDF4.Dataset(run / "frames.nc") as nc:
        if not (np.allclose(nc["x"][:], grid.centers()[0], rtol=0, atol=.01)
                and np.allclose(nc["y"][:], grid.centers()[1], rtol=0, atol=.01)):
            raise ValueError("Coordinate mismatch")
        peak = np.zeros(land.shape, dtype=np.float32)
        any_open = np.zeros_like(land)
        count = 0
        for i, (seconds, row) in enumerate(zip(nc["time"][:], rain, strict=True)):
            when = tref + timedelta(seconds=float(seconds))
            if when != datetime.fromisoformat(row["end_kst"]) or seconds != (i+1)*600:
                raise ValueError("Misaligned budget")
            if when <= start:
                continue
            count += 1
            np.maximum(peak, nc["equivalent_depth_m"][i].filled(0)[::-1], out=peak)
            any_open |= nc["flooded_open_fraction"][i].filled(0)[::-1] > 0
        if when != end or count != 150:
            raise ValueError("Incomplete event")
    eq = peak >= .05
    domain = valid & city
    flagged = int((domain & eq).sum())
    controls = {"lowest_ground": lowest_cells(domain, heights, flagged),
                "lowest_given_dong_counts": lowest_within_dongs(domain, heights, dongs, eq)}
    for width in (11, 21, 41):
        relative = local_relief(domain, heights, width)
        controls[f"relative_{int(width * grid.dx)}m"] = lowest_cells(domain, relative, flagged)
    source = root / "raw/inundation/inundation_2022.zip"
    for label, features, hour_only, records in traces(source, start, end, affine, land.shape):
        domain = valid if label == "original_dates" else valid & city
        obs = records & domain
        conditions = {}
        if label != "original_dates":
            for k, low in controls.items():
                conditions[k] = dict(modeled=int(low.sum()), overlap=int((low & obs).sum()))
        for k, pred in (("equivalent_5cm", eq), ("any_open_5cm", any_open)):
            conditions[k] = dict(modeled=int((pred & domain).sum()), overlap=int((pred & obs).sum()))
        scope[label] = dict(features=features, hour_only_start=hour_only, cells=int(domain.sum()),
                            observed=int(obs.sum()), **conditions)
    event = rain[-count:]
    budget = {k: sum(float(row[k]) for row in event) for k in event[0] if k.endswith("_m3")
              and k not in ("land_volume_m3", "sump_volume_m3")}
    closure = (budget["gross_land_m3"] + budget["gross_roof_m3"] - budget["infiltration_m3"]
               - budget["micro_storage_change_m3"] - budget["runoff_on_boundary_cells_m3"] - budget["qext_m3"])
    return dict(event_intervals=count, recorded=scope, budget_m3=budget, partition_error_m3=closure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(check(parser.parse_args().run), indent=2, allow_nan=False))
