"""Metric registry: the single definition of every metric the analysis planner may name.

Each metric states where it can be computed (scopes), which time it needs (region scope), its unit and its meaning.
Region metrics are computed here from one run's stored arrays with per-region bincount reductions; run and
interval metrics read the run's metadata and frames; experiment metrics come from `experiment_data`.
Ratios are 0~1, percentages are named *_pct. Missing data stays NaN and is never replaced with zero.
"""

from dataclasses import dataclass
import json

import numpy as np

from . import drainage, regions
from .data import CELL_M, INTERVAL, parse_utc, utc
from .flood_windows import DONG_MAPPING, SEOUL_MAPPING, SNAPSHOT, WINDOWS
from .stream import FLOOD_DEPTH_M

CELL_AREA_M2 = CELL_M ** 2

# Scopes: region (one value per district, dong or area), series (one value per stored 10-minute interval),
# run (one value per stored run), experiment (rows of the recorded research experiments).
# Time (region scope): event = whole event, frame = one stored time, either = both, static = time independent.


@dataclass(frozen=True)
class Metric:
    id: str
    label: str
    unit: str
    description: str
    scopes: tuple
    time: str = "static"
    caution: str = ""
    alternatives: tuple = ()

    def __post_init__(self):
        assert self.time in ("event", "frame", "either", "static"), self.id


