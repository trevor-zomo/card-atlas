// Loading and searching never change a card. Local reading explicitly opts into saving clear matches.
const identityDialog = $("identity-review");
const idReview = {box:"", filter:"active", card:"", serial:0, data:null, writing:false, editing:false,
  choices:[], timer:null, readJob:null, localJob:null, stopping:null, readAfter:-1, actions:null, library:null, checkedPair:false, only:""};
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
      data.status !== "waiting" || data.read || data.check_pair || data.can_read_local === false)) return null;
  const cards = centerCards(), seen = new Set(), targets = [];
  const batch = data ? cards.get(data.card_id)?.batch ?? "" : idReview.box;
  if (typeof batch !== "string") return null;
  for (const item of identityItems(true)) {
    const {card_id, version} = item;
    if (data && card_id !== data.card_id) continue;
    if (seen.has(card_id)) return null;
    seen.add(card_id);
    if (!cards.has(card_id) || typeof card_id !== "string" || !card_id.trim() ||
        item.can_read_local !== true || item.status !== "waiting" || item.read || item.check_pair ||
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

function waitForLocalCards() {
  // An older state reply cannot confirm this read or clear the pending refresh.
  idReview.readAfter = appliedRequest = ++stateRequest;
  refreshPending = true;
}
async function readLocalIdentities(plan, data) {
  if (!identityDialog.open || idReview.writing || secondClick || busy("work") || disconnected() ||
      idReview.readAfter >= appliedRequest) return;
  if (idReview.editing) return identityMessage("Finish editing before reading on the Mac.");
  if (JSON.stringify(plan) !== JSON.stringify(localReadPlan(data)))
    return identityMessage("The library, box or cards changed. Check the list before reading.");
  const before = lanes.work?.number;
  idReview.writing = true;
  identityProgress();
  identityMessage("Starting the read on the library Mac…");
  try {
    let job = await requestJSON("/api/identities/local/v1", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(plan.body),
      signal:window.AbortSignal?.timeout?.(30000)});
    if (!validEnvelope(job) || job.kind !== "identities" || job.lane !== "work" ||
        !Number.isSafeInteger(job.number) || job.number <= 0 || !Array.isArray(job.log) ||
        !["running","done","failed"].includes(job.state) ||
        job.number === before || (lanes.work?.number !== before &&
          (lanes.work?.number !== job.number || lanes.work.kind !== job.kind)))
      throw new Error("Unexpected read receipt.");
    // A jobs poll can overtake this reply, including the final result.
    if (lanes.work?.number === job.number && (!busy("work") || job.state === "running")) job = lanes.work;
    idReview.readJob = job.number;
    idReview.localJob = job.state === "running" ? job.number : null;
    identityMessage("Reading on the library Mac. Clear matches will be saved and priced.");
    // A pending idle poll must not hide Stop. trackJob schedules the next poll.
    polling = null;
    if (!idReview.localJob || stateRequest > appliedRequest) waitForLocalCards();
    trackJob(job);
  } catch (error) {
    // The Mac may have accepted the work. Only retry the state read.
    waitForLocalCards();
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

async function stopIdentityRead(number, library) {
  const current = () => identityKey() === library && busy("work") && lanes.work.number === number &&
    lanes.work.kind === "identities" && lanes.work.cancellable;
  if (!identityDialog.open || !current() || idReview.stopping === number) return;
  idReview.stopping = number;
  identityProgress();
  try {
    // A jobs poll can finish this read or show a newer job while Stop is
    // in flight. Never replace live progress with a cancellation receipt.
    const receipt = await requestJSON("/api/cancel", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify({lane:"work", number}),
      signal:window.AbortSignal?.timeout?.(30000)});
    if (receipt?.number !== number || receipt.lane !== "work") throw new Error();
  } catch (error) {
    if (!current() || idReview.stopping !== number) return;
    idReview.stopping = null;
    identityMessage(error?.status === 409 && error.message ? error.message : "Couldn’t confirm Stop. Check Jobs.");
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
  const [words, bar, stop] = box.children;
  words.textContent = progress.text;
  Object.assign(bar, {max:progress.total || 1, value:progress.value, ariaLabel:progress.label});
  const library = identityKey();
  if (!running || idReview.stopping !== job.number) idReview.stopping = null;
  stop.hidden = !running || !job.cancellable;
  stop.disabled = !!idReview.stopping;
  stop.textContent = stop.disabled ? "Stopping…" : "Stop";
  stop.onclick = stop.hidden ? null : () => stopIdentityRead(job.number, library);
  if (stop.hidden) stop.blur();
  if (idReview.localJob && (job?.number !== idReview.localJob || job.kind !== "identities")) {
    idReview.readJob = idReview.localJob = null;
    waitForLocalCards();
    identityMessage("The Mac read is no longer the current job. Check Jobs and the refreshed list.");
  } else if (idReview.readJob && !running && job?.number === idReview.readJob) {
    idReview.readJob = null;
    if (idReview.localJob === job.number) {
      // The final jobs poll may precede the updated cards, or that state read may fail.
      if (state.jobs?.work?.number !== job.number || state.jobs.work.state !== job.state) waitForLocalCards();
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
  if (!idReview.writing) holdFocus(identityDialog);
}
function identityFilters() {
  const cards = centerCards();
  const batches = [...new Set(identityQueue().items.map(i => cards.get(i.card_id)?.batch).filter(Boolean))].sort();
  const local = identityQueue().local_reader === true;
  if (idReview.box && !batches.includes(idReview.box)) {
    // Finishing the selected box must not silently select all remaining boxes.
    if (local) batches.unshift(idReview.box);
    else idReview.box = "";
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
  const waiting = here.filter(item => item.status === "waiting" && !item.check_pair).length;
  const check = here.filter(item => item.status === "review" && !item.check_pair).length;
  const suggested = here.filter(item => item.status === "suggested" && !item.check_pair).length;
  const pairs = here.filter(item => item.check_pair && item.status !== "later").length;
  const mac = localReadButton();
  const read = centerButton("Read " + waiting + " missing" + (local ? " with model" : ""),
    () => readIdentities({batch:idReview.box}), local ? "" : "primary");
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

function refreshIdentities() {
  $("tool-identities").hidden = !state.identity_queue;
  if (!identityDialog.open || idReview.writing) return;
  const current = identityItems().find(i => i.card_id === idReview.card);
  if (idReview.editing && (!current || (idReview.data && current.version !== idReview.data.version))) {
    identityMessage("This card changed. Reload before confirming.");
    return;
  }
  if (idReview.only && !current) return identityDialog.close();
  if (!current || (idReview.data && current.version !== idReview.data.version)) showIdentity(current?.card_id);
  else identityFilters();
}

function openIdentities(filter = "", preferred = "") {
  const inHand = storageDialog.open && storageFlow.page === "hand";
  idReview.only = cleanupDialog.open || inboxDialog.open || inHand ? preferred : "";
  for (const id of ["identity-filters","identity-progress","identity-nav"]) $(id).hidden = !!idReview.only;
  $("identity-close").textContent = idReview.only ? (inHand ? "Back to card" : inboxDialog.open ? "Back to review" : "Back to cleanup") : "Done";
  if (idReview.library !== identityKey())
    Object.assign(idReview, {library:identityKey(), box:"", filter:"active", card:lastIdentity(),
      readJob:null, localJob:null, stopping:null, readAfter:-1});
  if (filter) Object.assign(idReview, {box:"", filter, card:preferred});
  if (!identityItems().length && identityQueue().items.length && !(identityQueue().local_reader === true && idReview.box)) {
    idReview.box = "";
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
  Object.assign(idReview, {data:null, actions:null, choices:[], editing:false, checkedPair:false});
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
    if (data.version !== item.version) throw new Error("The card changed. Reload to see both current scans.");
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
  if (state.scan_repairs && !data.check_pair)
    actions.append(centerButton("Repair scans", () => openRepairs(data.card_id)));
  const mac = localReadButton(data);
  if (mac) actions.append(mac);
  if (identityQueue().external_reader !== false && data.can_read && data.status !== "later") {
    const label = data.read ? "Read again" : "Read this card";
    const read = centerButton(label + (identityQueue().local_reader === true ? " with model" : ""),
      () => readIdentities({card_id:data.card_id}));
    read.dataset.read = "single";
    actions.append(read);
  }
  if (mac && idReview.only) actions.append(localReadNote());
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
      h("span", {}, [card.load_place && "Card " + card.load_place + " of " + card.load_size,
        ["standard","mini"].includes(data.size) && nice(data.size) + " size"].filter(Boolean).join(" · "))),
    photos, (data.facts.length > 0 || !!note) && clues);
  const choices = h("div", {id:"identity-choices"});
  const search = h("input", {type:"search", id:"id-search", ariaLabel:"Search the checklist",
    placeholder:"Search player or #number", autocomplete:"off"});
  search.oninput = () => searchIdentities(search.value.trim(), choices);
  const edit = centerButton("Edit details", () => editIdentity(data.candidates[0] || data.fields));
  const actions = idReview.actions = h("div", {className:"center-actions"});
  identityActions(actions, data);
  const later = data.status === "later";
  const defer = centerButton(later ? "Return to list" : "Review later", () => identityDecision(later ? "resume" : "later"));
  defer.dataset.decision = "defer";
  $("identity-nav").append(defer);
  const checked = h("input", {type:"checkbox", checked:false});
  checked.onchange = () => {
    idReview.checkedPair = checked.checked;
    for (const button of identityDialog.querySelectorAll('[data-decision="confirm"]'))
      button.disabled = !checked.checked;
  };
  const controls = h("section", {className:"identity-controls"},
    h("div", {className:"identity-label"}, h("h3", {}, "Checklist matches"), edit),
    data.warning && h("div", {className:"identity-warning"}, data.warning,
      data.check_pair && state.scan_repairs && centerButton("Compare and repair scans", () => openRepairs(card.card_id)),
      data.check_pair && h("label", {className:"identity-pair"}, checked, "I verified these scans belong to one card.")),
    search, choices, h("div", {id:"id-editor"}), actions,
    h("small", {className:"id-shortcuts"}, "1–4 confirm · ← → move · E edit · L review later · / search"));
  $("identity-body").replaceChildren(h("div", {className:"identity-layout"}, metadata, controls));
  renderCandidates(choices, data.candidates);
  identityProgress();
}

function renderCandidates(host, candidates) {
  idReview.choices = candidates;
  const rows = candidates.map((c,i) => {
    const name = nice(c.player), set = identitySet(c);
    const pick = centerButton("Confirm", () => identityDecision("confirm", c), i === 0 ? "primary" : "");
    pick.dataset.decision = "confirm";
    pick.disabled = !!idReview.data.check_pair && !idReview.checkedPair;
    pick.setAttribute("aria-label", "Confirm " + name + ", " + set);
    const key = i < 4 ? h("kbd", {}, String(i + 1)) : null;
    return h("article", {className:"identity-choice"}, h("div", {},
      h("strong", {}, key, name), h("span", {}, set + (c.ungraded ? " · " + money(c.ungraded) : "")),
      h("small", {}, c.reasons.filter(s => s !== "Reader suggestion" || c.reasons.length === 1).join(" · "))),
      h("div", {className:"id-pick"}, pick, centerButton("Edit", () => editIdentity(c), "ghost")));
  });
  host.replaceChildren(...(rows.length ? rows : [centerText("No matches. Try a surname or #number, or enter the card details.")]));
}
async function searchIdentities(query, host) {
  const serial = ++idReview.serial, data = idReview.data;
  clearTimeout(idReview.timer);
  if (!query) return renderCandidates(host, data.candidates);
  idReview.choices = [];
  host.replaceChildren(centerText("Searching the checklist…"));
  idReview.timer = setTimeout(async () => {
    try {
      const result = await api("/api/identities?card_id=" + encodeURIComponent(data.card_id) + "&q=" + encodeURIComponent(query));
      if (serial !== idReview.serial || !identityDialog.open) return;
      if (result.version !== data.version) throw new Error("This card changed. Reload before confirming.");
      renderCandidates(host, result.candidates);
    } catch (error) {
      if (serial === idReview.serial) host.replaceChildren(centerText(error.message), centerButton("Reload", reloadIdentity));
    }
  }, 180);
}
function editIdentity(fields) {
  if (idReview.writing) return;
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
    identityDecision("confirm", Object.fromEntries(identityFields.map(k => [k, inputs[k].value.trim()])));
  };
  const save = h("button", {type:"submit", className:"small primary",
    disabled:!!idReview.data.check_pair && !idReview.checkedPair}, "Save & continue");
  save.dataset.decision = "confirm";
  form.append(h("div", {className:"center-actions"}, save,
    centerButton("Cancel", () => {
      idReview.editing = false;
      $("id-editor").replaceChildren();
      $("identity-choices").hidden = $("id-search").hidden = false;
    })));
  $("identity-choices").hidden = $("id-search").hidden = true;
  $("id-editor").replaceChildren(form);
  inputs.player.focus();
  form.scrollIntoView({block:"nearest"});
}

async function identityDecision(action, fields) {
  const data = idReview.data;
  if (!data || idReview.writing || secondClick) return;
  if (action === "confirm" && data.check_pair && !idReview.checkedPair) {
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
    const result = await api("/api/identities/decide", {card_id:data.card_id, version:data.version, action,
      checked_pair:action === "confirm" && data.check_pair && idReview.checkedPair || undefined,
      fields:fields && Object.fromEntries(identityFields.map(k => [k,fields[k]]))});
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
    identityMessage((saved ? "Saved. Reload the library to continue. " : "") + error.message);
    $("identity-message").append(centerButton("Reload", reloadIdentity));
  } finally {
    idReview.writing = false;
    for (const control of controls) control.disabled = false;
    if (identityDialog.open) identityProgress();
  }
}

async function readIdentities(scope) {
  if (identityQueue().external_reader === false || busy("work") || idReview.writing) return;
  idReview.writing = true;
  try {
    const job = await api("/api/identities/read", scope);
    idReview.readJob = job.number;
    identityMessage("Reading scans for review. Saved identities stay as they are.");
    trackJob(job);
  } catch (error) { identityMessage(error.message); }
  finally { idReview.writing = false; identityProgress(); }
}

identityDialog.onkeydown = event => {
  if (idReview.writing || event.altKey || event.ctrlKey || event.metaKey || event.repeat || event.isComposing ||
      $("lightbox").open || /^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName) || !idReview.data || idReview.editing) return;
  const key = event.key.toLowerCase();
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
  idReview.data = idReview.actions = null;
};
$("tool-identities").onclick = () => openIdentities();
$("identity-close").onclick = () => identityDialog.close();
