type AddSource = typeof sources[number];
interface ExistingUpload {
  already_added: true; upload_id: string; card_ids: string[];
}
type ImportReceipt = WorkerJob | ExistingUpload;
function existingUpload(receipt: ImportReceipt): receipt is ExistingUpload {
  return receipt.already_added === true;
}
interface RescanFields {
  rescan_target?: string; rescan_stamp?: string; rescan_code?: string; rescan_step?: string;
}
interface PhotoPair {front: File; back?: File}
interface PhotoSelection {
  batch: string; id: string; second: boolean; throughPlastic: boolean; target?: string; step?: string;
}
interface RescanTarget {
  id: string; stamp: string; code: string; batch: string; library: string; image: string; version: string;
  step?: string; source?: string; job?: number; request_id?: string;
}
interface PreparedRescan extends RescanTarget {source: AddSource; single: boolean; resolution: string}
interface CaptureCapabilities {
  version: number;
  saved_scan_routes_v1?: boolean; protected_retries?: boolean;
  ok: boolean; app: string; library_key: string; library: string;
  scanner?: boolean; feeder_confirmation?: boolean; feeder_routes_v1?: boolean; feeder_receipts?: boolean;
  reviewed_rescans?: boolean; ff680w_pilot?: boolean; protected_cards?: boolean; protected_routes_v1?: boolean;
  targeted_rescans?: boolean; guided_rescans?: boolean;
}
interface CaptureOptions {
  pilot_cards?: number | null; protected?: boolean; rescan_target?: string; rescan_step?: string; second_look?: boolean;
}
interface FeedPlan {
  purpose: string; path: string; count: number | null; title: string; detail: string; target?: string | false;
  privateDriver?: boolean;
  body: CaptureOptions & {device: string; batch?: string; resolution?: number};
}
type FeedBuilder = () => FeedPlan | undefined;
interface FeedReview {
  pass: NonNullable<ReturnType<typeof currentPass>>; build: FeedBuilder; expires: number; used: boolean; timer: number;
}
interface FeedMarker {
  library: string; root: string; request_id: string; kind: "calibration" | "scan"; number?: number;
}
type FeedReminder = (FeedMarker | {unavailable: true; library?: never; root?: never; request_id?: never; kind?: never; number?: never})
  & {evidence?: string | null; checking?: boolean; error?: string | null; unavailable?: boolean};
type LooseSelection = {files: PhotoPair[] | string | null; root: string; key: string};
const isSource = (value: string): value is AddSource => sources.some(source => source === value);

// The three ways into the library share a box and the server's scan lane.
const sources = ["photos", "feeder", "folder"] as const;
let addSource: AddSource | undefined, submitting = false;
let photos: PhotoPair[] = [], backTarget: PhotoPair | null = null;
let uploadKey: PhotoSelection | null = null, photoLibrary: string | undefined;
let previewUrls: string[] = [];
let preparedRescan: PreparedRescan | null = null;
let photoApproval: string | null = null, checkingPhotos = false;
let feedReview: FeedReview | null = null, feedPosting = false;
let feedPermit: {path: string; body: string} | null = null, feedWatch: FeedMarker | null = null;
const feedKey = "cards.pendingFeeder";
let feedRecovery = readFeedMarker();

// Never infer loose paper from a missing or unchecked protection flag.
// A loose choice is temporary and belongs to one selection only.
const protection = {photos:false, folder:remember("folderProtected", "") === "1"};
const looseSelection: Partial<Record<AddSource, LooseSelection | null>> = {photos:null, folder:null};
const paperChoice = "Choose loose paper only if every card is uncovered. Otherwise choose Protected or unsure.";
function fileSelection(source?: AddSource) {
  return source === "photos" ? (photos.length ? photos : null) :
    source === "folder" ? $("folder").value.trim() : null;
}
function clearLoose(source: AddSource) {
  looseSelection[source] = null;
  if (source === addSource) $("loose-input").checked = false;
}
function loosePaper(source: AddSource) {
  const draft = looseSelection[source];
  return !!draft && draft.files === fileSelection(source) && draft.root === state.library &&
    draft.key === state.home?.source?.key;
}
const protectedImport = (source: string | undefined = addSource) => (source === "photos" || source === "folder") &&
  (source === addSource ? $("protected-input").checked : protection[source]);
const protectedDraft = () => protectedImport("photos") ? "photos" : protectedImport("folder") ? "folder" : "";
const incompatibleImport = () => protectedImport() &&
  (!!preparedRescan || $(addSource === "photos" ? "photo-second" : "second").checked);
function chooseProtection(loose: boolean) {
  if (addSource !== "photos" && addSource !== "folder") return;
  clearLoose(addSource);
  if (loose && fileSelection(addSource)) {
    $("protected-input").checked = false;
    looseSelection[addSource] = {files:fileSelection(addSource), root:state.library, key:state.home?.source?.key};
    $("loose-input").checked = true;
  }
  protection[addSource] = protectedImport();
  if ($("add-error").textContent === paperChoice) addError("");
  if (addSource === "photos") clearPhotoCheck();
  gateIntake();
  gateCalibration();
  renderProcessing();
}
$("protected-input").addEventListener("change", () => chooseProtection(false));
$("loose-input").onchange = () => chooseProtection($("loose-input").checked);

function clearPhotoCheck() {
  photoApproval = null;
  $("photo-checks").hidden = true;
  $("photo-checks").replaceChildren();
}

// A shortcut from a card only applies to that box, source and next upload.
// Returning to a regular stack must also restore its usual scan settings.
function clearPreparedRescan() {
  if (!preparedRescan) return;
  cancelFeedReview();
  const {source, single, resolution} = preparedRescan;
  preparedRescan = null;
  $("prepared-card").hidden = true;
  if (source === "photos") {
    clearPhotoCheck();
    $("photo-second").checked = false;
    $("photo-rescan").hidden = true;
    gateIntake();
  } else {
    $("second").checked = false;
    $("single").checked = single;
    if (source === "feeder") $("resolution").value = resolution;
    updateScanMode();
  }
}

function chooseSource(source: string) {
  if (!isSource(source) || submitting || feedPosting || preparedRescan?.job) return;
  if (preparedRescan && source !== preparedRescan.source) clearPreparedRescan();
  if (addSource !== source) {
    cancelFeedReview();
    if (addSource && addSource !== "feeder") protection[addSource] = protectedImport();
    $("protected-input").checked = source !== "feeder" && !!protection[source];
    $("loose-input").checked = loosePaper(source);
  }
  addSource = source;
  for (const name of sources) {
    $("source-" + name).setAttribute("aria-pressed", String(source === name));
    $("from-" + name).hidden = source !== name;
  }
  $("scan-flags").hidden = source === "photos";
  $("scan").hidden = source !== "feeder";
  $("import").hidden = source !== "folder";
  $("calibration").hidden = source !== "feeder" && location.search !== "?calibration=1";
  addError("");
  updateScanMode();
  gateCalibration();
  renderProcessing();
}

function renderIntake() {
  const first = !state.cards.length;
  $("add-title").textContent = first ? "Add your first card" : "Add cards";
  $("welcome").hidden = !first;
  if (!addSource) {
    const last = remember("source", "");
    chooseSource(isSource(last) && (last !== "feeder" || state.scanner) ? last : "photos");
  }
  updateScanMode();
  renderProcessing();
}