METRICS = {m.id: m for m in (
    # Rain
    Metric("event_rain_mm", "사건 누적 강우", "mm", "사건 전체 10분 강우 합의 면적 가중 평균(셀마다 최근접 관측소)",
           ("region",), "event"),
    Metric("rain_interval_mm", "10분 강우", "mm", "선택 시각에 끝나는 10분 강우의 면적 가중 평균", ("region", "series"), "frame",
           alternatives=("event_rain_mm", "peak_10min_rain_mm")),
    Metric("rain_60min_mm", "최근 60분 강우", "mm", "선택 시각까지 60분 누적 강우의 면적 가중 평균", ("region", "series"), "frame",
           alternatives=("event_rain_mm",)),
    Metric("peak_10min_rain_mm", "최대 10분 강우", "mm", "사건 중 10분 강우 면적 가중 평균의 최댓값", ("region",), "event"),
    Metric("rain_decaying_mm", "최근 비에 가중한 강우 점수", "mm", "Decaying Window(계수 0.8) 강우 점수의 면적 가중 평균", ("region",), "frame",
           "실제 누적 강우가 아니라 최근 강우에 큰 가중을 준 요약값이다.", ("event_rain_mm",)),
    # Flood
    Metric("max_depth_m", "물이 가장 깊게 쌓인 곳의 수심", "m", "범위 안 셀 수심의 최댓값(사건 전체면 셀별 사건 최대 수심의 최댓값)",
           ("region", "series", "run", "experiment"), "either", "모의값이며 실측 수심이 아니다."),
    Metric("mean_depth_m", "평균 수심", "m", "선택 시각에 범위 안 유효 격자 전체의 평균 수심(마른 셀 포함)",
           ("region", "series"), "frame", alternatives=("max_depth_m",)),
    Metric("flooded_area_m2", "침수 면적", "m2", "선택 시각에 수심이 침수 기준 이상인 면적", ("region", "series"), "frame",
           alternatives=("event_flooded_area_m2", "peak_simultaneous_flooded_area_m2")),
    Metric("flooded_share", "침수 면적 비율", "ratio", "선택 시각의 침수 면적 / 범위 유효 면적", ("region", "series"), "frame",
           alternatives=("event_flooded_share", "peak_simultaneous_flooded_share")),
    Metric("event_flooded_area_m2", "사건 침수 면적", "m2", "사건 중 한 번이라도 침수 기준 이상이었던 면적",
           ("region", "experiment"), "event", "동시에 침수된 면적이 아니다."),
    Metric("event_flooded_share", "사건 침수 면적 비율", "ratio", "사건 중 한 번이라도 침수 기준 이상이었던 유효 격자의 면적 비율",
           ("region",), "event", "동시에 침수된 비율이 아니다."),
    Metric("peak_simultaneous_flooded_area_m2", "최대 동시 침수 면적", "m2", "저장 시각마다 잰 침수 면적의 사건 중 최댓값",
           ("region", "experiment"), "event", "10분 저장 시각 기준이다."),
    Metric("peak_simultaneous_flooded_share", "최대 동시 침수 면적 비율", "ratio", "저장 시각별 침수 면적 비율의 사건 중 최댓값",
           ("region",), "event", "10분 저장 시각 기준이다."),
    Metric("flood_duration_mean_h", "평균 침수 지속 시간", "h",
           "셀마다 수심이 침수 기준 이상이었던 10분 구간 수 x 구간 길이를 범위의 유효 격자 전체로 평균", ("region",), "event",
           "구간 누적 시간이며 한 번의 연속 침수 기간이 아니다. 마른 셀도 0으로 평균에 들어간다."),
    Metric("flood_duration_max_h", "최대 침수 지속 시간", "h", "셀별 침수 누적 시간의 최댓값", ("region",), "event",
           "구간 누적 시간이며 한 번의 연속 침수 기간이 아니다."),
    Metric("after_rain_duration_mean_h", "강우 없는 침수 평균 시간", "h",
           "셀의 관측소 최근 60분 강우가 0인데 수심이 침수 기준 이상이었던 구간의 누적 시간을 유효 격자 전체로 평균",
           ("region",), "event", "실제 강우 종료 시각부터 연속으로 잰 시간이 아니다. 비가 다시 온 뒤의 구간도 더해진다. "
           "계산 시작 후 60분 창이 다 차기 전의 첫 50분은 세지 않는다."),
    Metric("after_rain_duration_max_h", "강우 없는 침수 최대 시간", "h", "위 누적 시간의 셀별 최댓값", ("region",), "event",
           "실제 강우 종료 시각부터 연속으로 잰 시간이 아니다."),
    Metric("post_rain_flood_h", "강우 종료 후 침수 지속", "h",
           "지역 누적 강우가 사건 총량의 95%에 이른 저장 시각(강우 종료)부터 침수 면적이 그때의 10% 이하로 줄 때까지의 시간",
           ("region",), "event", "기록이 끝날 때까지 줄지 않은 지역은 기록 끝까지의 시간이며 실제로는 더 길다. 강우 종료 시점에 침수가 없으면 0이다."),
    Metric("rain_end_flooded_area_m2", "강우 종료 시 침수 면적", "m2", "강우 종료(누적 강우 95%) 저장 시각의 침수 면적",
           ("region",), "event"),
    Metric("post_rain_remaining_share", "기록 끝 잔존 침수 비율", "ratio", "마지막 저장 시각의 침수 면적 / 강우 종료 시 침수 면적",
           ("region",), "event", "강우 종료 시 침수가 없으면 값이 없다."),
    # Terrain and drainage
    Metric("elevation_mean_m", "평균 표고", "m", "FABDEM 30m 표고의 범위 평균", ("region",)),
    Metric("elevation_min_m", "최저 표고", "m", "FABDEM 30m 표고의 범위 최솟값", ("region",)),
    Metric("drainage_mean_mm_h", "평균 배수능력", "mm/h", "계산에 적용한 셀별 배수능력의 범위 평균",
           ("region", "experiment"), caution="시설 제원 기반 추정 또는 가정값이며 실제 배수량이 아니다."),
    Metric("pump_limited_share", "펌프 제한 비율", "ratio", "배수능력이 빗물펌프장 용량으로 정해진 셀의 비율", ("region",)),
    Metric("valid_area_m2", "계산 격자 면적", "m2", "범위 안 계산 격자의 면적", ("region",)),
    Metric("coverage", "계산 범위 포함 비율", "ratio", "행정구역 면적 중 계산 격자에 포함된 비율", ("region",)),
    # Calculation performance
    Metric("calculation_seconds", "계산 시간", "s", "물리 계산에 쓴 시간(구간 단위면 그 10분 입력 하나)",
           ("run", "series", "experiment"), caution="결과 저장, 비교, 지도 렌더링 시간은 포함하지 않는다."),
    Metric("speedup", "속도 배율", "x", "Reference 계산 시간 / Optimized 계산 시간", ("run", "series", "experiment"),
           caution="1보다 크면 Optimized가 빠르다."),
    Metric("runtime_reduction_pct", "계산 시간 단축률", "%", "(1 - Optimized 시간 / Reference 시간) x 100", ("run", "experiment")),
    Metric("active_block_ratio_step_weighted", "유출 계산이 필요한 블록의 비율(계산 단계 기준)", "ratio",
           "물리 단계마다의 활성 Block 수를 단계 수로 가중한 비율(구간 단위면 그 구간 안의 단계 가중)",
           ("run", "series", "experiment")),
    Metric("active_block_ratio_interval_mean", "유출 계산이 필요한 블록의 비율(10분 구간 평균)", "ratio", "10분 구간별 활성 Block 비율의 단순 평균",
           ("run", "experiment"), caution="단계 수가 많은 호우 구간의 비중이 단계 가중 값보다 작다."),
    Metric("outflow_calls", "유출 계산 횟수", "count", "셀 단위 유출 계산 커널 호출 횟수", ("run", "series", "experiment")),
    Metric("physical_steps", "계산 단계 수", "count", "CFL 조건으로 정한 물리 계산 단계 수", ("run", "series", "experiment")),
    Metric("interval_calculation_median_s", "10분 입력 하나의 계산 시간(중앙값)", "s", "10분 입력 하나의 계산 시간 중앙값", ("experiment",)),
    Metric("interval_calculation_p95_s", "10분 입력 하나의 계산 시간(상위 5%)", "s", "10분 입력 하나의 계산 시간 95번째 백분위", ("experiment",)),
    Metric("end_to_end_latency_s", "입력에서 결과까지 걸린 시간(중앙값)", "s", "송신 예정 시각부터 결과 공개까지 걸린 시간의 중앙값", ("experiment",)),
    Metric("end_to_end_latency_p95_s", "입력에서 결과까지 걸린 시간(상위 5%)", "s", "송신 예정 시각부터 결과 공개까지 걸린 시간의 95번째 백분위", ("experiment",)),
    Metric("end_to_end_latency_max_s", "입력에서 결과까지 걸린 시간(최대)", "s", "송신 예정 시각부터 결과 공개까지 걸린 시간의 최댓값", ("experiment",)),
    Metric("received_to_published_s", "받은 뒤 결과까지 걸린 시간(중앙값)", "s", "수신 시각부터 결과 공개까지의 시간 중앙값", ("experiment",)),
    Metric("deadline_miss_ratio", "제시간에 처리하지 못한 입력의 비율", "ratio", "다음 입력 예정 시각(입력 주기)을 넘겨 공개한 구간의 비율", ("experiment",)),
    Metric("throughput_per_s", "초당 처리한 입력 수", "구간/s", "초당 처리한 10분 입력 구간 수", ("experiment",)),
    Metric("backpressure_seconds", "송신 대기 시간", "s", "Queue가 차서 송신기가 기다린 총 시간", ("experiment",)),
    Metric("peak_rss_mb", "최대 메모리", "MB", "수신 소비자 프로세스의 최대 RSS", ("experiment",)),
    Metric("block_count", "블록 수", "count", "유효 격자를 덮는 계산 Block 수", ("experiment",)),
    Metric("boundary_cell_share", "블록 경계에 닿은 격자의 비율", "ratio", "Block 경계에 닿은 유효 셀의 비율", ("experiment",)),
    Metric("approx_relative_error_pct", "근사 분위수 상대 오차", "%", "고정 크기 요약으로 근사한 분위수와 정확한 값의 상대 오차",
           ("experiment",)),
    # Rain event statistics (rainfall EDA)
    Metric("event_duration_h", "사건 길이", "h", "강우 사건의 시작부터 끝까지 시간", ("experiment",)),
    Metric("gauge_mean_total_mm", "관측소 평균 누적 강우", "mm", "사건 동안 관측소별 누적 강우의 평균", ("experiment",),
           caution="관측소 평균이며 면적 가중 강우가 아니다."),
    Metric("gauge_peak_10min_mm", "관측소 최대 10분 강우", "mm", "사건 중 한 관측소의 10분 강우 최댓값", ("experiment",)),
    Metric("gauge_peak_60min_mm", "관측소 최대 60분 강우", "mm", "사건 중 한 관측소의 60분 누적 강우 최댓값", ("experiment",)),
    Metric("spatial_cv", "관측소 사이 강우 차이(변동계수)", "ratio", "관측소별 사건 누적 강우의 변동계수(클수록 국지적)", ("experiment",)),
    Metric("wet_gauge_fraction", "강우 관측소 비율", "ratio", "강우가 있던 구간에서 비가 온 관측소 비율의 평균", ("experiment",)),
    # Observed flood trace
    Metric("observed_overlap_share", "침수흔적도와 겹치는 비율", "ratio",
           "서울시 침수흔적도 면적 중 사건 최대 수심이 침수 기준 이상인 면적의 비율", ("run", "experiment"),
           caution="흔적도는 수심을 기록하지 않으므로 수심 정확도가 아니다. 흔적도 밖이 실제로 마른 곳이라는 보장도 없다."),
)}

