// Historical reports can predate edge diagnostics, source verification, or stack comparisons.
interface CalOptions {detail?: boolean; double_feed?: string; tone?: string}
interface CalProfile {id: string; dpi: number; area_mm: number[] | null; card_mode: string | null; speed: string}
interface CalPosition {status: string; current: number | null; range?: number[]}
interface CalInspection {
  id: string; device: string; scanner_id?: string; checked_at: string;
  duplex: boolean; overscan: boolean; crop_overscan?: boolean; auto_prefeed: boolean; paper_end: boolean;
  speeds: string[]; card_modes?: string[]; formats?: string[]; double_feed?: string[];
  warning?: string; overscan_size_mm?: number[]; jpeg_range?: [number, number];
  positions: Record<"front" | "back" | "origin", CalPosition>;
  // Only a check with the rebuilt driver reads these. A missing reading never becomes zero.
  replies?: object; firmware?: string | number | null; glass?: string | null; paper_protection?: string | null;
  cleaning?: string; counters?: Record<string, number>; life_limits?: Record<string, number>;
}
interface CalCheck {
  latest: CalInspection; baseline?: CalInspection | null;
  previous?: {checked_at: string; counters: Record<string, number>} | null;
}
interface CalSetup {feed?: string; flipped?: boolean; capture_options?: CalOptions}
interface CalDriver {
  backend: string; mode: string; speed?: string; verified_window_px?: [number, number, number, number];
  overscan_requested?: boolean; overscan_advertised?: boolean; verified_dpi?: number; verified_color_bits?: number;
  applied_tone?: string[];
  pages?: {transfer: string; jpeg_sampling?: string; jpeg_table_match?: number;
    first_bytes_ms?: number; received_ms?: number}[];
}
interface CalSummary {
  contact: number; clear: number; sides: number; corners: number; cut_reviews?: number[]; max_skew_deg?: number | null;
}
interface CalPair extends CalSetup, CalSummary {
  profile: string; setting?: string; unique_corners?: number; complete_cards?: number; incomplete_cards?: number[];
  artwork_projection?: {corner_positions: number; full_sets: number; partial_positions: number[]};
  band_checks?: {result: string; offset_px: number; card?: number; edge: string}[];
}
interface CalComparison {
  leaders: string[]; pairs: CalPair[]; complementary?: CalPair[]; flipped_projections?: CalPair[]; paused?: boolean;
}
interface CalChannelEdge {contacts: number; measured: number; shadow_checks: number; shadow_signs: number}
interface CalChannel {
  channel: number; leading: CalChannelEdge; trailing: CalChannelEdge;
  both_clear: number; both_measured: number; target_mm: number;
}
interface CalReading {tight_mm?: number; mm: number}
interface CalShare {white: number; black: number}
// The reference is the last standard pass of the same card and side.
interface CalTone {
  clipped: CalShare | null; before?: CalShare | null; reference?: string; difference?: number; limit?: number;
}
type CalMargins = Record<string, number | null>;
interface CalPage {
  number: number; card?: number; status: string; detail: string; corners?: number; reasons?: Record<string, string>;
  miscut?: boolean; pair_issue?: string; protection?: string; feed?: string; side?: string; end?: string;
  review_note?: string; pixels?: [number, number]; skew_deg?: number; skew_span_mm?: number;
  tight_mm?: CalMargins; margins_mm?: CalMargins; saved_mm?: CalMargins; raw?: CalReading; saved?: CalReading;
  flagged?: boolean; fit_overhang_px?: {leading: number; trailing: number};
  bands?: Record<string, {width: number; mm: number}>;
  shadows?: Record<string, {hits: number; sections: number; trough_mm: number}>;
  surround?: {edges: Record<string, string>; available_px: Record<string, number>; target_px: number; target_mm: number};
  clipped?: Partial<CalShare>;
  corner_views?: {width: number; height: number; size: number; origins: Record<string, [number, number]>};
}
interface CalEdges {pages: CalPage[]; channels?: CalChannel[]}
interface CalRun extends CalSetup, CalEdges {
  session: string; id: string; captured: string; device: string; profile: string; edge: string; dpi: number;
  issues: string[]; notice?: string; driver?: CalDriver; scan_seconds: number; card_count?: number; crop_margin_mm?: number;
  tone?: CalTone; usable: boolean; sourceFailed?: boolean; checkingEdges?: boolean; summary?: CalSummary; verified_pairs?: CalSummary;
}
interface CalibrationData {
  session: string; sessions: {id: string; started: string; card_count?: number; device: string}[];
  card_driver: boolean; profiles: CalProfile[]; runs: CalRun[]; comparison: CalComparison;
  inspections: Record<string, CalCheck>;
  unfinished?: {pages: number; incomplete: number; unassigned: number; problem?: string; folder: string}[];
}

// Each pass is an explicit user action in the existing scanner lane. Never change stack preferences.
let calibrationData: CalibrationData | null = null, calSlot = "", calShown = "";
let calLastJob: string | null = null, calRequest = 0, calPosition = 1;
let calDriverChosen = false;
const calKey = (profile: string, edge: string) => profile + "/" + edge;
const calFeed = () => $("cal-feed").value === "short" ? "short" : "long";
const calFlipped = () => $("cal-face").value === "flipped";
const calCount = () => $("cal-session").value === "new-stack" ? 10 :
  calibrationData?.sessions.find(s => s.id === calibrationData?.session)?.card_count || 1;
const calDetection: Record<string, string> = { default: "Device default", low: "Low", "very-low": "Very low", high: "High" };
const calLinear = (opts: CalOptions | undefined) => opts?.tone === "linear";
const calOptions = () => ({ detail: calCardDriver() && $("cal-quality").value === "100",
  double_feed: (calCardDriver() && $("cal-double-feed").value) || "default",
  ...(calCardDriver() && $("cal-tone").value === "linear" ? { tone: "linear" } : {}) });
const calExtra = (opts: CalOptions | undefined) => (opts?.detail ? " · JPEG 100" : "") +
  (opts?.double_feed && opts.double_feed !== "default" ? " · " + calDetection[opts.double_feed] + " sensitivity" : "") +
  (calLinear(opts) ? " · Linear tone" : "");
const calCurrent = (r: CalSetup) => (r.feed || "long") === calFeed() && !!r.flipped === calFlipped() &&
  calExtra(r.capture_options) === calExtra(calOptions());
const calClipped = (now: CalShare, before?: CalShare | null) => (["white", "black"] as const).map(key => "Pure " + key + " " +
  (before ? [before, now] : [now]).map(share => (100 * share[key]).toFixed(1) + "%").join(" → ")).join(" · ");
const calDirection = (r: CalSetup) => (r.feed === "short" ? "Vertical" : "Horizontal") + (r.flipped ? " · Flipped" : "");
const calLabels: Record<string, string> = { clear: "Clear", contact: "At page start", thin: "Narrow margin", crop: "Tight crop", unknown: "Check scan" };
const calClear = (page: CalPage) => page.status === "clear" && page.corners === 4 && !page.pair_issue && !page.protection &&
  (!page.reasons || Object.keys(page.reasons).length === 0);
const calFaceLabel = (page: CalPage) => page.pair_issue ? "Check pair" : page.protection ? "Protected" :
  page.status === "clear" && !calClear(page) ? "Check corners" : calLabels[page.status] || "Check scan";
