"""Deterministic spatiotemporal analysis tools over one saved run, chosen and combined by the Solar agent.

Every number the agent reports comes from these functions. Tool results are compact JSON summaries; full
series and map geometry stay on the server as artifacts that the dashboard draws.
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
from .data import CELL_M, read_elevation
from .simulation import BLOCK_CELLS, block_ids

KST = timezone(timedelta(hours=9))
CELL_AREA_M2 = CELL_M ** 2
FLOOD_M = comparison.FLOOD_THRESHOLD_M
MAX_TOP_K = 20
MAX_REGIONS = 6
MAX_BLOCK_IDS = 40
MAX_RADIUS_M = 3000
SERIES_POINTS = 30
# Same presets as the dashboard's area selector (WGS84 west, south, east, north).
PRESETS = {
    "seoul": ("서울 전역", (126.75, 37.42, 127.20, 37.71)),
    "gangnam": ("강남역 주변", (127.005, 37.470, 127.065, 37.535)),
    "yeouido": ("여의도 주변", (126.90, 37.515, 126.945, 37.545)),
    "mapo": ("마포 주변", (126.90, 37.545, 126.95, 37.58)),
    "songpa": ("송파 주변", (127.075, 37.49, 127.13, 37.53)),
}
SPATIAL_VARIABLES = {
    "water_depth": ("m", "선택 시각의 모의 수심"),
    "max_depth": ("m", "사건 기간 셀별 최대 모의 수심"),
    "elevation": ("m", "FABDEM 30m 표고"),
    "drainage_mm_h": ("mm/h", "셀별 배수능력(시설 제원 추정 또는 가정값)"),
    "rain_interval_mm": ("mm", "선택 시각에 끝나는 10분 강우(최근접 관측소)"),
    "rain_60min_mm": ("mm", "최근 60분 Sliding Window 강우"),
    "rain_decaying_mm": ("mm", "Decaying Window 강우 점수(계수 0.8)"),
    "depth_difference": ("m", "Optimized 수심 - Reference 수심"),
    "block_state": ("0 Skipped, 1 Receiver, 2 Active", "선택 시각 직전 물리 단계의 Block 상태"),
    "flood_duration_h": ("h", "사건 동안 수심 5cm 이상이었던 시간(10분 구간 수 x 구간 길이, 시각 무관)"),
    "flood_after_rain_h": ("h", "관측소의 최근 60분 강우가 0인데 수심 5cm 이상이었던 시간(비가 그친 뒤 남은 침수, 시각 무관)"),
    "rain_event_total_mm": ("mm", "사건 누적 강우(최근접 관측소, 시각 무관)"),
}
EVENT_VARIABLES = ("max_depth", "flood_duration_h", "flood_after_rain_h", "rain_event_total_mm")
TEMPORAL_VARIABLES = {
    "max_depth": ("m", "영역 최대 수심", "region"),
    "mean_depth": ("m", "영역 평균 수심", "region"),
    "flooded_area": ("m2", "영역에서 수심이 임계값 이상인 면적", "region"),
    "rain_mm": ("mm", "영역 셀 면적 가중 평균 10분 강우", "rain"),
    "rain_station_max_mm": ("mm", "영역에 강우를 공급한 관측소의 최대 10분 강우", "rain"),
    "active_block_share": ("ratio", "영역 Block 중 Active 비율(Optimized)", "region"),
    "global_max_depth": ("m", "계산 영역 전체 최대 수심", "meta"),
    "active_block_ratio": ("ratio", "구간 평균 활성 Block 비율(전체)", "meta"),
    "update_latency_seconds": ("s", "10분 입력 하나의 계산 시간", "meta"),
    "interval_outflow_calls": ("count", "구간의 유출 커널 호출 수", "meta"),
    "water_m3": ("m3", "계산 영역에 남은 물 부피", "meta"),
}
LAYERS = ("depth", "blocks", "difference", "observed", "drainage")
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
        self.artifacts = {}
        self.actions = None
        self.proposal = None

    def store(self, kind, payload):
        result_id = f"r{len(self.artifacts) + 1}"
        self.artifacts[result_id] = {"kind": kind, **payload}
        return result_id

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
        valid = run.valid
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
        if kind == "all":
            return Region(valid.copy(), "계산 영역 전체", "all")
        if kind == "preset":
            name = choice(spec.get("name"), tuple(PRESETS), "프리셋 이름")
            label, bounds = PRESETS[name]
            if name == "seoul" and np.allclose(run.info["map"]["bounds"], bounds, atol=1e-5):
                return Region(valid.copy(), label, "preset", {"preset": name})
            region = self.region({"type": "bbox", "bounds": bounds, "label": label})
            region.kind, region.detail = "preset", {"preset": name}
            return region
        if kind == "bbox":
            bounds = spec.get("bounds")
            if not (isinstance(bounds, (list, tuple)) and len(bounds) == 4):
                raise AnalysisError("bbox는 [서경, 남위, 동경, 북위] 네 숫자입니다.")
            west, south, east, north = (bounded(v, -180, 180, "bbox 좌표") for v in bounds)
            label = spec.get("label") or f"범위 {west:.3f}–{east:.3f}°E, {south:.3f}–{north:.3f}°N"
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
            return Region(np.isin(cell_block, ids), label, "block", {"block_ids": ids})
        raise AnalysisError("공간 범위 type은 all, preset, district, dong, bbox, point, block, current_selection, "
                            "current_region, current_view 중 하나입니다.")

    # Variables -------------------------------------------------------------------------------

    def values(self, variable, when):
        run = self.run
        if variable == "water_depth" and when == "event_maximum":
            variable = "max_depth"
        if variable == "max_depth":
            return run.maximum()
        if variable == "elevation":
            return run.elevation()
        if variable == "drainage_mm_h":
            return run.drainage()[0]
        if variable in ("flood_duration_h", "flood_after_rain_h"):
            counts = run.persistence()
            values = counts["wet" if variable == "flood_duration_h" else "after_rain"] * counts["hours_per_count"]
            return np.where(run.valid, values, np.nan)
        if variable == "rain_event_total_mm":
            totals = run.persistence()["gauge_rain_mm"]
            if totals is None:
                raise AnalysisError("저장 간격이 10분보다 길어 사건 누적 강우를 프레임으로 계산할 수 없습니다.")
            gauges = run.gauge_map()
            return np.where(gauges >= 0, totals[np.maximum(gauges, 0)], np.nan)
        index = when if when != "event_maximum" else len(run.frames) - 1
        if variable == "water_depth":
            return run.depth(index)
        if variable in ("rain_interval_mm", "rain_60min_mm", "rain_decaying_mm"):
            key = {"rain_interval_mm": "rain_interval_mm", "rain_60min_mm": "sliding_mm",
                   "rain_decaying_mm": "decaying_mm"}[variable]
            frame = run.frames[index]
            if key not in frame:
                raise AnalysisError("이 실행에는 해당 강우 요약이 저장되지 않았습니다.")
            gauges = run.gauge_map()
            return np.where(gauges >= 0, np.asarray(frame[key], dtype=np.float32)[np.maximum(gauges, 0)], np.nan)
        if variable == "depth_difference":
            frame = run.frames[index]
            reference = run.reference()
            match = next((i for i, item in enumerate(reference.frames) if item["id"] == frame.get("reference_frame_id")), None)
            if match is None:
                raise AnalysisError("이 시각에 비교할 Reference 수심이 없습니다.")
            return run.depth(index) - reference.depth(match)
        if variable == "block_state":
            _, cell_block, _ = run.blocks()
            return np.where(cell_block >= 0, run.block_state(index).astype(np.int16)[np.maximum(cell_block, 0)], -1)
        raise AnalysisError("변수는 " + ", ".join(SPATIAL_VARIABLES) + " 중 하나입니다.")

    def region_gauges(self, region):
        gauges = self.run.gauge_map()[region.mask]
        return np.bincount(gauges, minlength=len(self.run.info["gauges"]))


def bbox_mask(run, bounds):
    """Valid cells whose centers lie in a WGS84 rectangle, with its edges densified for the projection."""
    west, south, east, north = bounds
    if not (126.6 <= west < east <= 127.3 and 37.3 <= south < north <= 37.8):
        raise AnalysisError("bbox는 서울 주변(126.6–127.3°E, 37.3–37.8°N)의 유효한 범위여야 합니다.")
    steps = np.linspace(0, 1, 21)
    ring = ([(west + (east - west) * t, south) for t in steps] + [(east, south + (north - south) * t) for t in steps]
            + [(east - (east - west) * t, north) for t in steps] + [(west, north - (north - south) * t) for t in steps])
    xs, ys = transform("EPSG:4326", run.crs, [p[0] for p in ring], [p[1] for p in ring])
    inside = geometry_mask([{"type": "Polygon", "coordinates": [list(zip(xs, ys))]}], out_shape=run.valid.shape,
                           transform=run.affine, invert=True)
    return inside & run.valid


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

def stats(values, operations=("min", "max", "mean")):
    values = values[np.isfinite(values)]
    if not values.size:
        return {name: None for name in operations}
    result = {}
    for name in operations:
        if name in ("min", "max", "mean", "sum", "median"):
            result[name] = number(getattr(np, name)(values))
    return result


def compare(values, operator, threshold):
    return {">=": values >= threshold, ">": values > threshold, "<=": values <= threshold,
            "<": values < threshold, "==": values == threshold}[operator]


def sampled(series, times):
    if len(series) <= SERIES_POINTS:
        picks = range(len(series))
    else:
        picks = sorted(set(np.linspace(0, len(series) - 1, SERIES_POINTS).round().astype(int)) | {int(np.nanargmax(series))})
    return [[kst(times[i])[6:11], number(series[i], 3)] for i in picks]


def series_summary(values, times, offset, unit, threshold=None):
    values = np.asarray(values, dtype=np.float64)
    peak = int(np.nanargmax(values))
    summary = {
        "unit": unit,
        "peak": {"value": number(values[peak]), "time": kst(times[peak]), "frame": offset + peak},
        "min": number(np.nanmin(values)), "mean": number(np.nanmean(values)),
        "start": number(values[0]), "end": number(values[-1]),
    }
    if threshold is not None:
        above = np.flatnonzero(values >= threshold)
        summary["above_threshold"] = {
            "threshold": threshold, "frames": int(above.size),
            "approx_minutes": int(above.size * 10),
            "first_time": kst(times[above[0]]) if above.size else None,
            "last_time": kst(times[above[-1]]) if above.size else None,
            "note": "10분 저장 시각 기준 근사",
        }
    return summary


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


def comparable_runs(run, limit=16):
    """Completed runs of the same input window and area, one per distinct setting (the newest), including this run.
    Each Optimized row carries its reduction against the Reference of the same physical conditions, so a question
    about a changed setting can be answered without opening each run."""
    scenario = run.info["scenario"]
    latest = {}
    for path in sorted(run.root.glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            info = run.info if path.parent.name == run.id else json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        other = info.get("scenario") or {}
        if (info.get("status") != "completed" or (other.get("start"), other.get("end")) != (scenario.get("start"), scenario.get("end"))
                or (info.get("map") or {}).get("bounds") != run.info["map"]["bounds"]):
            continue
        settings = run_settings(info)
        optimized = info.get("mode") == "optimized"
        physics = (settings["drainage"], settings["drain_mm_h"], settings["drainage_scale"], settings["boundary"], settings["threads"])
        key = (info.get("mode"), physics, settings["block_cells"] if optimized else None)
        if key not in latest or path.parent.name == run.id:
            latest[key] = (path.parent.name, info, settings, physics)
    references = {physics: number(info.get("calculation_seconds"))
                  for (mode, physics, _), (_, info, _, _) in latest.items() if mode == "reference"}
    rows = []
    for (mode, physics, block), (run_id, info, settings, _) in latest.items():
        seconds = number(info.get("calculation_seconds"))
        reference = references.get(physics) if mode == "optimized" else None
        rows.append({"run_id": run_id[:8], "this_run": run_id == run.id, "mode": mode,
                     "drainage_scale": settings["drainage_scale"], "block_cells": block, "threads": settings["threads"],
                     "calculation_s": seconds,
                     "step_weighted_active_block_ratio": number(info.get("step_weighted_active_block_ratio",
                                                                         info.get("active_block_ratio")), 3),
                     "time_reduction_vs_reference": number(1 - seconds / reference, 3) if reference and seconds else None,
                     "event_max_depth_m": number(info.get("maximum_depth_m"))})
    rows.sort(key=lambda r: (-r["drainage_scale"], r["threads"] or 0, r["mode"] != "reference", r["block_cells"] or 0))
    return rows[:limit]


def describe_dataset(session, args):
    run = session.run
    info = run.info
    reference = None
    if info.get("reference_id"):
        try:
            reference = {"run_id": info["reference_id"], "completed": run.reference().info.get("status") == "completed"}
        except (AnalysisError, FileNotFoundError):
            reference = {"run_id": info["reference_id"], "completed": False}
    variables = {"spatial": {key: f"[{unit}] {text}" for key, (unit, text) in SPATIAL_VARIABLES.items()},
                 "temporal": {key: f"[{unit}] {text}" for key, (unit, text, _) in TEMPORAL_VARIABLES.items()}}
    if run.mode != "optimized":
        variables["spatial"].pop("block_state")
        variables["temporal"].pop("active_block_share")
    if not info.get("reference_id"):
        variables["spatial"].pop("depth_difference")
    settings = run_settings(info)
    result = {
        "run": {"run_id": run.id, "label": run.label(), "mode": run.mode, "status": info.get("status"),
                "scenario": info["scenario"]["title"], "settings": settings,
                "drainage_source": info["map"].get("drainage_source"),
                "drainage_meaning": "시설 제원 추정 배수능력 x drainage_scale (서울 밖은 drain_mm_h 가정값). 실제 배수량이 아님"},
        "frames": {"count": len(run.frames), "first": kst(run.times[0]) if run.times else None,
                   "last": kst(run.times[-1]) if run.times else None,
                   "current": session.time_label(session.frame_index) if session.frame_index is not None else None,
                   "meaning": "각 프레임은 10분 입력 구간의 종료 시각 수심 스냅샷이며 강우는 그 구간의 누적값입니다."},
        "grid": {"cell_m": CELL_M, "valid_cells": int(run.valid.sum()), "block_cells": f"{run.block_size}x{run.block_size}",
                 "block_count": int(run.blocks()[0].size), "tile_m": 100, "crs": run.crs},
        "event_maximum_available": (run.directory / "maximum.npz").is_file(),
        "reference": reference,
        "variables": variables,
        "admin_regions": admin_summary(run, session),
        "flood_threshold_m": FLOOD_M,
        "assumptions": "모의 수심이며 실측이 아님. 최근접 관측소 10분 강우를 일정 강도로 적용. 하수관망, 지하공간, 물 이동 경로는 저장되지 않음.",
        # Same input window and area with other settings: the stored evidence for 'what if a setting changed'.
        "comparable_runs": comparable_runs(run),
        "comparable_runs_meaning": "같은 강우 구간과 영역의 완료 실행을 설정 조합마다 하나씩(this_run은 지금 실행). "
                                   "time_reduction_vs_reference는 같은 배수, 외곽, 스레드 조건의 Reference 대비 계산 시간 단축률(0~1). "
                                   "block_cells는 Optimized에만 의미가 있다. 값은 실행 하나의 측정이며 반복 측정의 중앙값이 아니다.",
    }
    if run.frames:
        deepest = max(range(len(run.frames)), key=lambda i: run.frames[i]["max_depth_m"])
        wettest = max(range(len(run.frames)), key=lambda i: run.frames[i]["rain_max_mm"])
        result["peaks"] = {
            "max_depth_m": number(run.frames[deepest]["max_depth_m"]), "max_depth_time": kst(run.frames[deepest]["time"]),
            "max_depth_frame": deepest, "rain_max_10min_mm": number(run.frames[wettest]["rain_max_mm"]),
            "rain_max_time": kst(run.frames[wettest]["time"]),
            "note": "저장 시각(10분 간격) 기준 계산 영역 전체의 최대 수심과 관측소 최대 10분 강우입니다."}
    if info.get("status") == "completed":
        result["totals"] = {"maximum_depth_m": number(info.get("maximum_depth_m")),
                            "calculation_seconds": number(info.get("calculation_seconds")),
                            "observed_overlap_ratio": number((info.get("observed_overlap") or {}).get("observed_coverage"))}
    result["summary"] = f"{run.label()}, 저장 시각 {len(run.frames)}개, 유효 격자 {int(run.valid.sum()):,}개"
    if "peaks" in result:
        result["summary"] += (f", 최대 수심 {result['peaks']['max_depth_m']} m ({result['peaks']['max_depth_time']}), "
                              f"최대 10분 강우 {result['peaks']['rain_max_10min_mm']} mm ({result['peaks']['rain_max_time']})")
    return result


def admin_summary(run, session):
    try:
        group = grouping(run, "district")
    except FileNotFoundError as exc:
        return {"available": False, "reason": str(exc)}
    catalog = regions.catalog()
    partial = [item["name"] for i, item in enumerate(group.items)
               if group.cells[i] and (coverage(int(group.cells[i]), item["area_m2"]) or 1) < 0.99]
    return {"available": True, "reference_date": catalog.source["reference_date"],
            "districts": ", ".join(item["name"] for i, item in enumerate(group.items) if group.cells[i]),
            "partially_covered_districts": partial, "dong_count": len(catalog.items["dong"]),
            "selected": session.context.get("region")}


def query_region(session, args):
    run = session.run
    region = session.region(args.get("region"))
    when = session.frame(args.get("time"), allow_maximum=False)
    mask = region.mask
    depth = run.depth(when)[mask]
    result = {"region": region.describe(run), "time": session.time_label(when)}
    result["water_depth_m"] = {**stats(depth), "flooded_area_m2": number((depth >= FLOOD_M).sum() * CELL_AREA_M2)}
    try:
        peak = run.maximum()[mask]
        result["event_max_depth_m"] = {**stats(peak), "flooded_area_m2": number((peak >= FLOOD_M).sum() * CELL_AREA_M2)}
    except AnalysisError as exc:
        result["event_max_depth_m"] = str(exc)
    result["elevation_m"] = stats(run.elevation()[mask])
    try:
        rate, source = run.drainage()
        kinds = np.bincount(source[mask], minlength=3) / region.cells
        result["drainage_mm_h"] = {**stats(rate[mask]), "share": {name: number(kinds[i], 3)
                                                                   for i, name in enumerate(drainage.CLASS_NAMES)}}
        if region.kind == "point":
            row, col = region.detail["cell"]
            x, y = run.affine * (col + .5, row + .5)
            result["drainage_basis"] = drainage.explain(run.dataset, x, y, round(float(rate[row, col]), 2), int(source[row, col]))
    except AnalysisError as exc:
        result["drainage_mm_h"] = str(exc)
    frame = run.frames[when]
    weights = session.region_gauges(region)
    stations = []
    for i in np.flatnonzero(weights):
        gauge = run.info["gauges"][i]
        stations.append({"name": gauge["name"], "cell_share": number(weights[i] / region.cells, 3),
                         "rain_10min_mm": frame["rain_interval_mm"][i],
                         "rain_60min_mm": number(frame.get("sliding_mm", [None] * (i + 1))[i]),
                         "decaying_mm": number(frame.get("decaying_mm", [None] * (i + 1))[i])})
    result["rain_stations"] = sorted(stations, key=lambda item: -item["cell_share"])[:8]
    _, cell_block, _ = run.blocks()
    block_ids = np.unique(cell_block[mask])
    result["blocks"] = {"count": int(block_ids.size), "ids": block_ids[:12].tolist()}
    if run.mode == "optimized":
        states = run.block_state(when)[block_ids]
        result["blocks"]["state_counts"] = {"active": int((states == 2).sum()), "receiver": int((states == 1).sum()),
                                            "skipped": int((states == 0).sum())}
    result["summary"] = (f"{region.label}: {session.time_label(when)} 최대 수심 {result['water_depth_m']['max']} m, "
                         f"침수 면적 {result['water_depth_m']['flooded_area_m2']} m²")
    return result


def aggregate_spatial(session, args):
    run = session.run
    region = session.region(args.get("region"))
    variable = choice(args.get("variable", "max_depth"), tuple(SPATIAL_VARIABLES), "variable")
    when = session.frame(args.get("time", {"type": "event_maximum"} if variable in EVENT_VARIABLES else None))
    values = session.values(variable, when)
    mask = region.mask & np.isfinite(values)
    condition = args.get("filter")
    selected = mask
    filter_text = None
    if condition:
        if not isinstance(condition, dict):
            raise AnalysisError("filter는 {operator, value, variable?} 객체입니다.")
        operator = choice(condition.get("operator", ">="), (">=", ">", "<=", "<", "=="), "filter.operator")
        threshold = bounded(condition.get("value"), -1e6, 1e9, "filter.value")
        target = choice(condition.get("variable", variable), tuple(SPATIAL_VARIABLES), "filter.variable")
        filter_values = values if target == variable else session.values(target, when)
        selected = mask & compare(np.nan_to_num(filter_values, nan=-np.inf), operator, threshold)
        filter_text = f"{target} {operator} {threshold:g} {SPATIAL_VARIABLES[target][0]}"
    group = choice(args.get("group_by", "none"), ("none", "block", "district", "dong"), "group_by")
    unit = SPATIAL_VARIABLES[variable][0]
    picked = values[selected]
    result = {
        "region": region.describe(run), "variable": variable, "unit": unit, "time": session.time_label(when),
        "filter": filter_text,
        "total": {"matched_cells": int(selected.sum()), "matched_area_m2": number(selected.sum() * CELL_AREA_M2),
                  "matched_area_share": number(selected.sum() / region.cells, 3),
                  **{f"{key}_of_matched": value for key, value in stats(picked, ("min", "max", "mean", "sum")).items()}},
        "fields": "matched_*: filter를 만족한 셀(필터가 없으면 범위 전체). matched_area_share는 범위 유효 면적 대비 비율(0~1). "
                  f"*_of_matched 값의 단위는 {unit}.",
    }
    if when == "event_maximum" and variable == "max_depth":
        result["note"] = "사건 최대 수심 기준 면적은 한 번이라도 조건을 충족한 셀의 면적이며 동시 침수 면적이 아닙니다."
    if variable in ("flood_duration_h", "flood_after_rain_h", "rain_event_total_mm"):
        counts = run.persistence()
        result["time"] = "사건 전체"
        result["basis"] = {"source": counts["source"], "counted_intervals": counts["intervals"],
                           "flood_depth_m": FLOOD_M, "rain_window": "관측소별 최근 60분 Sliding Window"}
    if group in regions.LEVELS:
        result.update(rank_admin(session, region, group, values, selected, unit, variable, when, filter_text, args))
        return result
    if group == "block":
        ids, cell_block, _ = run.blocks()
        blocks = cell_block[selected]
        count = np.bincount(blocks, minlength=ids.size)
        present = np.flatnonzero(count)
        if not present.size:
            result["blocks"] = []
            result["summary"] = f"{region.label}: 조건({filter_text})을 충족하는 셀이 없습니다."
            return result
        total = np.bincount(blocks, weights=picked, minlength=ids.size)
        peak = np.full(ids.size, -np.inf)
        np.maximum.at(peak, blocks, picked)
        low = np.full(ids.size, np.inf)
        np.minimum.at(low, blocks, picked)
        block_cells = np.bincount(cell_block[run.valid], minlength=ids.size)
        metrics = {"area": count, "count": count, "max": peak, "min": low, "sum": total,
                   "mean": np.divide(total, count, out=np.zeros(ids.size), where=count > 0),
                   "share": count / np.maximum(block_cells, 1)}
        sort_by = choice(args.get("sort_by", "area"), tuple(metrics), "sort_by")
        order = choice(args.get("order", "desc"), ("desc", "asc"), "order")
        top_k = int(bounded(args.get("top_k"), 1, MAX_TOP_K, "top_k", 10))
        score = metrics[sort_by][present] * (1 if order == "desc" else -1)
        if top_k < present.size:
            keep = np.argpartition(-score, top_k - 1)[:top_k]
            ranked = present[keep[np.argsort(-score[keep], kind="stable")]]
        else:
            ranked = present[np.argsort(-score, kind="stable")]
        rows = []
        for rank, block in enumerate(ranked, 1):
            cells = np.argwhere(cell_block == block)
            lon, lat = run.lonlat(tuple(cells.mean(axis=0) + .5))
            rows.append({"rank": rank, "block_id": int(block), "center": [round(lon, 5), round(lat, 5)],
                         "cells": int(count[block]), "area_m2": number(count[block] * CELL_AREA_M2),
                         "share_of_block": number(metrics["share"][block], 3),
                         "max": number(peak[block]), "mean": number(metrics["mean"][block])})
        result["blocks"] = rows
        result["blocks_with_matches"] = int(present.size)
        result["sort_by"] = f"{sort_by} {order}"
        result["result_id"] = session.store("blocks", {
            "title": f"{region.label} {SPATIAL_VARIABLES[variable][1]} 상위 Block", "unit": unit, "rows": rows,
            "variable": variable, "frame": when})
        lead = rows[0]
        result["summary"] = (f"{region.label}에서 {filter_text or variable} 셀이 있는 Block {present.size}개, "
                             f"1위 Block {lead['block_id']}({lead['area_m2']} m², 최대 {lead['max']} {unit})")
    else:
        result["summary"] = (f"{region.label} {variable}: 최대 {result['total']['max_of_matched']}, "
                             f"평균 {result['total']['mean_of_matched']} {unit}"
                             + (f", 조건({filter_text}) 충족 면적 {result['total']['matched_area_m2']} m²" if filter_text else ""))
    return result


def rank_admin(session, region, level, values, selected, unit, variable, when, filter_text, args):
    """Top-K districts or dongs inside the region; share is the matched area over the region's valid cells."""
    run = session.run
    group = grouping(run, level)
    ids = regions.run_index(run, level)
    inside = region.mask & (ids >= 0)
    base = np.bincount(ids[inside], minlength=group.size)
    hit = selected & (ids >= 0)
    count = np.bincount(ids[hit], minlength=group.size)
    # Variable statistics over every valid cell of each region, so one call holds both the filter share and the
    # region's own value (for example flooded share and event rainfall per district).
    finite = inside & np.isfinite(values)
    every = np.bincount(ids[finite], minlength=group.size)
    peak = np.full(group.size, -np.inf)
    np.maximum.at(peak, ids[finite], values[finite])
    total = np.bincount(ids[finite], weights=values[finite], minlength=group.size)
    metrics = {"area": count, "count": count, "max": peak, "sum": total,
               "mean": np.divide(total, every, out=np.zeros(group.size), where=every > 0),
               "share": np.divide(count, base, out=np.zeros(group.size), where=base > 0)}
    sort_by = choice(args.get("sort_by", "share" if filter_text else "max"), ("area", "count", "max", "mean", "sum", "share"), "sort_by")
    order = choice(args.get("order", "desc"), ("desc", "asc"), "order")
    top_k = int(bounded(args.get("top_k"), 1, MAX_TOP_K, "top_k", 10))
    present = np.flatnonzero(count if filter_text else base)
    name = "자치구" if level == "district" else "행정동"
    if not present.size:
        return {"regions": [], "summary": f"{region.label}에서 조건({filter_text})을 충족하는 {name}이 없습니다."}
    score = metrics[sort_by][present] * (1 if order == "desc" else -1)
    ranked = present[np.argsort(-score, kind="stable")][:top_k]
    rows = []
    for rank, i in enumerate(ranked, 1):
        item = group.items[i]
        label = item["name"] if level == "district" else f"{item['district_name']} {item['name']}"
        rows.append({"rank": rank, "level": level, "code": item["code"], "label": label,
                     "matched_area_m2": number(count[i] * CELL_AREA_M2),
                     "matched_area_share": number(metrics["share"][i], 3),
                     f"{variable}_max": number(peak[i]) if every[i] else None,
                     f"{variable}_mean": number(metrics["mean"][i]) if every[i] else None,
                     "coverage": coverage(int(group.cells[i]), item["area_m2"]), "center": item["center"]})
    result_id = session.store("admin", {"title": f"{region.label} {name}별 {SPATIAL_VARIABLES[variable][1]}",
                                        "unit": unit, "rows": rows, "level": level, "variable": variable, "frame": when})
    lead = rows[0]
    return {"regions": rows, "regions_with_matches": int(present.size), "sort_by": f"{sort_by} {order}",
            "group_by": level, "result_id": result_id,
            "fields": (f"matched_area_share: 조건({filter_text or '없음'})을 만족한 면적 / 그 행정구역의 계산 범위 안 유효 면적(0~1). "
                       f"{variable}_max, {variable}_mean: 조건과 무관하게 그 행정구역 전체 셀의 {variable} [{unit}]. "
                       "sort_by share는 matched_area_share, max와 mean은 행정구역 전체 값 기준. coverage < 1이면 일부만 계산 범위."),
            "summary": (f"{region.label}에서 {filter_text or variable} 기준 {name} {present.size}곳, "
                        f"1위 {lead['label']}(조건 충족 면적 비율 {lead['matched_area_share']}, "
                        f"{variable} 평균 {lead[f'{variable}_mean']} {unit})")}


