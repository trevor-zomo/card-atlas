interface GradeScenario {
  grade: number; price: number | null; above_limit: boolean; gain: number | null; net: number | null;
}
interface GradeEntry {
  card_id: string; edit_version: string; group: string; reason: string; in_focus: boolean; queued: boolean;
  copies?: CopyGroup | null; cost: number; raw: number | null; gain: number | null;
  break_even: number | null; target_grade: number | null; ladder: GradeScenario[];
  inspection: {note: string; stale: boolean; handling?: string; checks: Record<string, "ok" | "issue">};
}
interface SubmissionPlan {
  ids: string[]; budget: number | null; shipping: number; insurance: number; total: number;
  remaining: number | null; gain: number | null; proposed: string[]; can_queue: boolean;
  blocked: string[]; changed: string[];
}
interface GradeOutcomes {
  low: number; high: number; exact: number; recurring: {model: string; direction: string; count: number}[];
  comparisons: {card_id: string; player: string; number: string; year: string; date: string;
    model: string; predicted: number | null; actual: number; difference: number | null}[];
}
interface GradingResult {
  version: string; activity_id: string; fee: number; target: number;
  items: GradeEntry[]; plan: SubmissionPlan; outcomes: GradeOutcomes;
}
interface GradingState {
  busy: boolean; dirty: boolean; data: GradingResult | null; page: string; group: string; back: string;
  library: string; search: string; limit: number; id: string; entries: Map<string, GradeEntry>;
}
interface GradeFields {
  card_ids?: string[]; card_id?: string; checks?: GradeEntry["inspection"]["checks"]; note?: string;
  confirmed?: boolean; budget?: number; shipping?: number; insurance?: number;
}

// Grading estimates use integer cents from the library. A draft is separate from the PSA queue and submission records.
const grading: GradingState = {entries:new Map(), back:"list", library:"", limit:24, busy:false, dirty:false, data:null, page:"list", group:"focus", search:"", id:""};
const gradeGroups: Record<string, string> = {focus:"Opportunities",ready:"Ready to consider",inspect:"Inspect in hand",rescan:"Rescan first",
  price:"Price needed",raw:"Keep raw",hold:"Check details",recorded:"At PSA or returned",all:"All copies"};
// A draft and the card library arrive separately. Withhold stale offers as
// a whole, leaving ranking, inspection and copy selection to the server.
function gradeDecision(item: GradeEntry, cards: Map<string, CardView>): GradeEntry {
  if (!item || (item.group !== "ready" && item.gain == null)) return item;
  const card = cards.get(item.card_id), grade = card && quotedGrade(card);
  const gain = card && grade && (card.own_grade ? quoteComparison(card, grade)?.gain : modelQuote(card)?.gain);
  if (card && grade && supportsProceeds(item,card) && !productConflict(card) &&
      gain != null && gain === item.gain && grading.data?.target === quoteCents(state.settings?.min_gain) &&
      item.raw === quoteCents(rawQuote(card)) && grading.data.fee === quoteCents(state.settings?.fee) &&
      (item.group !== "ready" || gradeSummary(card).recommendation === "Consider grading")) return item;
  return {...item, group:"price", gain:null, reason:"Check the current grade and prices before using this estimate."};
}
function gradingItem(id: string) {
  const item = grading.entries.get(id);
  return item && gradeDecision(item, centerCards());
}
const currentPlan = (ids: string[]) => ids.every(id => gradingItem(id)?.group === "ready");
const gradeFacts = (fields: [string, PageChild][]) => h("div",{className:"grade-facts"},fields.map(([title,value]) =>
  h("div",{},h("small",{},title),h("strong",{},value))));
