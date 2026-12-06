"""Run in WSL with a frozen source checkout on PYTHONPATH, ANTIFLOOD_ENGINE, and a static-only ANTIFLOOD_DATASET."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import numpy as np
from antiflood.data import dataset_dir, read_gauge_points

root = Path(tempfile.mkdtemp(prefix="af-independent-stream-"))
ds = dataset_dir()
assert not (ds / "processed/rainfall").exists()
assert not (ds / "raw/rainfall/rainfall_2022.zip").exists()
codes = [g[0] for g in read_gauge_points(ds)]
t0 = datetime(2022, 8, 8, 0, tzinfo=timezone.utc)
def date(i):
    return (t0 + timedelta(minutes=10*i)).isoformat()

def serve(old=None):
    cmd = [sys.executable,"-m","antiflood.consumer","--port","0","--queue","1","--threads","1",
           "--bounds","127.026","37.492","127.029","37.495"]
    if old: cmd.extend(["--resume",old])
    p = subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env={**os.environ,"ANTIFLOOD_OUTPUT":str(root)})
    info = p.stdout.readline()
    assert info, p.stderr.read()
    ready=json.loads(info)
    d=root/"streams"/ready["stream_id"]
    s=socket.create_connection(("127.0.0.1",ready["port"]),timeout=5)
    send(s,dict(type="hello", start=date(0),end=date(4),interval_count=4,interval_seconds=600,rainfall_sha256="a"*64))
    return p,d,s

def send(s,msg):
    s.sendall((json.dumps(msg)+"\n").encode())
def rain(i,v):
    observed=(t0+timedelta(minutes=10*i+9)).isoformat()
    return dict(type="interval",seq=i,interval_start=date(i),interval_end=date(i+1),
        scheduled_at=time.time(),sent_at=time.time(),readings=[[code,observed,v,1] for code in codes])
def until(d, wanted):
    for _ in range(500):
        st=json.loads((d/"stream.json").read_text())
        if st["processed_intervals"]==wanted:
            return root/"frames"/st["segments"][-1]["run_id"]
        time.sleep(.025)
    raise AssertionError(d)
def checked(p, s, expected):
    o,e=p.communicate(timeout=20)
    s.close()
    assert (p.returncode==0) == expected,(o,e)
def hashes(f):
    out=[]
    for file in sorted(f.glob("[0-9]*.npz")):
        with np.load(file) as z:
            out.append(hashlib.sha256(z["depth"].tobytes()).hexdigest())
    return out

p,d,s=serve()
for i,v in enumerate([55,7]): send(s,rain(i,v))
f=until(d,2)
n=hashes(f)
time.sleep(.85)
assert hashes(f)==n and json.loads((d/"stream.json").read_text())["processed_intervals"]==2
# Make the next frame unwritable within this isolated fixture, without touching an existing file.
fault=f/"00002.npz"
fault.mkdir()
send(s,rain(2,0))
checked(p,s,False)
assert json.loads((f/"run.json").read_text())["status"]=="stopped"
assert json.loads((d/"stream.json").read_text())["status"]=="error"
with np.load(d/"checkpoint.npz") as z:
    m=json.loads(str(z["metadata"]))
    assert m["next_seq"]==1 and z["depth"].max()>0
fault.rmdir()
p,resumed,s=serve(d.name)
assert resumed==d
for i,v in enumerate([55,7,0,0]): send(s,rain(i,v))
send(s,{"type":"end","seq":4,"interval_count":4})
checked(p,s,True)
reference=hashes(f)
assert reference[:2]==n and len(reference)==4
status=json.loads((d/"stream.json").read_text())
assert status["summary"]["intervals_computed"]==4 and status["summary"]["duplicate_messages"]==1
p,other,s=serve()
for i,v in enumerate([55,7,100,100]): send(s,rain(i,v))
send(s,{"type":"end","seq":4,"interval_count":4})
checked(p,s,True)
otherf=root/"frames"/json.loads((other/"stream.json").read_text())["segments"][-1]["run_id"]
changed=hashes(otherf)
assert reference[:2]==changed[:2] and reference[2:]!=changed[2:]
print(json.dumps(dict(source="5cbaf30",no_rain_archive=True,synthetic_sender=True,static_dataset=str(ds),
    stall_prefix=2,storage_failure_after_frames=2,checkpoint_next_seq=1,recomputed_seq=[1,2,3],
    retried_seq=0,duplicate_count=status["summary"]["duplicate_messages"],queue_max=status["summary"]["queue_length_max"],
    stable_prefix=n,alternative_future_differs=True,intervals_after_resume=4,output=str(root)),indent=2))
