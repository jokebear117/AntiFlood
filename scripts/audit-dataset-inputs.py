"""Check the original 2022 rainfall archive and static inputs used by the default grid."""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import rasterio
import shapefile
from rasterio.crs import CRS
from rasterio.warp import transform

from antiflood import data, drainage, observed, regions

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "Dataset"
REPORT = ROOT / "dataset-audit"
STEP = timedelta(minutes=10)
START = datetime(2022, 1, 1)
END = datetime(2023, 1, 1)
TIMES = [START + STEP * index for index in range((END - START) // STEP)]


def file_metadata(path):
    with path.open("rb") as source:
        return {"path": path.relative_to(ROOT).as_posix(), "bytes": path.stat().st_size,
                "sha256": hashlib.file_digest(source, "sha256").hexdigest()}


def write_json(filename, payload):
    (REPORT / filename).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_csv(filename, records):
    with (REPORT / filename).open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=tuple(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def format_time(time):
    return time.isoformat(timespec="seconds")


def runs(mask):
    changes = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(start), int(end)) for start, end in zip(changes[::2], changes[1::2])]


def describe_run(start, end):
    return {"start_kst": format_time(START + start * STEP), "end_exclusive_kst": format_time(START + end * STEP),
            "intervals": end - start, "hours": (end - start) / 6}


def longest(mask):
    return describe_run(*max(runs(mask), key=lambda pair: pair[1] - pair[0], default=(0, 0)))


def rain_audit():
    path = DATASET / data.RAIN_ARCHIVE
    rain = defaultdict(lambda: np.full(len(TIMES), np.nan))
    irregular = defaultdict(lambda: np.zeros(len(TIMES), dtype=bool))
    names = defaultdict(Counter)
    first_row = {}
    last_row = {}
    checks = Counter(dict.fromkeys(("blank", "negative", "non_finite_or_nonnumeric", "duplicate_regular_rows",
                                  "conflicting_regular_rows", "ordering_violations", "outside_year"), 0))
    timestamp_patterns = Counter()
    per_file = []
    last = None
    with ZipFile(path, metadata_encoding="cp949") as archive:
        if archive.testzip() is not None:
            raise ValueError("Rainfall archive contents failed CRC validation")
        for filename in sorted(archive.namelist()):
            if not filename.endswith(".csv"):
                continue
            first = None
            file_counts = Counter()
            with TextIOWrapper(archive.open(filename), encoding="cp949", newline="") as source:
                for row in csv.DictReader(source):
                    stamp = datetime.fromisoformat(row["자료수집 시각"])
                    first = first or stamp
                    code = row["강우량계 코드"].strip()
                    names[code][row["강우량계명"].strip()] += 1
                    first_row.setdefault(code, stamp)
                    last_row[code] = stamp
                    file_counts["rows"] += 1
                    checks["ordering_violations"] += last is not None and stamp < last
                    last = stamp
                    index = (stamp - START) // STEP
                    if not 0 <= index < len(TIMES):
                        checks["outside_year"] += 1
                        continue
                    text = row["10분우량"].strip()
                    try:
                        value = float(text) if text else np.nan
                    except ValueError:
                        value = np.nan
                    if not text:
                        checks["blank"] += 1
                    elif not np.isfinite(value):
                        checks["non_finite_or_nonnumeric"] += 1
                    elif value < 0:
                        checks["negative"] += 1
                    valid = np.isfinite(value) and value >= 0
                    if stamp.minute % 10 != 9 or stamp.second or stamp.microsecond:
                        timestamp_patterns[f"{stamp.minute % 10}:{stamp.second:02d}"] += 1
                        file_counts["irregular_rows"] += 1
                        file_counts["positive_irregular_rows"] += valid and value > 0
                        irregular[code][index] = True
                        continue
                    file_counts["regular_rows"] += 1
                    if not valid:
                        continue
                    if np.isfinite(rain[code][index]):
                        checks["duplicate_regular_rows"] += 1
                        checks["conflicting_regular_rows"] += rain[code][index] != value
                    rain[code][index] = value
            per_file.append({"file": filename, "first_kst": format_time(first), "last_kst": format_time(last),
                             **{key: int(value) for key, value in file_counts.items()}})

    located = {item[0]: item for item in data.read_gauge_points(DATASET)}
    actual = {code: np.isfinite(rain[code]) for code in sorted(names)}
    located_codes = sorted(located.keys() & actual.keys())
    visible = np.column_stack([actual[code] for code in located_codes])
    wet = (np.column_stack([rain[code] for code in located_codes]) > 0).any(axis=1)
    missing = len(located_codes) - visible.sum(axis=1)
    usable = (missing <= 3) & (missing < len(located_codes))
    station_coverage = []
    months = np.asarray([time.month for time in TIMES])
    for code, mask in actual.items():
        good = np.flatnonzero(mask)
        station_coverage.append({
            "station_id": code, "station_names": " | ".join(names[code]), "located": code in located,
            "east_m": located[code][1] if code in located else "", "north_m": located[code][2] if code in located else "",
            "regular_valid": int(mask.sum()), "missing": int((~mask).sum()), "coverage": float(mask.mean()),
            "irregular_only_slots": int((irregular[code] & ~mask).sum()),
            "first_raw_row_kst": format_time(first_row[code]), "last_raw_row_kst": format_time(last_row[code]),
            "first_interval_kst": format_time(TIMES[good[0]]), "last_interval_kst": format_time(TIMES[good[-1]]),
            "max_observed_mm": float(np.nanmax(rain[code])),
            "total_recorded_mm": float(np.nansum(rain[code])),
            **{f"longest_gap_{key}": value for key, value in longest(~mask).items()},
            **{f"missing_{month:02d}": int((~mask & (months == month)).sum()) for month in range(1, 13)},
        })
    write_csv("station_coverage.csv", station_coverage)

    patterns = []

    def summarize(kind, label, mask):
        counts = missing[mask]
        patterns.append({"group": kind, "interval_start_or_bucket_kst": label, "intervals": int(mask.sum()),
                         "missing_station_slots": int(counts.sum()), "complete_intervals": int((counts == 0).sum()),
                         "over_3_missing_intervals": int((counts > 3).sum()),
                         "all_missing_intervals": int((counts == len(located_codes)).sum()),
                         "max_missing_stations": int(counts.max()), "observed_wet_intervals": int(wet[mask].sum())})

    for month in range(1, 13):
        summarize("month", f"2022-{month:02d}", months == month)
    offsets = np.arange(len(TIMES))
    for index in range(144):
        summarize("time_of_day", f"{index // 6:02d}:{index % 6 * 10:02d}", offsets % 144 == index)
    aug_start = (datetime(2022, 8, 7, 22, 10) - START) // STEP
    aug_end = (datetime(2022, 8, 9, 7, 10) - START) // STEP
    extreme_slice = slice(aug_start, aug_end)
    summarize("extreme_total", "2022-08-07T22:10:00", (offsets >= aug_start) & (offsets < aug_end))
    for index in range(aug_start, aug_end):
        summarize("extreme_interval", format_time(TIMES[index]), offsets == index)
    write_csv("missing_patterns.csv", patterns)

    located_gap_count = int(missing.sum())
    irregular_only = sum(int((irregular[code] & ~actual[code]).sum()) for code in located_codes)
    latest_jan = max(datetime.fromisoformat(file["last_kst"]) for file in per_file
                     if datetime.fromisoformat(file["last_kst"]).month == 1)
    january_tail = int(((datetime(2022, 2, 1) - latest_jan) // STEP))
    no_report_runs = runs(missing == len(located_codes))
    write_json("original_quality.json", {
        "archive": file_metadata(path), "location_archive": file_metadata(DATASET / "raw/rainfall/stations_epsg5181.zip"),
        "timezone": "Asia/Seoul", "source_interval_rule": "HH:x0:00 through HH:x9:59 (right-open next HH:x0)",
        "files": per_file, "row_counts": {key: sum(file.get(key, 0) for file in per_file)
                                          for key in ("rows", "regular_rows", "irregular_rows", "positive_irregular_rows")},
        "validity": {key: int(value) for key, value in checks.items()},
        "off_grid_minute_mod_10_and_second": dict(timestamp_patterns.most_common()),
        "stations_seen": len(names), "stations_located": len(located_codes),
        "station_ids_without_location": sorted(actual.keys() - located.keys()),
        "locations_without_observation": sorted(located.keys() - actual.keys()),
        "codes_with_multiple_names": {code: dict(labels) for code, labels in names.items() if len(labels) > 1},
        "reference_intervals": len(TIMES), "located_station_slots": int(visible.size),
        "observed_located_slots": int(visible.sum()), "observed_located_share": float(visible.mean()),
        "missing_located_slots": located_gap_count,
        "missing_located_slots_with_off_grid_same_bucket": irregular_only,
        "missing_located_slots_without_off_grid_same_bucket": located_gap_count - irregular_only,
        "slots_with_all_47": int((missing == 0).sum()), "slots_with_all_47_share": float((missing == 0).mean()),
        "slots_with_one_or_more_wet_located_gauges": int(wet.sum()),
        "old_policy_usable_intervals": int(usable.sum()), "old_policy_usable_share": float(usable.mean()),
        "old_policy_gap_intervals": int((~usable).sum()), "old_policy_segment_transitions": max(0, len(runs(usable)) - 1),
        "longest_no_report": longest(missing == len(located_codes)),
        "no_report_intervals": int((missing == len(located_codes)).sum()),
        "no_report_gaps_of_at_least_24h": [describe_run(a, b) for a, b in no_report_runs if b - a >= 144],
        "january_archive_last_kst": format_time(latest_jan), "january_tail_intervals_absent": january_tail,
        "extreme_event": {**describe_run(aug_start, aug_end), "missing_located_slots": int(missing[extreme_slice].sum()),
                          "intervals_with_missing": int((missing[extreme_slice] > 0).sum()),
                          "maximum_concurrent_missing": int(missing[extreme_slice].max()),
                          "legacy_policy_gap_intervals": int((~usable[extreme_slice]).sum()),
                          "max_observed_mm": float(np.nanmax([rain[code][extreme_slice] for code in located_codes]))},
        "1104": next(row for row in station_coverage if row["station_id"] == "1104"),
        "2002": next(row for row in station_coverage if row["station_id"] == "2002"),
    })


def spatial_audit():
    grid = data.load_grid(DATASET, bounds=data.DEFAULT_BOUNDS, drainage="uniform", drain_mm_h=5,
                          use_drain_raster=False, drainage_scale=1, boundary="open")
    rows, cols = np.nonzero(grid.valid)
    x, y = grid.affine * (cols + 0.5, rows + 0.5)
    gauge_points = data.read_gauge_points(DATASET)
    nearest = np.full(len(rows), np.inf)
    nearest_index = np.full(len(rows), -1)
    for index, (_, gx, gy, _) in enumerate(gauge_points):
        distance = np.hypot(x - gx, y - gy)
        closer = distance < nearest
        nearest_index[closer] = index
        nearest[closer] = distance[closer]
    selected, mapping = data.load_gauges(DATASET, grid)
    selected_indices = np.array([gauge_points.index(point) for point in selected])
    if np.any(nearest_index != selected_indices[mapping[grid.valid]]):
        raise ValueError("Default grid station mapping differs from the independent calculation.")
    mapping_path = DATASET / "processed/spatial_mapping/seoul_gauges_30m.npz"
    mapping_path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(mapping_path, station_index=mapping, station_codes=[point[0] for point in selected],
                        transform=tuple(grid.affine)[:6], crs="EPSG:5181")
    gauge_lon, gauge_lat = transform("EPSG:5181", "EPSG:4326",
                                     [p[1] for p in gauge_points], [p[2] for p in gauge_points])
    location_archive = DATASET / "raw/rainfall/stations_epsg5181.zip"
    with ZipFile(location_archive) as archive:
        location_crs_embedded = "seoul_rain.prj" in archive.namelist()

    elevation = np.where(grid.valid, grid.elevation, np.nan)
    padded = np.pad(elevation, 1, constant_values=np.nan)
    height, width = elevation.shape
    neighbors = np.stack([padded[i:i+height, j:j+width] for i in range(3) for j in range(3) if (i, j) != (1, 1)])
    surrounded = np.isfinite(neighbors).all(axis=0)
    depression = np.where(surrounded, np.min(neighbors, axis=0) - elevation, np.nan)
    pits = depression > 0
    pit_max = np.unravel_index(np.nanargmax(depression), elevation.shape)
    pit_x, pit_y = grid.affine * (pit_max[1] + 0.5, pit_max[0] + 0.5)
    pit_lon, pit_lat = transform("EPSG:5181", "EPSG:4326", [pit_x], [pit_y])
    dem_sources = []
    for path in data.dem_paths(DATASET):
        with rasterio.open(path) as source:
            dem_sources.append({**file_metadata(path), "crs": source.crs.to_string(), "resolution_degrees": source.res,
                                "shape": source.shape, "nodata": source.nodata, "bounds": tuple(source.bounds),
                                "nodata_cells_in_entire_tile": int(np.count_nonzero(source.read_masks(1) == 0))})
    city_2025 = data.seoul_mask(grid.valid.shape, grid.affine, all_touched=False)
    dong = regions.dong_index(tuple(grid.affine)[:6], grid.valid.shape, "EPSG:5181")
    region_catalog = regions.catalog()
    area_m2 = np.bincount(dong[(dong >= 0) & grid.valid], minlength=len(region_catalog.items["dong"])) * 900
    reference_areas = np.array([item["area_m2"] for item in region_catalog.items["dong"]])
    district_areas = np.bincount(region_catalog.dong_parent, weights=area_m2)
    district_reference = np.array([item["area_m2"] for item in region_catalog.items["district"]])
    rates_path = drainage.raster_path(DATASET)
    with rasterio.open(rates_path) as source:
        effective, design, classes = source.read()
        covered = np.isfinite(effective)
        expected_rates, expected_classes = drainage.design_rates(DATASET, grid.valid, grid.affine, city_2025)
        drainage_summary = {**file_metadata(rates_path), "crs": source.crs.to_string(), "shape": source.shape,
                            "same_grid_transform": source.transform.almost_equals(grid.affine),
                            "tags": source.tags(), "min_mm_h": float(effective[covered].min()),
                            "max_mm_h": float(effective[covered].max()), "class_pairs_sewer_pump":
                            [int((classes == code).sum()) for code in (drainage.SEWER, drainage.PUMP)],
                            "covered_cells_outside_2025_seoul": int((covered & ~city_2025).sum()),
                            "uncovered_city_cells": int((~covered & city_2025).sum()),
                            "uncovered_valid_cells": int((~covered & grid.valid).sum()),
                            "raster_design_matches_source_calculation": bool(np.array_equal(
                                design, expected_rates.astype(np.float32), equal_nan=True)),
                            "raster_classes_match_source_calculation": bool(np.array_equal(
                                classes[covered], expected_classes[covered])),
                            "effective_matches_design": bool(np.array_equal(effective, design, equal_nan=True)),
                            "uniform_grid_unit_conversion_matches": bool(np.all(grid.drain[grid.valid] == 5e-3 / 3600))}
    capacity = drainage.district_capacity(DATASET)
    pumps = drainage.pump_stations(DATASET)
    drainage_summary.update({"pump_source_crs": drainage.PUMP_CRS, "pump_districts": len(capacity),
                             "pump_locations": len(pumps), "pump_locations_with_capacity":
                             sum(pump["rate_mm_h"] is not None for pump in pumps), "fallback_mm_h": 5})

    archive_path = DATASET / observed.OBSERVED_ARCHIVE
    with ZipFile(archive_path, metadata_encoding="cp949") as archive:
        stem = next(name[:-4] for name in archive.namelist() if name.endswith(".shp"))
        flood_crs = CRS.from_wkt(archive.read(stem + ".prj").decode("ascii"))
        year_counts = Counter()
        start_day_counts = Counter()
        missing_times = Counter({"start": 0, "end": 0})
        with shapefile.Reader(dbf=archive.open(stem + ".dbf"), encoding="cp949", encodingErrors="replace") as records:
            for row in records.iterRecords():
                year_counts[row["F_YR"]] += 1
                if row["F_YR"] != "2022" or not (match := observed.START_DATE.match(row["F_SAT_YMD"].strip())):
                    continue
                day = "".join(match.groups())
                if day in observed.EVENT_START_DATES:
                    start_day_counts[day] += 1
                    missing_times["start"] += not str(row["F_SAT_TM"]).strip()
                    missing_times["end"] += not str(row["F_END_TM"]).strip()
    event_coverage = observed.observed_overlap(DATASET, grid, np.zeros_like(elevation))
    region_raw = file_metadata(DATASET / regions.RAW_PATH)
    write_json("spatial_consistency.json", {
        "grid": {"crs": "EPSG:5181", "resolution_m": 30, "shape": grid.valid.shape,
                 "bounds_wgs84": grid.wgs_bounds, "valid_cells": int(grid.valid.sum()),
                 "seoul_2025_center_cells": int(city_2025.sum()), "buffer_cells_outside_seoul_center":
                 int((grid.valid & ~city_2025).sum()), "missing_dem_in_domain":
                 int((data.seoul_domain(grid.valid.shape, grid.affine) & ~np.isfinite(grid.elevation)).sum())},
        "dem": {"sources": dem_sources, "vertical_reference": "EGM2008, metres",
                "grid_min_m": float(np.nanmin(elevation)), "grid_max_m": float(np.nanmax(elevation)),
                "strict_8_neighbor_pits": int(pits.sum()), "pits_over_1m_below_lowest_neighbor": int((depression > 1).sum()),
                "deepest_strict_pit_m": float(depression[pit_max]),
                "deepest_pit_lon_lat": (pit_lon[0], pit_lat[0])},
        "gauges": {"source": file_metadata(location_archive), "published_crs": "EPSG:5181",
                   "default_grid_mapping": file_metadata(mapping_path),
                   "embedded_prj": location_crs_embedded,
                   "point_count": len(gauge_points), "distinct_points": len({point[1:3] for point in gauge_points}),
                   "stations_used": int(np.unique(mapping[grid.valid]).size), "max_nearest_distance_m": float(nearest.max()),
                   "mismatched_nearest_cells": int((nearest_index != selected_indices[mapping[grid.valid]]).sum()),
                   "p95_nearest_distance_m": float(np.quantile(nearest, 0.95)),
                   "bounds_wgs84": (min(gauge_lon), min(gauge_lat), max(gauge_lon), max(gauge_lat))},
        "drainage": drainage_summary,
        "regions": {"raw_2022": region_raw, "raw_2022_matches_pinned_sha256": region_raw["sha256"] == regions.RAW_SHA256,
                    "processed_2022": file_metadata(regions.PROCESSED_PATH),
                    "processed_2025": file_metadata(observed.SEOUL_BOUNDARY_PATH),
                    "districts": len(region_catalog.items["district"]), "dongs": len(region_catalog.items["dong"]),
                    "max_district_area_relative_error": float(np.max(np.abs(district_areas / district_reference - 1))),
                    "max_dong_area_relative_error": float(np.max(np.abs(area_m2 / reference_areas - 1))),
                    "valid_cells_with_a_2022_dong": int(((dong >= 0) & grid.valid).sum()),
                    "2025_seoul_cells_without_2022_dong": int((city_2025 & (dong < 0)).sum()),
                    "2022_dong_cells_outside_2025_seoul": int((~city_2025 & (dong >= 0) & grid.valid).sum())},
        "flood_footprints": {"source": file_metadata(archive_path), "crs": flood_crs.to_string(),
                             "polygons_by_year": dict(year_counts), "event_polygons_by_start_date": dict(start_day_counts),
                             "event_time_fields_blank": dict(missing_times),
                             "union_grid_cells": event_coverage["observed_cells"],
                             "union_grid_area_m2": event_coverage["observed_area_m2"]},
    })


if __name__ == "__main__":
    REPORT.mkdir(exist_ok=True)
    rain_audit()
    spatial_audit()
