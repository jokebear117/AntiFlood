"""Render the report's exhibits from the distribution. An optional two-file Replay adds a source check."""
import argparse
import csv
from html import escape
import json
import math
from pathlib import Path
import re
import runpy
from statistics import mean, stdev

ROOT = Path(__file__).resolve().parents[1]
root = ROOT / "docs/results/sfincs-v2"
report = ROOT / "docs/REPORT.html"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("brief", type=Path, nargs="?", help="optional directory with the two original analysis files")
parser.add_argument("output", type=Path, help="a new HTML file, or docs/REPORT.html to update the embedded exhibits")
args = parser.parse_args()
html = report.read_text(encoding="utf-8")


def load(path):
    return json.loads(path.read_bytes())


def lines(path):
    return list(map(json.loads, path.read_bytes().splitlines()))


def embed(key, content):
    global html
    pattern = f"<!--{key}-->.*?<!--/{key}-->"
    html, count = re.subn(pattern, lambda _: f"<!--{key}-->{content}<!--/{key}-->", html, flags=re.S)
    if count != 1:
        raise ValueError(f"Expected one {key} exhibit, got {count}")


def publication_chart(records):
    """Sent-to-published delays, including the queue. All 294 timestamps are shown."""
    delays = [r["published_at"] - r["sent_at"] for r in records]
    service = [r["published_at"] - r["dequeued_at"] for r in records]
    if len(delays) != 294 or min(delays) < 0 or max(delays) > 200:
        raise ValueError("Unexpected delay range")

    def x(i):
        return 52 + i * 720 / 293

    def y(v):
        return 208 - .86 * v

    peak = max(delays)
    idx = delays.index(peak)
    t = records[idx]["interval_end"]
    pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(delays))
    work = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(service))
    split = x(143.5)
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 244" role="img">',
             '<title>개선본 294구간의 송신 시각 및 큐 인출 시각부터 게시까지 걸린 시간</title>',
             f'<rect x="52" y="36" width="{split-52:.1f}" height="172" fill="#eef2f6"/>',
             '<g fill="#46596c" font-size="15">',
             '<text x="52" y="21">준비 144구간</text>',
             f'<text x="{split+13:.1f}" y="21">폭우 150구간</text>']
    for level in (0, 50, 100, 150, 200):
        parts.append(f'<path d="M52 {y(level)}H772" stroke="#ccd6e1"/>'
                     f'<text x="44" y="{y(level)+5}" text-anchor="end">{level}초</text>')
    for i, label, anchor in ((0, "8/6 22:20", "start"), (143, "8/7 22:10", "middle"), (293, "8/8 23:10", "end")):
        parts.append(f'<text x="{x(i):.1f}" y="233" text-anchor="{anchor}">{label}</text>')
    parts.append(f'</g><polyline points="{pts}" fill="none" stroke="#12619a" stroke-width="2.4"/>'
                 f'<polyline points="{work}" fill="none" stroke="#b24915" stroke-width="2.4"/>'
                 f'<circle cx="{x(idx):.1f}" cy="{y(peak):.1f}" r="4.5" stroke="#fff" stroke-width="1" fill="#12619a"/>'
                 f'<text x="772" y="21" font-weight="700" font-size="16" text-anchor="end" fill="#12619a">'
                 f'최장 {peak:.3f}초 ({t[5:10].replace("-", "/")} {t[11:16]})</text></svg>')
    return "".join(parts)


def area_table(headings, rows):
    head = "".join(f'<th scope="col">{label}</th>' for label in headings)
    body = []
    for name, *cells in rows:
        values = "".join(f"<td>{value}</td>" for value in cells)
        body.append(f'<tr><th scope="row">{escape(name)}</th>{values}</tr>')
    return ('<div class="scroll"><table class="primary"><thead><tr>' + head
            + '</tr></thead><tbody>' + ''.join(body) + '</tbody></table></div>')


def analysis_table():
    study = runpy.run_path(str(ROOT / "scripts/check-study.py"))
    rows = study["compare"](study["CONTROL"], load(root / "review-wsl-map.json")["reference"]["matching_events"])
    body = []
    for key, label in zip(study["ARMS"], study["LABELS"], strict=True):
        group = [r for r in rows if r["method"] == key]
        updates = [r["update_ms"] for r in group]
        state = group[0]["retained_bytes"]
        total = mean(r["sum_ms"] for r in group)
        body.append(f'<tr><th scope="row">{label}</th><td>{mean(updates):.3f} ± {stdev(updates):.3f}</td>'
                    f'<td>{total:.3f}</td><td>{state:,}</td></tr>')
    return "\n".join(body)


