// Activity belongs to the connected library. Clients send only a receipt, never old values.
function collectionIcon(name: string) {
  const paths: Record<string, string> = {
    measure:"M3 6h18v12H3zM7 6v4m5-4v6m5-6v4",
    adjust:"M3 6h3m4 0h11M3 18h9m4 0h5M6 4h4v4H6zM12 16h4v4h-4z",
    history:"M3 11a9 9 0 1 1 2.5 7.2M3 5v6h6M12 7v5l3.5 2",
    undo:"m9 5-6 6 6 6M3 11h12a6 6 0 0 1 6 6v2",
    check:"M21 12a9 9 0 1 1-9-9M8 11l4 4 9-10",
    compare:"M3 5h7v14H3zM14 5h7v14h-7z",
    flip:"M8 4h8v16H8zM4 8c-4 2-3 6 1 7m15-7c4 2 3 6-1 7m0-3v3h3",
    inbox:"m3 13 4-9h10l4 9v7H3zm0 0h6a3 3 0 0 0 6 0h6",
    folder:"M3 20V5h7l2 3h9v12zm0-9h18",
    quick:"M13 2 4 14h7l-1 8 10-13h-8z",
    grade:"M5 10a7 7 0 1 1 14 0 7 7 0 1 1-14 0m3 6-1 6 5-2 5 2-1-6M9 10l2 2 4-4",
    pulls:"M10 6h11M10 12h11M10 18h11M3 6l1 1 2-2M3 12l1 1 2-2M3 18l1 1 2-2",
    cleanup:"M3 6h18M6 12h8m-5 6h3m3-2 2 2 5-6",
    scan:"M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5M2 12h20",
    search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
    library:"m3 7 9-4 9 4v11l-9 4-9-4zM3 7l9 4 9-4m-9 4v11M7 5l9 4",
    next:"m9 6 6 6-6 6", arrow:"M4 12h16m-6-6 6 6-6 6", back:"M20 12H4m6 6-6-6 6-6",
    edit:"m4 16 12-12a3 3 0 0 1 4 4L8 20l-5 1zM14 6l4 4",
    warning:"M12 3 2 20h20ZM12 9v4m0 3v.2"
  };
  const icon = svgEl("svg", {viewBox:"0 0 24 24", stroke:"currentColor", fill:"none", "stroke-width":"1.8",
    "stroke-linecap":"round", "stroke-linejoin":"round", width:20, height:20, "aria-hidden":"true"});
  icon.append(svgEl("path", {d:paths[name] || paths.edit!}));
  return icon;
}

function activityRow(entry: ActivityEntry, open: () => void) {
  const person = nice(entry.player) || entry.card_id;
  const subject = entry.count === 1 ? person :
    entry.kind === "delete" || entry.title === "Restored card" ?
      person + " and " + (entry.count - 1) + " related" : cardsOf(entry.count);
  const icons: Record<string, string> = {repair:"scan", undo:"undo", delete:"undo", add:"library", identity:"check", link:"compare"};
  const icon = icons[entry.kind];
  return h("button", {type:"button", className:"change-row", onclick:open},
    h("span", {className:"change-symbol"}, collectionIcon(icon || "edit")),
    h("span", {className:"change-copy"}, h("strong", {}, entry.title),
      h("small", {}, [subject,centerTime(entry.created)].filter(Boolean).join(" · "))),
    entry.status && !["add","measure","undo"].includes(entry.kind) && h("small", {}, entry.status),
    collectionIcon("next"));
}

