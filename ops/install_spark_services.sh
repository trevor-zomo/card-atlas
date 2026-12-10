#!/usr/bin/env bash
# Install and enable auto-starting systemd user units & Docker Compose files on Spark #1 and Spark #2.
# Safe to run while training is active: never touches training containers or tmux training queues.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SPARK1_HOST="${SPARK1_HOST:-sparky1}"
SPARK2_HOST="${SPARK2_HOST:-sparky2}"
MODE="install"

usage() {
  cat <<'HELP'
Usage: ops/install_spark_services.sh [--dry-run | --status]
  (default)   Install systemd user units + docker-compose files on Spark #1 and Spark #2,
              migrate exporter/monitor out of tmux, and enable boot auto-start.
  --dry-run   Print planned commands without contacting either Spark.
  --status    Check live health of NAS, Spark #1, and Spark #2 services.
HELP
}

for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE="dry-run" ;;
    --status) MODE="status" ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done

run_cmd() {
  if [[ "$MODE" == "dry-run" ]]; then
    printf '  [dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

if [[ "$MODE" == "status" ]]; then
  echo "=== Spark #1 ($SPARK1_HOST) ==="
  ssh -o BatchMode=yes -o ConnectTimeout=5 "$SPARK1_HOST" '
    systemctl --user is-active spark-exporter.service spark-monitor.service || true
    docker ps --format "  docker: {{.Names}} | {{.Status}}"
  '
  echo "=== Spark #2 ($SPARK2_HOST) ==="
  ssh -o BatchMode=yes -o ConnectTimeout=5 "$SPARK2_HOST" '
    systemctl --user is-active spark-exporter.service || true
    docker ps --format "  docker: {{.Names}} | {{.Status}}"
  '
  echo "=== HTTP Health ==="
  for url in \
    "http://sparky1.local:6007/health" \
    "http://sparky2.local:8002/health" \
    "http://sparky2.local:6006/" \
    "http://card-grading.local:8765/api/ping"; do
    code="$(curl -sS -m 3 -o /dev/null -w '%{http_code}' "$url" || echo "000")"
    printf '  %-42s HTTP %s\n' "$url" "$code"
  done
  exit 0
fi

echo "==> Installing Spark #1 compose + systemd user services on $SPARK1_HOST ..."
run_cmd ssh -o BatchMode=yes "$SPARK1_HOST" \
  'mkdir -p ~/.config/systemd/user ~/card-grading/ops ~/card-grading/logs'
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/spark1/docker-compose.yml" "$SPARK1_HOST:~/card-grading/ops/docker-compose.yml"
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/systemd/spark1-exporter.service" "$SPARK1_HOST:~/.config/systemd/user/spark-exporter.service"
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/systemd/spark1-monitor.service" "$SPARK1_HOST:~/.config/systemd/user/spark-monitor.service"
run_cmd ssh -o BatchMode=yes "$SPARK1_HOST" '
  tmux kill-session -t spark-exporter 2>/dev/null || true
  tmux kill-session -t spark-monitor 2>/dev/null || true
  systemctl --user daemon-reload
  systemctl --user enable --now spark-exporter.service spark-monitor.service
  systemctl --user is-active spark-exporter.service spark-monitor.service
'

echo "==> Installing Spark #2 compose + systemd user service on $SPARK2_HOST ..."
run_cmd ssh -o BatchMode=yes "$SPARK2_HOST" \
  'mkdir -p ~/.config/systemd/user ~/card-grading/ops ~/card-grading/logs'
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/spark2/docker-compose.yml" "$SPARK2_HOST:~/card-grading/ops/docker-compose.yml"
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/systemd/spark2-exporter.service" "$SPARK2_HOST:~/.config/systemd/user/spark-exporter.service"
run_cmd ssh -o BatchMode=yes "$SPARK2_HOST" '
  tmux kill-session -t spark-exporter 2>/dev/null || true
  systemctl --user daemon-reload
  systemctl --user enable --now spark-exporter.service
  systemctl --user is-active spark-exporter.service
'

echo "==> Done! All telemetry & monitor services now auto-start on boot via systemd user units (Linger=yes)."
