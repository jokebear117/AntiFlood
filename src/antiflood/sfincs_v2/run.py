"""Run one SFINCS event on a prepared static model and write outputs/runs/<id>/ (§9, §10).

Live frames are written from the XMI water level after every 10-minute interval. After the run, native map
variables (subgrid volume, velocity) are added from sfincs_map.nc; nothing is derived where the engine wrote none.
"""

import csv
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from .. import data as legacy
from . import MODEL_VERSION
from .config import ENGINE, FLOOD_THRESHOLD_M, INTERVAL_S, SUBGRID_PIXELS, SURFACE_ORDER, repo_root
from .engine import Interval, SfincsEvent, read_native_map
from .model import MSK_ACTIVE, MSK_OUTFLOW, GridSpec
from .rainfall import RainfallPartitioner, SurfaceTable, idw_weights

KST = legacy.KST


def load_static(static_dir):
    static_dir = Path(static_dir)
    manifest = json.loads((static_dir / "manifest.json").read_text())
    mapping = np.load(static_dir / "cell_mapping.npz")
    grid = GridSpec(float(mapping["x0"]), float(mapping["y0"]), int(mapping["nx"]), int(mapping["ny"]), float(mapping["dx"]))
    return manifest, grid, mapping["mask_south"]


def load_sumps(static_dir, shape):
    """South-up cells of the virtual sumps: kept in the water budget, left out of flood statistics and maps."""
    mapping = np.load(Path(static_dir) / "cell_mapping.npz")
    return mapping["sump_south"] if "sump_south" in mapping else np.zeros(shape, dtype=bool)


def stage_valid_from(static_dir, manifest, tref, end):
    """First 10-minute time from which every boundary cell has an observed level up to end (None without a stage)."""
    if not manifest.get("stage_file"):
        return None
    z = np.load(Path(static_dir) / manifest["stage_file"], allow_pickle=True)
    axis = z["axis"].astype("datetime64[m]")
    boundary = z["kind"] == "boundary"
    t0, t1 = np.datetime64(tref.replace(tzinfo=None), "m"), np.datetime64(end.replace(tzinfo=None), "m")
    sel = (axis >= t0) & (axis <= t1)
    v = z["values"][:, sel]
    cells = (1 - z["w"][boundary])[:, None] * v[z["i"][boundary]] + z["w"][boundary][:, None] * v[z["j"][boundary]]
    missing = np.flatnonzero(~np.isfinite(cells).all(axis=0))
    if axis[sel][0] != t0 or axis[sel][-1] != t1:
        raise ValueError(f"the observed stage record does not reach from {tref} to {end}")
    if not len(missing):
        return tref
    first = axis[sel][missing[-1]] + np.timedelta64(10, "m")
    return datetime.fromisoformat(str(first)).replace(tzinfo=tref.tzinfo)


def write_stage_inputs(static_dir, manifest, work, grid, tref, end):
    """Boundary series and initial river levels for this window, from the observed record kept with the model."""
    if not manifest.get("stage_file"):
        return None
    import netCDF4

    from .integrated import boundary_series, initial_levels
    from .model import _write_initial_levels

    z = np.load(Path(static_dir) / manifest["stage_file"], allow_pickle=True)
    stage = {k: z[k] for k in ("values", "flat", "i", "j", "w", "kind")}
    stage["axis"] = z["axis"].astype("datetime64[m]")
    boundary = stage["kind"] == "boundary"
    times, values = boundary_series(stage, tref, end, boundary)
    np.savetxt(Path(work) / "sfincs.bzs", np.column_stack([times, values]), fmt="%.4f")
    initial = np.flipud(initial_levels(stage, grid, tref))  # row 0 = south
    with netCDF4.Dataset(Path(work) / "sfincs.nc") as nc:
        names = ("mesh2d_face_x", "mesh2d_face_y")
        x, y = (np.asarray(nc[n][:], dtype=np.float64) for n in names)
    rows, cols = grid.cell_of(x, y)
    _write_initial_levels(Path(work), None, np.where(rows >= 0, initial[rows, cols], np.nan))
    return {"boundary_points": int(boundary.sum()), "stations": [str(v) for v in z["stations"]],
            "initial_river_cells": int(np.isfinite(initial).sum())}


