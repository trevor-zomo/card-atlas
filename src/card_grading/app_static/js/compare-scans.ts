interface BoundaryTip {
  point: [number, number] | null; reason?: string; provisional?: boolean; wear_mm?: number;
}
interface BoundaryReport extends TipMeasurements {
  corners: Partial<Record<ScanCorner, BoundaryTip>>;
  image_sha256?: string; provisional_corners?: ScanCorner[];
  cut_edge?: string; cut_edge_candidates?: string[];
}
interface BoundaryColumn {cells: HTMLTableCellElement[]; data: BoundaryReport}
type BoundaryRequests = Map<string, BoundaryReport | Promise<BoundaryReport>>;
type LinkedEvidence = NonNullable<ReturnType<typeof backingCoverage>> & {review: string[]; supported: string[]};
type CopySelection = Pick<FrozenCards, "library_key" | "_versions">;

// Image analysis and corner measurements share the cache but use distinct keys.
function cachedBoundary(value: unknown, face: ScanFace): value is BoundaryReport {
  return !!value && typeof value === "object" && "side" in value && value.side === face &&
    "corners" in value && !!value.corners && typeof value.corners === "object";
}
function comparisonRegion(value: string): ComparisonRegion {
  return value === "detail" || value === "tl" || value === "tr" || value === "bl" || value === "br" ? value : "";
}

function observedPair(data: BoundaryReport, side: ScanFace, turned: boolean) {
  const edge = data.cut_edge;
  if (data.side !== side || data.scale_warning || data.corners_seen !== 2 || !edge ||
      !["top","bottom","left","right"].includes(edge) || !Array.isArray(data.cut_edge_candidates) ||
      data.cut_edge_candidates.length !== 1 ||
      data.cut_edge_candidates[0] !== edge) return null;
  const seen = [], missing = [];
  for (const [code,,label] of CORNERS) {
    const key = comparisonCorner(code, turned), tip = data.corners[key];
    const site = side + " " + label.toLowerCase().replace(" ", "-");
    if (key.includes(edge.charAt(0))) {
      if (tip?.point !== null || tip.reason !== "leading_edge") return null;
      missing.push(site);
    } else {
      if (!Array.isArray(tip?.point) || tip.point.length !== 2 || !tip.point.every(Number.isFinite)) return null;
      seen.push(site);
    }
  }
  return {seen:siteNames(seen).toLowerCase(), missing:siteNames(missing).toLowerCase()};
}

