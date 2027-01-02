// Loads the production bundle in a single browser scope against a
// stand-in for the page, and reports what came of it as JSON. Used by tests/test_app.py: no test opened the
// page before, and a script that stopped while it loaded went unnoticed.
//
//   bun tests/page_harness.js                  (temporary sample library, no server required)
//   bun page_harness.js <app_static folder> <state.json> [--fail-first] [--first-card] [--library] [--edits] [--sync] [--bulk]
//       [--local-reader] [--cleanup] [--desk] [--review] [--grade-holds] [--protection] [--rescan] [--center] [--workspace] [--identity-faces] [--shared-review] [--collection] [--loads] [--feeder] [--paper] [--boundary <responses.json>] [--inspection <history.json>]
//
// The stand-in keeps what the scripts set on an element (hidden, value, textContent ...) and lets every
// other thing they do to the page pass. ``--fail-first`` has the first request fail, as when the server
// is restarting while the page opens; the requests after it are answered.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("node:assert/strict");

const args = process.argv.slice(2);
const sample = !args.length || args[0].startsWith("--");
const root = path.resolve(__dirname, "..");
const staticDir = sample ? path.join(root, "src/card_grading/app_static") : args[0];
const flags = sample ? args : args.slice(2);
function demoState() {
  const folder = fs.mkdtempSync(path.join(require("os").tmpdir(), "card-web-"));
  const file = path.join(folder, "state.json");
  const local = path.join(root, ".venv/bin/python");
  const python = process.env.PYTHON || (fs.existsSync(local) ? local : "python3");
  try {
    require("child_process").execFileSync(python, [path.join(root, "scripts/pretend_server.py"), "--demo", "--state-out", file]);
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } finally {
    fs.rmSync(folder, {recursive:true, force:true});
  }
}
const failFirst = flags.includes("--fail-first");
const testFeeder = flags.includes("--feeder") || (sample && !flags.length);
const state = sample ? demoState() : JSON.parse(fs.readFileSync(args[1], "utf8"));
const errors = [];
if (flags.includes("--first-card")) {
  state.cards = [];
  state.totals = {cards: 0, value: "0.00"};
  state.scanner = false;
}

function element(id, given) {
  const kept = Object.assign({
    id, value: "", hidden: false, checked: false, disabled: false, open: false, textContent: "", className: "",
    tagName: "DIV", dataset: {}, style: {}, children: [],
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    querySelectorAll(selector) {
      if (selector !== "img") return [];
      return this.children.flatMap(child => child?.tagName === "IMG" ? [child] :
        typeof child?.querySelectorAll === "function" ? child.querySelectorAll(selector) : []);
    },
    querySelector: () => null,
    setAttribute(name, value) { kept[name] = String(value); },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }),
    replaceChildren(...nodes) { kept.children = nodes; }, append(...nodes) { kept.children.push(...nodes); },
    prepend(...nodes) { kept.children.unshift(...nodes); },
  }, given);
  return new Proxy(kept, {
    get: (target, name) => name in target ? target[name] : typeof name === "symbol" || name === "then" ? undefined : () => undefined,
    set: (target, name, value) => { target[name] = value; return true; },
  });
}

const byId = new Map();
const getElementById = id => byId.get(id) || byId.set(id, element(id)).get(id);
const dialog = getElementById("feed-dialog");
dialog.showModal = () => { dialog.open = true; };
dialog.close = () => { dialog.open = false; };
getElementById("pilot-cards").value = "1";
// Exercise the real checkbox and source handlers when simulating the feeder.
if (testFeeder) for (const id of ["protected-input", "folder", "second", "photo-second", "flip", "batch", "device"]) {
  const control = getElementById(id), events = {};
  control.addEventListener = (type, fn) => (events[type] ??= []).push(fn);
  control.fire = type => { for (const fn of events[type] || []) fn({target:control}); };
}
const VIEWS = ["home", "scan", "cards", "sets", "tools"];
function chooseLoosePaper() {
  const loose = getElementById("loose-input");
  getElementById("protected-input").checked = false;
  loose.checked = true;
  loose.onchange();
}
// (as index.html has them: every view starts hidden)
const views = VIEWS.map(name => Object.assign(getElementById("view-" + name), { hidden: true }));
const tabs = VIEWS.map(name => element("", { tagName: "BUTTON", dataset: { tab: name } }));
const modes = ["grid", "backs", "table"].map(mode => element("", { tagName: "BUTTON", dataset: { mode } }));
const lists = { ".view": views, "#tabs button": tabs, "#viewmode button": modes };

const kept = {};
const timers = [];
const keyHandlers = [];
let requests = 0;
const answers = pathname => pathname === "/api/state" ? state
  : pathname === "/api/ping" ? {ok:true, app:"card-grading", scanner:state.scanner, library_key:state.home?.source?.key,
    library:state.library, protected_cards:true, protected_retries:true, ff680w_pilot:true,
    protected_routes_v1:true, saved_scan_routes_v1:true,
    targeted_rescans:true, guided_rescans:true, feeder_confirmation:true, feeder_routes_v1:true, feeder_receipts:true, reviewed_rescans:true}
  : pathname === "/api/capture/check" ? {items:[]}
  : pathname === "/api/jobs" ? { ...state.jobs, queue: state.queue }
  : pathname === "/api/reader" ? state.reader || {}
  : pathname === "/api/grader" ? state.grader || {}
  : {};
const page = {
  console, Blob,
  crypto:require("node:crypto").webcrypto,
  document: {
    getElementById, body: element("body", { tagName: "BODY" }), activeElement: element("", { tagName: "BODY" }),
    createElement: tag => element("", { tagName: String(tag).toUpperCase(),
      ...(tag === "img" ? {currentSrc:"",complete:false,naturalWidth:0,naturalHeight:0} : {}) }),
    createElementNS: (space, tag) => element("", { tagName: String(tag) }),
    querySelectorAll: selector => lists[selector] || [], querySelector: () => null,
    addEventListener(type, fn) { if (type === "keydown") keyHandlers.push(fn); },
  },
  location: { hash: "" },
  history: {
    replaceState(data, title, hash) { page.location.hash = hash; },
    pushState(data, title, hash) { page.location.hash = hash; }
  },
  localStorage: { getItem: key => key in kept ? kept[key] : null, setItem(key, value) { kept[key] = String(value); },
    removeItem(key) { delete kept[key]; } },
  // the page's polling is not left to run: the timers are kept, and the test runs the ones that it wants
  setTimeout(action) { timers.push(action); return timers.length; },
  clearTimeout() {},
  fetch(url) {
    requests += 1;
    if (failFirst && requests === 1) return Promise.reject(new TypeError("Failed to fetch"));
    const answer = answers(String(url).split("?")[0]);
    return Promise.resolve({ ok: true, statusText: "OK", json: async () => JSON.parse(JSON.stringify(answer)) });
  },
  addEventListener() {}, scrollTo() {},
};
page.window = page;
vm.createContext(page);
// (``--moment <name>`` plays one of the scenes of page_moments.js)
const moment = flags.includes("--moment") && require("./page_moments.js")[flags[flags.indexOf("--moment") + 1]]({
  page, state, getElementById, lists, timers, keyHandlers, settled: () => settled(), run: script => vm.runInContext(script, page)});
process.on("unhandledRejection", error => errors.push("unhandled: " + (error && error.stack || error)));

const shown = () => views.filter(view => !view.hidden).map(view => view.id.replace("view-", ""));
const words = node => typeof node === "object" ? node.children.map(words).join(" ") : String(node);
const content = node => typeof node === "object" ?
  [node.textContent, ...node.children.map(content)].join(" ") : String(node);
// The VM has no decoder. Deliver the exact browser events, including missing
// files, and exercise the same controls with real images in browser_changes.js.
function finishComparison(host, failed = -1) {
  const images = host.querySelectorAll("img");
  for (const [i,img] of images.entries()) {
    Object.assign(img,{complete:true, naturalWidth:i === failed ? 0 : 330, naturalHeight:i === failed ? 0 : 462});
    if (i === failed) img.onerror(); else img.onload();
  }
  return images;
}
const settled = () => new Promise(resolve => setTimeout(resolve, 60));

// Preserve the full wire requests for inspection. Existing tests compare the
// repeatable settings of two passes separately from the single-use receipt.
const feedRequests = [];
function feedSettings(url, options) {
  const body = JSON.parse(options.body);
  assert.ok(["/api/scan/v1", "/api/scan/ff680w/v1", "/api/calibration/v1"].includes(url),
    "A replaced server must never receive an unversioned feeder action");
  assert.equal(options.method, "POST");
  assert.equal(options.redirect, "error");
  assert.equal(options.headers["X-Card-Library"], state.home.source.key);
  assert.equal(body.loose_confirmed, true);
  assert.equal(body.feeder_revision, state.jobs.feeder_revision);
  assert.ok(typeof body.feeder_revision === "string" && body.feeder_revision.trim());
  assert.equal(typeof body.device, "string");
  assert.ok(body.device.trim() && words(getElementById("feed-settings")).includes("Scanner · " + body.device),
    "Every pass must send the exact reviewed endpoint");
  if (body.rescan_target) assert.equal(body.single_sided, false);
  if (body.second_look) assert.equal(body.rescan_revision, state.jobs.revision);
  else assert.ok(!("rescan_revision" in body) && !("closer_ids" in body));
  assert.match(body.request_id, /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/i);
  assert.ok(!feedRequests.some(r => r.body.request_id === body.request_id), "Each pass needs a new UUID");
  const marker = JSON.parse(kept["cards.pendingFeeder"]);
  assert.deepEqual(marker, {library:state.home.source.key, root:state.library, request_id:body.request_id,
    kind:url === "/api/calibration/v1" ? "calibration" : "scan"}, "Persist only a reminder before sending a physical request");
  feedRequests.push({url, body});
  const {loose_confirmed, request_id, feeder_revision, ...settings} = body;
  return settings;
}
function confirmFeed() {
  const check = getElementById("feed-check"), start = getElementById("feed-start");
  assert.ok(dialog.open && !check.checked && start.disabled, "Expected a fresh, unchecked pass");
  check.checked = true;
  check.onchange();
  assert.ok(!start.disabled);
  const confirm = start.onclick;
  return Promise.all([confirm(), confirm()]);
}

function acknowledgeFeed() {
  const $ = getElementById;
  assert.ok(!$("feed-ack").hidden && !$("feed-ack").disabled && kept["cards.pendingFeeder"]);
  $("feed-ack").onclick();
  assert.ok($("feed-recovery").hidden && !kept["cards.pendingFeeder"] && !dialog.open);
}

// These requests are made by image elements and download links, outside api().
async function checkReaderAssets({run,$}, key) {
  await run('ensureFeature("calibration")');
  const pin = key ? "mac_reader_only=1&library_key=" + encodeURIComponent(key) : "";
  const card = {card_id:"asset 1", front_file:"images/A & #.jpg", image_revision:"r?5&"};
  const crop = "/image/images/A%20%26%20%23.jpg?";
  const version = "t=0-r%3F5%26" + (pin ? "&" + pin : "");
  const suffix = pin ? "?" + pin : "";
  const {imageUrl,cornerUrl,openOriginal} = run("({imageUrl,cornerUrl,openOriginal})");
  assert.equal(imageUrl(card,"front",120), crop + "w=120&" + version);
  assert.equal(imageUrl(card,"front"), crop + version);
  assert.equal(cornerUrl(card,"front","tl"), "/image/corner/asset%201/front/tl?" + version);
  for (const url of ["https://example.org/image/a","//example.org/api/submission.csv","/static/app.js",
      "/api/state","blob:sample","data:image/png;base64,AA"]) assert.equal(run("libraryAssetUrl")(url), url);

  const all = node => node && typeof node === "object" ? [node,...node.children.flatMap(all)] : [];
  const anchors = id => all($(id)).filter(n => n.tagName === "A").map(n => n.href);
  $("filter").value = "submit";
  $("filter").selectedOptions = [{textContent:"PSA queue"}];
  run('state.submission = {cards:1,fees:"25"}; state.cards[0].triage = "submit"; renderGrid()');
  assert.deepEqual(anchors("submitbar"), ["/api/submission.csv" + suffix]);
  $("lightbox").open = true;
  $("lightbox-media").style.setProperty = () => {};
  run('globalThis.getComputedStyle = () => ({width:"300px",height:"400px"})');
  const image = Object.assign($("lightboximg"), {naturalWidth:1200,naturalHeight:1600,decode:async () => {}});
  await openOriginal(card,"back",{});
  assert.equal(image.src,"/image/original/asset%201/back" + suffix);
  assert.deepEqual(anchors("original-data"), [image.src]);

  const base = "/api/calibration/one/pass/";
  run(`calibrationData = {sessions:[],profiles:[{id:"600-card",dpi:600}],runs:[{id:"pass",session:"one",profile:"600-card",
    edge:"A",feed:"short",card_count:1,dpi:600,issues:[],captured:"2026-12-28T08:00:00Z",
    driver:{pages:[{transfer:"JPEG"}]},pages:[{number:1,flagged:true,miscut:true,raw:{mm:1},saved:{mm:1},
      feed:"short",status:"thin",surround:{},corner_views:{}}]}]};
    calShown = "pass"; renderCalibrationReport()`);
  const assets = names => names.map(name => base + name + suffix);
  const report = all($("cal-report"));
  assert.deepEqual(anchors("cal-report"),assets(["report.json","page_0001.tif","page_0001.jpg"]));
  assert.deepEqual(report.filter(n => n.tagName === "IMG").map(n => n.src),assets(["crop_1.jpg","raw_1.png","saved_1.png"]));
  for (const [button,file] of [["View as scanned","source_1.png"],["View wider frame","surround_1.png"],["View crop","crop_1.jpg"]]) {
    report.find(n => n.tagName === "BUTTON" && words(n) === button).onclick();
    assert.equal(image.src,base + file + suffix);
  }
  run("globalThis.Image = class { async decode() { globalThis.cornerSource = this.src; } }");
  const panel = report.find(n => n.tagName === "DETAILS" && words(n).includes("Inspect original corners"));
  panel.open = true;
  panel.isConnected = false;
  await panel.ontoggle();
  assert.equal(run("cornerSource"),base + "source_1.png" + suffix);
  return report;
}

// Exercise the actual on-demand script URLs in the VM. Secondary test tabs
// start cold too and load only a tool they actually open.
function installFeatures(tab, onRequest = () => true) {
  const urls = vm.runInContext("featureFiles", tab);
  tab.document.head = {append(script) {
    const name = Object.keys(urls).find(key => urls[key] === script.src);
    if (!name || name === "guide-worker") throw new Error("Unrecognized tool " + script.src);
    const file = name + ".js";
    const bytes = require("node:zlib").gunzipSync(fs.readFileSync(path.join(staticDir, "compiled", file + ".gz")));
    const hash = require("node:crypto").createHash("sha256").update(bytes).digest("hex").slice(0,16);
    assert.equal(script.src, "/static/" + name + "." + hash + ".js");
    const accept = onRequest(name);
    queueMicrotask(() => {
      if (!accept) return script.onerror();
      vm.runInContext(bytes.toString(), tab, {filename:file});
      script.onload();
    });
  }};
}

// Reuse one address for several listeners. No route in this test leaves the stand-in.
async function checkMacSession(initial, external) {
  const bundle = require("node:zlib").gunzipSync(fs.readFileSync(path.join(staticDir,"compiled/app.js.gz"))).toString("utf8");
  const copy = data => JSON.parse(JSON.stringify(data));
  const reply = (data,status=200) => ({ok:status===200,status,json:async () => copy(data)});
  function newTab(fetch) {
    const nodes = new Map(), $ = id => nodes.get(id) || nodes.set(id, element(id)).get(id);
    const tab = {console, fetch, crypto:page.crypto, localStorage:page.localStorage, location:{hash:"#tools"},
      history:page.history, addEventListener() {}, scrollTo() {}, setTimeout() {}, clearTimeout() {},
      document:{...page.document,getElementById:$,querySelectorAll:() => [],querySelector:() => null,addEventListener() {}}};
    tab.window = tab;
    vm.createContext(tab);
    const run = script => vm.runInContext(script,tab);
    run(bundle);
    installFeatures(tab);
    return {run,$};
  }
  const original = copy(initial), key = original.home.source.key;
  const work = {number:7, kind:"identities", lane:"work", name:"Read on this Mac", state:"running",
    request_id:"mac:" + "a".repeat(32), cancellable:true, done:1, total:2, log:[]};
  original.jobs.work = work;
  original.cards[0].price_ungraded = "2.50";
  original.reader = original.grader = {reachable:null};
  const active = {...original.jobs, queue:original.queue, mac_reader_only:true, library_key:key, library:original.library};
  const terminal = {...active, work:{...work,state:"done",message:"Different session"}};
  // A work Stop is an acknowledgement, not a replacement for newer jobs data.
  for (const kind of ["preview", "tool", "pipeline"]) {
    const first = {...work, kind, request_id:"work:" + "a".repeat(32)};
    let releaseStop, calls = 0;
    const tab = newTab(async (path, options) => {
      if (path === "/api/cancel") {
        calls++;
        assert.deepEqual(JSON.parse(options.body), {lane:"work", number:first.number, request_id:first.request_id});
        return new Promise(resolve => { releaseStop = resolve; });
      }
      return reply(path === "/api/state" ? original : active);
    });
    await settled();
    for (const newer of [{...first, request_id:"work:" + "b".repeat(32)}, {...first, number:8},
                         {...first, state:"done", cancellable:false}, {...first, done:2}]) {
      tab.run("lanes.work = " + JSON.stringify(first));
      const stop = tab.run('run("/api/cancel", {lane:"work", number:lanes.work.number, request_id:lanes.work.request_id})');
      await settled();
      tab.run("lanes.work = " + JSON.stringify(newer));
      releaseStop(reply({...first, cancellable:false}));
      assert.ok(await stop);
      assert.deepEqual(copy(tab.run("lanes.work")), newer);
    }
    assert.equal(calls,4);
  }
  let next = original, jobs = active, hold, blocked = false;
  const calls = [];
  const {run,$} = newTab(async (path, options = {}) => {
    calls.push({path,headers:options.headers});
    if (blocked) return reply({library_changed:true,error:"Library changed"},409);
    if (hold && path === "/api/state") return new Promise(hold);
    if (path === "/api/jobs" || path === "/api/ping") return reply(jobs);
    return reply(path === "/api/state" ? next : {});
  });
  await settled();
  const check = () => {
    assert.ok(run("disconnected() && libraryChanged"));
    assert.match($("connection-status").textContent,/Mac reader only.*reload/i);
    assert.equal(run("state.home.source.key"), key);
    assert.equal(run("state.library"), original.library);
    assert.equal(run("state.cards[0].price_ungraded"), "2.50");
    assert.equal(run("lanes.work.state"), "running");
    assert.equal(run("state.mac_reader_only"),true);
    assert.equal(run('imageUrl({card_id:"test",front_file:"one.jpg"},"front")'),
      "/image/one.jpg?t=0-&mac_reader_only=1&library_key=" + encodeURIComponent(key));
    assert.ok($("review-on-mac").disabled);
    for (const id of external) assert.ok($(id).hidden,id);
  };
  const resume = async () => {
    jobs = active;
    next = original;
    blocked = false;
    const count = calls.length;
    await run("tick()");
    await assert.rejects(run('api("/api/settings",{fee:99})'), /Mac reader only/);
    assert.equal(calls.length,count);
    await $("reconnect").onclick();
    assert.ok(!run("disconnected()"));
    assert.ok($("connection-notice").hidden);
  };
  assert.ok(run('busy("work") && !disconnected()'));
  await run("tick()");
  assert.ok(!run("disconnected()"));
  // A working key alone cannot show a new server's jobs, cards or prices.
  for (const change of [{mac_reader_only:false},{mac_reader_only:"true"},{mac_reader_only:undefined},
        {library_key:"other"},{library:"/moved"},{library:undefined},{library_key:undefined}]) {
    jobs = {...terminal,...change};
    await run("tick()");
    check();
    await resume();
  }
  for (const change of [{mac_reader_only:false},{mac_reader_only:undefined},{mac_reader_only:1},
        {library:"/moved"},{home:{source:{key:"other"}}},{identity_queue:{...original.identity_queue,external_reader:true}},
        {identity_queue:{...original.identity_queue,mac_reader_only:undefined}}]) {
    next = {...original,cards:[{...original.cards[0],price_ungraded:"99.99"}],...change};
    await assert.rejects(run("refresh()"), /Mac reader only/);
    check();
    await $("reconnect").onclick();
    check();
    await resume();
  }
  // A delayed snapshot from before the mismatch must not silently resume this tab.
  let resolve;
  hold = send => { resolve = send; };
  const earlier = run("refresh()");
  hold = null;
  blocked = true;
  await run("tick()");
  check();
  resolve(reply(original));
  await assert.rejects(earlier);
  check();
  await resume();
  jobs = {...terminal,mac_reader_only:false};
  await assert.rejects(run('api("/api/ping")'));
  check();
  await resume();
  assert.ok(calls.every(({path}) => ["/api/state","/api/ping","/api/jobs"].includes(path)),JSON.stringify(calls));
  for (const {headers} of calls.slice(1)) {
    assert.equal(headers?.["X-Card-Library"],key);
    assert.equal(headers?.["X-Card-Mac-Reader-Only"],"1");
  }
  // A deliberate new page can use normal mode and still change libraries while idle.
  const regular = copy(original);
  regular.jobs.work = null;
  regular.mac_reader_only = regular.identity_queue.mac_reader_only = false;
  regular.identity_queue.external_reader = true;
  const regularCalls = [];
  const fresh = newTab(async (path,options) => {
    regularCalls.push({path,headers:options.headers});
    return reply(path === "/api/state" ? regular : {reachable:true});
  });
  await settled();
  for (const id of external) assert.equal(fresh.$(id).hidden,false,id);
  assert.ok(fresh.$("review-on-mac").hidden && fresh.$("manual-reader").hidden);
  regular.home.source.key = "normal-replacement";
  await fresh.run("refresh()");
  assert.equal(fresh.run("state.home.source.key"),regular.home.source.key);
  assert.ok(regularCalls.some(({path}) => path.startsWith("/api/reader?")));
  assert.ok(regularCalls.every(({headers}) => !headers?.["X-Card-Mac-Reader-Only"]));
  const pinned = copy(original);
  pinned.home.source.key = "Mac & +/?#%";
  const strict = newTab(async path => reply(path === "/api/state" ? pinned : {}));
  await settled();
  await checkReaderAssets(strict, pinned.home.source.key);
  const report = await checkReaderAssets(fresh, null);
  // An open ordinary report can survive a restart. Only the same library can adopt it.
  const previousKey = regular.home.source.key, previousPath = regular.library;
  const old = report.filter(n => n.tagName === "IMG" || n.tagName === "A");
  for (const n of old) n.getAttribute = name => n[name];
  fresh.run("document").querySelectorAll = selector => selector === "img[src], a[href]" ? old : [];
  regular.mac_reader_only = regular.identity_queue.mac_reader_only = true;
  regular.identity_queue.external_reader = false;
  for (const [otherKey,otherPath] of [["other",previousPath],[previousKey,"/different"]]) {
    regular.home.source.key = otherKey;
    regular.library = otherPath;
    await assert.rejects(fresh.run("refresh(true)"), /Reload/);
    assert.ok(fresh.run("libraryChanged && !macSession && !state.mac_reader_only"));
    assert.equal(fresh.run("state.home.source.key"),previousKey);
    assert.equal(fresh.run("state.library"),previousPath);
    assert.ok(old.every(n => !(n.tagName === "IMG" ? n.src : n.href).includes("library_key")));
  }
  regular.home.source.key = previousKey;
  regular.library = previousPath;
  await fresh.run("refresh(true)");
  assert.ok(fresh.run("state.mac_reader_only && !disconnected()"));
  const pin = "mac_reader_only=1&library_key=" + encodeURIComponent(previousKey);
  assert.ok(old.every(n => (n.tagName === "IMG" ? n.src : n.href).endsWith("?" + pin)));
  report.find(n => n.className === "cal-strip").onclick();
  assert.equal(fresh.$("lightboximg").src, "/api/calibration/one/pass/raw_1.png?" + pin);
  const digest = "/image/scans/file.jpg?t=0-&" + pin + "&sha256=" + "a".repeat(64);
  fresh.run("openLightbox")(digest,"Image evidence");
  assert.equal(fresh.$("lightboximg").src,digest);
}

// Re-evaluate the real bundle in a new tab. Only browser storage and the
// simulated server survive a reload, including a reload during the POST.
async function reloadWithFeedReminder(wrongLibrary = false) {
  const nodes = new Map(), reads = [];
  const $ = id => nodes.get(id) || nodes.set(id, element(id)).get(id);
  const tab = {console, crypto:page.crypto, localStorage:page.localStorage, location:{hash:"#scan"}, history:page.history,
    document:{...page.document, getElementById:$, querySelectorAll:() => [], querySelector:() => null, addEventListener() {}},
    addEventListener() {}, scrollTo() {}, setTimeout() {}, clearTimeout() {},
    fetch:async (url, options) => {
      reads.push([url, options?.method]);
      const reply = JSON.parse(JSON.stringify(answers(url.split("?")[0])));
      if (wrongLibrary && url === "/api/state") { reply.home.source.key = "other-library"; reply.jobs.scan = null; }
      return {ok:true, json:async () => reply};
    }};
  tab.window = tab;
  vm.createContext(tab);
  const packed = fs.readFileSync(path.join(staticDir, "compiled/app.js.gz"));
  vm.runInContext(require("node:zlib").gunzipSync(packed).toString("utf8"), tab);
  installFeatures(tab);
  await settled();
  assert.equal(vm.runInContext("feedRecovery.request_id", tab), feedRequests.at(-1).body.request_id);
  assert.ok(!$("feed-recovery").hidden && $("scan").disabled && $("cal-start").disabled && $("feed-ack").hidden);
  if (wrongLibrary) {
    assert.ok($("feed-inspect").disabled && !$("import").disabled, "Another library can import files but cannot release this feeder");
    await $("feed-inspect").onclick();
    assert.ok($("feed-ack").hidden);
  }
  await $("refreshscanners").onclick();
  assert.ok(reads.every(([url, method]) => !method && !url.startsWith("/api/scan")), "A reload must never contact a device");
  $("feed-ack").onclick();
  assert.ok(!$("feed-recovery").hidden && kept["cards.pendingFeeder"]);
}

// Use the actual discovery controls for the rescan and calibration fixtures.
// Supplying a scanner array alone must never make a page ready to feed.
async function discoverFixture(scanners) {
  const previous = page.fetch;
  state.scanner = true;
  vm.runInContext("state.scanner = true", page);
  page.fetch = async (url, opts) => {
    if (url === "/api/scanners/v1") return {ok:true, json:async () => ({installed:true, scanners})};
    if (url === "/api/ping") return {ok:true, json:async () => answers(url)};
    return previous(url, opts);
  };
  try {
    await getElementById("refreshscanners").onclick();
    assert.equal(vm.runInContext("scannersLoaded", page), true);
  } finally { page.fetch = previous; }
}

// No server or device. Drive the actual production handlers, including the
// capability check and authentication path, with a deliberately changing LAN.
async function verifyFeeder(html) {
  const run = script => vm.runInContext(script, page), $ = getElementById;
  const fixtureFetch = page.fetch, reads = [], imports = [], attempts = [];
  const inspectionRequests = [];
  let inspectionReply, inspectionDelay;
  const reply = (data, status = 200) => ({ok:status === 200, status, json:async () => data});
  const net = "epsonds:net:pretend", usb = "epsonds:libusb:001:002";
  const devices = [net, usb, "epsonds:usb:1", "epsonds:net:", "epsonds:net:bad name", "epsonds:libusb:2\n",
    "other:flatbed"].map(device => ({device, preferred:true, label:"Test scanner"}));
  devices.push({device:"epsonds:net:unlisted", preferred:false, label:"Other scanner"});
  let available = devices, capability = true, legacy = false, failure = "", delayPing, whilePosting, authReads = 0;
  let ping = {}, discovery = {}, refreshes = 0, discoveryReads = 0, delayDiscovery;
  const calibration = {session:"new", sessions:[], runs:[], inspections:{}, card_driver:false,
    profiles:[{id:"300-card", dpi:300, area_mm:[110,100]}], comparison:{pairs:[]}};
  const lane = (number, kind = "scan") => ({lane:"scan", number, kind, name:"Test pass", state:"running", log:[]});
  const pass = () => feedRequests.at(-1).body;
  const finish = (step = "") => {
    Object.assign(state.jobs.scan, {state:"done", step});
    run("adopt(" + JSON.stringify(state.jobs) + ")");
  };
  const open = () => $("scan").onclick();
  const selectDevice = name => { $("device").value = name; $("device").fire("change"); };
  const discover = async (id = "refreshscanners") => {
    refreshes++;
    const before = discoveryReads;
    await $(id).onclick();
    assert.equal(discoveryReads, before + 1, "A deliberate refresh must issue one discovery request");
  };
  const change = (id, checked) => { $(id).checked = checked; $(id).fire("change"); };
  const expectNoPass = async action => {
    const before = attempts.length;
    await action();
    assert.equal(attempts.length, before, "Unexpected physical request");
    assert.ok(!dialog.open, "Blocked action left a review open");
  };
  const send = async (action = open, path = "/api/scan/v1") => {
    const before = attempts.length;
    const receipts = feedRequests.length;
    await action();
    assert.equal(attempts.length, before, "Starting a review must not start a pass");
    const settings = words($("feed-settings"));
    await confirmFeed();
    assert.equal(attempts.length, before + 1, "Expected one POST per confirmed pass");
    assert.equal(feedRequests.length, receipts + 1, "The POST was missing a valid one-use receipt");
    assert.equal(attempts.at(-1), path);
    assert.ok(!dialog.open);
    if (path === "/api/scan/ff680w/v1") {
      const {pilot_cards, second_look} = pass();
      assert.ok(settings.startsWith(pilot_cards + (pilot_cards === 1 ? " card" : " cards") + " this pass · "));
      assert.match(settings, /600 dpi · Duplex · JPEG 100 · Overscan \+ paper end/);
      assert.match(settings, /Leading corners may still clip.*Double-feed detection uses the device default and is not confirmed/);
      assert.match(settings, /Each pass needs fresh approval.*safe feeding.*scanner, paper and count/);
      assert.match(settings, /Check count, order, condition and both saved faces after each pass.*Stop on any mismatch/);
      if (second_look) {
        assert.match(settings, /same face up.*same copy 180°.*opposite edge.*One approved physical copy.*front to front and back to back/);
        assert.doesNotMatch(settings, /20 cards|20-card plan/);
      } else if (pilot_cards === 3) {
        assert.match(settings, /3-card pass is separate/);
        assert.doesNotMatch(settings, /then 4/);
      } else {
        assert.match(settings, /20 cards.*1 \+ 4 \+ 5 \+ 10 new cards in separate passes.*Never rescan the stack/);
      }
    } else assert.doesNotMatch(settings, /20 cards|20-card plan|fresh approval|Leading corners may still clip/);
    if (path !== "/api/calibration/v1") assert.equal(pass().check_before_add, true);
  };
  page.document.querySelector = selector => selector === "main" ? $("main") : null;
  for (const id of ["scan-center","rescan-dialog","sign-in","inbox-dialog"]) {
    $(id).showModal = () => { $(id).open = true; };
    $(id).close = () => { $(id).open = false; };
  }
  $("sign-in").showModal = () => {
    $("server-token").value = "fixture-only";
    queueMicrotask(() => $("sign-in-form").onsubmit({preventDefault() {}}));
  };
  page.fetch = async (url, options = {}) => {
    if (!options.method) {
      reads.push(url);
      if (url === "/api/scanners/v1") {
        discoveryReads++;
        assert.equal(discoveryReads, refreshes, "Discovery outside an explicit refresh");
        assert.equal(options.redirect, "error");
        assert.equal(options.cache, "no-store");
        assert.equal(options.headers["X-Card-Library"], state.home.source.key);
        if (delayDiscovery) await delayDiscovery;
        if (failure === "discovery auth") return reply({error:"Sign in"}, 401);
        if (!available) throw new TypeError("Discovery interrupted");
        return reply({installed:true, scanners:available, ...discovery});
      }
      if (url === "/api/ping") {
        assert.equal(options.redirect, "error");
        assert.equal(options.cache, "no-store");
        if (delayPing) await delayPing;
        return reply(legacy ? {library_key:state.home.source.key} :
          {...answers(url), ff680w_pilot:capability, ...ping});
      }
      if (url.startsWith("/api/calibration")) return reply(calibration);
      if (url === "/api/state" && authReads) { authReads--; return reply({error:"Sign in"}, 401); }
      return fixtureFetch(url, options);
    }
    if (url === "/api/session") return reply({});
    if (url === "/api/failed_scans/inspect") {
      assert.equal(options.redirect, "error");
      assert.equal(options.method, "POST");
      assert.equal(options.headers["X-Card-Library"], state.home.source.key);
      inspectionRequests.push(JSON.parse(options.body));
      if (inspectionDelay) await inspectionDelay;
      return reply(inspectionReply);
    }
    if (url === "/api/failed_scans/restore" || url === "/api/failed_scans/delete/v1") {
      assert.equal(options.redirect, "error");
      assert.equal(options.headers["X-Card-Library"], state.home.source.key);
      const body = JSON.parse(options.body);
      imports.push({url, body});
      return url.endsWith("/restore") ? reply({restored:"kept"}) : reply({deleted:body.name});
    }
    if (["/api/upload/v1","/api/import/v1","/api/capture/check","/api/failed_scans/retry/v1"].includes(url)) {
      assert.equal(options.redirect, "error");
      assert.equal(options.headers["X-Card-Library"], state.home.source.key);
      const body = JSON.parse(options.body);
      imports.push({url, body});
      if (url === "/api/capture/check") return reply({items:[]});
      if (failure === "lost import") throw new TypeError(failure);
      if (url === "/api/upload/v1") return reply({already_added:true, upload_id:body.upload_id});
      return reply(state.jobs.scan = lane(800 + imports.length, "import"));
    }
    attempts.push(url);
    feedSettings(url, options);
    if (whilePosting) await whilePosting();
    if (failure === "delayed-receipt") {
      const delayed = {...lane(attempts.length),request_id:pass().request_id};
      state.jobs.scan = {...lane(attempts.length + 1),request_id:"next-physical-pass"};
      run("adopt("+JSON.stringify(state.jobs)+")");
      return reply(delayed);
    }
    if (failure === "offline") throw new TypeError("Dropped response. Try again.");
    if (failure === "redirect") return {...reply({}), redirected:true};
    if (failure === "broken") return {ok:true, status:200, json:async () => { throw new SyntaxError(); }};
    if (failure === "missing") return reply({});
    if (failure === "unrelated") return reply(lane(71, "import"));
    if (failure === "legacy") return reply({...lane(72),kind:undefined});
    if (failure === "missing-id") return reply({...lane(73), state:"done"});
    if (failure === "wrong-id") return reply({...lane(74), request_id:"different", state:"done"});
    if (typeof failure === "object") return reply({...lane(75), state:"done", request_id:pass().request_id, ...failure});
    if (failure) return reply({error:"Please scan again."}, failure);
    return reply(state.jobs.scan = {...lane(attempts.length, url === "/api/calibration/v1" ? "calibration" : "scan"),
      request_id:pass().request_id});
  };
  const notice = html.match(/<dialog id="feed-dialog"[\s\S]*?<\/dialog>/)[0];
  assert.match(notice, /aria-describedby="feed-settings feed-safety feed-stop"/);
  for (const word of ["inexpensive","flat","undamaged","loose","plain","uncoated","paper","plastic","sleeves","protected",
    "holders","valuable","graded","thick stack","bends","resistance","misfeeds","damage","count",
    "unknown stock","jams","double feeds","lost connection","Do not reload","missing cards","saved originals",
    "No automatic retry","Confirm every pass"])
    assert.ok(notice.includes(word), "Missing warning about " + word);
  state.scanner = true;
  state.jobs.scan = null;
  state.jobs.feeder_revision = "simulated-final-pass";
  await run("refresh()");
  await run('showTab("scan", false)');
  run('showTab("scan"); chooseSource("feeder"); $("batch").value = "box03"; $("resolution").value = "300"');
  assert.ok(!run("scannerReady() || guidedScannerReady()"));
  await expectNoPass(open);
  await run('$("calibration").open = true; loadCalibration("new")');
  assert.ok($("cal-start").disabled && $("cal-inspect").disabled);
  $("calibration").open = false;
  assert.ok(!reads.includes("/api/scanners/v1"), "Restoring a tab or opening calibration must not contact devices");
  assert.doesNotMatch(html, /first Epson|automatic Epson selection/i);
  ping = {feeder_confirmation:false};
  await $("refreshscanners").onclick();
  assert.match($("noscanner").textContent, /Update CardAtlas/);
  assert.equal(discoveryReads, 0, "An old server cannot start discovery");
  ping = {};
  failure = "discovery auth";
  await discover();
  assert.match($("noscanner").textContent, /Sign in/);
  failure = "";
  for (discovery of [{installed:false}, {scanners:null}, {scanners:[]}, {scanners:[devices[0],devices[0]]}]) {
    await discover();
    assert.ok(!run("scannerReady()") && $("scan").disabled && !$("device").value);
    await expectNoPass(open);
  }
  discovery = {};
  // Discovery can choose a profile. The operator still chooses the exact
  // pilot address and confirms the load, even with just one Epson attached.
  const fastFoto = {...devices[0], label:"Epson FF-680W (Wi-Fi)"};
  available = [fastFoto];
  capability = false;
  await discover();
  assert.ok(!run("pilotMode"));
  capability = true;
  const otherEpson = {...devices[1], label:"Epson DS-530 (USB)"};
  available = [fastFoto, otherEpson];
  run("resetScanners()");
  await discover();
  assert.ok(!run("pilotMode"), "Mixed models still need a profile choice");
  available = [otherEpson];
  await discover();
  assert.ok(!run("pilotMode"));
  run("resetScanners()");
  available = [fastFoto, {...devices[1], label:"EPSON FF680W (USB)"}];
  await discover();
  assert.ok(run("pilotMode") && !$("pilot-device").value && $("scan").disabled);
  available = [fastFoto];
  await expectNoPass(async () => {
    await discover();
    assert.ok(run("pilotMode") && !$("pilot-device").value && $("scan").disabled);
    assert.match(words($("scanmode")), /600 dpi.*Overscan \+ paper end/);
    assert.ok(!kept["cards.feedMode"], "An automatic default must not become a saved choice");
    await open();
    $("pilot-device").value = net;
    $("pilot-device").onchange();
    await open();
    assert.ok(dialog.open);
    assert.match(words($("feed-settings")), /600 dpi.*Overscan \+ paper end/);
    $("feed-cancel").onclick();
  });
  // A new calibration can be opened before discovery, or after it.
  const originalCalibration = {...calibration};
  const latest = {device:net, checked_at:"2026-12-20", speeds:[], overscan:true,
    positions:{front:{},back:{},origin:{}}, card_modes:["native", "overscan", "overscan-end"]};
  calibration.card_driver = true;
  calibration.inspections = {[net]:{latest}};
  calibration.profiles = [...calibration.profiles,
    ...["native", "overscan", "overscan-end"].flatMap(card_mode => [300,600].map(dpi =>
      ({id:dpi + "-" + card_mode, dpi, card_mode, speed:"default"})))];
  await expectNoPass(async () => {
    await run('loadCalibration("new")');
    assert.equal(run("calSlot"), "600-overscan-end/A");
    assert.equal($("cal-double-feed").value, "default");
    $("cal-driver").value = "standard";
    $("cal-driver").onchange();
    assert.equal(run("calSlot"), "300-card/A");
    run("resetScanners()");
    latest.card_modes = ["native", "overscan"];
    await run('loadCalibration("new")');
    await discover("cal-refresh");
    assert.equal(run("calSlot"), "600-overscan/A");
    latest.card_modes = ["native"];
    await run('loadCalibration("new")');
    assert.equal(run("calSlot"), "300-card/A");
  });
  Object.assign(calibration, originalCalibration);
  await run('loadCalibration("new")');
  $("feed-standard").onclick();
  await discover();
  assert.ok(!run("pilotMode") && $("resolution").value === "300" && kept["cards.feedMode"] === "standard");
  run("resetScanners()");
  available = devices;
  await discover();
  assert.ok(!$("device").value && $("scan").disabled && $("scanoptions").open);
  assert.match($("noscanner").textContent, /Choose one scanner/);
  assert.ok(!run("guidedScannerReady()"));
  assert.notEqual(words($("device").children[1]), words($("device").children[2]), "The same model can have two addresses");
  await expectNoPass(open);
  for (const name of ["", "missing", "epsonds:net:bad name", "epsonds:net:", "epsonds:libusb:2\n"]) {
    selectDevice(name);
    await expectNoPass(open);
  }
  selectDevice(usb);
  await send();
  assert.equal(pass().device, usb);
  finish();
  await expectNoPass(async () => { await open(); selectDevice(net); await confirmFeed(); });
  selectDevice(usb);
  available = [devices[0],devices.at(-1)];
  await expectNoPass(async () => { await open(); await discover(); });
  assert.ok(!$("device").value && $("scan").disabled, "The previous device disappeared, do not switch to the sole remaining Epson");
  await expectNoPass(open);
  selectDevice(devices.at(-1).device);
  await send();
  assert.equal(pass().device, devices.at(-1).device, "A listed nonpreferred device needs an explicit choice");
  finish();
  run("resetScanners()");
  await discover();
  assert.equal($("device").value, net, "Preselect the sole preferred address, never send an unspecified device");
  let releaseDiscovery;
  delayDiscovery = new Promise(done => { releaseDiscovery = done; });
  const pendingDiscovery = discover();
  await settled();
  assert.ok($("refreshscanners").disabled && $("scan").disabled && !run("guidedScannerReady()"));
  run("pollErrors = 3; renderConnection(); pollErrors = 0; renderConnection()");
  releaseDiscovery();
  await pendingDiscovery;
  delayDiscovery = null;
  assert.ok(!run("scannersLoaded || scannerReady()"), "An old discovery must not revive a disconnected scanner");
  await discover();
  state.scanner = false;
  await run("refresh()");
  state.scanner = true;
  await run("refresh()");
  assert.ok(!run("scannersLoaded || scannerReady()"), "A returning server requires deliberate discovery");
  await discover();
  await expectNoPass(async () => { await open(); run("detectedScanners = []"); await confirmFeed(); });
  await discover();
  await expectNoPass(async () => { await open(); run("detectedScanners.push(detectedScanners[0])"); await confirmFeed(); });
  await discover();
  await expectNoPass(async () => { await open(); run("scannersLoaded = false"); await confirmFeed(); });
  await discover();
  await expectNoPass(async () => {
    let release;
    delayPing = new Promise(done => { release = done; });
    await open();
    const pending = confirmFeed();
    selectDevice(devices.at(-1).device);
    release();
    await pending;
    delayPing = null;
  });
  selectDevice(net);
  // A delayed ping must not revive a cancelled pass or dismiss its replacement.
  let releasePing;
  delayPing = new Promise(done => { releasePing = done; });
  await open();
  const stalePass = confirmFeed(), beforeStale = attempts.length;
  $("feed-cancel").onclick();
  await open();
  releasePing();
  await stalePass;
  delayPing = null;
  assert.ok(dialog.open && !$("feed-check").checked && attempts.length === beforeStale);
  $("feed-cancel").onclick();
  await open();
  const first = $("feed-start").onclick, beforeReview = attempts.length;
  await first();
  assert.equal(attempts.length, beforeReview);
  await open();
  assert.equal($("feed-start").onclick, first, "Double-click replaced an open confirmation");
  $("feed-cancel").onclick();
  await expectNoPass(first);
  await expectNoPass(async () => {
    await open();
    $("feed-check").checked = true;
    $("feed-check").onchange();
    await first();
    dialog.oncancel();
  });
  await expectNoPass(async () => { await open(); run("feedReview.expires = Date.now() - 1"); await confirmFeed(); });
  for (const path of ["/api/scan", "/api/scan/ff680w", "/api/calibration"])
    await assert.rejects(run('api("' + path + '", {})'), /Review the cards/);
  await assert.rejects(run('api("/api/scan/v1", {})'), /Review the cards/);
  await assert.rejects(run('api("/api/calibration/v1", {})'), /Review the cards/);
  await assert.rejects(run('requestJSON("/api/scan/ff680w/v1", {method:"POST",redirect:"error"})'), /Review the cards/);
  await expectNoPass(async () => { await open(); change("flip", true); await confirmFeed(); });
  await expectNoPass(async () => { await open(); $("batch").value = "box04"; await confirmFeed(); });
  await expectNoPass(async () => { await open(); run('state.home.source.key = "changed"'); await confirmFeed(); });
  await run("refresh()");
  await discover();
  await expectNoPass(async () => {
    await open();
    state.jobs.scan = lane(69);
    run("adopt(" + JSON.stringify(state.jobs) + ")");
    await $("feed-start").onclick();
    finish();
  });
  await expectNoPass(async () => {
    await open();
    state.jobs.scan = {...lane(70), state:"done"};
    await confirmFeed();
    run("adopt(" + JSON.stringify(state.jobs) + ")");
  });
  await expectNoPass(async () => { await open(); run('showTab("tools")'); });
  run('showTab("scan")');
  await send();
  assert.equal(pass().resolution, 300);
  assert.equal(pass().flip, true);
  assert.ok(!("pilot_cards" in pass()) && pass().device === net);
  await expectNoPass(open);
  finish();

  // Revalidate the original app, library, scanner and support at confirmation.
  // A verification failure invalidates the discovery without probing again.
  for (const bad of [{ok:false}, {ok:1}, {ok:undefined}, {app:"other"}, {app:undefined},
    {library_key:"other"}, {library:"/changed"}, {library:undefined}, {scanner:false}, {scanner:"true"},
    {scanner:undefined}, {feeder_receipts:false}, {feeder_receipts:1}, {feeder_receipts:undefined},
    {feeder_routes_v1:false}, {feeder_routes_v1:"true"}, {feeder_routes_v1:1}, {feeder_routes_v1:undefined},
    {feeder_confirmation:false}, {feeder_confirmation:1}, {feeder_confirmation:undefined}]) {
    const before = discoveryReads;
    await expectNoPass(async () => { await open(); ping = bad; await confirmFeed(); });
    assert.ok($("scan").disabled && !run("guidedScannerReady()"));
    assert.equal(discoveryReads, before);
    assert.match($("toast").textContent, /No pass was sent/);
    ping = {};
    await discover();
  }
  // Only a strict boolean and a selected endpoint from this discovery count.
  available = devices;
  for (const flag of [false, undefined, "true", 1]) {
    capability = flag;
    await discover();
    $("feed-pilot").onclick();
    assert.ok($("feed-modes").hidden && !run("pilotMode"));
    assert.match($("noscanner").textContent, /private driver/);
  }
  capability = true;
  await discover();
  $("feed-pilot").onclick();
  assert.deepEqual($("pilot-device").children.map(o => o.value), ["",net,usb]);
  for (const value of ["", "epsonds:net:missing", "other:flatbed", "epsonds:net:bad name"]) {
    $("pilot-device").value = value;
    await expectNoPass(open);
  }
  $("pilot-device").value = usb;
  for (const count of ["", "0", "2", "6", "11", "20"]) {
    $("pilot-cards").value = count;
    await expectNoPass(open);
  }
  const pilotPath = "/api/scan/ff680w/v1";
  $("fullarea").checked = $("single").checked = true;
  for (const count of [1,3,4,5,10,10]) {
    $("pilot-cards").value = String(count);
    await send(open, pilotPath);
    assert.match($("feed-load").textContent, new RegExp("exactly " + count + " card"));
    assert.equal(pass().pilot_cards, count);
    assert.equal(pass().device, usb);
    assert.equal(pass().resolution, 600);
    assert.equal(pass().single_sided, false);
    assert.equal(pass().full_area, false);
    assert.equal(pass().flip, true);
    assert.ok(!("profile" in pass()) && !("capture_options" in pass()));
    finish();
  }
  await expectNoPass(async () => { await open(); $("pilot-device").value = net; await confirmFeed(); });
  await expectNoPass(async () => {
    let release;
    delayPing = new Promise(done => { release = done; });
    await open();
    const pending = confirmFeed();
    $("pilot-cards").value = "4";
    release();
    await pending;
    delayPing = null;
  });
  await expectNoPass(async () => { await open(); capability = false; await confirmFeed(); });
  assert.ok(run("pilotMode") && $("scan").disabled && !$("feed-modes").hidden);
  available = null;
  await discover();
  assert.ok(run("pilotMode") && !$("pilot-device").value && $("scan").disabled);
  available = devices;
  capability = true;
  await discover();
  selectDevice(net);
  $("pilot-device").value = net;
  $("pilot-cards").value = "10";
  change("second", true);
  await expectNoPass(async () => { await open(); ping = {reviewed_rescans:false}; await confirmFeed(); });
  ping = {};
  await discover();
  selectDevice(net);
  $("pilot-device").value = net;
  const previousRevision = state.jobs.revision;
  await expectNoPass(async () => { await open(); state.jobs.revision = "changed"; await confirmFeed(); });
  state.jobs.revision = previousRevision;
  await expectNoPass(async () => {
    await open();
    state.jobs.feeder_revision = "another-client-used-the-scanner";
    await confirmFeed();
  });
  state.jobs.feeder_revision = "simulated-final-pass";
  await send(open, pilotPath);
  assert.ok(!("closer_ids" in pass()));
  assert.equal(pass().pilot_cards, 1);
  assert.ok(pass().second_look && !pass().single_sided && !pass().rescan_target);
  finish();
  assert.equal($("pilot-cards").value, "10");
  assert.ok($("single").checked && $("fullarea").checked && $("resolution").value === "300");

  // A changed timestamp can invalidate one recovered position without
  // moving it ahead of the other original or shortening the physical stack.
  {
    const current = run("state"), {cards} = current, {loads} = current.home;
    const first = {...cards[0], card_id:"Review-0001", player:"", load_id:"interrupted", load_place:1, load_size:10,
      scanned_at:"2026-12-25", duplicate:"", second_look:"", set_aside:"Check", kept_apart:"", closer_look:"Check"};
    const second = {...first, card_id:"Review-0002", load_place:"", load_size:"", receipt_order:2, scanned_at:"2026-12-26"};
    current.cards = [second, first];
    current.home.loads = [{id:first.load_id, scanned_at:first.scanned_at, card_ids:[first.card_id, second.card_id]}];
    $("aside").open = $("closer").open = true;
    run("renderAside(); renderCloser()");
    assert.match(words($("asidelist")), /Review-0001.*Review-0002/);
    assert.match(words($("asidelist")), /Original load of 10 cards/);
    for (const list of [$("asidelist"), $("closerlist")]) {
      const rows = list.children.filter(node => node.className === "asiderow").map(words);
      assert.ok(rows.some(row => /1 of 10.*Review-0001.*10 from the last/.test(row)));
      const uncertain = rows.find(row => row.includes("Review-0002"));
      assert.match(uncertain, /Stack position unverified/);
      assert.doesNotMatch(uncertain, / of |from the last|2026-12-26/);
    }
    assert.match(words(run('repairHeadline({card_id:"Review-0002",place:0,total:0})')), /Stack position unverified/);
    current.cards = cards;
    current.home.loads = loads;
    $("aside").open = $("closer").open = false;
    run("asideBefore = null; renderAside(); renderCloser()");
  }

  // Every entry point validates the current original, not just the old row
  // captured by a click handler. A guided step can move on another device.
  run('state.cards.forEach(c => c.closer_look = ""); state.cards[0].closer_look = "Check corners"; $("closer").open = true; renderCloser()');
  await send($("closerscan").onclick, pilotPath);
  assert.deepEqual(pass().closer_ids, [state.cards[0].card_id]);
  assert.equal(pass().pilot_cards, 1);
  assert.ok(pass().second_look && !pass().single_sided && pass().resolution === 600);
  finish();
  $("feed-standard").onclick();
  await send($("closerscan").onclick);
  assert.deepEqual(pass().closer_ids, [state.cards[0].card_id]);
  assert.ok(pass().second_look && !pass().single_sided && pass().resolution === 600);
  finish();
  $("feed-pilot").onclick();
  const original = run("state.cards[0]"), id = original.card_id;
  const setup = () => run('prepareRescan("feeder", state.cards[0])');
  for (const [property, value] of Object.entries({protection:"manual",grading_status:"submitted",value:"35",worth:"5",
    price_ungraded:"5", price_dearest:"5", triage:"submit", miscut:"yes", kept_apart:"yes", set_aside:"Flagged", worth_grading:true})) {
    const previous = original[property];
    original[property] = value;
    setup();
    assert.equal(run("preparedRescan"), null, "Prepared a blocked " + property);
    await expectNoPass($("closerscan").onclick);
    original[property] = previous;
  }
  const drafts = run("cardEdits");
  for (const change of [{pending:[{protection:"manual"}], failed:{}},
    {pending:[], failed:{protection:{value:"manual"}}}, {pending:[], failed:{value:{value:"100.00"}}}]) {
    drafts.set(id, change);
    setup();
    assert.equal(run("preparedRescan"), null);
    await expectNoPass($("closerscan").onclick);
    drafts.delete(id);
  }
  original.grading_status = "returned";
  run('showRescanSetup(state.cards[0])');
  assert.ok($("rescan-feeder").hidden && $("rescan-folder").disabled && $("rescan-photos").disabled);
  $("rescan-close").onclick();
  original.grading_status = "";
  setup();
  assert.ok($("single-choice").hidden && $("single").disabled && !$("single").checked);
  const stamp = original.scanned_at;
  await expectNoPass(async () => { await open(); original.scanned_at = "replaced"; await confirmFeed(); });
  original.scanned_at = stamp;
  await expectNoPass(async () => { await open(); original.protection = "detected"; await confirmFeed(); });
  original.protection = "";
  await send(open, pilotPath);
  assert.equal(pass().pilot_cards, 1);
  assert.equal(pass().rescan_target, id);
  assert.equal(pass().rescan_stamp, stamp);
  finish();
  run(`state.rescan_session = {step:"one", version:"v1", total:1, done:0, accepted:0, skipped:0, aside:0,
    current:{card_id:state.cards[0].card_id, phase:"ready", feeder_allowed:true, message:"Feed the opposite edge first.", reason:"Corner"}};
    openCenter("session")`);
  const guided = () => run('scanSession(state.cards[0], "one")');
  $("feed-standard").onclick();
  run("resetScanners(); drawSession()");
  assert.match(words($("center-content")), /Scanner settings/);
  assert.doesNotMatch(words($("center-content")), /Review 600 dpi pass/);
  await expectNoPass(guided);
  await discover();
  await expectNoPass(guided);
  selectDevice(net);
  const currentStep = run("state.rescan_session.current");
  // An unassigned second look has no directed read. The model may be explicitly disabled.
  const queue = run("state.identity_queue"), controls = () => $("center-content").children
    .find(n => n.className?.includes("session-options")).children;
  const originalCards = run("state.cards");
  run('state.cards = [...state.cards, {...state.cards[0], card_id:"waiting-scan", card_code:"", second_look:"yes"}]');
  Object.assign(currentStep, {phase:"identify", scan_id:"waiting-scan"});
  run("state.identity_queue = {items:[]}; drawSession()");
  assert.ok(controls().some(b => words(b) === "Identify this scan"));
  run("state.identity_queue = {items:[], local_reader:true, external_reader:true}; drawSession()");
  const previousRead = controls().find(b => words(b) === "Identify with model");
  assert.ok(previousRead);
  run("state.identity_queue.external_reader = false; drawSession()");
  assert.doesNotMatch(words($("center-content")), /Identify (this scan|with model)|Accept & continue/);
  const enter = controls().find(b => words(b) === "Enter details");
  assert.match(enter.className, /primary/);
  assert.ok(controls().some(b => words(b) === "Compare scans"));
  await expectNoPass(previousRead.onclick);
  await expectNoPass(enter.onclick);
  assert.equal(run("selected"), currentStep.scan_id);
  assert.ok($("edit-details").open);
  run("closeDetail()");
  run("state").identity_queue = queue;
  run("state").cards = originalCards;
  delete currentStep.scan_id;
  for (const phase of ["compare", "identify", "multiple", "changed"]) {
    currentStep.phase = phase;
    run("drawSession()");
    assert.doesNotMatch(words($("center-content")), /Scan again|Prepare another capture|Review 600 dpi pass/);
  }
  Object.assign(currentStep, {phase:"result", backed:6, jpeg_review:["back bottom-left","back bottom-right"], ok:false});
  run("drawSession()");
  assert.match(words($("center-content")), /6 of 8 corners have confirmed 0.5 mm backing/);
  assert.match(words($("center-content")), /original Epson JPEG.*bottom-left, bottom-right/);
  assert.doesNotMatch(words($("center-content")), /Prepare another capture|Review 600 dpi pass/);
  for (const k of ["backed","jpeg_review","ok"]) delete currentStep[k];
  currentStep.phase = "ready";
  for (const permission of [false, undefined, "true"]) {
    currentStep.feeder_allowed = permission;
    run("drawSession()");
    assert.doesNotMatch(words($("center-content")), /Review 600 dpi pass|Scanner settings/);
    assert.match(words($("center-content")), /Choose photos/);
    await expectNoPass(guided);
    setup();
    assert.equal(run("preparedRescan"), null);
  }
  currentStep.feeder_allowed = true;
  await expectNoPass(async () => {
    await guided();
    currentStep.feeder_allowed = false;
    await confirmFeed();
  });
  currentStep.feeder_allowed = true;
  await send(guided);
  assert.equal(pass().device, net);
  assert.equal(pass().rescan_step, "one");
  finish();
  $("feed-pilot").onclick();
  $("pilot-device").value = net;
  await expectNoPass(async () => { await guided(); run('state.rescan_session.step = "two"'); await confirmFeed(); });
  run('state.rescan_session.step = "one"');
  whilePosting = async () => {
    await run('changeSession("skip")');
    await guided();
  };
  await send(guided, pilotPath);
  whilePosting = null;
  assert.equal(pass().pilot_cards, 1);
  assert.equal(pass().rescan_step, "one");
  assert.equal(pass().rescan_target, id);
  finish();
  run('centerDialog.close(); state.rescan_session = null');
  run('state.cards[0].feeder_hold = "In-hand inspection flagged creases."');
  assert.ok(run("requiresNonFeeder(state.cards[0])"));
  run('showRescanSetup(state.cards[0])');
  assert.ok($("rescan-feeder").hidden && $("rescan-feeder").disabled);
  assert.match($("rescan-blocked").textContent, /creases/);
  assert.ok(!$("rescan-photos").disabled);
  $("rescan-dialog").close();
  run("delete state.cards[0].feeder_hold");
  const tooltip = run(`tile({...state.cards[0], value:"10", own_grade:"", ai_grade:"", scan_grade:"6",
    grade_review:{level:"low", advice:"Measured 4 of 8 corners. Feed the opposite edge first."}},[])`);
  const tree = el => el && typeof el === "object" ? [el, ...el.children.flatMap(tree)] : [];
  const hint = tree(tooltip).find(n => n.className?.includes("float-grade")).title;
  assert.match(hint, /Measured 4 of 8/);
  assert.doesNotMatch(hint, /opposite edge/i);
  assert.ok(!run('captureAdvice("Feed the opposite edge first.")').includes("edge first"));
  const findings = run('captureAdvice("3 of 8 have 0.5 mm backing. Check the original pages. For a suitable loose card, use the opposite edge.")');
  assert.ok(findings.startsWith("3 of 8 have 0.5 mm backing. Check the original pages.") && !findings.includes("opposite edge"));
  assert.ok(!run('jobMessage({kind:"scan",message:"Check USB, and press Scan feeder again."})').includes("again"));
  assert.doesNotMatch(run('jobMessage({kind:"calibration",message:"Lost connection. Try again."})'), /try again/i);

  const glare = run('captureAdvice("Move the light to one side or tilt the sleeve away from it.")');
  assert.ok(glare.includes("photos") && !glare.includes("tilt the sleeve"));
  const priorJam = "Transfer failed at pair 2. Check the feeder for a jam or double feed and separate the cards. Any completed pages were kept.";
  const jamDetail = run(`jobMessage({kind:"scan",message:${JSON.stringify(priorJam)}})`);
  for (const bit of ["pair 2", "jam or double feed", "completed pages", "saved originals", "No automatic retry"])
    assert.ok(jamDetail.includes(bit), "Lost " + bit);
  assert.doesNotMatch(jamDetail, /separate the cards/);
  for (const instruction of ["Feed the cards again.", "Re-feed this card.", "Reload the feeder.", "Retry the scan."]) {
    const old = run(`jobMessage({kind:"scan",message:${JSON.stringify(instruction)}})`);
    assert.ok(!old.includes(instruction) && old.includes("Confirm every pass"));
  }
  assert.equal(run('jobMessage({kind:"import",message:"Retry the scan."})'), "Retry the scan.");
  const interrupted = run('jobMessage({kind:"scan",message:"Jam at pair 3. Try again. 4 pages were kept in Box."})');
  assert.ok(interrupted.includes("pair 3") && interrupted.includes("4 pages were kept in Box."));
  assert.doesNotMatch(interrupted, /try again/i);
  const stopMessage = run('jobMessage({kind:"scan",state:"failed",message:"Jam near card 2. 2 pages were kept."})');
  assert.ok(stopMessage.includes("Jam near card 2") && stopMessage.includes("2 pages were kept.") && stopMessage.includes("Do not reload"));
  assert.equal(run(`jobMessage({kind:"scan",state:"failed",message:${JSON.stringify(stopMessage)}})`), stopMessage);
  const heldPages = run('jobMessage({kind:"scan",message:"Stopped before adding cards. Scanned pages saved for retry."})');
  assert.ok(heldPages.includes("Saved scans") && heldPages.includes("Do not reload") && !heldPages.includes("for retry"));
  const safe = "Check the saved scans again. Retry the scan from files only.";
  assert.equal(run(`jobMessage({kind:"scan",message:${JSON.stringify(safe)}})`), safe);
  const oldHint = run('captureAdvice("Rescan both sides at 600 dpi with backing visible around all four edges.")');
  assert.ok(oldHint.includes("600 dpi") && oldHint.includes("backing") && !oldHint.includes("Rescan"));

  // Denied/quota-limited browser storage must fail before sending.
  const write = page.localStorage.setItem;
  page.localStorage.setItem = () => { throw new Error("quota exceeded"); };
  await expectNoPass(async () => { await open(); await confirmFeed(); });
  page.localStorage.setItem = write;
  assert.match($("toast").textContent, /storage/);
  const originalRevision = state.jobs.revision;
  await expectNoPass(async () => { await open(); state.jobs.revision = "stale"; await confirmFeed(); });
  state.jobs.revision = originalRevision;
  whilePosting = async () => {
    await reloadWithFeedReminder();
    await assert.rejects(run('requestJSON("/api/scan/ff680w/v1", {method:"POST",redirect:"error"})'), /Review the cards/);
  };
  await send(open, pilotPath);
  whilePosting = null;
  assert.equal(run("feedWatch.request_id"), pass().request_id);
  await reloadWithFeedReminder();
  await reloadWithFeedReminder(true);
  const accepted = {...state.jobs.scan};
  // A server restart can reuse the number, kind and start time.
  state.jobs.scan = {...accepted, state:"done", request_id:"different"};
  run("adopt(" + JSON.stringify(state.jobs) + ")");
  assert.ok(!$("feed-recovery").hidden && $("scan").disabled && $("cal-start").disabled);
  await expectNoPass(open);
  for (const bad of [{library_key:"wrong"}, {library:"/wrong"}, {feeder_receipts:false}]) {
    ping = bad;
    await $("feed-inspect").onclick();
    assert.ok($("feed-ack").hidden && kept["cards.pendingFeeder"]);
  }
  ping = {};
  const priorFetch = page.fetch;
  for (const scan of [false, {}, {...accepted, lane:"work"}, {...accepted, number:0}]) {
    page.fetch = async (url, opts) => url === "/api/jobs" ? reply({...state.jobs, scan}) : priorFetch(url, opts);
    await $("feed-inspect").onclick();
    assert.ok($("feed-ack").hidden && kept["cards.pendingFeeder"], "Mixed or malformed evidence must never unlock");
  }
  page.fetch = async (url, opts) => url === "/api/state" ? reply({...state, library:"/changed"}) : priorFetch(url, opts);
  await $("feed-inspect").onclick();
  assert.ok($("feed-ack").hidden && kept["cards.pendingFeeder"] && run("libraryChanged"));
  page.fetch = priorFetch;
  await run("refresh()");
  assert.ok(!$("feed-recovery").hidden && !run("scannersLoaded"));
  state.jobs.scan = accepted;
  await $("feed-inspect").onclick();
  assert.ok($("feed-ack").hidden && $("scan").disabled, "Never clear a reminder while the feeder is running");
  finish();
  assert.ok(!$("feed-recovery").hidden && $("feed-ack").hidden, "A delayed job must not clear a recovery hold");
  await $("feed-inspect").onclick();
  $("inbox-dialog").close();
  assert.match($("feed-result").textContent, /Found this pass/);
  run('adopt({...state.jobs,feeder_revision:"external-pass"})');
  $("feed-ack").onclick();
  assert.ok(!$("feed-recovery").hidden && $("feed-ack").hidden, "Another app feeding invalidates the acknowledgement");
  for (const feeder_revision of [undefined, "", "newer"]) {
    page.fetch = async (url, opts) => url === "/api/jobs" ? reply({...state.jobs, feeder_revision}) : priorFetch(url, opts);
    await $("feed-inspect").onclick();
    assert.ok($("feed-ack").hidden && kept["cards.pendingFeeder"], "Check the same idle feeder before releasing");
  }
  page.fetch = priorFetch;
  await $("feed-inspect").onclick();
  $("inbox-dialog").close();
  assert.match($("feed-result").textContent, /Found this pass/);
  run('adopt({...state.jobs,revision:"newer"})');
  $("feed-ack").onclick();
  assert.ok(!$("feed-recovery").hidden && $("feed-ack").hidden, "Changed evidence invalidates the acknowledgement");
  state.jobs.scan = null;
  await $("feed-inspect").onclick();
  $("inbox-dialog").close();
  assert.match($("feed-result").textContent, /No matching job/);
  acknowledgeFeed();
  await discover();
  $("pilot-device").value = net;
  selectDevice(net);

  // Neither a 401 followed by successful sign-in, nor a missing endpoint,
  // redirect, dropped body or lost connection may repeat or switch the POST.
  for (failure of [400,401,404,409,"redirect","offline","broken","missing","unrelated","legacy","missing-id","wrong-id",
    {ok:false}, {ok:1}, {error:"uncertain"}, {upload_id:"other"}, {automatic:true}]) {
    if (failure === 401) authReads = 1;
    const start = attempts.length;
    await send(open, pilotPath);
    await settled();
    assert.ok(!$("feed-recovery").hidden && $("scan").disabled);
    assert.match($("feed-result").textContent, /saved pages/);
    assert.doesNotMatch($("feed-result").textContent, /try again|scan again/i);
    await expectNoPass(open);
    if (failure === "offline") await reloadWithFeedReminder();
    await $("feed-ack").onclick();
    assert.ok(!$("feed-recovery").hidden, "Acknowledgement requires a fresh evidence check");
    await $("feed-inspect").onclick();
    assert.ok(!$("feed-recovery").hidden && run("pilotMode"), "Inspecting must never dismiss the warning");
    if (state.home?.inbox) {
      assert.ok($("inbox-dialog").open && run('reviewFlow.page === "history"'));
      $("inbox-dialog").close();
    }
    const count = reads.length;
    acknowledgeFeed();
    assert.equal(reads.length, count, "Acknowledging a reminder is local");
    assert.equal(attempts.length, start + 1);
  }
  assert.equal(authReads, 0);
  failure = "delayed-receipt";
  await send(open, pilotPath);
  assert.equal(run("lanes.scan.request_id"), "next-physical-pass");
  assert.ok(!$("feed-recovery").hidden && $("scan").disabled);
  finish();
  await $("feed-inspect").onclick();
  $("inbox-dialog").close();
  acknowledgeFeed();
  failure = "";
  await send(open, pilotPath);
  assert.throws(() => run('adopt({...state.jobs,ok:false,scan:{...lanes.scan,state:"done"}})'), /confirm/);
  assert.ok(kept["cards.pendingFeeder"] && !$("feed-recovery").hidden && $("scan").disabled);
  finish();
  await $("feed-inspect").onclick();
  $("inbox-dialog").close();
  acknowledgeFeed();
  $("feed-standard").onclick();
  legacy = true;
  setup();
  await expectNoPass(async () => { await open(); await confirmFeed(); });
  assert.ok(run("preparedRescan") && !run("pilotMode"));
  run("clearPreparedRescan()");
  legacy = false;
  await discover();
  selectDevice(net);
  legacy = true;
  await expectNoPass(async () => { await open(); await confirmFeed(); });
  legacy = false;
  await discover();
  selectDevice(net);
  const webCrypto = page.crypto;
  page.crypto = {getRandomValues:array => webCrypto.getRandomValues(array)};
  await send();
  finish();
  page.crypto = undefined;
  await expectNoPass(async () => { await open(); await confirmFeed(); });
  page.crypto = webCrypto;

  // Calibration and repeats use the same guard, preserving their own setup.
  await run('$("calibration").open = true; $("device").value = "epsonds:net:pretend"; loadCalibration("new-stack")');
  await expectNoPass(async () => { $("cal-start").onclick(); ping = {scanner:false}; await confirmFeed(); });
  assert.ok($("cal-start").disabled);
  ping = {};
  await discover("cal-refresh");
  assert.ok(!$("cal-device").value && $("cal-start").disabled);
  $("cal-device").value = net;
  $("cal-device").onchange();
  await expectNoPass(async () => { $("cal-start").onclick(); $("cal-face").value = "flipped"; await confirmFeed(); });
  await send($("cal-start").onclick, "/api/calibration/v1");
  assert.equal(pass().card_count, 10);
  assert.ok(pass().flipped && !("pilot_cards" in pass()));
  finish();
  await settled();
  await run('loadCalibration("new")');
  await send($("cal-start").onclick, "/api/calibration/v1");
  assert.equal(pass().card_count, 1);
  finish();
  await settled();
  failure = 401;
  authReads = 1;
  await send($("cal-start").onclick, "/api/calibration/v1");
  await settled();
  assert.ok($("cal-start").disabled && !$("feed-recovery").hidden);
  await $("feed-inspect").onclick();
  assert.ok(!$("feed-recovery").hidden && !authReads);
  acknowledgeFeed();
  failure = "";

  // A targeted second look always requires one complete pair, including
  // saved images. Bypassing a disabled button still cannot submit just a front.
  run('prepareRescan("folder", state.cards[0])');
  assert.ok($("single-choice").hidden && $("single").disabled && !$("single").checked);
  $("folder").value = "/fixture";
  $("single").checked = true;
  await $("import").onclick();
  assert.ok(!imports.length);
  assert.match($("add-error").textContent, /both sides/);
  run('clearPreparedRescan(); prepareRescan("photos", state.cards[0]); addFronts([{type:"image/jpeg", size:100, name:"front"}])');
  assert.ok($("upload").disabled);
  await $("upload").onclick();
  assert.ok(!imports.length);
  assert.match($("add-error").textContent, /both sides/);
  run("setPhotos([])");

  // A new selection needs an affirmative choice. Unchecking a holder, picking
  // another file or editing the path cannot silently confirm bare paper.
  run('chooseSource("photos"); addFronts([{type:"image/jpeg", size:100, name:"front"}])');
  await $("upload").onclick();
  assert.ok(!imports.length);
  assert.match($("add-error").textContent, /loose paper/i);
  change("protected-input", true);
  change("protected-input", false);
  await $("upload").onclick();
  assert.ok(!imports.length && !$("loose-input").checked);
  chooseLoosePaper();
  const checkPaper = run('guardImport("photos", $("batch").value.trim(), $("photo-second").checked, false)');
  run('addFronts([{type:"image/jpeg", size:100, name:"another"}])');
  assert.ok(!$("loose-input").checked);
  assert.throws(checkPaper, /loose paper|selection changed/i);
  await $("upload").onclick();
  assert.ok(!imports.length);
  run('setPhotos([]); chooseSource("folder")');
  $("folder").value = "/first";
  $("folder").fire("input");
  chooseLoosePaper();
  const checkFolder = run('guardImport("folder", $("batch").value.trim(), $("second").checked, false)');
  $("folder").value = "/another";
  $("folder").fire("input");
  assert.ok(!$("loose-input").checked);
  assert.throws(checkFolder, /loose paper|selection changed/i);
  await $("import").onclick();
  assert.ok(!imports.length);
  assert.match($("add-error").textContent, /loose paper/i);
  chooseLoosePaper();
  run('const previousPaperRoot = state.library; state.library = "/another-library"; gateIntake()');
  assert.ok(!$("loose-input").checked);
  run('state.library = previousPaperRoot; gateIntake()');
  await $("import").onclick();
  assert.ok(!imports.length && !$("loose-input").checked);

  // Independently retain each protection declaration through changes, lost
  // replies, failed jobs, protected second-look conflicts and source switches.
  run('chooseSource("photos"); addFronts([{type:"image/jpeg", size:100, name:"front"}])');
  change("protected-input", true);
  run('showTab("home"); showTab("scan"); chooseSource("folder")');
  assert.ok(!$("protected-input").checked);
  $("folder").value = "/fixture";
  change("protected-input", true);
  change("second", true);
  await $("import").onclick();
  assert.ok($("protected-input").checked && !$("protection-conflict").hidden && !imports.length);
  change("second", false);
  failure = "lost import";
  for (const flag of [false, undefined, "true"]) {
    ping = {protected_routes_v1:flag};
    await $("import").onclick();
    assert.ok($("protected-input").checked && !imports.length);
  }
  ping = {};
  await $("import").onclick();
  assert.equal(imports.at(-1).url, "/api/import/v1");
  assert.ok($("protected-input").checked && imports.at(-1).body.protected);
  run('chooseSource("feeder")');
  await expectNoPass(open);
  run('chooseSource("photos")');
  change("photo-second", true);
  await $("upload").onclick();
  assert.ok($("protected-input").checked && imports.length === 1);
  change("photo-second", false);
  await $("upload").onclick();
  const lost = imports.at(-1);
  assert.equal(lost.url, "/api/upload/v1");
  assert.ok(lost.body.protected && !lost.body.second_look);
  run('chooseSource("folder")');
  assert.ok($("protected-input").checked);
  failure = "";
  await $("import").onclick();
  state.jobs.scan.state = "failed";
  run("adopt(" + JSON.stringify(state.jobs) + ")");
  assert.ok($("protected-input").checked);
  await $("import").onclick();
  finish();
  run('chooseSource("photos")');
  await $("upload").onclick();
  assert.equal(imports.at(-1).body.upload_id, lost.body.upload_id);
  assert.ok(!$("protected-input").checked);
  run('chooseSource("folder")');
  assert.ok($("protected-input").checked);
  const before = imports.length;
  legacy = true;
  await $("import").onclick();
  assert.ok($("protected-input").checked && imports.length === before);
  assert.ok(imports.every(({body}) => body.protected && !body.second_look && body.check_before_add &&
    !("request_id" in body) && !("loose_confirmed" in body) && !("pilot_cards" in body)));
  $("clear-folder").onclick();
  assert.ok(!$("protected-input").checked && !$("folder").value);
  assert.ok(reads.includes("/api/jobs") && reads.includes("/api/ping"));
  const protectedCount = imports.length;
  // A stale server may permanently discard files on the old path or import different pages.
  run('state.failed_scans = [{name:"saved", batch:"oldbox", pages:2}]; renderFailedScans()');
  const row = index => $("failedlist").children[index];
  assert.doesNotMatch(words(row(0)), /Retry import|Set aside|Discard/);
  assert.match(words(row(0)), /Update CardAtlas/);
  run('state.failed_scans[0].revision = "1".repeat(64); state.failed_scans[0].rescan_target = "oldbox-0002"; renderFailedScans()');
  assert.match(words(row(0)), /Second look for oldbox-0002/);
  assert.match(run('receiptLine({added:0,matches:1,card_ids:[],identified:0,priced:0})'), /0 cards added.*1 to match/);
  const retry = index => row(index).children[1].onclick();
  const savedChoice = (index, protectedImages) =>
    row(index).children[0].children[2].children[protectedImages ? 1 : 0].children[0];
  const chooseSaved = (index, protectedImages) => {
    const input = savedChoice(index, protectedImages);
    savedChoice(index, !protectedImages).checked = false;
    input.checked = true;
    input.onchange({currentTarget:input});
  };
  await expectNoPass(() => retry(0));
  assert.equal(imports.length, protectedCount, "A missing declaration cannot enable grading on saved images");
  assert.ok(!savedChoice(0, false).checked && !savedChoice(0, true).checked);
  chooseSaved(0, false);
  await expectNoPass(() => retry(0));
  assert.equal(imports.length, protectedCount);
  legacy = false;
  const setAside = async () => {
    const btn = row(0).children[2];
    await btn.onclick({currentTarget:btn});
    assert.equal(btn.dataset.confirm, "1");
    let repeats = 0;
    for (const key of ["Enter", " "]) btn.onkeydown({key, repeat:true, preventDefault:() => {repeats++;}});
    assert.equal(repeats, 2);
    await btn.onclick({currentTarget:btn});
    assert.equal(btn.textContent, "Set aside");
    assert.notEqual(btn.dataset.confirm, "1");
  };
  for (const flag of [false, undefined, "true"]) {
    ping = {saved_scan_routes_v1:flag};
    await expectNoPass(() => retry(0));
    await expectNoPass(setAside);
    assert.equal(imports.length, protectedCount);
  }
  ping = {};
  await expectNoPass(() => retry(0));
  assert.deepEqual(imports.at(-1), {url:"/api/failed_scans/retry/v1",
    body:{name:"saved", batch:"oldbox", revision:"1".repeat(64), check_before_add:true}});
  const retryJob = state.jobs.scan;
  retryJob.load_id = "b".repeat(32);
  retryJob.quality_review = {token:"saved-look", total:1, second_look:true, rescan_target:"oldbox-0002", items:[]};
  run("adopt(" + JSON.stringify(state.jobs) + ")");
  assert.match(words($("load-body")), /Second look for oldbox-0002.*Saved scans.*Do not reload/);
  assert.match(words($("load-actions")), /Save rescan/);
  delete retryJob.quality_review;
  retryJob.message = "Stopped before adding cards. Original files kept in Saved scans. Do not reload.";
  finish("stopped");
  const stoppedRetry = $("activity").children[0];
  assert.match(stoppedRetry.className, /warned/);
  assert.match(words(stoppedRetry), /Saved scans.*Stopped before adding cards/);
  assert.ok(!words(stoppedRetry).includes("Review import"));
  run('state.failed_scans.push({name:"different", batch:"other", pages:2, revision:"2".repeat(64)},' +
    ' {name:"already", batch:"other", pages:4, protected:true, revision:"3".repeat(64)}); renderFailedScans()');
  assert.ok(!savedChoice(0, false).checked, "An accepted retry consumes the loose choice");
  chooseSaved(0, true);
  run("renderFailedScans()");
  assert.ok(savedChoice(0, true).checked && !savedChoice(1, true).checked);
  const beforeProtectedRetry = imports.length;
  for (const unsupported of [{protected_cards:false}, {protected_retries:false}, {protected_retries:undefined},
    {protected_retries:"true"}, {app:"different"}, {library_key:"different"}]) {
    ping = unsupported;
    await expectNoPass(() => retry(0));
    assert.ok(savedChoice(0, true).checked && imports.length === beforeProtectedRetry);
  }
  // This file-only operation is also safe without a scanner or a private driver.
  ping = {scanner:false, ff680w_pilot:false};
  delayPing = new Promise(done => { releasePing = done; });
  const pendingRetry = retry(0);
  chooseSaved(0, false);
  releasePing();
  await pendingRetry;
  delayPing = null;
  assert.equal(imports.length, beforeProtectedRetry);
  chooseSaved(0, true);
  failure = "lost import";
  await expectNoPass(() => Promise.all([retry(0), retry(0)]));
  assert.equal(imports.length, beforeProtectedRetry + 1);
  assert.deepEqual(imports.at(-1), {url:"/api/failed_scans/retry/v1",
    body:{name:"saved", batch:"oldbox", revision:"1".repeat(64), check_before_add:true, protected:true}});
  failure = "";
  run("renderFailedScans()");
  assert.ok(savedChoice(0, true).checked);
  await expectNoPass(() => retry(1));
  assert.equal(imports.length, beforeProtectedRetry + 1);
  chooseSaved(1, false);
  await expectNoPass(() => retry(1));
  assert.ok(!("protected" in imports.at(-1).body), "Do not override an archived declaration or copy one from another row");
  finish();
  await expectNoPass(() => retry(2));
  assert.ok(imports.at(-1).body.protected);
  finish();
  await expectNoPass(() => retry(0));
  assert.ok(imports.at(-1).body.protected);
  finish();
  // Unassigned data is a diagnostic fragment, never a page or a card. A
  // partial numbered page contributes to the page total exactly once.
  const history = () => words(run('(() => { const body = h("div"); savedLoads(body); return body; })()'));
  assert.match(history(), /3 saved loads · 8 pages\. Retry saved pages/);
  const staleRetry = row(0).children[1].onclick;
  const staleDiscard = row(0).children[2];
  staleDiscard.onclick({currentTarget:staleDiscard});
  assert.equal(staleDiscard.dataset.confirm, "1");
  const beforeFragments = imports.length;
  run(`state.failed_scans = [{name:"fragment", pages:0, unassigned:1}]; renderFailedScans()`);
  assert.ok(!$("failedscans").hidden && $("failed-import-help").hidden);
  assert.match(words(row(0)), /0 pages · 1 unassigned fragment/);
  assert.match(history(), /1 saved load · 0 pages · 1 unassigned fragment\. Transfer interrupted/);
  assert.doesNotMatch(words(row(0)) + history(), /Retry import|Retry saved pages|Discard|Set aside/);
  run(`state.failed_scans.push({name:"saved", batch:"oldbox", pages:2, incomplete:1, unassigned:2},
    {name:"complete", pages:2, revision:"4".repeat(64), incomplete:0, unassigned:0}); renderFailedScans()`);
  assert.match(words(row(1)), /2 pages \(1 incomplete\) · 2 unassigned fragments/);
  assert.match(words(row(1)), /Keep the files together/);
  assert.doesNotMatch(words(row(1)), /Retry import|Discard|Set aside/);
  assert.match(words(row(2)), /Retry import/);
  assert.ok(!$("failed-import-help").hidden);
  assert.match(history(), /3 saved loads · 4 pages \(1 incomplete\) · 3 unassigned fragments/);
  assert.match(history(), /Don’t feed these cards again/);
  await expectNoPass(staleRetry);
  await expectNoPass(() => staleDiscard.onclick({currentTarget:staleDiscard}));
  assert.equal(staleDiscard.dataset.confirm, "1");
  assert.equal(imports.length, beforeFragments, "A stale retry cannot import an incomplete load");
  run(`state.failed_scans = [{name:"saved", batch:"oldbox", pages:2, missing:1},
    {name:"stopped", pages:3, revision:"5".repeat(64)}]; renderFailedScans()`);
  assert.match(words(row(0)), /2 pages · 1 missing page/);
  assert.doesNotMatch(words(row(0)), /Retry import/);
  assert.match(words(row(1)), /Retry import/);
  assert.match(history(), /2 saved loads · 5 pages · 1 missing page\. Transfer interrupted/);
  await expectNoPass(staleRetry);
  assert.equal(imports.length, beforeFragments, "Missing ordinals never count as received pages");
  run(`state.failed_scans = [{name:"same", pages:2, revision:"a".repeat(64)},
    {name:"uncertain", pages:2, review_required:true}]; renderFailedScans()`);
  assert.match(words(row(0)), /Set aside/);
  assert.match(words(row(1)), /Check the pages and receipt/);
  assert.doesNotMatch(words(row(1)), /Retry import|Discard|Set aside/);
  const beforeReplaced = row(0).children[1].onclick;
  chooseSaved(0, false);
  const stalePaper = savedChoice(0, false);
  const aside = row(0).children[2];
  aside.onclick({currentTarget:aside});
  assert.match(aside.textContent, /Confirm move to originals/);
  run('state.failed_scans[0].revision = "b".repeat(64); renderFailedScans()');
  await expectNoPass(beforeReplaced);
  await expectNoPass(() => aside.onclick({currentTarget:aside}));
  assert.equal(aside.dataset.confirm, "1");
  assert.equal(imports.length, beforeFragments);
  stalePaper.onchange({currentTarget:stalePaper});
  await expectNoPass(() => retry(0));
  assert.equal(imports.length, beforeFragments, "Replaced pages need a fresh declaration");
  assert.ok(!savedChoice(0, false).checked);
  chooseSaved(0, false);
  await expectNoPass(() => retry(0));
  assert.equal(imports.at(-1).body.revision, "b".repeat(64));
  finish();
  delayPing = new Promise(done => { releasePing = done; });
  const pendingMove = setAside();
  await Promise.resolve();
  run('state.failed_scans[0].revision = "c".repeat(64); renderFailedScans()');
  releasePing();
  await pendingMove;
  delayPing = null;
  assert.equal(imports.length, beforeFragments + 1, "A changed load cannot be moved after the confirmation");
  await expectNoPass(setAside);
  assert.deepEqual(imports.at(-1), {url:"/api/failed_scans/delete/v1", body:{name:"same", revision:"c".repeat(64)}});
  const withoutConsent = imports.length;
  for (const malformed of ["false", null, 0, 1, "true"]) {
    run('state.failed_scans = [{name:"marked", pages:2, revision:"a".repeat(64), protected:' + JSON.stringify(malformed) + '}]; renderFailedScans()');
    chooseSaved(0, false);
    await expectNoPass(() => retry(0));
    assert.equal(imports.length, withoutConsent);
  }
  run('state.failed_scans = [{name:"conflict", pages:2, revision:"5".repeat(64)},' +
    '{name:"conflict", pages:2, revision:"6".repeat(64), protected:true}]; renderFailedScans()');
  chooseSaved(0, false);
  await expectNoPass(() => retry(0));
  await expectNoPass(() => retry(1));
  assert.equal(imports.length, withoutConsent, "A repeated saved-load name is ambiguous");
  run('state.failed_scans.pop(); renderFailedScans()');
  chooseSaved(0, false);
  const previousLibrary = run('state.library');
  run('state.library = "/other"; renderFailedScans()');
  await expectNoPass(() => retry(0));
  run('state.library = ' + JSON.stringify(previousLibrary) + '; renderFailedScans()');
  await expectNoPass(() => retry(0));
  assert.equal(imports.length, withoutConsent, "Changing libraries invalidates a loose declaration");
  run(`state.set_aside_scans = [{name:"kept", pages:2, id:"9".repeat(32), revision:"c".repeat(64)},
    {name:"bad", review_required:true}]; renderFailedScans()`);
  assert.ok(!$("retainedscans").hidden);
  const retainedRow = index => $("retainedlist").children[index];
  assert.match(words(retainedRow(0)), /Restore/);
  assert.doesNotMatch(words(retainedRow(1)), /Restore|Retry import/);
  const beforeRestores = imports.length;
  const oldRestore = retainedRow(0).children[1];
  run('state.set_aside_scans[0] = {...state.set_aside_scans[0],revision:"d".repeat(64)}; renderFailedScans()');
  await expectNoPass(() => oldRestore.onclick({currentTarget:oldRestore}));
  assert.equal(imports.length, beforeRestores);
  const restore = retainedRow(0).children[1];
  await expectNoPass(() => restore.onclick({currentTarget:restore}));
  assert.deepEqual(imports.slice(beforeRestores), [{url:"/api/failed_scans/restore",
    body:{id:"9".repeat(32),revision:"d".repeat(64)}}]);
  run('state.set_aside_scans = []; renderFailedScans()');
  assert.ok($("retainedscans").hidden);
  const stopped = {name:"stopped", pages:4, incomplete:1, missing:2, unassigned:1, review_load_id:"a".repeat(32)};
  const setStopped = scan => run("state.failed_scans = [" + JSON.stringify(scan) + "]; renderFailedScans()");
  for (const scan of [{...stopped, revision:"b".repeat(64)}, {...stopped, review_load_id:"x".repeat(32)},
    {...stopped, review_load_id:null}, {name:"complete", pages:2, review_load_id:stopped.review_load_id}]) {
    setStopped(scan);
    assert.doesNotMatch(words(row(0)), /Check positions/);
  }
  setStopped(stopped);
  const inspect = () => row(0).children[1].onclick();
  const pairFiles = number => [".jpg",".tif"].map(ext => "page_000" + number + ext);
  const missingPage = page => ({page, status:"missing", reason:"Page not received.", files:[]});
  const valid = {name:"stopped", load_id:stopped.review_load_id, expected_positions:3, review_only:true,
    unassigned:1, verified_positions:[1], verified_prefix:1, positions:[
      {position:1, pages:[{page:1, status:"verified", channel:"front", files:pairFiles(1)},
        {page:2, status:"verified", channel:"back", files:pairFiles(2)}]},
      {position:2, pages:[{page:3, status:"blocked", reason:"Check both pages.", files:pairFiles(3)},
        {page:4, status:"partial", reason:"Unfinished page.", files:["page_0004.part"]}]},
      {position:3, pages:[missingPage(5), missingPage(6)]}]};
  inspectionReply = valid;
  const precheck = imports.length;
  assert.match(words(row(0)), /Check positions/);
  await expectNoPass(inspect);
  assert.deepEqual(inspectionRequests, [{name:"stopped", load_id:stopped.review_load_id}]);
  assert.match(words(row(0)), /1 of 3 file pairs verified.*Position 1.*Pages 1 and 2 verified.*Page 4 · Incomplete.*Page 6 · Missing/);
  assert.match(words(row(0)), /Don’t feed them again.*Check both pages\./);
  assert.doesNotMatch(words(row(0)), /Unfinished page\.|Page not received\./);
  assert.doesNotMatch(words(row(0)), /Retry import|Discard|Set aside/);
  for (const fault of [{name:"other"}, {load_id:"b".repeat(32)}, {review_only:false}, {verified_prefix:2},
    {verified_positions:[1,2]}, {unassigned:0}, {issue:"Receipt mismatch"}, {expected_positions:10},
    {recovery_issue:" "}, {recovery_issue:false},
    {positions:[valid.positions[0],valid.positions[0],valid.positions[2]]}]) {
    inspectionReply = {...valid, ...fault};
    await expectNoPass(inspect);
    assert.doesNotMatch(words(row(0)), /file pairs verified/);
    assert.match(words(row(0)), /file counts or receipt changed/);
  }
  for (const fault of [{page:2}, {channel:"back"}, {files:["page_0001.jpg"]}, {status:"partial"},
    {status:"missing", files:[], reason:"Missing."}]) {
    inspectionReply = JSON.parse(JSON.stringify(valid));
    Object.assign(inspectionReply.positions[0].pages[0], fault);
    await expectNoPass(inspect);
    assert.doesNotMatch(words(row(0)), /file pairs verified/);
  }
  inspectionReply = valid;
  let release;
  inspectionDelay = new Promise(resolve => {release = resolve;});
  const pending = inspect();
  assert.match(words(row(0)), /Checking files/);
  const sent = inspectionRequests.length;
  await inspect();
  assert.equal(inspectionRequests.length, sent);
  setStopped({...stopped, review_load_id:"f".repeat(32)});
  release();
  await pending;
  assert.doesNotMatch(words(row(0)), /file pairs verified/);
  assert.equal(imports.length, precheck);
  await expectNoPass(() => verifyPilotComparison({stopped, valid, setStopped, row, inspect, lane, reply, finish, run}));
  run("state.failed_scans = []; renderFailedScans()");
  run('chooseSource("photos"); addFronts([{type:"image/jpeg", size:100, name:"protected"}])');
  change("protected-input", true);
  const captureFetch = page.fetch;
  let uploads = 0;
  for (const fault of ["redirect", "auth", "changed"]) {
    const prior = uploads;
    page.fetch = async (url, options) => {
      if (url === "/api/capture/check" && fault === "changed") run("holdLibrary()");
      if (url !== "/api/upload/v1") return captureFetch(url, options);
      uploads++;
      const data = {already_added:true, upload_id:JSON.parse(options.body).upload_id};
      if (fault === "auth") return reply({error:"Sign in"}, 401);
      return {...reply(data), redirected:fault === "redirect"};
    };
    await expectNoPass($("upload").onclick);
    await settled();
    assert.equal(uploads - prior, fault === "changed" ? 0 : 1);
    assert.ok(run('photos.length === 1 && protectedDraft() === "photos"'));
  }
  run("setPhotos([])");
  await run("refresh()");
  assert.equal(discoveryReads, refreshes);
  page.fetch = fixtureFetch;
  return {confirmed:attempts.length, pilot:attempts.filter(path => path === pilotPath).length,
    calibration:attempts.filter(path => path === "/api/calibration/v1").length, protected:protectedCount};
}

// Use actual buttons and checkboxes for every position. The fake browser
// decodes only the two local fixture previews and never opens a device.
async function verifyPilotComparison({stopped, valid, setStopped, row, inspect, lane, reply, finish, run}) {
  const fetch = page.fetch, create = page.document.createElement, requests = [], posts = [];
  const source = run("state.home.source.key");
  const previews = ["data:image/jpeg;base64,/9j/AA==","data:image/jpeg;base64,/9j/AQ=="];
  const pair = {position:1, status:"pair", pages:previews.map((preview,i) => ({page:i+1, preview}))};
  const partial = {position:2, status:"partial", pages:[]}, missing = {position:3, status:"missing", pages:[]};
  const scan = {...stopped, unassigned:0}, report = {...valid, unassigned:0};
  const comparison = {name:scan.name, load_id:scan.review_load_id, expected_positions:3, review_only:true,
    published:false, source_revision:"9".repeat(64), positions:[pair, partial, missing]};
  let inspection, result, modal, pause, release, outcome, decodeFailure;
  page.document.createElement = tag => {
    const node = create(tag);
    if (tag === "dialog") {
      node.showModal = () => { node.open = true; modal = node; };
      node.close = () => { node.open = false; node.onclose(); };
    }
    if (tag === "img") node.decode = async () => {
      if (!previews.includes(node.src) || (decodeFailure && node.src === previews[1])) throw new Error("Unreadable");
      node.naturalWidth = 300;
      node.naturalHeight = 420;
    };
    return node;
  };
  page.fetch = async (url, options) => {
    if (!options?.method || !url.startsWith("/api/failed_scans/")) return fetch(url, options);
    const body = JSON.parse(options.body);
    requests.push({url, options, body, expectedId:inspection?.load_id});
    if (url.endsWith("/inspect")) return reply(inspection);
    if (url.endsWith("/compare")) {
      if (pause) await pause;
      return reply(result);
    }
    posts.push(body);
    if (pause) await pause;
    if (outcome === "lost") throw new TypeError("Connection lost");
    if (outcome === "auth") return reply({error:"Sign in"}, 401);
    if (outcome === "redirect") return {...reply(lane(1001,"import")), redirected:true};
    if (outcome) return reply(outcome === "missing-load" ? lane(1051,"import") : {load_id:body.load_id,...outcome});
    return reply(state.jobs.scan = {...lane(1000 + posts.length, "import"),load_id:body.load_id});
  };
  const nodes = root => typeof root === "object" ? [root, ...root.children.flatMap(nodes)] : [];
  const button = (label, root = modal) => nodes(root).find(n => n.tagName === "BUTTON" && words(n) === label);
  const control = name => nodes(modal).find(n => n.ariaLabel === name);
  const inputs = () => nodes(modal).filter(n => n.tagName === "INPUT");
  const check = index => { const box = inputs()[index]; box.checked = true; box.onchange(); };
  const open = () => button("Compare cards", row(0)).onclick();
  const setup = async (item = scan, checked = report, compared = comparison) => {
    inspection = checked;
    result = compared;
    setStopped(item);
    await inspect();
  };
  const begin = async id => {
    const load_id = id.repeat(32);
    await setup({...scan, review_load_id:load_id}, {...report, load_id}, {...comparison, load_id});
    await open();
    assert.ok(modal.open);
  };
  const complete = () => {
    control("Use page 1 as front").onclick();
    check(0); check(1);
    button("Next position").onclick();
    check(0); button("Next position").onclick();
    check(0); button("Review choices").onclick();
    return button("Add 1 card").onclick;
  };
  // The initial report must be a proper prefix, never a failed or skipped
  // page. Even a reviewable receipt can refer to protected cards.
  const blocked = page => ({page, status:"blocked", reason:"No receipt", files:[".jpg",".tif"].map(ext => "page_000" + page + ext)});
  const absent = page => ({page, status:"missing", reason:"No file", files:[]});
  const entry = (position, ...pages) => ({position, pages});
  const [first, second, last] = report.positions;
  const gap = entry(2, absent(3), absent(4));
  const after = entry(3, blocked(5), blocked(6));
  const verified = position => entry(position, ...[2*position-1,2*position].map(page =>
    ({page, status:"verified", files:blocked(page).files, channel:page%2 ? "front" : "back"})));
  assert.doesNotMatch(words(row(0)), /Compare cards/);
  const overlap = "These pages overlap an earlier import or recovery.";
  const priorRequests = requests.length;
  await setup(scan, {...report, recovery_issue:overlap});
  assert.match(words(row(0)), /1 of 3 file pairs verified.*overlap an earlier import.*Don’t feed them again.*Position 1/);
  assert.doesNotMatch(words(row(0)), /Compare cards|compare both sides by hand|Retry import|Discard|Set aside/);
  assert.deepEqual(requests.slice(priorRequests).map(r => r.url), ["/api/failed_scans/inspect"]);
  for (const [item, evidence] of [[stopped, valid], [{...scan, protected:true}, report], [{...scan, protected:"false"}, report],
    [scan, {...report, version:2}], [scan, {...report, issue:"Readback failed"}], [scan, {...report, protected:true}],
    [scan, {...report, positions:[first, entry(2, {...blocked(3), status:"failed"}, second.pages[1]), last]}],
    [{...scan, incomplete:0}, {...report, positions:[first,entry(2,blocked(3),blocked(4)),last]}],
    [{...scan, incomplete:0}, {...report, positions:[first,gap,after]}],
    [{...scan, incomplete:0}, {...report, positions:[first,gap,verified(3)], verified_positions:[1,3]}],
    [{...scan, pages:6, missing:0, incomplete:0, review_required:true}, {...report, positions:[first,verified(2),verified(3)],
      verified_prefix:3, verified_positions:[1,2,3]}]]) {
    await setup(item, evidence);
    assert.doesNotMatch(words(row(0)), /Compare cards|Retry import|Discard|Set aside/);
  }
  run('state.home.source.key = ""; renderFailedScans()');
  assert.doesNotMatch(words(row(0)), /Check positions|Compare cards/);
  run("state.home.source.key = " + JSON.stringify(source));
  const wrongPage = changes => [{...pair, pages:[{...pair.pages[0],...changes},pair.pages[1]]}, partial, missing];
  const published = {...comparison, positions:undefined, source_revision:undefined, published:true, card_ids:["box-7"], complete_positions:1};
  for (const bad of [{name:"changed"}, {library_key:"elsewhere"}, {load_id:"1".repeat(32)}, {version:2},
    {review_only:false}, {protected:true}, {published:0}, {recovery_issue:overlap}, {source_revision:"a".repeat(63)}, {source_revision:["1".repeat(64)]},
    {expected_positions:4}, {positions:[]}, {positions:[pair,partial,partial]}, {positions:[pair,missing,partial]},
    {positions:[pair,{...partial, pages:pair.pages},missing]}, {positions:[pair,{...partial,status:"missing"},missing]},
    {positions:wrongPage({page:2})}, {positions:wrongPage({preview:"https://example.invalid/preview.jpg"})},
    {positions:wrongPage({preview:"data:image/png;base64,AAAA"})}, {...published,complete_positions:2},
    {...published,card_ids:[""]}, {...published,card_ids:["one","two"]}]) {
    await setup(scan, report, {...comparison, ...bad});
    await open();
    assert.match(words(row(0)), /Couldn’t verify/);
    assert.ok(!modal?.open);
  }
  await setup();
  decodeFailure = true;
  await open();
  decodeFailure = false;
  assert.match(words(row(0)), /Couldn’t verify/);
  // Late results and stale controls cannot reopen a flow after navigation.
  await setup();
  const oldCompare = button("Compare cards", row(0)).onclick;
  pause = new Promise(resolve => { release = resolve; });
  const pending = oldCompare();
  const sent = requests.length;
  await oldCompare();
  await inspect();
  run('showTab("home"); showTab("scan")');
  release();
  await pending;
  pause = null;
  await oldCompare();
  assert.equal(requests.length, sent);
  assert.ok(!modal?.open && !posts.length);
  const revision = run('state.jobs.revision');
  for (const [block, reset] of [['pollErrors=3', 'pollErrors=0'], ['submitting=true','submitting=false'],
    ['state.jobs.revision="later"', "state.jobs.revision=" + JSON.stringify(revision)],
    ['document.hidden=true','document.hidden=false'],
    ['feedPosting=true','feedPosting=false'], ['state.home.source.key="other"', "state.home.source.key=" + JSON.stringify(source)],
    ['state.failed_scans[0].review_load_id="1".repeat(32)', ''], ['showTab("cards")','showTab("scan")'],
    ['lanes.scan.state="running"', 'lanes.scan.state="done"']]) {
    await begin("a");
    const add = complete();
    run(block + "; gate()");
    assert.ok(!modal.open);
    run(reset + "; gate()");
    await add();
    assert.equal(posts.length, 0);
  }
  await begin("a");
  const stoppedAdd = complete();
  button("Stop").onclick();
  await stoppedAdd();
  assert.equal(posts.length, 0);
  await begin("a");
  assert.deepEqual(modal.querySelectorAll("img").map(img => img.src), previews);
  const choose = number => control("Use page " + number + " as front").onclick();
  const rotate = number => control("Rotate page " + number + " clockwise 90 degrees").onclick();
  const next = button("Next position");
  assert.ok(next.disabled && inputs()[1].disabled && !inputs().some(n => n.checked));
  assert.equal(nodes(modal).filter(n => n["aria-pressed"] === "true").length, 0);
  check(0);
  next.onclick();
  assert.match(words(modal), /Position 1 of 3/);
  choose(1); check(1);
  assert.ok(!next.disabled);
  choose(2);
  assert.ok(next.disabled && !inputs()[1].checked);
  check(1); rotate(2);
  assert.ok(next.disabled && !inputs()[1].checked);
  for (let i=0; i<3; i++) rotate(1);
  assert.deepEqual(modal.querySelectorAll("img").map(img => img.style.rotate), ["270deg","90deg"]);
  control("Enlarge page 2").onclick();
  assert.equal(getElementById("lightboximg").src, previews[1]);
  assert.equal(getElementById("lightboximg").style.rotate, "90deg");
  getElementById("lightbox").close();
  check(1);
  run("renderFailedScans(); gate()");
  next.onclick(); next.onclick();
  assert.match(words(modal), /Position 2 of 3.*Incomplete pair/);
  assert.ok(button("Next position").disabled && inputs().length === 1 && !inputs()[0].checked);
  check(0); button("Next position").onclick();
  assert.match(words(modal), /Position 3 of 3.*No images saved/);
  assert.ok(button("Review choices").disabled && !inputs()[0].checked);
  check(0); button("Review choices").onclick();
  assert.match(words(modal), /1 card to add.*2 cards will stay outside the catalogue/);
  const oldAdd = button("Add 1 card").onclick;
  button("Previous").onclick();
  await oldAdd();
  assert.equal(posts.length, 0);
  button("Review choices").onclick();
  const add = button("Add 1 card").onclick;
  pause = new Promise(resolve => { release = resolve; });
  const waiting = add();
  await add();
  assert.ok(!modal.open && run("submitting"));
  release();
  await waiting;
  pause = null;
  assert.ok(run('busy("scan") && lanes.scan.kind === "import" && !submitting'));
  assert.equal(run('lanes.scan.load_id'), report.load_id);
  const record = {loose_card:true,no_prior_association:true,reconciled:true}, load_id = report.load_id;
  assert.deepEqual(posts, [{name:scan.name,load_id,add_pairs:true,decision:{version:1,load_id,source_revision:comparison.source_revision,
    expected_positions:3,reconciled:true,positions:[
      {position:1,status:"pair",...record,identity_matches:true,front_page:2,front_rotation:90,back_rotation:270},
      {position:2,status:"partial",...record},{position:3,status:"missing",...record}]}}]);
  finish();
  await setup(scan,report,published);
  await button("Check addition", row(0)).onclick();
  assert.match(words(row(0)), /1 card already added.*box-7.*2 cards will stay outside/);
  assert.doesNotMatch(words(row(0)), /Compare cards|Check positions|Check addition|Retry|Discard/);
  // Two complete pairs must keep separate page ordinals, turns and choices.
  const other = "b".repeat(32);
  const pair2 = {position:2,status:"pair",pages:previews.map((preview,i) => ({page:i+3,preview}))};
  await setup({...scan,review_load_id:other,incomplete:0}, {...report,load_id:other,positions:[first,verified(2),last],
    verified_prefix:2,verified_positions:[1,2]}, {...comparison,load_id:other,positions:[pair,pair2,missing]});
  await open();
  choose(1); check(0); check(1); button("Next position").onclick();
  assert.ok(button("Next position").disabled && !inputs().some(n => n.checked));
  rotate(3); rotate(3); choose(4); check(0); check(1); button("Next position").onclick();
  check(0); button("Review choices").onclick();
  assert.match(words(modal), /2 cards to add.*1 card will stay outside/);
  await button("Add 2 cards").onclick();
  assert.deepEqual(posts.at(-1).decision.positions, [
    {position:1,status:"pair",...record,identity_matches:true,front_page:1,front_rotation:0,back_rotation:0},
    {position:2,status:"pair",...record,identity_matches:true,front_page:4,front_rotation:0,back_rotation:180},
    {position:3,status:"missing",...record}]);
  finish();
  // Wrong, missing, redirected and lost job receipts remain read-only, even
  // when another inspection returns the same unchanged source revision.
  const unrelated = lane(1051,"import");
  for (const [index, receipt] of ["lost","auth","redirect",lane(1050),{...unrelated,number:0},{...unrelated,log:[{}]},
    "missing-load",{...unrelated,load_id:"wrong"},{...unrelated,library_key:"another"},{...unrelated,number:1}].entries()) {
    outcome = receipt;
    await begin(String(index));
    const submit = complete(), before = posts.length;
    await submit();
    await submit();
    assert.ok(!run('busy("scan") || submitting'));
    assert.match(words(row(0)), /Check jobs and Saved scans.*Don’t submit/);
    await inspect();
    await button("Check addition", row(0)).onclick();
    assert.ok(!modal.open && posts.length === before + 1);
    assert.doesNotMatch(words(row(0)), /Compare cards|Add 1 card/);
  }
  await begin("f");
  outcome = lane(1070,"import");
  pause = new Promise(resolve => { release = resolve; });
  const late = complete()();
  state.jobs.scan = lane(1071);
  run("adopt(" + JSON.stringify(state.jobs) + ")");
  release();
  await late;
  assert.ok(run('busy("scan") && lanes.scan.number === 1071 && !submitting'));
  finish();
  for (const {url, options, body, expectedId} of requests) {
    assert.match(url, /^\/api\/failed_scans\/(inspect|compare|recover)$/);
    assert.equal(options.method, "POST");
    assert.equal(options.redirect, "error");
    assert.equal(options.headers["X-Card-Library"], source);
    if (!url.endsWith("/recover")) assert.deepEqual(body,{name:scan.name,load_id:expectedId});
  }
  page.document.createElement = create;
  page.fetch = fetch;
}

// Keep the saved, aligned result independent of the raw scanner direction,
// the open crop and the extra rows in a single original JPEG.
async function verifyCalibrationCorners() {
  const run = expression => vm.runInContext(expression, page);
  const create = page.document.createElement, image = page.Image;
  const previous = run("({calibrationData, calShown, calPosition})");
  const draws = [];
  page.document.createElement = tag => tag === "canvas" ? element("", {
    getContext: () => ({drawImage: (source, ...box) => draws.push(box)})
  }) : create(tag);
  page.Image = class { naturalWidth = 1000; naturalHeight = 800; async decode() {} };
  const origins = {tl:[0,0], tr:[858,0], bl:[0,658], br:[858,658]};
  const frame = {width:1000, height:800, size:142, origins};
  const inspect = async overrides => {
    page.cornerFixture = {number:1, feed:"short", corners:2, reasons:{tl:"leading_edge", tr:"leading_edge"},
      corner_views:frame, ...overrides};
    const panel = run('calibrationCorners("/sample/", cornerFixture)');
    panel.open = panel.isConnected = true;
    await panel.ontoggle();
    return panel.children[1];
  };
  try {
    const first = await inspect({});
    assert.deepEqual(first.children.map(button => button.ariaLabel), [
      "Page 1 · Leading left · Feed edge excluded", "Page 1 · Leading right · Feed edge excluded",
      "Page 1 · Trailing left · Measured", "Page 1 · Trailing right · Measured"
    ]);
    const turned = await inspect({feed:"long", reasons:{tr:"leading_edge", br:"leading_edge"}});
    assert.deepEqual(turned.children.map(button => button.ariaLabel), first.children.map(button => button.ariaLabel));
    const boxes = Object.values(origins).map(([x,y]) => [x,y,142,142,0,0,142,142]);
    assert.deepEqual(draws, [...boxes,...boxes]);
    for (const change of [{feed:"unknown"}, {corners:4}, {protection:"manual"}, {pair_issue:"Recheck pair"},
      {reasons:{tl:"", tr:"unknown"}}]) {
      assert.ok((await inspect(change)).children.every(button => button.ariaLabel.endsWith("Check manually")));
    }
    for (const bad of [{width:999}, {size:0}, {origins:{...origins,tl:[-1,0]}}, {origins:{...origins,br:[859,658]}}]) {
      assert.match(words(await inspect({corner_views:{...frame,...bad}})), /Could not verify the source view/);
    }
    const surround = {target_mm:10, target_px:237, available_px:{leading:9,trailing:244,left:265,right:300},
      edges:{leading:"short",trailing:"textured",left:"textured",right:"textured"}};
    const face = {number:1, feed:"short", corners:2, reasons:{tl:"leading_edge",tr:"leading_edge"},
      surround, tight_mm:{leading:0.38}, status:"thin", detail:"Narrow"};
    const saved = {id:"pass", session:"one", profile:"600-card", edge:"A", feed:"short", card_count:1,
      driver:{overscan_requested:true}, dpi:600, issues:[], captured:"2026-12-28T08:00:00Z",
      pages:[face, {...face,number:2,corners:4,reasons:{}}]};
    page.sampleCalibration = {runs:[saved], profiles:[{id:saved.profile,dpi:600}]};
    const render = () => {
      run('calibrationData = sampleCalibration; calShown = "pass"; calPosition = 1; renderCalibrationReport()');
      return words(getElementById("cal-report"));
    };
    assert.match(render(), /6 of 8 corners measured/);
    assert.match(render(), /Both leading gaps are short/);
    assert.match(render(), /9 px · Short/);
    assert.match(render(), /244 px · Texture/);
    saved.pages[1].tight_mm = {leading:0};
    assert.match(render(), /Smallest leading gap · 0\.00 mm on page 2/);
    saved.pages[1].tight_mm = {leading:null};
    assert.match(render(), /Leading gap unavailable/);
    assert.doesNotMatch(render(), /Smallest leading gap|NaN/);
    saved.pages[1].tight_mm = face.tight_mm;
    saved.pages[1].reasons = {bl:"outside"};
    surround.edges.leading = "textured";
    assert.match(render(), /Corner count incomplete/);
    assert.match(render(), /0 of 2 faces/);
    assert.doesNotMatch(render(), /9 px · Texture/);
    saved.sourceFailed = true;
    saved.usable = true;
    assert.equal(run("usableCalibration")(saved), false);
    assert.equal(run("usableCalibration")({...saved, sourceFailed:false}), true);
    assert.equal(run("usableCalibration")(null), false);
    const overlap = run("calibrationOverlap");
    const legacyPair = {sides:4, unique_corners:8, complete_cards:1, incomplete_cards:[]};
    const newPair = {sides:4, artwork_projection:{corner_positions:8,full_sets:1,partial_positions:[]}};
    assert.equal(overlap(legacyPair), overlap(newPair));
    assert.match(overlap(newPair), /Artwork match only.*same physical card.*would cover 8 of 8 corner positions/);
    assert.doesNotMatch(overlap(legacyPair), /cards complete|distinct corners/);
    assert.match(overlap({sides:40, artwork_projection:{corner_positions:79, full_sets:9, partial_positions:[8]}}),
      /same physical copy.*79 of 80.*Check card 8/);
    assert.equal(overlap({...legacyPair, complete_cards:0}), "");
    assert.equal(overlap({...newPair, sides:3}), "");
    page.sampleCalibration.comparison = {paused:true};
    assert.equal(run("usableCalibration")({...saved, sourceFailed:false}), false);
    delete page.sampleCalibration.comparison;
    saved.channels = [{leading:{measured:1}}];
    assert.match(render(), /Treat the report as historical/);
    assert.doesNotMatch(render(), /corners measured|Smallest leading gap|Duplex channels|View wider frame/);
    return {sides:2, orientations:2, checked:draws.length};
  } finally {
    page.previousCalibration = previous;
    run("({calibrationData, calShown, calPosition} = previousCalibration)");
    page.document.createElement = create;
    page.Image = image;
    delete page.cornerFixture;
    delete page.previousCalibration;
    delete page.sampleCalibration;
  }
}

async function verifyPaperGuides() {
  const run = expression => vm.runInContext(expression, page), $ = getElementById;
  const {feedEdgeWarning, tipExplanation, tipReading} = run("({feedEdgeWarning, tipExplanation, tipReading})");
  const extra = "Original backing verified. Both tips remain unmeasured.";
  const held = {cut_edge:"top", cut_edge_candidates:["top"], feed_review:extra};
  const skipped = {point:null, reason:"leading_edge", wear_mm:null};
  assert.equal(feedEdgeWarning(held), extra);
  assert.equal(tipExplanation(held, skipped), extra);
  assert.equal(tipReading(skipped, true), "Feed edge");
  const possible = {point:[140, 220], wear_mm:1.47, provisional:true};
  const ambiguous = {cut_edge:"left", cut_edge_candidates:["left","top"], provisional_corners:["tr"]};
  assert.equal(tipReading(possible, true), "Check");
  assert.equal(tipReading({...possible, provisional:false}, true), "1.47 mm");
  assert.match(tipExplanation(ambiguous, possible), /does not count toward coverage/i);
  assert.doesNotMatch(tipExplanation(ambiguous, possible), /1\.47|mm/);
  assert.match(feedEdgeWarning(ambiguous), /only.*every possible feed edge/i);
  assert.doesNotMatch(feedEdgeWarning(ambiguous), /grader excluded|rescan with backing/i);
  assert.doesNotMatch(tipExplanation(held, {reason:"no_backing"}), /verified/);
  for (const bad of [{scale_warning:"Check DPI"}, {cut_edge:"right"}, {cut_edge_candidates:["top", "right"]}]) {
    assert.notEqual(feedEdgeWarning({...held, ...bad}), extra);
    assert.notEqual(tipExplanation({...held, ...bad}, skipped), extra);
  }
  const {backingCoverage, scanBacking, paperGuides, incomingReadings, renderInspection, renderCardReview,
    renderAiPanel, aiGradeCurrentCard, openLightbox, openOriginal} = run(`({backingCoverage, scanBacking,
      paperGuides, incomingReadings, renderInspection, renderCardReview, renderAiPanel, aiGradeCurrentCard,
      openLightbox, openOriginal})`);
  const back = {paired:true, dpi:600, cut:true, raw:{leading:0, trailing:7, left:510, right:513},
    saved:{leading:0, trailing:3, left:14, right:13}, overhang:{leading:9, trailing:1},
    shadows:["leading"], paper_end:2151, retained:2151, extra:211};
  const front = {...back, extra:0, retained:2362};
  const supported = "front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right";
  const review = "back bottom-left|back bottom-right";
  const card = {card_id:"pass 2", duplicate:"rescan", same_as:"copy-A", front_file:"f.jpg", back_file:"b.jpg",
    dpi:"600", front_original:"f.tif", back_original:"b.tif", front_backing:JSON.stringify(front),
    back_backing:JSON.stringify(back), backing_sites:supported, backing_review:review,
    grade_review:{action:"inspect", front_corners:4, back_corners:4}};
  const changed = edits => ({...card, ...edits});
  const summary = edits => words(scanBacking(changed(edits)));
  const all = changed({backing_sites:supported + "|" + review, backing_review:""});
  const saved = run("({cards:state.cards, selected, stageMode, reviewPanel, loupeSide})");
  page.paperCards = [changed({card_id:"copy-A", duplicate:"", same_as:"other"}), card,
    changed({card_id:"other", duplicate:"", same_as:"copy-A"})];
  run('state.cards = paperCards; selected = "pass 2"; stageMode = "card"; reviewPanel = "review"; loupeSide = "back"');
  const dialog = $("lightbox"), image = $("lightboximg"), media = $("lightbox-media"), panel = $("original-data");
  const wasOpen = dialog.open, showDialog = dialog.showModal;
  dialog.showModal = () => { dialog.open = true; };
  media.style.setProperty = (name, value) => { media.style[name] = value; };
  media.querySelector = selector => {
    const found = media.children.find(node => "." + node.className === selector);
    if (found) found.remove = () => { media.children = media.children.filter(n => n !== found); };
    return found;
  };
  page.getComputedStyle = () => ({width:"324px", height:"295.25px"});
  $("lightboxstage").getBoundingClientRect = () => ({width:350, height:400});
  $("lb-guides").getAttribute = name => $("lb-guides")[name];
  Object.assign(image, {src:"", naturalWidth:2592, naturalHeight:2362, decode:async () => {}});
  const find = (node, tag) => !node?.children ? [] : [node, ...node.children.flatMap(n => find(n, tag))]
    .filter(n => n.tagName === tag);
  const before = requests;
  renderInspection(card);
  renderCardReview(card);
  renderAiPanel(card);
  await aiGradeCurrentCard();
  assert.equal(requests, before);
  assert.equal(image.src, "", "No originals on initial card render");
  const text = words($("scan-backing"));
  for (const label of ["8/8 measured", "6/8 supported", "primary copy-A", "Back bottom-left, bottom-right",
    "AI grading paused", "211 unverified rows"]) assert.ok(text.includes(label), label);
  assert.ok(!words($("review-summary")).includes("Get AI grade") && $("ai-panel").hidden);
  assert.ok(!words($("loupe-grid")).includes("Unsupported"), "No primary-axis labels on unaligned crops");
  assert.equal(scanBacking({}), null);
  assert.equal(scanBacking({backing_conflicts:"none", backing_review:"none"}), null);
  assert.equal(scanBacking(changed({protection:"detected"})), null);
  assert.equal(scanBacking(changed({grade_review:{action:"verify"}})), null);
  assert.match(summary({backing_sites:"none"}), /0\/8 supported/);
  assert.match(summary({backing_sites:"missing"}), /Restore the missing/);
  assert.match(summary({backing_sites:"scale"}), /resolution of both faces/);
  assert.equal(run('tipCoverage({side:"front",corners_seen:4,dpi:300,scale_warning:"DPI conflict"},4,true)'), "DPI conflict");
  run('drawOverlay({measured:true,width:750,height:1050,left:1,right:99,top:30,bottom:70,left_ratio:1,top_ratio:30,framed:true,inferred_edge:"top"}, {})');
  assert.match($("overlay-hud").textContent, /Adjusted for the printed frame.*Estimated top margin.*L\/R 1\/99.*T\/B 30\/70/);
  // Clipped plain-border inspection must qualify the visible strip, and linked passes must
  // disclose when saved combined centering differs from this single exposure without hiding corners.
  {
    const clippedSingle = {card_id:"clip-1", front_file:"images/f.jpg", centering_left_right:"50/50",
      centering_top_bottom:"45/55", centering_cropped:"top", centring_grade:"10", note:"cut"};
    const clippedInspect = {measured:true, width:1528, height:2030, left:100, right:100, top:52, bottom:64,
      left_ratio:50.0, top_ratio:44.8, cropped_edge:"top"};
    page.clipTest = {clippedSingle, clippedInspect};
    run('inspectCache[inspectCacheKey(clipTest.clippedSingle)] = clipTest.clippedInspect');
    run('drawOverlay(clipTest.clippedInspect, clipTest.clippedSingle); renderCenteringBars(clipTest.clippedSingle)');
    assert.match($("overlay-hud").textContent, /Top edge may be clipped · provisional.*L\/R 50\/50.*T\/B visible 45\/55/);
    const svgLines = find($("center-svg"), "line");
    assert.ok(svgLines.some(l => l.stroke === "#ffbf62") && svgLines.some(l => l.stroke === "#3ecf9a"));
    const panelText = words($("centering-panel"));
    assert.match(panelText, /Provisional.*Visible borders only · top edge may be clipped/);
    assert.doesNotMatch(panelText, /Centering allows 10|Top \/ Bottom.*PSA 10 ok/);
    const note = find($("centering-panel"), "DIV").find(d => d.role === "note");
    assert.ok(note, "Centering disclosure should expose an accessible note");

    // Linked pass: earlier clipped exposure (45/55) vs saved combined centering (66/34).
    const linkedPass = {card_id:"link-1", front_file:"images/f1.jpg", back_file:"images/b1.jpg",
      centering_left_right:"50/50", centering_top_bottom:"66/34", centring_grade:"8",
      corners_seen:"4", back_corners_seen:"4"};
    page.clipTest.linkedPass = linkedPass;
    run('inspectCache[inspectCacheKey(clipTest.linkedPass)] = clipTest.clippedInspect');
    run('drawOverlay(clipTest.clippedInspect, clipTest.linkedPass); renderCenteringBars(clipTest.linkedPass)');
    assert.match($("overlay-hud").textContent, /This scan · Top edge may be clipped · provisional.*T\/B visible 45\/55.*Saved T\/B 66\/34/);
    const linkedText = words($("centering-panel"));
    assert.match(linkedText, /66 \/ 34.*This scan differs from saved centering.*45\/55.*saved result is L\/R 50\/50 · T\/B 66\/34.*linked scans/);
    assert.ok(run('validPaperMap({width:750,height:1050,matrix:[0.99920010666,0.03998933419,-0.03998933419,0.99920010666,53,27]},820,1130)'));

    // Legacy server without cropped_edge still discloses card.centering_cropped and saved-vs-single diffs.
    const legacyInspect = {measured:true, width:1528, height:2030, left:100, right:100, top:52, bottom:64,
      left_ratio:0.5, top_ratio:0.448};
    page.clipTest.legacyInspect = legacyInspect;
    run('drawOverlay(clipTest.legacyInspect, clipTest.clippedSingle)');
    assert.match($("overlay-hud").textContent, /Top edge may be clipped · provisional.*T\/B visible 45\/55/);
    run('drawOverlay(clipTest.legacyInspect, clipTest.linkedPass)');
    assert.match($("overlay-hud").textContent, /This scan.*L\/R 50\/50.*T\/B 45\/55.*Saved T\/B 66\/34/);

    // Malformed, protected, miscut, and disputed payloads must never render favorable measured guides.
    for (const bad of [
      {...clippedInspect, cropped_edge:null},
      {...clippedInspect, cropped_edge:true},
      {...clippedInspect, cropped_edge:"diagonal"},
      {...clippedInspect, inferred_edge:1},
      {...clippedInspect, measured:"true"},
      {...clippedInspect, left:-1},
      {...clippedInspect, left_ratio:0.5, top_ratio:44.8},
      {...clippedInspect, framed:"yes"},
      {...clippedInspect, alignment:{width:100, height:100, matrix:[1,0,0]}},
      {...clippedInspect, left:0, right:0},
      {...clippedInspect, top:0, bottom:0},
      ...[[0,0,0,0,0,0], [1,0,0,-1,0,1960], [1,0,0,1,30,210], [1,0.01,0,1,0,0], [1,0,0,1,0,1e308]]
        .map(matrix => ({...clippedInspect, alignment:{width:1500, height:1960, matrix}})),
      {...clippedInspect, protection:"manual"},
      {...clippedInspect, miscut:"review"},
    ]) {
      page.clipTest.bad = bad;
      run('drawOverlay(clipTest.bad, clipTest.linkedPass)');
      assert.equal($("center-svg").children.length, 0);
      assert.doesNotMatch($("overlay-hud").textContent, /45\/55|66\/34/);
    }
    page.clipTest.conflictInspect = {measured:true, width:750, height:1050, left:34, right:46, top:82, bottom:141,
      left_ratio:42, top_ratio:58, framed:true,
      print_frame:{conflict:true, status:"provisional", left_right:"42/58", top_bottom:"58/42",
        margins:{left:34, right:46, top:82, bottom:141}, top_share:0.66, uncertain:[],
        paths:{top:[[[34,82],[704,82]]]}}};
    run('drawOverlay(clipTest.conflictInspect, clipTest.linkedPass)');
    assert.match($("overlay-hud").textContent, /Check orientation · Centering disputed/);
    assert.doesNotMatch($("overlay-hud").textContent, /42\/58|58\/42/);
    for (const extra of [
      {grade_review:{ai_paused:true, action:"inspect", edge_status:"clear"}},
      {grade_review:{action:"rescan"}},
      {backing_review:"back bottom-left|back bottom-right"},
    ]) {
      page.clipTest.paused = {...linkedPass, ...extra};
      run('renderCenteringBars(clipTest.paused)');
      const summary = words($("centering-panel"));
      assert.doesNotMatch(summary, /PSA|Centering allows/);
      assert.match(summary, /Grading paused/);
      assert.match(summary, /66\s*\/\s*34/);
      assert.ok(!find($("centering-panel"), "DIV").some(d => /\bband-(8|9|10)\b/.test(d.className)));
    }
    for (const heldCard of [
      {...linkedPass, shared_image:true},
      {...clippedSingle, protection:"manual"},
      {...clippedSingle, centering_conflict:"front"},
      {...clippedSingle, measurement_hold:"yes"},
      {...clippedSingle, centering_cropped:"invalid"},
      {...linkedPass, centring_grade:""},
      {...linkedPass, edge_review:"front top edge at 50% from left"},
      {...linkedPass, corner_tip_review:"front top-left corner"},
      {...linkedPass, repeated_margin_review:"yes"},
      {...linkedPass, backing_clearance_review:"yes"},
      {...linkedPass, backing_conflicts:"front centering"},
      {...linkedPass, position_conflict:true, rescan_blocked:"Check feeder positions"},
      {...linkedPass, duplicate:"rescan", same_as:"orig-1", rescan_blocked:"Check feeder positions"},
      {...linkedPass, second_look:"review"},
    ]) {
      page.clipTest.heldCard = heldCard;
      run('renderCenteringBars(clipTest.heldCard)');
      assert.doesNotMatch(words($("centering-panel")), /PSA 10 ok|PSA 9 max|PSA 8 max|Centering allows/);
      assert.match(words($("centering-panel")), heldCard.protection ? /paused for protected cards/ : /Under review/);
    }
    // Unlinked separate copy with rescan_blocked (same-pass copy) keeps its valid centering.
    page.clipTest.samePassCopy = {...linkedPass, card_id:"same-pass-1", same_as:"orig-1", duplicate:"", second_look:"",
      rescan_blocked:"orig-1 was in position 1 and same-pass-1 in position 2 of the same feeder pass. Keep those cards separate.",
      centering_left_right:"50/50", centering_top_bottom:"50/50", centering_worst:"50", centring_grade:"10",
      grade_review:{action:"inspect", edge_status:"clear", ai_paused:false}};
    run('renderCenteringBars(clipTest.samePassCopy)');
    assert.match(words($("centering-panel")), /Centering allows a 10.*50\s*\/\s*50.*PSA 10 ok/);
    assert.doesNotMatch(words($("centering-panel")), /Under review/);

    // Cached inspect protection, miscut, and print_frame.conflict suppress grade bands on unrefreshed cards.
    for (const [payload, expectRe] of [
      [{measured:false, width:1528, height:2128, protection:"reused"}, /Centering paused.*protected cards/],
      [{measured:false, width:1528, height:2128, miscut:"review"}, /Centering paused.*miscut/],
      [page.clipTest.conflictInspect, /Under review.*Saved centering is disputed.*Check orientation/],
    ]) {
      page.clipTest.inspectHold = payload;
      run('inspectCache[inspectCacheKey(clipTest.samePassCopy)] = clipTest.inspectHold');
      run('drawOverlay(clipTest.inspectHold, clipTest.samePassCopy); renderCenteringBars(clipTest.samePassCopy)');
      assert.match(words($("centering-panel")), expectRe);
      assert.doesNotMatch(words($("centering-panel")), /Centering allows|PSA 10 ok|PSA 9 max|PSA 8 max/);
    }
    run('delete inspectCache[inspectCacheKey(clipTest.samePassCopy)]');

    // Partial axis preserves its measured split while showing the missing axis as Not measured.
    page.clipTest.partialAxis = {...page.clipTest.samePassCopy, card_id:"partial-1", rescan_blocked:"",
      centering_left_right:"50/50", centering_top_bottom:"", centering_worst:"50", centring_grade:"10"};
    run('renderCenteringBars(clipTest.partialAxis)');
    assert.match(words($("centering-panel")), /Left \/ Right.*50\s*\/\s*50.*PSA 10 ok.*Top \/ Bottom.*Not measured/);
    // Validate canonical splits, observed widths, feed markers and uncertain edges.
    {
      const tieCard = {card_id:"tie-525", front_file:"images/f.jpg", back_file:"images/b.jpg",
        centering_left_right:"52/48", centering_top_bottom:"60/40", centering_worst:"60", centring_grade:"10"};
      const tieInspect = {measured:true, observed_borders:true, width:1528, height:2128,
        left:105, right:95, top:121, bottom:79, left_ratio:52.5, top_ratio:60.5,
        left_right:"52/48", top_bottom:"60/40"};
      page.clipTest.tieCard = tieCard;
      page.clipTest.tieInspect = tieInspect;
      run('inspectCache[inspectCacheKey(clipTest.tieCard)] = clipTest.tieInspect');
      run('drawOverlay(clipTest.tieInspect, clipTest.tieCard); renderCenteringBars(clipTest.tieCard)');
      assert.match($("overlay-hud").textContent, /L\/R 52\/48.*T\/B 60\/40/);
      assert.doesNotMatch($("overlay-hud").textContent, /This scan|Saved|53\/47|61\/39/);
      assert.doesNotMatch(words($("centering-panel")), /This scan differs/);

      // Near-tie rounded before 1-decimal display (104/94 -> 52.525 -> 53/47, left_ratio 52.5).
      page.clipTest.nearTie = {measured:true, observed_borders:true, width:1528, height:2128,
        left:104, right:94, top:100, bottom:100, left_ratio:52.5, top_ratio:50.0,
        left_right:"53/47", top_bottom:"50/50"};
      run('drawOverlay(clipTest.nearTie, {...clipTest.tieCard, centering_left_right:"53/47", centering_top_bottom:"50/50"})');
      assert.match($("overlay-hud").textContent, /L\/R 53\/47/);
      assert.doesNotMatch($("overlay-hud").textContent, /This scan|Saved/);
      run('drawOverlay(clipTest.nearTie, {...clipTest.tieCard, centering_left_right:"52/48", centering_top_bottom:"50/50"})');
      assert.match($("overlay-hud").textContent, /This scan.*L\/R 53\/47.*Saved L\/R 52\/48/);

      // Legacy inferred_edge never projects its estimated border onto SVG; modern inferred_edge projects visible pixels in amber.
      const framedCard = {card_id:"framed-1", front_file:"images/f.jpg", centering_left_right:"50/50",
        centering_top_bottom:"50/50", centering_inferred:"top", centring_grade:"10"};
      page.clipTest.framedCard = framedCard;
      page.clipTest.legacyInferred = {measured:true, width:770, height:880, left:30, right:30, top:215, bottom:35,
        left_ratio:50.0, top_ratio:50.0, framed:true, inferred_edge:"top"};
      run('inspectCache[inspectCacheKey(clipTest.framedCard)] = clipTest.legacyInferred');
      run('drawOverlay(clipTest.legacyInferred, clipTest.framedCard); renderCenteringBars(clipTest.framedCard)');
      assert.equal($("center-svg").children.length, 0);
      assert.match($("overlay-hud").textContent, /Adjusted for the printed frame.*est\. 215px.*Guides omitted/);

      page.clipTest.modernInferred = {measured:true, observed_borders:true, framed:true,
        width:770, height:880, left:30, right:30, top:35, bottom:35,
        left_ratio:50.0, top_ratio:50.0, left_right:"50/50", top_bottom:"50/50",
        feed_edge:"top", inferred_edge:"top"};
      run('inspectCache[inspectCacheKey(clipTest.framedCard)] = clipTest.modernInferred');
      run('drawOverlay(clipTest.modernInferred, clipTest.framedCard); renderCenteringBars(clipTest.framedCard)');
      const infLines = find($("center-svg"), "line");
      assert.equal(infLines.filter(l => l.stroke === "#ffbf62").length, 1);
      assert.equal(infLines.filter(l => l.stroke === "#3ecf9a").length, 3);
      assert.match(words($("centering-panel")), /Estimated top margin · provisional design-based ratio.*visible 35 \/ 35 px.*printed-frame design adjustment/i);

      // Modern feed_edge on intact printed frame ignores stale saved centering_cropped; uncertain_edge never guesses a side.
      const staleCard = {card_id:"stale-1", front_file:"images/f.jpg", centering_left_right:"50/50",
        centering_top_bottom:"50/50", centering_cropped:"top", centring_grade:"10"};
      page.clipTest.staleCard = staleCard;
      page.clipTest.intactFeed = {measured:true, observed_borders:true, framed:true,
        width:770, height:1062, left:30, right:30, top:215, bottom:35,
        left_ratio:50.0, top_ratio:50.0, left_right:"50/50", top_bottom:"50/50", feed_edge:"right"};
      run('inspectCache[inspectCacheKey(clipTest.staleCard)] = clipTest.intactFeed');
      run('drawOverlay(clipTest.intactFeed, clipTest.staleCard); renderCenteringBars(clipTest.staleCard)');
      assert.match(words($("centering-panel")), /Printed frame intact · right feed edge.*printed-frame design adjustment/i);
      assert.doesNotMatch(words($("centering-panel")), /Visible borders only · top edge may be clipped/);

      page.clipTest.uncertain = {measured:true, observed_borders:true, width:1500, height:2100,
        left:100, right:100, top:100, bottom:100, left_ratio:50.0, top_ratio:50.0,
        left_right:"50/50", top_bottom:"50/50", uncertain_edge:true};
      run('inspectCache[inspectCacheKey(clipTest.staleCard)] = clipTest.uncertain');
      run('drawOverlay(clipTest.uncertain, clipTest.staleCard); renderCenteringBars(clipTest.staleCard)');
      assert.ok(find($("center-svg"), "line").every(l => l.stroke === "#ffbf62"));
      assert.doesNotMatch($("overlay-hud").textContent, /top edge|bottom edge|left edge|right edge/i);
      assert.match(words($("centering-panel")), /Feed edge uncertain/);

      // Reject malformed modern metadata.
      for (const badModern of [
        {...tieInspect, observed_borders:false},
        {...tieInspect, left_right:undefined},
        {...tieInspect, left_right:"53/47"},
        {...tieInspect, uncertain_edge:true, feed_edge:"top"},
        {...tieInspect, feed_edge:"top"},
        {...tieInspect, left:100, right:100, top:52, bottom:64, left_ratio:50.0, top_ratio:44.8,
          left_right:"50/50", top_bottom:"45/55", cropped_edge:"top"},
        {...page.clipTest.modernInferred, feed_edge:undefined},
        {...page.clipTest.modernInferred, cropped_edge:"top"},
        {...page.clipTest.modernInferred, feed_edge:"bottom"},
        {measured:true, width:770, height:1062, framed:true, feed_edge:"top", cropped_edge:"top",
          left:30, right:30, top:215, bottom:35, left_ratio:50.0, top_ratio:50.0},
      ]) {
        page.clipTest.badModern = badModern;
        run('drawOverlay(clipTest.badModern, clipTest.tieCard)');
        assert.equal($("center-svg").children.length, 0);
        assert.match($("overlay-hud").textContent, /invalid geometry/i);
      }
    }
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, note:"edited"})'));
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, centering_cropped:""})'));
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, centring_grade:""})'));
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, edge_review:"front top edge"})'));
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, dpi:"300"})'));
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, backing_sites:"missing"})'));
    assert.notEqual(run('inspectCacheKey(clipTest.clippedSingle)'),
      run('inspectCacheKey({...clipTest.clippedSingle, grade_review:{action:"inspect", ai_paused:true}})'));

    // Stale in-flight loadOverlay must not overwrite newly arrived holds or poison inspectCache.
    {
      const savedCards = run('state.cards'), savedSelected = run('selected'), savedOverlay = run('overlayOn');
      const savedFetch = page.fetch;
      let releaseOverlay;
      page.fetch = async (url, opts) => {
        if (String(url).includes("/api/card/race-1/inspect"))
          return {ok:true, status:200, json:async () => new Promise(resolve => { releaseOverlay = resolve; })};
        return savedFetch(url, opts);
      };
      try {
        page.clipTest.raceInitial = {card_id:"race-1", front_file:"images/f.jpg", back_file:"images/b.jpg",
          centering_left_right:"50/50", centering_top_bottom:"50/50", centering_worst:"50", centring_grade:"10",
          grade_review:{action:"none", edge_status:"clear", ai_paused:false}};
        page.clipTest.raceHeld = {...page.clipTest.raceInitial, centring_grade:"",
          edge_review:"front top edge at 50% from left",
          grade_review:{action:"inspect", edge_status:"clear", ai_paused:true}};
        run('state.cards = [clipTest.raceInitial]; selected = "race-1"; overlayOn = true');
        const oldKey = run('inspectCacheKey(clipTest.raceInitial)');
        const inflight = run('loadOverlay(clipTest.raceInitial)');
        await settled();
        run('state.cards = [clipTest.raceHeld]; renderCenteringBars(clipTest.raceHeld)');
        assert.match(words($("centering-panel")), /Under review/);
        releaseOverlay({measured:true, observed_borders:true, width:1528, height:2128,
          left:100, right:100, top:100, bottom:100, left_ratio:50.0, top_ratio:50.0,
          left_right:"50/50", top_bottom:"50/50"});
        await inflight;
        assert.match(words($("centering-panel")), /Under review/);
        assert.doesNotMatch(words($("centering-panel")), /Centering allows|PSA 10 ok/);
        assert.equal(run('inspectCache[' + JSON.stringify(oldKey) + ']'), undefined);
      } finally {
        page.fetch = savedFetch;
        page.clipTest.savedCards = savedCards;
        run('state.cards = clipTest.savedCards; selected = ' + JSON.stringify(savedSelected) +
          '; overlayOn = ' + JSON.stringify(savedOverlay));
      }
    }
    delete page.clipTest;
  }
  assert.match(summary({backing_sites:"unverified"}), /Support unknown.*original Epson/);
  assert.match(summary({backing_sites:"", backing_review:""}), /Measure the saved scans/);
  assert.match(summary({back_backing:JSON.stringify(front)}), /extra JPEG rows in the linked originals/);
  assert.match(summary({front_original:"", back_original:""}), /No originals available/);
  assert.match(summary({backing_sites:"back leftish"}), /Support unknown.*check the saved corner/i);
  assert.match(summary({backing_sites:supported + "|front top-left"}), /6\/8 supported/);
  assert.match(summary({backing_review:"front top-left"}), /Support unknown.*check the saved corner/i);
  assert.match(summary({grade_review:{front_corners:0}}), /0\/4 front measured/);
  assert.match(summary({backing_conflicts:"back top-left|front centering|back left"}), /Front centering.*Back top-left, left/);
  assert.equal(backingCoverage(all).held, false);
  assert.ok(backingCoverage({...all, backing_conflicts:"back top-left"}).held);
  assert.ok(backingCoverage({...all, grade_review:{advice:"AI grading stays paused because this pair is incomplete."}}).held);
  for (const broken of ["[", "null", "{}", "[]", "false"]) assert.match(summary({front_backing:broken}), /could not be read/);
  for (const [record, problem] of [[{dpi:300}, /resolution/], [{issue:"outline"}, /single outline/],
    [{issue:"padding"}, /padding/], [{paired:false}, /original Epson/]])
    assert.match(summary({front_backing:JSON.stringify({...front, ...record})}), problem);
  assert.match(words(incomingReadings({raw:{leading:0, trailing:null, left:-1, right:"99"}})), /0 px.*—/);
  assert.doesNotMatch(words(incomingReadings({raw:{left:-1, right:"99"}})), /-1|99|undefined|NaN/);

  for (const invalid of [{paired:false}, {paired:"true"}, {extra:-1}, {extra:212}, {extra:"211"}, {retained:0},
    {paper_end:0}, {paper_end:2152}, {paper_end:1.5}, {retained:undefined}])
    assert.equal(paperGuides({...back, ...invalid}, 2362), null);
  assert.equal(paperGuides({...back, paper_end:null}, 2362).end, null);
  assert.equal(paperGuides({paired:true, paper_end:2151, extra:0}, 2362).end, 2151);
  assert.equal(paperGuides(front, 2362).extra, 0);
  // Even a fully supported scan can need a visual check. Saved locations
  // stay in the first scan's axes on a rotated repeat. Fresh ones do not.
  const edge = "front left edge at 36% from top", flank = "front left edge near top-left corner";
  const tip = "back top-left corner";
  const flagged = {...all, edge_review:[edge, flank, edge].join("|"), grade_review:{...all.grade_review, ai_paused:false},
    ai_grade:"10", scan_grade:"10", triage:"submit", worth_grading:true, grading_gain:"990"};
  const {aiGradingPaused, tile, rimNotice, findingComparison, inspectionTarget} =
    run("({aiGradingPaused, tile, rimNotice, findingComparison, inspectionTarget})");
  assert.ok(aiGradingPaused(flagged) && aiGradingPaused({...all, corner_tip_review:tip}));
  assert.ok(!aiGradingPaused({...all, edge_review:"", corner_tip_review:""}));
  assert.equal(rimNotice(all), null);
  assert.equal(rimNotice({...flagged,grade_review:{action:"verify"}}), null);
  assert.equal(rimNotice({...flagged,protection:"manual"}), null);
  assert.match(words(tile(flagged)), /Review scans/);
  assert.doesNotMatch(words(tile(flagged)), /AI 10|PSA|990/);
  renderCardReview(flagged);
  const summaryNode = $("review-summary");
  assert.match(words(summaryNode), /AI grading paused.*First scan orientation · copy-A.*36% from top.*near top-left corner/);
  assert.doesNotMatch(words(summaryNode), /AI 10|Scan limit 10|Get AI grade|\||Original back/);
  assert.deepEqual(find(summaryNode, "LI").map(words), [edge,flank]);
  assert.match(words(summaryNode), /Original front · copy-A/);
  assert.doesNotMatch(words(rimNotice({...flagged,card_id:"copy-A",duplicate:""},null,true)), /Original front/);
  assert.deepEqual(find($("condition-overview"), "LI").map(words), [edge,flank]);
  const both = {...flagged, corner_tip_review:tip};
  assert.equal(inspectionTarget(both,"edges","back").side, "front");
  assert.equal(inspectionTarget(both,"corners","front").side, "back");
  assert.ok(!inspectionTarget({...both,back_file:""},"corners","front").available);
  assert.equal(image.src, "", "No original decoded until a collector requests one");
  const report = {side:"front", corners_seen:4, ceiling:null, findings:[], decisions:{},
    edge_review:flagged.edge_review, corner_tip_review:tip};
  assert.equal(findingComparison({...all,scan_grade:"10"},report), "");
  page.rimSession = {card:flagged, report, side:"front", figure:element("rim-figure"), category:"all"};
  run("activeEvidence = rimSession; drawFindings(activeEvidence)");
  const findings = $("findings-panel");
  assert.deepEqual(find(findings, "LI").map(words), [edge,flank,tip]);
  assert.match(words(findings), /First scan orientation · copy-A.*Current scan orientation · pass 2.*back top-left corner/);
  assert.match(words(findings), /Match each original to the card.*No numbered findings/);
  assert.doesNotMatch(words(findings), /No marked areas|supports up to|saved limit is|No damage/);
  await find(findings, "BUTTON").find(b => words(b).includes("Original back")).onclick();
  assert.equal(image.src, "/image/original/pass%202/back");
  assert.equal(find(panel,"OPTION").length, 4);
  run("resetEvidence()");
  renderCardReview(all);
  assert.doesNotMatch(words(summaryNode), /First scan orientation|Current scan orientation/);
  const original = find($("scan-backing"), "BUTTON").find(b => words(b).includes("Original back"));
  await original.onclick();
  assert.equal(image.src, "/image/original/pass%202/back");
  assert.equal(find(panel, "A")[0].href, image.src);
  assert.equal(find(panel,"OPTION").length, 4, "A possible duplicate is a different physical card");
  assert.match(words(panel), /Paper and TIFF end · 2151 rows.*211 extra JPEG rows · unverified/);
  assert.match(words(panel), /Leading 0 px 0 px 9 px Trailing 7 px 3 px 1 px/);
  assert.match(words(panel), /Possible shadow/);
  const guide = () => media.querySelector(".paper-guide");
  assert.equal(guide().children.length, 2);
  assert.equal(guide().children[0].style.height, 211 / 2362 * 100 + "%");
  assert.equal(guide().children[1].style.top, 2151 / 2362 * 100 + "%");
  $("lb-guides").onclick();
  assert.equal($("lb-guides")["aria-pressed"], "false");
  find(panel, "BUTTON").find(b => words(b).includes("Trailing")).onclick();
  assert.equal($("lb-zoom").textContent, "100%");
  assert.match(media.style.transform, /scale\(8\)/);
  await openOriginal(card, "front", front);
  assert.match(words(panel), /Paper end · 2151 rows.*TIFF end · 2362 rows/);
  assert.ok(guide().children.every(n => n.className !== "paper-tail"));
  // Saved coverage combines three linked scans. One repeats the clipped
  // edge, and only the first two back JPEGs have extra rows to inspect.
  {
    const current = run("state"), previous = current.cards, net = page.fetch;
    const first = changed({card_id:"one", duplicate:"", same_as:"", edit_version:"a"});
    const repeat = changed({card_id:"two", same_as:"one", edit_version:"b",
      back_backing:JSON.stringify({...back, retained:2148, paper_end:2148, extra:214})});
    const opposite = changed({card_id:"three", same_as:"one", edit_version:"c", back_backing:JSON.stringify(front)});
    const other = {...repeat,card_id:"four",duplicate:""};
    const protectedScan = {...repeat,card_id:"five",protection:"manual"};
    const uncertain = {...repeat,card_id:"six",back_backing:JSON.stringify({...back,paired:false})};
    const pending = {...repeat,card_id:"seven",grade_review:{action:"verify"}};
    current.cards = [first, repeat, opposite, other, protectedScan, uncertain, pending];
    const center = $("scan-center"), host = $("center-content");
    center.showModal = () => { center.open = true; };
    center.close = () => { center.open = false; };
    let turn = false, trusted = true, supply = true, change = () => {};
    const hash = (id, face) => ({one:"1",two:"2",three:"3"})[id].repeat(63) + (face === "back" ? "b" : "f");
    function source(owner, face) {
      const flipped = turn && face === "back" && owner !== first;
      const measured = (owner === opposite) !== flipped ? ["tl","tr"] : ["bl","br"];
      const extra_rows = JSON.parse(owner[face + "_backing"]).extra;
      return {measured, backed:extra_rows ? [] : measured, review:extra_rows ? measured : [],
        image_sha256:hash(owner.card_id,face), extra_rows};
    }
    const sources = owner => ({front:source(owner,"front"), back:source(owner,"back")});
    // An uncertain point can be inspected, but never billed as backed.
    const compare = run("labelCornerSources");
    function tiedPair() {
      const pair = {version:1, target:sources(first), scan:sources(repeat)};
      Object.assign(pair.target.back, {measured:["bl"], backed:[], review:[]});
      const columns = [first, repeat].map((item, i) => ({
        cells:Array.from({length:4}, () => page.document.createElement("td")),
        data:{side:"back", image_sha256:hash(item.card_id,"back"), corners_seen:i ? 2 : 1,
          cut_edge_candidates:i ? ["top"] : ["top", "right"], provisional_corners:i ? [] : ["br"],
          corners:{tl:{point:null}, tr:{point:null}, bl:{point:[3,4]}, br:{point:[8,4],provisional:!i}}}
      }));
      return {pair, columns};
    }
    {
      const {pair, columns} = tiedPair();
      assert.match(compare(pair, [first,repeat], "back", false, columns), /2\/4 back corners measured/);
      assert.equal(columns[0].cells.filter(c => words(c)).length, 1);
    }
    for (const corrupt of [
      (d, p) => { d.corners_seen++; p.measured.push("br"); p.backed.push("br"); },
      d => { d.provisional_corners = []; },
      d => { d.corners.br.provisional = false; },
      d => { d.corners.br.point = [Infinity, 4]; },
      d => { d.provisional_corners.push("br"); },
      d => { d.corners.br.point = null; },
      d => { d.cut_edge_candidates = ["top"]; },
      d => { d.cut_edge_candidates = ["top", "top"]; },
      d => { d.cut_edge_candidates = ["top", "left"]; },
    ]) {
      const {pair, columns} = tiedPair();
      corrupt(columns[0].data, pair.target.back);
      assert.equal(compare(pair, [first,repeat], "back", false, columns), false);
      assert.ok(columns.every(col => col.cells.every(c => !words(c))));
    }
    page.fetch = async url => {
      const scan = url.includes("two") ? repeat : opposite;
      if (url.startsWith("/api/rescans/alignment?")) {
        assert.ok(url.endsWith("&corner_sources=1"));
        const reading = {offset_mm:0,range_mm:[0,0]};
        const corner_sources = {version:1, target:sources(first), scan:sources(scan)};
        change(corner_sources);
        return {ok:true, json:async () => ({half_turn:turn ? ["back"] : [], ...(supply ? {corner_sources} : {}),
          lateral_versions:{scan:trusted ? scan.edit_version : "old",target:"a"},
          lateral_print:{front:reading,back:reading}})};
      }
      assert.ok(url.endsWith("/boundary?side=back"));
      const cut = url.includes("/three/") !== turn && !url.includes("/one/") ? "bottom" : "top";
      const clipped = {point:null, reason:"leading_edge"}, seen = {point:[20,10], wear_mm:.12};
      return {ok:true, json:async () => ({side:"back",corners_seen:2,cut_edge:cut,cut_edge_candidates:[cut],
        image_sha256:hash(url.split("/")[3],"back"),
        corners:cut === "top" ? {tl:clipped,tr:clipped,bl:seen,br:seen} : {tl:seen,tr:seen,bl:clipped,br:clipped}})};
    };
    const show = async index => {
      await run('showPair(state.cards[' + index + '],null,"back")');
      await settled();
      return words(host);
    };
    const pageButtons = node => find(node,"BUTTON").filter(b => /unverified rows/.test(words(b)));
    const cells = () => find(host,"TD").map(cell => find(cell,"SMALL").map(words).join(""));
    const empty = () => assert.ok(cells().every(text => text === ""));
    try {
      const repeated = await show(1);
      assert.deepEqual(cells(), ["","","","","JPEG review","JPEG review","JPEG review","JPEG review"]);
      assert.match(repeated, /Saved result across linked scans.*6\/8 supported/);
      assert.match(repeated, /Selected pair · 2\/4 back corners measured · 0 backed/);
      assert.match(repeated, /same feed edge.*back top-left, top-right/i);
      assert.match(repeated, /Back bottom-left, bottom-right.*0\.5 mm.*JPEG/);
      assert.equal(pageButtons(host).length, 2);
      assert.match(words(pageButtons(host)[0]), /one.*211 unverified rows/);
      assert.match(words(pageButtons(host)[1]), /two.*214 unverified rows/);
      for (const held of [first, repeat]) {
        held.measurement_hold = "yes";
        const old = await show(1);
        assert.match(old, /Previous measurement.*Measure again from saved scans/);
        assert.doesNotMatch(old, /Saved result across linked scans|6\/8 supported|Selected pair ·/);
        assert.equal(pageButtons(host).length, 0);
        delete held.measurement_hold;
      }
      const rotated = await show(2);
      assert.match(rotated, /Selected pair · 4\/4 back corners measured · 2 backed/);
      const complementary = ["","Backed","","Backed","JPEG review","","JPEG review",""];
      assert.deepEqual(cells(), complementary);
      assert.match(rotated, /one measured back bottom-left, bottom-right.*three measured back top-left, top-right/);
      find(host,"BUTTON").find(b => words(b).includes("Turn right image")).onclick();
      await settled();
      assert.doesNotMatch(words(host), /same feed edge|three measured back top-left, top-right/);
      assert.doesNotMatch(words(host), /Selected pair/);
      empty();
      turn = true;
      assert.match(await show(1), /same feed edge.*back top-left, top-right/i);
      assert.match(words(host), /Selected pair · 2\/4 back corners measured · 0 backed/);
      await show(2);
      assert.deepEqual(cells(), complementary);
      trusted = false;
      assert.doesNotMatch(await show(1), /same feed edge/);
      empty();
      trusted = true;
      supply = false;
      assert.match(await show(1), /Per-scan backing unavailable/);
      assert.doesNotMatch(words(host), /Selected pair/);
      empty();
      supply = true;
      for (change of [d => d.version = 2, d => d.scan.back.image_sha256 = "1".repeat(64),
        d => d.target.back.extra_rows = 0, d => d.scan.back.review = d.scan.back.backed,
        d => d.scan.front.backed = ["unknown"], d => d.target.back.measured = ["tl","tr"],
        d => d.scan.back.measured.push(d.scan.back.measured[0])]) {
        assert.match(await show(2), /Per-scan backing unavailable/);
        assert.doesNotMatch(words(host), /Selected pair/);
        empty();
      }
      assert.equal(pageButtons(scanBacking({...opposite,backing_review:"back top-left"})).length, 0);
      const links = pageButtons(scanBacking(opposite));
      assert.equal(links.length, 2);
      await links[0].onclick();
      assert.equal(image.src, "/image/original/one/back");
      repeat.protection = "manual";
      await links[1].onclick();
      assert.equal(image.src, "/image/original/one/back");
      repeat.protection = "";
      repeat.edit_version = "changed";
      await links[1].onclick();
      assert.equal(image.src, "/image/original/one/back");
    } finally {
      center.close();
      current.cards = previous;
      page.fetch = net;
    }
  }
  await openOriginal(card, "back", {...back, extra:1});
  assert.ok(!guide() && $("lb-guides").hidden && words(panel).includes("disagree"));
  await openOriginal(card, "back", {...back, paired:false});
  assert.ok(!guide() && !words(panel).includes("Leading 1:1") && words(panel).includes("No matching Epson transfer"));
  image.decode = async () => { throw Error("Missing original"); };
  await openOriginal(card, "back", back);
  assert.match(words(panel), /Couldn’t load.*Retry/);
  assert.ok(!guide());
  let release;
  image.decode = () => new Promise(resolve => { release = resolve; });
  const late = openOriginal(card, "back", back);
  openLightbox("/image/corner/p/face/tl", "A different scan");
  release();
  await late;
  assert.ok(panel.hidden && !guide() && $("lb-guides").hidden);
  assert.equal(image.src, "/image/corner/p/face/tl");
  const fetch = page.fetch, repair = $("repair-dialog");
  const entry = {card_id:"copy-A", front_file:"f.jpg", back_file:"b.jpg", image_revision:"", place:1, total:1};
  page.fetch = async url => {
    assert.equal(url, "/api/repairs?card_id=copy-A");
    return {ok:true, json:async () => ({card:entry, issues:[], neighbors:[]})};
  };
  repair.open = true;
  await run('showRepair("copy-A")');
  assert.match(words($("repair-body")), /6\/8 supported.*Original front.*Original back/);
  entry.image_revision = "new";
  await run('showRepair("copy-A")');
  assert.doesNotMatch(words($("repair-body")), /supported|Original front|Original back/);
  assert.match(words($("repair-body")), /Replace front/);
  const originalUrl = page.URL, originalReader = page.FileReader;
  const released = [], previews = [];
  let resolvePhoto;
  page.URL = {createObjectURL:file => "blob:" + file.name, revokeObjectURL:src => released.push(src)};
  page.FileReader = class {
    readAsDataURL(file) { resolvePhoto = () => { this.result = file.name; this.onload(); }; }
  };
  const reviewPhoto = run("reviewReplacement"), body = $("repair-body");
  const button = title => find(body, "BUTTON").find(n => words(n) === title);
  const pick = (protection, name) => reviewPhoto({...entry, protected:true},
    {card_id:"copy-B", protected:protection}, "back", {name, size:100}, data => previews.push(data));
  for (const mark of [false, undefined, "true"]) {
    pick(mark, "unknown");
    assert.ok(button("Preview loose paper") && !button("Preview with grading paused"));
    await button("Protected or unsure").onclick();
    assert.match(words(body), /copy-B.*Mark as protected/);
    assert.equal(resolvePhoto, undefined);
  }
  assert.deepEqual(released, ["blob:unknown", "blob:unknown", "blob:unknown"]);
  pick(false, "previous");
  const prior = button("Preview loose paper").onclick();
  pick(true, "protected");
  resolvePhoto();
  await prior;
  assert.equal(previews.length, 0, "An earlier file finished loading after a new choice");
  assert.ok(!button("Preview loose paper") && !button("Protected or unsure"));
  const ready = button("Preview with grading paused").onclick();
  resolvePhoto();
  await ready;
  assert.deepEqual(previews, ["protected"]);
  pick(false, "other-library");
  const pending = button("Preview loose paper").onclick();
  const home = run("state.library");
  run('state.library = "other"');
  resolvePhoto();
  await pending;
  page.priorLibrary = home;
  run("state.library = priorLibrary");
  assert.deepEqual(previews, ["protected"]);
  pick(false, "paper");
  const bare = button("Preview loose paper").onclick();
  resolvePhoto();
  await bare;
  assert.deepEqual(previews, ["protected", "paper"]);
  repair.onclose();
  assert.equal(released.at(-1), "blob:paper");
  page.URL = originalUrl;
  page.FileReader = originalReader;
  repair.open = false;
  page.fetch = fetch;
  renderInspection({front_file:"legacy.jpg", grade_review:{front_corners:2}});
  assert.ok($("scan-backing").hidden && !$("scan-backing").children.length);
  page.savedPaperState = saved;
  dialog.open = wasOpen;
  dialog.showModal = showDialog;
  run("state.cards = savedPaperState.cards; ({selected, stageMode, reviewPanel, loupeSide} = savedPaperState)");
  return {measured:8, supported:6, unverified:211};
}

// A delayed library refresh must not hide Stop or hold the progress poll behind the whole catalogue.
async function verifyScanPolling() {
  const run = code => vm.runInContext(code, page);
  const ordinary = page.fetch, previousTicks = run("ticks");
  const result = {};
  let jobs = 0, snapshots = 0, release, hold = "", fail = false;
  const pass = {lane:"scan", kind:"scan", number:101, request_id:"test-pass-101", name:"Scan",
    state:"running", started_at:"2026-12-29T00:00:00", cancellable:true, done:0, total:20, log:[]};
  let scan = null, work = null, queue = state.queue;
  page.fetch = async url => {
    if (!["/api/jobs", "/api/state"].includes(url)) return ordinary(url);
    const active = scan?.state === "running";
    const lanes = {...state.jobs, scan, work, revision:scan ? "updated" : "base", feeder_revision:active ? "" : "idle"};
    const data = url === "/api/jobs" ? {...lanes, queue} : {...state, jobs:lanes, queue};
    if (url === "/api/jobs") jobs++;
    else {
      snapshots++;
      if (fail) throw new TypeError("snapshot unavailable");
    }
    if (hold === url) {
      hold = "";
      await new Promise(resolve => { release = resolve; });
    }
    return {ok:true, json:async () => JSON.parse(JSON.stringify(data))};
  };
  try {
    for (const path of ["/api/state", "/api/jobs"]) {
      scan = null;
      hold = path;
      const pending = run(path === "/api/state" ? "tick(true)" : "tick()");
      await new Promise(resolve => setImmediate(resolve));
      assert.ok(release);
      scan = {...pass, number:++pass.number, request_id:"test-pass-" + pass.number};
      run("trackJob(" + JSON.stringify(scan) + ")");
      scan = {...scan, done:1};
      await run("tick()");
      const advanced = run("lanes.scan?.done === 1");
      release();
      release = null;
      await pending;
      result[path] = advanced && run("lanes.scan?.done === 1") && words(getElementById("activity")).includes("Stop");
      await run("tick()");
      scan = {...scan, state:"done", cancellable:false};
      await run("tick()");
    }
    jobs = snapshots = 0;
    scan = {...pass, number:500, request_id:"test-pass-500"};
    run("trackJob(" + JSON.stringify(scan) + ")");
    for (let i = 1; i <= 12; i++) {
      scan = {...scan, done:i};
      if (i === 6) queue = {...queue, waiting:{...queue.waiting, price:7}};
      await run("tick()");
    }
    result.jobs = jobs;
    result.snapshots = snapshots;
    result.latest = run("lanes.scan?.done === 12 && queue.waiting.price === 7");
    result.stop = words(getElementById("activity")).includes("Stop");
    scan = {...scan, quality_review:{token:"review-500", total:10, items:[]}};
    await run("tick()");
    result.decision = words(getElementById("load-actions")).includes("Stop before adding");
    scan = {...scan, quality_review:null, state:"done", cancellable:false, done:20};
    fail = true;
    await run("tick()");
    result.terminal = run("lanes.scan?.state === 'done' && refreshPending");
    fail = false;
    await run("tick()");
    result.recovered = run("!refreshPending && state.jobs.scan?.number === 500 && state.jobs.scan?.state === 'done'");
    result.terminalReads = snapshots - result.snapshots;

    // A pass started elsewhere can be noticed by the jobs poll before a receipt arrives here.
    hold = "/api/state";
    const stale = run("refresh()");
    await new Promise(resolve => setImmediate(resolve));
    scan = {...pass, kind:"calibration", number:501, request_id:"test-pass-501"};
    snapshots = 0;
    await run("tick()");
    release();
    await stale;
    result.calibrationStop = !snapshots && words(getElementById("activity")).includes("Stop");
    scan = {...scan, state:"failed", cancellable:false, message:"Interrupted"};
    await run("tick()");
    result.failed = snapshots === 1 && run("state.jobs.scan?.state === 'failed'");

    // Keep the ordinary background work heartbeat once the feeder is idle.
    scan = null;
    work = {lane:"work", kind:"pipeline", number:502, name:"Work", state:"running", step:"measure", log:[]};
    await run("tick(true)");
    run("ticks = 0");
    snapshots = 0;
    for (let i = 0; i < 5; i++) await run("tick()");
    result.workSnapshots = snapshots;
  } finally {
    page.fetch = ordinary;
    await run("refresh()");
    run("ticks = " + previousTicks);
  }
  return result;
}

// Rebuild fixtures independently of the page, just as Python serializes a bound quote.
function checkGuideTitles(run) {
  const {quoteSHA256, priceUnconfirmed, rawQuote, priceAt, editValue, worth} =
    run("({quoteSHA256,priceUnconfirmed,rawQuote,priceAt,editValue,worth})");
  const sha = data => require("node:crypto").createHash("sha256").update(data).digest("hex");
  assert.equal(quoteSHA256(""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
  assert.equal(quoteSHA256("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  for (const n of [55,56,63,64,65,119,120,128,1024]) assert.equal(quoteSHA256("x".repeat(n)), sha("x".repeat(n)));

  const rungs = ["price_ungraded", ...Array.from({length:10}, (_, i) => "price_psa" + (i + 1))];
  const keys = ["year","brand","card_number","player","card_code","price_product","price_note","price_dearest",...rungs];
  const omission = "the guide's grade 9 price of $3,200.00 is left out, and its PSA 10 price of $4,000.00 with it: " +
    "it is 320 times the ungraded price ($10.00), where a card of this set sells for 5 times in the middle";
  const base = "2 variations of this card are listed. Prices are for the base card";
  const dearest = base + "; the dearest is CASEY SKATER (RED), $20.00 ungraded";
  const title = label => "price guide: CASEY SKATER " + label + " #38 (fixture (lot 8), 2026)";
  function listing(role, label, overrides = {}) {
    const card = {card_id:"owner",year:"1972",brand:"TEST",card_number:"38",player:"CASEY SKATER",
      card_code:"1972-TEST-38-SKATER", unread:false,price_unconfirmed:false,price_product:title(label),
      price_note:"",price_dearest:"",...Object.fromEntries(rungs.map(k => [k,""])),
      price_ungraded:"10.00",price_psa8:"150.00",own_grade:"8",value:"30",worth:"30",...overrides};
    const values = keys.map(k => card[k]);
    card.price_binding = sha(JSON.stringify(values).replace(/[\u007f-\uffff]/g,
      c => "\\u" + c.charCodeAt(0).toString(16).padStart(4,"0")));
    if (role) card.price_authority = {role,fields:["caption-v1",role,card.card_id,card.price_binding,...values]};
    return card;
  }
  function check(card, valid) {
    const before = JSON.stringify(card);
    for (const c of [card, JSON.parse(before)]) {
      assert.equal(priceUnconfirmed(c),!valid);
      assert.equal(rawQuote(c),valid ? 10 : null);
      assert.equal(priceAt(c,8),valid ? 150 : null);
      assert.equal(editValue(c,"price_psa8"),valid ? "150.00" : "");
      assert.equal(editValue(c,"own_grade"),"8");
      assert.equal(worth(c),30);
      assert.equal(JSON.stringify(c),before);
    }
  }

  const one = "single_caption", omit = "single_outlier_omitted", unique = "unique_base";
  const starter = listing(one,"(BOYHOOD PHOTO)");
  assert.equal(starter.price_binding,"95f3622c4d2cf979391ddef1b1a4e82af880dc09075c5d1720701ea43afacf01");
  for (const c of [starter, listing(one,"(ALL STAR ROOKIE) (ROOKIE CARD)"),
      listing(omit,"(IN ACTION)",{price_note:omission}), listing(unique,"(ROOKIE CARD)",{price_note:base}),
      listing(unique,"(ROOKIE CARD)",{price_note:dearest,price_dearest:"20.00"})]) {
    check(c,true);
    for (const key of [...keys,"card_id","price_binding","price_authority","price_unconfirmed","unread"]) {
      const missing = {...c};
      delete missing[key];
      check(missing,false);
    }
    for (const change of [{card_id:"copy"},{price_authority:null},{price_authority:{}},{price_binding:"review"},
        {price_unconfirmed:true},{price_unconfirmed:0},{unread:true},{unread:"false"},{read_warning:0},
        {read_warning:"Check pair"},{price_product:"entered by hand",price_binding:""},
        {price_authority:{role:c.price_authority.role,fields:c.price_authority.fields.slice(1)}}])
      check({...c,...change},false);
    for (const key of rungs) {
      // Changing both copies after a successful render must still fail the original digest.
      const changed = JSON.parse(JSON.stringify(c));
      assert.equal(rawQuote(changed),10);
      changed[key] = changed.price_authority.fields[4 + keys.indexOf(key)] = "9.01";
      check(changed,false);
      check({...c,[key]:Number(c[key])},false);
    }
  }
  const unicode = listing(one,"(HIGHLIGHT)",{player:"JOSÉ PÉREZ",card_code:"1972-TEST-38-PEREZ",
    price_product:"price guide: JOSÉ PÉREZ (HIGHLIGHT) #38 (Liste · 8/9 🏀, 2026)"});
  check(unicode,true);
  for (const wrong of [
      listing(one,"(MVP)"), listing(one,"(ALIAS)"), listing(one,"(PHOTO R. SMITH)"),
      listing(one,"(BOYHOOD PHOTO)",{price_psa3:"1.0"}),listing(one,"(BOYHOOD PHOTO)",{price_psa3:"0.00"}),
      listing(one,"(BOYHOOD PHOTO)",{price_product:title("(BOYHOOD PHOTO)") + " #575"}),
      listing(one,"(BOYHOOD PHOTO)",{price_product:title("(BOYHOOD PHOTO)").replace("#38","#39")}),
      listing(one,"(BOYHOOD PHOTO)",{price_product:title("(BOYHOOD PHOTO)").replace("2026","2026 #575")}),
      listing(one,"(BOYHOOD PHOTO)",{card_code:"1972-TEST-38-OTHER"}),
      listing(omit,"(ROOKIE CARD)",{price_note:omission,price_psa9:"3200.00"}),
      listing(omit,"(ROOKIE CARD)",{price_note:omission,price_psa10:"4000.00"}),
      listing(unique,"(ROOKIE CARD)",{price_note:dearest,price_dearest:"19.00"}),
      listing(unique,"(ROOKIE CARD)",{price_note:base.replace("base card","cheapest")}),
      listing(unique,"(ROOKIE CARD)",{price_note:dearest.replace("(RED)","(PHOTO)"),price_dearest:"20.00"})])
    check(wrong,false);

  for (const n of ["38","U-27","34-164-23"]) {
    const fields = {card_number:n,card_code:"1972-TEST-" + n + "-SKATER",
      price_product:title("(ROOKIE CARD)").replace("#38","#" + n)};
    check(listing(null,"",fields),true);
    check(listing(null,"",{...fields,price_product:"price guide: CASEY SKATER (IN ACTION) #" + n}),true);
    check(listing(null,"",{...fields,price_product:"price guide: CASEY SKATER (IN ACTION) #" + n + " (Catalogue #7)"}),true);
    check(listing(null,"",{...fields,price_note:base}),false);
    if (n !== "38") check(listing(unique,"",{...fields,price_note:base}),false);
  }
  for (const [name,code,number] of [["RICKEY HENDERSON","HENDERSON","574"],["TEAM CARD #1","CARD","544"]]) {
    const guide = {player:name, card_code:"1972-TEST-" + number + "-" + code, card_number:number};
    for (const [suffix,valid] of [["",true],[" (Catalogue #7)",true],[" (fixture (grade 8), 2026)",true],
        [" (credit) #575",false],[" (credit) #575 (source)",false],[" #575",false],[" (credit #575)",false],
        ["/575",false],["A",false],[" (credit) (second)",false],[" (credit",false],[" ( )",false],[" ()",false],[" (credit)\n",false]]) {
      const c = listing(null,"",{...guide,price_product:"price guide: " + name + " #" + number + suffix});
      check(c,valid);
      check({...c,price_binding:""},valid);
    }
  }
}

(async () => {
  if (sample) (await import("../frontend/build.mjs")).checkSources();
  const html = fs.readFileSync(path.join(staticDir, "index.html"), "utf8");
  const scripts = [...html.matchAll(/<script src="\/static\/([^"]+)"/g)].map(match => match[1]);
  if (scripts.length !== 1 || scripts[0] !== "app.js") throw Error("Expected one compiled CardAtlas script");
  for (const script of scripts) {
    try {
      const packed = fs.readFileSync(path.join(staticDir, "compiled", script + ".gz"));
      vm.runInContext(require("node:zlib").gunzipSync(packed).toString("utf8"), page, { filename: script });
    } catch (error) {
      errors.push(`${script}: ${error && error.stack || error}`);
    }
  }
  await settled();
  if (!errors.length) {
    assert.equal(vm.runInContext("loadedFeatures.size", page), 0, "Boot should not request tools");
    const requests = [];
    installFeatures(page, name => requests.push(name) !== 1);
    await assert.rejects(vm.runInContext('ensureFeature("inspection")',page), /Couldn’t open/);
    const ensure = vm.runInContext("ensureFeature",page);
    const first = ensure("inspection");
    assert.equal(ensure("inspection"), first);
    await first;
    assert.deepEqual(requests, ["inspection", "inspection"]);
    const previousHash = page.location.hash;
    let opened = false;
    const enter = vm.runInContext("enterFeature",page);
    const opening = enter("repair", () => { opened = true; });
    page.location.hash = "#another-view";
    await opening;
    assert.equal(opened,false,"Changing tabs cancels a delayed tool opening");
    page.location.hash = previousHash;
    // Direct low-level assertions below need all tool implementations.
    const names = Object.keys(vm.runInContext("featureFiles",page)).filter(n => n !== "guide-worker");
    for (const name of names) await ensure(name);
    assert.equal(requests.length, names.length + 1);
    vm.runInContext("gateCalibration()", page);
  }
  if (sample && !errors.length) {
    const compiled = name => fs.readFileSync(path.join(staticDir, "compiled", name));
    const manifest = JSON.parse(compiled("manifest.json"));
    for (const name of Object.keys(manifest.assets)) {
      const zlib = require("node:zlib");
      assert.ok(zlib.brotliDecompressSync(compiled(name + ".br")).equals(zlib.gunzipSync(compiled(name + ".gz"))));
    }
    const workerOutput = [];
    const worker = vm.createContext({postMessage:message => workerOutput.push(message)});
    const workerScript = require("node:zlib").gunzipSync(compiled("guide-worker.js.gz")).toString();
    vm.runInContext(workerScript, worker);
    const guideBlob = new Blob([JSON.stringify({sets:[{year:"1980",brand:"TOPPS",
      cards:Array.from({length:90},(_,n)=>({number:String(n+1),player:"TEST ATHLETE",ungraded:"1.20"}))}]})]);
    const client = new (vm.runInContext("GuideClient",page))(guideBlob);
    let id=0;
    for (const [query, selected, offset] of [["",null,0],["athlete",null,0],["athlete",null,80],["#80",0,0]]) {
      const payload = {query,selected,offset,id:++id};
      await worker.onmessage({data:id === 1 ? {...payload,data:guideBlob} : payload});
      const actual = workerOutput.shift();
      assert.equal(actual.id, id);
      assert.equal(JSON.stringify(actual.page), JSON.stringify(await client.page(payload)));
      assert.equal(actual.page.rows.length, [1,80,10,1][id-1]);
      if (!actual.page.index) assert.equal("cards" in actual.page.rows[0].set, false);
    }
    client.close();
    await assert.rejects(client.page({query:"",selected:null,offset:0}));
    await worker.onmessage({data:{id:5,data:new Blob(["{"]),query:"",selected:null,offset:0}});
    assert.equal(workerOutput.shift().error, "Could not read the checklists.");
    // Server responses can race optimistic edits, removals and a library change.
    const expand = vm.runInContext("expandCards",page);
    const first = {library:"A",home:{source:{key:"one"}},cards_token:"v1-"+"a".repeat(64),
      cards:[{card_id:"a",detail:{name:"original"}},{card_id:"b"},{card_id:"gone"}]};
    const baseline = expand(first,null);
    first.cards[0].detail.name = "pending";
    const delta = {library:first.library,home:first.home,cards_token:"v1-"+"b".repeat(64),
      cards_delta:{base:first.cards_token,order:["b","a","new"],changed:[{card_id:"new"},{card_id:"b",note:"now"}]}};
    const next = {...delta};
    assert.equal(expand(next,baseline).rows.size,3);
    assert.equal(JSON.stringify(next.cards),JSON.stringify([{card_id:"b",note:"now"},
      {card_id:"a",detail:{name:"original"}},{card_id:"new"}]));
    for (const fields of [{base:"wrong"}, {order:["a","a"]}, {order:["missing"]}, {order:["a"]},
                          {changed:[{card_id:"a"},{card_id:"a"}]}]) {
      assert.throws(()=>expand({...delta,cards_delta:{...delta.cards_delta,...fields}},baseline));
    }
    assert.throws(()=>expand({...delta,library:"B"},baseline));
    assert.throws(()=>expand({...delta,home:{source:{key:"two"}}},baseline));
    assert.equal(expand({cards:[]},baseline),null);
    for (const cards of [undefined, null, {}]) assert.throws(() => expand({cards},baseline), /incomplete/);
  }
  const report = { scripts, shown: shown(), toast: getElementById("toast").textContent, cards: null };
  if (flags.includes("--progress") && !errors.length) {
    report.progress = vm.runInContext("state.progressSamples.map(job => [stepLine(job), progressOf(job)])", page);
    report.blocked = vm.runInContext("blockedSteps(state.queue)", page);
  }
  if (flags.includes("--sides") && !errors.length) {
    getElementById("filter").selectedOptions = [{textContent: "No back scan"}];
    page.tileText = words;
    report.sides = vm.runInContext(`(() => {
      const [both, single, other] = state.cards;
      single.back_file = "";
      const result = {};
      const photos = () => $("grid").querySelectorAll("img").map(img => img.src.split("?")[0]);
      const chip = () => $("filterchips").children.find(button => button.children[0] === "No back");
      showCards("", "", "box01", "scan");
      setDisplayMode("backs");
      result.backs = photos();
      result.count = $("grid").children.length;
      result.empty = tileText($("grid").children[1]).includes("No back scan");
      chip().onclick();
      result.filtered = view.map(c => c.card_id);
      setDisplayMode("grid");
      result.front = photos();
      result.retained = [$("filter").value, $("fbatch").value, chip()["aria-pressed"]];
      showCards("");
      result.restored = [view.length, !chip()];
      const hand = card => cardFan([card]).children[0];
      const singleFace = hand(single);
      result.single = [singleFace.tagName, singleFace.src === imageUrl(single, "front", 480)];
      const backOnly = hand({...single, front_file:"", back_file:"back.jpg"});
      result.backOnly = [backOnly.tagName, backOnly.src.includes("/image/back.jpg?")];
      const isBack = card => hand(card).children[0].src === imageUrl(card, "back", 480);
      hand(both).onclick();
      result.flipped = isBack(both);
      result.other = isBack(other);
      hand(both).onclick();
      result.replaced = isBack({...both, image_revision:"new-scan"});
      hand(both).onclick();
      state.home.source.key = "new-library";
      result.switched = isBack(both);
      return result;
    })()`, page);
  }
  if (flags.includes("--session") && !errors.length) {
    const base = flags[flags.indexOf("--session") + 1];
    if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(base)) throw Error("Expected a loopback test server");
    const assert = require("node:assert/strict");
    const input = getElementById("server-token"), form = getElementById("sign-in-form");
    let cookie = "", prompts = 0;
    form.reset = () => { input.value = ""; };
    getElementById("sign-in").showModal = () => {
      prompts++;
      input.value = "fixture-token";
      queueMicrotask(() => form.onsubmit({preventDefault() {}}));
    };
    page.fetch = async (path, opts = {}) => {
      const headers = { ...opts.headers, Origin: base };
      if (cookie) headers.Cookie = cookie;
      const response = await fetch(base + path, { ...opts, headers, redirect: "error" });
      const session = response.headers.get("set-cookie");
      if (session) cookie = session.split(";")[0];
      return response;
    };
    const run = code => vm.runInContext(code, page);
    const deadline = setTimeout(() => process.exit(1), 7000);
    const library = await run('api("/api/state")');
    assert.equal(input.value, "");
    assert.ok(cookie.startsWith("cards_session="));
    const jobs = await run('api("/api/jobs")');
    assert.ok(jobs.revision);
    const refreshed = await run('api("/api/state")');
    assert.equal(refreshed.cards.length, 3);
    assert.equal(refreshed.jobs.revision, jobs.revision);
    const image = await page.fetch("/image/" + library.cards[0].front_file);
    assert.equal(image.status, 200);
    await image.arrayBuffer();
    assert.equal(prompts, 1);
    cookie = "";
    const retry = await run('api("/api/jobs")');
    report.session = { cards: library.cards.length, prompts, image: image.headers.get("content-type"),
      refreshed: retry.revision === jobs.revision };
    clearTimeout(deadline);
  }
  if (failFirst && !errors.length) {
    report.offline = !getElementById("connection-notice").hidden && getElementById("import").disabled;
    report.retry = getElementById("reconnect").textContent;
    // the page asks again a little later (the last timer that it set): the server answers now
    try { await timers[timers.length - 1](); } catch (error) { errors.push("poll: " + (error && error.stack || error)); }
    await settled();
    report.shownAfter = shown();
    report.reconnected = getElementById("connection-notice").hidden && !getElementById("import").disabled;
  }
  try { report.cards = vm.runInContext("state.cards.length", page); } catch (error) { errors.push(String(error)); }
  if ((testFeeder || flags.some(f => ["--first-card","--rescan","--collection","--protection"].includes(f))) && !errors.length) {
    page.URL = {createObjectURL: file => "blob:" + file.name, revokeObjectURL() {}};
    page.FileReader = class {
      readAsDataURL(file) { this.result = "data:image/jpeg;base64," + file.name; this.onload(); }
    };
  }
  if (flags.some(f => ["--rescan","--workspace"].includes(f)) && !errors.length)
    await discoverFixture([{device:"epsonds:net:pretend", label:"Test Epson", preferred:true}]);
  if (flags.includes("--browse") && !errors.length) {
    report.browse = vm.runInContext(`(() => {
      const result = {};
      const named = {year:"1975", brand:"O-PEE-CHEE", have:41, cards:300,
        doubles:{"58A":2}, unknown:[], missing:[
          {card_number:"58", player:"DAVE FROST"}, {card_number:"#58A", player:"NOLAN RYAN"}]};
      const sets = [{year:"1968",brand:"TCG",have:1,cards:""}, named, {year:"1981",brand:"FLEER",have:38,cards:40}];
      result.order = ["owned", "progress", "year"].map(order => browseSets(sets, "", order)[0].year);
      result.filter = browseSets(sets, "o pee chee 75").map(setTitle);
      showMissing(named);
      $("missing-search").value = "#58a ryan";
      $("missing-search").oninput();
      result.missing = $("missinglist").textContent;
      $("missing-search").value = "#58b";
      $("missing-search").oninput();
      result.noExport = $("missingcopy").disabled && $("missingsave").disabled;
      const lists = [
        {year:"1979", brand:"TOPPS", cards:[{number:"18", player:"BASEBALL PLAYER"}]},
        {year:"1979", brand:"O-PEE-CHEE HOCKEY", cards:[{number:"18", player:"SAME PLAYER", ungraded:"1.99"}]},
        {year:"1979", brand:"TOPPS HOCKEY", cards:[{number:"18", player:"SAME PLAYER", ungraded:"3.25"},
          {number:"180", player:"SAME PLAYER"}]},
        {year:"1980", brand:"TOPPS BASKETBALL", cards:[{number:"34-174-139", player:"THREE PLAYERS"}]},
        {year:"1981", brand:"TOPPS BASKETBALL", cards:[{number:"M67", player:"MIDWEST PLAYER"}]},
        {year:"1981", brand:"TOPPS HOCKEY", cards:[{number:"W67", player:"WEST PLAYER"}]},
        {year:"1981", brand:"TOPPS", cards:[{number:"67W", player:"BASEBALL PLAYER"}]},
        {year:"1981", brand:"O-PEE-CHEE HOCKEY", cards:[{number:"67", player:"HOCKEY PLAYER"}]},
      ];
      const prices = (term, selected) => browseGuide(lists, term, selected).rows.map(r => r.card.ungraded);
      const updates = [
        {year:"1984", brand:"FLEER", cards:[{number:"27", player:"BASE PLAYER"}]},
        {year:"1984", brand:"FLEER UPDATE", cards:[{number:"U-27", player:"UPDATE PLAYER"}]},
        {year:"1997", brand:"COLLECTOR'S CHOICE UPDATE", cards:[{number:"U-1", player:"UPDATE PLAYER"}]},
        {year:"1997", brand:"SPX", cards:[{number:"SPX1", player:"SPX PLAYER"}]},
        {year:"1986", brand:"TOPPS", cards:[{number:"57A", player:"FIRST"}, {number:"57B", player:"SECOND"}]},
        {year:"1986", brand:"FLEER", cards:[{number:"57", player:"BASE"}, {number:"57A", player:"OTHER"}]},
        {year:"1996", brand:"PINNACLE", cards:[{number:"305.3", player:"FIRST"}, {number:"305.6", player:"SECOND"}]},
        {year:"1996", brand:"TOPPS FINEST BASKETBALL", cards:[
          {number:"136A", player:"HORNACEK"}, {number:"136B", player:"LAETTNER"}, {number:"136C", player:"EWING"}]},
      ];
      const ask = {ungraded:"0.20", ask_condition:"NM", psa9:"8.00"};
      result.guide = {
        makers:["TOPPS USFL", "SPX (SPX1-SPX50)", "BE A PLAYER", "BOWMAN'S BEST", "NBA HOOPS"]
          .map(brand => setTitle({year:"", brand})),
        quotes:["ungraded", "psa9", "psa8"].map(grade =>
          guidePrice(ask, grade).children.map(child => typeof child === "string" ? child : child.children[0])),
        decimals:["#305.3", "#305"].map(term => browseGuide(updates, term).rows.map(row => row.card.number)),
        triples:["#136", "#136C", "ewing #136"].map(term => browseGuide(updates, term).rows.map(row => row.card.number)),
        updates:["#27", "#u27", "U-27", "#U1", "#spx1", "#1"].map(term => browseGuide(updates, term).rows.map(row => row.card.number)),
        pairs:["#57", "second #57", "#57b", "#57 #58"].map(term =>
          browseGuide(updates, term).rows.map(row => row.card.number)),
        titles:browseGuide(lists, "1979-80 hockey").rows.map(guideTitle),
        baseball:browseGuide(lists, "baseball").rows.map(guideTitle),
        both:prices("same #18"), issuer:prices("OPC same #18"), one:prices("#18", lists[2]),
        panel:browseGuide(lists, "basketball #34-174-139").rows[0].card.number,
        region:browseGuide(lists, "#m67").rows[0].card.number,
        aliases:["MW67", "#67MW", "hockey #67-W", "#67W", "#W67"].map(term =>
          browseGuide(lists, term).rows.map(row => row.card.number)),
        ambiguous:prices("1981 Topps #67").length, partial:prices("#34").length,
        plain:browseGuide(lists, "1981 hockey #67").rows.map(r => r.set.brand),
      };
      state.cards = Array.from({length:52}, (_, i) => ({...state.cards[0], card_id:"item-" + i,
        batch:"box", card_number:String(i), set_aside:"test", kept_apart:"", duplicate:"", same_as:"",
        load_place:i+1, load_size:52}));
      showCards("");
      result.first = [$("grid").children.length, view.length, $("more").hidden];
      $("more").onclick();
      result.more = [$("grid").children.length, view.length, $("more").hidden];
      showCards("", "#51");
      result.last = view.map(card => card.card_id);
      $("aside").open = false;
      renderAside();
      result.collapsed = [$("asidecount").textContent, $("asidelist").children.length];
      $("aside").open = true;
      $("aside").ontoggle();
      result.preview = $("asidelist").children.filter(row => row.className === "asiderow").length;
      queue = {state:"paused", cards:52, waiting:{grade:52}};
      lanes = {work:null, scan:null};
      renderActivity(true); renderPipeline();
      result.idle = [$("activity").children.length, $("pipeline-status").textContent];
      lanes.work = {state:"failed", number:54, name:"Price", log:[], message:"Try again"};
      renderActivity();
      result.failed = $("activity").children[0].className;
      state.stale_by_batch = {box:9};
      state.stale_measurements = 23;
      $("tbatch").value = "box";
      renderPipeline();
      result.scoped = $("staletext").textContent;
      const original = previewMeasurements;
      previewMeasurements = (scope, opts) => { result.request = {scope,...opts}; };
      $("remeasureall").onclick();
      previewMeasurements = original;
      $("tbatch").value = "other";
      renderPipeline();
      result.noOlder = $("stalenote").hidden;
      return result;
    })()`, page);
    const ordinary = page.fetch;
    report.browse.revalidation = await vm.runInContext(`(async () => {
      const original = state.home, results = [];
      for (const [library, tag, count] of [["one","a",1], ["one","a",1], ["one","b",2], ["two","b",3]]) {
        state.home = {source:{key:library}};
        let sent;
        window.fetch = async (path, opts) => {
          sent = opts.headers["If-None-Match"] || "";
          if (sent === tag) return {status:304, ok:false};
          return {status:200, ok:true, headers:{get:() => tag},
            blob:async () => new Blob([JSON.stringify({sets:Array(count).fill({year:"1980", brand:"Topps", cards:[]})})])};
        };
        $("guide").open = true;
        await openGuide();
        results.push([sent, $("guide-list").children.length, $("guide-search").disabled]);
        $("guide").open = false;
        $("guide").onclose();
      }
      state.home = original;
      return results;
    })()`, page);
    page.fetch = ordinary;
  }
  if (flags.includes("--bulk") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.bulk = {calls:[], legacy:0};
    const ordinary = page.fetch;
    const ids = state.cards.slice(0, 2).map(c => c.card_id);
    const $ = getElementById;
    result.indexed = run(`(() => {
      const first = state.cards[0], id = first.card_id, lookup = centerCards();
      const original = freezeCards([id]);
      const edited = {...first, edit_version:"edited"};
      replaceCard(edited);
      const changed = centerCards() === lookup && lookup.get(id) === edited &&
        freezeCards([id])._versions[id] === "edited" && !sameSelection(original, [id]);
      replaceCard(first);
      return changed && sameSelection(original, [id]);
    })()`);
    page.fetch = async (url, options) => {
      if (options?.method === "DELETE") result.legacy++;
      if (url === "/api/cards/delete") {
        const body = JSON.parse(options.body);
        result.calls.push(body);
        if (result.calls.length === 1) {
          state.cards[1].edit_version = "other device";
          return {ok:false, status:409, json:async () => ({error:"Card changed."})};
        }
        state.cards = state.cards.filter(c => !ids.includes(c.card_id));
        return {ok:true, json:async () => ({deleted:2,activity_id:"batch"})};
      }
      return ordinary(url, options);
    };
    const click = () => run('bulkDelete($("bulk-test"), [...selectedIds])');
    run('state.cards.slice(0,2).forEach(c => selectedIds.add(c.card_id))');
    await click();
    run('state.cards[0].edit_version = "different"');
    await click();
    result.stale = !result.calls.length && $("toast").textContent.includes("selection changed");
    await click();
    await click();
    result.conflict = $("toast").textContent === "Card changed." && run("selectedIds.size") === 2;
    await click();
    await click();
    result.success = run("selectedIds.size") === 0 && result.calls[1]?._versions[ids[1]] === "other device";
    result.removed = ids.every(id => !run("centerCards()").has(id));
    result.verified = result.calls.every(body => body.library_key === state.home.source.key &&
      body.card_ids.length === 2 && ids.every(id => !!body._versions[id]));
    page.fetch = ordinary;
  }
  if (flags.includes("--sync") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.sync = {reads:0,writes:0};
    const ordinary = page.fetch;
    let failRead = false;
    const [first, second] = state.cards;
    const $ = getElementById;
    page.document.querySelector = selector => selector === "main" ? $("main") : null;
    $("detail").querySelector = () => $("detail-body");
    page.fetch = async (url, options) => {
      if (url === "/api/state") {
        result.reads++;
        if (failRead) { failRead = false; throw new TypeError("brief disconnect"); }
      }
      if (url === "/api/triage") {
        const body = JSON.parse(options.body);
        state.cards.find(c => c.card_id === body.card_ids[0]).triage = body.triage;
        result.writes++;
        result.destination = options.headers["X-Card-Library"] === state.home.source.key;
        failRead = true;
        return {ok:true, json:async () => ({changed:1})};
      }
      return ordinary(url, options);
    };
    first.value = "42.00";
    first.triage = "";
    state.jobs.revision = "external";
    await run("tick()");
    await run("tick()");
    result.external = run('state.cards[0].value === "42.00"') && result.reads === 1;
    run('selected = state.cards[0].card_id; detailList = state.cards.map(c => c.card_id); autoNext = true');
    const pressKey = (key, repeat = false) => {
      for (const press of keyHandlers) press({key,repeat,target:page.document.activeElement,preventDefault(){}});
    };
    pressKey("p", true);
    pressKey("7", true);
    result.repeatsBlocked = !result.writes && run("!cardEdits.size && !savingTriage.size");
    const held = run("current()"), originalReview = held.grade_review;
    held.grade_review = {...originalReview, action:"verify"};
    pressKey("8");
    result.gradeBlocked = run("!cardEdits.size") && $("toast").textContent.includes("scan pair");
    held.grade_review = originalReview;
    pressKey("s");
    await settled();
    result.advance = run("selected") === second.card_id;
    result.pending = run('refreshPending && state.cards[0].triage === "submit"') && $("toast").textContent.includes("Refreshing");
    await run("tick()");
    $("filter").selectedOptions = [{textContent:"PSA queue"}];
    run('showCards("submit")');
    result.recovered = run('!refreshPending && view.some(c => c.card_id === state.cards[0].card_id)');
    await run('setTriage(state.cards[0].card_id, "evaluate")');
    result.table = run('refreshPending && state.cards[0].triage === "evaluate" && selected === state.cards[1].card_id');
    await run('tick()');
    const key = state.home.source.key;
    state.home.source.key = "another-library";
    state.jobs.revision = "other-copy";
    await run("tick()");
    result.held = !getElementById("connection-notice").hidden &&
      run('state.home.source.key') === key && run('selected') === second.card_id;
    state.home.source.key = key;
    await run("tick()");
    result.reconnected = getElementById("connection-notice").hidden && run("!disconnected()");
    let releaseDecision, attempts = 0;
    page.fetch = (url, options) => {
      if (url !== "/api/triage") return ordinary(url, options);
      attempts++;
      return new Promise(resolve => { releaseDecision = resolve; });
    };
    run('openDetail(state.cards[0].card_id, state.cards.map(c => c.card_id))');
    const rejected = run('setTriage(selected, "pass", true)');
    await run('setTriage(selected, "submit", true)');
    result.locked = attempts === 1 && $("triagebar").children.every(b => b.disabled);
    releaseDecision({ok:false, status:503, json:async()=>({error:"Save failed"})});
    await rejected;
    result.stayed = run('selected === state.cards[0].card_id && current().triage === "evaluate"') &&
      $("saved").textContent === "Not saved" && $("triagebar").children.every(b => !b.disabled);
    const accepted = run('setTriage(selected, "pass", true)');
    run('step(1); step(-1)');
    first.triage = "pass";
    releaseDecision({ok:true, json:async()=>({changed:1})});
    await accepted;
    result.sameVisit = attempts === 2 && run('selected === state.cards[0].card_id && current().triage === "pass"');
    run('selected = null; showCards("")');
    page.fetch = ordinary;
  }
  if (flags.includes("--cleanup") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.cleanup = {actions:[]}, ordinary = page.fetch;
    for (const name of ["cleanup-dialog","identity-review","repair-dialog"]) {
      const dialog = getElementById(name);
      dialog.showModal = () => { dialog.open = true; };
      dialog.close = () => { dialog.open = false; dialog.onclose(); };
    }
    const [one,two] = state.cards;
    const current = (card,kind) => ({card_id:card.card_id,kind,reason:"Review",scan:{...card,back_rotation:90}});
    const pair = current(one,"pair"), identity = current(two,"identity");
    identity.clue = {year:"1971",brand:"TOPPS",card_number:"54A",player:"N.L. RBI LEADERS"};
    const pass = state.home.cleanup = {active:false,version:"first",remaining:2,total:2,skipped:0,
      counts:{pair:1,identity:1,rescan:0},current:pair};
    const entry = (card,check_pair) => ({card_id:card.card_id,status:"review",version:"edit",check_pair,can_read:true});
    state.identity_queue = {confirmed:0,items:[entry(one,true),entry(two,false)]};
    const fields = {year:"1971",brand:"TOPPS",card_number:"13",player:"DANA REED"};
    page.fetch = async (url,options) => {
      const reply = body => ({ok:true, json:async () => body});
      if (url === "/api/cleanup") {
        const body = JSON.parse(options.body);
        result.actions.push(body);
        if (body.action === "start") Object.assign(pass,{active:true,version:"started"});
        if (body.action === "skip") Object.assign(pass,{skipped:1,remaining:1,version:"skipped",current:identity});
        if (body.action === "revisit") Object.assign(pass,{skipped:0,remaining:1,version:"again",current:pair});
        return reply({cleanup:pass});
      }
      if (url.startsWith("/api/identities?")) {
        const item = state.identity_queue.items.find(i => url.includes(i.card_id));
        return reply({...item,candidates:[],facts:[],fields,warning:item.check_pair?"Check sides.":""});
      }
      if (url === "/api/identities/decide") {
        result.saved = JSON.parse(options.body).card_id;
        state.identity_queue.items.pop();
        Object.assign(pass,{remaining:0,version:"saved",current:null});
        return reply({activity_id:"receipt"});
      }
      return ordinary(url,options);
    };
    await run("refresh()");
    run("openCleanup()");
    const click = title => getElementById("cleanup-actions").children.find(n => n.children[0] === title).onclick();
    await click("Start cleanup");
    await click("Verify identity");
    await run("identityDecision('confirm', idReview.data.fields)");
    result.protected = !result.saved && run("identityItems().length === 1 && idReview.only === idReview.data.card_id");
    run("identityDialog.close()");
    await click("Skip for now");
    run("cleanupDialog.close(); openCleanup()");
    const clue = getElementById("cleanup-body").children.find(node => node.className === "cleanup-clue");
    result.clue = clue?.children[1].children[0];
    await click("Check details");
    await run("identityDecision('confirm', idReview.data.fields)");
    result.returned = run("!identityDialog.open && cleanupDialog.open && !state.home.cleanup.current && !idReview.only");
    await click("Revisit skipped");
    result.revisited = run("state.home.cleanup.current.card_id");
    run("cleanupDialog.close()");
    page.fetch = ordinary;
  }
  if ((flags.includes("--poll-scan") || flags.includes("--loads")) && !errors.length) {
    report.scanPoll = await verifyScanPolling();
    assert.deepEqual(report.scanPoll, {
      "/api/state":true, "/api/jobs":true, jobs:12, snapshots:0, latest:true, stop:true, decision:true,
      terminal:true, recovered:true, terminalReads:2, calibrationStop:true, failed:true, workSnapshots:1,
    });
  }
  if (flags.includes("--loads") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.loads = {};
    const dialog = getElementById("inbox-dialog"), body = getElementById("inbox-body");
    dialog.showModal = () => { dialog.open = true; };
    dialog.close = () => { dialog.open = false; };
    const all = node => typeof node === "object" ? [node,...node.children.flatMap(all)] : [];
    const click = id => all(body).find(b => b.id === id || b.dataset.metric === id).onclick();
    const cardIds = () => all(body).filter(b => b.className === "load-card-title").map(b => b.id.slice(10));
    const counts = () => Object.fromEntries(all(body).filter(b => b.dataset.metric)
      .map(b => [b.dataset.metric,words(b.children[0])]));
    const summary = () => run('openInbox("receipt","twenty")');
    run(`openDetail = (card, ids, face) => { window.opened = [card, ids, face]; };
      selectReviewPanel = () => {};
      inspectArea = mode => window.opened.push(mode);
      openRepairs = id => { window.repaired = id; };`);
    summary();
    result.counts = counts();
    for (const filter of ["backing","inspect","copies","incomplete"]) {
      summary();
      click(filter);
      result[filter] = cardIds();
      if (filter === "backing") result.backingText = words(body);
    }
    click("load-card-card-2");
    result.partialInspection = page.opened;
    run("resumeCenter()");
    await settled();
    result.backingReturn = run("[reviewFlow.page,reviewFlow.scope,reviewFlow.filter]");
    summary();
    click("back-missing");
    result.back = cardIds();
    result.coverage = words(body);
    click("load-back-card-2");
    result.inspection = page.opened;
    run("resumeCenter()");
    await settled();
    result.returnTo = run("[reviewFlow.page,reviewFlow.scope,reviewFlow.filter]");
    summary();
    click("back-unknown");
    click("load-back-card-3");
    result.repair = page.repaired;
    summary();
    click("artifacts");
    result.artifacts = cardIds();
    click("load-flag-front-card-1");
    result.finding = page.opened;
    summary();
    click("protected");
    result.protected = words(body);
    click("load-front-card-4");
    result.protectedPhoto = page.opened;
    run('state.home.loads.find(l => l.id === "twenty").artifact_reviews = {}');
    summary();
    result.unknown = counts().artifacts;
    run('state.home.loads.find(l => l.id === "twenty").artifact_reviews = {"card-1":{front:false}}');
    summary();
    result.clear = counts().artifacts;
    run('openInbox("history")');
    result.history = words(body);
    all(body).find(b => b.children[0] === "Open saved scans").onclick();
    result.recovery = shown();
    run('state.failed_scans = []; state.jobs.scan = {kind:"scan",state:"done",step:"stopped",message:"Review stopped"}; openInbox("history")');
    result.stopped = words(body);
    run('state.jobs.scan = {kind:"calibration",state:"failed",message:"Calibration failed"}; openInbox("history")');
    result.calibration = words(body);
  }
  if (flags.includes("--collection") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.collection = {choices:[], checks:0, uploads:0};
    const all = node => node && typeof node === "object" ? [node, ...node.children.flatMap(all)] : [];
    const control = (name, text) => all(getElementById(name)).find(b => b.tagName === "BUTTON" && b.children[0] === text);
    for (const name of ["repair-dialog", "activity-history", "load-review", "identity-review", "scan-center"]) {
      const dialog = getElementById(name);
      dialog.showModal = () => { dialog.open = true; };
      dialog.close = () => { dialog.open = false; };
    }
    const [first, second, third] = state.cards.map(c => c.card_id);
    const item = (card_id, status, check_pair = false) => ({card_id,status,check_pair});
    state.identity_queue = {items:[item(first,"suggested"),item(second,"review"),item(third,"review",true)]};
    state.scan_repairs = [{card_id:third, kind:"pair", reason:"Check both sides"}];
    Object.assign(state.home.inbox, {items:[{kind:"pair",card_id:third},{kind:"identity",card_id:second}],
      resume_group:"identity", resume_card:second});
    state.home.source.key = "test";
    state.activity = {cursor:2, added:2, edits:1, items:[]};
    run('store("last-visit.test", JSON.stringify({cursor:0,added:0,edits:0}))');
    await run("refresh()");
    result.lastVisit = run('visits.get("last-visit.test")');
    run('store(identityKey(), state.cards[1].card_id)');
    await run("openIdentities()");
    result.resume = run('[identityItems().find(i => i.card_id === idReview.card).status, idReview.card]');
    run("identityDialog.close()");
    const featured = () => all(getElementById("home-content")).find(node => node.className === "cover-scan")?.src;
    result.bookmark = featured() === run('imageUrl(state.cards[1],"front",480)');
    result.filtered = run('["review", "pairs"].map(filter => {idReview.filter=filter;return identityItems().map(i=>i.card_id)})');
    state.rescan_session = {current:{card_id:first, message:"Scan", phase:"scan"}, done:0, total:3,
      accepted:0, aside:0, skipped:0};
    state.activity.edits++;
    await run("refresh()");
    result.sameSession = run('visits.get("last-visit.test")');
    result.rescanPhoto = featured() === run('imageUrl(state.cards[0],"front",480)');
    control("home-content", "Resume rescan").onclick();
    result.session = run("centerState.page");
    run("centerDialog.close()");
    // A second look creates one more capture while the count of originals stays unchanged.
    run('visits.delete("last-visit.test")');
    state.activity.cursor++;
    state.activity.added++;
    await run("refresh()");
    result.rescanVisit = words(all(getElementById("home-content")).find(node => node.className === "visit-changes"));
    state.home.source.key = "new";
    await run("refresh()");
    result.newSource = run('visits.get("last-visit.new")');
    result.newPosition = run('lastIdentity()');
    const reply = json => ({ok:true, json:async () => json});
    const standard = page.fetch;
    const issue = {code:"blur", side:"back", title:"Soft detail", advice:"Hold steady."};
    const flagged = [{index:1,issues:[issue]}];
    const entry = {card_id:first,version:"v",front_rotation:0,back_rotation:0,place:1,total:3,
      front_file:"current.jpg",back_file:"new-back.jpg",image_revision:"v2"};
    result.currentFaces = run('repairImages(' + JSON.stringify(entry) + ').back_file === "new-back.jpg"');
    const neighbor = {...entry,card_id:second,version:"w",place:2};
    let previewCards = [entry];
    page.fetch = async (url, options) => {
      const body = options?.body && JSON.parse(options.body);
      if (url.startsWith("/api/repairs?")) return reply({card:entry,neighbors:[neighbor],issues:[issue],can_dismiss:true});
      if (url === "/api/repairs/dismiss") {
        result.dismissedQuality = body.version === "v" && body.card_id === first && !body.photo && !body.other_id;
        return reply({card_ids:[first],activity_id:"checked",reviewed:true,manual:[],needs_read:[]});
      }
      if (url === "/api/repairs/preview") {
        result.preview = body.version === "v" && body.other_version === "w" && body.side === "back";
        return reply({preview:"verified-preview", checks:previewCards.map(c => ({...c,issues:[]}))});
      }
      if (url === "/api/repairs/apply") {
        result.manualCheck &&= body.verified && body.preview === "verified-preview";
        return reply({card_ids:[first,second],activity_id:"receipt",manual:[],needs_read:[]});
      }
      if (url === "/api/activity/undo") {
        if (body.id === "checked") result.reminderRestored = true;
        else result.undo = body.id === "receipt";
        return reply({card_id:first});
      }
      if (url === "/api/capture/decision") { result.choices.push(body); return reply({accepted:true}); }
      if (url === "/api/capture/check") { result.checks++; return reply({items:flagged}); }
      if (url === "/api/upload") {
        result.uploads++;
        result.replaced = body.check_before_add && body.cards[0].front.endsWith("front");
        return reply({already_added:true,upload_id:body.upload_id});
      }
      return standard(url,options);
    };
    await run("openRepairs(state.cards[0].card_id)");
    await control("repair-body","Exchange backs").onclick();
    assert.match(words(getElementById("repair-body")), /scan check is missing/);
    assert.equal(all(getElementById("repair-body")).some(n => n.type === "checkbox"), false);
    previewCards = [entry, neighbor];
    await control("repair-body","Back to scans").onclick();
    await control("repair-body","Exchange backs").onclick();
    const button = control("repair-body","Exchange backs");
    result.manualCheck = button.disabled;
    const check = all(getElementById("repair-body")).find(n => n.tagName === "INPUT");
    result.manualCheck &&= !check.disabled;
    check.checked = true;
    check.onchange();
    result.manualCheck &&= !button.disabled;
    await button.onclick();
    await control("repair-body","Undo repair").onclick();
    await control("repair-body","Dismiss quality reminder").onclick();
    await control("repair-body","Undo dismissal").onclick();
    getElementById("repair-dialog").close();
    const review = {token:"one",total:1,items:flagged};
    run("adopt(" + JSON.stringify({scan:{number:1,state:"running",kind:"scan",step:"review",
      done:1,total:1,log:[],quality_review:review}}) + ")");
    result.paused = getElementById("load-review").open;
    const warning = words(getElementById("load-body"));
    assert.match(warning, /Saved scans/);
    assert.match(warning, /Do not reload/);
    assert.doesNotMatch(warning, /saved for retry/i);
    getElementById("load-close").onclick();
    run("watchLoadCheck(lanes.scan)");
    result.paused &&= !getElementById("load-review").open;
    run("showLoadCheck(lanes.scan.quality_review)");
    await control("load-actions","Add 1 card").onclick();
    run('adopt({}); chooseSource("photos"); addFronts([{type:"image/jpeg",size:200,name:"front"}])');
    await getElementById("upload").onclick();
    assert.equal(result.checks, 0);
    assert.equal(result.uploads, 0);
    chooseLoosePaper();
    await getElementById("upload").onclick();
    result.flagged = !getElementById("photo-checks").hidden && !result.uploads && getElementById("upload").textContent === "Add anyway";
    await getElementById("upload").onclick();
    result.reset = run('!photos.length && !photoApproval && $("photo-checks").hidden');
  }
  if (flags.includes("--first-card") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const box = getElementById("batch"), error = getElementById("box-error"), posts = [];
    const first = report.first = {source: run("addSource"), box: box.value, posts};
    getElementById("source-feeder").onclick();
    first.feederDisabled = getElementById("scan").disabled;
    getElementById("source-photos").onclick();
    run('addFronts(["front", "back"].map(name => ({type:"image/jpeg", size:300, name})))');
    first.separate = run("photos.length");
    getElementById("pair-photos").onclick();
    first.paired = run("photos.length");
    box.value = "1981 Fleer";
    await getElementById("upload").onclick();
    first.invalid = !error.hidden;
    error.children[1].onclick();
    first.fixed = box.value;
    chooseLoosePaper();
    const ordinaryFetch = page.fetch;
    page.fetch = async (url, options) => {
      if (url !== "/api/upload") return ordinaryFetch(url, options);
      const body = JSON.parse(options.body);
      posts.push(body);
      if (posts.length === 1) throw new TypeError("lost response");
      return {ok: true, json: async () => ({already_added: true, upload_id: body.upload_id})};
    };
    await getElementById("upload").onclick();
    first.afterFailure = run("photos.length");
    await getElementById("upload").onclick();
    first.afterRetry = run("photos.length");
    run('renderPipeline(); showTab("tools")');
    first.emptyTools = getElementById("pipeline-steps").hidden && !getElementById("tool-add").hidden;
    getElementById("tool-add").onclick();
    first.addFromTools = shown();
  }
  if (flags.includes("--library") && !errors.length) {
    getElementById("filter").selectedOptions = [{textContent: "Needs attention"}];
    report.library = vm.runInContext(`(() => {
      const [a, b, c] = state.cards;
      Object.assign(a, {card_number: "58", player: "RYAN", needs_look: true, same_as: "earlier", duplicate: ""});
      Object.assign(b, {card_number: "558", player: "RYAN", needs_look: true});
      Object.assign(c, {card_number: "#58A", player: "JONES", needs_look: false});
      const find = (search, filter = "") => {
        showCards(filter, search);
        return view.map(card => card.card_id);
      };
      const found = {number: find("Ryan #58"), suffix: find("#58a"), partial: find("58"),
        attention: find("", "attention"), unpriced: !valued(a), zero: valued({value:"0.00"})};
      const set = {year:"1975", brand:"O-PEE-CHEE", name:"OPC"};
      Object.assign(a, {year:"1975", brand:set.brand, card_number:"#58A"});
      Object.assign(b, {year:"1975", brand:"O Pee Chee", card_number:"58a", duplicate:"copy"});
      Object.assign(c, {year:"1975", brand:set.brand, card_number:"58A", duplicate:"rescan"});
      showCards("", "", "", undefined, set);
      found.copies = view.map(card => card.card_id);
      showCards("", "", "", undefined, {...set, numbers:new Set(["58A"])});
      found.doubled = view.map(card => card.card_id);
      return found;
    })()`, page);
    const standard = page.fetch;
    const prices = report.library.priceRequests = [];
    page.fetch = async (url, options) => {
      prices.push([url, JSON.parse(options.body)]);
      return {ok:true, json:async () => ({})};
    };
    getElementById("tbatch").value = "A";
    await getElementById("pricesall").onclick();
    getElementById("tbatch").value = "B";
    await getElementById("pricesall").onclick();
    await getElementById("pricesall").onclick();
    getElementById("tbatch").value = "A";
    await getElementById("prices").onclick();
    page.fetch = standard;
  }
  if (flags.includes("--desk") && !errors.length) {
    page.deskText = words;
    report.desk = vm.runInContext(`(() => {
      const card = state.cards[0], result = {};
      selected = card.card_id;
      const factor = {area:"corners", name:"Condition", side:"back", binding:true, limit:8};
      card.grade_review = {action:"inspect", front_corners:4, back_corners:0, dpi:600,
        explanation:{factors:[factor]}};
      card.corner_wear = "0.25";
      const faces = () => $("sides").children.map(node => node.dataset.face);
      showBoth = true;
      renderInspection(card);
      const first = $("sides").children[0];
      result.coverage = [cornerCoverage(card), cornerCoverage({}), cornerCoverage({grade_review:{back_corners:0}})];
      result.front = [faces(), $("loupe-title").textContent, $("loupe-meta").textContent];
      result.limiting = inspectionTarget(card, "corners", "front");
      result.locations = [limitingTip(card)];
      factor.corner = "tr";
      result.locations.push(limitingTip(card));
      result.tipLabels = [
        tipCoverage({side:"front",corners_seen:2,dpi:300},4,true),
        tipCoverage({side:"back",corners_seen:0,dpi:300},0,false)
      ];
      setLoupeSide("back");
      result.back = [faces(), first === $("sides").children[0], $("loupe-title").textContent,
        $("loupe-meta").textContent, $("loupe-grid").querySelectorAll("img").every(
          (img,i) => img.src === cornerUrl(card,"back",CORNERS[i][0]))];
      result.surface = inspectionTarget(card, "surface", "back").side;
      showBoth = false;
      renderInspection(card);
      result.single = faces();
      card.miscut = "review";
      setStageMode("centering");
      result.miscut = [stageMode, inspectionTarget(card, "corners", "front").limit];
      result.locations.push(limitingTip(card));
      card.miscut = "";
      card.review_summary = {source:"owner", grade:9, comparison:{grade:9, raw:12300, fee:2500}};
      card.ai_grade = "7";
      renderCardReview(card);
      result.staleOwner = deskText($("review-summary"));
      card.own_grade = "9";
      renderCardReview(card);
      result.owner = deskText($("review-summary"));
      result.measured = deskText($("condition-overview"));
      factor.side = "";
      card.grade_review.dpi = null;
      renderCardReview(card);
      result.unknown = deskText($("condition-overview"));
      factor.side = "back";
      card.grade_review.action = "verify";
      renderCardReview(card);
      result.held = [deskText($("review-summary")), inspectionTarget(card,"corners","front").limit];
      result.locations.push(limitingTip(card));
      card.grade_review.action = "inspect";
      const back = card.back_file;
      card.back_file = "";
      renderInspection(card);
      result.missing = [faces(), inspectionTarget(card, "corners", "front").available, gradeFactor(card,factor).tagName];
      result.locations.push(limitingTip(card));
      card.front_file = "";
      card.back_file = back;
      renderInspection(card);
      setStageMode("centering");
      result.backOnly = [faces(), stageMode, inspectionTarget(card,"surface","back").available];
      card.back_file = "";
      renderInspection(card);
      setStageMode("boundary");
      result.empty = [deskText($("sides")), $("scan-tools").children.length, $("loupe-panel").hidden,
        $("loupe-grid").children.length, stageMode];
      return result;
    })()`, page);
  }
  if (flags.includes("--protection") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.protection = {posts: []};
    page.document.querySelector = selector => selector === "main" ? getElementById("main") : null;
    const ordinary = page.fetch;
    page.fetch = async (url, options) => {
      if (!["/api/import/v1", "/api/upload/v1"].includes(url)) return ordinary(url, options);
      const body = JSON.parse(options.body);
      result.posts.push({url, protected: body.protected, second: body.second_look});
      return {ok: true, json: async () => ({already_added: true, upload_id: body.upload_id})};
    };
    getElementById("filter").selectedOptions = [{textContent: "Protected cards"}];
    run('showCards("protected")');
    result.tiles = getElementById("grid").children.length;
    run('openDetail(state.cards[0].card_id)');
    result.summary = words(getElementById("review-summary"));
    result.paused = run('["grade-details","remeasure","ai-panel"].every(id => $(id).hidden) && $("rescan-card").disabled');
    result.correction = getElementById("change-protection").textContent;
    run('openDetail(state.cards[1].card_id)');
    result.loose = run('!$("remeasure").hidden && !$("rescan-card").disabled');
    run('showTab("scan"); chooseSource("photos"); $("batch").value = "box01"; $("protected-input").checked = true;' +
        ' addFronts([{type:"image/jpeg", size:300, name:"front"}]); gateIntake();' +
        ' state.reader = {reachable:true}; state.grader = {reachable:false}; $("auto").checked = true; renderProcessing()');
    result.auto = getElementById("auto-label").textContent;
    result.graderIgnored = getElementById("readerline").hidden;
    result.held = getElementById("photo-second").disabled && !getElementById("protected-choice").hidden;
    await run('addCards("photos")');
    result.reset = !getElementById("protected-input").checked;
    run('chooseSource("folder"); $("folder").value = "/mock"; $("protected-input").checked = true; gateIntake()');
    await run('addCards("folder")');
    run('chooseSource("feeder")');
    result.hidden = getElementById("protected-choice").hidden && !run('protectedImport()');
    result.regularAuto = getElementById("auto-label").textContent;
    page.fetch = ordinary;
    if (sample && flags.includes("--rescan")) {
      // A protected folder persists across tabs, even after a successful
      // import. Use the actual Clear control before a separate loose scan.
      assert.equal(run("protectedDraft()"), "folder");
      assert.ok(getElementById("scan").disabled);
      run('chooseSource("folder")');
      getElementById("clear-folder").onclick();
      assert.equal(run("protectedDraft()"), "");
      run('chooseSource("feeder")');
    }
  }
  if (flags.includes("--review") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.review = {posts: []};
    const previousFetch = page.fetch, previousImage = page.Image;
    run("selected = state.cards[0].card_id");
    run('renderCardReview({...current(), review_summary: {source:"scan",grade:7,reason:"Check the corners."}})');
    result.limit = words(getElementById("review-summary"));
    run('renderCardReview({...current(), review_summary: {source:"ai",grade:8,interval:{low:7,high:9,share:.86}}})');
    result.estimate = words(getElementById("review-summary"));
    run('renderAiPanel({...current(), grade_review:{action:"optional"}, ai_grade:"8", ai_expected:"8.07", ai_prob_map:null})');
    result.archive = words(getElementById("ai-panel"));
    run(`renderCardReview({...current(), price_product:"entered by hand", ai_grade:"4", price_ungraded:"4.25", price_psa4:"12.00",
      review_summary: {source:"ai",grade:4, recommendation:"Keep raw",
        comparison:{grade:4,raw:425,price:1200,fee:2500,net:-1300,gain:-1725,break_even:2925}}})`);
    result.comparison = words(getElementById("price-summary"));
    result.quickPrice = words(getElementById("value-preview"));
    run(`renderCardReview({...current(), price_product:"entered by hand", price_ungraded:"4.25", review_summary: {source:"scan",grade:8,
        comparison:{grade:null,raw:425,fee:2500,break_even:2925}}})`);
    result.unpriced = words(getElementById("price-summary"));
    result.marks = run('borderShare({border_marks:"0.13"})');
    run('renderGradeReview(current())');
    result.evidence = words(getElementById("grade-review"));
    result.coverage = run('findingComparison({scan_grade:"9",grade_review:{action:"measure",front_corners:2,back_corners:4}}, {side:"front",ceiling:9,corners_seen:3})');
    result.sameBack = run('findingComparison({scan_grade:"9",grade_review:{front_corners:2,back_corners:4}}, {side:"back",ceiling:9,corners_seen:4})');
    // Replace the binding inside the VM. Assigning to the host object alone leaves Bun's binding unchanged.
    result.areas = run(`(() => {
      const inspect = inspectArea, areas = [];
      try {
        inspectArea = (...args) => areas.push(args);
        gradeFactor({front_file:"f"},{name:"Front centering",area:"centering",limit:6,binding:true}).onclick();
        gradeFactor({front_file:"f",back_file:"b"},{name:"Condition",area:"corners",side:"back",limit:8}).onclick();
        return areas;
      } finally { inspectArea = inspect; }
    })()`);
    run(`renderCardReview({...current(),grade_review:{action:"verify",advice:"Compare both faces"}});
      renderAiPanel({...current(),ai_grade:"",grade_review:{action:"verify"}})`);
    result.verify = words(getElementById("condition-overview"));
    result.hiddenAI = getElementById("ai-panel").hidden;
    run('renderGradeReview({...current(),grade_review:{...current().grade_review,explanation:null,limiter:"Legacy limit"}})');
    result.legacy = words(getElementById("grade-review"));
    const quoteExample = {review_summary:{source:"ai",grade:9}, scan_grade:"8", price_ungraded:"0.99",
      ladder:[{grade:"8",price:"15.00",net:"-10.99",mark:"judged"},
              {grade:"9",price:"",net:"",mark:""},
              {grade:"10",price:"179.99",net:"154.00",mark:"long"}]};
    const ladder = run("renderLadder");
    ladder(quoteExample);
    const rungs = getElementById("ladder-panel").children[1].children;
    result.quotes = rungs.map(words);
    result.aboveHighlighted = rungs[2].children.some(node =>
      typeof node === "object" && /(?:rung-bar|rung-net pos)/.test(node.className));
    ladder({...quoteExample, scan_grade:"10"});
    result.possible = words(getElementById("ladder-panel").children[1].children[2]);
    const scan = {side:"front", width:400, height:600, ceiling:6, image_sha256:"d".repeat(64), revision:"", decisions:{},
      findings:[{id:"a".repeat(24), category:"corners", point:[20,30], path:[], title:"Top left", limited:true}]};
    page.Image = class { naturalWidth=400; naturalHeight=600; async decode() {} };
    const wrapper = element("scan-wrap");
    page.figure = element("figure", {querySelector: () => wrapper});
    let release;
    const delay = new Promise(resolve => { release = resolve; });
    page.fetch = async (url, options) => {
      if (url.endsWith("side=back")) await delay;
      if (options.method === "POST") {
        const body = JSON.parse(options.body);
        result.posts.push(body);
        return {ok:true, json:async () => ({revision:"saved", decisions:body.decision ? {[body.finding_id]:body.decision} : {}})};
      }
      return {ok:true, json:async () => ({...scan, side:url.split("side=")[1]})};
    };
    const old = run('loadFindings(current(), "back", figure)');
    await run('loadFindings({...current(), scan_grade:"8", grade_review:{action:"measure"}}, "front", figure)');
    release();
    await old;
    result.side = run('activeEvidence.report.side');
    result.photo = wrapper.children[0].src;
    run('openFinding(activeEvidence, 0)');
    const saving = run('saveFinding(activeEvidence, "print")');
    result.saving = getElementById("finding-close").disabled;
    getElementById("finding-detail").oncancel({preventDefault() { result.stayed = true; }});
    await saving;
    result.canClose = !getElementById("finding-close").disabled;
    result.saved = words(getElementById("findings-panel"));
    await run('saveFinding(activeEvidence, "")');
    result.cleared = words(getElementById("findings-panel"));
    run('resetCardReview()');
    result.closed = getElementById("findings-panel").hidden && run('activeEvidence === null');
    // A newer scan can have the same dimensions. Stop before decoding a changed image or the wrong face.
    let inspected = 0, decoded = 0;
    getElementById("wb-canvas").getContext = () => ({});
    page.Image = class { async decode() { decoded++; } };
    for (const changed of [{...scan,side:"back"}, {...scan,image_sha256:"a".repeat(64)}]) {
      page.fetch = async () => { inspected++; return {ok:true, json:async () => changed}; };
      await run("showWorkbench")(run("current()"),run('boundaryCacheKey(current(),"front")'),scan,true);
      assert.equal(getElementById("open-workbench").disabled, false);
      assert.equal(!!getElementById("boundary-workbench").open, false);
    }
    assert.deepEqual([inspected, decoded], [2, 0]);
    page.fetch = previousFetch;
    page.Image = previousImage;
  }
  if (flags.includes("--rescan") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.rescan = {photos:[]};
    const ordinaryFetch = page.fetch;
    page.document.querySelector = selector => selector === "main" ? getElementById("main") : null;
    page.fetch = async (url, options) => {
      if (url === "/api/upload") {
        const body = JSON.parse(options.body);
        result.photos.push(body);
        if (result.photos.length === 1) throw new TypeError("lost response");
        return {ok:true, json:async () => ({already_added:true, upload_id:body.upload_id})};
      }
      if (url === "/api/import") {
        result.folder = JSON.parse(options.body);
        return {ok:true, json:async () => ({already_added:true})};
      }
      if (url !== "/api/scan/v1") return ordinaryFetch(url, options);
      if (!result.firstAttempt) result.firstAttempt = feedSettings(url, options);
      else result.request = feedSettings(url, options);
      const number = result.request ? 8 : 7;
      return {ok:true, json:async () => ({lane:"scan", kind:"scan", request_id:feedRequests.at(-1).body.request_id,
        number, state:"running", name:"Scan", log:[]})};
    };
    const setup = source => run('selected = state.cards[0].card_id; prepareRescan("' + source + '")');
    const options = () => run('[$("resolution").value, $("single").checked, $("second").checked, $("photo-second").checked]');
    run('store("resolution", "300"); $("resolution").value = "300"; $("single").checked = true');
    setup("feeder");
    result.prepared = options();
    result.locked = run('[$("resolution").disabled, $("single").disabled, $("closerscan").disabled]');
    await getElementById("scan").onclick();
    await confirmFeed();
    result.waiting = options();
    state.jobs.scan = {lane:"scan", kind:"scan", number:7, request_id:feedRequests.at(-1).body.request_id,
      state:"failed", name:"Scan", log:[], message:"Feeder empty"};
    run("adopt(" + JSON.stringify(state.jobs) + ")");
    result.afterFailure = options();
    await getElementById("feed-inspect").onclick();
    getElementById("inbox-dialog").close();
    acknowledgeFeed();
    await getElementById("scan").onclick();
    await confirmFeed();
    run("adopt(" + JSON.stringify({scan:{lane:"scan", kind:"scan", number:8, request_id:feedRequests.at(-1).body.request_id,
      state:"done", name:"Scan", log:[], card_ids:["new"]}}) + ")");
    result.afterRecovery = options();
    result.saved = kept["cards.resolution"];
    result.afterScan = options();
    setup("feeder");
    run('chooseSource("folder")');
    result.afterSwitch = options();
    setup("photos");
    result.photo = options();
    run('$("batch").value = "another-box"; validateBox()');
    result.afterBox = options();
    result.controlsRestored = run('!$("single").disabled && !$("resolution").disabled');
    result.promptHidden = getElementById("photo-rescan").hidden;
    setup("folder");
    getElementById("folder").value = "/sample";
    chooseLoosePaper();
    await getElementById("import").onclick();
    setup("photos");
    run('addFronts(["front", "back"].map(name => ({type:"image/jpeg", size:300, name})))');
    await getElementById("upload").onclick();
    result.extraBlocked = !result.photos.length && !getElementById("add-error").hidden;
    getElementById("pair-photos").onclick();
    chooseLoosePaper();
    await getElementById("upload").onclick();
    result.retryTarget = run("preparedRescan.id");
    await getElementById("upload").onclick();
    result.completed = run("preparedRescan === null && photos.length === 0");
  }
  if (flags.includes("--center") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const dialog = getElementById("scan-center");
    dialog.showModal = () => { dialog.open = true; };
    dialog.close = () => { dialog.open = false; };
    const result = report.center = {}, ordinaryFetch = page.fetch;
    const card = state.cards[0], cardID = card.card_id;
    page.fetch = async (url, options) => {
      if (url.endsWith("/boundary?side=front")) {
        result.measurements = (result.measurements ?? 0) + 1;
        const tip = {point:[11,7], wear_mm:.27};
        const clipped = {point:null, reason:"leading_edge", wear_mm:null};
        return {ok:true, json:async () => ({side:"front",corners_seen:2,
          corners:{tl:tip,tr:tip,bl:clipped,br:clipped}})};
      }
      if (url.startsWith("/api/rescans/alignment?")) {
        if (url.includes("card_id=conflict&")) return {ok:true, json:async () => ({half_turn:[],print_conflict:["back"]})};
        if (url.includes("card_id=swapped&")) return {ok:true, json:async () => ({half_turn:[],unaligned:["front"]})};
        result.alignment = url;
        return {ok:true, json:async () => ({half_turn:["front"]})};
      }
      if (url === "/api/storage/pull") {
        result.sharedPull = JSON.parse(options.body);
        state.rescan_center[0].pulled = true;
        state.home.storage.pulls[0].state = "pulled";
        return {ok:true, json:async () => ({card_id:cardID,activity_id:"picked"})};
      }
      if (url === "/api/rescans/pull") {
        result.pull = JSON.parse(options.body);
        return {ok:true, json:async () => result.pull};
      }
      if (url === "/api/measurements/preview") {
        result.preview = JSON.parse(options.body);
        return {ok:true, json:async () => ({lane:"work", number:37, state:"running", kind:"preview",
          started_at:"2026-12-28T02:07:18", log:[], done:0})};
      }
      if (url === "/api/measurements?run_id=older") {
        return {ok:true, json:async () => ({id:"older", label:"Older", created:card.scanned_at, protected:1,
          changes:[{card_id:cardID, old:6, new:9, reason:"Missing back corner", state:"protected", level:"low"}]})};
      }
      return ordinaryFetch(url, options);
    };
    // Older servers have no shared pull list. Their controls still use the capture stamp.
    run('if(state.home) delete state.home.storage; state.rescan_center = [{kind:"capture", card_id:state.cards[0].card_id, priority:1, pulled:false, locations:[], reason:"Check the cut"}];openCenter()');
    await run('togglePulled(centerRows()[0], state.cards[0], {})');
    result.pulled = run('centerRows()[0].pulled');
    if (state.home?.storage) {
      const second = {...card,card_id:"moved",location:{binder:"Book",container:"binder:Book",title:"Book · Slot 1"}};
      state.cards.push(second);
      card.location = {binder:"Book",container:"binder:Book",title:"Book · Slot 2"};
      const entry = id => ({kind:"capture",card_id:id,priority:1,pulled:false,locations:[],reason:"Check the cut"});
      state.rescan_center = [entry(cardID),entry(second.card_id)];
      state.home.storage = {containers:[{name:"Book",kind:"binder",id:"binder:Book",card_ids:["moved",cardID]}],
        pulls:[{card_id:cardID,kinds:["rescan","review"],state:"waiting",version:"current"},
          {card_id:"moved",kinds:["rescan"],state:"returned",version:"previous"}],copies:[]};
      await run("refresh()");
      run('centerState.order="box"; centerState.box="binder:Book"; openCenter()');
      const physical = content(getElementById("pull-list"));
      result.inOrder = physical.includes("Slot 1") && physical.indexOf("Slot 1") < physical.indexOf("Slot 2");
      run('centerState.filter="left"; drawPullList()');
      result.waiting = content(getElementById("pull-list"));
      await run('togglePulled(centerRows()[0], state.cards[0], {}, state.home.storage.pulls[0])');
      result.synced = run('centerRows()[0].pulled && state.home.storage.pulls[0].state === "pulled"');
    }
    result.faces = run(`["front", "back"].map(side => pairSummary({
      scan_grade:"7", corners_seen:"2", back_corners_seen:"0"
    },side))`);
    await run('showPair({...state.cards[0], card_id:"again", same_as:state.cards[0].card_id, duplicate:"rescan"})');
    const pair = getElementById("center-content");
    result.turn = content(pair).includes("Reset right image");
    const controls = pair.children.find(node => node.className === "pair-controls");
    const region = controls.children.find(node => node.tagName === "SELECT");
    region.value = "tl";
    region.onchange();
    const sources = node => !node?.children ? [] : node.tagName === "IMG" ? [node.src] : node.children.flatMap(sources);
    result.corners = sources(pair);
    const reading = () => pair.children.find(n => n.className === "pair-measurements")
      .children[0].children[1].children[0].children.slice(1).map(cell => cell.textContent);
    await settled();
    result.beforeTurn = reading();
    controls.children.find(node => node.tagName === "BUTTON").onclick();
    result.reset = sources(pair);
    await settled();
    result.afterTurn = reading();
    const originalSnapshot = run("state");
    const compareTarget = {...card,card_code:"verified",edit_version:"target",same_as:"",duplicate:"",second_look:"",
      front_file:"shown.jpg",back_file:"shown-back.jpg",grade_review:{action:"rescan"},protection:"",rescan_blocked:""};
    const companion = {...compareTarget,card_id:"another",edit_version:"another-v1"};
    const checkPair = async (id,options={}) => {
      const scan = {...compareTarget,card_id:id,edit_version:"scan",same_as:companion.card_id,
        front_file:"new.jpg",back_file:"new-back.jpg",second_look:"review"};
      page.shownPair = {...originalSnapshot,cards:[compareTarget,companion,scan],
        rescan_center:[{kind:"match",card_id:id,target_id:cardID,candidates:[cardID],...options}]};
      await run("state=shownPair;showPair(state.cards.at(-1))");
    };
    await checkPair("conflict");
    const pairButton = label => pair.children.find(n => n.className === "center-actions").children
      .find(n => n.tagName === "BUTTON" && content(n).trim() === label);
    assert.match(content(pair), /Printed details disagree on the back/);
    assert.match(content(pair), /Check both faces before grading the new card/);
    assert.equal(pairButton("Confirm same copy").disabled, true);
    assert.ok(!pairButton("Keep separate").disabled);
    await checkPair("swapped");
    assert.match(content(pair), /artwork does not align on the front/);
    assert.equal(pairButton("Confirm same copy").disabled, true);
    await checkPair("again");
    assert.doesNotMatch(content(pair), /Printed details disagree/);
    assert.doesNotMatch(content(pair), /artwork does not align/);
    const pairHost = () => pair.children.find(n => n.className === "match-pair");
    const control = () => pair.children.find(n => n.className === "pair-controls");
    const changeFace = index => control().children.find(n=>n.className==="center-actions").children[index].onclick();
    assert.ok(pairButton("Confirm same copy").disabled);
    finishComparison(pairHost());
    assert.ok(pairButton("Confirm same copy").disabled);
    changeFace(1);
    finishComparison(pairHost(),1);
    assert.ok(pairButton("Confirm same copy").disabled);
    changeFace(1);
    finishComparison(pairHost());
    assert.ok(!pairButton("Confirm same copy").disabled);
    pairButton("Confirm same copy").onclick();
    assert.ok(pairButton("Confirm rescan"));
    for (const [key,repeat,expected] of [["Enter",true,true],[" ",true,true],["Enter",false,false],["Tab",true,false]]) {
      let stopped = false;
      pairButton("Confirm rescan").onkeydown({key,repeat,preventDefault:() => { stopped = true; }});
      assert.equal(stopped,expected);
    }
    changeFace(0);
    finishComparison(pairHost());
    assert.ok(!pairButton("Confirm rescan"));
    // An invalidated target may neither enter the available options nor pick a replacement.
    await checkPair("again",{target_id:companion.card_id});
    const picker = () => control().children.find(n=>n.ariaLabel==="Original copy");
    assert.equal(picker().value,"");
    assert.ok(!picker().children.some(c=>c.value===companion.card_id));
    assert.ok(pairButton("Confirm same copy").disabled);
    await checkPair("again",{candidates:[companion.card_id,cardID]});
    assert.equal(picker().value,"");
    picker().value=companion.card_id;
    await picker().onchange();
    finishComparison(pairHost());
    changeFace(1);
    const retired = pairHost().querySelectorAll("img");
    picker().value=cardID;
    await picker().onchange();
    retired.forEach(img => { img.complete=true; img.naturalWidth=230; img.naturalHeight=332; img.onload(); });
    finishComparison(pairHost());
    assert.ok(pairButton("Confirm same copy").disabled);
    changeFace(0);
    finishComparison(pairHost());
    assert.ok(!pairButton("Confirm same copy").disabled);
    const copyFetch = page.fetch;
    let acknowledgments = 0;
    page.fetch = async (u,o) => {
      if (u === "/api/ping") {
        acknowledgments++;
        run("state.rescan_center[0].candidates=[state.cards[1].card_id]");
        return {ok:true,json:async()=>({ok:true,version:1,app:"card-grading",rescan_positions_v1:true,
          library_key:page.shownPair.home.source.key})};
      }
      throw new Error("Unexpected request after the match changed · " + u);
    };
    pairButton("Confirm same copy").onclick();
    await pairButton("Confirm rescan").onclick();
    assert.equal(acknowledgments,1);
    assert.match(getElementById("center-message").textContent,/Reopen the comparison/);
    const showHint = run("printPlacement");
    const shift = {lateral_print:{front:{offset_mm:-.82,range_mm:[-.87,-.81]},back:{offset_mm:1.39,range_mm:[1.38,1.42]}},
      half_turn:["front"],lateral_versions:{target:"target",scan:"scan"}};
    const explain = (fields,turns=["front"])=>showHint({...shift,...fields},page.shownPair.cards[2],compareTarget,new Set(turns));
    assert.match(words(explain({})),/≈ −0.8 mm left.*≈ \+1.4 mm right.*middle 80%.*cannot confirm/);
    for (const invalid of [{lateral_versions:null},{lateral_versions:{target:"changed",scan:"scan"}},
        {lateral_print:{front:shift.lateral_print.front}},{print_conflict:["back"]},{unaligned:["front"]},
        {half_turn:["front","front"]},{lateral_print:{...shift.lateral_print,front:{offset_mm:1,range_mm:[0,.1]}}}])
      assert.equal(explain(invalid),null);
    assert.equal(explain({},[]),null);
    page.fetch = copyFetch;
    await checkPair("again");
    finishComparison(pairHost());
    changeFace(1);
    finishComparison(pairHost());
    pairButton("Confirm same copy").onclick();
    const outdatedLink = pairButton("Confirm rescan");
    run("renderCenterEntry()");
    assert.equal(pairButton("Confirm rescan"),outdatedLink);
    run("state.cards=[{...state.cards[0],edit_version:'moved'},...state.cards.slice(1)];renderCenterEntry()");
    assert.match(getElementById("center-message").textContent,/Reopen the comparison/);
    assert.match(content(pair),/Reopen matches/);
    assert.doesNotMatch(content(pair),/Confirm rescan/);
    await outdatedLink.onclick();
    assert.equal(acknowledgments,1);
    await checkPair("again");
    run("libraryChanged=true");
    await pairButton("Keep separate").onclick();
    assert.match(getElementById("center-message").textContent,/Reopen the comparison/);
    run("libraryChanged=false");
    page.originalSnapshot = originalSnapshot;
    run("state=originalSnapshot");
    run('openCenter()');
    await getElementById("remeasureall").onclick();
    assert.equal(run("centerState.job.kind"), "preview");
    assert.match(content(getElementById("center-content")), /Stop preview/);
    run('reviewProgress({lane:"work", number:37, state:"done", kind:"preview", started_at:"2026-12-28T02:07:18", run_id:"older"})');
    await settled();
    result.review = content(getElementById("center-content"));
    result.results = run(`["pending","saved","dismissed","undone","protected"].map(state =>
      measurementResult({state,old:9,new:9,old_front:"2",old_back:"",front:"3",back:"3",
        reason:"3 corners",previous_reason:"2 corners",level:"moderate",previous_level:"low"}))`);
    run(`centerContent.replaceChildren();
      drawRun({id:"mixed",label:"Measurement check",created:"2026-12-29",pending:2,
        changes:[{card_id:state.cards[0].card_id,state:"pending",old:8,new:10,remeasure:true,reason:"Check the border"},
                 {card_id:"Z-b",state:"pending",old:7,new:8,reason:"New measurement"}]})`);
    const mixed = content(getElementById("center-content"));
    assert.match(mixed, /Measure again/);
    assert.match(mixed, /Preview saved scans/);
    assert.match(mixed, /Check the border/);
    assert.doesNotMatch(mixed, /Proposed 10|Apply 2 changes|Prepare rescan/);
    assert.equal(mixed.match(/\bApply\b/g)?.length, 1);
    assert.equal(mixed.match(/Keep current/g)?.length, 2);
    run(`centerContent.replaceChildren();
      drawRun({id:"keep",label:"Compare",created:"2026-12-29",pending:2,
        changes:[{card_id:state.cards[0].card_id,state:"pending",old:6,new:9,
                  keep_only:true,reason:"Verify the earlier limit"},
                 {card_id:"Z-c",state:"pending",old:7,new:8,reason:"Independent"}]})`);
    const keep = content(getElementById("center-content"));
    assert.match(keep, /Check earlier findings/);
    assert.match(keep, /Verify the earlier limit/);
    assert.doesNotMatch(keep, /Proposed 9|Apply 2 changes|Preview saved scans|Prepare rescan/);
    assert.equal(keep.match(/\bApply\b/g)?.length, 1);
    assert.equal(keep.match(/Keep current/g)?.length, 2);
    page.fetch = ordinaryFetch;
  }
  if (flags.includes("--workspace") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const result = report.workspace = {}, ordinaryFetch = page.fetch;
    for (const name of ["identity-review", "scan-center"]) {
      const dialog = getElementById(name);
      dialog.showModal = () => { dialog.open = true; };
      dialog.close = () => { dialog.open = false; };
    }
    const card = state.cards[0], id = card.card_id;
    const candidate = {year:"1971", brand:"TOPPS", card_number:"72", player:"STRIKEOUT LEADERS",
      ungraded:"2.61", reasons:["Number on back"]};
    const entry = {card_id:id, status:"suggested", read:true, can_read:true, version:"photo-revision"};
    state.identity_queue = {items:[entry], confirmed:0};
    state.rescan_session = {step:"one-use", version:"v1", current:{card_id:id, old:6, old_front:"2", old_back:"3",
      phase:"ready", feeder_allowed:true, message:"Feed the opposite long edge.", locations:["front top-left corner"], reason:"Check corner"},
      total:1, done:0, accepted:0, aside:0, skipped:0};
    const reply = json => ({ok:true, json:async () => json});
    page.fetch = async (url, options) => {
      if (url.startsWith("/api/identities?")) return reply({...entry, candidates:[candidate], fields:candidate,
        facts:["Number on back"], front_rotation:0, back_rotation:180, size:"standard"});
      if (url === "/api/identities/decide") {
        result.decision = JSON.parse(options.body);
        state.identity_queue = {items:[], confirmed:1};
        return reply({confirmed:true, price:"2.61"});
      }
      if (url === "/api/scan/v1") {
        result.scan = feedSettings(url, options);
        return reply({lane:"scan", kind:"scan", number:1, request_id:feedRequests.at(-1).body.request_id,
          state:"done", log:[], message:"Saved"});
      }
      return ordinaryFetch(url, options);
    };
    await run("refresh()");
    await run("openIdentities()");
    result.matches = run("idReview.choices.length");
    run('identityDialog.onkeydown({target:{tagName:"INPUT"}, key:"1"})');
    result.typingSafe = !result.decision;
    entry.check_pair = true;
    await run("refresh()");
    await run('selected = state.cards[0].card_id; save({player:"DRAFT PLAYER"})');
    await run('$("retry-edits").onclick()');
    result.draft = run('idReview.editing && $("id-editor").children[0].children[4].children[1].value === "DRAFT PLAYER"');
    run('idReview.editing = false; identityDialog.onkeydown({target:{tagName:"BODY"}, key:"1",preventDefault(){}})');
    result.conflictSafe = !result.decision;
    await settled();
    const faces = getElementById("identity-body").querySelectorAll("img");
    for (const image of faces) {
      Object.assign(image, {complete:true, naturalWidth:750, naturalHeight:1050});
      image.onload();
    }
    const all = node => node && typeof node === "object" ? [node, ...node.children.flatMap(all)] : [];
    const box = all(getElementById("identity-body")).find(node => node.type === "checkbox");
    assert.ok(box && !box.disabled);
    box.checked = true;
    box.onchange();
    await run('identityDecision("confirm", idReview.choices[0])');
    result.confirmed = run("identityQueue().confirmed");
    result.draftCleared = run("!cardEdits.has(selected)");
    run("selected = null");
    run('identityDialog.close(); openCenter("session")');
    await run("scanSession(state.cards[0], state.rescan_session.step)");
    await confirmFeed();
    result.photo = run('prepareRescan("photos", state.cards[0], state.rescan_session.step); rescanFields(true)');
    result.folder = run('prepareRescan("folder", state.cards[0], state.rescan_session.step); rescanFields(true)');
    // Finish this fixture before a later scene simulates a different library.
    run("clearPreparedRescan()");
    assert.equal(run("preparedRescan"), null);
    page.fetch = ordinaryFetch;
  }
  if (flags.includes("--edits") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const posts = [], ordinaryFetch = page.fetch;
    let release;
    const delay = new Promise(resolve => { release = resolve; });
    page.fetch = async (url, options) => {
      if (!url.startsWith("/api/card/")) return ordinaryFetch(url, options);
      const change = JSON.parse(options.body);
      posts.push(change.value);
      if (posts.length === 1) await delay;
      if (posts.length === 3) throw new TypeError("connection lost");
      Object.assign(state.cards[0], change);
      return {ok: true, json: async () => ({...state.cards[0]})};
    };
    run("selected = state.cards[0].card_id");
    const first = run('save({value: "24.12"})');
    const next = run('save({value: "12.34"})');
    const result = report.edits = {inFlight: posts.length, visible: run('editValue(current(), "value")'), posts};
    release();
    await Promise.all([first, next]);
    result.saved = state.cards[0].value;
    await run('save({value: "42.00"})');
    result.unsaved = !getElementById("unsaved").hidden && run('editValue(current(), "value")');
    getElementById("retry-edits").onclick();
    await settled();
    result.retried = getElementById("unsaved").hidden && state.cards[0].value;
    const previous = JSON.stringify(state);
    const stale = new Promise(resolve => { release = resolve; });
    page.fetch = async url => {
      if (url !== "/api/state") return ordinaryFetch(url);
      await stale;
      return {ok: true, json: async () => JSON.parse(previous)};
    };
    const slow = run("refresh()");
    state.cards[0].value = "18.00";
    page.fetch = ordinaryFetch;
    await run("refresh()");
    release();
    await slow;
    result.afterSlowRefresh = run("current().value");
    // An active input must keep the version that supplied its contents, even if the
    // list and the rest of the drawer refresh from a different device.
    const input = getElementById("f_value");
    input.dataset.field = "value";
    lists["#detail [data-field]"] = [input];
    state.cards[0].edit_version = "original";
    await run("refresh()");
    run("fillEditFields(current(), true)");
    page.document.activeElement = input;
    input.value = "17.28";
    state.cards[0].value = "28.11";
    state.cards[0].edit_version = "changed";
    await run("refresh()");
    run("fillEditFields(current(), false)");
    const versions = result.versions = [];
    page.fetch = async (url, options) => {
      if (!url.startsWith("/api/card/")) return ordinaryFetch(url,options);
      const change = JSON.parse(options.body);
      versions.push(change._version);
      if (change._version !== state.cards[0].edit_version)
        return {ok:false, status:409, json:async () => ({error:"Card changed"})};
      Object.assign(state.cards[0], {value:change.value, edit_version:"last"});
      return {ok:true, json:async () => ({...state.cards[0]})};
    };
    await run('saveInput($("f_value"))');
    const notice = getElementById("edit-error").textContent;
    result.conflict = state.cards[0].value === "28.11" && input.value === "17.28" &&
      notice.includes("28.11") && notice.includes("17.28") && !getElementById("unsaved").hidden;
    getElementById("retry-edits").onclick();
    await settled();
    result.confirmed = state.cards[0].value === "17.28" && getElementById("unsaved").hidden;
    page.fetch = ordinaryFetch;
  }
  if (flags.includes("--stack") && !errors.length) {
    const data = JSON.parse(fs.readFileSync(flags[flags.indexOf("--stack") + 1], "utf8"));
    const posts = [];
    page.fetch = async (url, options) => {
      if (url === "/api/ping") return {ok:true, json:async () => answers(url)};
      if (url === "/api/jobs") return {ok:true, json:async () => state.jobs};
      if (options.method === "POST") {
        posts.push([url, feedSettings(url, options)]);
        return { ok: true, json: async () => ({ kind: "calibration", request_id:feedRequests.at(-1).body.request_id,
          number: 1, lane: "scan", state: "running",
          name: "Calibrate scanner", log: [] }) };
      }
      return { ok: true, json: async () => data };
    };
    await discoverFixture([{device:data.test_device, preferred:true, label:"Test scanner"}]);
    await vm.runInContext('showTab("scan"); chooseSource("feeder"); $("calibration").open = true; loadCalibration("new-stack")', page);
    const feed = getElementById("cal-feed").value, face = getElementById("cal-face");
    face.value = "flipped";
    face.onchange();
    const button = getElementById("cal-start");
    await button.onclick();
    await confirmFeed();
    await button.onclick();
    report.stack = { posts, feed, blocked: button.disabled };
  }
  if (flags.includes("--inspection") && !errors.length) {
    const data = JSON.parse(fs.readFileSync(flags[flags.indexOf("--inspection") + 1], "utf8"));
    const posts = [];
    let inspectionPing = {};
    page.fetch = async (url, options) => {
      if (url === "/api/ping") return {ok:true, json:async () => ({...answers(url), ...inspectionPing})};
      if (options.method === "POST") {
        posts.push([url, JSON.parse(options.body)]);
        return { ok: true, json: async () => ({ kind: "inspection", number: 1, lane: "scan", state: "running",
          name: "Check scanner", log: [] }) };
      }
      return { ok: true, json: async () => data };
    };
    const button = getElementById("cal-inspect");
    await vm.runInContext('detectedScanners = []; $("calibration").open = true; loadCalibration()', page);
    const offline = button.disabled;
    await button.onclick();
    await discoverFixture([{device:Object.keys(data.inspections)[0], preferred:true, label:"Test scanner"}]);
    const speed = getElementById("cal-speed");
    const choices = speed.children.map(item => item.value);
    inspectionPing = {feeder_routes_v1:false};
    await button.onclick();
    assert.equal(posts.length, 0, "An older server cannot receive a live inspection request");
    inspectionPing = {};
    await button.onclick();
    await button.onclick();
    report.inspection = { offline, choices, posts, blocked: getElementById("cal-start").disabled,
      progress: getElementById("cal-progress").textContent, choice: getElementById("cal-choice").textContent,
      readings: content(getElementById("cal-readings")) };
  }
  if (flags.includes("--borders") && !errors.length) {
    const data = JSON.parse(fs.readFileSync(flags[flags.indexOf("--borders") + 1], "utf8"));
    const posts = [];
    page.fetch = async (url, options) => {
      if (url === "/api/ping") return {ok:true, json:async () => answers(url)};
      if (url === "/api/jobs") return {ok:true, json:async () => state.jobs};
      if (options.method === "POST") {
        posts.push([url, feedSettings(url, options)]);
        return { ok: true, json: async () => ({ kind: "calibration", request_id:feedRequests.at(-1).body.request_id,
          number: 1, lane: "scan", state: "running",
          name: "Calibrate scanner", log: [] }) };
      }
      return { ok: true, json: async () => data };
    };
    page.devices = Object.keys(data.inspections).map(device => ({ device, preferred: true, label: "Test Epson" }));
    await discoverFixture(page.devices);
    await vm.runInContext('showTab("scan"); chooseSource("feeder"); $("calibration").open = true; loadCalibration()', page);
    const start = getElementById("cal-start"), picker = getElementById("cal-device");
    const select = label => getElementById("cal-grid").children.find(b =>
      b.tagName === "BUTTON" && b.ariaLabel.startsWith("300 dpi · " + label + ", edge A"));
    const first = picker.value, check = data.inspections[first].latest;
    const result = report.borders = { posts, summary: content(getElementById("cal-report")),
      firstEnd: !!select("Overscan + paper end"), firstBorder: !!select("Extra border") };
    const quality = getElementById("cal-quality"), dfd = getElementById("cal-double-feed");
    result.sensitivity = dfd.children.map(o => o.value);
    quality.value = "100";
    quality.onchange();
    dfd.value = "low";
    dfd.onchange();
    result.optionsLabel = getElementById("cal-choice").textContent;
    const previous = check.jpeg_range;
    check.jpeg_range = [1, 90];
    quality.onchange();
    result.qualityBlocked = start.disabled;
    check.jpeg_range = previous;
    picker.value = page.devices.find(d => d.device !== first).device;
    picker.onchange();
    result.reset = quality.value === "default" && dfd.value === "default";
    result.otherEnd = !!select("Overscan + paper end");
    const modes = check.card_modes;
    check.card_modes = ["native"];
    picker.value = first;
    picker.onchange();
    select("Extra border").onclick();
    result.savedOnly = start.disabled && getElementById("cal-hint").textContent.includes("review only");
    await start.onclick();
    result.attempts = posts.length;
    check.card_modes = modes;
    picker.onchange();
    quality.value = "100";
    dfd.value = "low";
    quality.onchange();
    select("Extra border").onclick();
    await start.onclick();
    await confirmFeed();
    await start.onclick();
  }
  if (flags.includes("--tone") && !errors.length) {
    // Two saved passes with the same setup. The first is standard and the second is linear.
    const data = JSON.parse(fs.readFileSync(flags[flags.indexOf("--tone") + 1], "utf8"));
    const posts = [];
    page.fetch = async (url, options) => {
      if (url === "/api/ping") return {ok:true, json:async () => answers(url)};
      if (url === "/api/jobs") return {ok:true, json:async () => state.jobs};
      if (options.method === "POST") {
        posts.push([url, feedSettings(url, options)]);
        return { ok: true, json: async () => ({ kind: "calibration", request_id:feedRequests.at(-1).body.request_id,
          number: 1, lane: "scan", state: "running", name: "Calibrate scanner", log: [] }) };
      }
      return { ok: true, json: async () => data };
    };
    await discoverFixture([{ device: data.sessions[0].device, preferred: true, label: "Pretend Epson" }]);
    await vm.runInContext('showTab("scan"); chooseSource("feeder"); $("calibration").open = true; loadCalibration()', page);
    const tone = getElementById("cal-tone");
    const view = run => {
      page.tonePass = run.id;
      vm.runInContext("calShown = tonePass; renderCalibration()", page);
      return { tone: tone.value, choice: getElementById("cal-choice").textContent,
        hint: getElementById("cal-options-hint").textContent,
        slot: getElementById("cal-grid").children.find(b => b.tagName === "BUTTON").ariaLabel,
        report: content(getElementById("cal-report")) };
    };
    const [standard, linear] = data.runs;
    const result = report.tone = { posts, linear: view(linear) };
    linear.tone.difference = 14.2;
    result.mismatch = view(linear).report;
    tone.value = "standard";
    tone.onchange();
    result.standard = view(standard);
    tone.value = "linear";
    tone.onchange();
    await getElementById("cal-start").onclick();
    result.reviewed = words(getElementById("feed-settings"));
    await confirmFeed();
  }
  if (flags.includes("--boundary") && !errors.length) {
    // Switch faces before the first response arrives. The delayed front must never paint over the back.
    const scans = JSON.parse(fs.readFileSync(flags[flags.indexOf("--boundary") + 1], "utf8"));
    const sides = getElementById("sides");
    const wrap = () => sides.children[0].children[0];
    sides.querySelector = selector => selector === ".scan-wrap" ? wrap() : null;
    const requests = [];
    let releaseFront;
    page.fetch = async url => {
      requests.push(url);
      const side = url.split("?side=")[1];
      if (side === "front") await new Promise(resolve => { releaseFront = resolve; });
      return { ok: true, json: async () => scans[side] };
    };
    vm.runInContext('selected = "box01-0001"; setStageMode("boundary"); setLoupeSide("back")', page);
    await settled();
    releaseFront();
    await settled();
    const guides = wrap().children.filter(child => child.className === "boundary-guide");
    const br = getElementById("loupe-grid").children[3].children[0].children[1];
    report.boundary = {
      requests, layers: guides.length, meta: getElementById("loupe-meta").textContent,
      frame: guides[0].children[0].viewBox, pins: guides[0].children.slice(1).map(pin => pin.className),
      brFrame: br.children[0].viewBox, brPins: br.children.length - 1,
    };
  }
  if (moment && !errors.length) report.wrong = await moment();
  report.tiles = getElementById("grid").children.length;
  if (testFeeder && !errors.length) report.feeder = await verifyFeeder(html);
  if ((flags.includes("--paper") || sample && !flags.length) && !errors.length) report.paper = await verifyPaperGuides();
  if ((flags.includes("--paper") || sample && !flags.length) && !errors.length) report.cornerViews = await verifyCalibrationCorners();
  // --pricing-handling exercises only in-memory eligibility, without dispatching any requests.
  if (flags.includes("--pricing-handling") && !errors.length) {
    const run = script => vm.runInContext(script, page);
    const old = run("({cards:state.cards, home:state.home, settings:state.settings, rescan_session:state.rescan_session})");
    const card = {card_id:"handled", batch:"A", scanned_at:"test", edit_version:"edit", image_revision:"image",
      year:"1976", closer_look:"Check the corners", price_product:"entered by hand", price_ungraded:"0.50", price_psa10:"500", scan_grade:"9"};
    const note = "looked up by its card number alone: the card's name was not read with certainty";
    const pulls = (kind, state = "waiting") => [{card_id:card.card_id, kinds:[kind], state}];
    const drafts = run("cardEdits");
    const check = (fields, held, list = []) => {
      page.handlingCard = {...card, ...fields};
      page.handlingPulls = list;
      run("state.cards=[handlingCard]; state.home.storage.pulls=handlingPulls");
      assert.equal(run("requiresNonFeeder(handlingCard)"), held, JSON.stringify(fields));
      assert.equal(run("closerAllowed()"), !held);
      assert.equal(run('targetProblem({...rescanTarget(handlingCard),source:"feeder"}) === fileAdvice'),held);
      for (const source of ["photos", "folder"]) {
        const target = run("rescanTarget(handlingCard)");
        assert.equal(run("targetProblem")({...target, source}), "");
      }
    };
    try {
      run('state.home={...state.home,storage:{pulls:[]}}; state.settings={fee:25,min_gain:50,keep_value:5}; state.rescan_session=null');
      check({},false);
      check({price_unconfirmed:true,price_ungraded:"",worth:"",submission_eligible:false},true);
      check({price_product:""},true);
      check({price_product:"price guide: Fixture", price_note:"Additional check; " + note},true);
      check({price_note:note,price_product:"entered by hand"},false);
      check({price_unconfirmed:"false"},true);
      for (const fields of [{feeder_hold:"Same-copy hold"}, {worth_grading:true}, {set_aside:"Pull"},
          {kept_apart:"yes"}, {triage:"submit"}, {price_dearest:"5"}, {value:"7"}, {price_ungraded:"10",value:"0.01"},
          {price_ungraded:"unknown"}, {worth:"-1"}, {price_dearest:"NaN"},
          {own_grade:"8",price_psa8:"75.50",submission_eligible:false}, {ai_grade:"8",price_psa8:"150"},
          {grade_review:{ai_paused:true}, price_psa8:"150"}, {price_psa7:"80"}, {judged_price:"150"}])
        check(fields,true);
      check({price_psa8:"75.49",price_psa7:"150"},false);
      check({price_psa9:"150"},false); // Pre-1980 scenario stops at eight.
      check({year:"1980",price_psa9:"150"},true);
      check({year:"1980",price_psa9:"150",scan_grade:"8"},false);
      check({year:"1980",own_grade:"9",price_psa9:"35",scan_grade:"10",long_shot:true,long_price:"500"},false);
      for (const kind of ["review","personal","rescan"]) check({},false,pulls(kind));
      for (const kind of ["aside","submit"]) {
        check({},true,pulls(kind));
        check({},true,pulls(kind,"pulled"));
        check({},false,pulls(kind,"returned"));
      }
      for (const draft of [{pending:[{price_psa8:"100"}],failed:{}}, {pending:[],failed:{own_grade:{value:"8"}}}]) {
        drafts.set(card.card_id, draft);
        check({},true);
        drafts.delete(card.card_id);
      }
      check({},false);
      report.pricingHandling = {candidateHeld:true, retainedPulls:true, highFallbackHeld:true, ordinaryAllowed:true};
    } finally {
      drafts.delete(card.card_id);
      page.previousHandling = old;
      run("Object.assign(state,previousHandling)");
    }
  }
  // --pricing-evidence checks the manual PSA queue against stale and current library responses.
  if (flags.includes("--pricing-evidence") && !errors.length) {
    const run = script => vm.runInContext(script, page), $ = getElementById;
    checkGuideTitles(run);
    const previous = run("({cards:state.cards, submission:state.submission, settings:state.settings})");
    run("state.settings={...state.settings, fee:25, min_gain:50}");
    const filter = $("filter").value, selectedOptions = $("filter").selectedOptions;
    const {gain, gain10, worthGrading, longShot, expectedNet, rawQuote, gradedPrice, gradeSummary, setAsideReason,
      confirmedTotals, editValue, renderCardReview, renderLadder, renderTable, tile} =
      run("({gain,gain10,worthGrading,longShot,expectedNet,rawQuote,gradedPrice,gradeSummary,setAsideReason," +
        "confirmedTotals,editValue,renderCardReview,renderLadder,renderTable,tile})");
    const exact = {card_id:"exact", batch:"A", year:"1976", player:"Fixture", front_file:"f.jpg",back_file:"b.jpg",
      triage:"submit", scan_grade:"9", grade_review:{ai_paused:false, ceiling:9, action:"inspect", level:"high", warnings:[]},
      own_grade:"8", price_product:"price guide: Fixture", price_ungraded:"10.00", price_psa8:"150.00", worth:"10",
      judged_grade:"8", judged_price:"150", grading_gain:"115", worth_grading:true,
      set_aside:"sells for about $10 as it is; worth grading: about $115 after the fee as a PSA 8; on the watchlist",
      review_summary:{source:"owner", grade:8, recommendation:"Consider grading",
        comparison:{grade:8, price:15000, raw:1000, gain:11500, net:12500, fee:2500, break_even:3500}},
      ladder:[{grade:"raw", price:"10"}, {grade:"8", price:"150", net:"115", mark:"judged"}]};
    const queue = (cards, staleNet = "115.00") => {
      page.pricingRows = cards;
      page.pricingTotal = {cards:cards.length, fees:String(cards.length * 25), raw_value:"10", net:staleNet};
      $("filter").value = "submit";
      $("filter").selectedOptions = [{textContent:"PSA queue"}];
      run("state.cards=pricingRows; state.submission=pricingTotal; renderGrid()");
      return words($("submitbar"));
    };
    const table = card => { renderTable([card],[card.card_id]); return words($("tablewrap")); };
    const withheld = card => {
      for (const fn of [gain, gain10, expectedNet, gradedPrice]) assert.equal(fn(card), null, fn.name);
      assert.ok(!worthGrading(card) && !longShot(card));
      assert.doesNotMatch(table(card), /\+\$/);
      assert.doesNotMatch(words(tile(card)), /\+\$/);
      assert.doesNotMatch(setAsideReason(card), /worth grading/);
    };
    const note = "looked up by its card number alone: the card's name was not read with certainty";
    const numberOnly = {...exact, card_id:"legacy", price_note:"Other note; " + note, price_psa9:"222"};
    const automatic = {...exact, price_unconfirmed:false, submission_eligible:true, card_code:"1976-FIXTURE-1"};
    for (const c of [numberOnly, {...numberOnly, price_unconfirmed:false, submission_eligible:true},
        {...automatic, card_code:""}, {...automatic, player:"  "}, {...automatic, price_note:
          "2 variations of this card are listed. Prices are for the cheapest; the dearest is Example."},
        {...automatic, price_unconfirmed:true}, {...exact, price_unconfirmed:"false"}]) {
      withheld(c);
      assert.equal(rawQuote(c),null);
      assert.equal(Number(gradeSummary(c).grade),8);
      assert.equal(editValue(c,"price_psa8"),"");
      assert.equal(editValue(c,"own_grade"),"8");
      assert.match(table(c), /Check identity/);
      assert.doesNotMatch(table(c), /\$/);
      assert.equal(setAsideReason(c),"on the watchlist");
      renderCardReview(c);
      renderLadder(c);
      for (const part of ["review-summary","price-summary","ladder-panel","value-preview"])
        assert.doesNotMatch(words($(part)), /\$[0-9]/);
      assert.match(queue([c]), /Known raw prices \$0.00.*No supported gain/);
    }
    assert.equal(confirmedTotals([exact, numberOnly]).value,10);
    run('cardEdits.set("legacy",{pending:[{price_psa8:"80"}]})');
    assert.equal(editValue(numberOnly, "price_psa8"),"80");
    run('cardEdits.delete("legacy")');
    const valuedCopy = {...numberOnly, value:"30"};
    assert.equal(confirmedTotals([exact, valuedCopy]).value,40);
    renderCardReview(valuedCopy);
    assert.match(words($("price-summary")), /Your value \$30.00/);
    const byHand = {...numberOnly, price_product:"entered by hand", price_ungraded:"5", price_psa8:"80",
      judged_price:"80", grading_gain:"50", worth:"5", review_summary:null};
    assert.equal(editValue(byHand,"price_psa8"),"80");
    assert.match(queue([byHand]), /Known raw prices \$5.00.*\+\$50.00/);
    assert.equal(gain({...byHand, price_unconfirmed:false, card_code:"", player:""}),50);
    const base = {...automatic, price_note:"2 variations of this card are listed. Prices are for the base card."};
    assert.equal(gain(base),115);
    const guide = {...automatic, card_number:"574", player:"RICKEY HENDERSON",
      card_code:"1981-FLEER-574-HENDERSON", price_product:"price guide: RICKEY HENDERSON #574 (fixture)"};
    assert.equal(gain(guide),115);
    const bound = {...guide, year:"1981", brand:"FLEER", price_binding:"a".repeat(64)};
    const conflict = {identify_note:"Check the sport and series before choosing the set."};
    assert.equal(gain(bound),115);
    for (const fields of [{year:""}, {brand:""}, {card_number:""}, {card_number:undefined}, {price_product:""},
        {price_product:" ", price_binding:""}, {year:"1982"}, {brand:"TOPPS"}, conflict,
        {price_note:"Comparison only. Confirm the complete title and printing before using this price."},
        {price_product:"price guide: RICKEY HENDERSON (GOLD) #574"}]) {
      const stale = {...bound,...fields};
      withheld(stale);
      assert.equal(rawQuote(stale),null);
      assert.match(queue([stale]), /No supported gain/);
    }
    for (const side of ["front_file","back_file"]) {
      const partial = {...bound,[side]:""};
      withheld(partial);
      assert.match(queue([partial]),/No supported gain/);
    }
    assert.equal(rawQuote({price_ungraded:"7"}),7);
    assert.equal(rawQuote({card_id:"unknown", price_ungraded:"7"}),null);
    const manualConflict = {...bound,...conflict,price_product:"entered by hand"};
    assert.equal(gain(manualConflict),115);
    assert.ok(!worthGrading(manualConflict));
    assert.notEqual(gradeSummary(manualConflict).recommendation,"Consider grading");
    assert.match(gradeSummary({...numberOnly, price_unconfirmed:false}).reason,/only the card number/);
    for (const changes of [{price_binding:"review"}, {player:"DAVE FROST", price_binding:"a".repeat(64)},
        {card_code:"1981-FLEER-574-FROST"}, {card_code:"1981-FLEER-123-HENDERSON"}, {card_number:"431"},
        {price_product:"price guide: RICKEY HENDERSON #431"}, {player:"SMITH", card_number:"89",
          card_code:"1981-FLEER-89-SMITH", price_product:"price guide: JOE SMITH #89 (fixture)"},
        {player:"JOHN SMITH", card_number:"89", card_code:"1981-FLEER-89-SMITH",
          price_product:"price guide: JOE SMITH #89 (fixture)"}]) {
      const suspect = {...guide,...changes};
      withheld(suspect);
      assert.equal(rawQuote(suspect),null);
    }
    for (const [player, number, code, label] of [
        ["REGGIE JACKSON","88","1981-FLEER-88-JACKSON","REGGIE JACKSON #88"],
        ["REGGIE JACKSON (PORTRAIT)","79","1981-FLEER-79-PORTRAIT","REGGIE JACKSON (PORTRAIT) #79"],
        ["JOE SMITH","M-67","1981-TOPPSBASKETBALL-M-67-SMITH","JOE SMITH #67M"],
        ["DOUG DE CINCES","79","1978-TOPPS-79-CINCES","DOUG DECINCES #79"],
        ["José Pérez","7","1978-TOPPS-7-PEREZ","JOSE PEREZ #7"]])
      assert.equal(gain({...base, player, card_number:number, card_code:code, price_product:"price guide: " + label}),115);
    assert.equal(gain({...exact, price_unconfirmed:true, submission_eligible:false}),null);
    withheld({...exact, grade_review:{...exact.grade_review, edge_status:"pending"}});
    const model = {...exact, own_grade:"", ai_grade:"8", submission_eligible:true, price_unconfirmed:false};
    for (const c of [exact, model]) {
      assert.equal(gain(c),115);
      assert.equal(expectedNet(c),115);
      assert.equal(worthGrading(c), c === exact); // No distribution to support an AI recommendation yet.
      assert.match(queue([c]), /\+\$115.00/);
      withheld({...c, price_psa8:"", price_psa7:"150", judged_grade:"7"});
      withheld({...c, submission_eligible:false});
    }
    // A quote at one selected grade is separate from the full model distribution.
    const probabilities = values => ({...Object.fromEntries(Array.from({length:10}, (_, i) => [i + 1, 0])), ...values});
    const ev = {expected_value:150, expected_net:115, raw_value:10, fee:25, p_covered:1};
    const estimate = {...model, scan_grade:"10", grade_review:{...model.grade_review,ceiling:10},
      ai_prob_map:probabilities({8:1}), ai_ev:{...ev,fully_quoted:true},
      review_summary:{...model.review_summary,source:"ai"}};
    const panel = c => { run("renderAiPanel")(c); return words($("ai-panel")); };
    // The displayed +$115 assumes one grade. It cannot stand in for the weighted recommendation.
    const mix = {...estimate, price_psa7:"0.10", ai_prob_map:probabilities({7:0.49,8:0.51}),
      ai_ev:{...estimate.ai_ev,expected_value:76.55,expected_net:41.55}};
    assert.equal(expectedNet(mix),41.55);
    assert.ok(!worthGrading(mix) && !longShot({...mix,long_shot:true,price_psa9:"500",long_grade:"9",
      long_price:"500",long_gain:"465"}));
    assert.doesNotMatch(setAsideReason(mix), /worth grading/i);
    assert.match(queue([mix]), /at selected grades.*\+\$115\.00/);
    const personalMix = {...mix,price_psa7:"20",value:"12.50",
      ai_ev:{...mix.ai_ev,expected_value:86.30,expected_net:48.80,raw_value:12.50}};
    assert.equal(expectedNet(personalMix),51.30);
    assert.ok(!worthGrading(personalMix));
    assert.ok(worthGrading({...personalMix,own_grade:"8"}));
    run("state.settings.min_gain=41.55");
    assert.ok(worthGrading(mix));
    run("state.settings.min_gain=50");
    for (const legacy of [estimate,{...estimate,ai_ev:ev},
        {...estimate,ai_ev:{...ev,p_covered:.9995},ai_prob_map:probabilities({8:.9995})}]) {
      assert.equal(gradeSummary(legacy).recommendation,"Consider grading");
      assert.ok(worthGrading(legacy));
      assert.equal(expectedNet(legacy),115);
      assert.match(panel(legacy),/Exact price coverage 100%/);
    }
    const tie = {...estimate, price_psa9:"150.01", ai_prob_map:probabilities({8:.5,9:.5}),
      ai_ev:{...estimate.ai_ev,expected_value:150.01,expected_net:115.01}};
    assert.equal(expectedNet(tie),115.01);
    assert.match(panel(tie),/Expected graded value.*\$150.01/);
    for (const tail of [.0001,.0004,.0005,.0006]) {
      const gap = {...estimate,price_psa9:"5000",ai_prob_map:probabilities({8:(10000-tail*10000)/10000,10:tail})};
      for (const c of [gap, {...gap,ai_ev:{...ev,p_covered:1-tail}}, {...gap,ai_ev:{...ev,fully_quoted:false}}]) {
        assert.equal(gain(c),115);
        assert.match(queue([c]),/\+\$115.00/);
        assert.match(queue([c]), /No supported gain estimate.*Hypothetical at grade 8 only/);
        assert.match(queue([estimate,c]), /at selected grades after fees \+\$90\.00/);
        assert.equal(expectedNet(c),null);
        assert.ok(!worthGrading(c));
        assert.doesNotMatch(setAsideReason(c),/worth grading/i);
        assert.equal(gradeSummary(c).recommendation,"Check graded prices");
        assert.match(panel(c),/Exact price coverage 99\./);
        assert.doesNotMatch(panel(c),/100%|Expected graded value/);
      }
    }
    const tiny = {...estimate, ai_prob_map:probabilities({8:.9999999,10:1e-7})};
    assert.match(panel(tiny), /Exact price coverage incomplete/);
    assert.equal(expectedNet({...tiny,price_psa10:"50150"}),115.01);
    const incomplete = {...estimate, ai_ev:{...ev,fully_quoted:false}};
    for (const c of [incomplete, {...estimate,ai_prob_map:probabilities({8:.7})},
        {...estimate,ai_prob_map:probabilities({8:1,9:.00001})}, {...estimate,ai_prob_map:{8:1}},
        {...estimate,ai_prob_map:probabilities({8:.9999,10:.0001}),price_psa10:"200",condition_grade:"9"}]) {
      assert.equal(expectedNet(c),null);
      assert.notEqual(gradeSummary(c).recommendation,"Consider grading");
      assert.doesNotMatch(panel(c),/Exact price coverage 100%|Expected graded value/);
    }
    assert.equal(expectedNet({...incomplete,own_grade:"8"}),115);
    for (const [change, result] of [[{price_psa8:"11"},-24],[{price_ungraded:"148"},-23]]) {
      const update = {...estimate,...change};
      assert.equal(expectedNet(update),result);
      assert.doesNotMatch(table(update),/\+?\$115/);
      assert.doesNotMatch(panel(update),/\$115/);
      assert.notEqual(gradeSummary(update).recommendation,"Consider grading");
    }
    run("state.settings.fee=200");
    assert.equal(expectedNet(estimate),-60);
    assert.match(panel(estimate),/−\$60\.00/);
    run("state.settings.fee=25");
    // Individual edits can leave previous amounts and prose alongside a new raw quote.
    const stale = {...automatic, price_product:"entered by hand", price_ungraded:"148", worth:"148"};
    assert.equal(gain(stale),-23);
    assert.ok(!worthGrading(stale));
    assert.match(queue([stale]), /Known raw prices \$148.00.*−\$23.00/);
    assert.match(table(stale), /-\$23/);
    assert.doesNotMatch(setAsideReason(stale), /\$/);
    renderCardReview(stale);
    renderLadder(stale);
    assert.match(words($("price-summary")), /Raw.*\$148.00.*−\$23.00/);
    assert.match(words($("ladder-panel")), /Raw.*\$148.00.*−\$23.00/);
    for (const id of ["review-summary","price-summary","ladder-panel","value-preview"])
      assert.doesNotMatch(words($(id)), /\$115|Consider grading/);
    const changed = {...exact, own_grade:"9", judged_grade:"9", price_psa9:"35", judged_price:"35", grading_gain:"0"};
    assert.equal(Number(gradeSummary(changed).grade),9);
    assert.equal(gradeSummary(changed).comparison.gain,0);
    assert.equal(gain({...exact, grading_gain:""}),null);
    for (const invalid of ["invalid", " ", false, [], "10,00", "$115.00"])
      assert.equal(gain({...exact, grading_gain:invalid}),null);
    for (const invalid of ["10,00", "$10.00"])
      assert.equal(gain({...exact, price_ungraded:invalid}),null);
    const afterFee = {...exact, price_ungraded:"", grading_gain:"", review_summary:{...exact.review_summary,
      recommendation:"Raw price needed", comparison:{...exact.review_summary.comparison, raw:null, gain:null, break_even:null}}};
    assert.equal(gradeSummary(afterFee).comparison.net,12500);
    assert.equal(gradeSummary(afterFee).recommendation,"Raw price needed");
    assert.equal(gain(afterFee),null);
    assert.equal(gain({...exact, price_psa8:"84.99", judged_price:"84.99"}),49.99);
    assert.ok(!worthGrading({...exact, price_psa8:"84.99", judged_price:"84.99"}));
    assert.ok(worthGrading({...exact, price_psa8:"85", judged_price:"85"}));
    run("state.settings.fee=0");
    assert.equal(gain(exact),140);
    assert.match(queue([exact]), /No supported gain/);
    run("state.settings.fee=25");
    const quoteOnly = {...exact, submission_eligible:true, price_ungraded:"", value:"12"};
    assert.equal(gain(quoteOnly),null);
    assert.equal(Number(gradedPrice(quoteOnly).price),150);
    const returned = {...exact, grading_status:"returned", review_summary:{...exact.review_summary, recommendation:"PSA 8"}};
    assert.match(queue([returned]), /\+\$115.00/);
    assert.equal(gradeSummary(returned).recommendation,"PSA 8");
    assert.equal(worthGrading(returned),false);
    assert.equal(expectedNet(returned),null);
    assert.equal(gain({...returned, triage:""}),null);
    const submitted = {...exact, grading_status:"submitted"};
    withheld(submitted);
    assert.match(queue([submitted]), /No supported gain/);
    assert.match(queue([{...exact, price_unconfirmed:false, submission_eligible:true}]), /\+\$115.00/);
    const manual = {...automatic, price_product:"entered by hand", front_file:"", back_file:"", scan_grade:"",
      grade_review:{ai_paused:true, edge_status:"pending", action:"rescan", edge_ceilings:[]}};
    assert.equal(gain(manual),null);
    assert.equal(gradeSummary(manual).recommendation,"AI grading paused");
    assert.match(queue([manual]), /\+\$115.00.*1 hypothetical owner comparison/);
    renderCardReview(manual);
    renderLadder(manual);
    assert.match(words($("value-preview")), /Hypothetical.*\+\$115.00/);
    assert.match(words($("ladder-panel")), /\+\$115.00.*hypothetical/);
    for (const fields of [{price_product:"price guide: Fixture"}, {submission_eligible:false},
        {submission_eligible:undefined}, {price_unconfirmed:true}, {own_grade:""}, {grading_gain:""},
        {judged_grade:"7"}, {judged_price:"99"}, {price_ungraded:""}, {grading_gain:"888"},
        {front_file:"front"}, {back_original:"back.tiff"}, {capture_source:"scanner"}, {source_digest:"old"},
        {backing_assessment_sha256:"old"}, {measurement_media_sha256:"old"}, {measured_sites:"none"},
        {front_crop_sha256:"stale"}, {back_input_sha256:"old"}, {card_size:"standard"}, {recovery_position:"1"},
        {dpi:"600"}, {back_corners_seen:0}, {corner_tip_review:"back tl"}, {edge_review:"top"},
        {scan_grade:"9"}, {condition_grade:"8"}, {centering_worst:"60"}, {ai_grade:"8"},
        {grade_review:{...manual.grade_review, front_corners:4}}, {grade_review:{...manual.grade_review, dpi:300}},
        {grade_review:{...manual.grade_review, ceiling:9}}, {grade_review:{...manual.grade_review, edge_ceilings:[9]}}])
      assert.match(queue([{...manual,...fields}]), /No supported gain/,JSON.stringify(fields));
    const pending = {...exact, card_id:"pending", grade_review:{...exact.grade_review, ai_paused:true}};
    for (const c of [pending, {...exact, submission_eligible:"true"}, {...exact, grade_review:undefined},
        {...exact, backing_sites:"none"}, {...exact, grade_review:{...exact.grade_review, ai_paused:"false"}}])
      withheld(c);
    withheld({...exact, scan_grade:"unknown"});
    withheld({...exact, grade_review:{...exact.grade_review, ceiling:"unknown"}});
    const personal = {...exact, submission_eligible:false};
    renderCardReview(personal);
    assert.match(words($("price-summary")), /Hypothetical.*excluded from submission/);
    assert.match(words($("value-preview")), /Hypothetical/);
    assert.match(queue([exact, pending], "230.00"), /Fees \$50.00.*Known raw prices \$20.00.*\+\$90.00.*1 awaiting/);
    assert.match(queue([{...exact, price_ungraded:"10.01", price_psa8:"150.04", judged_price:"150.04",
      grading_gain:"115.03"}, pending]), /\+\$90.03/);
    for (const grade of ["8","7"]) {
      const limit = {...exact, own_grade:"", price_psa8:"", ["price_psa" + grade]:"125", judged_grade:grade,
        judged_price:"125", grading_gain:"90", review_summary:{source:"scan", grade:9, recommendation:"Grade needed"},
        ladder:[{grade, mark:"judged", price:"125", net:"90"}]};
      withheld(limit);
      withheld({...limit, front_file:"", back_file:""});
      assert.match(table(limit), /≤9/);
      assert.match(queue([limit], "90.00"), /No supported gain/);
      renderLadder(limit);
      assert.match(words($("ladder-panel")), /\$125.00.*hypothetical/);
    }
    const next = {...exact, own_grade:"9", price_psa9:"35", price_psa10:"500", judged_grade:"9", judged_price:"35",
      grading_gain:"0", worth_grading:false, long_gain:"465", long_shot:true, long_grade:"10", long_price:"500",
      ladder:[{grade:"10", price:"500", net:"465", mark:"long"}]};
    for (const c of [next, {...next, own_grade:"", ai_grade:"9"}]) {
      assert.equal(gain(c),0);
      assert.equal(gain10(c),null);
      assert.ok(!longShot(c));
      renderLadder(c);
      assert.doesNotMatch(words($("ladder-panel")), /Long shot/);
      assert.match(words($("ladder-panel")), /Above limit.*\$500.00.*hypothetical/);
      assert.doesNotMatch(words($("ladder-panel")), /\$465/);
      assert.equal(gain10({...c, grade_review:{...c.grade_review, ceiling:10}}),null);
      assert.equal(gain10({...c, scan_grade:"10"}),null);
      const possible = {...c, scan_grade:"10", grade_review:{...c.grade_review, ceiling:10}};
      assert.equal(gain10(possible),465);
      assert.equal(longShot(possible),!!c.own_grade);
      if (!c.own_grade) assert.ok(longShot({...possible, ai_prob_map:probabilities({9:1}),
        ai_ev:{expected_value:35,expected_net:0,raw_value:10,fee:25,p_covered:1,fully_quoted:true}}));
    }
    // Planner prices remain visible even where the limit rules out the proceeds.
    const planner = run("gradeLadder");
    const low = {grade:9, price:3500, net:1000, gain:0, above_limit:false};
    const high = {grade:10, price:50000, net:47500, gain:46500, above_limit:false};
    const currentReceipt = card => ({...card, submission_eligible:true, edit_version:"v8",
      grade_review:{...card.grade_review,front_corners:4,back_corners:4}});
    const allowed = currentReceipt({...next, scan_grade:"10", grade_review:{...next.grade_review, ceiling:10}});
    const marked = {...allowed, review_summary:{comparison:{grade:10, above_limit:true}}};
    assert.equal(gain10(marked),null);
    const oldPlan = {card_id:allowed.card_id, group:"inspect", raw:1000, cost:2500, gain:0,
      ladder:[low, high], edit_version:allowed.edit_version};
    for (const [card, row] of [[currentReceipt(next), high], [marked, high], [allowed, {...high, above_limit:true}]]) {
      const output = words(planner({...oldPlan,ladder:[low, row]}, card));
      assert.match(output, /9 +\$35.00 +\$10.00 +\$0.00 +10\* +\$500.00 +— +—/);
      assert.doesNotMatch(output, /\$475|\$465/);
    }
    assert.match(words(planner({...oldPlan,ladder:[high]}, allowed)), /\$475.00 +\+\$465.00/);
    assert.doesNotMatch(words(planner({ladder:[high]}, allowed)), /\$475|\$465/);
    assert.match(words(planner(oldPlan, allowed)), /\$475.00 +\+\$465.00/);
    for (const update of [{protection:"manual"}, {grading_status:"submitted"}, {grading_conflict:"Check the return"},
                          {back_file:""}, {submission_eligible:false}, {grade_review:{...allowed.grade_review, front_corners:3}},
                          {grade_review:{ai_paused:true, ceiling:null, action:"verify"}}]) {
      const shown = words(planner(oldPlan, {...allowed, ...update}));
      assert.match(shown, /\$500.00 +— +—/);
      assert.doesNotMatch(shown, /\$475|\$465/);
    }
    for (const update of [{group:"hold"}, {group:"rescan"}, {gain:null}, {edit_version:"older"}, {cost:2501},
        {cost:null},{cost:-1},{card_id:""},{edit_version:""},{ladder:[{...low,gain:100},high]}])
      assert.doesNotMatch(words(planner({...oldPlan, ...update}, allowed)), /\$475|\$465/);
    // Keep the server's proposal intact. A stale or partially priced offer must
    // be reloaded, even if the library changed after the confirmation appeared.
    const oldGrading = run("({...grading})"), fetchBefore = page.fetch, sent = [];
    const id = estimate.card_id;
    const item = {card_id:id,edit_version:"v8",raw:1000,gain:11500,group:"ready",in_focus:true,reason:"Gain $115",
      inspection:{checks:{},note:""}, ladder:[{grade:8,price:15000,net:12500,gain:11500}],cost:2500};
    const proposal = {fee:2500,target:5000,items:[item],plan:{ids:[],proposed:[id],shipping:0,insurance:0,total:0,
      can_queue:false,blocked:[],changed:[]}};
    const draft = {...proposal,plan:{...proposal.plan,ids:[id],can_queue:true,total:2500,gain:11500}};
    const showPlan = async (data, card) => {
      page.planCard = {...currentReceipt(card),...card,
        grade_review:{...currentReceipt(card).grade_review, ...card.grade_review}};
      run('state.cards=[planCard]; Object.assign(grading,{page:"plan",library:state.home.source.key})');
      // The plan arrives as the server's reply, which the page also indexes by card.
      const offline = page.fetch;
      page.fetch = async () => ({ok:true, json:async () => data});
      try { await run('gradingRequest("open")'); } finally { page.fetch = offline; }
      return words($("grading-actions"));
    };
    try {
      page.fetch = async (url,options) => {
        sent.push([url,JSON.parse(options.body)]);
        throw new Error("Offline test");
      };
      assert.match(await showPlan(proposal,estimate),/Use 1 card/);
      for (const c of [incomplete,manualConflict,{...estimate,price_ungraded:"148"},{...estimate,grading_status:"submitted"}]) {
        assert.doesNotMatch(await showPlan(proposal,c),/Use 1 card/);
        await run('gradingRequest("propose",{card_ids:grading.data.plan.proposed})');
        await showPlan(draft,c);
        assert.doesNotMatch(words($("grading-body")), /Est. vs. raw \+\$115|Gain \$115/);
        assert.ok($("grading-actions").children.at(-1).disabled);
      }
      await showPlan(draft,{...estimate,price_ungraded:"148"});
      run('gradeGo("card",planCard.card_id)');
      assert.match(words($("grading-body")), /Prices or fees changed/);
      assert.doesNotMatch(words($("grading-body")), /\$115/);
      await showPlan(draft,estimate);
      assert.ok(!$("grading-actions").children.at(-1).disabled);
      $("grading-actions").children.at(-1).onclick();
      page.planCard = incomplete;
      run("state.cards=[planCard]");
      await $("grading-actions").children.at(-1).onclick();
      assert.deepEqual(sent,[]);
      assert.match($("grading-note").textContent,/Reload to check/);
      await showPlan(proposal,estimate);
      await $("grading-actions").children.at(-1).onclick();
      await showPlan(draft,estimate);
      $("grading-actions").children.at(-1).onclick();
      await $("grading-actions").children.at(-1).onclick();
      assert.deepEqual(sent.map(([url,b]) => [url,b.action,b.card_ids,b.confirmed]), [
        ["/api/grading-center","propose",[id],undefined], ["/api/grading-center","queue",[id],true]]);
    } finally {
      page.fetch = fetchBefore;
      page.originalGrading = oldGrading;
      run("Object.assign(grading,originalGrading)");
    }
    report.pricingEvidence = {legacyHeld:true, manualGain:gain(byHand), mixed:queue([exact,pending],"230.00"),
      ceilingHeld:true, higherHeld:true};
    Object.assign($("filter"), {value:filter, selectedOptions});
    page.priorPricing = previous;
    run("Object.assign(state, priorPricing); renderGrid()");
  }
  if ((flags.includes("--grade-holds") || sample && !flags.length) && !errors.length) {
    const run = expression => vm.runInContext(expression, page), $ = getElementById;
    const {aiGradingPaused, gradeSummary, renderCardReview, renderGradeReview, renderAiPanel,
      FILTER_TESTS, tile, renderTable, expectedNet, requiresNonFeeder, aiGradeCurrentCard, bulkAiGrade} =
      run("({aiGradingPaused, gradeSummary, renderCardReview, renderGradeReview, renderAiPanel, FILTER_TESTS," +
          "tile, renderTable, expectedNet, requiresNonFeeder, aiGradeCurrentCard, bulkAiGrade})");
    const review = {action:"inspect", level:"high", prediction:10, ceiling:10, front_corners:4, back_corners:2,
      advice:"Review two back corners.", warnings:["AI grade 10"], explanation:{support:"Stale", basis:"Stale",
        factors:[{name:"Back corners", detail:"Two tips measured", area:"corners", side:"back", binding:true, limit:10}]}};
    const card = {card_id:"held", batch:"A", front_file:"f.jpg", back_file:"b.jpg", grade_review:{...review, ai_paused:true}};
    const stale = {...card, ai_grade:"10", ai_expected:"9.8", ai_prob_map:{"10":1}, scan_grade:"10",
      ai_ev:{expected_net:888}, worth_grading:true, grading_gain:"888", price_ungraded:"2", value:"4",
      review_summary:{source:"ai", grade:10, interval:{low:9,high:10,share:1}, recommendation:"Consider grading",
        reason:"Stale", comparison:{grade:10,price:88800,gain:88800}}};
    const allowed = {...card, card_id:"allowed", batch:"B", price_product:"entered by hand", grade_review:{...review, ai_paused:false}};
    const noScore = /AI (?:estimate |grade )?10|Scan (?:limit |≤)10|Up to 10|Get AI grade|Grade again|Consider grading|Stale|888|High confidence/;
    assert.equal(aiGradingPaused({...card,grade_review:review}), false);
    assert.equal(aiGradingPaused(allowed), false);
    const hypothetical = {...allowed, ai_grade:"9", ai_prob_map:{"9":.8,"10":.2}, price_ungraded:"4",
      ai_ev:{above_limit:true, expected_net:379, p_covered:1, p_profitable:.2}};
    assert.equal(expectedNet(hypothetical),null);
    renderAiPanel(hypothetical);
    assert.match(words($("ai-panel")), /above the scan limit.*hypothetical.*excluded/);
    assert.doesNotMatch(words(tile(hypothetical)), /379|\bEV\b/);
    const visible = {...card, scan_grade:"6", dpi:"600",
      backing_sites:"front bottom-left|front bottom-right|back top-left|back top-right",
      grade_review:{...review, front_corners:2, back_corners:2, ai_paused:true, prediction:null,
        dpi:600, ceiling:6, evidence_limit:6, conflict:false, action:"rescan"}};
    renderGradeReview(visible);
    assert.match(words($("grade-review")), /Confirmed backing 4\/8.*At most 6 from visible areas/);
    assert.equal(run("primaryGrade")(visible),0);
    assert.equal(expectedNet(visible),null);
    for (const bad of [{backing_sites:""}, {backing_sites:"missing"}, {backing_sites:"back top-left|back top-left"},
        {backing_sites:"front top-left|front top-right|front bottom-left"}, {backing_review:"front bottom-left"},
        {back_file:"f.jpg"}, {scan_grade:"8"}, {dpi:"300"}, {edge_review:"back top"},
        {grade_review:{...visible.grade_review, evidence_limit:null}}, {grade_review:{...visible.grade_review, conflict:true}},
        {grade_review:{...visible.grade_review,prediction:7}}, {grade_review:{...visible.grade_review,action:"verify"}}]) {
      renderGradeReview({...visible,...bad});
      assert.doesNotMatch(words($("grade-review")), /At most 6 from visible areas/);
    }
    const priced = {...allowed, own_grade:"8", judged_grade:"8", judged_price:"150", grading_gain:"115", worth_grading:true,
      price_psa8:"150", price_psa7:"125", ai_grade:"7", value:"30", price_ungraded:"10", worth:"30",
      ai_prob_map:Object.fromEntries(Array.from({length:10}, (_, i) => [i+1,i === 6 ? 1 : 0])),
      ai_ev:{raw_value:30,expected_net:70,expected_value:125,fee:25,p_covered:1,p_profitable:1}};
    assert.equal(expectedNet(priced),115);
    assert.doesNotMatch(words(tile(priced)), /\bEV\b/);
    assert.equal(expectedNet({...priced, own_grade:""}),90);
    assert.equal(expectedNet({...priced, own_grade:"",ai_prob_map:null}),null);
    assert.equal(expectedNet({...priced, own_grade:"", ai_ev:{...priced.ai_ev,p_covered:.7}}),null);
    assert.equal(expectedNet({...priced, price_ungraded:""}),null);
    assert.equal(expectedNet({...priced, judged_grade:"7",judged_price:"125"}),null);
    assert.equal(expectedNet({...priced, price_psa8:""}),null);
    renderTable([priced],[priced.card_id]);
    assert.match(words($("tablewrap")), /\$10\b/);
    assert.doesNotMatch(words($("tablewrap")), /\$30\b/);
    assert.equal(aiGradingPaused({...allowed,grade_review:{...allowed.grade_review,action:"verify"}}), true);
    assert.equal(aiGradingPaused({...allowed,backing_sites:"none"}), true);
    assert.equal(aiGradingPaused({...allowed,miscut:"review"}), true);
    assert.equal(aiGradingPaused({...allowed,protection:"manual"}), true);
    assert.equal(requiresNonFeeder(card), requiresNonFeeder({...allowed,card_id:card.card_id,batch:card.batch}));
    for (const value of [true,null,0,1,"false",{},[]]) {
      const held = {...stale,grade_review:{...review,ai_paused:value}};
      assert.ok(aiGradingPaused(held));
      assert.equal(gradeSummary(held).source,"none");
      assert.equal(gradeSummary(held).grade,null);
      assert.ok(!FILTER_TESTS.aigraded(held) && !FILTER_TESTS.unaigraded(card) && !FILTER_TESTS.top(held));
      assert.equal(expectedNet(held),null);
      renderCardReview(held);
      renderGradeReview(held);
      renderAiPanel(held);
      renderTable([held],[held.card_id]);
      assert.match(words($("review-summary")), /AI grading paused.*Review two back corners/);
      assert.match(words($("grade-review")), /Back tips 2\/4.*Two tips measured/);
      assert.ok($("ai-panel").hidden && !$("ai-panel").children.length);
      for (const node of [tile(held,[held.card_id]), $("tablewrap"), $("review-summary"), $("price-summary"), $("grade-review")])
        assert.doesNotMatch(words(node),noScore);
    }
    renderCardReview({...stale,own_grade:"6"});
    assert.match(words($("review-summary")), /Your grade 6/);
    assert.match(words($("price-summary")), /Your value \$4\.00/);
    assert.doesNotMatch(words($("review-summary")),noScore);
    renderCardReview(allowed);
    assert.match(words($("review-summary")),/Get AI grade/);
    const posted = [], ordinary = page.fetch;
    page.fetch = async (url,options) => {
      if (options?.method !== "POST") return ordinary(url,options);
      posted.push([url,JSON.parse(options.body)]);
      return {ok:true,json:async () => ({})};
    };
    page.holdCards = [card,allowed];
    page.beforeHoldFixture = run('({state, selected, ids:[...selectedIds], box:$("tbatch").value})');
    run('state = {...state, cards:holdCards}; selected = "held"; $("tbatch").value = "A"; renderPipeline()');
    assert.ok($("aigrade").disabled && $("aigradeall").disabled);
    assert.equal(run('comparableLeaders({leaders:["held","allowed"]}).length'),0);
    assert.equal(run('comparableLeaders({leaders:["allowed"]}).length'),1);
    assert.equal(run('findingComparison(current(),{side:"front",ceiling:10,corners_seen:4})'),"");
    assert.match(words($("pstat-grade")),/0 graded.*none waiting/);
    run('selectedIds.clear(); selectedIds.add("held"); renderSelectBar()');
    assert.match(words($("selectbar")), /AI grading paused/);
    await aiGradeCurrentCard();
    await bulkAiGrade(["missing","held"]);
    await run('gradeBatch("A",true)');
    assert.deepEqual(posted,[]);
    run('selectedIds.add("allowed"); renderSelectBar()');
    assert.match(words($("selectbar")), /AI Grade \(1 of 2\)/);
    await bulkAiGrade(["held","allowed"]);
    assert.deepEqual(posted,[["/api/ai_grade",{card_ids:["allowed"]}]]);
    // A response for an earlier image must not undo a hold received while grading.
    run('selected = "allowed"');
    let release;
    page.fetch = async url => {
      if (url !== "/api/card/allowed/ai_grade") return ordinary(url);
      return new Promise(resolve => { release = () => resolve({ok:true,json:async () => ({...allowed,ai_grade:"10"})}); });
    };
    const pending = aiGradeCurrentCard();
    run('state.cards = [{...current(),grade_review:{ai_paused:true,action:"inspect"}}]');
    release();
    await pending;
    assert.ok(run("aiGradingPaused(current()) && !current().ai_grade"));
    assert.match($("own-grade-help").textContent,/Automatic grading stays paused/);
    const before = {...allowed,edit_version:"before",price_ungraded:"10",ai_grade:"8"};
    const reply = {...before,edit_version:"grade-reply",ai_grade:"7"};
    const response = value => ({ok:true, json:async () => value});
    page.beforeGrade = run("state");
    page.gradeInput = before;
    const start = () => run('state={...beforeGrade,cards:[{...gradeInput}],settings:{...beforeGrade.settings}};' +
      'selected="allowed"; refreshPending=false');
    const gradePath = "/api/card/allowed/ai_grade";
    let deliver, finishRead;
    page.fetch = async url => {
      if (url === gradePath) return new Promise(resolve => { deliver = () => resolve(response(reply)); });
      if (url === "/api/state") return new Promise(resolve => { finishRead = resolve; });
      throw Error("Unexpected grade request " + url);
    };
    start();
    const valid = aiGradeCurrentCard();
    deliver();
    await valid;
    assert.equal(run("current().edit_version"),"grade-reply");
    // A restored value in a newer snapshot is still newer. In-place edits and
    // a fee or library change are not always accompanied by a new card version.
    for (const update of ['current().price_ungraded="148"', 'current().grading_status="submitted"',
        'state.settings.fee=200', 'state.settings.min_gain=400', 'state.library+="-changed"',
        'state.home={...state.home,source:{...state.home.source,key:"other"}}',
        'state.cards=[{...current()}]', 'state={...state}', 'state.jobs={...state.jobs,revision:"newer"}']) {
      start();
      const task = aiGradeCurrentCard();
      run(update);
      deliver();
      await task;
      assert.equal(run("current().edit_version"),"before",update);
      assert.ok(run("refreshPending && !aiGradingCard"));
    }
    start();
    const duringRead = aiGradeCurrentCard(), reading = run("refresh()");
    deliver();
    await duringRead;
    assert.equal(run("current().edit_version"),"before");
    finishRead(response({...page.beforeGrade,cards:[{...before,edit_version:"newer",price_ungraded:"148"}]}));
    await reading;
    assert.equal(run("current().edit_version"),"newer");
    start();
    const heldGrade = aiGradeCurrentCard(), timer = run("hold(2000); held");
    deliver();
    await settled();
    run('state.cards=[{...current(),edit_version:"during-click"}]');
    timers[timer - 1]();
    await heldGrade;
    assert.equal(run("current().edit_version"),"during-click");
    // The write might have succeeded even when its reply and the first
    // recovery read both failed. Only repeat the read.
    start();
    const attempts = [];
    page.fetch = async url => {
      attempts.push(url);
      if (attempts.length <= 2) throw new TypeError("Lost response");
      // The bundled preview starts with two unknown service states. Give
      // this recovery read explicit results so only the write and retry run.
      return response({...page.beforeGrade,cards:[reply],
        reader:{...page.beforeGrade.reader,reachable:false},grader:{...page.beforeGrade.grader,reachable:false}});
    };
    await aiGradeCurrentCard();
    await run("tick()");
    assert.ok(run("refreshPending && current().edit_version === 'before'"));
    await run("tick()");
    assert.deepEqual(attempts,[gradePath,"/api/state","/api/state"]);
    assert.ok(run("!refreshPending && current().edit_version === 'grade-reply'"));
    run("state=beforeGrade");
    page.fetch = ordinary;
    report.gradeHolds = {held:true, selected:posted[0][1].card_ids, lateIgnored:true};
    // A valid return belongs to its original pair of images, even on two copies of one printing.
    const {historyState,gradingPanel,refreshGradingHistory,cardLocation} =
      run("({historyState,gradingPanel,refreshGradingHistory,cardLocation})");
    const dialog = $("activity-history"), history = element("certificate");
    const sent = {id:"record",status:"returned",submitted:"2026-01-01",verified_date:"2026-02-01",
      reference:"Order A",card_id:"item",year:"1973",brand:"TOPPS",player:"HOWARD STEVENS",card_number:"288",
      grade:"6",certificate:"01020304",evidence:"PSA holder",ai_grade:"7"};
    const row = {...allowed,card_id:"item",grading_status:"returned",grading_conflict:"",
      capture_id:"scan",specimen_id:"physical",location:{title:"PSA 6 · Box 3"},
      review_summary:{recommendation:"PSA 6",reason:"Certificate 01020304"}};
    const info = {card_id:"item",original_card_id:"item",specimen_id:"physical",capture_id:"scan",
      records:[sent],captures:[{card_id:"item",capture_id:"scan"}],version:"frozen",blocked:""};
    const allHistory = node => node && typeof node === "object" ? [node,...node.children.flatMap(allHistory)] : [];
    const collapsed = node => node.tagName === "DETAILS" && !node.open ? "" :
      typeof node === "object" ? node.children.map(collapsed).join(" ") : String(node);
    const setHistory = card => {
      page.forHistory = card;
      run("state={...beforeGrade,cards:[forHistory]}");
    };
    const preview = async (card,change = {}) => {
      setHistory(card);
      page.fetch = async url => {
        assert.equal(url, "/api/grading?card_id=item");
        return response({...info,...change});
      };
      await gradingPanel(history,card);
    };
    dialog.open = true;
    historyState.card = "item";
    await preview(row);
    assert.match(collapsed(history),/PSA 6.*Howard Stevens.*01020304/);
    assert.ok(FILTER_TESTS.returned(row));
    const dispute = {...row,grading_status:"conflict",grading_conflict:"Check this original submission."};
    setHistory(dispute);
    refreshGradingHistory();
    assert.match(words(history), /Reload grading history/);
    assert.doesNotMatch(words(history),/PSA 6|01020304/);
    for (const card of [dispute,{...dispute,player:"DICK HIMES",card_number:"303"},
      {...row,grading_conflict:undefined},{...row,grading_conflict:"Conflict"}]) {
      await preview(card);
      assert.ok(!FILTER_TESTS.returned(card) && requiresNonFeeder(card) && aiGradingPaused(card));
      assert.equal(gradeSummary(card).recommendation, "Check PSA history");
      assert.equal(cardLocation(card),"Check PSA history · Box 3");
      assert.doesNotMatch(collapsed(history),/PSA 6|01020304|estimate at submission|Record another submission/);
      assert.match(collapsed(history),/Earlier submission.*Howard Stevens.*#288.*item/);
      assert.match(words(allHistory(history).find(n => n.tagName === "DETAILS")),/PSA 6.*01020304/);
      const reviewVoid = allHistory(history).find(n => n.tagName === "BUTTON" && words(n).includes("voiding"));
      reviewVoid.onclick();
      assert.match(words(history),/Only void a record entered in error/);
      assert.ok(allHistory(history).some(n => n.type === "checkbox" && n.required && !n.checked));
    }
    await preview(row,{blocked:"Check both saved faces."});
    assert.doesNotMatch(collapsed(history),/PSA 6|01020304|Record another submission/);
    await preview(row,{specimen_id:"other",blocked:"This scan has a separate grading history.",captures:[]});
    assert.match(collapsed(history),/Separate history for this scan.*Earlier submission/);
    assert.doesNotMatch(collapsed(history),/PSA 6|01020304|Record another submission/);
    allHistory(history).find(n => n.tagName === "BUTTON" && words(n).includes("voiding")).onclick();
    assert.match(words(history),/Check the rescan link first/);
    await preview(row,{specimen_id:"other"});
    assert.doesNotMatch(words(history),/PSA 6|01020304/);
    await preview(row,{capture_id:"other"});
    assert.match(words(history),/card changed/);
    assert.doesNotMatch(words(history),/PSA 6|01020304/);
    for (const malformed of [{captures:[{}]}, {captures:[...info.captures,...info.captures]},
      {captures:[{card_id:"item",capture_id:"another"}]}, {records:[sent,sent]},
      {records:[{...sent,id:""}]}, {records:[{...sent,status:"unknown"}]}, {version:""},
      {specimen_id:"other",blocked:"Warning",captures:[...info.captures]},
      {specimen_id:"other",blocked:"Warning",captures:[],records:[{...sent,card_id:"wrong"}]}]) {
      await preview(row,malformed);
      assert.match(words(history),/card changed/);
      assert.doesNotMatch(words(history),/PSA 6|01020304|[Vv]oid|Record returned/);
    }
    const sentOnly = {...sent,status:"submitted",grade:"",certificate:""};
    await preview(row,{records:[sentOnly]});
    assert.doesNotMatch(words(history),/Record returned|[Vv]oid|Record another submission/);
    const waiting = {...row,grading_status:"submitted",grading_conflict:"Check this original submission.",
      location:{title:"At PSA · Check PSA history · Box 3"}};
    await preview(waiting,{records:[sentOnly],blocked:waiting.grading_conflict});
    assert.equal(cardLocation(waiting),"At PSA · Check PSA history · Box 3");
    assert.equal(gradeSummary(waiting).recommendation,"At PSA · Check PSA history");
    assert.ok(FILTER_TESTS.submitted(waiting) && requiresNonFeeder(waiting) && aiGradingPaused(waiting));
    assert.doesNotMatch(words(history),/Record returned/);
    assert.match(words(history),/Review voiding/);
    await preview({...waiting,grading_conflict:""},{records:[sentOnly]});
    assert.match(words(history),/Record returned grade/);
    setHistory(row);
    let finishHistory;
    page.fetch = () => new Promise(resolve => { finishHistory = () => resolve(response(info)); });
    const staleHistory = gradingPanel(history,row);
    setHistory(dispute);
    refreshGradingHistory();
    finishHistory();
    await staleHistory;
    assert.match(words(history), /Reload grading history/);
    assert.doesNotMatch(words(history),/PSA 6|01020304/);
    dialog.open = false;
    historyState.panel = null;
    historyState.card = "";
    run("state=beforeGrade");
    page.fetch = ordinary;
    report.returnHistory = {conflicts:4, historicalOnly:true, changedWhileOpen:true};
    // Matching both source files can point to a third record. Only the two
    // explicitly compared versions may enter a decision.
    const compare = run("renderDuplicateCompare"), dup = $("dup-compare");
    const previousConnection = run("({libraryChanged,refreshPending})");
    run("libraryChanged=refreshPending=false");
    const first = {...allowed,card_code:"1981-FLEER-72-TEST",card_id:"design",edit_version:"v1",same_as:"",duplicate:""};
    const earlier = {...first,card_id:"files",same_as:"design",edit_version:"v2"};
    const copy = {...first,card_id:"again",same_as:"design",same_files_as:"files",edit_version:"v3"};
    const setGroup = (a,b,c) => {
      page.group = [a,b,c];
      run("state={...beforeGrade,home:{source:{key:'private-copy-review'}},cards:group};selected='again'");
      compare(c);
    };
    const action = name => allHistory(dup).find(n => n.tagName === "BUTTON" && words(n) === name);
    setGroup(first,earlier,copy);
    assert.match(words(dup),/Physical copy unconfirmed.*files.*different record/);
    assert.ok(action("View files"));
    const shownImages = allHistory(dup).filter(n => n.tagName === "IMG");
    assert.equal(shownImages.length,4);
    for (const id of ["design","again"]) for (const face of ["Front","Back"]) {
      assert.equal(shownImages.filter(n => n.alt.includes(id) && n.alt.endsWith(face)).length,1);
    }
    const confirmations = [], checkedCopies = [];
    let moved = "";
    page.fetch = async (url,opts) => {
      if (url === "/api/rescans/alignment?card_id=again&target_id=design") {
        assert.equal(opts.redirect,"error");
        assert.equal(opts.cache,"no-store");
        if (moved === "network") throw Error("No reply");
        if (moved === "invalid") return response({half_turn:["left"]});
        if (moved === "print" || moved === "shift") return response({half_turn:[],
          [moved === "print" ? "print_conflict" : "unaligned"]:["back"]});
        if (moved === "detached") dup.replaceChildren();
        return response({half_turn:[], lateral_versions:{scan:"v3",target:"v1"},
          lateral_print:{front:{offset_mm:0.3,range_mm:[0.2,0.4]},back:{offset_mm:-0.4,range_mm:[-0.5,-0.3]}}});
      }
      if (url === "/api/ping") {
        assert.equal(opts.redirect,"error");
        assert.equal(opts.headers["X-Card-Library"],"private-copy-review");
        checkedCopies.push(moved);
        if (moved === "file") run("state.cards=[group[0],group[1],{...group[2],image_revision:'turned'}]");
        if (moved === "left") run("selected=null");
        if (moved === "close") dup.replaceChildren();
        if (moved === "lost") dup.querySelectorAll("img")[1].onerror();
        if (moved === "switched") dup.querySelectorAll("img")[1].src = "other";
        if (moved === "substituted") dup.querySelectorAll("img")[1].currentSrc = "other";
        if (moved === "waiting") dup.querySelectorAll("img")[1].complete = false;
        return response({ok:true,app:"card-grading",version:1,rescan_positions_v1:moved !== "old",
          library_key:moved === "changed" ? "elsewhere" : "private-copy-review"});
      }
      if (url === "/api/duplicates/confirm") {
        assert.equal(opts.redirect,"error");
        confirmations.push(JSON.parse(opts.body));
        return response({changed:0,to_confirm:1,activity_id:"confirmed"});
      }
      if (url === "/api/state") return response({...page.beforeGrade,home:{...page.beforeGrade.home,
        source:{key:"private-copy-review"}},cards:page.group});
      return ordinary(url,opts);
    };
    assert.ok(!action("Confirm rescan"));
    assert.ok(action("Same card").disabled);
    run("libraryChanged=true");
    await action("Separate copy").onclick();
    assert.deepEqual(confirmations,[]);
    run("libraryChanged=false");
    action("Same card").onclick();
    assert.ok(!action("Confirm rescan"));
    for (let n = 0; n < 4; n++) {
      setGroup(first,earlier,copy);
      finishComparison(dup,n);
      assert.ok(action("Same card").disabled);
    }
    for (moved of ["network","invalid","print","shift","detached"]) {
      setGroup(first,earlier,copy);
      finishComparison(dup);
      await settled();
      if (moved === "detached") assert.ok(!action("Same card"));
      else {
        assert.ok(action("Same card").disabled);
        assert.ok(action("Separate copy"));
        assert.doesNotMatch(words(dup),/Print position on the paper/);
        assert.match(allHistory(dup).map(n=>n.textContent).join(" "),/Could not compare|Printed details disagree|does not align/);
      }
    }
    moved = "";
    for (const missing of [{card_code:""}, {card_code:"  "}, {back_file:"f.jpg"}, {front_file:" "},
        {rescan_blocked:"Same load"}, {protection:"manual"}, {grade_review:{action:"verify"}}]) {
      setGroup({...first,...missing},earlier,{...copy,...missing});
      assert.ok(!action("Same card"));
    }
    setGroup(first,earlier,copy);
    finishComparison(dup);
    assert.ok(action("Same card").disabled);
    await settled();
    assert.match(words(dup),/Print position on the paper/);
    assert.ok(!action("Same card").disabled);
    action("Same card").onclick();
    assert.ok(action("Confirm rescan"));
    assert.deepEqual(confirmations,[]);
    run("state.cards=[{...group[0],edit_version:'changed'},group[1],group[2]]");
    await action("Confirm rescan").onclick();
    assert.deepEqual(confirmations,[]);
    setGroup(first,earlier,{...copy,back_file:""});
    assert.ok(!action("Same card"));
    const outdated = ["old","changed","file","left","close","lost","switched","substituted","waiting"];
    for (moved of outdated) {
      run("libraryChanged=refreshPending=false");
      setGroup(first,earlier,copy);
      finishComparison(dup);
      await settled();
      action("Same card").onclick();
      await action("Confirm rescan").onclick();
      assert.deepEqual(confirmations,[]);
    }
    assert.deepEqual(checkedCopies,outdated);
    moved = "";
    run("libraryChanged=refreshPending=false");
    setGroup(first,earlier,copy);
    finishComparison(dup);
    await settled();
    action("Same card").onclick();
    const confirmTwice = action("Confirm rescan");
    await Promise.all([confirmTwice.onclick(),confirmTwice.onclick()]);
    assert.deepEqual(confirmations,[{library_key:"private-copy-review",card_ids:["again"],
      _versions:{again:"v3"},duplicate:"rescan",comparison:{design:"v1"}}]);
    run("state=beforeGrade;selected=null");
    page.fetch = ordinary;
    report.replayHint = {compared:4,staleIgnored:true,target:"design"};

    // A previous link can contain two distinct positions from one feed and
    // another pass that belongs to neither position with any certainty.
    const center = $("scan-center"), content = $("center-content");
    run("libraryChanged=refreshPending=false");
    const centerAction = title => allHistory(content).find(n => n.tagName === "BUTTON" && words(n) === title);
    const plan = {members:["again","design","files"],counted:["design","files"],unassigned:["again"]};
    const members = [first,earlier,copy].map(c => ({...c,position_conflict:true,position_review:plan,
      rescan_blocked:"Positions 1 and 2 were fed separately."}));
    const activeGroup = rows => {
      page.reviewRows = rows;
      run("state={...beforeGrade,home:{source:{key:'private-positions'}},rescan_center:[],cards:reviewRows}; openCenter('matches')");
    };
    center.showModal = () => { center.open = true; };
    center.close = () => { center.open = false; };
    const refused = [
      members.slice(1),
      [...members, members[1]],
      members.map((c,i) => i ? c : {...c,edit_version:" "}),
      members.map((c,i) => i ? c : {...c,position_review:{...plan,members:"broken"}}),
      members.map(c => ({...c,position_review:null})),
      members.map(c => ({...c,position_review:{...plan,unassigned:["design"]}})),
      [...members, {...copy,card_id:"other",position_review:{...plan,members:["files","other"]}}],
    ];
    for (const rows of refused) {
      activeGroup(rows);
      centerAction("Check positions").onclick();
      assert.ok(!centerAction("Review separation"));
      assert.match(words(content),/Check Activity and the saved catalogue/);
    }
    const moves = [], checks = [];
    let change = "";
    const prompt = () => {
      activeGroup(members);
      assert.equal(allHistory(content).filter(n => n.tagName === "BUTTON" && words(n)==="Check positions").length,1);
      centerAction("Check positions").onclick();
      assert.match(words(content), /Counted separately · 2.*design.*Storage.*files.*Unassigned.*again.*Excluded from totals/);
      assert.ok(!centerAction("Confirm separation"));
      centerAction("Review separation").onclick();
      return centerAction("Confirm separation");
    };
    page.fetch = async (path,options) => {
      if (path === "/api/state") {
        if (change === "offline") throw new Error("Lost refresh");
        return response({...page.beforeGrade,home:{...page.beforeGrade.home,source:{key:"private-positions"}},
          rescan_center:[],cards:[first,earlier,copy]});
      }
      if (path !== "/api/ping" && path !== "/api/rescans/reopen") return ordinary(path,options);
      assert.equal(options.redirect,"error");
      assert.equal(options.headers["X-Card-Library"],"private-positions");
      if (path === "/api/ping") {
        checks.push(options.cache);
        if (change === "close") center.close();
        if (change === "revision") run("state.cards=reviewRows.map(c => ({...c,edit_version:'edited'}))");
        if (change === "edit") run("cardEdits.set('files',{})");
        if (change === "order") run("state.cards=reviewRows.map(c => ({...c,position_review:{...c.position_review,counted:['files','design']}}))");
        return response({ok:true,version:1,app:"card-grading",rescan_positions_v1:change !== "old",
          library_key:change === "library" ? "another" : "private-positions"});
      }
      assert.equal(options.method,"POST");
      moves.push(JSON.parse(options.body));
      if (change === "rejected") return {ok:false,status:409,json:async () => ({error:"Copies changed"})};
      if (change === "unknown") return response({});
      return response({counted:plan.counted,unassigned:plan.unassigned,activity_id:"receipt"});
    };
    for (change of ["old","library","close","edit","order","revision"]) {
      await prompt().onclick();
      run("cardEdits.delete('files')");
      assert.equal(moves.length,0);
    }
    assert.deepEqual(checks,Array(6).fill("no-store"));
    const pendingSeparation = prompt();
    run("libraryChanged=true");
    await pendingSeparation.onclick();
    assert.equal(moves.length,0);
    assert.equal(checks.length,6);
    run("libraryChanged=false");
    for (const [what,message] of [["rejected",/Copies changed/],["unknown",/No receipt arrived/],
        ["offline",/Copies separated.*Reload/],["ok",/Separated.*design, files.*Still to match.*again/]]) {
      change = what;
      const submit = prompt(), count = moves.length;
      await Promise.all([submit.onclick(),submit.onclick()]);
      assert.equal(moves.length,count+1);
      assert.match($("center-message").textContent,message);
      assert.deepEqual(moves.at(-1),{library_key:"private-positions",card_ids:plan.members,
        _versions:{again:"v3",design:"v1",files:"v2"},position_review:plan});
      assert.ok(!centerAction("Confirm separation"));
    }
    center.close();
    page.previousConnection = previousConnection;
    run("({state,selected}=beforeHoldFixture);({libraryChanged,refreshPending}=previousConnection);" +
        'selectedIds.clear(); beforeHoldFixture.ids.forEach(id=>selectedIds.add(id)); $("tbatch").value=beforeHoldFixture.box');
    delete page.beforeHoldFixture;
    page.fetch = ordinary;
    report.positionReview = {held:refused.length,aborted:7,requests:moves.length};
  }
  if ((flags.includes("--local-reader") || flags.includes("--workspace")) && !errors.length) {
    await require("./local_rescan_reader.js")({page, getElementById, words, settled,
      run:script => vm.runInContext(script, page)});
  }
  if (flags.includes("--local-reader") && !errors.length) {
    const run = script => vm.runInContext(script, page), $ = getElementById;
    const modal = $("identity-review"), filters = $("identity-filters"), body = $("identity-body");
    const all = node => node && typeof node === "object" ? [node, ...node.children.flatMap(all)] : [];
    const button = (parent = filters, name = "local") => all(parent).find(n => n.dataset.read === name);
    const message = () => $("identity-message").textContent;
    modal.showModal = () => { modal.open = true; };
    modal.close = () => { modal.open = false; modal.onclose(); };
    filters.querySelectorAll = selector => selector === "select" ? filters.children.filter(n => n.tagName === "SELECT") : [];
    modal.querySelectorAll = selector => selector === "[data-read]" ?
      [...all(filters), ...all(body)].filter(n => n.dataset.read) : [];
    const item = (n, props) => ({card_id:"local-" + n, version:"v" + n, status:"waiting", read:false,
      check_pair:false, can_read:true, can_read_local:true, ...props});
    const target = n => ({card_id:"local-" + n, version:"v" + n});
    const queue = {confirmed:0, items:[item(1), item(2), item(3), item(4,{check_pair:true}), item(5,{read:true}),
      item(6,{status:"later"}), item(7,{status:"review"}), item(8,{status:"suggested"}), item(9,{status:undefined}),
      item(10,{can_read_local:"yes"}), item(11,{can_read_local:false}), item(12,{version:"  "}), item(13,{version:7})]};
    const live = {...state, identity_queue:queue, jobs:{...state.jobs, scan:null, work:null},
      cards:queue.items.map(({card_id}) => ({...state.cards[0], card_id, batch:card_id === "local-2" ? "B" : "A"}))};
    const ordinary = page.fetch, posts = [], stops = [];
    const reply = (data, status = 200) => ({ok:status === 200, status, json:async () => JSON.parse(JSON.stringify(data))});
    const job = {number:31, kind:"identities", name:"Local read", lane:"work", state:"running",
      message:"Reading", cancellable:true, done:1, total:2, log:[]};
    let onPost, release, oldState, holdState = false, failState = false, holdJobs = false, oldJobs, onStop;
    page.fetch = async (url, options = {}) => {
      if (url === "/api/state") {
        if (holdState) {
          holdState = false;
          const previous = reply(JSON.parse(JSON.stringify(live)));
          return new Promise(resolve => { oldState = () => resolve(previous); });
        }
        if (failState) { failState = false; throw new TypeError("State unavailable"); }
        return reply(live);
      }
      if (url === "/api/jobs" && holdJobs) {
        holdJobs = false;
        const previous = reply(JSON.parse(JSON.stringify(live.jobs)));
        return new Promise(resolve => { oldJobs = () => resolve(previous); });
      }
      if (url === "/api/jobs") return reply(live.jobs);
      if (url.startsWith("/api/identities?")) {
        const current = queue.items.find(i => url.endsWith("=" + i.card_id));
        return reply({...current, fields:{}, facts:[], candidates:[], front_rotation:0, back_rotation:0});
      }
      if (url === "/api/cancel") {
        stops.push(JSON.parse(options.body));
        assert.equal(options.redirect, "error");
        assert.equal(options.headers["X-Card-Library"], state.home.source.key);
        return onStop();
      }
      if (!options.method) return ordinary(url, options);
      posts.push({url, options, body:JSON.parse(options.body)});
      return onPost();
    };
    // Other harness scenes can leave a selection that is absent from this synthetic library.
    await run('selected=null; selectedIds.clear(); refresh()');
    await run('openIdentities("waiting", "local-1")');
    assert.equal(button(), undefined);
    assert.equal(button(body), undefined);
    assert.match(words(filters), /Read [0-9]+ missing/);
    assert.match(words(button(filters,"batch")), /across all boxes/);
    assert.equal(words(button(body,"single")), "Read this card");
    queue.local_reader = true;
    await run("refresh()");
    assert.match(words(button()), /3 unread/);
    assert.match(words(filters), /Apple Vision.*both sides.*library Mac.*stay there.*saved and priced automatically.*local guide.*review.*No AI grading or scanning/);
    assert.match(words(button(filters,"batch")), /with model/);
    assert.match(words(button(body,"single")), /with model/);
    const oldBox = button(), oldModelBox = button(filters, "batch"), oldSingle = button(body, "single");
    filters.children[0].value = "A";
    filters.children[0].onchange();
    await settled();
    const beforeSelection = posts.length;
    await oldModelBox.onclick();
    await oldSingle.onclick();
    assert.equal(posts.length, beforeSelection);
    assert.match(words(button(filters, "batch")), /in this box/);
    await oldBox.onclick();
    assert.match(message(), /changed/);
    assert.match(words(button()), /2 unread/);
    const stale = button(body);
    for (const change of ['state.identity_queue.items[0].version="new"', 'state.identity_queue.items[0].check_pair=true',
        'state.identity_queue.local_reader=false', 'state.home.source.key="other"']) {
      const saved = button();
      run(change);
      await saved.onclick();
      await stale.onclick();
      await run("refresh()");
    }
    run("pollErrors=3");
    await button().onclick();
    run("pollErrors=0; idReview.editing=true");
    await button().onclick();
    run("idReview.editing=false");
    assert.equal(posts.length, 0);
    onPost = () => new Promise(resolve => { release = resolve; });
    holdJobs = true;
    const idlePoll = run("tick()");
    const pending = button().onclick();
    assert.ok(button().disabled && filters.children[0].disabled);
    filters.children[0].value = "B";
    filters.children[0].onchange();
    assert.equal(filters.children[0].value, "A");
    await button().onclick();
    assert.equal(posts.length, 1);
    assert.deepEqual(posts[0].body, {batch:"A", targets:[target(1),target(3)]});
    live.jobs.work = job;
    release(reply(job));
    await pending;
    failState = true;
    oldJobs();
    await idlePoll;
    failState = false;
    const [progress,bar,stop] = $("identity-progress").children;
    assert.equal(progress.textContent, "Reading 1 of 2");
    assert.equal(bar.value, 1);
    assert.ok(!stop.hidden && button().disabled);
    let acknowledge;
    onStop = () => new Promise(resolve => { acknowledge = resolve; });
    const previousStop = stop.onclick, stopping = previousStop();
    assert.ok(stop.disabled);
    await previousStop();
    assert.deepEqual(stops, [{lane:"work", number:31}]);
    live.jobs.work = {...job, state:"done", message:"Saved exact matches."};
    queue.items = [item(2)];
    queue.external_reader = false;
    const accepted = {read_by:"Mac", read_source:"device", card_code:"saved", duplicate:"", second_look:""};
    live.cards = live.cards.slice(0,3).map(c => c.batch === "A" ? {...c, ...accepted} : c);
    failState = true;
    await run("tick()");
    assert.equal(message(), "Saved exact matches.");
    acknowledge(reply(job));
    await stopping;
    assert.equal(run("lanes.work.state"), "done");
    assert.ok(stop.hidden && button().disabled);
    await button().onclick();
    await run("tick()");
    assert.equal(posts.length, 1);
    assert.equal(filters.children[0].value, "A");
    assert.equal(button(), undefined);
    modal.close();
    await run('openIdentities()');
    assert.equal(filters.children[0].value, "A");
    assert.equal(progress.textContent, "2 identified on Mac · 0 left");
    assert.deepEqual([bar.value,bar.max], [2,2]);
    assert.equal(button(), undefined);
    modal.close();
    await run('inboxDialog.open=true; openIdentities("waiting","local-2")');
    run("inboxDialog.open=false");
    assert.ok(filters.hidden && button(body));
    assert.match(words(body), /Apple Vision/);
    assert.equal(button(body,"single"), undefined);
    assert.equal(button(filters,"batch"), undefined);
    for (const [replyOnce, notice] of [
      [() => reply({error:"Cards changed."},409), /Cards changed/],
      [() => reply({error:"Sign in again."},401), /Sign in again/],
      [() => ({...reply(job), redirected:true}), /confirm/],
      [() => reply({...job, lane:"scan"}), /confirm/],
      [() => { throw new TypeError("lost response"); }, /confirm/]
    ]) {
      const before = posts.length;
      onPost = replyOnce;
      await button(body).onclick();
      assert.match(message(), notice);
      assert.ok(button(body).disabled);
      await button(body).onclick();
      await run("tick()");
      assert.equal(posts.length, before + 1);
      assert.deepEqual(posts.at(-1).body, {batch:"B", targets:[target(2)]});
      assert.ok(!button(body).disabled);
    }
    // A request begun before an ambiguous POST cannot confirm its outcome or clear its retry.
    holdState = true;
    const staleState = run("refresh()");
    await button(body).onclick();
    oldState();
    await staleState;
    assert.ok(button(body).disabled && run("refreshPending"));
    await run("tick()");
    assert.ok(!button(body).disabled);
    onPost = () => reply(live.jobs.work = {...job, number:32, total:1, done:0});
    await button(body).onclick();
    assert.ok(!$("identity-progress").hidden && !stop.hidden);
    await previousStop();
    assert.equal(stops.length, 1);
    onStop = () => reply({error:"This job changed."},409);
    await stop.onclick();
    assert.match(message(), /job changed/);
    assert.ok(!stop.disabled && !stop.hidden);
    live.jobs.work = {...live.jobs.work, state:"failed", problem:"Vision unavailable."};
    await run("tick()");
    assert.match(message(), /Vision unavailable/);
    assert.ok(stop.hidden && !button(body).disabled);
    onPost = () => reply(live.jobs.work = {...job, number:331, state:"failed", message:"Permission denied."});
    await button(body).onclick();
    assert.match(message(), /Permission denied/);
    assert.ok(button(body).disabled);
    await run("tick()");
    assert.ok(!button(body).disabled);
    onPost = () => reply(live.jobs.work = {...job, number:332});
    await button(body).onclick();
    live.jobs.work = {...job, number:333, kind:"prices"};
    await run("tick()");
    assert.match(message(), /no longer the current job/);
    assert.ok(stop.hidden);
    live.jobs.work = null;
    await run("tick()");
    assert.ok(!run("refreshPending") && !button(body).disabled);

    // Same library, same work number, new server. Both Stop buttons belong to one receipt.
    const read = letter => ({...job, number:1, request_id:"mac:" + letter.repeat(32)});
    const stopBody = read => ({lane:"work", number:read.number, request_id:read.request_id});
    const stripStop = () => all($("activity")).find(n => n.tagName === "BUTTON" && words(n) === "Stop");
    const firstRead = read("a"), nextRead = read("b");
    onPost = () => reply(live.jobs.work = firstRead);
    await button(body).onclick();
    const oldReviewStop = stop.onclick, oldStripStop = stripStop().onclick;
    const oldRow = $("activity").children.find(n => n.dataset.job.startsWith("work ")).dataset.job;
    const previousCount = stops.length;
    onStop = () => new Promise(resolve => { acknowledge = resolve; });
    const firstStop = oldReviewStop();
    await oldStripStop();
    assert.deepEqual(stops.slice(previousCount), [stopBody(firstRead)]);
    live.jobs.work = nextRead;
    await run("tick()");
    assert.match(message(), /no longer the current job/);
    assert.ok(!stop.disabled && !stop.hidden);
    assert.ok(!$("activity").children.some(n => n.dataset.job === oldRow));
    await oldReviewStop();
    await oldStripStop();
    assert.equal(stops.length, previousCount + 1);
    acknowledge(reply(firstRead));
    await firstStop;
    assert.equal(run("lanes.work.request_id"), nextRead.request_id);
    // A stale cancellation response cannot make the current Stop look accepted.
    onStop = () => reply(firstRead);
    await stop.onclick();
    assert.match(message(), /confirm Stop/);
    assert.ok(!stop.disabled);
    assert.deepEqual(stops.at(-1), stopBody(nextRead));
    modal.close();
    onStop = () => new Promise(resolve => { acknowledge = resolve; });
    const stripRequest = stripStop().onclick();
    assert.deepEqual(stops.slice(previousCount + 1), [stopBody(nextRead), stopBody(nextRead)]);
    live.jobs.work = {...nextRead, state:"done"};
    await run("tick()");
    acknowledge(reply(nextRead));
    await stripRequest;
    assert.equal(run("lanes.work.state"), "done");

    // Dismissing one receipt must not hide another at the same job number.
    const doneRow = $("activity").children.find(n => n.dataset.job.includes(nextRead.request_id));
    assert.ok(doneRow);
    all(doneRow).find(n => n.tagName === "BUTTON" && words(n) === "\u00d7").onclick();
    assert.ok(!$("activity").children.some(n => n.dataset.job.includes(nextRead.request_id)));
    live.jobs.work = {...firstRead, state:"done"};
    await run("tick()");
    assert.ok($("activity").children.some(n => n.dataset.job.includes(firstRead.request_id)));

    // The preview button came from a different work job. Reusing #1 for a read
    // between paint and click must not send Stop to the new job.
    const stopCount = stops.length;
    const preview = $("scan-center");
    preview.showModal = () => { preview.open = true; };
    preview.close = () => { preview.open = false; preview.onclose(); };
    run('centerPage("history"); centerState.job = {number:1, kind:"preview", lane:"work", state:"running"}; reviewProgress(centerState.job)');
    const previewStop = all(run("centerContent")).find(n => n.tagName === "BUTTON" && words(n) === "Stop preview");
    assert.ok(previewStop);
    run('lanes.work = {...lanes.work, state:"running"}');
    onStop = () => reply(firstRead);
    await previewStop.onclick();
    assert.equal(stops.length, stopCount);
    run("centerDialog.close()");
    await run("tick()");

    // A delayed start receipt cannot be merged with a different read of the same number.
    await run('openIdentities("waiting","local-2")');
    onPost = () => new Promise(resolve => { release = resolve; });
    const slowStart = button().onclick();
    live.jobs.work = read("c");
    await run("tick()");
    release(reply(read("d")));
    await slowStart;
    assert.match(message(), /confirm the Mac read/);
    assert.equal(run("lanes.work.request_id"), live.jobs.work.request_id);
    live.jobs.work = null;
    await run("tick()");
    modal.close();
    queue.items = Array.from({length:501}, (_,i) => item(i+1));
    live.cards = queue.items.map(({card_id}) => ({...state.cards[0], card_id, batch:"A"}));
    await run("refresh()");
    await run('openIdentities("waiting","local-1")');
    assert.match(words(button()), /first 500/);
    onPost = () => new Promise(resolve => { release = resolve; });
    const late = button().onclick();
    assert.deepEqual(posts.at(-1).body, {batch:"", targets:Array.from({length:500}, (_,i) => target(i+1))});
    live.jobs.work = {...job, number:33, state:"done", message:"499 identified. 1 skipped.", problem:"1 skipped. Check images."};
    await run("tick()");
    release(reply({...job, number:33}));
    await late;
    await settled();
    assert.equal(run("lanes.work.state"), "done");
    assert.equal(message(), "499 identified. 1 skipped. Check images.");
    modal.close();
    // A coded but disputed pair and a second look must never inflate the accepted count.
    queue.items = [item(1,{read:true,status:"review"}), item(2,{check_pair:true,read:true}),
      item(3,{can_read_local:false})];
    live.cards = live.cards.slice(0,6).map((c,i) => ({...c, ...accepted, card_code:i===0 || i===2 ? "" : "saved",
      ...(i===2 ? {protection:"manual",batch:"Protected"} : i===4 ? {read_by:"hand"} : i===5 ? {duplicate:"rescan"} : {})}));
    await run("refresh()");
    await run('openIdentities("active")');
    assert.equal(progress.textContent, "1 identified on Mac · 1 identified by hand · 3 left · 1 draft · 1 conflict · 1 protected");
    assert.deepEqual([bar.value,bar.max], [2,5]);
    filters.children[0].value = "Protected";
    filters.children[0].onchange();
    await settled();
    assert.equal(progress.textContent, "1 left · 1 protected");
    assert.ok(!button() && !button(body) && !button(filters,"batch") && !button(body,"single"));
    modal.close();
    // A strict Mac process must not offer automatic model work or broaden
    // the selected box. Opening the review never starts the reader.
    const sent = posts.length;
    live.mac_reader_only = queue.mac_reader_only = true;
    queue.external_reader = false;
    queue.items = [item(1),item(2)];
    live.cards = live.cards.slice(0,2).map((c,idx) => ({...c, batch:idx ? "B" : "A", card_code:""}));
    await run("refresh()");
    $("tbatch").value = "B";
    run("renderProcessing(); renderPipeline()");
    const external = ["auto-option","auto-option-tools","servers","online-prices","pstep-grade","identify","identifyall","process"];
    for (const id of external) assert.equal($(id).hidden, true, id);
    assert.match($("manual-reader").textContent,/Mac reader only/);
    assert.match($("price-source").textContent,/on this Mac/);
    assert.ok(!$("review-on-mac").hidden && !$("review-on-mac").disabled);
    await $("review-on-mac").onclick();
    assert.equal(run("idReview.box"), "B");
    assert.match(words(button()), /1 unread/);
    assert.equal(run("JSON.stringify(localReadPlan().body)"), JSON.stringify({batch:"B",targets:[target(2)]}));
    assert.ok(!button(filters,"batch") && !button(body,"single"));
    assert.equal(posts.length, sent);
    modal.close();
    await checkMacSession(live, external);
    live.mac_reader_only = queue.mac_reader_only = false;
    queue.external_reader = true;
    await assert.rejects(run("refresh()"), /Mac reader only/);
    assert.ok(run("libraryChanged && state.mac_reader_only"));
    for (const id of external) assert.equal($(id).hidden, true, id);
    live.mac_reader_only = queue.mac_reader_only = true;
    queue.external_reader = false;
    await $("reconnect").onclick();
    assert.ok(run("!disconnected() && state.mac_reader_only"));
    for (const {url, options} of posts) {
      assert.equal(url, "/api/identities/local/v1");
      assert.equal(options.method, "POST");
      assert.equal(options.redirect, "error");
      assert.equal(options.headers["X-Card-Library"], state.home.source.key);
      assert.equal(options.headers["Content-Type"], "application/json");
    }
    report.localReader = {box:posts[0].body, stop:stops[0], localOnly:true, failedReceipts:6, limit:posts.at(-1).body.targets.length};
    page.fetch = ordinary;
  }
  if ((flags.includes("--identity-faces") || flags.includes("--workspace")) && !errors.length) {
    await require("./identity_faces.js")({page, getElementById, words, timers, settled,
      run:script => vm.runInContext(script, page)});
  }
  if ((flags.includes("--shared-review") || flags.includes("--identity-faces") || flags.includes("--workspace")) && !errors.length) {
    await require("./shared_review_states.js")({page, getElementById, words, timers, settled,
      run:script => vm.runInContext(script, page)});
  }
  if (flags.length && feedRequests.length) report.feedRequests = feedRequests;
  report.errors = errors;
  if (errors.length) process.exitCode = 1;
  process.stdout.write(JSON.stringify(report));
})().catch(error => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