function gradeActions(...buttons: (HTMLButtonElement | false)[]) {
  $("grading-actions").replaceChildren(...buttons.filter((button): button is HTMLButtonElement => !!button));
  $("grading-actions").hidden = !$("grading-actions").children.length;
}
function gradeWarning(error: unknown) {
  collectionNote("grading-note",errorMessage(error));
  $("grading-note").append(centerButton("Reload", () => gradeNavigate(async () => {
    try { await refresh(); await gradingRequest("open"); }
    catch (err) { gradeWarning(err); }
  })));
}
function gradeNavigate(fn: () => void) {
  if (grading.busy) return;
  if (!grading.dirty) return fn();
  collectionNote("grading-note","Save your changes or discard them before leaving.");
  $("grading-note").append(centerButton("Discard changes",() => {grading.dirty=false; fn();}));
}
async function gradingRequest(action: string, fields: GradeFields = {}, after?: ((data: GradingResult) => void) | null, message = "") {
  if (grading.busy || secondClick) return;
  if (action === "propose" || action === "queue") {
    if (!grading.data) return;
    const plan = grading.data.plan, ids = action === "queue" ? plan.ids : plan.proposed;
    if (ids !== fields.card_ids || !currentPlan(ids) ||
        (action === "queue" && (!plan.can_queue || fields.confirmed !== true)))
      return gradeWarning(new Error("Reload to check the current grades and prices before continuing."));
  }
  grading.busy = true;
  const controls = [...gradingDialog.querySelectorAll<HTMLButtonElement | HTMLSelectElement | HTMLTextAreaElement | HTMLInputElement>("button:enabled,input:enabled,select:enabled,textarea:enabled")];
  controls.forEach(c => c.disabled = true);
  try {
    const result: GradingResult = await api("/api/grading-center", {action, library_key:grading.library, version:grading.data?.version, ...fields});
    grading.data = result;
    // A draft can reference most of the library. Index once per server reply.
    grading.entries = new Map(result.items.map(item => [item.card_id, item]));
    grading.dirty = false;
    if (action !== "open") await refreshAfterSave("Saved");
    else {
      const cards = centerCards();
      if (result.items.some(i => cards.get(i.card_id)?.edit_version !== i.edit_version)) await refresh();
    }
    if (after) after(result);
    drawGrading();
    if (message) {
      collectionNote("grading-note",message);
      if (result.activity_id) $("grading-note").append(centerButton("Undo", () => gradeNavigate(async () => {
        grading.busy = true;
        try {
          await api("/api/activity/undo",{id:result.activity_id});
          await refreshAfterSave("Undone");
        } catch (error) { gradeWarning(error); return; }
        finally { grading.busy = false; }
        await gradingRequest("open",{},null,"Undone.");
      })));
    }
  } catch (error) { gradeWarning(error); }
  finally { grading.busy = false; controls.forEach(c => c.disabled = false); }
}
function showGradingCenter(id = "") {
  if (grading.busy) return;
  grading.entries.clear();
  Object.assign(grading,{page:id ? "card" : "list",back:"list",library:state.home.source.key,id,dirty:false,
    search:"",group:"focus",limit:24,data:null});
  if (!gradingDialog.open) gradingDialog.showModal();
  gradingBody.replaceChildren(centerText("Checking measurements, prices and copies…"));
  collectionNote("grading-note");
  gradeActions();
  return gradingRequest("open",{},data => {
    if (!data.items.some(i => i.in_focus)) grading.group = "all";
  });
}
function gradeGo(page: string, id = "") {
  gradeNavigate(() => {
    if (page === "card" && grading.page !== "card") grading.back = grading.page;
    Object.assign(grading,{page,id});
    drawGrading();
  });
}
function drawGrading() {
  const view = grading.data, page = grading.page;
  if (!view) return;
  const bar = h("div",{className:"decision-tabs"});
  for (const [key,label] of [["list","Cards"],["plan","Draft · " + view.plan.ids.length],["outcomes","Returns"]] as const) {
    const tab = centerButton(label,() => gradeGo(key));
    tab.setAttribute("aria-pressed",String(key === (page === "card" ? grading.back : page)));
    bar.append(tab);
  }
  $("grading-title").textContent = "Grading center";
  gradingBody.replaceChildren(bar);
  gradingBody.scrollTop = 0;
  collectionNote("grading-note");
  gradeActions();
  if (page === "card") gradeCard(grading.id);
  else if (page === "plan") gradePlan();
  else if (page === "outcomes") gradeOutcomes();
  else gradeList();
}
function gradeQueueButton() {
  return centerButton("PSA queue",() => gradeNavigate(() => {
    gradingDialog.close();
    if (storageDialog.open) storageDialog.close();
    if (inboxDialog.open) inboxDialog.close();
    if (selected) closeDetail();
    showCards("submit");
  }));
}
function gradeRow(item: GradeEntry, cards = centerCards()) {
  const id = item.card_id, card = cards.get(id);
  const label = [card && cardTitle(card),card?.year,card && nice(card.brand)].filter(Boolean).join(" · ");
  const summary = card && gradeSummary(card), quote = summary?.comparison;
  const showQuote = !!card && !!summary && quote?.grade != null && !summary.hypothetical && !["hold", "recorded", "rescan"].includes(item.group) &&
    card.edit_version === item.edit_version;
  return h("button",{type:"button",className:"change-row grade-row",onclick:() => gradeGo("card",id)},
    card?.front_file ? h("img",{src:imageUrl(card,"front",140),alt:"",loading:"lazy"}) : collectionIcon("library"),
    h("span",{className:"change-copy"}, h("strong",{},label || id),
      h("small",{},[id, gradeGroups[item.group], item.queued && "Queued",grading.data?.plan.ids.includes(id) && "In draft"].filter(Boolean).join(" · ")),
      showQuote && h("small",{},[gradeNames[summary.source] + " " + quote.grade,
        quote.above_limit ? "Scan limit " + card.scan_grade : quote.price == null ? "No quote" : gradeCash(quote.price),
        supportsProceeds(item,card) && !quote.above_limit && quote.gain != null &&
          gradeGain(quote.gain) + " vs. raw after fee"].filter(Boolean).join(" · ")),
      h("small",{},showQuote && quote.above_limit && card.grade_review?.limiter || item.reason)), collectionIcon("next"));
}
function gradeList() {
  if (!grading.data) return;
  const cards = centerCards(), items = grading.data.items.map(i => gradeDecision(i, cards));
  const filter = h("select",{ariaLabel:"Decision group"});
  const matches = (i: GradeEntry, key: string) => key === "all" || (key === "focus" ? i.in_focus : i.group === key);
  for (const [key,title] of Object.entries(gradeGroups)) {
    const count = items.filter(i => matches(i,key)).length;
    filter.append(h("option",{value:key,selected:key === grading.group},title + " · " + count));
  }
  const search = h("input",{type:"search",value:grading.search,placeholder:"Player, #number or box",ariaLabel:"Find a copy"});
  const list = h("div",{className:"grade-results"});
  function show() {
    const terms = grading.search.toLowerCase().trim().split(/\s+/);
    const visible = items.filter(i => {
      if (!matches(i,grading.group)) return false;
      const c = cards.get(i.card_id);
      const text = [c?.player,c?.year,c?.brand,"#" + c?.card_number,i.card_id,c?.location?.title].join(" ").toLowerCase();
      return terms.every(t => text.includes(t));
    });
    list.replaceChildren(...visible.slice(0,grading.limit).map(i => gradeRow(i,cards)));
    if (!visible.length) list.append(centerText("No copies in this selection."));
    if (visible.length > grading.limit) list.append(centerButton("Show more", () => {grading.limit += 24; show();}));
  }
  filter.onchange = search.oninput = () => {
    Object.assign(grading,{group:filter.value,search:search.value,limit:24}); show();
  };
  show();
  const ready = items.filter(i => i.group === "ready" && !i.queued).length;
  gradingBody.append(h("h3",{},ready ? cardsOf(ready) + " ready to consider" : "Check the evidence first"),
    centerText("A measured limit is the highest grade the scans allow. Look for surface wear in hand, then compare local prices."),
    h("div",{className:"grade-filters"},filter,search),list);
  gradeActions(gradeQueueButton(),centerButton("Plan a submission",() => gradeGo("plan"),"primary"));
}
function supportsProceeds(item: GradeEntry, card: CardView) {
  const review = card.grade_review;
  if (!quotedGrade(card) || card.grading_status || card.grading_conflict || review?.ai_paused !== false ||
      review.ceiling == null || !Number.isInteger(review.ceiling) || review.ceiling < 1 || review.ceiling > 10 ||
      ["measure", "verify", "rescan"].includes(review.action) || review.conflict ||
      review.front_corners !== 4 || review.back_corners !== 4 || card.submission_eligible !== true) return false;
  if (!item.card_id || item.card_id !== card.card_id ||
      typeof item.edit_version !== "string" || !item.edit_version.trim() || item.edit_version !== card.edit_version ||
      !["ready", "raw", "inspect"].includes(item.group) || !Number.isSafeInteger(item.gain) ||
      !Number.isSafeInteger(item.cost) || item.cost < 0 || item.cost > 100000000000 ||
      item.raw == null || !Number.isSafeInteger(item.raw) || item.raw !== quoteCents(rawQuote(card))) return false;
  const raw = item.raw;
  return Array.isArray(item.ladder) && item.ladder.length > 0 && item.ladder.every(s => {
    if (!Number.isInteger(s.grade) || s.grade < 1 || s.grade > 10 ||
        s.price !== quoteCents(priceAt(card, s.grade))) return false;
    if (s.above_limit || aboveScanLimit(card, s.grade)) return true;
    if (s.price == null) return s.net == null && s.gain == null;
    return Number.isSafeInteger(s.price) && s.net === s.price - item.cost && s.gain === s.net - raw;
  });
}
function gradeLadder(item: GradeEntry, card: CardView) {
  const supported = supportsProceeds(item, card);
  const table = h("table",{className:"grade-ladder",ariaLabel:"Price and gain by PSA grade"});
  table.append(h("thead",{},h("tr",{},["PSA","Price","After fees","vs. raw"].map(t => h("th",{scope:"col"},t)))),
    h("tbody",{},item.ladder.map(s => {
      const above = s.above_limit || aboveScanLimit(card, s.grade);
      const show = supported && !above;
      return h("tr",{className:above ? "over-limit" : ""},
        h("th",{scope:"row"},String(s.grade) + (above ? "*" : "")),
        h("td",{},gradeCash(s.price)),h("td",{},gradeCash(show ? s.net : null)),
        h("td",{},gradeGain(show ? s.gain : null)));
    })));
  return table;
}
function gradeChecklist(item: GradeEntry) {
  const values = {...item.inspection.checks}, grid = h("div",{className:"grade-checklist"});
  for (const key of ["corners","edges","surface","scratches","creases","gloss"]) {
    const row = h("div",{role:"group",ariaLabel:nice(key)},h("strong",{},nice(key)));
    const buttons: Record<string, HTMLButtonElement> = {};
    const sync = () => {
      for (const keyValue of Object.keys(buttons)) buttons[keyValue]!.setAttribute("aria-pressed",String(values[key] === keyValue));
    };
    for (const [keyValue,label] of [["ok","Clear"],["issue","Issue"]] as const) {
      buttons[keyValue] = centerButton(label,() => {
        grading.dirty = true;
        if (values[key] === keyValue) delete values[key]; else values[key] = keyValue;
        sync();
      });
      row.append(buttons[keyValue]);
    }
    sync();
    grid.append(row);
  }
  const note = h("textarea",{rows:2,maxLength:500,value:item.inspection.note,placeholder:"Where did you see wear?",
    ariaLabel:"Inspection notes",oninput:() => {grading.dirty=true;}});
  const section = h("details",{className:"grade-fold",open:item.group === "inspect" || item.inspection.stale},
    h("summary",{},"In-hand inspection · " + Object.keys(values).length + " of 6"),
    item.inspection.handling && centerText(item.inspection.handling),
    centerText("Tilt both sides under a light. Check the corners and edges, then look across the surface for marks and uneven shine."),
    grid,note,centerButton("Save inspection",() => gradingRequest("inspect",{card_id:item.card_id,checks:values,note:note.value},
      null,"Inspection saved for this copy."),"primary"));
  return section;
}

