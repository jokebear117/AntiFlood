"""Read immutable run metadata and frames independently of the live simulation."""

import json
import logging
import os
import re
from uuid import uuid4

import numpy as np
from rasterio import Affine
from rasterio.warp import transform

RUN_ID = re.compile(r"[0-9a-f]{32}")
LOG = logging.getLogger(__name__)


def write_json(path, data):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    pending.replace(path)


def load_depth(directory, stem):
    from .netcdf_storage import FILENAME, read_depth

    if (directory / FILENAME).is_file():
        try:
            depth = read_depth(directory, stem)
            if depth is not None:
                return depth
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            LOG.warning("Reading NPZ/NPY for run %s, frame %s because NetCDF4 failed: %s", directory.name, stem, exc)
    return load_legacy_depth(directory, stem)


def load_legacy_depth(directory, stem):
    compressed = directory / f"{stem}.npz"
    if compressed.is_file():
        with np.load(compressed) as arrays:
            return arrays["depth"]
    return np.load(directory / f"{stem}.npy", mmap_mode="r")


def run_directory(root, run_id):
    if not RUN_ID.fullmatch(run_id):
        raise FileNotFoundError("실행 ID가 올바르지 않습니다.")
    directory = root / run_id
    if not (directory / "run.json").is_file():
        raise FileNotFoundError("저장된 실행을 찾을 수 없습니다.")
    return directory


def read_metadata(directory):
    return json.loads((directory / "run.json").read_text(encoding="utf8"))


def frame_comparisons(directory, info):
    comparison = directory / "comparison.json"
    if info.get("reference_id") and comparison.is_file():
        return json.loads(comparison.read_text(encoding="utf8"))
    return {}


def read_frame(directory, stem, comparisons=None):
    frame = json.loads((directory / f"{stem}.json").read_text(encoding="utf8"))
    frame.pop("active_tiles", None)
    frame.update((comparisons or {}).get(stem, {}))
    return frame


def list_frames(directory, *, offset=0, info=None):
    comparisons = frame_comparisons(directory, info if info is not None else read_metadata(directory))
    paths = [path for path in sorted(directory.glob("[0-9][0-9][0-9][0-9][0-9].json"))
             if path.with_suffix(".npz").is_file() or (
                 path.with_suffix(".npy").is_file() and path.with_suffix(".png").is_file()
             )]
    return [read_frame(directory, path.stem, comparisons) for path in paths[offset:]]


def read_run(root, run_id):
    directory = run_directory(root, run_id)
    info = read_metadata(directory)
    return info, list_frames(directory, info=info)


def frame_count(directory):
    names = {entry.name for entry in os.scandir(directory)}
    return sum(1 for name in names if re.fullmatch(r"[0-9]{5}\.json", name) and (
        name[:5] + ".npz" in names or (name[:5] + ".npy" in names and name[:5] + ".png" in names)))


