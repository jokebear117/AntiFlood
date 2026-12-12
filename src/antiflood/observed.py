import json
from functools import lru_cache
from pathlib import Path

SEOUL_BOUNDARY_PATH = Path(__file__).resolve().parents[2] / "Dataset/processed/seoul_boundary_2025.geojson"


@lru_cache(maxsize=1)
def seoul_administrative_boundary():
    """Return the SGIS Seoul municipality boundary used for map context."""
    with SEOUL_BOUNDARY_PATH.open(encoding="utf-8") as source:
        return json.load(source)
