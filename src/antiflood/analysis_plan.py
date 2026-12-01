"""Structured analysis plan: the JSON schema Solar fills in and the validator that runs before any data is read.

A plan names only server-defined operations, registry metrics and region or time specifications. It never carries
code, file paths or run settings to execute. Validation returns a normalized plan or structured errors; an error
marked retry can be sent back to the planner once, the others end the analysis with the stated status.
"""

import math
import re

from . import analysis, experiment_data, metrics, regions

TYPES = ("regional", "timeseries", "run_summary", "experiment", "run_comparison", "simulation_proposal", "unsupported")
OPERATORS = (">", ">=", "<", "<=", "top_pct", "bottom_pct")
MAX_METRICS = 8
MAX_FILTERS = 6
MAX_GROUPS = 4
MAX_LIMIT = 30
DEFAULT_PCT = 25
SIMULATION_KEYS = ("drainage", "drain_mm_h", "drainage_scale", "boundary")

FILTERS = {"type": "array", "items": {"type": "object", "properties": {
    "metric": {"type": "string"}, "op": {"type": "string", "enum": list(OPERATORS)}, "value": {"type": "number"},
    "mode": {"type": "string", "description": "experiment에서 같은 지표가 두 계산 방식에 있을 때 reference 또는 optimized"}},
    "required": ["metric", "op", "value"]}}
PROPERTIES = {
        "about": {"type": "string", "description": "질문이 무엇을 묻는지 한 문장(30자 안팎)"},
        "explain": {"type": "boolean", "description": "이유, 해석, 비교를 물으면 true, 값이나 목록만 물으면 false"},
        "selection": {"type": "string", "enum": ["rank_all", "filters", "groups"],
                      "description": "rank_all: 조건 없이 전체 순위, filters: 한 조건 묶음을 만족하는 곳, groups: 서로 다른 조건 묶음 2개 이상 비교"},
        "metrics": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6, "description": "질문에 직접 필요한 지표 ID 2~5개"},
        "group_by": {"type": "string", "enum": ["district", "dong", "none"]},
        "within": {"type": "string", "description": "group_by=dong일 때 이 자치구 안의 행정동만(예: 강남구)"},
        "region": {"type": "object", "description": "공간 범위", "properties": {
            "type": {"type": "string", "enum": ["seoul", "all", "district", "dong", "point", "bbox", "preset", "current_selection",
                                                "current_region", "current_view"]},
            "name": {"type": "string"}, "district": {"type": "string"}, "lon": {"type": "number"}, "lat": {"type": "number"},
            "radius_m": {"type": "number"}, "bounds": {"type": "array", "items": {"type": "number"}}}},
        "time": {"type": "object", "description": "regional의 기준 시각", "properties": {
            "type": {"type": "string", "enum": ["full_event", "current", "first", "last", "time"]}, "time": {"type": "string"}}},
        "time_range": {"type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"}}},
        "filters": FILTERS,
        "logic": {"type": "string", "enum": ["and", "or"]},
        "condition": {"type": "string", "description": "조건식. 예: 'event_rain_mm top 25% and event_flooded_share bottom 25%', "
                                                       "'event_rain_mm >= 200 and event_flooded_share >= 10%'"},
        "selection_groups": {"type": "array", "minItems": 2, "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "condition": {"type": "string", "description": "이 묶음의 조건식"}},
            "required": ["name", "condition"]}, "description": "selection=groups일 때 이름과 조건식을 가진 묶음 2개 이상"},
        "selection_condition": {"type": "string", "description": "selection=filters일 때 조건식. 예: 'event_rain_mm >= 200 and event_flooded_share >= 10%'"},
        "sort": {"type": "object", "properties": {"metric": {"type": "string"}, "order": {"type": "string", "enum": ["desc", "asc"]},
                                                  "mode": {"type": "string"}}},
        "sort_limit": {"type": "integer", "description": "정렬 뒤 보일 결과 수(예: 5곳이면 5)"},
        "correlate": {"type": "array", "items": {"type": "string"}, "description": "상관을 볼 지표 2개"},
        "series_metric": {"type": "string", "description": "regional 상위 지역의 저장 시각별 변화를 볼 지표"},
        "threshold_m": {"type": "number", "description": "침수 기준 수심(m), 기본 0.05"},
        "rank_intervals": {"type": "object", "properties": {
            "metric": {"type": "string"}, "order": {"type": "string", "enum": ["desc", "asc"]}, "limit": {"type": "integer"}}},
        "experiment": {"type": "string", "enum": list(experiment_data.LOADERS)},
        "where": {"type": "object", "description": "실험 조건 고정. 값 하나 또는 목록"},
        "x": {"type": "string", "description": "실험 비교 축 조건"},
        "baseline": {"description": "x의 기준값. 각 행의 기준 대비 변화를 계산"},
        "compare_with": {"type": "string", "description": "reference 또는 실행 ID 앞 6자 이상"},
        "changes": {"type": "object", "description": "simulation_proposal에서 바꿀 조건"},
        "purpose": {"type": "string"},
        "reason": {"type": "string", "description": "unsupported일 때 지금 데이터로 답할 수 없는 이유"},
        "assumptions": {"type": "array", "items": {"type": "string"}, "description": "질문 해석에 적용한 가정"},
        "asks": {"type": "array", "maxItems": 6, "description": "질문이 요구한 분석 항목을 빠짐없이 나눈 목록. 항목마다 필요한 지표 ID와 종류",
                 "items": {"type": "object", "properties": {
                     "text": {"type": "string", "description": "요구 항목(20자 안팎). 예: 강우 종료 후 침수 지속 상위 5곳"},
                     "metrics": {"type": "array", "items": {"type": "string"}},
                     "kind": {"type": "string", "enum": ["value", "series", "relation"],
                              "description": "value: 값이나 순위, series: 시간 변화, relation: 지표 사이 관계"}},
                     "required": ["text", "kind"]}},
}
# One small tool per plan type: the tool name is the plan type, so each schema carries only the fields that type uses.
TOOL_FIELDS = {
    "regional": ("plan_regional", "자치구 또는 행정동별, 또는 한 범위의 여러 지표를 한 표로 계산하고 조건, 묶음 비교, 정렬로 고른다",
                 ("about", "explain", "asks", "group_by", "within", "region", "time", "metrics", "selection", "selection_condition", "selection_groups",
                  "sort", "sort_limit", "correlate", "series_metric", "threshold_m"),
                 ("about", "explain", "asks", "group_by", "metrics", "selection")),
    "timeseries": ("plan_timeseries", "한 범위의 저장 시각별 변화와 최고값의 시각, 특정 시각이나 시간 범위의 값, 10분 구간 순위, "
                   "구간별 계산 성능과 Reference 대비 속도 배율",
                   ("about", "explain", "asks", "region", "time_range", "metrics", "rank_intervals", "correlate", "threshold_m"),
                   ("about", "explain", "asks", "metrics")),
    "experiment": ("plan_experiment", "기록된 연구 실험의 조건별 결과 비교",
                   ("about", "explain", "asks", "experiment", "metrics", "where", "x", "baseline", "condition", "sort", "sort_limit"),
                   ("about", "explain", "asks", "experiment", "metrics", "x")),
    "run_summary": ("plan_run_summary", "지금 실행 전체 하나의 값(계산 시간, 속도 배율, 단축률, 활성 Block 비율, 사건 최대 수심, 침수흔적도 중첩). "
                    "시각을 묻거나 특정 시각, 지역의 값에는 쓰지 않는다", ("about", "explain", "asks", "metrics"),
                    ("about", "explain", "asks", "metrics")),
    "run_comparison": ("plan_run_comparison", "지금 실행과 연결된 Reference(또는 다른 저장 실행)의 수심 일치도(RMSE, IoU)와 사건 결과 비교. "
                       "구간별 성능 원인은 plan_timeseries, 배수, Block, 스레드의 영향은 plan_experiment",
                       ("about", "explain", "asks", "compare_with"), ("about", "explain", "asks")),
    "simulation_proposal": ("propose_simulation", "저장 결과와 실험 기록으로 답할 수 없는 설정 변화 질문에 새 계산 1개를 제안",
                            ("about", "changes", "purpose"), ("about", "changes", "purpose")),
    "unsupported": ("plan_unsupported", "저장 자료로 답할 수 없는 질문", ("about", "reason"), ("about", "reason")),
}
TOOLS = [{"type": "function", "function": {"name": name, "description": description, "parameters": {
    "type": "object", "properties": {key: PROPERTIES[key] for key in fields}, "required": list(required)}}}
    for name, description, fields, required in TOOL_FIELDS.values()]
