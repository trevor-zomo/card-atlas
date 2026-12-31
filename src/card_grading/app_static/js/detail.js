const current = () => centerCards().get(selected);

let returnTarget = null;
// Each stack keeps its preferred face even while a single-sided card is open.
/** @type {ScanFace} */
let detailFace = "front";
let showBoth = false;
let reviewPanel = "review";
let reviewVisit = 0;
let pendingReview = false;
const advancesOnSave = () => autoNext ?? pendingReview;
const savingTriage = new Set();
const reviewPanels = ["review", "inspect", "prices", "details"];

function syncReviewPanel() {
  const review = reviewPanel === "review", inspect = reviewPanel === "inspect";
  for (const name of reviewPanels) $("panel-" + name).setAttribute("aria-pressed", String(name === reviewPanel));
  $("detail").dataset.panel = reviewPanel;
  $("review-summary").hidden = $("review-links").hidden = !review;
  $("inspection-tools").hidden = !inspect;
  $("stage-bar").hidden = !inspect || !!current()?.protection;
  const held = current()?.grade_review?.action === "verify";
  $("grade-input").hidden = held || !review && reviewPanel !== "prices";
  $("ladder-panel").hidden = held;
  $("price-details").hidden = reviewPanel !== "prices";
  $("card-details").hidden = reviewPanel !== "details";
  $("notices").hidden = !review && reviewPanel !== "details";
  $("centering-details").hidden = stageMode !== "centering";
  $("condition-overview").hidden = stageMode !== "card";
}

function selectReviewPanel(panel) {
  if (!current()) return;
  reviewPanel = panel;
  // A drawn overlay belongs to its inspection tool. The outline can also
  // be viewed alongside the grades on Review.
  if (panel !== "inspect" && !(panel === "review" && stageMode === "boundary")) {
    stageMode = "card";
    overlayOn = false;
  }
  renderInspection(current());
  $("inspector").scrollTop = 0;
}
for (const name of reviewPanels) {
  $("panel-" + name).onclick = () => selectReviewPanel(name);
}

function renderFilmstrip(list, index) {
  const strip = $("filmstrip");
  strip.hidden = list.length < 2 || index < 0;
  if (strip.hidden) { strip.replaceChildren(); strip.dataset.key = ""; return; }
  // Keep image requests bounded even for a full box of cards.
  const start = Math.max(0, Math.min(index - 2, list.length - 5));
  const nearby = list.slice(start, start + 5).map(id => centerCards().get(id));
  const key = JSON.stringify([index, detailFace, nearby.map(c => c && [c.card_id, c.player,
    c.front_file, c.back_file, c.triage, scanVersion(c)])]);
  if (strip.dataset.key === key) return;
  strip.dataset.key = key;
  const tiles = nearby.map((c, n) => {
    if (!c) return null;
    const side = c[detailFace + "_file"] ? detailFace : c.front_file ? "front" : "back";
    const label = [start + n + 1, nice(c.player) || c.card_id, c.triage && triageLabel(c.triage)].filter(Boolean).join(" · ");
    const button = h("button", {type:"button", title:label, ariaLabel:label,
      onclick:() => { if (selected !== c.card_id) openDetail(c.card_id, detailList, detailFace, pendingReview); }},
      c[side + "_file"] ? h("img", {src:imageUrl(c, side, 120), loading:"lazy", alt:""}) : collectionIcon("scan"),
      c.triage && h("span", {}, collectionIcon("check")));
    if (c.card_id === selected) button.setAttribute("aria-current", "true");
    return button;
  });
  strip.replaceChildren(...tiles.filter(Boolean));
}

/** @param {string[]} [listIds] @param {ScanFace} [face] */
function openDetail(cardId, listIds, face = "front", pending = false) {
  reviewVisit++;
  pendingReview = pending;
  if (!selected) {
    returnTarget = document.activeElement;
    showBoth = false;
    reviewPanel = "review";
  }
  resetCardReview();
  cancelOverlayLoad();
  selected = cardId;
  if (Array.isArray(listIds) && listIds.length) detailList = listIds;
  else if (!detailList.includes(cardId)) {
    detailList = view.some(card => card.card_id === cardId) ? view.map(card => card.card_id) : [cardId];
  }
  lastSidesKey = "";
  lastLoupeKey = "";
  detailFace = face;
  loupeSide = face;
  if (loupeSide === "back" && stageMode === "centering") stageMode = "card";
  overlayOn = stageMode === "centering";
  $("edit-details").open = false;
  $("detail").style.display = "flex";
  $("shade").style.display = "block";
  $("saved").textContent = "";
  showEditStatus(cardId);
  resetDeleteButton();
  fillDetail(true);
  document.body.classList.add("detail-open");
  $("top").inert = true;
  document.querySelector("main").inert = true;
  $("inspector").scrollTop = 0;
  $("filmstrip").querySelector("[aria-current]")?.scrollIntoView({block:"nearest"});
  $("dcode").focus({preventScroll: true});
}
// The drawer's field that has the keyboard, and whether something was typed in it that is not saved yet
const activeField = () => document.activeElement?.closest?.("#detail [data-field]") || null;
const typedIn = input => !!input && input.value !== inputFilled.get(input)?.text;
function closeDetail() {
  clearTimeout(previewTimer);
  resetCardReview();
  cancelOverlayLoad();
  // Back and Close leave a field without a word: what was typed in it is saved like after a Tab
  activeField()?.blur();
  selected = null;
  pendingReview = false;
  lastSidesKey = "";
  lastLoupeKey = "";
  $("detail").style.display = "none";
  $("shade").style.display = "none";
  document.body.classList.remove("detail-open");
  $("top").inert = false;
  document.querySelector("main").inert = false;
  // Refreshing after an edit may have replaced the original tile.
  const restored = returnTarget?.isConnected ? returnTarget :
    [...document.querySelectorAll(".view:not([hidden]) button.card")].find(item =>
      item.dataset.cardId === returnTarget?.dataset.cardId);
  (restored || document.querySelector("#tabs [aria-selected=true]"))?.focus({preventScroll: true});
  returnTarget = null;
  resumeCenter();
}
function editCard() {
  selectReviewPanel("details");
  $("edit-details").open = true;
  $("edit-details").scrollIntoView({block: "start"});
  $("f_player").focus({preventScroll: true});
}
$("edit-card").onclick = editCard;
$("finish-review").onclick = closeDetail;
function step(by) {
  const list = detailList.length ? detailList : view.map(card => card.card_id);
  const index = list.indexOf(selected);
  const nextId = list[index + by];
  if (index >= 0 && nextId) openDetail(nextId, list, detailFace, pendingReview);
}

// Arrows always browse in physical order. A review can jump to the next
// undecided card, including cards passed over before the current position.
function nextPending() {
  if (!pendingReview) return;
  const at = detailList.indexOf(selected), cards = centerCards();
  if (at < 0) return;
  for (let offset = 1; offset < detailList.length; offset++) {
    const id = detailList[(at + offset) % detailList.length];
    if (cards.has(id) && !cards.get(id).triage) {
      openDetail(id, detailList, detailFace, true);
      return;
    }
  }
}
$("next-pending").onclick = nextPending;
let lbZoom = 1, lbX = 0, lbY = 0, lbDragging = false, lbMoved = false, lbStartX = 0, lbStartY = 0;
let incomingView = null;

const originalScale = () => incomingView?.scale || 1;

function applyLightboxTransform() {
  const img = $("lightbox-media");
  const stage = $("lightboxstage");
  const label = $("lb-zoom");
  if (!img || !stage) return;
  if (lbZoom <= 1) { lbZoom = 1; lbX = 0; lbY = 0; }
  if (incomingView?.scale) {
    const {width, height, frame} = incomingView;
    const clamp = (offset, size) => Math.sign(offset) * Math.min(Math.abs(offset), Math.max(0, size / 2));
    lbX = clamp(lbX, width * lbZoom - frame.width);
    lbY = clamp(lbY, height * lbZoom - frame.height);
    img.style.setProperty("--line-scale", String(1 / lbZoom));
  }
  img.style.transform = `translate(${lbX}px, ${lbY}px) scale(${lbZoom})`;
  stage.classList.toggle("zoomed", lbZoom > 1);
  if (label) label.textContent = `${Math.round(lbZoom / originalScale() * 100)}%`;
}

function setLightboxZoom(next) {
  lbZoom = Math.max(1, Math.min(Math.max(6, originalScale()), Math.round(next * 4) / 4));
  if (lbZoom <= 1) { lbX = 0; lbY = 0; }
  applyLightboxTransform();
}

function setLightboxGuides(show) {
  $("lightbox-media").classList.toggle("hide-guides", !show);
  $("lb-guides").textContent = show ? "Hide guides" : "Show guides";
  $("lb-guides").setAttribute("aria-pressed", String(show));
}

function mountLightboxGuides(data, corner) {
  const media = $("lightbox-media");
  media.querySelector(".boundary-guide")?.remove();
  media.classList.toggle("guided", !!data);
  $("lb-guides").hidden = !data;
  if (data) {
    media.style.setProperty("--scan-ratio", String(corner ? 1 : data.width / data.height));
    media.append(boundaryGuide(data, corner));
    setLightboxGuides(true);
  }
}

function openLightbox(src, caption, boundaryKey = "", corner = "", angle = 0) {
  resetOriginal();
  lbZoom = 1; lbX = 0; lbY = 0; lbDragging = false;
  $("lightbox-media").dataset.key = boundaryKey;
  $("lightbox-media").dataset.corner = corner;
  mountLightboxGuides(inspectCache[boundaryKey], corner);
  $("lightboximg").src = libraryAssetUrl(src);
  $("lightboximg").style.rotate = angle + "deg";
  $("lightbox-media").classList.toggle("turn-sideways", angle % 180 !== 0);
  $("lightboximg").alt = caption || "";
  $("lightboxcap").textContent = caption || "";
  applyLightboxTransform();
  if (!$("lightbox").open) $("lightbox").showModal();
}

function resetOriginal() {
  if (!incomingView) return;
  incomingView.observer?.disconnect();
  incomingView = null;
  $("lightbox").classList.remove("original-view", "original-loading");
  $("lightbox-media").querySelector(".paper-guide")?.remove();
  $("original-data").hidden = true;
  $("original-data").replaceChildren();
}
$("lightbox").onclose = () => { if (!$("lightbox").open) resetOriginal(); };

function zoomToEdge(leading) {
  if (!incomingView?.scale) return;
  lbZoom = Math.max(1, originalScale());
  lbX = 0;
  const height = $("lightboximg").naturalHeight;
  lbY = height / 2 - (leading ? 0 : incomingView.trailing || height);
  applyLightboxTransform();
}

function incomingReadings(page) {
  const px = n => pixelCount(n) ? n + " px" : "—";
  return h("table", {className:"paper-readings", ariaLabel:"Margins in incoming scanner axes"},
    h("thead", {}, h("tr", {}, ...["Edge", "Incoming", "Saved", "Overhang"].map(name => h("th", {scope:"col"}, name)))),
    h("tbody", {}, ...paperEdges.map(edge => h("tr", {}, h("th", {scope:"row"}, nice(edge)),
      ...["raw", "saved", "overhang"].map(kind => h("td", {}, px(page[kind]?.[edge])))))));
}

function drawPaperGuides(page, height, panel) {
  if (page.paired !== true) {
    panel.append(h("p", {}, "No matching Epson transfer. Check the source before using these readings."));
    return;
  }
  const rows = paperGuides(page, height);
  if (!rows) {
    panel.append(h("p", {role:"alert"}, "Row counts disagree with the JPEG. Check the original transfer."));
    return;
  }
  const {end, retained, extra} = rows;
  if (!end && !retained) return;
  const layer = h("span", {className:"paper-guide", ariaHidden:"true"});
  const key = h("div", {className:"paper-key"});
  const mark = (row, kind, label) => {
    const line = h("i", {className:kind});
    line.style.top = (row / height * 100) + "%";
    layer.append(line);
    key.append(h("div", {}, h("i", {className:kind, ariaHidden:"true"}), label + " · " + row + " rows"));
  };
  if (end && end !== retained) mark(end, "paper-end", "Paper end");
  if (retained) mark(retained, "tiff-end", end === retained ? "Paper and TIFF end" : "TIFF end");
  if (extra > 0) {
    incomingView.trailing = retained;
    const tail = h("span", {className:"paper-tail"});
    tail.style.height = extra / height * 100 + "%";
    layer.prepend(tail);
    key.append(h("div", {}, h("i", {className:"paper-tail", ariaHidden:"true"}),
      extra + " extra JPEG " + (extra === 1 ? "row" : "rows") + " · unverified"));
  }
  $("lightbox-media").append(layer);
  $("lb-guides").hidden = false;
  setLightboxGuides(true);
  panel.append(key);
}

// The original may still be decoding after the collector opens another
// image. A late result must never install guides on that image.
async function openOriginal(card, side, page) {
  const switching = !!incomingView;
  const url = "/image/original/" + encodeURIComponent(card.card_id) + "/" + side;
  const caption = (nice(card.player) || card.card_id) + " · Uncropped " + side;
  openLightbox(url, caption);
  if (!page) return;
  const view = incomingView = {width:0, height:0, frame:null, scale:0, observer:null};
  const dialog = $("lightbox"), panel = $("original-data"), image = $("lightboximg");
  dialog.classList.add("original-view", "original-loading");
  panel.hidden = false;
  panel.replaceChildren(h("p", {}, "Loading the original " + side + "…"));
  try {
    await image.decode();
    if (!image.naturalWidth || !image.naturalHeight) throw Error("Missing image size");
  } catch {
    if (view !== incomingView || !dialog.open) return;
    panel.replaceChildren(h("p", {role:"alert"}, "Couldn’t load the original " + side + ". Check the saved transfer."),
      reviewButton("Retry", () => openOriginal(card, side, page)));
    return;
  }
  if (view !== incomingView || !dialog.open) return;
  const media = $("lightbox-media");
  media.style.setProperty("--scan-ratio", String(image.naturalWidth / image.naturalHeight));
  media.classList.add("guided");
  const paired = page.paired === true;
  const header = h("div", {className:"paper-heading"}, h("strong", {}, (paired ? "Incoming " : "Original ") + side),
    h("a", {href:libraryAssetUrl(url), target:"_blank", rel:"noopener"}, paired ? "Open full JPEG ↗" : "Open image ↗"));
  const size = image.naturalWidth + " × " + image.naturalHeight + " px";
  const dpi = pixelCount(page.dpi) && !page.issue ? " · " + page.dpi + " dpi" : "";
  const picker = originalPicker(card, side);
  panel.replaceChildren(header, picker, h("p", {}, size + dpi + (paired ? " · Leading edge at top" : "")));
  drawPaperGuides(page, image.naturalHeight, panel);
  panel.append(incomingReadings(page));
  const notes = [];
  if (page.cut === true) notes.push("Leading edge may be clipped.");
  const shadows = paperEdges.filter(e => Array.isArray(page.shadows) && page.shadows.includes(e));
  if (shadows.length) notes.push("Possible shadow · " + shadows.join(", "));
  if (page.issue) notes.push("Check this page against the saved transfer before grading.");
  if (notes.length) panel.append(h("p", {}, notes.join(" ")));
  if (paired) panel.append(h("div", {className:"original-actions"},
    reviewButton("Leading 1:1", () => zoomToEdge(true)), reviewButton("Trailing 1:1", () => zoomToEdge(false))));
  panel.scrollTop = 0;
  dialog.classList.remove("original-loading");
  if (switching) picker.focus({preventScroll:true});
  // Keep subpixel dimensions. Rounding the fit size before a 1:1 zoom can
  // hide several rows at the top or bottom on a narrow screen.
  function fit() {
    if (view !== incomingView) return;
    const size = getComputedStyle(image);
    view.width = parseFloat(size.width);
    view.height = parseFloat(size.height);
    view.frame = $("lightboxstage").getBoundingClientRect();
    view.scale = view.width && image.naturalWidth / view.width;
    setLightboxZoom(1);
  }
  fit();
  if (typeof ResizeObserver !== "undefined") {
    view.observer = new ResizeObserver(fit);
    view.observer.observe($("lightboxstage"));
  }
}

