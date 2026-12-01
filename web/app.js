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
  select: token("--map-select", "#c2410c"),
  analysis: token("--map-analysis", "#e0662b"),
  axis: token("--chart-axis", "#526672"),
  grid: token("--chart-grid", "#e3ecf3"),
  cursor: token("--chart-cursor", "#163a60"),
  reference: token("--chart-reference", "#6a6788"),
  rain: token("--chart-rain", "#9fd3e0"),
  rainMean: token("--chart-rain-mean", "#2a8fa8"),
  extra: token("--chart-extra", "#a6602a"),
  active: token("--chart-active", "#f6c24a"),
};
const statusLabels = {
  ready: "계산 대기", idle: "계산 대기", running: "계산 중", paused: "일시 정지",
  completed: "계산 완료", error: "오류",
};
const actionLabels = {start: "모의 시작", pause: "일시 정지", resume: "계속 계산"};
const pointHint = "지도에서 지점을 누르면 그 지점의 수심과 배수능력을 표시합니다.";
const dateFormat = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul", month: "long", day: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const clockFormat = new Intl.DateTimeFormat("ko-KR", {timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const dayFormat = new Intl.DateTimeFormat("ko-KR", {timeZone: "Asia/Seoul", month: "long", day: "numeric"});
// "8월 8일 00:00 ~ 23:10" for one day, both dates otherwise; the stored KST title is the fallback.
function periodLabel(scenario) {
  if (!scenario?.start || !scenario?.end) return scenario?.title?.replace(/ KST$/, "") ?? "";
  const start = new Date(scenario.start), end = new Date(scenario.end);
  return (scenario.title?.startsWith("스트림") ? "스트림 " : "") + (dayFormat.format(start) === dayFormat.format(end)
    ? `${dayFormat.format(start)} ${clockFormat.format(start)} ~ ${clockFormat.format(end)}`
    : `${dateFormat.format(start)} ~ ${dateFormat.format(end)}`);
}
const scenarioOption = (scenario) => new Option(periodLabel(scenario), scenario.id);

let health;
let catalog = [];
let map;
let referenceMap;
let referenceReady = false;
let referenceMarker;
let referenceFrames = [];
let currentRun;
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
const drainageLabels = {facility: "서울 밖 배수율 (mm/h)", uniform: "배수율 (mm/h)"};
let compareView = false;
let splitWanted = true;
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
function fitRegion(bounds) {
  const padding = Math.min(44, Math.round(map.getContainer().clientHeight * 0.1));
  map.fitBounds([[bounds[0],bounds[1]],[bounds[2],bounds[3]]], {padding, duration: 0});
}
function updateDraft(bounds) {
  draftBounds = bounds?.some((value, i) => value !== mapBounds[i]) ? bounds : undefined;
  el("draft-key").hidden = !draftBounds;
  if (mapReady) map.getSource("draft").setData(draftBounds ? polygon(draftBounds) : {type: "FeatureCollection", features: []});
}
function updateDomain(bounds, fit=false) {
  mapBounds = bounds;
  updateDraft();
  el("map-title").textContent = areaName(bounds);
  if (!mapReady) return;
  for (const view of readyMaps()) view.getSource("domain").setData(
    metadata.domain ? {type:"Feature", properties:{}, geometry:metadata.domain} : polygon(bounds),
  );
  if (fit) fitRegion(bounds);
}
async function previewRegion(fit=true) {
  const version = ++regionVersion;
  regionReady = false;
  renderState(replayState);
  el("region-info").textContent = "지형과 강우 자료를 확인하는 중";
  try {
    const data = await post("/api/region", settings());
    if (version !== regionVersion) return;
    catalog = data.scenarios;
    renderScenarios();
    regionReady = true;
    el("workspace-alert").hidden = true;
    el("region-info").textContent = data.warning ?? "";
    el("region-memory").textContent = `계산 격자 ${data.map.valid_cell_count.toLocaleString("ko-KR")}개, 예상 메모리 약 ${data.estimated_memory_mb} MB`;
    if (!archivedRun && !replayState.run_id) {
      metadata = {...metadata, ...data.map};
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
      el("workspace-error").textContent = "모의에 필요한 입력 자료를 확인하지 못했습니다. " + error.message;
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
  const names = {seoul:"서울 전역",gangnam:"강남역 주변",yeouido:"여의도 주변",mapo:"마포 주변",songpa:"송파 주변"};
  const key = presetKey(bounds);
  return key ? names[key] : "직접 지정한 범위";
}
const runKind = (run) => run.reference_id ? "두 방식 비교" : modeName(run.mode);
const runTitle = (run) => `${areaName(run.map.bounds)}, ${runKind(run)}`;
const runStatusNames = {completed:"완료",stopped:"중단",interrupted:"서버 종료로 중단",running:"계산 중",streaming:"강우 입력 수신 중",paused:"일시 정지",error:"오류",archived:"이전 기록"};

async function refreshHistory() {
  historyRuns = await api("/api/runs");
  renderHistory();
  return historyRuns;
}

// A row opens its result; the secondary action copies its settings into the 실행 tab.
function renderHistory() {
  const list = el("history-list");
  if (!historyRuns.length) {
    const item = document.createElement("li");
    item.className = "chart-note";
    item.textContent = "저장된 모의가 없습니다.";
    list.replaceChildren(item);
    return;
  }
  list.replaceChildren(...historyRuns.map(run => {
    const item = document.createElement("li");
    item.classList.toggle("current", run.id === shownRunId());
    const button = document.createElement("button");
    button.type = "button";
    const meta = document.createElement("span");
    meta.className = "meta";
    const partial = run.frame_count === run.scenario.interval_count ? null : `${run.frame_count}/${run.scenario.interval_count}개 시각`;
    meta.textContent = [periodLabel(run.scenario), partial,
      run.map.drainage_source === "facility" ? null : drainageName(run),
      run.status === "completed" ? null : runStatusNames[run.status] ?? run.status].filter(Boolean).join(", ") +
      // Repeated measurements share every setting, so the save time on its own line is what tells them apart.
      (run.updated_at ? `\n저장 ${formatTime(run.updated_at)}` : "");
    const title = document.createElement("span");
    title.className = "run-title";
    title.append(runTitle(run));
    if (run.id === shownRunId()) {
      const open = document.createElement("small");
      open.textContent = "지도에 열림";
      title.append(open);
    }
    button.title = `실행 ID ${run.id}` + (run.updated_at ? `, 저장 ${formatTime(run.updated_at)}` : "");
    button.append(title, meta);
    button.addEventListener("click", () => { historyChoice = run.id; void openHistory(); });
    const reuse = document.createElement("button");
    reuse.type = "button";
    reuse.className = "row-action";
    reuse.textContent = "설정 불러오기";
    reuse.title = "이 모의의 지역, 강우 기간, 고급 설정을 실행 탭에 채웁니다";
    reuse.addEventListener("click", () => reuseRun(run.id));
    item.append(button, reuse);
    return item;
  }));
}

function chooseHistory(id) {
  historyChoice = id;
  renderHistory();
}
function drainageName(run) {
  return run.map.drainage_source === "facility" ? "시설 자료 기반 배수" :
    `배수율 ${run.settings?.drain_mm_h ?? run.map.default_drain_mm_h} mm/h`;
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
    metadata = {...metadata,...run.map};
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
    el("history-info").hidden = true;
    renderHistory();
    if (focus) el("frame-label").focus();
  } catch(error) {
    if (version === historyVersion) {
      el("history-info").textContent = error.message;
      el("history-info").hidden = false;
    }
  }
}

function formatTime(value) {
  return value ? dateFormat.format(new Date(value)) : "없음";
}

async function api(path, settings) {
  const response = await fetch(path, settings);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `요청을 처리하지 못했습니다 (HTTP ${response.status}).`);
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
  el("select-area").textContent = enabled && !analysisArea ? "지정 취소" : "범위 다시 지정";
  el("select-analysis-area").textContent = enabled && analysisArea ? "영역 선택 취소" : "지도에서 사각형 영역 선택";
  el("selection-guide").hidden = !enabled;
  el("selection-hint").textContent = !enabled ? "" : analysisArea
    ? "통계를 볼 영역의 한쪽 모서리를 누르세요" : "모의할 범위의 한쪽 모서리를 누르세요";
  renderState(replayState);
}

function renderState(state) {
  replayState = state;
  const status = el("status");
  const hasSession = ["running","paused"].includes(state.status);
  const label = hasSession ? (state.mode ? modeName(state.mode) + " " : "") + statusLabels[state.status] :
    state.status === "error" ? "계산 오류" : "";
  if (status.textContent !== label) status.textContent = label;
  status.dataset.status = state.status;
  el("live").hidden = !archivedRun || !state.run_id;
  const operation = {running: "pause", paused: "resume"}[state.status] || "start";
  const primary = el("primary");
  primary.dataset.operation = operation;
  primary.textContent = actionLabels[operation];
  primary.classList.toggle("primary", operation === "start");
  primary.disabled = busy || !health?.replay_ready || (operation === "start" && (!regionReady || selecting || !catalog.length));
  // Progress belongs to the run being computed now; a finished run says so once and stops counting.
  const progress = document.querySelector(".run-progress");
  progress.hidden = !state.run_id;
  progress.classList.toggle("done", state.status === "completed");
  el("progress").value = state.progress || 0;
  el("progress-title").textContent = state.status === "completed" ? "계산 완료" :
    (state.mode && hasSession ? modeName(state.mode) + " " : "") + (statusLabels[state.status] ?? "계산 중");
  el("progress-label").textContent = state.status === "completed" ? "" : `${Math.round((state.progress || 0)*100)}%`;
  el("computed-time").textContent = state.simulated_time_utc && state.status !== "completed"
    ? `${formatTime(state.simulated_time_utc)}까지 계산함` : "";
  for (const id of ["area","drain","drainage","threads","boundary","mode"]) el(id).disabled = busy || hasSession;
  el("select-area").hidden = el("area").value !== "custom";
  el("select-area").disabled = busy || hasSession || !mapReady;
  el("scenario").disabled = busy || hasSession || catalog.length === 0;
  el("reset").hidden = !hasSession;
  el("reset").disabled = busy;
  el("advanced-summary").textContent = el("mode").selectedOptions[0]?.textContent ?? "";
  if (state.error) notice(state.error);
}

function renderFrameDetails(frame) {
  el("optimized-title").textContent = legacyMode(frame?.mode) ? "이전 알고리즘" : "최적화 방식";
  el("frame-time").textContent = frame ? formatTime(frame.time) : "결과 없음";
  el("depth").textContent = frame ? `${frame.max_depth_m.toFixed(2)} m` : "-";
  el("rain").textContent = frame ? `${frame.rain_max_mm.toFixed(1)} mm` : "-";
  const blockFrame = frame?.mode === "optimized" ? frame : undefined;
  el("cells").textContent = frame?.valid_cell_count == null ? "-" : frame.valid_cell_count.toLocaleString("ko-KR") + "개";
  el("blocks").textContent = blockFrame ? percent(blockFrame.active_block_ratio) : frame?.mode === "reference" ? "전체 계산" : "-";
  const compactCount = (value) => value == null ? "-" : Number(value).toLocaleString("ko-KR", {notation: "compact", maximumFractionDigits: 2}) + "회";
  el("kernel-calls").textContent = frame ? compactCount(frame.cumulative_cell_updates) : "-";
  el("flux-calls").textContent = frame ? compactCount(frame.cumulative_flux_updates) : "-";
  el("workers").textContent = frame ? frame.worker_count.toString() + "개" : "-";
  el("timeline").setAttribute("aria-valuetext", formatTime(frame?.time));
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
  el("reference-empty").hidden = false;
  el("optimized-empty").hidden = false;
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
  stopPlayback();
  frameIndex = -1;
  follow = true;
  setHighlight([]);
  removeFrame();
  updateTimeline();
  resetRegionStats();
}

