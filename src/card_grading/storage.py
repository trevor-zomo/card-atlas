"""Physical order, finding a copy and walking a pull list. Never repurpose scan coordinates."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable
from functools import lru_cache
from http import HTTPStatus

from card_grading import activity, copy_positions, duplicates
from card_grading.app_settings import ApiError, _safe_card_id, read_catalogue

FIELDS = ("box", "row", "divider", "binder", "page", "slot")
COLUMNS = tuple("storage_" + name for name in FIELDS)
CHANGED = "This copy or its pull status changed. Refresh before moving it."


def describe(row: dict) -> dict:
    fields = {name: row.get("storage_" + name) or "" for name in FIELDS}
    custom = any(fields.values())
    if not custom:
        fields["box"] = row.get("batch") or "Unassigned"
        fields["slot"] = str(row.get("position") or "")
    binder = fields["binder"]
    name = binder or fields["box"]
    container = ("binder:" if binder else "box:") + name
    parts = [("Binder " if binder else "") + name]
    for key in ("row", "divider", "page", "slot"):
        if fields[key]:
            label = "Position" if key == "slot" and not custom else key.capitalize()
            parts.append(f"{label} {fields[key]}")
    return fields | {"custom": custom, "container": container, "title": " · ".join(parts)}


def _natural(text):
    return _sort_key(str(text))


@lru_cache(maxsize=4096)
def _sort_key(text: str):
    return tuple((1, len(t.lstrip("0")), t.lstrip("0")) if t.isdigit() else (0, t.casefold())
                 for t in re.split(r"(\d+)", text))


def _order(card):
    loc = card["location"]
    return (_natural(loc["container"]), loc["container"], _natural(loc["row"]), _natural(loc["divider"]),
            _natural(loc["page"]), not loc["slot"], _natural(loc["slot"]),
            _natural(card.get("batch")), _natural(card.get("position")), card["card_id"])


def _clean(options) -> dict:
    loc = options.get("location")
    if options.get("reset") is True and not loc:
        return dict.fromkeys(FIELDS, "")
    if not isinstance(loc, dict) or not loc or set(loc) - set(FIELDS):
        raise ApiError("Enter a box or binder and an optional position.")
    result = {}
    for key in FIELDS:
        raw = loc.get(key, "")
        if not isinstance(raw, str) or len(raw) > 60 or any(not c.isprintable() for c in raw):
            raise ApiError("Use up to 60 characters on one line for each location.")
        value = raw.strip()
        if value and key in ("page", "slot"):
            if not re.fullmatch("[0-9]{1,7}", value) or not int(value):
                raise ApiError("Use a positive whole number for each page and slot.")
            value = str(int(value))
        result[key] = value
    if bool(result["box"]) == bool(result["binder"]):
        raise ApiError("Choose one box or one binder.")
    if (result["box"] and result["page"]) or (result["binder"] and (result["row"] or result["divider"])):
        raise ApiError("Rows and dividers belong to boxes. Pages belong to binders.")
    return result


def move(app, options: dict) -> dict:
    ids = options.get("card_ids")
    if not isinstance(ids, list) or not ids:
        raise ApiError("Select the physical cards to move.")
    loc = _clean(options)
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        app._check_selection(rows, ids, options)
        copy_positions.check_change(app.library, rows, set(ids))
        originals = {r["card_id"]: r for r in rows if duplicates.original(r)}
        if not all(cid in originals for cid in ids):
            raise ApiError("Move the original copy after resolving any matches.", HTTPStatus.CONFLICT)
        if loc["slot"] and int(loc["slot"]) + len(ids) - 1 > 9999999:
            raise ApiError("Choose a smaller starting slot.")
        changed = 0
        for index, cid in enumerate(ids):
            row = originals[cid]
            dest = loc | {"slot": str(int(loc["slot"]) + index)} if loc["slot"] else loc
            update = {"storage_" + key: value for key, value in dest.items()}
            if any((row.get(k) or "") != v for k, v in update.items()):
                row.update(update)
                changed += 1
        if not changed:
            return {"changed": 0, "activity_id": ""}
        title = "Moved card" if changed == 1 else f"Moved {changed} cards"
        if options.get("reset") is True:
            title = "Restored original storage"
        event = activity.commit(app.library, title, (columns, rows), kind="move", focus=ids[0])
        return {"changed": changed, "activity_id": event}


def _best_copies(cards, blocked):
    groups = defaultdict(list)
    for card in cards:
        if card.get("card_code"):
            groups[card["card_code"]].append(card)
    result = []
    for group in groups.values():
        if len(group) < 2 or any(c.get("same_as") and not c.get("duplicate") for c in group):
            continue
        # The best observed limit is a reason to compare. It cannot predict the final grade.
        measured = {c["card_id"]: c["grade_review"]["ceiling"] for c in group
                    if c["card_id"] not in blocked and c["grade_review"]["ceiling"] is not None
                    and not c["grade_review"]["conflict"] and not c["grade_review"].get("ai_paused")}
        limit = max(measured.values()) if len(measured) >= 2 else None
        result.append({"card_ids": [c["card_id"] for c in group], "measured": len(measured),
                       "leaders": [cid for cid, value in measured.items() if value == limit], "limit": limit})
    return result


def _version(record, kinds):
    return hashlib.sha256(json.dumps([record, kinds], sort_keys=True).encode()).hexdigest()[:24]


def _pull(card, record, review, rescan):
    if card.get("grading_status") == "submitted":   # it is at PSA, not in its box
        return None
    cid = card["card_id"]
    if record.get("stamp") != card.get("scanned_at"):
        record = {}
    kinds = []
    if review:
        kinds.append("review")
    if card["set_aside"] and card.get("kept_apart") != "yes":
        kinds.append("aside")
    if rescan:
        kinds.append("rescan")
    if card.get("triage") == "submit":
        kinds.append("submit")
    if record.get("personal"):
        kinds.append("personal")
    if record.get("pulled"):
        state = "pulled"
    elif not kinds:
        return None
    elif set(kinds) <= set(record.get("returned_for", [])):
        state = "returned"
    else:
        state = "waiting"
    return {"card_id": cid, "kinds": kinds, "state": state, "version": _version(record, kinds)}


def view(cards, inbox, rescans, records) -> dict:
    checks = {item["card_id"] for item in inbox["items"]}
    captures = {item["card_id"] for item in rescans if item["kind"] == "capture"}
    kept = sorted((c for c in cards if duplicates.original(c)), key=_order)
    containers, pulls = {}, []
    for card in kept:
        cid = card["card_id"]
        loc = card["location"]
        container = containers.setdefault(loc["container"], {
            "id": loc["container"], "name": loc["binder"] or loc["box"],
            "kind": "binder" if loc["binder"] else "box", "card_ids": []})
        container["card_ids"].append(cid)
        if item := _pull(card, records.get(cid, {}), cid in checks, cid in captures):
            pulls.append(item)
    return {"containers": list(containers.values()), "pulls": pulls, "copies": _best_copies(kept, checks)}


def queued_again(ids) -> Callable:
    """Goes with a change that puts cards on the PSA queue, for ``activity.commit``.

    A card that was pulled and put back the last time that it was on the queue is to be pulled once more.
    """
    from card_grading import measurement_review

    def reopen(db):
        for cid, raw in db.execute("SELECT card_id, record FROM rescan_queue").fetchall():
            record = json.loads(raw)
            if cid in ids and "submit" in record.get("returned_for", []):
                record["returned_for"].remove("submit")
                measurement_review.save_record(db, cid, record)
    return reopen


def mark(app, options: dict) -> dict:
    """Version the pull separately from catalogue fields because either can change remotely."""
    # Measurement review also uses the card view, which needs storage.describe at import time.
    from card_grading import measurement_review

    cid, action = _safe_card_id(options.get("card_id")), options.get("action")
    if action not in ("add", "remove", "pull", "return", "reset"):
        raise ApiError("Choose a pull list action.")
    kinds = options.get("kinds", [])
    if not isinstance(kinds, list) or not all(k in ("review", "aside", "rescan", "submit", "personal") for k in kinds):
        raise ApiError("Refresh the pull list.")
    with app.lock:
        _, rows = read_catalogue(app.library)
        app._check_selection(rows, [cid], options)
        row = next(r for r in rows if r["card_id"] == cid)
        if not duplicates.original(row):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        record = measurement_review.queue_records(app.library).get(cid, {})
        if record.get("stamp") != row.get("scanned_at"):
            record = {}
        if options.get("version") != _version(record, kinds):
            # Adding a previously unlisted card needs no prior pull. Do not overwrite a concurrent pull.
            if (action != "add" or kinds or options.get("version") or record.get("pulled")
                    or record.get("personal")):
                raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        if (action == "return" and not record.get("pulled")) or (action == "remove" and not record.get("personal")):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        record["stamp"] = row.get("scanned_at")
        if action in ("add", "remove"):
            record["personal"] = action == "add"
            record.pop("returned_for", None)
        else:
            record.update(pulled=action == "pull", pulled_revision=row.get("measurement_revision") or "",
                          returned_for=kinds if action == "return" else [])
        title = {"add": "Added to pull list", "remove": "Removed from pull list", "pull": "Pulled card",
                 "return": "Returned card to storage", "reset": "Reopened pull"}[action]
        event = activity.commit(app.library, title, subjects=[cid], kind="pull",
                                review=lambda db: measurement_review.save_record(db, cid, record))
        return {"card_id": cid, "activity_id": event}
