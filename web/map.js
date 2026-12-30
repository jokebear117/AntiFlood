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
  roads: {title: "Roads", color: "#8b8985", ids: ["roads"]},
  land: {title: "Land cover", ids: ["land"]},
  gauges: {title: "Rainfall stations", color: "#326953", ids: ["gauges"]},
  capacity: {title: "Drainage capacity", ids: ["capacity"]},
  pumps: {title: "Pumping stations", color: "#624970", ids: ["pumps"]},
  zones: {title: "Drainage zones", color: "#9785ae", ids: ["zones"]},
  river: {title: "River boundaries", color: "#356480", ids: ["waterways", "river", "river-gauge"]},
};

const selected = new Set(["terrain", "gauges", "river"]);
const relief = source => ({id: source === "dem" ? "relief" : "relief-detail", type: "hillshade", source,
  paint: {"hillshade-exaggeration": .27, "hillshade-shadow-color": color("--map-hillshade-shadow"),
    "hillshade-highlight-color": color("--map-hillshade-highlight")}});

function rectangle([west, south, east, north]) {
  return [[west, south], [east, north]];
}

function padding() {
  return {left: 44, right: 44, top: 35, bottom: 40};
}

function outlineGeometry(city) {
  const geometries = city.type === "FeatureCollection" ? city.features.map(feature => feature.geometry)
    : [city.type === "Feature" ? city.geometry : city];
  return geometries.flatMap(geometry => geometry.type === "Polygon" ? [geometry.coordinates] : geometry.coordinates);
}

// Leave each selected polygon clear. Interior holes and disjoint pieces need
// separate treatment so a multi-part dong never dims one of its own islands.
function outsideDong(feature) {
  const land = outlineGeometry(feature);
  const surrounding = [[125, 36], [129, 36], [129, 39], [125, 39], [125, 36]];
  return {type: "MultiPolygon", coordinates: [
    [surrounding, ...land.map(rings => rings[0])],
    ...land.flatMap(rings => rings.slice(1).map(hole => [hole])),
  ]};
}

function drawRaster(canvas, image, palette) {
  if (image && (image.width !== canvas.width || image.height !== canvas.height)) {
    canvas.width = image.width;
    canvas.height = image.height;
  }
  const ctx = canvas.getContext("2d", {willReadFrequently: true});
  ctx.imageSmoothingEnabled = false;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!image) return;
  ctx.drawImage(image, 0, 0);
  if (palette) {
    const frame = ctx.getImageData(0, 0, canvas.width, canvas.height);
    palette.apply(frame.data);
    ctx.putImageData(frame, 0, 0);
  }
}

const mercatorY = lat => 180 / Math.PI * Math.log(Math.tan(Math.PI / 4 + lat * Math.PI / 360));

export function makeMiniMap(city, coordinates, palette) {
  const rain = document.createElement("canvas");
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
  const draw = image => {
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
      drawRaster(rain, image, palette);
      ctx.drawImage(rain, x(west), y(top), (east - west) * scale, span * scale);
      ctx.restore();
    }
    ctx.strokeStyle = "#858585";
    ctx.lineWidth = 2;
    ctx.stroke();
  };
  // Use the same fixed Seoul projection as the rainfall canvas, independent of camera zoom.
  draw.outline = feature => {
    const path = feature ? outlineGeometry(feature).flatMap(polygon => polygon.map(ring =>
      "M" + ring.map(([lon, lat]) => x(lon).toFixed(2) + "," + y(mercatorY(lat)).toFixed(2)).join("L") + "Z"
    )).join("") : "";
    el("rain-outline").setAttribute("d", path);
  };
  return draw;
}