const calDate = (iso: string) => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
const calProfile = (id: string) => calibrationData?.profiles.find(p => p.id === id);
const calSpeeds: Record<string, string> = { default: "Device default", fast: "Fast", slow: "Slow" };
const calModes: Record<string, string> = { native: "Card native", overscan: "Card overscan", "software-overscan": "Extra border",
  "overscan-end": "Overscan + paper end" };
const calSetting = (p: CalProfile) => (calModes[p.card_mode || ""] || (p.area_mm ? "Standard" : "Full area")) +
  (p.speed && p.speed !== "default" ? " · " + calSpeeds[p.speed] : "");
const calName = (id: string) => {
  const p = calProfile(id);
  if (!p) return id;
  return p.dpi + " dpi · " + calSetting(p);
};
const calRunLabel = (r: CalRun) => calName(r.profile) + calExtra(r.capture_options) + " · " + calDirection(r) + " · Edge " + r.edge;
const calCardDriver = () => $("cal-driver").value === "card";
const calCheck = () => calibrationData?.inspections?.[$("cal-device").value]?.latest;
function calSupports(mode: string | null | undefined) {
  if (!mode || mode === "native") return true;
  const check = calCheck();
  if (check?.card_modes) return check.card_modes.includes(mode);
  return mode === "overscan" && (check?.overscan ??
    (!!calibrationData && !calibrationData.runs.some(r => r.device === $("cal-device").value && r.driver?.overscan_advertised === false)));
}
const calProfiles = () => (calibrationData?.profiles || []).filter(p => !!p.card_mode === calCardDriver() &&
  (!p.card_mode || p.speed === $("cal-speed").value) &&
  (calSupports(p.card_mode) || calibrationData?.runs.some(r => r.profile === p.id)));
const calSlots = () => calProfiles().flatMap(p => ["A", "B"].map(e => calKey(p.id, e)));

const usableCalibration = (run: CalRun | undefined): run is CalRun => !!run?.usable && !run.sourceFailed && !calibrationData?.comparison?.paused;

function newCalibrationProfile(speed: string) {
  const device = listedScanner($("cal-device").value);
  if (calibrationData?.session !== "new" || calibrationData.runs.length || !calibrationData.card_driver ||
      !pilotAvailable || !device || !fastFoto680(device)) return;
  for (const mode of ["overscan-end", "overscan"]) {
    if (!calSupports(mode)) continue;
    const profile = calibrationData.profiles.find(p => p.dpi === 600 && p.card_mode === mode && p.speed === speed);
    if (profile) return profile;
  }
}

function nextCalibrationSlot() {
  if (!calibrationData) { calSlot = ""; return; }
  const preferred = calCardDriver() && newCalibrationProfile($("cal-speed").value);
  if (preferred) {
    calSlot = calKey(preferred.id, "A");
    return;
  }
  const completed = new Map(calibrationData.runs.filter(calCurrent).map(r => [calKey(r.profile, r.edge), usableCalibration(r)]));
  calSlot = calSlots().find(key => !completed.get(key) &&
    calSupports(calProfile(key.split("/")[0] || "")?.card_mode)) || "";
}

const calTable = (ariaLabel: string, heads: string[], rows: (string | number)[][]) => h("table", { ariaLabel },
  h("thead", {}, h("tr", {}, ...heads.map(text => h("th", { scope: "col" }, text)))),
  h("tbody", {}, ...rows.map(([name, ...cells]) =>
    h("tr", {}, h("th", { scope: "row" }, name), ...cells.map(cell => h("td", {}, cell))))));

// Totals over the scanner's life. A part's count starts again when someone resets it after a replacement.
function calCounters({ latest, previous }: CalCheck) {
  const change = (now: number, before: number | undefined) => before == null ? "—" : now < before ? "Reset" :
    (now > before ? "+" : "") + (now - before).toLocaleString();
  const shown = Object.entries(latest.counters || {})
    .filter(([name, now]) => now || ["Paper jams", "Double feeds"].includes(name));
  if (!shown.length) return [];
  const rows = shown.map(([name, now]) => {
    const limit = latest.life_limits?.[name];
    const total = now.toLocaleString() + (limit ? " of " + limit.toLocaleString() : "");
    return previous ? [name, total, change(now, previous.counters[name])] : [name, total];
  });
  return [calTable("Scanner counters", ["Counter", "Total", ...(previous ? ["Change"] : [])], rows),
    previous && h("p", { className: "hint" }, "Change since the check on " + calDate(previous.checked_at) + ".")];
}

function renderScannerCheck() {
  const data = calibrationData, device = $("cal-device").value;
  if (!data) return;
  const saved = Object.values(data.inspections);
  const session = data.sessions.find(s => s.id === data.session);
  const check = data.inspections[device || session?.device || ""] ||
    (!device && !session && saved.length === 1 ? saved[0] : null);
  $("cal-hardware").hidden = !data.card_driver && !check;
  $("cal-inspect").hidden = !data.card_driver;
  const box = $("cal-readings");
  box.replaceChildren();
  if (!check) return;
  const { latest, baseline } = check;
  const flags = [[latest.duplex, "Duplex"], [latest.overscan, "Overscan"], [latest.crop_overscan, "Extra border"],
    [latest.paper_end, "Paper end detection"], [latest.auto_prefeed, "Auto prefeed"]];
  const available = flags.filter(([yes]) => yes).map(([, label]) => label);
  const speeds = latest.speeds.map(speed => calSpeeds[speed]).join(", ") || "Device default only";
  box.append(h("p", {}, "Reported features · " + (available.join(", ") || "None") + " · Feed speed · " + speeds));
  if (latest.formats) {
    const range = latest.jpeg_range ? " · JPEG " + latest.jpeg_range.join("–") : "";
    const levels = latest.double_feed?.map(d => calDetection[d]).join(", ") || "None reported";
    box.append(h("p", {}, "Transfers · " + (latest.formats.join(", ") || "Unknown") + range, h("br"),
      "Double-feed sensitivity · " + levels));
  }
  if (latest.overscan && latest.overscan_size_mm) box.append(h("p", {},
    "Nominal overscan · " + latest.overscan_size_mm.join(" × ") + " mm"));
  if (latest.replies) {
    box.append(h("p", {}, "Firmware · " + (latest.firmware || "Not reported"), h("br"),
      "Glass · " + (latest.glass || "Not reported"), h("br"),
      "Paper protection · " + (latest.paper_protection || "Not reported")));
    if (latest.cleaning) box.append(h("div", { className: "notice warn" }, latest.cleaning));
  }
  if (!latest.replies && data.card_driver) box.append(h("p", { className: "hint" },
    "Rebuild the card driver and check the scanner again to see its firmware, counters and every overscan option."));
  else if (!latest.overscan && !latest.crop_overscan) box.append(h("p", {}, "The scanner did not advertise overscan."));
  if (latest.warning) box.append(h("div", { className: "notice warn" }, latest.warning));
  box.append(...calCounters(check).filter(part => !!part));
  const positions = ([["front", "Front start"], ["back", "Back start"], ["origin", "Origin"]] as const).map(([key, label]) => {
    const pos = latest.positions[key];
    return [label, pos.status === "invalid" ? "Invalid" : pos.current ?? "—", pos.range ? pos.range.join(" to ") : "—"];
  });
  box.append(calTable("Scanner position codes", ["Position", "Reading", "Range"], positions),
    h("p", { className: "hint" }, "Positions are scanner codes. A dash means unavailable. The physical trigger time is unknown."));
  if (baseline && baseline.id !== latest.id) box.append(h("p", { className: "hint" },
    "First complete check · " + calDate(baseline.checked_at) + " · Front " + baseline.positions.front.current +
    " · Back " + baseline.positions.back.current));
  else if (baseline) box.append(h("p", { className: "hint" }, "Saved both start positions and ranges as the baseline."));
  else if (!latest.scanner_id) box.append(h("p", { className: "hint" },
    "No serial number reported. Readings cannot be matched across connections."));
  box.append(h("div", { className: "cal-links" }, h("span", {}, "Last saved · " + calDate(latest.checked_at) +
    " · " + latest.device), h("button", { className: "ghost small", type: "button", onclick: () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(check, null, 2)], { type: "application/json" }));
      h("a", { href: url, download: "FF-680W-" + latest.id + ".json" }).click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } }, "Download readings")));
}

