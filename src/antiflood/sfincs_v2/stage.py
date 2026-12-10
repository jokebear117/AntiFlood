"""Observed river stage for the SFINCS water-level boundary (§7.2).

HRFCO 10-minute workbooks give stage (m) and EL.m per station. EL.m is used as is: it equals the station zero
elevation plus the stage. Each workbook's implied zero (EL.m - stage) must be constant and equal to the zero implied by
the station's other workbooks; a workbook that disagrees holds another station's values and is dropped (its rows
become missing). When every workbook agrees but differs from the 2026 DS06 zero, the zero changed after 2022 and EL.m
is kept with that difference recorded. EL.m and the reconstructed terrain are
both national orthometric heights (Incheon mean sea level); FABDEM (EGM2008) is never combined with stage.

Along one river the stage at a water cell is interpolated linearly between the two neighbouring stations in chainage
order, with the position measured as the along-channel (geodesic) distance through the river's water cells. Beyond
the last station of a river the end station's stage is held (flagged single_gauge_assumption). Rivers are never mixed.
Gaps of up to 20 minutes are filled linearly in time; longer gaps leave the series undefined there.
"""

import csv
import io
import re
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .config import CRS_EPSG, STAGE_MAX_GAP_S, raw_root

STEP = np.timedelta64(10, "m")
ZERO_CHECK_TOL_M = 0.015


def _dms(text):
    parts = [float(p) for p in re.findall(r"[\d.]+", text or "")]
    return parts[0] + parts[1] / 60 + parts[2] / 3600 if len(parts) == 3 else None


def station_info(dataset):
    path = raw_root(dataset) / "stage"
    files = sorted(path.glob("hrfco_wl_station_info_*.csv"))
    if not files:
        return {}
    raw = files[-1].read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        match = re.search(r"\(([^)]+)\)", row["관측소명칭"])
        if not match:
            continue
        name = match.group(1).strip()
        out.setdefault(name, []).append({
            "code": row["수위관측소코드"], "label": row["관측소명칭"], "river": row["하천명"].strip(),
            "lon": _dms(row["경도"]), "lat": _dms(row["위도"]), "zero_el_m": float(row["영점표고(이엘미터)"] or "nan"),
            "chainage_km": float(row["하구합류점거리(킬로미터)"] or "nan"), "tidal": row["조석영향"] == "Y",
            "metadata_year": row["년도"], "source_file": files[-1].name,
        })
    return out


def read_workbook(path):
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True)
    rows = list(wb.active.iter_rows(values_only=True))
    wb.close()
    header = next(i for i, r in enumerate(rows) if r and r[0] == "시간")
    columns = list(rows[header])
    i_time, i_stage, i_el = columns.index("시간"), columns.index("수위"), columns.index("해발수위")
    units = rows[header + 1]
    if "(m)" not in str(units[i_stage]) or "El.m" not in str(units[i_el]):
        raise ValueError(f"{path.name}: unexpected units {units}")
    out = []
    for r in rows[header + 2:]:
        if not r or not r[0]:
            continue
        text = str(r[0]).strip()
        day, clock = text.split(" ")
        hour, minute = (int(v) for v in clock.split(":"))
        t = datetime.fromisoformat(day) + timedelta(hours=hour, minutes=minute)  # "24:00" becomes the next day
        value = lambda v: float(v) if v not in (None, "-", "") else np.nan  # noqa: E731
        out.append((t, value(r[i_stage]), value(r[i_el])))
    return out


