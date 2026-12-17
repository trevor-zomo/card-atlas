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
    host.replaceChildren(libraryPrompt("Start your card library",
      "Add a photo or scan to inspect a card’s corners and centering. As you build your collection, you’ll see its value, sets and grading decisions here.",
      "Add your first card"));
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
      h("button", { type: "button", className: "primary", onclick: () => showCards("") }, "Browse all cards"),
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

  const children = [hero, funnel];
  const tasks = [];
  if (state.rescan_center?.length || state.rescan_session) tasks.push(centerEntry());
  if (state.identity_queue?.items?.length) tasks.push(identityEntry());
  if (tasks.length) children.splice(1, 0, h("div", {className:"review-entries"}, tasks));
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
  } else if (kept.length) {
    const recent = [...kept].sort((a, b) => (b.scanned_at || "").localeCompare(a.scanned_at || "")).slice(0, 6);
    const ids = recent.map(card => card.card_id);
    children.push(h("section", { className: "panel" },
      h("div", {className: "home-section-head"}, h("h2", {}, "Recently added"),
        h("button", {type: "button", className: "small", onclick: () => showCards("", "", "", "newest")}, "View all")),
      h("div", {className: "top-cards-grid"}, ...recent.map(card => tile(card, ids, false)))));
  }

  // Sets & Boxes overview
  const sets = (state.sets || []).slice(0, 5);
  const batches = [...new Set(kept.map(c => c.batch).filter(Boolean))];
  if (sets.length || batches.length) {
    const setsCard = h("section", { className: "panel" },
      h("div", { className: "home-section-head" },
        h("h2", {}, "Top sets"),
        h("button", { type: "button", className: "small", onclick: () => showTab("sets") }, "All sets")),
      sets.length
        ? h("div", { className: "mini-set-list" }, ...sets.map(set => {
            const name = `${set.year} ${nice(set.brand)}`;
            const pct = set.cards > 0 ? Math.min(100, Math.round((100 * set.have) / set.cards)) : 0;
            return h("button", {
              type: "button", className: "mini-set-row",
              onclick: () => showCards("", "", "", undefined, { year: set.year, brand: set.brand, name })
            },
            h("div", { className: "mini-set-top" },
              h("b", {}, name),
              h("span", { className: "muted num" }, set.cards ? `${set.have}/${set.cards} (${pct}%)` : `${set.have} cards`)),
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
