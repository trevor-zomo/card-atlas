# Card Grading & Library App

A local web application and CLI toolkit for scanning, cropping, identifying, condition-checking, pricing, and cataloguing trading card collections (built around sheet-fed duplex scanners such as the Epson FastFoto FF-680W).

## Setup

Install the package (`card_grading`, Python 3.10+):

```bash
pip install -e .
```

For tests and linting:

```bash
pip install -e ".[dev]"
```

Direct USB scanning uses SANE's `scanimage` (`brew install sane-backends` on macOS, or `sane-backends` on Linux). Without `scanimage`, scan using Epson's software and import the output folder from the app or `--from_folder`.

## Quick Start

### Native Mac & iOS Apps (`apple/`)

A native multiplatform SwiftUI app for **macOS 14+** and **iOS / iPadOS 17+** lives under `apple/`:

- **Mac App (`CardGrading.app`):**
  ```bash
  ./apple/scripts/build_macos_app.sh
  open apple/build/CardGrading.app
  ```
  Automatically starts and manages the local Python/OpenCV/SANE scanning engine, drives your Epson FF-680W feeder scanner, supports drag-and-drop folder import, includes a native menu bar extra (`MenuBarExtra`) with quick **Scan Feeder** and set-aside badges, keyboard shortcuts (`⌘1`–`⌘4`, `⌘⇧S`, `⌘R`), and advertises your library on local Wi-Fi over **Bonjour (`_cardgrading._tcp`)** so your iPhone pairs with zero configuration.

- **iPhone & iPad App (`apple/CardGrading.xcodeproj`):**
  1. Install Xcode from the Mac App Store (if not installed yet) and open `apple/CardGrading.xcodeproj`.
  2. Select the **`CardGrading-iOS`** scheme, pick your iPhone, iPad, or Simulator, set your Signing Team in *Signing & Capabilities*, and press **Run (`⌘R`)**.
  3. On launch, tap **Mac / Offline** in the top-left corner to pair automatically with your Mac over **Bonjour Wi-Fi** (or enter a LAN/Tailscale URL such as `http://192.168.1.25:8765` and optional access token).
  4. Use **Scan Card with iPhone Camera or Photos** (VisionKit document scanner + PhotosPicker) to capture fronts & backs and upload them to `POST /api/upload`, or tap **Download All Thumbnails for Card Show** to browse your entire library, prices, and missing-card want lists completely offline.

### Browser Web App

```bash
card-grading-app --library ./my_cards
# Or share directly on local Wi-Fi for iOS:
card-grading-app --library ./my_cards --lan --no_browser
```

This opens the local web app at `http://localhost:8765` (pass `--url http://localhost:8001,http://localhost:8002` to spread vision identification across multiple model servers, `--lan` to listen on `0.0.0.0`, and `--token <secret>` for optional bearer authentication).

### Web App Views

The top bar shows your library count, estimated value, and clickable status pills for cards needing action (*to set aside*, *needs a look*, *possible duplicates*, *worth grading*, *not read yet*).

