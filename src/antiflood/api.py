"""Run the local API and serve the static MapLibre dashboard."""

from collections import OrderedDict
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
from typing import Annotated, Literal
from threading import Lock, Thread
from time import perf_counter
from uuid import uuid4
from zipfile import BadZipFile

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import numpy as np
from pydantic import BaseModel, ConfigDict, Field
import shapefile
from rasterio import Affine
from rasterio.warp import transform
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from . import agent, analysis, boundary, drainage, exports, history, metrics, observed, regions, research, whatif, whatif_jobs
from .data import ROOT, SEOUL_CRS, dataset_dir, load_gauges, load_grid, DEFAULT_BOUNDS, MAX_CELLS, dem_paths
from .dashboard_runs import DashboardRuns, RunConflict
from .experiment_windows import load_scenarios
from .frame_records import gauge_list
from .frames import MapRasters, array_png
from .simulation import NativeEngine
from .sfincs_v2.dashboard_api import LiveSimulation, router as sfincs_router

LOG = logging.getLogger("antiflood")
FRAME_PATTERN = re.compile(r"([0-9a-f]{32})_([0-9]{5})")
WEB = ROOT / "web"


@asynccontextmanager
async def lifespan(app):
    load_dotenv(ROOT / ".env")
    output = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve()
    app.state.frame_root = output / "frames"
    app.state.configuration_lock = Lock()
    app.state.analysis_lock = Lock()
    app.state.analyses = {}
    app.state.dataset = dataset_dir()
    app.state.sfincs_live = LiveSimulation(output, app.state.dataset)
    app.state.simulations = app.state.rasters = app.state.preview_grid = None
    app.state.catalog = []
    errors = []
    engine = None
    try:
        engine = NativeEngine()
    except (OSError, AttributeError) as exc:
        LOG.exception("Native engine is unavailable")
        errors.append(f"계산 엔진을 불러오지 못했습니다. README의 빌드와 실행 경로를 확인해 주세요. ({exc})")
    app.state.engine_ready = engine is not None
    app.state.what_if = None
    app.state.research = None
    try:
        dataset = dataset_dir()
        grid = load_grid(dataset)
        app.state.rasters = MapRasters(grid, dataset)
        gauges, _ = load_gauges(dataset, grid)
        app.state.catalog = load_scenarios(dataset, gauges)
        app.state.gauges = gauge_list(gauges)
        app.state.preview_grid = grid
        if engine is not None and os.name == "posix":
            app.state.simulations = DashboardRuns(output, dataset)
            app.state.what_if = whatif_jobs.WhatIfJobs(whatif.WhatIfExecutor(app.state.frame_root, dataset, engine))
            app.state.research = research.ResearchDesk(app.state.what_if, app.state.frame_root, dataset,
                                                       app.state.simulations)
        elif os.name != "posix":
            errors.append("Start the dashboard in WSL or Linux to run the TCP stream.")
    except (OSError, ValueError, KeyError, StopIteration, BadZipFile, shapefile.ShapefileException) as exc:
        LOG.exception("Input or configuration could not be loaded")
        errors.append(f"지형, 강우 또는 실행 설정을 읽을 수 없습니다. README의 데이터 준비를 확인해 주세요. ({exc})")
    app.state.startup_error = " ".join(errors) or None
    try:
        yield
    finally:
        app.state.sfincs_live.close()
        if app.state.research:
            app.state.research.shutdown()
        if app.state.simulations:
            app.state.simulations.reset()


app = FastAPI(title="Anti-Flood", lifespan=lifespan)
app.include_router(sfincs_router)
app.add_middleware(GZipMiddleware, minimum_size=2048)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])
app.mount("/assets", StaticFiles(directory=WEB), name="assets")


