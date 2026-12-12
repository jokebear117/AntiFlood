import {SeoulMap, makeMiniMap} from "./map.js";
import {placeName} from "./place-name.js";

const el = id => document.getElementById(id);
const root = "/api/sfincs";
const svgNS = "http://www.w3.org/2000/svg";
const clock = new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const date = new Intl.DateTimeFormat("en-US", {timeZone: "Asia/Seoul", month: "short", day: "numeric", year: "numeric"});
const number = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});

let mode = "simulation";
let setup, map, miniMap, liveState;
let activeFrame, pendingFrame, frameRequest, viewVersion = 0;
let liveRequest, commandPending = false;
let replayId, replayFrames = [], replayIndex = 0, replayLoad = 0, playTimer = null, playVersion = 0;
let liveError = "", replayError = "";

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : "Could not load dashboard data.");
  }
  return response.json();
}

const post = (path, body) => api(path, {
  method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
});

function setMetric(id, value, unit) {
  const target = el(id);
  target.textContent = value == null ? "-" : number.format(value);
  if (value == null) return;
  const suffix = document.createElement("span");
  suffix.textContent = " " + unit;
  target.append(suffix);
}

function renderFrame(frame, depth, rain) {
  map?.setDepth(depth);
  miniMap?.(rain);
  el("frame-time").textContent = frame ? clock.format(new Date(frame.time)) : "--:--";
  el("frame-date").textContent = frame ? date.format(new Date(frame.time)) + " KST"
    : mode === "simulation" ? "No interval calculated" : "No interval selected";
  el("rain-note").textContent = frame ? frame.rain_mm > 0 ? "" : "No rain in this interval"
    : mode === "simulation" ? "Waiting for a completed interval" : "Select a saved simulation";
  el("rain-map").setAttribute("aria-label", frame ? "Rainfall across Seoul at " + clock.format(new Date(frame.time)) + " KST"
    : "Seoul boundary. Rainfall data is unavailable.");
  const area = frame?.flooded_area_m2;
  setMetric("flooded-area", area >= 1e6 ? area / 1e6 : area, area >= 1e6 ? "km²" : "m²");
  const maxDepth = frame?.max_depth_m;
  setMetric("max-depth", maxDepth == null || maxDepth >= 1 ? maxDepth : maxDepth * 100, maxDepth >= 1 ? "m" : "cm");
  readBriefing();
}

async function image(url, signal) {
  const response = await fetch(url, {signal});
  if (!response.ok) throw new Error("Could not load the maps for this interval.");
  return createImageBitmap(await response.blob());
}

function clearFrame() {
  frameRequest?.abort();
  activeFrame = pendingFrame = null;
  if (map && mode !== "model") renderFrame(null);
}

async function showFrame(source, id, index, info) {
  if (!setup?.map || !map || mode !== (source === "live" ? "simulation" : "replay")) return;
  const key = [source, id, index].join("/");
  if (activeFrame === key || pendingFrame === key) return;
  frameRequest?.abort();
  const controller = frameRequest = new AbortController();
  pendingFrame = key;
  const url = root + "/" + key;
  const assets = await Promise.allSettled([
    info ?? api(url + "/frame", {signal: controller.signal}),
    image(url + "/depth.png", controller.signal),
    image(url + "/rain.png", controller.signal),
  ]);
  const [metadata, depth, rain] = assets.map(item => item.value);
  try {
    if (controller.signal.aborted) return;
    if (!metadata || !depth || !rain) {
      if (source === "replay") {
        stopPlayback();
        replayError = "Could not read this interval. Select another interval to continue.";
      } else {
        liveError = "Could not read the latest interval. Retrying.";
      }
      renderStatus();
      return;
    }
    await map.ready;
    if (controller.signal.aborted) return;
    activeFrame = key;
    if (source === "replay") replayIndex = index;
    renderFrame(metadata, depth, rain);
    if (source === "replay") {
      replayError = "";
      replayIndex = index;
      renderTransport();
    } else {
      liveError = "";
    }
    renderStatus();
  } finally {
    depth?.close();
    rain?.close();
    if (frameRequest === controller) pendingFrame = null;
  }
}

function renderScale(id, bins, label) {
  const target = el(id);
  target.replaceChildren();
  bins.forEach(([value, rgb], index) => {
    const swatch = document.createElement("span");
    swatch.style.setProperty("--swatch", "rgb(" + rgb.join(" ") + ")");
    swatch.textContent = label(value, index, bins.length);
    target.append(swatch);
  });
}

