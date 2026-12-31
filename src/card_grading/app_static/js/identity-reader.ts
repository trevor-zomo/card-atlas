interface IdentityCandidate extends Printing {
  reasons: string[]; ungraded?: string;
}
interface IdentityDetails extends IdentityItem {
  front_rotation: number; back_rotation: number; fields: Printing; candidates: IdentityCandidate[];
  facts: string[]; source: string; size: string;
  box_hint?: {count: number; total: number; year: string; brand: string} | null;
}
interface IdentityReviewState {
  box: string; filter: string; card: string; only: string; serial: number; search: number;
  data: IdentityDetails | null; writing: boolean; editing: boolean; choices: IdentityCandidate[];
  timer: number | null; readJob: WorkerJob | null; localJob: boolean | null; stopping: WorkerJob | null;
  readAfter: number; actions: HTMLElement | null; library: string | null; readLibrary?: string;
  pair: {verified: boolean; sync: (change?: boolean) => boolean} | null;
  source: string | null; notice: string | null;
}
interface LocalReadPlan {
  library: string; body: {batch: string; targets: Pick<IdentityItem, "card_id" | "version">[]}; more: boolean;
}
interface PendingMacRead {
  before: WorkerJob | null; panel: string; scanID: string; library: string; job: WorkerJob | null;
}

// Loading and searching never change a card. Local reading explicitly opts into saving clear matches.
const identityDialog = $("identity-review");
const idReview: IdentityReviewState = {box:"", filter:"active", card:"", serial:0, search:0, data:null, writing:false, editing:false,
  choices:[], timer:null, readJob:null, localJob:null, stopping:null, readAfter:-1, actions:null, library:null, pair:null, source:null, notice:null, only:""};
const identityQueue = (): AtlasState["identity_queue"] => state.identity_queue || {items:[], confirmed:0};
const identityKey = () => "identify." + (state.home?.source?.key || state.library);
function lastIdentity() {
  const key = identityKey(), previous = "identify." + state.library;
  const saved = remember(key, null);
  if (saved !== null || previous === key) return saved || "";
  const legacy = remember(previous, "");
  if (legacy) {
    store(key, legacy);
    store(previous, "");
  }
  return legacy;
}
const identityFields = ["year", "brand", "card_number", "player"] as const satisfies readonly (keyof Printing)[];
const identitySet = (c: Printing) => [c.year, nice(c.brand), "#" + c.card_number].join(" ");

function identityMessage(message = "") {
  $("identity-message").textContent = message;
  $("identity-message").hidden = !message;
}
function identityItems(boxOnly = false) {
  if (idReview.only) return identityQueue().items.filter(i => i.card_id === idReview.only);
  const cards = centerCards();
  return identityQueue().items.filter(item => (!idReview.box || cards.get(item.card_id)?.batch === idReview.box) &&
    (boxOnly || (idReview.filter === "active" ? item.status !== "later" :
      idReview.filter === "pairs" ? item.check_pair && item.status !== "later" :
      item.status === idReview.filter && (!item.check_pair || idReview.filter === "later"))));
}
const localReadNote = () => h("small", {},
  "Apple Vision reads both sides on the library Mac. Images stay there. Clear exact matches are saved and priced " +
  "automatically from the local guide. Uncertain reads go to review. No AI grading or scanning.");
function localReadPlan(data?: IdentityDetails | null): LocalReadPlan | null {
  const library = state.home?.source?.key;
  if (identityQueue().local_reader !== true || typeof library !== "string" || !library.trim()) return null;
  if (!data && idReview.only) return null;
  if (data && (data !== idReview.data || data.card_id !== idReview.card ||
      data.status !== "waiting" || data.read || data.check_pair || sharedScan(data) || data.can_read_local === false)) return null;
  const cards = centerCards(), seen = new Set<string>(), targets: LocalReadPlan["body"]["targets"] = [];
  const batch = data ? cards.get(data.card_id)?.batch ?? "" : idReview.box;
  if (typeof batch !== "string") return null;
  for (const item of identityItems(true)) {
    const {card_id, version} = item;
    if (data && card_id !== data.card_id) continue;
    if (seen.has(card_id)) return null;
    seen.add(card_id);
    if (!cards.has(card_id) || typeof card_id !== "string" || !card_id.trim() ||
        item.can_read_local !== true || item.status !== "waiting" || item.read || item.check_pair || sharedScan(item) ||
        typeof version !== "string" || !version.trim() || (data && data.version !== version)) continue;
    if (targets.length === 500) return {library, body:{batch, targets}, more:true};
    targets.push({card_id, version});
  }
  return targets.length ? {library, body:{batch, targets}, more:false} : null;
}
function localReadButton(data?: IdentityDetails | null) {
  const plan = localReadPlan(data);
  if (!plan) return null;
  const count = (plan.more ? "first 500" : plan.body.targets.length) + " unread";
  const button = centerButton("Read & price " + (data ? "this card" : count) + " on Mac",
    () => readLocalIdentities(plan, data), data && !idReview.only ? "" : "primary");
  button.dataset.read = "local";
  return button;
}

