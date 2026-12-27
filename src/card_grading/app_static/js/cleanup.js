// The server owns the pass and all its decisions. Closing this dialog simply pauses it.
const cleanupDialog = $("cleanup-dialog");
const cleanupState = {busy:false, displayed:""};

function withCleanup(tasks) {
  const pass = state.home?.cleanup;
  if (!pass || (!pass.active && !pass.total)) return tasks;
  const others = tasks.filter(t => !["review", "pairs", "urgent"].includes(t.kind));
  const priority = ["session", "matches"].includes(others[0]?.kind) || (!pass.active && others[0]?.resume);
  others.splice(priority ? 1 : 0, 0, {kind:"cleanup", card_id:pass.current?.card_id});
  return others;
}

function cleanupCounts(pass) {
  const {pair, identity, rescan} = pass.counts;
  return [pair && (pair === 1 ? "1 flagged pair" : pair + " flagged pairs"),
    identity && (identity === 1 ? "1 uncertain identity" : identity + " uncertain identities"),
    rescan && (rescan === 1 ? "1 urgent rescan" : rescan + " urgent rescans")].filter(Boolean).join(" · ");
}

function cleanupTaskInfo(pass) {
  const left = pass.remaining, finished = !left && pass.active;
  const title = finished ? "Cleanup results" : cardsOf(left) + (pass.active ? " left in cleanup" : " to check");
  const help = finished ? (pass.skipped ? cardsOf(pass.skipped) + " skipped for now." : "Nothing left in this pass.") :
    cleanupCounts(pass);
  return {title, help, action:finished ? "Review results" : pass.active ? "Resume cleanup" : "Guided cleanup", icon:"check"};
}

function openCleanup() {
  if (!state.home?.cleanup) return;
  collectionNote("cleanup-note");
  cleanupState.displayed = "";
  if (!cleanupDialog.open) cleanupDialog.showModal();
  refreshCleanup();
}

function cleanupReceipt(message, activityID) {
  collectionNote("cleanup-note", message);
  if (activityID) $("cleanup-note").append(centerButton("Undo", async () => {
    if (cleanupState.busy) return;
    cleanupState.busy = true;
    try {
      await reverseChange(activityID);
      collectionNote("cleanup-note", "Undone. The previous details are restored.");
    } catch (error) { collectionNote("cleanup-note", error.message); }
    finally { cleanupState.busy = false; refreshCleanup(); }
  }));
}

async function changeCleanup(pass, action) {
  if (cleanupState.busy || secondClick || !cleanupDialog.open) return;
  cleanupState.busy = true;
  const version = pass.version;
  collectionNote("cleanup-note", "Saving progress…");
  for (const button of cleanupDialog.querySelectorAll("button")) button.disabled = true;
  let saved = false;
  try {
    await api("/api/cleanup", {action, version});
    saved = refreshPending = true;
    await refresh();
    collectionNote("cleanup-note");
    if (action === "finish") cleanupDialog.close();
    if (action === "revisit") collectionNote("cleanup-note", "Skipped cards returned to this pass.");
    if (action === "skip") collectionNote("cleanup-note", "Skipped for now. The card hasn’t changed.");
  } catch (error) {
    refreshPending = true;
    collectionNote("cleanup-note", saved ? "Progress saved. Reload to see the next card." : error.message);
    $("cleanup-note").append(centerButton("Reload", async () => {
      try { await refresh(); collectionNote("cleanup-note"); }
      catch (e) { collectionNote("cleanup-note", e.message); }
    }));
  } finally {
    cleanupState.busy = $("cleanup-close").disabled = false;
    cleanupState.displayed = "";
    refreshCleanup();
  }
}