function openModelSettings(field: string) {
  if (state.mac_reader_only) return;
  showTab("tools");
  $("servers").scrollIntoView({block: "start"});
  $(field).focus({preventScroll: true});
}

function renderProcessing() {
  const auto = $("auto").checked;
  const throughPlastic = protectedImport();
  const local = state.mac_reader_only === true;
  $("auto-option").hidden = local;
  $("manual-reader").hidden = !local;
  if (local) {
    $("readerline").hidden = true;
    $("manual-reader").textContent = throughPlastic
      ? "Mac reader only. Check protected images by hand in Identify cards. Automatic grading stays off."
      : "Mac reader only. New cards are measured after import. Use Tools → Identify cards to read saved pairs and check local prices.";
    return;
  }
  const offline = [];
  if (state.reader?.reachable === false) offline.push("Card reader");
  if (!throughPlastic && state.grader?.reachable === false) offline.push("AI grader");
  $("auto-label").textContent = throughPlastic
    ? "Automatically identify and price cards" : "Automatically identify and grade cards";
  $("auto-help").textContent = throughPlastic
    ? (auto ? "This setting also grades loose cards in all boxes. Protected cards skip grading." :
      "Use Tools to identify and price protected cards later.")
    : auto
    ? "Check the scans, grades and available prices in Cards."
    : "New cards are still measured. Run identification and grading later in Tools.";
  $("readerline").hidden = !auto || !offline.length;
  $("readerdot").className = "dot amber";
  $("readertext").textContent = offline.join(" and ") + " offline. You can still add cards and edit their details.";
  $("readercheck").disabled = readerAsking || graderAsking;
}

function gateIntake() {
  renderFeedRecovery();
  if (positionCheck && !currentPositionCheck(positionCheck)) clearPositionCheck();
  const busyNow = submitting || feedPosting || busy("scan") || disconnected();
  for (const control of document.querySelectorAll("#failedlist button, #failedlist input"))
    control.disabled = busyNow || !!feedReview || !!positionCheck?.pending;
  const blocked = protectedDraft(), conflict = incompatibleImport();
  const reason = blocked ? protectedDraftNote(blocked) : preparedRescan && targetProblem(preparedRescan);
  const scanBlocked = busyNow || !!reason || !!feedReview || !!feedRecovery || !scannerReady() || !state.home?.source?.key;
  $("scan").disabled = scanBlocked || (pilotMode && !$("second").checked && !pilotCounts.includes(Number($("pilot-cards").value)));
  $("scan").textContent = pilotMode ? "Review FF-680W pilot" : "Review feeder pass";
  $("closerscan").disabled = scanBlocked || !!preparedRescan || !$("closer").open || !closerAllowed();
  $("closerscan").textContent = pilotMode ? "Review pilot · 1 card" : "Review 600 dpi rescan";
  $("feed-blocked").hidden = addSource !== "feeder" || !reason;
  if (!$("feed-blocked").hidden) $("feed-blocked").replaceChildren(reason || "",
    blocked ? h("button", {type:"button", className:"small", onclick:() => chooseSource(blocked)},
      blocked === "photos" ? "Review photos" : "Review folder") : "");
  $("protection-conflict").hidden = !conflict;
  $("import").disabled = busyNow || conflict;
  const needsPair = preparedRescan?.source === "photos" && (photos.length !== 1 || !photos[0]?.back);
  $("upload").disabled = busyNow || conflict || !photos.length || needsPair;
  $("upload").textContent = checkingPhotos ? "Checking photos…" : submitting && addSource === "photos" ?
    "Uploading…" : photoApproval ? "Add anyway" : "Add " + cardsOf(photos.length);
  // A draft belongs to its upload until the server finishes cropping it.
  const locked = submitting || feedPosting || !!preparedRescan?.job || (busy("scan") && uploadKey && lanes.scan?.upload_id === uploadKey.id);
  $("batch").disabled = $("prepared-cancel").disabled = !!locked;
  $("photo-actions").hidden = addSource !== "photos" || !photos.length;
  for (const source of ["photos", "folder"] as const) if (!loosePaper(source)) clearLoose(source);
  $("more-photos").disabled = !!locked;
  $("protected-choice").hidden = addSource === "feeder" || (!fileSelection(addSource) && !protectedImport());
  $("loose-input").disabled = !!locked || !fileSelection(addSource);
  $("clear-folder").hidden = !protectedImport("folder");
  $("protected-input").disabled = $("folder").disabled = $("clear-folder").disabled = !!locked;
  for (const source of sources) $(`source-${source}`).disabled = !!locked;
  for (const id of ["second", "photo-second"] as const) $(id).disabled = !!locked || (protectedImport() && !$(id).checked);
  $("second-hint").textContent = addSource !== "feeder" ? "Use loose-card images with all four edges visible." :
    !$("second").checked ? "Select this only for a known copy that needs another pass." :
    pilotMode ? "One eligible card only. Keep the same face up and rotate the card 180°." :
    "For eligible cards, keep the same face up and rotate each card 180°. If a long edge led, the other long edge goes in first.";
  $("single-choice").hidden = !!preparedRescan || (pilotMode && addSource === "feeder");
  $("single").disabled = !!locked || !!preparedRescan || (pilotMode && addSource === "feeder");
  $("resolution").disabled = !!locked || preparedRescan?.source === "feeder";
  for (const id of ["feed-standard", "flip", "fullarea"] as const) $(id).disabled = !!locked;
  for (const id of ["device", "pilot-device"] as const) $(id).disabled = !!locked || !scannersLoaded || $("refreshscanners").disabled;
  $("feed-pilot").disabled = !!locked || !pilotAvailable;
  $("pilot-cards").disabled = !!locked || $("second").checked;
  for (const button of document.querySelectorAll("#from-photos button:not(#upload)")) button.disabled = !!locked;
  const hint = checkingPhotos ? "Checking focus, edges and possible duplicates…"
    : submitting || feedPosting ? "Sending to your library…"
    : disconnected() ? "Reconnect to add cards. Keep this page open to keep your selection."
    : busy("scan") ? "You can add more cards when the current job finishes."
    : busy("work") && lanes.work?.kind === "pipeline" ? "You can add more cards while the last ones are being graded." : "";
  $("scanhint").hidden = !hint;
  $("scanhint").textContent = hint;
}

function addError(message: string) {
  $("add-error").textContent = message;
  $("add-error").hidden = !message;
  $("folder").setAttribute("aria-invalid", "false");
}

function boxError(name: string) {
  if (!name) return "Enter a box name to keep these cards together.";
  if (name.length > 120) return "Use at most 120 characters for the box name.";
  if (name.includes("..")) return "Use single dots in the box name.";
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(name))
    return "Start with a letter or number. Use only A–Z, 0–9, dots, dashes and underscores.";
  return "";
}

function validateBox() {
  const name = $("batch").value.trim(), message = boxError(name);
  if (preparedRescan && name !== preparedRescan.batch) clearPreparedRescan();
  const ok = !message;
  $("batch").setAttribute("aria-invalid", String(!ok));
  $("box-error").hidden = ok;
  if (!ok) {
    const suggestion = name.replace(/^[^A-Za-z0-9]+/, "").replace(/[^A-Za-z0-9_.-]+/g, "-")
      .replace(/\.{2,}/g, ".").slice(0, 120) || "box01";
    $("box-error").replaceChildren(
      h("span", {}, message),
      h("button", {type: "button", className: "small", onclick: () => {
        $("batch").value = suggestion;
        validateBox();
        $("batch").focus();
      }}, "Use " + suggestion));
  }
  return ok;
}