function updateCalibrationSettings(speed = $("cal-speed").value, options: CalOptions = calOptions()) {
  if (!calibrationData) return;
  if (!calDriverChosen && newCalibrationProfile("default")) $("cal-driver").value = "card";
  const offered = calCheck()?.speeds || [];
  const saved = calibrationData.runs.map(r => calProfile(r.profile)?.speed);
  const choices = Object.keys(calSpeeds).filter(s => s === "default" || offered.includes(s) || saved.includes(s));
  $("cal-speed-row").hidden = !calCardDriver() || choices.length === 1;
  $("cal-speed").replaceChildren(...choices.map(s => h("option", { value: s },
    calSpeeds[s] + (s !== "default" && !offered.includes(s) ? " · Saved only" : ""))));
  $("cal-speed").value = choices.includes(speed) ? speed : "default";
  $("cal-options").hidden = !calCardDriver();
  $("cal-quality").value = options.detail ? "100" : "default";
  const levels = calCheck()?.double_feed || ["low", "very-low"];
  $("cal-double-feed").replaceChildren(...Object.keys(calDetection)
    .filter(d => d === "default" || levels.includes(d) || d === options.double_feed)
    .map(d => h("option", { value: d }, calDetection[d] +
      (d !== "default" && !levels.includes(d) ? " · Saved only" : ""))));
  $("cal-double-feed").value = options.double_feed || "default";
  $("cal-tone").value = options.tone || "standard";
  renderScannerCheck();
  nextCalibrationSlot();
  renderCalibration();
}

function showCalibrationDevices(preferSession = false) {
  const picker = $("cal-device");
  const session = calibrationData?.sessions.find(s => s.id === calibrationData?.session);
  const previous = picker.value;
  const preferred = (preferSession && session?.device) || previous || session?.device || $("device").value;
  const devices = detectedScanners.filter(s => s.preferred === true);
  picker.replaceChildren(h("option", { value: "" }, !state.scanner ? "Scanner software unavailable" :
    !scannersLoaded ? "Select Refresh to find scanners" : devices.length ? "Choose a scanner" : "No Epson scanner detected"),
    ...devices.map(s => h("option", { value: s.device }, scannerLabel(s))));
  picker.value = devices.some(s => s.device === preferred) ? preferred :
    !preferred && devices.length === 1 ? devices[0]?.device || "" : "";
  if (calibrationData && !calLoading && picker.value !== previous) {
    // Discovery can finish after the saved test loads. Reconnecting the same
    // scanner must not switch to a different speed and restart at edge A.
    updateCalibrationSettings(!picker.value || session?.device === picker.value ? $("cal-speed").value : "default");
  }
  gateCalibration();
}

function updateCalibrationGate() {
  const job = lanes.scan, busyNow = job?.state === "running" || !!calSubmitting || feedPosting || submitting;
  const active = calibrationData?.sessions.find(s => s.id === calibrationData?.session);
  const wrongDevice = active && active.device !== $("cal-device").value;
  const unavailable = calCardDriver() && (!calibrationData?.card_driver || (scannersLoaded && !pilotAvailable));
  const mode = calSlot && calProfile(calSlot.split("/")[0] || "")?.card_mode;
  const unsupported = !calSupports(mode);
  const device = listedScanner($("cal-device").value);
  const needsEpson = (calCount() === 10 || calCardDriver()) && (!device || !pilotDevice(device));
  const noSpeed = calCardDriver() && $("cal-speed").value !== "default" &&
    !calCheck()?.speeds.includes($("cal-speed").value);
  const opts = calOptions(), check = calCheck();
  const noDetail = opts.detail && check?.formats && check.jpeg_range?.[1] !== 100;
  const noDetection = opts.double_feed !== "default" && check?.double_feed && !check.double_feed.includes(opts.double_feed);
  const checking = calSubmitting === "inspection" || (job?.state === "running" && job.kind === "inspection");
  $("cal-inspect").disabled = busyNow || calLoading || !!feedReview || !calibrationData?.card_driver || !pilotAvailable || disconnected() ||
    !device || !pilotDevice(device) || !!feedRecovery;
  $("cal-inspect").textContent = checking ? "Checking…" : "Check scanner";
  $("cal-start").disabled = busyNow || disconnected() || !state.home?.source?.key || !!feedRecovery ||
    !!protectedDraft() || calLoading || !calibrationData || !calSlot || device?.preferred !== true || !!wrongDevice ||
    unavailable || !!unsupported || noSpeed || needsEpson || !!noDetail || !!noDetection;
  $("cal-speed").disabled = busyNow || calLoading;
  $("cal-quality").disabled = busyNow || calLoading;
  $("cal-double-feed").disabled = busyNow || calLoading;
  $("cal-tone").disabled = busyNow || calLoading;
  $("cal-driver").disabled = busyNow || calLoading;
  $("cal-session").disabled = busyNow || calLoading;
  $("cal-feed").disabled = busyNow || calLoading;
  $("cal-face").disabled = busyNow || calLoading;
  $("cal-device").disabled = busyNow || calLoading || !calibrationData || !scannersLoaded ||
    !detectedScanners.some(s => s.preferred === true);
  $("cal-refresh").disabled = !!feedRecovery || busyNow || disconnected() || !state.scanner || !state.home?.source?.key || $("refreshscanners").disabled;
  $("cal-review-draft").hidden = location.search !== "?calibration=1" || !protectedDraft();
  $("cal-hint").textContent = checking ? "Reading settings only. Leave the feeder empty."
    : busyNow ? "Wait for the feeder to finish before loading another card."
    : feedRecovery ? "Check jobs and saved pages before continuing."
    : protectedDraft() ? protectedDraftNote(protectedDraft())
    : scannerError ? scannerError
    : $("refreshscanners").disabled ? "Looking for scanners…"
    : unavailable ? "Saved card driver tests are available for review. The driver is missing on this computer."
    : !$("cal-device").value && !$("cal-device").disabled ? "Choose the scanner for this pass. Check its address before confirming."
    : !$("cal-device").value ? "Switch on the Epson, connect it by Wi-Fi or USB, then refresh the scanner list."
    : wrongDevice ? "Choose the original scanner or start a new session."
    : needsEpson ? "Choose a compatible Epson scanner for this pass."
    : noSpeed ? "This speed is available for review only. Check the scanner or select Device default."
    : noDetail ? "This scanner did not report JPEG 100. Choose Native or check the scanner again."
    : noDetection ? "This sensitivity is available for review only. Choose Device default or check the scanner again."
    : unsupported ? "This saved setting is available for review only. Check the scanner or choose Card native."
    : mode === "software-overscan" ? "Ask the Epson to capture extra backing for CardAtlas to crop. Scanner cropping and skew correction stay off."
    : mode === "overscan-end" ? "Requests overscan with paper end detection. Check both the leading and trailing edges."
    : mode === "overscan" ? "The driver checks overscan and the scan area before feeding. Measure the actual gap on both faces."
    : calCardDriver() ? "Card native keeps the rows reported by the scanner. Use Check scanner with the feeder empty to find overscan options."
    : "Confirm each pass separately. Full area tests are optional and can use over " +
      (calCount() === 10 ? "2 GB" : "200 MB") + " at 600 dpi.";
  if (job && ["calibration", "inspection"].includes(job.kind) && job.state !== "running" && JSON.stringify(scanStamp(job)) !== calLastJob) {
    calLastJob = JSON.stringify(scanStamp(job));
    if ($("calibration").open && job.state === "done") {
      if (job.kind === "inspection" && calibrationData) loadCalibration($("cal-session").value, true);
      else loadCalibration();
    }
  }
}

