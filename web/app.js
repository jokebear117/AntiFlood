const el = (id) => document.getElementById(id);
// Interface colors come from the stylesheet when it defines them; data ramps stay server-defined.
const rootStyle = getComputedStyle(document.documentElement);
const token = (name, fallback) => rootStyle.getPropertyValue(name).trim() || fallback;
const tone = {
  depth: token("--chart-depth", "#1b64b5"),
  background: token("--map-background", "#eef1f1"),
  hillShadow: token("--map-hillshade-shadow", "#315b57"),
  hillHighlight: token("--map-hillshade-highlight", "#fffef7"),
  coverage: token("--map-coverage-line", "#52735f"),
  domain: token("--map-domain-line", "#244f61"),
  city: token("--map-city-line", "#683b80"),
  draft: token("--map-draft-line", "#9c4c21"),
  region: token("--map-region-line", "#46525c"),
  outside: token("--map-outside", "#ffffff"),
  select: token("--map-select", "#c2410c"),
  analysis: token("--map-analysis", "#e0662b"),
  axis: token("--chart-axis", "#526672"),
  grid: token("--chart-grid", "#e3ecf3"),
  cursor: token("--chart-cursor", "#163a60"),
  reference: token("--chart-reference", "#b4b4b4"),
  optimized: token("--chart-optimized", "#202020"),
  marker: token("--map-marker", "#171717"),
  riverLow: token("--map-river-low", "#cde2ee"),
  riverHigh: token("--map-river-high", "#08306b"),
  buildingRecorded: token("--map-building-recorded", "#a3a3a3"),
  buildingUnknown: token("--map-building-unknown", "#d6d6d6"),
  wall: token("--map-wall", "#5c5c5c"),
  flow: token("--map-flow", "#171717"),
  share: token("--chart-share", "#428faf"),
  rain: token("--chart-rain", "#9fd3e0"),
  rainMean: token("--chart-rain-mean", "#2a8fa8"),
  extra: token("--chart-extra", "#a6602a"),
  active: token("--chart-active", "#f6c24a"),
};
const statusLabels = {
  ready: "Ready", idle: "Ready", running: "Running", paused: "Paused",
  completed: "Completed", error: "Simulation failed",
};
const actionLabels = {start: "Run simulation", pause: "Pause", resume: "Resume"};
const pointHint = "Click the map to read water depth and drainage capacity at a point.";
const dateFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: "Asia/Seoul", month: "short", day: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const clockFormat = new Intl.DateTimeFormat("en-GB", {timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const dayFormat = new Intl.DateTimeFormat("en-US", {timeZone: "Asia/Seoul", month: "short", day: "numeric"});
const yearDayFormat = new Intl.DateTimeFormat("en-US", {timeZone: "Asia/Seoul", month: "short", day: "numeric", year: "numeric"});
// "Aug 8, 00:00 to 23:10" for one day, both dates otherwise; the stored KST title is the fallback.
function periodLabel(scenario) {
  if (!scenario?.start || !scenario?.end) return scenario?.title?.replace(/ KST$/, "") ?? "";
  const start = new Date(scenario.start), end = new Date(scenario.end);
  return dayFormat.format(start) === dayFormat.format(end)
    ? `${dayFormat.format(start)}, ${clockFormat.format(start)} to ${clockFormat.format(end)}`
    : `${dateFormat.format(start)} to ${dateFormat.format(end)}`;
}
const isStream = (scenario) => String(scenario?.id ?? "").startsWith("stream");

// Region names arrive in Hangul from the source data; the screen shows them in Revised Romanization.
const DISTRICT_NAMES = {
  종로구: "Jongno-gu", 중구: "Jung-gu", 용산구: "Yongsan-gu", 성동구: "Seongdong-gu", 광진구: "Gwangjin-gu",
  동대문구: "Dongdaemun-gu", 중랑구: "Jungnang-gu", 성북구: "Seongbuk-gu", 강북구: "Gangbuk-gu", 도봉구: "Dobong-gu",
  노원구: "Nowon-gu", 은평구: "Eunpyeong-gu", 서대문구: "Seodaemun-gu", 마포구: "Mapo-gu", 양천구: "Yangcheon-gu",
  강서구: "Gangseo-gu", 구로구: "Guro-gu", 금천구: "Geumcheon-gu", 영등포구: "Yeongdeungpo-gu", 동작구: "Dongjak-gu",
  관악구: "Gwanak-gu", 서초구: "Seocho-gu", 강남구: "Gangnam-gu", 송파구: "Songpa-gu", 강동구: "Gangdong-gu",
};
const RR_INITIAL = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"];
const RR_VOWEL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i"];
// Final consonant as it sounds at the end of a syllable, and as it sounds when it carries over to a following vowel.
const RR_FINAL = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t", "ng", "t", "t", "k", "t", "p", "t"];
const RR_CARRY = ["", "g", "kk", "g", "n", "n", "n", "d", "r", "g", "m", "r", "r", "r", "p", "r", "m", "b", "b", "s", "ss", "", "j", "ch", "k", "t", "p", ""];
function romanize(hangul) {
  const syllables = [...hangul].map(char => {
    const code = char.charCodeAt(0) - 0xAC00;
    return code < 0 || code > 11171 ? null : {initial: Math.floor(code / 588), vowel: Math.floor(code % 588 / 28), final: code % 28};
  });
  let out = "";
  syllables.forEach((s, i) => {
    if (!s) { out += hangul[i]; return; }
    const prev = syllables[i - 1];
    const next = syllables[i + 1];
    let initial = RR_INITIAL[s.initial];
    if (prev && prev.final && s.initial === 11 && prev.final !== 21) initial = RR_CARRY[prev.final];
    else if (prev && s.initial === 5) initial = [4, 8].includes(prev.final) ? "l" : prev.final ? "n" : "r";
    let final = RR_FINAL[s.final];
    if (next && s.final && next.initial === 11 && s.final !== 21) final = "";
    else if (next && next.initial === 5 && s.final === 4) final = "l";
    else if (next && [2, 5, 6].includes(next.initial) && s.final) {
      if (final === "k") final = "ng";
      else if (final === "t") final = "n";
      else if (final === "p") final = "m";
    }
    out += initial + RR_VOWEL[s.vowel] + final;
  });
  return out;
}
const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);
function placeName(name) {
  if (!name || !/[가-힣]/.test(name)) return name ?? "";
  if (DISTRICT_NAMES[name]) return DISTRICT_NAMES[name];
  const dong = /^([가-힣]+?)(\d+(?:[.,·]\d+)*)?(가)?동$/.exec(name);
  if (dong) {
    const numbers = dong[2] ? " " + dong[2].replace(/[.·]/g, ", ") : "";
    return `${capitalize(romanize(dong[1]))}${numbers}${dong[3] ? (numbers ? "" : "-") + "ga" : ""}-dong`;
  }
  if (/^[가-힣]+구$/.test(name)) return capitalize(romanize(name.slice(0, -1))) + "-gu";
  return capitalize(romanize(name));
}
// Romanizes place names inside text from the server; other Korean text is left as it is.
const displayText = (text) => String(text ?? "").replace(/[가-힣]+(?:\d+(?:[.,·]\d+)*가?)?[구동](?![가-힣])/g, placeName);
const scenarioOption = (scenario) => new Option(`${scenario.title}, ${periodLabel(scenario)}`, scenario.id);

let health;
let catalog = [];
let map;
let referenceMap;
let referenceReady = false;
let referenceMarker;
let referenceFrames = [];
let currentRun;
let scenarioView;
let layer = "depth";
let playback;
let syncCamera = false;
let observedData;
let metadata;
let mapReady = false;
let replayState = {status: "idle"};
let runId;
let frames = [];
let frameIndex = -1;
let follow = true;
let shownFrame;
let pendingFrame;
let displayedKey;
let viewVersion = 0;
let pointVersion = 0;
let selectedPoint;
let marker;
let busy = false;
let polling = false;
let commandVersion = 0;
let selectedBounds = [126.75,37.42,127.20,37.71];
let mapBounds = selectedBounds;
let draftBounds;
let selecting = false;
let firstCorner;
let archivedRun;
let historyVersion = 0;
let regionReady = false;
let regionVersion = 0;
let stations = new Map();
let showGauges = false;
let activeMode;
let historyRuns = [];
let historyChoice = "";
let selectionPurpose = "compute";
let regionCatalog;
let regionBoundaries;
let regionLevel = "district";
let regionBasis = "frame";
let regionThreshold = 0.05;
let regionParent;
let regionTable;
let regionSelection;
let regionSeries;
let regionTimer;
let regionRequest;
let regionKey;
let seriesRequest;
let choropleth = false;
let overlayOpacity = 1;
const UI_KEY = "antiflood.ui.v1";
const savedUi = (() => { try { return JSON.parse(localStorage.getItem(UI_KEY)) || {}; } catch { return {}; } })();
const drainageLabels = {facility: "Outside Seoul (mm/h)", uniform: "Drainage rate (mm/h)"};
let compareView = false;
let compareChoice = "optimized";
const presets = {
  seoul: selectedBounds,
  gangnam: [127.005,37.470,127.065,37.535],
  yeouido: [126.90,37.515,126.945,37.545],
  mapo: [126.90,37.545,126.95,37.58],
  songpa: [127.075,37.49,127.13,37.53],
};
function settings() {
  return {bounds:selectedBounds, drain_mm_h:Number(el("drain").value), drainage:el("drainage").value,
          threads:Number(el("threads").value), boundary:el("boundary").value};
}
function polygon(bounds) {
  const [w,s,e,n] = bounds;
  return {type:"Feature",properties:{},geometry:{type:"Polygon",coordinates:[[[w,s],[e,s],[e,n],[w,n],[w,s]]]}};
}
// The area fills the map, clear of the controls on the right and of the legend, below or beside it, whichever leaves it larger.
function fitRegion(bounds, duration = 0) {
  const frame = map.getContainer().getBoundingClientRect();
  const edge = Math.min(32, Math.round(frame.height * 0.05));
  const base = {top: edge, bottom: edge, left: edge, right: 64};
  const box = [[bounds[0], bounds[1]], [bounds[2], bounds[3]]];
  const legend = document.querySelector(".legend");
  const key = legend && !legend.hidden ? legend.getBoundingClientRect() : null;
  let padding = base;
  if (key?.height) {
    const options = [{...base, top: Math.max(edge, key.bottom - frame.top + 16)}, {...base, left: Math.max(edge, key.right - frame.left + 16)}]
      .map(option => [option, map.cameraForBounds(box, {padding: option})?.zoom ?? -Infinity]);
    padding = options[0][1] >= options[1][1] ? options[0][0] : options[1][0];
  }
  map.fitBounds(box, {padding, duration});
  fittedBounds = bounds;
}
let fittedBounds;
function updateDraft(bounds) {
  draftBounds = bounds?.some((value, i) => value !== mapBounds[i]) ? bounds : undefined;
  el("draft-key").hidden = !draftBounds;
  if (mapReady) map.getSource("draft").setData(draftBounds ? polygon(draftBounds) : {type: "FeatureCollection", features: []});
}
// Everything outside the computed area is washed out, so "not computed" never reads as "no water".
function outsideMask(geometry) {
  const outer = [[120, 30], [135, 30], [135, 45], [120, 45], [120, 30]];
  const holes = geometry.type === "MultiPolygon" ? geometry.coordinates.map(polygon => polygon[0]) : [geometry.coordinates[0]];
  return {type: "Feature", properties: {}, geometry: {type: "Polygon", coordinates: [outer, ...holes]}};
}
const partialArea = () => presetKey(mapBounds) !== "seoul";
function updateDomain(bounds, fit=false) {
  mapBounds = bounds;
  updateDraft();
  el("fit-seoul").hidden = !partialArea();
  if (!mapReady) return;
  const domain = metadata.domain ? {type:"Feature", properties:{}, geometry:metadata.domain} : polygon(bounds);
  for (const view of readyMaps()) {
    view.getSource("domain").setData(domain);
    view.getSource("outside")?.setData(outsideMask(domain.geometry));
  }
  void renderBuffer();
  if (fit) fitRegion(bounds);
}
// A remembered camera is kept only if it still looks at the computed area at least as closely as fitting it would.
function cameraShowsArea(center, zoom, bounds) {
  const fit = map.cameraForBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]]);
  const [lng, lat] = center;
  return Boolean(fit) && zoom >= fit.zoom - 0.25 && lng >= bounds[0] && lng <= bounds[2] && lat >= bounds[1] && lat <= bounds[3];
}
async function previewRegion(fit=true) {
  const version = ++regionVersion;
  regionReady = false;
  renderState(replayState);
  el("region-info").textContent = "Checking terrain and rainfall data";
  try {
    const data = await post("/api/region", settings());
    if (version !== regionVersion) return;
    catalog = data.scenarios;
    renderScenarios();
    regionReady = true;
    el("workspace-alert").hidden = true;
    el("region-info").textContent = data.warning ?? "";
    el("region-memory").textContent = `${data.map.valid_cell_count.toLocaleString("en-US")} grid cells, about ${data.estimated_memory_mb} MB of memory`;
    if (!archivedRun && !replayState.run_id) {
      metadata = {...metadata, assumptions: undefined, ...data.map};
      renderMapMetadata();
      updateDomain(selectedBounds,fit);
      if (layer === "drainage" && !currentRun) void selectFrame(frameIndex, true);
    } else {
      updateDraft(selectedBounds);
      if (fit && mapReady) fitRegion(selectedBounds);
    }
  } catch(error) {
    if (version === regionVersion) {
      el("region-info").textContent = error.message;
      el("workspace-error").textContent = "The simulation inputs could not be checked. " + error.message;
      el("workspace-alert").hidden = false;
      catalog = [];
      renderScenarios();
    }
  } finally { if (version === regionVersion) renderState(replayState); }
}
// One rainfall period needs no choice, so it is shown as text instead of a one-item list.
function renderScenarios() {
  const select = el("scenario");
  const previous = select.value;
  select.replaceChildren(...catalog.map(scenarioOption));
  if (catalog.some(item => item.id === previous)) select.value = previous;
  const single = catalog.length === 1;
  select.hidden = single;
  el("scenario-fixed").hidden = !single;
  el("scenario-fixed").textContent = single ? periodLabel(catalog[0]) : "";
  el("scenario").closest(".field").querySelector("label").htmlFor = single ? "" : "scenario";
}
function presetKey(bounds) {
  return Object.keys(presets).find(key => presets[key].every((value, i) => Math.abs(value - bounds[i]) < .00001));
}
function areaName(bounds) {
  const names = {seoul:"All of Seoul",gangnam:"Gangnam Station",yeouido:"Yeouido",mapo:"Mapo",songpa:"Songpa"};
  const key = presetKey(bounds);
  const seoul = presets.seoul;
  const coversSeoul = bounds[0] <= seoul[0] && bounds[1] <= seoul[1] && bounds[2] >= seoul[2] && bounds[3] >= seoul[3];
  return key ? names[key] : coversSeoul ? names.seoul : "Custom area";
}
const runKind = (run) => run.reference_id ? "Both methods" : modeName(run.mode);
const runTitle = (run) => `${areaName(run.map.bounds)}, ${runKind(run)}`;

async function refreshHistory() {
  historyRuns = await api("/api/runs");
  renderHistory();
  return historyRuns;
}

// A row opens its result on the map; the open row also offers to reuse its settings for a new simulation.
// Every row reads the same way: area, then the event period, then method and save time. Only an unfinished run carries a status.
const unfinishedStatus = {stopped: "Stopped", interrupted: "Interrupted", error: "Failed", running: "Running", streaming: "Receiving", paused: "Paused"};
function renderHistory() {
  const list = el("history-list");
  if (!historyRuns.length) {
    const item = document.createElement("li");
    item.className = "history-empty";
    item.textContent = "No saved simulations.";
    list.replaceChildren(item);
    return;
  }
  list.replaceChildren(...historyRuns.map(run => {
    const item = document.createElement("li");
    const current = run.id === shownRunId();
    item.className = "history-item" + (current ? " current" : "");
    const open = document.createElement("button");
    open.type = "button";
    open.className = "open";
    open.setAttribute("aria-current", current ? "true" : "false");
    open.title = `Run ${run.id}`;
    const head = document.createElement("span");
    head.className = "history-head";
    const title = document.createElement("span");
    title.className = "history-title";
    title.textContent = areaName(run.map.bounds);
    head.append(title);
    const status = unfinishedStatus[run.status];
    if (status || current) {
      const state = document.createElement("span");
      state.className = "history-state";
      state.dataset.status = status ? run.status : "open";
      state.textContent = status ?? "Open";
      head.append(state);
    }
    const period = document.createElement("span");
    period.className = "meta";
    const partial = run.frame_count === run.scenario.interval_count || !run.scenario.interval_count ? null : `${run.frame_count} of ${run.scenario.interval_count} times computed`;
    period.textContent = [(isStream(run.scenario) ? "Stream, " : "") + periodLabel(run.scenario), partial].filter(Boolean).join(", ");
    // Repeated runs share every setting, so the save time is what tells them apart.
    const method = document.createElement("span");
    method.className = "meta";
    method.textContent = [run.reference_id ? "Both methods" : modeName(run.mode),
      run.data_profile ?? (run.map.drainage_source === "facility" ? null : drainageName(run)),
      run.updated_at ? `saved ${formatTime(run.updated_at)}` : null].filter(Boolean).join(", ");
    open.append(head, period, method);
    open.addEventListener("click", () => { historyChoice = run.id; void openHistory(); });
    item.append(open);
    if (current && run.mode !== "sfincs") {
      const reuse = document.createElement("button");
      reuse.type = "button";
      reuse.className = "link-button reuse";
      reuse.textContent = "Reuse settings";
      reuse.addEventListener("click", () => reuseRun(run.id));
      item.append(reuse);
    }
    return item;
  }));
}

function chooseHistory(id) {
  historyChoice = id;
  renderHistory();
}
function drainageName(run) {
  return run.map.drainage_source === "facility" ? "drainage from facility data" :
    `drainage ${run.settings?.drain_mm_h ?? run.map.default_drain_mm_h} mm/h`;
}
async function openHistory(focus = true, frameId) {
  const version = ++historyVersion;
  const id = historyChoice;
  if (!id) return;
  try {
    const run = await api(`/api/runs/${id}`);
    if (version !== historyVersion) return;
    commandVersion += 1;
    archivedRun = run;
    resetTimeline(run.id);
    metadata = {...metadata, assumptions: undefined, ...run.map};
    frames = run.frames;
    await setRun(run);
    if (version !== historyVersion) return;
    renderMapMetadata();
    updateDomain(metadata.bounds,true);
    renderState({...replayState});
    const restored = frameId ? frames.findIndex(frame => frame.id === frameId) : -1;
    follow = restored < 0;
    await selectFrame(restored >= 0 ? restored : frames.length-1);
    if (version !== historyVersion) return;
    renderAgentContext();
    // With a stored result open, the readouts lead and a new simulation waits behind its button.
    setupOpen = false;
    renderSimulationPanel();
    el("history-info").hidden = true;
    renderHistory();
    if (focus) el("frame-time").focus();
  } catch(error) {
    if (version === historyVersion) {
      el("history-info").textContent = error.message;
      el("history-info").hidden = false;
    }
  }
}

function formatTime(value) {
  return value ? dateFormat.format(new Date(value)) : "Not available";
}

async function api(path, settings) {
  const response = await fetch(path, settings);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `The request failed (HTTP ${response.status}).`);
  }
  return response.json();
}

function post(path, body) {
  return api(path, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body ?? {}),
  });
}

function notice(message) {
  el("notice").hidden = !message;
  el("notice").textContent = message || "";
  if (message) openPanel("setup-panel", false);
}

function mapMessage(message) {
  el("map-error").hidden = !message;
  el("map-error").textContent = message || "";
}

function setAreaSelection(enabled, keepBounds = false, purpose = "compute") {
  if (enabled) selectionPurpose = purpose;
  const analysisArea = selectionPurpose === "analysis";
  selecting = enabled;
  firstCorner = undefined;
  if (!enabled && !keepBounds && !analysisArea) {
    el("area").value = presetKey(selectedBounds) ?? "custom";
  }
  el("map").classList.toggle("map-selecting", enabled);
  el("select-area").setAttribute("aria-expanded", enabled && !analysisArea);
  el("select-area").textContent = enabled && !analysisArea ? "Cancel drawing" : "Redraw area";
  el("select-analysis-area").textContent = enabled && analysisArea ? "Cancel drawing" : "Draw an area on the map";
  el("selection-guide").hidden = !enabled;
  el("selection-hint").textContent = !enabled ? "" : analysisArea
    ? "Click one corner of the area to measure" : "Click one corner of the area to simulate";
  renderState(replayState);
}

// The Simulation panel is in one of three states: a run computing, a result being read, or a new run being set up.
let setupOpen = false;
let hasReadout = false;
const hasSessionState = () => ["running", "paused"].includes(replayState.status);
function renderSimulationPanel() {
  const hasSession = hasSessionState();
  const resultOpen = Boolean(archivedRun || currentRun);
  const showSetup = !hasSession && (setupOpen || !resultOpen);
  el("setup").hidden = !showSetup;
  el("close-setup").hidden = !resultOpen;
  el("run-group").hidden = !hasSession;
  el("observe-actions").hidden = hasSession || showSetup;
  el("readouts").hidden = showSetup || !hasReadout;
}
function openSetup(open) {
  setupOpen = open;
  if (!open && selecting && selectionPurpose !== "analysis") setAreaSelection(false);
  updateDraft(open ? selectedBounds : undefined);
  renderSimulationPanel();
  el(open ? "area" : "new-run").focus();
}

function renderState(state) {
  replayState = state;
  const status = el("status");
  const hasSession = ["running","paused"].includes(state.status);
  const percentDone = `${Math.round((state.progress || 0) * 100)}%`;
  const label = hasSession ? `${statusLabels[state.status]} ${percentDone}` :
    state.status === "error" ? statusLabels.error : "";
  if (status.textContent !== label) status.textContent = label;
  status.dataset.status = state.status;
  // The Simulation panel shows the progress itself, so the header repeats it only on the other views.
  status.classList.toggle("in-panel", hasSession && activeMode === "simulation");
  el("live").hidden = !archivedRun || !state.run_id || archivedRun.id === state.run_id;
  el("live").textContent = hasSession ? "Show running simulation" : "Show latest simulation";
  const primary = el("primary");
  primary.disabled = busy || !health?.stream_ready || hasSession || !regionReady || selecting || !catalog.length;
  const pause = el("pause");
  pause.dataset.operation = state.status === "paused" ? "resume" : "pause";
  pause.textContent = actionLabels[pause.dataset.operation];
  pause.disabled = el("reset").disabled = busy;
  el("progress").value = state.progress || 0;
  el("progress-title").textContent = state.status === "running" && !state.simulated_time_utc ? "Preparing simulation" : statusLabels[state.status] ?? "Running";
  el("progress-label").textContent = percentDone;
  el("computed-time").textContent = state.simulated_time_utc ? `Computed through ${clockText(state.simulated_time_utc)}, ${dayFormat.format(new Date(state.simulated_time_utc))}` : "";
  for (const id of ["area","drain","drainage","threads","boundary","mode","input-speed"]) el(id).disabled = busy || hasSession;
  el("select-area").hidden = el("area").value !== "custom";
  el("select-area").disabled = busy || hasSession || !mapReady;
  el("scenario").disabled = busy || hasSession || catalog.length === 0;
  renderSimulationPanel();
  if (state.error) notice(state.error);
  renderTrack();
}

