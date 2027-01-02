# CardAtlas

**Scan. Grade. Organize. Collect.**

CardAtlas is a local-first sports card collection manager for the **web**, **macOS**, **iPhone**, and **iPad**. Photograph a card or import existing scans, review suggested identities, inspect visible wear, and track guide prices and physical storage locations. Plan grading submissions without paid pricing APIs. Automated condition estimates depend on the available evidence and cannot certify a professional grade.

> **Before using a feeder**, read [Controlled intake](docs/controlled-intake.md) and [Epson handling limits](docs/scanning-and-hardware.md#before-any-feeder-pass). Only inexpensive, flat, undamaged, loose cards of plain, uncoated paper are candidates. Keep all plastic, sleeves, holders, thick stock, coated cards, valuables and questionable media out of the rollers. Use **Photos** or **Folder** instead. Each physical pass needs fresh operator confirmation and continuous supervision.

[Try the Demo](#1-try-the-live-demo-30-seconds-no-hardware) · [Setup](#setup) · [What You Need](#what-you-need-and-whats-optional) · [Architecture](#architecture) · [Documentation](#documentation) · [FAQ](#faq--troubleshooting)

<p align="center">
  <img src="docs/images/demo-desktop-home.png" alt="Next card to review and the latest import on Home" width="68%" />
  &nbsp;
  <img src="docs/images/demo-mobile-cards.png" alt="Back scans in scan order on a phone" width="27%" />
</p>

<details>
<summary>Review a stack and check the evidence</summary>
<p align="center">
  <img src="docs/images/demo-desktop-desk.png" alt="A selected scan, its grade evidence and nearby cards on desktop" width="68%" />
  &nbsp;
  <img src="docs/images/demo-mobile-desk.png" alt="A card, its grade and decision controls on a phone" width="27%" />
</p>

Use **Review** in the filtered gallery to work through undecided cards in order. [Follow a grade to the limiting corner](docs/user-guide.md#inspect-and-grade-a-card), compare rescans and check grading costs before deciding. The examples use fictional cards, demo prices and a simulated grader.

</details>

<details>
<summary>Browse fronts and set up the scanner</summary>
<p align="center">
  <img src="docs/images/demo-desktop-cards.png" alt="Front scans with collection filters on desktop" width="68%" />
  &nbsp;
  <img src="docs/images/demo-mobile-scanner.png" alt="Feeder orientation and scanner settings on a phone" width="27%" />
</p>
</details>

> **Naming note:** The web, Mac, and iOS apps are branded **CardAtlas** (`CardAtlas.app`), while the Python package (`card_grading`), CLI commands (`card-grading-*`), and Xcode project (`CardGrading.xcodeproj`) keep their original identifiers for backwards compatibility.

---

## What You Need (and What's Optional)

You do **not** need GPUs, AI servers, or a dedicated scanner to use CardAtlas. Start with a laptop and grow from there:

| Setup Tier | Hardware / Services | What Works |
| --- | --- | --- |
| **1. Laptop + photos** *(minimum)* | Python 3.10+ and any browser | Photo cropping, manual entry, set checklists, offline pricing, storage & pull lists, Grading Center, Boundaries & Defect inspector and undoable Activity history. Physical measurements require suitable scale and visible edges. |
| **2. + Mac, iPhone or iPad** *(optional)* | macOS 14+ / iOS 17+ | Native SwiftUI apps, guided front/back camera capture with glare/blur checks, Bonjour discovery, and offline **Card Show Mode** (Apple Vision OCR + cached set lists) |
| **3. + Duplex scanner** *(optional)* | SANE-compatible feeder, with a current private driver for the FF-680W pilot | Supervised intake, original page retention, checks for missing evidence and separate A/B calibration. The [600 dpi pilot](docs/controlled-intake.md) limits one load to 1, 3, 4, 5 or 10 eligible cards. |
| **4. + Local AI servers** *(optional)* | OpenAI-compatible VLM (`vLLM` + `Qwen2.5-VL`) and/or self-trained ordinal grader | Background suggestions for identification and grade probabilities on eligible scans. Pretrained grader weights are private and are not distributed in this repo. |

---

## Highlights

- The **Scanner lane** imports images. The **Label & score lane** runs measurements, identification, local price lookup and eligible AI estimates in the background. A model retry never starts the feeder. Check each physical load before moving to the next one.
- The **Boundaries & Defect** inspector shows the evidence behind centring, corner wear and border marks. Check which faces and corners were measured before relying on any `scan_grade` ceiling. A clipped or hidden tip remains unknown.
- **Offline pricing and Grading Center** use a local SQLite price guide, outlier checks, grading estimates, in-hand inspection checklists, shared postage, and PSA submission and return tracking.
- **Physical organization & safe recovery:** Track every physical copy across boxes, rows, dividers, and binders; walk pull and return lists; batch-confirm clean matches in **Quick Review**; repair swapped backs; and undo edits, repairs, or bulk deletions from **Activity** history backed by `cards.db`.

---

## Architecture

CardAtlas runs one local Python HTTP server per library. SQLite stores the catalogue and its history in `cards.db` and the reference lists in `prices.db`. The server serves the web app and the API used by the SwiftUI apps. External AI services and scanner hardware are optional.

```mermaid
flowchart LR
    subgraph Clients["Clients"]
        Web["Web App (SPA)"]
        Mac["CardAtlas.app (macOS 14+)"]
        iOS["iPhone & iPad (iOS 17+ · Offline Card Show Mode)"]
    end

    subgraph Server["CardAtlas Server (card-grading-app · :8765)"]
        API["HTTP API & Two-Lane Pipeline"]
        CV["Extraction, Centring & Condition CV"]
        DB["Library disk · cards.db · prices.db · scans"]
    end

    subgraph Optional["Optional Hardware & Local AI"]
        Scanner["Duplex Scanner (SANE / FF-680W)"]
        VLM["VLM Reader (vLLM / Qwen2.5-VL · :8001)"]
        Grader["AI Ordinal Grader (ConvNeXt / DINOv2 · :8002)"]
    end

    Web --> API
    Mac --> API
    iOS --> API
    API --> CV
    CV --> DB
    API --> DB
    API -.-> Scanner
    API -.-> VLM
    API -.-> Grader
```

---

## Setup

CardAtlas requires **Python 3.10+**. Create a virtual environment in `.venv` (recommended on macOS/Linux to avoid PEP 668 system-Python errors; helper scripts such as `Calibrate Scanner.command` also look for `.venv`):

```bash
git clone https://github.com/trevor-zomo/card-atlas.git
cd card-atlas
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

The base install stays lightweight (`numpy`, `pillow`, `opencv-python-headless`). Install optional extras only if you need them:

```bash
# Development, linting, barcode/scanning tools, and main CI test suite
pip install -e ".[scan,dev]"

# PyTorch + Transformers vision training & tests
pip install -e ".[vision]"
```

**Optional system tools:**
- **Direct USB/Wi-Fi duplex scanning:** SANE (`brew install sane-backends` on macOS, or `sane-backends` on Linux). Not needed for photos or folder imports.
- **Web development** uses Bun 1.5. The independent browser check in `scripts/check.py` uses Node.js (Node 22 in CI). Running CardAtlas needs neither runtime.
- **Quick Review printed-text highlights:** Tesseract OCR on the library host.

---

## Quick Start

### 1. Try the Live Demo (30 seconds, no hardware)

Explore CardAtlas immediately with six synthetic demo cards, sample identity suggestions, and a flagged scan pair—without touching your own files or needing a scanner:

```bash
python scripts/pretend_server.py --demo --port 8770
```

Open `http://127.0.0.1:8770` in your browser. Press `Control-C` to stop (the temporary demo folder cleans up automatically).

### 2. Start Your Own Library in a Browser

```bash
card-grading-app --library ./my_cards
# Or share on local Wi-Fi for iPhone/iPad with optional bearer token auth:
card-grading-app --library ./my_cards --lan --no_browser --token "your-secret"
```

Open `http://localhost:8765`. An empty library opens directly on **Add cards**:
1. Keep box **`box01`** (or enter a name like `1981-Fleer`).
2. Choose **Photos** (up to 40 cards / 37 MB per upload). Attach the matching back if available. For files on the library computer, use **Folder**. Choose **Loose paper only** if you can verify every card was uncovered when photographed. Otherwise choose **Protected or unsure**.
3. Select **Add 1 card → Review import** and then the card's picture to inspect corners and enter or confirm details. Browse in **Cards** (use `#58` for exact numbers or `Ryan #58`).
4. When you are ready for automatic set matching and offline valuations, populate your first set checklist and price guide—see [Populating Checklists & Prices on Day 1](docs/grading-and-pricing.md#populating-checklists--prices-on-day-1).

For [cards in sleeves or holders](docs/user-guide.md#cards-in-sleeves-or-holders), choose **Photos** or **Folder** and select **Protected or unsure** to keep the supplied images and pause automatic grading. Identification and available guide prices can still be reviewed.

**Scanner** offers a supervised **Standard** pass and, on supported systems, a separate [**FF-680W pilot**](docs/controlled-intake.md). A Standard load can continue until the feeder is empty. Use the pilot for a counted trial. If the pilot is unavailable, use existing images or resolve the setup issue before any feed. A successful duplex pass can still miss leading corners. See [how to check both faces and recover saved files](docs/user-guide.md#check-a-duplex-batch).

See the [Collector's User Guide](docs/user-guide.md) for all five views (**Home**, **Add cards**, **Cards**, **Sets**, **Tools**), Quick Review, pull lists, Guided cleanup, scan repair, and undo/recovery.

### 3. Native Mac, iPhone & iPad Apps (`apple/`)

- **macOS 14+ (`CardAtlas.app`):**
  ```bash
  ./apple/scripts/build_macos_app.sh
  open apple/build/CardAtlas.app
  ```
  Defaults to a network server; open **Tools → Server** to enter a host address or choose **This Mac** for the local engine.
- **iOS / iPadOS 17+:** Open [`apple/CardGrading.xcodeproj`](apple/CardGrading.xcodeproj) in Xcode, select the **`CardGrading-iOS`** scheme, set your Signing Team, and press **Run (`⌘R`)**.

See the [Mac, iPhone & iPad Guide](docs/apple-apps.md) and [`apple/README.md`](apple/README.md) for guided camera capture, offline Card Show Mode, and on-device matching benchmarks.

### 4. Self-Hosted Docker Server

The container includes SANE. Host networking can expose Wi-Fi scanner discovery to the server. Discovery alone cannot verify the private FF-680W driver or an approved load. Only an operator present at the scanner should confirm a pass.

```bash
CARD_LIBRARY_DIR="$PWD/my_cards" \
CARD_LIBRARY_LABEL="Home Server" \
CARD_READER_URL="" \
CARD_GRADER_URL="" \
docker compose up -d --build
```

Then open `http://localhost:8765` (or `http://<server-ip>:8765` on your LAN). See [Development & Deployment](docs/development.md#docker-lan-access--self-hosting) for all environment variables, cookie/bearer authentication, and Proxmox NAS deployment (`scripts/deploy_nas.sh`).

---

## CLI Reference

Run any command with `--help` for all flags.

| Command | Purpose |
| --- | --- |
| `card-grading-app` | Launch the local HTTP server & web UI (`--library`, `--lan`, `--token`, `--url`, `--grader-url`) |
| `card-grading-scan` | Import `--from_folder` images, adding `--protected` for plastic. [Standard feeder use](docs/scanning-and-hardware.md#duplex-feeder-scanning--card-extraction) requires a fresh `--confirm-loose` for one supervised pass. |
| `card-grading-identify` | Identify cards and orient scans using an OpenAI-compatible VLM server |
| `card-grading-sets` | Check set completion, find missing cards, and update checklists and quotes in `prices.db` |
| `card-grading-prices` | Apply the local price guide or import prices from a file |
| `card-grading-storage` | Inspect a card’s history or [exchange spreadsheets](docs/grading-and-pricing.md#sqlite-storage-and-spreadsheets) |
| `card-grading-backup` | Back up images and both databases with a dated catalogue export |
| `card-grading-split-scan` | Split multi-card flatbed scans or overhead photos into individual upright cards |
| `card-grading-assess` | Measure front centring across a folder of cropped card images into a CSV |

---

## Documentation

Browse the full [Documentation Index](docs/README.md) or jump directly to a guide:

### User, Hardware & Developer Guides

| Guide | Topics Covered |
| --- | --- |
| **[Collector's User Guide](docs/user-guide.md)** | First-card walkthrough, two-lane pipeline, Web UI views & shortcuts, Review inbox, Import summaries, Quick Review, storage & pull lists, Guided cleanup, Scan repair, Activity & undo |
| **[Mac, iPhone & iPad Apps](docs/apple-apps.md)** | Building `CardAtlas.app` & Xcode iOS app, guided camera capture, offline Card Show Mode, upload queue, and 1,047-card Apple Vision benchmark |
| **[Scanning & Hardware](docs/scanning-and-hardware.md)** | Suitable media, protected imports, original files, saved-load recovery, separate A/B calibration and the [private driver](drivers/ff680w/README.md) |
| **[Controlled intake](docs/controlled-intake.md)** | Supervised FF-680W pilot, per-pass confirmation, physical counts and selective rescans |
| **[Identification, Grading & Pricing](docs/grading-and-pricing.md)** | Day-1 checklists & prices, VLM reader (`vLLM` / `Qwen2.5-VL`), AI grader notes, `scan_grade` & centring rules, confidence, Rescan Center, Grading Center & PSA returns, `settings.json`, and SQLite storage and spreadsheet interchange |
| **[Inspection & Diagnostics Workbench](docs/inspection-and-diagnostics.md)** | Outline view, Corner workbench & straightening, Defect overlays, and offline audit CLIs (sensitivity, edge recovery, print frame, severity, black borders, lines, texture, shading, consistency, calibration) |
| **[Development, Testing & Deployment](docs/development.md)** | Backend/web/Swift architecture, `scripts/check.py`, browser harness & Chromium screenshot tests, Swift contract checks, Docker deployment, and CI jobs |

### Author's Homelab & Private ML Research

| Guide | Scope |
| --- | --- |
| **[Homelab Ops](ops/README.md)** | Auto-start services on the author's Proxmox NAS (CT 107) and dual NVIDIA DGX Spark nodes |
| **[ML Datasets & Research](docs/README.md#authors-homelab--private-ml-research)** | Private PSA grading dataset builds ([v7](docs/dataset_v7.md), [v6](docs/dataset_v6.md), [v5 audit](docs/dataset_audit_v5.md)), [V7 two-Spark training](docs/training_v7.md), and [source rights & scanner pilot](docs/research.md) |

---

## Development

Install development dependencies (`pip install -e ".[dev]"`) and Node.js. Run the fast check against a temporary library with simulated hardware.

```bash
python scripts/check.py
```

For the web UI, install Bun 1.5 and use the following commands from the repository root. There are no packages to install with Bun.

```bash
bun run dev       # local demo on port 8770 with live updates
bun run build     # type-check and rebuild the shipped script and stylesheet
bun run test      # check for stale assets and exercise the compiled page
```

Commit the generated files in `src/card_grading/app_static/compiled/` with source changes. See the [frontend development guide](docs/development.md#web-frontend-srccard_gradingapp_static) for the build order, caching and checks.

Before committing, pass targeted pytest files or node IDs (and relevant Swift test filters on macOS):

```bash
python scripts/check.py tests/test_prices.py
swift test --package-path apple --filter PhotoCaptureTests   # on macOS
```

[GitHub Actions CI](.github/workflows/ci.yml) runs `quick`, the full Python suite in eight groups (`python-tests`), Chromium layout checks (`layouts`), PyTorch `vision` tests, macOS build + Swift contract/unit tests (`apple`), and unsigned `ios` compilation in parallel. See [Development, Testing & Deployment](docs/development.md) and [AGENTS.md](AGENTS.md#verification--quality-bar) for full verification details.

---

## FAQ & Troubleshooting

- **`pip install -e .` fails with `externally-managed-environment` (PEP 668):** Create and activate a virtual environment first (`python3 -m venv .venv && source .venv/bin/activate`).
- **`pip install -e .` says that `setup.py` was not found:** This Python is too old (macOS comes with 3.9). Install Python 3.10 or newer and make the virtual environment with that one (`python3 --version` shows which it is).
- **Why does the app mention a model server being offline or `192.168.4.213`?** The default CLI and `docker-compose.yml` point to the author's local VLM/grader endpoints. CardAtlas works completely offline without them—enter card details by hand, or disable **Automatically identify and grade cards** in **Add cards** / **Tools**.
- **Where are my cards?** The catalogue lives in `cards.db`. A library with only `cards.csv` imports that file on first use. Existing spreadsheets stay in place and can become stale. To start a separate collection, choose a new library folder.
- **Can I edit cards in a spreadsheet?** Yes. Run `card-grading-storage --library ./my_cards export ./sheets`, edit the exported UTF-8 `cards.csv`, then run `card-grading-storage --library ./my_cards import-cards ./sheets/cards.csv`. The import matches `card_id` and keeps cards and columns you left out. You can undo the change in **Activity**. [See the guide for set lists, history and legacy mirroring](docs/grading-and-pricing.md#sqlite-storage-and-spreadsheets).
- **My Wi-Fi scanner isn't discovered automatically:** Set `CARD_GRADING_SCANNER_IP=<scanner-ip>` (comma-separated for multiple devices). In Docker, keep `network_mode: host` so mDNS/broadcast discovery reaches your LAN.
- **macOS warns when opening `CardAtlas.app`:** `build_macos_app.sh` ad-hoc signs the bundle locally (`codesign --sign -`). Right-click `CardAtlas.app` → **Open** on first launch if macOS prompts.
- **Where do checklists and prices come from?** New libraries start empty; add any set from a plain-text list with `card-grading-sets --add` or import a free CSV guide with `card-grading-prices --import_csv`. See [Populating Checklists & Prices on Day 1](docs/grading-and-pricing.md#populating-checklists--prices-on-day-1).

---

## Project Layout

```text
pyproject.toml              package metadata, dependency groups, CLI entry points, Ruff/pytest config
Dockerfile                  container image for card-grading-app (with SANE for Wi-Fi feeder scans)
docker-compose.yml          host-networked Docker service configuration
src/card_grading/
  app*.py                   local HTTP server, settings, card ops, and two-lane background pipeline
  app_static/               web template, CSS, JavaScript, TypeScript and compiled assets
  capture.py, sane_client.py, card_driver.py, scans.py, calibration.py, pairing.py
                            SANE duplex scanning, folder import, cropping, sizing, and calibration
  centering.py, condition.py, confidence.py, boundary.py, defects.py, ...
                            computer-vision centring, corner wear, defect inspection, and audit CLIs
  identify.py, sets.py, pricedb.py, prices.py, duplicates.py, grader.py
                            VLM identification, set checklists, local SQLite pricing, and AI grader client
  dashboard.py, inbox.py, quick_review.py, guided.py, cleanup.py, repairs.py,
  rescan_center.py, grading_center.py, storage.py, activity.py, specimens.py, backup.py
                            collector workflows, physical storage, PSA tracking, and undoable history
apple/                      native SwiftUI macOS & iOS/iPadOS apps (CardGradingKit, CardGradingApp, SelfTest)
docs/                       user guides, inspection workbench docs, developer docs, screenshots, and ML docs
drivers/ff680w/             private SANE epsonds build, read-only inspection and verified overscan tests
ops/                        author's homelab auto-start systemd units and Docker Compose setups
scripts/                    check.py, pretend_server.py, page_shot.py, deploy_nas.sh, v6/v7 ML pipelines
frontend/                   Bun build, script and style order, type checks and live reload
tests/                      Python unit/integration suites and Bun/Node browser harness
```

---

## License & Project Origins

CardAtlas is licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)** (`PolyForm-Noncommercial-1.0.0`)—free for personal, hobby, educational, and noncommercial use; commercial use is prohibited without separate written permission.

The C headers and `epsonds-card.patch` in [`drivers/ff680w/`](drivers/ff680w/README.md) extend SANE's `epsonds` backend and are separately licensed under **`GPL-2.0-only`**.

CardAtlas was inspired by [Brian Miller and Sean Wendlandt's baseball card grading capstone](https://github.com/BrianMillerS/trading_card_grading_capstone), which explored using convolutional neural networks to estimate card grades from images. We thank them for the original inspiration.