// A quote can be a reason to protect a physical card even when it cannot support a payout.
function handlingAmount(value: unknown) {
  if (value == null || value === "") return 0;
  if (typeof value === "number" && value >= 0) return value;
  if (typeof value === "string" && /^(?:\d+\.?\d*|\.\d+)$/.test(value.trim())) return Number(value);
  return Infinity; // Treat a malformed amount as a handling warning.
}
function handlingPriceHold(card: CardView) {
  if (priceUnconfirmed(card)) return true;
  const {keep_value = 5, fee = 25, min_gain = 50} = state.settings || {};
  const raw = handlingAmount(card.price_ungraded), threshold = handlingAmount(keep_value) || 5;
  if (!Number.isFinite(threshold) || [raw, card.value, card.worth, card.price_dearest]
      .some(value => handlingAmount(value) >= threshold)) return true;
  const cost = handlingAmount(fee), minimum = handlingAmount(min_gain);
  const cents = (value: number) => Math.round(value * 100);
  const high = (quote: number) => quote > 0 && (!Number.isFinite(cost + minimum) ||
    cents(quote) - cents(raw) - cents(cost) >= cents(minimum));
  if (high(handlingAmount(card.judged_price))) return true;
  const price = (grade: number) => handlingAmount(card[`price_psa${grade}`]);
  if (card.own_grade || card.ai_grade)
    return [card.own_grade, card.ai_grade].some(grade => grade && high(price(Number(grade))));
  // Retain the old ceiling scenario for handling only. A higher, unselected quote is not a pull.
  let limit = Number(card.year) > 0 && Number(card.year) < 1980 ? 8 : 9;
  for (const grade of [card.scan_grade, card.grade_review?.ceiling, card.centring_grade, card.condition_grade])
    if (Number(grade) > 0 && Number.isInteger(Number(grade))) limit = Math.min(limit, Number(grade));
  for (let grade = limit; grade >= 1; grade--) {
    const quote = price(grade);
    if (quote) return high(quote);
  }
  return false;
}
// Pulls are replaced with each library snapshot. Do not rescan the full list per selected card.
let handlingList: StoragePull[] | undefined, handlingIds = new Set<string>();
function mandatoryPull(card: CardView) {
  const list = state.home?.storage?.pulls;
  if (list !== handlingList) {
    handlingList = list;
    handlingIds = new Set((list || []).filter(p => p.state !== "returned" &&
      (p.kinds?.includes("aside") || p.kinds?.includes("submit"))).map(p => p.card_id));
  }
  return handlingIds.has(card.card_id);
}
function requiresNonFeeder(card: CardView) {
  const current = state.rescan_session?.current;
  // A pending or failed safety edit still describes the copy in the collector’s hands.
  const edits = cardEdits.get(card.card_id);
  if (edits && [...(edits.pending || []), edits.failed].some(change => Object.keys(change || {}).some(key =>
    ["protection", "miscut", "triage", "kept_apart", "value", "own_grade"].includes(key) || key.startsWith("price_"))))
    return true;
  if (current?.card_id === card.card_id && current.feeder_allowed !== true) return true;
  return !!(card.feeder_hold || card.protection || card.grading_status || disputedReturn(card) || card.miscut || card.set_aside || card.kept_apart === "yes" ||
    card.worth_grading || card.triage === "submit" || card.grade_review?.action === "verify" ||
    mandatoryPull(card) || handlingPriceHold(card));
}
const fileAdvice = "Keep this card out of the feeder. Use Photos or Folder for existing images.";
// Replace only handling instructions. Keep counts, margins and advice about the saved originals.
function captureAdvice(text: string) {
  if (!text) return text;
  const hint = text.replace(/Move the light to one side or tilt the sleeve away from it\./i,
    "For photos, move the light to one side. Keep sleeves and holders out of the feeder.");
  const handling = /opposite (?:long |short )?edge|feed this card flat|rescan both sides at 600 dpi/i;
  if (!handling.test(hint)) return hint;
  const findings = hint.split(/(?<=[.!?])\s+/).filter(sentence => !handling.test(sentence));
  if (/600 dpi/i.test(hint)) findings.push("Look for 600 dpi images with backing around all four edges.");
  return [...findings, "Check both saved originals for clear edges. Use photos or files for protected, damaged or valuable cards or unknown stock."].join(" ");
}
const protectedDraftNote = (source: string) => "Your " + (source === "photos" ? "photos are" : "folder is") +
  " marked as protected. Finish or clear that selection before using the feeder.";
const closerCards = () => state.cards.filter(card => !isRescan(card) && closerLook(card));
function closerAllowed() {
  const cards = closerCards();
  return !!cards.length && !cards.some(requiresNonFeeder);
}
function rescanTarget(card: CardView, step?: string): RescanTarget {
  return {id:card.card_id, stamp:card.scanned_at, code:card.card_code, batch:card.batch,
    library:state.home?.source?.key, image:card.image_revision, version:card.edit_version, step};
}
function targetProblem(target: RescanTarget) {
  const card = centerCards().get(target.id), session = state.rescan_session;
  if (!card || isRescan(card) || !target.library || target.library !== state.home?.source?.key ||
      target.stamp !== card.scanned_at || target.code !== card.card_code || target.batch !== card.batch ||
      target.image !== card.image_revision || target.version !== card.edit_version ||
      (target.step && (session?.step !== target.step || session.current?.card_id !== target.id ||
        session.current.phase !== "ready"))) return "The original or session changed. Check the card in the library.";
  if (card.protection || card.grading_status)
    return "Protected, submitted and graded cards can’t have a grading rescan. Use Photos or Folder for a separate import.";
  if (card.grade_review?.action === "verify") return "Check the scan pair before preparing a second look.";
  if (target.source === "feeder" && requiresNonFeeder(card)) return fileAdvice;
  return "";
}

// A legacy server might ignore protection or attach a scan to the wrong copy.
// Only rely on capabilities advertised by this library.
async function captureCapabilities() {
  const key = state.home?.source?.key, root = state.library;
  const info: CaptureCapabilities = await requestJSON("/api/ping", {cache:"no-store", redirect:"error"});
  if (info?.ok !== true || info.app !== "card-grading")
    throw new Error("Couldn’t verify the CardAtlas server. Check the address and update the server if needed.");
  if (!key || key !== state.home?.source?.key || info.library_key !== key || !root || root !== state.library || info.library !== root)
    throw new Error("Couldn’t verify the original library. Reconnect to the same library before continuing.");
  return info;
}
async function checkCaptureSupport(body: CaptureOptions, feeder = false, privateDriver = false) {
  if (!feeder && !body.pilot_cards && !body.protected && !body.rescan_target) return;
  const info = await captureCapabilities();
  if (feeder && info.scanner !== true)
    throw new Error("The server can’t use a scanner. Check the scanner software or use Photos or Folder.");
  if (feeder && info.feeder_confirmation !== true)
    throw new Error("Update CardAtlas on the library computer to confirm feeder passes. You can still use Photos or Folder.");
  if (feeder && info.feeder_routes_v1 !== true)
    throw new Error("Update CardAtlas on the library computer before using the scanner. Photos and Folder are still available.");
  if (feeder && info.feeder_receipts !== true)
    throw new Error("Update CardAtlas on the library computer to track individual feeder passes. You can still use Photos or Folder.");
  if (feeder && body.second_look && info.reviewed_rescans !== true)
    throw new Error("Update CardAtlas on the library computer to recheck the original cards before a feeder rescan.");
  if ((body.pilot_cards || privateDriver) && info.ff680w_pilot !== true) throw new Error(driverHelp);
  if (body.protected && (info.protected_cards !== true || info.protected_routes_v1 !== true))
    throw new Error("Update the library server to import protected cards. Your selection is still here.");
  if ((body.rescan_target && info.targeted_rescans !== true) || (body.rescan_step && info.guided_rescans !== true))
    throw new Error("Update the library server to use a prepared rescan.");
  return info;
}