@app.middleware("http")
async def same_origin_commands(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method == "POST" and origin and origin != str(request.base_url).rstrip("/"):
        return JSONResponse({"detail": "로컬 대시보드에서 요청해 주세요."}, status_code=403)
    return await call_next(request)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    state = app.state
    return {
        "status": "ok",
        "application": "antiflood",
        "engine_ready": state.engine_ready,
        "data_ready": bool(state.catalog),
        "stream_ready": state.simulations is not None,
        "replay_ready": state.simulations is not None,  # For older API clients.
        "map_ready": (WEB / "vendor/maplibre-gl.mjs").is_file(),
        "agent_ready": bool(agent.solar_key()),
        "regions_ready": regions.PROCESSED_PATH.is_file(),
        "error": state.startup_error,
    }


@app.get("/api/scenarios")
def scenarios():
    return [scenario.summary() for scenario in app.state.catalog]


def simulations_or_503():
    if app.state.simulations is None:
        raise HTTPException(503, app.state.startup_error or "계산을 시작할 수 없습니다.")
    return app.state.simulations


@app.get("/api/map")
def map_metadata():
    if not app.state.rasters:
        raise HTTPException(503, app.state.startup_error or "지형 자료를 읽을 수 없습니다.")
    return {**app.state.rasters.metadata(), "gauges": getattr(app.state, "gauges", []),
            "dem_bounds": [[126 if "E126" in path.name else 127,37,127 if "E126" in path.name else 128,38] for path in dem_paths(app.state.dataset)],
            "selection_bounds": [126.7,37.4,127.2,37.72], "max_cells":MAX_CELLS}


@app.get("/api/map/seoul")
def seoul_boundary():
    return observed.seoul_administrative_boundary()


@app.get("/api/map/observed")
def observed_flood():
    try:
        return observed.observed_geojson(app.state.dataset)
    except FileNotFoundError as exc:
        raise HTTPException(404, "서울시 침수흔적도 원본을 찾을 수 없습니다.") from exc
    except (OSError, ValueError, BadZipFile, shapefile.ShapefileException) as exc:
        raise HTTPException(422, "서울시 침수흔적도 원본을 읽지 못했습니다.") from exc


@app.get("/api/map/pumps")
def pump_stations():
    try:
        return drainage.pump_geojson(app.state.dataset)
    except (OSError, ValueError, KeyError, BadZipFile, shapefile.ShapefileException) as exc:
        raise HTTPException(404, "빗물펌프장 위치 자료를 읽지 못했습니다.") from exc


def drainage_png(rate, source, valid, affine):
    values = np.where(source == drainage.ASSUMED, -1, rate)
    return Response(array_png(values, valid, affine, "drainage"), media_type="image/png",
                    headers={"Cache-Control": "no-store"})


@app.get("/api/drainage/point")
def drainage_point(
    lon: Annotated[float, Query(ge=-180, le=180)],
    lat: Annotated[float, Query(ge=-85, le=85)],
    run: str | None = None,
):
    """Return the drainage rate the engine uses at a point and how it was derived."""
    try:
        if run:
            directory = history.run_directory(app.state.frame_root, run)
            info = json.loads((directory / "run.json").read_text(encoding="utf8"))
            with np.load(directory / "drainage.npz") as arrays:
                rate, source = arrays["rate"], arrays["source"]
            affine = Affine(*info["map"]["grid_transform"])
            valid = np.load(directory / "valid.npy", mmap_mode="r")
        else:
            grid = app.state.preview_grid
            if grid is None or grid.drain_mm_h is None:
                raise FileNotFoundError
            rate, source, affine, valid = grid.drain_mm_h, grid.drain_class, grid.affine, grid.valid
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(404, "배수능력 자료가 없습니다.") from exc
    x, y = transform("EPSG:4326", SEOUL_CRS, [lon], [lat])
    col, row = (~affine) * (x[0], y[0])
    row, col = int(np.floor(row)), int(np.floor(col))
    if not (0 <= row < valid.shape[0] and 0 <= col < valid.shape[1] and valid[row, col]):
        raise HTTPException(404, "선택한 위치는 계산 범위 밖입니다.")
    value, kind = float(rate[row, col]), int(source[row, col])
    inside = regions.city_index(tuple(affine)[:6], valid.shape, str(SEOUL_CRS))[row, col]
    basis = (drainage.explain(app.state.dataset, x[0], y[0], round(value, 2), kind)
             if kind != drainage.ASSUMED else f"Assumed rate: {value:g} mm/h.")
    return {
        "drain_mm_h": round(value, 2),
        "spatial_scope": "seoul" if inside else "buffer",
        "drain_source": drainage.CLASS_NAMES[kind],
        "basis": basis,
    }


@app.get("/api/region/drainage.png")
def region_drainage():
    grid = app.state.preview_grid
    if grid is None or grid.drain_mm_h is None:
        raise HTTPException(404, "배수능력 자료가 없습니다.")
    return drainage_png(grid.drain_mm_h, grid.drain_class, grid.valid, grid.affine)


@app.get("/api/terrain/{zoom}/{x}/{y}.png")
def terrain(zoom: int, x: int, y: int):
    if not app.state.rasters:
        raise HTTPException(503, "표시할 지형 자료가 없습니다.")
    if not 0 <= zoom <= 13 or not 0 <= x < 2**zoom or not 0 <= y < 2**zoom:
        raise HTTPException(404, "지형 타일을 찾을 수 없습니다.")
    return Response(
        app.state.rasters.terrain_png(zoom, x, y),
        media_type="image/png", headers={"Cache-Control": "public, max-age=3600"},
    )


class RunSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bounds: tuple[float, float, float, float] = DEFAULT_BOUNDS
    drain_mm_h: float = Field(default=5, ge=0, le=500, allow_inf_nan=False)
    threads: int = Field(default=4, ge=1, le=64)
    boundary: Literal["open", "closed"] = "open"
    drainage: Literal["facility", "uniform"] = "facility"
    # Sensitivity scale on the facility estimate inside Seoul; only meaningful with drainage="facility".
    drainage_scale: float = Field(default=1, gt=0, le=1, allow_inf_nan=False)


class StartRequest(RunSettings):
    scenario_id: str
    mode: Literal["compare", "reference", "fair", "optimized"] = "compare"
    speed: float = Field(default=0, ge=0, le=6000, allow_inf_nan=False)


def prepare_region(settings):
    grid = load_grid(app.state.dataset, bounds=settings.bounds, drain_mm_h=settings.drain_mm_h,
                     boundary=settings.boundary, use_drain_raster=False, drainage=settings.drainage,
                     drainage_scale=settings.drainage_scale)
    gauges, mapping = load_gauges(app.state.dataset, grid)
    scenarios = load_scenarios(app.state.dataset, gauges)
    return grid, gauges, mapping, scenarios


@app.post("/api/region")
def region(settings: RunSettings):
    try:
        grid, gauges, mapping, catalog = prepare_region(settings)
        app.state.preview_grid = grid
        return {"map":MapRasters(grid, app.state.dataset).metadata(),
                "scenarios":[item.summary() for item in catalog],
                "gauges":gauge_list(gauges),
                "estimated_memory_mb":round(grid.valid.size * 160 / 1_000_000)}
    except (ValueError, OSError, KeyError, StopIteration) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/simulation/start")
def start(body: StartRequest):
    with app.state.configuration_lock:
        manager = simulations_or_503()
        if manager.state()["status"] in ("running", "paused"):
            raise HTTPException(409, "Stop the current simulation before starting another.")
        try:
            _, _, _, catalog = prepare_region(body)
            scenario = next((item for item in catalog if item.id == body.scenario_id), None)
            if scenario is None:
                raise ValueError("Choose a listed rainfall event.")
            # Validate the selected input before starting children. The Consumer computes only received intervals.
            with closing(scenario.iter_intervals()) as intervals:
                if sum(1 for _ in intervals) != scenario.interval_count:
                    raise ValueError("Rainfall is incomplete for the selected event.")
            settings = body.model_dump(mode="json", exclude={"scenario_id", "mode", "speed"})
            return manager.start(scenario, settings, body.mode, body.speed)
        except RunConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ValueError, OSError, KeyError, StopIteration) as exc:
            raise HTTPException(422, str(exc)) from exc


@app.post("/api/simulation/pause")
def pause():
    return perform("pause")


