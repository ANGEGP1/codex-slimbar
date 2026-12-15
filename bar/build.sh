#!/bin/bash
# 编译并打包 CodexSlimBar.app（必须打 bundle，裸二进制在 macOS 26+ 不出菜单栏图标）
set -euo pipefail
cd "$(dirname "$0")"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 || "$(sw_vers -productVersion | cut -d. -f1)" -lt 13 ]]; then
    echo "Requires macOS 13+ and a native Apple Silicon (arm64) shell." >&2
    exit 1
fi
[[ $# -le 1 ]] || { echo "Usage: build.sh [--managed]" >&2; exit 64; }
case "${1:-}" in
    "") profile=STANDALONE; identifier=local.codex-slim.standalone ;;
    --managed) profile=MANAGED; identifier=local.codex-slim.bar ;;
    *) echo "Usage: build.sh [--managed]" >&2; exit 64 ;;
esac
# Build into a fresh staging directory. Keep the previous signed bundle until verification.
stage="$(mktemp -d "$PWD/.bar-build.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
bundle="$stage/CodexSlimBar.app"
mkdir -p "$bundle/Contents/MacOS"
xcrun swiftc -D "$profile" -target arm64-apple-macosx13.0 -O -o "$stage/CodexSlimBar" main.swift Stats.swift ChangeWatcher.swift Monitor.swift Panel.swift -framework Cocoa
[[ "$(xcrun lipo -archs "$stage/CodexSlimBar")" == arm64 ]]
cp "$stage/CodexSlimBar" "$bundle/Contents/MacOS/CodexSlimBar"
cat > "$bundle/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleExecutable</key><string>CodexSlimBar</string>
  <key>CFBundleIdentifier</key><string>$identifier</string>
  <key>CFBundleName</key><string>Codex SlimBar</string>
  <key>CFBundleDisplayName</key><string>Codex SlimBar</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.6.1</string>
  <key>CFBundleVersion</key><string>15</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict></plist>
PL
plutil -lint "$bundle/Contents/Info.plist" >/dev/null
codesign --force --sign - "$bundle"
codesign --verify --strict "$bundle"
if [[ -d CodexSlimBar.app ]]; then
    mv CodexSlimBar.app "$stage/previous.app"
fi
if ! mv "$bundle" CodexSlimBar.app; then
    if [[ -d "$stage/previous.app" ]]; then mv "$stage/previous.app" CodexSlimBar.app; fi
    exit 1
fi
mv "$stage/CodexSlimBar" CodexSlimBar
echo "built: $(pwd)/CodexSlimBar.app"
