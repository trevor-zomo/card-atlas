// The saved judgment and the inspection of this particular scan are separate.
// Looking at findings never changes a grade or a price.
function resetCardReview() {
  resetEvidence();
  if (!selected) stageMode = "card";
  for (const id of ["grade-details", "owner-panel", "centering-details"]) $(id).open = false;
  for (const id of ["compare-dialog", "rescan-dialog"]) if ($(id).open) $(id).close();
}

function borderShare(card) {
  const share = amount(card.border_marks);
  return share == null || !Number.isFinite(share) ? "" : Math.round(100 * share) + "%";
}

function gradeSummary(card) {
  if (disputedReturn(card)) return {source:"none", grade:null, comparison:null,
    recommendation:card.grading_status === "submitted" ? "At PSA · Check PSA history" : "Check PSA history",
    reason:card.grading_conflict || "Check the physical copy and the original submission in Card history."};
  if (aiGradingPaused(card)) {
    const comparison = manualQueueComparison(card);
    return {source: card.own_grade ? "owner" : "none", grade: card.own_grade || null,
      comparison, hypothetical:!!comparison,
      recommendation: "AI grading paused",
      reason: captureAdvice(typeof card.grade_review?.advice === "string" && card.grade_review.advice ||
        "Review both images and check the saved measurements.")};
  }
  const saved = card.review_summary;
  const fallback = {
    source: card.own_grade ? "owner" : card.ai_grade ? "ai" : card.scan_grade ? "scan" : "none",
    grade: card.own_grade || card.ai_grade || card.scan_grade || null,
    recommendation: "Review before grading", reason: "Check the scans and available prices before deciding."
  };
  if (priceUnconfirmed(card)) return {...fallback, recommendation:"Check identity",
    reason:numberOnlyPrice(card) ? "The guide matched only the card number. Verify the player and set before using these prices." :
      "Verify the player, set and printing before using the guide prices."};
  if (card.grading_status && saved) return saved.recommendation === "Consider grading" ?
    {...fallback, recommendation:"Check grading status"} : {...saved, comparison:null};
  const quote = saved?.comparison;
  if (quote?.grade != null) {
    const grade = Number(card.own_grade || card.ai_grade);
    const current = quoteComparison(card, grade);
    if (saved.source !== fallback.source || saved.grade !== grade || quote.grade !== grade ||
        quote.raw !== quoteCents(rawQuote(card)) || quote.price !== quoteCents(priceAt(card, grade)) ||
        quote.fee !== quoteCents(state.settings?.fee) ||
        ["gain", "net"].some(key => quote[key] != null && quote[key] !== current?.[key]) ||
        (quote.break_even != null && quote.break_even !== quote.raw + quote.fee))
      return {...fallback, comparison:gain(card) !== null ? current : null};
  }
  if ((saved?.comparison?.gain != null || saved?.recommendation === "Consider grading") && !quotedGrade(card)) {
    const reason = "This scenario is excluded from submission totals. Check the grade, scan evidence and exact quote.";
    if (saved.comparison && ["owner","ai"].includes(saved.source) && saved.grade === saved.comparison.grade)
      return {...saved, hypothetical:true, recommendation:"Hypothetical comparison", reason};
    return {...fallback, recommendation:"Grade needed", reason};
  }
  if (["Consider grading","Below your target"].includes(saved?.recommendation) ||
      /^Across the AI estimates/.test(saved?.reason)) {
    if (productConflict(card)) return {...fallback, comparison:quote, reason:"Check the sport and series before choosing the set."};
    const model = !card.own_grade && modelQuote(card);
    const net = card.own_grade ? gain(card) : model?.current ? model.net / 100 : null;
    if (model && !model.complete) return {...fallback, comparison:quote,
      recommendation:model.above ? "Check the grade" : "Check graded prices",
      reason:model.above ? "The model includes grades above the scan limit." :
        "Some grades in the estimate have no confirmed price."};
    const advice = net <= 0 ? "Keep raw" : meetsTarget(net) ? "Consider grading" : "Below your target";
    if (net == null || saved.recommendation !== advice) return {...fallback, comparison:quote};
  }
  return saved || fallback;
}
function scanLimitReason(card) {
  return aiGradingPaused(card) ? gradeSummary(card).reason : card.grade_review?.limiter || card.condition_note;
}
function comparableLeaders(copies) {
  const cards = centerCards();
  return copies.leaders.every(id => cards.has(id) && !aiGradingPaused(cards.get(id))) ? copies.leaders : [];
}
const gradeNames = {owner: "Your grade", ai: "AI estimate", scan: "Scan limit", none: "No grade yet"};
const reviewPrice = price => amount(price) > 0 ? money(price) : "—";
function modelRangeText(interval) {
  if (!interval) return "";
  const grades = interval.low === interval.high ? "Grade " + interval.low : "Grades " + interval.low + "–" + interval.high;
  return grades + " · " + modelPercent(interval.share) + " of model probability";
}
const reviewButton = (title, action, className = "small") =>
  h("button", {type: "button", className, onclick: action}, title);

