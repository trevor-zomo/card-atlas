#!/usr/bin/env bash
# Invoked by the queue on Spark 2, after all three trainers successfully finish.
set -euo pipefail
umask 077
run=${1:?missing run}
image=${2:?missing image}
[[ $run =~ ^v7-[0-9]{8}-[0-9]{4}$ ]] || exit 2
root="$HOME/card-grading"
dir="$root/runs/$run"
data="$root/datasets/all_sports_psa_v7"
final="$dir/final"
# Never automatically rerun or overwrite any prior scoring pass.
mkdir "$final"
exec > >(tee -a "$final/progress.log") 2>&1
trap 'echo "V7 evaluation failed at line $LINENO" >&2' ERR
common=(--rm --pull never --init --network none --shm-size=8g --user "$(id -u):$(id -g)" --entrypoint python3
        -e HOME=/tmp -e USER=nvidia -e PYTHONPATH=/report:/scripts -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONUNBUFFERED=1
        -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e HF_HUB_OFFLINE=1 -e HF_HOME=/hf
        -v "$dir/scripts:/scripts:ro" -v "$dir/report:/report:ro")
models=(convnext dino_control dino_pairs)

checkpoints() {
  local model arch
  for model in "${models[@]}"; do
    arch=multiview
    if [[ $model == convnext ]]; then arch=convnext; fi
    sha256sum "$model/best_${arch}_ordinal.pt"
  done
}

predict() {
  local split="$1" out="$2" model arch batch ckpt
  for model in "${models[@]}"; do
    arch=multiview
    batch=8
    if [[ $model == convnext ]]; then arch=convnext; batch=4; fi
    ckpt="$dir/$model/best_${arch}_ordinal.pt"
    echo "Exporting $model for $split"
    python3 "$dir/scripts/v7/release_train_cache.py"
    docker run "${common[@]}" --name "card-$run-$split-$model" --gpus all \
      -v "$data/cards:/release/cards:ro" -v "$data/$split.jsonl:/release/$split.jsonl:ro" \
      -v "$root/hf:/hf:ro" -v "$ckpt:/best.pt:ro" -v "$out:/out" \
      "$image" /scripts/eval_vision_and_vlm.py --checkpoint /best.pt --dataset_dir /release --split "$split" \
      --temperature 1 --workers 4 --batch_size "$batch" --out_dir "/out/$model" --name "$model" --device cuda
    mv "$out/$model/eval_report.json" "$out/$model/$split.json"
    mv "$out/$model/eval_report.md" "$out/$model/$split.md"
  done
}

(cd "$dir"; checkpoints > "$final/models.sha256")
(cd "$data"; grep -E '  (val|calibration|cv_features_v7)\.jsonl$' SHA256SUMS | sha256sum -c -)
mkdir "$final/fit"
fit=(-v "$data/val.jsonl:/release/val.jsonl:ro" -v "$data/calibration.jsonl:/release/calibration.jsonl:ro"
     -v "$final/fit:/out")
# Only the projection process receives the mixed feature index. The fitter receives
# separate per-split files without certificates, grades, source or quality diagnostics.
docker run "${common[@]}" "${fit[@]}" -v "$data/cv_features_v7.jsonl:/release/cv_features_v7.jsonl:ro" \
  "$image" /report/finalize.py prepare-fit
predict val "$final/fit"
predict calibration "$final/fit"
docker run "${common[@]}" "${fit[@]}" "$image" /report/finalize.py fit

(cd "$dir"; sha256sum -c "$final/models.sha256")
(cd "$final/fit"; sha256sum decision.json selected_model.json > "$final/decision.sha256")
echo "Validation choice, calibration and model hashes frozen. Starting final scoring."
(cd "$data"; grep -E '  (test|cv_features_v7)\.jsonl$' SHA256SUMS | sha256sum -c -)
mkdir "$final/test"
test_args=(-v "$data/test.jsonl:/release/test.jsonl:ro" -v "$final/test:/out")
docker run "${common[@]}" "${test_args[@]}" -v "$data/cv_features_v7.jsonl:/release/cv_features_v7.jsonl:ro" \
  "$image" /report/finalize.py prepare-test
predict test "$final/test"
(cd "$final/fit"; sha256sum -c "$final/decision.sha256")
(cd "$dir"; sha256sum -c "$final/models.sha256")
docker run "${common[@]}" "${test_args[@]}" -v "$final/fit/decision.json:/frozen/decision.json:ro" \
  "$image" /report/finalize.py score
test -s "$final/test/test_report.json"
