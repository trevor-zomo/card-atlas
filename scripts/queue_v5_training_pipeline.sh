#!/usr/bin/env bash
# End-to-end 2-Spark RoCE DDP v5 training pipeline on all_sports_psa_v5 (83,153 cards).
# Run on Spark #1 inside tmux (e.g. tmux new-session -d -s v5-queue ...).
set -euo pipefail

usage() {
  cat <<'HELP'
Usage: queue_v5_training_pipeline.sh [--dry-run]
Environment: CONVNEXT_BACKBONE, DINO_BACKBONE, EPOCHS, IMAGE, MASTER_PORT, POLL_SECONDS
Stages:
  1. Launch 2-Spark DDP ConvNeXt-V2-Large v5 (all_sports_psa_v5) + TensorBoard watcher
  2. In parallel on CPU: index full_v5 ladders, export leak-free same-card pairs, extract 23-feature CV JSONL
  3. Export ConvNeXt v5 TTA val/test predictions & eval report
  4. Launch 2-Spark DDP DINOv2-Large v5 (weakest-link + same-card pairwise ranking + phone aug + TTA)
  5. Fit Stage-2 Ensemble v5 (ConvNeXt v5 + DINOv2 v5 + CV fusion) & generate multi-gen scoreboard
HELP
}

dry_run=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry_run=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; printf 'Unknown argument %s\n' "$arg" >&2; exit 2 ;;
  esac
done

image=${IMAGE:-morgans-voice:sparktts-unsloth-ngc}
convnext_backbone=${CONVNEXT_BACKBONE:-facebook/convnextv2-large-22k-384}
dino_backbone=${DINO_BACKBONE:-facebook/dinov2-large}
epochs=${EPOCHS:-8}
master_port=${MASTER_PORT:-29500}
poll_seconds=${POLL_SECONDS:-60}

spark2_ip=192.168.100.11
spark2_ssh=(-n -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15
  -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no
  -i "$HOME/.ssh/sparky2_ed25519" -o IdentitiesOnly=yes "nvidia@$spark2_ip")
spark1_root="$HOME/card-grading"
spark2_root=/home/nvidia/card-grading

cnx_container=convnext-grader-v5-ddp
dino_container=dinov2-grader-v5-ddp
pipeline_label=io.card-grading.v5-config
cnx_config="$convnext_backbone|$epochs|$image|$master_port"
dino_config="$dino_backbone|$epochs|$image|$master_port"

dataset=/work/datasets/all_sports_psa_v5
ladders_dir=/work/datasets/ladders/full_v5
pair_index="$dataset/same_card_pairs_train.jsonl"
cv_features="$dataset/cv_features_v5.jsonl"

v2=/work/models/convnext_ordinal_grader_v2
v3=/work/models/convnext_ordinal_grader_v3
dino4=/work/models/dinov2_ordinal_grader_v4
ens4=/work/models/ensemble_v4
cnx5=/work/models/convnext_ordinal_grader_v5
dino5=/work/models/dinov2_ordinal_grader_v5
ens5=/work/models/ensemble_v5

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*"; }
die() { log "ERROR $*" >&2; exit 1; }

on_node() {
  local node=$1 command
  local LC_ALL=C
  shift
  printf -v command '%q ' "$@"
  if (( dry_run )); then
    printf '  Spark #%s %s\n' "$node" "$command"
  elif [[ "$node" == 2 ]]; then
    ssh "${spark2_ssh[@]}" "bash -c $(printf '%q' "$command")"
  else
    "$@"
  fi
}

files_ready() {
  local node=$1 root=$spark1_root path
  shift
  [[ "$node" == 1 ]] || root=$spark2_root
  local paths=()
  for path in "$@"; do paths+=("$root${path#/work}"); done
  (( dry_run == 0 )) || return 1
  on_node "$node" bash -c 'for file do [[ -s "$file" ]] || exit 1; done' bash "${paths[@]}"
}

