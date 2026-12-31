type GradeSource = "owner" | "ai" | "scan" | "none";
interface ReviewQuote {
  grade: number | null; price: number | null; raw: number | null; fee: number; net: number | null;
  gain: number | null; break_even: number | null; above_limit?: boolean;
}
interface ReviewSummary {
  source: GradeSource; grade: string | number | null; comparison?: ReviewQuote | null;
  recommendation: string; reason: string; hypothetical?: boolean;
  interval?: {low: number; high: number; share: number} | null;
}
interface GradeFactor {
  area: ConditionArea; side: ScanFace | ""; corner?: ScanCorner; binding: boolean; limit: number | null;
  name: string; detail: string;
}
type ScanBacking = NonNullable<ReturnType<typeof backingCoverage>>;
type LinkedEvidence = ScanBacking & {review: string[]; supported: string[]};
type ImagePoint = [number, number];
interface ScanFinding {
  id: string; category: string; title: string; detail: string; impact: string;
  limited: boolean; confidence?: string; point: ImagePoint; path: ImagePoint[];
}
interface FindingsReport extends RimChecks {
  findings: ScanFinding[]; decisions: Record<string, string>; revision: string; side: ScanFace;
  image_sha256: string; height: number; width: number; corners_seen: number; edges_seen: number;
  ceiling: number | null; other_limited?: boolean; centering_limited?: boolean;
}
interface FindingSession {
  card: CardView; side: ScanFace; figure: HTMLElement; category: string; saving: boolean;
  report?: FindingsReport; image?: HTMLImageElement; layer?: HTMLElement; observer?: ResizeObserver;
  visible: (ScanFinding & {number: number})[]; markers: HTMLButtonElement[]; index: number;
  guide?: boolean; magnified?: boolean; fromRow?: boolean; hideMarks?: boolean;
}

// The saved judgment and the inspection of this particular scan are separate.
// Looking at findings never changes a grade or a price.
function resetCardReview() {
  resetEvidence();
  if (!selected) stageMode = "card";
  for (const id of ["grade-details", "owner-panel", "centering-details"] as const) $(id).open = false;
  for (const id of ["compare-dialog", "rescan-dialog"] as const) if ($(id).open) $(id).close();
}

function borderShare(card: CardView) {
  const share = amount(card.border_marks);
  return share == null || !Number.isFinite(share) ? "" : Math.round(100 * share) + "%";
}

