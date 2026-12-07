"""Shared periods for the frozen 2022 research input."""

import json

from .data import ROOT, Scenario, parse_kst

CONFIG = ROOT / "EXPERIMENT_WINDOWS.json"


def load_config():
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def load_scenarios(dataset, gauges):
    from .rainfall import RainfallArchive

    config = load_config()
    archive = RainfallArchive(dataset)
    if archive.identity != config["rainfall_sha256"] or len(archive.codes) != config["station_count"]:
        raise ValueError("The representative periods require the frozen 2022 research rainfall.")
    codes = tuple(gauge[0] for gauge in gauges)
    return [
        Scenario(window["id"], window["title"], dataset, codes, parse_kst(window["start_kst"]),
                 parse_kst(window["end_exclusive_kst"]), window["interval_count"], archive.identity)
        for window in config["windows"]
    ]


def require_completed_window(run):
    """Match saved dashboard or TCP output by the actual bounds and dataset identity."""
    config = load_config()
    scenario = run["scenario"]
    if run["status"] == "completed" and scenario.get("rainfall_sha256") == config["rainfall_sha256"]:
        start, end = parse_kst(scenario["start"]), parse_kst(scenario["end"])
        for window in config["windows"]:
            if (start == parse_kst(window["start_kst"]) and end == parse_kst(window["end_exclusive_kst"])
                    and scenario["interval_count"] == window["interval_count"]):
                return window
    raise ValueError("Use a completed run with all frames from EXPERIMENT_WINDOWS.json and the frozen rainfall.")
