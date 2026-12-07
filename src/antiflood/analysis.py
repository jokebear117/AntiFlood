"""Shared access to one saved run for the analysis layer and the map API.

Opens a stored run lazily, resolves spatial regions and stored times, builds per-region tables and time series for the
dashboard panels, compares two runs, and records an approved simulation proposal. The planned analysis itself lives in
analysis_plan, analysis_executor and metrics.
"""

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import math
import re
from threading import Lock

import numpy as np
from rasterio import Affine
from rasterio.features import geometry_mask
from rasterio.warp import transform

from . import comparison, drainage, history, regions
from .data import CELL_M, read_elevation, terrain_current
from .simulation import BLOCK_CELLS, block_ids
from .stream import WINDOW_INTERVALS

KST = timezone(timedelta(hours=9))
CELL_AREA_M2 = CELL_M ** 2
FLOOD_M = comparison.FLOOD_THRESHOLD_M
MAX_BLOCK_IDS = 40
MAX_RADIUS_M = 3000
# Same presets as the dashboard's area selector (WGS84 west, south, east, north).
PRESETS = {
    "seoul": ("서울 전역", (126.75, 37.42, 127.20, 37.71)),
    "gangnam": ("강남역 주변", (127.005, 37.470, 127.065, 37.535)),
    "yeouido": ("여의도 주변", (126.90, 37.515, 126.945, 37.545)),
    "mapo": ("마포 주변", (126.90, 37.545, 126.95, 37.58)),
    "songpa": ("송파 주변", (127.075, 37.49, 127.13, 37.53)),
}
RUN_PREFIX = re.compile(r"[0-9a-f]{6,32}")


class AnalysisError(ValueError):
    """A tool request that cannot be answered from the stored data; the message goes back to the agent."""


def number(value, digits=4):
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    if value == 0:
        return 0.0
    return float(f"{value:.{digits}g}")


def kst(time_text):
    return datetime.fromisoformat(time_text.replace("Z", "+00:00")).astimezone(KST).strftime("%m-%d %H:%M KST")


def parse_time(text):
    try:
        value = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise AnalysisError("시각은 ISO 8601 형식(예: 2022-08-08T21:00+09:00)으로 지정해 주세요.") from exc
    return value.replace(tzinfo=KST) if value.tzinfo is None else value


def choice(value, allowed, name):
    if value not in allowed:
        raise AnalysisError(f"{name}은(는) {', '.join(map(str, allowed))} 중 하나여야 합니다.")
    return value


def bounded(value, low, high, name, default=None):
    if value is None:
        return default
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise AnalysisError(f"{name}은(는) 숫자여야 합니다.") from exc
    if not (math.isfinite(value) and low <= value <= high):
        raise AnalysisError(f"{name}은(는) {low}~{high} 범위여야 합니다.")
    return value


@lru_cache(maxsize=2)
def _elevation(dataset, grid_transform, shape, crs):
    values = np.full(shape, np.nan)
    read_elevation(dataset, values, Affine(*grid_transform), crs)
    values.setflags(write=False)
    return values


@lru_cache(maxsize=4)
def _blocks(valid_bytes, shape, size):
    valid = np.frombuffer(valid_bytes, dtype=bool).reshape(shape)
    rows, cols, raw, block_cols = block_ids(valid, size)
    ids, index = np.unique(raw, return_inverse=True)
    cell_block = np.full(shape, -1, dtype=np.int32)
    cell_block[rows, cols] = index.ravel()
    return ids, cell_block, block_cols


class Region:
    def __init__(self, mask, label, kind, detail=None):
        self.mask = mask
        self.label = label
        self.kind = kind
        self.detail = detail or {}
        self.cells = int(mask.sum())
        if not self.cells:
            raise AnalysisError(f"{label}에는 계산 범위 안의 유효 격자가 없습니다.")

    def describe(self, run):
        rows, cols = np.nonzero(self.mask)
        lon, lat = run.lonlat((rows.mean() + .5, cols.mean() + .5))
        return {"label": self.label, "type": self.kind, "cells": self.cells,
                "area_km2": number(self.cells * CELL_AREA_M2 / 1e6), "center": [round(lon, 5), round(lat, 5)],
                **self.detail}


