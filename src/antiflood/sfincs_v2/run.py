"""Run one SFINCS event on a prepared static model and write outputs/runs/<id>/ (§9, §10).

Live frames are written from the XMI water level after every 10-minute interval. After the run, native map
variables (subgrid volume, velocity) are added from sfincs_map.nc; nothing is derived where the engine wrote none.
"""

import csv
import json
import os
import resource
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from .. import data as legacy
from . import MODEL_VERSION
from .config import ENGINE, FLOOD_THRESHOLD_M, INTERVAL_S, SUBGRID_PIXELS, repo_root
from .engine import Interval, SfincsEvent, read_native_map
from .model import MSK_ACTIVE, GridSpec
from .rainfall import RainfallPartitioner, SurfaceTable, idw_weights

KST = legacy.KST


def load_static(static_dir):
    static_dir = Path(static_dir)
    manifest = json.loads((static_dir / "manifest.json").read_text())
    mapping = np.load(static_dir / "cell_mapping.npz")
    grid = GridSpec(float(mapping["x0"]), float(mapping["y0"]), int(mapping["nx"]), int(mapping["ny"]), float(mapping["dx"]))
    return manifest, grid, mapping["mask_south"]


def sorted_subpixels(model_dir, grid, rows, cols, open_pixels=None):
    """(n, 144) ascending detail elevations of each engine cell; excluded pixels (buildings, water) are +inf."""
    import rasterio

    s = SUBGRID_PIXELS
    with rasterio.open(Path(model_dir) / "subgrid/dep_subgrid_lev0.tif") as src:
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
    blocks = dep.reshape(grid.ny, s, grid.nx, s).swapaxes(1, 2)
    cell = blocks[rows, cols].reshape(len(rows), s * s).astype(np.float32)
    if open_pixels is not None:
        cell = np.where(open_pixels, cell, np.inf)
    cell = np.where(np.isfinite(cell) & (cell > -9000), cell, np.inf)
    return np.sort(cell, axis=1)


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

    def add_native(self, native, msk_south):
        for name, out, units in (("subgrid_volume", "water_volume_m3", native.get("subgrid_volume_units")),
                                 ("u", "velocity_u_ms", native.get("u_units")), ("v", "velocity_v_ms", native.get("v_units"))):
            if name not in native:
                continue
            v = self.nc.createVariable(out, "f4", ("time", "y", "x"), zlib=True, complevel=1, fill_value=np.float32(np.nan))
            v.units = units or "unknown"
            v.long_name = f"native SFINCS map variable '{name}'"
            count = min(self.n, len(native["time_s"]) - 1)
            for k in range(count):  # native index 0 is t = 0; frame k is the end of interval k
                v[k] = np.where(msk_south > 0, native[name][k + 1], np.nan).astype(np.float32)
        if "subgrid_volume" in native:
            eq = self.nc.createVariable("equivalent_depth_m", "f4", ("time", "y", "x"), zlib=True, complevel=1,
                                        fill_value=np.float32(np.nan))
            eq.units, eq.long_name = "m", "native subgrid volume / 900 m2 (for comparison with WCA2D)"
            for k in range(min(self.n, len(native["time_s"]) - 1)):
                eq[k] = np.where(msk_south > 0, native["subgrid_volume"][k + 1] / 900.0, np.nan).astype(np.float32)

    def close(self):
        self.nc.close()


def event_window(window_id):
    """(start, end) of a representative period in EXPERIMENT_WINDOWS.json, the windows the WCA2D runs used."""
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


