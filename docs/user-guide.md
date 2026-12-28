# Collector's User Guide

[← Project README](../README.md) · [Documentation Index](README.md)

This guide covers everyday collection workflows in the CardAtlas web app (and shared library behaviors mirrored in the Mac and iOS apps): adding your first card, letting the two-lane pipeline work in the background, reviewing imports, organizing boxes and pull lists, repairing mismatched scans, and recovering from mistakes.

## Contents

- [Try One Card in a Browser](#try-one-card-in-a-browser)
- [Cards in sleeves or holders](#cards-in-sleeves-or-holders)
- [How the Two-Lane Pipeline Works](#how-the-two-lane-pipeline-works)
- [Web App Views & Grading Desk](#web-app-views--grading-desk)
  - [Check a duplex batch](#check-a-duplex-batch)
  - [Inspect and grade a card](#inspect-and-grade-a-card)
- [Continuing Where You Left Off](#continuing-where-you-left-off)
  - [Finish a Stack (Import Summary)](#finish-a-stack-import-summary)
  - [Quick Review](#quick-review)
- [Find, Organize & Pull Cards](#find-organize--pull-cards)
- [Guided Cleanup](#guided-cleanup)
- [Scan Repair](#scan-repair)
- [Pre-Add Quality Checks](#pre-add-quality-checks)
- [Activity History, Conflicts & Recovery](#activity-history-conflicts--recovery)

---

## Try One Card in a Browser

1. Start the local server and open **Add cards** (an empty library opens there automatically):
   ```bash
   card-grading-app --library ./my_cards
   ```
2. Keep the default box name **`box01`** or enter your own (for example, `1981-Fleer`). Box names must start with a letter or digit and may contain letters, digits, single dots, dashes, and underscores.
3. Select **Photos** and choose a JPG or PNG of the card's front with all four edges and corners visible. Choose **Add back** to attach the reverse side. Each selected photo starts a separate card unless you enable **Pair fronts and backs**. Check the preview before saving.
4. Select **Add 1 card**, then **Review import**. Select the card's picture to open it, inspect the scans and magnify a corner. Use **Add details** to enter player, year, maker, and card number by hand (**Edit** opens the same fields on an already-identified card). Changes save automatically when you leave each field.
5. Find the card again in **Cards**. Use `#58` for an exact card number match, or combine queries like `Ryan #58`.

> [!NOTE]
> **Browser upload behavior & limits:**
> - Photos stay in the browser until you choose to add them. The connected library validates the selection before saving; if a photo is flagged, replace that side or choose **Add anyway**.
> - A single browser upload supports up to **40 cards** and **37 MB** of images.
> - If the network drops mid-upload, retry the same selection in the same tab. The server tracks the upload ID to prevent duplicate cards. Closing or reloading the tab clears the pending selection.

---

## Cards in sleeves or holders

1. Open **Add cards** and choose **Photos** or **Folder**. Use a photo of each face or files you already have. Leave space around the whole holder so you can check the crop.
2. For a group of protected cards, select **All cards are in sleeves or holders**. This applies to every card in that import. Add loose cards separately. Choose this option for thin sleeves, photos and cropped scans, since plastic can be invisible to automatic detection.
3. Check the paired faces and add the cards. In **Cards**, filter by **Protected cards**. Compare the working crop with **Original front** or **Original back**. If the matching set is uncertain, choose **Review identity** and check the printed maker and number before confirming. You can check prices and record your own grade.
4. For an existing card, open **Details** and choose **Mark as protected**. This clears automatic measurements and AI estimates. A later edit cannot recover source pixels that were never imported. On Apple devices use **Edit protection** or **Edit details → Image protection**.

A protected image can hide wear or reflect a light that looks like damage. The app leaves it out of automatic grading, measurement comparisons and calibration results. It also keeps it separate from second looks. If both saved faces really show a loose card and detection was mistaken, choose **Confirm loose card** (Apple apps use **Loose card**). Removing the holder after taking the photo does not change what the saved image shows.

For storage, batch behavior and command-line imports, see [Protected images](scanning-and-hardware.md#protected-images).

---

## How the Two-Lane Pipeline Works

CardAtlas separates physical ingestion from slower analysis into two independent background lanes so scanning never waits on AI models:

1. **Scanner lane (Intake):** *Scan feeder*, folder imports, and photo uploads crop and save cards into the library immediately. As soon as extraction finishes, the lane is free for the next stack.
2. **Label & score lane (Background analysis):** Every waiting card is measured (centring, corners, borders), read by the vision model, matched against set checklists, priced locally, flagged if it should be set aside, and scored by the AI grader.
   - Starts automatically when new cards arrive (controlled by the library-wide `auto` setting).
   - Prioritizes the most recently scanned stack.
   - Yields during AI grading (the slowest step) whenever a fresh stack arrives.
   - Tools triggered from **Tools** also run sequentially in this lane.

If a model server is unreachable, unread/ungraded cards remain queued and retry automatically (after 1 minute, then with exponential backoff, surviving restarts). Both the web UI and Apple apps display how many cards are waiting, what step they are waiting on, and why.

---

## Web App Views & Grading Desk

The interface is organized around five primary views:

| View | Purpose |
| --- | --- |
| **Home** | Resume a review or rescan, flip the featured card, check the latest import and find physical copies. Totals count each physical card once and show how many have prices. |
| **Add cards** | Intake via **Photos**, **Scanner**, or **Folder** using the active box name. Also hosts **Scanner settings**, calibration, **Automatically identify and grade cards** toggle, and quick strips for **Recently added**, **Set aside**, **Closer look**, and failed scans ready to retry. |
| **Cards** | Switch between **Fronts**, **Backs** and **Table**. Search by text or exact `#number`, filter by box, set, grade, condition, confidence or PSA status, select cards for bulk actions and export the PSA submission queue. |
| **Sets** | Search by year or maker; sort by owned count, completion %, value, or year. Jump to **Cards**, **Duplicates**, **Check numbers** (entries outside the checklist), or **Missing** (filterable by player or exact number like `#58A`, with filtered copy/export). |
| **Tools** | **Label & score** controls (**Measure**, **Read**, **Price**, **AI grade**), model server settings, Measurement history, Quick Review, Guided cleanup, Scan repair, Rescan Center, Grading center, and library settings. |

### Check a duplex batch

1. Open **Cards**, choose the box and sort by **Scan order**. On a phone, open **Filters** to see those controls.
2. Switch between **Fronts** and **Backs**. Each card keeps its place, and your filters and selections stay active. Open a back and use **Next** to walk through the stack.
3. If a back is missing, choose **No back** above the gallery or **No back scan** in the filter menu. Switch to **Fronts** with that filter still on to find the physical cards that need another scan.

Changing views leaves the image files and pairings untouched. If a back belongs to a different player, compare both cards with the originals before using [Scan Repair](#scan-repair).

### Intake & Scoped Tool Notes

- **Folder import** expects a path accessible on the computer hosting the library. Choose **Fronts only** for single-sided scans. `card.jpg` pairs with `card_b.jpg` (FastFoto exports) and `front1.jpg` with `back1.jpg`; otherwise files pair in filename order (`Scan.jpeg` before `Scan 1.jpeg`). A side whose other side is missing becomes a card of its own, to be looked at. Save HEIC and WebP pictures as JPEG first, in the same folder if you like: a folder that holds one without its JPEG adds nothing, because the pairs after a skipped file would be wrong.
- When a page is missing from a folder that pairs in filename order, the cards from there on are marked for review. Two missing pages look much like a pile that was turned over and cannot always be told from it, so compare the number of files with the number of cards.
- Turning off **Automatically identify and grade cards** still measures new scans while pausing automatic reading, pricing, and AI grading.
- In **Tools → Label & score**, select a specific box before running **Run all steps**, a measurement preview, or a price lookup. **Look up prices** preserves hand-entered values; **Replace hand-entered prices too** asks for confirmation of the scope (**All boxes** applies to the entire library).

### Inspect and grade a card

Open a card from **Cards** to start on the face you picked. To work through a stack, filter and sort the gallery, then choose **Review** with the remaining count. The stack keeps that order and skips cards with a decision. Close and start again to resume. Once every card in the current view has a decision, **Review again** opens the whole selection.

1. **Check the scans.** Use **Front**, **Back** or **Both**. Click any image for full resolution. In **Both**, the selected face determines which corners and rotation controls you see. A missing back shows the front without changing the preferred face for the next card. If the faces may belong to different cards, [check the pair](#scan-repair) before comparing grades and prices.
2. **Read the result.** **Review** shows the AI estimate, the highest grade supported by the scan, and the raw value when available. Select **Why?** to see the confidence and evidence, with the limiting factors first. When a named corner sets the limit, select the explanation to open the correct face and magnify that tip. Turn guides off to check the actual paper.
3. **Check what the scanner saw.** Select **Outline** to trace detected edges, or **Inspect** for centering, findings and the [physical-edge inspector](inspection-and-diagnostics.md). A feed-edge label means that tip was excluded from measurement. Check both faces and the physical card before treating missing print as damage or a miscut. Centering pauses during cut review.
4. **Compare passes.** The count for this image can differ from the saved result. For example, opposite feeds can each measure two tips and together cover all four. Use **Compare rescans** beside the corners to see separate readings for each scan. On small screens the button reads **Compare**. Select a corner row to enlarge both views together. Use **Turn right image** if the second scan needs a half turn. This changes only the comparison.
5. **Check the cost.** Open **Prices** for the fee, break-even price and price by grade. **Set my grade** lets you try your judgment in place of the AI estimate. Clear your grade to use the estimate again. The scan limit alone never selects a sale price.
6. **Make a decision.** **Evaluate** marks a card for another look, **PSA queue** adds it to your shortlist, and **Pass** records a decision to skip grading. **Clear** removes the decision. **Auto-next** starts on for a new review and off for ordinary browsing. Your selection is remembered. In a review it advances to the next undecided card after a successful save, returning to any you skipped. A failed save keeps the card open. Arrows browse the original order and the strip on wide screens lets you jump back. With Auto-next off, use **Next** beside the remaining count to find the next undecided card. **Done** closes a completed stack.

Use **Adjust** to rotate or swap faces. **Edit** opens the identity and price fields. **Details** also contains comparison, rescan, history, repair and storage actions when available.

#### Grading Desk Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `1` – `9` | Set **My own grade** to 1–9 |
| `0` | Set **My own grade** to 10 |
| `←` / `→` | Step to previous / next card |
| `F` | Switch the selected face |
| `C` | Toggle the front **Centering** overlay |
| `B` | Toggle the physical **Outline** |
| `E` / `S` / `P` | Toggle **Evaluate**, **PSA queue**, or **Pass** |
| `Esc` | Leave the active field or close the current view |

---

## Continuing Where You Left Off

Open **Home** in a browser or **Discover** on Mac, iPhone, or iPad. Check the library label and host shown above the next card—the local engine displays **Mac** and the Docker setup displays **NAS** (customize with `CARD_LIBRARY_LABEL`).

- Use **Show back** and **Show front** to inspect the featured card when both scans are available. Choose **Continue reviewing** to resume a paused check or jump to the highest-priority item. An active rescan takes priority with **Resume rescan**.
- The **Review inbox** counts each physical copy once. Scan conflicts take priority over identity suggestions; once resolved, the same copy can reappear for a subsequent decision.
- Use **See list** to work within one category, **Review later** to defer a card, and **Pause** to sync your current place (including active group or import) across devices connected to the same library.
- Grading opportunities are optional and tracked with their own count.

### Finish a Stack (Import Summary)

1. After scanning or uploading cards, open **Latest import** (**All imports** opens earlier stacks, including separate scans into the same box). The summary updates live as measuring, reading, pricing, and AI grading complete—you can start reviewing immediately.
2. Select **Continue reviewing** inside the summary to stay scoped to that import. Verify printed details on both sides before confirming suggested names, or use **Check details** to edit. For conflicting scans, compare against the physical card and use **Verify identity** or repair the scans first.
3. For possible duplicates, compare side by side:
   - Choose **Separate copy** if you own both physical cards.
   - Choose **Same card** and confirm the rescan if you scanned one copy twice. Your own grade, value, PSA queue mark, and storage place on the later scan move to the original unless it has its own, and return when the scans are separated again. When several originals match, compare them and pick the exact physical copy.
   - The next check opens automatically; **Undo** brings back the previous comparison.
4. Return to **Import summary** to view total cards added, current value (linked rescans add no extra copy or value), set-aside count, and remaining checks. **Review complete** means no open checks remain, even if AI grading is still finishing.

### Quick Review

Open **Quick Review** from Home, Tools, or an Import summary to batch-confirm clean suggestions in groups of up to 10, 25, or 50 cards. Only clear checklist matches with both front and back scans qualify.

- Displays suggested name, card number, and local ungraded quote while preloading upcoming pairs.
- When Tesseract is installed on the library host, Quick Review can highlight and enlarge printed text regions on the scans (always read the full scans when highlights are unavailable).
- **Controls:**
  - **Mark match** (`M`) marks the identity; **Later** (`L`) defers it.
  - Arrow keys browse the group; on phones, swipe right to mark or left for later. Tap either scan to zoom.
  - **Pause** saves one shared group for the library so another device can pick up where you left off.
- Choose **Review** to inspect every choice before saving. Leaving a card unmarked keeps it in the inbox. Confirm once to save only the marked cards and trigger local price lookups. Any scan or suggestion that changed in the meantime must be checked again. **Undo this group** reverses the entire batch. Use **Review inbox** for uncertain matches, conflicts, and missing sides.

---

## Find, Organize & Pull Cards

Under **Find & organize**, open **Find a card** or **Boxes & binders**. Until you record a move, every card's location defaults to its original box and scan-order position.

- **Find this card** shows both faces, current storage location, and neighboring cards. When multiple copies have measurements, compare estimated grade ceilings and ties—always inspect the physical card before choosing a copy to submit.
- **Move cards** assigns a box, row, and divider, or a binder and page. Entering a starting slot numbers the selection consecutively while preserving scan history. **Use scan order** restores the default location.
- **Pull list** lists each physical copy once in storage order, even if it needs review, a rescan, and a PSA pull. Filter by reason, location, or status. Use **Set aside** for cards to separate, or **Add to pull list** on a card to add it to **My picks**.
- Choose **Walk through box** and **Mark pulled** as you pull cards, then **Return cards** to put them back. Pull and return state syncs across devices. Print filtered pull sheets or storage labels from the browser, or export PDFs from the Apple apps.
- During a walk or return, choose **Pull & review** or **Check in hand** to compare duplicates, verify identities, repair scans, prepare rescans, or record an in-hand grading inspection. **Next card** and **Review later** keep the card on the return list; **Return & continue** records that you re-shelved it.

---

## Guided Cleanup

Open **Guided cleanup** from Tools for a focused pass over scan pairs, uncertain identities, and urgent rescans. Each physical copy appears once per pass (if it has multiple issues, it can return after the first decision).

1. **Check the scan pair** against the physical card. OCR/VLM captions can be wrong. **Compare with the checklist** suggests a match when a printed name or number points to a single entry in the box's dominant set—nothing is auto-selected. Use **Compare and repair** to inspect neighboring scans or fix a side; choose **Verify identity** only after checking both faces.
2. **Check details** against printed name, set, year, and number. Confirm or edit; **Undo** restores prior details and reopens the check.
3. **Start rescan** only with the exact physical copy in hand. Compare proposed measurements with existing ones before changing a protected measurement.

**Pause** makes the cleanup pass resumable on any connected device. **Skip for now** keeps a check open; **Revisit** cycles back through skipped cards; **Finish cleanup** closes the pass at the end. Reload before acting if another device advanced the pass.

---

## Scan Repair

1. Open **Compare scans** from a conflict notice, or open **Scan repair** from a card or Tools (searchable by name or card ID). Enlarge both faces and compare printed details against the physical card (readers can misread team checklists or multi-player cards).
2. Choose the right fix:
   - **Scans are actually right:** Use **Review identity** to re-check the reading. Typing details on a flagged card carries into **Review both scans** so you confirm both sides belong to the same physical card before saving.
   - **One bad photo:** Replace just that side, or retake it with the iPhone camera.
   - **Swapped front/back between neighboring scans:** Use **Nearby scans** to exchange sides within the same load. Preview both cards and verify against the physical cards before saving.
   - **Shifted run of backs:** **Preview repair** compares original and proposed sides against printed numbers using the original scan load and local checklist. Every proposed pair must be verified against its physical copy before Save enables. If multiple explanations fit, compare nearby cards in hand—CardAtlas will not guess. A missing page may require photographing the unmatched back.
3. Saving keeps original image bytes, remeasures affected copies, and prepares fresh readings (via Apple Vision or the library reader) and local quotes while preserving hand-entered identities and prices. One **Undo repair** reverses the whole group.

> [!NOTE]
> Filters and display sort order never affect which backs are eligible for exchange—repair logic always uses the original scan load.

---

## Pre-Add Quality Checks

Before saving new captures, CardAtlas checks for blur, glare, clipped edges, missing corners, possible duplicates, and mismatched sides:

- Offline, the Apple apps check photo quality and duplicates within the current selection; checking against the full library requires a server connection.
- A flagged folder or feeder load pauses before importing any cards. Choose **Later** to leave it paused, **Review scans** to resume, or **Stop before adding** to cancel (folder files stay untouched; feeder pages are saved for retry).
- If a prepared feeder rescan fails before capturing a page, retry with the same card or cancel the rescan. Saved feeder pages can be retried from **Add cards** (and cannot be discarded while a retry is running).
- Dismissing a quality reminder on a saved card can be undone in **Activity**. Missing sides and pair conflicts remain open for review.

---

## Activity History, Conflicts & Recovery

Open **Activity** from the dashboard or any card to inspect before/after diffs:

- **Undo change** reverses identity decisions (and their price lookups), card edits, copy/rescan decisions, rotations, or scan repairs (an exchange restores both cards together).
- **Deleted cards → Restore card** recovers the catalogue entry, scan images, and saved review state. On the web, **Cards → Select** (**Select shown** selects loaded cards matching active filters) supports bulk deletion with single-click **Undo**.
- Measurement runs link to **Review measurements** for batch/individual undo controls.
- **Multi-device conflicts:** If another device saved first, compare your draft against saved values and choose **Keep saved values** or **Apply my edits**. Undoing checks current card/scan state and requires undoing newer edits on the same cards first. Prices that were looked up again and AI grades that arrived meanwhile are not edits.
- **Library identity protection:** If a server address switches to a different library while a browser tab holds an unsaved draft, the tab retains its draft so you can reconnect to the original library or open the new one in a separate tab.

> [!IMPORTANT]
> **Back up the entire library folder**, including `cards.db` (which stores change history, review drafts, pull marks, grading history UUIDs, and original bytes needed for recovery). Use `card-grading-backup` rather than relying solely on `cards.csv`. Two libraries whose folders have the same name need two backup folders; the tool refuses to write one over the other, or over a backup that you opened in the app and changed (unless you have brought it back as your library since).
