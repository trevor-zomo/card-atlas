// Only an explicit confirmation changes a card. Loading, searching and reading create no inventory entries.
const identityDialog = $("identity-review");
const idReview = {box:"", filter:"active", card:"", serial:0, data:null, writing:false, editing:false,
  choices:[], timer:null, readJob:null, library:null, checkedPair:false, only:""};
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

function identityEntry() {
  const queue = identityQueue(), left = queue.items.length, unread = queue.items.filter(i => i.status === "waiting").length;
  const check = queue.items.filter(i => i.status === "review").length;
  const hint = [cardsOf(left) + " to review", unread ? unread + " unread" :
    check ? "Check details on " + check : queue.confirmed ? queue.confirmed + " confirmed" : "Compare both sides"].join(" · ");
  const icon = svgEl("svg", {viewBox:"0 0 24 24", fill:"none", stroke:"currentColor", "stroke-width":"1.8",
    "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":"true"});
  icon.append(svgEl("path", {d:"M12 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v5M7 8h8M7 12h3m8.8 6.8L22 22"}));
  icon.append(svgEl("circle", {cx:"16", cy:"16", r:"4"}));
  return h("button", {type:"button", className:"center-entry", onclick:() => openIdentities()},
    h("span", {className:"center-icon"}, icon), h("span", {}, h("strong", {}, "Identify cards"), h("small", {}, hint)),
    h("span", {ariaHidden:"true"}, "›"));
}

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
function identityProgress() {
  const {items, confirmed} = identityQueue(), total = items.length + confirmed;
  const job = lanes.work, running = busy("work") && job.kind === "identities";
  const reading = running && job.total ? "Reading " + job.done + " of " + job.total : "Reading cards…";
  // (made once and then changed in place: Stop is still there when the press on it ends, and keeps the keyboard)
  const box = $("identity-progress");
  if (!box.children.length)
    box.append(h("span"), h("progress"), centerButton("Stop", () => run("/api/cancel", {lane:"work"})));
  const [words, bar, stop] = box.children;
  words.textContent = running ? reading : confirmed + " confirmed · " + items.length + " left";
  Object.assign(bar, {max:running ? job.total || 1 : total || 1, value:running ? job.done || 0 : confirmed,
    ariaLabel:running ? "Cards read" : "Identities confirmed"});
  stop.hidden = !running || !job.cancellable;
  if (stop.hidden) stop.blur();
  if (idReview.readJob && !running && job?.number === idReview.readJob) {
    idReview.readJob = null;
    identityMessage(job.problem || job.message);
  }
  for (const button of identityDialog.querySelectorAll("[data-read]"))
    button.disabled = busy("work") || idReview.writing || disconnected();
  if (!idReview.writing) holdFocus(identityDialog);
}
function identityFilters() {
  const cards = centerCards();
  const batches = [...new Set(identityQueue().items.map(i => cards.get(i.card_id)?.batch).filter(Boolean))].sort();
  if (idReview.box && !batches.includes(idReview.box)) idReview.box = "";
  const select = (label, key, options) => {
    const el = h("select", {ariaLabel:label}, options.map(([value,name]) => h("option", {value}, name)));
    el.value = idReview[key];
    el.onchange = () => {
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
  const read = centerButton("Read " + waiting + " missing", () => readIdentities({batch:idReview.box}), "primary");
  read.dataset.read = "batch";
  $("identity-filters").replaceChildren(select("Box", "box", [["","All boxes"], ...batches.map(s => [s,s])]),
    select("Review list", "filter", [["active","To review (" + (here.length - later) + ")"],
      ["waiting","Unread (" + waiting + ")"], ["suggested","Suggestions (" + suggested + ")"],
      ["review","Check details (" + check + ")"],
      ["pairs","Conflicts (" + pairs + ")"],
      ["later","Later (" + later + ")"]]), waiting ? read : "");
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
    Object.assign(idReview, {library:identityKey(), box:"", filter:"active", card:lastIdentity()});
  if (filter) Object.assign(idReview, {box:"", filter, card:preferred});
  if (!identityItems().length && identityQueue().items.length) {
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
  Object.assign(idReview, {data:null, choices:[], editing:false, checkedPair:false});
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
  const actions = h("div", {className:"center-actions"});
  if (state.scan_repairs && !data.check_pair)
    actions.append(centerButton("Repair scans", () => openRepairs(card.card_id)));
  if (data.can_read && data.status !== "later") {
    const read = centerButton(data.read ? "Read again" : "Read this card", () => readIdentities({card_id:data.card_id}));
    read.dataset.read = "single";
    actions.append(read);
  }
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
  if (busy("work") || idReview.writing) return;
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
  idReview.data = null;
};
$("tool-identities").onclick = () => openIdentities();
$("identity-close").onclick = () => identityDialog.close();
