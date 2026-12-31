const runStatus: Record<MeasurementStatus, string> = {pending:"To review", saved:"Saved", protected:"Protected", dismissed:"Kept", undone:"Undone"};
const reviewStatuses = Object.keys(runStatus) as MeasurementStatus[];
function runDescription(run: MeasurementSummary) {
  return [...reviewStatuses.filter(k => run[k]).map(k => run[k] + " " + runStatus[k].toLowerCase()),
    run.unchanged ? run.unchanged + " unchanged" : ""].filter(Boolean).join(" · ") || "No cards in this selection";
}

function measurementResult(c: MeasurementChange) {
  if (c.keep_only) return {limits:"Check earlier findings", reason:c.reason, facts:"Saved measurements unchanged", more:[]};
  if (c.remeasure) return {limits:"Measure again", reason:c.reason, facts:"Saved measurements unchanged", more:[]};
  const kept = ["undone", "dismissed", "protected"].includes(c.state);
  const before = c.old ?? "—", after = c.new ?? "—";
  const limits = c.old != null && c.old === c.new ? "Scan limit unchanged · " + before :
    c.state === "saved" ? "Saved " + after + " · Was " + before :
    c.state === "undone" ? "Restored " + before + " · Was " + after :
    (kept ? "Kept " : "Current ") + before + " · Proposed " + after;
  const coverage = (front: string | undefined, back: string | undefined, level: string) => {
    const confidence = !level ? "" : level === "unrated" ? "Unrated" : nice(level) + " confidence";
    return ["Front " + (front ? front + "/4" : "—"), "Back " + (back ? back + "/4" : "—"),
      confidence].filter(Boolean).join(" · ");
  };
  const previous = coverage(c.old_front, c.old_back, c.previous_level);
  const proposal = coverage(c.front, c.back, c.level);
  const change = (from: string | undefined, to: string | undefined) => from !== to && to ? (from || "—") + " → " + to : to;
  if (!kept) return {limits, reason:c.reason, label:"Previous finding",
    facts:coverage(change(c.old_front, c.front), change(c.old_back, c.back), c.level),
    more:c.old != null ? [c.previous_reason, previous].filter(Boolean) : []};
  if (c.state === "protected") return {limits, reason:c.reason, facts:previous,
    label:"Compare measurements", more:[c.previous_reason, "Proposed · " + proposal].filter(Boolean)};
  return {limits, reason:c.previous_reason, facts:previous, label:"Discarded measurement",
    more:[c.reason, proposal].filter(Boolean)};
}
function drawRun(data: MeasurementRun) {
  const byId = centerCards();
  const ids = (status: MeasurementStatus) => data.changes.filter(c => c.state === status).map(c => c.card_id);
  const pending = ids("pending"), saved = ids("saved");
  const controls = h("div", {className:"center-actions"});
  if (pending.length > 1) {
    if (!data.changes.some(c => c.state === "pending" && (c.remeasure || c.keep_only)))
      controls.append(centerButton("Apply " + pending.length + " changes", () => decide("apply", pending), "primary"));
    controls.append(centerButton("Keep all current", () => decide("dismiss", pending)));
  }
  if (saved.length > 1) controls.append(centerButton("Undo " + saved.length + " saved", () => decide("undo", saved)));
  const list = h("div", {className:"run-items"});
  const status = h("select", {ariaLabel:"Review status"}, h("option", {value:""}, "All results"),
    ...reviewStatuses.filter(k => data[k]).map(k => h("option", {value:k}, runStatus[k] + " (" + data[k] + ")")));
  const search = h("input", {type:"search", placeholder:"Search this review", ariaLabel:"Search this review"});
  const renderItems = () => {
    const q = search.value.trim().toLowerCase();
    const matches = data.changes.filter(c => (!status.value || status.value === c.state) &&
      [c.player, c.batch, c.card_id, c.reason, c.previous_reason].join(" ").toLowerCase().includes(q));
    const visible = [];
    for (const c of matches) {
      const card = byId.get(c.card_id);
      const actions = h("div", {className:"center-actions"});
      if (c.state === "pending") {
        if (!c.remeasure && !c.keep_only) actions.append(centerButton("Apply", () => decide("apply",[c.card_id]), "primary"));
        else if (!c.keep_only && card && !positionConflict(card) && !isRescan(card))
          actions.append(centerButton("Preview saved scans", () =>
            previewMeasurements("card", {card_id:c.card_id}), "primary"));
        actions.append(centerButton("Keep current", () => decide("dismiss",[c.card_id])));
      }
      if (c.state === "saved") actions.append(centerButton("Undo", () => decide("undo",[c.card_id])));
      if (c.state === "protected" && card && !isRescan(card))
        actions.append(centerButton("Prepare rescan", () => showRescanSetup(card)));
      const result = measurementResult(c);
      visible.push(h("article", {className:"pull-row review-change"}, card ? centerPhoto(card) : h("span", {}),
        h("div", {className:"pull-copy"}, h("strong", {}, card ? cardTitle(card) : nice(c.player) || c.card_id),
          h("small", {}, c.card_id + " · " + runStatus[c.state]),
          h("div", {className:"center-limit"}, result.limits),
          result.reason && h("p", {}, result.reason), h("small", {}, result.facts),
          result.more.length > 0 && h("details", {}, h("summary", {}, result.label), result.more.map(text => centerText(text)))),
        actions));
    }
    list.replaceChildren(...(visible.length ? visible : [centerText("No changes match this filter.")]));
    controls.hidden = !!(status.value || q);
  };
  status.onchange = search.oninput = renderItems;
  centerContent.append(h("div", {className:"center-run-title"}, h("strong", {}, data.label),
    centerButton("All reviews", () => openRun())), centerText(centerTime(data.created) + " · " + runDescription(data)));
  if (data.protected) centerContent.append(centerText("Protected measurements stay as they are. Check the missing evidence in the pull list."));
  centerContent.append(controls);
  if (data.changes.length) {
    if (data.changes.length > 4) centerContent.append(h("div", {className:"run-filters"}, search, status));
    centerContent.append(list);
    renderItems();
  } else centerContent.append(centerText("No changes to save."));
  async function decide(action: "apply" | "undo" | "dismiss", cardIds: string[]) {
    if (centerState.busy || secondClick) return;
    const version = centerState.version;
    const verb = {apply:"Apply changes to", undo:"Undo measurements for", dismiss:"Keep existing measurements for"}[action];
    if (cardIds.length > 1 && !window.confirm(verb + " " + cardsOf(cardIds.length) + "? Your grades and prices stay the same.")) return;
    centerState.busy = true;
    centerMessage("Saving…");
    try {
      await api("/api/measurements/decide", {run_id:data.id, action, card_ids:cardIds});
      for (const cid of cardIds) clearCardInspectCaches(cid);
      await refresh();
      if (centerDialog.open && version === centerState.version) {
        await openRun(data.id, true);
        centerMessage(action === "apply" ? "Measurements saved." : action === "undo" ? "Earlier measurements restored." : "Earlier measurements kept.");
      }
    } catch (e) { if (version === centerState.version) centerMessage(errorMessage(e)); }
    finally { centerState.busy = false; }
  }
}
