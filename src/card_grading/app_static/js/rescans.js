// One physical card per row. The library owns the queue, decisions and measurement history.
const centerDialog = $("scan-center"), centerContent = $("center-content");
const centerState = {page: "", version: 0, box: "", filter: "", query: "", order: "priority",
  job: null, readJob: null, matchesList: false, busy: false, returnTo: null, scroll: 0};
const centerRows = () => state.rescan_center || [];
const centerMatches = () => centerRows().filter(p => p.kind === "match" && !positionConflict(centerCards().get(p.card_id)));
const centerCaptures = () => centerRows().filter(p => p.kind === "capture");
const cardTitle = card => [nice(card.player), card.card_number && "#" + card.card_number].filter(Boolean).join(" ") || card.card_id;
const copyName = card => card.copy_count > 1 ? "Copy " + card.copy_number + " of " + card.copy_count : "";
const locateCard = card => [cardLocation(card), !card.location && card.load_place && "Card " + card.load_place + " of " + card.load_size,
  copyName(card), card.card_id].filter(Boolean).join(" · ");
const centerButton = (title, handler, kind = "") => reviewButton(title, handler, "small " + kind);
const centerText = text => h("p", {className: "center-note"}, text);
const centerCardLabel = card => [...new Set([cardTitle(card), copyName(card), card.card_id].filter(Boolean))].join(" · ");
const centerTime = date => new Date(date).toLocaleString(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
const centerPriority = ["Rescan first", "Check the cut", "Check the evidence", "High priority", "Next scans", "When convenient"];

// One stored group can contain several positions from one pass. A common
// design does not tell us which of those copies a different pass belongs to.
const positionConflict = card => !!(card?.position_conflict || card?.position_review);
function positionGroups() {
  const seen = new Set();
  return (state.cards || []).filter(card => {
    if (!positionConflict(card) || seen.has(card.card_id)) return false;
    const ids = card.position_review?.members;
    if (Array.isArray(ids)) for (const id of ids) seen.add(id);
    return true;
  });
}
function positionPlan(card) {
  const plan = card?.position_review;
  const list = ids => Array.isArray(ids) && ids.every(id => typeof id === "string" && !!id.trim()) &&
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
        ["members","counted","unassigned"].some(key =>
          JSON.stringify(plan[key]) !== JSON.stringify(current.position_review?.[key]))) return null;
  }
  const overlaps = state.cards.some(c => !members.has(c.card_id) && Array.isArray(c.position_review?.members) &&
    c.position_review.members.some(id => members.has(id)));
  return overlaps ? null : {members:[...plan.members], counted:[...plan.counted], unassigned:[...plan.unassigned]};
}
async function checkPositionServer(selection) {
  const info = await requestJSON("/api/ping", {cache:"no-store", redirect:"error"});
  if (info?.ok !== true || info.app !== "card-grading" || info.version !== 1 || info.rescan_positions_v1 !== true ||
      !selection.library_key || info.library_key !== selection.library_key)
    throw new Error("The library could not verify the feeder positions. Reopen the current server and compare again.");
}
function showPositions(card) {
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
  const describe = (name,ids) => name + " · " + ids.join(", ");
  centerContent.append(h("h3", {className:"center-section"},"Counted separately · " + plan.counted.length),
    centerText("Each occupied position is a separate card. Grading is paused while these scans are linked."));
  const member = (id,held) => {
    const row = byId.get(id);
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
  async function save() {
    if (centerState.busy || !valid()) return centerMessage(stale);
    centerState.busy = true;
    let sent = false, saved = false;
    buttons.replaceChildren(centerText("Checking all positions…"));
    try {
      await checkPositionServer(selection);
      if (!valid()) throw new Error(stale);
      sent = true;
      const result = await requestJSON("/api/rescans/reopen", {method:"POST", redirect:"error",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({...selection,position_review:plan})});
      if (!result?.activity_id || ["counted","unassigned"].some(k => JSON.stringify(result[k]) !== JSON.stringify(plan[k])))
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
        sent && !error.status ? "No receipt arrived. Reload and check Activity before doing anything else." : error.message);
      buttons.replaceChildren(centerButton("Reload matches",async () => {
        try { await refresh(); if (current()) back(); } catch (e) { centerMessage(e.message); }
      }));
    } finally {
      centerState.busy = false;
    }
  }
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
function renderCopyLinks(card, actions) {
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
  if (linked && !card.front_file && !card.back_file) actions.append(centerButton("Compare rescans", compare.onclick));
  if (awaitingMatch(card)) actions.append(centerButton("Check match", () => showPair(card), "primary"));
}
function centerMessage(text = "") {
  $("center-message").hidden = !text;
  $("center-message").textContent = text;
}
function centerPage(page, title = "Rescan Center") {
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
function renderCenterTabs(page) {
  const count = centerMatches().length + positionGroups().length;
  $("center-tabs").replaceChildren(...[["pull", "Pull list"], ...(state.rescan_session ? [["session","Session"]] : []),
    ["matches", "Matches" + (count ? " (" + count + ")" : "")],
    ["history", "History"]].map(([key, name]) => {
    const b = centerButton(name, () => openCenter(key));
    b.setAttribute("aria-pressed", String(page === key));
    return b;
  }));
}
function openCenter(page = "pull") {
  if (page === "history") return openRun();
  centerPage(page);
  if (page === "session") return drawSession();
  if (page === "matches") return drawMatches();
  const select = (name, values, key) => {
    const control = h("select", {ariaLabel:name}, ...values.map(([v,label]) => h("option", {value:v}, label)));
    if (!values.some(([v]) => v === centerState[key])) centerState[key] = values[0][0];
    control.value = centerState[key];
    control.onchange = () => { centerState[key] = control.value; drawPullList(); };
    return control;
  };
  const byId = centerCards();
  const containers = state.home?.storage?.containers;
  const locations = new Set(centerCaptures().map(r => {
    const card = byId.get(r.card_id);
    return card?.location?.container || card?.batch;
  }).filter(Boolean));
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
function centerDetail(card, edit = false) {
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
function centerPhoto(card, onClick = () => centerDetail(card)) {
  const side = card.front_file ? "front" : card.back_file ? "back" : "";
  return h("button", {type:"button", className:"center-thumb", ariaLabel:"Open " + centerCardLabel(card), onclick:onClick},
    side ? h("img", {src:imageUrl(card, side, 190), loading:"lazy", alt:""}) : "No scan");
}
function locationText(locations) {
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
  const order = storageOrder(), pulls = new Map((state.home?.storage?.pulls || []).map(p => [p.card_id,p]));
  const list = centerCaptures().filter(p => {
    const c = byId.get(p.card_id);
    return c && (!centerState.box || (c.location?.container || c.batch) === centerState.box) && (f !== "pulled" || p.pulled) &&
      (f !== "returned" || pulls.get(p.card_id)?.state === "returned") &&
      (f !== "left" || (!p.pulled && pulls.get(p.card_id)?.state !== "returned")) && (f !== "requested" || p.requested) &&
      search.every(q => (compareName(c) + " " + cardLocation(c)).toLowerCase().includes(q));
  });
  const byBox = centerState.order === "box";
  list.sort((a,b) => {
    const x = byId.get(a.card_id), y = byId.get(b.card_id);
    return (!byBox && a.priority - b.priority) || (order.get(a.card_id) - order.get(b.card_id)) || x.batch.localeCompare(y.batch, undefined, {numeric:true}) ||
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
async function togglePulled(item, card, button, entry) {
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
    const result = await api("/api/rescans/pull", {card_id:card.card_id, stamp:card.scanned_at, pulled:!item.pulled});
    const updated = centerRows().find(r => r.card_id === result.card_id);
    if (updated) updated.pulled = result.pulled;
    renderCenterEntry();
    renderHome();
    if (centerState.page === "pull") centerMessage();
  } catch (e) { button.disabled = false; centerMessage(e.message); }
}
function showCopies(card) {
  centerPage("matches", "Compare copies");
  const copies = state.cards.filter(c => !isRescan(c) && card.card_code && c.card_code === card.card_code);
  centerContent.append(centerText(cardTitle(card) + " · " + card.year + " " + nice(card.brand)),
    copies.length > 1 && centerButton("Compare side by side", () => showPair(card, copies.filter(c => c !== card))),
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
  const row = (c, text, label) => h("article", {className:"pull-row"}, centerPhoto(c),
    h("div", {className:"pull-copy"}, h("strong", {}, cardTitle(c)), h("small", {}, c.card_id), h("p", {}, text)),
    h("div", {className:"center-actions"}, centerButton(label, () => {
      const live = centerCards().get(c.card_id);
      if (live) showPair(live); else drawMatches();
    }, "primary")));
  content.push(h("h3", {className:"center-section"}, "Check matches"),
    ...matches.map(item => row(byId.get(item.card_id), item.reason, "Compare scans")));
  if (!matches.length) content.push(centerText(conflicts.length ?
    "Check the feeder positions above before linking other scans." : "No matches need confirmation."));
  if (linked.length) content.push(h("h3", {className:"center-section"}, "Linked rescans"),
    ...linked.map(c => row(c, "Original · " + centerCardLabel(byId.get(c.same_as)), "Compare scans")));
  centerContent.replaceChildren(...content);
}
function pairSummary(card, side, includeCopy = true) {
  if (backingUnderReview(card)) return "Previous measurement · Measure again from saved scans";
  const seen = side === "back" ? card.back_corners_seen : card.corners_seen;
  const count = seen === "" || seen == null ? card.grade_review?.[side + "_corners"] : seen;
  const limit = aiGradingPaused(card) ? "AI grading paused" : card.scan_grade ? "Scan limit " + card.scan_grade : count == null ? "Not measured yet" : "No scan limit";
  return [includeCopy && copyName(card), limit, count != null && count + "/4 " + side + " corners"].filter(Boolean).join(" · ");
}
// State only the measurements visible on these two aligned scans. The
// combined backing record cannot establish which scan supplied a corner.
function observedPair(data, side, turned) {
  const edge = data.cut_edge;
  if (data.side !== side || data.scale_warning || data.corners_seen !== 2 ||
      !["top","bottom","left","right"].includes(edge) || !Array.isArray(data.cut_edge_candidates) ||
      data.cut_edge_candidates.length !== 1 ||
      data.cut_edge_candidates[0] !== edge) return null;
  const seen = [], missing = [];
  for (const [code,,label] of CORNERS) {
    const key = comparisonCorner(code, turned), tip = data.corners[key];
    const site = side + " " + label.toLowerCase().replace(" ", "-");
    if (key.includes(edge[0])) {
      if (tip?.point !== null || tip.reason !== "leading_edge") return null;
      missing.push(site);
    } else {
      if (!Array.isArray(tip?.point) || tip.point.length !== 2 || !tip.point.every(Number.isFinite)) return null;
      seen.push(site);
    }
  }
  return {seen:siteNames(seen).toLowerCase(), missing:siteNames(missing).toLowerCase()};
}

// Pass evidence uses native image coordinates. Check both columns before
// adding any labels. Never distribute the saved group totals between scans.
function labelCornerSources(sources, cards, face, turned, columns) {
  if (sources?.version !== 1) return false;
  const valid = list => Array.isArray(list) && new Set(list).size === list.length &&
    list.every(code => ["tl","tr","bl","br"].includes(code));
  const labels = [], seen = new Set(), supported = new Set();
  for (const [index, owner] of ["target","scan"].entries()) {
    for (const side of ["front","back"]) {
      const facts = sources[owner]?.[side], page = incomingPage(cards[index], side);
      if (!facts || !valid(facts.measured) || !valid(facts.backed) || !valid(facts.review) ||
          !pixelCount(facts.extra_rows) || facts.extra_rows !== page?.extra ||
          facts.review.length && !facts.extra_rows ||
          facts.review.some(code => facts.backed.includes(code)) ||
          [...facts.review,...facts.backed].some(code => !facts.measured.includes(code)) ||
          typeof facts.image_sha256 !== "string" || !/^[a-f0-9]{64}$/.test(facts.image_sha256)) return false;
      if (side !== face) continue;
      const {cells, data} = columns[index];
      if (data.side !== face || data.scale_warning || facts.image_sha256 !== data.image_sha256 ||
          facts.measured.length !== data.corners_seen) return false;
      const provisional = data.provisional_corners ?? [], candidates = data.cut_edge_candidates;
      if (!valid(provisional)) return false;
      if (provisional.length && (!Array.isArray(candidates) || candidates.length < 2 ||
          new Set(candidates).size !== candidates.length ||
          !candidates.every(edge => ["top","right","bottom","left"].includes(edge)))) return false;
      for (const [i, [code]] of CORNERS.entries()) {
        const key = comparisonCorner(code, index === 1 && turned);
        const tip = data.corners?.[key], point = tip?.point;
        const possible = provisional.includes(key);
        if (possible !== (tip?.provisional === true)) return false;
        const measured = facts.measured.includes(key);
        if (!measured && !possible) {
          if (point !== null) return false;
          continue;
        }
        if (!Array.isArray(point) || point.length !== 2 || !point.every(Number.isFinite)) return false;
        // A possible tip can have source pixels for inspection. It must
        // never receive a measurement or a backing label.
        if (provisional.length && candidates.some(edge => key.includes(edge[0])) !== possible) return false;
        if (possible) {
          if (measured) return false;
          continue;
        }
        // Count each physical corner once, in the orientation of the original.
        seen.add(code);
        if (facts.backed.includes(key)) supported.add(code);
        labels.push([cells[i], facts.backed.includes(key) ? "Backed" :
          facts.review.includes(key) ? "JPEG review" : "Backing unverified"]);
      }
    }
  }
  for (const [cell, label] of labels) cell.append(h("br"), h("small", {}, label));
  return "Selected pair · " + seen.size + "/4 " + face + " corners measured · " + supported.size + " backed";
}

// Each table belongs to one rendering of the pair. A late response only
// writes to its own cells, even when the collector changes face or region.
function scanReadings(original, scan, face, turned, region, requests, note, alignment) {
  const columns = [];
  const headings = h("tr", {}, h("th", {scope:"col"}, "Corner"));
  const rows = CORNERS.map(([code, , label]) => {
    const button = h("button", {type:"button", ariaPressed:String(region.value === code),
      onclick:() => { region.value = region.value === code ? "" : code; region.onchange(); }},
      label.charAt(0) + label.slice(1).toLowerCase());
    return h("tr", {}, h("th", {scope:"row"}, button));
  });
  for (const [index, card] of [original, scan].entries()) {
    const name = index ? "Rescan" : "Original";
    const title = h("th", {scope:"col"}, name);
    headings.append(title);
    const available = !!card?.[face + "_file"];
    const cells = rows.map(row => {
      const cell = h("td", {}, available ? "…" : "No image");
      row.append(cell);
      return cell;
    });
    if (!available) continue;
    const key = boundaryCacheKey(card, face);
    const measure = async () => {
      title.replaceChildren(name);
      try {
        if (!requests.has(key)) requests.set(key, inspectCache[key] || requestBoundary(card, key, face));
        const data = await requests.get(key);
        title.append(data.scale_warning ? " · Check resolution" : " · " + data.corners_seen + "/4");
        cells.forEach((cell, i) => {
          const code = comparisonCorner(CORNERS[i][0], index === 1 && turned);
          const tip = data.corners[code];
          cell.textContent = data.scale_warning ? "Unverified" : tipReading(tip, calibratedScan(card)) || "—";
          cell.classList.toggle("muted", !tip?.point || !!tip?.provisional);
          if (tip?.reason || tip?.provisional) cell.title = tipExplanation(data, tip) || "";
        });
        columns[index] = {cells,data};
        const aligned = alignment();
        if (!aligned || !columns[0] || !columns[1]) return;
        const supplied = Object.hasOwn(aligned, "corner_sources");
        const summary = supplied && labelCornerSources(aligned.corner_sources, [original,scan], face, turned, columns);
        if (supplied && !summary) {
          note.replaceChildren("Per-scan backing unavailable. Reopen the comparison to check both scans.");
          return;
        }
        const first = observedPair(columns[0].data, face, false), second = observedPair(columns[1].data, face, turned);
        if (first && second) note.replaceChildren(first.seen === second.seen ?
          "Both scans measured only " + first.seen + ". Both exclude the same feed edge · " + first.missing + "." :
          "In the original orientation · " + original.card_id + " measured " + first.seen +
            " · " + scan.card_id + " measured " + second.seen);
        if (!supplied) note.append(" Per-scan backing unavailable.");
        if (summary) note.prepend(h("strong", {}, summary), h("br"));
      } catch {
        requests.delete(key);
        for (const cell of cells) cell.textContent = "—";
        title.append(centerButton("Retry", measure));
      }
    };
    measure();
  }
  return h("table", {className:"scan-readings", ariaLabel:nice(face) + " corner measurements by scan"},
    h("thead", {}, headings), h("tbody", {}, ...rows));
}

function showPair(scan, otherCopies, initialFace = "") {
  if (positionConflict(scan)) return showPositions(scan);
  const byId = centerCards(), item = centerMatches().find(p => p.card_id === scan.card_id);
  const linked = scan.duplicate === "rescan";
  const deciding = !linked && !otherCopies;
  const selection = freezeCards([scan.card_id]);
  // A rejected target must never reappear through same_as, or silently
  // transfer the decision to the first different copy in the list.
  const possible = otherCopies ? otherCopies.map(c => c.card_id) : linked ? [scan.same_as] :
    Array.isArray(item?.candidates) ? item.candidates : [];
  const ids = [...new Set(possible.filter(id => id !== scan.card_id && byId.has(id)))];
  const suggested = deciding && ids.includes(item?.target_id) ? item.target_id : "";
  const choose = deciding && (ids.length > 1 || !suggested);
  const readings = new Map();
  const saved = h("div", {className:"saved-pair"});
  const measurements = h("div", {className:"pair-measurements"});
  const version = centerPage("matches", otherCopies ? "Compare copies" : linked ? "Compare rescans" : "Check match");
  const fromReview = linked && !!initialFace;
  $("center-tabs").hidden = fromReview;
  const passes = fromReview ? state.cards.filter(c => c.duplicate === "rescan" && c.same_as === scan.same_as) : [];
  const pass = passes.length > 1 && h("select", {ariaLabel:"Choose a rescan",
    onchange:() => showPair(byId.get(pass.value), null, face)}, ...passes.map(c =>
    h("option", {value:c.card_id, selected:c.card_id === scan.card_id},
      [c.card_id, c.dpi && c.dpi + " dpi"].filter(Boolean).join(" · "))));
  const pick = h("select", {ariaLabel:"Original copy"}, ...ids.map(id => {
    const card = byId.get(id);
    return h("option", {value:id}, [...new Set([id,copyName(card),cardTitle(card)].filter(Boolean))].join(" · "));
  }));
  if (choose) pick.prepend(h("option",{value:""},"Choose the original"));
  pick.value = choose ? "" : ids[0] || "";
  const results = h("div", {className:"match-pair"});
  const foot = h("div", {className:"center-actions"});
  const front = centerButton("Front", () => display("front")), back = centerButton("Back", () => display("back"));
  const region = h("select", {ariaLabel:"Area to compare"},
    h("option", {value:""}, "Whole card"), ...CORNERS.map(([code, , name]) => h("option", {value:code}, name + " corner")),
    h("option", {value:"detail"}, "Print detail"));
  const flipped = new Set(), manual = new Set();
  const printNotice = h("p", {className:"review-warning", hidden:true});
  const placement = h("div",{hidden:true});
  let printConflict = false, ready = false, aligned = null, review;
  let request = 0, view = 0;
  const current = () => centerDialog.open && centerState.version === version;
  // A background refresh can replace an original while its comparison is open.
  // Retire every callback and the old readings before showing a new decision.
  const choice = () => {
    const match = deciding && centerMatches().find(m => m.card_id === scan.card_id);
    const target = match?.local_read_version && centerCards().get(match.target_id);
    return JSON.stringify([match?.target_id, match?.candidates, match?.local_read_version,
      !!directedRead(centerCards().get(scan.card_id)), sharedScanEntries(scan),
      target && [target.edit_version, scanVersion(target), target.card_code, target.protection,
        positionConflict(target), sharedScanEntries(target)]]);
  };
  const initial = choice();
  const retire = () => {
    if (!current()) return;
    centerPage("matches","Comparison changed");
    centerMessage(copyChanged);
    centerContent.append(centerButton("Reopen matches",() => openCenter("matches"),"primary"));
  };
  centerState.checkComparison = () => {
    if (!current()) return;
    if (review ? !review.current() : libraryChanged || !sameSelection(selection,[scan.card_id]) ||
        initial !== choice()) retire();
  };
  const flip = centerButton("Turn right image", () => {
    manual.add(face);
    if (flipped.has(face)) flipped.delete(face); else flipped.add(face);
    display(face);
  });
  let face = initialFace || "front";
  const display = side => {
    const shown = ++view, target = pick.value;
    const live = () => current() && view === shown && pick.value === target;
    face = side;
    const original = byId.get(pick.value);
    front.setAttribute("aria-pressed", String(side === "front"));
    back.setAttribute("aria-pressed", String(side === "back"));
    flip.setAttribute("aria-pressed", String(flipped.has(side)));
    flip.textContent = flipped.has(side) ? "Reset right image" : "Turn right image";
    const figure = (card, label) => h("div", {className:"match-face"},
      h("strong", {}, label, linked && card && hasAIGrade(card) && " · AI " + card.ai_grade),
      card?.[side + "_file"] ? comparisonImage(card, side, region.value, label, card === scan && flipped.has(side))
        : h("div", {className:"match-art"}, card ? "No " + side : "No original"),
      card && !linked && h("b", {}, cardTitle(card)),
      card && !linked && h("div", {className:"match-set"}, [card.year, nice(card.brand)].filter(Boolean).join(" ") || "Set unknown"),
      card && h("small", {}, card.card_id),
      card && !linked && centerText((state.cards.some(c=>c.duplicate === "rescan" && c.same_as === card.card_id)
        ? "Saved group · " : "") + pairSummary(card, side)),
      card && !linked && comparisonMeasurements(card, side, card === scan && flipped.has(side)),
      card && !fromReview && centerButton("Open card", () => centerDetail(card)));
    results.replaceChildren(figure(original, otherCopies ? copyName(original) : "Original"),
      figure(scan, otherCopies ? copyName(scan) : linked ? "Rescan" : "New scan"));
    const plan = review;
    const hint = aligned && plan?.current() && (linked || otherCopies || !plan.issue)
      ? printPlacement(aligned,scan,original,flipped) : null;
    placement.hidden = !hint;
    placement.replaceChildren(...(hint ? [hint] : []));
    if (linked) {
      const pending = backingUnderReview(original) || backingUnderReview(scan);
      const shared = sharedScanNotice(scan);
      const evidence = pending || shared ? null : linkedBacking(scan, original) && linkedBacking(original, original);
      const count = evidence ? " · " + evidence.supported.length + "/8 supported" : "";
      saved.replaceChildren(h("strong", {}, cardTitle(original || scan)),
        shared || (pending ? "Previous measurement · Measure again from saved scans" :
          original ? "Saved result across linked scans · " + pairSummary(original, side, false) + count : "Original unavailable"));
      const alignedPair = hint && evidence && !manual.has(side);
      const note = centerText(alignedPair ? "This table shows only the two selected scans." :
        "Rows follow the displayed images. Match the artwork before comparing physical corners.");
      const alignment = () => alignedPair && live() && plan.current() && aligned;
      measurements.replaceChildren(scanReadings(original, scan, side, flipped.has(side), region, readings, note, alignment), note);
      if (evidence?.review.length) {
        const pages = linkedReviewPages(scan, evidence, true);
        measurements.append(centerText(siteNames(evidence.review) + " in " + original.card_id +
          " orientation · 0.5 mm backing unconfirmed. Inspect the original JPEG rows before another pass."));
        if (pages.length) measurements.append(h("div", {className:"original-actions"}, pages));
      }
    }
    foot.replaceChildren();
    if (state.rescan_session?.current?.scan_id === scan.card_id)
      foot.append(centerButton("Back to session", () => openCenter("session")));
    if (deciding) {
      const prompt = centerText(!original ? (ids.length ? "Choose the original before comparing." :
        "No eligible original. Check the new scan or keep it separate.") :
        plan.issue || (!ready ? "Checking the two scans…" : region.value ? "Choose Whole card and check both faces." : ""));
      let armed = false, checking = false;
      const confirm = copyButton("Confirm same copy", async () => {
        if (!live() || secondClick || confirm.disabled || checking || !ready || printConflict || region.value) return;
        if (!plan?.ready()) return retire();
        if (!armed) {
          armed = true;
          prompt.textContent = verifyCopy(scan,original);
          confirm.replaceChildren("Confirm rescan");
          return;
        }
        checking = confirm.disabled = true;
        try {
          const proof = await plan.approve(() => live() && armed && !centerState.busy);
          if (!live() || !plan.intact() || centerState.busy) throw new Error(copyChanged);
          return await resolveMatch(scan,original,proof);
        } catch (error) { if (live()) centerMessage(error.message); }
      }, "primary");
      confirm.disabled = true;
      const keep = copyButton("Keep separate", () => {
        if (secondClick) return;
        if (!live() || checking || !sameSelection(selection,[scan.card_id]) || cardEdits.has(scan.card_id))
          return centerMessage(copyChanged);
        return resolveMatch(scan,null,{library_key:selection.library_key,_versions:selection._versions});
      });
      const local = localRescanButton(scan);
      if (local) foot.append(local);
      foot.append(prompt,confirm,keep);
      if (!original || plan?.issue || printConflict) foot.append(centerButton("Edit new scan", () => centerDetail(scan,true)));
      if (original && ready && !printConflict && !region.value && !plan.issue)
        plan.observe(results,side,(ok,warning) => {
          if (!live() || checking) return;
          confirm.disabled = !ok;
          prompt.textContent = warning || (armed ? verifyCopy(scan,original) : "Check the wear and print marks. Keep separate copies if unsure.");
        });
    }
  };
  const align = async () => {
    const selection = ++request, target = pick.value;
    flipped.clear();
    manual.clear();
    printConflict = false;
    printNotice.hidden = true;
    printNotice.textContent = "";
    aligned = null;
    ready = false;
    const original = byId.get(target);
    const live = () => current() && selection === request && pick.value === target;
    review = original ? reviewCopy(scan,original,live,deciding) : null;
    display(face);
    if (!original || !ids.includes(target)) return;
    try {
      const sources = linked && linkedBacking(scan, original) && linkedBacking(original, original);
      const result = await copyAlignment(scan, original, !!sources);
      if (!live()) return;
      aligned = result;
      ready = true;
      for (const side of result.half_turn) if (!manual.has(side)) flipped.add(side);
      const conflict = alignmentIssue(result);
      if (conflict) {
        printConflict = true;
        printNotice.textContent = conflict +
          (linked || otherCopies ? "" : " Check both faces before grading the new card.");
        printNotice.hidden = false;
      }
      display(face);
    } catch (_) {
      if (!live()) return;
      printConflict = true;
      ready = true;
      printNotice.textContent = noAlignment;
      printNotice.hidden = false;
      display(face);
    }
  };
  pick.onchange = align;
  region.onchange = () => display(face);
  const sameFiles = deciding && scan.same_files_as && byId.has(scan.same_files_as) && scan.same_files_as !== scan.card_id;
  centerContent.append(linked ? saved : centerText(otherCopies ? "Compare wear and print marks on these separate copies."
    : item?.reason || "Check both sides before combining measurements."),
    ...(sameFiles ? [h("p",{className:"notice warn"},"Both files match " + scan.same_files_as +
      ". Repeated images cannot identify a physical copy.")] : []),
    ...(item?.facts?.length ? [h("div", {className:"reading-facts"}, item.facts.map(f => h("span", {}, f)))] : []),
    ...(suggested && choose ? [centerText("Suggested original · " + suggested +
      ". Choose it only after checking the physical card.")] : []),
    h("div", {className:"pair-controls"}, (ids.length > 1 || choose && ids.length > 0) && pick, pass,
      h("div", {className:"center-actions"}, front, back), region, flip),
    results, ...(linked ? [measurements] : []), placement, printNotice, foot);
  return align();
}
async function resolveMatch(scan, original, selection) {
  if (centerState.busy) return;
  const separateMessage = result => result.check_pair ?
    "Kept separate. Check that both faces belong to this card before grading." : "Kept as a separate copy.";
  const submit = async () => {
    const response = await copyRequest("/api/rescans/match", {card_id:scan.card_id, stamp:scan.scanned_at,
      decision:original ? "link" : "separate", target_id:original?.card_id, target_stamp:original?.scanned_at,
      code:scan.card_code, ...selection});
    if (!response?.activity_id || response.card_id !== (original || scan).card_id ||
        response.linked !== !!original || original && !response.run_id) {
      refreshPending = true;
      throw new Error("No match receipt arrived. Reload and check Activity before deciding again.");
    }
    return response;
  };
  if (inboxDialog.open && state.rescan_session?.current?.scan_id !== scan.card_id) {
    centerDialog.close();
    return saveFlow(reviewFlow, submit, result => original ?
      "Linked rescan. Check measurement history for proposed changes." : separateMessage(result));
  }
  const version = centerState.version;
  centerState.busy = true;
  centerMessage("Saving your decision…");
  let saved = false;
  try {
    const answer = await submit();
    saved = refreshPending = true;
    await refresh();
    if (!centerDialog.open || version !== centerState.version) return;
    if (state.rescan_session?.current?.scan_id === scan.card_id || state.rescan_session?.current?.phase === "separate")
      openCenter("session");
    else if (answer.run_id) await openRun(answer.run_id);
    else { openCenter("matches"); centerMessage(separateMessage(answer)); }
  } catch (e) {
    if (version === centerState.version) centerMessage(saved ? "Decision saved. Reload to see the current matches." : e.message);
  }
  finally { centerState.busy = false; }
}

async function previewMeasurements(scope, extra = {}) {
  if (centerState.busy) return;
  const version = centerPage("history", "Measurement preview");
  centerState.busy = true;
  centerContent.append(centerText("Reading the saved scans. Your library stays available."));
  try {
    const job = await api("/api/measurements/preview", {scope, ...extra});
    trackJob(job);
    if (version === centerState.version && centerDialog.open) {
      centerState.job = job;
      reviewProgress(job);
    }
  } catch (e) {
    if (version === centerState.version) { centerContent.replaceChildren(); centerMessage(e.message); }
  } finally { centerState.busy = false; }
}
function reviewProgress(job) {
  if (!centerDialog.open || !centerState.job || !job) return;
  if (!sameWorkJob(centerState.job, job) || job.kind !== "preview" || centerState.job.started_at !== job.started_at) {
    centerState.job = null;
    openRun();
    return;
  }
  if (job.state === "running") {
    // (made once and then changed in place, as in identityProgress)
    if (![...centerContent.children].includes(centerState.checked?.bar)) {
      const {words, bar} = centerState.checked = {words:centerText(""), bar:h("progress", {ariaLabel:"Measurements checked"})};
      centerContent.replaceChildren(h("h3", {className:"center-section"}, "Checking saved scans"), words, bar,
        centerText("Nothing is applied while you preview. You can close this window and return in History."),
        centerButton("Stop preview", () => {
          if (centerDialog.open && sameWorkJob(centerState.job, job) && sameWorkJob(lanes.work, job) &&
              lanes.work.started_at === job.started_at && busy("work"))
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
const runStatus = {pending:"To review", saved:"Saved", protected:"Protected", dismissed:"Kept", undone:"Undone"};
function runDescription(run) {
  return [...Object.keys(runStatus).filter(k => run[k]).map(k => run[k] + " " + runStatus[k].toLowerCase()),
    run.unchanged ? run.unchanged + " unchanged" : ""].filter(Boolean).join(" · ") || "No cards in this selection";
}
async function openRun(id, preserve = false) {
  const scroll = preserve ? centerContent.scrollTop : 0;
  const version = centerPage("history", id ? "Review measurements" : "Measurement history");
  centerState.run = id;
  centerContent.append(centerText("Loading history…"));
  try {
    const data = await api("/api/measurements" + (id ? "?run_id=" + encodeURIComponent(id) : ""));
    if (version !== centerState.version || !centerDialog.open) return;
    centerContent.replaceChildren();
    if (id) drawRun(data);
    else {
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
    if (version === centerState.version) centerContent.replaceChildren(centerText(e.message),
      centerButton("Try again", () => openRun(id)));
  }
}
// History describes the decision at that time. Today's card might have been measured again.
function measurementResult(c) {
  if (c.keep_only) return {limits:"Check earlier findings", reason:c.reason, facts:"Saved measurements unchanged", more:[]};
  if (c.remeasure) return {limits:"Measure again", reason:c.reason, facts:"Saved measurements unchanged", more:[]};
  const kept = ["undone", "dismissed", "protected"].includes(c.state);
  const before = c.old ?? "—", after = c.new ?? "—";
  const limits = c.old != null && c.old === c.new ? "Scan limit unchanged · " + before :
    c.state === "saved" ? "Saved " + after + " · Was " + before :
    c.state === "undone" ? "Restored " + before + " · Was " + after :
    (kept ? "Kept " : "Current ") + before + " · Proposed " + after;
  const coverage = (front, back, level) => {
    const confidence = !level ? "" : level === "unrated" ? "Unrated" : nice(level) + " confidence";
    return ["Front " + (front ? front + "/4" : "—"), "Back " + (back ? back + "/4" : "—"),
      confidence].filter(Boolean).join(" · ");
  };
  const previous = coverage(c.old_front, c.old_back, c.previous_level);
  const proposal = coverage(c.front, c.back, c.level);
  const change = (from, to) => from !== to && to ? (from || "—") + " → " + to : to;
  if (!kept) return {limits, reason:c.reason, label:"Previous finding",
    facts:coverage(change(c.old_front, c.front), change(c.old_back, c.back), c.level),
    more:c.old != null ? [c.previous_reason, previous].filter(Boolean) : []};
  if (c.state === "protected") return {limits, reason:c.reason, facts:previous,
    label:"Compare measurements", more:[c.previous_reason, "Proposed · " + proposal].filter(Boolean)};
  return {limits, reason:c.previous_reason, facts:previous, label:"Discarded measurement",
    more:[c.reason, proposal].filter(Boolean)};
}
function drawRun(data) {
  const byId = centerCards();
  const ids = status => data.changes.filter(c => c.state === status).map(c => c.card_id);
  const pending = ids("pending"), saved = ids("saved");
  const controls = h("div", {className:"center-actions"});
  if (pending.length > 1) {
    if (!data.changes.some(c => c.state === "pending" && (c.remeasure || c.keep_only)))
      controls.append(centerButton("Apply " + pending.length + " changes", () => decide("apply", pending), "primary"));
    controls.append(centerButton("Keep all current", () => decide("dismiss", pending)));
  }
  if (saved.length > 1) controls.append(centerButton("Undo " + saved.length + " saved", () => decide("undo", saved)));
  const list = h("div", {className:"run-items"});
  const status = h("select", {ariaLabel:"Review status"}, h("option", {value:""}, "All results"),
    ...Object.keys(runStatus).filter(k => data[k]).map(k => h("option", {value:k}, runStatus[k] + " (" + data[k] + ")")));
  const search = h("input", {type:"search", placeholder:"Search this review", ariaLabel:"Search this review"});
  const renderItems = () => {
    const q = search.value.trim().toLowerCase();
    const matches = data.changes.filter(c => (!status.value || status.value === c.state) &&
      [c.player, c.batch, c.card_id, c.reason, c.previous_reason].join(" ").toLowerCase().includes(q));
    const visible = [];
    for (const c of matches) {
      const card = byId.get(c.card_id);
      const actions = h("div", {className:"center-actions"});
      if (c.state === "pending") {
        if (!c.remeasure && !c.keep_only) actions.append(centerButton("Apply", () => decide("apply",[c.card_id]), "primary"));
        else if (!c.keep_only && card && !positionConflict(card) && !isRescan(card))
          actions.append(centerButton("Preview saved scans", () =>
            previewMeasurements("card", {card_id:c.card_id}), "primary"));
        actions.append(centerButton("Keep current", () => decide("dismiss",[c.card_id])));
      }
      if (c.state === "saved") actions.append(centerButton("Undo", () => decide("undo",[c.card_id])));
      if (c.state === "protected" && card && !isRescan(card))
        actions.append(centerButton("Prepare rescan", () => showRescanSetup(card)));
      const result = measurementResult(c);
      visible.push(h("article", {className:"pull-row review-change"}, card ? centerPhoto(card) : h("span", {}),
        h("div", {className:"pull-copy"}, h("strong", {}, card ? cardTitle(card) : nice(c.player) || c.card_id),
          h("small", {}, c.card_id + " · " + runStatus[c.state]),
          h("div", {className:"center-limit"}, result.limits),
          result.reason && h("p", {}, result.reason), h("small", {}, result.facts),
          result.more.length > 0 && h("details", {}, h("summary", {}, result.label), result.more.map(text => centerText(text)))),
        actions));
    }
    list.replaceChildren(...(visible.length ? visible : [centerText("No changes match this filter.")]));
    controls.hidden = !!(status.value || q);
  };
  status.onchange = search.oninput = renderItems;
  centerContent.append(h("div", {className:"center-run-title"}, h("strong", {}, data.label),
    centerButton("All reviews", () => openRun())), centerText(centerTime(data.created) + " · " + runDescription(data)));
  if (data.protected) centerContent.append(centerText("Protected measurements stay as they are. Check the missing evidence in the pull list."));
  centerContent.append(controls);
  if (data.changes.length) {
    if (data.changes.length > 4) centerContent.append(h("div", {className:"run-filters"}, search, status));
    centerContent.append(list);
    renderItems();
  } else centerContent.append(centerText("No changes to save."));
  async function decide(action, cardIds) {
    if (centerState.busy || secondClick) return;
    const version = centerState.version;
    const verb = {apply:"Apply changes to", undo:"Undo measurements for", dismiss:"Keep existing measurements for"}[action];
    if (cardIds.length > 1 && !window.confirm(verb + " " + cardsOf(cardIds.length) + "? Your grades and prices stay the same.")) return;
    centerState.busy = true;
    centerMessage("Saving…");
    try {
      await api("/api/measurements/decide", {run_id:data.id, action, card_ids:cardIds});
      for (const cid of cardIds) clearCardInspectCaches(cid);
      await refresh();
      if (centerDialog.open && version === centerState.version) {
        await openRun(data.id, true);
        centerMessage(action === "apply" ? "Measurements saved." : action === "undo" ? "Earlier measurements restored." : "Earlier measurements kept.");
      }
    } catch (e) { if (version === centerState.version) centerMessage(e.message); }
    finally { centerState.busy = false; }
  }
}
$("tool-center").onclick = () => openCenter();
$("tool-history").onclick = () => openRun();
$("center-close").onclick = () => centerDialog.close();
centerDialog.onclose = () => {
  if (!centerDialog.open) {
    centerState.checkComparison = centerState.job = null;
    centerState.matchesList = false;
  }
};