require_files() {
  local node=$1
  shift
  (( dry_run )) || files_ready "$node" "$@" || die "Missing or empty on Spark #$node: $*"
}

inspect_state() {
  on_node "$1" docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$2"
}

check_state() {
  local node=$1 name=$2 state=$3
  case "$state" in
    'exited 0'|running\ *) ;;
    *) on_node "$node" docker logs --tail 40 "$name" >&2 || true
       die "$name on Spark #$node has state '$state'" ;;
  esac
}

wait_for_ranks() {
  local name=$1 s1 s2
  if (( dry_run )); then
    inspect_state 2 "$name"
    inspect_state 1 "$name"
    return
  fi
  while :; do
    if s2=$(inspect_state 2 "$name") && s1=$(inspect_state 1 "$name"); then
      check_state 2 "$name" "$s2"
      check_state 1 "$name" "$s1"
      log "$name Spark #2=$s2 Spark #1=$s1"
      [[ "$s2" != 'exited 0' || "$s1" != 'exited 0' ]] || return 0
    else
      log "Unable to read both ranks of $name. Retrying in $poll_seconds seconds."
    fi
    sleep "$poll_seconds"
  done
}

run_python() {
  local node=$1 resources=$2 stage=$3 root=$spark1_root uid=1000
  shift 3
  if [[ "$node" == 2 ]]; then root=$spark2_root; uid=1001; fi
  local flags
  case "$resources" in
    gpu) flags=(--gpus all --ipc=host -e HF_HUB_OFFLINE=1) ;;
    cpu) flags=(--runtime runc --cpus 4 -e CUDA_VISIBLE_DEVICES= -e NVIDIA_VISIBLE_DEVICES=void) ;;
  esac
  on_node "$node" docker run --rm --pull never --name "card-v5-$stage" \
    --user "$uid:$uid" "${flags[@]}" --entrypoint python3 \
    -e HF_HOME=/hf -e PYTHONUNBUFFERED=1 -e HOME=/tmp -e USER=nvidia \
    -e TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor -e OPENBLAS_NUM_THREADS=2 \
    -v "$root:/work" -v "$root/hf:/hf" -w /work "$image" "$@"
}

container_state() {
  local node=$1 name=$2 expected=$3 id owner state
  id=$(on_node "$node" docker container ls -aq --filter "name=^/$name$") || return
  if [[ -z "$id" ]]; then
    printf 'missing\n'
    return
  fi
  owner=$(on_node "$node" docker inspect -f "{{index .Config.Labels \"$pipeline_label\"}}" "$name") || return
  [[ "$owner" == "$expected" ]] || die "$name on Spark #$node has a different config ($owner != $expected)"
  state=$(inspect_state "$node" "$name") || return
  case "$state" in
    created\ *|'exited 0'|running\ *) printf '%s\n' "$state" ;;
    *) check_state "$node" "$name" "$state" ;;
  esac
}

