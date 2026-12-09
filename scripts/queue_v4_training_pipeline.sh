#!/usr/bin/env bash
# Run on Spark #1 after the v4 Python scripts are deployed to the appropriate hosts.
set -euo pipefail

usage() {
  cat <<'HELP'
Usage: queue_v4_training_pipeline.sh [--dry-run] [--run_vlm_lora=0|1]
Environment: BACKBONE_ID, IMAGE, MASTER_PORT, VLM_MAX_PAIRS,
             POLL_SECONDS, INPUT_WAIT_SECONDS, VLM_URL
Dry run prints the plan and commands without contacting Spark or Docker.
HELP
}

dry_run=0
run_vlm_lora=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) dry_run=1 ;;
    --run_vlm_lora=0) run_vlm_lora=0 ;;
    --run_vlm_lora=1) run_vlm_lora=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; printf 'Unknown argument %s\n' "$arg" >&2; exit 2 ;;
  esac
done

image=${IMAGE:-morgans-voice:sparktts-unsloth-ngc}
backbone=${BACKBONE_ID:-facebook/dinov2-large}
master_port=${MASTER_PORT:-29500}
poll_seconds=${POLL_SECONDS:-60}
input_wait_seconds=${INPUT_WAIT_SECONDS:-21600}
vlm_max_pairs=${VLM_MAX_PAIRS:-750}
vlm_url=${VLM_URL:-http://127.0.0.1:8001/v1/chat/completions}

spark2_ip=192.168.100.11
spark2_ssh=(-n -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15
  -o ServerAliveCountMax=3 -o StrictHostKeyChecking=no
  -i "$HOME/.ssh/sparky2_ed25519" -o IdentitiesOnly=yes "nvidia@$spark2_ip")
spark1_root="$HOME/card-grading"
spark2_root=/home/nvidia/card-grading

v3_container=convnext-grader-v3-ddp
v4_container=convnext-grader-v4-dinov2-ddp
pipeline_label=io.card-grading.v4-config
run_config="$backbone|$image|$master_port"
dataset=/work/datasets/all_sports_psa_v3
v2=/work/models/convnext_ordinal_grader_v2
v3=/work/models/convnext_ordinal_grader_v3
dino=/work/models/dinov2_ordinal_grader_v4
ensemble=/work/models/ensemble_v4
cv_features="$dataset/cv_features_v3.jsonl"
pair_index="$dataset/same_card_pairs_train.jsonl"
diff_dir=/work/datasets/ladders/full_v3/cv_diff
distill=/work/datasets/vlm_distill_v4
distill_train="$distill/distill_train.jsonl"
distill_val="$distill/distill_val.jsonl"
distill_stats="$distill/distill_stats.json"
comparisons="$distill/comparisons"
lora=/work/models/qwen25vl_psa_grader_v4

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*"; }
die() { log "ERROR $*" >&2; exit 1; }

for value in "$master_port" "$poll_seconds" "$input_wait_seconds" "$vlm_max_pairs"; do
  [[ "$value" =~ ^[1-9][0-9]{0,6}$ ]] || die "Expected a positive integer, got $value"
done
(( master_port <= 65535 )) || die "MASTER_PORT exceeds 65535"
(( vlm_max_pairs <= 1000 )) || die "VLM_MAX_PAIRS exceeds the 1000-pair budget"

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

# Check files on a host using their container-relative paths.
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
      # A removed container has no verifiable exit code.
      local names
      if names=$(on_node 2 docker container ls -aq --filter "name=^/$name$") && [[ -z "$names" ]]; then
        die "$name is missing on Spark #2"
      fi
      if names=$(on_node 1 docker container ls -aq --filter "name=^/$name$") && [[ -z "$names" ]]; then
        die "$name is missing on Spark #1"
      fi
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
    cpu-host) flags=(--runtime runc --cpus 4 --network host -e CUDA_VISIBLE_DEVICES= -e NVIDIA_VISIBLE_DEVICES=void) ;;
  esac
  on_node "$node" docker run --rm --pull never --name "card-v4-$stage" \
    --user "$uid:$uid" "${flags[@]}" --entrypoint python3 \
    -e HF_HOME=/hf -e PYTHONUNBUFFERED=1 -e HOME=/tmp -e USER=nvidia \
    -e TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor -e OPENBLAS_NUM_THREADS=2 \
    -v "$root:/work" -v "$root/hf:/hf" -w /work "$image" "$@"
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