function revealReview(id) {
  const panel = id === "price-details" ? "prices" : id === "owner-panel" ? "review" : "inspect";
  selectReviewPanel(panel);
  const block = $(id);
  if (block.tagName === "DETAILS") block.open = true;
  block.scrollIntoView({block: "start"});
  const focus = block.querySelector("summary, button:not(:disabled)");
  if (focus) focus.focus({preventScroll:true});
  else $("panel-" + panel).focus({preventScroll:true});
}
function inspectArea(mode, category = "all", preferredSide = "") {
  const card = current();
  if (!card || (preferredSide && !card[preferredSide + "_file"])) return;
  const side = preferredSide || loupeSide;
  const already = stageMode === mode && side === loupeSide;
  if (preferredSide === side) detailFace = side;
  loupeSide = side;
  setStageMode(mode);
  if (mode === "findings" && activeEvidence) {
    activeEvidence.category = category;
    if (already && activeEvidence.report) drawFindings(activeEvidence);
  }
  $("stage-" + mode).focus({preventScroll: true});
}

function inspectCondition(area, side) {
  if (area === "centering") inspectArea("centering", "all", "front");
  else inspectArea("findings", area === "findings" ? "all" : area, side);
}

// Keep the compact condition panel and the full explanation on the same next step.
function gradeActionButton(card, expanded = false) {
  const action = card.grade_review?.action;
  if (action === "verify") {
    if (isRescan(card) || positionConflict(card)) return null;
    return reviewButton("Check pair", () => openRepairs(card.card_id), "small primary");
  }
  if (card.protection || hasSharedScan(card)) return null;
  if (card.front_file && (action === "measure" || (!action && !card.scan_grade && !card.condition_note))) {
    return reviewButton("Measure scans", remeasureCard, "small primary");
  }
  if ((action === "rescan" || (expanded && action === "optional")) && card.batch && !isRescan(card)) {
    return reviewButton("Prepare rescan", () => showRescanSetup(card));
  }
  return null;
}

function gradeFactor(card, factor) {
  const {name, area, side, detail, binding, limit} = factor;
  const target = scanTarget(card, area, side || loupeSide);
  const canOpen = !card.miscut && target.available;
  const paused = aiGradingPaused(card);
  const row = h(canOpen ? "button" : "div", {className: "grade-factor" + (!paused && binding ? " limiting" : "")},
    h("span", {className: "grade-factor-top"},
      h("strong", {}, name),
      h("span", {className: "grade-cap"}, paused ? "Paused" : limit == null ? "Unknown" : "Up to " + limit)),
    h("span", {className: "grade-evidence"}, detail),
    !paused && binding && h("span", {className: "grade-binding"}, "Sets the scan limit"));
  if (canOpen) {
    row.type = "button";
    row.onclick = () => inspectCondition(area, scanTarget(card, area, side || loupeSide).side);
    row.append(h("span", {className: "grade-arrow", ariaHidden: "true"}, "›"));
  }
  return row;
}

// Quotes are in cents. The scan limit alone can never select a sale price.
function gradingComparison(c) {
  const facts = [["Raw", gradeCash(c.raw)]];
  if (c.grade != null) facts.push(["If grade " + c.grade, gradeCash(c.price)]);
  facts.push(["Grading fee", gradeCash(c.fee)]);
  if (c.grade != null) facts.push(["After fee", gradeCash(c.net)], ["Gain vs. raw", gradeGain(c.gain)]);
  facts.push(["Break-even sale", gradeCash(c.break_even)]);
  return h("dl", {className: "review-comparison", ariaLabel: "Grade and price comparison"},
    ...facts.map(([label, value]) => h("div", {}, h("dt", {}, label), h("dd", {}, value))));
}

// Keep the full arithmetic and the guide ladder together. On Review a
// single line answers what the quoted grade would change after the fee.
function renderReviewPrices(card, summary, held) {
  const preview = $("value-preview"), prices = $("price-summary");
  preview.replaceChildren();
  if (held) {
    prices.replaceChildren(h("p", {}, "Check that both scans belong to this card before comparing grades and prices."));
    return;
  }
  const comparison = !card.miscut && summary.comparison;
  const personal = amount(card.value) > 0 ? "Your value " + money(card.value) : "";
  const quotes = [["Raw", rawQuote(card)], ...[8,9,10].map(g => ["PSA " + g, priceAt(card, g)])];
  const hasQuotes = quotes.some(([, value]) => amount(value) > 0);
  const large = quotes.some(([, value]) => reviewPrice(value).length > 7);
  const footer = comparison ? "Before shipping and selling fees" :
    card.miscut ? (hasQuotes ? "Your prices" : "Check sales of similar miscuts") :
    quotes.some(([, value]) => !(amount(value) > 0)) ? "— Price unavailable" : "Guide prices";
  prices.replaceChildren(h("h3", {}, summary.recommendation || "Grading costs"),
    h("p", {className:"review-note"}, summary.reason || ""),
    comparison ? gradingComparison(comparison) :
      h("dl", {hidden: !!card.miscut && !hasQuotes, className:"review-quotes" + (large ? " large" : "")},
        ...quotes.map(([label, value]) => h("div", {}, h("dt", {}, label), h("dd", {}, reviewPrice(value))))),
    h("p", {className:"review-note"}, [personal, footer].filter(Boolean).join(" · ")));
  if (card.miscut) return;
  const data = comparison && comparison.grade != null && comparison.price != null;
  const metric = (label, value) => h("span", {}, h("span", {}, label), h("strong", {}, value));
  preview.append(h("button", {className:"value-link", type:"button", onclick:() => revealReview("price-details")},
    data ? [summary.hypothetical && h("span", {}, "Hypothetical"), metric("If PSA " + comparison.grade, gradeCash(comparison.price)),
      metric("After " + gradeCash(comparison.fee) + " fee", gradeCash(comparison.net)),
      metric("vs. raw", gradeGain(comparison.gain))] :
      h("span", {}, personal || (hasQuotes ? "View prices by grade" : "Add prices")), collectionIcon("next")));
}

