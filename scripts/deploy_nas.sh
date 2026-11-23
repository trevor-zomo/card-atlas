#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
NAS_HOST="${NAS_HOST:-nas}"
CT_ID="${CT_ID:-107}"
SYNC_LIBRARY=0

for arg in "$@"; do
  case "$arg" in
    --sync-library) SYNC_LIBRARY=1 ;;
    *)
      echo "Usage: $0 [--sync-library]" >&2
      exit 1
      ;;
  esac
done

echo "==> Packaging CardGrading backend source..."
TMP_TAR="$(mktemp /tmp/card-grading-src.XXXXXX.tar.gz)"
trap 'rm -f "$TMP_TAR"' EXIT
tar -C "$REPO_DIR" \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.egg-info' \
  -czf "$TMP_TAR" \
  Dockerfile .dockerignore docker-compose.yml pyproject.toml README.md src

echo "==> Uploading source to ${NAS_HOST} (CT ${CT_ID}:/opt/card-grading)..."
ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- mkdir -p /opt/card-grading"
ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- sh -c 'rm -rf /opt/card-grading/src && tar -xzf - -C /opt/card-grading'" < "$TMP_TAR"

if [[ "$SYNC_LIBRARY" -eq 1 ]]; then
  echo "==> Syncing my_cards/ to ${NAS_HOST}:/data/apps/card-grading/my_cards/..."
  rsync -av --progress --exclude='.DS_Store' \
    --rsync-path="sudo rsync" \
    "$REPO_DIR/my_cards/" \
    "${NAS_HOST}:/data/apps/card-grading/my_cards/"
  ssh "$NAS_HOST" "sudo chown -R 100000:100000 /data/apps/card-grading/my_cards"
fi

echo "==> Building and starting container inside CT ${CT_ID}..."
ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- sh -c 'cd /opt/card-grading && docker compose up -d --build'"

CT_IP="$(ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- ip -4 -o addr show dev eth0 | awk '{print \$4}' | cut -d/ -f1 | head -n 1")"
echo "==> Verifying http://${CT_IP}:8765/api/ping ..."
sleep 2
curl -fsS "http://${CT_IP}:8765/api/ping"
echo ""
echo "==> Done! CardGrading backend is running at http://${CT_IP}:8765 (and http://card-grading.local:8765)"
