// Presentation only. All readings come from the time-bounded briefing response.
import {areaParts} from "./flood-change.js?v=atlas2";

const format = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
const area = value => areaParts(value).join("\u00a0");
const depth = value => format.format(Math.round(value * 1000) / 10) + "\u00a0cm";
const rain = value => "시간당 " + format.format(value) + "mm";
const regionName = region => [region.district, region.name].filter(Boolean).join(" ").replaceAll("·", ",");
const movement = delta => delta === 0 ? "변하지 않았습니다" : area(delta) + (delta > 0 ? " 늘었습니다" : " 줄었습니다");
const tenMinutes = 600000;

function localNotice(record, previous) {
  const {region, time, values: v, insight_type: insight, types, example} = record;
  const delta = v.change_10min_m2 ?? v.change_m2;
  const now = v.mean_depth_m;
  const before = previous?.mean_depth_m;
  const hasDepth = now != null && before > 0 && now > 0 && depth(before) !== depth(now);
  const rising = hasDepth ? now > before : insight === "deepening" || insight === "depth_rising_as_extent_contracts";
  const fallingRain = previous && v.rain_mm_h < previous.rain_mm_h;
  const onset = types.has("new_flooding") || insight === "new_flooding";
  const cleared = types.has("cleared") || insight === "flooding_cleared";

  let title = "침수 지속";
  if (cleared) title = "침수 면적 감소";
  else if (onset) title = "총 침수 면적 기준 도달";
  else if (delta > 0) title = types.has("regrowth") || insight === "regrowth" ? "침수 재확대" : "침수 확대";
  else if (rising) title = hasDepth ? "평균 수심 상승" : "평균 수심 상승 추세";
  else if (delta < 0 && insight !== "persistent_flooding") title = "침수 면적 감소";

  let body = "10분간 침수 면적이 " + movement(delta) + ".";
  if (example?.new_m2 > 0 && example.kind === "largest_new_area" && !(fallingRain && rising && delta > 0)) {
    body = "10분 사이 " + area(example.new_m2) + "가 새로 잠겼습니다. 이 동의 침수 면적은 " + movement(delta) + ".";
    if (delta <= 0) title = "새로 잠긴 구역 발생";
  } else if (hasDepth) {
    const trend = depth(before) + "에서 " + depth(now) + "로 " + (rising ? "올랐습니다." : "낮아졌습니다.");
    body = (fallingRain && rising ? "비가 약해졌지만 평균 수심은 " : "평균 수심이 ") + trend
      + " 10분간 침수 면적" + (rising && delta > 0 ? "도 " : "은 ") + movement(delta) + ".";
  } else if ((cleared || onset) && v.flooded_m2 != null) {
    body += " 현재 물에 잠긴 면적은 " + area(v.flooded_m2) + "입니다.";
  } else if (now > 0) {
    const intro = fallingRain && delta > 0 ? "비가 약해졌지만 10분간 침수 면적은 " + movement(delta) + "." : body;
    body = intro + " 현재 평균 수심은 " + depth(now) + "입니다.";
  }
  return {key: region.code, time, title: regionName(region) + " " + title, body: body.replace(". ", ".\n")};
}

const groupTitles = {
  new_flooding: "총 침수 면적 기준 도달", flood_growth: "침수 확대 추세", deepening: "평균 수심 상승 추세",
  growth_after_rain_decline: "강우 약화 후 침수 확대", regrowth: "침수 재확대",
  receding: "침수 감소 추세", cleared: "침수 해소 기준 도달",
};

