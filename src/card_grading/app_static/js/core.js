const $ = id => document.getElementById(id);
function h(tag, props, ...children) {
  const node = Object.assign(document.createElement(tag), props || {});
  for (const child of children.flat()) if (child != null && child !== false) node.append(child);
  return node;
}
function svgEl(tag, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, String(v));
  return node;
}
// what the page keeps between visits (the tab, the view, what was typed). These are read while this file
// loads, further down: they have to be defined before that
const remember = (key, fallback) => { try { return localStorage.getItem("cards." + key) ?? fallback; } catch { return fallback; } };
const store = (key, value) => { try { localStorage.setItem("cards." + key, value); } catch {} };

const RARITIES =["Common", "Uncommon", "Rare", "Very rare", "One of a kind"];
const CATEGORIES = ["Keep", "Sell", "Send for grading", "Rookie card", "Error card", "Duplicate"];
const TABS = ["home", "scan", "cards", "sets", "tools"];
const TRIAGE_OPTIONS = [
  { value: "evaluate", label: "Evaluate" },
  { value: "submit", label: "PSA queue" },
  { value: "pass", label: "Pass" },
  { value: "", label: "Clear" }
];
const FILTER_CHIPS = [
  { key: "", label: "All", tone: "" },
  { key: "missingback", label: "No back", tone: "" },
  { key: "aside", label: "Set aside", tone: "crimson" },
  { key: "submit", label: "PSA queue", tone: "" },
  { key: "closer", label: "Closer look", tone: "amber" },
  { key: "review", label: "Needs review", tone: "amber" },
  { key: "undecided", label: "Duplicates", tone: "amber" }
];
const CORNERS = [
  ["tl", "TL", "Top Left"],
  ["tr", "TR", "Top Right"],
  ["bl", "BL", "Bottom Left"],
  ["br", "BR", "Bottom Right"]
];
const PAGE = 48;

let state = { cards: [], sets: [], failed_scans: [], defaults: {} };
// All views share one lookup per snapshot. replaceCard updates individual entries after an edit.
let indexedCards, cardsById;
function centerCards() {
  if (indexedCards !== state.cards) {
    cardsById = new Map();
    for (const card of state.cards) cardsById.set(card.card_id, card);
    indexedCards = state.cards;
  }
  return cardsById;
}
let view = [];
let detailList = [];
let activeSet = null;
let shown = PAGE;
let selected = null;
const galleryMode = mode => ["backs", "table"].includes(mode) ? mode : "grid";
let displayMode = galleryMode(remember("viewmode", "grid"));
let selectMode = false;
const selectedIds = new Set();
let lastSelectedId = null;
// Starting a review opts into moving through the pending cards. Opening a
// single card is manual. An explicit Auto-next preference wins in both cases.
const advancePreference = remember("autonext", null);
let autoNext = advancePreference === null ? null : advancePreference === "1";
let searchTimer = null;
let lastSidesKey = "";
let lastLoupeKey = "";
let loupeSide = "front";
let stageMode = "card";
let overlayOn = false;
let inspectCache = {};
let turns = {};
let scannersLoaded = false, detectedScanners = [], scannerError = "";
let feedPreference = remember("feedMode", "");
let scannerDiscovery = 0, pilotAvailable = false, pilotMode = feedPreference === "pilot";
const pilotDevice = item => item.preferred === true && typeof item.device === "string" &&
  /^epsonds:(?:net|libusb):\S+$/.test(item.device);
// The epsonds backend also lists other Epson models. Only default a known FF-680W.
const fastFoto680 = item => pilotDevice(item) && typeof item.label === "string" && /\bFF[- ]?680W\b/i.test(item.label);
const pilotCounts = [1, 3, 4, 5, 10];
let pollTimer = null, pollErrors = 0, toastTimer = null;
// the server did not answer when the page was opened: the page settles once it does (see tick in jobs.js)
let awaitingState = false, libraryChanged = false;
// Keep this tab's Mac-only choice across restarts, including at the same URL.
let macSession = null;
const macSessionNotice = "This tab requires the original library in Mac reader only mode. Restore it and retry, or reload to open the current server.";
const macHeaders = () => macSession
  ? {"X-Card-Mac-Reader-Only":"1", "X-Card-Library":macSession.key} : {};
// the first answer is still on its way: after a start the server has a large library to read first
let opening = false;
const disconnected = () => awaitingState || libraryChanged || signInPaused || pollErrors >= 3;
// the job of each lane (the one that runs there, or ran last), and how the cards that wait stand
let lanes = { scan: null, work: null }, queue = null, activityShown = "";
const dismissedJobs = { scan: 0, work: 0 }, openLogs = { scan: false, work: false }, openedFailed = { scan: 0, work: 0 };
let asideBefore = null;
let ticks = 0;
let readerAsked = 0, readerAsking = false;
let graderAsked = 0, graderAsking = false;
let aiGradingCard = false;

// ``keep`` is false for a tab that nobody chose: the one that is shown while the server does not answer
function showTab(name, keep = true) {
  cancelFeedReview();
  // A calibration-only launch hides the tab bar. Leave the usual landing tab intact.
  if (location.search === "?calibration=1") { name = "scan"; keep = false; }
  name = TABS.includes(name) ? name : "home";
  if (name !== "scan") clearPositionCheck();
  if (keep) store("tab", name);
  if (keep && location.hash.slice(1) !== name) {
    if (TABS.includes(location.hash.slice(1))) history.pushState(null, "", "#" + name);
    else history.replaceState(null, "", "#" + name);
  }
  for (const panel of document.querySelectorAll(".view")) panel.hidden = panel.id !== "view-" + name;
  for (const button of document.querySelectorAll("#tabs button")) {
    const active = button.dataset.tab === name;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
  }
  // Only Find scanner and the calibration Refresh button start discovery.
  // what is known of the card reader is from the last look at it: look again when that was a while ago
  if ((name === "home" || name === "scan" || name === "tools") && state.reader && Date.now() - readerAsked > 30000) checkReader(false);
  if ((name === "home" || name === "scan" || name === "tools") && state.grader && Date.now() - graderAsked > 30000) checkGrader(false);
  window.scrollTo(0, 0);
}
function showCards(filter, search = "", batch = "", sort, setFilter = null) {
  $("filter").value = filter;
  $("search").value = search;
  $("fbatch").value = batch;
  if (sort) $("sort").value = sort;
  activeSet = setFilter;
  shown = PAGE;
  renderGrid();
  showTab("cards");
}

// One sign-in covers concurrent polling, API requests and ordinary image elements.
let signingIn;
let signInPaused = false;
function signIn() {
  cancelFeedReview();
  if (signInPaused) return Promise.reject(new Error("Sign in to open the library."));
  if (signingIn) return signingIn;
  const dialog = $("sign-in"), form = $("sign-in-form"), input = $("server-token");
  signingIn = new Promise((resolve, reject) => {
    dialog.oncancel = () => {
      form.reset();
      signInPaused = true;
      renderConnection();
      reject(new Error("Sign in to open the library."));
    };
    $("later").onclick = () => { dialog.close(); dialog.oncancel(); };
    form.onsubmit = async event => {
      event.preventDefault();
      const token = input.value.trim();
      form.reset();
      try {
        const response = await fetch("/api/session", {
          method: "POST", headers: {Authorization: "Bearer " + token, ...macHeaders()}, credentials: "same-origin"
        });
        if (!response.ok) throw new Error("Check the server token and try again.");
        dialog.close();
        resolve();
      } catch (error) {
        $("sign-in-error").textContent = error.message;
        input.focus();
      }
    };
    $("sign-in-error").textContent = "";
    dialog.showModal();
    input.focus();
  }).finally(() => { signingIn = null; });
  return signingIn;
}

