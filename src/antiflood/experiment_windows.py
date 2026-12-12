"""Shared periods for the frozen 2022 research input."""

import json

from .data import ROOT

CONFIG = ROOT / "EXPERIMENT_WINDOWS.json"


def load_config():
    return json.loads(CONFIG.read_text(encoding="utf-8"))
