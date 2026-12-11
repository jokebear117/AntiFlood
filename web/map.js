import {Map, Marker, ScaleControl, AttributionControl} from "/assets/vendor/maplibre-gl.mjs";
import {placeName, romanize} from "./place-name.js";

const el = id => document.getElementById(id);
const origin = location.origin;
const tile = path => [origin + path];
const mapBounds = [126.7, 37.4, 127.25, 37.74];
const color = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

export const layers = {
  terrain: {title: "Terrain", ids: ["relief", "relief-detail"]},
  buildings: {title: "Buildings", ids: ["buildings-flat", "buildings-3d"]},
  roads: {title: "Roads", ids: ["roads"]},
  land: {title: "Land cover", ids: ["land"]},
  gauges: {title: "Rainfall stations", ids: ["gauges"]},
  capacity: {title: "Drainage capacity", ids: ["capacity"]},
  pumps: {title: "Pumping stations", ids: ["pumps"]},
  zones: {title: "Drainage zones", ids: ["zones", "zone-outline"]},
  river: {title: "River boundaries", ids: ["waterways", "river", "river-gauge"]},
};

const selected = new Set(["terrain"]);
const relief = source => ({id: source === "dem" ? "relief" : "relief-detail", type: "hillshade", source,
  paint: {"hillshade-exaggeration": .16, "hillshade-shadow-color": color("--map-hillshade-shadow"),
    "hillshade-highlight-color": color("--map-hillshade-highlight")}});

function rectangle([west, south, east, north]) {
  return [[west, south], [east, north]];
}

function padding() {
  const panel = document.querySelector(".panel").getBoundingClientRect();
  if (matchMedia("(max-width: 650px)").matches) {
    return {left: 24, right: 24, top: 50, bottom: panel.height + 82};
  }
  return {left: 58, right: panel.width + 78, top: 64, bottom: 68};
}

function outlineGeometry(city) {
  const geometries = city.type === "FeatureCollection" ? city.features.map(feature => feature.geometry)
    : [city.type === "Feature" ? city.geometry : city];
  return geometries.flatMap(geometry => geometry.type === "Polygon" ? [geometry.coordinates] : geometry.coordinates);
}

const mercatorY = lat => 180 / Math.PI * Math.log(Math.tan(Math.PI / 4 + lat * Math.PI / 360));

export function makeMiniMap(city, coordinates) {
  const canvas = el("rain-map");
  const ctx = canvas.getContext("2d");
  const [[west, north], , [east, south]] = coordinates;
  const top = mercatorY(north);
  const span = top - mercatorY(south);
  const polygons = outlineGeometry(city);
  const points = polygons.flat(2);
  const xs = points.map(([lon]) => lon);
  const ys = points.map(([, lat]) => mercatorY(lat));
  const left = Math.min(...xs), right = Math.max(...xs), upper = Math.max(...ys), lower = Math.min(...ys);
  const scale = Math.min((canvas.width - 46) / (right - left), (canvas.height - 40) / (upper - lower));
  const x = lon => (lon - (left + right) / 2) * scale + canvas.width / 2;
  const y = latitude => ((upper + lower) / 2 - latitude) * scale + canvas.height / 2;
  return image => {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.beginPath();
    for (const polygon of polygons) {
      for (const ring of polygon) {
        ring.forEach(([lon, lat], index) => ctx[index === 0 ? "moveTo" : "lineTo"](x(lon), y(mercatorY(lat))));
        ctx.closePath();
      }
    }
    ctx.fillStyle = "#e9e9e9";
    ctx.fill("evenodd");
    if (image) {
      ctx.save();
      ctx.clip("evenodd");
      ctx.drawImage(image, x(west), y(top), (east - west) * scale, span * scale);
      ctx.restore();
    }
    ctx.strokeStyle = "#858585";
    ctx.lineWidth = 2;
    ctx.stroke();
  };
}

