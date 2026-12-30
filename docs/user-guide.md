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
  - [Recover a stopped or uncertain pass](#recover-a-stopped-or-uncertain-pass)
- [Activity History, Conflicts & Recovery](#activity-history-conflicts--recovery)

---

## Try One Card in a Browser

1. Start the local server and open **Add cards** (an empty library opens there automatically):
   ```bash
   card-grading-app --library ./my_cards
   ```
2. Keep the default box name **`box01`** or enter your own (for example, `1981-Fleer`). Box names must start with a letter or digit and may contain letters, digits, single dots, dashes, and underscores.
3. Select **Photos** and choose a JPG or PNG of the card's front with all four edges and corners visible. Choose **Add back** to attach the reverse side. Each selected photo starts a separate card unless you enable **Pair fronts and backs**. Check the preview before saving. Choose **Loose paper only** for verified uncovered paper. Use **Protected or unsure** for everything else.
4. Select **Add 1 card**, then **Review import**. Select the card's picture to open it, inspect the scans and magnify a corner. Use **Add details** to enter player, year, maker, and card number by hand (**Edit** opens the same fields on an already-identified card). Changes save automatically when you leave each field.
5. Find the card again in **Cards**. Use `#58` for an exact card number match, or combine queries like `Ryan #58`.

> [!NOTE]
> **Browser upload behavior & limits:**
> - Photos stay in the browser until you choose to add them. The connected library validates the selection before saving; if a photo is flagged, replace that side or choose **Add anyway**.
> - A single browser upload supports up to **40 cards** and **37 MB** of images.
> - For a **photo upload** with a lost response, check the library first. If needed, retry the same selection in the same tab to reuse its upload ID. Closing or reloading the tab clears that selection. A feeder interruption requires [a different recovery check](#recover-a-stopped-or-uncertain-pass).

---

## Cards in sleeves or holders

**Never put plastic or a protected card through the feeder.** This includes penny sleeves, top loaders, rigid or magnetic holders, slabs and other covers. Keep valuable, graded, thick, coated, damaged and uncertain stock out as well. Choose a photograph or existing image files. If protection hides the paper boundary, its visible rim cannot establish card condition.

1. Open **Add cards** and choose **Photos** or **Folder**. Use a photo of each face or files you already have. Leave space around the whole holder so you can check the crop.
2. On the web choose **Protected or unsure**. On Apple choose **Sleeve, holder or unsure**. This applies to the whole import. Include thin sleeves, reflections or tight crops where the edge is uncertain. Plastic may be invisible in a photo. Import verified uncovered paper separately using **Loose paper only** on the web or **Loose paper, no plastic** on Apple.
3. Check the paired faces and add the cards. In **Cards**, filter by **Protected cards**. Compare the working crop with **Original front** or **Original back**. If the matching set is uncertain, choose **Review identity** and check the printed maker and number before confirming. You can check prices and record your own grade.
4. For an existing card, open **Details** and choose **Mark as protected**. This clears automatic measurements and AI estimates. A later edit cannot recover source pixels that were never imported. On Apple devices use **Edit protection** or **Edit details → Image protection**.

A protected image can hide wear or reflect a light that looks like damage. The app leaves it out of automatic grading, measurement comparisons and calibration results. It also keeps it separate from second looks. If both saved faces really show a loose card and detection was mistaken, choose **Confirm loose card** (Apple apps use **Loose card**). Removing the holder after taking the photo does not change what the saved image shows.

Check protection again when processing saved files. If the library server lacks protection support, leave the files intact and update it before importing. Never turn protection off to unlock a feeder, grading or rescan action. For storage, batch behavior and command-line imports, see [Protected images](scanning-and-hardware.md#protected-images).

---

## How the Two-Lane Pipeline Works

1. The **Scanner lane** handles a confirmed feeder pass, a folder import or a photo upload. Review prompts can hold the job before it adds cards. A finished job still needs a check against the physical load.
2. The **Label & score lane** can measure eligible scans, read printed details, consult local guides and request an AI grade when the required evidence is available. Tools jobs also run here. Missing evidence, unavailable models or an uncertain match can leave individual steps unfinished.

If a model is unavailable, check the pending work and retry status. Automatic analysis retries never repeat a physical scan. If a price is missing, verify the identity and its entry in the local guide. Neither an unpriced card nor a delayed analysis job calls for refeeding.

---

## Web App Views & Grading Desk

The interface is organized around five primary views:

| View | Purpose |
| --- | --- |
| **Home** | Resume a review or rescan, flip the featured card, check the latest import and find physical copies. Linked rescans count toward the original copy. Possible duplicates count separately until resolved. |
| **Add cards** | Intake via **Photos**, **Scanner**, or **Folder** using the active box name. Also hosts **Scanner settings**, calibration, **Automatically identify and grade cards**, **Recently added**, **Set aside**, **Closer look**, and **Saved scans** for file recovery. |
| **Cards** | Switch between **Fronts**, **Backs** and **Table**. Search by text or exact `#number`, filter by box, set, grade, condition, confidence or PSA status, select cards for bulk actions and export the PSA submission queue. |
| **Sets** | Search by year or maker; sort by owned count, completion %, value, or year. Jump to **Cards**, **Duplicates**, **Check numbers** (entries outside the checklist), or **Missing** (filterable by player or exact number like `#58A`, with filtered copy/export). |
| **Tools** | **Label & score** controls (**Measure**, **Read**, **Price**, **AI grade**), model server settings, Measurement history, Quick Review, Guided cleanup, Scan repair, Rescan Center, Grading center, and library settings. |

### Check a duplex batch

For any physical pass, see [Controlled intake](controlled-intake.md) and [media limits](scanning-and-hardware.md#before-any-feeder-pass) first. The **FF-680W pilot** checks a selected count at 600 dpi duplex. **Standard** can run until the feeder is empty. Calibration creates separate test reports. Never switch modes to get around a blocked pass.

1. Keep the physical cards in order. Compare the input and output counts with **Latest import**, the job and **Saved scans**. For each duplex card expect two pages. A matching total alone cannot rule out a double feed, duplicate page or shifted back. Stop immediately for resistance, bending, jams, misfeeds, missing cards or new damage.
2. In **Cards**, select the box and sort by **Scan order**. On a phone, open **Filters**. Compare **Fronts** and **Backs** with each physical copy from first to last. Use **No back** or **No back scan** to find missing sides. Check [Scan Repair](#scan-repair) before changing a pairing.
3. Inspect both faces, all eight corner views, edge guides, backing and warnings. Compare the saved originals when a guide crosses artwork, a streak or a shadow. A corner count alone cannot establish a clear margin. Missing pixels, rotation fill and plastic provide no evidence of wear or soundness.
4. Use **Tools → Rescan Center** for cards with unresolved evidence. First check existing files and the [recovery steps](#recover-a-stopped-or-uncertain-pass). For an eligible card that still needs a new pass, prepare the exact physical copy. A pilot **Second look** is one card. For a separately approved pass, keep the same face up and turn the card 180° flat so the opposite edge goes first. Confirm that exact load before transport. For unsuitable cards, use photos or files.

Check both images, the physical copy and any distinguishing wear before linking. The same player, set and number can describe two copies. Leave an uncertain match open. Repeated views of one tip count once. Compare the proposed measurements with the saved ones before applying changes.

### Intake & Scoped Tool Notes

- **Folder** in the web app expects a path on the library computer. Choose **Fronts only** for single-sided files. FastFoto names such as `card.jpg` and `card_b.jpg` pair together. Another option is `front1.jpg` and `back1.jpg`. Keep the original images and any scanner receipts together. For HEIC or WebP, prepare JPEG copies for import and keep the originals.
- For alternating files, check the entire sequence against the physical order. Ambiguous names or gaps in numbered pages can block import. Missing sides in other layouts can still create incomplete or incorrect pairs even with an even file count. Never renumber a partial transfer to close a gap.
- Turning off **Automatically identify and grade cards** still measures new scans while pausing automatic reading, pricing, and AI grading.
- In **Tools → Label & score**, select a specific box before running **Run all steps**, a measurement preview, or a price lookup. **Look up prices** preserves hand-entered values; **Replace hand-entered prices too** asks for confirmation of the scope (**All boxes** applies to the entire library).

### Inspect and grade a card

Open a card from **Cards** to start on the face you picked. To work through a stack, filter and sort the gallery, then choose **Review** with the remaining count. The stack keeps that order and skips cards with a decision. Close and start again to resume. Once every card in the current view has a decision, **Review again** opens the whole selection.

1. **Check the scans.** Use **Front**, **Back** or **Both**. Click any image for full resolution. In **Both**, the selected face determines which corners and rotation controls you see. A missing back shows the front without changing the preferred face for the next card. If the faces may belong to different cards, [check the pair](#scan-repair) before comparing grades and prices.
2. **Read the result.** **Review** can show a scan-based limit, an AI estimate and a raw value where available. Select **Why?** to see confidence and limiting evidence. If a corner sets the limit, select the explanation to magnify it. Turn guides off to check the paper. A visible flaw can limit a grade even when other sites are unknown. An estimate cannot certify a professional grade.
3. **Check what the scanner saw.** Select **Outline** to trace detected edges, or **Inspect** for centering, findings and the [physical-edge inspector](inspection-and-diagnostics.md). A feed-edge label means that tip was excluded from measurement. Check both faces and the physical card before treating missing print as damage or a miscut. Centering pauses during cut review.
4. **Compare passes.** Opposite feeds can each measure two tips on a face and together cover all four. A linked assessment may cover eight sites while AI grading stays paused because the pair sent to the model lacks full evidence. Use **Compare rescans** (or **Compare** on small screens) to see each reading. Select a corner row to enlarge both views. **Turn right image** changes only the comparison.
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

On the web, **Captures** includes each pass. **Cards added** excludes linked rescans. **Identified**, **Priced**, **Held for review**, **Rescan needed**, **Protected** and **Scan artifacts** can overlap. Select a count to see the cards. A dash for artifacts means no findings have been reviewed. Compare the **Front** and **Back** rows. **Missing** means zero to three measured corners, and **Unknown** means no saved count. Protected cards are excluded from those rows. Check **Incomplete backing** and **Backing unknown** separately even when both rows show all four corners.

1. After scanning or uploading cards, open **Latest import**. **All imports** opens earlier loads, including separate scans into the same box. Review the counts and pending steps as the summary updates.
2. Select **Continue reviewing** inside the summary to stay scoped to that import. Verify printed details on both sides before confirming suggested names, or use **Check details** to edit. For conflicting scans, compare against the physical card and use **Verify identity** or repair the scans first.
3. For possible duplicates, compare side by side:
   - Choose **Separate copy** if you own both physical cards.
   - Choose **Same card** and confirm the rescan if you scanned one copy twice. Your own grade, value, PSA queue mark, and storage place on the later scan move to the original unless it has its own, and return when the scans are separated again. When several originals match, compare them and pick the exact physical copy.
   - The next check opens automatically; **Undo** brings back the previous comparison.
4. Return to **Import summary** to check added copies, value, cards set aside and remaining checks. Linked rescans add no extra copy or value. An empty review inbox can coexist with incomplete evidence, missing backing or pending processing.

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
3. Use **Start rescan** only with the exact copy in hand. Review the capture source and proposed measurements before changing the saved result. Keep protected images separate. Preparing a rescan gives no permission to feed a card.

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

Quality checks can flag blur, glare, clipping, missing corners, possible duplicates or mismatched sides. They cannot verify the identity of a physical copy on their own.

- Offline, the Apple apps check photo quality and duplicates within the selection. Comparing against the library requires a connection.
- When a folder or feeder job pauses, choose **Later** to leave it open, **Review scans** to resume, or **Stop before adding** to cancel. Check the original folder or **Saved scans** before taking any new action.
- Dismissing a quality reminder on a saved card can be undone in **Activity**. Missing sides and pair conflicts remain open for review.

### Recover a stopped or uncertain pass

1. **Do not reload or resubmit.** A lost response or an empty job list can follow a real feed. Keep the input and output in order. Count every card and check for damage. Return to the same library. Choose **Check jobs and saved pages** on the web or **Check jobs and saved scans** in the Apple app. Check the job, tray, recent imports and **Add cards → Saved scans**. Acknowledging the reminder only clears it.
2. For a complete saved load that has yet to be added, use **Retry import** on the web or **Process files…** on Apple. Choose the material again for that load. Use **Protected or unsure** on the web or **Protected · pause grading** on Apple if there is any doubt. If the library changes, the files change or an older server cannot verify that choice, stop and recheck the original load with a current server. These actions read files and leave the feeder idle. **Set aside** keeps an eligible load in Originals, and **Restore** returns it to Saved scans for review. Avoid **Discard** on older loads because it can delete files.
3. For an interrupted pilot, use **Check positions** when available. Verified file pairs still need a physical comparison. If **Compare cards** appears, check every expected position, including cards with missing pages. Confirm only loose copies in hand with no prior library association. Identify the front and orient both images of each complete pair. Only consecutive verified pairs from position one can be added this way. Keep all remaining cards separate and preserve the files and receipt.
4. Stop and check the original library again if anything disagrees, a page is unassigned or an addition has an uncertain result. Verified pages can still be blocked by an earlier import. Use **Check addition** on the web if offered. After a reload or on Apple, use **Check positions → Compare cards** to look up the saved card IDs. [Check the receipt and both originals](controlled-intake.md#if-a-pass-stops-or-the-result-is-uncertain). Never move pages across gaps, discard evidence or submit the load a second time. For an interrupted calibration, review its [saved session](scanning-and-hardware.md#scanner-calibration) separately.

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
