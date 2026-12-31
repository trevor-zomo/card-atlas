// Loading and searching never change a card. Local reading explicitly opts into saving clear matches.
const identityDialog = $("identity-review");
const idReview = {box:"", filter:"active", card:"", serial:0, search:0, data:null, writing:false, editing:false,
  choices:[], timer:null, readJob:null, localJob:null, stopping:null, readAfter:-1, actions:null, library:null, pair:null, source:null, notice:null, only:""};
const identityQueue = () => state.identity_queue || {items:[], confirmed:0};
const identityKey = () => "identify." + (state.home?.source?.key || state.library);
function lastIdentity() {
  const key = identityKey(), previous = "identify." + state.library;
  const saved = remember(key, null);
  if (saved !== null || previous === key) return saved || "";
  const legacy = remember(previous, "");
  if (legacy) {
    store(key, legacy);
    store(previous, "");
  }
  return legacy;
}
const identityFields = ["year", "brand", "card_number", "player"];
const identitySet = c => [c.year, nice(c.brand), "#" + c.card_number].join(" ");

function identityMessage(message = "") {
  $("identity-message").textContent = message;
  $("identity-message").hidden = !message;
}
function identityItems(boxOnly = false) {
  if (idReview.only) return identityQueue().items.filter(i => i.card_id === idReview.only);
  const cards = centerCards();
  return identityQueue().items.filter(item => (!idReview.box || cards.get(item.card_id)?.batch === idReview.box) &&
    (boxOnly || (idReview.filter === "active" ? item.status !== "later" :
      idReview.filter === "pairs" ? item.check_pair && item.status !== "later" :
      item.status === idReview.filter && (!item.check_pair || idReview.filter === "later"))));
}
const localReadNote = () => h("small", {},
  "Apple Vision reads both sides on the library Mac. Images stay there. Clear exact matches are saved and priced " +
  "automatically from the local guide. Uncertain reads go to review. No AI grading or scanning.");
function localReadPlan(data) {
  const library = state.home?.source?.key;
  if (identityQueue().local_reader !== true || typeof library !== "string" || !library.trim()) return null;
  if (!data && idReview.only) return null;
  if (data && (data !== idReview.data || data.card_id !== idReview.card ||
      data.status !== "waiting" || data.read || data.check_pair || sharedScan(data) || data.can_read_local === false)) return null;
  const cards = centerCards(), seen = new Set(), targets = [];
  const batch = data ? cards.get(data.card_id)?.batch ?? "" : idReview.box;
  if (typeof batch !== "string") return null;
  for (const item of identityItems(true)) {
    const {card_id, version} = item;
    if (data && card_id !== data.card_id) continue;
    if (seen.has(card_id)) return null;
    seen.add(card_id);
    if (!cards.has(card_id) || typeof card_id !== "string" || !card_id.trim() ||
        item.can_read_local !== true || item.status !== "waiting" || item.read || item.check_pair || sharedScan(item) ||
        typeof version !== "string" || !version.trim() || (data && data.version !== version)) continue;
    if (targets.length === 500) return {library, body:{batch, targets}, more:true};
    targets.push({card_id, version});
  }
  return targets.length ? {library, body:{batch, targets}, more:false} : null;
}
function localReadButton(data) {
  const plan = localReadPlan(data);
  if (!plan) return null;
  const count = (plan.more ? "first 500" : plan.body.targets.length) + " unread";
  const button = centerButton("Read & price " + (data ? "this card" : count) + " on Mac",
    () => readLocalIdentities(plan, data), data && !idReview.only ? "" : "primary");
  button.dataset.read = "local";
  return button;
}

function sameReadSource(key, source) {
  // A transient disconnect still belongs to the displayed library. Ignore
  // a completed switch. A key change without a replacement snapshot leaves
  // stale cards displayed, so require a fresh list in that case.
  if (key === state.home?.source?.key) return true;
  if (source === state.home?.source) waitForLocalCards();
  return false;
}

function waitForLocalCards() {
  // An older state reply cannot confirm this read or clear the pending refresh.
  idReview.readLibrary = identityKey();
  idReview.readAfter = appliedRequest = ++stateRequest;
  refreshPending = true;
}

