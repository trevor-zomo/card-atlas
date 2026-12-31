type PixelRun = [number, number, number];
type PixelBox = [number, number, number, number];
type LabelMap = Record<string, string>;
interface CornerEvidence {
  box: PixelBox; stock: number; count: number; shadow_count: number; matching_edges: string[];
  excluded: PixelRun[]; marks: PixelRun[]; shadow: PixelRun[]; profile?: PixelRun[]; profile_protected?: boolean;
  without_marks: number | null; without_shadow: number | null; without_wear: number | null;
}
interface EdgeEvidence {
  runs: PixelRun[]; focus?: ImagePoint; count: number; without_marks: number | null; without_wear?: never;
}
interface WearCue {
  kind: string; depth_mm?: number; distance_mm?: number; edge?: string;
  projections?: number; area_mm2?: number; pixels?: number;
}
interface CornerAnalysis {
  flags: string[]; findings: WearCue[]; confidence: string; wear_cap?: number | null;
  marks_cap: number | null; wear_allowance?: boolean; contour?: [ImagePoint, ...ImagePoint[]][];
}
interface ToneProfile {
  ceiling: number | null;
  edges: Record<string, {loads: number; designs: number; positive: number; width: number}>;
}
interface ReviewCue {
  kind: string; metric: string; edge?: string; support: string; opposite: string; agrees: number; differs: number;
}
interface ReviewTrial {reason: string; region: string; without: number | null}
interface DefectSupport {
  linked: number; aligned: number; review: ReviewTrial[]; regions: Record<string, ReviewCue[]>;
}
interface WearLine {region: string; sensitive: boolean; index: number; inward_mm: number; start: ImagePoint; end: ImagePoint}
interface BlackWear {
  level: string; reason: string; sites: string[]; brightness: string[]; lower_bound: boolean;
  deep_mm: number; deep_pct: number; tested_mm: number; line?: WearLine; primary?: number;
}
interface InkMark {
  kind: string; focus: ImagePoint; length_mm: number; runs: PixelRun[]; box: PixelBox;
  assessment: string; thumbnails?: string[]; reference?: string; at_limit?: boolean; excess_mm: number; depth_mm: number;
}
interface InkEdge {
  status: string; coverage: number; length_mm: number; patches: InkMark[]; tested_mm: number; wear?: BlackWear;
  confidence: string; window_mm: number; window_tested_mm: number;
}
interface InkReport {edges: Record<string, InkEdge>; surface: {count: number; status: string; findings: InkMark[]}}
interface LineCheck {control: number; support: number; coverage: number; length_mm: number; status: string}
interface TextureCheck {elevated: boolean; density_pct: number; control_pct: number}
interface CropPair {
  front: string; back?: string; copy?: string; copy_id?: string; span_mm: number;
  assessment: string; comparison: string;
}
interface TextureSpot extends CropPair {
  reverse?: boolean | null;
  focus: ImagePoint; kind: string; grain: number; nearby: number; radius_mm: number;
  separation_mm: number; flecks: number;
}
interface TextureReport {total: number; spots: TextureSpot[]; status: string; lines: (TextureCheck | null)[]}
interface MeasuredLine extends CropPair {
  reverse?: LineCheck;
  path: [ImagePoint, ImagePoint]; length_mm: number; kind: string;
  sensitive: boolean; tips: number; paired_search: boolean;
  alternatives?: Record<string, {back: string; reverse?: LineCheck}>;
}
interface LineReport {status: string; findings: MeasuredLine[]}
interface RecoveryFace {corners: Record<string, {point?: ImagePoint | null}>}
interface RecoveryReport {faces: Record<ScanFace, RecoveryFace>}
interface PrintFrame {paths: Record<string, ImagePoint[][]>}
interface DefectReport extends RimChecks {
  matrix: AffineMap; border_kind: string; ceiling: number | null; without_shadows: number | null; scope: string;
  limiters?: {location: string; side: ScanFace; metric: string}[];
  corners: Record<string, CornerEvidence>; edges: Record<string, EdgeEvidence>;
  corner_analysis?: Record<string, CornerAnalysis>; scanner_profile?: ToneProfile; print_frame?: PrintFrame;
  evidence?: DefectSupport; ink?: InkReport; lines?: LineReport; texture?: TextureReport;
  duplex?: DuplexResult; recovery?: RecoveryReport; severity?: unknown; precision?: unknown;
}

