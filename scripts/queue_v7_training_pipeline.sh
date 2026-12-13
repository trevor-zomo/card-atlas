#!/usr/bin/env bash
# Run on Spark 1. All launches use run-specific files, Docker names and output directories.
set -euo pipefail
umask 077

run=${1:?usage: queue_v7_training_pipeline.sh v7-YYYYMMDD-HHMM preflight|queue|status}
[[ $run =~ ^v7-[0-9]{8}-[0-9]{4}$ ]] || exit 2
action=${2:?missing action}
root="$HOME/card-grading"
dir="$root/runs/$run"
scripts="$dir/scripts"
data="$root/datasets/all_sports_psa_v7"
image=sha256:0a082e0bef5e368802a024192239d98f6ff9c837b50e14cccba835b0c9f3e254
release=7254b85d24d88aba4b6cb0a9829d89a2eafba577bebea9486cd4b40f6d63678f
stages=(convnext dino_control dino_pairs)

log() { printf '[%s] %s\n' "$(date '+%F %T %z')" "$*"; }
fail() { log "ERROR $*" >&2; exit 1; }

# Both hosts run this same script against their own local copy of the release.
peer() {
  local command
  printf -v command '%q ' bash "card-grading/runs/$run/scripts/queue_v7_training_pipeline.sh" "$run" "$@"
  ssh -nT -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    -o StrictHostKeyChecking=yes -i "$HOME/.ssh/sparky2_ed25519" -o IdentitiesOnly=yes nvidia@192.168.100.11 "$command"
}

snapshot_id() {
  (cd "$dir"; sha256sum training.sha256 report.sha256 | sha256sum | cut -d ' ' -f1)
}

preflight() {
  (cd "$dir"; sha256sum --check --quiet training.sha256 report.sha256)
  (cd "$data"
    printf '%s  SHA256SUMS\n' "$release" | sha256sum -c --quiet -
    grep -E '  (train|val|same_card_pairs_train)\.jsonl$' SHA256SUMS | sha256sum --check --quiet -
    [[ $(wc -l <train.jsonl) == 60282 && $(wc -l <val.jsonl) == 5652 ]])
  docker image inspect "$image" >/dev/null
  for dev in rocep1s0f1 roceP2p1s0f1; do
    grep -q ACTIVE "/sys/class/infiniband/$dev/ports/1/state"
  done
  for model in dinov2-large convnextv2-large-22k-384; do
    local cache="$root/hf/hub/models--facebook--$model"
    test -s "$cache/snapshots/$(cat "$cache/refs/main")/model.safetensors"
  done
  log "$(hostname) code and manifests verified, $(awk '/MemAvailable:/{print int($2/1048576)}' /proc/meminfo) GiB available"
}

create_rank() {
  local rank=$1 stage=$2 container="card-$run-$2" output="$dir/$2"
  local -a args mounts
  local trainer
  [[ $rank == 0 || $rank == 1 ]] || fail "bad rank"
  case "$stage" in
    convnext)
      trainer=train_convnext_ordinal_grader.py
      args=(--backbone facebook/convnextv2-large-22k-384 --full_h 512 --full_w 384 --corner_size 256 --backbone_lr 3e-5)
      ;;
    dino_control|dino_pairs)
      trainer=train_multiview_ordinal_grader.py
      args=(--backbone facebook/dinov2-large --views base --full_h 504 --full_w 378 --corner_size 322
            --eval_batch_size 8 --backbone_lr 2e-5 --phone_aug)
      if [[ $stage == dino_control ]]; then
        args+=(--pair_ratio 0.25 --pair_weight 0 --pair_margin 0.5)
      else
        args+=(--pair_ratio 0.25 --pair_weight 0.30 --pair_margin 0.5)
      fi
      ;;
    *) fail "bad stage" ;;
  esac
  [[ ! -e "$output" ]] || fail "Output directory exists: $output"
  python3 "$scripts/v7/release_train_cache.py"
  mkdir "$output"
  mounts=(-v "$scripts:/scripts:ro" -v "$root/hf:/hf:ro" -v "$output:/out"
          -v "$data/cards:/release/cards:ro" -v "$data/train.jsonl:/release/train.jsonl:ro"
          -v "$data/val.jsonl:/release/val.jsonl:ro")
  if [[ $stage == dino_* ]]; then
    mounts+=(-v "$data/same_card_pairs_train.jsonl:/release/same_card_pairs_train.jsonl:ro")
  fi
  if [[ $rank == 0 ]]; then
    mkdir -p "$root/tb_logs/$run/$stage"
    mounts+=(-v "$root/tb_logs/$run/$stage:/tb")
    args+=(--tb_logdir /tb)
  fi
  docker create --pull never --name "$container" --init --label "card-grading.run=$run" \
    --network host --gpus all --device /dev/infiniband --ulimit memlock=-1 --shm-size=8g \
    --user "$(id -u):$(id -g)" --entrypoint python3 --log-driver local \
    -e HOME=/tmp -e USER=nvidia -e PYTHONPATH=/scripts -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1 \
    -e HF_HOME=/hf -e HF_HUB_OFFLINE=1 -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 \
    -e MASTER_ADDR=192.168.100.11 -e MASTER_PORT=29978 -e WORLD_SIZE=2 -e LOCAL_RANK=0 -e RANK="$rank" \
    -e TORCH_NCCL_ASYNC_ERROR_HANDLING=1 -e NCCL_DEBUG=INFO -e NCCL_DEBUG_SUBSYS=INIT,NET \
    -e NCCL_SOCKET_IFNAME=enp1s0f1np1 -e GLOO_SOCKET_IFNAME=enp1s0f1np1 \
    -e NCCL_IB_DISABLE=0 -e NCCL_IB_HCA=rocep1s0f1,roceP2p1s0f1 -e NCCL_IB_GID_INDEX=3 \
    "${mounts[@]}" "$image" "/scripts/$trainer" --dataset_dir /release --output_dir /out \
    --v7_schedule --selection_only --epochs 8 --batch_size 4 --grad_accum 2 --workers 4 \
    --head_lr 3e-4 --log_every 25 "${args[@]}"
}