function updateTimeline() {
  const slider = el("timeline");
  const timeline = timelineFrames();
  slider.max = Math.max(0, timeline.length - 1);
  slider.value = Math.max(frameIndex, 0);
  slider.disabled = timeline.length < 2;
  el("play").disabled = timeline.length < 2;
  el("latest").disabled = frameIndex >= frames.length - 1 || !frames.length;
  el("first").disabled = el("previous").disabled = frameIndex <= 0;
  el("next").disabled = frameIndex >= timeline.length - 1;
  el("latest").title = archivedRun ? "마지막으로" : "마지막으로 (계산 중이면 새 결과를 따라감)";
  el("live").hidden = !archivedRun || !replayState.run_id;
  const select = el("frame-select");
  if (select.dataset.key !== `${runId}/${timeline.length}`) {
    select.dataset.key = `${runId}/${timeline.length}`;
    select.replaceChildren(...timeline.map((item, i) => new Option(formatTime(item.time), String(i))));
  }
  select.disabled = timeline.length < 2;
  if (frameIndex >= 0) select.value = String(frameIndex);
  el("time-start").parentElement.hidden = timeline.length < 2;
  el("time-start").textContent = formatTime(timeline[0]?.time);
  el("time-end").textContent = formatTime(timeline.at(-1)?.time);
}


const num = (value, digits = 1) => Number(value).toLocaleString("ko-KR", {maximumFractionDigits: digits});
const percent = (value) => value == null ? "-" : num(value * 100) + "%";
// Archived runs of the retired adaptive algorithm keep their own label and never read as the optimized method.
const legacyMode = (mode) => mode != null && mode !== "reference" && mode !== "optimized";
const modeName = (mode) => mode === "reference" ? "기존 방식" : mode === "optimized" ? "최적화 방식" :
  mode ? "이전 알고리즘" : "이전 기록";
const change = (value, less, more) => value == null ? "-" : `${num(Math.abs(value) * 100)}% ${value >= 0 ? less : more}`;
const readyMaps = () => [mapReady && map, referenceReady && referenceMap].filter(Boolean);
const timelineFrames = () => referenceFrames.length > frames.length ? referenceFrames : frames;

async function setRun(run) {
  const reference = run.reference_id && (currentRun?.reference_id === run.reference_id && referenceFrames.length
    ? referenceFrames : (await api("/api/runs/" + run.reference_id)).frames);
  if (run.id !== runId) return;
  currentRun = run;
  referenceFrames = reference || [];
  renderMetrics(shownFrame);
  renderRunChip();
  scheduleRegionStats();
}

function setOverlay(view, image) {
  if (!image) {
    if (view.getSource("depth")) {
      view.removeLayer("flood");
      view.removeSource("depth");
    }
    return;
  }
  if (!view.getSource("depth")) {
    view.addSource("depth", {type:"image", coordinates:metadata.frame_coordinates});
    view.addLayer({id:"flood",type:"raster",source:"depth",
      paint:{"raster-fade-duration":0,"raster-resampling":"nearest","raster-opacity":overlayOpacity}}, "domain-outline");
  }
  view.getSource("depth").updateImage({image, coordinates:metadata.frame_coordinates});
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
  el("point-reading").textContent = "지점 정보를 확인하는 중";
  marker ??= new Marker({color:tone.depth,scale:.65});
  referenceMarker ??= new Marker({color:tone.depth,scale:.65});
  marker.setLngLat(point).addTo(map);
  referenceMarker.setLngLat(point).addTo(referenceMap);
  el("point-panel").hidden = false;
  if (activeMode !== "analysis" && activeMode !== "comparison") {
    openPanel("point-panel", false);
    el("rail-body").scrollTop = 0;
  }
  renderPointRegions(point);
  renderAgentContext();
  void showPoint(point);
}

const seconds = (value, digits = 2) => value == null ? "-" : num(value, digits) + "초";

function renderMetrics(frame) {
  const data = frame?.comparison;
  const own = frame?.calculation_seconds;
  const run = currentRun?.reference_id && currentRun.status === "completed" ? currentRun : null;
  // Stream comparisons store no per-time comparison, so the run totals stand in for them.
  const total = !data && run?.performance ? run.performance : null;
  const summary = data ?? total;
  el("metric-scope").textContent = data ? "현재 모의 시각까지 누적" :
    total ? "모의 전체" : "두 방식을 비교한 결과를 열면 표시합니다.";
  // Stream comparisons kept only run totals: say once that depth differences were not recorded instead of a row of blanks.
  el("diff-stats").hidden = !data;
  el("diff-note").textContent = data || !total ? "두 계산 방식 사이의 차이입니다. 실제 침수와 비교한 정확도가 아닙니다."
    : "이 결과에는 시각별 수심 비교 기록이 없습니다.";
  el("reference-time").textContent = seconds(total ? run.reference?.calculation_seconds :
    frame?.mode === "reference" ? own : data?.reference_seconds);
  el("calculation-time").textContent = seconds(total ? run.calculation_seconds : frame?.mode === "optimized" ? own : null);
  el("speedup").textContent = change(summary?.time_reduction, "단축", "늘어남");
  el("reduction").hidden = summary?.cell_reduction == null;
  el("reduction").textContent = "기존 방식보다 " + change(summary?.cell_reduction, "감소", "증가");
  el("flux-reduction").hidden = summary?.flux_reduction == null;
  el("flux-reduction").textContent = "기존 방식보다 " + change(summary?.flux_reduction, "감소", "증가");
  const noRecord = "-";
  el("rmse").textContent = data ? (data.rmse_m * 1000).toFixed(2) + " mm" : noRecord;
  el("flood-rmse").hidden = data?.flood_rmse_m == null;
  el("flood-rmse").textContent = data?.flood_rmse_m == null ? "" :
    "침수 영역 안에서는 " + num(data.flood_rmse_m * 1000, 2) + " mm";
  el("iou").textContent = !data ? noRecord : data.iou == null ? "침수 없음" : percent(data.iou);
  el("max-diff-row").hidden = data?.max_abs_m == null;
  el("max-diff").textContent = data?.max_abs_m == null ? "" : num(data.max_abs_m * 1000, 3) + " mm";
  el("latency").textContent = frame?.update_latency_seconds == null ? "-" : num(frame.update_latency_seconds, 2) + "초";
  el("total-performance").textContent = data && run?.performance ? "모의 전체 기준으로는 계산 시간 " +
    change(run.performance.time_reduction, "단축", "늘어남") + " (" + num(run.performance.speedup, 2) + "배 속도), 물 흐름 계산 " +
    change(run.performance.cell_reduction, "감소", "증가") + ", 격자 사이로 물을 옮긴 계산 " + change(run.performance.flux_reduction, "감소", "증가") + "입니다." : "";
  renderTimeBreakdown(frame);
}

function renderTimeBreakdown(frame) {
  // Storage, comparison and wall time are totals written when a run completes.
  const run = currentRun?.status === "completed" && frame && currentRun.mode === frame.mode ? currentRun : null;
  el("time-calculation").textContent = frame ? seconds(run?.calculation_seconds ?? frame.calculation_seconds) : "-";
  el("time-storage").textContent = run ? seconds(run.storage_seconds) : frame ? "완료 후 표시" : "-";
  el("time-comparison").textContent = !run ? (frame ? "완료 후 표시" : "-") :
    run.reference_id ? seconds(run.comparison_seconds) : "비교 없음";
  el("time-elapsed").textContent = frame ? seconds(run ? run.elapsed_seconds : frame.elapsed_seconds) : "-";
  const notes = ["계산 시간에는 강우 반영, 강우 요약 갱신, 블록 분류, 물 흐름 계산만 들어갑니다."];
  if (el("time-elapsed").textContent !== "-") notes.push("전체 경과는 준비부터 저장 완료까지 걸린 시간이며 일시 정지한 시간을 포함합니다.");
  if (run?.reference_reused === true) notes.push("기존 방식은 같은 조건으로 저장된 결과를 다시 써서 이번에는 계산하지 않았습니다.");
  else if (run?.reference_reused === false && run.reference?.elapsed_seconds != null)
    notes.push("기존 방식을 먼저 계산했고, 그 전체 경과는 " + seconds(run.reference.elapsed_seconds, 1) + "입니다.");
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
  key.hidden = layer === "depth" || layer === "drainage";
  key.replaceChildren();
  renderScale();
  const entries = {
    blocks: [["물 흐름 계산","#1e89d2"],["경계에서 들어오는 물만 반영","#f6c24a"],
      ["물 흐름 계산 생략","#8c9ba8"],["강우와 배수는 모든 영역에서 계산","transparent"]],
    difference: [["5 cm 이상 낮음","#164fb1"],["1 mm ~ 5 cm 낮음","#55a4d5"],["1 mm ~ 5 cm 높음","#f49851"],["5 cm 이상 높음","#b83a1b"]],
    observed: [["서울시 침수흔적도 (2022년 8월 8~9일)","#8e2366"]],
  }[layer] ?? [];
  for (const [name,color] of entries) addKey(key,name,color);
  if (layer === "difference") {
    const note = document.createElement("span");
    note.className = "legend-note";
    note.textContent = "최적화 방식 수심에서 기존 방식 수심을 뺀 값";
    key.append(note);
  }
  const summary = el("observed-summary");
  summary.hidden = layer !== "observed";
  const ref = currentRun?.reference?.observed_overlap ??
    (currentRun?.mode === "reference" ? currentRun.observed_overlap : null);
  const stream = currentRun?.mode === "optimized" ? currentRun.observed_overlap : null;
  summary.textContent = ref || stream
    ? "흔적도 면적 중 모의 최대 수심 5 cm 이상과 겹치는 비율: 기존 방식 " + percent(ref?.observed_coverage) +
      ", 최적화 방식 " + percent(stream?.observed_coverage)
    : "모의 최대 수심은 계산을 마친 결과에서 표시합니다.";
}

