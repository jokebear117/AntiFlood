"""Check both map definitions against frozen fractions before Web Mercator reprojection."""
import argparse
from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
from time import perf_counter

import netCDF4
import numpy as np
from PIL import Image
from rasterio.warp import transform_geom

from antiflood import data, regions
from antiflood.sfincs_v2.config import FLOOD_THRESHOLD_M
from antiflood.sfincs_v2.dashboard import archive_index, change_sign, frame_grid, read_analysis, read_json
from antiflood.sfincs_v2.dashboard_api import saved_index
from antiflood.sfincs_v2.run import detail_blocks, open_elevations, open_pixel_blocks
from antiflood.sfincs_v2.stream_analysis import PIXEL_M2


def change_map(grid, footprint, delta):
    """Run-length encoded 30 m cells, north up, at the same scale on both axes."""
    y, x = np.nonzero(footprint)
    left, top = int(x.min()) - 3, int(y.min()) - 3
    width, height = int(x.max()) - left + 4, int(y.max()) - top + 4
    geometry = regions.catalog().geometry("dong", "1150062000")
    shape = transform_geom("EPSG:4326", data.SEOUL_CRS, geometry)
    outline = []
    for polygon in shape["coordinates"]:
        for ring in polygon:
            points = [(~grid.affine) * point for point in ring]
            outline.append("M" + " ".join(f"{x-left:.1f},{y-top:.1f}" for x, y in points) + "Z")
    path = "".join(outline)
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" role="img" viewBox="0 0 {width} {height}">',
           '<title>공항동의 2022년 8월 8일 13시부터 10분간 침수 면적 변화</title>',
           '<desc>주황색은 침수 픽셀이 늘어난 셀, 파란색은 줄어든 셀이다. 한 셀의 한 변은 30m다.</desc>',
           f'<path d="{path}" fill="#e8eef1" fill-rule="evenodd"/>']
    for condition, color in ((delta > 0, "#c54b18"), (delta < 0, "#176c99")):
        runs = []
        for row in np.unique(y):
            edges = np.flatnonzero(np.diff((footprint[row] & condition[row]).astype(int), prepend=0, append=0))
            for start, end in edges.reshape(-1, 2):
                runs.append(f"M{start-left},{row-top}h{end-start}v1H{start-left}z")
        svg.append(f'<path fill="{color}" d="{"".join(runs)}" shape-rendering="crispEdges"/>')
    svg.append(f'<path d="{path}" stroke="#334f5e" stroke-width=".65" fill="none"/></svg>')
    return "\n".join(svg) + "\n"


def compare_reference(directory, reference):
    def rows(run, file):
        with (run / file).open(encoding="utf-8") as src:
            yield from map(json.loads, src)

    if (directory / "analysis-regions.json").read_bytes() != (reference / "analysis-regions.json").read_bytes():
        raise ValueError("Different administrative boundaries or analysis settings")
    errors = {}
    for i, (a, b) in enumerate(zip(rows(directory, "analysis.ndjson"), rows(reference, "analysis.ndjson"), strict=True)):
        if a["interval"] != i or b["interval"] != i or a["time"] != b["time"] or a["spinup"] != b["spinup"]:
            raise ValueError(f"Misaligned analysis at {i}")
        for key, value in a["regions"].items():
            other = b["regions"][key]
            if value is None and other is None:
                continue
            delta = np.abs(np.subtract(value, other))
            errors[key] = max(errors.get(key, 0.), float(np.max(delta)))
    def events(run):
        return sorted((r["interval"], r["query"], r["region"]["code"] if r["region"] else None)
                      for r in rows(run, "events.ndjson"))

    keys = events(directory)
    if keys != events(reference):
        raise ValueError("Standing query results differ from reference")
    return dict(run=reference.name, intervals=i + 1, matching_events=len(keys), region_max_abs_error=errors)