async function loadCalibration(session = "", keepSelection = false) {
  const request = ++calRequest;
  calLoading = true;
  $("cal-error").hidden = true;
  gateCalibration();
  try {
    const selected = session === "new-stack" ? "new" : session;
    const data: CalibrationData = await api("/api/calibration" + (selected ? "?session=" + encodeURIComponent(selected) : ""));
    if (request !== calRequest) return;
    calibrationData = data;
    $("cal-session").replaceChildren(h("option", { value: "new" }, "New test card"),
      h("option", { value: "new-stack" }, "New 10-card stack"),
      ...data.sessions.map(s => h("option", { value: s.id },
        (s.card_count === 10 ? "10 cards" : "1 card") + " · " + calDate(s.started))));
    $("cal-session").value = session === "new-stack" ? session : data.session;
    const latest = data.runs.at(-1);
    calShown = latest?.id || "";
    calPosition = 1;
    if (!keepSelection) {
      calDriverChosen = false;
      $("cal-feed").value = latest ? latest.feed || "long" : "short";
      $("cal-face").value = latest?.flipped ? "flipped" : "original";
    }
    $("cal-driver-row").hidden = !data.profiles.some(p => p.card_mode);
    if (!keepSelection) $("cal-driver").value = latest && calProfile(latest.profile)?.card_mode ? "card" : "standard";
    showCalibrationDevices(!keepSelection);
    updateCalibrationSettings(keepSelection ? $("cal-speed").value : latest ? calProfile(latest.profile)?.speed : "default",
      keepSelection ? calOptions() : latest?.capture_options || {});
    $("cal-controls").hidden = false;
  } catch (error) {
    if (request !== calRequest) return;
    $("cal-error").hidden = false;
    $("cal-error").textContent = "Could not load calibration. " + errorMessage(error);
    $("cal-controls").hidden = true;
    calSlot = "";
  } finally {
    if (request === calRequest) { calLoading = false; gateCalibration(); }
  }
}

const feedBandName: Record<string, string> = { top: "Leading", right: "Right", bottom: "Trailing", left: "Left" };

function calibrationOverlap(pair: CalPair) {
  // Older servers sent artwork matches as if they were confirmed physical copies.
  const projection = pair.artwork_projection;
  const positions = projection?.corner_positions ?? pair.unique_corners;
  const sets = projection?.full_sets ?? pair.complete_cards;
  const partial = projection?.partial_positions ?? pair.incomplete_cards;
  const cards = pair.sides / 4;
  if (positions == null || sets == null || !Number.isInteger(cards) || ![1,10].includes(cards) || !Number.isInteger(positions) ||
      positions < 0 || positions > cards * 8 || !Number.isInteger(sets) || sets < 0 || sets > cards ||
      !Array.isArray(partial) || partial.length !== cards - sets || new Set(partial).size !== partial.length ||
      partial.some(n => !Number.isInteger(n) || n < 1 || n > cards) ||
      positions < sets * 8 || positions > cards * 8 - partial.length) return "";
  return "Artwork match only. If " + (cards === 1 ? "both passes used the same physical card" :
    "each match is the same physical copy") + ", A and B would cover " + positions + " of " + (cards * 8) +
    " corner positions." + (cards > 1 ? " " + sets + " of " + cards + " would have all eight." : "") +
    (partial.length ? " Check card " + partial.join(", ") + "." : "") +
    " Confirm the copies before combining scans in Rescan Center.";
}

