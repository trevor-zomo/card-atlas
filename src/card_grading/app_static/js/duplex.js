// A read-only side-by-side loupe. The selected scan is the reference. Apply
// the same reflection to all four opposite corners, including on sideways backs.
function faceComparison(data, photos, names, titles, pick, order) {
  const panel = $("wb-duplex"), body = panel.closest(".wb-body"), pair = data.defects.duplex;
  const side = data.side, other = side === "front" ? "back" : "front";
  const label = s => s === "front" ? "Front" : "Back";
  const idle = { select() {}, close() {} };
  panel.replaceChildren();
  panel.hidden = true;
  body.classList.remove("wb-comparing", "wb-other-match");
  body.querySelector(".wb-duplex-stage")?.remove();
  if (!pair || pair.status === "single") return idle;
  panel.hidden = false;
  if (!pair.options || !photos[other]) {
    const why = { missing_pair: "The opposite scan is unavailable.", no_evidence: "One face has no measurable corners.",
      incompatible: "The two scan sizes are incompatible.", pair_warning: "Check that both images belong to the same card." };
    panel.append(h("strong", {}, "Face comparison unavailable"), h("p", {}, why[pair.status] || "Reopen this scan to compare."));
    return idle;
  }

  const options = Object.entries(pair.options);
  const stage = h("section", { className: "wb-duplex-stage", ariaLabel: "Registered corner crops" });
  body.querySelector(".wb-stage").append(stage);
  const toggle = h("button", { type: "button", id: "wb-compare" });
  const note = h("span"), controls = h("div", { className: "wb-pair-controls" });
  panel.append(h("div", { className: "wb-pair-top" }, toggle, note), controls);
  const source = { feed: "Feed edges", edges: "Edge profiles", edges_and_feed: "Edges and feed",
    load: "Inferred from scan load", ambiguous: "Orientation unclear", conflict: "Conflicting edges" };
  const reason = { feed: "The thinner margins agree with one feed edge per face.",
    edges: "Two or more edge profiles favor this orientation. Corner wear was excluded from matching.",
    edges_and_feed: "The feed edges and the edge profiles favor the same orientation.",
    load: pair.votes + " other pairs from this load agree after undoing saved rotations. Check this pair visually.",
    conflict: "The edge evidence conflicts. Check the physical card before choosing a preview.",
    ambiguous: "Either orientation could fit. Select a preview to compare all four corners." };
  const status = { similar_wear: "Similar tip loss", little_setback: "Little measured tip loss",
    different: "Different tip loss", inconclusive: "Shape unclear", uncertain: "Weak measurement", missing: "Missing evidence" };
  let key, open = false, choice = pair.suggested, guided = true, pending = false, failed = false;
  const match = (option, k) => side === "front" ? k : Object.keys(option.pairs).find(f => option.pairs[f].back === k);
  const counterpart = (option, k) => side === "front" ? option.pairs[k].back : match(option, k);
  const mm = n => n.toFixed(3) + " mm";

  /** @param {[number, number, number, number]} [matrix] */
  function crop(face, code, matrix) {
    const info = pair.faces[face], tip = info.corners[code];
    const tile = h("div", { className: "wb-pair-tile" }, h("strong", {}, label(face) + " · " + names[code]));
    if (!tip.point) {
      tile.append(h("div", { className: "wb-pair-missing" }, BOUNDARY_REASONS[tip.reason]?.[0] || "Missing tip"),
        h("span", {}, "Unmeasured"));
      return tile;
    }
    const size = 640, span = 4.8 * data.dpi / 25.4;
    const canvas = h("canvas", { width: size, height: size, ariaLabel: label(face) + " " + names[code] + " corner" });
    const ctx = canvas.getContext("2d");
    const tx = size * (key[1] === "l" ? .26 : .74), ty = size * (key[0] === "t" ? .26 : .74);
    const [a, b,, c, d] = info.matrix;
    const level = new DOMMatrix([a, c, b, d, 0, 0]).inverse();
    ctx.translate(tx, ty);
    ctx.scale(size / span, size / span);
    if (matrix) ctx.transform(...matrix, 0, 0);
    ctx.transform(level.a, level.b, level.c, level.d, 0, 0);
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(photos[face], -tip.point[0], -tip.point[1]);
    if (guided) {
      ctx.resetTransform();
      ctx.setLineDash([9, 7]);
      ctx.beginPath(); ctx.moveTo(tx, 0); ctx.lineTo(tx, size); ctx.moveTo(0, ty); ctx.lineTo(size, ty);
      ctx.strokeStyle = "#06111add"; ctx.lineWidth = 4; ctx.stroke();
      ctx.strokeStyle = "#67f4e8"; ctx.lineWidth = 2; ctx.stroke();
    }
    tile.append(canvas, h("span", {}, (tip.flags.includes("range_limit") ? "≥ " : "") + mm(tip.wear_mm) +
      " · " + tip.confidence));
    return tile;
  }

  function result(option) {
    const f = match(option, key), finding = option.pairs[f];
    const shared = finding.shared.map(kind => titles[kind]).join(" · ");
    const title = shared ? shared + " · Both faces" : status[finding.shape];
    const delta = finding.difference_mm == null ? "" : " · Δ " + mm(finding.difference_mm);
    const evidence = h("div", { className: "wb-pair-result", ariaLive: "polite" }, h("strong", {}, title + delta));
    const summary = { similar_wear: "Both faces show compatible shape changes. Check the card before assigning a cause.",
      different: "The measurements disagree. Check the orientation, clipping and print near the tip.",
      inconclusive: "There is insufficient evidence of the same shape change on both sides.",
      little_setback: "Neither face shows substantial tip loss at this resolution.",
      uncertain: "At least one measurement has low confidence. The two readings cannot corroborate each other.",
      missing: "An unseen tip cannot confirm or rule out damage." };
    evidence.append(h("p", {}, summary[finding.shape]));
    if (finding.front_marks.length) {
      const marks = finding.front_marks.map(k => titles[k]).join(" · ");
      evidence.append(h("p", {}, h("strong", {}, "Front · " + marks)),
        h("p", {}, "Color is assessed only on the front."));
    }
    if (finding.shape === "missing") {
      const measured = order.filter(k => option.pairs[match(option, k)].shape !== "missing");
      if (measured.length) {
        const next = measured.find(k => option.pairs[match(option, k)].shape !== "uncertain") || measured[0];
        evidence.append(h("button", { type: "button", className: "wb-pair-reset", onclick: () => pick(next) },
          "Show measured pair · " + names[next]));
      } else {
        evidence.append(h("p", {}, "No corner is measurable on both faces in this orientation."));
      }
    }
    return evidence;
  }

  function render() {
    toggle.textContent = open ? "Return to scan" : "Compare faces";
    toggle.setAttribute("aria-expanded", String(open));
    note.textContent = choice && choice !== pair.suggested ? "Manual preview" : source[pair.status];
    body.classList.toggle("wb-comparing", open);
    // A manual preview (or a stale opposite image) must never display the
    // support assessment for a different physical corner.
    body.classList.toggle("wb-other-match", open && (failed || pending || choice !== pair.suggested));
    controls.replaceChildren();
    stage.replaceChildren();
    if (!open) return;
    if (failed || pending) {
      stage.append(h("p", {}, failed ? "The other image could not be verified. Reopen the inspector." : "Loading both scans…"));
      return;
    }
    const selected = pair.options[choice];
    const buttons = options.map(([name, option]) => {
      const button = h("button", { type: "button", onclick: () => {
        choice = name;
        render();
        controls.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
      } }, label(other) + " · " + names[counterpart(option, key)]);
      button.dataset.reflection = name;
      button.setAttribute("aria-pressed", String(name === choice));
      return button;
    });
    const restore = h("button", { type: "button", className: "wb-pair-reset",
      onclick: () => { choice = pair.suggested; render(); } }, pair.suggested ? "Restore suggestion" : "Show both choices");
    controls.append(h("p", {}, choice === pair.suggested ? reason[pair.status] :
      "This preview applies to all four corners until you close the inspector. Grades stay unchanged."),
      h("div", { className: "wb-pair-choices" }, ...buttons));
    if (choice !== pair.suggested) controls.append(restore);
    if (selected) controls.append(result(selected));
    const grid = h("div", { className: "wb-pair-grid" }, crop(side, key));
    for (const [name, option] of options) {
      if (!choice || choice === name) grid.append(crop(other, counterpart(option, key), option.matrix));
    }
    const guides = h("button", { type: "button", id: "wb-pair-guides", onclick: () => {
      guided = !guided; render(); $("wb-pair-guides")?.focus({ preventScroll: true });
    } }, "Guides");
    guides.setAttribute("aria-pressed", String(guided));
    stage.append(h("div", { className: "wb-tools" }, h("span", {}, "4.8 mm across · " + label(other) + " mirrored"), guides),
      grid, h("div", { className: "wb-pair-caption" }, !choice ? "Two possible matches · Choose an orientation" :
        choice !== pair.suggested ? "Manual preview" : "Suggested match · " + source[pair.status]));
  }

  toggle.onclick = async () => {
    open = !open;
    const load = open && typeof photos[other] === "string" && !pending;
    if (load) pending = true;
    if (open && !data.corners[key]) {
      const option = pair.options[choice];
      pick((option && order.find(k => option.pairs[match(option, k)].shape !== "missing")) || order[0]);
    }
    if (load) {
      render();
      const image = new Image(), info = pair.faces[other];
      image.src = libraryAssetUrl(photos[other]);
      try {
        await image.decode();
        if (image.naturalWidth !== info.width || image.naturalHeight !== info.height) throw new Error("Scan changed");
        photos[other] = image;
        failed = false;
      } catch { failed = true; }
      pending = false;
    }
    if (toggle.isConnected) render();
  };
  render();
  return {
    select(k) { key = k; if (!data.corners[k]) open = false; render(); },
    close() { open = false; render(); },
  };
}
