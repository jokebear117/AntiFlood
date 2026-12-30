"""Build an experimental native quadtree from a frozen 30 m Seoul model and parent mask."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from .config import CELL_M, CRS_EPSG, FALLBACK_MANNING, SOLVER, SUBGRID_LEVELS, SUBGRID_PIXELS
from .model import MSK_ACTIVE


class CommonGridMap:
    """Map native quadtree state to the frozen 30 m forcing and analysis cells."""

    def __init__(self, static_dir, grid):
        import netCDF4
        from rasterio.crs import CRS

        with np.load(static_dir / "face_mapping.npz") as saved:
            self.basis_face = saved["basis_face"]
            self.basis_zmin = saved["basis_zmin"]
        with netCDF4.Dataset(static_dir / "model/sfincs.nc") as mesh:
            if (abs(mesh.x0 - grid.x0) > 1e-6 or abs(mesh.y0 - grid.y0) > 1e-6
                    or abs(mesh.dx - 2 * grid.dx) > 1e-6 or mesh.rotation != 0
                    or CRS.from_wkt(mesh["mesh2d_crs"].crs_wkt).to_epsg() != CRS_EPSG):
                raise ValueError("Quadtree and analysis lattice differ")
            self.native_mask, self.x, self.y = (
                np.asarray(mesh[k][:]) for k in ("mask", "mesh2d_face_x", "mesh2d_face_y")
            )
        self.active = self.native_mask > 0
        self.active_count = int(self.active.sum())

    def bind(self, info, mask):
        from .engine import CellMap

        if (len(info["x"]) != self.active_count or
                not np.allclose(info["x"], self.x[self.active], atol=0.06, rtol=0) or
                not np.allclose(info["y"], self.y[self.active], atol=0.06, rtol=0)):
            raise ValueError("XMI cell order differs from the static active face order")
        if not np.array_equal(self.basis_face >= 0, mask > 0):
            raise ValueError("Analysis mask differs from the native face mapping")
        cols, rows = np.nonzero(mask.T)
        faces = self.basis_face[rows, cols]
        if not np.array_equal(self.native_mask[faces], mask[rows, cols]):
            raise ValueError("Basis cell mask codes differ from their native faces")
        full_to_active = np.full(len(self.active), -1, dtype=np.int32)
        full_to_active[self.active] = np.arange(len(info["x"]))
        self.indices = full_to_active[faces]
        counts = np.bincount(self.indices, minlength=len(info["x"]))
        if not np.isin(counts, (1, 4)).all():
            raise ValueError("Each active face must map to one or four basis cells")
        self.zmin = self.basis_zmin[rows, cols]
        if not np.isfinite(self.zmin).all():
            raise ValueError("Missing reference zmin of an analysis cell")
        return CellMap(rows, cols, mask[rows, cols])

    def aggregate(self, source):
        return np.bincount(self.indices, weights=source, minlength=self.active_count)

    def expand(self, native):
        return native[self.indices]

    def native_volume_masks(self, path, sump_south):
        import netCDF4

        with netCDF4.Dataset(path) as native:
            masks = np.asarray(native["msk"][:])
            x = np.asarray(native["mesh2d_face_x"][:])
            y = np.asarray(native["mesh2d_face_y"][:])
        faces = np.arange(len(self.active)) if len(x) == len(self.active) else np.flatnonzero(self.active)
        if (len(faces) != len(x) or not np.array_equal(masks, self.native_mask[faces])
                or not np.allclose(x, self.x[faces], atol=0.06, rtol=0)
                or not np.allclose(y, self.y[faces], atol=0.06, rtol=0)):
            raise ValueError("Native output face order differs from the static quadtree")
        sumps = np.isin(faces, self.basis_face[sump_south])
        if np.count_nonzero(sumps) != np.count_nonzero(sump_south):
            raise ValueError("Expected one native face per protected sump")
        return masks, sumps


def face_lookup(mesh, grid, mask, parents):
    """Map every active 30 m cell to its native NetCDF face, checking the whole footprint."""
    levels, rows, cols, masks = (np.asarray(mesh[k]).astype(np.int64) for k in ("level", "n", "m", "mask"))
    rows -= 1
    cols -= 1
    lookup = np.full(mask.shape, -1, dtype=np.int32)
    fine = np.flatnonzero((levels == 2) & (masks > 0))
    coarse = np.flatnonzero((levels == 1) & (masks > 0))
    if fine.size + coarse.size != np.count_nonzero(masks):
        raise ValueError("Unexpected native refinement level")
    if not np.all((rows[fine] >= 0) & (rows[fine] < grid.ny) & (cols[fine] >= 0) & (cols[fine] < grid.nx)):
        raise ValueError("Active fine faces outside the basis grid")
    if not np.array_equal(masks[fine], mask[rows[fine], cols[fine]]):
        raise ValueError("Native fine mask differs from the basis mask")
    if (len(coarse) != parents.sum() or np.any(rows[coarse] < 0) or np.any(cols[coarse] < 0)
            or np.any(rows[coarse] >= parents.shape[0]) or np.any(cols[coarse] >= parents.shape[1])
            or not np.all(parents[rows[coarse], cols[coarse]]) or not np.all(masks[coarse] == MSK_ACTIVE)):
        raise ValueError("Native coarse faces differ from the selected parents")
    lookup[rows[fine], cols[fine]] = fine
    for dy, dx in ((0, 0), (0, 1), (1, 0), (1, 1)):
        lookup[2 * rows[coarse] + dy, 2 * cols[coarse] + dx] = coarse
    footprint = lookup >= 0
    if not np.array_equal(footprint, mask > 0) or not np.array_equal(masks[lookup[footprint]], mask[footprint]):
        raise ValueError("Native face coverage differs from the frozen active mask")
    count = np.bincount(lookup[footprint], minlength=len(masks))
    expected = np.where(masks == 0, 0, np.where(levels == 1, 4, 1))
    if not np.array_equal(count, expected):
        raise ValueError("Native face coverage contains duplicates, or its area differs from the basis")
    return lookup


def build(reference, parents_file, kind, output):
    import netCDF4
    import xugrid as xu
    from hydromt_sfincs import SfincsModel
    from hydromt_sfincs.components.quadtree.quadtree_builder import QuadtreeGrid
    from pyproj import CRS

    from .. import data as legacy
    from .coarsening import siblings
    from .run import load_static

    manifest, grid, mask = load_static(reference)
    if grid.dx != CELL_M:
        raise ValueError("Expected a 30 m reference")
    with np.load(parents_file) as selection:
        parents = selection[kind]
    if parents.shape != (grid.ny // 2, grid.nx // 2) or not parents.any():
        raise ValueError("Expected nonempty, aligned parent selection")
    if not (siblings(mask)[parents] == MSK_ACTIVE).all():
        raise ValueError("Only fully active interior parents can merge")
    padded = np.pad(mask, ((0, grid.ny % 2), (0, grid.nx % 2)))
    refine = (siblings(padded) > 0).any(axis=2)
    refine[:parents.shape[0], :parents.shape[1]] &= ~parents

    class SelectedQuadtree(QuadtreeGrid):
        def refine_mesh(self):
            # HydroMT-SFINCS 2.0.0 allocates and sorts the mesh on each polygon. Select the
            # lattice indices in one batch, using its own refinement/topology implementation.
            self.refine_cells(np.flatnonzero(refine[self.n, self.m]), 0)

    output.mkdir(parents=True)
    model_dir = output / "model"
    model_dir.mkdir()
    mesh = SelectedQuadtree()
    crs = CRS.from_epsg(CRS_EPSG)
    mesh.build(grid.x0, grid.y0, refine.shape[0], refine.shape[1], 2 * grid.dx, 2 * grid.dx,
               0, crs, refinement_polygons=True, elevation_list=None, bathymetry_database=None)
    model = SfincsModel(root=str(model_dir), mode="w+", write_gis=False)
    data = xu.UgridDataset(mesh.data.ugrid.to_dataset())
    data.grid.set_crs(crs)
    model._grid_type = "quadtree"
    model.quadtree_grid._data = data
    model.config.set("epsg", CRS_EPSG)
    model.config.set("crsgeo", 0)
    model.config.set("qtrfile", "sfincs.nc")

    fine_rows, fine_cols = np.minimum(mesh.n, grid.ny - 1), np.minimum(mesh.m, grid.nx - 1)
    fine_inside = (mesh.level == 1) & (mesh.n < grid.ny) & (mesh.m < grid.nx)
    masks = np.zeros(mesh.nr_cells, dtype=np.uint8)
    masks[fine_inside] = mask[fine_rows[fine_inside], fine_cols[fine_inside]]
    coarse = mesh.level == 0
    coarse_merges = np.zeros_like(refine)
    coarse_merges[:parents.shape[0], :parents.shape[1]] = parents
    masks[coarse] = np.where(coarse_merges[mesh.n[coarse], mesh.m[coarse]], MSK_ACTIVE, 0)
    data["mask"] = data["mask"].copy(data=masks)
    lookup = face_lookup(data, grid, mask, parents)
    del mesh

    elevation = [{"elevation": str(reference / "model_elevation_2p5m.tif")}]
    manning = legacy.dataset_dir() / manifest["spatial_model"] / "manning_2p5m.tif"
    model.quadtree_elevation.create(elevation_list=elevation)
    model.quadtree_grid.write()
    model.quadtree_subgrid.create(
        elevation_list=elevation, roughness_list=[{"manning": str(manning)}],
        manning_land=FALLBACK_MANNING, manning_water=FALLBACK_MANNING,
        nr_subgrid_pixels=SUBGRID_PIXELS, nr_levels=SUBGRID_LEVELS, huthresh=SOLVER["huthresh"][0],
        write_dep_tif=False, write_man_tif=False, quiet=True,
    )
    model.quadtree_subgrid.write()
    with netCDF4.Dataset(model_dir / "sfincs_subgrid.nc") as table:
        native_cells, native_links = len(table.dimensions["np"]), len(table.dimensions["npuv"])
    if native_cells != len(masks):
        raise ValueError("Written subgrid table differs from the native face order")

    for path in (reference / "model").iterdir():
        if path.is_file() and path.name not in {"sfincs.nc", "sfincs_subgrid.nc", "sfincs_ini.nc",
                                                "sfincs_map.nc", "sfincs_his.nc"} and path.suffix != ".log":
            (model_dir / path.name).symlink_to(path)
    for key in ("cell_mapping.npz", manifest["stage_file"], manifest["surface_table"]):
        (output / key).symlink_to(reference / key)
    (output / "analysis_subgrid.tif").symlink_to(reference / "model/subgrid/dep_subgrid_lev0.tif")
    if not (output / "analysis_subgrid.tif").is_file():
        raise FileNotFoundError("Frozen 2.5 m analysis subgrid missing")
    with netCDF4.Dataset(reference / "model/sfincs.nc") as original, netCDF4.Dataset(
            reference / "model/sfincs_subgrid.nc") as table:
        original_rows = np.asarray(original["n"][:]) - 1
        original_cols = np.asarray(original["m"][:]) - 1
        bed = np.full(mask.shape, np.nan, dtype=np.float32)
        bed[original_rows, original_cols] = np.asarray(table["z_zmin"][:])
    np.savez_compressed(output / "face_mapping.npz", basis_face=lookup, basis_zmin=bed)
    manifest["coarsening"] = {
        "model": kind, "parents_sha256": hashlib.sha256(parents_file.read_bytes()).hexdigest(),
        "merged_parents": int(parents.sum()), "faces": native_cells,
        "active_faces": int(np.count_nonzero(masks)), "subgrid_links": native_links,
        "reference_area_m2": int(np.count_nonzero(mask)) * grid.dx**2,
        "coarse_area_m2": int(parents.sum()) * (2 * grid.dx)**2,
        "subgrid_pixel_m": {"30m": 2.5, "60m": 5.0},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest["coarsening"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("parents", type=Path)
    parser.add_argument("kind", choices=("mixed", "simple", "elevation", "balanced"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.reference.resolve(), args.parents, args.kind, args.output), indent=2), flush=True)


if __name__ == "__main__":
    main()
