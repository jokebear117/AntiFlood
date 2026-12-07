"""Run Phase 5 TCP replays serially in WSL and keep timings and depth fingerprints."""

import argparse
import ctypes
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np

from antiflood import consumer


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs/results/openmp"
WINDOWS = ("extreme", "localized", "dry")
MODES = ("fair", "optimized")
SCHEDULES = ("dynamic", "static", "guided")
AFFINITY = {"OMP_PLACES": "cores", "OMP_PROC_BIND": "spread", "OMP_DYNAMIC": "FALSE",
            "OMP_WAIT_POLICY": "ACTIVE", "OMP_THREAD_LIMIT": "16", "OPENBLAS_NUM_THREADS": "1"}


def consumer_main():
    """Use the normal consumer with observation at the native-call and segment boundaries."""
    sidecar = Path(os.environ["ANTIFLOOD_OPENMP_SIDECAR"])
    interval_native = 0.0
    state = {"native_seconds": []}

    def observe(function):
        def timed(*args):
            nonlocal interval_native
            start = time.perf_counter()
            team = function(*args)
            interval_native += time.perf_counter() - start
            return team
        return timed

    class MeasuredConsumer(consumer.StreamConsumer):
        def __init__(self, args):
            super().__init__(args)
            library = self.engine.library
            if hasattr(library, "wca_openmp_get_schedule"):
                query = library.wca_openmp_get_schedule
                query.argtypes = [ctypes.POINTER(ctypes.c_int)]
                query.restype = ctypes.c_int
                chunk = ctypes.c_int()
                kind = query(ctypes.byref(chunk)) & 0x7fffffff
                state["runtime_schedule"] = [kind, chunk.value]
            self.profile = None
            if hasattr(library, "wca_openmp_set_profile"):
                self.profile = np.zeros((args.threads, 8))
                setup = library.wca_openmp_set_profile
                setup.argtypes = [ctypes.POINTER(ctypes.c_double)]
                setup.restype = None
                setup(self.profile.ctypes.data_as(ctypes.POINTER(ctypes.c_double)))
            for name in ("reference", "fair", "blocks"):
                setattr(self.engine, name, observe(getattr(self.engine, name)))

        def process(self, item):
            nonlocal interval_native
            interval_native = 0.0
            result = super().process(item)
            state["native_seconds"].append(interval_native)
            return result

        def close_segment(self, reason):
            if self.session is not None:
                state.update(workers=self.session.worker_count,
                             final_f64=array_hash(self.session.depth),
                             maximum_f64=array_hash(self.session.maximum_depth))
                if self.profile is not None:
                    state["profile"] = self.profile.tolist()
            super().close_segment(reason)

    consumer.StreamConsumer = MeasuredConsumer
    result = consumer.main(sys.argv[2:])
    sidecar.write_text(json.dumps(state), encoding="utf-8")
    return result


def array_hash(array):
    return sha256(memoryview(np.ascontiguousarray(array)).cast("B")).hexdigest()


def power_state():
    try:
        output = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command",
             "(Get-CimInstance -Namespace root/wmi -ClassName BatteryStatus -ErrorAction Stop).PowerOnline"],
            text=True, timeout=20, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    states = output.strip().lower().splitlines()
    if "true" in states:
        return True
    if "false" in states:
        return False
    return None


def frame_evidence(directory):
    def read_depth(path):
        with np.load(path) as data:
            depth = data["depth"]
        if depth.dtype != np.float32 or not np.isfinite(depth).all():
            raise RuntimeError(f"Invalid saved depth: {path}")
        return array_hash(depth)

    frames = []
    for path in sorted(directory.glob("[0-9]*.npz")):
        metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        frames.append([metadata["time"], read_depth(path)])
    return {"valid_sha256": array_hash(np.load(directory / "valid.npy")),
            "frames_f32": frames, "maximum_f32": read_depth(directory / "maximum.npz")}


def load_stream_module():
    spec = spec_from_file_location("stream_experiment", ROOT / "scripts/stream-experiment.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    module.on_ac_power = power_state
    # Power is checked before creating a run and after both processes exit.
    module.wait_for_ac = lambda: None
    return module


def rows(path):
    if path.exists():
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return []


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, separators=(",", ":"), allow_nan=False) + "\n")


