const findingNames = {all: "All", corners: "Corners", edges: "Edges", surface: "Surface"};
const reviewLabels: Record<string, string> = {confirmed: "Confirmed", clear: "No damage", print: "Printed detail", scan: "Scan artifact",
  wear: "Wear", scratch: "Scratch", crease: "Crease"};

// The on-demand inspection is for one image. A saved grade can use an older
// measurement or several scans, even when the resulting limits are the same.
function findingComparison(card: CardView, report: FindingsReport) {
  const savedLimit = Number(card.scan_grade) || null;
  const savedCorners = card.grade_review?.[report.side === "front" ? "front_corners" : "back_corners"];
  const notes = [];
  if (Number.isInteger(savedCorners) && Number.isInteger(report.corners_seen) && savedCorners !== report.corners_seen)
    notes.push("This scan shows " + report.corners_seen + " of 4 " + report.side +
      " corners. The saved result used " + savedCorners + " of 4.");
  if (!aiGradingPaused(card) && !hasRimChecks(report) && report.ceiling !== savedLimit)
    notes.push((report.ceiling == null ? "This capture alone gives no limit." : "This capture supports up to " + report.ceiling + ".") +
      (savedLimit ? " The saved limit is " + savedLimit + "." : " There is no saved limit."));
  if (!notes.length) return "";
  notes.push(card.grade_review?.action === "measure" ? "Use Measure scans to refresh the saved result." :
    "Saved measurements can include other scans of this card.");
  return notes.join(" ");
}

function drawFindings(session: FindingSession) {
  if (session !== activeEvidence || !session.report) return;
  const {report, side, figure, category, card} = session;
  const panel = $("findings-panel");
  // A pin has the same number in the full list, a filtered list and the magnifier.
  const list = report.findings.map((finding,i) => ({...finding, number:i+1}))
    .filter(f => category === "all" || f.category === category);
  session.visible = list;
  const reviewed = report.findings.filter(f => report.decisions[f.id]).length;
  const header = h("div", {className: "icard-head"},
    h("h3", {}, nice(side) + " findings"),
    report.findings.length > 0 && h("span", {className: "muted"}, reviewed + " of " + report.findings.length + " reviewed"));
  const chooser = h("div", {className: "finding-filters", role: "group", ariaLabel: "Filter findings"},
    ...Object.entries(findingNames).map(([key, label]) => {
      const button = reviewButton(label, () => {
        session.category = key;
        drawFindings(session);
        const active = $("findings-panel").querySelector(`[data-kind="${key}"]`);
        if (active instanceof HTMLButtonElement) active.focus({preventScroll: true});
      });
      button.dataset.kind = key;
      button.setAttribute("aria-pressed", String(key === category));
      return button;
    }));
  const other = side === "front" ? "back" : "front";
  const opposite = report.other_limited && card[other === "front" ? "front_file" : "back_file"]
    ? reviewButton("View limiting " + other + " scan", () => setLoupeSide(other)) : null;
  const centering = report.centering_limited && side === "front"
    ? reviewButton("See limiting centering", () => inspectArea("centering")) : null;
  const note = findingComparison(card, report);
  const menu = h("div", {className: "finding-list"});
  session.layer?.remove();
  const layer = session.layer = h("div", {id:"scan-marks", className:"marker-layer", hidden:!!session.hideMarks});
  figure.append(session.layer);
  if (list.length) {
    const toggle = reviewButton(session.hideMarks ? "Show marks" : "Hide marks", () => {
      session.hideMarks = !session.hideMarks;
      layer.hidden = session.hideMarks;
      toggle.textContent = session.hideMarks ? "Show marks" : "Hide marks";
      toggle.setAttribute("aria-expanded", String(!session.hideMarks));
      if (!session.hideMarks) positionMarkers(session);
    });
    toggle.setAttribute("aria-controls", "scan-marks");
    toggle.setAttribute("aria-expanded", String(!session.hideMarks));
    header.append(toggle);
  }
  session.markers = list.map((finding, i) => {
    const assessment = report.decisions[finding.id];
    const select = () => openFinding(session, i);
    const marker = reviewButton(String(finding.number), select, "finding-pin");
    marker.setAttribute("aria-label", "Inspect " + finding.number + ". " + finding.title);
    const status = assessment ? reviewLabels[assessment] : finding.limited ? "Limits grade" :
      finding.confidence ? "Measured" : "Check in hand";
    const row = reviewButton("", select, "finding-row");
    row.replaceChildren(h("span", {className: "marker-number"}, String(finding.number)), h("span", {}, finding.title),
      h("small", {}, status), h("span", {ariaHidden: "true"}, "›"));
    row.classList.toggle("limiting", !assessment && !!finding.limited);
    const dismissed = ["clear", "scan", "print"].includes(assessment || "");
    for (const [node, other] of [[marker,row], [row,marker]] as const) {
      node.classList.toggle("dismissed", dismissed);
      node.onfocus = node.onpointerenter = () => other.classList.add("linked");
      node.onblur = node.onpointerleave = () => other.classList.remove("linked");
    }
    menu.append(row);
    layer.append(marker);
    return marker;
  });
  const rim = rimNotice(card, report);
  const empty = rim ? "No numbered findings in this view. Check the listed locations separately." :
    category === "surface" ? side === "back" ? "Surface cues are checked on the front. Inspect the back in hand."
    : "No surface cue to magnify. Gloss and fine scratches need angled light." :
    category === "edges" && !report.edges_seen ? "No edge color measurements on this side. Check the cut edges in hand." :
    category === "corners" && !report.corners_seen ? "No corner tips could be measured. Try a scan with more background." :
    "No marked areas here. A scan can miss subtle damage.";
  panel.replaceChildren(header, ...(rim ? [rim] : []), chooser, h("p", {className: "review-note", role: "status"},
    [note, list.length ? (note ? "" : "Select a number to magnify the original pixels.") : empty].filter(Boolean).join(" ")),
    ...(list.length ? [menu] : []), ...[opposite, centering].filter(button => button !== null));
  positionMarkers(session);
}