function originalPicker(card, side) {
  const pages = [];
  const primary = primaryScanId(card);
  for (const scan of state.cards) {
    if (primaryScanId(scan) !== primary || scan.protection || scan.grade_review?.action === "verify") continue;
    for (const face of SCAN_FACES) {
      const record = incomingPage(scan, face);
      if (record && scan[face + "_original"]) pages.push({scan, face, record});
    }
  }
  if (pages.length < 2 || !pages.some(p => p.scan.card_id === card.card_id && p.face === side))
    return h("span", {}, card.card_id);
  const pick = h("select", {ariaLabel:"Original page and scan"}, pages.map(({scan, face, record}, i) =>
    h("option", {value:String(i), selected:scan.card_id === card.card_id && side === face},
      scan.card_id + " · " + nice(face) + (extraRows(record) ? " · " + record.extra + " extra rows" : ""))));
  pick.onchange = () => {
    const {scan, face, record} = pages[pick.value];
    openOriginal(scan, face, record);
  };
  return pick;
}
function resetDeleteButton() {
  $("deletebox").replaceChildren(h("button", { className: "danger small", type: "button", onclick: confirmDelete }, "Delete card"));
}
// Bind every confirmation to the exact library, IDs and revisions that were on screen.
function freezeCards(ids) {
  const cards = centerCards();
  return {library_key:state.home?.source?.key, card_ids:[...ids],
    _versions:Object.fromEntries(ids.map(id => [id, cards.get(id)?.edit_version]))};
}
function sameSelection(proposal, ids) {
  const current = freezeCards(ids);
  return !libraryChanged && proposal.library_key && proposal.library_key === current.library_key &&
    proposal.card_ids.length === current.card_ids.length &&
    proposal.card_ids.every(id => proposal._versions[id] && proposal._versions[id] === current._versions[id]);
}
async function confirmCards(path, proposal, ids, extra = {}) {
  if (!sameSelection(proposal, ids))
    throw new Error("The selection changed. Review the cards and confirm again.");
  return api(path, {...proposal, ...extra});
}
async function selectionError(error) {
  toast(error.message);
  await refresh().catch(() => { refreshPending = true; });
}
function confirmDelete() {
  const proposal = freezeCards([selected]);
  $("deletebox").replaceChildren(
    h("span", {className:"muted"}, "Delete this card? You can restore it in Activity."),
    h("button", {className:"danger small", type:"button", onclick:() => deleteSelected(proposal)}, "Yes, delete"),
    h("button", {className:"small", type:"button", onclick:resetDeleteButton}, "Cancel"));
}
async function deleteSelected(proposal) {
  const [cardId] = proposal.card_ids;
  if (cardId !== selected) return;
  const list = detailList.slice(), idx = list.indexOf(cardId);
  const pending = pendingReview, face = detailFace;
  let answer;
  try { answer = await confirmCards("/api/cards/delete", proposal, [selected]); }
  catch (error) { resetDeleteButton(); await selectionError(error); return; }
  offerUndo("Deleted " + cardId, answer.activity_id);
  const remaining = list.filter(id => id !== cardId);
  const nextId = remaining[idx] || remaining[idx - 1];
  // The next card opens at once. One that waits for the library comes up in the middle of what is typed by then
  if (selected === cardId) {
    if (centerCards().has(nextId)) openDetail(nextId, remaining, face, pending);
    else closeDetail();
  }
  await refreshAfterSave("Card deleted");
}

async function setTriage(cardId, value, fromDetail = false) {
  if (savingTriage.has(cardId)) return;
  const visit = reviewVisit;
  savingTriage.add(cardId);
  showEditStatus(cardId, "Saving…");
  if (selected === cardId && current()) renderDecision(current());
  let answer;
  try {
    answer = await api("/api/triage", {card_ids:[cardId], triage:value, receipt:!!state.activity});
  } catch (error) {
    showEditStatus(cardId, "Not saved");
    refreshPending = true;
    toast(error.message);
    return;
  } finally {
    savingTriage.delete(cardId);
    if (selected === cardId && current()) renderDecision(current());
  }
  const label = value ? triageLabel(value) : "Cleared";
  if (answer.activity_id) offerUndo([nice(centerCards().get(cardId)?.player), label].filter(Boolean).join(" · "), answer.activity_id);
  showEditStatus(cardId, label);
  // Keep an acknowledged decision even if refreshing the whole stack fails.
  const card = centerCards().get(cardId);
  if (card) { card.triage = value; render(); }
  await refreshAfterSave();
  // Opening the same card again starts a new visit. A late save must not
  // turn the page underneath it or move someone past an unreviewed card.
  // (nor away from a field of this card that is being filled in)
  if (fromDetail && advancesOnSave() && value && selected === cardId && visit === reviewVisit &&
      current()?.triage === value && !activeField()) {
    if (pendingReview) nextPending();
    else step(1);
  }
}

function renderDecision(card) {
  const curTriage = card.triage || "";
  const pending = savingTriage.has(card.card_id);
  const cards = centerCards();
  const remaining = pendingReview ? detailList.reduce((n, id) => cards.get(id)?.triage ? n : n + 1, 0) : null;
  const completed = pendingReview ? remaining === 0 :
    !!curTriage && detailList.length > 1 && detailList.every(id => cards.get(id)?.triage);
  const progress = pendingReview ? remaining.toLocaleString() + " left" : "Decision";
  const jump = $("next-pending");
  jump.hidden = !pendingReview || !curTriage || completed || pending;
  if (!jump.hidden) {
    jump.textContent = "Next · " + progress;
    jump.setAttribute("aria-label", "Next undecided card · " + progress);
  }
  $("decision-label").hidden = !jump.hidden;
  $("decision-label").textContent = completed ? "Stack reviewed" : progress;
  $("finish-review").hidden = !completed;
  $("clear-decision").hidden = !curTriage || pending;
  $("clear-decision").onclick = () => setTriage(card.card_id, "", true);
  $("advance-label").hidden = completed || detailList.length < 2;
  $("autonext").checked = advancesOnSave();
  $("triagebar").replaceChildren(...TRIAGE_OPTIONS.filter(opt => opt.value).map(opt => {
    const active = curTriage === opt.value;
    const button = h("button", {
      type: "button", className: "tbtn t-" + opt.value, disabled: pending,
      title: active ? "Clear decision" : (opt.value === "submit" ? "Shortlist for PSA" : opt.label),
      onclick: () => setTriage(card.card_id, active ? "" : opt.value, true)
    }, opt.label);
    button.setAttribute("aria-pressed", String(active));
    return button;
  }));
}

function inspectCacheKey(card) {
  if (!card) return "";
  const present = (obj, key) => Object.hasOwn(obj, key) && obj[key] !== undefined ? [1, obj[key]] : [0];
  const review = card.grade_review;
  const reviewKey = !Object.hasOwn(card, "grade_review") || review === undefined ? [0] :
    (!review || typeof review !== "object" || Array.isArray(review)) ? [1, null] :
    [1, review.action ?? null, review.edge_status ?? null, present(review, "ai_paused"),
      review.front_corners ?? null, review.back_corners ?? null, review.dpi ?? null, review.advice ?? null];
  return String(card.card_id ?? "") + "|" + JSON.stringify([
    state.home?.source?.key ?? null,
    state.library ?? null,
    scanVersion(card),
    card.edit_version ?? null,
    card.front_file ?? null,
    card.back_file ?? null,
    card.front_original ?? null,
    card.back_original ?? null,
    card.front_fragment ?? null,
    card.back_fragment ?? null,
    card.scanned_at ?? null,
    card.dpi ?? null,
    card.card_size ?? null,
    card.capture_source ?? null,
    card.scan_pairing ?? null,
    card.recovery_position ?? null,
    card.status ?? null,
    card.sides ?? null,
    card.centering_left_right ?? null,
    card.centering_top_bottom ?? null,
    card.centering_worst ?? null,
    present(card, "centring_grade"),
    present(card, "centering_cropped"),
    present(card, "centering_inferred"),
    card.centering_conflict ?? null,
    card.measurement_hold ?? null,
    card.protection ?? null,
    card.miscut ?? null,
    card.note ?? null,
    card.feed_cut_before_edit ?? null,
    card.front_backing ?? null,
    card.back_backing ?? null,
    card.backing_sites ?? null,
    card.backing_review ?? null,
    card.backing_conflicts ?? null,
    card.merged_corner_sites ?? null,
    card.unverified_corner_sites ?? null,
    card.corners_seen ?? null,
    card.back_corners_seen ?? null,
    card.edge_review ?? null,
    card.corner_tip_review ?? null,
    card.repeated_margin_review ?? null,
    card.backing_clearance_review ?? null,
    card.submission_evidence_review ?? null,
    card.shared_image ?? null,
    card.position_conflict ?? null,
    card.position_review ?? null,
    card.duplicate ?? null,
    card.same_as ?? null,
    card.second_look ?? null,
    card.rescan_blocked ?? null,
    card.capture_checks ?? null,
    card.grading_status ?? null,
    card.grading_conflict ?? null,
    card.specimen_id ?? null,
    card.capture_id ?? null,
    reviewKey,
  ]);
}

function stageCard(card) {
  const cached = card && inspectCache[inspectCacheKey(card)];
  const protection = card?.protection || cached?.protection || "";
  const miscut = card?.miscut || cached?.miscut || "";
  if (!card || (protection === (card.protection || "") && miscut === (card.miscut || ""))) return card;
  return { ...card, protection, miscut };
}

function boundaryCacheKey(card, side = loupeSide) {
  return [card.card_id, "boundary", state.home?.source?.key || state.library, side, scanVersion(card), card[side + "_file"],
    card.dpi, card.scanned_at, card.note].join("|");
}

function setLoupeSide(side) {
  const card = current();
  if (!card || !card[side + "_file"]) return;
  detailFace = side;
  if (side === loupeSide) return;
  loupeSide = side;
  // The centering overlay is measured on the front only.
  if (side === "back" && stageMode === "centering") setStageMode("card");
  else renderInspection(card);
  renderFilmstrip(detailList, detailList.indexOf(selected));
}

function renderInspection(card) {
  if (!canShowStage(card, stageMode)) {
    stageMode = "card";
    overlayOn = false;
  }
  if (!card[loupeSide + "_file"]) loupeSide = card.back_file ? "back" : "front";
  syncReviewPanel();
  renderStageSwitcher(card);
  renderStage(card);
  const paper = $("scan-backing");
  const summary = (reviewPanel === "review" || reviewPanel === "inspect") &&
    (stageMode === "card" || stageMode === "boundary") && scanBacking(card, reviewPanel === "review");
  paper.hidden = !summary;
  paper.replaceChildren(...(summary ? [summary] : []));
  renderLoupe(card);
  if (stageMode === "centering" && card.front_file) loadOverlay(card);
  else {
    cancelOverlayLoad();
    $("overlay-hud")?.classList.remove("on");
  }
}

function setStageMode(mode) {
  const card = current();
  if (!card || !canShowStage(stageCard(card), mode)) return;
  stageMode = STAGE_MODES.some(m => m.key === mode) ? mode : "card";
  if (mode === "centering" || mode === "findings" || reviewPanel !== "review") reviewPanel = "inspect";
  if (stageMode === "centering") {
    detailFace = loupeSide = "front";
    $("centering-details").open = true;
  }
  overlayOn = stageMode === "centering";
  renderInspection(card);
  $("inspector").scrollTop = 0;
}

function renderStageSwitcher(card) {
  const bar = $("stage-bar");
  const effective = stageCard(card);
  const key = [card.card_id, stageMode, !!card.front_file, !!card.back_file, !!effective.miscut, effective.protection].join("|");
  if (bar.dataset.key === key) return;
  bar.dataset.key = key;
  const toggles = STAGE_MODES.map(mode => {
    const button = h("button", {
      type: "button", className: "stage-pill",
      disabled: !canShowStage(effective, mode.key),
      onclick: () => { setStageMode(mode.key); $(button.id)?.focus({preventScroll: true}); },
      id: "stage-" + mode.key
    }, mode.label);
    button.setAttribute("aria-pressed", String(stageMode === mode.key));
    return button;
  });
  bar.replaceChildren(h("div", {className: "stage-pills", role: "group", ariaLabel: "Inspect scan"}, ...toggles));
}

function faceButton(side, active) {
  const button = h("button", {type: "button", id: "face-" + side, className: "stage-pill",
    onclick: () => {
      setLoupeSide(side);
      $("face-" + side)?.focus({preventScroll:true});
    }}, nice(side));
  button.setAttribute("aria-pressed", String(side === active));
  return button;
}

function scanImage(card, side, key) {
  const zoom = () => openLightbox(imageUrl(card, side), (nice(current()?.player) || card.card_id) + " · " + side, key);
  const scan = h("button", {className:"scan-wrap", type:"button", ariaLabel:"Enlarge " + side + " scan", onclick:zoom},
    h("img", {alt:side + " scan", title:"View full resolution", src:imageUrl(card, side, 900)}));
  if (stageMode === "centering") {
    scan.append(svgEl("svg", {id:"center-svg", class:"center-svg", "aria-hidden":"true"}));
  }
  return stageMode === "findings" ? h("div", {className:"finding-map"}, scan) : scan;
}

function scanCommands(side, both, paired) {
  const pick = paired ? null : both ? h("div", {className:"stage-pills", role:"group", ariaLabel:"Scan side"},
    faceButton("front", side), faceButton("back", side)) :
    h("span", {className:"single-scan"}, side === "front" ? "No back scan" : "No front scan");
  const layout = both && stageMode === "card" && h("button", {type:"button", id:"scan-layout", className:"small",
    ariaPressed:String(paired), title:paired ? "Show just the selected side" : "Compare both sides",
    onclick:() => {
      showBoth = !paired;
      renderStage(current());
      $("scan-layout").focus({preventScroll:true});
    }}, collectionIcon(paired ? "scan" : "compare"), h("span", {}, paired ? "One side" : "Both"));
  const outline = !current()?.protection && h("button", {type:"button", id:"outline-scan", ariaPressed:String(stageMode === "boundary"),
    title:"Show detected edges and measured corners (B)", onclick:() => {
      setStageMode(stageMode === "boundary" ? "card" : "boundary");
      $("outline-scan").focus({preventScroll:true});
    }}, collectionIcon("scan"), h("span", {}, "Outline"));
  const tools = h("div", {id:"scan-adjustments", className:"tools", hidden:true},
    h("span", {}, side === "front" ? "Rotate front" : "Rotate back"),
    ...[[270, "↶ 90°", "left"], [90, "↷ 90°", "right"], [180, "180°", "upside down"]]
      .map(([degrees,label,direction]) => h("button", {type:"button", ariaLabel:"Rotate " + side + " " + direction,
        onclick:() => rotate(side, degrees)}, label)),
    both && h("button", {type:"button", onclick:swapSides}, "Swap sides"));
  const adjust = h("button", {type:"button", id:"adjust-scan", className:"small", onclick:() => {
    tools.hidden = !tools.hidden;
    adjust.setAttribute("aria-expanded", String(!tools.hidden));
  }, title:"Rotate or swap scans", ariaLabel:"Adjust " + side + " scan"}, collectionIcon("adjust"), h("span", {}, "Adjust"));
  adjust.setAttribute("aria-controls", tools.id);
  adjust.setAttribute("aria-expanded", "false");
  const zoom = h("button", {type:"button", className:"small",
    title:"View full resolution", ariaLabel:"Zoom " + side + " scan",
    onclick:() => $("sides").querySelector(".current-side .scan-wrap")?.click()}, collectionIcon("search"), h("span", {}, "Zoom"));
  return [h("div", {className:"scan-options"}, pick, layout, h("div", {className:"scan-extras"}, outline, zoom, adjust)), tools];
}

