// Shared by Home, the import receipt, and the box walk. Only the server decides which checks remain.
const cardsFor = ids => {
  const cards = centerCards();
  return ids.map(id => cards.get(id)).filter(Boolean);
};
const loadName = load => [load.batch || "Import", load.scanned_at && centerTime(load.scanned_at)].filter(Boolean).join(" · ");
const itemsInLoad = load => {
  const ids = load && new Set(load.card_ids);
  return (state.home?.inbox?.items || []).filter(item => !ids || ids.has(item.card_id));
};
const receiptLine = load => {
  const left = itemsInLoad(load).length;
  return [cardsOf(load.added) + " added", load.linked && load.linked + " linked", load.removed && load.removed + " removed",
    left ? left + " to review" : "Reviewed"].filter(Boolean).join(" · ");
};
const reviewNames = {pair:"Check scan pair", match:"Match rescan", quality:"Check scan quality", identity:"Check identity",
  duplicate:"Compare copies", rescan:"Rescan this copy", suggested:"Confirm suggestion", waiting:"Identify card",
  missing:"Add missing side", later:"Saved for later"};
const reviewName = kind => reviewNames[kind] || "Review card";
const groupNames = {pair:"Scan conflicts", match:"Rescan matches", quality:"Scan quality", identity:"Uncertain identities",
  duplicate:"Possible duplicates", rescan:"Urgent rescans", suggested:"Suggested identities", waiting:"Unread cards",
  missing:"Missing sides", later:"Saved for later"};

function showCardGroup(ids, label, sort = "scan") {
  if (inboxDialog.open) inboxDialog.close();
  if (storageDialog.open) storageDialog.close();
  if (selected) closeDetail();
  showCards("", "", "", sort, {ids:new Set(ids), label, added:true});
}

function scanPair(card, compact = false) {
  const options = {readOnly:true, compact};
  return h("div", {className:"repair-pair find-pair"}, repairFace(card,"front",options), repairFace(card,"back",options));
}

// Mutation acknowledgements and a following read have different failure modes.
// Preserve the receipt if the server saved the change but the connection dropped on refresh.
function flowNote(flow, text, id) {
  const key = flow.name + "-note";
  collectionNote(key, text);
  if (id) $(key).append(centerButton("Undo", () => saveFlow(flow,
    () => api("/api/activity/undo",{id}), () => "Undone. The previous details are restored.")));
}

async function saveFlow(flow, write, success) {
  if (flow.busy || secondClick) return;
  if (disconnected()) return flowNote(flow,"Reconnect to save changes.");
  flow.busy = true;
  const dialog = $(flow.name + "-dialog");
  const controls = [...dialog.querySelectorAll("button, input, select")].filter(c => !c.disabled);
  controls.forEach(c => { c.disabled = true; });
  flowNote(flow, "Saving…");
  let saved = false, result, message;
  try {
    result = await write();
    refreshPending = saved = true;
    try {
      await refresh();
    } finally {
      // Leave the form after a confirmed write, even if the following read failed.
      if (dialog.open) message = success(result);
    }
    if (dialog.open && message) flowNote(flow, message, result.activity_id);
  } catch (error) {
    refreshPending = true;
    if (saved) {
      pollErrors = Math.max(pollErrors,3);
      renderConnection();
      flow.receipt = {message:message || "Saved.",id:result.activity_id};
    }
    if (!dialog.open) return;
    flowNote(flow, saved ? "Saved. Reload to see the updated library." : error.message);
    $(flow.name + "-note").append(centerButton("Reload", async () => {
      try {
        await refresh();
        if (!saved && flow.page === "move") return reloadMove();
        if (!saved) flowNote(flow,"");
      } catch (e) { flowNote(flow,e.message); }
    }));
  } finally {
    controls.forEach(c => { c.disabled = false; });
    flow.busy = false;
    if (saved || flow.page !== "move") flow.displayed = "";
    flow.refresh();
  }
}

function recoveredReceipt(flow) {
  if (!flow.receipt || disconnected()) return;
  const {message,id} = flow.receipt;
  flow.receipt = null;
  flowNote(flow,message,id);
}

const inboxDialog = $("inbox-dialog");
const reviewFlow = {name:"inbox", page:"groups", scope:"", filter:"", busy:false, displayed:"", serial:0,
  refresh:refreshInbox};

