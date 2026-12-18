# All-sports PSA grading dataset v6

[← Project README](../README.md) · [Documentation Index](README.md) · [Dataset v7](dataset_v7.md)

**TL;DR:** The December 12, 2026 build screened 154,174 listings and retained 55,143 distinct PSA certificates. The release contains 330,858 images and 10,362 training comparisons. The separate scanner pilot has 150 real cards and no independent grades yet.

## What to use

The private release directory is `datasets/all_sports_psa_v6` under the card-grading data root on both Sparks. The local copy is under `logs/dataset_build_v6/all_sports_psa_v6`. Keep the scans, grade evidence, item titles, certificate data and row lists private. The code is under [scripts/v6](../scripts/v6). Earlier releases remain available.

All three installations contain the same 330,879 indexed files. The SHA-256 of the checksum index is `e6586b19e3b9c937036022432cc44ddd38aa67268b8d1842bd0c18bc7e063eb4`. The package including the index occupies 67,081,273,506 bytes. The ConvNeXt and multiview PyTorch loaders returned matching unaugmented tensors for the 48 sampled cards on each Spark at identical input sizes. No model was trained. The local verification report is in `logs/dataset_build_v6/verification.json`.

| Partition | Cards | Use |
|---|---:|---|
| Training | 44,114 | Fit the model |
| Validation | 4,136 | Pick the training recipe and checkpoint |
| Calibration | 2,757 | Fit fusion weights and probability calibration |
| Test | 4,136 | Evaluate after those decisions are frozen |

The partition proportions are 80%, 7.5%, 5% and 7.5%, rounded to whole cards. The builder stratifies by source, era and grade after copy resolution. The test set includes 2,014 examples with familiar designs, 868 corroborated design families absent from the other three partitions, 1,051 unresolved designs and 203 ambiguous or validation-only matches. The last two groups belong in the overall test result and stay outside familiar-versus-unseen comparisons.

A model initialized from an earlier grader may have seen some of the new test images or physical cards. Of 4,136 test records, 479 have a previous training or validation match, including 61 with a v5 training match. Use `test_no_prior_fit.csv` for the 3,657 test IDs with no known training or validation match by ID or certificate in the available v2, v3 and v5 files. The historical comparison flags identify 2,135 screened v5 test examples and 192 members of the previous paired sample. These groups overlap. Run both models on the same new images for a controlled comparison. The [v5 audit](dataset_audit_v5.md) explains why the old metric alone cannot establish improvement.

## Checks and tradeoffs

* The source totals were 80,630 Fanatics Collect, 62,909 REA, 7,018 Huggins & Scott and 3,617 Collector Crypt. The accepted counts were 35,236, 17,694, 408 and 1,805 respectively. The ledger assigns a decision to every input. Of 7,101 v5 rows previously flagged for review, 1,399 passed after rebuilding and 5,702 stayed out. The five known wrong associations stayed in quarantine.
* Each included record has one whole-number grade consistent with the listing and a separate read of the printed grade. The digit templates came from serial digits. The front barcode, back code and printed serial must agree with one another and with any supplied certificate. Printed identity is cross-checked against the listing. These automated checks cannot establish the authenticity of a slab.
* Crop each face independently, then derive four loupes from 22% of the short side of the full-resolution rectified front. The face files are at most 1,600 pixels on the long side and the loupes are 320 × 320. The builder screened every saved view for readable codes. It retried black 1971 borders using the green reverse and re-extracted suspect holder clips from native photographs. It retained a small guard to protect worn corners. A visual review sampled all four sources, ten grades, five dated eras, target sets, both orientations and all partitions. A spot check cannot rule out small holder remnants, reflections or alignment errors elsewhere.
* One certificate supplies one example. Exact original and processed photo hashes, candidate resales and near-identical two-sided photographs are checked before grouping. No accepted ID, certificate, copy group or exact image hash is repeated. Regraded cards with changed certificates and photographs can evade this method. Design names, subject tokens and material hints are derived from text. Unknown values remain explicit.
* A total of 99,031 rows entered quarantine. This includes repeat listings and rows without enough evidence to verify them. The two largest groups are 33,349 unreadable or absent reverse codes and 17,890 inconsistent face sizes. That screen selects against some older holders. The quarantine file gives one principal reason per row and retains source links.
* Only 20,501 fronts and 8,842 backs produced valid centering measurements. Use the validity masks and nullable measurements in `cv_features_v6.jsonl`. The numeric 23-field compatibility vector has neutral placeholders for unknown values. Border, wear, surface and material features are fallible measurements. They are unsuitable as independent labels.

## Training guidance

Use only the six images and intentionally selected image-derived features as predictors. Keep label evidence, listing text, provenance, raw paths, IDs and sampling metadata outside the network. Some raw image paths encode grades. Join features by ID. Read the already-cropped views without running a second slab crop.

