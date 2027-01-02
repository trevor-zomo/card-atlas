# Experimental FF-680W SANE Card Driver

[← Project README](../../README.md) · [Full Scanning & Calibration Guide](../../docs/scanning-and-hardware.md#experimental-ff-680w-card-driver)

This directory builds a private local SANE `epsonds` module (`src/card_grading/_epsonds_card_v1.so`) for **Scanner calibration** and the [supervised FF-680W pilot](../../docs/controlled-intake.md). Standard intake uses the regular SANE path.

**Check scanner** contacts hardware and can issue read-only maintenance queries. It requires separate approval and an empty feeder. It reads the advertised capabilities, the firmware version, the counters and the front, back and origin adjustments. It sends no scan parameters or feed command. The scanner can decline maintenance readings while still reporting transfer formats, JPEG quality limits and double-feed options. [What a scanner check saves](#what-a-scanner-check-saves) lists the rest. Review saved readings first.

Calibration requests one or ten duplex pairs. Pilot loads are restricted to one, three, four, five or ten cards. Pilot second looks take one. Use only inexpensive, flat, undamaged, loose cards of plain, uncoated paper. Keep all plastic, sleeves, holders, thick or coated stock and unsuitable cards out of the rollers. Use [photos or saved files](../../docs/scanning-and-hardware.md#before-any-feeder-pass) instead. Require fresh confirmation for each exact load, supervise throughout and stop at any sign of resistance, bending, jamming, double feeding, damage or missing cards. Check the count and both faces after each pass.

## Per-pass settings

| Calibration setting | ESC/I-2 feeder codes at default speed | Requirement |
| --- | --- | --- |
| Card native | `DPLX` | Duplex, with scanner cropping and skew correction off |
| Card overscan | `DPLX OVSN` | Ordinary overscan |
| Extra border | `DPLX OVTN` | Overscan for software cropping, independent of ordinary overscan |
| Overscan + paper end | `DPLX OVSN PEDT` | Ordinary overscan and paper end detection |

The spaces above separate four-byte codes for readability. The [Epson Scan 2 source mirror](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Defs.h#L255-L276) defines the options. Its [scan area controller](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/Controller/Src/KeysValues/All/ScanAreaHeight.cpp#L116-L151) uses the two combinations for different capture paths. These definitions alone do not establish support on a particular unit.

The driver rechecks the live `CAPA` flags on every open. It requires a positive `PARA` acknowledgement. For overscan or optional capture settings it then requests the [full control-mode result](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L1851-L1855). The Wi-Fi FF-680W returned only a bare `#ADF` and the scan window for a filtered query. Its full response included `#ADF#ADFDPLX` and the image settings. The first field selects the feeder. Duplex and other options require explicit flags, which can appear together or in separate fields. The parser reads binary gamma and color tables by length, so their bytes never count as flags.

`sane.json` records the available modes and, for a verified overscan pass, `verified_window_px` in left, top, width, height order. Each face records the Epson paper-end marker in `expected_lines`, the original JPEG height in `jpeg_lines` when available, and the TIFF height in `received_lines`. CardAtlas preserves the original JPEG byte for byte.

With **Overscan + paper end**, the FF-680W can return the full requested JPEG with textured backing beyond the paper-end marker. A 600 dpi test returned 2,362 rows and marked the end at 2,146. CardAtlas keeps the extra rows only when the JPEG exactly matches the confirmed window and the extra strip passes independent backing checks against both sides of that face. Block rounding, repeated rows, white filler and ambiguous content leave the TIFF at the reported end. No rows are synthesized. The leading edge and corner checks still apply.

The shadow behind a card's far edge, a hair or dust can reach past the marker. Those rows are kept if they are only darker than the backing and at least the second half of the extra rows is clean. `backing_checked_from` in `sane.json` then holds the first clean row. The longest saved shadow reached 62 of 205 extra rows. A bright line from dirt on the glass runs through all of them and still leaves the TIFF at the marker. Clean the glass in that case.

### Repair passes from an earlier version

Earlier versions cut the last 9 mm off a page when a shadow or a hair crossed the marker. This happened to 6 of 39 saved pages. The original JPEG still has every row, so they can be repaired without the scanner. The first command only lists them.

```bash
.venv/bin/python drivers/ff680w/recover_rows.py --library "$HOME/Pictures/Card Grading Tests"
.venv/bin/python drivers/ff680w/recover_rows.py --library "$HOME/Pictures/Card Grading Tests" --write
```

A repaired pass is measured again and keeps its short TIFF, `sane.json` and `report.json` as `*.original`. The calibration page checks the short TIFF and the old `sane.json` each time it opens the pass. An earlier-start trial goes through `analyse`, described below, and keeps `comparison.json` as well. If a file does not match its JPEG or the new measurements do not confirm the pass, it stays as it was.

Newer passes carry checksums of their files (`evidence` in `report.json`) and are never rewritten. Scan those cards again instead.

### Image detail and double feeds

The two controls are independent. Existing passes retain the original JPEG 90 or native RGB path. A detail pass requires JPEG 100 in the current device's advertised range. The idle `RESA` can say RAW on a unit whose `CAPA` lists only JPEG. CardAtlas uses the advertised formats, keeps the original transfer and records the actual JPEG chroma sampling and exact matches to reference quality 90 or 100 quantization tables. A missing match means unknown. Quality 100 still uses JPEG.

Epson maps [DFL1, DFL2 and DFL3](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L5036-L5131) to low, high and very low sensitivity respectively. The Wi-Fi unit checked here advertised DFL1 and DFL3 together. Device default sends no detection option. The [supervised pilot](../../docs/controlled-intake.md) leaves detection at the device default. Never lower sensitivity to force a pass. Follow the [media limits](../../docs/scanning-and-hardware.md#before-any-feeder-pass), confirm each load separately and verify the physical count and both faces of every card. A jam, `errADF DFED` or `dfiDFED` stops acquisition even when it accompanies the last pixels of a face.

With either option selected, even in Card native, the backend verifies the feeder, window, 24-bit color, both resolution axes, transfer format and JPEG quality in one active `RESA` before issuing `TRDT`. Missing fields, repeated flags, conflicting sensitivity settings or unexpected scanner edits stop the pass before feeding. There is no automatic fallback or retry. The capture options are stored with the pass and never written to the scanner's maintenance settings.

An explicit speed also requires active readback, including in Card native. Rebuild the normal driver for `sane_epsonds_card_applied_v1` before selecting a speed or double-feed sensitivity. New readbacks report `applied_speed` and `applied_double_feed`. An absent flag is `unreported`. Only an explicit DFL0 records `off`. No speed field establishes the state of the physical Slow Mode lamp.

### Pilot capture checks

The supervised 600 dpi pilot requires a rebuilt normal module with `sane_epsonds_card_pilot_v1`. Its centered window must be `[1251, 0, 2592, 2362]` in left, top, width, height order. The backend checks the calculated area before sending scan parameters and verifies the active area before starting a transfer. Older pilot receipts with this same window remain readable.

Install Homebrew `jpeg-turbo` on macOS or `libjpeg-turbo-progs` on Debian or Ubuntu for pilot capture and offline validation. CardAtlas tries TurboJPEG 3 with warnings treated as errors, then `djpeg -strict`. With neither installed, it can use the project's OpenCV decoder in an isolated process if the decoder reports a known truncated stream. This slower path rejects all decoder output and mismatched dimensions. A missing strict decoder stops the pilot before feeding. A damaged transfer stays in its `.part` file. Archive validation repeats the check against the complete JPEG, including rows beyond paper end. A valid stream and matching hashes cannot detect every transmission error that occurred before the first checksum.

The FF-680W has two endings of its own that a strict decoder reports as damage. The header can announce the whole scan window although the data ends with the card, exactly with the block row that holds the paper end. The last data byte can also be `FF` without the `00` that JPEG requires behind it. CardAtlas checks the first case at the height that was sent and the second with the missing `00` in place. Both must then decode without a single warning. The saved original is never changed. Of 85 saved originals, 10 had the first ending and 1 had the second. Rows that were not sent never count as backing. Losing a transfer block or the end of the data is still refused. A gap of a few bytes can go unnoticed, as in any JPEG decoder.

### Duplex image evidence

New verified passes, including the 600 dpi pilot, require `sane_epsonds_card_read_v2` before the feed can start. Rebuild the normal module even if the existing `_epsonds_card_v1.so` already supports JPEG 100. The file name and chunk layout stay the same. New receipts identify the reader in `img_reader`. The legacy reader is available only for a Card native control without capture options. Existing receipts without this field remain readable and cannot establish which IMG headers arrived.

The v2 reader requires each reply carrying pixels, row metadata (`#pst`) or a page end (`#pen`) to identify its own side. It uses the existing four-byte `#typ` convention ending in A or B. Matching side labels can repeat. Back-first replies, interleaved fragments, a separately labelled end and empty polls are allowed. A poll cannot assign the next block's side. Row and end fields must contain complete nonnegative `d` or `i` decimals, with positive dimensions at page end.

These are conservative acceptance rules. Saved JPEGs and receipts do not show whether every firmware version repeats `#typ` on continuations or standalone ends. A unit that omits it will stop the transfer.

Conflicting sides, malformed fields, repeated ends and multiple JPEG streams in one face stop the pass without another start. One JPEG can contain a thumbnail and have trailing NUL padding. Completed pages stay in place, unfinished originals remain in `page_*.part`, and a length-checked block rejected for ambiguous headers is saved separately as `unassigned.part` if it contains bytes. Keep the entire folder together for review. The labels associate blocks with sides but cannot prove which physical card supplied them. Check the count and both faces of every pair.

### Linear tone

Every stock request loads a document curve into the scanner. It turns the darkest 38 levels black and the brightest 46 white before the JPEG is made. Fine marks on a white or black border are lost in every copy of that image. The request also carries a color matrix that differs slightly from the one in Epson's own profile for this scanner.

For a calibration pass, **Linear · Keep whites and blacks** sends straight tables and a neutral matrix in the same fields. The rest of the request is identical, including the scanner's own gamma of about 1.8. Epson's driver also asks sheet-fed scanners for straight tables and curves the image in software. If the scanner reports any other active curve or matrix, the pass stops before feeding. `applied_tone` in `sane.json` lists the parts it reported back. An empty list means it accepted the request without reporting its tables.

The JPEG stays linear. CardAtlas applies the stock curve and matrix to the TIFF, so crops, margins and corner checks see the usual look. `look` in `sane.json` holds both, enough to redo it from the JPEG. The matrix comes first, then the curves. The scanner's own order is undocumented. Greys come out the same either way. Strong colors can differ, by less than 8 levels for 95% of colors. Two real passes of one card can settle the order.

The report shows how much of the card has at least one color at 0 or 255 in the scanner's original. It also compares a linear pass with the last standard pass of the same card, setting, edge and face, using each color's sorted levels. In 40 comparisons of saved standard passes, one card face differed by a median of 1.2 levels and at most 3.8. A curve applied twice or left out gives at least 13. More than 6 is flagged. This check finds a wrong curve. It cannot see a small color shift.

**No linear pass has been scanned on the physical FF-680W yet.** Offline, 36 saved card faces were rebuilt as linear originals and sent through the same code. Every status, side and corner count matched the original pass, and no margin moved by more than 0.17 mm. Use JPEG 100 for the first comparison. Curving the image after compression makes compression errors slightly larger.

The pilot always uses the standard curve.

### What a scanner check saves

Each check is a JSON file in `calibration/hardware/`. The scanner is asked for its information, options, settings and status, then once more for the first three in its maintenance mode. [Epson's own driver also asks for the status right after it connects](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/Controller/Src/Controller.cpp#L143-L146).

| Key | Content |
| --- | --- |
| `firmware` | The version as the scanner reports it |
| `glass`, `cleaning` | Whether the scanner sees dirt on its glass or is due for cleaning |
| `paper_protection` | Off, Low, Medium or High |
| `counters` | Scans, paper jams, double feeds, protection stops, cleaning warnings and roller use |
| `life_limits` | The rated life of a part, if the scanner reports one |
| `replies` | Every reply word for word, including the full list of options. The serial number is blanked. |

The labels follow [the names in Epson's source](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Defs.h#L281-L298). A counter that the scanner does not report is left out and never shown as zero. The page hides counters at zero, except jams and double feeds, and shows the change since the previous check of the same scanner. Run a check before and after a stack to see whether the scanner counted a jam or a double feed.

**A full check has not run on the physical FF-680W yet.** The tests use a simulated Epson. Epson's source has separate counters for card scans, and which one a trading card raises is still unknown.

### Reply log and damaged images

Each calibration pass writes `replies.jsonl` next to its images, with one scanner reply per line. A line holds the time in milliseconds since the scan request, the reply header as received, the data of a status or settings reply and the driver's result if the call failed. Identical empty replies share one line. Pixels are never logged and the serial number is blanked. The file is written once the scanner is free. It is also there when the scanner refused a setting and fed nothing. A pilot load keeps the log only if it stops with pages or fragments on disk. The log is then part of the saved originals and must not be changed. A complete pilot load needs none.

The scanner can mark a face complete and still send a JPEG that stops short. In a calibration stack, the driver notes the damaged face and reads the rest of the load, as Epson's own driver does. The stack does not stop halfway, and a jam or double feed that is reported after the damaged image appears in the same error. The pass still fails, intact pages stay on disk and nothing is fed again. A pilot load stops at the damaged face. Its finished pairs can only be recovered if nothing was saved after the gap.

The damaged bytes stay in `page_*.part`. For a calibration pass, `damaged` in `sane.json` lists the page, channel, error, byte count, checksum and expected size of each one. These files are private evidence. They never count as a page or qualify for import. A malformed JPEG alone cannot establish a mechanical jam or a network failure.

## Build & Test (macOS)

For an offline build, supply `--archive /path/to/sane-backends-1.4.0.tar.gz` to `build.py`. It checks the same pinned SHA-256 before applying the patch.

Install Xcode Command Line Tools and Homebrew dependencies (`pkgconf`, `jpeg-turbo`, `libusb`, `sane-backends`), then run from the repository root:

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_card_replies.py tests/test_card_report.py tests/test_card_tone.py tests/test_calibration.py tests/test_recover_rows.py
```

## Standalone 600 dpi start-position experiment

The 600 dpi one-card reference starts at row zero in a 2,592 × 2,362 pixel window. [Epson's scan-area code](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L2555-L2618) bounds the start at zero. Making the window taller extends the far end. Earlier experiments used a separate module that can change both device-wide top corrections. The approval for those tests has expired. This procedure is outside normal intake and calibration. CardAtlas never loads this module.

The test uses `TOPF` and `TOPB` on a Wi-Fi FF-680W reporting the observed ±118 range. [Epson's top-correction implementation](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L7225-L7339) uses a coefficient of −1,000 and a maintenance command. On the same physical card at 600 dpi, +40 moved the print about 25 rows toward the first row. **−50 moved the print about 29 rows farther into the image** on both faces. The driver now allows only the 0 to −50 trial. It can also restore a pending +40 trial. The lateral origin stays at zero. No unlock, firmware change or arbitrary parameter command is available.

For offline review, use a private copy of the folder containing `calibration/`. On APFS, clone that folder tree into a new scratch location before analysis. The saved reference requires a linked hardware report and a usable one-card, short-edge A, 600 dpi **Overscan + paper end** pass at JPEG 100. The `plan` action reads only saved files. The test suite uses a local simulator.

```bash
library="/path/to/isolated-copy"
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library" plan
.venv/bin/python -m pytest -q tests/test_lead_trial.py
```

**No device operation is authorized here.** The `--lead-trial` build is separate from the normal driver. The tool’s `one-card-trial` action can change device-wide settings and operate the feeder. It requires new, separate approvals for the exact temporary adjustment and the exact eligible card physically loaded and ready. Its `--confirm-device-adjustment` and `--confirm-loose` flags can start that operation without further prompting. Never automate them or reuse earlier consent. Power loss, a lost connection or an interrupted process can leave a change active.

The trial checks the serial digest and original adjustments, writes a recovery record to disk and verifies both channels after each change. Maintenance capability lists and the five-entry error record are separate from live feeder status. The driver checks live status before making an adjustment and again before scanning. A fresh reservation must confirm both temporary values before one duplex transfer. The tool attempts restoration after a failed transfer or handled interruption. An independent read must confirm both original zeros before analysis. The scanner's replies are saved in `replies.jsonl` after the restoration attempt.

The first Wi-Fi connection after ejection can fail or take about a minute to close. Keep the scanner powered on until restoration finishes. During recovery, the tool can retry a failed reservation twice, after 2 and 5 seconds. This never repeats a feed or resends a settings command. Identity mismatches, unknown adjustments and rejected writes stop the operation. Inspect the recorded request, images and result before considering another run.

**Pending restoration** requires a separate decision. If `calibration/lead-trials/pending.json` exists, stop scanning. Keep the original library, record and scanner together. Do not delete the record, run a trial from a copy or bypass the scanner block. Manual restoration contacts the scanner and can change settings without feeding. It requires fresh explicit permission for the `restore` action and its separate `--confirm-restore` flag. The tool checks the device and actual positions and restores only channels still at the expected trial value. A different scanner, unknown values or unrelated adjustments block restoration. Keep scanning stopped until restoration is verified.

Completed runs are under `calibration/lead-trials/<run>/`, separate from normal calibration rankings and the catalogue. Check `restored.json` and `comparison.json`. A positive result requires the same card and orientation, verified capture settings, at least 12 rows of genuine leading backing, clear margins around both incoming images and saved crops, and eight visible corners. Flat or repeated leading rows cannot establish an improvement. A single successful card does not establish a safe stack default.

### Recheck a saved pair offline

After verified restoration, review a private copy of the run offline. Set `run_id` to the restored folder’s name under the copy’s `calibration/lead-trials/`. The `analyse` action can regenerate reports or derivatives, so keep the original library untouched. It opens no scanner connection. The trial, recovery record, reference pass, capture window and both saved transfers must agree. A pending recovery blocks analysis.

```bash
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library" analyse --run "$run_id"
```

On the tested card, the −50 pass left **16 leading rows on the front and 37 on the back**, up from 0 and 5 at zero. All eight corners were visible after rechecking the back. The front had only four rows to spare. At 600 dpi a 2½-inch card tilted by 1° can put one corner about 13 rows closer to the start than the midpoint of that edge. Check both tips on each new capture.

The back transfer contained 2,362 rows. Epson still reported paper end at row 2,146, partway through the card. For this −50 trial only, the analyser checks for one standard card continuing across that marker and ending within the next 30 rows. The rest of the window must match the textured backing on both sides. The TIFF can then use the complete original JPEG. The receipt keeps the marker in `expected_lines`, the initial TIFF height in `initial_lines` and the updated height in `received_lines`. The original JPEGs are never overwritten. A page that only a shadow cut short is completed by the regular paper-end check. When `analyse` replaces a short TIFF, the old TIFF, `sane.json`, `report.json` and `comparison.json` stay next to the new files as `*.original`. A folder with two versions of a page cannot be imported as a load. Export a clean pair with `review` instead.

### Review both complete frames without another feed

An earlier start can leave part of the back beyond the paper-end marker. If the saved TIFF stops there, inspect the original JPEG. For a restored −50 trial, the following offline command can export a separate pair for inspection.

```bash
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library" review --run "$run_id"
```

Open `frame-review/review.json` in the trial folder. Check `observed_edge` against `requested_edge` before comparing margins. Both faces must match the reference in the same direction. A half turn on both faces is recorded as edge B and remains excluded from the edge A comparison. The command leaves the original TIFFs, receipts, calibration verdict and catalogue unchanged.

Inspect both TIFFs in `frame-review/pages/`, especially any channel listed in `manual_channels`. The review still requires a single card crossing the marker and ending within 30 rows. In the next millimetre, a narrow dark mark can exceed the backing tolerance in at most two adjacent columns. A longer mark must stay in one column with stable contrast against both neighbours through the end of the frame. The entire second half of that backing must pass the normal checks. The mark stays visible in the exported image.

Flat or repeated rows, a wider patch, mixed faces, insufficient leading clearance or missing corners prevent export. Only the two independent 600 dpi TIFFs go into the pages folder. An existing review is never overwritten.

## Files

| File | Purpose |
| --- | --- |
| [`build.py`](build.py) | Downloads and SHA-256 verifies SANE 1.4.0, patches `epsonds`, and compiles `src/card_grading/_epsonds_card_v1.so` |
| [`epsonds-card.patch`](epsonds-card.patch) | Patch applied to the GPL-2.0-only `epsonds` backend |
| [`card-inspect.h`](card-inspect.h) | Read-only scanner maintenance/capability inspection helper |
| [`card-params.h`](card-params.h) | Feeder flag parsing and pre-feed parameter verification |
| [`card-img.h`](card-img.h) | Per-reply duplex side, row metadata and page-end validation |
| [`card-scan.h`](card-scan.h) | Private scan configuration, confirmed window and duplex data interface |
| [`card-tone.h`](card-tone.h) | Linear tone and the stock curve and matrix it replaces |
| [`card-log.h`](card-log.h) | Scanner replies of a pass or a check, without pixels or the serial number |
| [`card_report.py`](../../src/card_grading/card_report.py) | Firmware, counters and warnings from the replies of a check |
| [`recover_rows.py`](recover_rows.py) | Offline repair of pages that an earlier version cut off at the far edge |
| [`lead-trial.h`](lead-trial.h) | Fixed two-channel adjustment and restoration, compiled only with `--lead-trial` |
| [`lead_trial.py`](lead_trial.py) | Offline plan and analysis, supervised single-card pass and recovery |
| [`epson_trial.py`](../../src/card_grading/epson_trial.py) | Validate a saved duplex pair, check the paper-end crossing and stage new derivatives |

Rebuild the normal module after updating the driver. The same filename can hide an older binary lacking the verified pilot entry points. If the requested capability is unavailable, stop and verify the library server’s build. Avoid switching to **Card native** to bypass a failed check. Linear tone, the reply log and the full scanner check need a module built from this version. **Check scanner** is a separate live inspection requiring approval and an empty feeder. To uninstall the private module, close the application after all jobs finish and remove `src/card_grading/_epsonds_card_v1.so` from that installation.

## License

The C headers and `epsonds-card.patch` are licensed under **`GPL-2.0-only`** to match SANE's `epsonds` backend (separate from the repository's root [PolyForm Noncommercial 1.0.0](../../LICENSE) license).