function openInbox(page = "groups", scope = "", filter = "", preferred = "") {
  if (!state.home?.inbox || reviewFlow.busy) return;
  Object.assign(reviewFlow, {page, scope, filter, preferred, displayed:"", receipt:null});
  flowNote(reviewFlow,"");
  if (!inboxDialog.open) inboxDialog.showModal();
  refreshInbox();
}

function pauseInbox() {
  const inbox = state.home?.inbox;
  if (reviewFlow.busy) return;
  const {scope,filter,focus,preferred} = reviewFlow;
  const card = scope || filter || preferred ? focus : "";
  if (reviewFlow.page !== "review" || !focus || !inbox || disconnected() ||
      (scope === inbox.resume && filter === (inbox.resume_group || "") && card === (inbox.resume_card || "")))
    return inboxDialog.close();
  return saveFlow(reviewFlow, () => api("/api/inbox", {action:"pause", library_key:state.home.source.key,
    load_id:scope, group:filter, card_id:card, version:inbox.resume_version}), () => { inboxDialog.close(); toast("Review paused."); });
}

function refreshInbox() {
  const inbox = state.home?.inbox;
  $("tool-quick").hidden = !state.home?.quick_review;
  $("tool-grading").hidden = !state.home?.grading_center;
  $("tool-inbox").hidden = $("tool-loads").hidden = !inbox;
  if (!inboxDialog.open || reviewFlow.busy) return;
  recoveredReceipt(reviewFlow);
  if (!inbox) return inboxDialog.close();
  const {scope, page, filter} = reviewFlow;
  const load = scope && state.home.loads.find(item => item.id === scope);
  const body = $("inbox-body"), actions = $("inbox-actions");
  const items = itemsInLoad(load);
  const list = items.filter(i => filter === "later" ? i.later : !i.later && (!filter || i.kind === filter));
  const current = list.find(i => i.card_id === reviewFlow.preferred) || list[0];
  if (current && reviewFlow.preferred !== current.card_id) reviewFlow.preferred = "";
  reviewFlow.focus = current?.card_id || "";
  const first = current && centerCards().get(current.card_id);
  const key = JSON.stringify([scope,page,filter,disconnected(),state.rescan_session?.version,
    page === "review" && current ? [current.version, list.length, first?.image_revision,
      current.target_id && centerCards().get(current.target_id)?.edit_version] : state.jobs?.revision,
    load, state.queue?.state]);
  if (reviewFlow.displayed === key) return;
  reviewFlow.displayed = key;
  const serial = ++reviewFlow.serial;
  body.replaceChildren();
  actions.replaceChildren();
  body.scrollTop = 0;
  $("inbox-title").textContent = {history:"Import history",receipt:"Import summary",groups:"Review inbox",
    review:filter ? groupNames[filter] : load ? "Review import" : "Review inbox"}[page];
  $("inbox-close").textContent = page === "review" && current && !disconnected() ? "Pause" : "Done";
  if (scope && !load) {
    body.append(centerText("This import is no longer available."), centerButton("Import history", () => openInbox("history")));
  } else if (page === "history") {
    const cards = centerCards();
    for (const entry of state.home.loads) {
      const first = cards.get(entry.card_ids[0]);
      body.append(h("button", {type:"button",className:"change-row import-row", onclick:() => openInbox("receipt",entry.id)},
        first?.front_file ? h("img", {alt:"",loading:"lazy",src:imageUrl(first,"front",140)}) : collectionIcon("history"),
        h("span", {className:"change-copy"}, h("strong", {}, loadName(entry)), h("small", {}, receiptLine(entry))),
        collectionIcon("next")));
    }
    if (!state.home.loads.length) body.append(centerText("New scans and photos will appear here."));
  } else if (page === "groups") {
    reviewGroups(body,actions,load,items);
  } else if (page === "receipt" || !current || !first) {
    if (filter && !current && items.length) {
      body.append(h("h3", {}, "This group is clear"), centerText(items.length + " still to review."));
      actions.append(centerButton("See list", () => openInbox("groups",scope)),
        centerButton("Continue reviewing", () => openInbox("review",scope,items.every(i => i.later) ? "later" : ""), "primary"));
    } else drawReceipt(body,actions,load,items);
  } else {
    body.append(h("div", {className:"flow-bar"},
      centerButton(load ? "Import summary" : "See list", () => openInbox(load ? "receipt" : "groups",scope)),
      h("span", {role:"status"}, list.length + " left" + (load ? " in " + load.batch : ""))));
    reviewOne(body,actions,current,first,serial);
  }
  if (disconnected() && page === "review")
    actions.replaceChildren(centerText("Reconnect to save decisions."), centerButton("Retry", () => tick(true)));
  actions.hidden = !actions.children.length;
}

