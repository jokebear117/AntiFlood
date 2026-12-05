"""Read the prepared 2022 research input one interval at a time."""

import json
from hashlib import file_digest
from pathlib import Path

import numpy as np

from .data import INTERVAL, YEAR_END, YEAR_START

MANIFEST = "manifest.json"
DTYPE = np.dtype([("mm", "<f8"), ("quality", "u1")])
QUALITY = {
    0: "unresolved",
    1: "observed_oa1168",
    2: "observed_oa22715",
    3: "estimated_nearest",
    4: "estimated_linear",
    5: "estimated_idw",
}
ESTIMATED = frozenset((3, 4, 5))
SOURCE = "Seoul 2022 research rainfall (observed and offline estimates)"


class RainfallArchive:
    def __init__(self, dataset):
        try:
            manifest = json.loads((dataset / MANIFEST).read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise FileNotFoundError("Prepare the research rainfall with python -m antiflood.prepare first.") from exc
        metadata = manifest["rainfall"]
        if metadata["schema"] != 1 or metadata["quality"] != {str(key): value for key, value in QUALITY.items()}:
            raise ValueError("Unsupported research rainfall schema.")
        self.codes = tuple(metadata["station_codes"])
        self.index = {code: index for index, code in enumerate(self.codes)}
        self.identity = metadata["sha256"]
        path = Path(metadata["path"])
        if path.parent != Path("processed/rainfall"):
            raise ValueError("Research rainfall path is outside processed/rainfall.")
        try:
            with (dataset / path).open("rb") as source:
                if file_digest(source, "sha256").hexdigest() != self.identity:
                    raise ValueError("Research rainfall does not match the manifest SHA-256.")
        except FileNotFoundError as exc:
            raise FileNotFoundError("Prepare the research rainfall with python -m antiflood.prepare first.") from exc
        self.rows = np.load(dataset / path, mmap_mode="r", allow_pickle=False)
        if (self.rows.dtype != DTYPE or not self.codes or len(self.index) != len(self.codes)
                or self.rows.shape != (int((YEAR_END - YEAR_START) / INTERVAL), len(self.codes))):
            raise ValueError("Research rainfall array layout does not match the manifest.")

    def intervals(self, start, end, codes=None):
        if (not YEAR_START <= start <= end <= YEAR_END or (start - YEAR_START) % INTERVAL
                or (end - YEAR_START) % INTERVAL):
            raise ValueError("Research rainfall requires 2022 ten-minute boundaries.")
        columns = slice(None) if codes is None else [self.index[code] for code in codes]
        first = int((start - YEAR_START) / INTERVAL)
        count = int((end - start) / INTERVAL)
        for offset in range(count):
            row = self.rows[first + offset, columns]
            yield start + offset * INTERVAL, row["mm"].copy(), row["quality"].copy()
