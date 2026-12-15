"""Read model results and publish completed dashboard frames from the SFINCS runner."""

import csv
import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock

import numpy as np
from rasterio.features import geometry_mask
from rasterio.warp import transform_geom

from .. import data, observed
from ..frames import DEPTH_BINS, DEPTH_COLORS, RAIN_BINS, RAIN_COLORS, array_png
from ..history import write_json
from .config import INTERVAL_S
from .model import MSK_ACTIVE
from .rainfall import idw_weights

BUILTIN = {"final_extreme": "Extreme rain"}
NETCDF_LOCK = Lock()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class FrameGrid:
    def __init__(self, static_dir, dataset):
        from .publish import map_metadata
        from .run import load_static, load_sumps

        model, self.grid, mask = load_static(static_dir)
        land = np.flipud((mask == MSK_ACTIVE) & ~load_sumps(static_dir, mask.shape))
        with np.load(dataset / model["spatial_model"] / "cells_30m.npz") as cells:
            self.ground = cells["ground_min_open"]
            self.valid = land & (cells["water_fraction"] < 0.5) & np.isfinite(self.ground)
        roofs = np.zeros_like(land)
        with np.load(static_dir / model["surface_table"]) as surfaces:
            roofs.flat[surfaces["source"]] = True
        self.affine, self.map = map_metadata(self.grid, self.valid)
        city = observed.seoul_administrative_boundary()
        geometry = city["geometry"] if city["type"] == "Feature" else city
        if city["type"] == "FeatureCollection":
            geometries = [feature["geometry"] for feature in city["features"]]
        else:
            geometries = [geometry]
        city_cells = geometry_mask(
            [transform_geom("EPSG:4326", data.SEOUL_CRS, item) for item in geometries],
            self.valid.shape, self.affine, invert=True,
        )
        self.rain_domain = city_cells & (land | roofs)
        self.gauges = data.read_gauge_points(dataset)
        self._rain_weights = None
        self._dry_rain_png = None

    def display_metadata(self):
        return {
            "bounds": self.map["bounds"], "coordinates": self.map["frame_coordinates"],
            "depth_legend": list(zip(DEPTH_BINS, (color[:3] for color in DEPTH_COLORS[1:]))),
            "rain_legend": list(zip(RAIN_BINS, (color[:3] for color in RAIN_COLORS[1:]))),
        }

    def depth_png(self, depth):
        return array_png(depth, self.valid, self.affine)

    def depth(self, water_level):
        # The open ground excludes the model's numerical reservoir beds and building obstacles.
        return np.where(self.valid & np.isfinite(water_level), np.maximum(0, water_level - self.ground), 0)

    def rain_weights(self):
        if self._rain_weights is None:
            rows, cols = np.nonzero(self.rain_domain)
            x, y = self.affine * (cols + .5, rows + .5)
            _, gx, gy, *_ = zip(*self.gauges)
            self._rain_weights = idw_weights(x, y, gx, gy)
        return self._rain_weights

    def rain_png(self, gauge_mm, engine=None):
        raining = any(gauge_mm)
        if not raining and self._dry_rain_png is not None:
            return self._dry_rain_png
        rain = np.zeros(self.rain_domain.shape, dtype=np.float32)
        if raining:
            index, weight = self.rain_weights()
            gauge = np.asarray(gauge_mm)
            factor = 3600 / INTERVAL_S
            rain[self.rain_domain] = (gauge[index] * weight).sum(axis=1) * factor
            if engine is not None:
                rows, cols, index, weight = engine
                rain[self.grid.ny - 1 - rows, cols] = (gauge[index] * weight).sum(axis=1) * factor
        image = array_png(rain, self.rain_domain, self.affine, "rain")
        if not raining:
            self._dry_rain_png = image
        return image


@lru_cache(maxsize=2)
def frame_grid(dataset):
    return FrameGrid(dataset / "processed/sfincs_v2/seoul_final", dataset)


def frame_entry(end, event_start, gauge, area):
    return {
        "time": data.utc(end), "start": data.utc(end - timedelta(seconds=INTERVAL_S)),
        "spinup": end <= event_start, "rain_mm": max(gauge), "flooded_area_m2": area,
    }


