"""Write a native SFINCS v2.5.0 model directory (uniform 30 m quadtree NetCDF + subgrid tables).

HydroMT-SFINCS builds the quadtree grid and the subgrid table. The cell mask, stage boundary points, thin dams,
pump structures and urban drainage zones are written here in the formats the pinned Fortran parsers read, because
they come from AntiFlood's own spatial rules (§5 to §8 of the specification).
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from .config import CRS_EPSG, SOLVER, SUBGRID_LEVELS, SUBGRID_PIXELS

MSK_INACTIVE, MSK_ACTIVE, MSK_STAGE, MSK_OUTFLOW = 0, 1, 2, 3


@dataclass
class GridSpec:
    x0: float  # lower-left corner (EPSG:5181)
    y0: float
    nx: int
    ny: int
    dx: float = 30.0

    def centers(self):
        x = self.x0 + (np.arange(self.nx) + 0.5) * self.dx
        y = self.y0 + (np.arange(self.ny) + 0.5) * self.dx
        return x, y

    def cell_of(self, x, y):
        """(row from the south, column from the west) of points; -1 outside."""
        col = np.floor((np.asarray(x) - self.x0) / self.dx).astype(np.int64)
        row = np.floor((np.asarray(y) - self.y0) / self.dx).astype(np.int64)
        outside = (col < 0) | (col >= self.nx) | (row < 0) | (row >= self.ny)
        return np.where(outside, -1, row), np.where(outside, -1, col)


@dataclass
class ModelInputs:
    grid: GridSpec
    elevation: object  # path or xr.DataArray, physics DEM (buildings raised), EPSG:5181
    mask: np.ndarray  # (ny, nx) uint8, row 0 = south
    tref: datetime
    tstart: datetime
    tstop: datetime
    manning: object = None  # path or xr.DataArray of detail Manning n; None → manning_land default
    manning_default: float = 0.04
    stage_points: np.ndarray | None = None  # (k, 2) x, y; one point per stage boundary cell
    stage_times: np.ndarray | None = None  # seconds since tref
    stage_values: np.ndarray | None = None  # (t, k) EL.m
    thin_dams: list = field(default_factory=list)  # list of (k, 2) arrays
    pumps: list = field(default_factory=list)  # dicts: name, src_1, src_2, q
    zones: list = field(default_factory=list)  # dicts: name, polygon (k,2), outfall (x,y), max_outfall_rate
    initial_zs: np.ndarray | None = None  # (ny, nx) water level, NaN → engine default (bed)
    cross_sections: list = field(default_factory=list)  # (name, (k, 2) polyline); discharge goes to sfincs_his.nc
    extra_config: dict = field(default_factory=dict)
    output_interval_s: float = 600.0
    max_output_s: float | None = None


def _tstr(value):
    return value.strftime("%Y%m%d %H%M%S")


def _write_toml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_write_toml_value(v) for v in value) + "]"
    return repr(float(value)) if isinstance(value, float) else str(value)


def _write_tek(path, name, points):
    points = np.asarray(points, dtype=float)
    with open(path, "w") as handle:
        handle.write(f"{name}\n{len(points)} 2\n")
        for x, y in points:
            handle.write(f"{x:.3f} {y:.3f}\n")


def face_rows_cols(model, grid):
    """Row/col of every quadtree face, from its coordinates (no assumption about the face order)."""
    data = model.quadtree_grid.data
    x = np.asarray(data["mesh2d_face_x"].values if "mesh2d_face_x" in data else data.grid.face_x)
    y = np.asarray(data["mesh2d_face_y"].values if "mesh2d_face_y" in data else data.grid.face_y)
    return grid.cell_of(x, y)


def _check_written_mask(path, expected):
    import netCDF4

    with netCDF4.Dataset(path) as nc:
        written = np.asarray(nc["mask"][:])
    if written.shape != expected.shape or (written != expected).any():
        raise RuntimeError(f"{path.name} mask differs from the AntiFlood mask (boundary codes lost)")


def write_model(root, inputs: ModelInputs, *, quiet=True):
    from hydromt_sfincs import SfincsModel

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    g = inputs.grid
    model = SfincsModel(root=str(root), mode="w+", write_gis=False)
    model.quadtree_grid.create(x0=g.x0, y0=g.y0, nmax=g.ny, mmax=g.nx, dx=g.dx, dy=g.dx, rotation=0, epsg=CRS_EPSG)
    elevation = [{"elevation": inputs.elevation}]
    model.quadtree_elevation.create(elevation_list=elevation)
    model.quadtree_mask.create_active(zmin=-1.0e6)

    rows, cols = face_rows_cols(model, g)
    if (rows < 0).any():
        raise RuntimeError("quadtree face outside the AntiFlood grid")
    mask = inputs.mask[rows, cols].astype(np.uint8)
    data = model.quadtree_grid.data
    # create_active leaves a boolean mask; values[:] = mask would collapse 2 and 3 to 1 and drop every open boundary
    data["mask"] = data["mask"].copy(data=mask)
    if not (mask > 0).any():
        raise ValueError("model has no active cells")

    roughness = [{"manning": inputs.manning}] if inputs.manning is not None else []
    model.quadtree_subgrid.create(
        elevation_list=elevation,
        roughness_list=roughness,
        manning_land=inputs.manning_default,
        manning_water=inputs.manning_default,
        nr_subgrid_pixels=SUBGRID_PIXELS,
        nr_levels=SUBGRID_LEVELS,
        huthresh=SOLVER["huthresh"][0],
        write_dep_tif=True,
        write_man_tif=True,
        quiet=quiet,
    )

    config = model.config
    config.set("tref", _tstr(inputs.tref))
    config.set("tstart", _tstr(inputs.tstart))
    config.set("tstop", _tstr(inputs.tstop))
    duration = (inputs.tstop - inputs.tstart).total_seconds()
    for key, (value, _) in SOLVER.items():
        config.set(key, value)
    config.set("dtmapout", inputs.output_interval_s)
    config.set("dthisout", inputs.output_interval_s)
    config.set("dtmaxout", inputs.max_output_s or duration)
    model.write()
    _check_written_mask(root / "sfincs.nc", mask)

    extra = {
        "advection_scheme": SOLVER["advection_scheme"][0],
        "advlim": SOLVER["advlim"][0],
        "friction2d": SOLVER["friction2d"][0],
        "coriolis": 0,
        "storezvolume": 1,
        "storevel": 1,
        "storevelmax": 1,
        "storefluxmax": 1,
        "storecumprcp": 0,
    }
    if inputs.stage_points is not None and len(inputs.stage_points):
        np.savetxt(root / "sfincs.bnd", inputs.stage_points, fmt="%.3f")
        table = np.column_stack([inputs.stage_times, inputs.stage_values])
        np.savetxt(root / "sfincs.bzs", table, fmt="%.4f")
        extra.update(bndfile="sfincs.bnd", bzsfile="sfincs.bzs")
    if inputs.thin_dams:
        with open(root / "sfincs.thd", "w") as handle:
            for index, line in enumerate(inputs.thin_dams):
                handle.write(f"THD{index + 1:06d}\n{len(line)} 2\n")
                for x, y in line:
                    handle.write(f"{x:.3f} {y:.3f}\n")
        extra["thdfile"] = "sfincs.thd"
    if inputs.pumps:
        with open(root / "sfincs.drn", "w") as handle:
            for pump in inputs.pumps:
                handle.write("[[src_structure]]\n")
                for key in ("name", "type", "src_1", "src_2", "q"):
                    handle.write(f"{key} = {_write_toml_value(pump[key])}\n")
                handle.write("\n")
        extra["drnfile"] = "sfincs.drn"
    if inputs.zones:
        with open(root / "sfincs.urb", "w") as handle:
            for zone in inputs.zones:
                tek = f"{zone['name']}.tek"
                _write_tek(root / tek, zone["name"], zone["polygon"])
                entry = {
                    "name": zone["name"], "type": "piped_drainage", "polygon_file": tek,
                    "outfall": [float(zone["outfall"][0]), float(zone["outfall"][1])],
                    "max_outfall_rate": float(zone["max_outfall_rate"]),
                    "include_outfall": True, "check_valve": False,
                    "h_threshold": float(zone["h_threshold"]), "dh_design_min": float(zone["dh_design_min"]),
                }
                handle.write("[[urban_drainage_zone]]\n")
                for key, value in entry.items():
                    handle.write(f"{key} = {_write_toml_value(value)}\n")
                handle.write("\n")
        extra.update(urbfile="sfincs.urb", store_urban_drainage_discharge=1, store_cumulative_urban_drainage=1)
    if inputs.cross_sections:
        with open(root / "sfincs.crs", "w") as handle:
            for name, line in inputs.cross_sections:
                handle.write(f"{name}\n{len(line)} 2\n")
                for x, y in np.asarray(line, dtype=float):
                    handle.write(f"{x:.3f} {y:.3f}\n")
        extra["crsfile"] = "sfincs.crs"
    if inputs.initial_zs is not None:
        values = inputs.initial_zs[rows, cols]
        if np.isfinite(values).any():
            extra.update(_write_initial_levels(root, model, values))
    extra.update(inputs.extra_config)
    _append_config(root / "sfincs.inp", extra)
    return root


def _write_initial_levels(root, model, values):
    """Initial water level per face for the stage reservoir; dry land starts at its bed (NaN → zmin)."""
    import netCDF4

    # sfincs_initial_conditions.F90 reads variable "zs" over all quadtree faces (dimension mesh2d_nFaces).
    with netCDF4.Dataset(root / "sfincs_subgrid.nc") as table:
        zmin = np.asarray(table["z_zmin"][:], dtype=np.float64)
    if zmin.shape != values.shape:
        raise RuntimeError("subgrid table and quadtree faces differ in length")
    levels = np.where(np.isfinite(values), np.maximum(values, zmin), zmin)
    with netCDF4.Dataset(root / "sfincs_ini.nc", "w") as out:
        out.createDimension("mesh2d_nFaces", len(levels))
        variable = out.createVariable("zs", "f4", ("mesh2d_nFaces",))
        variable[:] = levels.astype(np.float32)
    return {"inifile": "sfincs_ini.nc"}


def _append_config(path, values):
    lines = path.read_text().splitlines()
    keys = {line.split("=")[0].strip(): index for index, line in enumerate(lines) if "=" in line}
    for key, value in values.items():
        text = f"{key:<21}= {value}"
        if key in keys:
            lines[keys[key]] = text
        else:
            lines.append(text)
    path.write_text("\n".join(lines) + "\n")