def load_surfaces(static_dir, manifest, grid, cells, gauges):
    """Per engine cell: open area by surface class, and roof transfers with the roof cell's own gauge weights."""
    if not manifest.get("surface_table"):
        return None
    z = np.load(Path(static_dir) / manifest["surface_table"], allow_pickle=True)
    if list(z["surface_order"]) != list(SURFACE_ORDER):
        raise ValueError("surface classes of the static model differ from config.SURFACE_ORDER")
    north_rows = grid.ny - 1 - cells.rows
    area = z["class_area"][north_rows, cells.cols].astype(np.float64)
    lookup = -np.ones(grid.ny * grid.nx, dtype=np.int64)
    lookup[north_rows * grid.nx + cells.cols] = np.arange(len(cells.rows))
    target = lookup[z["target"]]
    if (target < 0).any():
        raise ValueError("a roof transfer targets a cell that is not an engine cell")
    sr, sc = np.divmod(z["source"], grid.nx)
    sx = grid.x0 + (sc + 0.5) * grid.dx
    sy = grid.y0 + (grid.ny - sr - 0.5) * grid.dx
    gi, gw = idw_weights(sx, sy, [g[1] for g in gauges], [g[2] for g in gauges])
    return SurfaceTable(area, target.copy(), target, z["area_m2"].astype(np.float64), gi, gw)


def open_pixel_blocks(static_dir, manifest, grid, rows, cols, *, dataset=None):
    """(n, 144) True for detail pixels that are neither building nor permanent water, oriented like sorted_subpixels."""
    if not manifest.get("spatial_model"):
        return None
    import rasterio

    spatial_dir = (dataset or legacy.dataset_dir()) / manifest["spatial_model"]
    with rasterio.open(spatial_dir / "building_mask_2p5m.tif") as b, rasterio.open(spatial_dir / "river_mask_2p5m.tif") as r:
        closed = b.read(1) > 0
        closed |= r.read(1) > 0
    s = SUBGRID_PIXELS
    blocks = closed[::-1].reshape(grid.ny, s, grid.nx, s).swapaxes(1, 2)
    return ~blocks[rows, cols].reshape(len(rows), s * s)


def boundary_budget(work, manifest, budget_rows, tref_s=0.0):
    """Per interval: river exchange (city→river > 0), inflow to open edge cells, pumped and zone-drained volume (m³)."""
    import netCDF4

    path = Path(work) / "sfincs_his.nc"
    if not path.is_file():
        return None
    with netCDF4.Dataset(path) as nc:
        t = np.asarray(nc["time"][:], dtype=np.float64)
        series = {}
        if "crosssection_discharge" in nc.variables:
            names = [b"".join(n).decode().strip() if n.dtype.kind == "S" else str(n) for n in nc["crosssection_name"][:]]
            q = np.asarray(nc["crosssection_discharge"][:], dtype=np.float64)
            q = q if q.shape[0] == len(t) else q.T  # (time, crs)
            names = np.array(names)
            series["river_exchange"] = q[:, np.char.startswith(names, "river_")].sum(axis=1)
            series["edge_inflow"] = q[:, np.char.startswith(names, "edge_")].sum(axis=1)
        if "drainage_discharge" in nc.variables:
            d = np.asarray(nc["drainage_discharge"][:], dtype=np.float64)
            series["pumped"] = (d if d.shape[0] == len(t) else d.T).sum(axis=1)
        if "urban_drainage_discharge" in nc.variables:
            d = np.asarray(nc["urban_drainage_discharge"][:], dtype=np.float64)
            series["zone_drained"] = (d if d.shape[0] == len(t) else d.T).sum(axis=1)
    out = []
    for row in budget_rows:
        t1 = row["t_s"]
        t0 = t1 - INTERVAL_S
        sel = (t >= t0 - 1e-6) & (t <= t1 + 1e-6)
        entry = {}
        for key, values in series.items():
            entry[f"{key}_m3"] = float(np.trapezoid(values[sel], t[sel])) if sel.sum() > 1 else None
        out.append(entry)
    return out