score_fusion_and_dino() {
  # Score the exact predictions used by fusion with the same metrics as the ConvNeXt evaluator.
  run_python 2 cpu score-exports -c '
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
        tag="test", meta={"name": "dinov2_v4"},
    )
write_report(dino / "dinov2_v4_eval_report.json", report)

model = json.loads((ensemble / "fusion_model.json").read_text())
paths = {"convnext_v3": convnext, "dinov2_v4": dino / "test_preds.npz"}
names = model["model_names"]
data = _load_split([paths[name] for name in names])
cv_features = _load_features(cv)
pred, probs = predict_fusion(model, dict(zip(names, data.probs, strict=True)), [cv_features.get(i) for i in data.ids])
report = compute_report(
    data.grades.tolist(), probs.tolist(), pred_cont=pred.tolist(),
    sources=data.sources.tolist(), sports=data.sports.tolist(), tag="test",
    meta={"name": "ensemble_v4", "use_cv_fusion": model["use_cv_fusion"]},
)
write_report(ensemble / "ensemble_v4_eval_report.json", report)
' "$v3/v3_test_preds.npz" "$dino" "$cv_features" "$ensemble"
}

wait_for_inputs() {
  local start=$SECONDS s1 s2
  if (( dry_run )); then
    log "Wait for the exported training pairs on both Sparks"
    return
  fi
  while :; do
    if files_ready 1 "$pair_index" && files_ready 2 "$pair_index" &&
      s1=$(on_node 1 sha256sum "$spark1_root${pair_index#/work}") &&
      s2=$(on_node 2 sha256sum "$spark2_root${pair_index#/work}") &&
      [[ "${s1%% *}" == "${s2%% *}" ]]; then
      return
    fi
    (( SECONDS - start < input_wait_seconds )) || die "Matching training pairs missing on one or both Sparks"
    log "Waiting for matching nonempty $pair_index on both Sparks"
    sleep "$poll_seconds"
  done
}

v4_state() {
  local node=$1 id state owner
  id=$(on_node "$node" docker container ls -aq --filter "name=^/$v4_container$") || return
  if [[ -z "$id" ]]; then
    printf 'missing\n'
    return
  fi
  owner=$(on_node "$node" docker inspect -f "{{index .Config.Labels \"$pipeline_label\"}}" "$v4_container") || return
  [[ "$owner" == "$run_config" ]] || die "$v4_container on Spark #$node has a different pipeline configuration"
  state=$(inspect_state "$node" "$v4_container") || return
  case "$state" in
    created\ *|'exited 0'|running\ *) printf '%s\n' "$state" ;;
    *) check_state "$node" "$v4_container" "$state" ;;
  esac
}

precache() {
  # Load on CPU to verify the model and all of its weights can be loaded again offline.
  run_python "$1" cpu "precache-rank$(( 2 - $1 ))" -c '
import sys
from transformers import AutoImageProcessor, AutoModel

backbone = sys.argv[1]
for loader in (AutoImageProcessor, AutoModel):
    try:
        loader.from_pretrained(backbone, local_files_only=True)
    except OSError:
        loader.from_pretrained(backbone)
print(f"Backbone cache ready: {backbone}", flush=True)
' "$backbone"
}

create_rank() {
  local node=$1 rank=$(( 2 - $1 )) root=$spark1_root uid=1000
  if [[ "$node" == 2 ]]; then root=$spark2_root; uid=1001; fi
  on_node "$node" docker create --pull never --name "$v4_container" \
    --label "$pipeline_label=$run_config" \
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
    --dataset_dir "$dataset" --output_dir "$dino" \
    --backbone "$backbone" --img_size 384 --gradient_checkpointing \
    --pair_index "$pair_index" --pair_ratio 0.25 --pair_weight 0.30 \
    --phone_aug --tta --epochs 10 --batch_size 4 --grad_accum 2 --workers 4
}

start_watcher() {
  local stream="$dino/metrics_stream.jsonl" processes
  if (( dry_run == 0 )); then
    processes=$(on_node 2 docker top card-tensorboard -eo pid,args)
    if awk -v stream="$stream" '
        /tb_v2_watcher[.]py/ {
          for (i=1; i<NF; i++) if ($i == "--stream" && $(i+1) == stream) found=1
        }
        END {exit !found}
      ' <<< "$processes"; then
      log "DINOv2 TensorBoard watcher is already running"
      return
    fi
  fi
  on_node 2 mkdir -p "$spark2_root${dino#/work}"
  on_node 2 docker exec -d card-tensorboard sh -c \
    'log_file=$1; shift; exec "$@" >> "$log_file" 2>&1' sh \
    "$dino/tb_watcher.log" python3 -u /work/scripts/tb_v2_watcher.py \
    --stream "$stream" --tb_logdir /work/tb_logs/spark2_dinov2_v4_multisource \
    --status_url "http://$spark2_ip:18765/status" \
    --peer_status_url http://192.168.100.10:18765/status --interval 15
}