const clockText = (value) => value ? clockFormat.format(new Date(value)) : "--:--";
// A reading is drawn as a number with a smaller unit beside it.
function setMetric(target, value, unit, empty = "-") {
  if (value == null) { target.textContent = empty; return; }
  const small = document.createElement("span");
  small.className = "unit";
  small.textContent = unit;
  target.replaceChildren(value, small);
}
function renderFrameDetails(frame) {
  el("optimized-title").textContent = referenceOnMain() ? "Reference" : methodTitle(frame?.mode);
  el("frame-time").textContent = clockText(frame?.time);
  el("frame-date").textContent = frame ? yearDayFormat.format(new Date(frame.time)) : (archivedRun ?? currentRun) ? "Waiting for the first result" : "No simulation open";
  const seoulDepth = frame?.seoul_max_depth_m;
  setMetric(el("depth"), frame ? (seoulDepth ?? frame.max_depth_m).toFixed(2) : null, "m");
  el("depth-scope").textContent = frame && seoulDepth == null ? "Whole computed area, including outside Seoul" : "In Seoul";
  setMetric(el("rain"), frame?.rain_max_mm == null ? null : frame.rain_max_mm.toFixed(1), "mm", frame ? "No data" : "-");
  hasReadout = Boolean(frame);
  renderSimulationPanel();
  const blockFrame = frame?.mode === "optimized" ? frame : undefined;
  el("cells").textContent = frame?.valid_cell_count == null ? "-" : frame.valid_cell_count.toLocaleString("en-US");
  el("blocks").textContent = blockFrame ? percent(blockFrame.active_block_ratio) : referenceMode(frame?.mode) ? "All blocks" : "-";
  const compactCount = (value) => value == null ? "-" : Number(value).toLocaleString("en-US", {notation: "compact", maximumFractionDigits: 2});
  el("kernel-calls").textContent = frame ? compactCount(frame.cumulative_cell_updates) : "-";
  el("flux-calls").textContent = frame ? compactCount(frame.cumulative_flux_updates) : "-";
  el("workers").textContent = frame ? frame.worker_count.toString() : "-";
  renderMetrics(frame);
  renderAgentContext();
  renderRunChip();
  if (regionBasis === "frame") scheduleRegionStats();
  saveUiState();
}

function removeFrame() {
  viewVersion += 1;
  pointVersion += 1;
  pendingFrame = displayedKey = shownFrame = selectedPoint = undefined;
  marker?.remove();
  referenceMarker?.remove();
  for (const view of readyMaps()) setOverlay(view);
  el("window-series").replaceChildren();
  el("window-note").hidden = false;
  el("reference-empty").hidden = el("optimized-empty").hidden = !runId;
  renderFrameDetails(null);
  el("point").textContent = pointHint;
  el("point-panel").hidden = true;
  renderCharts();
  updateGauges();
}

function resetTimeline(id) {
  runId = id;
  frames = [];
  referenceFrames = [];
  currentRun = undefined;
  updateSensitivityOption();
  stopPlayback();
  frameIndex = -1;
  follow = true;
  setHighlight([]);
  removeFrame();
  updateTimeline();
  resetRegionStats();
}

function updateTimeline() {
  const track = el("timeline");
  const timeline = timelineFrames();
  const usable = timeline.length > 1;
  track.setAttribute("aria-valuemax", String(Math.max(0, timeline.length - 1)));
  track.setAttribute("aria-valuenow", String(Math.max(frameIndex, 0)));
  track.setAttribute("aria-valuetext", timeline[frameIndex] ? formatTime(timeline[frameIndex].time) : "No time selected");
  track.setAttribute("aria-disabled", String(!usable));
  track.tabIndex = usable ? 0 : -1;
  el("play").disabled = !usable;
  el("latest").disabled = frameIndex >= frames.length - 1 || !frames.length;
  el("first").disabled = el("previous").disabled = frameIndex <= 0;
  el("next").disabled = frameIndex >= timeline.length - 1;
  el("latest").title = archivedRun ? "Last time" : "Last time, and follow new results while running";
  el("live").hidden = !archivedRun || !replayState.run_id || archivedRun.id === replayState.run_id;
  renderTrack();
}


const num = (value, digits = 1) => Number(value).toLocaleString("en-US", {maximumFractionDigits: digits});
const percent = (value) => value == null ? "-" : num(value * 100) + "%";
// Archived runs of the retired adaptive algorithm keep their own label and never read as the optimized method.
const referenceMode = (mode) => mode === "fair" || mode === "reference";
const legacyMode = (mode) => mode != null && !referenceMode(mode) && mode !== "optimized" && mode !== "sfincs";
const methodTitle = (mode) => mode === "sfincs" ? "SFINCS subgrid" : legacyMode(mode) ? "Earlier algorithm" : "Optimized";
const modeName = (mode) => ({fair:"Fair Reference", reference:"Original Reference", optimized:"Optimized", sfincs:"SFINCS subgrid"})[mode] ??
  (mode ? "Earlier algorithm" : "Archived");
const change = (value, less, more) => value == null ? "-" : `${num(Math.abs(value) * 100)}% ${value >= 0 ? less : more}`;
const readyMaps = () => [mapReady && map, referenceReady && referenceMap].filter(Boolean);
const timelineFrames = () => referenceFrames.length > frames.length ? referenceFrames : frames;

async function setRun(run) {
  const reference = run.reference_id && (currentRun?.reference_id === run.reference_id && referenceFrames.length
    ? referenceFrames : (await api("/api/runs/" + run.reference_id)).frames);
  if (run.id !== runId) return;
  currentRun = run;
  updateSensitivityOption();
  void loadTwin(run);
  referenceFrames = reference || [];
  applyCompareView();
  renderMetrics(shownFrame);
  renderRunChip();
  scheduleRegionStats();
}

function setOverlay(view, image) {
  setRaster(view, image, "depth", "flood", "domain-outline", overlayOpacity);
}

function setRaster(view, image, source, name, before, opacity = 1) {
  if (!image) {
    if (view.getSource(source)) {
      view.removeLayer(name);
      view.removeSource(source);
    }
    return;
  }
  if (!view.getSource(source)) {
    view.addSource(source, {type:"image", coordinates:metadata.frame_coordinates});
    view.addLayer({id:name, type:"raster", source,
      paint:{"raster-fade-duration":0,"raster-resampling":"nearest","raster-opacity":opacity}}, before);
  }
  view.getSource(source).updateImage({image, coordinates:metadata.frame_coordinates});
}

let bufferRequest;
async function renderBuffer() {
  const url = currentRun ? "/api/runs/" + currentRun.id + "/buffer.png" : "/api/region/buffer.png?v=" + regionVersion;
  if (bufferRequest?.url !== url) {
    for (const view of readyMaps()) setRaster(view, null, "buffer", "buffer-fill");
    el("buffer-key").hidden = true;
    bufferRequest = {url, image: decodeImage(url).catch(() => undefined)};
  }
  const request = bufferRequest;
  const image = await request.image;
  if (!image || request !== bufferRequest) return;
  el("buffer-key").textContent = metadata?.drainage_source === "none" ? "Outside Seoul" : "Outside Seoul, drainage capacity unverified";
  el("buffer-key").hidden = false;
  for (const view of readyMaps()) {
    setRaster(view, image, "buffer", "buffer-fill", view.getLayer("flood") ? "flood" : "domain-outline");
  }
}

function updateSensitivityOption() {
  const option = document.querySelector('[data-layer="boundary-sensitivity"]');
  option.hidden = !currentRun?.boundary_sensitivity || Boolean(scenarioView);
  if (option.hidden && layer === "boundary-sensitivity") {
    layer = "depth";
    option.setAttribute("aria-pressed", "false");
    document.querySelector('[data-layer="depth"]').setAttribute("aria-pressed", "true");
    renderLayerLegend();
  }
}

async function decodeImage(url) {
  if (!url) return undefined;
  const image = new Image();
  image.src = url;
  await image.decode();
  return image;
}

function choosePoint(point, Marker) {
  selectedPoint = point;
  el("point-reading").textContent = "Reading this point";
  marker ??= new Marker({color:tone.marker,scale:.6});
  referenceMarker ??= new Marker({color:tone.marker,scale:.6});
  marker.setLngLat(point).addTo(map);
  referenceMarker.setLngLat(point).addTo(referenceMap);
  el("point-panel").hidden = false;
  if (activeMode !== "analysis" && activeMode !== "comparison") openPanel("explore", false);
  // On the Regions view a click on the map is a region choice: the district or neighborhood under the pointer.
  const dong = activeMode === "explore" && dongAt(point);
  if (dong) {
    const {code, name, district_code: districtCode, district_name: districtName} = dong.properties;
    selectRegion(regionLevel === "dong" ? {level: "dong", code, label: `${placeName(districtName)} ${placeName(name)}`}
      : {level: "district", code: districtCode, label: placeName(districtName)});
  }
  renderPointRegions(point);
  renderAgentContext();
  void showPoint(point);
}

const seconds = (value, digits = 2) => value == null ? "-" : num(value, digits) + " s";

function renderMetrics(frame) {
  const data = frame?.comparison;
  const own = frame?.calculation_seconds;
  const run = currentRun?.reference_id && currentRun.status === "completed" ? currentRun : null;
  // Some archived stream comparisons store only the run totals.
  const total = !data && run?.performance ? run.performance : null;
  const summary = data ?? total;
  el("metric-scope").textContent = data ? "Up to selected time" : total ? "Whole event" : "";
  const referenceSeconds = total ? run.reference?.calculation_seconds : referenceMode(frame?.mode) ? own : data?.reference_seconds;
  const optimizedSeconds = total ? run.calculation_seconds : frame?.mode === "optimized" ? own : null;
  const reference = currentRun?.reference?.mode ?? (referenceMode(frame?.mode) ? frame.mode : null);
  el("reference-bar").closest(".method-bar").querySelector(".method-name").textContent = reference ? modeName(reference) : "Reference";
  el("reference-time").textContent = seconds(referenceSeconds);
  el("calculation-time").textContent = seconds(optimizedSeconds);
  // Both bars share one scale: the longer of the two times fills the track.
  const longest = Math.max(referenceSeconds ?? 0, optimizedSeconds ?? 0);
  el("reference-bar").style.width = longest && referenceSeconds != null ? `${100 * referenceSeconds / longest}%` : "0";
  el("optimized-bar").style.width = longest && optimizedSeconds != null ? `${100 * optimizedSeconds / longest}%` : "0";
  const reduction = summary?.time_reduction;
  el("speedup").textContent = reduction == null ? "-" : num(Math.abs(reduction) * 100, 0) + "%";
  el("saving-label").textContent = reduction != null && reduction < 0 ? "more computation time" : "less computation time";
  el("speedup").parentElement.hidden = reduction == null;
  el("compare-empty").hidden = reduction != null;
  el("reduction").hidden = summary?.cell_reduction == null;
  el("reduction").textContent = change(summary?.cell_reduction, "fewer than Reference", "more than Reference");
  el("flux-reduction").hidden = summary?.flux_reduction == null;
  el("flux-reduction").textContent = change(summary?.flux_reduction, "fewer than Reference", "more than Reference");
  renderMatch(frame, data, total);
  const noRecord = "-";
  el("rmse").textContent = data ? num(data.rmse_m * 1000, 2) + " mm" : noRecord;
  el("flood-rmse-row").hidden = data?.flood_rmse_m == null;
  el("flood-rmse").textContent = data?.flood_rmse_m == null ? "" : num(data.flood_rmse_m * 1000, 2) + " mm";
  el("iou").textContent = !data ? noRecord : data.iou == null ? "No flooding" : percent(data.iou);
  el("max-diff-row").hidden = data?.max_abs_m == null;
  el("max-diff").textContent = data?.max_abs_m == null ? "" : num(data.max_abs_m * 1000, 3) + " mm";
  el("diff-note").textContent = data || !total ? "This compares the two methods with each other. It is not flood prediction accuracy."
    : "This run kept only whole-event totals, so depths were not compared time by time.";
  el("latency").textContent = frame?.update_latency_seconds == null ? "-" : seconds(frame.update_latency_seconds);
  el("total-performance").textContent = data && run?.performance ? "For the whole event: " +
    change(run.performance.time_reduction, "less", "more") + " computation time (" + num(run.performance.speedup, 2) + " times as fast), " +
    change(run.performance.cell_reduction, "fewer", "more") + " flow calculations, " + change(run.performance.flux_reduction, "fewer", "more") + " water transfers." : "";
  renderTimeBreakdown(frame);
}

// "Identical water depths" is claimed only when every grid cell has exactly the same depth at the selected time.
function renderMatch(frame, data, total) {
  const state = el("match-state");
  el("match").hidden = !data && !total;
  el("diff-stats").hidden = !data;
  el("match-time").textContent = frame ? `${clockText(frame.time)}, ${dayFormat.format(new Date(frame.time))}` : "-";
  const identical = data && (data.max_abs_m === 0 || (data.max_abs_m == null && data.rmse_m === 0));
  if (identical) {
    state.dataset.state = "match";
    state.textContent = "Identical water depths";
  } else if (data?.max_abs_m > 0 || data?.rmse_m > 0) {
    state.dataset.state = "differ";
    state.textContent = "Water depths differ";
  } else {
    state.dataset.state = "none";
    state.textContent = "Depths not compared at this time";
  }
}

function renderTimeBreakdown(frame) {
  // Storage, comparison and wall time are totals written when a run completes.
  const run = currentRun?.status === "completed" && frame && currentRun.mode === frame.mode ? currentRun : null;
  el("time-calculation").textContent = frame ? seconds(run?.calculation_seconds ?? frame.calculation_seconds) : "-";
  el("time-storage").textContent = run ? seconds(run.storage_seconds) : frame ? "After completion" : "-";
  el("time-comparison").textContent = !run ? (frame ? "After completion" : "-") :
    run.reference_id ? seconds(run.comparison_seconds) : "No comparison";
  el("time-elapsed").textContent = frame ? seconds(run ? run.elapsed_seconds : frame.elapsed_seconds) : "-";
  const notes = ["Computation time covers applying rainfall, updating rainfall totals, sorting blocks and calculating flow."];
  if (el("time-elapsed").textContent !== "-") notes.push("Total elapsed runs from preparation to the last saved result and includes paused time.");
  if (run?.reference_reused === true) notes.push("Reference reused a saved result with the same conditions, so it was not computed again.");
  else if (run?.reference_reused === false && run.reference?.elapsed_seconds != null)
    notes.push("Reference was computed first; its total elapsed time was " + seconds(run.reference.elapsed_seconds, 1) + ".");
  el("elapsed-note").textContent = frame ? notes.join(" ") : "";
  // Runs saved without these totals (stream replays) leave the rows out rather than showing an empty value.
  for (const id of ["time-storage", "time-comparison", "time-elapsed"]) el(id).parentElement.hidden = el(id).textContent === "-";
}

function addKey(target, label, color) {
  const item = document.createElement("span");
  const swatch = document.createElement("i");
  swatch.style.backgroundColor = color;
  item.append(swatch, label);
  target.append(item);
}

function renderLayerLegend(frame = shownFrame) {
  const key = el("layer-key");
  key.hidden = layer === "depth" || layer === "local-depth" || layer === "drainage";
  key.replaceChildren();
  renderScale();
  const entries = {
    blocks: [["Flow calculated","#1e89d2"],["Only inflow from neighbors","#f6c24a"],
      ["Flow calculation skipped","#8c9ba8"]],
    difference: [["5 cm or more lower","#164fb1"],["1 mm to 5 cm lower","#55a4d5"],["1 mm to 5 cm higher","#f49851"],["5 cm or more higher","#b83a1b"]],
    observed: [["Seoul flood trace map, Aug 8 to 9, 2022","#8e2366"]],
    "boundary-sensitivity": [["Sensitive to outside drainage","#984715"]],
  }[layer] ?? [];
  for (const [name,color] of entries) addKey(key,name,color);
  if (layer === "difference") {
    const note = document.createElement("span");
    note.className = "legend-note";
    note.textContent = "Optimized depth minus Reference depth";
    key.append(note);
  }
  if (layer === "boundary-sensitivity") {
    const note = document.createElement("span");
    note.className = "legend-note";
    note.textContent = "For this event at 5 and 78.7 mm/h outside Seoul. Peak depth changed by 5 cm or more, or crossed the 5 cm flood threshold. Use caution in shaded areas.";
    key.append(note);
  }
  const summary = el("observed-summary");
  summary.hidden = layer !== "observed";
  const ref = currentRun?.reference?.observed_overlap ??
    (referenceMode(currentRun?.mode) ? currentRun.observed_overlap : null);
  const stream = currentRun?.mode === "optimized" ? currentRun.observed_overlap : null;
  summary.textContent = ref || stream
    ? "Share of the traced area where the simulated maximum depth reached 5 cm: Reference " + percent(ref?.observed_coverage) +
      ", Optimized " + percent(stream?.observed_coverage)
    : "The simulated maximum depth appears once the run is complete.";
}

async function selectFrame(index, force = false) {
  frameIndex = index;
  updateTimeline();
  renderCharts();
  // A what-if result on the map stays until the user goes back to the original run.
  if (scenarioView) return;
  const frame = frames[index];
  const pair = frame?.reference_frame_id ? referenceFrames.find(item => item.id === frame.reference_frame_id) : referenceFrames[index];
  const ref = referenceMode(frame?.mode) ? frame : pair;
  const stream = referenceMode(frame?.mode) ? undefined : frame;
  const shown = frame ?? ref;
  const key = [shown?.id, layer].join("/");
  if (!force && key === pendingFrame) return;
  if (!force && key === displayedKey) {
    if (pendingFrame) {
      viewVersion += 1;
      pendingFrame = undefined;
    }
    return;
  }
  renderLayerLegend(shown);
  if (!mapReady) {
    renderFrameDetails(shown);
    return;
  }
  const version = ++viewVersion;
  pendingFrame = key;
  try {
    const blockLayer = layer === "blocks";
    const refUrl = ref && !blockLayer && "/api/frames/" + ref.id + ".png";
    const suffix = blockLayer || layer === "difference" ? "?layer=" + layer : "";
    const streamUrl = stream && (layer !== "difference" || stream.reference_frame_id) &&
      (!blockLayer || stream.mode === "optimized") && "/api/frames/" + stream.id + ".png" + suffix;
    const observation = layer === "observed";
    const drainageLayer = layer === "drainage";
    const sensitivityLayer = layer === "boundary-sensitivity";
    if (observation && !observedData) observedData = await api("/api/map/observed");
    if (drainageLayer || sensitivityLayer) {
      const name = sensitivityLayer ? "boundary-sensitivity" : "drainage";
      const url = currentRun ? "/api/runs/" + currentRun.id + "/" + name + ".png" : "/api/region/drainage.png?v=" + regionVersion;
      const image = await decodeImage(url).catch(() => undefined);
      if (version !== viewVersion) return;
      for (const view of readyMaps()) {
        setOverlay(view, image);
        setVisibility(view, "observed-fill", false);
        setVisibility(view, "pumps", drainageLayer);
      }
      updateTwinFrame(undefined);
      el("reference-empty").hidden = el("optimized-empty").hidden = true;
      shownFrame = shown;
      displayedKey = key;
      renderFrameDetails(shown);
      updateGauges();
      mapMessage(image ? "" : sensitivityLayer ? "Boundary sensitivity is unavailable for this run." :
        "This run has no stored drainage map. Run a new simulation to see it.");
      if (selectedPoint) await showPoint(selectedPoint, shown);
      return;
    }
    const completed = currentRun?.status === "completed";
    const maximumUrl = (id) => id && "/api/runs/" + id + "/maximum.png";
    const [refImage, streamImage] = await Promise.all([
      (referenceReady || referenceOnMain()) && decodeImage(observation
        ? maximumUrl(currentRun?.reference_id ?? (completed && referenceMode(currentRun?.mode) && currentRun?.id)) : refUrl),
      decodeImage(observation ? maximumUrl(completed && !referenceMode(currentRun?.mode) && currentRun?.id) : streamUrl),
    ]);
    if (version !== viewVersion) return;
    // A run computed only with the reference method still shows its depth on the single map.
    const mainImage = referenceOnMain() ? refImage : streamImage || (!compareView && !stream ? refImage : undefined);
    for (const view of readyMaps()) {
      setVisibility(view, "pumps", false);
      setOverlay(view, view === map ? mainImage : refImage);
      if (observation && !view.getSource("observed")) {
        view.addSource("observed", {type:"geojson",data:observedData,attribution:"Seoul Open Data OA-15636 flood traces"});
        view.addLayer({id:"observed-fill",type:"fill",source:"observed",paint:{"fill-color":"#8e2366","fill-opacity":.50}});
      } else if (view.getLayer("observed-fill")) {
        view.setLayoutProperty("observed-fill","visibility",observation ? "visible" : "none");
      }
    }
    el("reference-empty").hidden = Boolean(refImage) || observation;
    el("optimized-empty").hidden = Boolean(mainImage) || observation;
    el("reference-empty").textContent = blockLayer && ref
      ? "Reference calculates flow everywhere" : "No Reference result at this time";
    el("optimized-empty").textContent = stream && layer === "difference" ? "The difference needs a Reference result at the same time" :
      stream && blockLayer ? "This run did not record its blocks" :
      !stream && ref ? "This run used Reference only" : "No Optimized result at this time";
    shownFrame = shown;
    displayedKey = key;
    renderFrameDetails(shown);
    updateGauges();
    updateTwinFrame(shown);
    mapMessage("");
    if (selectedPoint) await showPoint(selectedPoint, shown);
  } catch (error) {
    if (version === viewVersion) mapMessage(observedData || layer !== "observed"
      ? "The map data could not be loaded." : error.message);
  } finally {
    if (version === viewVersion) pendingFrame = undefined;
  }
}