function sameReadSource(key: string, source: LibraryHome['source'] | undefined) {
  // A transient disconnect still belongs to the displayed library. Ignore
  // a completed switch. A key change without a replacement snapshot leaves
  // stale cards displayed, so require a fresh list in that case.
  if (key === state.home?.source?.key) return true;
  if (source === state.home?.source) waitForLocalCards();
  return false;
}

function waitForLocalCards() {
  // An older state reply cannot confirm this read or clear the pending refresh.
  idReview.readLibrary = identityKey();
  idReview.readAfter = appliedRequest = ++stateRequest;
  refreshPending = true;
}

// A dropped response is not a receipt. Observe the work lane without assigning
// the next job to this request or claiming its results belong to a specific card.
let unknownMacRead: PendingMacRead | null = null;
function checkMacReadAfterLoss(before: WorkerJob | null, panel: string, scanID = "") {
  waitForLocalCards();
  unknownMacRead = {before, panel, scanID, library:identityKey(), job:null};
}
function observeUnknownMacRead(work: WorkerJob | null) {
  const pending = unknownMacRead;
  if (!pending) return;
  if (pending.library !== identityKey()) {
    unknownMacRead = null;
    return;
  }
  if (!pending.job) {
    if (work?.kind !== "identities" || sameWorkJob(work, pending.before)) {
      if (appliedRequest > idReview.readAfter) unknownMacRead = null;
      return;
    }
    pending.job = work;
  }
  const match = work && sameWorkJob(work, pending.job);
  if (match && work.state === "running") return;
  unknownMacRead = null;
  // A refresh while the read was running still contains the old selection.
  if (!match || !sameWorkJob(state.jobs?.work, work) || state.jobs.work?.state !== work.state)
    waitForLocalCards();
  if (pending.scanID) turns[pending.scanID] = (turns[pending.scanID] || 0) + 1;
  const warning = "Read receipt unavailable. Check Jobs and the refreshed cards." +
    (match && work.problem ? " Last job reported " + work.problem : "");
  return () => {
    if (pending.panel === "identity" && identityDialog.open) identityMessage(warning);
    if (centerDialog.open && centerState.page === pending.panel) centerMessage(warning);
  };
}
// The same number can identify a different read after a restart. Older servers omit request_id.
type WorkReference = Pick<WorkerJob, "lane" | "kind" | "number" | "request_id">;
function sameWorkJob(a: WorkReference | null, b: WorkReference | null) {
  return !!a && !!b && a.lane === b.lane && a.kind === b.kind && a.number === b.number && a.request_id === b.request_id;
}

function localReadReceipt(job: WorkerJob, before: WorkerJob | null, requireId = false) {
  if (!validEnvelope(job) || job.kind !== "identities" || job.lane !== "work" ||
      !Number.isSafeInteger(job.number) || job.number <= 0 || !Array.isArray(job.log) ||
      !["running","done","failed"].includes(job.state) ||
      ((requireId || job.request_id !== undefined) &&
        (typeof job.request_id !== "string" || !/^mac:[a-f0-9]{32}$/.test(job.request_id))) ||
      sameWorkJob(job, before) || (lanes.work !== before && !sameWorkJob(lanes.work, before) &&
        !sameWorkJob(lanes.work, job)))
    throw new Error("Unexpected read receipt.");
  unknownMacRead = null;
  // A jobs poll can overtake this reply, including the final result.
  return lanes.work && sameWorkJob(lanes.work, job) && (!busy("work") || job.state === "running") ? lanes.work : job;
}

