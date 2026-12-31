// ---- Collection home ----
function libraryPrompt(title: string, description: string, label = "Add cards", action = () => showTab("scan")) {
  return h("section", {className: "panel library-prompt"},
    h("img", {src: "/static/cards.svg", alt: "", width: 44, height: 44}),
    h("h2", {}, title), h("p", {}, description),
    h("button", {type: "button", className: "primary", onclick: action}, label));
}

function renderHome(kept = state.cards?.filter(card => !isRescan(card))) {
  const host = $("home-content");
  if (!host) return;
  if (!state.cards?.length) {
    const actions = h("div", {className:"first-actions"},
      homeLink("folder", "Import a folder", "Use scans saved on the library computer.", () => startIntake("folder")),
      homeLink("search", "Checklists & prices", "Browse the local guide by sport, year or player.", openGuide));
    if (state.home?.cleanup?.active) actions.append(homeLink("check", "Finish cleanup", "", openCleanup));
    if (state.home?.inbox && (state.home.loads?.length || state.failed_scans?.length || interruptedImport()))
      actions.append(homeLink("history", "Import history", state.failed_scans?.length ? "Open saved scans" : "",
        () => openInbox("history")));
    if (state.activity?.cursor) actions.append(homeLink("undo", "Recover deleted cards", "", () => openActivity("", "", true)));
    host.replaceChildren(...(state.home ? [homeSource()] : []), firstBox(), actions);
    return;
  }
  if (!state.home?.inbox || !state.home.storage) return;
  const priced = kept.filter(valued).length;
  collectionOverview(host, kept, priced, confirmedTotals(kept));
  const conflicts = positionGroups();
  if (conflicts.length) host.prepend(homeLink("compare","Check feeder positions",
    "Conflicting copy links · " + conflicts.length + ". Grading is paused on these scans.",
    () => openCenter("matches")));
}

function topSets() {
  const sets = browseSets(state.sets || []).slice(0, 5);
  return h("section", { className: "panel" },
    h("div", { className: "home-section-head" },
      h("h2", {}, "Top sets"),
      h("button", { type: "button", className: "small", onclick: () => { $("set-search").value = ""; renderSets(); showTab("sets"); } }, "All sets")),
    sets.length
      ? h("div", { className: "mini-set-list" }, ...sets.map(set => {
          const name = setTitle(set);
          const pct = setPercent(set);
          return h("button", {
            type: "button", className: "mini-set-row",
            onclick: () => showCards("", "", "", undefined, { year: set.year, brand: set.brand, name })
          },
          h("div", { className: "mini-set-top" },
            h("b", {}, name),
          h("span", { className: "muted num" }, set.cards ? `${set.have}/${set.cards} (${pct}%)` : cardsOf(set.have))),
          set.cards ? h("div", { className: "mini-set-bar" }, h("i", { style: `width:${pct}%` })) : null);
        }))
      : h("p", { className: "muted" }, "No sets identified yet."));
}

// Changes since the last visit are frozen for this page, even when the jobs poll refreshes it.
const visits = new Map<string, string>();
function rememberVisit() {
  const source = state.home?.source, log = state.activity;
  if (!source || !log) return;
  const key = "last-visit." + source.key;
  let previous: Pick<AtlasState["activity"], "cursor" | "added" | "edits"> | null = null;
  try { previous = JSON.parse(remember(key, "null")); } catch {}
  if (!visits.has(key)) {
    const valid = previous !== null && log.cursor >= previous.cursor && log.added >= previous.added && log.edits >= previous.edits;
    const added = previous && valid ? log.added - previous.added : 0;
    const edits = previous && valid ? log.edits - previous.edits : 0;
    // Activity counts every saved capture, including repeat scans of the same card.
    const changes = [added && added + (added === 1 ? " capture saved" : " captures saved"),
      edits && edits + (edits === 1 ? " change" : " changes")].filter(Boolean);
    visits.set(key, !valid ? "" : changes.length ? "Since your last visit · " + changes.join(" · ") : "No changes since your last visit");
  }
  store(key, JSON.stringify({cursor:log.cursor, added:log.added, edits:log.edits}));
}