// A dropped response is not a receipt. Observe the work lane without assigning
// the next job to this request or claiming its results belong to a specific card.
let unknownMacRead = null;
function checkMacReadAfterLoss(before, panel, scanID = "") {
  waitForLocalCards();
  unknownMacRead = {before, panel, scanID, library:identityKey(), job:null};
}
function observeUnknownMacRead(work) {
  const pending = unknownMacRead;
  if (!pending) return;
  if (pending.library !== identityKey()) {
    unknownMacRead = null;
    return;
  }
  if (!pending.job) {
    if (work?.kind !== "identities" || sameWorkJob(work, pending.before)) {
      if (appliedRequest > idReview.readAfter) unknownMacRead = null;
      return;
    }
    pending.job = work;
  }
  const match = sameWorkJob(work, pending.job);
  if (match && work.state === "running") return;
  unknownMacRead = null;
  // A refresh while the read was running still contains the old selection.
  if (!match || !sameWorkJob(state.jobs?.work, work) || state.jobs.work.state !== work.state)
    waitForLocalCards();
  if (pending.scanID) turns[pending.scanID] = (turns[pending.scanID] || 0) + 1;
  const warning = "Read receipt unavailable. Check Jobs and the refreshed cards." +
    (match && work.problem ? " Last job reported " + work.problem : "");
  return () => {
    if (pending.panel === "identity" && identityDialog.open) identityMessage(warning);
    if (centerDialog.open && centerState.page === pending.panel) centerMessage(warning);
  };
}
// The same number can identify a different read after a restart. Older servers omit request_id.
function sameWorkJob(a, b) {
  return !!a && !!b && a.lane === b.lane && a.kind === b.kind && a.number === b.number && a.request_id === b.request_id;
}

function localReadReceipt(job, before, requireId = false) {
  if (!validEnvelope(job) || job.kind !== "identities" || job.lane !== "work" ||
      !Number.isSafeInteger(job.number) || job.number <= 0 || !Array.isArray(job.log) ||
      !["running","done","failed"].includes(job.state) ||
      ((requireId || job.request_id !== undefined) &&
        (typeof job.request_id !== "string" || !/^mac:[a-f0-9]{32}$/.test(job.request_id))) ||
      sameWorkJob(job, before) || (lanes.work !== before && !sameWorkJob(lanes.work, before) &&
        !sameWorkJob(lanes.work, job)))
    throw new Error("Unexpected read receipt.");
  unknownMacRead = null;
  // A jobs poll can overtake this reply, including the final result.
  return sameWorkJob(lanes.work, job) && (!busy("work") || job.state === "running") ? lanes.work : job;
}

async function readLocalIdentities(plan, data) {
  if (!identityDialog.open || idReview.writing || secondClick || busy("work") || disconnected() ||
      idReview.readAfter >= appliedRequest) return;
  if (idReview.editing) return identityMessage("Finish editing before reading on the Mac.");
  if (JSON.stringify(plan) !== JSON.stringify(localReadPlan(data)))
    return identityMessage("The library, box or cards changed. Check the list before reading.");
  const before = lanes.work, source = state.home?.source;
  idReview.writing = true;
  identityProgress();
  identityMessage("Starting the read on the library Mac…");
  try {
    let job = await requestJSON("/api/identities/local/v1", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(plan.body),
      signal:window.AbortSignal?.timeout?.(30000)});
    job = localReadReceipt(job, before);
    idReview.readJob = job;
    idReview.localJob = job.state === "running";
    identityMessage("Reading on the library Mac. Clear matches will be saved and priced.");
    // A pending idle poll must not hide Stop. trackJob schedules the next poll.
    polling = null;
    if (!idReview.localJob || stateRequest > appliedRequest) waitForLocalCards();
    trackJob(job);
  } catch (error) {
    // The Mac may have accepted the work. Only retry the state read.
    if (!sameReadSource(plan.library, source)) return;
    checkMacReadAfterLoss(before, "identity");
    identityMessage(error?.status === 401 ? "Sign in again, then check the list before reading." :
      error?.status >= 400 && error.status < 500 && error.message ? error.message :
      "Couldn’t confirm the Mac read. Check Jobs and the refreshed list before starting another read.");
  } finally {
    idReview.writing = false;
    if (identityDialog.open) identityProgress();
  }
}

function identitySummary() {
  const {items, confirmed, local_reader} = identityQueue();
  if (local_reader !== true) return {text:confirmed + " confirmed · " + items.length + " left",
    value:confirmed, total:items.length + confirmed, label:"Identities confirmed"};
  // Queue confirmations count explicit review decisions. A Mac match saves a
  // card directly. Count current identities in this box, excluding disputed ones.
  const pending = identityItems(true), left = new Set(pending.map(i => i.card_id)), cards = centerCards();
  let mac = 0, hand = 0, other = 0, protectedCards = 0, pairs = 0, drafts = 0;
  for (const c of cards.values()) {
    if (!c.card_code || isRescan(c) || left.has(c.card_id) || (idReview.box && c.batch !== idReview.box)) continue;
    if (c.read_by === "Mac" && c.read_source === "device") mac++;
    else if (c.read_by === "hand") hand++;
    else other++;
  }
  for (const item of pending) {
    if (cards.get(item.card_id)?.protection) protectedCards++;
    else if (item.check_pair) pairs++;
    else if (item.read) drafts++;
  }
  const value = mac + hand + other;
  const text = [mac && mac + " identified on Mac", hand && hand + " identified by hand",
    other && other + (mac || hand ? " other saved" : " identified"), pending.length + " left",
    drafts && drafts + (drafts === 1 ? " draft" : " drafts"), pairs && pairs + (pairs === 1 ? " conflict" : " conflicts"),
    protectedCards && protectedCards + " protected"].filter(Boolean).join(" · ");
  return {text, value, total:value + pending.length, label:"Cards identified"};
}