async function api(path, body, method) {
  const opts = method ? { method } : body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  if (method && body !== undefined) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  return requestJSON(path, opts);
}
async function requestJSON(path, opts, cache = null) {
  // Feeder passes use a one-shot request. Only the confirmation handler may
  // submit one. Never follow a redirect or replay a pass after signing in.
  const once = opts.redirect === "error";
  const physical = opts.method === "POST" && ["/api/scan", "/api/scan/ff680w", "/api/calibration"]
    .some(route => path === route || path === route + "/v1");
  if (physical) {
    if (!once || !feedPosting || feedPermit?.path !== path || feedPermit.body !== opts.body)
      throw new Error("Review the cards loaded for this pass first.");
    feedPermit = null;
  }
  // A pass returns an immediate job receipt. A hung response is just as
  // uncertain as a disconnected one. Aborting this read cannot stop the job.
  if (physical && window.AbortSignal?.timeout) opts.signal = AbortSignal.timeout(30000);
  // Only the state request can select a new library. A poll for a different
  // library must not finish an upload, rescan or review from this tab.
  const session = macSession;
  const key = state.home?.source?.key;
  if (session) {
    if (libraryChanged && path !== "/api/state") throw new Error(macSessionNotice);
    opts.headers = {...opts.headers, ...macHeaders()};
  } else if (key && path !== "/api/state") {
    opts.headers = {...opts.headers, "X-Card-Library": key};
  }
  const previous = cache?.entry;
  const revalidate = key && previous?.library === key && previous.path === path;
  if (revalidate) opts.headers = {...opts.headers, "If-None-Match":previous.tag};
  const checkLibrary = () => {
    if (session !== macSession) throw new Error(macSessionNotice);
    if (key && path !== "/api/state" && key !== state.home?.source?.key)
      throw new Error("The library changed while this request was in progress.");
  };
  let response = await fetch(path, opts);
  if (once && response.redirected) throw new Error("Unexpected redirect from the library.");
  if (response.status === 401 && !once) {
    checkLibrary();
    await signIn();
    checkLibrary();
    response = await fetch(path, opts);
  }
  if (response.status === 304 && revalidate) {
    checkLibrary();
    return previous.data;
  }
  const data = await response.json().catch(() => ({ error: response.statusText }));
  checkLibrary();
  // Check the listener before publishing even a terminal job or accepting its capabilities.
  if (session && response.ok && (path === "/api/jobs" || path === "/api/ping") &&
      (!validEnvelope(data) || data.mac_reader_only !== true || data.library_key !== session.key ||
        data.library !== session.library)) {
    holdLibrary();
    throw new Error(macSessionNotice);
  }
  // The answer broke off on its way. Its remains must not pass for a library, nor for a change that was confirmed
  if (response.ok && data?.error !== undefined) throw new TypeError("The connection was lost. Try again.");
  if (data?.library_changed && key === state.home?.source?.key) holdLibrary();
  if (!response.ok) throw Object.assign(new Error(data && data.error || response.statusText),
    {status:response.status, card:data?.card});
  if (cache) {
    const tag = response.headers?.get("ETag");
    cache.entry = key && tag ? {library:key, path, tag, data} : null;
  }
  return data;
}
function toast(text) {
  $("toast").textContent = text;
  $("toast").style.display = "block";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").style.display = "none", 4500);
}
// A double-click, or two hasty taps, is one act. Its first half may have put something else under the pointer: a card,
// the page behind what was closed, or the question whether to go on. The second half is not meant for that, and is dropped.
// Nor is a decision or a grade, which it would take back, or a step that comes up again for the next card. (In the other
// dialogs the step itself looks at secondClick.)
let secondClick = false, lastClick = {at: -Infinity};
document.addEventListener("click", event => {
  const {target, detail, pointerType, timeStamp: at, clientX: x, clientY: y} = event;
  if (!detail) return;   // by the keyboard, or by a script
  // (a click on a label comes a second time, for its box)
  const control = target.closest("label")?.control || target.closest("a, button, input, select, summary, textarea") || target;
  let name = control.ariaLabel || control.textContent || control;
  // (a switch that says what it does next, as Hide guides does, stays the same button)
  const again = control === lastClick.control && control.hasAttribute?.("aria-pressed");
  // (the browser counts the clicks of a mouse, but not every browser counts taps)
  secondClick = detail > 1 || (detail === 1 && pointerType !== "mouse" &&
    at - lastClick.at < 400 && Math.hypot(x - lastClick.x, y - lastClick.y) < 24);
  if (secondClick && ((name !== lastClick.name && !again) ||
      target.closest("#triagebar, .tbl-triage, #grades, .photo-tools, #storage-actions"))) {
    event.stopPropagation();
    event.preventDefault();
    name = lastClick.name;
  }
  lastClick = {at, x, y, name, control};
  setTimeout(() => { secondClick = false; });
}, true);
// A button that is being pressed has to be there still when it is let go, or the press counts for nothing. So the page is
// not drawn anew while the mouse or a finger is down, nor in the moment after, until the click has come. (For two seconds
// at most: a browser does not always say that it was let go.)
let held = null;
const waiting = new Set();
const unlessHeld = draw => { held ? waiting.add(draw) : draw(); };
function hold(time) {
  clearTimeout(held);
  held = setTimeout(() => {
    const all = [...waiting];
    held = null;
    waiting.clear();
    for (const draw of all) draw();
  }, time);
}
document.addEventListener("pointerdown", event => { if (!event.button) hold(2000); }, true);
for (const [type, time] of [["pointerup", 100], ["pointercancel", 0], ["click", 0]])
  document.addEventListener(type, () => { if (held) hold(time); }, true);