@app.post("/api/simulation/resume")
def resume():
    return perform("resume")


@app.post("/api/simulation/reset")
def reset():
    return perform("reset")


def perform(operation):
    try:
        with app.state.configuration_lock:
            return getattr(simulations_or_503(), operation)()
    except RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/simulation/state")
def simulation_state():
    if app.state.simulations:
        return app.state.simulations.state()
    return {
        "status": "error" if app.state.startup_error else "idle",
        "error": app.state.startup_error, "frame_count": 0,
    }


@app.get("/api/simulation/frames")
def simulation_frames(offset: Annotated[int, Query(ge=0)] = 0):
    return simulations_or_503().list_frames(offset)


def frame_file(frame_id):
    match = FRAME_PATTERN.fullmatch(frame_id)
    if match:
        run_id, stem = match.groups()
        directory = app.state.frame_root / run_id
        if (directory / f"{stem}.json").is_file():
            return directory, stem
    raise HTTPException(404, "계산 결과를 찾을 수 없습니다.")


@lru_cache(maxsize=12)
def render_saved_frame(directory, stem, layer):
    started = perf_counter()
    metadata = json.loads((directory / "run.json").read_text(encoding="utf8"))
    valid = np.load(directory / "valid.npy", mmap_mode="r")
    if layer == "blocks":
        with np.load(directory / f"{stem}.npz") as arrays:
            state = arrays["block_state"]
        values = state[np.load(directory / "block_map.npy")]
    else:
        values = history.load_depth(directory, stem)
        if layer == "difference":
            reference = history.run_directory(directory.parent, metadata["reference_id"])
            values = values - history.load_depth(reference, stem)
    image = array_png(values, valid, Affine(*metadata["map"]["grid_transform"]), layer)
    return image, perf_counter() - started


@app.get("/api/frames/{frame_id}.png")
def frame_image(frame_id: str, layer: Literal["depth", "blocks", "difference"] = "depth"):
    directory, stem = frame_file(frame_id)
    headers = {"Cache-Control": "private, max-age=86400, immutable"}
    if layer == "depth" and (directory / f"{stem}.png").is_file():
        return FileResponse(directory / f"{stem}.png", media_type="image/png", headers=headers)
    info = history.read_metadata(directory)
    frame = history.read_frame(directory, stem, history.frame_comparisons(directory, info))
    if ((layer == "blocks" and frame.get("mode") != "optimized")
            or (layer == "difference" and not frame.get("reference_frame_id"))):
        raise HTTPException(404, "이 시각에 해당 지도 자료가 없습니다.")
    image, seconds = render_saved_frame(directory, stem, layer)
    headers["Server-Timing"] = f"map-render;dur={seconds * 1000:.3f}"
    return Response(image, media_type="image/png", headers=headers)


@app.get("/api/frames/{frame_id}/point")
def frame_point(
    frame_id: str,
    lon: Annotated[float, Query(ge=-180, le=180)],
    lat: Annotated[float, Query(ge=-85, le=85)],
):
    directory, stem = frame_file(frame_id)
    try:
        point = history.saved_point(directory, stem, lon, lat)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if point is None:
        raise HTTPException(404, "선택한 위치는 계산 범위 밖입니다.")
    case = boundary.for_run(directory.name, history.read_metadata(directory))
    if case and point["spatial_scope"] == "seoul":
        path, _ = case
        row, col = point["grid_cell"]
        sensitive = boundary.sensitive_mask(path)
        point["boundary_sensitive"] = bool(sensitive[row, col])
    return point


