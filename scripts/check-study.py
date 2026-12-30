"""Recalculate the main AntiFlood tables offline, using only Python 3.11+ and the archived measurements."""
import argparse
from bisect import bisect_right
import csv
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import runpy
from statistics import fmean, median, stdev

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs/results/sfincs-v2"
CONTROL = DATA / "crossed-analysis.json"
ARMS = ("reread_table", "cached_table", "four", "table_single", "single")
LABELS = ("직전 파일 재조회 + 요약표 4회", "직전 셀 보관 + 요약표 4회", "직전 셀 보관 + 증분 4회",
          "직전 셀 보관 + 요약표 1회", "직전 셀 보관 + 증분 1회")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(name):
    return json.loads((DATA / name).read_bytes())


def publication(version, start):
    stem = "stream-dashboard-wsl-" + version
    record = read(stem + ".json")
    raw = (DATA / (stem + ".ndjson")).read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(raw).hexdigest() == record["provenance"]["raw_sha256"], stem + " checksum")
    frames = list(map(json.loads, raw.splitlines()))
    require(len(frames) == 294 and not any(record["input_checks"].values()), stem + " inputs")
    stamps = ("sent_at", "received_at", "queued_at", "dequeued_at", "compute_started_at", "computed_at", "published_at")
    for i, row in enumerate(frames):
        times = [row[k] for k in stamps]
        require(row["seq"] == i and datetime.fromisoformat(row["interval_start"]) == start + i * timedelta(minutes=10)
                and datetime.fromisoformat(row["interval_end"]) == start + (i + 1) * timedelta(minutes=10)
                and all(map(math.isfinite, times)) and times == sorted(times), f"{stem} interval {i}")
        if i:
            prior = frames[i - 1]
            require(all(prior[k] <= row[k] for k in stamps) and prior["published_at"] <= row["dequeued_at"],
                    f"{stem} consumer order {i}")
    delay = [r["published_at"] - r["sent_at"] for r in frames]
    service = [r["published_at"] - r["dequeued_at"] for r in frames]
    process = service[144:]
    require(round(max(delay), 3) == record["per_interval_s"]["sent_to_published"]["max"]
            and round(fmean(process), 3) == record["phases"]["event"]["dequeued_to_published_s"]["mean"],
            stem + " times")
    wall = frames[-1]["published_at"] - frames[0]["sent_at"]
    peak_rss = max(r["parent_rss_mb"] for r in frames)
    require(round(wall, 1) == record["wall_s"]["stream_total"] and peak_rss == record["peak_parent_rss_mb"],
            stem + " elapsed and peak RSS")
    print(f"{version}: 49시간치 첫 송신 기록부터 마지막 게시까지 {wall:,.3f}초, "
          f"재생 배율 {len(frames)*600/wall:.1f}배, 계산 프로세스 최대 RSS {peak_rss:,.1f} MiB")
    print(f"{version}: {sum(t <= 600 for t in delay)}/294 기한 내 게시, 송신부터 최대 {max(delay):.3f}초, "
          f"폭우 150구간 인출부터 평균 {fmean(process):.3f}초")
    # Keep the components of ONE interval together. Component maxima need not coincide.
    peak = frames[delay.index(max(delay))]
    sent, received, queued, taken, published = (peak[k] for k in (*stamps[:4], "published_at"))
    published_at = [r["published_at"] for r in frames]
    outstanding = max(i + 1 - bisect_right(published_at, r["sent_at"]) for i, r in enumerate(frames))
    queue = max(r["queue_length_after_put"] for r in frames)
    require(queue == record["queue_length_max"] and outstanding >= queue, stem + " queue")
    print(f"  {peak['interval_end']} 송신 기록→수신 {received-sent:.3f}, 수신→큐 삽입 {queued-received:.3f}, "
          f"큐 대기 {taken-queued:.3f} (인출 전 {taken-sent:.3f}), 인출→게시 {published-taken:.3f}초. "
          f"송신 기록 후 미게시 최대 {outstanding}구간, 삽입 직후 큐 최대 {queue}구간")
    print(f"  폭우 중 인출→게시 시간에서 엔진 비중 {sum(r['engine_s'] for r in frames[144:])/sum(process):.1%}")
    for case in record["simulated_fifo"]:
        period = case["period_s"]
        # Independent fixed-cadence check using absolute completion times, including spin-up.
        finish = 0
        delays = []
        for i, duration in enumerate(service):
            arrival = i * period
            finish = max(finish, arrival) + duration
            delays.append(finish - arrival)
        missed = sum(d > period for d in delays)
        require(missed == case["missed"] and round(max(delays), 3) == case["arrival_to_publish_s"]["max"]
                and round(delays[-1], 3) == case["last_delay_s"], f"{stem} {period}s FIFO")
        print(f"  {period:g}초 주기 가정: 처리만으로 초과 {sum(d > period for d in service)}, "
              f"대기를 합쳐 초과 {missed}, 최대 지연 {max(delays):.3f}초")
    return [r["interval_end"] for r in frames[144:]]


