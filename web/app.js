import {SeoulMap, makeMiniMap} from "./map.js";
import {notifications} from "./notifications.js?v=agent1";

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
  if (activeFrame?.key === key || pendingFrame === key) return;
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
    activeFrame = {key, source, id, index, until: metadata.time, spinup: metadata.spinup};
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

let briefingFrame, briefingKey = "", briefingRequest;
const dock = el("analysis");
const noticeList = document.querySelector(".dock-log");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const arrival = {id: "notice", duration: 430, easing: "cubic-bezier(.21,.96,.27,1.14)"};
const refresh = {id: "notice", duration: 190, easing: "ease-out"};
const fade = {opacity: [.65, 1]};

function node(tag, className) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  return item;
}

function updateNotice(item, {title, time, body}, updating) {
  if (!item.firstChild) item.append(node("h3"), node("time"), node("p"));
  const [heading, stamp, message] = item.children;
  // Bind each area to its unit even when the browser wraps East Asian symbols.
  const text = body.replace(/(\d)([㎡㎜])/g, "$1\u2060$2");
  for (const [part, value] of [[heading, title], [message, text]]) {
    if (part.textContent === value) continue;
    part.textContent = value;
    if (updating) part.animate(fade, refresh);
  }
  if (stamp.dateTime !== time) {
    stamp.dateTime = time;
    stamp.textContent = clock.format(new Date(time));
  }
}

function renderNotices(cards, animate) {
  const list = el("notifications");
  const first = list.firstElementChild;
  const existing = new Map([...list.children].map(item => [item.dataset.key, item]));
  const moving = animate && dock.open;
  const positions = new Map();
  const height = moving && noticeList.offsetHeight;
  const atEnd = moving && noticeList.scrollTop > 0 &&
    noticeList.scrollTop + noticeList.clientHeight >= noticeList.scrollHeight - 1;
  if (moving) {
    for (const item of existing.values()) positions.set(item, item.offsetTop - noticeList.scrollTop);
  }
  cards.forEach((card, i) => {
    const item = existing.get(card.key) ?? node("li", "notice");
    existing.delete(card.key);
    item.dataset.key = card.key;
    updateNotice(item, card, moving && positions.has(item));
    if (list.children[i] !== item) list.insertBefore(item, list.children[i] ?? null);
  });
  for (const item of existing.values()) item.remove();
  if (!moving) return;

  // Lay out the final stack once. Surviving cards slide from their former positions
  // while incoming ones settle into the space above them. Never retain outgoing text.
  fitNotices();
  const nextHeight = noticeList.offsetHeight;
  if (atEnd) noticeList.scrollTop = noticeList.scrollHeight;
  for (const item of list.children) {
    const top = item.offsetTop - noticeList.scrollTop;
    const from = positions.get(item);
    // If two cards trade places, bring the promoted one in over the top edge.
    const promoted = item === list.firstElementChild && first !== item && first?.isConnected;
    if (from == null || promoted) {
      if (top >= nextHeight || top + item.offsetHeight <= 0) continue;
      const start = top <= 0 ? "translateY(-100%) scale(.97)" : "translateY(-24px) scale(.955)";
      item.animate({transform: [start, "none"], opacity: [0, 1], zIndex: [-1, -1]},
        {...arrival, delay: Math.min(45, Math.max(0, top * .2)), fill: "backwards"});
    } else if (Math.abs(from - top) > 1) {
      item.animate({transform: ["translateY(" + (from - top) + "px)", "none"]}, arrival);
    }
  }
  if (height !== nextHeight) {
    noticeList.animate({height: [height + "px", nextHeight + "px"],
      marginTop: [height ? "9px" : "0", nextHeight ? "9px" : "0"]}, arrival);
  }
}

// Fit whole cards at the top of the stack.
function fitNotices() {
  if (!dock.open) return;
  const style = getComputedStyle(noticeList);
  const limit = parseFloat(style.maxHeight);
  const inset = parseFloat(style.paddingBottom);
  let bottom = 0;
  for (const card of noticeList.querySelectorAll(".notice")) {
    const next = card.offsetTop + card.offsetHeight + inset;
    if (next > limit) break;
    bottom = next;
  }
  noticeList.style.height = bottom ? bottom + "px" : "";
}
const sizes = new ResizeObserver(fitNotices);
sizes.observe(el("notifications"));
window.addEventListener("resize", fitNotices);

let previewTimer;
function dismissPreview() {
  clearTimeout(previewTimer);
  dock.classList.remove("presenting");
}