function renderCalibration() {
  if (!calibrationData) return;
  const {runs} = calibrationData;
  // A failed file check can invalidate both a pair and the ranking of
  // every other setting. Never substitute an older attempt silently.
  const disputed = calibrationData.comparison?.paused || runs.some(r => r.sourceFailed);
  const comparison: CalComparison = disputed ? {pairs:[], complementary:[], leaders:[]} : calibrationData.comparison;
  const unfinished = calibrationData.unfinished || [];
  $("cal-unfinished").hidden = !unfinished.length;
  $("cal-unfinished-title").textContent = unfinished.length === 1
    ? "1 unfinished calibration" : unfinished.length + " unfinished calibrations";
  $("cal-unfinished-files").replaceChildren(...unfinished.map(r => h("p", {},
    r.pages + " saved sides · " + r.incomplete + " incomplete · " + r.unassigned + " unassigned",
    r.problem && h("span", {}, " · " + r.problem),
    h("br"), h("small", {style:"overflow-wrap:anywhere"}, r.folder))));
  const latest = new Map(runs.filter(calCurrent).map(r => [calKey(r.profile, r.edge), r]));
  const grid = $("cal-grid");
  const slots = calSlots();
  grid.replaceChildren(...["Scan setting", "Edge A first", "Edge B first"].map(label => h("span", {}, label)));
  for (const profile of calProfiles()) {
    grid.append(h("div", {}, h("strong", {}, profile.dpi + " dpi"), h("small", {}, calSetting(profile))));
    for (const edge of ["A", "B"]) {
      const slot = calKey(profile.id, edge), r = latest.get(slot);
      const clear = r?.pages.length === 2 * calCount() && r.pages.every(calClear);
      const empty = profile.card_mode ? "Select " + edge : "Pass " + (slots.indexOf(slot) + 1);
      const label = !r ? empty : !usableCalibration(r) ? "Review" :
        clear ? "Clear" : r.pages.some(p => p.status === "contact") ? "No gap" :
        r.pages.some(p => p.corners !== 4) ? "Review" : "Narrow";
      const button = h("button", { type: "button", ariaLabel: calName(profile.id) + ", edge " + edge + ", " + label,
        className: !r ? "" : clear && usableCalibration(r) ? "cal-clear" : "cal-warn", onclick: () => {
          calSlot = slot;
          if (r) calShown = r.id;
          renderCalibration();
          grid.querySelector<HTMLElement>('[aria-pressed="true"]')?.focus({ preventScroll: true });
        } }, label, usableCalibration(r) && r.pages.every(p => Number.isInteger(p.corners)) &&
          h("span", {}, r.pages.reduce((n, p) => n + Number(p.corners), 0) + "/" + (8 * calCount())));
      button.setAttribute("aria-pressed", String(calSlot === slot));
      grid.append(button);
    }
  }
  const completedSlots = slots.filter(key => usableCalibration(latest.get(key))).length;
  $("cal-progress").textContent = calCardDriver() ? "One pass at a time" : completedSlots + " of " + slots.length + " completed";
  const [profile = "", edge = ""] = calSlot.split("/");
  const stack = calCount() === 10, vertical = calFeed() === "short";
  const load = stack
    ? "Load exactly 10 separate, same-size cards. Use the same stack across settings. Choose varied sports, years and borders. Set the guides just against the edges."
    : "Use the same inexpensive card with a distinctive picture throughout. Set the guides just against its edges.";
  $("cal-instructions").textContent = calCardDriver() ? "Choose any setting. Edge B is optional. " + load : load;
  $("cal-card").setAttribute("x", vertical ? "30" : "8");
  $("cal-card").setAttribute("width", vertical ? "34" : "78");
  $("cal-leading").setAttribute("d", vertical ? "M34 22h26" : "M12 22h70");
  $("cal-dot").setAttribute("cx", (vertical ? 39 : 19) + "");
  $("cal-first").textContent = edge === "B" ? "B" : "A";
  $("cal-last").textContent = edge === "B" ? "A" : "B";
  $("cal-dot").setAttribute("transform", edge === "B" ? "rotate(180 47 45.5)" : "");
  const opts = calOptions();
  $("cal-choice").textContent = calSlot ? calName(profile) + calExtra(opts) + " · Edge " + edge + " first" : "All passes complete";
  $("cal-options-hint").textContent = (opts.detail ? "JPEG 100 uses less compression and may take longer over Wi-Fi. " : "") +
    (opts.double_feed !== "default" ? "Use separate, unsleeved paper cards. Always check the pairs. " : "") +
    (calLinear(opts) ? "Linear tone keeps marks on white and black areas in the original. Scan the same card with Standard tone first to compare. " : "") +
    (calExtra(opts) ? "Epson must confirm these settings before feeding." : "These settings apply only to this test pass.");
  $("cal-guide").textContent = !calSlot ? "Select a result to inspect or repeat it." :
    (edge === "B" ? "Turn 180° from A. Feed the opposite " : "Feed the same ") + calFeed() +
    " edge first, " + (calFlipped() ? "opposite face up." : "original face up.");
  $("cal-start").textContent = latest.has(calSlot) ? "Review repeat pass" : stack ? "Review 10-card pass" : "Review one-card pass";
  const verdict = $("cal-verdict");
  verdict.replaceChildren();
  if (disputed) verdict.append(h("p", {className:"notice warn"},
    "Comparison paused. A saved pass could not be verified. Check its files and reload the session."));
  const completed = disputed ? [] : [...new Map(runs.map(r => [calRunLabel(r), r])).values()].filter(r => r.summary);
  if (completed.length) {
    verdict.append(h("strong", {}, "Pass comparison"),
      h("p", {}, "Each clear side needs backing on all four edges before and after cropping. Latest pass per setting."));
    for (const r of completed) {
      const s = r.verified_pairs || r.summary;
      if (!s) continue;
      const inspect = h("button", { type: "button", className: "ghost small", onclick: () => {
        calShown = r.id;
        calPosition = 1;
        renderCalibrationReport();
        $("cal-report").scrollIntoView({ block: "start" });
      } }, calRunLabel(r));
      verdict.append(h("div", { className: "cal-pair" }, inspect, h("span", {},
        (r.verified_pairs ? "9 verified pairs · " : r.usable ? "" : "Review · ") + s.clear + "/" + s.sides + " clear · " + s.contact + " at start · " +
        s.corners + "/" + (4 * s.sides) + " corners" + (s.max_skew_deg == null ? "" : " · " + s.max_skew_deg + "° max skew"))));
      for (const card of s.cut_reviews || []) {
        verdict.append(h("button", { type: "button", className: "small", onclick: () => {
          calShown = r.id;
          calPosition = 1 + Math.floor(r.pages.findIndex(page => page.card === card) / 2);
          renderCalibrationReport();
          $("cal-report").scrollIntoView({ block: "start" });
        } }, "Review possible miscut · Card " + card));
      }
    }
  }
  for (const pair of comparison.flipped_projections || comparison.complementary || []) {
    const projection = calibrationOverlap(pair);
    if (!projection) continue;
    verdict.append(h("h3", {}, "Opposite faces up · " + calName(pair.profile) + calExtra(pair.capture_options)),
      h("p", {}, projection + " Face changes are excluded from the setting comparison."));
  }
  if (comparison.pairs.length) {
    const best = comparison.leaders;
    const pairName = (p: CalPair) => calName(p.profile) + calExtra(p.capture_options) + " · " + calDirection(p);
    const winners = comparison.pairs.filter(p => best.includes(p.setting || p.profile)).map(pairName);
    verdict.append(h("h3", {}, best.length > 1 ? "Tied for observed coverage · " + winners.join(", ") :
      best.length ? "Best observed pass coverage · " + winners[0] :
      comparison.pairs.length < 2 ? "Both edges tested" : "No setting cleared every side"),
      h("p", {}, best.length ? "Normal scan settings are unchanged." :
        comparison.pairs.length < 2 ? "Complete A and B at a second setting to compare." :
        "Review the incoming pages and saved crops for each pass."));
    for (const pair of comparison.pairs) {
      verdict.append(h("div", { className: "cal-pair" },
        h("span", {}, pairName(pair)), h("span", {}, pair.clear + "/" + pair.sides + " clear sides · " +
          pair.corners + "/" + (pair.sides * 4) + " corner readings")));
      const projection = calibrationOverlap(pair);
      if (projection) verdict.append(h("p", {}, projection));
      for (const check of pair.band_checks || []) {
        const message = check.result === "page" ?
          "repeated on the same page edge after the turn. The edge shifted " + Math.abs(check.offset_px).toFixed(1) + " px." :
          check.result === "card" ? "moved with the card after the turn." : "could not be distinguished after the turn.";
        verdict.append(h("p", {}, (check.card ? "Card " + check.card + " · " : "") +
          feedBandName[check.edge] + " band in A " + message));
      }
    }
  }
  renderCalibrationReport();
  gateCalibration();
}

function renderChannelMargins(box: HTMLElement, channels?: CalChannel[]) {
  if (!channels?.[0] || !channels.some(c => c.leading.measured || c.trailing.measured)) return;
  const table = h("table", { className: "cal-margins", ariaLabel: "Raw margins by duplex channel" });
  const body = h("tbody");
  const count = (n: number, total: number) => total ? n + "/" + total : "—";
  for (const c of channels) {
    body.append(h("tr", {}, h("th", { scope: "row" }, c.channel === 1 ? "First" : "Second"),
      h("td", {}, count(c.leading.contacts, c.leading.measured)), h("td", {}, count(c.trailing.contacts, c.trailing.measured)),
      h("td", {}, count(c.both_clear, c.both_measured))));
  }
  table.append(h("thead", {}, h("tr", {}, ...["Image", "No start gap", "No end gap", "Both clear"]
    .map(s => h("th", { scope: "col" }, s)))), body);
  box.append(h("h4", {}, "Duplex channels"), table,
    h("p", { className: "hint" }, "First and second follow scanner order, even when the stack is flipped. " +
      "Both clear requires at least " + channels[0].target_mm + " mm of backing at each end. Counts use measured pages only."));
  const signs = [];
  for (const c of channels) for (const edge of ["leading", "trailing"] as const) {
    const e = c[edge];
    if (e.shadow_signs) signs.push((c.channel === 1 ? "First" : "Second") + " image, " + edge + " edge · " +
      count(e.shadow_signs, e.shadow_checks));
  }
  if (signs.length) box.append(h("p", {}, h("strong", {}, "Possible shadows on edges with no gap"),
    ...signs.flatMap(t => [h("br"), t])));
}

