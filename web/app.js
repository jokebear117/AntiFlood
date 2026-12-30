import {SeoulMap, makeMiniMap} from "./map.js?v=atlas3";
import {changeColors, rainColors, displayPalette} from "./map-palette.js";
import {notifications} from "./notifications.js?v=atlas2";
import {floodChange, domainChange} from "./flood-change.js?v=atlas3";

const el = id => document.getElementById(id);
const root = "/api/sfincs";
const numberRain = new Intl.NumberFormat("en", {maximumFractionDigits: 2});
const svgNS = "http://www.w3.org/2000/svg";
const clock = new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const date = new Intl.DateTimeFormat("en-US", {timeZone: "Asia/Seoul", month: "short", day: "numeric", year: "numeric"});

let mode = "simulation";
let setup, map, miniMap, changePalette, liveState, hasSaved = false;
let activeFrame, pendingFrame, frameRequest, viewVersion = 0;
let liveRequest, commandPending = false;
let replayId, replayFrames = [], replayIndex = 0, replayLoad = 0, playTimer = null, playVersion = 0;
const pollError = "Could not check the simulation. Retrying.";
let liveError = "", replayError = "";
const layersByMode = {simulation: "depth", replay: "depth"};
let showChange;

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

function waterLegend(frame, layer) {
  if (!setup?.map) return;
  const change = layer === "change";
  for (const button of document.querySelectorAll(".layer-choice button")) {
    button.setAttribute("aria-pressed", String(button.dataset.layer === layer));
    button.disabled = button.dataset.layer === "change" && !(frame?.interval && frame.scope);
  }
  const legacy = frame && !frame.scope;
  const units = el("map-unit");
  units.textContent = change ? "" : legacy ? "Model depth (cm)" : "Max depth (cm)";
  el("depth-scale").title = legacy ? "Full model area" : change
    ? "Change in flooded area per 30 m cell over 10 minutes" : "Maximum water depth in each 30 m cell";
  const bins = legacy ? [[0.001, [88, 199, 237]], ...setup.map.depth_legend] : setup.map.depth_legend;
  renderScale("depth-scale", change ? changePalette.legend : bins, (v, i, n) =>
    change ? ["Newly flooded", "Receded"][i] : v < 0.05 ? "<5" : v * 100 + (i === n - 1 ? "+" : "–" + bins[i + 1][0] * 100));
}

function renderFrame(frame, depth, rain, focusCode, analysis) {
  map?.setDepth(depth, activeFrame?.layer === "change" ? changePalette : null);
  miniMap?.(rain);
  document.querySelector(".rain-figure").hidden = !frame;
  document.querySelector(".clock").hidden = !frame && mode !== "replay";
  el("frame-time").textContent = frame ? clock.format(new Date(frame.time)) : "--:--";
  el("frame-date").textContent = frame ? date.format(new Date(frame.time)) + " KST" : "";
  el("rain-note").textContent = frame?.rain_mm ? "mm/h" : "No rain";
  document.querySelector(".rain-key").hidden = !frame?.rain_mm;
  el("rain-map").setAttribute("aria-label", frame ? "Modeled rainfall intensity in Seoul, " + clock.format(new Date(frame.time)) + " KST"
    : "No rainfall data");
  el("depth-key").hidden = !frame;
  el("gauge-value").textContent = frame ? numberRain.format(frame.rain_mm) + " mm / 10 min" : "";
  waterLegend(frame, activeFrame?.layer ?? "depth");
  showChange?.(frame, activeFrame, focusCode, analysis);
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
  if (map) renderFrame(null);
}

