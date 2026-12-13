# V7 training on the two DGX Sparks

**TL;DR:** Run `v7-20261212-2058` started on December 12, 2026 at 8:59 p.m. Pacific. Both Sparks train one model at a time. ConvNeXt V2 Large goes first, followed by DINOv2 Large without ranking and DINOv2 Large with matched pairs. A separate process calibrates and evaluates the frozen choices.

## Live run

[TensorBoard](http://sparky2.local:6006/#scalars) tracks the three stages under `v7-20261212-2058`. Each stage writes an event after the first optimizer update and then every 25 updates. Checkpoints and validation metrics appear after each complete epoch. A falling training loss alone cannot establish grading quality.

The [queue](../scripts/queue_v7_training_pipeline.sh) runs inside tmux on Spark 1. It waits for both containers to exit successfully and checks that eight validation epochs and 30,144 updates were recorded before starting the next model. It survives closing the Mac client. A host reboot or a failed rank may require recovery. The queue does not overwrite an existing run or silently start a replacement.

From the Mac, read the queue and the latest metrics with this command.

```sh
ssh sparky1 'cd ~/card-grading && bash runs/v7-20261212-2058/scripts/queue_v7_training_pipeline.sh v7-20261212-2058 status'
```

Both hosts keep a run-specific code snapshot in `~/card-grading/runs/v7-20261212-2058`. The original release and the archived `build/v7/training` copies remain intact. Spark 2 is rank zero. Its `convnext`, `dino_control` and `dino_pairs` directories receive the metric streams, the best weights and the last restartable checkpoints. The supervisor log is `queue.log` on Spark 1. The report directory on Spark 2 is `final` under this run. No production grading service is switched automatically.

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
3. Both trainers include `--selection_only`. It keeps temperature at 1 and skips test loading and scoring. The evaluator restores saved DINOv2 view dimensions. Only the paired trial receives the pair manifest. No calibration or test manifest is mounted in a training job.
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
--backbone_lr 2e-5 --head_lr 3e-4 --phone_aug --pair_ratio 0 --pair_weight 0
```

Both trainers reject non-finite gradient norms and publish v7 checkpoints by atomic replacement. They use CUDA BF16 autocast, AdamW, gradient clipping at 1.0, an 8% warmup and cosine decay to 5% of peak. Use the default training seed 42. The v7 draw schedule has its own seed 7227. Across all eight schedules the two shards each receive 30,141 draws per epoch. Each rank has 7,536 microbatches, with three slightly smaller batches. This gives 3,768 optimizer updates per epoch, 30,144 over eight epochs and no partial accumulation window. The 482,256 draws cover all 60,282 training IDs. They include repeats. Use no extra sampler.

For a single Spark, four cards with four accumulation steps give the same nominal batch. The 15,071 microbatches leave three in the final update. Both trainers now divide by the actual number of microbatches in that last window. The recommended two-rank settings avoid this issue.

The DINOv2 ranking comparison keeps the control setup and changes the output directory and pair options. Use `--pair_ratio 0.25 --pair_weight 0.30 --pair_margin 0.5` for the packaged full index. The lower-reuse alternative adds `--pair_index /release/same_card_pairs_core_train.jsonl`. The requested ratio is a ceiling on scheduled pair placement. The actual full index yielded 4,755–4,926 in-batch comparisons per epoch. With four cards per GPU about 32% of batches had a comparison. With eight that rose to about 64%. The loss averages comparisons within each batch, so changing batch size changes ranking strength even at a fixed global batch. Hold it constant.

## Selection and final evaluation

1. Choose the best uncalibrated checkpoint for each trial by continuous mean absolute grade error on the 5,652 validation cards. Compare the two DINOv2 checkpoints on the same validation IDs and retain the one with lower raw MAE for the ensemble. Use the control on a tie. No test-time augmentation is used.
2. The [finalization script](../scripts/v7/finish_v7.sh) exports validation and calibration predictions for all three checkpoints. The [fitter](../scripts/v7/finalize.py) uses only the 3,768 calibration rows to fit temperatures, nonnegative blend weights and the optional residual correction. Nested five-fold cross-validation estimates the contribution of image-derived measurements. The residual qualifies only if it improves out-of-fold MAE. The prior v5 audit documents why historical scores are unsuitable for a direct comparison.
3. Discard quality diagnostics for blur, exposure, pixel dimensions and aspect ratio. Keep 19 candidate measurements from the 23-field feature vector. A false validity flag becomes a missing value. After feature transformation, impute each missing value and derived interaction at its fitting fold's mean, which contributes zero to the standardized linear prediction. A row with no usable measurements falls back to the image model. The mask audit covered all 60,282 training rows. It found 54,678 with at least one unmeasured centering value.
4. Choose the final predictor by validation MAE among ConvNeXt, the winning DINOv2, their probability blend and the eligible residual correction. The comparison reports retain both DINOv2 trials. Save `final/fit/decision.json`, `final/fit/selected_model.json` and hashes of these files and the three best checkpoints. Only then can the test phase begin.
5. Export one set of predictions per frozen checkpoint for the 5,652 test rows. The scoring process receives a read-only decision and cannot refit it. The full comparison in `final/test/test_report.json` includes grade, source, sport, era, design familiarity and a subset without known prior fit exposure. The selected predictor also has a Markdown report and a prediction archive. The queue leaves the live grader in place.

## Pre-launch benchmark record

The probes used the release trainers with a bounded loader or an early copy of the selection-only changes. The original trainers received an empty test manifest. The selection runs had no test manifest. No calibration or test images were used for fitting, benchmarking or recipe selection. The GPU runs stopped after the timed steps or a short validation pass and retained no model. Both GPUs returned to idle and the pre-existing services were still running.

The Mac ran 81 targeted tests successfully and skipped 14, including 13 requiring PyTorch or Transformers. The Spark container ran all 63 multiview tests successfully. The isolated selection copy passed those 63 and two additional synthetic tests covering fit, resume and evaluation without any test file. These counts overlap. The Mac staging recipe also reproduced all five tested Python files byte for byte.

Local measurements are in `logs/training_review_v7/measurements.json`, with per-epoch comparison statistics in `batches.jsonl` in the same directory. The review folder also contains the bounded probe, repeat commands, the train-only cache helper and test logs. Treat these as private local artifacts.