// Pass evidence uses native image coordinates. Check both columns before
// adding any labels. Never distribute the saved group totals between scans.
function labelCornerSources(sources: AlignedSources | undefined, cards: [CardView, CardView], face: ScanFace, turned: boolean, columns: [BoundaryColumn, BoundaryColumn]) {
  if (sources?.version !== 1) return false;
  const valid = (list: unknown): list is ScanCorner[] => Array.isArray(list) && new Set(list).size === list.length &&
    list.every(code => ["tl","tr","bl","br"].includes(code));
  const labels: [HTMLTableCellElement, string][] = [], seen = new Set(), supported = new Set();
  for (const [index, owner] of ([[0,"target"],[1,"scan"]] as const)) {
    for (const side of SCAN_FACES) {
      const facts = sources[owner]?.[side], page = incomingPage(cards[index], side);
      if (!facts || !valid(facts.measured) || !valid(facts.backed) || !valid(facts.review) ||
          !pixelCount(facts.extra_rows) || facts.extra_rows !== page?.extra ||
          facts.review.length && !facts.extra_rows ||
          facts.review.some(code => facts.backed.includes(code)) ||
          [...facts.review,...facts.backed].some(code => !facts.measured.includes(code)) ||
          typeof facts.image_sha256 !== "string" || !/^[a-f0-9]{64}$/.test(facts.image_sha256)) return false;
      if (side !== face) continue;
      const {cells, data} = columns[index];
      if (data.side !== face || data.scale_warning || facts.image_sha256 !== data.image_sha256 ||
          facts.measured.length !== data.corners_seen) return false;
      const provisional = data.provisional_corners ?? [], candidates = data.cut_edge_candidates;
      if (!valid(provisional)) return false;
      if (provisional.length && (!Array.isArray(candidates) || candidates.length < 2 ||
          new Set(candidates).size !== candidates.length ||
          !candidates.every(edge => ["top","right","bottom","left"].includes(edge)))) return false;
      for (const [i, [code]] of CORNERS.entries()) {
        const key = comparisonCorner(code, index === 1 && turned);
        const tip = data.corners?.[key], point = tip?.point;
        const possible = provisional.includes(key);
        if (possible !== (tip?.provisional === true)) return false;
        const measured = facts.measured.includes(key);
        if (!measured && !possible) {
          if (point !== null) return false;
          continue;
        }
        if (!Array.isArray(point) || point.length !== 2 || !point.every(Number.isFinite)) return false;
        // A possible tip can have source pixels for inspection. It must
        // never receive a measurement or a backing label.
        if (provisional.length && candidates?.some(edge => key.includes(edge.charAt(0))) !== possible) return false;
        if (possible) {
          if (measured) return false;
          continue;
        }
        // Count each physical corner once, in the orientation of the original.
        seen.add(code);
        if (facts.backed.includes(key)) supported.add(code);
        labels.push([cells[i]!, facts.backed.includes(key) ? "Backed" :
          facts.review.includes(key) ? "JPEG review" : "Backing unverified"]);
      }
    }
  }
  for (const [cell, label] of labels) cell.append(h("br"), h("small", {}, label));
  return "Selected pair · " + seen.size + "/4 " + face + " corners measured · " + supported.size + " backed";
}

// Each table belongs to one rendering of the pair. A late response only
// writes to its own cells, even when the collector changes face or region.
function scanReadings(original: CardView | undefined, scan: CardView, face: ScanFace, turned: boolean, region: HTMLSelectElement, requests: BoundaryRequests, note: HTMLElement, alignment: () => CopyAlignment | null, update: () => void) {
  const columns: BoundaryColumn[] = [];
  const headings = h("tr", {}, h("th", {scope:"col"}, "Corner"));
  const rows = CORNERS.map(([code, , label]) => {
    const button = h("button", {type:"button", ariaPressed:String(region.value === code),
      onclick:() => { region.value = region.value === code ? "" : code; update(); }},
      label.charAt(0) + label.slice(1).toLowerCase());
    return h("tr", {}, h("th", {scope:"row"}, button));
  });
  for (const [index, card] of [original, scan].entries()) {
    const name = index ? "Rescan" : "Original";
    const title = h("th", {scope:"col"}, name);
    headings.append(title);
    const available = !!card?.[face === "front" ? "front_file" : "back_file"];
    const cells = rows.map(row => {
      const cell = h("td", {}, available ? "…" : "No image");
      row.append(cell);
      return cell;
    });
    if (!card || !available) continue;
    const key = boundaryCacheKey(card, face);
    const measure = async () => {
      title.replaceChildren(name);
      try {
        let request = requests.get(key);
        if (!request) {
          const cached = inspectCache[key];
          request = cachedBoundary(cached, face) ? cached : requestBoundary(card, key, face);
          requests.set(key, request);
        }
        const data = await request;
        title.append(data.scale_warning ? " · Check resolution" : " · " + data.corners_seen + "/4");
        cells.forEach((cell, i) => {
          const code = comparisonCorner(CORNERS[i]![0], index === 1 && turned);
          const tip = data.corners[code];
          cell.textContent = data.scale_warning ? "Unverified" : tipReading(tip, calibratedScan(card)) || "—";
          cell.classList.toggle("muted", !tip?.point || !!tip?.provisional);
          if (tip?.reason || tip?.provisional) cell.title = tipExplanation(data, tip) || "";
        });
        columns[index] = {cells,data};
        const aligned = alignment();
        if (!original || !aligned || !columns[0] || !columns[1]) return;
        const supplied = Object.hasOwn(aligned, "corner_sources");
        const summary = supplied && labelCornerSources(aligned.corner_sources, [original,scan], face, turned, [columns[0], columns[1]]);
        if (supplied && !summary) {
          note.replaceChildren("Per-scan backing unavailable. Reopen the comparison to check both scans.");
          return;
        }
        const first = observedPair(columns[0].data, face, false), second = observedPair(columns[1].data, face, turned);
        if (first && second) note.replaceChildren(first.seen === second.seen ?
          "Both scans measured only " + first.seen + ". Both exclude the same feed edge · " + first.missing + "." :
          "In the original orientation · " + original.card_id + " measured " + first.seen +
            " · " + scan.card_id + " measured " + second.seen);
        if (!supplied) note.append(" Per-scan backing unavailable.");
        if (summary) note.prepend(h("strong", {}, summary), h("br"));
      } catch {
        requests.delete(key);
        for (const cell of cells) cell.textContent = "—";
        title.append(centerButton("Retry", measure));
      }
    };
    measure();
  }
  return h("table", {className:"scan-readings", ariaLabel:nice(face) + " corner measurements by scan"},
    h("thead", {}, headings), h("tbody", {}, ...rows));
}