// A guided session can open from Home before the collector visits scanner setup.
function guidedScannerReady() {
  return !preparedRescan && !feedRecovery && scannerReady();
}
// Keep a description of the exact pass being reviewed. Rebuild it from live
// controls and library data again after any asynchronous preflight work.
function scannerPass(purpose: "stack" | "closer" | "guided", target: RescanTarget | null) {
  const guided = purpose === "guided", closer = purpose === "closer";
  if (guided) {
    if (!target?.step || !centerDialog.open || centerState.page !== "session" || centerState.busy || preparedRescan) return;
  } else if ($("view-scan").hidden || preparedRescan !== target || (!closer && addSource !== "feeder")) return;
  if (closer && (target || !$("closer").open || !closerAllowed())) return;
  if (target && (target.source !== "feeder" || targetProblem(target) || target.job ||
      (!guided && (!$("second").checked || $("single").checked)))) return;
  const scanner = selectedScanner();
  if (!scanner) return;
  const batch = guided && target ? target.batch : $("batch").value.trim();
  if (boxError(batch) || (target && target.batch !== batch)) return;
  const directed = !!target || closer, second = directed || $("second").checked;
  const revision = second && state.jobs?.revision;
  if (second && (typeof revision !== "string" || !revision.trim())) return;
  const list = closer && closerCards().map(card => rescanTarget(card));
  const count = pilotMode ? (second ? 1 : Number($("pilot-cards").value)) : target ? 1 : null;
  if (pilotMode && (count === null || !pilotCounts.includes(count))) return;
  const scanSettings = directed ? {resolution: 600, single_sided: false, second_look: true} : {
    resolution: pilotMode ? 600 : Number($("resolution").value),
    single_sided: !pilotMode && $("single").checked, second_look: second
  };
  const body = {
    batch, ...scanSettings,
    device: scanner.device,
    full_area: !pilotMode && $("fullarea").checked, flip: $("flip").checked,
    check_before_add: state.scan_repairs ? true : undefined,
    ...(second && {rescan_revision:revision}), ...(list && {closer_ids:list.map(item => item.id)}),
    ...(pilotMode && {pilot_cards:count}), ...rescanFields(second, target)
  };
  if (![300, 600].includes(body.resolution)) return;
  const selectedCard = target && centerCards().get(target.id);
  if (target && !selectedCard) return;
  return {purpose, body, count, path:pilotMode ? "/api/scan/ff680w/v1" : "/api/scan/v1",
    title:pilotMode ? "FF-680W pilot" : directed ? "Standard rescan" : "Standard feeder pass",
    detail:[body.resolution + " dpi", body.single_sided ? "Fronts only" : "Duplex",
      pilotMode ? "JPEG 100 · Overscan + paper end" : body.full_area ? "Full area" : "Standard area",
      body.flip && "Flip fronts", second && "Second look"].filter(Boolean).join(" · "),
    target:selectedCard ? centerCardLabel(selectedCard) : closer && "Closer look",
    session:target?.step && state.rescan_session?.version,
    list, revision};
}
const scanStamp = (job: WorkerJob | null) => job ? [job.number, job.started_at, job.kind, job.state, job.request_id] : null;
function currentPass(build: FeedBuilder) {
  const library = state.home?.source?.key, revision = state.jobs?.revision;
  const feederRevision = state.jobs?.feeder_revision;
  if (typeof feederRevision !== "string" || !feederRevision.trim()) return;
  if (typeof revision !== "string" || !revision.trim() || !library || state.scanner !== true || disconnected() ||
      signingIn || document.hidden || submitting || calSubmitting || busy("scan") || feedRecovery || feedWatch ||
      protectedDraft() || $("refreshscanners").disabled) return;
  const pass = build();
  return pass && listedScanner(pass.body.device) && {...pass, library, revision, root:state.library, source:addSource, discovery:scannerDiscovery,
    feederRevision, last:scanStamp(lanes.scan),
    retained:state.set_aside_scans,
    saved:state.failed_scans?.map(s => [s.name,s.pages,s.incomplete,s.unassigned,s.missing,s.review_required,s.revision,s.review_load_id])};
}

function requestUUID() {
  if (typeof window.crypto?.randomUUID === "function") return crypto.randomUUID();
  // Web Crypto exposes getRandomValues even over a local HTTP connection.
  if (!window.crypto?.getRandomValues) throw new Error("Secure request IDs are unavailable. No pass was sent.");
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6]! & 15) | 64;
  bytes[8] = (bytes[8]! & 63) | 128;
  return Array.from(bytes, (n,i) => ([4,6,8,10].includes(i) ? "-" : "") + n.toString(16).padStart(2, "0")).join("");
}

// Write before sending, including the interval when navigation can lose the
// entire response. Never store a payload, scanner address or operator consent.
function readFeedMarker(): FeedReminder | null {
  try {
    const raw = localStorage.getItem(feedKey);
    if (raw === null) return null;
    const {library, root, kind, request_id} = JSON.parse(raw);
    if ([library, root, request_id].every(v => typeof v === "string" && v.trim()) &&
        ["scan","calibration"].includes(kind)) return {library, root, kind, request_id};
  } catch {}
  return {unavailable:true};
}
const sameFeedLibrary = (pass: FeedReminder | null): pass is FeedMarker => !!pass?.library && pass.library === state.home?.source?.key && pass.root === state.library;
const validEnvelope = (value: unknown) => !!value && typeof value === "object" && !Array.isArray(value) &&
  !("error" in value) && (!("ok" in value) || value.ok === true);
const validScanJob = (job: WorkerJob | null): job is WorkerJob & {lane: "scan"} => job?.lane === "scan" && Number.isSafeInteger(job.number) && job.number > 0 &&
  typeof job.kind === "string" && !!job.kind && ["running","done","failed"].includes(job.state) && Array.isArray(job.log) &&
  validEnvelope(job) && (!["scan", "calibration"].includes(job.kind) ||
    (!("upload_id" in job) && (!("automatic" in job) || job.automatic === false)));
const isFeedReceipt = (job: WorkerJob | null, pass: FeedReminder | null): job is WorkerJob & {lane: "scan"; request_id: string} => !!pass?.request_id && validScanJob(job) && job.kind === pass.kind &&
  job.request_id === pass.request_id && (!pass.number || pass.number === job.number);
function sameScanLane(jobs: JobReport, revision: string, stamp: ReturnType<typeof scanStamp>) {
  return typeof revision === "string" && !!revision.trim() && jobs?.revision === revision && validEnvelope(jobs) &&
    (jobs.scan === null || validScanJob(jobs.scan)) && JSON.stringify(scanStamp(jobs.scan)) === JSON.stringify(stamp);
}

