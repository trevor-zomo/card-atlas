# Development, Testing & Deployment

[← Project README](../README.md) · [Documentation Index](README.md)

This guide covers CardAtlas's codebase architecture, fast local verification, browser & macOS UI testing, Python–Swift contract checks, Docker/NAS deployment, and CI workflows. For repository policy and release guardrails, also read [`AGENTS.md`](../AGENTS.md).

## Contents

- [Architecture Overview](#architecture-overview)
  - [Python Backend (`src/card_grading/`)](#python-backend-srccard_grading)
  - [Web Frontend (`src/card_grading/app_static/`)](#web-frontend-srccard_gradingapp_static)
  - [Native Apple Apps (`apple/`)](#native-apple-apps-apple)
  - [Storage Model](#storage-model)
- [Fast Local Verification](#fast-local-verification)
  - [Timing the library and checklist](#timing-the-library-and-checklist)
- [Browser Script & Visual UI Checks](#browser-script--visual-ui-checks)
  - [Interactive Pretend Server](#interactive-pretend-server)
- [Swift Tests & Python-Swift Contract Verification](#swift-tests--python-swift-contract-verification)
- [Docker, LAN Access & Self-Hosting](#docker-lan-access--self-hosting)
  - [Standard Docker Compose](#standard-docker-compose)
  - [Environment Variables](#environment-variables)
  - [Authentication & Session Cookies](#authentication--session-cookies)
  - [Author's Proxmox NAS Deployment (`deploy_nas.sh`)](#authors-proxmox-nas-deployment-deploy_nassh)
- [PSA Dataset Builders & CI Pipeline](#psa-dataset-builders--ci-pipeline)

---

## Architecture Overview

CardAtlas is a **single-server, multi-client** local-first architecture:

- **One source of truth per library:** The Python HTTP server (`card-grading-app`) owns all condition calculations, pricing math, duplicate/rescan linking, background jobs, and SQLite persistence.
- **Thin web UI & rich native clients:** The TypeScript and JavaScript browser app and the SwiftUI Mac/iOS apps render server state (`GET /api/state`), while the Apple apps add Bonjour discovery, guided camera capture, offline capture queues, and on-device Apple Vision Card Show Mode (`GET /api/guide`).
- **Decoupled AI services:** Vision identification (`reader_url`) and AI ordinal grading (`grader_url`) are optional external HTTP services; CardAtlas remains fully functional offline without them.

### Python Backend (`src/card_grading/`)

| Area | Key Modules |
| --- | --- |
| **HTTP server & pipeline** | `app.py`, `app_http.py`, `app_settings.py`, `app_cards.py`, `app_card_ops.py`, `app_pipeline.py`, `offline.py` |
| **Scanning & extraction** | `capture.py`, `sane_client.py`, `card_driver.py`, `card_tone.py`, `card_replies.py`, `card_report.py`, `scans.py`, `capture_quality.py`, `pairing.py`, `loads.py`, `load_history.py`, `calibration.py` |
| **Collector workflows** | `dashboard.py`, `inbox.py`, `quick_review.py`, `identity_review.py`, `identity_drafts.py`, `guided.py`, `cleanup.py`, `repairs.py`, `rescan_center.py`, `grading_center.py`, `grading_plan.py`, `storage.py`, `activity.py`, `specimens.py`, `catalogue.py`, `backup.py` |
| **Condition & inspection** | `centering.py`, `condition.py`, `confidence.py`, `grade_explanation.py`, `card_review.py`, `measurement_review.py`, `boundary.py`, `boundary_reviews.py`, `defects.py`, `defect_evidence.py`, `finding_reviews.py`, `corner_analysis.py`, `corner_precision.py`, `edge_recovery.py`, `print_frame.py`, `black_border.py`, `ink_analysis.py`, `line_evidence.py`, `line_tracks.py`, `texture.py`, `scanner_bands.py`, `scanner_profile.py`, `duplex.py`, `duplex_index.py`, `severity.py`, `assess.py` |
| **Offline audit & calibration CLIs** | `consistency.py`, `consistency_report.py`, `grade_calibration.py`, `precision_review.py`, `recovery_review.py`, `frame_review.py`, `severity_review.py`, `black_border_review.py`, `line_review.py`, `texture_review.py`, `scanner_reference.py` |
| **Identification, sets & pricing** | `identify.py`, `printed_clues.py`, `match_evidence.py`, `checklist_search.py`, `card_evidence.py`, `sets.py`, `pricedb.py`, `prices.py`, `duplicates.py`, `grader.py` |

### Web Frontend (`src/card_grading/app_static/`)

The web app uses JavaScript, TypeScript and CSS. The Python package ships the HTML template, icon, compiled scripts, stylesheet and a manifest. The same package runs on desktops and in the NAS image without a JavaScript runtime.

Install the Python development dependencies below and Bun 1.5. The build uses Bun's built-in tools and has no third-party JavaScript dependencies. From the repository root, run `bun run dev` and open `http://127.0.0.1:8770`. Choose another port with `bun run dev --port 8771`.

The development command starts a loopback-only copy of the pretend server with fictional cards, simulated scanner and models, and automatic jobs off. Set `PYTHON` to select a different interpreter from the repository's virtual environment. CSS edits keep the current page and form inputs. Script, template and icon changes reload the page. A failed build prints diagnostics and keeps the last working build. Ctrl+C removes the temporary library and build files.

1. Edit the sources in `src/card_grading/app_static/`. Keep the neutral surfaces and indigo accent defined in `styles.css`. List each page script or stylesheet once in `frontend/entries.json`. Page scripts share a browser scope and run in the listed order. A worker runs in its own scope and can include shared pure functions. `frontend/library.d.ts` describes the shared server responses. `frontend/browser.d.ts` describes the globals still supplied by JavaScript. Remove a declaration there when its implementation moves to TypeScript.
2. Run `bun run typecheck` to check TypeScript with strict settings and then check the JavaScript implementations with their TypeScript callers. The mixed check allows inferred and unspecified JS parameters. Run `bun run build` to repeat both checks, minify and precompress the assets. The development server builds in a temporary folder, so this step is needed to update the shipped files.
3. Run `bun run test` to reproduce the build in memory, compare the outputs and load the compiled page against the demo. Run `bun run test:node` for the independent Node check. The Python browser tests exercise both runtimes when available.
4. Include the generated `.gz`, `.br` and `manifest.json` files in `app_static/compiled/` with source changes that affect them. Use literal double-quoted IDs in the HTML and include `frontend/controls.d.ts` when the build updates it. The Node harness checks those declarations, the source fingerprint and compression parity in CI. Restart an ordinary Python server to pick up a new build.

The server validates the files before serving the page. Script and stylesheet URLs include content hashes and can be cached for a year. The HTML and icon revalidate on visits. The server negotiates Brotli or gzip for the built files and retains the original bytes for clients that decline compression.

The guide makes the authenticated request on the page and passes the response blob to a dedicated worker. The worker parses the lists, searches them and returns up to 80 matching cards at a time. A browser that cannot start a worker uses the same search implementation on the page. Reopening revalidates the guide before reuse. Closing it schedules release of both the decoded guide and its worker after one minute.

Calibration, scan repairs, comparisons, detailed inspection and collection management load when opened. Each entry is compiled separately. The main script pins their content hashes so an older tab cannot mix builds. Keep scanner interlocks, interrupted-pass recovery and review prompts on the initial page. Only a view may open after a deferred script arrives. The loader never replays a write or scan.

The precision, recovery and severity report exporters also embed their own scripts and styles into standalone HTML. Keep those files in the Python package. The web server exposes only the compiled bundles, icon and page.

### Native Apple Apps (`apple/`)

Built with Swift 6 (`Package.swift`) + Xcode project (`CardGrading.xcodeproj`) targeting macOS 14+ and iOS/iPadOS 17+:

- **`CardGradingKit`** — Shared models, `APIClient`, `AppStore` extensions, `BonjourDiscovery`, `LocalServerManager`, `UploadQueue`, `OfflineGuide`, `OfflineCache`, `OnDeviceVisionEngine`, `OnDeviceCardReader`, `GuideMatcher`, `CaptureQuality`, `PhotoCapture`.
- **`CardGradingApp`** — SwiftUI views for macOS and iOS (`Theme.swift` mirrors the web app's neutral grey + indigo palette).
- **`CardGradingSelfTest`** — Headless CLI for strict Python–Swift JSON contract checks (`--strict`) and offline Apple Vision matching benchmarks (`--match`).

### Storage Model

Inside each library directory (e.g., `./my_cards/`):

- **`cards.db`** holds the ordered card catalogue, scan evidence, copy IDs, Activity, undo records, review sessions, storage moves, pull marks and PSA submissions.
- **`prices.db`** holds indexed checklists, price guides, printing variations and sources. Updating a set changes its checklist and quotes in one transaction. The offline guide cache follows the committed database revision.
- **`watchlist.csv`** is the separate list of player alerts. `cards.csv`, `checklist.csv` and `price_guide.csv` are optional [interchange files](grading-and-pricing.md#sqlite-storage-and-spreadsheets). The lock retains its original name of `cards.csv.lock`, even in a library without CSV files.
- **`settings.json`** — Library-specific fees, thresholds, `auto` flag, and model URLs.
- **`originals/`**, **`failed_scans/`**, **`calibration/`**, **`boundary-reviews/`**, **`finding-reviews/`** — Preserved pre-rotation scans, jam recovery queues, calibration artifacts, and per-image diagnostic reviews.

---

## Fast Local Verification

Install development dependencies (Python 3.10+ and Node.js; CI uses Node 22):

```bash
python -m pip install -e ".[dev]"
python scripts/check.py
```

`scripts/check.py` runs:
1. `ruff check .`
2. `node tests/page_harness.js` (checks the source fingerprint and loads the compiled page against a temporary sample library)
3. A fast regression selection covering intake, editing, Quick Review, scan repair, and Grading Center.

No scanner, model server, or personal library is required.

**Before committing**, pass the specific pytest files or node IDs covering your change (these replace the default quick selection while keeping Ruff and the browser harness):

```bash
python scripts/check.py tests/test_prices.py
swift test --package-path apple --filter PhotoCaptureTests   # on macOS
```

**Full local suites** (after installing optional extras from [Setup](../README.md#setup)):

```bash
python -m pytest
swift test --package-path apple   # on macOS
```

### Timing Epson processing and grade preparation

Run this on one finished calibration folder containing consecutive duplex pages from `page_0001.tif` onward. Use the same folder, machine and dependency versions for both revisions.

```bash
python scripts/benchmark_scans.py "/path/to/saved/run" --repeats 3
python scripts/benchmark_scans.py "/path/to/saved/run" --repeats 3 --serial
```

Each repeat imports the TIFFs into a new temporary library and removes it on exit. The command never starts a scanner or contacts a model. It checks the source files before and after the run and fails on missing pages, mixed resolutions or different output between repeats. The second command measures cards one at a time with the same import settings. Compare both reports to check the ordering and measurements of parallel assessments.

The JSON reports median milliseconds per batch. Compare `source_sha256`, pair counts and the four output fingerprints before comparing speed. Hashing and the initial file checks are outside the timings.

- `import` includes pairing, crop selection, JPEG encoding and catalogue writes. The `crops` fingerprint covers both saved images and capture flags.
- `assess` measures the saved pairs. Its fingerprint covers centering, wear, coverage and edge confidence. Replay verifies the real page and measurement receipts first, then normalizes the random load ID and its dependent page checksums on a comparison copy.
- `standard` and `v7` render alternative requests for the same eligible pairs. The v7 renderer takes native front corners before resizing. Add just the renderer advertised by the grader when estimating local processing time. Network transfer, inference, identification and pricing are separate.

Replay uses the automatic flags produced by a fresh import. It cannot recover a manual review decision from a different library. A matching fingerprint confirms repeatability of the inputs to grading. It does not verify the model's accuracy.

### Optional Apple and Bun comparisons

Run the Apple checks on macOS with Xcode command-line tools and a Metal device. Keep saved pages, guide exports, image pairs and model inputs private. Nothing in the packaged app loads the experimental library or the compiled Bun tools.

```bash
python scripts/benchmark_apple.py "/path/to/saved/run" --repeats 3
swift build --package-path apple --build-tests
python scripts/benchmark_coreml.py "/path/to/private/pairs.json"
python -m card_grading.offline --library /path/to/library-copy --output /tmp/guide.json
bun frontend/benchmark-guide.mjs /tmp/guide.json 9
```

The pixel benchmark builds a temporary native library. It compares RGB conversion, grayscale, backing distances and the stock and mark fields used by corner assessment. Metal timings include copies and synchronization. The replay substitutes faster, matching kernels for the complete import and measurement run and checks the original output hashes. Check the call counts. A field that never runs in a batch has no effect on that timing. The command fails on any mismatch.

The Core ML check additionally needs `coremltools` in an isolated Python environment. Give it a JSON array with one object per distinct physical card, for example `{"gallery":"a/front.jpg","probe":"a/rescan.jpg"}`. Use at least two cards, with a separately captured image for each probe. Paths must stay inside the sample folder. The tool compares a Core ML nearest-neighbor model against the app's Vision feature prints. It also compares the nine-logit ordinal decoder with the training code. Supply frozen predictions with `--logits predictions.npy --temperature 1.0` (a finite N × 9 array) or use the default test vectors. This measures retrieval and probability decoding. Image-grader accuracy requires the separate trained checkpoint and a labeled test set. Allowing all compute units does not identify which one handled a prediction.

The Bun comparison runs the browser's checklist lookup as a standalone command. It checks complete result pages across source, compiled bytecode and experimental ahead-of-time builds. It rotates process order and reports median startup-inclusive time and executable sizes after warm-up. Browser worker timings must be measured separately.

### Timing the library and checklist

Run the first command for a self-contained smoke test. Use the second on the same idle library before and after a change to measure a realistic workload.

```bash
python scripts/pretend_server.py --benchmark
python scripts/pretend_server.py --benchmark --library ./my_cards
python scripts/pretend_server.py --benchmark --benchmark-edit --library ./my_cards
```

The benchmark copies the library into a temporary directory, stubs the scanner and model services, and exits without starting an HTTP server. Allow space for a copy on filesystems without cloning. The JSON includes counts and a guide version so you can check that two runs used the same data.

- `first_state` measures the first call to `CardApp.state()` in a new app instance. A large guide can still be loading when the app opens. `initial_guide_ready` reports whether that response included a version. `guide_ready` measures total time since the same start until the guide is available. A later state must confirm its version when the first one was empty.
- `repeat_state`, `repeat_jobs` and the three searches report median milliseconds over seven calls. `repeat_jobs` includes the work queue returned by `/api/jobs`. Earlier measurements timed only the job lanes. These timings exclude HTTP transport and browser rendering.
- `index` measures the first explicit index lookup, which can already be warm. Searches use a loaded index and exercise an exact number, a maker and a single letter.
- A fresh app opens the same copy for the `reopened_guide` measurement. Its version and payload length must match the first app. Temporary copies use their own disposable cache.
- The optional edit test needs at least two cards, including one unannotated card. It writes a warmup note on the copy, then measures seven saves and the following incremental refreshes separately. Each response must reconstruct the same card list as a complete read. The report includes uncompressed byte counts and excludes the verification reads from the timings.
- Copying the library, encoding the state for HTTP and drawing the UI are outside the timings. Compare several fresh runs on the same machine. Keep machine-specific time thresholds out of unit tests.

When changing these paths, verify that checklist ranking and price selection agree with the saved scans. The database counts use a committed revision, so write price changes through `pricedb._price_transaction`. Build a new `prices.GradingOutlook` for every edited card or fee change. The collection ladder can show a lower quoted grade while the exact-grade comparison leaves a missing price blank.

For a large database, the export process sends the server the compact guide JSON and its version. The server checks their combined digest before serving or caching the response. An incomplete transfer triggers a local rebuild. The initial build still reads the entire price database, so measure it separately from reopening an unchanged library.

Large price databases can reuse a private guide and normalized checklist across launches. CardAtlas stores one replaceable pair per library under `~/Library/Caches/CardAtlas/guides` on macOS or `$XDG_CACHE_HOME/CardAtlas/guides` on other systems. Set `CARD_ATLAS_CACHE` to choose the parent of `guides`, including an empty temporary directory for a cold benchmark. You can delete these derived files while the app is closed. Missing, corrupt, incompatible or unwritable entries fall back to the source data. Increment `guide_cache.SCHEMA` when changing search normalization, price selection or the index format.

During Home assembly the server can reuse one SQLite connection for consecutive review queries on the same request thread. Each query completes independently. A changed database or an active write-ahead log releases the connection, and the scope ends with the response.

The server reuses a display snapshot only while its catalogue, settings, guide and media stamps agree. Progress polls can reuse the list of eligible card IDs after the same checks, including the database, its write-ahead log and any `cards.csv`. Job status, service availability, retries and step progress stay live. Workers select their own candidates and mutations still check original records.

A browser can opt into incremental card lists by sending `X-CardAtlas-Cards: v1` on `GET /api/state`, then echoing the last `cards_token`. A delta contains the base token, complete ordered IDs and changed cards. A missing or outdated baseline gets a full list. Clients without this header keep the full response format.

---

## Browser Script & Visual UI Checks

### Focused Script Scenarios (`tests/page_harness.js`)

Run the base load check or individual workflow scenarios (each exits nonzero on failure):

```bash
bun tests/page_harness.js
bun tests/page_harness.js --first-card
bun tests/page_harness.js --browse
bun tests/page_harness.js --sync
bun tests/page_harness.js --bulk
bun tests/page_harness.js --cleanup
bun tests/page_harness.js --review
bun tests/page_harness.js --edits
bun tests/page_harness.js --rescan
bun tests/page_harness.js --collection
bun tests/page_harness.js --center
```

### Automated Screenshot & Layout Checks

Requires Chrome or Chromium (auto-detected, or set `CHROME=/path/to/chrome`). Each command creates a disposable library, starts a loopback server, captures phone (390 px light) and desktop (1366 px dark) layouts, and fails on JS errors, missing tabs, or horizontal overflow:

```bash
# First-launch empty library check
python scripts/pretend_server.py --empty --check-ui logs/ui-first-launch

# 6-card demo walkthrough (includes mutating UI checks on disposable data)
python scripts/pretend_server.py --demo --check-ui logs/ui-sample
```

On macOS with Xcode and a graphical session, add `--mac` to either command to compile and render the native SwiftUI views (all five tabs, inbox, storage, pull list, review, import summary, and location) in light and dark mode using an isolated offscreen entry point.

For Python HTTP integration tests, use the `serve_library` pytest fixture—it stubs physical scanner hardware and tears down cleanly.

### Interactive Pretend Server

Launch a demo server in one terminal and take targeted full-page screenshots in another:

```bash
# Terminal 1
python scripts/pretend_server.py --demo --port 8770

# Terminal 2
python scripts/page_shot.py "http://127.0.0.1:8770/#tools" tools.png --width 390 --full
```

Useful flags for `scripts/pretend_server.py`:
- `--empty` — Start with a blank library.
- `--clone <dir>` — Persist the disposable copy (or clone a real library safely with `--library my_cards --clone <dir> --auto off`).
- `--fresh` — Replace an existing pretend-managed folder.
- Edit `<dir>/pretend.json` live while running to simulate model outages or adjust scan/recognition timings.

---

## Swift Tests & Python-Swift Contract Verification

Verify on macOS that Swift's Codable models decode the exact JSON produced by the Python backend—without starting a long-lived server:

```bash
sample="$(mktemp)"
python scripts/pretend_server.py --demo --state-out "$sample"
swift run --package-path apple CardGradingSelfTest --strict "$sample"
rm "$sample"
```

---

## Docker, LAN Access & Self-Hosting

Run directly on your local Wi-Fi for iPhone/iPad access:

```bash
card-grading-app --library ./my_cards --lan --no_browser --token "your-secret-token"
```

### Standard Docker Compose

Run as an always-on container on any Linux host using [`Dockerfile`](../Dockerfile) and [`docker-compose.yml`](../docker-compose.yml). The container bundles `libsane1` / `sane-utils` and runs with `network_mode: host` so it can discover Wi-Fi duplex scanners (like the FF-680W) and trigger **Scan feeder** from any connected browser, Mac, or iPhone.

Override the homelab defaults (`192.168.4.*` model URLs and `/mnt/data/...` library path) via environment variables or a `.env` file:

```bash
CARD_LIBRARY_DIR="$PWD/my_cards" \
CARD_LIBRARY_LABEL="Home Server" \
CARD_READER_URL="" \
CARD_GRADER_URL="" \
docker compose up -d --build
```

### Environment Variables

| Variable | Default (`docker-compose.yml`) | Purpose |
| --- | --- | --- |
| `CARD_LIBRARY_DIR` | `/data/my_cards` | Library directory inside the container (host mount defaults to `/mnt/data/card-grading/my_cards`) |
| `CARD_LIBRARY_LABEL` | `NAS` | Human-readable label shown in Home / Discover to distinguish servers |
| `CARD_READER_URL` | `http://192.168.4.59:8001` *(homelab default)* | Default VLM reader endpoint when `settings.json` has none (set it to an empty value if unused) |
| `CARD_GRADER_URL` | `http://192.168.4.213:8002` *(homelab default)* | Default AI grader endpoint when `settings.json` has none (set it to an empty value if unused) |
| `CARD_GRADING_APP_TOKEN` | *(empty)* | Optional bearer token protecting API and web access |
| `CARD_GRADING_SCANNER_IP` | *(empty)* | Explicit scanner IP(s), comma-separated, when broadcast discovery is unavailable |
| `PRICECHARTING_TOKEN` | *(empty)* | Optional PriceCharting API token for `card-grading-prices --api` |
| `TZ` | `America/Los_Angeles` | Timezone used to stamp scan timestamps |

### SQLite writes and upgrades

`catalogue.py` owns the catalogue transaction. `card_store.py` compares a submitted snapshot with the saved rows and writes the changed rows only. Most edits reuse the snapshot Activity already reads. An indexed single-card update can bypass the full snapshot. `seq` is a sort key that can have gaps. An absent field in an older JSON row reads as blank after a column is added. The JSON preserves text formatting and extension fields.

`card_history.py` upgrades the catalogue once inside an immediate transaction. It records each existing row as a baseline. The nullable `card_scans.card_seq` points to the current catalogue row. A replacement scan releases that link and keeps the old evidence. Undoing a deletion restores the earlier scan link if the recorded capture still matches. `card_measurements`, `card_identifications` and `card_grades` reference a stable `scan_id`. Only stages whose values change gain new versions, including an empty version when a result is cleared. History, review state, Activity and the catalogue revision commit or roll back together. Use `card-grading-storage --library ./my_cards history CARD_ID` to inspect this history.

`pricedb.py` keeps local lists under their original `csv` origin for compatibility with quote selection. That label describes the local source even for sets written directly to SQLite. A previous import signature or a native edit makes the database authoritative for that list. `CARD_GRADING_CSV_MIRROR=1` opts into legacy spreadsheet synchronization. Only in that mode does `CARD_GRADING_NO_CSV_SYNC=1` suppress automatic card exports. The latter setting still allows spreadsheet imports.

### Authentication & Session Cookies

When `--token` or `CARD_GRADING_APP_TOKEN` is set:
- Browsers prompt for the token and exchange it for a signed, host-bound, `HttpOnly` session cookie (expires after **8 hours** or on server restart).
- Native Mac/iOS apps continue sending the bearer token directly.
- Use a trusted network and HTTPS if exposing the server beyond your local machine.

### Author's Proxmox NAS Deployment (`deploy_nas.sh`)

[`scripts/deploy_nas.sh`](../scripts/deploy_nas.sh) is specific to the author's Proxmox LXC setup (`NAS_HOST=nas`, `CT_ID=107`):

```bash
./scripts/deploy_nas.sh
```

By default, it uploads source code only, rebuilds the container inside CT 107 on port `8765`, and verifies `/api/ping`. While the app is scanning or busy with another job it was asked to do, or does not say what it is doing, the running container is left alone and the script stops (`FORCE=1` ends the job). With `--sync-library` it asks before the library is sent and again before the switch, and removes the copy it sent when it has to stop there.

> [!WARNING]
> Only pass `--sync-library` when intentionally replacing the NAS library from a verified local backup. It builds and checks a staged snapshot, briefly stops the backend, verifies the destination against its last sync baseline, and performs an atomic directory switch on Linux (rolling back automatically if startup fails). Keep the printed previous-library staging path until you have verified the active copy. A non-empty destination without a matching baseline requires manual reconciliation.

See [`ops/README.md`](../ops/README.md) for homelab auto-start systemd units, Spark #1 / Spark #2 services, model promotion, and router DHCP reservations.

---

## PSA Dataset Builders & CI Pipeline

### PSA Dataset Builders

The two PSA dataset builders share [`scripts/slab_crop.py`](../scripts/slab_crop.py) and [`scripts/extract_card_cv_features.py`](../scripts/extract_card_cv_features.py)—keep both modules alongside the builders when copying scripts to a training host. For raw slab photos, the builders locate each label independently, check card outlines on both faces, and skip uncertain/mismatched pairs before cropping corners. The multisource builder reuses existing six-view Collector Crypt exports as supplied; rebuild from raw photos to apply the updated boundary checks.

The multisource builder records that its faces are cropped (`"already_cropped": true`). Sets built before December 2026 lack the field, so a tall card (tobacco, tall boy) was taken for a slab and only the middle of its picture was measured: add the field to every line of their `*.jsonl` files, extract the measurements again without `--resume`, and refit the fusion.

### GitHub Actions CI (`.github/workflows/ci.yml`)

Pushes to `main`, pull requests, and manual **Actions → CI → Run workflow** runs start these jobs in parallel. `checks` waits for the Python groups and the layouts:

| Job | Runner | What it verifies |
| --- | --- | --- |
| **`quick`** | `ubuntu-latest` | `scripts/check.py` (Ruff + Node browser harness + core workflows) and `bash -n` syntax check on all `.sh` scripts |
| **`python-tests`** | 8 × `ubuntu-latest` | Full `pytest` suite (`[scan,dev]`), split by test file into eight groups |
| **`layouts`** | `ubuntu-latest` | Chromium phone/desktop UI checks (`pretend_server.py --demo --check-ui`) |
| **`checks`** | `ubuntu-latest` | Passes only when all eight Python groups and `layouts` passed. Pull requests into `main` require this job |
| **`vision`** | `ubuntu-latest` | CPU PyTorch + Transformers tests for v7 dataset/loaders, multiview & ConvNeXt DDP resume, CV features/fusion, and VLM distillation |
| **`apple`** | `macos-latest` | `swift build --build-tests`, strict Swift–Python contract check (`CardGradingSelfTest --strict`), and full `swift test` suite |
| **`ios`** | `macos-latest` | Unsigned `xcodebuild` compile check of the `CardGrading-iOS` scheme (iPhone views and camera integration) |

[`scripts/ci_shard.py`](../scripts/ci_shard.py) assigns every test file to one group, new files included. [`scripts/ci_timings.json`](../scripts/ci_timings.json) only balances the groups, so refresh it when one takes much longer than the others. To repeat group 1 locally:

```bash
CI_SHARD_INDEX=0 CI_SHARD_TOTAL=8 python -m pytest -p scripts.ci_shard
```
