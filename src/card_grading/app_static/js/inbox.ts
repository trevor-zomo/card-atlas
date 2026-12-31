interface FlowState {
  name: "inbox" | "storage"; page: string; displayed: string; serial: number; busy: boolean;
  receipt?: {id?: string; message: string} | null;
  refresh(): void;
}
interface InboxFlow extends FlowState {
  name: "inbox"; scope: string; filter: string; preferred?: string; focus?: string;
}
interface StorageFlow extends FlowState {
  name: "storage"; options: StorageOptions; stack: [string, StorageOptions, number][];
}
interface ReviewReply {
  activity_id?: string; changed?: number; price?: string | number; to_confirm?: number;
}
interface ReviewSource extends SharedScan {
  version: string; quick?: Printing; clue?: Printing; check_pair?: boolean; warning?: string;
  front_rotation?: number; back_rotation?: number;
}
interface ReviewEvidence {
  card: CardView; pending: IdentityItem; kind: string; shared: boolean; serial: number;
  evidence: HTMLElement; reason: HTMLElement; full: HTMLButtonElement; note: HTMLElement;
}
interface LoadGroup {
  cards: CardView[]; title: string; count?: number | "—"; note?: string; side?: ScanFace;
}
type LoadGroups = Record<string, LoadGroup> & Record<"captured" | "added" | "identified" |
  "priced" | "held" | "rescan" | "protected" | "artifacts", LoadGroup>;

// Shared by Home, the import receipt, and the box walk. Only the server decides which checks remain.
const cardsFor = (ids: string[]) => {
  const cards = centerCards();
  return ids.map(id => cards.get(id)).filter(card => card !== undefined);
};
const loadName = (load: IntakeLoad) => [load.batch || "Import", load.scanned_at && centerTime(load.scanned_at),
  load.first_card_id || load.card_ids[0]].filter(Boolean).join(" · ");
const itemsInLoad = (load?: IntakeLoad | null) => {
  const ids = load && new Set(load.card_ids);
  return (state.home?.inbox?.items || []).filter(item => !ids || ids.has(item.card_id));
};
const receiptLine = (load: IntakeLoad) => {
  const left = itemsInLoad(load).length;
  return [cardsOf(load.added) + " added", load.linked && load.linked + " linked", load.removed && load.removed + " removed",
    load.matches && load.matches + " to match", load.identified + " identified", load.priced + " priced", left && left + " to review",
    load.coverage?.incomplete.length && load.coverage.incomplete.length + " with incomplete coverage",
    load.coverage?.inspect.length && load.coverage.inspect.length + " to inspect",
    load.coverage?.rescan.length && load.coverage.rescan.length + " with rescan advice"].filter(Boolean).join(" · ");
};
const reviewNames: Record<string, string> = {pair:"Check scan pair", match:"Match rescan", quality:"Check scan quality", identity:"Check identity",
  duplicate:"Compare copies", rescan:"Rescan this copy", suggested:"Confirm suggestion", waiting:"Identify card",
  missing:"Add missing side", later:"Saved for later"};
const reviewName = (kind: string) => reviewNames[kind] || "Review card";
const groupNames: Record<string, string> = {pair:"Scan conflicts", match:"Rescan matches", quality:"Scan quality", identity:"Uncertain identities",
  duplicate:"Possible duplicates", rescan:"Urgent rescans", suggested:"Suggested identities", waiting:"Unread cards",
  missing:"Missing sides", later:"Saved for later"};

function showCardGroup(ids: string[], label: string, sort = "scan") {
  if (inboxDialog.open) inboxDialog.close();
  if (storageDialog.open) storageDialog.close();
  if (selected) closeDetail();
  showCards("", "", "", sort, {ids:new Set(ids), label, added:true});
}

function scanPair(card: RepairScan, compact = false) {
  const options = {readOnly:true, compact};
  return h("div", {className:"repair-pair find-pair"}, repairFace(card,"front",options), repairFace(card,"back",options));
}

// Mutation acknowledgements and a following read have different failure modes.
// Preserve the receipt if the server saved the change but the connection dropped on refresh.
function flowNote(flow: FlowState, text: string, id?: string) {
  const key = flow.name + "-note";
  collectionNote(key, text);
  if (id) $(key).append(centerButton("Undo", () => saveFlow<ReviewReply>(flow,
    () => api("/api/activity/undo",{id}), () => "Undone. The previous details are restored.")));
}

