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
    evidence_checks,
    identify_media,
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


def _page_keys(library, rows):
    """Keep Later specific to the disputed originals, including suspended linked copies."""
    disputed = identify_media.disputed_pages(library, rows)
    if not disputed:
        return {}
    return dict.fromkeys(disputed, identity_review._page_hold_key(library, disputed))


def _issues(library, rows, identities, checks, records, *, shared_keys=None, page_keys=None):
    deferred = dict(catalogue.review_data(library, "SELECT card_id, issue FROM inbox_later"))
    pending = {i["card_id"]: i for i in identities["items"]}
    problems = {i["card_id"]: i for i in checks}
    shared_keys = activity.shared_issues(library, rows) if shared_keys is None else shared_keys
    for row in rows:
        cid = row["card_id"]
        identity = pending.get(cid, {})
        task = _task(row, identity, problems.get(cid, {}), records.get(cid, {}))
        if not task:
            continue
        kind, reason = task
        target = (row.get("same_as") or "") if kind == "duplicate" else ""
        # A new scan, changed suggestion or different problem must become visible again.
        # What the set lists add to a pair check comes in after the cards do, and is no other problem.
        if cid in shared_keys:
            problem = [activity.SHARED_SCAN if kind == "pair" else reason, shared_keys[cid].key]
        else:
            problem = "Check both sides" if kind == "pair" else reason
        if kind in ("pair", "match"):
            if page_keys is None:
                page_keys = _page_keys(library, rows)
            if cid in page_keys:
                problem = [problem, page_keys[cid]]
        issue = _digest([cid, row.get("scanned_at"), row.get("load_id"), kind, problem, target,
                         row.get("image_revision"), identity.get("version"), row.get("measurement_revision")])
        later = (cid not in shared_keys and identity.get("status") == "later") or deferred.get(cid) == issue
        version = _digest([activity.version(row), issue, later])
        shown = {"card_id": cid, "kind": kind, "reason": reason, "target_id": target, "later": later,
                 "version": version}
        if cid in shared_keys:
            shown.update(shared_keys[cid].detail())
        yield shown, issue, identity


def _bookmark(library):
    data = catalogue.review_data(library, "SELECT value FROM meta WHERE key='inbox_bookmark'")
    return json.loads(data[0][0]) if data else {"load_id": "", "version": ""}


def _resume(bookmark, loads, items):
    """Stay in the chosen group while it has work. A vanished import must not
    carry its old card ID or filter over to a different part of the library.
    """
    scope = bookmark["load_id"]
    group = bookmark.get("group", "")
    if scope:
        ids = next((set(load["card_ids"]) for load in loads if load["id"] == scope), set())
        items = [item for item in items if item["card_id"] in ids]
        if not items:
            return "", "", ""
    visible = [item for item in items if (item["later"] if group == "later" else
                                           not item["later"] and (not group or item["kind"] == group))]
    preferred = bookmark.get("card_id", "")
    if preferred and any(i["card_id"] == preferred for i in visible):
        return scope, group, preferred
    if group and visible:
        return scope, group, visible[0]["card_id"]
    return scope, "", ""


def view(library, rows, cards, identities, checks, records, loads, *, shared_keys=None):
    items = [i for i, _, _ in _issues(library, rows, identities, checks, records, shared_keys=shared_keys)]
    # Scan repair already puts contradictions in the checklist ahead of ambiguous readings.
    repair_order = {item["card_id"]: n for n, item in enumerate(checks)}
    items.sort(key=lambda i: (i["later"], ORDER.index(i["kind"]), repair_order.get(i["card_id"], 0)))
    active = {i["card_id"] for i in items}
    bookmark = _bookmark(library)
    resume, group, card = _resume(bookmark, loads, items)
    opportunities = [c for c in cards if duplicates.original(c) and c["card_id"] not in active
                     and c.get("triage") not in ("pass", "submit") and not c.get("grading_status")
                     and (c["worth_grading"] or c["closer_look"] or c["long_shot"])]
    opportunities.sort(key=lambda c: (c["worth_grading"], float(c["grading_gain"] or c["long_gain"] or 0)),
                       reverse=True)
    return {"items": items, "identified": sum(load["identified"] for load in loads),
            "opportunities": [c["card_id"] for c in opportunities], "resume": resume,
            "resume_version": bookmark["version"], "resume_group": group, "resume_card": card}


def _pause(library, rows, options):
    key = options.get("load_id")
    group = options.get("group", "")
    card = options.get("card_id", "")
    if (not isinstance(key, str) or not isinstance(card, str) or group not in (*ORDER, "later", "")
            or options.get("version") != _bookmark(library)["version"]):
        raise ApiError(CHANGED, HTTPStatus.CONFLICT)
    if key:
        load = load_history._groups(library, rows).get(key)
        if not load:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        rows = load[2]
    if card and not any(row["card_id"] == card for row in rows):
        raise ApiError(CHANGED, HTTPStatus.CONFLICT)
    bookmark = json.dumps({"load_id": key, "group": group, "card_id": card, "version": uuid.uuid4().hex})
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
        shared_keys = activity.shared_issues(library, rows)
        shared = set(shared_keys)
        identities = identity_review.queue(library, focus, [{} for _ in focus], guide=app.guide_at_hand, shared=shared,
                                           catalogue_rows=rows)
        holds = evidence_checks.holds(library, rows, {cid}, shared_images=shared)
        checks = repairs.queue(focus, identities, holds=holds, shared=shared)
        page_keys = _page_keys(library, rows)
        current = next(_issues(library, focus, identities, checks, measurement_review.requests(library, rows),
                               shared_keys=shared_keys, page_keys=page_keys), None)
        if not current or current[0]["version"] != options.get("version") or current[0]["later"] == (action == "later"):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        _, key, identity = current
        if identity and cid not in shared:
            return identity_review.decide(app, {"action": action, "card_id": cid, "version": identity["version"]})

        def write(db):
            if action == "later":
                db.execute("INSERT OR REPLACE INTO inbox_later VALUES (?,?)", (cid, key))
            else:
                db.execute("DELETE FROM inbox_later WHERE card_id=?", (cid,))

        def verify():
            if (shared_keys.get(cid) != activity.shared_issues(library, rows).get(cid)
                    or page_keys.get(cid) != _page_keys(library, rows).get(cid)):
                raise ApiError(CHANGED, HTTPStatus.CONFLICT)

        catalogue.commit_review(library, write, before_commit=verify)
        return {"card_id": cid}
