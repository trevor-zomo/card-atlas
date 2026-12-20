// Each pass is an explicit user action in the existing scanner lane. Never change stack preferences.
let calibrationData = null, calSlot = "", calShown = "", calLoading = false, calSubmitting = false;
let calLastJob = null, calRequest = 0, calPosition = 1;
const calKey = (profile, edge) => profile + "/" + edge;
const calFeed = () => $("cal-feed").value === "short" ? "short" : "long";
const calFlipped = () => $("cal-face").value === "flipped";
const calCount = () => $("cal-session").value === "new-stack" ? 10 :
  calibrationData?.sessions.find(s => s.id === calibrationData.session)?.card_count || 1;
const calCurrent = r => (r.feed || "long") === calFeed() && !!r.flipped === calFlipped();
const calDirection = r => (r.feed === "short" ? "Vertical" : "Horizontal") + (r.flipped ? " · Flipped" : "");
const calLabels = { clear: "Clear", contact: "At page start", thin: "Narrow margin", crop: "Tight crop", unknown: "Check scan" };
const calDate = iso => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
const calProfile = id => calibrationData.profiles.find(p => p.id === id);
const calSpeeds = { default: "Device default", fast: "Fast", slow: "Slow" };
const calModes = { native: "Card native", overscan: "Card overscan", "software-overscan": "Extra border",
  "overscan-end": "Overscan + paper end" };
const calSetting = p => (calModes[p.card_mode] || (p.area_mm ? "Standard" : "Full area")) +
  (p.speed && p.speed !== "default" ? " · " + calSpeeds[p.speed] : "");
const calName = id => {
  const p = calProfile(id);
  return p.dpi + " dpi · " + calSetting(p);
};
const calRunLabel = r => calName(r.profile) + " · " + calDirection(r) + " · Edge " + r.edge;
const calCardDriver = () => $("cal-driver").value === "card";
const calCheck = () => calibrationData?.inspections?.[$("cal-device").value]?.latest;
function calSupports(mode) {
  if (!mode || mode === "native") return true;
  const check = calCheck();
  if (check?.card_modes) return check.card_modes.includes(mode);
  return mode === "overscan" && (check?.overscan ??
    !calibrationData.runs.some(r => r.device === $("cal-device").value && r.driver?.overscan_advertised === false));
}
const calProfiles = () => calibrationData.profiles.filter(p => !!p.card_mode === calCardDriver() &&
  (!p.card_mode || p.speed === $("cal-speed").value) &&
  (calSupports(p.card_mode) || calibrationData.runs.some(r => r.profile === p.id)));
const calSlots = () => calProfiles().flatMap(p => ["A", "B"].map(e => calKey(p.id, e)));

function nextCalibrationSlot() {
  const completed = new Map(calibrationData.runs.filter(calCurrent).map(r => [calKey(r.profile, r.edge), r.usable]));
  calSlot = calSlots().find(key => !completed.get(key) &&
    calSupports(calProfile(key.split("/")[0]).card_mode)) || "";
}

