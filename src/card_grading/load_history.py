"""Receipts and live progress for one import at a time, including pre-receipt libraries."""

from __future__ import annotations

import json
from decimal import Decimal

from card_grading import activity, catalogue, duplicates, finding_reviews, identity_drafts, loads, scan_backing
from card_grading.app_settings import ApiError


def _artifact_reviews(library, cards):
    """Report a collector's scan flags only for the exact image reviewed.

    No entry means unknown. A false entry means findings were reviewed on
    that face and none were marked as scan artifacts. Never inspect pixels
    or hash the rest of the collection just to open Home.
    """
    folder = library / "finding-reviews"
    if folder.is_symlink() or not folder.is_dir():
        return {}
    try:
        reviewed = {tuple(path.stem.rsplit("-", 2)[:2]) for path in folder.glob("*.json")
                    if not path.is_symlink() and path.is_file()}
    except OSError:
        return {}
    result = {}
    for card in cards:
        cid = card["card_id"]
        for side in ("front", "back"):
            rel = card.get(side + "_file") or ""
            if (cid, side) not in reviewed or not rel.startswith("images/") or card.get("protection"):
                continue
            try:
                path = activity._path(library, rel)
                st = path.stat()
                version = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                digest = identity_drafts._digest(path, version)
                decisions = finding_reviews.load(library, cid, side, digest)["decisions"]
            except (ApiError, OSError, ValueError):
                continue  # A damaged or unavailable review cannot establish a negative.
            if decisions:
                result.setdefault(cid, {})[side] = "scan" in decisions.values()
    return result


def _groups(library, cards):
    # The receipt survives deletion. A later import can never inherit its review or totals.
    query = "SELECT id,created,payload FROM activity WHERE kind='add' ORDER BY seq"
    receipts = catalogue.review_data(library, query) if library is not None else ()
    groups, recorded, earlier = {}, {}, {}
    for event, created, data in receipts:
        receipt = json.loads(data)
        key = receipt.get("load_id") or event
        if not receipt.get("load_id"):
            earlier.update(dict.fromkeys(receipt["ids"], key))
        recorded[key] = (receipt, created, [])
    for card in cards:
        key = card.get("load_id") or earlier.get(card["card_id"]) or loads.legacy_id(card)
        groups.setdefault(key, recorded.get(key, ({}, "", [])))[2].append(card)
    # Deleted loads still follow receipt order if two shares of a box have the same timestamp.
    return {k: v for k, v in groups.items() if k not in recorded} | recorded


def _support(card):
    """Count aligned, confirmed sites. A missing assessment is different from zero supported sites."""
    raw = card.get(scan_backing.COLUMN)
    if not raw or (card.get("grade_review") or {}).get("action") == "verify":
        return None
    sites = set() if raw == "none" else set(raw.split("|"))
    extra = card.get(scan_backing.EXTRA)
    inspect = set() if not extra or extra == "none" else set(extra.split("|"))
    if not (sites | inspect) <= scan_backing.SITES or sites & inspect:
        return None
    for side in ("front", "back"):
        page = scan_backing.read(card, side)
        if not page and any(site.startswith(side + " ") for site in sites | inspect):
            return None
        if page and (page.get("issue") or page.get("paired") is not True):
            return None
    return len(sites)


def _coverage(kept, reviews):
    """Independent filters in receipt order. One card can have more than one kind of evidence."""
    groups = {key: [] for key in ("incomplete", "unknown", "unverified", "inspect", "copies",
                                 "rescan", "protected", "artifacts")}
    backing, reviewed = {}, 0
    for card in kept:
        cid = card["card_id"]
        if card.get("same_as") and not card.get("duplicate"):
            groups["copies"].append(cid)
        if card.get("protection"):
            groups["protected"].append(cid)
            continue
        if cid in reviews:
            reviewed += 1
            if any(reviews[cid].values()):
                groups["artifacts"].append(cid)
        grade = card.get("grade_review") or {}
        tips = [grade.get(side + "_corners") for side in ("front", "back")]
        if any(n is not None and n < 4 for n in tips):
            groups["incomplete"].append(cid)
        if None in tips:
            groups["unknown"].append(cid)
        if not card.get("grading_status") and not card.get("miscut") and grade.get("action") == "rescan":
            groups["rescan"].append(cid)
        if not (card.get(scan_backing.COLUMN) or card.get("front_backing") or card.get("back_backing")):
            continue
        count = _support(card)
        if count is None:
            groups["unverified"].append(cid)
        else:
            backing[cid] = count
        if not card.get("miscut") and grade.get("action") == "inspect" and (count != 8 or card.get("needs_look")):
            groups["inspect"].append(cid)
    return groups | {"backing": backing, "reviewed": reviewed}


def history(library, cards, identities, waiting, *, groups=None) -> list[dict]:
    """Derive progress from current evidence, so another device, Undo or a relink updates the receipt."""
    needs_id = {item["card_id"] for item in identities["items"]}
    stages = {step: {row["card_id"] for row in rows} for step, rows in waiting.items()}
    reviews = _artifact_reviews(library, cards)
    result = []
    if groups is None:
        groups = _groups(library, cards)
    views = {card["card_id"]: card for card in cards}
    for key, (receipt, created, rows) in groups.items():
        group = sorted((views[row["card_id"]] for row in rows),
                       key=lambda c: c["load_place"] or c.get("receipt_order", 0))
        first = group[0] if group else {}
        kept = [c for c in group if duplicates.original(c)]
        ids = [c["card_id"] for c in group]
        added = len(kept)
        seen = max(len(receipt.get("ids", [])), len(ids))
        value = sum((Decimal(c["worth"]) for c in kept if c["worth"]), Decimal(0))
        result.append({
            "id": key, "batch": receipt.get("batch") or first.get("batch") or "",
            "scanned_at": receipt.get("scanned_at") or first.get("scanned_at") or created,
            "first_card_id": (receipt.get("ids") or ids or [""])[0], "coverage": _coverage(kept, reviews),
            "card_ids": ids, "captured": seen, "added": added, "removed": seen - len(ids),
            "linked": sum(c.get("duplicate") == duplicates.RESCAN for c in group),
            "matches": sum(duplicates.pending(c) for c in group),
            "artifact_reviews": {cid: reviews[cid] for cid in ids if cid in reviews},
            "identified": sum(c["card_id"] not in needs_id for c in kept),
            "measured": sum(bool(c.get("corners_seen") or c.get("scan_grade")) for c in kept),
            "graded": sum(bool(c.get("ai_grade")) for c in kept),
            "priced": sum(bool(c["worth"]) for c in kept), "value": f"{value:.2f}",
            "aside": sum(bool(c["set_aside"]) and c.get("kept_apart") != "yes" for c in kept),
            "waiting": {step: len(group_ids.intersection(ids)) for step, group_ids in stages.items()},
        })
    # Preserve insertion order for two imports in the same second, newest first.
    return sorted(reversed(result), key=lambda load: load["scanned_at"], reverse=True)