// The image, reference labels and boundary paths use source pixels. The coloured
// runs are samples from the level image, so apply the inverse deskew exactly once.
function defectInspector(data: WorkbenchData, refresh: (focus: boolean) => void, photos: WorkbenchPhotos = {}, card: RimCard = {}) {
  const report = data.defects, [a, b, x, c, d, y] = report.matrix;
  const toSource = new DOMMatrix([a, c, b, d, x, y]);
  const map = (px: number, py: number): ImagePoint => {
    const p = toSource.transformPoint({ x: px, y: py });
    return [p.x, p.y];
  };
  const corners = CORNERS.map(([key]) => key), edges = ["top", "right", "bottom", "left"];
  const names = Object.fromEntries(CORNERS.map(([key,, title]) => [key, title]));
  for (const k of edges) names[k] = k.charAt(0).toUpperCase() + k.slice(1);
  const pct = (n?: number | null) => n == null ? "—" : n + "%";
  const mm = (n?: number | null) => n == null ? "Unmeasured" : n.toFixed(2) + " mm";
  const evidence = (key: string) => report.corners[key] || report.edges[key];
  const tipAt = (key: string) => cornerCode(key) ? data.corners[key] : undefined;
  const support = (key: string) => data.corner_support_pct[key] ?? data.edge_support_pct[key];
  const marks = (key: string) => data.corner_marks_pct[key] ?? data.edge_marks_pct[key];
  const rim = rimNotice(card, report);
  const front = data.side === "front", baseline = rim ? null : report.ceiling;
  const analyses = report.corner_analysis || {}, limits = rim ? [] : report.limiters || [];
  const limiting = (key: string) => limits.filter(limit => {
    const where = limit.location;
    const region = where.includes("-") ? where.split("-").map(s => s[0]).join("") : where;
    return limit.side === data.side && region === key;
  });
  const wear = (key: string) => (analyses[key]?.flags.includes("range_limit") ? "≥ " : "") + mm(tipAt(key)?.wear_mm);
  const capNames: LabelMap = { wear: "wear", marks: "marks", edge: "edge marks", centering: "centering",
    coverage: "corner coverage", resolution: "scan resolution" };
  const summary = limits.map(limit => [limit.side, limit.location, capNames[limit.metric]].filter(Boolean).join(" ")).join(" · ");
  const titles: LabelMap = { rounding: "Rounding?", ding: "Ding?", fraying: "Fraying?", chipping: "Chipping?",
    discoloration: "Discoloration?", scanner_shadow: "Scanner shadow?", tip_wear: "Tip wear",
    unclassified_marks: "Unclear marks", edge_marks: "Edge marks", missing_evidence: "Missing evidence" };
  const concerns: LabelMap = { weak_fit: "weak edge fit", limited_fit: "partial edge support", recovered: "recovered outline",
    resolution: "below 500 dpi", no_color: "no color sample", shading: "possible shading",
    feed_ambiguity: "possible feed edge", range_limit: "wear reaches the search limit",
    partial_contour: "gaps in the contour" };
  function explain(cue: WearCue) {
    switch (cue.kind) {
      case "rounding": return "Both edges curve into the tip and fit an arc better than a straight cut.";
      case "ding": return "A " + mm(cue.depth_mm) + " notch returns to the " + cue.edge + " edge " +
        mm(cue.distance_mm) + " from the tip. Check for compression.";
      case "fraying": return cue.projections + " projections along the " + cue.edge + " edge. Check for loose fibers.";
      case "chipping": return cue.area_mm2 + " mm² of pale marks near the inked edge. Paper appears to remain.";
      case "discoloration": return cue.area_mm2 + " mm² of connected marks extending into the paper.";
      case "scanner_shadow": {
        const edges = report.corners[active]?.matching_edges || [];
        return cue.pixels + " pixels match shading repeated along the " + edges.join(" and ") +
          (edges.length === 1 ? " edge." : " edges.") + " They still count as marks.";
      }
      case "tip_wear": return "The tip stops short of the fitted corner. The shape is inconclusive.";
      case "unclassified_marks": return "Border marks remain, but the pattern has no clear cause.";
    }
  }
  const hasMarks = Object.keys(data.corner_marks_pct).length > 0;
  const totalShadow = Object.values(report.corners).reduce((n, tip) => n + (tip.shadow_count || 0), 0);
  const profile = report.scanner_profile;
  const hasProfilePixels = Object.values(report.corners).some(tip => tip.profile?.length);
  const heading = (title: PageChild, note: PageChild) => h("div", { className: "wb-heading" }, h("h3", {}, title), h("span", {}, note));
  const text = (s: PageChild) => h("p", {}, s);
  const score = (label: string, value: PageChild) => h("div", {}, h("span", {}, label), h("strong", {}, value ?? "—"));
  const scope: LabelMap = { pair: "This scan pair", front: "Front only", back: "Back only", unavailable: "Incomplete pair" };
  const shadowNote = !front ? "Back scans contribute corner wear and centering. Color marks are checked on the front." :
    !hasMarks ? "No measurable corner color samples on this face." :
    report.border_kind !== "plain" ? "The shadow test is limited to light, plain borders. Light marks on ink can be exposed stock." :
    data.dpi < 300 ? "The shadow test needs at least 300 dpi." :
    totalShadow ? "Preview removes only corner pixels that match a repeating dark band along the same edge. Real wear may look similar." :
    "No corner pixels matched the shadow test. Isolated marks are retained.";
  const showTrial = totalShadow && baseline != null;
  const warning = feedEdgeWarning(data);
  $("wb-impact").replaceChildren(
    ...(rim ? [rim] : []),
    heading("Scan ceiling", scope[report.scope]),
    h("div", { className: "wb-scores" }, score("Measured", baseline),
      showTrial ? score("Without possible shadows", report.without_shadows) : null),
    ...(showTrial && profile ? [h("p", { className: "wb-profile-trial" },
      h("strong", {}, "Profile preview · " + (profile.ceiling ?? "—")),
      hasProfilePixels ? "  Discount only the green pixels across all corners." :
        "  No corner pixels passed the cross-card check.")] : []),
    ...(summary ? [h("p", { className: "wb-limits" }, h("strong", {}, "Limited by "), summary)] : []),
    ...(baseline == null ? [text(report.scope === "unavailable" ? "The other scan is unavailable." :
      "The available measurements do not establish a scan ceiling.")] : []),
    h("details", { className: "wb-method" }, h("summary", {}, "How to read these results"),
      text("Question marks indicate possible causes. Confidence describes the measurement. Only the measured " +
        "wear, marks, centering and scan coverage or resolution can limit the ceiling."), text(shadowNote),
      ...(profile ? [text("The profile checks the middle of the same edge against other designs from separate " +
        "scanner loads. Green marks also match that band in depth and color. Both previews leave grades unchanged.")] : [])),
    ...(warning ? [text(warning)] : []));
  cornerPrecision($("wb-precision"), report.precision, r => pick(r.key));
  recoveryPanel($("wb-recovery"), report.recovery, {photos, dpi: data.dpi, pick: key => {
    if (!on.has("recovery")) $("wb-layers").querySelector<HTMLButtonElement>('[data-layer="recovery"]')?.click();
    pick(key);
  }});
  if (report.print_frame) $("wb-recovery").append(frameSummary(report.print_frame));
  $("wb-severity").hidden = !report.severity;
  $("wb-severity").open = false;
  $("wb-trials").replaceChildren();
  if (report.severity) severityPanel($("wb-trials"), report.severity, pick);
  $("wb-coverage").textContent = data.corners_seen + " of 4 measured" +
    (data.provisional_corners?.length ? " · " + data.provisional_corners.length + " to check" : "");
  $("wb-edge-title").textContent = front ? "Marked area" : "Outline support";

  // Highlight the largest isolated grade effect first. A tie can leave several
  // penalties with zero individual change even when their combined effect matters.
  function priority(key: string) {
    const v = evidence(key);
    if (!v) return -1;
    const effect = baseline == null ? 0 : Math.max(0, (v.without_marks ?? baseline) - baseline,
      (v.without_wear ?? baseline) - baseline);
    return effect * 1000 + (limiting(key).length ? 500 : 0) +
      Math.max(marks(key) || 0, (tipAt(key)?.wear_mm || 0) * 100);
  }
  const regions = [...corners, ...edges];
  const supportPanel = defectSupport(report, names, titles, pick);
  const ink = report.ink, surface = ink?.surface.findings || [];
  const lines = report.lines?.findings || [];
  const spots = report.texture?.spots || [];
  const patches = (edge: string) => ink?.edges[edge]?.patches || [];
  const border = (edge: string) => ink?.edges[edge]?.wear;
  const hasPatches = edges.some(key => patches(key).length);
  let active = regions.slice().sort((i, j) => priority(j) - priority(i))[0] || "tl";
  let markIndex = border(active)?.primary ?? 0;
  const selected = () => active === "line" ? lines[markIndex] : active === "texture" ? spots[markIndex] :
    active === "surface" ? surface[markIndex] : patches(active)[markIndex];
  const comparison = faceComparison(data, photos, names, titles, pick, corners.slice().sort((i, j) => priority(j) - priority(i)));
  const buttons = new Map<string, HTMLButtonElement>();
  const layers = {
    wear: ["Wear", "#ff82da", data.corners_seen > 0 || !!data.provisional_corners?.length],
    contour: ["Contour", "#4cd5ff", Object.values(analyses).some(v => v.contour?.length)],
    marks: ["Corner marks", "#ff5265", hasMarks],
    edge: ["Edge marks", "#ab8cff", Object.keys(report.edges).length > 0],
    ...(hasPatches ? { chip: ["Pale patches", "#41dfd2", true] } : {}),
    ...(edges.some(k => border(k)?.line) ? { crease: ["Crease check", "#ff9846", true] } : {}),
    ...(surface.length ? { surface: ["Surface", "#ffbf49", true] } : {}),
    ...(lines.length ? { line: ["Selected line", "#8cffff", true] } : {}),
    ...(spots.length ? { texture: ["Texture", "#b9f470", true] } : {}),
    shadow: ["Shadow?", "#ffb224", totalShadow > 0],
    ...(hasProfilePixels ? { profile: ["Profile", "#33dc91", true] } : {}),
    excluded: ["Excluded", "#6dafff", hasMarks],
    support: ["Support", "#52f0c5", true],
    ...(report.recovery ? { recovery: ["Edge recovery", "#ffcf5c", true] } : {}),
  } satisfies Record<string, [string, string, boolean]>;
  const on = new Set(["wear", "marks", "edge", "shadow", "profile", "chip", "surface", "crease"]);
  if (lines.length) on.add("line");
  if (spots.length) on.add("texture");
  $("wb-layers").replaceChildren(...Object.entries(layers).map(([id, [label, color, available]]) => {
    const button = h("button", { type: "button", disabled: !available }, label);
    button.dataset.layer = id;
    button.style.setProperty("--layer", color);
    const set = () => button.setAttribute("aria-pressed", String(available && on.has(id)));
    button.onclick = () => {
      if (on.has(id)) on.delete(id); else on.add(id);
      set();
      refresh(false);
    };
    set();
    return button;
  }));

  function describe() {
    comparison.select(active);
    supportPanel(active);
    linePanel(report.lines, active, markIndex, pick, report.texture?.lines);
    texturePanel(report.texture, active, markIndex, pick);
    inkPanel(ink, active, markIndex, names, pick);
    for (const [key, btn] of buttons) btn.setAttribute("aria-pressed", String(key === active));
    $("wb-finding").hidden = ["surface", "line", "texture"].includes(active);
    if ($("wb-finding").hidden) return;
    const tip = tipAt(active), v = evidence(active), analysis = analyses[active];
    const label = names[active] + (tip ? " corner" : " edge");
    const details = [heading(label, support(active) == null ? "" : pct(support(active)) + " support")];
    if (tip?.provisional) details.push(text(tipExplanation(data, tip)));
    const metric = (title: string, value: PageChild, trial?: number | null, cap?: number | null) => {
      const change = trial != null && baseline != null && trial !== baseline;
      const binds = cap != null && cap < 10 && cap === baseline;
      details.push(h("div", { className: "wb-metric" }, h("span", {}, title), h("strong", {}, value),
        analysis ? h("strong", { className: binds ? "wb-change" : "" }, cap ?? "—") : null,
        h("span", { className: change ? "wb-change" : "" },
          trial == null ? "—" : change ? "Cap " + trial : "No change")));
    };
    if (tip && !tip.point) {
      details.push(text(tipExplanation(data, tip) || "This tip could not be measured."));
    } else if (!tip && !v) {
      details.push(text(active === data.cut_edge ? "The feed edge was excluded." : front ?
        "The border strip could not be measured." : "The back is checked for shape and centering only."));
    } else if (v) {
      if (analysis) {
        const reasons = analysis.flags.map(f => concerns[f]).filter(Boolean);
        details.push(h("p", { className: "wb-quality" }, h("strong", {}, "Measurement confidence · " + analysis.confidence),
          reasons.length ? " (" + reasons.join(", ") + ")" : ""));
        for (const cue of analysis.findings) {
          details.push(h("p", { className: "wb-cue" }, h("strong", {}, titles[cue.kind] + " "), explain(cue)));
        }
        if (!analysis.findings.length) details.push(text(analysis.marks_cap == null ?
          "No distinct shape pattern. Color was not assessed." : "No distinct defect pattern in the sample."));
      }
      details.push(h("div", { className: "wb-metric wb-headings" }, h("span", {}, "Evidence"), h("span", {}, "Value"),
        analysis ? h("span", {}, "Cap") : null,
        h("span", {}, "If removed")));
      if (tip) metric("Wear", wear(active), v.without_wear, analysis?.wear_cap);
      if (marks(active) != null) {
        metric(report.border_kind === "plain" ? "Color marks" : "Light marks", pct(marks(active)), v.without_marks,
          analysis?.marks_cap);
        if (tip && "box" in v) {
          const skipped = v.box[2] * v.box[3] - v.stock;
          details.push(text(v.count + " of " + v.stock + " stock pixels flagged. " + skipped + " pixels excluded as non-stock."));
          if (!analysis && v.shadow_count) details.push(text(v.shadow_count + " flagged pixels match shading along the " +
            v.matching_edges.join(" and ") + " edge" + (v.matching_edges.length > 1 ? "s." : ".")));
        } else {
          details.push(text(v.count + " marked pixels in the measured border strip."));
        }
      }
      if (analysis && analysis.marks_cap == null && analysis.findings.length) details.push(text("Shape only. Color was not assessed."));
      if (analysis?.wear_allowance === true)
        details.push(text("This wear cap includes the one-corner allowance."));
      details.push(text("Each row tests one measurement. A tie can keep the ceiling unchanged."));
    }
    if (support(active) != null) details.push(text("The support percentage measures the edge fit. It does not predict a grade."));
    $("wb-finding").classList.toggle("wb-with-caps", !!analysis);
    $("wb-finding").replaceChildren(...details);
  }
  function pick(key: string, index = border(key)?.primary ?? 0) {
    active = key;
    markIndex = index;
    describe();
    refresh(true);
  }
  for (const key of regions) {
    const isTip = cornerCode(key);
    const value = isTip ? [wear(key), marks(key) != null ? pct(marks(key)) : ""].filter(Boolean).join(" · ") :
      data.cut_edge === key ? "Skipped" : pct(front ? marks(key) : support(key));
    const button = h("button", { type: "button", onclick: () => pick(key) },
      h("strong", {}, names[key]), h("span", {}, value));
    const analysis = analyses[key];
    if (ink?.edges[key]) {
      const test = ink.edges[key];
      const reading = test.wear;
      const label = reading ? BLACK_LEVELS[reading.level] + (reading.line ? " · Line" : "") :
        test.status === "measured" ? test.length_mm + " mm pale · " + test.coverage + "% tested" : "Ink check unavailable";
      button.append(h("span", { className: "wb-cue-title" }, label));
    }
    if (analysis) {
      const cues = [...new Set(analysis.findings.map(c => titles[c.kind]))];
      const reason = tipAt(key)?.reason;
      const title = reason ? BOUNDARY_REASONS[reason]?.[0] || "Missing evidence" :
        cues.join(" · ") || (analysis.marks_cap == null ? "Shape only" : "No clear pattern");
      button.append(h("span", { className: "wb-cue-title" }, title));
      if (analysis.confidence !== "unmeasured") button.append(h("span", {}, "Measurement · " + analysis.confidence));
    }
    const binding = limiting(key);
    if (binding.length) {
      const cause = binding.length > 1 ? "Wear + marks" : binding[0]!.metric === "wear" ? "Wear" : "Marks";
      button.append(h("span", { className: "wb-binds" }, cause + " cap " + baseline));
    }
    button.dataset.region = key;
    buttons.set(key, button);
  }
  $("wb-inspect-corners").replaceChildren(...corners.map(k => buttons.get(k)!));
  $("wb-inspect-edges").replaceChildren(...edges.map(k => buttons.get(k)!));
  describe();

  function focus(): FocusBox {
    const w = data.width, hgt = data.height, px = data.dpi / 25.4;
    const spot = active === "texture" ? spots[markIndex] : undefined;
    if (spot) return [...spot.focus, spot.span_mm * px];
    const stroke = active === "line" ? lines[markIndex] : undefined;
    if (stroke) {
      const [[x, y], [u, v]] = stroke.path;
      return [(x + u) / 2, (y + v) / 2, stroke.span_mm * px];
    }
    const selectedMark = (active === "surface" ? surface : patches(active))[markIndex];
    const line = border(active)?.line;
    if (line && markIndex === line.index) {
      const [x, y] = line.start, [u, v] = line.end;
      return [...map((x + u) / 2, (y + v) / 2), Math.max(8 * px, 1.6 * Math.hypot(u - x, v - y))];
    }
    if (selectedMark) return [...map(...selectedMark.focus), Math.max(7, selectedMark.length_mm * 1.6) * px];
    const tip = tipAt(active);
    if (tip) {
      const dx = active[1] === "l" ? 1 : -1, dy = active[0] === "t" ? 1 : -1;
      const estimate = on.has("recovery") && report.recovery?.faces.front.corners[active]?.point;
      const [tx, ty] = tip.point || estimate || [dx === 1 ? 0 : w, dy === 1 ? 0 : hgt];
      const span = Math.max(45, 5.4 * px);
      return [tx + dx * .15 * span, ty + dy * .15 * span, span];
    }
    const hit = report.edges[active]?.focus;
    const path = data.edges[active]?.flat() || [];
    const mid: Record<string, ImagePoint> = { left: [0, hgt / 2], right: [w, hgt / 2], top: [w / 2, 0], bottom: [w / 2, hgt] };
    const center: ImagePoint = hit ? map(...hit) : path[Math.floor(path.length / 2)] || mid[active] || [w / 2, hgt / 2];
    return [...center, Math.max(55, 8 * px)];
  }
  function pickPoint(x: number, y: number) {
    const { width: w, height: hgt } = data;
    if (x < -10 || y < -10 || x > w + 10 || y > hgt + 10) return;
    if (on.has("texture")) {
      const i = spots.findIndex(m => Math.hypot(x - m.focus[0], y - m.focus[1]) <= (m.radius_mm + .5) * data.dpi / 25.4);
      if (i >= 0) return pick("texture", i);
    }
    if (ink) {
      const pt = toSource.inverse().transformPoint({ x, y }), pad = data.dpi * .55 / 25.4;
      for (const edge of edges) {
        const line = border(edge)?.line;
        if (line && on.has("crease")) {
          const [u, v] = line.start, dx = line.end[0] - u, dy = line.end[1] - v;
          const t = ((pt.x - u) * dx + (pt.y - v) * dy) / (dx * dx + dy * dy);
          if (t >= 0 && t <= 1 && Math.hypot(pt.x - u - t * dx, pt.y - v - t * dy) <= pad)
            return pick(edge, line.index);
        }
        const index = patches(edge).findIndex(m => m.runs.some(([u, v, n]) =>
          Math.abs(v - pt.y) <= pad && pt.x >= u - pad && pt.x <= u + n + pad));
        if (index >= 0) return pick(edge, index);
      }
      const index = surface.findIndex(({ box: [u, v, w, h] }) =>
        pt.x >= u - pad && pt.x <= u + w + pad && pt.y >= v - pad && pt.y <= v + h + pad);
      if (index >= 0) return pick("surface", index);
    }
    const dx = Math.min(x, w - x), dy = Math.min(y, hgt - y);
    const left = x < w / 2, top = y < hgt / 2;
    if (dx < w * .2 && dy < hgt * .2) pick((top ? "t" : "b") + (left ? "l" : "r"));
    else if (Math.min(dx, dy) < Math.min(w, hgt) * .1) pick(dx < dy ? (left ? "left" : "right") : (top ? "top" : "bottom"));
  }
  function draw(ctx: CanvasRenderingContext2D, transform: DOMMatrix, zoom: boolean) {
    ctx.save();
    ctx.transform(transform.a, transform.b, transform.c, transform.d, transform.e, transform.f);
    if (on.has("recovery") && report.recovery) drawRecovery(ctx, report.recovery.faces.front, Math.hypot(transform.a, transform.b));
    if (on.has("texture")) {
      ctx.save();
      const unit = Math.hypot(transform.a, transform.b);
      ctx.strokeStyle = layers.texture![1];
      ctx.lineWidth = 1.8 / unit;
      for (const mark of spots) {
        if (zoom && mark !== selected()) continue;
        ctx.beginPath();
        ctx.arc(...mark.focus, Math.max(5 / unit, mark.radius_mm * data.dpi / 25.4), 0, Math.PI * 2);
        ctx.stroke();
      }
      ctx.restore();
    }
    const stroke = active === "line" ? lines[markIndex] : undefined;
    if (stroke && on.has("line")) {
      // The selected path already uses the source axes, including any deskew.
      const [[x, y], [u, v]] = stroke.path, unit = Math.hypot(transform.a, transform.b);
      const gap = Math.max(4 / unit, data.dpi * .35 / 25.4);
      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(Math.atan2(v - y, u - x));
      ctx.lineWidth = 2 / unit;
      ctx.strokeStyle = layers.line![1];
      ctx.setLineDash([6 / unit, 4 / unit]);
      ctx.strokeRect(0, -gap, Math.hypot(u - x, v - y), 2 * gap);
      ctx.restore();
    }
    ctx.transform(a, c, b, d, x, y);
    function paint(layer: keyof typeof layers, runs: PixelRun[] | undefined) {
      if (!on.has(layer) || !runs?.length) return;
      ctx.fillStyle = layers[layer]![1];
      ctx.globalAlpha = zoom ? .7 : .95;
      for (const [left, top, length] of runs) ctx.fillRect(left, top, length, 1);
    }
    for (const v of Object.values(report.edges)) paint("edge", v.runs);
    for (const edge of edges) for (const mark of patches(edge)) paint("chip", mark.runs);
    if (on.has("crease") && layers.crease && !(active === "line" && zoom)) {
      ctx.save();
      const unit = Math.hypot(transform.a, transform.b);
      ctx.lineWidth = 1.8 / unit;
      ctx.strokeStyle = layers.crease[1];
      for (const edge of edges) {
        const line = border(edge)?.line;
        if (!line) continue;
        const [x, y] = line.start, [u, v] = line.end;
        ctx.globalAlpha = !zoom || (active === edge && markIndex === line.index) ? 1 : .45;
        // Bracket the trace so the actual ridge remains visible between the guides.
        ctx.save();
        ctx.translate(x + .5, y + .5);
        ctx.rotate(Math.atan2(v - y, u - x));
        const gap = Math.max(3 / unit, data.dpi * .30 / 25.4);
        ctx.setLineDash([5 / unit, 3 / unit]);
        ctx.strokeRect(0, -gap, Math.hypot(u - x, v - y), 2 * gap);
        ctx.restore();
      }
      ctx.restore();
    }
    if (on.has("surface")) {
      const unit = Math.hypot(transform.a, transform.b);
      const pad = Math.max(3 / unit, data.dpi * .25 / 25.4);
      for (const mark of surface) {
        const [x, y, w, h] = mark.box;
        ctx.globalAlpha = !zoom || mark === selected() ? 1 : .45;
        ctx.lineWidth = 2 / unit;
        ctx.strokeStyle = layers.surface![1];
        ctx.strokeRect(x - pad, y - pad, w + 2 * pad, h + 2 * pad);
      }
    }
    for (const v of Object.values(report.corners)) {
      for (const layer of ["excluded", "marks", "shadow", "profile"] as const) paint(layer, v[layer]);
    }
    if (on.has("contour")) {
      ctx.globalAlpha = 1;
      ctx.strokeStyle = layers.contour[1];
      ctx.lineWidth = 1.75 / Math.hypot(transform.a, transform.b);
      ctx.beginPath();
      for (const tip of Object.values(analyses)) {
        for (const [first, ...points] of tip.contour || []) {
          ctx.moveTo(...first);
          for (const point of points) ctx.lineTo(...point);
        }
      }
      ctx.stroke();
    }
    ctx.restore();
    for (const key of corners) {
      const tip = data.corners[key];
      if (!tip.point) continue;
      const [u, v] = tip.point;
      const start = transform.transformPoint({ x: u, y: v });
      const dx = key[1] === "l" ? 1 : -1, dy = key[0] === "t" ? 1 : -1;
      // A ruler along the diagonal represents the median radial wear. It is not a pixel mask.
      if (on.has("wear") && tip.wear_mm != null && tip.wear_mm > 0) {
        const radius = tip.wear_mm * data.dpi / (25.4 * Math.SQRT2);
        const end = transform.transformPoint({ x: u + radius * (a * dx + b * dy), y: v + radius * (c * dx + d * dy) });
        ctx.save();
        ctx.lineCap = "round";
        ctx.beginPath(); ctx.moveTo(start.x, start.y); ctx.lineTo(end.x, end.y);
        ctx.lineWidth = 5; ctx.strokeStyle = "#261224"; ctx.stroke();
        ctx.lineWidth = 2.5; ctx.strokeStyle = layers.wear[1]; ctx.stroke();
        ctx.restore();
      }
      if (on.has("support") && support(key) != null) {
        const bx = start.x + (dx > 0 ? 9 : -55), by = start.y + (dy > 0 ? 9 : -30);
        ctx.save();
        ctx.fillStyle = "#121419e6"; ctx.fillRect(bx, by, 46, 21);
        ctx.fillStyle = layers.support[1]; ctx.textAlign = "center"; ctx.font = "bold 12px system-ui";
        ctx.fillText(pct(support(key)), bx + 23, by + 15);
        ctx.restore();
      }
    }
  }
  return { focus, pickPoint, draw, closeComparison: comparison.close };
}