function compareScans(scan: CardView, otherCopies?: CardView[] | null, initialFace: ScanFace | "" = "") {
  if (positionConflict(scan)) return showPositions(scan);
  const byId = centerCards(), item = centerMatches().find(p => p.card_id === scan.card_id);
  const linked = scan.duplicate === "rescan";
  const deciding = !linked && !otherCopies;
  const selection = freezeCards([scan.card_id]);
  // A rejected target must never reappear through same_as, or silently
  // transfer the decision to the first different copy in the list.
  const possible: string[] = otherCopies ? otherCopies.map(c => c.card_id) : linked ? [scan.same_as] :
    Array.isArray(item?.candidates) ? item.candidates : [];
  const ids = [...new Set(possible.filter(id => id !== scan.card_id && byId.has(id)))];
  const suggested = deciding && item && ids.includes(item.target_id) ? item.target_id : "";
  const choose = deciding && (ids.length > 1 || !suggested);
  const readings: BoundaryRequests = new Map();
  const saved = h("div", {className:"saved-pair"});
  const measurements = h("div", {className:"pair-measurements"});
  const version = centerPage("matches", otherCopies ? "Compare copies" : linked ? "Compare rescans" : "Check match");
  const fromReview = linked && !!initialFace;
  $("center-tabs").hidden = fromReview;
  const passes = fromReview ? state.cards.filter(c => c.duplicate === "rescan" && c.same_as === scan.same_as) : [];
  const pass = passes.length > 1 && h("select", {ariaLabel:"Choose a rescan",
    onchange:event => {
      const selected = byId.get(event.target.value);
      if (selected) showPair(selected, null, face);
    }}, ...passes.map(c =>
    h("option", {value:c.card_id, selected:c.card_id === scan.card_id},
      [c.card_id, c.dpi && c.dpi + " dpi"].filter(Boolean).join(" · "))));
  const pick = h("select", {ariaLabel:"Original copy"}, ...ids.map(id => {
    const card = byId.get(id)!;
    return h("option", {value:id}, [...new Set([id,copyName(card),cardTitle(card)].filter(Boolean))].join(" · "));
  }));
  if (choose) pick.prepend(h("option",{value:""},"Choose the original"));
  pick.value = choose ? "" : ids[0] || "";
  const results = h("div", {className:"match-pair"});
  const foot = h("div", {className:"center-actions"});
  const front = centerButton("Front", () => display("front")), back = centerButton("Back", () => display("back"));
  const region = h("select", {ariaLabel:"Area to compare"},
    h("option", {value:""}, "Whole card"), ...CORNERS.map(([code, , name]) => h("option", {value:code}, name + " corner")),
    h("option", {value:"detail"}, "Print detail"));
  const flipped = new Set<ScanFace>(), manual = new Set<ScanFace>();
  const printNotice = h("p", {className:"review-warning", hidden:true});
  const placement = h("div",{hidden:true});
  let printConflict = false, ready = false;
  let aligned: CopyAlignment | null = null, review: ReturnType<typeof reviewCopy> | null = null;
  let request = 0, view = 0;
  const current = () => centerDialog.open && centerState.version === version;
  // A background refresh can replace an original while its comparison is open.
  // Retire every callback and the old readings before showing a new decision.
  const choice = () => {
    const match = deciding ? centerMatches().find(m => m.card_id === scan.card_id) : undefined;
    const target = match?.local_read_version && centerCards().get(match.target_id);
    return JSON.stringify([match?.target_id, match?.candidates, match?.local_read_version,
      !!directedRead(centerCards().get(scan.card_id)), sharedScanEntries(scan),
      target && [target.edit_version, scanVersion(target), target.card_code, target.protection,
        positionConflict(target), sharedScanEntries(target)]]);
  };
  const initial = choice();
  const retire = () => {
    if (!current()) return;
    centerPage("matches","Comparison changed");
    centerMessage(copyChanged);
    centerContent.append(centerButton("Reopen matches",() => openCenter("matches"),"primary"));
  };
  centerState.checkComparison = () => {
    if (!current()) return;
    if (review ? !review.current() : libraryChanged || !sameSelection(selection,[scan.card_id]) ||
        initial !== choice()) retire();
  };
  const flip = centerButton("Turn right image", () => {
    manual.add(face);
    if (flipped.has(face)) flipped.delete(face); else flipped.add(face);
    display(face);
  });
  let face: ScanFace = initialFace || "front";
  const display = (side: ScanFace) => {
    const shown = ++view, target = pick.value;
    const live = () => current() && view === shown && pick.value === target;
    face = side;
    const original = byId.get(pick.value);
    front.setAttribute("aria-pressed", String(side === "front"));
    back.setAttribute("aria-pressed", String(side === "back"));
    flip.setAttribute("aria-pressed", String(flipped.has(side)));
    flip.textContent = flipped.has(side) ? "Reset right image" : "Turn right image";
    const figure = (card: CardView | undefined, label: string) => h("div", {className:"match-face"},
      h("strong", {}, label, linked && card && hasAIGrade(card) && " · AI " + card.ai_grade),
      card?.[side === "front" ? "front_file" : "back_file"] ? comparisonImage(card, side, comparisonRegion(region.value), label, card === scan && flipped.has(side))
        : h("div", {className:"match-art"}, card ? "No " + side : "No original"),
      card && !linked && h("b", {}, cardTitle(card)),
      card && !linked && h("div", {className:"match-set"}, [card.year, nice(card.brand)].filter(Boolean).join(" ") || "Set unknown"),
      card && h("small", {}, card.card_id),
      card && !linked && centerText((state.cards.some(c=>c.duplicate === "rescan" && c.same_as === card.card_id)
        ? "Saved group · " : "") + pairSummary(card, side)),
      card && !linked && comparisonMeasurements(card, side, card === scan && flipped.has(side)),
      card && !fromReview && centerButton("Open card", () => centerDetail(card)));
    results.replaceChildren(figure(original, otherCopies && original ? copyName(original) : "Original"),
      figure(scan, otherCopies ? copyName(scan) : linked ? "Rescan" : "New scan"));
    const plan = review;
    const hint = original && aligned && plan?.current() && (linked || otherCopies || !plan.issue)
      ? printPlacement(aligned,scan,original,flipped) : null;
    placement.hidden = !hint;
    placement.replaceChildren(...(hint ? [hint] : []));
    if (linked) {
      const pending = backingUnderReview(original) || backingUnderReview(scan);
      const shared = sharedScanNotice(scan);
      const evidence = pending || shared ? null : linkedBacking(scan, original) && linkedBacking(original, original);
      const count = evidence ? " · " + evidence.supported.length + "/8 supported" : "";
      saved.replaceChildren(h("strong", {}, cardTitle(original || scan)),
        shared || (pending ? "Previous measurement · Measure again from saved scans" :
          original ? "Saved result across linked scans · " + pairSummary(original, side, false) + count : "Original unavailable"));
      const alignedPair = hint && evidence && !manual.has(side);
      const note = centerText(alignedPair ? "This table shows only the two selected scans." :
        "Rows follow the displayed images. Match the artwork before comparing physical corners.");
      const alignment = () => alignedPair && live() && plan?.current() ? aligned : null;
      measurements.replaceChildren(scanReadings(original, scan, side, flipped.has(side), region, readings, note, alignment, () => display(face)), note);
      if (original && evidence?.review.length) {
        const pages = linkedReviewPages(scan, evidence, true);
        measurements.append(centerText(siteNames(evidence.review) + " in " + original.card_id +
          " orientation · 0.5 mm backing unconfirmed. Inspect the original JPEG rows before another pass."));
        if (pages.length) measurements.append(h("div", {className:"original-actions"}, pages));
      }
    }
    foot.replaceChildren();
    if (state.rescan_session?.current?.scan_id === scan.card_id)
      foot.append(centerButton("Back to session", () => openCenter("session")));
    if (deciding) {
      const prompt = centerText(!original ? (ids.length ? "Choose the original before comparing." :
        "No eligible original. Check the new scan or keep it separate.") :
        plan?.issue || (!ready ? "Checking the two scans…" : region.value ? "Choose Whole card and check both faces." : ""));
      let armed = false, checking = false;
      const confirm = copyButton("Confirm same copy", async () => {
        if (!live() || secondClick || confirm.disabled || checking || !ready || printConflict || region.value) return;
        if (!original || !plan?.ready()) return retire();
        if (!armed) {
          armed = true;
          prompt.textContent = verifyCopy(scan,original);
          confirm.replaceChildren("Confirm rescan");
          return;
        }
        checking = confirm.disabled = true;
        try {
          const proof = await plan.approve(() => live() && armed && !centerState.busy);
          if (!live() || !plan.intact() || centerState.busy) throw new Error(copyChanged);
          return await resolveMatch(scan,original,proof);
        } catch (error) { if (live()) centerMessage(errorMessage(error)); }
      }, "primary");
      confirm.disabled = true;
      const keep = copyButton("Keep separate", () => {
        if (secondClick) return;
        if (!live() || checking || !sameSelection(selection,[scan.card_id]) || cardEdits.has(scan.card_id))
          return centerMessage(copyChanged);
        return resolveMatch(scan,null,{library_key:selection.library_key,_versions:selection._versions});
      });
      const local = localRescanButton(scan);
      if (local) foot.append(local);
      foot.append(prompt,confirm,keep);
      if (!original || plan?.issue || printConflict) foot.append(centerButton("Edit new scan", () => centerDetail(scan,true)));
      if (original && ready && !printConflict && !region.value && plan && !plan.issue)
        plan.observe(results,side,(ok,warning) => {
          if (!live() || checking) return;
          confirm.disabled = !ok;
          prompt.textContent = warning || (armed ? verifyCopy(scan,original) : "Check the wear and print marks. Keep separate copies if unsure.");
        });
    }
  };
  const align = async () => {
    const selection = ++request, target = pick.value;
    flipped.clear();
    manual.clear();
    printConflict = false;
    printNotice.hidden = true;
    printNotice.textContent = "";
    aligned = null;
    ready = false;
    const original = byId.get(target);
    const live = () => current() && selection === request && pick.value === target;
    review = original ? reviewCopy(scan,original,live,deciding) : null;
    display(face);
    if (!original || !ids.includes(target)) return;
    try {
      const sources = linked && linkedBacking(scan, original) && linkedBacking(original, original);
      const result = await copyAlignment(scan, original, !!sources);
      if (!live()) return;
      aligned = result;
      ready = true;
      for (const side of result.half_turn) if (!manual.has(side)) flipped.add(side);
      const conflict = alignmentIssue(result);
      if (conflict) {
        printConflict = true;
        printNotice.textContent = conflict +
          (linked || otherCopies ? "" : " Check both faces before grading the new card.");
        printNotice.hidden = false;
      }
      display(face);
    } catch (_) {
      if (!live()) return;
      printConflict = true;
      ready = true;
      printNotice.textContent = noAlignment;
      printNotice.hidden = false;
      display(face);
    }
  };
  pick.onchange = align;
  region.onchange = () => display(face);
  const sameFiles = deciding && scan.same_files_as && byId.has(scan.same_files_as) && scan.same_files_as !== scan.card_id;
  centerContent.append(linked ? saved : centerText(otherCopies ? "Compare wear and print marks on these separate copies."
    : item?.reason || "Check both sides before combining measurements."),
    ...(sameFiles ? [h("p",{className:"notice warn"},"Both files match " + scan.same_files_as +
      ". Repeated images cannot identify a physical copy.")] : []),
    ...(item?.facts?.length ? [h("div", {className:"reading-facts"}, item.facts.map(f => h("span", {}, f)))] : []),
    ...(suggested && choose ? [centerText("Suggested original · " + suggested +
      ". Choose it only after checking the physical card.")] : []),
    h("div", {className:"pair-controls"}, (ids.length > 1 || choose && ids.length > 0) && pick, pass,
      h("div", {className:"center-actions"}, front, back), region, flip),
    results, ...(linked ? [measurements] : []), placement, printNotice, foot);
  return align();
}
async function resolveMatch(scan: CardView, original: CardView | null, selection: CopySelection) {
  if (centerState.busy) return;
  const separateMessage = (result: CopyReceipt) => result.check_pair ?
    "Kept separate. Check that both faces belong to this card before grading." : "Kept as a separate copy.";
  const submit = async () => {
    const response = await copyRequest("/api/rescans/match", {card_id:scan.card_id, stamp:scan.scanned_at,
      decision:original ? "link" : "separate", target_id:original?.card_id, target_stamp:original?.scanned_at,
      code:scan.card_code, ...selection});
    if (!response?.activity_id || response.card_id !== (original || scan).card_id ||
        response.linked !== !!original || original && !response.run_id) {
      refreshPending = true;
      throw new Error("No match receipt arrived. Reload and check Activity before deciding again.");
    }
    return response;
  };
  if (inboxDialog.open && state.rescan_session?.current?.scan_id !== scan.card_id) {
    centerDialog.close();
    return saveFlow(reviewFlow, submit, result => original ?
      "Linked rescan. Check measurement history for proposed changes." : separateMessage(result));
  }
  const version = centerState.version;
  centerState.busy = true;
  centerMessage("Saving your decision…");
  let saved = false;
  try {
    const answer = await submit();
    saved = refreshPending = true;
    await refresh();
    if (!centerDialog.open || version !== centerState.version) return;
    if (state.rescan_session?.current?.scan_id === scan.card_id || state.rescan_session?.current?.phase === "separate")
      openCenter("session");
    else if (answer.run_id) await openRun(answer.run_id);
    else { openCenter("matches"); centerMessage(separateMessage(answer)); }
  } catch (e) {
    if (version === centerState.version) centerMessage(saved ? "Decision saved. Reload to see the current matches." : errorMessage(e));
  }
  finally { centerState.busy = false; }
}
