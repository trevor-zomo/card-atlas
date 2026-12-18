# PSA grading dataset audit · v5

[← Project README](../README.md) · [Documentation Index](README.md) · [Dataset v6](dataset_v6.md)

**TL;DR:** Keep v5 as a baseline. On 92 test cards with exposed labels, hiding the grade region cut the ensemble’s exact matches from 83 to 26. Fix the cropper, group repeat sales before splitting, and measure performance on independently graded cards scanned with the collection’s equipment.

## What the audit covers

On December 12, 2026, I audited the six-view `all_sports_psa_v5` release used by both v5 vision models. The objective here is to estimate a card’s whole-number PSA grade from images of the card. The current evaluation measures performance on auction and slab photography. Raw scanner accuracy is still unknown.

| Check | Result |
|---|---|
| Release | 83,153 records. Training 70,671, validation 6,241, test 6,241. Each record occurs in exactly one split and matches the master manifest. |
| Sources | Fanatics Collect 38,890, REA 36,567, Huggins & Scott 4,457, Collector Crypt 3,239. Baseball represents 47,856 rows. Another 5,600 have only the generic Sports tag. |
| Images | All 498,918 referenced JPEGs decoded on Spark 1. Each SHA-256 matched Spark 2. All 332,612 corner files are 320 × 320. I checked the front, back and four corner paths against ID and grade. |
| Labels | All 83,153 grades, titles and supplied certificates match the corresponding source manifest records. The title parser found a single matching PSA grade on 83,113 rows. It could not confirm 40 titles. Source agreement alone cannot verify the photographed label. |
| Features | All 83,153 records have 23 finite values and matching ID, sport, grade and source. Stored centering confidence reached the extractor’s 0.5 threshold for 17.1% of fronts, 15.6% of backs and 10.6% of both sides together. |
| Ranking | All 12,535 unique ordered pairs reference training IDs, with matching grades, deltas and sources. The 10,837 distinct cards used in those pairs are already in the training set. |
| Predictions | Both models’ validation and test IDs, grades, sports and sources match the split manifests. Replaying the saved v5 fusion coefficients and probabilities reproduces the reported test MAE of 0.7266. |

The two Sparks hold matching copies of all six release JSONL files. Their raw archives differ. I used Spark 2 for the four source manifests and original slab images. The original build selected 83,153 of the 144,067 candidates left after its certificate deduplication. The current raw snapshot contains 154,174 rows before filtering, including 6,850 Fanatics half grades. Collection continued after the build began. Older dataset generations, the separate front-only Clean Sweep archive (25,762), the 11,500-image baseball set and the v4 explanation examples were inventoried separately. They do not add independent observations to the v5 counts.

## Where the evaluation can mislead

### Printed labels and incomplete cards

A barcode scan of **both saved faces of every row** found certificate-like numeric codes on 2,157 records (2.59%). There were 1,820 in training, 166 in validation and 171 in test. I counted 1,426 affected fronts and 1,469 backs, with overlap. Fourteen other QR results were kept separate. A numeric barcode is a screening signal. Some backs expose only a certificate and some printed grades lack a readable barcode.

Reviewing the images showed cropped-off card edges, exposed grade panels, multiple slabs in one image, residual auction watermarks, and small cards surrounded by enough holder material for the four corner crops to miss the real corners. The [cropper](../scripts/build_v2_multisource_dataset.py) compares the amount of red on the two ends and assumes the back label is on the opposite end from the front. Both assumptions fail on real scans.

I tested both possible crop positions on 10,090 landscape records with source photos. On 6,307 I could locate a barcode on one end of each face. The labels were at the **same end on 512**, including 506 from REA. For each readable face I compared the saved crop with both candidate windows at 48 × 36 pixels. I flagged a likely wrong window when it matched the saved crop within 3 grayscale levels on average and the barcode-guided alternative differed by more than 5 additional levels.

