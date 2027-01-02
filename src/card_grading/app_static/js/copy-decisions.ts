interface AlignedCornerFacts {
  measured: ScanCorner[]; backed: ScanCorner[]; review: ScanCorner[]; image_sha256: string; extra_rows: number;
}
interface AlignedSources {
  version: number;
  target: Record<ScanFace, AlignedCornerFacts>;
  scan: Record<ScanFace, AlignedCornerFacts>;
}
interface CopyAlignment {
  half_turn: ScanFace[]; print_conflict?: ScanFace[]; unaligned?: ScanFace[];
  lateral_print?: Record<ScanFace, {offset_mm: number; range_mm: [number, number]}>;
  lateral_versions?: {scan: string; target: string}; corner_sources?: AlignedSources;
}
interface CopyReceipt {
  linked?: boolean; run_id?: string;
  activity_id: string; changed: number; to_confirm: number; check_pair?: boolean; card_id?: string;
}
type CopyView = (ready: boolean, advice: string, placement: CopyAlignment | null) => void;

// A suggestion, a file match and the same printed name can all refer to different copies.
// A physical decision belongs to this library, these revisions and the images actually shown.
const copyChanged = "These scans changed. Reopen the comparison and check both faces again.";
// A held Enter key can click the same focused button again after its label changes.
// Keep the button focusable, but require a new keystroke for each decision.
function copyButton(label: string, action: () => void, kind?: string) {
  const button = centerButton(label, action, kind);
  button.onkeydown = event => {
    if (event.repeat && (event.key === "Enter" || event.key === " ")) event.preventDefault();
  };
  return button;
}
const verifyCopy = (scan: CardView, earlier: CardView) => "Confirm only if " + scan.card_id + " and " + earlier.card_id +
  " are two scans of the same physical card. Only the original will count.";