async function selectFrame(index, force = false) {
  frameIndex = index;
  updateTimeline();
  renderCharts();
  const frame = frames[index];
  const pair = frame?.reference_frame_id ? referenceFrames.find(item => item.id === frame.reference_frame_id) : referenceFrames[index];
  const ref = frame?.mode === "reference" ? frame : pair;
  const stream = frame?.mode === "reference" ? undefined : frame;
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
    if (observation && !observedData) observedData = await api("/api/map/observed");
    if (drainageLayer) {
      const url = currentRun ? "/api/runs/" + currentRun.id + "/drainage.png" : "/api/region/drainage.png?v=" + regionVersion;
      const image = await decodeImage(url).catch(() => undefined);
      if (version !== viewVersion) return;
      for (const view of readyMaps()) {
        setOverlay(view, image);
        setVisibility(view, "observed-fill", false);
        setVisibility(view, "pumps", true);
      }
      el("reference-empty").hidden = el("optimized-empty").hidden = true;
      shownFrame = shown;
      displayedKey = key;
      renderFrameDetails(shown);
      updateGauges();
      mapMessage(image ? "" : "이 결과에는 배수능력 지도가 저장되지 않았습니다. 새로 모의하면 표시됩니다.");
      if (selectedPoint) await showPoint(selectedPoint, shown);
      return;
    }
    const completed = currentRun?.status === "completed";
    const maximumUrl = (id) => id && "/api/runs/" + id + "/maximum.png";
    const [refImage, streamImage] = await Promise.all([
      referenceReady && decodeImage(observation
        ? maximumUrl(currentRun?.reference_id ?? (completed && currentRun?.mode === "reference" && currentRun?.id)) : refUrl),
      decodeImage(observation ? maximumUrl(completed && currentRun?.mode !== "reference" && currentRun?.id) : streamUrl),
    ]);
    if (version !== viewVersion) return;
    // A run computed only with the reference method still shows its depth on the single map.
    const mainImage = streamImage || (!compareView && !stream ? refImage : undefined);
    for (const view of readyMaps()) {
      setVisibility(view, "pumps", false);
      setOverlay(view, view === map ? mainImage : refImage);
      if (observation && !view.getSource("observed")) {
        view.addSource("observed", {type:"geojson",data:observedData,attribution:"서울시 OA-15636 침수흔적도"});
        view.addLayer({id:"observed-fill",type:"fill",source:"observed",paint:{"fill-color":"#8e2366","fill-opacity":.50}});
      } else if (view.getLayer("observed-fill")) {
        view.setLayoutProperty("observed-fill","visibility",observation ? "visible" : "none");
      }
    }
    el("reference-empty").hidden = Boolean(refImage) || observation;
    el("optimized-empty").hidden = Boolean(mainImage) || observation;
    el("reference-empty").textContent = blockLayer && ref
      ? "기존 방식은 모든 영역을 계산합니다" : "이 시각에 기존 방식 결과가 없습니다";
    el("optimized-empty").textContent = stream && layer === "difference" ? "같은 시각의 기존 방식 결과가 있어야 차이를 볼 수 있습니다" :
      stream && blockLayer ? "이 결과에는 계산 영역 기록이 없습니다" :
      !stream && ref ? "기존 방식만 계산한 결과입니다" : "이 시각에 최적화 방식 결과가 없습니다";
    shownFrame = shown;
    displayedKey = key;
    renderFrameDetails(shown);
    updateGauges();
    mapMessage("");
    if (selectedPoint) await showPoint(selectedPoint, shown);
  } catch (error) {
    if (version === viewVersion) mapMessage(observedData || layer !== "observed"
      ? "지도 자료를 불러오지 못했습니다." : error.message);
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
    ["rain_interval_mm","10분 강우량",tone.rainMean],["sliding_mm","최근 60분 누적",tone.depth],
    ["decaying_mm","감쇠 누적",tone.extra],
  ].map(([key,label,color]) => ({
    label,color,values:source.map(item => Math.max(...indices.map(i => item[key][i]))),
  }));
  const maximum = Math.max(1, ...series.flatMap(item => item.values));
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("viewBox","0 0 360 113");
  svg.setAttribute("role","img");
  svg.setAttribute("aria-label","이 지점의 강우 시계열, 최대 " + num(maximum) + " mm");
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
    element("text",{x:46,y:y(v)+4,fill:tone.axis,"font-size":13,"text-anchor":"end"},`${num(v)} mm`);
  }
  element("text",{x:52,y:107,fill:tone.axis,"font-size":13},formatTime(source[0]?.time));
  element("text",{x:355,y:107,fill:tone.axis,"font-size":13,"text-anchor":"end"},formatTime(source.at(-1)?.time));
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
  const drainSearch = new URLSearchParams({lon:point.lng,lat:point.lat,...(currentRun ? {run:currentRun.id} : {})});
  let drainError = "";
  const drainInfo = await api("/api/drainage/point?" + drainSearch).catch((error) => { drainError = error.message; return null; });
  if (version !== pointVersion) return;
  const drainKind = {assumed: "가정값", sewer: "시설 자료 추정값", pump: "시설 자료 추정값"}[drainInfo?.drain_source] ?? "";
  const drain = drainInfo ? "\n배수능력 근거: " + drainInfo.basis : "";
  const drainLine = drainInfo ? `배수능력 ${num(drainInfo.drain_mm_h)} mm/h` + (drainKind ? ` (${drainKind})` : "") : "";
  if (!frame) {
    el("point-reading").textContent = drainInfo ? drainLine : drainError;
    el("point").textContent = drainInfo ? drain.trimStart() + "\n모의 결과를 열면 이 지점의 수심도 표시합니다." : drainError;
    return;
  }
  try {
    const result = await api("/api/frames/" + frame.id + "/point?" + search);
    if (version !== pointVersion) return;
    const ref = result.reference_depth_m;
    el("point-reading").textContent = `수심 ${num(result.depth_m*1000, 1)} mm` +
      (frame.mode !== "reference" && ref != null ? ` (기존 방식 ${num(ref*1000, 1)} mm)` : "") + (drainLine ? "\n" + drainLine : "");
    const blockState = {active: "물 흐름 계산", receiver: "경계에서 들어오는 물만 반영",
      skipped: "물 흐름 계산 생략"}[result.block_state];
    el("point").textContent =
      "Tile " + result.tile_id + ", " + modeName(frame.mode) +
      (blockState ? "\n블록 " + result.block_id + ": " + blockState + " (" + formatTime(result.time) + " 직전 계산 단계)" : "") +
      (result.rain_interval_mm == null ? "" :
      "\n관측소 강우량: 10분 " + num(result.rain_interval_mm) + " mm, 최근 60분 " + num(result.sliding_mm) +
      " mm, 감쇠 누적 " + num(result.decaying_mm) + " mm") +
      (frame.mode === "reference" ? "" :
        "\n수심: 기존 방식 " + (ref == null ? "자료 없음" : num(ref*1000,2) + " mm") +
        ", " + modeName(frame.mode) + " " + num(result.depth_m*1000,2) + " mm" +
        (ref == null ? "" : ", 차이 " + num(result.difference_m*1000,2) + " mm")) +
      (result.max_tile_depth_m == null ? "" : "\nTile 최대 수심 " + num(result.max_tile_depth_m*1000,2) + " mm") + drain;
    renderWindows(frame,result.gauge_indices);
  } catch (error) {
    if (version === pointVersion) {
      el("point-reading").textContent = "지점 정보를 불러오지 못했습니다.";
      el("point").textContent = error.message;
      renderWindows(frame);
    }
  }
}

function stopPlayback() {
  clearInterval(playback);
  playback = undefined;
  el("play").textContent = "재생";
}

