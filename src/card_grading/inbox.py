"""One next action per physical copy, shared by Home and each import.

A postponed check follows the evidence that was shown. Identifications reuse
the existing Later decision. Nothing here accepts an identity or links a scan.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from http import HTTPStatus

from card_grading import (
    activity,
    catalogue,
    dashboard,
    duplicates,
    identity_review,
    load_history,
    measurement_review,
    repairs,
)
from card_grading.app_settings import ApiError, _safe_card_id, read_catalogue

ORDER = ("pair", "match", "quality", "identity", "duplicate", "rescan", "suggested", "waiting", "missing")
CHANGED = "The review changed on another screen. Refresh and check the current card."


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:24]


def _task(row, identity, check, record):
    if duplicates.pending(row):
        return "match", "Compare this rescan with the original before combining measurements."
    if not duplicates.original(row):
        return None
    if check.get("kind") in ("pair", "quality"):
        return check["kind"], check["reason"]
    if identity:
        return {
            "waiting": ("waiting", "Read this card or add the printed details."),
            "suggested": ("suggested", "Check the suggested identity against the scans."),
        }.get(identity["status"], ("identity", "Check the player, year, maker and number."))
    if row.get("same_as") and not row.get("duplicate"):
        return "duplicate", "Is this another copy or another scan of the same card?"
    if record.get("priority") == 0 and measurement_review.active(row, record):
        return "rescan", record["reason"]
    if check:
        return check["kind"], check["reason"]
    return None


def _issues(library, rows, identities, checks, records):
    deferred = dict(catalogue.review_data(library, "SELECT card_id, issue FROM inbox_later"))
    pending = {i["card_id"]: i for i in identities["items"]}
    problems = {i["card_id"]: i for i in checks}
    for row in rows:
        cid = row["card_id"]
        identity = pending.get(cid, {})
        task = _task(row, identity, problems.get(cid, {}), records.get(cid, {}))
        if not task:
            continue
        kind, reason = task
        target = (row.get("same_as") or "") if kind == "duplicate" else ""
        # A new scan, changed suggestion or different problem must become visible again.
        issue = _digest([cid, row.get("scanned_at"), row.get("load_id"), kind, reason, target,
                         row.get("image_revision"), identity.get("version"), row.get("measurement_revision")])
        later = identity.get("status") == "later" or deferred.get(cid) == issue
        version = _digest([activity.version(row), issue, later])
        yield ({"card_id": cid, "kind": kind, "reason": reason, "target_id": target, "later": later,
                "version": version}, issue, identity)


def _bookmark(library):
    data = catalogue.review_data(library, "SELECT value FROM meta WHERE key='inbox_bookmark'")
    return json.loads(data[0][0]) if data else {"load_id": "", "version": ""}


def view(library, rows, cards, identities, checks, records, loads):
    items = [i for i, _, _ in _issues(library, rows, identities, checks, records)]
    # Scan repair already puts contradictions in the checklist ahead of ambiguous readings.
    repair_order = {item["card_id"]: n for n, item in enumerate(checks)}
    items.sort(key=lambda i: (i["later"], ORDER.index(i["kind"]), repair_order.get(i["card_id"], 0)))
    active = {i["card_id"] for i in items}
    bookmark = _bookmark(library)
    resume = next((load["id"] for load in loads if load["id"] == bookmark["load_id"]
                   and active.intersection(load["card_ids"])), "")
    opportunities = [c for c in cards if duplicates.original(c) and c["card_id"] not in active
                     and c.get("triage") not in ("pass", "submit") and not c.get("grading_status")
                     and (c["worth_grading"] or c["closer_look"] or c["long_shot"])]
    opportunities.sort(key=lambda c: (c["worth_grading"], float(c["grading_gain"] or c["long_gain"] or 0)),
                       reverse=True)
    return {"items": items, "identified": sum(load["identified"] for load in loads),
            "opportunities": [c["card_id"] for c in opportunities], "resume": resume,
            "resume_version": bookmark["version"]}


def _pause(library, rows, options):
    key = options.get("load_id")
    if (not isinstance(key, str) or (key and key not in load_history._groups(library, rows))
            or options.get("version") != _bookmark(library)["version"]):
        raise ApiError(CHANGED, HTTPStatus.CONFLICT)
    bookmark = json.dumps({"load_id": key, "version": uuid.uuid4().hex})
    catalogue.commit_review(library, lambda db: db.execute(
        "INSERT OR REPLACE INTO meta VALUES ('inbox_bookmark', ?)", (bookmark,)))
    return {"load_id": key}


def update(app, options):
    action = options.get("action")
    with app.lock:
        library = app.library
        if options.get("library_key") != dashboard.source(library)["key"]:
            raise ApiError("The library changed. Open this review again.", HTTPStatus.CONFLICT)
        _, rows = read_catalogue(library)
        if action == "pause":
            return _pause(library, rows, options)
        if action not in ("later", "resume"):
            raise ApiError("Choose a review action.")
        cid = _safe_card_id(options.get("card_id"))
        focus = [r for r in rows if r["card_id"] == cid]
        identities = identity_review.queue(library, focus, [{} for _ in focus], guide=app.guide)
        checks = repairs.queue(focus, identities)
        current = next(_issues(library, focus, identities, checks, measurement_review.queue_records(library)), None)
        if not current or current[0]["version"] != options.get("version") or current[0]["later"] == (action == "later"):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        _, key, identity = current
        if identity:
            return identity_review.decide(app, {"action": action, "card_id": cid, "version": identity["version"]})

        def write(db):
            if action == "later":
                db.execute("INSERT OR REPLACE INTO inbox_later VALUES (?,?)", (cid, key))
            else:
                db.execute("DELETE FROM inbox_later WHERE card_id=?", (cid,))

        catalogue.commit_review(library, write)
        return {"card_id": cid}