// The button that was pressed is disabled or gone when the next card is shown, and the keyboard's place with it.
// The dialog takes that place, so that its shortcuts go on working.
function holdFocus(dialog) {
  if (!dialog.open || (document.activeElement && document.activeElement !== document.body)) return;
  dialog.tabIndex = -1;
  dialog.focus({preventScroll: true});
}
const money =amount => "$" + Number(amount || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const moneyShort = amount => {
  const n = Number(amount || 0);
  const abs = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (abs >= 100 || Number.isInteger(n)) return sign + "$" + Math.round(abs).toLocaleString();
  return sign + "$" + abs.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};
// Browser image loads and downloads cannot send the headers used by api().
// Keep the pinned identity on library assets only, including while disconnected.
function libraryAssetUrl(path) {
  if (!macSession || typeof path !== "string" || !(path.startsWith("/image/") || path.startsWith("/api/calibration/") ||
      path === "/api/submission.csv")) return path;
  const pin = "mac_reader_only=1&library_key=" + encodeURIComponent(macSession.key);
  if (path.endsWith(pin) || path.includes(pin + "&")) return path;
  return path + (path.includes("?") ? "&" : "?") + pin;
}
// Lazy images and open reports can outlive the ordinary listener that rendered them.
function pinExistingAssets() {
  for (const node of document.querySelectorAll("img[src], a[href]")) {
    const attr = node.tagName === "IMG" ? "src" : "href";
    const path = node.getAttribute(attr), pinned = libraryAssetUrl(path);
    if (pinned !== path) node.setAttribute(attr, pinned);
  }
}
const imageUrl = (card, side, width) => libraryAssetUrl(
  "/image/" + card[side + "_file"].split("/").map(encodeURIComponent).join("/") +
  "?" + (width ? "w=" + width + "&" : "") + "t=" + scanVersion(card));
const scanVersion = card => (turns[card.card_id] || 0) + "-" + encodeURIComponent(card.image_revision || "");
const cornerUrl = (card, side, corner) => libraryAssetUrl(
  `/image/corner/${encodeURIComponent(card.card_id)}/${side}/${corner}?t=${scanVersion(card)}`);
const STAGE_MODES = [
  { key: "card", label: "Card" },
  { key: "findings", label: "Findings" },
  { key: "centering", label: "Centering" },
  { key: "boundary", label: "Outline" }
];

// ---- card helpers ----
const awaitingMatch = card => ["yes", "review"].includes(card.second_look);
const isRescan = card => card.duplicate === "rescan" || awaitingMatch(card);
const undecided = card => !!card.same_as && !card.duplicate;
// An amount comes as text, and as "" when there is none.
const amount = text => text === "" || text == null ? null : Number(text);
const numberOnlyPrice = card => /looked up by its card number alone/i.test(card.price_note);
const PRICE_FIELDS = ["price_ungraded", ...Array.from({length: 10}, (_, i) => "price_psa" + (i + 1))];
const QUOTE_FIELDS = ["year", "brand", "card_number", "player", "card_code", "price_product", "price_note",
  "price_dearest", ...PRICE_FIELDS];

// A synchronous display check, including in an offline tab. SHA-256 (FIPS 180-4)
// over the server's compact ASCII JSON detects stale fields. It does not authenticate the sender.
const QUOTE_ROUNDS = [
  0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
  0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
  0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
  0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
  0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
  0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
  0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
  0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
];
function quoteSHA256(ascii) {
  const hash = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
  const bytes = new DataView(new ArrayBuffer(64 * Math.ceil((ascii.length + 9) / 64)));
  for (let i = 0; i < ascii.length; i++) bytes.setUint8(i, ascii.charCodeAt(i));
  bytes.setUint8(ascii.length, 0x80);
  bytes.setUint32(bytes.byteLength - 8, Math.floor(ascii.length / 0x20000000));
  bytes.setUint32(bytes.byteLength - 4, ascii.length * 8);
  const rotate = (n, bits) => (n >>> bits) | (n << (32 - bits));
  const w = new Uint32Array(64);
  for (let start = 0; start < bytes.byteLength; start += 64) {
    let [a,b,c,d,e,f,g,h] = hash;
    for (let i = 0; i < 64; i++) {
      if (i < 16) w[i] = bytes.getUint32(start + 4 * i);
      else {
        const x = w[i - 15], y = w[i - 2];
        const s0 = rotate(x, 7) ^ rotate(x, 18) ^ (x >>> 3);
        const s1 = rotate(y, 17) ^ rotate(y, 19) ^ (y >>> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
      }
      const sum1 = rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25);
      const sum0 = rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22);
      const t1 = h + sum1 + ((e & f) ^ (~e & g)) + QUOTE_ROUNDS[i] + w[i];
      const t2 = sum0 + ((a & b) ^ (a & c) ^ (b & c));
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    [a,b,c,d,e,f,g,h].forEach((word, i) => { hash[i] = (hash[i] + word) >>> 0; });
  }
  return hash.map(n => n.toString(16).padStart(8, "0")).join("");
}

const quoteDigests = new WeakMap();
function matchesQuoteBinding(card, values) {
  const json = JSON.stringify(values);
  const saved = quoteDigests.get(card);
  if (saved?.json === json) return saved.digest === card.price_binding;
  const ascii = json.replace(/[^\x00-\x7e]/g, c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  const digest = quoteSHA256(ascii);
  quoteDigests.set(card, {json, digest});
  return digest === card.price_binding;
}

function captionCode(card) {
  const words = text => text.normalize("NFD").replace(/\p{M}/gu, "").toUpperCase()
    .replaceAll(".", "").replaceAll("’", "'").split(/[^A-Z0-9']+/);
  const maker = words(card.price_authority?.role === "exact_raw" ? card.brand.replace(/[‘ʼ]/g, "'") : card.brand).join("");
  const surname = words(card.player).reverse().find(w => /[A-Z]/.test(w) && !["JR","SR","II","III","IV"].includes(w));
  return !!maker && !!surname &&
    card.card_code === [card.year, maker, card.card_number, surname.replace(/[^A-Z]/g, "")].join("-");
}

const OMITTED_COUNT = "[0-9]{1,3}(?:,[0-9]{3})*";
const OMITTED_PRICE = "\\$" + OMITTED_COUNT + "\\.[0-9]{2}";
const OMITTED_NOTE = new RegExp("^the guide's grade 9 price of " + OMITTED_PRICE + " is left out" +
  "(?:, and its PSA 10 price of " + OMITTED_PRICE + " with it)?: it is " + OMITTED_COUNT +
  " times the ungraded price \\(" + OMITTED_PRICE + "\\), where a card of this set sells for " +
  OMITTED_COUNT + " times in the middle$");

// Only explicit publication labels and adapter set names state a sport. Preserve other free-form credits.
function matchesPriceSource(brand, source, adapter = false) {
  const sports = ["baseball","football","basketball","hockey","soccer","racing","golf","wrestling","ufc","mma"];
  const printed = String(brand || "").toLowerCase().split(/[^a-z0-9]+/).filter(word => sports.includes(word));
  const parts = source.replace(/, [0-9]{4}-[0-9]{2}-[0-9]{2}$/, "")
    .split(/(?:^|; )PSA [0-9/]+: |(?:^| · )(?:ungraded|PSA [0-9]+)(?:, PSA [0-9]+)* \(/i);
  return parts.every(part => {
    const label = part.replace(/, [0-9]{4}-[0-9]{2}-[0-9]{2}\)$/, "").trim().toLowerCase();
    if (!adapter) {
      const amount = /^[+-]?(?:(?:(?:us|ca|au)?\$|usd|cad|aud|eur|gbp|€|£)\s*[+-]?\s*[0-9][0-9.,]*|[0-9]*[.,][0-9]+|[0-9][0-9.,]*\s*(?:usd|cad|aud|eur|gbp))$/;
      if (amount.test(label)) return false;
    }
    const stated = label.split(/[^a-z0-9]+/).filter(word => sports.includes(word));
    return stated.every(s => printed.length ? printed.every(word => word === s) : s === "baseball");
  });
}

function validGuideCredit(card, credit) {
  return !credit || (!!credit.slice(2, -1).trim() && matchesPriceSource(card.brand, credit.slice(2, -1)) &&
    /^ \((?:(?:[^()#\r\n]|\([^()#\r\n]+\))+|catalog(?:ue)? #[0-9]+)\)$/i.test(credit));
}

// A publication number belongs to the credited source. Only the raw-only receipt carries it.
function confirmedRawCredit(card, source, date) {
  if (typeof source !== "string" || typeof date !== "string" || card.submission_eligible !== false ||
      (Object.hasOwn(card, "miscut") && card.miscut !== "") || !card.card_id.trim() || card.price_note || card.price_dearest ||
      PRICE_FIELDS.slice(1).some(k => card[k] !== "") ||
      !/^[A-Z][A-Z.'-]*(?: [A-Z][A-Z.'-]*)*$/.test(card.player) || /[^A-Z]'|'(?![A-Z])/.test(card.player) ||
      !/^(?:[A-Z]+ )?(?:price guide|issue) #[1-9][0-9]{0,5}(?: revised)?$/i.test(source) ||
      !/^[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}$/.test(date)) return false;
  if (!matchesPriceSource(card.brand, source)) return false;
  const day = Date.parse(date + "T00:00:00Z");
  return Number.isFinite(day) && day <= Date.now() && new Date(day).toISOString().slice(0, 10) === date &&
    card.price_product === "price guide: " + card.player + " #" + card.card_number + " (" + source + ", " + date + ")";
}

// Match the exact current checklist decision, never a substring of a name or a price ladder.
// An omitted rung differs from the server deliberately returning an empty string.
function confirmedCaption(card) {
  const fields = QUOTE_FIELDS.map(k => card[k]);
  // The two earlier bound captions also occur on cards numbered U-27 and 34-164-23.
  // The newer roles are issued only for a decimal checklist number.
  const attested = Object.hasOwn(card, "price_authority");
  const printed = attested ? /^[0-9]+$/ : /^[A-Z0-9]+(?:-[A-Z0-9]+)*$/;
  const {player, card_number:number, price_product:product, price_note:note, price_dearest:dearest} = card;
  if (card.price_unconfirmed !== false || card.unread !== false || !card.card_id ||
      (Object.hasOwn(card, "read_warning") && card.read_warning !== "") ||
      typeof card.card_id !== "string" || typeof card.price_binding !== "string" ||
      !/^[0-9a-f]{64}$/.test(card.price_binding) || !fields.every(v => typeof v === "string") ||
      !player || !card.year || /[#|()[\]\r\n]/.test(player) || !printed.test(number) ||
      /Check the sport and series before choosing the set/i.test(card.identify_note) ||
      !captionCode(card) || !card.price_ungraded || fields.slice(7).some(text => text !== "" &&
        (!/^(?:0|[1-9][0-9]*)\.[0-9]{2}$/.test(text) || !(Number(text) > 0 && Number(text) < 1e9))) ||
      !matchesQuoteBinding(card, fields)) return false;
  const proof = card.price_authority;
  if (attested) {
    if (!proof || !Array.isArray(proof.fields)) return false;
    // The canonical code keeps maker apostrophes and drops them from the surname.
    if (/['’]/.test(card.card_code) && (proof.role !== "exact_raw" ||
        !/^[\p{L}0-9 .&-]*\p{L}['‘’ʼ]\p{L}[\p{L}0-9 .&-]*$/u.test(card.brand) ||
        !/^[0-9]{4}(?:-[0-9]{2})?-[A-Z0-9]*[A-Z]'[A-Z][A-Z0-9]*-[0-9]+-[A-Z]+$/.test(card.card_code))) return false;
    const expected = ["caption-v1", proof.role, card.card_id, card.price_binding, ...fields];
    if (!expected.every((v, i) => v === proof.fields[i])) return false;
    if (proof.role === "exact_raw")
      return proof.fields.length === expected.length + 2 && confirmedRawCredit(card, ...proof.fields.slice(-2));
    if (proof.fields.length !== expected.length) return false;
  }
  const prefix = "price guide: " + player + " ", separator = " #" + number;
  const end = product.indexOf(separator);
  if (!product.startsWith(prefix) || end < prefix.length) return false;
  const label = product.slice(prefix.length, end), credit = product.slice(end + separator.length);
  if (!validGuideCredit(card, credit)) return false;
  if (!attested)
    return !note && !dearest && ["(ROOKIE CARD)", "(IN ACTION)"].includes(label);
  if (!/^ \([^()#\[\]\r\n]+(?:\([^()#\[\]\r\n]+\)[^()#\[\]\r\n]*)?\)$/.test(credit)) return false;
  switch (proof.role) {
    case "single_caption":
      return !note && !dearest && ["(BOYHOOD PHOTO)", "(ALL TIME ALL STAR)", "(HIGHLIGHT)",
        "(TURN BACK THE CLOCK)", "(ALL STAR ROOKIE)", "(ALL STAR ROOKIE) (ROOKIE CARD)"].includes(label);
    case "single_outlier_omitted":
      return !dearest && !card.price_psa9 && !card.price_psa10 &&
        ["(ROOKIE CARD)", "(IN ACTION)", "(ALL TIME ALL STAR)"].includes(label) && OMITTED_NOTE.test(note);
    case "unique_base": {
      const parts = note.split("; ");
      if (label !== "(ROOKIE CARD)" ||
          !/^(?:[2-9]|[1-9][0-9]+) variations of this card are listed\. Prices are for the base card$/.test(parts[0]))
        return false;
      if (!dearest) return parts.length === 1;
      const start = "the dearest is " + player + " ", price = ", $" + dearest + " ungraded";
      if (parts.length !== 2 || !parts[1].startsWith(start) || !parts[1].endsWith(price) ||
          Number(dearest) <= Number(card.price_ungraded)) return false;
      const printing = parts[1].slice(start.length, -price.length);
      return !["(ROOKIE CARD)", "(RC)"].includes(printing) && !printing.includes("PHOTO") &&
        /^\([A-Z]+(?: [A-Z]+)*\)(?: \(ROOKIE CARD\))?$/.test(printing);
    }
    default: return false;
  }
}

// Old caches can join the right number to a different player or printing. Only
// compare unambiguous numbers and names here. The guide owns set-specific notation.
function conflictingGuide(card) {
  const identity = ["card_code","player","year","brand","card_number"];
  if (identity.some(key => (card.price_binding || Object.hasOwn(card, key)) && !String(card[key] ?? "").trim())) return true;
  if (/prices are for the cheapest/i.test(card.price_note)) return true;
  // Some printed titles have their own number. Only a single balanced source
  // may follow the set number, even when the cached card has a digest.
  const label = String(card.price_product).replace(/^price guide:\s*/i, "");
  const exact = String(card.player || "");
  const split = exact && label.startsWith(exact + " #") ? exact.length : label.indexOf(" #");
  if (split < 0) return label.includes("#");
  const title = label.slice(0, split), tail = label.slice(split + 2);
  if (title !== exact && exact.includes("#")) return true;
  const number = /^[^#()\s]+/.exec(tail)?.[0];
  if (!number) return true;
  const credit = tail.slice(number.length);
  if (!validGuideCredit(card, credit)) return true;
  if (title !== exact && / \((ROOKIE CARD|IN ACTION)\)$/.test(title)) return !confirmedCaption(card);
  const product = /^(\d{4})-([A-Z0-9]+)-/i.exec(card.card_code);
  if (product && card.year && card.brand) {
    const maker = String(card.brand).trim().toUpperCase();
    if (/^\d{4}$/.test(card.year) && product[1] !== String(card.year)) return true;
    if (/^[A-Z0-9 ]+$/.test(maker) && product[2].toUpperCase() !== maker.replaceAll(" ", "")) return true;
  }
  const code = /^\d{4}-[A-Z0-9]+-(\d+)-([A-Z]+)$/i.exec(card.card_code);
  const printed = String(card.card_number ?? "").trim().replace(/^#/, "");
  if ([printed, code?.[1]].some(n => /^\d+$/.test(n) && n !== number)) return true;
  if (!card.card_code && !card.card_number) return false;
  const name = value => String(value || "").trim().toUpperCase().replace(/[.’']/g, "").replace(/\s+/g, " ");
  const listed = /^([A-Z]+) ([A-Z]+)$/.exec(name(title)), player = name(card.player);
  const edition = /^(.+) \(([^)]+)\)$/.exec(name(title));
  if (edition && edition[1] === player && edition[2] !== "BASE") return true;
  if (!listed || !/^[A-Z]+(?: [A-Z]+)?$/.test(player)) return false;
  return player.replace(" ", "") !== listed[1] + listed[2] || (!!code && code[2].toUpperCase() !== listed[2]);
}
const productConflict = card => /Check the sport and series before choosing the set\./i.test(card.identify_note);
function priceUnconfirmed(card) {
  if (Object.hasOwn(card, "price_unconfirmed") && card.price_unconfirmed !== false) return true;
  if (Object.hasOwn(card, "price_authority")) return productConflict(card) || !confirmedCaption(card);
  if (card.price_product === "entered by hand") return false;
  if (/Comparison only\. Confirm the complete title and printing/i.test(card.price_note)) return true;
  // A cached false flag cannot clear an explicit warning or a missing identity.
  if (!String(card.price_product || "").trim() && card.card_id && PRICE_FIELDS.some(key => Number(card[key]) > 0))
    return true;
  if (card.price_binding && !/^price guide:/i.test(card.price_product)) {
    const api = /^PriceCharting API: (.+?) — (.+)$/.exec(card.price_product);
    if (!api || !matchesPriceSource(card.brand, api[1], true)) return true;
  }
  return numberOnlyPrice(card) || productConflict(card) || card.price_binding === "review" ||
    /^price guide:/i.test(card.price_product) && conflictingGuide(card);
}
const worth = card => amount(priceUnconfirmed(card) ? card.value : card.worth) || 0;
const valued = card => priceUnconfirmed(card) ? amount(card.value) !== null :
  [card.worth, card.value, card.price_ungraded].some(field => amount(field) !== null);
function confirmedTotals(kept) {
  const totals = state.totals || {cards:kept.length, value:""};
  return kept.some(priceUnconfirmed) ? {...totals, value:kept.reduce((sum, card) => sum + worth(card), 0)} : totals;
}
const hasPrices = card => !priceUnconfirmed(card) && (card.ladder || []).some(rung => rung.price !== "");
function priceAt(card, grade) {
  const value = card[grade === "raw" ? "price_ungraded" : "price_psa" + grade];
  if ((typeof value !== "number" && typeof value !== "string") || priceUnconfirmed(card)) return null;
  const price = amount(value);
  return Number.isFinite(price) && price > 0 ? price : null;
}
const rawQuote = card => priceAt(card, "raw");
function aboveScanLimit(card, grade) {
  const quote = card.review_summary?.comparison;
  return (quote?.above_limit === true && Number(quote.grade) === Number(grade)) ||
    [card.grade_review?.ceiling, card.grade_review?.evidence_limit, card.scan_grade, card.condition_grade,
      card.centring_grade].some(limit =>
      limit != null && limit !== "" && Number(grade) > Number(limit));
}
// A measured ceiling sets a limit. Only an owner grade or an estimate selects a quote.
function quotedGrade(card, higher = false) {
  const review = card.grade_review;
  if (!card.front_file || !card.back_file || aiGradingPaused(card) || isRescan(card) ||
      (review?.edge_status != null && !["clear", "stable"].includes(review.edge_status))) return null;
  // The manual queue can contain a returned copy. A copy still at PSA is never eligible.
  if (card.grading_status && (higher || card.grading_status !== "returned" || card.triage !== "submit")) return null;
  if (Object.hasOwn(card, "submission_eligible") ? card.submission_eligible !== true :
      (card.front_file || card.back_file) && card.grade_review?.ai_paused !== false) return null;
  const selected = card.own_grade || card.ai_grade;
  if ((typeof selected !== "number" && typeof selected !== "string") || !/^(?:[1-9]|10)$/.test(selected)) return null;
  const target = Number(selected) + Number(higher);
  if ([card.scan_grade, card.grade_review?.ceiling].some(limit =>
    limit != null && limit !== "" && !/^(?:[1-9]|10)$/.test(limit))) return null;
  if (target > 10 || aboveScanLimit(card, target) || !priceAt(card, selected) || (higher && !priceAt(card, target)))
    return null;
  return target;
}
// A response may contain an older comparison or ladder. Recheck each displayed
// amount against the current raw quote, exact grade and library fee in cents.
function quoteCents(value) {
  if (typeof value !== "number" && !(typeof value === "string" && value.trim())) return null;
  const n = Number(value), cents = Math.round(n * 100);
  return Number.isFinite(n) && Number.isSafeInteger(cents) ? cents : null;
}
function quoteComparison(card, grade, sale = priceAt(card, grade)) {
  const raw = quoteCents(rawQuote(card)), price = quoteCents(sale);
  const fee = quoteCents(state.settings?.fee);
  if (!price || fee == null || fee < 0 || aboveScanLimit(card, grade)) return null;
  return {grade, raw, price, fee, net:price - fee, gain:raw ? price - fee - raw : null, break_even:raw ? raw + fee : null};
}
function modelPercent(share) {
  if (share > 0 && share < .005) return "<1%";
  if (share < 1 && share >= .995) return ">99%";
  return Math.round(Math.min(1, share) * 100) + "%";
}
// Use the actual decimal probabilities, including tiny positive tails. Integer
// weights preserve a half-cent tie until the normalized sale is rounded.
function weightedSale(quotes) {
  const terms = quotes.map(([probability, cents]) => {
    const [mantissa, exponent] = probability.toExponential().split("e");
    const digits = mantissa.replace(".", "");
    return {weight:BigInt(digits), places:digits.length - 1 - Number(exponent), price:BigInt(cents)};
  });
  const precision = Math.max(...terms.map(t => t.places));
  let total = 0n, value = 0n;
  for (const term of terms) {
    const weight = term.weight * 10n ** BigInt(precision - term.places);
    total += weight;
    value += term.price * weight;
  }
  return Number((value + total / 2n) / total);
}
// A complete expected value is separate from a comparison at one exact grade.
function modelQuote(card) {
  const cached = card.ai_ev, raw = quoteCents(rawQuote(card)), fee = quoteCents(state.settings?.fee);
  if (!cached || !card.ai_grade || !raw || fee == null || fee < 0) return null;
  if (cached.above_limit) return {above:true};
  const own = quoteCents(card.value), baseline = own > 0 ? own : raw;
  const grades = Object.entries(card.ai_prob_map || {}), quotes = [];
  if (grades.length !== 10) return null;
  let total = 0, covered = 0, profit = 0, high = 0, missing = false;
  for (const [label, p] of grades) {
    if (!/^(?:[1-9]|10)$/.test(label) || !Number.isFinite(p) || p < 0 || p > 1) return null;
    if (!p) continue;
    const grade = Number(label), price = quoteCents(priceAt(card, grade));
    if (aboveScanLimit(card, grade)) return {above:true};
    total += p;
    if (!price) { missing = true; continue; }
    covered += p;
    quotes.push([p,price]);
    if (price > fee + baseline) profit += p;
    if (grade >= 8) high += p;
  }
  if (Math.abs(total - 1) > .000501) return null;
  if (missing) return {coverage:covered / total};
  if ((Object.hasOwn(cached, "fully_quoted") && cached.fully_quoted !== true) ||
      !Number.isFinite(cached.p_covered) || (cached.p_covered !== 1 && Math.abs(cached.p_covered - total) > 1e-8))
    return {coverage:null};
  // A single price edit can leave the old aggregate alongside today's quotes.
  const value = weightedSale(quotes), net = value - fee - baseline;
  return {complete:true, value, fee, net, gain:value - fee - raw, personal:own > 0,
    profit:profit / total, high:high / total,
    current:quoteCents(cached.expected_value) === value && quoteCents(cached.raw_value) === baseline &&
      quoteCents(cached.fee) === fee && quoteCents(cached.expected_net) === net};
}
// A manually queued, entirely hand-priced comparison can have a cost without
// any capture. A missing-image scan cannot become one by losing its file paths.
function manualQueueComparison(card) {
  const review = card.grade_review, factors = review?.explanation?.factors;
  if (card.front_file || card.back_file || card.triage !== "submit" || card.grading_status ||
      card.price_product !== "entered by hand" || card.submission_eligible !== true || card.price_unconfirmed !== false ||
      !["string","number"].includes(typeof card.own_grade) || !/^(?:[1-9]|10)$/.test(card.own_grade) ||
      String(card.own_grade) !== String(card.judged_grade) || card.protection || card.miscut || isRescan(card) ||
      review?.ai_paused !== true || review.conflict || (review.level && review.level !== "unrated") ||
      (review.action && review.action !== "rescan") || (review.edge_status && review.edge_status !== "pending") ||
      (review.edge_ceilings != null && (!Array.isArray(review.edge_ceilings) || review.edge_ceilings.length)) ||
      (factors != null && (!Array.isArray(factors) || factors.some(f => !f || f.binding || f.limit != null))) ||
      Object.keys(card.ai_prob_map || {}).length) return null;
  const present = value => value != null && value !== "";
  if ([review.dpi, review.front_corners, review.back_corners, review.ceiling, review.evidence_limit, review.prediction]
      .some(present)) return null;
  // Catalogue IDs and timestamps also exist on entries made entirely by hand.
  const signals = ["dpi","card_size","load_id","capture_source","capture_checks","source_digest","folder_originals",
    "manifest_sha256","recovery_position","image_revision","read_source","feed_edge_ceilings","border_marks",
    "merged_corner_sites","measured_sites","repeated_margin_review","ai_grade","ai_expected","ai_model","ai_probs",
    "ai_ev","ai_media_sha256","ai_evidence_sha256"];
  if (signals.some(key => present(card[key])) || Object.keys(card).some(key => present(card[key]) &&
      /^(front|back|backing|measurement|scan|edge|corner|corners|centering|centring|condition)_/.test(key))) return null;
  const quote = quoteComparison(card, Number(card.own_grade));
  return quote?.gain != null && quote.price === quoteCents(card.judged_price) &&
    quote.gain === quoteCents(card.grading_gain) ? quote : null;
}
function supportedGain(card, higher) {
  const target = quotedGrade(card, higher);
  if (!target || !rawQuote(card) || (higher && gain(card) === null) || target !== Number(higher ? card.long_grade : card.judged_grade) ||
      priceAt(card, target) !== amount(higher ? card.long_price : card.judged_price)) return null;
  if (quoteCents(higher ? card.long_gain : card.grading_gain) == null) return null;
  const quote = quoteComparison(card, target);
  return quote?.gain == null ? null : quote.gain / 100;
}
const gain = card => supportedGain(card, false);
const meetsTarget = value => value !== null && value >= (state.settings?.min_gain ?? 0);
function adviceSupported(card, higher = false) {
  if (productConflict(card)) return false;
  if (card.own_grade) return true;
  const model = modelQuote(card);
  return model?.current === true && (higher ? !meetsTarget(gain(card)) : model.net > 0 && meetsTarget(model.net / 100));
}
const worthGrading = card => !card.grading_status && !!card.worth_grading && meetsTarget(gain(card)) && adviceSupported(card);
const gain10 = card => supportedGain(card, true);
const longShot = card => !!card.long_shot && meetsTarget(gain10(card)) && adviceSupported(card, true);
const isUnread = card => !!card.unread;
const needsLook = card => !!card.needs_look;
const needsAttention = card => needsLook(card) || undecided(card);
const toSetAside = card => !!card.set_aside && card.kept_apart !== "yes" && !isRescan(card);
// Keep the physical pull and handling instructions. Older notices can contain stale price advice.
function setAsideReason(card) {
  const uncertain = priceUnconfirmed(card);
  const current = gain(card), changed = current !== null && current !== amount(card.grading_gain);
  if (!uncertain && current !== null && !changed && adviceSupported(card)) return card.set_aside;
  const reasons = (card.set_aside || "").split("; ").filter(text =>
    !/^(?:could be )?worth grading:/i.test(text) &&
    !((uncertain || changed) && /^(?:sells for about|a variation of this card sells for) \$/i.test(text)));
  return reasons.join("; ") || (uncertain ? "Verify the guide match first." : "Check the grade and scan evidence.");
}
const unverifiedStack = "Stack position unverified";
const place = card => card.load_place ? `card ${card.load_place} of ${card.load_size}` : "";
// A name as it is written: the catalogue keeps players, makers and teams in capitals ("JOHN O'DONOGHUE")
const nice = text => String(text || "").toLowerCase()
  .replace(/(^|[\s\-\/.(&'])([a-z])/g, (all, before, letter) => before + letter.toUpperCase())
  .replace(/\bMc([a-z])/g, (all, letter) => "Mc" + letter.toUpperCase())
  .replace(/'S\b/g, "'s")
  .replace(/\b(Ii|Iii|Iv|Mvp|Rbi|Era|Tcg|Psa|Usa)\b/g, word => word.toUpperCase());
const estimate = card => "≤" + card.scan_grade;
// how many of the front's four corners a scan showed; nothing for a card that was not measured
const cornersSeen = card => card.corners_seen === "" || card.corners_seen == null ? "" : `${card.corners_seen} of 4 front corners seen`;
// why a card has no grade from its scan, in a few words
const notMeasured = card => !card.centering_worst && !card.condition_note ? "not measured yet"
  : [!card.centering_worst && "the centring of the front could not be measured", card.condition_note].filter(Boolean).join("; ");
const allows = grade => Number(grade) >= 10 ? "a 10" : "a PSA " + grade;
const scanLimits = card => [card.centring_grade && Number(card.centring_grade) < 10 && `centring ${card.centering_worst}/${100 - card.centering_worst}`,
  card.condition_note].filter(Boolean).join("; ") || "nothing found on the scan";
const WELL_KNOWN = "well-known player: check what this card sells for";
const watched = card => (card.alert || "").split("; ").filter(reason => reason && (reason !== WELL_KNOWN || !card.price_product)).join("; ");

// the graded price that says most about a card without an ungraded one: the grade it is judged by, else its long shot
function gradedPrice(card) {
  for (const higher of [false, true]) {
    const grade = quotedGrade(card, higher);
    const quote = grade && (card.ladder || []).find(r => Number(r.grade) === grade &&
      r.mark === (higher ? "long" : "judged") && amount(r.price) === priceAt(card, grade));
    if (quote) return quote;
  }
  return null;
}
const triageLabel = val => ({ evaluate: "Evaluate", submit: "PSA queue", pass: "Pass" }[val] || "");
// the cards to scan once more for a closer look: the server says which, and why (closer_look in app.py)
const closerLook = card => !!card.closer_look;
// what grading the card could earn: as it is judged when that is enough, else as its long shot
const couldEarn = card => worthGrading(card) ? gain(card) : gain10(card);
function expectedNet(card) {
  const raw = rawQuote(card), ev = card.ai_ev;
  if (!raw || card.grading_status) return null;
  if (card.own_grade || (!ev && !Object.keys(card.ai_prob_map || {}).length)) return gain(card);
  if (!quotedGrade(card)) return null;
  const model = modelQuote(card);
  return model?.complete ? model.gain / 100 : null;
}
const hasAIGrade = card => !!card.ai_grade && !aiGradingPaused(card);
const canBatchAIGrade = card => !!card?.front_file && !isRescan(card) && !aiGradingPaused(card);
const primaryGrade = card => Number(card.own_grade || (!aiGradingPaused(card) && (card.ai_grade || card.scan_grade)) || 0);
const loadOf = card => card.batch + "|" + (card.load_id || card.scanned_at || "");
const scannedAt = card => (card.scanned_at || "").slice(0, 10) === new Date().toLocaleDateString("sv")
  ? "today " + (card.scanned_at || "").slice(11, 16)
  : (card.scanned_at || "").slice(0, 16).replace("T", " ");

// for the order "gain from grading": the cards that are worth grading first, then the long shots, then the rest
const gainTier = card => worthGrading(card) ? 3 : longShot(card) ? 2 : (gain(card) !== null || gain10(card) !== null) ? 1 : 0;
const gainScore = card => worthGrading(card) ? gain(card) : longShot(card) ? gain10(card) : (gain(card) ?? gain10(card) ?? -1e9);

const FILTER_TESTS = {
  aside: toSetAside,
  submit: card => card.triage === "submit",
  submitted: card => card.grading_status === "submitted",
  returned: card => card.grading_status === "returned" && !disputedReturn(card),
  closer: closerLook,
  evaluate: card => card.triage === "evaluate",
  pass: card => card.triage === "pass",
  attention: needsAttention,
  review: needsLook,
  unread: isUnread,
  unidentified: card => !card.card_code,
  missingback: card => !card.back_file,
  alert: card => !!watched(card),
  ungraded: card => !card.own_grade,
  graded: card => !!card.own_grade,
  novalue: card => !card.value,
  kept: card => card.kept_apart === "yes",
  undecided,
  rescans: isRescan,
  top: card => primaryGrade(card) >= 9,
  aigraded: hasAIGrade,
  unaigraded: card => !isRescan(card) && !aiGradingPaused(card) && !card.ai_grade,
  protected: card => !!card.protection,
  lowconfidence: card => card.grade_review?.level === "low",
  edgechanges: card => card.grade_review?.edge_status === "sensitive",
  gradeconflict: card => !!card.grade_review?.conflict,
  rescanadvised: card => card.grade_review?.action === "rescan",
  notmeasured: card => !card.protection && !card.scan_grade,
  worth: worthGrading,
  longshot: longShot,
  priced: hasPrices
};

// Polling and edits can both fetch the library. An older response must never undo a newer save.
let stateRequest = 0, appliedRequest = 0;
// Only use after the server acknowledged a write. A failed read is safe to retry.
async function refreshAfterSave(message = "Saved") {
  appliedRequest = ++stateRequest;   // (what was asked for before does not show the change yet)
  try { await refresh(); }
  catch {
    refreshPending = true;
    toast(message + ". Refreshing the library…");
  }
}

function hasLibraryWork() {
  return !!macSession || selected || selectedIds.size || cardEdits.size || preparedRescan || photos.length || protectedImport("folder") ||
    feedReview || feedPosting || feedWatch || sameFeedLibrary(feedRecovery) || protectedRetries.size ||
    document.querySelector("dialog[open]") || document.activeElement?.matches("input, textarea, select");
}
function holdLibrary() {
  libraryChanged = refreshPending = true;
  if (macSession) {
    // Discard requests already in flight, even if the original server comes back.
    macSession = {...macSession};
    appliedRequest = ++stateRequest;
  }
  cancelFeedReview();
  renderConnection();
  gate();
}

async function refresh(retry = false) {
  if (macSession && libraryChanged && !retry) throw new Error(macSessionNotice);
  const request = ++stateRequest;
  const snapshot = await api("/api/state");
  await new Promise(unlessHeld);
  if (request < appliedRequest) return;
  const key = snapshot?.home?.source?.key, identity = snapshot?.identity_queue;
  const local = snapshot?.mac_reader_only === true;
  if (macSession || local || identity?.mac_reader_only === true) {
    if (!local || identity?.mac_reader_only !== true || identity.local_reader !== true ||
        identity.external_reader !== false || typeof key !== "string" || !key.trim() ||
        typeof snapshot.library !== "string" || !snapshot.library.trim() ||
        (macSession && (key !== macSession.key || snapshot.library !== macSession.library))) {
      holdLibrary();
      throw new Error(macSessionNotice);
    }
  }
  if (!validEnvelope(snapshot) || (snapshot.jobs && !validEnvelope(snapshot.jobs))) {
    cancelFeedReview(changedPass);
    interruptFeed();
    if (feedRecovery) feedRecovery.evidence = null;
    renderFeedRecovery();
    throw new Error("Could not confirm the library and scanner jobs.");
  }
  appliedRequest = request;
  const previous = state.home?.source?.key || state.library;
  const incoming = snapshot.home?.source?.key || snapshot.library;
  // Never relabel a previous library's visible assets with a different library's key.
  if (local && previous && (state.home?.source?.key !== key || state.library !== snapshot.library)) {
    holdLibrary();
    throw new Error("Reload to open a different library in Mac reader only mode.");
  }
  const interrupted = feedRecovery || feedWatch;
  // Never switch an in-progress pass to a different library. A new tab may
  // still open another library for photos and files while the feeder is held.
  if (sameFeedLibrary(interrupted) && (interrupted.library !== incoming || interrupted.root !== snapshot.library)) {
    holdLibrary();
    throw new Error("Return to the original library to check the interrupted pass.");
  }
  if (previous && previous !== incoming) {
    if (hasLibraryWork()) {
      holdLibrary();
      throw new Error("Reconnect to the original library to finish your changes.");
    }
    inspectCache = {};
    activeSet = null;
    pilotMode = feedPreference === "pilot";
  }
  if (previous !== incoming || state.library !== snapshot.library || snapshot.scanner !== true) resetScanners();
  if (local && !macSession) {
    macSession = {key, library:snapshot.library};
    if (previous) pinExistingAssets();
  }
  libraryChanged = false;
  state = snapshot;
  rememberVisit();
  pollErrors = 0;
  awaitingState = opening = false;
  renderConnection();
  const settings = state.settings || {};
  for (const [id, name] of [["fee", "fee"], ["mingain", "min_gain"], ["keepvalue", "keep_value"]])
    if (document.activeElement !== $(id) && settings[name] !== undefined) $(id).value = settings[name];
  for (const [id, name] of [["readerurl", "reader_url"], ["readermodel", "reader_model"], ["graderurl", "grader_url"]])
    if (document.activeElement !== $(id) && settings[name] !== undefined) $(id).value = settings[name];
  $("auto").checked = $("auto2").checked = !!settings.auto;
  $("notify").checked = !!settings.notify;
  // (the server shows the notification, and only a Mac can)
  $("notifyrow").hidden = !state.can_notify;
  render();
  renderGrader();
  refreshPending = false;
  // Adopting a superseding job can require its own, newer card list.
  adopt({ ...state.jobs, queue: state.queue });
  if (state.reader && state.reader.reachable === null) checkReader(false);
  if (state.grader && state.grader.reachable === null) checkGrader(false);
}
async function checkGrader(notifyUser) {
  if (graderAsking || state.mac_reader_only) return;
  graderAsking = true;
  renderGrader();
  try {
    state.grader = await api("/api/grader?refresh=1");
    graderAsked = Date.now();
    if (notifyUser) toast(state.grader.reachable ? "AI grader ready" : "AI grader offline. Check its address in Tools.");
  } catch (error) {
    if (notifyUser) toast(error.message);
  } finally {
    graderAsking = false;
    renderGrader();
  }
}
function renderModelStatus(service, name, checking) {
  const info = state[service] || {};
  const unknown = checking || info.reachable == null, down = !unknown && !info.reachable;
  const status = unknown ? "Checking " + (service === "reader" ? "card reader" : name) + "…" : name + (down ? " offline" : " ready");
  $(service + "-line").className = "readerline" + (down ? " down" : "");
  $(service + "-dot").className = "dot" + (unknown ? "" : down ? " crimson" : " emerald");
  $(service + "-text").textContent = status;
  $(service + "-check").disabled = checking;
  const detail = [
    info.detail, info.model, info.checked_at && "Checked " + info.checked_at.replace("T", " "),
    info.best_val_mae != null && "off by " + Number(info.best_val_mae).toFixed(2) + " of a grade on average, on cards it was not trained on"
  ].filter(Boolean).join(" · ");
  $(service + "-info").hidden = !detail;
  $(service + "-info-text").textContent = detail;
  renderProcessing();
  renderPipeline();
  if (typeof renderHome === "function" && !$("view-home").hidden) unlessHeld(renderHome);
}
function renderGrader() {
  renderModelStatus("grader", "AI grader", graderAsking);
}
// Ask the card reader whether it is there (the server asks; it takes a moment when the reader is gone)
async function checkReader(notifyUser) {
  if (readerAsking || state.mac_reader_only) return;
  readerAsking = true;
  renderReader();
  try {
    state.reader = await api("/api/reader?refresh=1");
    readerAsked = Date.now();
    if (notifyUser) toast(state.reader.reachable ? "Card reader ready" : "Card reader offline. Check its address in Tools.");
  } catch (error) {
    if (notifyUser) toast(error.message);
  } finally {
    readerAsking = false;
    renderReader();
  }
}
function renderReader() {
  renderModelStatus("reader", "Card reader", readerAsking);
}
async function setting(name, value) {
  try { await api("/api/settings", { [name]: value }); await refresh(); return true; } catch (error) { toast(error.message); await refresh().catch(() => {}); return false; }
}
function resetScanners(message = "") {
  scannerDiscovery++;
  scannersLoaded = pilotAvailable = false;
  $("refreshscanners").disabled = false;
  scannerError = message;
  clearScannerList();
}
function clearScannerList() {
  detectedScanners = [];
  for (const id of ["device", "pilot-device", "cal-device"]) {
    $(id).replaceChildren(h("option", {value:""}, id === "cal-device" ? "Select Refresh to find scanners" : "Choose a scanner"));
    $(id).value = "";
  }
}

// Devices can have identical display names. Keep the transport and address
// visible in the picker and show the exact SANE name again at confirmation.
const scannerAddress = name => name.replace(/^epsonds:net:/, "Wi-Fi · ").replace(/^epsonds:libusb:/, "USB · ");
function scannerLabel(item) {
  const endpoint = scannerAddress(item.device);
  return item.label && item.label !== item.device ? endpoint + " · " + item.label : endpoint;
}
const driverHelp = "To use the FF-680W pilot, install the private driver on the library computer, then refresh.";
async function loadScanners(notifyUser) {
  if (state.scanner !== true || !state.home?.source?.key || $("refreshscanners").disabled || disconnected() ||
      document.hidden || signingIn || feedRecovery || feedPosting || submitting || calSubmitting || busy("scan")) return;
  cancelFeedReview();
  const discovery = ++scannerDiscovery, key = state.home.source.key, root = state.library;
  const stale = () => discovery !== scannerDiscovery || key !== state.home?.source?.key || root !== state.library;
  const previous = $("device").value, chosen = $("pilot-device").value;
  $("refreshscanners").disabled = true;
  scannerError = "";
  scannersLoaded = pilotAvailable = false;
  updateScanMode();
  gateCalibration();
  try {
    // Verify the destination before contacting any device. A redirect or a
    // sign-in must never replay discovery without another deliberate click.
    const capabilities = await checkCaptureSupport({}, true);
    if (stale()) return;
    if (document.hidden || feedRecovery || disconnected() || busy("scan") || state.scanner !== true)
      throw new Error("Scanner setup changed. Refresh the scanner list when ready.");
    const info = await requestJSON("/api/scanners/v1", {cache:"no-store", redirect:"error"});
    if (stale()) return;
    if (info?.installed !== true || !Array.isArray(info.scanners))
      throw new Error("The server couldn’t list scanners. Check the scanner software or use Photos or Folder.");
    const found = info.scanners.filter(item => validScannerName(item?.device));
    if (new Set(found.map(item => item.device)).size !== found.length)
      throw new Error("The scanner list includes a repeated address. Check the connections and refresh.");
    const epsons = found.filter(pilotDevice), preferred = info.scanners.filter(item => item?.preferred === true);
    detectedScanners = found;
    scannersLoaded = true;
    pilotAvailable = !!epsons.length && capabilities.ff680w_pilot === true;
    // A default is not a saved preference or permission to pick a pilot address.
    // Keep a selected pilot blocked if a subsequent discovery loses support.
    if (!feedPreference && pilotAvailable && (previous
        ? found.some(item => item.device === previous && fastFoto680(item))
        : preferred.every(fastFoto680))) pilotMode = true;
    // A sole preferred device may be preselected on first discovery. If a
    // previous selection vanished, never silently substitute another device.
    const candidate = previous || (preferred.length === 1 ? preferred[0].device : "");
    $("device").replaceChildren(h("option", {value:""}, "Choose a scanner"),
      ...found.map(item => h("option", {value:item.device}, scannerLabel(item))));
    $("device").value = found.some(item => item.device === candidate) ? candidate : "";
    if (found.length && !$("device").value) $("scanoptions").open = true;
    $("pilot-device").replaceChildren(h("option", {value:""}, "Choose a scanner"),
      ...epsons.map(item => h("option", {value:item.device}, scannerLabel(item))));
    $("pilot-device").value = epsons.some(item => item.device === chosen) ? chosen : "";
    if (notifyUser && detectedScanners.length) toast(`Found ${detectedScanners.length} scanner${detectedScanners.length === 1 ? "" : "s"}`);
  } catch (error) {
    if (stale()) return;
    clearScannerList();
    scannerError = error.status === 401 ? "Sign in to CardAtlas, then refresh the scanner list." :
      error.status || error instanceof TypeError ? "Couldn’t check this server. Reconnect or update CardAtlas, then refresh." : error.message;
    if (notifyUser) toast(scannerError);
  } finally {
    if (!stale()) {
      $("refreshscanners").disabled = false;
      updateScanMode();
      showCalibrationDevices();
    }
  }
}
function selectedScanner() {
  const name = $(pilotMode ? "pilot-device" : "device").value;
  const item = listedScanner(name);
  return item && (!pilotMode || (pilotAvailable && pilotDevice(item))) ? item : null;
}
function validScannerName(name) {
  return typeof name === "string" && !!name && name.trim() === name && !/[\x00-\x1f\x7f]/.test(name) &&
    (!name.startsWith("epsonds:") || /^epsonds:[^\s:]+:\S+$/.test(name));
}
function listedScanner(name) {
  if (state.scanner !== true || !scannersLoaded || $("refreshscanners").disabled || scannerError || !validScannerName(name))
    return null;
  const matches = detectedScanners.filter(item => item.device === name);
  return matches.length === 1 ? matches[0] : null;
}
function scannerReady() {
  return !!selectedScanner();
}
function scannerHelp(ready, checking) {
  if (feedRecovery) return "Check the interrupted pass and saved pages before using the feeder.";
  if (!state.scanner) return "This server doesn’t have scanner software (SANE). Choose Photos or Folder to add existing scans.";
  if (!state.home?.source?.key) return "The library couldn’t be verified. Update the server before using the feeder.";
  if (checking || scannerError) return scannerError;
  if (!scannersLoaded) return "Connect the scanner by USB or Wi-Fi, then select Find scanner.";
  if (!detectedScanners.length) return "No scanner found. Check power and USB or Wi-Fi, then refresh. You can also use Photos or Folder.";
  const missingDriver = !pilotAvailable && detectedScanners.some(pilotDevice);
  if (pilotMode && !pilotAvailable) return missingDriver ? driverHelp :
    "No compatible Epson FF-680W was found. Check its connection and refresh, or choose Standard.";
  if (!ready) return pilotMode ? "Choose a listed Epson FF-680W for this pass." :
    "Choose one scanner in Scanner settings. Check its address before confirming.";
  return missingDriver ? driverHelp : "";
}
function updateScanMode() {
  const chips = [h("span", { className: "pill" }, pilotMode ? "600 dpi · Duplex · JPEG 100" : `${$("resolution").value} dpi`)];
  if (pilotMode) chips.push(h("span", {className:"pill"}, "Overscan + paper end"));
  const device = selectedScanner(), ready = !!device;
  const checking = state.scanner && $("refreshscanners").disabled;
  // If support disappears, leave the pilot selected and blocked. Changing to
  // standard scanning always takes a deliberate action.
  $("feed-modes").hidden = !pilotMode && (!state.scanner || !pilotAvailable);
  $("feed-standard").setAttribute("aria-pressed", String(!pilotMode));
  $("feed-pilot").setAttribute("aria-pressed", String(pilotMode));
  $("pilot-options").hidden = !pilotMode;
  $("pilot-single").hidden = !$("second").checked;
  $("pilot-cards").hidden = $("second").checked;
  $("pilot-hint").textContent = $("second").checked ? "Second look uses one card only." :
    "Load exactly the selected count. A second look takes one card.";
  $("refreshscanners").hidden = !!feedRecovery || !state.scanner || !state.home?.source?.key;
  $("refreshscanners").textContent = checking ? "Looking…" : scannersLoaded ? "Refresh" : "Find scanner";
  $("scanner-dot").hidden = !ready;
  $("source-feeder").title = ready ? "Scanner ready" : "Scanner setup";
  const help = scannerHelp(ready, checking);
  $("noscanner").textContent = help;
  $("noscanner").hidden = !help;
  $("scanoptions").hidden = !state.scanner || pilotMode;
  chips.push(h("span", {className: ready ? "pill scanner-choice" : "pill", title:device?.label || ""},
    checking ? "Checking for scanners…" : ready ? scannerAddress(device.device) : scannerError ? "Scanner unavailable" :
      detectedScanners.length ? "Choose scanner" : scannersLoaded ? "No scanner found" : "Scanner not checked"));
  if ($("second").checked) chips.push(h("span", { className: "pill warn" }, "Second look active"));
  if (!pilotMode && $("fullarea").checked) chips.push(h("span", { className: "pill" }, "Full scan area"));
  if (!pilotMode && $("single").checked) chips.push(h("span", { className: "pill" }, "Fronts only"));
  if ($("flip").checked) chips.push(h("span", { className: "pill" }, "Flip fronts"));
  $("scanmode").replaceChildren(...chips);
  gateIntake();
}
function beep() {
  try {
    const audio = new (window.AudioContext || window.webkitAudioContext)(), tone = audio.createOscillator(), volume = audio.createGain();
    tone.frequency.value = 880; volume.gain.value = 0.08;
    tone.onended = () => audio.close().catch(() => {});
    tone.connect(volume).connect(audio.destination); tone.start(); tone.stop(audio.currentTime + 0.25);
  } catch {}
}

function fillBatchSelect(id, batches, cards) {
  const chosen = $(id).value;
  $(id).replaceChildren(h("option", { value: "" }, "All boxes"),
    ...batches.map(batch => h("option", { value: batch }, `${batch} (${cards.filter(card => card.batch === batch).length})`)));
  $(id).value = batches.includes(chosen) ? chosen : "";
}
