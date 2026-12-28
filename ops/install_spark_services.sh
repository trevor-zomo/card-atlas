#!/usr/bin/env bash
# Install and enable auto-starting systemd user units & Docker Compose files on Spark #1 and Spark #2.
# Safe to run while training is active: never touches training containers or tmux training queues.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SPARK1_HOST="${SPARK1_HOST:-sparky1}"
SPARK2_HOST="${SPARK2_HOST:-sparky2}"
# The machines are known by name (~/.ssh/config, and .local names that the network answers for). Such a name
# is not always answered: the check then asks at the address that the router keeps for the machine (README.md)
SPARK1_ADDR="${SPARK1_ADDR:-192.168.4.59}"
SPARK2_ADDR="${SPARK2_ADDR:-192.168.4.213}"
APP_ADDR="${APP_ADDR:-192.168.4.226}"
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

# The units belong to a user, and a user's units run only while that user is logged in unless "lingering"
# is on for them: without it nothing starts at boot. Turned on where it is off; the install stops when
# that cannot be done, instead of saying that the services start at boot when they would not.
# shellcheck disable=SC2016  # (the variables are the remote machine's)
ENSURE_LINGER='
  if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
    loginctl enable-linger "$USER" 2>/dev/null || sudo -n loginctl enable-linger "$USER" 2>/dev/null || true
  fi
  if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
    echo "Lingering is off for $USER on $(hostname): the services would not start at boot." >&2
    echo "Run on that machine: sudo loginctl enable-linger $USER   (then run this again)" >&2
    exit 1
  fi
'

# What one Spark says of its services. A machine that is off or a command that fails there is said, and the
# rest of the check goes on: this is run when something is down
spark_status() {
  local host="$1" addr="$2" units="$3"
  echo "=== $4 ($host) ==="
  local ask="
    for unit in $units; do
      printf '  %-24s %s\n' \"\$unit\" \"\$(systemctl --user is-active \"\$unit\" 2>&1)\"
    done
    printf '  %-24s %s\n' 'starts at boot (linger)' \"\$(loginctl show-user \"\$USER\" -p Linger --value 2>/dev/null || echo unknown)\"
    docker ps --format '  docker: {{.Names}} | {{.Status}}' 2>/dev/null || echo '  docker: does not answer'
  "
  # shellcheck disable=SC2029  # (the units are named here, and listed there)
  ssh -o BatchMode=yes -o ConnectTimeout=5 "$host" "$ask" 2>/dev/null \
    || ssh -o BatchMode=yes -o ConnectTimeout=5 -o HostName="$addr" "$host" "$ask" \
    || echo "  NOT REACHED: ssh to $host failed, by its name and at $addr"
}

# The answer of a service: asked by the name of its machine, and at its address when the name gets none
http_status() {
  local name="$1" addr="$2" rest="$3" code
  # (curl writes 000 itself when nothing answers)
  code="$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://$name$rest" || true)"
  if [[ "${code:-000}" == "000" ]]; then
    code="$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://$addr$rest" || true)"
    [[ "${code:-000}" != "000" ]] && code="$code at $addr (the name $name gets no answer from here)"
  fi
  printf '  %-42s HTTP %s\n' "http://$name$rest" "${code:-000}"
}

if [[ "$MODE" == "status" ]]; then
  spark_status "$SPARK1_HOST" "$SPARK1_ADDR" "spark-exporter.service spark-monitor.service" "Spark #1"
  spark_status "$SPARK2_HOST" "$SPARK2_ADDR" "spark-exporter.service" "Spark #2"
  echo "=== HTTP Health ==="
  http_status sparky1.local "$SPARK1_ADDR" ":6007/health"
  http_status sparky2.local "$SPARK2_ADDR" ":8002/health"
  http_status sparky2.local "$SPARK2_ADDR" ":6006/"
  http_status card-grading.local "$APP_ADDR" ":8765/api/ping"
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
run_cmd ssh -o BatchMode=yes "$SPARK1_HOST" "$ENSURE_LINGER"'
  tmux kill-session -t spark-exporter 2>/dev/null || true
  tmux kill-session -t spark-monitor 2>/dev/null || true
  systemctl --user daemon-reload
  systemctl --user enable --now spark-exporter.service spark-monitor.service
  # (asked for both at once, systemctl is content with one)
  systemctl --user is-active spark-exporter.service && systemctl --user is-active spark-monitor.service
'

echo "==> Installing Spark #2 compose + systemd user service on $SPARK2_HOST ..."
run_cmd ssh -o BatchMode=yes "$SPARK2_HOST" \
  'mkdir -p ~/.config/systemd/user ~/card-grading/ops ~/card-grading/logs'
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/spark2/docker-compose.yml" "$SPARK2_HOST:~/card-grading/ops/docker-compose.yml"
run_cmd scp -o BatchMode=yes \
  "$SCRIPT_DIR/systemd/spark2-exporter.service" "$SPARK2_HOST:~/.config/systemd/user/spark-exporter.service"
run_cmd ssh -o BatchMode=yes "$SPARK2_HOST" "$ENSURE_LINGER"'
  tmux kill-session -t spark-exporter 2>/dev/null || true
  systemctl --user daemon-reload
  systemctl --user enable --now spark-exporter.service
  systemctl --user is-active spark-exporter.service
'

echo "==> Done! The telemetry & monitor services start at boot as systemd user units (lingering is on for both users)."
