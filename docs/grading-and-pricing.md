# Identification, Grading & Pricing

[← Project README](../README.md) · [Documentation Index](README.md)

This guide covers how CardAtlas identifies cards with a local vision-language model, estimates condition and centring ceilings, explains grade confidence, orchestrates rescans and PSA submission drafts, prices cards offline, and stores library settings and catalogue metadata.

## Contents

- [Populating Checklists & Prices on Day 1](#populating-checklists--prices-on-day-1)
- [Offline identification on a Mac](#offline-identification-on-a-mac)
- [Vision Identification (VLM Reader)](#vision-identification-vlm-reader)
  - [Identify Cards Review Workspace](#identify-cards-review-workspace)
- [AI Ordinal Grader (Optional)](#ai-ordinal-grader-optional)
- [Condition & Centring Estimation](#condition--centring-estimation)
  - [Reviewing a possible miscut](#reviewing-a-possible-miscut)
  - [Closer Look](#closer-look)
- [Grade Evidence, Confidence & Measurement Reviews](#grade-evidence-confidence--measurement-reviews)
  - [Confidence Levels](#confidence-levels)
  - [Preview, Undo & Finding Reviews](#preview-undo--finding-reviews)
- [Rescan Center](#rescan-center)
- [Grading Center & PSA Submissions](#grading-center--psa-submissions)
  - [Recording a PSA Submission & Return](#recording-a-psa-submission--return)
- [Pricing & Grading Decisions](#pricing--grading-decisions)
- [Library Settings (`settings.json`)](#library-settings-settingsjson)
- [SQLite storage and spreadsheets](#sqlite-storage-and-spreadsheets)

---

## Populating Checklists & Prices on Day 1

Open **Sets → Browse checklists and prices** to see the guides already in the library, even before scanning a card. Search for a season or sport to narrow the list, then choose a set to see its checklist. Search for `1979 Gretzky #18` to compare matching cards across sets. The `#` asks for the exact number, including any regional letter. Switch **Raw** to a PSA grade to see its reference prices in US dollars. A dash means there is no usable price at that grade. Browsing leaves your collection and its totals unchanged.

A brand-new library starts without set checklists or prices. You can still scan, crop, measure `scan_grade`, and enter card details by hand. Adding checklists and prices enables automatic set matching, missing-card tracking, offline Card Show Mode lookups and local valuations.

### Option A: Add a Set from a Plain-Text List (`card-grading-sets --add`)

Create a UTF-8 text file with one card (or variation) per line using pipe-delimited prices (`ungraded|psa9|psa10`, leaving unknown prices blank). A PSA 10 price is left out when there is no PSA 9 price beside it, or when it is more than 25 times that price:

```text
Reggie Jackson #650|1.86|31.00|166.71
Graig Nettles [Craig on Back] #87|11.42|149.98|920.68
Fernando Valenzuela #140 [RC]|3.28|61.00|668.81
```

This command updates the set’s checklist and prices together in `prices.db` and rechecks existing cards.

```bash
card-grading-sets --library ./my_cards --add 1981 Fleer --list fleer81.txt --source "my-price-list"
card-grading-prices --library ./my_cards
```

#### Baseball, football, basketball and hockey

Use the same `--sport` for importing a set and listing its missing cards. CardAtlas keeps baseball under `TOPPS` and stores the other sports under `TOPPS FOOTBALL`, `TOPPS BASKETBALL` and `TOPPS HOCKEY`. A split season such as 1979–80 uses its starting year. O-Pee-Chee hockey has its own checklist and prices, even when the Topps card has the same year, number and player.

```bash
card-grading-sets --library ./my_cards --sport football --add 1976 Topps --list football76.txt --source "My football guide"
card-grading-sets --library ./my_cards --sport football --add 1981 "Fleer Team Action" --list team81.txt --source "My Team Action guide"
card-grading-sets --library ./my_cards --sport football --missing 1976 Topps
card-grading-sets --library ./my_cards --sport basketball --add 1981-82 Topps --list basketball81.txt --source "My basketball guide"
card-grading-sets --library ./my_cards --sport hockey --add 1979-80 O-Pee-Chee --list hockey79.txt --source "My hockey guide"
card-grading-sets --library ./my_cards --sport hockey --missing 1979 O-Pee-Chee --output missing.csv
```

To import several seasons together, repeat `--add` and `--list` in the same order. Run one command per sport. Give a shared `--source` or one per file. CardAtlas checks every file before replacing any set, merges the two CSVs once, then checks existing cards once. Each file replaces the named set, so combine multiple series of the same set in one file.

```bash
card-grading-sets --library ./my_cards --sport basketball \
  --add 1986-87 Fleer --list fleer86.txt --source "1986 Fleer list" \
  --add 1991-92 "Upper Deck" --list upperdeck91.txt --source "1991 Upper Deck list"
```

For 1981–82 Topps, use `E67` or `W67` for the East and West cards and `M67` for a Midwest basketball card. Guide search and import also accept `67E` and `MW67`. The importer can read `#67 [West]` as well. A number alone cannot identify the region.

For an intact 1980–81 Topps basketball panel, enter all three numbers in left-to-right order, such as `#34-174-139`. A separated player card has a different value. Keep separated cards in their own list under a distinct series name. When two different checklist cards share a printed number, use their checklist identifiers, such as `267A` and `267B` in 1975–76 O-Pee-Chee hockey.

In the guide, `1986 Topps baseball #57` finds both `57A` and `57B` when the checklist has that pair and no plain `57`. Include a player name or a suffix to narrow it down. Keep the letter on a Traded or Update card. For example, search `#11T` or `#U-27`. Fleer Update also accepts `#U27`. A single letter such as `#A` is valid for lettered cards.

The original three price columns still work. The full order is `name #number|raw|9|10|8|7|6|price source|5|4|3|2|1`. Leave missing quotes blank. A line's optional price source overrides the list source for that printing. When a full set is replaced, earlier prices for grades 1 through 8 can carry forward for the same player and variation. The offline guide carries all quoted grades.

For a partial list, add `--fill-prices` to the usual `--add` command. This fills only empty cells in existing guide rows. Each printing must match the year, maker, number and full player or variation label exactly. An unknown or ambiguous printing stops the import before it writes. The original checklist and quotes stay in place. Each addition carries its own date and source. Run **Prices** again to refresh scanned cards.

```sh
card-grading-sets --library my_cards --add 1971 Topps --list missing-grades.txt --source "Sold listings" --fill-prices
```

For manual identification, choose the full set label. When a reader reports only the maker, CardAtlas can qualify the sport if both faces agree on the full name and the printed number selects a single matching sport for that maker and year. If the publisher is unclear, check the imprint on the back before choosing a set. A card held for physical cut review keeps its identity and stays out of standard pricing until the review is cleared.

### Option B: Import a SportsCardsPro / PriceCharting CSV (`card-grading-prices --import_csv`)

```bash
card-grading-prices --library ./my_cards --import_csv ~/Downloads/price-guide.csv --sport baseball
card-grading-prices --library ./my_cards --db_stats
```

A price import or fetch updates the cards it names and leaves other cards in the set alone. When two sources cover the same printing, the later `as_of` date wins and the local guide wins a tie. Missing PSA 6–8 quotes can come from the other source. The `import-sets` command described below replaces both complete local lists.

---

## Offline identification on a Mac

From the project root with an editable install, build the on-device reader. Start a separate local server only for a new pilot library or a test copy that has no other writer. Use an unused port. Leave any existing service alone.

```bash
swift build --package-path apple -c release --product CardAtlasReader
card-grading-app --library ./pilot_library --host 127.0.0.1 --port 0 --no_browser --mac-reader-only
```

Open only the address printed by this successful start. Port zero lets macOS choose an available port. Verify **Mac reader only** and the active library before importing. If startup failed, leave other running services alone. This choice binds to this Mac and disables external reader and grader requests, background model work, price downloads and online price lookups for this session. It leaves saved server addresses and the usual auto setting alone. Local CSV files and manual review remain available. Scanner discovery and any confirmed feed are separate operations. The older `--mac-reader` switch offers the reader alongside configured services and can still run background model jobs.

In **Tools**, pick a box or all cards. Use a fresh library with the matching local sports checklist and free guide. In **Tools → Identify cards**, choose **Read & price … unread on Mac** or **Read & price this card on Mac** for eligible saved pairs. The bulk button takes up to 500 eligible unread cards at a time. The control needs the opt-in server and a current view of the saved cards. Opening a library alone does not run this reader.

For sets such as 1975 Topps and Topps Mini, CardAtlas checks the pixel dimensions and scan resolution of both faces. At 300 dpi, the card itself is about 750 pixels wide for a standard card and 675 for a Mini. Both scans must indicate the same size, and both checklist entries must agree on the player, year and number. A phone photo’s print resolution cannot establish the physical size.

Size resolves only the edition. If the same player has a similar number in another year, the Mac reader checks the printed number in two close-ups. A missing back name, a competing printing or an inconsistent scan stays in review. Resolving the edition preserves the orientation and corner readings of already measured scans.

For an earlier Mac suggestion that asked only about size, reopen **Identify cards** to see the measured edition. Check both images before confirming. An existing draft keeps its original reading until you decide.

Compare the printed number, player or team, year, manufacturer and exact set on the two faces. Resolve conflicts and variants individually. Preserve separate copies even when the printing matches. A held or unread card can be reviewed from the files without another physical scan. This reader and local guide lookups do not require the optional model servers below.

## Vision Identification (VLM Reader)

CardAtlas identifies cards via any OpenAI-compatible vision-language endpoint—such as [vLLM](https://docs.vllm.ai) serving `Qwen/Qwen2.5-VL-7B-Instruct`:

```bash
# Serve the vision reader
vllm serve Qwen/Qwen2.5-VL-7B-Instruct --served-model-name card-reader --port 8001 \
  --max-model-len 8192 --limit-mm-per-prompt '{"image": 2}'

# Run CLI identification across one or more endpoints
card-grading-identify --library ./my_cards --url http://localhost:8001,http://localhost:8002
```

### How Identification Works

- **Auto-orientation & extraction:** Detects upright fronts and backs (learning stack orientation from the first cards of a feeder load to cut VLM calls), extracts player, team, position, year, maker, and card number, and generates a canonical `card_code` (e.g., `1981-FLEER-371-NICOSIA`).
- **Checklist matching** checks OCR spellings against `prices.db`, separates team and checklist cards, and routes `mini` scans to `<MAKER> MINI` sets.
- Two sports can share a year, maker and number. When both faces agree on a full name and the printed number matches the reading, CardAtlas keeps that identity for review, unless the lists have that very player's card and only a detail was read differently: a letter of the name, the maker's initials (`T.C.G.` is Topps) or the year of a mini are put right, and a number or a year that is slightly off waits for you with a note that names the card. A feeder load of the same maker can settle the year. Automatic suggestions require the matching name and number; only in the set that was read may one digit of the number differ. An unrelated listing cannot supply a price or count toward that checklist. You can still search the full checklist by hand.
- **Stack-context disambiguation:** Older cards often omit the year or abbreviate the maker (e.g., `T.C.G.`), and team/rookie/leader/checklist cards lack a single player name. When at least 4 in 5 identified cards in the same feeder load belong to one set, CardAtlas checks that set's checklist for the matching card number if it agrees with what was read.
- **Watchlist & hand overrides:** Matches players listed in `watchlist.csv` (seeded on first run). Any manual edit in the app marks `read_by = hand` so future `--redo` runs never overwrite your corrections. A second reading that gives less than is known of a card, and nothing else, changes nothing.
- **Full names on the back:** 1975 Topps and Topps Mini print a player's full name on the back (`DARRELL WAYNE EVANS`) and the usual one on the front (`DARRELL EVANS`). CardAtlas takes them for one player when the list of the set has exactly the front's name under the number on the back and both sides give the same surname; a mother's surname in brackets does not count. The card gets the listed name, and `read_listed` records that the list settled it. Cards already on hold for this are settled at the next check against the lists, unless you have a draft open for them. Two spellings that the list has as separate printings at one number stay with you.
- **What the lists cannot settle stays with you:** A card whose front and back name two different players, or whose number is one digit off that player's own card, gets no identity until you have looked at it. A card of a set that the lists lack (1970s O-Pee-Chee, for example) keeps the year and maker that were read, even when a listed set has the same player under the same number, as long as the lists have a card of that number by its maker (of some other year). A maker that no list has one by counts as misread. Only when that is a set of the same maker, one year or one digit off, the year may have been misread and the card waits for you. The set of a feeder load is only used when at least 5 of its cards were identified as cards of that set.
- **Resilient server health checks:** Configure reader URL(s) and model name in **Tools → Model servers**. Before sending requests, CardAtlas probes `/v1/models` (2 s timeout). If offline, measuring and pricing still run, unread cards stay queued, and they are processed automatically when the server returns.

### Identify Cards Review Workspace

Open **Identify cards** from Home or Tools to review cards needing an identity (by box or across the whole library):

- **Unread** holds new scans. **Read missing** triggers the connected VLM reader; the Apple apps can also read on-device using Apple Vision. Readings stay as persistent drafts (along with **Review later**) across restarts, and automatic reads skip pending drafts and hand-entered identities.
- Candidates explain which printed clues matched, show local ungraded prices when available, and rank using the box's dominant set. Distinguishing Mini vs. Standard size requires calibrated scans on both faces—a camera photo alone cannot decide.
- Tabs separate **Suggestions** (clean matches), **Check details** (uncertain names, checklists, multi-player cards), and **Conflicts** (front/back disagreements, counted once per card—always compare against the physical card before confirming).
- **Confirm** saves the identity, looks up local prices, and advances. Bulk price updates skip pending drafts and **Review later** items until confirmed.
- **Keyboard shortcuts (Web & Mac, inactive while typing):** `←` / `→` navigate cards · `1`–`4` confirm candidate · `E` edit details · `L` defer/return.

---

## AI Ordinal Grader (Optional)

In addition to deterministic scan measurements (`scan_grade`), CardAtlas can query an external AI grader endpoint (`grader_url` in **Tools → Model servers** or `--grader-url`) that returns PSA 1–10 probability distributions.

> [!NOTE]
> **Pretrained grader weights are not distributed in this repository** because the underlying auction/slab training datasets are private (see [Private Research & Source Permissions](research.md)). CardAtlas runs completely without an AI grader—using `scan_grade`, centring, corner wear, and **My own grade**.

If you train your own model using the v7 pipeline (see [V7 Training Guide](training_v7.md)), serve it locally with:

```bash
HF_HUB_OFFLINE=1 python scripts/serve_convnext_grader.py \
  --v7-run "$RUN_DIR" --validation-dir "$RELEASE_DIR" --host 127.0.0.1 --port 8002
```

Then pass `--grader-url http://127.0.0.1:8002` to `card-grading-app` (or set it under **Tools → Model servers**).

---

## Condition & Centring Estimation

When the evidence supports it, `scan_grade` is the lower of the front centring and condition ceilings. It can rule out a higher grade. It cannot predict a professional grade or certify the condition of an unseen area. Protected images, disputed pairs, unverified scanner evidence and possible miscuts can pause the estimate.

- **Centring:** Measures front and back borders across plain white/cream borders, two-tone **1975 Topps / 1975 Topps Mini** borders (calibrated to the asymmetric white inner frame), and dark **1971 Topps** black borders against PSA limits:
  - PSA 10: `60/40` · PSA 9: `65/35` · PSA 8: `70/30` · PSA 7: `75/25`
- **Corners & border marks:** Measures corner wear (in millimetres) and border discolouration/chipping (white/cream, two-tone, and black borders with exposed tan cardboard).
- Each corner needs visible paper edges meeting at the tip. An excluded feed edge, a shadow, a printed border or a plastic rim cannot establish missing paper. Measurable wear can still limit the condition even if the centring or combined ceiling is unavailable.
- `corners_seen` and `back_corners_seen` count measured sites separately, from 0 to 4 per face. A blank means no saved count. Incomplete or coarse coverage cannot support a 10. All four sites on **both** faces must be seen at 500 dpi or finer, and the scan must pass the evidence checks. With no measured front tips, the condition limit remains unknown unless another visible defect already limits it to 8 or below.
- Inspect the [original transfer and backing](scanning-and-hardware.md#originals-and-recovery) separately from the counts. An apparent eight-corner result can still lack the required 0.5 mm of backing. A phone’s export dpi cannot certify physical scale. Use photos to inspect what is visible and keep protected images out of automatic grading.
- **Physical limits of scanning:** Flat scans cannot reliably detect surface gloss loss or hairline scratches. Use `scan_grade` to shortlist sharp candidates, then inspect them under angled light in hand.

### Reviewing a possible miscut

Keep the printed player and number as the identity. A manufacturing error can affect just one physical copy. If another design appears beyond the paper border, inspect the same edge on the back and check where the physical card ends. An image that simply ends at the first scan row provides too little evidence. The [PSA FAQ](https://www.psacard.com/support/faq) describes the distinction between a miscut and ordinary off-centering.

CardAtlas can flag a **Possible miscut** when it sees a narrow band of extra print on both faces with scanner backing beyond it. This check can miss a cut, particularly at the leading edge. You can also flag it under **Edit → Physical cut**. Choose **Mark as miscut** after inspecting the card, or **Clear flag** to resume standard estimates. The flag follows linked rescans of that copy. Other copies with the same number keep their own status.

While flagged, the card retains its scans, identity, personal grade, value and manual prices. Standard centering, automatic grades and ordinary guide quotes stay off the review screen. Compare similar miscuts individually. A scan alone cannot authenticate a factory cut or establish an error premium.

### Closer Look

**Closer look** highlights potential grading candidates where another view might clarify front corners, resolution or tips measured below 500 dpi on either face. This list depends on estimated value and grading costs. Also check [the import summary](user-guide.md#finish-a-stack-import-summary) for incomplete evidence on other cards. Review the saved images first.

Use [Rescan Center](#rescan-center) to check the exact physical copy. Choose photos or existing files for unsuitable cards. Keep all plastic out of the rollers and [mark protected images separately](user-guide.md#cards-in-sleeves-or-holders). If a suitable loose paper card still needs a physical [FF-680W pilot](controlled-intake.md) second look, it requires fresh confirmation for one card at 600 dpi duplex. Keep the same face up and turn that copy 180° flat so the other edge leads. Review both faces and confirm the copy before linking. Print alignment alone cannot distinguish identical copies. A complete linked measurement can still leave AI grading paused on an incomplete image pair.

---

## Grade Evidence, Confidence & Measurement Reviews

Select **Why?** or the confidence badge on any card to open **Grade evidence and confidence**:

- **My own grade**, a current **AI estimate** and a **Scan ceiling (≤)** are distinct. A saved personal grade takes priority. An incomplete or disputed scan can pause an estimate or gain calculation even when raw guide prices are available.
- **Front centering** and **Condition** each list their individual ceiling; the lower one sets `scan_grade` (ties below 10 are flagged). Note that the AI model outputs grade probabilities rather than per-defect deductions. When all 10 probabilities are present, the displayed grade range is the shortest consecutive interval containing the prediction that covers at least 80% of model probability.
- **Would another scan help?** can suggest measuring existing images, checking the physical card or obtaining another view. Resolve pair warnings first. A recommendation never authorizes a feed. Use [the media limits](scanning-and-hardware.md#before-any-feeder-pass) for any new pass. For camera photos, wear is approximate and physical millimetres are omitted.
- **Feed-edge ties:** When the feed edge is ambiguous, CardAtlas evaluates every equally supported choice across both faces (up to 16 combinations across linked rescans) and reports alternative ceilings in `feed_edge_ceilings`.
- **Filters in Cards:** Filter by **Feed edge changes grade**, **AI above scan ceiling**, **Low confidence**, or **Rescan recommended**. Rotating a scan clears its prior AI prediction so the next pass scores the corrected orientation.

### Confidence Levels

These rule-based review labels indicate evidence quality (they are not calibrated against human grading outcomes):

| Level | Criteria |
| --- | --- |
| **Unrated** | Protected images and possible miscuts. Also typical when neither a scan ceiling nor a usable AI estimate is available. Check any hold reason. |
| **Low** | Examples include disputed pairs, missing or outdated measurements, too few visible corners, unstable feed-edge checks, a prediction above the scan ceiling or less than 50% model probability within one grade. |
| **High** | Complete, fine corner evidence on both faces at 500 dpi or higher, a clear feed-edge check and no active grading hold. A model prediction also needs at least 80% probability within one grade. |
| **Moderate** | Other supported cases, such as a stable feed-edge tie or a prediction with no usable probability distribution. |

### Preview, Undo & Finding Reviews

For a rounded printed frame such as 1981 Fleer, try **Tools → Preview** on the saved scans first. CardAtlas checks the ink around the photograph separately from the paper edge. If the paper edge is still unclear, look for at least 0.5 mm of real scanner backing on both sides of each corner. That is 6 pixels at 300 dpi or 12 at 600 dpi. Adding a digital border cannot recover missing edges.

Two backs can both display **90/10** even when one falls just above the 90% limit. CardAtlas saves the back grade limit before rounding and checks it separately from corner wear. When an older result is ambiguous, CardAtlas tries to reproduce the original measurement from the saved images before allowing a grade 9 back. If it cannot verify the earlier limit, the change stays blocked.

For linked scans, a fresh measurement can correct an unsupported corner count after manual review. A verified count, a stricter grade limit or a recorded defect on either pass still takes precedence. CardAtlas checks the contributing scans again when you apply the change.

- **Preview measurements:** Use **Measure scans** on a card or **Tools → Preview** to test updated measurement logic without touching saved grades or hardware. The *older-measurements* notice targets only cards still needing updated corner/edge checks (skipping cards already awaiting a rescan).
- **Measurement history:** Open **Tools → Measurement history** to inspect previous vs. proposed ceilings, findings, confidence, and corner counts. **Apply** saves a proposal; **Keep current** dismisses it. Proposals that lose critical evidence are marked **Protected**, added to the pull list, and blocked even in batch apply. **Undo** reverses single cards or entire batches (clear filters to reveal whole-batch controls) without altering your personal grade, AI estimate, prices, or triage.
- **Finding reviews:** Select **Findings** to jump to numbered regions on original pixels (**Hide guide** toggles overlays). **Limits grade** marks measurements setting the ceiling; possible creases, scratches, or print marks prompt in-hand checks without automatically lowering the ceiling. Record labels under **Your assessment** (**Unreviewed** clears them)—saved in `<library>/finding-reviews/` keyed by card, side, image SHA-256, and finding without touching images, grades, or training labels.

---

## Rescan Center

Use **Tools → Rescan Center** to work through cards individually. Check saved files and [resolve interrupted loads](user-guide.md#recover-a-stopped-or-uncertain-pass) before requesting any new image.

1. **Pull list** shows why each card needs review, its location and the affected areas. Sort by **Box order** or **Priority**. Use **Mark pulled** to track the exact copy. A review flag never makes a protected card eligible for a feeder or a linked measurement.
2. **Guided sessions** let you check one copy at a time. For images of a loose card, use **Choose photos** or **Import folder**. Import images taken through plastic separately with [protection enabled](user-guide.md#cards-in-sleeves-or-holders). For a suitable, separately authorized physical second look, follow the [controlled intake procedure](controlled-intake.md). Preparing a capture or selecting **Prepare another capture** gives no permission to start the feeder.
3. **Compare cards** lets you find a copy by player, box or exact `#number`. **Prepare rescan** records the intended original. Check both faces, printing, physical cut and wear against that copy. If another device advances the session, review the saved capture before using it.
4. In **Matches**, confirm the physical copy for any fresh capture, even with a prepared target. An exact replay of both original digital files may link automatically after validation. A matching name, number or crop alone cannot establish the same physical copy. Compare **Front** and **Back**. Choose **Confirm same copy** only when certain. Use **Keep separate** for another copy or leave an unresolved match open.
5. Compare saved and combined counts, confirmed backing and limits. Use **Review originals** where available. **Accept & continue** applies only when the requested evidence is available. Otherwise keep the saved result, **Skip** or **Set aside**. **Done** pauses the session. Linked rescans preserve both captures and count as one physical copy.

---

## Reading the card summary

Open a card to compare its raw guide price with the price at your saved grade or, if you have no grade recorded, the AI estimate. The scan limit is the highest grade the measurements support. It cannot select a price by itself. A quote above the limit is hypothetical and triggers a grade check. A possible miscut pauses the standard comparison so you can look for copies with a similar cut.

**After fee** subtracts the library's grading fee from the quoted sale price. **Gain vs. raw** also subtracts the ungraded price. **Break-even sale** adds the fee to the raw price. For example, a $12 quote, $25 fee and $4.25 raw value give −$13 after the fee, −$17.25 vs. raw and a $29.25 break-even sale. Shipping, insurance and selling expenses are excluded. A dash means an input is missing. An exact-grade quote never uses a neighboring grade.

The recommendation also considers evidence quality and the range of likely grades. With gaps in the model's price coverage, CardAtlas can recommend **Keep raw** if every grade from the low end of the model range through the scan limit has a quote below break-even. It requires complete coverage to recommend paying for grading based on the model. Recording an owner grade selects the matching quote. Neither the estimate nor the recommendation queues the card.

## Grading Center & PSA Submissions

Open **Grading center** from Home, Tools, or any card (**Cards** opens on grading opportunities; switch to **All copies** to search everything):

1. **Inspect in hand:** Fix mismatched scans or uncertain identities first, and measure existing scans before rescanning. Under **In-hand inspection**, tilt both sides under light and log corners, edges, surface, scratches, creases, and gloss (partial checks and notes save as drafts).
2. **Compare prices** across grades 1–10. **Net** deducts grading costs. **Vs. raw** also deducts raw value. Break-even and target-gain grades use available quotes within the measured ceiling (`—` means unknown).
3. **Build a Draft:** Open **Draft**, enter total budget, round-trip shipping, and insurance (per-card fee and gain target come from library settings). Add copies manually or review budget-fitting suggestions. Shipping and insurance split across the exact selected copies down to the cent. Incomplete checks, modified copies, insufficient gain, or budget overruns block confirmation.
4. **Shortlist to PSA queue:** Confirming updates your local **PSA queue** shortlist (reversible with **Undo**) without contacting PSA.
5. **Track Returns:** **Returns** compares recorded PSA results against the prediction frozen at submission, flagging systematic high/low bias per model and keeping unscored returns separate from exact matches.

### Recording a PSA Submission & Return

Open **Cards → Card history** (web or Apple app):

- When you physically ship a copy, select **Record PSA submission**. CardAtlas freezes the current estimate, model ID, scan measurements, and image hashes, removes the copy from the shortlist, and makes no external request to PSA.
- When it returns, select **Record returned grade** and verify the certificate and grade against the slab or PSA grade report. Comparisons always evaluate against the frozen submission snapshot even if you re-measured later.
- Filter by **At PSA** or **Returned from PSA** on the web, or check the submission queue on Apple devices.
- While a copy is at PSA it is not listed as worth grading, neither the pull list nor the Rescan Center asks for it, and it cannot be queued again. Its place reads **At PSA**, and once you record the return, the PSA grade and certificate.

> [!IMPORTANT]
> Permanent copy UUIDs and PSA grading history live in `cards.db` and are omitted from CSV exports. Always back up the full library database alongside your scans. See [Private Research & Source Permissions](research.md#grading-history-in-the-personal-library) for full provenance rules.

---

## Pricing & Grading Decisions

```bash
card-grading-prices --library ./my_cards
card-grading-prices --library ./my_cards --import_csv ~/Downloads/price-guide.csv --sport baseball
card-grading-prices --library ./my_cards --api          # uses PRICECHARTING_TOKEN
card-grading-prices --library ./my_cards --db_stats
```

- **Offline prices** live in `my_cards/prices.db` alongside the checklists. The local guide and imported SportsCardsPro or PriceCharting records keep their own sources. You can populate and refresh the guide from free lists offline.
- **Price overrides** work for raw and graded prices from 1 through 10. Prices entered manually in the UI are marked `entered by hand` and preserved across price refreshes unless you explicitly opt to replace them.
- **Outlier protection:** If a card's PSA 9 price exceeds **10×** the set's typical PSA 9-to-raw multiple, neither the PSA 9 nor PSA 10 quote is applied to the card (preventing one freak sale from distorting grading advice; the price note explains the exclusion).
- **Quote sources.** Check the exact printing, number and source. A price for the wrong series or a competing printing is unsafe even when the name and year match. An ungraded observation supports only the raw comparison. Keep missing or withdrawn amounts blank. A new blank is a reason to recheck the source before relying on an older quote.
- **Expected gain** weights outcomes by the model probabilities. For a scanned card, a grade with positive probability above the measured limit or without an exact price pauses the automatic comparison. Preserve the probabilities and any individual quotes for review. Do not substitute a neighboring price to make a submission decision.
- **Grading verdict (`prices.py` & `condition.py`):**
  - **Worth grading** requires the gain at the selected grade to meet `min_gain` after the fee and raw value. For an automated recommendation on a scanned card, the fully quoted model average must also be positive and meet that threshold. A scan ceiling alone cannot select a sale price. Your own grade selects a separate exact-grade comparison subject to the evidence checks. A manual comparison with no images cannot establish the condition of a physical copy.
  - **Long shot (*Pays only in a top grade*):** Only clears `min_gain` at a grade higher than the judged grade.
  - **Set aside:** Flags cards to pull from storage based on raw value (`>= keep_value`), grading profit, a valuable variation, or watchlist membership.
- **Small sets:** Outlier protection needs at least 30 cards of the set with both an ungraded and a PSA 9 price. In a set with fewer, check a PSA 9 price that looks too good yourself.

---

## Library Settings (`settings.json`)

Stored per library in `<library>/settings.json` and editable via **Add cards** and **Tools**:

| Key | Default | Description |
| --- | --- | --- |
| `fee` | `25` | Cost to grade one card ($) |
| `min_gain` | `50` | Minimum net profit required to flag a card as worth grading ($) |
| `keep_value` | `5` | Minimum raw value to flag a card as **Set aside** ($) |
| `auto` | `true` | Automatically run background reading, set matching, pricing, and AI grading after scans (when `false`, new scans are only measured until **Run all steps**) |
| `notify` | `true` | Send macOS desktop notifications when cards are flagged to set aside (ignored on headless servers) |
| `reader_url` | CLI `--url` (`http://localhost:8001`) | VLM reader endpoint(s); comma-separated URLs share work |
| `reader_model` | `card-reader` | Served model name for the VLM reader |
| `grader_url` | CLI `--grader-url` (`http://192.168.4.213:8002`, the author's own) | AI grader endpoint (ConvNeXt-V2 / ensemble returning PSA 1–10 probabilities) |

---

## SQLite storage and spreadsheets

CardAtlas stores cards and their history in `cards.db`. It stores set checklists and prices in `prices.db`. **Back up the whole library with `card-grading-backup` before upgrading or importing edits.** Keep the databases with the images and the rest of the library. You can back up a reference database before scanning your first card. A spreadsheet export includes the current rows only.

An existing database takes precedence over old spreadsheets. If a catalogue or local reference list has never been imported, CardAtlas can load it once from `cards.csv`, `checklist.csv` or `price_guide.csv` on first use. It leaves the files in place. Later edits to those files, or removing them, have no effect on the saved data in normal operation. The separate `watchlist.csv` still controls player alerts.

### Inspect a card or export a snapshot

```bash
card-grading-storage --library ./my_cards history box01-0042
card-grading-storage --library ./my_cards export ./sheets
```

`history` returns JSON with the recorded scans and each version of the measurements, identification and grades. The current scan is marked `current`. Older libraries start with a baseline of the values saved at upgrade time. Changes before the upgrade cannot be reconstructed from that baseline.

Choose a **new folder** for each export. It includes `cards.csv` and, when a reference database is present, the local `checklist.csv` and `price_guide.csv`. Imported third-party quotes, images, review drafts and undo records stay in the library. From a source checkout you can use `python -m card_grading.interchange` in place of `card-grading-storage`.

### Import spreadsheet edits

Save the files as UTF-8. Choose the command for the data you edited.

```bash
card-grading-storage --library ./my_cards import-cards ./sheets/cards.csv
card-grading-storage --library ./my_cards import-sets ./sheets
```

- **Card edits** match on a unique, nonempty `card_id`. Existing cards keep their order. New IDs append cards. Omitted cards and columns stay unchanged. An empty cell clears that field. To protect recent app edits, include only the rows and columns you intend to change. You can undo a card import in **Activity**.
- **Set imports** replace **both complete local lists** in one transaction. Keep the full exported headers and every set you want to retain. A missing or malformed file cancels the import. For a single set, use `card-grading-sets --add`. For partial prices, use `--fill-prices` with the appropriate set list. Keep a backup to recover from an unintended replacement.

### Legacy spreadsheet mirroring

For a workflow that still edits files inside the library, set `CARD_GRADING_CSV_MIRROR=1` consistently for all processes using it. This re-enables automatic CSV updates and imports. In this mode an external edit can replace newer data and removing a reference file can remove the entries it supplied. `CARD_GRADING_NO_CSV_SYNC=1` disables only automatic card exports in this mode.

If you have already edited the library in SQLite, leave mirroring off while you prepare a fresh export. Preserve old spreadsheets elsewhere. Move the old `cards.csv` out of the library so the next mirrored save creates a current copy. If you have local reference lists, copy the two fresh set files into the library and run `card-grading-storage --library ./my_cards import-sets ./my_cards` before switching on the mirror.

### Catalogue export columns

| Column(s) | Description |
| --- | --- |
| `card_id`, `batch`, `position` | Unique scan ID (`box01-0042`), box/batch name, and stack sequence position |
| `front_file`, `back_file`, `dpi`, `scanned_at`, `card_size` | Relative image paths, scan DPI, timestamp, and `standard` / `mini` classification |
| `sides`, `status`, `note` | Front/back verification (`checked` / `by hand`), `ok` / `needs_review`, and scan notes |
| `miscut` | Physical cut review for a copy. Blank means unflagged, `review` means possible miscut, and `marked` records the collector's assessment. |
| `fingerprint`, `same_as`, `duplicate`, `second_look` | Perceptual duplicate detection, copy/rescan link, and second-look pairing state |
| `rescan_target`, `rescan_stamp`, `rescan_code`, `rescan_suggestion`, `rescan_reason`, `rescan_moved` | Targeted original ID, capture timestamp, identity, suggested match, rescan reason, and the values that moved to the original (JSON) |
| `rescan_step`, `rescan_sites`, `rescan_run` | Guided rescan step, requested inspection areas, and measurement review run ID |
| `capture_source`, `read_source`, `read_front`, `read_back`, `read_number`, `read_size`, `read_warning`, `read_listed` | Capture source, reader engine, printed clues read from each side, and the listed name that settled two spellings |
| `measured_sites`, `measurement_revision` | Observed measurement sites and the review revision that last updated measurements |
| `year`, `brand`, `card_number`, `player`, `card_code` | Canonical card identity |
| `team`, `player_position`, `identify_note`, `read_by`, `alert` | Normalized team/position, unread notes, `hand` override flag, and watchlist alerts |
| `centering_left_right`, `centering_top_bottom`, `centering_worst` | Front border ratios (e.g., `45/55`) and worst side percentage |
| `back_centering_grade` | When the back border limits the grade, the scan records 8 or 9 before rounding the displayed percentages. Older scans can have a blank value. |
| `condition_grade`, `condition_note`, `corner_wear`, `border_marks` | Condition ceiling, limiting notes, worst corner wear (mm), and border marks |
| `corners_seen`, `back_corners_seen`, `scan_grade` | Measurable front/back corner counts (`0`–`4` or blank) and combined scan ceiling |
| `feed_edge_ceilings` | JSON list of distinct ceilings across tied feed edges (primary first; `null` element = missing; `[]` = no tie; standalone `null` = too many combinations; blank = unchecked) |
| `price_ungraded`, `price_psa1` … `price_psa10`, `price_dearest` | Applied local prices and dearest variation ungraded quote |
| `price_product`, `price_note`, `priced_at` | Price source product name, exclusion/missing-price note, and pricing date |
| `own_grade`, `value`, `rarity`, `category` | Owner's personal grade, custom value, and collector tags |
| `kept_apart`, `triage` | `yes` once pulled to set aside; triage decision (`evaluate`, `submit`, `pass`) |