TOOL_TYPES = {name: kind for kind, (name, *_rest) in TOOL_FIELDS.items()}


class PlanErrors(Exception):
    def __init__(self, errors, status="invalid_plan"):
        super().__init__(errors[0]["message"])
        self.errors = errors
        self.status = status

    @property
    def retry(self):
        return all(error.get("retry", True) for error in self.errors)


def error(code, message, retry=True, **extra):
    return {"code": code, "message": message, "retry": retry, **extra}


def doubt(code, message, text, reason):
    """A plan that runs but may not answer part of the question. The first plan is sent back once; a final plan runs
    and the doubt reaches the reader as an unanswered item (text, reason) in plain words."""
    return error(code, message, advisory=True, gap={"text": text, "reason": reason})


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# Operation fields each plan type uses; any other operation field is rejected rather than silently ignored.
OPERATIONS = {"group_by", "within", "filters", "logic", "groups", "sort", "limit", "correlate", "series_metric", "rank_intervals",
              "experiment", "where", "x", "baseline", "compare_with", "changes", "time_range", "selection", "condition"}
USES = {"regional": {"group_by", "within", "filters", "logic", "groups", "sort", "limit", "correlate", "series_metric", "selection",
                     "condition"},
        "timeseries": {"rank_intervals", "correlate", "time_range"},
        "run_summary": set(),
        "experiment": {"experiment", "where", "x", "baseline", "filters", "logic", "sort", "limit", "condition"},
        "run_comparison": {"compare_with"}, "simulation_proposal": {"changes"}, "unsupported": set()}


def from_tool(name, arguments):
    """The plan a planning tool call describes; the tool name fixes the plan type.

    The service writes object keys in alphabetical order, so the condition fields are named selection_* to come after
    the selection choice they depend on; here they get their plan names back."""
    if name not in TOOL_TYPES or not isinstance(arguments, dict):
        return arguments
    plan = {key: value for key, value in arguments.items() if key not in ("selection_condition", "selection_groups", "sort_limit")}
    if arguments.get("sort_limit") is not None:
        plan["limit"] = arguments["sort_limit"]
    if arguments.get("selection_condition"):
        plan["condition"] = arguments["selection_condition"]
    if arguments.get("selection_groups"):
        plan["groups"] = arguments["selection_groups"]
    return {**plan, "type": TOOL_TYPES[name]}


def unasked_place(name, goal, session):
    """A district or dong the planner narrowed to although neither the question nor the map selection names it."""
    if not name or goal is None:
        return False
    selected = ((session.context.get("region") or {}).get("label") or "") if session else ""
    stem = str(name).strip()
    short = stem[:-1] if len(stem) > 2 and stem[-1] in "구동" else stem
    return short not in goal and stem not in selected