const calibrationLabels = { tl: "Leading left", tr: "Leading right", bl: "Trailing left", br: "Trailing right" };

function calibrationEvidence(page: CalPage): page is CalPage & {corners: number; reasons: Record<string, string>} {
  return !page.pair_issue && !page.protection && page.corners != null && Number.isInteger(page.corners) && !!page.reasons &&
    typeof page.reasons === "object" && !Array.isArray(page.reasons) && ["short", "long"].includes(page.feed || "") &&
    Object.keys(page.reasons).length + page.corners === 4 &&
    Object.entries(page.reasons).every(([key, reason]) => Object.hasOwn(calibrationLabels, key) &&
      typeof reason === "string" && reason.trim());
}

function calibrationStrip(page: CalPage, side: string, dpi: number) {
  const { edges, available_px: margins, target_px: target, target_mm: mm } = page.surround || {};
  const px = margins?.[side];
  if (px == null || !Number.isInteger(px) || px < 0 || mm !== 10 || ![300, 600].includes(dpi) ||
      target !== Math.ceil(mm * dpi / 25.4)) return "unknown";
  if (edges?.[side] === "short" && px < target) return "short";
  return edges?.[side] === "textured" && px >= target ? "textured" : "unknown";
}

function calibrationCorners(base: string, page: CalPage) {
  const grid = h("div", { className: "cal-corners" });
  const panel = h("details", { className: "more" }, h("summary", {}, "Inspect original corners"), grid);
  let loading = false;
  panel.ontoggle = async () => {
    if (!panel.open || loading) return;
    loading = true;
    grid.replaceChildren("Loading corners…");
    const image = new Image();
    image.src = libraryAssetUrl(base + "source_" + page.number + ".png");
    try {
      await image.decode();
      if (!panel.isConnected) return;
      if (!page.corner_views) throw Error("Corner data missing");
      const { width, height, size, origins } = page.corner_views;
      if (image.naturalWidth !== width || image.naturalHeight !== height ||
          !Number.isInteger(size) || size <= 0 || size > 512) throw Error("Source changed");
      const turned: Record<string, string> = { tl: "tr", tr: "br", bl: "tl", br: "bl" };
      const known = calibrationEvidence(page);
      grid.replaceChildren(...Object.entries(calibrationLabels).map(([key, label]) => {
        if (!Array.isArray(origins[key]) || origins[key].length !== 2) throw Error("Corner missing");
        const [x, y] = origins[key];
        if (![x, y].every(Number.isInteger) || x < 0 || y < 0 || x + size > width || y + size > height)
          throw Error("Corner outside source");
        const canvas = h("canvas", { width: size, height: size, ariaHidden: "true" });
        const context = canvas.getContext("2d");
        if (!context) throw Error("Canvas unavailable");
        context.drawImage(image, x, y, size, size, 0, 0, size, size);
        const reason = known && page.reasons[page.feed === "long" ? turned[key] || key : key];
        const status = !known ? "Check manually" : !reason ? "Measured" :
          ({ leading_edge: "Feed edge excluded", no_backing: "Backing missing", outside: "Outside image",
            unstable: "Uncertain edge", no_outline: "Outline unclear", no_fit: "Fit unclear" } as Record<string, string>)[reason] || "Unmeasured";
        const title = "Page " + page.number + " · " + label + " · " + status;
        return h("button", { type: "button", ariaLabel: title, onclick: () => openLightbox(canvas.toDataURL(), title) },
          canvas, label, h("small", {}, status));
      }));
    } catch {
      grid.replaceChildren("Could not verify the source view. Check the original TIFF.");
      loading = false;
    }
  };
  return panel;
}

