"""Execute a validated analysis plan: one data pass, then rows, evidence, charts, map actions and limitations.

Every number in the result is computed here from stored runs or recorded experiments. Filtering and sorting use the
unrounded values; rounding happens only in the evidence and table output. The result is plain JSON.
"""

import re
from collections import OrderedDict
from time import perf_counter

import numpy as np

from . import analysis, boundary, experiment_data, metrics, regions
from .analysis_plan import same

MAX_EVIDENCE = 90
SERIES_ROWS = 5
LEVEL_NAME = {"district": "자치구", "dong": "행정동", "area": "범위"}
OP_TEXT = {">": "초과", ">=": "이상", "<": "미만", "<=": "이하"}


class Cancelled(Exception):
    pass


def number(value, digits=4):
    return analysis.number(value, digits) if value is not None else None


def metric_number(metric, value):
    if metric_unit(metric) == "m2":
        return float(value) if value is not None and np.isfinite(value) else None
    return number(value)


def display(value, unit):
    if value is None or not np.isfinite(value):
        return "값 없음"
    value = float(value)
    if unit == "ratio":
        return f"{value * 100:.1f}%" if abs(value) >= 0.001 or value == 0 else f"{value * 100:.3f}%"
    if unit == "%":
        return f"{value:.1f}%"
    if unit == "%p":
        return f"{value:+.1f}%p"
    if unit == "m2":
        return f"{value / 1e6:.3g} km²" if abs(value) >= 1e5 else f"{value:,.0f} m²"
    if unit == "x":
        return f"{value:.2f}배"
    if unit == "count":
        return f"{value:,.0f}"
    if unit == "min":
        return f"{value:.0f}분"
    if unit == "h":
        return f"{value:.1f}시간"
    if unit == "s":
        return f"{number(value)}초"
    return f"{number(value)} {unit}"


def with_and(word):
    """word + 와/과 by its last syllable."""
    last = word.rstrip(")）")[-1:] if word else ""
    has_final = "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 != 0
    return word + ("과" if has_final else "와")


def metric_label(metric_id):
    definition = metrics.get(metric_id)
    return definition.label if definition else metric_id


def metric_unit(metric_id):
    definition = metrics.get(metric_id)
    return definition.unit if definition else ""


class Result:
    """The structured result under construction."""

    def __init__(self, session, plan):
        self.session = session
        self.plan = plan
        self.data = {"version": 2, "status": "completed", "analysis_type": plan["type"], "run_id": session.run.id,
                     "scope": {}, "conditions": [], "metrics": [], "table": None, "counts": {}, "evidence": [],
                     "charts": [], "map_actions": [], "comparisons": [], "limitations": [], "notes": list(plan.get("notes", [])),
                     "assumptions": list(plan.get("assumptions", [])), "missing": {}, "steps": [], "timings": {}}

    def step(self, label, summary=None, status="done"):
        self.data["steps"].append({"stage": "analysis", "label": label, "status": status, "summary": summary})

    def evidence(self, metric, value, subject, unit=None, **source):
        if value is None or (isinstance(value, float) and not np.isfinite(value)):
            return None
        evidence = self.data["evidence"]
        unit = unit if unit is not None else metric_unit(metric)
        item = {"id": f"E{len(evidence) + 1}", "metric": metric, "label": source.pop("label", None) or metric_label(metric),
                "value": metric_number(metric, value), "unit": unit, "display": display(value, unit), "subject": subject}
        item.update({k: v for k, v in source.items() if v is not None})
        evidence.append(item)
        return item["id"]

    def describe_metrics(self, names):
        for name in names:
            definition = metrics.get(name)
            if definition and all(m["id"] != name for m in self.data["metrics"]):
                self.data["metrics"].append({"id": name, "label": definition.label, "unit": definition.unit,
                                             "description": definition.description, "caution": definition.caution or None})
                if definition.caution and definition.caution not in self.data["limitations"]:
                    self.data["limitations"].append(f"{definition.label}: {definition.caution}")

    def limit(self, text):
        if text and text not in self.data["limitations"]:
            self.data["limitations"].append(text)


def execute(session, plan, cancelled=lambda: False):
    result = Result(session, plan)
    result.data["missing"].update(plan.get("unavailable") or {})
    began = perf_counter()
    try:
        {"regional": regional, "timeseries": timeseries, "run_summary": run_summary, "experiment": experiment,
         "run_comparison": run_comparison, "simulation_proposal": simulation_proposal,
         "unsupported": unsupported}[plan["type"]](session, plan, result, cancelled)
    except Cancelled:
        result.data["status"] = "cancelled"
        result.data["message"] = "사용자가 분석을 중단했습니다."
    except metrics.MissingData as exc:
        result.data["status"] = "insufficient_data"
        result.data["message"] = str(exc)
        result.step("필요한 저장 자료 확인", str(exc), "error")
    except (analysis.AnalysisError, FileNotFoundError) as exc:
        result.data["status"] = "insufficient_data"
        result.data["message"] = str(exc)
        result.step("저장 결과 조회", str(exc), "error")
    coverage(result)
    result.data["view"] = "map" if result.data["map_actions"] and any(
        a["type"] in ("highlight", "fit_bounds") for a in result.data["map_actions"]) else "report"
    result.data["timings"]["python_seconds"] = round(perf_counter() - began, 3)
    if len(result.data["evidence"]) > MAX_EVIDENCE:
        result.data["evidence_omitted"] = len(result.data["evidence"]) - MAX_EVIDENCE
    return result.data


def coverage(result):
    """For every item the question asked, whether the result answers it and, if not, why."""
    data = result.data
    computed = {m["id"] for m in data["metrics"]} | {e["metric"] for e in data["evidence"]}
    has_series = any(c["kind"] in ("series", "xy") for c in data["charts"])
    has_relation = any(e["metric"] in ("pearson_r", "spearman_r") for e in data["evidence"]) or any(
        c["kind"] in ("scatter", "xy") for c in data["charts"])
    items = []
    for ask in result.plan.get("asks") or []:
        missing = [m for m in ask["metrics"] if m not in computed and not (ask["kind"] == "series" and has_series)]
        reason = ask["unavailable"] or (data["missing"].get(missing[0]) if missing else None)
        if not reason and missing:
            reason = f"{metric_label(missing[0])}을(를) 계산하지 못했습니다."
        if not reason and ask["kind"] == "series" and not has_series:
            reason = "이 분석에서는 시간 변화를 만들지 못했습니다."
        if not reason and ask["kind"] == "relation" and not has_relation and len(ask["metrics"]) < 2:
            reason = "관계를 볼 두 지표를 정하지 못했습니다."
        items.append({"text": ask["text"], "done": not reason and data["status"] not in ("insufficient_data", "unsupported"),
                      "reason": reason})
    # Parts of the question the plan could not take on, found by validation; each says why in plain words.
    items += [{"text": gap["text"], "done": False, "reason": gap["reason"]} for gap in result.plan.get("gaps") or []]
    data["coverage"] = items


# Regional analysis -----------------------------------------------------------------------------------------------

def area_groups(session, plan):
    run = session.run
    level = plan["group_by"]
    catalog = regions.catalog()
    if level == "none":
        region = plan["region"]
        if region == "seoul":
            ids = np.where(run.seoul, 0, -1)
            item = {"code": "seoul", "name": "서울시(계산 범위 안)", "label": "서울시(계산 범위 안)"}
        else:
            ids = np.where(region.mask, 0, -1)
            item = {"code": region.detail.get("code") or region.kind, "name": region.label, "label": region.label}
            if region.kind in regions.LEVELS:
                item["area_m2"] = catalog.get(region.kind, region.detail["code"])[1]["area_m2"]
                item["level"] = region.kind
        return metrics.Groups(run, ids, [item], "area"), [0]
    items = [dict(item, label=item["name"] if level == "district" else f"{item['district_name']} {item['name']}", level=level)
             for item in catalog.items[level]]
    groups = metrics.Groups(run, regions.run_index(run, level), items, level)
    within = plan.get("within")
    scope = [i for i, item in enumerate(items) if groups.cells[i] > 0 and (not within or item["district_code"] == within["code"])]
    return groups, scope


