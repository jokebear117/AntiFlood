"""Build a derived Replay briefing for a finished run with the current briefing code, beside the original record.

    python scripts/briefing-replay.py <run_id> [--program]

Replays the situation monitor over outputs/runs/<run_id>/analysis.ndjson and sends every briefing to Solar through
the current tool loop (--program builds every briefing from the program, without Solar). The simulation is not run.
Writes outputs/runs/<run_id>/briefing-structured.ndjson, which the dashboard shows in place of briefing.ndjson, copies
it to docs/results/sfincs-v2/briefing-replay-<run_id>.ndjson and writes counts and provenance to
docs/results/sfincs-v2/briefing-replay-<run_id>.json. The original briefing.ndjson is only hashed, never changed.
"""

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from antiflood.sfincs_v2 import briefing as b  # noqa: E402


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main(run_id, use_llm):
    directory = Path(os.getenv("ANTIFLOOD_OUTPUT", ROOT / "outputs")) / "runs" / run_id
    if use_llm and not b.solar_configured():
        raise SystemExit("UPSTAGE_API_KEY is not set; use --program for program briefings.")
    records, _, _ = b.replay(directory, b.ask_solar if use_llm else None)
    target = directory / b.DERIVED
    with target.open("w", encoding="utf-8") as out:
        for record in records:
            out.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    results = ROOT / "docs/results/sfincs-v2"
    shutil.copyfile(target, results / f"briefing-replay-{run_id}.ndjson")

    analyses = [r for r in records if r["kind"] == "analysis"]
    looked = [r for r in analyses if r.get("steps")]
    inspected = [len({c for s in r["steps"] if s["tool"] == "inspect_regions" for c in s["returned"]}) for r in looked]
    candidates = [len(r["context"]["candidates"]) for r in looked]
    latency = [r["latency_s"] for r in analyses if r.get("latency_s") is not None]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    # Line endings differ between a Windows checkout and WSL git, so they do not count as changes.
    dirty = subprocess.run(["git", "diff", "HEAD", "--quiet", "--ignore-cr-at-eol", "--", "src", "scripts"],
                           cwd=ROOT).returncode != 0
    summary = {
        "run": run_id,
        "mode": "solar" if use_llm else "program",
        "model": os.getenv("UPSTAGE_MODEL", "solar-mini4") if use_llm else None,
        "analyses": len(analyses),
        "detection_records": sum(r["kind"] == "detections" for r in records),
        "status": dict(Counter(r["status"] for r in analyses)),
        "source": dict(Counter(r["source"] for r in analyses)),
        "requests": sum(r.get("requests") or 0 for r in analyses),
        "lookups": {"analyses_with_lookup": len(looked), "inspected_dongs": sum(inspected),
                    "candidate_dongs": sum(candidates),
                    "inspected_all_candidates": sum(i == c for i, c in zip(inspected, candidates))},
        "dropped": dict(Counter(d.split(":")[0] for r in analyses for d in r.get("dropped") or [])),
        "tokens": {k: sum(int((r.get("usage") or {}).get(k) or 0) for r in analyses)
                   for k in ("prompt_tokens", "completion_tokens")},
        "latency_s": {"mean": round(statistics.mean(latency), 2),
                      "max": round(max(latency), 2)} if latency else None,
        "provenance": {
            "derived_from": f"outputs/runs/{run_id}/analysis.ndjson (simulation not rerun)",
            "analysis_sha256": digest(directory / "analysis.ndjson"),
            "original_briefing": f"outputs/runs/{run_id}/briefing.ndjson, made by the briefing code before the "
                                 "structured agent; kept unchanged",
            "original_briefing_sha256": digest(directory / "briefing.ndjson"),
            "derived_briefing_sha256": digest(target),
            "git_commit": commit,
            "uncommitted_code": dirty,
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "command": "python scripts/briefing-replay.py " + run_id + ("" if use_llm else " --program"),
        },
    }
    (results / f"briefing-replay-{run_id}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                                             encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("analyses", "status", "source", "requests", "lookups", "dropped",
                                              "tokens", "latency_s")}, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], "--program" not in sys.argv[2:])
