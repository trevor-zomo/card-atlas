// The displayed objects can be edited optimistically. Reconstruct deltas only
// from the exact, immutable wire records that accompanied the server token.
type CardBaseline = {library: string; source: string; token: string; rows: Map<string, string>};
interface LibraryResponse {
  library: string;
  home?: {source?: {key?: string}};
  cards?: CardView[];
  cards_token?: string;
  cards_delta?: {base: string; order: string[]; changed: CardView[]};
}

let cardBaseline: CardBaseline | null = null;
function expandCards(response: LibraryResponse, previous: CardBaseline | null): CardBaseline | null {
  const token = response.cards_token, delta = response.cards_delta;
  const invalid = (): never => { throw new Error("Library changes are incomplete. Refresh to load all cards."); };
  // Earlier servers send a complete array without a token. An incomplete
  // reply must never silently replace the current collection with an empty one.
  if (token === undefined && delta === undefined) return Array.isArray(response.cards) ? null : invalid();
  const source = response.home?.source?.key;
  if (!source || !response.library || typeof token !== "string" || !/^v1-[a-f0-9]{64}$/.test(token)) return invalid();
  if (delta !== undefined && (!delta || !previous || response.cards !== undefined ||
      delta.base !== previous.token || source !== previous.source || response.library !== previous.library ||
      !Array.isArray(delta.order))) return invalid();
  const supplied = delta ? delta.changed : response.cards;
  if (!Array.isArray(supplied)) return invalid();
  const changed = new Map<string, string>();
  for (const card of supplied) {
    if (!card || typeof card.card_id !== "string" || !card.card_id || changed.has(card.card_id)) return invalid();
    changed.set(card.card_id, JSON.stringify(card));
  }
  if (!delta) return {library: response.library, source, token, rows: changed};
  const rows = new Map<string, string>();
  const cards: CardView[] = [];
  for (const id of delta.order) {
    const record = changed.get(id) ?? previous?.rows.get(id);
    if (typeof id !== "string" || !record || rows.has(id)) return invalid();
    changed.delete(id);
    rows.set(id, record);
    cards.push(JSON.parse(record));
  }
  if (changed.size) return invalid();
  response.cards = cards;
  return {library: response.library, source, token, rows};
}