function homeSource() {
  const info = state.home.source;
  const changed = visits.get("last-visit." + info.key);
  const machine = info.label === "Mac" ? info.host : location.hostname || info.host;
  return h("div", {className:"library-strip"},
    h("div", {className:"library-name", title:state.library},
      collectionIcon("library"), h("strong", {}, info.name),
      h("span", {}, [info.label, machine].filter(Boolean).join(" · "))),
    h("button", {type:"button", className:"history-link", onclick:() => openActivity()},
      changed && h("span", {className:"visit-changes"}, changed),
      h("span", {}, collectionIcon("history"), "Activity")));
}

function recentPhotos(cards: CardView[], ids: string[]) {
  return cards.slice(0, 6).map(card => h("button", {type:"button",
    title:cardTitle(card), ariaLabel:"Open " + cardTitle(card), onclick:() => {
      if (inboxDialog.open) inboxDialog.close();
      openDetail(card.card_id,ids);
    }},
    card.front_file ? h("img", {alt:"", loading:"lazy", src:imageUrl(card,"front",200)}) : collectionIcon("scan")));
}

// Home puts a decision and a way to find the physical copy ahead of the processing tools.
function homeLink(icon: string, title: string, subtitle: string, action: () => void) {
  return h("button", {type:"button", className:"organize-link", onclick:action},
    collectionIcon(icon), h("span", {}, h("strong", {}, title), subtitle && h("small", {}, subtitle)), collectionIcon("next"));
}

function startIntake(source: "photos" | "feeder" | "folder") {
  chooseSource(source);
  showTab("scan");
}

function firstBox() {
  return h("section", {className:"cover first-box"},
    h("div", {className:"cover-copy"},
      h("h2", {}, "New collection"),
      h("h3", {}, "Start your card library"),
      h("p", {}, "Start with a photo or scan. Keep all four corners in view to check centering and wear.")),
    cardFan([]),
    h("div", {className:"cover-actions"},
      h("button", {type:"button", className:"primary", onclick:() => startIntake("photos")},
        "Add a photo", collectionIcon("arrow")),
      state.scanner && h("button", {type:"button", onclick:() => startIntake("feeder")},
        collectionIcon("scan"), "Scanner setup")));
}

// A status refresh may redraw Home while the collector is inspecting a back.
// Keep that choice only for this exact scan in this library.
let shownBack = "";
function featuredScan(card: CardView) {
  const name = cardTitle(card);
  const version = JSON.stringify([state.home.source.key, card.card_id, scanVersion(card), card.front_file, card.back_file]);
  if (shownBack !== version) shownBack = "";
  const image = h("img", {className:"cover-scan", alt:name, loading:"lazy"});
  if (!card.front_file || !card.back_file) {
    image.src = imageUrl(card, card.front_file ? "front" : "back", 480);
    return image;
  }
  const label = h("span");
  const flip = h("button", {type:"button", className:"flip-scan"},
    image, h("span", {className:"flip-label"}, collectionIcon("flip"), label));
  function show(back: boolean) {
    shownBack = back ? version : "";
    image.src = imageUrl(card, back ? "back" : "front", 480);
    image.alt = (back ? "Back of " : "Front of ") + name;
    label.textContent = back ? "Show front" : "Show back";
    flip.ariaLabel = label.textContent + " of " + name;
  }
  flip.onclick = () => show(shownBack !== version);
  show(shownBack === version);
  return flip;
}

function cardFan(cards: CardView[]) {
  const hand = h("div", {className:"cover-hand"});
  if (!cards.length) {
    shownBack = "";
    // Ink illustrations, never placeholder records in the collector's library.
    const art = svgEl("svg", {viewBox:"0 0 440 290", class:"opening-cards", "aria-hidden":"true"});
    art.append(svgEl("use", {href:"#first-hand"}));
    hand.append(art);
    return hand;
  }
  for (const card of cards.slice(1, 3)) {
    hand.append(h("img", {className:"side-scan", alt:"", loading:"lazy", src:imageUrl(card, "front", 320)}));
  }
  hand.append(featuredScan(cards[0]!));
  return hand;
}