function renderWindows(frame, indices) {
  const target = el("window-series");
  target.replaceChildren();
  el("window-note").hidden = Boolean(indices?.length);
  if (!indices?.length) return;
  const source = frames.filter(item => item.sliding_mm);
  const series = [
    ["rain_interval_mm","10 min rainfall",tone.rain],["sliding_mm","Last 60 min total",tone.depth],
    ["decaying_mm","Decaying total",tone.extra],
  ].map(([key,label,color]) => ({
    label,color,values:source.map(item => Math.max(...indices.map(i => item[key][i]))),
  }));
  const maximum = Math.max(1, ...series.flatMap(item => item.values));
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 360 113");
  svg.setAttribute("role","img");
  svg.setAttribute("aria-label","Rainfall at this point over time, up to " + num(maximum) + " mm");
  const x = (i) => 52 + 303 * i / Math.max(1, source.length - 1);
  const y = (value) => 91 - value / maximum * 79;
  const element = (tag, attrs, text) => {
    const node = document.createElementNS(svg.namespaceURI, tag);
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
    if (text != null) node.textContent = text;
    svg.append(node);
  };
  for (const v of [0,maximum/2,maximum]) {
    element("line",{x1:52,x2:355,y1:y(v),y2:y(v),stroke:tone.grid});
    element("text",{x:46,y:y(v)+4,fill:tone.axis,"font-size":15,"text-anchor":"end"},`${num(v)} mm`);
  }
  element("text",{x:52,y:107,fill:tone.axis,"font-size":15},formatTime(source[0]?.time));
  element("text",{x:355,y:107,fill:tone.axis,"font-size":15,"text-anchor":"end"},formatTime(source.at(-1)?.time));
  const i = source.findIndex(item => item.id === frame.id);
  if (i >= 0) element("line",{x1:x(i),x2:x(i),y1:10,y2:91,stroke:tone.cursor,"stroke-dasharray":"3 3"});
  const legend = document.createElement("div");
  legend.className = "chart-key";
  for (const {label,color,values} of series) {
    element("polyline",{points:values.map((v,j) => [x(j),y(v)].join(",")).join(" "),fill:"none",stroke:color,"stroke-width":2});
    if (i >= 0) element("circle",{cx:x(i),cy:y(values[i]),r:3,fill:color});
    addKey(legend,label,color);
  }
  target.append(svg,legend);
}

async function showPoint(point, frame = shownFrame) {
  const version = ++pointVersion;
  const search = new URLSearchParams({lon:point.lng,lat:point.lat});
  // The drainage rate is an input, so it can be inspected before any result exists.
  const pointRun = frame?.id.slice(0, 32) || currentRun?.id;
  const drainSearch = new URLSearchParams({lon:point.lng,lat:point.lat,...(pointRun ? {run:pointRun} : {})});
  let drainError = "";
  const drainInfo = await api("/api/drainage/point?" + drainSearch).catch((error) => { drainError = error.message; return null; });
  if (version !== pointVersion) return;
  const drainKind = {assumed: "assumed", sewer: "estimated from facility data", pump: "estimated from facility data"}[drainInfo?.drain_source] ?? "";
  const drain = drainInfo ? "\nDrainage basis: " + drainInfo.basis : "";
  const drainLine = drainInfo ? `Drainage capacity ${num(drainInfo.drain_mm_h)} mm/h` + (drainKind ? `, ${drainKind}` : "") : "";
  if (!frame) {
    el("point-reading").textContent = drainInfo ? drainLine + (drainInfo.spatial_scope === "buffer" ?
      "\nOutside Seoul. Drainage capacity is unverified." : "") : drainError;
    el("point").textContent = drainInfo ? drain.trimStart() + "\nOpen a result to read water depth at this point too." : drainError;
    return;
  }
  try {
    const result = await api("/api/frames/" + frame.id + "/point?" + search);
    if (version !== pointVersion) return;
    const ref = result.reference_depth_m;
    const scopeNote = result.spatial_scope === "buffer" ? "\nOutside Seoul. Drainage capacity is unverified." :
      result.boundary_sensitive ? "\nSensitive to outside drainage in this event. Interpret with caution." : "";
    el("point-reading").textContent = `Simulated water depth ${num(result.depth_m*1000, 1)} mm` +
      (!referenceMode(frame.mode) && ref != null ? `, Reference ${num(ref*1000, 1)} mm` : "") + (drainLine ? "\n" + drainLine : "") + scopeNote;
    const blockState = {active: "flow calculated", receiver: "only inflow from neighbors",
      skipped: "flow calculation skipped"}[result.block_state];
    el("point").textContent =
      "Tile " + result.tile_id + ", " + modeName(frame.mode) +
      (blockState ? "\nBlock " + result.block_id + ": " + blockState + ", in the step before " + formatTime(result.time) : "") +
      (result.rain_interval_mm == null ? "" :
      "\nGauge rainfall: " + num(result.rain_interval_mm) + " mm in 10 min, " + num(result.sliding_mm) +
      " mm in the last 60 min, decaying total " + num(result.decaying_mm) + " mm") +
      (referenceMode(frame.mode) ? "" :
        "\nDepth: Reference " + (ref == null ? "not available" : num(ref*1000,2) + " mm") +
        ", " + modeName(frame.mode) + " " + num(result.depth_m*1000,2) + " mm" +
        (ref == null ? "" : ", difference " + num(result.difference_m*1000,2) + " mm")) +
      (result.max_tile_depth_m == null ? "" : "\nDeepest water in this tile " + num(result.max_tile_depth_m*1000,2) + " mm") + drain;
    renderWindows(frame,result.gauge_indices);
    const detail = await twinPoint(point, frame);
    if (version !== pointVersion) return;
    if (detail) el("point").textContent += "\n" + detail;
  } catch (error) {
    if (version === pointVersion) {
      el("point-reading").textContent = "This point could not be read.";
      el("point").textContent = error.message;
      renderWindows(frame);
    }
  }
}

function setPlayButton(playing) {
  const button = el("play");
  button.classList.toggle("playing", playing);
  button.setAttribute("aria-label", playing ? "Pause" : "Play");
  button.title = playing ? "Pause" : "Play";
}

function stopPlayback() {
  clearInterval(playback);
  playback = undefined;
  setPlayButton(false);
}

function togglePlayback() {
  if (playback) {
    stopPlayback();
    return;
  }
  follow = false;
  if (frameIndex >= timelineFrames().length - 1) void selectFrame(0);
  setPlayButton(true);
  playback = setInterval(() => {
    if (frameIndex >= timelineFrames().length - 1) stopPlayback();
    else void selectFrame(frameIndex + 1);
  }, Number(el("speed").value));
}

function stepFrame(target) {
  const last = timelineFrames().length - 1;
  if (last < 0) return;
  const index = Math.min(last, Math.max(0, target));
  stopPlayback();
  follow = index === frames.length - 1 && !archivedRun;
  void selectFrame(index);
}

async function poll() {
  if (polling || busy || !health?.stream_ready) return;
  polling = true;
  const version = commandVersion;
  try {
    const state = await api("/api/simulation/state");
    if (version !== commandVersion) return;
    if (archivedRun) {
      renderState(state);
      return;
    }
    if (state.run_id !== runId) {
      resetTimeline(state.run_id);
      if (state.run_id) {
        const run = await api(`/api/runs/${state.run_id}`);
        if (version !== commandVersion) return;
        await setRun(run);
        if (version !== commandVersion) return;
        metadata = {...metadata, assumptions: undefined, ...run.map};
        renderMapMetadata();
        updateDomain(metadata.bounds,true);
      }
    }
    const previousStatus = replayState.status;
    renderState(state);
    if (state.frame_count > frames.length) {
      const batch = await api(`/api/simulation/frames?offset=${frames.length}`);
      if (version !== commandVersion || batch.run_id !== runId) return;
      frames.push(...batch.frames);
      renderCharts();
    }
    const completed = state.status === "completed" && previousStatus !== "completed" && state.run_id;
    if (completed) {
      const run = await api(`/api/runs/${state.run_id}`);
      if (version !== commandVersion) return;
      frames = run.frames;
      await setRun(run);
      renderCharts();
    }
    if (follow && frames.length) await selectFrame(frames.length - 1, Boolean(completed));
    else if (completed && frameIndex >= 0) await selectFrame(frameIndex, true);
    else if (frameIndex >= 0 && frames[frameIndex]?.id !== shownFrame?.id) await selectFrame(frameIndex);
    updateTimeline();
    if ((state.status === "completed" || state.status === "error") && previousStatus !== state.status) void refreshHistory();
  } catch {
    if (version === commandVersion) notice("The simulation state could not be loaded. Check that the local server is running.");
  } finally {
    polling = false;
  }
}

async function command(operation, startBody) {
  if (busy) return;
  historyVersion += 1;
  busy = true;
  commandVersion += 1;
  notice("");
  renderState(replayState);
  try {
    const body = operation === "start" ? startBody ?? {...settings(),scenario_id:el("scenario").value,mode:el("mode").value,speed:Number(el("input-speed").value)} : undefined;
    const state = await post(`/api/simulation/${operation}`, body);
    const wasViewingArchive = Boolean(archivedRun);
    if (operation === "start" || operation === "reset") {
      archivedRun=undefined;
      el("history-info").hidden = true;
    }
    if (state.run_id !== runId || (wasViewingArchive && !archivedRun)) resetTimeline(state.run_id);
    if (operation === "start") setupOpen = false;
    if (operation === "start" && state.run_id && state.status !== "error") {
      const run = await api(`/api/runs/${state.run_id}`);
      await setRun(run);
      metadata = {...metadata, assumptions: undefined, ...run.map};
      renderMapMetadata();
      updateDomain(metadata.bounds,true);
    }
    renderState(state);
    if (operation === "reset") await previewRegion(false);
    void refreshHistory();
  } catch (error) {
    notice(error.message);
  } finally {
    busy = false;
    renderState(replayState);
    void poll();
  }
}

function renderMapMetadata() {
  const summary = metadata.drainage;
  const outside = summary?.cells?.assumed ?? metadata.drainage_fallback_cells;
  const drain = {
    facility: `Drainage capacity is estimated from facility data. Cells in Seoul drain up to the branch sewer design intensity of ${num(summary?.sewer_mm_h ?? 78.7)} mm/h; cells in a pumping station catchment are limited to the district pump capacity divided by its catchment area.` +
      (outside ? ` The ${outside.toLocaleString("en-US")} cells outside Seoul use an assumed ${metadata.default_drain_mm_h} mm/h.` : ""),
    assumed: metadata.drainage_raster_source
      ? (metadata.drainage_fallback_cells
        ? `An assumed drainage map is used. Cells without a value use ${metadata.default_drain_mm_h} mm/h.`
        : "An assumed drainage map is used.")
      : `Every cell uses the same assumed drainage rate of ${metadata.default_drain_mm_h} mm/h. Facility data is not used.`,
    mixed: `Cells without a drainage input use an assumed ${metadata.default_drain_mm_h} mm/h.`,
    observed: "Regional drainage inputs are used.",
  }[metadata.drainage_source] ?? "";
  const boundary = metadata.boundary === "open" ? "Water can flow out at the edge of the computed area." : "Water cannot flow out at the edge of the computed area.";
  el("assumptions").textContent = metadata.assumptions ??
    `Water depth is simulated, not observed. Terrain is the FABDEM 30 m grid. Each cell receives the 10 minute rainfall of the nearest Seoul gauge from August 2022, spread evenly over the interval. ${drain} ${boundary}`;
  const stats = el("drainage-summary");
  stats.replaceChildren();
  if (summary?.cells) {
    const total = Object.values(summary.cells).reduce((a, b) => a + b, 0) || 1;
    for (const [label, value] of [
      ["Mean drainage capacity", num(summary.mean_mm_h) + " mm/h"],
      ["Cells limited by pump capacity", percent(summary.cells.pump / total)],
      ["Cells with an assumed rate", percent(summary.cells.assumed / total)],
    ]) {
      const item = document.createElement("div");
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = label;
      dd.textContent = value;
      item.append(dt, dd);
      stats.append(item);
    }
  }
  renderScale();
  el("legend").closest(".legend").hidden = false;
}

function renderScale() {
  if (!metadata) return;
  const drainage = layer === "drainage";
  const bins = drainage ? (metadata.drainage_legend ?? []).map(bin => ({min: bin.min_mm_h, rgb: bin.rgb}))
    : metadata.legend.map(bin => ({min: bin.min_m, rgb: bin.rgb}));
  const local = layer === "local-depth";
  el("legend-title").textContent = drainage ? "Drainage capacity (mm/h)" : local ? "Simulated water depth at 2.5 m (cm)" :
    currentRun?.mode === "sfincs" ? "Water stored per 30 m cell, as depth (cm)" : "Simulated water depth (cm)";
  el("legend-note").textContent = drainage ? "Estimated from facility data; grey is an assumed rate" :
    local ? `Zoom in past level ${twinState.minZoom} to see it. Farther out, water stored per 30 m cell.` : "";
  el("legend-note").hidden = !drainage && !local;
  el("legend-title").title = drainage ? "" : "Depths under 1 mm are not shown";
  el("legend").closest(".depth-key").hidden = ["blocks", "difference", "boundary-sensitivity"].includes(layer);
  el("legend").replaceChildren();
  // A scale, not ranges: each swatch is labelled with the value where it starts.
  bins.forEach((bin, i) => {
    const segment = document.createElement("span");
    const swatch = document.createElement("i");
    segment.className = "legend-bin";
    swatch.style.backgroundColor = `rgb(${bin.rgb.join(",")})`;
    const label = drainage ? String(bin.min) : num(bin.min * 100, 1);
    segment.append(swatch, i === bins.length - 1 ? `${label}+` : label);
    el("legend").append(segment);
  });
}

function setVisibility(view, id, visible) {
  if (view.getLayer(id)) view.setLayoutProperty(id, "visibility", visible ? "visible" : "none");
}

// Gauge circles show the 10-minute rainfall each station reported for the displayed time.
function updateGauges() {
  const gauges = currentRun?.gauges ?? metadata?.gauges ?? [];
  const frame = shownFrame;
  const features = gauges.map((gauge, i) => {
    const place = stations.get(gauge.id) ?? gauge;
    if (place.lon == null) return null;
    const mm = frame?.rain_interval_mm?.[i];
    return {type: "Feature", properties: {mm: mm ?? -1, name: gauge.name},
            geometry: {type: "Point", coordinates: [place.lon, place.lat]}};
  }).filter(Boolean);
  for (const view of readyMaps()) {
    view.getSource("gauges")?.setData({type: "FeatureCollection", features});
    setVisibility(view, "gauges", showGauges);
  }
}

function svgElement(svg, tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text != null) node.textContent = text;
  svg.append(node);
  return node;
}

function chartFrame(label, height) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 400 ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", label);
  return svg;
}

function chartKey(entries) {
  const key = document.createElement("div");
  key.className = "chart-key";
  for (const [name, color] of entries) addKey(key, name, color);
  return key;
}

function seriesByMode() {
  return {
    stream: frames.filter(item => !referenceMode(item.mode)),
    reference: referenceFrames.length ? referenceFrames : frames.filter(item => referenceMode(item.mode)),
  };
}

function renderCharts() {
  renderTrack();
  renderLatency();
}

function cursor(svg, x, top, bottom) {
  if (frameIndex >= 0) svgElement(svg, "line", {x1: x(frameIndex), x2: x(frameIndex), y1: top - 4, y2: bottom, stroke: tone.cursor, "stroke-width": 1.2});
}

// The bottom timeline: the highest gauge rainfall of every stored time, placed on the event's own clock.
const STEP_MS = 10 * 60 * 1000;
const HOUR_MS = 60 * 60 * 1000;
const KST_MS = 9 * HOUR_MS;
function trackDomain() {
  const timeline = timelineFrames();
  const run = archivedRun ?? currentRun;
  const stamps = timeline.map(item => Date.parse(item.time));
  const scenarioStart = Date.parse(run?.scenario?.start ?? "");
  const scenarioEnd = Date.parse(run?.scenario?.end ?? "");
  const start = Math.min(Number.isFinite(scenarioStart) ? scenarioStart : Infinity, stamps.length ? stamps[0] - STEP_MS : Infinity);
  const end = Math.max(Number.isFinite(scenarioEnd) ? scenarioEnd : -Infinity, stamps.length ? stamps.at(-1) : -Infinity);
  return {timeline, stamps, start, end};
}