function renderCalibrationReport() {
  const box = $("cal-report"), runs = calibrationData?.runs || [];
  const r = runs.find(run => run.id === calShown);
  box.replaceChildren();
  if (!r) return;
  const base = "/api/calibration/" + r.session + "/" + r.id + "/";
  const asset = (name: string) => libraryAssetUrl(base + name);
  const list = h("select", { ariaLabel: "Inspect a saved pass", onchange: event => {
    calShown = event.target.value;
    calPosition = 1;
    renderCalibrationReport();
  } }, ...[...runs].reverse().map(run => h("option", { value: run.id }, calRunLabel(run) + " · " + calDate(run.captured))));
  list.value = r.id;
  box.append(h("div", { className: "cal-head" }, h("h3", {}, "Saved pass"),
    h("a", { href: asset("report.json") }, "Download report")), list);
  if (!r.sourceFailed && r.driver?.overscan_requested) {
    const area = r.driver.verified_window_px;
    const confirmation = area ? "Epson confirmed " + calModes[r.driver.mode] + " and a " +
      area[2] + " × " + area[3] + " px window." : "Overscan was requested. This pass has no saved confirmation.";
    const measured = r.pages.filter((p): p is CalPage & {tight_mm: {leading: number}} =>
      Number.isFinite(p.tight_mm?.leading));
    const tightest = measured.length && measured.reduce((a, b) => a.tight_mm.leading <= b.tight_mm.leading ? a : b);
    const gap = tightest && measured.length === r.pages.length
      ? "Smallest leading gap · " + tightest.tight_mm.leading.toFixed(2) + " mm on page " + tightest.number
      : "Leading gap unavailable for one or more pages";
    box.append(h("p", {}, h("strong", {}, gap), h("br"), confirmation));
  }
  if (r.notice) box.append(h("div", { className: "notice" }, r.notice));
  for (const issue of r.issues) box.append(h("div", { className: "notice warn" }, issue));
  if (!r.sourceFailed && r.driver?.verified_dpi && r.capture_options) {
    const d = r.capture_options.double_feed || "default";
    box.append(h("p", {}, "Epson confirmed " + r.driver.verified_dpi + " dpi on both axes, " +
      r.driver.verified_color_bits + "-bit color" + (r.capture_options.detail ? ", JPEG 100" : "") +
      (d !== "default" ? " and " + (calDetection[d] || d).toLowerCase() + " double-feed sensitivity" : "") + "." +
      (!calLinear(r.capture_options) ? "" : r.driver.applied_tone?.length === 4 ? " It reported linear tone as active." :
        " It accepted linear tone and reported back " + (r.driver.applied_tone?.join(", ") || "nothing") + ".")));
  }
  if (r.tone?.clipped) {
    // Without a standard pass to compare, the server leaves out the last four.
    const { clipped, before, reference, difference = 0, limit = Infinity } = r.tone;
    box.append(h("p", {}, h("strong", {}, calClipped(clipped, before)), h("br"),
      "Share of the card where at least one color has no detail left in the scanner’s original." +
      (!calLinear(r.capture_options) ? "" : !reference ? " Scan the same card with Standard tone, then repeat this pass to compare the look." :
        difference > limit ? "" : " The page keeps the look of the last standard pass. Tones differ by " + difference +
          " levels on average. Repeat scans of a card differ by up to 4.")));
    if (difference > limit) box.append(h("div", { className: "notice warn" }, "The page does not look like the last standard pass. " +
      "Tones differ by " + difference + " levels on average. Keep using Standard tone and check both images."));
  }
  if (!r.sourceFailed) renderChannelMargins(box, r.channels);
  if (r.pages.some(p => p.tight_mm)) {
    const review = h("button", { type: "button", className: "ghost small", disabled: !!r.checkingEdges,
      onclick: async () => {
        if (r.checkingEdges) return;
        r.checkingEdges = true;
        review.disabled = true;
        review.textContent = "Checking saved pages…";
        try {
          const data: CalEdges = await api(base + "edges.json");
          if (!Array.isArray(data.pages) || data.pages.length !== r.pages.length ||
              data.pages.some((p, i) => p?.number !== r.pages[i]?.number)) throw Error("Check the saved pass.");
          r.pages = data.pages;
          r.channels = data.channels;
          r.sourceFailed = false;
        } catch (error) {
          r.sourceFailed = true;
          toast(errorMessage(error));
        } finally {
          r.checkingEdges = false;
          if (calibrationData?.runs.includes(r)) renderCalibration();
        }
      } }, r.checkingEdges ? "Checking saved pages…" : "Check saved edges");
    box.append(review, h("p", { className: "hint" },
      "Look for shadows and missing pixels in the saved TIFFs. The scanner stays idle and the report stays unchanged."));
  }
  if (r.sourceFailed) {
    box.append(h("div", {className:"notice warn"}, "Couldn’t verify the original pages. Treat the report as historical. Check the saved TIFFs before using any measurements."));
    return;
  }
  if (r.card_count === 10) {
    const positions = h("select", { id: "cal-position", onchange: event => {
      calPosition = Number(event.target.value);
      renderCalibrationReport();
      $("cal-position").focus({ preventScroll: true });
    } });
    for (let n = 1; n <= r.card_count; n++) {
      const pair = r.pages.slice(2 * n - 2, 2 * n);
      const label = pair[0]?.pair_issue ? "Check pair" : pair[0]?.miscut ? "Possible miscut" :
        pair.map(calFaceLabel).join(" / ");
      const match = pair[0]?.card && pair[0].card !== n ? " · Card " + pair[0].card : "";
      positions.append(h("option", { value: String(n) }, "Position " + n + match + " · " + label));
    }
    positions.value = String(calPosition);
    box.append(h("label", { htmlFor: "cal-position" }, "Card in this pass"), positions);
  }
  const faces = h("div", { className: "cal-faces" });
  const start = r.card_count === 10 ? 2 * (calPosition - 1) : 0;
  const cut = r.pages[start]?.miscut;
  if (cut) box.append(h("div", { className: "notice warn" }, r.pages[start]?.review_note ||
    "Possible miscut. Ink appears beyond the paper border on both sides. Check the physical card for adjacent artwork."));
  const pair = r.pages.slice(start, start + 2);
  if (pair.length === 2 && pair[0] && pair[1] && pair.every(p => p.surround)) {
    const wide = pair.filter(p => ["leading", "trailing", "left", "right"]
      .every(side => calibrationStrip(p, side, r.dpi) === "textured")).length;
    const count = pair.every(calibrationEvidence) ?
      pair[0].corners + pair[1].corners + " of 8 corners measured" : "Corner count incomplete";
    box.append(h("p", {}, h("strong", {}, count), h("br"),
      wide + " of 2 faces show backing texture for 10 mm on every edge.",
      pair.every(p => calibrationStrip(p, "leading", r.dpi) === "short") &&
        " Both leading gaps are short. Extra rows at the end can’t restore the start."));
  }
  for (const p of pair) {
    const face = h("div", { className: "cal-face" }, h("div", { className: "cal-head" },
      h("strong", {}, "Page " + p.number + (p.side ? " · " + p.side : "")),
      h("span", { className: "pill " + (calClear(p) ? "good" : "warn") }, calFaceLabel(p))));
    if (cut && p.flagged !== undefined) {
      const src = asset("crop_" + p.number + ".jpg");
      const alt = "Full saved crop · Page " + p.number;
      face.append(h("button", { type: "button", className: "cal-card-view", onclick: () => openLightbox(src, alt) },
        h("img", { src, alt })));
    }
    if (p.raw) {
      for (const [image, measurement, label] of [["raw", p.raw, "Incoming page"], ["saved", p.saved, "Saved crop"]] as const) {
        if (image === "saved" && p.flagged === undefined) continue;
        const src = asset(image + "_" + p.number + ".png");
        const value = measurement ? (measurement.tight_mm ?? measurement.mm).toFixed(2) + " mm" : "Unclear";
        const caption = "Page " + p.number + " · " + label + " · " + p.end + " end";
        face.append(h("div", { className: "cal-measure" }, label, h("strong", {}, value)),
          h("button", { type: "button", className: "cal-strip", onclick: () => openLightbox(src, caption) },
            h("img", { src, alt: caption })));
      }
    }
    face.append(h("p", {}, p.detail));
    for (const [edge, s] of Object.entries(p.shadows || {})) {
      if (!s) continue;
      face.append(h("p", { className: "hint" }, "Possible shadow at the " + edge + " edge in " + s.hits + "/" + s.sections +
        " samples. The darkest point lies a median " + s.trough_mm.toFixed(2) + " mm inside the page. The backing remains unverified."));
    }
    const overhang = p.fit_overhang_px;
    if (overhang?.leading || overhang?.trailing) {
      const ends = [overhang.leading && overhang.leading + " px before the start",
        overhang.trailing && overhang.trailing + " px past the end"].filter(Boolean);
      face.append(h("p", { className: "hint" }, "The fitted rectangle extends " + ends.join(" and ") +
        ". Straightening can add black triangles there. View as scanned to check the original pixels."));
    }
    if (p.tight_mm) {
      const mm = (v: number | null | undefined) => v != null && Number.isFinite(v) ? v.toFixed(2) : "—";
      const table = h("table", { className: "cal-margins", ariaLabel: "Backing in millimetres on page " + p.number });
      const body = h("tbody");
      for (const side of ["leading", "trailing", "left", "right"]) {
        const row = h("tr", {}, h("th", { scope: "row" }, side.charAt(0).toUpperCase() + side.slice(1)),
          h("td", {}, mm(p.tight_mm[side])), h("td", {}, mm(p.saved_mm?.[side])));
        if (p.surround) {
          const status = calibrationStrip(p, side, r.dpi), px = p.surround.available_px?.[side];
          row.append(h("td", {}, status === "short" ? px + " px · Short" :
            status === "textured" ? px + " px · Texture" : "Check"));
        }
        body.append(row);
      }
      const labels = ["Edge (mm)", "Raw", "Saved"];
      if (p.surround) labels.push("10 mm target");
      table.append(h("thead", {}, h("tr", {}, ...labels.map(s => h("th", { scope: "col" }, s)))), body);
      face.append(table);
      if (p.surround) face.append(h("p", { className: "hint" },
        "The 10 mm target needs " + Math.ceil(10 * r.dpi / 25.4) + " px per edge. We use the smaller gap at the paper edge or fitted corners. Texture means the strip resembles scanner backing. This check doesn’t change the 0.5 mm grading threshold."));
    } else if (p.margins_mm) {
      const mm = (value?: number | null) => value == null ? "—" : value.toFixed(2);
      const m = p.margins_mm;
      face.append(h("p", { className: "hint" }, "Incoming backing (mm)", h("br"),
        "Leading " + mm(m.leading) + " · Trailing " + mm(m.trailing), h("br"),
        "Left " + mm(m.left) + " · Right " + mm(m.right)));
    }
    if (p.bands) {
      const entries = Object.entries(p.bands);
      const bands = entries.filter(([, band]) => band.width);
      const result = bands.map(([edge, band]) => feedBandName[edge] + " " + band.mm.toFixed(2) + " mm");
      face.append(h("p", { className: "hint" }, "Incoming edge shading · " + entries.length + "/4 edges tested",
        h("br"), result.join(" · ") || (entries.length ? "No band on tested edges" : "Insufficient plain border")));
    }
    if (p.skew_deg != null) {
      const skew = h("p", {}, "Page skew " + p.skew_deg.toFixed(2) + "° · " + calDirection({ feed: p.feed }));
      if (p.skew_span_mm != null && r.crop_margin_mm != null) {
        const target = Math.ceil((r.crop_margin_mm + p.skew_span_mm / 2) * 100) / 100;
        skew.append(h("br"), "The fitted corners differ by " + p.skew_span_mm.toFixed(2) +
          " mm along the feed. Aim for " + target.toFixed(2) + " mm at the center of the leading edge to allow for this tilt.");
      }
      face.append(skew);
    }
    const { white, black } = p.clipped || {};
    if (white != null && black != null) face.append(h("p", { className: "hint" }, calClipped({ white, black })));
    if (p.corners != null) face.append(h("strong", {}, p.corners + " of 4 corners measured"));
    if (p.corner_views) face.append(calibrationCorners(base, p));
    const pageFile = "page_" + String(p.number).padStart(4, "0");
    const links = h("div", { className: "cal-links" },
      h("a", { href: asset(pageFile + ".tif") }, calLinear(r.capture_options) ? "TIFF · Usual look" : "Raw TIFF"));
    if (p.raw) links.append(h("button", { type: "button", className: "ghost small", onclick: () =>
      openLightbox(asset("source_" + p.number + ".png"), "Page " + p.number + " · As scanned · Original angle and pixels")
    }, "View as scanned"));
    if (p.surround) links.append(h("button", { type: "button", className: "ghost small", onclick: () =>
      openLightbox(asset("surround_" + p.number + ".png"), "Page " + p.number + " · Up to 10 mm · Original pixels")
    }, "View wider frame"));
    const transfer = r.driver?.pages?.[p.number - 1];
    if (transfer?.transfer === "JPEG") {
      links.append(h("a", { href: asset(pageFile + ".jpg") }, calLinear(r.capture_options) ? "Linear JPEG" : "Scanner JPEG"));
      if ("jpeg_table_match" in transfer) face.append(h("p", { className: "hint" },
        (transfer.jpeg_table_match ? "JPEG tables match quality " + transfer.jpeg_table_match : "Unrecognized JPEG tables") +
        (transfer.jpeg_sampling ? " · " + transfer.jpeg_sampling + " color sampling" : "")));
    }
    if (p.flagged !== undefined || p.protection) links.append(h("button", { type: "button", className: "ghost small",
      onclick: () => openLightbox(asset("crop_" + p.number + ".jpg"), "Page " + p.number + " · Saved crop") }, "View crop"));
    face.append(links);
    faces.append(face);
  }
  box.append(faces);
  if (r.pages.slice(start, start + 2).some(p => p.flagged)) box.append(h("p", { className: "hint" },
    "A page reached the feed edge. Corner checks skip the leading corners on both faces."));
  box.append(h("p", { className: "hint" }, "The strips show the tighter end of each leading edge. " +
    (r.summary ? "Gaps use the tightest continuous 0.5 mm of each edge. A zero means no visible backing there. " :
      "Legacy gaps estimate backing across 95% of the leading edge. ") + "Front and back labels are inferred."));
  const technical = h("details", { className: "more" }, h("summary", {}, "Scan details and timing"),
    h("p", {}, r.device + " · " + r.scan_seconds + " s total · " + r.crop_margin_mm + " mm crop margin"),
    h("p", {}, "Page dimensions · " + [...new Set(r.pages.map(p =>
      Array.isArray(p.pixels) && p.pixels.length === 2 && p.pixels.every(n => Number.isInteger(n) && n > 0)
        ? p.pixels.join(" × ") + " px" : "Unavailable"))].join(", ")));
  if (r.driver) {
    if (r.driver.backend === "epsonds-card-v1") {
      const area = r.driver.verified_window_px;
      technical.append(h("p", {}, "FF-680W · " + calModes[r.driver.mode] +
        " · Speed request · " + calSpeeds[r.driver.speed || "default"] +
        (area ? " · Confirmed origin · " + area[0] + " px across, " + area[1] + " px down" : "")));
    }
    if (Array.isArray(r.driver.pages)) r.driver.pages.forEach((p, index) => {
      if (Number.isFinite(p?.first_bytes_ms) && Number.isFinite(p.received_ms)) technical.append(h("p", {},
        "Page " + (index + 1) + " · " + p.first_bytes_ms + " ms to first data · " + p.received_ms + " ms to receive"));
    });
    technical.append(h("p", { className: "hint" }, "These times measure driver calls on the computer. The scanner’s physical trigger time is unknown."));
  }
  box.append(technical);
}

