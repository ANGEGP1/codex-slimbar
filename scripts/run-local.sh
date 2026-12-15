#!/bin/bash
# Foreground only. All runtime state stays outside the checkout.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
    echo "Use a native terminal on an Apple Silicon Mac." >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
    echo "Run ./scripts/setup.sh first." >&2
    exit 1
fi
exec .venv/bin/python -IB scripts/standalone.py "$@"