def condition_text(condition, cut=None):
    label = metric_label(condition["metric"])
    unit = metric_unit(condition["metric"])
    if condition["op"] in ("top_pct", "bottom_pct"):
        side = "상위" if condition["op"] == "top_pct" else "하위"
        return f"{label} {side} {condition['value']:g}%" + (f"(경계값 {display(cut, unit)})" if cut is not None else "")
    return f"{label} {display(condition['value'], unit)} {OP_TEXT[condition['op']]}"


def evaluate(conditions, how, base, column):
    """Rows of `base` that satisfy the conditions; percentile cut points use every finite row of `base`."""
    masks, cuts = [], []
    for condition in conditions:
        values = column(condition)[base]
        known = np.isfinite(values)
        cut = None
        if condition["op"] in ("top_pct", "bottom_pct"):
            if not known.any():
                masks.append(np.zeros(len(base), bool))
                cuts.append(None)
                continue
            top = condition["op"] == "top_pct"
            cut = float(np.percentile(values[known], 100 - condition["value"] if top else condition["value"]))
            hit = values >= cut if top else values <= cut
            # When many regions share the extreme value (for example zero rain), the cut equals it and the
            # percentile would keep those regions; a value equal to the minimum is never "top", nor the maximum "bottom".
            extreme = values[known].min() if top else values[known].max()
            if cut == extreme and values[known].min() != values[known].max():
                hit &= values != extreme
        else:
            hit = {">": values > condition["value"], ">=": values >= condition["value"], "<": values < condition["value"],
                   "<=": values <= condition["value"]}[condition["op"]]
        masks.append(known & hit)
        cuts.append(cut)
    if not masks:
        return np.ones(len(base), bool), cuts
    return (np.logical_and.reduce(masks) if how == "and" else np.logical_or.reduce(masks)), cuts


def ranked(indexes, values, order, items):
    """Sort by value (NaN last), ties by region code."""
    def key(i):
        v = values[i]
        missing = not np.isfinite(v)
        return (missing, -v if order == "desc" and not missing else (v if not missing else 0), str(items[i]["code"]))
    return sorted(indexes, key=key)


