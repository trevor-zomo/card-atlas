let boxInitialized = false;
function render() {
  const cards = state.cards || [];
  $("library").textContent = state.library || "";
  const kept = cards.filter(card => !isRescan(card));
  renderSummary(kept);

  const batches = [...new Set(cards.map(card => card.batch).filter(Boolean))];
  $("batches").replaceChildren(...batches.map(batch => h("option", { value: batch })));
  if (!boxInitialized && !$("batch").value) {
    const saved = remember("batch", "").trim();
    $("batch").value = boxError(saved) ? batches.findLast(name => !boxError(name)) || "box01" : saved;
  }
  boxInitialized = true;
  fillBatchSelect("fbatch", batches, cards);
  fillBatchSelect("tbatch", batches, cards);
  const options = (field, starters) => [...new Set([...starters, ...cards.map(card => card[field]).filter(Boolean)])]
    .map(value => h("option", { value }));
  $("rarities").replaceChildren(...options("rarity", RARITIES));
  $("categories").replaceChildren(...options("category", CATEGORIES));

  renderIntake();
  renderReader();
  renderStale();

  const db = state.price_db || {};
  $("priceinfo").textContent = db.guide_rows
    ? `The library's price guide has ${db.guide_rows.toLocaleString()} prices across ${db.sets} ${db.sets === 1 ? "set" : "sets"} (${(db.psa8_rows || 0).toLocaleString()} with a PSA 8 price). Cards are looked up in it by themselves.`
    : "The library has no price guide yet. Import one below, or add sets on the Sets tab.";
  $("pricedbinfo").textContent = (db.checklist_rows ? `Indexed ${db.checklist_rows.toLocaleString()} checklist cards in prices.db.` : "No sets indexed in prices.db yet.")
    + (db.last_import ? ` Last import: ${db.last_import}.` : "")
    + (db.has_token ? " PRICECHARTING_TOKEN is set in the environment." : "");

  const validIds = new Set(cards.map(card => card.card_id));
  for (const id of [...selectedIds]) if (!validIds.has(id)) selectedIds.delete(id);

  renderHome();
  renderCenterEntry();
  renderFailedScans();
  renderAside();
  renderCloser();
  renderLastLoad();
  renderSets();
  renderGrid();
  if (selected) cards.some(card => card.card_id === selected) ? fillDetail(false) : closeDetail();
}

function renderSummary(kept) {
  const totals = state.totals || { cards: kept.length, value: "" };
  const priced = kept.filter(valued).length;
  $("summary").textContent = totals.cards ? cardsOf(totals.cards) + (priced ? " · " + money(totals.value) : "") : "No cards yet";
  $("summary").title = priced < totals.cards ? `${priced} of ${totals.cards} cards have a value` : "";
  const pills = [
    [kept.filter(toSetAside).length, () => "set aside", "alert", () => { showTab("scan"); $("aside").scrollIntoView({ block: "start" }); }],
    [kept.filter(c => c.triage === "submit").length, () => "PSA queue", "good", () => showCards("submit", "", "", "psa10")],
    [kept.filter(needsLook).length, count => count === 1 ? "needs review" : "need review", "warn", () => showCards("review")],
    [kept.filter(undecided).length, count => count === 1 ? "duplicate?" : "duplicates?", "warn", () => showCards("undecided")],
    [kept.filter(isUnread).length, () => "unread", "", () => showCards("unread")]
  ];
  $("stats").replaceChildren(...pills.filter(([count]) => count).map(([count, label, kind, onclick]) =>
    h("button", { className: "pill " + kind, onclick }, h("b", {}, String(count)), " " + label(count))));
}

// ---- Scan tab lists ----
function renderFailedScans() {
  const items = state.failed_scans || [];
  $("failedscans").hidden = !items.length;
  $("failedcount").textContent = items.length === 1 ? "1 saved load" : `${items.length} saved loads`;
  $("failedlist").replaceChildren(...items.map(item =>
    h("div", { className: "failrow" },
      h("div", { className: "grow" },
        h("b", {}, item.name),
        h("small", {}, [`${item.pages} ${item.pages === 1 ? "page" : "pages"}`, item.dpi && `${item.dpi} dpi`, item.batch && `box ${item.batch}`].filter(Boolean).join(" \u00b7 "))),
      h("button", { className: "small primary", onclick: () => run("/api/failed_scans/retry", {
        name: item.name, batch: item.batch || $("batch").value, check_before_add:state.scan_repairs ? true : undefined
      }) }, "Retry import"),
      h("button", { className: "small danger", onclick: event => {
        const btn = event.currentTarget;
        if (btn.dataset.confirm !== "1") {
          btn.dataset.confirm = "1"; btn.textContent = "Confirm discard";
          setTimeout(() => { btn.dataset.confirm = ""; btn.textContent = "Discard"; }, 4000);
          return;
        }
        api("/api/failed_scans/delete", { name: item.name }).then(() => { toast("Saved scan discarded"); return refresh(); }).catch(e => toast(e.message));
      } }, "Discard"))));
}

