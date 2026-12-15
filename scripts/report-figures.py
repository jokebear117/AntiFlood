"""Recalculate report exhibits from the archived records and two-file briefing Replay."""
import base64
import csv
import json
import math
from pathlib import Path
import re
from statistics import mean
import sys

root = Path("docs/results/sfincs-v2")
brief = Path(sys.argv[1])
html = Path("docs/REPORT.html").read_text(encoding="utf-8")


def load(path):
    return json.loads(path.read_bytes())


def lines(path):
    return list(map(json.loads, path.read_bytes().splitlines()))


def embed(key, content):
    global html
    pattern = f"<!--{key}-->.*?<!--/{key}-->"
    assert len(re.findall(pattern, html, re.S)) == 1
    html = re.sub(pattern, f"<!--{key}-->{content}<!--/{key}-->", html, flags=re.S)


def plot(series, limit, unit, labels):
    svg = '<svg viewBox="0 0 680 203" role="img">'
    for y in range(5):
        v = limit * y / 4
        svg += f'<path d="M51 {165-32*y}h600" stroke="#d6dee3"/><text x="44" y="{170-32*y}" text-anchor="end">{v:g}</text>'
    for index, text in labels:
        x = 51 + 600 * index / (len(series[0][1]) - 1)
        svg += f'<text x="{x:.1f}" y="188" text-anchor="middle">{text}</text>'
    svg += f'<text x="10" y="17">{unit}</text>'
    for n, (name, values) in enumerate(series):
        color = ("#086382", "#b04a27")[n]
        points = " ".join(f"{51+600*i/(len(values)-1):.1f},{165-128*v/limit:.2f}" for i, v in enumerate(values))
        svg += f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1.9"/>'
        svg += f'<text x="{240+200*n}" y="17" fill="{color}">━ {name}</text>'
    return svg + "</svg>"


grid = list(csv.DictReader((root / "grid-intervals.csv").read_text().splitlines()))
dry = [(a, b) for a, b in zip(grid, grid[1:]) if a["window"] == b["window"] and a["dry"] == b["dry"] == "1"]
print("dry pairs, changed domain, changed Seoul, infiltration", len(dry),
      *(sum(a[k] != b[k] for a, b in dry) for k in ("area_m2", "city_m2")),
      sum(float(b["infiltration_m3"]) > 0 for a, b in dry))
depth = load(root / "final-workplan-depth.json")["windows"]
for window, models in depth.items():
    runs = [r for r in grid if r["window"] == window]
    assert [int(r["seq"]) for r in runs] == list(range(models["reference"]["spinup_intervals"] + models["reference"]["event_intervals"]))
    series = []
    for label, field in (("reference", "ref"), ("simple", "simple"), ("mixed", "mixed")):
        t = sum(float(r[field + "_s"]) for r in runs)
        assert math.isclose(t, models[label]["interval_s"]["engine_s"]["sum"])
        if label == "reference":
            baseline = t
            continue
        js = [int(r[field + "_intersection"]) / int(r[field + "_union"]) for r in runs if r[field + "_union"]]
        assert math.isclose(mean(js), models[label]["frame_comparison"]["jaccard_5cm"]["mean"])
        print(window, label, round(t, 1), round(100 * (1 - t / baseline), 2), round(mean(js), 4))
        series.append(("단순 병합" if label == "simple" else "BFR 응용", js))
    if window == "extreme":
        embed("grid", plot(series, 1, "Jaccard", [(0,"1"), (49,"50"), (99,"100"), (149,"150")]))

timings = lines(root / "stream-dashboard-eval-extreme-reference.ndjson")
service = [r["published_at"] - r["dequeued_at"] for r in timings]
embed("timing", plot([("큐 인출 후 게시", service)], 12, "초", [(0,"1"), (71,"72"), (143,"144"), (215,"216"), (293,"294")]))
a = load(root / "final-workplan-analysis.json")
table, inc = a["baseline_b"], a["optimized"]
wet = load(root / "wet-pixels.json")[0]["mean_ms"]
short = lines(root / "stream-short-pairs.ndjson")
for name, old, new in [
    ("state", table["table_bytes_at_end"], inc["state_bytes"]),
    ("reads", table["frames_read"], inc["frames_read"]),
    ("pixels", wet["dense"], wet["filtered"]),
    ("service", *(mean(r["published_at"]-r["dequeued_at"] for r in short if r["run"].startswith(k)) for k in ("base", "current"))),
]:
    print(name, old, new, round(100*(1-new/old), 1))

cases = load(root / "solar-comparison.json")["cases"]
# The two methods shared a single identical request at 15:20.
shared = cases["2022-08-08T15:20:00+09:00"]
shared["direct"] = shared["agent"]
for key in ("direct", "agent", "program"):
    calls = [call for c in cases.values() for call in c[key].get("http", [])]
    print(key, len(calls), sum(call["usage"]["prompt_tokens"] for call in calls),
          sum(c[key]["elapsed_ms"] for c in cases.values()))

frames = {f["time"]: f for f in lines(brief / "analysis.ndjson")}
codes = [r["code"] for r in load(brief / "analysis-regions.json")["regions"]]
live = lines(root / "solar-live.ndjson")
decisions = [event for event in live if event["kind"] == "agent"]
assert len(decisions) == 3 and len(frames) == 294
assert all(len(d["requests"]) == 3 for d in decisions)
for decision in decisions:
    row = decision["row"]
    i = codes.index(row["key"])
    values = frames[decision["time"]]["regions"]
    for k in ("new_m2", "change_m2", "receded_m2"):
        assert values[k][i] == row[k]
    assert row["name"] in decision["requests"][0]["returned"]
    print(decision["time"], row["name"], len(decision["requests"]), row["new_m2"])

snapshot = frames["2022-08-08T18:00:00+09:00"]["regions"]
summary = '<table><tr><th>집계 기준</th><th>기준을 충족한 행정동 수</th></tr>'
for field, label in [("new_m2", "신규 침수 면적"), ("change_m2", "침수 면적 순증가")]:
    count = sum(area >= 20000 for area in snapshot[field])
    summary += f"<tr><td>{label}</td><td>{count}</td></tr>"
embed("map", summary + "</table>")
for key, name, mime in [("screen","dashboard.jpg","jpeg"), ("system","architecture.png","png")]:
    data = base64.b64encode((Path("docs/figures") / name).read_bytes()).decode()
    alt = "8월 8일 13시 10분 Replay의 내곡동 Solar 알림" if key == "screen" else key
    embed(key, f'<img alt="{alt}" src="data:image/{mime};base64,{data}">')
Path(sys.argv[2]).write_text(html, encoding="utf-8", newline="\n")