def run(module, engine, window, mode, threads, schedule, experiment):
    with TemporaryDirectory(prefix="antiflood-openmp-") as directory:
        module.OUTPUT = Path(directory)
        sidecar = module.OUTPUT / "observations.json"
        os.environ.update(AFFINITY, OMP_NUM_THREADS=str(threads), OMP_SCHEDULE=f"{schedule},4",
                          ANTIFLOOD_ENGINE=str(engine), ANTIFLOOD_OPENMP_SIDECAR=str(sidecar))
        os.environ.pop("GOMP_CPU_AFFINITY", None)
        module.ENGINE = engine
        before = os.getloadavg()
        summary = module.stream_run(window, mode, 0, 1, threads=threads, flood_windows=False,
                                    consumer_command=[sys.executable, str(Path(__file__).resolve()), "__consumer__"])
        interval_records = rows(module.OUTPUT / "streams" / summary["stream_id"] / "metrics.ndjson")
        observations = json.loads(sidecar.read_text(encoding="utf-8"))
        directory = module.OUTPUT / "frames" / summary["run_ids"][0]
        evidence = frame_evidence(directory)
        metadata = json.loads((directory / "run.json").read_text(encoding="utf-8"))
        native = observations.pop("native_seconds")
        if len(summary["run_ids"]) != 1 or len(interval_records) != len(native) or len(native) != len(evidence["frames_f32"]):
            raise RuntimeError("Interval, segment or observation count did not match")
        if observations["workers"] != threads:
            raise RuntimeError(f"Requested {threads} workers but observed {observations['workers']}")
        expected_schedule = [{"static": 1, "dynamic": 2, "guided": 3}[schedule], 4]
        if experiment in ("scheduling", "profile") and observations.get("runtime_schedule") != expected_schedule:
            raise RuntimeError("Runtime schedule did not match the requested configuration")
        if experiment in ("reference", "scaling") and "runtime_schedule" in observations:
            raise RuntimeError("Use the ordinary dynamic,4 engine for the baseline and scaling experiment")
        if (experiment == "profile") != ("profile" in observations):
            raise RuntimeError("Instrumentation did not match the requested experiment")
        for interval, seconds in zip(interval_records, native, strict=True):
            interval["native_seconds"] = seconds
        mass = []
        for path in sorted(directory.glob("[0-9]*.json")):
            frame = json.loads(path.read_text(encoding="utf-8"))
            mass.append({key: frame[key] for key in ("rain_m3", "drain_m3", "boundary_outflow_m3",
                                                      "water_m3", "mass_error_m3")})
        return {
            "window": window, "mode": mode, "threads": threads, "schedule": schedule,
            "experiment": experiment, "engine_sha256": module.file_sha256(engine),
            "native_seconds": sum(native), "calculation_seconds": summary["calculation_seconds"],
            "wall_seconds": summary["process_wall_seconds"], "consumer_wall_seconds": summary["wall_seconds"],
            "source_sha256": module.PROVENANCE["source_sha256"],
            "stream": summary, "run": metadata, "intervals": interval_records, "mass": mass,
            "load_average_before": before, "load_average_after": os.getloadavg(),
            **observations, **evidence,
        }


def numerics_match(row, baseline, full_precision=True):
    keys = ["valid_sha256", "frames_f32", "maximum_f32"]
    if full_precision:
        keys += ["final_f64", "maximum_f64"]
    return (
        all(row[key] == baseline[key] for key in keys)
        and row["run"]["step_count"] == baseline["run"]["step_count"]
        and row["run"]["conditions"]["input_sha256"] == baseline["run"]["conditions"]["input_sha256"]
    )


def configurations(experiment, threads):
    if experiment == "reference":
        return [(window, "reference", 1, "dynamic") for window in WINDOWS]
    if experiment == "scaling":
        return [(window, mode, p, "dynamic") for window in WINDOWS for mode in MODES
                for p in threads if window == "extreme" or p in (1, 4, 8)]
    return [(window, mode, p, schedule) for window in WINDOWS[:2] for mode in MODES
            for p in threads if p in (4, 8) for schedule in SCHEDULES]


