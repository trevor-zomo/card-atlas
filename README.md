# CardAtlas

**Scan. Grade. Organize. Collect.**

CardAtlas is a local-first sports card collection manager for the web, Mac, iPhone and iPad. Photograph a card or scan a stack with a duplex scanner such as the Epson FastFoto FF-680W. Identify cards, compare condition and prices, track each physical copy and plan grading submissions.

## Project origins

CardAtlas began as a fork of [Brian Miller and Sean Wendlandt’s baseball card grading capstone](https://github.com/BrianMillerS/trading_card_grading_capstone). Their project used convolutional neural networks to estimate grades from card images. We thank them for the original research, code and notebooks.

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

Direct USB scanning uses SANE's `scanimage` (`brew install sane-backends` on macOS, or `sane-backends` on Linux). You can also use photos or import an existing folder of scans without `scanimage`.

## Quick Start

### Try one card in a browser

1. Run `card-grading-app --library ./my_cards` and open **Add cards**. An empty library starts there.
2. Keep **box01** or enter a name such as **1981-Fleer**. Use letters, digits, single dots, dashes and underscores. Start with a letter or digit.
3. Select **Photos** and choose a JPG or PNG of the front. Keep the edges and all four corners visible. Choose **Add back** to attach a back. Each selected photo starts a separate card unless you use **Pair fronts and backs**. Check the preview before saving.
4. Select **Add 1 card**, then **View card**. Check the scans and magnify a corner. **Add details** lets you enter the player, year, maker and card number by hand. **Edit** opens the same fields on an identified card. Changes save when you leave each field.
5. Find it again in **Cards**. For example, `#58` matches the exact card number and `Ryan #58` adds a player search.

Photos stay in the browser until you choose to add them. The connected library checks the selection before saving it. If it flags a photo, replace that side or choose **Add anyway**. A browser selection can contain up to 40 cards and 37 MB of images. If the connection drops, retry the same selection in the same tab. The server recognizes the upload ID and avoids adding the same cards twice. Closing or reloading the page clears the selection.

### Native Mac & iOS Apps (`apple/`)

A native multiplatform SwiftUI app for **macOS 14+** and **iOS / iPadOS 17+** lives under `apple/`:

- **Mac App (`CardAtlas.app`):**
  ```bash
  ./apple/scripts/build_macos_app.sh
  open apple/build/CardAtlas.app
  ```
  The Mac defaults to a network server. Open **Tools → Server** to enter its address or choose **This Mac** to run the local engine. **Add cards** offers a photo, a folder of scans and a connected feeder. For a single image, choose **Add from a card photo**, check the image in Card Show Mode and select **Add to Library**. For a folder, choose or drop one folder, check the path and pairing order and confirm the import. Dropping one image never selects the rest of its folder.

  For a Mac folder going to a remote library, update the server first. The app sends scanner files with their pairing order so the server can check for skipped sides and use calibrated size when resolution is reliable. Use **Add from a card photo** for camera images. The app keeps your chosen copy when you open this action from a prepared rescan.

- **iPhone & iPad App (`apple/CardGrading.xcodeproj`):**
  1. Install Xcode from the Mac App Store (if not installed yet) and open `apple/CardGrading.xcodeproj`.
  2. Select the **`CardGrading-iOS`** scheme, pick your iPhone, iPad, or Simulator, set your Signing Team in *Signing & Capabilities*, and press **Run (`⌘R`)**.
  3. Tap the connection status or **Connect** to choose a server. Select a discovered Mac or enter a network address and the server's access token if required.
  4. Open **Add cards → Camera or Photos**. Choose **Photograph front and back**. Hold the phone parallel to the card against a plain background with all four edges visible. A steady outline means the framing looks good. If you see **Possible glare**, move the light to one side. You can still use the shutter.
  5. Check the still photo for blur, glare and missing corners. Choose **Retake** or **Use front and take back**. Flip the same card over. Its front stays visible while you photograph the back. **Add back later** keeps the accepted front in this draft. Choose **Save** to keep the draft on the device.
  6. For separate front photos, use **Fronts only** or choose fronts from Photos and attach backs to individual cards. **Scan several pages** expects alternating fronts and backs unless **Fronts only** is on. Check each pair before saving.

  **At a card show or while the Mac is asleep**, the iPhone can use saved set lists and keep photos until you reconnect.

  - **It suggests a match from saved set lists.** When the Mac is in reach the app fetches the lists of your sets with their prices (`GET /api/guide`: every card of `checklist.csv` with its number, name and the prices the library would give it) and keeps them on the phone; it fetches them again only when `/api/state` names another `guide_version`. *Tools → Set Lists for Card Shows* says how many cards they hold and when they were fetched. **Card Show Mode** reads the text on a photographed card and finds the card in those lists: name, set, number, ungraded and PSA 8/9/10 prices, the dearest variation where there are several, and whether you have it or it is on a missing list.
    A photo seldom says everything, and the app does not pretend that it does. The front of most of these cards has the name and the team, and neither the year nor the number, and the same player is in up to thirteen sets: the app then shows every set that has the name, the best first, for you to tap the right one. What narrows it down: **Looking through** (the set of the box in front of you), how much the photo looks like your own cards of a set, and above all **Add a Photo of the Back**. Only the card number together with the name is called *sure*. 1975 Topps and 1975 Topps Mini are always shown together: they differ only in size, which a photo does not show.
  - **It saves new captures on the device.** Open **Add cards → Check uploads** to see each capture, its box and destination. The app uploads the oldest eligible capture first when that library reconnects. It keeps a failed capture with its error. Choose **Upload now** to retry. Each part has a stable upload ID so you can retry a lost response without creating another copy.
  - **Changing libraries leaves pending captures in place.** For an ordinary capture with a different or unknown destination, choose **Send to…** and check the library and box before confirming. A targeted rescan stays with the original physical copy. Reconnect to its original library. Changing the library label, folder, mount or server address can change the identity the app checks.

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

- **The scanner.** *Scan feeder*, a folder of scans and photo uploads bring cards in. That job ends as soon as the cards are cropped and in the library, and the next stack can go through at once.
- **Label & score.** Behind the scenes, every card that waits is measured (centring, corners, borders), read by the vision model, held against its set, priced, listed when it is to be set aside, and graded by the AI grader. It starts by itself when cards come in, takes the stack that was scanned last first, and lets the AI grading (the slowest step) give way to a stack that comes in meanwhile.

Cards that wait for a model server that does not answer are tried again by themselves (after a minute, then at growing pauses), also after the app was started again. The page and the apps say how many cards wait for what, and why. The tools of **Tools** run in the second lane too, one at a time.

### Continue where you left off

Open **Home** in a browser or **Discover** on Mac, iPhone or iPad. Check the library name and host above the next card. The local engine says **Mac** and the supplied Docker setup says **NAS**. Set `CARD_LIBRARY_LABEL` to distinguish other servers. Update the server that hosts your cards to enable the new controls on connected devices.

Choose **Continue reviewing** to resume a paused check or start with the highest priority card. The **Review inbox** counts each copy once. A scan conflict takes priority over an identity suggestion. When you finish one check, the same card can return for a different decision. **See list** lets you work on a single group. **Review later** saves a card for another pass. **Pause** remembers your place, including the group or import, on other devices connected to this library. Grading opportunities are optional and have their own count.

#### Finish a stack

1. After adding cards, open **Latest import**. **All imports** opens older stacks, including separate scans into the same box. The summary tracks measuring, identification, local prices and AI grading as they finish. You can review the cards while processing continues.
2. Choose **Continue reviewing** in the summary to stay within that import. Check the printed details on both sides before confirming a suggested name. **Check details** lets you correct it. For conflicting scans, compare the images against the physical card and use **Verify identity** or repair the scans first.
3. Compare possible duplicates side by side. Choose **Separate copy** if you have both physical cards. Choose **Same card** and confirm the rescan if you scanned one card twice. If several originals match, compare them and choose the exact copy. The next check opens automatically. **Undo** brings the previous comparison back.
4. Return to **Import summary** to see the cards added, value, set-aside count and remaining checks. Value uses current prices for the copies kept from this import. A linked rescan adds no second copy or value. **Review complete** means you have no open checks for that import. Automatic grading can still be running.

#### Quick Review

Open **Quick Review** from Home, Tools or an import summary. Choose up to 10, 25 or 50 cards. Only clear checklist suggestions with both scans are eligible. The app shows the name, number and local raw quote and preloads the next few pairs. With Tesseract installed on the library computer, it can also outline and enlarge printed text it locates on the scans. Read the full scans when a highlight is unavailable.

- **Mark match** or **M** marks one identity. **Later** or **L** saves it for a separate review. Use the arrow keys to browse. On a phone, swipe right to mark or left for later. Tap either scan to enlarge it.
- **Pause** keeps one shared group for this library. A second device can continue it. **Review** shows each choice before saving. Change a mark or leave a card unmarked to keep it in the inbox.
- Confirm once to apply just the marked choices and look up local prices for confirmed names. A changed scan or suggestion must be checked again. **Undo this group** reverses the batch. Use **Review inbox** for uncertain matches, conflicts and missing sides.

#### Find and pull cards

Under **Find & organize**, open **Find a card** or **Boxes & binders**. Until you record a move, each card uses its original box and position in scan order. **Find this card** shows both faces, its current location and nearby cards. When several copies have measurements, compare the estimated grade limits and any ties. A scan can miss damage. Inspect the actual card before deciding which copy to submit.

- **Move cards** records a box, row and divider or a binder and page. Enter a starting slot to number the selection consecutively. Moving preserves the original scan history. **Use scan order** restores the default location.
- **Pull list** puts each copy in storage order once, even if it needs a review, rescan and PSA submission. Filter by reason, location or status. Use **Set aside** for cards to separate, or choose **Add to pull list** on an individual card to include it in **My picks**.
- Choose **Walk through box** and **Mark pulled** as you go. **Return cards** helps you put the cards back. Pull and return status is shared across devices. Print the filtered pull sheet or storage labels from the browser, or use the PDF controls in the Apple app.

Choose **Pull & review** during a walk, or **Check in hand** during returns. Compare a duplicate, verify the identity, repair the scans, prepare a rescan or inspect that copy for grading. **Next card** and **Review later** keep the current card on the return list. **Return & continue** records that you put it back. Filters and display order never determine which backs can be exchanged.

#### Guided cleanup

Open **Guided cleanup** from Tools for a shorter pass focused on scan pairs, uncertain identities and urgent rescans. Review the counts and choose **Start cleanup**. Each physical copy has one place in the list. If it needs several checks, you can see it again after the first decision.

1. **Check the scan pair** against the physical card. The captions are text read from the images and can be wrong. **Compare with the checklist** shows a possible match when a printed name or number points to one entry in the common set for that box. Nothing is selected for you. Choose **Compare and repair** to inspect neighboring scans or correct a side. Choose **Verify identity** only after checking both faces.
2. **Check details** against the printed name, set, year and number. Confirm a suggestion or edit it. After a decision, **Undo** restores the previous details and brings the check back.
3. **Start rescan** only when you have that exact copy in hand. Compare the proposed result with the original before changing a protected measurement.

**Pause** leaves this pass available on every device connected to the same library. **Skip for now** keeps a check open. **Revisit** returns skipped cards to the pass. **Finish cleanup** closes the pass once you reach the end. Any remaining checks and newly flagged cards are included next time. If another device has moved on, reload before acting.

#### Activity and recovery

Open **Activity** from the dashboard or a card. Choose a change to compare the previous and saved values. **Undo change** can reverse an identity decision and its price lookup, a card edit, a copy decision, a rotation or a repair. An exchange restores both cards together. Under **Deleted cards**, choose **Restore card** to recover the entry, its scans and its saved review state. For a measurement run, choose **Review measurements** to use that review’s undo controls. An import records which cards came in. On the web, choose **Cards → Select** to delete a group together. **Select shown** includes the loaded cards that match the current filters. Check the count before confirming. One **Undo** restores the group, including scans and review state.

If another device saved first, compare your draft with the saved values before choosing **Keep saved values** or **Apply my edits**. Undo checks the cards, scans and related decisions again. Undo newer edits to the affected cards first. If the same address begins serving a different library, a browser tab with work in progress keeps the original draft. Reconnect to the original library and retry, or open the other library in a separate tab. History begins when the updated server starts recording changes. Keep the entire library in backups, including `cards.db`, which holds history and the original image data needed for recovery.

#### Scan repair

1. Choose **Compare scans** for conflicts, or open **Scan repair** from a card or Tools and search by name or card ID. Enlarge either side and compare the printed name and number with the physical card. A reader can misinterpret a team checklist or a multi-player card.
2. If the scans are correct, use **Review identity** to check the reading. When entering details on a flagged card, choose **Review both scans**. Your typed identity carries into review. Confirm that both sides belong to the same physical card before saving. For one bad photo, replace just that side or retake it with the iPhone camera. If two cards from the same load have their fronts or backs crossed, use **Nearby scans** to exchange that side. Preview both results and verify them against the cards in hand before saving.
3. The app remeasures the affected cards and uses Apple Vision or the library reader to suggest identities. If a fresh read is unavailable, open **Identify cards** to read the new scans later. Hand-entered identities and prices stay in place. Confirm a new suggestion to apply it and look up its local price.

For a possible exchange or a shifted run of backs, **Preview repair** compares the original and proposed sides with each printed number. Suggestions use the original scan load and the local checklist. A missing page may require a new photograph of the unmatched back. If the readings allow multiple explanations, compare the nearby cards in hand. The app will not guess which back to move.

Check every proposed pair against its physical copy to enable Save. Confirming the repair keeps the original images, remeasures the affected copies and prepares new readings and local quotes where available. One **Undo repair** restores the whole group.

#### Check scans before adding

Review warnings for blur, glare, clipped edges, missing corners, possible duplicates and mismatched sides. A duplicate may be another physical copy. Offline, the Apple apps can check the photos and repeated images in the selection. Comparing with the library requires a connection.

A flagged folder or feeder load pauses before adding any cards. **Later** leaves it paused. Choose **Review scans** to return, then add the load or choose **Stop before adding**. Folder files stay in place and feeder pages are saved for retry. If a prepared feeder rescan fails before capturing a page, try it again with the same card or cancel the rescan. If the scanner saved pages, retry those pages from **Add cards**. You cannot discard them while the retry is running. A saved card’s **Dismiss quality reminder** action can be undone in Activity. Missing sides and pair conflicts stay open for review.

### Web App Views

**Home** shows the collection total and how many cards have a value. Rescans count once. The activity strip tracks imports separately from measurement, identification and grading. You can add another group while the previous one is being processed.

- **Add cards** accepts **Photos**, **Scanner** or **Folder**. The box name applies to all three. Scan a stack long edge first. **Scanner settings** contains resolution and feed options. Calibration is available under **Scanner**. **Folder** expects a path on the computer running the library. Use **Fronts only** for separate fronts, or pair `card.jpg` with `card_b.jpg` for FastFoto. Otherwise scans are paired in filename order.
- **Automatically identify and grade cards** controls the background reader, pricing and AI grading. New cards are still measured when it is off. If a model is offline, the scans are saved and you can enter details yourself. **Recently added**, **Set aside**, **Closer look** and saved scans that need a retry appear on this tab when relevant.
- **Cards** supports exact `#number` searches, ordinary text search, box and set filters, grade and condition filters, and sorting. On small screens, open **Filters** for box, filter and sort. Use the PSA queue to see estimated fees and proceeds and export a CSV.
- **Sets** lets you search by year or maker and sort by cards owned, completion, value or year. Choose **Cards** to see the set, **Duplicates** for extra copies or **Check numbers** for entries outside the checklist. Under **Missing**, filter by player or exact number such as `#58A`. Copy or export just the matches.
- **Tools → Label & score** runs **Measure**, **Read**, **Price** and **AI grade**. Select a box before **Run all steps**, a measurement preview or a price lookup. **Look up prices** preserves hand-entered values. **Replace hand-entered prices too** asks you to confirm the scope. Check the box name carefully. With **All boxes** selected, the action covers the entire library. Automatic processing is a library-wide setting.

Clicking a card opens its drawer: both sides (click for full resolution; turn by 90° or 180°, swap front and back), the **Centring** view that draws the measured borders on the front, **Triage** (*Evaluate*, *PSA Submit*, *Pass*), the four corners magnified with how many of the front's corners a scan showed, the centring balance against PSA's limits, the **Value & Profit Ladder**, the notices (set aside, what the scan says, what was read, worth grading or why nothing is said of it, closer look, prices), your own grade (keys `1`–`9`, `0` for 10, `←`/`→` to step), the card's details and prices to edit (a corrected identity is looked up in `prices.db` at once), re-measure, and delete.

Choose **Boundaries** in the drawer or press `B` to [inspect the physical edges](#inspecting-physical-edges). Press `F` to switch faces and `B` again to return to the card.

Expected gain and profit chance use the same price for each outcome. Missing graded prices use the nearest available lower grade, then raw value. Grades below 6 also use raw value. Price coverage shows the probability assigned to grades with an exact price. With incomplete coverage, the apps still show estimated gain and mark the chance of profit as unknown.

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
- **Incoming edge shading** measures a light, plain front border on the incoming TIFF when the leading edge has enough backing. Use the same distinctive card and setting for A and B. Turn it 180° between passes while keeping the same face up. Check whether a dark band repeats on the same page edge or moves with the card. Both opposite edges must be visible and clear of competing bands. The report records the midpoint of the fitted edge in page pixels and any shift along the perpendicular axis. Large shifts weaken the case for a fixed scanner position. This check leaves the coverage ranking unchanged.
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

### Grading center

Open **Grading center** from Home, Tools or a card. **Cards** starts with grading opportunities when available. Choose **All copies** to search the entire collection. Compare the measured limits and the reasons behind them. Ties and incomplete comparisons need your judgment. A higher limit alone cannot establish a likely grade.

1. Check the suggested next step for the copy. Correct mismatched scans or an uncertain identity first. Measure existing scans before rescanning when enough detail is available. Under **In-hand inspection**, tilt both sides under light and record corners, edges, surface, scratches, creases and gloss. Save partial checks or a note to continue later.
2. Compare the local raw price with PSA 6 through 10. **Net** deducts grading costs. **Vs. raw** also deducts the raw price. Break-even and gain-target grades use available quotes within the measured limit. A dash means the value is unknown. Estimates use your entered grade or the supported AI distribution.
3. Open **Draft** and enter a total budget, round-trip shipping and insurance. The library settings supply the per-card fee and gain target. Add copies yourself or review suggested copies that fit the budget. Shipping and insurance are divided across the exact selected copies, down to the cent. An incomplete check, changed copy, insufficient gain or budget overrun blocks confirmation.
4. Review the copies and total before adding them to the **PSA queue**. This updates a local shortlist only. **Undo** reverses the queue change. Record actual submissions separately.
5. **Returns** compares each recorded result with the prediction frozen at submission. The app flags repeated high or low estimates from the same model and keeps unscored returns separate from exact matches.

### Recording a PSA submission

Open **Cards → Card history** on the web or in the Apple app. Use **Record PSA submission** when the exact copy has been sent. The app saves the current estimate, model, scan measurements and image hashes and removes the card from the shortlist. It makes no request to PSA. Once the card returns, use **Record returned grade** and check the certificate and grade against the holder or PSA grade report. The comparison uses the saved estimate even if you have since reassessed the card.

The web filters **At PSA** and **Returned from PSA** show the latest status. On Apple devices the submission queue also lists cards at PSA. Keep the library database with your scans when making a backup. A CSV export omits the permanent IDs and grading history. See the [private research guide](docs/research.md) for the scanner pilot, evidence checks and marketplace data restrictions.

### Grade confidence and rescanning

**Cards → open a card** shows the original scan, the source of the displayed number and a comparison of raw, PSA 8, 9 and 10 prices. A dash means the price is unavailable. **All prices** shows the rest of the price ladder and the grading fee. **My own grade** takes priority in the comparison. Clear it to return to the AI estimate or scan limit. **PSA queue** adds the card to a shortlist. It does not send a submission.

Choose **Why?** to compare the model prediction with the measured scan limit. When all ten probabilities are available, the range is the shortest consecutive set of grades that includes the prediction and accounts for at least 80% of the model probability. This describes the model's uncertainty. Actual grades can fall outside it. The model does not report individual deductions.

Findings describe one capture, while a saved limit can combine linked scans. The app flags any difference between the two.

#### Preview and undo measurements

Use **Measure scans** on a card or **Preview** in Tools to check the saved images. The older-measurements notice selects only cards that still need the current corner and edge checks. It skips cards already waiting for a new scan. The preview uses no scanner and leaves saved measurements in place.

Open **Tools → Measurement history** to return to a review. Each changed card shows its earlier and proposed scan limits, the finding, confidence and how many corners were visible on each face. **Apply** saves a proposal. **Keep current** dismisses it. When a new reading loses important evidence, the app marks it **Protected** and adds it to the pull list. Protected changes cannot be applied, even in a batch.

Use **Undo** on an individual saved change or undo all saved changes in that review. Clear search and status filters to see the whole-batch actions. The app checks the scans and measurements again before saving or undoing any selection. If another edit changed the evidence, preview again. Your personal grade, AI estimate, prices and triage stay in place. The library stores review history and pull marks in `cards.db`. Keep the database in your backup alongside the images.

Choose **Findings** to see where the scan checks found something worth inspecting. Select a number or a row to magnify the original pixels. Use **Hide guide** to check the spot unobstructed. **Limits grade** identifies measurements that set the scan limit. Several measurements can tie. A possible crease, scratch or print detail calls for a check in hand and does not automatically lower the limit.

Use **Your assessment** to confirm a finding or label what you see. **Unreviewed** clears the label. Reviews are saved in the library's `finding-reviews/` folder by card, side, image digest and finding. They leave the JPEGs, machine grades and training labels unchanged. If another reviewer saved first, reload the findings before deciding again.

#### Identify cards

Open **Identify cards** from Home or Tools to review cards that still need an identity. Choose a box or work through the whole library. **Unread** contains new scans. **Read missing** uses the connected reader, and the Apple apps can also read on the device with Apple Vision. Each reading in this workspace is a draft. Reopening the library keeps the drafts and your **Review later** list. Automatic reads skip pending drafts and hand-entered identities.

Check both scans against the player or title and the printed number. The candidates explain which clues matched and show a local ungraded price when available. The common set in the box helps rank the choices. A measured Mini or standard size requires both calibrated scans. A camera photo alone cannot decide between them.

Use **Suggestions** to work through readings without warnings. **Check details** includes uncertain names, checklists and multi-player titles. **Conflicts** lists disagreements separately so a card counts once. If the front and back name different players, pull the physical card and compare it with both images. Leave it in **Review later** if you cannot verify the pair.

Choose **Confirm** to save the identity, update its local price and move on. Bulk price updates leave pending drafts and cards in **Review later** alone until you confirm them. Search by name or an exact number such as `#309`, or use **Edit details** to make a correction. In the web app and on Mac, the left and right arrows move between cards, **1–4** confirm a displayed candidate, **E** edits and **L** defers or returns a card. Shortcuts are inactive while typing. Conflicting scans require a separate check before confirmation.

#### Rescan Center

Open **Rescan Center** from Home, Add cards or Tools. **Pull list** shows the reason for each rescan and names the affected corners or borders when the evidence supports it. Choose **Flagged in review** to isolate protected cards. Sort by **Box order** to work through each load, or by **Priority** to start with the most urgent checks. **Mark pulled** records progress in the library. A resolved request leaves the list after its measurement is saved.

**Start with urgent** begins a guided session with the highest-priority requests. The other start button follows the current filters and sort order. Load one card at a time, feeding the opposite long edge first at 600 dpi. Alternatively, choose a pair of photos or import a single front and back from a folder. The current request shows the saved scan limit and the areas that need another look. **Done** saves your place in the library. An offline capture stays tied to that step and will be held if another device has advanced the session.

Compare the proposed limit and the corner counts with the saved measurements. **Accept & continue** is available when the requested evidence is present and the result can be used. **Scan again** retries the same card. **Skip** moves on without changing pull status. **Set aside** marks the card as pulled for later review. **End session** shows the results. Unfinished requests remain on the pull list.

**Compare cards** searches the library by player, box or exact number such as `#58`. For repeated cards, **Compare copies** shows each physical copy, its box position and its own measurements. **Prepare rescan** selects that particular card for the next capture in the same box. The 600 dpi setting applies to that scan only. Include both sides and keep a little backing visible. For photos, add the back to the selected front. A queued photo keeps its selection across restarts and upload retries.

Check **Matches** after identification. The app can link a unique, verified match automatically. When more than one physical copy could match, compare **Front** and **Back**, then choose **Confirm same copy** or **Keep separate**. If the identities disagree, check the set and number before combining. Pending scans stay out of collection counts. A link retains both images, and changed limits appear in History for review.

Use the corner selector or **Print detail** to compare wear and printing. The viewer lines up an upside-down image when the central artwork agrees. **Turn right image** adjusts the comparison by hand. Turning the view also selects the corresponding physical corner and reverses the displayed border ratios. The saved images stay unchanged.

On Mac and iPhone, each saved picture and its visual match now belong to one server, library and scan. This keeps two scans with the same filename from appearing under the wrong card. If you downloaded pictures with an earlier version, reconnect once and open **Tools → Your cards, offline**. Fetch any missing pictures, then choose **Make the prints** for offline recognition. The original scans stay in your library.

The library stores review drafts, the current session and measurement history in `cards.db`. Use `card-grading-backup` to preserve this progress together with the scans. The CSV contains the saved catalogue fields.

### Why a card got its estimate

Open a card and select **Why?** or its confidence label to see **Grade evidence and confidence**. The heading tells you whether you are looking at your grade, an AI estimate or a scan limit. The model does not report deductions for individual defects.

**Front centering** and **Condition** each show the highest grade that check allows. The lower number sets the scan limit. For example, a 76/24 split allows a 6. Even if condition allows an 8, the scan limit stays at 6. Both rows are marked when they tie below 10. If either check is missing, the combined limit stays blank. Choose a row to see the border overlay or inspect the relevant face and findings. If the current image shows a different number of corners, the findings compare that count with the saved one. The saved grade can combine more than one scan.

**Would another scan help?** explains whether to measure the saved images, capture another view or inspect the physical surface under angled light. A pair warning takes priority. For camera photos and copies measured with a photo, wear is approximate and the explanation omits physical distances.

**Grade confidence** describes support for the AI prediction. Without a prediction, **Scan confidence** describes the evidence behind the ceiling. The ceiling (≤) is the highest grade allowed by measured defects. A lower prediction is consistent with that limit. The owner's grade remains independent and still takes precedence.

The confidence labels are rules for reviewing evidence. They have not been calibrated against human grades on this collection.

| Level | Interpretation |
|---|---|
| Unrated | Both the scan ceiling and AI prediction are missing. |
| Low | The scan pair needs verification, measurements are missing or outdated, fewer than two front corners or no back corners were measurable, the feed edge can change the result, the edge check was incomplete, the prediction exceeds the ceiling, or the model assigns less than 50% probability within one grade. |
| High | All four corners on each face were measured, every image used for measurement was a scan and the finest was at least 500 dpi, and there was no feed-edge tie. An AI prediction also needs at least 80% model probability within one grade. A low-confidence condition always takes priority. |
| Moderate | The remaining cases, including partial coverage, a stable feed-edge tie, or an AI prediction without a usable distribution. |

When the feed edge is ambiguous, the app tests each equally supported choice on both faces. It recomputes centring and condition together, preserving the usual grade and reporting alternatives separately. More than 16 combinations across linked rescans leave the check incomplete. One duplex pair always fits the check.

In **Cards**, filter by **Feed edge changes grade**, **AI above scan ceiling**, **Low confidence** or **Rescan recommended**. Rescan advice reflects image quality. **Closer look** separately considers whether the card could justify grading costs. On older records, use **Re-measure** on a card or **Measure them again** to refresh measurements from stored scans. Turning an image clears its previous AI prediction. The next AI grading pass uses the updated images.

The server computes `grade_review` when it prepares each card for the web and Apple apps. Filtering and viewing saved results do not run the model or reprocess the images.

### Checking grading consistency

Use saved duplex scans to test how much a grade moves when only the image changes. The command reads the catalogue CSV and the images without updating the library. Supply the reserved card IDs in one or more exclusion CSVs with a `card_id` column. For example, the physical pilot's two lists cover the cards pulled for review, the reserved scanner sample and earlier examples.

```sh
review=logs/physical-calibration-2026-12-13
PYTHONPATH=src .venv/bin/python -m card_grading.consistency \
  --library my_cards --out logs/consistency-first --workers 4 \
  --set "1971 TOPPS" --set "1975 TOPPS MINI" --set "1981 FLEER" \
  --exclude "$review/pull-list.csv" --exclude "$review/excluded.csv" \
  --per-set 4 --check
```

Selection uses a fixed seed and the physical review's eligibility rules, including skipping known grades, checklists and duplicate designs. Each limit applies separately to each year, brand and DPI. Omit `--per-set` to measure every eligible pair. The default is local scan measurement only. Adding `--ai-per-set 4` sends both faces of the first four eligible cards in each group through the app's configured AI grader for every trial.

Each test starts from the original pixels. Both faces receive the same edit. The suite covers rotation by ±0.6°, brightness and contrast by ±5%, JPEG quality 80, a 0.2 mm trim per side, and halving both pixel dimensions and DPI. It also checks an unchanged repeat and adds backing without rotating. That control uses the same canvas size as the rotations. A separate calculation holds the original excluded edges fixed on the padded pair to isolate the effect of inferring them again.

Open `report.html` offline to filter by set and inspect individual cards. The scan ceiling and AI prediction have independent denominators. Changes use only pairs with two numeric results. Lost and gained ceilings are separate. The AI expected grade retains fractional movement that can disappear when rounded. These are consistency checks. Agreement with physical grades requires a separate review.

Keep the whole output folder. It contains the input manifest with hashes, raw trial readings, `comparisons.csv` and `summary.json`. To compare a new grader with the exact same inputs, give a new destination and point to the completed run. Add `--replay-ai` to repeat a previously enabled AI sample.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.consistency \
  --library my_cards --baseline logs/consistency-first --out logs/consistency-next --check
```

Replay checks the protocol, Pillow version, saved readings and both source image hashes. Each version measures drift from its own reference. With `--check`, the command exits with status 1 if an unchanged repeat differs or any test across all sets loses net coverage, increases total absolute grade movement or adds more jumps of two or more grades. Drift comparisons use only pairs measured in both runs. The report also shows results within each set. A check failure calls for inspection before changing grading rules.

### Checking confidence against cards in hand

Use a separate review for each set and scan resolution. The example below reads the catalogue CSV and sends both faces of candidate cards to the library's configured grader. Keep the reserved scanner sample out of calibration. Pass additional `--exclude` CSVs with a `card_id` column for earlier reviews, known grades and other held-out copies. A previous pull list works as an exclusion file.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.grade_calibration prepare \
  --library my_cards --batch box01 --year 1981 --brand FLEER --dpi 600 \
  --exclude logs/dataset_build_v6/scanner_v6/reference_grades.csv \
  --seed fleer-next --per-level 6 --limit 100 --out logs/fleer-next
```

The sample skips known grades, duplicate designs, rescans and checklists. A seeded shuffle determines evaluation order. The first requested number at each **combined** AI and scan confidence level enter the review. The command stops if it cannot fill all groups within the candidate limit. Keep the generated `frozen.json` for later scoring. It contains the answers.

1. Open `review.html` in a browser. Use **Print pull list** to find cards by scan position and card number. The page works offline and keeps the comparison hidden in the interface. Its source contains the comparison data, so this is for a self-review.
2. Inspect the exact copy on both sides. Record a whole grade from 1 to 10 or skip an uncertain, unmatched or previously exposed copy. Use **Save backup** before changing browsers. **Restore** accepts only the same review.
3. **Lock & compare** downloads your decisions and reveals the results. **Export grades** downloads them again. The scores can also be reproduced offline with the command below.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.grade_calibration score \
  logs/fleer-next/frozen.json /path/to/physical-grades-export.json
```

Each group reports exact matches, agreement within one grade with a 95% Wilson interval, average model probability for that range, misses of two or more grades, mean absolute error and signed error (AI minus owner). A grade above the scan ceiling is counted separately. Skips do not enter the denominators. Equal group sizes do not reflect collection frequencies. This is a pilot measuring agreement with the owner. Check any proposed rule change on fresh cards before adopting it. The workflow leaves the catalogue, scans, training data and confidence thresholds unchanged.

### Inspecting physical edges

Open a card in the web app and choose **Boundaries**. The green lines trace the physical edges where the scan shows enough backing. Gaps indicate missing or inconsistent evidence. Green circles show where the two fitted edges meet. Each magnified corner reports estimated wear in millimetres. An amber diamond sits at the image frame when a corner could not be measured. Select the corner for the reason, or select the whole scan to zoom and pan. **Hide guides** reveals the pixels underneath.

Viewing a face leaves the library unchanged. The saved condition may combine several scans. A feed-edge warning applies to the pair, so the app infers the affected edge on each face and excludes its two corners as a precaution. The warning alone cannot establish why the edge is missing.

If an export adds a solid frame around a scan, the app looks for the original image inside it before choosing the feed edge or measuring the card. A rectangular frame can be removed without resampling. A rotated frame needs four matching seams and enough room to sample the captured image. The app keeps the original pixels when the evidence is ambiguous. Centring, coverage and corner measurements use the same alignment. The guides and defect overlays map back to the original image.

Black fill left by an earlier rotation cannot establish a visible corner. The app needs captured backing between the fill and the stock. On warm paper backs, dark printed ink may count as material inside a fitted corner. It cannot move the edge or recover a hidden tip. Use **Re-measure** to refresh a saved card after reviewing the guides. The scan ceiling is an upper limit and can rise when a corner with questionable evidence is excluded.

When several edges tie, **Boundaries** and the workbench's **Edge evidence** list the possible feed edges and identify which one the grader excluded. Rotating the scan can change that choice. Check the physical card or rescan with backing visible on every side before relying on the estimate. This warning leaves the grading rules and saved grades unchanged.

For a standard or Mini scan with saturated borders, an extra check looks for narrow strips of backing tinted by nearby ink. It samples the local ink colour separately along each edge. Only previously unmeasured corners with evidence on both sides qualify. The workbench identifies those candidates with **Color transition check**. Support is the percentage of samples that agree with the fitted outline. Local support reports the weaker of the two edges beside a corner. Neither percentage predicts a grade.

### Inspecting defects

In the web app, open **Cards → Boundaries → Inspect defects**. Select a corner or an edge to zoom. **Fit** shows the entire face. Toggle **Original** to check the scan without guides. Switch to **Review & straighten** for manual corner placement. Inspecting a defect never moves a reference mark.

- Pink measures the estimated wear distance along the corner diagonal. Red and purple show the actual corner and edge pixels counted as marks. **Excluded** shows pixels outside the stock mask in the corner sample. **Support** shows how well the measured outline fits near each corner.
- Amber shows a possible scanner shadow. On plain, light front borders at 300 dpi or better, the inspector checks the outer 0.21 mm against the same edge 2.5–10 mm from the tip. Both halves of that strip need a similar dark band that fades toward clean paper. A matching pixel still counts in the measured grade. This test cannot prove that a mark was caused by the scanner. Colored or black borders retain their existing chip measurements.
- **If removed** replays one finding with all other evidence fixed. The separate shadow preview removes only the amber pixels across all measured corners at once. Other factors such as the back, centering, ties and the resolution limit may keep the ceiling unchanged. A dash means the evidence is unavailable.

Each corner lists its measurement confidence and any visible patterns. Select **Contour** to trace the first 2 mm of each adjacent edge. Gaps indicate missing crossings. Compare against **Original** before drawing a conclusion.

| Possible finding | Evidence used for review |
| --- | --- |
| Rounding | Both sides of the tip fit a curved profile better than a straight cut. |
| Ding | A localized inward notch returns to the edge on both sides. A scan cannot establish compression depth. |
| Fraying | Multiple distinct projections beyond a fitted edge at 500 dpi or higher. Loose fibers need physical confirmation. |
| Chipping | A connected, light, warm patch on remaining stock near an inked edge. |
| Discoloration | A connected patch extending into the paper beyond the rim. |
| Scanner shadow | A match to the repeated shading described above. |
| Missing evidence | The corner was excluded or could not be measured. Select it to see the reason. |

These are rule-based suggestions for review. A corner can have several findings. Unclear shapes and marks stay unclassified. Color is sampled only on a measurable front border. Confidence concerns the measurement, so even a high-confidence reading cannot identify the physical cause with certainty. Weak edge support, possible clipping, incomplete profiles and wear beyond the search range lower confidence. Coarse scans, recovered outlines and possible shading also qualify the result.

**Limited by** lists all measurements that set this scan's ceiling across both faces. The **Cap** column uses the grader's full-precision measurements and accounts for the one-corner wear allowance. The displayed distances and percentages are rounded. A suspected cause never adds a penalty or discounts a measured mark. For example, a possible ding outside the wear measurement can warrant inspection while leaving the ceiling unchanged.

The workbench recomputes this capture from its images and uses the same condition rules as the grader. A catalogue grade may include other rescans. Neither the preview nor the overlays change grades, the AI, or the image files. The additional evidence is opt-in on the boundary endpoint with `?side=front&defects=1`.

### How much do corner measurements vary?

Open **Cards → Boundaries → Inspect defects** on the front of a checked scan pair. The corner panel shows the ceiling range obtained by refitting nearby edges. Expand **Corner wear by location** to see each original setback, the measured span in millimetres, and which tips can move the ceiling on their own. The inspector reports both faces in their saved orientations. Selecting a front corner focuses it in the workbench.

| Result | Interpretation |
| --- | --- |
| Stable on measured tips | Every measured tip passed the checks and the tested setbacks gave the same ceiling. Unseen tips and surface defects can still matter. |
| Borderline ceiling | The fits cross a grade threshold. Check the indicated corners in hand. Below 500 dpi, the review also suggests a 600 dpi rescan with visible backing. |
| Limited edge evidence | One or more measured tips lack reliable alternate fits, or removing the last firm limit can leave too little evidence for a ceiling. |
| No scan ceiling | The baseline grade is missing. Individual corner readings may still be available. |

Each adjacent edge is divided into six sections between 1.5 and 12 mm from the corner. Two fits use complementary alternating sections. Six others each leave out one section. Each fit needs 55% visible backing, at least ten samples and a median residual within the existing line-fit tolerance. Both complementary fits and at least six fits in total must pass per edge. The grader remeasures five rays at up to 64 intersections, interpolating the first sustained stock crossing between pixels. Weak support, ambiguous feed edges, out-of-frame intersections and readings at the search limit cannot establish a range.

The span includes the original reading and the extremes of the accepted fits. The grader replays the least and most wear across measured corners together, preserving centering, marks, coverage, resolution and the allowance for one worn corner. These are sensitivity bounds from one image. They do not establish physical grading accuracy, a confidence interval or the effect of a future scan. The median is diagnostic only. Saved grades and the separate one-pixel sensitivity check stay unchanged.

To build the offline report from the verified duplex sample, use a fresh output directory. Repeat `--exclude` for each reserved pull list you want omitted from all processing and outputs.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.precision_review \
  --library my_cards --sample scan-pairs.csv --exclude logs/severity/pull-list.csv \
  --out logs/corner-precision --workers 4
```

Open `review.html` for the full study. When lower-resolution borderline cards qualify, `rescan.html` and `rescan.csv` list those copies with the widest spans first. The report includes local image crops and should stay private. Every card has an unchanged repeat, extra backing, contrast changes of ±5%, rotations of ±0.6°, a 0.2 mm trim per side and a resize to 90% of the original resolution. Scans at 600 dpi or above also have a half-resolution test. Every variant starts from the original images and uses the corresponding physical scale.

The **Ceiling** column uses all measurements from the changed images. **Wear only** transfers just their setbacks into the original measurement, requiring the same measured corners and excluded feed edge. The summary counts a card once if any of the six common image changes moved that isolated ceiling. It excludes the two controls, the separate half-resolution exercise and comparisons that lack two numeric results. Physical verification remains necessary before adopting different grading rules.

### Recovering edge positions and choosing rescans

Open **Inspect defects** on the front of a checked pair and expand **Edge recovery**. Select a highlighted corner to see its original pixels. On the front, the **Edge recovery** layer draws dashed yellow sections where the detector found an edge. The ring is the projected intersection of two straight sections. It can fall outside the scan. Hide the marker to inspect the paper underneath.

The detector samples up to 4 mm inward from each side. It interpolates the color of the visible scanner backing along each side and tests for white stock, colored ink and sustained black ink separately. It checks that the transition agrees with the existing paper mask and rejects flat digital borders. Each side normally uses the segment 2.5–16 mm from the image end. A missing end can use 7–21 mm. Fits from alternating 1 mm sections must agree near the tip.

**Position only** means wear remains unknown. A **provisional** setback also requires real backing and paper within the tip area, stable measurements across the fitted intersections, and a location inside the scan away from every possible feed edge. Existing measurements stay intact. All results here are diagnostic and leave grades, training data and saved reference points alone.

To build the searchable offline report, supply a verified duplex sample and an empty output directory. Repeat `--exclude` for every reserved pull list.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.recovery_review \
  --library my_cards --sample scan-pairs.csv --exclude logs/severity/pull-list.csv \
  --out logs/edge-recovery --workers 4
```

Keep the report private because `review.html` contains original scan crops. Use **Provisional only** to check new readings or open `rescan.csv` for the ranked list. The first group includes missing front evidence with readable centering, lower-resolution borderline scans, and limited fits where one unseen tip with 0.26 mm of wear could lower the ceiling after the one-corner allowance. The 0.26 mm example tests sensitivity just beyond the software’s grade 7 threshold. It is never assigned to a card. Missing print frames and borderline scans already at fine resolution go to **Check in hand**.

`cards.csv` retains the original hashes and ceilings. `edges.csv` lists local border types, median backing RGB and support. In `corners.csv`, `original_mm` is the existing reading, `wear_mm` is provisional only, and `x` and `y` locate a new fit in source pixels. Missing values stay blank. `summary.json` compares new positions with the original measured tips, including a control that hides 7 mm at both ends of each edge before fitting. The control reuses the original alignment and material model. It measures agreement on a single scan. Physical accuracy still needs an independent check.

### Checking a missing print frame

Open a card’s **Centring** overlay. If the original measurement is missing, dashed lines show the parts of the printed frame the detector could follow in the source image. A checked front also has a **Print frame** layer under **Boundaries → Inspect defects**. The detector fits straight strokes through gaps in the artwork and checks that all four sides agree on the angle and size of the frame.

- **Print frame only** shows the visible margin widths. A team photo or split portrait can have an intentional offset. Without a design reference, or when the scan cannot support a repeatable estimate, the ratios stay blank.
- **Provisional centring** shows both adjusted ratios. The portrait models allow extra room for the title. For example, the 1975 two-color design expects 66% of the combined end margins at the header. The vertical adjustment scales the displacement by the side margins, so 0/100 can occur with two visible end margins. The preview identifies any margin estimated from design proportions.
- **Check orientation** flags a disagreement between the original header assignment and the color change beside the picture. The original measurement stays in place.

The check repeats on the same scan with contrast raised and lowered by 5%, at 90% size and after a half turn. Every side must stay within 0.6% of the shorter image dimension. For a provisional estimate, each adjusted ratio must also stay within three percentage points in the original orientation. These checks measure repeatability on one image. Confirm the layout and physical edges before using a result for grading.

For a private offline report, supply a verified duplex sample and an empty output directory. Repeat `--exclude` for each reserved pull list.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.frame_review \
  --library my_cards --sample scan-pairs.csv --exclude logs/severity/pull-list.csv \
  --out logs/print-frame --workers 4
```

`review.html` embeds front images for the missed cases, header conflicts and disagreements over five percentage points in the worst adjusted share. Use **Ceiling previews** to try the existing grading rules with provisional centering where the original front has measured wear and there is no additional uncertain edge. `cards.csv` contains all eligible comparisons and scan hashes. `missed.csv` contains only the originally unmeasured fronts. The report leaves saved measurements, grades and source scans unchanged.

### Explaining a scan ceiling and checking severity

On a checked pair, open **Cards → Boundaries → Inspect defects** on the front and expand **What limits this grade?**. The trial uses the original scan measurements. It leaves the catalogue, AI prediction, owner grade, prices and image files unchanged.

- **Try** shows the smallest combinations of locations that could permit a higher ceiling. The selected readings are set to an ideal value for the trial. You can also select locations individually. Every combination reuses the condition and centering rules, including the one-step allowance for a single worn tip on each face. Two worn tips at the same limit can sometimes be resolved by ignoring either one. Distinct marks or centering can still bind together.
- **Inspect** focuses the front reading. A location groups tip wear and discoloration. Opposite tips share a location only with an independent reflection, at least two consistent point matches and compatible shapes. Each face keeps its own cap. An inferred scanner load alone cannot establish a shared tip. A shared location does not establish a shared physical cause.
- **Sensitive to one pixel of wear** varies each measured setback separately by one pixel in either direction at the scan's resolution. It tests sensitivity to the threshold, without estimating scanner error. Missing corners stay missing. A dash means the evidence cannot support a ceiling, including when removing the last firm limit leaves no usable estimate.
- **Surface checks** group each trace with its nearby flecks and any spot whose radius reaches within 0.35 mm of it. Each spot goes to the closest eligible trace. Repeated patterns and possible print rings stay separate from damage candidates. Hypothetical caps are optional. Only the lowest selected cap can constrain the trial and a missing ceiling stays blank.

For an offline review, use the same verified pair CSV as the duplex study. Keep reserved cards out of the input. The tool checks both image hashes, the identifying metadata and any supplied scan ceilings. It refuses to overwrite a populated output directory. Use `--exclude prior-pull-list.csv` to omit previously exposed IDs from the new physical pass only.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.severity_review prepare \
  --library my_cards --sample scan-pairs.csv --out logs/severity --workers 4
```

Open `review.html` to search the scans, test locations and inspect the effect of the corner allowance. Its counts initially exclude the physical pass. Keep those cards hidden until you finish the pass. The separate `in-hand.html` contains identification thumbnails and a grading form with no answers. The selection takes up to four distinct, uniquely identifiable ungraded cards per category, in order of front image hash, without replacement. The categories cover surface candidates, print controls, large or unavailable one-pixel results, matched tips, interacting limits and stable single limits. If none qualify, the tool writes only the general review, card CSV and summary.

Use `pull-list.csv` to find the copies. Record an overall grade and the primary issue's severity in hand. Skip unmatched, unsure or previously seen copies. Save a backup before changing browsers. **Lock & export** downloads the completed review. Score it with the matching frozen study.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.severity_review score \
  --study logs/severity/frozen.json --reviews ~/Downloads/severity-grades.json
```

The scorer checks the study ID, card identities, scan hashes and completion state. It reports grades above, at and below the scan ceiling by primary issue, severity and selection group. A physical grade below the ceiling is consistent with it. A new conflict means a proposed rule would exclude an in-hand grade that the current rule allows. The stricter corner trial removes the one-step allowance. The surface trials apply one hypothetical cap per flagged card across the range 1–10. These comparisons are exploratory. They cannot verify a specific defect location, establish professional accuracy or justify new penalties without fresh independent examples.

### Checking the evidence for a defect

In **Inspect defects**, the shortcut below the ceiling jumps to a limiting measurement worth checking on this face. Select a corner to see **Defect evidence**. Each finding gets its own assessment, so a rounded tip and a patch of color on the same corner can have different levels of support.

| Support | Interpretation |
| --- | --- |
| Corroborated | A directly matched opposite face or an aligned rescan supports this observation. |
| Suggestive | A visible pattern has no independent confirmation. |
| Mixed | Comparable readings disagree. Check alignment, print, clipping and the card itself. |
| Limited | The measurement is weak, the change is close to the resolution limit, or the marks have no distinct pattern. |

A missing tip remains unmeasured. These labels describe the observations. A repeated pattern can still be a scanner artifact. Measurement confidence describes the quality of the individual reading. The outline support percentage describes the edge fit. None of these is a probability of physical damage.

**Without shading here** removes only the pixels matching the rim pattern at the selected corner. Compare with **Without possible shadows**, which tests all front corners together. When several measurements tie, removing one can leave the ceiling unchanged. **If removed** on the color row tests removal of every measured mark at the corner. All three previews preserve the original grade.

Only direct orientation evidence can corroborate a finding across faces. A load hint and a manual preview add no support. Color patches are assessed on remaining front stock, independently of any adjacent shading. Little tip loss on both faces is compatible with surface damage. It cannot establish whether a chip is real.

For a scan marked as a **rescan**, the inspector checks other linked images of the same face. It compares the central print to resolve quarter turns, checks physical size and skips repeated decoded pixels, unreadable images and ambiguous alignments. The same card number or a separate copy does not qualify. To support a color patch, a rescan must show the same kind of mark at an overlapping location. A missing measurement is inconclusive. Linked rescans supply evidence only and never change this capture's ceiling or previews.

### Comparing the front and back of a corner

In **Inspect defects**, select a corner and choose **Compare faces**. The two crops each span 4.8 mm. The opposite face is mirrored into the selected face's orientation, including for a sideways back. **Guides** mark the intersection of the fitted edges. The distance below a crop measures how far the tip stops short of that intersection. **Return to scan** restores the full inspector.

The inspector considers both possible orientations. It can suggest one from matching variations along at least two edges away from the tips, or from a single supported feed edge on each face. Corner wear does not decide the orientation. With conflicting or insufficient evidence, both choices stay visible. Selecting a preview applies to all four corners until the inspector closes. An orientation assumes the images belong to the same card.

Similar tip loss alone cannot identify the cause. Both profiles must independently suggest rounding to label it on both faces. A possible ding must also line up on the corresponding edge. Color cues such as chipping or a scanner shadow come from the front only. Low-confidence or unseen corners cannot confirm a match. No preview changes the saved review or grade.

For an optional hint on undecided pairs, select a CSV with a `card_id` column and run

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.duplex_index --library my_cards --sample selected-cards.csv
```

This replaces only `duplex-orientations.json` in the library. At least five independent checked pairs with the same batch, capture timestamp and dpi must agree after undoing rotations. The index assumes consistent feeder orientation within that load and treats a portrait scan without a saved original as unrotated. **Inferred from scan load** is provisional. Verify it visually. Changing either scan invalidates its hint. Rebuild after correcting other cards in a load. Removing the index leaves the per-card comparisons available.

### Inspecting colored and black borders

Open **Cards → Boundaries → Inspect defects** on a colored or dark front at 300 dpi or higher. **Ink & surface** is a read-only inspection. A card can have usable evidence along an edge even when the original grader could not measure its corners or print frame. Existing grades, grade caps, corner findings and rescan evidence are unchanged.

- Select an edge or click a teal patch. **Previous** and **Next** move between locations. Turn off **Pale patches** to compare with the original purple grading samples. **Original** hides all overlays.
- The check uses visible backing, nearby printed ink and the usual transition into that ink. It skips possible cut edges, the tips, unstable sections and narrow frames. Below 40% usable coverage the result is unknown. Confidence describes the coverage and contrast of an edge measurement. It does not give a probability of damage.
- Patch **length** runs along the edge. **Depth** starts at the local stock crossing. The additional depth beyond the usual light rim helps distinguish an isolated break in the ink from the scanner transition. A patch reaching the end of the strip may continue farther. The densest 5 mm shows both the affected length and how much could be checked there. Gaps remain unknown.
- Choose **Surface** for fine streaks or small spots inside the print. Gold boxes locate details for review. A ring with a darker center may be a printing defect. A white rule or highlight in a photograph can resemble a scratch. Short scratches, dark hairlines and low-contrast damage can escape these checks.
- Only explicit **copy** decisions can supply printed references. The inspector checks up to three directly linked front images, rejects conflicting metadata and verifies artwork alignment across quarter turns. The grayscale crops show the same location at the same scale. A repeated mark suggests print detail. A scratch cue requires a narrow streak that differs from every aligned reference. A difference may also come from dirt, a scanning artifact or a print variation. A separate copy never confirms damage to the physical card.

The inspector shows up to eight surface findings per front. Focus on the **Ink & surface** assessment and compare the original scans before drawing conclusions. Dark ink can reveal many small variations along cut stock. A tally of potential chips is unsuitable for assigning a grade.

### Reviewing wear on black borders

Select an edge in **Ink & surface**. The black border scale summarizes the visible part of that edge. It opens on a representative patch. The teal overlay still includes shallow texture and possible printed details so you can audit the original measurement. Use **Original** to check the scan without overlays. No level or line changes a grade or a grade cap.

| Appearance | What the inspector found |
| --- | --- |
| Fine texture | No distinct sustained patch. Small variations may come from cutting the stock. |
| Minor | Shallow or scattered whitening beyond the usual rim. |
| Moderate | A localized patch with a deeper core, possibly a chip. |
| Severe | One broad patch or extensive pale material along the edge. |
| Unclear | Insufficient support, a narrow strip or possible interference from printed content. |

The detector counts actual pale pixels beyond the normal transition on each scanline. At 300 dpi, 0.33 mm is about four pixels. A **deep length** of 2 mm means the marks reach that depth along 2 mm of the tested edge. To call wear extensive, the deep length must reach both 3.5 mm and 7% of the tested strip. A single broad patch also qualifies if it has at least 3.5 mm at that depth or 1.5 mm reaching 0.50 mm. Severity requires at least 65% reliable coverage, usable contrast and 10 mm of suitable black border. These are provisional visual thresholds based on saved scans. Factory texture and damage can look alike.

**Check line** opens an orange guide for a possible crease. It tracks a narrow, bright line extending at least 3.25 mm inward from a measured patch. Its location may suggest a corner fold or a line continuing into the print. A scratch, scan artifact or printed rule remains possible. The inspector shows at most one guide per edge. One corner fold can appear on two edges. Short, curved and dark creases can be missed. Inspect under angled light before labeling physical damage.

The preview repeats detection at −5% and +5% brightness and flags changes. These software trials do not measure physical scan repeatability. Generate a portable comparison from a frozen duplex sample with

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.black_border_review \
  --library my_cards --sample scan-pairs.csv --out black-border-study
```

Use an empty output directory. The command checks image hashes and embeds edge crops in **review.html**. Keep it private. The scale selects examples away from tips that kept their level across both brightness trials. **Review first** also includes line, uncertainty and print checks when available. **Hide result** conceals the selected assessment. Choose **Scan only** or **Physical card checked** and export your judgments before closing or reloading the tab. The download is separate from the catalogue and training data.

### Comparing possible creases and scratches

In **Cards → Boundaries → Inspect defects** on a checked front, **Creases & scratches** opens when a trace is available. Select **Inspect lines** and use **Previous** or **Next**. A cyan guide brackets the selected line. **Original** hides overlays. Grayscale crops show the same physical area on the front, the reflected back and a separate copy when available. These measurements leave grades, grade limits and training labels unchanged.

The check searches for up to eight narrow highlights at 300 dpi or higher. It follows some edge traces into the print. A line across a corner can indicate a fold. A repeated feature on another verified copy suggests printed detail. A difference can also come from dirt or a scanning artifact. Check under angled light before recording physical damage.

The back position comes from duplex orientation and visible tips. **Along line** measures the fraction of a projected path with a consistent light or dark mark. **Nearby** measures the strongest parallel comparison. A possible match needs at least 56% coverage, a margin of 18 percentage points over nearby paper and support along all three sections. Load estimates, a single shared tip, a brightness-sensitive trace and a faint line found only in the two-sided search remain tentative. When orientations conflict, the viewer can show unverified alternatives without choosing one. Even a strong match calls for a physical check before grading. Dark front lines, short scratches, curved creases and shallow folds can escape detection.

Generate a private, offline review from the same frozen duplex selection used for the other studies. Keep the physical pilot, reserved scanner sample and prior reviews separate. Choose an empty output directory.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.line_review \
  --library my_cards --sample scan-pairs.csv --out line-study --workers 4
```

- **review.html** opens a selection of different cases for inspection. Switch to **All lines** to search the entire result. **Hide result** conceals the assessment and back measurements. Export your judgments before closing or reloading the tab. **Scan only** and **Physical card checked** are recorded separately.
- **cards.csv** includes cards without a detected trace. **findings.csv** gives source-pixel coordinates and separates measured back evidence from hypothetical positions. **review-first.csv** includes a reason for each selected card.
- **scanner-tracks.csv** records thin light or dark lines in the original long-edge-first feed axes. A repeated position needs at least three distinct known designs with differing tones on the same face in one load, within 0.2 mm at the same resolution. This batch check can miss broad or intermittent streaks.
- **synthetic-controls.csv** tests 15 mm diagonals on temporary grayscale buffers with the original registration frozen. It compares the correctly placed back line with a 5 mm offset and an untouched back. A hit must cover at least 70% of the injected path. These trials measure sensitivity to simulated signals. Physical grading accuracy needs independent labels.

### Checking surface texture and possible indentations

On a checked front at 300 dpi or higher, open **Cards → Boundaries → Inspect defects**. When a patch is available, choose **Surface texture → Inspect spots** or select a green circle on the scan. The circle shows the area sampled. Use **Original** to hide overlays. Color crops span about 6.1 mm at a common scale. Up to six spots appear per front.

| Observation | What to inspect |
| --- | --- |
| Light and shadow | Tilt the paper under angled light. Adjacent light and dark patches can suggest pressure. A scan cannot measure indentation depth. |
| Rough texture | Compare small pale flecks and changes in gloss with the surrounding print. Halftone dots and dust can resemble scuffing. |
| Pale ink patch | Look for local ink loss, a highlight in the photograph or loose dust. |
| Local color shift | Compare the hue with nearby ink and an aligned copy. A print variation can resemble a stain. |
| Ring pattern | Check for a printing defect with a pale or colored rim and a quieter center. |

The inspector checks the grain and color against a surrounding band. It searches small areas of quiet print and can miss marks in faces, lettering and other busy areas. The displayed area covers pixels that differ from the local background. It does not estimate the physical size of a dent.

Only directly linked, separately confirmed copies can establish a print reference. Repetition on one aligned copy takes precedence over differences on others. A mark must differ from every aligned copy to receive a difference label. A second pressure check needs independently supported orientation and at least two shared tips. A busy or missing back leaves the check unresolved.

For a line in **Creases & scratches**, the inspector also measures small pale flecks about 0.4–1.0 mm from the trace. It compares them with similar ink 1.4–2.0 mm away. The central stroke is excluded. A stronger signal beside an edge or corner can justify a closer look. These observations never reduce a grade or change a label.

To build a portable review, use the same frozen sample and exclusions as the duplex study and an empty output directory.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.texture_review \
  --library my_cards --sample scan-pairs.csv --out surface-study --workers 4
```

Open **review-first.html** for a compact shortlist or **review.html** for all displayed observations. The **Stable differences** filter selects spots that differ from aligned copies and recur in the same category within 0.6 mm after each of three separate changes to the image. Those checks use 5% less brightness, 5% more brightness and a quarter turn. They measure software repeatability. A repeated result can still be a print or scanner artifact. Export decisions before closing the tab. No grades or training data are written.

The study includes card coverage, spot measurements, adjacent line checks, a shortlist and simulated controls. **software-controls.csv** records temporary tests on a deterministic hash sample. Each selected front receives an arbitrary location and, when available, a separate low-variation location with midrange brightness. The tests add one known pattern at a time to a temporary 300 dpi buffer. Counts describe detection on these particular patterns. Physical accuracy requires independently checked cards.

### Checking for shading across scanner loads

In **Cards → Boundaries → Inspect defects** on the front, **Profile** highlights the subset of possible shadow pixels that also match a pattern on other cards. With this layer on, green covers those pixels. Turn it off to see the full amber mask. **Profile preview** tests discounting only the green pixels across the whole front. **Cross-card check** describes the selected corner. The measured grade, edge marks, physical outline, opposite face and original photos stay unchanged.

To build a profile, use an approved selection of checked pairs outside the reserved grading sample. The input is a CSV with `card_id,year,brand,number,dpi,front_sha256,back_sha256`. Both hashes must match the current originals in the catalogue. Use an empty output directory.

```sh
PYTHONPATH=src .venv/bin/python -m card_grading.scanner_profile \
  --library my_cards --sample scan-pairs.csv --out logs/scanner-profile --workers 4 --replay --install
```

The report includes `scans.csv`, `edges.csv` and `profiles.json`. With `--replay`, the tool recomputes both faces for every tested front and saves the measured and hypothetical ceilings and per-corner pixel counts in `trials.csv`. Omit `--install` to leave the library untouched.

Installation replaces the optional `scanner-bands.json` in the library. Removing it disables the profile preview. Rebuild after corrections to other cards in a load. A changed front image or changed identifying metadata invalidates that card's preview. The profile is only for the recorded set, batch, size and resolution. A capture timestamp identifies a feeder load. Historical crops have no verified scanner serial number or absolute page coordinates.

The check reverses known display rotations and measures five sections across the middle of each edge. At least three sections must have a dark, nearly neutral band that fades into clean stock. Missing coverage, possible cut edges and unsuitable borders stay unmeasured. Each load is tested against other loads, leaving out every design present in the target load. Each remaining set number gets one vote. A profile requires at least 20 measurable designs, a band on 60% or more, and at least three loads with five or more designs and a band on at least half. The target edge must match the median width within one pixel and the RGB darkening within 24 levels per channel.

The preview keeps the tip, marks outside the fitted band, and every mark at corners with low confidence or signs of chipping, discoloration, a ding, fraying or rounding. Repetition alone cannot distinguish scanner shading from a printing pattern or real wear. The half-size trials downsample existing 600 dpi fronts to test resolution sensitivity. They are excluded from the installed profiles. Use physical A/B passes at both resolutions to test the scanner itself.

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

The **Closer look** list identifies cards that could be worth grading and have fewer than four front corners measured or no scan at 500 dpi or above. Find them by box and stack position, load the other long edge first, and press **Scan feeder at 600 dpi as a second look**. Check uncertain matches in [Rescan Center](#rescan-center). A card leaves the list once the scans show all four front corners and meet the resolution requirement, or rule the grade out. Use *Second look* under *More options* for a stack at the resolution you choose.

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

A library keeps its settings in `<library>/settings.json`. Use **Add cards** and **Tools** to change them.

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
| `rescan_target`, `rescan_stamp`, `rescan_code`, `rescan_suggestion`, `rescan_reason` | Selected original, its capture time and identity, suggested match and reason to check |
| `rescan_step`, `rescan_sites`, `rescan_run` | Guided capture step, requested areas and measurement review for a rescan |
| `capture_source`, `read_source`, `read_front`, `read_back`, `read_number`, `read_size`, `read_warning` | Capture method, reader and supporting clues from each side of a card |
| `measured_sites`, `measurement_revision` | Observed sites and the review that last changed the measurements |
| `year`, `brand`, `card_number`, `player`, `card_code` | Canonical card identity |
| `team`, `player_position`, `identify_note`, `read_by`, `alert` | Normalized team/position, what could not be read, `hand` override flag, watchlist alerts |
| `centering_left_right`, `centering_top_bottom`, `centering_worst` | Front border ratios (e.g. `45/55`) and worst side percentage |
| `condition_grade`, `condition_note`, `corner_wear`, `border_marks` | Condition ceiling, limiting observations, worst corner wear in mm and border marks |
| `corners_seen`, `back_corners_seen`, `scan_grade` | Measurable front and back corner counts (0–4, blank if unavailable) and the combined ceiling from centring and condition |
| `feed_edge_ceilings` | Distinct results for tied edges in JSON, primary first. A missing result within the list is `null`. An empty array means no tie, a standalone `null` means too many combinations, and a blank field means unchecked. |
| `price_ungraded`, `price_psa6` … `price_psa10`, `price_dearest` | Prices as applied to the card, and what its dearest variation sells for ungraded |
| `price_product`, `price_note`, `priced_at` | Where the prices are from, why a price is missing or was left out, and the date |
| `own_grade`, `value`, `rarity`, `category` | Your own grade, value and tags |
| `kept_apart`, `triage` | `yes` once a card to set aside was pulled; your decision about a card (`evaluate`, `submit`, `pass`) |

## Development

Install Node.js (CI uses Node 22) and run the quick check from the repository root in your Python environment.

```bash
python -m pip install -e ".[dev]"
python scripts/check.py
```

The check runs Ruff, loads the web app against a temporary library and exercises intake, editing,
review, scan repair and submission planning. No scanner, model server or personal cards are needed.
Before committing, pass the pytest files or individual tests that cover your change. These replace
the quick test selection while keeping lint and the browser check.

```bash
python scripts/check.py tests/test_prices.py
swift test --package-path apple --filter PhotoCaptureTests  # on macOS
```

[CI](.github/workflows/ci.yml) runs the quick check, full Python and browser checks, vision tests,
Mac build and Swift tests, and iOS build in parallel. Pushes to `main` and updates to pull requests
run the full workflow automatically. You can also run it manually from **Actions → CI → Run workflow**.
For release verification, see [AGENTS.md](AGENTS.md#verification--quality-bar). To run the full
suites locally, install the optional dependencies in [Setup](#setup), then run `python -m pytest`
and, on macOS, `swift test --package-path apple`.

### Browser checks

`node tests/page_harness.js` runs the browser scripts on their own and exits with a nonzero status
on script failures.

Run the focused scenarios one at a time. They cover lost upload responses, search, scoped tools,
concurrent edits, group deletion, review and rescan recovery. The collection and center scenarios
also exercise import summaries, storage order and shared pull status.

```bash
node tests/page_harness.js --first-card
node tests/page_harness.js --browse
node tests/page_harness.js --sync
node tests/page_harness.js --bulk
node tests/page_harness.js --cleanup
node tests/page_harness.js --review
node tests/page_harness.js --edits
node tests/page_harness.js --rescan
node tests/page_harness.js --collection
node tests/page_harness.js --center
```

For visual checks, use Chrome or Chromium. These commands each create a fresh library, serve it on
a temporary loopback port and stop the test server on exit. Choose a new output directory each time.
The phone check uses a 390-pixel light layout and the desktop check uses a 1366-pixel dark layout.
A page error, a missing tab or horizontal page overflow fails the check. Inspect the PNGs for spacing,
clipped text and whether the important action is obvious. On a temporary demo the check also
pauses and revisits cleanup, confirms and undoes a fictional identity, opens a flagged pair from
its grade explanation, resumes a filtered inbox and checks a storage move after a failed refresh.
It also checks both copy decisions, recovery after losing the refresh for a rescan match, a
conflicting edit and group deletion with Undo. The mutating walkthrough runs only on disposable
demo data.

```bash
python scripts/pretend_server.py --empty --check-ui logs/ui-first-launch
python scripts/pretend_server.py --demo --check-ui logs/ui-sample
```

On macOS add `--mac` to either command to capture the five SwiftUI tabs, review inbox, storage
and pull list in light and dark mode. When there are cards, it also captures the first available
review, import summary and location.
This compiles the Mac views with a separate offscreen entry point, temporary preferences and an
isolated offline cache. It requires Xcode and a graphical macOS session. Test window restoration,
menus, camera capture and hardware separately. For a Python HTTP integration test, use the
`serve_library` pytest fixture. It stubs the scanner and closes the test server after each run.

For an interactive walkthrough, run the first command below and use the second in another terminal.
The sample includes six fictional baseball cards, identity suggestions and a mismatched back.

```bash
python scripts/pretend_server.py --demo --port 8770
python scripts/page_shot.py "http://127.0.0.1:8770/#tools" tools.png --width 390 --full
```

Use `--empty` for first launch. Both modes use temporary folders unless you add `--clone <test-folder>`.
For private data, use `--library my_cards --clone <new-test-folder> --auto off` instead of `--demo`.
`--fresh` only replaces a folder marked by the tool. Edit `<test-folder>/pretend.json` while the app
runs to simulate outages and adjust scan and recognition times. The screenshot script finds Chrome or
Chromium automatically, or accepts the path to the executable in `CHROME`.

### Swift compatibility

Check the Python and Swift contract on macOS without starting a server.

```bash
sample="$(mktemp)"
python scripts/pretend_server.py --demo --state-out "$sample"
swift run --package-path apple CardGradingSelfTest --strict "$sample"
rm "$sample"
```

### PSA dataset builders

The two PSA dataset builders share `scripts/slab_crop.py` and `scripts/extract_card_cv_features.py`. Keep both modules alongside the builders when copying scripts to a training machine. For raw slab photos the builders locate each label independently, check the card outline on both faces and skip uncertain or mismatched pairs before making corner views. The multisource builder still reuses existing six-view Collector Crypt exports as supplied. Rebuild from raw photos to apply the new boundary checks to those cards.

## Project Layout

```text
pyproject.toml              package metadata, dependencies, CLI entry points, and lint/test config
src/card_grading/
  app.py                    local HTTP server, library API, background jobs, and what a card is sent with
  app_static/index.html     single-page browser UI (Home, Add, Cards, Sets, Tools)
  capture.py                SANE duplex scanning, FastFoto/folder import, sleeve/edge extraction, failed-scan rescue
  sane_client.py            direct libsane client and Epson Wi-Fi scanner discovery, for where scanimage cannot reach the scanner
  scans.py                  card contour detection, perspective cropping, size classification, flatbed splitting
  boundary.py               scanner margin removal, tilt estimation and rigid alignment
  boundary_reviews.py       per-image corner references and comparisons in source pixels
  centering.py              front/back border centring (plain, 1975 two-tone, 1971 dark borders)
  condition.py              corner wear, border marks and how many corners were seen (single and multi-scan)
  confidence.py             feed-edge sensitivity, support for a grade and rescan advice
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
