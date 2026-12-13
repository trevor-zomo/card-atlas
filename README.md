# Card Grading & Library App

A local web application and CLI toolkit for scanning, cropping, identifying, condition-checking, pricing, and cataloguing trading card collections (built around sheet-fed duplex scanners such as the Epson FastFoto FF-680W).

## Setup

Install the package (`card_grading`, Python 3.10+):

```bash
pip install -e .
```

For the main CI tests and linting, including the TensorFlow, scraping and scanning tools, install the optional dependencies.

```bash
pip install -e ".[train,scrape,scan,dev]"
```

Add `pip install -e ".[vision]"` for the PyTorch and Transformers tests. See the [v7 training guide](docs/training_v7.md) for the queue, checkpoint recovery and frozen model checks. The base install stays lightweight.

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

  **Without the Mac** (at a card show, or when the Mac is asleep) the iPhone app does two things:

  - **It names and prices any card of your sets.** When the Mac is in reach the app fetches the lists of your sets with their prices (`GET /api/guide`: every card of `checklist.csv` with its number, name and the prices the library would give it) and keeps them on the phone; it fetches them again only when `/api/state` names another `guide_version`. *Tools → Set Lists for Card Shows* says how many cards they hold and when they were fetched. **Card Show Mode** reads the text on a photographed card and finds the card in those lists: name, set, number, ungraded and PSA 8/9/10 prices, the dearest variation where there are several, and whether you have it or it is on a missing list.
    A photo seldom says everything, and the app does not pretend that it does. The front of most of these cards has the name and the team, and neither the year nor the number, and the same player is in up to thirteen sets: the app then shows every set that has the name, the best first, for you to tap the right one. What narrows it down: **Looking through** (the set of the box in front of you), how much the photo looks like your own cards of a set, and above all **Add a Photo of the Back**. Only the card number together with the name is called *sure*. 1975 Topps and 1975 Topps Mini are always shown together: they differ only in size, which a photo does not show.
  - **It keeps what you capture and uploads it later.** A capture from the camera sheet or from Card Show's *Add to Library* is saved on the phone first (photos, box, *Fronts only*, *Second look*, when it was taken) and survives quitting the app. The Scan screen and the offline banner say how many captures are waiting; **Look Through** shows them and deletes one, **Upload Now** sends them. When the Mac is in reach again they upload by themselves, the oldest first, one job at a time and in parts that the server takes (40 cards, 50 MB). A capture leaves the phone only when its job has finished without failing; one that failed stays, with the reason. Every upload carries an `upload_id` that the server remembers (`uploads.json` in the library): an upload that is sent again because its answer was lost is answered with `already_added` and is not added twice. The cards are read and priced by the server as any others: what the phone made of a card offline is not sent along.

  How well the phone finds a card can be measured on the scans of a library. Every card goes the way a photo goes in Card Show Mode, through the app's own engine and matcher, with Apple Vision on the Mac, and the answer is held against the catalogue:

  ```bash
  python -m card_grading.offline --library ./my_cards --output /tmp/guide.json     # what /api/guide hands out
  cd apple && swift run -c release CardGradingSelfTest --match /tmp/guide.json ../my_cards/cards.csv ../my_cards --cache /tmp/readings.json
  ```

  On the owner's 1,047 identified cards (1981 Fleer, 1975 Topps Mini, 1971 Topps):

  | The phone sees | Right card first | Right card among those shown | Says *sure* | *Sure*, and not the catalogue's card |
  |---|---|---|---|---|
  | the front, its text alone | 52% | 94% (9 cards shown on average) | never | - |
  | the front, and how much it looks like the owner's other cards | 87% | 94% | never (*likely* of 17%, none of them wrong) | - |
  | the back alone | 96% | 96% | 92% | 2 cards |
  | front and back | 97% | 97% | 92% | 2 cards |

  The two cards are team cards that the catalogue has under the first player of the checklist on their back; their backs print the numbers that the app read. Scans are flat, sharp and evenly lit, which a photo taken at a table is not: these figures are the best the phone can do, not what it will do. With `--as-photo` every scan is made worse before it is read (smaller, turned, at a slant, out of focus, duller, on a table); that gave 86% for the front with the likeness, and 96% first and 92% *sure* for front and back, with the same two cards. That is a rough stand-in for a photo, not a photo: glare, a sleeve, a thumb and a busy table are not in it. The likeness only helps for sets that the owner has cards of.

