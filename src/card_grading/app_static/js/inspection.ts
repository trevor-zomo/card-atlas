// Display the saved evidence as supplied. Individual scan findings can differ
// from a result that used multiple passes.
type ScanFace = "front" | "back";
type ScanCorner = "tl" | "tr" | "bl" | "br";
type ConditionArea = "centering" | "corners" | "edges" | "surface" | "findings";

interface RimChecks {
  edge_review?: string;
  corner_tip_review?: string;
}

interface InspectionCard extends RimChecks {
  specimen_id?: string;
  capture_id?: string;
  grading_status?: string;
  grading_conflict?: string;
  front_file: string;
  back_file: string;
  dpi?: string | number;
  front_backing?: string;
  back_backing?: string;
  backing_sites?: string;
  backing_review?: string;
  backing_conflicts?: string;
  miscut?: string;
  protection?: string;
  grade_review?: {
    action: string;
    ceiling?: number | null; prediction?: number | null;
    level?: string; limiter?: string; edge_status?: string; conflict?: boolean; warnings?: string[];
    ai_paused?: boolean;
    advice?: string;
    front_corners: number | null;
    back_corners: number | null;
    explanation?: {
      factors: readonly {
        area: ConditionArea; side: ScanFace | ""; corner?: ScanCorner; binding: boolean; limit: number | null;
      }[];
    };
  };
}

// The page record is in incoming scanner axes. Only the server's aligned
// site list describes support on the primary card, possibly across passes.
const paperEdges = ["leading", "trailing", "left", "right"] as const;
const paperSites = ["front", "back"].flatMap(side =>
  ["top-left", "top-right", "bottom-left", "bottom-right"].map(corner => side + " " + corner));
type PaperEdge = typeof paperEdges[number];
type EdgeReadings = Partial<Record<PaperEdge, number | null>>;
interface IncomingPage {
  issue?: string;
  paired?: boolean;
  dpi?: number;
  cut?: boolean;
  raw?: EdgeReadings;
  saved?: EdgeReadings;
  overhang?: EdgeReadings;
  shadows?: PaperEdge[];
  paper_end?: number | null;
  retained?: number;
  extra?: number;
}

function pixelCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function incomingPage(card: InspectionCard, side: ScanFace): IncomingPage | null {
  const record = side === "front" ? card.front_backing : card.back_backing;
  if (!record) return null;
  let page: IncomingPage;
  try {
    page = JSON.parse(record);
    if (!page || typeof page !== "object" || Array.isArray(page) || !Object.keys(page).length)
      return {issue: "record"};
  } catch { return {issue: "record"}; }
  if (!page.issue && (page.dpi !== 300 && page.dpi !== 600 || card.dpi && String(page.dpi) !== String(card.dpi)))
    page.issue = "dpi";
  return page;
}

function extraRows(page?: IncomingPage | null) {
  return page?.paired === true && pixelCount(page.extra) ? page.extra : 0;
}

function backingCoverage(card: InspectionCard) {
  if (!card || card.protection || card.grade_review?.action === "verify") return null;
  if (!card.front_backing && !card.back_backing && !card.backing_sites &&
      ![card.backing_review, card.backing_conflicts].some(value => value && value !== "none"))
    return null;
  const front = incomingPage(card, "front"), back = incomingPage(card, "back");
  const locations = (raw: string | undefined, conflicts = false) => {
    if (!raw || raw === "none") return [];
    if (typeof raw !== "string") return null;
    const names = [...new Set(raw.split("|"))];
    return names.every(name => paperSites.includes(name) ||
      conflicts && /^(front|back) (top|bottom|left|right|centering)$/.test(name)) ? names : null;
  };
  const listed = card.backing_sites ? locations(card.backing_sites) : null;
  const review = locations(card.backing_review), conflicts = locations(card.backing_conflicts, true);
  // A review-only corner cannot simultaneously earn backing credit.
  const overlapping = review?.some(site => listed?.includes(site));
  const supported = overlapping ? null : listed;
  const unsupported = supported && paperSites.filter(site => !supported.includes(site));
  const inconsistent = !review || !conflicts || !!overlapping;
  const held = !supported || !!unsupported?.length || inconsistent || !!conflicts?.length ||
    [front, back].some(page => page && (page.issue || page.paired !== true)) ||
    /grading stays paused/i.test(card.grade_review?.advice || "");
  return {front, back, supported, unsupported, review, conflicts, inconsistent, held};
}

function hasRimChecks(row?: RimChecks): boolean {
  return !!(row?.edge_review || row?.corner_tip_review);
}

// Saved labels use the first scan's axes. Keep newly observed locations on
// this scan separate, even when the report also carries the saved labels.
function rimLocations(card: RimChecks, report?: RimChecks) {
  const seen = new Set<string>();
  const locations = (row?: RimChecks) => {
    const result: string[] = [];
    for (const raw of [row?.edge_review, row?.corner_tip_review]) {
      if (typeof raw !== "string") continue;
      for (const value of raw.split("|")) {
        const site = value.trim();
        if (!site || seen.has(site)) continue;
        seen.add(site);
        result.push(site);
      }
    }
    return result;
  };
  const saved = locations(card), current = locations(report);
  const sides = (["front", "back"] as const).filter(side =>
    [...seen].some(site => site.startsWith(side + " ")));
  return {saved, current, sides};
}