export class SeoulMap {
  constructor(city, base, coordinates) {
    const {bounds} = base;
    this.bounds = bounds;
    this.mode = "simulation";
    this.coordinates = coordinates;
    this.depthCanvas = document.createElement("canvas");
    const map = this.map = new Map({
      container: "map", bounds: rectangle(bounds), fitBoundsOptions: {padding: padding()},
      minZoom: 8, maxZoom: 17, maxPitch: 70, maxBounds: [[125.8, 36.8], [128.2, 38.3]],
      localIdeographFontFamily: "S-Core Dream, Malgun Gothic, sans-serif",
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
          {id: "city-fill", type: "fill", source: "city",
            paint: {"fill-color": "#ffffff", "fill-opacity": .26}},
          {id: "city-outline", type: "line", source: "city",
            paint: {"line-color": "#697178", "line-width": 1.3}},
        ],
      },
    });
    this.ready = new Promise(resolve => map.once("load", () => {
      if (coordinates) {
        map.addSource("depth", {type: "canvas", canvas: this.depthCanvas, coordinates, animate: false});
        map.addLayer({id: "depth", type: "raster", source: "depth",
          paint: {"raster-fade-duration": 0, "raster-opacity": .86, "raster-resampling": "nearest"}}, "city-outline");
      }
      this.addPlaces(base);
      map.addControl(new AttributionControl({compact: true}), "bottom-left");
      map.getContainer().querySelector(".maplibregl-ctrl-attrib[open] summary")?.click();
      map.addControl(new ScaleControl({maxWidth: 88, unit: "metric"}), "top-left");
      map.touchZoomRotate.disableRotation();
      document.querySelector(".map-controls").hidden = false;
      el("map-status").hidden = true;
      resolve();
    }));
    map.once("error", event => console.warn("Map:", event.error?.message));
    const manual = () => { this.overview = false; this.fittedDong = null; };
    el("zoom-in").onclick = () => { manual(); map.zoomIn(); };
    el("zoom-out").onclick = () => { manual(); map.zoomOut(); };
    el("view-3d").onclick = () => this.togglePitch();
    el("fit-seoul").onclick = () => this.fitCity();
    this.overview = true;
    map.on("movestart", event => { if (event.originalEvent) manual(); });
    map.on("moveend", () => this.updateFocus());
    // The map and inspector have independent viewports. Keep an overview fitted
    // when the time strip opens, without resetting a user's manual pan or zoom.
    const resize = new ResizeObserver(() => {
      map.resize();
      if (this.overview && !this.threeD) this.fitCity(0);
      else if (this.fittedDong && !this.threeD) this.fitDong(0);
    });
    resize.observe(el("map"));
    el("clear-selection").onclick = () => this.clearSelection();
    el("clear-outline").onclick = () => this.clearDong();
    map.on("click", event => {
      if (this.mode === "model") this.select(event);
      else this.onDongClick?.(event.lngLat);
    });
    map.on("zoomend", () => this.renderModelMessage());
  }

  fitCity(duration = 250) {
    this.overview = true;
    this.fittedDong = null;
    this.map.stop();
    this.map.fitBounds(rectangle(this.bounds), {padding: padding(), duration,
      pitch: this.threeD ? 54 : 0, bearing: this.threeD ? -12 : 0});
  }

  addPlaces({labels, attribution}) {
    if (!labels) return;
    const control = el("place-labels");
    control.hidden = false;
    control.onclick = () => {
      const show = control.getAttribute("aria-pressed") !== "true";
      control.setAttribute("aria-pressed", String(show));
      control.title = show ? "Hide place names" : "Show place names";
      for (const level of Object.keys(labels)) {
        this.map.setLayoutProperty("labels-" + level, "visibility", show ? "visible" : "none");
      }
    };
    for (const [level, points] of Object.entries(labels)) {
      const district = level === "district";
      const id = "labels-" + level;
      const data = {type: "FeatureCollection", features: points.map(([name, coordinates]) => ({
        type: "Feature", geometry: {type: "Point", coordinates}, properties: {name},
      }))};
      this.map.addSource(id, {type: "geojson", data, attribution});
      this.map.addLayer({id, source: id, type: "symbol",
        minzoom: district ? 9 : 12.6, maxzoom: district ? 12.6 : 16.5,
        layout: {"text-field": ["get", "name"], "text-font": ["S-Core Dream", "sans-serif"],
          "text-size": district ? 14 : 15, "text-padding": 6,
          "text-variable-anchor": ["center", "top", "bottom", "right", "left"], "text-radial-offset": .85},
        paint: {"text-color": "#30383d", "text-halo-color": "#ffffff", "text-halo-width": 2.1}});
    }
  }

  clearDong() {
    if (this.map.getLayer("dong-surroundings")) this.map.removeLayer("dong-surroundings");
    if (this.map.getSource("dong-surroundings")) this.map.removeSource("dong-surroundings");
    if (this.map.getLayer("active-dong")) this.map.removeLayer("active-dong");
    if (this.map.getLayer("dong-halo")) this.map.removeLayer("dong-halo");
    if (this.map.getSource("active-dong")) this.map.removeSource("active-dong");
    this.dong = null;
    this.fittedDong = null;
    el("model-outline").hidden = true;
    this.onBoundary?.(null);
  }

  updateFocus() {
    if (!this.dong || !this.map.getLayer("dong-surroundings")) return;
    const b = this.map.getBounds();
    const [[west, south], [east, north]] = this.dong.bounds;
    const inView = b.getWest() < east && b.getEast() > west && b.getSouth() < north && b.getNorth() > south;
    this.map.setLayoutProperty("dong-surroundings", "visibility", inView ? "visible" : "none");
  }

  showDong(feature, zoom, name) {
    this.clearDong();
    const map = this.map;
    map.addSource("active-dong", {type: "geojson", data: feature, attribution: feature.properties.source});
    if (this.mode !== "model") {
      map.addSource("dong-surroundings", {type: "geojson", data: outsideDong(feature)});
      map.addLayer({id: "dong-surroundings", type: "fill", source: "dong-surroundings",
        paint: {"fill-color": "#f5f6f7", "fill-opacity": ["interpolate", ["linear"], ["zoom"],
          11, 0, 12.5, .74, 13.5, .86]}}, "city-outline");
    }
    map.addLayer({id: "dong-halo", type: "line", source: "active-dong",
      paint: {"line-color": "#ffffff", "line-opacity": .95, "line-width": 5}});
    map.addLayer({id: "active-dong", type: "line", source: "active-dong",
      paint: {"line-color": "#272d30", "line-width": 1.8}});
    const points = outlineGeometry(feature).flatMap(rings => rings[0]);
    const x = points.map(p => p[0]), y = points.map(p => p[1]);
    this.dong = {feature, name, bounds: [[Math.min(...x), Math.min(...y)], [Math.max(...x), Math.max(...y)]]};
    this.updateFocus();
    this.onBoundary?.(feature);
    el("outline-name").textContent = name;
    el("model-outline").hidden = this.mode !== "model";
    if (!zoom) return;
    this.overview = false;
    this.fittedDong = this.dong.bounds;
    this.fitDong(350);
  }

  fitDong(duration) {
    this.map.fitBounds(this.fittedDong, {padding: padding(), duration, maxZoom: 15});
  }

  setDepth(image, palette) {
    if (this.hasFrame !== Boolean(image)) {
      this.hasFrame = Boolean(image);
      this.updateWaterways();
    }
    // Keep the projected raster at its published resolution, even at close zoom.
    drawRaster(this.depthCanvas, image, palette);
    const source = this.map.getSource("depth");
    if (source) {
      if (this.changeView !== Boolean(palette)) {
        this.changeView = Boolean(palette);
        this.map.setPaintProperty("depth", "raster-opacity", this.changeView
          ? ["interpolate", ["linear"], ["zoom"], 10, .76, 12.5, 1] : .86);
      }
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

  setMode(mode, outline) {
    this.mode = mode;
    this.clearSelection();
    this.applyLayers();
    if (mode === "model" && outline) this.showDong(outline.feature, false, outline.name);
    else if (mode !== "model" && this.dong) this.clearDong();
  }

  configureModel(metadata) {
    this.metadata = metadata;
    // Reuse the model tiles as subdued landmarks only at neighborhood scale.
    if (this.map.getLayer("depth")) {
      if (metadata.roads) this.addModelLayer("roads");
      if (metadata.waterways && metadata.river) this.addModelLayer("river");
      for (const [source, opacity] of [["roads", .16], ["waterways", .43]]) {
        if (!this.map.getSource(source)) continue;
        this.map.addLayer({id: "context-" + source, type: "raster", source, minzoom: 12.5,
          paint: {"raster-opacity": ["interpolate", ["linear"], ["zoom"], 12.5, 0, 13.5, opacity],
            "raster-saturation": -.85, "raster-fade-duration": 0}}, "depth");
      }
    }
    for (const [key, layer] of Object.entries(layers)) {
      const label = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.disabled = !metadata[key];
      if (!metadata[key]) selected.delete(key);
      check.checked = selected.has(key);
      const name = document.createElement("span");
      name.textContent = layer.title;
      label.append(name, check);
      label.dataset.layerName = key;
      if (key === "buildings") {
        const hint = document.createElement("small");
        hint.textContent = "Zoom in";
        hint.id = "building-zoom";
        hint.hidden = true;
        label.insertBefore(hint, check);
      }
      if (layer.color) label.style.setProperty("--marker", layer.color);
      if (!metadata[key]) {
        const unavailable = document.createElement("small");
        unavailable.textContent = "Unavailable";
        label.append(unavailable);
      }
      el("model-layers").append(label);
      check.onchange = () => {
        if (check.checked) selected.add(key);
        else selected.delete(key);
        this.applyLayers();
        // Reinspect the same point after the new vector tiles load. A newer click wins.
        const location = this.selection?.lngLat;
        if (!location) return;
        const pending = this.selection = {lngLat: location};
        el("model-detail").hidden = true;
        this.map.once("idle", () => {
          if (this.selection === pending && this.mode === "model") {
            this.select({lngLat: location, point: this.map.project(location)}, false);
          }
        });
      };
    }
    this.applyLayers();
  }

  // Symbols reserve space for names while keeping every station visible.
  stationIcon(color) {
    const id = "station-" + color.slice(1);
    if (!this.map.hasImage(id)) {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 28;
      const ctx = canvas.getContext("2d");
      ctx.beginPath();
      ctx.arc(14, 14, 11, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 3;
      ctx.stroke();
      this.map.addImage(id, ctx.getImageData(0, 0, 28, 28), {pixelRatio: 2});
    }
    return id;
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
        paint: {"fill-color": "#777e82", "fill-opacity": .72}}, "city-outline");
      map.addLayer({...common, id: "buildings-3d", type: "fill-extrusion",
        paint: {"fill-extrusion-height": ["max", 0, ["to-number", ["get", "height"], 0]], "fill-extrusion-color": "#d1d4d5",
          "fill-extrusion-opacity": 1}}, "city-outline");
    } else if (["roads", "land", "capacity"].includes(key)) {
      map.addSource(key, {type: "raster", tiles: tile("/api/sfincs/model/tiles/" + key + "/{z}/{x}/{y}.png"),
        tileSize: 256, maxzoom: 16, bounds: mapBounds,
        attribution: {roads: "NGII road polygons", land: "ESA WorldCover 2021, NGII roads and building footprints",
          capacity: "Seoul district pumping capacity and drainage areas (2014)"}[key]});
      map.addLayer({id: key, source: key, type: "raster", paint: {"raster-fade-duration": 0,
        "raster-opacity": key === "roads" ? .68 : 1, "raster-resampling": "nearest"}}, map.getLayer("zones") ? "zones" : "city-outline");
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
      if (key === "zones") {
        // A basin consists of strips. Their internal seams are not drainage boundaries.
        map.addLayer({id: key, source: key, type: "fill", paint: {"fill-color": "#7c6fa6",
          "fill-opacity": .22, "fill-antialias": false}}, "city-outline");
        return;
      }
      if (key === "river") {
        map.addLayer({id: key, source: key, type: "fill", filter: ["==", ["get", "kind"], "boundary"],
          paint: {"fill-color": "#3c7292", "fill-opacity": .78}}, "city-outline");
      }
      const id = key === "river" ? "river-gauge" : key;
      const icon = this.stationIcon(layers[key].color);
      const marker = key === "pumps"
        ? ["case", ["==", ["get", "connected"], true], icon, this.stationIcon("#747474")] : icon;
      map.addLayer({id, source: key, type: "symbol",
        ...(key === "river" ? {filter: ["==", ["get", "kind"], "gauge"]} : {}),
        layout: {"icon-image": marker, "icon-allow-overlap": true, "icon-padding": 3}});
    }
  }

  updateWaterways() {
    for (const id of ["context-roads", "context-waterways"]) {
      if (this.map.getLayer(id)) this.map.setLayoutProperty(id, "visibility",
        this.mode !== "model" && this.hasFrame ? "visible" : "none");
    }
    if (!this.map.getLayer("waterways")) return;
    const model = this.mode === "model";
    const show = model ? selected.has("river") : !this.hasFrame;
    this.map.setLayoutProperty("waterways", "visibility", show ? "visible" : "none");
    this.map.setPaintProperty("waterways", "raster-opacity", model ? 1 : .85);
  }

  applyLayers() {
    if (!this.map.getLayer("relief")) return;
    const model = this.mode === "model";
    const visible = id => model && Boolean(this.metadata?.[id]) && selected.has(id);
    for (const [key, layer] of Object.entries(layers)) {
      if (visible(key) || (key === "river" && this.metadata?.river && this.metadata.waterways)) this.addModelLayer(key);
      for (const id of layer.ids) {
        if (!this.map.getLayer(id) || id === "relief" || id === "waterways") continue;
        const show = visible(key) && (key !== "buildings" || id === (this.threeD ? "buildings-3d" : "buildings-flat"));
        this.map.setLayoutProperty(id, "visibility", show ? "visible" : "none");
      }
    }
    this.updateWaterways();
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
    if (!this.metadata) return;
    el("building-zoom").hidden = !selected.has("buildings") || this.map.getZoom() >= 13;
    el("model-message").textContent = selected.has("pumps") ? "Gray pumps are outside the network." : "";
  }

  renderModelKey() {
    const key = el("model-key");
    key.replaceChildren();
    for (const [id, values] of [["land", this.metadata?.land_key], ["capacity", this.metadata?.capacity_key]]) {
      if (!selected.has(id) || !values) continue;
      const title = document.createElement("h2");
      title.textContent = id === "land" ? "Land cover" : "Design capacity (mm/h)";
      const list = document.createElement("ul");
      values.forEach(([value, rgb], i) => {
        const item = document.createElement("li");
        const swatch = document.createElement("i");
        swatch.style.backgroundColor = "rgb(" + rgb.join(" ") + ")";
        item.append(swatch, id === "land" ? value[0].toUpperCase() + value.slice(1)
          : i + 1 < values.length ? value + "–<" + values[i + 1][0] : value + "+");
        list.append(item);
      });
      key.append(title, list);
    }
    key.hidden = !key.childElementCount;
  }

  highlightZone(id) {
    if (!this.map.getLayer("zones")) return;
    this.map.setPaintProperty("zones", "fill-opacity", id == null ? .22 :
      ["case", ["==", ["get", "id"], id], .36, .12]);
  }

  clearSelection() {
    this.highlightZone(null);
    this.selection = null;
    this.marker?.remove();
    el("model-detail").hidden = true;
  }

  async select(event, reveal = true) {
    const vector = ["pumps", "gauges", "river-gauge", "buildings-flat", "buildings-3d", "zones", "river"]
      .filter(id => this.map.getLayer(id) && this.map.getLayoutProperty(id, "visibility") !== "none");
    const hits = vector.length ? this.map.queryRenderedFeatures(event.point, {layers: vector}) : [];
    const basin = hits.find(hit => hit.layer.id === "pumps") ?? hits.find(hit => hit.layer.id === "zones");
    this.highlightZone(basin?.properties.id);
    const {lng, lat} = event.lngLat;
    const selection = this.selection = {lngLat: event.lngLat};
    el("model-detail").hidden = true;
    this.marker?.remove();
    const rows = [];
    const add = (label, value, exact) => rows.push([label, value ?? "Unavailable", exact]);
    const measure = (label, value, unit, precision = 2) => {
      if (value == null || !Number.isFinite(+value)) return add(label, null);
      const n = Number(value);
      const display = n > 0 && n < 10 ** -precision ? "<" + (10 ** -precision) : +n.toFixed(precision);
      add(label, display + " " + unit, n + " " + unit);
    };
    for (const id of vector) {
      const props = hits.find(hit => hit.layer.id === id)?.properties;
      if (!props) continue;
      const name = props.name || undefined;
      if (id === "pumps") {
        add("Pumping station", name);
        measure("Capacity", props.capacity_m3s, "m³/s");
        add("Capacity basis", props.capacity_basis);
        add("Network", props.connected === true || props.connected === "true" ? "Connected" : "Outside active network");
        if (props.river) add("Receiving river", displayName(props.river));
      } else if (id === "gauges") {
        add("Rainfall station", name ?? "Gauge " + props.code);
      } else if (id === "river-gauge") {
        add("Water-level station", name);
        add("River", displayName(props.river));
        add("Water level source", "Observed 10-minute record");
      } else if (id === "zones") {
        add("Drainage zone (est.)", name);
        measure("Zone area", props.area_m2 == null ? null : props.area_m2 / 1e6, "km²");
        measure("Design limit", props.design_cap_mm_h, "mm/h", 1);
      } else if (id === "river") {
        add("River boundary", "Observed levels interpolated along the reach");
      } else {
        measure("Registered height", props.height > 0 ? props.height : null, "m", 1);
        measure("Assumed wall height", props.wall > 0 ? props.wall : null, "m", 1);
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
        if (values.terrain != null) measure("Terrain elevation", values.terrain, "m", 1);
        if (values.roads) add("Road", "Mapped road polygon");
        if (values.waterways) add("Waterway", "Mapped channel");
        if (values.land) {
          add("Surface class", values.land.class);
          measure("Assumed infiltration", values.land.infiltration_mm_h, "mm/h", 1);
        }
        if (Number.isFinite(values.capacity) && values.capacity >= 0) measure("Design capacity (est.)", values.capacity, "mm/h", 1);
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
    else if (failed) add("Raster data", "Unavailable at this location");
    el("point-coordinates").textContent = lat.toFixed(4) + "° N, " + lng.toFixed(4) + "° E";
    el("point-coordinates").title = lat.toFixed(6) + "° N, " + lng.toFixed(6) + "° E";
    const named = ["Pumping station", "Rainfall station", "Water-level station"].includes(rows[0]?.[0]);
    const station = named ? rows.shift() : null;
    el("point-name").textContent = station ? station[1] + " · " + station[0] : "Selected point";
    const body = el("model-values");
    body.replaceChildren();
    for (const [label, value, exact] of rows) {
      const group = document.createElement("div");
      const name = document.createElement("dt");
      const detail = document.createElement("dd");
      name.textContent = label;
      detail.textContent = value;
      if (exact != null) detail.title = exact;
      group.append(name, detail);
      body.append(group);
    }
    el("model-detail").hidden = false;
    if (reveal) el("model-detail").scrollIntoView({block: "nearest"});
  }
}

function displayName(name) {
  return /[가-힣]$/.test(name) && /[구동]$/.test(name) ? placeName(name) : name.replace(/[가-힣]+/g, text => {
    const result = romanize(text);
    return result.charAt(0).toUpperCase() + result.slice(1);
  });
}