grid = list(csv.DictReader((root / "grid-intervals.csv").read_text(encoding="utf-8").splitlines()))
dry = [(a, b) for a, b in zip(grid, grid[1:]) if a["window"] == b["window"] and a["dry"] == b["dry"] == "1"]
print("dry pairs, changed domain, changed Seoul, infiltration", len(dry),
      *(sum(a[k] != b[k] for a, b in dry) for k in ("area_m2", "city_m2")),
      sum(float(b["infiltration_m3"]) > 0 for a, b in dry))
depth = load(root / "final-workplan-depth.json")["windows"]
for window, models in depth.items():
    runs = [r for r in grid if r["window"] == window]
    assert [int(r["seq"]) for r in runs] == list(range(models["reference"]["spinup_intervals"] + models["reference"]["event_intervals"]))
    for label, field in (("reference", "ref"), ("simple", "simple"), ("mixed", "mixed")):
        t = sum(float(r[field + "_s"]) for r in runs)
        assert math.isclose(t, models[label]["interval_s"]["engine_s"]["sum"])
        if label == "reference":
            baseline = t
            continue
        js = [int(r[field + "_intersection"]) / int(r[field + "_union"]) for r in runs if r[field + "_union"]]
        assert math.isclose(mean(js), models[label]["frame_comparison"]["jaccard_5cm"]["mean"])
        print(window, label, round(t, 1), round(100 * (1 - t / baseline), 2), round(mean(js), 4))

wet = load(root / "wet-pixels.json")[0]["mean_ms"]
print(f"침수 후보 판정 {wet['dense']:.2f}ms → {wet['filtered']:.2f}ms")

areas = lines(root / "review-area-intervals.ndjson")
if args.brief:
    brief = args.brief
    changes = runpy.run_path(str(ROOT / "scripts/check-area-results.py"))
    if list(changes["extract"](brief, 10000)) != areas:
        raise ValueError("Area records differ from the Replay")
    frames = {f["time"]: f for f in lines(brief / "analysis.ndjson")}
    codes = [r["code"] for r in load(brief / "analysis-regions.json")["regions"]]
    live = lines(root / "solar-linked-live.ndjson")
    decisions = [event for event in live if event["kind"] == "agent"]
    assert len(decisions) == 3 and len(frames) == 294
    assert all(len(d["requests"]) == 2 and d["protocol"] == "linked-v1" for d in decisions)
    for decision in decisions:
        row = decision["row"]
        i = codes.index(row["key"])
        values = frames[decision["time"]]["regions"]
        for k in ("new_m2", "change_m2", "receded_m2"):
            assert values[k][i] == row[k]
        assert row["name"] in decision["requests"][0]["returned"]
        if decision["basis"]["kind"] == "local":
            city = frames[decision["time"]]["city"]
            assert decision["basis"]["city_m2"] == city["new_m2"] - city["receded_m2"]
            assert decision["basis"]["change_m2"] == values["change_m2"][i]
        print(decision["time"], row["name"], len(decision["requests"]), row["new_m2"])
# Public exhibits use the distributed aggregates, without screenshots or model rasters.
by_time = {r["time"]: r["new_receded_m2"] for r in areas}
fresh, out = by_time["2022-08-08T21:30:00+09:00"]["1168058000"]
embed("screen", area_table(("강남구 삼성1동", "10분간 면적"), [
    ("새로 잠긴 곳", f"{fresh:,.2f}m²"), ("물이 빠진 곳", f"{out:,.2f}m²"),
    ("침수 면적 순변화", f"{fresh - out:+,.0f}m²")]))
snapshot = by_time["2022-08-08T18:00:00+09:00"]
hits = sum(fresh >= 20000 for fresh, out in snapshot.values())
net = sum(fresh - out >= 20000 for fresh, out in snapshot.values())
embed("counts", area_table(("8월 8일 18시", "2만m² 이상인 동"), [
    ("신규 침수 면적", f"{hits}개"), ("침수 면적 순증가", f"{net}개")]))
local = next(r for r in lines(root / "solar-linked-live.ndjson")
             if r["kind"] == "agent" and r["time"] == "2022-08-08T13:50:00+09:00")
basis = local["basis"]
embed("solarView", area_table(("8월 8일 13시 50분", "10분간 침수 면적 순변화"), [
    ("서울 전체", f'{basis["city_m2"]:+,.1f}m²'.replace("-", "−")),
    (local["row"]["name"], f'{basis["change_m2"]:+,.0f}m²')]))
embed("timing", publication_chart(lines(root / "stream-dashboard-wsl-revised.ndjson")))
embed("bench", analysis_table())
mode = "w" if args.output.resolve() == report.resolve() else "x"
with args.output.open(mode, encoding="utf-8", newline="\n") as dest:
    dest.write(html)
