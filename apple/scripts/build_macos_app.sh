#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "$0")" && pwd -P)"
APPLE_DIR="$(cd -P "$SCRIPT_DIR/.." && pwd -P)"
REPO_DIR="$(cd -P "$APPLE_DIR/.." && pwd -P)"
APP_BUNDLE="$APPLE_DIR/build/CardAtlas.app"
JOBS="${SWIFT_BUILD_JOBS:-${CMAKE_BUILD_PARALLEL_LEVEL:-4}}"
if [[ ! "$JOBS" =~ ^[1-9][0-9]*$ ]]; then
  echo "Set SWIFT_BUILD_JOBS to a positive number of parallel jobs." >&2
  exit 2
fi
PYTHON="${REPO_DIR}/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="python3"
fi

echo "==> Generating app icons..."
"$PYTHON" -IB "$SCRIPT_DIR/generate_icon.py"

echo "==> Building the release macOS app..."
cd "$APPLE_DIR"
# When building with CommandLineTools only (no Xcode.app), prefer MacOSX26.sdk if MacOSX27.sdk lacks SwiftUIMacros
if [[ -z "${SDKROOT:-}" && ! -d "/Applications/Xcode.app" && -d "/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk" ]]; then
  export SDKROOT="/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk"
fi
# Request the same limit for scheduling and whole-module code generation.
# Some Swift Build toolchains append their own thread count. A coordinated
# build can select its engine explicitly for both the build and the lookup.
set -- -c release --jobs "$JOBS" -Xswiftc -num-threads -Xswiftc "$JOBS"
if [[ -n "${SWIFT_BUILD_SYSTEM:-}" ]]; then
  set -- "$@" --build-system "$SWIFT_BUILD_SYSTEM"
fi
swift build "$@" --product CardGradingApp
BIN_DIR="$(swift build "$@" --show-bin-path)"
BIN_PATH="$BIN_DIR/CardGradingApp"

echo "==> Assembling $APP_BUNDLE ..."
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$BIN_PATH" "$APP_BUNDLE/Contents/MacOS/CardAtlas"
chmod +x "$APP_BUNDLE/Contents/MacOS/CardAtlas"

if [[ -f "$APPLE_DIR/Resources/AppIcon.icns" ]]; then
  cp "$APPLE_DIR/Resources/AppIcon.icns" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
fi

cp "$APPLE_DIR/Info-macOS.plist" "$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleExecutable CardAtlas" "$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier com.trevormorgan.cardgrading.macos" "$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :CardGradingRepoPath string $REPO_DIR" "$APP_BUNDLE/Contents/Info.plist" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Set :CardGradingRepoPath $REPO_DIR" "$APP_BUNDLE/Contents/Info.plist"

echo -n "APPL????" > "$APP_BUNDLE/Contents/PkgInfo"

echo "==> Ad-hoc signing $APP_BUNDLE ..."
codesign --force --deep --sign - "$APP_BUNDLE"
codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"

echo "==> Done! Launch with: open \"$APP_BUNDLE\""