def _frame_pass(session, regions, start, end, threshold, need_depth, need_blocks):
    run = session.run
    rows = []
    _, cell_block, _ = run.blocks() if need_blocks else (None, None, None)
    region_blocks = [np.unique(cell_block[r.mask]) for r in regions] if need_blocks else None
    for index in range(start, end + 1):
        row = []
        depth = run.depth(index) if need_depth else None
        state = run.block_state(index) if need_blocks else None
        for k, region in enumerate(regions):
            item = {}
            if depth is not None:
                values = depth[region.mask]
                item.update(max_depth=float(values.max()), mean_depth=float(values.mean()),
                            flooded_area=float((values >= threshold).sum() * CELL_AREA_M2))
            if state is not None:
                item["active_block_share"] = float((state[region_blocks[k]] == 2).mean())
            row.append(item)
        rows.append(row)
        session.run._cache.pop(("depth", index), None)
    return rows


def aggregate_temporal(session, args):
    run = session.run
    region = session.region(args.get("region"))
    start, end = session.frame_range(args.get("time_range"))
    names = args.get("variables") or ["max_depth", "rain_mm"]
    if not isinstance(names, list) or not 1 <= len(names) <= 6:
        raise AnalysisError("variables는 1~6개의 목록입니다.")
    for name in names:
        choice(name, tuple(TEMPORAL_VARIABLES), "variables 항목")
    if "active_block_share" in names and run.mode != "optimized":
        raise AnalysisError("active_block_share는 Optimized 실행에서만 제공됩니다.")
    threshold = bounded(args.get("threshold_m"), 0.001, 5, "threshold_m", FLOOD_M)
    frames = run.frames[start:end + 1]
    times = run.times[start:end + 1]
    kinds = {TEMPORAL_VARIABLES[name][2] for name in names}
    series = {}
    whole = region.cells == int(run.valid.sum())
    region_names = [n for n in names if TEMPORAL_VARIABLES[n][2] == "region"]
    if region_names == ["max_depth"] and whole:
        series["max_depth"] = [frame["max_depth_m"] for frame in frames]
    elif region_names:
        rows = _frame_pass(session, [region], start, end, threshold,
                           any(n != "active_block_share" for n in region_names), "active_block_share" in region_names)
        for name in region_names:
            series[name] = [row[0][name] for row in rows]
    if "rain" in kinds:
        weights = session.region_gauges(region)
        used = weights > 0
        for name in names:
            if name == "rain_mm":
                series[name] = [float(np.dot(weights, frame["rain_interval_mm"]) / region.cells) for frame in frames]
            elif name == "rain_station_max_mm":
                series[name] = [float(np.asarray(frame["rain_interval_mm"])[used].max()) for frame in frames]
    previous = run.frames[start - 1] if start > 0 else None
    for name in names:
        if name == "global_max_depth":
            series[name] = [frame["max_depth_m"] for frame in frames]
        elif name == "interval_outflow_calls":
            cumulative = [previous["cumulative_cell_updates"] if previous else 0] + [f["cumulative_cell_updates"] for f in frames]
            series[name] = list(np.diff(cumulative).astype(float))
        elif TEMPORAL_VARIABLES[name][2] == "meta":
            key = {"update_latency_seconds": "update_latency_seconds", "active_block_ratio": "active_block_ratio",
                   "water_m3": "water_m3"}[name]
            if any(frame.get(key) is None for frame in frames):
                raise AnalysisError(f"이 실행에는 {name} 기록이 없습니다.")
            series[name] = [frame[key] for frame in frames]
    result = {"region": region.describe(run),
              "time_range": f"{kst(times[0])} ~ {kst(times[-1])} (프레임 {start}~{end}, {len(times)}개)",
              "threshold_m": threshold, "variables": {}}
    for name in names:
        unit = TEMPORAL_VARIABLES[name][0]
        limit = threshold if name in ("max_depth", "global_max_depth") else None
        result["variables"][name] = {**series_summary(series[name], times, start, unit, limit),
                                     "series": sampled(series[name], times)}
    depth_name = next((n for n in ("max_depth", "mean_depth", "flooded_area") if n in series), None)
    rain_name = next((n for n in ("rain_mm", "rain_station_max_mm") if n in series), None)
    if depth_name and rain_name:
        rain = np.asarray(series[rain_name])
        depth = np.asarray(series[depth_name])
        wet = np.flatnonzero(rain > 0)
        relation = {"rain_peak_time": kst(times[int(rain.argmax())]), "depth_peak_time": kst(times[int(depth.argmax())]),
                    "peak_lag_minutes": int((depth.argmax() - rain.argmax()) * 10)}
        if wet.size:
            last = int(wet[-1])
            relation.update(last_rain_time=kst(times[last]), depth_at_last_rain=number(depth[last]),
                            depth_at_end=number(depth[-1]),
                            change_after_rain=number(depth[-1] - depth[last]),
                            dry_frames_after_rain=len(times) - 1 - last)
        if len(rain) > 2 and rain.std() > 0 and depth.std() > 0:
            relation["pearson_r"] = number(np.corrcoef(rain, depth)[0, 1], 3)
        relation["note"] = "저장 시각의 상관과 시차이며 인과관계가 아닙니다."
        result["rain_depth_relation"] = relation
    result["result_id"] = session.store("series", {
        "title": f"{region.label} 시계열", "frame_offset": start, "times": times,
        "series": [{"name": name, "label": TEMPORAL_VARIABLES[name][1], "unit": TEMPORAL_VARIABLES[name][0],
                    "values": [number(v, 5) for v in series[name]]} for name in names]})
    lead = result["variables"][names[0]]
    result["summary"] = (f"{region.label} {TEMPORAL_VARIABLES[names[0]][1]} 최고 {lead['peak']['value']} {lead['unit']} "
                         f"({lead['peak']['time']})")
    return result