start_watcher() {
  local stream=$1 tb_name=$2 log_file=$3 processes
  if (( dry_run == 0 )); then
    processes=$(on_node 2 docker top card-tensorboard -eo pid,args)
    if awk -v stream="$stream" '
        /tb_v2_watcher[.]py/ {
          for (i=1; i<NF; i++) if ($i == "--stream" && $(i+1) == stream) found=1
        }
        END {exit !found}
      ' <<< "$processes"; then
      log "TensorBoard watcher for $tb_name is already running"
      return
    fi
  fi
  on_node 2 mkdir -p "$(dirname "$spark2_root${stream#/work}")"
  on_node 2 docker exec -d card-tensorboard sh -c \
    'log_file=$1; shift; exec "$@" >> "$log_file" 2>&1' sh \
    "$log_file" python3 -u /work/scripts/tb_v2_watcher.py \
    --stream "$stream" --tb_logdir "/work/tb_logs/$tb_name" \
    --status_url "http://$spark2_ip:18765/status" \
    --peer_status_url http://192.168.100.10:18765/status --interval 15
}

create_convnext_rank() {
  local node=$1 rank=$(( 2 - $1 )) root=$spark1_root uid=1000
  if [[ "$node" == 2 ]]; then root=$spark2_root; uid=1001; fi
  on_node "$node" mkdir -p "$root${cnx5#/work}"
  on_node "$node" docker create --pull never --name "$cnx_container" \
    --label "$pipeline_label=$cnx_config" \
    --network host --gpus all --ipc=host --device /dev/infiniband --ulimit memlock=-1 \
    --user "$uid:$uid" --entrypoint torchrun \
    -e HF_HOME=/hf -e HF_HUB_OFFLINE=1 -e PYTHONUNBUFFERED=1 -e HOME=/tmp \
    -e USER=nvidia -e TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor \
    -e TORCH_NCCL_ASYNC_ERROR_HANDLING=1 \
    -e NCCL_IB_DISABLE=0 -e NCCL_IB_HCA=rocep1s0f1,roceP2p1s0f1 -e NCCL_IB_GID_INDEX=3 \
    -e NCCL_SOCKET_IFNAME=enp1s0f1np1 -e GLOO_SOCKET_IFNAME=enp1s0f1np1 \
    -v "$root/hf:/hf" -v "$root:/work" -w /work "$image" \
    --nnodes=2 --nproc_per_node=1 --node_rank="$rank" \
    --master_addr="$spark2_ip" --master_port="$master_port" \
    /work/scripts/train_convnext_ordinal_grader.py \
    --dataset_dir "$dataset" --output_dir "$cnx5" \
    --backbone "$convnext_backbone" \
    --epochs "$epochs" --batch_size 8 --grad_accum 1 --log_every 25 --workers 4
}

launch_convnext_v5() {
  local rank0=missing rank1=missing
  if (( dry_run == 0 )); then
    rank0=$(container_state 2 "$cnx_container" "$cnx_config")
    rank1=$(container_state 1 "$cnx_container" "$cnx_config")
  fi
  case "$rank0:$rank1" in
    missing:missing) ;;
    'exited 0:exited 0'|'exited 0:running '*|running\ *:'exited 0'|running\ *:running\ *) return 0 ;;
    *) die "Inconsistent ConvNeXt v5 state Spark #2=$rank0 Spark #1=$rank1" ;;
  esac
  require_files 1 /work/scripts/train_convnext_ordinal_grader.py "$dataset/train.jsonl" "$dataset/val.jsonl" "$dataset/test.jsonl"
  require_files 2 /work/scripts/train_convnext_ordinal_grader.py "$dataset/train.jsonl" "$dataset/val.jsonl" "$dataset/test.jsonl"
  start_watcher "$cnx5/metrics_stream.jsonl" spark2_convnext_v5_multisource "$cnx5/tb_watcher.log"
  if [[ "$rank0" == missing ]]; then create_convnext_rank 2; rank0='created 0'; fi
  if [[ "$rank1" == missing ]]; then create_convnext_rank 1; rank1='created 0'; fi
  if [[ "$rank0" == created\ * ]]; then on_node 2 docker start "$cnx_container"; fi
  if [[ "$rank1" == created\ * ]]; then on_node 1 docker start "$cnx_container"; fi
}