function renderStage(card) {
  const inspecting = stageMode === "boundary", findings = stageMode === "findings";
  const side = loupeSide, key = inspecting ? boundaryCacheKey(card) : "";
  const both = !!(card.front_file && card.back_file);
  const paired = both && stageMode === "card" && showBoth;
  const sidesKey = [card.card_id, stageMode, paired ? "pair" : side, card.front_file, card.back_file, scanVersion(card),
    card.dpi, card.scanned_at, card.note, card.duplicate, card.same_as, card.protection].join("|");
  const sides = $("sides");
  if (sidesKey === lastSidesKey) {
    // Selecting the other face keeps both decoded images and their focus targets.
    if (paired && sides.dataset.active !== side) {
      sides.dataset.active = side;
      for (const face of /** @type {HTMLCollectionOf<HTMLElement>} */ (sides.children)) {
        const active = face.dataset.face === side;
        face.classList.toggle("current-side", active);
        $("face-" + face.dataset.face).setAttribute("aria-pressed", String(active));
      }
      $("scan-tools").replaceChildren(...scanCommands(side, both, paired));
    }
    return;
  }
  lastSidesKey = sidesKey;
  const category = activeEvidence?.category;
  resetEvidence();
  sides.dataset.active = side;
  sides.classList.toggle("paired", paired);
  sides.classList.toggle("inspecting", inspecting);
  sides.classList.toggle("checking", findings);
  const available = !!card[side + "_file"];
  $("boundary-info").hidden = !inspecting || !available;
  $("boundary-info").replaceChildren();
  if (!available) {
    sides.replaceChildren(h("div", {className:"none"}, "No scan available"));
    $("scan-tools").replaceChildren();
    return;
  }
  // Overlays always own exactly one image. The paired view follows physical front/back order.
  const faces = paired ? ["front", "back"] : [side];
  sides.replaceChildren(...faces.map(name => {
    const image = scanImage(card, name, key);
    const face = h("div", {className:"side" + (name === side ? " current-side" : "")}, image,
      paired && faceButton(name, side));
    face.dataset.face = name;
    return face;
  }));
  $("scan-tools").replaceChildren(...scanCommands(side, both, paired));
  if (inspecting) loadBoundary(card, key);
  if (findings) loadFindings(card, side, sides.querySelector(".finding-map"), category);
}

let overlayRequest = 0;
let overlayInFlight = null;

function cancelOverlayLoad() {
  overlayRequest++;
  overlayInFlight = null;
}

async function loadOverlay(card) {
  const svg = $("center-svg");
  const hud = $("overlay-hud");
  if (!svg || !hud) return;
  if (!overlayOn || !card?.front_file) {
    cancelOverlayLoad();
    svg.classList.remove("on");
    hud.classList.remove("on");
    return;
  }
  const cacheKey = inspectCacheKey(card);
  const cacheObj = inspectCache;
  const cached = inspectCache[cacheKey];
  if (cached) {
    cancelOverlayLoad();
    const latest = current();
    if (libraryChanged || selected !== card.card_id || !overlayOn || !latest ||
        inspectCacheKey(latest) !== cacheKey) return;
    drawOverlay(cached, latest);
    renderStageSwitcher(latest);
    renderCenteringBars(latest, cached);
    return;
  }
  const reuse = overlayInFlight && overlayInFlight.key === cacheKey &&
    overlayInFlight.cardId === card.card_id && overlayInFlight.cacheObj === cacheObj &&
    overlayInFlight.req === overlayRequest;
  const req = ++overlayRequest;
  let promise;
  if (reuse) {
    overlayInFlight.req = req;
    promise = overlayInFlight.promise;
  } else {
    svg.replaceChildren();
    svg.classList.remove("on");
    hud.classList.remove("warn");
    hud.textContent = "Measuring border lines ...";
    hud.classList.add("on");
    promise = api(`/api/card/${encodeURIComponent(card.card_id)}/inspect`);
    overlayInFlight = { req, key: cacheKey, cardId: card.card_id, cacheObj, promise };
  }
  let data;
  try {
    data = await promise;
  } catch (error) {
    if (overlayInFlight?.promise === promise) overlayInFlight = null;
    const latest = current();
    if (req === overlayRequest && inspectCache === cacheObj && !libraryChanged &&
        selected === card.card_id && overlayOn && latest && inspectCacheKey(latest) === cacheKey) {
      svg.replaceChildren();
      svg.classList.remove("on");
      hud.classList.remove("warn");
      hud.textContent = "Overlay unavailable";
      hud.classList.add("on");
      toast(error.message);
    }
    return;
  }
  if (overlayInFlight?.promise === promise) overlayInFlight = null;
  const latest = current();
  if (req !== overlayRequest || inspectCache !== cacheObj || libraryChanged ||
      selected !== card.card_id || !overlayOn || !latest || inspectCacheKey(latest) !== cacheKey) {
    return;
  }
  if (data && typeof data === "object" && !Array.isArray(data)) {
    inspectCache[cacheKey] = data;
  }
  drawOverlay(data, latest);
  renderStageSwitcher(latest);
  renderCenteringBars(latest, data);
}

function frameHeading(f) {
  return f.conflict ? "Check orientation" : f.status === "provisional" ? "Provisional centring" : "Print frame only";
}

function frameSummary(f) {
  const margins = f.margins;
  const hasMargins = margins && ["left", "right", "top", "bottom"].every(k => Number.isFinite(margins[k]));
  const split = hasMargins ? [margins.left, margins.right, margins.top, margins.bottom].map(v => Math.round(v)) : null;
  const widths = split ? "Visible margins · L/R " + split[0] + "/" + split[1] + " px · T/B " + split[2] + "/" + split[3] + " px" : "";
  const uncertain = Array.isArray(f.uncertain) ? f.uncertain : [];
  const note = f.conflict
    ? (f.reason === "landmark" && !hasMargins
      ? "The detected border landmarks conflict with the measured frame. Verify the physical borders and orientation before relying on the saved ratios."
      : "The two border colors suggest the opposite header end. Verify the orientation before relying on the saved ratios.") :
    f.reason === "feed" ? "Several edges could have entered the scanner first." :
    f.reason === "variation" ? "The frame held but the margin ratios changed during repeat checks." :
    f.status === "frame" || !Number.isFinite(f.top_share) ? "The intended offset for this layout is unknown." :
    f.kind === "plain" ? "This preview assumes equal opposing margins." :
    "The design puts " + Math.round(100 * f.top_share) + "% of the combined top and bottom margins above the photo. The adjusted split reaches its limit at 0/100 or 100/0.";
  const cls = "frame-preview" + (f.conflict || uncertain.length || f.inferred ? " warn" : "");
  return h("div", {className: cls, role: "note"},
    h("strong", {}, frameHeading(f), !f.conflict && f.status === "provisional" && f.left_right && f.top_bottom ? " · L/R " + f.left_right + " · T/B " + f.top_bottom : ""),
    widths ? h("div", {}, widths) : null, h("div", {}, note),
    uncertain.length ? h("div", {}, "Possible clipping · " + uncertain.join(", ")) : null,
    f.inferred ? h("div", {}, "Estimated from the design · " + f.inferred + " margin") : null,
    h("div", {}, "Preview only. Saved ratios and grades are unchanged."));
}

const BORDER_EDGES = ["left", "right", "top", "bottom"];
const BACKING_SITES = new Set(["front", "back"].flatMap(side =>
  ["top-left", "top-right", "bottom-left", "bottom-right"].map(corner => side + " " + corner)));

function inspectEdge(source, key) {
  if (!source || !Object.hasOwn(source, key) || source[key] === undefined || source[key] === "") return "";
  return typeof source[key] === "string" && BORDER_EDGES.includes(source[key]) ? source[key] : null;
}

function roundHalfEven(value) {
  const floored = Math.floor(value);
  const frac = value - floored;
  if (Math.abs(frac - 0.5) < 1e-9) return floored % 2 === 0 ? floored : floored + 1;
  return Math.round(value);
}

function parseCanonicalSplit(text) {
  if (typeof text !== "string") return null;
  const m = text.match(/^(0|[1-9]\d?|100)\/(0|[1-9]\d?|100)$/);
  if (!m) return null;
  const first = Number(m[1]), second = Number(m[2]);
  return first + second === 100 ? { first, second, text } : null;
}

function splitText(ratio) {
  const first = roundHalfEven(ratio);
  return first + "/" + (100 - first);
}

function ratiosDiffer(ratio, saved, canonical = null) {
  return !!saved && ((canonical ?? roundHalfEven(ratio)) !== roundHalfEven(saved.first) ||
    Math.abs(ratio - saved.first) > 0.5 + 1e-9);
}

function validCentringGrade(value) {
  return /^(?:[1-9]|10)$/.test(String(value ?? "").trim());
}

function pageUnverified(raw, cardDpi) {
  if (!raw) return false;
  try {
    const page = JSON.parse(raw);
    return !page || typeof page !== "object" || Array.isArray(page) || !Object.keys(page).length ||
      !!page.issue || page.paired !== true ||
      (page.dpi !== 300 && page.dpi !== 600) || (!!cardDpi && String(page.dpi) !== String(cardDpi));
  } catch { return true; }
}

function backingHold(card) {
  if (!card) return false;
  if (card.backing_conflicts && card.backing_conflicts !== "none") return true;
  if (pageUnverified(card.front_backing, card.dpi) || pageUnverified(card.back_backing, card.dpi)) return true;
  const readSites = raw => {
    if (!raw || raw === "none") return [];
    if (typeof raw !== "string") return null;
    const names = [...new Set(raw.split("|"))];
    return names.every(name => BACKING_SITES.has(name)) ? names : null;
  };
  const listed = card.backing_sites ? readSites(card.backing_sites) : [];
  const review = readSites(card.backing_review);
  if (!listed || !review || review.some(site => listed.includes(site))) return true;
  if (typeof backingCoverage === "function") {
    const cov = backingCoverage(card);
    if (cov && (cov.inconsistent || cov.conflicts?.length ||
        [cov.front, cov.back].some(page => page && (page.issue || page.paired !== true)) ||
        (card.backing_sites && !cov.supported))) return true;
  }
  return false;
}

function pairFlagged(card) {
  if (!card) return false;
  if (card.front_file && card.front_file === card.back_file) return true;
  if (/may be of different cards/i.test(String(card.note || ""))) return true;
  if ((card.front_fragment && !card.front_file) || (card.back_fragment && !card.back_file)) return true;
  if (!card.capture_checks) return false;
  try {
    const checks = JSON.parse(card.capture_checks);
    return !Array.isArray(checks) || checks.some(item =>
      !item || typeof item !== "object" || item.code === "pair" || item.code === "reuse");
  } catch { return true; }
}

function disputedReturnState(card) {
  if (!card) return false;
  if (typeof disputedReturn === "function") return disputedReturn(card);
  return card.grading_status === "conflict" || !!card.grading_conflict ||
    (card.grading_status === "returned" && !!(card.specimen_id || card.capture_id) && card.grading_conflict !== "");
}

function savedCenteringState(card) {
  const inferred = inspectEdge(card, "centering_inferred");
  const cropped = inspectEdge(card, "centering_cropped");
  const malformed = inferred === null || cropped === null;
  const lr = parseRatio(card?.centering_left_right);
  const tb = parseRatio(card?.centering_top_bottom);
  const badAxis = raw => raw !== undefined && raw !== null && String(raw).trim() !== "" && !parseRatio(raw);
  const badRatio = badAxis(card?.centering_left_right) || badAxis(card?.centering_top_bottom);
  const hasSavedRatio = !!(lr || tb || (card?.centering_worst && String(card.centering_worst).trim()));
  const hasCentringGrade = !!card && Object.hasOwn(card, "centring_grade") && card.centring_grade !== undefined;
  const centringGradeHeld = hasCentringGrade && !validCentringGrade(card.centring_grade) && hasSavedRatio;
  const review = card?.grade_review;
  const badReview = !!card && Object.hasOwn(card, "grade_review") && review !== undefined &&
    (!review || typeof review !== "object" || Array.isArray(review));
  const rimHeld = !!(card?.edge_review || card?.corner_tip_review);
  const reviewHeld = !!(card?.repeated_margin_review || card?.backing_clearance_review ||
    card?.submission_evidence_review || card?.feed_cut_before_edit);
  // rescan_blocked on an unlinked separate copy only blocks linking it as a rescan.
  // True position holds carry position_conflict/position_review, a linked rescan, or pending second_look.
  const linkedDispute = !!(card?.shared_image || card?.position_conflict || card?.position_review ||
    (card?.duplicate === "rescan" && card?.rescan_blocked) ||
    card?.second_look === "yes" || card?.second_look === "review" ||
    pairFlagged(card) || disputedReturnState(card) || backingHold(card));
  const held = !!(card?.protection || card?.miscut || card?.centering_conflict || card?.measurement_hold ||
    malformed || badRatio || centringGradeHeld || badReview || rimHeld || reviewHeld || linkedDispute ||
    review?.action === "verify" || review?.action === "measure" ||
    review?.edge_status === "sensitive" || review?.edge_status === "incomplete");
  return { inferred: inferred || "", cropped: cropped || "", malformed, held,
    provisional: !!(inferred || cropped || malformed), lr, tb };
}

