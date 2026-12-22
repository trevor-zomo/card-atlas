// Display the saved evidence as supplied. Individual scan findings can differ
// from a result that used multiple passes.
type ScanFace = "front" | "back";
type ConditionArea = "centering" | "corners" | "edges" | "surface" | "findings";

interface InspectionCard {
  front_file: string;
  back_file: string;
  miscut?: string;
  grade_review?: {
    action: string;
    front_corners: number | null;
    back_corners: number | null;
    explanation?: {
      factors: readonly {area: ConditionArea; side: ScanFace | ""; binding: boolean; limit: number | null}[];
    };
  };
}

function canShowStage(card: InspectionCard, mode: string): boolean {
  if (mode === "centering") return !!card.front_file && !card.miscut;
  return !!(card.front_file || card.back_file);
}

function savedTips(card: InspectionCard, side: ScanFace): number | null {
  return card.grade_review?.[side === "front" ? "front_corners" : "back_corners"] ?? null;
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