// A saved limit can come from another pass. The magnifier always opens
// the corresponding corner on this copy and describes this scan's pixels.
function openSavedTip(tip) {
  setLoupeSide(tip.side);
  if (stageMode !== "boundary") setStageMode("boundary");
  const cell = $("loupe-grid").querySelector(`[data-corner="${tip.code}"]`);
  if (cell && !cell.disabled) cell.click();
}

function originalButtons(card, evidence = null) {
  return ["front", "back"].filter(side => card[side + "_original"]).map(side => {
    const page = card.protection ? null : evidence ? evidence[side] : incomingPage(card, side);
    const extra = extraRows(page);
    const button = reviewButton("Original " + side, () => openOriginal(card, side, page));
    if (extra) button.append(h("small", {}, extra + " unverified " + (extra === 1 ? "row" : "rows")));
    return button;
  });
}

// Only confirmed rescans share axes. A possible duplicate can also have a
// same_as value and must keep its own measurements and original pages.
const primaryScanId = card => card.duplicate === "rescan" && card.same_as ? card.same_as : card.card_id;
function backingUnderReview(card) {
  return !!(card?.measurement_hold || card?.repeated_margin_review || card?.backing_clearance_review ||
    card?.submission_evidence_review || card?.feed_cut_before_edit);
}
function linkedBacking(card, first) {
  if (!card || !first || isRescan(first) || primaryScanId(card) !== first.card_id ||
      backingUnderReview(card) || backingUnderReview(first) || hasSharedScan(card) ||
      card.protection || awaitingMatch(card) || cardEdits.has(card.card_id) || card.capture_source === "photo" ||
      card.rescan_blocked || positionConflict(card) || !card.grade_review?.action ||
      card.backing_sites !== first.backing_sites || card.backing_review !== first.backing_review) return null;
  const evidence = backingCoverage(card);
  if (!evidence?.supported || evidence.inconsistent || evidence.conflicts?.length ||
      [evidence.front,evidence.back].some(page => page?.paired !== true || page.issue)) return null;
  return evidence;
}

// Extra rows belong to individual JPEGs. A combined result can ask for
// inspection even when the selected scan has no extra rows on either face.
function linkedReviewPages(card, evidence, includeCurrent = false) {
  if (!evidence?.review?.length) return [];
  const primary = primaryScanId(card), first = centerCards().get(primary);
  if (!linkedBacking(first, first) || !linkedBacking(card, first)) return [];
  const links = [];
  for (const scan of state.cards) {
    if (primaryScanId(scan) !== primary || !includeCurrent && scan.card_id === card.card_id) continue;
    const saved = linkedBacking(scan, first);
    if (!saved) continue;
    const ids = [...new Set([primary, card.card_id, scan.card_id])], selection = freezeCards(ids);
    if (!sameSelection(selection, ids)) continue;
    for (const face of ["front","back"]) {
      if (!scan[face + "_original"] || !evidence.review.some(site => site.startsWith(face + " "))) continue;
      const page = saved[face], extra = extraRows(page);
      if (!extra || !paperGuides(page, page.retained + extra)) continue;
      const button = reviewButton(scan.card_id + " · " + nice(face), () => {
        const current = centerCards();
        if (!sameSelection(selection, ids) || ids.some(id => !linkedBacking(current.get(id), first)))
          return toast(copyChanged);
        return openOriginal(scan, face, page);
      });
      button.append(h("small", {}, extra + (extra === 1 ? " unverified row" : " unverified rows")));
      links.push(button);
    }
  }
  return links;
}

function rimNotice(card, report, backingShown = false) {
  if (card.protection || card.grade_review?.action === "verify" || !hasRimChecks(card) && !hasRimChecks(report)) return null;
  const primary = primaryScanId(card), {saved, current, sides} = rimLocations(card, report);
  const locations = (sites, title) => sites.length > 0 && h("div", {}, h("b", {}, title),
    h("ul", {}, sites.map(site => h("li", {}, site))));
  // The first scan sets the orientation. It need not be the scan that
  // supplied the warning. The original viewer can switch between passes.
  const scans = state.cards.filter(scan => primaryScanId(scan) === primary && !scan.protection &&
    scan.grade_review?.action !== "verify");
  const originals = sides.flatMap(side => {
    const available = scan => scan[side + "_original"];
    const reference = saved.some(site => site.startsWith(side + " ")) ? primary : card.card_id;
    const scan = scans.find(s => s.card_id === reference && available(s)) || scans.find(available);
    // The adjacent backing panel already opens this pass's originals.
    if (backingShown && scan?.card_id === card.card_id) return [];
    return scan ? reviewButton("Original " + side + " · " + scan.card_id,
      () => openOriginal(scan, side, incomingPage(scan, side))) :
      h("span", {className:"muted"}, "Original " + side + " unavailable");
  });
  return h("div", {className:"rim-review", role:"note"},
    h("strong", {}, "Check in hand before grading"),
    locations(saved, "First scan orientation · " + primary),
    locations(current, "Current scan orientation · " + card.card_id),
    h("span", {}, "Match each original to the card by its artwork. Positions are approximate. Print or shadows can look like damage."),
    originals.length > 0 && h("div", {className:"original-actions"}, originals));
}

function siteNames(sites) {
  return ["front", "back"].map(side => {
    const names = sites.filter(site => site.startsWith(side + " ")).map(site => site.slice(side.length + 1));
    if (names.length === 4 && names.every(name => name.includes("-"))) return "All four " + side + " corners";
    return names.length ? nice(side) + " " + names.join(", ") : "";
  }).filter(Boolean).join(" · ");
}