This flagged **3,185 faces on 2,262 records**, including 352 records the saved barcode scan missed. Combining the two checks gives **2,509 records** to inspect for crop issues (2,116 training, 201 validation, 192 test). A grayscale JPEG trial of the alternate windows still showed readable numeric codes on 32 of those 3,185 views. Losing the code alone does not establish that all borders are visible or that no grade text remains.

### Does the model use the label?

I ran the frozen v5 checkpoints on the 92 landscape test examples with a matching certificate barcode on the right of the saved front, one reconciled certificate and no flagged lot title. Two left-sided examples were excluded to keep the intervention in the same position. The set spans all ten grades and includes 48 REA, 38 Fanatics and six Huggins & Scott rows. Selection was independent of the model’s errors. The original combined predictions reproduced the archived values within 0.000001 of a grade.

After the loader’s portrait rotation, I covered the rightmost 35% of the top 18% of the front and the corresponding corner view with the training mean. The control covered the same area on the left, where the description and barcode appear. A third experiment substituted the right-hand region and corner from another card using a fixed random shuffle with no self-matches (seed 19). The back, unaffected views and stored image features stayed fixed. Both networks used their usual test-time augmentation, temperature and fusion weights.

| Same 92 test cards | ConvNeXt exact | DINOv2 exact | Ensemble exact | Ensemble MAE |
|---|---:|---:|---:|---:|
| Original | 87/92 | 43/92 | 83/92 | 0.265 |
| Description side covered | 87/92 | 40/92 | 80/92 | 0.293 |
| Grade side covered | 26/92 | 36/92 | 26/92 | 0.951 |
| Grade region from another card | 14/92 | 30/92 | 16/92 | 1.865 |
| Front and corners rebuilt | 34/92 | 38/92 | 38/92 | 0.774 |

**All 80 swaps between different grades moved the ensemble estimate in the direction of the donor grade.** In 79 it ended closer to the donor grade, with an average directional change of 1.96 grades over all 80. In the largest change, a 1965 Topps Baltimore Orioles team card graded 9 fell from 8.80 to 4.48 after receiving the label region from a 1960 Topps Mickey Mantle graded 3. Hiding the grade region increased MAE by 0.66 relative to the control mask (95% paired bootstrap interval 0.54–0.78, 10,000 resamples of these rows). These results isolate dependence on the region, which contains other printed information as well as the grade. They cannot estimate how often the entire dataset exposes a grade.

For a separate repair trial I rebuilt the 92 fronts from the original slabs using the barcode-indicated window. I regenerated the four native corner views and image features, kept the original backs and ran the same checkpoints. Exact accuracy was **41.3%** and 83/92 estimates were within one grade. The backs of 44 still had geometry flags. A new front changes both label visibility and how much of the card is present. This test measures the effect of that input change on the existing model. The Orioles card scored 8.57 with its front rebuilt. The effect of retraining on corrected views remains unknown.

### Repeated copies and wrong labels

The release has no repeated ID or supplied normalized certificate. **41,025 records lack a supplied certificate**. I attempted to read both raw slab headers for the 79,914 records sourced from Fanatics, REA or Huggins & Scott. The 3,239 Collector Crypt records use their supplied identifiers. Leading zeroes were normalized. A record joined a certificate group only when all available nonempty values agreed. On 37,231 Fanatics fronts with one decoded number and a supplied certificate, 37,230 agreed. This cross-check does not establish the same read accuracy for the other archives.

