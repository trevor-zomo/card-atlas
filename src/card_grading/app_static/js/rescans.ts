interface TrackedJob extends Pick<WorkerJob, "lane" | "kind" | "number" | "request_id"> {
  scanID: string; local: boolean; library: string; page?: number | null; fenced?: boolean;
}
interface CenterState {
  page: string; version: number; box: string; filter: string; query: string; order: string;
  job: WorkerJob | null; readJob: TrackedJob | null; matchesList: boolean; busy: boolean; scroll: number;
  activity?: boolean; run?: string; checked?: {words: HTMLElement; bar: HTMLProgressElement};
  returnTo: (() => void) | null; checkComparison?: (() => void) | null;
}

// One physical card per row. The library owns the queue, decisions and measurement history.
const centerDialog = $("scan-center"), centerContent = $("center-content");
const centerState: CenterState = {page: "", version: 0, box: "", filter: "", query: "", order: "priority",
  job: null, readJob: null, matchesList: false, busy: false, returnTo: null, scroll: 0};
const centerRows = () => state.rescan_center || [];
const centerMatches = () => centerRows().filter(p => p.kind === "match" && !positionConflict(centerCards().get(p.card_id)));
const centerCaptures = () => centerRows().filter(p => p.kind === "capture");
const cardTitle = (card: CardView) => [nice(card.player), card.card_number && "#" + card.card_number].filter(Boolean).join(" ") || card.card_id;
const copyName = (card: CardView) => card.copy_count > 1 ? "Copy " + card.copy_number + " of " + card.copy_count : "";
const locateCard = (card: CardView) => [cardLocation(card), !card.location && card.load_place && "Card " + card.load_place + " of " + card.load_size,
  copyName(card), card.card_id].filter(Boolean).join(" · ");