def compare_lookup(directory):
    """Measure the regional reader in isolation. Include first lookup and the cost of building its index."""
    path = directory / "analysis.ndjson"

    def scan(index, buffering=-1):
        with path.open("rb", buffering=buffering) as stream:
            for i, line in enumerate(stream):
                if i == index:
                    row = json.loads(line)
                    meta = read_json(directory / "analysis-regions.json")
                    regions = meta.pop("regions")
                    return {**row, "definitions": meta, "region_list": regions}
        raise ValueError(f"Missing interval {index}")

    methods = {"scan": scan, "scan_64k": lambda i: scan(i, 65536),
               "offsets_64k": lambda i: read_analysis(directory, i)}
    frames = saved_index(directory)
    times = {name: [] for name in methods}
    order = list(methods)
    for frame in frames:
        index = frame["interval"]
        seen = []
        for name in order:
            start = perf_counter()
            result = methods[name](index)
            times[name].append(1000 * (perf_counter() - start))
            seen.append(result)
        if (seen[0]["interval"] != index or seen[0]["city"] != frame["city"]
                or any(r != seen[0] for r in seen[1:])):
            raise ValueError(f"Differing regional responses for interval {index}")
        order = order[1:] + order[:1]
    stats = {name: {"first": values[0], "median": float(np.median(values)),
                    "p95": float(np.quantile(values, .95)), "total": sum(values)}
             for name, values in times.items()}
    return {"run": directory.name, "checked_equal": len(frames), "file_bytes": path.stat().st_size,
            "read_analysis_ms": stats, "samples_ms": times}