def compare_regions(session, args):
    run = session.run
    specs = args.get("regions")
    if not isinstance(specs, list) or not 2 <= len(specs) <= MAX_REGIONS:
        raise AnalysisError(f"regions는 2~{MAX_REGIONS}개의 공간 범위 목록입니다.")
    regions = [session.region(spec) for spec in specs]
    when = session.frame(args.get("time", {"type": "event_maximum"}))
    threshold = bounded(args.get("threshold_m"), 0.001, 5, "threshold_m", FLOOD_M)
    depth = session.values("max_depth" if when == "event_maximum" else "water_depth", when)
    elevation = run.elevation()
    try:
        rate, source = run.drainage()
    except AnalysisError:
        rate = source = None
    rain_total = np.sum([frame["rain_interval_mm"] for frame in run.frames], axis=0)
    rain_peak = np.max([frame["rain_interval_mm"] for frame in run.frames], axis=0)
    rows = []
    for region in regions:
        values = depth[region.mask]
        weights = session.region_gauges(region)
        flooded = int((values >= threshold).sum())
        row = {"region": region.describe(run),
               "max_depth_m": number(values.max()), "mean_depth_m": number(values.mean()),
               "flooded_area_m2": number(flooded * CELL_AREA_M2), "flooded_share": number(flooded / region.cells, 3),
               "elevation_mean_m": number(np.nanmean(elevation[region.mask])),
               "elevation_min_m": number(np.nanmin(elevation[region.mask])),
               "event_rain_mm": number(np.dot(weights, rain_total) / region.cells),
               "peak_10min_rain_mm": number(rain_peak[weights > 0].max())}
        if rate is not None:
            row["drainage_mean_mm_h"] = number(rate[region.mask].mean())
            row["pump_limited_share"] = number((source[region.mask] == drainage.PUMP).mean(), 3)
        rows.append(row)
    result = {"time": session.time_label(when), "threshold_m": threshold, "regions": rows,
              "notes": ["면적이 다르므로 flooded_share(영역 대비 침수 비율)를 함께 비교하세요.",
                        "event_rain_mm는 영역 셀의 최근접 관측소 강우를 셀 수로 가중한 사건 누적 강우입니다."]}
    if when == "event_maximum":
        result["notes"].append("사건 최대 수심 기준 면적은 동시 침수 면적이 아닙니다.")
    payload = {"title": "지역 비교", "rows": [{"label": r["region"]["label"], "flooded_share": r["flooded_share"],
                                             "max_depth_m": r["max_depth_m"]} for r in rows],
               "regions": [spec for spec in specs]}
    if args.get("include_series"):
        passes = _frame_pass(session, regions, 0, len(run.frames) - 1, threshold, True, False)
        payload.update(times=run.times, frame_offset=0, series=[
            {"name": f"region_{k}", "label": region.label + " 최대 수심", "unit": "m",
             "values": [number(row[k]["max_depth"], 5) for row in passes]} for k, region in enumerate(regions)])
        for k, row in enumerate(rows):
            peak = int(np.argmax([p[k]["flooded_area"] for p in passes]))
            row["peak_flooded_time"] = kst(run.times[peak])
            row["peak_simultaneous_flooded_m2"] = number(passes[peak][k]["flooded_area"])
    result["result_id"] = session.store("regions", payload)
    best = max(rows, key=lambda r: r["flooded_share"] or 0)
    result["summary"] = f"{len(rows)}개 지역 비교, 침수 비율 최고 {best['region']['label']} ({best['flooded_share']})"
    return result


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
    region = session.region(args.get("region")) if args.get("region") else Region(first.valid & second.valid, "계산 영역 전체", "all")
    mask = region.mask & first.valid & second.valid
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