function renderTrack() {
  const target = el("timeline");
  const width = target.clientWidth, height = target.clientHeight;
  if (!width || !height) return;
  const {timeline, stamps, start, end} = trackDomain();
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("aria-hidden", "true");
  const left = 28, right = width - 4, top = 8, bottom = height - 24;
  if (!(end > start)) {
    svgElement(svg, "line", {x1: left, x2: right, y1: bottom + .5, y2: bottom + .5, stroke: tone.axis});
    target.replaceChildren(svg);
    return;
  }
  const x = (t) => left + (right - left) * (t - start) / (end - start);
  // A fixed floor keeps the scale still while a run fills in, so early bars never look heavier than they are.
  const ceiling = Math.max(30, Math.ceil(Math.max(0, ...timeline.map(item => item.rain_max_mm ?? 0)) / 10) * 10);
  const y = (value) => bottom - (bottom - top) * value / ceiling;
  const defs = svgElement(svg, "defs", {});
  const hatch = svgElement(defs, "pattern", {id: "track-hatch", width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)"});
  svgElement(hatch, "line", {x1: 0, x2: 0, y1: 0, y2: 6, stroke: token("--control-border", "#c8c8c8"), "stroke-width": 1.5});
  svgElement(svg, "line", {x1: left, x2: right, y1: y(ceiling) + .5, y2: y(ceiling) + .5, stroke: tone.grid});
  svgElement(svg, "text", {x: left - 6, y: y(ceiling) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, num(ceiling, 0));
  svgElement(svg, "text", {x: left - 6, y: bottom + 1, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, "0");
  // Zero rainfall is the bare baseline; missing records are hatched; times not computed are a plain grey band.
  const band = (from, to, label, missing) => {
    if (x(to) - x(from) < 1) return;
    svgElement(svg, "rect", {x: x(from), y: top, width: x(to) - x(from), height: bottom - top, fill: missing ? "url(#track-hatch)" : token("--surface", "#f5f5f5")});
    if (label && x(to) - x(from) > 120) {
      const middle = (x(from) + x(to)) / 2;
      if (missing) svgElement(svg, "rect", {x: middle - 34, y: (top + bottom) / 2 - 10, width: 68, height: 20, fill: token("--canvas", "#fff")});
      svgElement(svg, "text", {x: middle, y: (top + bottom) / 2 + 5, fill: tone.axis, "font-size": 13, "text-anchor": "middle"}, label);
    }
  };
  const running = !archivedRun && ["running", "paused"].includes(replayState.status);
  if (!stamps.length) band(start, end, running ? "Not computed yet" : "Not computed");
  else {
    if (stamps[0] - STEP_MS > start) band(start, stamps[0] - STEP_MS, "Not computed");
    stamps.forEach((t, i) => { if (i && t - stamps[i - 1] > STEP_MS * 1.5) band(stamps[i - 1], t - STEP_MS, "No data", true); });
    if (stamps.at(-1) < end) band(stamps.at(-1), end, running ? "Not computed yet" : "Not computed");
  }
  svgElement(svg, "line", {x1: left, x2: right, y1: bottom + .5, y2: bottom + .5, stroke: tone.axis});
  // Hour ticks on Seoul time; midnight is labelled with the date.
  const span = (end - start) / HOUR_MS;
  const every = (span <= 12 ? 2 : span <= 30 ? 3 : 6) * HOUR_MS;
  for (let t = Math.ceil((start + KST_MS) / every) * every - KST_MS; t <= end; t += every) {
    const midnight = ((t + KST_MS) % (24 * HOUR_MS)) === 0;
    svgElement(svg, "line", {x1: x(t), x2: x(t), y1: bottom, y2: bottom + 5, stroke: tone.axis});
    svgElement(svg, "text", {x: x(t), y: height - 4, fill: midnight ? tone.cursor : tone.axis, "font-size": 13, "text-anchor": "middle"},
      midnight ? dayFormat.format(new Date(t)) : clockFormat.format(new Date(t)));
  }
  const barWidth = Math.max(1, x(start + STEP_MS) - x(start) - 1);
  timeline.forEach((item, i) => {
    const value = item.rain_max_mm;
    if (value == null) {
      svgElement(svg, "rect", {x: x(stamps[i]) - barWidth, y: top, width: barWidth, height: bottom - top, fill: "url(#track-hatch)"});
      return;
    }
    if (value <= 0) return;
    svgElement(svg, "rect", {x: x(stamps[i]) - barWidth, y: y(value), width: barWidth, height: bottom - y(value), fill: tone.rain});
  });
  // A reused Reference already covers the whole event, so the part Optimized has not reached is veiled over its bars.
  const computedEnd = frames.length && frames.length < timeline.length ? Date.parse(frames.at(-1).time) : null;
  if (computedEnd && computedEnd < end) {
    svgElement(svg, "rect", {x: x(computedEnd), y: top - 2, width: x(end) - x(computedEnd), height: bottom - top + 2, fill: token("--canvas", "#fff"), "fill-opacity": .78});
    if (x(end) - x(computedEnd) > 120) svgElement(svg, "text", {x: (x(computedEnd) + x(end)) / 2, y: (top + bottom) / 2 + 5, fill: tone.axis, "font-size": 13, "text-anchor": "middle"}, running ? "Not computed yet" : "Optimized not computed");
  }
  if (frameIndex >= 0 && stamps[frameIndex] != null) {
    const cx = Math.round(x(stamps[frameIndex]) - barWidth / 2) + .5;
    svgElement(svg, "line", {x1: cx, x2: cx, y1: top - 8, y2: bottom, stroke: tone.cursor, "stroke-width": 2});
    svgElement(svg, "rect", {x: cx - 4, y: top - 8, width: 8, height: 4, fill: tone.cursor});
    svgElement(svg, "circle", {cx, cy: bottom, r: 5, fill: token("--canvas", "#fff"), stroke: tone.cursor, "stroke-width": 2});
  }
  target.replaceChildren(svg);
}

function trackIndexAt(clientX) {
  const {stamps, start, end} = trackDomain();
  if (!stamps.length) return -1;
  const box = el("timeline").getBoundingClientRect();
  const left = 28, right = box.width - 4;
  const t = start + (end - start) * (clientX - box.left - left) / (right - left) + STEP_MS / 2;
  let nearest = 0;
  for (let i = 1; i < stamps.length; i++) if (Math.abs(stamps[i] - t) < Math.abs(stamps[nearest] - t)) nearest = i;
  return nearest;
}
el("timeline").addEventListener("pointerdown", (event) => {
  const track = el("timeline");
  if (track.getAttribute("aria-disabled") === "true") return;
  track.setPointerCapture(event.pointerId);
  track.focus({preventScroll: true});
  const scrub = (moveEvent) => {
    const index = trackIndexAt(moveEvent.clientX);
    if (index >= 0 && index !== frameIndex) stepFrame(index);
  };
  scrub(event);
  const stop = () => {
    track.removeEventListener("pointermove", scrub);
    track.removeEventListener("pointerup", stop);
    track.removeEventListener("pointercancel", stop);
  };
  track.addEventListener("pointermove", scrub);
  track.addEventListener("pointerup", stop);
  track.addEventListener("pointercancel", stop);
});
el("timeline").addEventListener("keydown", (event) => {
  const last = timelineFrames().length - 1;
  const target = {Home: 0, End: last, PageUp: frameIndex - 6, PageDown: frameIndex + 6}[event.key];
  if (target == null) return;
  event.preventDefault();
  stepFrame(target);
});
new ResizeObserver(() => renderTrack()).observe(el("timeline"));

// Update time per input, with the Optimized active-block share for the same interval.
function renderLatency() {
  const target = el("latency-series");
  target.replaceChildren();
  const timeline = timelineFrames();
  if (!timeline.length) return;
  const {stream, reference} = seriesByMode();
  const n = timeline.length;
  const index = new Map(timeline.map((item, i) => [item.time, i]));
  const left = 58, right = 362, top = 8, bottom = 80;
  const x = (i) => left + (right - left) * (i + .5) / n;
  const maxSeconds = Math.max(.01, ...[...stream, ...reference].map(item => item.update_latency_seconds));
  const y = (value) => bottom - (bottom - top) * value / maxSeconds;
  const svg = chartFrame(`Time to process each 10 min input, up to ${num(maxSeconds, 2)} s`, 92);
  const share = stream.filter(item => index.has(item.time) && item.mode === "optimized" && item.active_block_ratio != null);
  if (share.length) {
    const xs = share.map(item => x(index.get(item.time)));
    const points = share.map((item, i) => [xs[i], bottom - (bottom - top) * item.active_block_ratio].join(","));
    svgElement(svg, "polygon", {points: [`${xs[0]},${bottom}`, ...points, `${xs.at(-1)},${bottom}`].join(" "), fill: tone.active, "fill-opacity": .45});
    svgElement(svg, "text", {x: right + 4, y: top + 4, fill: tone.axis, "font-size": 15}, "100%");
  }
  for (const v of [0, maxSeconds / 2, maxSeconds]) {
    svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
    svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, `${num(v, 2)} s`);
  }
  for (const [series, color, dash] of [[reference, tone.reference, "4 3"], [stream, tone.optimized, ""]]) {
    const points = series.filter(item => index.has(item.time))
      .map(item => [x(index.get(item.time)), y(item.update_latency_seconds)].join(",")).join(" ");
    if (points) svgElement(svg, "polyline", {points, fill: "none", stroke: color, "stroke-width": 1.6, "stroke-dasharray": dash});
  }
  cursor(svg, x, top, bottom);
  target.append(svg, chartKey([
    [methodTitle(stream[0]?.mode ?? "optimized"), tone.optimized], ["Reference", tone.reference], ...(share.length ? [["Share of blocks calculated", tone.active]] : []),
  ]));
}

async function initMap() {
  metadata = await api("/api/map");
  stations = new globalThis.Map(metadata.gauges.map(gauge => [gauge.id, gauge]));
  renderMapMetadata();
  updateDomain(metadata.bounds);
  if (!health.map_ready) throw new Error("Map files are missing. See the data preparation step in the running guide.");
  const {Map, Marker, ScaleControl, AttributionControl} = await import("/assets/vendor/maplibre-gl.mjs");
  const [west, south, east, north] = metadata.bounds;
  const bounds = [[west, south], [east, north]];
  const tileTemplate = `${window.location.origin}/api/terrain/{z}/{x}/{y}.png`;
  const rasterBounds = [126.7,37.4,127.2,37.72];
  const cityBoundary = await api("/api/map/seoul");
  const coverage = metadata.dem_bounds.map(([w,s,e,n])=>polygon([Math.max(w,126.7),Math.max(s,37.4),Math.min(e,127.2),Math.min(n,37.72)]));
  const createMap = (container) => new Map({
    container, bounds, fitBoundsOptions: {padding: 45},
    pitch: 0, maxPitch: 70, maxZoom: 17, minZoom: 8, attributionControl: false,
    style: {
      version: 8,
      sources: {
        dem: {type: "raster-dem", tiles: [tileTemplate], tileSize: 256, maxzoom: 13, bounds: rasterBounds, encoding: "terrarium",
              attribution: '<a href="https://doi.org/10.5523/bris.s5hqmjcdj8yo2ibzi9b4ew3sn">FABDEM V1-2, Bristol/Fathom, CC BY-NC-SA 4.0</a>'},
        osm: {type: "raster", tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"], tileSize: 256,
              maxzoom: 19, attribution: '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>'},
        "twin-dem": {type: "raster-dem", tiles: [`${window.location.origin}/api/twin/terrain/{z}/{x}/{y}.png`], tileSize: 256,
              maxzoom: 15, bounds: rasterBounds, encoding: "terrarium",
              attribution: "Terrain reconstructed from NGII 1:5,000 contours and spot heights"},
        coverage: {type:"geojson",data:{type:"FeatureCollection",features:coverage}},
        draft: {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        gauges: {type:"geojson",data:{type:"FeatureCollection",features:[]},attribution:"Seoul Open Data OA-1168 rainfall"},
        analysis: {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        "analysis-outline": {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        selection: {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        regions: {type:"geojson",data:regionBoundaries ?? {type:"FeatureCollection",features:[]},promoteId:"code",
                  attribution:"Statistics Korea SGIS boundaries 2022-07-01 (KOGL Type 1), vuski/admdongkor (CC BY 4.0)"},
        pumps: {type:"geojson",data:"/api/map/pumps",attribution:"Seoul Open Data OA-21179 pumping stations"},
        city: {type:"geojson",data:cityBoundary, attribution:"Statistics Korea SGIS city boundary (2025)"},
        domain: {type: "geojson", data: {
          type: "Feature", properties: {},
          geometry: {type: "Polygon", coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]]]},
        }},
        outside: {type: "geojson", data: outsideMask(polygon(metadata.bounds).geometry)},
      },
      layers: [
        {id: "background", type: "background", paint: {"background-color": tone.background}},
        {id: "streets", type: "raster", source: "osm", layout: {visibility: "none"}, paint: {"raster-opacity": .82, "raster-saturation": -.55}},
        {id: "relief", type: "hillshade", source: "dem", paint: {"hillshade-shadow-color": tone.hillShadow, "hillshade-highlight-color": tone.hillHighlight, "hillshade-exaggeration": .1}},
        {id: "relief-twin", type: "hillshade", source: "twin-dem", layout: {visibility: "none"}, paint: {"hillshade-shadow-color": tone.hillShadow, "hillshade-highlight-color": tone.hillHighlight, "hillshade-exaggeration": .1}},
        {id:"coverage-outline",type:"line",source:"coverage",layout:{visibility:"none"},paint:{"line-color":tone.coverage,"line-width":1.5,"line-dasharray":[5,3]}},
        {id: "outside-fill", type: "fill", source: "outside", paint: {"fill-color": tone.outside, "fill-opacity": .62}},
        {id: "domain-outline", type: "line", source: "domain", paint: {"line-color": tone.domain, "line-width": 1.25, "line-dasharray": [3, 2]}},
        {id:"city-outline",type:"line",source:"city",paint:{"line-color":tone.city,"line-width":1.25}},
        {id: "draft-outline", type: "line", source: "draft", paint: {"line-color": tone.draft, "line-width": 2, "line-dasharray": [3, 2]}},
        {id: "pumps", type: "circle", source: "pumps", layout: {visibility: "none"}, paint: {
          "circle-radius": ["interpolate", ["linear"], ["zoom"], 9, 3, 14, 7],
          "circle-color": ["case", ["==", ["get", "rate_mm_h"], null], "#8a8a8a",
            ["step", ["get", "rate_mm_h"], "#d64c34", 40, "#f0964a", 55, "#e0b23c", 70, "#3c8caf"]],
          "circle-stroke-color": "#fff", "circle-stroke-width": 1.5,
        }},
        {id: "region-fill", type: "fill", source: "regions", filter: ["==", ["get", "level"], "district"], paint: {
          "fill-color": ["step", ["coalesce", ["feature-state", "share"], -1], "rgba(0,0,0,0)", 0, "#f3f0e4", .01, "#f6d9a8",
            .05, "#f0a868", .15, "#d9663a", .3, "#9e2f22"],
          "fill-opacity": 0,
        }},
        {id: "region-dong-line", type: "line", source: "regions", minzoom: 11, filter: ["==", ["get", "level"], "dong"],
          paint: {"line-color": tone.region, "line-width": .5, "line-opacity": .45}},
        {id: "region-line", type: "line", source: "regions", filter: ["==", ["get", "level"], "district"],
          paint: {"line-color": tone.region, "line-width": ["interpolate", ["linear"], ["zoom"], 9, .5, 13, 1], "line-opacity": .7}},
        {id: "selection-fill", type: "fill", source: "selection", paint: {"fill-color": tone.select, "fill-opacity": .06}},
        {id: "selection-line", type: "line", source: "selection", paint: {"line-color": tone.select, "line-width": 2.5}},
        // Areas an answer points at: dashed, so they never read as the user's own solid selection.
        {id: "analysis-fill", type: "fill", source: "analysis", paint: {"fill-color": tone.analysis, "fill-opacity": .08}},
        {id: "analysis-line", type: "line", source: "analysis-outline", layout: {"line-join": "round"}, paint: {"line-width": 2.5,
          "line-color": tone.analysis, "line-dasharray": [2, 1.5]}},
        {id: "gauges", type: "circle", source: "gauges", paint: {
          "circle-radius": ["case", ["<", ["get", "mm"], 0], 4,
            ["interpolate", ["linear"], ["get", "mm"], 0, 4, 5, 7, 15, 11, 30, 16]],
          "circle-color": ["case", ["<", ["get", "mm"], 0], "#ffffff",
            ["interpolate", ["linear"], ["get", "mm"], 0, "#e8f3f7", 5, "#82C3D4", 15, tone.rain, 30, "#243B66"]],
          "circle-opacity": .9, "circle-stroke-color": "#243B66", "circle-stroke-width": 1.2,
        }},
      ],

    },
  });
  map = createMap("map");
  referenceMap = createMap("reference-map");
  for (const [from, to] of [[map, referenceMap], [referenceMap, map]]) {
    from.on("move", () => {
      if (syncCamera) return;
      syncCamera = true;
      to.jumpTo({center:from.getCenter(), zoom:from.getZoom(), bearing:from.getBearing(), pitch:from.getPitch()});
      syncCamera = false;
    });
  }
  referenceMap.addControl(new AttributionControl({compact: true}), "bottom-right");
  referenceMap.on("load", () => {
    referenceReady = true;
    showHighlight(referenceMap);
    applyMapStyleState(referenceMap);
    updateDomain(mapBounds);
    updateGauges();
    if (frameIndex >= 0 || layer !== "depth") void selectFrame(frameIndex, true);
  });
  referenceMap.on("click", (event) => {
    if (!selecting) choosePoint(event.lngLat, Marker);
  });
  map.addControl(new ScaleControl({unit: "metric"}), "bottom-left");
  map.addControl(new AttributionControl({compact: true}), "bottom-right");
  map.on("error", (event) => {
    if (event.sourceId === "osm") {
      mapMessage("The street map could not be loaded. Terrain and water depth still work.");
    } else if (event.sourceId === "dem") {
      mapMessage("Terrain could not be loaded. Check that the local server is running.");
    } else {
      console.error(event.error);
    }
  });
  map.on("load", () => {
    mapReady = true;
    showHighlight(map);
    applyMapStyleState(map);
    // Attribution stays folded behind its button; MapLibre opens it whenever a source adds a credit.
    const foldAttribution = () => { for (const view of [map, referenceMap]) view.getContainer().querySelector(".maplibregl-ctrl-attrib")?.classList.remove("maplibregl-compact-show"); };
    foldAttribution();
    map.once("idle", foldAttribution);
    el("map-loading").hidden = true;
    updateDomain(mapBounds, true);
    map.jumpTo({pitch: 0});
    for (const id of ["fit", "fit-seoul", "zoom-in", "zoom-out", "streets", "gauges", "select-analysis-area", "view-3d"]) el(id).disabled = false;
    initTwin();
    for (const id of ["region-lines", "region-choropleth"]) el(id).disabled = !regionBoundaries;
    updateGauges();
    renderState(replayState);
    if (frameIndex >= 0 || layer !== "depth") void selectFrame(frameIndex, true);
  });
  el("gauges").addEventListener("click", () => {
    showGauges = el("gauges").getAttribute("aria-pressed") !== "true";
    el("gauges").setAttribute("aria-pressed", showGauges);
    updateGauges();
  });
  el("fit").addEventListener("click", () => fitRegion(mapBounds, 400));
  el("fit-seoul").addEventListener("click", () => fitRegion(presets.seoul, 400));
  el("zoom-in").addEventListener("click", () => { fittedBounds = undefined; map.zoomIn({duration: 200}); });
  el("zoom-out").addEventListener("click", () => { fittedBounds = undefined; map.zoomOut({duration: 200}); });
  el("streets").addEventListener("click", () => {
    const enabled = el("streets").getAttribute("aria-pressed") !== "true";
    el("streets").setAttribute("aria-pressed", enabled);
    for (const view of readyMaps()) view.setLayoutProperty("streets", "visibility", enabled ? "visible" : "none");
    if (!enabled) mapMessage("");
  });
  map.on("moveend", saveUiState);
  for (const view of [map, referenceMap]) view.on("movestart", (event) => { if (event.originalEvent) fittedBounds = undefined; });
  map.on("click", (event) => {
    if (selecting) {
      if (!firstCorner) {
        firstCorner = event.lngLat;
        el("selection-hint").textContent = "Click the opposite corner";
      } else if (selectionPurpose === "analysis") {
        const bounds = [Math.min(firstCorner.lng,event.lngLat.lng),Math.min(firstCorner.lat,event.lngLat.lat),
                        Math.max(firstCorner.lng,event.lngLat.lng),Math.max(firstCorner.lat,event.lngLat.lat)];
        setAreaSelection(false, true);
        selectRegion({level: "bbox", code: "", bounds, label: "Drawn area"});
        el("select-analysis-area").focus();
      } else {
        selectedBounds = [Math.min(firstCorner.lng,event.lngLat.lng),Math.min(firstCorner.lat,event.lngLat.lat),
                          Math.max(firstCorner.lng,event.lngLat.lng),Math.max(firstCorner.lat,event.lngLat.lat)];
        el("area").value = "custom";
        el("area").querySelector('[value="custom"]').textContent = "Custom area";
        setAreaSelection(false, true);
        void previewRegion(false);
        openPanel("setup-panel", false);
        el("primary").focus();
      }
      return;
    }
    choosePoint(event.lngLat, Marker);
  });
}

async function init() {
  try {
    [health, catalog] = await Promise.all([api("/api/health"), api("/api/scenarios")]);
    renderScenarios();
    el("question").disabled = el("ask").disabled = !health.agent_ready;
    el("agent-availability").hidden = health.agent_ready;
    el("agent-availability").textContent = "Questions need an Upstage API key. Add UPSTAGE_API_KEY to the server's .env file and restart the server. Everything else works without it.";
    renderState({status: health.stream_ready ? "ready" : "error", error: health.error});
    if (health.regions_ready) {
      [regionCatalog, regionBoundaries] = await Promise.all([api("/api/regions"), api("/api/regions/boundaries")]).catch(() => []);
      if (regionCatalog) el("region-source").textContent = `Regions are Statistics Korea SGIS neighborhood boundaries of July 1, 2022. A cell counts only if its center is inside the 2025 Seoul boundary and a 2022 neighborhood. Licence: ${regionCatalog.source.license}.`;
    }
    if (!regionBoundaries) el("region-status").textContent = "Region boundaries are missing, so region statistics are not available. Run python -m antiflood.prepare to create them.";
    restoreUiState();
    await initMap();
    await previewRegion(false);
    const runs = await refreshHistory();
    if (health.stream_ready) {
      await poll();
      // A first visit opens a finished Seoul-wide comparison, preferring the rainfall period offered for a new simulation.
      const complete = runs.filter(run => run.reference_id && run.mode === "optimized" && run.status === "completed" &&
        run.map.drainage_source === "facility" && run.frame_count === run.scenario.interval_count &&
        presetKey(run.map.bounds) === "seoul");
      const demo = complete.find(run => catalog.some(item => item.id === run.scenario.id)) ?? complete[0];
      const remembered = runs.find(run => run.id === savedUi.runId);
      if (!replayState.run_id && (remembered || demo)) {
        chooseHistory((remembered || demo).id);
        await openHistory(false, remembered ? savedUi.frameId : undefined);
        if (archivedRun?.boundary_sensitivity && savedUi.layer === "boundary-sensitivity") {
          document.querySelector('[data-layer="boundary-sensitivity"]').click();
        }
        if (remembered && savedUi.center && mapReady && cameraShowsArea(savedUi.center, savedUi.zoom, mapBounds)) {
          fittedBounds = undefined;
          map.jumpTo({center: savedUi.center, zoom: savedUi.zoom});
        }
      }
      window.setInterval(poll, 700);
    }
    void pollStream();
    window.setInterval(pollStream, 2000);
    openPanel(savedUi.mode && modeInfo[savedUi.mode] ? savedUi.mode : "simulation", false);
  } catch (error) {
    el("map-loading").hidden = true;
    mapMessage(health ? error.message : "Cannot reach the local server. Start it, then reload this page.");
    renderState({status: "error", error: health?.error});
  }
}

el("primary").addEventListener("click", () => command("start"));
el("pause").addEventListener("click", () => command(el("pause").dataset.operation));
el("reset").addEventListener("click", () => command("reset"));
el("new-run").addEventListener("click", () => openSetup(true));
el("close-setup").addEventListener("click", () => openSetup(false));
el("drainage").addEventListener("change", () => {
  el("drain-label").textContent = drainageLabels[el("drainage").value];
});
el("mode").addEventListener("change", () => renderState(replayState));
for (const id of ["drain", "drainage", "threads", "boundary"]) {
  el(id).addEventListener("change", () => { void previewRegion(false); });
}
el("latest").addEventListener("click", () => {
  stopPlayback();
  follow = true;
  void selectFrame(frames.length - 1);
});
// Analysis agent: the server runs the Solar loop; the dashboard sends its context and applies validated actions.
const emptyHighlight = {type: "FeatureCollection", features: []};
let highlight = emptyHighlight;
let analysisId;
let analysisResult;
// A topic fills in its full question; it is offered only when the open result has the data to answer it.
const agentTopics = [
  {label: "Neighborhoods slowest to drain", needs: () => Boolean(regionBoundaries),
    question: "Which five neighborhoods stayed flooded longest after the rain stopped? Show their depth over time and drainage capacity."},
  {label: "Rainfall against flooded share", needs: (run) => Boolean(regionBoundaries) && presetKey(run.map.bounds) === "seoul",
    question: "Which districts had heavy total rainfall but a low flooded share, and which the opposite?"},
  {label: "Smallest time savings", needs: () => hasReference(),
    question: "Find the 10 minute intervals where Optimized was not much faster than Reference."},
];
let topicKey;
function renderTopics() {
  const run = archivedRun ?? currentRun;
  const topics = run && health?.agent_ready ? agentTopics.filter(topic => topic.needs(run)) : [];
  const key = topics.map(topic => topic.label).join("|");
  if (key === topicKey) return;
  topicKey = key;
  el("agent-examples").replaceChildren(...topics.map(topic => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = topic.label;
    button.title = topic.question;
    button.addEventListener("click", () => {
      const question = el("question");
      question.value = topic.question;
      question.focus();
      question.setSelectionRange(question.value.length, question.value.length);
    });
    return button;
  }));
}
const shownRunId = () => archivedRun?.id ?? currentRun?.id ?? runId;
const resultStatus = {
  no_matches: "No result meets the conditions. The conditions were not relaxed.",
  insufficient_data: "The stored data needed for this answer is missing.",
  unsupported: "The stored results cannot answer this question.",
  invalid_plan: "The question could not be turned into an analysis. Name the measure or the region more precisely.",
};
// What the user sees while Solar and Python work: the kind of work, never the internal stage names.
function workingLabel(step) {
  if (!step) return "Reading the question";
  if (step.stage === "solar") return /해석|interpret/i.test(step.label) ? "Interpreting the result" : "Planning the analysis";
  if (step.stage === "analysis") return "Calculating from stored results";
  return "Checking";
}

function formatValue(value, unit) {
  if (value == null || Number.isNaN(value)) return "Not available";
  if (unit === "ratio") return pct(value);
  if (unit === "%") return num(value, 1) + "%";
  if (unit === "%p") return (value > 0 ? "+" : "") + num(value, 1) + "%p";
  if (unit === "m") return metres(value);
  if (unit === "m2") return area(value);
  if (unit === "x") return num(value, 2) + "×";
  if (unit === "count") return num(value, 0);
  if (unit === "h") return num(value, 1) + " h";
  if (unit === "s") return num(value, value < 10 ? 2 : 1) + " s";
  return num(value, 3) + (unit ? " " + unit : "");
}

// One line under the input says what the question will be asked about.
function renderAgentContext() {
  const run = archivedRun ?? currentRun;
  const parts = run ? [areaName(run.map.bounds), shownFrame && formatTime(shownFrame.time),
    regionSelection?.label, selectedPoint && "selected point"].filter(Boolean) : [];
  el("agent-context").textContent = parts.length ? "About " + parts.join(", ") : "Answers use the result open on the map";
  el("agent-context").title = parts.length ? "The question is answered for this context" : "";
  renderTopics();
}

function analysisContext() {
  const bounds = mapReady ? map.getBounds() : undefined;
  return {
    run_id: shownRunId() || undefined,
    frame_id: shownFrame?.id,
    point: selectedPoint ? [selectedPoint.lng, selectedPoint.lat] : undefined,
    view_bounds: bounds ? [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()] : undefined,
    layer, view: compareView ? "compare" : "single",
    region: regionSelection && !regionSelection.bounds
      ? {level: regionSelection.level, code: regionSelection.code, label: regionSelection.label} : undefined,
    selection_bounds: regionSelection?.bounds,
  };
}

// line-gradient needs line geometry, so polygon rings are drawn as their own lines.
function outlines(collection) {
  const rings = (geometry) => geometry.type === "Polygon" ? geometry.coordinates :
    geometry.type === "MultiPolygon" ? geometry.coordinates.flat() : [];
  return {type: "FeatureCollection", features: collection.features.flatMap(feature => feature.geometry ? rings(feature.geometry).map(ring =>
    ({type: "Feature", properties: {}, geometry: {type: "LineString", coordinates: ring}})) : [])};
}
function showHighlight(view) {
  view.getSource("analysis")?.setData(highlight);
  view.getSource("analysis-outline")?.setData(outlines(highlight));
}
function setHighlight(features) {
  highlight = features?.length ? {type: "FeatureCollection", features} : emptyHighlight;
  for (const view of readyMaps()) showHighlight(view);
  el("clear-highlight").hidden = !features?.length;
}

// Old saved answers carried evidence IDs and list markers inside the text.
const plainAnswer = (text) => String(text ?? "").replace(/\s*\[(E\d+(,\s*)?)+\]/g, "").replace(/^- /gm, "")
  .replace(/(\d)\s*[\u2013\u2014]\s*(?=\d)/g, "$1~").replace(/\s*[\u00b7\u318d\u30fb\u2013\u2014]\s*/g, ", ");

function renderAnswer(state) {
  const target = el("answer");
  target.replaceChildren();
  const parts = state.interpretation?.answer ? [
    ["lead", state.interpretation.answer.text],
    ...(state.interpretation.insights ?? []).map(item => ["insight", item.text]),
    ...(state.interpretation.caveats ?? []).map(text => ["caveat", text]),
  ] : plainAnswer(state.answer).split(/\n{2,}/).map((text, i) => [i ? "insight" : "lead", text]);
  for (const [kind, text] of parts) {
    if (!text?.trim()) continue;
    const p = document.createElement("p");
    p.className = kind;
    p.textContent = plainAnswer(text).trim();
    target.append(p);
  }
}

// A result whose meaning does not depend on the map opens in the wide view; a spatial one stays beside the map.
let reportOpen = false;
function placeResult(open) {
  reportOpen = open;
  const result = el("agent-result");
  (open ? el("report-body") : el("agent-status").parentElement).insertBefore(result, open ? null : el("agent-proposal"));
  el("report").hidden = !open;
  // Beside the map the toggle sits with the other result actions; in the wide view it heads the page.
  (open ? document.querySelector("#agent-result .result-head") : document.querySelector(".agent-view-actions")).append(el("toggle-report"));
  // The map's time and peak values say nothing about a result read in the wide view.
  document.body.classList.toggle("report-open", open);
  el("toggle-report").textContent = open ? "Beside the map" : "Wide view";
  result.classList.toggle("wide", open);
  if (analysisResult?.result) renderAgentResult(analysisResult.result, analysisResult.visualization?.run_id ?? analysisResult.result.run_id, analysisResult);
  if (!open) resizeMaps();
}

function renderAnalysis(state) {
  const previous = analysisResult?.status;
  analysisResult = state;
  const running = state.status === "running";
  el("ask").disabled = running || !health?.agent_ready;
  el("cancel-analysis").hidden = !running;
  el("agent-form").classList.toggle("ai-busy", running);
  el("agent-examples").hidden = running || Boolean(state.answer);
  el("agent-status").classList.toggle("working", running);
  el("agent-status").textContent = {
    running: workingLabel(state.steps.findLast?.(item => item.status === "running") ?? state.steps.at(-1)),
    completed: state.saved ? `Saved ${formatTime(state.saved.created_at)}` +
      (state.saved.run_available ? "" : ". The original run is gone, so it cannot be shown on the map.") : resultStatus[state.result?.status] ?? "",
    failed: state.error, cancelled: "Stopped.",
  }[state.status] ?? "";
  const done = !running && Boolean(state.answer);
  el("agent-result").hidden = !done;
  if (!done) {
    if (reportOpen) placeResult(false);
  } else {
    el("result-question").textContent = state.goal;
    renderAnswer(state);
    const chartRun = state.visualization?.run_id ?? state.result?.run_id ?? state.run_id;
    renderAgentResult(state.result, chartRun, state);
    el("apply-view").hidden = !state.visualization;
    el("apply-view").textContent = state.visualization?.run_id === shownRunId() ? "Show on the map" : "Open the analysed run";
    el("save-analysis").hidden = state.status !== "completed" || Boolean(state.saved);
    if (previous === "running") {
      el("save-analysis").disabled = false;
      el("save-analysis").textContent = "Save";
      placeResult(activeMode === "analysis" && state.result?.view === "report");
    }
  }
  const proposal = state.proposal;
  el("agent-proposal").hidden = !proposal || running;
  if (proposal) {
    const changed = Object.entries(proposal.changed).map(([key, [from, to]]) => `${key} from ${from} to ${to}`).join(", ");
    el("proposal-text").textContent = `${proposal.purpose}
Changes: ${changed}. Area, rainfall event and ${proposal.settings.threads} CPU threads stay the same.
` +
      `Computes ${proposal.cells.toLocaleString("en-US")} grid cells over ${proposal.intervals} intervals of 10 min.`;
    el("approve-proposal").disabled = ["running", "paused"].includes(replayState.status);
  }
}

async function pollAnalysis(id) {
  while (id === analysisId) {
    let state;
    try {
      state = await api("/api/agent/analyses/" + id);
    } catch (error) {
      el("agent-status").textContent = error.message;
      el("ask").disabled = false;
      return;
    }
    if (id !== analysisId) return;
    renderAnalysis(state);
    if (state.status !== "running") {
      // Only the highlight is applied on its own; moving the camera or the time waits for "Show on the map".
      if (state.visualization?.run_id === shownRunId()) await applyVisualization(state.visualization, false);
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 700));
  }
}

async function applyVisualization(visualization, move = true) {
  if (!move) {
    const marked = visualization.actions.find(action => action.type === "highlight");
    if (marked) setHighlight(marked.features);
    return;
  }
  if (visualization.run_id !== shownRunId()) {
    if (!historyRuns.some(run => run.id === visualization.run_id)) await refreshHistory();
    chooseHistory(visualization.run_id);
    await openHistory(false);
    if (visualization.run_id !== shownRunId()) return;
  }
  for (const action of visualization.actions) {
    if (action.type === "set_view") {
      if (action.view === "compare") {
        chooseCompareView("split");
        openPanel("comparison", false);
      } else setCompare(false);
    }
    else if (action.type === "set_layer") {
      const option = document.querySelector(`[data-layer="${action.layer}"]`);
      if (option && option.getAttribute("aria-pressed") !== "true") option.click();
    }
    else if (action.type === "highlight") setHighlight(action.features);
    else if (action.type === "fit_bounds" && mapReady) {
      const [w, s, e, n] = action.bounds;
      fittedBounds = undefined;
      map.fitBounds([[w, s], [e, n]], {padding: fitPadding(60), maxZoom: 15, duration: 600});
    }
  }
  const target = visualization.actions.find(action => action.type === "select_frame");
  const index = target ? frames.findIndex(frame => frame.id === target.frame_id) : -1;
  if (index >= 0) {
    stopPlayback();
    follow = index === frames.length - 1;
    await selectFrame(index);
  }
}

const eventNames = {extreme: "extreme", localized: "localized", widespread_long: "long and widespread", weak: "light rain", dry: "no rain"};
const fixedConditionNames = {
  event: (value) => `${eventNames[value] ?? value} rainfall event`,
  threads: (value) => `${value} CPU threads`,
  block_cells: (value) => `blocks of ${value}×${value} cells`,
  drainage_scale: (value) => `drainage capacity multiplier ${value}`,
  queue: (value) => `queue size ${value}`,
};

function selectFrameById(frameId) {
  const index = frames.findIndex(frame => frame.id === frameId);
  if (index < 0) return;
  stopPlayback();
  follow = false;
  if (reportOpen) placeResult(false);
  void selectFrame(index).then(() => analysisResult && renderAnalysis(analysisResult));
}

// A region named in a result: back to the map, select it and mark it as touched by the AI.
async function showResultRegion(row) {
  if (!mapReady || !row.level || !regionFeature(row.code)) return;
  const resultRun = analysisResult?.result?.run_id ?? analysisResult?.run_id;
  if (resultRun && resultRun !== shownRunId()) {
    try {
      if (!historyRuns.some(run => run.id === resultRun)) await refreshHistory();
      chooseHistory(resultRun);
      await openHistory(false);
      if (resultRun !== shownRunId()) return;
    } catch (error) {
      el("agent-status").textContent = error.message;
      return;
    }
  }
  if (reportOpen) placeResult(false);
  selectRegion({level: row.level, code: row.code, label: displayText(row.label.replace(/^\d+\.\s*/, ""))}, true);
}

// "08-08 18:40 KST" from the server, shown as the time player writes times.
const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const kstText = (value) => displayText(String(value).replace(/(\d{2})-(\d{2}) (\d{2}:\d{2}) KST/g, (_, m, d, t) => `${monthNames[m - 1]} ${+d}, ${t}`));

function cellText(row, column) {
  const value = row[column.key];
  if (column.unit == null) return value == null ? "" : kstText(value);
  return (column.censored_key && row[column.censored_key] ? "at least " : "") + formatValue(value, column.unit);
}

function renderAgentResult(result, resultRun, state) {
  const table = el("agent-table");
  table.replaceChildren();
  el("agent-gaps").replaceChildren(...(result?.coverage ?? []).filter(item => !item.done).map(item => {
    const li = document.createElement("li");
    li.textContent = `${displayText(item.text)}: ${displayText(item.reason ?? "could not be calculated.")}`;
    return li;
  }));
  renderAgentCharts(result?.charts ?? [], resultRun, Boolean(result?.table?.rows?.length));
  el("toggle-report").hidden = !result?.table?.rows?.length && !result?.charts?.length;
  renderBasis(result, state);
  if (!result?.table?.rows?.length) return;
  const sortKey = result.table.sort_key;
  const sortValues = result.table.rows.map(row => row[sortKey]).filter(Number.isFinite);
  const sortMax = Math.max(...sortValues, 1e-9);
  const element = document.createElement("table");
  const head = element.createTHead().insertRow();
  // Every column the plan computed is something the question asked for, so none is dropped beside the map; the table scrolls instead.
  const columns = result.table.columns.filter(column => !column.key.endsWith("_censored"));
  const ranked = result.table.rows.some(row => row.rank != null) && !columns.some(c => c.key === "group");
  for (const column of columns) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = column.label;
    if (column.unit != null) th.className = "number";
    if (column.key === sortKey) th.classList.add("sorted");
    head.append(th);
  }
  const body = element.createTBody();
  for (const row of result.table.rows) {
    const tr = body.insertRow();
    for (const column of columns) {
      const cell = tr.insertCell();
      const text = cellText(row, column);
      if (column.unit != null) cell.className = "number";
      if (column.key === "label" && ranked && row.rank != null) {
        const rank = document.createElement("span");
        rank.className = "rank";
        rank.textContent = row.rank;
        cell.append(rank);
      }
      if (column.key === "label" && row.level && regionFeature(row.code)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "link-button";
        button.textContent = text;
        button.title = "Show this region on the map";
        button.addEventListener("click", () => showResultRegion(row));
        cell.append(button);
      } else if (column.key === "time" && row.frame_id && resultRun === shownRunId()) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "link-button";
        button.textContent = text;
        button.title = "Go to this time";
        button.addEventListener("click", () => selectFrameById(row.frame_id));
        cell.append(button);
      } else if (column.key === sortKey && Number.isFinite(row[sortKey]) && sortValues.length > 1) {
        cell.classList.add("with-bar");
        const bar = document.createElement("i");
        bar.style.width = `${Math.max(2, 100 * Math.abs(row[sortKey]) / sortMax)}%`;
        bar.setAttribute("aria-hidden", "true");
        cell.append(bar, text);
      } else {
        cell.append(text);
      }
    }
  }
  table.append(element);
  if (result.table.total_rows > result.table.shown_rows) {
    const note = document.createElement("p");
    note.className = "chart-note";
    note.textContent = `${result.table.shown_rows} of ${result.table.total_rows}`;
    table.append(note);
  }
}