FRAME_METRICS = tuple(m.id for m in METRICS.values() if "region" in m.scopes and m.time == "frame")


def get(metric_id):
    return METRICS.get(metric_id)


def catalog_text(scopes=None):
    """One line per metric for the planner prompt: id [unit; scopes; time] meaning."""
    lines = []
    for m in METRICS.values():
        if scopes and not set(m.scopes) & set(scopes):
            continue
        time = {"event": "사건 전체", "frame": "저장 시각 필요", "either": "시각 또는 사건 전체", "static": ""}[m.time]
        tags = "/".join(m.scopes) + (f"; {time}" if "region" in m.scopes and time else "")
        lines.append(f"{m.id} [{m.unit}; {tags}] {m.label}: {m.description}" + (f" ({m.caution})" if m.caution else ""))
    return "\n".join(lines)


# Region metrics --------------------------------------------------------------------------------------------------

class Groups:
    """Region id per valid cell (-1 elsewhere) and the reductions every region metric uses."""

    def __init__(self, run, ids, items, level):
        self.run = run
        self.level = level
        self.items = items
        self.size = len(items)
        self.inside = ids >= 0
        self.ids = ids[self.inside].astype(np.intp)
        self.cells = np.bincount(self.ids, minlength=self.size)
        gauges = run.gauge_map()[self.inside]
        count = len(run.info["gauges"])
        self.gauge_counts = np.bincount(self.ids * count + gauges, minlength=self.size * count).reshape(self.size, count)

    def per_cell(self, values):
        return np.asarray(values)[self.inside]

    def ratio(self, values):
        return np.divide(values, self.cells, out=np.full(self.size, np.nan), where=self.cells > 0)

    def count(self, condition):
        return np.bincount(self.ids, weights=self.per_cell(condition).astype(np.float64), minlength=self.size)

    def mean(self, values):
        values = self.per_cell(values).astype(np.float64)
        finite = np.isfinite(values)
        total = np.bincount(self.ids[finite], weights=values[finite], minlength=self.size)
        cells = np.bincount(self.ids[finite], minlength=self.size)
        return np.divide(total, cells, out=np.full(self.size, np.nan), where=cells > 0)

    def extreme(self, values, maximum=True):
        values = self.per_cell(values).astype(np.float64)
        finite = np.isfinite(values)
        out = np.full(self.size, -np.inf if maximum else np.inf)
        (np.maximum if maximum else np.minimum).at(out, self.ids[finite], values[finite])
        out[~np.isfinite(out)] = np.nan
        return out

    def rain(self, gauge_values):
        """Area-weighted mean of per-gauge values; each cell takes its nearest gauge."""
        return self.ratio(self.gauge_counts @ np.asarray(gauge_values, dtype=np.float64))