function reviewHome(inbox: ReviewInbox, resume: IntakeLoad | undefined, recent: CardView[]) {
  const current = state.rescan_session?.current;
  const available = inbox.items.filter(i => !i.later);
  const next = inbox.items.find(item => item.card_id === inbox.resume_card) ||
    (resume && itemsInLoad(resume)[0]) || available[0] || inbox.items[0];
  const group = inbox.resume_group || (next?.later ? "later" : "");
  const bookmark = [resume && loadName(resume), inbox.resume_group && groupNames[inbox.resume_group]].filter(Boolean).join(" · ");
  const first = current || next;
  const byId = centerCards();
  const card = first && byId.get(first.card_id);
  const title = current ? "Rescan in progress" : !inbox.items.length ? "You’re caught up" :
    available.length ? cardsOf(inbox.items.length) + " to review" : cardsOf(inbox.items.length) + " saved for later";
  const text = current ? current.message : next ? reviewName(next.kind) + " · " + (cardLocation(card) || next.card_id)
    : "No open inbox checks. Import summaries show corner coverage and backing separately.";
  const primary = current ? () => openCenter("session") : first ?
    () => openInbox("review", resume?.id, group, inbox.resume_card || "") : () => showTab("scan");
  const stack: CardView[] = [];
  if (card?.front_file || card?.back_file) stack.push(card);
  // Don't substitute an unrelated copy when the next item has no photo.
  if (!first || stack.length) {
    for (const item of first ? inbox.items : recent) {
      const other = byId.get(item.card_id);
      if (other?.front_file && !stack.includes(other)) stack.push(other);
      if (stack.length === 3) break;
    }
  }
  return h("section", {className:"cover inbox-overview"},
    h("div", {className:"cover-copy"},
      h("h2", {}, current ? "Rescan Center" : "Review inbox"),
      h("h3", {}, title),
      h("p", {}, text),
      bookmark && !current && h("small", {}, "Resuming " + bookmark)),
    cardFan(stack),
    h("div", {className:"cover-actions"},
      h("button", {className:"primary", type:"button", onclick:primary},
        current ? "Resume rescan" : first ? "Continue reviewing" : "Add cards", collectionIcon("arrow")),
      !!inbox.items.length && h("button", {type:"button", onclick:() => openInbox("groups")}, "See list")));
}

function collectionTotals(kept: CardView[], priced: number, totals: LibraryTotals, identified: number, graded: number) {
  const count = kept.length;
  const stat = (label: string, value: string, detail?: PageChild) => h("div", {},
    h("dt", {}, label), h("dd", {}, value), detail && h("dd", {className:"stat-detail"}, detail));
  return h("section", {className:"collection-totals", ariaLabel:"Your collection"},
    h("dl", {},
      stat("Cards", count.toLocaleString()),
      stat("Identified", identified.toLocaleString(),
        h("progress", {max:count || 1, value:identified, ariaLabel:"Identified cards"})),
      stat("AI graded", graded.toLocaleString()),
      stat("Estimated value", priced ? money(totals.value) : "—",
        priced ? "From " + cardsOf(priced) : "No prices yet")),
    h("button", {type:"button", onclick:() => showCards("")}, "Browse cards", collectionIcon("arrow")));
}