// What a reader needs to check the answer: what was analysed, how each number is defined, and what it cannot show.
function renderBasis(result, state) {
  const scope = el("agent-scope");
  scope.replaceChildren();
  el("agent-limits").replaceChildren();
  el("agent-evidence").hidden = !result;
  if (!result) return;
  const fixed = Object.entries(result.scope?.fixed_conditions ?? {})
    .filter(([key, value]) => fixedConditionNames[key] && value != null && typeof value !== "object")
    .map(([key, value]) => fixedConditionNames[key](value)).join(", ");
  const conditions = (result.conditions ?? []).filter(text => !/^(고정 조건|Fixed):/.test(text));
  const analysedRun = historyRuns.find(run => run.id === (state?.run_id ?? state?.saved?.run_id));
  const runLabel = analysedRun ? runTitle(analysedRun) : state?.run_label?.replace(/ \([0-9a-f]{6}\)$/, "");
  const entries = [
    ["Result", result.experiment ? `Experiment: ${result.experiment.title}` : runLabel],
    ["Area", result.scope?.region], ["Time", result.scope?.time], ["Conditions", conditions.join(", ")], ["Held fixed", fixed],
    ...(result.metrics ?? []).map(metric => [metric.label, metric.description]),
    ...(result.notes ?? []).map(text => ["Note", text]),
  ];
  for (const [term, text] of entries) {
    if (!text) continue;
    const row = document.createElement("div");
    const dt = document.createElement("dt");
    dt.textContent = term;
    const dd = document.createElement("dd");
    dd.textContent = kstText(text);
    row.append(dt, dd);
    scope.append(row);
  }
  el("agent-limits").replaceChildren(...(result.limitations ?? []).map(text => {
    const li = document.createElement("li");
    li.textContent = kstText(text);
    return li;
  }));
}

function renderAgentCharts(charts, chartRun, hasTable) {
  el("agent-chart").replaceChildren();
  // A bar chart of the sorted column repeats the table; the table draws that column as bars instead.
  for (const chart of charts) if (!(hasTable && chart.kind === "bars")) renderAgentChart(chart, chartRun);
}

const seriesColors = () => [tone.depth, tone.select, tone.active, tone.rainMean, tone.extra, tone.reference];

const axisValue = (value, unit) => value === 0 ? "0" : formatValue(value, unit);

function chartFigure(title) {
  const figure = document.createElement("figure");
  figure.className = "agent-chart";
  const heading = document.createElement("figcaption");
  heading.textContent = title;
  figure.append(heading);
  el("agent-chart").append(figure);
  return figure;
}

// A line that stops where a value is missing instead of bridging the gap.
function brokenLine(svg, points, attrs) {
  let d = "";
  let open = false;
  for (const point of points) {
    if (!point) { open = false; continue; }
    d += `${open ? "L" : "M"}${point[0].toFixed(1)},${point[1].toFixed(1)}`;
    open = true;
  }
  if (d) svgElement(svg, "path", {d, fill: "none", "stroke-linejoin": "round", ...attrs});
}

// Series of one unit share a figure; different units never share an axis.
function unitGroups(series) {
  const groups = new Map();
  for (const item of series) groups.set(item.unit, [...(groups.get(item.unit) ?? []), item]);
  return [...groups].slice(0, 4);
}
const metricName = (label) => label.replace(/\s*\(.*\)$/, "").replace(/,.*$/, "");
const groupTitle = (members) => [...new Set(members.map(series => metricName(series.label)))].join(", ");

function renderAgentChart(chart, chartRun) {
  if (!chart) return;
  const sameRun = chartRun === shownRunId();
  if (chart.kind === "xy") return renderXyChart(chart);
  const figure = chart.kind === "series" ? null : chartFigure(chart.title);
  if (chart.kind === "scatter") return renderScatterChart(figure, chart);
  if (chart.kind === "bars") {
    const maximum = Math.max(...chart.rows.map(row => row.value ?? 0), 1e-9);
    for (const row of chart.rows) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "bar-row";
      const bar = document.createElement("i");
      bar.style.width = `${Math.max(2, 100 * (row.value ?? 0) / maximum)}%`;
      const label = document.createElement("span");
      label.textContent = displayText(row.label);
      const value = document.createElement("span");
      value.textContent = formatValue(row.value, chart.unit);
      button.append(label, bar, value);
      button.disabled = !row.code;
      button.addEventListener("click", () => showResultRegion(row));
      figure.append(button);
    }
    return;
  }
  const n = chart.times.length;
  const stamps = chart.times.map(time => Date.parse(time));
  const timed = stamps.every(Number.isFinite) && stamps.at(-1) > stamps[0];
  const steps = stamps.slice(1).map((t, i) => t - stamps[i]).sort((a, b) => a - b);
  const usual = steps[Math.floor(steps.length / 2)] || 0;
  const left = 58, right = 392, top = 10, bottom = 104;
  // Stored times are not always evenly spaced, so x follows the clock; a jump well past the usual step is a gap.
  const x = (i) => left + (right - left) * (timed ? (stamps[i] - stamps[0]) / (stamps.at(-1) - stamps[0]) : i / Math.max(1, n - 1));
  const gapAfter = (i) => timed && usual > 0 && i + 1 < n && stamps[i + 1] - stamps[i] > usual * 2.5;
  const groups = unitGroups(chart.series);
  const colors = seriesColors();
  let colorIndex = 0;
  for (const [unit, members] of groups) {
    const figure = chartFigure(groups.length > 1 ? `${groupTitle(members)} over time` : displayText(chart.title));
    const values = members.flatMap(series => series.values).filter(value => value != null);
    const maximum = Math.max(...values, 1e-9);
    const y = (value) => bottom - (bottom - top) * value / maximum;
    const svg = chartFrame(`${members.map(series => displayText(series.label)).join(", ")} over time, up to ${formatValue(maximum, unit)}`, 126);
    for (const v of [0, maximum / 2, maximum]) {
      svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
      svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, axisValue(v, unit));
    }
    const keys = [];
    const marks = new Set();
    for (const series of members) {
      const color = colors[colorIndex++ % colors.length];
      const points = [];
      series.values.forEach((v, i) => {
        points.push(v == null ? null : [x(i), y(v)]);
        if (gapAfter(i)) points.push(null);
      });
      brokenLine(svg, points, {stroke: color, "stroke-width": 1.6});
      if (Number.isInteger(series.mark) && series.values[series.mark] != null) {
        marks.add(series.mark);
        svgElement(svg, "circle", {cx: x(series.mark), cy: y(series.values[series.mark]), r: 3, fill: tone.background, stroke: color, "stroke-width": 1.5});
      }
      keys.push([displayText(series.label), color]);
    }
    for (const mark of marks) svgElement(svg, "line", {x1: x(mark), x2: x(mark), y1: top, y2: bottom, stroke: tone.axis, "stroke-dasharray": "2 3"});
    if (marks.size && chart.mark_label) {
      svgElement(svg, "text", {x: x(Math.min(...marks)) - 4, y: top + 8, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, chart.mark_label);
    }
    const current = sameRun ? chart.frame_ids.indexOf(shownFrame?.id) : -1;
    if (current >= 0) svgElement(svg, "line", {x1: x(current), x2: x(current), y1: top - 4, y2: bottom, stroke: tone.cursor});
    svgElement(svg, "text", {x: left, y: 122, fill: tone.axis, "font-size": 15}, formatTime(chart.times[0]));
    svgElement(svg, "text", {x: right, y: 122, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, formatTime(chart.times.at(-1)));
    if (sameRun) {
      const hit = svgElement(svg, "rect", {x: left, y: top - 4, width: right - left, height: bottom - top + 4, fill: "transparent", class: "series-hit"});
      svgElement(hit, "title", {}, "Click to move the map to this time");
      hit.addEventListener("click", (event) => {
        const box = svg.getBoundingClientRect();
        const px = (event.clientX - box.left) / box.width * 400;
        let nearest = 0;
        for (let i = 1; i < n; i++) if (Math.abs(x(i) - px) < Math.abs(x(nearest) - px)) nearest = i;
        selectFrameById(chart.frame_ids[nearest]);
      });
    }
    figure.append(svg, chartKey(keys));
  }
}

// Experiment conditions (threads, Block size) are categories, so they are spaced evenly and labelled.
function renderXyChart(chart) {
  const labels = chart.x.values;
  const colors = seriesColors();
  let colorIndex = 0;
  for (const [unit, members] of unitGroups(chart.series)) {
    const figure = chartFigure(`${groupTitle(members)} by ${displayText(chart.x.label)}`);
    const left = 58, right = 384, top = 10, bottom = 92;
    const values = members.flatMap(series => series.values).filter(value => value != null);
    const low = Math.min(0, ...values), high = Math.max(...values, 1e-9);
    const x = (i) => labels.length < 2 ? (left + right) / 2 : left + (right - left) * i / (labels.length - 1);
    const y = (value) => bottom - (bottom - top) * (value - low) / (high - low || 1);
    const svg = chartFrame(`${members.map(series => displayText(series.label)).join(", ")} by ${displayText(chart.x.label)}`, 116);
    for (const v of [low, (low + high) / 2, high]) {
      svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
      svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, axisValue(v, unit));
    }
    labels.forEach((label, i) => svgElement(svg, "text", {x: x(i), y: 110, fill: tone.axis, "font-size": 15, "text-anchor": "middle"}, String(label)));
    const keys = [];
    for (const series of members) {
      const color = colors[colorIndex++ % colors.length];
      const points = series.values.map((v, i) => v == null ? null : [x(i), y(v)]);
      brokenLine(svg, points, {stroke: color, "stroke-width": 1.8});
      for (const point of points) if (point) svgElement(svg, "circle", {cx: point[0], cy: point[1], r: 3, fill: color});
      keys.push([displayText(series.label), color]);
    }
    figure.append(svg, chartKey(keys));
  }
}