// Keep touch targets separate, with a leader back to the measured pixel.
function positionMarkers(session: FindingSession) {
  if (activeEvidence !== session || !session.layer || !session.report) return;
  const {report, layer, markers, visible} = session;
  const w = layer.clientWidth, hgt = layer.clientHeight;
  if (!(w && hgt)) return;
  layer.querySelector("svg")?.remove();
  const svg = svgEl("svg", {viewBox: "0 0 " + w + " " + hgt, "aria-hidden": "true"});
  const point = ([x,y]: ImagePoint): ImagePoint => [x * w / report.width, y * hgt / report.height];
  const placed: ImagePoint[] = [];
  function position(x: number, y: number): ImagePoint {
    for (let radius = 0; radius <= Math.max(w, hgt); radius += 33) {
      const count = Math.max(1, Math.ceil(2 * Math.PI * radius / 26));
      for (let i = 0; i < count; i++) {
        const angle = i * Math.PI * 2 / count;
        const px = Math.max(16, Math.min(w - 16, x + radius * Math.cos(angle)));
        const py = Math.max(16, Math.min(hgt - 16, y + radius * Math.sin(angle)));
        if (placed.every(([u,v]) => Math.hypot(u - px, v - py) >= 32)) return [px,py];
      }
    }
    return [x,y];
  }
  markers.forEach((marker, index) => {
    const finding = visible[index];
    if (!finding) return;
    const [x,y] = point(finding.point), [u,v] = position(x,y);
    placed.push([u,v]);
    marker.style.left = u + "px";
    marker.style.top = v + "px";
    if (finding.path.length) svg.append(svgEl("polyline", {points: finding.path.map(point).join(" ")}));
    svg.append(svgEl("line", {x1:x, y1:y, x2:u, y2:v}), svgEl("circle", {cx:x, cy:y, r:4}));
  });
  layer.prepend(svg);
}

function openFinding(session: FindingSession, index: number) {
  if (session !== activeEvidence || !session.report || session.saving) return;
  const finding = session.visible[index];
  if (!finding) return;
  session.index = index;
  session.magnified = false;
  session.guide = true;
  const dialog = $("finding-detail");
  if (!dialog.open) {
    session.fromRow = document.activeElement?.classList.contains("finding-row");
    $("finding-close").disabled = false;
    dialog.showModal();
  }
  dialog.scrollTop = 0;
  $("finding-context").textContent = nice(session.side) + " · Mark " + finding.number +
    " · " + (index + 1) + " of " + session.visible.length;
  $("finding-title").textContent = finding.title;
  $("finding-prev").disabled = index === 0;
  $("finding-next").disabled = index === session.visible.length - 1;
  $("finding-explanation").replaceChildren(
    h("strong", {}, finding.confidence ? nice(finding.confidence) + " measurement confidence" : "Check in hand"),
    h("p", {}, finding.detail), h("p", {className: "finding-impact"}, finding.impact));
  const decision = session.report.decisions[finding.id] || "";
  $("finding-decision").value = decision;
  $("finding-decision").disabled = false;
  $("finding-save").textContent = decision ? "Saved for this scan" : "";
  drawCrop();
}

