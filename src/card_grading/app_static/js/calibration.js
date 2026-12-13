// Each pass is an explicit user action in the existing scanner lane. Never change stack preferences.
let calibrationData = null, calSlot = "", calShown = "", calLoading = false, calSubmitting = false;
let calLastJob = null, calRequest = 0;
const calKey = (profile, edge) => profile + "/" + edge;
const calLabels = { clear: "Clear", contact: "At page start", thin: "Narrow margin", crop: "Tight crop", unknown: "Check scan" };
const calDate = iso => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });
const calProfile = id => calibrationData.profiles.find(p => p.id === id);
const calSetting = p => p.card_mode === "native" ? "Card native" : p.card_mode === "overscan" ? "Card overscan"
  : p.area_mm ? "Standard" : "Full area";
const calName = id => {
  const p = calProfile(id);
  return p.dpi + " dpi · " + calSetting(p);
};
const calRunLabel = r => calName(r.profile) + " · Edge " + r.edge;
const calCardDriver = () => $("cal-driver").value === "card";
const calProfiles = () => calibrationData.profiles.filter(p => !!p.card_mode === calCardDriver());
const calSlots = () => calProfiles().flatMap(p => ["A", "B"].map(e => calKey(p.id, e)));

function nextCalibrationSlot() {
  const completed = new Map(calibrationData.runs.map(r => [calKey(r.profile, r.edge), r.usable]));
  calSlot = calSlots().find(key => !completed.get(key)) || "";
}

function showCalibrationDevices() {
  const picker = $("cal-device");
  const session = calibrationData?.sessions.find(s => s.id === calibrationData.session);
  const preferred = session?.device || picker.value || $("device").value;
  const devices = detectedScanners.filter(s => s.preferred);
  picker.replaceChildren(h("option", { value: "" }, !state.scanner ? "Scanner software unavailable" :
    !scannersLoaded ? "Looking for scanners…" : devices.length ? "Choose a scanner" : "No Epson scanner detected"),
    ...devices.map(s => h("option", { value: s.device }, s.label)));
  picker.value = devices.some(s => s.device === preferred) ? preferred : devices.length === 1 ? devices[0].device : "";
  gateCalibration();
}

function gateCalibration() {
  const job = lanes.scan, busyNow = job?.state === "running" || calSubmitting;
  const active = calibrationData?.sessions.find(s => s.id === calibrationData.session);
  const wrongDevice = active && active.device !== $("cal-device").value;
  const unavailable = calCardDriver() && !calibrationData?.card_driver;
  const unsupported = calSlot && calProfile(calSlot.split("/")[0])?.card_mode === "overscan" &&
    calibrationData.runs.some(r => r.driver?.overscan_advertised === false);
  $("cal-start").disabled = busyNow || calLoading || !calSlot || !$("cal-device").value || !!wrongDevice ||
    unavailable || !!unsupported;
  $("cal-driver").disabled = busyNow || calLoading;
  $("cal-session").disabled = busyNow || calLoading;
  $("cal-device").disabled = busyNow || !detectedScanners.some(s => s.preferred);
  $("cal-refresh").disabled = busyNow || !state.scanner || $("refreshscanners").disabled;
  $("cal-hint").textContent = busyNow ? "Wait for the feeder to finish before loading another card."
    : unavailable ? "Saved card driver tests are available for review. The driver is missing on this computer."
    : !$("cal-device").value ? "Switch on the Epson, connect it by Wi-Fi or USB, then refresh the scanner list."
    : wrongDevice ? "Choose the original scanner or start a new test card."
    : unsupported ? "This scanner did not advertise overscan. Choose Card native or the standard driver."
    : calCardDriver() ? "Card native keeps the rows reported by the scanner. Card overscan asks for extra border. Compare both at the same dpi."
    : "Each pass runs once. Full area tests are optional and can use over 200 MB per pass at 600 dpi.";
  if (job?.kind === "calibration" && job.state !== "running" && job.number !== calLastJob) {
    calLastJob = job.number;
    if ($("calibration").open && job.state === "done") loadCalibration();
  }
}

