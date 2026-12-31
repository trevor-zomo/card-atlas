// The initial page owns all entry points, job guards and intake warnings.
// A tool registers its view code only when the collector opens it.
let calLoading = false;
let calSubmitting: false | "inspection" = false;
function gateCalibration() {
  if (loadedFeatures.has("calibration")) return updateCalibrationGate();
  $("cal-start").disabled = $("cal-inspect").disabled = $("cal-refresh").disabled = true;
}
$("calibration").addEventListener("toggle", () => {
  if (!$("calibration").open) return;
  return enterFeature("calibration", () => {
    if (!$("calibration").open) return;
    showCalibrationDevices();
    return loadCalibration();
  });
});
if (location.search === "?calibration=1") {
  document.body.classList.add("cal-only");
  document.title = "Scanner calibration · CardAtlas";
  $("calibration").open = true;
}

// Quality warnings are advisory. A capture stays outside the library until the user decides.
function captureIssues(issues: CaptureIssue[]) {
  return h("ul", {className:"capture-issues"}, issues.map(issue =>
    h("li", {}, collectionIcon("warning"), h("div", {},
      h("strong", {}, [nice(issue.side), issue.title].filter(Boolean).join(" · ")),
      h("p", {}, captureAdvice(issue.advice))))));
}

function chooseRepairPhoto(onFile: (file: File) => void, camera = false) {
  const picker = h("input", {type:"file", accept:"image/jpeg,image/png"});
  if (camera) picker.setAttribute("capture", "environment");
  picker.onchange = () => {
    const file = picker.files?.[0];
    if (file) onFile(file);
  };
  picker.click();
}

function showPhotoCheck(items: CaptureItem[]) {
  const host = $("photo-checks"), selection = photos;
  host.hidden = false;
  host.replaceChildren(h("h3", {}, "Check before adding"),
    centerText("You can replace a photo or keep the selection as it is."));
  for (const item of items) {
    const index = item.index - 1, controls = h("div", {className:"repair-controls"});
    const duplicate = item.issues.find(issue => issue.card_id && centerCards().has(issue.card_id));
    const id = duplicate?.card_id;
    if (id) controls.append(centerButton("View " + id, () => openDetail(id, [id])));
    for (const side of SCAN_FACES) {
      if (!selection[index]?.[side]) continue;
      controls.append(centerButton("Replace " + side, () => chooseRepairPhoto(file => {
        if (!submitting && selection === photos)
          setPhotos(photos.map((card, i) => index === i ? {...card, [side]:file} : card));
      })));
    }
    host.append(h("section", {className:"flagged-card"}, h("strong", {}, "Card " + item.index),
      captureIssues(item.issues), controls));
  }
  host.scrollIntoView({block:"nearest"});
}

const loadDialog = $("load-review");
let reviewedLoad = "", decidingLoad = false;
function watchLoadCheck(job: WorkerJob | null) {
  const review = job?.quality_review;
  if (!review) {
    if (loadDialog.open) loadDialog.close();
    reviewedLoad = "";
  } else if (review.token !== reviewedLoad && !decidingLoad) {
    reviewedLoad = review.token;
    showLoadCheck(review);
  }
}