def validate(session, raw, goal=None, final=False):
    """Return the normalized plan, or raise PlanErrors. With the question text, a narrowing to a place the question
    does not name is dropped; planners copy such names from the prompt's examples. On the final attempt a plan whose
    only problems are doubts about meaning runs, and the doubts become unanswered items."""
    if not isinstance(raw, dict):
        raise PlanErrors([error("SCHEMA", "분석 계획은 JSON 객체여야 합니다.")])
    widened = None
    if raw.get("type") == "experiment" and goal:
        raw = requested_experiment_metrics(raw, goal)
        raw, widened = named_condition_values(raw, goal)
    region = raw.get("region") if isinstance(raw.get("region"), dict) else {}
    if raw.get("type") == "regional" and raw.get("group_by") == "dong":
        # An empty optional region does not narrow a district/dong table. Keep an actual selected region intact.
        empty_current = region.get("type") == "current_region" and not (session and session.context.get("region"))
        redundant_district = region.get("type") == "district" and not region.get("name") and raw.get("within")
        if empty_current or redundant_district:
            raw = {k: v for k, v in raw.items() if k != "region"}
    region = raw.get("region") if isinstance(raw.get("region"), dict) else {}
    if goal and region.get("type") in regions.LEVELS and not (region.get("name") or region.get("code")):
        # The planner sometimes leaves the place name out; take it from the question, or stop when Seoul has no such place.
        named = [item["name"] for level in (region["type"],) for item in regions.catalog().items[level] if item["name"] in goal]
        if not named:
            raise PlanErrors([error("UNKNOWN_REGION", "질문한 지역을 서울 행정구역에서 찾지 못했습니다. 서울 밖 지역은 계산 범위에 없습니다.",
                                    retry=False, status="insufficient_data")], "insufficient_data")
        raw = dict(raw, region=dict(region, name=max(named, key=len)))
    dropped = None
    if raw.get("within") and unasked_place(raw["within"], goal, session):
        dropped = raw["within"]
        raw = {k: v for k, v in raw.items() if k != "within"}
    where = raw.get("where") if isinstance(raw.get("where"), dict) else {}
    if goal and "mode" in where and re.search(r"Reference|기존", goal, re.I) and re.search(r"Optimized|최적화", goal, re.I):
        mode_note = "질문이 두 계산 방식을 모두 물어 한 방식만 고르는 조건은 적용하지 않았습니다."
        raw = dict(raw, where={k: v for k, v in where.items() if k != "mode"})
    else:
        mode_note = None
    kind = raw.get("type")
    if kind not in TYPES:
        raise PlanErrors([error("UNKNOWN_TYPE", f"type은 {', '.join(TYPES)} 중 하나입니다.")])
    explain = raw.get("explain", True)
    plan = {"type": kind, "explain": explain if isinstance(explain, bool) else str(explain).lower() not in ("false", "0", "no"),
            "intent": str(raw.get("about") or raw.get("intent") or "")[:200], "notes": [],
            "assumptions": [str(a)[:160] for a in (raw.get("assumptions") or [])[:4] if isinstance(a, str)], "gaps": []}
    errors = []
    if goal and kind == "experiment" and not raw.get("x"):
        axis = axis_in_question(raw, goal)
        if axis:
            raw = dict(raw, x=axis[0])
            plan["notes"].append(f"질문의 {axis[1]}을(를) 비교 축으로 정했습니다.")
        else:
            errors.append(error("MISSING_AXIS", "비교할 조건 x를 지정하세요. 질문에서 바꾼 조건을 가로축으로 사용합니다."))
    if goal and kind in ("run_summary", "run_comparison"):
        if re.search(r"언제|몇\s*시(?!간)|시각(?!화)|시간대|순간|\d+\s*시(?!간)|10분\s*구간", goal):
            errors.append(doubt("TIME_SCOPE", "질문한 시각이나 구간별 변화는 실행 전체 값으로 답할 수 없습니다. 시간 변화 분석(plan_timeseries)을 사용하세요.",
                                "질문한 시각이나 시간 변화", "실행 전체 값으로 계산해 시각별로는 답하지 못했습니다."))
        if kind == "run_comparison" and not re.search(r"Reference|Optimized|기존\s*방식|최적화|두\s*(실행|계산|방식)|다른\s*실행", goal, re.I):
            errors.append(doubt("COMPARISON_SCOPE", "질문은 두 실행의 비교가 아닙니다. 요청한 지표를 지역 또는 시간 변화 분석으로 계산하세요.",
                                "질문한 지표", "두 계산 방식의 일치도로 계산해 질문의 지표를 직접 구하지 못했습니다."))
    if goal and kind == "regional":
        if raw.get("selection") == "rank_all" and re.search(r"(많|적|높|낮|작|크|컸)[^?.]{0,20}(인데|는데|이면서|이거나)", goal):
            errors.append(doubt("MISSING_CONDITION", "질문의 조건이 빠졌습니다. 조건을 selection_condition에 표현하고 selection=filters를 사용하세요.",
                                "질문의 조건", "조건을 적용하지 않고 전체 순위로 계산했습니다."))
        if raw.get("groups") and re.search(r"이거나|또는", goal) and not re.search(r"각각|묶음|그룹", goal):
            errors.append(doubt("CONDITION_LOGIC", "또는 조건은 별도 그룹이 아니라 selection_condition에서 or로 이어 한 목록으로 계산하세요.",
                                "또는 조건", "한 목록이 아니라 조건별 묶음으로 나눠 계산했습니다."))
    if goal and kind in ("regional", "timeseries"):
        place = unused_place(session, raw, goal)
        if place:
            errors.append(doubt("REGION_MISSING", f"질문은 {place} 범위를 묻는데 계획에 없습니다. region 또는 within에 넣으세요.",
                                place, "이 범위를 계획에 넣지 못해 다른 범위로 계산했습니다."))
    extra = sorted(key for key in OPERATIONS - USES[kind] if raw.get(key) not in (None, "", [], {}))
    if extra:
        errors.append(error("FIELD_NOT_FOR_TYPE", f"type={kind}에서는 {', '.join(extra)}을(를) 쓰지 않습니다. "
                            + ("지역 조건은 filters 또는 groups, 순서는 sort로 표현합니다." if kind == "regional" else
                               "이 유형에서 쓰는 필드: " + (", ".join(sorted(USES[kind])) or "metrics만"))))
    check = {"regional": regional, "timeseries": timeseries, "run_summary": run_summary, "experiment": experiment,
             "run_comparison": run_comparison, "simulation_proposal": simulation_proposal, "unsupported": unsupported}[kind]
    check(session, raw, plan, errors)
    if dropped:
        plan["notes"].append(f"질문에 없는 범위({dropped})는 적용하지 않았습니다.")
    if mode_note:
        plan["notes"].append(mode_note)
    if widened:
        plan["notes"].append(widened)
    if final and errors and all(e.get("advisory") for e in errors):
        plan["gaps"] += [e["gap"] for e in errors]
        errors = []
    if not errors:
        requirements(raw, plan)
        if goal and kind in ("regional", "timeseries"):
            named_concepts(plan, goal)
            asked_count(plan, goal)
    errors = list({e["message"]: e for e in errors}.values())
    if errors:
        retry = all(e["retry"] for e in errors)
        status = "invalid_plan" if retry else next((e.get("status") for e in errors if e.get("status")), "insufficient_data")
        raise PlanErrors(errors, status)
    return plan


# How questions name the recorded rain events.
EVENT_WORDS = {"extreme": "극한", "localized": "국지", "widespread_long": "광역", "weak": "약한 비", "dry": "무강우"}


