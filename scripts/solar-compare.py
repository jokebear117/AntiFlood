"""Compare the earlier tool-loop evaluation with the planned analysis evaluation and draw the token comparison.

Run from the repository root after scripts/solar-cases.py (needs matplotlib: pip install -e .[report]):
    python scripts/solar-compare.py
Reads docs/results/solar/final/summary.json, docs/results/solar/planner/summary.json and judgments.json, and writes
docs/results/solar/planner/comparison.json and comparison.png.
"""

import json

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from antiflood.data import ROOT

SOLAR = ROOT / "docs/results/solar"
ORIGINAL = ("simple_lookup", "multi_condition_regions", "adaptive_persistence", "performance_cause", "insufficient_evidence",
            "drainage_sensitivity")
LABELS = ("max depth\nand time", "multi-condition\ndistricts", "flood after\nrain", "slow\nintervals", "observed\naccuracy",
          "drainage\nassumption")


def main():
    old = {row["case"]: row for row in json.loads((SOLAR / "final/summary.json").read_text(encoding="utf-8"))}
    new = {row["case"]: row for row in json.loads((SOLAR / "planner/summary.json").read_text(encoding="utf-8"))}
    judged = json.loads((SOLAR / "planner/judgments.json").read_text(encoding="utf-8"))
    rows = []
    for case in ORIGINAL:
        before, after = old[case], new[case]
        rows.append({"case": case, "old_requests": before["requests"], "new_requests": after["requests"],
                     "old_tokens": before["usage"]["prompt_tokens"] + before["usage"]["completion_tokens"],
                     "new_tokens": after["total_tokens"], "new_judgment_round1": judged["round1"][case][0],
                     "new_judgment_round2": (judged["round2"].get(case) or [None])[0]})
    first = [row for case, row in new.items() if "_round2" not in case]
    counts = {}
    for case, (verdict, _) in judged["round1"].items():
        counts.setdefault("round1", {}).setdefault(verdict, 0)
        counts["round1"][verdict] += 1
    final = {case: judged["round2"].get(case, value)[0] for case, value in judged["round1"].items()}
    for verdict in final.values():
        counts.setdefault("after_round2", {}).setdefault(verdict, 0)
        counts["after_round2"][verdict] += 1
    summary = {
        "original_six": rows,
        "original_six_tokens": {"old": sum(r["old_tokens"] for r in rows), "new": sum(r["new_tokens"] for r in rows)},
        "original_six_requests": {"old": sum(r["old_requests"] for r in rows), "new": sum(r["new_requests"] for r in rows)},
        "all_first_runs": {"cases": len(first), "requests": sum(r["requests"] for r in first),
                           "tokens": sum(r["total_tokens"] for r in first),
                           "max_requests": max(r["requests"] for r in first),
                           "median_seconds": sorted(r["total_seconds"] for r in first)[len(first) // 2],
                           "statements_rejected": sum(r["check_answer_statements_rejected"] for r in first)},
        "judgments": counts,
    }
    (SOLAR / "planner/comparison.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=150)
    x = range(len(rows))
    ax.bar([i - 0.2 for i in x], [r["old_tokens"] for r in rows], 0.4, label="tool loop (previous final evaluation)", color="#8A949C")
    ax.bar([i + 0.2 for i in x], [r["new_tokens"] for r in rows], 0.4, label="analysis plan (this evaluation, first run)", color="#245E85")
    ax.set_xticks(list(x), LABELS, fontsize=8)
    ax.set_ylabel("tokens per question")
    ax.legend(frameon=False, fontsize=8)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(SOLAR / "planner/comparison.png")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