def regional(session, plan, result, cancelled):
    run = session.run
    groups, scope = area_groups(session, plan)
    level = groups.level
    when = plan["when"]
    rm = metrics.RegionMetrics(run, groups, when, plan["threshold"])
    time_label = "사건 전체" if when == "event_maximum" else session.time_label(when)
    scope_label = (("계산 범위 안 서울시" if not plan.get("within") else plan["within"]["name"]) + f" {len(scope)}개 {LEVEL_NAME[level]}"
                   if level != "area" else groups.items[0]["label"])
    result.data["scope"] = {"region": scope_label, "group_by": level, "time": time_label, "threshold_m": plan["threshold"],
                            "within": plan.get("within")}
    result.limit("공간 집계는 계산 범위와 2025년 서울시 경계 안에 중심이 있는 셀을 사용합니다.")
    if level in regions.LEVELS:
        result.limit("구와 동은 2022년 행정동 경계로 배정합니다. 배정할 수 없는 서울 셀은 서울 전체 통계에만 포함됩니다.")
    case = boundary.for_run(run.id, run.info)
    if case:
        result.limit("이 강우 사건은 서울 밖 배수 가정에 민감한 셀을 지도에 표시합니다. 해당 지역은 집계에 포함되므로 해석에 주의하세요.")
    names = list(plan["metrics"])
    if "post_rain_flood_h" in names:
        # Regions still flooded when the record ends share the same censored duration; what is left then tells them apart.
        names += [n for n in ("rain_end_flooded_area_m2", "post_rain_remaining_share") if n not in names]
    needed = {c["metric"] for c in plan["filters"]} | {c["metric"] for g in plan["groups"] for c in g["filters"]}
    if plan.get("sort"):
        needed.add(plan["sort"]["metric"])
    needed |= set(plan.get("correlate") or [])
    columns = {}
    for name in names:
        if cancelled():
            raise Cancelled
        try:
            columns[name] = rm.column(name)
        except metrics.MissingData as exc:
            if name in needed:
                raise
            result.data["missing"][name] = str(exc)
    shown_names = [n for n in names if n in columns]
    result.describe_metrics(shown_names)
    result.step(f"{scope_label}의 지표 {len(shown_names)}개 계산", ", ".join(metric_label(n) for n in shown_names))
    base = np.array(scope)
    total = len(scope)

    def column(condition):
        return columns[condition["metric"]]

    def row_of(i, rank=None, group=None):
        item = groups.items[i]
        row = {"code": item["code"], "label": item["label"], "level": item.get("level")}
        if rank is not None:
            row["rank"] = rank
        if group:
            row["group"] = group
        for name in shown_names:
            row[name] = metric_number(name, columns[name][i])
        if "peak_simultaneous_frame" in rm.details:
            frame = int(rm.details["peak_simultaneous_frame"][i])
            row["peak_simultaneous_time"] = analysis.kst(run.times[frame])
        post = rm.details.get("post_rain")
        if post is not None and post["end"][i] >= 0:
            row["rain_end_time"] = analysis.kst(run.times[int(post["end"][i])])
            row["post_rain_censored"] = bool(post["censored"][i])
        return row

    def add_row_evidence(row, i, group=None):
        subject = row["label"] + (f" ({group})" if group else "")
        for name in shown_names:
            source = {"code": row["code"], "level": row.get("level"), "time": time_label,
                      "aggregation": metrics.get(name).description}
            if name.startswith("peak_simultaneous") and row.get("peak_simultaneous_time"):
                source["time"] = row["peak_simultaneous_time"]
            if name == "post_rain_flood_h" and row.get("post_rain_censored"):
                source["label"] = f"{metric_label(name)}(기록이 끝날 때까지 줄지 않음, 실제로는 이보다 김)"
                source["censored"] = True
            if name in ("post_rain_flood_h", "rain_end_flooded_area_m2", "post_rain_remaining_share") and row.get("rain_end_time"):
                source["time"] = f"강우 종료 {row['rain_end_time']}"
            result.evidence(name, columns[name][i], subject, **source)

    sort = plan.get("sort")
    order_values = columns[sort["metric"]] if sort else None
    if sort and sort["metric"] == "post_rain_flood_h" and "post_rain_remaining_share" in columns:
        order_values = order_values + 1e-3 * np.nan_to_num(columns["post_rain_remaining_share"]) * (1 if sort["order"] == "desc" else -1)
    tables = []
    if plan["groups"]:
        all_members = []
        for group in plan["groups"]:
            hit, cuts = evaluate(group["filters"], group["logic"], base, column)
            members = list(base[hit])
            if sort:
                members = ranked(members, order_values, sort["order"], groups.items)
            text = f" {'그리고' if group['logic'] == 'and' else '또는'} ".join(
                condition_text(c, cut) for c, cut in zip(group["filters"], cuts))
            result.data["conditions"].append(f"{group['name']}: {text}")
            for c, cut in zip(group["filters"], cuts):
                if cut is not None:
                    result.evidence(c["metric"], cut, f"{group['name']} 조건 경계값", kind="threshold",
                                    label=f"{metric_label(c['metric'])} {'상위' if c['op'] == 'top_pct' else '하위'} {c['value']:g}% 경계값")
            result.evidence("matched_count", len(members), f"{group['name']}", unit="count", label=f"조건 충족 {LEVEL_NAME[level]} 수",
                            total=total)
            rows = [row_of(i, rank, group["name"]) for rank, i in enumerate(members[:plan["limit"]], 1)]
            for row, i in zip(rows, members):
                add_row_evidence(row, i, group["name"])
            for name in shown_names:
                values = columns[name][members]
                values = values[np.isfinite(values)]
                if values.size:
                    result.evidence(name, float(values.mean()), f"{group['name']} 평균", kind="group_mean",
                                    label=f"{metric_label(name)} 그룹 평균(지역 단순 평균, {values.size}곳)")
            tables.extend(rows)
            all_members.append((group["name"], members))
            result.step(f"{group['name']} 조건 적용", f"{text}: {len(members)}/{total}곳")
        matched = sum(len(m) for _, m in all_members)
        result.data["counts"] = {"total": total, "groups": {name: len(m) for name, m in all_members}}
        highlight = [(i, f"{name} {rank}") for name, members in all_members for rank, i in enumerate(members[:plan["limit"]], 1)]
    else:
        hit, cuts = evaluate(plan["filters"], plan["logic"], base, column)
        members = list(base[hit])
        if plan["filters"]:
            text = f" {'그리고' if plan['logic'] == 'and' else '또는'} ".join(condition_text(c, cut) for c, cut in zip(plan["filters"], cuts))
            result.data["conditions"].append(text)
            for c, cut in zip(plan["filters"], cuts):
                if cut is not None:
                    result.evidence(c["metric"], cut, "조건 경계값", kind="threshold",
                                    label=f"{metric_label(c['metric'])} {'상위' if c['op'] == 'top_pct' else '하위'} {c['value']:g}% 경계값")
            result.step("조건 적용", f"{text}: {len(members)}/{total}곳")
        if sort and level != "area":
            members = ranked(members, order_values, sort["order"], groups.items)
            result.data["conditions"].append(f"{metric_label(sort['metric'])} {'높은' if sort['order'] == 'desc' else '낮은'} 순")
        matched = len(members)
        result.data["counts"] = {"total": total, "matched": matched}
        if level != "area":
            result.evidence("matched_count", matched, "조건 충족" if plan["filters"] else "분석 대상", unit="count",
                            label=f"{'조건 충족 ' if plan['filters'] else ''}{LEVEL_NAME[level]} 수", total=total)
        tables = [row_of(i, rank if level != "area" else None) for rank, i in enumerate(members[:plan["limit"]], 1)]
        for row, i in zip(tables, members):
            add_row_evidence(row, i)
        highlight = [(i, f"{rank}") for rank, i in enumerate(members[:plan["limit"]], 1)]
        if plan["limit"] < matched:
            result.step(f"상위 {plan['limit']}곳 선택", f"{matched}곳 중 {plan['limit']}곳 표시")
    missing_rows = int(sum(1 for i in scope if any(not np.isfinite(columns[n][i]) for n in needed)))
    if missing_rows:
        result.data["counts"]["missing"] = missing_rows
        result.limit(f"값이 없는 {missing_rows}곳은 조건과 순위에서 제외했습니다.")
    columns_meta = [{"key": "label", "label": LEVEL_NAME[level] if level != "area" else "범위"}]
    if plan["groups"]:
        columns_meta.insert(0, {"key": "group", "label": "그룹"})
    columns_meta += [{"key": n, "label": metric_label(n), "unit": metric_unit(n)} for n in shown_names]
    for column in columns_meta:
        if column["key"] == "post_rain_flood_h":
            column["censored_key"] = "post_rain_censored"
    if any("rain_end_time" in row for row in tables):
        columns_meta.insert(1 + bool(plan["groups"]), {"key": "rain_end_time", "label": "강우 종료"})
        result.limit("강우 종료는 지역 누적 강우가 사건 총량의 95%에 이른 저장 시각입니다. 그 뒤에도 약한 비가 이어질 수 있습니다.")
        if any(row.get("post_rain_censored") for row in tables):
            result.limit(f"저장 기록이 {analysis.kst(run.times[-1])}에 끝나 그때까지 침수가 줄지 않은 지역의 지속 시간은 실제보다 짧게 잡힙니다.")
    if any("peak_simultaneous_time" in row for row in tables):
        columns_meta.append({"key": "peak_simultaneous_time", "label": "최대 동시 침수 시각"})
    result.data["table"] = {"columns": columns_meta, "rows": tables, "shown_rows": len(tables),
                            "total_rows": matched if level != "area" else 1, "sort_key": sort["metric"] if sort else None}
    if matched == 0 and (plan["filters"] or plan["groups"]):
        result.data["status"] = "no_matches"
        result.limit("조건을 만족하는 지역이 없습니다. 조건을 자동으로 완화하지 않았습니다.")
    elif result.data["missing"]:
        result.data["status"] = "partial"
    if plan.get("correlate"):
        correlation(result, [columns[n][base] for n in plan["correlate"]], plan["correlate"], f"{scope_label}")
        if "post_rain_flood_h" in plan["correlate"] and rm.details["post_rain"]["censored"][base].any():
            result.data["conditions"] = [text.replace(metric_label("post_rain_flood_h"), "강우 종료 후 침수 지속의 기록 내 하한")
                                         for text in result.data["conditions"]]
            for evidence in result.data["evidence"]:
                if evidence["metric"] in ("pearson_r", "spearman_r"):
                    evidence["censored"] = True
                    evidence["label"] += " (지속 시간은 기록 내 하한)"
            result.limit("지속 시간을 끝까지 잴 수 없는 지역이 포함되어 산점도와 상관계수는 기록 내 하한을 비교합니다. 실제 지속 시간 사이의 관계는 확정할 수 없습니다.")
    if plan.get("series_metric") and tables and level in regions.LEVELS:
        region_series_summary(session, plan, result, groups, [i for i, _ in highlight][:SERIES_ROWS], cancelled)
    charts_for_regions(session, plan, result, groups, base, columns, shown_names, tables, highlight, sort)
    if rm.details.get("post_rain") is not None and rm.details["post_rain"]["censored"][base].any():
        for chart in result.data["charts"]:
            if chart["kind"] == "scatter":
                for axis in ("x", "y"):
                    if chart[axis]["label"] == metric_label("post_rain_flood_h"):
                        chart[axis]["label"] += " (기록 내 하한)"
    if plan.get("within"):
        result.limit(f"{plan['within']['name']} 안의 행정동만 비교했습니다.")
    result.limit("행정구역 통계는 계산 범위 안의 유효 격자만 집계합니다. 계산 범위에 일부만 들어간 구역은 그 부분만 집계합니다.")
    if not any("실측" in text for text in result.data["limitations"]):
        result.limit("수심은 모의값이며 실측이 아닙니다.")
    if any(c["op"] in ("top_pct", "bottom_pct") for c in plan["filters"] + [c for g in plan["groups"] for c in g["filters"]]):
        result.limit("'많다', '적다' 같은 상대 표현은 분석 대상 전체의 상위 또는 하위 백분위로 정한 분석상의 선택이며 위험 등급이 아닙니다. "
                     "경계값과 같은 값은 포함합니다.")


