# All-sports PSA grading dataset v7

[← Project README](../README.md) · [Documentation Index](README.md) · [V7 Training](training_v7.md)

**TL;DR:** The December 12, 2026 release has 75,354 unique PSA certificates, 60,282 training examples and 452,124 images. The largest training gaps are recent PSA 1–3 cards and comparisons at the PSA 8/9 and 9/10 boundaries. The independent defect labels are pending.

## Location and scope

The private package lives under `logs/dataset_build_v7/all_sports_psa_v7` on the Mac and `~/card-grading/datasets/all_sports_psa_v7` on each Spark. Keep the photographs, certificate reads, titles and row-level data private. No personal scans were used. The [v6 package](dataset_v6.md) is preserved.

Each row has a front, a back and four front corner views. The inventory contains 80,630 Fanatics Collect listings, 62,909 REA listings, 7,018 Huggins & Scott listings and 13,155 Collector Crypt listings. Of those 163,712 candidates, 88,358 were quarantined. The release retains 55,068 v6 examples, recovers 13,598 earlier exclusions and adds 6,688 newly sourced examples. The sports filter removed 75 previous records, including non-sport subjects and season passes. The 20,286 additions and 75 removals give a net increase of 20,211.

| Partition | V7 cards | Retained from v6 | Use |
|---|---:|---:|---|
| Train | 60,282 | 44,053 | Fit model parameters |
| Validation | 5,652 | 4,132 | Select the recipe and checkpoint |
| Calibration | 3,768 | 2,755 | Fit probability calibration or fusion |
| Test | 5,652 | 4,128 | Evaluate frozen decisions |

