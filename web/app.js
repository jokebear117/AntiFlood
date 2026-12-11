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
  readEvents();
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
  readEvents();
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

const solarSessions = new Map();
const solarStatus = {completed: "Analysis completed", failed: "Analysis unavailable", cancelled: "Analysis stopped"};
const SHOWN_EVENTS = 50;
let dockEvents = [], eventsKey = "", eventsRequest;

function solarText(text) {
  return String(text ?? "").replace(/[·ㆍ・]/g, ",").replace(/[–—]/g, "-");
}

function area(m2) {
  return m2 >= 1e6 ? number.format(m2 / 1e6) + " km²" : number.format(Math.round(m2)) + " m²";
}

const EVENT_TITLES = {
  rapid_growth: ["Flooding grew fast in ", "neighborhoods", "change_30min_m2"],
  growth_after_rain_decline: ["Flooding kept growing after rain eased in ", "neighborhoods", "change_30min_m2"],
  new_flooding: ["New flooding in ", "neighborhoods", "new_m2"],
};

function regionName(region) {
  return placeName(region.name) + ", " + placeName(region.district);
}

function eventDetail(event) {
  const v = event.evidence;
  return {
    rapid_growth: "+" + area(v.change_30min_m2) + " in 30 min, " + area(v.flooded_m2) + " flooded now",
    growth_after_rain_decline: "+" + area(v.change_30min_m2) + " in 30 min. Rainfall " + number.format(v.rain_30min_mm)
      + " mm in the last 30 min, " + number.format(v.rain_previous_30min_mm) + " mm in the 30 min before",
    new_flooding: area(v.new_m2) + " flooded that was dry 10 min earlier",
    spatial_shift: Math.round(v.jaccard * 100) + "% of the flooded area is shared with 10 min earlier. "
      + area(v.new_m2) + " newly flooded, " + area(v.receded_m2) + " dried",
  }[event.query] ?? "";
}

// One entry per interval and query: a burst over many neighborhoods is one change, listed by its largest cases.
function eventGroups(events) {
  const groups = new Map();
  for (const event of events) {
    const key = event.time + "|" + event.query;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  return [...groups.values()].map(items => {
    const first = items[0];
    if (first.query === "spatial_shift") return {time: first.time, title: "Flood pattern changed across Seoul", detail: eventDetail(first)};
    const [prefix, plural, measure] = EVENT_TITLES[first.query] ?? ["Change detected in ", "neighborhoods", "flooded_m2"];
    if (items.length === 1) return {time: first.time, title: prefix + regionName(first.region), detail: eventDetail(first)};
    const largest = [...items].sort((a, b) => b.evidence[measure] - a.evidence[measure]).slice(0, 3);
    return {time: first.time, title: prefix + items.length + " " + plural,
      detail: "Largest: " + largest.map(item => regionName(item.region) + " (" + area(item.evidence[measure]) + ")").join(", ")};
  });
}

function whenText(time) {
  const when = new Date(time);
  return date.format(when) + " " + clock.format(when) + " KST";
}

function eventSource() {
  if (mode === "simulation") {
    const selected = visibleSimulation();
    return selected?.id && selected.done ? {source: "live", id: selected.id, key: selected.done} : null;
  }
  const frame = mode === "replay" ? replayFrames[replayIndex] : null;
  return frame && replayId && activeFrame ? {source: "replay", id: replayId, until: frame.time} : null;
}

async function readEvents() {
  const target = eventSource();
  const key = target ? [target.source, target.id, target.until ?? target.key].join("|") : mode;
  if (key === eventsKey) return;
  eventsKey = key;
  eventsRequest?.abort();
  if (!target) {
    dockEvents = [];
    renderDock();
    return;
  }
  const request = eventsRequest = new AbortController();
  const query = target.until ? "?until=" + encodeURIComponent(target.until) : "";
  try {
    const events = await api(root + "/" + target.source + "/" + target.id + "/events" + query, {signal: request.signal});
    if (eventsKey === key) dockEvents = events;
  } catch {
    if (request.signal.aborted) return;
    if (eventsKey === key) dockEvents = [];
  }
  renderDock();
}

function renderDock() {
  const log = el("solar-history");
  log.replaceChildren();
  const groups = eventGroups(dockEvents);
  for (const group of groups.slice(-SHOWN_EVENTS).reverse()) {
    const entry = document.createElement("li");
    const time = document.createElement("time");
    time.dateTime = new Date(group.time).toISOString();
    time.textContent = whenText(group.time);
    const line = document.createElement("p");
    line.className = "secondary";
    line.textContent = group.detail;
    entry.append(time, group.title, line);
    log.append(entry);
  }
  if (groups.length > SHOWN_EVENTS) {
    const more = document.createElement("li");
    more.className = "secondary";
    more.textContent = "Showing the latest " + SHOWN_EVENTS + " of " + groups.length + " detected changes.";
    log.append(more);
  }
  for (const item of [...solarSessions.values()].reverse()) {
    const detail = solarText(item.answer) || solarStatus[item.status] || "Analysis in progress";
    const entry = document.createElement("li");
    const time = document.createElement("time");
    const when = new Date((item.finished_at ?? item.started_at) * 1000);
    time.dateTime = when.toISOString();
    time.textContent = whenText(when);
    entry.append(time, detail);
    for (const experiment of item.experiments ?? []) {
      const description = {completed: "Scenario completed", failed: "Scenario failed", cancelled: "Scenario stopped",
        queued: "Scenario queued", running: "Scenario calculating"}[experiment.status];
      if (!description) continue;
      const line = document.createElement("p");
      line.textContent = experiment.status === "running" && experiment.progress > 0
        ? description + " (" + Math.floor(experiment.progress * 100) + "%)" : description;
      entry.append(line);
    }
    log.append(entry);
  }
  const latest = groups.at(-1);
  const session = [...solarSessions.values()].at(-1);
  el("solar-status").textContent = latest ? clock.format(new Date(latest.time)) + "  " + latest.title
    : session ? solarStatus[session.status] ? solarText(session.answer) || solarStatus[session.status] : "Analysis in progress"
    : "Nothing detected yet";
  el("solar-empty").hidden = Boolean(dockEvents.length || solarSessions.size);
}

async function readSolar() {
  try {
    const history = await api("/api/research/history");
    for (const item of history) solarSessions.set(item.id, item);
  } catch {
    // Solar is optional; detected changes still show without it.
  }
  renderDock();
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
    setInterval(() => { if (!commandPending) pollLive(); }, 1600);
  } catch (error) {
    el("map-status").textContent = error.message;
  }
}

init();
readSolar();
setInterval(readSolar, 8000);