def named_condition_values(raw, goal):
    """A plan that fixes a condition to some of the values the question names (only extreme rain when the question
    asks about extreme and localized) is widened to every named value; the comparison the question asks for needs them."""
    name, where = raw.get("experiment"), raw.get("where")
    if name not in experiment_data.LOADERS or not isinstance(where, dict):
        return raw, None
    data = experiment_data.load(name)
    where = dict(where)
    added = []
    for key, value in where.items():
        if key == "mode" or key not in data.conditions:
            continue
        values = value if isinstance(value, list) else [value]
        named = [v for v in data.condition_values(key)
                 if (isinstance(v, str) and (v in goal or (v in EVENT_WORDS and EVENT_WORDS[v] in goal)))]
        extra = [v for v in named if not any(same(v, x) for x in values)]
        if extra:
            where[key] = values + extra
            added += [f"{EVENT_WORDS[v]} 호우" if v in EVENT_WORDS and v not in ("weak", "dry") else EVENT_WORDS.get(v, str(v))
                      for v in extra]
    if not added:
        return raw, None
    return dict(raw, where=where), f"질문이 함께 물은 {', '.join(added)}도 비교에 넣었습니다."


def axis_in_question(raw, goal):
    """The experiment condition the question names first (by the first word of its recorded label), as (key, label)."""
    name = raw.get("experiment")
    if name not in experiment_data.LOADERS:
        return None
    found = []
    for key, label in experiment_data.load(name).conditions.items():
        word = re.split(r"[\s(]", label)[0]
        position = goal.find(word) if key != "mode" and len(word) >= 2 else -1
        if position >= 0:
            found.append((position, key, label.split("(")[0]))
    return min(found)[1:] if found else None


def requested_experiment_metrics(raw, goal):
    """Keep explicit metric requests from being expanded to the experiment catalogue's other performance measures."""
    mentions = {
        "calculation_seconds": r"계산\s*시간|연산\s*시간|calculation|runtime",
        "speedup": r"배율|배속|몇\s*배|speedup",
        "runtime_reduction_pct": r"단축|절감|개선\s*효과|reduction",
        "active_block_ratio_step_weighted": r"활성\s*Block|활성\s*블록|계산.*영역.*비율",
        "end_to_end_latency_p95_s": r"지연|latency|P95",
        "deadline_miss_ratio": r"기한|마감|deadline",
        "throughput_per_s": r"처리량|throughput",
        "outflow_calls": r"커널|호출",
        "physical_steps": r"물리\s*단계|단계\s*수",
        "peak_rss_mb": r"메모리|RSS",
        "block_count": r"(Block|블록)\s*(의\s*)?(개수|수)",
        "boundary_cell_share": r"경계\s*셀",
    }
    asked = {name for name, pattern in mentions.items() if re.search(pattern, goal, re.I)}
    # Broad questions about performance still let the planner choose relevant measures.
    if not asked or re.search(r"성능|효율|performance|지표.*모두", goal, re.I):
        return raw
    keep = lambda name: name not in mentions or name in asked
    asks = []
    for item in raw.get("asks") or []:
        if not isinstance(item, dict):
            continue
        names = [name for name in item.get("metrics") or [] if keep(name)]
        if names or not item.get("metrics"):
            asks.append(dict(item, metrics=names))
    return dict(raw, metrics=[name for name in raw.get("metrics") or [] if keep(name)], asks=asks)


# What a question names, mapped to the registry metrics that can answer it. These words only notice what the planner
# left out: a named concept missing from the plan is added when the analysis can compute it and reported otherwise.
# They never reject a plan, so a loose match costs at most one extra column.
CONCEPTS = (
    ("배수능력", r"배수\s*(능력|용량|량)", ("drainage_mean_mm_h",)),
    ("표고", r"표고|해발|지대가?\s*(높|낮)", ("elevation_mean_m", "elevation_min_m")),
    ("펌프 제한", r"펌프", ("pump_limited_share",)),
    ("수심", r"수심", ("max_depth_m", "mean_depth_m")),
    ("강우량", r"강우량|강수량|누적\s*강우|\d+\s*분\s*강우|비가?\s*(가장\s*)?(많|적)",
     ("event_rain_mm", "rain_interval_mm", "rain_60min_mm", "peak_10min_rain_mm", "rain_decaying_mm")),
    ("침수 면적", r"침수\s*(면적|범위|비율)", ("flooded_area_m2", "flooded_share", "event_flooded_area_m2", "event_flooded_share",
                                          "peak_simultaneous_flooded_area_m2", "peak_simultaneous_flooded_share", "rain_end_flooded_area_m2")),
    ("침수 지속 시간", r"지속|오래\s*(남|잠)|늦게\s*빠", ("post_rain_flood_h", "flood_duration_mean_h", "flood_duration_max_h",
                                                 "after_rain_duration_mean_h", "after_rain_duration_max_h", "post_rain_remaining_share")),
)


def used_metrics(plan):
    names = set(plan.get("metrics") or []) | set(plan.get("correlate") or [])
    names |= {plan.get("series_metric"), (plan.get("sort") or {}).get("metric"), (plan.get("rank") or {}).get("metric")}
    names |= {f["metric"] for f in plan.get("filters") or []} | {f["metric"] for g in plan.get("groups") or [] for f in g["filters"]}
    return names


def named_concepts(plan, goal):
    scope = SCOPE[plan["type"]]
    used = used_metrics(plan)
    for label, pattern, family in CONCEPTS:
        if not re.search(pattern, goal, re.I) or used & set(family):
            continue
        when = plan.get("when")
        fits = [name for name in family if scope in metrics.get(name).scopes
                and not (when == "event_maximum" and metrics.get(name).time == "frame")
                and not (isinstance(when, int) and metrics.get(name).time == "event")]
        if fits and len(plan["metrics"]) < MAX_METRICS + 2:
            plan["metrics"].append(fits[0])
            plan["notes"].append(f"질문의 {label}에 맞춰 {metrics.get(fits[0]).label}을(를) 추가했습니다.")
        else:
            plan["gaps"].append({"text": label, "reason": f"이 분석에서는 {label}을(를) 함께 계산할 수 없습니다."})


def asked_count(plan, goal):
    """'5곳', '3개 구' sets how many rows the answer lists."""
    if plan["type"] != "regional" or plan["group_by"] == "none" or plan.get("groups"):
        return
    match = re.search(r"(\d+)\s*(곳|군데|개\s*(?:자치구|구|행정동|동|지역))", goal)
    if match and plan["limit"] != min(MAX_LIMIT, int(match.group(1))):
        plan["limit"] = max(1, min(MAX_LIMIT, int(match.group(1))))
        plan["notes"].append(f"질문에 맞춰 {plan['limit']}곳을 보여 줍니다.")


