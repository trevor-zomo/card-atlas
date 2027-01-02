async function checkGrader(notifyUser: boolean) {
  if (graderAsking || state.mac_reader_only) return;
  graderAsking = true;
  renderGrader();
  try {
    state.grader = await api("/api/grader?refresh=1");
    graderAsked = Date.now();
    if (notifyUser) toast(state.grader.reachable ? "AI grader ready" : "AI grader offline. Check its address in Tools.");
  } catch (error) {
    if (notifyUser) toast(errorMessage(error));
  } finally {
    graderAsking = false;
    renderGrader();
  }
}
function renderModelStatus(service: "reader" | "grader", name: string, checking: boolean) {
  const info: Partial<ServiceStatus> = state[service] || {};
  const unknown = checking || info.reachable == null, down = !unknown && !info.reachable;
  const status = unknown ? "Checking " + (service === "reader" ? "card reader" : name) + "…" : name + (down ? " offline" : " ready");
  $(service + "-line").className = "readerline" + (down ? " down" : "");
  $(service + "-dot").className = "dot" + (unknown ? "" : down ? " crimson" : " emerald");
  $(service + "-text").textContent = status;
  $(`${service}-check`).disabled = checking;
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
async function checkReader(notifyUser: boolean) {
  if (readerAsking || state.mac_reader_only) return;
  readerAsking = true;
  renderReader();
  try {
    state.reader = await api("/api/reader?refresh=1");
    readerAsked = Date.now();
    if (notifyUser) toast(state.reader.reachable ? "Card reader ready" : "Card reader offline. Check its address in Tools.");
  } catch (error) {
    if (notifyUser) toast(errorMessage(error));
  } finally {
    readerAsking = false;
    renderReader();
  }
}
function renderReader() {
  renderModelStatus("reader", "Card reader", readerAsking);
}
async function setting(name: keyof AtlasState["settings"], value: string | boolean | number) {
  try { await api("/api/settings", { [name]: value }); await refresh(); return true; } catch (error) { toast(errorMessage(error)); await refresh().catch(() => {}); return false; }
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
  for (const id of ["device", "pilot-device", "cal-device"] as const) {
    $(id).replaceChildren(h("option", {value:""}, id === "cal-device" ? "Select Refresh to find scanners" : "Choose a scanner"));
    $(id).value = "";
  }
}

// Devices can have identical display names. Keep the transport and address
// visible in the picker and show the exact SANE name again at confirmation.
const scannerAddress = (name: string) => name.replace(/^epsonds:net:/, "Wi-Fi · ").replace(/^epsonds:libusb:/, "USB · ");
function scannerLabel(item: ScannerDevice) {
  const endpoint = scannerAddress(item.device);
  return item.label && item.label !== item.device ? endpoint + " · " + item.label : endpoint;
}
const driverHelp = "To use the FF-680W pilot, install the private driver on the library computer, then refresh.";
async function loadScanners(notifyUser: boolean) {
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
    const info: {installed: boolean; scanners: ScannerDevice[]} = await requestJSON("/api/scanners/v1", {cache:"no-store", redirect:"error"});
    if (stale()) return;
    if (info?.installed !== true || !Array.isArray(info.scanners))
      throw new Error("The server couldn’t list scanners. Check the scanner software or use Photos or Folder.");
    const found = info.scanners.filter(item => validScannerName(item?.device));
    if (new Set(found.map(item => item.device)).size !== found.length)
      throw new Error("The scanner list includes a repeated address. Check the connections and refresh.");
    const epsons = found.filter(pilotDevice), preferred = info.scanners.filter(item => item?.preferred === true);
    detectedScanners = found;
    scannersLoaded = true;
    pilotAvailable = !!epsons.length && capabilities?.ff680w_pilot === true;
    // A default is not a saved preference or permission to pick a pilot address.
    // Keep a selected pilot blocked if a subsequent discovery loses support.
    if (!feedPreference && pilotAvailable && (previous
        ? found.some(item => item.device === previous && fastFoto680(item))
        : preferred.every(fastFoto680))) pilotMode = true;
    // A sole preferred device may be preselected on first discovery. If a
    // previous selection vanished, never silently substitute another device.
    const candidate = previous || (preferred.length === 1 ? preferred[0]?.device ?? "" : "");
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
    scannerError = errorStatus(error) === 401 ? "Sign in to CardAtlas, then refresh the scanner list." :
      errorStatus(error) || error instanceof TypeError ? "Couldn’t check this server. Reconnect or update CardAtlas, then refresh." : errorMessage(error);
    if (notifyUser) toast(scannerError);
  } finally {
    if (!stale()) {
      $("refreshscanners").disabled = false;
      updateScanMode();
      if (loadedFeatures.has("calibration")) showCalibrationDevices();
    }
  }
}
function selectedScanner() {
  const name = $(pilotMode ? "pilot-device" : "device").value;
  const item = listedScanner(name);
  return item && (!pilotMode || (pilotAvailable && pilotDevice(item))) ? item : null;
}
function validScannerName(name: unknown): name is string {
  return typeof name === "string" && !!name && name.trim() === name && !/[\x00-\x1f\x7f]/.test(name) &&
    (!name.startsWith("epsonds:") || /^epsonds:[^\s:]+:\S+$/.test(name));
}
function listedScanner(name: string) {
  if (state.scanner !== true || !scannersLoaded || $("refreshscanners").disabled || scannerError || !validScannerName(name))
    return null;
  const matches = detectedScanners.filter(item => item.device === name);
  return matches.length === 1 ? matches[0] ?? null : null;
}
function scannerReady() {
  return !!selectedScanner();
}
function scannerHelp(ready: boolean, checking: boolean) {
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

function fillBatchSelect(id: "fbatch" | "tbatch", counts: ReadonlyMap<string, number>) {
  const chosen = $(id).value;
  $(id).replaceChildren(h("option", { value: "" }, "All boxes"),
    ...Array.from(counts, ([batch, count]) => h("option", {value:batch}, `${batch} (${count})`)));
  $(id).value = counts.has(chosen) ? chosen : "";
}
