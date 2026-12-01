"""Recorded research experiments as rows of conditions and registry metrics, read from docs/results.

Every value comes from the stored result files. Derived values (speedup, reduction) are computed here from the
stored medians and marked as derived. A repeated measurement keeps its median as the value and its min and max.
"""

import csv
from functools import lru_cache
import json

from .data import ROOT

RESULTS = ROOT / "docs/results"
MODE = {"reference": "Reference", "optimized": "Optimized", "common": "공통"}


class Experiment:
    def __init__(self, id, title, description, conditions, fixed, sources, rows, comparisons, notes=()):
        self.id = id
        self.title = title
        self.description = description
        self.conditions = conditions      # condition key -> label
        self.fixed = fixed                # conditions shared by every row
        self.sources = sources
        self.rows = rows                  # [{"conditions": {...}, "values": {metric: v}, "ranges": {...}, "derived": [...]}]
        self.comparisons = comparisons
        self.notes = list(notes)

    def metrics(self):
        return sorted({m for row in self.rows for m in row["values"]})

    def condition_values(self, key):
        return sorted({row["conditions"].get(key) for row in self.rows if row["conditions"].get(key) is not None},
                      key=lambda v: (isinstance(v, str), v))


def spread(value):
    """(median, [min, max], runs) from a stored {median, min, max} or a plain number."""
    if isinstance(value, dict):
        return value.get("median"), [value.get("min"), value.get("max")], None
    return value, None, None


def row(conditions, values, ranges=None, derived=(), runs=None):
    clean = {k: float(v) for k, v in values.items() if v is not None}
    return {"conditions": conditions, "values": clean, "ranges": {k: r for k, r in (ranges or {}).items() if r and k in clean},
            "derived": [d for d in derived if d in clean], "runs": runs}


def read_json(path):
    return json.loads((RESULTS / path).read_text(encoding="utf-8"))


