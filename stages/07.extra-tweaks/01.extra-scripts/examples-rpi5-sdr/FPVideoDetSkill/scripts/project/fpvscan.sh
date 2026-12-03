#!/usr/bin/env bash
# Launcher: ./fpvscan.sh            -> GUI
#           ./fpvscan.sh run ...    -> headless pipeline (see --help)
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -x "$here/.venv/bin/python" ]; then
    echo "No virtual environment yet. Create it with:" >&2
    echo "  python3 -m venv $here/.venv && $here/.venv/bin/pip install -r $here/requirements.txt" >&2
    exit 1
fi
export PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}"
exec "$here/.venv/bin/python" -m fpvscan "$@"
