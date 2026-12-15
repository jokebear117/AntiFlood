"""Local live controls and read-only SFINCS dashboard data."""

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

from ..data import ROOT
from ..experiment_windows import load_config
from .briefing import BriefingCursor, read_briefing
from .config import INTERVAL_S
from .dashboard import BUILTIN, archive_frame, archive_index, frame_grid, read_analysis, read_events, read_json
from .model_view import ModelView
from .xmi import library_path

router = APIRouter(prefix="/api/sfincs")
LOG = logging.getLogger(__name__)
IMMUTABLE = {"Cache-Control": "private, max-age=86400, immutable"}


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
    return list(live(request).saved())


@router.get("/model")
def model(request: Request):
    return live(request).model.available()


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


def saved_index(directory):
    display = directory / "dashboard/index.json"
    if display.is_file():
        return read_json(display)["frames"]
    try:
        # Leave pre-event model warm-up out of the original research replay.
        return [entry for _, _, _, entry in archive_index(directory) if not entry["spinup"]]
    except (OSError, ValueError, KeyError) as exc:
        LOG.exception("Cannot read saved SFINCS result %s", directory.name)
        raise HTTPException(422, "This simulation result could not be read.") from exc


@router.get("/replay/{run_id}")
def replay(request: Request, run_id: str):
    return saved_index(run_directory(request, run_id, "replay"))


@router.get("/{source}/{run_id}/events")
def events(request: Request, source: Literal["live", "replay"], run_id: str, until: str | None = None):
    """Standing query events (newest last); Replay passes the shown interval's end so later events stay hidden."""
    try:
        return read_events(run_directory(request, run_id, source), until)
    except ValueError as exc:
        raise HTTPException(422, "Give the time as an ISO 8601 timestamp.") from exc


@router.get("/{source}/{run_id}/briefing")
def briefing(request: Request, source: Literal["live", "replay"], run_id: str, until: str | None = None):
    """Checked Solar situation items, the latest outlook and recent detected changes up to the shown interval."""
    try:
        directory = run_directory(request, run_id, source)
        if source == "live":
            current = state(request)
            if current.get("id") != run_id or not current.get("frame"):
                raise HTTPException(404, "No published frame yet.")
            published = current["frame"]["time"]
            if until is None or datetime.fromisoformat(until) > datetime.fromisoformat(published):
                until = published
        data = read_briefing(directory, until, cursor=live(request).briefing_cursor)
        if "notices" in data:
            # A prepared alert view already contains the evidence needed for display.
            return {"notices": data["notices"], "pending": source == "live" and data["pending"]}
        return data
    except ValueError as exc:
        raise HTTPException(422, "Give the time as an ISO 8601 timestamp.") from exc


@router.get("/{source}/{run_id}/analysis")
def analysis(request: Request, source: Literal["live", "replay"], run_id: str, interval: int | None = None):
    """Regional summary of one interval for analysis tools, with its definitions; not shown on the map."""
    result = read_analysis(run_directory(request, run_id, source), interval)
    if result is None:
        raise HTTPException(404, "No regional analysis for this interval.")
    return result


@router.get("/{source}/{run_id}/{index}/{asset}")
def frame(request: Request, source: Literal["live", "replay"], run_id: str, index: int,
          asset: Literal["frame", "depth.png", "rain.png"]):
    directory = run_directory(request, run_id, source)
    display = directory / "dashboard/index.json"
    if source == "live" and not display.is_file():
        raise HTTPException(404, "The interval is still being calculated.")
    frames = saved_index(directory)
    if not 0 <= index < len(frames):
        raise HTTPException(404, "This interval is unavailable.")
    if display.is_file():
        if asset == "frame":
            return frames[index]
        return FileResponse(display.parent / f"{index}-{asset}", media_type="image/png", headers=IMMUTABLE)
    try:
        archive_frames = archive_index(directory)
        first = len(archive_frames) - len(frames)
        entry, depth, rain = archive_frame(directory, request.app.state.dataset, first + index)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        LOG.exception("Cannot read SFINCS frame %s/%d", run_id, index)
        raise HTTPException(422, "This interval could not be read.") from exc
    if asset == "frame":
        return entry
    return Response(depth if asset == "depth.png" else rain, media_type="image/png", headers=IMMUTABLE)
