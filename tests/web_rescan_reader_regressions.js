#!/usr/bin/env node
"use strict";
// Offline synthetic VM regression suite for web local rescan reading & review state:
// - Matches refresh, completion banner, rotation cache-busting, and subview preservation
// - Post-failure / post-receipt waitForLocalCards() duplicate-submission fence
// - Open Identification reload on changed shared_faces / pair_hint (and non-shared pair_hint safety)
// - Guided completion notice & rotation, including terminal/overtaken receipts and no-match outcomes
// Executes the compiled entry and the exact tool requested by the page, with zero network or scanner calls.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const zlib = require("node:zlib");
const path = require("node:path");
const vm = require("node:vm");

const ROOT = path.resolve(__dirname, "..");
const STATIC_DIR = path.join(ROOT, "src/card_grading/app_static");

// Exercise exactly the JavaScript a collector receives from the server.
const APP_SOURCE = zlib.gunzipSync(fs.readFileSync(path.join(STATIC_DIR, "compiled", "app.js.gz"))).toString("utf8");
const TOKEN = ["1", "2", "3", "4"].map(c => c.repeat(64)).join(".");

function createEnv(initialState) {
  let serverState = JSON.parse(JSON.stringify(initialState));
  let serverJobs = { scan: null, work: null, revision: "rev-1", feeder_revision: "", queue: { state: "idle", waiting: {}, cards: 0 } };
  let detailHandler = () => ({});
  let stateHandler = null;
  let postHandler = () => { throw new Error("unexpected POST"); };
  const posts = [];
  const requests = [];

  function matchesSelector(node, sel) {
    if (!node || typeof node !== "object") return false;
    if (sel === "img") return node.tagName === "IMG";
    if (sel === "[data-session-action]") return !!(node.dataset && "sessionAction" in node.dataset);
    if (sel === '[data-read="rescan"]') return node.dataset?.read === "rescan";
    if (sel === "[data-read]") return !!(node.dataset && "read" in node.dataset);
    if (sel === "select") return node.tagName === "SELECT";
    if (sel === "button, input, select") return ["BUTTON", "INPUT", "SELECT"].includes(node.tagName);
    if (sel === '[data-decision="confirm"]') return node.dataset?.decision === "confirm";
    return false;
  }

  function element(id, given) {
    const kept = Object.assign({
      id, value: "", hidden: false, checked: false, disabled: false, open: false, textContent: "", className: "",
      tagName: "DIV", dataset: {}, style: {}, children: [],
      classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
      querySelectorAll(selector) {
        const out = [];
        for (const child of this.children) {
          if (child && typeof child === "object") {
            if (matchesSelector(child, selector)) out.push(child);
            if (typeof child.querySelectorAll === "function") out.push(...child.querySelectorAll(selector));
          }
        }
        return out;
      },
      querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
      setAttribute(name, value) { kept[name] = String(value); },
      getAttribute(name) { return name in kept ? kept[name] : null; },
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }),
      replaceChildren(...nodes) { kept.children = nodes.flat().filter(n => n !== false && n != null); },
      append(...nodes) { kept.children.push(...nodes.flat().filter(n => n !== false && n != null)); },
      prepend(...nodes) { kept.children.unshift(...nodes.flat().filter(n => n !== false && n != null)); },
      showModal() { kept.open = true; },
      close() { kept.open = false; if (typeof kept.onclose === "function") kept.onclose(); },
    }, given);
    return new Proxy(kept, {
      get: (target, name) => name in target ? target[name] : typeof name === "symbol" || name === "then" ? undefined : () => undefined,
      set: (target, name, value) => { target[name] = value; return true; },
    });
  }

  const byId = new Map();
  const $ = id => byId.get(id) || byId.set(id, element(id)).get(id);
  const allNodes = node => !node || typeof node !== "object" ? [] : [node, ...(node.children || []).flatMap(allNodes)];
  const findById = id => [byId.get("identity-body"), byId.get("center-content")]
    .flatMap(allNodes).find(n => n.id === id) || $(id);
  $("identity-review").append($("identity-progress"), $("identity-filters"), $("identity-nav"), $("identity-body"), $("identity-message"));
  $("scan-center").append($("center-tabs"), $("center-message"), $("center-content"));
  const VIEWS = ["home", "scan", "cards", "sets", "tools"];
  const views = VIEWS.map(name => Object.assign($("view-" + name), { hidden: true }));
  const tabs = VIEWS.map(name => element("", { tagName: "BUTTON", dataset: { tab: name } }));
  const modes = ["grid", "backs", "table"].map(mode => element("", { tagName: "BUTTON", dataset: { mode } }));
  const lists = { ".view": views, "#tabs button": tabs, "#viewmode button": modes };
  const storage = {};
  const timers = [];

  const page = {
    console,
    crypto: require("node:crypto").webcrypto,
    URL,
    URLSearchParams,
    AbortSignal: globalThis.AbortSignal,
    document: {
      getElementById: findById,
      body: element("body", { tagName: "BODY" }),
      activeElement: element("", { tagName: "BODY" }),
      hidden: false,
      createElement: tag => element("", {
        tagName: String(tag).toUpperCase(),
        ...(tag === "img" ? { currentSrc: "", complete: true, naturalWidth: 300, naturalHeight: 420, decode: async () => {} } : {}),
      }),
      createElementNS: (_ns, tag) => element("", { tagName: String(tag) }),
      querySelectorAll: sel => lists[sel] || [],
      querySelector: () => null,
      addEventListener() {},
    },
    location: { hash: "", href: "http://127.0.0.1:8765/", search: "" },
    history: { replaceState(_d, _t, h) { page.location.hash = h; }, pushState(_d, _t, h) { page.location.hash = h; } },
    localStorage: {
      getItem: k => k in storage ? storage[k] : null,
      setItem: (k, v) => { storage[k] = String(v); },
      removeItem: k => { delete storage[k]; },
    },
    setTimeout(fn) { timers.push(fn); return timers.length; },
    clearTimeout() {},
    innerWidth: 1024,
    addEventListener() {},
    scrollTo() {},
    async fetch(url, opts = {}) {
      const str = String(url);
      const pathname = str.split("?")[0];
      assert.ok(!/^\/api\/(?:scan|scanners|calibration)/.test(pathname), "No scanner route may be called: " + pathname);
      requests.push({ url: str, method: opts.method || "GET" });
      if (opts.method === "POST") {
        const body = opts.body ? JSON.parse(opts.body) : {};
        posts.push({ url: pathname, body, headers: opts.headers || {} });
        const reply = await postHandler(pathname, body, opts);
        return { ok: true, status: 200, statusText: "OK", json: async () => JSON.parse(JSON.stringify(reply)) };
      }
      if (pathname === "/api/state") {
        const reply = stateHandler ? await stateHandler(serverState) : serverState;
        return { ok: true, status: 200, statusText: "OK", json: async () => JSON.parse(JSON.stringify(reply)) };
      }
      if (pathname === "/api/jobs") {
        return { ok: true, status: 200, statusText: "OK", json: async () => JSON.parse(JSON.stringify(serverJobs)) };
      }
      if (pathname === "/api/identities") {
        const reply = await detailHandler(str);
        return { ok: true, status: 200, statusText: "OK", json: async () => JSON.parse(JSON.stringify(reply)) };
      }
      if (pathname === "/api/rescans/alignment") {
        return { ok: true, status: 200, statusText: "OK", json: async () => ({ half_turn: [] }) };
      }
      if (pathname === "/api/ping") {
        return { ok: true, status: 200, statusText: "OK", json: async () => ({
          ok: true, app: "card-grading", version: 1, rescan_positions_v1: true,
          library_key: serverState.home.source.key,
        }) };
      }
      return { ok: true, status: 200, statusText: "OK", json: async () => ({}) };
    },
  };
  page.window = page;
  vm.createContext(page);
  page.document.head = {append(script) {
    const [, name, expected] = /^\/static\/([a-z-]+)\.([a-f0-9]{16})\.js$/.exec(script.src);
    const bytes = zlib.gunzipSync(fs.readFileSync(path.join(STATIC_DIR, "compiled", name + ".js.gz")));
    assert.equal(require("node:crypto").createHash("sha256").update(bytes).digest("hex").slice(0,16), expected);
    queueMicrotask(() => {
      vm.runInContext(bytes.toString(), page, {filename:name + ".js"});
      script.onload();
    });
  }};
  vm.runInContext(APP_SOURCE, page, { filename: "app-source.js" });

  const run = code => vm.runInContext(code, page);
  const words = node => typeof node === "object" && node ? (node.children || []).map(words).join(" ") : String(node ?? "");
  const findButton = (root, text) => allNodes(root).find(n => n.tagName === "BUTTON" && words(n).includes(text));
  const findSelect = (root, label) => allNodes(root).find(n => n.tagName === "SELECT" && n.ariaLabel === label);

  return {
    page, $, run, allNodes, words, findButton, findSelect, posts, requests, timers,
    setState(s) { serverState = JSON.parse(JSON.stringify(s)); },
    setJobs(j) { serverJobs = JSON.parse(JSON.stringify(j)); },
    setStateHandler(fn) { stateHandler = fn; },
    setPostHandler(fn) { postHandler = fn; },
    setDetailHandler(fn) { detailHandler = fn; },
  };
}