prep_v5_aux_features() {
  # Build full_v5 ladders + leak-free same-card pairs + 23-feature CV JSONL while ConvNeXt v5 runs on GPU.
  if ! files_ready 2 "$ladders_dir/ladder_index.json"; then
    log "Indexing cross-source ladders across all 4 raw datasets on Spark #2 (CPU-only)"
    run_python 2 cpu ladder-index /work/scripts/card_ladder_index.py \
      --datasets-root /work/datasets --out-dir "$ladders_dir"
  fi
  if ! files_ready 2 "$pair_index"; then
    log "Exporting leak-free same-card ranking pairs for all_sports_psa_v5"
    run_python 2 cpu export-pairs /work/scripts/export_training_pairs.py \
      --ladders "$ladders_dir/ladder_index.json" --dataset-dir "$dataset" \
      --out-pairs "$pair_index" --out-leakage "$dataset/leakage_report.json"
  fi
  if (( dry_run == 0 )) && ! files_ready 1 "$pair_index"; then
    log "Syncing $pair_index from Spark #2 to Spark #1 over 200G QSFP"
    scp -o BatchMode=yes -o StrictHostKeyChecking=no -i "$HOME/.ssh/sparky2_ed25519" -o IdentitiesOnly=yes \
      "nvidia@$spark2_ip:$spark2_root${pair_index#/work}" "$spark1_root${pair_index#/work}"
  fi
  require_files 1 "$pair_index"
  require_files 2 "$pair_index"

  if ! files_ready 2 "$cv_features"; then
    log "Extracting 23-feature CV JSONL for all 83,153 v5 cards on Spark #1 (CPU-only, 4 workers)"
    run_python 1 cpu cv-features /work/scripts/extract_card_cv_features.py \
      "$dataset/train.jsonl" "$dataset/val.jsonl" "$dataset/test.jsonl" \
      --dataset_root "$dataset" --out "$cv_features" --workers 4 --resume
    if (( dry_run == 0 )); then
      log "Syncing $cv_features from Spark #1 to Spark #2 over 200G QSFP"
      scp -o BatchMode=yes -o StrictHostKeyChecking=no -i "$HOME/.ssh/sparky2_ed25519" -o IdentitiesOnly=yes \
        "$spark1_root${cv_features#/work}" "nvidia@$spark2_ip:$spark2_root${cv_features#/work}"
    fi
  fi
  require_files 2 "$cv_features"
}

export_convnext_split() {
  local name=$1 split=$2 model_dir=$3 dataset_dir=$4
  local scratch="$model_dir/queue_eval_$split"
  local files=("$model_dir/${name}_${split}_preds.npz")
  if [[ "$split" == test ]]; then files+=("$model_dir/${name}_eval_report.json"); fi
  if files_ready 2 "${files[@]}"; then return 0; fi

  run_python 2 gpu "eval-$name-$split" /work/scripts/eval_vision_and_vlm.py \
    --checkpoint "$model_dir/best_convnext_ordinal.pt" --dataset_dir "$dataset_dir" \
    --split "$split" --out_dir "$scratch" --name "$name" --tta
  require_files 2 "$scratch/preds_$split.npz" "$scratch/eval_report.json"
  on_node 2 mv -- "$spark2_root${scratch#/work}/preds_$split.npz" "$spark2_root${files[0]#/work}"
  if [[ "$split" == test ]]; then
    on_node 2 mv -- "$spark2_root${scratch#/work}/eval_report.json" "$spark2_root${files[1]#/work}"
  fi
  require_files 2 "${files[@]}"
}

create_dino_rank() {
  local node=$1 rank=$(( 2 - $1 )) root=$spark1_root uid=1000
  if [[ "$node" == 2 ]]; then root=$spark2_root; uid=1001; fi
  on_node "$node" mkdir -p "$root${dino5#/work}"
  on_node "$node" docker create --pull never --name "$dino_container" \
    --label "$pipeline_label=$dino_config" \
    --network host --gpus all --ipc=host --device /dev/infiniband --ulimit memlock=-1 \
    --user "$uid:$uid" --entrypoint torchrun \
    -e HF_HOME=/hf -e HF_HUB_OFFLINE=1 -e PYTHONUNBUFFERED=1 -e HOME=/tmp \
    -e USER=nvidia -e TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor \
    -e TORCH_NCCL_ASYNC_ERROR_HANDLING=1 \
    -e NCCL_IB_DISABLE=0 -e NCCL_IB_HCA=rocep1s0f1,roceP2p1s0f1 -e NCCL_IB_GID_INDEX=3 \
    -e NCCL_SOCKET_IFNAME=enp1s0f1np1 -e GLOO_SOCKET_IFNAME=enp1s0f1np1 \
    -v "$root/hf:/hf" -v "$root:/work" -w /work "$image" \
    --nnodes=2 --nproc_per_node=1 --node_rank="$rank" \
    --master_addr="$spark2_ip" --master_port="$master_port" \
    /work/scripts/train_multiview_ordinal_grader.py \
    --dataset_dir "$dataset" --output_dir "$dino5" \
    --backbone "$dino_backbone" --img_size 384 --gradient_checkpointing \
    --pair_index "$pair_index" --pair_ratio 0.25 --pair_weight 0.30 \
    --phone_aug --tta --epochs "$epochs" --batch_size 4 --grad_accum 2 --workers 4
}