class RunData:
    """One saved run, read lazily. The frame list is fixed when the analysis starts."""

    def __init__(self, root, dataset, run_id):
        self.root = root
        self.dataset = dataset
        self.id = run_id
        self.directory = history.run_directory(root, run_id)
        self.info, self.frames = history.read_run(root, run_id)
        if not (self.directory / "valid.npy").is_file():
            raise AnalysisError("이전 형식의 실행이라 영역 마스크가 없어 분석할 수 없습니다.")
        self.valid = np.load(self.directory / "valid.npy")
        meta = self.info["map"]
        self.affine = Affine(*meta["grid_transform"])
        self.crs = meta.get("grid_crs", "EPSG:5181")
        self.mode = self.info.get("mode")
        self.times = [frame["time"] for frame in self.frames]
        self._cache = {}

    @property
    def seoul(self):
        return self.cached("seoul", lambda: regions.seoul_cells(self.valid, self.affine, self.crs))

    def label(self):
        bounds = tuple(self.info["map"]["bounds"])
        area = next((name for name, preset in PRESETS.values() if np.allclose(preset, bounds, atol=1e-5)), "사용자 지정 범위")
        mode = {"reference": "Reference", "optimized": "Optimized"}.get(self.mode, "이전 알고리즘")
        return f"{area} / {mode} ({self.id[:6]})"

    def stem(self, index):
        return self.frames[index]["id"][-5:]

    def cached(self, key, load):
        if key not in self._cache:
            self._cache[key] = load()
        return self._cache[key]

    def depth(self, index):
        return self.cached(("depth", index), lambda: history.load_depth(self.directory, self.stem(index)))

    def maximum(self):
        path = self.directory / "maximum.npz"
        if not path.is_file():
            raise AnalysisError("사건 최대 수심은 모든 구간을 완료한 실행에만 저장됩니다. 시각별 수심을 사용해 주세요.")
        return self.cached("maximum", lambda: np.load(path)["depth"])

    def block_state(self, index):
        def load():
            with np.load(self.directory / f"{self.stem(index)}.npz") as arrays:
                if "block_state" not in arrays:
                    raise AnalysisError("이 실행에는 Block 상태 기록이 없습니다. Optimized 실행에서만 제공됩니다.")
                return arrays["block_state"]
        return self.cached(("block_state", index), load)

    def elevation(self):
        if not terrain_current(self.info):
            raise AnalysisError("이 실행은 이전 지형 처리 버전으로 계산되어 현재 표고와 함께 집계할 수 없습니다.")
        meta = self.info["map"]
        return _elevation(self.dataset, tuple(meta["grid_transform"]), self.valid.shape, self.crs)

    def drainage(self):
        def load():
            path = self.directory / "drainage.npz"
            if not path.is_file():
                raise AnalysisError("이 실행에는 배수능력 배열이 저장되지 않았습니다.")
            with np.load(path) as arrays:
                return arrays["rate"], arrays["source"]
        return self.cached("drainage", load)

    def gauge_map(self):
        return self.cached("gauge_map", lambda: np.load(self.directory / "gauge_map.npy"))

    def persistence(self):
        """Per-cell flood duration counts: the stream consumer's exact counters if saved, else one pass over frames."""
        def load():
            path = self.directory / "persistence.npz"
            if path.is_file():
                with np.load(path) as arrays:
                    return {"wet": arrays["wet_intervals"].astype(np.float64),
                            "after_rain": arrays["after_rain_intervals"].astype(np.float64),
                            "gauge_rain_mm": arrays["gauge_rain_mm"], "intervals": int(arrays["intervals"]),
                            "hours_per_count": float(arrays["interval_seconds"]) / 3600,
                            "source": "스트림 수신기의 증분 카운터(모든 계산 구간)"}
            every = int(self.info.get("save_every") or 1)
            gauges = self.gauge_map()
            known = gauges >= 0
            wet = np.zeros(self.valid.shape)
            after = np.zeros(self.valid.shape)
            rain = np.zeros(len(self.info["gauges"]))
            for i, frame in enumerate(self.frames):
                depth = np.asarray(self.depth(i))
                self._cache.pop(("depth", i), None)
                if "sliding_mm" not in frame:
                    raise AnalysisError("이 실행에는 Sliding Window 강우가 저장되지 않아 강우 종료 후 침수를 셀 수 없습니다.")
                flooded = depth >= FLOOD_M
                dry = np.zeros_like(flooded)
                # Same rule as the stream counter: no dry call until six observed intervals fill the window.
                if (i + 1) * every >= WINDOW_INTERVALS:
                    dry[known] = np.asarray(frame["sliding_mm"])[gauges[known]] == 0
                wet += flooded
                after += flooded & dry
                rain += frame["rain_interval_mm"]
            return {"wet": wet, "after_rain": after, "gauge_rain_mm": rain if every == 1 else None,
                    "intervals": len(self.frames), "hours_per_count": 600 * every / 3600,
                    "source": "저장 프레임을 한 번씩 읽은 집계" + ("" if every == 1 else f"({every}구간마다 저장한 표본)")}
        return self.cached("persistence", load)

    @property
    def block_size(self):
        # Runs saved before the block size became a setting used 16x16 blocks.
        return int(self.info.get("block_cells") or BLOCK_CELLS)

    def blocks(self):
        return _blocks(self.valid.tobytes(), self.valid.shape, self.block_size)

    def lonlat(self, cell):
        x, y = self.affine * (cell[1], cell[0])
        lon, lat = transform(self.crs, "EPSG:4326", [x], [y])
        return lon[0], lat[0]

    def cell(self, lon, lat):
        x, y = transform("EPSG:4326", self.crs, [lon], [lat])
        col, row = (~self.affine) * (x[0], y[0])
        return int(np.floor(row)), int(np.floor(col))

    def reference(self):
        reference_id = self.info.get("reference_id")
        if not reference_id:
            raise AnalysisError("이 실행에는 연결된 Reference 실행이 없습니다.")
        return self.cached("reference", lambda: RunData(self.root, self.dataset, reference_id))

    def block_geometry(self, index):
        ids, _, block_cols = self.blocks()
        block_row, block_col = divmod(int(ids[index]), block_cols)
        size = self.block_size
        corners = [(block_row * size + r, block_col * size + c)
                   for r, c in ((0, 0), (0, size), (size, size), (size, 0), (0, 0))]
        xs, ys = zip(*(self.affine * (c, r) for r, c in corners))
        lons, lats = transform(self.crs, "EPSG:4326", list(xs), list(ys))
        return {"type": "Polygon", "coordinates": [[[round(a, 6), round(b, 6)] for a, b in zip(lons, lats)]]}


