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

- Start with standard paper cards **vertical, short edge first**, at **300 dpi**. Set the guides so they just touch the stack. Keep the same face up across passes. CardAtlas estimates which side is the front from the images.
- The centered `110 × 100 mm` window accommodates both orientations. Use `--resolution 600` for finer wear detail and `--full_area` for tall or sleeved cards. Higher resolution increases detail per millimeter but does not guarantee more room around the card.
- CardAtlas straightens each feeder page and keeps up to **0.5 mm** of the actual backing at each edge, about 6 pixels at 300 dpi or 12 pixels at 600 dpi. It checks the tilted tips and excludes white filler at the end of Epson pages. Standard and vintage mini sizes are recorded in `card_size`. A separate extraction step handles bright reflections on sleeves.
- A narrow corner can reach the first row even when the middle of the edge is clear. When either face reaches that row, corner checks exclude the leading edge of both faces. The saved JPEG records the feed edge so it follows rotations. Older scans still use an estimate.
- For a [second look](grading-and-pricing.md#closer-look), turn the stack **180° flat on the table**. Keep the same face up and feed the other short edge first, or the other long edge if the first pass was sideways. Check that the faces match before combining scans.
- A **possible miscut** is a separate review. A narrow band of extra print outside a paper gap on both faces can flag a copy when the trailing edge and its backing are visible. Inspect the physical cut. In the web card view, choose **Mark as miscut** or **Clear flag**. You can also use **Edit → Physical cut**. Identification and the saved images remain available. Standard grade estimates and guide prices pause while the flag is set. Your own grade, price and category are preserved. A scan cannot authenticate a factory cut or establish a premium.
- **Originals & jam recovery:**
  - The first time an image is rotated, the untouched scan is archived in `<library>/originals/`.
  - If a jam or disk error interrupts a load, captured pages and metadata (DPI, flip/duplex settings) are saved in `<library>/failed_scans/` and can be retried from **Add cards** without re-feeding.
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

1. Select an Epson device and **New 10-card stack** or **New test card**. Load exactly the selected number of separate, inexpensive cards. For a stack, choose distinctive, same-size cards with varied years, sports and borders. Keep track of the order and confirm each card feeds separately. The page limit cannot prevent a mechanical double feed.
2. Select **Vertical · Short edge first**, **Original face** and the standard 300 dpi setting. Pick a physical edge **A**. Press **Scan 10 cards** or **Scan one test card** once. Each press starts one pass.
3. For **B**, rotate the stack 180° flat, keeping the same face up. Run the opposite edge first. Reordered pairs can be matched by artwork. Check the last front and back as well as the count. A ten-pair count alone cannot rule out two cards feeding together.
4. Compare **Horizontal · Long edge first**, 600 dpi or an optional full-area pass using the same cards. Keep A and B consistent for each feed axis. Select **Opposite face** if deliberately flipping the stack over. A full-area stack at 600 dpi can exceed 2 GB.
5. Reopen a session or choose **Saved pass** to inspect individual positions. Each completed pass keeps its own report. Partial captures stay on disk. Repeat with a fresh session if the stack changes.

### Interpreting Calibration Results

- **Incoming page** and **Saved crop** show the tighter end of the leading edge. The four-edge table reports the tightest continuous half millimeter of backing in feed coordinates, ignoring isolated specks. The report also retains the fifth percentile for older comparisons. A dash means unknown. Zero means no visible backing at that location. It cannot tell how much stock was lost.
- **At page start** means the incoming scan already reaches the card. **Narrow margin** indicates less than 0.5 mm of raw clearance on an edge. **Tight crop** signals too little saved backing despite adequate raw clearance. **Clear** requires all four edges to have enough backing both before and after extraction.
- **Corner coverage** counts eight distinct physical corners per duplex card across A and B. A corner visible in both counts once. The report lists incomplete cards. A possible miscut gets a review prompt independently of the feed measurements.
- **Setting comparisons** use the latest usable result for each matching setting, feed axis, face and edge. A newer failed pass disqualifies its slot. A complete A/B pair can rank when every side is clear and at least one corner is measurable on each side. Rankings prioritize the least complete page, then the total count. A stack that changed faces can show combined coverage separately when all twenty sides match and confirm the turn.
- **Edge shading** compares visible bands on a sufficiently clear, plain front border. After a half turn, a band can stay fixed to the scanner page or move with the card. The measurement includes the fitted midpoint and perpendicular shift. These checks do not affect coverage ranking.
- **Timing** records elapsed time on the host. The scanner’s physical trigger time is unknown.

---

## Experimental FF-680W Card Driver

CardAtlas includes an optional private SANE `epsonds` driver module under [`drivers/ff680w/`](../drivers/ff680w/) for inspecting FF-680W hardware capabilities and comparing overscan and feed speeds on one or ten cards during calibration.

> [!NOTE]
> The private driver runs only during calibration. It leaves regular scanning, system drivers and firmware unchanged. Load the exact count selected in the session. Overscan is a request, so check the incoming margins even if the scanner advertises support.

### Inspecting Hardware Settings Without Feeding

1. With the private driver built and the feeder **empty**, connect the FF-680W over Wi-Fi or USB and click **Refresh**.
2. Select the scanner and click **Check scanner** (available even when **Standard driver** is selected).
3. The tool queries device capabilities and read-only front/back start positions, origin, and supported ranges without feeding or modifying settings. If the scanner declines the maintenance query, available capabilities are still shown.
4. Positions are signed device codes. A zero is a real reading and a dash means unavailable. The scanner's nominal overscan dimensions can differ from the backing visible in a scan.
5. Results save to `<library>/calibration/hardware/` as JSON. **Download readings** bundles the latest check plus the earliest complete baseline for the same scanner (matched across USB and Wi-Fi by a hash of the serial number).

### Testing the leading edge in one pass

After updating the driver, run **Check scanner** with an empty feeder. Earlier checks did not record the new options. Select **New test card**, **Vertical · Short edge first**, and **FF-680W card driver · experimental**. Choose a 300 dpi setting and **Select A**. Load one inexpensive card and press **Scan one test card** once. Edge B is optional.

| Setting | What the scanner is asked to do |
| --- | --- |
| Card native | Capture the baseline with the scanner's actual page lengths and no blank-row padding. |
| Card overscan | Request ordinary feeder overscan. |
| Extra border | Request extra backing for CardAtlas to crop. Automatic cropping and skew correction on the Epson stay off. |
| Overscan + paper end | Request ordinary overscan with paper end detection. Check the trailing edge as well as the leading edge. |

The two additional settings appear when the selected scanner advertises the necessary options. Each overscan pass checks the scanner's active mode and `110 × 100 mm` window before feeding. If the scanner cannot confirm both, the pass stops. You can still select **Card native** explicitly. Saved passes remain available for review if a setting later becomes unavailable.

**Saved pass** shows the smallest leading gap and the page where it occurred. A confirmed scan window can still produce a zero gap. Look for at least **0.5 mm of real backing** on all four incoming edges of both faces, then check the saved crops and corners. **Scan details and timing** includes the confirmed pixel origin when available. Older passes show that overscan was requested without a saved confirmation.

For a controlled comparison, use the same card, face, edge and resolution across settings. Keep **Device default** speed unless testing a reported speed. The options also work at 600 dpi or with a fixed ten-card stack. Use the A/B procedure above to compare full corner coverage.

### Building the Private Driver on macOS

Install Xcode Command Line Tools plus Homebrew packages `pkgconf`, `jpeg-turbo`, `libusb`, and `sane-backends`, then run from the repository root:

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_calibration.py
```

- [`drivers/ff680w/build.py`](../drivers/ff680w/build.py) downloads and SHA-256 verifies the SANE 1.4.0 source tarball, applies the [private driver patch and headers](../drivers/ff680w/README.md) to the GPL-2.0-only `epsonds` backend, and compiles only the local binary `src/card_grading/_epsonds_card_v1.so`.
- Rebuild after modifying files in `drivers/ff680w/`. You can remove `_epsonds_card_v1.so` whenever the app is closed.
- Unit tests run against synthetic images and a loopback simulator—they do not exercise physical feeder hardware.