async function stopIdentityRead(job, library, fromReview = true) {
  const current = () => identityKey() === library && busy("work") && sameWorkJob(lanes.work, job) &&
    lanes.work.kind === "identities" && lanes.work.cancellable;
  if ((fromReview && !identityDialog.open) || !current() || sameWorkJob(idReview.stopping, job)) return;
  idReview.stopping = job;
  if (identityDialog.open) identityProgress();
  try {
    // A jobs poll can finish this read or show a newer job while Stop is
    // in flight. Never replace live progress with a cancellation receipt.
    const receipt = await requestJSON("/api/cancel", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({lane:"work", number:job.number, request_id:job.request_id}),
      signal:window.AbortSignal?.timeout?.(30000)});
    if (!sameWorkJob(receipt, job)) throw new Error();
  } catch (error) {
    if (!current() || !sameWorkJob(idReview.stopping, job)) return;
    idReview.stopping = null;
    const message = error?.status === 409 && error.message ? error.message : "Couldn’t confirm Stop. Check Jobs.";
    if (identityDialog.open) identityMessage(message);
    else toast(message);
    if (identityDialog.open) identityProgress();
  }
}

function identityProgress() {
  const job = lanes.work, running = busy("work") && job.kind === "identities";
  const progress = running ? {text:job.total ? "Reading " + job.done + " of " + job.total : "Reading cards…",
    value:job.done || 0, total:job.total, label:"Cards read"} : identitySummary();
  // (made once and then changed in place: Stop is still there when the press on it ends, and keeps the keyboard)
  const box = $("identity-progress");
  if (!box.children.length)
    box.append(h("span"), h("progress"), centerButton("Stop", null));
  box.hidden = !!idReview.only && !running;
  const [words, bar, stop] = /** @type {[HTMLSpanElement, HTMLProgressElement, HTMLButtonElement]} */ (
    Array.from(box.children));
  words.textContent = progress.text;
  Object.assign(bar, {max:progress.total || 1, value:progress.value, ariaLabel:progress.label});
  const library = identityKey();
  if (!running || !sameWorkJob(idReview.stopping, job)) idReview.stopping = null;
  stop.hidden = !running || !job.cancellable;
  stop.disabled = !!idReview.stopping;
  stop.textContent = stop.disabled ? "Stopping…" : "Stop";
  stop.onclick = stop.hidden ? null : () => stopIdentityRead(job, library);
  if (stop.hidden) stop.blur();
  if (idReview.localJob && !sameWorkJob(job, idReview.readJob)) {
    idReview.readJob = idReview.localJob = null;
    waitForLocalCards();
    identityMessage("The Mac read is no longer the current job. Check Jobs and the refreshed list.");
  } else if (!running && sameWorkJob(job, idReview.readJob)) {
    idReview.readJob = null;
    if (idReview.localJob) {
      // The final jobs poll may precede the updated cards, or that state read may fail.
      if (!sameWorkJob(state.jobs?.work, job) || state.jobs.work.state !== job.state) waitForLocalCards();
      idReview.localJob = null;
    }
    const summary = job.state === "done" && job.message && job.problem ?
      [...new Set((job.message + " " + job.problem).split(/(?<=[.!?])\s+/))].join(" ") : job.problem || job.message;
    identityMessage(summary || (job.state === "failed" ? "The read failed. Check Jobs." : "Reading finished."));
  }
  for (const select of $("identity-filters").querySelectorAll("select")) select.disabled = idReview.writing;
  for (const button of identityDialog.querySelectorAll("[data-read]"))
    button.disabled = busy("work") || idReview.writing || disconnected() ||
      (button.dataset.read === "local" && idReview.readAfter >= appliedRequest);
  idReview.pair?.sync();
  if (!idReview.writing) holdFocus(identityDialog);
}
function identityFilters() {
  const cards = centerCards();
  const batches = [...new Set(identityQueue().items.map(i => cards.get(i.card_id)?.batch).filter(Boolean))].sort();
  const local = identityQueue().local_reader === true;
  if (idReview.box && !batches.includes(idReview.box)) {
    // Finishing the selected box must not silently select all remaining boxes.
    batches.unshift(idReview.box);
  }
  const select = (label, key, options) => {
    const el = h("select", {ariaLabel:label}, options.map(([value,name]) => h("option", {value}, name)));
    el.value = idReview[key];
    el.onchange = () => {
      if (idReview.writing) { el.value = idReview[key]; return; }
      idReview[key] = el.value;
      if (key === "box") idReview.filter = "active";
      identityMessage();
      showIdentity();
    };
    el.disabled = idReview.writing;
    return el;
  };
  const here = identityItems(true), later = here.filter(item => item.status === "later").length;
  const waiting = here.filter(item => item.status === "waiting" && !item.check_pair && !sharedScan(item) &&
    item.can_read !== false).length;
  const check = here.filter(item => item.status === "review" && !item.check_pair).length;
  const suggested = here.filter(item => item.status === "suggested" && !item.check_pair).length;
  const pairs = here.filter(item => item.check_pair && item.status !== "later").length;
  const mac = localReadButton();
  // The review filter only changes the list. The batch action covers the
  // chosen box, even while the operator is looking at a single conflict.
  const box = idReview.box;
  const read = centerButton("Read " + waiting + " missing" + (box ? " in this box" : " across all boxes") +
    (local ? " with model" : ""), modelReadAction({batch:box}), local ? "" : "primary");
  read.dataset.read = "batch";
  $("identity-filters").replaceChildren(select("Box", "box", [["","All boxes"], ...batches.map(s => [s,s])]),
    select("Review list", "filter", [["active","To review (" + (here.length - later) + ")"],
      ["waiting","Unread (" + waiting + ")"], ["suggested","Suggestions (" + suggested + ")"],
      ["review","Check details (" + check + ")"],
      ["pairs","Conflicts (" + pairs + ")"],
      ["later","Later (" + later + ")"]]), ...(mac ? [mac] : []),
    ...(waiting && identityQueue().external_reader !== false ? [read] : []), ...(mac ? [localReadNote()] : []));
  if (idReview.data && idReview.actions) identityActions(idReview.actions, idReview.data);
  identityProgress();
}

