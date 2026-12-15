#!/bin/bash
# Build a drag-to-install DMG. No app is installed or launched on the builder.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$(uname -s)/$(uname -m)" = Darwin/arm64 ]] || { echo "Requires Apple Silicon"; exit 1; }
builder="${PYTHON:-python3.12}"
version="$(cat packaging/VERSION)"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
mkdir -p dist
stage="$(mktemp -d "$PWD/dist/stage.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
volume="$stage/volume"
app="$volume/Codex SlimBar.app"
resources="$app/Contents/Resources"
"$builder" -IB packaging/runtime.py "$app" "$@"
xcrun swift packaging/icon.swift "$stage/AppIcon.iconset"
iconutil -c icns -o "$resources/AppIcon.icns" "$stage/AppIcon.iconset"
flags=(-target arm64-apple-macosx13.0 -D PACKAGED -file-prefix-map "$PWD"=CodexSlim)
xcrun swiftc "${flags[@]}" -D ROUTE_TESTS bar/SystemRoute.swift bar/tests/SystemRouteTests.swift -o "$stage/route-tests"
"$stage/route-tests" --native-pac
xcrun swiftc "${flags[@]}" -O bar/SystemRoute.swift -o "$app/Contents/MacOS/system-route"
codesign --force --sign - --timestamp=none "$app/Contents/MacOS/system-route"
xcrun swiftc "${flags[@]}" bar/Packaged.swift bar/Monitor.swift bar/Stats.swift bar/tests/PackagedTests.swift -o "$stage/app-tests"
"$stage/app-tests"
xcrun swiftc "${flags[@]}" -O -o "$app/Contents/MacOS/CodexSlim" bar/{main,Monitor,ChangeWatcher,Stats,Panel,Packaged}.swift -framework Cocoa
plutil -lint "$app/Contents/Info.plist"
while IFS= read -r -d '' item; do
    codesign --force --sign - --timestamp=none "$item"
done < <(find "$resources/python" -type f \( -name '*.so' -o -name '*.dylib' -o -name python3.12 \) -print0)
codesign --force --sign - --timestamp=none "$app"
"$builder" -IB packaging/verify.py "$app"
ln -s /Applications "$volume/Applications"
cp packaging/Install.txt "$volume/安装说明.txt"
name="Codex-SlimBar-$version-arm64.dmg"
hdiutil create -quiet -fs HFS+ -volname 'Codex SlimBar' -format UDZO -srcfolder "$volume" "$stage/$name"
hdiutil verify -quiet "$stage/$name"
mv "$stage/$name" "dist/$name"
(cd dist && shasum -a 256 "$name" > "$name.sha256" && cat "$name.sha256")