function reviewGroups(body,actions,load,items) {
  const available = items.filter(i => !i.later);
  body.append(h("h3", {}, items.length ? cardsOf(items.length) + " to review" : "You’re caught up"),
    centerText(load ? loadName(load) : "Each card appears once. Resolving a check can reveal another step for the same copy."));
  const quick = quickLink(load, items);
  if (quick) body.append(quick);
  for (const [key,title] of Object.entries(groupNames)) {
    const entries = items.filter(i => key === "later" ? i.later : !i.later && i.kind === key);
    if (entries.length) body.append(homeLink(key === "duplicate" ? "compare" : "check", title,
      cardsOf(entries.length), () => openInbox("review",load?.id,key)));
  }
  actions.append(centerButton(load ? "Import summary" : "Import history", () => openInbox(load ? "receipt" : "history",load?.id)));
  if (available.length) actions.append(centerButton("Continue reviewing", () => openInbox("review",load?.id), "primary"));
}

function drawReceipt(body,actions,load,items) {
  const later = items.filter(i => i.later).length, left = items.length - later;
  const heading = left ? cardsOf(left) + " to review" : later ? cardsOf(later) + " saved for later" :
    load ? "Review complete" : "You’re caught up";
  body.append(h("div", {className:"receipt-title"}, collectionIcon("check"), h("h3", {}, heading)));
  if (!load) {
    body.append(centerText(later ? "Your other checks are complete. Return to the saved cards whenever you’re ready." :
      "There are no scan, identity or copy checks left."), centerButton("Import history", () => openInbox("history")));
  } else {
    $("inbox-title").textContent = "Import summary";
    body.append(centerText(loadName(load)), h("div", {className:"recent-photos"},
      recentPhotos(cardsFor(load.card_ids),load.card_ids)),
      h("div", {className:"receipt-facts"}, [
        [String(load.added), "Cards added"], [load.priced ? money(load.value) : "—", "Value added"],
        [String(load.aside), "To set aside"], [String(items.length), "Open checks"]
      ].map(([value,label]) => h("div", {}, h("strong", {}, value), h("small", {}, label)))),
      centerText([cardsOf(load.captured) + " captured", load.linked && load.linked + (load.linked === 1 ? " linked rescan" : " linked rescans"),
        load.matches && load.matches + (load.matches === 1 ? " unmatched scan" : " unmatched scans"), load.removed && load.removed + " removed",
        load.priced + " priced", later && later + " saved for later"].filter(Boolean).join(" · ")));
    if (load.added) {
      const status = state.queue?.state;
      const pending = Object.values(load.waiting).some(n => n);
      const label = !pending ? "Processing complete" : status === "paused" ? "Automatic processing paused" :
        status === "waiting" ? "Waiting for a model" : "Processing this import";
      body.append(h("div", {className:"receipt-progress"}, h("strong", {}, label),
        [["Measured",load.measured],["Identified",load.identified],["Priced",load.priced],["AI graded",load.graded]].map(([name,n]) =>
          h("div", {className:"stage-count"}, name, h("progress", {max:load.added,value:n,ariaLabel:name}),
            h("span", {}, n + " / " + load.added))),
        pending && centerText("Still waiting · " + [load.waiting.measure && load.waiting.measure + " to measure",
          load.waiting.read && load.waiting.read + " to read", load.waiting.grade && load.waiting.grade + " to grade"].filter(Boolean).join(" · "))));
    }
    const quick = quickLink(load, items);
    if (quick) body.append(quick);
    const ids = cardsFor(load.card_ids).filter(c => !isRescan(c)).map(c => c.card_id);
    body.append(h("div", {className:"continue-links"}, centerButton("All imports", () => openInbox("history")),
      !!ids.length && centerButton("View cards", () => showCardGroup(ids,loadName(load))),
      !!load.aside && centerButton("Set aside", () => openStorage("pulls", {scope:load.id,kind:"aside"})),
      !!load.removed && centerButton("Recover cards", () => openActivity("","",true))));
  }
  if (items.length) actions.append(centerButton("See list", () => openInbox("groups",load?.id)),
    centerButton(left ? "Continue reviewing" : "Review saved cards",
      () => openInbox("review",load?.id,left ? "" : "later"),"primary"));
  else if (load?.added) actions.append(centerButton("Review another import", () => openInbox("history")));
}

