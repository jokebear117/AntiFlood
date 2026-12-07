"""Start dashboard runs through the API one after another and wait for each to finish.

    python scripts/audit/final_runs.py --port 8010 extreme:optimized:5 extreme:optimized:78.7
Each argument is scenario:mode:outside_drain_mm_h. Prints one JSON line per finished run.
"""

import argparse
import json
import time
import urllib.request


def call(base, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, headers={"content-type": "application/json"},
                                     method="POST" if body is not None else "GET")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("runs", nargs="+")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}"
    for _ in range(120):
        try:
            call(base, "/api/health")
            break
        except OSError:
            time.sleep(2)
    for spec in args.runs:
        scenario, mode, drain = spec.split(":")
        call(base, "/api/simulation/start", {"scenario_id": scenario, "mode": mode, "speed": 0, "drain_mm_h": float(drain)})
        began = time.monotonic()
        while True:
            time.sleep(5)
            state = call(base, "/api/simulation/state")
            if state["status"] not in ("starting", "running", "paused", "comparing"):
                break
        print(json.dumps({"spec": spec, "status": state["status"], "run_id": state.get("run_id"),
                          "reference_id": state.get("reference_id"), "error": state.get("error"),
                          "wall_seconds": round(time.monotonic() - began, 1)}), flush=True)
        call(base, "/api/simulation/reset", {})


if __name__ == "__main__":
    main()