def check(directory, figure=None, reference=None):
    dataset = data.dataset_dir()
    grid = frame_grid(dataset)
    index = archive_index(directory)
    replay = saved_index(directory)
    if [x["interval"] for x in replay] != [i for i, _, _, frame in index if not frame["spinup"]]:
        raise ValueError("Replay and event interval IDs differ")
    display = directory / "dashboard"
    check_png = (display / "index.json").is_file() and not replay[0].get("regenerated")
    compared = 0
    shape = grid.valid.shape
    geometry = (tuple(grid.affine)[:6], shape, str(data.SEOUL_CRS))
    dongs = regions.dong_index(*geometry)
    with np.load(dataset / grid.model["spatial_model"] / "cells_30m.npz") as cells:
        old_floor = cells["ground_min_open"]
        water = cells["water_fraction"]
        old_valid = grid.valid & (water < 0.5) & np.isfinite(old_floor)
    # Independently count eligible pixels, including mixed river-bank cells.
    south, east = np.nonzero(grid.valid[::-1])
    north = grid.grid.ny - 1 - south
    eligible = open_pixel_blocks(grid.static, grid.model, grid.grid, south, east)
    blocks = detail_blocks(grid.static / "model", grid.grid)
    count = np.zeros(shape, dtype=np.uint8)
    for start in range(0, len(south), 20000):
        s = slice(start, start + 20000)
        terrain = open_elevations(blocks, south[s], east[s], eligible[s])
        count[north[s], east[s]] = np.isfinite(terrain).sum(axis=1)
    del blocks, eligible
    previous = previous_area = None
    samples, peak, reversals = [], {}, []
    example = None
    with netCDF4.Dataset(directory / "frames.nc") as nc:
        if len(nc["time"]) != len(index):
            raise ValueError("Incomplete replay")
        for i, seconds, _, frame in index:
            if nc["time"][i] != seconds:
                raise ValueError("Clock mismatch")
            if frame["spinup"]:
                continue
            if previous is None:
                if not i:
                    raise ValueError("Need one preceding frame for change analysis.")
                previous = nc["flooded_open_fraction"][i - 1].filled(0)[::-1]
                previous_area = index[i - 1][3]["flooded_area_m2"]
            levels = nc["water_surface_elevation_m"][i].filled(np.nan)[::-1]
            fraction = nc["flooded_open_fraction"][i].filled(0)[::-1]
            expected = grid.valid & (fraction > 0)
            old = old_valid & (levels - old_floor >= FLOOD_THRESHOLD_M)
            depth = grid.depth(levels, fraction)
            wet = np.rint(fraction * count).astype(int)
            delta = wet - np.rint(previous * count).astype(int)
            city = frame["city"]
            published = replay[len(samples)]
            if published["time"] != frame["time"] or published.get("city") != city:
                raise ValueError(f"Replay analysis time or city mismatch at {i}")
            if check_png:
                # Reproject on the replay path and compare decoded pixels, independent of PNG compression.
                # Depth categories above 5 cm can round differently after NetCDF float32 storage.
                for layer, png in (("depth", grid.depth_png(depth)), ("change", grid.change_png(previous, fraction))):
                    with Image.open(display / f"{i}-{layer}.png") as live, Image.open(BytesIO(png)) as saved:
                        if layer == "depth":
                            a, b = np.asarray(live)[..., 3] > 0, np.asarray(saved)[..., 3] > 0
                        else:
                            a, b = np.asarray(live), np.asarray(saved)
                        if not np.array_equal(a, b):
                            raise ValueError(f"Live and saved {layer} footprints disagree at {i}")
                compared += 1
            if (not np.array_equal(change_sign(previous, fraction)[grid.valid], np.sign(delta)[grid.valid])
                    or wet.sum() * PIXEL_M2 != city["flooded_m2"]
                    or delta.clip(min=0).sum() * PIXEL_M2 != city["new_m2"]
                    or -delta.clip(max=0).sum() * PIXEL_M2 != city["receded_m2"]):
                raise ValueError(f"Inconsistent change or city area at {i}")
            now = datetime.fromisoformat(frame["time"]).astimezone(data.KST).isoformat()
            if now == "2022-08-08T13:10:00+09:00":
                dong, _ = regions.catalog().get("dong", "1150062000")
                region = dongs == dong
                fields = read_analysis(directory, i)["regions"]
                if (delta[region].clip(min=0).sum() * PIXEL_M2 != fields["new_m2"][dong]
                        or -delta[region].clip(max=0).sum() * PIXEL_M2 != fields["receded_m2"][dong]):
                    raise ValueError("Example and regional areas disagree")
                example = {k: fields[k][dong] for k in ("new_m2", "receded_m2", "change_m2")}
                if figure:
                    with figure.open("x", encoding="utf-8", newline="\n") as dest:
                        dest.write(change_map(grid, region, delta))
            change = city["new_m2"] - city["receded_m2"]
            whole = frame["flooded_area_m2"] - previous_area
            if change * whole < 0:
                reversals.append(dict(time=now, city_change_m2=change, domain_change_m2=whole))
            extra, missing = old & ~expected, expected & ~old
            differences = int(np.count_nonzero((depth >= FLOOD_THRESHOLD_M) != expected))
            if differences or abs(depth.max() - city["max_depth_m"]) > 0.0001:
                raise ValueError(f"Depth map and regional statistics disagree at {i}")
            samples.append(dict(time=now, wet_cells=int(expected.sum()), old_extra=int(extra.sum()),
                                old_extra_touching_water=int((extra & (water > 0)).sum()),
                                old_missing=int(missing.sum()), old_missing_half_water=int((missing & (water >= .5)).sum()),
                                new_differences=differences))
            if not peak or depth.max() > peak["depth_m"]:
                y, x = np.unravel_index(depth.argmax(), shape)
                peak = dict(time=now, depth_m=float(depth[y, x]), open_pixels=int(count[y, x]),
                            wet_pixels=int(wet[y, x]), north_row=int(y), col=int(x),
                            dong=regions.catalog().items["dong"][dongs[y, x]]["name"],
                            ground_min_m=float(grid.archive_floor()[y, x]), surface_m=float(levels[y, x]),
                            native_volume_m3=float(nc["water_volume_m3"][i, grid.grid.ny - 1 - y, x]),
                            area_in_cells_over_5m_m2=float(wet[depth >= 5].sum() * PIXEL_M2),
                            city_m2=city["flooded_m2"])
            previous, previous_area = fraction, frame["flooded_area_m2"]
    if not samples:
        raise ValueError("No event frames.")
    if figure and example is None:
        raise ValueError("The example requires the Extreme event.")
    y, x = peak["north_row"], peak["col"]
    fabdem = np.full(shape, np.nan, dtype=np.float32)
    data.read_elevation(dataset, fabdem, grid.affine, data.SEOUL_CRS)
    peak["fabdem_m"] = float(fabdem[y, x])
    peak["median_floor_5x5_m"] = float(np.median(grid.archive_floor()[y-2:y+3, x-2:x+3]))
    return {"run": directory.name, "intervals": len(samples), "analysis_cells": int((count > 0).sum()),
            "live_png_pairs_checked": compared,
            **({"reference": compare_reference(directory, reference)} if reference else {}),
            "totals": {k: sum(s[k] for s in samples) for k in samples[0] if k != "time"},
            "peak": peak, "gonghang_1310": example, "reversals": reversals, "intervals_checked": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--reference", type=Path, help="compare dong fields and standing queries with this complete run")
    parser.add_argument("--figure", type=Path, help="new SVG for the 13:10 Gonghang-dong example")
    parser.add_argument("--lookup", action="store_true", help="only compare regional Replay reads")
    args = parser.parse_args()
    if args.lookup and (args.figure or args.reference):
        parser.error("--lookup is a separate regional reader benchmark")
    result = compare_lookup(args.run) if args.lookup else check(args.run, args.figure, args.reference)
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
