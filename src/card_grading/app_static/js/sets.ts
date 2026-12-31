interface MissingPrinting { card_number: string; player: string }
interface CollectionSet extends GuideLabel {
  cards: number;
  have: number;
  missing: MissingPrinting[];
  doubles?: Record<string, number>;
  unknown?: string[];
  value?: string;
}
interface SetSubset { numbers?: Set<string>; ids?: Set<string>; label?: string }

const setProgress = (set: CollectionSet) => set.cards > 0 ? set.have / set.cards : -1;
const setPercent = (set: CollectionSet) => set.cards && set.have ? Math.min(100, Math.max(1, Math.floor(setProgress(set) * 100))) : 0;

function browseSets(sets: CollectionSet[], search = "", order = "owned") {
  const words = search.toLowerCase().split(/\s+/).map(makerKey).filter(Boolean);
  const byYear = (a: CollectionSet, b: CollectionSet) => setTitle(a).localeCompare(setTitle(b));
  const choices: Record<string, (a: CollectionSet, b: CollectionSet) => number> = {
    year:byYear,
    progress:(a, b) => setProgress(b) - setProgress(a),
    value:(a, b) => Number(b.value || 0) - Number(a.value || 0)
  };
  const compare = Object.hasOwn(choices, order) ? choices[order] : undefined;
  return sets.filter(set => {
    const key = makerKey(set.year + set.brand);
    return words.every(word => key.includes(word));
  }).sort((a, b) => (compare && compare(a, b)) || b.have - a.have || byYear(a, b));
}