def change_counts(times):
    changes = runpy.run_path(str(ROOT / "scripts/check-area-results.py"))
    areas = list(map(json.loads, changes["RECORDS"].read_bytes().splitlines()))
    maps = read("review-wsl-map.json")
    checks = maps["intervals_checked"]
    for rows in (areas, checks):
        require([r["time"] for r in rows] == times, "Map and summary times must agree")
    old = sum(r["old_extra"] + r["old_missing"] for r in checks)
    new = sum(r["new_differences"] for r in checks)
    require(maps["live_png_pairs_checked"] == len(times) and old == 242423 and new == 0, "Map totals")
    print(f"지도와 동별 판정이 다른 셀과 시각의 쌍: {old:,}건에서 {new}건")
    reversal = next(r for r in maps["reversals"] if r["time"] == "2022-08-08T21:10:00+09:00")
    print(f"21:10 면적 변화: 서울 {reversal['city_change_m2']:+,.0f}m², "
          f"외곽 포함 {reversal['domain_change_m2']:+,.0f}m²")
    summary = read("review-area.json")
    for expected in summary["sensitivity"]:
        threshold = expected["threshold_m2"]
        result = changes["compare"](areas, threshold, summary["rearm_intervals"])
        require(result == expected, f"Threshold {threshold}")
        alarms = result["alarms"]
        print(f"{threshold:,.0f}m²: {result['hits']:,}건 중 순증가 기준 누락 {result['missed_hits']}건, "
              f"신규 면적에만 해당한 알림 {alarms['pixel_only']}건, 순증가에만 해당한 알림 {alarms['net_only']}건")
        if threshold == 20000:
            first = result["first_signals"]
            print(f"첫 알림: {first['dongs']}개 동 중 같은 시각 {first['delay_minutes']['0']}곳, "
                  f"30분 지연 {first['delay_minutes']['30']}곳, 미발생 {len(first['never_in_net'])}곳")
    samsung = next(r for r in areas if r["time"] == "2022-08-08T21:30:00+09:00")
    fresh, out = samsung["new_receded_m2"]["1168058000"]
    require((fresh, out, fresh - out) == (21018.75, 20618.75, 400), "Samsung 1-dong change map")
    print(f"강남구 삼성1동 21:30 신규 {fresh:,.2f}m², 물 빠짐 {out:,.2f}m², 순변화 {fresh-out:+,.0f}m²")
    return maps["reference"]["matching_events"], areas


def spatial():
    """Read the model summaries. A new SFINCS simulation requires the separate frozen inputs."""
    grids = read("review-grid-depth.json")["windows"]["extreme"]
    selection = read("review-grid-selection.json")["models"]
    print(f"균일 격자의 엔진 시간 합계: {grids['reference']['interval_s']['engine_s']['sum']:,.1f}초")
    for key, label in (("balanced", "고도 차이"), ("mixed", "다섯 특성")):
        result = grids[key]
        require(selection[key]["merged_parents"] == 6071
                and result["footprint_pixel_intervals"]["merged_seoul_cells"] == 4956, "Unequal merge counts")
        alerts = result["new_flooding"]["alarms"]
        print(f"{label}: {result['interval_s']['engine_s']['sum']:,.1f}초, "
              f"평균 Jaccard {result['frame_comparison']['jaccard_5cm']['mean']:.3f}, "
              f"다른 알림 {alerts['only_reference'] + alerts['only_model']}건")
    footprint = read("review-footprints.json")["recorded"]["by_end"]
    modeled = footprint["equivalent_5cm"]
    require(footprint["lowest_ground"]["modeled"] == footprint["lowest_given_dong_counts"]["modeled"]
            == modeled["modeled"], "Unequal footprint sizes")
    matched = modeled["overlap"]
    print(f"흔적과 겹친 {matched:,}셀은 흔적 {footprint['observed']:,}셀의 {matched/footprint['observed']:.1%}, "
          f"모의 {modeled['modeled']:,}셀의 {matched/modeled['modeled']:.2%}")


