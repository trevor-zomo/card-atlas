#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APPLE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PROJECT="$APPLE_DIR/CardGrading.xcodeproj"
SCHEME="CardGrading-iOS"
BUNDLE_ID="com.trevormorgan.cardgrading.ios"
DERIVED="$APPLE_DIR/build/DerivedData-iPhone"

# 1. Find a connected physical iPhone / iPad
DEVICE_JSON="$(mktemp)"
trap 'rm -f "$DEVICE_JSON"' EXIT
xcrun devicectl list devices --json-output "$DEVICE_JSON" >/dev/null

DEVICE_INFO="$(python3 - "$DEVICE_JSON" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
for dev in data.get("result", {}).get("devices", []):
    hw = dev.get("hardwareProperties", {})
    if hw.get("reality") != "physical":
        continue
    if hw.get("platform") not in ("iOS", "iPadOS"):
        continue
    conn = dev.get("connectionProperties", {})
    if conn.get("tunnelState") not in ("connected", "available", "disconnected") and not conn.get("pairingState") == "paired":
        continue
    udid = hw.get("udid") or dev.get("identifier")
    ident = dev.get("identifier")
    name = dev.get("deviceProperties", {}).get("name", "iPhone")
    print(f"{udid}\t{ident}\t{name}")
    break
PY
)"

if [[ -z "$DEVICE_INFO" ]]; then
  echo "No paired physical iPhone/iPad detected."
  echo "1. Plug your iPhone into this Mac via USB and tap 'Trust This Computer'."
  echo "2. On iPhone: Settings -> Privacy & Security -> Developer Mode -> ON (if prompted)."
  exit 1
fi

IFS=$'\t' read -r UDID DEV_ID DEV_NAME <<< "$DEVICE_INFO"
echo "==> Target device: $DEV_NAME ($UDID)"

# 2. Detect Development Team ID (override with DEVELOPMENT_TEAM=...)
TEAM="${DEVELOPMENT_TEAM:-}"
if [[ -z "$TEAM" ]]; then
  TEAM="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*(\([A-Z0-9]\{10\}\)).*/\1/p' | head -n 1 || true)"
fi
if [[ -z "$TEAM" ]]; then
  echo "No Apple code-signing identity found yet."
  echo "Open Xcode -> Settings -> Accounts -> '+' -> sign in with your Apple Account (free Personal Team works!), then re-run this script."
  exit 1
fi
echo "==> Using Development Team: $TEAM"

# 3. Build, sign, install, and launch on physical iPhone
echo "==> Building signed $SCHEME for $DEV_NAME..."
xcodebuild \
  -project "$PROJECT" \
  -scheme "$SCHEME" \
  -configuration Debug \
  -sdk iphoneos \
  -destination "id=$UDID" \
  -derivedDataPath "$DERIVED" \
  DEVELOPMENT_TEAM="$TEAM" \
  CODE_SIGN_STYLE=Automatic \
  -allowProvisioningUpdates \
  build

APP_PATH="$DERIVED/Build/Products/Debug-iphoneos/CardGrading.app"
echo "==> Installing $APP_PATH onto $DEV_NAME..."
xcrun devicectl device install app --device "$DEV_ID" "$APP_PATH"

echo "==> Launching CardGrading on $DEV_NAME..."
xcrun devicectl device process launch --device "$DEV_ID" "$BUNDLE_ID" || true
echo "==> Installed! On first launch, trust your Apple Account under iPhone Settings -> General -> VPN & Device Management."