@app.get("/api/stream/state")
def stream_state():
    """Status the newest stream consumer wrote in the last six hours, or null."""
    root = app.state.frame_root.parent / "streams"
    live = app.state.simulations.state() if app.state.simulations else {}
    stream_id = live.get("stream_id")
    newest = (root / stream_id / "stream.json" if stream_id else
              max(root.glob("*/stream.json"), key=lambda p: p.stat().st_mtime, default=None))
    if newest is None or not newest.is_file() or datetime.now().timestamp() - newest.stat().st_mtime > 6 * 3600:
        return None
    try:
        data = json.loads(newest.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    keep = ("id", "status", "mode", "queue_capacity", "save_every", "hello", "processed_intervals", "latest",
            "recent", "summary", "error", "missing_policy")
    if stream_id and live["status"] == "paused" and data["status"] in ("waiting", "running"):
        data["status"] = "paused"
    segments = data.get("segments") or []
    # Consumers keep only recent segments in stream.json; older ones are in segments.ndjson.
    return {**{key: data.get(key) for key in keep}, "segments": segments[-3:],
            "segment_count": data.get("segment_count", len(segments))}


@app.get("/api/streams/{stream_id}/flood-windows")
def flood_window_summary(stream_id: str, hours: Annotated[int, Query(ge=6, le=24)] = 6,
                         minimum_intervals: Annotated[int, Query(ge=1, le=144)] = 1):
    if not history.RUN_ID.fullmatch(stream_id):
        raise HTTPException(404, "Flood window analysis is unavailable for this stream.")
    directory = app.state.frame_root.parent / "streams" / stream_id
    try:
        return metrics.flood_window_distribution(directory, hours, minimum_intervals)
    except FileNotFoundError as exc:
        raise HTTPException(404, "Flood window analysis is unavailable for this stream.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/runs")
def runs():
    result = []
    for path in sorted(app.state.frame_root.glob("*/run.json"), key=lambda p:p.stat().st_mtime, reverse=True):
        try:
            info = json.loads(path.read_text(encoding="utf8"))
            if info.get("kind") == "what_if":
                continue
            if app.state.simulations:
                info = app.state.simulations.present_run(path.parent.name, info)
            result.append({"id":path.parent.name, "scenario":info["scenario"], "settings":info.get("settings"),
                           "map":info["map"], "status":info.get("status", "archived"),
                           "frame_count":history.frame_count(path.parent),
                           "mode":info.get("mode"), "speed":info.get("speed"), "reference_id":info.get("reference_id"),
                           "data_profile":info.get("data_profile"),
                           "updated_at":datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()})
        except (ValueError, OSError, KeyError):
            continue
    return result


@app.get("/api/runs/{run_id}")
def saved_run(run_id: str):
    try:
        info, frames = history.read_run(app.state.frame_root, run_id)
        if app.state.simulations:
            info = app.state.simulations.present_run(run_id, info)
        reference_id = info.get("reference_id")
        reference = None
        if reference_id:
            reference_dir = history.run_directory(app.state.frame_root, reference_id)
            reference = json.loads((reference_dir / "run.json").read_text(encoding="utf8"))
        case = boundary.for_run(run_id, info)
        return {**info, "id":run_id, "frames":frames, "reference":reference,
                "boundary_sensitivity": case[1] if case else None}
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(404, "저장된 실행을 읽을 수 없습니다.") from exc


@app.get("/api/region/buffer.png")
def region_buffer():
    grid = app.state.preview_grid
    if grid is None:
        raise HTTPException(404, "Computed area is unavailable.")
    mask = grid.valid & ~regions.seoul_cells(grid.valid, grid.affine, SEOUL_CRS)
    return (Response(array_png(mask, grid.valid, grid.affine, "buffer"), media_type="image/png")
            if mask.any() else Response(status_code=204))


@lru_cache(maxsize=8)
def saved_buffer(directory):
    info = history.read_metadata(directory)["map"]
    valid = np.load(directory / "valid.npy")
    affine = Affine(*info["grid_transform"])
    mask = valid & ~regions.seoul_cells(valid, affine, info.get("grid_crs", str(SEOUL_CRS)))
    return array_png(mask, valid, affine, "buffer") if mask.any() else None


@app.get("/api/runs/{run_id}/buffer.png")
def run_buffer(run_id: str):
    try:
        directory = history.run_directory(app.state.frame_root, run_id)
        image = saved_buffer(directory)
        return Response(image, media_type="image/png") if image else Response(status_code=204)
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(404, "Computed area is unavailable.") from exc


@app.get("/api/runs/{run_id}/boundary-sensitivity.png")
def boundary_sensitivity_image(run_id: str):
    try:
        directory = history.run_directory(app.state.frame_root, run_id)
        info = history.read_metadata(directory)
        case = boundary.for_run(run_id, info)
        if case is None:
            raise FileNotFoundError
        path, _ = case
        mask = boundary.sensitive_mask(path)
        affine = Affine(*info["map"]["grid_transform"])
        return Response(array_png(mask, mask, affine, "boundary-sensitivity"), media_type="image/png",
                        headers={"Cache-Control": "private, max-age=3600"})
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(404, "No boundary sensitivity comparison is available for this run.") from exc


@app.get("/api/runs/{run_id}/maximum.png")
def maximum_image(run_id: str):
    try:
        directory = history.run_directory(app.state.frame_root, run_id)
        info = json.loads((directory / "run.json").read_text(encoding="utf8"))
        if info["status"] != "completed" or not (directory / "maximum.npz").is_file():
            raise FileNotFoundError
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(404, "완료된 실행의 최대 수심 자료가 없습니다.") from exc
    image, seconds = render_saved_frame(directory, "maximum", "depth")
    return Response(image, media_type="image/png", headers={
        "Cache-Control": "private, max-age=86400, immutable",
        "Server-Timing": f"map-render;dur={seconds * 1000:.3f}",
    })


@app.get("/api/runs/{run_id}/drainage.png")
def run_drainage(run_id: str):
    try:
        directory = history.run_directory(app.state.frame_root, run_id)
        info = json.loads((directory / "run.json").read_text(encoding="utf8"))
        with np.load(directory / "drainage.npz") as arrays:
            rate, source = arrays["rate"], arrays["source"]
        valid = np.load(directory / "valid.npy")
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(404, "이 실행에는 배수능력 지도가 저장되지 않았습니다.") from exc
    return drainage_png(rate, source, valid, Affine(*info["map"]["grid_transform"]))


Coordinate = Annotated[float, Field(allow_inf_nan=False)]


class AnalysisContext(BaseModel):
    model_config = ConfigDict(extra="ignore")

    run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    frame_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}_[0-9]{5}$")
    point: tuple[Coordinate, Coordinate] | None = None
    view_bounds: tuple[Coordinate, Coordinate, Coordinate, Coordinate] | None = None
    layer: Literal["depth", "blocks", "difference", "observed", "drainage", "boundary-sensitivity"] | None = None
    view: Literal["single", "compare"] | None = None
    region: "SelectedRegion | None" = None
    selection_bounds: tuple[Coordinate, Coordinate, Coordinate, Coordinate] | None = None


class SelectedRegion(BaseModel):
    level: Literal["district", "dong"]
    code: str = Field(pattern=r"^[0-9]{5,10}$")
    label: str = Field(default="", max_length=60)


AnalysisContext.model_rebuild()


class AnalysisRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=500)
    context: AnalysisContext = AnalysisContext()


# 3D view layers: static tiles from the integrated spatial model, run tiles computed per request (sfincs_v2/twin.py).
TILE_HEADERS = {"Cache-Control": "public, max-age=86400"}
FRAME_TILE_HEADERS = {"Cache-Control": "private, max-age=86400, immutable"}


@lru_cache(maxsize=1)
def twin_static():
    from .sfincs_v2 import twin

    return twin.StaticLayers(app.state.dataset)


def twin_run_dir(run_id):
    try:
        return history.run_directory(app.state.frame_root, run_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "계산 결과를 찾을 수 없습니다.") from exc


def twin_run(run_id):
    from .sfincs_v2 import twin

    directory = twin_run_dir(run_id)
    info = history.read_metadata(directory)
    if info.get("mode") != "sfincs" or not info.get("sfincs_run"):
        raise HTTPException(404, "이 결과에는 2.5m 지도 자료가 없습니다.")
    try:
        return twin.run_layers(directory)
    except (LookupError, OSError, KeyError) as exc:
        raise HTTPException(404, "이 결과에는 2.5m 지도 자료가 없습니다.") from exc