export class SeoulMap {
  constructor(city, bounds, coordinates) {
    this.bounds = bounds;
    this.mode = "simulation";
    this.coordinates = coordinates;
    this.depthCanvas = document.createElement("canvas");
    this.depthCanvas.width = 1600;
    this.depthCanvas.height = 1340;
    const map = this.map = new Map({
      container: "map", bounds: rectangle(bounds), fitBoundsOptions: {padding: padding()},
      minZoom: 8, maxZoom: 17, maxPitch: 70, maxBounds: [[125.8, 36.8], [128.2, 38.3]],
      attributionControl: false, dragRotate: false, pitchWithRotate: false,
      style: {
        version: 8,
        sources: {
          dem: {type: "raster-dem", tiles: tile("/api/terrain/{z}/{x}/{y}.png"), tileSize: 256,
            maxzoom: 13, bounds: mapBounds, encoding: "terrarium", attribution:
              '<a href="https://doi.org/10.5523/bris.s5hqmjcdj8yo2ibzi9b4ew3sn">FABDEM V1-2, Bristol/Fathom, CC BY-NC-SA 4.0</a>'},
          city: {type: "geojson", data: city, attribution: "Statistics Korea SGIS city boundary (2025)"},
        },
        layers: [
          {id: "background", type: "background", paint: {"background-color": color("--map-background")}},
          relief("dem"),
          {id: "city-outline", type: "line", source: "city",
            paint: {"line-color": "#666666", "line-width": 1.1}},
        ],
      },
    });
    this.ready = new Promise(resolve => map.once("load", () => {
      if (coordinates) {
        map.addSource("depth", {type: "canvas", canvas: this.depthCanvas, coordinates, animate: false});
        map.addLayer({id: "depth", type: "raster", source: "depth",
          paint: {"raster-fade-duration": 0, "raster-opacity": .86, "raster-resampling": "nearest"}}, "city-outline");
      }
      map.addControl(new AttributionControl({compact: true}), "bottom-left");
      map.getContainer().querySelector(".maplibregl-ctrl-attrib[open] summary")?.click();
      map.addControl(new ScaleControl({maxWidth: 88, unit: "metric"}), "top-left");
      map.touchZoomRotate.disableRotation();
      document.querySelector(".map-controls").hidden = false;
      el("map-status").hidden = true;
      resolve();
    }));
    map.once("error", event => console.warn("Map:", event.error?.message));
    el("zoom-in").onclick = () => map.zoomIn();
    el("zoom-out").onclick = () => map.zoomOut();
    el("view-3d").onclick = () => this.togglePitch();
    el("fit-seoul").onclick = () => {
      map.resize();
      map.stop();
      if (!this.threeD) map.jumpTo({pitch: 0, bearing: 0});
      map.fitBounds(rectangle(bounds), {padding: padding(), duration: 250});
    };
    el("clear-selection").onclick = () => this.clearSelection();
    map.on("click", event => {
      if (this.mode === "model") this.select(event);
    });
    map.on("zoomend", () => this.renderModelMessage());
  }

  setDepth(image) {
    const context = this.depthCanvas.getContext("2d");
    const {width, height} = this.depthCanvas;
    context.clearRect(0, 0, width, height);
    if (image) context.drawImage(image, 0, 0, width, height);
    const source = this.map.getSource("depth");
    if (source) {
      source.play();
      this.map.once("render", () => source.pause());
    }
  }

  togglePitch() {
    this.threeD = !this.threeD;
    const button = el("view-3d");
    button.textContent = this.threeD ? "2D" : "3D";
    button.title = this.threeD ? "Show in 2D" : "Show in 3D";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-pressed", String(this.threeD));
    this.applyLayers();
    this.map.easeTo({pitch: this.threeD ? 54 : 0, bearing: this.threeD ? -12 : 0, duration: 350});
  }

  setMode(mode) {
    this.mode = mode;
    this.clearSelection();
    this.applyLayers();
  }

  configureModel(metadata) {
    this.metadata = metadata;
    for (const [key, layer] of Object.entries(layers)) {
      const label = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.disabled = !metadata[key];
      check.checked = Boolean(metadata[key]) && selected.has(key);
      label.append(check, layer.title);
      if (!metadata[key]) {
        const unavailable = document.createElement("small");
        unavailable.textContent = "Unavailable";
        label.append(unavailable);
      }
      el("model-layers").append(label);
      check.onchange = () => {
        if (check.checked) selected.add(key);
        else selected.delete(key);
        this.clearSelection();
        this.applyLayers();
      };
    }
    this.applyLayers();
  }