function copyIssue(scan: CardView, earlier: CardView, candidates: string[] | null) {
  for (const card of [scan,earlier]) {
    if (!card) return "Choose the original to compare.";
    const shared = sharedScanNotice(card);
    if (shared) return shared;
    if (positionConflict(card) || card.rescan_blocked)
      return card.rescan_blocked || "Check the feeder positions first.";
    if (!card.card_id || typeof card.edit_version !== "string" || !card.edit_version.trim()) return copyChanged;
    if (card.protection) return "Keep protected images separate. Review them in Photos or Folder.";
    const [front,back] = [card.front_file,card.back_file].map(name => typeof name === "string" && name.trim());
    if (!front || !back || front === back || card.grade_review?.action === "verify")
      return "Check both faces of " + card.card_id + " in Scan repair before linking.";
  }
  if (scan.card_id === earlier.card_id || scan.duplicate || isRescan(earlier) ||
      (candidates ? !candidates.includes(earlier.card_id) : awaitingMatch(scan) || scan.same_as !== earlier.card_id))
    return "Check the original in Rescan Center before linking.";
  if (typeof scan.card_code !== "string" || !scan.card_code.trim() || scan.card_code !== earlier.card_code)
    return "Check both identities before linking these scans. You can keep them separate.";
  return "";
}
async function copyAlignment(scan: CardView, earlier: CardView, sources = false) {
  const url = "/api/rescans/alignment?card_id=" + encodeURIComponent(scan.card_id) +
    "&target_id=" + encodeURIComponent(earlier.card_id) + (sources ? "&corner_sources=1" : "");
  const data: CopyAlignment = await requestJSON(url,{cache:"no-store",redirect:"error"});
  const valid = (faces?: ScanFace[]) => Array.isArray(faces) && faces.length === new Set(faces).size &&
    faces.every(s => s === "front" || s === "back");
  if (!valid(data?.half_turn) || (["print_conflict","unaligned"] as const).some(k => Object.hasOwn(data,k) && !valid(data[k])))
    throw new Error("Unverified alignment");
  return data;
}
const noAlignment = "Could not compare the artwork. Reopen the comparison to check again.";
function alignmentIssue(data: CopyAlignment | null) {
  const different = data?.print_conflict, uncertain = data?.unaligned;
  const reason = different?.length ? "Printed details disagree on the " + different.join(" and ") :
    uncertain?.length ? "The artwork does not align on the " + uncertain.join(" and ") : "";
  return reason && reason + ". Check the card number and the order of the images. Keep different copies separate.";
}
function reviewCopy(scan: CardView, earlier: CardView, open: () => boolean, pending = false) {
  const ids = [scan.card_id,earlier.card_id], proposal = freezeCards(ids);
  const match = () => pending ? centerMatches().find(m => m.card_id === ids[0]) : undefined;
  const choices = () => {
    const ids = match()?.candidates;
    return Array.isArray(ids) ? ids : [];
  };
  const issue = copyIssue(scan, earlier, pending ? choices() : null);
  const stamp = (row: CardView | undefined) => row && [row.card_id,row.edit_version,scanVersion(row),row.front_file,row.back_file,row.card_code,
    row.same_as,row.same_files_as,row.duplicate,row.second_look,row.scanned_at,row.protection,row.rescan_blocked,
    positionConflict(row),row.grade_review?.action,row.device_review_version,sharedScanEntries(row)];
  const snapshot = (pair: (CardView | undefined)[]) => JSON.stringify([pair.map(stamp),match()?.target_id,choices()]);
  const shown = snapshot([scan,earlier]);
  const current = () => open() && !libraryChanged && sameSelection(proposal,ids) &&
    !ids.some(id => cardEdits.has(id)) && shown === snapshot(ids.map(id => centerCards().get(id)));
  let batch = 0, validView = () => false, busy = false, sent = false;
  // The center checks the chosen original itself. In Details and the inbox,
  // defer the same check until the operator has opened both complete pairs.
  let checked = pending, started = false, alignment: CopyAlignment | null = null, conflict = "", refreshView: () => void;
  const seen = new Set();
  const intact = () => !issue && current() && validView() && seen.size === 2 && checked && !conflict;
  const ready = () => !sent && intact();
  async function checkArtwork() {
    started = true;
    try {
      alignment = await copyAlignment(scan,earlier);
      conflict = alignmentIssue(alignment);
    } catch { conflict = noAlignment; }
    checked = true;
    refreshView();
  }
  // For a side-by-side view both images of a face must finish loading together.
  // Switching copies or sides retires all callbacks from the previous display.
  function observe(host: HTMLElement, face: ScanFace | "both", update: CopyView) {
    const serial = ++batch, images = [...host.querySelectorAll("img")];
    const sides = face === "both" ? ["front","back"] : [face];
    const sources = images.map(img => img.src), failed = new Set();
    const expected = sides.length * 2;
    validView = () => {
      const visible = [...host.querySelectorAll("img")];
      return !failed.size && images.length === expected && visible.length === expected &&
        images.every((img,i) => img === visible[i] && img.isConnected !== false &&
          sources[i] && img.src === sources[i] && (!img.currentSrc || img.currentSrc === sources[i]) &&
          img.complete === true && img.naturalWidth > 0 && img.naturalHeight > 0);
    };
    for (const side of sides) seen.delete(side);
    const check = () => {
      if (serial !== batch || !open()) return;
      const valid = validView();
      for (const side of sides) {
        if (valid) seen.add(side); else seen.delete(side);
      }
      const broken = failed.size || images.length !== expected || !valid && images.every(i => i.complete);
      if (!issue && !checked && !started && seen.size === 2 && current()) checkArtwork();
      update(ready() && !busy, issue || (!current() ? copyChanged :
        broken ? "An image could not load. Reopen both scans before linking." :
        !valid ? "Loading both scans…" : conflict ||
        (seen.size < 2 ? "Also check the " + (face === "front" ? "back" : "front") + " of both cards." :
          !checked ? "Checking the two scans…" : "")), intact() ? alignment : null);
    };
    refreshView = check;
    for (const image of images) {
      const onError = image.onerror;
      image.onload = check;
      image.onerror = event => { failed.add(image); if (onError) onError.call(image,event); check(); };
    }
    check();
    // A cached image may have completed before its container joined the document.
    Promise.resolve().then(check);
  }
  async function approve(stillConfirming: () => boolean) {
    const serial = batch;
    if (busy || !ready() || !stillConfirming()) throw new Error(copyChanged);
    busy = true;
    try {
      await checkPositionServer(proposal);
      if (!ready() || serial !== batch || !stillConfirming()) throw new Error(copyChanged);
      sent = true;
      return {library_key:proposal.library_key,_versions:proposal._versions};
    } finally { busy = false; }
  }
  return {issue, current, observe, ready, intact, approve};
}
function copyRequest(path: string, body: object): Promise<CopyReceipt> {
  return requestJSON(path,{method:"POST",redirect:"error",headers:{"Content-Type":"application/json"},
    body:JSON.stringify(body)});
}
async function confirmReviewedCopy(scan: CardView, earlier: CardView, review: ReturnType<typeof reviewCopy>, confirming: () => boolean) {
  const {library_key,_versions} = await review.approve(confirming);
  if (!review.intact() || !confirming()) throw new Error(copyChanged);
  const result = await copyRequest("/api/duplicates/confirm", {library_key,card_ids:[scan.card_id],
    _versions:{[scan.card_id]:_versions[scan.card_id]}, duplicate:"rescan",
    comparison:{[earlier.card_id]:_versions[earlier.card_id]}});
  if (!result?.activity_id || !(result.changed === 1 && !result.to_confirm ||
      result.changed === 0 && result.to_confirm === 1)) {
    refreshPending = true;
    throw new Error("No copy receipt arrived. Reload and check Activity before deciding again.");
  }
  return result;
}

