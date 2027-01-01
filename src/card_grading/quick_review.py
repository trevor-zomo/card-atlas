"""Short, shared identity sessions. A tap records a choice, never a catalogue change."""

from __future__ import annotations

import hashlib
import json
import uuid
from http import HTTPStatus

from PIL import Image

from card_grading import (
    activity,
    app_cards,
    capture_quality,
    catalogue,
    dashboard,
    evidence_checks,
    identify,
    identity_drafts,
    identity_review,
    load_history,
    prices,
    printed_clues,
    reader_images,
)
from card_grading.app_settings import ApiError, read_catalogue

SIZES = (10, 25, 50)
CHANGED = "This group changed. Reload to see the latest choices."
STALE = "The scans or details changed. Reload to check them again. No decisions were applied."


def _load(library):
    data = catalogue.review_data(library, "SELECT value FROM meta WHERE key='quick_review'")
    session = json.loads(data[0][0]) if data else {}
    if receipt := session.get("activity_id"):
        event = catalogue.review_data(library, "SELECT undone_by FROM activity WHERE id=?", (receipt,))
        if not event or event[0][0]:
            session = {}
    return session or {"version": "", "items": [], "load_id": ""}


def summary(library):
    session = _load(library)
    items = session["items"]
    return {"count": len(items), "reviewed": sum(bool(i["choice"]) for i in items),
            "load_id": session["load_id"], "version": session["version"]}


def _store(db, session):
    db.execute("INSERT OR REPLACE INTO meta VALUES ('quick_review', ?)", (json.dumps(session),))


def _item_revision(library, rows, cid, records=None):
    """Confirmation may detach another pass. Bind its files and draft as well."""
    owners = identity_review.linked_owners(rows, {cid})
    if records is None:
        records = identity_drafts.records(library, ids=list(owners))
    versions = sorted((r["card_id"], activity.version(r), records.get(r["card_id"], {}).get("revision", ""))
                      for r in rows if r["card_id"] in owners)
    files = reader_images.snapshot_files(library, rows, owners)
    key = json.dumps((cid, versions, files), sort_keys=True)
    return hashlib.sha256(key.encode()).hexdigest(), files


