"""Replay the live briefing lookup experiment with a baseline checkout on PYTHONPATH."""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from antiflood.data import utc
from antiflood.sfincs_v2 import dashboard_api


def reader(api, root):
    simulation = api.LiveSimulation(root, root)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(sfincs_live=simulation)))

    def read(until):
        start = perf_counter()
        result = api.briefing(request, "live", "dashboard-run", until)
        return (perf_counter() - start) * 1000, result

    return read


def compare(records, frames, copies, baseline, root):
    directory = root / "runs/dashboard-run"
    index = directory / "dashboard/index.json"
    index.parent.mkdir(parents=True)
    log = directory / "briefing.ndjson"
    history = []
    with log.open("wb") as out:
        for k in range(copies):
            offset = timedelta(seconds=len(frames) * 600 * k)
            batch = []
            for raw in records:
                item = json.loads(raw)
                for t in (item["time"], item.get("outlook", {}).get("valid_until")):
                    if t:
                        shifted = datetime.fromisoformat(t) + offset
                        raw = raw.replace(t.encode(), shifted.isoformat().encode())
                batch.append(raw)
            # Hold back the last five detection/analysis pairs for the timed queries.
            out.writelines(batch if k < copies - 1 else batch[:-10])
            history.extend(dict(f, time=utc(datetime.fromisoformat(f["time"]) + offset),
                                start=utc(datetime.fromisoformat(f["start"]) + offset)) for f in frames)
    if any(a["time"] != b["start"] for a, b in zip(history, history[1:])):
        raise ValueError("Expected consecutive dashboard frames")

    def publish(t):
        now = utc(datetime.fromisoformat(t))
        shown = [f for f in history if f["time"] <= now]
        if not shown or shown[-1]["time"] != now:
            raise ValueError("Briefing time does not match the frame index")
        index.write_text(json.dumps(dict(total=len(history), frames=shown)))
        return now

    initial = publish(json.loads(batch[-11])["time"])
    calls = [reader(baseline, root), reader(dashboard_api, root)]
    cold, result = calls[1](initial)
    if result != calls[0](initial)[1]:
        raise ValueError("Initial responses differ")
    samples = [[], []]
    for seq in range(5):
        i = len(batch) - 10 + 2 * seq
        with log.open("ab") as out:
            out.writelines(batch[i:i + 2])
        now = publish(json.loads(batch[i])["time"])
        results = []
        for j in ([0, 1] if seq % 2 else [1, 0]):
            elapsed, result = calls[j](now)
            samples[j].append(elapsed)
            results.append(result)
        if results[0] != results[1]:
            raise ValueError(f"Responses differ at {now}")
    print(copies, len(history), log.stat().st_size, "cold", round(cold, 3),
          "medians", [round(median(v), 4) for v in samples],
          "samples", [[round(v, 3) for v in series] for series in samples])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program_log", type=Path)
    parser.add_argument("frame_index", type=Path)
    args = parser.parse_args()
    from base.src.antiflood.sfincs_v2 import dashboard_api as baseline

    records = args.program_log.read_bytes().splitlines(keepends=True)
    frames = json.loads(args.frame_index.read_bytes())["frames"]
    kinds = [json.loads(line)["kind"] for line in records]
    if len(frames) != 294 or kinds != ["detections", "analysis"] * 77:
        raise ValueError("Expected 294 Extreme frames and 77 program briefing pairs")
    for copies in (1, 30):
        with TemporaryDirectory() as tmp:
            compare(records, frames, copies, baseline, Path(tmp))