def unused_place(session, raw, goal):
    """A Seoul district or dong the question names that the plan neither scopes to nor lists as rows."""
    catalog = regions.catalog()
    mentioned = []
    for level in regions.LEVELS:
        for item in catalog.items[level]:
            if re.search(r"(?<![가-힣])" + re.escape(item["name"]), goal):
                mentioned.append((level, item["name"]))
    if not mentioned:
        return None
    selected = ((session.context.get("region") or {}).get("label") or "") if session else ""
    used = " ".join(str(raw.get(key) or "") for key in ("region", "within", "condition", "groups"))
    group_by = raw.get("group_by") or "district"
    for level, name in sorted(mentioned, key=lambda item: -len(item[1])):
        if name in used or name in selected or any(name != other and name in other for _, other in mentioned):
            continue
        # A ranking of every district already lists a named district, likewise for dongs.
        if raw.get("type") == "regional" and group_by == level:
            continue
        return name
    return None


SCOPE = {"regional": "region", "timeseries": "series", "run_summary": "run", "experiment": "experiment"}
SERIES_METRICS = ("max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share")


def requirements(raw, plan):
    """Normalize the planner's list of what the question asks, and extend the plan so that every item it can compute
    is computed: a named metric the plan left out is added, a requested time change adds the series, a requested
    relation adds the correlation. Items this analysis cannot compute are kept with the reason."""
    scope = SCOPE.get(plan["type"])
    asks = []
    for item in (raw.get("asks") or [])[:6]:
        if not isinstance(item, dict) or not str(item.get("text") or "").strip():
            continue
        kind = item.get("kind") if item.get("kind") in ("value", "series", "relation") else "value"
        names = [m for m in (item.get("metrics") or []) if isinstance(m, str)]
        ask = {"text": str(item["text"]).strip()[:60], "kind": kind, "metrics": [], "unavailable": None}
        if scope is None:
            ask["metrics"] = names
            asks.append(ask)
            continue
        for name in names:
            definition = metrics.get(name)
            if definition is None or scope is None or scope not in definition.scopes or name in (plan.get("unavailable") or {}):
                ask["unavailable"] = ask["unavailable"] or (f"{definition.label}은(는) 이 분석에서 계산할 수 없습니다." if definition
                                                            else "정의된 지표로 표현할 수 없습니다.")
                continue
            if plan["type"] == "experiment" and name not in experiment_data.load(plan["experiment"]).metrics():
                ask["unavailable"] = f"이 실험에는 {definition.label} 기록이 없습니다."
                continue
            if plan["type"] == "regional" and plan.get("when") == "event_maximum" and definition.time == "frame" and kind != "series":
                ask["unavailable"] = f"{definition.label}은(는) 특정 시각의 값이라 사건 전체 분석에 넣지 않았습니다."
                continue
            ask["metrics"].append(name)
            if name not in plan.get("metrics", []) and not (kind == "series" and plan["type"] == "regional"):
                plan["metrics"].append(name)
                plan["notes"].append(f"요청 항목 '{ask['text']}'에 필요한 {definition.label}을(를) 추가했습니다.")
        if kind == "series" and plan["type"] == "regional":
            if plan["group_by"] == "none":
                ask["unavailable"] = "한 범위의 시간 변화는 시간 변화 분석으로 따로 물어봐야 합니다."
            elif not plan.get("series_metric"):
                plan["series_metric"] = next((m for m in ask["metrics"] if m in SERIES_METRICS), "max_depth_m")
        if kind == "relation" and plan["type"] in ("regional", "timeseries") and not plan.get("correlate"):
            pair = [m for m in ask["metrics"] if m in plan["metrics"]][:2]
            if len(pair) == 2 and not (plan["type"] == "regional" and plan["group_by"] == "none"):
                plan["correlate"] = pair
        asks.append(ask)
    plan["asks"] = asks


def metric_list(raw, scope, errors, extra=(), maximum=MAX_METRICS, plan=None):
    names = raw.get("metrics") or []
    if not isinstance(names, list):
        errors.append(error("SCHEMA", "metrics는 지표 ID 목록입니다."))
        return []
    out = []
    problems = []
    for name in list(names) + [e for e in extra if e]:
        definition = metrics.get(name)
        if definition is None:
            problems.append(error("UNKNOWN_METRIC", f"'{name}'은(는) 정의된 지표가 아닙니다.", metric=name))
        elif scope not in definition.scopes:
            problems.append(error("METRIC_SCOPE", f"{name}은(는) {scope} 분석에서 계산할 수 없습니다(가능: {', '.join(definition.scopes)}).",
                                  metric=name))
        elif name not in out:
            out.append(name)
    if out and plan is not None:
        # Extra metrics this analysis cannot compute are reported as unavailable; the requested ones still run.
        plan.setdefault("unavailable", {}).update({p["metric"]: p["message"] for p in problems})
    else:
        errors.extend(problems)
    if len(out) > maximum:
        errors.append(error("TOO_MANY_METRICS", f"지표는 최대 {maximum}개입니다. 질문에 직접 필요한 지표만 남기세요."))
    return out


def require_metrics(chosen, errors):
    if not chosen and not errors:
        errors.append(error("NO_METRIC", "계산할 지표를 하나 이상 지정해 주세요."))


def filter_list(items, scope_metrics, errors, plan, scope):
    if items in (None, []):
        return []
    if not isinstance(items, list) or len(items) > MAX_FILTERS:
        errors.append(error("SCHEMA", f"filters는 최대 {MAX_FILTERS}개의 조건 목록입니다."))
        return []
    out = []
    for item in items:
        if not isinstance(item, dict):
            errors.append(error("SCHEMA", "각 조건은 {metric, op, value} 객체입니다."))
            continue
        name, op, value = item.get("metric"), item.get("op"), item.get("value")
        definition = metrics.get(name)
        if definition is None or scope not in definition.scopes:
            errors.append(error("UNKNOWN_METRIC", f"조건의 지표 '{name}'은(는) 이 분석에서 쓸 수 없습니다.", metric=name))
            continue
        if op not in OPERATORS:
            errors.append(error("OPERATOR", f"조건 연산자는 {', '.join(OPERATORS)} 중 하나입니다.", metric=name))
            continue
        if not finite(value):
            errors.append(error("VALUE", f"{name} 조건의 value는 숫자여야 합니다.", metric=name))
            continue
        value = float(value)
        if op in ("top_pct", "bottom_pct"):
            if not 0 < value < 100:
                errors.append(error("VALUE", "백분위 조건의 value는 0보다 크고 100보다 작은 백분율입니다.", metric=name))
                continue
        elif definition.unit == "ratio" and 1 < value <= 100:
            plan["notes"].append(f"{definition.label} 기준 {value:g}을(를) 비율 {value / 100:g}로 바꿨습니다(비율 지표는 0~1).")
            value /= 100
        out.append({"metric": name, "op": op, "value": value, "mode": item.get("mode")})
        if name not in scope_metrics:
            scope_metrics.append(name)
    return out