launch_v4() {
  local rank0=missing rank1=missing
  if (( dry_run == 0 )); then
    rank0=$(v4_state 2)
    rank1=$(v4_state 1)
  fi
  case "$rank0:$rank1" in
    missing:missing)
      if files_ready 2 "$dino/best_multiview_ordinal.pt"; then
        die "Existing DINOv2 checkpoint has no matching containers to verify"
      fi ;;
    'exited 0:exited 0'|'exited 0:running '*|running\ *:'exited 0') return 0 ;;
    *'exited 0'*) die "Inconsistent DDP state Spark #2=$rank0 Spark #1=$rank1" ;;
    'missing:running '*|running\ *:missing) die "DDP rank is running without its peer container" ;;
  esac

  if [[ "$rank0" == missing || "$rank1" == missing ]]; then
    wait_for_inputs
    require_files 1 /work/scripts/train_multiview_ordinal_grader.py "$dataset/train.jsonl" \
      "$dataset/val.jsonl" "$dataset/test.jsonl"
    require_files 2 /work/scripts/train_multiview_ordinal_grader.py "$dataset/train.jsonl" \
      "$dataset/val.jsonl" "$dataset/test.jsonl"
    precache 1
    precache 2
  fi
  require_files 2 /work/scripts/tb_v2_watcher.py
  start_watcher
  if [[ "$rank0" == missing ]]; then create_rank 2; rank0='created 0'; fi
  if [[ "$rank1" == missing ]]; then create_rank 1; rank1='created 0'; fi
  # Create both containers first so a retry can start the second without replacing either.
  if [[ "$rank0" == created\ * ]]; then on_node 2 docker start "$v4_container"; fi
  if [[ "$rank1" == created\ * ]]; then on_node 1 docker start "$v4_container"; fi
}

wait_for_diffs() {
  (( dry_run == 0 )) || return 0
  local start=$SECONDS
  while tmux has-session -t '=cv-diff-full' 2>/dev/null || ! files_ready 1 "$diff_dir/cv_diffs.jsonl"; do
    (( SECONDS - start < input_wait_seconds )) || die "CV diffs on Spark #1 did not become ready"
    log "Waiting for Spark #1 CV-diff artifacts"
    sleep "$poll_seconds"
  done
}

select_vlm_pairs() {
  # Freeze a bounded selection so a retry only requests the failed or missing comparisons.
  # Keep asset paths absolute because the selected manifest lives in a separate directory.
  run_python 1 cpu select-vlm-pairs -c '
import json
import sys
from pathlib import Path

source, out = map(Path, sys.argv[1:3])
if out.is_file() and out.stat().st_size:
    sys.exit(0)
rows = {}
for line in source.read_text().splitlines():
    if not line.strip():
        continue
    row = json.loads(line)
    low, high = sorted((int(row["ref"]["grade"]), int(row["target"]["grade"])))
    if row.get("split") == "test" or not row.get("alignment_ok") or not 6 <= low < high <= 10:
        continue
    artifacts = row["artifacts"]
    for key, value in artifacts.items():
        path = Path(value)
        if str(path).startswith("/home/trevor-morgan/card-grading/"):
            path = Path("/work") / path.relative_to("/home/trevor-morgan/card-grading")
        elif not path.is_absolute():
            path = path.resolve() if path.is_file() else (source.parent / path).resolve()
        artifacts[key] = str(path)
    if not all(Path(artifacts.get(key, "")).is_file() for key in (
        "sheet_png", "corners_png", "ref_aligned", "target_aligned",
    )):
        continue
    rows[row["pair_id"]] = row
if not rows:
    sys.exit("No aligned PSA 6-10 pairs with all four assets")
selected = sorted(rows.values(), key=lambda row: (
    -float(row["cv_metrics"]["alignment_corr"]), row["pair_id"],
))[:int(sys.argv[3])]
out.parent.mkdir(parents=True, exist_ok=True)
tmp = out.with_suffix(".tmp")
tmp.write_text("".join(json.dumps(row) + "\n" for row in selected))
tmp.replace(out)
print(f"Selected {len(selected)} aligned PSA 6-10 pairs")
' "$diff_dir/cv_diffs.jsonl" "$distill/selected_cv_diffs.jsonl" "$vlm_max_pairs"
}

