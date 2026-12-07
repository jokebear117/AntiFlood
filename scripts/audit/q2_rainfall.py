"""Q2: trace rainfall from the raw Seoul CSV to the engine's accumulated volume.

Raw ZIP -> prepared array -> real producer TCP lines -> consumer parser -> cell rain rate -> engine rain m3.
Writes outputs/audit/independent/q2_rainfall.json."""

import csv
import json
import re
import socket
import threading
from collections import defaultdict
from datetime import datetime, timedelta
from io import TextIOWrapper
from zipfile import ZipFile

import numpy as np
import shapefile

from common import ROOT, write
from antiflood import producer
from antiflood.consumer import Receiver
from antiflood.data import KST, dataset_dir, load_grid, load_gauges, make_rain_interval
from antiflood.rainfall import RainfallArchive
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid

YEAR = datetime(2022, 1, 1, tzinfo=KST)
SLOTS = 365 * 144
ASOS108 = (126.9658, 37.5714)


def raw_values(dataset):
    """Independent read of the raw CSV: {(slot, code): [values]} for readings at minute 9 of each 10 minutes."""
    out, irregular = defaultdict(list), 0
    with ZipFile(dataset / "raw/rainfall/rainfall_2022.zip", metadata_encoding="cp949") as z:
        for name in z.namelist():
            with TextIOWrapper(z.open(name), encoding="cp949", newline="") as f:
                for row in csv.DictReader(f):
                    t = datetime.fromisoformat(row["자료수집 시각"]).replace(tzinfo=KST)
                    if t.minute % 10 != 9 or t.second:
                        irregular += 1
                        continue
                    if not row["10분우량"].strip():
                        continue
                    slot = int((t - timedelta(minutes=9) - YEAR) / timedelta(minutes=10))
                    if 0 <= slot < SLOTS:
                        out[(slot, row["강우량계 코드"].strip())].append(float(row["10분우량"]))
    return out, irregular


def stations(dataset):
    with ZipFile(dataset / "raw/rainfall/stations_epsg5181.zip") as z:
        with shapefile.Reader(shp=z.open("seoul_rain.shp"), dbf=z.open("seoul_rain.dbf"), encoding="cp949") as s:
            return {str(r.record["GAUGE_CODE"]): tuple(r.shape.points[0]) for r in s.iterShapeRecords()}


def kma_august(dataset):
    text = (dataset / "raw/rainfall/kma/seoul_asos108_daily_2022.html").read_bytes().decode("utf-8", "replace")
    table = text[text.find("<table"):]
    days = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
        if len(cells) == 13 and re.fullmatch(r"\d+.*", cells[0]) and cells[0][:-1].isdigit():
            value = cells[8].replace("&nbsp;", "")
            days[int(cells[0][:-1])] = float(value) if value else 0.0
    return days


def prepared_vs_raw(archive, raw):
    rows, codes = archive.rows, archive.codes
    quality, mm = rows["quality"], rows["mm"]
    checked = mismatch = ambiguous_raw = 0
    for j, code in enumerate(codes):
        for slot in np.flatnonzero(quality[:, j] == 1):
            values = raw.get((int(slot), code))
            checked += 1
            if not values or values[0] != mm[slot, j] or len(set(values)) > 1:
                mismatch += 1
    for key, values in raw.items():
        if len(set(values)) > 1:
            ambiguous_raw += 1
    raw_unused = sum(1 for (slot, code) in raw if code in archive.index
                     and quality[slot, archive.index[code]] not in (1,) and len(set(raw[(slot, code)])) == 1)
    return {"oa1168_values_checked": checked, "mismatch": mismatch, "raw_conflicting_keys": ambiguous_raw,
            "raw_unambiguous_values_not_marked_oa1168": raw_unused, "pass": mismatch == 0}