function cityNotice(current) {
  const {overview, aggregate, time} = current;
  const change = overview.change_m2;
  const groups = aggregate?.by_type ?? [];
  const onsets = groups.find(item => item.type === "new_flooding");
  const city = {key: "city", time};
  if (change != null) {
    const title = overview.title.replace("서울 면적", "서울 침수 면적");
    let body = "지난 10분간 서울의 침수 면적은 " + movement(change) + ".";
    if (onsets?.new) body += " " + onsets.new + "개 동이 총 침수 면적 기준에 도달했습니다.";
    return {...city, title, body};
  }
  // Older Replays lack a verified city delta. Keep the aggregate's geographic scope explicit.
  const group = overview.insight_type === "widespread_new_flooding" ? onsets
    : groups.filter(g => g.new > 1 && groupTitles[g.type]).sort((a, b) => b.new - a.new)[0];
  if (!group) return null;
  const districts = group.top_districts.slice(0, 2).join(", ");
  const where = districts + (group.districts > 2 ? " 등 " + group.districts + "개 구" : "");
  // The detector's smoothed trend may differ from the latest ten-minute net change.
  if (group.type === "growth_after_rain_decline" && group.area_change_m2 < 0) {
    return {...city, title: "강우 약화 후 침수 면적 감소",
      body: where + "에서 침수가 늘던 " + group.new + "개 동의 침수 면적이 최근 10분간 총 " + movement(group.area_change_m2) + "."};
  }
  const title = group.new + "개 동에서 " + groupTitles[group.type];
  let body = where + "에 있는 이들 동의 침수 면적은 10분간 총 " + movement(group.area_change_m2) + ".";
  if (group.type === "new_flooding") body = "동별 총 침수 면적이 2만㎡ 이상이 된 곳입니다. " + body;
  return {...city, title, body};
}

function outlookNotice(outlook, until) {
  if (!outlook || outlook.expired || Date.parse(outlook.valid_until) <= until) return null;
  const minutes = outlook.horizon_min ?? 30;
  const condition = {
    none: "비가 오지 않으면", hold: "강우 강도가 " + rain(outlook.rain_mm_h) + "로 유지되면",
    ease: outlook.rain_mm_h === 0 ? "비가 그치면" : "비가 " + rain(outlook.rain_mm_h) + "까지 약해지면",
    rise: "비가 " + rain(outlook.rain_mm_h) + "까지 강해지면",
  }[outlook.scenario];
  const effect = {increase: "늘어날", ease: "줄어들", hold: "비슷한 수준을 유지할"}[outlook.direction];
  const body = effect && condition
    ? condition + " 서울의 침수 면적이 " + effect + " 수 있습니다."
    : "현재 강우와 침수 추세로는 서울의 침수 면적이 늘어날지 줄어들지 판단하기 어렵습니다.";
  return {key: "outlook", title: minutes + "분 뒤 조건부 추세", time: outlook.time, body};
}

