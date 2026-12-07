"""Check the Seoul scope through the running dashboard API and the Solar plan executor."""

import argparse
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import numpy as np
from PIL import Image
from rasterio.io import MemoryFile
from rasterio.warp import transform

from antiflood import analysis, analysis_executor, analysis_plan, metrics, regions, research
from antiflood.data import ROOT, dataset_dir, seoul_mask
from antiflood.flood_windows import DONG_MAPPING, SEOUL_MAPPING, SNAPSHOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", help="One of the two runs in the published comparison.")
    parser.add_argument("ordinary_run_id", help="A completed saved run without a sensitivity comparison.")
    parser.add_argument("--frames", type=Path, default=ROOT / "outputs/frames")
    parser.add_argument("--url", default="http://localhost:8000")
    args = parser.parse_args()

    def get(path, **query):
        with urlopen(f"{args.url}/api/{path}" + ("?" + urlencode(query) if query else ""), timeout=90) as response:
            return response.read()

    def payload(path, **query):
        return json.loads(get(path, **query))

    session = analysis.Session(args.frames, dataset_dir(), args.run_id, {})
    run = session.run
    city = run.valid & seoul_mask(run.valid.shape, run.affine, all_touched=False)
    exterior = run.valid & ~city
    assert exterior.any() and city.any()
    np.testing.assert_array_equal(session.region("all").mask, city)
    np.testing.assert_array_equal(session.region({"type": "preset", "name": "seoul"}).mask, city)
    flooded = city & (run.maximum() >= analysis.FLOOD_M)
    expected_area = flooded.sum() * analysis.CELL_AREA_M2
    expected_share = flooded.sum() / city.sum()

    path = f"runs/{run.id}"
    saved = payload(path)
    assert saved["boundary_sensitivity"]["threshold_m"] == analysis.FLOOD_M
    assert payload(f"runs/{args.ordinary_run_id}")["boundary_sensitivity"] is None
    try:
        get(f"runs/{args.ordinary_run_id}/boundary-sensitivity.png")
        raise AssertionError("An unrelated run has a sensitivity map.")
    except HTTPError as exc:
        assert exc.code == 404
    image = np.asarray(Image.open(BytesIO(get(f"{path}/boundary-sensitivity.png"))))
    assert np.count_nonzero(image[..., 3])
    buffer = np.asarray(Image.open(BytesIO(get(f"{path}/buffer.png"))))
    assert np.count_nonzero(buffer[..., 3])
    city_stats = payload(f"{path}/region-stats", level="seoul", frame="event_maximum")["rows"][0]
    assert city_stats["cells"] == int(city.sum()) and city_stats["flooded_area_m2"] == expected_area
    assert abs(city_stats["flooded_share"] - expected_share) < 5.1e-6

    district_stats = payload(f"{path}/region-stats", level="district", frame="event_maximum")["rows"]
    district_ids = regions.run_index(run, "district")
    assert not np.any(exterior & (district_ids >= 0))
    assert sum(row["cells"] for row in district_stats) == np.count_nonzero(district_ids >= 0)
    assert sum(row["flooded_area_m2"] or 0 for row in district_stats) <= expected_area
    early, late = run.depth(0), run.depth(len(run.frames) - 1)
    desk = SimpleNamespace(run_data=lambda run_id: run, frame_root=args.frames)
    observed = research.ResearchDesk.observe(desk, run.frames[-1]["id"])
    assert observed["flooded_area_km2"] == np.count_nonzero((late >= analysis.FLOOD_M) & city) * analysis.CELL_AREA_M2 / 1e6
    assert observed["max_depth_m"] == float(late[city].max())
    series = payload(f"{path}/region-series", level="seoul")
    assert np.isclose(series["values"]["flooded_share"][-1], np.count_nonzero((late >= analysis.FLOOD_M) & city) / city.sum())

    with MemoryFile(get(f"{path}/export", format="geotiff", kind="depth", level="seoul", frame="event_maximum")) as memory:
        with memory.open() as exported:
            masked = exported.read(1, masked=True)
            assert masked.count() == city.sum()
            assert np.count_nonzero(masked.compressed() >= analysis.FLOOD_M) * analysis.CELL_AREA_M2 == expected_area
            assert np.count_nonzero(masked.compressed() == 0)
    with MemoryFile(get(f"{path}/export", format="geotiff", kind="depth", level="district",
                        frame="event_maximum", code=district_stats[0]["code"])) as memory:
        with memory.open() as exported:
            assert exported.read_masks(1).astype(bool).sum() == district_stats[0]["cells"]

    solar = analysis_plan.validate(session, {"type": "regional", "group_by": "none",
                                   "time": {"type": "full_event"}, "metrics": ["event_flooded_area_m2", "event_flooded_share"]})
    row = analysis_executor.execute(session, solar)["table"]["rows"][0]
    assert row["event_flooded_area_m2"] == expected_area
    assert abs(row["event_flooded_share"] - expected_share) < 5.1e-6

    buffer_cell = np.unravel_index(np.argmax(np.where(exterior, late, -1)), city.shape)
    city_cell = np.unravel_index(np.argmax(np.where(city, late, -1)), city.shape)
    point_queries = {}
    for scope, (r, c) in (("buffer", buffer_cell), ("seoul", city_cell)):
        x, y = run.affine * (c + .5, r + .5)
        lon, lat = (values[0] for values in transform(run.crs, "EPSG:4326", [x], [y]))
        point = payload("frames/" + run.frames[-1]["id"] + "/point", lon=lon, lat=lat)
        assert point["spatial_scope"] == scope and point["depth_m"] == float(late[r, c])
        assert ("boundary_sensitive" in point) == (scope == "seoul")
        point_queries[scope] = [lon, lat]

    r, c = np.argwhere(~run.valid)[0]
    x, y = run.affine * (c + .5, r + .5)
    lon, lat = (values[0] for values in transform(run.crs, "EPSG:4326", [x], [y]))
    try:
        get("frames/" + run.frames[-1]["id"] + "/point", lon=lon, lat=lat)
        raise AssertionError("A cell outside the computed area has a depth value.")
    except HTTPError as exc:
        assert exc.code == 404

    with TemporaryDirectory() as temp:
        directory = Path(temp)
        old = regions.dong_index(tuple(run.affine)[:6], city.shape, run.crs)
        np.save(directory / DONG_MAPPING, old[run.valid])
        np.save(directory / SEOUL_MAPPING, city[run.valid])
        counts = np.asarray((early >= analysis.FLOOD_M) | exterior, dtype=np.uint8)
        np.savez(directory / SNAPSHOT, as_of=run.times[-1], intervals=36, valid_cells=run.valid.sum(), counts_36=counts[run.valid])
        window = metrics.flood_window_distribution(directory, 6, 1)
        assert window["valid_cells"] == city.sum()
        assert window["flooded_cells"] == np.count_nonzero(counts & city)

    print(json.dumps({"passed": True, "seoul_cells": int(city.sum()), "flooded_area_m2": int(expected_area),
                      "flooded_share": expected_share, "points": point_queries, "final_frame": run.frames[-1]["id"]}, indent=2))


if __name__ == "__main__":
    main()