function showLoadCheck(review: CaptureReview) {
  if (!review || decidingLoad || !lanes.scan || lanes.scan.quality_review?.token !== review.token) return;
  const body = $("load-body"), actions = $("load-actions");
  const tip = lanes.scan.kind === "scan" || lanes.scan.load_id ?
    "If you stop, check Saved scans for any pages. Use those files only. Do not reload." :
    "If you stop, your original files stay in place.";
  const status = h("p", {className:"center-note", role:"status"});
  const target = review.rescan_target ? "Second look for " + review.rescan_target + ". " : "";
  body.replaceChildren(h("h3", {}, review.items.length + " of " + cardsOf(review.total) + " flagged"),
    centerText(target + "This load is paused. Check the positions below against your stack. " + tip),
    ...review.items.map(item => h("section", {className:"flagged-card"}, h("strong", {}, "Card " + item.index),
      captureIssues(item.issues))), status);
  const decide = async (action: "keep" | "stop") => {
    if (decidingLoad) return;
    decidingLoad = true;
    keep.disabled = stop.disabled = $("load-close").disabled = true;
    try {
      await api("/api/capture/decision", {token:review.token, action});
      loadDialog.close();
    } catch (error) {
      status.textContent = errorMessage(error);
      status.scrollIntoView({block:"nearest"});
    } finally {
      keep.disabled = stop.disabled = $("load-close").disabled = decidingLoad = false;
    }
  };
  const save = review.total === 1 ? "Save rescan" : "Save " + review.total + " rescans";
  const keep = centerButton(review.second_look ? save : "Add " + cardsOf(review.total), () => decide("keep"), "primary");
  const stop = centerButton("Stop before adding", () => decide("stop"));
  actions.replaceChildren(stop, keep);
  if (!loadDialog.open) loadDialog.showModal();
  body.scrollTop = 0;
}
$("load-close").onclick = () => loadDialog.close();
loadDialog.oncancel = e => { if (decidingLoad) e.preventDefault(); };

// Show original reads as evidence, never as permission to move a scan.
const repairDialog = $("repair-dialog"), repairBody = $("repair-body");
const repairState = {version:0, kind:"", writing:false, selection:[] as string[]};
// A current repair version must always be displayed with the faces that produced it.
function repairImages(entry: RepairScan) {
  if (entry.front_file === undefined) return centerCards().get(entry.card_id); // Older servers.
  return {...entry, image_revision: entry.image_revision || entry.version};
}

interface RepairFaceOptions {
  source?: RepairScan; replacement?: string; compact?: boolean; proposed?: boolean; readOnly?: boolean;
}
function repairFace(entry: RepairScan, side: ScanFace, options: RepairFaceOptions = {}) {
  const {source = entry, replacement = "", compact = false, proposed = false} = options;
  const card = repairImages(source), angle = replacement ? 0 : source[`${side}_rotation`] || 0;
  const label = nice(side), title = label + " · " + entry.card_id;
  const name = replacement ? "New photo" : nice(source[`${side}_name`]);
  const src = replacement || (card?.[`${side}_file`] && imageUrl(card,side,compact ? 260 : 960));
  const changed = !!replacement || source !== entry;
  const face = src ? h("button", {type:"button", className:"repair-face", ariaLabel:"Enlarge " + title,
    onclick:() => openLightbox(replacement || imageUrl(card!,side), title, "", "", angle)},
    h("img", {alt:title, className:angle % 180 ? "sideways" : "", style:"rotate:" + angle + "deg", src})) :
    h("div", {className:"repair-face"}, "No " + side);
  const figure = h("figure", {className:changed ? "changed-face" : ""}, face,
    h("figcaption", {}, h("b", {}, label), name && h("span", {}, !replacement && !compact ? "Read as " + name : name),
      proposed && h("small", {}, changed ? replacement ? "Replacement" : "From " + source.card_id : "Unchanged")));
  if (!compact && !proposed && !options.readOnly &&
      (!sharedScan(entry) || (entry.shared_image === true && entry.shared_retake === side))) {
    const serial = repairState.version;
    const replace = (camera: boolean) => chooseRepairPhoto(file => {
      if (serial !== repairState.version || !repairDialog.open) return;
      reviewReplacement(entry, entry, side, file, photo => previewRepair(entry, side, null, photo));
    }, camera);
    const mobile = window.matchMedia?.("(pointer: coarse)")?.matches;
    figure.append(h("div", {className:"repair-controls"},
      mobile && centerButton("Retake " + side, () => replace(true)),
      centerButton(mobile ? "Choose photo" : (src ? "Replace " : "Add ") + side, () => replace(false))));
  }
  return figure;
}

$("tool-repairs").onclick = () => openRepairs();
$("repair-card").onclick = () => openRepairs(selected);