CLAUSE_PCT = re.compile(r"^([a-z0-9_]+)\s*(top|bottom|상위|하위)\s*([0-9]+(?:\.[0-9]+)?)\s*%?$")
CLAUSE_CMP = re.compile(r"^([a-z0-9_]+)\s*(>=|<=|=>|=<|>|<)\s*(-?[0-9]+(?:\.[0-9]+)?)\s*(%|km²|km2|m²|m2|mm/h|mm|cm|m|h|s)?$")
SPLIT = re.compile(r"\s+(and|or|그리고|또는)\s+|\s*(&&|\|\|)\s*", re.I)
CONNECTIVES = {"and": "and", "그리고": "and", "&&": "and", "or": "or", "또는": "or", "||": "or"}


def parse_condition(text):
    """A condition expression of the restricted grammar -> (filters, logic). Only metric IDs, comparisons, top/bottom
    percentiles and one kind of connective are accepted; written units are converted to the metric's unit."""
    parts = SPLIT.split(str(text).strip())
    clauses = parts[0::3]
    kinds = {CONNECTIVES[(a or b).lower()] for a, b in zip(parts[1::3], parts[2::3]) if a or b}
    if len(kinds) > 1:
        raise ValueError("조건식에는 and와 or 중 한 가지만 쓸 수 있습니다. 섞인 조건은 groups로 나누세요.")
    items = []
    for clause in clauses:
        clause = (clause or "").strip().strip("()").strip()
        match = CLAUSE_PCT.match(clause)
        if match:
            items.append({"metric": match[1], "op": "top_pct" if match[2] in ("top", "상위") else "bottom_pct", "value": float(match[3])})
            continue
        match = CLAUSE_CMP.match(clause)
        if not match:
            raise ValueError(f"조건 '{clause}'을(를) 읽지 못했습니다. '지표ID top 25%', '지표ID >= 값' 형식으로 쓰세요.")
        name, op, value, unit = match[1], {"=>": ">=", "=<": "<="}.get(match[2], match[2]), float(match[3]), match[4]
        definition = metrics.get(name)
        scale = {"%": 0.01 if definition and definition.unit == "ratio" else 1, "km²": 1e6, "km2": 1e6, "cm": 0.01}.get(unit, 1)
        items.append({"metric": name, "op": op, "value": value * scale})
    return items, (kinds.pop() if kinds else "and")


def conditions_of(raw, errors):
    """Filters and logic from either a condition expression or structured filters."""
    if raw.get("condition"):
        try:
            return parse_condition(raw["condition"])
        except ValueError as exc:
            errors.append(error("CONDITION", str(exc)))
            return [], "and"
    return raw.get("filters"), logic(raw.get("logic"))


def logic(value):
    return "or" if value == "or" else "and"


def threshold(raw, plan, errors):
    value = raw.get("threshold_m", analysis.FLOOD_M)
    if not finite(value) or not 0.001 <= value <= 5:
        errors.append(error("VALUE", "threshold_m은 0.001~5 m입니다."))
        value = analysis.FLOOD_M
    if value != analysis.FLOOD_M:
        plan["notes"].append(f"침수 기준을 {value:g} m로 바꿔 계산했습니다(기본 0.05 m).")
    return float(value)


def resolve_region(session, spec, errors):
    if spec in (None, {}):
        return None
    if not isinstance(spec, dict):
        errors.append(error("SCHEMA", "region은 {type, ...} 객체입니다."))
        return None
    if spec.get("type") == "seoul":
        return "seoul"
    if spec.get("type") in regions.LEVELS and not (spec.get("name") or spec.get("code")):
        errors.append(error("REGION_NAME", "region.type이 district나 dong이면 name에 지역 이름을 넣으세요. 서울 밖 지역이면 plan_unsupported."))
        return None
    try:
        return session.region(spec)
    except analysis.AnalysisError as exc:
        text = str(exc)
        ambiguous = "여러 곳" in text
        missing_place = "해당하는" in text or "계산 범위 밖" in text or "유효 격자가 없습니다" in text
        errors.append(error("AMBIGUOUS_REGION" if ambiguous else "UNKNOWN_REGION", text, retry=ambiguous or not missing_place,
                            status="insufficient_data"))
        return None


def resolve_time(session, spec, errors, allow_event=True):
    """A stored frame index, or "event_maximum" for the whole event."""
    if spec in (None, {}):
        return "event_maximum" if allow_event else session.frame({"type": "current"})
    if not isinstance(spec, dict):
        errors.append(error("SCHEMA", "time은 {type, time?} 객체입니다."))
        return None
    if spec.get("type") == "full_event":
        if not allow_event:
            errors.append(error("TIME_SCOPE", "이 분석에는 저장 시각이 필요합니다."))
            return None
        return "event_maximum"
    try:
        return session.frame(spec, allow_maximum=False)
    except analysis.AnalysisError as exc:
        errors.append(error("TIME_NOT_STORED", str(exc), retry=False, status="insufficient_data"))
        return None


def ordering(raw, scope, default, errors, available):
    sort = raw.get("sort") or {}
    if not isinstance(sort, dict):
        sort = {}
    name = sort.get("metric") or default
    definition = metrics.get(name)
    if definition is None or scope not in definition.scopes:
        errors.append(error("UNKNOWN_METRIC", f"정렬 지표 '{name}'은(는) 이 분석에서 쓸 수 없습니다.", metric=name))
        return None
    if name not in available:
        available.append(name)
    return {"metric": name, "order": "asc" if sort.get("order") == "asc" else "desc", "mode": sort.get("mode")}


def limit(raw, default):
    value = raw.get("limit")
    return max(1, min(MAX_LIMIT, int(value))) if finite(value) else default