function renderScannerCheck() {
  const data = calibrationData, device = $("cal-device").value;
  const saved = Object.values(data.inspections);
  const session = data.sessions.find(s => s.id === data.session);
  const check = data.inspections[device || session?.device] ||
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
  if (latest.overscan && latest.overscan_size_mm) box.append(h("p", {},
    "Nominal overscan · " + latest.overscan_size_mm.join(" × ") + " mm"));
  if (latest.crop_overscan == null && data.card_driver) box.append(h("p", { className: "hint" },
    "Check the scanner again with the updated driver to look for more overscan options."));
  else if (!latest.overscan && !latest.crop_overscan) box.append(h("p", {}, "The scanner did not advertise overscan."));
  if (latest.warning) box.append(h("div", { className: "notice warn" }, latest.warning));
  const body = h("tbody");
  for (const [key, label] of [["front", "Front start"], ["back", "Back start"], ["origin", "Origin"]]) {
    const pos = latest.positions[key];
    const value = pos.status === "invalid" ? "Invalid" : pos.current ?? "—";
    body.append(h("tr", {}, h("th", { scope: "row" }, label), h("td", {}, value),
      h("td", {}, pos.range ? pos.range.join(" to ") : "—")));
  }
  box.append(h("table", { ariaLabel: "Scanner position codes" }, h("thead", {}, h("tr", {},
    ...["Position", "Reading", "Range"].map(t => h("th", { scope: "col" }, t)))), body),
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

function updateCalibrationSettings(speed = $("cal-speed").value) {
  const offered = calCheck()?.speeds || [];
  const saved = calibrationData.runs.map(r => calProfile(r.profile).speed);
  const choices = Object.keys(calSpeeds).filter(s => s === "default" || offered.includes(s) || saved.includes(s));
  $("cal-speed-row").hidden = !calCardDriver() || choices.length === 1;
  $("cal-speed").replaceChildren(...choices.map(s => h("option", { value: s },
    calSpeeds[s] + (s !== "default" && !offered.includes(s) ? " · Saved only" : ""))));
  $("cal-speed").value = choices.includes(speed) ? speed : "default";
  renderScannerCheck();
  nextCalibrationSlot();
  renderCalibration();
}

function showCalibrationDevices(preferSession = false) {
  const picker = $("cal-device");
  const session = calibrationData?.sessions.find(s => s.id === calibrationData.session);
  const previous = picker.value;
  const preferred = (preferSession && session?.device) || previous || session?.device || $("device").value;
  const devices = detectedScanners.filter(s => s.preferred);
  picker.replaceChildren(h("option", { value: "" }, !state.scanner ? "Scanner software unavailable" :
    !scannersLoaded ? "Looking for scanners…" : devices.length ? "Choose a scanner" : "No Epson scanner detected"),
    ...devices.map(s => h("option", { value: s.device }, s.label)));
  picker.value = devices.some(s => s.device === preferred) ? preferred : devices.length === 1 ? devices[0].device : "";
  if (calibrationData && !calLoading && picker.value !== previous) {
    // Discovery can finish after the saved test loads. Reconnecting the same
    // scanner must not switch to a different speed and restart at edge A.
    updateCalibrationSettings(!picker.value || session?.device === picker.value ? $("cal-speed").value : "default");
  }
  gateCalibration();
}

function gateCalibration() {
  const job = lanes.scan, busyNow = job?.state === "running" || calSubmitting;
  const active = calibrationData?.sessions.find(s => s.id === calibrationData.session);
  const wrongDevice = active && active.device !== $("cal-device").value;
  const unavailable = calCardDriver() && !calibrationData?.card_driver;
  const mode = calSlot && calProfile(calSlot.split("/")[0])?.card_mode;
  const unsupported = !calSupports(mode);
  const needsEpson = calCount() === 10 && !/^epsonds:(net|libusb):.+/.test($("cal-device").value);
  const noSpeed = calCardDriver() && $("cal-speed").value !== "default" &&
    !calCheck()?.speeds.includes($("cal-speed").value);
  const checking = calSubmitting === "inspection" || (job?.state === "running" && job.kind === "inspection");
  $("cal-inspect").disabled = busyNow || calLoading || !calibrationData?.card_driver ||
    !/^epsonds:(net|libusb):.+/.test($("cal-device").value);
  $("cal-inspect").textContent = checking ? "Checking…" : "Check scanner";
  $("cal-start").disabled = busyNow || calLoading || !calSlot || !$("cal-device").value || !!wrongDevice ||
    unavailable || !!unsupported || noSpeed || needsEpson;
  $("cal-speed").disabled = busyNow || calLoading;
  $("cal-driver").disabled = busyNow || calLoading;
  $("cal-session").disabled = busyNow || calLoading;
  $("cal-feed").disabled = busyNow || calLoading;
  $("cal-face").disabled = busyNow || calLoading;
  $("cal-device").disabled = busyNow || calLoading || !calibrationData || !detectedScanners.some(s => s.preferred);
  $("cal-refresh").disabled = busyNow || !state.scanner || $("refreshscanners").disabled;
  $("cal-hint").textContent = checking ? "Reading settings only. Leave the feeder empty."
    : busyNow ? "Wait for the feeder to finish before loading another card."
    : unavailable ? "Saved card driver tests are available for review. The driver is missing on this computer."
    : !$("cal-device").value ? "Switch on the Epson, connect it by Wi-Fi or USB, then refresh the scanner list."
    : wrongDevice ? "Choose the original scanner or start a new session."
    : needsEpson ? "Choose an Epson scanner for a ten-card pass."
    : noSpeed ? "This speed is available for review only. Check the scanner or select Device default."
    : unsupported ? "This saved setting is available for review only. Check the scanner or choose Card native."
    : mode === "software-overscan" ? "Ask the Epson to capture extra backing for CardAtlas to crop. Scanner cropping and skew correction stay off."
    : mode === "overscan-end" ? "Requests overscan with paper end detection. Check both the leading and trailing edges."
    : mode === "overscan" ? "The driver checks overscan and the scan area before feeding. Measure the actual gap on both faces."
    : calCardDriver() ? "Card native keeps the rows reported by the scanner. Use Check scanner with the feeder empty to find overscan options."
    : "One pass per press. Full area tests are optional and can use over " +
      (calCount() === 10 ? "2 GB" : "200 MB") + " at 600 dpi.";
  if (["calibration", "inspection"].includes(job?.kind) && job.state !== "running" && job.number !== calLastJob) {
    calLastJob = job.number;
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
    const data = await api("/api/calibration" + (selected ? "?session=" + encodeURIComponent(selected) : ""));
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
      $("cal-feed").value = latest?.feed || (calCount() === 10 ? "short" : "long");
      $("cal-face").value = latest?.flipped ? "flipped" : "original";
    }
    $("cal-driver-row").hidden = !data.profiles.some(p => p.card_mode);
    if (!keepSelection) $("cal-driver").value = latest && calProfile(latest.profile).card_mode ? "card" : "standard";
    showCalibrationDevices(!keepSelection);
    updateCalibrationSettings(keepSelection ? $("cal-speed").value : latest ? calProfile(latest.profile).speed : "default");
    $("cal-controls").hidden = false;
  } catch (error) {
    if (request !== calRequest) return;
    $("cal-error").hidden = false;
    $("cal-error").textContent = "Could not load calibration. " + error.message;
    $("cal-controls").hidden = true;
    calSlot = "";
  } finally {
    if (request === calRequest) { calLoading = false; gateCalibration(); }
  }
}

const feedBandName = { top: "Leading", right: "Right", bottom: "Trailing", left: "Left" };

function renderCalibration() {
  const { runs, comparison } = calibrationData;
  const latest = new Map(runs.filter(calCurrent).map(r => [calKey(r.profile, r.edge), r]));
  const grid = $("cal-grid");
  const slots = calSlots();
  grid.replaceChildren(...["Scan setting", "Edge A first", "Edge B first"].map(label => h("span", {}, label)));
  for (const profile of calProfiles()) {
    grid.append(h("div", {}, h("strong", {}, profile.dpi + " dpi"), h("small", {}, calSetting(profile))));
    for (const edge of ["A", "B"]) {
      const slot = calKey(profile.id, edge), r = latest.get(slot);
      const clear = r?.pages.every(p => p.status === "clear");
      const empty = profile.card_mode ? "Select " + edge : "Pass " + (slots.indexOf(slot) + 1);
      const label = !r ? empty : !r.usable ? "Retry" :
        clear ? "Clear" : r.pages.some(p => p.status === "contact") ? "No gap" : "Narrow";
      const button = h("button", { type: "button", ariaLabel: calName(profile.id) + ", edge " + edge + ", " + label,
        className: !r ? "" : clear && r.usable ? "cal-clear" : "cal-warn", onclick: () => {
          calSlot = slot;
          if (r) calShown = r.id;
          renderCalibration();
          grid.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
        } }, label, r?.usable && h("span", {}, r.pages.reduce((n, p) => n + p.corners, 0) + "/" + (8 * calCount())));
      button.setAttribute("aria-pressed", String(calSlot === slot));
      grid.append(button);
    }
  }
  const completedSlots = slots.filter(key => latest.get(key)?.usable).length;
  $("cal-progress").textContent = calCardDriver() ? "One pass at a time" : completedSlots + " of " + slots.length + " completed";
  const [profile, edge] = calSlot.split("/");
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
  $("cal-choice").textContent = calSlot ? calName(profile) + " · Edge " + edge + " first" : "All passes complete";
  $("cal-guide").textContent = !calSlot ? "Select a result to inspect or repeat it." :
    (edge === "B" ? "Turn 180° from A. Feed the opposite " : "Feed the same ") + calFeed() +
    " edge first, " + (calFlipped() ? "opposite face up." : "original face up.");
  $("cal-start").textContent = latest.has(calSlot) ? "Repeat this pass" : stack ? "Scan 10 cards" : "Scan one test card";
  const verdict = $("cal-verdict");
  verdict.replaceChildren();
  const completed = [...new Map(runs.map(r => [calRunLabel(r), r])).values()].filter(r => r.summary);
  if (completed.length) {
    verdict.append(h("strong", {}, "Pass comparison"),
      h("p", {}, "Each clear side needs backing on all four edges before and after cropping. Latest pass per setting."));
    for (const r of completed) {
      const s = r.verified_pairs || r.summary;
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
  for (const pair of comparison.complementary || []) {
    verdict.append(h("h3", {}, "Opposite faces up · " + calName(pair.profile)),
      h("p", {}, "A + B show " + pair.unique_corners + " of " + (pair.sides * 2) + " distinct corners. " +
        pair.complete_cards + " of " + calCount() + " cards complete. The face changed, so these passes count for coverage only."));
  }
  if (comparison.pairs.length) {
    const best = comparison.leaders;
    const pairName = p => calName(p.profile) + " · " + calDirection(p);
    const winners = comparison.pairs.filter(p => best.includes(p.setting || p.profile)).map(pairName);
    verdict.append(h("h3", {}, best.length > 1 ? "Tied for coverage · " + winners.join(", ") :
      best.length ? "Best coverage so far · " + winners[0] :
      comparison.pairs.length < 2 ? "Both edges tested" : "No setting cleared every side"),
      h("p", {}, best.length ? "Normal scan settings are unchanged." :
        comparison.pairs.length < 2 ? "Complete A and B at a second setting to compare." :
        "Review the incoming pages and saved crops for each pass."));
    for (const pair of comparison.pairs) {
      verdict.append(h("div", { className: "cal-pair" },
        h("span", {}, pairName(pair)), h("span", {}, pair.clear + "/" + pair.sides + " clear sides · " +
          pair.corners + "/" + (pair.sides * 4) + " corner readings")));
      if (pair.unique_corners != null) verdict.append(h("p", {}, "A + B show " + pair.unique_corners + " of " +
        (pair.sides * 2) + " distinct corners. " + pair.complete_cards + " of " + calCount() + " cards complete." +
        (pair.incomplete_cards.length ? " Check card " + pair.incomplete_cards.join(", ") + "." : "")));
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

function renderCalibrationReport() {
  const box = $("cal-report"), runs = calibrationData.runs;
  const r = runs.find(run => run.id === calShown);
  box.replaceChildren();
  if (!r) return;
  const base = "/api/calibration/" + r.session + "/" + r.id + "/";
  const list = h("select", { ariaLabel: "Inspect a saved pass", onchange: event => {
    calShown = event.target.value;
    calPosition = 1;
    renderCalibrationReport();
  } }, ...[...runs].reverse().map(run => h("option", { value: run.id }, calRunLabel(run) + " · " + calDate(run.captured))));
  list.value = r.id;
  box.append(h("div", { className: "cal-head" }, h("h3", {}, "Saved pass"),
    h("a", { href: base + "report.json" }, "Download report")), list);
  if (r.driver?.overscan_requested) {
    const area = r.driver.verified_window_px;
    const confirmation = area ? "Epson confirmed " + calModes[r.driver.mode] + " and a " +
      area[2] + " × " + area[3] + " px window." : "Overscan was requested. This pass has no saved confirmation.";
    const measured = r.pages.filter(p => Number.isFinite(p.tight_mm?.leading));
    const tightest = measured.reduce((a, b) => a.tight_mm.leading <= b.tight_mm.leading ? a : b, measured[0]);
    const gap = tightest && measured.length === r.pages.length
      ? "Smallest leading gap · " + tightest.tight_mm.leading.toFixed(2) + " mm on page " + tightest.number
      : "Leading gap unavailable for one or more pages";
    box.append(h("p", {}, h("strong", {}, gap), h("br"), confirmation));
  }
  if (r.notice) box.append(h("div", { className: "notice" }, r.notice));
  for (const issue of r.issues) box.append(h("div", { className: "notice warn" }, issue));
  if (r.card_count === 10) {
    const positions = h("select", { id: "cal-position", onchange: event => {
      calPosition = Number(event.target.value);
      renderCalibrationReport();
      $("cal-position").focus({ preventScroll: true });
    } });
    for (let n = 1; n <= r.card_count; n++) {
      const pair = r.pages.slice(2 * n - 2, 2 * n);
      const label = pair[0]?.pair_issue ? "Check pair" : pair[0]?.miscut ? "Possible miscut" :
        pair.map(p => calLabels[p.status]).join(" / ");
      const match = pair[0]?.card && pair[0].card !== n ? " · Card " + pair[0].card : "";
      positions.append(h("option", { value: String(n) }, "Position " + n + match + " · " + label));
    }
    positions.value = String(calPosition);
    box.append(h("label", { htmlFor: "cal-position" }, "Card in this pass"), positions);
  }
  const faces = h("div", { className: "cal-faces" });
  const start = r.card_count === 10 ? 2 * (calPosition - 1) : 0;
  const cut = r.pages[start]?.miscut;
  if (cut) box.append(h("div", { className: "notice warn" }, r.pages[start].review_note ||
    "Possible miscut. Ink appears beyond the paper border on both sides. Check the physical card for adjacent artwork."));
  for (const p of r.pages.slice(start, start + 2)) {
    const face = h("div", { className: "cal-face" }, h("div", { className: "cal-head" },
      h("strong", {}, "Page " + p.number + (p.side ? " · " + p.side : "")),
      h("span", { className: "pill " + (p.status === "clear" ? "good" : "warn") }, calLabels[p.status])));
    if (cut && p.flagged !== undefined) {
      const src = base + "crop_" + p.number + ".jpg";
      const alt = "Full saved crop · Page " + p.number;
      face.append(h("button", { type: "button", className: "cal-card-view", onclick: () => openLightbox(src, alt) },
        h("img", { src, alt })));
    }
    if (p.raw) {
      for (const [image, measurement, label] of [["raw", p.raw, "Incoming page"], ["saved", p.saved, "Saved crop"]]) {
        if (image === "saved" && p.flagged === undefined) continue;
        const src = base + image + "_" + p.number + ".png";
        const value = measurement ? (measurement.tight_mm ?? measurement.mm).toFixed(2) + " mm" : "Unclear";
        const caption = "Page " + p.number + " · " + label + " · " + p.end + " end";
        face.append(h("div", { className: "cal-measure" }, label, h("strong", {}, value)),
          h("button", { type: "button", className: "cal-strip", onclick: () => openLightbox(src, caption) },
            h("img", { src, alt: caption })));
      }
    }
    face.append(h("p", {}, p.detail));
    if (p.tight_mm) {
      const mm = v => v == null ? "—" : v.toFixed(2);
      const table = h("table", { className: "cal-margins", ariaLabel: "Backing in millimetres on page " + p.number });
      const body = h("tbody");
      for (const side of ["leading", "trailing", "left", "right"]) {
        body.append(h("tr", {}, h("th", { scope: "row" }, side[0].toUpperCase() + side.slice(1)),
          h("td", {}, mm(p.tight_mm[side])), h("td", {}, mm(p.saved_mm?.[side]))));
      }
      table.append(h("thead", {}, h("tr", {}, ...["Edge (mm)", "Raw", "Saved"].map(s => h("th", { scope: "col" }, s)))), body);
      face.append(table);
    } else if (p.margins_mm) {
      const mm = value => value == null ? "—" : value.toFixed(2);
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
    if (p.skew_deg != null) face.append(h("p", {}, "Page skew " + p.skew_deg.toFixed(2) + "° · " + calDirection({ feed: p.feed })));
    if (p.corners != null) face.append(h("strong", {}, p.corners + " of 4 corners measured"));
    const pageFile = base + "page_" + String(p.number).padStart(4, "0");
    const links = h("div", { className: "cal-links" },
      h("a", { href: pageFile + ".tif" }, "Raw TIFF"));
    if (r.driver?.pages[p.number - 1]?.transfer === "JPEG") links.append(
      h("a", { href: pageFile + ".jpg" }, "Scanner JPEG"));
    if (p.flagged !== undefined) links.append(h("button", { type: "button", className: "ghost small",
      onclick: () => openLightbox(base + "crop_" + p.number + ".jpg", "Page " + p.number + " · Saved crop") }, "View crop"));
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
    h("p", {}, "Page dimensions · " + [...new Set(r.pages.map(p => p.pixels.join(" × ")))].join(", ") + " px"));
  if (r.driver) {
    if (r.driver.backend === "epsonds-card-v1") {
      const area = r.driver.verified_window_px;
      technical.append(h("p", {}, "FF-680W · " + calModes[r.driver.mode] +
        " · Speed request · " + calSpeeds[r.driver.speed || "default"] +
        (area ? " · Confirmed origin · " + area[0] + " px across, " + area[1] + " px down" : "")));
    }
    for (const [index, p] of r.driver.pages.entries()) technical.append(h("p", {},
      "Page " + (index + 1) + " · " + p.first_bytes_ms + " ms to first data · " + p.received_ms + " ms to receive"));
    technical.append(h("p", { className: "hint" }, "These times measure driver calls on the computer. The scanner’s physical trigger time is unknown."));
  }
  box.append(technical);
}

$("calibration").addEventListener("toggle", () => {
  if ($("calibration").open) {
    showCalibrationDevices();
    loadCalibration();
  }
});
$("cal-refresh").onclick = () => loadScanners(true);
$("cal-device").onchange = () => updateCalibrationSettings("default");
$("cal-driver").onchange = () => updateCalibrationSettings();
$("cal-speed").onchange = $("cal-feed").onchange = $("cal-face").onchange = () => {
  nextCalibrationSlot();
  renderCalibration();
};
$("cal-session").onchange = () => loadCalibration($("cal-session").value);
$("cal-inspect").onclick = async () => {
  if ($("cal-inspect").disabled) return;
  calSubmitting = "inspection";
  gateCalibration();
  try {
    await run("/api/calibration/inspect", { device: $("cal-device").value });
  } finally {
    calSubmitting = false;
    gateCalibration();
  }
};
$("cal-start").onclick = async () => {
  if ($("cal-start").disabled || !calSlot) return;
  const [profile, edge] = calSlot.split("/");
  calSubmitting = true;
  gateCalibration();
  try {
    await run("/api/calibration", { session: calibrationData.session, profile, edge, device: $("cal-device").value,
      card_count: calCount(), feed: calFeed(), flipped: calFlipped() });
  } finally {
    calSubmitting = false;
    gateCalibration();
  }
};
if (location.search === "?calibration=1") {
  document.body.classList.add("cal-only");
  document.title = "Scanner calibration · CardAtlas";
  $("calibration").open = true;
}