// Explain the evidence for each observation separately from confidence in the
// boundary measurement. The original ceiling and all trials come from Python.
function defectSupport(report: DefectReport, names: LabelMap, titles: LabelMap, pick: PickDefect) {
  const panel = $("wb-evidence"), evidence = report.evidence;
  panel.hidden = true;
  panel.replaceChildren();
  if (!evidence) return () => {};
  const level: LabelMap = { corroborated: "Corroborated", suggestive: "Suggestive", limited: "Limited", mixed: "Mixed" };
  const review: LabelMap = { shadow: "Check shading", mixed: "Compare wear", limited: "Check measurement",
    surface: "Check surface", suggestive: "Inspect closely", corroborated: "Review wear" };
  const { linked, aligned } = evidence;
  const trial = (i: ReviewTrial) => i.reason === "shadow" ? report.corners[i.region]?.without_shadow : i.without;
  const moves = (i: ReviewTrial) => {
    const limit = trial(i);
    return limit != null && report.ceiling != null && limit > report.ceiling;
  };
  const rank = (i: ReviewTrial) => (moves(i) ? 10 : 0) + (i.reason === "shadow" ? 3 : i.reason === "mixed" ? 2 : 1);
  const queue = evidence.review.filter(i => i.reason !== "corroborated").sort((a, b) => rank(b) - rank(a));
  if (queue.length) {
    const first = queue[0]!;
    const jump = h("button", { type: "button", className: "wb-review-cue", onclick: () => {
      pick(first.region);
      panel.scrollIntoView({ block: "nearest" });
    } }, review[first.reason] + " · " + names[first.region]);
    $("wb-impact").append(jump);
  }

  function explain(f: ReviewCue) {
    const kind = f.kind;
    if (kind === "edge_marks") return "The border strip contains marks. Their cause is unclear.";
    if (f.support === "limited") {
      if (kind === "unclassified_marks") return "The remaining marks have no distinct pattern.";
      return "The measurement is weak or the change is too small to resolve reliably.";
    }
    if (kind === "scanner_shadow") return "The dark rim repeats along the edge. Wear can look similar.";
    if (f.metric === "marks") {
      const paper = kind === "chipping" ? "Pale pixels sit on remaining stock." : "A patch extends into the paper.";
      return paper + (f.opposite === "little_loss" ? " Both tips show little loss. Check the surface." :
        " Only the front was checked for color.");
    }
    if (f.opposite === "agrees") return { rounding: "Both outlines independently fit a rounded tip.",
      ding: "The notch lines up on the same physical edge.", tip_wear: "Both faces show similar tip loss." }[kind];
    if (f.opposite === "differs") return "The two faces disagree on tip loss. Check clipping and alignment.";
    if (f.opposite === "loss_only") return "Tip loss is similar, but only one outline suggests rounding.";
    if (f.opposite === "missing") return "The corresponding tip on the other face is hidden.";
    if (f.opposite === "uncertain") return "The opposite measurement is too weak for comparison.";
    if (kind === "fraying") return "Several projections are visible. Check the fibers in hand.";
    if (report.duplex?.status === "load") return "The opposite corner is inferred from the load and adds no support.";
    return "There is no independent match on the opposite face.";
  }

  return (key: string) => {
    const cues = (evidence.regions[key] || []).filter(f => f.support !== "unavailable");
    const limits = evidence.review.filter(i => i.region === key);
    panel.hidden = !cues.length && !limits.length;
    panel.replaceChildren();
    if (panel.hidden) return;
    panel.append(h("div", { className: "wb-heading" }, h("h3", {}, "Defect evidence"), h("span", {}, names[key])));
    for (const f of cues) {
      const title = titles[f.kind] + (f.edge ? " · " + f.edge : "");
      const row = h("div", { className: "wb-support-row" },
        h("div", {}, h("strong", {}, title), h("span", { className: "wb-support-" + f.support }, level[f.support])),
        h("p", {}, explain(f)));
      if (aligned && f.metric !== "edge") {
        const lines = [];
        if (f.agrees) lines.push(f.agrees + " agree");
        if (f.differs) lines.push(f.differs + " differ");
        const unknown = aligned - f.agrees - f.differs;
        if (unknown) lines.push(unknown + " inconclusive");
        row.append(h("p", {}, "Rescans · " + lines.join(" · ")));
      }
      panel.append(row);
    }
    const shadow = report.corners[key]?.without_shadow;
    if (shadow != null && report.ceiling != null) {
      panel.append(h("p", { className: "wb-shadow-trial" }, h("strong", {}, "Without shading here · "),
        shadow === report.ceiling ? "Ceiling stays at " + shadow : "Ceiling " + report.ceiling + " → " + shadow,
        ". Other marks still count."));
    }
    const tip = report.corners[key], profile = report.scanner_profile;
    if (tip?.profile && profile) {
      const n = tip.profile.reduce((total, run) => total + run[2], 0);
      const matches = tip.matching_edges.filter(edge => profile.edges[edge]);
      const explanation = tip.profile_protected ? "Kept the entire corner because of weak support or possible damage." :
        !matches.length ? "No matching profile for this edge." :
        n + " of " + tip.shadow_count + " possible shadow pixels fit the profile outside the tip.";
      panel.append(h("div", { className: "wb-support-row" },
        h("strong", {}, "Cross-card check"), h("p", {}, explanation),
        ...matches.map(edge => {
          const m = profile.edges[edge]!;
          return h("p", {}, names[edge] + " · " + m.width + " px · band on " + m.positive + " of " +
            m.designs + " designs across " + m.loads + " other loads.");
        })));
    }
    const details = h("details", { className: "wb-method" }, h("summary", {}, "How to interpret the evidence"),
      h("p", {}, "Support describes a visible pattern. Even a repeated pattern can be a scanner artifact. " +
        "Corroborated means another view agrees. Mixed means reliable readings disagree. Suggestive means a cue " +
        "lacks confirmation. Limited means the measurement or pattern is weak. Grades stay unchanged."),
      h("p", {}, linked ? aligned + " of " + linked + " linked rescans aligned. Repeated copies of a file are excluded." :
        "No linked rescans for comparison. Separate copies are excluded."));
    panel.append(details);
  };
}

