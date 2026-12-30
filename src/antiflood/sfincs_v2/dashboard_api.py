"""Local live controls and read-only SFINCS dashboard data."""

from functools import lru_cache
import hashlib
import os
import logging
import signal
import subprocess
import sys
from datetime import datetime
from threading import Lock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from .. import regions
from ..data import ROOT
from ..experiment_windows import load_config
from .briefing import DERIVED, BriefingCursor, read_briefing
from .config import INTERVAL_S
from .dashboard import (BUILTIN, archive_change, archive_frame, archive_index, frame_grid, read_analysis,
                        dong_history, new_flood_count, read_events, read_json)
from .model_view import ModelView
from .xmi import library_path

router = APIRouter(prefix="/api/sfincs")
LOG = logging.getLogger(__name__)
IMMUTABLE = {"Cache-Control": "private, max-age=86400, immutable"}

# This is a separate, recorded experiment. Never substitute it for a live result
# or infer a match just because a new run uses the same rainfall window.
SOLAR_SAMPLE = ROOT / "docs/results/sfincs-v2/solar-linked-live.ndjson"
SAMPLE_INPUTS = {
    "analysis.ndjson": "8ed6d703d3ddbebb1b4ef9f7087375f3ec1cbca52841de16f14670d75cf89980",
    "analysis-regions.json": "be397aae8000816255a85ee983c6ab99b74e14c74ffd86be244fa2388ef81795",
}


@lru_cache(maxsize=8)
def sample_digest(path, size, modified_ns):
    # Include file metadata in the key so replacing an archive invalidates its cached result.
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def has_solar_sample(directory):
    if directory.name not in BUILTIN or not SOLAR_SAMPLE.is_file():
        return False
    try:
        for name, expected in SAMPLE_INPUTS.items():
            path = directory / name
            stat = path.stat()
            if sample_digest(path, stat.st_size, stat.st_mtime_ns) != expected:
                return False
    except OSError:
        return False
    return True


def windows():
    return [{"id": item["id"], "title": item["title"], "start": item["start_kst"], "end": item["end_exclusive_kst"]}
            for item in load_config()["windows"]]


