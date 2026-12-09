"""ctypes binding to the BMI/XMI functions exported by libsfincs.so (sfincs_bmi.f90, v2.5.0).

The library keeps its state in Fortran module globals, so one process may hold one model. Use worker.py to run it
in a separate process. initialize() reads sfincs.inp from the current working directory.
"""

import ctypes
import os
from pathlib import Path

import numpy as np

_TYPES = {"float": np.float32, "double": np.float64, "integer": np.int32}
NAMES = ("zs", "zb", "z_xz", "z_yz", "subgrid_z_zmin", "qext")


def library_path():
    path = os.getenv("SFINCS_LIBRARY", str(Path.home() / "sfincs/install/lib/libsfincs.so"))
    if not Path(path).exists():
        raise FileNotFoundError(f"libsfincs.so not found at {path}; run scripts/build-sfincs.sh first.")
    return path


class SfincsLibrary:
    def __init__(self, model_dir, path=None):
        self.model_dir = Path(model_dir)
        self.lib = ctypes.CDLL(path or library_path(), mode=ctypes.RTLD_GLOBAL)
        lib = self.lib
        lib.initialize.restype = ctypes.c_int
        lib.update.restype = ctypes.c_int
        lib.update_until.argtypes = [ctypes.c_double]
        lib.update_until.restype = ctypes.c_int
        lib.finalize.restype = ctypes.c_int
        lib.get_value_ptr.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.get_value_ptr.restype = ctypes.c_int
        lib.get_var_shape.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        lib.get_var_shape.restype = ctypes.c_int
        lib.get_var_type.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        lib.get_var_type.restype = ctypes.c_int
        lib.get_var_rank.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        lib.get_var_rank.restype = ctypes.c_int
        for name in ("get_current_time", "get_start_time", "get_end_time", "get_time_step"):
            getattr(lib, name).argtypes = [ctypes.POINTER(ctypes.c_double)]
            getattr(lib, name).restype = ctypes.c_int
        lib.set_logical.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
        lib.set_logical.restype = ctypes.c_int
        self._views = {}
        self.initialized = False

    def _check(self, code, what):
        if code != 0:
            raise RuntimeError(f"SFINCS {what} failed with code {code}")

    def initialize(self):
        previous = os.getcwd()
        os.chdir(self.model_dir)
        try:
            self._check(self.lib.initialize(), "initialize")
        finally:
            os.chdir(previous)
        self.initialized = True

    def _time(self, name):
        value = ctypes.c_double()
        self._check(getattr(self.lib, name)(ctypes.byref(value)), name)
        return value.value

    def current_time(self):
        return self._time("get_current_time")

    def start_time(self):
        return self._time("get_start_time")

    def end_time(self):
        return self._time("get_end_time")

    def update_until(self, t_target):
        """Advance to the absolute model time t_target (s since tref), as sfincs_bmi.f90 computes t_target - t."""
        previous = os.getcwd()
        os.chdir(self.model_dir)
        try:
            self._check(self.lib.update_until(ctypes.c_double(t_target)), "update_until")
        finally:
            os.chdir(previous)

    def set_logical(self, name, value):
        flag = ctypes.c_int(int(bool(value)))
        self._check(self.lib.set_logical(name.encode(), ctypes.byref(flag)), f"set_logical({name})")

    def var_type(self, name):
        buffer = ctypes.create_string_buffer(64)
        self._check(self.lib.get_var_type(name.encode(), buffer), f"get_var_type({name})")
        return buffer.value.decode().strip()

    def var_shape(self, name):
        rank = ctypes.c_int()
        self._check(self.lib.get_var_rank(name.encode(), ctypes.byref(rank)), f"get_var_rank({name})")
        shape = (ctypes.c_int * 6)()  # sfincs_bmi.f90 writes var_shape(6)
        self._check(self.lib.get_var_shape(name.encode(), shape), f"get_var_shape({name})")
        return tuple(shape[: rank.value])

    def view(self, name):
        """Numpy view on the engine array with the engine's own dtype and shape (no copy)."""
        if name not in self._views:
            dtype = _TYPES[self.var_type(name)]
            shape = self.var_shape(name)
            pointer = ctypes.c_void_p()
            self._check(self.lib.get_value_ptr(name.encode(), ctypes.byref(pointer)), f"get_value_ptr({name})")
            if not pointer.value:
                raise RuntimeError(f"SFINCS returned a null pointer for {name}")
            buffer = (ctypes.c_byte * (int(np.prod(shape)) * np.dtype(dtype).itemsize)).from_address(pointer.value)
            self._views[name] = np.frombuffer(buffer, dtype=dtype).reshape(shape)
        return self._views[name]

    def finalize(self):
        if self.initialized:
            previous = os.getcwd()
            os.chdir(self.model_dir)
            try:
                self._check(self.lib.finalize(), "finalize")
            finally:
                os.chdir(previous)
            self.initialized = False
            self._views.clear()
