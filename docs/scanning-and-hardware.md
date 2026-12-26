# Scanning, Calibration & Hardware Drivers

[← Project README](../README.md) · [Documentation Index](README.md)

CardAtlas works with handheld photos, folders of existing scans (such as Epson FastFoto exports), flatbed multi-card sheets, and direct duplex feeder scanning over USB or Wi-Fi via SANE.

## Contents

- [Duplex Feeder Scanning & Card Extraction](#duplex-feeder-scanning--card-extraction)
- [Scanner Calibration](#scanner-calibration)
  - [Running the A/B Calibration Procedure](#running-the-ab-calibration-procedure)
  - [Interpreting Calibration Results](#interpreting-calibration-results)
- [Experimental FF-680W Card Driver](#experimental-ff-680w-card-driver)
  - [Inspecting Hardware Settings Without Feeding](#inspecting-hardware-settings-without-feeding)
  - [Comparing Overscan & Feed Speed Passes](#comparing-overscan--feed-speed-passes)
  - [Building the Private Driver on macOS](#building-the-private-driver-on-macos)

---

## Duplex Feeder Scanning & Card Extraction

Direct USB/Wi-Fi scanning uses SANE (`brew install sane-backends` on macOS, or `sane-backends` on Linux). You do not need `scanimage` if you only import photos or scan folders.

```bash
# Scan directly from a duplex feeder (e.g. Epson FastFoto FF-680W)
card-grading-scan --library ./my_cards --batch box01

# Import a folder saved by Epson FastFoto or other scanner software
card-grading-scan --library ./my_cards --batch box01 --from_folder ./fastfoto_output

# Split multi-card flatbed scans or overhead photos into individual upright cards
card-grading-split-scan --help
```

### Key Scanning Behaviors

- **Orientation & feeding:** Load cards **sideways (long edge first)** with feeder guides snug against the stack. Face-up vs. face-down does not matter—CardAtlas distinguishes fronts from backs automatically per card using image texture and color.
- **Resolution & scan area:**
  - Default: **300 dpi** over a centred `110 × 100 mm` window (~0.5 s/card on an Epson FF-680W).
  - High-detail: `--resolution 600` (~2 s/card) enables finer corner wear measurements and is required (≥ 500 dpi) for a scan ceiling of PSA 10.
  - Tall or sleeved cards: pass `--full_area` (or enable **Full scan area** in the UI).
- **Extraction, borders & sizes:**
  - Each page is straightened and cropped with a calibrated surround margin (~0.35 mm of light feeder backing where present) so dark-bordered issues (like 1971 Topps) retain clean physical edges.
  - Sleeve-aware fallback isolation handles penny-sleeved cards when bright glare fuses sleeve and border.
  - Standard (`2.5 × 3.5"`) and vintage mini (`2.25 × 3.125"`, e.g. 1975 Topps Mini) dimensions are detected automatically and saved in `card_size`.
- **Leading edge & second look:** Before cropping, CardAtlas checks whether either face touches the very start of the incoming page. If clipped, the pair is flagged so grading excludes the inferred leading edge on both faces—a wider crop cannot recover pixels the scanner never delivered. Use [Closer look](grading-and-pricing.md#closer-look) and feed the **opposite long edge first** to capture the missing end.
- **Originals & jam recovery:**
  - The first time an image is rotated, the untouched scan is archived in `<library>/originals/`.
  - If a jam or disk error interrupts a load, or the app is closed during it, the pages captured so far and their metadata (DPI, flip/duplex settings) stay in `<library>/failed_scans/` and can be retried from **Add cards** without re-feeding.
- **Safe concurrency:** Catalogue writes use file and thread locking (`cards.csv.lock`) and atomic replacement so scanning, background analysis, and browser edits run safely together.
- **Wi-Fi discovery:** Set `CARD_GRADING_SCANNER_IP` (comma-separated for multiple devices) if your network blocks mDNS/broadcast discovery.

---

## Scanner Calibration

Use calibration to measure how cleanly your feeder captures leading/trailing backing and all four corners across 300 dpi, 600 dpi, normal window, and full area—without touching your library or changing stack defaults.

**Launching calibration:**
- **Finder shortcut (macOS):** Double-click [`scripts/Calibrate Scanner.command`](../scripts/Calibrate%20Scanner.command) after completing [Setup](../README.md#setup). Leave Terminal open while running; press `Control-C` to stop. Tests save under `~/Pictures/Card Grading Tests/calibration/`.
- **Web app:** Open **Add cards → Scanner → Scanner calibration**. Tests save under `<library>/calibration/`.

Calibration never imports cards or triggers identification, pricing, or AI grading. Each pass gets its own folder containing untouched incoming TIFFs, saved JPEGs, edge strips, and a JSON report. Interrupted passes remain on disk and are excluded from comparisons.

### Running the A/B Calibration Procedure

1. Choose one inexpensive card with a distinctive photo and load **only that card** sideways into the feeder. Pick one long edge as **A** and note which face is up. Select your scanner and press **Scan one test card**.
2. For pass **B**, rotate the card **180° on the table** (keeping the same face up) so the opposite long edge enters first, and scan again. CardAtlas compares the printed image against pass A to catch a missed rotation.
3. Repeat **A** and **B** at **600 dpi**. These four passes compare 300 vs. 600 dpi at the standard `110 × 100 mm` area.
4. If coverage is poor, repeat at **Full scan area** (note: a full-area duplex pass at 600 dpi can exceed 200 MB).
5. The panel automatically resumes your last test card. Use **New test card** to switch cards, or select any completed pass to inspect or repeat it (the latest pass per setting/direction counts; older passes stay accessible under **Saved pass**).

### Interpreting Calibration Results

- **Magnified edge strips:** Leading-edge margin is the 5th percentile of backing depth across the leading edge (in mm). It measures visible backing—a `0` means no visible backing, not how much card stock was clipped.
- **Incoming backing (mm):** Reports all four edges in feed orientation (trailing excludes post-card white padding; a dash means insufficient evidence). Compare against the saved crop before changing settings.
- **Incoming edge shading:** On a light, plain front border with sufficient leading backing, compares A vs. B (180° turn, same face up) to check whether a dark band stays fixed to the scanner page edge or moves with the card. Records fitted edge midpoint and perpendicular shift (large shifts weaken a fixed-scanner-position explanation). Does not alter coverage ranking.
- **Leading-edge status labels:**
  - **At page start:** Incoming page already touches the card; widening the app's crop margin cannot recover missing pixels.
  - **Tight crop:** Incoming page had backing, but too little survived extraction.
  - **Clear:** Describes that single edge; verify corner counts as well.
- **Corner coverage & ranking:** A leading-edge warning on either face causes normal grading rules to exclude the inferred leading edge on both faces. One duplex pass has 8 possible corners (16 across A + B). Comparing two settings requires usable A and B passes for each, clear leading edges, and at least one measurable corner on all four pages. CardAtlas ranks by the least-complete page first, then total corner coverage, and reports ties. Test multiple card designs before changing production stack settings.
- **Timing notes:** The direct SANE client records driver capabilities and host-side elapsed transfer times per page; these cannot measure the exact instant the physical feeder sensor triggered.

---

## Experimental FF-680W Card Driver

CardAtlas includes an optional private SANE `epsonds` driver module under [`drivers/ff680w/`](../drivers/ff680w/) for inspecting FF-680W hardware capabilities and running single-card overscan/feed-speed experiments during calibration.

> [!NOTE]
> This driver runs **only** for individual calibration passes. Regular stack scanning, system scanner drivers, firmware, and NAS deployments are completely unchanged. Keep only **one card** in the feeder and switch back to **Standard driver** for normal tests.

### Inspecting Hardware Settings Without Feeding

1. With the private driver built and the feeder **empty**, connect the FF-680W over Wi-Fi or USB and click **Refresh**.
2. Select the scanner and click **Check scanner** (available even when **Standard driver** is selected).
3. The tool queries device capabilities and read-only front/back start positions, origin, and supported ranges without feeding or modifying settings. If the scanner declines the maintenance query, available capabilities are still shown.
4. Positions are signed device codes (`0` is a real reading; `—` means unavailable). Overscan dimensions reported are nominal—always verify actual capture with test passes.
5. Results save to `<library>/calibration/hardware/` as JSON. **Download readings** bundles the latest check plus the earliest complete baseline for the same scanner (matched across USB and Wi-Fi by a hash of the serial number).

### Comparing Overscan & Feed Speed Passes

Under **Calibration driver**, select **FF-680W card driver · experimental** and use one inexpensive, distinctive card for all 300 dpi passes:

1. **Card native (A, then 180° B):** Baseline using scanner-reported page dimensions; preserves native scanner JPEGs where available with no blank-row padding.
2. **Card overscan (A, then 180° B):** Requests optional feeder overscan within the `110 × 100 mm` window (stops before feeding if the scanner does not advertise support). Verify actual extra margin using the incoming edge strips and **Scan details and timing**.
3. **Feed speed (optional):** If **Feed speed for test passes** appears, baseline with **Device default**, then repeat A/B at an advertised speed. Results stay separated by speed, resolution, and overscan mode. Repeat at 600 dpi if needed.

### Building the Private Driver on macOS

Install Xcode Command Line Tools plus Homebrew packages `pkgconf`, `jpeg-turbo`, `libusb`, and `sane-backends`, then run from the repository root:

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_calibration.py
```

- [`drivers/ff680w/build.py`](../drivers/ff680w/build.py) downloads and SHA-256 verifies the SANE 1.4.0 source tarball, applies [`epsonds-card.patch`](../drivers/ff680w/epsonds-card.patch) and [`card-inspect.h`](../drivers/ff680w/card-inspect.h) to the GPL-2.0-only `epsonds` backend, and compiles only the local binary `src/card_grading/_epsonds_card_v1.so`.
- Rebuild after modifying files in `drivers/ff680w/`. You can remove `_epsonds_card_v1.so` whenever the app is closed.
- Unit tests run against synthetic images and a loopback simulator—they do not exercise physical feeder hardware.