### Browser Web App

```bash
card-grading-app --library ./my_cards
# Or share directly on local Wi-Fi for iOS:
card-grading-app --library ./my_cards --lan --no_browser
```

This opens the local web app at `http://localhost:8765`. `--lan` listens on `0.0.0.0`, `--token <secret>` asks for a bearer token, and `--url` and `--grader-url` name the model servers that read and grade the cards for a library that has not set its own (see [Settings](#settings)).

On a token-protected server the browser prompts for the token and exchanges it for a signed, host-bound, HttpOnly session cookie. It expires after eight hours or a server restart. The native clients can continue to send a bearer token directly. Use a trusted network and HTTPS for access beyond the local machine.

### On a server (Docker)

The app also runs as a container on a small server that is always on, with the library on its disk, so that the Mac, the phone and any browser work on the same cards:

```bash
./scripts/deploy_nas.sh          # packs the source, builds the image on the NAS and starts it (port 8765)
```

Deployment updates the code by default. Only use `--sync-library` to replace the NAS library from a verified local backup. This stages and checks a separate copy, stops the backend briefly, compares the destination with its last sync, and switches directories atomically on Linux. A different nonempty library without a matching baseline requires manual reconciliation. The previous library stays at the printed staging path after a successful switch. Keep it until you have verified the new copy. A failed service start triggers a rollback.

The image carries SANE, and the container is on the host's network (`docker-compose.yml`), so the server itself finds the card scanner on Wi-Fi and drives its feeder: **Scan feeder** works from whichever device has the app open. `CARD_GRADING_SCANNER_IP` names the scanner where it is not found by asking around.

### Scanning does not wait for the models

The app does two things at a time, each in a lane of its own:

- **The scanner.** *Scan feeder*, a folder of scans and an upload from the phone bring cards in. That job ends as soon as the cards are cropped and in the library, and the next stack can go through at once.
- **Label & score.** Behind the scenes, every card that waits is measured (centring, corners, borders), read by the vision model, held against its set, priced, listed when it is to be set aside, and graded by the AI grader. It starts by itself when cards come in, takes the stack that was scanned last first, and lets the AI grading (the slowest step) give way to a stack that comes in meanwhile.

Cards that wait for a model server that does not answer are tried again by themselves (after a minute, then at growing pauses), also after the app was started again. The page and the apps say how many cards wait for what, and why. The tools of **Tools** run in the second lane too, one at a time.

### Web App Views

The top bar shows how many cards the library holds and what they are worth (a rescan is no further card), and a pill for everything that needs doing: *set aside*, *PSA queue*, *needs look*, *duplicates?*, *unread*.

At the top of every view an activity strip says what the app is doing: a **Scanner** row (how many cards have left the feeder, then what was added) and a **Label & score** row (the step that the cards are at and how far, or how many cards wait and why, with **Try now** / **Run now**). Each row has its own **Stop**.

- **Scan** — Pick a box and press **Scan feeder** (or import a folder under *More options*, where the scanner, the resolution, *Full scan area*, *Flip fronts*, *Second look* and *Fronts only* are). The button is only held back by another scan: the next stack can go in while the last one is being read. Under it the page says whether the card reader answers, with **Check again**, and **Label and score new cards automatically** switches the second lane's own start on and off. Below:
  - **Measure them again**, when cards were measured before the corners of the front were counted.
  - **Saved scans waiting to retry**: the pages of a load that was interrupted, so that the cards need not be fed again.
  - The AI expected gain and chance of profit use the same price for each outcome. Missing graded prices use the nearest available lower grade, then raw value. Grades below 6 also use raw value. Price coverage shows the probability assigned to grades with an exact price. When coverage is incomplete, the clients show the estimated gain and mark the profit chance as unknown.
- **Set aside**: the cards to pull from the stack, each with its place in it, and **All done**.
  - **Closer look**: the cards that grading could pay for and whose scans have not shown enough (see [Closer look](#closer-look)), with one button that scans the feeder at 600 dpi as a second look.
  - **Last stack**.
- **Cards** — Search by player, `#card_number`, team, position, year, maker, category, rarity or note; filter by box, by set and by state (*To set aside*, *PSA submit queue*, *Closer look*, *Marked to evaluate*, *Needs a look*, *Possible duplicates*, *Kept apart*, *Not read yet*, *Not identified*, *Looks like a 9 or 10*, *Not measured*, *Worth grading*, *Pays only in a top grade*, *On the watchlist*, *Has prices*, *Passed*, *Rescans* and more); sort by scan order, newest stack, value, gain from grading, player, year, grade, or centring (best or worst first). With the *PSA submit queue* filter a bar adds up the cards that are marked to be sent in (fees, ungraded value, graded value as each card is judged, and what is left) and exports them as a CSV.
- **Sets** — Set completion, extra copies, what the set is worth, card numbers that are not in the set, and the missing cards as a want list (copy or download CSV), with a filter into **Cards** for each.
- **Tools** — **Label & score** lists the four steps that every card goes through, in their order: **Measure**, **Read**, **Price**, **AI grade**. Each says what it does, how many cards are done and how many wait, and whether the model server that it needs answers; each has a button that runs it on the waiting cards and one that does all cards again (pressed twice). **Run everything now** runs them all, on the box picked at the top or on all boxes. Below it: **Model servers** (the card reader and the AI grader: address, model, whether they answer), **Grading rules** (the three amounts of the settings), **Price data** (SportsCardsPro / PriceCharting CSV import and API) and **Library** (backup).

Clicking a card opens its drawer: both sides (click for full resolution; turn by 90° or 180°, swap front and back), the **Centring** view that draws the measured borders on the front, **Triage** (*Evaluate*, *PSA Submit*, *Pass*), the four corners magnified with how many of the front's corners a scan showed, the centring balance against PSA's limits, the **Value & Profit Ladder**, the notices (set aside, what the scan says, what was read, worth grading or why nothing is said of it, closer look, prices), your own grade (keys `1`–`9`, `0` for 10, `←`/`→` to step), the card's details and prices to edit (a corrected identity is looked up in `prices.db` at once), re-measure, and delete.

Choose **Boundaries** in the drawer or press `B` to [inspect the physical edges](#inspecting-physical-edges). Press `F` to switch faces and `B` again to return to the card.

The server calculates the card's grade and what grading it earns from the measurements (`condition.py`, `prices.py`). The page and the native apps display the results.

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
- **Leading edge and second look** — On light feeder backing, extraction aims to keep 0.35 mm of backing where the page contains it. The app checks the start of the incoming page before cropping. If either face reaches the very start, it flags the pair for possible clipping. A wider crop cannot recover pixels the scanner never delivered. To cover the other end, use [Closer look](#closer-look) with the opposite long edge first.
- **Safe concurrency:** Catalogue writes use file and thread locking (`cards.csv.lock`) and atomic replacement, so scanning, background jobs, and browser edits work cleanly together.

### Scanner calibration

On the Mac, double-click [Calibrate Scanner.command](scripts/Calibrate%20Scanner.command) in Finder after the project setup. It opens the calibration panel on this computer. Leave Terminal open while using it. To stop the local app, press `Control-C` in Terminal. In the regular web app, choose **Scan → Scanner calibration**. Neither route changes the resolution, scan area, or grading settings used for ordinary stacks.

1. Use one inexpensive card with a distinctive photo. Put only that card in the feeder sideways. Pick a long edge and call it **A**. Remember which face is up. Select the Epson and press **Scan one test card**.
2. For **B**, turn the card 180° on the table, keeping the same face up. Put the opposite long edge in first. Press the button once more. The app checks the printed image against the first usable pass to catch a missed turn.
3. Repeat A and B at 600 dpi. These first four passes compare the two resolutions at the normal 110 × 100 mm area. If coverage is poor, repeat at full area. A full-area duplex pass at 600 dpi can exceed 200 MB.
4. The panel resumes the last test. To switch cards, select **New test card**. Select a completed pass to inspect or repeat it. The latest result for each setting and direction counts. Earlier captures remain available under **Saved pass**.

**Reading the results**

- Check the magnified strips on both pages. The margin is the fifth percentile of the backing depth across the leading edge, measured in millimetres. It describes visible backing. A zero does not tell you how much paper is missing.
- **Incoming backing (mm)** shows all four edges in the original feed direction. The leading edge entered first. The trailing measurement excludes white padding added after the card. A dash means there was too little evidence to measure that edge. Compare these measurements with the saved crop before adjusting scan settings.
- **At page start** means the incoming page already touches the card. Increasing the app's crop margin cannot create missing pixels. **Tight crop** means there was enough backing on the page and too little survived extraction. **Clear** describes this edge alone. Check the actual corner counts as well.
- A warning on either page causes grading to exclude the inferred leading edge on both faces. The panel shows each raw page independently and reports corner coverage under the normal grading rule. A pass has eight possible corners across two faces. Two directions provide 16 observations.
- Comparison requires two settings with usable passes in both directions. A candidate needs clear leading edges and at least one measurable corner on all four pages. The app compares the least complete page first, then total corner coverage, and reports ties. This measures coverage on the test card. Check several card designs before changing stack settings.

The launcher stores tests under `~/Pictures/Card Grading Tests/calibration/`. The regular app uses `<library>/calibration/`. Each pass has its own folder with untouched incoming TIFFs, saved JPEGs, edge strips and a JSON report. Interrupted captures stay on disk and cannot enter comparisons. Calibration does not import cards or run identification, pricing or grading jobs. The direct SANE client records available driver settings and elapsed times for receiving each page. These are host measurements. They cannot determine the instant the feeder sensor triggered.

#### Experimental FF-680W card driver

**Check the scanner without feeding a card**

With the private driver built, leave the feeder empty, connect the Epson over Wi-Fi or USB, and click **Refresh**. Select the scanner and click **Check scanner**. This works even when **Standard driver** is selected. It reads the selected FF-680W's capabilities, then asks for the front and back start positions, origin and supported ranges. The check neither scans nor changes saved settings. If the scanner declines the maintenance query, the panel still shows the capabilities it returned.

The positions are signed device codes. Zero is a reading. A dash means unavailable. These values alone cannot tell us how many milliseconds earlier the sensor can start. The overscan dimensions are nominal. Use the measured edges from a later test pass to see what the scanner actually captured.

Each check saves a separate JSON file in `<library>/calibration/hardware/`. **Download readings** includes the latest check and, when available, the first check that returned both start readings and ranges for the same scanner. The app uses a hash of the serial number to match readings across USB and Wi-Fi. Without a serial it keeps the files separate. The first complete check records the settings found at that time. It cannot establish factory defaults or restore settings.

**Compare test passes**

When ready to feed a card, choose **FF-680W card driver · experimental** under **Calibration driver**. Use a single inexpensive, distinctive card for all four 300 dpi passes.

1. Run **Card native** with edge A first, then turn the card 180° on the table and run edge B. This provides a baseline with the page dimensions reported by the scanner. The driver keeps the original scanner JPEG when available and adds no blank rows.
2. Run **Card overscan** with A and B in the same order. This requests the feeder's optional overscan mode using the same 110 × 100 mm window. If the scanner does not advertise support, the app stops before starting that pass. The scanner decides the amount of extra image area. A successful request alone does not prove that any extra border was captured.
3. Compare the incoming edge strips and visible corners on both faces. If needed, repeat at 600 dpi. **Scan details and timing** shows whether the scanner advertised overscan and whether the driver requested it. The same card's results remain available when switching drivers.
4. If **Feed speed for test passes** appears, start with **Device default**. Repeat the same A and B passes at an advertised speed. The driver checks support again before feeding. Results stay separate by speed, resolution and overscan setting. The menu only controls the request for these test passes.

This experiment runs only for individual calibration passes. The regular stack workflow, system scanner drivers, firmware and NAS service are unchanged. Keep only one card in the feeder. Select **Standard driver** to return to the standard tests.

To build or rebuild on a new Mac, install the Xcode command line tools, Homebrew `pkgconf`, `jpeg-turbo` and `libusb`, and the usual SANE package for device discovery. From the project root, run

```sh
.venv/bin/python drivers/ff680w/build.py
.venv/bin/python -m pytest -q tests/test_card_driver.py tests/test_calibration.py
```

The [build script](drivers/ff680w/build.py) verifies the SANE 1.4.0 source archive by SHA-256 and applies a [patch](drivers/ff680w/epsonds-card.patch) with a [read-only inspection function](drivers/ff680w/card-inspect.h) to the GPL-2.0-only `epsonds` backend. It builds only the private module at `src/card_grading/_epsonds_card_v1.so`. The binary stays local and can be removed with the app closed. Rebuild after updating the driver sources. Tests use generated images and a loopback scanner simulator. They do not measure the physical feeder.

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
- A card that the checklist cannot place by itself is held against the set of its stack. Older cards print no year and name the maker by its initials (`T.C.G.`), and a card of rookie stars, league leaders, a team or a checklist has no one player to find its set by. When four in five of the cards of its feeder load that have a code are of one set, such a card is that set's card of its number, provided that the set's list agrees with what was read.
- Flags watchlist matches (`watchlist.csv`, seeded with notable players on first run). Manual edits in the web app set `read_by = hand` so future `--redo` runs preserve your corrections.
- In the app, the reader's address and model are settings of the library (**Tools → Model servers**). Before a job reads, the reader is asked whether it is there (`/v1/models`, two seconds): when it is not, nothing is sent to it, the checking and pricing are done all the same, and the job says how many cards were left unread. They wait, and are read by themselves once the reader answers again.

## Condition & Centring Estimation

A card gets a `scan_grade`: the highest PSA grade that nothing measured on its scans rules out.
- **Centring:** Front and back borders measured across plain white/cream borders, two-tone **1975 Topps / 1975 Topps Mini** borders (calibrated to the asymmetric white inner frame), and dark **1971 Topps** black borders. Evaluated against PSA centring limits (60/40 for 10, 65/35 for 9, 70/30 for 8, 75/25 for 7).
- **Corners & border marks:** Corner wear (in millimetres) and border discolouration/chipping (white/cream, two-tone colour, and black borders with exposed tan cardboard).
- **Corner visibility** depends on both physical edges next to each tip. A sloping edge can leave one corner visible and the other outside the scan. The measurement uses the original scan and excludes any leading edge flagged as cut off. If the printed border cannot be measured, visible corner wear can still limit the grade to 8 or below. A clean-looking tip alone cannot earn a high grade.
- **Only what was seen is graded.** `corners_seen` says how many of the front's four corners a scan showed. A 10 takes all four, at 500 dpi or more; with one to three seen, or a coarser scan, the card is a 9 at most. With no corner of the front measured the card has no grade and says *not measured*, unless something that was measured (a worn corner of the back, say) already limits it to an 8 or lower: such a limit stands.
- Scans cannot see surface gloss or hairline scratches: use `scan_grade` to find the sharpest candidates in a box, then look at those cards in hand before sending them in.

### Inspecting physical edges

Open a card in the web app and choose **Boundaries**. The green lines trace the physical edges where the scan shows enough backing. Gaps indicate missing or inconsistent evidence. Green circles show where the two fitted edges meet. Each magnified corner reports estimated wear in millimetres. An amber diamond sits at the image frame when a corner could not be measured. Select the corner for the reason, or select the whole scan to zoom and pan. **Hide guides** reveals the pixels underneath.

Viewing a face leaves the library unchanged. The saved condition may combine several scans. A feed-edge warning applies to the pair, so the app infers the affected edge on each face and excludes its two corners as a precaution. The warning alone cannot establish why the edge is missing.

For a standard or Mini scan with saturated borders, an extra check looks for narrow strips of backing tinted by nearby ink. It samples the local ink colour separately along each edge. Only previously unmeasured corners with evidence on both sides qualify. The workbench identifies those candidates with **Color transition check**. Support is the percentage of samples that agree with the fitted outline. Local support reports the weaker of the two edges beside a corner. Neither percentage predicts a grade.

### Reviewing corners and straightening scans

In **Cards**, open a card, select **Boundaries** (shortcut **B**), choose the front or back, then open **Boundary workbench**.

1. Toggle **Edges** for the physical outline or **Print frame** for an estimate of the printed picture frame when all four borders are measurable. **Surface contrast** changes only the display. **Original** hides the guides and rotation.
2. Pick a corner to zoom. Drag the gold mark to where the straight portions of the two edges would intersect. Arrow keys adjust it one source pixel at a time, or five with Shift. **Use detected** accepts the green point. **Not visible** records that a tip cannot be located. **Clear** leaves it unreviewed.
3. **Save review** stores the marks in original image coordinates in `boundary-reviews/` inside the library. Each JSON file is keyed by card, side and the scan's SHA-256 digest. A replacement image cannot inherit an old review. The drawer compares saved tips with current detections in pixels. Saving does not change the image, catalogue, grade or model.
4. **Auto** applies the suggested correction to the preview. To adjust it, enter an angle from −10° to +10° (positive clockwise) or mark two adjacent corners and choose **From marks**. **Download straightened PNG** keeps the full image on an expanded canvas without guides or contrast effects. The angle control affects the preview and export only.

On import, the app checks even card-sized images for tilt. For rotations from 0.18° through 8°, the four outer edges must agree, the dimensions must fit a card, and at least three pixels of surrounding backing must fit in the source. The correction is a rigid rotation at the original scale. Larger feeder pages use the existing page extraction step. The same four-edge check can level a stored face for centring and condition measurements, with guides mapped back onto the original. A clipped feed edge is excluded. When the angle is reliable but there is too little margin to crop, the workbench offers a full-image preview only. Use the drawer's quarter-turn controls for a sideways or upside-down image.

### Images sent to the AI grader

The client first checks for tilt using all four sides. For ordinary trimming it looks for neutral scanner backing within the outer 5% of the short dimension on each face. It trims supported edges and keeps uncertain sides. This happens before resizing and JPEG encoding. The client sends a copy and keeps the original pixels available for condition measurements. Existing measurements and scores stay in the catalogue until the card is measured or graded again.

### Closer look

The **Closer look** list identifies cards that could be worth grading and have fewer than four front corners measured or no scan at 500 dpi or above. Find them by box and stack position, load the other long edge first, and press **Scan feeder at 600 dpi as a second look**. The app joins each rescan to its first scan and measures the two together. A card leaves the list once the scans show all four front corners and meet the resolution requirement, or rule the grade out. The *Second look* checkbox under *More options* does the same at the resolution you choose.

## Pricing & Grading Decisions

```bash
card-grading-prices --library ./my_cards
card-grading-prices --library ./my_cards --import_csv ~/Downloads/price-guide.csv --sport baseball
card-grading-prices --library ./my_cards --api                 # uses PRICECHARTING_TOKEN
card-grading-prices --library ./my_cards --db_stats
```

- Backed by a local SQLite database (`my_cards/prices.db`) that stays synchronized with `price_guide.csv` and `checklist.csv` while preserving imported SportsCardsPro/PriceCharting rows when CSVs are edited.
- Prices are ungraded and **PSA 6** to **PSA 10**. Hand-entered prices in the web app are marked `entered by hand` and kept across price look-ups unless you ask for them to be replaced.
- A grade 9 price that is more than 10 times what is usual in its set, as a multiple of the ungraded price, is not applied to the card, nor the PSA 10 price with it: one freak sale of a common card would otherwise make every copy look worth grading. The guide keeps its line, and the card's price note gives the figures.
- A card is **worth grading** when its price in the grade that it is judged by (a PSA 9 at most, an 8 for a card of before 1980, and lower when its scans rule that out), less its ungraded price and the grading fee, is at least the least gain that you set. A card that only pays in a higher grade is a **long shot** (*Pays only in a top grade*). When a card has prices and nothing can be said (the guide has no PSA 8 price for a card of before 1980, for example), the card says why.
- **Set aside** names the cards to keep out of the storage boxes: by what they sell for as they are (`keep_value`), by what grading earns, by a dear variation, or by the watchlist.

## Settings

A library keeps its settings in `<library>/settings.json`; the app's **Scan** and **Tools** tabs change them.

| Setting | Default | Meaning |
| --- | --- | --- |
| `fee` | `25` | What grading one card costs ($) |
| `min_gain` | `50` | The least that grading has to earn for a card to be worth grading ($) |
| `keep_value` | `5` | A card is set aside when it sells for at least this as it is ($) |
| `auto` | `true` | Label and score cards by itself: read the cards that are not read yet (of every box), check them against their sets, price them and have the AI grader grade them. Without it a scan only measures its cards, and the rest waits for **Run everything now** |
| `notify` | `true` | Notify on the Mac that runs the app when there are cards to set aside (a server that is no Mac cannot) |
| `reader_url` | the app's `--url` (`http://localhost:8001`) | Address of the model server that reads the cards; several, separated by commas, share the work |
| `reader_model` | `card-reader` | The model that the server offers |
| `grader_url` | the app's `--grader-url` | Address of the AI grader (the ConvNeXt-V2 model that gives a card its odds of every PSA grade) |

## Catalogue Schema (`cards.csv`)

| Column(s) | Description |
| --- | --- |
| `card_id`, `batch`, `position` | Unique scan ID (`box01-0042`), box/batch name, and sequence position |
| `front_file`, `back_file`, `dpi`, `scanned_at`, `card_size` | Relative image paths, scan DPI, timestamp, and `standard` / `mini` size |
| `sides`, `status`, `note` | Front/back check (`checked` / `by hand`), `ok` / `needs_review`, and scan notes |
| `fingerprint`, `same_as`, `duplicate`, `second_look` | Visual duplicate detection, rescan/copy decision, and second-look pairing state |
| `year`, `brand`, `card_number`, `player`, `card_code` | Canonical card identity |
| `team`, `player_position`, `identify_note`, `read_by`, `alert` | Normalized team/position, what could not be read, `hand` override flag, watchlist alerts |
| `centering_left_right`, `centering_top_bottom`, `centering_worst` | Front border ratios (e.g. `45/55`) and worst side percentage |
| `condition_grade`, `condition_note`, `corner_wear`, `border_marks` | The grade that corners and border allow (empty when the front's corners were not measured), what limits it, the most worn corner (mm), border marks |
| `corners_seen`, `scan_grade` | How many of the front's four corners a scan showed (`0`–`4`; empty when not measured), and the grade that centring and condition allow together |
| `price_ungraded`, `price_psa6` … `price_psa10`, `price_dearest` | Prices as applied to the card, and what its dearest variation sells for ungraded |
| `price_product`, `price_note`, `priced_at` | Where the prices are from, why a price is missing or was left out, and the date |
| `own_grade`, `value`, `rarity`, `category` | Your own grade, value and tags |
| `kept_apart`, `triage` | `yes` once a card to set aside was pulled; your decision about a card (`evaluate`, `submit`, `pass`) |

## Development

The two PSA dataset builders share `scripts/slab_crop.py` and `scripts/extract_card_cv_features.py`. Keep both modules alongside the builders when copying scripts to a training machine. For raw slab photos the builders locate each label independently, check the card outline on both faces and skip uncertain or mismatched pairs before making corner views. The multisource builder still reuses existing six-view Collector Crypt exports as supplied. Rebuild from raw photos to apply the new boundary checks to those cards.

```bash
ruff check .
pytest
swift test --package-path apple  # on macOS
```

To look at the app in every state without a scanner or a model server, and without touching a real library:

```bash
python scripts/pretend_server.py --clone /tmp/pretend_cards --port 8770   # a copy of ./my_cards, pretend scanner and models
python scripts/page_shot.py "http://localhost:8770/#tools" tools.png --width 390 --full   # the page at phone width
```

`<clone>/pretend.json` switches the pretend card reader and AI grader on and off and sets how long a scan and a read take, while the app runs.

## Project Layout

```text
pyproject.toml              package metadata, dependencies, CLI entry points, and lint/test config
src/card_grading/
  app.py                    local HTTP server, library API, background jobs, and what a card is sent with
  app_static/index.html     single-page browser UI (Scan, Cards, Sets, Tools)
  capture.py                SANE duplex scanning, FastFoto/folder import, sleeve/edge extraction, failed-scan rescue
  sane_client.py            direct libsane client and Epson Wi-Fi scanner discovery, for where scanimage cannot reach the scanner
  scans.py                  card contour detection, perspective cropping, size classification, flatbed splitting
  boundary.py               scanner margin removal, tilt estimation and rigid alignment
  boundary_reviews.py       per-image corner references and comparisons in source pixels
  centering.py              front/back border centring (plain, 1975 two-tone, 1971 dark borders)
  condition.py              corner wear, border marks and how many corners were seen (single and multi-scan)
  identify.py               OpenAI-compatible VLM card reader, reader check, orientation detection, watchlist matching
  sets.py                   set checklists, identity verification, set completion and want lists
  pricedb.py                SQLite price/checklist store and SportsCardsPro / PriceCharting CSV & API sync
  prices.py                 price lookup, and the one answer to "is it worth grading": judged grade, long shot, set aside
  duplicates.py             perceptual duplicate detection and second-look scan pairing
  backup.py                 incremental library backup with catalogue snapshots
  assess.py                 standalone CLI to measure centring for a folder of card images
  psa_api.py, scraping.py, cropping.py, augmentation.py, data.py, training.py
                            modules of the original capstone project (grade prediction from scraped images); the app does not use them
tests/                      unit and integration tests (conftest.py keeps every test away from the card readers)
apple/                      native SwiftUI macOS & iOS app (Package.swift, CardGrading.xcodeproj, CardGradingKit, build scripts)
notebooks/                  archived exploratory notebooks from the original capstone project
scripts/                    archived experiment scripts from the original capstone project
testing_data_folder/        archived sample images from the original capstone project
```
