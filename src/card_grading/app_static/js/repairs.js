// Quality warnings are advisory. A capture stays outside the library until the user decides.
function captureIssues(issues) {
  return h("ul", {className:"capture-issues"}, issues.map(issue =>
    h("li", {}, collectionIcon("warning"), h("div", {},
      h("strong", {}, [nice(issue.side), issue.title].filter(Boolean).join(" · ")),
      h("p", {}, captureAdvice(issue.advice))))));
}

function chooseRepairPhoto(onFile, camera = false) {
  const picker = h("input", {type:"file", accept:"image/jpeg,image/png"});
  if (camera) picker.setAttribute("capture", "environment");
  picker.onchange = () => {
    if (picker.files?.length) onFile(picker.files[0]);
  };
  picker.click();
}

function showPhotoCheck(items) {
  const host = $("photo-checks"), selection = photos;
  host.hidden = false;
  host.replaceChildren(h("h3", {}, "Check before adding"),
    centerText("You can replace a photo or keep the selection as it is."));
  for (const item of items) {
    const index = item.index - 1, controls = h("div", {className:"repair-controls"});
    const duplicate = item.issues.find(issue => issue.card_id && centerCards().has(issue.card_id));
    if (duplicate) controls.append(centerButton("View " + duplicate.card_id, () =>
      openDetail(duplicate.card_id, [duplicate.card_id])));
    for (const side of ["front", "back"]) {
      if (!selection[index]?.[side]) continue;
      controls.append(centerButton("Replace " + side, () => chooseRepairPhoto(file => {
        if (!submitting && selection === photos)
          setPhotos(photos.map((card, i) => index === i ? {...card, [side]:file} : card));
      })));
    }
    host.append(h("section", {className:"flagged-card"}, h("strong", {}, "Card " + item.index),
      captureIssues(item.issues), controls));
  }
  host.scrollIntoView({block:"nearest"});
}

const loadDialog = $("load-review");
let reviewedLoad = "", decidingLoad = false;
function watchLoadCheck(job) {
  const review = job?.quality_review;
  if (!review) {
    if (loadDialog.open) loadDialog.close();
    reviewedLoad = "";
  } else if (review.token !== reviewedLoad && !decidingLoad) {
    reviewedLoad = review.token;
    showLoadCheck(review);
  }
}

function showLoadCheck(review) {
  if (!review || decidingLoad || lanes.scan?.quality_review?.token !== review.token) return;
  const body = $("load-body"), actions = $("load-actions");
  const tip = lanes.scan.kind === "scan" || lanes.scan.load_id ?
    "If you stop, check Saved scans for any pages. Use those files only. Do not reload." :
    "If you stop, your original files stay in place.";
  const status = h("p", {className:"center-note", role:"status"});
  const target = review.rescan_target ? "Second look for " + review.rescan_target + ". " : "";
  body.replaceChildren(h("h3", {}, review.items.length + " of " + cardsOf(review.total) + " flagged"),
    centerText(target + "This load is paused. Check the positions below against your stack. " + tip),
    ...review.items.map(item => h("section", {className:"flagged-card"}, h("strong", {}, "Card " + item.index),
      captureIssues(item.issues))), status);
  const decide = async action => {
    if (decidingLoad) return;
    decidingLoad = true;
    keep.disabled = stop.disabled = $("load-close").disabled = true;
    try {
      await api("/api/capture/decision", {token:review.token, action});
      loadDialog.close();
    } catch (error) {
      status.textContent = error.message;
      status.scrollIntoView({block:"nearest"});
    } finally {
      keep.disabled = stop.disabled = $("load-close").disabled = decidingLoad = false;
    }
  };
  const save = review.total === 1 ? "Save rescan" : "Save " + review.total + " rescans";
  const keep = centerButton(review.second_look ? save : "Add " + cardsOf(review.total), () => decide("keep"), "primary");
  const stop = centerButton("Stop before adding", () => decide("stop"));
  actions.replaceChildren(stop, keep);
  if (!loadDialog.open) loadDialog.showModal();
  body.scrollTop = 0;
}
$("load-close").onclick = () => loadDialog.close();
loadDialog.oncancel = e => { if (decidingLoad) e.preventDefault(); };

