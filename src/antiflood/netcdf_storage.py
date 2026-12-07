"""Export and read NetCDF4 copies of completed runs."""

import argparse
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkstemp
from threading import Lock

import numpy as np
from rasterio.crs import CRS

from . import history
from .data import ROOT

FILENAME = "simulation.nc"
SCHEMA_VERSION = 1
TIME_UNITS = "microseconds since 1970-01-01 00:00:00 UTC"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
FRAME_STEM = re.compile(r"[0-9]{5}")
# FastAPI reads saved frames from multiple worker threads. netCDF-C is not thread-safe.
NETCDF_LOCK = Lock()


def utc_microseconds(value):
    when = datetime.fromisoformat(value)
    if when.utcoffset() is None:
        raise ValueError("Frame time must include a UTC offset.")
    delta = when - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def metadata(directory, info):
    grid = info["map"]
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": directory.name,
        "mode": info["mode"],
        "input_sha256": info["conditions"]["input_sha256"],
        "grid_crs": grid["grid_crs"],
        "grid_transform": np.asarray(grid["grid_transform"], dtype=np.float64),
    }


def grid_coordinates(attrs, shape):
    a, b, c, d, e, f = attrs["grid_transform"]
    crs = CRS.from_user_input(attrs["grid_crs"])
    if not np.isfinite(attrs["grid_transform"]).all() or b or d or not (a and e):
        raise ValueError("NetCDF4 export requires an axis-aligned grid.")
    if not crs.is_projected or crs.linear_units_factor[1] != 1:
        raise ValueError("NetCDF4 export requires a projected grid in metres.")
    height, width = shape
    return crs, c + a * (np.arange(width) + 0.5), f + e * (np.arange(height) + 0.5)


def validate_header(dataset, attrs, count, shape):
    dataset.set_auto_maskandscale(False)
    if dataset.data_model != "NETCDF4" or dataset.getncattr("complete") != 1:
        raise ValueError("NetCDF4 export is incomplete or has the wrong format.")
    for name, value in attrs.items():
        if not np.array_equal(dataset.getncattr(name), value):
            raise ValueError(f"NetCDF4 metadata differs from the run ({name}).")
    depth = dataset["depth"]
    if (depth.dimensions != ("time", "y", "x") or depth.shape != (count, *shape)
            or depth.dtype != np.dtype("float32") or depth.units != "m"):
        raise ValueError("NetCDF4 depth has an unexpected shape, type or unit.")
    if depth.grid_mapping != "crs":
        raise ValueError("NetCDF4 depth does not identify its grid mapping.")
    mapping = dataset["crs"]
    if mapping.ndim != 0 or CRS.from_wkt(mapping.crs_wkt) != CRS.from_user_input(attrs["grid_crs"]):
        raise ValueError("NetCDF4 grid mapping differs from the run CRS.")
    if (dataset["frame_id"].dimensions != ("time",) or dataset["time"].dimensions != ("time",)
            or dataset["time"].dtype != np.dtype("int64") or dataset["time"].units != TIME_UNITS):
        raise ValueError("NetCDF4 frame coordinates have unexpected dimensions, type or units.")
    if (dataset["valid_mask"].dimensions != ("y", "x") or dataset["valid_mask"].dtype != np.dtype("uint8")
            or dataset["x"].dimensions != ("x",) or dataset["y"].dimensions != ("y",)):
        raise ValueError("NetCDF4 grid coordinates or mask have an unexpected schema.")
    return depth


def read_depth(directory, stem):
    if not FRAME_STEM.fullmatch(stem):
        return None
    info = history.read_metadata(directory)
    if info.get("status") != "completed":
        return None

    from netCDF4 import Dataset

    attrs = metadata(directory, info)
    shape = tuple(info["map"]["grid_shape"])
    count = info["scenario"]["interval_count"]
    index = int(stem)
    if index >= count or history.frame_count(directory) != count:
        raise ValueError("Saved frame count does not match the completed run.")
    frame = history.read_frame(directory, stem)
    with NETCDF_LOCK, Dataset(directory / FILENAME) as dataset:
        depth = validate_header(dataset, attrs, count, shape)
        if dataset["frame_id"][index] != frame["id"] or dataset["time"][index] != utc_microseconds(frame["time"]):
            raise ValueError("NetCDF4 frame ID or time does not match the saved frame.")
        return depth[index]


def require_same_depth(actual, original, shape, name):
    if (actual.shape != shape or original.shape != shape
            or actual.dtype != np.dtype("float32") or original.dtype != np.dtype("float32")
            or actual.tobytes() != original.tobytes()):
        raise ValueError(f"{name} must preserve the original float32 depth bytes and grid shape.")