function renderAside() {
  const cards = (state.cards || []).filter(toSetAside).sort((a, b) => (b.scanned_at || "").localeCompare(a.scanned_at || "") || a.load_place - b.load_place);
  if (asideBefore !== null && cards.length > asideBefore) beep();
  asideBefore = cards.length;
  $("aside").hidden = !cards.length;
  $("asidecount").textContent = cards.length + (cards.length === 1 ? " card" : " cards");
  const asideIds = cards.map(card => card.card_id);
  const rows = [];
  cards.slice(0, 80).forEach((card, index) => {
    if (!index || loadOf(card) !== loadOf(cards[index - 1]))
      rows.push(h("div", { className: "asideload" }, `${card.batch} \u00b7 scanned ${scannedAt(card)} \u00b7 ${card.load_size} ${card.load_size === 1 ? "card" : "cards"}`));
    rows.push(h("div", { className: "asiderow" },
      h("div", { className: "place" }, h("b", {}, String(card.load_place || "?")), h("small", {}, "of " + card.load_size)),
      h("div", { className: "mini-wrap" }, card.front_file ? h("img", { className: "mini", loading: "lazy", alt: "", src: imageUrl(card, "front", 120) }) : null),
      h("div", {},
        h("a", { href: "#", onclick: event => { event.preventDefault(); openDetail(card.card_id, asideIds); } }, (nice(card.player) || card.card_id) + (card.card_number ? " #" + card.card_number : "")),
        h("div", { className: "why" }, card.set_aside),
        h("small", {}, [[card.year, nice(card.brand)].filter(Boolean).join(" "), card.load_size > 1 && `${card.load_size - card.load_place + 1} from the last`].filter(Boolean).join(" \u00b7 "))),
      h("button", { className: "small", onclick: () => keptApart([card], "yes") }, "Done")));
  });
  if (cards.length > 80) rows.push(h("div", { className: "asideload" }, `and ${cards.length - 80} more: see "To set aside" under Cards`));
  $("asidelist").replaceChildren(...rows);
}

// The closer-look list: the cards that grading could pay for and whose scans have not shown enough, the one
// that could earn most first, each with its box and its place in its stack so that it can be pulled
function renderCloser() {
  const cards = (state.cards || []).filter(closerLook).sort((a, b) => (couldEarn(b) || 0) - (couldEarn(a) || 0));
  $("closer").hidden = !cards.length;
  $("closercount").textContent = cards.length + (cards.length === 1 ? " card" : " cards");
  const ids = cards.map(card => card.card_id);
  const rows = cards.slice(0, 60).map(card => h("div", { className: "asiderow" },
    h("div", { className: "place" }, h("b", {}, String(card.load_place || "?")), h("small", {}, "of " + card.load_size)),
    h("div", { className: "mini-wrap" }, card.front_file ? h("img", { className: "mini", loading: "lazy", alt: "", src: imageUrl(card, "front", 120) }) : null),
    h("div", {},
      h("a", { href: "#", onclick: event => { event.preventDefault(); openDetail(card.card_id, ids); } }, (nice(card.player) || card.card_id) + (card.card_number ? " #" + card.card_number : "")),
      h("div", { className: "why" }, card.closer_look[0].toUpperCase() + card.closer_look.slice(1)),
      h("small", {}, [`${card.batch}, stack scanned ${scannedAt(card)}`, [card.year, nice(card.brand)].filter(Boolean).join(" "),
        card.load_size > 1 && `${card.load_size - card.load_place + 1} from the last`].filter(Boolean).join(" \u00b7 "))),
    h("div", { className: "gain" }, "+" + moneyShort(couldEarn(card)),
      h("small", {}, worthGrading(card) ? `as a PSA ${card.judged_grade}` : `only as a PSA ${card.long_grade}`))));
  if (cards.length > 60) rows.push(h("div", { className: "asideload" }, `and ${cards.length - 60} more: see "Closer look" under Cards`));
  $("closerlist").replaceChildren(...rows);
}

// An upload can share a box (and even a timestamp) with other imports. Use its own receipt.
async function openAdded(ids, openSingle = true) {
  const added = new Set(ids);
  if (state.cards.filter(card => added.has(card.card_id)).length !== added.size) {
    try { await refresh(); } catch (error) { toast(error.message); return; }
  }
  const cards = state.cards.filter(card => added.has(card.card_id));
  if (cards.some(awaitingMatch)) { openCenter("matches"); return; }
  const keptIds = new Set(cards.map(card => isRescan(card) && card.same_as ? card.same_as : card.card_id));
  const found = state.cards.filter(card => keptIds.has(card.card_id)).map(card => card.card_id);
  if (!found.length) { toast("These cards are no longer in the library."); return; }
  if (openSingle && found.length === 1) openDetail(found[0], found);
  else showCards("", "", "", "scan", {ids: new Set(found), label: "Recently added", added: true});
}