function renderScatterChart(target, chart) {
  const points = chart.points;
  if (!points.length) return;
  const left = 64, right = 388, top = 10, bottom = 150;
  const xs = points.map(p => p.x), ys = points.map(p => p.y);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const x = (v) => left + (right - left) * (v - x0) / (x1 - x0 || 1);
  const y = (v) => bottom - (bottom - top) * (v - y0) / (y1 - y0 || 1);
  const svg = chartFrame(`${displayText(chart.x.label)} against ${displayText(chart.y.label)}, ${points.length} regions`, 176);
  svgElement(svg, "line", {x1: left, x2: right, y1: bottom, y2: bottom, stroke: tone.grid});
  svgElement(svg, "line", {x1: left, x2: left, y1: top, y2: bottom, stroke: tone.grid});
  svgElement(svg, "text", {x: left, y: 170, fill: tone.axis, "font-size": 15}, axisValue(x0, chart.x.unit));
  svgElement(svg, "text", {x: right, y: 170, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, axisValue(x1, chart.x.unit));
  svgElement(svg, "text", {x: left - 4, y: bottom, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, axisValue(y0, chart.y.unit));
  svgElement(svg, "text", {x: left - 4, y: top + 10, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, axisValue(y1, chart.y.unit));
  const groupNames = [...new Set(points.map(p => p.group).filter(Boolean))];
  const colors = [tone.select, tone.depth, tone.extra, tone.active];
  for (const point of [...points].sort((a, b) => Boolean(a.group) - Boolean(b.group))) {
    const color = point.group ? colors[groupNames.indexOf(point.group) % colors.length] : tone.reference;
    const dot = svgElement(svg, "circle", {cx: x(point.x), cy: y(point.y), r: point.group ? 4.5 : 3, fill: color, "fill-opacity": point.group ? 1 : .55});
    const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
    title.textContent = `${displayText(point.label)}: ${chart.x.label} ${formatValue(point.x, chart.x.unit)}, ${chart.y.label} ${formatValue(point.y, chart.y.unit)}`;
    dot.append(title);
    if (point.level && regionFeature(point.code)) {
      dot.style.cursor = "pointer";
      dot.addEventListener("click", () => showResultRegion(point));
    }
  }
  target.append(svg, chartKey([[`Across: ${displayText(chart.x.label)}, up: ${displayText(chart.y.label)}`, tone.reference],
    ...groupNames.map((name, i) => [name === "조건 충족" ? "Regions in the table" : displayText(name), colors[i % colors.length]])]));
}

el("agent-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const goal = el("question").value.trim();
  if (!goal || el("ask").disabled) return;
  el("ask").disabled = true;
  el("agent-status").textContent = "Reading the question";
  el("agent-result").hidden = el("agent-proposal").hidden = true;
  if (reportOpen) placeResult(false);
  try {
    const state = await post("/api/agent/analyses", {goal, context: analysisContext()});
    analysisId = state.id;
    renderAnalysis(state);
    void pollAnalysis(state.id);
  } catch (error) {
    el("agent-status").textContent = error.message;
    el("ask").disabled = !health?.agent_ready;
  }
});
el("cancel-analysis").addEventListener("click", () => {
  if (analysisId) void post(`/api/agent/analyses/${analysisId}/cancel`).catch(() => {});
});
el("apply-view").addEventListener("click", () => {
  if (analysisResult?.visualization) void applyVisualization(analysisResult.visualization).then(() => renderAnalysis(analysisResult));
});
el("clear-highlight").addEventListener("click", () => setHighlight([]));
el("toggle-report").addEventListener("click", () => placeResult(!reportOpen));
el("approve-proposal").addEventListener("click", () => {
  const proposal = analysisResult?.proposal;
  if (!proposal) return;
  el("approve-proposal").disabled = true;
  void command("start", {...proposal.settings, scenario_id: proposal.scenario_id, mode: proposal.mode});
});

el("area").addEventListener("change", () => {
  if (presets[el("area").value]) {
    selectedBounds=presets[el("area").value];
    el("area").querySelector('[value="custom"]').textContent = "Draw on the map";
    setAreaSelection(false);
    void previewRegion();
  } else if (!selecting) {
    setAreaSelection(true);
    el("cancel-selection").focus();
  }
});
el("select-area").addEventListener("click", () => {
  setAreaSelection(!selecting);
  if (selecting) el("cancel-selection").focus();
});
el("cancel-selection").addEventListener("click", () => {
  const analysisArea = selectionPurpose === "analysis";
  setAreaSelection(false);
  openPanel(analysisArea ? "explore-panel" : "setup-panel", false);
  el(analysisArea ? "select-analysis-area" : "area").focus();
});
el("select-analysis-area").addEventListener("click", () => {
  const active = selecting && selectionPurpose === "analysis";
  setAreaSelection(!active, false, "analysis");
  if (!active) el("cancel-selection").focus();
});
el("live").addEventListener("click", async () => {
  historyVersion += 1;
  commandVersion += 1;
  archivedRun=undefined;
  el("history-info").hidden = true;
  resetTimeline(undefined);
  el("frame-time").focus();
  await poll();
  if (!replayState.run_id) await previewRegion(false);
});
async function reuseRun(id) {
  const run = historyRuns.find(item => item.id === id);
  if (!run || ["running", "paused"].includes(replayState.status)) return;
  openPanel("simulation");
  setupOpen = true;
  renderSimulationPanel();
  const config = run.settings || {bounds:run.map.bounds,drain_mm_h:run.map.default_drain_mm_h,threads:run.threads_requested,boundary:run.map.boundary};
  selectedBounds=config.bounds;
  el("drain").value=config.drain_mm_h;
  el("threads").value=config.threads;
  el("boundary").value=config.boundary;
  el("drainage").value=config.drainage ?? (run.map.drainage_source === "facility" ? "facility" : "uniform");
  el("drainage").dispatchEvent(new Event("change"));
  el("mode").value=run.reference_id ? "compare" : (referenceMode(run.mode) ? run.mode : "optimized");
  const inputSpeed = String(run.speed ?? 0);
  el("input-speed").value = [...el("input-speed").options].some(option => option.value === inputSpeed) ? inputSpeed : "0";
  el("area").value=presetKey(selectedBounds) ?? "custom";
  el("area").querySelector('[value="custom"]').textContent = el("area").value === "custom" ? "Custom area" : "Draw on the map";
  await previewRegion(false);
  const scenario = catalog.find(item => item.id === run.scenario.id
    || (item.start === run.scenario.start && item.end === run.scenario.end));
  if (scenario) el("scenario").value = scenario.id;
  else notice("Choose a representative rainfall period for the new simulation.");
}
el("play").addEventListener("click", togglePlayback);
for (const button of document.querySelectorAll("[data-layer]")) {
  button.addEventListener("click", () => {
    if (button.hidden) return;
    layer = button.dataset.layer;
    for (const option of document.querySelectorAll("[data-layer]")) {
      option.setAttribute("aria-pressed", String(option === button));
    }
    void selectFrame(frameIndex, true);
    saveUiState();
  });
}
// Tabs: the map and the time player stay put; the right column shows the sections of one task.
const modeInfo = {
  simulation: {sections: ["setup-panel"]},
  comparison: {sections: ["analysis-panel"]},
  explore: {sections: ["explore-panel"]},
  analysis: {sections: ["agent-panel"]},
  results: {sections: ["history-panel", "records-panel"]},
};
const sectionMode = {"point-panel": "explore", "model-info": "simulation"};
for (const [mode, info] of Object.entries(modeInfo)) for (const id of info.sections) sectionMode[id] = mode;
const hasReference = () => Boolean(currentRun?.reference_id || referenceFrames.length);

function resizeMaps() {
  map?.resize();
  referenceMap?.resize();
}
function openPanel(id, focus = true) {
  const mode = modeInfo[id] ? id : sectionMode[id];
  if (!mode) return;
  if (activeMode !== mode) el("rail-body").scrollTop = 0;
  activeMode = mode;
  if (mode !== "analysis" && reportOpen) placeResult(false);
  for (const [key, info] of Object.entries(modeInfo)) for (const section of info.sections) el(section).hidden = key !== mode;
  document.querySelectorAll("[data-mode]").forEach(button => {
    const selected = button.dataset.mode === mode;
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
  });
  // Two maps side by side belong to the comparison task; every other task uses the single Optimized map.
  applyCompareView();
  el("status").classList.toggle("in-panel", hasSessionState() && mode === "simulation");
  if (mode === "explore") scheduleRegionStats(0);
  if (mode === "results") { void refreshHistory().catch(() => {}); void refreshRecords(); }
  if (id === "model-info") {
    el("model-info").open = true;
    el("model-info").scrollIntoView({block: "start"});
  }
  if (focus) document.querySelector(`[data-mode="${mode}"]`).focus();
  saveUiState();
}
// One map and two side by side show the same ground: the visible area is kept while the map width changes.
function setCompare(enabled) {
  if (enabled === compareView) return;
  compareView = enabled;
  const before = map?.getContainer().clientWidth;
  el("map-pair").classList.toggle("single", !enabled);
  resizeMaps();
  // A fitted area is fitted again; a view the user set keeps its width of ground.
  if (mapReady && fittedBounds) fitRegion(fittedBounds);
  else if (mapReady && before) map.setZoom(map.getZoom() + Math.log2(map.getContainer().clientWidth / before));
  if (enabled && mapReady) referenceMap.jumpTo({center: map.getCenter(), zoom: map.getZoom(), bearing: map.getBearing(), pitch: map.getPitch()});
  if (mapReady) void selectFrame(frameIndex, true);
}
const referenceOnMain = () => activeMode === "comparison" && compareChoice === "reference" && hasReference();
let shownSource = false;
function applyCompareView() {
  const comparing = activeMode === "comparison";
  const both = hasReference();
  setCompare(comparing && compareChoice === "split" && both);
  el("optimized-title").textContent = referenceOnMain() ? "Reference" : methodTitle(shownFrame?.mode);
  document.querySelectorAll("[data-view]").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.view === (both ? compareChoice : "optimized")));
    button.disabled = button.dataset.view !== "optimized" && !both;
  });
  if (referenceOnMain() !== shownSource) {
    shownSource = referenceOnMain();
    if (mapReady) void selectFrame(frameIndex, true);
  }
}
function chooseCompareView(choice) {
  compareChoice = choice;
  applyCompareView();
  saveUiState();
}
document.querySelectorAll("[data-view]").forEach(button => button.addEventListener("click", () => chooseCompareView(button.dataset.view)));
const tabs = [...document.querySelectorAll("[data-mode]")];
tabs.forEach((button, i) => {
  button.addEventListener("click", () => openPanel(button.dataset.mode, false));
  button.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    event.stopPropagation();
    const next = tabs[(i + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    openPanel(next.dataset.mode);
  });
});
document.querySelectorAll("[data-panel]").forEach(button => button.addEventListener("click", () => openPanel(button.dataset.panel, false)));
el("clear-point").addEventListener("click", () => {
  pointVersion += 1;
  selectedPoint = undefined;
  marker?.remove();
  referenceMarker?.remove();
  el("point-panel").hidden = true;
  renderAgentContext();
});

document.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    if (selecting) {
      const analysisArea = selectionPurpose === "analysis";
      setAreaSelection(false);
      openPanel(analysisArea ? "explore-panel" : "setup-panel", false);
      return;
    }
    document.querySelectorAll("#map-tools[open], .export-menu[open]").forEach(menu => { menu.open = false; });
    return;
  }
  const typing = event.target.closest?.("input, select, textarea, [contenteditable]");
  if (typing || event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    stepFrame(frameIndex + (event.key === "ArrowLeft" ? -1 : 1));
  }
});
// Open menus close when the user clicks anywhere else.
document.addEventListener("pointerdown", (event) => {
  document.querySelectorAll("#map-tools[open], .export-menu[open]").forEach(menu => {
    if (!menu.contains(event.target)) menu.open = false;
  });
});
el("retry-region").addEventListener("click", () => previewRegion(false));

// Timeline controls.
el("first").addEventListener("click", () => stepFrame(0));
el("previous").addEventListener("click", () => stepFrame(frameIndex - 1));
el("next").addEventListener("click", () => stepFrame(frameIndex + 1));
el("speed").addEventListener("change", () => {
  if (playback) { stopPlayback(); togglePlayback(); }
});

function renderRunChip() {
  const run = archivedRun ?? currentRun;
  el("run-chip").textContent = run ? [areaName(run.map.bounds), (isStream(run.scenario) ? "stream, " : "") + periodLabel(run.scenario)].join(", ") : "No result open";
  el("run-chip").title = run ? `${runKind(run)}, run ${run.id}` : "";
}

// 3D view and 2.5 m layers of SFINCS runs on the integrated model; drawn on the main map only.
const twinState = {static: {}, run: {}, runId: undefined, minZoom: 13, terrain: "fabdem", is3d: false, stem: undefined};
const twinToggle = (id) => el(id).getAttribute("aria-pressed") === "true";
const frameStem = (frame) => frame?.id?.split("_")[1];

async function loadTwin(run) {
  const id = run?.mode === "sfincs" ? run.id : undefined;
  twinState.runId = id;
  const layers = await api("/api/twin" + (id ? "?run=" + id : "")).catch(() => ({}));
  if (twinState.runId !== id) return;
  twinState.static = layers;
  twinState.run = id ? layers : {};
  twinState.minZoom = layers.depth_min_zoom ?? 13;
  const local = document.querySelector('[data-layer="local-depth"]');
  local.hidden = !twinState.run.local_depth;
  if (local.hidden && layer === "local-depth") document.querySelector('[data-layer="depth"]').click();
  el("twin-river").hidden = !twinState.run.river_level;
  el("twin-flow").hidden = !twinState.run.flow;
  el("twin-buildings").hidden = el("twin-walls").hidden = !layers.buildings;
  el("twin-terrain-title").hidden = !layers.terrain;
  for (const option of document.querySelectorAll("[data-terrain]")) option.hidden = !layers.terrain;
  if (!layers.terrain && twinState.terrain !== "fabdem") setTwinTerrain("fabdem");
  updateTwinFrame(shownFrame);
}

function initTwin() {
  map.addSource("buildings", {type: "vector", tiles: [`${window.location.origin}/api/twin/buildings/{z}/{x}/{y}.pbf`],
    minzoom: 13, maxzoom: 16, attribution: "Building footprints: AL_D010 GIS building data (MOLIT)"});
  const before = map.getLayer("flood") ? "flood" : "domain-outline";
  map.addLayer({id: "buildings-flat", type: "fill", source: "buildings", "source-layer": "buildings", minzoom: 13,
    layout: {visibility: "none"}, paint: {"fill-color": ["case", ["has", "height"], tone.buildingRecorded, tone.buildingUnknown],
      "fill-outline-color": tone.wall, "fill-opacity": .85}}, before);
  map.addLayer({id: "buildings-3d", type: "fill-extrusion", source: "buildings", "source-layer": "buildings", minzoom: 13,
    filter: ["has", "height"], layout: {visibility: "none"},
    paint: {"fill-extrusion-color": tone.buildingRecorded, "fill-extrusion-height": ["get", "height"], "fill-extrusion-opacity": .9}});
  map.addLayer({id: "walls-3d", type: "fill-extrusion", source: "buildings", "source-layer": "buildings", minzoom: 13,
    filter: ["==", ["get", "in_2022"], 1], layout: {visibility: "none"},
    paint: {"fill-extrusion-color": tone.wall, "fill-extrusion-height": ["get", "wall"], "fill-extrusion-opacity": .55}});
  map.addSource("flow", {type: "geojson", data: {type: "FeatureCollection", features: []}});
  map.addImage("flow-arrow", arrowImage(), {pixelRatio: 2});
  map.addLayer({id: "flow-arrows", type: "symbol", source: "flow", layout: {visibility: "none", "icon-image": "flow-arrow",
    "icon-rotate": ["get", "bearing"], "icon-rotation-alignment": "map", "icon-allow-overlap": true,
    "icon-size": ["interpolate", ["linear"], ["get", "speed"], .01, .5, .5, 1, 1, 1.2]}});
  for (const id of ["twin-river", "twin-flow", "twin-buildings", "twin-walls"]) {
    el(id).addEventListener("click", () => {
      el(id).setAttribute("aria-pressed", String(!twinToggle(id)));
      updateTwinFrame(shownFrame);
    });
  }
  for (const option of document.querySelectorAll("[data-terrain]")) {
    option.addEventListener("click", () => setTwinTerrain(option.dataset.terrain));
  }
  el("view-3d").addEventListener("click", () => setThreeD(!twinState.is3d));
  map.on("moveend", () => { if (twinToggle("twin-flow")) void loadFlow(); });
  void loadTwin(currentRun);
}

function arrowImage() {
  const size = 40;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const context = canvas.getContext("2d");
  context.strokeStyle = tone.flow;
  context.fillStyle = tone.flow;
  context.lineWidth = 3;
  context.beginPath(); context.moveTo(20, 34); context.lineTo(20, 10); context.stroke();
  context.beginPath(); context.moveTo(20, 4); context.lineTo(12, 15); context.lineTo(28, 15); context.closePath(); context.fill();
  return context.getImageData(0, 0, size, size);
}

function setTwinTerrain(source) {
  twinState.terrain = source;
  for (const option of document.querySelectorAll("[data-terrain]")) {
    option.setAttribute("aria-pressed", String(option.dataset.terrain === source));
  }
  if (!mapReady) return;
  setVisibility(map, "relief", source === "fabdem");
  setVisibility(map, "relief-twin", source === "reconstructed");
  if (twinState.is3d) map.setTerrain({source: source === "reconstructed" ? "twin-dem" : "dem", exaggeration: 1});
  renderTwinKey();
}

function setThreeD(enabled) {
  twinState.is3d = enabled;
  el("view-3d").setAttribute("aria-pressed", String(enabled));
  el("view-3d").title = enabled ? "Show in 2D" : "Show in 3D";
  el("view-3d").setAttribute("aria-label", el("view-3d").title);
  map.setTerrain(enabled ? {source: twinState.terrain === "reconstructed" ? "twin-dem" : "dem", exaggeration: 1} : null);
  map.easeTo({pitch: enabled ? 60 : 0, duration: 400});
  updateTwinFrame(shownFrame);
}

function setRunTiles(id, template, visible, before) {
  if (!map.getSource(id)) {
    if (!visible) return;
    map.addSource(id, {type: "raster", tiles: [template], tileSize: 256, minzoom: id === "twin-depth" ? twinState.minZoom : 10,
      maxzoom: 17, bounds: metadata.bounds});
    map.addLayer({id, type: "raster", source: id, paint: {"raster-fade-duration": 0, "raster-resampling": "nearest"}}, before);
  } else if (visible) {
    map.getSource(id).setTiles([template]);
  }
  setVisibility(map, id, visible);
}

function updateTwinFrame(frame) {
  if (!mapReady || !map.getLayer("buildings-flat")) return;
  const stem = frame && twinState.runId && frame.id.startsWith(twinState.runId) ? frameStem(frame) : undefined;
  const base = stem && `${window.location.origin}/api/twin/runs/${twinState.runId}/${stem}`;
  const local = Boolean(base && layer === "local-depth" && twinState.run.local_depth);
  const anchor = map.getLayer("flood") ? "flood" : "domain-outline";
  setRunTiles("twin-river", base + "/river/{z}/{x}/{y}.png", Boolean(base && twinToggle("twin-river")), anchor);
  setRunTiles("twin-depth", base + "/depth/{z}/{x}/{y}.png", local, "domain-outline");
  if (map.getLayer("flood")) map.setLayerZoomRange("flood", 0, local ? twinState.minZoom : 24);
  const buildings = twinToggle("twin-buildings");
  setVisibility(map, "buildings-flat", buildings && !twinState.is3d);
  setVisibility(map, "buildings-3d", buildings && twinState.is3d);
  setVisibility(map, "walls-3d", twinToggle("twin-walls") && twinState.is3d);
  if (twinToggle("twin-walls") && !twinState.is3d) {
    setVisibility(map, "buildings-flat", true);
  }
  const flow = Boolean(base && twinToggle("twin-flow"));
  setVisibility(map, "flow-arrows", flow);
  twinState.stem = stem;
  if (flow) void loadFlow();
  renderTwinKey();
}

let flowRequest = 0;
async function loadFlow() {
  if (!twinState.stem || map.getZoom() < twinState.minZoom) {
    map.getSource("flow")?.setData({type: "FeatureCollection", features: []});
    if (twinToggle("twin-flow")) mapMessage(map.getZoom() < twinState.minZoom ? "Zoom in to see the flow direction." : "");
    return;
  }
  const request = ++flowRequest;
  const b = map.getBounds();
  const bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map(v => v.toFixed(5)).join(",");
  const data = await api(`/api/twin/runs/${twinState.runId}/${twinState.stem}/flow?bbox=${bbox}`).catch(() => null);
  if (request !== flowRequest || !data) return;
  map.getSource("flow").setData(data);
  mapMessage(data.features.length ? "" : "No flow faster than 1 cm/s on this view at this time.");
}

function renderTwinKey() {
  const key = el("twin-key");
  key.replaceChildren();
  if (twinToggle("twin-river") && twinState.run.river_level) {
    const item = document.createElement("span");
    const ramp = document.createElement("i");
    ramp.className = "ramp";
    item.append("River level: low", ramp, "high, Aug 2022 record");
    key.append(item);
  }
  if (twinToggle("twin-buildings")) {
    addKey(key, twinState.is3d ? "Building height on record" : "Building with height on record", tone.buildingRecorded);
    addKey(key, twinState.is3d ? "Height not recorded, drawn flat" : "Height not recorded", tone.buildingUnknown);
  }
  if (twinToggle("twin-walls")) addKey(key, twinState.is3d ? "Model wall, 6 m, not a height" : "Model wall, shown in 3D", tone.wall);
  if (twinToggle("twin-flow") && twinState.stem) addKey(key, "Flow direction, arrow size by speed", tone.flow);
  if (twinState.terrain === "reconstructed") {
    const note = document.createElement("span");
    note.className = "legend-note";
    note.textContent = "Terrain reconstructed at 5 m from contours. Provisional vertical datum.";
    key.append(note);
  }
  key.hidden = !key.childElementCount;
}

async function twinPoint(point, frame) {
  const stem = frameStem(frame);
  if (!twinState.run.local_depth || !stem || !frame.id.startsWith(twinState.runId)) return "";
  const p = await api(`/api/twin/runs/${twinState.runId}/${stem}/point?lon=${point.lng}&lat=${point.lat}`).catch(() => null);
  if (!p) return "";
  const m = (value, digits = 2) => value == null ? "Not available" : num(value, digits) + " m";
  const lines = [
    "Ground " + m(p.ground_m) + (p.building ? ", inside a building" : p.permanent_water ? ", river or water body" : ""),
    "Water surface of the cell " + m(p.water_surface_m),
  ];
  if (p.local_depth_m != null) lines.push("Water depth here, 2.5 m detail " + num(p.local_depth_m * 1000, 1) + " mm");
  if (p.equivalent_depth_m != null) lines.push("Water stored in the 30 m cell, as depth " + num(p.equivalent_depth_m * 1000, 1) + " mm");
  if (p.speed_ms != null) lines.push("Flow speed " + num(p.speed_ms, 2) + " m/s");
  if (p.river_stage) {
    const r = p.river_stage;
    lines.push(`Observed river level ${m(r.level_m)}, record ${m(r.record_low_m)} to ${m(r.record_high_m)}` +
      (r.interpolation === "single_gauge_assumption" ? ", from the nearest gauge only" : ""));
  }
  return lines.join("\n");
}

// Map style state shared by both maps: region outlines, choropleth, overlay opacity, selection.
function applyMapStyleState(view) {
  const lines = el("region-lines").getAttribute("aria-pressed") === "true";
  setVisibility(view, "region-line", lines);
  setVisibility(view, "region-dong-line", lines);
  if (view.getLayer("flood")) view.setPaintProperty("flood", "raster-opacity", overlayOpacity);
  view.getSource("selection")?.setData(selectionFeature() ?? emptyHighlight);
  updateChoropleth([view]);
}

function regionFeature(code) {
  return regionBoundaries?.features.find(feature => feature.properties.code === code);
}

function selectionFeature() {
  if (!regionSelection) return undefined;
  if (regionSelection.bounds) return {type: "FeatureCollection", features: [polygon(regionSelection.bounds)]};
  const feature = regionFeature(regionSelection.code);
  return feature ? {type: "FeatureCollection", features: [feature]} : undefined;
}

