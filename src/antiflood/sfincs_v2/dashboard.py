"""Read model results and publish completed dashboard frames from the SFINCS runner."""

from array import array
import csv
from collections import Counter
import json
import os
from contextlib import nullcontext
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Event, Lock

import numpy as np

from .. import data, regions
from ..frames import CHANGE_COLORS, DEPTH_BINS, DEPTH_COLORS, RAIN_BINS, RAIN_COLORS, array_png
from ..history import write_json
from .config import FLOOD_THRESHOLD_M, INTERVAL_S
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
        self.static, self.dataset, self.model = static_dir, dataset, model
        self._floor = None
        land = np.flipud((mask == MSK_ACTIVE) & ~load_sumps(static_dir, mask.shape))
        roofs = np.zeros_like(land)
        with np.load(static_dir / model["surface_table"]) as surfaces:
            roofs.flat[surfaces["source"]] = True
        self.affine, self.map = map_metadata(self.grid, land)
        geometry = (tuple(self.affine)[:6], land.shape, str(data.SEOUL_CRS))
        self.city = regions.city_index(*geometry)
        self.dongs = regions.dong_index(*geometry)
        self.valid = land & self.city & (self.dongs >= 0)
        self.rain_domain = self.city & (land | roofs)
        self.gauges = data.read_gauge_points(dataset)
        self._rain_weights = None
        self._dry_rain_png = None

    def dong_at(self, lon, lat):
        """Look up the clicked 30 m cell's administrative code on the analysis lattice."""
        from rasterio.transform import rowcol
        from rasterio.warp import transform

        xs, ys = transform("EPSG:4326", data.SEOUL_CRS, [lon], [lat])
        y, x = rowcol(self.affine, xs[0], ys[0])
        if not (0 <= y < self.grid.ny and 0 <= x < self.grid.nx and self.city[y, x]):
            return None
        index = self.dongs[y, x]
        return regions.catalog().items["dong"][index]["code"] if index >= 0 else None

    def display_metadata(self):
        return {
            "bounds": self.map["bounds"], "coordinates": self.map["frame_coordinates"],
            "depth_legend": list(zip(DEPTH_BINS, (color[:3] for color in DEPTH_COLORS[1:]))),
            "change_legend": [("새로 잠김", CHANGE_COLORS[1][:3]), ("물 빠짐", CHANGE_COLORS[2][:3])],
            "rain_legend": list(zip(RAIN_BINS, (color[:3] for color in RAIN_COLORS[1:]))),
        }

    def depth_png(self, depth):
        return array_png(depth, self.valid, self.affine)

    def archive_floor(self):
        """Load the lowest eligible terrain pixel just once for Replay. Live already has these values."""
        from .run import detail_blocks, open_elevations, open_pixel_blocks

        if self._floor is None:
            rows, cols = np.nonzero(self.valid[::-1])
            eligible = open_pixel_blocks(self.static, self.model, self.grid, rows, cols, dataset=self.dataset)
            blocks = detail_blocks(self.static / "model", self.grid)
            floor = np.full(self.valid.shape, np.inf, dtype=np.float32)
            for i in range(0, len(rows), 20_000):
                s = slice(i, i + 20_000)
                elevations = open_elevations(blocks, rows[s], cols[s], eligible[s])
                floor[::-1][rows[s], cols[s]] = elevations.min(axis=1)
            self._floor = floor
        return self._floor

    def depth(self, water_level, fraction):
        return np.where(self.valid, wet_depth(water_level, self.archive_floor(), fraction), 0)

    def change_png(self, previous, current, *, location=None, cells=None):
        # Counts and fractions have the same order because the number of open pixels is fixed.
        direction = change_sign(previous, current)
        if location is not None:
            # Live uses compact counts in engine order. Scatter only the cells that changed.
            changed = np.flatnonzero(direction)
            source = changed if cells is None else cells[changed]
            raster = np.zeros(self.valid.shape, dtype=np.int8)
            raster[location[0][source], location[1][source]] = direction[changed]
            direction = raster
        return array_png(direction, self.valid, self.affine, "change")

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