function baseState() {
  return {
    library: "/private/tmp/synth-lib",
    mac_reader_only: false,
    scanner: false,
    defaults: { resolution: 300, url: "", model: "", grader_url: "", grader_model: "" },
    settings: { fee: 25, min_gain: 20, keep_value: 50, auto: false, notify: false },
    totals: { cards: 1, value: "2.50" },
    submission: { cards: 0, fees: "0" },
    activity: { items: [], cursor: "" },
    sets: [],
    failed_scans: [],
    set_aside_scans: [],
    price_db: { sets: 1, guide_rows: 2, checklist_rows: 2, psa8_rows: 0, has_token: false, last_import: "" },
    reader: { reachable: false },
    grader: { reachable: false },
    jobs: { scan: null, work: null, revision: "rev-1", feeder_revision: "" },
    queue: { state: "idle", waiting: {}, cards: 0 },
    home: { source: { key: "lib-key-1" }, inbox: { items: [] }, loads: [], cleanup: null, storage: null },
    identity_queue: { local_reader: true, external_reader: false, items: [], confirmed: 1 },
    cards: [
      {
        card_id: "B", edit_version: "ver-B", batch: "Box1", scanned_at: "B",
        front_file: "images/B-front.jpg", back_file: "images/B-back.jpg",
        year: "1975", brand: "TOPPS", card_number: "320", player: "PETE ROSE",
        card_code: "1975-TOPPS-320-ROSE", read_by: "hand",
      },
      {
        card_id: "C", edit_version: "ver-C-pre", batch: "Box1", scanned_at: "C",
        front_file: "images/C-front.jpg", back_file: "images/C-back.jpg",
        second_look: "yes", rescan_target: "B", rescan_stamp: "B", rescan_code: "1975-TOPPS-320-ROSE",
        card_code: "", player: "", year: "", brand: "", card_number: "",
      },
    ],
    rescan_center: [
      {
        kind: "match", card_id: "C", target_id: "B", candidates: [],
        reason: "Identify this new scan before linking it to an original.",
        local_read_version: TOKEN, facts: [],
      },
    ],
    rescan_session: {
      total: 1, done: 0, retries: 0, accepted: 0, skipped: 0, aside: 0, step: "step-1", outcomes: [],
      current: {
        card_id: "B", scan_id: "C", phase: "identify",
        reason: "Front corners missing", locations: ["front top-left corner"],
        message: "Identify the new scan before comparing it.",
      },
      version: "sess-1",
    },
    scan_repairs: [],
  };
}

function postReadState(s, workJob = null) {
  const next = JSON.parse(JSON.stringify(s));
  next.jobs.revision = "rev-2";
  if (workJob) next.jobs.work = workJob;
  Object.assign(next.cards[1], {
    edit_version: "ver-C-post",
    second_look: "review",
    year: "1975", brand: "TOPPS", card_number: "320", player: "PETE ROSE",
    card_code: "1975-TOPPS-320-ROSE", read_by: "Mac", read_source: "device",
  });
  next.rescan_center = [
    {
      kind: "match", card_id: "C", target_id: "B", candidates: ["B"],
      reason: "Compare both faces and wear. Confirm the physical copy before linking.",
      facts: ["Front name · Pete Rose", "Back number · #320"],
    },
  ];
  next.rescan_session.current.phase = "compare";
  next.rescan_session.current.message = "Compare both faces and wear. Confirm the physical copy before linking.";
  next.rescan_session.version = "sess-2";
  return next;
}

const settle = () => new Promise(r => setTimeout(r, 25));

