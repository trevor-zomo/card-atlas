# Scanning, Calibration & Hardware Drivers

[← Project README](../README.md) · [Documentation Index](README.md)

CardAtlas works with handheld photos, folders of existing scans (such as Epson FastFoto exports), flatbed multi-card sheets, and direct duplex feeder scanning over USB or Wi-Fi via SANE.

## Contents

- [Duplex Feeder Scanning & Card Extraction](#duplex-feeder-scanning--card-extraction)
- [Protected images](#protected-images)
- [Scanner Calibration](#scanner-calibration)
  - [Running the A/B Calibration Procedure](#running-the-ab-calibration-procedure)
  - [Interpreting Calibration Results](#interpreting-calibration-results)
- [Experimental FF-680W Card Driver](#experimental-ff-680w-card-driver)
  - [Inspecting Hardware Settings Without Feeding](#inspecting-hardware-settings-without-feeding)
  - [Testing one card](#testing-one-card)
  - [Comparing image detail and feeding](#comparing-image-detail-and-feeding)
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
- The centered `110 × 100 mm` window accommodates both orientations. Use `--resolution 600` for finer wear detail and `--full_area` for tall paper cards. Choose **Photos** or **Folder** for cards in sleeves or holders. Higher resolution increases detail per millimeter but does not guarantee more room around the card.
- CardAtlas straightens each feeder page and keeps up to **0.5 mm** of the actual backing at each edge, about 6 pixels at 300 dpi or 12 pixels at 600 dpi. It checks the tilted tips and excludes white filler at the end of Epson pages. Standard and vintage mini sizes are recorded in `card_size`.
- A narrow corner can reach the first row even when the middle of the edge is clear. When either face reaches that row, corner checks exclude the leading edge of both faces. The saved JPEG records the feed edge so it follows rotations. Older scans still use an estimate.
- For a [second look](grading-and-pricing.md#closer-look), turn the stack **180° flat on the table**. Keep the same face up and feed the other short edge first, or the other long edge if the first pass was sideways. Check that the faces match before combining scans.
- A **possible miscut** is a separate review. A narrow band of extra print outside a paper gap on both faces can flag a copy when the trailing edge and its backing are visible. Inspect the physical cut. In the web card view, choose **Mark as miscut** or **Clear flag**. You can also use **Edit → Physical cut**. Identification and the saved images remain available. Standard grade estimates and guide prices pause while the flag is set. Your own grade, price and category are preserved. A scan cannot authenticate a factory cut or establish a premium.
- **Originals & jam recovery:**
  - The first time an image is rotated, the untouched scan is archived in `<library>/originals/`.
  - If a jam or disk error interrupts a load, or the app is closed during it, the pages captured so far and their metadata (DPI, flip/duplex settings) stay in `<library>/failed_scans/` and can be retried from **Add cards** without re-feeding.
- **Safe concurrency:** Catalogue writes use file and thread locking (`cards.csv.lock`) and atomic replacement so scanning, background analysis, and browser edits run safely together.
- **Wi-Fi discovery:** Set `CARD_GRADING_SCANNER_IP` (comma-separated for multiple devices) if your network blocks mDNS/broadcast discovery.

---

## Protected images

Use [the protected import option](user-guide.md#cards-in-sleeves-or-holders) with photos or existing scan files. It requires no scanner or driver adjustment. The command-line equivalent applies to the whole folder.

```bash
card-grading-scan --library ./my_cards --batch box01 --from_folder ./protected_images --protected
```

- **Automatic detection** looks for a separate outer rim around a standard-size card on a light backing at a known scale. When one face qualifies, both faces of that card are protected. The other cards in a mixed folder are checked independently. A tight sleeve, an obscured border or an image without reliable scale can escape this check. Select the option explicitly when you know plastic is present.
- **Image storage** keeps the normal working JPEGs in `images/<box>/`. For a protected import, the library also keeps the supplied full pages in `originals/<box>/`. The originals may contain photo metadata and can be large. Include that directory in backups. The web preview shows the full page without camera metadata. A phone or photo picker may have already resized or converted the file before sending it.
- **Review** records `protection` as `detected` or `manual` for that capture. Both mean automatic grading is paused. A crop can be suitable for identification while the edges remain unsuitable for measurement. A protected calibration page is reported as unknown and contributes no corner or margin evidence.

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
- **At page start** means there is no confirmed gap at the first row. A shadow or a clipped tip can both cause this warning. **Narrow margin** indicates less than 0.5 mm of raw clearance on an edge. **Tight crop** signals too little saved backing despite adequate raw clearance. **Clear** requires all four edges to have enough backing both before and after extraction.
- **Duplex channels** groups pages by the scanner's first and second images. Artwork may swap channels when the stack is flipped. A and B label the two physical feed edges. Each channel reports the number of measured pages with zero clean gap at the start and end, and how many meet the margin target at both ends. This last count covers only the two feed edges.
- **Check saved edges** reopens older TIFFs locally. It checks for a smooth darkening and rebound across more than half of 21 sections near a gap of zero. A printed band can resemble a shadow. The reported distance locates the darkest part of the band. It cannot establish paper clearance, recover missing pixels or release excluded corners. Original reports and grades stay unchanged.
- **View as scanned** opens a lossless view at the original angle. The view includes up to 2 mm beyond the tilted card's bounding box, stopping at the available pixels before white filler. Use this to check the tips against **View crop**. A fitted rectangle can project beyond the page and show black triangles after straightening. The projected distance describes the fit and cannot measure missing stock.
- **Page skew** gives the difference in height between the two fitted leading corners. To allow 0.5 mm at the nearer tip of a straight edge, the midpoint needs 0.5 mm plus half this difference. That geometric target does not account for shadows or prove either tip is intact.
- **Corner coverage** counts eight distinct physical corners per duplex card across A and B. A corner visible in both counts once. The report lists incomplete cards. A possible miscut gets a review prompt independently of the feed measurements.
- **Setting comparisons** use the latest usable result for each matching setting, feed axis, face and edge. A newer failed pass disqualifies its slot. A complete A/B pair can rank when every side is clear and at least one corner is measurable on each side. Rankings prioritize the least complete page, then the total count. A stack that changed faces can show combined coverage separately when all twenty sides match and confirm the turn.
- **Edge shading** compares visible bands on a sufficiently clear, plain front border. After a half turn, a band can stay fixed to the scanner page or move with the card. The measurement includes the fitted midpoint and perpendicular shift. These checks do not affect coverage ranking.
- **Timing** records elapsed time on the host. The scanner’s physical trigger time is unknown.

---

## Experimental FF-680W Card Driver

CardAtlas includes an optional private SANE `epsonds` driver module under [`drivers/ff680w/`](../drivers/ff680w/) for inspecting FF-680W hardware capabilities and comparing overscan, image detail and feeder settings on one or ten cards during calibration.

> [!NOTE]
> The private driver runs only during calibration. It leaves regular scanning, system drivers and firmware unchanged. Load the exact count selected in the session. Overscan is a request, so check the incoming margins even if the scanner advertises support.

### Inspecting Hardware Settings Without Feeding

1. With the private driver built and the feeder **empty**, connect the FF-680W over Wi-Fi or USB and click **Refresh**.
2. Select the scanner and click **Check scanner** (available even when **Standard driver** is selected).
3. The tool queries transfer formats, JPEG quality range, double-feed sensitivities and other capabilities. It also reads front/back start positions, origin and supported ranges without feeding or modifying settings. If the scanner declines the maintenance query, the other capabilities are still shown.
4. Positions are signed device codes. A zero is a real reading and a dash means unavailable. The scanner's nominal overscan dimensions can differ from the backing visible in a scan.
5. Results save to `<library>/calibration/hardware/` as JSON. **Download readings** bundles the latest check plus the earliest complete baseline for the same scanner (matched across USB and Wi-Fi by a hash of the serial number).

### Testing one card

New calibration sessions start with **Vertical · Short edge first**. To refresh the displayed options after updating the driver, use **Check scanner** with the feeder empty. Choose **New test card** and **FF-680W card driver · experimental**. Choose 300 dpi **Card native** and **Select A**. Load one inexpensive card and press **Scan one test card** once. Edge B is optional.

| Setting | What the scanner is asked to do |
| --- | --- |
| Card native | Capture the baseline at the scanner's reported page length. White filler from the scanner is excluded from margin measurements. |
| Card overscan | Request ordinary feeder overscan. |
| Extra border | Request extra backing for CardAtlas to crop. Automatic cropping and skew correction on the Epson stay off. |
| Overscan + paper end | Request ordinary overscan with paper end detection. Check the trailing edge as well as the leading edge. |

The two additional settings appear when the selected scanner advertises the necessary options. Each overscan pass checks the scanner's active mode and `110 × 100 mm` window before feeding. If the scanner cannot confirm both, the pass stops. You can still select **Card native** explicitly. Saved passes remain available for review if a setting later becomes unavailable.

**Saved pass** shows the smallest leading gap and the page where it occurred. A confirmed scan window can still produce a zero gap. Look for at least **0.5 mm of real backing** on all four incoming edges of both faces, then check the saved crops and corners. **Scan details and timing** includes the confirmed pixel origin when available. Older passes show that overscan was requested without a saved confirmation.

When the 600 dpi window already starts at row zero, extra height only extends the trailing end. The [standalone FF-680W experiment and recovery instructions](../drivers/ff680w/README.md#standalone-600-dpi-start-position-experiment) describe a separate one-card test of the two device-wide start positions. The app cannot change those positions.

**Overscan + paper end** can return extra backing after the scanner's paper-end marker. The private driver keeps these rows when the full JPEG matches the confirmed window and the strip matches the feeder backing. This only helps the trailing edge. If a shadow reaches the first row, turn the card 180° flat on the table, keep the same face up and repeat with edge B at the same settings. Check the combined corner count. Each duplex pass can contribute the two trailing corners on each face.

### Comparing image detail and feeding

1. Start with the native transfer and **Device default** double-feed setting. Record the first and second channels' leading and trailing margins. Inspect the actual corners with **View as scanned**.
2. Keep the same card, face up, edge, resolution and feeder mode. Change only **Image transfer** to **Fine detail · JPEG 100**. This requests less compression. It cannot increase optical resolution or move the paper sensor. Compare small lettering and border texture at the same zoom, along with scan time. The scanner JPEG remains available separately from the deskewed crop.
3. Compare **Overscan + paper end** at the same quality if available. Inspect all four margins. A zero nominal overscan size provides no guarantee of extra rows. Repeat at 600 dpi only if the additional detail is useful and both ends remain visible.
4. For a separate test with loose paper cards, try **Low** double-feed sensitivity if offered. The scanner can stop on thick or layered material. Check the actual front/back pairs even if the sensor reports no warning. A jam or double feed stops the pass and preserves completed pages. There is no automatic retry.

Either optional control requires the scanner to confirm the feeder settings, window, color, resolution on both axes, transfer format and applicable JPEG quality before feeding. The report also checks the JPEG quantization tables against quality 90 and 100 references. An unrecognized table is inconclusive. A detail pass without a quality 100 table match stays available for review and is excluded from rankings. A and B must have identical capture options to form a comparison.

### Building the Private Driver on macOS

Install Xcode Command Line Tools plus Homebrew packages `pkgconf`, `jpeg-turbo`, `libusb`, and `sane-backends`, then run from the repository root:

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_calibration.py
```

- [`drivers/ff680w/build.py`](../drivers/ff680w/build.py) downloads and SHA-256 verifies the SANE 1.4.0 source tarball, applies the [private driver patch and headers](../drivers/ff680w/README.md) to the GPL-2.0-only `epsonds` backend, and compiles only the local binary `src/card_grading/_epsonds_card_v1.so`.
- Rebuild after modifying files in `drivers/ff680w/`. You can remove `_epsonds_card_v1.so` whenever the app is closed.
- Unit tests run against synthetic images and a loopback simulator—they do not exercise physical feeder hardware.