def wet_depth(levels, floor, wet):
    # Use the recorded decision, even where rounding the water level to float32 crosses the threshold.
    return np.where((wet > 0) & np.isfinite(floor) & np.isfinite(levels),
                    np.maximum(FLOOD_THRESHOLD_M, levels - floor), 0)


def change_sign(previous, current):
    return (current > previous).astype(np.int8) - (current < previous).astype(np.int8)


def frame_entry(end, event_start, gauge, area, number, summary):
    frame = {
        "time": data.utc(end), "start": data.utc(end - timedelta(seconds=INTERVAL_S)),
        "spinup": end <= event_start, "rain_mm": max(gauge), "flooded_area_m2": area,
        "interval": number, "scope": "seoul_open_5cm",
    }
    if summary is not None:
        if (summary["interval"] != number or datetime.fromisoformat(summary["time"]) != end
                or summary["spinup"] != frame["spinup"]):
            raise ValueError("Regional analysis and map refer to different intervals.")
        frame["city"] = summary["city"]
    return frame


class LiveFrames:
    def __init__(self, directory):
        self.directory = directory
        self.frames = []
        self.grid = None
        self.previous = None

    def append(self, interval, event_start, tref, end, rows, cols, water_level, area, forcing, index, weight,
               *, wet, floor, summary, regional_wet=None):
        if self.grid is None:
            self.directory.mkdir(exist_ok=True)
            self.grid = frame_grid(data.dataset_dir())
        number = len(self.frames)
        location = (self.grid.grid.ny - 1 - rows, cols)
        depth = np.zeros(self.grid.valid.shape, dtype=np.float32)
        depth[location] = wet_depth(water_level, floor, wet)
        depth[~self.grid.valid] = 0
        # FloodAnalysis keeps this same uint8 array and replaces it on each step.
        cells, current = regional_wet if regional_wet is not None else (None, wet)
        if self.previous is not None:
            change = self.grid.change_png(self.previous, current, location=location, cells=cells)
            (self.directory / f"{number}-change.png").write_bytes(change)
        self.previous = current
        gauge = forcing["gauge_mm"]
        frame = frame_entry(interval.end, event_start, gauge, area, number, summary)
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
    analysis = directory / "analysis.ndjson"
    with (analysis.open(encoding="utf-8") if analysis.is_file() else nullcontext([None] * len(forcing))) as rows:
        for number, (rain, budget, line) in enumerate(zip(forcing, budgets, rows, strict=True)):
            end = tref + timedelta(seconds=rain["end_s"])
            if rain["end_s"] != float(budget["t_s"]):
                raise ValueError("SFINCS forcing and flood data have different intervals.")
            gauge = rain["gauge_mm"]
            frame = frame_entry(end, event_start, gauge, float(budget["flooded_area_m2"]),
                                number, json.loads(line) if line is not None else None)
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
        fraction = np.flipud(archive["flooded_open_fraction"][number].filled(0))
    grid = frame_grid(dataset)
    depth = grid.depth(water_level, fraction)
    return {**entry, "max_depth_m": float(depth.max())}, grid.depth_png(depth), grid.rain_png(gauge)


def archive_change(directory, dataset, index):
    import netCDF4

    with NETCDF_LOCK:
        if index <= 0:
            raise ValueError("No preceding frame")
        with netCDF4.Dataset(directory / "frames.nc") as archive:
            pair = slice(index - 1, index + 1)
            seconds = [t for _, t, _, _ in archive_index(directory)[pair]]
            if not np.array_equal(archive["time"][pair], seconds):
                raise ValueError("SFINCS change map time mismatch")
            previous, current = archive["flooded_open_fraction"][pair].filled(0)[:, ::-1]
        return frame_grid(dataset).change_png(previous, current)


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
    with path.open("rb") as source:
        events = [json.loads(line) for line in source if line.endswith(b"\n") and line.strip()]
    if until is not None:
        limit = datetime.fromisoformat(until)
        events = [event for event in events if datetime.fromisoformat(event["time"]) <= limit]
    return events