async function loadCalibration(session = "") {
  const request = ++calRequest;
  calLoading = true;
  $("cal-error").hidden = true;
  gateCalibration();
  try {
    const data = await api("/api/calibration" + (session ? "?session=" + encodeURIComponent(session) : ""));
    if (request !== calRequest) return;
    calibrationData = data;
    $("cal-session").replaceChildren(h("option", { value: "new" }, "New test card"),
      ...data.sessions.map(s => h("option", { value: s.id }, calDate(s.started))));
    $("cal-session").value = data.session;
    const latest = data.runs.at(-1);
    calShown = latest?.id || "";
    $("cal-driver-row").hidden = !data.profiles.some(p => p.card_mode);
    $("cal-driver").value = latest && calProfile(latest.profile).card_mode ? "card" : "standard";
    nextCalibrationSlot();
    showCalibrationDevices();
    renderCalibration();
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

function renderCalibration() {
  const { runs, comparison } = calibrationData;
  const latest = new Map(runs.map(r => [calKey(r.profile, r.edge), r]));
  const grid = $("cal-grid");
  grid.replaceChildren(...["Scan setting", "Edge A first", "Edge B first"].map(label => h("span", {}, label)));
  for (const profile of calProfiles()) {
    grid.append(h("div", {}, h("strong", {}, profile.dpi + " dpi"), h("small", {}, calSetting(profile))));
    for (const edge of ["A", "B"]) {
      const slot = calKey(profile.id, edge), r = latest.get(slot);
      const clear = r?.pages.every(p => p.status === "clear");
      const label = !r ? "Pass " + (calSlots().indexOf(slot) + 1) : !r.usable ? "Retry" :
        clear ? "Clear" : r.pages.some(p => p.status === "contact") ? "No gap" : "Narrow";
      const button = h("button", { type: "button", ariaLabel: calName(profile.id) + ", edge " + edge + ", " + label,
        className: !r ? "" : clear && r.usable ? "cal-clear" : "cal-warn", onclick: () => {
          calSlot = slot;
          if (r) calShown = r.id;
          renderCalibration();
          grid.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
        } }, label, r?.usable && h("span", {}, r.pages.reduce((n, p) => n + p.corners, 0) + "/8"));
      button.setAttribute("aria-pressed", String(calSlot === slot));
      grid.append(button);
    }
  }
  const slots = calSlots();
  $("cal-progress").textContent = slots.filter(key => latest.get(key)?.usable).length + " of " + slots.length + " completed";
  const [profile, edge] = calSlot.split("/");
  $("cal-first").textContent = edge === "B" ? "B" : "A";
  $("cal-last").textContent = edge === "B" ? "A" : "B";
  $("cal-dot").setAttribute("transform", edge === "B" ? "rotate(180 47 45.5)" : "");
  $("cal-choice").textContent = calSlot ? calName(profile) + " · Edge " + edge + " first" : "All passes complete";
  $("cal-guide").textContent = !calSlot ? "Select a result to inspect or repeat it." :
    edge === "A" ? "Load one card sideways. Use the same long edge for every A pass."
      : "Turn the card 180° from A. Feed the opposite long edge first with the same face up.";
  $("cal-start").textContent = latest.has(calSlot) ? "Repeat this pass" : "Scan one test card";
  const verdict = $("cal-verdict");
  verdict.replaceChildren();
  if (comparison.pairs.length) {
    const best = comparison.leaders;
    verdict.append(h("strong", {}, best.length > 1 ? "Tied for coverage · " + best.map(calName).join(", ") :
      best.length ? "Best coverage so far · " + calName(best[0]) :
      comparison.pairs.length < 2 ? "Both directions tested" : "No setting passed all four edge checks"),
      h("p", {}, best.length ? "Compared both directions on this card. Normal scan settings are unchanged." :
        comparison.pairs.length < 2 ? "Complete both directions at a second setting to compare." :
        "Inspect the page strips below. Keep both directions for cards that need a second look."));
    for (const pair of comparison.pairs) verdict.append(h("div", { className: "cal-pair" },
      h("span", {}, calName(pair.profile)), h("span", {}, pair.clear + "/4 clear edges · " + pair.corners + "/16 corners")));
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
    renderCalibrationReport();
  } }, ...[...runs].reverse().map(run => h("option", { value: run.id }, calRunLabel(run) + " · " + calDate(run.captured))));
  list.value = r.id;
  box.append(h("div", { className: "cal-head" }, h("h3", {}, "Saved pass"),
    h("a", { href: base + "report.json" }, "Download report")), list);
  for (const issue of r.issues) box.append(h("div", { className: "notice warn" }, issue));
  const faces = h("div", { className: "cal-faces" });
  for (const p of r.pages) {
    const face = h("div", { className: "cal-face" }, h("div", { className: "cal-head" },
      h("strong", {}, "Page " + p.number + (p.side ? " · " + p.side : "")),
      h("span", { className: "pill " + (p.status === "clear" ? "good" : "warn") }, calLabels[p.status])));
    if (p.raw) {
      for (const [image, measurement, label] of [["raw", p.raw, "Incoming page"], ["saved", p.saved, "Saved crop"]]) {
        if (image === "saved" && p.flagged === undefined) continue;
        const src = base + image + "_" + p.number + ".png";
        const value = measurement ? measurement.mm.toFixed(2) + " mm" : "Unclear";
        const caption = "Page " + p.number + " · " + label + " · " + p.end + " end";
        face.append(h("div", { className: "cal-measure" }, label, h("strong", {}, value)),
          h("button", { type: "button", className: "cal-strip", onclick: () => openLightbox(src, caption) },
            h("img", { src, alt: caption })));
      }
    }
    face.append(h("p", {}, p.detail));
    if (p.corners != null) face.append(h("strong", {}, p.corners + " of 4 corners measured"));
    const links = h("div", { className: "cal-links" },
      h("a", { href: base + "page_000" + p.number + ".tif" }, "Raw TIFF"));
    if (r.driver?.pages[p.number - 1]?.transfer === "JPEG") links.append(
      h("a", { href: base + "page_000" + p.number + ".jpg" }, "Scanner JPEG"));
    if (p.flagged !== undefined) links.append(h("button", { type: "button", className: "ghost small",
      onclick: () => openLightbox(base + "crop_" + p.number + ".jpg", "Page " + p.number + " · Saved crop") }, "View crop"));
    face.append(links);
    faces.append(face);
  }
  box.append(faces);
  if (r.pages.some(p => p.flagged)) box.append(h("p", { className: "hint" },
    "A page triggered the feed warning. Grading skips the two estimated leading corners on both faces."));
  box.append(h("p", { className: "hint" }, "The strips show the tighter end of each leading edge. Measurements estimate the backing left across 95% of the edge. Page order is fixed. Front and back labels are inferred."));
  const technical = h("details", { className: "more" }, h("summary", {}, "Scan details and timing"),
    h("p", {}, r.device + " · " + r.scan_seconds + " s total · " + r.crop_margin_mm + " mm crop margin"),
    h("p", {}, "Page dimensions · " + r.pages.map(p => p.pixels.join(" × ")).join(" and ") + " px"));
  if (r.driver) {
    if (r.driver.backend === "epsonds-card-v1") technical.append(h("p", {},
      "FF-680W · Overscan " + (r.driver.overscan_advertised ? "advertised" : "unavailable") +
      (r.driver.overscan_requested ? " · Requested for this pass" : " · Off for this pass")));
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
$("cal-device").onchange = () => gateCalibration();
$("cal-driver").onchange = () => {
  nextCalibrationSlot();
  renderCalibration();
};
$("cal-session").onchange = () => loadCalibration($("cal-session").value);
$("cal-start").onclick = async () => {
  if ($("cal-start").disabled || !calSlot) return;
  const [profile, edge] = calSlot.split("/");
  calSubmitting = true;
  gateCalibration();
  try {
    await run("/api/calibration", { session: calibrationData.session, profile, edge, device: $("cal-device").value });
  } finally {
    calSubmitting = false;
    gateCalibration();
  }
};
if (location.search === "?calibration=1") {
  document.body.classList.add("cal-only");
  document.title = "Scanner calibration · Cards";
  $("calibration").open = true;
}