class Session:
    """State of one analysis request: the fixed run, the dashboard context, results and chosen map actions."""

    def __init__(self, root, dataset, run_id, context):
        self.run = RunData(root, dataset, run_id)
        self.context = context
        self.frame_index = None
        frame_id = context.get("frame_id")
        if frame_id:
            self.frame_index = next((i for i, frame in enumerate(self.run.frames)
                                     if frame["id"] == frame_id or frame.get("reference_frame_id") == frame_id), None)
        self.proposal = None


    # Time and region resolution -------------------------------------------------------------

    def frame(self, spec, allow_maximum=True):
        """Return a frame index, or "event_maximum"."""
        frames = self.run.frames
        if not frames:
            raise AnalysisError("이 실행에는 저장된 시각이 없습니다.")
        if spec is None:
            spec = {"type": "current"}
        if isinstance(spec, str):
            spec = {"type": spec}
        if not isinstance(spec, dict):
            raise AnalysisError("시각은 {\"type\": ...} 형태로 지정해 주세요.")
        kind = spec.get("type", "index" if "index" in spec else "time" if "time" in spec else "current")
        if kind == "event_maximum":
            if not allow_maximum:
                raise AnalysisError("이 분석에는 특정 저장 시각이 필요합니다.")
            return "event_maximum"
        if kind == "current":
            return self.frame_index if self.frame_index is not None else len(frames) - 1
        if kind in ("last", "latest"):
            return len(frames) - 1
        if kind == "first":
            return 0
        if kind == "index":
            index = spec.get("index")
            if not isinstance(index, int) or not 0 <= index < len(frames):
                raise AnalysisError(f"프레임 번호는 0~{len(frames) - 1} 정수입니다.")
            return index
        if kind == "time":
            target = parse_time(spec.get("time"))
            gaps = [abs((parse_time(t) - target).total_seconds()) for t in self.run.times]
            index = int(np.argmin(gaps))
            if gaps[index] > 600:
                raise AnalysisError(f"저장 시각 범위({kst(self.run.times[0])} ~ {kst(self.run.times[-1])}) 밖입니다.")
            return index
        raise AnalysisError("시각 type은 current, last, first, index, time, event_maximum 중 하나입니다.")

    def frame_range(self, spec):
        last = len(self.run.frames) - 1
        if spec is None or spec == "full_event" or (isinstance(spec, dict) and spec.get("type", "full_event") == "full_event"):
            return 0, last
        if not isinstance(spec, dict):
            raise AnalysisError("시간 범위는 {\"type\": \"full_event\"} 또는 {\"type\": \"range\", \"start\": ..., \"end\": ...}입니다.")
        start = self.frame(spec.get("start", {"type": "first"}), False)
        end = self.frame(spec.get("end", {"type": "last"}), False)
        if start > end:
            raise AnalysisError("시간 범위의 시작이 끝보다 늦습니다.")
        return start, end

    def time_label(self, index):
        if index == "event_maximum":
            return "사건 기간 최대값"
        return f"{kst(self.run.times[index])} (프레임 {index})"

    def region(self, spec):
        run = self.run
        if spec is None:
            spec = {"type": "all"}
        if isinstance(spec, str):
            spec = {"type": spec}
        if not isinstance(spec, dict):
            raise AnalysisError("공간 범위는 {\"type\": ...} 형태로 지정해 주세요.")
        kind = spec.get("type", "all")
        valid = run.seoul
        if kind == "current_selection":
            point = self.context.get("point")
            if not point:
                raise AnalysisError("지도에서 선택한 지점이 없습니다. 사용자가 지도에서 지점을 먼저 선택해야 합니다.")
            return self.region({"type": "point", "lon": point[0], "lat": point[1],
                                "radius_m": spec.get("radius_m", 300), "label": "선택 지점"})
        if kind == "current_view":
            bounds = self.context.get("view_bounds")
            if not bounds:
                raise AnalysisError("현재 지도 화면 범위가 전달되지 않았습니다.")
            return self.region({"type": "bbox", "bounds": bounds, "label": "현재 지도 화면"})
        if kind == "current_region":
            selected = self.context.get("region")
            if selected:
                return self.region({"type": selected["level"], "code": selected["code"]})
            bounds = self.context.get("selection_bounds")
            if bounds:
                return self.region({"type": "bbox", "bounds": bounds, "label": "지도에서 선택한 영역"})
            raise AnalysisError("지도에서 선택한 행정구역이나 영역이 없습니다. 탐색 패널에서 구, 동 또는 영역을 먼저 선택해야 합니다.")
        if kind in regions.LEVELS:
            return admin_region(run, kind, spec)
        if kind in ("all", "seoul"):
            return Region(valid, "서울시(계산 범위 안)", "seoul")
        if kind == "preset":
            name = choice(spec.get("name"), tuple(PRESETS), "프리셋 이름")
            label, bounds = PRESETS[name]
            if name == "seoul":
                return Region(valid, label, "preset", {"preset": name})
            region = self.region({"type": "bbox", "bounds": bounds, "label": label})
            region.kind, region.detail = "preset", {"preset": name}
            return region
        if kind == "bbox":
            bounds = spec.get("bounds")
            if not (isinstance(bounds, (list, tuple)) and len(bounds) == 4):
                raise AnalysisError("bbox는 [서경, 남위, 동경, 북위] 네 숫자입니다.")
            west, south, east, north = (bounded(v, -180, 180, "bbox 좌표") for v in bounds)
            label = spec.get("label") or f"범위 {west:.3f}~{east:.3f}°E, {south:.3f}~{north:.3f}°N"
            return Region(bbox_mask(run, (west, south, east, north)), label, "bbox", {"bounds": [west, south, east, north]})
        if kind == "point":
            lon = bounded(spec.get("lon"), 126.6, 127.3, "경도")
            lat = bounded(spec.get("lat"), 37.3, 37.8, "위도")
            if lon is None or lat is None:
                raise AnalysisError("지점에는 lon과 lat이 필요합니다.")
            radius = bounded(spec.get("radius_m"), 0, MAX_RADIUS_M, "반경(m)", 0)
            row, col = run.cell(lon, lat)
            if not (0 <= row < valid.shape[0] and 0 <= col < valid.shape[1] and valid[row, col]):
                raise AnalysisError("이 지점은 이 실행의 계산 범위 밖입니다.")
            reach = int(radius // CELL_M) + 1
            rows, cols = np.ogrid[max(0, row - reach):row + reach + 1, max(0, col - reach):col + reach + 1]
            near = ((rows - row) ** 2 + (cols - col) ** 2) * CELL_AREA_M2 <= radius ** 2
            mask = np.zeros_like(valid)
            mask[max(0, row - reach):row + reach + 1, max(0, col - reach):col + reach + 1] = near
            label = spec.get("label") or "지점"
            return Region(mask & valid, f"{label} 반경 {radius:g}m" if radius else f"{label}(30m 셀)", "point",
                          {"lon": lon, "lat": lat, "radius_m": radius, "cell": [row, col]})
        if kind == "block":
            ids = spec.get("ids", [spec["id"]] if "id" in spec else None)
            _, cell_block, _ = run.blocks()
            count = int(cell_block.max()) + 1
            if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_BLOCK_IDS
                    or not all(isinstance(i, int) and 0 <= i < count for i in ids)):
                raise AnalysisError(f"Block id는 0~{count - 1} 정수 1~{MAX_BLOCK_IDS}개입니다.")
            label = spec.get("label") or ("Block " + ", ".join(map(str, ids[:5])) + (" 외" if len(ids) > 5 else ""))
            return Region(np.isin(cell_block, ids) & valid, label, "block", {"block_ids": ids})
        raise AnalysisError("공간 범위 type은 all, preset, district, dong, bbox, point, block, current_selection, "
                            "current_region, current_view 중 하나입니다.")

    # Variables -------------------------------------------------------------------------------


    def region_gauges(self, region):
        gauges = self.run.gauge_map()[region.mask]
        return np.bincount(gauges, minlength=len(self.run.info["gauges"]))