class MissingData(Exception):
    """A metric whose source data this run does not have; the column is reported as unavailable, not as zero."""


class RegionMetrics:
    """Columns of region metrics for one run, grouping, time and flood threshold; each column is computed once."""

    def __init__(self, run, groups, when, threshold):
        self.run = run
        self.groups = groups
        self.when = when
        self.threshold = threshold
        self.columns = {}
        self.details = {}

    def column(self, metric_id):
        if metric_id not in self.columns:
            self.columns[metric_id] = np.asarray(REGION_FUNCTIONS[metric_id](self), dtype=np.float64)
        return self.columns[metric_id]

    # Shared sources
    def depth(self):
        if self.when == "event_maximum":
            raise MissingData("이 지표에는 저장 시각이 필요합니다.")
        return self.run.depth(self.when)

    def maximum(self):
        path = self.run.directory / "maximum.npz"
        if not path.is_file():
            raise MissingData("사건 최대 수심은 모든 구간을 완료한 실행에만 저장됩니다.")
        return self.run.maximum()

    def persistence(self, key):
        try:
            counts = self.run.persistence()
        except (ValueError, OSError, KeyError) as exc:  # The run's own message says which record is missing.
            raise MissingData(str(exc)) from exc
        values = counts[key] * counts["hours_per_count"]
        return np.where(self.run.valid, values, np.nan)

    def frame_rain(self, key):
        if self.when == "event_maximum":
            raise MissingData("이 지표에는 저장 시각이 필요합니다.")
        frame = self.run.frames[self.when]
        if key not in frame:
            raise MissingData("이 실행에는 해당 강우 요약이 저장되지 않았습니다.")
        return self.groups.rain(frame[key])

    def rain_frames(self):
        return np.array([f["rain_interval_mm"] for f in self.run.frames], dtype=np.float64)

    def simultaneous(self):
        """Per-frame flooded cell counts of every region: one pass over the stored frames, kept for this analysis."""
        if "simultaneous" not in self.details:
            from .analysis import region_series
            groups = self.groups
            if groups.level in regions.LEVELS:
                table = region_series(self.run, self.threshold)[groups.level]
                counts = table["flooded_share"] * table["cells"]
            else:
                rows = []
                for i in range(len(self.run.frames)):
                    rows.append(groups.count(np.asarray(self.run.depth(i)) >= self.threshold))
                    self.run._cache.pop(("depth", i), None)
                counts = np.array(rows)
            self.details["simultaneous"] = counts
        return self.details["simultaneous"]

    def elevation(self):
        return self.run.elevation()

    def drainage(self):
        try:
            return self.run.drainage()
        except (ValueError, OSError) as exc:
            raise MissingData(str(exc)) from exc