// A queue refresh can replace either face or update shared-file details independently of the open draft.
const identitySource = card => card && JSON.stringify([identityKey(), state.library, card.card_id,
  card.front_file, card.back_file, scanVersion(card), card.protection, card.shared_faces || ""]);
const identityNotice = item => item && JSON.stringify([item.shared_faces || "", item.pair_hint || ""]);
const sharedScan = item => !!item.shared_faces || (item.shared_image !== undefined && item.shared_image !== false) ||
  (item.page_dispute !== undefined && item.page_dispute !== false);

function currentIdentity(data, item = identityItems().find(i => i.card_id === idReview.card)) {
  return identityDialog.open && data.card_id === idReview.card && typeof data.version === "string" &&
    data.version.trim() && item?.version === data.version &&
    (data.check_pair === undefined || typeof data.check_pair === "boolean") &&
    (item.check_pair === undefined || typeof item.check_pair === "boolean") &&
    !!item.check_pair === !!data.check_pair &&
    (data.shared_image === undefined || typeof data.shared_image === "boolean") &&
    (item.shared_image === undefined || typeof item.shared_image === "boolean") &&
    (data.page_dispute === undefined || typeof data.page_dispute === "boolean") &&
    (item.page_dispute === undefined || typeof item.page_dispute === "boolean") &&
    !!item.page_dispute === !!data.page_dispute &&
    (data.shared_faces === undefined || typeof data.shared_faces === "string") &&
    (item.shared_faces === undefined || typeof item.shared_faces === "string") &&
    (data.pair_hint === undefined || typeof data.pair_hint === "string") &&
    (item.pair_hint === undefined || typeof item.pair_hint === "string") &&
    (item.shared_faces === undefined || (data.shared_faces || "") === item.shared_faces) &&
    (data.pair_hint === undefined || data.pair_hint === (item.pair_hint || "")) &&
    (!sharedScan(item) || item.pair_hint === undefined || (data.pair_hint ?? data.warning) === item.pair_hint) &&
    sharedScan(item) === sharedScan(data) &&
    (!idReview.notice || identityNotice(item) === idReview.notice) &&
    idReview.source && identitySource(centerCards().get(data.card_id)) === idReview.source;
}

function refreshIdentities() {
  $("tool-identities").hidden = !state.identity_queue;
  if (!identityDialog.open || idReview.writing) return;
  const current = identityItems().find(i => i.card_id === idReview.card);
  const changed = !current || (idReview.data && !currentIdentity(idReview.data, current));
  if (idReview.editing && changed) {
    idReview.pair?.sync();
    for (const button of identityDialog.querySelectorAll('[data-decision="confirm"]')) button.disabled = true;
    identityMessage("This card changed. Reload before confirming.");
    return;
  }
  if (idReview.only && !current) return identityDialog.close();
  if (changed) showIdentity(current?.card_id);
  else identityFilters();
}

function openIdentities(filter = "", preferred = "", scope = "") {
  const inHand = storageDialog.open && storageFlow.page === "hand";
  idReview.only = cleanupDialog.open || inboxDialog.open || inHand ? preferred : "";
  for (const id of ["identity-filters","identity-progress","identity-nav"]) $(id).hidden = !!idReview.only;
  $("identity-close").textContent = idReview.only ? (inHand ? "Back to card" : inboxDialog.open ? "Back to review" : "Back to cleanup") : "Done";
  if (idReview.library !== identityKey())
    Object.assign(idReview, {library:identityKey(), box:"", filter:"active", card:lastIdentity(),
      readJob:null, localJob:null, stopping:null,
      readAfter:idReview.readLibrary === identityKey() ? idReview.readAfter : -1});
  if (filter) Object.assign(idReview, {box:scope, filter, card:preferred});
  if (!idReview.box && !identityItems().length && identityQueue().items.length) {
    idReview.filter = identityQueue().items.every(i => i.status === "later") ? "later" : "active";
  }
  identityMessage();
  if (!identityDialog.open) identityDialog.showModal();
  return showIdentity(idReview.card);
}