class LiveSimulation:
    def __init__(self, output, dataset):
        self.runs = output / "runs"
        self.static = dataset / "processed/sfincs_v2/seoul_final"
        self.model = ModelView(dataset)
        self.briefing_cursor = BriefingCursor()
        self.lock = Lock()
        self.process = self.directory = self.window = None
        completed = (path for path in self.runs.glob("dashboard-*")
                     if (path / "dashboard/index.json").is_file())
        self.directory = max(completed, key=lambda path: path.stat().st_mtime, default=None)
        if self.directory and (self.directory / "run_manifest.json").is_file():
            self.window = read_json(self.directory / "run_manifest.json")["window"]

    @property
    def available(self):
        if os.name != "posix" or not (self.static / "manifest.json").is_file():
            return False
        try:
            library_path()
        except FileNotFoundError:
            return False
        return True

    def start(self, window):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                raise HTTPException(409, "A simulation is already running.")
            if not self.available:
                raise HTTPException(503, "Start AntiFlood in WSL with the frozen SFINCS model and library installed.")
            directory = self.runs / f"dashboard-{uuid4().hex}"
            directory.mkdir(parents=True)
            with (directory / "dashboard.log").open("wb") as output:
                self.process = subprocess.Popen(
                    [sys.executable, "-m", "antiflood.sfincs_v2.dashboard", str(self.static), str(directory), window],
                    cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                )
            self.directory, self.window = directory, window
            return self.state()

    def state(self):
        if self.directory is None:
            return {"status": "idle"}
        directory = self.directory
        index = directory / "dashboard/index.json"
        results = read_json(index) if index.is_file() else {"frames": [], "total": None}
        frames = results["frames"]
        if self.process is not None and self.process.poll() is None:
            status = ("stopping" if (directory / "stop-requested").is_file()
                      else "paused" if (directory / "pause-requested").is_file() else "running")
        elif self.process is None and not (directory / "run_manifest.json").is_file():
            status = "interrupted"
        elif (directory / "run_manifest.json").is_file():
            status = read_json(directory / "status.json")["state"]
        else:
            status = "failed"
        return {"status": status, "id": directory.name, "window": self.window, "total": results["total"],
                "done": len(frames), "frame": {**frames[-1], "index": len(frames) - 1} if frames else None}

    def stop(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                (self.directory / "stop-requested").touch()
            return self.state()

    def pause(self, paused):
        """Hold the SFINCS loop before its next interval; the bounded queue then stops the producer."""
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                flag = self.directory / "pause-requested"
                flag.touch() if paused else flag.unlink(missing_ok=True)
            return self.state()

    def close(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def saved(self):
        for run_id, title in BUILTIN.items():
            directory = self.runs / run_id
            if (directory / "run_manifest.json").is_file() and (directory / "frames.nc").is_file():
                run = read_json(directory / "run_manifest.json")
                duration = datetime.fromisoformat(run["end"]) - datetime.fromisoformat(run["tref"])
                if (not run["stopped"] and run["window"] == "extreme"
                        and run["intervals_completed"] * INTERVAL_S == duration.total_seconds()):
                    yield {"id": run_id, "title": title}
        titles = {item["id"]: item["title"] for item in windows()}
        for directory in sorted(self.runs.glob("dashboard-*"), key=lambda p: p.stat().st_mtime, reverse=True):
            manifest = directory / "run_manifest.json"
            status = directory / "status.json"
            if manifest.is_file() and status.is_file() and read_json(status)["state"] == "completed":
                run = read_json(manifest)
                yield {"id": directory.name, "title": titles.get(run["window"], run["window"]),
                       "created": run["created_utc"]}


def live(request):
    return request.app.state.sfincs_live


@router.get("/setup")
def setup(request: Request):
    grid = frame_grid(request.app.state.dataset) if (live(request).static / "manifest.json").is_file() else None
    return {"windows": windows(), "available": live(request).available,
            "map": grid.display_metadata() if grid else None}


class StartRequest(BaseModel):
    window: str


@router.post("/live")
def start(request: Request, body: StartRequest):
    if body.window not in {item["id"] for item in windows()}:
        raise HTTPException(422, "Choose a rainfall scenario.")
    return live(request).start(body.window)


@router.get("/live")
def state(request: Request):
    simulation = live(request)
    with simulation.lock:
        return simulation.state()


@router.post("/live/stop")
def stop(request: Request):
    return live(request).stop()


@router.post("/live/pause")
def pause(request: Request):
    return live(request).pause(True)


@router.post("/live/resume")
def resume(request: Request):
    return live(request).pause(False)


@router.get("/replay")
def saved_runs(request: Request):
    simulation = live(request)
    runs = []
    for run in simulation.saved():
        directory = simulation.runs / run["id"]
        runs.append({**run, "solar_sample": has_solar_sample(directory),
                     "has_briefing": any((directory / name).is_file() for name in (DERIVED, "briefing.ndjson"))})
    return runs


@router.get("/model")
def model(request: Request):
    return live(request).model.available()


@router.get("/dong/{code}")
def dong(code: str):
    """Use the same 2022 polygon and code as the 30 m cell assignment."""
    try:
        geometry = regions.catalog().geometry("dong", code)
    except KeyError as exc:
        raise HTTPException(404, "Unknown administrative dong.") from exc
    return {"type": "Feature", "geometry": geometry,
            "properties": {"code": code, "source": regions.SOURCE["attribution"]}}


@router.get("/dong")
def dong_at(request: Request, lon: float, lat: float):
    """Return the same boundary as the region list, or null outside the city mask."""
    if not (-180 <= lon <= 180 and -85 <= lat <= 85):
        raise HTTPException(422, "Choose a location on the map.")
    if not (live(request).static / "manifest.json").is_file():
        raise HTTPException(503, "The Seoul grid is unavailable.")
    code = frame_grid(request.app.state.dataset).dong_at(lon, lat)
    return dong(code) if code is not None else None


@router.get("/model/point")
def model_point(request: Request, lon: float, lat: float, layers: str):
    if not (-180 <= lon <= 180 and -85 <= lat <= 85):
        raise HTTPException(422, "Choose a location on the map.")
    model_view = live(request).model
    return model_view.point(lon, lat, set(layers.split(",")) & model_view.files.keys())


@router.get("/model/features/{layer}")
def model_features(request: Request, layer: Literal["gauges", "pumps", "zones", "river"]):
    model_view = live(request).model
    if not model_view.available()[layer]:
        raise HTTPException(404, "This layer is unavailable.")
    return model_view.features(layer)


@router.get("/model/tiles/{layer}/{z}/{x}/{y}.png")
def model_tile(request: Request, layer: Literal["roads", "land", "capacity", "waterways"], z: int, x: int, y: int):
    model_view = live(request).model
    if not (0 <= z <= 17 and 0 <= x < 2 ** z and 0 <= y < 2 ** z and model_view.available()[layer]):
        raise HTTPException(404, "This tile is unavailable.")
    return Response(model_view.raster_tile(layer, z, x, y), media_type="image/png", headers=IMMUTABLE)


def run_directory(request, run_id, source):
    simulation = live(request)
    if source == "live":
        directory = simulation.directory
        if directory is not None and directory.name == run_id:
            return directory
    elif any(run["id"] == run_id for run in simulation.saved()):
        return simulation.runs / run_id
    raise HTTPException(404, "Simulation result is unavailable.")


def saved_index(directory, *, replay=True):
    """Keep absolute interval IDs for file and analysis lookups. Replay only shows the event."""
    display = directory / "dashboard/index.json"
    try:
        if display.is_file():
            frames = read_json(display)["frames"]
            if not replay:
                return frames
            if frames and "scope" not in frames[0]:
                # Pre-review dashboards have a different mask. Regenerate from the archived fractions.
                if (directory / "frames.nc").is_file():
                    frames = [{**entry, "regenerated": True} for _, _, _, entry in archive_index(directory)]
                else:
                    frames = [{**entry, "interval": i} for i, entry in enumerate(frames)]
        else:
            frames = [entry for _, _, _, entry in archive_index(directory)]
        return [entry for entry in frames if not entry["spinup"]]
    except (OSError, ValueError, KeyError) as exc:
        LOG.exception("Cannot read saved SFINCS result %s", directory.name)
        raise HTTPException(422, "This simulation result could not be read.") from exc


@router.get("/replay/{run_id}")
def replay(request: Request, run_id: str):
    return saved_index(run_directory(request, run_id, "replay"))


def published_frame(request, run_id):
    current = state(request)
    if current.get("id") != run_id or not current.get("frame"):
        raise HTTPException(404, "No published frame yet.")
    return current["frame"]


def visible_time(request, run_id, source, until):
    if source == "live":
        published = published_frame(request, run_id)["time"]
        if until is None or datetime.fromisoformat(until) > datetime.fromisoformat(published):
            return published
    return until


@router.get("/{source}/{run_id}/events")
def events(request: Request, source: Literal["live", "replay"], run_id: str, until: str | None = None):
    """Standing query events (newest last); Replay passes the shown interval's end so later events stay hidden."""
    try:
        directory = run_directory(request, run_id, source)
        return read_events(directory, visible_time(request, run_id, source, until))
    except ValueError as exc:
        raise HTTPException(422, "Give the time as an ISO 8601 timestamp.") from exc


@router.get("/{source}/{run_id}/briefing")
def briefing(request: Request, source: Literal["live", "replay"], run_id: str, until: str | None = None,
             solar_sample: bool = False):
    """Checked Solar situation items, the latest outlook and recent detected changes up to the shown interval."""
    try:
        directory = run_directory(request, run_id, source)
        if solar_sample:
            if source != "replay" or not until or not has_solar_sample(directory):
                raise HTTPException(404, "No matching Solar experiment for this frame.")
            limit = datetime.fromisoformat(until)
            if limit.tzinfo is None:
                raise ValueError("Missing UTC offset")
            notices = BriefingCursor().read(SOLAR_SAMPLE, limit, 6)[-1]
            if not notices or datetime.fromisoformat(notices["time"]) != limit:
                raise HTTPException(404, "No Solar experiment at this interval.")
            return {"notices": notices, "pending": False, "solar_sample": True}
        until = visible_time(request, run_id, source, until)
        data = read_briefing(directory, until, cursor=live(request).briefing_cursor)
        if source == "replay":
            data["derived"] = (directory / DERIVED).is_file()
        if "notices" in data:
            # A prepared alert view already contains the evidence needed for display.
            return {"notices": data["notices"], "pending": source == "live" and data["pending"],
                    "derived": data.get("derived", False)}
        return data
    except ValueError as exc:
        raise HTTPException(422, "Give the time as an ISO 8601 timestamp.") from exc


@router.get("/{source}/{run_id}/analysis")
def analysis(request: Request, source: Literal["live", "replay"], run_id: str, interval: int | None = None):
    """One absolute interval, including the warm-up offset, for regional drill-down."""
    directory = run_directory(request, run_id, source)
    if source == "live":
        latest = published_frame(request, run_id)["index"]
        if interval is None:
            interval = latest
        elif interval > latest:
            raise HTTPException(404, "This interval has not been published yet.")
    result = read_analysis(directory, interval)
    if result is None:
        raise HTTPException(404, "No regional analysis for this interval.")
    if not result.get("spinup") and "time" in result:
        result["new_flood_events"] = new_flood_count(directory, result["interval"], result["time"])
    return result


@router.get("/{source}/{run_id}/history")
def history(request: Request, source: Literal["live", "replay"], run_id: str, interval: int, code: str):
    directory = run_directory(request, run_id, source)
    if source == "live" and interval > published_frame(request, run_id)["index"]:
        raise HTTPException(404, "This interval has not been published yet.")
    result = dong_history(directory, interval, code)
    if result is None:
        raise HTTPException(404, "No matching neighborhood history.")
    return result


@router.get("/{source}/{run_id}/{index}/{asset}")
def frame(request: Request, source: Literal["live", "replay"], run_id: str, index: int,
          asset: Literal["frame", "depth.png", "change.png", "rain.png"]):
    directory = run_directory(request, run_id, source)
    display = directory / "dashboard/index.json"
    if source == "live" and not display.is_file():
        raise HTTPException(404, "The interval is still being calculated.")
    frames = saved_index(directory, replay=source == "replay")
    if not 0 <= index < len(frames):
        raise HTTPException(404, "This interval is unavailable.")
    number = frames[index]["interval"]
    if asset == "change.png" and not (number and frames[index].get("scope")):
        raise HTTPException(404, "No previous frame for comparison.")
    if display.is_file() and not frames[index].get("regenerated"):
        if asset == "frame":
            return frames[index]
        return FileResponse(display.parent / f"{number}-{asset}", media_type="image/png", headers=IMMUTABLE)
    try:
        if asset == "change.png":
            image = archive_change(directory, request.app.state.dataset, number)
            return Response(image, media_type="image/png", headers=IMMUTABLE)
        entry, depth, rain = archive_frame(directory, request.app.state.dataset, number)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        LOG.exception("Cannot read SFINCS frame %s/%d", run_id, index)
        raise HTTPException(422, "This interval could not be read.") from exc
    if asset == "frame":
        return entry
    return Response(depth if asset == "depth.png" else rain, media_type="image/png", headers=IMMUTABLE)