async function showFrame(source, id, index, info, focusCode) {
  if (!setup?.map || !map || mode !== (source === "live" ? "simulation" : "replay")) return;
  const path = [source, id, index].join("/");
  const metadata = info ?? replayFrames[index];
  const layer = metadata?.interval && metadata.scope ? layersByMode[mode] : "depth";
  const key = path + "/" + layer;
  if (!focusCode && pendingFrame === key) return;
  const pending = Boolean(pendingFrame);
  frameRequest?.abort();
  pendingFrame = null;
  if (activeFrame?.key === key) {
    if (focusCode) showChange.focus(focusCode);
    if (source === "replay" && (pending || replayError)) {
      replayError = "";
      renderTransport();
      renderStatus();
    }
    return;
  }
  const controller = frameRequest = new AbortController();
  pendingFrame = key;
  if (!activeFrame && source === "replay") {
    el("frame-date").textContent = "Loading saved maps…";
  }
  const url = root + "/" + path;
  // Switch the map and the region values together, including when scrubbing a pinned area.
  const assets = await Promise.allSettled([
    image(url + "/" + layer + ".png?v=seoul4", controller.signal),
    image(url + "/rain.png?v=seoul4", controller.signal),
    metadata?.city && metadata.interval ? api(root + "/" + source + "/" + id + "/analysis?interval=" + metadata.interval,
      {signal: controller.signal}) : null,
  ]);
  const [depth, rain, analysis] = assets.map(item => item.value);
  try {
    if (controller.signal.aborted) return;
    if (!metadata || !depth || !rain) {
      if (activeFrame) layersByMode[mode] = activeFrame.layer;
      if (source === "replay") {
        stopPlayback();
        renderTransport();
        if (!activeFrame) el("frame-date").textContent = "No interval loaded";
        replayError = "Could not read this interval. Select another interval to continue.";
      } else {
        liveError = "Could not read the latest interval. Retrying.";
      }
      renderStatus();
      return;
    }
    await map.ready;
    if (controller.signal.aborted) return;
    // A replay seek may jump across hours. Compare the adjacent records, never two arbitrary views.
    const sameRun = activeFrame?.source === source && activeFrame.id === id;
    const previous = source === "replay" ? replayFrames[index - 1] : sameRun ? activeFrame.info : null;
    const domainNet = sameRun && activeFrame.index === index ? activeFrame.domainNet : domainChange(metadata, previous);
    activeFrame = {key, source, id, index, layer, until: metadata.time, spinup: metadata.spinup, info: metadata, domainNet};
    renderFrame(metadata, depth, rain, focusCode, analysis);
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
  if (mode !== "simulation") {
    text.textContent = replayError;
    text.toggleAttribute("data-error", Boolean(replayError));
    return;
  }
  const selected = visibleSimulation();
  const done = selected?.done ?? 0;
  const total = selected?.total;
  const saving = running && total && done >= total;
  const idle = !running && !selected?.frame;
  const ready = setup?.available && !commandPending;
  const scenario = setup?.windows.find(w => w.id === el("scenario").value);
  el("scenario").disabled = !ready || running;
  el("scenario").hidden = idle;
  el("scenario").title = scenario?.title ?? "";
  el("simulation-controls").classList.toggle("long-name", (scenario?.title.length ?? 0) > 22);
  el("scenarios").hidden = !idle;
  el("scenarios").disabled = !ready;
  for (const option of el("scenarios").elements) option.checked = option.value === el("scenario").value;
  el("simulation-controls").classList.toggle("choosing", idle);
  const period = el("scenario-period");
  period.hidden = !idle || !scenario;
  if (!period.hidden) {
    const stamp = value => date.format(new Date(value)) + "  " + clock.format(new Date(value));
    period.textContent = stamp(scenario.start) + " – " + stamp(scenario.end) + " KST";
  }
  el("open-saved").hidden = !idle || !hasSaved;
  document.querySelector(".time-strip").hidden = idle;
  el("simulation-progress").hidden = idle;
  const progress = el("progress");
  if (running && total == null) progress.removeAttribute("value");
  else progress.value = total ? done / total : 0;
  const percent = total ? Math.floor(done / total * 100) : 0;
  el("progress-label").textContent = total ? (done && percent === 0 ? "<1%" : percent + "%") : "";
  progress.title = total ? done + " / " + total + " intervals" : "";
  const labels = {stopped: selected?.frame?.spinup ? "Stopped during warm-up" : "Stopped",
    completed: "Saved to Replay", interrupted: "Interrupted", failed: "Failed",
    stopping: "Stopping after this interval", paused: selected?.frame?.spinup ? "Warm-up paused" : "Paused"};
  const current = !total ? "Preparing model…" : saving ? "Saving to Replay…" :
    selected?.frame?.spinup ? "Model warm-up" : "Simulating";
  el("run-status").textContent = labels[selected?.status] || (running ? current : "");
  text.textContent = liveError || (selected?.status === "failed" ? "Simulation failed. Check the run log."
    : idle && labels[selected?.status] ? labels[selected.status] :
      setup && !setup.available ? "Simulation unavailable. Check the model and engine." : "");
  text.toggleAttribute("data-error", Boolean(liveError || selected?.status === "failed"));
  el("run").hidden = running;
  el("run").disabled = !ready;
  el("run").textContent = idle ? "Run simulation" : "Run again";
  const paused = liveState?.status === "paused";
  el("pause").hidden = !running || paused || liveState?.status === "stopping" || Boolean(saving);
  el("pause").disabled = commandPending;
  el("resume").hidden = !paused;
  el("resume").disabled = commandPending;
  el("stop").hidden = !running;
  el("stop").disabled = Boolean(saving) || liveState?.status === "stopping" || commandPending;
}

function visibleSimulation() {
  return !liveState?.window || el("scenario").value === liveState.window ? liveState : null;
}

function applyLive(state) {
  const previous = liveState;
  liveState = state;
  if (state.status === "completed") hasSaved = true;
  if (state.window && (activeLive(state.status) || state.id !== previous?.id)) el("scenario").value = state.window;
  if (mode !== "simulation") {
    if (mode === "replay" && previous && previous.status !== state.status && state.status === "completed") loadReplay(true);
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
    if (!request.signal.aborted) {
      if (liveError === pollError) liveError = "";
      applyLive(state);
    }
  } catch {
    if (!request.signal.aborted && !commandPending && mode === "simulation") {
      liveError = pollError;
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
  timeHint.hidden = true;
  const axis = el("time-axis");
  svg.replaceChildren();
  axis.replaceChildren();
  el("cursor").hidden = !replayFrames.length;
  if (!replayFrames.length) return;
  const high = Math.max(1, Math.ceil(Math.max(...replayFrames.map(frame => frame.rain_mm)) / 5) * 5);
  const last = replayFrames.length - 1;
  const width = 900 / replayFrames.length;
  const step = Math.max(1, Math.ceil(last / 36));
  // Range thumb and marks share the first and last bin centers, including short recordings.
  el("timeline").parentElement.style.setProperty("--inset", 50 / replayFrames.length + "%");
  replayFrames.forEach((frame, index) => {
    const stamp = clock.format(new Date(frame.time));
    const hour = Number(stamp.slice(0, 2));
    const position = last ? index / last : .5;
    if (index === 0 || index === last || (stamp.endsWith(":00") && hour % step === 0 && position > .1 && position < .9)) {
      const tick = node("span");
      tick.textContent = stamp;
      tick.style.left = position * 100 + "%";
      axis.append(tick);
    }
    if (!frame.rain_mm) return;
    const height = frame.rain_mm * 48 / high;
    const bar = document.createElementNS(svgNS, "rect");
    bar.setAttribute("x", (index + .08) * width);
    bar.setAttribute("y", 48 - height);
    bar.setAttribute("width", .84 * width);
    bar.setAttribute("height", height);
    svg.append(bar);
  });
}

function setPlaybackButton(playing) {
  const play = el("play");
  play.title = playing ? "Pause" : "Play";
  play.setAttribute("aria-label", play.title);
  play.classList.toggle("playing", playing);
}

function renderTransport() {
  const slider = el("timeline");
  slider.max = Math.max(0, replayFrames.length - 1);
  slider.value = replayIndex;
  el("jump-time").value = replayIndex;
  slider.disabled = replayFrames.length < 2;
  const time = replayFrames[replayIndex]?.time;
  slider.setAttribute("aria-valuetext", time ? date.format(new Date(time)) + " " + clock.format(new Date(time)) + " KST" : "No interval");
  el("cursor").style.left = (replayIndex + .5) * 100 / Math.max(1, replayFrames.length) + "%";
  el("previous").disabled = replayIndex <= 0;
  el("next").disabled = replayIndex >= replayFrames.length - 1;
  el("play").disabled = replayFrames.length < 2;
  setPlaybackButton(playTimer !== null);
}

async function seekReplay(index) {
  if (mode !== "replay" || index < 0 || index >= replayFrames.length) return;
  await showFrame("replay", replayId, index);
}

function stopPlayback() {
  if (playTimer !== null) {
    clearTimeout(playTimer);
    // A click during a pending playback request must freeze the visible time.
    if (pendingFrame && activeFrame?.source === "replay") {
      frameRequest?.abort();
      pendingFrame = null;
    }
  }
  playTimer = null;
  playVersion++;
  setPlaybackButton(false);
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

function renderTimePicker() {
  const select = el("jump-time");
  select.hidden = mode !== "replay" || replayFrames.length < 2;
  // Retrospective shortcuts are derived from this recording alone. Never used by Simulation.
  const peaks = el("peaks");
  peaks.hidden = true;
  peaks.replaceChildren(new Option("Peaks", ""));
  peaks.options[0].disabled = true;
  if (!select.hidden) {
    for (const [name, field] of [["Seoul flooded area", "flooded_m2"], ["New flooding in Seoul", "new_m2"],
                                ["Receded area in Seoul", "receded_m2"], ["Station rainfall", null]]) {
      const values = replayFrames.map(f => field ? f.city?.[field] : f.rain_mm);
      if (!values.every(Number.isFinite)) continue;
      const maximum = Math.max(...values);
      if (maximum <= 0) continue;
      const index = values.indexOf(maximum);
      const at = new Date(replayFrames[index].time);
      const label = name + " · " + date.format(at) + " " + clock.format(at) + " KST";
      peaks.add(new Option(label, index));
    }
    peaks.selectedIndex = 0;
    peaks.hidden = peaks.options.length === 1;
  }
  select.replaceChildren(...replayFrames.map(({time}, index) => {
    const at = new Date(time);
    return new Option(date.format(at) + "  " + clock.format(at) + " KST", index);
  }));
  select.value = replayIndex;
}

async function openReplay(id, view) {
  const load = ++replayLoad;
  stopPlayback();
  clearFrame();
  replayId = id;
  replayIndex = 0;
  replayFrames = [];
  renderTimePicker();
  el("solar-sample").checked = Boolean(el("saved-run").selectedOptions[0]?.dataset.sample);
  replayError = "";
  renderTransport();
  renderBars();
  if (!id) return;
  try {
    const frames = await api(root + "/replay/" + id);
    if (mode !== "replay" || load !== replayLoad) return;
    replayFrames = frames;
    renderTimePicker();
    if (!frames.length) replayError = "This simulation has no completed intervals.";
    else if (view) {
      // A notebook link identifies an exact stored time in KST, not a frame
      // offset. Live runs can include a different number of warm-up intervals.
      const time = Date.parse(view.get("at") + ":00+09:00");
      const index = frames.findIndex(frame => Date.parse(frame.time) === time);
      if (index < 0) replayError = "This time is unavailable. Select a time below.";
      else {
        layersByMode.replay = view.get("layer") === "change" ? "change" : "depth";
        const code = view.get("dong");
        await showFrame("replay", id, index, frames[index], code);
      }
    } else await seekReplay(0);
    if (mode !== "replay" || load !== replayLoad) return;
    renderBars();
    renderTransport();
    renderStatus();
  } catch (error) {
    if (mode !== "replay" || load !== replayLoad) return;
    replayError = error.message;
    renderStatus();
  }
}

async function loadReplay(keepFrame = false, view = null) {
  const version = viewVersion;
  try {
    const runs = await api(root + "/replay");
    if (version !== viewVersion) return;
    const select = el("saved-run");
    select.replaceChildren(...runs.map(run => {
      const title = run.created ? run.title + " (" + date.format(new Date(run.created)) + ", "
        + clock.format(new Date(run.created)) + " KST)" : run.title;
      const option = new Option(title, run.id);
      if (run.solar_sample) option.dataset.sample = run.has_briefing ? "optional" : "only";
      return option;
    }));
    select.disabled = runs.length === 0;
    if (view && runs.length) {
      select.value = view.get("replay");
      if (!select.value) {
        replayError = "Saved simulation unavailable. Choose a recording.";
        renderStatus();
        return;
      }
      await openReplay(select.value, view);
      return;
    }
    const selected = runs.find(run => run.id === replayId);
    if (selected) select.value = selected.id;
    if (selected && replayFrames.length) {
      if (!keepFrame) {
        renderTimePicker();
        renderTransport();
        await seekReplay(replayIndex);
      }
      return;
    }
    if (runs.length) await openReplay(select.value);
    else {
      await openReplay("");
      replayError = "No saved runs. Complete a simulation to replay it here.";
      renderStatus();
    }
  } catch (error) {
    if (version !== viewVersion) return;
    replayError = error.message;
    renderStatus();
  }
}

const tabs = [...document.querySelectorAll("[data-mode]")];

for (const button of document.querySelectorAll(".layer-choice button")) {
  button.onclick = () => {
    if (!activeFrame || button.dataset.layer === layersByMode[mode]) return;
    stopPlayback();
    layersByMode[mode] = button.dataset.layer;
    if (mode === "replay") seekReplay(replayIndex);
    else if (liveState?.frame) showFrame("live", liveState.id, liveState.frame.index, liveState.frame);
  };
}

function changeMode(next, tab) {
  if (next === mode) return;
  const outline = next === "model" ? map?.dong : null;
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
  el("simulation-progress").hidden = true;
  document.querySelector(".time-strip").hidden = mode !== "replay";
  el("replay-select").hidden = mode !== "replay";
  el("replay-controls").hidden = mode !== "replay";
  el("jump-time").hidden = true;
  el("peaks").hidden = true;
  el("analysis").open = false;
  el("more-stats").open = false;
  document.querySelector(".panel").scrollTop = 0;
  replayLoad++;
  if (map) map.ready.then(() => { if (mode === next) map.setMode(mode, outline); });
  readBriefing();
  if (!setup) return;
  if (simulation) {
    renderStatus();
    if (liveState) applyLive(liveState);
    else pollLive();
  } else if (!modelMode) {
    renderStatus();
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
el("peaks").onchange = event => {
  const peaks = event.currentTarget;
  if (!peaks.value || mode !== "replay") return;
  const index = Number(peaks.value);
  peaks.selectedIndex = 0;
  stopPlayback();
  seekReplay(index);
};
el("open-saved").onclick = () => {
  el("replay-tab").focus();
  el("replay-tab").click();
};
el("stop").onclick = () => command("/live/stop");
el("pause").onclick = () => command("/live/pause");
el("resume").onclick = () => command("/live/resume");
el("scenarios").onchange = event => {
  el("scenario").value = event.target.value;
  el("scenario").onchange();
};
el("scenario").onchange = () => {
  liveError = "";
  clearFrame();
  if (liveState) applyLive(liveState);
};
el("saved-run").onchange = event => openReplay(event.target.value);
el("solar-sample").onchange = () => {
  briefingFrame = null;
  readBriefing();
};
el("jump-time").onchange = el("timeline").oninput = event => {
  const index = Number(event.target.value);
  stopPlayback();
  seekReplay(index);
};
const timeHint = el("time-hint");
el("timeline").onpointermove = event => {
  if (replayFrames.length < 2) return;
  const box = event.currentTarget.parentElement.getBoundingClientRect();
  const x = Math.max(0, Math.min(box.width, event.clientX - box.left));
  const i = Math.min(replayFrames.length - 1, Math.floor(x / box.width * replayFrames.length));
  const frame = replayFrames[i];
  const at = new Date(frame.time);
  timeHint.textContent = date.format(at) + " " + clock.format(at) + "  ·  " + numberRain.format(frame.rain_mm) + " mm";
  timeHint.hidden = false;
  const half = timeHint.offsetWidth / 2;
  timeHint.style.left = Math.max(half, Math.min(box.width - half, x)) + "px";
};
el("timeline").onpointerleave = () => { timeHint.hidden = true; };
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
let previewBriefing = () => {};
const dock = el("analysis");
const noticeList = document.querySelector(".dock-log");
const dockArea = dock.closest(".dock");
function node(tag, className) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  return item;
}

function renderNotices(cards) {
  const list = el("notifications");
  const target = activeFrame;
  list.replaceChildren();
  for (const card of cards) {
    const {key, title, time, body, minutes, since} = card;
    const item = node("li", "notice");
    item.dataset.key = key;
    const canLocate = target?.info?.city && target.info.interval && /^\d{10}$/.test(key)
      && Date.parse(time) === Date.parse(target.until);
    const heading = node(canLocate ? "button" : "h3");
    heading.textContent = title.replace(/^Solar 선택 · /, "");
    if (canLocate) {
      heading.type = "button";
      heading.title = minutes > 10 ? minutes + "분 추세와 최근 10분 변화 보기" : "이 동의 10분 변화 보기";
      heading.onclick = () => {
        if (target.id !== activeFrame?.id || target.until !== activeFrame.until) return;
        stopPlayback();
        dock.open = false;
        dock.querySelector("summary").focus({preventScroll: true});
        layersByMode[mode] = "change";
        showFrame(target.source, target.id, target.index, target.info, key);
      };
    }
    item.append(heading);
    if (card.solar) {
      const note = node("span", "solar-credit");
      note.textContent = since ? "Solar " + since + " 선택" : "Solar 선택";
      note.title = el("notice-origin").textContent + " · 지역과 근거 선택";
      item.append(note);
    }
    if (Date.parse(time) !== Date.parse(target.until)) {
      const stamp = node("time");
      stamp.dateTime = time;
      stamp.textContent = clock.format(new Date(time));
      item.append(stamp);
    }
    const message = node("p");
    message.textContent = body.replace(/(\d)(mm|㎡|㎜)/g, "$1\u00a0$2");
    item.append(message);
    list.append(item);
  }
}

el("more-stats").ontoggle = event => {
  if (event.target.open) stopPlayback();
};

dock.ontoggle = () => {
  if (dock.open) {
    noticeList.scrollTop = 0;
    stopPlayback();
    el("more-stats").open = false;
  }
};

async function readBriefing() {
  const target = activeFrame;
  const available = target?.source === "replay" && !!el("saved-run").selectedOptions[0]?.dataset.sample;
  el("sample-control").hidden = !available || el("saved-run").selectedOptions[0].dataset.sample !== "optional";
  const sample = available && el("solar-sample").checked;
  // A live analysis arrives after its interval, so the live key also turns over every few seconds.
  const key = target ? [target.source, target.id, target.until, sample,
    target.source === "live" ? Math.floor(Date.now() / 1600) : ""].join("|") : mode;
  if (key === briefingKey) return;
  briefingKey = key;
  briefingRequest?.abort();
  // A live refresh can keep its contents only while the displayed interval is unchanged.
  const sameTime = target && briefingFrame && target.id === briefingFrame.id &&
    target.source === briefingFrame.source && target.until === briefingFrame.until;
  if (!sameTime) {
    briefingFrame = null;
    renderDock(null, "loading");
    noticeList.scrollTop = 0;
    if (!target || target.spinup) return;
  }
  const request = briefingRequest = new AbortController();
  const query = "?until=" + encodeURIComponent(target.until) + (sample ? "&solar_sample=true" : "");
  let result;
  try {
    result = await api(root + "/" + target.source + "/" + target.id + "/briefing" + query, {signal: request.signal});
  } catch {
    if (request.signal.aborted || briefingKey !== key) return;
    renderDock(null, "error");
    return;
  }
  if (request.signal.aborted || briefingKey !== key) return;
  briefingFrame = target;
  renderDock(result);
}

function renderDock(briefing, state) {
  const cards = notifications(briefing, activeFrame?.until);
  const primary = cards[0];
  const replay = activeFrame?.source === "replay";
  const pending = !replay && Boolean(briefing?.pending);
  const failed = ["failed", "timeout", "invalid"].includes(briefing?.notices?.attempt);
  const recorded = briefing?.solar_sample || briefing?.derived ? "Solar 재분석" : "Solar 기록";
  dock.classList.toggle("has-notices", Boolean(primary));
  dock.setAttribute("aria-busy", String(pending || state === "loading"));
  // Keep the recorded list intact. A notice for a different neighborhood
  // should never appear to describe the area being inspected.
  previewBriefing = code => {
    const local = code && cards.find(card => card.key === code);
    const preview = code ? local || cards.find(card => card.key === "city") : primary;
    const picked = preview?.solar;
    dock.classList.toggle("solar", Boolean(picked));
    el("notice-origin").title = picked ? "Solar가 이 지역과 근거를 선택했습니다" : "규칙 분석";
    el("notice-origin").textContent = picked ? (replay ? recorded : "Solar 선택")
      : code && primary && !local ? "서울 전체 브리핑" : "상황 브리핑";
    el("analysis-status").textContent = preview?.title.replace(/^Solar 선택 · /, "")
      ?? (primary ? "" : pending ? "분석 중…" : state === "error" ? "브리핑을 불러올 수 없습니다"
        : state === "loading" ? "불러오는 중…" : "새 알림 없음");
  };
  previewBriefing(map?.dong?.feature.properties.code);
  el("analysis-source").textContent = pending && primary ? "추가 분석 중" : failed && !replay
    ? (primary?.solar ? "이전 선택 유지" : "규칙 분석") : "";
  const empty = !primary && !pending && !state && el("sample-control").hidden;
  dockArea.hidden = !activeFrame || activeFrame.spinup || empty || (state === "loading" && !dock.open);
  if (dockArea.hidden && state !== "loading") dock.open = false;
  renderNotices(cards);
  showChange?.evidence(primary);
}

async function init() {
  try {
    const query = new URLSearchParams(location.search);
    const view = query.has("replay") && query.has("at") ? query : null;
    if (view) changeMode("replay", el("replay-tab"));
    const [configuration, base, city] = await Promise.all([api(root + "/setup"), api("/api/map"), api("/api/map/seoul")]);
    setup = configuration;
    const projection = setup.map;
    if (projection) {
      changePalette = displayPalette(projection.change_legend, changeColors);
      ["--new", "--receded"].forEach((key, i) =>
        document.documentElement.style.setProperty(key, "rgb(" + changeColors[i].join(" ") + ")"));
      const rain = displayPalette(projection.rain_legend, rainColors);
      renderScale("rain-scale", rain.legend, (value, index, length) => index === 0 ? ">0" : value + (index === length - 1 ? "+" : ""));
      waterLegend(null, "depth");
      miniMap = makeMiniMap(city, projection.coordinates, rain);
      miniMap();

    }
    const select = el("scenario");
    select.replaceChildren(...setup.windows.map(item => new Option(item.title, item.id)));
    for (const item of setup.windows) {
      const label = node("label");
      const radio = node("input");
      radio.type = "radio";
      radio.name = "rainfall";
      radio.value = item.id;
      label.append(radio, item.title);
      el("scenarios").append(label);
    }
    map = new SeoulMap(city, base, projection?.coordinates);
    map.onBoundary = feature => {
      miniMap?.outline(feature);
      previewBriefing(feature?.properties.code);
    };
    showChange = floodChange(map, api, root, code => {
      stopPlayback();
      layersByMode[mode] = "change";
      const {source, id, index, info} = activeFrame;
      showFrame(source, id, index, info, code);
    }, () => {
      stopPlayback();
      dock.open = false;
    });
    api(root + "/model").then(metadata => map.ready.then(() => map.configureModel(metadata))).catch(() => {
      el("model-message").textContent = "Model layers are unavailable.";
    });
    await map.ready;
    map.setMode(mode);
    if (mode === "replay") loadReplay(false, view);
    else api(root + "/replay").then(runs => {
      hasSaved = runs.length > 0;
      if (mode === "simulation") renderStatus();
    }).catch(() => {}); // An unavailable archive must not block a new run.
    await pollLive();
    if (mode === "simulation") renderStatus();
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
