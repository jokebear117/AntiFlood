from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
import numpy as np
from affine import Affine
from antiflood.simulation import NativeEngine, SimulationSession
from antiflood.tiles import TileGrid
rng = np.random.default_rng(493952)
shape = (37, 53)
rr, cc = np.indices(shape)
valid = rng.uniform(size=shape) > 0.13
valid[7:19, 34:45] = False
valid[21, :] = True
n = valid.size
elevation = (1.5 + rng.uniform(-0.1,0.1,size=shape) - 0.009 * cc - 0.003 * rr).ravel()
edge = np.full((n, 4), np.nan)
edge[cc.ravel() == 52, 0] = 0
edge[rr.ravel() == 0, 1] = 0
grid = SimpleNamespace(valid=valid,elevation=elevation,boundary_elevation=edge,drain=rng.choice([0., 1e-7, 8e-6], n),affine=Affine(30,0,0,0,-30,0))
gauges=np.select([cc < 12, cc < 29], [0,1],default=2).astype(np.int32)
initial = np.zeros(n)
initial[valid.ravel() & (cc.ravel() < 10)] = rng.choice([np.nextafter(.001, 0), .001, np.nextafter(.001, 1), .09], (valid & (cc < 10)).sum())
initial[21*53+30] = .4
start = datetime(2022,8,8,tzinfo=timezone.utc)
tiles = TileGrid(grid)
engine = NativeEngine()
for size, threads in [(8,3),(16,2),(32,4)]:
    sessions = [SimulationSession(grid, tiles, engine, gauges,3,start,threads,m,size) for m in ['reference','fair','optimized']]
    for s in sessions:
        s.depth[:] = initial
        s.maximum_depth[:] = initial
        s.budget[4] = initial.max()
        s.rain_m3 = float(initial.sum()*900)
        s.outflow[:] = 11.25  # stale flux in dry blocks must be ignored
    diagnostics = []
    state = set()
    h = sha256()
    for duration, rain in [(31,[0,0,0]),(97,[0,1.1,0]),(131,[0,0,.09]),(51,[4.,5.,3.]),(281,[0,0,0])]:
        for s in sessions:
            s.set_rain(SimpleNamespace(start=s.time,end=s.time+timedelta(seconds=duration),gauge_mm=np.array(rain,dtype=float)))
        while True:
            done = [s.advance_step() for s in sessions]
            for s in sessions[1:]:
                for attr in ['depth','maximum_depth']:
                    assert np.array_equal(getattr(s,attr).view(np.uint64),getattr(sessions[0],attr).view(np.uint64)), attr
                assert s.budget[4] == sessions[0].budget[4] and s.last_step_seconds==sessions[0].last_step_seconds
                diagnostics.append(np.abs(s.budget[:3] - sessions[0].budget[:3]).max())
            assert len(set(done)) == 1
            h.update(sessions[0].depth.tobytes())
            h.update(sessions[0].maximum_depth.tobytes())
            state.update(sessions[-1].blocks.state.tolist())
            if done[0]: break
        for s in sessions: s.verify()
    print(json.dumps(dict(size=size,threads=threads,valid=int(valid.sum()),steps=sessions[0].steps,states=sorted(state),max_diag_step_m3=float(max(diagnostics)),trajectory=h.hexdigest())))