def twin_frame_time(run_id, stem):
    path = twin_run_dir(run_id) / f"{stem}.json"
    if not re.fullmatch(r"\d{5}", stem) or not path.is_file():
        raise HTTPException(404, "계산 결과를 찾을 수 없습니다.")
    return json.loads(path.read_text(encoding="utf-8"))["time"]


def tile_index(z, x, y):
    if not 0 <= z <= 18 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise HTTPException(404, "타일을 찾을 수 없습니다.")


@app.get("/api/twin")
def twin_layers(run: str | None = None):
    layers = dict(twin_static().available)
    layers.update(local_depth=False, river_level=False, flow=False)
    if run:
        try:
            layers_run = twin_run(run)
        except HTTPException:
            layers_run = None
        if layers_run is not None:
            layers.update(local_depth=True, river_level=layers_run.stage is not None,
                          flow="u" in layers_run.nc.variables, depth_min_zoom=twin_min_zoom())
    return layers


def twin_min_zoom():
    from .sfincs_v2.twin import DEPTH_MIN_ZOOM

    return DEPTH_MIN_ZOOM


@app.get("/api/twin/terrain/{z}/{x}/{y}.png")
def twin_terrain(z: int, x: int, y: int):
    tile_index(z, x, y)
    static = twin_static()
    if not static.available["terrain"]:
        raise HTTPException(404, "재구성 지형 타일이 없습니다.")
    image = static.terrain_png(z, x, y)
    if image is None:
        if not app.state.rasters:
            raise HTTPException(404, "지형 타일을 찾을 수 없습니다.")
        image = app.state.rasters.terrain_png(z, x, y) if z <= 13 else None
    if image is None:
        raise HTTPException(404, "지형 타일을 찾을 수 없습니다.")
    return Response(image, media_type="image/png", headers=TILE_HEADERS)


@app.get("/api/twin/buildings/{z}/{x}/{y}.pbf")
def twin_buildings(z: int, x: int, y: int):
    import gzip

    tile_index(z, x, y)
    static = twin_static()
    if not static.available["buildings"]:
        raise HTTPException(404, "건물 타일이 없습니다.")
    data = static.building_tile(z, x, y)
    if data is None:
        return Response(status_code=204)
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return Response(data, media_type="application/x-protobuf", headers=TILE_HEADERS)


@app.get("/api/twin/runs/{run_id}/{stem}/{kind}/{z}/{x}/{y}.png")
def twin_frame_tile(run_id: str, stem: str, kind: Literal["depth", "river"], z: int, x: int, y: int):
    tile_index(z, x, y)
    layers = twin_run(run_id)
    time_utc = twin_frame_time(run_id, stem)
    try:
        image = layers.depth_png(time_utc, z, x, y) if kind == "depth" else layers.river_png(time_utc, z, x, y)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(image, media_type="image/png", headers=FRAME_TILE_HEADERS)


@app.get("/api/twin/runs/{run_id}/{stem}/flow")
def twin_flow(run_id: str, stem: str, bbox: Annotated[str, Query(pattern=r"^-?[\d.]+(,-?[\d.]+){3}$")]):
    layers = twin_run(run_id)
    west, south, east, north = (float(v) for v in bbox.split(","))
    if not (west < east and south < north) or (east - west) * (north - south) > 0.25:
        raise HTTPException(422, "범위가 너무 넓습니다.")
    result = layers.flow(twin_frame_time(run_id, stem), (west, south, east, north), None)
    if result is None:
        raise HTTPException(404, "이 결과에는 유속 자료가 없습니다.")
    return result


@app.get("/api/twin/runs/{run_id}/{stem}/point")
def twin_point(run_id: str, stem: str, lon: Annotated[float, Query(ge=-180, le=180)],
               lat: Annotated[float, Query(ge=-85, le=85)]):
    layers = twin_run(run_id)
    point = layers.point(twin_frame_time(run_id, stem), lon, lat)
    if point is None:
        raise HTTPException(404, "선택한 위치는 계산 범위 밖입니다.")
    return point


@app.post("/api/agent/analyses")
def start_analysis(body: AnalysisRequest):
    if not agent.solar_key():
        raise HTTPException(503, "UPSTAGE_API_KEY를 설정하고 서버를 다시 실행해 주세요.")
    goal = body.goal.strip()
    if not goal:
        raise HTTPException(422, "분석 목표를 입력해 주세요.")
    context = body.context.model_dump(exclude_none=True)
    run_id = context.pop("run_id", None) or (app.state.simulations.state().get("run_id") if app.state.simulations else None)
    if not run_id:
        raise HTTPException(409, "분석할 실행 결과가 없습니다. 저장 결과를 열거나 계산을 시작해 주세요.")
    with app.state.analysis_lock:
        if any(job.status == "running" for job in app.state.analyses.values()):
            raise HTTPException(409, "진행 중인 분석이 끝나거나 중단된 뒤 새 분석을 시작해 주세요.")
        try:
            session = analysis.Session(app.state.frame_root, app.state.dataset, run_id, context)
        except (FileNotFoundError, analysis.AnalysisError, ValueError, KeyError) as exc:
            raise HTTPException(422, f"분석할 실행을 읽지 못했습니다. {exc}") from exc
        if not session.run.frames:
            raise HTTPException(409, "아직 저장된 시각이 없습니다. 첫 결과가 저장된 뒤 분석해 주세요.")
        job = agent.Analysis(goal, session)
        job_id = uuid4().hex
        app.state.analyses[job_id] = job
        for old in list(app.state.analyses)[:-5]:
            app.state.analyses.pop(old)
    Thread(target=job.run, daemon=True, name=f"analysis-{job_id[:6]}").start()
    return {"id": job_id, **job.state()}


def analysis_job(analysis_id):
    job = app.state.analyses.get(analysis_id)
    if job is None:
        raise HTTPException(404, "분석 기록을 찾을 수 없습니다.")
    return job


