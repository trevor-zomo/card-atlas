// ---- Home / Portfolio Dashboard ----
function renderHome() {
  const host = $("home-content");
  if (!host) return;
  const all = state.cards || [];
  const kept = all.filter(card => !isRescan(card));
  const totals = state.totals || { cards: kept.length, value: "" };
  const sub = state.submission || { cards: 0 };

  const asideCards = kept.filter(toSetAside);
  const worthCards = kept.filter(worthGrading);
  const closerCards = kept.filter(closerLook);
  const reviewCards = all.filter(needsLook);
  const dupCards = all.filter(undecided);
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
        h("div", { className: "hero-value" }, totals.cards ? money(totals.value) : "$0.00")),
      h("div", { className: "hero-servers" },
        serverPill("Reader", reader, () => showTab("tools")),
        serverPill("AI Grader", graderNow, () => showTab("tools")))),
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
      h("button", { type: "button", onclick: () => showTab("scan") }, "Scan a stack"),
      sub.cards > 0 && h("button", { type: "button", onclick: () => showCards("submit", "", "", "psa10") }, `Open PSA queue (${sub.cards})`),
      sub.cards > 0 && h("a", { className: "btn", href: "/api/submission.csv", download: "psa-submission.csv" }, "Export PSA CSV")));

  const funnel = h("div", { className: "funnel-grid" },
    funnelCard("Set aside", String(asideCards.length), asideCards.length ? "Pull from stack" : "Nothing waiting",
      asideCards.length ? "alert" : "", () => asideCards.length ? showCards("aside") : showTab("scan")),
    funnelCard("PSA submit queue", String(sub.cards || 0),
      sub.cards ? `${amount(sub.net) >= 0 ? "+" : "-"}${moneyShort(Math.abs(amount(sub.net)))} est. net after fees` : "Mark cards to submit",
      sub.cards ? "accent" : "", () => showCards("submit", "", "", "psa10")),
    funnelCard("Worth grading", String(worthCards.length),
      closerCards.length ? `${closerCards.length} also need a 600 dpi closer look` : "Judged profitable after fee",
      worthCards.length ? "good" : "", () => showCards("worth", "", "", "psa10")),
    funnelCard("Needs attention", String(reviewCards.length + dupCards.length),
      [reviewCards.length && `${reviewCards.length} to review`, dupCards.length && `${dupCards.length} duplicate?`].filter(Boolean).join(" \u00b7 ") || "All clear",
      (reviewCards.length + dupCards.length) ? "warn" : "", () => showCards(dupCards.length && !reviewCards.length ? "undecided" : "review")));

  const children = [hero, funnel];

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

  if (!all.length) {
    children.push(h("section", { className: "panel" },
      h("h2", {}, "Welcome to Card Grading"),
      h("p", {}, "Load a stack into the feeder or import a folder of scans on the Scan tab to start cataloging, measuring, pricing, and AI grading your collection.")));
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