  addModelLayer(key) {
    const map = this.map;
    if (layers[key].ids.every(id => map.getLayer(id))) return;
    if (key === "terrain") {
      map.addSource("twin-dem", {type: "raster-dem", tiles: tile("/api/twin/terrain/{z}/{x}/{y}.png"),
        encoding: "terrarium", tileSize: 256, maxzoom: 15, bounds: mapBounds, attribution: "NGII reconstructed terrain, FABDEM fill"});
      map.addLayer(relief("twin-dem"), "city-outline");
    } else if (key === "buildings") {
      map.addSource("buildings", {type: "vector", tiles: tile("/api/twin/buildings/{z}/{x}/{y}.pbf"),
        minzoom: 13, maxzoom: 16, attribution: "MOLIT building register"});
      const common = {source: "buildings", "source-layer": "buildings", minzoom: 13};
      map.addLayer({...common, id: "buildings-flat", type: "fill",
        paint: {"fill-color": "#77736d", "fill-opacity": .72}}, "city-outline");
      map.addLayer({...common, id: "buildings-3d", type: "fill-extrusion",
        paint: {"fill-extrusion-height": ["coalesce", ["get", "height"], 0], "fill-extrusion-color": "#a29f9a",
          "fill-extrusion-opacity": .87}}, "city-outline");
    } else if (["roads", "land", "capacity"].includes(key)) {
      map.addSource(key, {type: "raster", tiles: tile("/api/sfincs/model/tiles/" + key + "/{z}/{x}/{y}.png"),
        tileSize: 256, maxzoom: 16, bounds: mapBounds,
        attribution: {roads: "NGII road polygons", land: "ESA WorldCover 2021, NGII roads and building footprints",
          capacity: "Seoul district pumping capacity and drainage areas (2014)"}[key]});
      map.addLayer({id: key, source: key, type: "raster", paint: {"raster-fade-duration": 0,
        "raster-resampling": "nearest"}}, map.getLayer("zones") ? "zones" : "city-outline");
    } else {
      if (key === "river" && this.metadata.waterways && !map.getSource("waterways")) {
        map.addSource("waterways", {type: "raster", tiles: tile("/api/sfincs/model/tiles/waterways/{z}/{x}/{y}.png"),
          tileSize: 256, maxzoom: 16, bounds: mapBounds, attribution: "NGII mapped waterways"});
        map.addLayer({id: "waterways", source: "waterways", type: "raster", paint: {"raster-fade-duration": 0}}, "city-outline");
      }
      if (map.getSource(key)) return;
      map.addSource(key, {type: "geojson", data: "/api/sfincs/model/features/" + key,
        attribution: {gauges: "Seoul OA-1168", pumps: "Seoul OA-21179 and OA-2617", zones: "SFINCS modeled drainage basins",
          river: "Han River Flood Control Office water-level records"}[key]});
      if (key === "zones" || key === "river") {
        map.addLayer({id: key, source: key, type: "fill",
          ...(key === "river" ? {filter: ["==", ["get", "kind"], "boundary"]} : {}),
          paint: {"fill-color": key === "zones" ? "#7C6FA6" : "#3c7292", "fill-opacity": key === "zones" ? .22 : .78}}, "city-outline");
        if (key === "zones") {
          map.addLayer({id: "zone-outline", source: key, type: "line",
            paint: {"line-color": "#79658d", "line-opacity": .65}}, "city-outline");
          return;
        }
      }
      const circleId = key === "river" ? "river-gauge" : key;
      const circle = key === "pumps" ? ["case", ["==", ["get", "connected"], true], "#624970", "#747474"]
        : key === "gauges" ? "#326953" : "#356480";
      map.addLayer({id: circleId, source: key, type: "circle",
        ...(key === "river" ? {filter: ["==", ["get", "kind"], "gauge"]} : {}),
        paint: {"circle-color": circle, "circle-radius": 5, "circle-stroke-color": "white", "circle-stroke-width": 1.5}});
    }
  }

  applyLayers() {
    if (!this.map.getLayer("relief")) return;
    const model = this.mode === "model";
    const visible = id => model && Boolean(this.metadata?.[id]) && selected.has(id);
    for (const [key, layer] of Object.entries(layers)) {
      if (visible(key)) this.addModelLayer(key);
      for (const id of layer.ids) {
        if (!this.map.getLayer(id) || id === "relief") continue;
        const show = visible(key) && (key !== "buildings" || id === (this.threeD ? "buildings-3d" : "buildings-flat"));
        this.map.setLayoutProperty(id, "visibility", show ? "visible" : "none");
      }
    }
    const detailed = visible("terrain");
    this.map.setLayoutProperty("relief", "visibility", !model ? "visible" : "none");
    const reliefSource = detailed ? "twin-dem" : !model ? "dem" : null;
    if (this.threeD && reliefSource) {
      const source = reliefSource + "-elevation";
      if (!this.map.getSource(source)) this.map.addSource(source, this.map.getStyle().sources[reliefSource]);
      this.map.setTerrain({source, exaggeration: 1.2});
    } else {
      this.map.setTerrain(null);
    }
    if (this.map.getLayer("depth")) this.map.setLayoutProperty("depth", "visibility", model ? "none" : "visible");
    this.renderModelMessage();
    this.renderModelKey();
  }

  renderModelMessage() {
    el("model-message").textContent = selected.has("buildings") && this.map.getZoom() < 13
      ? "Zoom in to see buildings." : "";
  }

