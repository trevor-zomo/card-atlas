let boxInitialized = false;
function render() { unlessHeld(drawPage); }
function drawPage() {
  const cards = state.cards || [];
  $("library").textContent = state.library || "";
  const kept = cards.filter(card => !isRescan(card));
  renderSummary(kept);

  const counts = new Map<string, number>();
  for (const {batch} of cards) if (batch) counts.set(batch, (counts.get(batch) ?? 0) + 1);
  const batches = [...counts.keys()];
  $("batches").replaceChildren(...batches.map(batch => h("option", { value: batch })));
  if (!boxInitialized && !$("batch").value) {
    const saved = remember("batch", "").trim();
    $("batch").value = boxError(saved) ? batches.findLast(name => !boxError(name)) || "box01" : saved;
  }
  boxInitialized = true;
  fillBatchSelect("fbatch", counts);
  fillBatchSelect("tbatch", counts);
  const options = (field: "rarity" | "category", starters: string[]) => [...new Set([...starters, ...cards.map(card => card[field]).filter(Boolean)])]
    .map(value => h("option", { value }));
  $("rarities").replaceChildren(...options("rarity", RARITIES));
  $("categories").replaceChildren(...options("category", CATEGORIES));

  renderIntake();
  renderReader();

  const db = state.price_db || {};
  $("priceinfo").textContent = db.guide_rows
    ? `The library's price guide has ${db.guide_rows.toLocaleString()} prices across ${db.sets} ${db.sets === 1 ? "set" : "sets"} (${(db.psa8_rows || 0).toLocaleString()} with a PSA 8 price). Cards are looked up in it by themselves.`
    : "The library has no price guide yet. Import one below, or add sets on the Sets tab.";
  $("pricedbinfo").textContent = (db.checklist_rows ? `Indexed ${db.checklist_rows.toLocaleString()} checklist cards in prices.db.` : "No sets indexed in prices.db yet.")
    + (db.last_import ? ` Last import: ${db.last_import}.` : "")
    + (db.has_token ? " PRICECHARTING_TOKEN is set in the environment." : "");

  const validIds = new Set(cards.map(card => card.card_id));
  for (const id of [...selectedIds]) if (!validIds.has(id)) selectedIds.delete(id);
  if (selected) detailList = detailList.filter(id => validIds.has(id));

  renderHome(kept);
  refreshInbox();
  refreshGradingHistory();
  refreshStorage();
  renderCenterEntry();
  renderFailedScans();
  renderAside();
  renderCloser();
  renderLastLoad();
  renderSets();
  renderGrid();
  if (selected) cards.some(card => card.card_id === selected) ? fillDetail(false) : closeDetail();
}

function renderSummary(kept: CardView[]) {
  const totals = confirmedTotals(kept);
  const priced = kept.filter(valued).length;
  $("summary").textContent = totals.cards ? cardsOf(totals.cards) + (priced ? " · " + money(totals.value) : "") : "No cards yet";
  $("summary").title = priced < totals.cards ? `${priced} of ${totals.cards} cards have a value` : "";
  if (state.home?.inbox) {
    $("stats").replaceChildren(centerButton("Import history", () => openInbox("history")),
      centerButton("Pull list", () => openStorage("pulls")),
      ...(state.submission?.cards ? [centerButton(state.submission.cards + " in PSA queue", () => showCards("submit"))] : []));
    return;
  }
  const pills: [number, (count: number) => string, string, () => void][] = [
    [kept.filter(toSetAside).length, () => "set aside", "alert", () => { showTab("scan"); $("aside").open = true; $("aside").scrollIntoView({ block: "start" }); }],
    [kept.filter(c => c.triage === "submit").length, () => "PSA queue", "good", () => showCards("submit", "", "", "psa10")],
    [kept.filter(needsLook).length, count => count === 1 ? "needs review" : "need review", "warn", () => showCards("review")],
    [kept.filter(undecided).length, count => count === 1 ? "duplicate?" : "duplicates?", "warn", () => showCards("undecided")],
    [kept.filter(isUnread).length, () => "unread", "", () => showCards("unread")]
  ];
  $("stats").replaceChildren(...pills.filter(([count]) => count).map(([count, label, kind, onclick]) =>
    h("button", { className: "pill " + kind, onclick }, h("b", {}, String(count)), " " + label(count))));
}

// ---- Scan tab lists ----
// An incomplete numbered page is already in the page total. An unassigned
// fragment may be the only data saved and must never count as another page.
const hasSavedRevision = (scan: SavedScan) => typeof scan.revision === "string" && /^[0-9a-f]{64}$/.test(scan.revision);
const interruptedTransfer = (scan: SavedScan) => !scan.pages || scan.incomplete > 0 || scan.unassigned > 0 || scan.missing > 0 ||
  (scan.review_required !== undefined && scan.review_required !== false);
const savedNeedsReview = (scan: SavedScan) => interruptedTransfer(scan) || !hasSavedRevision(scan);
function savedScanCounts({pages, incomplete, unassigned, missing}: Pick<SavedScan, "pages" | "incomplete" | "unassigned" | "missing">) {
  const count = pages + (pages === 1 ? " page" : " pages");
  return count + (incomplete ? " (" + incomplete + " incomplete)" : "") +
    (missing ? " · " + missing + " missing " + (missing === 1 ? "page" : "pages") : "") +
    (unassigned ? " · " + unassigned + " unassigned " + (unassigned === 1 ? "fragment" : "fragments") : "");
}

// A saved load has its own declaration. Keep it through refreshes and failed
// imports, without transferring a photo or folder draft to unrelated pages.
const protectedRetries = new Set<string>();
const looseRetries = new Set<string>();
function savedPaperChoice(item: SavedScan, key: string, index: number) {
  const option = (title: string, selected: Set<string>, other: Set<string>) => h("label", {className:"check"},
    h("input", {type:"radio", name:"saved-stock-" + index, autocomplete:"off", checked:selected.has(key),
      onchange:event => {
        if (!event.currentTarget.checked || savedLoadKey(item) !== key ||
            !state.failed_scans?.some(load => savedLoadKey(load) === key)) return;
        other.delete(key);
        selected.add(key);
      }}), title);
  return h("div", {role:"group", ariaLabel:"Images in " + item.name},
    option("Loose paper only", looseRetries, protectedRetries),
    option("Protected or unsure", protectedRetries, looseRetries));
}
const savedLoadKey = (item: SavedScan) => JSON.stringify([state.home?.source?.key, state.library, item.name, item.pages,
  item.batch, item.dpi, typeof item.protected, item.protected, item.revision, item.review_load_id, item.rescan_target,
  item.incomplete, item.unassigned, item.missing, item.review_required]);
const savedLoadAvailable = (item: SavedScan, key: string) => !busy("scan") && !disconnected() && !feedPosting && !feedReview &&
  !positionCheck?.pending && !positionCheck?.dialog &&
  savedLoadKey(item) === key && state.failed_scans?.filter(scan => scan.name === item.name).length === 1 &&
  state.failed_scans.some(scan => savedLoadKey(scan) === key && !savedNeedsReview(scan));