def write_dataset(path, directory, attrs, frames, valid, maximum, crs, x, y):
    from netCDF4 import Dataset

    with NETCDF_LOCK, Dataset(path, "w", format="NETCDF4") as dataset:
        grid_chunks = tuple(min(256, size) for size in valid.shape)
        compression = {"compression": "zlib", "complevel": 4, "shuffle": True}
        dataset.setncatts(attrs)
        dataset.setncattr("cell_size_m", np.abs(attrs["grid_transform"][[0, 4]]))
        for name, size in zip(("time", "y", "x"), (len(frames), *valid.shape), strict=True):
            dataset.createDimension(name, size)
        for name, values in (("x", x), ("y", y)):
            coordinate = dataset.createVariable(name, "f8", (name,))
            coordinate.standard_name = f"projection_{name}_coordinate"
            coordinate.units = "m"
            coordinate[:] = values
        mapping = dataset.createVariable("crs", "i4")
        mapping.crs_wkt = crs.to_wkt()
        mapping.spatial_ref = mapping.crs_wkt
        mask = dataset.createVariable("valid_mask", "u1", ("y", "x"), chunksizes=grid_chunks, **compression)
        mask.grid_mapping = "crs"
        mask.flag_values = np.array([0, 1], dtype=np.uint8)
        mask.flag_meanings = "invalid valid"
        mask[:] = valid
        times = dataset.createVariable("time", "i8", ("time",))
        times.standard_name = "time"
        times.units = TIME_UNITS
        times.calendar = "proleptic_gregorian"
        ids = dataset.createVariable("frame_id", str, ("time",))
        depth = dataset.createVariable("depth", "f4", ("time", "y", "x"), chunksizes=(1, *grid_chunks), **compression)
        depth.grid_mapping = "crs"
        depth.units = "m"
        for index, (stem, frame_id, time) in enumerate(frames):
            original = history.load_legacy_depth(directory, stem)
            if original.shape != valid.shape or original.dtype != np.dtype("float32"):
                raise ValueError(f"Frame {stem} does not contain float32 depth for the run grid.")
            depth[index] = original
            times[index] = time
            ids[index] = frame_id
        if maximum is not None:
            layer = dataset.createVariable("maximum_depth", "f4", ("y", "x"), chunksizes=grid_chunks, **compression)
            layer.grid_mapping = "crs"
            layer.units = "m"
            layer[:] = maximum
        dataset.setncattr("complete", 1)


def verify_dataset(path, directory, attrs, frames, valid, maximum, crs, x, y):
    from netCDF4 import Dataset

    with NETCDF_LOCK, Dataset(path) as dataset:
        depth = validate_header(dataset, attrs, len(frames), valid.shape)
        if (not np.array_equal(dataset["x"][:], x) or not np.array_equal(dataset["y"][:], y)
                or not np.array_equal(dataset["valid_mask"][:], valid) or dataset["crs"].crs_wkt != crs.to_wkt()):
            raise ValueError("NetCDF4 coordinates, CRS or valid mask differ from the run.")
        for index, (stem, frame_id, time) in enumerate(frames):
            if dataset["frame_id"][index] != frame_id or dataset["time"][index] != time:
                raise ValueError(f"NetCDF4 frame ID or time differs for {stem}.")
            require_same_depth(depth[index], history.load_legacy_depth(directory, stem), valid.shape, stem)
        if maximum is not None:
            require_same_depth(dataset["maximum_depth"][:], maximum, valid.shape, "maximum_depth")


def export_run(directory):
    info = history.read_metadata(directory)
    if info.get("status") != "completed":
        raise ValueError("Only completed runs can be exported.")
    destination = directory / FILENAME
    if destination.exists():
        raise FileExistsError(f"{destination} already exists.")
    frames = []
    previous_time = None
    for index, frame in enumerate(history.list_frames(directory, info=info)):
        stem = f"{index:05d}"
        frame_id = frame["id"]
        timestamp = utc_microseconds(frame["time"])
        if frame_id != f"{directory.name}_{stem}" or (previous_time is not None and timestamp <= previous_time):
            raise ValueError("The saved frame IDs and times must be complete and ordered.")
        frames.append((stem, frame_id, timestamp))
        previous_time = timestamp
    if not frames or len(frames) != info["scenario"]["interval_count"]:
        raise ValueError("The completed run does not have all of its saved frames.")
    valid = np.load(directory / "valid.npy")
    if valid.dtype != np.dtype("bool") or valid.shape != tuple(info["map"]["grid_shape"]):
        raise ValueError("The valid mask does not match the saved grid.")
    maximum = None
    if (directory / "maximum.npz").is_file():
        maximum = history.load_legacy_depth(directory, "maximum")
        if maximum.shape != valid.shape or maximum.dtype != np.dtype("float32"):
            raise ValueError("The saved maximum is not float32 depth for the run grid.")
    attrs = metadata(directory, info)
    crs, x, y = grid_coordinates(attrs, valid.shape)
    descriptor, name = mkstemp(prefix=f".{FILENAME}-", suffix=".tmp", dir=directory)
    os.close(descriptor)
    temporary = Path(name)
    try:
        write_dataset(temporary, directory, attrs, frames, valid, maximum, crs, x, y)
        verify_dataset(temporary, directory, attrs, frames, valid, maximum, crs, x, y)
        # Publish atomically without replacing a file from another export.
        os.link(temporary, destination)
    finally:
        temporary.unlink()
    return destination


def main():
    parser = argparse.ArgumentParser(description="Export a completed AntiFlood run to NetCDF4.")
    parser.add_argument("run_id")
    args = parser.parse_args()
    root = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "frames"
    try:
        directory = history.run_directory(root, args.run_id)
        print(export_run(directory))
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"NetCDF4 export failed: {exc}\n")


if __name__ == "__main__":
    main()