async function testMatchesRefreshAndCompletion() {
  // 1a. Matches async flow: running -> done -> refresh() redraws Matches list, updates banner, bumps turns["C"],
  //     and Compare scans passes fresh card so manual comparison enables Confirm same copy after both faces load.
  {
    const initial = baseState();
    const runJob = { number: 7, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "a".repeat(32) };
    const doneJob = { ...runJob, state: "done", card_ids: ["C"],
      message: "Rescan identified. Compare both faces in Matches and confirm the physical copy." };
    const after = postReadState(initial, doneJob);
    const env = createEnv(initial);
    await settle();
    env.setPostHandler(async (url, body) => {
      assert.equal(url, "/api/rescans/local/v1");
      assert.deepEqual(body, { batch: "Box1", targets: [{ card_id: "C", version: TOKEN }] });
      return runJob;
    });

    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();
    assert.equal(env.run('centerState.page'), "matches");
    assert.equal(env.run('centerState.matchesList'), true);
    assert.match(env.$("center-message").textContent, /Reading the rescan/);

    env.setState(after);
    env.setJobs({ scan: null, work: doneJob, revision: "rev-2", feeder_revision: "", queue: { state: "idle", waiting: {}, cards: 0 } });
    await env.run("refresh()");
    await settle();

    const rowText = env.words(env.$("center-content"));
    assert.match(rowText, /Pete Rose #320/);
    assert.match(rowText, /Compare both faces and wear/);
    assert.doesNotMatch(rowText, /Identify this new scan before linking/);
    assert.equal(env.$("center-message").textContent, doneJob.message);
    assert.equal(env.run('turns["C"]'), 1);

    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    const pairText = env.words(env.$("center-content"));
    assert.doesNotMatch(pairText, /Check both identities before linking/);
    // Manual comparison still required: Front alone keeps Confirm disabled; Back enables it.
    assert.equal(env.findButton(env.$("center-content"), "Confirm same copy").disabled, true);
    env.findButton(env.$("center-content"), "Back").onclick();
    await settle();
    assert.equal(env.findButton(env.$("center-content"), "Confirm same copy").disabled, false);
    assert.equal(env.posts.length, 1, "No automatic link POST occurred");
    // Subsequent unchanged refresh must not retire fresh comparison.
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-title").textContent, "Check match");
  }

  // 1b. Normal tick() ordering: adopt(doneJob) runs BEFORE refresh() -> fences retries until refresh lands, then refreshes cleanly.
  {
    const initial = baseState();
    const runJob = { number: 8, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "b".repeat(32) };
    const doneJob = { ...runJob, state: "done", card_ids: ["C"],
      message: "Rescan identified. Compare both faces in Matches and confirm the physical copy." };
    const after = postReadState(initial, doneJob);
    const env = createEnv(initial);
    await settle();
    env.setPostHandler(async () => runJob);
    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    env.run(`adopt(${JSON.stringify({ scan: null, work: doneJob, revision: "rev-2", feeder_revision: "" })})`);
    assert.equal(env.$("center-message").textContent, doneJob.message);
    assert.equal(env.run('turns["C"]'), 1);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true, "Fenced until /api/state reflects terminal job");

    env.setState(after);
    await env.run("refresh()");
    await settle();
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), false, "Fence clears after fresh /api/state");
    assert.match(env.words(env.$("center-content")), /Pete Rose #320/);
    assert.equal(env.$("center-message").textContent, doneJob.message);
  }

  // 1c. Terminal receipt arriving FIRST in Matches -> increments turns["C"], shows notice, fences until async refresh(), then redraws.
  {
    const initial = baseState();
    const doneJob = { number: 11, kind: "identities", lane: "work", state: "done", card_ids: ["C"], log: [],
      request_id: "mac:" + "c".repeat(32),
      message: "Rescan identified. Compare both faces in Matches and confirm the physical copy." };
    const after = postReadState(initial, doneJob);
    const env = createEnv(initial);
    await settle();

    let releaseState;
    env.setState(after);
    env.setStateHandler(() => new Promise(resolve => { releaseState = () => resolve(after); }));
    env.setPostHandler(async () => doneJob);

    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();

    assert.equal(env.run('turns["C"]'), 1, "Terminal receipt in Matches immediately increments turns[scanID]");
    assert.equal(env.$("center-message").textContent, doneJob.message);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true, "Terminal receipt fences until async refresh completes");

    releaseState();
    await settle();
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), false);
    assert.match(env.words(env.$("center-content")), /Pete Rose #320/);
    assert.equal(env.$("center-message").textContent, doneJob.message);
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    assert.doesNotMatch(env.words(env.$("center-content")), /Check both identities before linking/);
  }

  // 1d. Matches manual no-match outcome (no new wire fields) updates banner and preserves it on refresh.
  {
    const initial = baseState();
    const runJob = { number: 12, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "d".repeat(32) };
    const manualDone = { ...runJob, state: "done", card_ids: [], message: "No match saved. Check the rescan manually in Matches." };
    const env = createEnv(initial);
    await settle();
    env.setPostHandler(async () => runJob);
    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    const afterManual = JSON.parse(JSON.stringify(initial));
    afterManual.jobs.work = manualDone;
    env.setState(afterManual);
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-message").textContent, manualDone.message);
    assert.equal(env.run('turns["C"]'), 1);
  }

  // 1e. Matches superseded job clears running banner, fences waitForLocalCards(), and reports replacement.
  {
    const initial = baseState();
    const runJob = { number: 13, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "e".repeat(32) };
    const otherJob = { number: 14, kind: "tool", lane: "work", state: "done", log: [], message: "Other task" };
    const env = createEnv(initial);
    await settle();
    env.setPostHandler(async () => runJob);
    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    env.run(`adopt(${JSON.stringify({ scan: null, work: otherJob, revision: "rev-1", feeder_revision: "" })})`);
    assert.match(env.$("center-message").textContent, /no longer the current job/);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
    assert.equal(env.run('turns["C"] || 0'), 0);
  }

  // 1f. Matches subviews (showPair, showCopies, showPositions, Comparison changed) are NOT overwritten by refresh();
  //     and background target change retires open unread pending rescan showPair.
  {
    const initial = baseState();
    const env = createEnv(initial);
    await settle();

    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    assert.equal(env.run("centerState.matchesList"), false);
    assert.equal(env.$("center-title").textContent, "Check match");
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-title").textContent, "Check match", "Unchanged refresh keeps showPair open");

    // Mutate target B while unread pending rescan C is open in showPair -> retires to Comparison changed,
    // and another refresh must NOT overwrite Comparison changed with the Matches list.
    const changedTarget = JSON.parse(JSON.stringify(initial));
    changedTarget.cards[0].edit_version = "ver-B-2";
    env.setState(changedTarget);
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-title").textContent, "Comparison changed");
    assert.equal(env.run("centerState.matchesList"), false);
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-title").textContent, "Comparison changed", "Refresh must not clobber Comparison changed");

    // showPositions subview must not be overwritten by refresh().
    const posState = baseState();
    posState.cards[0].position_conflict = true;
    posState.cards[0].rescan_blocked = "Positions conflicted.";
    env.setState(posState);
    await env.run("refresh()");
    env.run("showPositions(state.cards[0])");
    assert.equal(env.$("center-title").textContent, "Check feeder positions");
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-title").textContent, "Check feeder positions", "Refresh must not clobber showPositions");
  }
}

async function testDuplicateReadFence() {
  // 2a. Matches showPair: after failed POST, toggling Back/Front/Turn/Area or reopening showPair/session before
  //     refresh keeps button disabled and sends 0 duplicate POSTs; stale in-flight /api/state cannot lift fence.
  {
    const env = createEnv(baseState());
    await settle();
    let releaseStale;
    const staleSnapshot = baseState();
    env.setStateHandler(() => new Promise(resolve => { releaseStale = () => resolve(staleSnapshot); }));
    const staleRefresh = env.run("refresh()");
    env.setPostHandler(async () => { throw new Error("network timeout"); });

    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();

    const btn1 = env.findButton(env.$("center-content"), "Read rescan on Mac");
    await btn1.onclick();
    assert.equal(env.posts.length, 1);
    assert.equal(btn1.disabled, true);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);

    // Stale /api/state that started BEFORE waitForLocalCards() must be discarded and leave fence intact.
    releaseStale();
    await staleRefresh;
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true, "Stale in-flight /api/state must not clear fence");

    // Toggle Back, Front, Turn right image, Area to compare -> every recreated button is disabled & refuses POST.
    for (const action of [
      () => env.findButton(env.$("center-content"), "Back").onclick(),
      () => env.findButton(env.$("center-content"), "Front").onclick(),
      () => env.findButton(env.$("center-content"), "Turn right image").onclick(),
      () => { const sel = env.findSelect(env.$("center-content"), "Area to compare"); sel.value = "tl"; sel.onchange(); },
    ]) {
      action();
      const b = env.findButton(env.$("center-content"), "Read rescan on Mac");
      assert.ok(b && b.disabled === true, "Recreated Matches button must stay disabled while fenced");
      await b.onclick();
      assert.equal(env.posts.length, 1, "Fenced Matches button must not send duplicate POST");
    }

    // Reopen showPair & switch to Guided session before refresh -> still fenced.
    env.run('openCenter("matches")');
    await env.findButton(env.$("center-content"), "Compare scans").onclick();
    await settle();
    const reopened = env.findButton(env.$("center-content"), "Read rescan on Mac");
    assert.equal(reopened.disabled, true);
    await reopened.onclick();
    assert.equal(env.posts.length, 1);

    env.run('openCenter("session")');
    const guidedBtn = env.findButton(env.$("center-content"), "Read rescan on Mac");
    assert.equal(guidedBtn.disabled, true);
    await guidedBtn.onclick();
    assert.equal(env.posts.length, 1);

    // Opening Identification for the first time in the same library must NOT wipe idReview.readAfter.
    env.run('openIdentities()');
    await settle();
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true,
      "Opening Identification on the same library must preserve waitForLocalCards() fence");
    env.$("identity-review").close();

    // Fresh /api/state lifts the fence and renders authoritative enabled button if still unread.
    env.setStateHandler(null);
    await env.run("refresh()");
    await settle();
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), false);
    const recovered = env.findButton(env.$("center-content"), "Read rescan on Mac");
    assert.equal(recovered.disabled, false);
  }

  // 2b. Guided mode: after failed POST (or invalid receipt), workspaceProgress() on /api/jobs poll NEVER re-enables
  //     spent button, reopening Session before refresh keeps new button disabled and sends 0 duplicate POSTs,
  //     and disconnecting immediately disables active read controls.
  {
    const env = createEnv(baseState());
    await settle();
    env.setPostHandler(async () => ({ number: 20, kind: "identities", lane: "work", state: "running", log: [], request_id: "bad-id" }));
    env.run('openCenter("session")');
    const gBtn1 = env.findButton(env.$("center-content"), "Read rescan on Mac");
    await gBtn1.onclick();
    assert.equal(env.posts.length, 1);
    assert.equal(gBtn1.disabled, true);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
    assert.match(env.$("center-message").textContent, /Read status unknown/);

    // Jobs poll calling workspaceProgress() must keep gBtn1 disabled.
    env.run("workspaceProgress()");
    assert.equal(gBtn1.disabled, true, "workspaceProgress() must not re-enable spent or fenced button");

    // Reopening Session before /api/state arrives creates a disabled button that refuses duplicate POST.
    env.run('openCenter("session")');
    const gBtn2 = env.findButton(env.$("center-content"), "Read rescan on Mac");
    assert.equal(gBtn2.disabled, true);
    await gBtn2.onclick();
    assert.equal(env.posts.length, 1);

    // After fresh /api/state arrives, disconnect must immediately disable the re-enabled button.
    await env.run("refresh()");
    await settle();
    const gBtn3 = env.findButton(env.$("center-content"), "Read rescan on Mac");
    assert.equal(gBtn3.disabled, false);
    env.run("pollErrors = 3; renderConnection();");
    assert.equal(gBtn3.disabled, true, "Disconnect must immediately disable open Guided read button");
  }
}

