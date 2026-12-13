"""One SFINCS model per process.

The Fortran library keeps module globals, so the API never loads it in its own threads. SfincsWorker starts a
spawned child process that owns the model directory, loads libsfincs.so, and answers step requests over a pipe.
"""

import multiprocessing
import os
import time
import traceback

import numpy as np

from .config import DEFAULT_THREADS


def _serve(connection, model_dir, threads, library):
    os.environ["OMP_NUM_THREADS"] = str(threads)
    for name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "1"
    from .xmi import SfincsLibrary

    engine = None
    try:
        engine = SfincsLibrary(model_dir, library)
        engine.initialize()
        qext = engine.view("qext")
        zs = engine.view("zs")
        connection.send(("ok", {
            "t": engine.current_time(),
            "t_start": engine.start_time(),
            "t_end": engine.end_time(),
            "x": engine.view("z_xz").astype(np.float64),
            "y": engine.view("z_yz").astype(np.float64),
            "zmin": engine.view("subgrid_z_zmin").copy(),
            "zs": zs.copy(),
            "qext_dtype": str(qext.dtype),
            "coordinate_dtype": engine.view("z_xz").dtype.str,
        }))
        while True:
            command, payload = connection.recv()
            if command == "step":
                t_end, source = payload
                if source is None:
                    qext[:] = 0
                else:
                    if source.shape != qext.shape:
                        raise ValueError(f"qext shape {source.shape} != engine {qext.shape}")
                    qext[:] = source.astype(qext.dtype, copy=False)
                tick = time.perf_counter()
                engine.update_until(float(t_end))
                engine_s = time.perf_counter() - tick
                connection.send(("ok", {"t": engine.current_time(), "zs": zs.copy(), "engine_s": engine_s}))
            elif command == "finalize":
                engine.finalize()
                connection.send(("ok", None))
                return
            else:
                raise ValueError(f"unknown command {command}")
    except Exception:
        connection.send(("error", traceback.format_exc()))
    finally:
        connection.close()


class SfincsWorker:
    """Parent-side handle. Arrays are indexed by the engine's active-cell order (1-based index - 1)."""

    def __init__(self, model_dir, threads=None, library=None):
        threads = int(threads or os.getenv("ANTIFLOOD_SFINCS_THREADS", DEFAULT_THREADS))
        if not 1 <= threads <= 12:
            raise ValueError("SFINCS threads must be between 1 and 12.")
        context = multiprocessing.get_context("spawn")
        self._connection, child = context.Pipe()
        self._process = context.Process(target=_serve, args=(child, str(model_dir), threads, library), daemon=True)
        self._process.start()
        child.close()
        self.info = self._receive()
        self.t = self.info["t"]

    def _receive(self):
        status, payload = self._connection.recv()
        if status != "ok":
            self._process.join(5)
            raise RuntimeError(f"SFINCS worker failed:\n{payload}")
        return payload

    def step(self, t_end, source_m3s=None):
        if t_end <= self.t:
            raise ValueError(f"update target {t_end} is not after the engine time {self.t}")
        self._connection.send(("step", (float(t_end), source_m3s)))
        result = self._receive()
        self.t = result["t"]
        self.engine_s = result["engine_s"]
        if self.t != t_end:
            raise RuntimeError(f"engine time {self.t} != requested end {t_end}")
        return result["zs"]

    def close(self):
        if self._process.is_alive():
            try:
                self._connection.send(("finalize", None))
                self._receive()
            finally:
                self._process.join(30)
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
