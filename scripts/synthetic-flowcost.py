"""Closed flat and pitted terrain controls. No changes to the production model."""
from datetime import timedelta
import json
from pathlib import Path
from runpy import run_path
import sys

import geopandas as gpd
from hydromt_sfincs import SfincsModel
import numpy as np
from shapely.geometry import box

from antiflood.sfincs_v2.stream_analysis import wet_pixels
from antiflood.sfincs_v2.worker import SfincsWorker

checks = run_path(str(Path(__file__).with_name("check-sfincs.py")))
grid = checks["GridSpec"](200000., 550000., 8, 8, 30.)
t0 = checks["T0"]


def case(root, terrain, mixed):
    model_dir = root / ("mixed" if mixed else "fine")
    model_dir.mkdir(parents=True)
    model = SfincsModel(root=str(model_dir), mode="w+", write_gis=False)
    size = 119
    polygon = box(grid.x0+1, grid.y0+1, grid.x0+size, grid.y0+size)
    refine = gpd.GeoDataFrame({"refinement_level": [1]}, geometry=[polygon], crs=5181)
    n, dx = (4, 60) if mixed else (8, 30)
    model.quadtree_grid.create(x0=grid.x0, y0=grid.y0, nmax=n, mmax=n, dx=dx, dy=dx,
                               rotation=0, epsg=5181, refinement_polygons=refine if mixed else None)
    elevation = [{"elevation": checks["detail_array"](np.flipud(terrain), grid)}]
    model.quadtree_elevation.create(elevation_list=elevation)
    model.quadtree_mask.create_active(zmin=-1e6)
    model.quadtree_subgrid.create(elevation_list=elevation, nr_subgrid_pixels=12,
                                  write_dep_tif=False, quiet=True)
    for key, value in {"tref": t0, "tstart": t0, "tstop": t0+timedelta(seconds=1800)}.items():
        model.config.set(key, value.strftime("%Y%m%d %H%M%S"))
    model.config.set("dtmapout", 600)
    model.config.set("storezvolume", 1)
    model.write()

    pixels = np.sort(terrain.reshape(8, 12, 8, 12).transpose(0, 2, 1, 3).reshape(64, 144))
    stages = []
    with SfincsWorker(model_dir, threads=2) as worker:
        x, y = worker.info["x"]-grid.x0, worker.info["y"]-grid.y0
        # Assign each 30 m centre to its containing face (nearest centre fails at transitions).
        half = np.where((x < 120) & (y < 120), 15, 30) if mixed else np.full(len(x), 15)
        cy, cx = np.indices((8, 8)).reshape(2, -1, 1)*30 + 15
        inside = (np.abs(cx-x) < half) & (np.abs(cy-y) < half)
        if not (inside.sum(1) == 1).all() or not np.array_equal(inside.sum(0)*900, (2*half)**2):
            raise ValueError("Unexpected mesh coverage")
        face = inside.argmax(1)
        floor = worker.info["zmin"][face]
        for i, mm in enumerate((0, 10, 60), 1):
            source = (2*half)**2 * mm / 1000 / 600
            zs = worker.step(i*600, source)[face]
            wet = wet_pixels(pixels, zs)
            at_bed = np.abs(zs-floor) <= 1e-4
            stages.append(dict(input_mm=mm, wet_m2=float(wet.sum()*6.25),
                               filtered_m2=float(wet[~at_bed].sum()*6.25),
                               displayed_max_m=float(np.maximum(0, zs-pixels[:, 0]).max()),
                               max_above_bed_m=float((zs-floor).max()),
                               max_bed_offset_m=float((floor-pixels[:, 0]).max())))
    native = checks["read_native_map"](model_dir)
    try:
        volumes = np.asarray(native["subgrid_volume"][-3:], dtype=float).reshape(3, -1).sum(axis=1)
    finally:
        native.close()
    for stage, volume, expected in zip(stages, volumes, (0, 576, 4032), strict=True):
        stage.update(storage_m3=float(volume), expected_m3=expected)
        if not np.isfinite(volume) or abs(volume-expected) > max(.001, .005*expected):
            raise ValueError(f"Unexpected volume {volume} vs {expected}")
    return stages


def storage_difference(root):
    """Compare native volumes on the 16 shared 60 m blocks, without using displayed depth."""
    import netCDF4

    groups = []
    for key in ("fine", "mixed"):
        with netCDF4.Dataset(root / key / "sfincs_map.nc") as nc:
            names = ("x", "y") if key == "fine" else ("mesh2d_face_x", "mesh2d_face_y")
            x, y = [np.asarray(nc[k][:]).ravel() for k in names]
            block = ((y-grid.y0)//60*4 + (x-grid.x0)//60).astype(int)
            if not np.array_equal(nc["time"][-3:], [600,1200,1800]):
                raise ValueError("Unexpected output times")
            groups.append(np.array([np.bincount(block, weights=v.ravel(), minlength=16)
                                    for v in np.asarray(nc["subgrid_volume"][-3:])]))
    return np.abs(groups[1]-groups[0]).max(axis=1).tolist()


def main():
    out = Path(sys.argv[1])
    out.mkdir()
    results = {}
    for name in ("flat", "pits"):
        terrain = np.full((96, 96), 10.4, dtype=np.float32)
        if name == "pits":
            terrain[12::24, 12::24] = 10.
        results[name] = {key: case(out / name, terrain, key == "mixed") for key in ("fine", "mixed")}
        results[name]["max_block_storage_difference_m3"] = storage_difference(out / name)
    (out / "synthetic.json").write_text(json.dumps(results, indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    main()
