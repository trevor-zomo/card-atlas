"""One resumable pass through scan conflicts, uncertain identities and urgent rescans.

Only the order and skips are saved. Card actions still go through the versioned
repair, identity and rescan tools. Undoing a fix brings the card back into the pass.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from http import HTTPStatus
from pathlib import Path

from card_grading import catalogue, dashboard, duplicates, identity_review, measurement_review, repairs
from card_grading.app_settings import ApiError, read_catalogue

CHANGED = "Cleanup changed on another screen. Check the current card and try again."


def _plan(rows, identities, checks, records):
    """A physical copy gets a single place, even when it needs several checks."""
    originals = {r["card_id"]: r for r in rows if duplicates.original(r)}
    pending = {i["card_id"]: i for i in identities["items"]}
    plan = {}

    def add(cid, kind, reason):
        item = pending.get(cid, {})
        if cid not in originals or cid in plan or item.get("status") == "later":
            return
        row = originals[cid]
        key = (cid, row.get("scanned_at") or "")
        step = {"card_id": cid, "kind": kind, "reason": reason}
        version = (item.get("version", ""), row.get("measurement_revision") or "", row.get("image_revision") or "")
        plan[cid] = (key, step, version)

    for check in checks:
        if check["kind"] == "pair":
            add(check["card_id"], "pair", check["reason"])
    for cid, item in pending.items():
        if item["status"] == "review" and not item["check_pair"]:
            add(cid, "identity", "Check the printed name, year, set and card number against both sides.")
    for cid, row in originals.items():
        record = records.get(cid, {})
        if record.get("priority") == 0 and measurement_review.active(row, record):
            add(cid, "rescan", record["reason"])
    return {key: (step, version) for key, step, version in plan.values()}


def _load(library: Path):
    saved = catalogue.review_data(library, "SELECT record FROM cleanup_session WHERE slot=1")
    return json.loads(saved[0][0]) if saved else None


def _progress(library, session, plan):
    order = [tuple(key) for key in session["order"]] if session else list(plan)
    skipped = set(session["skipped"]) if session else set()
    remaining = [key for key in order if key in plan]
    ready = [key for key in remaining if key[0] not in skipped]
    counts = Counter(plan[key][0]["kind"] for key in ready)
    # Include the library, pass revision and displayed evidence. A stale Skip must
    # never act on a new copy, a different problem or a later pass with the same IDs.
    revision = [dashboard.source(library)["key"], session, [(key, plan[key]) for key in remaining]]
    return {"active": bool(session), "total": len(order), "remaining": len(ready),
            "skipped": len(remaining) - len(ready), "added": len(plan) - len(remaining),
            "counts": {kind: counts[kind] for kind in ("pair", "identity", "rescan")},
            "current": plan[ready[0]][0] if ready else None,
            "version": hashlib.sha256(json.dumps(revision, sort_keys=True).encode()).hexdigest()}


def view(library, rows, identities, checks, records):
    return _progress(library, _load(library), _plan(rows, identities, checks, records))


def update(app, options: dict) -> dict:
    action = options.get("action")
    if action not in ("start", "skip", "revisit", "finish"):
        raise ApiError("Choose a cleanup action.")
    with app.lock:
        _, rows = read_catalogue(app.library)
        identities = identity_review.queue(app.library, rows, [{} for _ in rows], guide=app.guide)
        plan = _plan(rows, identities, repairs.queue(rows, identities), measurement_review.queue_records(app.library))
        session = _load(app.library)
        shown = _progress(app.library, session, plan)
        if options.get("version") != shown["version"]:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        if action == "start" and not session and plan:
            session = {"order": list(plan), "skipped": []}
        elif session and action == "skip" and shown["current"]:
            session["skipped"].append(shown["current"]["card_id"])
        elif session and action == "revisit" and shown["skipped"]:
            session["skipped"] = []
        elif session and action == "finish":
            session = None
        else:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)

        def write(db):
            if session:
                session["revision"] = uuid.uuid4().hex
                db.execute("INSERT OR REPLACE INTO cleanup_session VALUES (1, ?)", (json.dumps(session),))
            else:
                db.execute("DELETE FROM cleanup_session")

        catalogue.commit_review(app.library, write)
        return {"cleanup": _progress(app.library, session, plan)}
