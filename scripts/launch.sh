#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
runner="$PWD/.venv/bin/python"
if [ ! -x "$runner" ]; then
    runner="$HOME/.venvs/antiflood/bin/python"
fi
# A shared environment may have an editable install of another checkout.
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
library="$PWD/outputs/engine/install/lib/libsfincs.so"
if [ -f "$library" ]; then
    export SFINCS_LIBRARY="${SFINCS_LIBRARY:-$library}"
fi
if [ ! -x "$runner" ]; then
    echo 'AntiFlood Python environment is missing. Follow docs/RUNNING.md once in your default WSL distribution.'
    exit 1
fi
exec "$runner" -m antiflood.launch