function backingAdvice(card, evidence, linked) {
  const {front, back, supported, unsupported, review, conflicts, inconsistent, held} = evidence;
  if (card.backing_sites === "missing") return "Restore the missing or changed original transfer before measuring.";
  if (card.backing_sites === "scale") return "Check the resolution of both faces and the card size before measuring.";
  if (card.backing_sites === "alignment") return "Check the artwork on both sides of the linked scans.";
  if (card.backing_sites === "print") return "Printed details disagree. Check both faces and each card number before linking.";
  for (const [side, page] of [["front", front], ["back", back]]) {
    if (!page) continue;
    if (page.issue === "dpi") return "Check the " + side + " original. Its scanner resolution is inconsistent.";
    if (page.issue === "padding") return "Check the " + side + " original for padding or repeated rows.";
    if (page.issue === "outline") return "Check the " + side + " original. A single outline could not be measured.";
    if (page.issue === "orientation") return "The " + side + " page was turned. Check the original scanner orientation.";
    if (page.issue) return "Check the saved " + side + " measurement record. It could not be read.";
    if (page.paired !== true) return "Check the " + side + " page against its original Epson transfer.";
  }
  if (card.backing_sites === "unverified") return "Check both pages against the original Epson transfer.";
  if (inconsistent || !supported && card.backing_sites) return "Check the saved corner records and measure again.";
  if (!supported) return "Measure the saved scans to check corner support.";
  const compare = [];
  if (conflicts.length) compare.push("Compare conflicting measurements · " + siteNames(conflicts) + ".");
  if (review.length) {
    const where = linked && !extraRows(front) && !extraRows(back) ? " in the linked originals" : "";
    const sites = review.length === unsupported.length ? "" : " · " + siteNames(review);
    compare.push("Check the extra JPEG rows" + where + sites + ".");
  }
  if (compare.length) return compare.join(" ");
  if (supported.length < 8) return "Check the edges in both originals.";
  return held ? "This pair alone lacks complete backing. Compare the linked scans." : "";
}

function scanBacking(card, includeRescan = false) {
  const evidence = backingCoverage(card);
  if (!evidence) return null;
  const {supported, unsupported, held} = evidence;
  const primary = primaryScanId(card);
  const linked = primary !== card.card_id || state.cards.some(c => c.duplicate === "rescan" && c.same_as === primary);
  const counts = ["front", "back"].map(side => {
    const n = savedTips(card, side) ?? card[side === "front" ? "corners_seen" : "back_corners_seen"];
    return (typeof n === "number" || typeof n === "string") && /^[0-4]$/.test(String(n)) ? Number(n) : null;
  });
  const measured = counts.every(n => n !== null) ? (counts[0] + counts[1]) + "/8 measured" :
    counts.map((n, i) => n !== null ? n + "/4 " + (i ? "back" : "front") + " measured" : "").filter(Boolean).join("") ||
    "Measurement unknown";
  const originals = originalButtons(card, evidence);
  if (linked) originals.push(...linkedReviewPages(card, evidence));
  const advice = backingAdvice(card, evidence, linked);
  return h("div", {className:"paper-summary"},
    h("div", {className:"paper-counts"}, h("strong", {}, measured),
      h("strong", {title:"The same pass must show the corner, 0.5 mm of backing on both edges and a clear crop."},
        supported ? supported.length + "/8 supported" : "Support unknown")),
    h("div", {className:"muted"}, linked ? "Sites on primary " + primary + " · 0.5 mm backing required" :
      "Support requires 0.5 mm backing and a clear crop."),
    unsupported?.length > 0 && h("div", {}, "Unsupported · ", siteNames(unsupported)),
    advice && h("div", {className:"paper-advice"}, held && h("b", {}, "AI grading paused. "), advice),
    originals.length ? h("div", {className:"original-actions"}, originals) :
      h("div", {className:"muted"}, "No originals available for this scan."),
    includeRescan && card.grade_review?.action === "rescan" && gradeActionButton(card));
}