def imputation_recheck(archive, coords, policy):
    """Recompute every estimated value from the same row's actual observations only."""
    q, mm = archive.rows["quality"], archive.rows["mm"]
    actual = np.where((q == 1) | (q == 2), mm, np.nan)
    xy = np.array([coords[c] for c in archive.codes])
    dist = np.hypot(*(xy[:, None, :] - xy[None, :, :]).transpose(2, 0, 1))
    estimated = np.argwhere(np.isin(q, (3, 4, 5)))
    worst, count, flagged_method = 0.0, 0, set()
    for slot, j in estimated:
        flagged_method.add(int(q[slot, j]))
        row = actual[slot]
        if np.isfinite(row).sum() < policy["min_network_observations"]:
            worst = np.inf
            continue
        donors = np.flatnonzero((dist[j] > 0) & (dist[j] <= policy["max_donor_distance_m"]))
        donors = donors[np.argsort(dist[j, donors], kind="stable")]
        donors = donors[np.isfinite(row[donors])]
        if donors.size < policy["min_donors"]:
            worst = np.inf
            continue
        if policy["method"] == "nearest":
            value = row[donors[0]]
        else:
            use = donors[:policy["max_idw_donors"]]
            w = 1 / dist[j, use] ** 2
            value = round(float(np.sum(row[use] * w) / w.sum()), policy["estimate_decimal_places_mm"])
        worst = max(worst, abs(value - mm[slot, j]))
        count += 1
    unresolved = int((q == 0).sum())
    unresolved_nan = bool(np.all(np.isnan(mm[q == 0])))
    return {"method": policy["method"], "estimated_values": int(len(estimated)), "rechecked": count,
            "quality_codes_present": sorted(flagged_method), "max_abs_difference_mm": worst,
            "unresolved_values": unresolved, "unresolved_are_nan_not_zero": unresolved_nan,
            "pass": bool(worst < 1e-9 and unresolved_nan)}


def units_against_kma(archive, coords):
    days = kma_august(dataset_dir())
    from rasterio.warp import transform
    x, y = transform("EPSG:4326", "EPSG:5181", [ASOS108[0]], [ASOS108[1]])
    code = min(coords, key=lambda c: np.hypot(coords[c][0] - x[0], coords[c][1] - y[0]))
    distance = float(np.hypot(coords[code][0] - x[0], coords[code][1] - y[0]))
    j = archive.index[code]
    aug = int((datetime(2022, 8, 1, tzinfo=KST) - YEAR) / timedelta(minutes=10))
    gauge = archive.rows["mm"][aug:aug + 31 * 144, j].reshape(31, 144)
    complete = (archive.rows["quality"][aug:aug + 31 * 144, j].reshape(31, 144) > 0).all(axis=1)
    sums = gauge.sum(axis=1)
    kma = np.array([days.get(d + 1, 0.0) for d in range(31)])
    ok = complete & (kma > 0)
    hourly = archive.rows["mm"][aug:aug + 31 * 144]
    peak_60 = max(np.convolve(np.nan_to_num(hourly[:, k]), np.ones(6), "valid").max() for k in range(hourly.shape[1]))
    return {"gauge": code, "gauge_distance_to_asos108_m": distance,
            "aug8": {"gauge_mm": float(sums[7]), "kma_asos108_mm": float(kma[7])},
            "august_total": {"gauge_mm": float(sums[ok].sum()), "kma_mm": float(kma[ok].sum()), "days": int(ok.sum())},
            "daily_correlation": float(np.corrcoef(sums[ok], kma[ok])[0, 1]),
            "network_peak_60min_mm_august": float(peak_60),
            "pass": bool(0.5 < sums[ok].sum() / kma[ok].sum() < 2 and np.corrcoef(sums[ok], kma[ok])[0, 1] > 0.8)}