function geometryBounds(geometry) {
  const bounds = [Infinity, Infinity, -Infinity, -Infinity];
  const visit = (value) => {
    if (typeof value[0] === "number") {
      bounds[0] = Math.min(bounds[0], value[0]); bounds[1] = Math.min(bounds[1], value[1]);
      bounds[2] = Math.max(bounds[2], value[0]); bounds[3] = Math.max(bounds[3], value[1]);
    } else value.forEach(visit);
  };
  visit(geometry.coordinates);
  return bounds;
}

function insideRing(point, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j];
    if ((yi > point[1]) !== (yj > point[1]) && point[0] < (xj - xi) * (point[1] - yi) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function containsPoint(geometry, point) {
  const polygons = geometry.type === "MultiPolygon" ? geometry.coordinates : [geometry.coordinates];
  return polygons.some(([outer, ...holes]) => insideRing(point, outer) && !holes.some(hole => insideRing(point, hole)));
}

function dongAt(lngLat) {
  const point = [lngLat.lng, lngLat.lat];
  return regionBoundaries?.features.find(feature => feature.properties.level === "dong" && containsPoint(feature.geometry, point));
}

function renderPointRegions(point) {
  const target = el("point-regions");
  const dong = dongAt(point);
  target.hidden = !dong;
  if (!dong) { target.replaceChildren(); return; }
  const {code, name, district_code: districtCode, district_name: districtName} = dong.properties;
  const make = (text, selection) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.addEventListener("click", () => selectRegion(selection, true));
    return button;
  };
  target.replaceChildren(make(placeName(districtName), {level: "district", code: districtCode, label: placeName(districtName)}),
    make(placeName(name), {level: "dong", code, label: `${placeName(districtName)} ${placeName(name)}`}));
}

const pct = (value, digits = 1) => value == null ? "Not available" : num(value * 100, digits) + "%";
const metres = (value) => value == null ? "Not available" : value < 1 ? num(value * 100, 1) + " cm" : num(value, 2) + " m";
const area = (value) => value == null ? "Not available" : value >= 1e6 ? num(value / 1e6, 2) + " km²" : num(value, 0) + " m²";
const regionName = (row, level) => level === "dong" && row.district_name ? `${placeName(row.district_name)} ${placeName(row.name)}` : placeName(row.name);
const sortFormats = {
  flooded_share: (row) => pct(row.flooded_share), flooded_area_m2: (row) => area(row.flooded_area_m2),
  max_depth_m: (row) => metres(row.max_depth_m), mean_depth_m: (row) => metres(row.mean_depth_m),
  rain_mm: (row) => row.rain_mm == null ? "Not available" : num(row.rain_mm) + " mm",
  drainage_mean_mm_h: (row) => row.drainage_mean_mm_h == null ? "Not available" : num(row.drainage_mean_mm_h) + " mm/h",
  code: (row) => pct(row.flooded_share),
};
// The flooded share is always on the row; another sort key is named beside the district.
const sortNames = {flooded_area_m2: "flooded", max_depth_m: "deepest", mean_depth_m: "mean depth", rain_mm: "rainfall", drainage_mean_mm_h: "drainage"};

function regionFrameParam() {
  if (regionBasis === "event_maximum") return "event_maximum";
  const run = shownRunId();
  const frame = frames[frameIndex];
  return frame?.id?.startsWith(run) ? frame.id : undefined;
}

function resetRegionStats() {
  regionRequest?.abort();
  seriesRequest?.abort();
  regionTable = regionSeries = regionKey = undefined;
  el("region-detail").dataset.key = el("region-series").dataset.key = "";
  renderRegionList();
  renderRegionDetail();
  updateChoropleth();
}

function scheduleRegionStats(delay = 250) {
  if (!regionBoundaries || (activeMode !== "explore" && !choropleth)) return;
  clearTimeout(regionTimer);
  regionTimer = setTimeout(() => { void loadRegionStats(); void loadSelection(); }, playback ? Math.max(delay, 600) : delay);
}

async function loadRegionStats() {
  const run = shownRunId();
  const frame = regionFrameParam();
  if (!run || !frame) {
    el("region-status").textContent = run ? "Statistics appear once the first time is computed." : "Open a result to see region statistics.";
    return;
  }
  const key = [run, frame, regionLevel, regionThreshold].join("/");
  if (key === regionKey) return;
  regionKey = key;
  regionRequest?.abort();
  const controller = regionRequest = new AbortController();
  el("region-list").classList.add("is-loading");
  el("region-status").textContent = "Calculating";
  try {
    const query = new URLSearchParams({level: regionLevel, frame, threshold: regionThreshold});
    const data = await api(`/api/runs/${run}/region-stats?${query}`, {signal: controller.signal});
    if (controller !== regionRequest) return;
    regionTable = data;
    el("region-status").textContent = [
      data.partial_run ? "This run covers part of Seoul, so only cells inside the computed area are counted." : "",
      frame === "event_maximum" ? "Whole event counts every cell that passed the flood threshold at any time." : ""].filter(Boolean).join(" ");
  } catch (error) {
    if (error.name === "AbortError" || controller !== regionRequest) return;
    regionTable = undefined;
    regionKey = undefined;
    el("region-status").textContent = error.message;
  } finally {
    if (controller === regionRequest) el("region-list").classList.remove("is-loading");
  }
  renderRegionList();
  updateChoropleth();
}

function renderRegionList() {
  const list = el("region-list");
  const rows = regionTable?.rows ?? [];
  const search = el("region-search").value.trim().replace(/\s/g, "");
  const sort = el("region-sort").value;
  const parentName = regionParent && regionCatalog?.districts.find(item => item.code === regionParent)?.name;
  const covered = rows.filter(row => row.cells > 0).length;
  el("region-list-title").textContent = regionLevel === "district" ? "All districts" : parentName ? `Neighborhoods of ${placeName(parentName)}` : "All neighborhoods";
  if (covered) {
    const count = document.createElement("small");
    count.textContent = String(covered);
    count.title = `${regionLevel === "district" ? "Districts" : "Neighborhoods"} inside the computed area`;
    el("region-list-title").append(count);
  }
  el("region-up").hidden = !(regionLevel === "dong" && regionParent);
  el("region-search").hidden = regionLevel !== "dong";
  const shown = rows.filter(row => (regionLevel !== "dong" || !regionParent || row.district_code === regionParent) &&
    (!search || (row.district_name + row.name).includes(search) || row.code.startsWith(search)));
  shown.sort((a, b) => sort === "code" ? a.code.localeCompare(b.code) :
    (b[sort] ?? -Infinity) - (a[sort] ?? -Infinity) || a.code.localeCompare(b.code));
  if (!shown.length) {
    const item = document.createElement("li");
    item.className = "chart-note";
    item.textContent = rows.length ? "No neighborhood matches." : "";
    list.replaceChildren(item);
    return;
  }
  // Each row reads name, district and flooded share; the bar is the share itself on the row's full width.
  list.replaceChildren(...shown.map(row => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(regionSelection?.code === row.code));
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = placeName(row.name);
    const detail = [regionLevel === "dong" && !regionParent ? placeName(row.district_name) : null,
      row.cells && sortNames[sort] ? `${sortNames[sort]} ${sortFormats[sort](row)}` : null,
      row.cells === 0 ? "outside the computed area" : row.coverage != null && row.coverage < .98 ? `${pct(row.coverage, 0)} of it computed` : null].filter(Boolean);
    if (detail.length) {
      const small = document.createElement("small");
      small.textContent = detail.join(", ");
      name.append(small);
    }
    const value = document.createElement("span");
    value.className = "value" + (row.cells ? "" : " none");
    value.textContent = !row.cells ? "None" : row.flooded_share == null ? "Not available" : `${(row.flooded_share * 100).toFixed(1)}%`;
    const bar = document.createElement("span");
    bar.className = "bar";
    bar.setAttribute("aria-hidden", "true");
    const fill = document.createElement("i");
    const share = Math.min(1, Math.max(0, row.flooded_share ?? 0));
    fill.style.width = share > 0 ? `max(2px, ${100 * share}%)` : "0";
    bar.append(fill);
    button.append(name, value, bar);
    button.setAttribute("aria-label", `${regionName(row, regionLevel)}, flooded share ${pct(row.flooded_share)}, deepest water ${metres(row.max_depth_m)}`);
    button.addEventListener("click", () => selectRegion({level: regionLevel, code: row.code, label: regionName(row, regionLevel)}, true));
    item.append(button);
    return item;
  }));
}

function fitPadding(base) {
  const frame = map.getContainer().getBoundingClientRect();
  const padding = {top: base, right: Math.max(base, 64), bottom: base, left: base};
  // The legend sits in the top-left corner of the map, so a fitted area starts below it.
  const legend = document.querySelector(".legend");
  const box = legend && !legend.hidden ? legend.getBoundingClientRect() : null;
  if (box?.height && box.right > frame.left && box.left < frame.right && box.bottom > frame.top) {
    padding.top = Math.max(base, Math.min(box.bottom - frame.top + 16, frame.height * 0.4));
  }
  return padding;
}

function selectRegion(selection, fit = false) {
  regionSelection = selection;
  for (const view of readyMaps()) view.getSource("selection")?.setData(selectionFeature() ?? emptyHighlight);
  if (selection && fit && mapReady) {
    const bounds = selection.bounds ?? (regionFeature(selection.code) && geometryBounds(regionFeature(selection.code).geometry));
    if (bounds) {
      fittedBounds = undefined;
      map.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], {padding: fitPadding(60), maxZoom: 14, duration: 500});
    }
  }
  if (selection && activeMode !== "explore" && activeMode !== "analysis") openPanel("explore", false);
  el("region-detail").dataset.key = el("region-series").dataset.key = "";
  renderRegionList();
  renderRegionDetail();
  if (selection && activeMode === "explore") el("region-detail").scrollIntoView({block: "nearest"});
  renderAgentContext();
  void loadSelection();
  saveUiState();
}

async function loadSelection() {
  const run = shownRunId();
  const frame = regionFrameParam();
  if (!regionSelection || !run || !frame) { renderRegionDetail(); return; }
  const target = el("region-detail");
  const place = regionSelection.bounds ? {bbox: regionSelection.bounds.map(v => v.toFixed(5)).join(",")} :
    {level: regionSelection.level, code: regionSelection.code};
  const key = JSON.stringify([run, frame, regionThreshold, place]);
  if (target.dataset.key !== key) {
    target.dataset.key = key;
    target.classList.add("is-loading");
    try {
      const query = new URLSearchParams({frame, threshold: regionThreshold, ...place.bbox ? {bbox: place.bbox} :
        {level: place.level, district: regionSelection.level === "dong" ? regionSelection.code.slice(0, 5) : ""}});
      if (!query.get("district")) query.delete("district");
      const data = await api(`/api/runs/${run}/region-stats?${query}`);
      if (target.dataset.key !== key) return;
      const row = place.bbox ? data.rows[0] : data.rows.find(item => item.code === place.code);
      target.stats = {row, basis: data.basis, rain: data.rain_basis};
    } catch (error) {
      if (target.dataset.key === key) target.stats = {error: error.message};
    } finally {
      if (target.dataset.key === key) target.classList.remove("is-loading");
    }
    renderRegionDetail();
  }
  await loadRegionSeries(run, place);
}

function renderRegionDetail() {
  const target = el("region-detail");
  target.hidden = !regionSelection;
  el("show-dongs").hidden = regionSelection?.level !== "district";
  if (!regionSelection) return;
  const selection = regionSelection;
  el("region-name").textContent = selection.label;
  el("region-name").title = selection.code ? `Region code ${selection.code}` : "";
  const stats = target.stats ?? {};
  const grid = el("region-stats");
  grid.replaceChildren();
  const row = stats.row;
  if (!row) {
    el("region-coverage").textContent = stats.error ?? (shownRunId() ? "Loading statistics" : "Open a result to see statistics for this region.");
    return;
  }
  // The four values that answer "how badly did it flood here and why"; the rest stay in the CSV export.
  const wholeEvent = regionBasis === "event_maximum";
  for (const [label, value, detail] of [
    ["Flooded area", area(row.flooded_area_m2), `${pct(row.flooded_share)} of the region`],
    ["Deepest water", metres(row.max_depth_m), `Mean ${metres(row.mean_depth_m)}`],
    [wholeEvent ? "Rainfall, whole event" : "Rainfall in 10 min", row.rain_mm == null ? "Not available" : num(row.rain_mm) + " mm", "Area-weighted mean"],
    ["Drainage capacity", row.drainage_mean_mm_h == null ? "Not available" : num(row.drainage_mean_mm_h) + " mm/h",
      `Estimated mean, ${pct(row.pump_limited_share, 0)} pump-limited`],
  ]) {
    const item = document.createElement("div");
    const dt = document.createElement("dt");
    const dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = row.cells ? value : "None";
    if (row.cells && detail) {
      const small = document.createElement("small");
      small.textContent = detail;
      dd.append(small);
    }
    item.append(dt, dd);
    grid.append(item);
  }
  el("region-coverage").textContent = !row.cells ? "This region is outside the computed area of the open result." :
    row.coverage != null && row.coverage < .98 ? `Only ${pct(row.coverage, 0)} of this region is inside the computed area, and only that part is counted.` : "";
}

async function loadRegionSeries(run, place) {
  const target = el("region-series");
  const key = JSON.stringify([run, regionThreshold, place, frames.length]);
  if (target.dataset.key === key) { renderRegionSeries(); return; }
  target.dataset.key = key;
  seriesRequest?.abort();
  const controller = seriesRequest = new AbortController();
  el("region-series-note").textContent = "Calculating values over time";
  target.classList.add("is-loading");
  try {
    const query = new URLSearchParams({threshold: regionThreshold, ...place});
    regionSeries = await api(`/api/runs/${run}/region-series?${query}`, {signal: controller.signal});
    if (controller !== seriesRequest) return;
  } catch (error) {
    if (error.name === "AbortError" || controller !== seriesRequest) return;
    regionSeries = undefined;
    target.dataset.key = "";
    target.replaceChildren();
    el("region-series-note").textContent = error.message;
    return;
  } finally {
    if (controller === seriesRequest) target.classList.remove("is-loading");
  }
  renderRegionSeries();
}

// Depth (m), flooded share (%) and rain (mm) each get a panel on one time axis; a missing value is a gap, never a zero.
function renderRegionSeries() {
  const target = el("region-series");
  target.replaceChildren();
  const data = regionSeries;
  if (!data || data.run_id !== shownRunId()) return;
  const n = data.times.length;
  const left = 58, right = 396;
  const x = (i) => left + (right - left) * (i + .5) / n;
  const depth = data.values.max_depth_m, share = data.values.flooded_share, rain = data.values.rain_mm;
  const top = (values, floor) => Math.max(floor, ...values.filter(v => v != null));
  const panels = [
    {values: depth, max: top(depth, .05), y0: 10, y1: 62, color: tone.depth, label: (v) => `${num(v, 2)} m`},
    {values: share, max: top(share, .01), y0: 92, y1: 134, color: tone.share, label: (v) => pct(v, 0)},
    {values: rain, max: top(rain, 1), y0: 164, y1: 196, color: tone.rain, label: (v) => `${num(v)} mm`, bars: true},
  ];
  const svg = chartFrame(`${displayText(data.label)} over time. Deepest water up to ${num(panels[0].max, 2)} m, flooded share up to ${pct(panels[1].max)}, 10 min rainfall up to ${num(panels[2].max)} mm`, 226);
  for (const panel of panels) {
    const y = (v) => panel.y1 - (panel.y1 - panel.y0) * v / panel.max;
    for (const v of [0, panel.max]) {
      svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
      svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, panel.label(v));
    }
    if (panel.bars) {
      const width = Math.max(.6, (right - left) / n - .4);
      panel.values.forEach((v, i) => {
        if (v != null) svgElement(svg, "rect", {x: x(i) - width / 2, y: y(v), width, height: panel.y1 - y(v), fill: panel.color});
      });
    } else {
      brokenLine(svg, panel.values.map((v, i) => v == null ? null : [x(i), y(v)]), {stroke: panel.color, "stroke-width": 1.7});
    }
  }
  const current = data.frame_ids.indexOf(frames[frameIndex]?.id);
  if (current >= 0) svgElement(svg, "line", {x1: x(current), x2: x(current), y1: 4, y2: 196, stroke: tone.cursor, "stroke-width": 1.2});
  svgElement(svg, "text", {x: left, y: 220, fill: tone.axis, "font-size": 15}, formatTime(data.times[0]));
  svgElement(svg, "text", {x: right, y: 220, fill: tone.axis, "font-size": 15, "text-anchor": "end"}, formatTime(data.times.at(-1)));
  const hit = svgElement(svg, "rect", {x: left, y: 4, width: right - left, height: 192, fill: "transparent", class: "series-hit"});
  hit.addEventListener("click", (event) => {
    const box = svg.getBoundingClientRect();
    const i = Math.min(n - 1, Math.max(0, Math.floor(((event.clientX - box.left) / box.width * 400 - left) / (right - left) * n)));
    const index = frames.findIndex(frame => frame.id === data.frame_ids[i]);
    if (index >= 0) stepFrame(index);
  });
  svgElement(hit, "title", {}, "Click to go to this time");
  target.append(svg, chartKey([["Deepest water", tone.depth], [`Flooded share, ${num(regionThreshold * 100)} cm or more`, tone.share],
    ["10 min rainfall", tone.rain]]));
  const known = depth.map((v, i) => [v, i]).filter(([v]) => v != null);
  const peak = known.length ? known.reduce((a, b) => (b[0] > a[0] ? b : a))[1] : -1;
  el("region-series-note").textContent = peak >= 0 ? `Deepest at ${formatTime(data.times[peak])}.` : "";
}

function updateChoropleth(views = readyMaps()) {
  const rows = regionTable?.rows ?? [];
  for (const view of views) {
    if (!view.getLayer("region-fill")) continue;
    view.setFilter("region-fill", ["==", ["get", "level"], regionLevel]);
    view.setPaintProperty("region-fill", "fill-opacity", choropleth ? .6 : 0);
    view.removeFeatureState({source: "regions"});
    if (choropleth) for (const row of rows) {
      if (row.cells) view.setFeatureState({source: "regions", id: row.code}, {share: row.flooded_share ?? 0});
    }
  }
  const key = el("choropleth-key");
  key.hidden = !choropleth;
  key.replaceChildren();
  if (choropleth) {
    for (const [label, color] of [["Under 1%", "#f3f0e4"], ["1% to 5%", "#f6d9a8"], ["5% to 15%", "#f0a868"], ["15% to 30%", "#d9663a"], ["30% or more", "#9e2f22"]]) addKey(key, label, color);
    const note = document.createElement("span");
    note.textContent = regionTable ? `Flooded share by ${regionLevel === "district" ? "district" : "neighborhood"}, ${regionBasis === "event_maximum" ? "whole event" : "current time"}` : "Loading statistics";
    key.append(note);
  }
}

el("region-lines").addEventListener("click", () => {
  const enabled = el("region-lines").getAttribute("aria-pressed") !== "true";
  el("region-lines").setAttribute("aria-pressed", String(enabled));
  for (const view of readyMaps()) applyMapStyleState(view);
  saveUiState();
});
el("region-choropleth").addEventListener("click", () => {
  choropleth = el("region-choropleth").getAttribute("aria-pressed") !== "true";
  el("region-choropleth").setAttribute("aria-pressed", String(choropleth));
  updateChoropleth();
  scheduleRegionStats(0);
  saveUiState();
});
document.querySelectorAll("[data-level]").forEach(button => button.addEventListener("click", () => setRegionLevel(button.dataset.level)));
function setRegionLevel(level, parent) {
  regionLevel = level;
  regionParent = level === "dong" ? parent : undefined;
  document.querySelectorAll("[data-level]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.level === level)));
  regionKey = undefined;
  regionTable = undefined;
  renderRegionList();
  updateChoropleth();
  scheduleRegionStats(0);
  saveUiState();
}
el("show-dongs").addEventListener("click", () => setRegionLevel("dong", regionSelection.code));
el("region-up").addEventListener("click", () => { regionParent = undefined; renderRegionList(); });
el("clear-region").addEventListener("click", () => { selectRegion(undefined); if (mapReady) fitRegion(mapBounds); });
el("region-basis").addEventListener("change", () => { regionBasis = el("region-basis").value; scheduleRegionStats(0); saveUiState(); });
el("region-threshold").addEventListener("change", () => { regionThreshold = Number(el("region-threshold").value); scheduleRegionStats(0); saveUiState(); });
el("region-sort").addEventListener("change", renderRegionList);
el("region-search").addEventListener("input", renderRegionList);

// Exports read stored arrays on the server; errors are shown instead of saving an error page.
async function download(url, status) {
  status.hidden = false;
  try {
    status.textContent = "Preparing the file";
    const response = await fetch(url);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : `The export failed (HTTP ${response.status}).`);
    }
    const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? "antiflood_export";
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    status.textContent = `Downloaded ${name}.`;
  } catch (error) {
    status.textContent = error.message;
  }
}

document.querySelectorAll("[data-export]").forEach(button => button.addEventListener("click", () => {
  const run = shownRunId();
  const frame = regionFrameParam();
  const kind = button.dataset.export;
  const status = kind.startsWith("series") || kind.startsWith("region") ? el("region-export-status") : el("export-status");
  if (!run || !frame) { status.hidden = false; status.textContent = "There is no saved result to export."; return; }
  const query = new URLSearchParams({frame, threshold: regionThreshold});
  const place = regionSelection?.bounds ? {bbox: regionSelection.bounds.map(v => v.toFixed(5)).join(",")} :
    regionSelection ? {level: regionSelection.level, code: regionSelection.code} : {};
  const params = {
    "stats-csv": {format: "csv", kind: "region-stats", level: regionLevel, ...(regionLevel === "dong" && regionParent ? {district: regionParent} : {})},
    "all-tif": {format: "geotiff"}, "png": {format: "png"},
    "series-csv": {format: "csv", kind: "region-series", ...place},
    "region-tif": {format: "geotiff", ...place}, "region-geojson": {format: "geojson", ...place},
  }[kind];
  for (const [name, value] of Object.entries(params)) query.set(name, value);
  void download(`/api/runs/${run}/export?${query}`, status);
}));

