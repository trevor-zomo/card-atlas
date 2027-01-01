"""A shared, versioned grading draft. Only an explicit confirmation can change triage."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from functools import lru_cache
from http import HTTPStatus

from PIL import Image

from card_grading import (
    activity,
    catalogue,
    dashboard,
    duplicates,
    grader,
    grading_plan,
    identity_drafts,
    inbox,
    offline,
    prices,
    specimens,
    storage,
)
from card_grading.app_cards import load_places
from card_grading.app_settings import ApiError, _safe_card_id, read_catalogue

STALE = "The cards, costs or draft changed. Reload Grading and check again."
KEPT_DRAFTS = 10   # of so many drafts that went to the queue the cards are known, for Undo


def _revision(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:32]


def _load(library):
    rows = catalogue.review_data(library, "SELECT value FROM meta WHERE key='grading_plan'")
    if not rows:
        return {"members": {}, "budget": None, "shipping": 0, "insurance": 0}
    plan = json.loads(rows[0][0])
    # A draft that went to the queue comes back when that is undone, whatever was changed on the desk since.
    sent = plan.pop("sent", {})
    if receipt := plan.pop("queued", ""):
        sent, plan["members"] = dict([*sent.items(), (receipt, plan["members"])][-KEPT_DRAFTS:]), {}
    if sent:
        undone = catalogue.review_data(library, "SELECT id FROM activity WHERE undone_by<>'' AND id IN "
                                                f"({','.join('?' * len(sent))}) ORDER BY seq", tuple(sent))
        for receipt, in undone:
            plan["members"] = sent.pop(receipt) | plan["members"]
    if sent:
        plan["sent"] = sent
    return plan


def _save(db, plan):
    db.execute("INSERT OR REPLACE INTO meta VALUES ('grading_plan', ?)", (json.dumps(plan),))


def summary(library):
    return {"count": len(_load(library)["members"])}


def outcomes(library):
    """Use the model and prediction locked at submission, even after regrading or deletion."""
    comparisons, counts = [], Counter()
    high, low, exact = 0, 0, 0
    for snapshot, result in catalogue.review_data(library, "SELECT snapshot,result FROM grading_submissions "
            "WHERE result IS NOT NULL AND voided_at IS NULL ORDER BY rowid DESC"):
        saved, returned = json.loads(snapshot), json.loads(result)
        # A frozen prediction was validated at submission. It has no live pair to reassess.
        grade, estimate = returned["grade"], prices.ai_grade({"ai_grade": saved.get("ai_grade")})
        model = saved.get("ai_model") or "Unspecified model"
        delta = float(grade) - estimate if estimate else None
        if delta is not None:
            high += delta < 0
            low += delta > 0
            exact += delta == 0
            if delta:
                counts[model, "over" if delta < 0 else "under"] += 1
        comparisons.append(dict(card_id=saved["card_id"], player=saved.get("player", ""), year=saved.get("year", ""),
                                number=saved.get("card_number", ""), model=model, predicted=estimate, actual=grade,
                                difference=delta, date=returned["verified_date"]))
    recurring = [dict(model=m, direction=d, count=n) for (m, d), n in counts.most_common() if n >= 2]
    return dict(comparisons=comparisons, high=high, low=low, exact=exact, recurring=recurring)


def _check(library, card, record):
    if not record or record["specimen"] != card["specimen_id"]:
        return {"checks": {}, "note": "", "stale": False}
    stale = record["signature"] != identity_drafts.signature(library, card)
    return {"checks": {} if stale else record["checks"], "note": record["note"], "stale": stale}


@lru_cache(maxsize=1024)
def _readable(library, revision):
    """A completed check cannot make a corrupt scan eligible for a draft."""
    try:
        for side in revision[1:]:
            with Image.open(activity._path(library, side[0])) as photo:
                photo.load()
    except (ApiError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False
    return True


def _scans(library, cards, saved, issues):
    # File stats are a short-lived concurrency check, not part of a persistent draft.
    # A restored backup can have identical scans under different inode numbers.
    revisions = {}
    for cid, card in cards.items():
        try:
            revision = grader.image_revision(library, card)
        except OSError:
            revision = (None, None, None)
        revisions[cid] = revision
        missing = any(not side or side[1] is None for side in revision[1:])
        if missing or (cid in saved and not _readable(library, revision)):
            issues.setdefault(cid, {"kind": "rescan", "reason": "Check or replace the missing or unreadable scan."})
    return revisions


def _view(app, rows, plan):
    settings = app.settings()
    fee = grading_plan.cents(settings["fee"])
    target = grading_plan.cents(settings["min_gain"])
    views, records, identities, _, repairs = app.review_cards(rows, settings, load_places(rows, app.library))
    cards = {v["card_id"]: v for v in views if duplicates.original(v)}
    tasks = inbox.view(app.library, rows, views, identities, repairs, records, [])
    issues = {i["card_id"]: i for i in tasks["items"]}
    prospects = set(tasks["opportunities"])
    saved = specimens.inspections(app.library)
    holds = specimens.handling_holds(app.library, rows, records=saved)
    media = _scans(app.library, cards, saved, issues)
    records_by_id = {row["card_id"]: row for row in rows}
    copies = {key: group for group in storage._best_copies(cards.values(), issues) for key in group["card_ids"]}
    items = {}
    for cid, card in cards.items():
        check = _check(app.library, card, saved.get(cid))
        if cid in saved and saved[cid] is None:
            check["stale"] = True
        if cid in holds:
            check["handling"] = holds[cid] + " Keep this card out of the feeder."
        # A compact card omits site and edge evidence. Apply the current holds and
        # visible values over the complete record, as the individual review does.
        evidence = records_by_id[cid] | card
        entry = grading_plan.decision(evidence, issues.get(cid), check, copies.get(cid), fee, target, cid in prospects)
        # Keep an already selected copy frozen across refreshes. The owner must review changed evidence.
        entry["version"] = _revision([entry, card["specimen_id"], card["grade_review"], fee, target])
        items[cid] = entry
    estimate = grading_plan.estimate(plan, items, cards, fee, target)
    entries = sorted(items.values(), key=lambda e: (grading_plan.GROUPS.index(e["group"]), not e["in_focus"],
                                                     e["gain"] is None, -(e["gain"] or 0), e["card_id"]))
    version = _revision([plan, list(plan["members"]), fee, target, media, [e["version"] for e in entries]])
    return dict(version=version, fee=fee, target=target, items=entries, plan=estimate, outcomes=outcomes(app.library),
                activity_id=""), cards


def _inspect(app, card, data):
    checks = data.get("checks")
    note = data.get("note") or ""
    if (not isinstance(checks, dict) or not all(k in grading_plan.CHECKS and v in ("ok", "issue")
                                               for k, v in checks.items())
            or not isinstance(note, str) or len(note) > 500):
        raise ApiError("Use the six inspection checks and a note of up to 500 characters.")
    record = dict(checks={k: checks[k] for k in grading_plan.CHECKS if k in checks}, note=note.strip(),
                  signature=identity_drafts.signature(app.library, card), specimen=card["specimen_id"])
    cid = card["card_id"]
    saved = specimens.inspections(app.library)
    previous = saved.get(cid)
    if cid in saved and previous is None and len(checks) != len(grading_plan.CHECKS):
        raise ApiError("The in-hand inspection is unreadable. Recheck all six areas before saving.")
    if previous and previous["specimen"] == card["specimen_id"]:
        omitted = [k for k, v in previous["checks"].items() if v == "issue" and k not in checks]
        if omitted:
            raise ApiError("Recheck " + ", ".join(omitted) + " in hand. Choose Clear or Issue before saving.")

    def save(db):
        if record["checks"] or record["note"]:
            db.execute("INSERT OR REPLACE INTO grading_checks VALUES (?,?)", (cid, json.dumps(record)))
        else:
            db.execute("DELETE FROM grading_checks WHERE card_id=?", (cid,))

    return activity.commit(app.library, "Changed in-hand inspection", review=save, subjects=[cid], kind="inspect")


def _costs(data):
    values = {key: data.get(key) for key in ("budget", "shipping", "insurance")}
    if any(type(value) is not int or not 0 <= value <= 99999999 for value in values.values()):
        raise ApiError("Enter a budget, shipping and insurance from $0 to $999,999.99.")
    return values


def _change_plan(plan, data, current, items):
    action = data["action"]
    if action == "costs":
        plan.update(_costs(data))
    elif action == "propose":
        ids = current["proposed"]
        if not ids or ids != data.get("card_ids") or plan["members"]:
            raise ApiError("Check the suggested cards and start with an empty draft.")
        plan["members"] = {cid: items[cid]["version"] for cid in ids}
    elif action == "clear":
        if data.get("card_ids") != list(plan["members"]):
            raise ApiError(STALE, HTTPStatus.CONFLICT)
        plan["members"] = {}
    elif action in ("add", "remove", "recheck"):
        cid = _safe_card_id(data.get("card_id"))
        if (cid in plan["members"]) != (action != "add"):
            raise ApiError(STALE, HTTPStatus.CONFLICT)
        if action == "remove":
            del plan["members"][cid]
        elif cid not in items or items[cid]["queued"] or items[cid]["group"] in ("recorded", "hold"):
            raise ApiError("Choose an identified, unqueued copy that has not been submitted.")
        else:
            plan["members"][cid] = items[cid]["version"]
    else:
        raise ApiError("Choose a grading action.")


def update(app, data):
    action = data.get("action")
    with app.lock:
        if data.get("library_key") != dashboard.source(app.library)["key"]:
            raise ApiError(STALE, HTTPStatus.CONFLICT)
        columns, rows = read_catalogue(app.library)
        plan = _load(app.library)
        guide_before = offline.signature(app.library) if action == "queue" else None
        view, cards = _view(app, rows, plan)
        if action == "open":
            return view
        if data.get("version") != view["version"]:
            raise ApiError(STALE, HTTPStatus.CONFLICT)
        items = {item["card_id"]: item for item in view["items"]}
        receipt = ""
        if action == "inspect":
            cid = _safe_card_id(data.get("card_id"))
            if cid not in cards or cards[cid].get("grading_status"):
                raise ApiError("Check the original, unsubmitted copy.")
            receipt = _inspect(app, cards[cid], data)
        elif action == "queue":
            app._require_idle_writer()
            ids = list(plan["members"])
            if data.get("confirmed") is not True or data.get("card_ids") != ids or not view["plan"]["can_queue"]:
                raise ApiError("Review the exact copies and resolve the draft warnings before adding to the queue.")
            for row in rows:
                if row["card_id"] in plan["members"]:
                    row["triage"] = "submit"

            def verify_guide():
                if guide_before != offline.signature(app.library):
                    raise ApiError(STALE, HTTPStatus.CONFLICT)

            receipt = activity.commit(app.library, "Added grading draft to PSA queue", (columns, rows),
                                      focus=ids[0], kind="triage", review=storage.queued_again(ids),
                                      before_commit=verify_guide,
                                      after_record=lambda db, key: _save(db, plan | {"queued": key}))
            plan = _load(app.library)
        else:
            _change_plan(plan, data, view["plan"], items)
            catalogue.commit_review(app.library, lambda db: _save(db, plan))
        result, _ = _view(app, rows, plan)
        return result | {"activity_id": receipt}
