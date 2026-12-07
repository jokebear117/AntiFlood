#!/usr/bin/env bash
# Run one audit script in WSL against a frozen source tree and its own engine build.
#   AUDIT_SRC=<tree>/src AUDIT_ENGINE_DIR=/tmp/audit-engine bash scripts/audit/run.sh q1_terrain_synthetic.py
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export AUDIT_SRC="${AUDIT_SRC:-$REPO/src}"
TREE="$(cd "$AUDIT_SRC/.." && pwd)"
BUILD="${AUDIT_ENGINE_DIR:-/tmp/audit-engine}"
if [ ! -f "$BUILD/antiflood_engine.so" ]; then
  cmake -S "$TREE/engine" -B "$BUILD" -DCMAKE_BUILD_TYPE=Release >/dev/null
  cmake --build "$BUILD" >/dev/null
fi
export ANTIFLOOD_ENGINE="$BUILD/antiflood_engine.so"
export ANTIFLOOD_DATASET="${ANTIFLOOD_DATASET:-$REPO/Dataset}"
export PYTHONPATH="$AUDIT_SRC"
PY="${AUDIT_PYTHON:-$HOME/.venvs/antiflood/bin/python}"
cd "$HERE"
exec "$PY" "$@"
