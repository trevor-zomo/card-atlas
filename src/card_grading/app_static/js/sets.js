// Use the inventory's canonical maker and number rules in Home, Sets and Cards.
const makerKey = value => (value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
const numberKey = value => String(value || "").trim().replace(/^#+/, "").toUpperCase();
function setTitle(set) {
  const label = nice(set.brand)
    .replace(/\b(Nba|Nhl|Nfl|Mlb|Usfl|Ud|Sp|Spx\d+)\b/g, word => word.toUpperCase())
    .replace(/\bSpx\b/g, "SPx").replace(/\bSkybox\b/g, "SkyBox").replace("Be A Player", "Be a Player");
  return (set.year + " " + label).trim();
}
const setProgress = set => set.cards > 0 ? set.have / set.cards : -1;
const setPercent = set => set.cards && set.have ? Math.min(100, Math.max(1, Math.floor(setProgress(set) * 100))) : 0;

function browseSets(sets, search = "", order = "owned") {
  const words = search.toLowerCase().split(/\s+/).map(makerKey).filter(Boolean);
  const byYear = (a, b) => setTitle(a).localeCompare(setTitle(b));
  const compare = {
    year:byYear,
    progress:(a, b) => setProgress(b) - setProgress(a),
    value:(a, b) => Number(b.value || 0) - Number(a.value || 0)
  }[order];
  return sets.filter(set => {
    const key = makerKey(set.year + set.brand);
    return words.every(word => key.includes(word));
  }).sort((a, b) => (compare && compare(a, b)) || b.have - a.have || byYear(a, b));
}

function setPanel(set) {
  const name = setTitle(set), known = !!set.cards, percent = setPercent(set);
  const doubles = Object.entries(set.doubles || {});
  const extra = doubles.reduce((sum, [, count]) => sum + count - 1, 0);
  const unknown = set.unknown || [];
  const filter = {year:set.year, brand:set.brand, name};
  const show = (label, subset) => h("button", {type:"button",
    onclick:() => showCards("", "", "", undefined, {...filter, ...subset})}, label);
  const actions = [show("Cards")];
  if (set.missing?.length) actions.push(h("button", {type:"button", className:"set-missing",
    onclick:() => showMissing(set)}, "Missing"));
  if (extra) actions.push(show("Duplicates", {
    numbers:new Set(doubles.map(([num]) => numberKey(num))), label:name + " · duplicates"
  }));
  if (unknown.length) actions.push(show("Check numbers", {
    ids:new Set(unknown), label:name + " · unknown numbers"
  }));
  const stats = [
    known ? (set.missing.length ? set.missing.length.toLocaleString() + " missing" : "Complete") : "No checklist yet",
    extra && extra.toLocaleString() + (extra === 1 ? " extra copy" : " extra copies"),
    unknown.length && unknown.length + " outside checklist",
    Number(set.value) > 0 && money(set.value)
  ];
  return h("section", {className:"panel setrow"},
    h("div", {className:"name"}, h("b", {}, name), h("span", {className:"have"},
      known ? set.have.toLocaleString() + " of " + set.cards.toLocaleString() + " · " + percent + "%" : cardsOf(set.have))),
    known && h("div", {className:"bar"}, h("i", {style:"width:" + percent + "%"})),
    h("div", {className:"muted"}, stats.filter(Boolean).join(" · ")),
    h("div", {className:"actions"}, actions));
}

function renderSets() {
  const all = state.sets || [];
  $("set-tools").hidden = !all.length;
  if (!all.length) {
    $("sets").replaceChildren(state.cards.length
      ? libraryPrompt("No sets identified yet", "Open a card and enter its year, maker and number. A checklist lets you see what’s missing.",
        "Review cards", () => showCards(""))
      : libraryPrompt("Track your sets", "Add and identify cards to see which sets you’ve started and what’s still missing."));
    return;
  }
  const sets = browseSets(all, $("set-search").value, $("set-order").value);
  $("set-count").textContent = (sets.length === all.length ? "" : sets.length + " of ") +
    all.length + (all.length === 1 ? " set" : " sets");
  $("sets").replaceChildren(...sets.map(setPanel));
  if (!sets.length) $("sets").append(libraryPrompt("No matching sets", "Try a different year or maker.",
    "Clear search", () => { $("set-search").value = ""; renderSets(); $("set-search").focus(); }));
}

function missingCards(set, search) {
  const words = search.trim().toLowerCase().split(/\s+/).filter(word => word && word !== "#");
  return set.missing.filter(card => words.every(word => word.startsWith("#")
    ? numberKey(word) === numberKey(card.card_number)
    : (card.card_number + " " + card.player).toLowerCase().includes(word)));
}

// The guide includes sets with no holdings. Never add these to the collection totals.
function guideTitle(set) {
  const season = / (BASKETBALL|HOCKEY)$/i.test(set.brand) && /^\d{4}$/.test(set.year);
  const year = season ? set.year + "–" + String(Number(set.year) + 1).slice(-2) : set.year;
  const sport = / (BASEBALL|BASKETBALL|FOOTBALL|HOCKEY)$/i.test(set.brand) ? "" : " Baseball";
  return setTitle({...set, year}) + sport;
}

function guideTerm(set, word) {
  if (["fleerupdate", "collectorschoiceupdate"].includes(makerKey(set.brand)) && /^#?u-?\d{1,3}$/.test(word))
    return word.replace(/^#?u-?/, "#u-");
  if (set.year !== "1981" || !["toppsbasketball", "toppshockey"].includes(makerKey(set.brand))) return word;
  const match = word.replaceAll("-", "").replace("mw", "m").match(/^#?(?:([emw])(\d{2,3})|(\d{2,3})([emw]))$/);
  if (!match) return word;
  const region = match[1] || match[4], number = Number(match[2] || match[3]);
  return number >= 67 && number <= (region === "m" ? 110 : 132) ? "#" + region + number : word;
}

function guideNumbers(cards, number) {
  // A checklist can file two printed #57s as 57A and 57B.
  // Never make an exact number expand into an unrelated parallel or region.
  const exact = [], shared = [];
  const numeric = /^\d+$/.test(number);
  const a = number + "A", b = number + "B", c = number + "C";
  for (const card of cards) {
    const key = numberKey(card.number);
    if (key === number) exact.push(card);
    else if (numeric && (key === a || key === b || key === c)) shared.push(card);
  }
  if (exact.length || shared.length < 2) return exact;
  const keys = new Set(shared.map(card => numberKey(card.number)));
  return keys.has(a) && keys.has(b) ? shared : [];
}

function browseGuide(sets, search, selected = null) {
  const words = search.toLowerCase().split(/\s+/).filter(word => word && word !== "#");
  if (!selected && !words.length && sets.length) return {index:true, rows:sets};
  const needsTitle = !selected && words.some(word => !word.startsWith("#"));
  const groups = (selected ? [selected] : sets).map(set => {
    const key = needsTitle ? makerKey(guideTitle(set)) + (makerKey(set.brand).startsWith("opeechee") ? "opc" : "") : "";
    const terms = words.filter(word => !needsTitle || word.startsWith("#") || !key.includes(makerKey(word)))
      .map(word => guideTerm(set, word));
    return {set, terms};
  });
  // A year, sport or maker opens the set index. A player or printed number searches across it.
  const index = groups.filter(group => !group.terms.length);
  if (!selected && index.length) return {index:true, rows:index.map(group => group.set)};
  const rows = [];
  for (const {set, terms} of groups) {
    const numbers = new Set(terms.filter(word => word.startsWith("#")).map(numberKey));
    if (numbers.size > 1) continue;
    const names = terms.filter(word => !word.startsWith("#"));
    const cards = numbers.size ? guideNumbers(set.cards, [...numbers][0]) : set.cards;
    for (const card of cards) {
      const title = names.length ? (card.number + " " + card.player).toLowerCase() : "";
      if (names.every(word => title.includes(word))) rows.push({set, card});
    }
  }
  return {index:false, rows};
}

function guidePrice(card, grade) {
  const price = h("span", {className:"guide-price"}, card[grade] ? money(card[grade]) : "—");
  if (grade === "ungraded" && card.ungraded && card.ask_condition) {
    price.append(h("span", {className:"muted", title:"Sportlots asking price"}, card.ask_condition + " ask"));
  }
  return price;
}

// Revalidate on every open. Release the decoded lists shortly after leaving the guide.
let guideRequest = 0, recentGuide = null, releaseGuideTimer;
async function openGuide() {
  const dialog = $("guide"), search = $("guide-search"), grade = $("guide-grade");
  const list = $("guide-list"), count = $("guide-count"), request = ++guideRequest;
  search.value = "";
  search.placeholder = "Player, #number, year or sport";
  search.disabled = true;
  grade.value = "ungraded";
  grade.hidden = $("guide-scope").hidden = true;
  count.textContent = "Loading checklists…";
  list.replaceChildren();
  if (!dialog.open) dialog.showModal();
  let sets;
  try {
    const cache = {entry:recentGuide};
    const guide = await requestJSON("/api/guide", {cache:"no-store"}, cache);
    if (!dialog.open || request !== guideRequest) return;
    if (!Array.isArray(guide?.sets)) throw new Error("Could not read the checklists.");
    clearTimeout(releaseGuideTimer);
    recentGuide = cache.entry;
    sets = guide.sets;
    if (!sets.length) {
      count.textContent = "This library has no checklists yet.";
      return;
    }
  } catch (error) {
    if (!dialog.open || request !== guideRequest) return;
    count.textContent = error.message;
    list.replaceChildren(h("button", {onclick:openGuide}, "Try again"));
    return;
  }
  let selected = null, previous = "", previousTop = 0;
  function choose(set) {
    if (set) { previous = search.value; previousTop = list.scrollTop; }
    selected = set;
    $("guide-scope").hidden = !set;
    $("guide-set").textContent = set ? guideTitle(set) : "";
    search.value = set ? "" : previous;
    search.placeholder = set ? "Player or #number" : "Player, #number, year or sport";
    render();
    if (!set) list.scrollTop = previousTop;
  }
  function render() {
    const {index, rows} = browseGuide(sets, search.value, selected);
    grade.hidden = index || !rows.length;
    count.textContent = index ? rows.length + (rows.length === 1 ? " set" : " sets") + " · " +
      cardsOf(rows.reduce((sum, set) => sum + set.cards.length, 0)) : cardsOf(rows.length) + " · USD";
    list.replaceChildren();
    list.scrollTop = 0;
    if (!rows.length) list.append(h("p", {className:"muted"}, "No matches. Try a name or an exact number like #18."));
    if (index) {
      for (const set of rows) list.append(h("button", {className:"guide-row", onclick:() => choose(set)},
        h("span", {}, guideTitle(set)), h("span", {className:"muted"}, cardsOf(set.cards.length) + " ›")));
      return;
    }
    let shown = 0;
    const more = h("button", {className:"wide", onclick:appendRows}, "Show more");
    function appendRows() {
      more.remove();
      for (const {set, card} of rows.slice(shown, shown + 80)) {
        list.append(h("div", {className:"guide-row"},
          h("div", {}, h("b", {}, "#" + card.number + "  " + nice(card.player)),
            !selected && h("div", {className:"muted"}, guideTitle(set))),
          guidePrice(card, grade.value)));
        shown++;
      }
      if (shown < rows.length) list.append(more);
    }
    appendRows();
    grade.onchange = () => {
      list.querySelectorAll(".guide-price").forEach((node, i) => {
        node.replaceWith(guidePrice(rows[i].card, grade.value));
      });
    };
  }
  $("guide-back").onclick = () => choose(null);
  search.disabled = false;
  search.oninput = render;
  render();
}

$("guide-open").onclick = openGuide;
$("guide-close").onclick = () => $("guide").close();
$("guide").onclose = () => {
  guideRequest++;
  clearTimeout(releaseGuideTimer);
  releaseGuideTimer = setTimeout(() => { recentGuide = null; }, 60_000);
  $("guide-search").oninput = $("guide-grade").onchange = $("guide-back").onclick = null;
  $("guide-list").replaceChildren();
};

function showMissing(set) {
  $("missingtitle").textContent = setTitle(set);
  const search = $("missing-search");
  search.value = "";
  let matches;
  search.oninput = () => {
    matches = missingCards(set, search.value);
    const filtered = matches.length !== set.missing.length;
    $("missing-count").textContent = (filtered ? matches.length + " of " : "") + cardsOf(set.missing.length) + " missing";
    $("missinglist").textContent = matches.map(card => "#" + numberKey(card.card_number) + "  " + nice(card.player)).join("\n")
      || "No missing card matches.";
    $("missinglist").scrollTop = 0;
    $("missing-note").textContent = "";
    $("missingcopy").disabled = $("missingsave").disabled = !matches.length;
    $("missingcopy").textContent = filtered ? "Copy matches" : "Copy list";
    $("missingsave").textContent = filtered ? "Save matches" : "Save CSV";
  };
  search.oninput();
  $("missingcopy").onclick = async () => {
    // Answer in the dialog: the page's own messages lie under it. A page that was opened from another device over plain
    // http has no clipboard. There the selected list can still be copied.
    let copied = true;
    try { await navigator.clipboard.writeText($("missinglist").textContent); }
    catch {
      window.getSelection()?.selectAllChildren($("missinglist"));
      copied = document.execCommand?.("copy") === true;
    }
    $("missing-note").textContent = copied ? "Copied" : "List selected. Use Copy to copy it.";
  };
  $("missingsave").onclick = () => {
    const cell = text => '"' + String(text ?? "").replaceAll('"', '""') + '"';
    const rows = matches.map(card => cell(card.card_number) + "," + cell(card.player));
    const file = new Blob(["card_number,player\n" + rows.join("\n") + "\n"], {type:"text/csv"});
    const slug = (set.year + "-" + set.brand).toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-|-$/g, "");
    const link = h("a", {href:URL.createObjectURL(file), download:"missing-" + slug + ".csv"});
    link.click();
    URL.revokeObjectURL(link.href);
  };
  $("missing").showModal();
}

$("set-search").oninput = $("set-order").onchange = renderSets;
$("missingclose").onclick = () => $("missing").close();
