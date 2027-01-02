type ModelReadScope = {card_id: string; batch?: never} | {batch: string; card_id?: never};
function mapIdentityFields<T>(value: (key: keyof Printing) => T): Record<keyof Printing, T> {
  return {year:value("year"), brand:value("brand"), card_number:value("card_number"), player:value("player")};
}

function refreshIdentities() {
  $("tool-identities").hidden = !state.identity_queue;
  if (!identityDialog.open || idReview.writing) return;
  const current = identityItems().find(i => i.card_id === idReview.card);
  const changed = !current || (idReview.data && !currentIdentity(idReview.data, current));
  if (idReview.editing && changed) {
    idReview.pair?.sync();
    for (const button of identityDialog.querySelectorAll<HTMLButtonElement>('[data-decision="confirm"]')) button.disabled = true;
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

function moveIdentity(delta: number) {
  if (idReview.writing) return;
  const items = identityItems(), index = items.findIndex(i => i.card_id === idReview.card);
  const next = items[index + delta];
  if (!next) return;
  identityMessage();
  showIdentity(next.card_id);
}

async function showIdentity(preferred = "") {
  const serial = ++idReview.serial;
  if (idReview.timer !== null) clearTimeout(idReview.timer);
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
    const data: IdentityDetails = await api("/api/identities?card_id=" + encodeURIComponent(item.card_id));
    if (serial !== idReview.serial || !identityDialog.open) return;
    if (!card || data.version !== item.version || !currentIdentity(data))
      throw new Error("The card changed. Reload to see both current scans.");
    idReview.data = data;
    renderIdentity(card, data);
  } catch (error) {
    if (serial !== idReview.serial) return;
    host.replaceChildren(centerText(errorMessage(error)), centerButton("Reload", reloadIdentity));
  }
}

async function reloadIdentity() {
  idReview.editing = false;
  try { await refresh(); await showIdentity(idReview.card); }
  catch (error) { identityMessage(errorMessage(error)); }
}

function identityImage(card: CardView, side: ScanFace, angle: number) {
  const label = nice(side);
  if (!card[`${side}_file`]) return h("div", {className:"identity-face"}, "No " + side);
  const picture = h("img", {src:imageUrl(card, side, 960), alt:label + " of " + card.card_id});
  picture.style.rotate = angle + "deg";
  if (angle % 180) picture.className = "sideways";
  const title = label + " · " + card.card_id;
  return h("figure", {}, h("button", {type:"button", className:"identity-face", ariaLabel:"Enlarge " + title,
    onclick:() => openLightbox(imageUrl(card, side), title, "", "", angle)}, picture), h("figcaption", {}, label));
}

function identityActions(actions: HTMLElement, data: IdentityDetails) {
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
function identityPair(photos: HTMLElement, data: IdentityDetails) {
  const images = [...photos.querySelectorAll("img")], sources = images.map(image => image.src);
  const checked = h("input", {type:"checkbox", checked:false, disabled:true});
  const note = h("small", {role:"status"});
  let decoded = false, failed = false;
  const pair: NonNullable<IdentityReviewState["pair"]> = {verified:false, sync};
  idReview.pair = pair;
  function sync(change = false): boolean {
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
    for (const button of identityDialog.querySelectorAll<HTMLButtonElement>('[data-decision="confirm"]'))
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

function renderIdentity(card: CardView, data: IdentityDetails) {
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

function renderCandidates(host: HTMLElement, candidates: IdentityCandidate[]) {
  const data = idReview.data;
  if (!data) return;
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
async function searchIdentities(query: string, host: HTMLElement, data = idReview.data) {
  if (!data || data !== idReview.data || !identityDialog.open) return;
  // A query supersedes older search results without cancelling the actions
  // for this selection. Changing cards still invalidates both.
  const serial = idReview.serial, search = ++idReview.search;
  const current = () => serial === idReview.serial && search === idReview.search &&
    data === idReview.data && identityDialog.open;
  if (idReview.timer !== null) clearTimeout(idReview.timer);
  if (!query) return renderCandidates(host, data.candidates);
  idReview.choices = [];
  host.replaceChildren(centerText("Searching the checklist…"));
  idReview.timer = setTimeout(async () => {
    try {
      const result: IdentityDetails = await api("/api/identities?card_id=" + encodeURIComponent(data.card_id) + "&q=" + encodeURIComponent(query));
      if (!current()) return;
      if (result.version !== data.version || !currentIdentity(result) || !currentIdentity(data)) {
        idReview.source = null;
        idReview.pair?.sync();
        throw new Error("This card changed. Reload before confirming.");
      }
      renderCandidates(host, result.candidates);
    } catch (error) {
      if (!current()) return;
      if (errorStatus(error) === 409) {
        idReview.source = null;
        idReview.pair?.sync();
      }
      host.replaceChildren(centerText(errorMessage(error)), centerButton("Reload", reloadIdentity));
    }
  }, 180);
}
function editIdentity(fields: Printing, data = idReview.data) {
  if (!data || sharedScan(data) || idReview.writing || data !== idReview.data || !identityDialog.open) return;
  idReview.editing = true;
  const form = h("form", {className:"identity-editor"}, h("h3", {}, "Card details"));
  const names = {year:"Year", brand:"Maker or set", card_number:"Number", player:"Player or title"};
  const inputs = mapIdentityFields(key => {
    const input = h("input", {type:"text", value:fields[key] || "", required:true, autocomplete:"off"});
    if (key === "year") { input.inputMode = "numeric"; input.maxLength = 4; }
    form.append(h("label", {}, names[key], input));
    return input;
  });
  form.onsubmit = e => {
    e.preventDefault();
    identityDecision("confirm", mapIdentityFields(k => inputs[k].value.trim()), data);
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

async function identityDecision(action: "later" | "resume" | "confirm", fields?: Printing | null, data = idReview.data) {
  if (!data || sharedScan(data) || data !== idReview.data || !identityDialog.open || idReview.writing || secondClick) return;
  if (!currentIdentity(data) || disconnected()) {
    idReview.pair?.sync();
    identityMessage("Reload to check the current scans before saving.");
    return;
  }
  if (action === "confirm" && !fields) return;
  if (action === "confirm" && data.check_pair && !idReview.pair?.sync()) {
    identityMessage("Check both sides of the physical card, or choose Review later.");
    return;
  }
  const items = identityItems(), index = items.findIndex(i => i.card_id === data.card_id);
  const next = items[index + 1] || items[index - 1];
  idReview.writing = true;
  const turn = ++idReview.serial;
  if (idReview.timer !== null) clearTimeout(idReview.timer);
  const controls = Array.from(identityDialog.querySelectorAll<HTMLButtonElement | HTMLInputElement | HTMLSelectElement>("button, input, select")).filter(c => !c.disabled);
  for (const button of controls) button.disabled = true;
  identityMessage("Saving…");
  let saved = false;
  try {
    const decision = {card_id:data.card_id, version:data.version, action,
      checked_pair:action === "confirm" && data.check_pair && idReview.pair?.verified || undefined,
      fields:fields && mapIdentityFields(k => fields[k])};
    // Reauthenticating must not resubmit a physical pair approval without its photos.
    const path = "/api/identities/decide";
    const result: {activity_id?: string; price?: string} = decision.checked_pair ? await requestJSON(path, {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(decision)}) : await api(path, decision);
    saved = true;
    if (action === "confirm") clearIdentityDraft(data.card_id);
    refreshPending = true;
    await refresh();
    if (turn !== idReview.serial || !identityDialog.open) return;
    const message = action === "confirm" && fields ? nice(fields.player) + " confirmed" +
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
    const undoID = result.activity_id;
    if (undoID) {
      const undo = centerButton("Undo", async () => {
        if (idReview.writing) return;
        idReview.writing = true;
        undo.disabled = true;
        try {
          await reverseChange(undoID);
          idReview.writing = false;
          if (!identityDialog.open) return;
          identityMessage("Decision undone. Previous details and prices restored.");
          await showIdentity(data.card_id);
        } catch (error) { identityMessage(errorMessage(error)); }
        finally { idReview.writing = false; }
      });
      $("identity-message").append(undo);
    }
    await showIdentity(next?.card_id);
  } catch (error) {
    if (turn !== idReview.serial || !identityDialog.open) return;
    if (saved || errorStatus(error) === 409 || errorStatus(error) === 401) idReview.source = null;
    identityMessage((saved ? "Saved. Reload the library to continue. " : "") + errorMessage(error));
    $("identity-message").append(centerButton("Reload", reloadIdentity));
  } finally {
    idReview.writing = false;
    for (const control of controls) control.disabled = false;
    if (identityDialog.open) identityProgress();
  }
}

function modelReadAction(scope: ModelReadScope, data?: IdentityDetails) {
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

async function readIdentities(scope: ModelReadScope) {
  if (identityQueue().external_reader === false || busy("work") || idReview.writing) return;
  idReview.writing = true;
  try {
    const job: WorkerJob = await api("/api/identities/read", scope);
    idReview.readJob = job;
    identityMessage("Reading scans for review. Saved identities stay as they are.");
    trackJob(job);
  } catch (error) { identityMessage(errorMessage(error)); }
  finally { idReview.writing = false; identityProgress(); }
}

identityDialog.onkeydown = event => {
  if (idReview.writing || event.altKey || event.ctrlKey || event.metaKey || event.repeat || event.isComposing ||
      $("lightbox").open || /^(INPUT|SELECT|TEXTAREA)$/.test((event.target as HTMLElement).tagName) || !idReview.data || idReview.editing) return;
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
  if (idReview.timer !== null) clearTimeout(idReview.timer);
  idReview.data = idReview.actions = idReview.pair = idReview.source = idReview.notice = null;
};
$("tool-identities").onclick = () => openIdentities();
$("identity-close").onclick = () => identityDialog.close();
