"""Exact sparse-slot comparator for the stream-mining experiment."""

import numpy as np

from antiflood.flood_windows import FloodWindows, MAX_INTERVALS, WINDOWS


class SparseFloodWindows(FloodWindows):
    """Store cell IDs when cheaper than a packed mask, with a dense fallback."""

    def __init__(self, size):
        if not 1 <= size <= np.iinfo(np.uint32).max:
            raise ValueError("The valid-cell count must fit in uint32.")
        self.size = size
        self.packed_bytes = (size + 7) // 8
        self.ring = [None] * MAX_INTERVALS
        self.totals = np.zeros((len(WINDOWS), size), dtype=np.uint8)
        self.intervals = 0

    def add(self, wet):
        if wet.shape != (self.size,) or wet.dtype != np.bool_:
            raise ValueError("Expected one Boolean flood flag per valid cell.")
        for count, width in zip(self.totals, WINDOWS, strict=True):
            if self.intervals >= width:
                expired = self.ring[(self.intervals - width) % MAX_INTERVALS]
                if expired.dtype == np.uint32:
                    count[expired] -= 1
                else:
                    count -= np.unpackbits(expired, count=self.size)
            count += wet
        if np.count_nonzero(wet) * np.dtype(np.uint32).itemsize < self.packed_bytes:
            payload = np.flatnonzero(wet).astype(np.uint32)
        else:
            payload = np.packbits(wet)
        self.ring[self.intervals % MAX_INTERVALS] = payload
        self.intervals += 1

    @property
    def nbytes(self):
        return self.totals.nbytes + sum(slot.nbytes for slot in self.ring if slot is not None)

    def state(self):
        return {"totals": self.totals, "intervals": np.array(self.intervals),
                **{f"slot_{index:03d}": slot for index, slot in enumerate(self.ring) if slot is not None}}