function moveIdentity(delta) {
  if (idReview.writing) return;
  const items = identityItems(), index = items.findIndex(i => i.card_id === idReview.card);
  if (!items[index + delta]) return;
  identityMessage();
  showIdentity(items[index + delta].card_id);
}

async function showIdentity(preferred = "") {
  const serial = ++idReview.serial;
  clearTimeout(idReview.timer);
  Object.assign(idReview, {data:null, actions:null, choices:[], editing:false, pair:null, source:null, notice:null});
  identityFilters();
  const items = identityItems(), item = items.find(i => i.card_id === preferred) || items[0];
  const host = $("identity-body"), nav = $("identity-nav");
  nav.replaceChildren();
  host.scrollTop = 0;
  idReview.card = item?.card_id || "";
  if (!item) {
    const left = identityQueue().items.length, later = identityItems(true).some(i => i.status === "later");
    const action = () => {
      if (!later) idReview.box = "";
      idReview.filter = later && idReview.filter !== "later" ? "later" : "active";
      showIdentity();
    };
    host.replaceChildren(h("div", {className:"identity-empty"}, h("h3", {}, left ? "This list is clear" : "All caught up"),
      centerText(left ? "Your decisions are saved. Choose another list to continue." : "Every card in the library has an identity."),
      left ? centerButton(later ? "Review set-aside cards" : "Show remaining cards", action, "primary")
        : centerButton("Done", () => identityDialog.close(), "primary")));
    return;
  }
  const card = centerCards().get(item.card_id);
  idReview.source = identitySource(card);
  idReview.notice = identityNotice(item);
  if (!idReview.only) store(identityKey(), item.card_id);
  const index = items.indexOf(item);
  const prev = centerButton("Previous", () => moveIdentity(-1)), next = centerButton("Next", () => moveIdentity(1));
  prev.disabled = !index;
  next.disabled = index === items.length - 1;
  nav.replaceChildren(prev, h("span", {}, (index + 1) + " of " + items.length), next);
  host.replaceChildren(centerText("Loading " + item.card_id + "…"));
  try {
    const data = await api("/api/identities?card_id=" + encodeURIComponent(item.card_id));
    if (serial !== idReview.serial || !identityDialog.open) return;
    if (data.version !== item.version || !currentIdentity(data))
      throw new Error("The card changed. Reload to see both current scans.");
    idReview.data = data;
    renderIdentity(card, data);
  } catch (error) {
    if (serial !== idReview.serial) return;
    host.replaceChildren(centerText(error.message), centerButton("Reload", reloadIdentity));
  }
}

async function reloadIdentity() {
  idReview.editing = false;
  try { await refresh(); await showIdentity(idReview.card); }
  catch (error) { identityMessage(error.message); }
}

function identityImage(card, side, angle) {
  const label = nice(side);
  if (!card[side + "_file"]) return h("div", {className:"identity-face"}, "No " + side);
  const picture = h("img", {src:imageUrl(card, side, 960), alt:label + " of " + card.card_id});
  picture.style.rotate = angle + "deg";
  if (angle % 180) picture.className = "sideways";
  const title = label + " · " + card.card_id;
  return h("figure", {}, h("button", {type:"button", className:"identity-face", ariaLabel:"Enlarge " + title,
    onclick:() => openLightbox(imageUrl(card, side), title, "", "", angle)}, picture), h("figcaption", {}, label));
}

function identityActions(actions, data) {
  actions.replaceChildren();
  if (sharedScan(data)) return;
  if (state.scan_repairs && !data.check_pair)
    actions.append(centerButton("Repair scans", () => openRepairs(data.card_id)));
  const mac = localReadButton(data);
  if (mac) actions.append(mac);
  if (identityQueue().external_reader !== false && data.can_read && data.status !== "later") {
    const label = data.read ? "Read again" : "Read this card";
    const read = centerButton(label + (identityQueue().local_reader === true ? " with model" : ""),
      modelReadAction({card_id:data.card_id}, data));
    read.dataset.read = "single";
    actions.append(read);
  }
  if (mac && idReview.only) actions.append(localReadNote());
}