// These measurements never enter the grade or the rescan evidence panel.
const BLACK_LEVELS: LabelMap = { texture: "Fine texture", minor: "Minor", moderate: "Moderate", severe: "Severe", unknown: "Unclear" };
const BLACK_SITES: LabelMap = { texture: "Fine texture", whitening: "Whitening", chip: "Possible localized chip",
  broad: "Broad patch", print: "Possible print · omitted" };

function blackBorderPanel(panel: HTMLElement, wear: BlackWear, index: number) {
  const note = (text: PageChild) => h("p", {}, text);
  const block = h("div", { className: "wb-black" });
  panel.append(block);
  if (wear.level === "unknown") {
    const reason: LabelMap = { print: "A printed frame, lettering or nonblack ink may reach the cut.",
      coverage: "Too little reliable black ink and visible backing.",
      narrow: "The strip is too narrow to compare deeper chips." };
    block.append(h("strong", {}, "Black border · Severity unclear"), note(reason[wear.reason]));
    return;
  }
  const meaning: LabelMap = { texture: "Fine variation can come from the cut. No distinct wear stands out.",
    minor: "Shallow whitening along the cut.", moderate: "A localized patch reaches into the black ink.",
    severe: "Broad or extensive pale patches on this edge." };
  const line = wear.line;
  const scale = h("div", { className: "wb-wear-scale" });
  scale.setAttribute("aria-label", "Visual severity of this edge");
  for (const k of ["texture", "minor", "moderate", "severe"]) {
    const item = h("span", {}, k === "texture" ? "Texture" : BLACK_LEVELS[k]);
    item.setAttribute("aria-current", String(wear.level === k));
    scale.append(item);
  }
  block.append(h("strong", {}, "Black border · " + BLACK_LEVELS[wear.level]), scale, note(meaning[wear.level]),
    note(wear.deep_mm.toFixed(2) + " mm of " + wear.tested_mm.toFixed(2) + " mm tested reaches at least " +
      "0.33 mm beyond the usual rim (" + wear.deep_pct + "%)."));
  if (wear.sites.includes("print")) block.append(note("Possible printed details were omitted."));
  if (wear.lower_bound) block.append(note("A patch reaches the measurement limit. Its full depth is unknown."));
  if (wear.brightness.some(v => v !== wear.level)) {
    const [low, high] = wear.brightness.map(k => (BLACK_LEVELS[k] || "Unclear").toLowerCase());
    block.append(h("p", { className: "wb-quality" }, "Brightness sensitive · " + low + " at −5% and " + high + " at +5%."));
  }
  if (line && line.index === index) {
    block.append(h("p", {}, h("strong", {}, "Possible crease · " + (line.region === "corner" ? "near corner" : "into print")),
      h("br"), "The orange guide follows a line " + line.inward_mm.toFixed(2) + " mm inward. " +
      "Check for a fold, scratch or printed line." + (line.sensitive ? " It changes with brightness." : "")));
  }
}

