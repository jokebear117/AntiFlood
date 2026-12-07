"""Build the fixed 2022 research rainfall archive offline from checked source files."""

import argparse
import csv
from hashlib import file_digest, sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from .data import (INTERVAL, RAIN_ARCHIVE, YEAR_END, YEAR_START, dataset_dir, iter_rain_records,
                   parse_kst, read_gauge_points, regular_interval_start)
from .rainfall import DTYPE, MANIFEST, QUALITY
from .seoul_rainfall import PAST_RAIN_ARCHIVE, PAST_RAIN_SHA256, iter_past_observations

FOLDER = Path("processed/rainfall")
COORDINATES = "raw/rainfall/stations_epsg5181.zip"
SITES_WITHIN_M = 8_000
MIN_DONORS = 3
MAX_IDW_DONORS = 5
MIN_NETWORK_REPORTING = 35
MAX_LINEAR_GAP = 2
ESTIMATE_DECIMALS = 6
SLOT_COUNT = int((YEAR_END - YEAR_START) / INTERVAL)


def digest(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def slot(time):
    return (time - YEAR_START) // INTERVAL


def label(index):
    return (YEAR_START + int(index) * INTERVAL).isoformat()


def observations(dataset, codes):
    amounts = np.full((SLOT_COUNT, len(codes)), np.nan)
    flags = np.zeros(amounts.shape, dtype=np.uint8)
    columns = {code: index for index, code in enumerate(codes)}
    ambiguous = set()
    for measured, code, value in iter_rain_records(dataset):
        start = regular_interval_start(measured)
        if code not in columns or start is None or not value:
            continue
        amount = float(value)
        if not np.isfinite(amount) or amount < 0:
            continue
        key = slot(start), columns[code]
        if flags[key] and amounts[key] != amount:
            ambiguous.add(key)
        amounts[key], flags[key] = amount, 1
    for key in ambiguous:
        amounts[key], flags[key] = np.nan, 0
    conflicts = 0
    for measured, code, amount in iter_past_observations(dataset / PAST_RAIN_ARCHIVE):
        start = regular_interval_start(measured)
        if code not in columns or start is None:
            continue
        key = slot(start), columns[code]
        if flags[key] == 1:
            conflicts += int(amounts[key] != amount)
        elif key not in ambiguous:
            amounts[key], flags[key] = amount, 2
    return amounts, flags, conflicts


def predict(observed, distance, target, methods):
    """Estimate only target cells. Each method reads exclusively from the same actual observations."""
    predictions = {method: np.full(len(target[0]), np.nan) for method in methods}
    counts = np.isfinite(observed).sum(axis=1)
    for station in np.unique(target[1]):
        positions = np.flatnonzero(target[1] == station)
        rows = target[0][positions]
        if "linear" in methods:
            before = np.zeros(rows.size, dtype=np.int8)
            after = before.copy()
            for step in range(MAX_LINEAR_GAP, 0, -1):
                earlier = np.maximum(0, rows - step)
                later = np.minimum(len(observed) - 1, rows + step)
                before[(earlier < rows) & np.isfinite(observed[earlier, station])] = step
                after[(later > rows) & np.isfinite(observed[later, station])] = step
            bounded = (before > 0) & (after > 0) & (before + after <= MAX_LINEAR_GAP + 1)
            bounded &= counts[rows] >= MIN_NETWORK_REPORTING
            row, left, right = rows[bounded], before[bounded], after[bounded]
            fraction = left / (left + right)
            previous = observed[row - left, station]
            following = observed[row + right, station]
            predictions["linear"][positions[bounded]] = previous + (following - previous) * fraction
        if not {"nearest", "idw"}.intersection(methods):
            continue
        donors = np.flatnonzero((distance[station] > 0) & (distance[station] <= SITES_WITHIN_M))
        donors = donors[np.argsort(distance[station, donors], kind="stable")]
        if len(donors) < MIN_DONORS:
            continue
        values = observed[np.ix_(rows, donors)]
        valid = np.isfinite(values)
        eligible = (counts[rows] >= MIN_NETWORK_REPORTING) & (valid.sum(axis=1) >= MIN_DONORS)
        placement = positions[eligible]
        values, valid = values[eligible], valid[eligible]
        if "nearest" in methods:
            predictions["nearest"][placement] = values[np.arange(len(values)), np.argmax(valid, axis=1)]
        if "idw" in methods:
            use = valid & (np.cumsum(valid, axis=1) <= MAX_IDW_DONORS)
            weights = use / np.square(distance[station, donors])
            weighted_mm = np.sum(np.where(use, values, 0.) * weights, axis=1) / weights.sum(axis=1)
            predictions["idw"][placement] = np.round(weighted_mm, ESTIMATE_DECIMALS)
    return predictions


def assessment(observed, distance):
    """Hide actual observations on fixed, disjoint days before comparing candidates."""
    generator = np.random.default_rng(20220808)
    real = np.isfinite(observed)
    wet = observed > 0
    reports = real.sum(axis=1)
    peaks = np.max(observed, axis=1, where=real, initial=0.)
    wet_count = wet.sum(axis=1)
    conditions = {
        "wet": wet_count > 0,
        "local": (wet_count > 0) & (wet_count <= reports / 4) & (peaks >= 1),
        "extreme": peaks >= 15,
        "dry": wet_count == 0,
    }
    split_periods = {
        "tuning": (("2022-07-01", "2022-08-01"), ("2022-09-01", "2022-11-01")),
        "holdout": (("2022-06-13", "2022-06-14"), ("2022-08-01", "2022-08-16")),
    }
    methods = ("nearest", "linear", "idw")
    results = []
    for split, periods in split_periods.items():
        usable = np.zeros(len(observed), dtype=bool)
        for first, stop in periods:
            usable[slot(parse_kst(first)) + 4:slot(parse_kst(stop)) - 4] = True
        for condition, eligible in conditions.items():
            candidates = np.flatnonzero(usable & eligible & (reports >= MIN_NETWORK_REPORTING + 2))
            anchors = generator.permutation(candidates)
            for scenario in ("single", "consecutive", "simultaneous"):
                hide = np.zeros(observed.shape, dtype=bool)
                reserved = np.zeros(len(observed), dtype=bool)
                samples = 0
                for row in anchors:
                    duration = 1
                    if scenario == "consecutive":
                        duration = 2 + samples % 2
                    if reserved[row] or not usable[row + duration - 1]:
                        continue
                    available = np.flatnonzero(real[row:row + duration].all(axis=0))
                    preferred = available[wet[row, available]] if condition != "dry" else available
                    if preferred.size == 0:
                        continue
                    station = generator.choice(preferred)
                    columns = [station]
                    if scenario == "simultaneous":
                        neighbors = available[available != station]
                        columns.extend(generator.choice(neighbors, size=min(5, len(neighbors)), replace=False))
                    hide[row:row + duration, columns] = True
                    reserved[row - 4:row + duration + 4] = True
                    samples += 1
                    if samples == 80:
                        break
                target = np.where(hide)
                withheld = observed.copy()
                withheld[target] = np.nan
                actual = observed[target]
                estimated = predict(withheld, distance, target, methods)
                for method, values in estimated.items():
                    evaluated = np.isfinite(values)
                    prediction, reference = values[evaluated], actual[evaluated]
                    error = prediction - reference
                    results.append({
                        "split": split, "condition": condition, "mask": scenario, "method": method,
                        "withheld": len(actual), "evaluated": len(error),
                        "mae_mm": float(np.mean(np.abs(error))) if len(error) else None,
                        "rmse_mm": float(np.sqrt(np.mean(error ** 2))) if len(error) else None,
                        "accumulation_error_mm": float(error.sum()) if len(error) else None,
                        "maximum_error_mm": float(prediction.max() - reference.max()) if len(error) else None,
                        "rain_occurrence_error_fraction": float(np.mean((prediction > 0) != (reference > 0)))
                        if len(error) else None,
                    })
    return results


def periods(mask):
    edges = np.flatnonzero(np.diff(mask.astype(np.int8), prepend=0, append=0))
    return [{"start": label(start), "end": label(end), "slots": int(end - start)}
            for start, end in zip(edges[::2], edges[1::2])]


def write_named(directory, stem, suffix, data):
    identity = sha256(data).hexdigest()
    path = directory / f"{stem}{identity}{suffix}"
    if path.exists():
        if digest(path) != identity:
            raise ValueError(f"Existing research artifact has an unexpected digest: {path}")
    else:
        publish(path, data)
    return path, identity


def publish(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def table(rows):
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def build(dataset, *, audit=None):
    dataset = Path(dataset)
    processing = ["rainfall_build.py", "rainfall.py", "seoul_rainfall.py", "data.py"]
    module_dir = Path(__file__).parent
    source = {
        RAIN_ARCHIVE: {"sha256": "f324bb48680e539269768d576efdc6b5fffa170058153c29ff04305747ac8035",
                       "dataset": "OA-1168", "form": {"infId": "OA-1168", "infSeq": "3", "seq": "202214", "seqNo": ""},
                       "verified_download_kst": "2026-12-06"},
        PAST_RAIN_ARCHIVE: {"sha256": PAST_RAIN_SHA256, "dataset": "OA-22715",
                            "form": {"infId": "OA-22715", "infSeq": "1", "seq": "3", "seqNo": ""},
                            "verified_download_kst": "2026-12-06"},
        COORDINATES: {"sha256": "7b2818a9e92f9c02608f40eb6f57e99d35ad265fc0b20562250c3c3eece0d42e", "dataset": "OA-1168",
                      "form": {"infId": "OA-1168", "infSeq": "3", "seq": "999998", "seqNo": ""},
                      "documented_acquisition_kst": "2026-11-24"},
    }
    for path, metadata in source.items():
        if digest(dataset / path) != metadata["sha256"]:
            raise ValueError(f"Source digest does not match the selected 2022 dataset: {path}")
        metadata["download"] = "https://datafile.seoul.go.kr/bigfile/iot/inf/nio_download.do?&useCache=false"
        metadata["license"] = "Seoul Open Data Plaza: unrestricted use"
    stations = read_gauge_points(dataset)
    codes = [station[0] for station in stations]
    observed, flags, conflicts = observations(dataset, codes)
    xy = np.array([(x, y) for _, x, y, _ in stations])
    distance = np.hypot(*(xy[:, None, :] - xy[None, :, :]).transpose(2, 0, 1))
    results = assessment(observed, distance)
    scores = {}
    for method in ("nearest", "idw"):
        rows = [row for row in results if row["split"] == "tuning" and row["condition"] == "wet"
                and row["method"] == method and row["evaluated"]]
        count = sum(row["evaluated"] for row in rows)
        scores[method] = sum(row["mae_mm"] * row["evaluated"] for row in rows) / count
    chosen = min(scores, key=scores.get)
    target = np.where(flags == 0)
    estimates = predict(observed, distance, target, [chosen])[chosen]
    accepted = np.isfinite(estimates)
    positions = (target[0][accepted], target[1][accepted])
    prepared = np.empty(observed.shape, dtype=DTYPE)
    prepared["mm"], prepared["quality"] = observed, flags
    prepared["mm"][positions] = estimates[accepted]
    prepared["quality"][positions] = 3 if chosen == "nearest" else 5
    locations = []
    for index, (code, x, y, name) in enumerate(stations):
        data = flags[:, index]
        valid = np.flatnonzero(data)
        locations.append({"station_code": code, "name": name, "epsg5181_x_m": x, "epsg5181_y_m": y,
                          "first_observed_interval_kst": label(valid[0]) if valid.size else "",
                          "last_observed_interval_kst": label(valid[-1]) if valid.size else "",
                          "oa1168_observed": int(np.count_nonzero(data == 1)),
                          "oa22715_observed": int(np.count_nonzero(data == 2))})
    output = dataset / FOLDER
    output.mkdir(parents=True, exist_ok=True)
    array = BytesIO()
    np.save(array, prepared, allow_pickle=False)
    path, identity = write_named(output, "", ".npy", array.getvalue())
    mapping, mapping_sha256 = write_named(output, "stations-", ".csv", table(locations))
    counts = np.bincount(prepared["quality"].ravel(), minlength=max(QUALITY) + 1)
    complete = (prepared["quality"] > 0).all(axis=1)
    manifest = {
        "rainfall": {
            "schema": 1, "path": path.relative_to(dataset).as_posix(), "sha256": identity,
            "station_codes": codes, "quality": QUALITY,
            "start_kst": label(0), "end_kst_exclusive": label(SLOT_COUNT),
            "interval_seconds": int(INTERVAL.total_seconds()), "units": "mm accumulated per interval",
            "source_timestamp": "KST interval end minus one minute; available at exclusive interval end",
            "station_mapping": {"path": mapping.relative_to(dataset).as_posix(), "sha256": mapping_sha256,
                                "crs": "EPSG:5181", "assignment": "nearest station to cell center",
                                "excluded": {"1104": "historical coordinates unverified"}},
            "sources": source, "processing_sources_sha256": {name: digest(module_dir / name) for name in processing},
            "policy": {"method": chosen, "tuning_wet_mae_mm": scores, "min_network_observations": MIN_NETWORK_REPORTING,
                       "max_donor_distance_m": SITES_WITHIN_M, "min_donors": MIN_DONORS, "max_idw_donors": MAX_IDW_DONORS,
                       "idw_power": 2, "estimate_decimal_places_mm": ESTIMATE_DECIMALS,
                       "evaluation_seed": 20220808, "linear_comparison_max_gap": MAX_LINEAR_GAP},
            "quality_counts": {name: int(counts[key]) for key, name in QUALITY.items()},
            "complete_interval_count": int(complete.sum()), "unresolved_interval_count": int((~complete).sum()),
            "no_actual_observations_interval_count": int((~np.isfinite(observed).any(axis=1)).sum()),
            "shared_observation_conflicts_preserved_oa1168": conflicts,
            "all_station_contiguous_periods": periods(complete),
        }
    }
    if audit is not None:
        audit = Path(audit)
        audit.mkdir(parents=True, exist_ok=True)
        publish(audit / "imputation_evaluation.csv", table(results))
    publish(dataset / MANIFEST, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return manifest["rainfall"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, help="write masked-observation evaluation CSV here")
    args = parser.parse_args()
    metadata = build(dataset_dir(), audit=args.audit)
    print(json.dumps({key: metadata[key] for key in ("path", "sha256", "quality_counts", "complete_interval_count",
                                                      "unresolved_interval_count", "policy")}, indent=2))


if __name__ == "__main__":
    main()
