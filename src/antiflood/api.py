"""Run the local API and serve the static MapLibre dashboard."""

from contextlib import asynccontextmanager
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

from . import agent, analysis, drainage, history, observed
from .data import ROOT, SEOUL_CRS, dataset_dir, load_gauges, load_grid, load_scenarios, DEFAULT_BOUNDS, MAX_CELLS, dem_paths
from .frames import MapRasters, array_png
from .replay import Replay, ReplayConflict, gauge_list
from .simulation import NativeEngine
from .tiles import TileGrid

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
    app.state.replay = app.state.rasters = app.state.preview_grid = None
    app.state.catalog = []
    errors = []
    engine = None
    try:
        engine = NativeEngine()
    except (OSError, AttributeError) as exc:
        LOG.exception("Native engine is unavailable")
        errors.append(f"계산 엔진을 불러오지 못했습니다. README의 빌드와 실행 경로를 확인해 주세요. ({exc})")
    app.state.engine = engine
    app.state.engine_ready = engine is not None
    try:
        dataset = dataset_dir()
        grid = load_grid(dataset)
        app.state.rasters = MapRasters(grid, dataset)
        gauges, gauge_map = load_gauges(dataset, grid)
        app.state.catalog = load_scenarios(dataset, gauges)
        app.state.gauges = gauge_list(gauges)
        app.state.preview_grid = grid
        threads = int(os.getenv("ANTIFLOOD_THREADS", "4"))
        wait = frame_wait()
        if not 1 <= threads <= 64 or not 0 <= wait <= 10:
            raise ValueError("스레드 수는 1~64, 결과 표시 대기는 0~10초로 지정해 주세요.")
        if engine is not None:
            app.state.replay = Replay(
                grid, TileGrid(grid), engine, gauge_map, gauges, app.state.catalog,
                app.state.rasters, app.state.frame_root, threads, wait,
            )
    except (OSError, ValueError, KeyError, StopIteration, BadZipFile, shapefile.ShapefileException) as exc:
        LOG.exception("Input or configuration could not be loaded")
        errors.append(f"지형, 강우 또는 실행 설정을 읽을 수 없습니다. README의 데이터 준비를 확인해 주세요. ({exc})")
    app.state.startup_error = " ".join(errors) or None
    try:
        yield
    finally:
        if app.state.replay:
            app.state.replay.command("reset")


def frame_wait():
    # Optional pause between published frames for demonstrations; computation itself never waits.
    return float(os.getenv("ANTIFLOOD_FRAME_WAIT", "0"))


app = FastAPI(title="Anti-Flood", lifespan=lifespan)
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
        "replay_ready": state.replay is not None,
        "map_ready": (WEB / "vendor/maplibre-gl.mjs").is_file(),
        "agent_ready": bool(agent.solar_key()),
        "error": state.startup_error,
    }


@app.get("/api/scenarios")
def scenarios():
    return [scenario.summary() for scenario in app.state.catalog]


def replay_or_503():
    if app.state.replay is None:
        raise HTTPException(503, app.state.startup_error or "계산을 시작할 수 없습니다.")
    return app.state.replay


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
    return {
        "drain_mm_h": round(value, 2),
        "drain_source": drainage.CLASS_NAMES[kind],
        "basis": drainage.explain(app.state.dataset, x[0], y[0], round(value, 2), kind),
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


class StartRequest(RunSettings):
    scenario_id: str
    mode: Literal["compare", "reference", "optimized"] = "compare"


def prepare_region(settings):
    grid = load_grid(app.state.dataset, bounds=settings.bounds, drain_mm_h=settings.drain_mm_h,
                     boundary=settings.boundary, use_drain_raster=False, drainage=settings.drainage)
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
                "estimated_memory_mb":round(grid.valid.size * 160 / 1_000_000),
                "warning":"넓은 영역은 계산과 결과 저장에 더 오래 걸립니다." if grid.valid.size > 200_000 else None}
    except (ValueError, OSError, KeyError, StopIteration) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/simulation/start")
