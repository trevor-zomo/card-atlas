// The server owns every session and decision. Local state only remembers where to look.
function comparisonImage(card, side, region, label, turned) {
  const corner = region && region !== "detail", detail = region === "detail";
  const code = turned ? {tl:"br", tr:"bl", bl:"tr", br:"tl"}[region] : region;
  const source = corner ? cornerUrl(card, side, code) : imageUrl(card, side);
  const caption = centerCardLabel(card) + " · " + side;
  const image = h("img", {alt:label + " " + side, src:corner || detail ? source : imageUrl(card, side, 780)});
  const angle = turned ? 180 : 0;
  image.style.rotate = angle + "deg";
  const button = h("button", {type:"button", className:"match-art" + (detail ? " print-detail" : ""),
    ariaLabel:"Enlarge " + label, onclick:() => openLightbox(source, caption, "", "", angle)}, image);
  image.onerror = () => { button.replaceChildren("Area unavailable"); button.disabled = true; };
  return button;
}

function comparisonMeasurements(card, side, turned) {
  const ratio = value => turned ? value.split("/").reverse().join("/") : value;
  const details = [card.card_size && nice(card.card_size) + " size"];
  if (side === "front") {
    if (card.centering_left_right) details.push("Left/right " + ratio(card.centering_left_right));
    if (card.centering_top_bottom) details.push("Top/bottom " + ratio(card.centering_top_bottom));
    if (card.corner_wear) details.push("Corner wear " + card.corner_wear + " mm");
    if (borderShare(card)) details.push("Border marks " + borderShare(card));
  }
  return h("div", {className:"match-measures"}, details.filter(Boolean).map(s => h("small", {}, s)));
}

function sessionLaunch(list) {
  const session = state.rescan_session, first = list.filter(c => c.priority === 0);
  const start = rows => changeSession("start", rows.map(c => c.card_id));
  const actions = h("div", {className:"center-actions"});
  if (session?.current) actions.append(centerButton("Resume session", () => openCenter("session"), "primary"));
  else {
    if (first.length) actions.append(centerButton("Start with " + first.length + " urgent", () => start(first), "primary"));
    if (list.length && list.length !== first.length)
      actions.append(centerButton("Start " + cardsOf(list.length), () => start(list), first.length ? "" : "primary"));
    if (session) actions.append(centerButton("See results", () => openCenter("session")));
  }
  const title = session?.current ? "Session · " + session.done + " of " + session.total + " done" : "Guided rescan";
  $("session-launch").replaceChildren((list.length || session) ? h("section", {className:"guided-start"},
    h("div", {}, h("strong", {}, title), h("small", {}, session?.current ? "Pick up where you left off." :
      "One card at a time. Your place is saved.")), actions) : "");
}

async function changeSession(action, cardIds, cleanupVersion) {
  if (centerState.busy) return;
  centerState.busy = true;
  const before = state.rescan_session, version = centerState.version;
  try {
    const data = await api("/api/rescans/session", {action, version:before?.version, card_ids:cardIds, cleanup_version:cleanupVersion});
    state.rescan_session = data.session;
    if (preparedRescan?.step && preparedRescan.step !== data.session?.step && !photos.length) clearPreparedRescan();
    await refresh();
    if (centerDialog.open && centerState.version === version) openCenter(data.session ? "session" : "pull");
  } catch (error) {
    if (centerState.version === version) centerMessage(error.message);
  } finally { centerState.busy = false; }
}

let guidedJob = null;
function followGuidedJob(job) {
  guidedJob = job?.number ? {lane:job.lane, number:job.number} : null;
  workspaceProgress();
}
function workspaceProgress() {
  if (centerDialog.open && centerState.page === "session") {
    const tracked = guidedJob && lanes[guidedJob.lane];
    const job = tracked?.number === guidedJob?.number && tracked;
    const working = busy("scan") ? lanes.scan : busy("work") ? lanes.work : null;
    if (working) {
      centerMessage(stepLine(working));
      if (working.quality_review) $("center-message").append(
        centerButton("Review scans", () => showLoadCheck(working.quality_review)));
    }
    else if (job && job.state !== "running") {
      centerMessage(job.problem || (job.state !== "done" ? job.message : ""));
      if (guidedJob.scanID) turns[guidedJob.scanID] = (turns[guidedJob.scanID] || 0) + 1;
      guidedJob = null;
    } else if (centerState.activity) centerMessage();
    centerState.activity = !!working;
    for (const control of centerContent.querySelectorAll("[data-session-action]"))
      control.disabled = !!working || disconnected();
  }
  if (identityDialog.open) identityProgress();
}

async function scanSession(card, step) {
  if (centerState.busy || busy("scan") || submitting) return;
  centerState.busy = true;
  centerMessage("Starting the feeder…");
  try {
    const job = await api("/api/scan", {batch:card.batch, resolution:600, single_sided:false, second_look:true,
      check_before_add:state.scan_repairs ? true : undefined,
      rescan_target:card.card_id, rescan_stamp:card.scanned_at, rescan_code:card.card_code, rescan_step:step,
      device:$("device").value || undefined, full_area:$("fullarea").checked, flip:$("flip").checked});
    trackJob(job);
    followGuidedJob(job);
  } catch (error) { centerMessage(error.message); }
  finally { centerState.busy = false; }
}