async function testIdentificationSharedFacesAndPairHint() {
  // 5a-5d. Open Identification dialog reloads on changed shared_faces, changed pair_hint, added/cleared shared_faces,
  //        and does NOT falsely reload when unchanged.
  {
    const s = baseState();
    s.cards.push({
      card_id: "OWNER", edit_version: "ver-owner", batch: "Box1", scanned_at: "O1",
      front_file: "images/O-f.jpg", back_file: "images/O-b.jpg",
      shared_image: true, shared_faces: "R1 back · X1 back",
    });
    s.identity_queue = {
      local_reader: true, external_reader: false, confirmed: 0,
      items: [{
        card_id: "OWNER", version: "ver-id-1", status: "review", check_pair: true, can_read: false,
        shared_image: true, shared_faces: "R1 back · X1 back",
        pair_hint: "Linked rescan R1 shares a file. Restore separate images or correct a mistaken link before confirming or reading.",
      }],
    };
    let detailCalls = 0;
    const env = createEnv(s);
    env.setDetailHandler(() => {
      detailCalls++;
      const item = env.run("identityQueue().items[0]");
      return {
        ...item,
        warning: item.pair_hint || "",
        fields: { year: "", brand: "", card_number: "", player: "" },
        candidates: [], facts: [], front_rotation: 0, back_rotation: 0,
      };
    });
    await settle();

    await env.run('openIdentities("active", "OWNER")');
    await settle();
    assert.equal(detailCalls, 1);
    assert.match(env.words(env.$("identity-body")), /R1 back · X1 back/);

    // Unchanged refresh -> NO reload.
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 1, "Unchanged refresh must not reload open Identification dialog");

    // 5b. ONLY shared_faces changes -> MUST reload!
    const s2 = JSON.parse(JSON.stringify(s));
    s2.jobs.revision = "rev-2";
    s2.cards[2].shared_faces = "R1 back · R1 front · X1 back · Y1 front";
    s2.identity_queue.items[0].shared_faces = "R1 back · R1 front · X1 back · Y1 front";
    env.setState(s2);
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 2, "Changing shared_faces alone must reload Identification");
    assert.match(env.words(env.$("identity-body")), /R1 front · X1 back · Y1 front/);

    // 5c. ONLY pair_hint changes (linked -> direct shared warning, same shared_faces) -> MUST reload!
    const s3 = JSON.parse(JSON.stringify(s2));
    s3.jobs.revision = "rev-3";
    s3.identity_queue.items[0].pair_hint = "These scans share a file. Check both cards and restore separate images before editing.";
    env.setState(s3);
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 3, "Changing pair_hint alone must reload Identification");
    assert.match(env.words(env.$("identity-body")), /These scans share a file/);

    // 5d. Clearing shared_faces while remaining page_dispute: true -> MUST reload!
    const s4 = JSON.parse(JSON.stringify(s3));
    s4.jobs.revision = "rev-4";
    delete s4.cards[2].shared_faces;
    delete s4.identity_queue.items[0].shared_faces;
    s4.cards[2].page_dispute = true;
    s4.identity_queue.items[0].page_dispute = true;
    s4.identity_queue.items[0].pair_hint = "An original image may belong to more than one pair.";
    env.setState(s4);
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 4);
    assert.doesNotMatch(env.words(env.$("identity-body")), /R1 front/);

    // Re-adding shared_faces while staying page_dispute: true -> MUST reload!
    const s5 = JSON.parse(JSON.stringify(s4));
    s5.jobs.revision = "rev-5";
    s5.cards[2].shared_faces = "OWNER front · Z back";
    s5.identity_queue.items[0].shared_faces = "OWNER front · Z back";
    env.setState(s5);
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 5);
    assert.match(env.words(env.$("identity-body")), /OWNER front · Z back/);

    // 5f. Stale detail mismatch & malformed shared_faces / pair_hint rejected with Reload.
    env.setDetailHandler(() => ({
      ...env.run("identityQueue().items[0]"),
      shared_faces: "STALE front · OTHER back",
      warning: "These scans share a file.",
      fields: { year: "", brand: "", card_number: "", player: "" },
      candidates: [], facts: [], front_rotation: 0, back_rotation: 0,
    }));
    await env.run('showIdentity("OWNER")');
    await settle();
    assert.ok(env.findButton(env.$("identity-body"), "Reload"), "Mismatched shared_faces in detail must require Reload");

    env.setDetailHandler(() => ({
      ...env.run("identityQueue().items[0]"),
      pair_hint: 123,
      warning: "These scans share a file.",
      fields: { year: "", brand: "", card_number: "", player: "" },
      candidates: [], facts: [], front_rotation: 0, back_rotation: 0,
    }));
    await env.run('showIdentity("OWNER")');
    await settle();
    assert.ok(env.findButton(env.$("identity-body"), "Reload"), "Malformed non-string pair_hint must require Reload");
  }

  // 5e. Non-shared card WITH checklist_conflict / previous_pair_issue pair_hint (server omits pair_hint on detail, puts in warning).
  {
    const s = baseState();
    s.cards.push({
      card_id: "CONFLICT", edit_version: "ver-c1", batch: "Box1", scanned_at: "C1",
      front_file: "images/C1-f.jpg", back_file: "images/C1-b.jpg",
    });
    s.identity_queue = {
      local_reader: true, external_reader: false, confirmed: 0,
      items: [{
        card_id: "CONFLICT", version: "ver-conf-1", status: "review", check_pair: true, can_read: false,
        pair_hint: "1975 Topps checklist · Front name matches #10. Back name and number match #20.",
      }],
    };
    let detailCalls = 0;
    const env = createEnv(s);
    env.setDetailHandler(() => {
      detailCalls++;
      const item = env.run("identityQueue().items[0]");
      return {
        card_id: item.card_id, version: item.version, status: item.status, check_pair: true, can_read: false,
        warning: item.pair_hint,
        fields: { year: "1975", brand: "TOPPS", card_number: "20", player: "DOE" },
        candidates: [{ year: "1975", brand: "TOPPS", card_number: "20", player: "DOE", reasons: ["Number"] }],
        facts: [], front_rotation: 0, back_rotation: 0,
      };
    });
    await settle();

    await env.run('openIdentities("active", "CONFLICT")');
    await settle();
    assert.equal(detailCalls, 1);
    assert.equal(env.findButton(env.$("identity-body"), "Reload"), undefined,
      "Non-shared card with queue pair_hint and detail warning must load cleanly");
    assert.match(env.words(env.$("identity-body")), /Front name matches #10/);

    // Changing pair_hint on refresh while NOT editing reloads cleanly.
    const s2 = JSON.parse(JSON.stringify(s));
    s2.identity_queue.items[0].pair_hint = "Previous scan pair note changed.";
    env.setState(s2);
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 2, "Changing non-shared pair_hint must reload Identification");
    assert.match(env.words(env.$("identity-body")), /Previous scan pair note changed/);

    // Changing pair_hint while editing invalidates Save & continue instead of clobbering the open form.
    env.findButton(env.$("identity-body"), "Edit details").onclick();
    const s3 = JSON.parse(JSON.stringify(s2));
    s3.identity_queue.items[0].pair_hint = "Updated again during edit.";
    env.setState(s3);
    await env.run("refresh()");
    await settle();
    assert.equal(detailCalls, 2);
    assert.equal(env.findButton(env.$("identity-body"), "Save & continue").disabled, true);
    assert.match(env.$("identity-message").textContent, /This card changed/);
  }
}