// Each checkbox belongs to the displayed images, not the last card or search request.
function identityPair(photos, data) {
  const images = [...photos.querySelectorAll("img")], sources = images.map(image => image.src);
  const checked = h("input", {type:"checkbox", checked:false, disabled:true});
  const note = h("small", {role:"status"});
  let decoded = false, failed = false;
  const pair = idReview.pair = {verified:false, sync};
  function sync(change = false) {
    if (idReview.pair !== pair || idReview.data !== data || !identityDialog.open) return false;
    const current = currentIdentity(data) && !disconnected();
    const displayed = photos.querySelectorAll("img");
    const missing = images.length !== 2 || !sources.every(Boolean) || sources[0] === sources[1];
    const broken = failed || displayed.length !== images.length || images.some((image, i) =>
      displayed[i] !== image || image.isConnected === false || image.src !== sources[i] ||
      (image.currentSrc && image.currentSrc !== sources[i]) ||
      (image.complete && !(image.naturalWidth > 0 && image.naturalHeight > 0)));
    const ready = current && !missing && !broken && decoded && images.every(image => image.complete === true);
    checked.disabled = !ready || idReview.writing;
    if (!ready || !checked.checked) pair.verified = false;
    else if (change && !checked.disabled) pair.verified = true;
    checked.checked = pair.verified;
    for (const button of identityDialog.querySelectorAll('[data-decision="confirm"]'))
      button.disabled = !pair.verified || idReview.writing;
    const message = !current ? "Reload to check the current scans." :
      missing ? "Two different scans are required. Add or replace a photo in Scan repair." :
      broken ? "A scan couldn’t load. Reopen this card or use Scan repair." :
      !ready ? "Waiting for both scans to load…" : "";
    if (note.textContent !== message) note.textContent = message;
    note.hidden = !message;
    return pair.verified;
  }
  checked.onchange = () => sync(true);
  for (const image of images) {
    image.onload = () => sync();
    image.onerror = () => { failed = true; sync(); };
  }
  Promise.all(images.map(async image => image.decode())).then(
    () => { decoded = true; sync(); }, () => { failed = true; sync(); });
  return [h("label", {className:"identity-pair"}, checked, "I verified these scans belong to one card."), note];
}

function renderIdentity(card, data) {
  const hint = data.box_hint;
  const note = hint && hint.count + " of " + hint.total + " identified in " + card.batch +
    " are " + hint.year + " " + nice(hint.brand) + ".";
  const photos = h("div", {className:"identity-photos"},
    identityImage(card, "front", data.front_rotation), identityImage(card, "back", data.back_rotation));
  const clues = h("details", {className:"identity-evidence"},
    h("summary", {}, data.source || "Reading", " · ", hint ? hint.year + " " + nice(hint.brand) + " common in this box" : "Set clues"),
    data.facts.length > 0 && h("div", {className:"reading-facts"}, data.facts.map(f => h("span", {}, f))), note && centerText(note));
  clues.open = window.innerWidth > 760;
  const metadata = h("section", {className:"identity-source"},
    h("div", {className:"identity-label"}, h("strong", {}, card.card_id),
      h("span", {}, [card.load_place && "Card " + card.load_place + " of " + card.load_size + " in load",
        ["standard","mini"].includes(data.size) && nice(data.size) + " size"].filter(Boolean).join(" · "))),
    photos, !sharedScan(data) && (data.facts.length > 0 || !!note) && clues);
  if (sharedScan(data)) {
    const hold = h("section", {className:"identity-controls"},
      h("h3", {}, data.page_dispute ? "Check the original pair" : "Shared scan"),
      data.shared_faces && h("strong", {}, data.shared_faces),
      h("div", {className:"identity-warning"}, h("p", {}, data.warning || data.pair_hint ||
        sharedScanNotice(card) || "Restore separate images before editing."),
        state.scan_repairs && centerButton("Compare scans", () => openRepairs(card.card_id))),
      centerText("Identity and grade are on hold. You can set this check aside in Inbox."));
    $("identity-body").replaceChildren(h("div", {className:"identity-layout"}, metadata, hold));
    identityProgress();
    return;
  }
  const choices = h("div", {id:"identity-choices"});
  const search = h("input", {type:"search", id:"id-search", ariaLabel:"Search the checklist",
    placeholder:"Search player or #number", autocomplete:"off"});
  search.oninput = () => searchIdentities(search.value.trim(), choices, data);
  const edit = centerButton("Edit details", () => editIdentity(data.candidates[0] || data.fields, data));
  const actions = idReview.actions = h("div", {className:"center-actions"});
  identityActions(actions, data);
  const later = data.status === "later";
  const defer = centerButton(later ? "Return to list" : "Review later", () => identityDecision(later ? "resume" : "later", null, data));
  defer.dataset.decision = "defer";
  $("identity-nav").append(defer);
  const controls = h("section", {className:"identity-controls"},
    h("div", {className:"identity-label"}, h("h3", {}, "Checklist matches"), edit),
    (data.warning || data.check_pair) && h("div", {className:"identity-warning"}, data.warning,
      data.check_pair && state.scan_repairs && centerButton("Compare and repair scans", () => openRepairs(card.card_id)),
      data.check_pair && identityPair(photos, data)),
    search, choices, h("div", {id:"id-editor"}), actions,
    h("small", {className:"id-shortcuts"}, "1–4 confirm · ← → move · E edit · L review later · / search"));
  $("identity-body").replaceChildren(h("div", {className:"identity-layout"}, metadata, controls));
  renderCandidates(choices, data.candidates);
  identityProgress();
}

