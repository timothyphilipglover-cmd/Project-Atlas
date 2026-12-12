#!/bin/sh
# Build Atlas.app (native window for the local dashboard) on macOS 13+.
#
#   macos/build-app.sh                 # -> macos/build/Atlas.app (universal: Apple silicon + Intel)
#   macos/build-app.sh --install       # also copy it to ~/Applications
#
# Needs the Xcode command line tools (xcode-select --install). The app records this
# checkout's path; it runs bin/atlas from here, so keep the checkout where it is (or set
# `defaults write com.projectatlas.app projectRoot /new/path`). Signed ad hoc for local use.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
OUT="$HERE/build"
APP="$OUT/Atlas.app"
VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -1)"

command -v swiftc >/dev/null || { echo "swiftc not found: run xcode-select --install" >&2; exit 1; }
[ -x "$ROOT/.venv/bin/python" ] || echo "note: $ROOT/.venv is missing; create it before opening the app (see README)" >&2

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$OUT/obj"
for arch in arm64 x86_64; do
  swiftc -O -target "$arch-apple-macos13.0" -framework Cocoa -framework WebKit \
    -o "$OUT/obj/Atlas-$arch" "$HERE/Atlas/main.swift"
done
lipo -create -output "$APP/Contents/MacOS/Atlas" "$OUT/obj/Atlas-arm64" "$OUT/obj/Atlas-x86_64"

# Icon: drawn from the repo's SVG if present, otherwise none (macOS shows a generic icon).
if [ -f "$HERE/Atlas/AppIcon.icns" ]; then cp "$HERE/Atlas/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"; fi

ROOT_XML="$(printf '%s' "$ROOT" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g')"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Atlas</string>
  <key>CFBundleDisplayName</key><string>Atlas</string>
  <key>CFBundleIdentifier</key><string>com.projectatlas.app</string>
  <key>CFBundleExecutable</key><string>Atlas</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>${VERSION:-0}</string>
  <key>CFBundleVersion</key><string>${VERSION:-0}</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.finance</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>Research / simulation only. Not advice; no real-money execution.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>AtlasProjectRoot</key><string>${ROOT_XML}</string>
</dict></plist>
PLIST
plutil -lint "$APP/Contents/Info.plist" >/dev/null
codesign --force --sign - "$APP" >/dev/null 2>&1 || echo "note: ad hoc signing failed; the app still runs locally" >&2
rm -rf "$OUT/obj"
echo "built $APP"
if [ "${1:-}" = "--install" ]; then
  mkdir -p "$HOME/Applications"
  rm -rf "$HOME/Applications/Atlas.app"
  cp -R "$APP" "$HOME/Applications/Atlas.app"
  echo "installed $HOME/Applications/Atlas.app"
fi