- **Scan** — Pick a box name, review active scan mode pills (resolution, scanner, *Full scan area*, *Second look*, *Fronts only*, *Flip fronts*), and click **Scan feeder** (or import a folder under *More options*). Any interrupted or failed scan loads appear under **Saved scans waiting to retry** so you never need to re-feed the cards. Below it are **Set aside** (with each card's stack position and bulk **All done**) and **Last stack**.
- **Cards** — Search by player, `#card_number`, team, position, year, maker, category, rarity, or notes; filter by box, set, status (*To set aside*, *Kept apart*, *Needs a look*, *Not read yet*, *Looks like a 9 or 10*, *Worth grading*, *Possible duplicates*, *Rescans*, etc.); and sort by scan order, newest stack, value, grading gain, player, year, grade, or centring (best or worst first).
- **Sets** — Tracks set completion, extra copies, estimated set value, unknown card numbers, and missing-card want lists (copy or download CSV), with exact per-set filtering into **Cards**.
- **Tools** — Pick a box scope (or *All boxes*) at the top to run **Read, check and price** / **Only read the cards**, **Prices and grading** (thresholds, local lookup, SportsCardsPro / PriceCharting CSV import with sport selector, and live API sync), **Condition** measurement, and **Backup**.

Clicking any card opens the inspection drawer with click-to-zoom full-resolution images, 90° CW/CCW and 180° rotation, side swap, condition re-measure, inline editing (with instant local `prices.db` lookup when you fix a card's identity), manual grade shortcuts (`1`–`9`, `0` for 10, `←`/`→` to step), eBay/PSA lookup links, and card deletion.

## CLI Commands

| Command | Purpose |
| --- | --- |
| `card-grading-app` | Launch the local web app (`--library ./my_cards`) |
| `card-grading-scan` | Scan from a duplex feeder or `--from_folder` into a library |
| `card-grading-identify` | Identify cards and orient scans using an OpenAI-compatible vision model |
| `card-grading-sets` | Inspect set completion, missing cards, and manage `checklist.csv` |
| `card-grading-prices` | Apply local `prices.db` / `price_guide.csv`, import SportsCardsPro CSVs, or sync via PriceCharting API |
| `card-grading-backup` | Incrementally back up a library (images, database, timestamped `cards.csv` snapshots) |
| `card-grading-split-scan` | Split multi-card flatbed scans or overhead photos into individual upright cards |
| `card-grading-assess` | Measure front centring across a folder of cropped card images into a CSV |

Run any command with `--help` for all flags.

## Scanning & Card Extraction

```bash
# Scan directly from the feeder
card-grading-scan --library ./my_cards --batch box01

# Or import a folder saved by Epson FastFoto / scanner software
card-grading-scan --library ./my_cards --batch box01 --from_folder ./fastfoto_output
```

Key behaviors:
- **Orientation & feeding:** Load cards sideways (long edge first) with the feeder guides snug against the stack. Face up or face down does not matter—fronts and backs are distinguished automatically per card from image texture/colour. Default scanning runs at 300 dpi over a `110 × 100 mm` centred area (~0.5 s/card on an FF-680W). Use `--resolution 600` for finer corner measurement (~2 s/card) and `--full_area` (or *Full scan area* in the UI) for sleeved or tall cards.
- **Extraction & borders:** Each page is straightened and cropped to the card with a small calibrated surround margin on light-backing feeder scans so dark-bordered cards (such as 1971 Topps) retain clean physical edges. Sleeve-aware fallback isolation handles penny-sleeved cards when bright glare fuses sleeve and border. Standard (`2.5 × 3.5"`) and vintage mini (`2.25 × 3.125"`, e.g. 1975 Topps Mini) sizes are detected and recorded in `card_size`.
- **Originals & recovery:** The first time an image is rotated, the untouched scan is preserved in `<library>/originals/`. If a scanner jam or disk error interrupts a load, scanned pages and their metadata (DPI, flip/duplex settings) are saved in `<library>/failed_scans/` and can be retried from the **Scan** tab without re-feeding cards.
- **Leading-edge cut-off & Second Look:** Sheet-fed drivers begin each page at the detected leading edge, which on thick dark/brown stock can clip ~0.5 mm of the leading border and its two corners. To see all four corners on top candidates, turn those cards 180° (opposite long edge first), tick **Second look**, and scan again—rescans are automatically joined to their original cards and measured together across all scans.
- **Safe concurrency:** Catalogue writes use file and thread locking (`cards.csv.lock`) and atomic replacement, so scanning, background jobs, and browser edits work cleanly together.

## Vision Identification

```bash
card-grading-identify --library ./my_cards --url http://localhost:8001,http://localhost:8002
```

Uses an OpenAI-compatible vision-language server such as [vLLM](https://docs.vllm.ai) running `Qwen/Qwen2.5-VL-7B-Instruct`:

```bash
vllm serve Qwen/Qwen2.5-VL-7B-Instruct --served-model-name card-reader --port 8001 \
    --max-model-len 8192 --limit-mm-per-prompt '{"image": 2}'
```

- Automatically orients upright fronts and backs (learning feeder orientation from the first cards of a stack to reduce VLM calls), extracts player, team, position, year, maker, and card number, and builds a canonical `card_code` (e.g. `1981-FLEER-371-NICOSIA`).
- Cross-checks identities against `checklist.csv` / `prices.db` to correct near-miss OCR spellings, distinguish team/checklist cards, and route `mini`-sized cards to `<MAKER> MINI` sets.
- Flags watchlist matches (`watchlist.csv`, seeded with notable players on first run). Manual edits in the web app set `read_by = hand` so future `--redo` runs preserve your corrections.

## Condition & Centring Estimation

Every scanned card gets an automated `scan_grade`—the highest PSA grade not ruled out by visible scan measurements:
- **Centring:** Front and back borders measured across plain white/cream borders, two-tone **1975 Topps / 1975 Topps Mini** borders (calibrated to the asymmetric white inner frame), and dark **1971 Topps** black borders. Evaluated against PSA centring limits (60/40 for 10, 65/35 for 9, 70/30 for 8, 75/25 for 7).
- **Corners & border marks:** Measures corner wear (in millimetres) and border discolouration/chipping (white/cream, two-tone colour, and black borders with exposed tan cardboard). Scans below 500 dpi cap estimates at PSA 9; rescanning at 600 dpi (and as a *Second look* if the leading edge was clipped) unlocks full 4-corner 9–10 assessment.
- Scans cannot see surface gloss or hairline scratches—use `scan_grade` to quickly surface the sharpest candidates in a box, then inspect those cards in hand before submitting.

## Pricing & Grading Decisions

```bash
card-grading-prices --library ./my_cards
card-grading-prices --library ./my_cards --import_csv ~/Downloads/price-guide.csv --sport baseball
card-grading-prices --library ./my_cards --api                 # uses PRICECHARTING_TOKEN
card-grading-prices --library ./my_cards --db_stats
```

- Backed by a local SQLite database (`my_cards/prices.db`) that stays synchronized with `price_guide.csv` and `checklist.csv` while preserving imported SportsCardsPro/PriceCharting rows when CSVs are edited.
- Supports ungraded, **PSA 8**, **PSA 9**, and **PSA 10** prices (including PSA 8 from SportsCardsPro/PriceCharting `new-price`). Hand-entered prices in the web app are marked `entered by hand` and preserved across price refreshes unless `--redo` is checked.
- A card is flagged **worth grading** when its price at its realistic judged grade (capped at PSA 9, or PSA 8 for pre-1980 cards, and further limited by `scan_grade`) minus ungraded value and the grading fee (default `$25`) clears your minimum gain (default `$50`). Cards that only pay off one grade higher are surfaced separately as long shots.
- **Set aside** flags cards worth keeping out of storage boxes based on raw value (`keep_value`, default `$5`), grading gain, valuable variations, or watchlist alerts.

## Catalogue Schema (`cards.csv`)

| Column(s) | Description |
| --- | --- |
| `card_id`, `batch`, `position` | Unique scan ID (`box01-0042`), box/batch name, and sequence position |
| `front_file`, `back_file`, `dpi`, `scanned_at`, `card_size` | Relative image paths, scan DPI, timestamp, and `standard` / `mini` size |
| `sides`, `status`, `note` | Front/back check (`checked` / `by hand`), `ok` / `needs_review`, and scan notes |
| `fingerprint`, `same_as`, `duplicate`, `second_look` | Visual duplicate detection, rescan/copy decision, and second-look pairing state |
| `year`, `brand`, `card_number`, `player`, `card_code` | Canonical card identity |
| `team`, `player_position`, `identify_note`, `read_by`, `alert` | Normalized team/position, OCR/checklist notes, `hand` override flag, watchlist alerts |
| `centering_left_right`, `centering_top_bottom`, `centering_worst` | Front border ratios (e.g. `45/55`) and worst side percentage |
| `condition_grade`, `condition_note`, `corner_wear`, `border_marks`, `scan_grade` | Corner wear (mm), border marks, limiting condition note, and combined scan grade |
| `price_ungraded`, `price_psa8`, `price_psa9`, `price_psa10`, `price_dearest` | Market prices and highest-priced variation |
| `price_product`, `price_note`, `priced_at` | Price source/match label, lookup notes, and date |
| `own_grade`, `value`, `rarity`, `category`, `kept_apart` | Personal grade, value, tags, and set-aside completion flag |

## Development

```bash
ruff check src tests
pytest
```

## Project Layout

```text
pyproject.toml              package metadata, dependencies, CLI entry points, and lint/test config
src/card_grading/
  app.py                    local HTTP server, library API, and background job runner
  app_static/index.html     single-page browser UI (Scan, Cards, Sets, Tools)
  capture.py                SANE duplex scanning, FastFoto/folder import, sleeve/edge extraction, failed-scan rescue
  scans.py                  card contour detection, perspective cropping, size classification, flatbed splitting
  centering.py              front/back border centring (plain, 1975 two-tone, 1971 dark borders)
  condition.py              corner wear and border discolouration analysis (single and multi-scan)
  identify.py               OpenAI-compatible VLM card reader, orientation detection, watchlist matching
  sets.py                   set checklists, identity verification, set completion and want lists
  pricedb.py                SQLite price/checklist store and SportsCardsPro / PriceCharting CSV & API sync
  prices.py                 price lookup, judged/long-shot grading economics, and set-aside rules
  duplicates.py             perceptual duplicate detection and second-look scan pairing
  backup.py                 incremental library backup with catalogue snapshots
  assess.py                 standalone CLI to measure centring for a folder of card images
tests/                      unit and integration tests
apple/                      native SwiftUI macOS & iOS app (Package.swift, CardGrading.xcodeproj, CardGradingKit, build scripts)
notebooks/                  archived exploratory notebooks from the original capstone project
scripts/                    archived experiment scripts from the original capstone project
testing_data_folder/        archived sample images from the original capstone project
```