def correlate(raw, scope, available, errors):
    pair = raw.get("correlate")
    if not pair:
        return None
    if not (isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]):
        errors.append(error("SCHEMA", "correlate는 서로 다른 지표 2개입니다."))
        return None
    for name in pair:
        definition = metrics.get(name)
        if definition is None or scope not in definition.scopes:
            errors.append(error("UNKNOWN_METRIC", f"상관 지표 '{name}'은(는) 쓸 수 없습니다.", metric=name))
            return None
        if name not in available:
            available.append(name)
    return list(pair)


def regional(session, raw, plan, errors):
    group_by = raw.get("group_by") or "district"
    if group_by not in ("district", "dong", "none"):
        errors.append(error("SCHEMA", "group_by는 district, dong, none 중 하나입니다."))
        return
    chosen = metric_list(raw, "region", errors, plan=plan)
    items, how = conditions_of(raw, errors)
    plan["filters"] = filter_list(items, chosen, errors, plan, "region")
    plan["logic"] = how
    groups = raw.get("groups") or []
    if not isinstance(groups, list) or len(groups) > MAX_GROUPS:
        errors.append(error("SCHEMA", f"groups는 최대 {MAX_GROUPS}개입니다."))
        groups = []
    plan["groups"] = []
    for i, group in enumerate(groups):
        if not isinstance(group, dict):
            continue
        items, how = conditions_of(group, errors)
        conditions = filter_list(items, chosen, errors, plan, "region")
        if not conditions:
            errors.append(error("SCHEMA", "각 group에는 조건식(condition)이 필요합니다."))
            continue
        plan["groups"].append({"name": str(group.get("name") or f"그룹 {i + 1}")[:40], "filters": conditions, "logic": how})
    default_sort = (plan["filters"] or [{}])[0].get("metric") or (chosen or [None])[0]
    plan["sort"] = ordering(raw, "region", default_sort, errors, chosen) if (chosen or raw.get("sort")) else None
    plan["correlate"] = correlate(raw, "region", chosen, errors)
    series = raw.get("series_metric")
    if series:
        definition = metrics.get(series)
        if series not in ("max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share"):
            errors.append(error("SERIES_METRIC", "series_metric은 max_depth_m, mean_depth_m, flooded_area_m2, flooded_share 중 하나입니다."))
        elif group_by == "none":
            errors.append(error("SERIES_METRIC", "group_by=none의 시간 변화는 type=timeseries로 요청하세요."))
        elif definition:
            plan["series_metric"] = series
    require_metrics(chosen, errors)
    plan["metrics"] = chosen
    if len(chosen) > MAX_METRICS + 2:
        errors.append(error("TOO_MANY_METRICS", f"조건과 정렬을 포함한 지표는 최대 {MAX_METRICS + 2}개입니다."))
    plan["group_by"] = group_by
    selection = raw.get("selection")
    if selection == "groups" and len(plan["groups"]) < 2:
        errors.append(error("SELECTION", "selection=groups이면 selection_groups에 name과 condition(조건식)을 가진 묶음을 2개 이상 넣으세요. "
                            "예: [{\"name\": \"A 많고 B 적음\", \"condition\": \"A top 25% and B bottom 25%\"}, ...]"))
    elif selection == "filters" and not plan["filters"]:
        errors.append(error("SELECTION", "selection=filters이면 selection_condition에 조건식을 넣으세요. 예: 'event_rain_mm >= 200'"))
    elif selection == "rank_all" and (plan["filters"] or plan["groups"]):
        errors.append(error("SELECTION", "selection=rank_all이면 selection_condition과 selection_groups를 비우거나 selection을 filters 또는 groups로 바꾸세요."))
    plan["within"] = None
    within = raw.get("within")
    if within and group_by == "dong":
        try:
            _, item = regions.catalog().find(within, "district")
            plan["within"] = {"code": item["code"], "name": item["name"]}
        except KeyError as exc:
            errors.append(error("UNKNOWN_REGION", exc.args[0], retry=False, status="insufficient_data"))
    region = raw.get("region") if isinstance(raw.get("region"), dict) else {}
    if group_by != "none" and region.get("type") not in (None, "seoul", "all"):
        errors.append(error("REGION_SCOPE", "특정 지역 하나의 값은 group_by=none과 region으로, 한 자치구 안의 행정동 비교는 group_by=dong과 "
                                            "within으로 지정하세요."))
    plan["region"] = resolve_region(session, raw.get("region"), errors) if group_by == "none" else None
    if group_by == "none" and plan["region"] is None and not errors:
        plan["region"] = "seoul"
    when = resolve_time(session, raw.get("time"), errors)
    plan["when"] = when
    if when == "event_maximum":
        for name in chosen:
            definition = metrics.get(name)
            if definition.time == "frame":
                errors.append(error("INCOMPATIBLE_TIME_SCOPE", f"{name}에는 특정 저장 시각이 필요합니다. 사건 전체라면 다른 지표를 쓰세요.",
                                    metric=name, suggested_metrics=list(definition.alternatives)))
    plan["threshold"] = threshold(raw, plan, errors)
    plan["limit"] = limit(raw, 10)
    if group_by == "none" and (plan["filters"] or plan["groups"] or plan["correlate"]):
        errors.append(error("SCHEMA", "group_by=none은 한 범위의 값이라 조건, 그룹, 상관을 쓸 수 없습니다."))


SERIES_REGION = ("max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share", "rain_interval_mm", "rain_60min_mm")


def timeseries(session, raw, plan, errors):
    chosen = metric_list(raw, "series", errors, plan=plan)
    rank = raw.get("rank_intervals")
    if rank:
        if not isinstance(rank, dict) or (metrics.get(rank.get("metric")) is None
                                          or "series" not in metrics.get(rank.get("metric")).scopes):
            errors.append(error("UNKNOWN_METRIC", "rank_intervals.metric은 series 지표여야 합니다."))
        else:
            if rank["metric"] not in chosen:
                chosen.append(rank["metric"])
            plan["rank"] = {"metric": rank["metric"], "order": "asc" if rank.get("order") == "asc" else "desc",
                            "limit": max(1, min(20, int(rank["limit"]))) if finite(rank.get("limit")) else 5}
    plan["correlate"] = correlate(raw, "series", chosen, errors)
    require_metrics(chosen, errors)
    plan["metrics"] = chosen
    region = resolve_region(session, raw.get("region"), errors)
    if region == "seoul":
        region = analysis.Region(regions.run_index(session.run, "district") >= 0, "서울시(계산 범위 안)", "seoul")
    plan["region"] = region or (analysis.Region(session.run.valid.copy(), "계산 영역 전체", "all") if not errors else None)
    if not any(name in SERIES_REGION for name in chosen) and raw.get("region") not in (None, {}) and region is not None \
            and region.kind != "all":
        plan["notes"].append("계산 성능 지표는 실행 전체 값이라 공간 범위와 무관합니다.")
    start, end = 0, len(session.run.frames) - 1
    window = raw.get("time_range") or {}
    if isinstance(window, dict) and (window.get("start") or window.get("end")):
        start_index = resolve_time(session, {"type": "time", "time": window["start"]} if window.get("start") else {"type": "first"},
                                   errors, False)
        end_index = resolve_time(session, {"type": "time", "time": window["end"]} if window.get("end") else {"type": "last"},
                                 errors, False)
        if start_index is not None and end_index is not None:
            if start_index > end_index:
                errors.append(error("TIME_RANGE", "시간 범위의 시작이 끝보다 늦습니다."))
            start, end = start_index, end_index
    plan["range"] = (start, end)
    plan["threshold"] = threshold(raw, plan, errors)