def correlation(result, arrays, names, subject):
    a, b = (np.asarray(x, dtype=np.float64) for x in arrays)
    known = np.isfinite(a) & np.isfinite(b)
    if known.sum() < 3 or a[known].std() == 0 or b[known].std() == 0:
        result.limit("상관을 계산할 값이 부족합니다.")
        return
    pearson = float(np.corrcoef(a[known], b[known])[0, 1])
    spearman = float(np.corrcoef(rank(a[known]), rank(b[known]))[0, 1])
    label = f"{with_and(metric_label(names[0]))} {metric_label(names[1])}"
    result.evidence("pearson_r", pearson, subject, unit="", label=f"{label}의 피어슨 상관계수", n=int(known.sum()))
    result.evidence("spearman_r", spearman, subject, unit="", label=f"{label}의 스피어만 순위 상관계수", n=int(known.sum()))
    result.data["conditions"].append(f"{label}의 상관({int(known.sum())}개 값)")
    result.limit("상관계수는 관련성의 크기이며 인과관계를 뜻하지 않습니다.")


def rank(values):
    order = values.argsort(kind="stable")
    ranks = np.empty(len(values))
    ranks[order] = np.arange(len(values))
    for value in np.unique(values):
        same_values = values == value
        if same_values.sum() > 1:
            ranks[same_values] = ranks[same_values].mean()
    return ranks


def region_series_summary(session, plan, result, groups, indexes, cancelled):
    run = session.run
    if cancelled():
        raise Cancelled
    table = analysis.region_series(run, plan["threshold"])[groups.level]
    name = plan["series_metric"]
    times = run.times
    series = []
    for i in indexes:
        values = table[name][:, i]
        rain = table["rain_mm"][:, i]
        label = groups.items[i]["label"]
        code = groups.items[i]["code"]
        peak = int(np.nanargmax(values))
        result.evidence(name, values[peak], label, code=code, time=analysis.kst(times[peak]), label=f"{metric_label(name)} 최고값")
        cumulative = np.cumsum(np.nan_to_num(rain))
        end = None
        if cumulative[-1] > 0:
            end = int(np.argmax(cumulative >= metrics.RAIN_END_SHARE * cumulative[-1]))
            result.evidence(name, values[end], label, code=code, time=analysis.kst(times[end]),
                            label=f"강우 종료(누적 95%) 시각의 {metric_label(name)}")
            result.evidence(name, values[-1], label, code=code, time=analysis.kst(times[-1]), label=f"마지막 저장 시각의 {metric_label(name)}")
            result.evidence(name, values[-1] - values[end], label, code=code, kind="change",
                            label=f"강우 종료 이후 {metric_label(name)} 변화", time=f"{analysis.kst(times[end])}부터 {analysis.kst(times[-1])}까지")
        series.append({"name": f"region_{code}", "label": label, "unit": metric_unit(name), "values": [number(v, 5) for v in values],
                       "code": code, "level": groups.level, "mark": end})
    result.data["charts"].append({"kind": "series", "title": f"{metric_label(name)} 변화", "mark_label": "강우 종료", "times": times,
                                  "frame_ids": [f["id"] for f in run.frames], "series": series})
    result.step(f"상위 {len(indexes)}곳의 저장 시각별 {metric_label(name)} 분석", f"저장 시각 {len(times)}개")


def charts_for_regions(session, plan, result, groups, base, columns, names, tables, highlight, sort):
    run = session.run
    level = groups.level
    if level == "area":
        return
    if sort and tables:
        unit = metric_unit(sort["metric"])
        result.data["charts"].insert(0, {"kind": "bars", "title": f"{metric_label(sort['metric'])}", "unit": unit,
                                         "rows": [{"label": (f"{row['group']}: " if row.get("group") else "") + row["label"],
                                                   "value": row.get(sort["metric"]), "level": row.get("level"), "code": row["code"]}
                                                  for row in tables]})
    pair = plan.get("correlate") or [c["metric"] for c in (plan["filters"] or [c for g in plan["groups"] for c in g["filters"]])][:2]
    pair = list(dict.fromkeys(pair))
    if len(pair) == 2:
        marked = {groups.items[i]["code"]: label.rsplit(" ", 1)[0] if plan["groups"] else "조건 충족" for i, label in highlight}
        points = []
        for i in base:
            x, y = columns[pair[0]][i], columns[pair[1]][i]
            if np.isfinite(x) and np.isfinite(y):
                item = groups.items[i]
                points.append({"label": item["label"], "x": number(x), "y": number(y), "code": item["code"], "level": item.get("level"),
                               "group": marked.get(item["code"])})
        result.data["charts"].append({"kind": "scatter", "title": f"{with_and(metric_label(pair[0]))} {metric_label(pair[1])}",
                                      "x": {"label": metric_label(pair[0]), "unit": metric_unit(pair[0])},
                                      "y": {"label": metric_label(pair[1]), "unit": metric_unit(pair[1])}, "points": points})
    features = []
    catalog = regions.catalog()
    for i, label in highlight:
        item = groups.items[i]
        features.append({"type": "Feature", "geometry": catalog.geometry(level, item["code"]),
                         "properties": {"label": f"{label}. {item['label']}", "level": level, "code": item["code"]}})
    actions = []
    if features:
        actions.append({"type": "highlight", "features": features[:60]})
        lons, lats = zip(*[p for f in features for p in analysis.flatten(f["geometry"]["coordinates"])])
        actions.append({"type": "fit_bounds", "bounds": [min(lons), min(lats), max(lons), max(lats)], "label": "강조한 지역"})
    if plan["when"] != "event_maximum":
        actions.append({"type": "select_frame", "frame_id": run.frames[plan["when"]]["id"], "label": session.time_label(plan["when"])})
    actions.append({"type": "set_layer", "layer": "depth"})
    result.data["map_actions"] = actions
    if plan["when"] == "event_maximum":
        result.limit("사건 전체 지표로 고른 지역은 같은 시각에 함께 침수되었다는 뜻이 아닙니다. 지도 강조는 시각과 무관합니다.")


# Time series -----------------------------------------------------------------------------------------------------

REGION_SERIES_KEYS = {"max_depth_m": "max_depth_m", "mean_depth_m": "mean_depth_m", "flooded_area_m2": "flooded_area_m2",
                      "flooded_share": "flooded_share", "rain_interval_mm": "rain_mm"}
DEPTH_SERIES = ("max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share")
RAIN_SERIES = ("rain_interval_mm", "rain_60min_mm")