function renderCardReview(card) {
  const summary = gradeSummary(card), r = card.grade_review || {};
  const needsPair = r.action === "verify", paused = aiGradingPaused(card), shared = hasSharedScan(card);
  const {source, interval} = summary;
  const grade = needsPair ? null : summary.grade;
  const score = (label, value) => h("div", {className:"grade-reading"},
    h("span", {}, label), h("strong", {}, value));
  const title = needsPair ? "Check the scan pair" : card.protection && !grade ? "Protected card" :
    card.miscut && !grade ? "Cut review" : gradeNames[source];
  const confidence = paused ? "Review scans" : r.level && r.level !== "unrated" ? nice(r.level) + " confidence" : "Not rated";
  const hero = $("review-summary");
  const raw = summary.comparison ? gradeCash(summary.comparison.raw) : reviewPrice(rawQuote(card));
  const heading = h("div", {className:"review-headline"},
    grade ? score(title, grade) : h("h2", {}, title),
    grade && !paused && source === "owner" && card.ai_grade && score("AI estimate", card.ai_grade),
    grade && !paused && source !== "scan" && card.scan_grade && score("Scan limit", card.scan_grade),
    !card.miscut && !needsPair && raw !== "—" && h("button", {type:"button", className:"grade-reading raw-reading",
      onclick:() => revealReview("price-details")}, h("span", {}, "Raw value", collectionIcon("next")), h("strong", {}, raw)));
  const basis = h("div", {className:"score-source"},
    h("span", {}, card.protection ? "Automatic grading paused" : paused ? "AI grading paused" : grade ? confidence : "Grade evidence"),
    !card.protection && h("button", {type:"button", className:"review-text", ariaLabel:"Why? Explain the grade",
      onclick:() => revealReview("grade-details")}, "Why?"),
    !needsPair && (!paused || card.own_grade) && reviewButton(card.own_grade ? "Edit my grade" : "Set my grade",
      () => revealReview("owner-panel"), "review-text own-grade-link"));
  const tip = limitingTip(card);
  const reason = needsPair ? r.advice || "Check both scans before comparing grades and prices." :
    card.miscut ? "Standard grading and guide prices are paused for this copy." :
    paused ? summary.reason : r.limiter || card.condition_note || summary.reason;
  const next = gradeActionButton(card);
  const paper = backingCoverage(card);
  const immediate = h("div", {className:"review-actions"});
  if (needsPair) {
    if (next) immediate.append(next);
  } else if (card.miscut) {
    if (card.miscut === "review") immediate.append(reviewButton("Mark as miscut", () => save({miscut:"marked"})));
    immediate.append(reviewButton("Clear flag", () => save({miscut:""})));
  } else if (card.protection) {
    const item = identityQueue().items.find(item => item.card_id === card.card_id);
    if (item && !shared) immediate.append(reviewButton("Review identity",
      () => openIdentities(item.status === "later" ? "later" : "active", card.card_id), "small primary"));
    immediate.append(...originalButtons(card));
  } else if (next) {
    // Check the originals before deciding whether another pass is needed.
    if (!paper || r.action !== "rescan") immediate.append(next);
  } else if (!paused && !shared && !card.ai_grade && card.front_file && state.grader?.reachable !== false) {
    const button = reviewButton(aiGradingCard ? "Grading…" : "Get AI grade", aiGradeCurrentCard);
    button.disabled = aiGradingCard;
    immediate.append(button);
  }
  hero.replaceChildren(heading, basis, h("div", {className:"review-advice"},
    source === "ai" && interval && !needsPair && h("p", {className:"review-note"}, modelRangeText(interval)),
    tip && reason ? h("button", {type:"button", className:"limiting-link", onclick:() => openSavedTip(tip),
      title:"Enlarge the " + tip.side + " corner"}, h("span", {}, reason), collectionIcon("search")) :
      reason && h("p", {}, reason),
    card.protection && !needsPair && !card.miscut && h("p", {className:"review-note"}, captureAdvice(r.advice)),
    rimNotice(card, null, !!paper), immediate));
  renderReviewPrices(card, summary, needsPair);
  const area = (key, label, value) => {
    const {side, available, limit, limitSide} = inspectionTarget(card, key, loupeSide);
    const button = reviewButton("", () => inspectCondition(key, inspectionTarget(card, key, loupeSide).side), "condition-link");
    button.dataset.area = key;
    button.disabled = !available || key === "centering" && !!card.miscut;
    const wear = available && key === "corners" && !card.miscut && r.dpi > 0 && card.corner_wear;
    button.replaceChildren(h("span", {}, label,
      limit != null && h("small", {className:"sets-limit"}, (limitSide ? nice(limitSide) + " · limit " : "Limit ") + limit)),
      h("strong", {}, available ? value : "No " + side + " scan",
        wear && h("span", {className:"wear-reading"}, "Max wear " + wear + " mm")), collectionIcon("next"));
    return button;
  };
  const ratios = [card.centering_left_right, card.centering_top_bottom].filter(Boolean).join(" · ");
  const actions = h("div", {className: "review-actions"});
  const followUp = gradeActionButton(card, true);
  if (followUp) actions.append(followUp);
  $("condition-overview").replaceChildren(
    h("div", {className: "icard-head"}, h("h3", {}, "Condition"), reviewButton(confidence + " ›", () => revealReview("grade-details"), "small ghost confidence-note")),
    h("p", {className: "review-limit"}, reason || "Check the corners, edges and centering."),
    ...[rimNotice(card, null, !!paper)].filter(Boolean),
    !paused && r.conflict && source === "owner" ? h("p", {className: "attention"}, "The AI estimate exceeds the scan limit.") : "",
    h("div", {className: "condition-links"},
      area("centering", "Centering", card.miscut ? "Paused" : ratios || "Check borders"),
      area("corners", "Corners", cornerCoverage(card)),
      area("edges", "Edges", borderShare(card) ? borderShare(card) + " max border marks" : "Check edges"),
      area("surface", "Surface", "Check under light")),
    actions);
  $("compare-card").disabled = !state.cards.some(c => c.card_id !== card.card_id);
  if (card.protection) {
    $("condition-overview").replaceChildren(
      h("h3", {}, card.protection === "detected" ? "Possible sleeve or holder detected" : "Protected card"),
      h("p", {}, r.limiter), h("p", {className:"review-note"}, captureAdvice(r.advice)),
      h("div", {className:"review-actions"}, ...originalButtons(card),
        reviewButton("Review protection", () => {
          selectReviewPanel("details");
          $("change-protection").focus();
        })));
  }
  $("rescan-card").disabled = !card.batch || isRescan(card) || !!card.protection || !!card.grading_status || shared;
  $("copy-links").replaceChildren();
  renderCopyLinks(card, $("copy-links"));
}

