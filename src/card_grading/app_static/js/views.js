function render() {
  const cards = state.cards || [];
  $("library").textContent = state.library || "";
  const kept = cards.filter(card => !isRescan(card));
  renderSummary(kept);

  const batches = [...new Set(cards.map(card => card.batch).filter(Boolean))];
  $("batches").replaceChildren(...batches.map(batch => h("option", { value: batch })));
  if (!$("batch").value) $("batch").value = remember("batch", "") || batches[batches.length - 1] || "box01";
  fillBatchSelect("fbatch", batches, cards);
  fillBatchSelect("tbatch", batches, cards);
  const options = (field, starters) => [...new Set([...starters, ...cards.map(card => card[field]).filter(Boolean)])]
    .map(value => h("option", { value }));
  $("rarities").replaceChildren(...options("rarity", RARITIES));
  $("categories").replaceChildren(...options("category", CATEGORIES));

  $("noscanner").hidden = !!state.scanner;
  updateScanMode();
  renderReader();
  renderStale();

  const db = state.price_db || {};
  $("priceinfo").textContent = db.guide_rows
    ? `The library's price guide has ${db.guide_rows.toLocaleString()} prices across ${db.sets} ${db.sets === 1 ? "set" : "sets"} (${(db.psa8_rows || 0).toLocaleString()} with a PSA 8 price). Cards are looked up in it by themselves.`
    : "The library has no price guide yet. Import one below, or add sets on the Sets tab.";
  $("pricedbinfo").textContent = (db.checklist_rows ? `Indexed ${db.checklist_rows.toLocaleString()} checklist cards in prices.db.` : "No sets indexed in prices.db yet.")
    + (db.last_import ? ` Last import: ${db.last_import}.` : "")
    + (db.has_token ? " PRICECHARTING_TOKEN is set in the environment." : "");

  renderFailedScans();
  renderAside();
  renderCloser();
  renderLastLoad();
  $("welcome").hidden = cards.length > 0;
  renderSets();
  renderGrid();
  if (selected) cards.some(card => card.card_id === selected) ? fillDetail(false) : closeDetail();
}

function renderSummary(kept) {
  const totals = state.totals || { cards: kept.length, value: "" };
  $("summary").textContent = totals.cards ? `${totals.cards.toLocaleString()} ${totals.cards === 1 ? "card" : "cards"} \u00b7 ${money(totals.value)}` : "No cards yet";
  const pills = [
    [kept.filter(toSetAside).length, () => "set aside", "alert", () => { showTab("scan"); $("aside").scrollIntoView({ block: "start" }); }],
    [kept.filter(c => c.triage === "submit").length, () => "PSA queue", "good", () => showCards("submit", "", "", "psa10")],
    [state.cards.filter(needsLook).length, count => count === 1 ? "needs look" : "need look", "warn", () => showCards("review")],
    [state.cards.filter(undecided).length, count => count === 1 ? "duplicate?" : "duplicates?", "warn", () => showCards("undecided")],
    [state.cards.filter(isUnread).length, () => "unread", "", () => showCards("unread")]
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
        name: item.name, batch: item.batch || $("batch").value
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
  $("lastgrid").replaceChildren(...cards.slice(0, 18).map(card => tile(card, lastIds)));
  $("lastall").textContent = cards.length > 18 ? `See all ${cards.length} in Cards` : "Open in Cards";
  $("lastall").onclick = () => showCards("", "", newest.batch, "newest");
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
      year: set.year, brand: set.brand, name, numbers: new Set(doubles.map(([num]) => num.toUpperCase())), label: `${name} \u2014 extra copies`
    }) }, `Show ${doubles.length} doubled #`));
    return h("section", { className: "panel setrow" },
      h("div", { className: "name" }, h("b", {}, name), h("span", { className: "have" }, `${set.have} of ${set.cards} \u00b7 ${set.have ? Math.max(1, Math.floor(pct)) : 0}%`)),
      h("div", { className: "bar" }, h("i", { style: `width:${pct}%` })),
      h("div", { className: "muted" }, [`${set.missing.length} missing`, extraCopies > 0 && `${extraCopies} extra ${extraCopies === 1 ? "copy" : "copies"}`, `worth about ${money(set.value)}`,
        set.unknown.length && `${set.unknown.length} with a number not in the set`].filter(Boolean).join(" \u00b7 ")),
      h("div", { className: "actions" }, actions));
  }));
  if (!(state.sets || []).length) $("sets").replaceChildren(h("section", { className: "panel" }, h("h2", {}, "Sets"),
    h("p", {}, "Once cards are scanned and read, this shows how much of each set you have and which cards are still missing.")));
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