function reviewOne(body,actions,item,card,serial) {
  const cid = item.card_id;
  const kind = item.kind;
  if (kind !== "duplicate") body.append(h("div", {className:"issue-heading"}, h("div", {},
    h("h3", {}, reviewName(kind)), centerText(card.card_code ? centerCardLabel(card) : cid)),
    card.location && !isRescan(card) && centerButton(card.location.title, () => openStorage("card",{cid}))));
  const defer = centerButton(item.later ? "Return to inbox" : "Review later", () =>
    saveFlow(reviewFlow, () => api("/api/inbox", {library_key:state.home.source.key, action:item.later ? "resume" : "later",
      card_id:cid, version:item.version}), () => item.later ? "Returned to the inbox." : "Saved for later."));
  if (kind === "duplicate") {
    compareDuplicate(body,actions,card,centerCards().get(item.target_id));
  } else {
    const evidence = h("div", {className:"issue-faces"}, scanPair(card));
    const reason = h("p", {className:"cleanup-reason"},item.reason);
    body.append(evidence,reason);
    if (["pair","identity","suggested","waiting"].includes(kind)) {
      const pending = identityQueue().items.find(i => i.card_id === cid);
      const full = centerButton(kind === "pair" ? "Verify identity" : "Check details", () => openIdentities("active",cid),
        kind === "pair" ? "" : "primary");
      if (kind === "pair") {
        actions.append(centerButton("Compare and repair", () => openRepairs(cid,"pair"),"primary"));
        body.append(centerText("Check that both sides belong to this physical card before confirming."));
      }
      if (pending) {
        actions.append(full);
        if (!disconnected()) reviewEvidence({serial, card, pending, evidence, reason, full, kind});
      }
    } else if (kind === "match") {
      const match = centerMatches().find(m => m.card_id === cid);
      if (match) reason.textContent = match.reason;
      actions.append(centerButton("Compare scans", () => showPair(card), "primary"));
    } else if (kind === "rescan") {
      const current = state.rescan_session?.current;
      if (current && current.card_id !== cid) body.append(centerText("Finish the rescan for " + current.card_id + " first."));
      actions.append(centerButton(current ? "Resume rescan" : "Start rescan", () => {
        if (current) return openCenter("session");
        openCenter("pull");
        return changeSession("start",[cid]);
      },"primary"));
    } else actions.append(centerButton("Check scans", () => openRepairs(cid,kind),"primary"));
  }
  actions.append(defer);
}

async function reviewEvidence({serial,card,pending,evidence,reason,full,kind}) {
  const cid = card.card_id;
  try {
    const data = await api("/api/identities?card_id=" + encodeURIComponent(cid));
    if (reviewFlow.serial !== serial || !inboxDialog.open || reviewFlow.busy) return;
    if (data.version !== pending.version || data.card_id !== cid) {
      refreshPending = true;
      reason.textContent = "This card changed. Refreshing the evidence…";
      return;
    }
    const clue = data.quick || data.clue;
    const pair = scanPair({...card,front_rotation:data.front_rotation,back_rotation:data.back_rotation});
    evidence.replaceChildren(...(clue ? [h("div", {className:"cleanup-clue"},
      h("span", {}, data.quick ? "Checklist match" : "Compare with the checklist"),
      h("strong", {}, nice(clue.player) + " · " + identitySet(clue)))] : []),pair);
    if (data.warning) reason.textContent = data.warning;
    if (kind !== "suggested" || !data.quick || data.check_pair || data.warning) return;
    reason.textContent = "The printed name and number match the local checklist.";
    full.className = "small";
    const confirm = centerButton("Confirm " + nice(data.quick.player), () =>
      saveFlow(reviewFlow, () => api("/api/identities/decide", {card_id:cid,version:data.version,action:"confirm",fields:data.quick}),
        result => {
          clearIdentityDraft(cid);
          return nice(data.quick.player) + " confirmed" + (result.price ? " · " + money(result.price) : " · No local price");
        }),"primary");
    const images = [...evidence.querySelectorAll("img")];
    if (images.length !== 2) return;
    const availability = () => {
      if (serial !== reviewFlow.serial || reviewFlow.busy) return;
      confirm.disabled = !images.every(image => image.complete && image.naturalWidth > 0);
      if (images.some(image => image.complete && !image.naturalWidth))
        reason.textContent = "A scan couldn’t load. Open the details to check this card before confirming.";
    };
    for (const image of images) { image.onload = image.onerror = availability; }
    availability();
    full.before(confirm);
  } catch (error) {
    if (reviewFlow.serial === serial && inboxDialog.open) reason.textContent = error.message;
  }
}