function texturePanel(report: TextureReport | undefined, active: string, index: number, pick: PickDefect) {
  const panel = $("wb-texture");
  if (!panel) return;
  panel.replaceChildren();
  const spots = report?.spots || [];
  panel.hidden = !spots.length;
  if (!report || !spots.length) return;
  panel.append(h("div", { className: "wb-heading" }, h("h3", {}, "Surface texture"),
    h("span", {}, "Review only")));
  if (active !== "texture") {
    panel.append(h("div", { className: "wb-ink-actions" },
      h("button", { type: "button", onclick: () => pick("texture", 0) },
        "Inspect " + spots.length + (spots.length === 1 ? " spot" : " spots"))));
    return;
  }
  const go = (step: number) => {
    pick("texture", (index + step + spots.length) % spots.length);
    panel.querySelector<HTMLButtonElement>(step < 0 ? ".texture-prev" : ".texture-next")?.focus({ preventScroll: true });
  };
  if (spots.length > 1) panel.append(h("div", { className: "wb-ink-nav" },
    h("button", { type: "button", className: "texture-prev", onclick: () => go(-1) }, "Previous"),
    h("span", {}, (index + 1) + " of " + spots.length),
    h("button", { type: "button", className: "texture-next", onclick: () => go(1) }, "Next")));
  const spot = spots[index];
  if (!spot) return;
  const kinds: Record<string, [string, string]> = {
    pressure: ["Light and shadow", "The light and dark regions are " + spot.separation_mm +
      " mm apart. Tilt the card under a light to check for an indentation."],
    abrasion: ["Rough texture", spot.flecks + " pale flecks. Grain variation is " + spot.grain +
      " here and " + spot.nearby + " nearby. Check for a scuff or print texture."],
    color: ["Local color shift", "Check the hue against surrounding ink for staining or a print variation."],
    ink: ["Pale ink patch", "Check for ink loss, dust or a printed highlight."],
    ring: ["Ring pattern", "The rim surrounds a quieter center. This could be a printing defect."]
  };
  const [name, message] = kinds[spot.kind] || ["Check texture", "Inspect this area on the card."];
  panel.append(h("p", {}, h("strong", {}, name), h("br"), message));
  const crops = h("div", { className: "wb-ink-pair" });
  const add = (src: string, label: string) => crops.append(h("div", {},
    h("img", { src: "data:image/png;base64," + src, alt: label }), h("span", {}, label)));
  add(spot.front, "Front");
  if (spot.copy) add(spot.copy, "Copy · " + spot.copy_id);
  if (spot.back) add(spot.back, "Back · aligned");
  panel.append(crops);
  const comparison: LabelMap = {
    single: "No reliable copy comparison.",
    repeated: "This pattern repeats on a separate copy. It may be part of the print.",
    different: "This mark differs from every aligned copy. Check the physical card.",
    unclear: "The copy comparison is inconclusive."
  };
  panel.append(h("p", {}, comparison[spot.comparison]));
  if (spot.kind === "pressure") panel.append(h("p", {}, !spot.back ? "No reliable back placement." :
    spot.reverse == null ? "Too much print variation on the back to compare." :
    spot.reverse ? "The back also shows light and dark patches." : "No corresponding shading detected on the back."));
  panel.append(h("p", {}, "Each crop spans " + spot.span_mm.toFixed(1) + " mm. Grade unchanged."));
  if (report.total > spots.length) panel.append(h("p", {}, "Showing " + spots.length + " of " + report.total + " spots."));
}