function activeLive(status) {
  return ["running", "paused", "stopping"].includes(status);
}

function renderStatus() {
  const text = el("panel-message");
  const running = activeLive(liveState?.status);
  if (mode === "simulation") {
    const selected = visibleSimulation();
    const done = selected?.done ?? 0;
    const total = selected?.total;
    const saving = running && total && done >= total;
    const progress = el("progress");
    if (running && total == null) progress.removeAttribute("value");
    else progress.value = total ? done / total : 0;
    el("progress-label").textContent = total ? Math.floor(done / total * 100) + "%" : running ? "" : "0%";
    const labels = {stopped: selected?.frame?.spinup ? "Stopped during model warm-up." : "Simulation stopped.", completed: "Saved to Replay.",
      interrupted: "Simulation interrupted.",
      failed: "The simulation failed. Check the SFINCS run log.",
      stopping: "Stopping at the end of the current interval.",
      paused: "Paused. The next interval starts on Resume."};
    const runningMessage = !total ? "Preparing the model." : saving ? "Saving to Replay."
      : selected?.frame?.spinup ? "Model warm-up" : "";
    const message = liveError || labels[selected?.status] || (running ? runningMessage : "");
    text.textContent = message || (setup && !setup.available ? "The SFINCS model or engine is unavailable." : "");
    text.toggleAttribute("data-error", Boolean(liveError || liveState?.status === "failed"));
    el("scenario").disabled = !setup?.available || running || commandPending;
    el("run").hidden = running;
    el("run").disabled = !setup?.available || commandPending;
    const paused = liveState?.status === "paused";
    el("pause").hidden = !running || paused || liveState?.status === "stopping" || Boolean(saving);
    el("pause").disabled = commandPending;
    el("resume").hidden = !paused;
    el("resume").disabled = commandPending;
    el("stop").hidden = !running;
    el("stop").disabled = Boolean(saving) || liveState?.status === "stopping" || commandPending;
  } else {
    text.textContent = replayError;
    text.toggleAttribute("data-error", Boolean(replayError));
  }
}

function visibleSimulation() {
  return !liveState?.window || el("scenario").value === liveState.window ? liveState : null;
}

function applyLive(state) {
  const previous = liveState;
  liveState = state;
  if (state.window && (activeLive(state.status) || state.id !== previous?.id)) el("scenario").value = state.window;
  if (mode !== "simulation") {
    if (mode === "replay" && previous?.status !== state.status && state.status === "completed") loadReplay(true);
    return;
  }
  if (previous?.id !== state.id) clearFrame();
  renderStatus();
  if (visibleSimulation()?.frame) showFrame("live", state.id, state.frame.index, state.frame);
}

async function pollLive() {
  liveRequest?.abort();
  const request = liveRequest = new AbortController();
  try {
    const state = await api(root + "/live", {signal: request.signal});
    if (!request.signal.aborted) applyLive(state);
  } catch {
    if (!request.signal.aborted && !commandPending && mode === "simulation") {
      liveError = "Could not check the simulation. Retrying.";
      renderStatus();
    }
  }
}

async function command(path, body) {
  liveRequest?.abort();
  commandPending = true;
  liveError = "";
  renderStatus();
  try {
    applyLive(await post(root + path, body));
  } catch (error) {
    liveError = error.message;
  } finally {
    commandPending = false;
    renderStatus();
  }
}

function renderBars() {
  const svg = el("rain-bars");
  svg.replaceChildren();
  if (!replayFrames.length) return;
  const high = Math.max(30, Math.ceil(Math.max(...replayFrames.map(frame => frame.rain_mm)) / 10) * 10);
  el("timeline-max").textContent = high;
  const width = 320 / replayFrames.length;
  replayFrames.forEach((frame, index) => {
    if (!frame.rain_mm) return;
    const height = frame.rain_mm * 58 / high;
    const bar = document.createElementNS(svgNS, "rect");
    bar.setAttribute("x", index * width);
    bar.setAttribute("y", 58 - height);
    bar.setAttribute("width", Math.max(.8, width - .6));
    bar.setAttribute("height", height);
    bar.setAttribute("fill", "var(--chart-rain)");
    svg.append(bar);
  });
}