def timeseries(session, plan, result, cancelled):
    run = session.run
    region = plan["region"]
    start, end = plan["range"]
    times = run.times[start:end + 1]
    threshold = plan["threshold"]
    names = plan["metrics"]
    values = {}
    spatial = [n for n in names if n in REGION_SERIES_KEYS or n == "rain_60min_mm"]
    if spatial:
        if region.kind in regions.LEVELS:
            index = regions.catalog().get(region.kind, region.detail["code"])[0]
            table = analysis.region_series(run, threshold)[region.kind]
            full = {n: table[REGION_SERIES_KEYS[n]][:, index] for n in spatial if n in REGION_SERIES_KEYS}
        else:
            if cancelled():
                raise Cancelled
            table = analysis.mask_series(run, region.mask, threshold)
            full = {n: np.asarray(table[REGION_SERIES_KEYS[n]]) for n in spatial if n in REGION_SERIES_KEYS}
        if "rain_60min_mm" in spatial:
            if any("sliding_mm" not in f for f in run.frames):
                result.data["missing"]["rain_60min_mm"] = "이 실행에는 60분 강우 요약이 저장되지 않았습니다."
            else:
                weights = session.region_gauges(region)
                full["rain_60min_mm"] = np.array([np.dot(weights, f["sliding_mm"]) / region.cells for f in run.frames])
        for name, series in full.items():
            values[name] = np.asarray(series, dtype=np.float64)[start:end + 1]
    for name in names:
        if name in values or name in spatial:
            continue
        try:
            values[name] = metrics.interval_series(run, name, start, end)
        except metrics.MissingData as exc:
            result.data["missing"][name] = str(exc)
    if not values:
        raise metrics.MissingData("; ".join(result.data["missing"].values()) or "계산할 수 있는 시계열이 없습니다.")
    shown = [n for n in names if n in values]
    result.describe_metrics(shown)
    region_label = region.label
    range_label = f"{analysis.kst(times[0])} ~ {analysis.kst(times[-1])} (저장 시각 {len(times)}개)"
    result.data["scope"] = {"region": region_label, "time": range_label, "threshold_m": threshold}
    performance_only = not any(n in spatial for n in shown)
    if performance_only:
        result.data["scope"]["region"] = "실행 전체"
    result.step(f"{'실행 전체' if performance_only else region_label} 저장 시각 {len(times)}개의 지표 {len(shown)}개 계산",
                ", ".join(metric_label(n) for n in shown))
    subject = "실행 전체" if performance_only else region_label
    frame_ids = [f["id"] for f in run.frames[start:end + 1]]
    for name in shown:
        series = values[name]
        known = np.isfinite(series)
        if not known.any():
            continue
        peak = int(np.nanargmax(series))
        low = int(np.nanargmin(series))
        result.evidence(name, series[peak], subject, time=analysis.kst(times[peak]), frame=start + peak, label=f"{metric_label(name)} 최고값")
        result.evidence(name, series[low], subject, time=analysis.kst(times[low]), frame=start + low, label=f"{metric_label(name)} 최저값")
        result.evidence(name, float(np.nanmedian(series)), subject, time=range_label, label=f"{metric_label(name)} 중앙값")
        result.evidence(name, series[-1], subject, time=analysis.kst(times[-1]), label=f"마지막 저장 시각의 {metric_label(name)}")
        if name == "max_depth_m" and (run.directory / "maximum.npz").is_file() and (start, end) == (0, len(run.frames) - 1):
            result.evidence(name, float(np.max(run.maximum()[region.mask])), subject, time="사건 전체(모든 계산 단계)",
                            label="사건 중 물이 가장 깊게 쌓인 곳의 수심(셀별 최대 수심 배열, 시각 없음)")
            result.limit("최대 수심의 시각은 10분 저장 시각 기준입니다. 모든 계산 단계에서 기록한 사건 최대 수심은 저장 시각 사이에 생겼을 수 있어 "
                         "저장 시각의 최고값보다 클 수 있습니다.")
        if name in ("max_depth_m", "mean_depth_m"):
            above = np.flatnonzero(series >= threshold)
            result.evidence("frames_above_threshold", int(above.size), subject, unit="count",
                            label=f"{metric_label(name)}이(가) {threshold:g} m 이상인 저장 시각 수",
                            time=(f"{analysis.kst(times[above[0]])} ~ {analysis.kst(times[above[-1]])}" if above.size else None))
    depth = next((n for n in DEPTH_SERIES if n in values), None)
    rain = next((n for n in RAIN_SERIES if n in values), None)
    if depth and rain:
        d, r = values[depth], values[rain]
        lag = (int(np.nanargmax(d)) - int(np.nanargmax(r))) * 10
        result.evidence("peak_lag_minutes", lag, subject, unit="min",
                        label=f"{metric_label(rain)} 최고 시각부터 {metric_label(depth)} 최고 시각까지",
                        time=f"{analysis.kst(times[int(np.nanargmax(r))])} → {analysis.kst(times[int(np.nanargmax(d))])}")
        wet = np.flatnonzero(r > 0)
        if wet.size and wet[-1] < len(times) - 1:
            last = int(wet[-1])
            result.evidence(depth, d[last], subject, time=analysis.kst(times[last]), label=f"마지막 강우 구간 끝의 {metric_label(depth)}")
            result.evidence(depth, d[-1] - d[last], subject, kind="change", label=f"마지막 강우 이후 {metric_label(depth)} 변화",
                            time=f"{analysis.kst(times[last])} → {analysis.kst(times[-1])}")
        result.limit("강우와 수심의 시차는 저장 시각(10분 간격) 기준이며 인과관계를 뜻하지 않습니다.")
    rows = []
    if plan.get("rank"):
        spec = plan["rank"]
        series = values.get(spec["metric"])
        if series is None:
            raise metrics.MissingData(result.data["missing"].get(spec["metric"], "순위를 매길 값이 없습니다."))
        known = np.flatnonzero(np.isfinite(series))
        order = sorted(known, key=lambda i: (-series[i] if spec["order"] == "desc" else series[i], i))[:spec["limit"]]
        for rank_, i in enumerate(order, 1):
            row = {"rank": rank_, "time": analysis.kst(times[i]), "frame_id": frame_ids[i]}
            for name in shown:
                row[name] = number(values[name][i])
                result.evidence(name, values[name][i], subject, time=analysis.kst(times[i]), frame=start + i,
                                label=f"{metric_label(spec['metric'])} {'높은' if spec['order'] == 'desc' else '낮은'} 순 {rank_}위 구간의 "
                                      f"{metric_label(name)}")
            rows.append(row)
        result.data["conditions"].append(f"{metric_label(spec['metric'])} {'높은' if spec['order'] == 'desc' else '낮은'} 순 상위 {len(rows)}개 구간")
        result.step("구간 순위", f"{metric_label(spec['metric'])} 기준 {len(rows)}개")
    if plan.get("correlate"):
        correlation(result, [values.get(n, np.full(len(times), np.nan)) for n in plan["correlate"]], plan["correlate"],
                    f"{subject}, 저장 시각 {len(times)}개")
    if rows:
        result.data["table"] = {"columns": [{"key": "time", "label": "시각"}] + [
            {"key": n, "label": metric_label(n), "unit": metric_unit(n)} for n in shown], "rows": rows,
            "shown_rows": len(rows), "total_rows": len(times)}
    result.data["charts"].append({"kind": "series", "title": f"{subject} 시간 변화", "times": times, "frame_ids": frame_ids,
                                  "series": [{"name": n, "label": metric_label(n), "unit": metric_unit(n),
                                              "values": [number(v, 5) for v in values[n]]} for n in shown]})
    actions = []
    first = shown[0]
    peak = int(np.nanargmax(values[first]))
    actions.append({"type": "select_frame", "frame_id": frame_ids[peak], "label": f"{metric_label(first)} 최고 시각 {analysis.kst(times[peak])}"})
    if not performance_only and region.kind != "all":
        features = analysis.region_features(session, region)
        actions.insert(0, {"type": "highlight", "features": features})
        lons, lats = zip(*[p for f in features for p in analysis.flatten(f["geometry"]["coordinates"])])
        actions.append({"type": "fit_bounds", "bounds": [min(lons), min(lats), max(lons), max(lats)], "label": region_label})
    actions.append({"type": "set_layer", "layer": "blocks" if performance_only and run.mode == "optimized" else "depth"})
    result.data["map_actions"] = actions
    if result.data["missing"]:
        result.data["status"] = "partial"
    result.limit("저장 시각 사이의 변화는 관측하지 않았습니다. 시각과 지속 시간은 10분 간격 기준 근사입니다.")
    if not performance_only:
        result.limit("수심은 모의값이며 실측이 아닙니다.")


# Run summary and comparison ---------------------------------------------------------------------------------------