// ---- Cards gallery ----
function renderFilterChips(batch) {
  const pool = (state.cards || []).filter(c => !isRescan(c) && (!batch || c.batch === batch));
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

function renderGrid() {
  const words = $("search").value.toLowerCase().split(/\s+/).filter(Boolean).map(word => word.startsWith("#") ? word.slice(1) : word).filter(Boolean);
  const batch = $("fbatch").value, filter = $("filter").value;
  renderFilterChips(batch);

  const matchesSet = card => {
    if (!activeSet) return true;
    if (activeSet.ids) return activeSet.ids.has(card.card_id);
    if (card.year !== activeSet.year || (card.brand || "").toUpperCase() !== activeSet.brand.toUpperCase()) return false;
    if (activeSet.numbers) return activeSet.numbers.has((card.card_number || "").toUpperCase());
    return true;
  };
  const test = FILTER_TESTS[filter];
  view = (state.cards || []).filter(card =>
    (filter === "rescans" || !isRescan(card))
    && (!batch || card.batch === batch)
    && (!filter || (test ? test(card) : true))
    && matchesSet(card)
    && words.every(word => [
      card.card_id, card.card_code, card.card_number, card.player, card.player_position,
      card.team, card.brand, card.year, card.category, card.rarity, card.note,
      card.triage
    ].some(text => (text || "").toLowerCase().includes(word))));

  const grade = card => Number(card.own_grade || card.ai_grade || card.scan_grade || 0);
  const gradeSource = card => card.own_grade ? 3 : card.ai_grade ? 2 : card.scan_grade ? 1 : 0;
  const gradeSub = card => card.own_grade ? Number(card.own_grade) : card.ai_grade ? Number(card.ai_expected || card.ai_grade) : Number(card.scan_grade || 0);
  const sorts = {
    newest: (a, b) => (b.scanned_at || "").localeCompare(a.scanned_at || "") || Number(a.position || 0) - Number(b.position || 0),
    value: (a, b) => worth(b) - worth(a),
    psa10: (a, b) => (gainTier(b) - gainTier(a)) || (gainScore(b) - gainScore(a)),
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

  $("setchip").hidden = !activeSet;
  if (activeSet) $("setchip").replaceChildren(
    h("span", { className: "pill good" }, "Set: " + (activeSet.label || activeSet.name)),
    h("button", { className: "small", onclick: () => { activeSet = null; renderGrid(); } }, "Clear set filter"));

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
  $("grid").replaceChildren(...view.slice(0, shown).map(card => tile(card, viewIds)));
  $("more").style.display = view.length > shown ? "inline-flex" : "none";
  $("empty").hidden = view.length > 0;
  $("empty").replaceChildren(...((state.cards || []).length
    ? ["No card matches. ", h("button", { onclick: () => showCards("") }, "Show all cards")]
    : ["No cards yet.", h("button", { className: "primary", onclick: () => showTab("scan") }, "Scan a stack")]));
}

// A tile of the gallery: the card on a dark stage, its grade at the top right, and at most two badges
function tile(card, listIds) {
  const floatGrade = card.own_grade
    ? h("span", { className: "float-grade mine", title: "My grade: " + card.own_grade }, "My " + card.own_grade)
    : card.ai_grade
      ? h("span", {
          className: "float-grade ai" + (Number(card.ai_grade) >= 9 ? " top" : ""),
          title: `AI grade: PSA ${card.ai_grade} (${card.ai_expected || card.ai_grade} expected)`
        }, `AI ${card.ai_grade}`)
      : card.scan_grade
        ? h("span", { className: "float-grade" + (Number(card.scan_grade) >= 9 ? " top" : ""), title: [scanLimits(card), cornersSeen(card)].filter(Boolean).join(" \u00b7 ") }, estimate(card))
        : null;

  let floatLeft = null;
  if (card.triage === "submit") floatLeft = h("span", { className: "float-tag emerald", title: "PSA Submit Queue" }, "PSA");
  else if (closerLook(card)) floatLeft = h("span", { className: "float-tag amber", title: "Closer look: " + card.closer_look }, "Look closer");

  // at most two badges: what most needs saying about the card, and what it is worth
  const badges = [];
  if (toSetAside(card)) badges.push(h("span", { className: "badge alert", title: card.set_aside }, "Set aside"));
  else if (card.triage === "submit") badges.push(h("span", { className: "badge emerald" }, "PSA Submit"));
  else if (worthGrading(card)) badges.push(h("span", { className: "badge gold", title: `Judged PSA ${card.judged_grade} (${money(parseFloat(card.judged_price))})` }, `+${moneyShort(gain(card))} grade`));
  else if (card.triage === "evaluate") badges.push(h("span", { className: "badge gold" }, "Evaluate"));
  else if (undecided(card)) badges.push(h("span", { className: "badge warn", title: "Looks like " + card.same_as }, "Duplicate?"));
  else if (needsLook(card)) badges.push(h("span", { className: "badge warn", title: card.note || card.identify_note }, "Needs look"));
  else if (watched(card)) badges.push(h("span", { className: "badge alert", title: watched(card) }, "Watchlist"));
  else if (longShot(card)) badges.push(h("span", { className: "badge", title: `Pays only as PSA ${card.long_grade}` }, `PSA ${card.long_grade} play`));

  const raw = worth(card);
  const up = gradedPrice(card);
  if (raw > 0) badges.push(h("span", { className: "badge value", title: card.value ? "My value" : "Ungraded price" }, moneyShort(raw)));
  else if (up) badges.push(h("span", { className: "badge value", title: `PSA ${up.grade} price` }, `PSA ${up.grade} ${moneyShort(up.price)}`));

  return h("button", { className: "card", onclick: () => openDetail(card.card_id, listIds) },
    h("div", { className: "thumb-stage" },
      card.front_file ? h("img", { className: "thumb", loading: "lazy", alt: "", src: imageUrl(card, "front", 380) }) : h("span", { className: "no-art" }, "No scan"),
      floatLeft,
      floatGrade),
    h("div", { className: "info" },
      h("div", { className: "name" }, nice(card.player) || card.card_id),
      h("div", { className: "sub" }, [card.year, nice(card.brand), card.card_number && "#" + card.card_number].filter(Boolean).join(" ") || card.card_id),
      h("div", { className: "badges" }, badges.slice(0, 2))));
}

// ---- the card drawer ----