def get_performance_metrics(session, args):
    run = session.run
    info = run.info
    frames = run.frames
    if not frames or frames[0].get("update_latency_seconds") is None:
        raise AnalysisError("이 실행에는 구간별 계산 시간 기록이 없습니다.")
    start, end = session.frame_range(args.get("time_range"))
    reference = None
    if run.mode == "optimized" and info.get("reference_id"):
        reference = {f["time"]: f for f in run.reference().frames}
    rows = []
    previous = frames[start - 1] if start > 0 else None
    for index in range(start, end + 1):
        frame = frames[index]
        calls = frame["cumulative_cell_updates"] - (previous["cumulative_cell_updates"] if previous else 0)
        row = {"frame": index, "time": kst(frame["time"]), "latency_s": frame["update_latency_seconds"],
               "outflow_calls": calls, "active_block_ratio": frame.get("active_block_ratio"),
               "steps": frame["step_count"] - (previous["step_count"] if previous else 0),
               "rain_max_mm": frame["rain_max_mm"], "max_depth_m": frame["max_depth_m"]}
        match = reference.get(frame["time"]) if reference else None
        if match:
            row["reference_latency_s"] = match["update_latency_seconds"]
            row["speedup"] = match["update_latency_seconds"] / frame["update_latency_seconds"]
        rows.append(row)
        previous = frame
    sort_by = choice(args.get("sort_by", "latency_s"), ("latency_s", "speedup", "active_block_ratio", "outflow_calls"), "sort_by")
    if sort_by == "speedup" and not reference:
        raise AnalysisError("구간별 속도 비교에는 연결된 Reference 실행이 필요합니다.")
    order = choice(args.get("order", "desc"), ("desc", "asc"), "order")
    top_k = int(bounded(args.get("top_k"), 1, MAX_TOP_K, "top_k", 5))
    ranked = sorted((r for r in rows if r.get(sort_by) is not None), key=lambda r: r[sort_by], reverse=order == "desc")
    latency = np.array([r["latency_s"] for r in rows])
    result = {
        "run": run.label(),
        "totals": {key: number(info.get(key)) for key in ("calculation_seconds", "elapsed_seconds", "storage_seconds",
                                                          "comparison_seconds", "active_block_ratio")},
        "counts": {key: info.get(key) for key in ("step_count", "cumulative_cell_updates", "skipped_outflow_calls",
                                                  "cumulative_flux_updates", "skipped_flux_updates", "valid_cell_count")},
        "vs_reference": {k: number(v, 4) for k, v in (info.get("performance") or {}).items()} or None,
        "intervals": {"range": f"프레임 {start}~{end}", "count": len(rows),
                      "latency_s": {"median": number(np.median(latency)), "max": number(latency.max()),
                                    "min": number(latency.min()), "sum": number(latency.sum())}},
        "ranked_by": f"{sort_by} {order}",
        "top": [{k: number(v) if isinstance(v, float) else v for k, v in r.items()} for r in ranked[:top_k]],
        "notes": ["누적 지표(run.json)와 구간 지표(프레임 차이)를 구분합니다.",
                  "계산 시간에는 결과 저장, 비교, 지도 렌더링이 포함되지 않습니다.",
                  "코드 구간별 시간 비중은 프로파일링하지 않아 알 수 없습니다."],
    }
    if reference:
        speed = np.array([r["speedup"] for r in rows if "speedup" in r])
        active = np.array([r["active_block_ratio"] for r in rows if "speedup" in r])
        result["intervals"]["speedup"] = {"median": number(np.median(speed)), "min": number(speed.min()),
                                          "max": number(speed.max())}
        if speed.size > 2 and active.std() > 0:
            result["intervals"]["pearson_r_active_ratio_vs_speedup"] = number(np.corrcoef(active, speed)[0, 1], 3)
    times = [frames[r["frame"]]["time"] for r in rows]
    series = [{"name": "latency_s", "label": "Optimized 구간 계산 시간" if run.mode == "optimized" else "구간 계산 시간",
               "unit": "s", "values": [number(r["latency_s"], 5) for r in rows]}]
    if reference:
        series.append({"name": "reference_latency_s", "label": "Reference 구간 계산 시간", "unit": "s",
                       "values": [number(r.get("reference_latency_s"), 5) for r in rows]})
    if run.mode == "optimized":
        series.append({"name": "active_block_ratio", "label": "활성 Block 비율", "unit": "ratio",
                       "values": [number(r["active_block_ratio"], 5) for r in rows]})
    result["result_id"] = session.store("series", {"title": "구간별 계산 성능", "frame_offset": start,
                                                   "times": times, "series": series})
    lead = result["top"][0] if result["top"] else {}
    result["summary"] = (f"구간 계산 시간 중앙값 {result['intervals']['latency_s']['median']}초, "
                         f"{sort_by} {'최고' if order == 'desc' else '최저'} {lead.get('time')} ({lead.get(sort_by)})")
    return result