Keep a baseline using the existing sampler. The alternate v6 weights account for grade, era, source and design frequency. A training-sized epoch has at most twelve draws per card and 32 per known design. The included `epoch_000.jsonl` has 44,114 draws from 31,380 distinct training IDs. The effective sample size of the weights is about 17,931, so compare against the baseline at the same update count. The trainer does not automatically select the new schedule. Use the zero-based `train_index` values against the unchanged training manifest in place of its default sampler. Generate other epochs with the command below, writing outside the frozen package.

```sh
python3 scripts/v6/v6_sample.py "$D/train.jsonl" --epoch 1 > epoch_001.jsonl
```

The optional `same_card_pairs_train.jsonl` is compatible with the multiview pair loader. There are 8,239 one-grade comparisons and 2,123 two-grade comparisons. Both members are training-only copies of a matching inferred design and subject, with similar artwork on both faces. Cross-source directions are balanced. Keep pairing as a separate experiment.

## Scanner coverage

| Target set | Accepted auction cards | Training | Test | Scanner pilot |
|---|---:|---:|---:|---:|
| 1971 Topps baseball | 365 | 289 | 23 | 50 at 300 dpi |
| 1975 Topps Mini | 64 | 55 | 3 | 50 at 300 dpi |
| 1981 Fleer | 13 | 11 | 1 | 50 at 600 dpi |

These are inferred set matches. The small test counts cannot support dependable set-specific accuracy estimates. Scanner data is isolated in the local `logs/dataset_build_v6/scanner_v6` directory. Each selected physical card has one front/back pair. The other resolution and an independent grade are still missing for every copy. Keep the catalog model estimates out of the reference sheet. Preserve the frozen captures and enter future evidence in a working copy of the sheet.

## Verification and rebuild

From a checkout, set `D` to the installed package. The validator checks the ledgers, exact split union, certificate and hash uniqueness, sampling schedule, pair membership, feature masks, historical subset and every checksum. The release index covers all other packaged files.

```sh
python3 scripts/v6/v6_validate.py "$D"
python3 -m pytest -q tests/test_v6_dataset.py
```

For a rebuild, start with an empty staging root, the frozen four source manifests and source photos, original Collector Crypt downloads, historical manifests, review files, barcode evidence, English OCR data and digit templates. Private input hashes are in `provenance.json`. The private build directory retains the historical inputs and versioned helper snapshots under `history` and `reproduction`. Use the original photo snapshot for repeatability. Online availability can change. Do not reuse old work shards after a source, code or configuration change.

The following reference sequence uses a single data root containing all original archives. The distributed build used the same stages on two Sparks and the Mac. Use the pinned helpers on the Python path. The image pass used Python 3.12.3, NumPy 1.26.4, Pillow 10.2, OpenCV 4.10.0.84, zxing-cpp 3.2.2 and tesserocr 2.13.0. Feature extraction and assembly used NumPy 2.5.4, Pillow 13.0 and OpenCV 5.1. The v6 label templates can also be built with `v6_grade.build_templates()` after the REA inventory. The code reads cached originals for Collector Crypt. The optional fetch script can recover available photos from the catalog when rebuilding elsewhere.

```sh
# S points to the v6 scripts, H to the private history, P to pinned helper modules.
# Run in the data root with build/v6/audit, build/v6/digits.npy,
# build/v6/scripts/eng.traineddata and build/v6/cc_originals populated.
export PYTHONPATH="$P:$S"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
W=build/v6
for stage in v6_sources v6_verify v6_geometry v6_render
do
    python3 "$S/$stage.py" rea hs fc cc
done
python3 "$S/v6_black_border.py" rea
python3 "$S/v6_black_border.py" fc
# Use the pinned feature environment for the next four steps.
python3 "$S/v6_features.py" "$W"
python3 "$S/v6_measure.py" "$W"
python3 "$S/v6_remeasure.py" "$W"
python3 "$S/v6_perimeter.py" "$W"
python3 "$S/v6_refine.py" --work "$W"
# Use the original rendering environment for native re-extraction.
python3 "$S/v6_refine.py" --process archive
python3 "$S/v6_refine.py" --process fc
# Return to the feature environment for the final pass.
python3 "$S/v6_refine_features.py" "$W"
python3 "$S/v6_release.py" "$W" "$H" "$OUT"
python3 "$S/v6_validate.py" "$OUT" --metadata-only
# Add the release-specific data card, provenance and visual inspection records before sealing.
python3 "$S/v6_validate.py" "$OUT" --link-from "$W/rendered" --refined "$W/refined" --seal
```

The last step uses hard links within one filesystem. After sealing, never modify a linked file in place. The image-generation steps replace files atomically. Each new release should use a fresh build directory.
