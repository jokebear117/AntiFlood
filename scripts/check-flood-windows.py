"""Compare packed sliding counts and checkpoint restart with dense Boolean history."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from flood_window_candidates import SparseFloodWindows

from antiflood.flood_windows import FloodWindows, WINDOWS


def main():
    random = np.random.default_rng(241)
    size = 67
    history = random.random((WINDOWS[-1] * 2 + 1, size)) < 0.23
    history[0] = True
    history[1::3] = False
    history[1::6, -1] = True
    history[35:41, 0] = True
    history[144:, 1] = False
    windows = FloodWindows(size)
    sparse = SparseFloodWindows(size)
    checks = 0
    with TemporaryDirectory() as temporary:
        checkpoint = Path(temporary) / "window.npz"
        resumed = None
        for end, wet in enumerate(history, start=1):
            windows.add(wet)
            sparse.add(wet)
            assert sparse.nbytes <= windows.nbytes
            if end == WINDOWS[-1] + 17:
                np.savez(checkpoint, **windows.state())
                resumed = FloodWindows(size)
                with np.load(checkpoint) as saved:
                    resumed.restore(saved)
            elif resumed is not None:
                resumed.add(wet)
            for width in WINDOWS:
                actual = windows.counts(width)
                if end < width:
                    assert actual is None, (end, width)
                    continue
                expected = history[end - width:end].sum(axis=0)
                np.testing.assert_array_equal(actual, expected, err_msg=f"interval {end}, width {width}")
                np.testing.assert_array_equal(sparse.counts(width), expected)
                assert not actual.flags.writeable
                if resumed is not None:
                    np.testing.assert_array_equal(resumed.counts(width), expected)
                checks += 1
    print(json.dumps({"cells": size, "intervals": len(history), "complete_window_checks": checks,
                      "checkpoint_roundtrip": True, "bytes": windows.nbytes, "sparse_bytes": sparse.nbytes}))


if __name__ == "__main__":
    main()

