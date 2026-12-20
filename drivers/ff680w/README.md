# Experimental FF-680W SANE Card Driver

[← Project README](../../README.md) · [Full Scanning & Calibration Guide](../../docs/scanning-and-hardware.md#experimental-ff-680w-card-driver)

This directory builds a private, local SANE `epsonds` driver module (`src/card_grading/_epsonds_card_v1.so`) for **Scanner calibration** on an Epson FastFoto FF-680W.

- **Read-only hardware inspection:** Queries device capabilities, front/back start positions, origin, and supported ranges without feeding a card or mutating scanner settings.
- **Calibration passes:** Compares native vs. optional overscan mode and advertised feed speeds on one card or a fixed ten-card stack. The pass requests two or twenty duplex page images. Load exactly that count of cards and check the pairs for double feeds. Regular stack scanning, system scanner drivers, firmware, and NAS deployments are unaffected.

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

Rebuild after modifying any file in this directory. Remove `src/card_grading/_epsonds_card_v1.so` while the app is closed to uninstall.

## License

`card-inspect.h` and `epsonds-card.patch` are licensed under **`GPL-2.0-only`** to match SANE's `epsonds` backend (separate from the repository's root [PolyForm Noncommercial 1.0.0](../../LICENSE) license).