async function testGuidedCompletionAndRotation() {
  // 6a. Async running -> done "manual" (no match saved, no new wire fields) preserves notice across adopt & refresh,
  //     bumps turns["C"], fences until refresh, then re-enables retry.
  {
    const initial = baseState();
    const env = createEnv(initial);
    await settle();
    const runJob = { number: 9, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "1".repeat(32) };
    const manualDone = { ...runJob, state: "done", message: "No match saved. Check the rescan manually in Matches." };
    env.setPostHandler(async () => runJob);
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    env.run(`adopt(${JSON.stringify({ scan: null, work: manualDone, revision: "rev-1", feeder_revision: "" })})`);
    assert.equal(env.$("center-message").textContent, manualDone.message);
    assert.equal(env.run('turns["C"]'), 1);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);

    const afterManual = JSON.parse(JSON.stringify(initial));
    afterManual.jobs.work = manualDone;
    env.setState(afterManual);
    await env.run("refresh()");
    await settle();
    assert.equal(env.$("center-message").textContent, manualDone.message,
      "Guided manual no-match notice must survive refresh() and drawSession()");
    assert.equal(env.findButton(env.$("center-content"), "Read rescan on Mac").disabled, false);
  }

  // 6b & 6c. Terminal receipt arriving FIRST in Guided mode (both "identified" and "manual" no-match):
  //          immediately increments turns["C"], displays completion notice, preserves it across async refresh(), no auto-link.
  for (const kind of ["identified", "manual"]) {
    const initial = baseState();
    const fastDone = kind === "identified"
      ? { number: 10, kind: "identities", lane: "work", state: "done", card_ids: ["C"], log: [],
          request_id: "mac:" + "2".repeat(32),
          message: "Rescan identified. Compare both faces in Matches and confirm the physical copy." }
      : { number: 10, kind: "identities", lane: "work", state: "done", card_ids: [], log: [],
          request_id: "mac:" + "3".repeat(32),
          message: "No match saved. Check the rescan manually in Matches." };
    const after = kind === "identified"
      ? postReadState(initial, fastDone)
      : Object.assign(JSON.parse(JSON.stringify(initial)), { jobs: { ...initial.jobs, work: fastDone } });
    const env = createEnv(initial);
    await settle();
    let releaseState;
    env.setState(after);
    env.setStateHandler(() => new Promise(resolve => { releaseState = () => resolve(after); }));
    env.setPostHandler(async () => fastDone);

    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    assert.equal(env.run('turns["C"]'), 1, `Fast ${kind} receipt must increment turns["C"] immediately`);
    assert.equal(env.$("center-message").textContent, fastDone.message);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
    assert.equal(env.findButton(env.$("center-content"), "Read rescan on Mac").disabled, true);
    assert.equal(env.findButton(env.$("center-content"), "Skip").disabled, false,
      "Non-read session controls must unlock in finally after fast receipt");

    releaseState();
    await settle();
    assert.equal(env.$("center-message").textContent, fastDone.message);
    assert.equal(env.posts.length, 1, "No auto-link after fast receipt");
    if (kind === "identified") {
      assert.match(env.words(env.$("center-content")), /Confirm the copy/);
      assert.equal(env.findButton(env.$("center-content"), "Read rescan on Mac"), undefined);
    } else {
      assert.equal(env.findButton(env.$("center-content"), "Read rescan on Mac").disabled, false);
    }
  }

  // 6d. Poll overtakes POST with terminal done job before POST returns running receipt -> turns["C"] & notice still apply.
  {
    const initial = baseState();
    const runJob = { number: 15, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "4".repeat(32) };
    const manualDone = { ...runJob, state: "done", card_ids: [], message: "No match saved. Check the rescan manually in Matches." };
    const env = createEnv(initial);
    await settle();
    env.setPostHandler(async () => {
      env.run(`adopt(${JSON.stringify({ scan: null, work: manualDone, revision: "rev-1", feeder_revision: "" })})`);
      return runJob;
    });
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();
    assert.equal(env.run('turns["C"]'), 1, "Poll-overtaken receipt must still increment turns['C']");
    assert.equal(env.$("center-message").textContent, manualDone.message);
  }

  // 6e. Combined message + problem (skipped) & failed outcome.
  {
    const env = createEnv(baseState());
    await settle();
    const skippedDone = { number: 16, kind: "identities", lane: "work", state: "done", card_ids: [], log: [],
      request_id: "mac:" + "5".repeat(32),
      message: "No match saved. Check the rescan manually in Matches.",
      problem: "1 skipped. Check the images or refresh Matches." };
    env.setPostHandler(async () => skippedDone);
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();
    assert.match(env.$("center-message").textContent, /No match saved.*1 skipped/);
    assert.equal(env.run('turns["C"]'), 1);
  }

  // 6f. Guided external model read (readSessionScan) with immediate done receipt increments turns & shows message.
  {
    const s = baseState();
    s.identity_queue.external_reader = true;
    const env = createEnv(s);
    await settle();
    const modelDone = { number: 17, kind: "identities", lane: "work", state: "done", log: [],
      message: "Check the scan in Matches." };
    env.setPostHandler(async (url, body) => {
      assert.equal(url, "/api/identities/read");
      assert.deepEqual(body, { card_id: "C" });
      return modelDone;
    });
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Identify with model").onclick();
    await settle();
    assert.equal(env.run('turns["C"]'), 1);
    assert.equal(env.$("center-message").textContent, "Check the scan in Matches.");
  }

  // 6g. Guided scan job completion still clears running step line on clean done and keeps jobMessage on failure.
  {
    const env = createEnv(baseState());
    await settle();
    const scanRun = { number: 18, kind: "scan", lane: "scan", state: "running", step: "scan", done: 1, total: 0, log: [] };
    const scanDone = { ...scanRun, state: "done", message: "Added 1 card" };
    env.run('openCenter("session")');
    env.run(`trackJob(${JSON.stringify(scanRun)}); followGuidedJob(${JSON.stringify(scanRun)});`);
    assert.match(env.$("center-message").textContent, /1 card through the feeder/);
    env.run(`adopt(${JSON.stringify({ scan: scanDone, work: null, revision: "rev-1", feeder_revision: "" })})`);
    assert.equal(env.$("center-message").textContent, "", "Clean guided scan done still clears running step line");

    const scanFail = { number: 19, kind: "scan", lane: "scan", state: "failed", log: [], message: "Feeder jammed. Try again." };
    env.run(`trackJob(${JSON.stringify(scanFail)}); followGuidedJob(${JSON.stringify(scanFail)});`);
    assert.match(env.$("center-message").textContent, /Do not reload\. No automatic retry/);
  }

  // 6h & 6i & 6j. Finishing away from Session still increments turns without clobbering other page banner;
  //               superseded guided job fences & notifies; library switch clears tracker safely.
  {
    const env = createEnv(baseState());
    await settle();
    const runJob = { number: 21, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "6".repeat(32) };
    const doneJob = { ...runJob, state: "done", card_ids: ["C"], message: "Rescan identified." };
    env.setPostHandler(async () => runJob);
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    // User switches to Pull list with its own banner before job finishes.
    env.run('openCenter("pull"); centerMessage("Pull notice");');
    env.run(`adopt(${JSON.stringify({ scan: null, work: doneJob, revision: "rev-2", feeder_revision: "" })})`);
    assert.equal(env.run('turns["C"]'), 1, "Background guided completion still increments turns['C']");
    assert.equal(env.$("center-message").textContent, "Pull notice", "Must not clobber Pull list banner");
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
  }

  {
    const env = createEnv(baseState());
    await settle();
    const runJob = { number: 22, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "7".repeat(32) };
    const otherJob = { number: 23, kind: "tool", lane: "work", state: "done", log: [], message: "Other work" };
    env.setPostHandler(async () => runJob);
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    env.run(`adopt(${JSON.stringify({ scan: null, work: otherJob, revision: "rev-1", feeder_revision: "" })})`);
    assert.match(env.$("center-message").textContent, /no longer the current job/);
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
  }

  {
    const env = createEnv(baseState());
    await settle();
    const runJob = { number: 24, kind: "identities", lane: "work", state: "running", log: [], request_id: "mac:" + "8".repeat(32) };
    const doneJob = { ...runJob, state: "done", card_ids: ["C"], message: "Done in old library" };
    env.setPostHandler(async () => runJob);
    env.run('openCenter("session")');
    await env.findButton(env.$("center-content"), "Read rescan on Mac").onclick();
    await settle();

    // Library key changes -> stale tracker is discarded without touching new library turns or banner.
    env.run('state.home.source.key = "lib-key-2"; centerMessage("New library");');
    env.run(`adopt(${JSON.stringify({ scan: null, work: doneJob, revision: "rev-1", feeder_revision: "" })})`);
    assert.equal(env.run('turns["C"] || 0'), 0, "Cross-library job must not mutate turns in new library");
    assert.equal(env.$("center-message").textContent, "New library");
  }
}