distill_ready() {
  files_ready 1 "$distill_train" "$distill_val" "$distill_stats" &&
    on_node 1 python3 -c '
import json
import sys
from pathlib import Path

stats = json.loads(Path(sys.argv[1]).read_text())
sys.exit(0 if stats["split_verification"]["ok"] is True else 1)
' "$spark1_root${distill_stats#/work}"
}

train_vlm_lora() {
  # Reuse the existing trainer and its held-out grading benchmark. Supply chat targets for
  # the training loader so it retains rationale text and pairwise labels.
  run_python 1 gpu train-lora -c '
import json
import sys
from pathlib import Path

from PIL import Image

del sys.argv[0]
heldout = Path(sys.argv.pop(1))
sys.path.insert(0, str(Path(sys.argv[0]).parent))
import train_psa_grader_lora as trainer

grading_dataset = trainer.PsaSportsDataset


class DistillTrainDataset:
    def __init__(self, dataset_dir, full_max_side):
        self.root = dataset_dir
        self.max_side = full_max_side
        data = dataset_dir / "distill_train.jsonl"
        self.records = [json.loads(line) for line in data.read_text().splitlines() if line.strip()]
        for row in self.records:
            messages = row["messages"]
            if not row["images"] or not messages or messages[-1]["role"] != "assistant":
                raise ValueError("Expected images and an assistant target in every distillation row")
            target = json.loads(messages[-1]["content"])
            row["grade"] = int(target["psa_grade"] if "psa_grade" in target else min(target["grade_a"], target["grade_b"]))

    def __len__(self):
        return len(self.records)

    def __getitem__(self, index):
        row = self.records[index]
        images = []
        for path in row["images"]:
            with Image.open(self.root / path) as raw:
                images.append(trainer._resize_to_multiple_of_28(raw.convert("RGB"), self.max_side))
        return row["messages"], images


def dataset(dataset_dir, split_jsonl, *, augment=False, **options):
    if augment:
        return DistillTrainDataset(dataset_dir, options["full_max_side"])
    return grading_dataset(heldout, heldout / split_jsonl.name, **options)


class ChatCollator:
    def __init__(self, processor):
        self.processor = processor

    def __call__(self, batch):
        (messages, images), = batch
        prompt = self.processor.apply_chat_template(messages[:-1], tokenize=False, add_generation_prompt=True)
        full = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=False)
        prompt_ids = self.processor(text=[prompt], images=images, return_tensors="pt")["input_ids"]
        inputs = self.processor(text=[full], images=images, return_tensors="pt")
        n = prompt_ids.shape[1]
        if not prompt_ids.equal(inputs["input_ids"][:, :n]) or inputs["input_ids"].shape[1] <= n:
            raise ValueError("Distillation prompt must be a token prefix of the supervised example")
        labels = inputs["input_ids"].clone()
        labels[:, :n] = -100
        inputs["labels"] = labels
        return inputs


trainer.PsaSportsDataset = dataset
trainer.QwenVLCollator = ChatCollator
trainer.main()
' /work/scripts/train_psa_grader_lora.py "$dataset" \
    --dataset_dir "$distill" --output_dir "$lora" --base_model Qwen/Qwen2.5-VL-7B-Instruct
}

if (( dry_run == 0 )); then
  [[ -d "$spark1_root" && -r "$HOME/.ssh/sparky2_ed25519" ]] || die "Run this queue on Spark #1"
  mkdir -p "$spark1_root/logs"
  exec 9>"$spark1_root/logs/queue_v4_training_pipeline.lock"
  flock -n 9 || die "The v4 queue is already running"
  exec > >(tee -a "$spark1_root/logs/queue_v4_training_pipeline.log" 9>&-) 2>&1
  trap 'rc=$?; log "ERROR queue failed at line $LINENO (exit $rc)"; exit "$rc"' ERR
fi

log "Wait for v3 completion on both Spark ranks"
wait_for_ranks "$v3_container"
require_files 2 "$v3/best_convnext_ordinal.pt"

log "Step A — Export v3 TTA predictions and extract full-resolution CV features"
export_convnext_split v3 val "$v3" "$dataset"
export_convnext_split v3 test "$v3" "$dataset"
# Reuse pre-extracted CV features from Spark #1 when available to avoid duplicate CPU work.
if (( dry_run == 0 )) && files_ready 1 "$cv_features" && ! files_ready 2 "$cv_features"; then
  while tmux has-session -t '=cv-feat-v3' 2>/dev/null; do
    log "Waiting for Spark #1 cv-feat-v3 extraction before syncing to Spark #2"
    sleep "$poll_seconds"
  done
  log "Syncing pre-extracted $cv_features from Spark #1 to Spark #2 over 200G QSFP"
  scp -o BatchMode=yes -o StrictHostKeyChecking=no -i "$HOME/.ssh/sparky2_ed25519" -o IdentitiesOnly=yes \
    "$spark1_root${cv_features#/work}" "nvidia@$spark2_ip:$spark2_root${cv_features#/work}"
