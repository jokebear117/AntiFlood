"""Pump facilities, approximate drainage zones and their outfalls into the river (§8.2).

This is an approximation without a sewer network: each zone drains through SFINCS urban drainage to the pump intake,
and the pump moves the water to an active water cell of its river. DS09 locations match DS10 register rows exactly
after normalising spaces, brackets and the pump-station suffix (no fuzzy matching); the district comes from the
DS10 street address, then the detailed address, and a row without a district matches only a name that occurs once
in DS09. DS10 states no unit for the maximum discharge and the rows mix m3/s and m3/min: each row takes the unit for
which discharge over its basin area is a design intensity between 5 and 200 mm/h (Daerim 2: 5.6 over 0.2 km2 is
101 mm/h in m3/s; Jungwha 2: 4340 over 2.7 km2 is 96 mm/h in m3/min). A row fitting neither is not used. Stations without a DS10 capacity share what is left of the DS11
district total after the DS10 capacities of that district, so the district capacity is never applied twice.
The river is the DS10 river, else the only named river with water within 500 m. A facility without a river, an
intake cell, an active water cell of its river within 500 m or a capacity stays inactive with its reason.

Virtual sump. A pump station collects its zone through sewers into a wet well below the street, but the intake is a
surface cell, often on the embankment and higher than the lowland it serves; SFINCS urban drainage drains a cell only
while its level is above the outfall level, so those lowlands kept their water. The intake cell is therefore a virtual
sump: its whole bed sits SUMP_MARGIN_M below the lowest pixel of its zone and of itself, a thin-dam ring closes its four
faces, and it receives no rain or roof runoff. Water enters it only from the zone and leaves only through the pump. Its
depth and storage are a numerical device, not the size of a real wet well, and its cells are left out of every flood
statistic and map.
"""

import csv
import io
import re
from collections import Counter
from pathlib import Path

import numpy as np

from .config import DESIGN_RAIN_MM_H, INTAKE_SEARCH_M, OUTFALL_SEARCH_M, ZONE_DH_DESIGN_MIN_M, ZONE_H_THRESHOLD_M

DS10_PATH = "raw/drainage/seoul_drainage_pump_inventory_OA-15794.csv"
SUFFIXES = ("빗물펌프장", "배수펌프장", "펌프장", "빗물펌프", "배수장")
RECORDED = "DS10 register maximum discharge (unit judged from the design intensity)"
DESIGN_RATE_MM_H = (5.0, 200.0)
ESTIMATED = "DS11 district total minus DS10 capacities, split over the remaining stations (2014, estimate)"


SUMP_MARGIN_M = ZONE_DH_DESIGN_MIN_M  # bed below the lowest zone pixel: the smallest head SFINCS designs a zone for


def sump_bed(zone_minimum, intake_minimum):
    """Bed of the virtual sump: just below the lowest pixel of the zone and of the intake cell itself."""
    return float(min(zone_minimum, intake_minimum)) - SUMP_MARGIN_M


def sump_ring(x, y, dx):
    """Closed thin-dam square around a cell centre; it cuts the four links to the neighbouring cells."""
    h = 0.25 * dx
    return np.array([[x - h, y - h], [x + h, y - h], [x + h, y + h], [x - h, y + h], [x - h, y - h]])


def normalise(name):
    text = re.sub(r"[\s()\[\]（）]", "", name or "")
    for suffix in SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text


def _district(*addresses):
    for address in addresses:
        match = re.search(r"(\S+구)(?:\s|$)", address or "")
        if match:
            return match.group(1)
    return None


