// ---- Home / Portfolio Dashboard ----
function libraryPrompt(title, description, label = "Add cards", action = () => showTab("scan")) {
  return h("section", {className: "panel library-prompt"},
    h("img", {src: "/static/cards.svg", alt: "", width: 44, height: 44}),
    h("h2", {}, title), h("p", {}, description),
    h("button", {type: "button", className: "primary", onclick: action}, label));
}

function renderHome() {
  const host = $("home-content");
  if (!host) return;
  const all = state.cards || [];
  if (!all.length) {
    const first = libraryPrompt("Start your card library",
      "Add a photo or scan to inspect a card’s corners and centering. As you build your collection, you’ll see its value, sets and grading decisions here.",
      "Add your first card");
    host.replaceChildren(...(state.home ? [homeSource(), first] : [first]));
    if (state.home?.cleanup?.active) host.append(centerButton("Finish cleanup", openCleanup));
    if (state.activity?.cursor) host.append(centerButton("Recover deleted cards", () => openActivity("", "", true)));

    return;
  }
  const kept = all.filter(card => !isRescan(card));
  const priced = kept.filter(valued).length;
  const totals = state.totals || { cards: kept.length, value: "" };
  const sub = state.submission || { cards: 0 };

  const asideCards = kept.filter(toSetAside);
  const worthCards = kept.filter(worthGrading);
  const closerCards = kept.filter(closerLook);
  const attention = kept.filter(needsAttention).length;
  const aiGraded = kept.filter(card => !!card.ai_grade).length;
  const aiPct = kept.length ? Math.round((aiGraded / kept.length) * 100) : 0;

  const reader = state.reader || {};
  const graderNow = state.grader || {};
  const serverPill = (label, info, onclick) => {
    const dot = info.reachable == null ? "" : info.reachable ? "emerald" : "crimson";
    const status = info.reachable == null ? "checking" : info.reachable ? "online" : "offline";
    return h("button", { type: "button", className: "pill", onclick, title: info.detail || info.url || "" },
      h("span", { className: "dot " + dot }),
      `${label}: ${status}`);
  };

  const hero = h("section", { className: "hero-panel" },
    h("div", { className: "hero-top" },
      h("div", {},
        h("div", { className: "hero-kicker" }, "Estimated collection value"),
        h("div", { className: "hero-value" }, priced ? money(totals.value) : "No prices yet"),
        priced < kept.length && h("div", {className: "valuation-note"}, priced
          ? `Based on ${priced.toLocaleString()} of ${cardsOf(kept.length)} with a value.`
          : "Enter a value on a card or match it to a price guide.")),
      h("div", { className: "hero-servers" },
        serverPill("Reader", reader, () => openModelSettings("readerurl")),
        serverPill("AI Grader", graderNow, () => openModelSettings("graderurl")))),
    h("div", { className: "hero-meta" },
      h("span", { className: "pill" }, h("b", {}, kept.length.toLocaleString()), kept.length === 1 ? " card" : " cards"),
      sub.cards > 0 && h("span", { className: "pill good" },
        h("b", {}, String(sub.cards)), " in PSA queue",
        sub.net !== "" && sub.net != null ? ` (${amount(sub.net) >= 0 ? "+" : "-"}${moneyShort(Math.abs(amount(sub.net)))} net)` : ""),
      worthCards.length > 0 && h("span", { className: "pill gold" }, h("b", {}, String(worthCards.length)), " worth grading")),
    kept.length > 0 && h("div", { className: "coverage-bar" },
      h("div", { className: "coverage-head" },
        h("span", {}, "AI grading coverage"),
        h("span", {}, `${aiGraded.toLocaleString()} of ${kept.length.toLocaleString()} (${aiPct}%)`)),
      h("div", { className: "coverage-track" }, h("i", { style: `width:${aiPct}%` }))),
    h("div", { className: "hero-actions" },
      h("button", { type: "button", className: state.home ? "" : "primary", onclick: () => showCards("") }, "Browse all cards"),
      h("button", { type: "button", onclick: () => showTab("scan") }, "Add cards"),
      sub.cards > 0 && h("button", { type: "button", onclick: () => showCards("submit", "", "", "psa10") }, `Open PSA queue (${sub.cards})`),
      sub.cards > 0 && h("a", { className: "btn", href: "/api/submission.csv", download: "psa-submission.csv" }, "Export PSA CSV")));

  const funnel = h("div", { className: "funnel-grid" },
    funnelCard("Set aside", String(asideCards.length), asideCards.length ? "Pull from stack" : "Nothing waiting",
      asideCards.length ? "alert" : "", () => showCards("aside")),
    funnelCard("PSA submit queue", String(sub.cards || 0),
      sub.cards ? `${amount(sub.net) >= 0 ? "+" : "-"}${moneyShort(Math.abs(amount(sub.net)))} est. net after fees` : "Mark cards to submit",
      sub.cards ? "accent" : "", () => showCards("submit", "", "", "psa10")),
    funnelCard("Worth grading", String(worthCards.length),
      worthCards.length ? "Meets your gain target" : "None meet your target yet",
      worthCards.length ? "good" : "", () => showCards("worth", "", "", "psa10")),
    funnelCard("Needs attention", String(attention), attention ? "Review scans and duplicates" : "All clear",
      attention ? "warn" : "", () => showCards("attention")));

  const children = state.home ? [homeSource(),
    h("div", {className:"home-work"}, continuation(), recentWork(kept)), hero, funnel] : [hero, funnel];
  const tasks = [];
  if (state.rescan_center?.length || state.rescan_session) tasks.push(centerEntry());
  if (state.identity_queue?.items?.length) tasks.push(identityEntry());
  if (!state.home && tasks.length) children.splice(1, 0, h("div", {className:"review-entries"}, tasks));
  if (closerCards.length) {
    funnel.append(funnelCard("Closer look", String(closerCards.length), "Rescan at 600 dpi", "warn", () => showCards("closer")));
  }

  // Top grading candidates by expected net / grading gain
  const candidates = kept
    .filter(c => (expectedNet(c) ?? -1) > 0 || worthGrading(c) || longShot(c))
    .sort((a, b) => (expectedNet(b) ?? gainScore(b)) - (expectedNet(a) ?? gainScore(a)))
    .slice(0, 6);
  if (candidates.length) {
    const ids = candidates.map(c => c.card_id);
    children.push(h("section", { className: "panel" },
      h("div", { className: "home-section-head" },
        h("h2", {}, "Top grading candidates"),
        h("button", { type: "button", className: "small", onclick: () => showCards("", "", "", "psa10") }, "See all by gain")),
      h("div", { className: "top-cards-grid" }, ...candidates.map(c => tile(c, ids, false)))));
  } else if (kept.length && !state.home) {
    const recent = [...kept].sort((a, b) => (b.scanned_at || "").localeCompare(a.scanned_at || "")).slice(0, 6);
    const ids = recent.map(card => card.card_id);
    children.push(h("section", { className: "panel" },
      h("div", {className: "home-section-head"}, h("h2", {}, "Recently added"),
        h("button", {type: "button", className: "small", onclick: () => showCards("", "", "", "newest")}, "View all")),
      h("div", {className: "top-cards-grid"}, ...recent.map(card => tile(card, ids, false)))));
  }

  // Sets & Boxes overview
  const sets = browseSets(state.sets || []).slice(0, 5);
  const batches = [...new Set(kept.map(c => c.batch).filter(Boolean))];
  if (sets.length || batches.length) {
    const setsCard = h("section", { className: "panel" },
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

    const boxesCard = h("section", { className: "panel" },
      h("div", { className: "home-section-head" },
        h("h2", {}, "Boxes"),
        h("span", { className: "muted num", style: "font-size:13px" }, `${batches.length} ${batches.length === 1 ? "box" : "boxes"}`)),
      batches.length
        ? h("div", { className: "box-chips" }, ...batches.map(batch => {
            const n = kept.filter(c => c.batch === batch).length;
            return h("button", {
              type: "button", className: "pill",
              onclick: () => showCards("", "", batch, "scan")
            }, batch, " ", h("b", {}, String(n)));
          }))
        : h("p", { className: "muted" }, "Scan your first stack to create a box."));

    children.push(h("div", { className: "home-cols" }, setsCard, boxesCard));
  }

  host.replaceChildren(...children);
}

function funnelCard(label, num, sub, tone, onclick) {
  return h("button", { type: "button", className: "funnel-card " + (tone || ""), onclick },
    h("div", { className: "funnel-top" },
      h("span", { className: "funnel-label" }, label),
      h("span", { className: "muted", "aria-hidden": "true" }, "\u203a")),
    h("div", { className: "funnel-num" }, num),
    h("div", { className: "funnel-sub" }, sub));
}

// Changes since the last visit are frozen for this page, even when the jobs poll refreshes it.
const visits = new Map();
function rememberVisit() {
  const source = state.home?.source, log = state.activity;
  if (!source || !log) return;
  const key = "last-visit." + source.key;
  let previous;
  try { previous = JSON.parse(remember(key, "null")); } catch {}
  if (!visits.has(key)) {
    const valid = previous && log.cursor >= previous.cursor && log.added >= previous.added && log.edits >= previous.edits;
    const added = valid && log.added - previous.added, edits = valid && log.edits - previous.edits;
    const changes = [added && cardsOf(added) + " added", edits && edits + (edits === 1 ? " change" : " changes")].filter(Boolean);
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

function homeTasks() {
  const tasks = [...state.home.tasks], first = tasks[0];
  const saved = lastIdentity(), review = identityQueue().items.find(r => r.card_id === saved);
  const kind = review?.status === "later" ? "" : review?.check_pair ? "pairs" : review?.status;
  const chosen = tasks.findIndex(t => t.kind === kind);
  if (chosen >= 0 && !["session","matches"].includes(first?.kind)) {
    const [task] = tasks.splice(chosen, 1);
    tasks.unshift({...task, card_id:saved, resume:true});
  }
  return tasks;
}

function homeTask(task) {
  if (task.kind === "cleanup") return cleanupTaskInfo(state.home.cleanup);
  const n = task.count, current = state.rescan_session;
  const names = {
    session: ["Rescan in progress", "Resume session", current?.current?.message, "scan"],
    matches: ["Scan match", "Compare matches", "Check the new scan against the original copy.", "compare"],
    suggested: ["Suggested identity", task.resume ? "Resume review" : "Review suggestions", "Check both sides against the checklist before confirming.", "check"],
    review: ["Uncertain identity", "Check details", "Check the name, set and printed number.", "search"],
    pairs: ["Scan conflict", "Compare scans", "Check that both sides belong to the same card.", "compare"],
    urgent: ["Urgent rescan", "Start session", "Rescan one card at a time, starting with the missing details.", "scan"],
    waiting: ["Unread card", "Identify cards", "Read the scans or search your checklist.", "search"],
    later: ["Saved for later", "Review later list", "Pick up a card you set aside.", "history"],
    repair: ["Scan to check", "Check scan quality", "Inspect a photo or replace a missing side.", "scan"],
    pull: ["Rescan request", "Open pull list", "Find the cards in box order.", "scan"],
    clear: ["You’re caught up", "Add cards", "Your next scans will appear here.", "check"]
  };
  const [name, action, help, icon] = names[task.kind] || names.clear;
  const plurals = {matches:"Scan matches", suggested:"Suggested identities", review:"Uncertain identities",
    repair:"Scans to check", later:"Saved for later"};
  const title = task.kind === "session" ? "Rescan " + (current.done + 1) + " of " + current.total :
    task.kind === "clear" ? name : n.toLocaleString() + " " +
      (n === 1 ? name : plurals[task.kind] || name + "s").toLowerCase();
  return {title, action, help, icon};
}

function beginTask(task) {
  switch (task.kind) {
  case "cleanup": return openCleanup();
  case "session": return openCenter("session");
  case "matches": return openCenter("matches");
  case "suggested": case "waiting": case "review": case "later":
    return openIdentities(task.kind, task.card_id);
  case "pairs": return openRepairs(task.card_id, "pair");
  case "repair": return openRepairs(task.card_id, "quality");
  case "urgent":
    openCenter("pull");
    return changeSession("start", centerCaptures().filter(r => r.priority === 0).map(r => r.card_id));
  case "pull": return openCenter("pull");
  default: return showTab("scan");
  }
}

function continuation() {
  const tasks = withCleanup(homeTasks()), cards = centerCards();
  const lead = tasks.shift() || {kind:"clear", count:0}, info = homeTask(lead);
  const card = cards.get(lead.card_id), session = lead.kind === "session" ? state.rescan_session : null;
  const batch = card?.batch || state.home.batch;
  const box = state.home.boxes.find(entry => entry.batch === batch);
  const sample = card?.front_file ? h("img", {className:"continue-photo", alt:"", src:imageUrl(card,"front",260)}) : null;
  const boxProgress = box && h("div", {className:"box-progress"},
    h("div", {}, h("button", {type:"button", onclick:() => showCards("", "", batch, "scan")}, batch, " ›"),
      h("span", {}, box.identified.toLocaleString() + " of " + box.total.toLocaleString() + " identified")),
    h("progress", {max:box.total, value:box.identified, ariaLabel:batch + " identification progress"}));
  const section = h("section", {className:"panel continue-panel"},
    h("h2", {}, "Continue where you left off"),
    h("div", {className:"next-task"},
      sample, h("div", {className:"next-copy"},
        h("h3", {}, info.title), h("p", {}, session && card ? cardTitle(card) + " · " + locateCard(card) : info.help)),
      h("button", {type:"button", className:"primary", onclick:() => beginTask(lead)}, info.action, collectionIcon("arrow"))),
    boxProgress);
  if (tasks.length) section.append(h("div", {className:"other-tasks"},
    tasks.map(task => {
      const item = homeTask(task);
      return h("button", {type:"button", className:"task-row", onclick:() => beginTask(task)},
        collectionIcon(item.icon), h("span", {}, item.title),
        h("strong", {}, item.action), collectionIcon("next"));
    })));
  const links = h("div", {className:"continue-links"},
    state.identity_queue && centerButton("Identify cards", () => openIdentities()),
    centerButton("Scan repair", () => openRepairs()),
    centerButton("Rescan Center", () => openCenter(state.rescan_session ? "session" : "pull")));
  section.append(links);
  return section;
}

function recentPhotos(cards, ids) {
  return cards.slice(0, 6).map(card => h("button", {type:"button",
    title:cardTitle(card), ariaLabel:"Open " + cardTitle(card), onclick:() => openDetail(card.card_id,ids)},
    card.front_file ? h("img", {alt:"", loading:"lazy", src:imageUrl(card,"front",200)}) : collectionIcon("scan")));
}

function recentWork(kept) {
  const byId = new Map(kept.map(c => [c.card_id,c]));
  const recent = state.home.recent.map(id => byId.get(id)).filter(Boolean), ids = recent.map(c => c.card_id);
  const edits = state.activity?.items || [];
  return h("section", {className:"panel recent-work"},
    h("div", {className:"home-section-head"}, h("h2", {}, "Recently added"),
      centerButton("View all", () => showCards("", "", "", "newest"))),
    h("div", {className:"recent-photos"}, recentPhotos(recent, ids)),
    h("div", {className:"home-section-head"}, h("h2", {}, "Recent changes"),
      centerButton("All activity", () => openActivity())),
    edits.length ? h("div", {className:"latest-edits"}, edits.map(item => activityRow(item, () => openActivity("", item.id))))
      : h("div", {className:"history-empty"}, collectionIcon("history"),
        h("p", {}, "Your next edits will appear here. You can undo changes and recover deleted cards in Activity.")));
}