const centerButton = (title: string, handler: ButtonAction, kind = "") => reviewButton(title, handler, "small " + kind);
const centerText = (text: string) => h("p", {className: "center-note"}, text);
const centerCardLabel = (card: CardView) => [...new Set([cardTitle(card), copyName(card), card.card_id].filter(Boolean))].join(" · ");
const centerTime = (date: string) => new Date(date).toLocaleString(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
const centerPriority = ["Rescan first", "Check the cut", "Check the evidence", "High priority", "Next scans", "When convenient"];

// One stored group can contain several positions from one pass. A common
// design does not tell us which of those copies a different pass belongs to.
const positionConflict = (card?: CardView) => !!(card?.position_conflict || card?.position_review);
function positionGroups() {
  const seen = new Set();
  return (state.cards || []).filter(card => {
    if (!positionConflict(card) || seen.has(card.card_id)) return false;
    const ids = card.position_review?.members;
    if (Array.isArray(ids)) for (const id of ids) seen.add(id);
    return true;
  });
}
function positionPlan(card: CardView | undefined) {
  const plan = card?.position_review;
  const list = (ids: string[]) => Array.isArray(ids) && ids.every(id => typeof id === "string" && !!id.trim()) &&
    ids.length === new Set(ids).size;
  if (!plan || !list(plan.members) || !list(plan.counted) || !list(plan.unassigned) ||
      !plan.members.includes(card.card_id) || plan.counted.length < 2) return null;
  const all = [...plan.counted, ...plan.unassigned], members = new Set(plan.members);
  if (!list(all) || members.size !== all.length || all.some(id => !members.has(id))) return null;
  const byId = centerCards();
  if (state.cards.filter(c => members.has(c.card_id)).length !== members.size) return null;
  for (const id of members) {
    const current = byId.get(id);
    if (!current?.rescan_blocked || typeof current.edit_version !== "string" || !current.edit_version.trim() ||
        (["members","counted","unassigned"] as const).some(key =>
          JSON.stringify(plan[key]) !== JSON.stringify(current.position_review?.[key]))) return null;
  }
  const overlaps = state.cards.some(c => !members.has(c.card_id) && Array.isArray(c.position_review?.members) &&
    c.position_review.members.some(id => members.has(id)));
  return overlaps ? null : {members:[...plan.members], counted:[...plan.counted], unassigned:[...plan.unassigned]};
}
async function checkPositionServer(selection: FrozenCards) {
  const info: CaptureCapabilities & {rescan_positions_v1?: boolean} = await requestJSON("/api/ping", {cache:"no-store", redirect:"error"});
  if (info?.ok !== true || info.app !== "card-grading" || info.version !== 1 || info.rescan_positions_v1 !== true ||
      !selection.library_key || info.library_key !== selection.library_key)
    throw new Error("The library could not verify the feeder positions. Reopen the current server and compare again.");
}
function showPositions(card: CardView) {
  const page = centerPage("matches","Check feeder positions"), plan = positionPlan(card);
  const current = () => centerDialog.open && centerState.version === page;
  const reason = card.rescan_blocked || "Check the original feeder positions before grading.";
  centerContent.append(centerText(reason));
  if (!plan) {
    centerContent.append(centerText("Keep the saved scans together. Check Activity and the saved catalogue before changing these links."),
      centerButton("Back to matches",() => openCenter("matches")));
    return;
  }
  const selection = freezeCards(plan.members), byId = centerCards();
  const valid = () => current() && !libraryChanged && sameSelection(selection, plan.members) &&
    JSON.stringify(plan) === JSON.stringify(positionPlan(centerCards().get(card.card_id))) &&
    !plan.members.some(id => cardEdits.has(id));
  const describe = (name: string, ids: string[]) => name + " · " + ids.join(", ");
  centerContent.append(h("h3", {className:"center-section"},"Counted separately · " + plan.counted.length),
    centerText("Each occupied position is a separate card. Grading is paused while these scans are linked."));
  const member = (id: string, held: boolean) => {
    const row = byId.get(id);
    if (!row) return centerText(copyChanged);
    return h("article", {className:"pull-row"}, centerPhoto(row),
      h("div", {className:"pull-copy"},h("strong",{},cardTitle(row)),h("small",{},id),
        held ? centerText("Excluded from totals") : cardLocation(row) && h("small",{},"Storage · " + cardLocation(row))),
      h("div",{className:"center-actions"},centerButton("Check both faces",() => centerDetail(row))));
  };
  centerContent.append(...plan.counted.map(id => member(id,false)));
  if (plan.unassigned.length) centerContent.append(
    h("h3", {className:"center-section"},describe("Unassigned",plan.unassigned)),
    centerText("These other scans stay out of totals. After separation, compare each one in Matches."),
    ...plan.unassigned.map(id => member(id,true)));
  const buttons = h("div",{className:"center-actions"});
  centerContent.append(centerText("Keep every original, restore separate copy details and measure each scan on its own. Earlier measurements stay in history."),
    buttons);
  const stale = "This group changed. Reopen Matches and check every position again.";
  const back = () => openCenter("matches");
  const save = async () => {
    if (centerState.busy || !valid()) return centerMessage(stale);
    centerState.busy = true;
    let sent = false, saved = false;
    buttons.replaceChildren(centerText("Checking all positions…"));
    try {
      await checkPositionServer(selection);
      if (!valid()) throw new Error(stale);
      sent = true;
      const result: Pick<PositionPlan, "counted" | "unassigned"> & {activity_id: string} = await requestJSON("/api/rescans/reopen", {method:"POST", redirect:"error",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({...selection,position_review:plan})});
      if (!result?.activity_id || (["counted","unassigned"] as const).some(k => JSON.stringify(result[k]) !== JSON.stringify(plan[k])))
        throw new Error("Check Activity for the result.");
      saved = refreshPending = true;
      await refresh();
      if (!current()) return;
      if (plan.members.some(id => !centerCards().has(id) || positionConflict(centerCards().get(id)))) throw new Error(stale);
      back();
      centerMessage(describe("Separated",plan.counted) + (plan.unassigned.length ?
        ". Still to match · " + plan.unassigned.join(", ") + "." : ". All scans kept."));
    } catch (error) {
      if (sent) refreshPending = true;
      if (!current()) return;
      centerMessage(saved ? "Copies separated. Reload to see the current records." :
        sent && !errorStatus(error) ? "No receipt arrived. Reload and check Activity before doing anything else." : errorMessage(error));
      buttons.replaceChildren(centerButton("Reload matches",async () => {
        try { await refresh(); if (current()) back(); } catch (e) { centerMessage(errorMessage(e)); }
      }));
    } finally {
      centerState.busy = false;
    }
  };
  buttons.append(copyButton("Review separation", () => {
    if (!valid()) return centerMessage(stale);
    buttons.replaceChildren(centerText("Separate " + plan.counted.join(", ") +
      "? These positions cannot be linked again. No scan will be deleted."),
      copyButton("Confirm separation",save,"primary"),centerButton("Cancel",back));
  }, "primary"), centerButton("Back to matches",back));
}

function centerEntry() {
  const list = centerCaptures(), matches = centerMatches().length, pulled = list.filter(r => r.pulled).length;
  const session = state.rescan_session;
  const positions = positionGroups().length;
  const hint = positions ? "Check conflicting feeder positions · " + positions :
    session?.current ? "Resume · Card " + (session.done + 1) + " of " + session.total :
    session ? "See session results · " + session.done + " reviewed" :
    matches ? matches + " to match · " + list.length + " to rescan" :
    pulled ? pulled + " of " + list.length + " pulled" : list.length + " to check · " +
    (list.some(p => p.priority === 0) ? list.filter(p => p.priority === 0).length + " first" : "Find cards by box");
  const icon = svgEl("svg", {viewBox:"0 0 24 24", fill:"none", stroke:"currentColor", "stroke-width":"1.8",
    "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":"true"});
  icon.append(svgEl("path", {d:"M3 8V5a2 2 0 0 1 2-2h3m8 0h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2v-3M8 8h8v8H8zM3 12h18"}));
  return h("button", {type:"button", className:"center-entry", onclick:() => openCenter(positions ? "matches" :
    session ? "session" : matches ? "matches" : "pull")},
    h("span", {className:"center-icon"}, icon), h("span", {}, h("strong", {}, "Rescan Center"), h("small", {}, hint)),
    h("span", {ariaHidden:"true"}, "›"));
}

function renderCenterEntry() {
  $("tool-review").hidden = !state.cards.length && !state.activity?.cursor;
  $("tool-activity").hidden = !state.activity;
  $("tool-repairs").hidden = !state.scan_repairs || !state.cards.length;
  const entry = $("scan-center-entry");
  entry.hidden = !centerRows().length && !state.rescan_session && !positionGroups().length;
  if (!entry.hidden) entry.replaceChildren(centerEntry());
  if (centerDialog.open) renderCenterTabs(centerState.page);
  if (centerDialog.open && !centerState.busy) centerState.checkComparison?.();
  if (centerDialog.open && !centerState.busy && centerState.page === "pull") drawPullList();
  if (centerDialog.open && !centerState.busy && centerState.page === "matches" && centerState.matchesList) drawMatches();
  if (centerDialog.open && !centerState.busy && centerState.page === "session") drawSession();
  refreshCleanup();
  refreshIdentities();
}
function renderCopyLinks(card: CardView, actions: HTMLElement) {
  $("deletebox").hidden = positionConflict(card);
  $("repair-card").hidden = !state.scan_repairs || isRescan(card);
  $("card-activity").hidden = !state.activity;
  if (positionConflict(card)) {
    $("compare-passes").hidden = true;
    $("repair-card").hidden = true;
    actions.append(centerButton("Check feeder positions", () => showPositions(card), "primary"));
    return;
  }
  const copies = card.card_code && state.cards.filter(c => !isRescan(c) && c.card_code === card.card_code);
  if (copies?.length > 1) {
    actions.append(centerButton("Compare " + copies.length + " copies", () => showCopies(card)));
  }
  const linked = card.duplicate === "rescan" && centerCards().has(card.same_as) ? card :
    state.cards.findLast(c => c.duplicate === "rescan" && c.same_as === card.card_id);
  const compare = $("compare-passes");
  compare.hidden = !linked;
  compare.onclick = linked ? () => showPair(linked, null, loupeSide) : null;
  // There is no corner strip when both images are missing.
  if (linked && !card.front_file && !card.back_file) actions.append(centerButton("Compare rescans", () => showPair(linked, null, loupeSide)));
  if (awaitingMatch(card)) actions.append(centerButton("Check match", () => showPair(card), "primary"));
}
function centerMessage(text = "") {
  $("center-message").hidden = !text;
  $("center-message").textContent = text;
}
function centerPage(page: string, title = "Rescan Center") {
  centerState.page = page;
  centerState.job = null;
  centerState.checkComparison = null;
  centerState.matchesList = false;
  const version = ++centerState.version;
  centerMessage();
  $("center-title").textContent = title;
  $("center-tabs").hidden = false;
  renderCenterTabs(page);
  centerContent.replaceChildren();
  centerContent.scrollTop = 0;
  if (!centerDialog.open) centerDialog.showModal();
  return version;
}
function renderCenterTabs(page: string) {
  const count = centerMatches().length + positionGroups().length;
  const tabs: [string, string][] = [["pull", "Pull list"]];
  if (state.rescan_session) tabs.push(["session","Session"]);
  tabs.push(
    ["matches", "Matches" + (count ? " (" + count + ")" : "")],
    ["history", "History"]);
  $("center-tabs").replaceChildren(...tabs.map(([key, name]) => {
    const b = centerButton(name, () => openCenter(key));
    b.setAttribute("aria-pressed", String(page === key));
    return b;
  }));
}
function openCenter(page = "pull"): void | Promise<void> {
  if (page === "history") return openRun();
  centerPage(page);
  if (page === "session") return drawSession();
  if (page === "matches") return drawMatches();
  const select = (name: string, values: string[][], key: "box" | "filter" | "order") => {
    const control = h("select", {ariaLabel:name}, ...values.map(([v,label]) => h("option", {value:v}, label)));
    if (!values.some(([v]) => v === centerState[key])) centerState[key] = values[0]?.[0] || "";
    control.value = centerState[key];
    control.onchange = () => { centerState[key] = control.value; drawPullList(); };
    return control;
  };
  const byId = centerCards();
  const containers = state.home?.storage?.containers;
  const locations = new Set(centerCaptures().map(r => {
    const card = byId.get(r.card_id);
    return card?.location?.container || card?.batch;
  }).filter((location): location is string => !!location));
  const boxes = containers ? containers.filter(c => locations.has(c.id)).map(c => [c.id,containerName(c)]) :
    [...locations].sort().map(b => [b,b]);
  const search = h("input", {type:"search", placeholder:"Name, number, card ID or location", ariaLabel:"Find a card to rescan",
    value:centerState.query, oninput:e => {centerState.query = e.target.value; drawPullList();}});
  centerContent.append(h("div", {className:"center-filters"}, search,
    select("Storage", [["",containers ? "All locations" : "All boxes"], ...boxes], "box"),
    select("List", [["","All cards"],["requested","Flagged in review"],["left","Still to pull"],["pulled","Pulled"],
      ...(containers ? [["returned","Returned"]] : [])], "filter"),
    select("Order", [["priority","Priority"],["box",containers ? "Physical order" : "Box order"]], "order")),
    h("div", {id:"session-launch"}), h("div", {id:"pull-summary", role:"status"}), h("div", {id:"pull-list"}));
  drawPullList();
}
function centerDetail(card: CardView, edit = false) {
  const scroll = centerContent.scrollTop, page = centerState.page;
  centerDialog.close();
  const reviewing = inboxDialog.open;
  if (reviewing) inboxDialog.close();
  if (cleanupDialog.open) cleanupDialog.close();
  centerState.returnTo = reviewing ? () => openInbox(reviewFlow.page, reviewFlow.scope, reviewFlow.filter)
    : page === "pull" ? () => openCenter("pull") : page === "history" ? () => openRun(centerState.run)
    : page === "session" || state.rescan_session?.current?.scan_id === card.card_id ? () => openCenter("session")
    : () => openCenter("matches");
  centerState.scroll = scroll;
  openDetail(card.card_id, [card.card_id]);
  if (edit) editCard();
}
function resumeCenter() {
  if (!centerState.returnTo) return;
  const reopen = centerState.returnTo;
  centerState.returnTo = null;
  Promise.resolve(reopen()).then(() => { centerContent.scrollTop = centerState.scroll; });
}
function centerPhoto(card: CardView, onClick: () => void = () => centerDetail(card)) {
  const side = card.front_file ? "front" : card.back_file ? "back" : "";
  return h("button", {type:"button", className:"center-thumb", ariaLabel:"Open " + centerCardLabel(card), onclick:onClick},
    side ? h("img", {src:imageUrl(card, side, 190), loading:"lazy", alt:""}) : "No scan");
}
function locationText(locations: string[]) {
  return ["front","back"].map(side => {
    const names = locations.filter(l => l.startsWith(side + " ")).map(l => l.slice(side.length + 1).replace(" corner",""));
    return names.length ? nice(side) + " · " + (names.length === 4 && names.every(n => !n.includes("border"))
      ? "all four corners" : names.join(", ")) : "";
  }).filter(Boolean).join(" / ");
}
function drawPullList() {
  const host = $("pull-list");
  if (!host) return;
  const byId = centerCards(), f = centerState.filter;
  const search = centerState.query.trim().toLowerCase().split(/\s+/);
  const order = storageOrder(), pulls = new Map<string, StoragePull>((state.home?.storage?.pulls || []).map(p => [p.card_id,p]));
  const list = centerCaptures().filter(p => {
    const c = byId.get(p.card_id);
    return c && (!centerState.box || (c.location?.container || c.batch) === centerState.box) && (f !== "pulled" || p.pulled) &&
      (f !== "returned" || pulls.get(p.card_id)?.state === "returned") &&
      (f !== "left" || (!p.pulled && pulls.get(p.card_id)?.state !== "returned")) && (f !== "requested" || p.requested) &&
      search.every(q => (compareName(c) + " " + cardLocation(c)).toLowerCase().includes(q));
  });
  const byBox = centerState.order === "box";
  list.sort((a,b) => {
    // Both rows were matched to this snapshot above.
    const x = byId.get(a.card_id)!, y = byId.get(b.card_id)!;
    return (!byBox && a.priority - b.priority) || ((order.get(a.card_id) ?? NaN) - (order.get(b.card_id) ?? NaN)) || x.batch.localeCompare(y.batch, undefined, {numeric:true}) ||
      Number(x.position) - Number(y.position) || x.card_id.localeCompare(y.card_id);
  });
  const n = list.filter(r => r.pulled).length;
  const returned = list.filter(r => pulls.get(r.card_id)?.state === "returned").length;
  sessionLaunch(list);
  $("pull-summary").replaceChildren(h("strong", {}, cardsOf(list.length)), h("span", {}, n + " pulled" + (returned ? " · " + returned + " returned" : "")),
    h("progress", {value:n + returned, max:Math.max(list.length, 1), ariaLabel:"Cards pulled or returned"}));
  let heading = "";
  const content = [];
  for (const item of list) {
    const card = byId.get(item.card_id);
    if (!card) continue;
    const location = card.location;
    const section = location ? (location.binder ? "Binder " + location.binder : location.box) :
      card.batch + " · " + centerTime(card.scanned_at);
    const group = byBox ? section : centerPriority[item.priority] || "Check scans";
    if (heading !== group) content.push(h("h3", {className:"center-section"}, heading = group));
    const entry = pulls.get(item.card_id);
    const pull = centerButton(item.pulled ? "✓ Pulled" : entry?.state === "returned" ? "Pull again" : "Mark pulled",
      () => togglePulled(item, card, pull, entry));
    pull.setAttribute("aria-pressed", String(item.pulled));
    pull.setAttribute("aria-label", (item.pulled ? "Return to box " : "Mark pulled ") + centerCardLabel(card));
    content.push(h("article", {className:"pull-row"}, centerPhoto(card),
      h("div", {className:"pull-copy"},
        h("button", {type:"button", className:"center-name", onclick:() => centerDetail(card)}, cardTitle(card)),
        h("small", {}, locateCard(card)), h("p", {}, captureAdvice(item.reason)),
        item.locations.length > 0 && h("div", {className:"center-sites"}, locationText(item.locations))),
      h("div", {className:"center-actions"}, pull, centerButton("Prepare rescan", () => showRescanSetup(card), "primary"))));
  }
  if (!list.length) content.push(centerText(centerCaptures().length ? "No cards match this filter." : "No cards need a rescan."));
  host.replaceChildren(...content);
}
async function togglePulled(item: RescanItem, card: CardView, button: HTMLButtonElement, entry?: StoragePull) {
  button.disabled = true;
  try {
    if (state.home?.storage) {
      if (!entry) throw new Error("Reload the pull list before changing this copy.");
      await savePull(card,entry,item.pulled ? "return" : "pull");
      refreshPending = true;
      try { await refresh(); centerMessage(); }
      catch { centerMessage("Saved. Reconnect to see the updated pull list."); }
      return;
    }
    const result: {card_id: string; pulled: boolean} = await api("/api/rescans/pull", {card_id:card.card_id, stamp:card.scanned_at, pulled:!item.pulled});
    const updated = centerRows().find(r => r.card_id === result.card_id);
    if (updated) updated.pulled = result.pulled;
    renderCenterEntry();
    renderHome();
    if (centerState.page === "pull") centerMessage();
  } catch (e) { button.disabled = false; centerMessage(errorMessage(e)); }
}
function showCopies(card: CardView) {
  centerPage("matches", "Compare copies");
  const copies = state.cards.filter(c => !isRescan(c) && card.card_code && c.card_code === card.card_code);
  centerContent.append(centerText(cardTitle(card) + " · " + card.year + " " + nice(card.brand)),
    ...(copies.length > 1 ? [centerButton("Compare side by side", () => showPair(card, copies.filter(c => c !== card)))] : []),
    ...copies.map(c => h("article", {className:"pull-row"}, centerPhoto(c),
      h("div", {className:"pull-copy"}, h("strong", {}, copyName(c)), h("small", {}, c.card_id + " · " + place(c)),
        h("p", {}, [c.own_grade && "Your grade " + c.own_grade, hasAIGrade(c) && "AI " + c.ai_grade,
          aiGradingPaused(c) ? "AI grading paused" : c.scan_grade ? "Scan limit " + c.scan_grade : "No scan limit"].filter(Boolean).join(" · ")),
        centerText(scanLimitReason(c) || "No measurements yet")),
      h("div", {className:"center-actions"}, centerButton("Open card", () => centerDetail(c)),
        centerButton("Prepare rescan", () => showRescanSetup(c), "primary")))));
}

function drawMatches() {
  centerState.matchesList = true;
  const byId = centerCards(), matches = centerMatches().filter(item => byId.has(item.card_id));
  const conflicts = positionGroups();
  const content = [];
  if (conflicts.length) content.push(h("h3",{className:"center-section"},"Conflicting feeder positions"),
    ...conflicts.map(c => h("article",{className:"pull-row"}, centerPhoto(c),
      h("div",{className:"pull-copy"},h("strong",{},cardTitle(c)),
        h("small",{},Array.isArray(c.position_review?.members) ? c.position_review.members.join(", ") : c.card_id),
        centerText(c.rescan_blocked || "Check saved ownership and scan records before linking.")),
      h("div",{className:"center-actions"},centerButton("Check positions",() => {
        const live = centerCards().get(c.card_id);
        if (live) showPositions(live); else drawMatches();
      },"primary")))));
  const linked = state.cards.filter(c => c.duplicate === "rescan" && byId.has(c.same_as) &&
    !positionConflict(c) && !positionConflict(byId.get(c.same_as))).reverse();
  const row = (c: CardView, text: string, label: string) => h("article", {className:"pull-row"}, centerPhoto(c),
    h("div", {className:"pull-copy"}, h("strong", {}, cardTitle(c)), h("small", {}, c.card_id), h("p", {}, text)),
    h("div", {className:"center-actions"}, centerButton(label, () => {
      const live = centerCards().get(c.card_id);
      if (live) return showPair(live);
      drawMatches();
    }, "primary")));
  content.push(h("h3", {className:"center-section"}, "Check matches"),
    ...matches.map(item => row(byId.get(item.card_id)!, item.reason, "Compare scans")));
  if (!matches.length) content.push(centerText(conflicts.length ?
    "Check the feeder positions above before linking other scans." : "No matches need confirmation."));
  if (linked.length) content.push(h("h3", {className:"center-section"}, "Linked rescans"),
    ...linked.map(c => row(c, "Original · " + centerCardLabel(byId.get(c.same_as)!), "Compare scans")));
  centerContent.replaceChildren(...content);
}
function pairSummary(card: CardView, side: ScanFace, includeCopy = true) {
  if (backingUnderReview(card)) return "Previous measurement · Measure again from saved scans";
  const seen = side === "back" ? card.back_corners_seen : card.corners_seen;
  const count = seen === "" || seen == null ? card.grade_review?.[side === "front" ? "front_corners" : "back_corners"] : seen;
  const limit = aiGradingPaused(card) ? "AI grading paused" : card.scan_grade ? "Scan limit " + card.scan_grade : count == null ? "Not measured yet" : "No scan limit";
  return [includeCopy && copyName(card), limit, count != null && count + "/4 " + side + " corners"].filter(Boolean).join(" · ");
}
// State only the measurements visible on these two aligned scans. The
// combined backing record cannot establish which scan supplied a corner.
function showPair(scan: CardView, otherCopies?: CardView[] | null, initialFace: ScanFace | "" = "") {
  if (loadedFeatures.has("comparison")) return compareScans(scan, otherCopies, initialFace);
  const version = centerState.version;
  const selection = freezeCards([scan.card_id, ...(otherCopies || []).map(card => card.card_id)]);
  return enterFeature("comparison", () => {
    if (version !== centerState.version) return;
    if (!sameSelection(selection, selection.card_ids)) return toast("The scans changed. Select the cards again.");
    return compareScans(scan, otherCopies, initialFace);
  });
}

async function previewMeasurements(scope: string, extra = {}) {
  if (centerState.busy) return;
  const version = centerPage("history", "Measurement preview");
  centerState.busy = true;
  centerContent.append(centerText("Reading the saved scans. Your library stays available."));
  try {
    const job: WorkerJob = await api("/api/measurements/preview", {scope, ...extra});
    trackJob(job);
    if (version === centerState.version && centerDialog.open) {
      centerState.job = job;
      reviewProgress(job);
    }
  } catch (e) {
    if (version === centerState.version) { centerContent.replaceChildren(); centerMessage(errorMessage(e)); }
  } finally { centerState.busy = false; }
}
function reviewProgress(job: WorkerJob | null) {
  if (!centerDialog.open || !centerState.job || !job) return;
  if (!sameWorkJob(centerState.job, job) || job.kind !== "preview" || centerState.job.started_at !== job.started_at) {
    centerState.job = null;
    openRun();
    return;
  }
  if (job.state === "running") {
    // (made once and then changed in place, as in identityProgress)
    if (!centerState.checked || ![...centerContent.children].includes(centerState.checked.bar)) {
      const {words, bar} = centerState.checked = {words:centerText(""), bar:h("progress", {ariaLabel:"Measurements checked"})};
      centerContent.replaceChildren(h("h3", {className:"center-section"}, "Checking saved scans"), words, bar,
        centerText("Nothing is applied while you preview. You can close this window and return in History."),
        centerButton("Stop preview", () => {
          if (centerDialog.open && sameWorkJob(centerState.job, job) && sameWorkJob(lanes.work, job) &&
              lanes.work?.started_at === job.started_at && busy("work"))
            return run("/api/cancel", {lane:"work", number:job.number, request_id:job.request_id});
        }));
    }
    const {words, bar} = centerState.checked;
    words.textContent = job.total ? job.done + " of " + cardsOf(job.total) + " checked" : "Starting preview…";
    Object.assign(bar, {max:job.total || 1, value:job.done});
  } else {
    centerState.job = null;
    if (job.run_id) openRun(job.run_id);
    else centerContent.replaceChildren(centerText(job.message || "The preview stopped."));
  }
}
async function openRun(id?: string, preserve = false) {
  const scroll = preserve ? centerContent.scrollTop : 0;
  const version = centerPage("history", id ? "Review measurements" : "Measurement history");
  centerState.run = id;
  centerContent.append(centerText("Loading history…"));
  try {
    if (!loadedFeatures.has("comparison")) await ensureFeature("comparison");
    if (version !== centerState.version || !centerDialog.open) return;
    const data: MeasurementRun | {runs: MeasurementSummary[]} = await api("/api/measurements" + (id ? "?run_id=" + encodeURIComponent(id) : ""));
    if (version !== centerState.version || !centerDialog.open) return;
    centerContent.replaceChildren();
    if (id && "changes" in data) drawRun(data);
    else {
      if (!("runs" in data)) throw Error("Measurement history unavailable");
      if (lanes.work?.kind === "preview" && busy("work")) {
        centerContent.append(centerButton("View running preview", () => {
          if (lanes.work?.kind !== "preview" || !busy("work")) return openRun();
          centerState.job = lanes.work;
          reviewProgress(centerState.job);
        }));
      }
      centerContent.append(centerText("Review changes before saving. Undo restores scan measurements only."));
      if (!data.runs.length) centerContent.append(centerText("No measurements reviewed yet."));
      for (const r of data.runs) {
        centerContent.append(h("button", {type:"button", className:"run-line", onclick:() => openRun(r.id)},
          h("span", {}, h("strong", {}, r.label), h("small", {}, centerTime(r.created) + " · " + runDescription(r))),
          h("span", {ariaHidden:"true"}, "›")));
      }
    }
    centerContent.scrollTop = scroll;
  } catch (e) {
    if (version === centerState.version) centerContent.replaceChildren(centerText(errorMessage(e)),
      centerButton("Try again", () => openRun(id)));
  }
}
// History describes the decision at that time. Today's card might have been measured again.
$("tool-center").onclick = () => openCenter();
$("tool-history").onclick = () => openRun();
$("center-close").onclick = () => centerDialog.close();
centerDialog.onclose = () => {
  if (!centerDialog.open) {
    centerState.checkComparison = centerState.job = null;
    centerState.matchesList = false;
  }
};
