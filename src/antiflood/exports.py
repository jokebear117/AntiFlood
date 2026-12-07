"""Convert stored run arrays and statistics into files for QGIS, Python and presentations. Nothing is recomputed."""

import csv
from datetime import datetime
from io import BytesIO, StringIO
import json

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rasterio.io import MemoryFile
from rasterio.warp import transform_geom
from rasterio.windows import Window, transform as window_transform

from . import regions
from .analysis import KST
from .data import ROOT
from .frames import DEPTH_BINS, DEPTH_COLORS

NODATA = -9999.0
DISCLAIMER = "AntiFlood WCA2D 30m 모의 수심이며 실측값이 아닙니다."
FONT = ROOT / "web/fonts/SCDream4.otf"


def kst_text(time):
    return datetime.fromisoformat(time.replace("Z", "+00:00")).astimezone(KST).strftime("%Y-%m-%d %H:%M") if time else ""


def csv_bytes(header, rows):
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    # Excel reads UTF-8 Korean text only with the byte-order mark.
    return buffer.getvalue().encode("utf-8-sig")


def stats_csv(run, table):
    basis = table["basis"]
    header = ["run_id", "basis", "time_kst", "threshold_m", "level", "code", "name", "district_code", "district_name",
              "cells", "coverage", "max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share",
              "rain_mm", "rain_basis", "drainage_mean_mm_h", "pump_limited_share"]
    rows = [[run.id, basis["label"], kst_text(basis["time"]), table["threshold_m"], table["level"], row["code"], row["name"],
             row["district_code"], row["district_name"], row["cells"], row["coverage"], row["max_depth_m"],
             row["mean_depth_m"], row["flooded_area_m2"], row["flooded_share"], row["rain_mm"], table["rain_basis"],
             row["drainage_mean_mm_h"], row["pump_limited_share"]] for row in table["rows"]]
    return csv_bytes(header, rows)


def series_csv(run, series):
    header = ["run_id", "region", "code", "frame", "frame_id", "time_kst", "threshold_m",
              "max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share", "rain_mm"]
    rows = []
    for i, frame in enumerate(run.frames):
        values = [series["values"][key][i] for key in ("max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share", "rain_mm")]
        rows.append([run.id, series["label"], series.get("code", ""), i, frame["id"], kst_text(frame["time"]),
                     series["threshold_m"], *values])
    return csv_bytes(header, rows)


def geotiff(run, depth, basis, mask=None, label="계산 영역 전체"):
    """Float32 depth in metres on the run's own grid; invalid or masked cells are NoData, dry cells stay 0."""
    valid = run.valid if mask is None else run.valid & mask
    rows, cols = np.nonzero(valid)
    window = Window(int(cols.min()), int(rows.min()), int(cols.max() - cols.min() + 1), int(rows.max() - rows.min() + 1))
    view = np.s_[int(window.row_off):int(window.row_off + window.height), int(window.col_off):int(window.col_off + window.width)]
    data = np.where(valid[view], np.asarray(depth, dtype=np.float32)[view], NODATA).astype(np.float32)
    profile = {"driver": "GTiff", "dtype": "float32", "count": 1, "height": data.shape[0], "width": data.shape[1],
               "crs": run.crs, "transform": window_transform(window, run.affine), "nodata": NODATA,
               "compress": "deflate", "predictor": 3, "tiled": True, "blockxsize": 256, "blockysize": 256}
    with MemoryFile() as memory:
        with memory.open(**profile) as target:
            target.write(data, 1)
            target.update_tags(units="m", quantity="simulated water depth", run_id=run.id, basis=basis["label"],
                               time_utc=basis["time"] or "event_maximum", region=label, cell_size_m="30",
                               note="AntiFlood WCA2D 30m simulated depth, not observed",
                               terrain="FABDEM V1-2 (CC BY-NC-SA 4.0)")
            target.set_band_description(1, "water_depth_m")
        return memory.read()


def region_geojson(run, level, row, basis, threshold):
    feature = {"type": "Feature", "geometry": regions.catalog().geometry(level, row["code"]),
               "properties": {**{k: row[k] for k in row}, "level": level, "run_id": run.id, "basis": basis["label"],
                              "time_kst": kst_text(basis["time"]), "threshold_m": threshold}}
    return json.dumps({"type": "FeatureCollection", "crs_note": "EPSG:4326", "source": regions.SOURCE["attribution"],
                       "features": [feature]}, ensure_ascii=False).encode("utf-8")


def bbox_geojson(run, bounds, row, basis, threshold):
    west, south, east, north = bounds
    geometry = {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north],
                                                     [west, north], [west, south]]]}
    return geojson(run, geometry, row, basis, threshold)