def observations(dataset):
    """{station: {"time": datetime64[m] (KST), "el": EL.m, "stage": m, "files": [...]}} from stage/observations."""
    folder = raw_root(dataset) / "stage" / "observations"
    groups = {}
    for path in sorted(folder.glob("*_10min.xlsx")):
        groups.setdefault(path.name.split("_")[0], []).append(path)
    out = {}
    for name, paths in groups.items():
        per_file = []
        for path in paths:
            records = read_workbook(path)
            zero = np.array([el - st for _, st, el in records if np.isfinite(st) and np.isfinite(el)])
            per_file.append({"file": path.name, "records": records, "rows": len(records),
                             "implied_zero_m": float(np.median(zero)) if len(zero) else None,
                             "zero_spread_m": float(zero.max() - zero.min()) if len(zero) else None})
        # The station's zero is the one most rows agree on; a workbook with another zero is another station's data.
        known = [f for f in per_file if f["implied_zero_m"] is not None]
        votes = {}
        for f in known:
            key = round(f["implied_zero_m"], 2)
            votes[key] = votes.get(key, 0) + f["rows"]
        station_zero = max(votes, key=votes.get) if votes else None
        rows = {}
        for f in per_file:
            bad = f["implied_zero_m"] is None or f["zero_spread_m"] > ZERO_CHECK_TOL_M or \
                abs(f["implied_zero_m"] - station_zero) > ZERO_CHECK_TOL_M
            f["used"] = not bad
            if bad:
                f["reason"] = "implied zero elevation differs from the station's other files: values of another station"
                continue
            for t, stage, el in f.pop("records"):
                if t in rows and np.isfinite(rows[t][1]) and np.isfinite(el) and abs(rows[t][1] - el) > 1e-6:
                    raise ValueError(f"{name}: two files disagree at {t}")
                rows[t] = (stage, el)
        for f in per_file:
            f.pop("records", None)
        times = np.array(sorted(rows), dtype="datetime64[m]")
        out[name] = {"time": times, "stage": np.array([rows[t.astype(datetime)][0] for t in times]),
                     "el": np.array([rows[t.astype(datetime)][1] for t in times]), "files": per_file,
                     "implied_zero_m": station_zero}
    return out


def regular(series, start, end):
    """EL.m on the 10-minute axis [start, end]; gaps up to STAGE_MAX_GAP_S filled linearly, longer gaps NaN."""
    axis = np.arange(np.datetime64(start, "m"), np.datetime64(end, "m") + STEP, STEP)
    t = series["time"]
    ok = np.isfinite(series["el"])
    t, v = t[ok], series["el"][ok]
    out = np.full(len(axis), np.nan)
    if not len(t):
        return axis, out
    idx = np.searchsorted(t, axis)
    exact = (idx < len(t)) & (t[np.minimum(idx, len(t) - 1)] == axis)
    out[exact] = v[idx[exact]]
    left = idx - 1
    inside = (~exact) & (left >= 0) & (idx < len(t))
    gap = (t[np.minimum(idx, len(t) - 1)] - t[np.maximum(left, 0)]).astype("timedelta64[s]").astype(float)
    fill = inside & (gap <= STAGE_MAX_GAP_S)
    frac = (axis - t[np.maximum(left, 0)]).astype("timedelta64[s]").astype(float) / np.where(gap > 0, gap, 1)
    out[fill] = (v[np.maximum(left, 0)] + frac * (v[np.minimum(idx, len(t) - 1)] - v[np.maximum(left, 0)]))[fill]
    return axis, out


def stations(dataset):
    """Stations that have observations, matched to DS06 by the exact name in brackets, with checks."""
    info = station_info(dataset)
    obs = observations(dataset)
    from pyproj import Transformer

    to_grid = Transformer.from_crs("EPSG:4326", f"EPSG:{CRS_EPSG}", always_xy=True)
    out = []
    for name, series in sorted(obs.items()):
        candidates = [m for m in info.get(name, []) if m["lon"] and m["lat"] and 124 < m["lon"] < 132]
        entry = {"name": name, "files": series["files"], "status": "matched", "series": series}
        if len(candidates) != 1:
            entry["status"] = f"metadata {'missing' if not candidates else 'ambiguous'}"
            out.append(entry)
            continue
        meta = candidates[0]
        x, y = to_grid.transform(meta["lon"], meta["lat"])
        entry.update({k: meta[k] for k in ("code", "label", "river", "zero_el_m", "chainage_km", "tidal",
                                           "metadata_year")}, x=x, y=y, implied_zero_2022_m=series["implied_zero_m"],
                     dropped_files=[f["file"] for f in series["files"] if not f["used"]],
                     first=str(series["time"][0]) if len(series["time"]) else None,
                     last=str(series["time"][-1]) if len(series["time"]) else None, records=int(len(series["time"])))
        entry["files"] = [f["file"] for f in series["files"]]
        if not len(series["time"]):
            entry["status"] = "no usable workbook"
        elif abs(series["implied_zero_m"] - meta["zero_el_m"]) > ZERO_CHECK_TOL_M:
            entry["zero_note"] = (f"EL.m implies a zero elevation of {series['implied_zero_m']:.3f} m in 2022; DS06 "
                                  f"({meta['metadata_year']}) gives {meta['zero_el_m']:.3f} m. EL.m is used as recorded.")
        out.append(entry)
    return out


