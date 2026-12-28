// The three ways into the library share a box and the server's scan lane.
const sources = ["photos", "feeder", "folder"];
let addSource, submitting = false;
let photos = [], backTarget = null, uploadKey = null, photoLibrary;
let previewUrls = [];
let preparedRescan = null;
let photoApproval = null, checkingPhotos = false;

const protectedImport = () => addSource !== "feeder" && !preparedRescan && $("protected-input").checked;
$("protected-input").addEventListener("change", () => {
  if (protectedImport()) $("photo-second").checked = $("second").checked = false;
  clearPhotoCheck();
  gateIntake();
  renderProcessing();
});

function clearPhotoCheck() {
  photoApproval = null;
  $("photo-checks").hidden = true;
  $("photo-checks").replaceChildren();
}

// A shortcut from a card only applies to that box, source and next upload.
// Returning to a regular stack must also restore its usual scan settings.
function clearPreparedRescan() {
  if (!preparedRescan) return;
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

function chooseSource(source) {
  if (preparedRescan && source !== preparedRescan.source) clearPreparedRescan();
  if (addSource !== source) $("protected-input").checked = false;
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
  gateIntake();
  renderProcessing();
}

function renderIntake() {
  const first = !state.cards.length;
  $("add-title").textContent = first ? "Add your first card" : "Add cards";
  $("welcome").hidden = !first;
  if (!addSource) {
    const last = remember("source", "");
    chooseSource(sources.includes(last) && (last !== "feeder" || state.scanner) ? last : "photos");
  }
  updateScanMode();
  renderProcessing();
}

function openModelSettings(field) {
  showTab("tools");
  $("servers").scrollIntoView({block: "start"});
  $(field).focus({preventScroll: true});
}

function renderProcessing() {
  const auto = $("auto").checked;
  const throughPlastic = protectedImport();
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
  const busyNow = submitting || busy("scan") || disconnected();
  const ready = state.scanner && ($("device").value || detectedScanners.some(item => item.preferred));
  $("scan").disabled = busyNow || !ready;
  $("closerscan").disabled = busyNow || !ready || !!preparedRescan;
  $("import").disabled = busyNow;
  $("upload").disabled = busyNow || !photos.length;
  $("upload").textContent = checkingPhotos ? "Checking photos…" : submitting && addSource === "photos" ?
    "Uploading…" : photoApproval ? "Add anyway" : "Add " + cardsOf(photos.length);
  // A draft belongs to its upload until the server finishes cropping it.
  const locked = submitting || !!preparedRescan?.job || (busy("scan") && uploadKey && lanes.scan.upload_id === uploadKey.id);
  $("batch").disabled = $("prepared-cancel").disabled = !!locked;
  $("protected-choice").hidden = addSource === "feeder" || !!preparedRescan;
  $("protected-input").disabled = !!locked;
  for (const source of sources) $("source-" + source).disabled = !!locked;
  $("second").disabled = $("photo-second").disabled = !!locked || protectedImport();
  $("single").disabled = submitting || !!preparedRescan;
  $("resolution").disabled = submitting || preparedRescan?.source === "feeder";
  for (const button of document.querySelectorAll("#from-photos button:not(#upload)")) button.disabled = !!locked;
  const hint = checkingPhotos ? "Checking focus, edges and possible duplicates…"
    : submitting ? "Sending to your library…"
    : disconnected() ? "Reconnect to add cards. Keep this page open to keep your selection."
    : busy("scan") ? "You can add more cards when the current job finishes."
    : busy("work") && lanes.work.kind === "pipeline" ? "You can add more cards while the last ones are being graded." : "";
  $("scanhint").hidden = !hint;
  $("scanhint").textContent = hint;
}

function addError(message) {
  $("add-error").textContent = message;
  $("add-error").hidden = !message;
  $("folder").setAttribute("aria-invalid", "false");
}

function boxError(name) {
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

// A front always starts a card. Never infer that the second file is the back of the first.
function setPhotos(next) {
  const files = next.flatMap(item => item.back ? [item.front, item.back] : [item.front]);
  const bad = files.find(file => !file.size || !(file.type ? /^image\/(jpeg|png)$/i.test(file.type) : /\.(jpe?g|png)$/i.test(file.name)));
  if (bad) return addError("Choose a JPG or PNG file. “" + bad.name + "” could not be added.");
  if (next.length > 40) return addError("Add up to 40 cards at a time. Choose fewer photos.");
  // Leave room for base64 and the JSON envelope under the server's 50 MB request limit.
  if (files.reduce((sum, file) => sum + file.size, 0) > 37000000)
    return addError("Choose fewer or smaller photos. The total must be 37 MB or less.");
  if (!photos.length || !next.length) photoLibrary = next.length ? state.home?.source?.key : undefined;
  photos = next;
  clearPhotoCheck();
  uploadKey = null;
  backTarget = null;
  addError("");
  for (const url of previewUrls) URL.revokeObjectURL(url);
  previewUrls = [];
  const count = photos.length;
  if (!count && preparedRescan?.source === "photos") clearPreparedRescan();
  $("photo-drop").hidden = count > 0;
  $("photo-review").hidden = !count;
  $("photo-count").textContent = cardsOf(count);
  const paired = photos.every(item => item.back);
  $("pair-photos").hidden = paired ? count * 2 > 40 : count % 2 !== 0 || photos.some(item => item.back);
  $("pair-photos").textContent = paired ? "Separate photos" : "Pair fronts and backs";
  $("more-photos").hidden = count >= 40;

  function side(file, index, label) {
    if (!file) return h("button", {type: "button", className: "add-back", ariaLabel: "Add back for card " + (index + 1),
      onclick: () => { backTarget = photos[index]; $("back-file").click(); }}, "+ Add back");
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

function addFronts(files) {
  if (files.length && !$("choose-photos").disabled) setPhotos(photos.concat(Array.from(files, front => ({front}))));
}

function readPhoto(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Could not read “" + file.name + "”. Choose the file again."));
    reader.readAsDataURL(file);
  });
}

$("prepared-cancel").onclick = clearPreparedRescan;
$("photo-second").addEventListener("change", () => { clearPhotoCheck(); gateIntake(); });
for (const toggle of ["photo-second", "second"]) $(toggle).addEventListener("change", () => {
  if (preparedRescan && !$(toggle).checked) clearPreparedRescan();
});
function rescanFields(second) {
  if (!second || !preparedRescan) return {};
  const {id, stamp, code, step} = preparedRescan;
  return {rescan_target: id, rescan_stamp: stamp, rescan_code: code, ...(step && {rescan_step:step})};
}

async function uploadPhotos(batch) {
  // Chosen while the page was still opening its library: they are for that one
  photoLibrary ??= state.home?.source?.key;
  if (photoLibrary !== state.home?.source?.key)
    throw new Error("The library changed. Reconnect to the original library or choose the photos again.");
  // Retrying the same selection after a lost response must not create another copy.
  const second = $("photo-second").checked;
  const target = rescanFields(second);
  const throughPlastic = protectedImport();
  if (target.rescan_target && photos.length !== 1)
    throw new Error("Rescan one card at a time. Pair the front and back or remove extra cards.");
  if (target.rescan_step && !photos[0]?.back) throw new Error("Include both sides of the card for this session.");
  if (!uploadKey || uploadKey.batch !== batch || uploadKey.second !== second || uploadKey.throughPlastic !== throughPlastic ||
      uploadKey.target !== target.rescan_target || uploadKey.step !== target.rescan_step) {
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, "0")).join("");
    uploadKey = {batch, id, second, throughPlastic, target: target.rescan_target, step:target.rescan_step};
  }
  const cards = await Promise.all(photos.map(async item => ({
    front: await readPhoto(item.front), back: item.back ? await readPhoto(item.back) : undefined
  })));
  const body = {batch, cards, upload_id: uploadKey.id, library_key: photoLibrary, preserve_sides: true, second_look: second, ...target};
  if (throughPlastic) body.protected = true;
  if (state.scan_repairs) {
    body.check_before_add = true;
    if (photoApproval !== uploadKey.id) {
      checkingPhotos = true;
      gateIntake();
      try {
        const report = await api("/api/capture/check", body);
        const flagged = report.items.filter(item => item.issues.length);
        if (flagged.length) {
          photoApproval = body.upload_id;
          showPhotoCheck(flagged);
          return null;
        }
      } catch (error) {
        // A failed advisory check must leave the selection and the ordinary upload path available.
        photoApproval = body.upload_id;
        addError("Couldn’t check these photos. " + error.message + " You can still try adding them.");
        return null;
      } finally {
        checkingPhotos = false;
        gateIntake();
      }
    }
  }
  if (body.upload_id !== uploadKey?.id) return null;
  return api("/api/upload", body);
}

