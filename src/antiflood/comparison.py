"""Match completed runs and compare their numerical depth arrays."""

from hashlib import sha256
import json
import os
import platform
from pathlib import Path
from contextlib import closing

import numpy as np

from .data import CELL_M, utc
from .stream import DECAY_FACTOR, WINDOW_INTERVALS

FLOOD_THRESHOLD_M = 0.05


def run_conditions(grid, gauge_map, scenario, threads, engine):
    digest = sha256()
    for array in (grid.valid, grid.elevation, grid.boundary_elevation, grid.drain, gauge_map):
        digest.update(memoryview(np.ascontiguousarray(array)).cast("B"))
    with closing(scenario.iter_intervals()) as intervals:
        for interval in intervals:
            digest.update(utc(interval.start).encode())
            digest.update(utc(interval.end).encode())
            digest.update(memoryview(interval.gauge_mm).cast("B"))
            del interval
    environment = {
        "host": platform.node(),
        "os": platform.platform(),
        "cpu": platform.processor(),
        "logical_cpus": os.cpu_count(),
        "engine_sha256": sha256(Path(engine.library._name).read_bytes()).hexdigest(),
    }
    return {
        "input_sha256": digest.hexdigest(),
        "bounds": list(grid.wgs_bounds),
        "grid_transform": list(grid.affine)[:6],
        "grid_shape": list(grid.valid.shape),
        "scenario": scenario.summary(),
        "boundary": grid.boundary_mode,
        "initial_depth_m": 0,
        "cell_m": CELL_M,
        "manning": 0.04,
        "max_step_seconds": 15,
        "threads": threads,
        "rain_history": {"decay_factor": DECAY_FACTOR, "window_intervals": WINDOW_INTERVALS},
        "environment": environment,
    }


def reusable_reference(root, conditions):
    for path in sorted(root.glob("*/run.json"), reverse=True):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (info.get("mode"), info.get("status"), info.get("conditions")) != ("reference", "completed", conditions):
            continue
        count = conditions["scenario"]["interval_count"]
        if all(
            (path.parent / f"{i:05d}.json").is_file() and (path.parent / f"{i:05d}.npz").is_file()
            for i in range(count)
        ) and (path.parent / "maximum.npz").is_file():
            return path.parent
    return None


def accuracy(reference, optimized, valid):
    ref = reference[valid]
    opt = optimized[valid]
    squared = np.square(opt - ref, dtype=np.float64)
    ref_flood = ref >= FLOOD_THRESHOLD_M
    opt_flood = opt >= FLOOD_THRESHOLD_M
    union = ref_flood | opt_flood
    return {
        "threshold_m": FLOOD_THRESHOLD_M,
        "rmse_m": float(np.sqrt(squared.mean())),
        "max_abs_m": float(np.sqrt(squared.max())),
        "flood_rmse_m": float(np.sqrt(squared[union].mean())) if union.any() else None,
        "iou": float((ref_flood & opt_flood).sum() / union.sum()) if union.any() else None,
    }


def bitwise_equal(a, b):
    """Same shape, dtype and byte order, and the same bytes; NaN payloads and -0.0 are not equal to 0.0 here."""
    if a.shape != b.shape or a.dtype != b.dtype:
        return False
    a, b = np.ascontiguousarray(a), np.ascontiguousarray(b)
    if a.dtype.byteorder != b.dtype.byteorder:
        return False
    return a.tobytes() == b.tobytes()


