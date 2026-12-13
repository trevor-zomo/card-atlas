// Loads the web page's scripts as a browser does (one after the other, in one global scope) against a
// stand-in for the page, and reports what came of it as JSON. Used by tests/test_app.py: no test opened the
// page before, and a script that stopped while it loaded went unnoticed.
//
//   node page_harness.js <app_static folder> <state.json> [--fail-first] [--boundary <responses.json>] [--inspection <history.json>]
//
// The stand-in keeps what the scripts set on an element (hidden, value, textContent ...) and lets every
// other thing they do to the page pass. ``--fail-first`` has the first request fail, as when the server
// is restarting while the page opens; the requests after it are answered.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const [staticDir, stateFile, ...flags] = process.argv.slice(2);
const failFirst = flags.includes("--fail-first");
const state = JSON.parse(fs.readFileSync(stateFile, "utf8"));
const errors = [];

function element(id, given) {
  const kept = Object.assign({
    id, value: "", hidden: false, checked: false, disabled: false, open: false, textContent: "", className: "",
    tagName: "DIV", dataset: {}, style: {}, children: [],
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    querySelectorAll: () => [], querySelector: () => null,
    setAttribute(name, value) { kept[name] = String(value); },
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }),
    replaceChildren(...nodes) { kept.children = nodes; }, append(...nodes) { kept.children.push(...nodes); },
  }, given);
  return new Proxy(kept, {
    get: (target, name) => name in target ? target[name] : typeof name === "symbol" || name === "then" ? undefined : () => undefined,
    set: (target, name, value) => { target[name] = value; return true; },
  });
}

const byId = new Map();
const getElementById = id => byId.get(id) || byId.set(id, element(id)).get(id);
const VIEWS = ["home", "scan", "cards", "sets", "tools"];
// (as index.html has them: every view starts hidden)
const views = VIEWS.map(name => Object.assign(getElementById("view-" + name), { hidden: true }));
const tabs = VIEWS.map(name => element("", { tagName: "BUTTON", dataset: { tab: name } }));
const modes = ["grid", "table"].map(mode => element("", { tagName: "BUTTON", dataset: { mode } }));
const lists = { ".view": views, "#tabs button": tabs, "#viewmode button": modes };

const kept = {};
const timers = [];
let requests = 0;
const answers = pathname => pathname === "/api/state" ? state
  : pathname === "/api/jobs" ? { ...state.jobs, queue: state.queue }
  : pathname === "/api/reader" ? state.reader || {}
  : pathname === "/api/grader" ? state.grader || {}
  : {};
const page = {
  console,
  document: {
    getElementById, body: element("body", { tagName: "BODY" }), activeElement: element("", { tagName: "BODY" }),
    createElement: tag => element("", { tagName: String(tag).toUpperCase() }),
    createElementNS: (space, tag) => element("", { tagName: String(tag) }),
    querySelectorAll: selector => lists[selector] || [], querySelector: () => null,
    addEventListener() {},
  },
  location: { hash: "" },
  history: { replaceState(data, title, hash) { page.location.hash = hash; } },
  localStorage: { getItem: key => key in kept ? kept[key] : null, setItem(key, value) { kept[key] = String(value); } },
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
process.on("unhandledRejection", error => errors.push("unhandled: " + (error && error.stack || error)));

const shown = () => views.filter(view => !view.hidden).map(view => view.id.replace("view-", ""));
const settled = () => new Promise(resolve => setTimeout(resolve, 60));

(async () => {
  const html = fs.readFileSync(path.join(staticDir, "index.html"), "utf8");
  const scripts = [...html.matchAll(/<script src="\/static\/([^"]+)"/g)].map(match => match[1]);
  for (const script of scripts) {
    try {
      vm.runInContext(fs.readFileSync(path.join(staticDir, script), "utf8"), page, { filename: script });
    } catch (error) {
      errors.push(`${script}: ${error && error.stack || error}`);
    }
  }
  await settled();
  const report = { scripts, shown: shown(), toast: getElementById("toast").textContent, cards: null };
  if (failFirst && !errors.length) {
    // the page asks again a little later (the last timer that it set): the server answers now
    try { await timers[timers.length - 1](); } catch (error) { errors.push("poll: " + (error && error.stack || error)); }
    await settled();
    report.shownAfter = shown();
  }
  try { report.cards = vm.runInContext("state.cards.length", page); } catch (error) { errors.push(String(error)); }
  if (flags.includes("--inspection") && !errors.length) {
    const data = JSON.parse(fs.readFileSync(flags[flags.indexOf("--inspection") + 1], "utf8"));
    const posts = [];
    page.fetch = async (url, options) => {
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
    page.scanner = { device: Object.keys(data.inspections)[0], preferred: true, label: "Test scanner" };
    vm.runInContext('detectedScanners = [scanner]; showCalibrationDevices()', page);
    const speed = getElementById("cal-speed");
    const choices = speed.children.map(item => item.value);
    await button.onclick();
    await button.onclick();
    report.inspection = { offline, choices, posts, blocked: getElementById("cal-start").disabled,
      progress: getElementById("cal-progress").textContent, choice: getElementById("cal-choice").textContent };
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
  report.tiles = getElementById("grid").children.length;
  report.errors = errors;
  process.stdout.write(JSON.stringify(report));
})();