function renderLastLoad() {
  const newest = (state.cards || []).reduce((latest, card) => (card.scanned_at || "") > (latest ? latest.scanned_at || "" : "") ? card : latest, null);
  $("lastload").hidden = !newest;
  if (!newest) return;
  const cards = state.cards.filter(card => loadOf(card) === loadOf(newest)).sort((a, b) => a.load_place - b.load_place);
  const count = test => cards.filter(test).length;
  const unread = count(isUnread), look = count(needsLook);
  $("lastinfo").textContent = [`${newest.batch}`, `${cards.length} ${cards.length === 1 ? "card" : "cards"}`, `scanned ${scannedAt(newest)}`,
    unread ? `${unread} not read yet` : `${count(card => card.card_code)} identified`, look && `${look} to look at`].filter(Boolean).join(" \u00b7 ");
  const lastIds = cards.map(card => card.card_id);
  $("lastgrid").replaceChildren(...cards.slice(0, 18).map(card => tile(card, lastIds, false)));
  $("lastall").textContent = cards.length > 18 ? `See all ${cards.length} in Cards` : "Open in Cards";
  $("lastall").onclick = () => openAdded(lastIds, false);
}

async function keptApart(cards, value) {
  if (!cards.length) return;
  $("asidedone").disabled = true;
  try {
    if (cards.length === 1) {
      const updated = await api("/api/card/" + encodeURIComponent(cards[0].card_id), { kept_apart: value });
      replaceCard(updated);
    } else {
      await api("/api/kept_apart", { card_ids: cards.map(card => card.card_id), kept_apart: value });
      await refresh();
    }
  } catch (error) { toast(error.message); }
  finally { $("asidedone").disabled = false; }
}

// ---- Sets tab ----
function renderSets() {
  const title = set => `${set.year} ${set.brand.toLowerCase().replace(/(^|[\s-])[a-z]/g, letter => letter.toUpperCase())}`;
  $("sets").replaceChildren(...(state.sets || []).map(set => {
    const name = title(set);
    const doubles = Object.entries(set.doubles || {});
    const extraCopies = doubles.reduce((sum, [, count]) => sum + (count - 1), 0);
    const show = h("button", { onclick: () => showCards("", "", "", undefined, { year: set.year, brand: set.brand, name }) }, "Show my cards of this set");
    if (set.cards === "") return h("section", { className: "panel setrow" },
      h("div", { className: "name" }, h("b", {}, name), h("span", { className: "have" }, `${set.have} different ${set.have === 1 ? "card" : "cards"}`)),
      h("p", { style: "margin-top:8px" }, `${set.copies} ${set.copies === 1 ? "card" : "cards"} in all`
        + (extraCopies ? ` (${extraCopies} extra ${extraCopies === 1 ? "copy" : "copies"})` : "")
        + ". There is no checklist for this set yet, so what is missing is not known."),
      h("div", { className: "actions" }, show));
    const pct = set.cards > 0 ? 100 * set.have / set.cards : 0;
    const actions = [h("button", { className: "primary", onclick: () => showMissing(set, name) }, "What is missing"), show];
    if (set.unknown.length) actions.push(h("button", { onclick: () => showCards("", "", "", undefined, {
      year: set.year, brand: set.brand, name, ids: new Set(set.unknown), label: `${name} \u2014 unknown numbers`
    }) }, `Check ${set.unknown.length} unknown #`));
    if (doubles.length) actions.push(h("button", { onclick: () => showCards("", "", "", undefined, {
      year: set.year, brand: set.brand, name, numbers: new Set(doubles.map(([num]) => numberKey(num))), label: `${name} \u2014 extra copies`
    }) }, `Show ${doubles.length} doubled #`));
    return h("section", { className: "panel setrow" },
      h("div", { className: "name" }, h("b", {}, name), h("span", { className: "have" }, `${set.have} of ${set.cards} \u00b7 ${set.have ? Math.max(1, Math.floor(pct)) : 0}%`)),
      h("div", { className: "bar" }, h("i", { style: `width:${pct}%` })),
      h("div", { className: "muted" }, [`${set.missing.length} missing`, extraCopies > 0 && `${extraCopies} extra ${extraCopies === 1 ? "copy" : "copies"}`, `worth about ${money(set.value)}`,
        set.unknown.length && `${set.unknown.length} with a number not in the set`].filter(Boolean).join(" \u00b7 ")),
      h("div", { className: "actions" }, actions));
  }));
  if (!(state.sets || []).length) $("sets").replaceChildren(state.cards.length
    ? libraryPrompt("No sets identified yet", "Open a card and enter its year, maker and number. A checklist lets you see what’s missing.",
      "Review cards", () => showCards(""))
    : libraryPrompt("Track your sets", "Add and identify cards to see which sets you’ve started and what’s still missing."));
}
function showMissing(set, name) {
  $("missingtitle").textContent = `${name}: ${set.missing.length} of ${set.cards} cards are missing`;
  $("missinglist").textContent = set.missing.map(card => `#${card.card_number}  ${card.player}`).join("\n") || "Nothing: the set is complete.";
  $("missingcopy").onclick = () => navigator.clipboard.writeText($("missinglist").textContent).then(() => toast("Copied"), () => toast("Could not copy"));
  $("missingsave").onclick = () => {
    const csvCell = text => '"' + String(text ?? "").replaceAll('"', '""') + '"';
    const file = new Blob(["card_number,player\n" + set.missing.map(card => `${csvCell(card.card_number)},${csvCell(card.player)}`).join("\n") + "\n"], { type: "text/csv" });
    const slug = `${set.year}-${set.brand}`.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-|-$/g, "");
    const link = h("a", { href: URL.createObjectURL(file), download: `missing-${slug}.csv` });
    link.click(); URL.revokeObjectURL(link.href);
  };
  $("missing").showModal();
}