async function saveFlow<T extends ReviewReply>(
  flow: FlowState, write: () => Promise<T>, success: (reply: T) => string | void
): Promise<void> {
  if (flow.busy || secondClick) return;
  if (disconnected()) return flowNote(flow,"Reconnect to save changes.");
  flow.busy = true;
  const dialog = (flow === storageFlow ? storageDialog : inboxDialog);
  const controls = [...dialog.querySelectorAll<HTMLButtonElement | HTMLInputElement | HTMLSelectElement>("button, input, select")].filter(c => !c.disabled);
  controls.forEach(c => { c.disabled = true; });
  flowNote(flow, "Saving…");
  let saved = false, result: T | undefined, message: string | void = undefined;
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
      flow.receipt = {message:message || "Saved.",id:result?.activity_id};
    }
    if (!dialog.open) return;
    flowNote(flow, saved ? "Saved. Reload to see the updated library." : errorMessage(error));
    $(flow.name + "-note").append(centerButton("Reload", async () => {
      try {
        await refresh();
        if (!saved && flow.page === "move") return reloadMove();
        if (!saved) flowNote(flow,"");
      } catch (e) { flowNote(flow,errorMessage(e)); }
    }));
  } finally {
    controls.forEach(c => { c.disabled = false; });
    flow.busy = false;
    if (saved || flow.page !== "move") flow.displayed = "";
    flow.refresh();
  }
}

function recoveredReceipt(flow: FlowState) {
  if (!flow.receipt || disconnected()) return;
  const {message,id} = flow.receipt;
  flow.receipt = null;
  flowNote(flow,message,id);
}

