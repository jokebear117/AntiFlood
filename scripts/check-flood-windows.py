"""Compare packed sliding counts and checkpoint restart with dense Boolean history."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from antiflood.flood_windows import FloodWindows, WINDOWS


def main():
    random = np.random.default_rng(241)
    size = 67
    history = random.random((WINDOWS[-1] * 2 + 1, size)) < 0.23
    history[0] = True
    history[35:41, 0] = True
    history[144:, 1] = False
    windows = FloodWindows(size)
    checks = 0
    with TemporaryDirectory() as temporary:
        checkpoint = Path(temporary) / "window.npz"
        resumed = None
        for end, wet in enumerate(history, start=1):
            windows.add(wet)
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
                assert not actual.flags.writeable
                if resumed is not None:
                    np.testing.assert_array_equal(resumed.counts(width), expected)
                checks += 1
    print(json.dumps({"cells": size, "intervals": len(history), "complete_window_checks": checks,
                      "checkpoint_roundtrip": True, "bytes": windows.nbytes}))


if __name__ == "__main__":
    main()