RAIN_END_SHARE = 0.95
RECESSION_SHARE = 0.1


def _post_rain(rm):
    """Per region: the stored frame where cumulative rain reaches 95% of its event total, the flooded cells then, the
    hours until the flooded cells fall to 10% of that, and whether the record ended first (censored)."""
    if "post_rain" not in rm.details:
        counts = np.asarray(rm.simultaneous(), dtype=np.float64)
        rain = np.cumsum(rm.rain_frames() @ rm.groups.gauge_counts.T, axis=0)
        hours = float(rm.run.info.get("save_every") or 1) * 600 / 3600
        size = rm.groups.size
        end = np.full(size, -1)
        duration = np.full(size, np.nan)
        censored = np.zeros(size, bool)
        at_end = np.full(size, np.nan)
        for j in range(size):
            if rm.groups.cells[j] == 0 or rain[-1, j] <= 0:
                continue
            e = int(np.argmax(rain[:, j] >= RAIN_END_SHARE * rain[-1, j]))
            end[j] = e
            at_end[j] = counts[e, j]
            if counts[e, j] <= 0:
                duration[j] = 0.0
                continue
            below = np.flatnonzero(counts[e:, j] <= RECESSION_SHARE * counts[e, j])
            censored[j] = below.size == 0
            duration[j] = (below[0] if below.size else len(counts) - 1 - e) * hours
        rm.details["post_rain"] = {"end": end, "duration": duration, "censored": censored, "at_end": at_end,
                                   "last": counts[-1]}
    return rm.details["post_rain"]


def _post_rain_remaining(rm):
    post = _post_rain(rm)
    return np.divide(post["last"], post["at_end"], out=np.full(rm.groups.size, np.nan), where=post["at_end"] > 0)


def _peak_simultaneous_area(rm):
    counts = rm.simultaneous()
    peak = counts.argmax(axis=0)
    rm.details["peak_simultaneous_frame"] = peak
    return counts.max(axis=0) * CELL_AREA_M2