function collectionOverview(host: HTMLElement, kept: CardView[], priced: number, totals: LibraryTotals) {
  const {inbox, loads, storage} = state.home;
  const active = loads.find(load => load.id === inbox.resume);
  const load = loads.find(load => load.card_ids.length), count = kept.length;
  const allIDs = load?.card_ids || [];
  const recent = cardsFor(allIDs);
  const completed = kept.filter(hasAIGrade).length;
  const latest = h("section", {className:"last-import"},
    h("div", {className:"home-section-head"}, h("h2", {}, "Latest import"),
      centerButton("All imports", () => openInbox("history"))),
    load ? h("div", {}, h("div", {className:"recent-photos"}, recentPhotos(recent, allIDs)),
      homeLink("history", loadName(load), receiptLine(load), () => openInbox("receipt",load.id)))
      : centerText("Add a card to start an import."));
  const pulls = storage.pulls.filter(i => i.state === "waiting").length;
  const out = storage.pulls.filter(i => i.state === "pulled").length;
  const tools = h("section", {className:"home-actions"},
    h("div", {className:"home-section-head"}, h("h2", {}, "Find & organize"),
      centerButton("Add cards", () => showTab("scan"))),
    !state.rescan_session?.current && quickLink(null, inbox.items),
    homeLink("search","Find a card", "Search by player, #number or location", () => openStorage("find")),
    homeLink("library","Boxes & binders", "Browse storage, move cards or print labels", () => openStorage()),
    homeLink("compare","Pull list", [pulls ? pulls + " to pull" : "All pulls done", out && out + " out"].filter(Boolean).join(" · "),
      () => openStorage("pulls")),
    state.home.grading_center && homeLink("check", "Grading center",
      state.home.grading_center.count ? cardsOf(state.home.grading_center.count) + " in draft" : "Inspect cards, plan fees and check returns",
      () => openGradingCenter()));
  const children = [homeSource(), reviewHome(inbox, active, recent),
    collectionTotals(kept, priced, totals, inbox.identified, completed),
    h("div", {className:"home-work guide-home"}, latest, tools)];
  const ids = inbox.opportunities;
  if (ids.length) {
    const cards = cardsFor(ids);
    const gains = cards.filter(worthGrading).length;
    children.push(h("section", {className:"panel"},
      h("div", {className:"home-section-head"}, h("h2", {}, "Grading opportunities"),
        centerButton("View " + ids.length, () => state.home.grading_center ? openGradingCenter() : showCardGroup(ids, "Grading opportunities", "psa10"))),
      h("p", {className:"optional-note"}, "Optional · " + (gains ? gains + " meet your gain target. " : "") +
        (cards.length > gains ? "The higher grades are possibilities. Check condition before submitting." : "")),
      h("div", {className:"top-cards-grid"}, cards.slice(0,6).map(c => tile(c,ids,false)))));
  }
  const edits = state.activity?.items || [];
  const activity = h("section", {className:"panel"},
    h("div", {className:"home-section-head"}, h("h2", {}, "Recent changes"), centerButton("Activity", () => openActivity())),
    edits.length ? h("div", {className:"latest-edits"}, edits.slice(0,4).map(item => activityRow(item, () => openActivity("",item.id)))) :
      centerText("Your next edits will appear here. Use Activity to undo changes or recover deleted cards."));
  children.push(h("div", {className:"home-cols"}, topSets(), activity));
  const button = (name: string, info: ServiceStatus, field: string) => centerButton(name + " · " +
    (info?.reachable == null ? "checking" : info.reachable ? "online" : "offline"), () => openModelSettings(field));
  children.push(h("section", {className:"panel home-processing"},
    h("div", {className:"home-section-head"}, h("h2", {}, "Processing"), centerButton("Tools", () => showTab("tools"))),
    centerText(state.mac_reader_only ? "Mac reader only · Choose saved pairs in Identify cards. AI grading is off." :
      [state.queue?.state === "paused" ? "Automatic processing paused" :
      state.queue?.cards ? cardsOf(state.queue.cards) + " waiting" : "Up to date",
      completed.toLocaleString() + " of " + count.toLocaleString() + " AI graded"].join(" · ")),
    h("div", {className:"continue-links"},
      !state.mac_reader_only && [button("Reader",state.reader,"readerurl"), button("AI grader",state.grader,"graderurl")],
      centerButton("Identify cards", () => openIdentities()),
      centerButton("Scan repair", () => openRepairs()), centerButton("Rescan Center", () => openCenter()),
      state.home.cleanup && centerButton(state.home.cleanup.active ? "Resume cleanup" : "Guided cleanup", openCleanup))));
  host.replaceChildren(...children);
}
