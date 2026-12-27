const current = () => (state.cards || []).find(card => card.card_id === selected);

let returnTarget = null;
function openDetail(cardId, listIds) {
  if (!selected) returnTarget = document.activeElement;
  resetCardReview();
  selected = cardId;
  if (Array.isArray(listIds) && listIds.length) detailList = listIds;
  else if (!detailList.includes(cardId)) detailList = view.map(card => card.card_id);
  lastSidesKey = "";
  lastLoupeKey = "";
  loupeSide = "front";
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
  $("detail").querySelector(".body").scrollTop = 0;
  $("close").focus({preventScroll: true});
}
// The drawer's field that has the keyboard, and whether something was typed in it that is not saved yet
const activeField = () => document.activeElement?.closest?.("#detail [data-field]") || null;
const typedIn = input => !!input && input.value !== inputFilled.get(input)?.text;
function closeDetail() {
  resetCardReview();
  // Back and Close leave a field without a word: what was typed in it is saved like after a Tab
  activeField()?.blur();
  selected = null;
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
  $("edit-details").open = true;
  $("edit-details").scrollIntoView({block: "start"});
  $("f_player").focus({preventScroll: true});
}
$("edit-card").onclick = editCard;
function step(by) {
  const list = detailList.length ? detailList : view.map(card => card.card_id);
  const index = list.indexOf(selected);
  const nextId = list[index + by];
  if (index >= 0 && nextId) openDetail(nextId, list);
}
let lbZoom = 1, lbX = 0, lbY = 0, lbDragging = false, lbMoved = false, lbStartX = 0, lbStartY = 0;

function applyLightboxTransform() {
  const img = $("lightbox-media");
  const stage = $("lightboxstage");
  const label = $("lb-zoom");
  if (!img || !stage) return;
  if (lbZoom <= 1) { lbZoom = 1; lbX = 0; lbY = 0; }
  img.style.transform = `translate(${lbX}px, ${lbY}px) scale(${lbZoom})`;
  stage.classList.toggle("zoomed", lbZoom > 1);
  if (label) label.textContent = `${Math.round(lbZoom * 100)}%`;
}

function setLightboxZoom(next) {
  lbZoom = Math.max(1, Math.min(6, Math.round(next * 4) / 4));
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
    media.style.setProperty("--scan-ratio", corner ? 1 : data.width / data.height);
    media.append(boundaryGuide(data, corner));
    setLightboxGuides(true);
  }
}

function openLightbox(src, caption, boundaryKey = "", corner = "", angle = 0) {
  lbZoom = 1; lbX = 0; lbY = 0; lbDragging = false;
  $("lightbox-media").dataset.key = boundaryKey;
  $("lightbox-media").dataset.corner = corner;
  mountLightboxGuides(inspectCache[boundaryKey], corner);
  $("lightboximg").src = src;
  $("lightboximg").style.rotate = angle + "deg";
  $("lightbox-media").classList.toggle("turn-sideways", angle % 180 !== 0);
  $("lightboximg").alt = caption || "";
  $("lightboxcap").textContent = caption || "";
  applyLightboxTransform();
  $("lightbox").showModal();
}
function resetDeleteButton() {
  $("deletebox").replaceChildren(h("button", { className: "danger small", type: "button", onclick: confirmDelete }, "Delete card"));
}
// Bind every confirmation to the exact library, IDs and revisions that were on screen.
function freezeCards(ids) {
  const versions = new Map(state.cards.map(c => [c.card_id, c.edit_version]));
  return {library_key:state.home?.source?.key, card_ids:[...ids],
    _versions:Object.fromEntries(ids.map(id => [id, versions.get(id)]))};
}
function sameSelection(proposal, ids) {
  const current = freezeCards(ids);
  return proposal.library_key && proposal.library_key === current.library_key &&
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
  let answer;
  try { answer = await confirmCards("/api/cards/delete", proposal, [selected]); }
  catch (error) { resetDeleteButton(); await selectionError(error); return; }
  offerUndo("Deleted " + cardId, answer.activity_id);
  const remaining = list.filter(id => id !== cardId);
  const nextId = remaining[idx] || remaining[idx - 1];
  // The next card opens at once. One that waits for the library comes up in the middle of what is typed by then
  if (selected === cardId) {
    if (state.cards.some(card => card.card_id === nextId)) openDetail(nextId, remaining);
    else closeDetail();
  }
  await refreshAfterSave("Card deleted");
}

async function setTriage(cardId, value, fromDetail = false) {
  const card = (state.cards || []).find(c => c.card_id === cardId);
  const prev = card ? (card.triage || "") : "";
  deciding.set(cardId, value);
  if (card) { showDecision(card); render(); }
  showEditStatus(cardId, "Saving…");
  let answer;
  try {
    answer = await api("/api/triage", {card_ids:[cardId], triage:value, receipt:!!state.activity});
  } catch (error) {
    const shown = (state.cards || []).find(c => c.card_id === cardId);   // (the page may have been renewed since)
    if (shown && shown.triage === value) { shown.triage = prev; render(); }
    showEditStatus(cardId, "Not saved");
    refreshPending = true;
    toast(error.message);
    return;
  } finally {
    if (deciding.get(cardId) === value) deciding.delete(cardId);
  }
  if (answer.activity_id) offerUndo(value ? triageLabel(value) : "Cleared", answer.activity_id);
  showEditStatus(cardId, value ? triageLabel(value) : "Cleared");
  const shouldAdvance = fromDetail && autoNext && value && selected === cardId;
  await refreshAfterSave();
  // (who has gone on to fill in a field of this card is not taken away from it)
  if (shouldAdvance && selected === cardId && !activeField()) {
    const list = detailList.length ? detailList : view.map(c => c.card_id);
    const idx = list.indexOf(cardId);
    if (idx >= 0 && list[idx + 1]) openDetail(list[idx + 1], list);
  }
}