def visualize_result(session, args):
    run = session.run
    actions = []
    if args.get("frame") is not None:
        index = session.frame(args["frame"], allow_maximum=False)
        actions.append({"type": "select_frame", "frame_id": run.frames[index]["id"], "label": session.time_label(index)})
    if args.get("layer") is not None:
        layer = choice(args["layer"], LAYERS, "layer")
        if layer == "blocks" and run.mode != "optimized":
            raise AnalysisError("계산 Block 레이어는 Optimized 실행에서만 표시됩니다.")
        if layer == "difference" and not run.info.get("reference_id"):
            raise AnalysisError("수심 오차 레이어에는 연결된 Reference가 필요합니다.")
        actions.append({"type": "set_layer", "layer": layer})
    if args.get("view") is not None:
        actions.append({"type": "set_view", "view": choice(args["view"], ("single", "compare"), "view")})
    features = []
    highlight = args.get("highlight_result")
    if highlight is not None:
        artifact = session.artifacts.get(highlight)
        if not artifact:
            raise AnalysisError("highlight_result는 이번 분석에서 받은 result_id여야 합니다.")
        if artifact["kind"] == "blocks":
            for row in artifact["rows"]:
                features.append({"type": "Feature", "geometry": run.block_geometry(row["block_id"]),
                                 "properties": {"label": f"{row['rank']}. Block {row['block_id']}"}})
        elif artifact["kind"] == "regions":
            for spec in artifact["regions"]:
                region = session.region(spec)
                features.extend(region_features(session, region))
        elif artifact["kind"] == "admin":
            for row in artifact["rows"]:
                features.append({"type": "Feature", "geometry": region_geometry(row["level"], row["code"]),
                                 "properties": {"label": f"{row['rank']}. {row['label']}", "level": row["level"],
                                                "code": row["code"]}})
        else:
            raise AnalysisError("시계열 결과는 지도 강조 대신 chart_result로 표시하세요.")
    regions = args.get("highlight_regions") or []
    if not isinstance(regions, list) or len(regions) > MAX_REGIONS:
        raise AnalysisError(f"highlight_regions는 최대 {MAX_REGIONS}개입니다.")
    for spec in regions:
        features.extend(region_features(session, session.region(spec)))
    if features:
        actions.append({"type": "highlight", "features": features[:MAX_BLOCK_IDS]})
    focus = args.get("focus_region")
    if focus is not None:
        region = session.region(focus)
        rows, cols = np.nonzero(region.mask)
        corners = [run.lonlat((r, c)) for r, c in ((rows.min(), cols.min()), (rows.max() + 1, cols.max() + 1))]
        lons, lats = zip(*corners)
        actions.append({"type": "fit_bounds", "bounds": [min(lons), min(lats), max(lons), max(lats)],
                        "label": region.label})
    elif features:
        coordinates = [p for f in features for p in flatten(f["geometry"]["coordinates"])]
        lons, lats = zip(*coordinates)
        actions.append({"type": "fit_bounds", "bounds": [min(lons), min(lats), max(lons), max(lats)], "label": "강조 영역"})
    chart = args.get("chart_result")
    if chart is not None:
        artifact = session.artifacts.get(chart)
        if not artifact:
            raise AnalysisError("chart_result는 이번 분석에서 받은 result_id여야 합니다.")
        if artifact["kind"] in ("series", "regions") and artifact.get("series"):
            actions.append({"type": "show_chart", "chart": {
                "kind": "series", "title": artifact["title"],
                "frame_ids": [run.frames[artifact["frame_offset"] + i]["id"] for i in range(len(artifact["times"]))],
                "times": artifact["times"], "series": artifact["series"]}})
        else:
            share = artifact["kind"] in ("admin", "regions")
            actions.append({"type": "show_chart", "chart": {
                "kind": "bars", "title": artifact["title"], "unit": artifact.get("unit", ""),
                "value_unit": "ratio" if share else "m2",
                "value_label": ("침수 면적 비율" if artifact["kind"] == "regions" else "조건 충족 면적 비율") if share else "조건 충족 면적",
                "rows": [{"label": row.get("label") or f"Block {row['block_id']}",
                          "value": row.get("matched_area_share", row.get("flooded_share")) if share else row.get("area_m2"),
                          "detail": row.get(f"{artifact.get('variable')}_max", row.get("max", row.get("max_depth_m"))),
                          "center": row.get("center"), "level": row.get("level"), "code": row.get("code")}
                         for row in artifact["rows"]]}})
    if not actions:
        raise AnalysisError("frame, layer, view, highlight_result, highlight_regions, focus_region, chart_result 중 하나 이상이 필요합니다.")
    session.actions = {"run_id": run.id, "actions": actions}
    return {"accepted": [a["type"] for a in actions],
            "summary": "지도와 차트 표시: " + ", ".join(a.get("label", a["type"]) for a in actions)}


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


TOOLS = {
    "describe_dataset": describe_dataset,
    "query_region": query_region,
    "aggregate_spatial": aggregate_spatial,
    "aggregate_temporal": aggregate_temporal,
    "compare_regions": compare_regions,
    "compare_runs": compare_runs,
    "get_performance_metrics": get_performance_metrics,
    "visualize_result": visualize_result,
    "propose_simulation": propose_simulation,
}
LEVELS = {"describe_dataset": 1, "get_performance_metrics": 1, "aggregate_spatial": 2, "compare_regions": 2,
          "compare_runs": 2, "query_region": 3, "aggregate_temporal": 4, "visualize_result": 0, "propose_simulation": 0}


def run_tool(session, name, args):
    if name not in TOOLS:
        raise AnalysisError("정의되지 않은 도구입니다.")
    if not isinstance(args, dict):
        raise AnalysisError("도구 인자는 JSON 객체여야 합니다.")
    return TOOLS[name](session, args)
