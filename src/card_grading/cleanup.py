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

from card_grading import (
    activity,
    catalogue,
    dashboard,
    duplicates,
    evidence_checks,
    identity_drafts,
    identity_review,
    measurement_review,
    repairs,
)
from card_grading.app_cards import load_places
from card_grading.app_settings import ApiError, read_catalogue

CHANGED = "Cleanup changed on another screen. Check the current card and try again."


def _plan(rows, identities, checks, records, *, shared_keys):
    """A physical copy gets a single place, even when it needs several checks."""
    originals = {r["card_id"]: r for r in rows if duplicates.original(r)}
    pending = {i["card_id"]: i for i in identities["items"]}
    plan = {}

    def add(cid, kind, reason):
        item = pending.get(cid, {})
        notice = shared_keys.get(cid)
        if cid not in originals or cid in plan or (item.get("status") == "later" and not (notice and notice.direct)):
            return
        row = originals[cid]
        key = (cid, row.get("scanned_at") or "")
        step = {"card_id": cid, "kind": kind, "reason": reason}
        version = (item.get("version", ""), row.get("measurement_revision") or "", row.get("image_revision") or "",
                   shared_keys[cid].key if cid in shared_keys else None)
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


def _progress(app, rows, session, plan, places=None, *, shared_keys):
    library = app.library
    order = [tuple(key) for key in session["order"]] if session else list(plan)
    # Old sessions recorded only IDs. A Skip may never suppress a newly shared face.
    skipped = set()
    if session:
        for cid in session["skipped"]:
            current_key = shared_keys[cid].key if cid in shared_keys else None
            if session.get("shared_skips", {}).get(cid) == current_key:
                skipped.add(cid)
    remaining = [key for key in order if key in plan]
    ready = [key for key in remaining if key[0] not in skipped]
    counts = Counter(plan[key][0]["kind"] for key in ready)
    current = None
    if ready:
        step = plan[ready[0]][0]
        row = next(r for r in rows if r["card_id"] == step["card_id"])
        # Reuse the same version, labels and orientation as the repair comparison.
        records = identity_drafts.records(library)
        scan = repairs.describe(app, row, records, places or load_places(rows, library), rows=rows)
        current = step | {"scan": scan}
        if step["card_id"] in shared_keys:
            scan.update(shared_keys[step["card_id"]].detail())
            current["reason"] = scan["warning"] = shared_keys[step["card_id"]].warning
        else:
            if step["kind"] in ("pair", "identity"):
                if clue := identity_review.cleanup_clue(app, rows, row, records, shared=set(shared_keys)):
                    current["clue"] = clue
            if step["kind"] == "pair" and scan["warning"]:
                current["reason"] = scan["warning"]
    # Include the library, the pass and the evidence of its cards. A stale Skip must
    # never act on a new copy, a different problem or a later pass with the same IDs.
    # What the set lists say of a card (its clue, its place in a pass that has not begun)
    # comes in after the cards do, and is no change of them.
    shown = session and current and [current["card_id"], current["kind"], current["scan"]["version"]]
    revision = [dashboard.source(library)["key"], session, shown,
                sorted((key, plan[key][0]["kind"], plan[key][1]) for key in remaining)]
    return {"active": bool(session), "total": len(order), "remaining": len(ready),
            "skipped": len(remaining) - len(ready), "added": len(plan) - len(remaining),
            "counts": {kind: counts[kind] for kind in ("pair", "identity", "rescan")},
            "current": current,
            "version": hashlib.sha256(json.dumps(revision, sort_keys=True).encode()).hexdigest()}


def view(app, rows, identities, checks, records, places, *, shared_keys=None):
    shared_keys = identity_review.review_notices(app.library, rows) if shared_keys is None else shared_keys
    return _progress(app, rows, _load(app.library), _plan(rows, identities, checks, records, shared_keys=shared_keys),
                     places, shared_keys=shared_keys)


def _snapshot(app, rows):
    direct = activity.shared_issues(app.library, rows)
    shared = set(direct)
    shared_keys = identity_review.review_notices(app.library, rows, direct=direct)
    identities = identity_review.queue(app.library, rows, [{} for _ in rows], guide=app.guide_at_hand,
                                       shared=shared, notices=shared_keys)
    holds = evidence_checks.holds(app.library, rows, shared_images=shared)
    checks = repairs.queue(rows, identities, holds=holds, shared=shared)
    plan = _plan(rows, identities, checks, measurement_review.requests(app.library, rows), shared_keys=shared_keys)
    session = _load(app.library)
    return session, plan, shared_keys, _progress(app, rows, session, plan, shared_keys=shared_keys)


def require_rescan(app, rows, version, ids):
    """Called under the rescan writer lock, before allocating a capture token."""
    _, _, _, shown = _snapshot(app, rows)
    current = shown["current"] or {}
    if (not shown["active"] or shown["version"] != version or current.get("kind") != "rescan"
            or ids != [current["card_id"]]):
        raise ApiError(CHANGED, HTTPStatus.CONFLICT)


def update(app, options: dict) -> dict:
    action = options.get("action")
    if action not in ("start", "skip", "revisit", "finish"):
        raise ApiError("Choose a cleanup action.")
    with app.lock:
        _, rows = read_catalogue(app.library)
        session, plan, shared_keys, shown = _snapshot(app, rows)
        if options.get("version") != shown["version"]:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        if action == "start" and not session and plan:
            session = {"order": list(plan), "skipped": []}
        elif session and action == "skip" and shown["current"]:
            cid = shown["current"]["card_id"]
            if cid not in session["skipped"]:
                session["skipped"].append(cid)
            if cid in shared_keys:
                session.setdefault("shared_skips", {})[cid] = shared_keys[cid].key
            else:
                session.get("shared_skips", {}).pop(cid, None)
        elif session and action == "revisit" and shown["skipped"]:
            session["skipped"] = []
            session.pop("shared_skips", None)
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

        def verify():
            # A new conflict can add a previously complete card to the plan.
            if identity_review.review_notices(app.library, rows) != shared_keys:
                raise ApiError(CHANGED, HTTPStatus.CONFLICT)

        catalogue.commit_review(app.library, write, before_commit=verify)
        return {"cleanup": _progress(app, rows, session, plan, shared_keys=shared_keys)}
