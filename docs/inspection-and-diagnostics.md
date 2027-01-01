# Boundary, Defect & Consistency Workbench

[← Project README](../README.md) · [Documentation Index](README.md)

CardAtlas includes an interactive read-only computer-vision inspection suite inside the web app (**Cards → Inspect → Outline → Inspect defects**) along with reproducible offline CLI studies for auditing measurement precision, edge recovery, print-frame alignment, severity rules, black-border wear, creases, surface texture, cross-load scanner shading, consistency, and physical calibration.

> [!NOTE]
> All inspection overlays, "what-if" previews, and offline reports described on this page are **diagnostic and read-only**—they never mutate saved scans, catalogue grades, AI scores, or training labels unless you explicitly trigger **Re-measure** or export a separate review file.

## Quick Map: Interactive UI vs. Offline Audit CLIs

Most collectors only need the **Web App UI** columns below. The **Offline CLI** modules are read-only batch studies for power users and researchers auditing measurement rules across frozen scan samples.

| Goal | Web App UI (`Cards → Inspect → Outline`) | Offline CLI Module (`PYTHONPATH=src .venv/bin/python -m ...`) |
| --- | --- | --- |
| Physical edges, feed-edge ties, solid frames | **Outline** (`B`) | — |
| Manual corner placement & tilt straightening | **Boundary workbench** | — |
| Corner wear, rounding/ding/chip/shadow overlays | **Inspect defects** | — |
| Corner fit stability & borderline rescan list | **Corner wear by location** | `card_grading.precision_review` |
| Unseen edge recovery & rescan ranking | **Edge recovery** | `card_grading.recovery_review` |
| Missing print-frame centring | **Centring** / **Print frame** layer | `card_grading.frame_review` |
| Binding limits, ±1 px check & blind physical pass | **What limits this grade?** | `card_grading.severity_review` (`prepare` / `score`) |
| Cross-face / rescan corroboration & duplex hints | **Defect evidence** / **Compare faces** | `card_grading.duplex_index` |
| Colored & black-border chipping / wear scale | **Ink & surface** | `card_grading.black_border_review` |
| Creases, scratches & surface texture spots | **Creases & scratches** / **Surface texture** | `card_grading.line_review`, `card_grading.texture_review` |
| Cross-load scanner rim shading profile | **Profile** / **Profile preview** | `card_grading.scanner_profile` |
| Image-perturbation stability & self-calibration | — | `card_grading.consistency`, `card_grading.grade_calibration` |

> [!TIP]
> **Input format for `--sample scan-pairs.csv`:** Offline review CLIs take a frozen CSV of verified duplex pairs outside any reserved evaluation splits. `scanner_profile` and hash-checked studies expect columns `card_id,year,brand,number,dpi,front_sha256,back_sha256` (while `duplex_index` and `--exclude` lists require a `card_id` column). Always pass a fresh, empty `--out` directory and keep generated HTML reports private because they embed original scan crops.

## Contents