// Saved Solar analyses: reopened from the local record without calling the API again.
async function refreshRecords() {
  const list = el("record-list");
  try {
    const records = await api("/api/analyses");
    list.replaceChildren(...records.map(record => {
      const item = document.createElement("li");
      const open = document.createElement("button");
      open.type = "button";
      open.className = "open";
      const meta = document.createElement("span");
      meta.className = "meta";
      const run = historyRuns.find(run => run.id === record.run_id);
      const label = run ? runTitle(run) : record.run_label?.replace(/ \([0-9a-f]{6}\)$/, "");
      meta.textContent = [formatTime(record.created_at), label, record.region?.label,
        record.run_available ? null : "original run removed"].filter(Boolean).join(", ");
      open.append(record.goal, meta);
      open.addEventListener("click", () => openRecord(record.id));
      const markdown = document.createElement("button");
      markdown.type = "button";
      markdown.className = "row-action";
      markdown.textContent = "Markdown";
      markdown.title = markdown.ariaLabel = "Export as a Markdown file";
      markdown.addEventListener("click", () => download(`/api/analyses/${record.id}/export.md`, el("record-status")));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "row-action";
      remove.textContent = "Delete";
      remove.ariaLabel = `Delete the saved question ${record.goal}`;
      remove.addEventListener("click", async () => {
        if (!window.confirm("Delete this saved question? This cannot be undone. The simulation run itself is kept.")) return;
        try { await api(`/api/analyses/${record.id}`, {method: "DELETE"}); } catch (error) { el("record-status").textContent = error.message; }
        void refreshRecords();
      });
      item.append(open, markdown, remove);
      return item;
    }));
    el("record-status").textContent = records.length ? "" : "No saved questions.";
  } catch (error) {
    el("record-status").textContent = error.message;
  }
}

async function openRecord(id) {
  try {
    const record = await api(`/api/analyses/${id}`);
    analysisId = undefined;
    openPanel("analysis", false);
    renderAnalysis({
      status: "completed", goal: record.goal, steps: record.steps, answer: record.answer, ended_by: record.ended_by,
      interpretation: record.interpretation?.answer ? record.interpretation : null,
      result: record.result ?? null, timings: record.timings, run_id: record.run_id,
      visualization: record.run_available ? record.visualization : null, proposal: null, budget: record.budget,
      usage: record.usage ?? {prompt_tokens: 0, completion_tokens: 0}, run_label: record.run_label, frame: record.frame,
      frames_used: record.frame_range, saved: record,
    });
    el("question").value = record.goal;
    placeResult(record.result?.view === "report");
  } catch (error) {
    el("record-status").textContent = error.message;
  }
}

el("save-analysis").addEventListener("click", async () => {
  if (!analysisId) return;
  el("save-analysis").disabled = true;
  try {
    await post(`/api/agent/analyses/${analysisId}/save`);
    el("save-analysis").textContent = "Saved";
    void refreshRecords();
  } catch (error) {
    el("agent-status").textContent = error.message;
    el("save-analysis").disabled = false;
  }
});

// Non-sensitive view settings survive a reload; missing runs or frames fall back to the defaults.
let uiTimer;
function saveUiState() {
  clearTimeout(uiTimer);
  uiTimer = setTimeout(() => {
    const state = {
      runId: archivedRun?.id, frameId: archivedRun ? frames[frameIndex]?.id : undefined, layer,
      mode: activeMode, compareChoice,
      regionLevel, regionBasis, regionThreshold,
      regionLines: el("region-lines").getAttribute("aria-pressed") === "true", choropleth,
      ...(mapReady ? {center: map.getCenter().toArray(), zoom: map.getZoom()} : {}),
    };
    try { localStorage.setItem(UI_KEY, JSON.stringify(state)); } catch { /* storage may be unavailable */ }
  }, 300);
}

function restoreUiState() {
  if (["district", "dong"].includes(savedUi.regionLevel)) setRegionLevel(savedUi.regionLevel);
  if (["frame", "event_maximum"].includes(savedUi.regionBasis)) el("region-basis").value = regionBasis = savedUi.regionBasis;
  if ([.01, .05, .1, .3].includes(savedUi.regionThreshold)) {
    regionThreshold = savedUi.regionThreshold;
    el("region-threshold").value = String(regionThreshold);
  }
  if (savedUi.regionLines === false) el("region-lines").setAttribute("aria-pressed", "false");
  choropleth = savedUi.choropleth === true;
  el("region-choropleth").setAttribute("aria-pressed", String(choropleth));
  if (["optimized", "reference", "split"].includes(savedUi.compareChoice)) compareChoice = savedUi.compareChoice;
  if (savedUi.layer && savedUi.layer !== "depth") document.querySelector(`[data-layer="${savedUi.layer}"]`)?.click();
}

new ResizeObserver(resizeMaps).observe(document.querySelector(".map-area"));
void init();


let streamRunId = null;
let streamPolling = false;
const streamStatusNames = {waiting:"Waiting", running:"Receiving and computing", completed:"Received", stopped:"Stopped", paused:"Paused", input_gap:"Stopped at a rainfall gap", error:"Failed"};

function streamSeconds(value, digits = 2) {
  return value == null || !Number.isFinite(value) ? "-" : `${value.toFixed(digits)} s`;
}

function renderStream(stream) {
  const panel = el("stream-panel");
  panel.hidden = !stream;
  if (!stream) return;
  const hello = stream.hello || {};
  const latest = stream.latest || {};
  const summary = stream.summary || {};
  const segment = stream.segments?.at(-1);
  streamRunId = segment?.run_id || null;
  const speed = hello.speed ? `${hello.speed}× (${streamSeconds(hello.period_seconds, 1)} per 10 min input)` : "as fast as possible";
  el("stream-status").textContent = (streamStatusNames[stream.status] || stream.status) + (stream.error ? `. ${stream.error}` : "");
  // With no send schedule (speed 0) every input is "due" at the start, so latency is measured from arrival.
  const paced = Boolean(hello.period_seconds);
  const e2e = latest.published_at ? latest.published_at - (paced ? latest.scheduled_at : latest.received_at) : null;
  const rows = [
    ["Method and input rate", `${modeName(stream.mode)}, ${speed}`],
    ["Intervals computed", `${summary.intervals_computed ?? stream.processed_intervals ?? 0} of ${hello.interval_count ?? "-"}`],
    ["Latest rainfall time", latest.interval_start ? formatTime(latest.interval_start) : "-"],
    ["Inputs waiting", latest.queue_length_after_put != null ? `${latest.queue_length_after_put} of ${stream.queue_capacity}` : "-"],
    ["Computation time, latest interval", streamSeconds(latest.calculation_seconds, 3)],
    [paced ? "From scheduled arrival to result" : "From arrival to result", streamSeconds(e2e)],
    ["Sending delayed by a busy receiver", paced ? streamSeconds(latest.sent_at - latest.scheduled_at) : "Not applicable"],
    ["Inputs in, results out", stream.recent ? `${stream.recent.input_rate_per_s.toFixed(2)} and ${stream.recent.throughput_per_s.toFixed(2)} per second` : "-"],
    ["Flooded area in Seoul, 5 cm or more", latest.seoul_flooded_km2 != null ? `${latest.seoul_flooded_km2.toFixed(2)} km²` : "-"],
    ["Flooded area including outside Seoul", latest.flooded_km2 != null ? `${latest.flooded_km2.toFixed(2)} km²` : "-"],
    ["Of which no rain in the last 60 min", latest.flooded_after_rain_km2 != null ? `${latest.flooded_after_rain_km2.toFixed(2)} km²` : "-"],
    ["Stations with estimated rainfall", latest.substituted?.length ? latest.substituted.map(displayText).join(", ") : "None"],
  ];
  if (stream.segment_count > 1) rows.push(["Splits for missing observations", `${stream.segment_count - 1}`]);
  if (summary.deadline_miss_rate != null) rows.push(["Inputs processed late", `${(summary.deadline_miss_rate * 100).toFixed(1)}%`]);
  el("stream-metrics").replaceChildren(...rows.map(([name, value]) => {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = name;
    detail.textContent = value;
    row.append(term, detail);
    return row;
  }));
  el("stream-open").hidden = !streamRunId;
}

async function pollStream() {
  if (streamPolling) return;
  streamPolling = true;
  try {
    const stream = await api("/api/stream/state");
    renderStream(stream);
    // Append frames of a stream run that is open on the map while it is still being received.
    if (stream && archivedRun && archivedRun.id === streamRunId && stream.status === "running") {
      const run = await api(`/api/runs/${streamRunId}`);
      if (archivedRun?.id === run.id && run.frames.length > frames.length) {
        const atEnd = frameIndex === frames.length - 1;
        frames.push(...run.frames.slice(frames.length));
        renderCharts();
        updateTimeline();
        if (atEnd) await selectFrame(frames.length - 1);
      }
    }
  } catch {
    el("stream-panel").hidden = true;
  } finally {
    streamPolling = false;
  }
}

el("stream-open").addEventListener("click", async () => {
  if (!streamRunId) return;
  await refreshHistory();
  chooseHistory(streamRunId);
  await openHistory();
});

// Solar research dock ---------------------------------------------------------------------------------
// The dock reads the server's research session; every value it shows comes from the backend.
// Hidden for the distributed systems presentation; the research backend and dock code stay in place.
const DOCK_VISIBLE = false;
let research;
let researchAuto;
let researchTimer;
let researchError = "";
const scenarioRuns = {};
const researchActive = (session) => Boolean(session) && !["completed", "failed", "cancelled"].includes(session.status);
const km2 = (value) => value == null ? "Not available" : `${num(value, 2)} km²`;
const signedKm2 = (value) => value == null ? "Not available" : `${value >= 0 ? "+" : ""}${num(value, 2)} km²`;
const signedPercent = (value) => value == null ? "" : `${value >= 0 ? "+" : ""}${num(value * 100, 1)}%`;

function conditionText(parameters) {
  const rain = parameters.rainfall_policy === "no_rain" ? "Rain stops"
    : "Rain continues" + (parameters.rain_scale !== 1 ? ` x${num(parameters.rain_scale, 2)}` : "");
  const drainage = parameters.drainage_scale === 1 ? "current drainage" : `drainage x${num(parameters.drainage_scale, 2)}`;
  return `${rain}, ${drainage}, ${parameters.horizon_minutes} min`;
}

function experimentName(experiment, session = research) {
  const number = experiment.label.slice(1);
  if (experiment.role !== "baseline") return `What-if ${number}`;
  const baselines = (session?.experiments ?? []).filter(item => item.role === "baseline").length;
  return baselines > 1 ? `Baseline ${number}` : "Baseline";
}

function keyResult(session) {
  const scenario = [...(session?.experiments ?? [])].reverse().find(item => item.comparison);
  if (!scenario) return "";
  const against = session.experiments.find(item => item.label === scenario.comparison.against);
  const change = scenario.comparison.final_flooded_area_km2;
  const relative = change.resolved === false ? " (within model noise)"
    : change.relative == null ? "" : ` (${signedPercent(change.relative)})`;
  return `${experimentName(scenario, session)}: ${signedKm2(change.difference)}${relative} flooded area vs ${against ? experimentName(against, session) : "Baseline"}`;
}

function renderDock() {
  const session = research;
  const active = researchActive(session);
  const available = researchAuto?.available !== false;
  el("dock").hidden = !DOCK_VISIBLE || !researchAuto;
  el("dock-activity").textContent = active ? session.activity
    : researchAuto?.watching ? (session ? `${session.activity}, watching the simulation` : "Watching the simulation")
    : session?.activity ?? "Ready";
  const running = session?.experiments.find(item => item.status === "running");
  el("dock-line").textContent = displayText(running
    ? `${experimentName(running, session)}: ${conditionText(running.parameters)}`
    : session?.hypothesis ?? session?.goal ?? "");
  el("dock-result").textContent = keyResult(session);
  el("dock-form").classList.toggle("ai-busy", active);
  el("dock-cancel").hidden = !active;
  el("dock-goal-input").disabled = !available;
  el("dock-goal-input").placeholder = available ? "Ask Solar..." : "Solar needs an Upstage API key on the server";
  el("dock-send").disabled = !available || active || !el("dock-goal-input").value.trim();

  el("dock-goal").textContent = displayText(session ? (session.trigger === "auto" ? session.trigger_reason ?? "" : session.goal ?? "") : "");
  // The summary line already shows the current hypothesis; the detail repeats it only while an experiment runs.
  el("dock-hypothesis").textContent = running ? displayText(session?.hypothesis ?? "") : "";
  renderDockSwitch(session);
  renderDockExperiments(session);
  renderDockComparison(session);
  el("dock-answer").replaceChildren(...String(session?.status === "completed" ? session.answer ?? "" : "")
    .split(/\n\n+/).filter(Boolean).map(text => Object.assign(document.createElement("p"), {textContent: displayText(text)})));
  el("dock-error").textContent = researchError || (session?.status === "failed" ? session.error ?? "" : "");
  el("dock-steps").replaceChildren(...(session?.steps ?? []).map(step => {
    const item = document.createElement("li");
    item.textContent = step.label + (step.status === "running" ? ", in progress" : step.status === "error" ? ", failed" : step.status === "skipped" ? ", skipped" : "");
    item.className = step.status === "error" ? "error" : "";
    return item;
  }));
  el("dock-steps").closest("details").hidden = !session?.steps.length;
  el("dock-auto").setAttribute("aria-pressed", String(Boolean(researchAuto?.enabled)));
  el("dock-auto").disabled = !available;
  el("dock-auto-note").textContent = researchAuto?.enabled && researchAuto?.note ? `Last start: ${researchAuto.note}` : "";
}

function renderDockSwitch(session) {
  const shown = (session?.experiments ?? []).filter(item => item.status === "completed" && item.map);
  const target = el("dock-switch");
  if (!shown.length) {
    target.replaceChildren();
    return;
  }
  const button = (label, pressed, action) => {
    const item = document.createElement("button");
    item.type = "button";
    item.textContent = label;
    item.setAttribute("aria-pressed", String(pressed));
    item.addEventListener("click", action);
    return item;
  };
  target.replaceChildren(
    button("Original", !scenarioView, () => void showOriginal()),
    ...shown.map(item => button(experimentName(item, session), scenarioView?.label === item.label && scenarioView.sessionId === session.id,
      () => void showScenario(item.label))),
  );
}

function renderDockExperiments(session) {
  el("dock-experiments").replaceChildren(...(session?.experiments ?? []).map(item => {
    const row = document.createElement("li");
    const name = Object.assign(document.createElement("span"), {className: "name", textContent: experimentName(item, session)});
    const condition = Object.assign(document.createElement("span"), {className: "condition", textContent: conditionText(item.parameters)});
    const state = Object.assign(document.createElement("span"), {className: "state" + (item.status === "failed" ? " error" : "")});
    state.textContent = item.status === "running" ? `${Math.round(item.progress * 100)}%`
      : item.status === "failed" ? "Failed" : item.summary ? `${km2(item.summary.final?.flooded_area_km2)} flooded` : "";
    row.append(name, condition, state);
    if (item.status === "running") {
      const bar = document.createElement("progress");
      bar.max = 1;
      bar.value = item.progress;
      row.append(bar);
    }
    if (item.hypothesis && item.role !== "baseline" && item.hypothesis !== session.hypothesis) {
      row.append(Object.assign(document.createElement("span"), {className: "hypothesis", textContent: displayText(item.hypothesis)}));
    }
    return row;
  }));
}

function comparedExperiment(session) {
  if (!session) return null;
  const chosen = scenarioView?.sessionId === session.id && session.experiments.find(item => item.label === scenarioView.label && item.comparison);
  return chosen || [...(session?.experiments ?? [])].reverse().find(item => item.comparison);
}

function renderDockComparison(session) {
  const scenario = comparedExperiment(session);
  const baseline = scenario && session.experiments.find(item => item.label === scenario.comparison.against);
  el("dock-compare").hidden = !scenario || !baseline;
  if (!scenario || !baseline) return;
  const comparison = scenario.comparison;
  el("dock-compare-title").textContent = `${experimentName(scenario, session)} and ${experimentName(baseline, session)}, ${conditionText(scenario.parameters)}`;
  const value = (term, main, note) => {
    const item = document.createElement("div");
    const dt = Object.assign(document.createElement("dt"), {textContent: term});
    const dd = Object.assign(document.createElement("dd"), {textContent: main});
    if (note) dd.append(Object.assign(document.createElement("small"), {textContent: note}));
    item.append(dt, dd);
    return item;
  };
  const area = comparison.final_flooded_area_km2;
  const depth = comparison.max_depth_m;
  el("dock-compare-values").replaceChildren(
    value("Flooded area at the end", km2(area.scenario), `${experimentName(baseline, session)} ${km2(area.baseline)}`),
    value("Difference", signedKm2(area.difference), area.resolved === false
      ? `Within model noise of ${km2(area.noise)}` : signedPercent(area.relative)),
    value("Deepest water", `${num(depth.scenario, 2)} m`, `${experimentName(baseline, session)} ${num(depth.baseline, 2)} m`),
  );
  el("dock-attribution").textContent = comparison.attribution === "combined"
    ? "Rain and drainage both changed, so this is their combined effect, not either one alone." : "";
  drawDockChart(scenario, baseline, session);
}

function drawDockChart(scenario, baseline, session) {
  const series = (item) => item.summary ? [{minutes: 0, value: item.summary.initial.flooded_area_km2},
    ...item.summary.series.map(point => ({minutes: point.minutes, value: point.flooded_area_km2}))] : [];
  const lines = [{item: baseline, color: tone.reference ?? "#B4B4B4"}, {item: scenario, color: tone.optimized ?? "#202020"}]
    .map(line => ({...line, points: series(line.item)}));
  const all = lines.flatMap(line => line.points);
  if (!all.length) {
    el("dock-chart").replaceChildren();
    return;
  }
  const width = 600, height = 120, left = 64, right = 12, top = 10, bottom = 28;
  const span = Math.max(...all.map(point => point.minutes)) || 1;
  let low = Math.min(...all.map(point => point.value));
  let high = Math.max(...all.map(point => point.value));
  if (high - low < 1e-6) { low -= 0.5; high += 0.5; }
  const x = (minutes) => left + (width - left - right) * minutes / span;
  const y = (value) => top + (height - top - bottom) * (1 - (value - low) / (high - low));
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Flooded area over time after the snapshot");
  const add = (tag, attributes, text) => {
    const node = document.createElementNS(ns, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    if (text != null) node.textContent = text;
    svg.append(node);
  };
  for (const value of [low, high]) {
    add("line", {x1: left, x2: width - right, y1: y(value), y2: y(value), stroke: tone.grid ?? "#E6E6E6"});
    add("text", {x: left - 6, y: y(value) + 4, "text-anchor": "end"}, `${num(value, 2)} km²`);
  }
  add("text", {x: left, y: height - 6, "text-anchor": "start"}, "Snapshot");
  add("text", {x: width - right, y: height - 6, "text-anchor": "end"}, `+${span} min`);
  for (const line of lines) {
    if (line.points.length < 2) continue;
    add("polyline", {points: line.points.map(point => `${x(point.minutes).toFixed(1)},${y(point.value).toFixed(1)}`).join(" "),
      fill: "none", stroke: line.color, "stroke-width": 2, "stroke-linejoin": "round"});
  }
  const key = document.createElement("div");
  key.className = "key";
  for (const line of lines) {
    const item = document.createElement("span");
    const swatch = document.createElement("i");
    swatch.style.background = line.color;
    item.append(swatch, experimentName(line.item, session));
    key.append(item);
  }
  el("dock-chart").replaceChildren(svg, key);
}

function setScenarioOverlay(image, coordinates) {
  if (!mapReady) return;
  if (!map.getSource("depth")) {
    setOverlay(map, image);
  }
  map.getSource("depth")?.updateImage({image, coordinates});
}

async function showScenario(label, index) {
  const session = research;
  const experiment = session?.experiments.find(item => item.label === label && item.status === "completed" && item.map);
  if (!experiment) return;
  for (let tries = 0; !mapReady && tries < 150; tries += 1) await new Promise(resolve => setTimeout(resolve, 200));
  if (!mapReady) return;
  try {
    const runId = experiment.map.run_id;
    scenarioRuns[runId] ??= await api("/api/runs/" + runId);
    const run = scenarioRuns[runId];
    const saved = run.frames;
    const position = Math.max(0, Math.min(index ?? saved.length - 1, saved.length - 1));
    scenarioView = {sessionId: session.id, label, index: position, runId, experiment};
    updateSensitivityOption();
    const image = await decodeImage("/api/frames/" + saved[position].id + ".png");
    if (scenarioView?.runId !== runId || scenarioView.index !== position) return;
    setScenarioOverlay(image, run.map.frame_coordinates);
    displayedKey = undefined;
    const start = new Date(experiment.summary.start);
    const time = new Date(saved[position].time);
    el("scenario-name").textContent = `${experimentName(experiment, session)}: ${conditionText(experiment.parameters)}`;
    el("scenario-time").textContent = `${dateFormat.format(time)} KST, +${Math.round((time - start) / 60000)} min after the snapshot`;
    el("scenario-prev").disabled = position === 0;
    el("scenario-next").disabled = position === saved.length - 1;
    el("scenario-label").hidden = false;
    mapMessage("");
  } catch (error) {
    mapMessage("The what-if map could not be loaded.");
  }
  renderDock();
}

async function showOriginal() {
  if (!scenarioView) return;
  scenarioView = undefined;
  updateSensitivityOption();
  el("scenario-label").hidden = true;
  displayedKey = undefined;
  renderDock();
  await selectFrame(frameIndex, true);
}

async function pollResearch() {
  clearTimeout(researchTimer);
  try {
    const data = await api("/api/research/current");
    if (scenarioView && data.session?.id !== scenarioView.sessionId) await showOriginal();
    research = data.session;
    researchAuto = data.auto;
  } catch {
    researchAuto = undefined;
  }
  renderDock();
  researchTimer = setTimeout(pollResearch, researchActive(research) ? 2000 : 10000);
}

el("dock-toggle").addEventListener("click", () => {
  const open = el("dock-detail").hidden;
  el("dock-detail").hidden = !open;
  el("dock-toggle").setAttribute("aria-expanded", String(open));
});
el("dock-goal-input").addEventListener("input", renderDock);
el("dock-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const goal = el("dock-goal-input").value.trim();
  if (!goal || researchActive(research)) return;
  researchError = "";
  el("dock-send").disabled = true;
  try {
    research = await post("/api/research", {goal, context: {run_id: shownRunId() || undefined, frame_id: shownFrame?.id}});
    el("dock-goal-input").value = "";
  } catch (error) {
    researchError = error.message;
    el("dock-detail").hidden = false;
    el("dock-toggle").setAttribute("aria-expanded", "true");
  }
  await pollResearch();
});
el("dock-cancel").addEventListener("click", async () => {
  if (!research) return;
  await post(`/api/research/${research.id}/cancel`).catch(() => undefined);
  await pollResearch();
});
el("dock-auto").addEventListener("click", async () => {
  try {
    researchAuto = await post("/api/research/auto", {enabled: !researchAuto?.enabled});
  } catch (error) {
    researchError = error.message;
  }
  renderDock();
});
el("scenario-original").addEventListener("click", () => void showOriginal());
el("scenario-prev").addEventListener("click", () => scenarioView && void showScenario(scenarioView.label, scenarioView.index - 1));
el("scenario-next").addEventListener("click", () => scenarioView && void showScenario(scenarioView.label, scenarioView.index + 1));
void pollResearch();