class LiveFrames:
    def __init__(self, directory):
        self.directory = directory
        self.frames = []
        self.grid = None

    def append(self, interval, event_start, tref, end, rows, cols, water_level, area, forcing, index, weight):
        if self.grid is None:
            self.directory.mkdir(exist_ok=True)
            self.grid = frame_grid(data.dataset_dir())
        number = len(self.frames)
        levels = np.full(self.grid.valid.shape, np.nan, dtype=np.float32)
        levels[self.grid.grid.ny - 1 - rows, cols] = water_level
        depth = self.grid.depth(levels)
        gauge = forcing["gauge_mm"]
        frame = frame_entry(interval.end, event_start, gauge, area)
        frame["max_depth_m"] = float(depth.max())
        (self.directory / f"{number}-depth.png").write_bytes(self.grid.depth_png(depth))
        (self.directory / f"{number}-rain.png").write_bytes(self.grid.rain_png(gauge, (rows, cols, index, weight)))
        self.frames.append(frame)
        write_json(self.directory / "index.json", {
            "total": round((end - tref).total_seconds() / INTERVAL_S), "frames": self.frames,
        })


@lru_cache(maxsize=4)
def archive_index(directory):
    summary = read_json(directory / "run_manifest.json")
    event_start = datetime.fromisoformat(summary["event_start"])
    tref = datetime.fromisoformat(summary["tref"])
    with (directory / "forcing.ndjson").open(encoding="utf-8") as source:
        forcing = [json.loads(line) for line in source]
    with (directory / "budgets.csv").open(encoding="utf-8", newline="") as source:
        budgets = list(csv.DictReader(source))
    result = []
    for number, (rain, budget) in enumerate(zip(forcing, budgets, strict=True)):
        end = tref + timedelta(seconds=rain["end_s"])
        if rain["end_s"] != float(budget["t_s"]):
            raise ValueError("SFINCS forcing and flood data have different intervals.")
        gauge = rain["gauge_mm"]
        frame = frame_entry(end, event_start, gauge, float(budget["flooded_area_m2"]))
        result.append((number, rain["end_s"], gauge, frame))
    return result


def archive_frame(directory, dataset, index):
    with NETCDF_LOCK:
        return _archive_frame(directory, dataset, index)


@lru_cache(maxsize=12)
def _archive_frame(directory, dataset, index):
    import netCDF4

    number, seconds, gauge, entry = archive_index(directory)[index]
    with netCDF4.Dataset(directory / "frames.nc") as archive:
        if archive["time"][number] != seconds:
            raise ValueError("SFINCS depth and rainfall have different intervals.")
        water_level = np.flipud(archive["water_surface_elevation_m"][number].filled(np.nan))
    grid = frame_grid(dataset)
    depth = grid.depth(water_level)
    return {**entry, "max_depth_m": float(depth.max())}, grid.depth_png(depth), grid.rain_png(gauge)


def run_live(static_dir, directory, window):
    from .briefing import LiveBriefing
    from .rain_stream import RainStream
    from .run import run_event

    display = directory / "dashboard"
    publisher = LiveFrames(display)
    # The briefing follows analysis.ndjson in its own threads; the SFINCS loop never waits for it or for Solar.
    finished = Event()
    briefing = LiveBriefing(directory)
    briefing.start(finished.is_set)
    try:
        # Speed 0: the replayed archive is sent as fast as the bounded queue accepts it, so SFINCS sets the pace.
        run_event(static_dir, run_id=directory.name, window=window, out_root=directory.parent, reserved=True,
                  on_frame=publisher.append, should_stop=(directory / "stop-requested").exists,
                  should_pause=(directory / "pause-requested").exists,
                  source=RainStream(directory, speed=0, queue_size=4))
    finally:
        finished.set()
        briefing.close()


def read_events(directory, until=None):
    """Standing query events of a run, optionally up to an interval end time (ISO, any offset)."""
    path = directory / "events.ndjson"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as source:
        events = [json.loads(line) for line in source if line.strip()]
    if until is not None:
        limit = datetime.fromisoformat(until)
        events = [event for event in events if datetime.fromisoformat(event["time"]) <= limit]
    return events


def read_analysis(directory, index=None):
    """Regional summary of one interval (default: the latest), joined with the region list."""
    path = directory / "analysis.ndjson"
    if not path.is_file():
        return None
    summary = None
    with path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                summary = json.loads(line)
                if index is not None and summary["interval"] == index:
                    break
    if summary is None or (index is not None and summary["interval"] != index):
        return None
    meta = read_json(directory / "analysis-regions.json")
    return {**summary, "definitions": {k: v for k, v in meta.items() if k != "regions"}, "region_list": meta["regions"]}


if __name__ == "__main__":
    import sys

    static_dir, directory, window = sys.argv[1:]
    run_live(Path(static_dir), Path(directory), window)
