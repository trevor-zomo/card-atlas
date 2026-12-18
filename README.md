# CardAtlas

**Scan. Grade. Organize. Collect.**

CardAtlas is a local-first sports card collection manager for the **web**, **macOS**, **iPhone**, and **iPad**. Photograph a single card, import folders of scans, or feed full stacks through a duplex scanner such as the Epson FastFoto FF-680W. Automatically extract and straighten every card, identify players and sets, measure centring and corner condition, track offline prices and physical storage locations, and plan PSA grading submissions—without cloud lock-in or paid pricing APIs.

[Quick Start](#quick-start) · [Architecture](#architecture) · [CLI Reference](#cli-reference) · [Documentation Map](#documentation) · [Development](#development)

---

## Highlights

- **Fast multi-source intake:** Scan stacks sideways through a SANE duplex feeder (~0.5 s/card at 300 dpi), import FastFoto/scanner folders, split flatbed sheets, or capture front & back with guided framing on iPhone/iPad.
- **Two-lane background pipeline:** Scanning never waits for AI models. Intake crops and saves cards immediately in the **Scanner lane** while the **Label & score lane** measures condition, identifies cards, looks up local prices, and runs AI grading in the background with automatic retries.
- **On-device & VLM identification:** Uses any OpenAI-compatible vision-language server (such as `vLLM` + `Qwen2.5-VL-7B-Instruct`) for batch stacks, plus offline **Card Show Mode** on iPhone/iPad powered by Apple Vision OCR and cached set lists (`GET /api/guide`).
- **Explainable condition & grading:** Measures front/back centring (including 1975 Topps Mini two-tone and 1971 Topps black borders), corner wear in millimetres, and border marks to compute a deterministic `scan_grade` ceiling, paired with an optional ConvNeXt-V2 / DINOv2 AI grader and an interactive **Boundaries & Defect** inspector.
- **Offline pricing & Grading Center:** Local SQLite pricing (`prices.db`) with outlier protection, expected-value profit ladders, in-hand inspection checklists, postage-splitting submission drafts, and frozen PSA submission/return tracking.
- **Physical organization & safe recovery:** Track every physical copy across boxes, rows, dividers, and binders; walk pull and return lists; batch-confirm clean matches in **Quick Review**; repair swapped backs; and undo edits, repairs, or bulk deletions from **Activity** history backed by `cards.db`.

---

## Architecture

CardAtlas runs one local Python HTTP server per library (`cards.db` + synchronized `cards.csv` mirror + `prices.db`) that serves both the zero-build browser UI and the native SwiftUI apps. External AI services and scanner hardware are completely optional.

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
        DB["Library Disk: cards.db · cards.csv · prices.db · scans"]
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

CardAtlas requires **Python 3.10+** (`card_grading` package). The base install is lightweight (`numpy`, `pillow`, `opencv-python-headless`):

```bash
pip install -e .
```

Install optional dependency groups as needed:

```bash
# Main CI test suite, linting, TensorFlow, scraping, and barcode/scanning tools
pip install -e ".[train,scrape,scan,dev]"

# PyTorch + Transformers vision training & tests (see docs/training_v7.md)
pip install -e ".[vision]"
```

**Optional hardware & tools:**
- **Direct USB/Wi-Fi duplex scanning:** Install SANE (`brew install sane-backends` on macOS, or `sane-backends` on Linux). Not required for photos or folder imports.
- **Browser script harness:** Install Node.js (CI uses Node 22).
- **Quick Review text highlights:** Install Tesseract on the library host (optional).

---

## Quick Start

### 1. Run in a Browser (60 seconds)

```bash
card-grading-app --library ./my_cards
# Or share on local Wi-Fi for iPhone/iPad with optional bearer token auth:
card-grading-app --library ./my_cards --lan --no_browser --token "your-secret"
```

Open `http://localhost:8765`. An empty library opens directly on **Add cards**:
1. Keep box **`box01`** (or enter a name like `1981-Fleer`).
2. Choose **Photos** (up to 40 cards / 37 MB per upload), **Folder**, or **Scanner**.
3. Select **Add 1 card → View card** to inspect corners, enter or confirm details, and browse in **Cards** (use `#58` for exact numbers or `Ryan #58`).

See the [Collector's User Guide](docs/user-guide.md) for the five views (**Home**, **Add cards**, **Cards**, **Sets**, **Tools**), Quick Review, pull lists, Guided cleanup, scan repair, and undo/recovery.

### 2. Native Mac, iPhone & iPad Apps (`apple/`)

- **macOS 14+ (`CardAtlas.app`):**
  ```bash
  ./apple/scripts/build_macos_app.sh
  open apple/build/CardAtlas.app
  ```
  Defaults to a network server; open **Tools → Server** to enter a host address or choose **This Mac** for the local engine.
- **iOS / iPadOS 17+:** Open [`apple/CardGrading.xcodeproj`](apple/CardGrading.xcodeproj) in Xcode, select the **`CardGrading-iOS`** scheme, set your Signing Team, and press **Run (`⌘R`)**. Includes guided front/back camera capture, offline **Card Show Mode** (Apple Vision OCR + cached set lists), and an offline upload queue.

See the [Mac, iPhone & iPad Guide](docs/apple-apps.md) and [`apple/README.md`](apple/README.md) for full instructions and on-device matching benchmarks.

### 3. Always-On Server (Docker / NAS)

Run the containerized backend on a home server or NAS (`network_mode: host` with SANE bundled so **Scan feeder** works from any device):

```bash
./scripts/deploy_nas.sh          # builds & starts card-grading-backend on port 8765
```

See [Development & Deployment](docs/development.md#docker-lan-access--nas-deployment) for Docker environment variables, cookie/bearer auth, and safe `--sync-library` snapshots, and [`ops/README.md`](ops/README.md) for homelab auto-start units.

---

## CLI Reference

Run any command with `--help` for all flags.

### Core Collection Commands

| Command | Purpose |
| --- | --- |
| `card-grading-app` | Launch the local HTTP server & web UI (`--library`, `--lan`, `--token`, `--url`, `--grader-url`) |
| `card-grading-scan` | Scan from a SANE duplex feeder or import `--from_folder` into a library |
| `card-grading-identify` | Identify cards and orient scans using an OpenAI-compatible VLM server |
| `card-grading-sets` | Inspect set completion, missing cards, and manage `checklist.csv` |
| `card-grading-prices` | Apply local `prices.db` / `price_guide.csv`, import SportsCardsPro CSVs, or sync via PriceCharting API |
| `card-grading-backup` | Incrementally back up images, `cards.db`, and timestamped `cards.csv` snapshots |
| `card-grading-split-scan` | Split multi-card flatbed scans or overhead photos into individual upright cards |
| `card-grading-assess` | Measure front centring across a folder of cropped card images into a CSV |

### Original Capstone Training Commands

| Command | Purpose |
| --- | --- |
| `card-grading-train` | Original capstone CNN grade-training script |
| `card-grading-scrape` | Original capstone scraping utility |
| `card-grading-flip` | Original capstone image flip augmentation helper |

---

## Documentation

Browse the full [Documentation Index](docs/README.md) or jump directly to a guide:

| Guide | Topics Covered |
| --- | --- |
| **[Collector's User Guide](docs/user-guide.md)** | First-card walkthrough, two-lane pipeline, Web UI views & shortcuts, Review inbox, Import summaries, Quick Review, storage & pull lists, Guided cleanup, Scan repair, Activity & undo |
| **[Mac, iPhone & iPad Apps](docs/apple-apps.md)** | Building `CardAtlas.app` & Xcode iOS app, guided camera capture, offline Card Show Mode, upload queue, and 1,047-card Apple Vision benchmark |
| **[Scanning & Hardware](docs/scanning-and-hardware.md)** | Duplex feeder setup (FF-680W), folder import, sleeve extraction, `Calibrate Scanner.command` A/B calibration, and experimental FF-680W driver ([`drivers/ff680w/`](drivers/ff680w/README.md)) |
| **[Identification, Grading & Pricing](docs/grading-and-pricing.md)** | VLM reader (`vLLM` / `Qwen2.5-VL`), `scan_grade` & centring rules, grade confidence, Rescan Center, Grading Center & PSA returns, offline pricing, `settings.json`, and `cards.csv` schema |
| **[Inspection & Diagnostics Workbench](docs/inspection-and-diagnostics.md)** | Boundaries view, Corner workbench & straightening, Defect overlays, sensitivity/edge/print-frame/severity/black-border/line/texture/shading reviews, consistency & physical calibration |
| **[Development, Testing & Deployment](docs/development.md)** | Backend/web/Swift architecture, `scripts/check.py`, browser harness & Chromium screenshot tests, Swift contract checks, Docker/NAS deployment, and CI jobs |
| **[Homelab Ops](ops/README.md)** | Auto-start services on NAS (Proxmox CT 107), Spark #1, and Spark #2, model promotion, and DHCP reservations |
| **[ML Datasets & Research](docs/README.md#ml-datasets-training--private-research)** | [V7 Training](docs/training_v7.md), [Dataset v7](docs/dataset_v7.md), [Dataset v6](docs/dataset_v6.md), [v5 Audit](docs/dataset_audit_v5.md), and [Private Research & Permissions](docs/research.md) |

---

## Development

Install development dependencies (`python -m pip install -e ".[dev]"`) and Node.js, then run the fast local check (Ruff + Node browser harness + core regression tests; requires no scanner, model server, or personal library):

```bash
python scripts/check.py
```

Before committing, pass targeted pytest files or node IDs (and run relevant Swift filters on macOS):

```bash
python scripts/check.py tests/test_prices.py
swift test --package-path apple --filter PhotoCaptureTests   # on macOS
```

[GitHub Actions CI](.github/workflows/ci.yml) runs `quick`, full Python + Chromium layout checks (`checks`), PyTorch `vision` tests, macOS build + Swift contract/unit tests (`apple`), and unsigned `ios` compilation in parallel on every push to `main`, PR, or manual dispatch.

See [Development, Testing & Deployment](docs/development.md) for `page_harness.js` scenarios, `pretend_server.py --check-ui` visual checks, `CardGradingSelfTest --strict`, and [AGENTS.md](AGENTS.md#verification--quality-bar) for release verification requirements.

---

## Project Layout

```text
pyproject.toml              package metadata, dependency groups, CLI entry points, Ruff/pytest config
Dockerfile                  container image for card-grading-app (with SANE for Wi-Fi feeder scans)
docker-compose.yml          host-networked Docker service configuration for NAS / home server
src/card_grading/
  app*.py                   local HTTP server, settings, card ops, and two-lane background pipeline
  app_static/               single-page browser UI (index.html, modular CSS, 25 JS modules)
  capture.py, sane_client.py, card_driver.py, scans.py, calibration.py, pairing.py
                            SANE duplex scanning, folder import, cropping, sizing, and calibration
  centering.py, condition.py, confidence.py, boundary.py, defects.py, ...
                            computer-vision centring, corner wear, defect inspection, and audit CLIs
  identify.py, sets.py, pricedb.py, prices.py, duplicates.py, grader.py
                            VLM identification, set checklists, local SQLite pricing, and AI grader client
  dashboard.py, inbox.py, quick_review.py, guided.py, cleanup.py, repairs.py,
  rescan_center.py, grading_center.py, storage.py, activity.py, specimens.py, backup.py
                            collector workflows, physical storage, PSA tracking, and undoable history
  psa_api.py, scraping.py, cropping.py, augmentation.py, data.py, training.py
                            archived modules from the original capstone project (unused by the app)
apple/                      native SwiftUI macOS & iOS/iPadOS apps (CardGradingKit, CardGradingApp, SelfTest)
docs/                       user guides, inspection workbench docs, developer docs, and ML/research docs
drivers/ff680w/             experimental private SANE epsonds build script and read-only inspect patch
ops/                        homelab auto-start systemd units and Docker Compose setups (NAS, Sparks)
scripts/                    check.py, pretend_server.py, page_shot.py, deploy_nas.sh, v6/v7 ML pipelines
tests/                      Python unit/integration suites and Node.js browser script harness
notebooks/                  archived exploratory notebooks from the original capstone project
testing_data_folder/        archived sample images from the original capstone project
```

---

## Project Origins

CardAtlas began as a fork of [Brian Miller and Sean Wendlandt's baseball card grading capstone](https://github.com/BrianMillerS/trading_card_grading_capstone), which used convolutional neural networks to estimate grades from card images. We thank them for the original research, code, and notebooks.