const inboxDialog = $("inbox-dialog");
const reviewFlow: InboxFlow = {name:"inbox", page:"groups", scope:"", filter:"", busy:false, displayed:"", serial:0,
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
  return saveFlow<ReviewReply>(reviewFlow, () => api("/api/inbox", {action:"pause", library_key:state.home.source.key,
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
  const load = scope ? state.home.loads.find(item => item.id === scope) ?? null : null;
  const body = $("inbox-body"), actions = $("inbox-actions");
  const items = itemsInLoad(load);
  const list = items.filter(i => filter === "later" ? i.later : !i.later && (!filter || i.kind === filter));
  const current = list.find(i => i.card_id === reviewFlow.preferred) || list[0];
  if (current && reviewFlow.preferred !== current.card_id) reviewFlow.preferred = "";
  reviewFlow.focus = current?.card_id || "";
  const first = current && centerCards().get(current.card_id);
  const key = JSON.stringify([scope,page,filter,disconnected(),state.rescan_session?.version,
    page === "review" && current ? [current.version, list.length, first?.image_revision,
      first?.same_files_as, sharedScanEntries(current.card_id),
      current.target_id && [centerCards().get(current.target_id)?.edit_version,
        sharedScanEntries(current.target_id),
        identityQueue().items.some(i => i.card_id === current.target_id)]] : state.jobs?.revision,
    load, state.queue?.state, page === "history" && [state.failed_scans,state.jobs?.scan?.number,state.jobs?.scan?.state]]);
  if (reviewFlow.displayed === key) return;
  const keepPosition = reviewFlow.displayed && page === "evidence";
  const scroll = keepPosition ? body.scrollTop : 0;
  const focus = keepPosition && document.activeElement?.id;
  reviewFlow.displayed = key;
  const serial = ++reviewFlow.serial;
  body.replaceChildren();
  actions.replaceChildren();
  body.scrollTop = 0;
  $("inbox-title").textContent = {history:"Import history",receipt:"Import summary",evidence:"Import details",groups:"Review inbox",
    review:filter ? groupNames[filter] : load ? "Review import" : "Review inbox"}[page] || "Review inbox";
  $("inbox-close").textContent = page === "review" && current && !disconnected() ? "Pause" : "Done";
  if (scope && !load) {
    body.append(centerText("This import is no longer available."), centerButton("Import history", () => openInbox("history")));
  } else if (page === "history") {
    savedLoads(body);
    const cards = centerCards();
    for (const entry of state.home.loads) {
      const first = entry.card_ids.length ? cards.get(entry.card_ids[0]!) : undefined;
      body.append(h("button", {type:"button",className:"change-row import-row", onclick:() => openInbox("receipt",entry.id)},
        first?.front_file ? h("img", {alt:"",loading:"lazy",src:imageUrl(first,"front",140)}) : collectionIcon("history"),
        h("span", {className:"change-copy"}, h("strong", {}, loadName(entry)), h("small", {}, receiptLine(entry))),
        collectionIcon("next")));
    }
    if (!state.home.loads.length) body.append(centerText("New scans and photos will appear here."));
  } else if (page === "evidence" && load) {
    drawLoadCards(body,actions,load,items,filter);
    body.scrollTop = scroll;
    if (focus && $(focus)) $(focus).focus({preventScroll:true});
    else holdFocus(inboxDialog);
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
      h("span", {role:"status"}, [list.length + " left", load && loadName(load), place(first)].filter(Boolean).join(" · "))));
    reviewOne(body,actions,current,first,serial);
  }
  if (disconnected() && page === "review")
    actions.replaceChildren(centerText("Reconnect to save decisions."), centerButton("Retry", () => tick(true)));
  actions.hidden = !actions.children.length;
}

function reviewGroups(body: HTMLElement, actions: HTMLElement, load: IntakeLoad | null, items: InboxEntry[]) {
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

// A saved folder has pages, not a verified card count or a receipt. Box names
// and timestamps can repeat, so never attach a failed attempt to a nearby load.
function interruptedImport() {
  const job = state.jobs?.scan;
  return job && ["scan","upload","import"].includes(job.kind) && (job.state === "failed" || job.step === "stopped") ? job : null;
}

function savedLoads(body: HTMLElement) {
  const saved = state.failed_scans || [], stopped = interruptedImport();
  if (!saved.length && !stopped) return;
  const block = h("section", {className:"load-recovery"}, h("h3", {}, "Failed or interrupted imports"));
  if (stopped) block.append(centerText((stopped.step === "stopped" ? "Stopped" : "Failed") + " · " +
    (jobMessage(stopped) || stopped.name)));
  if (saved.length) {
    const total = (field: "pages" | "incomplete" | "unassigned" | "missing") => saved.reduce((sum, item) => sum + (item[field] || 0), 0);
    const counts = savedScanCounts({pages:total("pages"), incomplete:total("incomplete"),
      unassigned:total("unassigned"), missing:total("missing")});
    block.append(centerText(saved.length + (saved.length === 1 ? " saved load" : " saved loads") + " · " +
      counts + (saved.some(interruptedTransfer) ? ". Transfer interrupted. Keep the files for review. Don’t feed these cards again." :
        saved.some(savedNeedsReview) ? ". Update CardAtlas and refresh Saved scans. Don’t feed these cards again." :
        ". Retry saved pages without feeding the cards again.")),
      centerButton("Open saved scans", () => {
        inboxDialog.close();
        showTab("scan");
        const section = $("failedscans");
        section.tabIndex = -1;
        section.focus({preventScroll:true});
        section.scrollIntoView({block:"start"});
      }));
  }
  body.append(block);
}

// Keep the rows behind each count in receipt order. Only Captures includes
// linked passes and unresolved matches. Unknown coverage is never 0 of 4.
function loadGroups(load: IntakeLoad, items: InboxEntry[]) {
  const captures = cardsFor(load.card_ids), added = captures.filter(c => !isRescan(c));
  const pending = new Set((state.identity_queue?.items || []).map(i => i.card_id));
  const checks = new Map(items.map(i => [i.card_id,i]));
  const loose = added.filter(c => !c.protection);
  const reviewed = loose.filter(c => load.artifact_reviews?.[c.card_id]);
  const flagged = reviewed.filter(c => Object.values(load.artifact_reviews?.[c.card_id] || {}).some(Boolean));
  const groups: LoadGroups = {
    captured:{title:"Captures", cards:captures, count:load.captured},
    added:{title:"Cards added", cards:added},
    identified:{title:"Identified", cards:added.filter(c => !pending.has(c.card_id))},
    priced:{title:"Priced", cards:added.filter(c => worth(c) > 0)},
    held:{title:"Held for review", cards:added.filter(c => {
      const check = checks.get(c.card_id);
      return c.needs_look || c.miscut || c.grade_review?.action === "verify" || c.grade_review?.conflict ||
        !c.protection && aiGradingPaused(c) ||
        check && (check.later || !["waiting","rescan"].includes(check.kind));
    })},
    rescan:{title:"Rescan needed", cards:loose.filter(c => !c.grading_status && !c.miscut && c.grade_review?.action === "rescan")},
    protected:{title:"Protected", cards:added.filter(c => c.protection)},
    artifacts:{title:"Scan artifacts", cards:flagged.length ? flagged : loose, count:reviewed.length ? flagged.length : "—",
      note:reviewed.length ? "Findings reviewed on " + cardsOf(reviewed.length) + ". " +
        (flagged.length ? "Showing cards with marks labeled as scan artifacts." : "No artifacts marked. Select a card to check findings.") :
        "No findings reviewed. Select a card to check its scan for artifacts."}
  };
  const coverage = load.coverage;
  if (coverage) {
    // Select only surviving copies from this receipt, in feeder order.
    const selectedCards = (ids: string[]) => {
      const selected = new Set(ids);
      return added.filter(c => selected.has(c.card_id));
    };
    groups.incomplete = {title:"Incomplete coverage", cards:selectedCards(coverage.incomplete),
      note:"At least one face has 0–3 measured corners. Select a card to inspect that face."};
    groups.unknown = {title:"Unknown coverage", cards:selectedCards(coverage.unknown),
      note:"At least one face has no saved count. Check that both images are present."};
    groups.copies = {title:"Possible duplicates", cards:selectedCards(coverage.copies),
      note:"Each counts separately until linked. Resolve any scan or identity check before comparing copies."};
    groups.backing = {title:"Incomplete backing", cards:loose.filter(c => {
      const n = coverage.backing[c.card_id];
      return typeof n === "number" && Number.isInteger(n) && n >= 0 && n < 8;
    }),
      note:"Fewer than eight corners have 0.5 mm of confirmed backing and a clear crop. Check the original pages."};
    groups.unverified = {title:"Backing unknown", cards:selectedCards(coverage.unverified),
      note:"Check both originals and the saved scan record before relying on these measurements."};
    groups.inspect = {title:"Check originals", cards:selectedCards(coverage.inspect),
      note:"Inspect the original pages before deciding whether another capture would help."};
  }
  for (const side of SCAN_FACES) {
    const measured = (c: CardView) => savedTips(c,side);
    for (const [name,label,test] of [
      ["all","All four corners", (n: number | null) => n === 4],
      ["missing","Missing corners", (n: number | null) => n !== null && n < 4],
      ["unknown","Unknown coverage", (n: number | null) => n === null]
    ] as const) groups[side + "-" + name] = {title:nice(side) + " · " + label, side, cards:loose.filter(c => test(measured(c)))};
  }
  return groups;
}

function drawLoadSummary(body: HTMLElement, load: IntakeLoad, items: InboxEntry[], later: number) {
  const groups = loadGroups(load,items);
  function metric(key: string, compact = false) {
    const {title,cards,count = cards.length} = groups[key]!;
    const button = h("button", {type:"button", disabled:!cards.length,
      ariaLabel:title + ", " + (count === "—" ? "no findings reviewed" : count),
      onclick:() => openInbox("evidence",load.id,key)}, h("strong", {}, String(count)),
      !compact && h("span", {}, title));
    button.dataset.metric = key;
    button.id = "load-metric-" + key;
    return button;
  }
  body.append(h("div", {className:"flow-bar"},h("h3", {}, loadName(load)),centerButton("All imports", () => openInbox("history"))),
    centerText([load.priced ? money(load.value) + " value added" : "No prices yet",
      load.linked && load.linked + (load.linked === 1 ? " linked rescan" : " linked rescans"),
      load.matches && load.matches + " to match", load.removed && load.removed + " removed",
      items.length + " open checks", later && later + " saved for later"].filter(Boolean).join(" · ")),
    h("div", {className:"load-metrics"}, ["captured","added","identified","priced","held","rescan","protected","artifacts"]
      .map(key => metric(key))));
  if (load.coverage && load.added) {
    const keys = ["incomplete","copies"];
    if (Object.keys(load.coverage.backing).length) keys.push("backing","inspect");
    else if (groups.inspect?.cards.length) keys.push("inspect");
    if (groups.unknown?.cards.length) keys.push("unknown");
    if (groups.unverified?.cards.length) keys.push("unverified");
    body.append(h("div", {className:"load-metrics"}, keys.map(key => metric(key))),
      centerText("Captures include every pass. The other groups count added cards once each and can overlap. " +
        "Possible duplicates count separately until linked."));
  }
  if (load.added > groups.protected.cards.length) {
    body.append(h("table", {className:"load-corners",ariaLabel:"Cards by measured corners on each face"},
      h("thead", {}, h("tr", {}, ["Corners","All 4","Missing","Unknown"].map(label => h("th", {scope:"col"}, label)))),
      h("tbody", {}, ["front","back"].map(side => h("tr", {}, h("th", {scope:"row"}, nice(side)),
        ["all","missing","unknown"].map(name => h("td", {}, metric(side + "-" + name,true))))))),
      centerText("Missing means 0–3 measured. Unknown means no count." +
        (groups.protected.cards.length ? " Protected cards are excluded." : "")));
  }
  const {measure,read,price,grade} = load.waiting;
  const waiting = [measure && measure + " to measure", read && read + " to read",
    price && price + " to price", grade && grade + " for AI estimates"].filter(Boolean);
  if (waiting.length || load.graded) {
    const status = {paused:"Processing paused",waiting:"Waiting for a model"}[state.queue?.state] || "In queue";
    body.append(centerText([load.graded && load.graded + " with AI estimates",waiting.length && status,...waiting].filter(Boolean).join(" · ")));
  }
}

function drawLoadCards(body: HTMLElement, actions: HTMLElement, load: IntakeLoad, items: InboxEntry[], filter: string) {
  const group = loadGroups(load,items)[filter];
  const back = centerButton("Import summary", () => {
    openInbox("receipt",load.id);
    $("load-metric-" + filter)?.focus();
  });
  actions.append(back);
  if (!group) return;
  const {cards,side,title,note} = group, ids = cards.map(c => c.card_id);
  const checks = new Map(items.map(i => [i.card_id,i]));
  $("inbox-title").textContent = title;
  body.append(h("h3", {}, loadName(load)), centerText([
    filter === "captured" ? cards.length + " saved · " + load.removed + " removed" : cardsOf(cards.length),
    note || (filter === "protected" ? "Use photos or existing files. Keep sleeves and holders out of the feeder." :
      "Select a face to inspect its corners. For Edge recovery, open Front and choose Inspect defects when available.")
  ].join(" · ")));
  if (filter === "captured" && load.removed) actions.append(centerButton("Recover cards", () => openActivity("","",true)));
  function inspect(card: CardView, face: ScanFace, mode: string) {
    const scroll = body.scrollTop, focus = document.activeElement?.id;
    inboxDialog.close();
    centerState.returnTo = () => {
      openInbox("evidence",load.id,filter);
      body.scrollTop = scroll;
      if (focus) $(focus)?.focus({preventScroll:true});
      // Finding decisions are stored separately from the catalogue revision.
      if (!disconnected()) refresh().catch(() => flowNote(reviewFlow,"Reload to update the saved findings."));
    };
    openDetail(card.card_id,ids,face);
    if (mode === "prices") selectReviewPanel("prices");
    else if (mode && !card.protection && card[face === "front" ? "front_file" : "back_file"]) {
      selectReviewPanel("inspect");
      inspectArea(mode,"all",face);
    }
  }
  const list = h("div", {className:"load-cards"});
  for (const card of cards) {
    const cid = card.card_id, check = checks.get(cid), review = card.grade_review;
    const flags = load.artifact_reviews?.[cid] || {};
    const corners = filter === "incomplete" || filter === "unknown";
    const affected = corners && SCAN_FACES.find(name => {
      const n = savedTips(card,name);
      return filter === "unknown" ? n === null : n !== null && n < 4;
    });
    const face = side || affected || (filter === "artifacts" && flags.back && !flags.front ? "back" : card.front_file ? "front" : "back");
    const missing = !card[face === "front" ? "front_file" : "back_file"];
    const repair = () => openRepairs(cid);
    const open = () => (side || affected) && missing ? repair() : inspect(card,face,
      side || affected ? "boundary" : filter === "artifacts" ? "findings" : filter === "priced" ? "prices" : "");
    const label = cardTitle(card);
    const reason = card.duplicate === "rescan" ? "Linked to " + card.same_as : awaitingMatch(card) ? "Awaiting match" :
      filter === "copies" ? "Compare with " + card.same_as :
      ["backing","unverified","inspect","rescan"].includes(filter) && review?.advice ? captureAdvice(review.advice) :
      filter === "priced" ? money(worth(card)) :
      check ? reviewName(check.kind) : card.protection ? "Protected" : card.miscut ? "Check the cut" :
      review?.conflict ? "Conflicting estimates" : aiGradingPaused(card) ? "Review scans" : card.needs_look ? "Check the scan" : card.card_code;
    const supported = load.coverage?.backing[cid];
    const row = h("div", {className:"load-card"},
      h("button", {type:"button",className:"load-card-title",id:"load-card-" + cid,onclick:open},
        h("span", {ariaLabel:card.load_place ? "Position " + card.load_place : unverifiedStack},
          String(card.load_place || "?")),
        !missing && h("img", {src:imageUrl(card,face,96),alt:"",loading:"lazy"}),
        h("span", {className:"change-copy"}, h("strong", {}, label),
          h("small", {}, [copyName(card), label !== cid && cid,
            Number.isInteger(supported) && supported + "/8 supported", reason].filter(Boolean).join(" · ")))));
    const links = h("div", {className:"load-faces"});
    for (const name of SCAN_FACES) {
      const available = !!card[name === "front" ? "front_file" : "back_file"], tips = savedTips(card,name);
      const text = nice(name) + (available ? card.protection ? " image" : tips === null ? " unknown" : " " + tips + "/4" : " missing");
      const button = centerButton(text, available ? () => inspect(card,name,card.protection ? "" : "boundary") : repair);
      button.id = "load-" + name + "-" + cid;
      button.disabled = !available && isRescan(card);
      button.setAttribute("aria-label", (available ? "Inspect " : "Repair ") + label + " · " + text);
      links.append(button);
    }
    for (const name of SCAN_FACES) {
      if (!flags[name]) continue;
      const button = centerButton(nice(name) + " artifact", () => inspect(card,name,"findings"));
      button.id = "load-flag-" + name + "-" + cid;
      button.setAttribute("aria-label","Inspect " + label + " · " + name + " artifact");
      links.append(button);
    }
    if (check) links.append(centerButton(reviewName(check.kind), () =>
      openInbox("review",load.id,check.later ? "later" : check.kind,cid)));
    row.append(links);
    list.append(row);
  }
  body.append(list);
}

function drawReceipt(body: HTMLElement, actions: HTMLElement, load: IntakeLoad | null, items: InboxEntry[]) {
  const later = items.filter(i => i.later).length, left = items.length - later;
  if (!load) {
    body.append(h("div", {className:"receipt-title"}, collectionIcon("check"),
      h("h3", {}, later ? cardsOf(later) + " saved for later" : "You’re caught up")),
      centerText(later ? "Return to the saved cards whenever you’re ready." :
      "No open inbox checks. Import summaries show corner coverage and backing separately."), centerButton("Import history", () => openInbox("history")));
  } else {
    $("inbox-title").textContent = "Import summary";
    drawLoadSummary(body,load,items,later);
    const quick = quickLink(load, items);
    if (quick) body.append(quick);
    const ids = cardsFor(load.card_ids).filter(c => !isRescan(c)).map(c => c.card_id);
    body.append(h("div", {className:"continue-links"},
      !!ids.length && centerButton("View cards", () => showCardGroup(ids,loadName(load))),
      !!load.aside && centerButton("Set aside · " + load.aside, () => openStorage("pulls", {scope:load.id,kind:"aside"})),
      !!load.removed && centerButton("Recover cards", () => openActivity("","",true))));
  }
  if (items.length) actions.append(centerButton("See list", () => openInbox("groups",load?.id)),
    centerButton(left ? "Continue reviewing" : "Review saved cards",
      () => openInbox("review",load?.id,left ? "" : "later"),"primary"));
  else if (load?.added) actions.append(centerButton("Review another import", () => openInbox("history")));
}

function reviewOne(body: HTMLElement, actions: HTMLElement, item: InboxEntry, card: CardView, serial: number) {
  const cid = item.card_id;
  const kind = item.kind;
  if (kind !== "duplicate") body.append(h("div", {className:"issue-heading"}, h("div", {},
    h("h3", {}, reviewName(kind)), centerText(card.card_code ? centerCardLabel(card) : cid)),
    card.location && !isRescan(card) && centerButton(cardLocation(card), () => openStorage("card",{cid}))));
  const defer = centerButton(item.later ? "Return to inbox" : "Review later", () =>
    saveFlow<ReviewReply>(reviewFlow, () => api("/api/inbox", {library_key:state.home.source.key, action:item.later ? "resume" : "later",
      card_id:cid, version:item.version}), () => item.later ? "Returned to the inbox." : "Saved for later."));
  if (kind === "duplicate") {
    compareDuplicate(body,actions,card,centerCards().get(item.target_id));
  } else {
    const evidence = h("div", {className:"issue-faces"}, scanPair(card));
    const reason = h("p", {className:"cleanup-reason"},item.reason);
    body.append(evidence,reason);
    const pending = identityQueue().items.find(i => i.card_id === cid);
    const shared = sharedScan(item) || (pending && sharedScan(pending)) || hasSharedScan(card);
    const sharedNotice = {shared_faces: item.shared_faces || sharedScanEntries(card).find(entry => entry[4])?.[4] || "",
      page_dispute: item.page_dispute || pending?.page_dispute || sharedScanEntries(card).some(entry => entry[6])};
    if (kind === "match" || isRescan(card)) {
      // Repair requires the pending match to be resolved first.
      const match = centerMatches().find(m => m.card_id === cid);
      if (match) reason.textContent = match.reason;
      if (shared) {
        const note = h("div", {});
        showSharedFaces(note, sharedNotice);
        body.append(note);
      }
      actions.append(centerButton("Compare scans", () => showPair(card), "primary"));
    } else if (shared || ["pair","identity","suggested","waiting"].includes(kind)) {
      const full = centerButton(kind === "pair" ? "Verify identity" : "Check details", () => openIdentities("active",cid),
        kind === "pair" ? "" : "primary");
      const note = h("div", {});
      if (shared || kind === "pair") {
        actions.append(centerButton("Compare and repair", () => openRepairs(cid,"pair"),"primary"));
        if (shared) showSharedFaces(note, sharedNotice);
        else note.append(centerText("Check that both sides belong to this physical card before confirming."));
      }
      body.append(note);
      if (pending) {
        if (!shared) actions.append(full);
        if (!disconnected()) reviewEvidence({serial, card, pending, evidence, reason, full, kind, shared, note});
      }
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

function showSharedFaces(note: HTMLElement, item: Pick<SharedScan,"shared_faces" | "page_dispute">) {
  note.replaceChildren();
  if (item.shared_faces) note.append(h("strong", {}, item.shared_faces));
  note.append(centerText(item.page_dispute ? "Check both faces and restore the correct original pair." :
    "Restore separate images before checking the identity or grade."));
}

async function reviewEvidence({serial,card,pending,evidence,reason,full,kind,shared,note}: ReviewEvidence) {
  const cid = card.card_id;
  try {
    const data: ReviewSource = await api("/api/identities?card_id=" + encodeURIComponent(cid));
    if (reviewFlow.serial !== serial || !inboxDialog.open || reviewFlow.busy) return;
    if (data.version !== pending.version || data.card_id !== cid ||
        sharedScan(data) !== sharedScan(pending) || !!shared !== sharedScan(data) ||
        !!data.page_dispute !== !!pending.page_dispute) {
      refreshPending = true;
      full.remove();
      note.replaceChildren();
      reason.textContent = "This card changed. Refreshing the evidence…";
      return;
    }
    if (shared) {
      if (data.shared_faces) showSharedFaces(note, data);
      if (data.warning) reason.textContent = data.warning;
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
    const suggestion = data.quick;
    const confirm = centerButton("Confirm " + nice(suggestion.player), () =>
      saveFlow<ReviewReply>(reviewFlow, () => api("/api/identities/decide", {card_id:cid,version:data.version,action:"confirm",fields:suggestion}),
        result => {
          clearIdentityDraft(cid);
          return nice(suggestion.player) + " confirmed" + (result.price ? " · " + money(result.price) : " · No local price");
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
    if (reviewFlow.serial === serial && inboxDialog.open) reason.textContent = errorMessage(error);
  }
}

function fileComparison(card: CardView) {
  const earlier = card.same_files_as;
  if (!earlier || earlier === card.card_id || !centerCards().has(earlier) || !undecided(card)) return null;
  return h("p", {className:"notice warn"},
    "Both files match " + earlier + ". " +
    (earlier === card.same_as ? "Repeated images cannot identify a physical copy." :
      "The design points to a different record. Check all three before linking."));
}

function compareDuplicate(body: HTMLElement, actions: HTMLElement, card: CardView, other: CardView | undefined, flow: FlowState = reviewFlow) {
  if (!other) return body.append(centerText("The earlier copy is no longer available. Reload to check this card."));
  if (positionConflict(card) || positionConflict(other)) {
    const held = positionConflict(card) ? card : other;
    body.append(centerText(held.rescan_blocked || "Check feeder positions before matching these scans."));
    actions.append(centerButton("Check feeder positions",() => showPositions(held),"primary"));
    return;
  }
  const sideBySide = h("div", {className:"copy-pair"});
  const placement = h("div",{hidden:true});
  const serial = flow.serial, dialog = (flow === storageFlow ? storageDialog : inboxDialog);
  const visible = () => dialog.open && flow.serial === serial && sideBySide.isConnected !== false;
  const review = reviewCopy(card,other,visible);
  const turns = {front:[0,0],back:[0,0]};
  let rescan: HTMLButtonElement, confirm = false;
  const draw = (side: ScanFace) => {
    sideBySide.replaceChildren(...[other,card].map((c,n) => {
      const source = {...c,[side + "_rotation"]:turns[side][n]};
      const turn = centerButton("Rotate view", () => {
        turns[side][n] = (turns[side][n]! + 90) % 360;
        draw(side);
      });
      turn.setAttribute("aria-label","Rotate view of " + c.card_id);
      return h("div", {}, h("strong", {}, n ? "New scan" : "Earlier card"),repairFace(source,side,{readOnly:true}),
        h("b", {}, c.card_id), centerText(cardLocation(c)),centerText(pairSummary(c,side,false)),
        c[side === "front" ? "front_file" : "back_file"] && turn);
    }));
    if (!rescan) return;
    confirm = false;
    rescan.textContent = "Same card";
    rescan.classList.remove("primary");
    rescan.disabled = true;
    review.observe(sideBySide,side,(ok,warning,data) => {
      const turned = Object.values(turns).flat().some(Boolean);
      showCopyPlacement(placement,turned ? null : data,card,other);
      if (!flow.busy) rescan.disabled = !ok;
      hint.textContent = warning || (confirm ? verifyCopy(card,other) :
        "Check both faces for matching wear and print marks. Keep separate copies if unsure.");
    });
  };
  const sides = h("div", {className:"change-tabs"});
  for (const side of SCAN_FACES) {
    const button = centerButton(nice(side), () => {
      draw(side);
      for (const b of sides.children) b.setAttribute("aria-pressed",String(b === button));
    });
    button.setAttribute("aria-pressed",String(side === "front"));
    sides.append(button);
  }
  const hint = centerText("Check both faces for matching wear and print marks. Keep separate copies if unsure.");
  body.append(h("div", {className:"issue-heading"},h("div", {}, h("h3", {}, "Compare copies"),centerText(cardTitle(card))),sides));
  const files = fileComparison(card);
  if (files) body.append(files);
  body.append(sideBySide,placement,hint);
  const selected = freezeCards([card.card_id]), comparison = freezeCards([other.card_id])._versions;
  const save = (choice: "copy" | "rescan") => saveFlow<ReviewReply>(flow,
    () => choice === "rescan" ? confirmReviewedCopy(card,other,review,() => confirm && rescan.isConnected !== false) :
      confirmCards("/api/duplicates/confirm",selected,[card.card_id],{duplicate:choice,comparison}),
    result => result.to_confirm ? "Choose the matching original to finish." :
      choice === "copy" ? "Kept as a separate copy." : "Linked to " + other.card_id + ". Check measurement history for proposed changes.");
  if (review.issue) {
    draw("front");
    hint.textContent = review.issue;
    actions.append(copyButton("Separate copy", () => save("copy")));
    if (!hasSharedScan(other) && identityQueue().items.some(i => i.card_id === other.card_id)) {
      actions.append(centerButton("Verify earlier card", () => openIdentities("active",other.card_id),"primary"));
    }
    return;
  }
  rescan = copyButton("Same card", () => {
    if (flow.busy) return;
    if (!review.ready()) {
      if (!review.current()) {
        rescan.disabled = true;
        confirm = false;
        rescan.textContent = "Same card";
        rescan.classList.remove("primary");
        hint.textContent = copyChanged;
      }
      return;
    }
    if (confirm) return save("rescan");
    confirm = true;
    hint.textContent = verifyCopy(card,other);
    rescan.textContent = "Confirm rescan";
    rescan.classList.add("primary");
  });
  actions.append(copyButton("Separate copy", () => save("copy")),rescan);
  draw("front");
}

$("tool-inbox").onclick = () => openInbox();
$("tool-loads").onclick = () => openInbox("history");
$("inbox-close").onclick = pauseInbox;
inboxDialog.oncancel = event => {
  event.preventDefault();
  pauseInbox();
};
inboxDialog.onclose = () => { if (!inboxDialog.open) ++reviewFlow.serial; };
