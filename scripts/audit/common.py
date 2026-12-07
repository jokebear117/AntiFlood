"""Shared helpers for the independent core-system audit.

The audited source tree is AUDIT_SRC (default: this repository's src). The native engine is the one
ANTIFLOOD_ENGINE points to. Results go to AUDIT_OUT (default outputs/audit/independent/).
"""

import json
import math
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.getenv("AUDIT_SRC", ROOT / "src")).resolve()
sys.path.insert(0, str(SRC))
OUT = Path(os.getenv("AUDIT_OUT", ROOT / "outputs" / "audit" / "independent"))
OUT.mkdir(parents=True, exist_ok=True)

from antiflood.simulation import BlockGrid, NativeEngine  # noqa: E402

IGNORE_WD = 0.001
TOL_DELWL = 0.0001
L = 30.0
AREA = L * L
MANNING = 0.04
# Engine side order of the four slots, written here independently of tiles.py: east, north, west, south.
DIRS = ((0, 1), (-1, 0), (0, -1), (1, 0))


def write(name, payload):
    path = OUT / name
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=float) + "\n", encoding="utf-8")
    return path


def neighbours_of(valid):
    """Four-neighbour flat ids (E, N, W, S) built cell by cell, -1 where the neighbour is not valid."""
    h, w = valid.shape
    nb = np.full((h * w, 4), -1, dtype=np.int32)
    for r in range(h):
        for c in range(w):
            if not valid[r, c]:
                continue
            for k, (dr, dc) in enumerate(DIRS):
                rr, cc = r + dr, c + dc
                if 0 <= rr < h and 0 <= cc < w and valid[rr, cc]:
                    nb[r * w + c, k] = rr * w + cc
    return nb


def exterior_of(valid, ghost=None):
    """Ghost elevation per slot. ghost=None closes every edge (NaN). A 2-D ghost array opens edges where finite."""
    h, w = valid.shape
    ext = np.full((h * w, 4), np.nan)
    if ghost is None:
        return ext
    for r in range(h):
        for c in range(w):
            if not valid[r, c]:
                continue
            for k, (dr, dc) in enumerate(DIRS):
                rr, cc = r + dr, c + dc
                inside = 0 <= rr < h and 0 <= cc < w and valid[rr, cc]
                if not inside:
                    gr, gc = rr + 1, cc + 1  # ghost is padded by one cell on each side
                    ext[r * w + c, k] = ghost[gr, gc]
    return ext


class Grid:
    """A small synthetic or real grid driven directly through the native engine entry points."""

    def __init__(self, elevation, valid=None, ghost=None, drain=None, block=16, ext=None):
        self.elevation = np.ascontiguousarray(elevation, dtype=np.float64).ravel()
        self.shape = np.shape(elevation)
        self.valid2d = np.ones(self.shape, bool) if valid is None else np.asarray(valid, bool)
        self.nb = neighbours_of(self.valid2d)
        self.ext = np.ascontiguousarray(exterior_of(self.valid2d, ghost) if ext is None
                                        else np.asarray(ext, dtype=np.float64).reshape(-1, 4))
        self.cells = np.flatnonzero(self.valid2d.ravel()).astype(np.int32)
        self.drain = np.zeros(self.elevation.size) if drain is None else np.ascontiguousarray(drain, dtype=np.float64).ravel()
        self.blocks = BlockGrid(self.valid2d, self.nb, block)
        self.engine = NativeEngine()

    def state(self):
        n = self.elevation.size
        return {"depth": np.zeros(n), "maximum": np.zeros(n), "outflow": np.zeros((n, 4)), "budget": np.zeros(8)}

    def step(self, mode, st, rain, dt, threads=4):
        e, b = self.engine, self.blocks
        rain = np.ascontiguousarray(rain, dtype=np.float64).ravel()
        if mode == "reference":
            e.reference(self.elevation, self.ext, st["depth"], rain, self.drain, self.nb, self.cells, self.cells.size,
                        L, dt, MANNING, threads, st["outflow"], st["budget"], st["maximum"])
        elif mode == "fair":
            e.fair(self.elevation, self.ext, st["depth"], rain, self.drain, self.nb, b.cells, b.start, b.count,
                   L, dt, MANNING, threads, st["outflow"], st["budget"], st["maximum"])
        else:
            e.blocks(self.elevation, self.ext, st["depth"], rain, self.drain, self.nb, b.cells, b.start,
                     b.boundary_cells, b.boundary_start, b.neighbours, b.cell_block, b.count, L, dt, MANNING,
                     threads, st["outflow"], st["budget"], b.active, b.state, st["maximum"])
        return st["budget"].copy()


def advance_interval(grid, st, mode, rain, deepest, seconds=600.0, threads=4, on_step=None):
    """Advance one rainfall interval with the production time-step rule; returns (deepest, step count)."""
    rain = np.ascontiguousarray(rain, dtype=np.float64).ravel()
    remaining, steps, peak = seconds, 0, float(rain.max())
    while remaining > 0:
        dt = cfl_dt(deepest, peak, remaining)
        before = st["depth"].copy() if on_step else None
        deepest = grid.step(mode, st, rain, dt, threads)[4]
        if on_step:
            on_step(before, dt)
        remaining = max(0.0, remaining - dt)
        steps += 1
    return deepest, steps