fi
# --resume checks existing IDs so a partial JSONL can be continued safely.
run_python 2 cpu cv-features /work/scripts/extract_card_cv_features.py \
  "$dataset/train.jsonl" "$dataset/val.jsonl" "$dataset/test.jsonl" \
  --dataset_root "$dataset" --out "$cv_features" --workers 4 --resume
require_files 2 "$cv_features"

log "Step B — Pre-cache $backbone on both Sparks and run two-node RoCE DDP"
launch_v4
wait_for_ranks "$v4_container"
require_files 2 "$dino/best_multiview_ordinal.pt" "$dino/val_preds.npz" "$dino/test_preds.npz" "$dino/metrics_stream.jsonl"

log "Step C — Fit vision and CV fusion and build the four-model scoreboard"
log "Scoreboard uses the original v2 holdout for v2 and the v3 holdout for v3, DINOv2 and fusion"
if ! files_ready 2 "$ensemble/fusion_model.json" "$ensemble/fusion_report.json" "$ensemble/error_audit.json"; then
  run_python 2 cpu fusion /work/scripts/train_ensemble_fusion.py \
    --model_preds "convnext_v3:$v3/v3_val_preds.npz:$v3/v3_test_preds.npz" \
    --model_preds "dinov2_v4:$dino/val_preds.npz:$dino/test_preds.npz" \
    --cv_features "$cv_features" --output_dir "$ensemble"
fi
require_files 2 "$ensemble/fusion_model.json" "$ensemble/fusion_report.json" "$ensemble/error_audit.json"
export_convnext_split v2 test "$v2" /work/datasets/all_sports_psa_v2
if ! files_ready 2 "$dino/dinov2_v4_eval_report.json" "$ensemble/ensemble_v4_eval_report.json"; then
  score_fusion_and_dino
fi
if ! files_ready 2 "$ensemble/comparison.json" "$ensemble/comparison.md"; then
  run_python 2 cpu scoreboard /work/scripts/eval_vision_and_vlm.py \
    --compare_reports "$v2/v2_eval_report.json" "$v3/v3_eval_report.json" \
    "$dino/dinov2_v4_eval_report.json" "$ensemble/ensemble_v4_eval_report.json" \
    --names v2 v3 dinov2_v4 ensemble_v4 --out "$ensemble/queue_comparison"
  for extension in json md; do
    on_node 2 mv -- "$spark2_root${ensemble#/work}/queue_comparison.$extension" \
      "$spark2_root${ensemble#/work}/comparison.$extension"
  done
fi
require_files 2 "$ensemble/comparison.json" "$ensemble/comparison.md"

log "Step D — Grounded VLM comparisons and Qwen2.5-VL LoRA dataset prep"
if ! distill_ready; then
  wait_for_diffs
  select_vlm_pairs
  run_python 1 cpu-host compare-vlm /work/scripts/card_vlm_compare.py \
    --diffs "$distill/selected_cv_diffs.jsonl" --out-dir "$comparisons" \
    --vlm-url "$vlm_url" --workers 1 --max-pairs "$vlm_max_pairs"
  require_files 1 "$comparisons/vlm_comparisons.jsonl" "$comparisons/lora_defect_rationale.jsonl" \
    "$comparisons/lora_pairwise_compare.jsonl" "$dataset/val.jsonl" "$dataset/test.jsonl"
  run_python 1 cpu build-distill /work/scripts/build_vlm_distill_dataset.py \
    --vlm-dir "$comparisons" --cv-diffs "$distill/selected_cv_diffs.jsonl" \
    --dataset-dir "$dataset" --out-dir "$distill"
fi
(( dry_run )) || distill_ready || die "Distillation train/val output is empty or split verification failed"

if (( run_vlm_lora )) && ! files_ready 1 "$lora/training_summary.json"; then
  require_files 1 /work/scripts/train_psa_grader_lora.py "$dataset/val.jsonl" "$dataset/test.jsonl"
  train_vlm_lora
  require_files 1 "$lora/training_summary.json"
fi
log "v4 pipeline complete"