def triad(binary, output, threads, repeats):
    binary = binary.resolve(strict=True)
    binary_hash = sha256(binary.read_bytes()).hexdigest()
    done = {(row["threads"], row["repeat"]) for row in rows(output)
            if row["ac_power_before"] is True and row["ac_power_after"] is True and row["mismatches"] == 0
            and row["binary_sha256"] == binary_hash}
    env = {**os.environ, **AFFINITY}
    env.pop("GOMP_CPU_AFFINITY", None)
    for repeat in range(1, repeats + 1):
        order = list(threads)
        random.Random(410 + repeat).shuffle(order)
        for p in order:
            if (p, repeat) in done:
                continue
            if power_state() is not True:
                raise SystemExit("AC power must be confirmed before starting a Triad run.")
            started = time.time()
            result = subprocess.run([binary], env={**env, "OMP_NUM_THREADS": str(p)},
                                    text=True, capture_output=True)
            row = json.loads(result.stdout)
            row.update(requested_threads=p, repeat=repeat, start_unix=started, binary_sha256=binary_hash,
                       ac_power_before=True, ac_power_after=power_state())
            append(output, row)
            result.check_returncode()
            if row["threads"] != p or any(value <= 0 for value in row["sample_seconds"]):
                raise RuntimeError("Triad did not use the requested team size or produce positive timings.")
            print(f"triad {repeat}/{repeats}: {p} threads", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", choices=("reference", "scaling", "scheduling", "profile", "triad"))
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--triad-binary", type=Path)
    parser.add_argument("--results", type=Path, default=RESULTS)
    parser.add_argument("--historical-extreme", type=Path)
    parser.add_argument("--threads", nargs="+", type=int, default=[1, 2, 4, 8, 12, 16])
    parser.add_argument("--repeats", type=int)
    args = parser.parse_args()
    if (not set(args.threads) <= set(range(1, min(16, len(os.sched_getaffinity(0))) + 1))
            or len(set(args.threads)) != len(args.threads)):
        parser.error("Use distinct supported thread counts within the WSL CPU affinity.")
    repeats = args.repeats if args.repeats is not None else (1 if args.experiment in ("reference", "profile") else 3)
    if repeats < 1:
        parser.error("--repeats must be positive.")
    if args.experiment == "triad":
        if args.triad_binary is None:
            parser.error("Provide the compiled probe with --triad-binary.")
        triad(args.triad_binary, args.results / "triad.jsonl", args.threads, repeats)
        return
    if args.engine is None:
        parser.error("Provide the native engine with --engine.")
    engine = args.engine.resolve(strict=True)
    module = load_stream_module()
    module.ENGINE = engine
    output = args.results / "runs.jsonl"
    prior = rows(output)
    references = {row["window"]: row for row in prior if row["experiment"] == "reference" and row["verified"]}
    if args.experiment != "reference" and set(references) != set(WINDOWS):
        parser.error("Run the three 1-thread Original Reference baselines first.")
    historical = None
    if args.historical_extreme:
        historical = {**frame_evidence(args.historical_extreme),
                      "run": json.loads((args.historical_extreme / "run.json").read_text(encoding="utf-8"))}
    module.PROVENANCE.update(module.environment())
    provenance = {**module.PROVENANCE, "omp_environment": AFFINITY,
                  "engine_build": (engine.parent / "CMakeFiles/antiflood_engine.dir/flags.make").read_text(encoding="utf-8"),
                  "compiler": subprocess.check_output(["c++", "--version"], text=True).splitlines()[0],
                  "linked_libraries": subprocess.check_output(["ldd", str(engine)], text=True).splitlines(),
                  "allowed_cpus": sorted(os.sched_getaffinity(0)),
                  "driver_sha256": module.file_sha256(Path(__file__))}
    provenance["experiment"] = args.experiment
    for row in prior:
        if (args.experiment != "reference" and row["experiment"] == args.experiment and row["verified"]
                and (row["engine_sha256"], row["source_sha256"], row.get("driver_sha256"))
                != (provenance["engine_sha256"], provenance["source_sha256"], provenance["driver_sha256"])):
            parser.error("The code or binary differs from existing trials. Use a fresh --results directory.")
    append(args.results / "environment.jsonl", provenance)
    done = {(row["window"], row["mode"], row["threads"], row["schedule"], row["repeat"])
            for row in prior if row["experiment"] == args.experiment and row["verified"]
            and row["engine_sha256"] == provenance["engine_sha256"]
            and (args.experiment == "reference"
                 or row["stream"]["ac_power_before"] is True and row["stream"]["ac_power_after"] is True)}
    for repeat in range(1, repeats + 1):
        order = configurations(args.experiment, args.threads)
        if args.experiment != "reference":
            random.Random(410 + repeat).shuffle(order)
        for window, mode, threads, schedule in order:
            if (window, mode, threads, schedule, repeat) in done:
                continue
            if args.experiment != "reference" and power_state() is not True:
                raise SystemExit("AC power must be confirmed before starting a timing run. Valid runs are kept.")
            print(f"{args.experiment} {repeat}/{repeats}: {window} {mode} {threads} {schedule}", flush=True)
            row = run(module, engine, window, mode, threads, schedule, args.experiment)
            baseline = references.get(window)
            row["repeat"] = repeat
            row["driver_sha256"] = provenance["driver_sha256"]
            row["phase2_bitwise_equal"] = (numerics_match(row, historical, full_precision=False)
                                          if historical and window == "extreme" else None)
            row["verified"] = ((baseline is None or numerics_match(row, baseline))
                               and row["phase2_bitwise_equal"] is not False)
            row["timing_valid"] = (args.experiment in ("scaling", "scheduling")
                                   and row["stream"]["ac_power_before"] is True and row["stream"]["ac_power_after"] is True)
            append(output, row)
            print(f"  {row['calculation_seconds']:.3f} s, verification={row['verified']}", flush=True)
            if not row["verified"]:
                raise SystemExit("Depth or input mismatch. The rejected run was retained for diagnosis.")


if __name__ == "__main__":
    if sys.argv[1:2] == ["__consumer__"]:
        raise SystemExit(consumer_main())
    else:
        main()