def verify_runs(reference_dir, optimized_dir):
    """Compare two stored runs frame by frame and their event maxima.

    Numerical equality (every difference is exactly 0 on valid cells, no NaN) and bitwise equality (identical bytes of
    the stored float32 arrays over the whole grid) are recorded separately. Missing frames, a frame count other than
    the scenario's, different stored times or valid masks make the whole verification fail instead of being skipped.
    IoU is undefined (None) where neither run floods; such frames are counted and left out of the IoU aggregates.
    """
    reference_dir, optimized_dir = Path(reference_dir), Path(optimized_dir)
    valid_r = np.load(reference_dir / "valid.npy")
    valid_o = np.load(optimized_dir / "valid.npy")
    problems = []
    if not bitwise_equal(valid_r, valid_o):
        problems.append("유효 격자 마스크가 다름")
    stems_r = sorted(p.stem for p in reference_dir.glob("[0-9]*.npz"))
    stems_o = sorted(p.stem for p in optimized_dir.glob("[0-9]*.npz"))
    expected = json.loads((reference_dir / "run.json").read_text(encoding="utf-8"))["scenario"].get("interval_count")
    if stems_r != stems_o:
        problems.append(f"프레임 목록이 다름 (Reference {len(stems_r)}, Optimized {len(stems_o)})")
    if expected is not None and len(stems_r) != expected:
        problems.append(f"Reference 프레임 수 {len(stems_r)}가 시나리오 구간 수 {expected}와 다름")
    frames = []
    for stem in sorted(set(stems_r) & set(stems_o)):
        time_r = json.loads((reference_dir / f"{stem}.json").read_text(encoding="utf-8"))["time"]
        time_o = json.loads((optimized_dir / f"{stem}.json").read_text(encoding="utf-8"))["time"]
        with np.load(reference_dir / f"{stem}.npz") as a, np.load(optimized_dir / f"{stem}.npz") as b:
            r, o = a["depth"], b["depth"]
        if time_r != time_o:
            problems.append(f"프레임 {stem}의 시각이 다름")
        frames.append({"frame": stem, "time": time_r, "dtype": str(r.dtype), "same_time": time_r == time_o,
                       "bitwise_equal": bitwise_equal(r, o),
                       "numerically_equal": r.shape == o.shape and bool(np.all(r[valid_r] == o[valid_r]))
                       and bool(np.isfinite(r[valid_r]).all()),
                       **accuracy(r, o, valid_r)})
    maxima = {}
    paths = (reference_dir / "maximum.npz", optimized_dir / "maximum.npz")
    if all(p.is_file() for p in paths):
        with np.load(paths[0]) as a, np.load(paths[1]) as b:
            r, o = a["depth"], b["depth"]
        maxima = {"bitwise_equal": bitwise_equal(r, o),
                  "numerically_equal": r.shape == o.shape and bool(np.all(r[valid_r] == o[valid_r])), **accuracy(r, o, valid_r)}
    else:
        problems.append("사건 최대 수심 배열이 없음")
    defined = [f["iou"] for f in frames if f["iou"] is not None]
    complete = not problems and bool(frames)
    return {
        "frames_expected": expected, "frames_compared": len(frames), "complete": complete, "problems": problems,
        "dtype": frames[0]["dtype"] if frames else None, "flood_threshold_m": FLOOD_THRESHOLD_M,
        "numerically_equal": complete and all(f["numerically_equal"] for f in frames) and maxima.get("numerically_equal", False),
        "bitwise_equal": complete and all(f["bitwise_equal"] for f in frames) and maxima.get("bitwise_equal", False),
        "frames_bitwise_equal": sum(f["bitwise_equal"] for f in frames),
        "max_rmse_m": max((f["rmse_m"] for f in frames), default=None),
        "max_abs_diff_m": max((f["max_abs_m"] for f in frames), default=None),
        "min_iou": min(defined, default=None), "mean_iou": float(np.mean(defined)) if defined else None,
        "iou_undefined_frames": len(frames) - len(defined),
        "event_maximum": maxima,
    }


def performance(reference, optimized):
    ref_seconds = reference["calculation_seconds"]
    opt_seconds = optimized["calculation_seconds"]
    ref_cells = reference["cumulative_cell_updates"]
    opt_cells = optimized["cumulative_cell_updates"]
    return {
        "speedup": ref_seconds / opt_seconds if opt_seconds else None,
        "time_reduction": 1 - opt_seconds / ref_seconds if ref_seconds else None,
        "cell_reduction": 1 - opt_cells / ref_cells if ref_cells else None,
        "flux_reduction": reduction(reference.get("cumulative_flux_updates"), optimized.get("cumulative_flux_updates")),
    }


def reduction(reference, optimized):
    return 1 - optimized / reference if reference and optimized is not None else None
