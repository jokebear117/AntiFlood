"""Measure one full Localized replay, including Python startup and model copy."""
from pathlib import Path
import json
import os
import subprocess
import sys
import time

name, model = sys.argv[1:]
root = Path("runs").resolve()
root.mkdir(exist_ok=True)
cmd = [sys.executable, "-u", "-m", "antiflood.sfincs_v2.rain_stream",
       "--static-dir", str(Path(model).resolve()), "--window", "localized", "--speed", "0",
       "--queue", "4", "--threads", "8", "--display", "--out-root", str(root), "--run-id", name]
env = dict(os.environ, OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", UPSTAGE_API_KEY="")
with (root / f"{name}.log").open("x") as log:
    start = time.perf_counter()
    result = subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
    elapsed = time.perf_counter() - start
case = dict(run_id=name, returncode=result.returncode, process_wall_s=elapsed, command=cmd)
(root / f"{name}.json").write_text(json.dumps(case, indent=2) + "\n")
sys.exit(result.returncode)
