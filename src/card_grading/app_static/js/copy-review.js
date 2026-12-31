function linkedCardIds(card) {
  const start = typeof card === "string" ? card : card?.card_id;
  const ids = new Set();
  if (!start) return ids;
  ids.add(start);
  if (card && typeof card === "object" && card.duplicate === "rescan" && card.same_as) ids.add(card.same_as);
  const cards = state.cards || [];
  let grew = true;
  while (grew) {
    grew = false;
    for (const row of cards) {
      if (row?.duplicate !== "rescan" || !row.card_id || !row.same_as) continue;
      if (ids.has(row.card_id) && !ids.has(row.same_as)) { ids.add(row.same_as); grew = true; }
      else if (ids.has(row.same_as) && !ids.has(row.card_id)) { ids.add(row.card_id); grew = true; }
    }
  }
  return ids;
}
function sharedScanEntries(card) {
  const ids = linkedCardIds(card);
  if (!ids.size) return [];
  const entries = [];
  const record = (source, cid, item) => {
    if (!item || !ids.has(cid) || !sharedScan(item)) return;
    entries.push([source, cid, item.shared_image === true, String(item.shared_image),
      item.shared_faces || "", item.version || "", item.page_dispute === true]);
  };
  const cards = centerCards();
  for (const cid of ids) record("card", cid, cards.get(cid));
  if (card && typeof card === "object" && cards.get(card.card_id) !== card) record("card", card.card_id, card);
  for (const item of state.home?.inbox?.items || []) record("inbox", item?.card_id, item);
  for (const item of identityQueue().items || []) record("identity", item?.card_id, item);
  const step = state.home?.cleanup?.current;
  if (step?.scan) record("cleanup", step.card_id, step.scan);
  if (entries.length > 1) entries.sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
  return entries;
}
function hasSharedScan(card) {
  return sharedScanEntries(card).length > 0;
}
function sharedScanNotice(card) {
  const entries = sharedScanEntries(card);
  if (!entries.length) return "";
  return entries.some(entry => entry[6]) ?
    "An original image may belong to more than one pair. Check both faces and restore the correct originals." :
    "These scans share a file. Keep them separate and check the images in Scan repair.";
}