function renderTransport() {
  el("timeline").max = Math.max(0, replayFrames.length - 1);
  el("timeline").value = replayIndex;
  el("timeline").disabled = replayFrames.length < 2;
  const time = replayFrames[replayIndex]?.time;
  el("timeline").setAttribute("aria-valuetext", time ? date.format(new Date(time)) + " " + clock.format(new Date(time)) + " KST" : "No interval");
  el("previous").disabled = replayIndex <= 0;
  el("next").disabled = replayIndex >= replayFrames.length - 1;
  el("play").disabled = replayFrames.length < 2;
  el("play").textContent = playTimer === null ? "Play" : "Pause";
}

async function seekReplay(index) {
  if (mode !== "replay" || index < 0 || index >= replayFrames.length) return;
  await showFrame("replay", replayId, index);
}

function stopPlayback() {
  if (playTimer !== null) clearTimeout(playTimer);
  playTimer = null;
  playVersion++;
  el("play").textContent = "Play";
}

function togglePlayback() {
  if (playTimer !== null) {
    stopPlayback();
    return;
  }
  const version = ++playVersion;
  let next = replayIndex === replayFrames.length - 1 ? 0 : replayIndex + 1;
  async function advance() {
    await seekReplay(next);
    if (version !== playVersion || mode !== "replay") return;
    if (++next >= replayFrames.length) stopPlayback();
    else playTimer = setTimeout(advance, 725);
  }
  playTimer = setTimeout(advance, 0);
  renderTransport();
}

async function openReplay(id) {
  const load = ++replayLoad;
  stopPlayback();
  clearFrame();
  replayId = id;
  replayIndex = 0;
  replayFrames = [];
  replayError = "";
  renderTransport();
  renderBars();
  if (!id) return;
  try {
    const frames = await api(root + "/replay/" + id);
    if (mode !== "replay" || load !== replayLoad) return;
    replayFrames = frames;
    if (frames.length) await seekReplay(0);
    else replayError = "This simulation has no completed intervals.";
    renderBars();
    renderTransport();
    renderStatus();
  } catch (error) {
    if (mode !== "replay" || load !== replayLoad) return;
    replayError = error.message;
    renderStatus();
  }
}

async function loadReplay(keepFrame = false) {
  const version = viewVersion;
  try {
    const runs = await api(root + "/replay");
    if (version !== viewVersion) return;
    const select = el("saved-run");
    select.replaceChildren(...runs.map(run => new Option(
      run.created ? run.title + " (" + date.format(new Date(run.created)) + ", " + clock.format(new Date(run.created)) + " KST)"
        : run.title, run.id)));
    select.disabled = runs.length === 0;
    const selected = runs.find(run => run.id === replayId);
    if (selected) select.value = selected.id;
    if (keepFrame && selected && replayFrames.length) return;
    if (runs.length) await openReplay(select.value);
    else {
      replayError = "No saved simulations yet.";
      renderStatus();
    }
  } catch (error) {
    if (version !== viewVersion) return;
    replayError = error.message;
    renderStatus();
  }
}

const tabs = [...document.querySelectorAll("[data-mode]")];

function changeMode(next, tab) {
  if (next === mode) return;
  mode = next;
  viewVersion++;
  stopPlayback();
  clearFrame();
  for (const button of tabs) {
    const current = button === tab;
    button.tabIndex = current ? 0 : -1;
    button.setAttribute("aria-selected", String(current));
  }
  const simulation = mode === "simulation";
  const modelMode = mode === "model";
  el("water-panel").hidden = modelMode;
  el("model-panel").hidden = !modelMode;
  el("water-panel").setAttribute("aria-labelledby", tab.id);
  el("simulation-controls").hidden = !simulation;
  el("simulation-progress").hidden = !simulation;
  el("replay-select").hidden = simulation;
  el("replay-controls").hidden = simulation;
  el("depth-key").hidden = modelMode || !setup?.map;
  if (map) map.ready.then(() => map.setMode(mode));
  readBriefing();
  if (!setup) return;
  if (simulation) {
    if (liveState) applyLive(liveState);
    else pollLive();
  } else if (!modelMode) {
    loadReplay();
  }
}