  renderModelKey() {
    const key = el("model-key");
    key.replaceChildren();
    for (const [id, values] of [["land", this.metadata?.land_key], ["capacity", this.metadata?.capacity_key]]) {
      if (!selected.has(id) || !values) continue;
      const title = document.createElement("h2");
      title.textContent = id === "land" ? "Land cover" : "Design estimates (mm/h)";
      const list = document.createElement("ul");
      values.forEach(([value, rgb]) => {
        const item = document.createElement("li");
        const swatch = document.createElement("i");
        swatch.style.backgroundColor = "rgb(" + rgb.join(" ") + ")";
        item.append(swatch, id === "land" ? value[0].toUpperCase() + value.slice(1) : value + "+");
        list.append(item);
      });
      key.append(title, list);
    }
    key.hidden = !key.childElementCount;
  }

  clearSelection() {
    this.selection = null;
    this.marker?.remove();
    el("model-detail").hidden = true;
  }

  async select(event) {
    const vector = ["pumps", "gauges", "river-gauge", "buildings-flat", "buildings-3d", "zones", "river"]
      .filter(id => this.map.getLayer(id) && this.map.getLayoutProperty(id, "visibility") !== "none");
    const hits = vector.length ? this.map.queryRenderedFeatures(event.point, {layers: vector}) : [];
    const {lng, lat} = event.lngLat;
    const selection = this.selection = {};
    const rows = [];
    const add = (label, value) => rows.push([label, value ?? "Not available"]);
    for (const id of vector) {
      const props = hits.find(hit => hit.layer.id === id)?.properties;
      if (!props) continue;
      const name = props.name ? displayName(props.name) : undefined;
      if (id === "pumps") {
        add("Pumping station", name);
        add("Pump capacity", props.capacity_m3s == null ? null : props.capacity_m3s + " m³/s");
        add("Capacity basis", props.capacity_basis);
        add("Model connection", props.connected === true || props.connected === "true" ? "Connected" : "Outside active network");
        if (props.river) add("Receiving river", displayName(props.river));
      } else if (id === "gauges") {
        add("Rainfall station", name ?? "Gauge " + props.code);
      } else if (id === "river-gauge") {
        add("Water-level station", name);
        add("River", displayName(props.river));
        add("Water level source", "Observed 10-minute record");
      } else if (id === "zones") {
        add("Approximate drainage zone", name);
        add("Modeled area", (props.area_m2 / 1e6).toFixed(2) + " km²");
        add("Model design cap", props.design_cap_mm_h + " mm/h");
      } else if (id === "river") {
        add("River boundary", "Observed levels interpolated along the reach");
      } else {
        add("Registered building height", props.height > 0 ? Number(props.height).toFixed(1) + " m" : null);
        add("Model wall assumption", props.wall > 0 ? props.wall + " m where applied" : null);
      }
    }
    const raster = [...selected].filter(key => this.metadata?.[key] && ["terrain", "roads", "land", "capacity"].includes(key));
    if (selected.has("river") && this.metadata?.waterways) raster.push("waterways");
    let failed = false;
    if (raster.length) {
      try {
        const query = new URLSearchParams({lon: lng, lat, layers: raster.join(",")});
        const response = await fetch("/api/sfincs/model/point?" + query);
        if (!response.ok) throw new Error();
        const values = await response.json();
        if (values.terrain != null) add("Reconstructed elevation", values.terrain.toFixed(1) + " m");
        if (values.roads) add("Road", "Mapped road polygon");
        if (values.waterways) add("Waterway", "Mapped channel");
        if (values.land) {
          add("Surface class", values.land.class);
          add("Assumed infiltration", values.land.infiltration_mm_h + " mm/h");
        }
        if (values.capacity >= 0) add("Estimated design capacity", values.capacity.toFixed(1) + " mm/h");
      } catch {
        failed = true;
      }
    }
    if (this.selection !== selection) return;
    this.marker?.remove();
    const dot = document.createElement("div");
    dot.className = "selection-marker";
    this.marker = new Marker({element: dot}).setLngLat(event.lngLat).addTo(this.map);
    if (!rows.length) add("Map data", failed ? "Could not read this location" : "No active layer data here");
    const body = el("model-values");
    body.replaceChildren();
    for (const [label, value] of rows) {
      const group = document.createElement("div");
      const name = document.createElement("dt");
      const detail = document.createElement("dd");
      name.textContent = label;
      detail.textContent = value;
      group.append(name, detail);
      body.append(group);
    }
    el("model-detail").hidden = false;
  }
}

function displayName(name) {
  return /[가-힣]$/.test(name) && /[구동]$/.test(name) ? placeName(name) : name.replace(/[가-힣]+/g, text => {
    const result = romanize(text);
    return result.charAt(0).toUpperCase() + result.slice(1);
  });
}