def dem_sampler(dataset):
    """Hand bilinear interpolation of the FABDEM tiles across the 127E seam.

    FABDEM v1-2 is AREA_OR_POINT=Point: sample (row i, col j) of tile N37E{lon} sits at (lon + j/3600, 38 - i/3600).
    """
    import rasterio
    tiles = {}
    for lon in (126, 127):
        with rasterio.open(dataset / f"raw/dem/N37E{lon}_FABDEM_V1-2.tif") as src:
            assert src.tags().get("AREA_OR_POINT") == "Point"
            assert abs(src.transform.c - (lon - 0.5 / 3600)) < 1e-12 and abs(src.transform.f - (38 + 0.5 / 3600)) < 1e-12
            tiles[lon] = src.read(1).astype(np.float64)
    wide = np.concatenate([tiles[126], tiles[127]], axis=1)  # sample J of row i: (126 + J/3600, 38 - i/3600)

    def sample(lon, lat):
        col = (np.asarray(lon) - 126.0) * 3600
        row = (38.0 - np.asarray(lat)) * 3600
        c0, r0 = np.floor(col).astype(int), np.floor(row).astype(int)
        fc, fr = col - c0, row - r0
        v = lambda r, c: wide[r, c]
        return ((1 - fr) * ((1 - fc) * v(r0, c0) + fc * v(r0, c0 + 1))
                + fr * ((1 - fc) * v(r0 + 1, c0) + fc * v(r0 + 1, c0 + 1)))
    return sample


def cfl_dt(deepest, max_rain, remaining):
    """The production time-step rule restated: one global step bounded by the deepest cell."""
    speed = min(10.0, 3.132 * math.sqrt(deepest + max_rain * 15))
    return min(remaining, 15.0, 0.5 * L / max(speed, 1.0))


# ---------------------------------------------------------------------------------------------------------------
# Independent restatement of CADDIES outflowWCA2Dv1 on a square four-neighbour raster, in plain Python floats.
# Operation order follows the published kernel so that a correct adapter gives bit-identical doubles.
# ---------------------------------------------------------------------------------------------------------------

def py_outflow(elev, ext, depth, nb, i, dt, manning=MANNING):
    flux = [0.0, 0.0, 0.0, 0.0]
    wd = depth[i]
    if wd < IGNORE_WD:
        return flux
    wl0 = wd + elev[i]
    weights = [0.0] * 4
    deltas = [0.0] * 4
    mindelwv = 10000.0
    totalw = 0.0
    weight_max = delwl_max = dx_max = 0.0
    for k in range(4):
        j = nb[i][k]
        if j >= 0:
            e_k, d_k = elev[j], depth[j]
        elif math.isfinite(ext[i][k]):
            e_k, d_k = ext[i][k], 0.0
        else:
            e_k, d_k = elev[i], depth[i]
        wl_k = d_k + e_k
        delwl = min(wl0 - wl_k, 50.0)
        w = 0.0
        if delwl > TOL_DELWL:
            delwv = delwl * AREA
            mindelwv = min(mindelwv, delwv)
            w = delwv
        weights[k] = w
        deltas[k] = delwl
        totalw += w
        if w > weight_max:
            weight_max, delwl_max, dx_max = w, delwl, L
    if totalw <= 0.0:
        return flux
    totalw += mindelwv
    factor = min((1.0 / manning) * math.sqrt(delwl_max / dx_max), 3.132)
    max_vh = min(10.0, factor * math.sqrt(wd))
    max_flux = max_vh * wd * dt * dx_max
    outwv = min(min(mindelwv, wd * AREA), max_flux * totalw / weight_max)
    for k in range(4):
        if weights[k] > 0.0:
            flux[k] = outwv * (weights[k] / totalw)
    return flux


def py_step(elev, ext, depth, rain, drain, nb, cells, dt):
    """One full Reference step: source/drain, outflow, flux update. Returns (depth, rain m3, drain m3, boundary m3)."""
    depth = list(depth)
    rain_d = drain_d = 0.0
    for i in cells:
        if rain[i] == 0.0 and depth[i] == 0.0:
            continue
        added = rain[i] * dt
        available = depth[i] + added
        removed = min(available, drain[i] * dt)
        depth[i] = available - removed
        rain_d += added
        drain_d += removed
    out = {i: py_outflow(elev, ext, depth, nb, i, dt) for i in cells}
    boundary = 0.0
    new = list(depth)
    for i in cells:
        net = 0.0
        for k in range(4):
            f = out[i][k]
            net -= f
            j = nb[i][k]
            if j < 0:
                boundary += f
            else:
                net += out[j][(k + 2) % 4]
        new[i] = depth[i] + net / AREA
    return new, rain_d * AREA, drain_d * AREA, boundary, out