completed() {
  local path="$dir/$1" model=multiview
  [[ $1 != convnext ]] || model=convnext
  test -s "$path/last_${model}_ordinal.pt"
  test -s "$path/best_${model}_ordinal.pt"
  PYTHONPATH="$scripts" python3 - "$path/metrics_stream.jsonl" "$model" <<'PY'
import json, math, sys
from pathlib import Path
from v7.training import verify_winner
events = list(map(json.loads, open(sys.argv[1])))
epochs = [e for e in events if e["type"] == "epoch"]
if ([e["epoch"] for e in epochs] != list(range(1, 9)) or epochs[-1]["step"] != 30144
        or not all(math.isfinite(e["val"]["mae_cont"]) and e["temp"] == 1 for e in epochs)
        or any(e["type"] == "test" for e in events)):
    raise SystemExit("Incomplete training or unexpected scoring event")
verify_winner(Path(sys.argv[1]).parent, sys.argv[2], events)
print("Best validation MAE", min(e["val"]["mae_cont"] for e in epochs))
PY
}

case "$action" in
  local-check)
    preflight
    [[ $(snapshot_id) == "${3:?missing code checksum}" ]] || fail 'The hosts have different run snapshots'
    exit ;;
  create-primary) create_rank 0 "$3"; exit ;;
  start-primary) docker start "card-$run-$3"; exit ;;
  check-primary) completed "$3"; exit ;;
  finish)
    for stage in "${stages[@]}"; do completed "$stage"; done
    (cd "$dir"; sha256sum --check --quiet training.sha256; sha256sum --check --quiet report.sha256)
    exec bash "$dir/report/finish_v7.sh" "$run" "$image" ;;
  inspect) docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "card-$run-$3"; exit ;;
  primary-status)
    for stage in "${stages[@]}"; do
      path="$dir/$stage/metrics_stream.jsonl"
      if [[ -s "$path" ]]; then echo "$stage"; tail -1 "$path" | cut -c1-480; fi
    done
    docker ps -a --filter "label=card-grading.run=$run" --format '{{.Names}} {{.Status}}'
    exit ;;
  status) tail -8 "$dir/queue.log"; peer primary-status; exit ;;
  preflight) preflight; peer local-check "$(snapshot_id)"; exit ;;
  queue) ;;
  *) fail "unknown action" ;;
esac

exec 9>"$root/logs/v7-training.lock"
flock -n 9 || fail 'Another v7 queue is active'
exec >>"$dir/queue.log" 2>&1
trap 'log "Queue exited with status $? on line $LINENO"' ERR
preflight
peer local-check "$(snapshot_id)"
log "Verifying training draw counts and source directions for both DINO trials"
docker run --rm --pull never --network none --user "$(id -u):$(id -g)" --entrypoint python3 \
  -e PYTHONPATH=/scripts -e PYTHONDONTWRITEBYTECODE=1 -e OPENBLAS_NUM_THREADS=1 \
  -v "$scripts:/scripts:ro" -v "$data/train.jsonl:/release/train.jsonl:ro" \
  -v "$data/same_card_pairs_train.jsonl:/release/same_card_pairs_train.jsonl:ro" \
  "$image" /scripts/v7/check_batches.py /release > "$dir/matched-batches.json"
for stage in "${stages[@]}"; do
  name="card-$run-$stage"
  log "Creating $stage on both Sparks"
  create_rank 1 "$stage"
  peer create-primary "$stage"
  peer start-primary "$stage"
  docker start "$name"
  log "Training $stage"
  # The containers outlive the SSH connection. Wait locally and recheck the other rank.
  code=$(docker wait "$name")
  docker logs "$name" > "$dir/$stage/rank1.log" 2>&1
  [[ $code == 0 ]] || fail "$stage rank 1 exited $code"
  for ((attempt=1; attempt<=120; attempt++)); do
    if state=$(peer inspect "$stage"); then
      case "$state" in
        'exited 0') break ;;
        running*) ;;
        *) fail "$stage rank 0 reported $state" ;;
      esac
    fi
    sleep 5
  done
  [[ ${state:-} == 'exited 0' ]] || fail "Could not confirm rank 0 completion"
  peer check-primary "$stage"
  log "Finished $stage"
done
log 'All three fits passed. Starting the frozen evaluation procedure.'
peer finish
log 'V7 runs and evaluation complete'
