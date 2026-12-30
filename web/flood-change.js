// Displayed areas use the same 5 cm threshold, region codes and interval as the map.
const el = id => document.getElementById(id);
const number = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 2});
const squareKm = new Intl.NumberFormat("ko-KR", {maximumFractionDigits: 3});
const signed = x => x > 0 ? "+" : x < 0 ? "−" : "";

const rounded = new Intl.NumberFormat("en", {maximumFractionDigits: 0});

export function areaParts(value, useKm = Math.abs(value) >= 1e6) {
  const n = Math.abs(value);
  return useKm && (!n || n >= 1000) ? [squareKm.format(n / 1e6), "km²"] : [rounded.format(n), "m²"];
}

function area(id, value, delta = false, useKm) {
  const target = el(id);
  if (!Number.isFinite(value)) {
    target.textContent = "—";
    target.removeAttribute("title");
    return;
  }
  const n = Math.abs(value);
  const sign = delta ? signed(value) : "";
  const [display, suffix] = areaParts(value, useKm);
  target.title = sign + number.format(n) + " m²";
  const unit = document.createElement("span");
  unit.textContent = " " + suffix;
  target.replaceChildren(sign + display, unit);
}

export function domainChange(current, previous) {
  if (!previous || current.interval !== previous.interval + 1 || current.scope !== previous.scope ||
      Date.parse(current.time) - Date.parse(previous.time) !== 600000 ||
      !Number.isFinite(current.flooded_area_m2) || !Number.isFinite(previous.flooded_area_m2)) return null;
  return current.flooded_area_m2 - previous.flooded_area_m2;
}

export function groupDongs({region_list, regions, definitions}) {
  const threshold = definitions.config.new_flood_m2;
  const groups = [[], [], []];
  region_list.forEach((item, i) => {
    const fresh = regions.new_m2[i], net = regions.change_m2[i];
    const group = fresh < threshold ? 2 : net < threshold ? 0 : 1;
    groups[group].push({code: item.code, name: item.district + " " + item.name,
      fresh, receded: regions.receded_m2[i], net, group,
      flooded: regions.flooded_m2[i], mean: regions.mean_depth_m[i]});
  });
  // Prefer a neighborhood whose new flooding is hidden by its net change.
  groups[0].sort((a, b) => Number(a.net > 0) - Number(b.net > 0) || b.fresh - a.fresh);
  groups[1].sort((a, b) => b.fresh - a.fresh);
  groups[2].sort((a, b) => a.name.localeCompare(b.name, "ko"));
  return {threshold, groups};
}