Every retained v6 record keeps its split, grade, certificate and six image hashes. Newly admitted cards with known previous training or validation exposure stay in training. New copies of a protected v6 unseen family stay in test unless prior fit exposure excludes them. Of the 5,652 test cards, 5,174 have no known v2, v3 or v5 fit overlap by ID or certificate. Keep `test_no_prior_fit.csv` for reproducing earlier results. For a warm start, the [extended exposure audit](research.md#inventory-and-historical-evaluation) also excludes 26 possible v1 and v4 matches, leaving 5,148 test cards. The 4,128 retained v6 test IDs in `v6_resolution.csv` provide a fixed comparison set for two models when prior exposure permits.

Test cohorts include 2,898 familiar designs, 1,289 corroborated unseen families, 949 unknown designs and 516 ambiguous or validation-only cases. Preserve the latter two in aggregate scores. Report familiar and unseen separately. The historical paired comparison still has 192 members.

## Training

The [v7 training guide](training_v7.md) describes the stopped run and how to stage a fresh queue. Both trainers use `--v7_schedule --selection_only`. Stage the current project code for a new run. The archived release scripts on the Sparks predate the updated batching and restart checks. The release images, splits, draw schedules and pair libraries are unchanged.

For a controlled DINOv2 comparison, use the same full pair index and `--pair_ratio 0.25` in both arms. Set `--pair_weight 0` for the control and 0.30 for ranking. The runtime batch planner balances source direction by grade pair within each epoch. It uses 14,090 distinct pairs for 37,675 comparisons over the eight schedules. The library sizes below count eligible edges before packing. A separate lower-reuse experiment can select `--pair_index "$D/same_card_pairs_core_train.jsonl"`.

The sampler considers grade, era, photography source, inferred design, set, subject and rare cells. A training epoch draws 60,282 examples. The first eight epochs contain 44,593–44,712 distinct IDs per epoch and include every training ID across the block. The per-epoch limits are four draws per card, six for pre-1950 PSA 9–10 or 1990+ PSA 1–3, and 32 per inferred design. The largest observed set and subject counts were 2,915 and 1,103. These groups come from parsed names and are approximate. The effective sample size of the weights is 36,753. Never count repeated draws as new labeled cards.

Schedule files `epoch_000.jsonl` through `epoch_007.jsonl` reference the exact order of `train.jsonl`. The bundled sampler regenerates them from the stored weights and seed 7227. Trainer epoch one uses schedule zero. Subsequent blocks use a new deterministic ordering. The distributed batching code groups eligible pairs within the draw budget and keeps the total multiplicity of each card. Avoid applying a second sampler. Resolve comparisons only from explicit low/high ID edges, even when several cards share an issue key.

Use only the six cropped images and intentionally selected image-derived features as inputs. Keep original paths, titles, source, IDs, certificates, OCR, grade evidence, sampling data and the review key out of the predictors. Original paths can contain grades. Join `cv_features_v7.jsonl` by ID and honor the validity mask on the 23-field compatibility vector. Use image quality measurements as diagnostics. Unknown centering values have neutral numeric placeholders. The archived table uses the original crop geometry to refine centering. The [deployable correction](training_v7.md#selection-and-final-evaluation) calculates its measurements directly from the six views during calibration, evaluation and serving. This keeps the required inputs available for new scans.

## Matched comparisons

A comparison requires separate training certificates, a one- or two-grade gap, matching year, issue, subject, sport, inferred edition and a matching number or qualified T206 reverse advertisement. The matcher considers print, finish, color, material hints, poses and available factory text. Both faces must pass artwork and color checks. Cross-source counts are symmetric at each grade boundary. All 391 previously flagged comparisons are excluded. OCR and thumbnail matching can still miss variants. The matches have automated evidence, without independent expert confirmation.

| Library | Comparisons | Adjacent grades | Maximum per card | Maximum per design |
|---|---:|---:|---:|---:|
| V6 | 10,362 | 8,239 | 3 | 20 |
| V7 core | 13,477 | 10,336 | 3 | 20 |
| V7 full | 24,633 | 18,204 | 8 | 64 |

The full library links 17,676 cards across 3,216 inferred designs. Its 405 T206 comparisons include 100 of the 242 earlier proposals. The core is a subset of the full library. The larger library increases reuse, so use the core to compare at the earlier caps. The training set contains 25,778 inferred design IDs, of which 25,552 have corroborating identity evidence. A design ID could be assigned to 50,768 training cards. Changes to variant matching and T206 coverage affect counts across versions.

## Remaining acquisition priorities

| Training target | Available | Goal |
|---|---:|---:|
| Pre-1950 PSA 7–8 | 1,098 | 1,000 |
| Pre-1950 PSA 9–10 | 171 | 150 |
| 1950–69 PSA 10 | 166 | 350 |
| 1970–89 PSA 1–3 | 810 | 1,500 |
| 1990–2009 PSA 1–3 | 176 | 1,000 |
| 2010 onward PSA 1–3 | 38 | 750 |
| PSA 8/9 pairs | 1,203 | 3,000 |
| PSA 9/10 pairs | 1,371 | 3,000 |

Prefer independently graded examples from other sources in the four dated strata where one source still accounts for over 70% of scheduled weight. These are PSA 1–3 in 1970–89, 1990–2009 and 2010 onward, plus PSA 4–6 in 1990–2009. The most recent low-grade group has only two sources. The sampler preserves regular exposure to the few existing cards in these cells. New source coverage is required to reduce this dependence further.

The 102 priority leads yielded 56 admissions, of which 30 matched both grade neighbors. Across all sources 28 of the 687 earlier gaps were filled, 651 remain open and eight pairs of anchors need a new check. See `gap_resolution.csv` for the exact decisions. `missing_grades.csv` supplies 1,033 search targets under v7 design rules.

The blinded queue contains 500 training cases per grade. Its eight facets are corner, edge, surface, structure, centering, print, color and capture. Use present, absent or unobservable. Null means pending. Keep grades and the separate case key away from reviewers, obtain two independent reviews and resolve disagreements before fitting defect targets. No independent annotations were available for this release.

## Reproduction and verification

The [build scripts](../scripts/v7) depend on the private v6 manifests, archived photographs, review CSVs, OCR templates and pinned extraction code. The jobs select 29,971 prior geometry failures and 47,358 label or barcode checks. The catalog contributes 9,538 new candidates. The two archives render and verify the six views. Local measurements, duplicate resolution and quality checks precede selection. The ledger has one final outcome per listing. `provenance.json` records source and code hashes. The private build keeps the rendered batches and feature caches for reproduction.

To check an installed package from the repository root, run the following with the project environment.

```sh
D=logs/dataset_build_v7/all_sports_psa_v7
PYTHONPATH=scripts/v7:scripts/v6:scripts .venv/bin/python scripts/v7/v7_validate.py "$D" \
  --parent logs/dataset_build_v6/all_sports_psa_v6
```

The validator checks the split files, historical membership, dual certificate reads, grade evidence, image paths, feature coverage, exact hashes, comparison and schedule budgets, and the absence of extra files. The checks cannot authenticate a physical slab or guarantee that an item never received a different certificate. Scope detection, OCR, edge fitting and edition identity are fallible. The 64-card visual sample checks all sources, grades and splits. No model was fitted, so the release establishes data coverage and loader compatibility only.

## Installed release

All three copies have the same checksum index, with SHA-256 `7254b85d24d88aba4b6cb0a9829d89a2eafba577bebea9486cd4b40f6d63678f`. Each copy has 452,163 indexed files and occupies 89,891,849,630 bytes including the index. The ConvNeXt and multiview loaders returned matching unaugmented tensors on all 64 sampled cards on both Sparks. The original release simulation preserved draw counts across two ranks and produced 4,842 comparisons in one epoch. The updated planner described above changes which eligible pairs share a batch. The local verification report is in `logs/dataset_build_v7/verification.json`.