async function checkSavedSelection(item: SavedScan, key: string, throughPlastic = false) {
  const info = await captureCapabilities();
  if (info.saved_scan_routes_v1 !== true)
    throw new Error("Update CardAtlas on the library computer and refresh Saved scans. Keep the original pages together.");
  if (throughPlastic && (info.protected_cards !== true || info.protected_retries !== true))
    throw new Error("Update CardAtlas on the library computer to protect saved scans. These pages haven’t been imported.");
  if (!savedLoadAvailable(item, key))
    throw new Error("The saved load changed. Check its pages before continuing.");
}
interface SavedActions {
  "retry/v1": WorkerJob; "delete/v1": {deleted: string}; restore: {restored: string};
  inspect: PositionReport; compare: PilotComparison; recover: WorkerJob;
}
const savedLoadAction = <K extends keyof SavedActions>(action: K, body: object): Promise<SavedActions[K]> => requestJSON("/api/failed_scans/" + action, {method:"POST", redirect:"error",
  ...(action === "recover" && window.AbortSignal?.timeout && {signal:AbortSignal.timeout(30000)}),
  headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
async function retrySavedScan(item: SavedScan, key: string) {
  if (submitting || !savedLoadAvailable(item, key)) return;
  if (item.protected !== undefined && typeof item.protected !== "boolean")
    return toast("Check the protection setting on the library computer before importing these files.");
  const batch = item.batch || $("batch").value;
  const throughPlastic = item.protected === true || protectedRetries.has(key);
  if (!throughPlastic && !looseRetries.has(key))
    return toast("Choose Loose paper only or Protected or unsure for " + item.name + ".");
  const body = {name:item.name, revision:item.revision, batch, check_before_add:state.scan_repairs ? true : undefined,
    ...(throughPlastic && {protected:true})};
  submitting = true;
  gate();
  try {
    await checkSavedSelection(item, key, throughPlastic);
    if (!savedLoadAvailable(item, key) || batch !== (item.batch || $("batch").value) ||
        throughPlastic !== (item.protected === true || protectedRetries.has(key)))
      throw new Error("The saved load changed. Check its pages and protection setting.");
    if (!throughPlastic) {
      // A lost reply can still mean this exact load was accepted.
      looseRetries.delete(key);
      renderFailedScans();
    }
    trackJob(await savedLoadAction("retry/v1", body));
  } catch (error) {
    toast(error instanceof TypeError ? "Couldn’t confirm this import. Check jobs and saved pages." : errorMessage(error));
  } finally {
    submitting = false;
    gate();
  }
}
async function setAsideSavedScan(item: SavedScan, key: string) {
  submitting = true;
  gate();
  try {
    await checkSavedSelection(item, key);
    if (!savedLoadAvailable(item, key)) return;
    const result = await savedLoadAction("delete/v1", {name:item.name, revision:item.revision});
    if (result?.deleted !== item.name) throw new Error("Check the saved pages. The selected load wasn’t confirmed.");
    toast("Saved pages moved to originals");
    await refresh();
  } catch (error) {
    toast(error instanceof TypeError ? "Couldn’t confirm the move. Check Saved scans and retained pages." : errorMessage(error));
  } finally {
    submitting = false;
    gate();
  }
}
let positionCheck: SavedInspection | undefined;
const canCheckPositions = (item: SavedScan) => interruptedTransfer(item) && item.revision === undefined &&
  typeof state.home?.source?.key === "string" && !!state.home.source.key.trim() &&
  typeof item.name === "string" && !!item.name.trim() &&
  typeof item.review_load_id === "string" && /^[a-f0-9]{32}$/.test(item.review_load_id);
const positionStamp = () => JSON.stringify([state.jobs?.revision, state.jobs?.feeder_revision, scanStamp(lanes.scan), addSource]);
function currentPositionCheck(check: SavedInspection) {
  if (document.hidden || $("view-scan").hidden || selected || busy("scan") || disconnected() || signingIn ||
      feedPosting || feedReview || feedWatch || feedRecovery?.checking || calSubmitting ||
      (submitting && check.pending !== "recover") || positionStamp() !== check.stamp ||
      (!check.dialog && document.querySelector("dialog[open]"))) return false;
  const matches = state.failed_scans?.filter(s => s.name === check.item.name || s.review_load_id === check.item.review_load_id);
  return matches?.length === 1 && !!matches[0] && canCheckPositions(matches[0]) && savedLoadKey(matches[0]) === check.key;
}
function clearPositionCheck(redraw = true) {
  if (!positionCheck) return;
  const {dialog} = positionCheck;
  positionCheck = undefined;
  if (dialog?.open) dialog.close();
  if (redraw) renderFailedScans();
}
window.addEventListener("pagehide", () => clearPositionCheck());
document.addEventListener("visibilitychange", () => { if (document.hidden) clearPositionCheck(); });

// A pair names two scanner channels in transport order, never the card identity or artwork side.
function matchesSavedPage(page: SavedPage, number: number) {
  if (page?.page !== number || !Array.isArray(page.files)) return false;
  const stem = "page_" + String(number).padStart(4, "0");
  const files = new Set(page.files), parts = [stem + ".part", stem + ".tif.part"];
  const originals = [stem + ".jpg", stem + ".tif"];
  if (files.size !== page.files.length || page.files.some(path => ![...originals, ...parts].includes(path))) return false;
  const both = files.size === 2 && originals.every(file => files.has(file));
  if (page.status === "verified") return both && page.reason === undefined &&
    page.channel === (number % 2 ? "front" : "back");
  if (page.channel !== undefined || typeof page.reason !== "string" || !page.reason.trim()) return false;
  if (page.status === "missing") return !files.size;
  if (page.status === "partial") return parts.some(path => files.has(path));
  if (page.status === "failed") return files.size > 0 && page.files.every(path => originals.includes(path));
  return page.status === "blocked" && both;
}
function matchesPositions(report: PositionReport, item: SavedScan) {
  if (!canCheckPositions(item) || !validEnvelope(report) || report.review_only !== true || report.name !== item.name ||
      report.load_id !== item.review_load_id || !pilotCounts.includes(report.expected_positions) ||
      !Array.isArray(report.positions) || report.positions.length !== report.expected_positions ||
      ![0, 1].includes(report.unassigned) || report.unassigned !== (item.unassigned ?? 0)) return false;
  const verified = [];
  let prefix = 0, missing = 0, partial = 0;
  for (const [index, pair] of report.positions.entries()) {
    if (pair?.position !== index + 1 || !Array.isArray(pair.pages) || pair.pages.length !== 2 ||
        !matchesSavedPage(pair.pages[0], index * 2 + 1) || !matchesSavedPage(pair.pages[1], index * 2 + 2)) return false;
    const count = pair.pages.filter(page => page.status === "verified").length;
    if (count === 1) return false;
    if (count === 2) {
      verified.push(pair.position);
      if (prefix === index) prefix++;
    }
    missing += pair.pages.filter(page => page.status === "missing").length;
    partial += pair.pages.filter(page => page.status === "partial").length;
  }
  const incomplete = item.incomplete ?? 0;
  return (report.issue === undefined || (!verified.length && typeof report.issue === "string" && report.issue.trim())) &&
    (report.recovery_issue === undefined || (typeof report.recovery_issue === "string" && report.recovery_issue.trim())) &&
    report.verified_prefix === prefix && JSON.stringify(verified) === JSON.stringify(report.verified_positions) &&
    missing === (item.missing ?? 0) && 2 * report.positions.length - missing === item.pages &&
    Number.isInteger(incomplete) && partial <= incomplete && incomplete <= item.pages - 2 * verified.length;
}
async function checkPositions(item: SavedScan, key: string) {
  const check: SavedInspection = {item:{...item}, key, stamp:positionStamp(), pending:"inspect"};
  if (secondClick || positionCheck?.pending || positionCheck?.dialog || !currentPositionCheck(check) ||
      pilotAdditions.get(pilotLoadKey(item))?.published) return;
  positionCheck = check;
  renderFailedScans();
  try {
    const report = await savedLoadAction("inspect", {name:item.name, load_id:item.review_load_id});
    if (!matchesPositions(report, check.item)) throw new Error("The file counts or receipt changed. Refresh the saved loads.");
    check.report = report;
  } catch (error) {
    check.error = errorMessage(error) || "The saved files could not be checked.";
  } finally {
    check.pending = false;
    if (check === positionCheck) renderFailedScans();
  }
}
function hasPositionReport(check: SavedInspection): check is PositionCheck {
  return !!check.report;
}
function positionSummary(check: SavedInspection) {
  if (check.error) return h("p", {className:"transfer-note", role:"alert"}, check.error);
  if (!hasPositionReport(check)) return null;
  const report = check.report;
  const labels: Record<string, string> = {partial:"Incomplete", blocked:"Unverified", failed:"Check files", missing:"Missing"};
  return h("div", {className:"position-check", role:"status"},
    h("b", {}, report.verified_positions.length + " of " + report.expected_positions + " file pairs verified"),
    h("p", {}, report.recovery_issue
      ? report.recovery_issue + " Keep the cards in order. Don’t feed them again."
      : "This check covers only the files and receipts. Keep the cards in order and compare both sides by hand. Don’t feed them again."),
    report.issue && h("p", {}, report.issue),
    !!report.unassigned && h("p", {}, "One fragment has no page number. Keep it with this load."),
    ...report.positions.map(pair => {
      const [a,b] = pair.pages;
      if (a.status === "verified") return h("div", {className:"checked-pair"},
        "Position " + pair.position + " · Pages " + a.page + " and " + b.page + " verified");
      return h("div", {className:"unchecked-pair"}, h("strong", {}, "Position " + pair.position),
        ...pair.pages.map(page => h("div", {}, "Page " + page.page + " · " + labels[page.status],
          ["failed", "blocked"].includes(page.status) && page.reason !== report.issue && h("small", {}, page.reason))));
    }), comparisonAction(check));
}
function renderFailedScans() {
  const retained = state.set_aside_scans || [];
  $("retainedscans").hidden = !retained.length;
  $("retainedlist").replaceChildren(...retained.map(item => {
    const ready = (item.review_required === undefined || item.review_required === false) &&
      /^[a-f0-9]{32}$/.test(item.id) && /^[a-f0-9]{64}$/.test(item.revision) &&
      Number.isInteger(item.pages) && item.pages > 0;
    const originalSource = state.home?.source?.key;
    const restore = async (event: PointerEvent & {currentTarget: HTMLButtonElement}) => {
      if (!ready || submitting || busy("scan") || disconnected() || feedPosting || feedReview ||
          originalSource !== state.home?.source?.key || event.currentTarget.disabled ||
          !state.set_aside_scans?.some(s => s.id === item.id && s.revision === item.revision &&
            s.name === item.name && s.pages === item.pages && !s.review_required)) return;
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const restored = await savedLoadAction("restore", {id:item.id, revision:item.revision});
        if (restored?.restored !== item.name) throw new Error("Check Saved scans before trying again.");
        await refresh();
        toast("Load returned to Saved scans");
      } catch (error) {
        toast(error instanceof TypeError ? "Couldn’t confirm the restore. Check Saved scans." : errorMessage(error));
        if (!(error instanceof TypeError)) button.disabled = false;
      }
    };
    return h("div", {className:"failrow"},
      h("div", {className:"grow"}, h("b", {}, item.name),
        h("small", {}, ready ? savedScanCounts(item) : "Check the retained pages and receipt in originals.")),
      ready && h("button", {className:"small", onclick:restore}, "Restore"));
  }));
  const items = state.failed_scans || [];
  const keys = new Set(items.map(savedLoadKey));
  if (positionCheck && !currentPositionCheck(positionCheck)) clearPositionCheck(false);
  for (const choices of [protectedRetries, looseRetries])
    for (const key of choices) if (!keys.has(key)) choices.delete(key);
  $("failedscans").hidden = !items.length;
  $("failed-import-help").hidden = items.every(savedNeedsReview);
  $("failedcount").textContent = items.length === 1 ? "1 saved load" : `${items.length} saved loads`;
  $("failedlist").replaceChildren(...items.map((item, index) => {
    const key = savedLoadKey(item), interrupted = savedNeedsReview(item);
    const checked = positionCheck?.key === key && positionCheck;
    const addition = canCheckPositions(item) ? pilotAdditions.get(pilotLoadKey(item)) : undefined;
    const missingReceipt = !interruptedTransfer(item) && !hasSavedRevision(item);
    let moveTimer: number | undefined;
    const protection = interrupted ? h("p", {className:"transfer-note"},
      h("strong", {}, missingReceipt ? "Update CardAtlas and refresh Saved scans. " :
        item.review_required ? "Check the pages and receipt. " : "Transfer interrupted. "),
      "Keep the files together for review. This load can’t be imported as saved.") :
      item.protected === true ? h("small", {}, "Protected · Automatic grading paused") :
      savedPaperChoice(item, key, index);
    return h("div", { className: "failrow" },
      h("div", { className: "grow" },
        h("b", {}, item.name),
        h("small", {}, [savedScanCounts(item), item.dpi && `${item.dpi} dpi`, item.batch && `box ${item.batch}`,
          item.rescan_target && "Second look for " + item.rescan_target].filter(Boolean).join(" · ")),
        addition ? h("p", {className:"transfer-note", role:"status"}, addition.note) : protection),
      canCheckPositions(item) && !addition?.published && h("button", {type:"button", className:"small",
        disabled:!!positionCheck?.pending || submitting || busy("scan") || disconnected() || feedPosting || !!feedReview,
        onclick:() => checkPositions(item, key)}, checked ? checked.pending === "inspect" ? "Checking files…" : "Check again" : "Check positions"),
      checked && !addition?.published && positionSummary(checked),
      !interrupted && h("button", { className: "small primary", disabled:!!positionCheck?.pending, onclick: () => retrySavedScan(item, key) }, "Retry import"),
      !interrupted && h("button", { className: "small danger", disabled:!!positionCheck?.pending,
        onkeydown:event => {
          if (event.repeat && (event.key === "Enter" || event.key === " ")) event.preventDefault();
        }, onclick: event => {
          if (submitting || !savedLoadAvailable(item, key)) return;
          const btn = event.currentTarget;
          const reset = () => { btn.dataset.confirm = ""; btn.textContent = "Set aside"; };
          if (btn.dataset.confirm !== "1") {
            btn.dataset.confirm = "1";
            btn.textContent = "Confirm move to originals";
            moveTimer = setTimeout(reset, 4000);
            return;
          }
          clearTimeout(moveTimer);
          reset();
          return setAsideSavedScan(item, key);
        }
      }, "Set aside"));
  }));
}

const STACK_PREVIEW = 6;
function stackList(key: string, cards: CardView[], rows: HTMLElement[]) {
  if (cards.length > STACK_PREVIEW) rows.push(h("button", {type:"button", onclick:() => showCards(key)},
    "View all " + cardsOf(cards.length)));
  $(key + "list").replaceChildren(...rows);
}

const stackOrder = (card: CardView) => card.load_place || card.receipt_order || 0;
const stackPlace = (card: CardView) => h("div", {className:"place"}, h("b", {}, String(card.load_place || "?")),
  card.load_size && h("small", {}, "of " + card.load_size));
const stackHint = (card: CardView) => !card.load_size ? unverifiedStack :
  card.load_size > 1 && `${card.load_size - card.load_place + 1} from the last`;

function renderAside() {
  const receipts = new Map<string, IntakeLoad>((state.home?.loads || []).map(load => [load.id, load]));
  const source = (card: CardView) => receipts.get(card.load_id) || (card.load_size ? card : {scanned_at:""});
  const cards = (state.cards || []).filter(toSetAside).sort((a, b) =>
    (source(b).scanned_at || "").localeCompare(source(a).scanned_at || "") || stackOrder(a) - stackOrder(b));
  if (asideBefore !== null && cards.length > asideBefore) beep();
  asideBefore = cards.length;
  $("aside").hidden = !cards.length;
  $("asidecount").textContent = cardsOf(cards.length);
  if (!$("aside").open || !cards.length) {
    $("asidelist").replaceChildren();
    $("asidedone").onclick = null;
    return;
  }
  const preview = cards.slice(0, STACK_PREVIEW);
  $("asidedone").textContent = "Mark " + cardsOf(preview.length) + " as pulled";
  $("asidedone").hidden = preview.length < 2;
  $("asidedone").onclick = () => keptApart(preview, "yes");
  const asideIds = cards.map(card => card.card_id);
  const rows: HTMLElement[] = [];
  preview.forEach((card, index) => {
    const previous = cards[index - 1];
    if (!previous || loadOf(card) !== loadOf(previous))
      rows.push(h("div", {className:"asideload"}, [card.batch,
        source(card).scanned_at && "scanned " + scannedAt(source(card)),
        card.load_size && "Original load of " + cardsOf(card.load_size)].filter(Boolean).join(" · ")));
    rows.push(h("div", { className: "asiderow" },
      stackPlace(card),
      h("div", { className: "mini-wrap" }, card.front_file ? h("img", { className: "mini", loading: "lazy", alt: "", src: imageUrl(card, "front", 120) }) : null),
      h("div", {},
        h("a", { href: "#", onclick: event => { event.preventDefault(); openDetail(card.card_id, asideIds); } }, (nice(card.player) || card.card_id) + (card.card_number ? " #" + card.card_number : "")),
        h("div", { className: "why" }, setAsideReason(card)),
        h("small", {}, [[card.year, nice(card.brand)].filter(Boolean).join(" "), stackHint(card)].filter(Boolean).join(" \u00b7 "))),
      h("button", { className: "small", onclick: () => keptApart([card], "yes") }, "Done")));
  });
  stackList("aside", cards, rows);
}

// The closer-look list: the cards that grading could pay for and whose scans have not shown enough, the one
// that could earn most first, each with its box and its place in its stack so that it can be pulled
function renderCloser() {
  const cards = closerCards().sort((a, b) => (couldEarn(b) || 0) - (couldEarn(a) || 0));
  $("closer").hidden = !cards.length;
  $("closercount").textContent = cardsOf(cards.length);
  if (!$("closer").open || !cards.length) { $("closerlist").replaceChildren(); return; }
  const filesOnly = cards.some(requiresNonFeeder);
  $("closerscan").hidden = filesOnly;
  $("closer-guide").textContent = filesOnly ?
    "This list includes cards that must stay out of the feeder. Use Photos or Folder. Open a card to review its details." :
    "Use Photos or Folder for protected or valuable cards. For eligible paper cards, rotate 180° and keep the same face up.";
  gateIntake();
  const ids = cards.map(card => card.card_id);
  const rows = cards.slice(0, STACK_PREVIEW).map(card => h("div", { className: "asiderow" },
    stackPlace(card),
    h("div", { className: "mini-wrap" }, card.front_file ? h("img", { className: "mini", loading: "lazy", alt: "", src: imageUrl(card, "front", 120) }) : null),
    h("div", {},
      h("a", { href: "#", onclick: event => { event.preventDefault(); openDetail(card.card_id, ids); } }, (nice(card.player) || card.card_id) + (card.card_number ? " #" + card.card_number : "")),
      h("div", { className: "why" }, card.closer_look.charAt(0).toUpperCase() + card.closer_look.slice(1)),
      h("small", {}, [card.load_size ? `${card.batch}, stack scanned ${scannedAt(card)}` : card.batch,
        [card.year, nice(card.brand)].filter(Boolean).join(" "), stackHint(card)].filter(Boolean).join(" \u00b7 "))),
    aiGradingPaused(card) ? h("div", {className:"gain"}, "Review scans") :
    couldEarn(card) === null ? h("div", {className:"gain"}, "Check grade and prices") :
    h("div", { className: "gain" }, "+" + moneyShort(couldEarn(card)),
      h("small", {}, worthGrading(card) ? `as a PSA ${card.judged_grade}` : `only as a PSA ${card.long_grade}`))));
  stackList("closer", cards, rows);
}

// An upload can share a box (and even a timestamp) with other imports. Use its own receipt.
async function openAdded(ids: string[], openSingle = true) {
  const added = new Set(ids);
  if (state.cards.filter(card => added.has(card.card_id)).length !== added.size) {
    try { await refresh(); } catch (error) { toast(errorMessage(error)); return; }
  }
  const cards = state.cards.filter(card => added.has(card.card_id));
  const load = state.home?.loads?.find(entry => entry.card_ids.some(id => added.has(id)) &&
    [...added].every(id => entry.card_ids.includes(id)));
  if (load && openSingle && state.home.inbox) return openInbox("receipt", load.id);
  if (cards.some(awaitingMatch)) { openCenter("matches"); return; }
  const keptIds = new Set(cards.map(card => isRescan(card) && card.same_as ? card.same_as : card.card_id));
  const found = state.cards.filter(card => keptIds.has(card.card_id)).map(card => card.card_id);
  if (!found.length) { toast("These cards are no longer in the library."); return; }
  if (openSingle && found.length === 1 && found[0]) openDetail(found[0], found);
  else showCards("", "", "", "scan", {ids: new Set(found), label: "Recently added", added: true});
}

function renderLastLoad() {
  const latest = state.home?.loads?.find(item => item.card_ids.length);
  $("review-last").hidden = !latest;
  if (latest) $("review-last").onclick = () => openInbox("receipt", latest.id);
  const newest = (latest?.card_ids[0] && centerCards().get(latest.card_ids[0])) || (state.cards || []).reduce<CardView | null>((latest, card) => (card.scanned_at || "") > (latest ? latest.scanned_at || "" : "") ? card : latest, null);
  $("lastload").hidden = !newest;
  if (!newest) return;
  const cards = latest ? cardsFor(latest.card_ids) :
    state.cards.filter(card => loadOf(card) === loadOf(newest)).sort((a, b) => stackOrder(a) - stackOrder(b));
  const count = (test: (card: CardView) => unknown) => cards.filter(test).length;
  const unread = count(isUnread), look = count(needsLook);
  $("lastinfo").textContent = latest ? [loadName(latest),receiptLine(latest)].join(" · ") : [`${newest.batch}`, `${cards.length} ${cards.length === 1 ? "card" : "cards"}`, `scanned ${scannedAt(newest)}`,
    unread ? `${unread} not read yet` : `${count(card => card.card_code)} identified`, look && `${look} to look at`].filter(Boolean).join(" \u00b7 ");
  const lastIds = cards.map(card => card.card_id);
  $("lastgrid").replaceChildren(...recentPhotos(cards, lastIds));
  $("lastall").onclick = () => openAdded(lastIds, false);
}

async function keptApart(cards: CardView[], value: string) {
  if (!cards.length || secondClick) return;
  $("asidedone").disabled = true;
  try {
    if (cards.length === 1 && cards[0]) {
      const updated: CardView = await api("/api/card/" + encodeURIComponent(cards[0].card_id), { kept_apart: value });
      replaceCard(updated);
    } else {
      await api("/api/kept_apart", { card_ids: cards.map(card => card.card_id), kept_apart: value });
      await refresh();
    }
  } catch (error) { toast(errorMessage(error)); }
  finally { $("asidedone").disabled = false; }
}

// ---- Cards gallery, table view & multi-select ----
function setDisplayMode(mode: string) {
  displayMode = galleryMode(mode);
  store("viewmode", displayMode);
  renderGrid();
}

function toggleSelectMode(force?: boolean) {
  selectMode = typeof force === "boolean" ? force : !selectMode;
  if (!selectMode) {
    selectedIds.clear();
    lastSelectedId = null;
  }
  const btn = $("selecttoggle");
  if (btn) btn.setAttribute("aria-pressed", String(selectMode));
  renderGrid();
}

function toggleCardSelection(cardId: string, shiftKey?: boolean) {
  const ids = view.map(c => c.card_id);
  if (shiftKey && lastSelectedId && ids.includes(lastSelectedId) && ids.includes(cardId)) {
    const a = ids.indexOf(lastSelectedId), b = ids.indexOf(cardId);
    const [lo, hi] = a <= b ? [a, b] : [b, a];
    const targetOn = !selectedIds.has(cardId);
    for (const id of ids.slice(lo, hi + 1)) targetOn ? selectedIds.add(id) : selectedIds.delete(id);
  } else {
    selectedIds.has(cardId) ? selectedIds.delete(cardId) : selectedIds.add(cardId);
  }
  lastSelectedId = cardId;
  if (selectedIds.size > 0 && !selectMode) {
    selectMode = true;
    const btn = $("selecttoggle");
    if (btn) btn.setAttribute("aria-pressed", "true");
  }
  renderGrid();
}

function renderSelectBar() {
  const bar = $("selectbar");
  if (!bar) return;
  const count = selectedIds.size;
  bar.hidden = count === 0;
  if (!count) return;
  const ids = [...selectedIds];
  const eligible = ids.filter(id => canBatchAIGrade(centerCards().get(id))).length;
  const shownIds = view.slice(0, shown).map(c => c.card_id);
  const allShownSelected = shownIds.length > 0 && shownIds.every(id => selectedIds.has(id));

  const delBtn = h("button", {
    type: "button", className: "small danger",
    onclick: event => bulkDelete(event.currentTarget, ids)
  }, `Delete (${count})`);

  bar.replaceChildren(
    h("span", { className: "selectbar-count" }, `${count} selected`),
    h("div", { className: "selectbar-actions" },
      h("button", {
        type: "button", className: "small",
        onclick: () => {
          if (allShownSelected) shownIds.forEach(id => selectedIds.delete(id));
          else shownIds.forEach(id => selectedIds.add(id));
          renderGrid();
        }
      }, allShownSelected ? "Unselect shown" : `Select shown (${shownIds.length})`),
      h("button", { type: "button", className: "small primary", onclick: () => bulkTriage(ids, "submit") }, "PSA Submit"),
      h("button", { type: "button", className: "small gold", onclick: () => bulkTriage(ids, "evaluate") }, "Evaluate"),
      h("button", { type: "button", className: "small", onclick: () => bulkTriage(ids, "pass") }, "Pass"),
      h("button", { type: "button", className: "small ghost", onclick: () => bulkTriage(ids, "") }, "Clear triage"),
      !state.mac_reader_only && h("button", { type: "button", className: "small", disabled: !eligible, onclick: () => bulkAiGrade(ids) },
        eligible === count ? "AI Grade" : eligible ? "AI Grade (" + eligible + " of " + count + ")" : "AI grading paused"),
      ...(state.home?.storage ? [centerButton("Move cards", () => openStorage("move",{ids}))] : []),
      delBtn,
      h("button", {
        type: "button", className: "small ghost",
        onclick: () => toggleSelectMode(false)
      }, "Done")));
}

async function bulkTriage(ids: string[], value: string) {
  if (!ids.length) return;
  try {
    const res: {changed: number; at_psa?: number} = await api("/api/triage", { card_ids: ids, triage: value });
    toast(`${res.changed} card${res.changed === 1 ? "" : "s"} updated${value ? ": " + triageLabel(value) : " (triage cleared)"}`
      + (res.at_psa ? `. ${res.at_psa} already at PSA` : ""));
    await refreshAfterSave();
  } catch (error) { toast(errorMessage(error)); }
}

async function bulkAiGrade(ids: string[]) {
  if (state.mac_reader_only) return;
  const eligible = ids.filter(id => canBatchAIGrade(centerCards().get(id)));
  if (!eligible.length) return;
  const started = await run("/api/ai_grade", { card_ids: eligible });
  if (started) toast(`Queued AI grading for ${eligible.length} selected card${eligible.length === 1 ? "" : "s"}`);
}

const pendingDeletions = new WeakMap<HTMLButtonElement, FrozenCards>();
async function bulkDelete(btn: HTMLButtonElement, ids: string[]) {
  const proposal = pendingDeletions.get(btn);
  if (!proposal) {
    pendingDeletions.set(btn, freezeCards(ids));
    btn.textContent = `Confirm delete ${ids.length}?`;
    setTimeout(() => { pendingDeletions.delete(btn); btn.textContent = `Delete (${ids.length})`; }, 4500);
    return;
  }
  btn.disabled = true;
  pendingDeletions.delete(btn);
  try {
    const answer: {deleted: number; activity_id: string} = await confirmCards("/api/cards/delete", proposal, [...selectedIds]);
    for (const id of proposal.card_ids) selectedIds.delete(id);
    if (selectedIds.size === 0) selectMode = false;
    $("selecttoggle").setAttribute("aria-pressed", String(selectMode));
    offerUndo("Deleted " + cardsOf(answer.deleted), answer.activity_id);
    await refreshAfterSave("Cards deleted");
  } catch (error) {
    await selectionError(error);
  } finally { btn.disabled = false; }
}

function renderFilterChips(pool: CardView[]) {
  const active = $("filter").value;
  $("filterchips").replaceChildren(...FILTER_CHIPS.map(chip => {
    if (chip.key === "missingback" && displayMode !== "backs" && active !== chip.key) return null;
    const test = chip.key && FILTER_TESTS[chip.key];
    const cnt = test ? pool.filter(test).length : pool.length;
    if (chip.key === "missingback" && !cnt && active !== chip.key) return null;
    const button = h("button", {
      type: "button",
      className: "fchip " + chip.tone,
      onclick: () => {
        $("filter").value = chip.key;
        shown = PAGE;
        renderGrid();
      }
    }, chip.label, cnt > 0 && h("span", { className: "fc-n" }, String(cnt)));
    button.setAttribute("aria-pressed", String(active === chip.key));
    return button;
  }).filter(button => !!button));
}

function renderGrid() {
  const words = $("search").value.toLowerCase().split(/\s+/).filter(word => word && word !== "#");
  const batch = $("fbatch").value, filter = $("filter").value;
  const hasCards = state.cards.length > 0;
  $("card-toolbar").hidden = $("filterchips").hidden = !hasCards;
  $("viewmode").hidden = $("selecttoggle").hidden = $("count").hidden = !hasCards;
  const filtersOn = Boolean(batch || filter || activeSet);
  $("filter-toggle").classList.toggle("active", filtersOn);
  $("filter-toggle").textContent = filtersOn ? "Filtered" : "Filters";
  const matchesSet = (card: CardView) => {
    if (!activeSet) return true;
    if (activeSet.ids) return activeSet.ids.has(card.card_id);
    if (activeSet.added) return false;
    const number = numberKey(card.card_number);
    if (!number || (card.year || "").trim() !== activeSet.year.trim() ||
        makerKey(card.brand) !== makerKey(activeSet.brand)) return false;
    return !activeSet.numbers || activeSet.numbers.has(number);
  };
  const matchesWord = (card: CardView, word: string) => word.startsWith("#")
    ? numberKey(card.card_number) === numberKey(word)
    : [card.card_id, card.card_code, card.card_number, card.player, card.player_position,
        card.team, card.brand, card.year, card.category, card.rarity, card.note, card.triage, card.location?.title]
      .some(text => (text || "").toLowerCase().includes(word));
  const pool = state.cards.filter(card =>
    (!batch || card.batch === batch) && matchesSet(card) && words.every(word => matchesWord(card, word)));
  renderFilterChips(pool.filter(card => !isRescan(card)));
  const test = FILTER_TESTS[filter];
  view = pool.filter(card => (filter === "rescans" || !isRescan(card)) && (!test || test(card)));

  // what is selected is always among the cards that the filter lists: Delete, triage and AI Grade act on
  // the selection, and must not reach a card that another filter or search has taken out of sight
  if (selectedIds.size) {
    const listed = new Set(view.map(card => card.card_id));
    for (const id of [...selectedIds]) if (!listed.has(id)) selectedIds.delete(id);
    if (lastSelectedId && !listed.has(lastSelectedId)) lastSelectedId = null;
  }

  // A held estimate cannot rank a card above a measured or personally graded copy.
  const netOf = (card: CardView) => expectedNet(card) ?? -1e12;
  const gradeSource = (card: CardView) => card.own_grade ? 3 : aiGradingPaused(card) ? 0 : card.ai_grade ? 2 : card.scan_grade ? 1 : 0;
  const expected = (card: CardView) => aiGradingPaused(card) ? 0 : Number(card.ai_expected || card.ai_grade || 0);
  const gradeSub = (card: CardView) => card.own_grade || !card.ai_grade ? primaryGrade(card) : expected(card);
  const physicalOrder = $("sort").value === "storage" ? storageOrder() : null;
  const sorts: Record<string, (a: CardView, b: CardView) => number> = {
    storage: (a,b) => (physicalOrder?.get(a.card_id) ?? Infinity) - (physicalOrder?.get(b.card_id) ?? Infinity),
    newest: (a, b) => (b.scanned_at || "").localeCompare(a.scanned_at || "") || Number(a.position || 0) - Number(b.position || 0),
    value: (a, b) => worth(b) - worth(a),
    raw: (a, b) => (rawQuote(b) || 0) - (rawQuote(a) || 0),
    psa10: (a, b) => (gainTier(b) - gainTier(a)) || (gainScore(b) - gainScore(a)),
    net: (a, b) => netOf(b) - netOf(a),
    player: (a, b) => {
      if (!a.player && !b.player) return 0;
      if (!a.player) return 1;
      if (!b.player) return -1;
      return a.player.localeCompare(b.player);
    },
    year: (a, b) => (a.year || "9999").localeCompare(b.year || "9999"),
    grade: (a, b) => (primaryGrade(b) - primaryGrade(a)) || (gradeSource(b) - gradeSource(a)) || (gradeSub(b) - gradeSub(a)),
    ai_grade: (a, b) => expected(b) - expected(a),
    centering_best: (a, b) => {
      const ca = Number(a.centering_worst), cb = Number(b.centering_worst);
      if (!ca && !cb) return 0;
      if (!ca) return 1;
      if (!cb) return -1;
      return ca - cb;
    },
    centering: (a, b) => Number(b.centering_worst || 0) - Number(a.centering_worst || 0)
  };
  if (sorts[$("sort").value]) view.sort(sorts[$("sort").value]);

  const chips = [];
  if (activeSet) {
    chips.push(h("span", {className: "pill good"}, activeSet.added ? activeSet.label : "Set · " + (activeSet.label || activeSet.name)),
      h("button", {className: "small", onclick: () => { activeSet = null; renderGrid(); }},
        activeSet.added ? "Show all cards" : "Clear set filter"));
  }
  if (batch || filter || words.length) {
    if (batch) chips.push(h("span", {className: "pill mobile-filter"}, batch));
    if (filter) chips.push(h("span", {className: "pill mobile-filter"}, $("filter").selectedOptions[0]?.textContent));
    chips.push(h("button", {className: "small", onclick: () => showCards("")}, "Clear filters"));
  }
  $("setchip").hidden = !chips.length;
  $("setchip").replaceChildren(...chips);

  const totalPool = (state.cards || []).filter(card => filter === "rescans" ? isRescan(card) : !isRescan(card)).length;
  const unit = filter === "rescans" ? (totalPool === 1 ? "rescan" : "rescans") : (totalPool === 1 ? "card" : "cards");
  const value = view.reduce((sum, card) => sum + worth(card), 0);
  const count = view.length.toLocaleString(), total = totalPool.toLocaleString();
  const matches = view.length === totalPool ? count + " " + unit : count + " of " + total + " " + unit;
  $("count").textContent = view.length > shown
    ? "Showing " + shown.toLocaleString() + " of " + cardsOf(view.length) + (value ? " · " + money(value) : "")
    : matches + (value ? " · " + money(value) : "");

  // the cards that are marked to be sent in, of every box: what they cost and what they come back as
  const sub = state.submission || { cards: 0 };
  $("submitbar").hidden = filter !== "submit" || !sub.cards;
  if (!$("submitbar").hidden) {
    const queued = state.cards.filter(card => card.triage === "submit" && !isRescan(card) && card.grading_status !== "submitted");
    // Use the same cards for the displayed gain and the evidence count, including on older servers.
    let raw = 0, increase = 0, comparable = 0, manual = 0;
    const unsupported = [];
    for (const card of queued) {
      const base = Math.round((rawQuote(card) || 0) * 100);
      raw += base;
      const selected = gain(card);
      if (selected === null) {
        if (!manualQueueComparison(card)) continue;
        manual++;
      } else if (!card.own_grade && (card.ai_ev || Object.keys(card.ai_prob_map || {}).length ||
                 card.ai_expected || card.ai_model || card.review_summary?.interval) && !modelQuote(card)?.current) {
        unsupported.push({grade:card.judged_grade, amount:Math.round(selected * 100)});
        continue;
      }
      comparable++;
      increase += Math.round((amount(card.judged_price) ?? 0) * 100) - base;
    }
    const fees = amount(sub.fees), net = increase - Math.round((fees ?? 0) * 100);
    const perCard = quoteCents(state.settings?.fee), sameQueue = queued.length === sub.cards;
    const current = sameQueue && fees !== null && Number.isFinite(fees) && fees >= 0 &&
      perCard != null && perCard >= 0 && quoteCents(fees) === perCard * queued.length;
    const excluded = current ? queued.length - comparable : 0;
    $("submitbar").replaceChildren(
      h("b", {}, `${sub.cards} ${sub.cards === 1 ? "card" : "cards"} in the PSA queue`),
      ` · Fees ${current ? money(sub.fees) : "—"} · Known raw prices ${sameQueue ? gradeCash(raw) : "—"} · `,
      h("b", {}, current && comparable
        ? `Change from raw at selected grades after fees ${gradeGain(net)}`
        : "No supported gain estimate"),
      current && unsupported.length === 1 && unsupported[0]
        ? ` · Hypothetical at grade ${unsupported[0].grade} only ${gradeGain(unsupported[0].amount)}. Check the model and prices.`
        : current && unsupported.length ? ` · Review ${unsupported.length} model estimates.` : "",
      current && manual > 0 ? ` · Includes ${manual} hypothetical owner comparison${manual === 1 ? "" : "s"}` : "",
      excluded > 0 ? ` · ${excluded} awaiting evidence or prices. Only fees count for these cards. ` : " ",
      h("a", { className: "btn primary small", href: libraryAssetUrl("/api/submission.csv"), download: "psa-submission.csv" }, "Export PSA CSV"));
  }

  $("bulk").hidden = filter !== "undecided" || !view.length;
  if (!$("bulk").hidden) $("bulk").replaceChildren(
    cardsOf(view.length) + " to compare. Verify each physical copy before linking scans. ",
    h("button", { className:"small", onclick:reviewPossibleCopies }, "Compare copies"), " ",
    h("button", { className:"small", onclick:askKeepCopies }, "All are other copies"));

  const viewIds = view.map(card => card.card_id);
  const slice = view.slice(0, shown);
  renderSelectBar();

  // Freeze the current sort and filters for the run, even if marking a card
  // takes it out of the gallery. Reopening a run skips completed decisions.
  const review = $("review-stack");
  review.hidden = !viewIds.length || selectMode;
  if (!review.hidden) {
    const pending = view.filter(card => !card.triage).map(card => card.card_id);
    const stack = pending.length ? pending : viewIds;
    review.textContent = pending.length ? "Review " + pending.length.toLocaleString() : "Review again";
    review.title = pending.length ? "Review cards without a decision in this view" : "Review this stack again";
    const first = stack[0];
    review.onclick = () => first && openDetail(first, stack, displayMode === "backs" ? "back" : "front", pending.length > 0);
  }

  for (const btn of document.querySelectorAll("#viewmode button"))
    btn.setAttribute("aria-pressed", String(btn.dataset.mode === displayMode));

  // (the view that is not shown is emptied too: its tiles or rows would go stale behind the other)
  if (displayMode === "table") {
    $("grid").hidden = true;
    $("grid").replaceChildren();
    $("tablewrap").hidden = view.length === 0;
    renderTable(slice, viewIds);
  } else {
    $("tablewrap").hidden = true;
    $("tablewrap").replaceChildren();
    $("grid").hidden = view.length === 0;
    $("grid").classList.toggle("selecting", selectMode || selectedIds.size > 0);
    const face = displayMode === "backs" ? "back" : "front";
    $("grid").replaceChildren(...slice.map(card => tile(card, viewIds, true, face)));
  }

  const more = view.length - shown;
  $("more").hidden = more <= 0;
  if (more > 0) $("more").textContent = "Show " + Math.min(PAGE, more) + " more · " + more.toLocaleString() + " left";
  $("empty").hidden = view.length > 0;
  if (!view.length) {
    const hints: Record<string, string> = {
      submit: "Your PSA queue is empty. Open a card and choose PSA queue to put it on your shortlist.",
      aside: "There are no cards to set aside right now.",
      attention: "All caught up. No scans or possible duplicates need your attention.",
      worth: "No cards meet your grading gain target. You can adjust it under Grading rules in Tools.",
      missingback: "Every card has a back scan.",
      review: "No scans need review right now.",
      undecided: "There are no possible duplicates to check.",
      closer: "No cards need a closer look right now."
    };
    const hint = (!batch && !activeSet && !words.length && hints[filter]) || "No matching cards. Try another search or clear the filters.";
    $("empty").replaceChildren(...(hasCards
      ? [h("p", {}, hint), h("button", {onclick: () => showCards("")}, "Show all cards")]
      : [libraryPrompt("Your library is empty", "Add a card to see its scans, record your own grade and track its value.", "Add your first card")]));
  }
}

function renderTable(slice: CardView[], viewIds: string[]) {
  const wrap = $("tablewrap");
  if (!wrap) return;
  const curSort = $("sort").value;
  const sortHdr = (label: string, key: string) => h("button", {
    type: "button", className: "sort-hdr",
    onclick: () => { $("sort").value = key; renderGrid(); }
  }, label, curSort === key ? " \u25be" : "");

  const allChecked = slice.length > 0 && slice.every(c => selectedIds.has(c.card_id));
  const headCheck = h("input", {
    type: "checkbox", checked: allChecked, ariaLabel: "Select all shown cards",
    onchange: () => {
      if (allChecked) slice.forEach(c => selectedIds.delete(c.card_id));
      else slice.forEach(c => selectedIds.add(c.card_id));
      renderGrid();
    }
  });

  const thead = h("thead", {},
    h("tr", {},
      h("th", { style: "width:34px" }, headCheck),
      h("th", {}, sortHdr("Card", "player")),
      h("th", {}, sortHdr("Grade", "grade")),
      h("th", {}, sortHdr("Centering", "centering_best")),
      h("th", { className: "tbl-num" }, sortHdr("Raw", "raw")),
      h("th", { className: "tbl-num" }, "PSA 9 / 10"),
      h("th", { className: "tbl-num" }, sortHdr("Est. Net", "net")),
      h("th", {}, "Triage")));

  const tbody = h("tbody", {}, ...slice.map(card => {
    const isSel = selectedIds.has(card.card_id);
    const cb = h("input", {
      type: "checkbox", checked: isSel, ariaLabel: "Select " + (nice(card.player) || card.card_id),
      onclick: event => { event.stopPropagation(); toggleCardSelection(card.card_id, event.shiftKey); }
    });

    const paused = aiGradingPaused(card);
    const review = paused ? null : card.grade_review;
    const gradeCell = card.own_grade
      ? h("span", { className: "badge gold" }, `My ${card.own_grade}`)
      : paused ? h("span", {className: "badge warn"}, card.protection ? "Protected" : "Review scans")
      : card.ai_grade
        ? h("span", { className: "badge " + (review?.level === "low" ? "warn" : Number(card.ai_grade) >= 9 ? "emerald" : "") },
            `AI ${card.ai_grade}` + (card.ai_expected ? ` (${Number(card.ai_expected).toFixed(1)})` : ""))
        : card.scan_grade
          ? h("span", { className: "badge", title: "Scan ceiling" }, estimate(card))
          : h("span", { className: "muted" }, "\u2014");

    const centringText = card.centering_left_right || card.centering_top_bottom
      ? [card.centering_left_right, card.centering_top_bottom].filter(Boolean).join(" \u00b7 ")
      : "\u2014";

    const raw = rawQuote(card);
    const p9 = priceAt(card, 9), p10 = priceAt(card, 10);
    const psaText = (p9 || p10)
      ? `${p9 ? moneyShort(p9) : "\u2014"} / ${p10 ? moneyShort(p10) : "\u2014"}`
      : "\u2014";

    const net = expectedNet(card);
    const netEl = net !== null
      ? h("span", { className: net >= 0 ? "tbl-pos" : "tbl-neg" }, `${net >= 0 ? "+" : "-"}${moneyShort(Math.abs(net))}`)
      : h("span", { className: "muted" }, "\u2014");

    const curTriage = card.triage || "";
    const triageMini = (val: string, label: string) => {
      const b = h("button", {
        type: "button", className: "t-" + val,
        onclick: event => {
          event.stopPropagation();
          setTriage(card.card_id, curTriage === val ? "" : val);
        }
      }, label);
      b.setAttribute("aria-pressed", String(curTriage === val));
      return b;
    };

    return h("tr", {
      className: isSel ? "selected" : "",
      onclick: () => openDetail(card.card_id, viewIds)
    },
    h("td", { onclick: event => event.stopPropagation() }, cb),
    h("td", {},
      h("div", { className: "tbl-card" },
        card.front_file ? h("img", { className: "tbl-thumb", loading: "lazy", alt: "", src: imageUrl(card, "front", 120) }) : null,
        h("div", {},
          h("button", { type: "button", className: "tbl-title" }, nice(card.player) || card.card_id),
          h("div", { className: "tbl-sub" }, [card.year, nice(card.brand), card.card_number && "#" + card.card_number, card.batch].filter(Boolean).join(" \u00b7 "))))),
    h("td", {}, gradeCell, priceUnconfirmed(card) ? h("span", {className:"grade-hint low"}, "Check identity") :
      paused && card.own_grade ? h("span", {className:"grade-hint low"}, "Review scans") : review && !card.own_grade
      ? h("span", { className: "grade-hint " + review.level, title: captureAdvice(review.advice || "") },
          review.edge_status === "sensitive" ? "Check edges" : review.level === "unrated"
            ? "Unrated" : nice(review.level) + " confidence") : null),
    h("td", { className: "muted" }, centringText),
    h("td", { className: "tbl-num" }, raw !== null && raw > 0 ? moneyShort(raw) : "\u2014"),
    h("td", { className: "tbl-num muted" }, psaText),
    h("td", { className: "tbl-num" }, netEl),
    h("td", { onclick: event => event.stopPropagation() },
      h("div", { className: "tbl-triage" },
        triageMini("evaluate", "Eval"),
        triageMini("submit", "PSA"),
        triageMini("pass", "Pass"))));
  }));

  wrap.replaceChildren(h("table", { className: "cards-table" }, thead, tbody));
}

// A tile of the gallery: the card on a clean stage, its grade at the top right, and at most two badges
/** @param {ScanFace} [face] */
function tile(card: CardView, listIds: string[], selectable = true, face: ScanFace = "front") {
  const paused = aiGradingPaused(card);
  const review = card.grade_review;
  const floatGrade = card.own_grade
    ? h("span", { className: "float-grade mine", title: "My grade: " + card.own_grade }, "My " + card.own_grade)
    : paused ? null
    : card.ai_grade
      ? h("span", {
          className: "float-grade ai" + (Number(card.ai_grade) >= 9 ? " top" : ""),
          title: `AI grade: PSA ${card.ai_grade} (${card.ai_expected || card.ai_grade} expected)`
        }, `AI ${card.ai_grade}`)
      : card.scan_grade
        ? h("span", { className: "float-grade" + (Number(card.scan_grade) >= 9 ? " top" : ""), title: [scanLimits(card), cornersSeen(card)].filter(Boolean).join(" \u00b7 ") }, "Scan " + estimate(card))
        : null;

  if (floatGrade && !card.own_grade && review) {
    floatGrade.classList.toggle("caution", review.level === "low");
    floatGrade.title += " · " + nice(review.level) + " confidence. " + captureAdvice(review.advice || "");
  }
  let floatLeft = null;
  if (card.triage === "submit" && !hasRimChecks(card)) floatLeft = h("span", { className: "float-tag emerald", title: "PSA Submit Queue" }, "PSA");
  else if (card.protection) floatLeft = h("span", {className: "float-tag", title: "Automatic grading paused"}, "Protected");
  else if (paused) floatLeft = h("span", {className: "float-tag amber", title: "AI grading paused"}, "Review scans");
  else if (review?.edge_status === "sensitive" || review?.conflict)
    floatLeft = h("span", { className: "float-tag amber", title: (review.warnings || []).map(captureAdvice).join(" ") },
      review.edge_status === "sensitive" ? "Check edges" : "Check grade");
  else if (closerLook(card)) floatLeft = h("span", { className: "float-tag amber", title: "Closer look: " + card.closer_look }, "Look closer");

  // at most two badges: what most needs saying (no redundant PSA label if floatLeft already shows PSA), and value
  const badges = [];
  const net = expectedNet(card);
  if (toSetAside(card)) badges.push(h("span", { className: "badge alert", title: setAsideReason(card) }, "Set aside"));
  else if (!card.own_grade && card.ai_ev && net !== null && net > 0) badges.push(h("span", { className: "badge emerald", title: `AI estimate vs. raw after fees +${money(net)}` }, `+${moneyShort(net)} EV`));
  else if (worthGrading(card)) badges.push(h("span", { className: "badge gold", title: `Judged PSA ${card.judged_grade} (${money(parseFloat(card.judged_price))})` }, `+${moneyShort(gain(card))} grade`));
  else if (card.triage === "evaluate") badges.push(h("span", { className: "badge gold" }, "Evaluate"));
  else if (undecided(card)) badges.push(h("span", { className: "badge warn", title: "Looks like " + card.same_as }, "Duplicate?"));
  else if (needsLook(card)) badges.push(h("span", { className: "badge warn", title: card.note || card.identify_note }, "Needs review"));
  else if (watched(card)) badges.push(h("span", { className: "badge alert", title: watched(card) }, "Watchlist"));
  else if (longShot(card)) badges.push(h("span", { className: "badge", title: `Pays only as PSA ${card.long_grade}` }, `Needs PSA ${card.long_grade}`));
  else if (net !== null && net > 0) badges.push(h("span", { className: "badge emerald" }, `+${moneyShort(net)} net`));

  const raw = worth(card);
  const up = gradedPrice(card);
  if (raw > 0) badges.push(h("span", { className: "badge value", title: card.value ? "My value" : "Ungraded price" }, moneyShort(raw)));
  else if (up) badges.push(h("span", { className: "badge value", title: `PSA ${up.grade} price` }, `PSA ${up.grade} ${moneyShort(up.price)}`));

  const isSel = selectable && selectedIds.has(card.card_id);
  const cardBtn = h("button", {
    className: "card",
    type: "button",
    onclick: event => {
      if (selectable && (selectMode || event.metaKey || event.ctrlKey || event.shiftKey)) {
        event.preventDefault();
        toggleCardSelection(card.card_id, event.shiftKey);
        return;
      }
      openDetail(card.card_id, listIds, face);
    }
  },
  h("div", { className: "thumb-stage" },
    card[`${face}_file`]
      ? h("img", { className: "thumb", loading: "lazy", alt: face === "back" ? "Back scan" : "Front scan", src: imageUrl(card, face, 380) })
      : h("span", { className: "no-art" }, collectionIcon("scan"), "No " + face + " scan"),
    floatLeft,
    floatGrade),
  h("div", { className: "info" },
    h("div", { className: "name" }, nice(card.player) || (isUnread(card) && state.settings?.auto ? "Awaiting ID" : "Unidentified card")),
    h("div", { className: "sub" }, [card.year, nice(card.brand), card.card_number && "#" + card.card_number].filter(Boolean).join(" ") || card.card_id),
    h("div", { className: "badges" }, badges.slice(0, 2))));

  cardBtn.dataset.cardId = card.card_id;
  if (!selectable) return cardBtn;
  const check = h("label", {
    className: "card-check",
    title: "Select card (Shift-click for range)",
    onclick: event => event.stopPropagation()
  }, h("input", {
    type: "checkbox", checked: isSel, ariaLabel: "Select " + (nice(card.player) || card.card_id),
    onclick: event => { event.stopPropagation(); toggleCardSelection(card.card_id, event.shiftKey); }
  }));
  return h("div", { className: "card-wrap" + (isSel ? " selected" : "") }, check, cardBtn);
}

// ---- the card drawer ----