dock.ontoggle = event => {
  if (event.target.open) {
    dismissPreview();
    fitNotices();
    noticeList.scrollTop = 0;
  }
};

async function readBriefing() {
  const target = activeFrame;
  // A live analysis arrives after its interval, so the live key also turns over every few seconds.
  const key = target ? [target.source, target.id, target.until,
    target.source === "live" ? Math.floor(Date.now() / 1600) : ""].join("|") : mode;
  if (key === briefingKey) return;
  briefingKey = key;
  briefingRequest?.abort();
  // Don't empty and recreate the stack between consecutive frames. Rewinds, seeks
  // and run changes must discard prior content immediately, even before the fetch.
  const follows = target && briefingFrame && target.id === briefingFrame.id &&
    target.source === briefingFrame.source && Date.parse(target.until) >= Date.parse(briefingFrame.until) &&
    target.index >= briefingFrame.index &&
    (target.source === "live" || target.index === briefingFrame.index + 1);
  if (!follows) {
    briefingFrame = null;
    renderDock();
    noticeList.scrollTop = 0;
    if (!target) return;
  }
  const request = briefingRequest = new AbortController();
  const query = "?until=" + encodeURIComponent(target.until);
  let result;
  try {
    result = await api(root + "/" + target.source + "/" + target.id + "/briefing" + query, {signal: request.signal});
  } catch {
    if (request.signal.aborted) return;
  }
  if (request.signal.aborted || briefingKey !== key) return;
  briefingFrame = target;
  renderDock(result, follows && !reducedMotion.matches && !el("timeline").matches(":active"));
}

function renderDock(briefing, animate = false) {
  for (const effect of dock.getAnimations({subtree: true})) {
    if (effect.id === "notice") effect.cancel();
  }
  const cards = notifications(briefing, activeFrame?.until);
  const primary = cards[0];
  const priorKey = el("notifications").firstElementChild?.dataset.key;
  const leadChanged = primary && primary.key !== priorKey;
  renderNotices(cards, animate);
  const replay = activeFrame?.source === "replay";
  const view = briefing?.notices;
  const pending = !replay && Boolean(briefing?.pending);
  const recorded = view?.sample === "reanalysis" && view.source === "solar";
  const source = replay
    ? recorded ? "Solar 재분석 기록" : view?.source === "program" ? "규칙 분석 기록" : "저장된 분석"
    : pending ? "Solar 분석 중" : view?.source === "solar" ? "Solar 실시간 분석" : "규칙 분석";
  const status = pending ? "새로운 변화를 분석하고 있습니다" : "현재 알림이 없습니다";
  el("analysis-source").textContent = primary || pending ? source : status;
  const label = el("analysis-status");
  const title = primary?.title ?? status;
  const preview = el("analysis-preview");
  if (!animate || !primary || dock.open) dismissPreview();
  const presenting = dock.classList.contains("presenting");
  const text = el("notifications").querySelector("p")?.textContent ?? "";
  if (preview.textContent !== text) {
    // A second arrival can change the line count while the banner is still visible.
    const height = presenting && preview.offsetHeight;
    preview.textContent = text;
    if (presenting) {
      preview.animate({
        height: [height + "px", preview.offsetHeight + "px"],
        opacity: leadChanged ? [0, 1] : fade.opacity,
      }, leadChanged ? arrival : refresh);
    }
  }
  if (animate && !dock.open && primary && (leadChanged || label.textContent !== title)) {
    const roll = {opacity: [0, 1], transform: ["translateY(-12px)", "none"]};
    const timing = leadChanged ? {...arrival, delay: priorKey ? 0 : 138, fill: "backwards"} : refresh;
    label.animate(leadChanged ? roll : fade, timing);
    if (leadChanged) {
      el("analysis-time").animate(roll, timing);
      if (!presenting) {
        dock.animate({translate: ["0 0", "0 -5px", "0 0"], scale: [1, 1.018, 1], offset: [0, .32, 1]},
          {id: "notice", duration: 460, easing: "ease-out"});
      }
      dock.classList.add("presenting");
      clearTimeout(previewTimer);
      previewTimer = setTimeout(dismissPreview, 3000);
    }
  }
  label.textContent = title;
  const stamp = el("analysis-time");
  stamp.textContent = primary ? (replay ? "기록 " : "") + clock.format(new Date(primary.time)) : "";
  stamp.dateTime = primary?.time ?? "";
  dock.setAttribute("aria-busy", pending);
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