REGION_FUNCTIONS = {
    "event_rain_mm": lambda rm: rm.groups.rain(rm.rain_frames().sum(axis=0)),
    "rain_interval_mm": lambda rm: rm.frame_rain("rain_interval_mm"),
    "rain_60min_mm": lambda rm: rm.frame_rain("sliding_mm"),
    "rain_decaying_mm": lambda rm: rm.frame_rain("decaying_mm"),
    "peak_10min_rain_mm": lambda rm: np.where(rm.groups.cells > 0, (rm.rain_frames() @ rm.groups.gauge_counts.T).max(axis=0)
                                              / np.maximum(rm.groups.cells, 1), np.nan),
    "max_depth_m": lambda rm: rm.groups.extreme(rm.maximum() if rm.when == "event_maximum" else rm.depth()),
    "mean_depth_m": lambda rm: rm.groups.mean(rm.depth()),
    "flooded_area_m2": lambda rm: rm.groups.count(np.asarray(rm.depth()) >= rm.threshold) * CELL_AREA_M2,
    "flooded_share": lambda rm: rm.groups.ratio(rm.groups.count(np.asarray(rm.depth()) >= rm.threshold)),
    "event_flooded_area_m2": lambda rm: rm.groups.count(rm.maximum() >= rm.threshold) * CELL_AREA_M2,
    "event_flooded_share": lambda rm: rm.groups.ratio(rm.groups.count(rm.maximum() >= rm.threshold)),
    "peak_simultaneous_flooded_area_m2": _peak_simultaneous_area,
    "peak_simultaneous_flooded_share": lambda rm: rm.groups.ratio(_peak_simultaneous_area(rm) / CELL_AREA_M2),
    "flood_duration_mean_h": lambda rm: rm.groups.mean(rm.persistence("wet")),
    "flood_duration_max_h": lambda rm: rm.groups.extreme(rm.persistence("wet")),
    "after_rain_duration_mean_h": lambda rm: rm.groups.mean(rm.persistence("after_rain")),
    "after_rain_duration_max_h": lambda rm: rm.groups.extreme(rm.persistence("after_rain")),
    "post_rain_flood_h": lambda rm: _post_rain(rm)["duration"],
    "rain_end_flooded_area_m2": lambda rm: _post_rain(rm)["at_end"] * CELL_AREA_M2,
    "post_rain_remaining_share": _post_rain_remaining,
    "elevation_mean_m": lambda rm: rm.groups.mean(rm.elevation()),
    "elevation_min_m": lambda rm: rm.groups.extreme(rm.elevation(), maximum=False),
    "drainage_mean_mm_h": lambda rm: rm.groups.mean(rm.drainage()[0]),
    "pump_limited_share": lambda rm: rm.groups.mean(rm.drainage()[1] == drainage.PUMP),
    "valid_area_m2": lambda rm: np.where(rm.groups.cells > 0, rm.groups.cells * CELL_AREA_M2, np.nan),
    "coverage": lambda rm: np.array([min(1.0, c * CELL_AREA_M2 / item["area_m2"]) if item.get("area_m2") and c else np.nan
                                     for c, item in zip(rm.groups.cells, rm.groups.items)]),
}
assert set(REGION_FUNCTIONS) == {m.id for m in METRICS.values() if "region" in m.scopes}


# Run and interval metrics ----------------------------------------------------------------------------------------

def run_values(run):
    """Run-level metrics from run.json and the frames; a metric the run did not record is absent."""
    info = run.info
    performance = info.get("performance") or {}
    values = {
        "calculation_seconds": info.get("calculation_seconds"),
        "max_depth_m": info.get("maximum_depth_m"),
        "outflow_calls": info.get("cumulative_cell_updates"),
        "physical_steps": info.get("step_count"),
    }
    if run.mode == "optimized":
        values["active_block_ratio_step_weighted"] = info.get("step_weighted_active_block_ratio", info.get("active_block_ratio"))
        ratios = [f.get("active_block_ratio") for f in run.frames if f.get("active_block_ratio") is not None]
        values["active_block_ratio_interval_mean"] = float(np.mean(ratios)) if ratios else None
        if performance.get("speedup"):
            values["speedup"] = performance["speedup"]
        if performance.get("time_reduction") is not None:
            values["runtime_reduction_pct"] = performance["time_reduction"] * 100
    overlap = (info.get("observed_overlap") or {}).get("observed_coverage")
    if overlap is not None:
        values["observed_overlap_share"] = overlap
    return {key: float(value) for key, value in values.items() if value is not None}