- [Inspecting Physical Edges (`Outline`)](#inspecting-physical-edges-outline)
- [Corner Workbench & Straightening Scans](#corner-workbench--straightening-scans)
  - [Images Sent to the AI Grader](#images-sent-to-the-ai-grader)
- [Inspecting Defects (`Inspect defects`)](#inspecting-defects-inspect-defects)
- [Corner Measurement Sensitivity (`precision_review`)](#corner-measurement-sensitivity-precision_review)
- [Edge Recovery & Rescan Ranking (`recovery_review`)](#edge-recovery--rescan-ranking-recovery_review)
- [Missing Print Frame Check (`frame_review`)](#missing-print-frame-check-frame_review)
- [Explaining a Scan Ceiling & Severity (`severity_review`)](#explaining-a-scan-ceiling--severity-severity_review)
- [Defect Evidence & Front/Back Comparison (`duplex_index`)](#defect-evidence--frontback-comparison-duplex_index)
- [Colored & Black Borders (`black_border_review`)](#colored--black-borders-black_border_review)
- [Creases, Scratches & Surface Texture (`line_review` & `texture_review`)](#creases-scratches--surface-texture-line_review--texture_review)
- [Cross-Load Scanner Shading Profiles (`scanner_profile`)](#cross-load-scanner-shading-profiles-scanner_profile)
- [Checking Grading Consistency (`consistency`)](#checking-grading-consistency-consistency)
- [Checking Confidence Against Cards in Hand (`grade_calibration`)](#checking-confidence-against-cards-in-hand-grade_calibration)

---

## Inspecting Physical Edges (`Outline`)

Open a card and choose **Outline** to see the detected edges beside the grade. Select **Inspect → Outline** for the legend, clipping notes and workbench. Press `B` to toggle the outline or `F` to flip faces.

The four corner tiles show the open image. If the saved coverage differs, **This scan** and **Saved result** appear together. Use **Compare rescans** to inspect the same tip across feeds. Changing the comparison region reuses the measurements for each scan.

- **Green lines** trace physical edges with sufficient scanner backing (gaps mark missing or inconsistent evidence). **Green circles** mark fitted corner intersections with estimated wear in millimetres. **Amber diamonds** sit on the image frame where a corner could not be measured—select one to see why, or toggle **Hide guides** to inspect raw pixels.
- **Solid digital frames:** If an export wrapped the scan in a solid border, CardAtlas locates the original image inside it before selecting the feed edge or measuring (rectangular frames strip without resampling; rotated frames require four matching seams). Ambiguous cases keep the original pixels.
- **Rotation fill & dark ink:** Black fill left by a prior rotation cannot establish a visible corner—real captured backing is required. On warm paper backs, dark printed ink may count as stock inside a fitted corner without shifting the edge.
- **Narrow white borders** can put both the scanner shadow and the printed frame in the usual color sample. CardAtlas checks the paper immediately inside each independently fitted edge. A clipped feed edge stays excluded.
- **Opposite-edge rescans** can reveal corners that entered the feeder first. Rotate the same card 180° on the table without flipping it. When CardAtlas aligns linked scans, each scan’s feed edge turns with the artwork. Two passes in the same direction show the same corners. If the combined evidence changes the scan limit, review the pending measurement before applying it.
- **Feed-edge ties:** When multiple edges tie, **Outline** and **Edge evidence** list the candidates and which edge was excluded. Rotating a scan can alter the choice; inspect the physical card or rescan with backing on all four edges.
- **Color transition check:** On standard or Mini scans with saturated borders, an extra check tests narrow ink-tinted backing strips along previously unmeasured corners with evidence on both sides. *Support* and *Local support* describe edge-fit agreement—neither predicts a grade.
- After reviewing guides, use **Details → Re-measure condition** on the card to refresh its saved catalogue measurements (excluding a dubious corner can raise the upper ceiling).

---

## Corner Workbench & Straightening Scans

Choose **Inspect → Outline → Boundary workbench** on either face.

1. Toggle **Edges** (physical outline) or **Print frame** (estimated picture frame when all four borders are measurable). **Surface contrast** adjusts display only; **Original** hides overlays and rotation.
2. Select a corner to zoom and drag the gold crosshair to the true intersection of the straight edges (`←/→/↑/↓` nudge by 1 source pixel; `Shift + Arrow` by 5). Use **Use detected**, **Not visible**, or **Clear**.
3. **Save review** stores marks in original pixel coordinates under `<library>/boundary-reviews/` keyed by card ID, side, and image SHA-256 (a replacement image never inherits an old review). The drawer shows pixel deltas vs. current detections without changing scans, grades, or models.
4. **Auto** previews suggested tilt correction (or enter −10° to +10°, or mark two adjacent corners and choose **From marks**). **Download straightened PNG** exports the rotated image on an expanded canvas with no guides or contrast filters.

On import, card-sized images with 0.18°–8° tilt are rigidly rotated at native scale when all four edges agree and at least 3 px of backing fit in the source. The same four-edge check levels stored faces during measurement and maps guides back to source pixels.

### Images Sent to the AI Grader

Before sending a card to the AI grader (`grader.py`), the client runs a four-edge tilt check and trims supported neutral scanner backing within the outer 5% of the short dimension (keeping uncertain edges) prior to resizing and JPEG encoding. Original scan files on disk stay untouched.

---

## Inspecting Defects (`Inspect defects`)

Choose **Inspect → Outline → Inspect defects**. This view requests the extra defect evidence with `?side=front&defects=1`.

- Select a corner or edge to zoom (**Fit** resets zoom; **Original** hides overlays; **Contour** traces the first 2 mm of each adjacent edge; **Review & straighten** jumps to manual placement).
- **Overlay colors:**
  - **Pink:** Estimated wear diagonal at the corner.
  - **Red / Purple:** Corner and edge pixels counted as marks.
  - **Excluded:** Pixels outside the stock mask in the corner sample.
  - **Amber (possible scanner shadow):** On plain light front borders at ≥ 300 dpi, compares the outer 0.21 mm against the same edge 2.5–10 mm from the tip (both halves must show a similar dark band fading into clean paper). Matching pixels still count in the saved grade.
- **What-if previews:** **If removed** replays one finding with everything else fixed; the separate shadow preview discounts amber pixels across all measured front corners simultaneously. **Limited by** lists all binding measurements across both faces (including the one-corner wear allowance).

| Possible finding | Rule-based evidence shown for review |
| --- | --- |
| **Rounding** | Both sides of the tip fit a curved profile better than a straight cut. |
| **Ding** | Localized inward notch returning to the edge on both sides (scans cannot measure compression depth). |
| **Fraying** | Multiple distinct projections beyond a fitted edge at ≥ 500 dpi (confirm loose fibers in hand). |
| **Chipping** | Connected light, warm patch on remaining stock near an inked edge. |
| **Discoloration** | Connected patch extending into the paper beyond the rim. |
| **Scanner shadow** | Matches the repeated dark rim shading pattern described above. |
| **Missing evidence** | Corner was excluded or unmeasurable; select it for the exact reason. |

A corner may show multiple findings; ambiguous marks stay unclassified. Suspected causes never add penalties or automatically discount measured marks.

---

## Corner Measurement Sensitivity (`precision_review`)

Expand **Corner wear by location** inside **Inspect defects** (front of a checked pair) to see how much each corner's setback and the overall ceiling vary under alternate edge fits:

| Status | Meaning |
| --- | --- |
| **Stable on measured tips** | All measured tips passed checks and alternate fits produced the same ceiling. |
| **Borderline ceiling** | Alternate fits cross a grade boundary—inspect indicated corners in hand (or rescan at 600 dpi if below 500 dpi). |
| **Limited edge evidence** | One or more tips lack reliable alternate fits, or removing the last firm limit leaves too little evidence. |
| **No scan ceiling** | Baseline ceiling is missing (individual readings may still appear). |

**Method:** Divides each adjacent edge (1.5–12 mm from the corner) into six sections, runs two complementary alternating fits plus six leave-one-section-out fits (requiring ≥ 55% backing, ≥ 10 samples, within residual tolerance; both alternating fits and ≥ 6 total fits must pass), and remeasures five rays across up to 64 intersections with subpixel crossing interpolation.

**Offline study** (private output; keep crops local; repeat `--exclude` for reserved pull lists):

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.precision_review \
  --library my_cards --sample scan-pairs.csv --exclude logs/severity/pull-list.csv \
  --out logs/corner-precision --workers 4
```

Produces `review.html` plus `rescan.html` / `rescan.csv` (ranking borderline lower-resolution copies widest-span first). Perturbations test unchanged repeat, extra backing, ±5% contrast, ±0.6° rotation, 0.2 mm trim/side, 90% resize, and (for ≥ 600 dpi) half resolution, separating full **Ceiling** drift from isolated **Wear only** drift.

---

## Edge Recovery & Rescan Ranking (`recovery_review`)

Expand **Edge recovery** inside **Inspect defects** (front of a checked pair). Dashed yellow segments mark recovered edge sections and rings mark projected intersections (which can lie outside the scan):

- Samples up to 4 mm inward from each side (normally 2.5–16 mm from the end, or 7–21 mm when an end is missing), interpolates local backing color, tests white stock / colored ink / sustained black ink separately, rejects flat digital frames, and checks agreement between alternating 1 mm sections.
- **Position only** means corner wear remains unknown; **Provisional** setback requires verified backing and stock at the tip, stable intersections, and a location away from all possible feed edges.

**Offline study** (use an empty output directory; keep `review.html` private):

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.recovery_review \
  --library my_cards --sample scan-pairs.csv --exclude logs/severity/pull-list.csv \
  --out logs/edge-recovery --workers 4
```

Outputs `review.html` (use **Provisional only**), `rescan.csv`, `cards.csv`, `edges.csv`, `corners.csv`, and `summary.json` (including a 7 mm end-masking control). The rescan shortlist uses a hypothetical 0.26 mm sensitivity probe (just past grade 7) to test whether an unseen tip could move the ceiling—it never assigns that wear to a card. Missing print frames and already-fine borderline scans go to **Check in hand**.

---

## Missing Print Frame Check (`frame_review`)

When standard centring is missing on a card, the **Centring** overlay (and the **Print frame** layer in **Inspect defects**) draws dashed strokes fitted through artwork gaps where all four sides agree on frame angle and size:

- **Print frame only:** Visible margin widths without ratios (when design offsets are unknown or repeatability fails).
- **Provisional centring:** Adjusted ratios accounting for design offsets (for example, 1975 Topps two-color portraits expect 66% of combined end margins at the header). Identifies any margin estimated from design proportions.
- **Check orientation:** Flags disagreement between header assignment and the color transition beside the picture.
- **Repeatability gate:** Re-runs at ±5% contrast, 90% size, and 180° turn—every side must stay within 0.6% of the shorter image dimension, and provisional ratios within 3 percentage points.

**Offline study:**

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.frame_review \
  --library my_cards --sample scan-pairs.csv --exclude logs/severity/pull-list.csv \
  --out logs/print-frame --workers 4
```

Outputs `review.html` (with **Ceiling previews**), `cards.csv`, and `missed.csv`.

---

## Explaining a Scan Ceiling & Severity (`severity_review`)

Expand **What limits this grade?** inside **Inspect defects**:

- **Try:** Shows the smallest combinations of locations whose hypothetical removal permits a higher ceiling (reusing all centring/condition rules including the one-step single-worn-tip allowance per face). Opposite tips group only with independent duplex reflection, ≥ 2 consistent matches, and compatible shapes.
- **Sensitive to one pixel of wear:** Perturbs each measured setback by ±1 px at scan DPI to test threshold sensitivity (not scanner error).
- **Surface checks:** Groups each trace with nearby flecks and spots reaching within 0.35 mm, keeping repeated patterns and print rings separate from damage candidates, with optional hypothetical caps.

**Offline blind physical pass & scoring:**

```bash
# Prepare study (refuses populated --out; use --exclude to skip prior pull lists)
PYTHONPATH=src .venv/bin/python -m card_grading.severity_review prepare \
  --library my_cards --sample scan-pairs.csv --out logs/severity --workers 4

# Score exported in-hand decisions from in-hand.html
PYTHONPATH=src .venv/bin/python -m card_grading.severity_review score \
  --study logs/severity/frozen.json --reviews ~/Downloads/severity-grades.json
```

`in-hand.html` and `pull-list.csv` run a blind physical review (up to 4 ungraded cards per category ordered by front SHA-256) while keeping answers out of `review.html` counts until scored.

---

## Defect Evidence & Front/Back Comparison (`duplex_index`)

### Defect Evidence

Inside **Inspect defects**, select any corner to inspect **Defect evidence** (assessed per individual finding):

| Support | Interpretation |
| --- | --- |
| **Corroborated** | Directly matched opposite face or an aligned linked rescan supports the observation. |
| **Suggestive** | Visible pattern with no independent confirmation. |
| **Mixed** | Comparable readings disagree—check alignment, print, clipping, and the physical card. |
| **Limited** | Weak measurement, near resolution limit, or indistinct marks. |

- Only direct orientation evidence corroborates across faces (load hints and manual previews add no support).
- **Without shading here**, **Without possible shadows**, and **If removed** run isolated/combined what-if previews without changing saved grades.
- Linked rescans check central artwork alignment across quarter turns and physical scale, skipping repeated decoded pixels, unreadable scans, and separate copies.

### Comparing Front & Back of a Corner

Select a corner and choose **Compare faces** to view 4.8 mm mirrored crops side by side (including sideways backs; **Guides** show fitted intersections; **Return to scan** exits). Orientation is suggested from matching edge variations away from tips (≥ 2 edges) or supported feed edges—never from corner wear alone.

To build an optional provisional orientation hint file (`<library>/duplex-orientations.json`) for loads where ≥ 5 independent checked pairs (same batch, timestamp, and DPI) agree:

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.duplex_index \
  --library my_cards --sample selected-cards.csv
```

Rebuild after correcting cards in a load, or delete `duplex-orientations.json` to disable load hints.

---

## Colored & Black Borders (`black_border_review`)

On colored or dark fronts at ≥ 300 dpi inside **Inspect defects**, open **Ink & surface** (read-only):

- Toggle **Pale patches** vs. original purple grading samples, or **Original** to hide overlays. Requires ≥ 40% usable edge coverage (skipping cut edges, tips, unstable sections, and narrow frames). Reports patch **length**, **depth** from stock crossing, and **densest 5 mm**.
- **Surface** highlights up to 8 fine streaks/spots per front with gold boxes and compares against up to 3 directly linked confirmed **copy** references (never assuming damage from a single difference).
- **Black border scale** (requires ≥ 65% coverage, usable contrast, ≥ 10 mm black border; provisional thresholds):
  - **Fine texture** · **Minor** · **Moderate** · **Severe** (deep length ≥ 3.5 mm and ≥ 7% of strip, or one broad patch ≥ 3.5 mm at 0.33 mm depth / ≥ 1.5 mm at 0.50 mm depth) · **Unclear**.
- **Check line** draws up to one orange crease guide per edge tracking a narrow bright line ≥ 3.25 mm inward from a measured patch. Repeats detection at ±5% brightness to flag sensitivity.

**Offline study** (empty `--out`; keep private):

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.black_border_review \
  --library my_cards --sample scan-pairs.csv --out black-border-study
```

---

## Creases, Scratches & Surface Texture (`line_review` & `texture_review`)

### Creases & Scratches (`line_review`)

In **Inspect defects**, open **Creases & scratches → Inspect lines** (cyan brackets, up to 8 narrow highlights ≥ 300 dpi) to view aligned grayscale crops of the front, reflected back, and any separate copy:

- Projects front lines onto the back via duplex orientation; a possible match requires ≥ 56% **Along line** coverage, ≥ 18 percentage points over **Nearby** parallel paper, and support across all three sections. Load hints, single shared tips, brightness-sensitive traces, and faint two-sided finds stay tentative.

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.line_review \
  --library my_cards --sample scan-pairs.csv --out line-study --workers 4
```

Produces `review.html` (with **All lines**, **Hide result**, and separate **Scan only** / **Physical card checked** exports), `cards.csv`, `findings.csv`, `review-first.csv`, `scanner-tracks.csv` (repeated feed-axis streaks across ≥ 3 distinct designs within 0.2 mm), and `synthetic-controls.csv` (15 mm diagonal injection tests).

### Surface Texture & Possible Indentations (`texture_review`)

In **Inspect defects**, open **Surface texture → Inspect spots** (green circles, up to 6 spots/front, ~6.1 mm color crops) to inspect quiet print regions for **Light and shadow**, **Rough texture**, **Pale ink patch**, **Local color shift**, and **Ring pattern**—plus pale flecks 0.4–1.0 mm alongside detected crease/scratch lines.

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.texture_review \
  --library my_cards --sample scan-pairs.csv --out surface-study --workers 4
```

Produces `review-first.html`, `review.html` (with **Stable differences** filter requiring recurrence within 0.6 mm across −5% brightness, +5% brightness, and 90° rotation), and `software-controls.csv`.

---

## Cross-Load Scanner Shading Profiles (`scanner_profile`)

In **Inspect defects**, toggle **Profile** (green pixels) to highlight the subset of amber shadow pixels matching a cross-load shading band, and use **Profile preview** to test discounting only those pixels across the front.

Build and optionally install `<library>/scanner-bands.json` from an approved sample outside reserved grading splits (`card_id,year,brand,number,dpi,front_sha256,back_sha256`):

```bash
PYTHONPATH=src .venv/bin/python -m card_grading.scanner_profile \
  --library my_cards --sample scan-pairs.csv --out logs/scanner-profile --workers 4 --replay --install
```

- Omit `--install` to keep the library untouched; delete `scanner-bands.json` to disable.
- Requires ≥ 20 measurable distinct designs (band on ≥ 60%) and ≥ 3 loads (≥ 5 designs each, band on ≥ 50%), matching median width within 1 px and RGB darkening within 24 levels/channel while leaving out designs shared with the target load. Preserves corner tips and any corner with low confidence or explicit defect findings.

---

## Checking Grading Consistency (`consistency`)

Test how much scan ceilings and AI predictions drift under image-only perturbations without modifying the library:

```bash
review=logs/physical-calibration-2026-12-13
PYTHONPATH=src .venv/bin/python -m card_grading.consistency \
  --library my_cards --out logs/consistency-first --workers 4 \
  --set "1971 TOPPS" --set "1975 TOPPS MINI" --set "1981 FLEER" \
  --exclude "$review/pull-list.csv" --exclude "$review/excluded.csv" \
  --per-set 4 --check
```

- Pass `--ai-per-set 4` to also run the configured AI grader. Omit `--per-set` to test all eligible pairs.
- Perturbations: unchanged repeat, extra backing (same canvas as rotation, plus fixed-edge control), ±0.6° rotation, ±5% brightness/contrast, JPEG Q80, 0.2 mm trim/side, and half resolution/DPI.
- Open `report.html` offline; keep the entire output directory (`comparisons.csv`, `summary.json`, hashes).
- **Regression replay** against an exact baseline (add `--replay-ai` for AI samples):
  ```bash
  PYTHONPATH=src .venv/bin/python -m card_grading.consistency \
    --library my_cards --baseline logs/consistency-first --out logs/consistency-next --check
  ```
  `--check` exits with status `1` if an unchanged repeat moves, net coverage drops, total absolute movement increases, or ≥ 2-grade jumps increase.

---

## Checking Confidence Against Cards in Hand (`grade_calibration`)

Run one self-review per set and DPI, excluding the reserved scanner sample and any prior reviews:

```bash
# 1. Prepare blind review bundle (keep frozen.json for scoring)
PYTHONPATH=src .venv/bin/python -m card_grading.grade_calibration prepare \
  --library my_cards --batch box01 --year 1981 --brand FLEER --dpi 600 \
  --exclude logs/dataset_build_v6/scanner_v6/reference_grades.csv \
  --seed fleer-next --per-level 6 --limit 100 --out logs/fleer-next
```

1. Open `review.html` offline and use **Print pull list** to locate exact copies by scan order and number (answers stay hidden in the UI, though embedded in source—intended for self-review).
2. Inspect both faces in hand, enter whole grades 1–10 (or skip uncertain/unmatched/previously exposed copies), and use **Save backup** / **Restore** if switching browsers.
3. Select **Lock & compare** to download your decisions and reveal metrics, or reproduce scores offline:

```bash
# 2. Score exported decisions
PYTHONPATH=src .venv/bin/python -m card_grading.grade_calibration score \
  logs/fleer-next/frozen.json /path/to/physical-grades-export.json
```

Reports exact match, ±1 agreement with 95% Wilson intervals, mean model ±1 probability, ≥ 2-grade misses, MAE, signed error (AI − owner), and predictions above the scan ceiling per confidence group.