function cleanupCard(pass, body, actions) {
  const step = pass.current, card = centerCards().get(step.card_id);
  if (!card) {
    body.append(centerText("This card changed. Reload the library to continue."));
    actions.append(centerButton("Reload", () => tick(true)));
    return;
  }
  const kind = {pair:"Check the scan pair", identity:"Check the identity", rescan:"Rescan this copy"}[step.kind];
  const name = card.card_code ? cardTitle(card) : card.card_id;
  const scan = step.scan || {card_id:step.card_id};
  body.append(h("div", {className:"cleanup-card"},
    h("h3", {}, name === card.card_id ? kind : name),
    centerText([name === card.card_id ? "" : kind, locateCard(card)].filter(Boolean).join(" · "))));
  if (step.clue) body.append(h("div", {className:"cleanup-clue"},
    h("span", {}, "Compare with the checklist"),
    h("strong", {}, identitySet(step.clue) + " · " + nice(step.clue.player))));
  body.append(h("div", {className:"repair-pair"}, repairFace(scan,"front",{readOnly:true}), repairFace(scan,"back",{readOnly:true})),
    h("p", {className:"cleanup-reason"}, step.reason));
  if (!pass.active) return;
  const id = step.card_id;
  if (step.kind === "rescan") {
    const current = state.rescan_session?.current;
    if (current && current.card_id !== id)
      body.append(centerText("Finish or end the current rescan for " + current.card_id + " before starting this one."));
    actions.append(centerButton(current ? "Resume rescan" : "Start rescan", () => {
      if (current) return openCenter("session");
      openCenter("pull");
      return changeSession("start", [id], pass.version);
    }, "primary"));
  } else {
    if (step.kind === "pair") {
      body.append(centerText("Compare both sides with the physical card."));
      actions.append(centerButton("Compare and repair", () => openRepairs(id, "pair"), "primary"));
    }
    if (identityQueue().items.some(item => item.card_id === id))
      actions.append(centerButton(step.kind === "pair" ? "Verify identity" : "Check details",
        () => openIdentities("active", id), step.kind === "pair" ? "" : "primary"));
  }
  actions.append(centerButton("Skip for now", () => changeCleanup(pass, "skip")));
}

function refreshCleanup() {
  const pass = state.home?.cleanup;
  $("tool-cleanup").hidden = !pass;
  if (!cleanupDialog.open || cleanupState.busy) return;
  if (!pass) return cleanupDialog.close();
  // (what the set lists say of a card comes in after the card does, which is no new version of the pass)
  const key = JSON.stringify([pass.version, pass.current, state.rescan_session?.version, disconnected()]);
  if (cleanupState.displayed === key) return;
  cleanupState.displayed = key;
  const body = $("cleanup-body"), actions = $("cleanup-actions");
  const reviewed = pass.total - pass.remaining - pass.skipped;
  $("cleanup-close").textContent = pass.active && pass.remaining ? "Pause" : "Close";
  body.replaceChildren();
  body.scrollTop = 0;
  actions.replaceChildren();
  if (pass.active) {
    body.append(h("div", {className:"cleanup-progress", role:"status"},
      h("strong", {}, pass.remaining + " left of " + pass.total),
      pass.skipped && pass.remaining
        ? centerButton("Revisit " + pass.skipped + " skipped", () => changeCleanup(pass, "revisit"))
        : h("span", {}, pass.skipped + " skipped"),
      h("progress", {value:pass.total - pass.remaining, max:pass.total || 1, ariaLabel:"Cards reached in this pass"})));
  } else if (pass.total) {
    body.append(h("h3", {}, cardsOf(pass.total) + " to check"), centerText(cleanupCounts(pass)),
      centerText("One card at a time. Your library saves your place across devices. Nothing changes until you decide."));
  }
  if (pass.current) cleanupCard(pass, body, actions);
  else {
    body.append(h("div", {className:"collection-empty"}, collectionIcon("check"),
      h("h3", {}, pass.skipped ? "End of this pass" : "You’re caught up"),
      centerText(pass.active ? cardsOf(reviewed) + " off the list. " +
        (pass.skipped ? cardsOf(pass.skipped) + " skipped. Those checks are still open." : "No skipped cards.") :
        "No flagged pairs, uncertain identities or urgent rescans right now."),
      !!pass.added && centerText(cardsOf(pass.added) + " to check in your next pass.")));
  }
  if (pass.active && !pass.remaining) {
    if (pass.skipped) actions.append(centerButton("Revisit skipped", () => changeCleanup(pass, "revisit"), "primary"));
    actions.append(centerButton("Finish cleanup", () => changeCleanup(pass, "finish"), pass.skipped ? "" : "primary"));
  } else if (!pass.active && pass.total) {
    actions.append(centerButton("Start cleanup", () => changeCleanup(pass, "start"), "primary"));
  }
  actions.hidden = !pass.total;
  if (disconnected()) {
    actions.replaceChildren(centerText("Reconnect to continue cleanup."), centerButton("Retry", () => tick(true)));
  }
}

$("tool-cleanup").onclick = openCleanup;
$("cleanup-close").onclick = () => cleanupDialog.close();
cleanupDialog.oncancel = event => { if (cleanupState.busy) event.preventDefault(); };