function openRepairs(cardId = "", kind = "") {
  return enterFeature("repair", () => showRepairDialog(cardId, kind));
}

function openWorkbench(card: CardView, key: string, snapshot: Pick<BoundaryReport, "side" | "image_sha256">, inspect = false) {
  return enterFeature("inspection", () => {
    if (selected !== card.card_id || current()?.edit_version !== card.edit_version ||
        !$("open-workbench") || boundaryCacheKey(card) !== key) return;
    return showWorkbench(card, key, snapshot, inspect);
  });
}

// A card's assigned location and its scan history are different coordinates.
const storageDialog = $("storage-dialog");
const storageFlow: StorageFlow = {name:"storage", busy:false, displayed:"", page:"", options:{},
  stack:[], serial:0, refresh:refreshStorage};
const pullKinds = {review:"Review", aside:"Set aside", rescan:"Rescan", submit:"PSA queue", personal:"My picks"};
const pullStates = {waiting:"To pull",pulled:"Pulled",returned:"Returned"};
const storageOrder = () => new Map<string, number>((state.home?.storage?.containers || []).flatMap(c => c.card_ids).map((id,i) => [id,i]));
const containerName = (place: StorageContainer) => (place.kind === "binder" ? "Binder " : "") + place.name;
function cardLocation(card?: CardView) {
  const place = card?.location?.title || card?.batch || "";
  if (!card || !disputedReturn(card)) return place;
  // A previous server could prefix a stale result directly to the storage title.
  const waiting = card.grading_status === "submitted";
  const title = waiting ? place.replace(/^At PSA(?: · |$)/,"") : place;
  const actual = title.replace(/^(?:PSA [0-9.]+|Check PSA history)(?: · |$)/, "");
  return [waiting && "At PSA","Check PSA history",actual].filter(Boolean).join(" · ");
}
const pullReasons = (item: StoragePull) => item.kinds.map(k => pullKinds[k]).join(" · ") || "Return to storage";

function savePull(card: CardView, pull: StoragePull | undefined, action: string): Promise<ReviewReply> {
  return api("/api/storage/pull",{library_key:state.home.source.key,_versions:{[card.card_id]:card.edit_version},
    card_id:card.card_id,action,version:pull?.version || "",kinds:pull?.kinds || []});
}
function openStorage(page = "boxes", options: StorageOptions = {}) {
  return enterFeature("organize", () => showStorage(page, options));
}
function refreshStorage() {
  $("storage-sort").hidden = $("tool-storage").hidden = $("tool-pulls").hidden = !state.home?.storage;
  if (storageDialog.open && loadedFeatures.has("organize")) renderOpenStorage();
}
$("tool-storage").onclick = () => openStorage();
$("tool-pulls").onclick = () => openStorage("pulls");

function quickLink(load: IntakeLoad | null, items: InboxEntry[]) {
  const session = state.home?.quick_review;
  if (!session || (load && session.count && session.load_id !== load.id)) return null;
  if (!session.count && !items.some(i => i.kind === "suggested" && !i.later)) return null;
  const detail = session.count ? session.reviewed + " of " + session.count + " marked" : "Check clear matches in groups of 10, 25 or 50";
  return homeLink("check", session.count ? "Resume Quick Review" : "Quick Review", detail, () => openQuick(load?.id));
}
$("tool-quick").onclick = () => openQuick();
function openQuick(scope = "") {
  return enterFeature("organize", () => showQuick(scope));
}

const gradingDialog = $("grading-dialog"), gradingBody = $("grading-body");
const gradeCash = (value?: number | null) => value == null ? "—" : (value < 0 ? "−" : "") + money(Math.abs(value)/100);
const gradeGain = (value?: number | null) => (value != null && value > 0 ? "+" : "") + gradeCash(value);
$("tool-grading").onclick = () => openGradingCenter();
function openGradingCenter(id = "") {
  return enterFeature("organize", () => showGradingCenter(id));
}