def along_channel(cells_rc, river_cells_mask, sources_rc):
    """Geodesic distances (m) through the 8-connected cells of river_cells_mask from each source cell."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra

    rows, cols = np.nonzero(river_cells_mask)
    index = -np.ones(river_cells_mask.shape, dtype=np.int64)
    index[rows, cols] = np.arange(len(rows))
    a, b, w = [], [], []
    for dr, dc, length in ((0, 1, 30.0), (1, 0, 30.0), (1, 1, 42.43), (1, -1, 42.43)):
        r2, c2 = rows + dr, cols + dc
        ok = (r2 >= 0) & (r2 < river_cells_mask.shape[0]) & (c2 >= 0) & (c2 < river_cells_mask.shape[1])
        ok[ok] = river_cells_mask[r2[ok], c2[ok]]
        a.append(index[rows[ok], cols[ok]])
        b.append(index[r2[ok], c2[ok]])
        w.append(np.full(ok.sum(), length))
    a, b, w = np.concatenate(a), np.concatenate(b), np.concatenate(w)
    graph = coo_matrix((np.concatenate([w, w]), (np.concatenate([a, b]), np.concatenate([b, a]))),
                       shape=(len(rows), len(rows))).tocsr()
    src = [index[r, c] for r, c in sources_rc]
    dist = dijkstra(graph, indices=src)
    return dist[:, index[cells_rc[:, 0], cells_rc[:, 1]]]  # (stations, cells)


def interpolation(cells_rc, river_cells_mask, river_stations, grid):
    """Per cell: (i, j, w, flag) so that stage = (1-w)·s_i + w·s_j; stations sorted by chainage."""
    order = sorted(range(len(river_stations)), key=lambda k: river_stations[k]["chainage_km"])
    st = [river_stations[k] for k in order]
    north = grid.y0 + grid.ny * grid.dx
    rows, cols = np.nonzero(river_cells_mask)
    snapped = []
    for s in st:  # snap each station to the nearest cell of this river
        cr = (north - s["y"]) / grid.dx
        cc = (s["x"] - grid.x0) / grid.dx
        k = int(np.argmin((rows + 0.5 - cr) ** 2 + (cols + 0.5 - cc) ** 2))
        s["snap_distance_m"] = float(np.hypot(rows[k] + 0.5 - cr, cols[k] + 0.5 - cc) * grid.dx)
        snapped.append((rows[k], cols[k]))
    d = along_channel(cells_rc, river_cells_mask, snapped)
    n = len(cells_rc)
    i = np.zeros(n, dtype=np.int16)
    j = np.zeros(n, dtype=np.int16)
    w = np.zeros(n)
    flag = np.full(n, "single_gauge_assumption", dtype=object)
    if len(st) == 1:
        return [s["name"] for s in st], i, j, w, flag, st
    pair_len = [float(d[k, snapped_index(cells_rc, snapped[k + 1])]) for k in range(len(st) - 1)]
    excess = np.stack([d[k] + d[k + 1] - pair_len[k] for k in range(len(st) - 1)])  # (pairs, cells)
    best = np.argmin(excess, axis=0)
    rel = np.take_along_axis(excess, best[None], 0)[0] / np.array(pair_len)[best]
    between = rel < 0.15
    i[:] = best
    j[:] = best + 1
    w[:] = d[best, np.arange(n)] / np.maximum(d[best, np.arange(n)] + d[best + 1, np.arange(n)], 1e-9)
    flag[between] = "linear_between_gauges"
    # Outside every pair: hold the nearest end station.
    nearest = np.argmin(d, axis=0)
    hold = ~between
    i[hold] = nearest[hold]
    j[hold] = nearest[hold]
    w[hold] = 0.0
    unreachable = ~np.isfinite(d.min(axis=0))
    flag[unreachable] = "not_connected"
    return [s["name"] for s in st], i, j, w, flag, st


def snapped_index(cells_rc, rc):
    hit = np.nonzero((cells_rc[:, 0] == rc[0]) & (cells_rc[:, 1] == rc[1]))[0]
    return int(hit[0])
