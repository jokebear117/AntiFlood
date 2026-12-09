"""Pump facilities, inferred drainage zones and their links to the river receivers (§8.2).

Matching DS09 locations to DS10 records is exact after normalising spaces, brackets and the pump-station suffix;
there is no fuzzy matching. DS10 discharge fields carry no unit in the exported CSV, so they are never converted:
capacity comes from the DS11 district total split equally over the district's DS09 stations and is labelled as an
estimate. A facility without a known river, an intake cell or a river receiver stays inactive and is only shown.
"""

import csv
import io
import re
from pathlib import Path

import numpy as np

from .config import DESIGN_RAIN_MM_H, INTAKE_SEARCH_M, OUTFALL_SEARCH_M, ZONE_DH_DESIGN_MIN_M, ZONE_H_THRESHOLD_M

DS10_PATH = "raw/drainage/seoul_drainage_pump_inventory_OA-15794.csv"
SUFFIXES = ("빗물펌프장", "배수펌프장", "펌프장", "빗물펌프", "배수장")


def normalise(name):
    text = re.sub(r"[\s()\[\]（）]", "", name or "")
    for suffix in SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text


def _district(address):
    match = re.search(r"(\S+구)(?:\s|$)", address or "")
    return match.group(1) if match else None


def ds10_records(dataset):
    path = Path(dataset) / DS10_PATH
    if not path.is_file():
        return []
    rows = list(csv.DictReader(io.StringIO(path.read_bytes().decode("cp949"))))
    out = []
    for row in rows:
        out.append({
            "key": (normalise(row["시설물명"]), _district(row["상세주소"] or row["주소"])),
            "name": row["시설물명"], "river": row["하천명"].strip() or None,
            "plan_year": row["수립년도"], "max_discharge_raw": row["배수장_최대배수량"],
            "basin_area_raw": row["유역면적"],
        })
    return out


def facilities(dataset):
    """One entry per DS09 station with match status, river name and the DS11-based capacity estimate."""
    from .. import drainage as legacy

    stations = legacy.pump_stations(Path(dataset))
    index = {}
    for record in ds10_records(dataset):
        index.setdefault(record["key"], []).append(record)
    result = []
    for number, station in enumerate(stations, start=1):
        key = (normalise(station["name"]), station["district"])
        matches = index.get(key, [])
        rivers = sorted({m["river"] for m in matches if m["river"]})
        status = "matched" if len(rivers) == 1 else ("conflict" if len(rivers) > 1 else "unmatched")
        q = None
        area = None
        if station["capacity_m3_min"] is not None:
            q = station["capacity_m3_min"] / 60 / station["stations_in_district"]
            area = station["area_ha"] * 10_000 / station["stations_in_district"]
        result.append({
            "id": f"pump_{number:03d}", "name": station["name"], "district": station["district"],
            "x": station["x"], "y": station["y"], "ds10_status": status, "river": rivers[0] if status == "matched" else None,
            "q_max_m3s": q, "q_source": "DS11 district total / stations in district (2014, estimate)" if q else "unknown",
            "zone_area_cap_m2": area, "area_source": "DS11 district pump area / stations (estimate)" if area else "unknown",
            "ds10_discharge_raw": [m["max_discharge_raw"] for m in matches],
            "ds10_note": "DS10 discharge not converted: unit not stated in the exported CSV",
        })
    return result


def link(facility_list, grid, cell_xy, land, receivers, receiver_river, elevation, district_of=None, basins=None):
    """Attach intake and outfall cells; build non-overlapping inferred zones. Inactive facilities get a reason.

    cell_xy: (n, 2) centres of candidate cells (flattened grid order), land: bool (n,), receivers: bool (n,),
    receiver_river: (n,) object river name or None, elevation: (n,) cell bed level, district_of: (n,) district name,
    basins: optional (n,) id of the DEM drainage basin each cell drains to.
    """
    x, y = cell_xy[:, 0], cell_xy[:, 1]
    taken = np.zeros(len(x), dtype=bool)
    links = []
    for item in facility_list:
        entry = dict(item, active=False, reason=None, intake=None, outfall=None, outfall_type=None, zone_cells=None)
        d = np.hypot(x - item["x"], y - item["y"])
        candidates = np.nonzero(land & (d <= INTAKE_SEARCH_M) & ~taken)[0]
        if not len(candidates):
            entry["reason"] = "no active land cell within 90 m"
            links.append(entry)
            continue
        order = np.lexsort((candidates, elevation[candidates], d[candidates]))
        intake = int(candidates[order[0]])
        if item["river"] is None:
            entry["reason"] = f"river of the facility unknown (DS10 {item['ds10_status']})"
            links.append(entry)
            continue
        river_cells = np.nonzero(receivers & (receiver_river == item["river"]) & (d <= OUTFALL_SEARCH_M))[0]
        if not len(river_cells):
            entry["reason"] = f"no active receiver of {item['river']} within 500 m"
            links.append(entry)
            continue
        outfall = int(river_cells[np.argmin(d[river_cells])])
        if item["q_max_m3s"] is None:
            entry["reason"] = "capacity unknown"
            links.append(entry)
            continue
        entry.update(active=True, intake=intake, outfall=outfall, outfall_type="inferred_outfall")
        taken[intake] = True
        links.append(entry)
    # Zones: nearest-first, non-overlapping, same district and drainage basin, capped by the facility area.
    active = [e for e in links if e["active"]]
    if active:
        pairs = []
        for k, entry in enumerate(active):
            d = np.hypot(x - entry["x"], y - entry["y"])
            ok = land & ~taken
            if district_of is not None:
                ok &= district_of == entry["district"]
            if basins is not None:
                ok &= basins == basins[entry["intake"]]
            cells = np.nonzero(ok)[0]
            pairs.append(np.stack([d[cells], np.full(len(cells), k), cells]))
        allpairs = np.concatenate(pairs, axis=1)
        allpairs = allpairs[:, np.lexsort((allpairs[2], allpairs[1], allpairs[0]))]
        owner = np.full(len(x), -1)
        area = np.zeros(len(active))
        cap = np.array([e["zone_area_cap_m2"] or 0.0 for e in active])
        for _, k, c in allpairs.T:
            k, c = int(k), int(c)
            if owner[c] < 0 and area[k] < cap[k]:
                owner[c] = k
                area[k] += grid.dx * grid.dx
        for k, entry in enumerate(active):
            cells = np.nonzero(owner == k)[0]
            entry["zone_cells"] = cells
            entry["zone_area_m2"] = float(len(cells) * grid.dx * grid.dx)
            entry["zone_q_max_m3s"] = min(entry["q_max_m3s"], entry["zone_area_m2"] * DESIGN_RAIN_MM_H / 1000 / 3600)
            entry["h_threshold"] = ZONE_H_THRESHOLD_M
            entry["dh_design_min"] = ZONE_DH_DESIGN_MIN_M
            if not len(cells):
                entry["zone_status"] = "empty zone, disabled"
    return links


def zone_polygon(cells, grid, flat_cols):
    """Outline of a zone as the union of its cells, as one exterior ring per connected part (tekal needs rings)."""
    from shapely.geometry import box
    from shapely.ops import unary_union

    rows, cols = np.divmod(cells, flat_cols)
    shapes = [box(grid.x0 + c * grid.dx, grid.y0 + r * grid.dx, grid.x0 + (c + 1) * grid.dx, grid.y0 + (r + 1) * grid.dx)
              for r, c in zip(rows, cols)]
    union = unary_union(shapes)
    parts = list(union.geoms) if hasattr(union, "geoms") else [union]
    return [np.asarray(part.exterior.coords) for part in parts]