$("cal-refresh").onclick = () => loadScanners(true);
$("cal-device").onchange = () => updateCalibrationSettings("default", {});
$("cal-driver").onchange = () => {
  calDriverChosen = true;
  updateCalibrationSettings();
};
$("cal-quality").onchange = $("cal-double-feed").onchange = $("cal-tone").onchange =
$("cal-speed").onchange = $("cal-feed").onchange = $("cal-face").onchange = () => {
  nextCalibrationSlot();
  renderCalibration();
};
$("cal-session").onchange = () => loadCalibration($("cal-session").value);
$("cal-inspect").onclick = async () => {
  gateCalibration();
  if ($("cal-inspect").disabled || feedReview || feedPosting) return;
  calSubmitting = "inspection";
  gateCalibration();
  try {
    const device = $("cal-device").value, discovery = scannerDiscovery;
    await checkCaptureSupport({}, true, true);
    if (discovery !== scannerDiscovery || device !== $("cal-device").value || !listedScanner(device) ||
        document.hidden || disconnected() || busy("scan") || feedReview || feedPosting || feedRecovery)
      throw new Error("Scanner setup changed. No hardware check was sent.");
    trackJob(await requestJSON("/api/calibration/inspect/v1", {method:"POST", redirect:"error",
      headers:{"Content-Type":"application/json"}, body:JSON.stringify({device})}));
  } catch (error) {
    toast(errorMessage(error));
  } finally {
    calSubmitting = false;
    gateCalibration();
  }
};
function calibrationPass() {
  gateCalibration();
  if (!calibrationData || $("view-scan").hidden || $("calibration").hidden || !$("calibration").open ||
      $("cal-start").disabled || !calSlot || ![1, 10].includes(calCount())) return;
  const [profile = "", edge = ""] = calSlot.split("/");
  const options = calOptions();
  const body = {session:calibrationData.session, profile, edge, device:$("cal-device").value,
    card_count:calCount(), feed:calFeed(), flipped:calFlipped(),
    ...(calExtra(options) ? {capture_options:options} : {})};
  return {purpose:"calibration", path:"/api/calibration/v1", body, count:body.card_count, title:"Calibration pass",
    selection:$("cal-session").value, request:calRequest, privateDriver:calCardDriver(),
    detail:calName(profile) + calExtra(options) + " · Duplex · " + nice(body.feed) + " edge " + edge +
      " first · " + (body.flipped ? "Flipped" : "Original face up")};
}
$("cal-start").onclick = () => { if (!$("cal-start").disabled) reviewFeed(calibrationPass); };