function readingState() {
  const s = baseState();
  s.identity_queue.items.push({card_id:"A", version:"id-A", status:"waiting", can_read_local:true, can_read:true});
  s.cards.push({card_id:"A", edit_version:"vA", batch:"Box1", scanned_at:"A", card_code:"",
    front_file:"images/A-front.jpg", back_file:"images/A-back.jpg"});
  return s;
}

async function openMacRead(env, panel) {
  if (panel === "identity") {
    await env.run('openIdentities("active", "A")');
    await settle();
    return () => env.findButton(env.$("identity-filters"), "Read & price 1 unread on Mac");
  }
  env.run('openCenter("' + panel + '")');
  if (panel === "matches") await env.findButton(env.$("center-content"), "Compare scans").onclick();
  return () => env.findButton(env.$("center-content"), "Read rescan on Mac");
}

async function testUnconfirmedRead() {
  const running = {number:7, lane:"work", kind:"identities", state:"running", step:"read",
    done:0, total:1, log:[], request_id:"mac:" + "a".repeat(32)};
  for (const panel of ["session", "identity", "matches"]) {
    const initial = readingState();
    const env = createEnv(initial);
    await settle();
    const button = await openMacRead(env, panel);
    env.setPostHandler(async () => { throw new Error("lost read response"); });
    await button().onclick();
    assert.equal(env.posts.length, 1);
    const busy = readingState();
    busy.jobs.work = running;
    env.setState(busy);
    await env.run("tick()");
    await settle();
    const ended = {...running, state:"done", done:1, card_ids:[],
      message:"No match saved.", problem:"1 skipped. Check both images."};
    env.setJobs({...busy.jobs, work:ended, revision:"rev-2", queue:busy.queue});
    env.setStateHandler(async () => { throw new Error("card refresh failed"); });
    await env.run("tick()");
    await settle();
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true, panel + " needs a current list");
    assert.equal(button().disabled, true);
    await button().onclick();
    assert.equal(env.posts.length, 1, "Do not post a second time on a stale card list");
    if (panel === "session") assert.match(env.$("center-message").textContent, /skipped/);
    env.setStateHandler(null);
    env.setState({...initial, jobs:{...busy.jobs, work:ended, revision:"rev-2"}});
    await env.run("tick()");
    await settle();
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), false);
    assert.equal(env.posts.length, 1);
  }
}

async function testLateMacReadResponse() {
  for (const panel of ["session", "identity", "matches"]) for (const success of [false, true]) {
    const env = createEnv(readingState());
    await settle();
    const button = await openMacRead(env, panel);
    let finish, fail;
    env.setPostHandler(() => new Promise((resolve, reject) => { finish = resolve; fail = reject; }));
    const click = button().onclick();
    await settle();
    assert.equal(env.posts.length, 1);
    env.$(panel === "identity" ? "identity-review" : "scan-center").close();
    const next = readingState();
    next.library += "-2";
    next.home.source.key = "other-library";
    env.setState(next);
    await env.run("refresh()");
    await settle();
    assert.equal(env.run("state.home.source.key"), next.home.source.key);
    const again = await openMacRead(env, panel);
    const before = env.run("appliedRequest");
    if (success) finish({number:9, lane:"work", kind:"identities", state:"running",
      request_id:"mac:" + "9".repeat(32), log:[], done:0, total:1});
    else fail(new Error("old connection closed"));
    await click;
    await settle();
    assert.equal(env.run("appliedRequest"), before, panel + " must leave another library's refresh alone");
    assert.equal(env.run("refreshPending"), false);
    assert.equal(env.run("lanes.work"), null);
    assert.equal(env.run("unknownMacRead"), null);
    assert.equal(again().disabled, false);
    assert.equal(env.posts.length, 1);
  }
}

async function testReadPublishedAfterRefresh() {
  const running = {number:7, lane:"work", kind:"identities", state:"running", step:"read",
    done:0, total:1, log:[], request_id:"mac:" + "a".repeat(32)};
  for (const panel of ["session", "identity", "matches"]) for (const delay of ["late", "interrupted", "elsewhere"]) {
    const env = createEnv(readingState());
    await settle();
    const button = await openMacRead(env, panel);
    if (delay !== "elsewhere") {
      env.setPostHandler(async () => {
        if (delay === "interrupted") env.run("holdLibrary()");
        throw new Error("lost response");
      });
      await button().onclick();
      if (delay === "late") {
        await env.run("tick()");
        await settle();
      } else {
        assert.equal(env.run("unknownMacRead?.library === identityKey()"), true);
      }
    }
    const live = readingState();
    live.jobs.work = running;
    env.setState(live);
    env.setJobs({...live.jobs, queue:live.queue});
    await env.run("tick()");
    await settle();
    assert.equal(env.run("libraryChanged"), false);
    const ended = {...running, state:"done", done:1, card_ids:[], problem:"Review the two faces."};
    env.setJobs({...live.jobs, work:ended, revision:"rev-2", queue:live.queue});
    env.setStateHandler(async () => { throw new Error("still showing old cards"); });
    await env.run("tick()");
    await settle();
    assert.equal(button().disabled, true, panel + " after " + delay);
    await button().onclick();
    assert.equal(env.posts.length, delay === "elsewhere" ? 0 : 1);
    env.setStateHandler(null);
    env.setState({...live, jobs:{...live.jobs, work:ended, revision:"rev-2"}});
    await env.run("tick()");
    await settle();
    assert.equal(env.run("idReview.readAfter < appliedRequest"), true, "A current snapshot releases the hold");
    // A spent rescan button stays spent. Reopen to make a fresh selection.
    if (button().dataset.spent === "1") assert.equal(button().disabled, true);
    env.$(panel === "identity" ? "identity-review" : "scan-center").close();
    const again = await openMacRead(env, panel);
    assert.equal(again().disabled, false, panel + " must allow a new choice after " + delay);
    assert.equal(env.posts.length, delay === "elsewhere" ? 0 : 1);
  }
}

