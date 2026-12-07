'''Publish committed frame records after an input interval finishes.'''

from pathlib import Path
from time import perf_counter

import numpy as np
from rasterio.warp import transform

from . import history
from .data import SEOUL_CRS, utc

CALCULATION = {
    "reference": "full_grid",
    "fair": "full_block_grid",
    "optimized": "zero_flow_block_skipping",
}


def gauge_list(gauges):
    lons, lats = transform(SEOUL_CRS, "EPSG:4326", [g[1] for g in gauges], [g[2] for g in gauges])
    return [
        {"id": code, "name": name, "lon": round(lon, 6), "lat": round(lat, 6)}
        for (code, _, _, name), lon, lat in zip(gauges, lons, lats)
    ]


def publish_frame(directory: Path, valid, session, index, latency, calculation, elapsed, extra_fields=None):
    """Write one completed interval as {stem}.npz and {stem}.json; returns (frame, storage seconds)."""
    water, error = session.verify()
    stem = f"{index:05d}"
    frame_id = f"{directory.name}_{stem}"
    frame = {
        "id": frame_id,
        "mode": session.mode,
        "calculation": CALCULATION[session.mode],
        "last_step_seconds": session.last_step_seconds,
        "time": utc(session.time),
        "rain_observed_at": utc(session.interval.observed_at),
        "rain_interval_mm": session.interval.gauge_mm.tolist(),
        "rain_quality": list(session.interval.quality),
        "rain_max_mm": float(session.interval.gauge_mm.max()),
        "max_depth_m": float(session.depth.max()),
        **session.metrics(),
        "worker_count": session.worker_count,
        "rain_m3": float(session.rain_m3),
        "drain_m3": float(session.drain_m3),
        "boundary_outflow_m3": float(session.boundary_outflow_m3),
        "water_m3": water,
        "mass_error_m3": error,
        "calculation_seconds": calculation,
        "update_latency_seconds": latency,
        "elapsed_seconds": elapsed,
        "frame_source": "computed",
        "sliding_mm": session.history.hour_mm.tolist(),
        "decaying_mm": session.history.decay_mm.tolist(),
        **(extra_fields or {}),
    }
    depth = session.depth.reshape(valid.shape).astype(np.float32)
    # Block state of the last physical step of this interval, the one ending at frame["time"].
    extra = {"block_state": session.blocks.state.copy()} if session.mode == "optimized" else {}
    started = perf_counter()
    np.savez_compressed(directory / f"{stem}.npz", depth=depth, **extra)
    history.write_json(directory / f"{stem}.json", frame)
    return frame, perf_counter() - started
