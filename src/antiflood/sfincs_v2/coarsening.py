"""Static, one-level 30 m to 60 m merge selection on the frozen Seoul grid."""

import argparse
import json
import tomllib
from pathlib import Path

import numpy as np

from .config import CELL_M, SURFACE_ORDER, repo_root
from .model import MSK_ACTIVE

FEATURE_SCALES = {
    "ground_mean_m": 5.0,
    "mean_minus_open_min_m": 2.0,
    "manning_n": 0.025,
    "building_fraction": 0.25,
    "impervious_fraction": 0.25,
}
MERGE_THRESHOLD = 0.25
LOW_GROUND_M = 15.0
CHANNEL_UPSTREAM_CELLS = 100


def siblings(array):
    """Group four 30 m siblings from the southwest origin; leave odd margins fine."""
    ny, nx = array.shape[:2]
    ny -= ny % 2
    nx -= nx % 2
    return np.stack([array[r:ny:2, c:nx:2]
                     for r, c in ((0, 0), (0, 1), (1, 0), (1, 1))], axis=2)


def merge_cost(features):
    """Combine singleton BFR summaries (N, SUM, SUMSQ); their child SSE is zero."""
    children = siblings(np.asarray(features, dtype=np.float64))
    # Translate each candidate before taking the moments to avoid cancellation at high elevations.
    children -= children[:, :, :1, :].copy()
    n = children.shape[2]
    sums = children.sum(axis=2)
    sums_sq = np.square(children).sum(axis=2)
    return np.maximum(sums_sq - np.square(sums) / n, 0.0).sum(axis=-1)


def select_merges(mask, features, protected):
    active = (siblings(mask) == MSK_ACTIVE).all(axis=2)
    cost = merge_cost(features)
    reasons = {"missing_feature": ~np.isfinite(cost)}
    reasons.update({name: siblings(flag).any(axis=2) for name, flag in protected.items()})
    eligible = active & ~np.logical_or.reduce(list(reasons.values()))
    return eligible & (cost <= MERGE_THRESHOLD), eligible, cost, {
        name: int(np.count_nonzero(active & flag)) for name, flag in reasons.items()
    }


def match_elevation(eligible, ground, count):
    """Same spatial exclusions and merge budget. Rank only by the four-cell elevation range."""
    spread = np.ptp(siblings(ground), axis=2)
    candidates = np.flatnonzero(eligible)
    if not 0 < count <= len(candidates) or not np.isfinite(spread.flat[candidates]).all():
        raise ValueError("Invalid number or elevation of eligible parents")
    # Stable ties follow the frozen lattice from south to north and west to east within a row.
    order = np.argsort(spread.flat[candidates], kind="stable")
    selected = np.zeros_like(eligible)
    selected.flat[candidates[order[:count]]] = True
    return selected, float(spread[selected].max())


def match_city_exposure(reference, eligible, ground, mixed):
    """Hold fixed how many children lie inside Seoul, including boundary-straddling parents."""
    from .. import data, regions
    from .prepare import north_affine
    from .run import load_static

    _, grid, mask = load_static(reference)
    geometry = (tuple(north_affine(grid))[:6], mask.shape, str(data.SEOUL_CRS))
    inside = regions.city_index(*geometry) & (regions.dong_index(*geometry) >= 0)
    exposure = siblings(inside[::-1]).sum(axis=2)
    balanced = np.zeros_like(eligible)
    for n in range(5):
        group = exposure == n
        count = int((group & mixed).sum())
        if count:
            balanced |= match_elevation(eligible & group, ground, count)[0]
    return balanced, exposure


def _tek_lines(path):
    with path.open() as source:
        for _name in source:
            count, width = map(int, next(source).split())
            if width != 2:
                raise ValueError(f"Expected two coordinates in {path}")
            yield [tuple(map(float, next(source).split())) for _ in range(count)]