def contrast(areas):
    """Rebuild the two one-slot rules from areas, independently of the archived tool calls."""
    boundary = ROOT / "Dataset/processed/seoul_admin_regions_20220701.geojson"
    regions = (f["properties"] for f in json.loads(boundary.read_bytes())["features"])
    names = {r["code"]: r["district_name"] + " " + r["name"] for r in regions if r["level"] == "dong"}
    logs = list(map(json.loads, (DATA / "solar-contrast.ndjson").read_bytes().splitlines()))
    frames = [r for r in areas if any(20000 <= a <= b for a, b in r["new_receded_m2"].values())]
    require(len(names) == 426 and len(frames) == len(logs) == 11, "Incomplete Solar comparison")
    pairs = offered = selected = same = requests = first = visible = 0
    largest_sum = hidden_sum = 0
    elapsed = []
    for frame, log in zip(frames, logs, strict=True):
        time, values, decision = frame["time"], frame["new_receded_m2"], log["decision"]
        require(time == log["time"] == decision["time"] and log["anchor"] in names, time + " snapshot")
        candidates = sorted((key for key in values if key != log["anchor"]), key=lambda k: -values[k][0])
        hidden = [key for key in candidates if 20000 <= values[key][0] <= values[key][1]]
        largest = candidates[0]
        require([names[k] for k in hidden] == log["eligible"] and names[largest] == log["largest_new"]
                and names[hidden[0]] == log["contrast_first"], time + " one-slot rules")
        row, calls = decision["row"], decision["requests"]
        require(decision["plan"]["minutes"] == 10 and decision["plan"]["metric"] == "new"
                and row["key"] in candidates and names[row["key"]] == row["name"]
                and values[row["key"]] == [row["new_m2"], row["receded_m2"]], time + " selected area")
        supplied = {name for req in calls if req.get("query", {}).get("metric") == "new"
                    and req["query"]["minutes"] == 10 for name in req["returned"]}
        visible += sum(names[k] in supplied for k in hidden)
        seen = any(names[k] in supplied for k in hidden)
        first += (calls[-1]["action"] in ("report:1", "watch:1") and row["name"] == calls[0]["returned"][0])
        require(seen == log["offered"] and (row["key"] in hidden) == log["selected_new"], time + " coverage")
        pairs += len(hidden)
        offered += seen
        selected += row["key"] in hidden
        same += row["key"] == largest
        largest_sum += values[largest][0]
        hidden_sum += values[hidden[0]][0]
        requests += len(calls)
        elapsed.append(decision["elapsed_s"])
    print(f"순변화 0 이하 {pairs}건 중 10분 신규 후보 {visible}건. 기존 Solar {len(logs)}시점 중 "
          f"후보 노출 {offered}, 선택 {selected}, 첫 후보 선택 {first}, 신규 최대와 동일 {same}. 조건 우선 {len(frames)}시점")
    print(f"선택한 신규 면적 합계: 신규 최대 {largest_sum:,.2f}m², 조건 우선 {hidden_sum:,.2f}m². "
          f"Solar {requests}회 요청, 시점당 중앙값 {median(elapsed):.3f}초")
    linked_contrast(logs, frames, names)


def linked_contrast(original, frames, names):
    def records(suffix):
        raw = (DATA / f"solar-linked{suffix}.ndjson").read_bytes()
        return list(map(json.loads, raw.splitlines()))

    paired, repeats, live = records(""), records("-repeat"), records("-live")
    extra = {r["time"]: r for r in repeats}
    changed = matched_region = matched_reason = shown = 0
    times, totals, hits = [], [0, 0], [0, 0]
    for old, frame, log in zip(original, frames, paired, strict=True):
        time, values = frame["time"], frame["new_receded_m2"]
        require(all(old[k] == log[k] for k in ("time", "anchor", "eligible", "largest_new", "contrast_first")),
                time + " different samples")
        forward, reverse = log["decision"], log["reversed"]
        query = forward["requests"][0]
        require(query["query"] == old["decision"]["requests"][0]["query"]
                and sorted(old["decision"]["requests"][0]["returned"]) == query["returned"], time + " candidates")
        times.append(forward["elapsed_s"])
        for i, result in enumerate((forward, reverse)):
            row, basis = result["row"], result["basis"]
            choice = result["requests"][-1]["choice"]
            slot = query["returned"].index(row["name"])
            require(result["time"] == time and result["plan"] == query["query"]
                    and basis["kind"] in query["bases"][slot] and choice == basis["kind"] + ":" + row["name"]
                    and names[row["key"]] == row["name"] and row["key"] != log["anchor"]
                    and values[row["key"]] == [row["new_m2"], row["receded_m2"]], time + " choice")
            hits[i] += row["new_m2"] <= row["receded_m2"]
            totals[i] += row["new_m2"]
            if i == 0:
                shown += basis["kind"] == "offset"
        if forward["requests"][-1]["choice"] != reverse["requests"][-1]["choice"]:
            changed += 1
            again = extra.pop(time)
            require(again["requests"][0]["input_sha256"] == forward["requests"][-1]["input_sha256"], time + " repeat")
            matched_region += again["row"]["key"] == forward["row"]["key"]
            matched_reason += again["requests"][0]["choice"] == forward["requests"][-1]["choice"]
    samples = [r for r in live if r["kind"] == "agent"]
    calls = [step for r in [*(p[k] for p in paired for k in ("decision", "reversed")), *repeats, *samples]
             for step in r["requests"]]
    require(not extra and len(samples) == 3 and len(calls) == 42, "Solar experiment counts")
    print(f"근거를 연결한 Solar: 이름순 {hits[0]}시점(상쇄 근거 {shown}), 역순 {hits[1]}시점. "
          f"선택한 신규 면적 합 {totals[0]:,.2f} / {totals[1]:,.2f}m², 이름순 중앙값 {median(times):.3f}초")
    print(f"선택이 달라진 {changed}시점만 이름순으로 다시 요청: 지역 일치 {matched_region}, 근거까지 일치 {matched_reason}. "
          f"별도 재생 3시점 포함 총 {len(calls)}회. 입력 {sum(r['input'] for r in calls):,}, 출력 {sum(r['output'] for r in calls):,}토큰")