// ---- Cards gallery, table view & multi-select ----
function setDisplayMode(mode) {
  displayMode = mode === "table" ? "table" : "grid";
  store("viewmode", displayMode);
  for (const btn of document.querySelectorAll("#viewmode button"))
    btn.setAttribute("aria-pressed", String(btn.dataset.mode === displayMode));
  renderGrid();
}

function toggleSelectMode(force) {
  selectMode = typeof force === "boolean" ? force : !selectMode;
  if (!selectMode) {
    selectedIds.clear();
    lastSelectedId = null;
  }
  const btn = $("selecttoggle");
  if (btn) btn.setAttribute("aria-pressed", String(selectMode));
  renderGrid();
}

function toggleCardSelection(cardId, shiftKey) {
  const ids = view.map(c => c.card_id);
  if (shiftKey && lastSelectedId && ids.includes(lastSelectedId) && ids.includes(cardId)) {
    const a = ids.indexOf(lastSelectedId), b = ids.indexOf(cardId);
    const [lo, hi] = a <= b ? [a, b] : [b, a];
    const targetOn = !selectedIds.has(cardId);
    for (let i = lo; i <= hi; i++) targetOn ? selectedIds.add(ids[i]) : selectedIds.delete(ids[i]);
  } else {
    selectedIds.has(cardId) ? selectedIds.delete(cardId) : selectedIds.add(cardId);
  }
  lastSelectedId = cardId;
  if (selectedIds.size > 0 && !selectMode) {
    selectMode = true;
    const btn = $("selecttoggle");
    if (btn) btn.setAttribute("aria-pressed", "true");
  }
  renderGrid();
}

function renderSelectBar() {
  const bar = $("selectbar");
  if (!bar) return;
  const count = selectedIds.size;
  bar.hidden = count === 0;
  if (!count) return;
  const ids = [...selectedIds];
  const shownIds = view.slice(0, shown).map(c => c.card_id);
  const allShownSelected = shownIds.length > 0 && shownIds.every(id => selectedIds.has(id));

  const delBtn = h("button", {
    type: "button", className: "small danger",
    onclick: event => bulkDelete(event.currentTarget, ids)
  }, `Delete (${count})`);

  bar.replaceChildren(
    h("span", { className: "selectbar-count" }, `${count} selected`),
    h("div", { className: "selectbar-actions" },
      h("button", {
        type: "button", className: "small",
        onclick: () => {
          if (allShownSelected) shownIds.forEach(id => selectedIds.delete(id));
          else shownIds.forEach(id => selectedIds.add(id));
          renderGrid();
        }
      }, allShownSelected ? "Unselect shown" : `Select shown (${shownIds.length})`),
      h("button", { type: "button", className: "small primary", onclick: () => bulkTriage(ids, "submit") }, "PSA Submit"),
      h("button", { type: "button", className: "small gold", onclick: () => bulkTriage(ids, "evaluate") }, "Evaluate"),
      h("button", { type: "button", className: "small", onclick: () => bulkTriage(ids, "pass") }, "Pass"),
      h("button", { type: "button", className: "small ghost", onclick: () => bulkTriage(ids, "") }, "Clear triage"),
      h("button", { type: "button", className: "small", onclick: () => bulkAiGrade(ids) }, "AI Grade"),
      delBtn,
      h("button", {
        type: "button", className: "small ghost",
        onclick: () => toggleSelectMode(false)
      }, "Done")));
}

async function bulkTriage(ids, value) {
  if (!ids.length) return;
  try {
    const res = await api("/api/triage", { card_ids: ids, triage: value });
    toast(`${res.changed} card${res.changed === 1 ? "" : "s"} updated${value ? ": " + triageLabel(value) : " (triage cleared)"}`);
    await refreshAfterSave();
  } catch (error) { toast(error.message); }
}

async function bulkAiGrade(ids) {
  if (!ids.length) return;
  const started = await run("/api/ai_grade", { card_ids: ids });
  if (started) toast(`Queued AI grading for ${ids.length} selected card${ids.length === 1 ? "" : "s"}`);
}

const pendingDeletions = new WeakMap();
async function bulkDelete(btn, ids) {
  const proposal = pendingDeletions.get(btn);
  if (!proposal) {
    pendingDeletions.set(btn, freezeCards(ids));
    btn.textContent = `Confirm delete ${ids.length}?`;
    setTimeout(() => { pendingDeletions.delete(btn); btn.textContent = `Delete (${ids.length})`; }, 4500);
    return;
  }
  btn.disabled = true;
  pendingDeletions.delete(btn);
  try {
    const answer = await confirmCards("/api/cards/delete", proposal, [...selectedIds]);
    for (const id of proposal.card_ids) selectedIds.delete(id);
    if (selectedIds.size === 0) selectMode = false;
    $("selecttoggle").setAttribute("aria-pressed", String(selectMode));
    offerUndo("Deleted " + cardsOf(answer.deleted), answer.activity_id);
    await refreshAfterSave("Cards deleted");
  } catch (error) {
    await selectionError(error);
  } finally { btn.disabled = false; }
}