def capture_producer(window="extreme"):
    """Run the real producer at speed 0 against a local listener and keep every NDJSON line."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    lines = []

    def accept():
        conn, _ = listener.accept()
        with conn, conn.makefile("rb") as f:
            for line in f:
                lines.append(line)
    thread = threading.Thread(target=accept)
    thread.start()
    producer.main(["--experiment-window", window, "--speed", "0", "--port", str(port)])
    thread.join()
    listener.close()
    return [json.loads(line) for line in lines]


def tcp_trace(archive, messages, gauge_codes):
    known = frozenset(archive.codes)
    receiver = Receiver(None, None, gauge_codes, known, threading.Event())
    hello = messages[0]
    start = datetime.fromisoformat(hello["start"].replace("Z", "+00:00"))
    first = int((start - YEAR) / timedelta(minutes=10))
    columns = [archive.index[c] for c in gauge_codes]
    parsed, mismatch = [], 0
    for message in messages[1:-1]:
        item = receiver.interval(message, 0.0)
        slot = first + message["seq"]
        expected = archive.rows["mm"][slot, columns]
        if not np.array_equal(item["amounts"], expected) or item["start"] != YEAR + slot * timedelta(minutes=10):
            mismatch += 1
        parsed.append(item)
    return parsed, {"messages": len(messages), "intervals": len(parsed), "mismatch": mismatch,
                    "end_message_count": messages[-1].get("interval_count"),
                    "pass": mismatch == 0 and len(parsed) == hello["interval_count"]}


def assignment_and_volume(parsed, intervals=12):
    dataset = dataset_dir()
    grid = load_grid(dataset)
    gauges, gauge_map = load_gauges(dataset, grid)
    coords = np.array([(g[1], g[2]) for g in gauges])
    rows, cols = np.nonzero(grid.valid)
    x = grid.affine.c + (cols + 0.5) * 30.0
    y = grid.affine.f - (rows + 0.5) * 30.0
    nearest = np.empty(rows.size, dtype=np.int64)
    for s in range(0, rows.size, 200_000):
        d = (x[s:s + 200_000, None] - coords[None, :, 0]) ** 2 + (y[s:s + 200_000, None] - coords[None, :, 1]) ** 2
        nearest[s:s + 200_000] = d.argmin(axis=1)
    assigned = gauge_map[rows, cols]
    disagree = int((assigned != nearest).sum())
    session = SimulationSession(grid, TileGrid(grid), NativeEngine(), gauge_map, len(gauges), parsed[0]["start"], 8)
    counts = np.bincount(nearest, minlength=len(gauges))
    trace = []
    for item in parsed[:intervals]:
        interval = make_rain_interval(item["start"], item["amounts"], item["quality"])
        before = session.rain_m3
        session.set_rain(interval)
        rate_ok = np.array_equal(session.rain.reshape(grid.valid.shape)[rows, cols],
                                 interval.gauge_mm[nearest] / (1000 * 600.0))
        while not session.advance_step():
            pass
        expected = float(counts @ interval.gauge_mm) / 1000 * 900
        trace.append({"start": item["start"].isoformat(), "max_mm": float(interval.gauge_mm.max()),
                      "engine_rain_m3": session.rain_m3 - before, "independent_rain_m3": expected,
                      "relative_error": (session.rain_m3 - before - expected) / expected if expected else 0.0,
                      "cell_rate_exact": bool(rate_ok), "time_after": session.time.isoformat(),
                      "steps": session.interval_steps})
    session.verify()
    worst = max(abs(t["relative_error"]) for t in trace)
    gauge_cells = {gauges[i][0]: int(c) for i, c in enumerate(counts)}
    return {"valid_cells": int(rows.size), "gauges_used": len(gauges), "assignment_disagreements": disagree,
            "cells_per_gauge": gauge_cells, "intervals": trace, "max_relative_volume_error": worst,
            "pass": bool(disagree == 0 and worst < 1e-9 and all(t["cell_rate_exact"] for t in trace))}


def main():
    dataset = dataset_dir()
    archive = RainfallArchive(dataset)
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))["rainfall"]
    raw, irregular = raw_values(dataset)
    coords = stations(dataset)
    results = {"manifest_units": manifest["units"], "manifest_timestamp_rule": manifest["source_timestamp"],
               "raw_irregular_minute_readings_ignored": irregular,
               "prepared_vs_raw": prepared_vs_raw(archive, raw),
               "imputation": imputation_recheck(archive, coords, manifest["policy"]),
               "units_against_kma": units_against_kma(archive, coords)}
    messages = capture_producer("extreme")
    grid_codes = tuple(g[0] for g in load_gauges(dataset, load_grid(dataset))[0])
    parsed, results["tcp_trace"] = tcp_trace(archive, messages, grid_codes)
    results["assignment_and_volume"] = assignment_and_volume(parsed)
    results["all_pass"] = all(v["pass"] for v in results.values() if isinstance(v, dict) and "pass" in v)
    write("q2_rainfall.json", results)
    for k, v in results.items():
        print(k, v if k != "assignment_and_volume" else {a: b for a, b in v.items() if a != "cells_per_gauge"})


if __name__ == "__main__":
    main()