function renderCandidates(host, candidates) {
  const data = idReview.data;
  idReview.choices = candidates;
  const rows = candidates.map((c,i) => {
    const name = nice(c.player), set = identitySet(c);
    const pick = centerButton("Confirm", () => identityDecision("confirm", c, data), i === 0 ? "primary" : "");
    pick.dataset.decision = "confirm";
    pick.disabled = !!data.check_pair && !idReview.pair?.verified;
    pick.setAttribute("aria-label", "Confirm " + name + ", " + set);
    const key = i < 4 ? h("kbd", {}, String(i + 1)) : null;
    return h("article", {className:"identity-choice"}, h("div", {},
      h("strong", {}, key, name), h("span", {}, set + (c.ungraded ? " · " + money(c.ungraded) : "")),
      h("small", {}, c.reasons.filter(s => s !== "Reader suggestion" || c.reasons.length === 1).join(" · "))),
      h("div", {className:"id-pick"}, pick, centerButton("Edit", () => editIdentity(c, data), "ghost")));
  });
  host.replaceChildren(...(rows.length ? rows : [centerText("No matches. Try a surname or #number, or enter the card details.")]));
}
async function searchIdentities(query, host, data = idReview.data) {
  if (data !== idReview.data || !identityDialog.open) return;
  // A query supersedes older search results without cancelling the actions
  // for this selection. Changing cards still invalidates both.
  const serial = idReview.serial, search = ++idReview.search;
  const current = () => serial === idReview.serial && search === idReview.search &&
    data === idReview.data && identityDialog.open;
  clearTimeout(idReview.timer);
  if (!query) return renderCandidates(host, data.candidates);
  idReview.choices = [];
  host.replaceChildren(centerText("Searching the checklist…"));
  idReview.timer = setTimeout(async () => {
    try {
      const result = await api("/api/identities?card_id=" + encodeURIComponent(data.card_id) + "&q=" + encodeURIComponent(query));
      if (!current()) return;
      if (result.version !== data.version || !currentIdentity(result) || !currentIdentity(data)) {
        idReview.source = null;
        idReview.pair?.sync();
        throw new Error("This card changed. Reload before confirming.");
      }
      renderCandidates(host, result.candidates);
    } catch (error) {
      if (!current()) return;
      if (error.status === 409) {
        idReview.source = null;
        idReview.pair?.sync();
      }
      host.replaceChildren(centerText(error.message), centerButton("Reload", reloadIdentity));
    }
  }, 180);
}
function editIdentity(fields, data = idReview.data) {
  if (!data || sharedScan(data) || idReview.writing || data !== idReview.data || !identityDialog.open) return;
  idReview.editing = true;
  const inputs = {};
  const form = h("form", {className:"identity-editor"}, h("h3", {}, "Card details"));
  const names = {year:"Year", brand:"Maker or set", card_number:"Number", player:"Player or title"};
  for (const key of identityFields) {
    const input = h("input", {type:"text", value:fields[key] || "", required:true, autocomplete:"off"});
    if (key === "year") { input.inputMode = "numeric"; input.maxLength = 4; }
    inputs[key] = input;
    form.append(h("label", {}, names[key], input));
  }
  form.onsubmit = e => {
    e.preventDefault();
    identityDecision("confirm", Object.fromEntries(identityFields.map(k => [k, inputs[k].value.trim()])), data);
  };
  const save = h("button", {type:"submit", className:"small primary",
    disabled:!!data.check_pair && !idReview.pair?.verified}, "Save & continue");
  save.dataset.decision = "confirm";
  form.append(h("div", {className:"center-actions"}, save,
    centerButton("Cancel", () => {
      if (data !== idReview.data || !identityDialog.open) return;
      idReview.editing = false;
      $("id-editor").replaceChildren();
      if (!currentIdentity(data)) {
        $("identity-choices").replaceChildren();
        return refreshIdentities();
      }
      $("identity-choices").hidden = $("id-search").hidden = false;
    })));
  $("identity-choices").hidden = $("id-search").hidden = true;
  $("id-editor").replaceChildren(form);
  inputs.player.focus();
  form.scrollIntoView({block:"nearest"});
}

