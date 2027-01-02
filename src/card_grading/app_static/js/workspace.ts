// The server owns every session and decision. Local state only remembers where to look.
type ComparisonRegion = ScanCorner | "detail" | "";
function comparisonImage(card: CardView, side: ScanFace, region: ComparisonRegion, label: string, turned: boolean) {
  const detail = region === "detail";
  const source = region && !detail ? cornerUrl(card, side, comparisonCorner(region, turned)) : imageUrl(card, side);
  const caption = centerCardLabel(card) + " · " + side;
  const image = h("img", {alt:label + " " + side, src:region ? source : imageUrl(card, side, 780)});
  const angle = turned ? 180 : 0;
  image.style.rotate = angle + "deg";
  const button = h("button", {type:"button", className:"match-art" + (detail ? " print-detail" : ""),
    ariaLabel:"Enlarge " + label, onclick:() => openLightbox(source, caption, "", "", angle)}, image);
  image.onerror = () => { button.replaceChildren("Area unavailable"); button.disabled = true; };
  return button;
}

function comparisonMeasurements(card: CardView, side: ScanFace, turned: boolean) {
  const ratio = (value: string) => turned ? value.split("/").reverse().join("/") : value;
  const details = [card.card_size && nice(card.card_size) + " size"];
  if (side === "front") {
    if (card.centering_left_right) details.push("Left/right " + ratio(card.centering_left_right));
    if (card.centering_top_bottom) details.push("Top/bottom " + ratio(card.centering_top_bottom));
    if (card.corner_wear) details.push("Corner wear " + card.corner_wear + " mm");
    if (borderShare(card)) details.push("Border marks " + borderShare(card));
  }
  return h("div", {className:"match-measures"}, details.filter(Boolean).map(s => h("small", {}, s)));
}

