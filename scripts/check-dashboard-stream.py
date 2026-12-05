"""Exercise the Dashboard Run API with real TCP children in a fresh output directory.

WSL/Linux: python scripts/check-dashboard-stream.py [--output DIRECTORY]
"""

import argparse
import json
import os
from pathlib import Path
import tempfile
from time import monotonic, sleep

from fastapi.testclient import TestClient

from antiflood.api import app
from antiflood.data import parse_utc


def call(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    assert response.is_success, (response.status_code, response.text)
    return response.json()


def ndjson(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


def wait_state(client, predicate, timeout=60):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        state = call(client, "GET", "/api/simulation/state")
        assert state["status"] != "error", state
        if predicate(state):
            return state
        sleep(0.1)
    raise AssertionError("Timed out waiting for the dashboard", state)


def verify_run(output, run):
    run_path = output / "dashboard" / run["id"]
    ready = ndjson(run_path / "consumer.log")[0]
    measured = ndjson(output / "streams" / ready["stream_id"] / "metrics.ndjson")
    sent = ndjson(run_path / "sent.ndjson")
    assert ready["run_id"] == run["id"]
    assert 0 < ready["port"] < 65536 and ready["host"] == "127.0.0.1"
    assert run["stream_id"] == ready["stream_id"]
    assert [row["seq"] for row in sent] == [row["seq"] for row in measured] == list(range(len(run["frames"])))
    assert [frame["stream"]["seq"] for frame in run["frames"]] == list(range(len(measured)))
    assert len(run["frames"]) == run["scenario"]["interval_count"]
    for frame, metrics in zip(run["frames"], measured, strict=True):
        assert metrics["received_at"] <= metrics["dequeued_at"] <= metrics["computed_at"] <= metrics["published_at"]
        assert (parse_utc(frame["time"]) - parse_utc(metrics["interval_start"])).total_seconds() == 600
    return {"stream_id": ready["stream_id"], "run_id": run["id"], "port": ready["port"], "frames": len(measured)}


def check(output):
    os.environ["ANTIFLOOD_OUTPUT"] = str(output)
    settings = {"scenario_id": "localized", "bounds": [127.02, 37.50, 127.034, 37.512], "threads": 1}

    with TestClient(app) as client:
        assert call(client, "GET", "/api/health")["stream_ready"]
        assert client.post("/api/simulation/start", json={**settings, "scenario_id": "missing"}).status_code == 422
        assert not (output / "streams").exists()

        call(client, "POST", "/api/simulation/start", json={**settings, "mode": "optimized", "speed": 600})
        assert client.post("/api/simulation/start", json=settings).status_code == 409
        first = wait_state(client, lambda state: state["frame_count"] > 0)
        assert first["frame_count"] < 10
        producer = app.state.simulations.producer
        assert producer and producer.poll() is None
        call(client, "POST", "/api/simulation/pause")
        sleep(1.5)
        paused = call(client, "GET", "/api/simulation/state")
        sleep(1.5)
        second = call(client, "GET", "/api/simulation/state")
        assert second["status"] == "paused" and second["frame_count"] == paused["frame_count"]
        assert second["latest_frame_id"] == paused["latest_frame_id"]
        assert call(client, "GET", "/api/stream/state")["status"] == "paused"
        call(client, "POST", "/api/simulation/resume")
        resumed = wait_state(client, lambda state: state["frame_count"] > paused["frame_count"])
        assert resumed["run_id"] == paused["run_id"] and resumed["stream_id"] == paused["stream_id"]
        assert resumed["latest_frame"]["stream"]["seq"] == resumed["frame_count"] - 1
        call(client, "POST", "/api/simulation/reset")
        assert producer.poll() is not None
        old_run = call(client, "GET", f"/api/runs/{resumed['run_id']}")
        assert old_run["status"] == "stopped" and len(old_run["frames"]) >= resumed["frame_count"]
        stopped = output / "streams" / resumed["stream_id"]
        assert json.loads((stopped / "stream.json").read_text(encoding="utf8"))["status"] == "stopped"
        assert (stopped / "checkpoint.json").is_file()

        call(client, "POST", "/api/simulation/start", json={**settings, "mode": "compare", "speed": 0})
        end = wait_state(client, lambda state: state["status"] == "completed")
        optimized = call(client, "GET", f"/api/runs/{end['run_id']}")
        fair = call(client, "GET", f"/api/runs/{optimized['reference_id']}")
        assert optimized["mode"] == "optimized" and fair["mode"] == "fair"
        assert optimized["reference_reused"] is False and optimized["id"] != fair["id"]
        assert optimized["conditions"]["input_sha256"] == fair["conditions"]["input_sha256"]
        for opt, ref in zip(optimized["frames"], fair["frames"], strict=True):
            assert opt["reference_frame_id"] == ref["id"]
            assert opt["comparison"]["max_abs_m"] == 0
        live = call(client, "GET", "/api/simulation/frames", params={"offset": 1})
        assert live["run_id"] == end["run_id"] and live["frames"] == optimized["frames"][1:]
        image = client.get(f"/api/frames/{end['latest_frame_id']}.png", params={"layer": "difference"})
        assert image.is_success and image.content.startswith(b"\x89PNG")
        assert client.get(f"/api/runs/{optimized['id']}/maximum.png").is_success
        assert any(run["id"] == old_run["id"] for run in call(client, "GET", "/api/runs"))

        report = {"paused_frame_count": paused["frame_count"], "resumed_frame_count": resumed["frame_count"],
                  "stopped_stream_id": resumed["stream_id"], "stopped_checkpoint": True,
                  "fair": verify_run(output, fair), "optimized": verify_run(output, optimized),
                  "max_frame_depth_difference_m": 0, "output": str(output)}
        (output / "dashboard-check.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Retain evidence in a fresh subdirectory under this path.")
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        check(Path(tempfile.mkdtemp(prefix="antiflood-dashboard-", dir=args.output.resolve())))
    else:
        with tempfile.TemporaryDirectory(prefix="antiflood-dashboard-") as directory:
            check(Path(directory))


if __name__ == "__main__":
    main()

