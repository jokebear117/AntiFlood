"""Building obstacles on the 2.5 m detail grid (§5.3).

All detail arrays are north-up rasters aligned to the 30 m grid: a coarse cell (row, col) owns detail pixels
[row*S:(row+1)*S, col*S:(col+1)*S] with S = 12. Coarse outputs are north-up as well.
"""

import numpy as np
from scipy import ndimage

from .config import BUILDING_WALL_M, SUBGRID_PIXELS


def blocks(array, s=SUBGRID_PIXELS):
    ny, nx = array.shape[0] // s, array.shape[1] // s
    return array[: ny * s, : nx * s].reshape(ny, s, nx, s).swapaxes(1, 2)  # (ny, nx, s, s)


def physics_elevation(dtm, building):
    """Detail DEM for the engine: open ground keeps the DTM, building pixels get DTM + 6 m (a virtual wall)."""
    return np.where(building, dtm + BUILDING_WALL_M, dtm).astype(np.float32)


def coarse_summary(building, s=SUBGRID_PIXELS):
    """Building fraction, fully covered cells, and blocked east/south faces (north-up)."""
    b = blocks(building, s)
    fraction = b.mean(axis=(2, 3))
    full = b.all(axis=(2, 3))
    # Face between (r, c) and (r, c+1): the last column of the west cell and the first column of the east cell.
    east_pairs = b[:, :-1, :, -1] & b[:, 1:, :, 0]  # (ny, nx-1, s)
    south_pairs = b[:-1, :, -1, :] & b[1:, :, 0, :]  # (ny-1, nx, s)
    east_blocked = east_pairs.all(axis=2)
    south_blocked = south_pairs.all(axis=2)
    east_open = 1 - east_pairs.mean(axis=2)
    south_open = 1 - south_pairs.mean(axis=2)
    return {
        "building_fraction": fraction.astype(np.float32),
        "fully_covered": full,
        "east_blocked": east_blocked,
        "south_blocked": south_blocked,
        "east_open_fraction": east_open.astype(np.float32),
        "south_open_fraction": south_open.astype(np.float32),
    }


def thin_dam_lines(east_blocked, south_blocked, x_west, y_north, dx, active):
    """Two-point polylines on the shared edge of every fully blocked face between two cells that stay active."""
    lines = []
    rows, cols = np.nonzero(east_blocked & active[:, :-1] & active[:, 1:])
    for r, c in zip(rows, cols):
        x = x_west + (c + 1) * dx
        lines.append(np.array([[x, y_north - r * dx], [x, y_north - (r + 1) * dx]]))
    rows, cols = np.nonzero(south_blocked & active[:-1, :] & active[1:, :])
    for r, c in zip(rows, cols):
        y = y_north - (r + 1) * dx
        lines.append(np.array([[x_west + c * dx, y], [x_west + (c + 1) * dx, y]]))
    return lines


def connectivity_warning(building, s=SUBGRID_PIXELS):
    """True where separate 4-connected open components inside one cell touch different cell faces."""
    b = blocks(building, s)
    ny, nx = b.shape[:2]
    open_ = ~b.reshape(ny * nx, s, s)
    structure = np.zeros((3, 3, 3), dtype=bool)
    structure[1] = ndimage.generate_binary_structure(2, 1)  # connect only inside a cell
    labels, count = ndimage.label(open_, structure=structure)
    if count == 0:
        return np.zeros((ny, nx), dtype=bool)
    touched = np.zeros((count + 1, 4), dtype=bool)  # north, south, west, east
    for side, edge in enumerate((labels[:, 0, :], labels[:, -1, :], labels[:, :, 0], labels[:, :, -1])):
        touched[np.unique(edge), side] = True
    touched[0] = False
    owner = np.zeros(count + 1, dtype=np.int64)
    flat = labels.reshape(ny * nx, -1)
    cells = np.repeat(np.arange(ny * nx), s * s)
    owner[flat.ravel()] = cells
    touching = touched.any(axis=1)
    components = np.bincount(owner[1:][touching[1:]], minlength=ny * nx)
    faces = np.zeros((ny * nx, 4), dtype=bool)
    np.logical_or.at(faces, owner[1:][touching[1:]], touched[1:][touching[1:]])
    return ((components >= 2) & (faces.sum(axis=1) >= 2)).reshape(ny, nx)


def roof_transfers(building, ground_ok, s=SUBGRID_PIXELS, pixel_area=None):
    """Aggregate roof pixels by (source cell, target cell): each roof pixel drains to its nearest open pixel.

    ground_ok marks detail pixels that may receive water (open ground inside an active land cell). Distances are
    Euclidean on the detail grid; ties are resolved by scipy's fixed scan order. Returns flat north-up cell
    indices and areas; every roof pixel is counted exactly once.
    """
    pixel_area = pixel_area if pixel_area is not None else 1.0
    if not building.any():
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty, np.zeros(0)
    if not ground_ok.any():
        raise ValueError("no open ground pixel can receive roof runoff")
    _, (near_r, near_c) = ndimage.distance_transform_edt(~ground_ok, return_indices=True)
    rr, cc = np.nonzero(building)
    nx = building.shape[1] // s
    source = (rr // s) * nx + (cc // s)
    target = (near_r[rr, cc] // s) * nx + (near_c[rr, cc] // s)
    pairs, counts = np.unique(np.stack([source, target]), axis=1, return_counts=True)
    return pairs[0], pairs[1], counts * pixel_area
