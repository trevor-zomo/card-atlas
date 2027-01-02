// Recovery is a file import. Keep a submitted load read-only here, even if
// the reply is lost. Never persist previews, selections or operator consent.
const pilotAdditions = new Map<string, {note: string; published?: boolean}>();
const pilotLoadKey = (item: SavedScan) => JSON.stringify([state.home.source.key, state.library, item.review_load_id]);
const pilotRevision = (value: unknown): value is string => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
const loosePilot = (data: {protected?: boolean}) => data.protected === undefined || data.protected === false;
const pilotEvidence = (data: PilotEvidence) => validEnvelope(data) && data.review_only === true && loosePilot(data) &&
  data.issue === undefined && data.recovery_issue === undefined && (data.version === undefined || data.version === 1) &&
  (data.library_key === undefined || data.library_key === state.home?.source?.key);

// Only the first interrupted position may have a fragment or a single
// surviving channel. A later page must never slide into an earlier gap.
function comparablePositions({item, report}: PositionCheck) {
  if (!loosePilot(item) || !pilotEvidence(report) || !matchesPositions(report, item) || report.unassigned ||
      report.verified_prefix < 1 || report.verified_prefix >= report.expected_positions ||
      report.verified_positions.length !== report.verified_prefix ||
      (report.source_revision !== undefined && !pilotRevision(report.source_revision))) return;
  const statuses: ("pair" | "missing" | "partial")[] = [];
  for (const {position, pages} of report.positions) {
    if (position <= report.verified_prefix) statuses.push("pair");
    else if (pages.every(p => p.status === "missing")) statuses.push("missing");
    else if (position === report.verified_prefix + 1 && pages.every(p => ["blocked","partial","missing"].includes(p.status)) &&
             !pages.every(p => p.status === "blocked")) statuses.push("partial");
    else return;
  }
  return statuses;
}

function matchesComparison(data: PilotComparison, report: PositionReport, statuses: string[]) {
  if (!pilotEvidence(data) || data.name !== report.name || data.load_id !== report.load_id ||
      data.expected_positions !== statuses.length || (data.unassigned !== undefined && data.unassigned !== 0)) return false;
  if (data.published === true) {
    const ids = data.card_ids;
    return data.positions === undefined && data.complete_positions === report.verified_prefix &&
      Array.isArray(ids) && ids.length === data.complete_positions && new Set(ids).size === ids.length &&
      ids.every(id => typeof id === "string" && id.trim());
  }
  return data.published === false && data.card_ids === undefined && data.complete_positions === undefined &&
    pilotRevision(data.source_revision) && (!report.source_revision || data.source_revision === report.source_revision) &&
    Array.isArray(data.positions) && data.positions.length === statuses.length &&
    data.positions.every((entry, i) => entry?.position === i + 1 && entry.status === statuses[i] &&
      Array.isArray(entry.pages) && entry.pages.length === (entry.status === "pair" ? 2 : 0) &&
      entry.pages.every((side, j) => side?.page === i * 2 + j + 1 && typeof side.preview === "string" &&
        /^data:image\/jpeg;base64,[A-Za-z0-9+/]+={0,2}$/.test(side.preview)));
}

function comparisonAction(check: PositionCheck) {
  if (!comparablePositions(check) || check.pending === "recover") return;
  return h("button", {type:"button", className:"pilot-compare", disabled:!!check.pending,
    onclick:() => enterFeature("comparison", () => comparePilot(check))}, check.pending ? "Checking saved images…" :
    pilotAdditions.has(pilotLoadKey(check.item)) ? "Check addition" : "Compare cards");
}