function gradeSummary(card: CardView): ReviewSummary {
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
  const fallback: ReviewSummary = {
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
  if (saved && quote?.grade != null) {
    const grade = Number(card.own_grade || card.ai_grade);
    const current = quoteComparison(card, grade);
    if (saved.source !== fallback.source || saved.grade !== grade || quote.grade !== grade ||
        quote.raw !== quoteCents(rawQuote(card)) || quote.price !== quoteCents(priceAt(card, grade)) ||
        quote.fee !== quoteCents(state.settings?.fee) ||
        (["gain", "net"] as const).some(key => quote[key] != null && quote[key] !== current?.[key]) ||
        (quote.break_even != null && (quote.raw == null || quote.break_even !== quote.raw + quote.fee)))
      return {...fallback, comparison:gain(card) !== null ? current : null};
  }
  if ((saved?.comparison?.gain != null || saved?.recommendation === "Consider grading") && !quotedGrade(card)) {
    const reason = "This scenario is excluded from submission totals. Check the grade, scan evidence and exact quote.";
    if (saved.comparison && ["owner","ai"].includes(saved.source) && saved.grade === saved.comparison.grade)
      return {...saved, hypothetical:true, recommendation:"Hypothetical comparison", reason};
    return {...fallback, recommendation:"Grade needed", reason};
  }
  if (saved && (["Consider grading","Below your target"].includes(saved.recommendation) ||
      /^Across the AI estimates/.test(saved.reason))) {
    if (productConflict(card)) return {...fallback, comparison:quote, reason:"Check the sport and series before choosing the set."};
    const model = card.own_grade ? null : modelQuote(card);
    const net = card.own_grade ? gain(card) : model?.current && model.net != null ? model.net / 100 : null;
    if (model && !model.complete) return {...fallback, comparison:quote,
      recommendation:model.above ? "Check the grade" : "Check graded prices",
      reason:model.above ? "The model includes grades above the scan limit." :
        "Some grades in the estimate have no confirmed price."};
    if (net == null) return {...fallback, comparison:quote};
    const advice = net <= 0 ? "Keep raw" : meetsTarget(net) ? "Consider grading" : "Below your target";
    if (saved.recommendation !== advice) return {...fallback, comparison:quote};
  }
  return saved || fallback;
}
function scanLimitReason(card: CardView) {
  return aiGradingPaused(card) ? gradeSummary(card).reason : card.grade_review?.limiter || card.condition_note;
}
function comparableLeaders(copies: CopyGroup) {
  const cards = centerCards();
  return copies.leaders.every(id => cards.has(id) && !aiGradingPaused(cards.get(id)!)) ? copies.leaders : [];
}
const gradeNames = {owner: "Your grade", ai: "AI estimate", scan: "Scan limit", none: "No grade yet"};
const reviewPrice = (price?: number | string | null) => price != null && (amount(price) ?? 0) > 0 ? money(price) : "—";
function modelRangeText(interval: ReviewSummary["interval"]) {
  if (!interval) return "";
  const grades = interval.low === interval.high ? "Grade " + interval.low : "Grades " + interval.low + "–" + interval.high;
  return grades + " · " + modelPercent(interval.share) + " of model probability";
}
const reviewButton = (title: string, action: ButtonAction, className = "small") =>
  h("button", {type: "button", className, onclick: action}, title);

function revealReview(id: string) {
  const panel = id === "price-details" ? "prices" : id === "owner-panel" ? "review" : "inspect";
  selectReviewPanel(panel);
  const block = $(id);
  if (block.tagName === "DETAILS" && "open" in block) block.open = true;
  block.scrollIntoView({block: "start"});
  const focus = block.querySelector<HTMLElement>("summary, button:not(:disabled)");
  if (focus) focus.focus({preventScroll:true});
  else $("panel-" + panel).focus({preventScroll:true});
}
function inspectArea(mode: string, category = "all", preferredSide: ScanFace | "" = "") {
  const card = current();
  if (!card || (preferredSide && !card[preferredSide === "front" ? "front_file" : "back_file"])) return;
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

function inspectCondition(area: ConditionArea, side: ScanFace) {
  if (area === "centering") inspectArea("centering", "all", "front");
  else inspectArea("findings", area === "findings" ? "all" : area, side);
}

// Keep the compact condition panel and the full explanation on the same next step.
function gradeActionButton(card: CardView, expanded = false) {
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

function gradeFactor(card: CardView, factor: GradeFactor) {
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
    row.setAttribute("type", "button");
    row.onclick = () => inspectCondition(area, scanTarget(card, area, side || loupeSide).side);
    row.append(h("span", {className: "grade-arrow", ariaHidden: "true"}, "›"));
  }
  return row;
}

// Quotes are in cents. The scan limit alone can never select a sale price.
function gradingComparison(c: ReviewQuote) {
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
function renderReviewPrices(card: CardView, summary: ReviewSummary, held: boolean) {
  const preview = $("value-preview"), prices = $("price-summary");
  preview.replaceChildren();
  if (held) {
    prices.replaceChildren(h("p", {}, "Check that both scans belong to this card before comparing grades and prices."));
    return;
  }
  const comparison = !card.miscut && summary.comparison;
  const personal = (amount(card.value) ?? 0) > 0 ? "Your value " + money(card.value) : "";
  const quotes: [string, number | null][] = [["Raw", rawQuote(card)], ...[8,9,10].map<[string, number | null]>(g => ["PSA " + g, priceAt(card, g)])];
  const hasQuotes = quotes.some(([, value]) => (amount(value) ?? 0) > 0);
  const large = quotes.some(([, value]) => reviewPrice(value).length > 7);
  const footer = comparison ? "Before shipping and selling fees" :
    card.miscut ? (hasQuotes ? "Your prices" : "Check sales of similar miscuts") :
    quotes.some(([, value]) => !((amount(value) ?? 0) > 0)) ? "— Price unavailable" : "Guide prices";
  prices.replaceChildren(h("h3", {}, summary.recommendation || "Grading costs"),
    h("p", {className:"review-note"}, summary.reason || ""),
    comparison ? gradingComparison(comparison) :
      h("dl", {hidden: !!card.miscut && !hasQuotes, className:"review-quotes" + (large ? " large" : "")},
        ...quotes.map(([label, value]) => h("div", {}, h("dt", {}, label), h("dd", {}, reviewPrice(value))))),
    h("p", {className:"review-note"}, [personal, footer].filter(Boolean).join(" · ")));
  if (card.miscut) return;
  const data = comparison && comparison.grade != null && comparison.price != null;
  const metric = (label: string, value: PageChild) => h("span", {}, h("span", {}, label), h("strong", {}, value));
  preview.append(h("button", {className:"value-link", type:"button", onclick:() => revealReview("price-details")},
    data ? [summary.hypothetical && h("span", {}, "Hypothetical"), metric("If PSA " + comparison.grade, gradeCash(comparison.price)),
      metric("After " + gradeCash(comparison.fee) + " fee", gradeCash(comparison.net)),
      metric("vs. raw", gradeGain(comparison.gain))] :
      h("span", {}, personal || (hasQuotes ? "View prices by grade" : "Add prices")), collectionIcon("next")));
}

// A saved limit can come from another pass. The magnifier always opens
// the corresponding corner on this copy and describes this scan's pixels.
function openSavedTip(tip: NonNullable<ReturnType<typeof limitingTip>>) {
  setLoupeSide(tip.side);
  if (stageMode !== "boundary") setStageMode("boundary");
  const cell = $("loupe-grid").querySelector<HTMLButtonElement>(`[data-corner="${tip.code}"]`);
  if (cell && !cell.disabled) cell.click();
}

function originalButtons(card: CardView, evidence: ScanBacking | null = null) {
  return SCAN_FACES.filter(side => card[side === "front" ? "front_original" : "back_original"]).map(side => {
    const page = card.protection ? null : evidence ? evidence[side] : incomingPage(card, side);
    const extra = extraRows(page);
    const button = reviewButton("Original " + side, () => openOriginal(card, side, page));
    if (extra) button.append(h("small", {}, extra + " unverified " + (extra === 1 ? "row" : "rows")));
    return button;
  });
}

// Only confirmed rescans share axes. A possible duplicate can also have a
// same_as value and must keep its own measurements and original pages.
type RimCard = RimChecks & Partial<Pick<CardView, "card_id" | "duplicate" | "same_as" | "protection" | "grade_review">>;
const primaryScanId = (card: RimCard) => card.duplicate === "rescan" && card.same_as ? card.same_as : card.card_id || "";
function backingUnderReview(card?: CardView) {
  return !!(card?.measurement_hold || card?.repeated_margin_review || card?.backing_clearance_review ||
    card?.submission_evidence_review || card?.feed_cut_before_edit);
}
function hasAlignedBacking(evidence: ScanBacking | null): evidence is LinkedEvidence {
  return !!evidence?.supported && !!evidence.review && !evidence.inconsistent && !evidence.conflicts?.length &&
    [evidence.front, evidence.back].every(page => page?.paired === true && !page.issue);
}
function linkedBacking(card?: CardView, first?: CardView): LinkedEvidence | null {
  if (!card || !first || isRescan(first) || primaryScanId(card) !== first.card_id ||
      backingUnderReview(card) || backingUnderReview(first) || hasSharedScan(card) ||
      card.protection || awaitingMatch(card) || cardEdits.has(card.card_id) || card.capture_source === "photo" ||
      card.rescan_blocked || positionConflict(card) || !card.grade_review?.action ||
      card.backing_sites !== first.backing_sites || card.backing_review !== first.backing_review) return null;
  const evidence = backingCoverage(card);
  return hasAlignedBacking(evidence) ? evidence : null;
}

// Extra rows belong to individual JPEGs. A combined result can ask for
// inspection even when the selected scan has no extra rows on either face.
function linkedReviewPages(card: CardView, evidence: ScanBacking, includeCurrent = false) {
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
    for (const face of SCAN_FACES) {
      if (!scan[face === "front" ? "front_original" : "back_original"] || !evidence.review.some(site => site.startsWith(face + " "))) continue;
      const page = saved[face], extra = extraRows(page);
      if (!extra || !page?.retained || !paperGuides(page, page.retained + extra)) continue;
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

function rimNotice(card: RimCard, report?: RimChecks | null, backingShown = false) {
  if (card.protection || card.grade_review?.action === "verify" || !hasRimChecks(card) && !hasRimChecks(report ?? undefined)) return null;
  const primary = primaryScanId(card), {saved, current, sides} = rimLocations(card, report ?? undefined);
  const locations = (sites: string[], title: string) => sites.length > 0 && h("div", {}, h("b", {}, title),
    h("ul", {}, sites.map(site => h("li", {}, site))));
  // The first scan sets the orientation. It need not be the scan that
  // supplied the warning. The original viewer can switch between passes.
  const scans = state.cards.filter(scan => primaryScanId(scan) === primary && !scan.protection &&
    scan.grade_review?.action !== "verify");
  const originals = sides.flatMap(side => {
    const available = (scan: CardView) => scan[side === "front" ? "front_original" : "back_original"];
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

function siteNames(sites: string[]) {
  return ["front", "back"].map(side => {
    const names = sites.filter(site => site.startsWith(side + " ")).map(site => site.slice(side.length + 1));
    if (names.length === 4 && names.every(name => name.includes("-"))) return "All four " + side + " corners";
    return names.length ? nice(side) + " " + names.join(", ") : "";
  }).filter(Boolean).join(" · ");
}

function backingAdvice(card: CardView, evidence: ScanBacking, linked: boolean) {
  const {front, back, supported, unsupported, review, conflicts, inconsistent, held} = evidence;
  if (card.backing_sites === "missing") return "Restore the missing or changed original transfer before measuring.";
  if (card.backing_sites === "scale") return "Check the resolution of both faces and the card size before measuring.";
  if (card.backing_sites === "alignment") return "Check the artwork on both sides of the linked scans.";
  if (card.backing_sites === "print") return "Printed details disagree. Check both faces and each card number before linking.";
  for (const [side, page] of [["front", front], ["back", back]] as const) {
    if (!page) continue;
    if (page.issue === "dpi") return "Check the " + side + " original. Its scanner resolution is inconsistent.";
    if (page.issue === "padding") return "Check the " + side + " original for padding or repeated rows.";
    if (page.issue === "outline") return "Check the " + side + " original. A single outline could not be measured.";
    if (page.issue === "orientation") return "The " + side + " page was turned. Check the original scanner orientation.";
    if (page.issue) return "Check the saved " + side + " measurement record. It could not be read.";
    if (page.paired !== true) return "Check the " + side + " page against its original Epson transfer.";
  }
  if (card.backing_sites === "unverified") return "Check both pages against the original Epson transfer.";
  if (inconsistent || !review || !conflicts || !supported && card.backing_sites) return "Check the saved corner records and measure again.";
  if (!supported || !unsupported) return "Measure the saved scans to check corner support.";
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

function scanBacking(card: CardView, includeRescan = false) {
  const evidence = backingCoverage(card);
  if (!evidence) return null;
  const {supported, unsupported, held} = evidence;
  const primary = primaryScanId(card);
  const linked = primary !== card.card_id || state.cards.some(c => c.duplicate === "rescan" && c.same_as === primary);
  const counts = SCAN_FACES.map(side => {
    const n = savedTips(card, side) ?? card[side === "front" ? "corners_seen" : "back_corners_seen"];
    return (typeof n === "number" || typeof n === "string") && /^[0-4]$/.test(String(n)) ? Number(n) : null;
  });
  const measured = counts.every(n => n !== null) ? (counts[0]! + counts[1]!) + "/8 measured" :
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
    unsupported && unsupported.length > 0 && h("div", {}, "Unsupported · ", siteNames(unsupported)),
    advice && h("div", {className:"paper-advice"}, held && h("b", {}, "AI grading paused. "), advice),
    originals.length ? h("div", {className:"original-actions"}, originals) :
      h("div", {className:"muted"}, "No originals available for this scan."),
    includeRescan && card.grade_review?.action === "rescan" && gradeActionButton(card));
}

function renderCardReview(card: CardView) {
  const summary = gradeSummary(card), r: Partial<NonNullable<CardView["grade_review"]>> = card.grade_review || {};
  const needsPair = r.action === "verify", paused = aiGradingPaused(card), shared = hasSharedScan(card);
  const {source, interval} = summary;
  const grade = needsPair ? null : summary.grade;
  const score = (label: string, value: PageChild) => h("div", {className:"grade-reading"},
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
    card.protection && !needsPair && !card.miscut && h("p", {className:"review-note"}, captureAdvice(r.advice || "")),
    rimNotice(card, null, !!paper), immediate));
  renderReviewPrices(card, summary, needsPair);
  const area = (key: ConditionArea, label: string, value: string) => {
    const {side, available, limit, limitSide} = inspectionTarget(card, key, loupeSide);
    const button = reviewButton("", () => inspectCondition(key, inspectionTarget(card, key, loupeSide).side), "condition-link");
    button.dataset.area = key;
    button.disabled = !available || key === "centering" && !!card.miscut;
    const wear = available && key === "corners" && !card.miscut && (r.dpi ?? 0) > 0 && card.corner_wear;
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
    ...[rimNotice(card, null, !!paper)].filter(node => node !== null),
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
      h("p", {}, r.limiter), h("p", {className:"review-note"}, captureAdvice(r.advice || "")),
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

function compareName(card: CardView) {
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
  for (const side of SCAN_FACES) $("compare-" + side).setAttribute("aria-pressed", String(side === face));
  const picture = (c: CardView) => {
    const label = compareName(c) + " · " + face;
    return h("div", {className: "comparison-art"},
      c[face === "front" ? "front_file" : "back_file"] ? h("button", {type: "button", ariaLabel: "Enlarge " + label,
        onclick: () => openLightbox(imageUrl(c, face), label)},
        h("img", {src: imageUrl(c, face, 490), alt: label})) : h("p", {}, "No " + face + " scan"),
      h("strong", {}, nice(c.player) || c.card_id),
      h("small", {className: "muted"}, [c.year, nice(c.brand), c.card_number && "#" + c.card_number].filter(Boolean).join(" ")));
  };
  const row = (title: string, get: (card: CardView) => PageChild) => h("tr", {}, h("th", {scope: "row"}, title), ...pair.map(c => h("td", {}, get(c) || "—")));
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
  if (!card) return;
  const candidates = state.cards.filter(c => c.card_id !== card.card_id &&
    query.every(term => term.startsWith("#") ? String(c.card_number).replace(/^#/, "").toLowerCase() === term.slice(1)
      : compareName(c).toLowerCase().includes(term)));
  const rank = (c: CardView) => card.same_as === c.card_id || c.same_as === card.card_id ? 0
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

let setupCard: CardView | null = null, setupLibrary = "";
$("rescan-card").onclick = () => showRescanSetup(current());
function showRescanSetup(card?: CardView) {
  if (card && positionConflict(card)) return showPositions(card);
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
  for (const kind of sources) $(`rescan-${kind}`).disabled = draft || !!blocked || protectedImport(kind) ||
    (kind === "feeder" && (!!protectedSource || filesOnly || !!feedRecovery));
  $("rescan-dialog").showModal();
}
function prepareRescan(source: AddSource, sessionCard?: CardView, step?: string) {
  const card = sessionCard || setupCard || current();
  if (card && positionConflict(card)) return showPositions(card);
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
let activeEvidence: FindingSession | null = null;
function resetEvidence() {
  if ($("finding-detail").open) $("finding-detail").close();
  activeEvidence?.observer?.disconnect();
  activeEvidence?.layer?.remove();
  activeEvidence = null;
  $("findings-panel").hidden = true;
  $("findings-panel").replaceChildren();
}
function findingUrl(session: FindingSession) {
  return "/api/card/" + encodeURIComponent(session.card.card_id) + "/evidence";
}
async function loadFindings(card: CardView, side: ScanFace, figure: HTMLElement, category = "all") {
  resetEvidence();
  const session: FindingSession = {card, side, figure, category, saving: false, visible: [], markers: [], index: 0};
  activeEvidence = session;
  const panel = $("findings-panel");
  panel.hidden = false;
  panel.replaceChildren(h("p", {role: "status"}, "Checking the " + side + " scan…"));
  try {
    if (!loadedFeatures.has("inspection")) await ensureFeature("inspection");
    if (activeEvidence !== session) return;
    const report: FindingsReport = await api(findingUrl(session) + "?side=" + side);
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
    const wrap = figure.querySelector<HTMLElement>(".scan-wrap");
    if (!wrap) return;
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