function beginFeed({library, root, purpose}: FeedReview["pass"], request_id: string) {
  const marker: FeedMarker = {library, root, request_id, kind:purpose === "calibration" ? "calibration" : "scan"};
  const pending = readFeedMarker();
  if (pending) {
    feedRecovery = pending;
    throw new Error("Check the previous feeder pass first.");
  }
  try {
    localStorage.setItem(feedKey, JSON.stringify(marker));
    if (readFeedMarker()?.request_id === request_id) {
      feedWatch = marker;
      return;
    }
  } catch {}
  feedRecovery = readFeedMarker();
  throw new Error("Allow browser storage to save a feeder reminder, or use Photos or Folder.");
}
function clearFeedMarker(pass: FeedReminder) {
  if (!sameFeedLibrary(pass) || readFeedMarker()?.request_id !== pass.request_id) return false;
  try {
    localStorage.removeItem(feedKey);
    return readFeedMarker() === null;
  } catch { return false; }
}
function interruptFeed() {
  if (!feedWatch) return;
  feedRecovery = feedWatch;
  feedWatch = null;
  if (centerDialog.open) centerDialog.close();
  updateScanMode();
  renderActivity(true);
  $("feed-recovery").scrollIntoView({block:"center"});
}
function observeFeed(job: WorkerJob | null, receipt = false) {
  if (!feedWatch || (feedPosting && !receipt)) return;
  if (sameFeedLibrary(feedWatch) && isFeedReceipt(job, feedWatch)) {
    if (job.state === "running") return;
    if (job.state === "done" && job.step !== "stopped" && !job.problem && !job.saved_scan && clearFeedMarker(feedWatch)) {
      feedWatch = null;
      return;
    }
  }
  interruptFeed();
}
function syncFeedMarker() {
  if (feedPosting || feedWatch) return;
  const pending = readFeedMarker();
  if (pending?.request_id === feedRecovery?.request_id && pending?.unavailable === feedRecovery?.unavailable) return;
  feedRecovery = pending;
  cancelFeedReview();
  updateScanMode();
  gateCalibration();
  renderActivity(true);
}
window.addEventListener("storage", event => { if (!event.key || event.key === feedKey) syncFeedMarker(); });
window.addEventListener("pageshow", syncFeedMarker);

const feedDialog = $("feed-dialog");
const changedPass = "The library, scanner or load changed. No pass was sent. Check the current selection.";
function cancelFeedReview(message?: string) {
  if (!feedReview) return;
  clearTimeout(feedReview.timer);
  feedReview = null;
  $("feed-check").checked = false;
  $("feed-start").disabled = true;
  if (feedDialog.open) feedDialog.close();
  gateIntake();
  gateCalibration();
  if (message) {
    if (centerDialog.open) centerMessage(message);
    else toast(message);
  }
}
function reviewFeed(build: FeedBuilder) {
  if (secondClick || feedReview || feedPosting || feedRecovery) return;
  const pass = currentPass(build);
  if (!pass) return centerDialog.open ? centerMessage(changedPass) : toast(changedPass);
  const review = feedReview = {pass, build, expires:Date.now() + 120000, used:false, timer:0};
  const {body, count, title, detail, target} = pass;
  $("feed-title").textContent = title;
  $("feed-settings").replaceChildren(
    h("strong", {}, [body.pilot_cards && cardsOf(body.pilot_cards) + " this pass", state.home.source.name || state.library,
      body.batch && "Box " + body.batch, target].filter(Boolean).join(" · ")),
    h("span", {}, detail), h("small", {}, "Scanner · " + body.device),
    body.second_look ? h("small", {}, "Keep the same face up. Rotate the same copy 180° so the opposite edge goes first.") : "");
  if (body.pilot_cards) {
    const plan = body.second_look ? "One approved physical copy only. Match front to front and back to back." :
      count === 3 ? "This 3-card pass is separate from the 20-card plan." :
      "For 20 cards, use 1 + 4 + 5 + 10 new cards in separate passes. Never rescan the stack.";
    $("feed-settings").append(
      h("span", {}, "Each pass needs fresh approval. Verify safe feeding for this scanner, paper and count."),
      h("span", {}, "Leading corners may still clip. Double-feed detection uses the device default and is not confirmed."),
      h("span", {}, plan),
      h("span", {}, "Check count, order, condition and both saved faces after each pass. Stop on any mismatch."));
  }
  $("feed-load").textContent = count ? "I’ve loaded exactly " + cardsOf(count) + " for this pass." :
    "I’ve loaded only the cards for this pass.";
  const check = $("feed-check"), start = $("feed-start");
  check.checked = check.disabled = false;
  start.disabled = true;
  start.textContent = "Confirm and scan" + (count ? " " + cardsOf(count) : "");
  check.onchange = () => { start.disabled = !check.checked || review.used; };
  start.onclick = () => submitFeed(review);
  feedDialog.showModal();
  feedDialog.scrollTop = 0;
  review.timer = setTimeout(() => {
    if (feedReview === review) cancelFeedReview("The pass expired. Check the load before confirming.");
  }, 120000);
}
feedDialog.oncancel = $("feed-cancel").onclick = () => cancelFeedReview();
feedDialog.onclose = () => { if (!feedDialog.open) cancelFeedReview(); };
window.addEventListener("pagehide", () => cancelFeedReview());
document.addEventListener("visibilitychange", () => { if (document.hidden) cancelFeedReview(); });

async function submitFeed(review: FeedReview) {
  if (secondClick || review !== feedReview || review.used || !feedDialog.open ||
      !$("feed-check").checked || $("feed-start").disabled) return;
  review.used = true;
  $("feed-check").disabled = $("feed-start").disabled = true;
  $("feed-start").textContent = "Checking pass…";
  const {pass, build} = review, {body, path, purpose} = pass;
  const current = () => feedReview === review && feedDialog.open && Date.now() < review.expires &&
    JSON.stringify(currentPass(build)) === JSON.stringify(pass);
  let verified = false, posted = false;
  try {
    if (!current()) return cancelFeedReview(changedPass);
    await checkCaptureSupport(body, true, pass.privateDriver);
    if (feedReview !== review) return;
    if (!current()) return cancelFeedReview(changedPass);
    verified = true;
    const jobs: JobReport = await requestJSON("/api/jobs", {cache:"no-store", redirect:"error"});
    if (feedReview !== review) return;
    if (!current() || !sameScanLane(jobs, pass.revision, pass.last) ||
        jobs.feeder_revision !== pass.feederRevision) {
      refreshPending = true;
      return cancelFeedReview(changedPass);
    }
    const payload = {...body, request_id:requestUUID(), loose_confirmed:true, feeder_revision:pass.feederRevision};
    beginFeed(pass, payload.request_id);
    feedPosting = true;
    cancelFeedReview();
    posted = true;
    workspaceProgress();
    feedPermit = {path, body:JSON.stringify(payload)};
    let job: WorkerJob = await requestJSON(path, {method:"POST", redirect:"error", headers:{"Content-Type":"application/json"},
      body:feedPermit.body});
    if (!isFeedReceipt(job, feedWatch) || !sameFeedLibrary(feedWatch)) throw new Error("Missing scan receipt.");
    feedWatch.number = job.number;
    if (JSON.stringify(scanStamp(lanes.scan)) !== JSON.stringify(pass.last)) {
      // A poll completed first. Never replace a later pass (or its Stop button)
      // with an older receipt, or put a terminal job back into the running state.
      if (!isFeedReceipt(lanes.scan, feedWatch)) throw new Error("The scanner job changed.");
      if (lanes.scan.state !== "running" || job.state === "running") job = lanes.scan;
    }
    if (purpose === "stack") {
      if (!preparedRescan && !body.pilot_cards) store("resolution", String(body.resolution));
      if (body.batch !== undefined) store("batch", body.batch);
      store("source", "feeder");
      finishSecondLook(job, body);
    }
    trackJob(job);
    observeFeed(job, true);
    if (body.rescan_step && !feedRecovery && state.rescan_session?.step === body.rescan_step) {
      if (!centerDialog.open) openCenter("session");
      followGuidedJob(job);
    } else $("activity").scrollIntoView({block:"nearest"});
  } catch (error) {
    if (posted) {
      interruptFeed();
    } else if (feedReview === review) {
      const reason = errorStatus(error) || error instanceof TypeError ?
        "Couldn’t verify the server. Check the connection and the CardAtlas version." : errorMessage(error);
      if (!verified) {
        resetScanners(reason);
        updateScanMode();
      }
      cancelFeedReview(reason + " No pass was sent.");
    }
  } finally {
    if (posted) {
      feedPermit = null;
      feedPosting = false;
      gate();
      workspaceProgress();
    }
  }
}

