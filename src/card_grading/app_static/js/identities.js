const sharedScan = item => !!item.shared_faces || (item.shared_image !== undefined && item.shared_image !== false) ||
  (item.page_dispute !== undefined && item.page_dispute !== false);

function currentIdentity(data, item = identityItems().find(i => i.card_id === idReview.card)) {
  return identityDialog.open && data.card_id === idReview.card && typeof data.version === "string" &&
    data.version.trim() && item?.version === data.version &&
    (data.check_pair === undefined || typeof data.check_pair === "boolean") &&
    (item.check_pair === undefined || typeof item.check_pair === "boolean") &&
    !!item.check_pair === !!data.check_pair &&
    (data.shared_image === undefined || typeof data.shared_image === "boolean") &&
    (item.shared_image === undefined || typeof item.shared_image === "boolean") &&
    (data.page_dispute === undefined || typeof data.page_dispute === "boolean") &&
    (item.page_dispute === undefined || typeof item.page_dispute === "boolean") &&
    !!item.page_dispute === !!data.page_dispute &&
    (data.shared_faces === undefined || typeof data.shared_faces === "string") &&
    (item.shared_faces === undefined || typeof item.shared_faces === "string") &&
    (data.pair_hint === undefined || typeof data.pair_hint === "string") &&
    (item.pair_hint === undefined || typeof item.pair_hint === "string") &&
    (item.shared_faces === undefined || (data.shared_faces || "") === item.shared_faces) &&
    (data.pair_hint === undefined || data.pair_hint === (item.pair_hint || "")) &&
    (!sharedScan(item) || item.pair_hint === undefined || (data.pair_hint ?? data.warning) === item.pair_hint) &&
    sharedScan(item) === sharedScan(data) &&
    (!idReview.notice || identityNotice(item) === idReview.notice) &&
    idReview.source && identitySource(centerCards().get(data.card_id)) === idReview.source;
}