async function readLocalIdentities(plan: LocalReadPlan, data?: IdentityDetails | null) {
  if (!identityDialog.open || idReview.writing || secondClick || busy("work") || disconnected() ||
      idReview.readAfter >= appliedRequest) return;
  if (idReview.editing) return identityMessage("Finish editing before reading on the Mac.");
  if (JSON.stringify(plan) !== JSON.stringify(localReadPlan(data)))
    return identityMessage("The library, box or cards changed. Check the list before reading.");
  const before = lanes.work, source = state.home?.source;
  idReview.writing = true;
  identityProgress();
  identityMessage("Starting the read on the library Mac…");
  try {
    let job: WorkerJob = await requestJSON("/api/identities/local/v1", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify(plan.body),
      signal:window.AbortSignal?.timeout?.(30000)});
    job = localReadReceipt(job, before);
    idReview.readJob = job;
    idReview.localJob = job.state === "running";
    identityMessage("Reading on the library Mac. Clear matches will be saved and priced.");
    // A pending idle poll must not hide Stop. trackJob schedules the next poll.
    polling = null;
    if (!idReview.localJob || stateRequest > appliedRequest) waitForLocalCards();
    trackJob(job);
  } catch (error) {
    // The Mac may have accepted the work. Only retry the state read.
    if (!sameReadSource(plan.library, source)) return;
    checkMacReadAfterLoss(before, "identity");
    const status = errorStatus(error) ?? 0;
    identityMessage(status === 401 ? "Sign in again, then check the list before reading." :
      status >= 400 && status < 500 && errorMessage(error) ? errorMessage(error) :
      "Couldn’t confirm the Mac read. Check Jobs and the refreshed list before starting another read.");
  } finally {
    idReview.writing = false;
    if (identityDialog.open) identityProgress();
  }
}

function identitySummary() {
  const {items, confirmed, local_reader} = identityQueue();
  if (local_reader !== true) return {text:confirmed + " confirmed · " + items.length + " left",
    value:confirmed, total:items.length + confirmed, label:"Identities confirmed"};
  // Queue confirmations count explicit review decisions. A Mac match saves a
  // card directly. Count current identities in this box, excluding disputed ones.
  const pending = identityItems(true), left = new Set(pending.map(i => i.card_id)), cards = centerCards();
  let mac = 0, hand = 0, other = 0, protectedCards = 0, pairs = 0, drafts = 0;
  for (const c of cards.values()) {
    if (!c.card_code || isRescan(c) || left.has(c.card_id) || (idReview.box && c.batch !== idReview.box)) continue;
    if (c.read_by === "Mac" && c.read_source === "device") mac++;
    else if (c.read_by === "hand") hand++;
    else other++;
  }
  for (const item of pending) {
    if (cards.get(item.card_id)?.protection) protectedCards++;
    else if (item.check_pair) pairs++;
    else if (item.read) drafts++;
  }
  const value = mac + hand + other;
  const text = [mac && mac + " identified on Mac", hand && hand + " identified by hand",
    other && other + (mac || hand ? " other saved" : " identified"), pending.length + " left",
    drafts && drafts + (drafts === 1 ? " draft" : " drafts"), pairs && pairs + (pairs === 1 ? " conflict" : " conflicts"),
    protectedCards && protectedCards + " protected"].filter(Boolean).join(" · ");
  return {text, value, total:value + pending.length, label:"Cards identified"};
}

async function stopIdentityRead(job: WorkerJob, library: string, fromReview = true) {
  const current = () => identityKey() === library && busy("work") && sameWorkJob(lanes.work, job) &&
    lanes.work?.kind === "identities" && lanes.work.cancellable;
  if ((fromReview && !identityDialog.open) || !current() || sameWorkJob(idReview.stopping, job)) return;
  idReview.stopping = job;
  if (identityDialog.open) identityProgress();
  try {
    // A jobs poll can finish this read or show a newer job while Stop is
    // in flight. Never replace live progress with a cancellation receipt.
    const receipt: WorkerJob = await requestJSON("/api/cancel", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({lane:"work", number:job.number, request_id:job.request_id}),
      signal:window.AbortSignal?.timeout?.(30000)});
    if (!sameWorkJob(receipt, job)) throw new Error();
  } catch (error) {
    if (!current() || !sameWorkJob(idReview.stopping, job)) return;
    idReview.stopping = null;
    const message = errorStatus(error) === 409 && errorMessage(error) ? errorMessage(error) : "Couldn’t confirm Stop. Check Jobs.";
    if (identityDialog.open) identityMessage(message);
    else toast(message);
    if (identityDialog.open) identityProgress();
  }
}