def run_summary(session, plan, result, cancelled):
    run = session.run
    values = metrics.run_values(run)
    row = {"label": run.label()}
    shown = []
    for name in plan["metrics"]:
        if name not in values:
            result.data["missing"][name] = f"이 실행에는 {metric_label(name)} 기록이 없습니다."
            continue
        shown.append(name)
        row[name] = number(values[name])
        result.evidence(name, values[name], run.label(), run_id=run.id, aggregation="실행 전체")
    result.describe_metrics(shown)
    result.data["scope"] = {"region": "실행 전체", "time": "사건 전체(특정 시각의 값이 아님)"}
    result.step("실행 기록 조회", f"지표 {len(shown)}개")
    if not shown:
        result.data["status"] = "insufficient_data"
        result.data["message"] = "; ".join(result.data["missing"].values())
        return
    result.data["table"] = {"columns": [{"key": "label", "label": "실행"}] + [
        {"key": n, "label": metric_label(n), "unit": metric_unit(n)} for n in shown], "rows": [row], "shown_rows": 1, "total_rows": 1}
    if result.data["missing"]:
        result.data["status"] = "partial"
    if any(n in ("speedup", "runtime_reduction_pct") for n in shown):
        result.data["comparisons"].append({"comparison_type": "algorithm_equivalence", "same_physical_conditions": True,
                                           "reference_run_id": run.info.get("reference_id"), "optimized_run_id": run.id})


def comparison_type(first, second):
    a, b = analysis.run_settings(first.info), analysis.run_settings(second.info)
    physical = [k for k in ("drainage", "drain_mm_h", "drainage_scale", "boundary") if a.get(k) != b.get(k)]
    scenario_a, scenario_b = first.info["scenario"], second.info["scenario"]
    if (scenario_a.get("start"), scenario_a.get("end")) != (scenario_b.get("start"), scenario_b.get("end")):
        physical.append("rain_window")
    if a.get("bounds") != b.get("bounds"):
        physical.append("bounds")
    if physical:
        return {"comparison_type": "scenario_difference", "same_physical_conditions": False, "changed_parameters": physical,
                "meaning": "물리 조건이 다른 두 모의 상태의 차이이며 계산 오차나 예측 정확도가 아닙니다."}
    return {"comparison_type": "algorithm_equivalence", "same_physical_conditions": True,
            "reference_run_id": first.id if first.mode == "reference" else second.id,
            "optimized_run_id": first.id if first.mode == "optimized" else second.id,
            "changed_parameters": [k for k in ("threads", "block_cells") if a.get(k) != b.get(k)] + (
                ["mode"] if first.mode != second.mode else []),
            "meaning": "같은 물리 조건의 두 계산이 같은 수심을 내는지 본 구현 일치도이며 예측 정확도가 아닙니다."}


def run_comparison(session, plan, result, cancelled):
    other = plan["other"]
    args = {"run_a": "current", "run_b": other.id}
    if plan.get("region_spec"):
        args["region"] = plan["region_spec"]
    data = analysis.compare_runs(session, args)
    first = session.run
    kind = comparison_type(first, other)
    result.data["comparisons"].append(kind)
    subject_a, subject_b = first.label(), other.label()
    result.data["scope"] = {"region": (data.get("event_maximum") or {}).get("region", {}).get("label", "계산 영역 전체")
                            if isinstance(data.get("event_maximum"), dict) else "계산 영역 전체", "time": "사건 전체"}
    performance = data.get("performance_a_vs_b")
    if performance:
        result.evidence("calculation_seconds", performance["calculation_seconds"][0], subject_a, run_id=first.id)
        result.evidence("calculation_seconds", performance["calculation_seconds"][1], subject_b, run_id=other.id)
        if performance.get("time_reduction_of_a_vs_b") is not None:
            result.evidence("runtime_reduction_pct", performance["time_reduction_of_a_vs_b"] * 100, "두 실행 비교",
                            label=f"{subject_b} 대비 {subject_a}의 계산 시간 단축률")
    per_frame = data.get("per_frame")
    meaning = "두 계산의 일치도" if kind["comparison_type"] == "algorithm_equivalence" else "가정이 다른 두 모의 상태의 차이"
    if per_frame:
        result.evidence("max_rmse_m", per_frame.get("max_rmse_m"), "두 실행 비교", unit="m",
                        label=f"저장 시각별 수심 RMSE 최댓값({meaning})", frames=per_frame.get("frames"))
        result.evidence("min_iou", per_frame.get("min_iou"), "두 실행 비교", unit="",
                        label=f"저장 시각별 침수 영역 IoU 최솟값({meaning})")
    event = data.get("event_maximum")
    if isinstance(event, dict):
        result.evidence("event_flooded_area_m2", event["flooded_area_m2"][0], subject_a)
        result.evidence("event_flooded_area_m2", event["flooded_area_m2"][1], subject_b)
        result.evidence("max_depth_m", event["max_depth_m"][0], subject_a, label="사건 중 물이 가장 깊게 쌓인 곳의 수심")
        result.evidence("max_depth_m", event["max_depth_m"][1], subject_b, label="사건 중 물이 가장 깊게 쌓인 곳의 수심")
    result.describe_metrics(["calculation_seconds", "event_flooded_area_m2", "max_depth_m"])
    result.data["conditions"].append(f"{subject_a}와 {subject_b} 비교: " + ("물리 조건 같음" if kind["same_physical_conditions"]
                                                                       else "바뀐 조건 " + ", ".join(kind["changed_parameters"])))
    result.step("두 저장 실행 비교", data.get("summary"))
    result.limit(data.get("note"))


def simulation_proposal(session, plan, result, cancelled):
    data = analysis.propose_simulation(session, {"changes": plan["changes"], "purpose": plan["purpose"]})
    result.data["proposal"] = session.proposal
    result.data["existing_run"] = data.get("existing_run")
    result.data["command"] = data.get("command")
    result.data["scope"] = {"region": "계산 범위 전체", "time": "같은 강우 구간"}
    result.step("추가 시뮬레이션 조건 확인", data.get("summary"))
    result.limit("새 계산은 사용자가 승인해야 시작됩니다. 결과는 현재 근사 모델의 모의값입니다.")


def unsupported(session, plan, result, cancelled):
    result.data["status"] = "unsupported"
    result.data["message"] = plan["reason"]
    result.step("지원 범위 확인", plan["reason"], "skipped")


# Experiments -----------------------------------------------------------------------------------------------------

MODE_ORDER = {"reference": 0, "optimized": 1, "common": 2}


def change_unit(unit, change):
    """A change of a ratio or a percentage is in percentage points."""
    if unit == "ratio":
        return "%p", change * 100
    if unit == "%":
        return "%p", change
    return unit, change


def condition_display(data, conditions, skip=()):
    parts = []
    for key, value in conditions.items():
        if key in skip or value is None:
            continue
        if key == "mode":
            parts.append(experiment_data.MODE.get(value, value))
        else:
            parts.append(f"{data.conditions.get(key, key)} {value:g}" if isinstance(value, float) else f"{data.conditions.get(key, key)} {value}")
    return ", ".join(parts)