function linePanel(report: LineReport | undefined, active: string, index: number, pick: PickDefect, textures: (TextureCheck | null)[] | undefined) {
  const panel = $("wb-lines");
  if (!panel) return;
  const marks = report?.findings || [];
  panel.replaceChildren();
  panel.hidden = !marks.length;
  if (!report || !marks.length) return;
  panel.append(h("div", { className: "wb-heading" }, h("h3", {}, "Creases & scratches"),
    h("span", {}, "Review only")));
  if (active !== "line") {
    panel.append(h("div", { className: "wb-ink-actions" },
      h("button", { type: "button", onclick: () => pick("line", 0) },
        "Inspect " + marks.length + (marks.length === 1 ? " line" : " lines"))));
    return;
  }
  const mark = marks[index];
  if (!mark) return;
  const go = (step: number) => {
    pick("line", (index + step + marks.length) % marks.length);
    panel.querySelector<HTMLButtonElement>(step < 0 ? ".line-prev" : ".line-next")?.focus({ preventScroll: true });
  };
  if (marks.length > 1) panel.append(h("div", { className: "wb-ink-nav" },
    h("button", { type: "button", className: "line-prev", onclick: () => go(-1) }, "Previous"),
    h("span", {}, (index + 1) + " of " + marks.length),
    h("button", { type: "button", className: "line-next", onclick: () => go(1) }, "Next")));
  const verdict: LabelMap = {
    both: "A line also appears on the back. Check for a fold under angled light before grading.",
    tentative: "The back has a possible match. The registration or front trace needs verification.",
    orientation_check: "One possible back position shows a line. Verify orientation on the physical card first.",
    artwork: "The line repeats on another copy. It may be part of the print.",
    fold_check: "Check for a fold under angled light. The scans alone leave the cause unclear.",
    scratch_check: "The line differs from every aligned copy. Check for a scratch, dust or a scan artifact.",
    unresolved: "This may be a printed line or surface wear. Check under angled light."
  };
  const kinds: LabelMap = { edge: "Edge", corner: "Corner", photo: "Inside print" };
  const kind = kinds[mark.kind] || "Line";
  panel.append(h("p", {}, h("strong", {}, kind + " · " + mark.length_mm.toFixed(2) + " mm"),
    h("br"), mark.paired_search && mark.assessment === "tentative" ?
      "A faint diagonal surfaced only in the two-sided check. Confirm on the physical card." : verdict[mark.assessment]));
  const crops = h("div", { className: "wb-ink-pair" });
  function add(src: string, name: string, test?: LineCheck) {
    const label = test ? name + " · " + Math.round(100 * test.support) + "% along line / " +
      Math.round(100 * test.control) + "% nearby" : name;
    crops.append(h("div", {}, h("img", { src: "data:image/png;base64," + src, alt: name }),
      h("span", {}, label)));
  }
  add(mark.front, "Front");
  if (mark.back) add(mark.back, report.status === "load" ? "Back · load estimate" :
    mark.tips === 1 ? "Back · one corner" : "Back", mark.reverse);
  const options = Object.entries(mark.alternatives || {});
  for (const [name, opt] of options) add(opt.back, "Unverified · " + name.replaceAll("_", " "), opt.reverse);
  if (mark.copy) add(mark.copy, "Copy · " + mark.copy_id);
  panel.append(crops);
  if (options.length) panel.append(h("p", {}, "Orientation is uncertain. Each possible back crop is shown separately."));
  else if (!mark.back) panel.append(h("p", {}, "No reliable back placement."));
  if (mark.sensitive) panel.append(h("p", {}, "The front trace changes with brightness."));
  const nearby = textures?.[index];
  if (nearby) {
    const check = nearby.elevated && mark.assessment !== "artwork" && mark.kind !== "photo";
    panel.append(h("p", {}, h("strong", {}, check ? "Check adjacent wear" : "Adjacent texture"),
      h("br"), nearby.density_pct + "% pale flecks beside the line and " + nearby.control_pct +
      "% farther away. The line itself is excluded."));
  } else if (textures) panel.append(h("p", {}, "Too little comparable ink for a texture check beside this line."));
  if (mark.comparison === "different" && mark.assessment !== "scratch_check") {
    panel.append(h("p", {}, "The aligned copy has a different pattern here."));
  }
  if (mark.reverse || options.some(([, opt]) => opt.reverse)) {
    panel.append(h("p", {}, "Percentages compare the visible line length with the strongest nearby parallel line."));
  }
  panel.append(h("p", {}, "Each crop spans " + mark.span_mm.toFixed(1) + " mm. Grade unchanged."));
}

