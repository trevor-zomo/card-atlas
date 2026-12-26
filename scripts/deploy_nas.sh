#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
NAS_HOST="${NAS_HOST:-nas}"
CT_ID="${CT_ID:-107}"
SYNC_LIBRARY=0
[[ "$CT_ID" =~ ^[0-9]+$ ]] || exit 2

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
TEMP="$(mktemp -d /tmp/card-grading-src.XXXXXXXX)"
trap 'rm -rf "$TEMP"' EXIT
TMP_TAR="$TEMP/source.tar.gz"
if [[ "$SYNC_LIBRARY" -eq 1 ]]; then
  echo "==> Building and verifying the local library snapshot..."
  PYTHONPATH="$REPO_DIR/src" "$REPO_DIR/.venv/bin/python" "$SCRIPT_DIR/library_snapshot.py" \
    prepare "$REPO_DIR/my_cards" "$TEMP"
fi
tar -C "$REPO_DIR" \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.egg-info' \
  -czf "$TMP_TAR" \
  Dockerfile .dockerignore docker-compose.yml pyproject.toml README.md LICENSE src

echo "==> Uploading source to ${NAS_HOST} (CT ${CT_ID}:/opt/card-grading)..."
ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- mkdir -p /opt/card-grading"
ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- sh -c 'rm -rf /opt/card-grading/src && tar -xzf - -C /opt/card-grading'" < "$TMP_TAR"

echo "==> Building the image inside CT ${CT_ID}..."
ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- sh -c 'cd /opt/card-grading && docker compose build'"

if [[ "$SYNC_LIBRARY" -eq 1 ]]; then
  echo "==> Staging a verified snapshot on the NAS..."
  parent=/data/apps/card-grading
  stage="$(ssh "$NAS_HOST" "sudo mktemp -d $parent/.library.XXXXXXXX")"
  [[ "$stage" =~ ^/data/apps/card-grading/\.library\.[A-Za-z0-9]+$ ]] || exit 1
  rsync -a --progress --exclude='.DS_Store' --exclude='cards.csv.lock' \
    --exclude='*-wal' --exclude='*-shm' --exclude='*-journal' --rsync-path="sudo rsync" \
    "$TEMP/my_cards/" "$NAS_HOST:$stage/"
  ssh "$NAS_HOST" "sudo chown -R 100000:100000 '$stage'"
fi

# What the app has been asked to do and has not finished. Nothing when no app runs there or it does not answer.
running_jobs() {
  ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- docker exec -i card-grading-backend python -" 2>/dev/null <<'PY' || true
import json, os, urllib.request
token = os.environ.get("CARD_GRADING_APP_TOKEN", "")
question = urllib.request.Request("http://127.0.0.1:8765/api/jobs", headers={"Authorization": "Bearer " + token})
jobs = json.load(urllib.request.urlopen(question, timeout=15)).values()
print(", ".join(job["name"] for job in jobs
                if isinstance(job, dict) and job.get("state") == "running" and not job.get("automatic")))
PY
}

# A new container ends what the old one does: a scan would stop halfway through its stack
jobs="$(running_jobs)"
if [[ -n "$jobs" && "${FORCE:-0}" != 1 ]]; then
  echo "The app is busy ($jobs). The new version is built but not started." >&2
  echo "Run this again when that has finished, or with FORCE=1 to end it now." >&2
  exit 1
fi

if [[ "$SYNC_LIBRARY" -eq 1 ]]; then
  echo "==> Verifying the staged restore before switching. Previous library will remain at $stage"
  ssh "$NAS_HOST" "sudo python3 - activate '$stage' '$parent/my_cards' --ct $CT_ID" < "$SCRIPT_DIR/library_snapshot.py"
else
  echo "==> Starting container inside CT ${CT_ID}..."
  ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- sh -c 'cd /opt/card-grading && docker compose up -d'"
fi

CT_IP="$(ssh "$NAS_HOST" "sudo pct exec ${CT_ID} -- ip -4 -o addr show dev eth0 | awk '{print \$4}' | cut -d/ -f1 | head -n 1")"
echo "==> Verifying http://${CT_IP}:8765/api/ping ..."
sleep 2
curl -fsS "http://${CT_IP}:8765/api/ping"
echo ""
echo "==> Done! CardGrading backend is running at http://${CT_IP}:8765 (and http://card-grading.local:8765)"