function validPaperMap(map, width, height) {
  if (!map || !Number.isSafeInteger(map.width) || map.width <= 0 ||
      !Number.isSafeInteger(map.height) || map.height <= 0 ||
      !Array.isArray(map.matrix) || map.matrix.length !== 6 ||
      !map.matrix.every(Number.isFinite)) return false;
  // SVG uses [a,c,b,d,tx,ty]. Only a rigid rotation/translation into the source
  // is a physical guide. Allow one pixel at the outer edge for raster rounding.
  const [a,c,b,d,tx,ty] = map.matrix;
  if (Math.abs(a-d) >= 1e-6 || Math.abs(b+c) >= 1e-6 || Math.abs(Math.hypot(a,c)-1) >= 1e-6) return false;
  return [0, map.width].every(x => [0, map.height].every(y => {
    const px = a*x + b*y + tx, py = c*x + d*y + ty;
    return px >= -1 && px <= width+1 && py >= -1 && py <= height+1;
  }));
}
function validatedInspect(data, card) {
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  if (card?.protection || data.protection || card?.miscut || data.miscut || data.print_frame?.conflict) return null;
  if (data.measured !== true) return null;
  const { width, height } = data;
  if (!Number.isSafeInteger(width) || width <= 0 || !Number.isSafeInteger(height) || height <= 0) return null;
  let w = width, hgt = height, alignment = null;
  if (data.alignment !== undefined) {
    const a = data.alignment;
    if (!validPaperMap(a, width, height)) return null;
    w = a.width;
    hgt = a.height;
    alignment = a;
  }
  const { left: l, right: r, top: t, bottom: b } = data;
  if (![l, r, t, b].every(n => Number.isSafeInteger(n) && n >= 0) ||
      l + r <= 0 || t + b <= 0 || l + r >= w || t + b >= hgt) return null;
  if (Object.hasOwn(data, "observed_borders") && data.observed_borders !== undefined &&
      data.observed_borders !== true) return null;
  if (Object.hasOwn(data, "framed") && data.framed !== undefined && typeof data.framed !== "boolean") return null;
  if (Object.hasOwn(data, "uncertain_edge") && data.uncertain_edge !== undefined &&
      typeof data.uncertain_edge !== "boolean") return null;
  const observed = data.observed_borders === true;
  const framed = data.framed === true;
  const uncertain = data.uncertain_edge === true;
  const inferred = inspectEdge(data, "inferred_edge");
  const cropped = inspectEdge(data, "cropped_edge");
  const feed = inspectEdge(data, "feed_edge");
  if (inferred === null || cropped === null || feed === null) return null;
  if (inferred && cropped) return null;
  if (!observed && (feed || uncertain)) return null;
  if (uncertain && (feed || inferred || cropped)) return null;
  if (inferred && !framed) return null;
  if (observed && framed && cropped) return null;
  if (observed && inferred && feed !== inferred) return null;
  if (observed && cropped && feed !== cropped) return null;
  if (feed && inferred && feed !== inferred) return null;
  if (feed && cropped && feed !== cropped) return null;
  if (feed && !framed && !cropped) return null;

  let lr = data.left_ratio, tb = data.top_ratio;
  if (typeof lr !== "number" || !Number.isFinite(lr) || lr < 0 || lr > 100 ||
      typeof tb !== "number" || !Number.isFinite(tb) || tb < 0 || tb > 100) return null;
  const hasLR = Object.hasOwn(data, "left_right") && data.left_right !== undefined;
  const hasTB = Object.hasOwn(data, "top_bottom") && data.top_bottom !== undefined;
  if (observed ? (!hasLR || !hasTB) : (hasLR !== hasTB)) return null;
  const rawLR = hasLR ? parseCanonicalSplit(data.left_right) : null;
  const rawTB = hasTB ? parseCanonicalSplit(data.top_bottom) : null;
  if ((hasLR && !rawLR) || (hasTB && !rawTB)) return null;
  if (observed && (Math.abs(Math.round(lr * 10) - lr * 10) >= 1e-6 ||
      Math.abs(Math.round(tb * 10) - tb * 10) >= 1e-6)) return null;

  // Legacy servers returned 0..1 fractions on both axes instead of 0..100 percentages.
  // Keep 0..1 percentages intact when they already match the visible border shares,
  // and reject inconsistent non-framed ratios or mismatched canonical server splits.
  let lrFirst, tbFirst;
  if (!framed) {
    const pxL = 100 * l / (l + r), pxT = 100 * t / (t + b);
    const tol = observed ? 0.050001 : 0.6;
    const matchesPct = Math.abs(lr - pxL) <= tol && Math.abs(tb - pxT) <= tol;
    const matchesFrac = !observed && !hasLR && lr <= 1 && tb <= 1 &&
      Math.abs(lr * 100 - pxL) <= 0.6 && Math.abs(tb * 100 - pxT) <= 0.6;
    if (!matchesPct && matchesFrac) {
      lr *= 100;
      tb *= 100;
    } else if (!matchesPct) {
      return null;
    }
    if (rawLR && (rawLR.first !== roundHalfEven(pxL) || Math.abs(rawLR.first - lr) > 0.5 + 1e-9)) return null;
    if (rawTB && (rawTB.first !== roundHalfEven(pxT) || Math.abs(rawTB.first - tb) > 0.5 + 1e-9)) return null;
    lrFirst = rawLR ? rawLR.first : roundHalfEven(Math.abs(lr - pxL) <= 0.06 ? pxL : lr);
    tbFirst = rawTB ? rawTB.first : roundHalfEven(Math.abs(tb - pxT) <= 0.06 ? pxT : tb);
  } else {
    if (rawLR && Math.abs(rawLR.first - lr) > 0.5 + 1e-9) return null;
    if (rawTB && Math.abs(rawTB.first - tb) > 0.5 + 1e-9) return null;
    lrFirst = rawLR ? rawLR.first : roundHalfEven(lr);
    tbFirst = rawTB ? rawTB.first : roundHalfEven(tb);
  }
  const lrText = rawLR ? rawLR.text : `${lrFirst}/${100 - lrFirst}`;
  const tbText = rawTB ? rawTB.text : `${tbFirst}/${100 - tbFirst}`;
  const saved = savedCenteringState(card);
  // Legacy servers did not emit cropped_edge. Preserve a single-pass plain cropped warning
  // from the card only on legacy payloads, never onto modern observed exposures.
  const effectiveCropped = cropped ||
    (!observed && !framed && !inferred && !uncertain && !feed && saved.cropped ? saved.cropped : "");
  // Legacy inferred_edge widths are design estimates, not observed pixel boundaries.
  const canDrawGuides = observed || !inferred;
  return { width, height, w, hgt, l, r, t, b, lr, tb, lrFirst, tbFirst, lrText, tbText,
    alignment, observed, framed, uncertain, feed, inferred, cropped: effectiveCropped, canDrawGuides };
}

function inspectComparison(g, card) {
  const saved = savedCenteringState(card);
  const lrPct = g.lrText, tbPct = g.tbText;
  const lrClipped = g.cropped === "left" || g.cropped === "right";
  const tbClipped = g.cropped === "top" || g.cropped === "bottom";
  const lrInferred = g.inferred === "left" || g.inferred === "right";
  const tbInferred = g.inferred === "top" || g.inferred === "bottom";
  const lrDiffers = !saved.held && ratiosDiffer(g.lr, saved.lr, g.lrFirst);
  const tbDiffers = !saved.held && ratiosDiffer(g.tb, saved.tb, g.tbFirst);
  const differs = lrDiffers || tbDiffers;
  const savedDiff = [
    lrDiffers && "L/R " + splitText(saved.lr.first),
    tbDiffers && "T/B " + splitText(saved.tb.first),
  ].filter(Boolean).join(" · ");
  const hasCaution = !!(g.cropped || g.inferred || g.uncertain || g.feed);
  return { saved, lrPct, tbPct, lrClipped, tbClipped, lrInferred, tbInferred,
    lrDiffers, tbDiffers, differs, savedDiff, hasCaution };
}

function formatInspectAxis(g, label, pct, clipped, inferred, firstVal, secondVal, firstSide, secondSide, compact = false) {
  const tag = clipped || (g.uncertain && !g.framed) ? "visible " :
    (inferred && g.observed) ? "provisional " : "";
  const showVisible = (inferred && g.observed) || (g.uncertain && g.framed);
  const showEst = inferred && !g.observed;
  const a = (showEst && g.inferred === firstSide ? "est. " : "") + firstVal + (compact ? "px" : "");
  const b = (showEst && g.inferred === secondSide ? "est. " : "") + secondVal + (compact ? "px" : " px");
  return `${label} ${tag}${pct} (${showVisible ? "visible " : ""}${a} / ${b})`;
}

function inspectSummary(g, card) {
  const cmp = inspectComparison(g, card);
  const needsSummary = !!(cmp.differs || g.cropped || g.inferred || g.uncertain || g.feed ||
    (g.framed && cmp.saved.held) || ((g.observed || g.framed) && cmp.saved.provisional));
  if (!needsSummary) return null;
  const savedAxes = [
    cmp.saved.lr && "L/R " + splitText(cmp.saved.lr.first),
    cmp.saved.tb && "T/B " + splitText(cmp.saved.tb.first),
  ].filter(Boolean).join(" · ");
  const exposure = [
    formatInspectAxis(g, "L/R", cmp.lrPct, cmp.lrClipped, cmp.lrInferred, g.l, g.r, "left", "right"),
    formatInspectAxis(g, "T/B", cmp.tbPct, cmp.tbClipped, cmp.tbInferred, g.t, g.b, "top", "bottom"),
  ].join(" · ");
  const heading = cmp.differs ? "This scan differs from saved centering" :
    g.uncertain ? (g.framed ? "Feed edge uncertain · provisional" : "Feed edge uncertain · visible borders only") :
    g.cropped ? `Visible borders only · ${g.cropped} edge may be clipped` :
    g.inferred ? (g.observed ? `Estimated ${g.inferred} margin · provisional design-based ratio` :
      `Estimated ${g.inferred} margin · provisional`) :
    g.feed ? `Printed frame intact · ${g.feed} feed edge` :
    cmp.saved.held ? "This scan · saved centering under review" :
    g.framed ? "This scan · printed frame intact" : "This scan · all four borders visible";
  const lines = [exposure];
  if (g.framed) {
    lines.push("Ratios include the printed-frame design adjustment.");
  }
  if (cmp.saved.held) {
    lines.push("Saved centering is under review. These numbers are from this scan only.");
  } else if (cmp.differs && savedAxes) {
    lines.push(`The saved${cmp.saved.provisional ? " provisional" : ""} result is ${savedAxes}.`);
  } else if (savedAxes) {
    if (!cmp.saved.provisional && (g.cropped || g.inferred || g.uncertain)) {
      lines.push(`Saved centering is ${savedAxes} and can combine linked scans of this card.`);
    } else if (g.observed && !g.cropped && !g.inferred && !g.uncertain && cmp.saved.provisional) {
      lines.push(`Saved provisional centering is ${savedAxes} from an earlier or linked pass.`);
    }
  }
  if (g.uncertain) {
    lines.push("Multiple sides could have entered the scanner first, so this scan cannot identify which edge may be clipped.");
  } else if (g.cropped) {
    lines.push(`The ${g.cropped} border may extend beyond the scan. The visible strip cannot establish its full width.`);
  } else if (g.inferred) {
    lines.push(g.observed
      ? `This scan estimated the clipped ${g.inferred} border from the printed design, so that axis ratio is provisional. Visible pixel widths are shown only.`
      : `This legacy scan estimated the ${g.inferred} border width from the printed design rather than returning visible pixels.`);
  } else if (g.feed) {
    lines.push(`The ${g.feed} side is the scanner feed edge, but the printed frame is intact on this scan.`);
  }
  if (!cmp.saved.held && cmp.differs) {
    lines.push("Saved centering can combine linked scans of this card.");
  }
  lines.push(g.canDrawGuides
    ? "The guides show this scan only."
    : `Overlay guides are omitted so the estimated ${g.inferred} border is not projected onto the image.`);
  const cls = "frame-preview exposure-review" + (cmp.hasCaution || cmp.saved.held || !g.canDrawGuides ? " warn" : "");
  return h("div", { className: cls, role: "note" },
    h("strong", {}, heading),
    ...lines.map(text => h("div", {}, text)));
}

