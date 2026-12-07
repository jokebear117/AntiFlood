#!/usr/bin/env bash
# Final regression set on the current working tree. Each check's output goes to docs/results/final-review/regression/,
# audit JSON goes to outputs/audit/final/ so the audit-time results in outputs/audit/independent/ stay as they were.
#   RUN=<aligned run id> PAIR=<reference/optimized run id> SMALL=<small completed run> bash scripts/audit/final_regression.sh
set -uo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO"
source "$HOME/.venvs/antiflood/bin/activate"
LOGS="$REPO/docs/results/final-review/regression"
mkdir -p "$LOGS"
export PYTHONPATH="$REPO/src" PYTHONIOENCODING=utf-8
export AUDIT_OUT="$REPO/outputs/audit/final" AUDIT_ENGINE_DIR="$REPO/build/engine-linux"
SUMMARY="$LOGS/summary.tsv"
printf "check\texit\tseconds\n" > "$SUMMARY"

check() {
  local name="$1"; shift
  local began=$SECONDS
  "$@" > "$LOGS/$name.log" 2>&1
  local code=$?
  printf "%s\t%s\t%s\n" "$name" "$code" "$((SECONDS - began))" | tee -a "$SUMMARY"
}

check check-blocks python scripts/check-blocks.py
check check-stream python scripts/check-stream.py
check check-frozen-inputs python scripts/check-frozen-inputs.py
check check-analysis python scripts/check-analysis.py "$RUN"
check check-whatif python scripts/check-whatif.py "${RUN}_00100"
for audit in q1_terrain_synthetic.py q1_real_dem.py q2_rainfall.py q3_q4_balance_state.py q5_equivalence.py q6_stream.py; do
  check "audit-${audit%.py}" bash scripts/audit/run.sh "$audit"
done
check audit-q3_deep_cells bash scripts/audit/run.sh q3_deep_cells.py "$RUN"
check audit-q7_analysis bash scripts/audit/run.sh q7_analysis.py "$RUN" "$PAIR" "$SMALL"
