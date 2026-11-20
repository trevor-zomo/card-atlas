#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PROJECT="$APPLE_DIR/CardGrading.xcodeproj"
SCHEME="CardGrading-iOS"
BUNDLE_ID="com.trevormorgan.cardgrading.ios"
DERIVED="$APPLE_DIR/build/DerivedData-iOS"

if ! xcodebuild -version >/dev/null 2>&1; then
  echo "Xcode is not installed or not selected."
  echo "1. Install Xcode from the Mac App Store."
  echo "2. Run: sudo xcode-select -s /Applications/Xcode.app/Contents/Developer"
  echo "3. Run: sudo xcodebuild -license accept"
  echo "4. Re-run: $0"
  exit 1
fi

# Pick the first available booted iPhone Simulator, or else the newest available iPhone
UDID="${IOS_SIM_UDID:-}"
if [[ -z "$UDID" ]]; then
  UDID="$(xcrun simctl list devices available -j | python3 -c '
import json, sys
data = json.load(sys.stdin)
booted, fallback = [], []
for runtime, devs in sorted(data.get("devices", {}).items(), reverse=True):
    if "iOS" not in runtime:
        continue
    for d in devs:
        if not d.get("isAvailable"):
            continue
        if "iPhone" in d.get("name", ""):
            (booted if d.get("state") == "Booted" else fallback).append(d["udid"])
print((booted or fallback or [""])[0])
')"
fi

if [[ -z "$UDID" ]]; then
  echo "No iOS Simulator runtime found. Install one via: xcodebuild -downloadPlatform iOS"
  exit 1
fi

echo "==> Booting iOS Simulator ($UDID)..."
xcrun simctl boot "$UDID" 2>/dev/null || true
DEV_DIR="$(xcode-select -p)"
if [[ -d "$DEV_DIR/Applications/Simulator.app" ]]; then
  open "$DEV_DIR/Applications/Simulator.app" || true
elif [[ -d "$DEV_DIR/../Applications/DeviceHub.app" ]]; then
  open "$DEV_DIR/../Applications/DeviceHub.app" || true
else
  open -a Simulator 2>/dev/null || open -a DeviceHub 2>/dev/null || true
fi

echo "==> Building $SCHEME for iOS Simulator..."
xcodebuild \
  -project "$PROJECT" \
  -scheme "$SCHEME" \
  -configuration Debug \
  -sdk iphonesimulator \
  -destination "id=$UDID" \
  -derivedDataPath "$DERIVED" \
  CODE_SIGNING_ALLOWED=NO \
  build

APP_PATH="$DERIVED/Build/Products/Debug-iphonesimulator/CardGrading.app"
echo "==> Installing and launching $APP_PATH ..."
xcrun simctl install "$UDID" "$APP_PATH"
xcrun simctl launch "$UDID" "$BUNDLE_ID"
echo "==> Launched CardGrading on iOS Simulator ($UDID)!"
