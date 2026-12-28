// Display the saved evidence as supplied. Individual scan findings can differ
// from a result that used multiple passes.
type ScanFace = "front" | "back";
type ScanCorner = "tl" | "tr" | "bl" | "br";
type ConditionArea = "centering" | "corners" | "edges" | "surface" | "findings";

interface InspectionCard {
  front_file: string;
  back_file: string;
  miscut?: string;
  protection?: string;
  grade_review?: {
    action: string;
    front_corners: number | null;
    back_corners: number | null;
    explanation?: {
      factors: readonly {
        area: ConditionArea; side: ScanFace | ""; corner?: ScanCorner; binding: boolean; limit: number | null;
      }[];
    };
  };
}

function limitingTip(card: InspectionCard) {
  if (card.protection || card.miscut || card.grade_review?.action === "verify") return null;
  const factor = card.grade_review?.explanation?.factors.find(f => f.binding && f.area === "corners");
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
}

function tipCoverage(data: TipMeasurements | undefined, saved: number | null, calibrated: boolean): string {
  if (!data) return saved === null ? "Select a corner to enlarge" : `Saved · ${saved} of 4 measured`;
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
  const factor = card.miscut || card.grade_review?.action === "verify" ? null :
    card.grade_review?.explanation?.factors.find(item => item.binding && item.area === area);
  // An unattributed limit can be explored from either face.
  const target = scanTarget(card, area, factor?.side || active);
  return {...target, limit: factor?.limit ?? null, limitSide: factor?.side || ""};
}