def seoul_candidates(reference, spatial):
    import pyflwdir
    from rasterio.features import rasterize
    from shapely.geometry import LineString, Polygon

    from .prepare import north_affine
    from .run import load_static, load_sumps
    from .spatial import class_tables

    manifest, grid, mask = load_static(reference)
    if grid.dx != CELL_M:
        raise ValueError("Expected the frozen 30 m lattice")
    affine = north_affine(grid)
    with np.load(spatial / "cells_30m.npz") as cells:
        area = cells["class_area"]
        ground = cells["ground_mean"]
        open_min = cells["ground_min_open"]
        total = area.sum(axis=-1)
        manning = (area @ class_tables()[0]) / np.where(total > 0, total, np.nan)
        features = np.stack((
            ground, ground - open_min, manning, cells["building_fraction"],
            area[..., SURFACE_ORDER.index("impervious")] / CELL_M**2,
        ), axis=-1).astype(np.float64)
        features /= list(FEATURE_SCALES.values())
        river = (cells["water_fraction"] > 0) | (cells["river_id"] > 0)
        connectivity = cells["connectivity_warning"]

    elevations = np.where(np.isfinite(ground), ground, -9999).astype(np.float32)
    flow = pyflwdir.from_dem(elevations, nodata=-9999, transform=affine, latlon=False)
    collection_path = flow.upstream_area(unit="cell") >= CHANNEL_UPSTREAM_CELLS
    stage = np.zeros_like(mask, dtype=bool)
    with np.load(reference / manifest["stage_file"]) as river_cells:
        stage.flat[river_cells["flat"]] = True
    stage |= river

    model = reference / "model"
    lines = [LineString(points).buffer(0.1) for points in _tek_lines(model / "sfincs.thd")]
    sections = [LineString(points).buffer(CELL_M / 2) for points in _tek_lines(model / "sfincs.crs")]
    with (model / "sfincs.urb").open("rb") as source:
        zones = tomllib.load(source)["urban_drainage_zone"]
    polygons = [Polygon(next(_tek_lines(model / zone["polygon_file"]))) for zone in zones]
    with (model / "sfincs.drn").open("rb") as source:
        pumps = tomllib.load(source)["src_structure"]
    outlets = np.asarray([pump[key] for pump in pumps for key in ("src_1", "src_2")])
    rows, cols = grid.cell_of(outlets[:, 0], outlets[:, 1])
    facilities = load_sumps(reference, mask.shape)
    if np.any(rows < 0):
        raise ValueError("Pump connection outside the frozen lattice")
    facilities[rows, cols] = True

    def touched(shapes):
        return rasterize(shapes, out_shape=mask.shape, transform=affine, all_touched=True).astype(bool)

    protected = {
        "observed_stage_or_river": np.flipud(stage),
        "low_ground": np.flipud(open_min <= LOW_GROUND_M),
        "dem_collection_path": np.flipud(collection_path),
        "barrier_or_connectivity": np.flipud(connectivity | touched(lines)),
        "cross_section": np.flipud(touched(sections)),
        "pump_or_sump": facilities,
        "drainage_zone": np.flipud(touched(polygons)),
    }
    return mask, np.flipud(features), protected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for the parent masks and selection record")
    parser.add_argument("--matched-elevation", action="store_true",
                        help="select by elevation range at equal count, overall and by number of children in Seoul")
    args = parser.parse_args()
    root = repo_root() / "Dataset/processed/sfincs_v2"
    mask, features, protected = seoul_candidates(root / "seoul_final", root / "spatial_model")
    mixed, simple, cost, reasons = select_merges(mask, features, protected)
    active = int(np.count_nonzero(mask))
    eligible = int(simple.sum())
    report = {
        "feature_scales": FEATURE_SCALES, "feature_weights": [1.0] * len(FEATURE_SCALES),
        "threshold": MERGE_THRESHOLD, "low_ground_m": LOW_GROUND_M,
        "channel_upstream_cells": CHANNEL_UPSTREAM_CELLS, "active_reference": active,
        "protected_parent_counts_nonexclusive": reasons,
        "parents_touching_active": int((siblings(mask) > 0).any(axis=2).sum()),
        "parents_all_interior_active": int((siblings(mask) == MSK_ACTIVE).all(axis=2).sum()),
        "eligible": eligible,
        "sensitivity": {str(t): int((simple & (cost <= t)).sum()) for t in (0.1, 0.25, 0.5)},
        "models": {},
    }
    masks = {"mixed": mixed, "simple": simple}
    if args.matched_elevation:
        ground = features[..., 0] * FEATURE_SCALES["ground_mean_m"]
        masks["elevation"], limit = match_elevation(simple, ground, int(mixed.sum()))
        masks["balanced"], exposure = match_city_exposure(root / "seoul_final", simple, ground, mixed)
        report["elevation_control"] = {
            "criterion": "smallest range of four mean ground elevations, row-major ties from southwest",
            "max_range_m": limit, "also_selected_by_mixed": int((mixed & masks["elevation"]).sum()),
            "balanced_also_selected_by_mixed": int((mixed & masks["balanced"]).sum()),
            "parents_by_0_to_4_children_in_seoul": {
                name: np.bincount(exposure[chosen], minlength=5).tolist() for name, chosen in masks.items()
            },
        }
    for name, parents in masks.items():
        count = int(parents.sum())
        report["models"][name] = {
            "merged_parents": count, "30m_cells": active - 4 * count, "60m_cells": count,
            "30m_area_m2": (active - 4 * count) * CELL_M**2, "60m_area_m2": count * (2 * CELL_M)**2,
        }
    args.output.mkdir(parents=True)
    np.savez_compressed(args.output / "merge-parents.npz", **masks)
    result = json.dumps(report, indent=2)
    (args.output / "merge-selection.json").write_text(result + "\n", encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