@app.get("/api/agent/analyses/{analysis_id}")
def analysis_state(analysis_id: str):
    return {"id": analysis_id, **analysis_job(analysis_id).state()}


@app.post("/api/agent/analyses/{analysis_id}/cancel")
def cancel_analysis(analysis_id: str):
    job = analysis_job(analysis_id)
    job.cancelled = True
    return {"id": analysis_id, **job.state()}


@app.post("/api/agent/analyses/{analysis_id}/save")
def save_analysis(analysis_id: str):
    job = analysis_job(analysis_id)
    if job.status != "completed" or not job.answer:
        raise HTTPException(409, "완료된 분석만 저장할 수 있습니다.")
    if getattr(job, "saved_id", None):
        return {"id": job.saved_id}
    state = job.state()
    session = job.session
    run = session.run
    record = {
        "goal": job.goal, "created_at": datetime.now(timezone.utc).astimezone(analysis.KST).isoformat(timespec="seconds"),
        "run_id": run.id, "run_label": state["run_label"], "frame": state["frame"],
        "frame_id": run.frames[session.frame_index]["id"] if session.frame_index is not None else None,
        "frame_range": f"{analysis.kst(run.times[0])} ~ {analysis.kst(run.times[-1])} ({len(run.times)}개)" if run.times else None,
        "region": session.context.get("region"), "selection_bounds": session.context.get("selection_bounds"),
        "point": session.context.get("point"), "model": state["model"], "format": 2,
        "answer": job.answer, "ended_by": job.ended_by, "interpretation": job.interpretation, "plan": job.plan,
        "steps": [{k: step.get(k) for k in ("stage", "label", "status", "summary")} for step in job.steps],
        "result": job.result, "visualization": state["visualization"], "budget": state["budget"],
        "usage": job.usage, "timings": job.timings,
    }
    job.saved_id = history.save_analysis(app.state.frame_root, json.loads(json.dumps(record, default=str)))
    return {"id": job.saved_id}


@app.get("/api/analyses")
def saved_analyses():
    return history.list_analyses(app.state.frame_root)


