# Native Mac, iPhone & iPad Apps

[← Project README](../README.md) · [Documentation Index](README.md)

A native multiplatform SwiftUI client for **macOS 14+** and **iOS / iPadOS 17+** lives under [`apple/`](../apple/). Both apps share core models, networking, offline caching, and Apple Vision recognition through the `CardGradingKit` Swift package.

## Contents

- [Mac App (`CardAtlas.app`)](#mac-app-cardatlasapp)
- [iPhone & iPad App](#iphone--ipad-app)
  - [Building & Running in Xcode](#building--running-in-xcode)
  - [Guided Camera & Batch Capture](#guided-camera--batch-capture)
- [Offline Card Show Mode](#offline-card-show-mode)
  - [Set Lists & Recognition](#set-lists--recognition)
  - [Offline Upload Queue & Library Safety](#offline-upload-queue--library-safety)
  - [Refreshing Offline Pictures](#refreshing-offline-pictures)
- [Offline Matching Benchmark](#offline-matching-benchmark)

---

## Mac App (`CardAtlas.app`)

Build the standalone app from the repository root. A normal launch can connect to the saved server or the default NAS. For local reading without that first connection, start with the Mac reader instructions below.

```bash
./apple/scripts/build_macos_app.sh
```

> [!TIP]
> `build_macos_app.sh` ad-hoc signs the bundle locally (`codesign --sign -`). If macOS prompts on first launch, right-click `CardAtlas.app` → **Open**. After building, run `git status` and make sure no `xcuserdata/` files are staged or committed. Never run `apple/scripts/generate_xcodeproj.py`—add new Swift files directly to `apple/CardGrading.xcodeproj/project.pbxproj` to preserve signing and Xcode settings.

### Read and price saved pairs on one Mac

Use a stopped, independent library copy with the local guides for a rehearsal. Keep the normal app closed. If it is already running, finish any jobs first. The Python program and the Apple Vision helper must come from the same checkout.

```bash
swift build --package-path apple -c release --product CardAtlasReader
open apple/build/CardAtlas.app --args --setup-mac-reader
```

This setup launch selects **This Mac** and saves **Mac reader only for local starts**. It waits for you to start the server. If you are already in a normal session, selecting the reader option in **Tools → Server** changes the next local start. It leaves the current session connected. Selecting **This Mac** with that option on gives you time to choose the folder and program.

1. In **Tools → Server**, choose the **Library folder**. For **Server program**, enter the full path to this checkout’s `.venv/bin/card-grading-app`. Check both paths before starting. Use a separate folder for rehearsals. Do not point a second process at an active library.
2. Choose **Start Mac reader server**. An occupied port will block this start. Leave the other service alone. Wait for **Mac reader mode confirmed** and the online indicator, then check the library and box. This mode binds the child to this Mac and suppresses sharing, external models, automatic model jobs and price downloads. The saved library settings are preserved. It still allows local work, including the separate feeder workflow.
3. Choose **Identify cards**. Review both sides, then choose **Read & price this card on Mac** or the count of unread pairs for the selected box. Each request covers at most 500 eligible pairs. This reads saved files with the release helper and looks up supported matches in the local guide. It does not feed paper. The on-device suggestions and corrections are separate actions.
4. Check held pairs and missing prices. Verify the printed number, season, set, variant and subject. Identical printings can be separate physical copies. If the queue changed, refresh before making a new selection. After an interruption, check **Jobs** and the saved rows before selecting the remaining unread pairs.
5. Finish or stop active jobs in **Jobs** before stopping the owned server. When you want the usual sharing and model settings again, turn off **Mac reader only for local starts** and check the folder and settings before a regular local start.

### Connecting & Adding Cards on Mac

- **Server connection:** The Mac app defaults to connecting to a network server (such as a NAS). Open **Tools → Server** to enter a server address or select **This Mac** to run the embedded local Python engine. If a server that the app did not start already answers on that port, the panel says **Started outside the app**: the folder, access token, and Wi-Fi setting apply only after you stop that server and press **Restart the server**.
- **Access tokens:** Each server keeps the token you entered for it. When you pick or type the address of another server, the form takes the token of that one, or none, and never sends the first along.
- **Single photos:** Open **Add cards → Add from a card photo**, inspect the card in Card Show Mode, and select **Add to Library**. Dropping a single image never pulls in the rest of its folder.
- **Folder imports:** Choose or drop one folder, verify the path and pairing order, and confirm. When sending a Mac folder to a remote server, update the server first—the Mac app transmits scanner files along with their pairing order so the server can detect skipped sides and apply calibrated physical dimensions when DPI is reliable.
- **Rescans:** Opening photo or folder import from a prepared rescan keeps the chosen target physical copy attached.
- For sleeves, plastic holders and other protected cards use non-feeding photography or protected image import. Never put them through rollers. Keep the protection marked so the plastic boundary is excluded from automated paper grading.
- For eligible loose paper, follow [controlled intake and recovery](controlled-intake.md). Every physical pass requires a fresh confirmation. Account for the stack and inspect the originals before deciding whether another pass is justified.

---

## iPhone & iPad App

### Building & Running in Xcode

1. Install Xcode from the Mac App Store and open [`apple/CardGrading.xcodeproj`](../apple/CardGrading.xcodeproj).
2. Select the **`CardGrading-iOS`** scheme and choose your iPhone, iPad, or Simulator.
3. Configure your Signing Team under **Signing & Capabilities** and press **Run (`⌘R`)**.
4. Tap the connection status or **Connect** to pick a Bonjour-discovered Mac/server on your LAN, or enter an address manually (plus the bearer token if `--token` / `CARD_GRADING_APP_TOKEN` is configured).

### Guided Camera & Batch Capture

1. Open **Add cards → Camera or Photos** and choose **Photograph front and back**.
2. Hold the phone parallel to the card over a plain background with all four edges visible. A steady outline indicates good framing. If **Possible glare** appears, shift your light source to one side (the shutter remains enabled).
3. Inspect the still preview for blur, glare, and missing corners. Choose **Retake** or **Use front and take back**.
4. Flip the same card over—the accepted front stays visible as reference while you shoot the back. Choose **Add back later** to keep a front-only draft, or **Save** to store the draft on the device.
5. For multi-card capture:
   - Use **Fronts only** (or import fronts from Photos and attach backs to individual cards).
   - **Scan several pages** expects alternating fronts and backs unless **Fronts only** is enabled. Always verify each pair before saving.

---

## Offline Card Show Mode

At a card show or whenever your Mac/NAS is unreachable, the iPhone app works completely offline using cached set lists and an on-device capture queue.

### Set Lists & Recognition

- **Syncing set lists:** When connected, the app fetches your library's set checklists and prices via `GET /api/guide` (the checklist from `prices.db` with card numbers, names and local prices) and caches them on-device. Subsequent syncs only re-fetch when `/api/state` reports a new `guide_version`. Check **Tools → Set Lists for Card Shows** for card count and last sync timestamp.
- **On-device matching:** **Card Show Mode** runs Apple Vision OCR and optional visual-likeness matching against your saved set lists to show:
  - Player name, set, and card number
  - Ungraded and PSA 8 / 9 / 10 prices (plus the dearest variation when multiple exist)
  - Whether you already own the card or it is on your missing list
- **Honest confidence:** Most card fronts display a player name and team without a year or card number, and the same player can appear in up to a dozen sets. Card Show Mode ranks every matching set best-first so you can tap the right one. Narrowing tools:
  - Set **Looking through** to the set of the box in front of you.
  - Visual likeness against your own scanned cards of a set (when offline prints are built).
  - **Add a Photo of the Back**—only a matching card number *together* with the player name is marked *sure*. When the front names another player in full, or the back does and only part of the match was read, the card is never *sure* or *likely*. The two people of one card, a team's manager and the players on a team's back count as its own.
  - `1975 Topps` and `1975 Topps Mini` are always shown together because they differ only in physical size, which a handheld photo cannot reliably measure.
- **Reading scanned cards on the device:** **Read on iPhone** (or **Mac**) uses the same matching for cards of the library. It saves an identity only with a card number that is printed as one (marked with `#` or `No.` at the start of its line, or larger than the statistics) and when number and year do not contradict the lists: the same player under another number, the same number in another year, or somebody else's number. Any other card stays as it is, for the library's reader or for you, with the closest cards as suggestions.

### Offline Upload Queue & Library Safety

- Open **Add cards → Check uploads** to view queued captures, their box names, and target libraries.
- When the target library reconnects, the app uploads the oldest eligible capture first.
- Failed uploads stay queued with their error message; choose **Upload now** to retry. Each part carries a stable upload ID so retrying after a lost response never creates duplicate cards.
- **Switching libraries safely:** Pending captures remain in place when you switch libraries.
  - For an ordinary capture targeting a different or unknown library, use **Send to…** and confirm the destination library and box.
  - A targeted rescan stays locked to its original physical copy and requires reconnecting to its original library. Note that changing a library's label, folder, mount path, or server address can change the identity checked by the app.

### Refreshing Offline Pictures

Each cached picture and visual fingerprint on Mac and iPhone is scoped to a specific server, library, and scan to prevent filename collisions across libraries. If you downloaded offline pictures with an earlier build, reconnect once, open **Tools → Your cards, offline**, fetch any missing pictures, and run **Make the prints** to rebuild offline visual recognition. Your library's original scans remain untouched.

---

## Offline Matching Benchmark

You can benchmark Card Show Mode's exact Apple Vision + matcher pipeline on Mac against any scanned library using `CardGradingSelfTest`:

```bash
# 1. Export the same guide payload that /api/guide serves
scratch=$(mktemp -d)
python -m card_grading.offline --library ./my_cards --output "$scratch/guide.json"
python -m card_grading.interchange --library ./my_cards export "$scratch/catalogue"

# 2. Run the offline matcher benchmark against your catalogue
cd apple && swift run -c release CardGradingSelfTest \
  --match "$scratch/guide.json" "$scratch/catalogue/cards.csv" ../my_cards --cache "$scratch/readings.json"
```

### Reference Results (1,047 Identified Cards)

Measured across a reference library of 1981 Fleer, 1975 Topps Mini, and 1971 Topps scans:

| Input given to the matcher | Right card ranked #1 | Right card among candidates | Marked *sure* | *Sure*, but disagreed with catalogue |
| --- | --- | --- | --- | --- |
| Front text only | 52% | 94% (9 candidates avg.) | Never | — |
| Front text + visual likeness to owned sets | 87% | 94% | Never (17% *likely*, 0 wrong) | — |
| Back only | 96% | 96% | 92% | 2 cards |
| Front and back | 97% | 97% | 92% | 2 cards |

- The 2 *sure* disagreements are team cards catalogued under the first checklist player on their back, whose backs print the exact numbers the app read.
- Flat, sharp, evenly lit scans represent an upper bound rather than handheld table photos. Passing `--as-photo` degrades each scan (smaller, rotated, perspective-slanted, out of focus, duller, placed on a table surface) and yielded **86%** top-1 for front + likeness and **96%** top-1 / **92%** *sure* for front + back (same 2 team cards). Glare, penny sleeves, fingers, and busy tables are still harder than `--as-photo`, and visual likeness only helps for sets where you already own scanned cards.
