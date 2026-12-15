#!/bin/bash
# Install only into this project's virtual environment. Never install a CA.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 || "$(sw_vers -productVersion | cut -d. -f1)" -lt 13 ]]; then
    echo "Requires macOS 13+ and a native Apple Silicon (arm64) shell." >&2
    exit 1
fi
if [[ -L .venv || ( -d .venv && ! -f .venv/pyvenv.cfg ) ]]; then
    echo "Expected an isolated .venv directory in this checkout." >&2
    exit 1
fi
if [[ ! -d .venv ]]; then
    command -v python3.12 >/dev/null || { echo "Install native Python 3.12 first." >&2; exit 1; }
    python3.12 -IB scripts/standalone.py --check
    python3.12 -IB -m venv .venv
fi
.venv/bin/python -IB scripts/standalone.py --check
.venv/bin/python -IB -m pip --isolated --require-virtualenv install --only-binary=:all: -r requirements.txt
.venv/bin/python -IB -m pip --isolated check
echo "Ready. Run ./scripts/run-local.sh to preview changes."