function showCopyPlacement(host: HTMLElement, data: CopyAlignment | null, scan: CardView, earlier: CardView) {
  const hint = data && printPlacement(data,scan,earlier,new Set(data.half_turn));
  host.hidden = !hint;
  host.replaceChildren(...(hint ? [hint] : []));
}

// These values are spatial variation on two supported paper edges. A small
// difference is never a match criterion, and turning the image changes the axis.
function printPlacement(data: CopyAlignment | null, scan: CardView, earlier: CardView, flipped: Set<ScanFace>) {
  const reading = data?.lateral_print, versions = data?.lateral_versions;
  if (!reading || !versions || !scan?.edit_version || !earlier?.edit_version ||
      versions.scan !== scan.edit_version || versions.target !== earlier.edit_version ||
      data.print_conflict?.length || data.unaligned?.length || !Array.isArray(data.half_turn) ||
      data.half_turn.length !== flipped.size || new Set(data.half_turn).size !== flipped.size ||
      data.half_turn.some(f => !flipped.has(f)) || Object.keys(reading).sort().join() !== "back,front") return null;
  const display = (side: ScanFace) => {
    const {offset_mm:d, range_mm:range} = reading[side] || {};
    if (!Array.isArray(range) || range.length !== 2 || ![d,...range].every(Number.isFinite) ||
        range[0] > d || range[1] < d) return null;
    const tenth = (mm: number) => Math.sign(mm) * Math.round(10 * Math.abs(mm));
    const value = tenth(d), lo = tenth(range[0]), hi = tenth(range[1]);
    if (![value,lo,hi].every(Number.isSafeInteger)) return null;
    const signed = (n: number) => (n < 0 ? "−" : n > 0 ? "+" : "") + (Math.abs(n)/10).toFixed(1);
    return h("p",{},h("strong",{},nice(side) + " · ≈ " + signed(value) + " mm" +
      (value < 0 ? " left" : value > 0 ? " right" : "")),lo !== hi && " · " + signed(lo) + " to " + signed(hi) + " mm");
  };
  const front = display("front"), back = display("back");
  return front && back && h("section",{className:"copy-placement"},
    h("strong",{},"Print position on the paper"),centerText(scan.card_id + " relative to " + earlier.card_id + " after alignment."),
    front,back,centerText("Ranges show variation across the middle 80% of the print readings. Similar placement cannot confirm the same physical card."));
}
