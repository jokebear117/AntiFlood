"""Background what-if jobs for the API: one thread per job, progress, cancellation and stored results."""

from dataclasses import asdict
import json
import logging
from threading import Event, Lock, Thread

from . import history
from .whatif import Cancelled, WhatIfError, WhatIfRequest, compare

LOG = logging.getLogger("antiflood.whatif")


class Job:
    def __init__(self, request):
        self.request = request
        self.id = request.key()
        self.status = "running"
        self.progress = 0.0
        self.result = None
        self.error = None
        self.cancel = Event()
        self.done = Event()

    def state(self, full=True):
        return {"id": self.id, "status": self.status, "progress": round(self.progress, 3),
                "parameters": asdict(self.request), "error": self.error,
                "result": self.result if full else None}


class WhatIfJobs:
    def __init__(self, executor):
        self.executor = executor
        self.lock = Lock()
        self.jobs = {}

    def submit(self, request):
        """Start (or join) the job for a normalized request; a stored result completes it at once."""
        request = request.normalized()
        with self.lock:
            job = self.jobs.get(request.key())
            if job and job.status in ("running", "completed"):
                return job
            job = self.jobs[request.key()] = Job(request)
            for old in list(self.jobs)[:-40]:
                if self.jobs[old].status != "running":
                    self.jobs.pop(old)
        Thread(target=self._run, args=(job,), daemon=True, name=f"what-if-{job.id[:6]}").start()
        return job

    def _run(self, job):
        try:
            job.result = self.executor.run(job.request, job.cancel.is_set,
                                           lambda value: setattr(job, "progress", value))
            job.progress = 1.0
            job.status = "completed"
        except Cancelled:
            job.status, job.error = "cancelled", "The what-if run was cancelled."
        except WhatIfError as exc:
            job.status, job.error = "failed", str(exc)
        except Exception:
            LOG.exception("What-if run %s failed", job.id)
            job.status, job.error = "failed", "The what-if run stopped unexpectedly. Check the local server log."
        finally:
            job.done.set()

    def run(self, request, cancelled=None):
        """Submit and wait; returns the finished job."""
        job = self.submit(request)
        while not job.done.wait(0.25):
            if cancelled and cancelled():
                job.cancel.set()
        return job

    def get(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        if job:
            return job.state()
        if not history.RUN_ID.fullmatch(job_id):
            return None
        path = self.executor.frame_root / job_id / "whatif.json"
        if not path.is_file():
            return None
        result = json.loads(path.read_text(encoding="utf-8"))
        result.setdefault("flood_scope", "calculation_domain")
        result.setdefault("water_balance_scope", "calculation_domain")
        return {"id": job_id, "status": "completed", "progress": 1.0, "parameters": result["parameters"],
                "error": None, "result": result}

    def compare(self, baseline_id, scenario_id):
        first, second = self.get(baseline_id), self.get(scenario_id)
        if not first or not second or first["status"] != "completed" or second["status"] != "completed":
            raise WhatIfError("Both experiments must be completed what-if runs.")
        return compare(first["result"], second["result"])

    def cancel(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        if job:
            job.cancel.set()
        return job.state(full=False) if job else None


__all__ = ["WhatIfJobs", "WhatIfRequest"]
