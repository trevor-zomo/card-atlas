// Activity belongs to the connected library. Clients send only a receipt, never old values.
function collectionIcon(name) {
  const paths = {
    history:"M3 11a9 9 0 1 1 2.5 7.2M3 5v6h6M12 7v5l3.5 2",
    undo:"m9 5-6 6 6 6M3 11h12a6 6 0 0 1 6 6v2",
    check:"M21 12a9 9 0 1 1-9-9M8 11l4 4 9-10",
    compare:"M3 5h7v14H3zM14 5h7v14h-7z",
    scan:"M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5M2 12h20",
    search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
    library:"m3 7 9-4 9 4v11l-9 4-9-4zM3 7l9 4 9-4m-9 4v11M7 5l9 4",
    next:"m9 6 6 6-6 6", arrow:"M4 12h16m-6-6 6 6-6 6", back:"M20 12H4m6 6-6-6 6-6",
    edit:"m4 16 12-12a3 3 0 0 1 4 4L8 20l-5 1zM14 6l4 4",
    warning:"M12 3 2 20h20ZM12 9v4m0 3v.2"
  };
  const icon = svgEl("svg", {viewBox:"0 0 24 24", stroke:"currentColor", fill:"none", "stroke-width":"1.8",
    "stroke-linecap":"round", "stroke-linejoin":"round", width:20, height:20, "aria-hidden":"true"});
  icon.append(svgEl("path", {d:paths[name] || paths.edit}));
  return icon;
}

function activityRow(entry, open) {
  const person = nice(entry.player) || entry.card_id;
  const subject = entry.count === 1 ? person :
    entry.kind === "delete" || entry.title === "Restored card" ?
      person + " and " + (entry.count - 1) + " related" : cardsOf(entry.count);
  const icon = {repair:"scan", undo:"undo", delete:"undo", add:"library", identity:"check", link:"compare"}[entry.kind];
  return h("button", {type:"button", className:"change-row", onclick:open},
    h("span", {className:"change-symbol"}, collectionIcon(icon || "edit")),
    h("span", {className:"change-copy"}, h("strong", {}, entry.title),
      h("small", {}, [subject,centerTime(entry.created)].filter(Boolean).join(" · "))),
    entry.status && !["add","measure","undo"].includes(entry.kind) && h("small", {}, entry.status),
    collectionIcon("next"));
}

const activityDialog = $("activity-history"), activityBody = $("activity-body");
const historyState = {version:0, card:"", deleted:false, writing:false, scroll:0};
function collectionNote(id, message = "") {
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
  const add = (title, chosen, go) => {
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
  else activityBody.replaceChildren(tabs, loading);
  try {
    const page = await api("/api/activity" + (params && "?" + params));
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
    if (page.more) {
      const more = centerButton("Show older changes", () => {
        more.remove();
        activityList(page.items.at(-1).seq);
      });
      activityBody.append(more);
    }
    if (!before) activityBody.scrollTop = historyState.scroll;
  } catch (error) {
    loading.replaceChildren(error.message, centerButton("Retry", () => activityList(before)));
  }
}

function changeValue(item, key) {
  const value = item[key];
  if (!value) return "—";
  if (/^(player|brand|team|front_reading|back_reading)$/.test(item.field)) return nice(value);
  if (/^(price_psa[0-9]+|price_ungraded|value|price_dearest)$/.test(item.field)) return money(value);
  return value;
}

async function showChange(id) {
  const version = ++historyState.version;
  collectionNote("history-note");
  const back = centerButton("Back to list", () => activityList());
  activityBody.replaceChildren(back, centerText("Loading details…"));
  activityBody.scrollTop = 0;
  try {
    const event = await api("/api/activity?id=" + encodeURIComponent(id));
    if (version !== historyState.version || !activityDialog.open) return;
    const undo = event.kind === "delete" ? "Restore card" : "Undo change";
    const action = event.can_undo ? centerButton(undo, () => undoChange(event), "primary") :
      event.kind === "measure" && event.run_id ? centerButton("Review measurements", () => {
        activityDialog.close();
        openRun(event.run_id);
      }) : h("span", {className:"muted"}, event.status);
    activityBody.replaceChildren(h("div", {className:"change-top"}, back, action),
      h("h3", {}, event.title), centerText(centerTime(event.created) + " · " + cardsOf(event.count)));
    if (event.kind === "delete" && event.can_undo)
      activityBody.append(centerText("Restore both scans, the card details and its previous review decisions."));
    if (event.can_undo && event.count > 1)
      activityBody.append(centerText("Undo applies to all of these cards together."));
    if (event.status === "Newer changes")
      activityBody.append(centerText("Undo the later changes to these cards first."));
    for (const group of event.cards) {
      const card = state.cards.find(r => r.card_id === group.card_id);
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
    if (version === historyState.version) activityBody.replaceChildren(back, centerText(error.message));
  }
}

async function reverseChange(id) {
  const result = await api("/api/activity/undo", {id});
  lastSidesKey = lastLoupeKey = "";
  inspectCache = {};
  await refresh();
  if (selected && !cardEdits.has(selected)) fillDetail(true);
  return result;
}

async function undoChange(event) {
  if (historyState.writing) return;
  historyState.writing = true;
  $("activity-close").disabled = true;
  const controls = Array.from(activityBody.querySelectorAll("button"));
  for (const button of controls) button.disabled = true;
  collectionNote("history-note", "Restoring…");
  try {
    const result = await reverseChange(event.id);
    await activityList();
    collectionNote("history-note", result.restored ? "Restored " + result.card_id + " and its scans." : "Change undone.");
  } catch (error) {
    collectionNote("history-note", error.message);
    for (const button of controls) button.disabled = false;
    $("history-note").append(centerButton("Reload", () => activityList()));
  } finally {
    $("activity-close").disabled = historyState.writing = false;
  }
}

function offerUndo(text, id) {
  toast(text);
  if (!id) return;
  const button = centerButton("Undo", async () => {
    button.disabled = true;
    try {
      const result = await reverseChange(id);
      toast(result.restored ? "Card restored." : "Change undone.");
    } catch (error) { toast(error.message); }
  });
  $("toast").append(button);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").style.display = "none", 8500);
}

$("tool-activity").onclick = () => openActivity();
$("card-activity").onclick = () => openActivity(selected);
$("activity-close").onclick = () => activityDialog.close();
activityDialog.oncancel = event => { if (historyState.writing) event.preventDefault(); };
activityDialog.onclose = () => { ++historyState.version; };