def _candidate(app, rows, row, records, shared):
    cid = row["card_id"]
    if (cid in shared or not records.get(cid, {}).get("suggestions") or
            not identity_review._eligible(app.library, row) or
            row.get("read_by") == identify.BY_HAND or row.get("price_product") == prices.BY_HAND or
            any(c["code"] != "duplicate" for c in capture_quality.recorded(row))):
        return None
    saved = identity_drafts.current(app.library, row, records)
    if not saved or saved.get("later") or saved.get("needs_read"):
        return None
    for side in ("front_file", "back_file"):
        try:
            with Image.open(activity._path(app.library, row.get(side) or "")) as image:
                image.verify()
        except (ApiError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            return None
    info = identity_review.describe(app, rows, row, saved, shared=shared)
    if not (fields := info["quick"]):
        return None
    reading = saved["reading"]
    version, _ = _item_revision(app.library, rows, cid, records)
    return fields | {"card_id": cid, "version": version, "choice": "",
                     "front_name": reading["read_front"], "printed_number": reading["read_number"],
                     "ungraded": info["candidates"][0]["ungraded"],
                     "front_rotation": info["front_rotation"], "back_rotation": info["back_rotation"],
                     "front_file": row["front_file"], "back_file": row["back_file"]}


def _blocked(library, rows, ids):
    """Quick Review cannot settle a pairing or ownership dispute on any linked scan."""
    if not ids:
        return set()
    from card_grading import copy_positions

    conflicts = copy_positions.Inventory(library, rows, ids).blocked
    broken = identity_review.broken_reader_groups(library, rows, ids, allow_repeat=set())
    disputed = evidence_checks.holds(library, rows, ids, identity_only=True)
    return set(conflicts) | broken | disputed.keys()


def _items(app, rows, scope, size, previous=None):
    selected = rows
    if scope:
        found = load_history._groups(app.library, rows).get(scope)
        if not found:
            raise ApiError("This import is no longer available.", HTTPStatus.CONFLICT)
        selected = found[2]
    records = identity_drafts.records(app.library)
    if previous is not None:
        by_id = {r["card_id"]: r for r in selected}
        selected = [by_id[cid] for cid in previous if cid in by_id]
    results = []
    candidates = {r["card_id"] for r in selected if r["card_id"] in records}
    blocked = _blocked(app.library, rows, candidates)
    for row in selected:
        if item := _candidate(app, rows, row, records, blocked):
            if previous and (old := previous.get(item["card_id"])) and item == old | {"choice": ""}:
                item["choice"] = old["choice"]
            results.append(item)
            if len(results) == size:
                break
    return results


def _commit(app, session, options):
    app._require_idle_writer()
    selected = [item for item in session["items"] if item["choice"]]
    choices = {item["card_id"]: item["choice"] for item in selected}
    if not choices or choices != options.get("choices"):
        raise ApiError(CHANGED, HTTPStatus.CONFLICT)
    columns, rows = read_catalogue(app.library)
    # Start guarding the files before refreshing the group. Otherwise a
    # replacement in between can become its own baseline at commit.
    guarded = identity_review.linked_owners(rows, set(choices))
    files, intact = app_cards.media_guard_state(app.library, rows, guarded)
    # Recheck against a single snapshot before changing any row. Never accept identity fields from the client.
    refreshed = _items(app, rows, session["load_id"], len(selected), {i["card_id"]: i for i in selected})
    if refreshed != selected:
        raise ApiError(STALE, HTTPStatus.CONFLICT)
    by_id = {r["card_id"]: r for r in rows}
    saved = identity_drafts.records(app.library)
    reviewed = tuple((by_id[cid].copy(), saved[cid]["signature"]) for cid in choices)
    confirmed, records = [], {}
    for item in selected:
        cid, choice = item["card_id"], item["choice"]
        row = by_id[cid]
        if choice == "later":
            records[cid] = saved[cid] | {"later": True}
        else:
            fields = {k: item[k] for k in identity_review.CODE_FIELDS}
            records[cid] = identity_review.apply_identity(app, row, saved[cid], fields)
            if (row.get("price_ungraded") or "") != item["ungraded"]:
                raise ApiError(STALE, HTTPStatus.CONFLICT)
            confirmed.append(cid)
    if confirmed:
        from card_grading import copy_positions

        copy_positions.check_change(app.library, rows, set(confirmed))
        shared_before = activity.shared_images(app.library, rows)
        detached = identity_review.refresh_links(app.library, rows)
        affected = identity_review.measured_targets(rows, detached, shared_before)
        additional = identity_review.linked_owners(rows, set(confirmed) | affected) - guarded
        if additional:
            new_files, new_intact = app_cards.media_guard_state(app.library, rows, additional)
            files = new_files | files
            intact += new_intact
            guarded |= additional

    def save(db):
        for cid, record in records.items():
            identity_drafts.store(db, cid, record)

    receipt = {"version": uuid.uuid4().hex, "items": [], "load_id": session["load_id"],
               "confirmed": confirmed, "later": len(choices) - len(confirmed),
               "remaining": len(session["items"]) - len(choices),
               "priced": sum(bool(by_id[cid].get("price_ungraded")) for cid in confirmed)}

    def finish(db, event_id):
        receipt["activity_id"] = event_id
        _store(db, receipt)

    activity.commit(app.library, f"Quick Review · {len(confirmed)} confirmed, {receipt['later']} later",
                    (columns, rows) if confirmed else None, kind="identity", subjects=list(choices),
                    focus=selected[0]["card_id"], review=save, after_record=finish,
                    before_commit=identity_review.commit_guard(app.library, rows, guarded, reviewed=reviewed,
                                                             review_pages=True, files=files, intact=intact))
    return receipt


def update(app, options):
    action = options.get("action")
    if action in ("start", "finish") or action == "open" and _load(app.library)["items"]:
        app.await_guide()
    with app.lock:
        if options.get("library_key") != dashboard.source(app.library)["key"]:
            raise ApiError("Open Quick Review in the original library.", HTTPStatus.CONFLICT)
        session = _load(app.library)
        if action == "open":
            if not session["items"]:
                return session
            _, rows = read_catalogue(app.library)
            previous = {i["card_id"]: i for i in session["items"]}
            items = _items(app, rows, session["load_id"], len(previous), previous)
            if items == session["items"]:
                return session
            session["items"] = items
        elif options.get("version") != session["version"]:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        elif action == "start":
            size, scope = options.get("size"), options.get("load_id", "")
            if size not in SIZES or not isinstance(scope, str):
                raise ApiError("Choose an import and a group of 10, 25 or 50.")
            if session["items"]:
                raise ApiError("Finish or discard the current group first.", HTTPStatus.CONFLICT)
            _, rows = read_catalogue(app.library)
            items = _items(app, rows, scope, size)
            if not items:
                raise ApiError("No matching suggestions with two clear scans. Use the review inbox for other checks.")
            session = {"items": items, "load_id": scope}
        elif action == "mark":
            item = next((i for i in session["items"] if i["card_id"] == options.get("card_id")), None)
            if not item or options.get("choice") not in ("confirm", "later", ""):
                raise ApiError("Choose a card in this group and mark it, set it aside for later or clear its mark.")
            if options["choice"] == "confirm":
                _, rows = read_catalogue(app.library)
                cid = item["card_id"]
                row = next((r for r in rows if r["card_id"] == cid), None)
                if (row is None or cid in _blocked(app.library, rows, {cid})
                        or _item_revision(app.library, rows, cid)[0] != item["version"]):
                    raise ApiError(STALE, HTTPStatus.CONFLICT)
            item["choice"] = options["choice"]
        elif action == "finish":
            return _commit(app, session, options)
        elif action == "discard":
            session = {"items": [], "load_id": ""}
        else:
            raise ApiError("Choose a Quick Review action.")
        session["version"] = uuid.uuid4().hex
        catalogue.commit_review(app.library, lambda db: _store(db, session))
        return session


def scans(app, options):
    """Serve only the two faces that belong to the requested review snapshot."""
    with app.lock:
        if options.get("library_key") != dashboard.source(app.library)["key"]:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        item = next((i for i in _load(app.library)["items"] if i["card_id"] == options.get("card_id")), None)
        if not item or item["version"] != options.get("version"):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        _, rows = read_catalogue(app.library)
        cid = item["card_id"]
        version, files = _item_revision(app.library, rows, cid)
        if version != item["version"] or cid in _blocked(app.library, rows, {cid}):
            raise ApiError(STALE, HTTPStatus.CONFLICT)
        paths = {side: activity._path(app.library, item[side + "_file"]) for side in ("front", "back")}
        expected = {side: files.get(item[side + "_file"]) for side in paths}
        if any(not state or state[0] != "file" for state in expected.values()):
            raise ApiError(STALE, HTTPStatus.CONFLICT)
    series = (item["year"], item["brand"].upper())
    return {side: printed_clues.face(path, item["version"], side, item[side + "_rotation"],
                                     item["front_name" if side == "front" else "printed_number"], series,
                                     expected[side][1])
            for side, path in paths.items()}