for (const tab of tabs) tab.onclick = () => changeMode(tab.dataset.mode, tab);
document.querySelector(".nav").onkeydown = event => {
  const index = tabs.indexOf(document.activeElement);
  const destination = {ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
    Home: 0, End: tabs.length - 1}[event.key];
  if (destination == null || index === -1) return;
  event.preventDefault();
  tabs[destination].focus();
  tabs[destination].click();
};

el("run").onclick = () => command("/live", {window: el("scenario").value});
el("stop").onclick = () => command("/live/stop");
el("pause").onclick = () => command("/live/pause");
el("resume").onclick = () => command("/live/resume");
el("scenario").onchange = () => {
  liveError = "";
  clearFrame();
  if (liveState) applyLive(liveState);
};
el("saved-run").onchange = event => openReplay(event.target.value);
el("timeline").oninput = event => {
  const index = Number(event.target.value);
  stopPlayback();
  seekReplay(index);
};
el("play").onclick = togglePlayback;
el("previous").onclick = () => {
  stopPlayback();
  seekReplay(replayIndex - 1);
};
el("next").onclick = () => {
  stopPlayback();
  seekReplay(replayIndex + 1);
};

let briefing = null, briefingKey = "", briefingRequest;

function area(m2) {
  return m2 >= 1e6 ? number.format(m2 / 1e6) + " km²" : number.format(Math.round(m2)) + " m²";
}

function depthText(m) {
  return m >= 1 ? number.format(m) + " m" : number.format(Math.round(m * 100)) + " cm";
}

// Labels and state colours of the detected changes, insight types and outlook directions, all set by the program.
const CHANGES = {
  new_flooding: ["New flooding", "new"], flood_growth: ["Spreading", "worse"], deepening: ["Deepening", "worse"],
  growth_after_rain_decline: ["Growth after rain eases", "worse"], regrowth: ["Spreading again", "worse"],
  receding: ["Receding", "ease"], cleared: ["Cleared", "ease"],
  rain_rising: ["Rain intensifying", "rain"], rain_easing: ["Rain easing", "rain"],
};
const INSIGHTS = {
  regrowth: ["Spreading again", "worse"], growth_after_rain_decline: ["Growth after rain eases", "worse"],
  local_worsening: ["Local worsening", "worse"], uneven_recovery: ["Uneven recovery", "hold"],
  mixed_local_changes: ["Mixed changes", "hold"], scattered_worsening: ["Local worsening", "worse"],
  depth_rising_as_extent_contracts: ["Deeper, smaller extent", "worse"], widespread_new_flooding: ["New flooding", "new"],
  new_flooding: ["New flooding", "new"], extent_and_depth_rising: ["Extent and depth rising", "worse"],
  growth_with_rain: ["Growth with rain", "worse"], flood_growth: ["Spreading", "worse"], deepening: ["Deepening", "worse"],
  recovery_from_peak: ["Below peak", "ease"], flood_receding: ["Receding", "ease"], persistent_flooding: ["Persisting", "hold"],
  flooding_cleared: ["Cleared", "ease"], steady: ["Stable", "hold"],
};
const DIRECTIONS = {increase: ["Flooding grows", "worse"], hold: ["Flooding holds", "hold"], ease: ["Flooding eases", "ease"],
  uncertain: ["Uncertain", "hold"]};
// Dongs per change type in the overview: new and cleared count this briefing window, the rest where it holds now.
const COUNTED = [["new_flooding", "New", "new"], ["flood_growth", "Spreading", "active"], ["growth_after_rain_decline", "Growth after rain", "active"],
  ["regrowth", "Again", "new"], ["deepening", "Deepening", "active"], ["receding", "Receding", "active"], ["cleared", "Cleared", "new"]];
const RAIN_INSIGHTS = new Set(["growth_after_rain_decline", "growth_with_rain", "persistent_flooding"]);

function regionName(region) {
  return region ? placeName(region.name) + ", " + placeName(region.district) : "Seoul";
}

function node(tag, className, text) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (text != null) item.textContent = text;
  return item;
}

function tag([label, state]) {
  const item = node("span", "change-tag", label);
  item.dataset.state = state;
  return item;
}

function changeHead(labelState, region, time) {
  const head = node("div", "change-head");
  head.append(tag(labelState), node("span", "", region));
  if (time) head.append(node("time", "", time));
  return head;
}