function finishPhotos(job) {
  if (uploadKey && job?.upload_id === uploadKey.id && (job.already_added || job.state === "done")) {
    $("protected-input").checked = false;
    setPhotos([]);
    renderProcessing();
  }
}

// An accepted request can still fail before the feeder picks up the first page.
// Keep the chosen copy and 600 dpi until this job adds it or transfers it to saved scans.
function finishPreparedScan(job) {
  if (!preparedRescan?.job || !job) return;
  if (job.number !== preparedRescan.job) {
    if (job.number > preparedRescan.job) clearPreparedRescan();
    return;
  }
  if (job.state === "running") return;
  if (job.saved_scan || (job.state === "done" && job.step !== "stopped")) {
    clearPreparedRescan();
  } else {
    delete preparedRescan.job;
    $("prepared-label").textContent = "Ready to retry " + preparedRescan.id + ". Use the same card or cancel this rescan.";
  }
}

async function addCards(source) {
  if (disconnected() || busy("scan") || submitting || (source === "photos" && !photos.length)) return;
  if (!validateBox()) { $("batch").focus(); return; }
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
    const options = {batch, single_sided: $("single").checked, second_look: $("second").checked,
      check_before_add:state.scan_repairs ? true : undefined,
      ...rescanFields($("second").checked)};
    let job;
    if (source === "photos") {
      job = await uploadPhotos(batch);
      if (!job) return;
      finishPhotos(job);
    } else if (source === "folder") {
      if (protectedImport()) options.protected = true;
      job = await api("/api/import", {...options, folder});
      $("protected-input").checked = false;
      renderProcessing();
      store("folder", folder);
    } else {
      job = await api("/api/scan", {...options, resolution: Number($("resolution").value),
        device: $("device").value || undefined, full_area: $("fullarea").checked, flip: $("flip").checked});
      if (!preparedRescan) store("resolution", $("resolution").value);
      store("device", $("device").value);
    }
    store("batch", batch);
    store("source", source);
    if (source !== "photos" && options.second_look) {
      if (preparedRescan && !job.already_added && job.number) {
        preparedRescan.job = job.number;
        finishPreparedScan(job);
      } else if (preparedRescan) clearPreparedRescan();
      else { $("second").checked = false; updateScanMode(); }
    }
    if (job.already_added) {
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
    if (source === "folder" && error.message.startsWith("Not a folder")) {
      addError("Folder not found on the library computer. Check the path or choose Photos for files on this device.");
      $("folder").setAttribute("aria-invalid", "true");
      $("folder").focus();
    } else {
      addError(error instanceof TypeError && source === "photos"
        ? "Couldn’t confirm the upload. Try again with the same selection to avoid adding it twice." : error.message);
    }
  } finally {
    submitting = false;
    gateIntake();
  }
}