- 80,790 records have one candidate certificate after reconciliation. 2,141 remain unknown and 222 have conflicting or multiple values. I excluded uncertain matches from the overlap counts.
- 1,210 candidate certificates repeat across 2,452 records. Of those groups, **348 cross splits**. There are 166 validation records matching training, 173 test records matching training and another 12 matching validation alone. These are likely repeat sales, including cards photographed under different lighting. They can survive exact-image deduplication.
- Twelve pairs have identical front and back file hashes. Two span training and test. Five other pairs have different grades for the same photographs. I inspected all 12 pairs’ original labels and identified five incorrect training associations. For example, one 1933 Goudey Babe Ruth #149 photo shows PSA 5 but was also supplied as PSA 8. One additional record repeats the same image on both sides.
- A shared certificate can also have genuinely different printed grades. I verified three photographs of one 1965 Topps Clemente #160 certificate showing an 8 and two 9s. Keep those together and investigate their history before choosing a label.

### Test sensitivity

Mean absolute error (MAE) is the average absolute difference between a continuous prediction and its recorded grade. Exact and within-one rates use the rounded prediction. These are subsets of the **same frozen model**. Differences reflect changes in the card mix and potential contamination. They cannot forecast the gain from retraining.

| Test selection | Cards | MAE ↓ | Exact | Within one |
|---|---:|---:|---:|---:|
| Full v5 test | 6,241 | 0.7266 | 48.98% | 87.97% |
| Numeric code in a saved face | 171 | 0.3816 | 77.19% | 96.49% |
| Exclude certificate matches to training or validation | 6,056 | 0.7326 | 48.61% | 87.75% |
| Screened for all review flags | 5,693 | 0.7502 | 47.32% | 87.21% |
| Screened and unfamiliar parsed design | 1,223 | 0.8140 | 45.13% | 85.36% |

The screened group requires one certificate candidate, no repeated certificate or face, and no review flag for crop geometry, detectable codes, ambiguous lots, wax products or identical sides. This conservative screen may exclude valid cards and miss others. The last row also requires a parsed design key absent from both training and validation. No example was removed because of its model error.

In the original test set, 3,833 rows share a parsed design key with training and another 50 share one with validation alone. 1,266 have a key absent from both and 1,092 have no parsed key. A repeated design can be helpful for learning condition differences. It answers a different question from grading an unfamiliar design. The parser sometimes merges unrelated cards, especially unnumbered issues. One 515-row T206 group includes Roy Ellam, Bill Cranston and Harry Bay. Treat the design comparison as approximate.

The earlier 512-card paired v4/v5 comparison contained 11 newly detected v5 certificate overlaps. After applying all v5 review flags, 481 of the same cards remain. Their paired MAE is **1.106 for v4 and 0.798 for v5**, a 27.8% reduction. This supports a real gain on that auction mix. It uses the earlier v4 eligibility checks and does not resolve every missing certificate in older releases. The v3 training manifest used by v4 shares 1,640 IDs with the full v5 test set, so that full split is unsuitable for direct comparison to v4.

## What to change in the training mix

### Separate condition from era and source

Grades 3 through 10 have 9,000 cards each, versus 7,356 PSA 2s and 3,797 PSA 1s. This hides a large difference within eras. Of 25,735 cards dated before 1950, only 375 are PSA 9–10 (1.46%). Of 7,110 dated 2010 or later, 3,909 are 9–10 (55.0%). A baseline using the median training grade for each year, source and sport, with a fallback of 6, reaches 1.458 MAE without pixels. That measures the opportunity to exploit these correlations.

| Recorded grade and year | Test cards | Mean signed error | MAE | Within one |
|---|---:|---:|---:|---:|
| PSA 1–5, before 1950 | 1,557 | +0.22 | 0.61 | 91.3% |
| PSA 1–5, 1950–69 | 927 | +0.37 | 0.76 | 87.2% |
| PSA 1–5, 1970–89 | 236 | +0.75 | 1.11 | 75.4% |
| PSA 1–5, 1990 onward | 137 | **+1.50** | 1.58 | 60.6% |
| PSA 9–10, before 1950 | 33 | **−0.87** | 0.90 | 78.8% |
| PSA 9–10, 1990 onward | 626 | −0.46 | 0.66 | 91.1% |

