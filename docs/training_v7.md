# V7 training on the two DGX Sparks

[← Project README](../README.md) · [Documentation Index](README.md) · [Dataset v7](dataset_v7.md)

**TL;DR:** Both Sparks train ConvNeXt V2 Large first, then run the DINOv2 control and ranking trials on identical batches. Each launch uses a fresh run ID and the same verified code on both hosts. The [dashboard](http://sparky1.local:6007/?tab=overview) follows the active stage automatically.

## Reading the dashboard

The overview shows the last logged optimizer step. Each model runs for eight epochs of 3,768 steps. The trainer normally reports every 25 steps, so the progress bar can stay still for more than a minute while [GPU readings](http://sparky1.local:6007/?tab=thermals) update every two seconds. The next validation time estimates when validation will start, based on recent throughput in this epoch.

Use [Training](http://sparky1.local:6007/?tab=training) to inspect an older run or select **Follow latest run** to return to the active model. [Head-to-Head](http://sparky1.local:6007/?tab=h2h) shows each model’s lowest validation MAE and the exact and within-one-grade accuracies from that same epoch. Scores appear after validation. [TensorBoard](http://sparky2.local:6006/#scalars) provides the underlying events.

Spark 1 runs the dashboard as the separate user service `spark-monitor.service`. Its [health check](http://sparky1.local:6007/health) confirms that the monitor has a snapshot. Check the run ID, stage status and last metric time to confirm training progress.

## Run history and status

Run `v7-20261212-2228` started ConvNeXt on both Sparks on December 12, 2026 at 10:29 p.m. Pacific. This was a fresh launch at step zero.

Run `v7-20261212-2058` stopped on December 12, 2026 at 9:55 p.m. Pacific. The last logged ConvNeXt step was 1,100 of 3,768 in epoch one. Neither DINOv2 trial started. That run has no restartable checkpoint. Both hosts retain its code and logs under `~/card-grading/runs/v7-20261212-2058`.

Spark 1 supervises the queue. Spark 2 is rank zero. To inspect the latest launched queue without starting any work, run the following from the Mac. Check the container status along with the last logged step. A stopped run retains its metrics.

```sh
ssh sparky1 'cd ~/card-grading && set -- runs/v7-*/queue.log
  for log do test -f "$log" && latest=$log; done
  dir=${latest:?No v7 queue log found}
  dir=${dir%/*}
  echo "${dir##*/}"
  bash "$dir/scripts/queue_v7_training_pipeline.sh" "${dir##*/}" status'
```

## Staging a fresh run

Build a new [local snapshot](../scripts/v7/prepare_run.py) from the project root. The command refuses to overwrite an existing directory. It copies only source files. It does not connect to the Sparks.

```sh
run="v7-$(date +%Y%m%d-%H%M)"
bundle="logs/$run"
python scripts/v7/prepare_run.py "$bundle"
(cd "$bundle" && shasum -a 256 -c training.sha256 report.sha256)
```

When scheduling a new run, copy the complete snapshot to fresh directories on both hosts. The following commands stage the files and run preflight checks. They leave the queue stopped.

```sh
for host in sparky1 sparky2; do
  ssh "$host" "mkdir -m 700 card-grading/runs/$run" || exit 1
  rsync -a "$bundle/" "${host}:card-grading/runs/$run/" || exit 1
done
ssh sparky1 "bash card-grading/runs/$run/scripts/queue_v7_training_pipeline.sh $run preflight"
```

After reviewing available memory and the preflight results, the separate launch command is `ssh sparky1 "tmux new-session -d -s $run bash card-grading/runs/$run/scripts/queue_v7_training_pipeline.sh $run queue"`. The [queue](../scripts/queue_v7_training_pipeline.sh) compares the two hosts' manifests and replays the training batches before starting either GPU. It writes `matched-batches.json` and `queue.log` on Spark 1. Each stage must complete eight validation epochs and 30,144 updates with verified winning weights. Spark 2 writes the metrics, checkpoints and final report. The queue leaves production grading unchanged.

## Time budget

| One eight-epoch fit of each model | ConvNeXt V2 Large | DINOv2 Large with ranking | Time until both finish |
|---|---:|---:|---:|
| Both Sparks working together, one model at a time | 26.2 h | 21.1 h | 47.4 h |
| Separate simultaneous jobs, ConvNeXt on Spark 1 and DINOv2 on Spark 2 | 49.9 h | 38.4 h | 49.9 h |

These are projections from brief runs. The stronger reason to use both GPUs is earlier feedback on each experiment. The estimated 2.6-hour difference for finishing both could change with sustained load. The table includes 60,282 training draws and one 5,652-card validation pass each epoch, using unrounded timings. Budget separately for checkpoint writes, startup, calibration, final scoring and interruptions. The DINOv2 control with ranking disabled reached 6.68 cards/s across both Sparks with zero ranking loss. Budget about 68.4 hours to run ConvNeXt and both DINOv2 trials in sequence.

The two-Spark projections use 5.37 and 6.67 training cards/s and rank-zero validation rates of 9.80 and 12.29 cards/s, respectively. The simultaneous trials gave 2.75 and 3.58 training cards/s, with validation at 9.57 and 12.34 cards/s. Check the projection again after the first full epoch. These probes establish runnable configurations and throughput. They cannot establish the best model, grading accuracy or sustained thermal stability.

## What the hardware tests establish

On December 12, 2026, both hosts had one NVIDIA GB10, 20 logical CPUs and about 121 GiB of OS-visible memory. Spark 2 had about 108 GiB available and 2.2 TiB of disk free. Spark 1 had about 64 GiB available and 605 GiB of disk free. The active vision service on Spark 1 accounted for about 50 GiB in the GPU process list. The existing services remained running. Use the 128 GiB M5 Max Mac for coordination and results. Its project environment lacks PyTorch and these trainers select CUDA or CPU, without an Apple GPU path.

Both hosts had the same training image, PyTorch 2.11.0a0 (NGC 26.02), Transformers 4.56.2, NCCL 2.29.2, cached model revisions, trainer hashes and [v7 package](dataset_v7.md) checksum manifest. The two 200 Gb/s RoCE v2 links were active. NCCL selected its IB transport on both interfaces and the transmit and receive counters increased on both. The rings reported GDR 0. The 200 Gb/s figures describe negotiated link speeds. The training measurements below include communication overhead.

These are timed training draws per second across the participating GPUs. Each draw loads the front, back and four corners. The timing includes data loading, augmentation, forward and backward passes, clipping, AdamW and distributed synchronization. Each probe discarded two warmup updates, synchronized CUDA around the timed interval, and used the slower rank's elapsed time. The distributed runs checked that both ranks had finite, positive, matching gradient norms. Peak memory is the largest PyTorch reservation on one rank. It excludes other processes and some runtime allocations.

| Training configuration | Cards/s | Peak reserved GiB per GPU | Timed cards |
|---|---:|---:|---:|
| ConvNeXt, Spark 1, batch 4 | 2.75 | 21.0 | 128 |
| ConvNeXt, Spark 1, batch 8 | 2.77 | 37.7 | 128 |
| **ConvNeXt, two Sparks, batch 4** | **5.37** | **21.6** | **192** |
| ConvNeXt, two Sparks, batch 8 | 5.45 | 37.7 | 160 |
| ConvNeXt, two Sparks, batch 4, channels last | 5.38 | 21.6 | 160 |
| DINOv2, Spark 2, old dimensions, gradient checkpointing | 2.36 | 7.8 | 128 |
| DINOv2, Spark 2, old dimensions | 3.04 | 26.4 | 128 |
| DINOv2, Spark 2, aligned dimensions | 3.58 | 22.8 | 128 |
| DINOv2, two Sparks, old dimensions | 5.71 | 27.7 | 160 |
| **DINOv2, two Sparks, aligned dimensions** | **6.67** | **24.1** | **192** |

All rows in this table hold the nominal effective batch at 16. DINOv2 used four cards per GPU, phone augmentation and the full train pair index. Gradient checkpointing was off unless indicated. Its primary use here is to recover memory if another workload needs the headroom. Continue saving model checkpoints to disk.

**ConvNeXt.** Batch 8 yielded about 1.6% higher throughput for about 16 GiB more memory per rank. Batch 4 left roughly 37 GiB of host memory available on Spark 1 at the sampled low point. The larger batch left about 20 GiB. The channels-last trial was within 0.4% of the regular layout. PyTorch warned about gradient strides in both layouts. These short measurements give little reason to change layouts. Two independent distributed probes at batch 4 rounded to 5.37 cards/s.

**DINOv2.** I checked the installed encoder's 14 × 14 projection by perturbing only the last row and column. With the old 512 × 384 faces and 384 × 384 corners the projection did not change. The last eight face rows and six columns, and six rows and columns on each corner, were outside complete patches. Resizing to 504 × 378 and 322 × 322 first preserves the full extent in the patch grid. The same perturbation then changed the projection. The faces still use 36 × 27 patches. Each corner now uses 23 × 23 patches, close to the stored 320 × 320 crop. The timing gain combines both resizing choices. Grading accuracy still needs validation.

## Before a long run

1. Check the services, available host memory, free pages, swap activity and CUDA free memory. On the first attempt, CUDA reported only about 1.3 GiB immediately free on Spark 1 and 2.0 GiB on Spark 2. ConvNeXt failed moving its weights to Spark 1 before the first batch. Linux counted cached data in available memory. Advising Linux that clean pages from the v7 training JPEGs could be released restored over 43 GiB free on both hosts. No files were removed. The successful probes used this headroom. Recheck after large file scans.
2. Use the run-specific code verified by `training.sha256` on both hosts and `report.sha256` on Spark 2. The queue pins the measured Docker image by content ID. It uses the offline weights in `~/card-grading/hf` and read-only dataset mounts. The older v5 queue targets a different release.
3. Both trainers include `--selection_only`. It keeps temperature at 1 and skips test loading and scoring. The evaluator restores saved DINOv2 view dimensions. Both DINOv2 trials receive the same training pair manifest. No calibration or test manifest is mounted in a training job.
4. For the tested network use one process per host, Spark 2 as rank 0, Spark 1 as rank 1, local GPU 0 on each, world size 2 and the same free rendezvous port. Both containers used host networking, the InfiniBand devices, unlimited locked memory, 8 GiB shared memory, and one thread each for OpenMP and OpenBLAS. Both used the following settings.

```sh
export MASTER_ADDR=192.168.100.11 MASTER_PORT=29978
export NCCL_SOCKET_IFNAME=enp1s0f1np1 GLOO_SOCKET_IFNAME=enp1s0f1np1
export NCCL_IB_DISABLE=0 NCCL_IB_HCA=rocep1s0f1,roceP2p1s0f1 NCCL_IB_GID_INDEX=3
export TORCH_NCCL_ASYNC_ERROR_HANDLING=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 HF_HUB_OFFLINE=1 HF_HOME=/hf
```

## Training sequence

Use separate fresh runs initialized from the cached public backbones. Avoid starting from the earlier task-specific weights because of the historical exposure documented in the v5 audit. A prior grader's last checkpoint can restore a completed schedule and its optimizer. Reserve `--resume` for a restart of the same experiment. Ensure the same last checkpoint is available on both hosts before resuming. Rank zero writes it, and the trainers restore optimizer state only if every rank has it.

For a v7 restart, copy the matching `best_*_ordinal.pt` alongside the last checkpoint on rank zero. The last checkpoint embeds the committed metric history, best epoch, validation MAE and SHA-256 of the best file. Recovery checks the hash and saved values, restores the winning file and rewrites the event stream to the committed step. Preserve any `.previous` copy during recovery from an interrupted save. The queue itself only launches fresh stages. Older checkpoints from outside v7 lack the embedded validation history and file hash. Both trainers require the matching best file when continuing an older run with a prior score. They check its backbone, epoch and MAE and preserve it in the new directory.

The queue uses these trainer settings, with a separate `/out` mount for each stage. The primary rank also writes to `/tb`.

```sh
# train_convnext_ordinal_grader.py
--dataset_dir /release --output_dir /out \
--backbone facebook/convnextv2-large-22k-384 --v7_schedule --selection_only \
--epochs 8 --batch_size 4 --grad_accum 2 --workers 4 --log_every 25 \
--full_h 512 --full_w 384 --corner_size 256 --backbone_lr 3e-5 --head_lr 3e-4

# train_multiview_ordinal_grader.py, control without ranking
--dataset_dir /release --output_dir /out \
--backbone facebook/dinov2-large --v7_schedule --selection_only --views base \
--epochs 8 --batch_size 4 --grad_accum 2 --workers 4 --log_every 25 \
--full_h 504 --full_w 378 --corner_size 322 --eval_batch_size 8 \
--backbone_lr 2e-5 --head_lr 3e-4 --phone_aug --pair_ratio 0.25 --pair_weight 0 --pair_margin 0.5
```

Both trainers reject non-finite gradient norms and publish v7 checkpoints by atomic replacement. They use CUDA BF16 autocast, AdamW, gradient clipping at 1.0, an 8% warmup and cosine decay to 5% of peak. Use the default training seed 42. The v7 draw schedule has its own seed 7227. Across all eight schedules the two shards each receive 30,141 draws per epoch. Each rank has 7,536 microbatches, with three slightly smaller batches. This gives 3,768 optimizer updates per epoch, 30,144 over eight epochs and no partial accumulation window. The 482,256 draws cover all 60,282 training IDs. They include repeats. Use no extra sampler.

For a single Spark, four cards with four accumulation steps give the same nominal batch. The 15,071 microbatches leave three in the final update. Both trainers now divide by the actual number of microbatches in that last window. The recommended two-rank settings avoid this issue.

Both DINOv2 trials use the same packed batches, pair index, augmentation settings and seed. Change only the output paths and `--pair_weight`, from 0 for the control to 0.30 for ranking. The ratio of 0.25 limits pair placement. Preserve the four-card microbatch size because ranking loss is averaged within a batch.

The [eight-epoch replay](../scripts/v7/check_batches.py) checks every in-batch comparison against the training index, verifies draw counts and fails on any directional difference for a given source pair and grade pair within an epoch. On the unchanged release it counted 37,675 comparisons, 14,090 distinct pairs and 15,305 participating cards. The most frequently used pair appeared eight times and the most frequently compared card appeared 28 times. Matching directions reduced total comparisons from 38,713. For PSA 9/10, Collector Crypt and Fanatics Collect now contribute 53 comparisons in each direction, previously 158 and 53. These figures measure exposure. Accuracy still requires validation.

```sh
PYTHONPATH=scripts python scripts/v7/check_batches.py logs/dataset_build_v7/all_sports_psa_v7
```

## Selection and final evaluation

1. Choose the best uncalibrated checkpoint for each trial by continuous mean absolute grade error on the 5,652 validation cards. Compare the two DINOv2 checkpoints on the same validation IDs and retain the one with lower raw MAE for the ensemble. Use the control on a tie. No test-time augmentation is used.
2. The [finalization script](../scripts/v7/finish_v7.sh) exports validation and calibration predictions for all three checkpoints. The [fitter](../scripts/v7/finalize.py) uses only the 3,768 calibration rows to fit temperatures, nonnegative blend weights and the optional residual correction. Nested five-fold cross-validation estimates the contribution of image-derived measurements. The residual qualifies only if it improves out-of-fold MAE. The prior v5 audit documents why historical scores are unsuitable for a direct comparison.
3. For the optional image-feature correction, verify each input JPEG against its manifest hash. Compute measurements directly from the six images using the same [extractor](../scripts/extract_card_cv_features.py) as serving. Project validation and calibration separately. Only project test images after the decision is frozen. The release's archival feature table includes a second centering pass that uses geometry from the original auction frame. A live scan lacks that information. In a check of 16 validation cards per source, the archival and image-only centering flags differed on 19 fronts and three backs. The corrected offline and serving paths matched on all 1,472 measurements and validity flags, including the 1,216 fields eligible for prediction.
   Discard blur, exposure, pixel dimensions and aspect ratio. The residual has 19 candidate measurements. Mark invalid measurements as missing. After transformation, impute missing values and derived interactions at each fitting fold's mean. They contribute zero to the standardized linear prediction. A row with no usable measurements falls back to the image model.
4. Choose the final predictor by validation MAE among ConvNeXt, the winning DINOv2, their probability blend and the eligible residual correction. The comparison reports retain both DINOv2 trials. Save `final/fit/decision.json`, `final/fit/selected_model.json` and hashes of these files and the three best checkpoints. Only then can the test phase begin.
5. Export one set of predictions per frozen checkpoint for the 5,652 test rows. The scoring process receives a read-only decision and cannot refit it. The full comparison in `final/test/test_report.json` includes grade, source, sport, era, design familiarity and a subset without known prior fit exposure. The selected predictor also has a Markdown report and a prediction archive. The queue leaves the live grader in place.

## Verify a frozen winner before deployment

Once a new run has completed, use a separate loopback port for a local serving check with the cached backbones. Supply the complete run and the release validation views.

```sh
HF_HUB_OFFLINE=1 python scripts/serve_convnext_grader.py --v7-run "$RUN_DIR" \
  --validation-dir "$RELEASE_DIR" --host 127.0.0.1 --port 18002
```

The service checks the frozen decision, the declared image-feature method, the selected configuration and required checkpoint hashes. It reproduces the stored validation probability vectors with an absolute tolerance of 0.0005 per class before accepting requests. It uses the selected members, temperatures and feature validity masks with test-time augmentation disabled. On failure, inspect the run artifacts and preprocessing before switching service traffic. The app sends all four corners cropped from the full-resolution front. Older clients that omit them get corners derived from their transmitted front.

## Pre-launch benchmark record

The probes used the release trainers with a bounded loader or an early copy of the selection-only changes. The original trainers received an empty test manifest. The selection runs had no test manifest. No calibration or test images were used for fitting, benchmarking or recipe selection. The GPU runs stopped after the timed steps or a short validation pass and retained no model. Both GPUs returned to idle and the pre-existing services were still running.

The Mac ran 81 targeted tests successfully and skipped 14, including 13 requiring PyTorch or Transformers. The Spark container ran all 63 multiview tests successfully. The isolated selection copy passed those 63 and two additional synthetic tests covering fit, resume and evaluation without any test file. These counts overlap. The Mac staging recipe also reproduced all five tested Python files byte for byte.

Local measurements are in `logs/training_review_v7/measurements.json`, with per-epoch comparison statistics in `batches.jsonl` in the same directory. The review folder also contains the bounded probe, repeat commands, the train-only cache helper and test logs. Treat these as private local artifacts.