function inspectCacheKey(card) {
  return `${card.card_id}|${scanVersion(card)}|${card.centering_left_right || ""}|${card.centering_top_bottom || ""}`;
}

function boundaryCacheKey(card) {
  return [card.card_id, "boundary", loupeSide, scanVersion(card), card[loupeSide + "_file"],
    card.dpi, card.scanned_at, card.note].join("|");
}

function setLoupeSide(side) {
  const card = current();
  if (!card || !card[side + "_file"] || side === loupeSide) return;
  loupeSide = side;
  // The centering overlay is measured on the front only.
  if (side === "back" && stageMode === "centering") setStageMode("card");
  else renderInspection(card);
}

function renderInspection(card) {
  if (!card[loupeSide + "_file"]) loupeSide = card.front_file ? "front" : "back";
  renderStageSwitcher(card);
  renderStage(card);
  renderLoupe(card);
  if (stageMode === "centering" && card.front_file) loadOverlay(card);
}

function setStageMode(mode) {
  stageMode = STAGE_MODES.some(m => m.key === mode) ? mode : "card";
  if (stageMode === "centering") loupeSide = "front";
  overlayOn = stageMode === "centering";
  const card = current();
  if (!card) return;
  renderInspection(card);
}

function renderStageSwitcher(card) {
  const bar = $("stage-bar");
  const key = [card.card_id, stageMode, !!card.front_file, !!card.back_file].join("|");
  if (bar.dataset.key === key) return;
  bar.dataset.key = key;
  const toggles = STAGE_MODES.map(mode => {
    const button = h("button", {
      type: "button", className: "stage-pill",
      disabled: mode.key === "centering" ? !card.front_file : !card.front_file && !card.back_file,
      onclick: () => { setStageMode(mode.key); $(button.id)?.focus({preventScroll: true}); },
      id: "stage-" + mode.key
    }, mode.label);
    button.setAttribute("aria-pressed", String(stageMode === mode.key));
    return button;
  });
  bar.replaceChildren(h("div", {className: "stage-pills", role: "group", ariaLabel: "Inspect scan"}, ...toggles));
}

function renderStage(card) {
  const inspecting = stageMode === "boundary", findings = stageMode === "findings";
  const side = loupeSide, key = inspecting ? boundaryCacheKey(card) : "";
  const sidesKey = [card.card_id, stageMode, side, card.front_file, card.back_file, scanVersion(card),
    card.dpi, card.scanned_at, card.note, card.duplicate, card.same_as].join("|");
  if (sidesKey === lastSidesKey) return;
  lastSidesKey = sidesKey;
  resetEvidence();
  const hasImg = !!card[side + "_file"];
  $("sides").classList.toggle("inspecting", inspecting);
  $("sides").classList.toggle("checking", findings);
  $("boundary-info").hidden = !inspecting;
  $("boundary-info").replaceChildren();
  const zoom = () => openLightbox(imageUrl(card, side), (nice(card.player) || card.card_id) + " · " + side, key);
  const media = hasImg
    ? h("button", {className: "scan-wrap", type: "button", ariaLabel: "Enlarge " + side + " scan", onclick: zoom},
        h("img", {alt: side + " scan", title: "View full resolution", src: imageUrl(card, side, 900)}),
        stageMode === "centering" && svgEl("svg", {id: "center-svg", class: "center-svg", "aria-hidden": "true"}),
        stageMode === "centering" && h("span", {id: "overlay-hud", className: "overlay-hud"}))
    : h("div", {className: "none"}, "No scan available");
  const figure = findings ? h("div", {className: "finding-map"}, media) : media;
  const face = h("div", {className: "side current-side"}, figure);
  face.dataset.face = side;
  $("sides").replaceChildren(face);
  const faces = h("div", {className: "stage-pills phone-faces", role: "group", ariaLabel: "Scan side"},
    ...["front", "back"].map(name => {
      const btn = h("button", {type: "button", className: "stage-pill", disabled: !card[name + "_file"],
        id: "face-" + name, onclick: () => {
          setLoupeSide(name);
          $("face-" + name)?.focus({preventScroll: true});
        }}, name === "front" ? "Front" : "Back");
      btn.setAttribute("aria-pressed", String(name === side));
      return btn;
    }));
  const controls = h("div", {className: "scan-options"},
    faces, h("button", {type: "button", className: "small", onclick: zoom}, "Zoom"),
    h("button", {type: "button", id: "adjust-scan", className: "small", onclick: event => {
      const tools = $("scan-adjustments");
      tools.hidden = !tools.hidden;
      event.currentTarget.setAttribute("aria-expanded", String(!tools.hidden));
    }}, "Adjust"));
  const tools = h("div", {id: "scan-adjustments", className: "tools", hidden: true},
    ...[[270, "↶ 90°", "Rotate left"], [90, "↷ 90°", "Rotate right"], [180, "180°", "Turn upside down"]]
      .map(([degrees, label, title]) => h("button", {type: "button", title, ariaLabel: title,
        onclick: () => rotate(side, degrees)}, label)),
    card.front_file && card.back_file && h("button", {type: "button", onclick: swapSides}, "Swap sides"));
  $("scan-tools").replaceChildren(...(hasImg ? [controls, tools] : []));
  if (hasImg) $("adjust-scan").setAttribute("aria-expanded", "false");
  if (inspecting && hasImg) loadBoundary(card, key);
  if (findings && hasImg) loadFindings(card, side, figure);
}

