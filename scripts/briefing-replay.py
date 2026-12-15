"""Build a derived Replay briefing for a finished run with the current briefing code, beside the original record.

    python scripts/briefing-replay.py <run_id> [--program]

Replays the situation monitor over outputs/runs/<run_id>/analysis.ndjson and sends every briefing to Solar through
a single structured submission (--program builds every briefing from the program, without Solar). The simulation is not run.
Writes briefing-structured.ndjson and briefing-replay.json inside the run directory.
The dashboard prefers the structured record. Existing briefings are never overwritten.
"""

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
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
    target = directory / b.DERIVED
    report = directory / "briefing-replay.json"
    if target.exists() or report.exists():
        raise SystemExit("Derived briefing already exists. Use a fresh run directory.")
    if use_llm and not b.solar_configured():
        raise SystemExit("UPSTAGE_API_KEY is not set; use --program for program briefings.")
    records, _, _ = b.replay(directory, b.ask_solar if use_llm else None)
    with target.open("x", encoding="utf-8") as out:
        for record in records:
            out.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    analyses = [r for r in records if r["kind"] == "analysis"]
    asked = [r for r in analyses if r.get("context")]
    latency = [r["latency_s"] for r in analyses if r.get("latency_s") is not None]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    # Line endings differ between a Windows checkout and WSL git, so they do not count as changes.
    dirty = None
    if commit:
        diff = subprocess.run(["git", "diff", "HEAD", "--quiet", "--ignore-cr-at-eol", "--", "src", "scripts"],
                              cwd=ROOT, capture_output=True)
        if diff.returncode in (0, 1):
            dirty = bool(diff.returncode)
    summary = {
        "run": run_id,
        "mode": "solar" if use_llm else "program",
        "model": os.getenv("UPSTAGE_MODEL", "solar-mini4") if use_llm else None,
        "analyses": len(analyses),
        "detection_records": sum(r["kind"] == "detections" for r in records),
        "status": dict(Counter(r["status"] for r in analyses)),
        "source": dict(Counter(r["source"] for r in analyses)),
        "requests": sum(r.get("requests") or 0 for r in analyses),
        "input": {"dongs": sum(len(r["regions_sent"]) for r in asked),
                  "extra_examples": sum(bool(r["extra_region"]) for r in asked)},
        "dropped": dict(Counter(d.split(":")[0] for r in analyses for d in r.get("dropped") or [])),
        "tokens": {k: sum(int((r.get("usage") or {}).get(k) or 0) for r in analyses)
                   for k in ("prompt_tokens", "completion_tokens")},
        "latency_s": {"mean": round(statistics.mean(latency), 2),
                      "max": round(max(latency), 2)} if latency else None,
        "provenance": {
            "derived_from": "analysis.ndjson (simulation not rerun)",
            "analysis_sha256": digest(directory / "analysis.ndjson"),
            "original_briefing": "briefing.ndjson" if (directory / "briefing.ndjson").is_file() else None,
            "original_briefing_sha256": digest(directory / "briefing.ndjson"),
            "derived_briefing_sha256": digest(target),
            "git_commit": commit or None,
            "uncommitted_code": dirty,
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "command": "python scripts/briefing-replay.py " + run_id + ("" if use_llm else " --program"),
        },
    }
    report.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("analyses", "status", "source", "requests", "input", "dropped",
                                              "tokens", "latency_s")}, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], "--program" not in sys.argv[2:])