function compareName(card) {
  return [nice(card.player), card.year, nice(card.brand), card.card_number && "#" + card.card_number,
    card.card_id].filter(Boolean).join(" · ");
}
function compareDisplay(preferred = $("compare-back").getAttribute("aria-pressed") === "true" ? "back" : "front") {
  const card = current(), target = centerCards().get($("compare-choice").value);
  if (!target || !card) {
    $("compare-side").hidden = true;
    $("compare-result").replaceChildren(h("p", {className: "muted"}, "No other cards match this search."));
    return;
  }
  const pair = [card, target];
  const fronts = pair.some(c => !!c.front_file), backs = pair.some(c => !!c.back_file);
  const face = !fronts || preferred === "back" && backs ? "back" : "front";
  $("compare-side").hidden = !fronts || !backs;
  for (const side of ["front", "back"]) $("compare-" + side).setAttribute("aria-pressed", String(side === face));
  const picture = c => {
    const label = compareName(c) + " · " + face;
    return h("div", {className: "comparison-art"},
      c[face + "_file"] ? h("button", {type: "button", ariaLabel: "Enlarge " + label,
        onclick: () => openLightbox(imageUrl(c, face), label)},
        h("img", {src: imageUrl(c, face, 490), alt: label})) : h("p", {}, "No " + face + " scan"),
      h("strong", {}, nice(c.player) || c.card_id),
      h("small", {className: "muted"}, [c.year, nice(c.brand), c.card_number && "#" + c.card_number].filter(Boolean).join(" ")));
  };
  const row = (title, get) => h("tr", {}, h("th", {scope: "row"}, title), ...pair.map(c => h("td", {}, get(c) || "—")));
  $("compare-result").replaceChildren(h("div", {className: "comparison-pair"}, ...pair.map(picture)),
    h("table", {ariaLabel: "Card measurements and prices"},
      h("thead", {}, h("tr", {}, h("th", {scope: "col"}, "Card"), ...pair.map(c => h("th", {scope: "col"}, c.card_id)))),
      h("tbody", {}, row("Your grade", c => c.own_grade), row("AI estimate", c => aiGradingPaused(c) ? "Paused" : c.ai_grade),
        row("Scan limit", c => aiGradingPaused(c) ? "" : c.scan_grade), row("Left / right", c => c.centering_left_right),
        row("Top / bottom", c => c.centering_top_bottom), row("Max wear", c => c.corner_wear && c.corner_wear + " mm"),
        row("Raw", c => reviewPrice(rawQuote(c))), ...[8,9,10].map(g => row("PSA " + g, c => reviewPrice(priceAt(c,g)))))));
}
function compareChoices() {
  const card = current(), query = $("compare-search").value.trim().toLowerCase().split(/\s+/);
  const candidates = state.cards.filter(c => c.card_id !== card.card_id &&
    query.every(term => term.startsWith("#") ? String(c.card_number).replace(/^#/, "").toLowerCase() === term.slice(1)
      : compareName(c).toLowerCase().includes(term)));
  const rank = c => card.same_as === c.card_id || c.same_as === card.card_id ? 0
    : card.card_code && c.card_code === card.card_code ? 1 : c.batch === card.batch ? 2 : 3;
  candidates.sort((a,b) => rank(a) - rank(b));
  $("compare-choice").replaceChildren(...candidates.map(c => h("option", {value: c.card_id}, compareName(c))));
  $("compare-choice").disabled = !candidates.length;
  compareDisplay();
}
$("compare-card").onclick = () => {
  $("compare-search").value = "";
  $("compare-back").setAttribute("aria-pressed", String(loupeSide === "back"));
  compareChoices();
  $("compare-dialog").showModal();
};
$("compare-search").oninput = compareChoices;
$("compare-choice").onchange = () => compareDisplay();
$("compare-front").onclick = () => compareDisplay("front");
$("compare-back").onclick = () => compareDisplay("back");
$("compare-close").onclick = () => $("compare-dialog").close();

let setupCard = null, setupLibrary = "";
$("rescan-card").onclick = () => showRescanSetup(current());
function showRescanSetup(card) {
  if (positionConflict(card)) return showPositions(card);
  if (!card || isRescan(card)) return;
  setupCard = card;
  setupLibrary = state.home?.source?.key;
  const blocked = targetProblem(rescanTarget(card)) || sharedScanNotice(card);
  const filesOnly = requiresNonFeeder(card);
  $("rescan-copy").textContent = "Find " + cardTitle(card) + " · " + locateCard(card) + ".";
  $("rescan-feeder").hidden = !state.scanner || filesOnly;
  $("rescan-guide").hidden = !!blocked;
  const draft = submitting || feedPosting || !!preparedRescan?.job || photos.length > 0;
  $("rescan-draft").hidden = !draft;
  const protectedSource = protectedDraft();
  const note = [card.feeder_hold, blocked || (filesOnly && fileAdvice),
    protectedSource && "Import protected images separately. Your selection is still in Add cards."].filter(Boolean).join(" ");
  $("rescan-blocked").hidden = !note;
  $("rescan-blocked").textContent = note;
  for (const kind of sources) $("rescan-" + kind).disabled = draft || !!blocked || protectedImport(kind) ||
    (kind === "feeder" && (!!protectedSource || filesOnly || !!feedRecovery));
  $("rescan-dialog").showModal();
}
function prepareRescan(source, sessionCard, step) {
  const card = sessionCard || setupCard || current();
  if (positionConflict(card)) return showPositions(card);
  if (!card || !sources.includes(source) || submitting || feedPosting || feedReview || preparedRescan?.job) return;
  const target = {...rescanTarget(card, step), source};
  if (!sessionCard && setupCard) target.library = setupLibrary;
  const reason = targetProblem(target) ||
    sharedScanNotice(card) ||
    ((card.protection || card.grading_status) && fileAdvice) ||
    (source === "feeder" && (!state.scanner || requiresNonFeeder(card) || protectedDraft() || feedRecovery) && fileAdvice) ||
    (protectedImport(source) && "Import protected cards separately from second looks.") ||
    (photos.length && "Finish or clear your photo selection first.");
  if (reason) {
    if ($("rescan-dialog").open) {
      $("rescan-blocked").textContent = reason;
      $("rescan-blocked").hidden = false;
    } else if (centerDialog.open) centerMessage(reason);
    else toast(reason);
    return;
  }
  clearPreparedRescan();
  setupCard = null;
  centerState.returnTo = null;
  if ($("rescan-dialog").open) $("rescan-dialog").close();
  if ($("scan-center").open) $("scan-center").close();
  if (cleanupDialog.open) cleanupDialog.close();
  if (gradingDialog.open) gradingDialog.close();
  if (inboxDialog.open) inboxDialog.close();
  if (storageDialog.open) storageDialog.close();
  if (selected) closeDetail();
  showTab("scan");
  chooseSource(source);
  $("batch").value = card.batch;
  validateBox();
  preparedRescan = {...target, single: $("single").checked, resolution: $("resolution").value};
  $("prepared-card").hidden = false;
  $("prepared-label").textContent = "Rescanning " + centerCardLabel(card) + ". Both sides of one card only.";
  if (source === "photos") {
    clearPhotoCheck();
    $("photo-second").checked = true;
    $("photo-rescan").hidden = false;
    $("photo-rescan-note").textContent = "Pair a new front and back photo of " + (nice(card.player) || card.card_id) +
      ". The library checks the match after identification.";
  } else {
    $("second").checked = true;
    $("single").checked = false;
  }
  if (source === "feeder") {
    $("scanoptions").open = true;
    $("resolution").value = "600";
  }
  updateScanMode();
  const setup = !scannersLoaded || !detectedScanners.length ? "refreshscanners" : pilotMode ? "pilot-device" : "device";
  $({folder:"folder", feeder:scannerReady() ? "scan" : setup, photos:"choose-photos"}[source]).focus();
}
$("rescan-photos").onclick = () => prepareRescan("photos");
$("rescan-feeder").onclick = () => prepareRescan("feeder");
$("rescan-folder").onclick = () => prepareRescan("folder");
$("rescan-close").onclick = () => $("rescan-dialog").close();
$("rescan-dialog").onclose = () => { setupCard = null; };

// Only the open face owns the active report. Changes of card, side or image
// invalidate late responses, including a crop that is still decoding.
let activeEvidence = null;
const findingNames = {all: "All", corners: "Corners", edges: "Edges", surface: "Surface"};
const reviewLabels = {confirmed: "Confirmed", clear: "No damage", print: "Printed detail", scan: "Scan artifact",
  wear: "Wear", scratch: "Scratch", crease: "Crease"};
function resetEvidence() {
  if ($("finding-detail").open) $("finding-detail").close();
  activeEvidence?.observer?.disconnect();
  activeEvidence?.layer?.remove();
  activeEvidence = null;
  $("findings-panel").hidden = true;
  $("findings-panel").replaceChildren();
}
function findingUrl(session) {
  return "/api/card/" + encodeURIComponent(session.card.card_id) + "/evidence";
}
async function loadFindings(card, side, figure, category = "all") {
  resetEvidence();
  const session = {card, side, figure, category, saving: false};
  activeEvidence = session;
  const panel = $("findings-panel");
  panel.hidden = false;
  panel.replaceChildren(h("p", {role: "status"}, "Checking the " + side + " scan…"));
  try {
    const report = await api(findingUrl(session) + "?side=" + side);
    if (session !== activeEvidence) return;
    if (report.side !== side) throw new Error("Scan side changed");
    // Use the exact file that was inspected, including for the magnifier.
    const image = new Image();
    const src = imageUrl(card, side) + "&sha256=" + report.image_sha256;
    image.src = src;
    await image.decode();
    if (session !== activeEvidence) return;
    if (image.naturalWidth !== report.width || image.naturalHeight !== report.height)
      throw new Error("Scan dimensions changed");
    session.report = report;
    session.image = image;
    image.alt = nice(card.player) + " · " + side + " scan";
    const wrap = figure.querySelector(".scan-wrap");
    wrap.replaceChildren(image);
    wrap.onclick = () => openLightbox(src, image.alt);
    if (typeof ResizeObserver !== "undefined") {
      session.observer = new ResizeObserver(() => positionMarkers(session));
      session.observer.observe(figure);
    }
    drawFindings(session);
  } catch (error) {
    if (activeEvidence !== session) return;
    panel.replaceChildren(h("p", {role: "alert"}, "Couldn’t load this scan’s findings. ",
      reviewButton("Retry", () => loadFindings(card, side, figure, session.category))));
  }
}

// The on-demand inspection is for one image. A saved grade can use an older
// measurement or several scans, even when the resulting limits are the same.
function findingComparison(card, report) {
  const savedLimit = Number(card.scan_grade) || null;
  const savedCorners = card.grade_review?.[report.side + "_corners"];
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

function drawFindings(session) {
  if (session !== activeEvidence) return;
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
        $("findings-panel").querySelector('[data-kind="' + key + '"]').focus({preventScroll: true});
      });
      button.dataset.kind = key;
      button.setAttribute("aria-pressed", String(key === category));
      return button;
    }));
  const other = side === "front" ? "back" : "front";
  const opposite = report.other_limited && card[other + "_file"]
    ? reviewButton("View limiting " + other + " scan", () => setLoupeSide(other)) : null;
  const centering = report.centering_limited && side === "front"
    ? reviewButton("See limiting centering", () => inspectArea("centering")) : null;
  const note = findingComparison(card, report);
  const menu = h("div", {className: "finding-list"});
  session.layer?.remove();
  session.layer = h("div", {id:"scan-marks", className:"marker-layer", hidden:!!session.hideMarks});
  figure.append(session.layer);
  if (list.length) {
    const toggle = reviewButton(session.hideMarks ? "Show marks" : "Hide marks", () => {
      session.hideMarks = !session.hideMarks;
      session.layer.hidden = session.hideMarks;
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
    row.classList.toggle("limiting", !assessment && finding.limited);
    const dismissed = ["clear", "scan", "print"].includes(assessment);
    for (const [node, other] of [[marker,row], [row,marker]]) {
      node.classList.toggle("dismissed", dismissed);
      node.onfocus = node.onpointerenter = () => other.classList.add("linked");
      node.onblur = node.onpointerleave = () => other.classList.remove("linked");
    }
    menu.append(row);
    session.layer.append(marker);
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
    ...(list.length ? [menu] : []), ...[opposite, centering].filter(Boolean));
  positionMarkers(session);
}

// Keep touch targets separate, with a leader back to the measured pixel.
function positionMarkers(session) {
  if (activeEvidence !== session || !session.layer) return;
  const {report, layer, markers, visible} = session;
  const w = layer.clientWidth, hgt = layer.clientHeight;
  if (!(w && hgt)) return;
  layer.querySelector("svg")?.remove();
  const svg = svgEl("svg", {viewBox: "0 0 " + w + " " + hgt, "aria-hidden": "true"});
  const point = ([x,y]) => [x * w / report.width, y * hgt / report.height];
  const placed = [];
  function position(x, y) {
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
    const [x,y] = point(finding.point), [u,v] = position(x,y);
    placed.push([u,v]);
    marker.style.left = u + "px";
    marker.style.top = v + "px";
    if (finding.path.length) svg.append(svgEl("polyline", {points: finding.path.map(point).join(" ")}));
    svg.append(svgEl("line", {x1:x, y1:y, x2:u, y2:v}), svgEl("circle", {cx:x, cy:y, r:4}));
  });
  layer.prepend(svg);
}

