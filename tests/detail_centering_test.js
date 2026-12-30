"use strict";
// Focused Node regression suite for web centering overlay and panel behavior in detail.js.
// Covers modern and legacy inspect_card contracts, malformed metadata
// rejection, legacy compatibility controls, and amber caution styling in styles.css.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");
const DETAIL_PATH = path.join(ROOT, "src/card_grading/app_static/js/detail.js");
const STYLES_PATH = path.join(ROOT, "src/card_grading/app_static/styles.css");

function makeElement(tag, id = "") {
  const classes = new Set();
  const kept = {
    id,
    tagName: String(tag).toUpperCase(),
    className: "",
    textContent: "",
    value: "",
    hidden: false,
    disabled: false,
    checked: false,
    open: false,
    dataset: {},
    style: {},
    attrs: {},
    children: [],
    classList: {
      add(...xs) { xs.forEach(x => { if (x) classes.add(x); }); },
      remove(...xs) { xs.forEach(x => classes.delete(x)); },
      toggle(x, force) {
        if (force === undefined) {
          if (classes.has(x)) { classes.delete(x); return false; }
          classes.add(x); return true;
        }
        if (force) classes.add(x); else classes.delete(x);
        return !!force;
      },
      contains(x) { return classes.has(x); },
      list() { return [...classes]; },
    },
    setAttribute(k, v) { kept.attrs[k] = String(v); kept[k] = String(v); },
    getAttribute(k) { return kept.attrs[k] ?? null; },
    replaceChildren(...xs) { kept.children = xs.flat().filter(x => x != null && x !== false); },
    append(...xs) { kept.children.push(...xs.flat().filter(x => x != null && x !== false)); },
    prepend(...xs) { kept.children.unshift(...xs.flat().filter(x => x != null && x !== false)); },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  return new Proxy(kept, {
    get(target, prop) {
      if (prop in target) return target[prop];
      if (typeof prop === "symbol" || prop === "then") return undefined;
      return () => undefined;
    },
    set(target, prop, value) {
      target[prop] = value;
      return true;
    },
  });
}

function createHarness() {
  const byId = new Map();
  const $ = id => {
    if (!byId.has(id)) byId.set(id, makeElement("div", id));
    return byId.get(id);
  };
  const h = (tag, props = {}, ...children) => {
    const el = makeElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === "className") {
        el.className = v;
        String(v).split(/\s+/).filter(Boolean).forEach(cls => el.classList.add(cls));
      } else {
        el.setAttribute(k, v);
      }
    }
    el.children = children.flat().filter(x => x != null && x !== false);
    return el;
  };
  const svgEl = (tag, attrs = {}) => {
    const el = makeElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
    return el;
  };

  const ctx = {
    $, h, svgEl, console,
    PRICE_FIELDS: [],
    TRIAGE_OPTIONS: [],
    STAGE_MODES: [{ key: "card", label: "Card" }, { key: "centering", label: "Centering" }],
    CORNERS: [["tl", "TL", "top-left"], ["tr", "TR", "top-right"], ["bl", "BL", "bottom-left"], ["br", "BR", "bottom-right"]],
    identityFields: ["year", "brand", "card_number", "player"],
    aiGradingPaused: c => c.grade_review?.ai_paused === true || !!c._cov?.held,
    state: { library: "test-lib", cards: [], home: { source: { key: "lib-key-1" } } },
    inspectCache: {},
    overlayOn: true,
    selected: null,
    detailList: [],
    view: [],
    stageMode: "centering",
    loupeSide: "front",
    lastSidesKey: "",
    lastLoupeKey: "",
    autoNext: null,
    libraryChanged: false,
    refreshPending: false,
    activeEvidence: null,
    aiGradingCard: false,
    held: false,
    secondClick: false,
    stateRequest: 0,
    appliedRequest: 0,
    turns: {},
    centerCards: () => new Map(),
    nice: s => s ? s[0].toUpperCase() + s.slice(1) : "",
    allows: g => Number(g) >= 10 ? "a 10" : "a PSA " + g,
    scanVersion: c => c?.image_revision || "v1",
    document: {
      getElementById: $,
      body: makeElement("body", "body"),
      querySelector: () => makeElement("main"),
      querySelectorAll: () => [],
    },
    window: { confirm: () => false },
    Intl, Math, Number, Object, Array, String, Set, Map, WeakMap, JSON, RegExp, Error, TypeError, Promise,
    setTimeout, clearTimeout, encodeURIComponent, parseFloat, parseInt, isNaN, isFinite,
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(DETAIL_PATH, "utf8"), ctx, { filename: "detail.js" });
  return { ctx, $ };
}

function words(node) {
  if (node == null || node === false) return "";
  if (typeof node !== "object") return String(node);
  return [node.textContent, ...node.children.map(words)].filter(Boolean).join(" | ");
}

function findTag(node, tag) {
  if (!node || typeof node !== "object") return [];
  const want = String(tag).toUpperCase();
  return [
    ...(node.tagName === want ? [node] : []),
    ...(Array.isArray(node.children) ? node.children.flatMap(child => findTag(child, want)) : []),
  ];
}

function runTest(name, fn) {
  try {
    fn();
    return { name, ok: true };
  } catch (err) {
    return { name, ok: false, error: err };
  }
}

