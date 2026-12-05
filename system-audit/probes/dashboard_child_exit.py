"""Inject abrupt loss of the Dashboard child belonging to this isolated TestClient."""
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch
from fastapi.testclient import TestClient
from antiflood.api import app
from antiflood.dashboard_runs import DashboardRuns
output=Path(tempfile.mkdtemp(prefix="af-dashboard-consumer-loss-"))
os.environ["ANTIFLOOD_OUTPUT"]=str(output)
procs={}
spawn=DashboardRuns._spawn
def track(module,*a):
    procs[module]=spawn(module,*a)
    return procs[module]
def wait_for(client,key,val,ge=False):
    for _ in range(300):
        st=client.get("/api/simulation/state").json()
        if ((st[key]>=val) if ge else (st[key]==val)): return st
        time.sleep(.1)
    raise AssertionError(st)
with patch.object(DashboardRuns,"_spawn",staticmethod(track)), TestClient(app) as c:
    settings={"scenario_id":"localized","bounds":[127.02,37.50,127.034,37.512],"threads":1,"mode":"optimized","speed":600}
    r=c.post("/api/simulation/start",json=settings)
    assert r.is_success,r.text
    prior=wait_for(c,"frame_count",1,True)
    procs["consumer"].kill()
    state=wait_for(c,"status","error")
    stream=c.get("/api/stream/state").json()
    saved=c.get("/api/runs/"+state["run_id"]).json()
    assert state["status"] == stream["status"] == saved["status"] == "error"
    assert state["frame_count"] >= 1 and all(proc.poll() is not None for proc in procs.values())
    print(json.dumps(dict(manager=state["status"],stream=stream["status"],saved=saved["status"],frames=state["frame_count"],
        producer_rc=procs["producer"].poll(),consumer_rc=procs["consumer"].poll(),output=str(output)),indent=2))