launch_dinov2_v5() {
  local rank0=missing rank1=missing
  if (( dry_run == 0 )); then
    rank0=$(container_state 2 "$dino_container" "$dino_config")
    rank1=$(container_state 1 "$dino_container" "$dino_config")
  fi
  case "$rank0:$rank1" in
    missing:missing) ;;
    'exited 0:exited 0'|'exited 0:running '*|running\ *:'exited 0'|running\ *:running\ *) return 0 ;;
    *) die "Inconsistent DINOv2 v5 state Spark #2=$rank0 Spark #1=$rank1" ;;
  esac
  require_files 1 /work/scripts/train_multiview_ordinal_grader.py "$pair_index"
  require_files 2 /work/scripts/train_multiview_ordinal_grader.py "$pair_index"
  start_watcher "$dino5/metrics_stream.jsonl" spark2_dinov2_v5_multisource "$dino5/tb_watcher.log"
  if [[ "$rank0" == missing ]]; then create_dino_rank 2; rank0='created 0'; fi
  if [[ "$rank1" == missing ]]; then create_dino_rank 1; rank1='created 0'; fi
  if [[ "$rank0" == created\ * ]]; then on_node 2 docker start "$dino_container"; fi
  if [[ "$rank1" == created\ * ]]; then on_node 1 docker start "$dino_container"; fi
}

score_fusion_and_dino() {
  run_python 2 cpu score-v5 -c '
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/work/scripts")
from eval_vision_and_vlm import compute_report
from train_ensemble_fusion import _load_features, _load_split, predict_fusion

def write_report(path, report):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n")
    tmp.replace(path)

convnext, dino, cv, ensemble = map(Path, sys.argv[1:])
with np.load(dino / "test_preds.npz", allow_pickle=False) as data:
    report = compute_report(
        data["grades"].tolist(), data["probs"].tolist(), pred_cont=data["pred_cont"].tolist(),
        sources=data["sources"].tolist(), sports=data["sports"].tolist(),
        tag="test", meta={"name": "dinov2_v5"},
    )
write_report(dino / "dinov2_v5_eval_report.json", report)

model = json.loads((ensemble / "fusion_model.json").read_text())
paths = {"convnext_v5": convnext, "dinov2_v5": dino / "test_preds.npz"}
names = model["model_names"]
data = _load_split([paths[name] for name in names])
cv_features = _load_features(cv)
pred, probs = predict_fusion(model, dict(zip(names, data.probs, strict=True)), [cv_features.get(i) for i in data.ids])
report = compute_report(
    data.grades.tolist(), probs.tolist(), pred_cont=pred.tolist(),
    sources=data.sources.tolist(), sports=data.sports.tolist(), tag="test",
    meta={"name": "ensemble_v5", "use_cv_fusion": model["use_cv_fusion"]},
)
write_report(ensemble / "ensemble_v5_eval_report.json", report)
' "$cnx5/convnext_v5_test_preds.npz" "$dino5" "$cv_features" "$ens5"
}