async function readSessionScan(scan) {
  if (centerState.busy || busy("work")) return;
  centerState.busy = true;
  try {
    const job = await api("/api/identities/read", {card_id:scan.card_id});
    trackJob(job);
    followGuidedJob(job);
    if (guidedJob) guidedJob.scanID = scan.card_id;
  } catch (error) { centerMessage(error.message); }
  finally { centerState.busy = false; }
}

const sessionLimit = value => value == null || value === "" ? "No limit measured" : "Scan limit " + value;
function coverageBlock(title, limit, front, back) {
  const count = v => v == null || v === "" ? "—" : v + "/4";
  return h("div", {}, h("small", {}, title), h("strong", {}, sessionLimit(limit)),
    h("small", {}, "Corners · Front " + count(front) + " · Back " + count(back)));
}

function drawSession() {
  const session = state.rescan_session;
  if (!session) return openCenter("pull");
  const cards = centerCards(), item = session.current;
  const button = (title, handler, primary = false) => {
    const b = centerButton(title, handler, primary ? "primary" : "");
    b.dataset.sessionAction = "1";
    return b;
  };
  const commit = (title, action, primary) => button(title, () => changeSession(action), primary);
  const totals = session.accepted + " accepted · " + session.aside + " set aside · " + session.skipped + " skipped";
  const heading = h("div", {className:"session-heading"},
    h("strong", {}, item ? "Card " + (session.done + 1) + " of " + session.total : "Session results"),
    h("small", {}, totals), h("progress", {value:session.done, max:session.total, ariaLabel:"Rescans reviewed"}));
  centerContent.replaceChildren(heading);
  if (!item) {
    const labels = {accept:"Accepted", aside:"Set aside", skip:"Skipped"};
    const left = session.total - session.done;
    centerContent.append(centerText(cardsOf(session.done) + " reviewed · " + session.retries + " retries" +
      (left ? " · " + left + " unreviewed" : "")),
      h("div", {className:"center-actions session-results"}, commit("Back to pull list", "close", true),
        centerButton("Measurement history", () => openRun())),
      ...session.outcomes.map(o => h("div", {className:"session-outcome"},
        h("span", {}, cards.get(o.card_id) ? centerCardLabel(cards.get(o.card_id)) : o.card_id),
        h("strong", {}, labels[o.action]), o.action === "accept" && h("small", {}, sessionLimit(o.old) + " → " + sessionLimit(o.new)))));
    workspaceProgress();
    return;
  }
  const card = cards.get(item.card_id), scan = cards.get(item.scan_id);
  const result = item.phase === "result";
  const main = h("div", {className:"session-main"});
  const actions = h("div", {className:"center-actions session-options"});
  const aside = h("div", {className:"center-actions session-aside"});
  centerContent.append(main, h("div", {className:"session-grades"},
    coverageBlock("Saved", item.old, item.old_front, item.old_back),
    result && coverageBlock("Combined", item.new, item.front, item.back)));
  main.append(card ? centerPhoto(card) : "", h("div", {},
    h("h3", {}, card ? cardTitle(card) : item.card_id),
    card && h("small", {}, [card.year, nice(card.brand), locateCard(card)].filter(Boolean).join(" · ")),
    h("p", {}, item.reason), item.locations?.length > 0 && h("div", {className:"center-sites"}, locationText(item.locations))));
  const title = {ready:"Load this card only", identify:"Check the new scan", compare:"Confirm the copy",
    changed:"Original changed", separate:"Scans kept separate", multiple:"More than one card arrived",
    result:item.ok ? "Requested areas visible" : "Keep the saved measurements"}[item.phase];
  const instructions = h("section", {className:"session-instructions"}, h("strong", {}, title),
    h("p", {}, item.message));
  if (result && !item.ok && item.missing?.length)
    instructions.append(h("small", {}, "Still missing · " + locationText(item.missing)));
  if (item.phase === "ready" && card) {
    if (state.scanner) actions.append(button("Scan at 600 dpi", () => scanSession(card, session.step), true));
    if (submitting || photos.length) instructions.append(centerText("Finish or clear your current photo selection in Add cards."));
    else for (const [source, label] of [["photos","Choose photos"], ["folder","Import folder"]])
      actions.append(button(label, () => prepareRescan(source, card, session.step), !state.scanner && source === "photos"));
  } else if (item.phase === "identify" && scan) {
    actions.append(button("Identify this scan", () => readSessionScan(scan), true),
      centerButton("Enter details", () => centerDetail(scan, true)));
  } else if (item.phase === "multiple") actions.append(centerButton("Check matches", () => openCenter("matches"), "primary"));
  if (item.ok) actions.append(commit("Accept & continue", "accept", true));
  if (scan) actions.append(centerButton("Compare scans", () => showPair(scan), item.phase === "compare" ? "primary" : ""));
  if (!["ready","changed"].includes(item.phase)) actions.append(commit("Scan again", "retry", result && !item.ok));
  aside.append(commit("Skip", "skip"), commit("Set aside", "aside"));
  const finish = button("End session", () => {
    if (finish.dataset.sure) return changeSession("end");
    finish.dataset.sure = "1"; finish.textContent = "End now";
    centerMessage("Cards you haven’t reached stay in the pull list. Use Done to pause instead.");
  });
  aside.append(finish);
  centerContent.append(instructions, actions, aside,
    centerText(item.phase === "changed" ? "The replacement card stays untouched. Done saves your place." :
      "Set aside marks this card as pulled. Done saves your place across devices."));
  workspaceProgress();
}
