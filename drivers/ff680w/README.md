# Experimental FF-680W SANE Card Driver

[← Project README](../../README.md) · [Full Scanning & Calibration Guide](../../docs/scanning-and-hardware.md#experimental-ff-680w-card-driver)

This directory builds a private, local SANE `epsonds` driver module (`src/card_grading/_epsonds_card_v1.so`) for **Scanner calibration** on an Epson FastFoto FF-680W.

**Check scanner** reads the advertised capabilities and the front, back and origin adjustments. It sends no scan parameters or feed command. Adjustment values are read-only. The scanner can decline maintenance queries while still reporting its normal capabilities.

Each calibration pass reads two or twenty page images in one duplex transfer. Load exactly one or ten cards and check the pairs for double feeds. Regular stack scanning, system drivers, firmware and NAS deployments are unaffected.

## Per-pass settings

| Calibration setting | ESC/I-2 feeder codes at default speed | Requirement |
| --- | --- | --- |
| Card native | `DPLX` | Duplex, with scanner cropping and skew correction off |
| Card overscan | `DPLX OVSN` | Ordinary overscan |
| Extra border | `DPLX OVTN` | Overscan for software cropping, independent of ordinary overscan |
| Overscan + paper end | `DPLX OVSN PEDT` | Ordinary overscan and paper end detection |

The spaces above separate four-byte codes for readability. The [Epson Scan 2 source mirror](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Defs.h#L255-L276) defines the options. Its [scan area controller](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/Controller/Src/KeysValues/All/ScanAreaHeight.cpp#L116-L151) uses the two combinations for different capture paths. These definitions alone do not establish support on a particular unit.

The driver rechecks the live `CAPA` flags on every open. It requires a positive `PARA` acknowledgement. For overscan passes it then uses a [control-mode results query](https://github.com/mfeldheim/epsonscan2/blob/301c366f73a4bd648c07cce9c8730ee92f2bef92/src/ES2Command/Src/Command/ESCI2/ESCI2Command.cpp#L1986-L2005) for `#ADF#ACQ`. Only a matching feeder mode and pixel window allow the transfer command `TRDT`. A missing reply, different setting or unexpected scanner crop stops the pass. There is no automatic fallback or retry.

`sane.json` records the available modes and, for a verified overscan pass, `verified_window_px` in left, top, width, height order. Each face keeps its own page-end dimensions. CardAtlas preserves the JPEG transfer when available and does not pad shorter pages. Measure the backing in the received pixels to determine if an edge is visible. Historical requests have no readback and retain their original measurements.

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

Rebuild after updating the driver. Older binaries can still run Card native. Verified overscan requires the new entry points. Run **Check scanner** again with an empty feeder to discover the additional modes. To uninstall, close the app and remove `src/card_grading/_epsonds_card_v1.so`.

## License

The three C headers and `epsonds-card.patch` are licensed under **`GPL-2.0-only`** to match SANE's `epsonds` backend (separate from the repository's root [PolyForm Noncommercial 1.0.0](../../LICENSE) license).