function changeDetail(change) {
  const v = change.values;
  const rain = "rain " + number.format(Math.round(v.rain_mm_h)) + " mm/h";
  const text = change.region ? area(v.flooded_m2) + " flooded, mean depth " + depthText(v.mean_depth_m) + ", " + rain
    : area(v.flooded_m2) + " flooded across Seoul, " + rain;
  return text + (change.escalated ? ". Larger than at the last report" : "");
}

function signedArea(m2) {
  return (m2 > 0 ? "+" : m2 < 0 ? "−" : "") + area(Math.abs(m2));
}

// Values behind a development, shown once and only those its insight is about.
function figures(item) {
  const v = item.values ?? {};
  const parts = [area(v.flooded_m2) + " flooded", signedArea(v.change_m2) + " in 10 min", "mean depth " + depthText(v.mean_depth_m)];
  if (item.insight_type === "recovery_from_peak" || item.insight_type === "regrowth") parts.push("peak " + area(v.peak_m2));
  if (RAIN_INSIGHTS.has(item.insight_type)) parts.push("rain " + number.format(Math.round(v.rain_mm_h)) + " mm/h");
  return parts.join(" · ");
}

const SHOWN_CHANGES = 5;

// A burst of the same change in one interval is one entry; the same change in back-to-back entries merges into one.
function changeGroups(changes) {
  const groups = new Map();
  for (const change of changes) {
    const key = change.time + "|" + change.type;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(change);
  }
  const merged = [];
  for (const list of groups.values()) {
    const last = merged.at(-1);
    if (last && last.type === list[0].type) {
      last.list.push(...list);
      last.end = list[0].time;
    } else {
      merged.push({type: list[0].type, start: list[0].time, end: list[0].time, list: [...list]});
    }
  }
  return merged.map(group => {
    const time = clock.format(new Date(group.start)) + (group.end !== group.start ? "–" + clock.format(new Date(group.end)) : "");
    const unique = [...new Map(group.list.map(item => [item.region?.code ?? "seoul", item])).values()];
    if (unique.length === 1) return {time, end: group.end, type: group.type, where: regionName(unique[0].region), detail: changeDetail(unique[0])};
    if (group.type === "cleared") return {time, end: group.end, type: group.type, where: unique.length + " dongs",
      detail: unique.slice(0, 4).map(item => regionName(item.region)).join(", ") + (unique.length > 4 ? " and others" : "")};
    const largest = [...unique].sort((a, b) => b.values.flooded_m2 - a.values.flooded_m2).slice(0, 3);
    return {time, end: group.end, type: group.type, where: unique.length + " dongs",
      detail: "Largest: " + largest.map(item => regionName(item.region) + " (" + area(item.values.flooded_m2) + ")").join(", ")};
  });
}

function eventSource() {
  if (mode === "simulation") {
    const selected = visibleSimulation();
    return selected?.id && selected.done ? {source: "live", id: selected.id, key: selected.done} : null;
  }
  const frame = mode === "replay" ? replayFrames[replayIndex] : null;
  return frame && replayId && activeFrame ? {source: "replay", id: replayId, until: frame.time} : null;
}

async function readBriefing() {
  const target = eventSource();
  // A live analysis arrives after its interval, so the live key also turns over every few seconds.
  const key = target ? [target.source, target.id, target.until ?? target.key,
    target.source === "live" ? Math.floor(Date.now() / 5000) : ""].join("|") : mode;
  if (key === briefingKey) return;
  briefingKey = key;
  briefingRequest?.abort();
  if (!target) {
    briefing = null;
    renderDock();
    return;
  }
  const request = briefingRequest = new AbortController();
  const query = target.until ? "?until=" + encodeURIComponent(target.until) : "";
  try {
    const result = await api(root + "/" + target.source + "/" + target.id + "/briefing" + query, {signal: request.signal});
    if (briefingKey === key) briefing = result;
  } catch {
    if (request.signal.aborted) return;
    if (briefingKey === key) briefing = null;
  }
  renderDock();
}

function asOf(time, shown) {
  const at = new Date(time);
  return (shown && at < shown ? "As of " : "") + clock.format(at);
}

