"""Run the original grid comparison or the matched-budget Extreme experiment sequentially."""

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
    parser.add_argument("control", type=Path, help="simple model, or elevation model for --matched-elevation")
    parser.add_argument("mixed", type=Path, help="protected BFR merge model")
    parser.add_argument("--matched-elevation", action="store_true",
                        help="Extreme only, comparing the two rules at an identical merge count")
    parser.add_argument("--balanced", type=Path, help="additional elevation control matched by Seoul coverage")
    args = parser.parse_args()
    control = "elevation" if args.matched_elevation else "simple"
    models = {"reference": args.reference, control: args.control, "mixed": args.mixed}
    if args.balanced:
        if not args.matched_elevation:
            parser.error("--balanced needs --matched-elevation")
        models["balanced"] = args.balanced
    windows = ("extreme",) if args.matched_elevation else ("extreme", "localized", "dry")
    selections = {}
    for label, model in models.items():
        if not (model / "manifest.json").is_file():
            parser.error(f"{label} model has no manifest: {model}")
        if args.matched_elevation:
            config = json.loads((model / "manifest.json").read_text(encoding="utf-8")).get("coarsening") or {}
            if config.get("model", "reference") != label:
                parser.error(f"Expected {label} model at {model}")
            if label != "reference":
                selections[label] = (config["parents_sha256"], config["merged_parents"], config["active_faces"])
    if args.matched_elevation and len(set(selections.values())) != 1:
        parser.error("Use a common selection archive with matching counts and active faces")
    root = args.output.resolve()
    root.mkdir(parents=True)
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", UPSTAGE_API_KEY="")
    runs = []
    for window in windows:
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