function togglePlayback() {
  if (playback) {
    stopPlayback();
    return;
  }
  follow = false;
  if (frameIndex >= timelineFrames().length - 1) void selectFrame(0);
  el("play").textContent = "일시정지";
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
  if (polling || busy || !health?.replay_ready) return;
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
        metadata = {...metadata,...run.map};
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
      await setRun(await api(`/api/runs/${state.run_id}`));
    }
    if (follow && frames.length) await selectFrame(frames.length - 1, Boolean(completed && layer === "observed"));
    else if (completed && layer === "observed") await selectFrame(frameIndex, true);
    else if (frameIndex >= 0 && frames[frameIndex]?.id !== shownFrame?.id) await selectFrame(frameIndex);
    updateTimeline();
    if ((state.status === "completed" || state.status === "error") && previousStatus !== state.status) void refreshHistory();
  } catch {
    if (version === commandVersion) notice("계산 상태를 불러오지 못했습니다. 로컬 서버가 실행 중인지 확인하세요.");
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
    const body = operation === "start" ? startBody ?? {...settings(),scenario_id: el("scenario").value,mode:el("mode").value} : undefined;
    const state = await post(`/api/simulation/${operation}`, body);
    const wasViewingArchive = Boolean(archivedRun);
    if (operation === "start" || operation === "reset") {
      archivedRun=undefined;
      el("history-info").hidden = true;
    }
    if (state.run_id !== runId || (wasViewingArchive && !archivedRun)) resetTimeline(state.run_id);
    if (operation === "start" && state.run_id && state.status !== "error") {
      const run = await api(`/api/runs/${state.run_id}`);
      await setRun(run);
      metadata = {...metadata,...run.map};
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
    facility: `배수능력은 시설 자료로 추정한 값입니다. 서울시 셀은 지선 하수관 설계 강우강도 ${num(summary?.sewer_mm_h ?? 78.7)} mm/h까지 배수하고, 빗물펌프장 배수구역에 해당하는 곳은 자치구별 펌프 용량을 배수면적으로 나눈 값으로 제한합니다.` +
      (outside ? ` 서울 밖 셀 ${outside.toLocaleString("ko-KR")}개에는 가정값 ${metadata.default_drain_mm_h} mm/h를 씁니다.` : ""),
    assumed: metadata.drainage_raster_source
      ? (metadata.drainage_fallback_cells
        ? `가정 배수율 지도를 씁니다. 지도에 값이 없는 셀에는 ${metadata.default_drain_mm_h} mm/h를 씁니다.`
        : "가정 배수율 지도를 씁니다.")
      : `모든 셀에 같은 가정 배수율 ${metadata.default_drain_mm_h} mm/h를 씁니다. 실제 시설 자료는 반영하지 않습니다.`,
    mixed: `배수율 입력이 없는 셀에는 가정값 ${metadata.default_drain_mm_h} mm/h를 씁니다.`,
    observed: "지역별 배수율 입력값을 씁니다.",
  }[metadata.drainage_source] ?? "";
  const boundary = metadata.boundary === "open" ? "계산 범위 바깥으로 물이 빠져나갈 수 있습니다." : "계산 범위 바깥으로 물이 빠져나가지 않습니다.";
  el("assumptions").textContent =
    `수심은 모의 결과이며 실측값이 아닙니다. 지형은 FABDEM 30 m 격자이고, 강우는 각 셀에서 가장 가까운 서울시 관측소의 2022년 8월 10분 강우량을 고르게 나눠 넣습니다. ${drain} ${boundary}`;
  const stats = el("drainage-summary");
  stats.replaceChildren();
  if (summary?.cells) {
    const total = Object.values(summary.cells).reduce((a, b) => a + b, 0) || 1;
    for (const [label, value] of [
      ["평균 배수능력", num(summary.mean_mm_h) + " mm/h"],
      ["펌프 용량으로 제한한 셀", percent(summary.cells.pump / total)],
      ["가정값을 쓴 셀", percent(summary.cells.assumed / total)],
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
  el("legend-title").textContent = drainage ? "유효 배수능력 (mm/h)" : "수심 (cm)";
  el("legend-note").textContent = drainage ? "시설 자료 추정값, 회색은 가정값" : "1 mm 미만은 표시하지 않음";
  el("legend-note").hidden = !drainage;
  el("legend-title").title = drainage ? "시설 자료로 추정한 배수능력" : "1 mm 미만은 표시하지 않음";
  el("legend").closest(".depth-key").hidden = layer === "blocks" || layer === "difference";
  el("legend").replaceChildren();
  bins.forEach((bin, i) => {
    const segment = document.createElement("span");
    const swatch = document.createElement("i");
    const next = bins[i + 1];
    segment.className = "legend-bin";
    swatch.style.backgroundColor = `rgb(${bin.rgb.join(",")})`;
    const label = value => drainage ? String(value) : num(value * 100, 1);
    segment.append(swatch, next ? `${label(bin.min)}~${label(next.min)}` : `${label(bin.min)} 이상`);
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
    stream: frames.filter(item => item.mode !== "reference"),
    reference: referenceFrames.length ? referenceFrames : frames.filter(item => item.mode === "reference"),
  };
}

function renderCharts() {
  renderSeries();
  renderLatency();
}

function cursor(svg, x, top, bottom) {
  if (frameIndex >= 0) svgElement(svg, "line", {x1: x(frameIndex), x2: x(frameIndex), y1: top - 4, y2: bottom, stroke: tone.cursor, "stroke-width": 1.2});
}

// Rainfall input (bars) against the simulated maximum depth (lines) for every stored time.
function renderSeries() {
  const target = el("time-series");
  target.replaceChildren();
  const timeline = timelineFrames();
  el("series-note").hidden = timeline.length > 0;
  if (!timeline.length) return;
  const {stream, reference} = seriesByMode();
  const n = timeline.length;
  const index = new Map(timeline.map((item, i) => [item.time, i]));
  // Rain (mm) and depth (m) get their own panels on one time axis instead of two scales in one plot.
  const left = 58, right = 396, rainTop = 6, rainBottom = 52, top = 68, bottom = 150;
  const x = (i) => left + (right - left) * (i + .5) / n;
  const rainMax = Math.max(5, ...timeline.map(item => item.rain_max_mm));
  const depthMax = Math.max(.05, ...[...stream, ...reference].map(item => item.max_depth_m));
  const yRain = (value) => rainBottom - (rainBottom - rainTop) * value / rainMax;
  const yDepth = (value) => bottom - (bottom - top) * value / depthMax;
  const svg = chartFrame(`시간별 최대 10분 강우량 ${num(rainMax)} mm, 물이 가장 깊게 쌓인 곳의 수심 ${num(depthMax, 2)} m`, 172);
  for (const v of [0, rainMax]) {
    svgElement(svg, "line", {x1: left, x2: right, y1: yRain(v), y2: yRain(v), stroke: tone.grid});
    svgElement(svg, "text", {x: left - 6, y: yRain(v) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, `${num(v)} mm`);
  }
  for (const v of [0, depthMax / 2, depthMax]) {
    svgElement(svg, "line", {x1: left, x2: right, y1: yDepth(v), y2: yDepth(v), stroke: tone.grid});
    svgElement(svg, "text", {x: left - 6, y: yDepth(v) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, `${num(v, 2)} m`);
  }
  const width = Math.max(.6, (right - left) / n - .6);
  timeline.forEach((item, i) => {
    const mean = item.rain_interval_mm.reduce((a, b) => a + b, 0) / item.rain_interval_mm.length;
    svgElement(svg, "rect", {x: x(i) - width / 2, y: yRain(item.rain_max_mm), width, height: rainBottom - yRain(item.rain_max_mm), fill: tone.rain});
    svgElement(svg, "rect", {x: x(i) - width / 2, y: yRain(mean), width, height: rainBottom - yRain(mean), fill: tone.rainMean});
  });
  for (const [series, color, dash] of [[reference, tone.reference, "4 3"], [stream, tone.depth, ""]]) {
    const points = series.filter(item => index.has(item.time))
      .map(item => [x(index.get(item.time)), yDepth(item.max_depth_m)].join(",")).join(" ");
    if (points) svgElement(svg, "polyline", {points, fill: "none", stroke: color, "stroke-width": 1.8, "stroke-dasharray": dash});
  }
  cursor(svg, x, rainTop + 4, bottom);
  svgElement(svg, "text", {x: left, y: 168, fill: tone.axis, "font-size": 13}, formatTime(timeline[0].time));
  svgElement(svg, "text", {x: right, y: 168, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, formatTime(timeline.at(-1).time));
  const hit = svgElement(svg, "rect", {x: left, y: rainTop, width: right - left, height: bottom - rainTop, fill: "transparent", class: "series-hit"});
  svgElement(hit, "title", {}, "누르면 그 시각으로 이동");
  hit.addEventListener("click", (event) => {
    const box = svg.getBoundingClientRect();
    const position = (event.clientX - box.left) / box.width * 400;
    const i = Math.min(n - 1, Math.max(0, Math.floor((position - left) / (right - left) * n)));
    stopPlayback();
    follow = i === frames.length - 1;
    void selectFrame(i);
  });
  target.append(svg, chartKey([
    ["최대 10분 강우량", tone.rain], ["관측소 평균", tone.rainMean],
    ["최적화 방식 최대 수심", tone.depth], ...(reference.length ? [["기존 방식 최대 수심", tone.reference]] : []),
  ]));
}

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
  const svg = chartFrame(`10분 입력당 갱신 시간, 최대 ${num(maxSeconds, 2)}초`, 106);
  const share = stream.filter(item => index.has(item.time) && item.mode === "optimized" && item.active_block_ratio != null);
  if (share.length) {
    const xs = share.map(item => x(index.get(item.time)));
    const points = share.map((item, i) => [xs[i], bottom - (bottom - top) * item.active_block_ratio].join(","));
    svgElement(svg, "polygon", {points: [`${xs[0]},${bottom}`, ...points, `${xs.at(-1)},${bottom}`].join(" "), fill: tone.active, "fill-opacity": .35});
    svgElement(svg, "text", {x: right + 4, y: top + 4, fill: tone.axis, "font-size": 13}, "100%");
  }
  for (const v of [0, maxSeconds / 2, maxSeconds]) {
    svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
    svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, `${num(v, 2)}초`);
  }
  for (const [series, color, dash] of [[reference, tone.reference, "4 3"], [stream, tone.depth, ""]]) {
    const points = series.filter(item => index.has(item.time))
      .map(item => [x(index.get(item.time)), y(item.update_latency_seconds)].join(",")).join(" ");
    if (points) svgElement(svg, "polyline", {points, fill: "none", stroke: color, "stroke-width": 1.6, "stroke-dasharray": dash});
  }
  cursor(svg, x, top, bottom);
  svgElement(svg, "text", {x: left, y: 100, fill: tone.axis, "font-size": 13}, "10분 강우 1개를 처리하는 데 걸린 시간");
  target.append(svg, chartKey([
    ["최적화 방식", tone.depth], ["기존 방식", tone.reference], ...(share.length ? [["계산한 영역 비율", tone.active]] : []),
  ]));
}

async function initMap() {
  metadata = await api("/api/map");
  stations = new globalThis.Map(metadata.gauges.map(gauge => [gauge.id, gauge]));
  renderMapMetadata();
  updateDomain(metadata.bounds);
  if (!health.map_ready) throw new Error("지도 파일이 없습니다. 설치와 실행 안내의 데이터 준비 단계를 확인하세요.");
  const {Map, Marker, NavigationControl, ScaleControl, AttributionControl} = await import("/assets/vendor/maplibre-gl.mjs");
  const [west, south, east, north] = metadata.bounds;
  const bounds = [[west, south], [east, north]];
  const tileTemplate = `${window.location.origin}/api/terrain/{z}/{x}/{y}.png`;
  const rasterBounds = [126.7,37.4,127.2,37.72];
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
        coverage: {type:"geojson",data:{type:"FeatureCollection",features:coverage}},
        draft: {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        gauges: {type:"geojson",data:{type:"FeatureCollection",features:[]},attribution:"서울시 OA-1168 강우량"},
        analysis: {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        "analysis-outline": {type:"geojson",data:{type:"FeatureCollection",features:[]},lineMetrics:true},
        selection: {type:"geojson",data:{type:"FeatureCollection",features:[]}},
        regions: {type:"geojson",data:regionBoundaries ?? {type:"FeatureCollection",features:[]},promoteId:"code",
                  attribution:"통계청 SGIS 행정동 경계 2022-07-01 (공공누리 1유형), vuski/admdongkor (CC BY 4.0)"},
        pumps: {type:"geojson",data:"/api/map/pumps",attribution:"서울시 OA-21179 빗물펌프장"},
        city: {type:"geojson",data:"/api/map/seoul", attribution:"통계청 SGIS 시도 경계 (2025)"},
        domain: {type: "geojson", data: {
          type: "Feature", properties: {},
          geometry: {type: "Polygon", coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]]]},
        }},
      },
      layers: [
        {id: "background", type: "background", paint: {"background-color": tone.background}},
        {id: "streets", type: "raster", source: "osm", layout: {visibility: "none"}, paint: {"raster-opacity": .82, "raster-saturation": -.55}},
        {id: "relief", type: "hillshade", source: "dem", paint: {"hillshade-shadow-color": tone.hillShadow, "hillshade-highlight-color": tone.hillHighlight, "hillshade-exaggeration": .12}},
        {id:"coverage-outline",type:"line",source:"coverage",layout:{visibility:"none"},paint:{"line-color":tone.coverage,"line-width":1.5,"line-dasharray":[5,3]}},
        {id: "domain-outline", type: "line", source: "domain", paint: {"line-color": tone.domain, "line-width": 2, "line-dasharray": [3, 2]}},
        {id:"city-outline",type:"line",source:"city",paint:{"line-color":tone.city,"line-width":1.5}},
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
          paint: {"line-color": tone.region, "line-width": .6, "line-opacity": .45}},
        {id: "region-line", type: "line", source: "regions", filter: ["==", ["get", "level"], "district"],
          paint: {"line-color": tone.region, "line-width": ["interpolate", ["linear"], ["zoom"], 9, .7, 13, 1.6], "line-opacity": .75}},
        {id: "selection-fill", type: "fill", source: "selection", paint: {"fill-color": tone.select, "fill-opacity": .08}},
        {id: "selection-line", type: "line", source: "selection", paint: {"line-color": tone.select, "line-width": 2.5}},
        // Areas the AI points at carry the same rainbow as the AI input, unlike the user's own orange selection.
        {id: "analysis-fill", type: "fill", source: "analysis", paint: {"fill-color": tone.analysis, "fill-opacity": .12}},
        {id: "analysis-line", type: "line", source: "analysis-outline", layout: {"line-join": "round"}, paint: {"line-width": 3,
          "line-gradient": ["interpolate", ["linear"], ["line-progress"], 0, "#4C7DF0", .2, "#8F6BD8", .4, "#D9647C", .6, "#E8A23A", .8, "#3FA56B", 1, "#4C7DF0"]}},
        {id: "gauges", type: "circle", source: "gauges", paint: {
          "circle-radius": ["case", ["<", ["get", "mm"], 0], 4,
            ["interpolate", ["linear"], ["get", "mm"], 0, 4, 5, 7, 15, 11, 30, 16]],
          "circle-color": ["case", ["<", ["get", "mm"], 0], "#ffffff",
            ["interpolate", ["linear"], ["get", "mm"], 0, "#e8f3f7", 5, "#7cc4d8", 15, tone.rainMean, 30, "#0b4f6c"]],
          "circle-opacity": .9, "circle-stroke-color": "#0b4f6c", "circle-stroke-width": 1.2,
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
  map.addControl(new NavigationControl({visualizePitch: true}), "top-right");
  map.addControl(new ScaleControl({unit: "metric"}), "bottom-right");
  map.addControl(new AttributionControl({compact: true}), "bottom-right");
  map.on("error", (event) => {
    if (event.sourceId === "osm") {
      mapMessage("도로 지도를 불러오지 못했습니다. 지형과 수심은 계속 볼 수 있습니다.");
    } else if (event.sourceId === "dem") {
      mapMessage("지형을 불러오지 못했습니다. 로컬 서버 상태를 확인하세요.");
    } else {
      console.error(event.error);
    }
  });
  map.on("load", () => {
    mapReady = true;
    showHighlight(map);
    applyMapStyleState(map);
    for (const view of [map, referenceMap]) view.getContainer().querySelector(".maplibregl-ctrl-attrib")?.classList.remove("maplibregl-compact-show");
    el("map-loading").hidden = true;
    updateDomain(mapBounds, true);
    map.jumpTo({pitch: 0});
    for (const id of ["fit", "seoul", "pitch", "streets", "gauges", "select-analysis-area"]) el(id).disabled = false;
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
  el("fit").addEventListener("click", () => fitRegion(mapBounds));
  el("pitch").addEventListener("click", () => {
    const enabled = el("pitch").getAttribute("aria-pressed") !== "true";
    el("pitch").setAttribute("aria-pressed", enabled);
    for (const view of readyMaps()) view.setTerrain(enabled ? {source: "dem", exaggeration: 1} : null);
    map.jumpTo({pitch: enabled ? 42 : 0});
  });
  el("streets").addEventListener("click", () => {
    const enabled = el("streets").getAttribute("aria-pressed") !== "true";
    el("streets").setAttribute("aria-pressed", enabled);
    for (const view of readyMaps()) view.setLayoutProperty("streets", "visibility", enabled ? "visible" : "none");
    if (!enabled) mapMessage("");
  });
  map.on("moveend", saveUiState);
  map.on("click", (event) => {
    if (selecting) {
      if (!firstCorner) {
        firstCorner = event.lngLat;
        el("selection-hint").textContent = "대각선 반대쪽 모서리를 누르세요";
      } else if (selectionPurpose === "analysis") {
        const bounds = [Math.min(firstCorner.lng,event.lngLat.lng),Math.min(firstCorner.lat,event.lngLat.lat),
                        Math.max(firstCorner.lng,event.lngLat.lng),Math.max(firstCorner.lat,event.lngLat.lat)];
        setAreaSelection(false, true);
        selectRegion({level: "bbox", code: "", bounds, label: "선택 영역"});
        el("select-analysis-area").focus();
      } else {
        selectedBounds = [Math.min(firstCorner.lng,event.lngLat.lng),Math.min(firstCorner.lat,event.lngLat.lat),
                          Math.max(firstCorner.lng,event.lngLat.lng),Math.max(firstCorner.lat,event.lngLat.lat)];
        el("area").value = "custom";
        el("area").querySelector('[value="custom"]').textContent = "직접 지정한 범위";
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
    el("agent-availability").textContent = "AI 분석을 쓰려면 서버의 .env에 UPSTAGE_API_KEY를 넣고 서버를 다시 시작하세요. 다른 기능은 그대로 쓸 수 있습니다.";
    renderState({status: health.replay_ready ? "ready" : "error", error: health.error});
    if (health.regions_ready) {
      [regionCatalog, regionBoundaries] = await Promise.all([api("/api/regions"), api("/api/regions/boundaries")]).catch(() => []);
      if (regionCatalog) el("region-source").textContent = `행정구역은 ${regionCatalog.source.name}입니다. 셀 중심이 속한 행정동에 격자를 배정하며, 서울 밖 750 m 완충 영역은 어느 구에도 넣지 않습니다. 출처 ${regionCatalog.source.license}.`;
    }
    if (!regionBoundaries) el("region-status").textContent = "행정구역 경계 파일이 없어 행정구역 통계를 볼 수 없습니다. 데이터 준비 명령(python -m antiflood.prepare)을 확인하세요.";
    restoreUiState();
    await initMap();
    await previewRegion(false);
    const runs = await refreshHistory();
    if (health.replay_ready) {
      await poll();
      // A first visit opens a finished Seoul-wide comparison, preferring the rainfall period offered in the 실행 tab.
      const complete = runs.filter(run => run.reference_id && run.mode === "optimized" && run.status === "completed" &&
        run.map.drainage_source === "facility" && run.frame_count === run.scenario.interval_count &&
        presetKey(run.map.bounds) === "seoul");
      const demo = complete.find(run => catalog.some(item => item.id === run.scenario.id)) ?? complete[0];
      const remembered = runs.find(run => run.id === savedUi.runId);
      if (!replayState.run_id && (remembered || demo)) {
        chooseHistory((remembered || demo).id);
        await openHistory(false, remembered ? savedUi.frameId : undefined);
        if (remembered && savedUi.center && mapReady) map.jumpTo({center: savedUi.center, zoom: savedUi.zoom});
      }
      window.setInterval(poll, 700);
    }
    void pollStream();
    window.setInterval(pollStream, 2000);
    openPanel(savedUi.mode && modeInfo[savedUi.mode] ? savedUi.mode : "simulation", false);
  } catch (error) {
    el("map-loading").hidden = true;
    mapMessage(health ? error.message : "로컬 서버에 연결할 수 없습니다. 서버를 실행한 뒤 페이지를 새로고침하세요.");
    renderState({status: "error", error: health?.error});
  }
}

el("primary").addEventListener("click", () => command(el("primary").dataset.operation));
el("reset").addEventListener("click", () => command("reset"));
el("drainage").addEventListener("change", () => {
  el("drain-label").textContent = drainageLabels[el("drainage").value];
});
el("mode").addEventListener("change", () => renderState(replayState));
for (const id of ["drain", "drainage", "threads", "boundary"]) {
  el(id).addEventListener("change", () => { void previewRegion(false); });
}
el("timeline").addEventListener("input", (event) => {
  const index = Number(event.target.value);
  stopPlayback();
  follow = index === frames.length - 1;
  void selectFrame(index);
});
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
const agentExamples = [
  "비가 그친 뒤에도 침수가 오래 남은 행정동 5곳을 찾아 수심 변화와 배수능력을 보여줘.",
  "누적 강우가 많았는데 침수 비율이 낮았던 구와 그 반대인 구를 비교해줘.",
  "최적화 방식이 기존 방식보다 크게 빨라지지 않은 10분 구간을 찾아줘.",
];
const shownRunId = () => archivedRun?.id ?? currentRun?.id ?? runId;
const resultStatus = {
  no_matches: "조건을 만족한 결과가 없습니다. 조건은 완화하지 않았습니다.",
  insufficient_data: "필요한 저장 자료가 없어 분석을 끝내지 못했습니다.",
  unsupported: "저장된 결과로는 답할 수 없는 질문입니다.",
  invalid_plan: "질문을 분석으로 옮기지 못했습니다. 지표나 지역을 더 구체적으로 적어 주세요.",
};
// What the user sees while Solar and Python work: the kind of work, never the internal stage names.
function workingLabel(step) {
  if (!step) return "질문을 읽는 중";
  if (step.stage === "solar") return step.label.includes("해석") ? "결과를 해석하는 중" : "질문을 분석으로 옮기는 중";
  if (step.stage === "analysis") return "저장된 결과를 계산하는 중";
  return "확인하는 중";
}

function formatValue(value, unit) {
  if (value == null || Number.isNaN(value)) return "값 없음";
  if (unit === "ratio") return pct(value);
  if (unit === "%") return num(value, 1) + "%";
  if (unit === "%p") return (value > 0 ? "+" : "") + num(value, 1) + "%p";
  if (unit === "m") return metres(value);
  if (unit === "m2") return area(value);
  if (unit === "x") return num(value, 2) + "배";
  if (unit === "count") return num(value, 0);
  if (unit === "h") return num(value, 1) + "시간";
  if (unit === "s") return num(value, value < 10 ? 2 : 1) + "초";
  return num(value, 3) + (unit ? " " + unit : "");
}

// One line under the input says what the question will be asked about.
function renderAgentContext() {
  const run = archivedRun ?? currentRun;
  const parts = run ? [areaName(run.map.bounds), shownFrame && formatTime(shownFrame.time),
    regionSelection?.label, selectedPoint && "선택한 지점"].filter(Boolean) : [];
  el("agent-context").textContent = parts.length ? "기준: " + parts.join(", ") : "결과를 열면 그 결과를 기준으로 답합니다";
  el("agent-context").title = parts.length ? "질문을 보내면 이 기준이 고정됩니다" : "";
}

// Draws a brief rainbow ring over an element the AI just changed, so the user can see what it touched.
function aiTouch(target) {
  if (!target || target.hidden) return;
  const box = target.getBoundingClientRect();
  if (!box.width || !box.height) return;
  const ring = document.createElement("div");
  const wide = target.classList.contains("map-area");
  ring.className = "ai-ring" + (wide ? " wide" : "");
  const pad = wide ? 0 : 3;
  Object.assign(ring.style, {left: box.left - pad + "px", top: box.top - pad + "px",
    width: box.width + pad * 2 + "px", height: box.height + pad * 2 + "px"});
  document.body.append(ring);
  ring.addEventListener("animationend", (event) => { if (event.animationName === "ai-ring") ring.remove(); });
  setTimeout(() => ring.remove(), 4000);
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
  el("toggle-report").textContent = open ? "지도 옆에 보기" : "넓게 보기";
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
    completed: state.saved ? `저장된 분석, ${formatTime(state.saved.created_at)}` +
      (state.saved.run_available ? "" : ". 원본 결과가 없어 지도에는 표시할 수 없습니다.") : resultStatus[state.result?.status] ?? "",
    failed: state.error, cancelled: "분석을 중단했습니다.",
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
    el("apply-view").textContent = state.visualization?.run_id === shownRunId() ? "지도에서 보기" : "분석한 결과 열고 보기";
    el("save-analysis").hidden = state.status !== "completed" || Boolean(state.saved);
    if (previous === "running") {
      el("save-analysis").disabled = false;
      el("save-analysis").textContent = "저장";
      placeResult(activeMode === "analysis" && state.result?.view === "report");
      requestAnimationFrame(() => aiTouch(el("answer")));
    }
  }
  const proposal = state.proposal;
  el("agent-proposal").hidden = !proposal || running;
  if (proposal) {
    const changed = Object.entries(proposal.changed).map(([key, [from, to]]) => `${key} ${from}에서 ${to}로`).join(", ");
    el("proposal-text").textContent = `${proposal.purpose}
바꿀 조건: ${changed}. 지역, 강우 기간, CPU 스레드 ${proposal.settings.threads}개는 그대로 둡니다.
` +
      `격자 ${proposal.cells.toLocaleString("ko-KR")}개, 10분 구간 ${proposal.intervals}개를 새로 계산합니다.`;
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
      // Only the highlight is applied on its own; moving the camera or the time waits for "지도에서 보기".
      if (state.visualization?.run_id === shownRunId()) await applyVisualization(state.visualization, false);
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 700));
  }
}

async function applyVisualization(visualization, move = true) {
  const mapArea = document.querySelector(".map-area");
  if (!move) {
    const marked = visualization.actions.find(action => action.type === "highlight");
    if (marked) {
      setHighlight(marked.features);
      aiTouch(mapArea);
    }
    return;
  }
  if (visualization.run_id !== shownRunId()) {
    if (!historyRuns.some(run => run.id === visualization.run_id)) await refreshHistory();
    chooseHistory(visualization.run_id);
    await openHistory(false);
    if (visualization.run_id !== shownRunId()) return;
  }
  const touched = new Set([mapArea]);
  for (const action of visualization.actions) {
    if (action.type === "set_view") setCompare(action.view === "compare");
    else if (action.type === "set_layer") {
      const option = document.querySelector(`[data-layer="${action.layer}"]`);
      if (option && option.getAttribute("aria-pressed") !== "true") {
        option.click();
        touched.add(document.querySelector(".map-tools summary"));
      }
    }
    else if (action.type === "highlight") setHighlight(action.features);
    else if (action.type === "fit_bounds" && mapReady) {
      const [w, s, e, n] = action.bounds;
      map.fitBounds([[w, s], [e, n]], {padding: fitPadding(60), maxZoom: 15, duration: 600});
    }
  }
  const target = visualization.actions.find(action => action.type === "select_frame");
  const index = target ? frames.findIndex(frame => frame.id === target.frame_id) : -1;
  if (index >= 0) {
    stopPlayback();
    follow = index === frames.length - 1;
    if (index !== frameIndex) touched.add(document.querySelector(".time-readout"));
    await selectFrame(index);
  }
  touched.forEach(aiTouch);
}

const eventNames = {extreme: "극한", localized: "국지", widespread_long: "광역 장시간", weak: "약한 비", dry: "무강우"};
const fixedConditionNames = {
  event: (value) => `강우 사건 ${eventNames[value] ?? value}`,
  threads: (value) => `CPU 스레드 ${value}개`,
  block_cells: (value) => `블록 ${value}×${value} 격자`,
  drainage_scale: (value) => `배수 보정계수 ${value}`,
  queue: (value) => `대기열 크기 ${value}`,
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
  selectRegion({level: row.level, code: row.code, label: row.label.replace(/^\d+\.\s*/, "")}, true);
  requestAnimationFrame(() => aiTouch(document.querySelector(".map-area")));
}

// "08-08 18:40 KST" from the server, shown as the time player writes times.
const kstText = (value) => String(value).replace(/(\d{2})-(\d{2}) (\d{2}:\d{2}) KST/g, (_, m, d, t) => `${+m}월 ${+d}일 ${t}`);

function cellText(row, column) {
  const value = row[column.key];
  if (column.unit == null) return value == null ? "" : kstText(value);
  return formatValue(value, column.unit) + (column.censored_key && row[column.censored_key] ? " 이상" : "");
}

function renderAgentResult(result, resultRun, state) {
  const table = el("agent-table");
  table.replaceChildren();
  el("agent-gaps").replaceChildren(...(result?.coverage ?? []).filter(item => !item.done).map(item => {
    const li = document.createElement("li");
    li.textContent = `${item.text}: ${item.reason ?? "계산하지 못했습니다."}`;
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
        button.title = "지도에서 이 지역 보기";
        button.addEventListener("click", () => showResultRegion(row));
        cell.append(button);
      } else if (column.key === "time" && row.frame_id && resultRun === shownRunId()) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "link-button";
        button.textContent = text;
        button.title = "이 시각으로 이동";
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
    note.textContent = `${result.table.total_rows}곳 중 ${result.table.shown_rows}곳`;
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
  const conditions = (result.conditions ?? []).filter(text => !text.startsWith("고정 조건:"));
  const analysedRun = historyRuns.find(run => run.id === (state?.run_id ?? state?.saved?.run_id));
  const runLabel = analysedRun ? runTitle(analysedRun) : state?.run_label?.replace(/ \([0-9a-f]{6}\)$/, "");
  const entries = [
    ["결과", result.experiment ? `실험 기록: ${result.experiment.title}` : runLabel],
    ["범위", result.scope?.region], ["시각", result.scope?.time], ["조건", conditions.join(", ")], ["고정", fixed],
    ...(result.metrics ?? []).map(metric => [metric.label, metric.description]),
    ...(result.notes ?? []).map(text => ["보정", text]),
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
      label.textContent = row.label;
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
    const figure = chartFigure(groups.length > 1 ? `${groupTitle(members)} 변화` : chart.title);
    const values = members.flatMap(series => series.values).filter(value => value != null);
    const maximum = Math.max(...values, 1e-9);
    const y = (value) => bottom - (bottom - top) * value / maximum;
    const svg = chartFrame(`${members.map(series => series.label).join(", ")} 시간 변화, 최대 ${formatValue(maximum, unit)}`, 126);
    for (const v of [0, maximum / 2, maximum]) {
      svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
      svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, axisValue(v, unit));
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
      keys.push([series.label, color]);
    }
    for (const mark of marks) svgElement(svg, "line", {x1: x(mark), x2: x(mark), y1: top, y2: bottom, stroke: tone.axis, "stroke-dasharray": "2 3"});
    if (marks.size && chart.mark_label) {
      svgElement(svg, "text", {x: x(Math.min(...marks)) - 4, y: top + 8, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, chart.mark_label);
    }
    const current = sameRun ? chart.frame_ids.indexOf(shownFrame?.id) : -1;
    if (current >= 0) svgElement(svg, "line", {x1: x(current), x2: x(current), y1: top - 4, y2: bottom, stroke: tone.cursor});
    svgElement(svg, "text", {x: left, y: 122, fill: tone.axis, "font-size": 13}, formatTime(chart.times[0]));
    svgElement(svg, "text", {x: right, y: 122, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, formatTime(chart.times.at(-1)));
    if (sameRun) {
      const hit = svgElement(svg, "rect", {x: left, y: top - 4, width: right - left, height: bottom - top + 4, fill: "transparent", class: "series-hit"});
      svgElement(hit, "title", {}, "누르면 지도를 그 시각으로 옮깁니다");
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
    const figure = chartFigure(`${chart.x.label}별 ${groupTitle(members)}`);
    const left = 58, right = 384, top = 10, bottom = 92;
    const values = members.flatMap(series => series.values).filter(value => value != null);
    const low = Math.min(0, ...values), high = Math.max(...values, 1e-9);
    const x = (i) => labels.length < 2 ? (left + right) / 2 : left + (right - left) * i / (labels.length - 1);
    const y = (value) => bottom - (bottom - top) * (value - low) / (high - low || 1);
    const svg = chartFrame(`${chart.x.label}별 ${members.map(series => series.label).join(", ")}`, 116);
    for (const v of [low, (low + high) / 2, high]) {
      svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
      svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, axisValue(v, unit));
    }
    labels.forEach((label, i) => svgElement(svg, "text", {x: x(i), y: 110, fill: tone.axis, "font-size": 13, "text-anchor": "middle"}, String(label)));
    const keys = [];
    for (const series of members) {
      const color = colors[colorIndex++ % colors.length];
      const points = series.values.map((v, i) => v == null ? null : [x(i), y(v)]);
      brokenLine(svg, points, {stroke: color, "stroke-width": 1.8});
      for (const point of points) if (point) svgElement(svg, "circle", {cx: point[0], cy: point[1], r: 3, fill: color});
      keys.push([series.label, color]);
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
  const svg = chartFrame(`${chart.x.label}와 ${chart.y.label}의 산점도, ${points.length}곳`, 176);
  svgElement(svg, "line", {x1: left, x2: right, y1: bottom, y2: bottom, stroke: tone.grid});
  svgElement(svg, "line", {x1: left, x2: left, y1: top, y2: bottom, stroke: tone.grid});
  svgElement(svg, "text", {x: left, y: 170, fill: tone.axis, "font-size": 13}, axisValue(x0, chart.x.unit));
  svgElement(svg, "text", {x: right, y: 170, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, axisValue(x1, chart.x.unit));
  svgElement(svg, "text", {x: left - 4, y: bottom, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, axisValue(y0, chart.y.unit));
  svgElement(svg, "text", {x: left - 4, y: top + 10, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, axisValue(y1, chart.y.unit));
  const groupNames = [...new Set(points.map(p => p.group).filter(Boolean))];
  const colors = [tone.select, tone.depth, tone.extra, tone.active];
  for (const point of [...points].sort((a, b) => Boolean(a.group) - Boolean(b.group))) {
    const color = point.group ? colors[groupNames.indexOf(point.group) % colors.length] : tone.reference;
    const dot = svgElement(svg, "circle", {cx: x(point.x), cy: y(point.y), r: point.group ? 4.5 : 3, fill: color, "fill-opacity": point.group ? 1 : .55});
    const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
    title.textContent = `${point.label}: ${chart.x.label} ${formatValue(point.x, chart.x.unit)}, ${chart.y.label} ${formatValue(point.y, chart.y.unit)}`;
    dot.append(title);
    if (point.level && regionFeature(point.code)) {
      dot.style.cursor = "pointer";
      dot.addEventListener("click", () => showResultRegion(point));
    }
  }
  target.append(svg, chartKey([[`가로 ${chart.x.label}, 세로 ${chart.y.label}`, tone.reference],
    ...groupNames.map((name, i) => [name === "조건 충족" ? "표의 지역" : name, colors[i % colors.length]])]));
}

el("agent-examples").replaceChildren(...agentExamples.map(text => {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.addEventListener("click", () => {
    el("question").value = text;
    el("agent-form").requestSubmit();
  });
  return button;
}));
el("agent-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const goal = el("question").value.trim();
  if (!goal || el("ask").disabled) return;
  el("ask").disabled = true;
  el("agent-status").textContent = "질문을 읽는 중";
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
    el("area").querySelector('[value="custom"]').textContent = "지도에서 직접 지정";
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
el("seoul").addEventListener("click", () => map && fitRegion(presets.seoul));
el("live").addEventListener("click", async () => {
  historyVersion += 1;
  commandVersion += 1;
  archivedRun=undefined;
  el("history-info").hidden = true;
  resetTimeline(undefined);
  el("frame-label").focus();
  await poll();
  if (!replayState.run_id) await previewRegion(false);
});
async function reuseRun(id) {
  const run = historyRuns.find(item => item.id === id);
  if (!run || ["running", "paused"].includes(replayState.status)) return;
  openPanel("simulation");
  const config = run.settings || {bounds:run.map.bounds,drain_mm_h:run.map.default_drain_mm_h,threads:run.threads_requested,boundary:run.map.boundary};
  selectedBounds=config.bounds;
  el("drain").value=config.drain_mm_h;
  el("threads").value=config.threads;
  el("boundary").value=config.boundary;
  el("drainage").value=config.drainage ?? (run.map.drainage_source === "facility" ? "facility" : "uniform");
  el("drainage").dispatchEvent(new Event("change"));
  el("mode").value=run.reference_id ? "compare" : (run.mode === "reference" ? "reference" : "optimized");
  el("area").value=presetKey(selectedBounds) ?? "custom";
  el("area").querySelector('[value="custom"]').textContent = el("area").value === "custom" ? "직접 지정한 범위" : "지도에서 직접 지정";
  await previewRegion(false);
  el("scenario").value=run.scenario.id;
}
el("play").addEventListener("click", togglePlayback);
for (const button of document.querySelectorAll("[data-layer]")) {
  button.addEventListener("click", () => {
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
  // Two maps side by side belong to the comparison task; every other task uses the single map.
  setCompare(mode === "comparison" && splitWanted && hasReference());
  if (mode === "explore") scheduleRegionStats(0);
  if (mode === "results") { void refreshHistory().catch(() => {}); void refreshRecords(); }
  if (id === "model-info") {
    el("model-info").open = true;
    el("model-info").scrollIntoView({block: "start"});
  }
  if (focus) document.querySelector(`[data-mode="${mode}"]`).focus();
  saveUiState();
}
function setCompare(enabled) {
  if (enabled === compareView) return;
  compareView = enabled;
  el("map-pair").classList.toggle("single", !enabled);
  resizeMaps();
  if (mapReady) {
    fitRegion(mapBounds);
    void selectFrame(frameIndex, true);
  }
}
el("split").addEventListener("change", () => {
  splitWanted = el("split").checked;
  setCompare(splitWanted && hasReference());
});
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

// Panel width: drag the separator or use the arrow keys on it.
function setPanelWidth(width) {
  const value = Math.round(Math.min(640, Math.max(340, width)));
  document.documentElement.style.setProperty("--panel-width", value + "px");
  el("panel-resizer").setAttribute("aria-valuenow", String(value));
  resizeMaps();
  return value;
}
el("panel-resizer").addEventListener("pointerdown", (event) => {
  const resizer = el("panel-resizer");
  resizer.setPointerCapture(event.pointerId);
  const move = (moveEvent) => setPanelWidth(window.innerWidth - moveEvent.clientX);
  const stop = () => {
    resizer.removeEventListener("pointermove", move);
    resizer.removeEventListener("pointerup", stop);
    saveUiState();
  };
  resizer.addEventListener("pointermove", move);
  resizer.addEventListener("pointerup", stop);
});
el("panel-resizer").addEventListener("keydown", (event) => {
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
  event.preventDefault();
  const current = el("workspace-panel").getBoundingClientRect().width;
  setPanelWidth(current + (event.key === "ArrowLeft" ? 24 : -24));
  saveUiState();
});

document.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    if (selecting) {
      const analysisArea = selectionPurpose === "analysis";
      setAreaSelection(false);
      openPanel(analysisArea ? "explore-panel" : "setup-panel", false);
      return;
    }
    document.querySelectorAll(".map-tools[open], .export-menu[open]").forEach(menu => { menu.open = false; });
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
  document.querySelectorAll(".map-tools[open], .export-menu[open]").forEach(menu => {
    if (!menu.contains(event.target)) menu.open = false;
  });
});
el("analysis-kind").addEventListener("change", () => {
  const performance = el("analysis-kind").value === "performance";
  el("rain-analysis").hidden = performance;
  el("performance-analysis").hidden = !performance;
});
el("retry-region").addEventListener("click", () => previewRegion(false));

// Timeline controls.
el("first").addEventListener("click", () => stepFrame(0));
el("previous").addEventListener("click", () => stepFrame(frameIndex - 1));
el("next").addEventListener("click", () => stepFrame(frameIndex + 1));
el("frame-select").addEventListener("change", () => stepFrame(Number(el("frame-select").value)));
el("speed").addEventListener("change", () => {
  if (playback) { stopPlayback(); togglePlayback(); }
});

function renderRunChip() {
  const run = archivedRun ?? currentRun;
  el("run-chip").textContent = run ? [runKind(run), periodLabel(run.scenario)].filter(Boolean).join(", ") : "열린 결과 없음";
  el("run-chip").title = run ? `실행 ID ${run.id}` : "";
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
  target.replaceChildren(make(`${districtName} 통계`, {level: "district", code: districtCode, label: districtName}),
    make(`${name} 통계`, {level: "dong", code, label: `${districtName} ${name}`}));
}

const pct = (value, digits = 1) => value == null ? "자료 없음" : num(value * 100, digits) + "%";
const metres = (value) => value == null ? "자료 없음" : value < 1 ? num(value * 100, 1) + " cm" : num(value, 2) + " m";
const area = (value) => value == null ? "자료 없음" : value >= 1e6 ? num(value / 1e6, 2) + " km²" : num(value, 0) + " m²";
const regionName = (row, level) => level === "dong" && row.district_name ? `${row.district_name} ${row.name}` : row.name;
const sortFormats = {
  flooded_share: (row) => pct(row.flooded_share), flooded_area_m2: (row) => area(row.flooded_area_m2),
  max_depth_m: (row) => metres(row.max_depth_m), mean_depth_m: (row) => metres(row.mean_depth_m),
  rain_mm: (row) => row.rain_mm == null ? "자료 없음" : num(row.rain_mm) + " mm",
  drainage_mean_mm_h: (row) => row.drainage_mean_mm_h == null ? "자료 없음" : num(row.drainage_mean_mm_h) + " mm/h",
  code: (row) => pct(row.flooded_share),
};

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
    el("region-status").textContent = run ? "계산된 시각이 생기면 통계를 표시합니다." : "결과를 열면 행정구역 통계를 표시합니다.";
    return;
  }
  const key = [run, frame, regionLevel, regionThreshold].join("/");
  if (key === regionKey) return;
  regionKey = key;
  regionRequest?.abort();
  const controller = regionRequest = new AbortController();
  el("region-list").classList.add("is-loading");
  el("region-status").textContent = "집계하는 중";
  try {
    const query = new URLSearchParams({level: regionLevel, frame, threshold: regionThreshold});
    const data = await api(`/api/runs/${run}/region-stats?${query}`, {signal: controller.signal});
    if (controller !== regionRequest) return;
    regionTable = data;
    el("region-status").textContent = [
      data.partial_run ? "일부 지역만 모의한 결과라 계산 범위 안 격자만 집계합니다." : "",
      frame === "event_maximum" ? "전체 기간 최대는 한 번이라도 침수 기준을 넘은 면적입니다." : ""].filter(Boolean).join(" ");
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
  el("region-list-title").textContent = regionLevel === "district" ? "자치구" : parentName ? `${parentName} 행정동` : "행정동";
  if (covered) {
    const count = document.createElement("small");
    count.textContent = String(covered);
    count.title = `계산 범위에 포함된 ${regionLevel === "district" ? "자치구" : "행정동"} 수`;
    el("region-list-title").append(count);
  }
  el("region-up").hidden = !(regionLevel === "dong" && regionParent);
  el("region-search").hidden = regionLevel !== "dong";
  const shown = rows.filter(row => (regionLevel !== "dong" || !regionParent || row.district_code === regionParent) &&
    (!search || (row.district_name + row.name).includes(search) || row.code.startsWith(search)));
  shown.sort((a, b) => sort === "code" ? a.code.localeCompare(b.code) :
    (b[sort] ?? -Infinity) - (a[sort] ?? -Infinity) || a.code.localeCompare(b.code));
  const maximum = Math.max(1e-9, ...shown.map(row => row.flooded_share ?? 0));
  if (!shown.length) {
    const item = document.createElement("li");
    item.className = "chart-note";
    item.textContent = rows.length ? "검색어와 맞는 행정동이 없습니다." : "";
    list.replaceChildren(item);
    return;
  }
  list.replaceChildren(...shown.map((row, i) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(regionSelection?.code === row.code));
    const rank = document.createElement("span");
    rank.className = "rank";
    rank.textContent = sort === "code" ? "" : String(i + 1);
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = row.name;
    const detail = [regionLevel === "dong" && !regionParent ? row.district_name : null,
      row.cells === 0 ? "계산 범위 밖" : row.coverage != null && row.coverage < .98 ? `면적 ${pct(row.coverage, 0)}만 계산` : null].filter(Boolean);
    if (detail.length) {
      const small = document.createElement("small");
      small.textContent = detail.join(", ");
      name.append(small);
    }
    const bar = document.createElement("span");
    bar.className = "bar";
    bar.title = "침수 면적 비율 " + pct(row.flooded_share);
    const fill = document.createElement("i");
    fill.style.width = `${100 * (row.flooded_share ?? 0) / maximum}%`;
    bar.append(fill);
    const value = document.createElement("span");
    value.className = "value" + (row.cells ? "" : " none");
    value.textContent = row.cells ? sortFormats[sort](row) : "없음";
    button.append(rank, name, bar, value);
    button.setAttribute("aria-label", `${regionName(row, regionLevel)}, 침수 면적 비율 ${pct(row.flooded_share)}, 최대 수심 ${metres(row.max_depth_m)}`);
    button.addEventListener("click", () => selectRegion({level: regionLevel, code: row.code, label: regionName(row, regionLevel)}, true));
    item.append(button);
    return item;
  }));
}

function fitPadding(base) {
  const frame = map.getContainer().getBoundingClientRect();
  const padding = {top: base, right: base, bottom: base, left: base};
  const legend = document.querySelector(".legend");
  const box = legend && !legend.hidden ? legend.getBoundingClientRect() : null;
  if (box?.height && box.right > frame.left && box.left < frame.right && box.top < frame.bottom) {
    padding.bottom = Math.max(base, Math.min(frame.bottom - box.top + 16, frame.height * 0.6));
  }
  return padding;
}

function selectRegion(selection, fit = false) {
  regionSelection = selection;
  for (const view of readyMaps()) view.getSource("selection")?.setData(selectionFeature() ?? emptyHighlight);
  if (selection && fit && mapReady) {
    const bounds = selection.bounds ?? (regionFeature(selection.code) && geometryBounds(regionFeature(selection.code).geometry));
    if (bounds) map.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], {padding: fitPadding(60), maxZoom: 14, duration: 500});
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
  el("region-name").title = selection.code ? `행정구역 코드 ${selection.code}` : "";
  const stats = target.stats ?? {};
  const grid = el("region-stats");
  grid.replaceChildren();
  const row = stats.row;
  if (!row) {
    el("region-coverage").textContent = stats.error ?? (shownRunId() ? "통계를 불러오는 중" : "결과를 열면 이 지역의 통계를 표시합니다.");
    return;
  }
  // The four values that answer "how badly did it flood here and why"; the rest stay in the CSV export.
  for (const [label, value, title] of [
    ["물이 가장 깊게 쌓인 곳의 수심", metres(row.max_depth_m), `평균 ${metres(row.mean_depth_m)}`],
    [`침수 면적 (${num(regionThreshold * 100)} cm 이상)`, `${area(row.flooded_area_m2)}, ${pct(row.flooded_share)}`, ""],
    [stats.rain === "사건 누적 강우" ? "누적 강우량" : "10분 강우량", row.rain_mm == null ? "자료 없음" : num(row.rain_mm) + " mm", "면적 가중 평균"],
    ["평균 배수능력", row.drainage_mean_mm_h == null ? "자료 없음" : num(row.drainage_mean_mm_h) + " mm/h",
      `시설 자료 추정값. 펌프 용량으로 제한한 셀 ${pct(row.pump_limited_share)}, 집계한 30 m 격자 ${num(row.cells, 0)}개`],
  ]) {
    const item = document.createElement("div");
    const dt = document.createElement("dt");
    const dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = row.cells ? value : "없음";
    if (title && row.cells) item.title = title;
    item.append(dt, dd);
    grid.append(item);
  }
  el("region-coverage").textContent = !row.cells ? "이 지역은 열린 결과의 계산 범위 밖입니다." :
    row.coverage != null && row.coverage < .98 ? `이 지역 면적의 ${pct(row.coverage, 0)}만 계산 범위에 포함되어 그 부분만 집계했습니다.` : "";
}

async function loadRegionSeries(run, place) {
  const target = el("region-series");
  const key = JSON.stringify([run, regionThreshold, place, frames.length]);
  if (target.dataset.key === key) { renderRegionSeries(); return; }
  target.dataset.key = key;
  seriesRequest?.abort();
  const controller = seriesRequest = new AbortController();
  el("region-series-note").textContent = "시간별 변화를 집계하는 중";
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
    {values: depth, max: top(depth, .05), y0: 8, y1: 64, color: tone.depth, label: (v) => `${num(v, 2)} m`},
    {values: share, max: top(share, .01), y0: 80, y1: 124, color: tone.select, label: (v) => pct(v, 0)},
    {values: rain, max: top(rain, 1), y0: 140, y1: 172, color: tone.rainMean, label: (v) => `${num(v)} mm`, bars: true},
  ];
  const svg = chartFrame(`${data.label} 시계열. 최대 수심 최고 ${num(panels[0].max, 2)} m, 침수 면적 비율 최고 ${pct(panels[1].max)}, 10분 강우 최고 ${num(panels[2].max)} mm`, 192);
  for (const panel of panels) {
    const y = (v) => panel.y1 - (panel.y1 - panel.y0) * v / panel.max;
    for (const v of [0, panel.max]) {
      svgElement(svg, "line", {x1: left, x2: right, y1: y(v), y2: y(v), stroke: tone.grid});
      svgElement(svg, "text", {x: left - 6, y: y(v) + 4, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, panel.label(v));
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
  if (current >= 0) svgElement(svg, "line", {x1: x(current), x2: x(current), y1: 4, y2: 172, stroke: tone.cursor, "stroke-width": 1.2});
  svgElement(svg, "text", {x: left, y: 188, fill: tone.axis, "font-size": 13}, formatTime(data.times[0]));
  svgElement(svg, "text", {x: right, y: 188, fill: tone.axis, "font-size": 13, "text-anchor": "end"}, formatTime(data.times.at(-1)));
  const hit = svgElement(svg, "rect", {x: left, y: 4, width: right - left, height: 168, fill: "transparent", class: "series-hit"});
  hit.addEventListener("click", (event) => {
    const box = svg.getBoundingClientRect();
    const i = Math.min(n - 1, Math.max(0, Math.floor(((event.clientX - box.left) / box.width * 400 - left) / (right - left) * n)));
    const index = frames.findIndex(frame => frame.id === data.frame_ids[i]);
    if (index >= 0) stepFrame(index);
  });
  svgElement(hit, "title", {}, "누르면 그 시각으로 이동");
  target.append(svg, chartKey([["물이 가장 깊게 쌓인 곳의 수심", tone.depth], [`침수 비율 (${num(regionThreshold * 100)} cm 이상)`, tone.select],
    ["10분 강우량", tone.rainMean]]));
  const known = depth.map((v, i) => [v, i]).filter(([v]) => v != null);
  const peak = known.length ? known.reduce((a, b) => (b[0] > a[0] ? b : a))[1] : -1;
  el("region-series-note").textContent = peak >= 0 ? `수심이 가장 깊었던 시각은 ${formatTime(data.times[peak])}입니다.` : "";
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
    for (const [label, color] of [["1% 미만", "#f3f0e4"], ["1~5%", "#f6d9a8"], ["5~15%", "#f0a868"], ["15~30%", "#d9663a"], ["30% 이상", "#9e2f22"]]) addKey(key, label, color);
    const note = document.createElement("span");
    note.textContent = regionTable ? `${regionLevel === "district" ? "자치구" : "행정동"}별 침수 비율, ${regionTable.basis.label}` : "통계를 불러오는 중";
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
el("overlay-opacity").addEventListener("input", () => {
  overlayOpacity = Number(el("overlay-opacity").value) / 100;
  for (const view of readyMaps()) if (view.getLayer("flood")) view.setPaintProperty("flood", "raster-opacity", overlayOpacity);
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
    status.textContent = "파일을 만드는 중";
    const response = await fetch(url);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : `내보내지 못했습니다 (HTTP ${response.status}).`);
    }
    const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") ?? "")?.[1] ?? "antiflood_export";
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
    status.textContent = `${name} 파일을 내려받았습니다.`;
  } catch (error) {
    status.textContent = error.message;
  }
}

document.querySelectorAll("[data-export]").forEach(button => button.addEventListener("click", () => {
  const run = shownRunId();
  const frame = regionFrameParam();
  const kind = button.dataset.export;
  const status = kind.startsWith("series") || kind.startsWith("region") ? el("region-export-status") : el("export-status");
  if (!run || !frame) { status.textContent = "내보낼 저장 결과가 없습니다."; return; }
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
      const meta = document.createElement("span");
      meta.className = "meta";
      const run = historyRuns.find(run => run.id === record.run_id);
      const label = run ? runTitle(run) : record.run_label?.replace(/ \([0-9a-f]{6}\)$/, "");
      meta.textContent = [formatTime(record.created_at), label, record.region?.label,
        record.run_available ? null : "원본 실행 없음"].filter(Boolean).join(", ");
      open.append(record.goal, meta);
      open.addEventListener("click", () => openRecord(record.id));
      const markdown = document.createElement("button");
      markdown.type = "button";
      markdown.className = "row-action";
      markdown.textContent = "Markdown";
      markdown.title = markdown.ariaLabel = "Markdown 파일로 내보내기";
      markdown.addEventListener("click", () => download(`/api/analyses/${record.id}/export.md`, el("record-status")));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "row-action";
      remove.textContent = "삭제";
      remove.ariaLabel = `${record.goal} 분석 기록 삭제`;
      remove.addEventListener("click", async () => {
        if (!window.confirm("이 분석 기록을 삭제할까요? 삭제한 기록은 되돌릴 수 없습니다. 실행 결과는 지워지지 않습니다.")) return;
        try { await api(`/api/analyses/${record.id}`, {method: "DELETE"}); } catch (error) { el("record-status").textContent = error.message; }
        void refreshRecords();
      });
      item.append(open, markdown, remove);
      return item;
    }));
    if (!records.length) el("record-status").textContent = "저장한 분석이 없습니다.";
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
    el("save-analysis").textContent = "저장됨";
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
      mode: activeMode, panelWidth: parseInt(getComputedStyle(document.documentElement).getPropertyValue("--panel-width")) || undefined,
      regionLevel, regionBasis, regionThreshold,
      regionLines: el("region-lines").getAttribute("aria-pressed") === "true", choropleth, overlayOpacity,
      ...(mapReady ? {center: map.getCenter().toArray(), zoom: map.getZoom()} : {}),
    };
    try { localStorage.setItem(UI_KEY, JSON.stringify(state)); } catch { /* storage may be unavailable */ }
  }, 300);
}

function restoreUiState() {
  if (savedUi.panelWidth) setPanelWidth(savedUi.panelWidth);
  if (["district", "dong"].includes(savedUi.regionLevel)) setRegionLevel(savedUi.regionLevel);
  if (["frame", "event_maximum"].includes(savedUi.regionBasis)) el("region-basis").value = regionBasis = savedUi.regionBasis;
  if ([.01, .05, .1, .3].includes(savedUi.regionThreshold)) {
    regionThreshold = savedUi.regionThreshold;
    el("region-threshold").value = String(regionThreshold);
  }
  if (savedUi.regionLines === false) el("region-lines").setAttribute("aria-pressed", "false");
  choropleth = savedUi.choropleth === true;
  el("region-choropleth").setAttribute("aria-pressed", String(choropleth));
  if (savedUi.overlayOpacity >= .2 && savedUi.overlayOpacity <= 1) {
    overlayOpacity = savedUi.overlayOpacity;
    el("overlay-opacity").value = String(Math.round(overlayOpacity * 100));
  }
  if (savedUi.layer && savedUi.layer !== "depth") document.querySelector(`[data-layer="${savedUi.layer}"]`)?.click();
}

new ResizeObserver(resizeMaps).observe(document.querySelector(".map-area"));
void init();


let streamRunId = null;
let streamPolling = false;
const streamStatusNames = {waiting:"전송 대기", running:"받으며 계산 중", completed:"수신 완료", stopped:"중단 (이어서 받을 수 있음)", error:"오류"};

function streamSeconds(value, digits = 2) {
  return value == null || !Number.isFinite(value) ? "-" : `${value.toFixed(digits)}초`;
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
  const speed = hello.speed ? `${hello.speed}배속 (10분 강우 1개당 ${streamSeconds(hello.period_seconds, 1)})` : "기다리지 않고 전송";
  el("stream-status").textContent = (streamStatusNames[stream.status] || stream.status) + (stream.error ? `. ${stream.error}` : "");
  // With no send schedule (speed 0) every input is "due" at the start, so latency is measured from arrival.
  const paced = Boolean(hello.period_seconds);
  const e2e = latest.published_at ? latest.published_at - (paced ? latest.scheduled_at : latest.received_at) : null;
  const rows = [
    ["계산 방식과 전송 속도", `${modeName(stream.mode === "optimized" ? "optimized" : "reference")}, ${speed}`],
    ["받아서 계산한 구간", `${stream.processed_intervals ?? 0} / ${hello.interval_count ?? "-"}`],
    ["마지막으로 받은 강우 시각", latest.interval_start ? formatTime(latest.interval_start) : "-"],
    ["처리를 기다리는 입력", latest.queue_length_after_put != null ? `${latest.queue_length_after_put} / ${stream.queue_capacity}` : "-"],
    ["최근 구간 계산 시간", streamSeconds(latest.calculation_seconds, 3)],
    [paced ? "예정 도착부터 결과 공개까지" : "수신부터 결과 공개까지", streamSeconds(e2e)],
    ["수신기가 밀려 전송이 늦어진 시간", paced ? streamSeconds(latest.sent_at - latest.scheduled_at) : "해당 없음"],
    ["입력 속도 / 처리 속도", stream.recent ? `${stream.recent.input_rate_per_s.toFixed(2)} / ${stream.recent.throughput_per_s.toFixed(2)} 구간/초` : "-"],
    ["침수 면적 (5 cm 이상)", latest.flooded_km2 != null ? `${latest.flooded_km2.toFixed(2)} km²` : "-"],
    ["그중 최근 60분 비가 없던 곳", latest.flooded_after_rain_km2 != null ? `${latest.flooded_after_rain_km2.toFixed(2)} km²` : "-"],
    ["빠진 관측소를 대신한 곳", latest.substituted?.length ? latest.substituted.join(", ") : "없음"],
    ["관측 누락으로 나눈 횟수", `${Math.max(0, (stream.segment_count || 1) - 1)}회`],
  ];
  if (summary.deadline_miss_rate != null) rows.push(["제시간에 처리하지 못한 입력의 비율", `${(summary.deadline_miss_rate * 100).toFixed(1)}%`]);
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
