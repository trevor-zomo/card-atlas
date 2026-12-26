// Use the inventory's canonical maker and number rules in Home, Sets and Cards.
const makerKey = value => (value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
const numberKey = value => String(value || "").trim().replace(/^#+/, "").toUpperCase();
const setTitle = set => (set.year + " " + nice(set.brand)).trim();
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
