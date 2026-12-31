const gain = (card: CardView) => supportedGain(card, false);
const meetsTarget = (value: number | null) => value !== null && value >= (state.settings?.min_gain ?? 0);
function adviceSupported(card: CardView, higher = false) {
  if (productConflict(card)) return false;
  if (card.own_grade) return true;
  const model = modelQuote(card);
  return model?.current === true && (higher ? !meetsTarget(gain(card)) : model.net != null && model.net > 0 && meetsTarget(model.net / 100));
}
const worthGrading = (card: CardView) => !card.grading_status && !!card.worth_grading && meetsTarget(gain(card)) && adviceSupported(card);
const gain10 = (card: CardView) => supportedGain(card, true);
const longShot = (card: CardView) => !!card.long_shot && meetsTarget(gain10(card)) && adviceSupported(card, true);
const isUnread = (card: CardView) => !!card.unread;
const needsLook = (card: CardView) => !!card.needs_look;
const needsAttention = (card: CardView) => needsLook(card) || undecided(card);
const toSetAside = (card: CardView) => !!card.set_aside && card.kept_apart !== "yes" && !isRescan(card);
// Keep the physical pull and handling instructions. Older notices can contain stale price advice.
function setAsideReason(card: CardView) {
  const uncertain = priceUnconfirmed(card);
  const current = gain(card), changed = current !== null && current !== amount(card.grading_gain);
  if (!uncertain && current !== null && !changed && adviceSupported(card)) return card.set_aside;
  const reasons = (card.set_aside || "").split("; ").filter(text =>
    !/^(?:could be )?worth grading:/i.test(text) &&
    !((uncertain || changed) && /^(?:sells for about|a variation of this card sells for) \$/i.test(text)));
  return reasons.join("; ") || (uncertain ? "Verify the guide match first." : "Check the grade and scan evidence.");
}
const unverifiedStack = "Stack position unverified";
const place = (card: CardView) => card.load_place ? `card ${card.load_place} of ${card.load_size}` : "";
const estimate = (card: CardView) => "≤" + card.scan_grade;
// how many of the front's four corners a scan showed; nothing for a card that was not measured
const cornersSeen = (card: CardView) => card.corners_seen === "" || card.corners_seen == null ? "" : `${card.corners_seen} of 4 front corners seen`;
// why a card has no grade from its scan, in a few words
const notMeasured = (card: CardView) => !card.centering_worst && !card.condition_note ? "not measured yet"
  : [!card.centering_worst && "the centring of the front could not be measured", card.condition_note].filter(Boolean).join("; ");
const allows = (grade: string | number) => Number(grade) >= 10 ? "a 10" : "a PSA " + grade;
const scanLimits = (card: CardView) => [card.centring_grade && Number(card.centring_grade) < 10 && `centring ${card.centering_worst}/${100 - Number(card.centering_worst)}`,
  card.condition_note].filter(Boolean).join("; ") || "nothing found on the scan";
const WELL_KNOWN = "well-known player: check what this card sells for";
const watched = (card: CardView) => (card.alert || "").split("; ").filter(reason => reason && (reason !== WELL_KNOWN || !card.price_product)).join("; ");

// the graded price that says most about a card without an ungraded one: the grade it is judged by, else its long shot
function gradedPrice(card: CardView) {
  for (const higher of [false, true]) {
    const grade = quotedGrade(card, higher);
    const quote = grade && (card.ladder || []).find(r => Number(r.grade) === grade &&
      r.mark === (higher ? "long" : "judged") && amount(r.price) === priceAt(card, grade));
    if (quote) return quote;
  }
  return null;
}
const triageLabels: Record<string, string> = {evaluate:"Evaluate", submit:"PSA queue", pass:"Pass"};
const triageLabel = (val: string) => triageLabels[val] || "";
// the cards to scan once more for a closer look: the server says which, and why (closer_look in app.py)
const closerLook = (card: CardView) => !!card.closer_look;
// what grading the card could earn: as it is judged when that is enough, else as its long shot
const couldEarn = (card: CardView) => worthGrading(card) ? gain(card) : gain10(card);
function expectedNet(card: CardView) {
  const raw = rawQuote(card), ev = card.ai_ev;
  if (!raw || card.grading_status) return null;
  if (card.own_grade || (!ev && !Object.keys(card.ai_prob_map || {}).length)) return gain(card);
  if (!quotedGrade(card)) return null;
  const model = modelQuote(card);
  return model?.complete && model.gain != null ? model.gain / 100 : null;
}
const hasAIGrade = (card: CardView) => !!card.ai_grade && !aiGradingPaused(card);
const canBatchAIGrade = (card?: CardView) => !!card?.front_file && !isRescan(card) && !aiGradingPaused(card);
const primaryGrade = (card: CardView) => Number(card.own_grade || (!aiGradingPaused(card) && (card.ai_grade || card.scan_grade)) || 0);
const loadOf = (card: CardView) => card.batch + "|" + (card.load_id || card.scanned_at || "");
const scannedAt = (card: Pick<CardView, "scanned_at">) => (card.scanned_at || "").slice(0, 10) === new Date().toLocaleDateString("sv")
  ? "today " + (card.scanned_at || "").slice(11, 16)
  : (card.scanned_at || "").slice(0, 16).replace("T", " ");

// for the order "gain from grading": the cards that are worth grading first, then the long shots, then the rest
const gainTier = (card: CardView) => worthGrading(card) ? 3 : longShot(card) ? 2 : (gain(card) !== null || gain10(card) !== null) ? 1 : 0;
const gainScore = (card: CardView) => (worthGrading(card) ? gain(card) : longShot(card) ? gain10(card) : gain(card) ?? gain10(card)) ?? -1e9;

const FILTER_TESTS: Record<string, (card: CardView) => boolean> = {
  aside: toSetAside,
  submit: card => card.triage === "submit",
  submitted: card => card.grading_status === "submitted",
  returned: card => card.grading_status === "returned" && !disputedReturn(card),
  closer: closerLook,
  evaluate: card => card.triage === "evaluate",
  pass: card => card.triage === "pass",
  attention: needsAttention,
  review: needsLook,
  unread: isUnread,
  unidentified: card => !card.card_code,
  missingback: card => !card.back_file,
  alert: card => !!watched(card),
  ungraded: card => !card.own_grade,
  graded: card => !!card.own_grade,
  novalue: card => !card.value,
  kept: card => card.kept_apart === "yes",
  undecided,
  rescans: isRescan,
  top: card => primaryGrade(card) >= 9,
  aigraded: hasAIGrade,
  unaigraded: card => !isRescan(card) && !aiGradingPaused(card) && !card.ai_grade,
  protected: card => !!card.protection,
  lowconfidence: card => card.grade_review?.level === "low",
  edgechanges: card => card.grade_review?.edge_status === "sensitive",
  gradeconflict: card => !!card.grade_review?.conflict,
  rescanadvised: card => card.grade_review?.action === "rescan",
  notmeasured: card => !card.protection && !card.scan_grade,
  worth: worthGrading,
  longshot: longShot,
  priced: hasPrices
};