async function loadOverlay(card) {
  const svg = $("center-svg");
  const hud = $("overlay-hud");
  if (!svg || !hud) return;
  if (!overlayOn || !card.front_file) {
    svg.classList.remove("on");
    hud.classList.remove("on");
    return;
  }
  const cacheKey = inspectCacheKey(card);
  let data = inspectCache[cacheKey];
  if (!data) {
    hud.textContent = "Measuring border lines ...";
    hud.classList.add("on");
    try {
      data = await api(`/api/card/${encodeURIComponent(card.card_id)}/inspect`);
      inspectCache[cacheKey] = data;
    } catch (error) {
      if (selected === card.card_id) {
        hud.textContent = "Overlay unavailable";
        toast(error.message);
      }
      return;
    }
  }
  if (selected !== card.card_id || !overlayOn || inspectCacheKey(current()) !== cacheKey) return;
  drawOverlay(data, card);
  renderStageSwitcher(card);
  renderCenteringBars(card);
}

function frameHeading(f) {
  return f.conflict ? "Check orientation" : f.status === "provisional" ? "Provisional centring" : "Print frame only";
}

function frameSummary(f) {
  const {left, right, top, bottom} = f.margins;
  const split = [left, right, top, bottom].map(v => Math.round(v));
  const widths = "Visible margins · L/R " + split[0] + "/" + split[1] + " px · T/B " + split[2] + "/" + split[3] + " px";
  const note = f.conflict ? "The two border colors suggest the opposite header end. Verify the orientation before relying on the saved ratios." :
    f.reason === "feed" ? "Several edges could have entered the scanner first." :
    f.reason === "variation" ? "The frame held but the margin ratios changed during repeat checks." :
    f.status === "frame" ? "The intended offset for this layout is unknown." :
    f.kind === "plain" ? "This preview assumes equal opposing margins." :
    "The design puts " + Math.round(100 * f.top_share) + "% of the combined top and bottom margins above the photo. The adjusted split reaches its limit at 0/100 or 100/0.";
  return h("div", {className: "frame-preview"},
    h("strong", {}, frameHeading(f), f.status === "provisional" ? " · L/R " + f.left_right + " · T/B " + f.top_bottom : ""),
    h("div", {}, widths), h("div", {}, note),
    f.uncertain.length ? h("div", {}, "Possible clipping · " + f.uncertain.join(", ")) : null,
    f.inferred ? h("div", {}, "Estimated from the design · " + f.inferred + " margin") : null,
    h("div", {}, "Preview only. Saved ratios and grades are unchanged."));
}