function finding({row, plan, intent, basis}, time) {
  const delta = row.change_m2;
  const period = plan.minutes + "분";
  const deeper = row.start_depth_m > 0 && depth(row.depth_m) !== depth(row.start_depth_m);
  const rainDown = row.previous_mm > row.rain_mm && format.format(row.rain_mm) !== format.format(row.previous_mm);
  let what = delta > 0 ? "침수 확대" : delta < 0 ? "침수 면적 감소" : "침수 면적 유지";
  let body = period + "간 침수 면적이 " + movement(delta) + ".";
  let minutes = plan.minutes;
  if (basis?.kind === "turn") {
    minutes = basis.minutes;
    what = "기간별 침수 추세";
    body = minutes + "분간 침수 면적은 " + movement(basis.long_m2)
      + ".\n최근 10분만 보면 " + movement(basis.change_m2) + ".";
  } else if (basis?.kind === "local") {
    minutes = 10;
    what = "침수 확대";
    body = "10분간 서울의 침수 면적은 " + movement(basis.city_m2)
      + ".\n이 동에서는 " + movement(basis.change_m2) + ".";
  } else if (basis?.kind === "easing") {
    minutes = 10;
    what = "강우 약화 중 침수 확대";
    body = "10분 강우량은 " + format.format(basis.previous_mm) + "mm에서 " + format.format(basis.rain_mm)
      + "mm로 줄었습니다.\n같은 시간 침수 면적은 " + movement(basis.change_m2) + ".";
  } else if (basis?.kind === "deeper") {
    minutes = 10;
    what = "평균 수심 상승";
    body = "10분간 침수 면적은 " + movement(basis.change_m2) + ".\n평균 수심은 "
      + depth(basis.start_depth_m) + "에서 " + depth(basis.depth_m) + "로 올랐습니다.";
  } else if (basis?.kind === "offset" || (plan.metric === "new" && delta <= 0)) {
    minutes = 10;
    what = "신규 침수";
    const local = basis?.kind === "offset" ? basis : row;
    body = "10분간 " + area(local.new_m2) + "가 새로 잠기고 " + area(local.receded_m2)
      + "에서 물이 빠졌습니다.\n이 동의 침수 면적은 " + movement(local.change_m2) + ".";
  } else if (plan.metric === "persistent") {
    what = "침수 지속";
    body = "최근 " + period + " 동안 10분마다 확인한 침수 면적은 최소 " + area(row.minimum_m2)
      + "입니다. 지금도 " + area(row.area_m2) + "가 잠겨 있습니다.";
  } else if (plan.metric === "relative") {
    what = "침수 면적 급증";
    body = period + "간 침수 면적이 " + area(row.start_m2) + "에서 " + area(row.area_m2)
      + "로 " + format.format(Math.round(row.growth_pct)) + "% 늘었습니다.";
  } else if (plan.metric === "depth" || (plan.metric === "change" && deeper && row.depth_m > row.start_depth_m && rainDown)) {
    if (delta <= 0) what = "평균 수심 상승";
    body = (rainDown ? "비가 약해졌지만 평균 수심은 " : "평균 수심이 ") + depth(row.start_depth_m)
      + "에서 " + depth(row.depth_m) + "로 올랐습니다.\n" + period + "간 침수 면적"
      + (delta > 0 ? "도 " : "은 ") + movement(delta) + ".";
  } else if (plan.metric !== "new" && plan.rain !== "any" && row.previous_mm != null) {
    body = "직전 " + period + "과 비교해 강우량은 " + format.format(row.previous_mm) + "mm에서 "
      + format.format(row.rain_mm) + "mm로 " + (row.rain_mm < row.previous_mm ? "줄었습니다." : "늘었습니다.")
      + "\n최근 " + period + "간 침수 면적은 " + movement(delta) + ".";
  } else if (plan.metric === "new") {
    body = "10분 동안 " + area(row.new_m2) + "가 새로 잠겼습니다.";
    if (row.receded_m2 > 0) body += "\n같은 시간 " + area(row.receded_m2) + "에서는 물이 빠졌습니다.";
    else if (row.depth_m > 0) body += " 평균 수심은 " + depth(row.depth_m) + "입니다.";
  } else if (row.depth_m > 0) {
    body += " 현재 평균 수심은 " + depth(row.depth_m) + "입니다.";
  }
  const title = row.name.replaceAll("·", ",") + " " + what + (intent === "watch" ? " 주시" : "");
  return {key: row.key, title, body, time, minutes};
}

function activeNotices(view, until) {
  const {time, anchor, city, selection} = view;
  if (Date.parse(time) !== until) return [];
  const cards = [];
  if (selection && Date.parse(selection.since) <= until) {
    const item = finding(selection, time);
    if (view.source === "solar") {
      item.solar = true;
      // Name the selected evidence, even if the calculated body also mentions a different signal.
      const reason = selection.basis?.kind ?? selection.plan.metric;
      const caption = item.minutes > 10 ? item.body.replace("\n", " ") + " 지도는 최근 10분 변화입니다."
        : ({local: "서울 전체는 감소, 이 동은 증가", easing: "강우량 감소와 침수 면적 증가",
            deeper: "면적이 늘지 않아도 평균 수심은 상승", offset: "순증가에 가려진 신규 침수",
            new: "10분간 새로 잠긴 면적", change: "10분간 침수 면적의 순변화",
            depth: "10분간 평균 수심 상승", relative: "10분간 침수 면적 증가율"})[reason];
      if (caption) item.caption = "Solar 선택 · " + caption;
      item.title = "Solar 선택 · " + item.title;
      if (Date.parse(selection.since) < until) {
        const since = new Date(selection.since).toLocaleTimeString("en-GB", {
          hour: "2-digit", minute: "2-digit", timeZone: "Asia/Seoul",
        });
        item.since = since;
      }
    }
    cards.push(item);
  }
  if (anchor && anchor.region.code !== selection?.key) {
    const row = {...anchor, key: anchor.region.code, name: regionName(anchor.region)};
    const metric = row.change_m2 <= 0 ? "new" : "change";
    cards.push(finding({row, plan: {metric, minutes: 10, rain: "any"}}, time));
  }
  if (city && (city.widespread || selection?.basis?.kind !== "local" || selection.basis.city_m2 !== city.change_m2)) {
    const widespread = city.widespread;
    const threshold = city.threshold_m2 === 20000 ? "2만\u00a0m²" : area(city.threshold_m2);
    const title = widespread ? city.onsets + "개 동이 침수 면적 " + threshold + "에 도달"
      : city.change_m2 > 0 ? "서울 침수 면적 증가" : city.change_m2 < 0 ? "서울 침수 면적 감소" : "서울 침수 면적 유지";
    const body = "10분간 서울의 침수 면적은 " + movement(city.change_m2) + ".";
    cards.splice(widespread && !selection ? 0 : 1, 0, {key: "city", time, title, body});
  }
  const outlook = outlookNotice(view.outlook, until);
  if (outlook) cards.push(outlook);
  return cards;
}