function renderFilterChips(pool) {
  const active = $("filter").value;
  $("filterchips").replaceChildren(...FILTER_CHIPS.map(chip => {
    const cnt = chip.key ? pool.filter(FILTER_TESTS[chip.key]).length : pool.length;
    return h("button", {
      type: "button",
      className: "fchip " + chip.tone,
      onclick: () => {
        $("filter").value = chip.key;
        shown = PAGE;
        renderGrid();
      }
    }, chip.label, cnt > 0 && h("span", { className: "fc-n" }, String(cnt)));
  }));
  // set aria-pressed accurately
  const buttons = $("filterchips").querySelectorAll("button");
  FILTER_CHIPS.forEach((chip, i) => buttons[i] && buttons[i].setAttribute("aria-pressed", String(active === chip.key)));
}

// Keep these in sync with pricedb.card_key and GuideSet so set totals match their drill-downs.
const makerKey = value => (value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
const numberKey = value => String(value || "").trim().replace(/^#+/, "").toUpperCase();

function renderGrid() {
  const words = $("search").value.toLowerCase().split(/\s+/).filter(word => word && word !== "#");
  const batch = $("fbatch").value, filter = $("filter").value;
  const hasCards = state.cards.length > 0;
  $("card-toolbar").hidden = $("filterchips").hidden = !hasCards;
  const filtersOn = Boolean(batch || filter || activeSet);
  $("filter-toggle").classList.toggle("active", filtersOn);
  $("filter-toggle").textContent = filtersOn ? "Filtered" : "Filters";
  const matchesSet = card => {
    if (!activeSet) return true;
    if (activeSet.ids) return activeSet.ids.has(card.card_id);
    const number = numberKey(card.card_number);
    if (!number || (card.year || "").trim() !== activeSet.year.trim() ||
        makerKey(card.brand) !== makerKey(activeSet.brand)) return false;
    return !activeSet.numbers || activeSet.numbers.has(number);
  };
  const matchesWord = (card, word) => word.startsWith("#")
    ? numberKey(card.card_number) === numberKey(word)
    : [card.card_id, card.card_code, card.card_number, card.player, card.player_position,
        card.team, card.brand, card.year, card.category, card.rarity, card.note, card.triage]
      .some(text => (text || "").toLowerCase().includes(word));
  const pool = state.cards.filter(card =>
    (!batch || card.batch === batch) && matchesSet(card) && words.every(word => matchesWord(card, word)));
  renderFilterChips(pool.filter(card => !isRescan(card)));
  const test = FILTER_TESTS[filter];
  view = pool.filter(card => (filter === "rescans" || !isRescan(card)) && (!test || test(card)));

  // what is selected is always among the cards that the filter lists: Delete, triage and AI Grade act on
  // the selection, and must not reach a card that another filter or search has taken out of sight
  if (selectedIds.size) {
    const listed = new Set(view.map(card => card.card_id));
    for (const id of [...selectedIds]) if (!listed.has(id)) selectedIds.delete(id);
    if (!listed.has(lastSelectedId)) lastSelectedId = null;
  }

  const grade = card => Number(card.own_grade || card.ai_grade || card.scan_grade || 0);
  // (a card without an expected gain goes last)
  const netOf = card => expectedNet(card) ?? -1e12;
  const gradeSource = card => card.own_grade ? 3 : card.ai_grade ? 2 : card.scan_grade ? 1 : 0;
  const gradeSub = card => card.own_grade ? Number(card.own_grade) : card.ai_grade ? Number(card.ai_expected || card.ai_grade) : Number(card.scan_grade || 0);
  const sorts = {
    newest: (a, b) => (b.scanned_at || "").localeCompare(a.scanned_at || "") || Number(a.position || 0) - Number(b.position || 0),
    value: (a, b) => worth(b) - worth(a),
    psa10: (a, b) => (gainTier(b) - gainTier(a)) || (gainScore(b) - gainScore(a)),
    net: (a, b) => netOf(b) - netOf(a),
    player: (a, b) => {
      if (!a.player && !b.player) return 0;
      if (!a.player) return 1;
      if (!b.player) return -1;
      return a.player.localeCompare(b.player);
    },
    year: (a, b) => (a.year || "9999").localeCompare(b.year || "9999"),
    grade: (a, b) => (grade(b) - grade(a)) || (gradeSource(b) - gradeSource(a)) || (gradeSub(b) - gradeSub(a)),
    ai_grade: (a, b) => Number(b.ai_expected || b.ai_grade || 0) - Number(a.ai_expected || a.ai_grade || 0),
    centering_best: (a, b) => {
      const ca = Number(a.centering_worst), cb = Number(b.centering_worst);
      if (!ca && !cb) return 0;
      if (!ca) return 1;
      if (!cb) return -1;
      return ca - cb;
    },
    centering: (a, b) => Number(b.centering_worst || 0) - Number(a.centering_worst || 0)
  };
  if (sorts[$("sort").value]) view.sort(sorts[$("sort").value]);

  const chips = [];
  if (activeSet) {
    chips.push(h("span", {className: "pill good"}, activeSet.added ? activeSet.label : "Set · " + (activeSet.label || activeSet.name)),
      h("button", {className: "small", onclick: () => { activeSet = null; renderGrid(); }},
        activeSet.added ? "Show all cards" : "Clear set filter"));
  }
  if (batch || filter || words.length) {
    if (batch) chips.push(h("span", {className: "pill mobile-filter"}, batch));
    if (filter) chips.push(h("span", {className: "pill mobile-filter"}, $("filter").selectedOptions[0].textContent));
    chips.push(h("button", {className: "small", onclick: () => showCards("")}, "Clear filters"));
  }
  $("setchip").hidden = !chips.length;
  $("setchip").replaceChildren(...chips);

  const totalPool = (state.cards || []).filter(card => filter === "rescans" ? isRescan(card) : !isRescan(card)).length;
  const unit = filter === "rescans" ? (totalPool === 1 ? "rescan" : "rescans") : (totalPool === 1 ? "card" : "cards");
  const value = view.reduce((sum, card) => sum + worth(card), 0);
  $("count").textContent = (view.length === totalPool ? `${totalPool} ${unit}` : `${view.length} of ${totalPool} ${unit}`) + (value ? ` \u00b7 ${money(value)}` : "");

  // the cards that are marked to be sent in, of every box: what they cost and what they come back as
  const sub = state.submission || { cards: 0 };
  $("submitbar").hidden = filter !== "submit" || !sub.cards;
  if (!$("submitbar").hidden) {
    $("submitbar").replaceChildren(
      h("b", {}, `${sub.cards} ${sub.cards === 1 ? "card" : "cards"} to send in for grading`),
      ` \u00b7 fees ${money(sub.fees)} \u00b7 ungraded ${money(sub.raw_value)} \u00b7 graded, as each is judged, ${money(sub.graded_value)} \u00b7 `,
      h("b", {}, `${amount(sub.net) < 0 ? "loses" : "earns"} ${money(Math.abs(amount(sub.net)))}`), " ",
      h("a", { className: "btn primary small", href: "/api/submission.csv", download: "psa-submission.csv" }, "Export PSA CSV"));
  }

  $("bulk").hidden = filter !== "undecided" || !view.length;
  if (!$("bulk").hidden) $("bulk").replaceChildren(
    `${view.length} card(s) look like an earlier card. If this was one stack that went through twice, decide them all at once: `,
    h("button", { className: "small", onclick: () => askAll("rescan") }, "All are rescans"), " ",
    h("button", { className: "small", onclick: () => askAll("copy") }, "All are other copies"));

  const viewIds = view.map(card => card.card_id);
  const slice = view.slice(0, shown);
  renderSelectBar();

  for (const btn of document.querySelectorAll("#viewmode button"))
    btn.setAttribute("aria-pressed", String(btn.dataset.mode === displayMode));

  // (the view that is not shown is emptied too: its tiles or rows would go stale behind the other)
  if (displayMode === "table") {
    $("grid").hidden = true;
    $("grid").replaceChildren();
    $("tablewrap").hidden = view.length === 0;
    renderTable(slice, viewIds);
  } else {
    $("tablewrap").hidden = true;
    $("tablewrap").replaceChildren();
    $("grid").hidden = view.length === 0;
    $("grid").classList.toggle("selecting", selectMode || selectedIds.size > 0);
    $("grid").replaceChildren(...slice.map(card => tile(card, viewIds, true)));
  }

  $("more").style.display = view.length > shown ? "inline-flex" : "none";
  $("empty").hidden = view.length > 0;
  if (!view.length) {
    const hints = {
      submit: "Your PSA queue is empty. Open a card and choose PSA queue to put it on your shortlist.",
      aside: "There are no cards to set aside right now.",
      attention: "All caught up. No scans or possible duplicates need your attention.",
      worth: "No cards meet your grading gain target. You can adjust it under Grading rules in Tools.",
      review: "No scans need review right now.",
      undecided: "There are no possible duplicates to check.",
      closer: "No cards need a closer look right now."
    };
    const hint = (!batch && !activeSet && !words.length && hints[filter]) || "No matching cards. Try another search or clear the filters.";
    $("empty").replaceChildren(...(hasCards
      ? [h("p", {}, hint), h("button", {onclick: () => showCards("")}, "Show all cards")]
      : [libraryPrompt("Your library is empty", "Add a card to see its scans, record your own grade and track its value.", "Add your first card")]));
  }
}

function renderTable(slice, viewIds) {
  const wrap = $("tablewrap");
  if (!wrap) return;
  const curSort = $("sort").value;
  const sortHdr = (label, key) => h("button", {
    type: "button", className: "sort-hdr",
    onclick: () => { $("sort").value = key; renderGrid(); }
  }, label, curSort === key ? " \u25be" : "");

  const allChecked = slice.length > 0 && slice.every(c => selectedIds.has(c.card_id));
  const headCheck = h("input", {
    type: "checkbox", checked: allChecked, ariaLabel: "Select all shown cards",
    onchange: () => {
      if (allChecked) slice.forEach(c => selectedIds.delete(c.card_id));
      else slice.forEach(c => selectedIds.add(c.card_id));
      renderGrid();
    }
  });

  const thead = h("thead", {},
    h("tr", {},
      h("th", { style: "width:34px" }, headCheck),
      h("th", {}, sortHdr("Card", "player")),
      h("th", {}, sortHdr("Grade", "grade")),
      h("th", {}, sortHdr("Centering", "centering_best")),
      h("th", { className: "tbl-num" }, sortHdr("Raw", "value")),
      h("th", { className: "tbl-num" }, "PSA 9 / 10"),
      h("th", { className: "tbl-num" }, sortHdr("Est. Net", "net")),
      h("th", {}, "Triage")));

  const tbody = h("tbody", {}, ...slice.map(card => {
    const isSel = selectedIds.has(card.card_id);
    const cb = h("input", {
      type: "checkbox", checked: isSel, ariaLabel: "Select " + (nice(card.player) || card.card_id),
      onclick: event => { event.stopPropagation(); toggleCardSelection(card.card_id, event.shiftKey); }
    });

    const review = card.grade_review;
    const gradeCell = card.own_grade
      ? h("span", { className: "badge gold" }, `My ${card.own_grade}`)
      : card.ai_grade
        ? h("span", { className: "badge " + (review?.level === "low" ? "warn" : Number(card.ai_grade) >= 9 ? "emerald" : "") },
            `AI ${card.ai_grade}` + (card.ai_expected ? ` (${Number(card.ai_expected).toFixed(1)})` : ""))
        : card.scan_grade
          ? h("span", { className: "badge", title: "Scan ceiling" }, estimate(card))
          : h("span", { className: "muted" }, "\u2014");

    const centringText = card.centering_left_right || card.centering_top_bottom
      ? [card.centering_left_right, card.centering_top_bottom].filter(Boolean).join(" \u00b7 ")
      : "\u2014";

    const raw = worth(card);
    const p9 = amount(card.price_psa9), p10 = amount(card.price_psa10);
    const psaText = (p9 || p10)
      ? `${p9 ? moneyShort(p9) : "\u2014"} / ${p10 ? moneyShort(p10) : "\u2014"}`
      : "\u2014";

    const net = expectedNet(card);
    const netEl = net !== null
      ? h("span", { className: net >= 0 ? "tbl-pos" : "tbl-neg" }, `${net >= 0 ? "+" : "-"}${moneyShort(Math.abs(net))}`)
      : h("span", { className: "muted" }, "\u2014");

    const curTriage = card.triage || "";
    const triageMini = (val, label) => {
      const b = h("button", {
        type: "button", className: "t-" + val,
        onclick: event => {
          event.stopPropagation();
          setTriage(card.card_id, curTriage === val ? "" : val);
        }
      }, label);
      b.setAttribute("aria-pressed", String(curTriage === val));
      return b;
    };

    return h("tr", {
      className: isSel ? "selected" : "",
      onclick: () => openDetail(card.card_id, viewIds)
    },
    h("td", { onclick: event => event.stopPropagation() }, cb),
    h("td", {},
      h("div", { className: "tbl-card" },
        card.front_file ? h("img", { className: "tbl-thumb", loading: "lazy", alt: "", src: imageUrl(card, "front", 120) }) : null,
        h("div", {},
          h("button", { type: "button", className: "tbl-title" }, nice(card.player) || card.card_id),
          h("div", { className: "tbl-sub" }, [card.year, nice(card.brand), card.card_number && "#" + card.card_number, card.batch].filter(Boolean).join(" \u00b7 "))))),
    h("td", {}, gradeCell, review && !card.own_grade
      ? h("span", { className: "grade-hint " + review.level, title: review.advice },
          review.edge_status === "sensitive" ? "Check edges" : review.level === "unrated"
            ? "Unrated" : nice(review.level) + " confidence") : null),
    h("td", { className: "muted" }, centringText),
    h("td", { className: "tbl-num" }, raw > 0 ? moneyShort(raw) : "\u2014"),
    h("td", { className: "tbl-num muted" }, psaText),
    h("td", { className: "tbl-num" }, netEl),
    h("td", { onclick: event => event.stopPropagation() },
      h("div", { className: "tbl-triage" },
        triageMini("evaluate", "Eval"),
        triageMini("submit", "PSA"),
        triageMini("pass", "Pass"))));
  }));

  wrap.replaceChildren(h("table", { className: "cards-table" }, thead, tbody));
}

// A tile of the gallery: the card on a clean stage, its grade at the top right, and at most two badges
function tile(card, listIds, selectable = true) {
  const review = card.grade_review;
  const floatGrade = card.own_grade
    ? h("span", { className: "float-grade mine", title: "My grade: " + card.own_grade }, "My " + card.own_grade)
    : card.ai_grade
      ? h("span", {
          className: "float-grade ai" + (Number(card.ai_grade) >= 9 ? " top" : ""),
          title: `AI grade: PSA ${card.ai_grade} (${card.ai_expected || card.ai_grade} expected)`
        }, `AI ${card.ai_grade}`)
      : card.scan_grade
        ? h("span", { className: "float-grade" + (Number(card.scan_grade) >= 9 ? " top" : ""), title: [scanLimits(card), cornersSeen(card)].filter(Boolean).join(" \u00b7 ") }, "Scan " + estimate(card))
        : null;

  if (floatGrade && !card.own_grade && review) {
    floatGrade.classList.toggle("caution", review.level === "low");
    floatGrade.title += " · " + nice(review.level) + " confidence. " + review.advice;
  }
  let floatLeft = null;
  if (card.triage === "submit") floatLeft = h("span", { className: "float-tag emerald", title: "PSA Submit Queue" }, "PSA");
  else if (review?.edge_status === "sensitive" || review?.conflict)
    floatLeft = h("span", { className: "float-tag amber", title: review.warnings.join(" ") },
      review.edge_status === "sensitive" ? "Check edges" : "Check grade");
  else if (closerLook(card)) floatLeft = h("span", { className: "float-tag amber", title: "Closer look: " + card.closer_look }, "Look closer");

  // at most two badges: what most needs saying (no redundant PSA label if floatLeft already shows PSA), and value
  const badges = [];
  const net = expectedNet(card);
  if (toSetAside(card)) badges.push(h("span", { className: "badge alert", title: card.set_aside }, "Set aside"));
  else if (card.ai_ev && card.ai_ev.expected_net > 0) badges.push(h("span", { className: "badge emerald", title: `AI expected gain after fee: +${money(card.ai_ev.expected_net)}` }, `+${moneyShort(card.ai_ev.expected_net)} EV`));
  else if (worthGrading(card)) badges.push(h("span", { className: "badge gold", title: `Judged PSA ${card.judged_grade} (${money(parseFloat(card.judged_price))})` }, `+${moneyShort(gain(card))} grade`));
  else if (card.triage === "evaluate") badges.push(h("span", { className: "badge gold" }, "Evaluate"));
  else if (undecided(card)) badges.push(h("span", { className: "badge warn", title: "Looks like " + card.same_as }, "Duplicate?"));
  else if (needsLook(card)) badges.push(h("span", { className: "badge warn", title: card.note || card.identify_note }, "Needs review"));
  else if (watched(card)) badges.push(h("span", { className: "badge alert", title: watched(card) }, "Watchlist"));
  else if (longShot(card)) badges.push(h("span", { className: "badge", title: `Pays only as PSA ${card.long_grade}` }, `Needs PSA ${card.long_grade}`));
  else if (net !== null && net > 0) badges.push(h("span", { className: "badge emerald" }, `+${moneyShort(net)} net`));

  const raw = worth(card);
  const up = gradedPrice(card);
  if (raw > 0) badges.push(h("span", { className: "badge value", title: card.value ? "My value" : "Ungraded price" }, moneyShort(raw)));
  else if (up) badges.push(h("span", { className: "badge value", title: `PSA ${up.grade} price` }, `PSA ${up.grade} ${moneyShort(up.price)}`));

  const isSel = selectable && selectedIds.has(card.card_id);
  const cardBtn = h("button", {
    className: "card",
    type: "button",
    onclick: event => {
      if (selectable && (selectMode || event.metaKey || event.ctrlKey || event.shiftKey)) {
        event.preventDefault();
        toggleCardSelection(card.card_id, event.shiftKey);
        return;
      }
      openDetail(card.card_id, listIds);
    }
  },
  h("div", { className: "thumb-stage" },
    card.front_file ? h("img", { className: "thumb", loading: "lazy", alt: "", src: imageUrl(card, "front", 380) }) : h("span", { className: "no-art" }, "No scan"),
    floatLeft,
    floatGrade),
  h("div", { className: "info" },
    h("div", { className: "name" }, nice(card.player) || (isUnread(card) && state.settings?.auto ? "Awaiting ID" : "Unidentified card")),
    h("div", { className: "sub" }, [card.year, nice(card.brand), card.card_number && "#" + card.card_number].filter(Boolean).join(" ") || card.card_id),
    h("div", { className: "badges" }, badges.slice(0, 2))));

  cardBtn.dataset.cardId = card.card_id;
  if (!selectable) return cardBtn;
  const check = h("label", {
    className: "card-check",
    title: "Select card (Shift-click for range)",
    onclick: event => event.stopPropagation()
  }, h("input", {
    type: "checkbox", checked: isSel, ariaLabel: "Select " + (nice(card.player) || card.card_id),
    onclick: event => { event.stopPropagation(); toggleCardSelection(card.card_id, event.shiftKey); }
  }));
  return h("div", { className: "card-wrap" + (isSel ? " selected" : "") }, check, cardBtn);
}

// ---- the card drawer ----