function gradeCard(id: string) {
  const item = gradingItem(id), card = centerCards().get(id);
  const back = centerButton(grading.back === "plan" ? "Back to draft" : "All decisions", () => gradeGo(grading.back));
  if (!grading.data || !item || !card?.grade_review || card.edit_version !== item.edit_version) {
    gradingBody.append(back,centerText("These details changed. Reload before inspecting this copy."),
      centerButton("Reload",() => gradingRequest("open")));
    return;
  }
  const plan = grading.data.plan, review = card.grade_review, included = plan.ids.includes(id);
  const unconfirmed = priceUnconfirmed(card), raw = quoteCents(rawQuote(card));
  const pricesChanged = item.raw !== raw || grading.data.fee !== quoteCents(state.settings?.fee) ||
    item.ladder.some(rung => rung.price !== quoteCents(priceAt(card, rung.grade)));
  const tools = h("div",{className:"continue-links"});
  const show = (label: string, action: () => void, preferred = false) =>
    tools.append(centerButton(label,() => gradeNavigate(action),preferred ? "primary" : ""));
  const inspection = item.group === "recorded" ? null : gradeChecklist(item);
  if (inspection) tools.append(centerButton("In-hand checks",() => {
    inspection.open = true;
    inspection.querySelector("summary")?.focus({preventScroll:true});
    inspection.scrollIntoView({block:"start"});
  }, item.group === "inspect" && review.action !== "measure" ? "primary" : ""));
  const reopen = (dialog: HTMLDialogElement) => dialog.addEventListener("close", () => {
    if (gradingDialog.open && !grading.dirty && grading.id === id) gradingRequest("open");
  }, {once:true});
  if (review.action === "measure" && item.group !== "hold") show("Measure scans",() => {
    reopen($("scan-center")); previewMeasurements("card",{card_id:id});
  }, true);
  if (item.group === "rescan" || item.group === "hold") show("Check scans",() => {
    reopen(repairDialog); openRepairs(id);
  });
  if (item.group === "rescan") show("Prepare rescan",() => showRescanSetup(card),true);
  if (item.group === "hold") show("Review details",() => {reopen(inboxDialog); openInbox("review","","",id);});
  show("PSA history",() => {reopen(activityDialog); openActivity(id);});
  show(item.group === "price" ? "Edit prices" : "Open card",() => {
    gradingDialog.close();
    if (storageDialog.open) storageDialog.close();
    if (inboxDialog.open) inboxDialog.close();
    openDetail(id,[id]);
    if (item.group === "price") {
      selectReviewPanel("details");
      $("edit-details").open = true;
      $("f_price_ungraded").focus();
    }
  });
  gradingBody.append(h("div",{className:"decision-title"},
    h("div",{}, h("h3",{},cardTitle(card)), centerText([card.year,nice(card.brand),id].filter(Boolean).join(" · "))),
    h("strong",{},gradeGroups[item.group])),
    centerText(cardLocation(card)),h("div",{className:"grade-advice"},item.reason),
    gradeFacts([["Your grade",card.own_grade || "—"],["AI estimate",aiGradingPaused(card) ? "Paused" : review.prediction ?? "—"],
      ["Scan limit",aiGradingPaused(card) ? "—" : review.ceiling ?? "—"],["Raw price",gradeCash(raw)]]),
    centerText(scanLimitReason(card)), ...[rimNotice(card)].filter(node => !!node), tools);
  if (item.copies) {
    const group = {...item.copies, leaders:comparableLeaders(item.copies)};
    const title = group.leaders.length > 1 ? "Tied at " + group.limit :
      group.leaders.length ? "Highest measured limit · " + group.limit : "Compare copies";
    const note = group.leaders.length ? group.leaders.join(", ") + " · " + group.measured + " of " +
      group.card_ids.length + " copies compared. The limit is based on visible wear and centering." :
      "At least two measured copies without unresolved checks are needed to name a leader.";
    const compare = h("details",{className:"grade-fold"},h("summary",{},title),centerText(note));
    for (const c of cardsFor(group.card_ids)) compare.append(homeLink("compare", c.card_id + (id === c.card_id ? " · This copy" : ""),
      [cardLocation(c),scanLimitReason(c)].filter(Boolean).join(" · "),() => gradeGo("card",c.card_id)));
    gradingBody.append(compare);
  }
  const context = included ? " including its share of shipping and insurance" : " before shipping and insurance";
  gradingBody.append(scanPair(card),h("h3",{},"Grading vs. raw"));
  if (unconfirmed) gradingBody.append(centerText("Verify the player and set before using the guide match."));
  else if (pricesChanged) gradingBody.append(centerText("Prices or fees changed. Reload for an updated comparison."),
    centerButton("Reload",() => gradingRequest("open")));
  else {
    const supported = supportsProceeds(item, card);
    gradingBody.append(centerText(gradeCash(item.cost) + " in costs" + context + ". The table uses the local ungraded price."),
      gradeLadder(item, card),
      centerText(supported ? ["First quoted break-even grade · " + (item.break_even || "None in range"),
        gradeCash(grading.data.target) + " gain target · " + (item.target_grade || "None in range")].join("   /   ") :
        "Guide prices only. The current evidence cannot support a grading gain or a target grade."),
      centerText("— No supported amount. " + (item.ladder.some(s => s.above_limit || aboveScanLimit(card, s.grade)) ?
        "* Above the measured limit." : "")));
  }
  if (inspection) gradingBody.append(inspection);
  const change = (title: string, action: string, message: string) => centerButton(title,() => gradeNavigate(() =>
    gradingRequest(action,{card_id:id},null,message)), action === "add" && item.group !== "ready" ? "" : "primary");
  gradeActions(back,plan.changed.includes(id) && !item.queued && !["hold","recorded"].includes(item.group) &&
      change("Accept updated copy","recheck","Draft updated."),
    included ? change("Remove from draft","remove","Removed from draft.") : item.queued ? gradeQueueButton() :
      !["recorded","hold"].includes(item.group) && change("Add to draft","add","Added to draft. Review costs before queueing."));
}
function gradeCostForm(plan: SubmissionPlan) {
  const inputs: Record<string, HTMLInputElement> = {};
  const section = h("details",{className:"grade-fold",open:plan.budget == null},
    h("summary",{},"Budget & shipping"),centerText("Use the total round-trip shipping and insurance for this draft. The per-card fee comes from Settings."));
  const fields = h("div",{className:"cost-inputs"});
  for (const [key,label] of [["budget","Budget"],["shipping","Shipping"],["insurance","Insurance"]] as const) {
    const input = h("input",{inputMode:"decimal",type:"text",placeholder:"0.00",maxLength:10,
      value:plan[key] == null ? "" : (plan[key]/100).toFixed(2),oninput:() => {grading.dirty=true;}});
    inputs[key] = input;
    fields.append(h("label",{},label + " ($)",input));
  }
  function recalculate() {
    const costs: Record<string, number> = {};
    for (const [key,input] of Object.entries(inputs)) {
      const value = input.value.trim();
      if (!/^(?:[0-9]{1,6}(?:\.[0-9]{0,2})?|\.[0-9]{1,2})$/.test(value)) {
        input.focus(); return collectionNote("grading-note","Enter " + key + " in dollars, with up to two decimal places.");
      }
      costs[key] = Math.round(Number(value)*100);
    }
    gradingRequest("costs",costs,null,"Budget saved.");
  }
  section.append(fields,centerButton("Save budget",recalculate,"primary"));
  return section;
}
function gradePlan() {
  if (!grading.data) return;
  const data = grading.data, plan = data.plan, ids = plan.ids;
  const cards = centerCards(), current = currentPlan(ids.length ? ids : plan.proposed);
  if (!current && (plan.can_queue || !ids.length))
    gradeWarning(new Error("Check the grades and prices. Reload to update the draft."));
  gradingBody.append(h("h3",{},"Submission draft"),
    gradeFacts([["Budget",gradeCash(plan.budget)],["Total cost",gradeCash(plan.total)],
      [plan.remaining != null && plan.remaining < 0 ? "Over budget" : "Remaining",plan.remaining == null ? "—" : gradeCash(Math.abs(plan.remaining))],
      ["Est. vs. raw",gradeGain(current ? plan.gain : null)]]),
    centerText(ids.length + " × " + gradeCash(data.fee) + " grading fee · " + gradeCash(plan.shipping) + " shipping · " +
      gradeCash(plan.insurance) + " insurance"),gradeCostForm(plan));
  if (!ids.length) {
    if (current && plan.proposed.length) {
      gradingBody.append(h("h3",{},"Suggested within budget"),centerText("Ranked by estimated gain over raw. Ties and copies with incomplete comparisons need your judgment."),
        ...plan.proposed.map(id => gradeRow(gradingItem(id)!,cards)));
    } else gradingBody.append(centerText("Select copies under Cards to estimate costs. Automatic suggestions require completed checks, supported prices and room in your budget."));
    gradeActions(gradeQueueButton(),current && plan.proposed.length ? centerButton("Use " + cardsOf(plan.proposed.length),
      () => gradeNavigate(() => gradingRequest("propose",{card_ids:plan.proposed})),"primary") :
      centerButton("Choose cards",() => gradeGo("list"),"primary"));
    return;
  }
  for (const warning of plan.blocked.slice(0,4)) gradingBody.append(h("div",{className:"grade-advice"},warning));
  for (const id of ids) {
    const item = gradingItem(id);
    gradingBody.append(h("div",{className:"plan-row"},item ? gradeRow(item,cards) : h("strong",{},id + " · Unavailable"),
      centerButton("Remove",() => gradeNavigate(() => gradingRequest("remove",{card_id:id})))));
    if (plan.changed.includes(id) && item) gradingBody.append(centerText("This copy changed. Open it to check the new details."));
  }
  gradingBody.append(centerText("Only these cards will be added to your PSA queue. You’ll record submissions and returns separately."));
  const queue = centerButton("Review queue changes",() => gradeNavigate(() => {
    collectionNote("grading-note","Add " + cardsOf(ids.length) + " to the queue at an estimated cost of " + gradeCash(plan.total) + "?");
    gradeActions(centerButton("Cancel",drawGrading), centerButton("Add to PSA queue", () =>
      gradingRequest("queue",{card_ids:ids,confirmed:true},null,"Added to the PSA queue."),"primary"));
  }),"primary");
  queue.disabled = !current || !plan.can_queue;
  gradeActions(gradeQueueButton(),queue);
}
function gradeOutcomes() {
  if (!grading.data) return;
  const results = grading.data.outcomes;
  gradingBody.append(h("h3",{},"PSA return history"),gradeFacts([["Returned",results.comparisons.length],
    ["AI exact",results.exact],["AI too high",results.high],["AI too low",results.low]]),
    centerText("These comparisons use the card and estimate recorded at submission. Check Card history before applying a return to the current scans."));
  if (!results.comparisons.length) gradingBody.append(centerText("No recorded returns yet. Open a card’s PSA history to log a submission and its eventual grade."));
  for (const trend of results.recurring) gradingBody.append(h("div",{className:"grade-advice"},
    trend.model + " estimated " + (trend.direction === "over" ? "too high" : "too low") + " on " + cardsOf(trend.count) + "."));
  for (const result of results.comparisons) {
    const title = [nice(result.player),result.year,result.number && "#" + result.number,result.card_id].filter(Boolean).join(" · ");
    const subtitle = [result.date,result.model,result.predicted ? "AI " + result.predicted : "No saved estimate",
      "PSA " + result.actual,result.difference != null ? "Difference " + (result.difference > 0 ? "+" : "") + result.difference : ""].filter(Boolean).join(" · ");
    gradingBody.append(homeLink("history",title,subtitle,() => openActivity(result.card_id)));
  }
  gradeActions(gradeQueueButton(),centerButton("Find a card",() => {grading.group="all"; gradeGo("list");}));
}
gradingDialog.oncancel = e => { e.preventDefault(); gradeNavigate(() => gradingDialog.close()); };
$("grading-close").onclick = () => gradeNavigate(() => gradingDialog.close());
