"""Independently compare every final quality cell with both source ZIP archives."""
import argparse
import csv
import hashlib
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

import numpy as np


def source_matrix(path, codes, names, historical):
    values = np.full((52560, len(codes)), np.nan)
    conflicts = np.zeros(values.shape, dtype=bool)
    positions = {code: index for index, code in enumerate(codes)}
    rows = 0
    with ZipFile(path, metadata_encoding="cp949") as archive:
        for member in archive.namelist():
            if not member.endswith("2022.csv" if historical else ".csv"):
                continue
            with TextIOWrapper(archive.open(member), encoding="cp949", newline="") as source:
                for record in csv.DictReader(source):
                    name = record["강우량계명"].strip()
                    if historical:
                        code = names[name]
                    else:
                        code = record["강우량계 코드"].strip()
                        assert names.setdefault(name, code) == code
                    rows += 1
                    if code not in positions:
                        continue
                    stamp = datetime.fromisoformat(record["시간" if historical else "자료수집 시각"])
                    if stamp.year != 2022 or stamp.minute % 10 != 9 or stamp.second or stamp.microsecond:
                        continue
                    try:
                        mm = float(record["10분우량"])
                    except ValueError:
                        continue
                    if not math.isfinite(mm) or mm < 0:
                        continue
                    index = ((stamp - datetime(2022, 1, 1)) // timedelta(minutes=10), positions[code])
                    old = values[index]
                    if math.isfinite(old) and old != mm:
                        conflicts[index] = True
                    values[index] = mm
    values[conflicts] = np.nan
    return values, rows


def verify(dataset):
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf8"))["rainfall"]
    codes = manifest["station_codes"]
    assert len(codes) == len(set(codes)) == 47
    path = dataset / manifest["path"]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == manifest["sha256"]
    array = np.load(path, allow_pickle=False)
    flags, values = array["quality"], array["mm"]
    names = {}
    raw = dataset / "raw/rainfall"
    primary, primary_rows = source_matrix(raw / "rainfall_2022.zip", codes, names, False)
    archive, archive_rows = source_matrix(raw / "oa-22715_2021-2024.zip", codes, names, True)
    first = np.isfinite(primary)
    second = ~first & np.isfinite(archive)
    assert flags.shape == primary.shape
    assert np.array_equal(flags == 1, first)
    assert np.array_equal(flags == 2, second)
    assert np.array_equal(values[first], primary[first])
    assert np.array_equal(values[second], archive[second])
    assert np.isin(flags, list(range(6))).all()
    assert np.array_equal(np.isnan(values), flags == 0)
    assert np.isfinite(values[flags > 0]).all() and (values[flags > 0] >= 0).all()
    challenge = check_estimates(dataset, manifest, np.where(first, primary, archive), flags, values)
    return {"independent_challenge": challenge, "sha256": digest, "source_rows": [primary_rows, archive_rows],
            "quality_counts": {str(i): int((flags == i).sum()) for i in range(6)},
            "complete_intervals": int((flags != 0).all(axis=1).sum()),
            "additional_wet_gauge_intervals": int((archive[second] > 0).sum()),
            "source_conflicts_primary_retained": int((first & np.isfinite(archive) & (archive != primary)).sum())}


def check_estimates(dataset, meta, actual, flags, values):
    with (dataset / meta["station_mapping"]["path"]).open(encoding="utf-8-sig", newline="") as handle:
        stations = list(csv.DictReader(handle))
    assert [s["station_code"] for s in stations] == meta["station_codes"]
    xy = np.array([[float(s["epsg5181_x_m"]), float(s["epsg5181_y_m"])] for s in stations])
    distance = np.linalg.norm(xy[:, None] - xy, axis=2)
    method = meta["policy"]["method"]
    assert method in ("nearest", "idw")
    nov = (datetime(2022, 11, 1) - datetime(2022, 1, 1)).days * 144
    errors = []
    network = np.isfinite(actual).sum(axis=1)
    for col in range(actual.shape[1]):
        order = np.argsort(distance[col], kind="stable")
        nearby = order[(distance[col, order] > 0) & (distance[col, order] <= 8000)]
        good = np.isfinite(actual[:, nearby])
        eligible = (network >= 35) & (good.sum(axis=1) >= 3)
        unknown = ~np.isfinite(actual[:, col])
        expected = unknown & eligible
        assert np.array_equal(flags[:, col] == (3 if method == "nearest" else 5), expected)
        assert np.array_equal(flags[:, col] == 0, unknown & ~eligible)
        wet = (actual[:, col] > 0) & eligible & (network >= 36)
        sample = np.flatnonzero(wet[nov:nov + 30 * 144])[::7] + nov
        for row in np.r_[np.flatnonzero(expected), sample]:
            donors = nearby[good[row]][:5]
            amounts = actual[row, donors]
            mm = amounts[0] if method == "nearest" else np.average(amounts, weights=distance[col, donors] ** -2)
            if unknown[row]:
                assert abs(values[row, col] - mm) <= 0.500001e-6
            else:
                errors.append(round(mm, 6) - actual[row, col])
    assert errors
    return {"november_wet_withheld": len(errors), "wet_mae_mm": float(np.mean(np.abs(errors))),
            "wet_max_abs_error_mm": float(np.max(np.abs(errors)))}


def verify_static(dataset):
    from antiflood.data import DEFAULT_BOUNDS, load_gauges, load_grid

    grid = load_grid(dataset, bounds=DEFAULT_BOUNDS)
    stations, assigned = load_gauges(dataset, grid)
    xy = np.array([(x, y) for _, x, y, _ in stations])
    rows, cols = np.nonzero(grid.valid)
    farthest = 0.
    for start in range(0, len(rows), 8192):
        r, c = rows[start:start + 8192], cols[start:start + 8192]
        x, y = grid.affine * (c + 0.5, r + 0.5)
        d = np.hypot(x[:, None] - xy[:, 0], y[:, None] - xy[:, 1])
        assert np.array_equal(np.argmin(d, axis=1), assigned[r, c])
        farthest = max(farthest, float(d.min(axis=1).max()))
    assert len(rows) == 837154 and len(set(assigned[grid.valid])) == len(stations) == 47
    return {"valid_grid_cells": len(rows), "assigned_stations": len(stations), "farthest_m": farthest}


def verify_rebuild(dataset):
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp)
        raw = fresh / "raw/rainfall"
        raw.mkdir(parents=True)
        for name in ("stations_epsg5181.zip", "rainfall_2022.zip", "oa-22715_2021-2024.zip"):
            (raw / name).symlink_to(dataset / "raw/rainfall" / name)
        subprocess.run([sys.executable, "-m", "antiflood.rainfall_build", "--audit", str(fresh / "audit")],
                       env={**os.environ, "ANTIFLOOD_DATASET": str(fresh)}, check=True, stdout=subprocess.DEVNULL)
        canonical = dataset / "manifest.json"
        assert (fresh / "manifest.json").read_bytes() == canonical.read_bytes()
        meta = json.loads(canonical.read_text())["rainfall"]
        for path in (meta["path"], meta["station_mapping"]["path"]):
            assert (fresh / path).read_bytes() == (dataset / path).read_bytes()
        assessment = Path("dataset-audit/imputation_evaluation.csv")
        assert (fresh / "audit" / assessment.name).read_bytes() == assessment.read_bytes()
        return {"manifest_byte_equal": True, "array_and_mapping_byte_equal": True,
                "holdout_report_byte_equal": True}