function drawOverlay(data, card) {
  const svg = $("center-svg");
  const hud = $("overlay-hud");
  if (!svg || !hud) return;
  svg.replaceChildren();
  hud.classList.remove("warn");
  if (card?.protection || data?.protection) {
    svg.classList.remove("on");
    hud.textContent = "Centering overlay paused for protected card";
    hud.classList.add("on");
    return;
  }
  if (card?.miscut || data?.miscut) {
    svg.classList.remove("on");
    hud.textContent = "Centering paused for miscut review";
    hud.classList.add("on");
    return;
  }
  const frame = data?.print_frame;
  if (frame && (frame.conflict || (frame.paths && data.measured !== true))) {
    const width = Number(data.width), height = Number(data.height);
    if (frame.paths && typeof frame.paths === "object" &&
        Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0) {
      svg.setAttribute("viewBox", "0 0 " + width + " " + height);
      svg.setAttribute("preserveAspectRatio", "none");
      const stroke = Math.max(1.5, Math.min(width, height) / 200);
      for (const [from, to] of Object.values(frame.paths).flat()) {
        for (const [color, size] of [["#17232e", stroke * 1.9], ["#81f9f1", stroke]]) {
          svg.append(svgEl("line", {x1: from[0], y1: from[1], x2: to[0], y2: to[1],
            stroke: color, "stroke-width": size, "stroke-dasharray": (4 * stroke) + " " + (2 * stroke)}));
        }
      }
      svg.classList.add("on");
    } else {
      svg.classList.remove("on");
    }
    hud.textContent = frame.conflict ? "Check orientation · Centering disputed" :
      frame.status === "provisional" ?
      "Preview · L/R " + frame.left_right + " · T/B " + frame.top_bottom : "Frame only · Centering unknown";
    if (frame.conflict || frame.uncertain?.length || frame.inferred) hud.classList.add("warn");
    hud.classList.add("on");
    return;
  }
  const g = validatedInspect(data, card);
  if (!g) {
    svg.classList.remove("on");
    if (data?.measured === true) {
      hud.textContent = "Centering overlay unavailable · invalid geometry";
      hud.classList.add("warn");
    } else if (data?.uncertain_edge === true) {
      hud.textContent = "Feed edge uncertain · centering overlay withheld";
      hud.classList.add("warn");
    } else {
      hud.textContent = "Border lines could not be detected on this front scan";
    }
    hud.classList.add("on");
    return;
  }
  const { width, height, w, hgt, l, r, t, b, alignment } = g;
  if (g.canDrawGuides) {
    const iw = Math.max(0, w - l - r), ih = Math.max(0, hgt - t - b);
    const strokeW = Math.max(2, Math.round(Math.min(w, hgt) * 0.0045));
    const dash = `${strokeW * 3} ${strokeW * 2}`;

    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("preserveAspectRatio", "none");
    const guides = svgEl("g", alignment ? { transform: "matrix(" + alignment.matrix.join(" ") + ")" } : {});
    svg.append(guides);

    // Translucent tint over detected outer borders; mark limited, inferred, feed, or uncertain edges in amber.
    const caution = side => g.uncertain || side === g.cropped || side === g.inferred || side === g.feed;
    const fillOf = side => caution(side) ? "rgba(255, 191, 98, 0.22)" : "rgba(62, 207, 154, 0.22)";
    const strokeOf = side => caution(side) ? "#ffbf62" : "#3ecf9a";
    const boxStroke = g.uncertain ? "#ffbf62" : "#5ef0bd";
    guides.append(
      svgEl("rect", { x: 0, y: 0, width: w, height: t, fill: fillOf("top") }),
      svgEl("rect", { x: 0, y: hgt - b, width: w, height: b, fill: fillOf("bottom") }),
      svgEl("rect", { x: 0, y: t, width: l, height: ih, fill: fillOf("left") }),
      svgEl("rect", { x: w - r, y: t, width: r, height: ih, fill: fillOf("right") }),
      // Full-span dashed guide lines
      svgEl("line", { x1: l, y1: 0, x2: l, y2: hgt, stroke: strokeOf("left"), "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
      svgEl("line", { x1: w - r, y1: 0, x2: w - r, y2: hgt, stroke: strokeOf("right"), "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
      svgEl("line", { x1: 0, y1: t, x2: w, y2: t, stroke: strokeOf("top"), "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
      svgEl("line", { x1: 0, y1: hgt - b, x2: w, y2: hgt - b, stroke: strokeOf("bottom"), "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
      // Inner art box with crisp contrast border
      svgEl("rect", { x: l, y: t, width: iw, height: ih, fill: "none", stroke: "rgba(0,0,0,0.65)", "stroke-width": strokeW * 1.9 }),
      svgEl("rect", { x: l, y: t, width: iw, height: ih, fill: "none", stroke: boxStroke, "stroke-width": strokeW * 1.15 })
    );
    svg.classList.add("on");
  } else {
    svg.classList.remove("on");
  }

  const cmp = inspectComparison(g, card);
  const lrText = formatInspectAxis(g, "L/R", cmp.lrPct, cmp.lrClipped, cmp.lrInferred, l, r, "left", "right", true);
  const tbText = formatInspectAxis(g, "T/B", cmp.tbPct, cmp.tbClipped, cmp.tbInferred, t, b, "top", "bottom", true);
  const savedNote = cmp.saved.held ? "Saved centering under review" :
    cmp.differs ? `Saved ${cmp.saved.provisional ? "provisional " : ""}${cmp.savedDiff}` : "";
  const edgeTag = g.uncertain ? "Feed edge uncertain · provisional" :
    g.inferred ? (g.observed ? `Estimated ${g.inferred} margin · provisional design-based ratio` :
      `Estimated ${g.inferred} margin · provisional`) :
    g.cropped ? `${nice(g.cropped)} edge may be clipped · provisional` :
    g.feed ? `${nice(g.feed)} feed edge · printed frame intact` : "";
  hud.textContent = [
    (cmp.differs || cmp.saved.held) && "This scan",
    g.framed && "Adjusted for the printed frame",
    edgeTag,
    lrText,
    tbText,
    !g.canDrawGuides && "Guides omitted",
    savedNote
  ].filter(Boolean).join(" · ");
  if (cmp.hasCaution || cmp.saved.held || !g.canDrawGuides) hud.classList.add("warn");
  hud.classList.add("on");
}

const BOUNDARY_REASONS = {
  leading_edge: ["Feed edge", "Possible clipping on either face. This corner lies on the estimated feed edge."],
  no_backing: ["Too tight", "Too little scanner backing is visible beside this corner."],
  no_outline: ["No outline", "The paper could not be distinguished from the backing."],
  no_fit: ["No clear edge", "The two edges could not both be located."],
  outside: ["At scan limit", "The fitted tip reaches or crosses the scan limit."],
  unstable: ["Unclear edge", "The edge near this corner varies too much to measure."],
  too_small: ["Too small", "This scan is too small for a corner measurement."]
};

const calibratedScan = card => card.grade_review?.dpi > 0 && card.capture_source !== "photo";
function tipReading(tip, calibrated) {
  if (!tip) return "";
  if (tip.provisional) return "Check";
  if (!tip.point) return BOUNDARY_REASONS[tip.reason]?.[0] || "Unmeasured";
  return calibrated && Number.isFinite(tip.wear_mm) ? `${tip.wear_mm.toFixed(2)} mm` : "Measured";
}

// Scan and loupe images share one coordinate system. Only the SVG viewport changes.
function boundaryGuide(data, corner = "") {
  const size = data.corner_size;
  const x = corner.endsWith("r") ? data.width - size : 0;
  const y = corner.startsWith("b") ? data.height - size : 0;
  const width = corner ? size : data.width, height = corner ? size : data.height;
  const layer = h("span", { className: "boundary-guide" });
  layer.setAttribute("aria-hidden", "true");
  const svg = svgEl("svg", { viewBox: `${x} ${y} ${width} ${height}`, preserveAspectRatio: "none" });
  for (const [side, paths] of Object.entries(data.edges)) {
    if (corner && !corner.includes(side[0])) continue;
    for (const path of paths) {
      const points = path.map(p => p.join(",")).join(" ");
      svg.append(svgEl("polyline", { points, class: "edge-shadow" }), svgEl("polyline", { points }));
    }
  }
  layer.append(svg);
  for (const [code, tip] of Object.entries(data.corners)) {
    if (corner && code !== corner) continue;
    // A hollow diamond marks an unmeasured region at the scan frame. No
    // intersection is invented when the measurement has no coordinates.
    const pin = h("i", { className: "boundary-pin " + (tip.provisional ? "provisional" :
      tip.point ? "measured" : "unknown") });
    pin.style.left = (tip.point ? (tip.point[0] - x) / width * 100 : code.endsWith("r") ? 100 : 0) + "%";
    pin.style.top = (tip.point ? (tip.point[1] - y) / height * 100 : code.startsWith("b") ? 100 : 0) + "%";
    layer.append(pin);
  }
  return layer;
}

function heldFeedEdge(data) {
  return data?.cut_edge && !data.scale_warning && data.cut_edge_candidates?.length === 1 &&
    data.cut_edge_candidates[0] === data.cut_edge && typeof data.feed_review === "string" ? data.feed_review : "";
}

function tipExplanation(data, tip) {
  if (tip?.provisional) return "Possible feed edge. Inspect this tip for wear. It does not count toward coverage.";
  if (tip?.reason === "leading_edge" && heldFeedEdge(data)) return heldFeedEdge(data);
  return BOUNDARY_REASONS[tip?.reason]?.[1];
}

function feedEdgeWarning(data) {
  if (heldFeedEdge(data)) return heldFeedEdge(data);
  if (!data.cut_edge || (data.cut_edge_candidates?.length ?? 0) < 2) return "";
  const sides = new Intl.ListFormat("en", { type: "disjunction" }).format(data.cut_edge_candidates);
  return `The feed edge is uncertain (${sides}). Only tips visible for every possible feed edge count. ` +
    "Check the original image or compare with a photo.";
}

function boundarySummary(data) {
  const legend = h("div", { className: "boundary-legend" },
    h("span", {}, h("i", { className: "edge-key" }), "Detected edge"),
    h("span", {}, h("i", { className: "boundary-pin measured" }), "Measured"),
    data.provisional_corners?.length ? h("span", {}, h("i", { className: "boundary-pin provisional" }),
      "Check tip") : null,
    h("span", {}, h("i", { className: "boundary-pin unknown" }), "Unmeasured"));
  const notes = [];
  if (data.scale_warning) notes.push(data.scale_warning);
  if (data.cut_edge) {
    const edge = data.cut_edge;
    notes.push(feedEdgeWarning(data) ||
      `${edge[0].toUpperCase() + edge.slice(1)} edge may be clipped. Check the edge against a photo or original file.`);
  }
  if (data.tilt_deg != null) {
    const correction = Math.round(-data.tilt_deg * 100) / 100;
    notes.push(data.deskewed ? `Measured after a ${correction}° correction. Guides follow the original scan.`
      : `Try a ${correction}° correction in the workbench. Too little backing for an automatic crop.`);
  }
  if (data.comparison) {
    const { missed, unexpected, distance_px: distances } = data.comparison;
    const offsets = Object.values(distances);
    const summary = [];
    if (missed.length) summary.push(missed.length + " missed");
    if (unexpected.length) summary.push(unexpected.length + " marked as not visible but detected");
    if (offsets.length) summary.push("Largest offset " + Math.max(...offsets) + " px");
    if (summary.length) notes.push(summary.join(" · "));
  }
  if (!Object.values(data.edges).some(paths => paths.length)) {
    notes.push(data.corners.tl.reason === "too_small" ? "Scan too small for inspection." :
      "No clear outline. Leave some scanner backing visible around the card.");
  } else if (data.corners_seen < 4 && !data.cut_edge) {
    notes.push("Select an unmeasured corner to see why it was skipped.");
  }
  return [legend, ...notes.map(text => h("div", { className: "boundary-note" }, text))];
}

// Review loads one face once the collector pauses. Share an in-flight
// request with the outline tool, keeping only the most recent preview.
const boundaryRequests = new Map();
let previewTimer, previewKey;
function requestBoundary(card, key, side = loupeSide) {
  if (!boundaryRequests.has(key)) {
    const url = `/api/card/${encodeURIComponent(card.card_id)}/boundary?side=${side}`;
    const request = api(url).then(data => {
      if (data.side !== side || !data.corners) throw new Error("Scan side changed");
      return data;
    }).finally(() => boundaryRequests.delete(key));
    boundaryRequests.set(key, request);
  }
  return boundaryRequests.get(key);
}
function previewCorners(card, key) {
  const ready = () => selected === card.card_id && stageMode === "card" &&
    reviewPanel === "review" && current() && boundaryCacheKey(current()) === key;
  previewTimer = setTimeout(async () => {
    if (!ready()) return;
    try {
      const data = await requestBoundary(card, key);
      if (!ready()) return;
      if (previewKey && previewKey !== key) delete inspectCache[previewKey];
      previewKey = key;
      inspectCache[key] = data;
      renderLoupe(current());
    } catch {
      // Keep the actual corner crops and the saved counts. The explicit
      // Outline tool offers a retry and the server's diagnostic.
      if (ready()) $("loupe-meta").append(" · Open Outline to retry measurements");
    }
  }, 220);
}

async function loadBoundary(card, key) {
  const wrap = $("sides").querySelector(".scan-wrap");
  const info = $("boundary-info");
  const isCurrent = () => selected === card.card_id && stageMode === "boundary" &&
    current() && key === boundaryCacheKey(current()) && wrap === $("sides").querySelector(".scan-wrap");
  let data = inspectCache[key];
  if (!data) {
    info.textContent = "Finding edges and corners…";
    try {
      data = await requestBoundary(card, key);
      if (!isCurrent()) return;
    } catch (error) {
      if (isCurrent()) info.replaceChildren("Could not inspect this scan. ",
        h("button", { type: "button", className: "small", title: error.message,
          onclick: () => loadBoundary(card, key) }, "Retry"));
      return;
    }
  }
  inspectCache[key] = data;
  wrap.append(boundaryGuide(data));
  info.replaceChildren(...boundarySummary(data));
  const reviewed = Object.keys(data.review?.labels || {}).length;
  if (!data.scale_warning) info.append(h("button", { type: "button", id: "open-defects", className: "small primary",
    onclick: () => openWorkbench(card, key, data, true) }, "Inspect defects"),
    h("button", { type: "button", id: "open-workbench", className: "small",
    onclick: () => openWorkbench(card, key, data) },
    "Boundary workbench" + (reviewed ? " · " + reviewed + "/4 reviewed" : "")));
  renderLoupe(card);
  const media = $("lightbox-media");
  if ($("lightbox").open && media.dataset.key === key) mountLightboxGuides(data, media.dataset.corner);
}

$("inspect-tips").onclick = () => inspectArea("findings", "corners", loupeSide);
function renderLoupe(card) {
  const panel = $("loupe-panel");
  panel.hidden = !!card.protection || !card[loupeSide + "_file"] || !["review", "inspect"].includes(reviewPanel) ||
    stageMode === "findings" || stageMode === "centering";
  if (panel.hidden) {
    clearTimeout(previewTimer);
    lastLoupeKey = "";
    $("loupe-grid").replaceChildren();
    return;
  }
  const count = savedTips(card, loupeSide);
  const inspecting = stageMode === "boundary";
  const requestKey = boundaryCacheKey(card);
  const key = inspecting ? requestKey : "";
  const data = inspectCache[requestKey];
  const calibrated = calibratedScan(card) && !data?.scale_warning;
  $("loupe-title").textContent = nice(loupeSide) + " corners";
  $("inspect-tips").hidden = reviewPanel === "inspect";
  $("loupe-meta").textContent = tipCoverage(data, count, calibrated);
  const targetTip = !data?.scale_warning && limitingTip(card);
  const target = targetTip?.side === loupeSide ? targetTip.code : "";
  const loupeKey = [requestKey, inspecting, !!data, calibrated, reviewPanel, target].join("|");
  if (loupeKey === lastLoupeKey) return;
  lastLoupeKey = loupeKey;
  clearTimeout(previewTimer);
  if (!data && !inspecting && reviewPanel === "review" && panel.isConnected === true &&
      calibrated && card.grade_review?.action !== "verify" && !card.miscut) previewCorners(card, requestKey);

  $("loupe-grid").replaceChildren(...CORNERS.map(([code, shortLbl, fullLbl]) => {
    const src = cornerUrl(card, loupeSide, code);
    const tip = data?.corners[code];
    const reason = tipExplanation(data, tip);
    const reading = tipReading(tip, calibrated);
    const explanation = reason || (tip?.point && calibrated ? `Measured wear · ${reading}` : reading);
    const caption = [nice(card.player) || card.card_id, `${loupeSide} ${fullLbl} corner`, explanation].filter(Boolean).join(" · ");
    const cell = h("button", { type: "button", className: "loupe-cell" + (inspecting ? " inspected" : ""),
      title: explanation || `Click to zoom ${loupeSide} ${fullLbl} corner`,
      ariaLabel: [shortLbl, reading, caption].filter(Boolean).join(" · "),
      onclick: () => openLightbox(src, caption, key, code) });
    cell.dataset.corner = code;
    if (target === code) cell.classList.add("limiting-tip");
    const img = h("img", {
      loading: "lazy",
      alt: `${loupeSide} ${fullLbl} corner`,
      src,
      onerror: () => {
        cell.disabled = true;
        cell.ariaLabel = `${fullLbl} unavailable`;
        cell.replaceChildren(h("span", { className: "loupe-fallback" }, cell.ariaLabel));
      }
    });
    cell.append(h("span", { className: "loupe-image" }, img, inspecting && data && boundaryGuide(data, code)),
      h("span", { className: "tip-label" }, fullLbl.charAt(0) + fullLbl.slice(1).toLowerCase(),
        data && h("strong", { className: !tip?.point || tip?.provisional ? "missing" : "" }, reading)));
    return cell;
  }));
}

function parseRatio(text) {
  const m = String(text || "").trim().match(/^(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)$/);
  if (!m) return null;
  const a = parseFloat(m[1]), b = parseFloat(m[2]);
  const sum = a + b;
  if (!Number.isFinite(a) || !Number.isFinite(b) || sum <= 0) return null;
  if (Math.abs(sum - 100) > 1e-6 && Math.abs(sum - 1) > 1e-6) return null;
  const first = (a / sum) * 100;
  const rounded = roundHalfEven(first);
  return { first, second: 100 - first, worst: Math.max(first, 100 - first), label: `${rounded} / ${100 - rounded}` };
}
function psaCenteringBand(worst) {
  if (worst <= 60) return { label: "PSA 10 ok", tone: "emerald", needle: "" };
  if (worst <= 65) return { label: "PSA 9 max", tone: "gold", needle: "gold" };
  if (worst <= 70) return { label: "PSA 8 max", tone: "warn", needle: "warn" };
  if (worst <= 75) return { label: "PSA 7 max", tone: "warn", needle: "warn" };
  if (worst <= 80) return { label: "PSA 6 max", tone: "alert", needle: "alert" };
  return { label: "Off-centre", tone: "alert", needle: "alert" };
}

function renderCenteringBars(card, inspectData) {
  if (!card) return;
  const cached = inspectData === undefined ? inspectCache[inspectCacheKey(card)] : inspectData;
  const panel = $("centering-panel");
  if (card.protection || cached?.protection) {
    panel.replaceChildren(h("span", {className: "icard-title"}, "Centering paused"),
      h("p", {className: "muted"}, "Automatic centering measurements are paused for protected cards."));
    return;
  }
  if (card.miscut || cached?.miscut) {
    panel.replaceChildren(h("span", {className: "icard-title"}, "Centering paused"),
      h("p", {className: "muted"}, "A miscut can split the printed frame. Check the physical borders on both sides."));
    return;
  }
  const saved = savedCenteringState(card);
  const { lr, tb, held, provisional } = saved;
  const frame = cached?.print_frame;
  const showFrame = !!(frame && (frame.conflict || frame.paths));
  const disputed = !!(card.centering_conflict || frame?.conflict);
  const effectiveHeld = held || disputed;
  // A saved centering ratio can still be useful while other evidence is
  // incomplete. A grade band on either axis would imply clearance to grade.
  const paused = aiGradingPaused(card) || card.grade_review?.action === "rescan";
  const lrProvisional = saved.malformed || saved.inferred === "left" || saved.inferred === "right" ||
    saved.cropped === "left" || saved.cropped === "right";
  const tbProvisional = saved.malformed || saved.inferred === "top" || saved.inferred === "bottom" ||
    saved.cropped === "top" || saved.cropped === "bottom";
  const overall = disputed ? "Under review" :
    !lr && !tb ? "No saved ratios" :
    held ? "Under review" :
    paused ? "Grading paused" :
    provisional ? "Provisional · full border not confirmed" :
    card.centring_grade ? `Centering allows ${allows(card.centring_grade)}` : "";

  const makeAxis = (title, ratio, isProvisional = false) => {
    if (!ratio) return h("div", { className: "balance-item" },
      h("div", { className: "balance-top" }, h("span", { className: "muted" }, title), h("span", { className: "muted" }, "Not measured")),
      h("div", { className: "balance-track" }, h("div", { className: "band-mid" })));
    if (paused || provisional) {
      const top = h("div", { className: "balance-top" },
        h("span", {}, title), h("span", { className: "balance-ratio" }, ratio.label));
      if (isProvisional) top.append(h("span", { className: "badge warn" }, "Provisional"));
      return h("div", { className: "balance-item" }, top);
    }
    const band = psaCenteringBand(ratio.worst);
    // Map 20..80% onto 0..100% track width so PSA 10 (40-60), PSA 9 (35-65), PSA 8 (30-70) read clearly
    const pos = Math.max(2, Math.min(98, ((ratio.first - 20) / 60) * 100));
    return h("div", { className: "balance-item" },
      h("div", { className: "balance-top" },
        h("span", {}, title),
        h("span", { className: "balance-ratio" }, ratio.label),
        h("span", { className: "badge " + band.tone }, band.label)),
      h("div", { className: "balance-track", title: `${title}: ${ratio.label} (${band.label})` },
        h("div", { className: "band band-8" }),
        h("div", { className: "band band-9" }),
        h("div", { className: "band band-10" }),
        h("div", { className: "band-mid" }),
        h("div", { className: "balance-needle " + band.needle, style: `left:${pos}%` })),
      h("div", { className: "balance-legend" }, h("span", {}, "20/80"), h("span", {}, "50/50"), h("span", {}, "80/20")));
  };

  const inspected = validatedInspect(cached, card);
  panel.replaceChildren(
    h("div", { className: "icard-head" },
      h("span", { className: "icard-title" }, "Centering"),
      h("span", { className: "muted", style: "font-size:12px" }, overall || "PSA 10 \u226460/40 \u00b7 PSA 9 \u226465/35 \u00b7 PSA 8 \u226470/30")));
  if (disputed) {
    panel.append(h("div", { className: "muted", style: "font-size:12.5px" },
      "Saved centering is disputed. Check the physical borders and orientation before relying on a ratio."));
  } else if (held && (lr || tb)) {
    panel.append(h("div", { className: "muted", style: "font-size:12.5px" },
      "Saved centering is under review. Check the scans and measure again before relying on a ratio."));
  } else if (lr || tb) {
    panel.append(h("div", { className: "balance-grid" },
      makeAxis("Left / Right", lr, lrProvisional),
      makeAxis("Top / Bottom", tb, tbProvisional)));
  } else if (!showFrame) {
    panel.append(h("div", { className: "muted", style: "font-size:12.5px" },
      "Centering unavailable. Open the centering overlay to check for a printed frame."));
  }
  const inspectNote = inspected && inspectSummary(inspected, card);
  if (inspectNote) {
    panel.append(inspectNote);
  } else if (!effectiveHeld && provisional) {
    panel.append(h("div", { className: "frame-preview warn", role: "note" },
      h("strong", {}, saved.cropped ? `Provisional · ${saved.cropped} edge may be clipped` :
        `Provisional · estimated ${saved.inferred} margin`),
      h("div", {}, saved.cropped
        ? `The ${saved.cropped} border may continue past the scan, so the full paper width was not measured.`
        : `The ${saved.inferred} border width was inferred from the printed design.`),
      h("div", {}, "Check the physical borders or link an opposite scan before relying on this split.")));
  }
  if (showFrame) panel.append(frameSummary(frame));
}

// A bound is a supported upper limit for the visible areas only. Never
// promote a generic ceiling from an older response to a paused grade.
function partialEvidence(card) {
  const r = card.grade_review, coverage = backingCoverage(card);
  if (!coverage?.supported || coverage.inconsistent || coverage.conflicts?.length ||
      card.protection || card.miscut || card.centering_conflict || card.measurement_hold ||
      card.capture_source === "photo" || hasRimChecks(card) ||
      !card.front_file || !card.back_file || card.front_file === card.back_file ||
      r?.ai_paused !== true || r.prediction !== null || r.conflict !== false ||
      !["rescan","inspect","optional"].includes(r.action) ||
      !Number.isFinite(r.dpi) || r.dpi <= 0 || Number(card.dpi) !== r.dpi ||
      !Number.isInteger(r.evidence_limit) || r.evidence_limit < 1 || r.evidence_limit >= 10 ||
      r.evidence_limit !== r.ceiling || Number(card.scan_grade) !== r.ceiling) return null;
  const {supported, front, back} = coverage;
  if ([front, back].some(page => page && (page.issue || page.paired !== true))) return null;
  for (const field of [card.backing_sites, card.backing_review]) {
    if (field && field !== "none" && new Set(field.split("|")).size !== field.split("|").length) return null;
  }
  for (const side of SCAN_FACES) {
    const count = r[side + "_corners"];
    if (!Number.isInteger(count) || count < 1 || count > 4 ||
        supported.filter(site => site.startsWith(side + " ")).length > count) return null;
  }
  return {bound:r.evidence_limit, count:supported.length};
}

function renderGradeReview(card) {
  const panel = $("grade-review"), r = card.grade_review;
  $("grade-details").hidden = !!card.protection;
  panel.hidden = !r || !!card.protection;
  panel.replaceChildren();
  if (panel.hidden) return;
  const label = { high: "High", moderate: "Moderate", low: "Low", unrated: "Unrated" }[r.level];
  const why = Array.isArray(r.explanation?.factors) ? r.explanation : null;
  const action = { verify: "Check the scan pair", rescan: "Rescan recommended", optional: "Rescan optional",
    inspect: "Inspect in hand", measure: "Check saved scans" }[r.action];
  const metric = (name, value) => h("div", {}, h("dt", {}, name), h("dd", {}, value ?? "—"));
  const count = n => n == null ? "—" : n + "/4";
  if (aiGradingPaused(card)) {
    const factors = r.action === "verify" ? [] : why?.factors || [];
    const partial = partialEvidence(card);
    panel.append(h("h3", {}, "Review scan evidence"), h("p", {}, gradeSummary(card).reason),
      h("dl", {className:"review-metrics"}, metric("Front tips", count(r.front_corners)),
        metric("Back tips", count(r.back_corners)), metric("Resolution", r.dpi ? Math.round(r.dpi) + " dpi" : null),
        partial && metric("Confirmed backing", partial.count + "/8")),
      ...(partial ? [h("p", {className:"review-warning"}, "At most " + partial.bound +
        " from visible areas. Unseen damage could lower this limit. Automatic grading is paused.")] : []),
      h("div", {className:"grade-factors"}, ...factors.map(factor => gradeFactor(card, factor))));
    const next = gradeActionButton(card, true);
    if (next) panel.append(next);
    return;
  }
  const heading = h("div", { className: "icard-head" },
    h("span", { className: "icard-title" }, r.prediction == null ? "Scan confidence" : "Grade confidence"),
    h("span", { className: "grade-level " + r.level }, label));
  const evidence = h("dl", { className: "review-metrics" },
    metric("AI estimate", r.prediction), metric("Scan limit", r.ceiling),
    metric("Front tips", count(r.front_corners)), metric("Back tips", count(r.back_corners)));
  const warnings = (Array.isArray(r.warnings) ? r.warnings : []).map(text => h("div", { className: "review-warning" }, captureAdvice(text)));
  const range = modelRangeText(card.review_summary?.interval);
  const detail = h("details", { className: "review-detail" },
    h("summary", {}, "How to read this" + (r.dpi ? " · " + Math.round(r.dpi) + " dpi" : "")),
    h("p", {}, "Confidence depends on how many corners are visible, scan resolution and how much the result changes when a feed edge is excluded." +
        (r.prediction == null ? " No AI estimate is available." : " It also accounts for how widely the model spreads its predictions.")),
    range && h("p", {}, range + ". This is the narrowest range around the estimate containing at least 80% of the model’s probability. Actual grades can fall outside it."),
    why ? warnings : null,
    card.condition_note && (!why || r.dpi) ? h("p", {}, card.condition_note) : null);
  const next = h("div", { className: "review-next" },
    h("div", {}, h("b", {}, why ? "Would another scan help?" : action),
      h("div", {}, captureAdvice(why?.outlook || r.advice)),
      why && (r.action === "rescan" || r.action === "optional") && h("p", {className: "grade-tip"}, captureAdvice(r.advice))));
  const button = gradeActionButton(card, true);
  if (button) next.append(button);
  else if (card.front_file) next.append(reviewButton("See findings", () => inspectArea("findings")));
  panel.append(heading, evidence);
  if (why) {
    panel.append(h("p", {className: "grade-support"}, captureAdvice(why.support)),
      h("p", {className: "grade-basis"}, why.basis),
      h("div", {className: "grade-factors"}, ...[...why.factors]
        .sort((a, b) => Number(b.binding) - Number(a.binding))
        .map(factor => gradeFactor(card, factor))));
  } else {
    panel.append(h("div", {className: "review-limits"}, r.limiter, ...warnings));
  }
  panel.append(next, detail);
}

function renderAiPanel(card) {
  $("ai-panel").hidden = aiGradingPaused(card) || hasSharedScan(card) || !!(state.mac_reader_only && !card.ai_grade);
  if ($("ai-panel").hidden) {
    $("ai-panel").replaceChildren();
    return;
  }
  const probs = card.ai_prob_map && Object.keys(card.ai_prob_map).length ? card.ai_prob_map : null;
  const hasAi = !!card.ai_grade;
  const head = h("div", { className: "icard-head" },
    h("div", {},
      h("span", { className: "icard-title" }, "AI estimate"),
      card.ai_model ? h("span", { className: "muted", style: "font-size:11.5px;margin-left:8px" }, card.ai_model) : null),
    !state.mac_reader_only && h("button", {
      id: "aigrade-card",
      className: hasAi ? "small" : "small primary",
      type: "button",
      disabled: aiGradingCard || !card.front_file,
      onclick: aiGradeCurrentCard
    }, aiGradingCard ? "Grading \u2026" : hasAi ? "Grade again" : "Grade this card"));

  if (hasAi && !probs) {
    const mean = card.ai_expected ? " · Mean " + Number(card.ai_expected).toFixed(2) : "";
    $("ai-panel").replaceChildren(head,
      h("strong", {}, "Saved estimate " + card.ai_grade + mean),
      h("p", {className:"grade-support"}, "The individual grade probabilities weren’t saved."));
    return;
  }
  if (!hasAi) {
    $("ai-panel").replaceChildren(
      head,
      h("div", { className: "muted", style: "font-size:12.5px" },
        card.front_file
          ? state.grader?.reachable === false
            ? "The AI grader is offline. You can still inspect the scan and record your own grade."
            : "The AI grader estimates the chance of each PSA grade from 1 to 10."
          : "This card has no front scan to grade."));
    return;
  }

  const gInt = Number(card.ai_grade);
  const expVal = card.ai_expected ? Number(card.ai_expected).toFixed(2) : gInt.toFixed(2);
  const pModal = Number(probs[String(gInt)] || 0);
  const pWithin1 = [gInt - 1, gInt, gInt + 1]
    .filter(k => k >= 1 && k <= 10)
    .reduce((acc, k) => acc + Number(probs[String(k)] || 0), 0);
  const pVals = Array.from({ length: 10 }, (_, idx) => Number(probs[String(idx + 1)] || 0));
  const maxP = Math.max(...pVals, 0.01);

  const hero = h("div", { className: "ai-hero" },
    h("div", { className: "ai-grade-badge" },
      h("span", { className: "lbl" }, "Grade"),
      h("span", { className: "val" }, String(gInt))),
    h("div", { className: "ai-summary" },
      h("div", { className: "exp" }, `Model average ${expVal}`),
      h("div", { className: "muted" },
        `${modelPercent(pModal)} at grade ${gInt} \u00b7 ${modelPercent(pWithin1)} within one grade`)));

  const bars = h("div", { className: "ai-bars" }, ...pVals.map((p, idx) => {
    const g = idx + 1;
    const barH = p > 0 ? Math.max(4, Math.round((p / maxP) * 100)) : 0;
    const cls = "ai-col" + (g === gInt ? " modal" : "");
    const chance = Math.round(p * 10000) / 100;
    const label = chance > 0 && chance < 100 ? chance + "%" : modelPercent(p);
    return h("div", { className: cls, title: "PSA " + g + ": " + label },
      h("span", { className: "ai-pct" }, p > 0 ? modelPercent(p) : "\u00b7"),
      h("div", { className: "ai-track" }, h("div", { className: "ai-fill", style: `height:${barH}%` })),
      h("span", { className: "ai-g" }, String(g)));
  }));

  const model = modelQuote(card);
  let evNode;
  if (model?.above) {
    evNode = h("div", {className:"review-warning"},
      "The model includes grades above the scan limit. This hypothetical estimate is excluded from submission recommendations.");
  } else if (model?.complete) {
    const expected = quotedGrade(card) ? "Expected" : "Hypothetical";
    evNode = h("div", { className:"ai-ev" },
      h("div", { className:"ai-ev-item" },
        h("div", {className:"k"}, "Expected graded value"),
        h("div", {className:"v"}, money(model.value / 100))),
      h("div", { className:"ai-ev-item" },
        h("div", {className:"k"}, expected + " gain vs. " + (model.personal ? "your value" : "raw") +
          " after the " + moneyShort(model.fee / 100) + " fee"),
        h("div", {className:"v " + (model.net >= 0 ? "pos" : "neg")},
          (model.net >= 0 ? "+" : "−") + money(Math.abs(model.net) / 100))),
      h("div", { className:"ai-ev-item" },
        h("div", {className:"k"}, "Estimated profit chance / PSA 8 or better"),
        h("div", {className:"muted"}, "Exact price coverage 100%"),
        h("div", {className:"v"}, modelPercent(model.profit) + " / " + modelPercent(model.high))));
  } else {
    const pct = model?.coverage == null ? null : Math.round(model.coverage * 10000) / 100;
    evNode = h("div", {className:"muted"}, model
      ? "Exact price coverage " + (pct == null || pct >= 100 ? "incomplete" : pct + "%") +
        ". Every grade with a chance of occurring needs its own quote to estimate a gain."
      : priceUnconfirmed(card) ? "Verify the current prices before estimating a gain." :
        "Add raw and graded prices to estimate the gain after fees.");
  }

  $("ai-panel").replaceChildren(head, hero, bars, evNode);
}

function renderLadder(card) {
  // Quotes and net amounts come from the server. Its fallback price may be for a lower
  // grade, so label only the actual grade and keep higher sales visible for comparison.
  const unconfirmed = priceUnconfirmed(card), ladder = unconfirmed ? [] : card.ladder || [];
  const settings = state.settings || {};
  const summary = gradeSummary(card), selectedGrade = quotedGrade(card);
  const maxPrice = Math.max(...ladder.map(rung => amount(rung.price) || 0), 0);
  const rungs = ladder.map(rung => {
    const raw = rung.grade === "raw", field = raw ? "price_ungraded" : "price_psa" + rung.grade;
    const price = Object.hasOwn(card, field) ? priceAt(card, rung.grade) : amount(rung.price);
    const above = !raw && (rung.ruled_out || aboveScanLimit(card, rung.grade));
    const quote = !raw && !above && quoteCents(rung.net) != null && quoteComparison(card, rung.grade, price);
    const net = quote && quote.gain != null ? quote.gain / 100 : null;
    const matched = !raw && String(summary.grade) === rung.grade;
    const upside = !above && !matched && rung.mark === "long" && longShot(card) && Number(rung.grade) === quotedGrade(card, true);
    let netText = "\u2014", netCls = "";
    if (raw) netText = price ? "Baseline" : "No raw price";
    else if (above && price > 0) netText = "Excluded · hypothetical price";
    else if (price > 0 && net !== null && rawQuote(card)) {
      netText = (net > 0 ? "+" : net < 0 ? "−" : "") + money(Math.abs(net)) + " net";
      if (!selectedGrade) netText += " · hypothetical";
      else netCls = net >= (settings.min_gain || 0) ? "pos" : net < 0 ? "neg" : "";
    }
    const barW = maxPrice > 0 && price ? Math.max(8, Math.round((price / maxPrice) * 100)) : 0;
    return h("div", { className: "rung" + (above ? " out" : matched ? " judged" : upside ? " upside" : ""),
        title: above ? "Above the measured scan limit" : "" },
      h("div", { className: "rung-top" },
        h("span", { className: "rung-grade" }, raw ? "Raw" : "PSA " + rung.grade),
        matched && h("span", { className: "rung-tag judged" }, gradeNames[summary.source]),
        upside && h("span", { className: "rung-tag upside" }, "Long shot"),
        above && h("span", { className: "rung-tag out" }, "Above limit")),
      h("div", { className: "rung-price" + (price ? "" : " empty") }, reviewPrice(price)),
      h("div", { className: "rung-net " + netCls }, netText),
      !above && barW > 0 && h("div", { className: "rung-bar" }, h("i", { style: `width:${barW}%` })));
  });

  const identity = [card.year, card.brand, card.card_number && "#" + card.card_number, card.player].filter(Boolean).join(" ");
  const query = identity && card.miscut ? identity + " miscut" : identity;
  const lookup = h("div", { id: "lookup", style: "margin-top:12px;font-size:12px;color:var(--muted)" },
    ...(query ? [
      "Comps: ",
      h("a", { target: "_blank", rel: "noopener", href: "https://www.ebay.com/sch/i.html?LH_Sold=1&LH_Complete=1&_nkw=" + encodeURIComponent(query) }, "eBay Sold"),
      " \u00b7 ",
      h("a", { target: "_blank", rel: "noopener", href: "https://www.psacard.com/auctionprices/search?q=" + encodeURIComponent(query) }, "PSA Auction Prices")
    ] : ["Identify the card to look up comps."]),
    card.price_product ? h("span", {}, " \u00b7 Source: " + card.price_product.replace(/^price guide: /, "")) : null);

  $("ladder-panel").replaceChildren(
    h("div", { className: "icard-head" },
      h("span", { className: "icard-title" }, "Price by grade"),
      h("span", { className: "muted num", style: "font-size:12px" }, unconfirmed ? "Check the guide match first" :
        `Net vs raw after ${money(settings.fee || 0)} fee`)),
    h("div", { className: "ladder-grid" + (maxPrice >= 1000 ? " large" : "") }, rungs),
    lookup, reviewButton("Edit prices", () => {
      selectReviewPanel("details");
      $("edit-details").open = true;
      const field = $("f_price_" + (rawQuote(card) ? "psa8" : "ungraded"));
      field.scrollIntoView({block: "center"});
      field.focus({preventScroll: true});
    }));
}

function fillDetail(fields) {
  const card = current();
  if (!card) return;
  $("dcode").textContent = nice(card.player) || "Unidentified card";
  const shared = hasSharedScan(card);
  $("card-grading").hidden = !state.home?.grading_center || isRescan(card) || !!card.protection || shared;
  $("remeasure").hidden = !!card.protection || shared;
  $("change-protection").textContent = card.protection ? "Confirm loose card" : "Mark as protected";
  $("own-grade-help").textContent = aiGradingPaused(card)
    ? "Your grade is a personal record. Automatic grading stays paused."
    : "Your grade takes priority in the value comparison. Clear it to use the estimate again.";
  $("card-grading").onclick = () => { if (!hasSharedScan(card)) openGradingCenter(card.card_id); };
  $("find-card").hidden = !state.home?.storage || isRescan(card);
  $("find-card").onclick = () => openStorage("card", {cid:card.card_id});
  $("edit-card").replaceChildren(collectionIcon("edit"), h("span", {}, card.card_code ? "Edit" : "Add details"));
  $("edit-card").setAttribute("aria-label", card.card_code ? "Edit card details and prices" : "Add details and prices");
  const set = [card.year, nice(card.brand), card.card_number && "#" + card.card_number].filter(Boolean).join(" ");
  $("did").textContent = [set, nice(card.team)].filter(Boolean).join(" · ");
  $("location-line").textContent = [cardLocation(card),
    !card.location && place(card) && place(card) + " in its stack"].filter(Boolean).join(" · ");
  $("dmeta").textContent = [
    card.card_id, $("location-line").textContent,
    card.card_code,
    card.card_size && `${card.card_size} size`,
    card.scanned_at && "scanned " + card.scanned_at.slice(0, 16).replace("T", " "),
    card.dpi && card.dpi + " dpi",
    card.read_by && "read by " + card.read_by
  ].filter(Boolean).join(" \u00b7 ");

  const list = detailList;
  const index = list.indexOf(selected);
  $("stack-position").textContent = index < 0 ? "" : (index + 1).toLocaleString() + " of " + list.length.toLocaleString();
  $("desk-nav").hidden = list.length < 2 || index < 0;
  renderFilmstrip(list, index);
  $("prev").disabled = index <= 0;
  $("next").disabled = index < 0 || index >= list.length - 1;

  // the two sides of the card (the images are not made again at every poll)
  renderInspection(card);

  renderCardReview(card);

  renderDecision(card);

  const hasVisualDup = renderDuplicateCompare(card);
  renderCenteringBars(card);
  renderGradeReview(card);
  renderAiPanel(card);
  renderLadder(card);

  const copies = card.card_code ? state.cards.filter(other => other.card_code === card.card_code && !isRescan(other)).length : 0;
  const facts = [
    card.protection && (card.protection === "detected" ? "Holder detected" : "Protected card"),
    card.card_size && card.card_size !== "standard" && `${card.card_size} card`,
    copies > 1 && (copyName(card) || `${copies} copies in library`),
    card.dpi && `${card.dpi} dpi scan`,
    card.rarity && `Rarity: ${card.rarity}`,
    card.category && `Category: ${card.category}`
  ];
  $("facts").replaceChildren(...facts.filter(Boolean).map(text => h("span", { className: "badge" }, text)));

  $("notices").replaceChildren(
    pairForCard(card.card_id) ? h("div", {className:"notice warn"},
      "The front and back may belong to different cards. ",
      h("button", {type:"button", className:"small", onclick:() => reviewDraft(card.card_id)}, "Review both scans")) : "",
    card.set_aside ? h("div", { className: "notice alert" }, (card.kept_apart === "yes" ? "Kept apart: " : `Set aside${place(card) ? " (" + place(card) + ")" : ""}: `) + setAsideReason(card) + " ",
      h("button", { className: "small", onclick: () => keptApart([card], card.kept_apart === "yes" ? "" : "yes") }, card.kept_apart === "yes" ? "Undo" : "Done")) : "",
    (aiGradingPaused(card) || card.grade_review || card.own_grade || card.ai_grade) ? "" : (card.scan_grade ? h("div", { className: "notice" }, h("b", {}, Number(card.scan_grade) >= 10 ? "From the scan: looks like a 9 or 10. " : `From the scan: looks like a PSA ${card.scan_grade} at most. `),
      (card.centring_grade && card.condition_grade && card.centring_grade !== card.condition_grade
        ? `Lower of centering (${allows(card.centring_grade)}) and corners/border (${allows(card.condition_grade)}). ` : "")
      + "Found: " + scanLimits(card) + (cornersSeen(card) ? " (" + cornersSeen(card) + ")" : "") + ". A scan cannot show surface gloss or fine scratches.")
      : h("div", { className: "notice warn" }, h("b", {}, "From the scan: not measured. "),
        notMeasured(card)[0].toUpperCase() + notMeasured(card).slice(1) + "."
        + (cornersSeen(card) ? " " + cornersSeen(card)[0].toUpperCase() + cornersSeen(card).slice(1) + "." : ""))),
    watched(card) ? h("div", { className: "notice alert" }, "Watchlist: " + watched(card)) : "",
    card.identify_note ? h("div", { className: "notice warn" }, "Reading: " + card.identify_note, " ",
      h("button", { className: "small", onclick: editCard }, "Edit details")) : "",
    card.status === "needs_review" && card.note ? h("div", { className: "notice warn" },
      card.note === "no back image" ? "Front only. Check the back in person before deciding on a grade." : "Scan: " + card.note) : "",
    !card.review_summary && worthGrading(card) ? h("div", { className: "notice good" }, `Worth grading if PSA ${card.judged_grade}: est. +${money(gain(card))} after fee.`
      + (card.price_ungraded ? "" : " (No ungraded price on file.)")
      + (card.scan_grade ? " Inspect edges and surface in hand before submitting." : " Its scan says nothing of its condition: look at it in hand.")) : "",
    !card.review_summary && longShot(card) ? h("div", { className: "notice" }, `Pays only as PSA ${card.long_grade}: about +${money(gain10(card))} after fee`
      + (gain(card) !== null ? ` (vs ${money(gain(card))} as PSA ${card.judged_grade}).` : ".")) : "",
    !card.review_summary && card.grading_note ? h("div", { className: "notice" }, "Grading: nothing is said of what it earns, as " + card.grading_note + ".") : "",
    closerLook(card) && !card.grade_review ? h("div", { className: "notice warn" }, h("b", {}, "Closer look: "), card.closer_look + ". Use photos or existing files to check both sides"
      + (place(card) ? ` (${card.batch}, ${place(card)}).` : ".")) : "",
    card.price_note ? h("div", { className: "notice" }, "Prices: " + card.price_note) : "",
    card.same_as && !hasVisualDup ? sameNotice(card) : "");

  $("grades").replaceChildren(...Array.from({ length: 10 }, (_, i) => String(i + 1)).map(grade =>
    h("button", { type: "button", className: card.own_grade === grade ? "on" : "", ariaPressed: String(card.own_grade === grade),
      ariaLabel: "My grade " + grade, onclick: () => save({ own_grade: card.own_grade === grade ? "" : grade }) }, grade)),
    h("button", { type: "button", title: "Remove my grade", ariaLabel: "Clear my grade", disabled: !card.own_grade, onclick: () => save({ own_grade: "" }) }, "Clear"));

  fillEditFields(card, fields);
}

function reviewPossibleCopies() {
  if (!view.length) return;
  openDetail(view[0].card_id,view.map(c => c.card_id));
  selectReviewPanel("details");
  $("dup-compare").scrollIntoView({block:"start"});
}

function renderDuplicateCompare(card) {
  const panel = $("dup-compare");
  if (!panel) return false;
  if (positionConflict(card)) {
    panel.hidden = false;
    panel.replaceChildren(h("strong",{},"Check feeder positions"),centerText(card.rescan_blocked),
      centerButton("Review copies", () => showPositions(card),"primary"));
    return true;
  }
  const other = card.same_as && centerCards().get(card.same_as);
  if (!other) { panel.hidden = true; panel.replaceChildren(); return false; }
  panel.hidden = false;

  const sideBox = (label, item) => h("div", {className:"dup-side"},
    h("div", {className:"dup-meta"}, h("b", {}, label), item.card_id),
    ...["front","back"].map(side => {
      const title = label + " · " + item.card_id + " · " + nice(side);
      if (!item[side + "_file"]) return centerText("Missing " + side);
      return h("button", {type:"button",className:"dup-face",ariaLabel:title,
        onclick:() => openLightbox(imageUrl(item,side),title)},
        h("img", {className:"dup-thumb",alt:title,src:imageUrl(item,side,500)}),nice(side));
    }),
    h("div", {className:"dup-meta"}, [item.batch, item.dpi && `${item.dpi} dpi`,
      item.scanned_at && scannedAt(item)].filter(Boolean).join(" · ")));

  const status = card.duplicate === "rescan" ? "Linked rescan. Only the original counts." :
    card.duplicate === "copy" ? "Separate copies. Both count." : "Similar design. Physical copy unconfirmed.";
  const message = centerText("Compare the front and back for matching wear and print marks. Keep both if unsure.");
  const actions = h("div", {className:"dup-actions"});
  const selection = freezeCards([card.card_id]), comparison = freezeCards([other.card_id]);
  const visible = () => selected === card.card_id && !panel.hidden &&
    panel.children[panel.children.length-1] === actions && current()?.same_as === other.card_id;
  const review = reviewCopy(card, other, visible);
  const ready = () => visible() &&
    !cardEdits.has(card.card_id) && !cardEdits.has(other.card_id) &&
    sameSelection(selection,[card.card_id]) && sameSelection(comparison,[other.card_id]);
  let saving = false, confirm = null, ask = null;
  async function decide(duplicate, button) {
    if (saving || secondClick) return;
    if (!ready()) {
      message.textContent = "One of these cards changed. Check both again before deciding.";
      return;
    }
    saving = true;
    button.disabled = true;
    message.textContent = "Saving…";
    try {
      const outcome = duplicate === "rescan" ?
        await confirmReviewedCopy(card, other, review, () => confirm === button && button.isConnected !== false) :
        await confirmCards("/api/duplicates/confirm",selection,[card.card_id],
          {duplicate,comparison:comparison._versions});
      await refreshAfterSave("Copy decision saved");
      if (selected === card.card_id && current()) fillDetail(false);
      offerUndo(outcome.to_confirm ? "Choose the original in Rescan Center." :
        duplicate === "copy" ? "Kept both copies." : "Rescan linked to " + other.card_id + ".",outcome.activity_id);
    } catch (error) {
      await selectionError(error);
      if (selected === card.card_id && current()) renderDuplicateCompare(current());
    }
  }
  if (card.duplicate) {
    actions.append(centerButton("Undo decision", () => save({duplicate:""})));
  } else {
    if (review.issue) message.textContent = review.issue;
    else {
      ask = copyButton("Same card", () => {
        if (saving || !review.ready()) return;
        message.textContent = verifyCopy(card, other);
        const accept = copyButton("Confirm rescan", () => decide("rescan",accept), "primary");
        confirm = accept;
        actions.replaceChildren(accept, centerButton("Cancel", () => renderDuplicateCompare(current())));
      });
      ask.disabled = true;
      actions.append(ask);
    }
    const keep = copyButton("Separate copy", () => decide("copy",keep));
    actions.append(keep);
  }
  actions.append(centerButton("Open earlier card", () => openDetail(other.card_id),"ghost"));
  const files = fileComparison(card);
  if (files && card.same_files_as !== other.card_id) {
    files.append(" ", h("button", {type:"button",className:"small",
      onclick:() => openDetail(card.same_files_as)}, "View " + card.same_files_as));
  }
  panel.replaceChildren(h("div", {className:"icard-head"},h("span", {className:"icard-title"}, "Compare copies")),
    centerText(status), ...(files ? [files] : []),
    h("div", {className:"dup-grid"}, sideBox("This scan",card),sideBox("Earlier card",other)));
  const placement = h("div",{hidden:true});
  if (!card.duplicate) panel.append(placement,message);
  panel.append(actions);
  if (ask) review.observe(panel,"both",(ok,warning,data) => {
    if (saving) return;
    showCopyPlacement(placement,data,card,other);
    (confirm || ask).disabled = !ok;
    message.textContent = warning || (confirm ? verifyCopy(card, other) :
      "Check both faces for matching wear and print marks. Keep separate copies if unsure.");
  });
  return true;
}

function sameNotice(card) {
  const other = h("a", { href: "#", onclick: event => { event.preventDefault(); openDetail(card.same_as); } }, card.same_as);
  const decide = (label, duplicate, title) => h("button", { className: "small", title, onclick: () => save({ duplicate }) }, label);
  if (card.duplicate === "rescan")
    return h("div", { className: "notice" }, "A rescan of ", other, ": hidden from the library. ", decide("Undo", ""));
  if (card.duplicate === "copy")
    return h("div", { className: "notice" }, "Another copy of ", other, ". ", decide("Undo", ""));
  return h("div", {className:"notice warn"}, "Similar design to ", other,
    ". Reload both records to compare them before linking scans.");
}

function askKeepCopies() {
  const ids = view.map(card => card.card_id);
  const proposal = freezeCards(ids);
  $("bulk").replaceChildren("Keep " + cardsOf(ids.length) + " as separate physical copies? ",
    h("button", { className:"primary small", onclick:() => keepCopies(proposal) }, "Keep separate"), " ",
    h("button", { className: "small", onclick: renderGrid }, "Cancel"));
}

async function keepCopies(proposal) {
  try {
    const answer = await confirmCards("/api/duplicates/confirm", proposal, view.map(c => c.card_id), {duplicate:"copy"});
    offerUndo(cardsOf(answer.changed) + " kept separately.", answer.activity_id);
    await refreshAfterSave();
  } catch (error) { await selectionError(error); }
}

const REFRESH_FIELDS = ["year", "brand", "card_number", "player", "duplicate", "value", "miscut", "protection",
  ...PRICE_FIELDS];
// Keep the most recent input visible during background refreshes. Serializing writes per card
// also keeps a slow earlier edit from overwriting a correction made a moment later.
const cardEdits = new Map();
// What each edit was made on: the card as it was shown
const editRests = new WeakMap();
// What each field was filled from: the card as it was, and the text. The field keeps that card while a refresh
// updates the rest of the drawer. Only a successful edit from this tab may advance it in place.
const inputFilled = new WeakMap();
// Are the identity and these fields as they were? What this page has saved itself since (``ours``) is no change to it
const unchanged = (fields, from, card, ours = {}) => [...identityFields, ...fields].every(key =>
  (from[key] || "") === (card[key] || "") || (key in ours && (ours[key] || "") === (card[key] || "")));
function fillEditFields(card, reset) {
  const failed = cardEdits.get(card.card_id)?.failed;
  for (const input of document.querySelectorAll("#detail [data-field]")) {
    const field = input.dataset.field;
    if (!reset && document.activeElement === input) {
      // A decision, a grade or a measurement came in. What is being typed rests on none of them, so it is not outdated
      const filled = inputFilled.get(input);
      if (filled && unchanged([field], filled.card, card)) inputFilled.set(input, {...filled, card});
      continue;
    }
    input.value = editValue(card, field);
    inputFilled.set(input, {card: failed?.[field]?.from ?? card, text: input.value});
  }
  if (failed && Object.keys(failed).length) showEditStatus(card.card_id);
}

function saveInput(input) {
  const card = current(), field = input.dataset.field;
  if (card && editValue(card, field) !== input.value.trim())
    return save({[field]:input.value}, inputFilled.get(input)?.card);
}

function editValue(card, field) {
  const edits = cardEdits.get(card.card_id);
  return edits?.pending.findLast(change => field in change)?.[field] ?? edits?.failed[field]?.value ??
    (field.startsWith("price_") && priceUnconfirmed(card) ? "" : card[field]) ?? (field === "status" ? "ok" : "");
}
const pairForCard = id => identityQueue().items.find(item => item.card_id === id && item.check_pair);
const needsIdentityCheck = (id, changes) => [...identityFields, "team", "player_position"]
  .some(field => field in changes) && pairForCard(id);

async function reviewDraft(cardId) {
  const item = pairForCard(cardId);
  if (!item) return;
  await openIdentities(item.status === "later" ? "later" : "pairs", cardId);
  const data = idReview.data;
  if (data?.card_id !== cardId || !identityDialog.open) return;
  const drafts = cardEdits.get(cardId)?.failed || {};
  const changes = identityFields.filter(key => drafts[key]);
  if (changes.length) {
    const fields = {...data.fields};
    for (const key of changes) fields[key] = drafts[key].value;
    editIdentity(fields);
  }
}

function clearIdentityDraft(cardId) {
  const edits = cardEdits.get(cardId);
  if (!edits) return;
  for (const key of identityFields) delete edits.failed[key];
  if (!edits.pending.length && !Object.keys(edits.failed).length) cardEdits.delete(cardId);
  showEditStatus(cardId, "Confirmed");
}

function showEditStatus(cardId, status = "") {
  if (selected !== cardId) return;
  const edits = cardEdits.get(cardId), failed = edits?.failed || {};
  const issue = Object.values(failed)[0];
  $("saved").textContent = edits?.pending.length ? "Saving…" : issue ? "Not saved" : status;
  $("unsaved").hidden = !issue;
  const saved = [], card = current();
  for (const input of document.querySelectorAll("#detail [data-field]")) {
    const field = input.dataset.field, edit = failed[field];
    input.setAttribute("aria-invalid", String(!!edit));
    if (edit?.from?.edit_version && card?.edit_version && edit.from.edit_version !== card.edit_version) {
      const label = input.labels?.[0]?.textContent?.replace(/\s*\(\$\)$/, "") || nice(field.replaceAll("_", " "));
      const both = {field, before:card[field], after:edit.value.trim()};
      saved.push(label + " · Saved " + changeValue(both, "before") + " · Your draft " + changeValue(both, "after"));
    }
  }
  $("edit-error").textContent = saved.length ?
    "This card changed while you were editing.\n" + saved.join("\n") :
    issue?.message || "";
  $("retry-edits").textContent = needsIdentityCheck(cardId, failed) ? "Review both scans" : saved.length ? "Apply my edits" : "Retry";
  $("discard-edits").textContent = saved.length ? "Keep saved values" : "Discard unsaved edits";
}
$("retry-edits").onclick = () => {
  const failed = cardEdits.get(selected)?.failed || {};
  if (needsIdentityCheck(selected, failed)) return reviewDraft(selected);
  for (const [field, edit] of Object.entries(failed)) save({[field]: edit.value});
};
$("discard-edits").onclick = () => {
  const edits = cardEdits.get(selected);
  if (edits?.pending.length) edits.failed = {};
  else cardEdits.delete(selected);
  showEditStatus(selected);
  fillDetail(true);
};

async function save(changes, from = current()) {
  const cardId = selected;
  const edits = cardEdits.get(cardId) || {pending: [], failed: {}};
  cardEdits.set(cardId, edits);
  for (const field of Object.keys(changes)) delete edits.failed[field];
  if (needsIdentityCheck(cardId, changes)) {
    const message = "Your draft is here. Check the front and back before saving the identity.";
    for (const [field, value] of Object.entries(changes)) edits.failed[field] = {value, message, from};
    showEditStatus(cardId);
    return;
  }
  editRests.set(changes, from);
  edits.pending.push(changes);
  showEditStatus(cardId);
  if (edits.pending.length > 1) return;
  // The card as the server last gave it, and what the edits of this queue have changed in it
  let updateLibrary = false, known, tries = 0;
  const ours = {};
  while (edits.pending.length) {
    const next = edits.pending[0], made = editRests.get(next);
    const holds = card => made && unchanged(["image_revision", "same_as", ...Object.keys(next)], made, card, ours);
    const base = known && holds(known) ? known : made;
    let card, refused;
    try {
      card = await api("/api/card/" + encodeURIComponent(cardId), {...next, _version:base?.edit_version});
      for (const key of Object.keys(card)) if (card[key] !== base?.[key]) ours[key] = card[key];
      known = card;
      if (selected === cardId)
        for (const input of document.querySelectorAll("#detail [data-field]")) {
          const filled = inputFilled.get(input);
          if (filled && unchanged([input.dataset.field], filled.card, card, ours)) inputFilled.set(input, {...filled, card});
        }
      if (card.activity_id) {
        offerUndo("Saved " + (nice(card.player) || cardId), card.activity_id);
        refreshPending = true;
      }
      updateLibrary ||= REFRESH_FIELDS.some(field => field in next);
    } catch (error) {
      // An edit is refused when the card has changed since, and a decision that was made just before it has changed the
      // card. The refusal brings the card as it stands. The edit is sent once more when all that it rests on is as it
      // was: the identity, the scans and what the field itself said
      refused = error.card;
      if (refused) {
        known = refused;
        if (tries++ < 5 && holds(known)) continue;
      }
      const message = error instanceof TypeError ? "Couldn’t confirm this edit. Check your connection and retry." : error.message;
      for (const [field, value] of Object.entries(next)) {
        if (!edits.pending.slice(1).some(later => field in later))
          edits.failed[field] = {value, message, from:base};
      }
      if (error.status === 409 || error.status === 422) updateLibrary = true;
      if (error.status !== 409 || selected !== cardId) toast(message);
    }
    // (a button that is being pressed belongs to the card as it is shown: what it saves still waits behind this edit)
    await new Promise(unlessHeld);
    edits.pending.shift();
    tries = 0;
    if (card || refused) replaceCard(card || refused);
    showEditStatus(cardId, "Saved");
    if (selected === cardId && !card && Object.keys(edits.failed).length) {
      selectReviewPanel("details");
      $("edit-details").open = true;
    }
  }
  if (!Object.keys(edits.failed).length) cardEdits.delete(cardId);
  if (updateLibrary) await refresh().catch(() => { refreshPending = true; });
  if (selected === cardId && !$("unsaved").hidden && Object.keys(edits.failed).length)
    $("unsaved").scrollIntoView({block:"nearest"});
}
function replaceCard(card) {
  if (held) return unlessHeld(() => replaceCard(card));   // (what is pressed is saved for the card as it was shown)
  if (stateRequest > appliedRequest) {
    // A library fetch was in flight when this card changed. Ask for a fresh snapshot on the next poll.
    appliedRequest = ++stateRequest;
    refreshPending = true;
  }
  const index = state.cards.findIndex(other => other.card_id === card.card_id);
  if (index >= 0) {
    state.cards[index] = card;
    centerCards().set(card.card_id, card);
  }
  render();
}
function clearCardInspectCaches(cardId) {
  if (overlayInFlight?.cardId === cardId) cancelOverlayLoad();
  for (const key of Object.keys(inspectCache)) {
    if (key.startsWith(cardId + "|")) delete inspectCache[key];
  }
}
async function swapSides() {
  const cardId = selected;
  try {
    const answer = await api(`/api/card/${encodeURIComponent(cardId)}/swap`, {_version:current()?.edit_version});
    if (answer.activity_id) offerUndo("Swapped front and back", answer.activity_id);
    turns[cardId] = (turns[cardId] || 0) + 1;
    lastLoupeKey = "";
    lastSidesKey = "";
    clearCardInspectCaches(cardId);
    await refresh();
  } catch (error) { toast(error.message); }
}
async function rotate(side, degrees) {
  const cardId = selected;
  try {
    const card = await api(`/api/card/${encodeURIComponent(cardId)}/rotate`, { side, degrees, _version:current()?.edit_version });
    if (card.activity_id) offerUndo("Rotated " + side, card.activity_id);
    turns[cardId] = (turns[cardId] || 0) + 1;
    lastLoupeKey = "";
    lastSidesKey = "";
    clearCardInspectCaches(cardId);
    replaceCard(card);
    await refresh();
  } catch (error) { toast(error.message); }
}
$("change-protection").onclick = () => {
  const card = current();
  if (!card) return;
  const prompt = card.protection
    ? "Do these saved images show a loose card without plastic? Confirming resumes automatic grading."
    : "Mark these images as protected? This clears automatic measurements and AI estimates. Your grade, identity and prices stay saved.";
  if (window.confirm(prompt)) save({protection: card.protection ? "" : "manual"}, card);
};

async function remeasureCard() {
  if (!selected || current()?.protection || hasSharedScan(current()) || $("remeasure").disabled) return;
  await previewMeasurements("card", {card_id: selected});
}
async function aiGradeCurrentCard() {
  const cardId = selected, target = current();
  if (state.mac_reader_only || !target?.front_file || aiGradingCard || aiGradingPaused(target) ||
      hasSharedScan(target)) return;
  // A grade reply is a whole card. An edit, library read or new set of
  // prices during grading takes precedence, even while a button is held.
  const request = stateRequest, snapshot = state;
  const context = () => JSON.stringify([state.library, state.home?.source?.key, state.jobs?.revision,
    state.settings?.fee, state.settings?.min_gain, centerCards().get(cardId)]);
  const before = context();
  aiGradingCard = true;
  renderCardReview(current());
  if ($("aigrade-card")) $("aigrade-card").disabled = true;
  try {
    const card = await api(`/api/card/${encodeURIComponent(cardId)}/ai_grade`, {});
    await new Promise(unlessHeld);
    const latest = centerCards().get(cardId);
    if (state !== snapshot || libraryChanged || stateRequest !== request || stateRequest > appliedRequest ||
        latest !== target || context() !== before || cardEdits.has(cardId) || card?.card_id !== cardId ||
        aiGradingPaused(latest) || hasSharedScan(latest)) return;
    replaceCard(card);
    const result = hasAIGrade(card) ? "AI estimate " + card.ai_grade : gradeSummary(card).reason;
    if (selected === cardId) showEditStatus(cardId, result);
    else toast((nice(card.player) || cardId) + " · " + result);
  } catch (error) { toast(error.message); }
  finally {
    // A lost or superseded reply can still represent a saved grade. Fetch
    // the authoritative card and queue on the next safe poll, never regrade.
    refreshPending = true;
    aiGradingCard = false;
    if (current()) fillDetail(false);
  }
}

// ---- what the app is doing ----
// Two things at a time, each in its lane: the scanner brings cards in, and behind the scenes the cards
// that wait are measured, read, priced and graded. A job of one lane does not hold up the other.