function identityProgress() {
  const job = lanes.work, running = busy("work") && job?.kind === "identities";
  const progress = running ? {text:job.total ? "Reading " + job.done + " of " + job.total : "Reading cards…",
    value:job.done || 0, total:job.total, label:"Cards read"} : identitySummary();
  // (made once and then changed in place: Stop is still there when the press on it ends, and keeps the keyboard)
  const box = $("identity-progress");
  if (!box.children.length)
    box.append(h("span"), h("progress"), centerButton("Stop", () => {}));
  box.hidden = !!idReview.only && !running;
  const [words, bar, stop] = Array.from(box.children) as [HTMLSpanElement, HTMLProgressElement, HTMLButtonElement];
  words.textContent = progress.text;
  Object.assign(bar, {max:progress.total || 1, value:progress.value, ariaLabel:progress.label});
  const library = identityKey();
  if (!running || !sameWorkJob(idReview.stopping, job)) idReview.stopping = null;
  stop.hidden = !running || !job.cancellable;
  stop.disabled = !!idReview.stopping;
  stop.textContent = stop.disabled ? "Stopping…" : "Stop";
  stop.onclick = stop.hidden || !job ? null : () => stopIdentityRead(job, library);
  if (stop.hidden) stop.blur();
  if (idReview.localJob && !sameWorkJob(job, idReview.readJob)) {
    idReview.readJob = idReview.localJob = null;
    waitForLocalCards();
    identityMessage("The Mac read is no longer the current job. Check Jobs and the refreshed list.");
  } else if (job && !running && sameWorkJob(job, idReview.readJob)) {
    idReview.readJob = null;
    if (idReview.localJob) {
      // The final jobs poll may precede the updated cards, or that state read may fail.
      if (!sameWorkJob(state.jobs?.work, job) || state.jobs.work?.state !== job.state) waitForLocalCards();
      idReview.localJob = null;
    }
    const summary = job.state === "done" && job.message && job.problem ?
      [...new Set((job.message + " " + job.problem).split(/(?<=[.!?])\s+/))].join(" ") : job.problem || job.message;
    identityMessage(summary || (job.state === "failed" ? "The read failed. Check Jobs." : "Reading finished."));
  }
  for (const select of $("identity-filters").querySelectorAll("select")) select.disabled = idReview.writing;
  for (const button of identityDialog.querySelectorAll<HTMLButtonElement>("[data-read]"))
    button.disabled = busy("work") || idReview.writing || disconnected() ||
      (button.dataset.read === "local" && idReview.readAfter >= appliedRequest);
  idReview.pair?.sync();
  if (!idReview.writing) holdFocus(identityDialog);
}
function identityFilters() {
  const cards = centerCards();
  const batches = [...new Set<string>(identityQueue().items.map(i => cards.get(i.card_id)?.batch).filter((s): s is string => !!s))].sort();
  const local = identityQueue().local_reader === true;
  if (idReview.box && !batches.includes(idReview.box)) {
    // Finishing the selected box must not silently select all remaining boxes.
    batches.unshift(idReview.box);
  }
  const select = (label: string, key: "box" | "filter", options: [string, string][]) => {
    const el = h("select", {ariaLabel:label}, options.map(([value,name]) => h("option", {value}, name)));
    el.value = idReview[key];
    el.onchange = () => {
      if (idReview.writing) { el.value = idReview[key]; return; }
      idReview[key] = el.value;
      if (key === "box") idReview.filter = "active";
      identityMessage();
      showIdentity();
    };
    el.disabled = idReview.writing;
    return el;
  };
  const here = identityItems(true), later = here.filter(item => item.status === "later").length;
  const waiting = here.filter(item => item.status === "waiting" && !item.check_pair && !sharedScan(item) &&
    item.can_read !== false).length;
  const check = here.filter(item => item.status === "review" && !item.check_pair).length;
  const suggested = here.filter(item => item.status === "suggested" && !item.check_pair).length;
  const pairs = here.filter(item => item.check_pair && item.status !== "later").length;
  const mac = localReadButton();
  // The review filter only changes the list. The batch action covers the
  // chosen box, even while the operator is looking at a single conflict.
  const box = idReview.box;
  const read = centerButton("Read " + waiting + " missing" + (box ? " in this box" : " across all boxes") +
    (local ? " with model" : ""), modelReadAction({batch:box}), local ? "" : "primary");
  read.dataset.read = "batch";
  $("identity-filters").replaceChildren(select("Box", "box", [["","All boxes"], ...batches.map((s): [string, string] => [s,s])]),
    select("Review list", "filter", [["active","To review (" + (here.length - later) + ")"],
      ["waiting","Unread (" + waiting + ")"], ["suggested","Suggestions (" + suggested + ")"],
      ["review","Check details (" + check + ")"],
      ["pairs","Conflicts (" + pairs + ")"],
      ["later","Later (" + later + ")"]]), ...(mac ? [mac] : []),
    ...(waiting && identityQueue().external_reader !== false ? [read] : []), ...(mac ? [localReadNote()] : []));
  if (idReview.data && idReview.actions) identityActions(idReview.actions, idReview.data);
  identityProgress();
}

// A queue refresh can replace either face or update shared-file details independently of the open draft.
const identitySource = (card?: CardView) => !card ? null : JSON.stringify([identityKey(), state.library, card.card_id,
  card.front_file, card.back_file, scanVersion(card), card.protection, card.shared_faces || ""]);
const identityNotice = (item?: IdentityItem) => !item ? null : JSON.stringify([item.shared_faces || "", item.pair_hint || ""]);