// Show original reads as evidence, never as permission to move a scan.
const repairDialog = $("repair-dialog"), repairBody = $("repair-body");
const repairState = {version:0, kind:"", writing:false, selection:[]};
let repairPhotoUrl = "";
function releaseRepairPhoto() {
  if (repairPhotoUrl) URL.revokeObjectURL(repairPhotoUrl);
  repairPhotoUrl = "";
}
function repairQueue(kind) {
  const later = new Set(identityQueue().items.filter(i => i.status === "later").map(i => i.card_id));
  return (state.scan_repairs || []).filter(item => !kind ||
    (kind === "pair" ? item.kind === "pair" && !later.has(item.card_id) : item.kind !== "pair"));
}
function openRepairs(cardId = "", kind = "") {
  if (repairState.writing) return;
  repairState.kind = kind;
  repairState.selection = (cleanupDialog.open || inboxDialog.open || storageFlow.page === "hand" && storageDialog.open) && cardId ? [cardId] : repairQueue(kind).map(i => i.card_id);
  if (!repairDialog.open) repairDialog.showModal();
  if (cardId) return showRepair(cardId);
  repairList();
}
function repairPage(title) {
  releaseRepairPhoto();
  $("repair-title").textContent = title;
  collectionNote("repair-note");
  repairBody.scrollTop = 0;
  return ++repairState.version;
}
function repairList() {
  repairPage("Scan repair");
  const cards = centerCards(), queue = repairQueue(""), reasons = new Map(queue.map(i => [i.card_id,i.reason]));
  const field = h("input", {type:"search", placeholder:"Find any original by name or card ID", ariaLabel:"Find an original card"});
  const matches = h("div", {className:"repair-results"});
  const list = () => {
    const term = field.value.toLowerCase().trim();
    const results = term ? state.cards.filter(card => !isRescan(card) &&
      (centerCardLabel(card) + " " + (card.card_number || "")).toLowerCase().includes(term)) :
      queue.map(i => cards.get(i.card_id)).filter(Boolean);
    repairState.selection = results.map(c => c.card_id);
    matches.replaceChildren();
    if (!results.length) {
      matches.append(h("div", {className:"collection-empty"}, collectionIcon(term ? "search" : "check"),
        h("h3", {}, term ? "No matching cards" : "No scans waiting"),
        centerText(term ? "Try the box name or card ID." : "Search above to replace one side of a card.")));
    }
    const more = start => {
      for (const card of results.slice(start, start + 30)) {
        const name = nice(card.player) || card.card_id;
        const context = [card.player && card.card_id, reasons.get(card.card_id) || "Compare or replace a scan"];
        matches.append(h("button", {className:"change-row", type:"button", onclick:() => showRepair(card.card_id)},
          card.front_file ? h("img", {alt:"", src:imageUrl(card,"front",128), loading:"lazy"}) : collectionIcon("scan"),
          h("span", {className:"change-copy"}, h("strong", {}, name),
            h("small", {}, context.filter(Boolean).join(" · "))), collectionIcon("next")));
      }
      if (start + 30 < results.length) {
        const next = centerButton("Show more", () => { next.remove(); more(start + 30); });
        matches.append(next);
      }
    };
    more(0);
  };
  field.oninput = list;
  repairBody.replaceChildren(field, centerText("Compare both sides, exchange scans within one load or replace a single photo."), matches);
  list();
}

// A current repair version must always be displayed with the faces that produced it.
function repairImages(entry) {
  if (entry.front_file === undefined) return centerCards().get(entry.card_id); // Older servers.
  return {...entry, image_revision: entry.image_revision || entry.version};
}