def start(body: StartRequest):
    if app.state.engine is None:
        raise HTTPException(503, app.state.startup_error)
    with app.state.configuration_lock:
        previous = app.state.replay
        if previous and previous.state()["status"] in ("running", "paused"):
            raise HTTPException(409, "진행 중인 실행을 먼저 초기화해 주세요.")
        try:
            grid, gauges, mapping, catalog = prepare_region(body)
            if body.scenario_id not in {item.id for item in catalog}:
                raise ValueError("선택 영역의 강우 시나리오를 다시 확인해 주세요.")
            rasters = MapRasters(grid, app.state.dataset)
            replay = Replay(grid, TileGrid(grid), app.state.engine, mapping, gauges, catalog,
                            rasters, app.state.frame_root, body.threads,
                            frame_wait())
            replay.settings = RunSettings(**body.model_dump(exclude={"scenario_id", "mode"})).model_dump(mode="json")
            replay.mode = body.mode
            app.state.replay = replay
            return replay.command("start", body.scenario_id)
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


def perform(operation, scenario_id=None):
    try:
        with app.state.configuration_lock:
            return replay_or_503().command(operation, scenario_id)
    except ReplayConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/simulation/state")
def simulation_state():
    if app.state.replay:
        return app.state.replay.state()
    return {
        "status": "error" if app.state.startup_error else "idle",
        "error": app.state.startup_error, "frame_count": 0,
    }


@app.get("/api/simulation/frames")
def simulation_frames(offset: Annotated[int, Query(ge=0)] = 0):
    return replay_or_503().list_frames(offset)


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
    frame = json.loads((directory / f"{stem}.json").read_text(encoding="utf8"))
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
    return point


@app.get("/api/runs")
def runs():
    result = []
    for path in sorted(app.state.frame_root.glob("*/run.json"), key=lambda p:p.stat().st_mtime, reverse=True):
        try:
            info = json.loads(path.read_text(encoding="utf8"))
            result.append({"id":path.parent.name, "scenario":info["scenario"], "settings":info.get("settings"),
                           "map":info["map"], "status":info.get("status", "archived"),
                           "frame_count":history.frame_count(path.parent),
                           "mode":info.get("mode"), "reference_id":info.get("reference_id")})
        except (ValueError, OSError, KeyError):
            continue
    return result


@app.get("/api/runs/{run_id}")
def saved_run(run_id: str):
    try:
        info, frames = history.read_run(app.state.frame_root, run_id)
        live = app.state.replay.state() if app.state.replay else {}
        status = live.get("status") if live.get("run_id") == run_id else info.get("status", "archived")
        if status in ("running", "paused") and live.get("run_id") != run_id:
            status = "interrupted"
        reference_id = info.get("reference_id")
        reference = None
        if reference_id:
            reference_dir = history.run_directory(app.state.frame_root, reference_id)
            reference = json.loads((reference_dir / "run.json").read_text(encoding="utf8"))
        return {**info, "id":run_id, "status":status, "frames":frames, "reference":reference}
    except (FileNotFoundError, ValueError, KeyError) as exc:
        raise HTTPException(404, "저장된 실행을 읽을 수 없습니다.") from exc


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
    layer: Literal["depth", "blocks", "difference", "observed", "drainage"] | None = None
    view: Literal["single", "compare"] | None = None


class AnalysisRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=500)
    context: AnalysisContext = AnalysisContext()


@app.post("/api/agent/analyses")
def start_analysis(body: AnalysisRequest):
    if not agent.solar_key():
        raise HTTPException(503, "UPSTAGE_API_KEY를 설정하고 서버를 다시 실행해 주세요.")
    goal = body.goal.strip()
    if not goal:
        raise HTTPException(422, "분석 목표를 입력해 주세요.")
    context = body.context.model_dump(exclude_none=True)
    run_id = context.pop("run_id", None) or (app.state.replay.state().get("run_id") if app.state.replay else None)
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
        LOG.warning("Cannot write the replay log. Logging to the terminal.")
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("ANTIFLOOD_PORT", "8000")))


if __name__ == "__main__":
    main()