def bbox_mask(run, bounds):
    """Valid cells whose centers lie in a WGS84 rectangle, with its edges densified for the projection."""
    west, south, east, north = bounds
    if not (126.6 <= west < east <= 127.3 and 37.3 <= south < north <= 37.8):
        raise AnalysisError("bbox는 서울 주변(126.6~127.3°E, 37.3~37.8°N)의 유효한 범위여야 합니다.")
    steps = np.linspace(0, 1, 21)
    ring = ([(west + (east - west) * t, south) for t in steps] + [(east, south + (north - south) * t) for t in steps]
            + [(east - (east - west) * t, north) for t in steps] + [(west, north - (north - south) * t) for t in steps])
    xs, ys = transform("EPSG:4326", run.crs, [p[0] for p in ring], [p[1] for p in ring])
    inside = geometry_mask([{"type": "Polygon", "coordinates": [list(zip(xs, ys))]}], out_shape=run.valid.shape,
                           transform=run.affine, invert=True)
    return inside & run.seoul


# Administrative regions --------------------------------------------------------------------------

def admin_region(run, level, spec):
    """Resolve a district or dong by code or Korean name against the server's boundary list."""
    catalog = regions.catalog()
    try:
        if spec.get("code"):
            _, item = catalog.get(level, spec["code"])
        else:
            level, item = catalog.find(spec.get("name"), level, spec.get("district"))
    except KeyError as exc:
        raise AnalysisError(exc.args[0]) from exc
    mask = regions.region_mask(run, level, item["code"])
    label = item["name"] if level == "district" else f"{item['district_name']} {item['name']}"
    detail = {"level": level, "code": item["code"], "district_code": item["district_code"],
              "coverage": coverage(int(mask.sum()), item["area_m2"])}
    return Region(mask, label, level, detail)