def run_event(static_dir, *, run_id=None, window=None, threads=None, out_root=None, stop_after=None):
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
    start = tref
    run_id = run_id or f"sfincs-{datetime.now(KST):%Y%m%d-%H%M%S}"
    out = Path(out_root or repo_root() / "outputs/runs") / run_id
    out.mkdir(parents=True, exist_ok=True)
    work = out / "model"
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(static_dir / "model", work, ignore=shutil.ignore_patterns("sfincs_map.nc", "sfincs_his.nc", "*.log"))
    set_model_times(work, tref, end, (end - event_start).total_seconds())
    (out / "forcing.ndjson").unlink(missing_ok=True)

    status = {"run_id": run_id, "state": "starting", "model_version": MODEL_VERSION}
    write_json = lambda path, obj: Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str))  # noqa: E731
    write_json(out / "status.json", status)

    gauges = legacy.read_gauge_points(dataset)
    t_setup = time.perf_counter()
    event = SfincsEvent(work, grid, mask_south, None, threads=threads, log_path=out / "forcing.ndjson")
    info = event.worker.info
    index, weight = idw_weights(info["x"], info["y"], [g[1] for g in gauges], [g[2] for g in gauges])
    event.partitioner = RainfallPartitioner(SurfaceTable.uniform(len(info["x"]), grid.dx * grid.dx, "unknown"), index, weight)
    rows, cols = event.cells.rows, event.cells.cols
    land = event.cells.land
    sorted_dep = sorted_subpixels(work, grid, rows, cols)
    zmin = info["zmin"]
    frames = FrameWriter(out / "frames.nc", grid, rows, cols, tref, manifest["quality"])
    setup_s = time.perf_counter() - t_setup

    budget_rows = []
    latencies = []
    ready = []
    t_model = (start - tref).total_seconds()
    if t_model != event.t:
        raise ValueError("the run must start at the model start time (tref) in this version")
    stopped = None
    flood_area = []
    try:
        for interval in legacy.iter_rain_intervals(dataset, codes, start, end, allow_gaps=True):
            if stop_after is not None and len(latencies) >= stop_after:
                break
            if interval is None:
                stopped = "unresolved rainfall (quality code missing) in an interval; stopped as in the WCA2D policy"
                break
            s0 = (interval.start - tref).total_seconds()
            tick = time.perf_counter()
            record = event.step(Interval(s0, s0 + INTERVAL_S, interval.gauge_mm, interval.start.isoformat(),
                                         interval.quality))
            latencies.append(time.perf_counter() - tick)
            zs = record.zs
            depth = np.maximum(0.0, zs - zmin)
            fraction, open_count = flooded_fraction(sorted_dep, zs)
            frames.write(record.t, {"water_surface_elevation_m": zs.astype(np.float32),
                                    "max_local_depth_m": depth.astype(np.float32),
                                    "flooded_open_fraction": fraction.astype(np.float32)})
            area = float((fraction[land] * open_count[land]).sum() * (grid.dx / SUBGRID_PIXELS) ** 2)
            flood_area.append(area)
            ready.append(time.perf_counter() - tick)
            budget_rows.append({"end_kst": interval.end.isoformat(), "t_s": record.t, **record.budget,
                                "flooded_area_m2": area, "latency_s": latencies[-1], "frame_ready_s": ready[-1]})
            status.update(state="running", done=len(latencies), current=interval.end.isoformat())
            write_json(out / "status.json", status)
        worker_peak_kb = vm_hwm_kb(event.worker._process.pid)
    finally:
        event.close()
        frames_n = frames.n
    t_native = time.perf_counter()
    native = read_native_map(work)
    frames.add_native(native, mask_south)
    frames.close()
    native_s = time.perf_counter() - t_native

    land_south = mask_south == MSK_ACTIVE
    vol = [float(np.nansum(native["subgrid_volume"][k][land_south])) for k in range(len(native["time_s"]))] \
        if "subgrid_volume" in native else None
    with open(out / "budgets.csv", "w", newline="") as handle:
        fields = list(budget_rows[0]) + ["land_volume_m3", "land_volume_change_m3", "unresolved_residual_m3"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for k, row in enumerate(budget_rows):
            if vol is not None and k + 1 < len(vol):
                dv = vol[k + 1] - vol[k]
                row.update(land_volume_m3=vol[k + 1], land_volume_change_m3=dv,
                           unresolved_residual_m3=row["qext_m3"] - dv)
            writer.writerow(row)

    lat = np.array(latencies) if latencies else np.zeros(1)
    run_manifest = {
        "run_id": run_id, "model_version": MODEL_VERSION, "engine": ENGINE,
        "static_model": str(static_dir), "spatial_hash": manifest.get("spatial_hash"),
        "quality": manifest["quality"], "modes": {
            "river": manifest["quality"]["river"], "surface": manifest["quality"]["landcover"],
            "terrain": manifest["quality"]["terrain"], "drainage": manifest["quality"]["drainage"]},
        "time_zone": "KST", "tref": str(tref), "start": str(start), "event_start": str(event_start), "end": str(end),
        "window": window or "manifest_event",
        "spinup_s": (event_start - tref).total_seconds(), "spinup_note": spinup_note,
        "intervals_completed": frames_n, "stopped": stopped, "threads": int(threads or os.getenv("ANTIFLOOD_SFINCS_THREADS", 8)),
        "flood_threshold_m": FLOOD_THRESHOLD_M,
        "timing_s": {"setup": setup_s, "physics_total": float(lat.sum()), "interval_p95": float(np.percentile(lat, 95)),
                     "interval_max": float(lat.max()),
                     "frame_ready_p95": float(np.percentile(ready, 95)) if ready else None,
                     "frame_ready_max": float(max(ready)) if ready else None, "native_postprocess": native_s,
                     "definition": "interval = XMI update_until of one 10-minute input; frame_ready adds the live "
                                   "frame (flooded fraction, NetCDF write)"},
        "engine_steps": None, "peak_rss_mb": {
            "worker": worker_peak_kb / 1024 if worker_peak_kb else None,
            "parent": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024},
        "budget_definition": "control volume = active land cells (msk=1). qext = net runoff after losses. "
                             "unresolved_residual = qext - Δ native land volume; it holds the outflow through msk=3 "
                             "edges, which the engine does not report per boundary (no diagnostic extension yet).",
        "peak_flooded_area_m2": max(flood_area) if flood_area else 0.0,
        "native_map_variables": sorted(k for k in native if not k.endswith("_units")),
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if "average_dt" in native and native["average_dt"].size:
        avg = float(np.ravel(native["average_dt"])[0])
        run_manifest["engine_steps"] = int(round((frames_n * INTERVAL_S) / avg)) if avg > 0 else None
        run_manifest["engine_average_dt_s"] = avg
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
    args = parser.parse_args()
    out, summary = run_event(args.static_dir, run_id=args.run_id, threads=args.threads, window=args.window,
                             stop_after=args.intervals)
    print(out)
    print(json.dumps({k: summary[k] for k in ("intervals_completed", "stopped", "timing_s", "engine_steps",
                                              "peak_rss_mb", "peak_flooded_area_m2")}, indent=1))