def read_csv(path):
    with open(RESULTS / path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def number(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def drainage_sensitivity():
    data = read_json("drainage-sensitivity/summary.json")
    rows = []
    equal = []
    for key, item in data.items():
        if key == "conditions":
            continue
        scale = float(item["drainage_scale"])
        for mode in ("reference", "optimized"):
            seconds, bounds, _ = spread(item[mode]["calculation_seconds"])
            values = {"calculation_seconds": seconds, "peak_rss_mb": spread(item[mode].get("peak_rss_mb"))[0]}
            derived = []
            if mode == "optimized":
                values.update(runtime_reduction_pct=item["time_reduction"] * 100, speedup=item["speedup"],
                              active_block_ratio_step_weighted=item["step_weighted_active_block_ratio"],
                              active_block_ratio_interval_mean=item["interval_averaged_active_block_ratio"],
                              outflow_calls=item["outflow_calls"], physical_steps=item["steps"])
            rows.append(row({"drainage_scale": scale, "mode": mode}, values, {"calculation_seconds": bounds}, derived,
                            item[mode].get("runs")))
        observed = item.get("observed") or {}
        rows.append(row({"drainage_scale": scale, "mode": "common"}, {
            "drainage_mean_mm_h": item.get("applied_drainage_mean_mm_h_all_valid_cells"),
            "max_depth_m": item.get("event_max_depth_m"),
            "event_flooded_area_m2": item["ever_flooded_area_km2"] * 1e6 if item.get("ever_flooded_area_km2") is not None else None,
            "peak_simultaneous_flooded_area_m2": item["max_concurrent_flooded_km2"] * 1e6
            if item.get("max_concurrent_flooded_km2") is not None else None,
            "observed_overlap_share": observed.get("overlap_over_observed", observed.get("observed_coverage"))
            if isinstance(observed, dict) else None,
            "physical_steps": item.get("steps")}))
        equal.append(bool((item.get("equality") or {}).get("bitwise_equal")))
    return Experiment(
        "drainage_sensitivity", "배수능력 민감도",
        "시설 기반 배수능력에 보정계수를 곱해 같은 극한 호우를 다시 계산하고, 배수 가정이 계산 효율과 침수 상태에 주는 영향을 본 실험",
        {"drainage_scale": "배수 보정계수", "mode": "계산 방식"}, data["conditions"], ["drainage-sensitivity/summary.json"], rows,
        [{"comparison_type": "algorithm_equivalence", "same_physical_conditions": True,
          "pairs": "같은 배수 보정계수의 Reference와 Optimized", "bitwise_equal": all(equal),
          "meaning": "수심 배열이 비트 단위로 같은지 본 구현 일치 검증"},
         {"comparison_type": "scenario_difference", "same_physical_conditions": False, "changed_parameters": ["drainage_scale"],
          "meaning": "배수 가정이 다른 모의 상태의 차이이며 계산 오차가 아니다"}],
        ["보정계수 1.0의 값은 Block 크기 실험의 극한 호우 16x16과 Reference 실행에서 가져왔다.",
         "계산 시간은 세 번 측정한 중앙값이다.", "한 극한 호우 사건과 한 측정 환경의 결과다."])


def block_size():
    data = read_json("block-size/summary.json")
    rows = []
    equal = []
    for event in ("extreme", "localized"):
        item = data.get(event)
        if not item:
            continue
        seconds, bounds, _ = spread(item["reference"]["calculation_seconds"])
        rows.append(row({"event": event, "block_cells": None, "mode": "reference"},
                        {"calculation_seconds": seconds, "outflow_calls": item["reference"].get("outflow_calls"),
                         "peak_rss_mb": spread(item["reference"].get("peak_rss_mb"))[0]}, {"calculation_seconds": bounds}))
        for size in (8, 16, 32):
            run = item.get(f"optimized_{size}")
            if not run:
                continue
            seconds, bounds, _ = spread(run["calculation_seconds"])
            rows.append(row({"event": event, "block_cells": size, "mode": "optimized"}, {
                "calculation_seconds": seconds, "runtime_reduction_pct": run["time_reduction"] * 100, "speedup": run["speedup"],
                "active_block_ratio_step_weighted": run["step_weighted_active_block_ratio"],
                "active_block_ratio_interval_mean": run["interval_averaged_active_block_ratio"],
                "outflow_calls": run["outflow_calls"], "physical_steps": run["steps"], "block_count": run.get("blocks"),
                "peak_rss_mb": spread(run.get("peak_rss_mb"))[0]}, {"calculation_seconds": bounds}))
            equal.append(bool((run.get("equality") or {}).get("bitwise_equal")))
    for size, structure in data.get("block_structure", {}).items():
        rows.append(row({"event": None, "block_cells": int(size), "mode": "common"},
                        {"block_count": structure["blocks"], "boundary_cell_share": structure["boundary_share"]}))
    return Experiment(
        "block_size", "Block 크기",
        "8x8, 16x16, 32x32 Block으로 극한 호우와 국지성 호우를 계산해 Block 관리 비용과 건너뛴 계산의 균형을 본 실험",
        {"event": "강우 사건", "block_cells": "Block 한 변 셀 수", "mode": "계산 방식"}, {"threads": 4, "drainage_scale": 1.0},
        ["block-size/summary.json"], rows,
        [{"comparison_type": "algorithm_equivalence", "same_physical_conditions": True,
          "pairs": "같은 사건의 Reference와 각 Block 크기 Optimized", "bitwise_equal": all(equal),
          "meaning": "Block 크기와 무관하게 수심이 같은지 본 구현 일치 검증"}],
        ["계산 시간은 세 번 측정한 중앙값이다. Reference는 Block을 쓰지 않으므로 Block 크기와 무관하다."])


def resource_scaling():
    data = read_json("resource-scaling/summary.json")
    rows = []
    equal = []
    for item in data["table"]:
        threads = int(item["threads"])
        for mode in ("reference", "optimized"):
            m = item[mode]
            seconds, bounds, _ = spread(m["calculation_seconds"])
            values = {"calculation_seconds": seconds,
                      "interval_calculation_median_s": spread(m.get("interval_calculation_median_s"))[0],
                      "interval_calculation_p95_s": spread(m.get("interval_calculation_p95_s"))[0],
                      "end_to_end_latency_s": spread(m.get("e2e_median_s"))[0],
                      "end_to_end_latency_p95_s": spread(m.get("e2e_p95_s"))[0],
                      "end_to_end_latency_max_s": spread(m.get("e2e_max_s"))[0],
                      "deadline_miss_ratio": spread(m.get("deadline_miss_rate"))[0],
                      "throughput_per_s": spread(m.get("throughput_per_s"))[0],
                      "backpressure_seconds": spread(m.get("backpressure_blocked_seconds"))[0],
                      "peak_rss_mb": spread(m.get("peak_rss_mb"))[0], "physical_steps": spread(m.get("steps"))[0]}
            if mode == "optimized":
                values.update(speedup=item.get("speedup"),
                              runtime_reduction_pct=item["time_reduction"] * 100 if item.get("time_reduction") is not None else None)
            rows.append(row({"threads": threads, "mode": mode}, values, {"calculation_seconds": bounds}, runs=m.get("runs")))
        equal.append(bool((item.get("equality") or {}).get("bitwise_equal")))
    return Experiment(
        "resource_scaling", "CPU 스레드 수",
        "입력 주기 2초로 극한 호우 정점 8시간을 보내며 스레드 수 1, 2, 4에서 계산 시간, 지연, 기한 초과를 본 실험",
        {"threads": "스레드 수", "mode": "계산 방식"}, data["conditions"], ["resource-scaling/summary.json"], rows,
        [{"comparison_type": "algorithm_equivalence", "same_physical_conditions": True,
          "pairs": "같은 스레드 수의 Reference와 Optimized", "bitwise_equal": all(equal),
          "meaning": "수심 배열이 비트 단위로 같은지 본 구현 일치 검증"}],
        ["값은 세 번 측정한 중앙값이다.", "처리 기한은 입력 주기 2초다.", "지연은 송신 예정 시각부터 결과 공개까지다."])


def stream_events():
    data = read_json("stream/summary.json")
    selected = {item["kind"]: item for item in read_json("eda/selected_events.json")}
    rows = []
    equal = []
    for item in data["events"]:
        event = item["event"]
        for mode in ("reference", "optimized"):
            m = item[mode]
            seconds, bounds, _ = spread(m["calculation_seconds"])
            values = {"calculation_seconds": seconds,
                      "interval_calculation_median_s": spread(m.get("interval_latency_median_s"))[0],
                      "interval_calculation_p95_s": spread(m.get("interval_latency_p95_s"))[0],
                      "throughput_per_s": spread(m.get("throughput_per_s"))[0], "peak_rss_mb": spread(m.get("peak_rss_mb"))[0],
                      "physical_steps": m.get("steps")}
            derived = []
            if mode == "optimized":
                reference = spread(item["reference"]["calculation_seconds"])[0]
                values.update(active_block_ratio_step_weighted=m.get("step_weighted_active_block_ratio"),
                              active_block_ratio_interval_mean=m.get("interval_averaged_active_block_ratio"),
                              runtime_reduction_pct=item["time_reduction"] * 100,
                              speedup=reference / seconds if reference and seconds else None)
                derived = ["speedup"]
            rows.append(row({"event": event, "mode": mode}, values, {"calculation_seconds": bounds}, derived, m.get("runs")))
        rain = selected.get(event)
        if rain:
            rows.append(row({"event": event, "mode": "common"}, {
                "event_duration_h": rain.get("duration_h"), "gauge_mean_total_mm": rain.get("mean_total_mm"),
                "gauge_peak_10min_mm": rain.get("peak_10min_mm"), "gauge_peak_60min_mm": rain.get("peak_60min_mm"),
                "spatial_cv": rain.get("spatial_cv"), "wet_gauge_fraction": rain.get("mean_wet_gauge_fraction")}))
        equal.append(bool((item.get("accuracy") or {}).get("bitwise_equal")))
    return Experiment(
        "stream_events", "강우 사건별 성능",
        "강우 유형이 다른 대표 사건 5개를 스트림으로 보내 Reference와 Optimized의 계산 시간과 활성 Block 비율을 비교한 실험. "
        "공통 행은 강우 EDA의 사건 특성이다",
        {"event": "강우 사건(extreme, localized, widespread_long, weak, dry)", "mode": "계산 방식"},
        {"threads": 4, "block_cells": 16, "drainage_scale": 1.0}, ["stream/summary.json", "eda/selected_events.json"], rows,
        [{"comparison_type": "algorithm_equivalence", "same_physical_conditions": True,
          "pairs": "같은 사건의 Reference와 Optimized", "bitwise_equal": all(equal),
          "meaning": "수심 배열이 비트 단위로 같은지 본 구현 일치 검증"}],
        ["계산 시간은 세 번 측정한 중앙값이다. speedup은 저장된 중앙값으로 계산했다."])


def input_rate():
    data = read_json("stream/summary.json")
    rows = []
    for item in data["rates"]:
        rows.append(row({"period_s": float(item["period_s"]), "mode": item["mode"]}, {
            "deadline_miss_ratio": item.get("deadline_miss_rate"),
            "end_to_end_latency_s": (item.get("end_to_end_from_scheduled_s") or {}).get("median"),
            "end_to_end_latency_p95_s": (item.get("end_to_end_from_scheduled_s") or {}).get("p95"),
            "end_to_end_latency_max_s": (item.get("end_to_end_from_scheduled_s") or {}).get("max"),
            "interval_calculation_median_s": (item.get("processing_latency_s") or {}).get("median"),
            "interval_calculation_p95_s": (item.get("processing_latency_s") or {}).get("p95"),
            "throughput_per_s": item.get("throughput_per_s"), "backpressure_seconds": item.get("backpressure_blocked_seconds"),
            "peak_rss_mb": item.get("peak_rss_mb")}, runs=1))
    return Experiment(
        "input_rate", "입력 속도",
        "극한 호우 정점 8시간(48구간)을 여러 배속으로 보내 입력 주기별 지연과 기한 초과를 본 실험",
        {"period_s": "입력 주기(초)", "mode": "계산 방식"}, {"threads": 4, "block_cells": 16, "queue": 4},
        ["stream/summary.json"], rows, [],
        ["배속마다 한 번씩 실행했다.", "처리 기한은 입력 주기와 같다.", "지연에는 매 구간 수심 저장이 포함된다."])


def stream_year():
    data = read_json("stream/summary.json")["year"]
    memory = read_json("stream/memory.json")
    rows = [row({"run": "2022년 전체", "mode": "optimized"}, {
        "calculation_seconds": data.get("calculation_seconds"), "peak_rss_mb": data.get("peak_rss_mb"),
        "throughput_per_s": data.get("throughput_per_s"),
        "interval_calculation_median_s": (data.get("processing_latency_s") or {}).get("median"),
        "interval_calculation_p95_s": (data.get("processing_latency_s") or {}).get("p95"),
        "active_block_ratio_step_weighted": (data.get("active_block_ratio") or {}).get("step_weighted_active_block_ratio"),
        "active_block_ratio_interval_mean": (data.get("active_block_ratio") or {}).get("interval_averaged_active_block_ratio")}),
        row({"run": "고정 크기 요약 재실행", "mode": "optimized"}, {
            "calculation_seconds": memory.get("calculation_seconds"), "peak_rss_mb": memory.get("peak_rss_mb"),
            "received_to_published_s": ((memory.get("exact") or {}).get("end_to_end_from_received_s") or {}).get("median")})]
    for statistic, errors in (memory.get("approximate_relative_error") or {}).items():
        for quantile, value in errors.items():
            rows.append(row({"run": "고정 크기 요약 재실행", "statistic": statistic, "quantile": quantile, "mode": "common"},
                            {"approx_relative_error_pct": value * 100}))
    return Experiment(
        "stream_year", "2022년 전체 스트림과 메모리",
        "2022년 전체 10분 강우를 수신 소비자로 처리한 실행과, 실행 통계를 고정 크기 요약으로 바꾼 재실행의 메모리와 근사 오차",
        {"run": "실행", "statistic": "통계", "quantile": "분위수", "mode": "계산 방식"}, {"threads": 4, "block_cells": 16},
        ["stream/summary.json", "stream/memory.json"], rows, [],
        ["비가 없는 긴 구간은 계산을 건너뛰었다(intervals_received와 intervals_computed가 다르다)."])


def rain_events():
    # The extreme case is a segment of a longer event; the dry case is a window, not an event.
    selected = {str(item.get("segment_of_event") or item["event"]): item["kind"]
                for item in read_json("eda/selected_events.json") if "event" in item}
    rows = []
    for item in read_csv("eda/events.csv"):
        rows.append(row({"event": item["event"], "start_kst": item["start_kst"], "kind": selected.get(item["event"])}, {
            "event_duration_h": number(item["duration_h"]), "gauge_mean_total_mm": number(item["mean_total_mm"]),
            "gauge_peak_10min_mm": number(item["peak_10min_mm"]), "gauge_peak_60min_mm": number(item["peak_60min_mm"]),
            "spatial_cv": number(item["spatial_cv"]), "wet_gauge_fraction": number(item["mean_wet_gauge_fraction"])}))
    return Experiment(
        "rain_events", "2022년 강우 사건 EDA",
        "2022년 서울시 10분 강우에서 나눈 강우 사건별 길이, 누적 강우, 최대 강도, 공간 분포",
        {"event": "사건 번호", "start_kst": "시작 시각", "kind": "대표 사건 유형"}, {"year": 2022}, ["eda/events.csv"], rows, [],
        ["관측소 기준 통계이며 면적 가중 강우가 아니다."])


LOADERS = {"drainage_sensitivity": drainage_sensitivity, "block_size": block_size, "resource_scaling": resource_scaling,
           "stream_events": stream_events, "input_rate": input_rate, "stream_year": stream_year, "rain_events": rain_events}
TITLES = {"drainage_sensitivity": "배수 보정계수(0.25~1.0)별 Reference, Optimized 계산 시간, 단축률, 활성 Block 비율, 침수 면적",
          "block_size": "Block 크기(8, 16, 32)와 사건(extreme, localized)별 계산 시간, 단축률, 활성 Block 비율, 관리 비용",
          "resource_scaling": "CPU 스레드 수(1, 2, 4)별 계산 시간, 지연, 기한 초과 비율, 처리량",
          "stream_events": "강우 사건 5개(extreme, localized, widespread_long, weak, dry)별 두 방식 계산 시간, 단축률, 활성 Block 비율, 사건 강우 특성",
          "input_rate": "입력 주기(초)별 두 방식의 지연, 기한 초과 비율",
          "stream_year": "2022년 전체 스트림 처리 시간, 메모리, 근사 분위수 오차",
          "rain_events": "2022년 강우 사건별 길이, 관측소 누적 강우, 최대 10분/60분 강우, 공간 변동계수"}


def catalog_text():
    """One line per experiment for the planner: its content, condition keys with recorded values, and metrics."""
    lines = []
    for key, title in TITLES.items():
        data = load(key)
        conditions = []
        for name in data.conditions:
            values = data.condition_values(name)
            shown = ", ".join(f"{v:g}" if isinstance(v, float) else str(v) for v in values[:8]) + (" 등" if len(values) > 8 else "")
            conditions.append(f"{name}({shown})")
        lines.append(f"{key}: {title}. 조건 " + "; ".join(conditions) + ". 지표 " + ", ".join(data.metrics()))
    return "\n".join(lines)


@lru_cache(maxsize=None)
def load(experiment_id):
    if experiment_id not in LOADERS:
        raise KeyError(experiment_id)
    return LOADERS[experiment_id]()
