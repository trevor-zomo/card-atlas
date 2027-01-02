# Scanning, Calibration & Hardware Drivers

[← Project README](../README.md) · [Documentation Index](README.md)

Use **Photos** or **Folder** for a non-feeding workflow. CardAtlas can also split existing flatbed sheets and, on supported hosts, operate a supervised duplex feeder over USB or Wi-Fi.

## Before any feeder pass

- Keep **all plastic** out of the rollers, including penny sleeves, top loaders, rigid holders, magnetic holders, slabs and any other protection. Use [protected images](#protected-images) for these cards. Photograph valuable, graded, fragile or unfamiliar stock.
- Only inexpensive, loose, flat, undamaged cards of plain, uncoated paper are candidates. Exclude glossy or coated stock, uneven or embossed surfaces, torn, curled, bent or wrinkled cards, sticky material, labels and any other unsuitable media. Check [Epson’s document exclusions](https://files.support.epson.com/docid/cpd5/cpd55191.pdf#page=50). If unsure, use photos or existing files.
- Epson lists [paper business cards up to 210 g/m², loaded horizontally](https://files.support.epson.com/docid/cpd5/cpd55191.pdf#page=49). This gives no general approval for sports cards. Epson specifies [one thick paper document at a time](https://files.support.epson.com/docid/cpd5/cpd55191.pdf#page=60). Keep thick sports cards out of the CardAtlas feeder workflow. No batch count overrides that media limit. A sports card’s dimensions alone cannot establish that it is safe to feed.
- No pass is authorized by this guide, a prior test or a prepared rescan. Each pass needs a present operator to check the material, confirm the exact load is ready and supervise it throughout. Stop immediately for bending, resistance, jams, double feeding, an unexpected count, a missing card or new damage. Keep the cards in order and [reconcile the load](user-guide.md#recover-a-stopped-or-uncertain-pass). Never repeat a physical scan to recover a failed request.

## Contents

- [Before any feeder pass](#before-any-feeder-pass)
- [Duplex Feeder Scanning & Card Extraction](#duplex-feeder-scanning--card-extraction)
  - [Choose the right mode](#choose-the-right-mode)
  - [Originals and recovery](#originals-and-recovery)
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

Direct scanning requires SANE on the library host (`brew install sane-backends` on macOS or `sane-backends` on Linux). Existing images need no scanner software. These examples use saved files only and write to a separate example library.

```bash
card-grading-scan --library ./example_library --batch box01 --from_folder ./fastfoto_output
card-grading-split-scan --help
```

For a folder of fronts only, add `--single_sided`. Keep paired files, original numbering and receipts intact. The folder command cannot change what the scanner captured. For example, `--resolution 600` controls a live scan and cannot establish a saved image’s scale.

### Choose the right mode

After you find scanners, the web and Apple apps default to **FF-680W pilot** when the driver is available and the selected scanner or all preferred scanners report that model. Choose the exact connection and review each load. A saved profile choice takes precedence. Choose **Standard** to return to the adjustable settings.

| Mode | Behavior |
| --- | --- |
| **Standard** | Standard starts at 300 dpi duplex in a centered 110 × 100 mm window. Review the actual settings, including any saved resolution, **Fronts only**, **Full scan area** and **Flip**. An ordinary load can run until the feeder is empty. A prepared, targeted rescan requests one duplex pair. |
| **[FF-680W pilot](controlled-intake.md)** | Choose the exact Epson device and the count of eligible cards in this pass (1, 3, 4, 5 or 10). Every pilot second look takes one card. The fixed profile requests 600 dpi duplex, JPEG 100 and **Overscan + paper end**. It keeps device defaults for speed and double-feed detection. A page limit cannot prevent two cards moving together. |
| **[Scanner calibration](#scanner-calibration)** | The web app compares test passes of 1 or 10 eligible cards outside the catalogue. Calibration never substitutes for a pilot import. |

In **Add cards**, check the destination library, box, scanner, mode, count and orientation. **Find scanner** on the web and **Find scanners** on Apple contact hardware. Only use discovery when authorized. Verify the material and its permitted orientation against the scanner instructions. If uncertain, use photos. Check the summary before confirming. The web app uses a load checkbox and **Confirm and scan**. Apple uses **I confirm, scan once**. If a review expires or the selection changes, check everything again. If the pilot is unavailable or the server is out of date, stop and use saved images until the setup is verified. Standard mode has different limits and evidence checks.

The public `card-grading-scan` command without `--from_folder` requests a Standard feeder pass. It requires `--confirm-loose` for that one inspected load. This flag is the operator’s confirmation and can start transport without another prompt. Never put it in a shortcut, script or retry loop. The public command cannot request the pilot. `--device` selects a SANE endpoint, `--resolution` sets dpi, and `--scan_area WIDTH HEIGHT` in millimetres and `--full_area` are mutually exclusive. Avoid `--driver_crop` when measuring raw margins. The only accepted extra option is `--scanimage_option=--depth=8`.

### Key Scanning Behaviors

- The scanner returns two channels for a duplex card. CardAtlas estimates the front from the images. Compare both faces of every pair with the physical copy, even when the page count matches. **Flip** changes orientation and cannot fix a mismatched back.
- Check **0.5 mm of real scanner backing** on each adjacent edge of each tip, about 6 pixels at 300 dpi or 12 at 600 dpi. A visible tip can still lack adequate backing. Straightening aims to keep up to that much surround in the crop. White filler, repeated rows, black rotation triangles, padding and interpolation cannot supply evidence. Treat an unseen tip as unknown. Standard and vintage mini sizes can be recorded in `card_size`.
- A skewed corner may reach the first row even when the middle of the edge is clear. A clipped or shadowed leading tip can exclude the feed edge on both faces. The saved feed marker follows image rotation. Older images can require an estimate. Use the incoming pages to distinguish a printed frame from the paper edge.
- In **Boundary workbench**, a checked duplex may show which face triggered a shared feed warning and how much backing remains on the other face. Compare its original with its crop. Both excluded tips stay unmeasured even if that face shows backing.
- Check **Tools → Rescan Center** and [inspect the saved pair](user-guide.md#check-a-duplex-batch) first. If a separately authorized [second look](grading-and-pricing.md#closer-look) is necessary, use only the exact eligible copy. Keep the same face up and rotate the card 180° flat so the opposite edge leads. Confirm the physical copy before linking. A repeated view of one site cannot fill an unseen tip. Review the combined measurement separately from the individual passes.
- A **possible miscut** is a separate review. A narrow band of extra print outside a paper gap on both faces can flag a copy when the trailing edge and its backing are visible. Inspect the physical cut. In the web card view, choose **Mark as miscut** or **Clear flag**. You can also use **Edit → Physical cut**. Identification and the saved images remain available. Standard grade estimates and guide prices pause while the flag is set. Your own grade, price and category are preserved. A scan cannot authenticate a factory cut or establish a premium.

### Originals and recovery

- Completed feeder acquisitions keep the incoming pages, available receipts and a checksum manifest in `<library>/originals/loads/<load_id>/`. A pilot retains matching Epson JPEGs and TIFFs for the same pages. Count the JPEG and TIFF for a page as one face. The standard path may supply only TIFFs. A TIFF or a working JPEG alone cannot prove that the private profile was applied.
- Working crops are under `images/<box>/`. Ordinary folder imports can retain source files in `originals/<box>/`, which also stores pre-rotation images. Preserve the entire library, including `cards.db`, `.scan_requests/`, `originals/` and `failed_scans/`. A CSV export alone omits original files and recovery history.
- When a pass stops, check the physical cards, job, latest import and **Add cards → Saved scans**. The library can retain partially written pages, receipts and unassigned fragments in `failed_scans/`. A complete saved load can be eligible for file-only retry. An interrupted pilot may offer a position review. Reconciled recovery packages live under `originals/recoveries/`. Follow the [stopped-pass checklist](user-guide.md#recover-a-stopped-or-uncertain-pass). Never rename a fragment or pair across a gap.
- Catalogue writes use locks and staged publication. Check for already-added cards before any recovery action, including after a disconnect. See [backup and recovery](user-guide.md#activity-history-conflicts--recovery).
- If multicast discovery is unavailable, the library host accepts `CARD_GRADING_SCANNER_IP` (comma-separated for multiple devices). Changing the host configuration is separate from authorizing a pass.

---

## Protected images

Use [the protected import option](user-guide.md#cards-in-sleeves-or-holders) with photos or saved images. Photograph the holder in place without feeding it. The command-line equivalent requires `--from_folder` and applies to the entire import. Keep protected and loose images in separate groups.

```bash
card-grading-scan --library ./example_library --batch protected01 --from_folder ./protected_images --protected
```

- **Automatic detection** looks for a separate outer rim around a standard-size card on a light backing at a known scale. When one face qualifies, both faces of that card are protected. The other cards in a mixed folder are checked independently. A tight sleeve, an obscured border or an image without reliable scale can escape this check. Select the option explicitly when you know plastic is present.
- **Image storage** keeps working JPEGs in `images/<box>/`. Protected photos and ordinary protected folder imports keep supplied originals under `originals/<box>/`. Numbered scanner transfers use the load archive. Back up both. A picker can resize or convert files before upload, and originals can contain private photo metadata. The web preview omits camera metadata.
- **Review** records `protection` as `detected` or `manual` for that capture. Both mean automatic grading is paused. A crop can be suitable for identification while the edges remain unsuitable for measurement. A protected calibration page is reported as unknown and contributes no corner or margin evidence.

---

## Scanner Calibration

Use calibration to compare existing leading and trailing margins, both duplex channels and saved crops. Test reports are separate from catalogue imports. A good calibration result on one card cannot establish production reliability or authorize a new feed.

- On macOS, [Calibrate Scanner.command](../scripts/Calibrate%20Scanner.command) opens a separate local web session after [Setup](../README.md#setup). Leave Terminal open for that session. Its calibration files are under `~/Pictures/Card Grading Tests/calibration/`.
- For [offline identification on a Mac](grading-and-pricing.md#offline-identification-on-a-mac), build the reader and put a local checklist and price guide in the test library. Run `touch "$HOME/Pictures/Card Grading Tests/.mac-reader-only"` once to keep the Finder launcher in **Mac reader only** mode. It stops at startup if the reader is missing. Remove the empty file to restore the usual launch options. This choice leaves other libraries unchanged.
- In an existing web library, open **Add cards → Scanner calibration**. The reports are under `<library>/calibration/`. Review a saved session without selecting any live discovery, inspection or scan action.
- For a new FF-680W test, the app prefers **600 dpi · Overscan + paper end** when the saved hardware check supports it. Otherwise it uses **600 dpi · Card overscan** when available. Saved comparisons keep their existing settings and pass order.

Completed passes can include incoming TIFFs, scanner JPEGs, crops, edge strips and a JSON report. Calibration itself adds no cards and runs no identification, pricing or AI grading. Check interrupted folders separately. Missing data cannot qualify a pass for comparison.

### Running the A/B Calibration Procedure

1. Inspect **Saved pass** first. For a new, separately approved test, choose **New test card**. **New 10-card stack** is reserved for an independently authorized ten-card calibration with suitable paper and a known order. Apply the [media limits](#before-any-feeder-pass) to every position.
2. Match the scanner, resolution, direction and face to the intended comparison. For **Vertical · Short edge first**, record which short edge will lead as **A** in your notes. Leave **Original face** selected. Never mark the card. Review the exact count and settings before confirming this pass once. Count the cards and verify every pair before considering a second pass.
3. Only for a separately authorized B comparison, use the same copies, same face up, turned 180° flat so the other edge leads. Review and confirm B independently. Artwork can help match reordered images but cannot establish which physical copy was captured. If the cards change, comparisons need a new session.
4. Compare settings using the same direction, face and copies. **Horizontal · Long edge first** changes the feed axis. **Opposite face** records a deliberate face change. A 600 dpi full-area ten-card pass can exceed 2 GB. No additional run is required to inspect the saved results.

### Interpreting Calibration Results

- **Incoming page** and **Saved crop** show the tighter end of the leading edge. The four-edge table reports the tightest continuous half millimeter of backing in feed coordinates, ignoring isolated specks. The report also retains the fifth percentile for older comparisons. A dash means unknown. Zero means no visible backing at that location. It cannot tell how much stock was lost.
- **At page start** means there is no confirmed gap at the first row. A shadow or a clipped tip can both cause this warning. **Narrow margin** indicates less than 0.5 mm of raw clearance on an edge. **Tight crop** signals too little saved backing despite adequate raw clearance. **Clear** requires all four edges to have enough backing both before and after extraction.
- **Duplex channels** groups pages by the scanner's first and second images. Artwork may swap channels when the stack is flipped. A and B label the two physical feed edges. Each channel reports the number of measured pages with zero clean gap at the start and end, and how many meet the margin target at both ends. This last count covers only the two feed edges.
- **Check saved edges** reopens older TIFFs locally. It checks for a smooth darkening and rebound across more than half of 21 sections near a gap of zero. A printed band can resemble a shadow. The reported distance locates the darkest part of the band. It cannot establish paper clearance, recover missing pixels or release excluded corners. Original reports and grades stay unchanged.
- **View as scanned** opens a lossless view at the original angle. The view includes up to 2 mm beyond the tilted card's bounding box, stopping at the available pixels before white filler. Use this to check the tips against **View crop**. A fitted rectangle can project beyond the page and show black triangles after straightening. The projected distance describes the fit and cannot measure missing stock.
- **Page skew** gives the difference in height between the two fitted leading corners. To allow 0.5 mm at the nearer tip of a straight edge, the midpoint needs 0.5 mm plus half this difference. That geometric target does not account for shadows or prove either tip is intact.
- **Corner coverage** counts up to eight face-specific sites per card, four front and four back. A site seen in A and B counts once. Report a complete A/B result separately from a complete single pass. Check the margins in addition to this count. A possible miscut gets a separate review.
- **Setting comparisons** use the latest usable result for each matching setting, feed axis, face and edge. A newer failed pass disqualifies its slot. A complete A/B pair can rank when every side is clear and at least one corner is measurable on each side. Rankings prioritize the least complete page, then the total count. A stack that changed faces can show combined coverage separately when all twenty sides match and confirm the turn.
- **Edge shading** compares visible bands on a sufficiently clear, plain front border. After a half turn, a band can stay fixed to the scanner page or move with the card. The measurement includes the fitted midpoint and perpendicular shift. These checks do not affect coverage ranking.
- **Timing** records elapsed time on the host. The scanner’s physical trigger time is unknown.

---

## Experimental FF-680W Card Driver

CardAtlas includes an optional private SANE `epsonds` module under [drivers/ff680w](../drivers/ff680w/). The current normal module supports the dedicated [600 dpi pilot](controlled-intake.md), experimental calibration settings and hardware inspection. Standard scanning uses the regular SANE path.

The pilot needs a current server, a selected compatible Epson, the rebuilt normal module with verified duplex headers and a working strict JPEG decoder. If any check fails, keep the scanner idle, inspect the reported job and saved pages, and correct the setup separately. Do not fall back to a different profile or an older client.

### Inspecting Hardware Settings Without Feeding

Review saved hardware readings under `<library>/calibration/hardware/` first. Each check is a JSON file with [every option the scanner lists](../drivers/ff680w/README.md#what-a-scanner-check-saves). **Download readings** includes the latest check, the counters of the check before it and, where available, the earliest complete baseline for the same scanner. Signed device codes include genuine zeros. A dash means unavailable. Nominal overscan is independent of the actual visible gap.

**Refresh** contacts devices. **Check scanner** is a live, read-only hardware query that can include the firmware version, the counters and maintenance readings of front and back start positions, origin and ranges. It requires separate permission and an empty feeder. The device may decline a query. A previous test grants no permission to inspect or adjust the scanner, change firmware, reconnect Wi-Fi or run maintenance.

The counters include scans, paper jams, double feeds and roller use. From the second check on, **Change** shows what was added since the check before. Clean the glass if the scanner reports dirt on it. Dirt can leave bright lines in a scan and cut off the far edge of a page.

### Testing one card

For an authorized single-card calibration, **New test card** and **FF-680W card driver · experimental** expose the available test settings. Check the selected resolution, A or B edge, face and exact count in **Review one-card pass** before giving fresh confirmation. These settings describe requests. Use saved receipts and actual images to check the result.

| Setting | What the scanner is asked to do |
| --- | --- |
| Card native | Capture the baseline at the scanner's reported page length. White filler from the scanner is excluded from margin measurements. |
| Card overscan | Request ordinary feeder overscan. |
| Extra border | Request extra backing for CardAtlas to crop. Automatic cropping and skew correction on the Epson stay off. |
| Overscan + paper end | Request ordinary overscan with paper end detection. Check the trailing edge as well as the leading edge. |

The additional modes depend on reported scanner support. The private driver checks the requested overscan mode and 110 × 100 mm area before transport. If the checks fail, stop. Saved passes remain available for review even when a setting becomes unavailable.

**Saved pass** shows the smallest leading gap and the page where it occurred. A confirmed scan window can still produce a zero gap. Look for at least **0.5 mm of real backing** on all four incoming edges of both faces, then check the saved crops and corners. **Scan details and timing** includes the confirmed pixel origin when available. Older passes show that overscan was requested without a saved confirmation.

The pilot requires a confirmed 600 dpi window of **2592 × 2362 pixels**, with its top at row zero and left at pixel 1251. The useful page can end earlier. More height can only extend the far end at this origin. It cannot recover missing leading pixels. Neither 10 mm of backing nor eight usable corners in one pass is guaranteed. Device-wide scan-start experiments are outside this workflow. Leave all device-wide settings unchanged.

At 600 dpi a 3½-inch card occupies 2,100 rows along its long axis. A full 10 mm at each end requires at least 237 whole rows per end (10 × 600 ÷ 25.4 ≈ 236.22). With the long axis along the feed direction that totals **2,574 rows**, 212 more than the confirmed window. Even a longer page would need the card to start later in the image. The 0.5 mm backing check needs 12 genuine pixels at 600 dpi. CardAtlas distinguishes corners it can measure from sites with sufficient backing. A site under review is never evidence of an undamaged tip.

A saved device JPEG can contain more trailing rows than the decoded page. Compare it with the page and the crop before asking for another pass. A longer file alone does not establish backing at a particular corner. Use **Compare rescans** to inspect the selected pair and its source pages. Rows omitted at the end cannot supply missing pixels at the start. A rotated preview, canvas padding or a line drawn over a crop contributes no measurement.

**Overscan + paper end** can leave backing beyond the reported end in the original Epson JPEG. Only a full matching frame with a verified backing strip can supply retained trailing rows. The card's own shadow, a hair or dust may reach a little past the marker. A bright line from dirt on the glass may not, so clean the glass if a page still ends right behind the card. Calibration passes that an earlier version cut off can be [repaired offline](../drivers/ff680w/README.md#repair-passes-from-an-earlier-version). Inspect any extra rows flagged for review. They cannot independently clear a missing-margin warning or repair the leading edge. If the leading corners are missing, a separately confirmed opposite-edge view of the same suitable copy may supply complementary tips.

### Comparing image detail and feeding

- Compare saved native and **Fine detail · JPEG 100** images at the same zoom. Quality 100 still uses lossy JPEG. It cannot increase optical resolution or change the physical trigger. Native transfer may use a different JPEG setting or RGB. Check the receipt and quantization tables. An unknown match is inconclusive, and a detail pass lacking a quality 100 match stays out of rankings.
- Compare only like settings on A and B. A calibration speed request does not establish the state of the scanner’s physical Slow Mode control. Record the observed lamp state separately. Host elapsed time includes software work and cannot establish scanner throughput.
- Leave double-feed detection at the device default for the pilot. Never reduce sensitivity to clear an obstruction or force questionable stock through the rollers. A default setting gives no assurance that a double feed will be detected. Physically reconcile both channels for every card.
- To look for faint marks on white or black borders, compare one card with **Tone** on **Standard** and then on **Linear · Keep whites and blacks**. Use JPEG 100 and the same face, edge and setting for both. Each is a separate confirmed pass. **Saved pass** shows how much of the card was pure white or black in the scanner's image and whether the page still has the usual look. **Linear JPEG** is that image without a curve, so it looks flatter. The TIFF and the crop have the usual look. A linear pass stops before feeding if the scanner reports a different active curve. The pilot always uses standard tone.
- If one image of a calibration stack arrives damaged, the driver reads the rest of the stack and then reports the problem. Check the message for a jam or double feed that the scanner announced later. The folder of that pass holds the intact pages, the damaged image and the scanner's replies. A pilot load stops at once instead, so that its finished pairs can still be recovered. See [Reply log and damaged images](../drivers/ff680w/README.md#reply-log-and-damaged-images).
- Explicit capture options require the scanner to confirm the applicable feeder settings, window, color, resolution, transfer format and JPEG quality. On a failed check or interrupted transfer, preserve the files and inspect the job. No automatic repeat is appropriate.

### Building the Private Driver on macOS

Building the normal local module requires Xcode Command Line Tools plus Homebrew packages `pkgconf`, `jpeg-turbo`, `libusb`, and `sane-backends`. Build from the repository root in a separate development checkout. The build downloads source. These commands do not authorize any device use.

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_card_replies.py tests/test_card_report.py tests/test_card_tone.py tests/test_calibration.py tests/test_recover_rows.py
```

- [`drivers/ff680w/build.py`](../drivers/ff680w/build.py) downloads and SHA-256 verifies the SANE 1.4.0 source tarball, applies the [private driver patch and headers](../drivers/ff680w/README.md) to the GPL-2.0-only `epsonds` backend, and compiles only the local binary `src/card_grading/_epsonds_card_v1.so`.
- Rebuild after modifying files in `drivers/ff680w/`. Confirm the application’s library server uses that build. The module filename alone cannot identify its capabilities. Without the module, private capture options are unavailable on that installation.
- Unit tests exercise synthetic images and a loopback simulator. Physical feeding safety, sustained throughput and single-pass reliability require a separately authorized pilot.