def coverage(cells, area_m2):
    return number(min(1.0, cells * CELL_AREA_M2 / area_m2), 3) if area_m2 else None


_GROUPINGS = OrderedDict()
_SERIES = OrderedDict()
_REGION_LOCK = Lock()


def grouping(run, level):
    key = (str(run.directory), level)
    with _REGION_LOCK:
        if key not in _GROUPINGS:
            _GROUPINGS[key] = regions.Grouping(run, level)
            while len(_GROUPINGS) > 6:
                _GROUPINGS.popitem(last=False)
        return _GROUPINGS[key]


def frame_basis(run, when):
    if when == "event_maximum":
        return {"frame": "event_maximum", "frame_id": None, "time": None,
                "label": "사건 기간 셀별 최대 수심",
                "note": "사건 최대 수심 기준 면적은 한 번이라도 기준을 넘은 면적이며 동시에 침수된 면적이 아닙니다."}
    frame = run.frames[when]
    return {"frame": when, "frame_id": frame["id"], "time": frame["time"], "label": f"{kst(frame['time'])} 저장 시각",
            "note": "선택한 10분 저장 시각의 수심입니다."}


def region_table(run, level, when, threshold, district=None):
    """Statistics of every district or dong for one stored time or the event maximum, in catalog order."""
    group = grouping(run, level)
    depth = run.maximum() if when == "event_maximum" else run.depth(when)
    stats = group.depth(depth, threshold)
    frames = run.frames
    if when == "event_maximum":
        rain = group.rain(np.sum([f["rain_interval_mm"] for f in frames], axis=0))
        rain_label = "사건 누적 강우"
    else:
        rain = group.rain(frames[when]["rain_interval_mm"])
        rain_label = "10분 강우"
    try:
        rate, source = run.drainage()
        drain = group.mean(rate)
        pump = group.mean(source == drainage.PUMP)
    except AnalysisError:
        drain = pump = np.full(group.size, np.nan)
    rows = []
    for i, item in enumerate(group.items):
        if district and item["district_code"] != district:
            continue
        cells = int(group.cells[i])
        rows.append({
            "code": item["code"], "name": item["name"], "district_code": item["district_code"],
            "district_name": item["district_name"], "cells": cells, "coverage": coverage(cells, item["area_m2"]),
            "max_depth_m": regions.value(stats["max_depth_m"][i]), "mean_depth_m": regions.value(stats["mean_depth_m"][i]),
            "flooded_area_m2": regions.value(stats["flooded_area_m2"][i]) if cells else None,
            "flooded_share": regions.value(stats["flooded_share"][i]), "rain_mm": regions.value(rain[i]),
            "drainage_mean_mm_h": regions.value(drain[i]), "pump_limited_share": regions.value(pump[i], 3),
        })
    return {"level": level, "threshold_m": threshold, "basis": frame_basis(run, when), "rain_basis": rain_label,
            "units": {"max_depth_m": "m", "mean_depth_m": "m", "flooded_area_m2": "m2", "flooded_share": "ratio",
                      "rain_mm": "mm", "drainage_mean_mm_h": "mm/h", "coverage": "ratio"},
            "rows": rows}


def region_series(run, threshold):
    """One sequential pass over the frames; dong sums are combined into districts. Cached per run and threshold."""
    key = (str(run.directory), len(run.frames), threshold)
    with _REGION_LOCK:
        if key in _SERIES:
            return _SERIES[key]
    dong = grouping(run, "dong")
    n, size = len(run.frames), dong.size
    peak = np.full((n, size), np.nan)
    total = np.zeros((n, size))
    flooded = np.zeros((n, size))
    for i in range(n):
        values = np.asarray(run.depth(i))[dong.inside]
        run._cache.pop(("depth", i), None)
        row = np.full(size, -np.inf)
        np.maximum.at(row, dong.ids, values)
        peak[i] = row
        total[i] = np.bincount(dong.ids, weights=values, minlength=size)
        flooded[i] = np.bincount(dong.ids, weights=values >= threshold, minlength=size)
    rain_frames = np.array([f["rain_interval_mm"] for f in run.frames], dtype=np.float64)
    parent = regions.catalog().dong_parent
    district = grouping(run, "district")
    result = {}
    for level, group in (("district", district), ("dong", dong)):
        if level == "dong":
            level_peak, level_total, level_flooded = peak.copy(), total, flooded
        else:
            level_peak = np.stack([peak[:, parent == k].max(axis=1) for k in range(group.size)], axis=1)
            level_total = np.stack([total[:, parent == k].sum(axis=1) for k in range(group.size)], axis=1)
            level_flooded = np.stack([flooded[:, parent == k].sum(axis=1) for k in range(group.size)], axis=1)
        cells = np.maximum(group.cells, 1)
        empty = group.cells == 0
        level_peak[:, empty] = np.nan
        rain = (rain_frames @ group.gauge_counts.T) / cells if group.gauge_counts is not None else np.full_like(level_total, np.nan)
        result[level] = {"max_depth_m": level_peak, "mean_depth_m": level_total / cells,
                         "flooded_area_m2": level_flooded * CELL_AREA_M2, "flooded_share": level_flooded / cells,
                         "rain_mm": rain, "cells": group.cells}
    with _REGION_LOCK:
        _SERIES[key] = result
        while len(_SERIES) > 4:
            _SERIES.popitem(last=False)
    return result