async function identityDecision(action, fields, data = idReview.data) {
  if (!data || sharedScan(data) || data !== idReview.data || !identityDialog.open || idReview.writing || secondClick) return;
  if (!currentIdentity(data) || disconnected()) {
    idReview.pair?.sync();
    identityMessage("Reload to check the current scans before saving.");
    return;
  }
  if (action === "confirm" && data.check_pair && !idReview.pair?.sync()) {
    identityMessage("Check both sides of the physical card, or choose Review later.");
    return;
  }
  const items = identityItems(), index = items.findIndex(i => i.card_id === data.card_id);
  const next = items[index + 1] || items[index - 1];
  idReview.writing = true;
  const turn = ++idReview.serial;
  clearTimeout(idReview.timer);
  const controls = Array.from(identityDialog.querySelectorAll("button, input, select")).filter(c => !c.disabled);
  for (const button of controls) button.disabled = true;
  identityMessage("Saving…");
  let saved = false;
  try {
    const decision = {card_id:data.card_id, version:data.version, action,
      checked_pair:action === "confirm" && data.check_pair && idReview.pair.verified || undefined,
      fields:fields && Object.fromEntries(identityFields.map(k => [k,fields[k]]))};
    // Reauthenticating must not resubmit a physical pair approval without its photos.
    const path = "/api/identities/decide";
    const result = decision.checked_pair ? await requestJSON(path, {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(decision)}) : await api(path, decision);
    saved = true;
    if (action === "confirm") clearIdentityDraft(data.card_id);
    refreshPending = true;
    await refresh();
    if (turn !== idReview.serial || !identityDialog.open) return;
    const message = action === "confirm" ? nice(fields.player) + " confirmed" +
      (result.price ? " · " + money(result.price) : " · No local price") :
      action === "later" ? "Saved for later." : "Returned to the review list.";
    idReview.writing = false;
    if (idReview.only) {
      identityDialog.close();
      if (storageDialog.open && storageFlow.page === "hand") flowNote(storageFlow, message, result.activity_id);
      else if (inboxDialog.open) flowNote(reviewFlow, message, result.activity_id);
      else cleanupReceipt(message, result.activity_id);
      return;
    }
    identityMessage(message);
    if (result.activity_id) {
      const undo = centerButton("Undo", async () => {
        if (idReview.writing) return;
        idReview.writing = true;
        undo.disabled = true;
        try {
          await reverseChange(result.activity_id);
          idReview.writing = false;
          if (!identityDialog.open) return;
          identityMessage("Decision undone. Previous details and prices restored.");
          await showIdentity(data.card_id);
        } catch (error) { identityMessage(error.message); }
        finally { idReview.writing = false; }
      });
      $("identity-message").append(undo);
    }
    await showIdentity(next?.card_id);
  } catch (error) {
    if (turn !== idReview.serial || !identityDialog.open) return;
    if (saved || error.status === 409 || error.status === 401) idReview.source = null;
    identityMessage((saved ? "Saved. Reload the library to continue. " : "") + error.message);
    $("identity-message").append(centerButton("Reload", reloadIdentity));
  } finally {
    idReview.writing = false;
    for (const control of controls) control.disabled = false;
    if (identityDialog.open) identityProgress();
  }
}

function modelReadAction(scope, data) {
  const library = identityKey(), serial = idReview.serial;
  return () => {
    if (!identityDialog.open || disconnected() || library !== identityKey() || serial !== idReview.serial ||
        (data ? data !== idReview.data || !currentIdentity(data) || sharedScan(data) || !data.can_read :
          idReview.box !== scope.batch || idReview.only)) {
      identityMessage("The selection changed. Check the current box and card before reading.");
      return;
    }
    return readIdentities(scope);
  };
}

async function readIdentities(scope) {
  if (identityQueue().external_reader === false || busy("work") || idReview.writing) return;
  idReview.writing = true;
  try {
    const job = await api("/api/identities/read", scope);
    idReview.readJob = job;
    identityMessage("Reading scans for review. Saved identities stay as they are.");
    trackJob(job);
  } catch (error) { identityMessage(error.message); }
  finally { idReview.writing = false; identityProgress(); }
}

identityDialog.onkeydown = event => {
  if (idReview.writing || event.altKey || event.ctrlKey || event.metaKey || event.repeat || event.isComposing ||
      $("lightbox").open || /^(INPUT|SELECT|TEXTAREA)$/.test((/** @type {HTMLElement} */ (event.target)).tagName) || !idReview.data || idReview.editing) return;
  const key = event.key.toLowerCase();
  if (sharedScan(idReview.data) && key !== "arrowright" && key !== "arrowleft") return;
  if (/^[1-4]$/.test(key) && idReview.choices[Number(key) - 1])
    identityDecision("confirm", idReview.choices[Number(key) - 1]);
  else if (key === "l") identityDecision(idReview.data.status === "later" ? "resume" : "later");
  else if (key === "e") editIdentity(idReview.choices[0] || idReview.data.fields);
  else if (key === "/") $("id-search").focus();
  else if (key === "arrowright") moveIdentity(1);
  else if (key === "arrowleft") moveIdentity(-1);
  else return;
  event.preventDefault();
};
identityDialog.onclose = () => {
  idReview.only = "";
  ++idReview.serial;
  clearTimeout(idReview.timer);
  idReview.data = idReview.actions = idReview.pair = idReview.source = idReview.notice = null;
};
$("tool-identities").onclick = () => openIdentities();
$("identity-close").onclick = () => identityDialog.close();
