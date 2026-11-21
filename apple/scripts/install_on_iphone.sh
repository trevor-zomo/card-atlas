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
    if hw.get("reality") == "simulated":
        continue
    if hw.get("platform") not in ("iOS", "iPadOS"):
        continue
    conn = dev.get("connectionProperties", {})
    udid = hw.get("udid") or dev.get("identifier")
    ident = dev.get("identifier")
    name = dev.get("deviceProperties", {}).get("name", "iPhone")
    pairing = conn.get("pairingState", "")
    dev_mode = dev.get("deviceProperties", {}).get("developerModeStatus") or ""
    print(f"{udid}\t{ident}\t{name}\t{pairing}\t{dev_mode}")
    break
PY
)"

if [[ -z "$DEVICE_INFO" ]]; then
  echo "No physical iPhone/iPad detected."
  echo "1. Plug your iPhone into this Mac via USB and tap 'Trust This Computer'."
  echo "2. On iPhone: Settings -> Privacy & Security -> Developer Mode -> ON (if prompted)."
  exit 1
fi

IFS=$'\t' read -r UDID DEV_ID DEV_NAME PAIRING_STATE DEV_MODE <<< "$DEVICE_INFO"
echo "==> Target device: $DEV_NAME ($UDID) [pairing: ${PAIRING_STATE:-unknown}, developer mode: ${DEV_MODE:-unknown}]"

if [[ "$PAIRING_STATE" == "unpaired" ]]; then
  echo "==> Pairing with $DEV_NAME — unlock your iPhone and tap 'Trust This Computer'..."
  xcrun devicectl manage pair --device "$DEV_ID"
fi

# 2. Detect Development Team ID (override with DEVELOPMENT_TEAM=...)
TEAM="${DEVELOPMENT_TEAM:-}"
if [[ -z "$TEAM" ]]; then
  TEAM="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*(\([A-Z0-9]\{10\}\)).*/\1/p' | head -n 1 || true)"
fi
if [[ -z "$TEAM" ]]; then
  TEAM="$(python3 - <<'PY'
import plistlib, subprocess
try:
    pl = plistlib.loads(subprocess.check_output(["defaults", "export", "com.apple.dt.Xcode", "-"]))
    for v in (pl.get("IDEProvisioningTeamByIdentifier") or {}).values():
        items = v if isinstance(v, list) else [v]
        for item in items:
            if isinstance(item, dict) and item.get("teamID"):
                print(item["teamID"])
                raise SystemExit(0)
except Exception:
    pass
PY
)"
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