if (( dry_run == 0 )); then
  [[ -d "$spark1_root" && -r "$HOME/.ssh/sparky2_ed25519" ]] || die "Run this queue on Spark #1"
  mkdir -p "$spark1_root/logs"
  exec 9>"$spark1_root/logs/queue_v5_training_pipeline.lock"
  flock -n 9 || die "The v5 queue is already running"
  exec > >(tee -a "$spark1_root/logs/queue_v5_training_pipeline.log" 9>&-) 2>&1
  trap 'rc=$?; log "ERROR v5 queue failed at line $LINENO (exit $rc)"; exit "$rc"' ERR
fi

log "Step 1 — Launch 2-Spark DDP ConvNeXt-V2-Large v5 ($epochs epochs on all_sports_psa_v5)"
launch_convnext_v5

log "Step 2 — Prepare v5 ladders, leak-free same-card pairs, and 23-feature CV JSONL while ConvNeXt v5 trains"
prep_v5_aux_features

log "Waiting for ConvNeXt-V2-Large v5 DDP completion on both Sparks"
wait_for_ranks "$cnx_container"
require_files 2 "$cnx5/best_convnext_ordinal.pt"

log "Step 3 — Export ConvNeXt v5 TTA val/test predictions & eval report"
export_convnext_split convnext_v5 val "$cnx5" "$dataset"
export_convnext_split convnext_v5 test "$cnx5" "$dataset"

log "Step 4 — Launch 2-Spark DDP DINOv2-Large v5 ($epochs epochs with same-card pairs + phone aug + TTA)"
launch_dinov2_v5
wait_for_ranks "$dino_container"
require_files 2 "$dino5/best_multiview_ordinal.pt" "$dino5/val_preds.npz" "$dino5/test_preds.npz"

log "Step 5 — Fit Stage-2 Ensemble v5 (ConvNeXt v5 + DINOv2 v5 + CV fusion) & build multi-gen scoreboard"
if ! files_ready 2 "$ens5/fusion_model.json" "$ens5/fusion_report.json" "$ens5/error_audit.json"; then
  run_python 2 cpu fusion-v5 /work/scripts/train_ensemble_fusion.py \
    --model_preds "convnext_v5:$cnx5/convnext_v5_val_preds.npz:$cnx5/convnext_v5_test_preds.npz" \
    --model_preds "dinov2_v5:$dino5/val_preds.npz:$dino5/test_preds.npz" \
    --cv_features "$cv_features" --output_dir "$ens5"
fi
require_files 2 "$ens5/fusion_model.json" "$ens5/fusion_report.json" "$ens5/error_audit.json"

if ! files_ready 2 "$dino5/dinov2_v5_eval_report.json" "$ens5/ensemble_v5_eval_report.json"; then
  score_fusion_and_dino
fi
if ! files_ready 2 "$ens5/comparison.json" "$ens5/comparison.md"; then
  run_python 2 cpu scoreboard-v5 /work/scripts/eval_vision_and_vlm.py \
    --compare_reports \
      "$v2/v2_eval_report.json" \
      "$v3/v3_eval_report.json" \
      "$dino4/dinov2_v4_eval_report.json" \
      "$ens4/ensemble_v4_eval_report.json" \
      "$cnx5/convnext_v5_eval_report.json" \
      "$dino5/dinov2_v5_eval_report.json" \
      "$ens5/ensemble_v5_eval_report.json" \
    --names v2 v3 dinov2_v4 ensemble_v4 convnext_v5 dinov2_v5 ensemble_v5 \
    --out "$ens5/queue_comparison"
  for extension in json md; do
    on_node 2 mv -- "$spark2_root${ens5#/work}/queue_comparison.$extension" \
      "$spark2_root${ens5#/work}/comparison.$extension"
  done
fi
require_files 2 "$ens5/comparison.json" "$ens5/comparison.md"
log "v5 pipeline complete! Scoreboard: $ens5/comparison.md"