def saved_point(directory, stem, longitude, latitude):
    info = read_metadata(directory)
    meta = info["map"]
    affine = Affine(*meta["grid_transform"])
    x, y = transform("EPSG:4326", meta["grid_crs"], [longitude], [latitude])
    col, row = (~affine) * (x[0], y[0])
    row, col = int(np.floor(row)), int(np.floor(col))
    valid_path = directory / "valid.npy"
    if not valid_path.exists():
        raise ValueError("이전 형식의 결과에 영역 마스크가 없습니다. 설정을 재사용해 다시 계산해 주세요.")
    valid = np.load(valid_path, mmap_mode="r")
    if not (0 <= row < valid.shape[0] and 0 <= col < valid.shape[1] and valid[row, col]):
        return None
    from . import regions

    inside_seoul = regions.city_index(tuple(meta["grid_transform"]), valid.shape, meta.get("grid_crs", "EPSG:5181"))
    depth = load_depth(directory, stem)
    frame = read_frame(directory, stem, frame_comparisons(directory, info))
    center_x, center_y = affine * (col + .5, row + .5)
    tile_id = f"{int(np.floor(center_x/100))}_{int(np.floor(center_y/100))}"
    rain = []
    mapping = directory / "gauge_map.npy"
    gauge_indices = [int(np.load(mapping, mmap_mode="r")[row, col])] if mapping.is_file() else []
    detail = {"calculation": frame.get("calculation"), "last_step_seconds": frame.get("last_step_seconds")}
    # Cells of the same 100 m display tile lie within four cells of the selected one.
    window = np.s_[max(0, row-4):row+5, max(0, col-4):col+5]
    rows, cols = np.mgrid[window]
    xs = affine.c + affine.a * (cols + .5) + affine.b * (rows + .5)
    ys = affine.f + affine.d * (cols + .5) + affine.e * (rows + .5)
    members = (np.floor(xs/100) == np.floor(center_x/100)) & (np.floor(ys/100) == np.floor(center_y/100))
    members &= valid[window]
    detail["max_tile_depth_m"] = float(depth[window][members].max())
    block_path = directory / "block_map.npy"
    if block_path.is_file():
        block = int(np.load(block_path, mmap_mode="r")[row, col])
        with np.load(directory / f"{stem}.npz") as arrays:
            if "block_state" in arrays:
                detail.update(block_id=block, block_state=("skipped", "receiver", "active")[int(arrays["block_state"][block])])
    ref_id = info.get("reference_id")
    if ref_id and frame.get("reference_frame_id") == f"{ref_id}_{stem}":
        ref = float(load_depth(directory.parent / ref_id, stem)[row, col])
        detail.update(reference_depth_m=ref, difference_m=float(depth[row, col]) - ref)
    for name in ("rain_interval_mm", "sliding_mm", "decaying_mm"):
        if name in frame and gauge_indices:
            detail[name] = max(frame[name][i] for i in gauge_indices)
    detail["gauge_indices"] = gauge_indices
    drainage = directory / "drainage.npz"
    if drainage.is_file():
        with np.load(drainage) as arrays:
            detail.update(drain_mm_h=float(arrays["rate"][row, col]),
                          drain_source=("assumed", "sewer", "pump")[int(arrays["source"][row, col])])
    for i in gauge_indices:
        gauge = info["gauges"][i]
        rain.append({"station_id":gauge["id"], "name":gauge["name"], "mm":frame["rain_interval_mm"][i]})
    return {
        "tile_id": tile_id, "depth_m": float(depth[row, col]), "time": frame["time"],
        "spatial_scope": "seoul" if inside_seoul[row, col] else "buffer", "grid_cell": [row, col],
        "rain": rain, **detail,
    }


def analysis_root(frame_root):
    return frame_root.parent / "analyses"


def save_analysis(frame_root, record):
    directory = analysis_root(frame_root)
    directory.mkdir(parents=True, exist_ok=True)
    analysis_id = uuid4().hex
    write_json(directory / f"{analysis_id}.json", {**record, "id": analysis_id})
    return analysis_id


def analysis_path(frame_root, analysis_id):
    if not RUN_ID.fullmatch(analysis_id):
        raise FileNotFoundError("분석 기록 ID가 올바르지 않습니다.")
    path = analysis_root(frame_root) / f"{analysis_id}.json"
    if not path.is_file():
        raise FileNotFoundError("저장된 분석 기록을 찾을 수 없습니다.")
    return path


def read_analysis(frame_root, analysis_id):
    return json.loads(analysis_path(frame_root, analysis_id).read_text(encoding="utf-8"))


def list_analyses(frame_root):
    items = []
    for path in sorted(analysis_root(frame_root).glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        items.append({key: record.get(key) for key in ("id", "goal", "created_at", "run_id", "run_label", "frame", "region")}
                     | {"run_available": (frame_root / str(record.get("run_id")) / "run.json").is_file()})
    return items


def delete_analysis(frame_root, analysis_id):
    analysis_path(frame_root, analysis_id).unlink()
