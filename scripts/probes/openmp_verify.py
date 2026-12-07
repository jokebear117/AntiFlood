"""Independently check the OpenMP study engines against Original Reference at one thread."""

import argparse
import ctypes
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
from types import SimpleNamespace

import numpy as np

from antiflood.simulation import CELL_M, NativeEngine, SimulationSession
from antiflood.tiles import TileGrid


SCHEDULES = {"static": 1, "dynamic": 2, "guided": 3}
MODES = ("fair", "optimized")


def scenarios():
    fixtures = runpy.run_path(str(Path(__file__).resolve().parents[1] / "check-blocks.py"))
    grid = fixtures["sloped_grid"]((40, 70))
    gauges = np.zeros(grid.valid.shape, dtype=np.int32)
    gauges[:, :16] = 1
    yield "cross_block_residual", grid, gauges, None, 600, (
        (0, 0), (0, 30), (0, 30), (0, 0), (0, 0), (0, 0), (0, 0), (30, 30),
    )

    grid = fixtures["sloped_grid"](grid.valid.shape)
    initial = np.zeros(grid.valid.size)
    near_threshold = [np.nextafter(0.001, 0), 0.001, np.nextafter(0.001, 1)]
    boundary_cells = np.flatnonzero(grid.valid[:, 15]) * grid.valid.shape[1] + 15
    initial[boundary_cells] = np.resize(near_threshold, boundary_cells.size)
    grid.drain[boundary_cells] = 0
    initial[23 * grid.valid.shape[1] + 31] = 0.4
    initial[16 * grid.valid.shape[1] + 69] = 0.09
    yield "threshold_stale_flux", grid, gauges, initial, 73, ((0, 0), (0, 3), (0, 0))


def check_profile(session, totals):
    columns = totals.sum(axis=0)
    assigned, executed, outflow_cells, wet_cells, flux_assigned, flux_cells, *_ = columns
    assert assigned == flux_assigned == session.blocks.count * session.steps
    assert executed == session.active_block_steps
    assert outflow_cells == session.outflow_calls
    assert flux_cells == session.flux_updates
    assert 0 <= wet_cells <= outflow_cells
    assert np.isfinite(totals).all() and (totals >= 0).all()


def trajectory(engine, mode, threads, case, attach_profile):
    name, grid, gauges, initial, interval_seconds, rainfall = case
    start = datetime(2022, 8, 8, tzinfo=timezone.utc)
    session = SimulationSession(grid, TileGrid(grid), engine, gauges, 2, start, threads, mode)
    if initial is not None:
        session.depth[:] = initial
        session.maximum_depth[:] = initial
        session.budget[4] = initial.max()
        session.rain_m3 = float(initial.sum() * CELL_M ** 2)
        session.outflow[:] = 11.25

    if attach_profile:
        pointer = ctypes.POINTER(ctypes.c_double)
        set_profile = engine.library.wca_openmp_set_profile
        set_profile.argtypes = [pointer]
        set_profile.restype = None
        totals = np.zeros((threads, 8), dtype=np.float64)
        set_profile(totals.ctypes.data_as(pointer))

    digest = sha256()
    states = set()
    mass_errors = []
    residual_crossed = False
    for index, amounts in enumerate(rainfall):
        end = session.time + timedelta(seconds=interval_seconds)
        session.set_rain(SimpleNamespace(start=session.time, end=end, gauge_mm=np.asarray(amounts, dtype=np.float64)))
        while True:
            done = session.advance_step()
            digest.update(struct.pack("<dd?", session.last_step_seconds, session.budget[4], done))
            digest.update(session.depth.tobytes())
            digest.update(session.maximum_depth.tobytes())
            if mode == "optimized":
                states.update(np.unique(session.blocks.state).tolist())
            if done:
                break
        _, error = session.verify()
        mass_errors.append(abs(error))
        assert not session.depth[~grid.valid.ravel()].any()
        if name == "cross_block_residual" and index == len(rainfall) - 2:
            residual_crossed = session.depth.reshape(grid.valid.shape)[:, 32:].max() > 0.001

    assert session.worker_count == threads
    assert session.boundary_outflow_m3 > 0
    if name == "cross_block_residual":
        assert residual_crossed
        if mode == "optimized":
            assert states == {0, 1, 2}
    if attach_profile:
        set_profile(None)
        check_profile(session, totals)

    return {"case": name, "mode": mode, "threads": threads, "steps": session.steps,
            "trajectory_sha256": digest.hexdigest(), "max_abs_mass_error_m3": max(mass_errors),
            "boundary_outflow_m3": session.boundary_outflow_m3, "block_states_seen": sorted(states),
            "crossed_block_during_residual": bool(residual_crossed), "profile_work_totals_verified": attach_profile}