def experiment(session, plan, result, cancelled):
    data = experiment_data.load(plan["experiment"])
    names = plan["metrics"]
    # Rows marked common hold results that do not depend on the calculation mode, so a mode condition keeps them.
    rows = [r for r in data.rows if all(any(same(r["conditions"].get(k), v) for v in values)
                                        or (k == "mode" and r["conditions"].get("mode") == "common") for k, values in plan["where"].items())]
    keys = [k for k in data.conditions if k != "mode"]
    pivot = OrderedDict()
    for item in rows:
        mode = item["conditions"].get("mode", "common")
        present = [n for n in names if n in item["values"]]
        if not present:
            continue
        key = tuple(item["conditions"].get(k) for k in keys)
        entry = pivot.setdefault(key, {"conditions": {k: item["conditions"].get(k) for k in keys}, "cells": {}})
        for name in present:
            entry["cells"][(name, mode)] = (item["values"][name], item["ranges"].get(name), name in item["derived"], item.get("runs"))
    columns = sorted({c for entry in pivot.values() for c in entry["cells"]}, key=lambda c: (names.index(c[0]), MODE_ORDER.get(c[1], 3)))
    for name in names:
        if not any(c[0] == name for c in columns):
            result.data["missing"].setdefault(name, "선택한 실험 조건에는 이 지표 기록이 없습니다.")
    result.describe_metrics(names)
    fixed = ", ".join(f"{k} {v}" for k, v in data.fixed.items() if not isinstance(v, (list, dict)) and not k.endswith("_source"))
    result.data["scope"] = {"experiment": data.id, "title": data.title, "fixed_conditions": data.fixed,
                            "region": "서울 전역 계산 범위", "time": "실험 기록"}
    result.data["experiment"] = {"id": data.id, "title": data.title, "description": data.description, "sources": data.sources}
    if plan["where"]:
        result.data["conditions"].append(", ".join(f"{data.conditions[k]} {', '.join(map(str, v))}" for k, v in plan["where"].items()))
    if fixed:
        result.data["conditions"].append(f"고정 조건: {fixed}")

    def column_for(name, mode):
        options = [c for c in columns if c[0] == name]
        if mode:
            options = [c for c in options if c[1] == mode] or options
        if len(options) > 1:
            preferred = [c for c in options if c[1] == "optimized"]
            if preferred:
                result.data["notes"].append(f"{metric_label(name)} 조건과 정렬은 Optimized 값에 적용했습니다.")
                return preferred[0]
        return options[0] if options else None

    entries = list(pivot.values())
    if plan["filters"]:
        def column(condition):
            target = column_for(condition["metric"], condition.get("mode"))
            return np.array([e["cells"].get(target, (np.nan,))[0] for e in entries], dtype=np.float64)
        hit, cuts = evaluate(plan["filters"], plan["logic"], np.arange(len(entries)), column)
        result.data["conditions"].append(f" {'그리고' if plan['logic'] == 'and' else '또는'} ".join(
            condition_text(c, cut) for c, cut in zip(plan["filters"], cuts)))
        entries = [e for e, ok in zip(entries, hit) if ok]
    x = plan["x"]
    if plan.get("sort"):
        target = column_for(plan["sort"]["metric"], plan["sort"].get("mode"))
        entries.sort(key=lambda e: (not np.isfinite(e["cells"].get(target, (np.nan,))[0]),
                                    -(e["cells"].get(target, (0,))[0]) if plan["sort"]["order"] == "desc" else e["cells"].get(target, (0,))[0]))
    elif x in keys:
        entries.sort(key=lambda e: (e["conditions"].get(x) is None, isinstance(e["conditions"].get(x), str), e["conditions"].get(x) or 0))
    total = len(entries)
    entries = entries[:plan["limit"]]
    result.step(f"{data.title} 실험 기록 조회", f"{len(rows)}개 기록 중 {total}개 조건 행, 지표 {len(names)}개")
    if not entries:
        result.data["status"] = "no_matches"
        result.data["counts"] = {"total": len(pivot), "matched": 0}
        result.limit("조건에 맞는 실험 기록이 없습니다.")
        return
    column_meta = [{"key": k, "label": data.conditions[k]} for k in keys if any(e["conditions"].get(k) is not None for e in entries)]
    for name, mode in columns:
        column_meta.append({"key": f"{name}|{mode}", "label": metric_label(name) + (f" ({experiment_data.MODE[mode]})" if mode != "common" else ""),
                            "unit": metric_unit(name)})
    table_rows = []
    for entry in entries:
        row = {k: entry["conditions"].get(k) for k in keys}
        subject = condition_display(data, entry["conditions"])
        for (name, mode), (value, bounds, derived, runs) in entry["cells"].items():
            row[f"{name}|{mode}"] = number(value)
            result.evidence(name, value, subject + (f", {experiment_data.MODE[mode]}" if mode != "common" else ""),
                            experiment=data.id, conditions={**entry["conditions"], "mode": mode}, range=bounds, runs=runs,
                            derived=True if derived else None, source=data.sources[0])
        table_rows.append(row)
    if plan.get("baseline") is not None and x in keys:
        base = {tuple((k, v) for k, v in e["conditions"].items() if k != x): e for e in pivot.values() if same(e["conditions"].get(x), plan["baseline"])}
        for entry, row in zip(entries, table_rows):
            if same(entry["conditions"].get(x), plan["baseline"]):
                continue
            reference = base.get(tuple((k, v) for k, v in entry["conditions"].items() if k != x))
            if not reference:
                continue
            for column_key, (value, *_rest) in entry["cells"].items():
                if column_key not in reference["cells"]:
                    continue
                before = reference["cells"][column_key][0]
                name, mode = column_key
                subject = condition_display(data, entry["conditions"]) + (f", {experiment_data.MODE[mode]}" if mode != "common" else "")
                unit, change = change_unit(metric_unit(name), value - before)
                result.evidence(name, change, subject, unit=unit, kind="change", derived=True,
                                label=f"{metric_label(name)}의 {data.conditions[x]} {plan['baseline']} 대비 변화")
                if before:
                    result.evidence("relative_change_pct", (value - before) / abs(before) * 100, subject, unit="%", kind="change",
                                    derived=True, label=f"{metric_label(name)}의 {data.conditions[x]} {plan['baseline']} 대비 상대 변화")
                row[f"{name}|{mode}|change"] = number(change)
        column_meta += [{"key": f"{c['key']}|change", "label": f"{c['label']} 변화", "unit": change_unit(c["unit"], 0)[0]}
                        for c in column_meta if "|" in c["key"] and any(f"{c['key']}|change" in r for r in table_rows)]
        result.data["conditions"].append(f"{data.conditions[x]} {plan['baseline']} 대비 변화")
    result.data["table"] = {"columns": column_meta, "rows": table_rows, "shown_rows": len(table_rows), "total_rows": total, "x_key": x}
    result.data["counts"] = {"total": len(pivot), "matched": total}
    others = [k for k in keys if k != x]
    lines = OrderedDict()
    labels = []
    for entry in entries:
        xv = entry["conditions"].get(x)
        if xv is None:
            continue
        if xv not in labels:
            labels.append(xv)
        context = condition_display(data, {k: entry["conditions"].get(k) for k in others})
        for (name, mode), (value, *_rest) in entry["cells"].items():
            series_label = metric_label(name) + (f" ({experiment_data.MODE[mode]})" if mode != "common" else "") + (f", {context}" if context else "")
            lines.setdefault(series_label, {"label": series_label, "unit": metric_unit(name), "points": {}})["points"][xv] = number(value)
    if labels and lines:
        result.data["charts"].append({"kind": "xy", "title": data.title, "x": {"label": data.conditions.get(x, x), "values": labels},
                                      "series": [{"label": s["label"], "unit": s["unit"], "values": [s["points"].get(v) for v in labels]}
                                                 for s in list(lines.values())[:8]]})
    modes = {mode for _, mode in columns}
    for comparison in data.comparisons:
        if comparison["comparison_type"] == "algorithm_equivalence" and not {"reference", "optimized"} <= modes:
            continue
        result.data["comparisons"].append(comparison)
    if result.data["missing"]:
        result.data["status"] = "partial"
    for note in data.notes:
        result.limit(note)
    result.limit("실험 기록은 정해진 사건과 측정 환경의 결과이며 다른 강우 조건에 그대로 일반화하지 않습니다.")


# Deterministic answer --------------------------------------------------------------------------------------------