def interval_series(run, metric_id, start, end):
    """Values per stored interval for the run-level series metrics; None when the run did not record them."""
    frames = run.frames
    previous = frames[start - 1] if start > 0 else None
    rows = frames[start:end + 1]
    if metric_id == "calculation_seconds":
        values = [f.get("update_latency_seconds") for f in rows]
    elif metric_id == "active_block_ratio_step_weighted":
        values = [f.get("active_block_ratio") for f in rows] if run.mode == "optimized" else [None] * len(rows)
    elif metric_id in ("outflow_calls", "physical_steps"):
        key = "cumulative_cell_updates" if metric_id == "outflow_calls" else "step_count"
        before = [previous[key] if previous else 0] + [f[key] for f in rows]
        values = list(np.diff(before).astype(float))
    elif metric_id == "speedup":
        if run.mode != "optimized" or not run.info.get("reference_id"):
            raise MissingData("구간별 속도 배율에는 연결된 Reference 실행이 필요합니다.")
        reference = {f["time"]: f.get("update_latency_seconds") for f in run.reference().frames}
        values = [reference.get(f["time"]) / f["update_latency_seconds"]
                  if reference.get(f["time"]) and f.get("update_latency_seconds") else None for f in rows]
    else:
        raise KeyError(metric_id)
    if all(v is None for v in values):
        raise MissingData(f"이 실행에는 {METRICS[metric_id].label} 기록이 없습니다.")
    return np.array([np.nan if v is None else float(v) for v in values])


def flood_window_distribution(directory, hours, minimum_intervals):
    """Read the latest committed exact window snapshot for an API or analysis caller."""
    width = hours * 6
    if width not in WINDOWS or not 1 <= minimum_intervals <= width:
        raise ValueError("Choose 6, 12, or 24 hours and a minimum within that window.")
    city_path = directory / SEOUL_MAPPING
    if city_path.is_file():
        city = np.load(city_path)
    else:
        # Older streams can recover the mask from any retained frame grid in the same stream.
        from .analysis import RunData
        from .data import dataset_dir

        status = json.loads((directory / "stream.json").read_text(encoding="utf-8"))
        frame_root = directory.parent.parent / "frames"
        run_id = next((segment["run_id"] for segment in reversed(status.get("segments") or [])
                       if segment.get("run_id") and (frame_root / segment["run_id"] / "valid.npy").is_file()), None)
        if run_id is None:
            raise FileNotFoundError("This stream has no saved grid for Seoul flood statistics.")
        run = RunData(frame_root, dataset_dir(), run_id)
        city = run.seoul[run.valid]
    with np.load(directory / SNAPSHOT) as snapshot:
        as_of = parse_utc(str(snapshot["as_of"]))
        observed = int(snapshot["intervals"])
        cells = int(snapshot["valid_cells"])
        key = f"counts_{width}"
        result = {
            "status": "complete" if key in snapshot.files else "incomplete",
            "method": "exact_bit_buffer",
            "as_of": utc(as_of),
            "window_hours": hours,
            "required_intervals": width,
            "observed_intervals": min(observed, width),
            "valid_cells": int(city.sum()),
            "scope": "seoul",
            "minimum_depth_m": FLOOD_DEPTH_M,
            "minimum_flooded_intervals": minimum_intervals,
        }
        if city.shape != (cells,):
            raise ValueError("Flood window and Seoul mask shapes do not match.")
        if key not in snapshot.files:
            return result
        qualifies = snapshot[key] >= minimum_intervals
    ids = np.load(directory / DONG_MAPPING)
    if ids.shape != (cells,) or qualifies.shape != ids.shape:
        raise ValueError("Flood window and administrative map shapes do not match.")
    dongs = regions.catalog().items["dong"]
    mapped = (ids >= 0) & city
    population = np.bincount(ids[mapped], minlength=len(dongs))
    flooded = np.bincount(ids[mapped & qualifies], minlength=len(dongs))
    totals = int(np.count_nonzero(qualifies & city))
    ranking = []
    for index in np.flatnonzero(population):
        item = dongs[index]
        ranking.append({"code": item["code"], "name": item["name"], "district": item["district_name"],
                        "valid_cells": int(population[index]), "flooded_cells": int(flooded[index]),
                        "flooded_share": float(flooded[index] / population[index])})
    ranking.sort(key=lambda row: (-row["flooded_share"], row["code"]))
    for position, row in enumerate(ranking, start=1):
        row["rank"] = position if row["flooded_cells"] else None
    return {**result, "window_start": utc(as_of - width * INTERVAL), "flooded_cells": totals,
            "flooded_share": totals / result["valid_cells"] if result["valid_cells"] else None, "dongs": ranking}