function drawCrop() {
  const session = activeEvidence;
  if (!$("finding-detail").open || !session?.report) return;
  const {index, visible, image, guide, magnified, report} = session;
  const finding = visible[index];
  if (!image || !finding) return;
  const [x,y] = finding.point;
  const canvas = $("finding-crop"), ctx = canvas.getContext("2d");
  if (!ctx) return;
  const w = canvas.width = Math.max(200, Math.round(canvas.clientWidth * 2));
  const hgt = canvas.height = Math.max(160, Math.round(canvas.clientHeight * 2));
  canvas.setAttribute("aria-label", "Magnified " + session.side + " · " + finding.title);
  const xs = [x, ...finding.path.map(p => p[0])], ys = [y, ...finding.path.map(p => p[1])];
  const span = Math.max(35, (Math.min(report.width, report.height) * .16), (Math.max(...xs) - Math.min(...xs)) * 1.24,
    (Math.max(...ys) - Math.min(...ys)) * w / hgt * 1.24) / (magnified ? 2.5 : 1);
  const scale = w / span;
  const sx = Math.max(-span * .08, Math.min(x - span / 2, report.width - .92 * span));
  const sy = Math.max(-hgt * .08 / scale, Math.min(y - hgt / (2 * scale), report.height - .92 * hgt / scale));
  const screen = (p: ImagePoint): ImagePoint => [(p[0]-sx)*scale, (p[1]-sy)*scale];
  ctx.imageSmoothingEnabled = !magnified;
  ctx.drawImage(image, -sx * scale, -sy * scale, report.width * scale, report.height * scale);
  if (guide) {
    ctx.beginPath();
    if (finding.path.length) {
      finding.path.forEach((p,i) => i ? ctx.lineTo(...screen(p)) : ctx.moveTo(...screen(p)));
    } else {
      const [px,py] = screen(finding.point);
      ctx.arc(px, py, Math.min(w, hgt) * .115, 0, 2 * Math.PI);
    }
    ctx.lineWidth = 8; ctx.strokeStyle = "rgba(21,22,31,.8)"; ctx.stroke();
    ctx.lineWidth = 4; ctx.strokeStyle = "#fff"; ctx.setLineDash([10,6]); ctx.stroke();
  }
  $("finding-guide").setAttribute("aria-pressed", String(guide));
  $("finding-guide").textContent = guide ? "Hide guide" : "Show guide";
  $("finding-zoom").textContent = magnified ? "Zoom out" : "Zoom in";
}

async function saveFinding(session: FindingSession, decision: string) {
  if (session !== activeEvidence || !session.report || session.saving) return;
  const {report, index, visible} = session;
  const finding = visible[index];
  if (!finding) return;
  const field = $("finding-decision"), note = $("finding-save");
  session.saving = true;
  field.disabled = $("finding-close").disabled = $("finding-prev").disabled = $("finding-next").disabled = true;
  note.textContent = "Saving…";
  try {
    const saved: Pick<FindingsReport, "decisions" | "revision"> = await api(findingUrl(session), {
      side: session.side, image_sha256: report.image_sha256, revision: report.revision, finding_id: finding.id, decision
    });
    if (session !== activeEvidence) return;
    Object.assign(report, saved);
    drawFindings(session);
    note.textContent = decision ? "Saved for this scan" : "Review cleared";
  } catch (error) {
    if (session !== activeEvidence) return;
    field.value = report.decisions[finding.id] || "";
    note.replaceChildren(h("span", {role: "alert"}, errorMessage(error) + " "),
      reviewButton("Retry", () => saveFinding(session, decision)),
      reviewButton("Reload findings", () => loadFindings(session.card, session.side, session.figure, session.category)));
    if (!$("finding-detail").open) toast("Review could not be saved. Reopen the finding to try again.");
  } finally {
    session.saving = false;
    if (session === activeEvidence) {
      field.disabled = $("finding-close").disabled = false;
      $("finding-prev").disabled = index === 0;
      $("finding-next").disabled = index === visible.length - 1;
    }
  }
}

$("finding-close").onclick = () => $("finding-detail").close();
$("finding-detail").oncancel = event => {
  if (activeEvidence?.saving) event.preventDefault();
};
$("finding-detail").onclose = () => {
  // Saving replaces the row and pin. Return keyboard users to the new control.
  const session = activeEvidence;
  if (!session?.report || $("finding-detail").open) return;
  const items = session.fromRow ? $("findings-panel").querySelectorAll<HTMLButtonElement>(".finding-row") : session.markers;
  items[session.index]?.focus({preventScroll: !session.fromRow});
};
$("finding-prev").onclick = () => activeEvidence && openFinding(activeEvidence, activeEvidence.index - 1);
$("finding-next").onclick = () => activeEvidence && openFinding(activeEvidence, activeEvidence.index + 1);
$("finding-zoom").onclick = () => { if (!activeEvidence) return; activeEvidence.magnified = !activeEvidence.magnified; drawCrop(); };
$("finding-guide").onclick = () => { if (!activeEvidence) return; activeEvidence.guide = !activeEvidence.guide; drawCrop(); };
$("finding-decision").onchange = () => activeEvidence && saveFinding(activeEvidence, $("finding-decision").value);
window.addEventListener("resize", drawCrop);
