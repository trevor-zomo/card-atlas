type AffineMap = [number, number, number, number, number, number];
type WorkbenchPhotos = Partial<Record<ScanFace, HTMLImageElement | string>>;
type MarkedCorners = Partial<Record<ScanCorner, ImagePoint | null>>;
type FocusBox = [number, number, number];
interface BoundaryReview {revision: string; labels: MarkedCorners}
interface WorkbenchData extends BoundaryReport {
  width: number; height: number; deskewed: boolean; tilt_deg: number | null; recovered: ScanCorner[];
  corners: Record<ScanCorner, BoundaryTip>; edges: Record<string, ImagePoint[][]>;
  print_path?: ImagePoint[] | null; review?: BoundaryReview | null;
  edge_support_pct: Record<string, number>; edge_marks_pct: Record<string, number>;
  corner_marks_pct: Record<string, number>; corner_support_pct: Record<string, number>;
  defects: DefectReport; image_sha256: string;
}

// All detections and labels stay in the unrotated, full-resolution scan. The canvas
// uses the same matrix for the picture and overlays, inverted for pointer input.
async function showWorkbench(card: CardView, key: string, snapshot: Pick<BoundaryReport, "side" | "image_sha256">, inspect = false) {
  const dialog = $("boundary-workbench"), canvas = $("wb-canvas"), ctx = canvas.getContext("2d");
  const id = card.card_id, side = snapshot.side, path = "/api/card/" + encodeURIComponent(id) + "/boundary";
  const status = $("wb-status"), input = $("wb-angle");
  const button = $("open-workbench"), inspectButton = $("open-defects");
  if (button.disabled || dialog.open) return;
  button.disabled = inspectButton.disabled = true;
  const source = new Image();
  let data: WorkbenchData;
  try {
    data = await api(path + "?side=" + side + "&defects=1");
    if (data.side !== side || snapshot.image_sha256 && snapshot.image_sha256 !== data.image_sha256)
      throw new Error("The scan changed. Reopen the image and check the selected face.");
    if (data.scale_warning) throw new Error(data.scale_warning);
    source.src = imageUrl(card, side) + "&sha256=" + data.image_sha256;
    await source.decode();
    if (source.naturalWidth !== data.width || source.naturalHeight !== data.height) throw new Error("Image size changed.");
  } catch (error) {
    toast("Could not open the scan. " + errorMessage(error));
    return;
  } finally { button.disabled = inspectButton.disabled = false; }
  if (!button.isConnected || selected !== id || boundaryCacheKey(card) !== key || dialog.open) return;
  const { width: w, height: hgt } = data;
  const pressed = (name: string, value: boolean) => $("wb-" + name).setAttribute("aria-pressed", String(value));
  const has = (code: ScanCorner) => Object.hasOwn(labels, code);
  const corners = CORNERS.map(([code, , title]) => ({ code, title }));
  let saved: MarkedCorners = data.review?.labels || {}, labels = { ...saved };
  let active: ScanCorner = "tl", zoom = false, original = false, edges = true, frame = false, surface = false;
  let inspecting = false;
  let transform: DOMMatrix, pointer: number | null = null, saving = false, dirty = false;
  const round = (n: number) => Math.round(n * 100) / 100;
  const auto = data.tilt_deg == null ? null : round(-data.tilt_deg);
  const degrees = () => Math.max(-10, Math.min(10, Number(input.value) || 0));
  const anchor = (code: ScanCorner): ImagePoint => [code[1] === "r" ? w : 0, code[0] === "b" ? hgt : 0];
  const inCorner = (code: ScanCorner, x: number, y: number) => (code[1] === "r" ? w - x : x) < w / 2 &&
    (code[0] === "b" ? hgt - y : y) < hgt / 2 && x >= 0 && x <= w && y >= 0 && y <= hgt;
  input.value = String(auto ?? 0);
  $("wb-card").textContent = [nice(card.player) || id, side, w + " × " + hgt + " px", data.dpi + " dpi"].join(" · ");
  $("wb-angle-note").textContent = auto == null ? "No reliable tilt detected" :
    (data.deskewed ? "Auto correction " : "Preview only ") + auto + "°";
  $("wb-angle-help").textContent = auto != null && !data.deskewed
    ? "The scan has too little backing for a safe crop. Only the preview and download rotate."
    : "Positive angles turn clockwise. The copy keeps the full scan without guides.";
  $("wb-auto").disabled = auto == null;
  const candidate = data.defects?.print_frame?.paths;
  $("wb-frame").disabled = !data.print_path && !candidate;
  $("wb-frame").title = data.print_path ? "Estimated printed picture frame" :
    candidate ? "Show supported print strokes from the alternate fit" : "A complete printed frame was not measured";
  const pct = (n?: number) => n == null ? "—" : n + "%";
  const warning = feedEdgeWarning(data);
  $("wb-feed-warning").textContent = warning;
  $("wb-feed-warning").hidden = !warning;
  const excluded = warning ? "Excluded" : "Feed edge";
  $("wb-support").replaceChildren(...["Edge", "Support", "Marks"].map(s => h("strong", {}, s)),
    ...["top", "right", "bottom", "left"].flatMap(s => [
      h("span", {}, s), h("span", {}, s === data.cut_edge ? excluded : pct(data.edge_support_pct[s])),
      h("span", {}, pct(data.edge_marks_pct[s]))]));

  // With two adjacent reviewed points, the user can level a scan even if a third edge was clipped.
  function angleFromMarks() {
    const values = [];
    for (const [a, b, vertical] of [["tl","tr",false], ["bl","br",false], ["tl","bl",true], ["tr","br",true]] as const) {
      const first = labels[a], second = labels[b];
      if (!first || !second) continue;
      const dx = second[0] - first[0], dy = second[1] - first[1];
      const angle = Math.atan2(vertical ? dx : -dy, vertical ? dy : dx) * 180 / Math.PI;
      if (Math.abs(angle) > 10) return null;
      values.push(angle);
    }
    if (!values.length || Math.max(...values) - Math.min(...values) > 1) return null;
    return round(values.reduce((a, b) => a + b, 0) / values.length);
  }

  const opposite = side === "front" ? "back" : "front";
  const digest = data.defects?.duplex?.other_sha256;
  const photos: WorkbenchPhotos = { [side]: source };
  if (digest && card[opposite === "front" ? "front_file" : "back_file"]) photos[opposite] = imageUrl(card, opposite) + "&sha256=" + digest;
  const inspector = data.defects && defectInspector(data, focus => {
    if (focus) zoom = true;
    original = false;
    update();
  }, photos, card);
  function mode(showDefects: boolean) {
    inspector?.closeComparison();
    inspecting = showDefects && !!inspector;
    zoom = inspecting;
    edges = !inspecting;
    original = frame = surface = false;
    pointer = null;
    pressed("inspect-mode", inspecting);
    pressed("review-mode", !inspecting);
    dialog.classList.toggle("inspecting", inspecting);
    $("wb-inspect-mode").disabled = !inspector;
    $("wb-review").hidden = $("wb-save").hidden = $("wb-revert").hidden = inspecting;
    $("wb-inspection").hidden = $("wb-layers").hidden = !inspecting;
    $("wb-title").textContent = inspecting ? "Defect inspector" : "Boundary workbench";
    $("wb-zoom").textContent = inspecting ? "Zoom" : "Corner zoom";
    canvas.setAttribute("aria-label", inspecting ? "Click a corner or edge to inspect its measurements." :
      "Click or drag to place a corner. Arrow keys move it one pixel.");
    $("wb-panel").scrollTop = 0;
    update();
  }
  $("wb-inspect-mode").onclick = () => mode(true);
  $("wb-review-mode").onclick = () => mode(false);
  function draw() {
    const cw = canvas.clientWidth, ch = canvas.clientHeight;
    if (!ctx || !cw || !ch) return;
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(cw * dpr)) canvas.width = Math.round(cw * dpr);
    if (canvas.height !== Math.round(ch * dpr)) canvas.height = Math.round(ch * dpr);
    const angle = original ? 0 : degrees(), radians = angle * Math.PI / 180;
    const c = Math.abs(Math.cos(radians)), s = Math.abs(Math.sin(radians));
    const [ax, ay] = anchor(active);
    const cornerSpan = .18 * Math.min(w, hgt);
    const [tx, ty] = data.corners[active].point || saved[active] || [ax, ay];
    const [x, y, span]: FocusBox = !zoom ? [w / 2, hgt / 2, 0] : inspecting && inspector ? inspector.focus() :
      [tx + (ax ? -1 : 1) * .30 * cornerSpan, ty + (ay ? -1 : 1) * .30 * cornerSpan, cornerSpan];
    const scale = zoom ? Math.min(cw, ch) / span :
      Math.max(.01, Math.min((cw - 44) / (w * c + hgt * s), (ch - 44) / (hgt * c + w * s)));
    transform = new DOMMatrix().translate(cw / 2, ch / 2).rotate(angle).scale(scale).translate(-x, -y);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cw, ch);
    ctx.save();
    ctx.transform(transform.a, transform.b, transform.c, transform.d, transform.e, transform.f);
    if (inspecting && zoom) ctx.imageSmoothingEnabled = false;
    if (surface && !original) ctx.filter = "grayscale(1) contrast(1.8)";
    ctx.drawImage(source, 0, 0);
    ctx.restore();
    if (original) return;
    const toScreen = ([x, y]: ImagePoint) => transform.transformPoint({ x, y });
    const line = (points: ImagePoint[], colour: string, dashed = false) => {
      ctx.beginPath();
      points.forEach((pair, i) => {
        const p = toScreen(pair);
        if (i) ctx.lineTo(p.x, p.y); else ctx.moveTo(p.x, p.y);
      });
      ctx.setLineDash(dashed ? [5, 4] : []);
      ctx.strokeStyle = "rgba(0,0,0,.7)"; ctx.lineWidth = 3.5; ctx.stroke();
      ctx.strokeStyle = colour; ctx.lineWidth = 1.7; ctx.stroke();
      ctx.setLineDash([]);
    };
    if (inspecting) inspector?.draw(ctx, transform, zoom);
    if (edges) for (const paths of Object.values(data.edges)) for (const points of paths) line(points, "#52f0c5");
    if (frame && data.print_path) line(data.print_path, "#88baff", true);
    else if (frame && candidate) for (const segment of Object.values(candidate).flat()) line(segment, "#81f9f1", true);
    if (inspecting) return;
    for (const [a, b] of [["tl","tr"],["tr","br"],["br","bl"],["bl","tl"]] as const) {
      const first = labels[a], second = labels[b];
      if (first && second) line([first, second], "#ffc35a", true);
    }
    for (const { code } of corners) {
      const point = data.corners[code].point;
      const dot = (xy: ImagePoint, colour: string, radius: number) => {
        const { x, y } = toScreen(xy);
        ctx.beginPath(); ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.strokeStyle = "#0e1118"; ctx.lineWidth = 4; ctx.stroke();
        ctx.strokeStyle = colour; ctx.lineWidth = 2; ctx.stroke();
      };
      if (edges && point) dot(point, "#52f0c5", 4);
      const pointLabel = labels[code];
      if (pointLabel) dot(pointLabel, "#ffc35a", 7);
      if (code === active) {
        const p = toScreen(labels[code] || point || anchor(code));
        for (const [dx, dy] of [[1,0],[-1,0],[0,1],[0,-1]] as const) {
          ctx.beginPath(); ctx.moveTo(p.x + dx * 9, p.y + dy * 9);
          ctx.lineTo(p.x + dx * 16, p.y + dy * 16);
          ctx.strokeStyle = "#11131a"; ctx.lineWidth = 3.5; ctx.stroke();
          ctx.strokeStyle = "#fff"; ctx.lineWidth = 1.5; ctx.stroke();
        }
      }
    }
  }

  const choices = corners.map(({ code, title }) => {
    const b = h("button", { type: "button", onclick: () => {
      active = code; zoom = true; original = false; update(); canvas.focus({ preventScroll: true });
    } }, h("strong", {}, title), h("span"));
    b.dataset.corner = code;
    return b;
  });
  $("wb-corners").replaceChildren(...choices);

  function update(message = "") {
    dirty = corners.some(({ code }) => JSON.stringify(labels[code]) !== JSON.stringify(saved[code]));
    for (const [index, b] of choices.entries()) {
      const {code} = corners[index]!;
      b.setAttribute("aria-pressed", String(code === active));
      b.classList.toggle("reviewed", has(code));
      b.lastChild!.textContent = has(code) ? labels[code] ? "Marked" : "Not visible" :
        data.corners[code].point ? "Detected" : "Unmeasured";
    }
    for (const [name, on] of Object.entries({ edges, frame, surface, original, fit: !zoom, zoom })) pressed(name, on);
    const count = Object.keys(labels).length;
    $("wb-count").textContent = count + " of 4 reviewed";
    const tip = data.corners[active], xy = labels[active];
    const reason = tipExplanation(data, tip);
    const evidence = data.corner_support_pct[active], mark = data.corner_marks_pct[active];
    const detail = [tip.point && tip.wear_mm != null ? tip.wear_mm.toFixed(2) + " mm wear" : reason,
      data.recovered.includes(active) && "Color transition check",
      evidence != null && evidence + "% local support", mark != null && mark + "% border marks"].filter(Boolean);
    if (xy) {
      detail.push("Mark (" + xy.join(", ") + ") px");
      if (tip.point) detail.push(round(Math.hypot(xy[0] - tip.point[0], xy[1] - tip.point[1])) + " px from detection");
      else detail.push("Detector missed this mark");
    } else if (xy === null && tip.point) detail.push("Marked as not visible");
    $("wb-tip").textContent = detail.join(" · ");
    $("wb-accept").disabled = !tip.point || saving;
    $("wb-hidden").disabled = saving;
    $("wb-clear").disabled = !has(active) || saving;
    $("wb-save").disabled = !dirty || saving;
    $("wb-revert").disabled = !dirty || saving;
    $("wb-close").disabled = saving;
    $("wb-inspect-mode").disabled = !inspector || saving;
    $("wb-marks").disabled = angleFromMarks() == null;
    $("wb-marks").title = "Mark two adjacent corners to set the angle";
    $("wb-export").disabled = degrees() === 0;
    status.textContent = message || (dirty ? "Unsaved marks" : count ? "Review saved" : "Reference only") +
      " · Grades and originals stay unchanged.";
    if (inspecting) status.textContent = (dirty ? "Unsaved marks in review mode. " : "") +
      "Read-only preview · Saved grades and scans stay unchanged.";
    draw();
  }

  function mark(point: ImagePoint | null | undefined) {
    if (saving || inspecting) return;
    original = false;
    if (point === undefined) delete labels[active];
    else labels[active] = point;
    update();
  }
  function place(event: PointerEvent, begin: boolean) {
    const rect = canvas.getBoundingClientRect();
    const p = transform.inverse().transformPoint({ x: event.clientX - rect.left, y: event.clientY - rect.top });
    const x = round(Math.max(0, Math.min(w, p.x))), y = round(Math.max(0, Math.min(hgt, p.y)));
    if (begin && !zoom) active = y > hgt / 2 ? x > w / 2 ? "br" : "bl" : x > w / 2 ? "tr" : "tl";
    if (inCorner(active, x, y)) mark([x,y]);
  }
  canvas.onpointerdown = event => {
    if (event.button || !event.isPrimary || original || saving || !transform) return;
    const rect = canvas.getBoundingClientRect();
    const p = transform.inverse().transformPoint({ x: event.clientX - rect.left, y: event.clientY - rect.top });
    if (inspecting) return inspector?.pickPoint(p.x, p.y);
    // Ignore clicks in the empty stage and in the printed picture.
    if (Math.min(p.x, w - p.x) < -12 || Math.min(p.y, hgt - p.y) < -12 ||
        Math.min(p.x, w - p.x) > w / 4 || Math.min(p.y, hgt - p.y) > hgt / 4) return;
    pointer = event.pointerId;
    canvas.setPointerCapture(pointer);
    canvas.focus({ preventScroll: true });
    place(event, true);
  };
  canvas.onpointermove = e => { if (pointer === e.pointerId) place(e, false); };
  canvas.onlostpointercapture = () => { pointer = null; };
  canvas.onkeydown = e => {
    const step = e.shiftKey ? 5 : 1;
    const deltas: Record<string, ImagePoint> = { ArrowUp: [0,-step], ArrowDown: [0,step], ArrowLeft: [-step,0], ArrowRight: [step,0] };
    const delta = deltas[e.key];
    if (!delta || original || saving || inspecting) return;
    e.preventDefault();
    const [x, y] = labels[active] || data.corners[active].point || anchor(active);
    const point: ImagePoint = [round(Math.min(w, Math.max(0, x + delta[0]))), round(Math.min(hgt, Math.max(0, y + delta[1])))];
    if (inCorner(active, ...point)) mark(point);
  };
  $("wb-fit").onclick = () => { zoom = false; update(); };
  $("wb-zoom").onclick = () => { zoom = true; update(); };
  $("wb-edges").onclick = () => { original = false; edges = !edges; update(); };
  $("wb-frame").onclick = () => { original = false; frame = !frame; update(); };
  $("wb-surface").onclick = () => { original = false; surface = !surface; update(); };
  $("wb-original").onclick = () => { original = !original; update(); };
  $("wb-accept").onclick = () => mark(data.corners[active].point);
  $("wb-hidden").onclick = () => mark(null);
  $("wb-clear").onclick = () => mark(undefined);
  $("wb-revert").onclick = () => { labels = { ...saved }; update(); };
  const angle = (value: number | null) => { input.value = String(value ?? 0); original = false; update(); };
  $("wb-auto").onclick = () => angle(auto);
  $("wb-zero").onclick = () => angle(0);
  $("wb-marks").onclick = () => angle(angleFromMarks());
  input.oninput = () => { original = false; update(); };
  input.onchange = () => angle(round(degrees()));
  $("wb-export").onclick = () => {
    const copy = document.createElement("canvas");
    const angle = degrees() * Math.PI / 180, c = Math.abs(Math.cos(angle)), s = Math.abs(Math.sin(angle));
    copy.width = Math.ceil(w * c + hgt * s);
    copy.height = Math.ceil(w * s + hgt * c);
    const context = copy.getContext("2d");
    if (!context) { status.textContent = "Preview unavailable."; return; }
    context.translate(copy.width / 2, copy.height / 2);
    context.rotate(angle);
    context.drawImage(source, -w / 2, -hgt / 2);
    copy.toBlob(blob => {
      if (!blob) { status.textContent = "Could not export this scan."; return; }
      const url = URL.createObjectURL(blob);
      h("a", { href: url, download: id + "-" + side + "-straightened.png" }).click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, "image/png");
  };
  $("wb-save").onclick = async () => {
    if (!dirty || saving) return;
    saving = true;
    update("Saving reference marks…");
    let message = "";
    try {
      const review: BoundaryReview = await api(path, { side, image_sha256: data.image_sha256, revision: data.review?.revision ?? null, labels });
      data.review = review;
      saved = review.labels;
      labels = { ...saved };
      message = "Review saved. Grades and originals are unchanged.";
    } catch (error) { message = "Not saved. " + errorMessage(error); }
    finally { saving = false; update(message); }
  };
  const observer = new ResizeObserver(draw);
  function close() {
    if (saving || (dirty && !confirm("Discard the unsaved corner marks on this scan?"))) return;
    inspector?.closeComparison();
    observer.disconnect();
    dialog.close();
    // Drop the decoded full size image and event closures when leaving the editor.
    for (const b of dialog.querySelectorAll("button")) b.onclick = null;
    canvas.onpointerdown = canvas.onpointermove = canvas.onlostpointercapture = canvas.onkeydown = null;
    canvas.width = canvas.height = 1;
    input.oninput = input.onchange = dialog.oncancel = null;
    delete inspectCache[key];
    const live = current();
    if (live && boundaryCacheKey(live) === key) {
      lastSidesKey = lastLoupeKey = "";
      renderInspection(live);
    }
  }
  $("wb-close").onclick = close;
  dialog.oncancel = event => { event.preventDefault(); close(); };
  mode(inspect);
  dialog.showModal();
  $("wb-panel").scrollTop = 0;
  observer.observe(canvas);
  update();
}