def verify_schedule(engine, schedule):
    read = engine.library.wca_openmp_get_schedule
    read.argtypes = [ctypes.POINTER(ctypes.c_int)]
    read.restype = ctypes.c_int
    chunk = ctypes.c_int()
    kind = read(ctypes.byref(chunk)) & 0x7FFFFFFF  # Ignore the monotonic modifier.
    assert (kind, chunk.value) == (SCHEDULES[schedule], 4), (kind, chunk.value, schedule)


def worker(args):
    engine = NativeEngine()
    if args.variant != "baseline":
        verify_schedule(engine, args.schedule)
    modes = ("reference", *MODES) if args.variant == "baseline" else MODES
    print(json.dumps([trajectory(engine, mode, args.threads[0], case, args.variant == "profile")
                      for case in scenarios() for mode in modes]))


def execute_worker(library, variant, schedule, threads):
    env = dict(os.environ, ANTIFLOOD_ENGINE=str(library), OMP_SCHEDULE=f"{schedule},4",
               OMP_DYNAMIC="FALSE", OPENBLAS_NUM_THREADS="1")
    process = subprocess.run(
        [sys.executable, __file__, "--variant", variant, "--schedule", schedule, "--threads", str(threads)],
        env=env, stdout=subprocess.PIPE, text=True, check=True,
    )
    return [dict(row, variant=variant, schedule=f"{schedule},4") for row in json.loads(process.stdout)]


def suite(args):
    if not args.baseline or not args.study or not args.output:
        raise SystemExit("Provide --baseline, --study and --output.")
    if 1 not in args.threads or min(args.threads) < 1 or len(set(args.threads)) != len(args.threads):
        raise SystemExit("--threads must be distinct positive integers including 1.")
    libraries = {"baseline": args.baseline, "study": args.study}
    if args.profile:
        libraries["profile"] = args.profile
    comparison_threads = sorted({4, 8} & set(args.threads))
    rows = execute_worker(args.baseline, "baseline", "dynamic", 1)
    for threads in args.threads:
        rows += execute_worker(args.study, "study", "dynamic", threads)
    for threads in comparison_threads:
        for schedule in ("static", "guided"):
            rows += execute_worker(args.study, "study", schedule, threads)
        if args.profile:
            for schedule in SCHEDULES:
                rows += execute_worker(args.profile, "profile", schedule, threads)

    expected = {row["case"]: row["trajectory_sha256"] for row in rows if row["mode"] == "reference"}
    for row in rows:
        assert row["trajectory_sha256"] == expected[row["case"]], row
    evidence = {"all_trajectories_bitwise_equal_to_original_1_thread": True,
                "all_mass_checks_passed": True, "checks": rows,
                "library_sha256": {variant: sha256(path.read_bytes()).hexdigest()
                                   for variant, path in libraries.items()}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"{len(rows)} synthetic trajectories match Original Reference at one thread.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--study", type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--threads", type=int, nargs="+", default=[1, 2, 4, 8, 12, 16])
    parser.add_argument("--variant", choices=("baseline", "study", "profile"), help=argparse.SUPPRESS)
    parser.add_argument("--schedule", choices=SCHEDULES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.variant:
        worker(args)
    else:
        suite(args)


if __name__ == "__main__":
    main()