const activityDialog = $("activity-history"), activityBody = $("activity-body");
const historyState = {version:0, card:"", deleted:false, writing:false, scroll:0, panel:null as {host: HTMLElement; key: string} | null};
function collectionNote(id: string, message = "") {
  $(id).hidden = !message;
  $(id).textContent = message;
}
function openActivity(card = "", id = "", deleted = false) {
  if (historyState.writing) return;
  Object.assign(historyState, {card, deleted, scroll:0});
  if (!activityDialog.open) activityDialog.showModal();
  return id ? showChange(id) : activityList();
}
async function activityList(before = 0) {
  const version = ++historyState.version, {card, deleted} = historyState;
  const tabs = h("div", {className:"change-tabs"});
  const add = (title: string, chosen: boolean, go: () => void) => {
    const b = centerButton(title, go);
    b.setAttribute("aria-pressed", String(chosen));
    tabs.append(b);
  };
  add("All changes", !deleted && !card, () => openActivity());
  if (card) add(card, true, () => openActivity(card));
  add("Deleted cards", deleted, () => openActivity("", "", true));
  collectionNote("history-note");
  $("activity-title").textContent = card ? "Card history" : "Activity";
  const params = [before && "before=" + before, deleted && "deleted=1",
    card && "card_id=" + encodeURIComponent(card)].filter(Boolean).join("&");
  const loading = centerText("Loading changes…");
  if (before) activityBody.append(loading);
  else {
    historyState.panel = null;
    activityBody.replaceChildren(tabs);
    const row = card ? centerCards().get(card) : undefined;
    if (row?.specimen_id) {
      const host = h("section", {className:"change-group psa-panel"}, centerText("Loading grading history…"));
      activityBody.append(host);
      gradingPanel(host, row);
    }
    activityBody.append(loading);
  }
  try {
    const page: ActivityPage = await api("/api/activity" + (params && "?" + params));
    if (version !== historyState.version || !activityDialog.open) return;
    loading.remove();
    if (!page.items.length) {
      activityBody.append(h("div", {className:"collection-empty"}, collectionIcon("history"),
        h("h3", {}, deleted ? "No deleted cards" : "No changes yet"),
        centerText(deleted ? "Cards you delete can be recovered here." : "New edits and additions will appear here.")));
    }
    for (const entry of page.items)
      activityBody.append(activityRow(entry, () => {
        historyState.scroll = activityBody.scrollTop;
        showChange(entry.id);
      }));
    const last = page.items.at(-1);
    if (page.more && last) {
      const more = centerButton("Show older changes", () => {
        more.remove();
        activityList(last.seq);
      });
      activityBody.append(more);
    }
    if (!before) activityBody.scrollTop = historyState.scroll;
  } catch (error) {
    loading.replaceChildren(errorMessage(error), centerButton("Retry", () => activityList(before)));
  }
}

function changeValue(item: Omit<FieldChange, "label">, key: "before" | "after") {
  const value = item[key];
  if (!value) return "—";
  if (/^(player|brand|team|front_reading|back_reading)$/.test(item.field)) return nice(value);
  if (/^(price_psa[0-9]+|price_ungraded|value|price_dearest)$/.test(item.field)) return money(value);
  return value;
}

async function showChange(id: string) {
  historyState.panel = null;
  const version = ++historyState.version;
  collectionNote("history-note");
  const back = centerButton("Back to list", () => activityList());
  activityBody.replaceChildren(back, centerText("Loading details…"));
  activityBody.scrollTop = 0;
  try {
    const event: ChangeDetail = await api("/api/activity?id=" + encodeURIComponent(id));
    if (version !== historyState.version || !activityDialog.open) return;
    const undo = event.kind === "delete" ? (event.count === 1 ? "Restore card" : "Restore cards") : "Undo change";
    const action = event.can_undo ? centerButton(undo, () => undoChange(event), "primary") :
      event.kind === "measure" && event.run_id ? centerButton("Review measurements", () => {
        activityDialog.close();
        openRun(event.run_id);
      }) : h("span", {className:"muted"}, event.status);
    activityBody.replaceChildren(h("div", {className:"change-top"}, back, action),
      h("h3", {}, event.title), centerText(centerTime(event.created) + " · " + cardsOf(event.count)));
    if (event.kind === "delete" && event.can_undo)
      activityBody.append(centerText("Restore the scans, details and previous review decisions."));
    if (event.can_undo && event.count > 1)
      activityBody.append(centerText("Undo applies to all of these cards together."));
    if (event.status === "Newer changes")
      activityBody.append(centerText("Undo the later changes to these cards first."));
    for (const group of event.cards) {
      const card = centerCards().get(group.card_id);
      const heading = card ? centerButton(centerCardLabel(card), () => {
        activityDialog.close();
        openDetail(group.card_id, event.cards.map(c => c.card_id).filter(k => centerCards().has(k)));
      }) : h("strong", {}, group.card_id);
      const block = h("section", {className:"change-group"}, heading);
      if (group.changes.length) {
        const values = h("dl", {className:"change-values"});
        for (const item of group.changes) {
          const wide = [item.before,item.after].some(s => String(s || "").length > 30);
          values.append(h("dt", {}, item.label),
            h("dd", {className:wide ? "long-value" : ""},
              h("span", {}, changeValue(item, "before")), collectionIcon("arrow"),
              h("strong", {}, changeValue(item, "after"))));
        }
        block.append(values);
      }
      activityBody.append(block);
    }
  } catch (error) {
    if (version === historyState.version) activityBody.replaceChildren(back, centerText(errorMessage(error)));
  }
}