const tests = [
  // ---- Canonical Python splits & banker's rounding ----
  ["modern_bankers_rounding_and_near_ties", () => {
    const { ctx, $ } = createHarness();

    // 105/95 -> 52.5 -> canonical "52/48"; 121/79 -> 60.5 -> canonical "60/40"
    const card = {
      card_id: "C-525", front_file: "images/f.jpg", back_file: "images/b.jpg",
      centering_left_right: "52/48", centering_top_bottom: "60/40", centering_worst: "60",
      centring_grade: "10", grade_review: { action: "none", edge_status: "clear" },
    };
    const modern = {
      measured: true, observed_borders: true,
      width: 1528, height: 2128, left: 105, right: 95, top: 121, bottom: 79,
      left_ratio: 52.5, top_ratio: 60.5,
      left_right: "52/48", top_bottom: "60/40",
    };
    ctx.inspectCache[ctx.inspectCacheKey(card)] = modern;
    ctx.drawOverlay(modern, card);
    ctx.renderCenteringBars(card);
    const g = ctx.validatedInspect(modern, card);
    assert.ok(g, "Valid modern payload must pass validation");
    assert.equal(ctx.inspectComparison(g, card).differs, false, "Exact canonical split must not trigger diff");
    assert.match($("overlay-hud").textContent, /L\/R 52\/48 \(105px \/ 95px\)/);
    assert.match($("overlay-hud").textContent, /T\/B 60\/40 \(121px \/ 79px\)/);
    assert.doesNotMatch($("overlay-hud").textContent, /This scan|Saved|53\/47|61\/39/);
    assert.equal($("overlay-hud").classList.contains("warn"), false);
    assert.doesNotMatch(words($("centering-panel")), /This scan differs/);

    // 123/77 -> 61.5 -> canonical "62/38"
    const card62 = { ...card, card_id: "C-615", centering_top_bottom: "62/38", centering_worst: "62", centring_grade: "9" };
    const modern62 = { ...modern, top: 123, bottom: 77, top_ratio: 61.5, top_bottom: "62/38" };
    ctx.inspectCache[ctx.inspectCacheKey(card62)] = modern62;
    ctx.drawOverlay(modern62, card62);
    assert.equal(ctx.inspectComparison(ctx.validatedInspect(modern62, card62), card62).differs, false);
    assert.match($("overlay-hud").textContent, /T\/B 62\/38 \(123px \/ 77px\)/);

    // Near-tie that rounds BEFORE 1-decimal display: 104/94 -> 52.525... -> left_ratio 52.5, left_right "53/47"
    const card53 = { ...card, card_id: "C-5252", centering_left_right: "53/47", centering_top_bottom: "50/50", centering_worst: "53" };
    const modernNearTie = {
      measured: true, observed_borders: true,
      width: 1528, height: 2128, left: 104, right: 94, top: 100, bottom: 100,
      left_ratio: 52.5, top_ratio: 50.0,
      left_right: "53/47", top_bottom: "50/50",
    };
    const gNear = ctx.validatedInspect(modernNearTie, card53);
    assert.ok(gNear, "Near-tie 52.5 -> 53/47 must pass validation");
    assert.equal(ctx.inspectComparison(gNear, card53).differs, false, "Matching canonical near-tie must not differ");
    ctx.drawOverlay(modernNearTie, card53);
    assert.match($("overlay-hud").textContent, /L\/R 53\/47 \(104px \/ 94px\)/);
    // Comparing that exact same 53/47 scan against a saved 52/48 card MUST report a diff!
    const cardSaved52 = { ...card53, card_id: "C-diff52", centering_left_right: "52/48" };
    assert.equal(ctx.inspectComparison(gNear, cardSaved52).differs, true, "Canonical 53/47 must differ from saved 52/48");
    ctx.drawOverlay(modernNearTie, cardSaved52);
    assert.match($("overlay-hud").textContent, /This scan.*L\/R 53\/47.*Saved L\/R 52\/48/);

    // Framed near-tie: 52.5 with canonical "53/47" vs "52/48" both valid and respected verbatim
    const framedNearTie = {
      measured: true, observed_borders: true, framed: true,
      width: 770, height: 1062, left: 30, right: 30, top: 215, bottom: 35,
      left_ratio: 50.0, top_ratio: 52.5,
      left_right: "50/50", top_bottom: "53/47",
    };
    const gFramedNear = ctx.validatedInspect(framedNearTie, card53);
    assert.ok(gFramedNear, "Framed near-tie 52.5 -> 53/47 must be accepted");
    ctx.drawOverlay(framedNearTie, { ...card53, centering_left_right: "50/50", centering_top_bottom: "53/47" });
    assert.match($("overlay-hud").textContent, /T\/B 53\/47/);
    assert.doesNotMatch($("overlay-hud").textContent, /This scan|Saved/);
  }],

  ["legacy_bankers_rounding_control", () => {
    const { ctx, $ } = createHarness();
    // Probe 3A legacy payload (no observed_borders, no left_right/top_bottom)
    const card = {
      card_id: "C-525-leg", front_file: "images/f.jpg", back_file: "images/b.jpg",
      centering_left_right: "52/48", centering_top_bottom: "50/50", centering_worst: "52",
      centring_grade: "10", grade_review: { action: "none", edge_status: "clear" },
    };
    const legacy = {
      measured: true, width: 1528, height: 2128, left: 105, right: 95, top: 100, bottom: 100,
      left_ratio: 52.5, top_ratio: 50.0,
    };
    ctx.inspectCache[ctx.inspectCacheKey(card)] = legacy;
    ctx.drawOverlay(legacy, card);
    ctx.renderCenteringBars(card);
    assert.equal(ctx.inspectComparison(ctx.validatedInspect(legacy, card), card).differs, false);
    assert.match($("overlay-hud").textContent, /L\/R 52\/48 \(105px \/ 95px\)/);
    assert.doesNotMatch($("overlay-hud").textContent, /53\/47|This scan|Saved/);
    assert.doesNotMatch(words($("centering-panel")), /This scan differs/);
  }],

  // ---- Legacy vs Modern inferred_edge ----
  ["legacy_inferred_edge_never_projects_estimated_border", () => {
    const { ctx, $ } = createHarness();
    // Probe 3B legacy payload: top=215 is an estimate, NOT the actual white rule at y=35
    const card = {
      card_id: "F1-leg", front_file: "images/f.jpg",
      centering_left_right: "50/50", centering_top_bottom: "50/50", centering_worst: "50",
      centering_inferred: "top", centring_grade: "10",
      grade_review: { action: "rescan", edge_status: "clear" },
    };
    const legacyInferred = {
      measured: true, width: 770, height: 880, left: 30, right: 30, top: 215, bottom: 35,
      left_ratio: 50.0, top_ratio: 50.0, inferred_edge: "top", framed: true,
    };
    ctx.inspectCache[ctx.inspectCacheKey(card)] = legacyInferred;
    ctx.drawOverlay(legacyInferred, card);
    ctx.renderCenteringBars(card);
    assert.equal($("center-svg").children.length, 0, "Legacy inferred_edge must not project unknown border onto SVG");
    assert.equal($("center-svg").classList.contains("on"), false);
    assert.match($("overlay-hud").textContent, /Adjusted for the printed frame.*Estimated top margin.*T\/B 50\/50.*est\. 215px/);
    assert.equal($("overlay-hud").classList.contains("warn"), true);
    const panel = words($("centering-panel"));
    assert.match(panel, /printed-frame design adjustment|printed frame/i);
    assert.match(panel, /est\. 215/);
    assert.match(panel, /omitted|not projected/i);
    assert.doesNotMatch(panel, /The guides show this scan only/);

    // Existing page_harness.js line 2087 contract must still pass!
    ctx.drawOverlay({
      measured: true, width: 750, height: 1050, left: 1, right: 99, top: 30, bottom: 70,
      left_ratio: 1, top_ratio: 30, framed: true, inferred_edge: "top",
    }, {});
    assert.equal($("center-svg").children.length, 0);
    assert.match($("overlay-hud").textContent, /Adjusted for the printed frame.*Estimated top margin.*L\/R 1\/99.*T\/B 30\/70/);
  }],

  ["modern_inferred_edge_projects_visible_widths_only_with_amber_and_distinct_labels", () => {
    const { ctx, $ } = createHarness();
    for (const [side, box] of [
      ["top", { width: 770, height: 880, left: 30, right: 30, top: 35, bottom: 35, alignment: { width: 750, height: 870, matrix: [1, 0, 0, 1, 10, 0] } }],
      ["bottom", { width: 770, height: 880, left: 30, right: 30, top: 35, bottom: 35, alignment: { width: 750, height: 870, matrix: [1, 0, 0, 1, 10, 10] } }],
      ["left", { width: 880, height: 770, left: 35, right: 35, top: 30, bottom: 30, alignment: { width: 870, height: 750, matrix: [1, 0, 0, 1, 0, 10] } }],
      ["right", { width: 880, height: 770, left: 35, right: 35, top: 30, bottom: 30, alignment: { width: 870, height: 750, matrix: [1, 0, 0, 1, 10, 10] } }],
    ]) {
      const card = {
        card_id: "F1-mod-" + side, front_file: "images/f.jpg",
        centering_left_right: "50/50", centering_top_bottom: "50/50", centering_worst: "50",
        centering_inferred: side, centring_grade: "10",
        grade_review: { action: "rescan", edge_status: "clear" },
      };
      const modernInferred = {
        measured: true, observed_borders: true, framed: true,
        ...box,
        left_right: "50/50", top_bottom: "50/50", left_ratio: 50.0, top_ratio: 50.0,
        feed_edge: side, inferred_edge: side,
      };
      ctx.inspectCache[ctx.inspectCacheKey(card)] = modernInferred;
      ctx.drawOverlay(modernInferred, card);
      ctx.renderCenteringBars(card);

      assert.equal($("center-svg").classList.contains("on"), true);
      const guides = $("center-svg").children[0];
      assert.equal(guides.attrs.transform, "matrix(" + box.alignment.matrix.join(" ") + ")");
      const rects = findTag(guides, "rect");
      const lines = findTag(guides, "line");
      // Exactly 1 amber border rect and 1 amber guide line (on the inferred side), 3 green
      const amberLines = lines.filter(l => l.attrs.stroke === "#ffbf62");
      const greenLines = lines.filter(l => l.attrs.stroke === "#3ecf9a");
      assert.equal(amberLines.length, 1, `Expected 1 amber line for modern inferred ${side}`);
      assert.equal(greenLines.length, 3, `Expected 3 green lines for modern inferred ${side}`);
      const borderRects = rects.slice(0, 4);
      assert.equal(borderRects.filter(r => r.attrs.fill === "rgba(255, 191, 98, 0.22)").length, 1);
      // Inner art box uses real visible 35px rule, not fabricated 215px
      const innerRect = rects[4];
      if (side === "top" || side === "bottom") {
        assert.equal(Number(innerRect.attrs.y), 35);
      } else {
        assert.equal(Number(innerRect.attrs.x), 35);
      }
      // HUD and panel distinctly label visible pixel widths vs provisional design-based ratio
      const hud = $("overlay-hud").textContent;
      assert.equal($("overlay-hud").classList.contains("warn"), true);
      assert.match(hud, new RegExp(`Adjusted for the printed frame.*Estimated ${side} margin.*provisional design-based ratio`));
      assert.match(hud, /provisional 50\/50 \(visible 35px \/ 35px\)/);
      const panel = words($("centering-panel"));
      assert.match(panel, new RegExp(`Estimated ${side} margin · provisional design-based ratio`));
      assert.match(panel, /provisional 50\/50 \(visible 35 \/ 35 px\)/);
      assert.match(panel, /printed-frame design adjustment/i);
      assert.match(panel, /Visible pixel widths/i);
      assert.doesNotMatch(panel, /Visible borders only · .* edge may be clipped/);
      const note = findTag($("centering-panel"), "div").find(d => d.attrs.role === "note");
      assert.ok(note && note.classList.contains("exposure-review") && note.classList.contains("warn"));
    }

    // Modern inferred_edge clipped right to the white rule (0 visible border pixels) is still valid.
    const zeroTop = {
      measured: true, observed_borders: true, framed: true,
      width: 770, height: 845, left: 30, right: 30, top: 0, bottom: 35,
      left_right: "50/50", top_bottom: "50/50", left_ratio: 50.0, top_ratio: 50.0,
      feed_edge: "top", inferred_edge: "top",
    };
    const zeroCard = {
      card_id: "F1-zero", front_file: "images/f.jpg", centering_left_right: "50/50",
      centering_top_bottom: "50/50", centering_inferred: "top", centring_grade: "10",
    };
    ctx.inspectCache[ctx.inspectCacheKey(zeroCard)] = zeroTop;
    ctx.drawOverlay(zeroTop, zeroCard);
    ctx.renderCenteringBars(zeroCard);
    assert.equal(findTag($("center-svg"), "line").filter(l => l.attrs.stroke === "#ffbf62").length, 1);
    assert.match($("overlay-hud").textContent, /provisional 50\/50 \(visible 0px \/ 35px\)/);
  }],

  // ---- feed_edge on intact printed frame, uncertain_edge, framed/saved context when HUD hidden ----
  ["modern_feed_edge_on_intact_printed_frame_drops_stale_saved_cropped", () => {
    const { ctx, $ } = createHarness();
    const card = {
      card_id: "FB-intact", front_file: "images/f.jpg",
      centering_left_right: "50/50", centering_top_bottom: "50/50", centering_worst: "50",
      centering_cropped: "top", // stale legacy label on saved card!
      centring_grade: "10",
      grade_review: { action: "inspect", edge_status: "clear" },
    };
    const modernIntact = {
      measured: true, observed_borders: true, framed: true,
      width: 770, height: 1062, left: 30, right: 30, top: 215, bottom: 35,
      left_right: "50/50", top_bottom: "50/50", left_ratio: 50.0, top_ratio: 50.0,
      feed_edge: "right", // rotated pass! no cropped_edge, no inferred_edge
    };
    const g = ctx.validatedInspect(modernIntact, card);
    assert.ok(g);
    assert.equal(g.cropped, "", "Modern exposure must NOT inherit stale card.centering_cropped");
    assert.equal(g.inferred, "");
    assert.equal(g.feed, "right");
    ctx.inspectCache[ctx.inspectCacheKey(card)] = modernIntact;
    ctx.drawOverlay(modernIntact, card);
    ctx.renderCenteringBars(card);

    // Amber caution on feed_edge ("right") only, 3 green sides
    const lines = findTag($("center-svg"), "line");
    assert.equal(lines.filter(l => l.attrs.stroke === "#ffbf62").length, 1);
    assert.equal(lines.filter(l => l.attrs.stroke === "#3ecf9a").length, 3);
    assert.equal($("overlay-hud").classList.contains("warn"), true);
    assert.match($("overlay-hud").textContent, /Adjusted for the printed frame.*Right feed edge · printed frame intact/);
    assert.doesNotMatch($("overlay-hud").textContent, /Top edge may be clipped|T\/B visible/);

    // Centering panel (exposure-review hides HUD via CSS) MUST convey intact frame, design adjustment, and stale saved context
    const panel = words($("centering-panel"));
    assert.match(panel, /Printed frame intact · right feed edge/);
    assert.match(panel, /printed-frame design adjustment/i);
    assert.match(panel, /Saved provisional centering is L\/R 50\/50 · T\/B 50\/50/);
    assert.doesNotMatch(panel, /Visible borders only · top edge may be clipped/);
    const note = findTag($("centering-panel"), "div").find(d => d.attrs.role === "note");
    assert.ok(note && note.classList.contains("exposure-review") && note.classList.contains("warn"));

    // Modern clean plain exposure on a card with stale saved centering_cropped does NOT inherit cropped_edge
    // and clearly distinguishes this scan from the saved provisional pass.
    const cleanPlain = {
      measured: true, observed_borders: true,
      width: 1528, height: 2128, left: 100, right: 100, top: 100, bottom: 100,
      left_right: "50/50", top_bottom: "50/50", left_ratio: 50.0, top_ratio: 50.0,
    };
    const gClean = ctx.validatedInspect(cleanPlain, card);
    assert.ok(gClean && gClean.cropped === "");
    ctx.inspectCache[ctx.inspectCacheKey(card)] = cleanPlain;
    ctx.drawOverlay(cleanPlain, card);
    ctx.renderCenteringBars(card);
    assert.equal(findTag($("center-svg"), "line").filter(l => l.attrs.stroke === "#3ecf9a").length, 4);
    assert.match(words($("centering-panel")), /This scan · all four borders visible.*Saved provisional centering is L\/R 50\/50 · T\/B 50\/50/);
  }],

  ["modern_uncertain_edge_cannot_guess_a_side", () => {
    const { ctx, $ } = createHarness();
    const card = {
      card_id: "U-1", front_file: "images/f.jpg",
      centering_left_right: "50/50", centering_top_bottom: "50/50", centering_worst: "50",
      centering_cropped: "top", // stale legacy label must NOT cause guessing "top"!
      centring_grade: "10",
    };
    const modernUncertain = {
      measured: true, observed_borders: true,
      width: 1500, height: 2100, left: 100, right: 100, top: 100, bottom: 100,
      left_right: "50/50", top_bottom: "50/50", left_ratio: 50.0, top_ratio: 50.0,
      uncertain_edge: true,
    };
    const g = ctx.validatedInspect(modernUncertain, card);
    assert.ok(g);
    assert.equal(g.uncertain, true);
    assert.equal(g.cropped, "", "uncertain_edge must not carry saved centering_cropped");
    assert.equal(g.feed, "");
    ctx.inspectCache[ctx.inspectCacheKey(card)] = modernUncertain;
    ctx.drawOverlay(modernUncertain, card);
    ctx.renderCenteringBars(card);

    // ALL 4 border lines + inner art box stroke must be amber (never picking one side!)
    const lines = findTag($("center-svg"), "line");
    assert.equal(lines.length, 4);
    assert.ok(lines.every(l => l.attrs.stroke === "#ffbf62"), "All 4 lines must be amber when feed edge is uncertain");
    const rects = findTag($("center-svg"), "rect");
    assert.ok(rects.slice(0, 4).every(r => r.attrs.fill === "rgba(255, 191, 98, 0.22)"));
    assert.equal(rects[5].attrs.stroke, "#ffbf62", "Inner box highlight must be amber when feed edge is uncertain");

    const hud = $("overlay-hud").textContent;
    assert.equal($("overlay-hud").classList.contains("warn"), true);
    assert.match(hud, /Feed edge uncertain · provisional.*L\/R visible 50\/50.*T\/B visible 50\/50/);
    assert.doesNotMatch(hud, /top edge|bottom edge|left edge|right edge/i);

    const note = findTag($("centering-panel"), "div").find(d => d.attrs.role === "note");
    assert.ok(note && note.classList.contains("exposure-review") && note.classList.contains("warn"));
    const noteText = words(note);
    assert.match(noteText, /Feed edge uncertain/);
    assert.match(noteText, /Multiple sides could have entered the scanner first/);
    assert.doesNotMatch(noteText, /top edge may be clipped|top border may extend/i);

    // Framed uncertain_edge conveys BOTH design adjustment AND no guessed side
    const framedUncertain = {
      ...modernUncertain, framed: true,
      left: 30, right: 30, top: 215, bottom: 35,
    };
    ctx.inspectCache[ctx.inspectCacheKey(card)] = framedUncertain;
    ctx.drawOverlay(framedUncertain, card);
    ctx.renderCenteringBars(card);
    const framedNote = words(findTag($("centering-panel"), "div").find(d => d.attrs.role === "note"));
    assert.match(framedNote, /Feed edge uncertain/);
    assert.match(framedNote, /printed-frame design adjustment/i);
    assert.match(framedNote, /visible 215 \/ 35 px/);
  }],

  ["legacy_framed_cropped_conveys_design_adjustment_even_when_hud_hidden", () => {
    const { ctx, $ } = createHarness();
    // Probe 3C: legacy framed=true + cropped_edge="top", HUD hidden by CSS :has(.exposure-review)
    const card = {
      card_id: "FB1", front_file: "images/f.jpg",
      centering_left_right: "50/50", centering_top_bottom: "50/50", centering_worst: "50",
      centering_cropped: "top", centring_grade: "10",
      grade_review: { action: "inspect", edge_status: "clear" },
    };
    const inspect3C = {
      measured: true, width: 770, height: 1062, left: 30, right: 30, top: 215, bottom: 35,
      left_ratio: 50.0, top_ratio: 50.0, cropped_edge: "top", framed: true,
    };
    ctx.inspectCache[ctx.inspectCacheKey(card)] = inspect3C;
    ctx.drawOverlay(inspect3C, card);
    ctx.renderCenteringBars(card);
    const note = findTag($("centering-panel"), "div").find(d => d.attrs.role === "note");
    assert.ok(note && note.classList.contains("exposure-review") && note.classList.contains("warn"));
    const noteText = words(note);
    assert.match(noteText, /Visible borders only · top edge may be clipped/);
    assert.match(noteText, /printed-frame design adjustment/i);
    assert.match(noteText, /The guides show this scan only/);
  }],

  // ---- No favorable PSA band when centring_grade empty or grade held ----
  ["no_favorable_psa_band_when_centring_grade_empty_or_grade_held", () => {
    const { ctx, $ } = createHarness();
    const base = {
      card_id: "H-base", front_file: "images/f.jpg", back_file: "images/b.jpg",
      centering_left_right: "50/50", centering_top_bottom: "50/50", centering_worst: "50",
      centring_grade: "10",
      grade_review: { action: "inspect", edge_status: "clear", ai_paused: true },
    };
    const heldCases = [
      ["centring_grade empty string", { centring_grade: "" }],
      ["centring_grade null", { centring_grade: null }],
      ["centring_grade invalid", { centring_grade: "11" }],
      ["edge_review with empty centring_grade", { centring_grade: "", edge_review: "front top edge at 50% from left" }],
      ["edge_review even with stale centring_grade", { edge_review: "front top edge at 50% from left" }],
      ["corner_tip_review with empty centring_grade", { centring_grade: "", corner_tip_review: "front top-left corner" }],
      ["corner_tip_review even with stale centring_grade", { corner_tip_review: "front top-left corner" }],
      ["repeated_margin_review", { repeated_margin_review: "yes" }],
      ["backing_clearance_review", { backing_clearance_review: "yes" }],
      ["submission_evidence_review", { submission_evidence_review: "yes" }],
      ["feed_cut_before_edit", { feed_cut_before_edit: "cut" }],
      ["backing_conflicts centering", { backing_conflicts: "front centering" }],
      ["backing_conflicts corner", { backing_conflicts: "back top-left" }],
      ["backing_sites print", { backing_sites: "print" }],
      ["backing_sites positions", { backing_sites: "positions" }],
      ["backing_sites alignment", { backing_sites: "alignment" }],
      ["backing_sites pair", { backing_sites: "pair" }],
      ["backing_sites missing", { backing_sites: "missing" }],
      ["backing_sites scale", { backing_sites: "scale" }],
      ["backing_sites unverified", { backing_sites: "unverified" }],
      ["unpaired front_backing", { front_backing: JSON.stringify({ paired: false, dpi: 600 }) }],
      ["dpi mismatch front_backing", { dpi: "600", front_backing: JSON.stringify({ paired: true, dpi: 300 }) }],
      ["padded back_backing", { back_backing: JSON.stringify({ paired: true, issue: "padding", dpi: 600 }) }],
      ["malformed front_backing JSON", { front_backing: "{" }],
      ["rescan_blocked", { rescan_blocked: "Check feeder positions" }],
      ["position_conflict", { position_conflict: "yes" }],
      ["position_review", { position_review: "yes" }],
      ["pending second_look yes", { second_look: "yes" }],
      ["pending second_look review", { second_look: "review" }],
      ["repeated front/back file", { back_file: "images/f.jpg" }],
      ["disputed return conflict", { grading_status: "conflict" }],
      ["disputed return grading_conflict", { grading_conflict: "Check original" }],
      ["disputed returned specimen", { grading_status: "returned", specimen_id: "S-1" }],
      ["pair capture_checks", { capture_checks: JSON.stringify([{ code: "pair", side: "front" }]) }],
      ["reuse capture_checks", { capture_checks: JSON.stringify([{ code: "reuse", side: "front" }]) }],
      ["different cards note", { note: "front and back may be of different cards" }],
      ["malformed grade_review", { grade_review: null }],
    ];

    for (const [label, extra] of heldCases) {
      const card = { ...base, ...extra };
      const st = ctx.savedCenteringState(card);
      assert.equal(st.held, true, `${label}: savedCenteringState.held should be true`);
      ctx.renderCenteringBars(card);
      const text = words($("centering-panel"));
      assert.match(text, /Under review/, `${label}: panel should indicate Under review`);
      assert.doesNotMatch(text, /PSA 10 ok|PSA 9 max|PSA 8 max|Centering allows/, `${label}: must never show favorable PSA band`);

      // Also verify inspectSummary conveys held saved state when HUD is hidden
      const mod = {
        measured: true, observed_borders: true, framed: true,
        width: 770, height: 1062, left: 30, right: 30, top: 215, bottom: 35,
        left_right: "50/50", top_bottom: "50/50", left_ratio: 50.0, top_ratio: 50.0,
      };
      ctx.inspectCache[ctx.inspectCacheKey(card)] = mod;
      ctx.drawOverlay(mod, card);
      ctx.renderCenteringBars(card);
      assert.match($("overlay-hud").textContent, /Saved centering under review/);
      assert.match(words($("centering-panel")), /Saved centering is under review.*this scan only/i);
      assert.match(words($("centering-panel")), /printed-frame design adjustment/i);
    }

    // Controls: unmeasured card with centring_grade: "" is NOT falsely "Under review",
    // and valid unheld cards DO render their PSA band.
    const unmeasured = { card_id: "U-0", front_file: "images/f.jpg", centering_left_right: "", centering_top_bottom: "", centring_grade: "" };
    assert.equal(ctx.savedCenteringState(unmeasured).held, false);
    ctx.renderCenteringBars(unmeasured);
    assert.match(words($("centering-panel")), /No saved ratios/);
    assert.doesNotMatch(words($("centering-panel")), /Under review|PSA 10 ok/);

    const clean = { ...base, card_id: "OK-1", centring_grade: "10", grade_review: { action: "none", edge_status: "clear", ai_paused: false } };
    assert.equal(ctx.savedCenteringState(clean).held, false);
    ctx.renderCenteringBars(clean);
    assert.match(words($("centering-panel")), /Centering allows a 10.*PSA 10 ok/);

    const cleanBackingNone = { ...clean, backing_conflicts: "none" };
    assert.equal(ctx.savedCenteringState(cleanBackingNone).held, false);

    // Also verify integration when inspection.ts helpers (backingCoverage / disputedReturn) are present in scope.
    ctx.backingCoverage = c => c._cov || null;
    ctx.disputedReturn = c => !!c._disputed;
    assert.equal(ctx.savedCenteringState({ ...clean, _cov: { inconsistent: true } }).held, true);
    assert.equal(ctx.savedCenteringState({ ...clean, _cov: { conflicts: ["front centering"] } }).held, true);
    assert.equal(ctx.savedCenteringState({ ...clean, _cov: { front: { issue: "padding", paired: true } } }).held, true);
    assert.equal(ctx.savedCenteringState({ ...clean, _disputed: true }).held, true);
    assert.equal(ctx.savedCenteringState({ ...clean, _cov: { supported: ["front top-left"], inconsistent: false, conflicts: [] } }).held, false);
  }],

  // ---- Malformed & inconsistent metadata validation ----
  ["rejects_malformed_and_inconsistent_modern_and_legacy_metadata", () => {
    const { ctx, $ } = createHarness();
    const card = { card_id: "V-1", front_file: "images/f.jpg", centering_left_right: "50/50", centering_top_bottom: "50/50", centring_grade: "10" };
    const goodPlain = {
      measured: true, observed_borders: true,
      width: 1528, height: 2128, left: 105, right: 95, top: 100, bottom: 100,
      left_ratio: 52.5, top_ratio: 50.0,
      left_right: "52/48", top_bottom: "50/50",
    };
    const goodFramed = {
      measured: true, observed_borders: true, framed: true,
      width: 770, height: 880, left: 30, right: 30, top: 35, bottom: 35,
      left_ratio: 50.0, top_ratio: 50.0,
      left_right: "50/50", top_bottom: "50/50",
      feed_edge: "top", inferred_edge: "top",
    };

    const badPayloads = [
      ["observed_borders false", { ...goodPlain, observed_borders: false }],
      ["observed_borders string", { ...goodPlain, observed_borders: "true" }],
      ["observed_borders null", { ...goodPlain, observed_borders: null }],
      ["modern missing left_right", { ...goodPlain, left_right: undefined }],
      ["modern missing top_bottom", { ...goodPlain, top_bottom: undefined }],
      ["canonical split bad sum", { ...goodPlain, left_right: "52/49" }],
      ["canonical split leading zero", { ...goodPlain, left_right: "05/95", left: 10, right: 190, left_ratio: 5.0 }],
      ["canonical split decimal", { ...goodPlain, left_right: "52.5/47.5" }],
      ["canonical split spaces", { ...goodPlain, left_right: "52 / 48" }],
      ["canonical split non-string", { ...goodPlain, left_right: 52 }],
      ["modern plain wrong tie break 105/95 -> 53/47", { ...goodPlain, left_right: "53/47" }],
      ["modern plain wrong near-tie 104/94 -> 52/48", { ...goodPlain, left: 104, right: 94, left_ratio: 52.5, left_right: "52/48" }],
      ["modern plain ratio off from pixels", { ...goodPlain, left_ratio: 52.6 }],
      ["modern plain fractional ratio", { ...goodPlain, left: 100, right: 100, left_ratio: 0.5, top_ratio: 0.5, left_right: "50/50" }],
      ["modern framed split disagrees with ratio 52.4 -> 53/47", { ...goodFramed, left_ratio: 52.4, left_right: "53/47" }],
      ["modern framed split disagrees with ratio 52.6 -> 52/48", { ...goodFramed, left_ratio: 52.6, left_right: "52/48" }],
      ["modern framed split disagrees with ratio 52.5 -> 54/46", { ...goodFramed, left_ratio: 52.5, left_right: "54/46" }],
      ["uncertain_edge non-boolean string", { ...goodPlain, uncertain_edge: "true" }],
      ["uncertain_edge non-boolean null", { ...goodPlain, uncertain_edge: null }],
      ["uncertain_edge + feed_edge", { ...goodPlain, uncertain_edge: true, feed_edge: "top" }],
      ["uncertain_edge + cropped_edge", { ...goodPlain, uncertain_edge: true, cropped_edge: "top" }],
      ["uncertain_edge + inferred_edge", { ...goodFramed, feed_edge: undefined, uncertain_edge: true }],
      ["feed_edge invalid string", { ...goodFramed, feed_edge: "center", inferred_edge: undefined }],
      ["feed_edge null", { ...goodFramed, feed_edge: null, inferred_edge: undefined }],
      ["feed_edge mismatch inferred_edge", { ...goodFramed, feed_edge: "bottom", inferred_edge: "top" }],
      ["feed_edge mismatch cropped_edge", { ...goodPlain, feed_edge: "bottom", cropped_edge: "top" }],
      ["feed_edge on plain without cropped_edge", { ...goodPlain, feed_edge: "top" }],
      ["both inferred_edge and cropped_edge", { ...goodFramed, cropped_edge: "top" }],
      ["inferred_edge on plain", { ...goodPlain, inferred_edge: "top" }],
      ["modern framed with cropped_edge", { ...goodFramed, inferred_edge: undefined, cropped_edge: "top" }],
      ["legacy partial left_right without top_bottom", {
        measured: true, width: 1528, height: 2128, left: 100, right: 100, top: 100, bottom: 100,
        left_ratio: 50.0, top_ratio: 50.0, left_right: "50/50",
      }],
    ];

    for (const [label, bad] of badPayloads) {
      assert.equal(ctx.validatedInspect(bad, card), null, `Malformed payload should be rejected: ${label}`);
      ctx.drawOverlay(bad, card);
      assert.equal($("center-svg").children.length, 0, `${label}: must draw no SVG guides`);
      assert.match($("overlay-hud").textContent, /invalid geometry/i, `${label}: HUD must report invalid geometry`);
    }
  }],

  // ---- Legacy controls from page_harness.js ----
  ["legacy_controls_and_linked_pass_behavior_preserved", () => {
    const { ctx, $ } = createHarness();
    const clippedSingle = {
      card_id: "clip-1", front_file: "images/f.jpg", centering_left_right: "50/50",
      centering_top_bottom: "45/55", centering_cropped: "top", centring_grade: "10", note: "cut",
    };
    const clippedInspect = {
      measured: true, width: 1528, height: 2030, left: 100, right: 100, top: 52, bottom: 64,
      left_ratio: 50.0, top_ratio: 44.8, cropped_edge: "top",
    };
    ctx.inspectCache[ctx.inspectCacheKey(clippedSingle)] = clippedInspect;
    ctx.drawOverlay(clippedInspect, clippedSingle);
    ctx.renderCenteringBars(clippedSingle);
    assert.match($("overlay-hud").textContent, /Top edge may be clipped · provisional.*L\/R 50\/50.*T\/B visible 45\/55/);
    const svgLines = findTag($("center-svg"), "line");
    assert.ok(svgLines.some(l => l.attrs.stroke === "#ffbf62") && svgLines.some(l => l.attrs.stroke === "#3ecf9a"));
    const panelText = words($("centering-panel"));
    assert.match(panelText, /Provisional.*Visible borders only · top edge may be clipped/);
    assert.doesNotMatch(panelText, /Centering allows 10|Top \/ Bottom.*PSA 10 ok/);

    const linkedPass = {
      card_id: "link-1", front_file: "images/f1.jpg", back_file: "images/b1.jpg",
      centering_left_right: "50/50", centering_top_bottom: "66/34", centring_grade: "8",
      corners_seen: "4", back_corners_seen: "4",
    };
    ctx.inspectCache[ctx.inspectCacheKey(linkedPass)] = clippedInspect;
    ctx.drawOverlay(clippedInspect, linkedPass);
    ctx.renderCenteringBars(linkedPass);
    assert.match($("overlay-hud").textContent, /This scan · Top edge may be clipped · provisional.*T\/B visible 45\/55.*Saved T\/B 66\/34/);
    const linkedText = words($("centering-panel"));
    assert.match(linkedText, /66 \/ 34.*This scan differs from saved centering.*45\/55.*saved result is L\/R 50\/50 · T\/B 66\/34.*linked scans/);

    // Legacy 0..1 fraction ratios without cropped_edge still inherit card.centering_cropped on plain scan
    const legacyInspect = {
      measured: true, width: 1528, height: 2030, left: 100, right: 100, top: 52, bottom: 64,
      left_ratio: 0.5, top_ratio: 0.448,
    };
    ctx.drawOverlay(legacyInspect, clippedSingle);
    assert.match($("overlay-hud").textContent, /Top edge may be clipped · provisional.*T\/B visible 45\/55/);
    ctx.drawOverlay(legacyInspect, linkedPass);
    assert.match($("overlay-hud").textContent, /This scan.*L\/R 50\/50.*T\/B 45\/55.*Saved T\/B 66\/34/);
  }],

  // ---- CSS amber/caution token contract ----
  ["styles_css_preserves_amber_caution_for_hud_and_exposure_review", () => {
    const css = fs.readFileSync(STYLES_PATH, "utf8");
    assert.match(css, /#centering-panel:has\(\.exposure-review\)\s*\+\s*\.overlay-hud\s*\{\s*display:\s*none;/);
    assert.match(css, /\.overlay-hud\.warn\b/);
    assert.match(css, /\.frame-preview\.warn\b/);
    assert.match(css, /var\(--warn-soft\)/);
  }],
];

let failed = 0;
for (const [name, fn] of tests) {
  const res = runTest(name, fn);
  if (res.ok) {
    console.log("PASS", name);
  } else {
    failed++;
    console.error("FAIL", name);
    console.error(" ", res.error.message);
  }
}
console.log(`\nTotal: ${tests.length - failed}/${tests.length} passed`);
if (failed) process.exit(1);