def _number(text):
    try:
        value = float(str(text).replace(",", "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


def register_capacity(raw, basin_km2):
    """(m3/s, unit) from a DS10 discharge without a unit: the unit giving a plausible design intensity, else None."""
    if raw is None or basin_km2 is None:
        return None, None
    for unit, factor in (("m3/s", 1.0), ("m3/min", 1 / 60)):
        rate = raw * factor * 3.6e6 / (basin_km2 * 1e6)
        if DESIGN_RATE_MM_H[0] <= rate <= DESIGN_RATE_MM_H[1]:
            return raw * factor, unit
    return None, None


def ds10_records(dataset):
    path = Path(dataset) / DS10_PATH
    if not path.is_file():
        return []
    rows = list(csv.DictReader(io.StringIO(path.read_bytes().decode("cp949"))))
    out = []
    for row in rows:
        raw, basin = _number(row["배수장_최대배수량"]), _number(row["유역면적"])
        q, unit = register_capacity(raw, basin)
        out.append({
            "name": normalise(row["시설물명"]), "district": _district(row["주소"], row["상세주소"]),
            "register_name": row["시설물명"], "river": row["하천명"].strip() or None, "plan_year": row["수립년도"],
            "q_raw": raw, "q_m3s": q, "q_unit": unit, "basin_km2": basin,
        })
    return out


def facilities(dataset):
    """One entry per DS09 station: DS10 match, river name, capacity and zone area with their sources."""
    from .. import drainage as legacy

    stations = legacy.pump_stations(Path(dataset))
    by_name = {}
    for record in ds10_records(dataset):
        by_name.setdefault(record["name"], []).append(record)
    name_count = Counter(normalise(s["name"]) for s in stations)
    result = []
    for number, station in enumerate(stations, start=1):
        key = normalise(station["name"])
        matches = [m for m in by_name.get(key, [])
                   if m["district"] == station["district"] or (m["district"] is None and name_count[key] == 1)]
        rivers = sorted({m["river"] for m in matches if m["river"]})
        status = "matched" if matches and len(rivers) <= 1 else ("conflict" if matches else "unmatched")
        q = sorted({m["q_m3s"] for m in matches if m["q_m3s"]})
        basin = sorted({m["basin_km2"] for m in matches if m["q_m3s"]})
        result.append({
            "id": f"pump_{number:03d}", "name": station["name"], "district": station["district"],
            "x": station["x"], "y": station["y"], "ds10_status": status,
            "ds10_river": rivers[0] if status == "matched" and rivers else None, "ds10_rivers": rivers,
            "q_max_m3s": q[0] if status == "matched" and len(q) == 1 else None,
            "q_source": RECORDED if status == "matched" and len(q) == 1 else "unknown",
            "q_unit": sorted({m["q_unit"] for m in matches if m["q_unit"]}),
            "ds10_raw": [(m["q_raw"], m["basin_km2"]) for m in matches],
            "zone_area_cap_m2": basin[0] * 1e6 if status == "matched" and len(q) == 1 and len(basin) == 1 else None,
            "area_source": "DS10 register basin area" if status == "matched" and len(q) == 1 and len(basin) == 1
            else "unknown",
            "_district_total": station["capacity_m3_min"], "_district_area_ha": station["area_ha"],
        })
    # The DS11 district total covers every station of the district: the DS10 capacities come out of it first.
    for district in {f["district"] for f in result if f["district"]}:
        members = [f for f in result if f["district"] == district]
        total, area_ha = members[0]["_district_total"], members[0]["_district_area_ha"]
        if total is None:
            continue
        rest = [f for f in members if f["q_max_m3s"] is None]
        left = total / 60 - sum(f["q_max_m3s"] for f in members if f["q_max_m3s"] is not None)
        left_area = area_ha * 1e4 - sum(f["zone_area_cap_m2"] or 0.0 for f in members if f["q_max_m3s"] is not None)
        for f in rest:
            if left > 0:
                f.update(q_max_m3s=left / len(rest), q_source=ESTIMATED)
            else:
                f["q_source"] = "unknown: DS10 capacities already exceed the DS11 district total"
            if f["zone_area_cap_m2"] is None and left_area > 0:
                f.update(zone_area_cap_m2=left_area / len(rest), area_source="DS11 district area remainder (estimate)")
    for f in result:
        f.pop("_district_total")
        f.pop("_district_area_ha")
    return result


def link(facility_list, grid, cell_xy, land, water_name, outfall_ok, elevation, district_of=None, basins=None):
    """Resolve the river, attach intake and outfall cells; build non-overlapping zones. Inactive entries get a reason.

    cell_xy: (n, 2) centres (flattened grid order), land: bool (n,) active land cells, water_name: (n,) river name of
    every named water cell inside the domain (None elsewhere), outfall_ok: bool (n,) water cells that take part in the
    computation (msk=1), elevation: (n,) cell bed level, district_of: (n,) district name, basins: (n,) DEM basin id.
    """
    x, y = cell_xy[:, 0], cell_xy[:, 1]
    named = np.flatnonzero(water_name != None)  # noqa: E711 (object array)
    taken = np.zeros(len(x), dtype=bool)
    links = []
    for item in facility_list:
        entry = dict(item, active=False, reason=None, intake=None, outfall=None, outfall_type=None, zone_cells=None,
                     river=None, river_source=None)
        d = np.hypot(x - item["x"], y - item["y"])
        if item["ds10_status"] == "conflict":
            entry["reason"] = f"DS10 rows of this station name disagree on the river {item['ds10_rivers']}"
        elif item["ds10_river"]:
            entry.update(river=item["ds10_river"], river_source="DS10 register")
        else:
            near = sorted(set(water_name[named[d[named] <= OUTFALL_SEARCH_M]]))
            if len(near) == 1:
                entry.update(river=near[0], river_source="only named river with water within 500 m")
            else:
                entry["reason"] = (f"several rivers with water within 500 m {near}" if near
                                   else "no named river water within 500 m")
        if entry["river"] is None:
            links.append(entry)
            continue
        candidates = np.nonzero(land & (d <= INTAKE_SEARCH_M) & ~taken)[0]
        if not len(candidates):
            entry["reason"] = "no active land cell within 90 m"
            links.append(entry)
            continue
        order = np.lexsort((candidates, elevation[candidates], d[candidates]))
        intake = int(candidates[order[0]])
        river_cells = np.nonzero(outfall_ok & (water_name == entry["river"]) & (d <= OUTFALL_SEARCH_M))[0]
        if not len(river_cells):
            entry["reason"] = f"no active water cell of {entry['river']} within 500 m"
            links.append(entry)
            continue
        outfall = int(river_cells[np.argmin(d[river_cells])])
        if item["q_max_m3s"] is None:
            entry["reason"] = f"capacity unknown ({item['q_source']})"
            links.append(entry)
            continue
        entry.update(active=True, intake=intake, outfall=outfall, outfall_type="river_water_cell")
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
    """Outline of a zone as rings without holes, one per connected part (tekal cannot hold holes).

    A part with holes is written as one rectangle per row run instead: its exterior ring would also cover the cells
    in the holes, which belong to other zones, and SFINCS gives each cell to one zone only.
    """
    from shapely.geometry import box
    from shapely.ops import unary_union

    rows, cols = np.divmod(cells, flat_cols)
    shapes = [box(grid.x0 + c * grid.dx, grid.y0 + r * grid.dx, grid.x0 + (c + 1) * grid.dx, grid.y0 + (r + 1) * grid.dx)
              for r, c in zip(rows, cols)]
    union = unary_union(shapes)
    parts = list(union.geoms) if hasattr(union, "geoms") else [union]
    rings = []
    for part in parts:
        if not part.interiors:
            rings.append(np.asarray(part.exterior.coords))
            continue
        x0, y0, x1, y1 = part.bounds
        for r in range(int(round((y0 - grid.y0) / grid.dx)), int(round((y1 - grid.y0) / grid.dx))):
            strip = part.intersection(box(x0, grid.y0 + r * grid.dx, x1, grid.y0 + (r + 1) * grid.dx))
            pieces = list(strip.geoms) if hasattr(strip, "geoms") else [strip]
            rings += [np.asarray(p.exterior.coords) for p in pieces if p.geom_type == "Polygon" and p.area > 0]
    return rings