def _log_replaced(old, stat):
    return old is not None and (not os.path.samestat(old, stat) or stat.st_size < old.st_size
                                or (stat.st_size == old.st_size and stat.st_mtime_ns != old.st_mtime_ns))


class _FloodCounts:
    """Count recorded triggers only. Unpublished intervals never enter the API response."""

    def __init__(self):
        self.lock = Lock()
        self.stat = None
        self.offset = 0
        self.counts = Counter()

    def read(self, path, interval, time):
        with self.lock, path.open("rb") as source:
            stat = os.fstat(source.fileno())
            if _log_replaced(self.stat, stat):
                self.offset = 0
                self.counts.clear()
            self.stat = stat
            source.seek(self.offset)
            for line in source:
                if not line.endswith(b"\n"):
                    break
                event = json.loads(line)
                if event.get("query") == "new_flooding":
                    self.counts[event["interval"], datetime.fromisoformat(event["time"])] += 1
                self.offset += len(line)
            return self.counts[interval, datetime.fromisoformat(time)]


@lru_cache(maxsize=4)
def _flood_counts(directory):
    return _FloodCounts()


def new_flood_count(directory, interval, time):
    try:
        return _flood_counts(directory).read(directory / "events.ndjson", interval, time)
    except (OSError, ValueError, KeyError):
        return None  # No event log is different from a recorded interval with no triggers.


class _AnalysisIndex:
    """Byte positions only. AnalysisWriter appends one newline-terminated row per interval."""

    def __init__(self, path):
        self.path = path
        self.lock = Lock()
        self.stat = None
        self.offsets = array("Q", [0])

    def read(self, index, *, preceding=0):
        with self.lock, self.path.open("rb", buffering=65536) as source:
            stat = os.fstat(source.fileno())
            if _log_replaced(self.stat, stat):
                self.offsets = array("Q", [0])
            self.stat = stat
            offsets = self.offsets
            if offsets[-1] < stat.st_size:
                source.seek(offsets[-1])
                for line in source:
                    if not line.endswith(b"\n"):
                        break  # Re-read a partial write on the next request.
                    offsets.append(offsets[-1] + len(line))
            if index is None:
                index = len(offsets) - 2
            if not 0 <= index < len(offsets) - 1:
                return None
            start = offsets[max(0, index - preceding)]
            source.seek(start)
            return source.read(offsets[index + 1] - start)


@lru_cache(maxsize=4)
def _analysis_index(path):
    return _AnalysisIndex(path)


def read_analysis(directory, index=None):
    """Regional summary of one interval (default: the latest), joined with the region list."""
    try:
        line = _analysis_index(directory / "analysis.ndjson").read(index)
    except FileNotFoundError:
        return None
    if not line:
        return None
    summary = json.loads(line)
    if index is not None and summary["interval"] != index:
        return None
    meta = read_json(directory / "analysis-regions.json")
    return {**summary, "definitions": {k: v for k, v in meta.items() if k != "regions"}, "region_list": meta["regions"]}


def dong_history(directory, index, code):
    """Up to seven endpoints for one selected dong, stopping at the visible interval and phase boundary."""
    try:
        regions = read_json(directory / "analysis-regions.json")["regions"]
        column = next(i for i, r in enumerate(regions) if r["code"] == code)
        block = _analysis_index(directory / "analysis.ndjson").read(index, preceding=6)
    except (FileNotFoundError, StopIteration):
        return None
    if not block:
        return None
    points = []
    for offset, line in enumerate(reversed(block.splitlines())):
        row = json.loads(line)
        if not offset:
            end = datetime.fromisoformat(row["time"])
            spinup = row["spinup"]
        if row["spinup"] != spinup:
            break
        if (row["interval"] != index - offset
                or datetime.fromisoformat(row["time"]) != end - timedelta(seconds=offset * INTERVAL_S)):
            return None
        points.append({"time": row["time"], "flooded_m2": row["regions"]["flooded_m2"][column]})
    return {"code": code, "interval": index, "points": points[::-1]}


if __name__ == "__main__":
    import sys

    static_dir, directory, window = sys.argv[1:]
    run_live(Path(static_dir), Path(directory), window)