function openFinding(session, index) {
  if (session !== activeEvidence || session.saving) return;
  session.index = index;
  session.magnified = false;
  session.guide = true;
  const dialog = $("finding-detail");
  if (!dialog.open) {
    session.fromRow = document.activeElement.classList.contains("finding-row");
    $("finding-close").disabled = false;
    dialog.showModal();
  }
  dialog.scrollTop = 0;
  const finding = session.visible[index];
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
  const finding = visible[index], [x,y] = finding.point;
  const canvas = $("finding-crop"), ctx = canvas.getContext("2d");
  const w = canvas.width = Math.max(200, Math.round(canvas.clientWidth * 2));
  const hgt = canvas.height = Math.max(160, Math.round(canvas.clientHeight * 2));
  canvas.setAttribute("aria-label", "Magnified " + session.side + " · " + finding.title);
  const xs = [x, ...finding.path.map(p => p[0])], ys = [y, ...finding.path.map(p => p[1])];
  const span = Math.max(35, (Math.min(report.width, report.height) * .16), (Math.max(...xs) - Math.min(...xs)) * 1.24,
    (Math.max(...ys) - Math.min(...ys)) * w / hgt * 1.24) / (magnified ? 2.5 : 1);
  const scale = w / span;
  const sx = Math.max(-span * .08, Math.min(x - span / 2, report.width - .92 * span));
  const sy = Math.max(-hgt * .08 / scale, Math.min(y - hgt / (2 * scale), report.height - .92 * hgt / scale));
  const screen = p => [(p[0]-sx)*scale, (p[1]-sy)*scale];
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

async function saveFinding(session, decision) {
  if (session !== activeEvidence || session.saving) return;
  const {report, index, visible} = session;
  const finding = visible[index];
  const field = $("finding-decision"), note = $("finding-save");
  session.saving = true;
  field.disabled = $("finding-close").disabled = $("finding-prev").disabled = $("finding-next").disabled = true;
  note.textContent = "Saving…";
  try {
    const saved = await api(findingUrl(session), {
      side: session.side, image_sha256: report.image_sha256, revision: report.revision, finding_id: finding.id, decision
    });
    if (session !== activeEvidence) return;
    Object.assign(report, saved);
    drawFindings(session);
    note.textContent = decision ? "Saved for this scan" : "Review cleared";
  } catch (error) {
    if (session !== activeEvidence) return;
    field.value = report.decisions[finding.id] || "";
    note.replaceChildren(h("span", {role: "alert"}, error.message + " "),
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
  const items = session.fromRow ? $("findings-panel").querySelectorAll(".finding-row") : session.markers;
  items[session.index]?.focus({preventScroll: !session.fromRow});
};
$("finding-prev").onclick = () => openFinding(activeEvidence, activeEvidence.index - 1);
$("finding-next").onclick = () => openFinding(activeEvidence, activeEvidence.index + 1);
$("finding-zoom").onclick = () => { activeEvidence.magnified = !activeEvidence.magnified; drawCrop(); };
$("finding-guide").onclick = () => { activeEvidence.guide = !activeEvidence.guide; drawCrop(); };
$("finding-decision").onchange = event => saveFinding(activeEvidence, event.target.value);
window.addEventListener("resize", drawCrop);