def capture(dataset):
    env = {**os.environ, "ANTIFLOOD_DATASET": str(dataset)}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(30)
        args = ["--start", "2022-08-08T20:00", "--end", "2022-08-08T20:30",
                "--speed", "3000", "--port", str(listener.getsockname()[1])]
        with subprocess.Popen([sys.executable, "-m", "antiflood.producer", *args], env=env,
                              stdout=subprocess.DEVNULL) as producer:
            conn, _ = listener.accept()
            with conn, conn.makefile("rb") as stream:
                messages = [(time.time(), json.loads(line)) for line in stream]
            assert producer.wait(timeout=10) == 0
    hello = messages[0][1]
    intervals = messages[1:-1]
    assert len(intervals) == 3 and messages[-1][1]["type"] == "end"
    meta = json.loads((dataset / "manifest.json").read_text())["rainfall"]
    archive = np.load(dataset / meta["path"], mmap_mode="r")
    kst = timezone(timedelta(hours=9))
    year_start = datetime(2022, 1, 1, tzinfo=kst)
    assert hello["rainfall_sha256"] == meta["sha256"]
    for i, (received, interval) in enumerate(intervals):
        expected = datetime.fromisoformat(hello["start"]) + i * timedelta(minutes=10)
        assert interval["seq"] == i and datetime.fromisoformat(interval["interval_start"]) == expected
        assert datetime.fromisoformat(interval["interval_end"]) == expected + timedelta(minutes=10)
        row_index = (expected - year_start) // timedelta(minutes=10)
        row = archive[row_index]
        measured = expected + timedelta(minutes=9)
        expected_readings = [(station, measured, float(mm), int(flag))
                             for station, (mm, flag) in zip(meta["station_codes"], row) if flag]
        assert [(code, datetime.fromisoformat(stamp), mm, flag)
                for code, stamp, mm, flag in interval["readings"]] == expected_readings
        due = hello["clock_start"] + (i + 1) * 0.2
        assert abs(interval["scheduled_at"] - due) < 0.00001 and received >= due
    return [message for _, message in messages]