function inkPanel(ink: InkReport | undefined, active: string, index: number, names: LabelMap, pick: PickDefect) {
  const panel = $("wb-ink");
  panel.hidden = !ink;
  panel.replaceChildren();
  if (!ink) return;
  const edges = Object.keys(ink.edges);
  const tested = edges.filter(k => ink.edges[k]!.status === "measured");
  const edge = ink.edges[active], surface = ink.surface, isSurface = active === "surface";
  const marks = isSurface ? surface.findings : edge?.patches || [];
  const mark = marks[index];
  const note = (text: PageChild) => h("p", {}, text);
  const mm = (n: number) => n.toFixed(2) + " mm";
  const chips = (t: InkEdge) => t.patches.filter(p => p.kind === "chip").length;
  const rank = (k: string) => ["unknown", "texture", "minor", "moderate", "severe"].indexOf(ink.edges[k]!.wear?.level || "");
  const ordered = tested.sort((a, b) => rank(b) - rank(a) || chips(ink.edges[b]!) - chips(ink.edges[a]!) ||
    ink.edges[b]!.length_mm - ink.edges[a]!.length_mm);
  panel.append(h("div", { className: "wb-heading" }, h("h3", {}, "Ink & surface"),
    h("span", {}, "Preview · " + tested.length + "/4 edges tested")));
  const controls = h("div", { className: "wb-ink-actions" });
  if (ordered.length && !edge) {
    const target = ordered[0]!;
    controls.append(h("button", { type: "button", onclick: () => pick(target) }, names[target] + " · Ink check"));
  }
  for (const k of tested) {
    const line = ink.edges[k]!.wear?.line;
    if (line) controls.append(h("button", { type: "button", onclick: () => pick(k, line.index) },
      names[k] + " · Check line"));
  }
  if (surface.findings.length) {
    const button = h("button", { type: "button",
      onclick: () => pick("surface") }, "Surface · " + surface.findings.length);
    button.dataset.region = "surface";
    button.setAttribute("aria-pressed", String(isSurface));
    controls.append(button);
  }
  if (controls.childElementCount) panel.append(controls);
  if (!isSurface && !edge) {
    panel.append(note("Select an edge to check pale patches against nearby ink. " +
      (surface.findings.length ? "Gold boxes show surface features." :
      surface.status === "small" ? "Too little image area to test the surface." : "No distinct surface pattern found.")));
  } else if (edge) {
    const reason: LabelMap = { cut: "Possible feed edge. The scan may be clipped.", unseen: "Too little visible backing.",
      narrow: "Too little room between the edge and the printed design.",
      weak: "Not enough continuous backing and stable ink. Only " + (edge.coverage ?? 0) + "% passed the checks." };
    if (edge.status !== "measured") {
      panel.append(note(names[active] + " · " + reason[edge.status] + " Ink loss is unknown."));
    } else {
      if (edge.wear) blackBorderPanel(panel, edge.wear, index);
      panel.append(h("p", {}, h("strong", {}, names[active] + " · " + edge.confidence + " measurement confidence"),
        h("br"), (edge.wear ? "Raw ink check · " : "") + mm(edge.tested_mm) + " tested (" + edge.coverage + "% of the strip)."));
      if (marks.length) {
        panel.append(note(mm(edge.length_mm) + " of pale patches. The densest 5 mm contains " +
          mm(edge.window_mm) + " of pale pixels across " + mm(edge.window_tested_mm) + " of visible edge."));
      } else panel.append(note("No distinct patch on the tested portion."));
    }
  }
  if (mark) {
    const go = (step: number) => {
      pick(active, (index + step + marks.length) % marks.length);
      panel.querySelector<HTMLButtonElement>(step < 0 ? ".wb-prior" : ".wb-after")?.focus({ preventScroll: true });
    };
    if (marks.length > 1) panel.append(h("div", { className: "wb-ink-nav" },
      h("button", { type: "button", className: "wb-prior", onclick: () => go(-1) }, "Previous"),
      h("span", {}, (index + 1) + " of " + marks.length),
      h("button", { type: "button", className: "wb-after", onclick: () => go(1) }, "Next")));
    if (isSurface) {
      const titles: LabelMap = { streak: "Thin streak", ring: "Pale ring", spot: "Light spot" };
      const title = titles[mark.kind] || "Surface";
      const messages: LabelMap = {
        artwork: "A similar feature appears at the same print location on another copy. Likely artwork or a shared print pattern.",
        possible_scratch: "This fine line is absent on the aligned copy. Check for a scratch, print streak or scanner line.",
        print_ring: "A light rim surrounds a darker center. This can be a printing defect. Check under magnification.",
        isolated_spot: "This spot differs from the other copy. Check for ink loss, dust or a printing defect.",
        unresolved: "The image alone cannot distinguish print detail from wear. No damage is inferred."
      };
      panel.append(h("p", {}, h("strong", {}, title + " · " + mm(mark.length_mm)), h("br"), messages[mark.assessment]));
      if (mark.thumbnails) {
        panel.append(h("div", { className: "wb-ink-pair" }, ...mark.thumbnails.map((src, i) => {
          const label = i ? "Copy · " + mark.reference : "This scan";
          return h("div", {}, h("img", { src: "data:image/png;base64," + src, alt: label + " in grayscale" }),
            h("span", {}, label));
        })), note("Aligned grayscale crops at the same scale. The feature is centered."));
      }
      if (surface.count > marks.length) panel.append(note("Showing the first " + marks.length + " of " + surface.count + " features."));
    } else {
      const title = edge?.wear?.level === "unknown" ? "Unclassified patch" : edge?.wear ?
        BLACK_SITES[edge.wear.sites[index] || ""] : mark.kind === "chip" ? "Possible chip" : "Pale rim";
      panel.append(h("p", {}, h("strong", {}, title),
        h("br"), mm(mark.length_mm) + " along the edge · " + (mark.at_limit ? "at least " : "") + mm(mark.depth_mm) + " inward",
        h("br"), mm(mark.excess_mm) + " beyond the typical transition." +
          (mark.at_limit ? " The patch reaches the end of the measured strip." : "")));
    }
  }
  panel.append(h("details", { className: "wb-method" }, h("summary", {}, "What counts as a mark"),
    ...(edge?.wear ? [note("Black border severity uses the length and depth of pale pixels on this edge only. " +
      "The raw ink check includes fine texture and possible print. Crease checks are separate. These are review aids only.")] : []),
    note("Teal pixels extend past the usual light rim into stable printed ink. A pale rim can be cut stock or a scan effect. " +
      "The edge check leaves out the tips. The purple layer shows the original grading samples separately."),
    note("Only a marked separate copy can provide an artwork reference. A difference between copies cannot establish a " +
      "scratch by itself. These checks leave grades unchanged.")));
}
