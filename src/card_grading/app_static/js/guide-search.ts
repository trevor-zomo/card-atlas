// Used by the background worker and the identical local fallback.
interface GuideLabel { year: string; brand: string }
interface GuideCard { number: string; player: string; [field: string]: string | undefined }
interface GuideSet extends GuideLabel { cards: GuideCard[] }
type GuideResult = {index: true; rows: GuideSet[]} | {index: false; rows: {set: GuideSet; card: GuideCard}[]};

// The catalogue keeps names, makers and teams in capitals.
const nice = (text: unknown): string => String(text || "").toLowerCase()
  .replace(/(^|[\s\-\/.(&'])([a-z])/g, (all, before, letter) => before + letter.toUpperCase())
  .replace(/\bMc([a-z])/g, (all, letter) => "Mc" + letter.toUpperCase())
  .replace(/'S\b/g, "'s")
  .replace(/\b(Ii|Iii|Iv|Mvp|Rbi|Era|Tcg|Psa|Usa)\b/g, word => word.toUpperCase());

// Use the inventory's canonical maker and number rules in Home, Sets and Cards.
const makerKey = (value: string): string => (value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
const numberKey = (value: unknown): string => String(value || "").trim().replace(/^#+/, "").toUpperCase();
function setTitle(set: GuideLabel): string {
  const label = nice(set.brand)
    .replace(/\b(Nba|Nhl|Nfl|Mlb|Usfl|Ud|Sp|Spx\d+)\b/g, word => word.toUpperCase())
    .replace(/\bSpx\b/g, "SPx").replace(/\bSkybox\b/g, "SkyBox").replace("Be A Player", "Be a Player");
  return (set.year + " " + label).trim();
}

// The guide includes sets with no holdings. Never add these to the collection totals.
function guideTitle(set: GuideLabel): string {
  const season = / (BASKETBALL|HOCKEY)$/i.test(set.brand) && /^\d{4}$/.test(set.year);
  const year = season ? set.year + "–" + String(Number(set.year) + 1).slice(-2) : set.year;
  const sport = / (BASEBALL|BASKETBALL|FOOTBALL|HOCKEY)$/i.test(set.brand) ? "" : " Baseball";
  return setTitle({...set, year}) + sport;
}

function guideTerm(set: GuideLabel, word: string): string {
  if (["fleerupdate", "collectorschoiceupdate"].includes(makerKey(set.brand)) && /^#?u-?\d{1,3}$/.test(word))
    return word.replace(/^#?u-?/, "#u-");
  if (set.year !== "1981" || !["toppsbasketball", "toppshockey"].includes(makerKey(set.brand))) return word;
  const match = word.replaceAll("-", "").replace("mw", "m").match(/^#?(?:([emw])(\d{2,3})|(\d{2,3})([emw]))$/);
  if (!match) return word;
  const region = match[1] || match[4], number = Number(match[2] || match[3]);
  return number >= 67 && number <= (region === "m" ? 110 : 132) ? "#" + region + number : word;
}

function guideNumbers(cards: GuideCard[], number: string): GuideCard[] {
  // A checklist can file two printed #57s as 57A and 57B.
  // Never make an exact number expand into an unrelated parallel or region.
  const exact: GuideCard[] = [], shared: GuideCard[] = [];
  const numeric = /^\d+$/.test(number);
  const a = number + "A", b = number + "B", c = number + "C";
  for (const card of cards) {
    const key = numberKey(card.number);
    if (key === number) exact.push(card);
    else if (numeric && (key === a || key === b || key === c)) shared.push(card);
  }
  if (exact.length || shared.length < 2) return exact;
  const keys = new Set(shared.map(card => numberKey(card.number)));
  return keys.has(a) && keys.has(b) ? shared : [];
}

function browseGuide(sets: GuideSet[], search: string, selected: GuideSet | null = null): GuideResult {
  const words = search.toLowerCase().split(/\s+/).filter(word => word && word !== "#");
  if (!selected && !words.length && sets.length) return {index:true, rows:sets};
  const needsTitle = !selected && words.some(word => !word.startsWith("#"));
  const groups = (selected ? [selected] : sets).map(set => {
    const key = needsTitle ? makerKey(guideTitle(set)) + (makerKey(set.brand).startsWith("opeechee") ? "opc" : "") : "";
    const terms = words.filter(word => !needsTitle || word.startsWith("#") || !key.includes(makerKey(word)))
      .map(word => guideTerm(set, word));
    return {set, terms};
  });
  // A year, sport or maker opens the set index. A player or printed number searches across it.
  const index = groups.filter(group => !group.terms.length);
  if (!selected && index.length) return {index:true, rows:index.map(group => group.set)};
  const rows = [];
  for (const {set, terms} of groups) {
    const numbers = new Set(terms.filter(word => word.startsWith("#")).map(numberKey));
    if (numbers.size > 1) continue;
    const names = terms.filter(word => !word.startsWith("#"));
    const cards = numbers.size ? guideNumbers(set.cards, [...numbers][0]!) : set.cards;
    for (const card of cards) {
      const title = names.length ? (card.number + " " + card.player).toLowerCase() : "";
      if (names.every(word => title.includes(word))) rows.push({set, card});
    }
  }
  return {index:false, rows};
}

type GuideHeader = GuideLabel & {id: number; count: number};
type GuidePage = {index: true; rows: GuideHeader[]; total: number} |
  {index: false; rows: {set: GuideLabel; card: GuideCard}[]; total: number};
type GuideQuery = {query: string; selected: number | null; offset: number};
type GuideRequest = GuideQuery & {id: number; data?: Blob};
type GuideResponse = {id: number; page: GuidePage} | {id: number; error: string};

class GuideSearch {
  private last: {query: string; selected: number | null; result: GuideResult} | null = null;
  private readonly positions: Map<GuideSet, number>;
  constructor(private readonly sets: GuideSet[]) {
    if (!Array.isArray(sets) || sets.some(s => !s || !Array.isArray(s.cards))) {
      throw new Error("Could not read the checklists.");
    }
    this.positions = new Map(sets.map((set, index) => [set, index]));
  }

  static async parse(data: Blob): Promise<GuideSearch> {
    const decoded = JSON.parse(await data.text());
    return new GuideSearch(decoded?.sets);
  }

  // Keep the full matching records here. Send only labels and the visible page,
  // without copying a containing set's entire checklist for each search result.
  page({query, selected, offset}: GuideQuery): GuidePage {
    const scope = selected === null ? null : this.sets[selected];
    if (scope === undefined) throw new Error("Choose the checklist again.");
    const previous = this.last;
    const result = previous?.query === query && previous.selected === selected
      ? previous.result : browseGuide(this.sets, query, scope);
    this.last = {query, selected, result};
    if (result.index === true) {
      const rows = result.rows.map(set => ({
        id:this.positions.get(set)!, year:set.year, brand:set.brand, count:set.cards.length
      }));
      return {index:true, rows, total:rows.reduce((sum, set) => sum + set.count, 0)};
    }
    const rows = result.rows.slice(offset, offset + 80).map(({set, card}) =>
      ({set:{year:set.year, brand:set.brand}, card}));
    return {index:false, rows, total:result.rows.length};
  }
}