def summary_text(result):
    """A plain answer built only from the result; used for value questions and whenever Solar's answer is unusable."""
    status = result["status"]
    if status in ("insufficient_data", "unsupported", "invalid_plan", "failed", "cancelled"):
        return result.get("message") or "분석을 완료하지 못했습니다."
    lines = []
    kind = result["analysis_type"]
    scope = result.get("scope") or {}
    if kind == "regional":
        counts = result.get("counts") or {}
        table = result.get("table") or {"rows": [], "columns": []}
        metric_columns = [c for c in table["columns"] if c.get("unit") is not None]
        if "groups" in counts:
            lines.append(", ".join(f"{name} {count}곳" for name, count in counts["groups"].items()) + f"입니다({scope.get('region')} 기준).")
        elif scope.get("group_by") == "area":
            row = table["rows"][0] if table["rows"] else {}
            lines.append(f"{scope.get('region')}, {scope.get('time')}: " + ", ".join(
                f"{c['label']} {display(row.get(c['key']), c['unit'])}" for c in metric_columns[:3]) + ".")
        elif table["rows"]:
            first = table["rows"][0]
            if table.get("sort_key") == "post_rain_flood_h" and any(row.get("post_rain_censored") for row in table["rows"]):
                return "표는 기록에서 확인한 지속 시간의 하한순입니다. 침수가 해소되기 전에 기록이 끝난 지역이 있어 실제 지속 시간 순위는 확정할 수 없습니다."
            sort_column = next((c for c in metric_columns if c["key"] == table.get("sort_key")), None)
            filtered = result["conditions"] and counts.get("matched") != counts.get("total")
            lines.append((f"{scope.get('region')} 중 {counts.get('matched')}곳이 조건을 만족합니다. " if filtered else "") +
                         (f"1위는 {first['label']}" + (f"({sort_column['label']} {display(first.get(sort_column['key']), sort_column['unit'])}"
                                                       f"{' 이상' if first.get(sort_column.get('censored_key', '')) else ''})"
                                                      if sort_column else "") + "입니다."))
        if status == "no_matches":
            lines.append("조건을 만족한 지역이 없습니다. 조건은 완화하지 않았습니다.")
    elif kind == "timeseries":
        for e in result["evidence"]:
            if e["label"].endswith("최고값"):
                lines.append(f"{e['subject']} {e['label']}: {e['display']} ({e.get('time')})")
    elif kind in ("run_summary", "run_comparison"):
        lines += [f"{e['subject']} {e['label']}: {e['display']}" for e in result["evidence"]]
        if kind == "run_summary":
            lines.append("실행 전체의 값이며 특정 시각의 값이 아닙니다.")
    elif kind == "experiment":
        lines.append(experiment_direction(result) if status != "no_matches" else "조건에 맞는 실험 기록이 없습니다.")
    elif kind == "simulation_proposal":
        lines.append(result["steps"][-1]["summary"] if result["steps"] else "추가 시뮬레이션을 제안했습니다.")
    return "\n".join(line for line in lines if line) or "표시할 결과가 없습니다."


def josa(word, final, plain):
    """word + the particle that follows its last spoken syllable; a trailing (note) is skipped."""
    base = re.sub(r"\s*\([^)]*\)$", "", str(word)).strip()
    last = base[-1:]
    if "가" <= last <= "힣":
        return word + (final if (ord(last) - 0xAC00) % 28 else plain)
    return word + (final if last in "013678" else plain)


def ro(text):
    """text + 로/으로 by how its last character is read (digits and units included)."""
    last = str(text).strip()[-1:]
    if "가" <= last <= "힣":
        final = (ord(last) - 0xAC00) % 28
        return text + ("로" if final in (0, 8) else "으로")
    return text + ("으로" if last in "036" else "로")


def experiment_direction(result):
    """How the first recorded metrics move from the first to the last value of the compared condition."""
    table = result.get("table") or {}
    rows, x = table.get("rows") or [], table.get("x_key")
    x_column = next((c for c in table.get("columns", []) if c["key"] == x), None)
    ordered = [r for r in rows if r.get(x) is not None]
    if not x_column or len(ordered) < 2:
        return f"{(result.get('scope') or {}).get('title', '실험')} 기록을 비교했습니다."
    other_conditions = [c for c in table["columns"] if c.get("unit") is None and c["key"] != x]
    contexts = list(dict.fromkeys(tuple(row.get(c["key"]) for c in other_conditions) for row in ordered))
    if len(contexts) > 1:
        return split_direction(table, x_column, other_conditions, contexts, ordered)
    ordered.sort(key=lambda row: row[x])
    first, last = ordered[0], ordered[-1]
    parts = []
    for column in [c for c in table["columns"] if c.get("unit") is not None and not c["key"].endswith("|change")][:2]:
        a, b = first.get(column["key"]), last.get(column["key"])
        if a is None or b is None:
            continue
        verb = "줄었습니다" if b < a else "늘었습니다" if b > a else "같았습니다"
        parts.append(f"{josa(column['label'], '은', '는')} {display(a, column['unit'])}에서 {ro(display(b, column['unit']))} {verb}" if a != b
                     else f"{josa(column['label'], '은', '는')} {verb}")
    if not parts:
        return f"{x_column['label']}별 기록을 비교했습니다."
    parts[:-1] = [text.replace("줄었습니다", "줄었고").replace("늘었습니다", "늘었고").replace("같았습니다", "같았고")
                  for text in parts[:-1]]
    return f"{josa(x_column['label'], '을', '를')} {first[x]}에서 {ro(str(last[x]))} 바꾸면 " + ", ".join(parts[:-1]) + \
        (", " if len(parts) > 1 else "") + parts[-1] + "."


EVENT_NAMES = {"extreme": "극한 호우", "localized": "국지 호우", "widespread_long": "광역 장시간 호우", "weak": "약한 비", "dry": "무강우"}


def split_direction(table, x_column, others, contexts, rows):
    """When the compared condition was recorded under several other conditions (rain events, say), the direction of
    the first metric in each, so the reader sees whether the effect agrees or reverses. Directions only, no values."""
    x = x_column["key"]
    column = next((c for c in table["columns"] if c.get("unit") is not None and not c["key"].endswith("|change")), None)
    if column is None:
        return f"{x_column['label']}별 결과를 " + ", ".join(c["label"] for c in others) + "별로 나눠 비교했습니다."
    moves = {}
    span = None
    for context in contexts:
        members = sorted((r for r in rows if tuple(r.get(c["key"]) for c in others) == context and r.get(column["key"]) is not None),
                         key=lambda r: r[x])
        if len(members) < 2:
            continue
        a, b = members[0][column["key"]], members[-1][column["key"]]
        verb = "줄었습니다" if b < a else "늘었습니다" if b > a else "변하지 않았습니다"
        name = ", ".join(EVENT_NAMES.get(v, str(v)) for v in context if v is not None)
        moves.setdefault(verb, []).append(name)
        span = span or (members[0][x], members[-1][x])
    if not moves or span is None:
        return f"{x_column['label']}별 기록을 비교했습니다."
    clauses = [f"{', '.join(names)}에서는 {verb}" for verb, names in moves.items()]
    if len(clauses) > 1:
        clauses[:-1] = [c.replace("줄었습니다", "줄었고").replace("늘었습니다", "늘었고").replace("변하지 않았습니다", "변하지 않았고")
                        for c in clauses[:-1]]
    label = re.sub(r"^(.*) \((Reference|Optimized)\)$", lambda m: f"{m.group(2)}의 {m.group(1)}", column["label"])
    return (f"{josa(x_column['label'], '을', '를')} {span[0]}에서 {ro(str(span[1]))} 바꾸면 {josa(label, '은', '는')} "
            + ", ".join(clauses) + ".")


def row_text(row, columns):
    return f"{row['label']}(" + ", ".join(f"{c['label']} {display(row.get(c['key']), c['unit'])}" for c in columns) + ")"