for (const source of sources) $("source-" + source).onclick = () => chooseSource(source);
$("batch").addEventListener("input", validateBox);
$("folder").addEventListener("input", () => addError(""));
$("choose-photos").onclick = $("more-photos").onclick = () => $("front-files").click();
$("front-files").onchange = event => { addFronts(event.target.files); event.target.value = ""; };
$("back-file").onchange = event => {
  const back = event.target.files[0];
  if (back && photos.includes(backTarget)) setPhotos(photos.map(item => item === backTarget ? {...item, back} : item));
  event.target.value = "";
};
$("pair-photos").onclick = () => setPhotos(photos.every(item => item.back)
  ? photos.flatMap(item => [{front: item.front}, {front: item.back}])
  : photos.filter((_, i) => i % 2 === 0).map((item, i) => ({front: item.front, back: photos[i * 2 + 1].front})));
$("clear-photos").onclick = () => { setPhotos([]); $("choose-photos").focus(); };
$("from-photos").ondragover = event => {
  event.preventDefault();
  $("from-photos").classList.add("dragging");
};
$("from-photos").ondragleave = event => {
  if (!$("from-photos").contains(event.relatedTarget)) $("from-photos").classList.remove("dragging");
};
$("from-photos").ondrop = event => {
  event.preventDefault();
  $("from-photos").classList.remove("dragging");
  addFronts(event.dataTransfer.files);
};
$("upload").onclick = () => addCards("photos");
$("scan").onclick = () => addCards("feeder");
$("import").onclick = () => addCards("folder");
$("configure-models").onclick = () => openModelSettings(state.reader?.reachable === false ? "readerurl" : "graderurl");
$("readercheck").onclick = () => Promise.all([checkReader(false), checkGrader(false)]);