function setPanel(set: CollectionSet) {
  const name = setTitle(set), known = !!set.cards, percent = setPercent(set);
  const doubles = Object.entries(set.doubles || {});
  const extra = doubles.reduce((sum, [, count]) => sum + count - 1, 0);
  const unknown = set.unknown || [];
  const filter = {year:set.year, brand:set.brand, name};
  const show = (label: string, subset?: SetSubset) => h("button", {type:"button",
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

function missingCards(set: CollectionSet, search: string) {
  const words = search.trim().toLowerCase().split(/\s+/).filter(word => word && word !== "#");
  return set.missing.filter(card => words.every(word => word.startsWith("#")
    ? numberKey(word) === numberKey(card.card_number)
    : (card.card_number + " " + card.player).toLowerCase().includes(word)));
}

function guidePrice(card: GuideCard, grade: string) {
  const price = h("span", {className:"guide-price"}, card[grade] ? money(card[grade]) : "—");
  if (grade === "ungraded" && card.ungraded && card.ask_condition) {
    price.append(h("span", {className:"muted", title:"Sportlots asking price"}, card.ask_condition + " ask"));
  }
  return price;
}

// Revalidate on every open. Release the decoded lists shortly after leaving the guide.
let guideRequest = 0, releaseGuideTimer: number | undefined;
let recentGuide: Revalidated<Blob> | null = null;
let guideClient: GuideClient | null = null;
async function openGuide() {
  const dialog = $("guide"), search = $("guide-search"), grade = $("guide-grade");
  const list = $("guide-list"), count = $("guide-count"), request = ++guideRequest;
  const library = state.home?.source?.key;
  const current = () => dialog.open && request === guideRequest && library === state.home?.source?.key;
  search.value = "";
  search.placeholder = "Player, #number, year or sport";
  search.disabled = true;
  grade.value = "ungraded";
  grade.hidden = $("guide-scope").hidden = true;
  count.textContent = "Loading checklists…";
  list.replaceChildren();
  if (!dialog.open) dialog.showModal();
  function failed(error: unknown) {
    if (!current()) return;
    count.textContent = error instanceof Error ? error.message : "Could not read the checklists.";
    search.disabled = true;
    search.oninput = grade.onchange = $("guide-back").onclick = null;
    list.replaceChildren(h("button", {onclick:openGuide}, "Try again"));
    recentGuide = null;
    guideClient?.close();
    guideClient = null;
  }
  try {
    const cache: {entry: Revalidated<Blob> | null} = {entry:recentGuide};
    const data: Blob = await requestJSON("/api/guide", {cache:"no-store"}, cache, response => response.blob());
    if (!current()) return;
    clearTimeout(releaseGuideTimer);
    if (guideClient?.data !== data) {
      guideClient?.close();
      guideClient = new GuideClient(data);
    }
    recentGuide = cache.entry;
  } catch (error) {
    failed(error);
    return;
  }
  const client: GuideClient = guideClient;
  let selected: GuideHeader | null = null, previous = "", previousTop = 0, serial = 0;
  function choose(set: GuideHeader | null) {
    if (set) { previous = search.value; previousTop = list.scrollTop; }
    selected = set;
    $("guide-scope").hidden = !set;
    $("guide-set").textContent = set ? guideTitle(set) : "";
    search.value = set ? "" : previous;
    search.placeholder = set ? "Player or #number" : "Player, #number, year or sport";
    render(set ? 0 : previousTop);
  }
  async function render(top = 0) {
    const ticket = ++serial, query = search.value, shown: GuideCard[] = [];
    const active = () => current() && ticket === serial;
    grade.onchange = null;
    const more = h("button", {className:"wide", onclick:() => page(shown.length)}, "Show more");
    async function page(offset: number) {
      more.disabled = true;
      try {
        const result = await client.page({query, selected:selected?.id ?? null, offset});
        if (!active()) return;
        const {index, rows, total} = result;
        if (!offset) {
          list.replaceChildren();
          list.scrollTop = 0;
          grade.hidden = index || !total;
          if (!rows.length && !selected && !query) {
            count.textContent = "This library has no checklists yet.";
            return;
          }
          search.disabled = false;
          count.textContent = index ? rows.length + (rows.length === 1 ? " set" : " sets") + " · " +
            cardsOf(total) : cardsOf(total) + " · USD";
          if (!rows.length) list.append(h("p", {className:"muted"}, "No matches. Try a name or an exact number like #18."));
        }
        if (index === true) {
          for (const set of rows) list.append(h("button", {className:"guide-row", onclick:() => choose(set)},
            h("span", {}, guideTitle(set)), h("span", {className:"muted"}, cardsOf(set.count) + " ›")));
          list.scrollTop = top;
          return;
        }
        more.remove();
        for (const {set, card} of rows) {
          shown.push(card);
          list.append(h("div", {className:"guide-row"},
            h("div", {}, h("b", {}, "#" + card.number + "  " + nice(card.player)),
              !selected && h("div", {className:"muted"}, guideTitle(set))),
            guidePrice(card, grade.value)));
        }
        more.disabled = false;
        if (shown.length < total) list.append(more);
        grade.onchange = () => {
          list.querySelectorAll(".guide-price").forEach((node, i) => {
            const card = shown[i];
            if (card) node.replaceWith(guidePrice(card, grade.value));
          });
        };
      } catch (error) {
        if (active()) failed(error);
      }
    }
    await page(0);
  }
  $("guide-back").onclick = () => choose(null);
  search.oninput = () => render();
  await render();
}

$("guide-open").onclick = openGuide;
$("guide-close").onclick = () => $("guide").close();
$("guide").onclose = () => {
  guideRequest++;
  clearTimeout(releaseGuideTimer);
  releaseGuideTimer = setTimeout(() => {
    recentGuide = null;
    guideClient?.close();
    guideClient = null;
  }, 60_000);
  $("guide-search").oninput = $("guide-grade").onchange = $("guide-back").onclick = null;
  $("guide-list").replaceChildren();
};

function showMissing(set: CollectionSet) {
  $("missingtitle").textContent = setTitle(set);
  const search = $("missing-search");
  search.value = "";
  let matches: MissingPrinting[] = [];
  const filterMissing = () => {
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
  search.oninput = filterMissing;
  filterMissing();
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
    const cell = (text: string) => '"' + String(text ?? "").replaceAll('"', '""') + '"';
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