def detail_blocks(model_dir, grid, *, basis_raster=None):
    """A south-up (row, column, dy, dx) view of the engine's detail elevations."""
    import rasterio

    s = SUBGRID_PIXELS
    with rasterio.open(basis_raster or Path(model_dir) / "subgrid/dep_subgrid_lev0.tif") as src:
        dep = src.read(1)
        tr = src.transform
    px = grid.dx / s
    if tr.e < 0:  # north-up raster: flip so row 0 is the southern edge
        dep = dep[::-1]
        y_south = tr.f + tr.e * src.height
    else:
        y_south = tr.f
    # HydroMT writes the detail raster on a slightly larger extent than the grid; locate the grid inside it.
    c0 = int(round((grid.x0 - tr.c) / px))
    r0 = int(round((grid.y0 - y_south) / px))
    if c0 < 0 or r0 < 0 or abs(tr.a - px) > 1e-6:
        raise ValueError("detail raster does not cover the model grid at the expected resolution")
    dep = dep[r0: r0 + grid.ny * s, c0: c0 + grid.nx * s]
    return dep.reshape(grid.ny, s, grid.nx, s).swapaxes(1, 2)


def open_elevations(blocks, rows, cols, open_pixels):
    """Use the same exclusion mask and nodata convention for map and regional statistics."""
    cell = blocks[rows, cols].reshape(len(rows), SUBGRID_PIXELS ** 2).astype(np.float32, copy=False)
    if open_pixels is not None:
        cell[~open_pixels] = np.inf
    cell[~np.isfinite(cell) | (cell <= -9000)] = np.inf
    return cell


def sorted_subpixels(model_dir, grid, rows, cols, open_pixels=None, *, basis_raster=None):
    """(n, 144) ascending detail elevations of each engine cell; excluded pixels (buildings, water) are +inf."""
    blocks = detail_blocks(model_dir, grid, basis_raster=basis_raster)
    return np.sort(open_elevations(blocks, rows, cols, open_pixels), axis=1)


def flooded_fraction(sorted_dep, zs, threshold=FLOOD_THRESHOLD_M):
    open_count = np.isfinite(sorted_dep).sum(axis=1)
    wet = (sorted_dep <= (zs[:, None] - threshold)).sum(axis=1)
    return np.where(open_count > 0, wet / np.maximum(open_count, 1), 0.0), open_count


def vm_hwm_kb(pid):
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