def mask_series(run, mask, threshold):
    """Per-frame statistics of an arbitrary mask, such as a rectangle drawn on the map."""
    cells = int(mask.sum())
    if not cells:
        raise AnalysisError("선택 영역에 계산 범위 안의 유효 격자가 없습니다.")
    gauges = np.bincount(run.gauge_map()[mask], minlength=len(run.info["gauges"]))
    out = {"max_depth_m": [], "mean_depth_m": [], "flooded_area_m2": [], "flooded_share": [], "rain_mm": []}
    for i, frame in enumerate(run.frames):
        values = np.asarray(run.depth(i))[mask]
        run._cache.pop(("depth", i), None)
        flooded = int((values >= threshold).sum())
        out["max_depth_m"].append(float(values.max()))
        out["mean_depth_m"].append(float(values.mean()))
        out["flooded_area_m2"].append(flooded * CELL_AREA_M2)
        out["flooded_share"].append(flooded / cells)
        out["rain_mm"].append(float(np.dot(gauges, frame["rain_interval_mm"]) / cells))
    return out


def region_geometry(level, code):
    return regions.catalog().geometry(level, code)


# Statistics helpers ----------------------------------------------------------------------------


# Tools -----------------------------------------------------------------------------------------

def run_settings(info):
    """Calculation settings of a stored run. Stream consumer runs store no dashboard settings, so the same keys are
    read from the recorded grid and conditions."""
    settings = dict(info.get("settings") or {})
    grid = info.get("map") or {}
    conditions = info.get("conditions") or {}
    settings.setdefault("bounds", grid.get("bounds"))
    settings.setdefault("drainage", grid.get("drainage_source"))
    settings.setdefault("drain_mm_h", grid.get("default_drain_mm_h"))
    settings.setdefault("boundary", conditions.get("boundary"))
    settings.setdefault("threads", conditions.get("threads") or info.get("threads_requested"))
    settings.setdefault("drainage_scale", info.get("drainage_scale", (grid.get("drainage") or {}).get("drainage_scale", 1.0)))
    settings["block_cells"] = int(info.get("block_cells") or BLOCK_CELLS)
    return settings


def resolve_run(session, value):
    run = session.run
    if value in (None, "current"):
        return run
    if value == "reference":
        return run.reference()
    if not isinstance(value, str) or not RUN_PREFIX.fullmatch(value):
        raise AnalysisError("실행은 current, reference 또는 실행 ID(앞 6자 이상)로 지정해 주세요.")
    matches = [path.parent.name for path in run.root.glob(f"{value}*/run.json")]
    if len(matches) != 1:
        raise AnalysisError("실행 ID를 하나로 특정할 수 없습니다." if matches else "해당 실행 ID가 없습니다.")
    return run if matches[0] == run.id else RunData(run.root, run.dataset, matches[0])