// Group by id, not by display name or by the number of triggers a dong fired.
export function notifications(data, shownTime) {
  if (!data || !shownTime) return [];
  const until = Date.parse(shownTime);
  if (data.notices) return activeNotices(data.notices, until);
  // Older saved runs contain one-shot briefings, without active alert snapshots.
  const current = Date.parse(data.briefing?.time) === until ? data.briefing : null;
  const readings = new Map(), latest = new Map();
  let rainfall;

  function add(item, time, type) {
    const code = item.region.code;
    const at = Date.parse(time);
    const key = code + "/" + at;
    if (!readings.has(key)) {
      readings.set(key, {region: item.region, time, at, values: {}, types: new Set()});
    }
    const record = readings.get(key);
    if (type) record.types.add(type);
    if (item.insight_type) record.insight_type = item.insight_type;
    Object.assign(record.values, item.values);
    if (!latest.has(code) || latest.get(code).at <= at) latest.set(code, record);
    return record;
  }

  for (const event of data.events) {
    if (Date.parse(event.time) !== until && Date.parse(event.time) !== until - tenMinutes) continue;
    if (!event.region) {
      if (Date.parse(event.time) === until) rainfall = event;
      continue;
    }
    const type = event.escalated && event.type === "new_flooding" ? "flood_growth" : event.type;
    add(event, event.time, type);
  }
  for (const focus of current?.developments ?? []) add(focus, current.time);
  const example = current?.overview.example;
  if (example) {
    const record = add(example, current.time);
    record.example = example;
    record.values.change_m2 = example.change_m2;
  }

  // Preserve the briefing's choices. For simultaneous detections of a kind, lead with
  // the largest recent increase. This is an order for reading, not a risk score.
  const regions = [...latest.values()].sort((a, b) => b.at - a.at ||
    Number(!!b.example) - Number(!!a.example) ||
    (b.values.change_10min_m2 ?? b.values.change_m2) - (a.values.change_10min_m2 ?? a.values.change_m2));
  const cards = [], seen = new Set();
  for (const record of regions) {
    if (record.at !== until) continue;
    const picked = record.example || record.insight_type;
    if (!picked && [...record.types].every(type => seen.has(type))) continue;
    for (const type of record.types) seen.add(type);
    const previous = readings.get(record.region.code + "/" + (record.at - tenMinutes));
    cards.push(localNotice(record, previous?.values));
  }
  if (rainfall) {
    const v = rainfall.values;
    cards.push({key: "rain", time: rainfall.time, title: rainfall.type === "rain_rising" ? "서울 강우 강화" : "서울 강우 약화",
      body: "서울 평균 강우 강도는 " + rain(v.rain_mm_h) + "입니다. 현재 " + area(v.flooded_m2) + "가 물에 잠겨 있습니다."});
  }
  if (current) {
    const city = cityNotice(current);
    if (city) cards.splice(current.overview.insight_type === "widespread_new_flooding" ? 0 : 1, 0, city);
  }
  cards.sort((a, b) => Date.parse(b.time) - Date.parse(a.time));
  const outlook = outlookNotice(current?.outlook, until);
  cards.splice(3);
  if (outlook) cards.push(outlook);
  return cards;
}