function drawOverlay(data, card) {
  const svg = $("center-svg");
  const hud = $("overlay-hud");
  if (!svg || !hud) return;
  svg.replaceChildren();
  const frame = data?.print_frame;
  if (frame?.paths && !data.measured) {
    svg.setAttribute("viewBox", "0 0 " + data.width + " " + data.height);
    svg.setAttribute("preserveAspectRatio", "none");
    const width = Math.max(1.5, Math.min(data.width, data.height) / 200);
    for (const [from, to] of Object.values(frame.paths).flat()) {
      for (const [stroke, size] of [["#17232e", width * 1.9], ["#81f9f1", width]]) {
        svg.append(svgEl("line", {x1: from[0], y1: from[1], x2: to[0], y2: to[1],
          stroke, "stroke-width": size, "stroke-dasharray": (4 * width) + " " + (2 * width)}));
      }
    }
    hud.textContent = frame.status === "provisional" ?
      "Preview · L/R " + frame.left_right + " · T/B " + frame.top_bottom : "Frame only · Centering unknown";
    svg.classList.add("on");
    hud.classList.add("on");
    return;
  }
  if (!data || !data.measured || !data.width || !data.height) {
    svg.classList.remove("on");
    hud.textContent = "Border lines could not be detected on this front scan";
    hud.classList.add("on");
    return;
  }
  const w = Number(data.alignment?.width ?? data.width), hgt = Number(data.alignment?.height ?? data.height);
  const l = Number(data.left) || 0, r = Number(data.right) || 0;
  const t = Number(data.top) || 0, b = Number(data.bottom) || 0;
  const iw = Math.max(0, w - l - r), ih = Math.max(0, hgt - t - b);
  const strokeW = Math.max(2, Math.round(Math.min(w, hgt) * 0.0045));
  const dash = `${strokeW * 3} ${strokeW * 2}`;

  svg.setAttribute("viewBox", `0 0 ${data.width} ${data.height}`);
  svg.setAttribute("preserveAspectRatio", "none");
  const guides = svgEl("g", data.alignment ? { transform: "matrix(" + data.alignment.matrix.join(" ") + ")" } : {});
  svg.append(guides);

  // Translucent emerald tint over detected outer borders
  const borderFill = "rgba(62, 207, 154, 0.22)";
  guides.append(
    svgEl("rect", { x: 0, y: 0, width: w, height: t, fill: borderFill }),
    svgEl("rect", { x: 0, y: hgt - b, width: w, height: b, fill: borderFill }),
    svgEl("rect", { x: 0, y: t, width: l, height: ih, fill: borderFill }),
    svgEl("rect", { x: w - r, y: t, width: r, height: ih, fill: borderFill }),
    // Full-span dashed guide lines
    svgEl("line", { x1: l, y1: 0, x2: l, y2: hgt, stroke: "#3ecf9a", "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
    svgEl("line", { x1: w - r, y1: 0, x2: w - r, y2: hgt, stroke: "#3ecf9a", "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
    svgEl("line", { x1: 0, y1: t, x2: w, y2: t, stroke: "#3ecf9a", "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
    svgEl("line", { x1: 0, y1: hgt - b, x2: w, y2: hgt - b, stroke: "#3ecf9a", "stroke-width": strokeW, "stroke-dasharray": dash, opacity: "0.9" }),
    // Inner art box with crisp contrast border
    svgEl("rect", { x: l, y: t, width: iw, height: ih, fill: "none", stroke: "rgba(0,0,0,0.65)", "stroke-width": strokeW * 1.9 }),
    svgEl("rect", { x: l, y: t, width: iw, height: ih, fill: "none", stroke: "#5ef0bd", "stroke-width": strokeW * 1.15 })
  );
  svg.classList.add("on");

  const lrPct = data.left_ratio != null
    ? `${Math.round((data.left_ratio <= 1 ? data.left_ratio * 100 : data.left_ratio))}/${100 - Math.round((data.left_ratio <= 1 ? data.left_ratio * 100 : data.left_ratio))}`
    : (card.centering_left_right || "");
  const tbPct = data.top_ratio != null
    ? `${Math.round((data.top_ratio <= 1 ? data.top_ratio * 100 : data.top_ratio))}/${100 - Math.round((data.top_ratio <= 1 ? data.top_ratio * 100 : data.top_ratio))}`
    : (card.centering_top_bottom || "");
  hud.textContent = `L/R ${lrPct || `${l}/${r}px`} (${l}px / ${r}px) \u00b7 T/B ${tbPct || `${t}/${b}px`} (${t}px / ${b}px)`;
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
    const pin = h("i", { className: "boundary-pin " + (tip.point ? "measured" : "unknown") });
    pin.style.left = (tip.point ? (tip.point[0] - x) / width * 100 : code.endsWith("r") ? 100 : 0) + "%";
    pin.style.top = (tip.point ? (tip.point[1] - y) / height * 100 : code.startsWith("b") ? 100 : 0) + "%";
    layer.append(pin);
  }
  return layer;
}

function feedEdgeWarning(data) {
  if (!data.cut_edge || (data.cut_edge_candidates?.length ?? 0) < 2) return "";
  const sides = new Intl.ListFormat("en", { type: "disjunction" }).format(data.cut_edge_candidates);
  return `The feed edge is uncertain (${sides}). The grader excluded the ${data.cut_edge} edge. ` +
    "Check the card in hand or rescan with backing visible on all sides.";
}

function boundarySummary(data) {
  const legend = h("div", { className: "boundary-legend" },
    h("span", {}, h("i", { className: "edge-key" }), "Detected edge"),
    h("span", {}, h("i", { className: "boundary-pin measured" }), "Measured"),
    h("span", {}, h("i", { className: "boundary-pin unknown" }), "Unmeasured"));
  const notes = [];
  if (data.cut_edge) {
    const edge = data.cut_edge;
    notes.push(feedEdgeWarning(data) ||
      `${edge[0].toUpperCase() + edge.slice(1)} edge may be clipped. Rescan with the opposite edge first.`);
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

const boundaryRequests = new Map();
async function loadBoundary(card, key) {
  const wrap = $("sides").querySelector(".scan-wrap");
  const info = $("boundary-info");
  const isCurrent = () => selected === card.card_id && stageMode === "boundary" &&
    key === boundaryCacheKey(card) && wrap === $("sides").querySelector(".scan-wrap");
  let data = inspectCache[key];
  if (!data) {
    info.textContent = "Finding edges and corners…";
    try {
      if (!boundaryRequests.has(key)) {
        const url = `/api/card/${encodeURIComponent(card.card_id)}/boundary?side=${loupeSide}`;
        boundaryRequests.set(key, api(url).finally(() => boundaryRequests.delete(key)));
      }
      data = await boundaryRequests.get(key);
      if (!isCurrent()) return;
      inspectCache[key] = data;
    } catch (error) {
      if (isCurrent()) info.replaceChildren("Could not inspect this scan. ",
        h("button", { type: "button", className: "small", title: error.message,
          onclick: () => loadBoundary(card, key) }, "Retry"));
      return;
    }
  }
  wrap.append(boundaryGuide(data));
  info.replaceChildren(...boundarySummary(data));
  const reviewed = Object.keys(data.review?.labels || {}).length;
  info.append(h("button", { type: "button", id: "open-defects", className: "small primary",
    onclick: () => openWorkbench(card, key, data, true) }, "Inspect defects"),
    h("button", { type: "button", id: "open-workbench", className: "small",
    onclick: () => openWorkbench(card, key, data) },
    "Boundary workbench" + (reviewed ? " · " + reviewed + "/4 reviewed" : "")));
  renderLoupe(card);
  const media = $("lightbox-media");
  if ($("lightbox").open && media.dataset.key === key) mountLightboxGuides(data, media.dataset.corner);
}

function renderLoupe(card) {
  const panel = $("loupe-panel");
  const hasFront = !!card.front_file, hasBack = !!card.back_file;
  panel.hidden = !hasFront && !hasBack;
  if (panel.hidden) return;
  if (loupeSide === "back" && !hasBack) loupeSide = "front";
  if (loupeSide === "front" && !hasFront) loupeSide = "back";

  const metaParts = [
    cornersSeen(card),
    card.corner_wear && `most worn corner ${card.corner_wear} mm`,
    borderShare(card) && `border marks ${borderShare(card)}`
  ].filter(Boolean);
  const inspecting = stageMode === "boundary";
  const key = inspecting ? boundaryCacheKey(card) : "";
  const data = inspectCache[key];
  $("loupe-meta").textContent = inspecting
    ? (data ? `This ${data.side} scan · ${data.corners_seen} of 4 measured · ${Math.round(data.dpi)} dpi` : "")
    : metaParts.join(" \u00b7 ");
  $("loupe-toggle").hidden = inspecting;

  const frontBtn = h("button", {
    type: "button", disabled: !hasFront,
    onclick: () => setLoupeSide("front")
  }, "Front");
  frontBtn.setAttribute("aria-pressed", String(loupeSide === "front"));
  const backBtn = h("button", {
    type: "button", disabled: !hasBack,
    onclick: () => setLoupeSide("back")
  }, "Back");
  backBtn.setAttribute("aria-pressed", String(loupeSide === "back"));
  $("loupe-toggle").replaceChildren(frontBtn, backBtn);

  const loupeKey = [card.card_id, loupeSide, scanVersion(card), card[loupeSide + "_file"], key, !!data].join("|");
  if (loupeKey === lastLoupeKey) return;
  lastLoupeKey = loupeKey;

  $("loupe-grid").replaceChildren(...CORNERS.map(([code, shortLbl, fullLbl]) => {
    const src = cornerUrl(card, loupeSide, code);
    const tip = data?.corners[code];
    const reason = tip?.reason && BOUNDARY_REASONS[tip.reason];
    const wear = tip?.point ? `${tip.wear_mm.toFixed(2)} mm` : "";
    const explanation = reason ? reason[1] : wear ? `Measured wear · ${wear}` : "";
    const caption = [nice(card.player) || card.card_id, `${loupeSide} ${fullLbl} corner`, explanation].filter(Boolean).join(" · ");
    const cell = h("button", { type: "button", className: "loupe-cell" + (inspecting ? " inspected" : ""),
      title: explanation || `Click to zoom ${loupeSide} ${fullLbl} corner`,
      ariaLabel: [shortLbl, inspecting && (reason ? reason[0] : wear), caption].filter(Boolean).join(" · "),
      onclick: () => openLightbox(src, caption, key, code) });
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
    if (inspecting) {
      cell.append(h("span", { className: "loupe-image" }, img, data && boundaryGuide(data, code)),
        h("span", { className: "tip-label" }, shortLbl, h("strong", { className: reason ? "missing" : "" },
          reason ? reason[0] : wear)));
    } else {
      cell.append(img, h("span", { className: "loupe-label" }, shortLbl));
    }
    return cell;
  }));
}

function parseRatio(text) {
  const m = String(text || "").match(/(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)/);
  if (!m) return null;
  const a = parseFloat(m[1]), b = parseFloat(m[2]);
  if (!Number.isFinite(a) || !Number.isFinite(b) || a + b <= 0) return null;
  const first = (a / (a + b)) * 100;
  return { first, second: 100 - first, worst: Math.max(first, 100 - first), label: `${Math.round(first)} / ${Math.round(100 - first)}` };
}
function psaCenteringBand(worst) {
  if (worst <= 60) return { label: "PSA 10 ok", tone: "emerald", needle: "" };
  if (worst <= 65) return { label: "PSA 9 max", tone: "gold", needle: "gold" };
  if (worst <= 70) return { label: "PSA 8 max", tone: "warn", needle: "warn" };
  if (worst <= 75) return { label: "PSA 7 max", tone: "warn", needle: "warn" };
  if (worst <= 80) return { label: "PSA 6 max", tone: "alert", needle: "alert" };
  return { label: "Off-centre", tone: "alert", needle: "alert" };
}

function renderCenteringBars(card) {
  const lr = parseRatio(card.centering_left_right);
  const tb = parseRatio(card.centering_top_bottom);
  const overall = !lr && !tb ? "No saved ratios" :
    card.centring_grade ? `Centering allows ${allows(card.centring_grade)}` : "";

  const makeAxis = (title, ratio) => {
    if (!ratio) return h("div", { className: "balance-item" },
      h("div", { className: "balance-top" }, h("span", { className: "muted" }, title), h("span", { className: "muted" }, "Not measured")),
      h("div", { className: "balance-track" }, h("div", { className: "band-mid" })));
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

  const frame = inspectCache[inspectCacheKey(card)]?.print_frame;
  const panel = $("centering-panel");
  panel.replaceChildren(
    h("div", { className: "icard-head" },
      h("span", { className: "icard-title" }, "Centering"),
      h("span", { className: "muted", style: "font-size:12px" }, overall || "PSA 10 \u226460/40 \u00b7 PSA 9 \u226465/35 \u00b7 PSA 8 \u226470/30")));
  if (lr || tb) {
    panel.append(h("div", { className: "balance-grid" }, makeAxis("Left / Right", lr), makeAxis("Top / Bottom", tb)));
  } else if (!frame) {
    panel.append(h("div", { className: "muted", style: "font-size:12.5px" },
      "Centering unavailable. Open the centering overlay to check for a printed frame."));
  }
  if (frame) panel.append(frameSummary(frame));
}

function renderGradeReview(card) {
  const panel = $("grade-review"), r = card.grade_review;
  panel.hidden = !r;
  panel.replaceChildren();
  if (!r) return;
  const label = { high: "High", moderate: "Moderate", low: "Low", unrated: "Unrated" }[r.level];
  const why = r.explanation;
  const action = { verify: "Check the scan pair", rescan: "Rescan recommended", optional: "Rescan optional",
    inspect: "Inspect in hand", measure: "Check saved scans" }[r.action];
  const metric = (name, value) => h("div", {}, h("dt", {}, name), h("dd", {}, value ?? "—"));
  const count = n => n == null ? "—" : n + "/4";
  const heading = h("div", { className: "icard-head" },
    h("span", { className: "icard-title" }, r.prediction == null ? "Scan confidence" : "Grade confidence"),
    h("span", { className: "grade-level " + r.level }, label));
  const evidence = h("dl", { className: "review-metrics" },
    metric("AI estimate", r.prediction), metric("Scan limit", r.ceiling),
    metric("Front tips", count(r.front_corners)), metric("Back tips", count(r.back_corners)));
  const warnings = r.warnings.map(text => h("div", { className: "review-warning" }, text));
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
      h("div", {}, why?.outlook || r.advice),
      why && (r.action === "rescan" || r.action === "optional") && h("p", {className: "grade-tip"}, r.advice)));
  const button = gradeActionButton(card, true);
  if (button) next.append(button);
  else if (card.front_file) next.append(reviewButton("See findings", () => inspectArea("findings")));
  panel.append(heading, evidence);
  if (why) {
    panel.append(h("p", {className: "grade-support"}, why.support),
      h("p", {className: "grade-basis"}, why.basis),
      h("div", {className: "grade-factors"}, ...why.factors.map(factor => gradeFactor(card, factor))));
  } else {
    panel.append(h("div", {className: "review-limits"}, r.limiter, ...warnings));
  }
  panel.append(next, detail);
}

function renderAiPanel(card) {
  const checkPair = card.grade_review?.action === "verify";
  $("ai-panel").hidden = checkPair && !card.ai_grade;
  const probs = card.ai_prob_map && Object.keys(card.ai_prob_map).length ? card.ai_prob_map : null;
  const hasAi = !!card.ai_grade && !!probs;
  const head = h("div", { className: "icard-head" },
    h("div", {},
      h("span", { className: "icard-title" }, "AI estimate"),
      card.ai_model ? h("span", { className: "muted", style: "font-size:11.5px;margin-left:8px" }, card.ai_model) : null),
    h("button", {
      id: "aigrade-card",
      className: hasAi ? "small" : "small primary",
      type: "button",
      disabled: aiGradingCard || !card.front_file || checkPair,
      onclick: aiGradeCurrentCard
    }, aiGradingCard ? "Grading \u2026" : hasAi ? "Grade again" : "Grade this card"));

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
        `${Math.round(pModal * 100)}% at grade ${gInt} \u00b7 ${Math.round(Math.min(1, pWithin1) * 100)}% within one grade`)));

  const bars = h("div", { className: "ai-bars" }, ...pVals.map((p, idx) => {
    const g = idx + 1;
    const pct = Math.round(p * 100);
    const barH = p > 0 ? Math.max(4, Math.round((p / maxP) * 100)) : 0;
    const cls = "ai-col" + (g === gInt ? " modal" : "");
    return h("div", { className: cls, title: `PSA ${g}: ${(p * 100).toFixed(1)}%` },
      h("span", { className: "ai-pct" }, pct > 0 ? `${pct}%` : (p > 0 ? "<1%" : "\u00b7")),
      h("div", { className: "ai-track" }, h("div", { className: "ai-fill", style: `height:${barH}%` })),
      h("span", { className: "ai-g" }, String(g)));
  }));

  const ev = card.ai_ev;
  const evNode = ev && amount(card.price_ungraded) > 0 ? h("div", { className: "ai-ev" },
    h("div", { className: "ai-ev-item" },
      h("div", { className: "k" }, "Expected graded value"),
      h("div", { className: "v" }, money(ev.expected_value))),
    h("div", { className: "ai-ev-item" },
      h("div", { className: "k" }, `Expected gain after the ${moneyShort(ev.fee)} fee`),
      h("div", { className: "v " + (ev.expected_net >= 0 ? "pos" : "neg") },
        `${ev.expected_net >= 0 ? "+" : "-"}${money(Math.abs(ev.expected_net))}`)),
    h("div", { className: "ai-ev-item" },
      h("div", { className: "k" }, "Estimated profit chance / PSA 8 or better"),
      h("div", { className: "muted" }, `Exact price coverage ${Math.round(ev.p_covered * 100)}%` +
        (ev.p_covered < .9995 ? ". Missing grades use lower-grade or raw prices." : "")),
      h("div", { className: "v" }, `${ev.p_covered >= .9995 ? Math.round(ev.p_profitable * 100) + "%" : "Unknown"} / ${Math.round((ev.p_8_plus || 0) * 100)}%`)))
    : h("div", { className: "muted", style: "font-size:11.5px;margin-top:10px" }, "Add raw and graded prices to estimate the gain after fees.");

  $("ai-panel").replaceChildren(head, hero, bars, evNode);
}

function renderLadder(card) {
  // Quotes and net amounts come from the server. Its fallback price may be for a lower
  // grade, so label only the actual grade and keep higher sales visible for comparison.
  const ladder = card.ladder || [];
  const settings = state.settings || {};
  const summary = gradeSummary(card);
  const maxPrice = Math.max(...ladder.map(rung => amount(rung.price) || 0), 0);
  const rungs = ladder.map(rung => {
    const price = amount(rung.price), net = amount(rung.net), raw = rung.grade === "raw";
    const above = rung.ruled_out || (Number(card.scan_grade) > 0 && Number(rung.grade) > Number(card.scan_grade));
    const matched = !raw && String(summary.grade) === rung.grade;
    const upside = !above && !matched && rung.mark === "long";
    let netText = "\u2014", netCls = "";
    if (raw) netText = price ? "Baseline" : "No raw price";
    else if (price > 0 && net !== null && amount(card.price_ungraded) > 0) {
      netText = (net > 0 ? "+" : net < 0 ? "−" : "") + money(Math.abs(net)) + " net";
      if (!above) netCls = net >= (settings.min_gain || 0) ? "pos" : net < 0 ? "neg" : "";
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

  const query = [card.year, card.brand, card.card_number && "#" + card.card_number, card.player].filter(Boolean).join(" ");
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
      h("span", { className: "muted num", style: "font-size:12px" }, `Net vs raw after ${money(settings.fee || 0)} fee`)),
    h("div", { className: "ladder-grid" + (maxPrice >= 1000 ? " large" : "") }, rungs),
    lookup, reviewButton("Edit prices", () => {
      $("edit-details").open = true;
      const field = $("f_price_" + (amount(card.price_ungraded) > 0 ? "psa8" : "ungraded"));
      field.scrollIntoView({block: "center"});
      field.focus({preventScroll: true});
    }));
}

function fillDetail(fields) {
  const card = current();
  if (!card) return;
  $("dcode").textContent = nice(card.player) || "Unidentified card";
  $("card-grading").hidden = !state.home?.grading_center || isRescan(card);
  $("card-grading").onclick = () => openGradingCenter(card.card_id);
  $("find-card").hidden = !state.home?.storage || isRescan(card);
  $("find-card").onclick = () => openStorage("card", {cid:card.card_id});
  $("edit-card").textContent = card.card_code ? "Edit" : "Add details";
  $("edit-card").setAttribute("aria-label", card.card_code ? "Edit card details and prices" : "Add details and prices");
  $("did").textContent = [[card.year, nice(card.brand), card.card_number && "#" + card.card_number].filter(Boolean).join(" "), nice(card.team),
    card.location?.title || card.batch, !card.location && place(card) && place(card) + " in its stack"].filter(Boolean).join(" \u00b7 ");
  $("dmeta").textContent = [
    card.card_id,
    card.card_code,
    card.card_size && `${card.card_size} size`,
    card.scanned_at && "scanned " + card.scanned_at.slice(0, 16).replace("T", " "),
    card.dpi && card.dpi + " dpi",
    card.read_by && "read by " + card.read_by
  ].filter(Boolean).join(" \u00b7 ");

  const list = detailList.length ? detailList : view.map(c => c.card_id);
  const index = list.indexOf(selected);
  $("prev").disabled = index <= 0;
  $("next").disabled = index < 0 || index >= list.length - 1;

  // the two sides of the card (the images are not made again at every poll)
  renderInspection(card);

  renderCardReview(card);

  // Quick Triage Bar
  const curTriage = card.triage || "";
  if ($("autonext")) $("autonext").checked = autoNext;
  $("triagebar").replaceChildren(...TRIAGE_OPTIONS.map(opt => {
    const btn = h("button", {
      type: "button",
      className: "tbtn" + (opt.value ? " t-" + opt.value : ""),
      disabled: opt.value === "" && !curTriage,
      onclick: () => setTriage(card.card_id, opt.value === curTriage && opt.value ? "" : opt.value, true)
    }, opt.label);
    btn.setAttribute("aria-pressed", String(opt.value !== "" && curTriage === opt.value));
    return btn;
  }));

  const hasVisualDup = renderDuplicateCompare(card);
  renderCenteringBars(card);
  renderGradeReview(card);
  renderAiPanel(card);
  renderLadder(card);

  const copies = card.card_code ? state.cards.filter(other => other.card_code === card.card_code && !isRescan(other)).length : 0;
  const facts = [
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
    card.set_aside ? h("div", { className: "notice alert" }, (card.kept_apart === "yes" ? "Kept apart: " : `Set aside${place(card) ? " (" + place(card) + ")" : ""}: `) + card.set_aside + " ",
      h("button", { className: "small", onclick: () => keptApart([card], card.kept_apart === "yes" ? "" : "yes") }, card.kept_apart === "yes" ? "Undo" : "Done")) : "",
    (card.grade_review || card.own_grade || card.ai_grade) ? "" : (card.scan_grade ? h("div", { className: "notice" }, h("b", {}, Number(card.scan_grade) >= 10 ? "From the scan: looks like a 9 or 10. " : `From the scan: looks like a PSA ${card.scan_grade} at most. `),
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
    closerLook(card) && !card.grade_review ? h("div", { className: "notice warn" }, h("b", {}, "Closer look: "), card.closer_look + ". Scan it once more at 600 dpi as a second look, the other long edge first"
      + (place(card) ? ` (${card.batch}, ${place(card)}).` : ".")) : "",
    card.price_note ? h("div", { className: "notice" }, "Prices: " + card.price_note) : "",
    card.same_as && !hasVisualDup ? sameNotice(card) : "");

  $("grades").replaceChildren(...Array.from({ length: 10 }, (_, i) => String(i + 1)).map(grade =>
    h("button", { type: "button", className: card.own_grade === grade ? "on" : "", ariaPressed: String(card.own_grade === grade),
      ariaLabel: "My grade " + grade, onclick: () => save({ own_grade: card.own_grade === grade ? "" : grade }) }, grade)),
    h("button", { type: "button", title: "Remove my grade", ariaLabel: "Clear my grade", disabled: !card.own_grade, onclick: () => save({ own_grade: "" }) }, "Clear"));

  fillEditFields(card, fields);
}

function renderDuplicateCompare(card) {
  const panel = $("dup-compare");
  if (!panel) return false;
  const other = card.same_as && (state.cards || []).find(c => c.card_id === card.same_as);
  // (emptied as well as hidden: its buttons decide for the card that is open, whichever card they were made for)
  if (!other) { panel.hidden = true; panel.replaceChildren(); return false; }
  panel.hidden = false;

  const sideBox = (label, item) => h("div", { className: "dup-side" },
    item.front_file
      ? h("img", {
          className: "dup-thumb", alt: label,
          src: imageUrl(item, "front", 500),
          title: "Click to inspect full resolution",
          onclick: () => openLightbox(imageUrl(item, "front"), `${label}: ${nice(item.player) || item.card_id}`)
        })
      : h("div", { className: "dup-thumb" }, "No front scan"),
    h("div", { className: "dup-meta" },
      h("b", {}, `${label} (${item.card_id})`),
      [item.batch, item.dpi && `${item.dpi} dpi`, item.ai_grade && `AI ${item.ai_grade}`, item.scanned_at && scannedAt(item)].filter(Boolean).join(" \u00b7 ")));

  const statusText = card.duplicate === "rescan"
    ? "Marked as rescan (hidden from library)"
    : card.duplicate === "copy"
      ? "Marked as 2nd copy (both kept)"
      : "Possible duplicate — compare scans side-by-side";

  const actions = card.duplicate
    ? [
        h("button", { type: "button", className: "small", onclick: () => save({ duplicate: "" }) }, "Undo decision"),
        h("button", { type: "button", className: "small ghost", onclick: () => openDetail(other.card_id) }, "Open matched card")
      ]
    : [
        h("button", { type: "button", className: "small primary", onclick: () => save({ duplicate: "rescan" }) }, "Same cardboard (rescan)"),
        h("button", { type: "button", className: "small", onclick: () => save({ duplicate: "copy" }) }, "2nd copy (keep both)"),
        h("button", { type: "button", className: "small ghost", onclick: () => openDetail(other.card_id) }, "Open matched card")
      ];

  panel.replaceChildren(
    h("div", { className: "icard-head", style: "margin-bottom:0" },
      h("span", { className: "icard-title" }, "Duplicate comparison"),
      h("span", { className: "muted", style: "font-size:12px" }, statusText)),
    h("div", { className: "dup-grid" }, sideBox("This card", card), sideBox("Matched card", other)),
    h("div", { className: "dup-actions" }, ...actions));
  return true;
}

function sameNotice(card) {
  const other = h("a", { href: "#", onclick: event => { event.preventDefault(); openDetail(card.same_as); } }, card.same_as);
  const decide = (label, duplicate, title) => h("button", { className: "small", title, onclick: () => save({ duplicate }) }, label);
  if (card.duplicate === "rescan")
    return h("div", { className: "notice" }, "A rescan of ", other, ": hidden from the library. ", decide("Undo", ""));
  if (card.duplicate === "copy")
    return h("div", { className: "notice" }, "Another copy of ", other, ". ", decide("Undo", ""));
  return h("div", { className: "notice warn" }, "Looks like the same card as ", other, ". ",
    decide("It is a rescan", "rescan", "The same piece of cardboard, scanned again: hide it"),
    " ", decide("It is another copy", "copy", "A second copy of the same card: keep both"));
}

function askAll(duplicate) {
  const ids = view.map(card => card.card_id);
  const proposal = freezeCards(ids);
  const what = duplicate === "rescan" ? "rescans: they are hidden from the library" : "other copies: they stay cards of their own";
  $("bulk").replaceChildren(`Mark ${ids.length} ${ids.length === 1 ? "card" : "cards"} as ${what}? `,
    h("button", { className: "primary small", onclick: () => decideAll(proposal, duplicate) }, "Yes, mark them"), " ",
    h("button", { className: "small", onclick: renderGrid }, "Cancel"));
}

async function decideAll(proposal, duplicate) {
  try {
    const answer = await confirmCards("/api/duplicates/confirm", proposal, view.map(c => c.card_id), {duplicate});
    toast(answer.to_confirm ? answer.to_confirm + " to confirm in Rescan Center" : cardsOf(answer.changed) + " updated");
    await refreshAfterSave();
  } catch (error) { await selectionError(error); }
}

const REFRESH_FIELDS = ["year", "brand", "card_number", "player", "duplicate", "value",
  "price_ungraded", "price_psa6", "price_psa7", "price_psa8", "price_psa9", "price_psa10"];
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
    card[field] ?? (field === "status" ? "ok" : "");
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
    if (selected === cardId && !card && Object.keys(edits.failed).length) $("edit-details").open = true;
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
  showDecision(card);
  if (index >= 0) state.cards[index] = card;
  render();
}
function clearCardInspectCaches(cardId) {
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
async function remeasureCard() {
  if (!selected || $("remeasure").disabled) return;
  await previewMeasurements("card", {card_id: selected});
}
async function aiGradeCurrentCard() {
  const cardId = selected;
  if (!cardId || aiGradingCard) return;
  aiGradingCard = true;
  renderCardReview(current());
  if ($("aigrade-card")) $("aigrade-card").disabled = true;
  try {
    const card = await api(`/api/card/${encodeURIComponent(cardId)}/ai_grade`, {});
    replaceCard(card);
    if (selected === cardId) showEditStatus(cardId, "AI estimate " + card.ai_grade);
    else toast((nice(card.player) || cardId) + " · AI estimate " + card.ai_grade);
  } catch (error) { toast(error.message); }
  finally {
    aiGradingCard = false;
    if (current()) fillDetail(false);
  }
}

// ---- what the app is doing ----
// Two things at a time, each in its lane: the scanner brings cards in, and behind the scenes the cards
// that wait are measured, read, priced and graded. A job of one lane does not hold up the other.