// Inspection may locate this exact pass, or only an unrelated last job after
// a restart. In either case a person must account for the cards in the tray.
function feedEvidence() {
  return JSON.stringify([state.jobs?.revision, state.jobs?.feeder_revision, scanStamp(lanes.scan), state.failed_scans]);
}
function renderFeedRecovery() {
  const pass = feedRecovery;
  $("feed-recovery").hidden = !pass;
  if (!pass) return;
  const same = sameFeedLibrary(pass);
  const idle = same && !disconnected() && !busy("scan") && !submitting && !feedPosting && !signingIn;
  if (!idle || (pass.evidence && pass.evidence !== feedEvidence())) pass.evidence = null;
  $("feed-inspect").disabled = !!pass.checking || !same || disconnected() || feedPosting;
  $("feed-ack").hidden = $("feed-ack").disabled = !pass.evidence || !!pass.checking;
  const message = pass.unavailable ? "Can’t read the feeder reminder. Allow browser storage and reload before using the feeder." :
    !same || disconnected() ? "Return to the original library to check jobs and saved pages. Don’t feed this load again." :
    pass.checking ? "Checking jobs and saved pages…" :
    pass.evidence ? (isFeedReceipt(lanes.scan, pass) ? "Found this pass." : "No matching job is visible.") +
      " Don’t feed this load again. Check the tray and saved pages. Acknowledging only clears this reminder." :
    (pass.error || "The pass may have started.") + " Don’t feed this load again. Check the tray, jobs and saved pages first.";
  if ($("feed-result").textContent !== message) $("feed-result").textContent = message;
}
$("feed-inspect").onclick = async () => {
  const pass = feedRecovery;
  if (!pass || pass.checking || !sameFeedLibrary(pass) || disconnected() || feedPosting || secondClick) return;
  pass.evidence = pass.error = null;
  pass.checking = true;
  renderFeedRecovery();
  try {
    const info = await captureCapabilities();
    if (info.feeder_receipts !== true || pass !== feedRecovery || !sameFeedLibrary(pass)) throw new Error();
    await refresh();
    const calibration = pass.kind === "calibration";
    if (calibration) {
      await ensureFeature("calibration");
      if (pass !== feedRecovery || !sameFeedLibrary(pass)) throw new Error();
      await loadCalibration();
      if (calLoading || !$("cal-error").hidden) throw new Error();
    }
    const jobs: JobReport = await requestJSON("/api/jobs", {cache:"no-store", redirect:"error"});
    if (pass !== feedRecovery || !sameFeedLibrary(pass) || disconnected() || !Array.isArray(state.failed_scans) ||
        !sameScanLane(jobs, state.jobs?.revision, scanStamp(lanes.scan)) ||
        jobs.feeder_revision !== state.jobs?.feeder_revision ||
        !sameScanLane(state.jobs, jobs.revision, scanStamp(lanes.scan)))
      throw new Error();
    dismissedJobs.scan = 0;
    renderActivity(true);
    if (busy("scan") || typeof jobs.feeder_revision !== "string" || !jobs.feeder_revision.trim()) {
      pass.error = "The scanner is busy or unavailable.";
      $("activity").scrollIntoView({block:"start"});
      return;
    }
    if (calibration) {
      showTab("scan");
      $("calibration").hidden = false;
      $("calibration").open = true;
      $("calibration").scrollIntoView({block:"start"});
    } else if (state.home?.inbox) {
      openInbox("history");
      flowNote(reviewFlow, (isFeedReceipt(lanes.scan, pass) ? "Found this pass." : "No matching job is visible.") +
        " Check the tray against saved pages and imports. Don’t feed this load again.");
    } else {
      if (state.failed_scans.length) showTab("scan");
      $(state.failed_scans.length ? "failedscans" : "activity").scrollIntoView({block:"start"});
    }
    pass.evidence = feedEvidence();
  } catch {
    pass.error = "Couldn’t verify the current job and library.";
  } finally {
    pass.checking = false;
    renderFeedRecovery();
  }
};
$("feed-ack").onclick = () => {
  renderFeedRecovery();
  const pass = feedRecovery;
  if (!pass?.evidence || pass.checking || document.hidden || secondClick) return;
  if (!clearFeedMarker(pass)) {
    pass.evidence = null;
    pass.error = "Couldn’t clear this reminder. Check browser storage.";
    renderFeedRecovery();
    return;
  }
  if (preparedRescan && preparedRescan.request_id === pass.request_id) delete preparedRescan.job;
  if (guidedJob?.request_id === pass.request_id) guidedJob = null;
  feedRecovery = null;
  updateScanMode();
  gate();
  renderActivity(true);
  toast("Reminder cleared. No scan was sent. Review each new load separately.");
};

