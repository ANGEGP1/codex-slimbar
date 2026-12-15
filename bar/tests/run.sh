#!/bin/bash
# Local, offscreen tests. No connections or changes to the running app.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 || "$(sw_vers -productVersion | cut -d. -f1)" -lt 13 ]]; then
    echo "Requires macOS 13+ and a native Apple Silicon (arm64) shell." >&2
    exit 1
fi
out="$(mktemp -d "${TMPDIR:-/tmp}/slimbar-tests.XXXXXXXX")"
trap 'rm -rf "$out"' EXIT
sources=(Stats.swift ChangeWatcher.swift Monitor.swift Panel.swift)
for name in Stats ChangeWatcher Monitor Panel; do
    xcrun swiftc -target arm64-apple-macosx13.0 "${sources[@]}" "tests/${name}Tests.swift" -o "$out/$name"
    (cd "$out" && "./$name")
done