async function reverseChange(id: string) {
  const result: {restored: boolean} = await api("/api/activity/undo", {id});
  lastSidesKey = lastLoupeKey = "";
  inspectCache = {};
  await refreshAfterSave("Change undone");
  if (selected && !cardEdits.has(selected)) fillDetail(!typedIn(activeField()));
  return result;
}

async function undoChange(event: ChangeDetail) {
  if (historyState.writing) return;
  historyState.writing = true;
  $("activity-close").disabled = true;
  const controls = Array.from(activityBody.querySelectorAll("button"));
  for (const button of controls) button.disabled = true;
  collectionNote("history-note", "Restoring…");
  try {
    const result = await reverseChange(event.id);
    await activityList();
    collectionNote("history-note", result.restored ? "Deleted cards and scans restored." : "Change undone.");
  } catch (error) {
    collectionNote("history-note", errorMessage(error));
    for (const button of controls) button.disabled = false;
    $("history-note").append(centerButton("Reload", () => activityList()));
  } finally {
    $("activity-close").disabled = historyState.writing = false;
  }
}

function offerUndo(text: string, id?: string): void {
  // (the Undo of the change before may be what is just being pressed)
  if (held) return unlessHeld(() => offerUndo(text, id));
  toast(text);
  if (!id) return;
  const button = centerButton("Undo", async () => {
    button.disabled = true;
    try {
      const result = await reverseChange(id);
      toast(result.restored ? "Scans restored." : "Change undone.");
    } catch (error) { toast(errorMessage(error)); }
  });
  $("toast").append(button);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").style.display = "none", 8500);
}

$("tool-activity").onclick = () => openActivity();
$("card-activity").onclick = () => openActivity(selected);
$("activity-close").onclick = () => activityDialog.close();
activityDialog.oncancel = event => { if (historyState.writing) event.preventDefault(); };
activityDialog.onclose = () => { ++historyState.version; historyState.panel = null; };

function historyKey(card?: CardView) {
  if (!card) return "";
  return JSON.stringify([state.home?.source?.key,card.card_id,card.edit_version,card.image_revision,
    card.specimen_id,card.capture_id,card.grading_status,card.grading_conflict,card.review_summary?.reason]);
}

// A repair from another window may leave a certificate visible in an already open dialog.
function refreshGradingHistory() {
  const panel = historyState.panel;
  if (!panel || !activityDialog.open || historyState.writing) return;
  if (panel.key !== historyKey(centerCards().get(historyState.card))) {
    historyState.panel = null;
    panel.host.replaceChildren(centerText("The card or its grading record changed."),
      centerButton("Reload grading history", () => activityList()));
  }
}

function submittedCopy(item: SubmissionRecord) {
  const title = [nice(item.player),item.year,nice(item.brand),item.card_number && "#" + item.card_number]
    .filter(Boolean).join(" ");
  return [title || "Identity unavailable",item.card_id].filter(Boolean).join(" · ");
}