class FrameWriter:
    def __init__(self, path, grid, rows, cols, tref, quality):
        import netCDF4

        self.nc = netCDF4.Dataset(path, "w")
        self.rows, self.cols = rows, cols
        nc = self.nc
        nc.createDimension("time", None)
        nc.createDimension("y", grid.ny)
        nc.createDimension("x", grid.nx)
        t = nc.createVariable("time", "f8", ("time",))
        t.units = f"seconds since {tref:%Y-%m-%d %H:%M:%S} +09:00"
        x = nc.createVariable("x", "f8", ("x",))
        y = nc.createVariable("y", "f8", ("y",))
        x[:] = grid.x0 + (np.arange(grid.nx) + 0.5) * grid.dx
        y[:] = grid.y0 + (np.arange(grid.ny) + 0.5) * grid.dx
        x.units = y.units = "m"
        crs = nc.createVariable("crs", "i4")
        crs.epsg_code = "EPSG:5181"
        self.vars = {}
        for name, units, note in (
            ("water_surface_elevation_m", "m", "SFINCS zs (XMI), absolute; vertical datum in data_quality"),
            ("max_local_depth_m", "m", "max(0, zs - lowest detail elevation of the cell)"),
            ("flooded_open_fraction", "1", f"open detail pixels with depth >= {FLOOD_THRESHOLD_M} m / open pixels"),
        ):
            v = nc.createVariable(name, "f4", ("time", "y", "x"), zlib=True, complevel=1, fill_value=np.float32(np.nan))
            v.units, v.long_name, v.grid_mapping = units, note, "crs"
            self.vars[name] = v
        nc.data_quality = json.dumps(quality)
        nc.engine = json.dumps(ENGINE)
        nc.model_version = MODEL_VERSION
        nc.y_order = "row 0 = south"
        self.n = 0

    def write(self, t, fields):
        self.nc["time"][self.n] = t
        for name, values in fields.items():
            grid = np.full(self.vars[name].shape[1:], np.nan, dtype=np.float32)
            grid[self.rows, self.cols] = values
            self.vars[name][self.n] = grid
        self.n += 1
        self.nc.sync()

    def add_native(self, nc, native, msk_south):
        for name, out, units in (("subgrid_volume", "water_volume_m3", native.get("subgrid_volume_units")),
                                 ("u", "velocity_u_ms", native.get("u_units")), ("v", "velocity_v_ms", native.get("v_units"))):
            if name not in native:
                continue
            v = nc.createVariable(out, "f4", ("time", "y", "x"), zlib=True, complevel=1, fill_value=np.float32(np.nan))
            v.units = units or "unknown"
            v.long_name = f"native SFINCS map variable '{name}'"
            count = min(self.n, len(native["time_s"]) - 1)
            for k in range(count):  # native index 0 is t = 0; frame k is the end of interval k
                v[k] = np.where(msk_south > 0, native[name][k + 1], np.nan).astype(np.float32)
        if "subgrid_volume" in native:
            eq = nc.createVariable("equivalent_depth_m", "f4", ("time", "y", "x"), zlib=True, complevel=1,
                                   fill_value=np.float32(np.nan))
            eq.units, eq.long_name = "m", "native subgrid volume / 900 m2"
            for k in range(min(self.n, len(native["time_s"]) - 1)):
                eq[k] = np.where(msk_south > 0, native["subgrid_volume"][k + 1] / 900.0, np.nan).astype(np.float32)

    def close(self):
        self.nc.close()


def event_window(window_id):
    """(start, end) of a representative period in EXPERIMENT_WINDOWS.json."""
    from ..experiment_windows import load_config

    for window in load_config()["windows"]:
        if window["id"] == window_id:
            return legacy.parse_kst(window["start_kst"]), legacy.parse_kst(window["end_exclusive_kst"])
    raise KeyError(f"unknown window {window_id}")


def set_model_times(model_dir, tref, tstop, max_output_s):
    """Shift the copied model to another event: only the time keys of sfincs.inp change, never the static inputs."""
    path = Path(model_dir) / "sfincs.inp"
    values = {"tref": f"{tref:%Y%m%d %H%M%S}", "tstart": f"{tref:%Y%m%d %H%M%S}", "tstop": f"{tstop:%Y%m%d %H%M%S}",
              "dtmaxout": f"{max_output_s:.1f}"}
    lines = []
    for line in path.read_text().splitlines():
        key = line.split("=", 1)[0].strip()
        lines.append(f"{key:<20} = {values.pop(key)}" if key in values else line)
    if values:
        raise ValueError(f"sfincs.inp lacks {sorted(values)}")
    path.write_text("\n".join(lines) + "\n")


def rain_source(dataset, codes):
    """Default input: read the archive directly, one interval at a time, without stream timestamps."""
    def intervals(start, end):
        for interval in legacy.iter_rain_intervals(dataset, codes, start, end, allow_gaps=True):
            yield interval, None
    return intervals