def compare(path, matches):
    trials = json.loads(path.read_bytes())["trials"]
    require(len(trials) == 3, "Three complete trials required")
    fields = read("review-controls.json")["fields_compared"]
    rows = []
    for n, trial in enumerate(trials, 1):
        require((trial["intervals"], trial["event_intervals"], trial["cells"], trial["regions"]) ==
                (294, 150, 637101, 426), "Expected the complete Extreme run")
        require(trial["fields_compared"] == fields and trial["verified_events"] == matches == 1286,
                "Query or event mismatch")
        samples = trial["interval_ms"]
        means = {}
        for key, values in samples.items():
            require(len(values) == 294 and all(math.isfinite(t) and t >= 0 for t in values), "Invalid timings")
            means[key] = fmean(values[144:])
            require(math.isclose(means[key], trial["event_ms"][key]["mean"]), f"Mean for {key}")
        for arm in ARMS:
            require(0 <= trial["max_abs_difference"][arm] <= 1e-6, f"Mismatch in {arm}")
            state = trial["state_bytes"][arm]
            require(state == trials[0]["state_bytes"][arm], "Array size changed across trials")
            current, stats, update = means["read_current"], means["stats"], means[arm]
            extra = means["reread_previous"] if arm == "reread_table" else 0.0
            rows.append(dict(trial=n, method=arm, frames=150, current_ms=current, previous_ms=extra,
                             stats_ms=stats, update_ms=update, sum_ms=current + extra + stats + update,
                             retained_bytes=state, matched_events=matches))
    print("폭우 150구간의 회차별 평균 세 개로 계산한 시간입니다. 단위는 ms입니다.")
    for arm, label in zip(ARMS, LABELS, strict=True):
        group = [r for r in rows if r["method"] == arm]
        updates = [r["update_ms"] for r in group]
        print(f"{label}: 갱신 {fmean(updates):.3f} (표준편차 {stdev(updates):.3f}), "
              f"단계 합 {fmean(r['sum_ms'] for r in group):.3f}, 보관 {group[0]['retained_bytes']:,}바이트")
    state = trials[0]["state_bytes"]
    cached = fmean(r["previous_ms"] for r in rows if r["method"] == "reread_table")
    savings = fmean(t["event_ms"]["four"]["mean"] - t["event_ms"]["single"]["mean"] for t in trials)
    print(f"직전 재조회 비용 {cached:.3f}ms, 증분 집계의 보관 배열 절감 {1-state['single']/state['table_single']:.1%}, "
          f"교집합만 합산할 때 증분 갱신 시간 차이 {savings:.3f}ms")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controls", default=CONTROL, type=Path, help="JSON produced with --crossed")
    parser.add_argument("--csv", type=Path, help="export per-trial means to a new file")
    args = parser.parse_args()
    paired = read("review-wsl-pair.json")
    require(paired["identical_input_budget_physics_analysis_and_rain_map"], "Different model inputs or outputs")
    start = datetime.fromisoformat(paired["settings"]["tref"])
    times = publication("frozen", start)
    require(times == publication("revised", start), "Different time windows")
    matches, areas = change_counts(times)
    spatial()
    contrast(areas)
    rows = compare(args.controls, matches)
    if args.csv:
        with args.csv.open("x", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()} for row in rows)


if __name__ == "__main__":
    main()