// A front always starts a card. Never infer that the second file is the back of the first.
function setPhotos(next: PhotoPair[]) {
  const files = next.flatMap(item => item.back ? [item.front, item.back] : [item.front]);
  const bad = files.find(file => !file.size || !(file.type ? /^image\/(jpeg|png)$/i.test(file.type) : /\.(jpe?g|png)$/i.test(file.name)));
  if (bad) return addError("Choose a JPG or PNG file. “" + bad.name + "” could not be added.");
  if (next.length > 40) return addError("Add up to 40 cards at a time. Choose fewer photos.");
  // Leave room for base64 and the JSON envelope under the server's 50 MB request limit.
  if (files.reduce((sum, file) => sum + file.size, 0) > 37000000)
    return addError("Choose fewer or smaller photos. The total must be 37 MB or less.");
  if (!photos.length || !next.length) photoLibrary = next.length ? state.home?.source?.key : undefined;
  clearLoose("photos");
  photos = next;
  clearPhotoCheck();
  uploadKey = null;
  backTarget = null;
  addError("");
  for (const url of previewUrls) URL.revokeObjectURL(url);
  previewUrls = [];
  const count = photos.length;
  if (!count) {
    protection.photos = false;
    if (addSource === "photos") $("protected-input").checked = false;
    if (preparedRescan?.source === "photos") clearPreparedRescan();
    renderProcessing();
  }
  $("photo-drop").hidden = count > 0;
  $("photo-review").hidden = !count;
  $("photo-count").textContent = cardsOf(count);
  const paired = photos.every(item => item.back);
  $("pair-photos").hidden = paired ? count * 2 > 40 : count % 2 !== 0 || photos.some(item => item.back);
  $("pair-photos").textContent = paired ? "Separate photos" : "Pair fronts and backs";
  $("more-photos").hidden = count >= 40;

  function side(file: File | undefined, index: number, label: string) {
    if (!file) return h("button", {type: "button", className: "add-back", ariaLabel: "Add back for card " + (index + 1),
      onclick: () => { backTarget = photos[index] ?? null; $("back-file").click(); }}, "+ Add back");
    const src = URL.createObjectURL(file);
    previewUrls.push(src);
    return h("div", {className: "photo-side"},
      h("img", {src, alt: label + " of card " + (index + 1), onerror: () => {
        if (previewUrls.includes(src)) addError("Could not preview “" + file.name + "”. Check that it’s a valid JPG or PNG.");
      }}),
      h("div", {}, h("b", {}, label), h("div", {className: "photo-name", title: file.name}, file.name),
        label === "Back" && h("button", {type: "button", className: "small ghost", ariaLabel: "Remove back for card " + (index + 1),
          onclick: () => setPhotos(photos.map((item, i) => i === index ? {front: item.front} : item))}, "Remove back")));
  }

  $("photo-list").replaceChildren(...photos.map(({front, back}, index) =>
    h("div", {className: "photo-row"}, side(front, index, "Front"), side(back, index, "Back"),
      h("div", {className: "photo-tools"},
        back && h("button", {type: "button", className: "small", ariaLabel: "Swap sides of card " + (index + 1),
          onclick: () => setPhotos(photos.map((item, i) => i === index ? {front: back, back: front} : item))}, "Swap"),
        h("button", {type: "button", className: "small ghost", ariaLabel: "Remove card " + (index + 1),
          onclick: () => setPhotos(photos.filter((_, i) => i !== index))}, "Remove")))));
  gateIntake();
}

function addFronts(files: FileList | null | undefined) {
  if (files?.length && !$("choose-photos").disabled) setPhotos(photos.concat(Array.from(files, front => ({front}))));
}

function readPhoto(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => typeof reader.result === "string" ? resolve(reader.result) : reject(new Error("Could not read the photo."));
    reader.onerror = () => reject(new Error("Could not read “" + file.name + "”. Choose the file again."));
    reader.readAsDataURL(file);
  });
}

$("prepared-cancel").onclick = clearPreparedRescan;
$("photo-second").addEventListener("change", () => { clearPhotoCheck(); gateIntake(); });
for (const toggle of ["photo-second", "second"] as const) $(toggle).addEventListener("change", () => {
  if (preparedRescan && !$(toggle).checked) clearPreparedRescan();
});
function rescanFields(second: boolean, target: RescanTarget | null = preparedRescan): RescanFields {
  if (!second || !target) return {};
  const {id, stamp, code, step} = target;
  return {rescan_target: id, rescan_stamp: stamp, rescan_code: code, ...(step && {rescan_step:step})};
}

// Keep protected files and their declaration together on the verified server.
// After sign-in, only a new user action can check the destination and submit again.
function sendImport(path: "/api/capture/check", body: object): Promise<{items: CaptureItem[]}>;
function sendImport(path: string, body: object): Promise<ImportReceipt>;
function sendImport(path: string, body: object) {
  return requestJSON(path, {method:"POST", redirect:"error",
    headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
}

// A photo upload may already have a box before the library fills in the
// controls. Keep that destination and reject changes while files are read.
function guardImport(source: AddSource, batch: string, second: boolean, protectedImages: boolean) {
  const displayedBox = $("batch").value.trim(), target = preparedRescan, library = state.home?.source?.key;
  const files = fileSelection(source);
  const root = state.library, single = $("single").checked;
  function check() {
    if (disconnected() || signingIn || busy("scan") || root !== state.library ||
        files !== fileSelection(source) ||
        (source === "folder" && single !== $("single").checked) || source !== addSource ||
        protectedImages !== protectedImport(source) || displayedBox !== $("batch").value.trim() ||
        target !== preparedRescan || library !== state.home?.source?.key ||
        second !== $(source === "photos" ? "photo-second" : "second").checked)
      throw new Error("The selection changed. Check the images and protection setting.");
    if (incompatibleImport()) throw new Error($("protection-conflict").textContent);
    if (target) {
      if (source !== target.source || batch !== target.batch || !second)
        throw new Error("Keep Second look on and use the original box and source.");
      if (source === "folder" && $("single").checked)
        throw new Error("A prepared rescan needs both sides of one card.");
      const reason = targetProblem(target);
      if (reason) throw new Error(reason);
    }
    if (!protectedImages && (!loosePaper(source) || !$("loose-input").checked)) {
      $("loose-input").focus();
      throw new Error(paperChoice);
    }
  }
  check();
  return check;
}

async function uploadPhotos(batch: string) {
  // Chosen while the page was still opening its library: they are for that one
  photoLibrary ??= state.home?.source?.key;
  if (photoLibrary !== state.home?.source?.key)
    throw new Error("The library changed. Reconnect to the original library or choose the photos again.");
  // Retrying the same selection after a lost response must not create another copy.
  const second = $("photo-second").checked;
  const target = rescanFields(second);
  const throughPlastic = protectedImport("photos");
  if (target.rescan_target && photos.length !== 1)
    throw new Error("Rescan one card at a time. Pair the front and back or remove extra cards.");
  if (target.rescan_target && !photos[0]?.back) throw new Error("Include both sides of one card for this rescan.");
  const check = guardImport("photos", batch, second, throughPlastic);
  if (!uploadKey || uploadKey.batch !== batch || uploadKey.second !== second || uploadKey.throughPlastic !== throughPlastic ||
      uploadKey.target !== target.rescan_target || uploadKey.step !== target.rescan_step) {
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, "0")).join("");
    uploadKey = {batch, id, second, throughPlastic, target: target.rescan_target, step:target.rescan_step};
  }
  const cards = await Promise.all(photos.map(async item => ({
    front: await readPhoto(item.front), back: item.back ? await readPhoto(item.back) : undefined
  })));
  const upload = {batch, cards, upload_id: uploadKey.id, library_key: photoLibrary, preserve_sides: true, second_look: second, ...target};
  const body: typeof upload & {protected?: true; check_before_add?: true} = upload;
  if (throughPlastic) body.protected = true;
  await checkCaptureSupport(body);
  check();
  if (state.scan_repairs) {
    body.check_before_add = true;
    if (photoApproval !== uploadKey.id) {
      checkingPhotos = true;
      gateIntake();
      try {
        const report = await sendImport("/api/capture/check", body);
        const flagged = report.items.filter(item => item.issues.length);
        if (flagged.length) {
          photoApproval = body.upload_id;
          showPhotoCheck(flagged);
          return null;
        }
      } catch (error) {
        if (errorStatus(error) === 401 || disconnected()) throw error;
        // A failed advisory check must leave the selection and the ordinary upload path available.
        photoApproval = body.upload_id;
        addError("Couldn’t check these photos. " + errorMessage(error) + " You can still try adding them.");
        return null;
      } finally {
        checkingPhotos = false;
        gateIntake();
      }
    }
  }
  if (body.upload_id !== uploadKey?.id) return null;
  check();
  return sendImport(throughPlastic ? "/api/upload/v1" : "/api/upload", body);
}