def run_summary(session, raw, plan, errors):
    plan["metrics"] = metric_list(raw, "run", errors, plan=plan)
    require_metrics(plan["metrics"], errors)


def experiment(session, raw, plan, errors):
    name = raw.get("experiment")
    if name not in experiment_data.LOADERS or (raw.get("x") and raw["x"] not in experiment_data.load(name).conditions):
        # A missing name is filled in only when the named condition keys belong to exactly one experiment.
        keys = {raw.get("x")} | set(raw.get("where") or {}) if isinstance(raw.get("where") or {}, dict) else {raw.get("x")}
        keys = {k for k in keys if k and k != "mode"}
        owners = [k for k in experiment_data.LOADERS if keys and keys <= set(experiment_data.load(k).conditions)]
        if len(owners) != 1:
            errors.append(error("UNKNOWN_EXPERIMENT", "experiment에 " + ", ".join(experiment_data.LOADERS) + " 중 하나를 지정해야 합니다."))
            return
        name = owners[0]
        plan["notes"].append(f"조건 키 {', '.join(sorted(keys))}로 실험 {name}을(를) 정했습니다.")
    data = experiment_data.load(name)
    available = set(data.metrics())
    requested = [m for m in (raw.get("metrics") or []) if isinstance(m, str)]
    absent = [m for m in requested if m not in available]
    if absent and len(absent) < len(requested):
        plan["unavailable"] = {m: f"{data.title} 실험에는 이 지표 기록이 없습니다." for m in absent}
        raw = dict(raw, metrics=[m for m in requested if m in available])
    chosen = metric_list(raw, "experiment", errors, maximum=12)
    for metric in list(chosen):
        if metric not in available:
            errors.append(error("METRIC_NOT_IN_EXPERIMENT", f"{name} 실험에는 {metric} 기록이 없습니다.", metric=metric,
                                suggested_metrics=sorted(available)))
    items, how = conditions_of(raw, errors)
    plan["filters"] = filter_list(items, chosen, errors, plan, "experiment")
    plan["logic"] = how
    where = raw.get("where") or {}
    if not isinstance(where, dict):
        errors.append(error("SCHEMA", "where는 {조건: 값 또는 값 목록} 객체입니다."))
        where = {}
    clean = {}
    for key, value in where.items():
        if key not in data.conditions:
            errors.append(error("UNKNOWN_CONDITION", f"{name} 실험의 조건은 {', '.join(data.conditions)}입니다.", condition=key))
            continue
        values = value if isinstance(value, list) else [value]
        known = data.condition_values(key)
        matched = [k for k in known if any(same(k, v) for v in values)]
        if not matched:
            errors.append(error("CONDITION_VALUE", f"{key}={value}인 기록이 없습니다(기록된 값: {', '.join(map(str, known))}).",
                                retry=False, status="no_matches", condition=key))
        clean[key] = matched
    plan["where"] = clean
    x = raw.get("x") or next((k for k in data.conditions if k != "mode"), "mode")
    if x not in data.conditions:
        errors.append(error("UNKNOWN_CONDITION", f"x는 {', '.join(data.conditions)} 중 하나입니다.", condition=x))
    plan["x"] = x
    baseline = raw.get("baseline")
    plan["baseline"] = None
    if baseline is not None and x in data.conditions:
        match = [v for v in data.condition_values(x) if same(v, baseline)]
        if not match:
            errors.append(error("CONDITION_VALUE", f"기준값 {baseline}은(는) {x}에 기록되지 않았습니다.", condition=x))
        else:
            plan["baseline"] = match[0]
    plan["sort"] = ordering(raw, "experiment", None, errors, chosen) if raw.get("sort") else None
    plan["limit"] = limit(raw, MAX_LIMIT)
    require_metrics(chosen, errors)
    plan["metrics"] = chosen
    plan["experiment"] = name


def same(a, b):
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    except (TypeError, ValueError):
        return str(a).strip().lower() == str(b).strip().lower()


def run_comparison(session, raw, plan, errors):
    target = raw.get("compare_with") or "reference"
    try:
        plan["other"] = analysis.resolve_run(session, target)
    except (analysis.AnalysisError, FileNotFoundError) as exc:
        errors.append(error("UNKNOWN_RUN", str(exc), retry=False, status="insufficient_data"))
        return
    if plan["other"].id == session.run.id:
        errors.append(error("UNKNOWN_RUN", "비교할 다른 실행을 지정해 주세요."))
    plan["region_spec"] = raw.get("region") if isinstance(raw.get("region"), dict) and raw["region"].get("type") not in (None, "all") else None
    if plan["region_spec"]:
        resolve_region(session, plan["region_spec"], errors)


def simulation_proposal(session, raw, plan, errors):
    changes = raw.get("changes")
    if not isinstance(changes, dict) or not changes or not set(changes) <= set(SIMULATION_KEYS):
        errors.append(error("CHANGES", "changes에는 " + ", ".join(SIMULATION_KEYS) + " 중 바꿀 조건만 지정합니다. "
                            "강우 배율이나 지역별 배수 배율은 지원하지 않습니다.", retry=False, status="unsupported"))
        return
    plan["changes"] = changes
    plan["purpose"] = str(raw.get("purpose") or "")[:200]


def unsupported(session, raw, plan, errors):
    reason = str(raw.get("reason") or "").strip()
    plan["reason"] = reason[:400] or "저장된 결과와 기록된 실험으로 답할 수 없는 질문입니다."
