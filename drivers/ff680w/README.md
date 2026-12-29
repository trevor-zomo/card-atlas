# Experimental FF-680W SANE Card Driver

[← Project README](../../README.md) · [Full Scanning & Calibration Guide](../../docs/scanning-and-hardware.md#experimental-ff-680w-card-driver)

This directory builds a private, local SANE `epsonds` driver module (`src/card_grading/_epsonds_card_v1.so`) for **Scanner calibration** on an Epson FastFoto FF-680W.

**Check scanner** reads the advertised capabilities and the front, back and origin adjustments. It sends no scan parameters or feed command. Adjustment values are read-only. The scanner can decline maintenance queries while still reporting its normal capabilities, including transfer formats, JPEG quality limits and double-feed detection levels.

Each calibration pass requests two or twenty pages in one duplex transfer. The supervised pilot has a separate exact count of one, three, four, five or ten cards. Confirm each load separately. Keep all sleeves, holders, protected, valuable, damaged, thick, glossy or coated cards out of the rollers. Use non-feeding photos or import for those cards. Count the cards and verify both faces after each authorized pass.

## Per-pass settings

| Calibration setting | ESC/I-2 feeder codes at default speed | Requirement |
| --- | --- | --- |
| Card native | `DPLX` | Duplex, with scanner cropping and skew correction off |
| Card overscan | `DPLX OVSN` | Ordinary overscan |
| Extra border | `DPLX OVTN` | Overscan for software cropping, independent of ordinary overscan |
| Overscan + paper end | `DPLX OVSN PEDT` | Ordinary overscan and paper end detection |

The spaces above separate four-byte codes for readability. The [Epson Scan 2 source mirror](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Defs.h#L255-L276) defines the options. Its [scan area controller](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/Controller/Src/KeysValues/All/ScanAreaHeight.cpp#L116-L151) uses the two combinations for different capture paths. These definitions alone do not establish support on a particular unit.

The driver rechecks the live `CAPA` flags on every open. It requires a positive `PARA` acknowledgement. For overscan or optional capture settings it then requests the [full control-mode result](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L1851-L1855). The Wi-Fi FF-680W returned only a bare `#ADF` and the scan window for a filtered query. Its full response included `#ADF#ADFDPLX` and the image settings. The first field selects the feeder. Duplex and other options require explicit flags, which can appear together or in separate fields. The parser skips binary gamma and color tables by length.

`sane.json` records the available modes and, for a verified overscan pass, `verified_window_px` in left, top, width, height order. Each face records the Epson paper-end marker in `expected_lines`, the original JPEG height in `jpeg_lines` when available, and the TIFF height in `received_lines`. CardAtlas preserves the original JPEG byte for byte.

With **Overscan + paper end**, the FF-680W can return the full requested JPEG with textured backing beyond the paper-end marker. A 600 dpi test returned 2,362 rows and marked the end at 2,146. CardAtlas keeps the extra rows only when the JPEG exactly matches the confirmed window and the extra strip passes independent backing checks against both sides of that face. Block rounding, repeated rows, white filler and ambiguous content leave the TIFF at the reported end. No rows are synthesized. The leading edge and corner checks still apply.

### Image detail and double feeds

The two controls are independent. Existing passes retain the original JPEG 90 or native RGB path. A detail pass requires JPEG 100 in the current device's advertised range. The idle `RESA` can say RAW on a unit whose `CAPA` lists only JPEG. CardAtlas uses the advertised formats, keeps the original transfer and records the actual JPEG chroma sampling and exact matches to reference quality 90 or 100 quantization tables. A missing match means unknown. Quality 100 still uses JPEG.

Epson maps [DFL1, DFL2 and DFL3](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L5036-L5131) to low, high and very low sensitivity respectively. The Wi-Fi unit checked here advertised DFL1 and DFL3 together. Device default sends no detection option. For a stack of separate paper cards you can test low sensitivity. Always verify the pairs. A jam, `errADF DFED` or `dfiDFED` stops acquisition even when it accompanies the last pixels of a face.

With either option selected, even in Card native, the backend verifies the feeder, window, 24-bit color, both resolution axes, transfer format and JPEG quality in one active `RESA` before issuing `TRDT`. Missing fields, repeated flags, conflicting sensitivity settings or unexpected scanner edits stop the pass before feeding. There is no automatic fallback or retry. The capture options are stored with the pass and never written to the scanner's maintenance settings.

An explicit speed also requires active readback, including in Card native. Rebuild the normal driver for `sane_epsonds_card_applied_v1` before selecting a speed or double-feed sensitivity. New readbacks report `applied_speed` and `applied_double_feed`. An absent flag is `unreported`. Only an explicit DFL0 records `off`. No speed field establishes the state of the physical Slow Mode lamp.

### Pilot capture checks

The supervised 600 dpi pilot requires a rebuilt normal module with `sane_epsonds_card_pilot_v1`. Its centered window must be `[1251, 0, 2592, 2362]` in left, top, width, height order. The backend checks the calculated area before sending scan parameters and verifies the active area before starting a transfer. Older pilot receipts with this same window remain readable.

Install Homebrew `jpeg-turbo` on macOS or `libjpeg-turbo-progs` on Debian or Ubuntu for pilot capture and offline validation. CardAtlas tries TurboJPEG 3 with warnings treated as errors, then `djpeg -strict`. With neither installed, it can use the project's OpenCV decoder in an isolated process if the decoder reports a known truncated stream. This slower path rejects all decoder output and mismatched dimensions. A missing strict decoder stops the pilot before feeding. A damaged transfer stays in its `.part` file. Archive validation repeats the check against the complete JPEG, including rows beyond paper end. A valid stream and matching hashes cannot detect every transmission error that occurred before the first checksum.

### Duplex image evidence

New verified passes, including the 600 dpi pilot, require `sane_epsonds_card_read_v2` before the feed can start. Rebuild the normal module even if the existing `_epsonds_card_v1.so` already supports JPEG 100. The file name and chunk layout stay the same. New receipts identify the reader in `img_reader`. The legacy reader is available only for a Card native control without capture options. Existing receipts without this field remain readable and cannot establish which IMG headers arrived.

The v2 reader requires each reply carrying pixels, row metadata (`#pst`) or a page end (`#pen`) to identify its own side. It uses the existing four-byte `#typ` convention ending in A or B. Matching side labels can repeat. Back-first replies, interleaved fragments, a separately labelled end and empty polls are allowed. A poll cannot assign the next block's side. Row and end fields must contain complete nonnegative `d` or `i` decimals, with positive dimensions at page end.

These are conservative acceptance rules. Saved JPEGs and receipts do not show whether every firmware version repeats `#typ` on continuations or standalone ends. A unit that omits it will stop the transfer.

Conflicting sides, malformed fields, repeated ends and multiple JPEG streams in one face stop the pass without another start. One JPEG can contain a thumbnail and have trailing NUL padding. Completed pages stay in place, unfinished originals remain in `page_*.part`, and a length-checked block rejected for ambiguous headers is saved separately as `unassigned.part` if it contains bytes. Keep the entire folder together for review. The labels associate blocks with sides but cannot prove which physical card supplied them. Check the count and both faces of every pair.

## Build & Test (macOS)

For an offline build, supply `--archive /path/to/sane-backends-1.4.0.tar.gz` to `build.py`. It checks the same pinned SHA-256 before applying the patch.

Install Xcode Command Line Tools and Homebrew dependencies (`pkgconf`, `jpeg-turbo`, `libusb`, `sane-backends`), then run from the repository root:

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_calibration.py
```

## Standalone 600 dpi start-position experiment

The 600 dpi one-card reference starts at row zero in a 2,592 × 2,362 pixel window. [Epson's scan-area code](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L2555-L2618) bounds the start at zero. Making the window taller extends the far end. To test whether the sensor can start earlier, the **separate** local module can temporarily change the two device-wide top corrections. CardAtlas never loads this module.

The test uses `TOPF` and `TOPB` on a Wi-Fi FF-680W reporting the observed ±118 range. [Epson's top-correction implementation](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Accessor.cpp#L7225-L7339) uses a coefficient of −1,000 and a maintenance command. On the same physical card at 600 dpi, +40 moved the print about 25 rows toward the first row. **−50 moved the print about 29 rows farther into the image** on both faces. The driver now allows only the 0 to −50 trial. It can also restore a pending +40 trial. The lateral origin stays at zero. No unlock, firmware change or arbitrary parameter command is available.

Use a library with a **Check scanner** report linked to a usable, short-edge A, one-card 600 dpi **Overscan + paper end** pass at JPEG 100. Run the plan with the folder containing `calibration/`. Planning reads saved files only. Building the trial leaves the regular driver in place. Native tests use a simulated Epson listening on localhost.

```bash
library="$HOME/Pictures/Card Grading Tests"
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library"
.venv/bin/python drivers/ff680w/build.py --lead-trial
.venv/bin/python -m pytest -q tests/test_lead_trial.py
```

**The following command changes scanner settings and feeds a card.** Run only with explicit approval for this test and confirmation that exactly the original card is loaded with the same face up and short edge A first. Keep the scanner on and other scanning clients idle. Loss of power, connectivity or the process can leave a change active.

```bash
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library" one-card-trial --confirm-device-adjustment -50 --confirm-loose
```

The trial checks the serial digest and original adjustments, writes a recovery record to disk and verifies both channels after each change. Maintenance capability lists and the five-entry error record are separate from live feeder status. The driver checks live status before making an adjustment and again before scanning. A fresh reservation must confirm both temporary values before one duplex transfer. Restoration runs even on a failed transfer or interruption. An independent read must confirm both original zeros before analysis.

The first Wi-Fi connection after ejection can fail or take about a minute to close. Keep the scanner powered on until restoration finishes. During recovery, the tool can retry a failed reservation twice, after 2 and 5 seconds. This never repeats a feed or resends a settings command. Identity mismatches, unknown adjustments and rejected writes stop the operation. Inspect the recorded request, images and result before considering another run.

**Recovery** works without a feed. If `calibration/lead-trials/pending.json` exists, stop scanning. Obtain fresh approval for a manual restoration before running the command below. Leave the record in place until recovery succeeds. The command reads the identity and actual positions first and restores only channels still at the trial value. It refuses a different device, unknown values or unrelated adjustments.

```bash
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library" restore --confirm-restore
```

Completed runs are under `calibration/lead-trials/<run>/`, separate from normal calibration rankings and the catalogue. Check `restored.json` and `comparison.json`. A positive result requires the same card and orientation, verified capture settings, at least 12 rows of genuine leading backing, clear margins around both incoming images and saved crops, and eight visible corners. Flat or repeated leading rows cannot establish an improvement. A single successful card does not establish a safe stack default.

### Recheck a saved pair offline

After a separate recovery, use the run ID from the restored folder to finish an interrupted analysis. This also rechecks existing results. It opens no scanner connection. The trial, recovery record, reference pass, capture window and both saved transfers must agree. A pending recovery blocks analysis.

```bash
.venv/bin/python drivers/ff680w/lead_trial.py --library "$library" analyse --run "$run_id"
```

On the tested card, the −50 pass left **16 leading rows on the front and 37 on the back**, up from 0 and 5 at zero. All eight corners were visible after rechecking the back. The front had only four rows to spare. At 600 dpi a 2½-inch card tilted by 1° can put one corner about 13 rows closer to the start than the midpoint of that edge. Check both tips on each new capture.

The back transfer contained 2,362 rows. Epson still reported paper end at row 2,146, partway through the card. For this −50 trial only, the analyser checks for one standard card continuing across that marker and ending within the next 30 rows. The rest of the window must match the textured backing on both sides. The TIFF can then use the complete original JPEG. The receipt keeps the marker in `expected_lines`, the initial TIFF height in `initial_lines` and the updated height in `received_lines`. The original JPEGs are never overwritten. The regular driver's paper-end checks stay in place.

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
| [`lead-trial.h`](lead-trial.h) | Fixed two-channel adjustment and restoration, compiled only with `--lead-trial` |
| [`lead_trial.py`](lead_trial.py) | Offline plan and analysis, supervised single-card pass and recovery |
| [`epson_trial.py`](../../src/card_grading/epson_trial.py) | Validate a saved duplex pair, check the paper-end crossing and stage new derivatives |

Rebuild after updating the driver. Older binaries can still run Card native. Verified overscan and capture options require the corresponding entry points. Run **Check scanner** with an empty feeder to discover the additional modes. To uninstall, close the app and remove `src/card_grading/_epsonds_card_v1.so`.

## License

The C headers and `epsonds-card.patch` are licensed under **`GPL-2.0-only`** to match SANE's `epsonds` backend (separate from the repository's root [PolyForm Noncommercial 1.0.0](../../LICENSE) license).