def geojson(run, geometry, row, basis, threshold):
    feature = {"type": "Feature", "geometry": geometry,
               "properties": {**row, "run_id": run.id, "basis": basis["label"], "time_kst": kst_text(basis["time"]),
                              "threshold_m": threshold}}
    return json.dumps({"type": "FeatureCollection", "features": [feature]}, ensure_ascii=False).encode("utf-8")


def depth_png(run, depth, basis, title, mask):
    """North-up image on the run grid with district outlines, legend, time and sources."""
    valid = mask
    height, width = valid.shape
    indices = np.digitize(np.where(valid, depth, 0), DEPTH_BINS)
    colors = np.asarray(DEPTH_COLORS, dtype=np.float32)[indices]
    base = np.where(valid[..., None], np.array([226, 231, 233], np.float32), np.array([247, 249, 250], np.float32))
    alpha = colors[..., 3:4] / 255
    image = Image.fromarray((base * (1 - alpha) + colors[..., :3] * alpha).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(image)
    inverse = ~run.affine
    for feature in regions.catalog().features["district"]:
        geometry = transform_geom("EPSG:4326", run.crs, feature["geometry"])
        polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        for polygon in polygons:
            for ring in polygon:
                draw.line([inverse * tuple(p) for p in ring], fill=(70, 82, 92), width=1)
    footer = 132
    canvas = Image.new("RGB", (width, height + footer), "white")
    canvas.paste(image, (0, 0))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype(str(FONT), 22)
    small = ImageFont.truetype(str(FONT), 16)
    draw.text((20, height + 12), title, fill=(37, 55, 70), font=font)
    draw.text((20, height + 44), f"{basis['label']} | 실행 {run.id[:6]} | {DISCLAIMER}", fill=(82, 101, 117), font=small)
    x = 20
    edges = list(DEPTH_BINS) + [None]
    for i, color in enumerate(DEPTH_COLORS[1:]):
        draw.rectangle([x, height + 76, x + 28, height + 90], fill=tuple(color[:3]))
        text = f"{edges[i] * 100:g}cm 이상" if edges[i + 1] is None else f"{edges[i] * 100:g}-{edges[i + 1] * 100:g}cm"
        draw.text((x + 34, height + 72), text, fill=(37, 55, 70), font=small)
        x += 150
    draw.text((20, height + 102), "지형 FABDEM V1-2 (CC BY-NC-SA 4.0), 강우 서울시 OA-1168, 경계 " + regions.SOURCE["attribution"],
              fill=(82, 101, 117), font=small)
    buffer = BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def analysis_markdown(record):
    budget = record.get("budget") or {}
    calls = f"Solar 요청 {budget.get('requests', [0])[0]}회" + (
        f", 도구 실행 {budget['tool_calls'][0]}회" if budget.get("tool_calls") else "")
    result = record.get("result") or {}
    lines = [f"# AntiFlood 분석 기록: {record['goal']}", "",
             f"- 저장 시각: {record['created_at']}", f"- 대상 실행: {record['run_label']} (`{record['run_id']}`)",
             f"- 기준 시각: {record.get('frame') or '지정 없음'}", f"- 저장 시각 범위: {record.get('frame_range') or ''}",
             f"- 선택 지역: {(record.get('region') or {}).get('label') or '없음'}",
             f"- 분석 모델: {record.get('model') or ''}, {calls}", "", "## 답변", "", record.get("answer") or "(답변 없음)", "",
             "## 실행한 단계", ""]
    for step in record.get("steps", []):
        lines.append(f"- {step['label']} ({step['status']}): {step.get('summary') or ''}")
    if result.get("conditions"):
        lines += ["", "## 분석 조건", ""] + [f"- {text}" for text in result["conditions"]]
    if result.get("evidence"):
        lines += ["", "## 근거", "", "| ID | 대상 | 지표 | 값 | 시각 |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {e['id']} | {e['subject']} | {e['label']} | {e['display']} | {e.get('time') or ''} |" for e in result["evidence"]]
    lines += ["", "## 한계", "", f"- {DISCLAIMER}"]
    lines += [f"- {text}" for text in result.get("limitations", [])] or [
        "- 배수능력은 시설 제원 추정값 또는 가정값이며 실제 배수량이 아닙니다.",
        "- 강우와 수심의 관계는 저장 시각의 통계적 관련성이며 인과관계가 아닙니다."]
    lines += ["- 수치는 AntiFlood 분석 코드가 저장 결과와 실험 기록에서 계산했고, Solar는 분석 계획과 설명을 맡았습니다.", ""]
    return "\n".join(lines).encode("utf-8")


def filename(run, *parts, suffix):
    safe = "_".join(str(p).replace("/", "-") for p in parts if p not in (None, ""))
    return f"antiflood_{run.id[:6]}_{safe}.{suffix}"