@app.get("/api/analyses/{analysis_id}")
def saved_analysis(analysis_id: str):
    try:
        record = history.read_analysis(app.state.frame_root, analysis_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(404, "저장된 분석 기록을 찾을 수 없습니다.") from exc
    record["run_available"] = (app.state.frame_root / record["run_id"] / "run.json").is_file()
    return record


@app.delete("/api/analyses/{analysis_id}")
def delete_saved_analysis(analysis_id: str):
    try:
        history.delete_analysis(app.state.frame_root, analysis_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "저장된 분석 기록을 찾을 수 없습니다.") from exc
    return {"deleted": analysis_id}


@app.get("/api/analyses/{analysis_id}/export.md")
def export_analysis(analysis_id: str):
    record = saved_analysis(analysis_id)
    return attachment(exports.analysis_markdown(record), f"antiflood_analysis_{analysis_id[:8]}.md", "text/markdown; charset=utf-8")


# Administrative regions, shared statistics and exports ---------------------------------------

@app.get("/api/regions")
def region_catalog():
    try:
        return regions.catalog().summary()
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/api/regions/boundaries")
def region_boundaries():
    try:
        data = regions.collection()
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    return JSONResponse(data, headers={"Cache-Control": "public, max-age=86400"})


_RUNS = OrderedDict()
_RUNS_LOCK = Lock()


def open_run(run_id):
    """A RunData for statistics requests, reused while the run's saved frames do not change."""
    try:
        directory = history.run_directory(app.state.frame_root, run_id)
        key = (run_id, history.frame_count(directory), (directory / "run.json").stat().st_mtime_ns)
        with _RUNS_LOCK:
            run = _RUNS.get(key)
        if run is None:
            run = analysis.RunData(app.state.frame_root, app.state.dataset, run_id)
            with _RUNS_LOCK:
                _RUNS[key] = run
                while len(_RUNS) > 3:
                    _RUNS.popitem(last=False)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(404, "저장된 실행을 읽을 수 없습니다.") from exc
    except analysis.AnalysisError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not run.frames:
        raise HTTPException(409, "아직 저장된 시각이 없습니다.")
    return run


def release(run):
    for key in [key for key in run._cache if isinstance(key, tuple) and key[0] in ("depth", "block_state")]:
        run._cache.pop(key, None)


def resolve_frame(run, frame):
    if frame in (None, "", "last"):
        return len(run.frames) - 1
    if frame == "event_maximum":
        if not (run.directory / "maximum.npz").is_file():
            raise HTTPException(409, "사건 최대 수심은 모든 구간을 완료한 실행에만 있습니다. 저장 시각을 선택해 주세요.")
        return "event_maximum"
    index = next((i for i, item in enumerate(run.frames) if item["id"] == frame), None)
    if index is None:
        raise HTTPException(404, "이 실행에 해당 저장 시각이 없습니다.")
    return index


def parse_bbox(text):
    try:
        bounds = [float(v) for v in text.split(",")]
    except ValueError as exc:
        raise HTTPException(422, "bbox는 서경,남위,동경,북위 숫자 네 개입니다.") from exc
    if len(bounds) != 4 or not (126.6 <= bounds[0] < bounds[2] <= 127.3 and 37.3 <= bounds[1] < bounds[3] <= 37.8):
        raise HTTPException(422, "bbox는 서울 주변(126.6~127.3°E, 37.3~37.8°N)의 유효한 범위여야 합니다.")
    return bounds


def bbox_mask(run, bounds):
    try:
        mask = analysis.bbox_mask(run, bounds)
    except analysis.AnalysisError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not mask.any():
        raise HTTPException(409, "선택 영역에 이 실행의 유효 격자가 없습니다.")
    return mask


Level = Literal["district", "dong", "seoul"]
Threshold = Annotated[float, Query(ge=0.001, le=5)]
RegionCode = Annotated[str | None, Query(pattern=r"^[0-9]{5,10}$")]


def mask_row(run, mask, when, threshold, label):
    depth = run.maximum() if when == "event_maximum" else run.depth(when)
    values = np.asarray(depth)[mask]
    cells = int(mask.sum())
    flooded = int((values >= threshold).sum())
    if not cells:
        raise analysis.AnalysisError("선택 영역에 계산 범위 안의 서울 격자가 없습니다.")
    gauges = np.bincount(run.gauge_map()[mask], minlength=len(run.info["gauges"]))
    rain = (np.sum([f["rain_interval_mm"] for f in run.frames], axis=0) if when == "event_maximum"
            else np.asarray(run.frames[when]["rain_interval_mm"]))
    rate, source = run.drainage()
    return {"code": "", "name": label, "district_code": "", "district_name": "", "cells": cells, "coverage": None,
            "max_depth_m": regions.value(values.max()), "mean_depth_m": regions.value(values.mean()),
            "flooded_area_m2": flooded * analysis.CELL_AREA_M2, "flooded_share": regions.value(flooded / cells),
            "rain_mm": regions.value(np.dot(gauges, rain) / cells), "drainage_mean_mm_h": regions.value(rate[mask].mean()),
            "pump_limited_share": regions.value((source[mask] == drainage.PUMP).mean(), 3)}


def stats_table(run, level, frame, threshold, district, bbox):
    when = resolve_frame(run, frame)
    try:
        if bbox or level == "seoul":
            mask = bbox_mask(run, parse_bbox(bbox)) if bbox else run.seoul
            table = {"level": "bbox" if bbox else level, "threshold_m": threshold, "basis": analysis.frame_basis(run, when),
                     "rain_basis": "사건 누적 강우" if when == "event_maximum" else "10분 강우",
                     "rows": [mask_row(run, mask, when, threshold, "선택 영역" if bbox else "서울시")]}
        else:
            table = analysis.region_table(run, level, when, threshold, district)
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except analysis.AnalysisError as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        release(run)
    return when, table


def covers_seoul(bounds, tolerance=1e-5):
    seoul = analysis.PRESETS["seoul"][1]
    return (bounds[0] <= seoul[0] + tolerance and bounds[1] <= seoul[1] + tolerance
            and bounds[2] >= seoul[2] - tolerance and bounds[3] >= seoul[3] - tolerance)


@app.get("/api/runs/{run_id}/region-stats")
def region_stats(run_id: str, level: Level = "district", frame: str | None = None, threshold: Threshold = 0.05,
                 district: RegionCode = None, bbox: str | None = None):
    run = open_run(run_id)
    _, table = stats_table(run, level, frame, threshold, district, bbox)
    return {"run_id": run.id, "run_label": run.label(), "source": regions.SOURCE, **table,
            "partial_run": not covers_seoul(run.info["map"]["bounds"]),
            "note": "계산 범위와 2025년 서울 경계 안에 중심이 있는 셀을 집계합니다. 구와 동의 배정에는 2022년 행정동 경계를 사용합니다."}


def series_payload(run, level, code, threshold, bbox):
    if bbox:
        values = analysis.mask_series(run, bbox_mask(run, parse_bbox(bbox)), threshold)
        return {"label": "선택 영역", "code": "", "level": "bbox", "values": values, "threshold_m": threshold}
    if level == "seoul":
        return {"label": "서울시", "code": "", "level": level, "values": analysis.mask_series(run, run.seoul, threshold),
                "threshold_m": threshold, "cells": int(run.seoul.sum())}
    if not code:
        raise HTTPException(422, "지역 코드(code) 또는 bbox가 필요합니다.")
    try:
        i, item = regions.catalog().get(level, code)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    table = analysis.region_series(run, threshold)[level]
    if not table["cells"][i]:
        raise HTTPException(409, "이 행정구역은 이 실행의 계산 범위 밖입니다.")
    label = item["name"] if level == "district" else f"{item['district_name']} {item['name']}"
    values = {key: [regions.value(v) for v in table[key][:, i]]
              for key in ("max_depth_m", "mean_depth_m", "flooded_area_m2", "flooded_share", "rain_mm")}
    return {"label": label, "code": code, "level": level, "values": values, "threshold_m": threshold,
            "cells": int(table["cells"][i]), "coverage": analysis.coverage(int(table["cells"][i]), item["area_m2"])}


@app.get("/api/runs/{run_id}/region-series")
def region_series(run_id: str, level: Level = "district", code: RegionCode = None, threshold: Threshold = 0.05,
                  bbox: str | None = None):
    run = open_run(run_id)
    try:
        series = series_payload(run, level, code, threshold, bbox)
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except analysis.AnalysisError as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        release(run)
    return {"run_id": run.id, **series, "frame_ids": [f["id"] for f in run.frames], "times": run.times,
            "units": {"max_depth_m": "m", "mean_depth_m": "m", "flooded_area_m2": "m2", "flooded_share": "ratio", "rain_mm": "mm"},
            "note": "10분 저장 시각의 값이며 저장 시각 사이는 보간하지 않습니다."}


def attachment(content, name, media_type):
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@app.get("/api/runs/{run_id}/export")
def export_run(run_id: str, format: Literal["csv", "geotiff", "geojson", "png"],
               kind: Literal["region-stats", "region-series", "depth"] = "region-stats",
               level: Level = "district", frame: str | None = None, threshold: Threshold = 0.05,
               code: RegionCode = None, district: RegionCode = None, bbox: str | None = None):
    run = open_run(run_id)
    try:
        when = resolve_frame(run, frame)
        tag = "event-max" if when == "event_maximum" else run.frames[when]["id"][-5:]
        if format == "csv" and kind == "region-series":
            series = series_payload(run, level, code, threshold, bbox)
            return attachment(exports.series_csv(run, series), exports.filename(run, level, code or "bbox", "series", suffix="csv"),
                              "text/csv; charset=utf-8")
        if format == "csv":
            _, table = stats_table(run, level, frame, threshold, district, bbox)
            return attachment(exports.stats_csv(run, table), exports.filename(run, "bbox" if bbox else level, district, "stats", tag, suffix="csv"),
                              "text/csv; charset=utf-8")
        basis = analysis.frame_basis(run, when)
        if format == "geojson":
            _, table = stats_table(run, level, frame, threshold, None if code else district, bbox)
            if bbox:
                content = exports.bbox_geojson(run, parse_bbox(bbox), table["rows"][0], basis, threshold)
            elif level == "seoul":
                content = exports.geojson(run, observed.seoul_administrative_boundary()["features"][0]["geometry"],
                                          table["rows"][0], basis, threshold)
            else:
                row = next((r for r in table["rows"] if r["code"] == code), None)
                if row is None:
                    raise HTTPException(422, "내보낼 행정구역 코드(code)를 지정해 주세요.")
                content = exports.region_geojson(run, level, row, basis, threshold)
            return attachment(content, exports.filename(run, level if code else "bbox", code, tag, suffix="geojson"), "application/geo+json")
        depth = run.maximum() if when == "event_maximum" else run.depth(when)
        mask, label = run.seoul, "서울시"
        if bbox:
            mask, label = bbox_mask(run, parse_bbox(bbox)), "선택 영역"
        elif code and level in regions.LEVELS:
            mask = regions.region_mask(run, level, code)
            label = regions.catalog().get(level, code)[1]["name"]
        if not mask.any():
            raise HTTPException(409, "선택한 지역은 이 실행의 계산 범위 밖입니다.")
        if format == "png":
            title = f"{label} 모의 수심"
            return attachment(exports.depth_png(run, depth, basis, title, mask),
                              exports.filename(run, "depth", tag, suffix="png"), "image/png")
        return attachment(exports.geotiff(run, depth, basis, mask, label),
                          exports.filename(run, "depth", code or ("bbox" if bbox else "all"), tag, suffix="tif"), "image/tiff")
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except analysis.AnalysisError as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        release(run)


# What-if experiments and Solar research ----------------------------------------------------------

class WhatIfBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str = Field(pattern=r"^([0-9a-f]{32}_[0-9]{5}|current)$")
    horizon_minutes: int = Field(ge=10, le=whatif.MAX_HORIZON_MINUTES)
    rainfall_policy: Literal["no_rain", "continue_current"]
    rain_scale: float = Field(default=1, ge=0, le=3, allow_inf_nan=False)
    drainage_scale: float = Field(default=1, gt=0, le=1, allow_inf_nan=False)


def what_if_or_503():
    if app.state.what_if is None:
        raise HTTPException(503, app.state.startup_error or "What-if runs need the native engine in WSL or Linux.")
    return app.state.what_if


def current_snapshot():
    state = app.state.simulations.state() if app.state.simulations else {}
    if not state.get("latest_frame_id"):
        raise HTTPException(409, "No completed interval of a running simulation to branch from.")
    return state["latest_frame_id"]


@app.post("/api/what-if")
def start_what_if(body: WhatIfBody):
    jobs = what_if_or_503()
    values = body.model_dump()
    if values["snapshot_id"] == "current":
        values["snapshot_id"] = current_snapshot()
    try:
        return jobs.submit(whatif.WhatIfRequest(**values)).state(full=False)
    except whatif.WhatIfError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/what-if/compare")
def compare_what_if(baseline: Annotated[str, Query(pattern=r"^[0-9a-f]{32}$")],
                    scenario: Annotated[str, Query(pattern=r"^[0-9a-f]{32}$")]):
    try:
        return what_if_or_503().compare(baseline, scenario)
    except whatif.WhatIfError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/what-if/{experiment_id}")
def what_if_state(experiment_id: str):
    state = what_if_or_503().get(experiment_id)
    if state is None:
        raise HTTPException(404, "What-if experiment not found.")
    return state


@app.post("/api/what-if/{experiment_id}/cancel")
def cancel_what_if(experiment_id: str):
    state = what_if_or_503().cancel(experiment_id)
    if state is None:
        raise HTTPException(404, "What-if experiment not found.")
    return state


class ResearchContext(BaseModel):
    model_config = ConfigDict(extra="ignore")

    run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    frame_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}_[0-9]{5}$")


