"""Verify Consumer-produced flood windows and unchanged physical output on a saved event."""

import argparse
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
from rasterio import Affine

from antiflood import comparison, history, regions
from antiflood.api import app
from antiflood.flood_windows import DONG_MAPPING, SNAPSHOT
from antiflood.stream import FLOOD_DEPTH_M

QUERIES = ((36, 1), (72, 1), (144, 12))


def dense_counts(directory, valid, widths, frame_count):
    expected = {width: np.zeros(np.count_nonzero(valid), dtype=np.uint16) for width in widths}
    for index in range(frame_count - max(widths), frame_count):
        wet = history.load_depth(directory, f"{index:05d}")[valid] >= FLOOD_DEPTH_M
        for width in widths:
            if index >= frame_count - width:
                expected[width] += wet
    return expected


def stats_ms(rows, name):
    values = np.array([row[name] for row in rows]) * 1000
    return {"median": float(np.median(values)), "p95": float(np.quantile(values, 0.95))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="Physics-only run directory")
    parser.add_argument("live", type=Path, help="Run directory with exact flood windows")
    args = parser.parse_args()

    baseline = history.read_metadata(args.baseline)
    run = history.read_metadata(args.live)
    assert baseline["conditions"]["input_sha256"] == run["conditions"]["input_sha256"]
    check = comparison.verify_runs(args.baseline, args.live)
    assert check["bitwise_equal"], check

    frame_count = check["frames_compared"]
    assert frame_count >= 144
    valid = np.load(args.live / "valid.npy")
    output = args.live.parent.parent
    stream_directory = output / "streams" / run["stream_id"]
    expected = dense_counts(args.live, valid, tuple(width for width, _ in QUERIES), frame_count)
    latest_frame = history.read_frame(args.live, f"{frame_count - 1:05d}")
    with np.load(stream_directory / SNAPSHOT) as saved:
        assert str(saved["as_of"]) == latest_frame["time"]
        assert int(saved["intervals"]) == frame_count
        for width, counts in expected.items():
            np.testing.assert_array_equal(saved[f"counts_{width}"], counts)

    meta = run["map"]
    ids = regions.dong_index(tuple(meta["grid_transform"]), valid.shape, meta["grid_crs"])[valid]
    np.testing.assert_array_equal(ids, np.load(stream_directory / DONG_MAPPING))
    city = regions.seoul_cells(valid, Affine(*meta["grid_transform"]), meta["grid_crs"])[valid]
    ids = np.where(city, ids, -1)
    catalog = regions.catalog().items["dong"]
    os.environ["ANTIFLOOD_OUTPUT"] = str(output)
    uri = f"/api/streams/{run['stream_id']}/flood-windows"
    counts_by_query = {}
    with TestClient(app) as client:
        assert client.get(uri, params={"hours": 7}).status_code == 422
        for width, minimum in QUERIES:
            response = client.get(uri, params={"hours": width // 6, "minimum_intervals": minimum})
            assert response.is_success, response.text
            result = response.json()
            wet = expected[width] >= minimum
            assert result["method"] == "exact_bit_buffer" and result["status"] == "complete"
            assert result["as_of"] == latest_frame["time"]
            assert result["valid_cells"] == int(city.sum()) and result["scope"] == "seoul"
            assert result["flooded_cells"] == int(np.count_nonzero(wet & city))
            counts_by_query[str(width)] = result["flooded_cells"]
            rows = {row["code"]: row for row in result["dongs"]}
            for index in np.unique(ids[ids >= 0]):
                region = ids == index
                row = rows[catalog[index]["code"]]
                assert row["valid_cells"] == int(region.sum())
                assert row["flooded_cells"] == int(wet[region].sum())
                assert (row["rank"] is None) == (row["flooded_cells"] == 0)

    lines = (stream_directory / "metrics.ndjson").read_text(encoding="utf-8").splitlines()
    metrics = [json.loads(line) for line in lines]
    assert len(metrics) == frame_count
    print(json.dumps({
        "live_run_id": args.live.name, "baseline_run_id": args.baseline.name, "stream_id": run["stream_id"],
        "bitwise_identical_physics_frames": frame_count, "bitwise_identical_maximum": check["event_maximum"]["bitwise_equal"],
        "latest_window_flooded_cells": counts_by_query, "verified_dongs": len(rows),
        "physical_calculation_ms": stats_ms(metrics, "calculation_seconds"),
        "analysis_update_ms": stats_ms(metrics, "flood_window_update_seconds"),
        "analysis_publication_ms": stats_ms(metrics, "flood_window_publication_seconds"),
        "analysis_update_sum_seconds": sum(row["flood_window_update_seconds"] for row in metrics),
        "analysis_publication_sum_seconds": sum(row["flood_window_publication_seconds"] for row in metrics),
        "physical_calculation_sum_seconds": sum(row["calculation_seconds"] for row in metrics),
        "analysis_array_bytes": metrics[-1]["flood_window_array_bytes"],
        "snapshot_bytes": (stream_directory / SNAPSHOT).stat().st_size,
        "mapping_bytes": (stream_directory / DONG_MAPPING).stat().st_size,
    }, indent=2))


if __name__ == "__main__":
    main()
