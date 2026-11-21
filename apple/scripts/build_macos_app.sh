#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_DIR="$(cd "$APPLE_DIR/.." && pwd)"
APP_BUNDLE="$APPLE_DIR/build/CardGrading.app"
PYTHON="${REPO_DIR}/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  PYTHON="python3"
fi

echo "==> Generating app icons..."
"$PYTHON" "$SCRIPT_DIR/generate_icon.py"

echo "==> Building release macOS binary (Swift native build system)..."
cd "$APPLE_DIR"
# When building with CommandLineTools only (no Xcode.app), prefer MacOSX26.sdk if MacOSX27.sdk lacks SwiftUIMacros
if [[ -z "${SDKROOT:-}" && ! -d "/Applications/Xcode.app" && -d "/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk" ]]; then
  export SDKROOT="/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk"
fi
swift build --build-system native -c release --product CardGradingApp
BIN_DIR="$(swift build --build-system native -c release --show-bin-path)"
BIN_PATH="$BIN_DIR/CardGradingApp"

echo "==> Assembling $APP_BUNDLE ..."
rm -rf "$APP_BUNDLE"
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$BIN_PATH" "$APP_BUNDLE/Contents/MacOS/CardGradingApp"
chmod +x "$APP_BUNDLE/Contents/MacOS/CardGradingApp"

if [[ -f "$APPLE_DIR/Resources/AppIcon.icns" ]]; then
  cp "$APPLE_DIR/Resources/AppIcon.icns" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
fi

cp "$APPLE_DIR/Info-macOS.plist" "$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleExecutable CardGradingApp" "$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier com.trevormorgan.cardgrading.macos" "$APP_BUNDLE/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :CardGradingRepoPath string $REPO_DIR" "$APP_BUNDLE/Contents/Info.plist" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Set :CardGradingRepoPath $REPO_DIR" "$APP_BUNDLE/Contents/Info.plist"

echo -n "APPL????" > "$APP_BUNDLE/Contents/PkgInfo"

echo "==> Ad-hoc signing $APP_BUNDLE ..."
codesign --force --deep --sign - "$APP_BUNDLE"
codesign --verify --verbose=2 "$APP_BUNDLE"

echo "==> Done! Launch with: open \"$APP_BUNDLE\""