// The protected flag comes from the exact row in the versioned repair
// response. An inherited warning in the main card list is not sufficient.
function reviewReplacement(entry, target, side, file, preview) {
  if (file.size > 37000000) return collectionNote("repair-note", "Choose a photo under 37 MB.");
  const version = repairPage("Check replacement");
  const library = state.home?.source?.key, root = state.library;
  const current = () => version === repairState.version && repairDialog.open;
  const unchanged = () => root === state.library && library === state.home?.source?.key;
  const back = centerButton("Back to scans", () => showRepair(entry.card_id));
  const covered = target.protected === true;
  const choose = centerButton(covered ? "Preview with grading paused" : "Preview loose paper", async () => {
    if (!current() || choose.disabled) return;
    if (!unchanged()) return collectionNote("repair-note", "The library changed. Open Scan repair again.");
    choose.disabled = true;
    try {
      const photo = await readPhoto(file);
      if (!current()) return;
      if (!unchanged()) return collectionNote("repair-note", "The library changed. Open Scan repair again.");
      await preview(photo);
    } catch (error) {
      if (current()) {
        choose.disabled = false;
        collectionNote("repair-note", error.message);
      }
    }
  }, covered ? "primary" : "");
  const controls = h("div", {className:"repair-controls"}, choose);
  if (!covered) controls.append(centerButton("Protected or unsure", () => {
    if (!current()) return;
    repairPage("Keep this photo protected");
    repairBody.replaceChildren(back, centerText("No photo was sent. Open " + target.card_id +
      " and choose Mark as protected before replacing an image. Then return to Scan repair." +
      (target.protected === false ? "" : " Update the library server if the protection mark is missing.") +
      " Keep sleeves and holders out of the feeder."));
    back.focus();
  }));
  repairPhotoUrl = URL.createObjectURL(file);
  repairBody.replaceChildren(back, h("h3", {}, target.card_id + " · " + nice(side)),
    h("div", {className:"repair-face"}, h("img", {src:repairPhotoUrl, alt:"New " + side + " photo"})),
    centerText(covered ? "This card is marked as protected. Automatic grading stays paused." :
      "Choose loose paper only if this photo shows the uncovered card. A sleeve or holder can hide the edge."),
    controls);
  back.focus();
}