export function floodChange(map, api, root, inspectChange, inspectRegion) {
  let locator, rows, auto, run;
  let historyRequest, menuKey, evidence;
  const pins = new Map();
  const select = el("dong");
  const suggestion = el("suggestion");

  // Region order is independent of the rain and of the current alert threshold.
  function menu(regions) {
    const identity = regions.map(r => r.code + r.district + r.name).join("|");
    if (identity === menuKey) return;
    const lists = new Map();
    const compare = new Intl.Collator("ko", {numeric: true});
    for (const r of [...regions].sort((a, b) => compare.compare(a.district, b.district) || compare.compare(a.name, b.name))) {
      if (!lists.has(r.district)) {
        const list = document.createElement("optgroup");
        list.label = r.district;
        lists.set(r.district, list);
      }
      lists.get(r.district).append(new Option(r.district + " " + r.name, r.code));
    }
    select.replaceChildren(new Option("Seoul", ""), ...lists.values());
    menuKey = identity;
  }

  function context() {
    const item = evidence?.key === select.value && Date.parse(evidence.time) === Date.parse(run?.until) ? evidence : null;
    const context = el("dong-context");
    context.textContent = item?.solar && item.minutes > 10 ? "Solar · " + item.minutes + "분 추세" : "";
    context.title = item?.caption ?? "";
    suggestion.hidden = !rows || !!select.value || !auto || auto.group !== 0 || auto.code === evidence?.key;
  }

  async function trend(row) {
    historyRequest?.abort();
    const chart = el("dong-trend");
    chart.hidden = true;
    if (!row) return;
    const {source, id, info} = run;
    const pending = historyRequest = new AbortController();
    const params = new URLSearchParams({code: row.code, interval: info.interval});
    try {
      const data = await api(root + "/" + source + "/" + id + "/history?" + params, {signal: pending.signal});
      if (pending.signal.aborted) return;
      const points = data.points;
      if (data.code !== row.code || data.interval !== info.interval || points.at(-1)?.flooded_m2 !== row.flooded ||
          !points.length || points.length > 7 || points.some((p, i) =>
            Date.parse(info.time) - Date.parse(p.time) !== (points.length - i - 1) * 600000 ||
            !Number.isFinite(p.flooded_m2) || p.flooded_m2 < 0)) throw new Error("History mismatch");
      if (points.length < 2) return;
      const high = Math.max(...points.map(p => p.flooded_m2));
      if (!high) return;
      const bars = el("trend-bars");
      const clock = new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Seoul", timeStyle: "short"});
      const readings = points.map(p => {
        const bar = document.createElement("span");
        bar.style.height = (high ? 100 * p.flooded_m2 / high : 0) + "%";
        bar.title = clock.format(new Date(p.time)) + " · " + number.format(p.flooded_m2) + " m²";
        return bar;
      });
      el("trend-span").textContent = "Area · " + ((points.length - 1) * 10) + " min";
      bars.replaceChildren(...readings);
      bars.setAttribute("aria-label", readings.map(r => r.title).join(", "));
      bars.title = readings.map(r => r.title).join("\n");
      for (const minutes of [30, 60]) {
        const id = "net-" + minutes, before = points.at(-1 - minutes / 10);
        if (before) {
          const net = row.flooded - before.flooded_m2;
          area(id, net, true, false);
        } else {
          el(id).textContent = "—";
          el(id).title = "Not enough data for this time span";
        }
      }
      chart.hidden = false;
    } catch {
      if (!pending.signal.aborted) el("dong-message").textContent = "Area history unavailable for this interval.";
    }
  }

  function totals(row) {
    const city = run.info.city;
    const fresh = row?.fresh ?? city.new_m2;
    const receded = row?.receded ?? city.receded_m2;
    const net = row?.net ?? fresh - receded;
    area("flooded-area", row?.flooded ?? city.flooded_m2);
    const quiet = !fresh && !receded && !!run.info.interval;
    el("scope-change").hidden = quiet || !run.info.interval;
    el("no-change").hidden = !quiet;
    const km = !row && Math.abs(net) >= 1e6 && [fresh, receded].every(n => !n || n >= 1000);
    area("scope-new", fresh, false, km);
    area("scope-receded", receded, false, km);
    area("scope-net", net, true, km);
    const depth = el("dong-depth");
    depth.textContent = row?.flooded ? "Mean depth " + number.format(Math.round(row.mean * 1000) / 10) + " cm" : "";
    depth.title = row?.flooded ? number.format(row.mean * 100) + " cm" : "";
  }

  function display() {
    const row = rows.get(pins.get(run.id));
    select.value = row?.code ?? "";
    el("auto-dong").hidden = !row;
    el("locate").hidden = !row;
    el("dong-detail").hidden = !row;
    totals(row);
    if (!row && auto) {
      suggestion.textContent = auto.name + (auto.net <= 0 ? " · New flooding without net growth" : " · New flooding");
      suggestion.title = number.format(auto.fresh) + " m² newly flooded, "
        + signed(auto.net) + number.format(Math.abs(auto.net)) + " m² net in 10 min";
    }
    trend(row);
    context();
  }

  function clear() {
    inspectRegion();
    locator?.abort();
    map.clearDong();
    pins.delete(run.id);
    el("dong-message").textContent = "";
    display();
    map.fitCity();
    select.focus({preventScroll: true});
  }

  async function locate(query, zoom) {
    locator?.abort();
    const pending = locator = new AbortController();
    try {
      const boundary = await api(root + "/dong" + query, {signal: pending.signal});
      if (pending.signal.aborted) return;
      if (!boundary) {
        el("dong-message").textContent = "Outside Seoul";
        return;
      }
      const code = boundary.properties.code;
      if (!rows.has(code)) throw new Error("Unknown neighborhood");
      el("dong-message").textContent = "";
      pins.set(run.id, code);
      display();
      map.showDong(boundary, zoom, rows.get(code).name);
    } catch {
      if (!pending.signal.aborted) {
        display();
        el("dong-message").textContent = "Could not load the neighborhood boundary.";
      }
    }
  }

  function focus(code, zoom = true) {
    if (rows?.has(code)) locate("/" + code, zoom);
  }

  select.onchange = () => {
    const code = select.value;
    if (!code) return clear();
    inspectRegion();
    // Keep the previous heading with its values until the new boundary arrives.
    select.value = pins.get(run.id) ?? "";
    focus(code);
  };
  el("auto-dong").onclick = clear;
  el("locate").onclick = () => {
    inspectRegion();
    focus(select.value);
  };
  suggestion.onclick = () => { if (auto) inspectChange(auto.code); };
  map.onDongClick = ({lng, lat}) => {
    if (!rows) return;
    inspectRegion();
    locate("?" + new URLSearchParams({lon: lng, lat}), false);
  };

  function render(frame, current, focusCode, result) {
    historyRequest?.abort();
    const restore = !run || run.id !== current?.id;
    locator?.abort();
    if (restore) map.clearDong();
    run = current;
    rows = null;
    const city = frame?.city;
    el("water-summary").hidden = !city;
    el("area-unavailable").hidden = !frame || !!city;
    el("dong-summary").hidden = true;
    el("city-name").hidden = false;
    el("dong-detail").hidden = true;
    el("dong-message").textContent = "";
    el("counts").hidden = true;
    el("dong-context").textContent = "";
    suggestion.hidden = true;
    if (!city) return;
    totals();
    area("seoul-area", city.flooded_m2);
    area("domain-area", frame.flooded_area_m2);
    el("max-depth").textContent = number.format(city.max_depth_m) + " m";
    area("seoul-net", frame.interval ? city.new_m2 - city.receded_m2 : null, true);
    area("domain-net", frame.interval ? current.domainNet : null, true);
    if (!frame.interval) {
      map.clearDong();
      return;
    }
    try {
      if (Date.parse(result.time) !== Date.parse(frame.time) || result.interval !== frame.interval ||
          ["flooded_m2", "new_m2", "receded_m2"].some(k => result.city[k] !== city[k])) throw new Error("Frame mismatch");
      const {threshold, groups} = groupDongs(result);
      const hits = groups[0].length + groups[1].length;
      const limit = number.format(threshold) + " m²";
      el("counts").hidden = false;
      el("count-title").textContent = "Seoul neighborhoods ≥ " + limit + " in 10 min";
      el("fresh-count").textContent = hits;
      el("net-count").textContent = groups[1].length;
      el("events").hidden = !Number.isInteger(result.new_flood_events);
      el("event-count").textContent = result.new_flood_events ?? "";
      el("events").title = "A repeat event requires " + result.definitions.config.rearm_intervals
        + " consecutive intervals below the new flooding threshold.";
      auto = groups[0][0] ?? groups[1][0];
      rows = new Map(groups.flat().map(row => [row.code, row]));
      menu(result.region_list);
      display();
      el("dong-summary").hidden = false;
      el("city-name").hidden = true;
      if (focusCode && !rows.has(focusCode)) el("dong-message").textContent = "Neighborhood unavailable. Showing Seoul.";
      else if (focusCode) focus(focusCode);
      else if (select.value && (restore || !map.dong)) focus(select.value, false);
    } catch {
      rows = null;
      map.clearDong();
      el("dong-summary").hidden = true;
      el("city-name").hidden = false;
      el("counts").hidden = true;
      el("dong-message").textContent = "Neighborhood data unavailable for this interval.";
    }
  }
  render.evidence = item => {
    evidence = item;
    context();
  };
  render.focus = focus;
  return render;
}