class ResearchBody(BaseModel):
    goal: str | None = Field(default=None, max_length=500)
    context: ResearchContext = ResearchContext()


class AutoBody(BaseModel):
    enabled: bool


def research_or_503():
    if app.state.research is None:
        raise HTTPException(503, app.state.startup_error or "Solar research needs the native engine in WSL or Linux.")
    return app.state.research


@app.post("/api/research")
def start_research(body: ResearchBody):
    desk = research_or_503()
    if not agent.solar_key():
        raise HTTPException(503, "Set UPSTAGE_API_KEY and restart the server.")
    try:
        return desk.start((body.goal or "").strip() or None, body.context.model_dump(exclude_none=True))
    except research.ResearchBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except research.ResearchError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/research/current")
def current_research():
    desk = research_or_503()
    return {"session": desk.current(), "auto": desk.auto_state()}


@app.get("/api/research/history")
def research_history():
    return research_or_503().recent()


@app.post("/api/research/auto")
def set_auto_research(body: AutoBody):
    return research_or_503().set_auto(body.enabled)


@app.get("/api/research/{session_id}")
def research_state(session_id: str):
    state = research_or_503().get(session_id)
    if state is None:
        raise HTTPException(404, "Research session not found.")
    return state


@app.post("/api/research/{session_id}/cancel")
def cancel_research(session_id: str):
    state = research_or_503().cancel(session_id)
    if state is None:
        raise HTTPException(404, "Research session not found.")
    return state


def main():
    load_dotenv(ROOT / ".env")
    log_format = "%(asctime)s %(levelname)s %(name)s %(message)s"
    logging.basicConfig(level=logging.INFO, format=log_format)
    log_dir = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve() / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = logging.FileHandler(log_dir / "antiflood.log", encoding="utf-8")
        log_file.setFormatter(logging.Formatter(log_format))
        LOG.addHandler(log_file)
    except OSError:
        LOG.warning("Cannot write the application log. Logging to the terminal.")
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("ANTIFLOOD_PORT", "8000")))


if __name__ == "__main__":
    main()