// This copy's confirmed submissions are separate from its shortlist and editable personal grade.
function matchingGradingHistory(info: GradingHistory, card: CardView) {
  if (!info || !info.version || !info.capture_id || info.capture_id !== card.capture_id ||
      !info.specimen_id || !info.card_id || info.card_id !== card.card_id ||
      !Array.isArray(info.captures) || !Array.isArray(info.records)) return false;
  const ids = new Set();
  for (const record of info.records) {
    if (!record?.id || !record.card_id || ids.has(record.id) ||
        !["submitted","returned","voided"].includes(record.status)) return false;
    ids.add(record.id);
  }
  // An older capture can retain its own blocked ledger after being linked to a different specimen.
  if (info.specimen_id !== card.specimen_id)
    return !!info.blocked && !info.captures.length && info.records.length > 0 &&
      info.records.every(r => r.card_id === card.card_id);
  const matches = info.captures.filter(c => c?.card_id === card.card_id || c?.capture_id === info.capture_id);
  return matches.length === 1 && matches[0]!.card_id === card.card_id && matches[0]!.capture_id === info.capture_id;
}

async function gradingPanel(host: HTMLElement, card: CardView) {
  const panel = {host, key:historyKey(card)};
  historyState.panel = panel;
  const fresh = () => activityDialog.open && historyState.panel === panel && historyState.card === card.card_id;
  const retry = (error: unknown) => host.replaceChildren(centerText(errorMessage(error)),
    centerButton("Reload grading history", () => activityList()));
  let info: GradingHistory;
  try { info = await api("/api/grading?card_id=" + encodeURIComponent(card.card_id)); }
  catch (error) { if (fresh()) retry(error); return; }
  if (!fresh()) return;
  if (!matchingGradingHistory(info,card) || panel.key !== historyKey(centerCards().get(card.card_id)))
    return retry(new Error("The card changed. Check the current copy before using its grading history."));
  const latest = info.records.find(item => item.status !== "voided");
  const waiting = latest?.status === "submitted";
  const stale = (latest?.status || "") !== (card.grading_status || "") ||
    (latest && latest.card_id !== card.card_id);
  const conflict = info.blocked || card.grading_conflict ||
    (disputedReturn(card) && "Check the physical copy against its original PSA submission.");
  const blocked = conflict || (stale && "The PSA record changed. Reload the collection before editing it.");
  const subject = [card.year, nice(card.brand), card.card_number && "#" + card.card_number].filter(Boolean).join(" ");
  const heading = h("div", {className:"psa-heading"},
    h("h3", {}, nice(card.player) || "Professional grading"), centerText(subject || card.card_id),
    centerText(info.specimen_id !== card.specimen_id ? "Separate history for this scan" :
      "Copy " + info.specimen_id.slice(0,8) + " · " + info.captures.length +
      (info.captures.length === 1 ? " scan" : " scans")));
  const actions = h("div", {className:"psa-actions"});
  host.replaceChildren(heading);
  if (blocked) host.append(h("div", {className:"notice warn", role:"status"}, blocked));
  else host.append(actions);
  for (const item of info.records) {
    const active = item === latest && !blocked && item.status === card.grading_status;
    const label = item.status === "voided" ? "Voided submission" :
      !active ? "Earlier submission" : item.grade ? "PSA " + item.grade : "At PSA";
    const prediction = item.ai_grade ? "AI estimate at submission " + item.ai_grade +
      (item.difference ? " · Difference " + item.difference : "") : "No AI estimate at submission";
    const record = h("div", {className:"psa-record"}, h(active ? "strong" : "b", {}, label),
      centerText(submittedCopy(item)),
      centerText(["Submitted " + item.submitted, item.reference].filter(Boolean).join(" · ")));
    const certificate = item.grade && centerText("Cert. " + item.certificate + " · " + item.evidence + " · " + item.verified_date);
    if (active) {
      if (certificate) record.append(certificate);
      record.append(centerText(prediction));
    } else {
      const past = h("details", {}, h("summary", {}, "View historical record"));
      if (certificate) past.append(centerText("Recorded return for that submission · PSA " + item.grade),certificate);
      past.append(centerText(prediction));
      record.append(past);
    }
    host.append(record);
  }
  if (blocked) host.append(actions);
  function buttons() {
    actions.replaceChildren();
    if (info.original_card_id !== card.card_id)
      actions.append(centerButton("Original card history", () => openActivity(info.original_card_id)));
    if (waiting && latest.card_id === card.card_id && !blocked)
      actions.append(centerButton("Record returned grade", () => edit("return"), "primary"));
    else if (!waiting && !blocked)
      actions.append(centerButton(latest ? "Record another submission" : "Record PSA submission",
        () => edit("submit"), "primary"));
    if (latest?.card_id === card.card_id && (!stale || conflict))
      actions.append(centerButton(blocked ? "Review voiding this submission" : "Void record", () => edit("void")));
  }
  function edit(action: "submit" | "return" | "void") {
    if (action !== "submit" && !latest) return;
    const form = h("form", {className:"psa-form"});
    const fields: Record<string, HTMLInputElement | HTMLSelectElement> = {};
    function add(key: string, title: string, input: HTMLInputElement | HTMLSelectElement) {
      fields[key] = input;
      form.append(h("label", {}, h("span", {}, title), input));
    }
    const date = h("input", {type:"date", value:info.today, max:info.today, required:true});
    const choices = (labels: string[]) => h("select", {required:true},
      ...labels.map(label => h("option", {value:label}, label || "Choose grade")));
    if (action === "submit") {
      form.append(centerText("Record a card you already sent and keep its current estimate. This does not contact PSA."));
      add("submitted", "Submitted on", date);
      add("reference", "Order reference (optional)", h("input", {type:"text", maxLength:80}));
    } else if (action === "return") {
      date.min = latest!.submitted;
      add("verified_date", "Checked on", date);
      add("certificate", "PSA certificate", h("input", {type:"text", inputMode:"numeric", required:true,
        maxLength:10, pattern:"[0-9]{7,10}", placeholder:"7–10 digits"}));
      add("grade", "Returned grade", choices(["","10","9","8.5","8","7.5","7","6.5","6","5.5","5",
        "4.5","4","3.5","3","2.5","2","1.5","1"]));
      add("evidence", "Checked against", choices(["PSA holder", "PSA grade report"]));
    }
    if (action !== "submit") {
      if (action === "void" && blocked) {
        const advice = info.specimen_id !== card.specimen_id ? "Check the rescan link first." :
          "Correct a scan mix-up in Scan repair.";
        form.append(centerText("Check the submission for " + submittedCopy(latest!) +
          ". Only void a record entered in error. " + advice));
      }
      fields.confirmed = h("input", {type:"checkbox", required:true});
      form.append(h("label", {className:"psa-confirm"}, fields.confirmed, h("span", {},
        action === "return" ? "I checked this exact copy, certificate and grade." :
        "Void this submission and exclude its result from evaluation. Keep it in history.")));
    }
    const save = h("button", {type:"submit", className:"primary"},
      {submit:"Save submission",return:"Save grade",void:"Confirm void"}[action]);
    form.append(h("div", {className:"psa-actions"}, save, centerButton("Cancel", buttons)));
    form.onsubmit = async event => {
      event.preventDefault();
      refreshGradingHistory();
      if (!fresh() || historyState.writing) return;
      const body: Record<string, string | boolean | undefined> = {card_id:info.card_id, version:info.version, action, submission_id:latest?.id};
      for (const [key, element] of Object.entries(fields))
        body[key] = element.type === "checkbox" && "checked" in element ? element.checked : element.value;
      historyState.writing = true;
      $("activity-close").disabled = true;
      activityBody.inert = true;
      collectionNote("history-note", "Saving…");
      try {
        await api("/api/grading", body);
        await refresh();
        if (fresh()) await activityList();
      } catch (error) {
        collectionNote("history-note", errorMessage(error));
      } finally {
        historyState.writing = false;
        $("activity-close").disabled = false;
        activityBody.inert = false;
      }
    };
    actions.replaceChildren(form);
    form.querySelector("input")?.focus();
  }
  buttons();
}