def isolate(dataset, root):
    for key in ("raw/dem", "raw/drainage", "raw/rainfall/stations_epsg5181.zip",
                "processed/seoul_pump_capacity_by_district.csv", "processed/seoul_drainage_capacity_30m.tif",
                "processed/seoul_boundary_2025.geojson", "processed/seoul_admin_regions_20220701.geojson"):
        target = root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(dataset / key)


def consume(root, output, mode, messages, gap=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "ANTIFLOOD_BOUNDS": "127.005,37.470,127.065,37.535",
           "ANTIFLOOD_OUTPUT": str(output), "ANTIFLOOD_DATASET": str(root)}
    command = [sys.executable, "-m", "antiflood.consumer", "--mode", mode, "--port", str(port)]
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, text=True) as child:
        run = json.loads(child.stdout.readline())["stream_id"]
        with socket.create_connection(("127.0.0.1", port), timeout=15) as conn:
            conn.sendall(b"".join((json.dumps(m) + "\n").encode() for m in messages))
            conn.shutdown(socket.SHUT_WR)
        stdout, _ = child.communicate(timeout=90)
        assert child.returncode == (2 if gap else 0), stdout
    directory = output / "streams" / run
    meta = json.loads((directory / "stream.json").read_text())
    frames = output / "frames" / meta["segments"][0]["run_id"]
    depths = []
    for path in sorted(frames.glob("[0-9]*.npz")):
        with np.load(path) as values:
            depths.append(values["depth"].copy())
    if gap:
        state = json.loads((directory / "checkpoint.json").read_text())
        assert state["next_interval_start"] == messages[2]["interval_start"]
        with np.load(directory / "checkpoint.npz") as check:
            assert np.array_equal(check["depth"].astype("float32"), depths[0].ravel())
    identity = json.loads((frames / "run.json").read_text())["conditions"]["input_sha256"]
    return depths, identity


def verify_stream(dataset):
    messages = capture(dataset)
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        from antiflood.rainfall import RainfallArchive

        damaged = base / "damaged"
        damaged.mkdir()
        shutil.copy(dataset / "manifest.json", damaged / "manifest.json")
        rainfall_path = json.loads((damaged / "manifest.json").read_text())["rainfall"]["path"]
        target = damaged / rainfall_path
        target.parent.mkdir(parents=True)
        shutil.copy(dataset / rainfall_path, target)
        with target.open("r+b") as handle:
            handle.seek(-2, 2)
            byte = handle.read(1)
            handle.seek(-1, 1)
            handle.write(bytes([byte[0] ^ 1]))
        try:
            RainfallArchive(damaged)
        except ValueError as exc:
            assert "hash" in str(exc).lower() or "digest" in str(exc).lower() or "sha" in str(exc).lower()
        else:
            raise AssertionError("A corrupted rainfall array was accepted")
        root = base / "static"
        isolate(dataset, root)
        reference, a = consume(root, base / "ref", "reference", messages)
        optimized, b = consume(root, base / "opt", "optimized", messages)
        assert a == b and len(reference) == len(optimized) == 3
        assert all(np.array_equal(x, y) for x, y in zip(reference, optimized))
        assert reference[0].max() > 0
        messages[2] = {**messages[2], "readings": []}
        broken, _ = consume(root, base / "gap", "optimized", messages, gap=True)
        assert len(broken) == 1 and np.array_equal(broken[0], optimized[0])
        return {"research_input_sha256": messages[0]["rainfall_sha256"], "three_interval_sha256": a,
                "equal_depth_frames": len(reference), "preserved_pre_gap_max_depth_m": float(broken[0].max()),
                "damaged_array_rejected": True, "static_only_consumer": True, "release_end_delay_seconds": 0.2}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("Dataset"))
    parser.add_argument("--check", choices=("raw", "stream", "static", "rebuild"), default="raw")
    args = parser.parse_args()
    check = {"raw": verify, "stream": verify_stream, "static": verify_static, "rebuild": verify_rebuild}[args.check]
    print(json.dumps(check(args.dataset.resolve()), indent=2))