Positive signed error means overgrading. The low-grade bias for 1990 and newer cards persists at +1.51 on the 136 screened cases. Era, grade mix and source vary together, so the data do not identify a single cause. I checked original grade labels for the 23 available raw slab images among the 24 largest test errors. All 23 matched, including a PSA 2 predicted at 9.35. Preserve hard examples and investigate which defects are visible at training resolution. Large prediction errors alone are poor grounds for relabeling.

The v5 training pipeline sets DINOv2’s pair ratio to 0.25. In 4,203 Fanatics-versus-REA pairs, REA is the higher grade 3,400 times (80.9%). Source appearance can give away the ordering. A second identity pass disagreed on 27 pair keys, some due to variations in title wording. Other mistakes survive both parsers, including a Larry Doby paired with a Yogi Berra. Review inserts, parallels and unnumbered subjects. Start with verified same-source, same-design adjacent grades, then add cross-source pairs with balanced grade direction.

### Match the scanner workflow

I checked the live 1,245-row catalog. No owner grades were populated. Set membership below uses year, sport and title heuristics, excluding obvious other products such as Fleer Star Stickers and Topps Greatest Moments.

| Set | Catalog | v5 rows | Test | Distinct test numbers | Screened test |
|---|---:|---:|---:|---:|---:|
| 1971 Topps | 249 | 337 | 32 | 22 | 32 |
| 1975 Topps Mini | 650 | 120 | 11 | 8 | 8 |
| 1981 Fleer | 343 | 24 | 0 | 0 | 0 |

The three sets account for 1,242 of the 1,245 catalog rows. Only three of the 43 original matching test rows were PSA 9 and none were PSA 10. Across the whole v5 test set, the 289 rows with predicted PSA 10 probability of at least 90% averaged 95.7% predicted and 83.4% observed. Recalibrate high-grade probabilities on an independent validation set with a realistic grade mix before relying on them for submission decisions.

## How to use the review files

The private `card_groups.csv` maps all 83,153 rows to **81,907 candidate groups**. Records are linked transitively by one reconciled certificate or an identical front or back SHA-256. A group takes its alphabetically first row ID as its name. This adds two groups beyond the 348 certificate overlaps. **350 groups span splits, involving 713 records including 186 test rows.** Use these groups to keep possible repeat photographs together. A matching back alone can join two distinct copies. Review doubtful links and unresolved identities before assigning a new split. The group count is not an estimate of the true number of unique physical cards.

The private review queue contains **7,101 records** (5,998 training, 555 validation, 548 test). Flags overlap. Taking the highest-priority flag per row gives 14 records for label or side verification, 449 for single-card review, 2,232 for crop review, 699 for split review, 1,668 for repeat review and 2,039 for identity review. A flag often means missing information. Preserve the source files and record the review outcome. The five confirmed incorrect associations have a separate list.

The ranking review contains 1,856 pairs. It includes pairs involving a flagged card (1,564), disagreement on an issue key (27) or year (9), or normalized correlation below 0.30 between 24 × 24 front thumbnails (412). These tests overlap. A dark scan, rotation or a poorly aligned crop can produce a low correlation on a valid pair.

## Order of work for the next release