function compareDuplicate(body,actions,card,other,flow = reviewFlow) {
  if (!other) return body.append(centerText("The earlier copy is no longer available. Reload to check this card."));
  const sideBySide = h("div", {className:"copy-pair"});
  const turns = {front:[0,0],back:[0,0]};
  function draw(side) {
    sideBySide.replaceChildren(...[other,card].map((c,n) => {
      const source = {...c,[side + "_rotation"]:turns[side][n]};
      const turn = centerButton("Rotate view", () => {
        turns[side][n] = (turns[side][n] + 90) % 360;
        draw(side);
      });
      turn.setAttribute("aria-label","Rotate view of " + c.card_id);
      return h("div", {}, h("strong", {}, n ? "New scan" : "Earlier card"),repairFace(source,side,{readOnly:true}),
        h("b", {}, c.card_id), centerText(cardLocation(c)),centerText(pairSummary(c,side,false)),
        c[side + "_file"] && turn);
    }));
  }
  draw("front");
  const sides = h("div", {className:"change-tabs"});
  for (const side of ["front","back"]) {
    const button = centerButton(nice(side), () => {
      draw(side);
      for (const b of sides.children) b.setAttribute("aria-pressed",String(b === button));
    });
    button.setAttribute("aria-pressed",String(side === "front"));
    sides.append(button);
  }
  const hint = centerText("Choose Separate copy to count both. Choose Same card to combine the scans.");
  body.append(h("div", {className:"issue-heading"},h("div", {}, h("h3", {}, "Compare copies"),centerText(cardTitle(card))),sides),sideBySide,hint);
  const selected = freezeCards([card.card_id]), comparison = freezeCards([other.card_id])._versions;
  const save = choice => saveFlow(flow,
    () => confirmCards("/api/duplicates/confirm",selected,[card.card_id],{duplicate:choice,comparison}),
    result => result.to_confirm ? "Choose the matching original to finish." :
      choice === "copy" ? "Kept as a separate copy." : "Linked to " + other.card_id + ". Check measurement history for proposed changes.");
  if (!other.card_code || other.card_code !== card.card_code) {
    hint.textContent = "Check the earlier card’s identity before linking these scans. You can also keep a separate copy.";
    actions.append(centerButton("Separate copy", () => save("copy")));
    if (identityQueue().items.some(i => i.card_id === other.card_id)) {
      actions.append(centerButton("Verify earlier card", () => openIdentities("active",other.card_id),"primary"));
    }
    return;
  }
  const rescan = centerButton("Same card", () => {
    hint.textContent = "Link " + card.card_id + " to " + other.card_id + " as a rescan? Only the original will count toward value.";
    rescan.textContent = "Confirm rescan";
    rescan.onclick = () => save("rescan");
    rescan.classList.add("primary");
  });
  actions.append(centerButton("Separate copy", () => save("copy")),rescan);
}

$("tool-inbox").onclick = () => openInbox();
$("tool-loads").onclick = () => openInbox("history");
$("inbox-close").onclick = pauseInbox;
inboxDialog.oncancel = event => {
  event.preventDefault();
  pauseInbox();
};
inboxDialog.onclose = () => { if (!inboxDialog.open) ++reviewFlow.serial; };