async function testSupersededReadPublishedAfterRefresh() {
  const running = {number:7, lane:"work", kind:"identities", state:"running", step:"read",
    done:0, total:1, log:[], request_id:"mac:" + "a".repeat(32)};
  const toolDone = {number:8, lane:"work", kind:"tool", state:"done", log:[], message:"Prices updated"};
  const toolRunning = {number:8, lane:"work", kind:"tool", state:"running", step:"price", done:0, total:1, log:[]};

  // All three panels: lost POST -> idle refresh before #7 publishes -> #7 running ->
  // superseded by unrelated completed tool #8 -> single /api/state failure -> recovery.
  // Also cover another-tab ("elsewhere") read superseded by #8.
  for (const panel of ["identity", "session", "matches"]) for (const delay of ["late", "elsewhere"]) {
    for (const outcome of ["still-unread", "identified"]) {
      if (delay === "elsewhere" && outcome === "identified") continue;
      const env = createEnv(readingState());
      env.setDetailHandler(() => ({
        card_id: "A", version: "id-A", status: "waiting", check_pair: false, read: false,
        can_read: true, can_read_local: true, warning: "",
        fields: { year: "", brand: "", card_number: "", player: "" },
        candidates: [], facts: [], front_rotation: 0, back_rotation: 0,
      }));
      await settle();
      const button = await openMacRead(env, panel);
      const expectedPosts = delay === "late" ? 1 : 0;

      if (delay === "late") {
        env.setPostHandler(async () => { throw new Error("lost post"); });
        await button().onclick();
        assert.equal(env.posts.length, 1);
        // Idle refresh before server publishes job #7 clears unknownMacRead.
        await env.run("tick()");
        await settle();
        assert.equal(env.run("unknownMacRead"), null);
        assert.equal(env.run("idReview.readAfter < appliedRequest"), true);
      }

      // Next poll observes identities #7 running without claiming local ownership.
      const busy = readingState();
      busy.jobs.work = running;
      env.setJobs({...busy.jobs, queue:busy.queue});
      env.setState(busy);
      await env.run("tick()");
      await settle();
      assert.equal(env.run("lanes.work?.number"), 7);
      assert.equal(env.run("lanes.work?.kind"), "identities");
      assert.equal(env.run("idReview.readJob"), null);
      assert.equal(env.run("idReview.localJob"), null);
      assert.equal(env.run("centerState.readJob"), null);
      assert.equal(env.run("guidedJob"), null);
      assert.equal(env.run("unknownMacRead"), null);

      // Unrelated completed tool #8 replaces #7 and /api/state fails once (still connected).
      env.setJobs({scan:null, work:toolDone, revision:"rev-2", feeder_revision:"", queue:busy.queue});
      env.setStateHandler(async () => { throw new Error("transient state failure"); });
      await env.run("tick()");
      await settle();

      assert.equal(env.run("pollErrors"), 1);
      assert.equal(env.run("disconnected()"), false);
      assert.equal(env.run("idReview.readAfter >= appliedRequest"), true,
        panel + " (" + delay + ") must fence after #7 is superseded by tool #8");
      assert.equal(env.run("refreshPending"), true);
      // Do not adopt unrelated job #8 or claim #7 as this tab's receipt.
      assert.equal(env.run("idReview.readJob"), null);
      assert.equal(env.run("idReview.localJob"), null);
      assert.equal(env.run("centerState.readJob"), null);
      assert.equal(env.run("guidedJob"), null);
      assert.equal(env.run("unknownMacRead"), null);
      assert.doesNotMatch(env.$("identity-message").textContent, /Prices updated/);
      assert.doesNotMatch(env.$("center-message").textContent, /Prices updated/);

      // Stale state must reject resubmission on existing and recreated controls.
      env.setPostHandler(async () => ({...running, number:9, request_id:"mac:" + "b".repeat(32)}));
      assert.equal(button().disabled, true, panel + " live button must stay disabled");
      await button().onclick();
      assert.equal(env.posts.length, expectedPosts, panel + " must block second POST on stale cards");

      if (panel === "identity") {
        const singleBtn = env.findButton(env.$("identity-body"), "Read & price this card on Mac");
        assert.ok(singleBtn && singleBtn.disabled === true, "Identity single-card button must stay disabled");
        await singleBtn.onclick();
        assert.equal(env.posts.length, expectedPosts);
        env.$("identity-review").close();
        const reopened = await openMacRead(env, "identity");
        assert.equal(reopened().disabled, true, "Reopened Identity must stay fenced before fresh state");
        await reopened().onclick();
        assert.equal(env.posts.length, expectedPosts);
      } else if (panel === "session") {
        env.run('openCenter("session")');
        assert.equal(button().disabled, true, "Reopened Session must stay fenced before fresh state");
        await button().onclick();
        assert.equal(env.posts.length, expectedPosts);
        // Opening Identification on the same library preserves the fence.
        await env.run("openIdentities()");
        await settle();
        assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
        env.$("identity-review").close();
      } else {
        env.findButton(env.$("center-content"), "Back").onclick();
        await settle();
        assert.equal(button().disabled, true, "Matches button recreated on Back must stay disabled");
        await button().onclick();
        assert.equal(env.posts.length, expectedPosts);
        env.findButton(env.$("center-content"), "Front").onclick();
        await settle();
        assert.equal(button().disabled, true, "Matches button recreated on Front must stay disabled");
        await button().onclick();
        assert.equal(env.posts.length, expectedPosts);
        env.run('openCenter("matches")');
        await env.findButton(env.$("center-content"), "Compare scans").onclick();
        await settle();
        assert.equal(button().disabled, true, "Reopened Matches must stay fenced before fresh state");
        await button().onclick();
        assert.equal(env.posts.length, expectedPosts);
      }

      // Recovery: next tick delivers a fresh same-library cards snapshot -> fence lifts.
      env.setStateHandler(null);
      const recovered = outcome === "identified"
        ? (() => {
            const next = postReadState(readingState(), toolDone);
            next.identity_queue.items = [];
            next.cards[2].card_code = "1975-TOPPS-100-BENCH";
            next.cards[2].player = "JOHNNY BENCH";
            return next;
          })()
        : {...readingState(), jobs:{scan:null, work:toolDone, revision:"rev-2", feeder_revision:""}};
      env.setState(recovered);
      await env.run("tick()");
      await settle();

      assert.equal(env.run("pollErrors"), 0);
      assert.equal(env.run("idReview.readAfter < appliedRequest"), true, panel + " fence must lift after fresh state");
      assert.equal(env.run("refreshPending"), false);
      assert.equal(env.posts.length, expectedPosts);

      if (outcome === "identified") {
        if (panel === "identity") {
          assert.equal(button(), undefined, "Identified card no longer offers stale Mac read button");
        } else if (panel === "session") {
          assert.equal(button(), undefined, "Identified rescan advances Session past identify phase");
          assert.match(env.words(env.$("center-content")), /Confirm the copy/);
        } else {
          assert.equal(env.$("center-title").textContent, "Comparison changed");
          env.run('openCenter("matches")');
          assert.match(env.words(env.$("center-content")), /Pete Rose #320/);
        }
      } else {
        env.$(panel === "identity" ? "identity-review" : "scan-center").close();
        const freshBtn = await openMacRead(env, panel);
        assert.equal(freshBtn().disabled, false, panel + " must re-enable after fresh same-library snapshot");
        await freshBtn().onclick();
        await settle();
        assert.equal(env.posts.length, expectedPosts + 1, panel + " allows deliberate new POST after recovery");
      }
    }
  }

  // Intermediate running tool #8 -> completed tool #8, and cleared work: null after #7 running,
  // both hold the fence across failed /api/state refreshes until fresh same-library cards arrive.
  for (const replacement of ["running-then-done-tool", "cleared-work"]) {
    const env = createEnv(readingState());
    await settle();
    const button = await openMacRead(env, "identity");
    const busy = readingState();
    busy.jobs.work = running;
    env.setJobs({...busy.jobs, queue:busy.queue});
    env.setState(busy);
    await env.run("tick()");
    await settle();

    env.setStateHandler(async () => { throw new Error("state unavailable"); });
    if (replacement === "running-then-done-tool") {
      env.setJobs({scan:null, work:toolRunning, revision:"rev-2", feeder_revision:"", queue:busy.queue});
      await env.run("tick()");
      await settle();
      assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
      env.run("adopt(" + JSON.stringify({scan:null, work:toolDone, revision:"rev-2", feeder_revision:"", queue:busy.queue}) + ")");
    } else {
      env.setJobs({scan:null, work:null, revision:"rev-2", feeder_revision:"", queue:busy.queue});
      await env.run("tick()");
      await settle();
    }
    assert.equal(env.run("idReview.readAfter >= appliedRequest"), true, replacement + " must hold fence");
    assert.equal(button().disabled, true);
    await button().onclick();
    assert.equal(env.posts.length, 0);

    env.setStateHandler(null);
    const doneWork = replacement === "running-then-done-tool" ? toolDone : null;
    env.setState({...readingState(), jobs:{scan:null, work:doneWork, revision:"rev-2", feeder_revision:""}});
    await env.run("tick()");
    await settle();
    assert.equal(env.run("idReview.readAfter < appliedRequest"), true);
    assert.equal(env.run("refreshPending"), false);
    assert.equal(button().disabled, false);
  }

  // Control: unrelated tool jobs must never be adopted or falsely arm the local-read fence.
  for (const startWork of [null, {number:6, lane:"work", kind:"tool", state:"running", step:"price", done:0, total:1, log:[]}]) {
    const init = readingState();
    init.jobs.work = startWork;
    const env = createEnv(init);
    await settle();
    const button = await openMacRead(env, "identity");
    env.setJobs({scan:null, work:toolDone, revision:"rev-2", feeder_revision:"", queue:init.queue});
    env.setStateHandler(async () => { throw new Error("transient failure after unrelated tool"); });
    await env.run("tick()");
    await settle();
    assert.equal(env.run("idReview.readAfter < appliedRequest"), true,
      "Unrelated tool job must not arm the local identity read fence");
    assert.equal(env.run("unknownMacRead"), null);
    assert.equal(env.run("idReview.readJob"), null);
    assert.equal(button().disabled, false);
  }

  // Control: clean switch to an unrelated library while Lib 1 had #7 running must never carry
  // cross-library read state or fence Lib 2 across any panel.
  for (const lib2Work of [null, toolDone]) {
    const env = createEnv(readingState());
    await settle();
    const busy1 = readingState();
    busy1.jobs.work = running;
    env.setJobs({...busy1.jobs, queue:busy1.queue});
    env.setState(busy1);
    await env.run("tick()");
    await settle();
    assert.equal(env.run("lanes.work?.number"), 7);

    const lib2 = readingState();
    lib2.library += "-other";
    lib2.home.source.key = "other-library-control";
    lib2.jobs.work = lib2Work;
    lib2.jobs.revision = "rev-other";
    env.setState(lib2);
    env.setJobs({...lib2.jobs, queue:lib2.queue});
    await env.run("refresh()");
    await settle();

    assert.equal(env.run("state.home.source.key"), "other-library-control");
    assert.equal(env.run("idReview.readAfter < appliedRequest"), true,
      "Prior library's running read must not fence an unrelated library");
    assert.equal(env.run("refreshPending"), false);
    assert.equal(env.run("unknownMacRead"), null);
    assert.deepEqual(env.run("lanes.work"), lib2Work);

    for (const panel of ["identity", "session", "matches"]) {
      const btn = await openMacRead(env, panel);
      assert.equal(btn().disabled, false, "Unrelated library " + panel + " must remain usable");
      env.$(panel === "identity" ? "identity-review" : "scan-center").close();
    }
  }
}

async function testSupersededRead() {
  for (const panel of ["session", "matches", "identity"]) {
    const env = createEnv(readingState());
    await settle();
    const button = await openMacRead(env, panel);
    env.setPostHandler(async () => ({number:7, lane:"work", kind:"identities", state:"running",
      total:1, done:0, log:[], request_id:"mac:" + "a".repeat(32)}));
    await button().onclick();
    const changed = readingState();
    changed.jobs.work = {number:8, lane:"work", kind:"tool", state:"done", log:[], message:"Other work done"};
    changed.jobs.revision = "rev-2";
    env.setState(changed);
    env.setJobs({...changed.jobs, queue:changed.queue});
    await env.run("refresh()");
    await settle();
    assert.equal(env.run("idReview.readAfter < appliedRequest || refreshPending"), true);
    await env.run("tick()");
    await settle();
    assert.equal(env.run("idReview.readAfter < appliedRequest"), true, "No permanent wait after a different job");
    assert.equal(env.posts.length, 1);
  }
}

async function testNewLibraryPendingRead() {
  const env = createEnv(readingState());
  await settle();
  await env.run('openIdentities("active", "A")');
  await settle();
  env.$("identity-review").close();
  const next = readingState();
  next.library += "-2";
  next.home.source.key = "lib-key-2";
  env.setState(next);
  await env.run("refresh()");
  await settle();
  const button = await openMacRead(env, "session");
  env.setPostHandler(async () => { throw new Error("lost response"); });
  await button().onclick();
  assert.equal(env.run("idReview.readAfter >= appliedRequest"), true);
  await env.run("openIdentities()");
  await settle();
  env.$("identity-review").close();
  assert.equal(env.run("idReview.readAfter >= appliedRequest"), true, "A new library's own hold must survive");
  const again = await openMacRead(env, "session");
  assert.equal(again().disabled, true);
  await again().onclick();
  assert.equal(env.posts.length, 1);
}

async function testPreservedGuardsAndControls() {
  // F71 non-local box preservation, backingUnderReview holds, same-library/stale-scope rejection, no model button when external_reader=false.
  const s = baseState();
  s.identity_queue = {
    local_reader: false, external_reader: true, confirmed: 0,
    items: [{ card_id: "D1", version: "v1", status: "waiting", can_read: true }],
  };
  s.cards.push({ card_id: "D1", edit_version: "ed1", batch: "BoxD", front_file: "images/D1-f.jpg", back_file: "images/D1-b.jpg" });
  const env = createEnv(s);
  await settle();

  env.run('identityDialog.open = true; idReview.box = "BoxB"; identityFilters();');
  assert.equal(env.run("idReview.box"), "BoxB");
  assert.equal(env.run("identityItems(true).length"), 0);
  for (const field of ["measurement_hold", "repeated_margin_review", "backing_clearance_review",
    "submission_evidence_review", "feed_cut_before_edit"]) {
    assert.match(env.run(`pairSummary({${field}: "yes"}, "front")`), /Previous measurement/);
  }

  // Same-library & stale-scope rejection during click & during in-flight POST.
  const env2 = createEnv(baseState());
  await settle();
  env2.run('openCenter("session")');
  assert.equal(env2.findButton(env2.$("center-content"), "Identify with model"), undefined);
  const btn = env2.findButton(env2.$("center-content"), "Read rescan on Mac");
  env2.setPostHandler(async () => {
    env2.run('state.home.source.key = "other-lib";');
    return { number: 30, kind: "identities", lane: "work", state: "done", card_ids: ["C"], log: [],
      request_id: "mac:" + "9".repeat(32), message: "Done" };
  });
  await btn.onclick();
  assert.equal(env2.posts.length, 1);
  assert.equal(env2.run('turns["C"] || 0'), 0, "Library change mid-POST must reject receipt");
  assert.equal(env2.run("idReview.readAfter >= appliedRequest"), true);
}

(async () => {
  await testMatchesRefreshAndCompletion();
  await testDuplicateReadFence();
  await testIdentificationSharedFacesAndPairHint();
  await testGuidedCompletionAndRotation();
  await testPreservedGuardsAndControls();
  await testUnconfirmedRead();
  await testSupersededRead();
  await testNewLibraryPendingRead();
  await testLateMacReadResponse();
  await testReadPublishedAfterRefresh();
  await testSupersededReadPublishedAfterRefresh();
  console.log(JSON.stringify({ ok: true, suite: "web_rescan_reader_regressions" }));
})().catch(error => {
  console.error(error);
  process.exit(1);
});