def compare_runs(session, args):
    first = resolve_run(session, args.get("run_a", "current"))
    second = resolve_run(session, args.get("run_b", "reference" if first.info.get("reference_id") else None))
    if first.id == second.id:
        raise AnalysisError("서로 다른 두 실행을 지정해 주세요.")
    a, b = first.info, second.info
    keys = ("drainage", "drain_mm_h", "drainage_scale", "boundary", "threads", "block_cells")
    settings_a, settings_b = run_settings(a), run_settings(b)
    settings = {key: [settings_a.get(key), settings_b.get(key)] for key in keys}
    conditions = {
        "same_grid": a["map"]["grid_transform"] == b["map"]["grid_transform"] and a["map"]["grid_shape"] == b["map"]["grid_shape"],
        "same_scenario": (a["scenario"].get("start"), a["scenario"].get("end")) == (b["scenario"].get("start"), b["scenario"].get("end")),
        "same_bounds": a["map"]["bounds"] == b["map"]["bounds"],
        "different_settings": {key: pair for key, pair in settings.items() if pair[0] != pair[1]},
        "modes": [a.get("mode"), b.get("mode")],
    }
    result = {"run_a": {"run_id": first.id, "label": first.label(), "status": a.get("status")},
              "run_b": {"run_id": second.id, "label": second.label(), "status": b.get("status")},
              "conditions": conditions}
    if a.get("calculation_seconds") and b.get("calculation_seconds"):
        result["performance_a_vs_b"] = {
            "calculation_seconds": [number(a["calculation_seconds"]), number(b["calculation_seconds"])],
            "elapsed_seconds": [number(a.get("elapsed_seconds")), number(b.get("elapsed_seconds"))],
            "outflow_calls": [a.get("cumulative_cell_updates"), b.get("cumulative_cell_updates")],
            "physical_steps": [a.get("step_count"), b.get("step_count")],
            "step_weighted_active_block_ratio": [number(a.get("step_weighted_active_block_ratio", a.get("active_block_ratio")), 3),
                                                 number(b.get("step_weighted_active_block_ratio", b.get("active_block_ratio")), 3)],
            "time_reduction_vs_own_reference": [number((a.get("performance") or {}).get("time_reduction"), 3),
                                                number((b.get("performance") or {}).get("time_reduction"), 3)],
            "time_reduction_of_a_vs_b": number(1 - a["calculation_seconds"] / b["calculation_seconds"], 3),
        }
    common = sorted(set(first.times) & set(second.times))
    if not conditions["same_grid"] or not common:
        result["comparable"] = False
        result["reason"] = "격자가 다르거나 공통 저장 시각이 없어 격자별 수심 비교를 할 수 없습니다."
        result["summary"] = "격자 또는 시간축이 달라 수심을 직접 비교할 수 없음"
        return result
    result["comparable"] = True
    stored_equivalence = not args.get("region") and (a.get("reference_id") == second.id or b.get("reference_id") == first.id)
    if args.get("region"):
        spatial_session = session if session.run.id == first.id else Session(first.root, first.dataset, first.id, session.context)
        region = spatial_session.region(args["region"])
    elif stored_equivalence:
        region = Region(first.valid & second.valid, "계산 영역 전체", "all")
    else:
        region = Region(first.seoul & second.seoul, "서울시(공통 계산 범위 안)", "seoul")
    mask = region.mask & (first.valid & second.valid if stored_equivalence else first.seoul & second.seoul)
    if not mask.any():
        raise AnalysisError("두 실행의 선택 범위에 공통 유효 격자가 없습니다.")
    stored = [f["comparison"] for f in first.frames if (f.get("reference_frame_id") or "").startswith(second.id)
              and "comparison" in f] if region.kind == "all" else []
    if stored and len(stored) == len(first.frames):
        result["per_frame"] = {"source": "저장된 프레임별 비교", "frames": len(stored),
                               "max_rmse_m": number(max(c["rmse_m"] for c in stored)),
                               "max_abs_m": number(max(c["max_abs_m"] for c in stored)),
                               "min_iou": number(min((c["iou"] for c in stored if c["iou"] is not None), default=None))}
    else:
        index_a = {t: i for i, t in enumerate(first.times)}
        index_b = {t: i for i, t in enumerate(second.times)}
        picks = common if args.get("all_frames") else [common[i] for i in sorted({0, len(common) // 2, len(common) - 1})]
        worst = []
        for time in picks:
            stats_ = comparison.accuracy(second.depth(index_b[time]), first.depth(index_a[time]), mask)
            worst.append((time, stats_))
        result["per_frame"] = {"source": "다시 계산", "frames": len(worst),
                               "max_rmse_m": number(max(s["rmse_m"] for _, s in worst)),
                               "min_iou": number(min((s["iou"] for _, s in worst if s["iou"] is not None), default=None)),
                               "worst_time": kst(max(worst, key=lambda w: w[1]["rmse_m"])[0])}
    try:
        peak_a, peak_b = first.maximum(), second.maximum()
        flood_a, flood_b = (peak_a >= FLOOD_M) & mask, (peak_b >= FLOOD_M) & mask
        result["event_maximum"] = {
            "region": region.describe(first),
            **comparison.accuracy(peak_b, peak_a, mask),
            "flooded_area_m2": [number(flood_a.sum() * CELL_AREA_M2), number(flood_b.sum() * CELL_AREA_M2)],
            "max_depth_m": [number(peak_a[mask].max()), number(peak_b[mask].max())],
        }
        ids, cell_block, _ = first.blocks()
        change = np.bincount(cell_block[mask], weights=(flood_a[mask].astype(float) - flood_b[mask]), minlength=ids.size)
        order = np.argsort(-np.abs(change))[:5]
        result["event_maximum"]["largest_block_changes"] = [
            {"block_id": int(i), "flooded_area_change_m2": number(change[i] * CELL_AREA_M2)} for i in order if change[i]]
    except AnalysisError as exc:
        result["event_maximum"] = str(exc)
    result["note"] = "RMSE와 IoU는 두 계산 결과의 일치도이며 실제 침수 예측 정확도가 아닙니다."
    result["summary"] = (f"{first.id[:6]} vs {second.id[:6]}: 최대 RMSE {result['per_frame']['max_rmse_m']} m, "
                         f"최소 IoU {result['per_frame']['min_iou']}")
    return result


def flatten(coordinates):
    if coordinates and isinstance(coordinates[0], (int, float)):
        yield coordinates
        return
    for item in coordinates:
        yield from flatten(item)


def region_features(session, region):
    run = session.run
    if region.kind in regions.LEVELS:
        return [{"type": "Feature", "geometry": region_geometry(region.kind, region.detail["code"]),
                 "properties": {"label": region.label, "level": region.kind, "code": region.detail["code"]}}]
    if region.kind == "block":
        _, cell_block, _ = run.blocks()
        return [{"type": "Feature", "geometry": run.block_geometry(i), "properties": {"label": f"Block {i}"}}
                for i in region.detail["block_ids"]]
    rows, cols = np.nonzero(region.mask)
    corners = [(rows.min(), cols.min()), (rows.min(), cols.max() + 1), (rows.max() + 1, cols.max() + 1),
               (rows.max() + 1, cols.min()), (rows.min(), cols.min())]
    ring = [list(map(lambda v: round(v, 6), run.lonlat(c))) for c in corners]
    return [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]},
             "properties": {"label": region.label}}]