function renderDock() {
  const shownTime = eventSource()?.until ?? activeFrame?.time;
  const shown = shownTime ? new Date(shownTime) : null;
  const current = briefing?.briefing, attempt = briefing?.attempt;
  const overview = current?.overview;
  el("overview-empty").hidden = Boolean(overview);
  el("overview-title").textContent = overview?.title ?? "";
  el("overview-detail").textContent = overview?.detail ?? "";
  el("overview-detail").hidden = !overview?.detail;
  let note = current ? asOf(current.time, shown) : "";
  if (attempt?.status === "failed") note = "Program summary, Solar unavailable · " + note;
  el("overview-time").textContent = note;
  const counts = current?.aggregate?.by_type ?? [];
  el("overview-counts").replaceChildren(...COUNTED.flatMap(([type, label, field]) => {
    const value = counts.find(item => item.type === type)?.[field];
    if (!value) return [];
    const item = node("li");
    item.append(tag([label, CHANGES[type][1]]), node("b", "", number.format(value)));
    return [item];
  }));

  const developments = current?.developments ?? [];
  el("developments-section").hidden = developments.length === 0;
  el("developments").replaceChildren(...developments.map(item => {
    const entry = node("li");
    entry.append(changeHead(INSIGHTS[item.insight_type] ?? ["Change", "hold"], regionName(item.region)), node("strong", "", item.title));
    if (item.detail) entry.append(node("p", "secondary", item.detail));
    entry.append(node("p", "figures", figures(item)));
    return entry;
  }));

  const outlook = current?.outlook;
  el("outlook").hidden = !outlook;
  if (outlook) {
    const expired = outlook.expired || (shown && shown > new Date(outlook.valid_until));
    el("outlook-time").textContent = expired ? "Expired " + clock.format(new Date(outlook.valid_until)) : "From " + clock.format(new Date(outlook.time));
    el("outlook-tag").replaceWith(Object.assign(tag(expired ? ["No current outlook", "hold"] : DIRECTIONS[outlook.direction] ?? ["Outlook", "hold"]), {id: "outlook-tag"}));
    el("outlook-title").textContent = expired ? "" : outlook.title;
    el("outlook-detail").textContent = expired ? "" : outlook.detail;
    el("outlook-detail").hidden = expired || !outlook.detail;
    el("outlook-basis").textContent = expired ? "The last outlook covered " + clock.format(new Date(outlook.time)) + "–" + clock.format(new Date(outlook.valid_until)) + "."
      : "If " + outlook.assumption.charAt(0).toLowerCase() + outlook.assumption.slice(1) + ". Seoul-wide, trend based, not simulated.";
  }

  const changes = changeGroups(briefing?.events ?? []).slice(-SHOWN_CHANGES).reverse();
  el("analysis-history").replaceChildren(...changes.map(group => {
    const entry = node("li");
    entry.append(changeHead(CHANGES[group.type] ?? ["Change", "hold"], group.where, group.time), node("p", "secondary", group.detail));
    return entry;
  }));
  el("changes-empty").hidden = changes.length > 0;

  const newest = changes[0];
  el("analysis-status").textContent = overview ? clock.format(new Date(current.time)) + "  " + overview.title
    : newest ? newest.time + "  " + (CHANGES[newest.type]?.[0] ?? "Change") + " in " + newest.where
      : "Watching for major changes";
}

async function init() {
  try {
    const [configuration, base, city] = await Promise.all([api(root + "/setup"), api("/api/map"), api("/api/map/seoul")]);
    setup = configuration;
    const projection = setup.map;
    if (projection) {
      renderScale("rain-scale", projection.rain_legend, (value, index, length) => index === 0 ? ">0" : value + (index === length - 1 ? "+" : ""));
      renderScale("depth-scale", projection.depth_legend, (value, index, length) => index === 0 ? "<5" : value * 100 + (index === length - 1 ? "+" : ""));
      miniMap = makeMiniMap(city, projection.coordinates);
      miniMap();
      el("depth-key").hidden = mode === "model";
    }
    const select = el("scenario");
    select.replaceChildren(...setup.windows.map(item => new Option(item.title, item.id)));
    map = new SeoulMap(city, base.bounds, projection?.coordinates);
    api(root + "/model").then(metadata => map.ready.then(() => map.configureModel(metadata))).catch(() => {
      el("model-message").textContent = "Model layers are unavailable.";
    });
    await map.ready;
    map.setMode(mode);
    if (mode === "replay") loadReplay();
    await pollLive();
    setInterval(() => {
      if (!commandPending) pollLive();
      readBriefing();
    }, 1600);
  } catch (error) {
    el("map-status").textContent = error.message;
  }
}

init();
renderDock();
