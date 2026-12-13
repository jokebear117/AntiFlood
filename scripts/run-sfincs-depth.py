"""Run the nine SFINCS depth evaluation cases sequentially in a new output directory."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for runs, logs and execution.json")
    parser.add_argument("reference", type=Path, help="frozen Uniform 30 m static model")
    parser.add_argument("simple", type=Path, help="protected, cost-independent merge model")
    parser.add_argument("mixed", type=Path, help="protected BFR merge model")
    args = parser.parse_args()
    models = {"reference": args.reference, "simple": args.simple, "mixed": args.mixed}
    for label, model in models.items():
        if not (model / "manifest.json").is_file():
            parser.error(f"{label} model has no manifest: {model}")
    root = args.output.resolve()
    root.mkdir(parents=True)
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", UPSTAGE_API_KEY="")
    runs = []
    for window in ("extreme", "localized", "dry"):
        for label, model in models.items():
            run_id = f"eval-{window}-{label}"
            cmd = [sys.executable, "-u", "-m", "antiflood.sfincs_v2.rain_stream",
                   "--static-dir", str(model.resolve()), "--window", window, "--speed", "0", "--queue", "4",
                   "--threads", "8", "--display", "--out-root", str(root), "--run-id", run_id]
            print(f"START {run_id}", flush=True)
            start = perf_counter()
            with (root / f"{run_id}.log").open("w", encoding="utf-8") as log:
                result = subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, check=False)
            elapsed = perf_counter() - start
            runs.append({"run_id": run_id, "returncode": result.returncode, "process_wall_s": elapsed, "command": cmd})
            index = root / "execution.json"
            pending = index.with_suffix(".tmp")
            pending.write_text(json.dumps(runs, indent=2) + "\n", encoding="utf-8")
            pending.replace(index)
            print(f"END {run_id} code={result.returncode} wall={elapsed:.1f}s", flush=True)
    return int(any(run["returncode"] for run in runs))


if __name__ == "__main__":
    sys.exit(main())