def run_event(static_dir, *, run_id=None, window=None, threads=None, out_root=None, stop_after=None,
              on_frame=None, should_stop=None, should_pause=None, source=None, analysis=True, reserved=False):
    """source(start, end) yields (RainInterval or None for an unresolved interval, stream timestamps or None)."""
    import resource

    from .stream_analysis import AnalysisWriter, RegionKeys, regional_stats, wet_pixels

    if stop_after is not None and stop_after < 1:
        raise ValueError("--intervals must be positive")
    run_id = run_id or f"sfincs-{datetime.now(KST):%Y%m%d-%H%M%S}"
    out = Path(out_root or repo_root() / "outputs/runs") / run_id
    # The dashboard reserves its UUID directory before launching the worker.
    if not reserved:
        out.mkdir(parents=True)
    manifest, grid, mask_south = load_static(static_dir)
    static_dir = Path(static_dir)
    dataset = legacy.dataset_dir()
    times = manifest["time"]
    if window:
        event_start, end = event_window(window)
    else:
        event_start = datetime.fromisoformat(times["event_start"]).replace(tzinfo=KST)
        end = datetime.fromisoformat(times["event_end"]).replace(tzinfo=KST)
    tref = event_start - timedelta(seconds=times["spinup_s"])
    # Spin-up starts after the last unresolved rainfall interval before the event; it is shortened, never filled in.
    codes = tuple(g[0] for g in legacy.read_gauge_points(dataset))
    gaps = [k for k, iv in enumerate(legacy.iter_rain_intervals(dataset, codes, tref, event_start, allow_gaps=True))
            if iv is None]
    spinup_note = None
    if gaps:
        tref += timedelta(seconds=(gaps[-1] + 1) * INTERVAL_S)
        spinup_note = f"{len(gaps)} unresolved interval(s) before the event; spin-up shortened to start at {tref}"
    stage_from = stage_valid_from(static_dir, manifest, tref, end)
    if stage_from is not None and stage_from > tref:
        if stage_from > event_start:
            raise ValueError(f"observed river stage is missing inside the event (until {stage_from}); the run is not "
                             "started rather than filled in")
        note = f"observed river stage missing before {stage_from}; spin-up shortened to start there"
        spinup_note = note if spinup_note is None else spinup_note + "; " + note
        tref = stage_from
    start = tref
    work = out / "model"
    shutil.copytree(static_dir / "model", work, ignore=shutil.ignore_patterns("sfincs_map.nc", "sfincs_his.nc", "*.log"))
    set_model_times(work, tref, end, (end - event_start).total_seconds())
    stage_note = write_stage_inputs(static_dir, manifest, work, grid, tref, end)

    status = {"run_id": run_id, "state": "starting", "model_version": MODEL_VERSION}
    write_json = lambda path, obj: Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str))  # noqa: E731
    write_json(out / "status.json", status)

    gauges = legacy.read_gauge_points(dataset)
    face_map = None
    if "coarsening" in manifest:
        from .coarsened_model import CommonGridMap

        face_map = CommonGridMap(static_dir, grid)
    t_setup = time.perf_counter()
    event = SfincsEvent(work, grid, mask_south, None, threads=threads, log_path=out / "forcing.ndjson", face_map=face_map)
    info = event.worker.info
    rows, cols = event.cells.rows, event.cells.cols
    if face_map is None:
        x, y, zmin = info["x"], info["y"], info["zmin"]
    else:
        x = grid.x0 + (cols + 0.5) * grid.dx
        y = grid.y0 + (rows + 0.5) * grid.dx
        # The reference XMI exposes Float32 coordinates to the rainfall interpolator.
        x = x.astype(info["coordinate_dtype"]).astype(np.float64)
        y = y.astype(info["coordinate_dtype"]).astype(np.float64)
        zmin = face_map.zmin
    index, weight = idw_weights(x, y, [g[1] for g in gauges], [g[2] for g in gauges])
    surfaces = load_surfaces(static_dir, manifest, grid, event.cells, gauges)
    event.partitioner = RainfallPartitioner(
        surfaces or SurfaceTable.uniform(len(rows), grid.dx * grid.dx, "unknown"), index, weight)
    sump_south = load_sumps(static_dir, mask_south.shape)
    land = event.cells.land & ~sump_south[rows, cols]
    sorted_dep = sorted_subpixels(
        work, grid, rows, cols, open_pixel_blocks(static_dir, manifest, grid, rows, cols),
        basis_raster=static_dir / "analysis_subgrid.tif" if face_map is not None else None,
    )
    open_count = np.isfinite(sorted_dep).sum(axis=1)
    frames = FrameWriter(out / "frames.nc", grid, rows, cols, tref, manifest["quality"])
    analyst = AnalysisWriter(out, RegionKeys(grid, rows, cols, event.cells.msk, sump_south, open_count, gauges)) \
        if analysis else None
    setup_s = time.perf_counter() - t_setup

    # Per-interval rows go to disk as they are made; the loop keeps only running values, so its memory does not
    # grow with the stream. The rows are read back once after the run for budgets.csv and the timing summary.
    rows_path = out / "intervals.ndjson"
    stream_log = None
    done = 0
    peak_area = 0.0
    t_model = (start - tref).total_seconds()
    if t_model != event.t:
        raise ValueError("the run must start at the model start time (tref) in this version")
    stopped = None
    intervals = (source or rain_source(dataset, codes))(start, end)
    try:
        with rows_path.open("w", encoding="utf-8") as row_log:
            for interval, timing in intervals:
                while should_pause is not None and should_pause() and not (should_stop and should_stop()):
                    if status.get("state") != "paused":
                        status.update(state="paused")
                        write_json(out / "status.json", status)
                    time.sleep(0.5)
                if should_stop is not None and should_stop():
                    stopped = "Stopped by the operator."
                    break
                if interval is None:
                    stopped = "unresolved rainfall (quality code missing) in an interval"
                    break
                s0 = (interval.start - tref).total_seconds()
                started_at = time.time()
                tick = time.perf_counter()
                record = event.step(Interval(s0, s0 + INTERVAL_S, interval.gauge_mm, interval.start.isoformat(),
                                             interval.quality))
                latency = time.perf_counter() - tick
                computed_at = time.time()
                zs = record.zs
                depth = np.maximum(0.0, zs - zmin)
                wet = wet_pixels(sorted_dep, zs)
                fraction = np.where(open_count > 0, wet / np.maximum(open_count, 1), 0.0)
                frames.write(record.t, {"water_surface_elevation_m": zs.astype(np.float32),
                                        "max_local_depth_m": depth.astype(np.float32),
                                        "flooded_open_fraction": fraction.astype(np.float32)})
                area = float((fraction[land] * open_count[land]).sum() * (grid.dx / SUBGRID_PIXELS) ** 2)
                peak_area = max(peak_area, area)
                ready = time.perf_counter() - tick
                analysis_s = None
                summary = None
                regional_wet = None
                if analyst is not None:
                    t_analysis = time.perf_counter()
                    keys = analyst.analysis.keys
                    stats = regional_stats(keys, zs, wet, sorted_dep, interval.gauge_mm)
                    summary, _ = analyst.add(stats, time=interval.end.isoformat(), index=frames.n - 1,
                                             spinup=interval.end <= event_start)
                    regional_wet = (keys.cells, stats["wet"])
                    analysis_s = time.perf_counter() - t_analysis
                row = {"end_kst": interval.end.isoformat(), "t_s": record.t, **record.budget,
                       "flooded_area_m2": area, "latency_s": latency, "engine_s": record.engine_s,
                       "grid_map_s": record.grid_map_s, "frame_ready_s": ready}
                row_log.write(json.dumps(row) + "\n")
                row_log.flush()
                t_publish = time.perf_counter()
                if on_frame is not None:
                    on_frame(interval, event_start, tref, end, rows, cols, zs, area, record.forcing, index, weight,
                             wet=wet, floor=sorted_dep[:, 0], summary=summary, regional_wet=regional_wet)
                publish_s = time.perf_counter() - t_publish
                done += 1
                if timing is not None:
                    if stream_log is None:
                        stream_log = (out / "stream.ndjson").open("w", encoding="utf-8")
                    stream_log.write(json.dumps({
                        **timing, "interval_end": interval.end.isoformat(), "compute_started_at": started_at,
                        "computed_at": computed_at, "physics_s": latency, "engine_s": record.engine_s,
                        "grid_map_s": record.grid_map_s, "frame_s": ready - latency,
                        "analysis_s": analysis_s, "display_s": publish_s, "published_at": time.time(),
                        "parent_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}) + "\n")
                    stream_log.flush()
                status.update(state="running", done=done, current=interval.end.isoformat())
                write_json(out / "status.json", status)
                if stop_after is not None and done >= stop_after and interval.end < end:
                    stopped = "Interval limit reached."
                    break
        worker_peak_kb = vm_hwm_kb(event.worker._process.pid)
    finally:
        try:
            intervals.close() if hasattr(intervals, "close") else None
            event.close()
        finally:
            frames.close()
            if analyst is not None:
                analyst.close()
            if stream_log is not None:
                stream_log.close()
    with rows_path.open(encoding="utf-8") as row_log:
        budget_rows = [json.loads(line) for line in row_log]
    latencies = [row["latency_s"] for row in budget_rows]
    ready = [row["frame_ready_s"] for row in budget_rows]
    frames_n = frames.n
    t_native = time.perf_counter()
    native = read_native_map(work)
    import netCDF4

    if face_map is None:
        with netCDF4.Dataset(out / "frames.nc", "a") as reopened:
            frames.add_native(reopened, native, mask_south)
    native_s = time.perf_counter() - t_native

    volume_mask, volume_sumps = mask_south, sump_south
    if face_map is not None and "subgrid_volume" in native:
        volume_mask, volume_sumps = face_map.native_volume_masks(work / "sfincs_map.nc", sump_south)

    def volumes(selection):
        if "subgrid_volume" not in native:
            return None
        return [float(np.nansum(native["subgrid_volume"][k][selection])) for k in range(len(native["time_s"]))]

    sump_vol = volumes(volume_sumps) if volume_sumps.any() else None
    vol = volumes(volume_mask == MSK_ACTIVE)
    boundary = boundary_budget(work, manifest, budget_rows)
    edge_vol = volumes(volume_mask == MSK_OUTFLOW)
    if boundary is not None:
        for k, (row, extra) in enumerate(zip(budget_rows, boundary)):
            row.update(extra)
            if edge_vol is not None and k + 1 < len(edge_vol) and extra.get("edge_inflow_m3") is not None:
                row["edge_outflow_m3"] = extra["edge_inflow_m3"] - (edge_vol[k + 1] - edge_vol[k])
    with open(out / "budgets.csv", "w", newline="") as handle:
        fields = list(dict.fromkeys(k for row in budget_rows for k in row)) + [
            "land_volume_m3", "land_volume_change_m3", "unresolved_residual_m3", "sump_volume_m3"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for k, row in enumerate(budget_rows):
            if vol is not None and k + 1 < len(vol):
                dv = vol[k + 1] - vol[k]
                residual = row["qext_m3"] - dv
                if row.get("river_exchange_m3") is not None and row.get("edge_inflow_m3") is not None:
                    residual -= row["river_exchange_m3"] + row["edge_inflow_m3"]  # measured boundary fluxes
                row.update(land_volume_m3=vol[k + 1], land_volume_change_m3=dv, unresolved_residual_m3=residual)
            if sump_vol is not None and k + 1 < len(sump_vol):
                row["sump_volume_m3"] = sump_vol[k + 1]
            writer.writerow(row)

    lat = np.array(latencies) if latencies else np.zeros(1)
    spin_s = (event_start - tref).total_seconds()
    spin_rows = [row for row in budget_rows if row["t_s"] <= spin_s + 1e-6]

    def spin_total(key):
        values = [row.get(key) for row in spin_rows]
        return float(sum(v for v in values if v is not None)) if spin_rows and any(v is not None for v in values) else None

    spinup_budget = {
        "initial_active_volume_m3": vol[0] if vol else None,
        "active_volume_at_event_start_m3": spin_rows[-1].get("land_volume_m3") if spin_rows else None,
        "net_runoff_m3": spin_total("qext_m3"), "river_exchange_m3": spin_total("river_exchange_m3"),
        "edge_outflow_m3": spin_total("edge_outflow_m3"),
        "definition": "active cells (msk=1) include the river receiver cells, so the initial volume holds the river "
                      "water set from the observed level; river_exchange > 0 is water leaving the city into the stage band",
    }
    run_manifest = {
        "run_id": run_id, "model_version": MODEL_VERSION, "engine": ENGINE,
        "static_model": str(static_dir), "spatial_hash": manifest.get("spatial_hash"),
        "quality": manifest["quality"], "modes": {
            "river": manifest["quality"]["river"], "surface": manifest["quality"]["landcover"],
            "terrain": manifest["quality"]["terrain"], "drainage": manifest["quality"]["drainage"]},
        "time_zone": "KST", "tref": str(tref), "start": str(start), "event_start": str(event_start), "end": str(end),
        "window": window or "manifest_event",
        "spinup_s": spin_s, "spinup_note": spinup_note, "spinup_budget": spinup_budget,
        "display": on_frame is not None, "intervals_completed": frames_n, "stopped": stopped,
        "threads": int(threads or os.getenv("ANTIFLOOD_SFINCS_THREADS", 8)),
        "flood_threshold_m": FLOOD_THRESHOLD_M,
        "timing_s": {"setup": setup_s, "physics_total": float(lat.sum()), "interval_p95": float(np.percentile(lat, 95)),
                     "engine_total": sum(row["engine_s"] for row in budget_rows),
                     "grid_map_total": sum(row["grid_map_s"] for row in budget_rows),
                     "interval_max": float(lat.max()),
                     "frame_ready_p95": float(np.percentile(ready, 95)) if ready else None,
                     "frame_ready_max": float(max(ready)) if ready else None, "native_postprocess": native_s,
                     "definition": "interval = event.step including runoff and XMI; engine = update_until only; "
                                   "frame_ready adds the live "
                                   "frame (flooded fraction, NetCDF write)"},
        "engine_steps": None, "peak_rss_mb": {
            "worker": worker_peak_kb / 1024 if worker_peak_kb else None,
            "parent": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024},
        "budget_definition": ("control volume = active cells (msk=1), river receivers included. qext = net runoff "
                              "after losses and roof transfer. river_exchange = SFINCS cross-section discharge into "
                              "the stage band (city→river > 0), edge_inflow = into open edge cells, edge_outflow = "
                              "edge_inflow - Δ volume of edge cells; both are instantaneous discharges sampled every 10 s and integrated by trapezoid (1 to 11 % off in check 9). "
                              "unresolved_residual = qext - Δ land volume - river_exchange - edge_inflow. "
                              "Virtual sumps are msk=1 cells, so their storage is inside land volume; sump_volume "
                              "reports it alone. flooded_area leaves the sumps out."
                              if boundary is not None else
                              "control volume = active land cells (msk=1). qext = net runoff after losses. "
                              "unresolved_residual = qext - Δ native land volume; it holds the outflow through msk=3 "
                              "edges, which the engine does not report per boundary."),
        "stage": stage_note,
        "peak_flooded_area_m2": peak_area,
        "analysis": "analysis.ndjson, events.ndjson (stream_analysis)" if analysis else None,
        "analysis_cells": len(analyst.analysis.keys.cells) if analyst is not None else None,
        "native_map_variables": sorted(k for k in native if not k.endswith("_units")),
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if "average_dt" in native and native["average_dt"].size:
        avg = float(np.ravel(native["average_dt"])[0])
        run_manifest["engine_steps"] = int(round((frames_n * INTERVAL_S) / avg)) if avg > 0 else None
        run_manifest["engine_average_dt_s"] = avg
    if face_map is not None:
        run_manifest["coarsening"] = manifest["coarsening"]
    native.close()
    write_json(out / "run_manifest.json", run_manifest)
    status.update(state="stopped" if stopped else "completed", done=frames_n)
    write_json(out / "status.json", status)
    return out, run_manifest


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("static_dir")
    parser.add_argument("--run-id")
    parser.add_argument("--threads", type=int)
    parser.add_argument("--window", help="representative period id in EXPERIMENT_WINDOWS.json (default: the "
                                          "event the static model was prepared for)")
    parser.add_argument("--intervals", type=int, help="stop after this many intervals (smoke test)")
    parser.add_argument("--out-root", type=Path, help="directory under which to create the run")
    args = parser.parse_args()
    out, summary = run_event(args.static_dir, run_id=args.run_id, threads=args.threads, window=args.window,
                             stop_after=args.intervals, out_root=args.out_root)
    print(out)
    print(json.dumps({k: summary[k] for k in ("intervals_completed", "stopped", "timing_s", "engine_steps",
                                              "peak_rss_mb", "peak_flooded_area_m2")}, indent=1))
