"""Serve the local SFINCS dashboard and static map tiles."""

from contextlib import asynccontextmanager
from functools import lru_cache
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from . import observed, regions
from .data import ROOT, DEFAULT_BOUNDS, dataset_dir, dem_paths
from .frames import MapRasters
from .rainfall import RainfallArchive
from .sfincs_v2.dashboard_api import LiveSimulation, router as sfincs_router

LOG = logging.getLogger("antiflood")
WEB = ROOT / "web"
TILE_HEADERS = {"Cache-Control": "public, max-age=86400"}


@asynccontextmanager
async def lifespan(app):
    load_dotenv(ROOT / ".env")
    output = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")).resolve()
    app.state.dataset = dataset_dir()
    app.state.sfincs_live = LiveSimulation(output, app.state.dataset)
    app.state.rasters = MapRasters(app.state.dataset)
    app.state.startup_error = None
    try:
        RainfallArchive(app.state.dataset)
        if len(dem_paths(app.state.dataset)) != 2 or not app.state.sfincs_live.static.joinpath("manifest.json").is_file():
            raise ValueError("Missing terrain or SFINCS model. See docs/RUNNING.md.")
    except (ValueError, KeyError, OSError) as exc:
        app.state.startup_error = str(exc)
    try:
        yield
    finally:
        app.state.sfincs_live.close()
        twin_static.cache_clear()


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
    live = state.sfincs_live
    ready = live.available and not state.startup_error
    return {
        "status": "ok" if ready else "unavailable",
        "application": "antiflood",
        "engine": "SFINCS",
        "engine_ready": live.available,
        "data_ready": not state.startup_error,
        "stream_ready": ready,
        "replay_ready": bool(next(live.saved(), None)),
        "map_ready": (WEB / "vendor/maplibre-gl.mjs").is_file(),
        "regions_ready": regions.PROCESSED_PATH.is_file(),
        "error": state.startup_error or (None if ready else "Check the SFINCS library and model."),
    }


@app.get("/api/map")
def map_metadata():
    metadata = {"bounds": DEFAULT_BOUNDS}
    if regions.PROCESSED_PATH.is_file():
        # Use the same names and label points as the administrative area catalog.
        metadata["labels"] = {
            level: [(item["name"], item["center"]) for item in items]
            for level, items in regions.catalog().items.items()
        }
        metadata["attribution"] = regions.SOURCE["attribution"]
    return metadata


@app.get("/api/map/seoul")
def seoul_boundary():
    return observed.seoul_administrative_boundary()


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


@lru_cache(maxsize=1)
def twin_static():
    from .sfincs_v2 import twin

    return twin.StaticLayers(app.state.dataset)


def tile_index(z, x, y):
    if not 0 <= z <= 18 or not 0 <= x < 2 ** z or not 0 <= y < 2 ** z:
        raise HTTPException(404, "타일을 찾을 수 없습니다.")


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