function sessionLaunch(list: RescanItem[]) {
  const session = state.rescan_session, first = list.filter(c => c.priority === 0);
  const start = (rows: RescanItem[]) => changeSession("start", rows.map(c => c.card_id));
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

async function changeSession(action: string, cardIds?: string[], cleanupVersion?: string) {
  if (centerState.busy || feedPosting || feedReview) return;
  centerState.busy = true;
  const before = state.rescan_session, version = centerState.version;
  try {
    const data: {session: GuidedSession | null} = await api("/api/rescans/session", {action, version:before?.version, card_ids:cardIds, cleanup_version:cleanupVersion});
    state.rescan_session = data.session;
    if (preparedRescan?.step && preparedRescan.step !== data.session?.step && !photos.length) clearPreparedRescan();
    await refresh();
    if (centerDialog.open && centerState.version === version) openCenter(data.session ? "session" : "pull");
  } catch (error) {
    if (centerState.version === version) centerMessage(errorMessage(error));
  } finally { centerState.busy = false; }
}

function localReadSummary(job: WorkerJob) {
  if (job.state === "done" && job.message && job.problem)
    return [...new Set((jobMessage(job) + " " + jobMessage(job, job.problem)).split(/(?<=[.!?])\s+/))].join(" ");
  return job.problem ? jobMessage(job, job.problem) : jobMessage(job) ||
    (job.state === "failed" ? "The read failed. Check Jobs." :
      job.state === "done" && !job.card_ids?.length ? "No match saved. Check the rescan manually in Matches." : "");
}

let guidedJob: TrackedJob | null = null;
function followGuidedJob(job: ImportReceipt, scanID = "", local = false) {
  guidedJob = job && "number" in job && job.number ? {lane:job.lane, kind:job.kind, number:job.number, request_id:job.request_id,
    scanID, local, fenced:local && job.state !== "running", library:identityKey()} : null;
  workspaceProgress();
}
function workspaceProgress() {
  const sameLibrary = (tracked: TrackedJob) => !tracked?.library || tracked.library === identityKey();
  if (centerState.readJob) {
    const tracked = centerState.readJob;
    if (!sameLibrary(tracked)) {
      centerState.readJob = null;
    } else {
      const live = lanes[tracked.lane];
      const match = live && sameWorkJob(live, tracked);
      if (!match || live.state !== "running") {
        centerState.readJob = null;
        if (match && tracked.scanID) turns[tracked.scanID] = (turns[tracked.scanID] || 0) + 1;
        if (tracked.local && (!match || !sameWorkJob(state.jobs?.work, live) || state.jobs.work?.state !== live.state))
          waitForLocalCards();
        if (centerDialog.open && centerState.page === "matches" && centerState.matchesList) {
          if (match && tracked.scanID) drawMatches();
          if (centerState.version === tracked.page)
            centerMessage(match ? localReadSummary(live) :
              "The Mac read is no longer the current job. Check Jobs and refresh Matches.");
        }
      }
    }
  }
  if (guidedJob && !sameLibrary(guidedJob)) {
    guidedJob = null;
    centerState.activity = false;
  }
  const onSession = centerDialog.open && centerState.page === "session";
  const tracked = guidedJob && lanes[guidedJob.lane];
  const job = tracked?.number === guidedJob?.number && tracked?.request_id === guidedJob?.request_id && tracked;
  const lostGuided = !!guidedJob?.local && !sameWorkJob(tracked, guidedJob);
  if (lostGuided) {
    guidedJob = null;
    waitForLocalCards();
  } else if (guidedJob && job && job.state !== "running") {
    const finished = guidedJob;
    guidedJob = null;
    if (finished.scanID) turns[finished.scanID] = (turns[finished.scanID] || 0) + 1;
    if (finished.local && !finished.fenced &&
        (!sameWorkJob(state.jobs?.work, job) || state.jobs.work?.state !== job.state))
      waitForLocalCards();
    if (onSession) {
      const read = finished.local || !!finished.scanID;
      centerMessage(read ? localReadSummary(job) :
        job.problem ? jobMessage(job, job.problem) : job.state !== "done" ? jobMessage(job) : "");
      centerState.activity = false;
    }
  }
  if (onSession) {
    const working = busy("scan") ? lanes.scan : busy("work") ? lanes.work : null;
    if (working) {
      centerMessage(stepLine(working));
      const review = working.quality_review;
      if (review) $("center-message").append(
        centerButton("Review scans", () => showLoadCheck(review)));
    } else if (lostGuided) {
      centerMessage("The Mac read is no longer the current job. Check Jobs and refresh.");
    } else if (centerState.activity) {
      centerMessage();
    }
    centerState.activity = !!working;
    for (const control of centerContent.querySelectorAll<HTMLButtonElement>("[data-session-action]"))
      control.disabled = !!working || disconnected() || feedPosting || centerState.busy ||
        (control.dataset.read === "rescan" && (control.dataset.spent === "1" || idReview.readAfter >= appliedRequest));
  } else if (centerDialog.open && centerState.page === "matches") {
    for (const control of centerContent.querySelectorAll<HTMLButtonElement>('[data-read="rescan"]'))
      control.disabled = control.dataset.spent === "1" || centerState.busy || busy("work") || busy("scan") ||
        disconnected() || feedPosting || idReview.readAfter >= appliedRequest;
  }
  if (identityDialog.open) identityProgress();
}

function scanSession(card: CardView, step: string) {
  if (!card || !step || centerState.busy || busy("scan") || submitting) return;
  const target: RescanTarget = {...rescanTarget(card, step), source:"feeder"};
  const reason = targetProblem(target) || (requiresNonFeeder(card) && fileAdvice) ||
    (protectedDraft() && protectedDraftNote(protectedDraft()));
  if (reason) return centerMessage(reason);
  reviewFeed(() => scannerPass("guided", target));
}

function directedRead(scan: CardView | undefined, guided = false) {
  if (!scan?.rescan_target || identityQueue().local_reader !== true || !awaitingMatch(scan) || scan.card_code ||
      scan.protection || scan.rescan_blocked || hasSharedScan(scan)) return null;
  const id = scan.card_id, card = centerCards(), original = card.get(scan.rescan_target);
  if (!original || original.protection || !original.card_code || hasSharedScan(original) ||
      positionConflict(original) || positionConflict(scan)) return null;
  const rows = centerMatches().filter(m => m.card_id === id);
  const current = state.rescan_session?.current;
  if (rows.length !== 1 || rows[0]?.target_id !== original.card_id ||
      (guided && (current?.phase !== "identify" || current.scan_id !== id || current.card_id !== original.card_id)))
    return null;
  const version = rows[0].local_read_version;
  if (typeof version !== "string" || !/^[a-f0-9]{64}(?:\.[a-f0-9]{64}){3}$/.test(version) ||
      typeof scan.batch !== "string") return null;
  return {batch:scan.batch, targets:[{card_id:id, version}]};
}
function localRescanButton(scan: CardView, guided = false) {
  const plan = directedRead(scan, guided);
  if (!plan || !scan.rescan_target) return null;
  const ids: [string, string] = [scan.card_id, scan.rescan_target], selected = freezeCards(ids);
  const page = centerState.version;
  let sent = false;
  const button = centerButton("Read rescan on Mac", async () => {
    if (sent || secondClick || centerState.busy || busy("work") || busy("scan") || disconnected() ||
        feedPosting || idReview.readAfter >= appliedRequest ||
        !centerDialog.open || centerState.version !== page) return;
    const live = directedRead(centerCards().get(ids[0]), guided);
    if (!sameSelection(selected, ids) || ids.some(id => cardEdits.has(id)) ||
        JSON.stringify(plan) !== JSON.stringify(live)) return centerMessage(copyChanged);
    const before = lanes.work, source = state.home?.source;
    sent = button.disabled = centerState.busy = true;
    button.dataset.spent = "1";
    centerMessage("Reading the two saved faces on the library Mac. Confirm the copy separately.");
    try {
      const receipt: WorkerJob = await requestJSON("/api/rescans/local/v1", {method:"POST", redirect:"error",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify(plan),
        signal:window.AbortSignal?.timeout?.(30000)});
      if (selected.library_key !== state.home?.source?.key || libraryChanged) throw new Error(copyChanged);
      const job = localReadReceipt(receipt, before, true);
      polling = null;
      if (job.state !== "running" || stateRequest > appliedRequest) waitForLocalCards();
      trackJob(job);
      if (guided) {
        followGuidedJob(job, ids[0], true);
      } else {
        if (job.state !== "running") turns[ids[0]] = (turns[ids[0]] || 0) + 1;
        if (centerDialog.open && centerState.version === page) {
          openCenter("matches");
          centerMessage(job.state === "running" ? "Reading the rescan. Check Jobs before confirming a copy." :
            localReadSummary(job));
        }
        if (job.state === "running" && sameWorkJob(lanes[job.lane], job)) {
          centerState.readJob = {lane:job.lane, kind:job.kind, number:job.number, request_id:job.request_id,
            scanID:ids[0], page:centerDialog.open && centerState.matchesList ? centerState.version : null,
            local:true, library:identityKey()};
        }
      }
    } catch {
      // A lost response might follow a successful read. Refresh the queue only.
      if (!sameReadSource(selected.library_key, source)) return;
      checkMacReadAfterLoss(before, guided ? "session" : "matches", ids[0]);
      if (centerDialog.open && centerState.version === page)
        centerMessage("Read status unknown. Check Jobs and reopen Matches before trying again.");
    } finally {
      centerState.busy = false;
      workspaceProgress();
    }
  }, "primary");
  button.dataset.read = "rescan";
  if (guided) button.dataset.sessionAction = "1";
  button.disabled = centerState.busy || busy("work") || busy("scan") || disconnected() ||
    feedPosting || idReview.readAfter >= appliedRequest;
  return button;
}

async function readSessionScan(scan: CardView) {
  const current = state.rescan_session?.current;
  if (centerState.busy || busy("work") || identityQueue().external_reader === false ||
      current?.phase !== "identify" || current.scan_id !== scan.card_id) return;
  centerState.busy = true;
  workspaceProgress();
  try {
    const job: WorkerJob = await api("/api/identities/read", {card_id:scan.card_id});
    trackJob(job);
    followGuidedJob(job, scan.card_id);
  } catch (error) { centerMessage(errorMessage(error)); }
  finally {
    centerState.busy = false;
    workspaceProgress();
  }
}

const sessionLimit = (value: number | string | null | undefined) => value == null || value === "" ? "No limit measured" : "Scan limit " + value;
function coverageBlock(title: string, limit: MeasurementCounts["old"], front?: string, back?: string) {
  const count = (v?: string) => v == null || v === "" ? "—" : v + "/4";
  return h("div", {}, h("small", {}, title), h("strong", {}, sessionLimit(limit)),
    h("small", {}, "Corners · Front " + count(front) + " · Back " + count(back)));
}

function drawSession() {
  const session = state.rescan_session;
  if (!session) return openCenter("pull");
  const cards = centerCards(), item = session.current;
  const button = (title: string, handler: ButtonAction, primary = false) => {
    const b = centerButton(title, handler, primary ? "primary" : "");
    b.dataset.sessionAction = "1";
    return b;
  };
  const commit = (title: string, action: string, primary = false) => button(title, () => changeSession(action), primary);
  const totals = session.accepted + " accepted · " + session.aside + " set aside · " + session.skipped + " skipped";
  const heading = h("div", {className:"session-heading"},
    h("strong", {}, item ? "Card " + (session.done + 1) + " of " + session.total : "Session results"),
    h("small", {}, totals), h("progress", {value:session.done, max:session.total, ariaLabel:"Rescans reviewed"}));
  centerContent.replaceChildren(heading);
  if (!item) {
    const labels: Record<string, string> = {accept:"Accepted", aside:"Set aside", skip:"Skipped"};
    const left = session.total - session.done;
    centerContent.append(centerText(cardsOf(session.done) + " reviewed · " + session.retries + " retries" +
      (left ? " · " + left + " unreviewed" : "")),
      h("div", {className:"center-actions session-results"}, commit("Back to pull list", "close", true),
        centerButton("Measurement history", () => openRun())),
      ...session.outcomes.map(o => h("div", {className:"session-outcome"},
        h("span", {}, cards.get(o.card_id) ? centerCardLabel(cards.get(o.card_id)!) : o.card_id),
        h("strong", {}, labels[o.action]), o.action === "accept" && h("small", {}, sessionLimit(o.old) + " → " + sessionLimit(o.new)))));
    workspaceProgress();
    return;
  }
  const card = cards.get(item.card_id), scan = item.scan_id ? cards.get(item.scan_id) : undefined;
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
    h("p", {}, captureAdvice(item.reason)), item.locations?.length > 0 && h("div", {className:"center-sites"}, locationText(item.locations))));
  const title = {ready:"Capture this card only", identify:"Check the new scan", compare:"Confirm the copy",
    changed:"Original changed", separate:"Scans kept separate", multiple:"More than one card arrived",
    result:item.ok ? "Requested areas visible" : "Keep the saved measurements"}[item.phase];
  const instructions = h("section", {className:"session-instructions"}, h("strong", {}, title),
    h("p", {}, captureAdvice(item.message)));
  if (result && typeof item.backed === "number" && Number.isInteger(item.backed) && item.backed >= 0 && item.backed <= 8)
    instructions.append(h("p", {}, item.backed + " of 8 corners have confirmed 0.5 mm backing across these scans."));
  if (result && !item.ok && item.missing?.length)
    instructions.append(h("small", {}, "Still unconfirmed · " + locationText(item.missing)));
  if (result && Array.isArray(item.jpeg_review) && item.jpeg_review.length && item.jpeg_review.every(s => paperSites.includes(s))) {
    instructions.append(h("p", {}, "Check the original Epson JPEG before another pass · " + locationText(item.jpeg_review)));
    if (card) actions.append(centerButton("Review originals", () => centerDetail(card), "primary"));
  }
  if (item.phase === "ready" && card) {
    const blocked = targetProblem(rescanTarget(card, session.step));
    const scanner = state.scanner && !blocked && !requiresNonFeeder(card) && !protectedDraft() && !feedRecovery;
    if (blocked || requiresNonFeeder(card)) instructions.append(centerText([card.feeder_hold, blocked || fileAdvice].filter(Boolean).join(" ")));
    if (scanner) {
      if (guidedScannerReady())
        actions.append(button(pilotMode ? "Review pilot · 1 card" : "Review 600 dpi pass", () => scanSession(card, session.step), true));
      else if (!preparedRescan && !photos.length)
        instructions.append(centerText("Open Scanner settings to find and choose a scanner before reviewing a pass."));
      if (!photos.length) actions.append(button("Scanner settings", () => prepareRescan("feeder", card, session.step)));
    } else if (protectedDraft()) instructions.append(centerText(protectedDraftNote(protectedDraft())));
    if (submitting || photos.length) instructions.append(centerText("Finish or clear your current photo selection in Add cards."));
    else if (!blocked) for (const [source, label] of [["photos","Choose photos"], ["folder","Import folder"]] as const)
      if (!protectedImport(source)) actions.append(button(label, () => prepareRescan(source, card, session.step), !scanner && source === "photos"));
  } else if (item.phase === "identify" && scan) {
    const model = identityQueue().external_reader !== false;
    const local = localRescanButton(scan, true);
    if (local) {
      actions.append(local);
      instructions.append(centerText("Read only this saved pair. Compare both faces before confirming the copy."));
    }
    if (model) actions.append(button(identityQueue().local_reader === true ? "Identify with model" : "Identify this scan",
      () => readSessionScan(scan), !local));
    actions.append(button("Enter details", () => centerDetail(scan, true), !model && !local));
  } else if (item.phase === "multiple") actions.append(centerButton("Check matches", () => openCenter("matches"), "primary"));
  if (item.ok) actions.append(commit("Accept & continue", "accept", true));
  if (scan) actions.append(centerButton("Compare scans", () => showPair(scan), item.phase === "compare" ? "primary" : ""));
  if (item.phase === "separate" || (result && !item.ok && !item.jpeg_review?.length))
    actions.append(commit("Prepare another capture", "retry", result));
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