def propose_simulation(session, args):
    run = session.run
    if session.proposal:
        raise AnalysisError("이번 분석에서는 실험 제안을 한 번만 할 수 있습니다.")
    base = {key: value for key, value in run_settings(run.info).items()
            if key in ("bounds", "drain_mm_h", "threads", "boundary", "drainage", "drainage_scale")}
    changes = args.get("changes")
    if not isinstance(changes, dict) or not changes:
        raise AnalysisError("changes에 바꿀 조건(drainage, drain_mm_h, drainage_scale, boundary 중)을 지정해 주세요.")
    proposed = dict(base)
    for key, value in changes.items():
        if key == "drainage":
            proposed[key] = choice(value, ("facility", "uniform"), "drainage")
        elif key == "drain_mm_h":
            proposed[key] = bounded(value, 0, 500, "drain_mm_h")
        elif key == "drainage_scale":
            proposed[key] = bounded(value, 0.01, 1, "drainage_scale")
        elif key == "boundary":
            proposed[key] = choice(value, ("open", "closed"), "boundary")
        else:
            raise AnalysisError("현재 엔진에서 바꿀 수 있는 조건은 drainage, drain_mm_h, drainage_scale, boundary입니다. "
                                "강우 배율이나 지역별 배수 배율은 지원하지 않습니다.")
    if proposed.get("drainage_scale", 1) != 1 and proposed.get("drainage") != "facility":
        raise AnalysisError("drainage_scale은 시설 기반 배수(drainage=facility)에만 적용됩니다.")
    if proposed == base:
        raise AnalysisError("현재 실행과 같은 조건입니다.")
    scenario = run.info["scenario"]
    for path in sorted(run.root.glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        other = run_settings(info)
        if (info.get("status") == "completed" and info.get("mode") == "optimized"
                and (info["scenario"].get("start"), info["scenario"].get("end")) == (scenario.get("start"), scenario.get("end"))
                and other.get("bounds") == base.get("bounds")
                and all(other.get(k) == proposed.get(k) for k in ("drainage", "drain_mm_h", "drainage_scale", "boundary"))):
            return {"existing_run": path.parent.name,
                    "summary": f"같은 조건의 완료된 실행 {path.parent.name[:8]}이 있어 새 계산이 필요 없습니다.",
                    "next": "compare_runs(run_a=current, run_b=이 ID)로 비교하세요."}
    session.proposal = {
        "purpose": str(args.get("purpose", ""))[:200],
        "scenario_id": run.info["scenario"]["id"], "mode": "optimized",
        "settings": proposed, "base_run_id": run.id,
        "changed": {k: [base.get(k), proposed[k]] for k in changes},
        "kept": {k: base.get(k) for k in base if k not in changes},
        "cells": int(run.valid.sum()), "intervals": len(run.frames),
        "compare_metrics": [str(m)[:60] for m in (args.get("compare_metrics") or [])][:5],
    }
    result = {"status": "사용자 승인 대기", "proposal": session.proposal,
              "summary": "새 시뮬레이션 1개를 제안했습니다. 사용자가 승인해야 실행됩니다."}
    if run.info.get("stream_id"):
        # Stream runs have no dashboard scenario to restart; the same input is replayed from the command line.
        start, end = (datetime.fromisoformat(scenario[k].replace("Z", "+00:00")).astimezone(KST).strftime("%Y-%m-%dT%H:%M")
                      for k in ("start", "end"))
        result["command"] = (f"python -m antiflood.consumer --mode optimized --drainage-scale {proposed.get('drainage_scale', 1)} ; "
                             f"python -m antiflood.producer --start {start} --end {end} --speed 0")
        result["summary"] += " 스트림 실행이라 대시보드 대신 command의 두 명령으로 실행합니다."
    return result


