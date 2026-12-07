"""Exact fixed-width counts on a stream of ten-minute inundation masks."""

import numpy as np

WINDOWS = (36, 72, 144)
MAX_INTERVALS = WINDOWS[-1]
SNAPSHOT = "flood-windows.npz"
DONG_MAPPING = "flood-window-dongs.npy"
SEOUL_MAPPING = "flood-window-seoul.npy"


class FloodWindows:
    """One packed mask per interval, with one rolling counter per cell and window."""

    def __init__(self, size):
        if size < 1:
            raise ValueError("At least one valid cell is required.")
        self.size = size
        self.ring = np.zeros((MAX_INTERVALS, (size + 7) // 8), dtype=np.uint8)
        self.totals = np.zeros((len(WINDOWS), size), dtype=np.uint8)
        self.intervals = 0

    def add(self, wet):
        if wet.shape != (self.size,) or wet.dtype != np.bool_:
            raise ValueError("Expected one Boolean flood flag per valid cell.")
        for count, width in zip(self.totals, WINDOWS, strict=True):
            if self.intervals >= width:
                expired = self.ring[(self.intervals - width) % MAX_INTERVALS]
                count -= np.unpackbits(expired, count=self.size)
            count += wet
        self.ring[self.intervals % MAX_INTERVALS] = np.packbits(wet)
        self.intervals += 1

    def counts(self, width):
        """Return counts in valid-cell order when all requested intervals have arrived."""
        index = WINDOWS.index(width)
        if self.intervals < width:
            return None
        view = self.totals[index].view()
        view.setflags(write=False)
        return view

    @property
    def nbytes(self):
        return self.ring.nbytes + self.totals.nbytes

    def state(self):
        return {"ring": self.ring, "totals": self.totals, "intervals": np.array(self.intervals)}

    def publish(self, directory, as_of):
        """Replace the latest query snapshot with completed-window counts only."""
        snapshots = {f"counts_{width}": count for width, count in zip(WINDOWS, self.totals, strict=True)
                     if self.intervals >= width}
        pending = directory / "flood-windows.tmp.npz"
        np.savez(pending, intervals=np.array(self.intervals), as_of=np.array(as_of),
                 valid_cells=np.array(self.size), **snapshots)
        pending.replace(directory / SNAPSHOT)

    def restore(self, state):
        ring, totals = state["ring"], state["totals"]
        intervals = int(state["intervals"])
        if (ring.shape != self.ring.shape or ring.dtype != self.ring.dtype
                or totals.shape != self.totals.shape or totals.dtype != self.totals.dtype
                or intervals < 0):
            raise ValueError("Invalid exact flood window state.")
        np.copyto(self.ring, ring)
        np.copyto(self.totals, totals)
        self.intervals = intervals