1. **Rebuild affected views from the originals.** Quarantine the five wrong associations, inspect mixed lots and recover matching sides. Locate the slab header separately on each face. Detect the four physical card edges and derive the loupes from those bounds. Reject uncertain geometry for review. Re-run barcode detection on the new faces, inspect stratified samples at full size and regenerate features. The feature extractor saw a different minimum front dimension from the saved JPEG in 1,592 cases. Align its crop hints with serving and keep failed centering estimates explicitly unknown.
2. **Freeze evaluation before sampling.** Group normalized certificates, shared image hashes and reviewed repeat photographs before assigning splits. Keep a benchmark for new copies of familiar designs and a second for genuinely unseen designs. Keep unparsed and ambiguous identities out of the latter until reviewed. Rebuild pairs after assignment. Track previously used examples across generations, including when initializing from an older grader. Reserve a separate calibration group for fusion and probability fitting. Compare models on the same untouched cards.
3. **Use existing inventory first.** I found 2,352 additional candidate records with distinct candidate certificates after input checks and exclusion of known v2, v3 and v5 IDs or certificates. I screened for whole grades, plausible titles, both image files and a minimum side of 320 pixels. For raw slabs I also required matching orientations and an aspect ratio of 0.53–0.66. Three unreadable candidate images outside v5 were excluded. The candidates include 301 likely 1971 Topps, 61 Minis, 14 Fleer, 1,800 modern PSA 1–5 and 176 pre-1950 PSA 9–10. Check images and verify that candidates do not repeat older photos. Of the 1,800 modern candidates, 1,793 are Fanatics and 1,385 are PSA 5. Adding all of them would strengthen the source imbalance. Seek modern PSA 1–3 and vintage high-grade examples from multiple sources. Sample within grade, era and source with a cap on repeated designs.
4. **Measure actual use.** Start with a pilot of about 50 distinct cards per main set. Pair raw 300/600 dpi scans with eventual independent grades on the same physical copies. Include ordinary-condition cards and the 8/9/10 boundaries where available. Repeat scans of the same copy stay together. Keep the existing catalog’s model estimates out of the target labels. Report per-set bias, exact accuracy, within-one accuracy and calibration with sample counts. A pilot this size is a diagnostic, especially for rare 10s.

### First controlled training comparison

Freeze a verified evaluation group up front. Train one backbone on recropped, grouped records using the existing sampling strategy. Repeat with the same initialization, update count and augmentation, changing only the grade-by-era-by-source sampler. Then test adding verified ranking pairs. Use validation for those decisions and keep the new test group sealed until the recipe is chosen. Compare errors on the same physical copies, report confidence intervals grouped by copy and check performance separately on low-grade modern cards and high-grade vintage cards. Keep the old auction benchmark for continuity. Track scanner performance separately as independently graded scans arrive.

## Reproducing the core checks

Run the following from a scripts checkout on the relevant machine. Set `D` to the v5 dataset directory and `A` to a private output directory outside the dataset. Run the checksum-only command on Spark 2, independently of the full scan on Spark 1. Collect the outputs in the same audit directory before reconciliation. The optional barcode dependency used for this audit was `zxing-cpp==3.2.2`. The raw source directories must be siblings of the release as laid out by the builder.

```sh
S="$PWD/scripts"
mkdir -p "$A"
# Spark 1
(cd "$D" && python3 "$S/audit_card_images.py") > "$A/images1.jsonl"
# Spark 2, with D and A set to its local paths
(cd "$D" && python3 "$S/audit_card_images.py" --checksum-only) > "$A/images2.jsonl"
for side in front back
do
    python3 "$S/audit_slab_barcodes.py" "$D/manifest.jsonl" --side "$side" > "$A/barcodes_$side.jsonl"
done
python3 "$S/audit_slab_barcodes.py" "$D/manifest.jsonl" --side crops > "$A/crops.jsonl"
python3 "$S/audit_slab_barcodes.py" "$D/manifest.jsonl" --side landscape > "$A/orientation.jsonl"
# After combining the two machines’ audit files
python3 "$S/audit_training_dataset.py" "$D" "$A" --landscape "$A/orientation.jsonl" > "$A/summary.json"
```

These commands reproduce the image, barcode, split, feature and ranking integrity checks. The intervention runs, source and catalog matching, manual review, candidate search and model metrics are separate diagnostics. The private `review.csv` assigns one priority per flagged row and retains every reason. The private `card_groups.csv` includes every row and its current split. The scripts leave the dataset intact. Keep the row lists, scans and certificate evidence private. The audited manifest SHA-256 is `13cebfca2ed14be1244a338a27483291f08e20de98f74250566332e4808a967f`.
