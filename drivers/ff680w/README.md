# Experimental FF-680W SANE Card Driver

[← Project README](../../README.md) · [Full Scanning & Calibration Guide](../../docs/scanning-and-hardware.md#experimental-ff-680w-card-driver)

This directory builds a private, local SANE `epsonds` driver module (`src/card_grading/_epsonds_card_v1.so`) for **Scanner calibration** on an Epson FastFoto FF-680W.

**Check scanner** reads the advertised capabilities and the front, back and origin adjustments. It sends no scan parameters or feed command. Adjustment values are read-only. The scanner can decline maintenance queries while still reporting its normal capabilities, including transfer formats, JPEG quality limits and double-feed detection levels.

Each calibration pass reads two or twenty page images in one duplex transfer. Load exactly one or ten cards and check the pairs for double feeds. Regular stack scanning, system drivers, firmware and NAS deployments are unaffected.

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

## Build & Test (macOS)

Install Xcode Command Line Tools and Homebrew dependencies (`pkgconf`, `jpeg-turbo`, `libusb`, `sane-backends`), then run from the repository root:

```bash
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_calibration.py
```

## Files

| File | Purpose |
| --- | --- |
| [`build.py`](build.py) | Downloads and SHA-256 verifies SANE 1.4.0, patches `epsonds`, and compiles `src/card_grading/_epsonds_card_v1.so` |
| [`epsonds-card.patch`](epsonds-card.patch) | Patch applied to the GPL-2.0-only `epsonds` backend |
| [`card-inspect.h`](card-inspect.h) | Read-only scanner maintenance/capability inspection helper |
| [`card-params.h`](card-params.h) | Feeder flag parsing and pre-feed parameter verification |
| [`card-scan.h`](card-scan.h) | Private scan configuration, confirmed window and duplex data interface |

Rebuild after updating the driver. Older binaries can still run Card native. Verified overscan and capture options require the corresponding entry points. Run **Check scanner** with an empty feeder to discover the additional modes. To uninstall, close the app and remove `src/card_grading/_epsonds_card_v1.so`.

## License

The three C headers and `epsonds-card.patch` are licensed under **`GPL-2.0-only`** to match SANE's `epsonds` backend (separate from the repository's root [PolyForm Noncommercial 1.0.0](../../LICENSE) license).