function finishPhotos(job: ImportReceipt | null) {
  if (uploadKey && job?.upload_id === uploadKey.id &&
      (existingUpload(job) || (job.state === "done" && job.step !== "stopped"))) setPhotos([]);
}

// An accepted request can still fail before the feeder picks up the first page.
// Keep the chosen copy and 600 dpi until this job adds it or transfers it to saved scans.
function finishPreparedScan(job: WorkerJob | null) {
  if (!preparedRescan?.job || !job) return;
  if (preparedRescan.request_id && job.request_id !== preparedRescan.request_id) return;
  if (job.number !== preparedRescan.job) {
    if (job.number > preparedRescan.job) clearPreparedRescan();
    return;
  }
  if (job.state === "running") return;
  if (job.saved_scan || (job.state === "done" && job.step !== "stopped")) {
    clearPreparedRescan();
  } else {
    delete preparedRescan.job;
    $("prepared-label").textContent = "Check the job and saved pages for " + preparedRescan.id + " before continuing.";
  }
}

function finishSecondLook(job: ImportReceipt, options: CaptureOptions) {
  if (!options.second_look) return;
  if (preparedRescan && !existingUpload(job) && job.number) {
    preparedRescan.job = job.number;
    preparedRescan.request_id = job.request_id;
    finishPreparedScan(job);
  } else if (preparedRescan) clearPreparedRescan();
  else { $("second").checked = false; updateScanMode(); }
}

async function addCards(source: AddSource) {
  if (source !== addSource || disconnected() || busy("scan") || submitting || feedPosting || feedReview ||
      preparedRescan?.job || (source === "photos" && !photos.length)) return;
  const target = preparedRescan;
  if (!validateBox()) { $("batch").focus(); return; }
  if (target !== preparedRescan) return addError(changedPass);
  if (source === "feeder") return reviewFeed(() => scannerPass("stack", target));
  const batch = $("batch").value.trim(), folder = $("folder").value.trim();
  if (source === "folder" && !folder) {
    addError("Enter a folder path or choose Photos to pick files on this device.");
    $("folder").setAttribute("aria-invalid", "true");
    $("folder").focus();
    return;
  }
  addError("");
  submitting = true;
  gateIntake();
  try {
    const guidedStep = preparedRescan?.step;
    let job: ImportReceipt | null;
    if (source === "photos") {
      job = await uploadPhotos(batch);
      if (!job) return;
      finishPhotos(job);
    } else {
      const second = $("second").checked, throughPlastic = protectedImport("folder");
      const check = guardImport("folder", batch, second, throughPlastic);
      const options = {batch, folder, single_sided: $("single").checked, second_look:second,
        check_before_add:state.scan_repairs ? true : undefined, ...(throughPlastic && {protected:true}), ...rescanFields(second)};
      await checkCaptureSupport(options);
      check();
      if (folder !== $("folder").value.trim()) throw new Error("Check the selected folder before importing.");
      job = await sendImport(throughPlastic ? "/api/import/v1" : "/api/import", options);
      clearLoose("folder");
      // A job receipt is not an import success. The folder remains selected
      // on failure, on a stopped quality check, and when importing it again.
      store("folder", folder);
      store("folderProtected", throughPlastic ? "1" : "0");
      finishSecondLook(job, options);
    }
    store("batch", batch);
    store("source", source);
    if (existingUpload(job)) {
      toast("These photos are already in your library.");
      if (!guidedStep && job.card_ids?.length) await openAdded(job.card_ids);
      else await refresh();
    } else {
      trackJob(job);
      $("activity").scrollIntoView({block: "nearest"});
    }
    if (guidedStep && state.rescan_session?.step === guidedStep) {
      openCenter("session");
      followGuidedJob(job);
    }
  } catch (error) {
    if (errorStatus(error) === 401) {
      addError("Sign in, then review and submit the same selection. Your images are still selected.");
      tick(true);
    } else if (source === "folder" && errorMessage(error).startsWith("Not a folder")) {
      addError("Folder not found on the library computer. Check the path or choose Photos for files on this device.");
      $("folder").setAttribute("aria-invalid", "true");
      $("folder").focus();
    } else {
      addError(error instanceof TypeError && source === "photos"
        ? "Couldn’t confirm the upload. Try again with the same selection to avoid adding it twice." : errorMessage(error));
    }
  } finally {
    submitting = false;
    gateIntake();
  }
}

for (const source of sources) $("source-" + source).onclick = () => chooseSource(source);
function chooseFeedMode(mode: "standard" | "pilot") {
  if (feedPosting || feedReview || (mode === "pilot" && !pilotAvailable)) return;
  pilotMode = mode === "pilot";
  feedPreference = mode;
  store("feedMode", feedPreference);
  updateScanMode();
  if (pilotMode && !$("pilot-device").value) $("pilot-device").focus();
}
$("feed-standard").onclick = () => chooseFeedMode("standard");
$("feed-pilot").onclick = () => chooseFeedMode("pilot");
$("pilot-cards").onchange = $("pilot-device").onchange = updateScanMode;
$("batch").addEventListener("input", validateBox);
$("folder").addEventListener("input", () => {
  clearLoose("folder");
  addError("");
  gateIntake();
});
$("clear-folder").onclick = () => {
  if (addSource !== "folder" || $("clear-folder").disabled) return;
  $("folder").value = "";
  clearLoose("folder");
  protection.folder = $("protected-input").checked = false;
  store("folder", "");
  store("folderProtected", "0");
  chooseSource("folder");
  $("folder").focus();
};
$("choose-photos").onclick = $("more-photos").onclick = () => $("front-files").click();
$("front-files").onchange = () => {
  const input = $("front-files");
  addFronts(input.files);
  input.value = "";
};
$("back-file").onchange = () => {
  const input = $("back-file"), back = input.files?.[0];
  if (back && backTarget && photos.includes(backTarget)) setPhotos(photos.map(item => item === backTarget ? {...item, back} : item));
  input.value = "";
};
$("pair-photos").onclick = () => {
  if (photos.every((item): item is Required<PhotoPair> => !!item.back))
    return setPhotos(photos.flatMap(item => [{front: item.front}, {front: item.back}]));
  if (photos.length % 2 || photos.some(item => item.back)) return;
  setPhotos(photos.filter((_, i) => i % 2 === 0).map((item, i) => ({front: item.front, back: photos[i * 2 + 1]?.front})));
};
$("clear-photos").onclick = () => { setPhotos([]); $("choose-photos").focus(); };
$("from-photos").ondragover = event => {
  event.preventDefault();
  $("from-photos").classList.add("dragging");
};
$("from-photos").ondragleave = event => {
  if (!(event.relatedTarget instanceof Node && $("from-photos").contains(event.relatedTarget))) $("from-photos").classList.remove("dragging");
};
$("from-photos").ondrop = event => {
  event.preventDefault();
  $("from-photos").classList.remove("dragging");
  addFronts(event.dataTransfer?.files);
};
$("upload").onclick = () => addCards("photos");
$("scan").onclick = () => addCards("feeder");
$("import").onclick = () => addCards("folder");
$("configure-models").onclick = () => openModelSettings(state.reader?.reachable === false ? "readerurl" : "graderurl");
$("readercheck").onclick = () => Promise.all([checkReader(false), checkGrader(false)]);