function disputedReturn(card: InspectionCard): boolean {
  return card.grading_status === "conflict" || !!card.grading_conflict ||
    (card.grading_status === "returned" && !!(card.specimen_id || card.capture_id) && card.grading_conflict !== "");
}

// Only an explicit boolean false releases a supplied hold. Keep legacy backing and pair checks.
function aiGradingPaused(card: InspectionCard): boolean {
  const review = card.grade_review;
  return !!(disputedReturn(card) || card.protection || card.miscut || review?.action === "verify" || hasRimChecks(card) ||
    (review !== undefined && (!review || typeof review !== "object" || Array.isArray(review) ||
      Object.hasOwn(review, "ai_paused") && review.ai_paused !== false)) ||
    backingCoverage(card)?.held);
}

// Row counts mark boundaries between pixels. Never stretch the saved TIFF
// to cover the full JPEG, or infer a paper end from the size of either file.
function paperGuides(page: IncomingPage, height: number) {
  const {retained, extra, paper_end: end} = page;
  if (page.paired !== true || !pixelCount(height) || !height) return null;
  if (retained != null && (!pixelCount(retained) || !retained || retained > height) ||
      extra != null && (!pixelCount(extra) || (retained == null ? extra > 0 : retained + extra !== height)) ||
      end != null && (!pixelCount(end) || !end || end > (retained ?? height))) return null;
  return {retained, extra, end};
}

function limitingTip(card: InspectionCard) {
  if (aiGradingPaused(card)) return null;
  const factor = card.grade_review?.explanation?.factors?.find?.(f => f.binding && f.area === "corners");
  if (!factor?.side || !factor.corner || !scanTarget(card, "corners", factor.side).available) return null;
  return {side: factor.side, code: factor.corner};
}

function canShowStage(card: InspectionCard, mode: string): boolean {
  if (card.protection && mode !== "card") return false;
  if (mode === "centering") return !!card.front_file && !card.miscut;
  return !!(card.front_file || card.back_file);
}

function savedTips(card: InspectionCard, side: ScanFace): number | null {
  return card.grade_review?.[side === "front" ? "front_corners" : "back_corners"] ?? null;
}

// The right scan may have been turned for comparison. Read the same
// physical tip the image crop uses, including after a manual half turn.
function comparisonCorner(code: ScanCorner, turned: boolean): ScanCorner {
  const opposite = {tl:"br", tr:"bl", bl:"tr", br:"tl"} as const;
  return turned ? opposite[code] : code;
}

interface TipMeasurements {
  side: ScanFace;
  corners_seen: number;
  dpi: number;
  scale_warning?: string;
}

function tipCoverage(data: TipMeasurements | undefined, saved: number | null, calibrated: boolean): string {
  if (!data) return saved === null ? "Select a corner to enlarge" : `Saved · ${saved} of 4 measured`;
  if (data.scale_warning) return data.scale_warning;
  const dpi = calibrated ? " · " + Math.round(data.dpi) + " dpi" : "";
  const count = data.corners_seen;
  if (saved !== null && saved !== count)
    return `This scan ${count}/4 · Saved result ${saved}/4` + dpi;
  return `This ${data.side} scan · ${count} of 4 measured` + dpi;
}

function cornerCoverage(card: InspectionCard): string {
  const counts: string[] = [];
  for (const side of ["front", "back"] as const) {
    const count = savedTips(card, side);
    if (count !== null) counts.push(count + "/4 " + side);
  }
  return counts.join(" · ") || "Check tips";
}

// A missing back must never send a collector to the front for a back defect.
function scanTarget(card: InspectionCard, area: ConditionArea, preferred: ScanFace) {
  const side = area === "centering" || area === "surface" ? "front" : preferred;
  const available = !!(side === "front" ? card.front_file : card.back_file);
  return {side, available};
}

function inspectionTarget(card: InspectionCard, area: ConditionArea, active: ScanFace) {
  const factor = aiGradingPaused(card) ? null :
    card.grade_review?.explanation?.factors?.find?.(item => item.binding && item.area === area);
  // A near-corner edge check still belongs to Edges. Never open a back-only
  // check on the front, or assume coordinates on a rotated repeat.
  const checks = area === "edges" ? {edge_review: card.edge_review} :
    area === "corners" ? {corner_tip_review: card.corner_tip_review} : {};
  const sides = hasRimChecks(checks) ? rimLocations(checks).sides : [];
  // An unattributed limit can be explored from either face.
  const target = scanTarget(card, area, (sides.length === 1 && sides[0]) || factor?.side || active);
  return {...target, limit: factor?.limit ?? null, limitSide: factor?.side || ""};
}