function repairFace(entry, side, options = {}) {
  const {source = entry, replacement = "", compact = false, proposed = false} = options;
  const card = repairImages(source), angle = replacement ? 0 : source[side + "_rotation"] || 0;
  const label = nice(side), title = label + " · " + entry.card_id;
  const name = replacement ? "New photo" : nice(source[side + "_name"]);
  const src = replacement || (card?.[side + "_file"] && imageUrl(card,side,compact ? 260 : 960));
  const changed = !!replacement || source !== entry;
  const face = src ? h("button", {type:"button", className:"repair-face", ariaLabel:"Enlarge " + title,
    onclick:() => openLightbox(replacement || imageUrl(card,side), title, "", "", angle)},
    h("img", {alt:title, className:angle % 180 ? "sideways" : "", style:"rotate:" + angle + "deg", src})) :
    h("div", {className:"repair-face"}, "No " + side);
  const figure = h("figure", {className:changed ? "changed-face" : ""}, face,
    h("figcaption", {}, h("b", {}, label), name && h("span", {}, !replacement && !compact ? "Read as " + name : name),
      proposed && h("small", {}, changed ? replacement ? "Replacement" : "From " + source.card_id : "Unchanged")));
  if (!compact && !proposed && !options.readOnly &&
      (!sharedScan(entry) || (entry.shared_image === true && entry.shared_retake === side))) {
    const serial = repairState.version;
    const replace = camera => chooseRepairPhoto(file => {
      if (serial !== repairState.version || !repairDialog.open) return;
      reviewReplacement(entry, entry, side, file, photo => previewRepair(entry, side, null, photo));
    }, camera);
    const mobile = window.matchMedia?.("(pointer: coarse)")?.matches;
    figure.append(h("div", {className:"repair-controls"},
      mobile && centerButton("Retake " + side, () => replace(true)),
      centerButton(mobile ? "Choose photo" : (src ? "Replace " : "Add ") + side, () => replace(false))));
  }
  return figure;
}
function repairNav(cardId) {
  if (inboxDialog.open) return centerButton("Back to review", () => repairDialog.close());
  if (cleanupDialog.open) return centerButton("Back to cleanup", () => repairDialog.close());
  const ids = repairState.selection, index = ids.indexOf(cardId);
  const nav = h("div", {className:"repair-nav"}, centerButton("All scans", () => openRepairs()));
  if (index >= 0 && ids.length > 1) {
    const prev = centerButton("Previous", () => showRepair(ids[index-1]));
    const next = centerButton("Next", () => showRepair(ids[index+1]));
    prev.disabled = !index;
    next.disabled = index + 1 === ids.length;
    nav.append(prev, h("small", {}, (index+1) + " of " + ids.length), next);
  }
  return nav;
}
function repairHeadline(entry) {
  return h("div", {className:"repair-heading"}, h("h3", {}, entry.card_id),
    h("span", {}, entry.total ? "Card " + entry.place + " of " + entry.total + " in load" : unverifiedStack));
}
function repairIdentityButton(id, multiple = false) {
  const item = identityQueue().items.find(i => i.card_id === id);
  if (!item || sharedScan(item)) return null;
  return centerButton(multiple ? "Review " + id : "Review identity", () => {
    repairDialog.close();
    openIdentities(item.status === "later" ? "later" : "active", id);
  });
}
async function showRepair(cardId, around = "") {
  const version = repairPage("Scan repair");
  const nav = repairNav(cardId);
  repairBody.replaceChildren(nav, centerText("Loading scans…"));
  try {
    const data = await api("/api/repairs?card_id=" + encodeURIComponent(cardId) +
      (around ? "&around=" + encodeURIComponent(around) : ""));
    if (!repairDialog.open || version !== repairState.version) return;
    const entry = data.card;
    const issues = data.issues.slice().sort((a,b) => Number(b.code === "pair") - Number(a.code === "pair"));
    const identity = repairIdentityButton(cardId);
    repairBody.replaceChildren(nav, repairHeadline(entry),
      h("div", {className:"repair-pair"}, repairFace(entry,"front"), repairFace(entry,"back")));
    // Repair responses can be newer than the open library. Only attach
    // evidence to the same pair, never to neighbors or a proposed swap.
    const card = centerCards().get(entry.card_id);
    if (card && ["front_file", "back_file", "image_revision"].every(key => (card[key] || "") === (entry[key] || ""))) {
      const summary = scanBacking(card);
      if (summary) repairBody.append(summary);
      else if (card.protection || card.grade_review?.action === "verify") {
        const originals = originalButtons(card);
        if (originals.length) repairBody.append(h("div", {className:"original-actions"}, originals));
      }
    }
    if (entry.shared_faces) repairBody.append(h("strong", {}, entry.shared_faces));
    if (issues.length) repairBody.append(captureIssues(issues));
    if (data.suggestion) repairBody.append(repairSuggestion(entry,data.suggestion));
    if (data.can_dismiss) {
      repairBody.append(centerText("Happy with the photos? Dismiss the quality reminder. Pairing and missing-side checks stay open."),
        centerButton("Dismiss quality reminder", () =>
          applyRepair({card_id:cardId, version:entry.version}, null, true)));
    }
    if (entry.manual) repairBody.append(centerText("Your manually saved identity will be kept."));
    if (identity && !sharedScan(entry)) repairBody.append(h("div", {className:"repair-controls"}, identity));
    if (data.neighbors.length) {
      const header = h("div", {className:"repair-heading"}, h("h3", {}, "Nearby scans"),
        h("div", {className:"repair-controls"},
          data.previous && centerButton("Earlier", () => showRepair(cardId, data.previous)),
          data.next && centerButton("Later", () => showRepair(cardId, data.next))));
      repairBody.append(header, centerText("Compare names and numbers with both physical cards. Tap any image to enlarge it."));
      const grid = h("div", {className:"neighbor-grid"});
      for (const other of data.neighbors) {
        const actions = h("div", {className:"repair-controls"});
        for (const side of ["front","back"]) {
          const change = centerButton("Exchange " + side + "s", () => previewRepair(entry, side, other));
          change.disabled = sharedScan(entry) || sharedScan(other) ||
            !repairImages(entry)?.[side + "_file"] || !repairImages(other)?.[side + "_file"];
          actions.append(change);
        }
        grid.append(h("section", {className:"neighbor"}, h("strong", {}, other.card_id + " · " + (other.total ? other.place : "?")),
          h("div", {className:"repair-pair"}, repairFace(other,"front",{compact:true}),
            repairFace(other,"back",{compact:true})), actions));
      }
      repairBody.append(grid);
      if (around) header.scrollIntoView({block:"start"});
    }
  } catch (error) {
    if (version === repairState.version)
      repairBody.replaceChildren(nav, centerText(error.message), centerButton("Reload", () => showRepair(cardId)));
  }
}
function repairSuggestion(entry, plan) {
  const area = h("section",{className:"repair-suggestion"}, h("h3",{},plan.title),centerText(plan.reason));
  if (!plan.moves.length) return area;
  const version = repairState.version;
  const choose = camera => chooseRepairPhoto(file => {
    if (version !== repairState.version || !repairDialog.open) return;
    const target = plan.moves.find(m => m.target_id === plan.missing_id && !m.source_id)?.target;
    if (!target || target.card_id !== plan.missing_id)
      return collectionNote("repair-note", "The missing back changed. Reload the proposed pairs.");
    reviewReplacement(entry, target, "back", file, photo => previewShift(entry, plan, photo));
  }, camera);
  if (plan.missing_id) {
    area.append(centerText("Photograph the back of " + plan.missing_id + " before previewing the change."),
      h("div",{className:"repair-controls"},window.matchMedia?.("(pointer: coarse)")?.matches &&
        centerButton("Retake back", () => choose(true),"primary"),centerButton("Choose back photo",() => choose(false))));
  } else area.append(centerButton("Preview repair",() => previewShift(entry,plan),"primary"));
  return area;
}
// A failed fetch must not let an empty image stand in for a visual comparison.
async function checkRepairImages(panel, box, required) {
  box.disabled = true;
  const images = [...panel.querySelectorAll("img")];
  try {
    if (images.length < required) throw Error("Missing scan");
    await Promise.all(images.map(image => image.decode()));
    box.disabled = false;
  } catch {
    panel.append(centerText("A scan could not be displayed. Go back to scans and reopen this preview."));
  }
}
async function previewShift(entry, plan, photo) {
  const version = repairPage("Compare scan pairs");
  const change = {card_id:entry.card_id, version:entry.version, side:"back", plan:plan.key,
    library_key:state.home.source.key,...(photo ? {photo} : {})};
  const back = centerButton("Back to scans",() => showRepair(entry.card_id));
  repairBody.replaceChildren(back,centerText("Checking all proposed pairs…"));
  try {
    const result = await api("/api/repairs/preview",change);
    if (version !== repairState.version || !repairDialog.open) return;
    const checked = new Set(), ids = plan.moves.map(m => m.target_id);
    const save = centerButton("Save " + ids.length + " pairs",() => {
      if (checked.size === ids.length) applyRepair({...change,checked_ids:ids}, result.preview);
    },"primary");
    save.disabled = true;
    const progress = h("span",{role:"status"},"0 of " + ids.length + " checked");
    const scans = new Map(plan.moves.map(m => [m.target_id,m.target])), loading = [];
    repairBody.replaceChildren(back,h("h3",{},plan.title),centerText(plan.reason));
    if (plan.displaced_id) repairBody.append(h("div",{className:"grade-advice"},
      "The current back at " + plan.displaced_id + " will leave this load. The original will be kept for Undo."));
    for (const move of plan.moves) {
      const target = move.target, source = scans.get(move.source_id);
      const proposed = source ? {source} : {replacement:"data:image/jpeg;base64," + result.thumbnail};
      const check = h("input",{type:"checkbox",onchange:() => {
        if (check.checked) checked.add(move.target_id); else checked.delete(move.target_id);
        progress.textContent = checked.size + " of " + ids.length + " checked";
        save.disabled = checked.size !== ids.length;
      }});
      const side = (name,face) => h("div",{},h("strong",{},name),face);
      const panel = h("section",{className:"repair-move"},
        h("h3",{},nice(move.player) + " · " + move.target_id),
        centerText([move.year + " " + nice(move.brand), move.reason,move.ungraded && money(move.ungraded) + " raw"].filter(Boolean).join(" · ")),
        h("div",{className:"repair-trio"},
          side("Front",repairFace(target,"front",{readOnly:true})),
          side("Current back",repairFace(target,"back",{readOnly:true})),
          side("Proposed back",repairFace(target,"back",{proposed:true,...proposed}))));
      const issues = result.checks.find(i => i.card_id === move.target_id).issues;
      if (issues.length) panel.append(captureIssues(issues));
      panel.append(h("label",{className:"verify-repair"},check,"I checked both sides of " + move.target_id + " in hand."));
      repairBody.append(panel);
      loading.push(checkRepairImages(panel,check,target.back_file ? 3 : 2));
    }
    repairBody.append(centerText("The originals are kept. New measurements and identity suggestions will be prepared together. Undo restores the entire group."),
      h("div",{className:"flow-bar"},progress,save));
    await Promise.all(loading);
  } catch (error) {
    if (version === repairState.version) repairBody.replaceChildren(back,centerText(error.message));
  }
}
async function previewRepair(entry, side, other, photo) {
  const version = repairPage("Preview repair");
  const change = {card_id:entry.card_id, version:entry.version, side,
    ...(other ? {other_id:other.card_id, other_version:other.version} : {photo})};
  const back = centerButton("Back to scans", () => showRepair(entry.card_id));
  repairBody.replaceChildren(back, centerText("Checking the proposed scans…"));
  try {
    const result = await api("/api/repairs/preview", change);
    if (version !== repairState.version || !repairDialog.open) return;
    const label = other ? "Exchange " + side + "s" : "Replace " + side;
    const proposed = h("div", {className:"proposed" + (other ? " exchange" : "")});
    for (const target of [entry,other].filter(Boolean)) {
      const source = target === entry ? other : entry;
      const section = h("section", {}, h("h3", {}, target.card_id),
        h("div", {className:"repair-pair"}, ["front","back"].map(face =>
          repairFace(target,face,{proposed:true, ...(face === side ? (source ? {source} :
            {replacement:"data:image/jpeg;base64," + result.thumbnail}) : {})}))));
      const issues = result.checks.find(i => i.card_id === target.card_id).issues;
      if (issues.length) section.append(captureIssues(issues));
      if (target.manual) section.append(centerText("Your manual identity and prices will be kept."));
      proposed.append(section);
    }
    const save = centerButton(label, () => applyRepair(change, result.preview), "primary");
    const box = h("input", {type:"checkbox", onchange:() => { save.disabled = !box.checked; }});
    save.disabled = true;
    repairBody.replaceChildren(back, h("h3", {}, "After the repair"), proposed,
      centerText("Only the highlighted scans will change. We’ll remeasure the cards and prepare new identity suggestions. You can undo this in Activity."),
      h("label", {className:"verify-repair"}, box, other ? "I checked both pairs against the physical cards." :
        "I checked the replacement against the physical card."),
      h("div", {className:"repair-controls"}, save));
    await checkRepairImages(proposed,box,other ? 2 : 1);
  } catch (error) {
    if (version === repairState.version) repairBody.replaceChildren(back, centerText(error.message));
  }
}
async function applyRepair(change, preview, dismiss = false) {
  if (repairState.writing) return;
  repairState.writing = $("repair-close").disabled = true;
  for (const el of repairBody.querySelectorAll("button,input")) el.disabled = true;
  collectionNote("repair-note", dismiss ? "Saving your review…" : "Saving scans and checking measurements…");
  const id = change.card_id;
  let receipt;
  try {
    receipt = dismiss ? await api("/api/repairs/dismiss", change)
      : await api("/api/repairs/apply", {...change, preview, verified:true});
    if (!dismiss) {
      lastSidesKey = lastLoupeKey = "";
      inspectCache = {};
    }
    await refreshAfterSave(dismiss ? "Review saved" : "Repair saved");
    if (selected && !cardEdits.has(selected)) fillDetail(true);
    if (cleanupDialog.open || inboxDialog.open) {
      repairDialog.close();
      if (identityDialog.open && !idReview.editing) identityDialog.close();
      const report = inboxDialog.open ? (text, id) => flowNote(reviewFlow, text, id) : cleanupReceipt;
      report(dismiss ? "Reminder dismissed." : "Repair saved. " +
        (receipt.needs_read.length ? "Check the updated scans in Identify cards." : "Measurements updated."), receipt.activity_id);
      return;
    }
    repairPage("Scan repair");
    const undo = centerButton(dismiss ? "Undo dismissal" : "Undo repair", async () => {
      if (repairState.writing) return;
      repairState.writing = $("repair-close").disabled = true;
      undo.disabled = true;
      collectionNote("repair-note", dismiss ? "Restoring the reminder…" : "Restoring the original scans…");
      try {
        await reverseChange(receipt.activity_id);
        await showRepair(id);
        collectionNote("repair-note", dismiss ? "Photo reminder restored." : "Repair undone. Original scans and details restored.");
      } catch (error) { collectionNote("repair-note",error.message); }
      finally { repairState.writing = $("repair-close").disabled = false; }
    });
    const again = centerButton("Check scans", () => showRepair(id));
    const index = repairState.selection.indexOf(id);
    const next = index >= 0 && repairState.selection.slice(index + 1).find(cid => !receipt.card_ids.includes(cid));
    repairBody.replaceChildren(h("div", {className:"collection-empty"}, collectionIcon("check"),
      h("h3", {}, dismiss ? "Quality reminder dismissed" : "Scans saved and remeasured"), centerText(receipt.card_ids.join(" · ")),
      !!receipt.manual.length && centerText("Manually entered identities were kept."),
      !!Object.keys(receipt.quotes || {}).length && centerText("Local estimates · " +
        Object.entries(receipt.quotes).map(([key, price]) => key + " " + money(price)).join(" · ") +
        ". Confirm the identities to count them in the library."),
      !!receipt.needs_read.length && centerText("A fresh read is still needed. Open Identify cards to read the new scans."),
      h("div", {className:"repair-controls"},
        receipt.card_ids.map(cid => repairIdentityButton(cid, receipt.card_ids.length > 1)).filter(Boolean), again, undo),
      next && centerButton("Next scan", () => showRepair(next), "primary")));
  } catch (error) {
    collectionNote("repair-note", (receipt ? "Saved. Reload to see the repair. " : "") + error.message);
    repairBody.append(centerButton("Reload", async () => {
      try { await refresh(); await showRepair(id); } catch (e) { collectionNote("repair-note",e.message); }
    }));
  } finally { repairState.writing = $("repair-close").disabled = false; }
}
$("tool-repairs").onclick = () => openRepairs();
$("repair-card").onclick = () => openRepairs(selected);
$("repair-close").onclick = () => repairDialog.close();
repairDialog.oncancel = event => { if (repairState.writing) event.preventDefault(); };
repairDialog.onclose = () => { ++repairState.version; releaseRepairPhoto(); repairBody.replaceChildren(); };
