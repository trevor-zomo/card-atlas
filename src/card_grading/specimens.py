"""Per-library capture identities, reversible specimen links and operator-confirmed PSA outcomes."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import uuid
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    activity,
    capture,
    catalogue,
    duplicates,
    evidence_checks,
    grading_plan,
    miscut,
    prices,
    protection,
)
from card_grading.app_settings import DEFAULT_SETTINGS, ApiError, _safe_card_id, read_catalogue

STALE = "This grading record changed. Reopen Card history before saving."
AT_PSA = "This copy is already at PSA."
SOURCES = ("PSA holder", "PSA grade report")
IDENTITY = ("year", "brand", "card_number", "player")
SNAPSHOT = (*IDENTITY, "card_code", "dpi", "card_id", "scanned_at", "ai_grade", "ai_expected", "ai_probs",
            "ai_model", "condition_grade", "centering_left_right", "centering_top_bottom")


def _key(row):
    return row["card_id"], row.get("scanned_at") or ""


def registry(library, rows):
    """Each scan retains its own UUID pair. Resolve only confirmed rescan edges at read time.

    Undoing a match recovers both previous identities. Never join on card_code, same_as alone,
    a grade, a name, an image match or the label of a different copy.
    """
    if not rows:
        return {}
    query = "SELECT card_id,scanned_at,capture_id,specimen_id FROM capture_identities"

    def index(entries):
        return {(cid, stamp): (cap, sid) for cid, stamp, cap, sid in entries}

    keys = index(catalogue.review_data(library, query))
    missing = {_key(row) for row in rows} - keys.keys()
    if missing:
        def add(db):
            db.executemany("INSERT OR IGNORE INTO capture_identities VALUES(?,?,?,?)",
                           [(cid, stamp, str(uuid.uuid4()), str(uuid.uuid4())) for cid, stamp in missing])
            keys.update(index(db.execute(query)))
        with capture.catalogue_lock(library):
            catalogue.commit_review(library, add)
    originals = original_cards(rows)
    result = {}
    for row in rows:
        root = originals[row["card_id"]]
        cap, own = keys[_key(row)]
        result[row["card_id"]] = dict(capture_id=cap, specimen_id=keys[_key(root)][1],
                                      original_card_id=root["card_id"], own_specimen_id=own)
    return result


def original_cards(rows):
    """Resolve confirmed scan links without allocating identifiers or writing a library."""
    lookup = {r["card_id"]: r for r in rows}
    result = {}
    for row in rows:
        root, seen = row, set()
        while root.get("duplicate") == duplicates.RESCAN:
            seen.add(root["card_id"])
            target = lookup.get(root.get("same_as"))
            if not target or target["card_id"] in seen or duplicates.pending(root) or duplicates.pending(target):
                root = row
                break
            root = target
        result[row["card_id"]] = root
    return result


def submitted_ids(library):
    return {sid for sid, in catalogue.review_data(
        library, "SELECT DISTINCT specimen_id FROM grading_submissions WHERE voided_at IS NULL")}


def _sent(library, links):
    """The copies that were sent to PSA: the day of the last time, and the grade that one came back with, if any.

    A scan that was sent in before it was linked to an earlier one shows the same piece of cardboard.
    """
    copy = {link["own_specimen_id"]: link["specimen_id"] for link in links.values()}
    return {copy.get(sid, sid): (day, json.loads(result) if result else None) for sid, day, result in
            catalogue.review_data(library, "SELECT specimen_id,submitted,result FROM grading_submissions "
                                           "WHERE voided_at IS NULL ORDER BY result IS NULL, rowid")}


def sent_in(library, rows):
    """The scans of every copy that was sent to PSA, whether it is back or not."""
    if not submitted_ids(library):
        return set()
    links = registry(library, rows)
    sent = _sent(library, links)
    return {cid for cid, link in links.items() if link["specimen_id"] in sent}


def at_psa(library, rows):
    """The scans of every copy that was sent to PSA and is not back: nobody can pull it or send it in again."""
    if not submitted_ids(library):
        return set()
    links = registry(library, rows)
    away = {sid for sid, (_, graded) in _sent(library, links).items() if not graded}
    return {cid for cid, link in links.items() if link["specimen_id"] in away}


def inspections(library):
    """Keep unreadable inspections distinct from cards with no inspection."""
    records = catalogue.review_data(library, "SELECT card_id,record FROM grading_checks")
    if not records:
        return {}
    identities = {(cid, sid): stamp for cid, sid, stamp in catalogue.review_data(
        library, "SELECT card_id,specimen_id,scanned_at FROM capture_identities")}
    result = {}
    for cid, raw in records:
        record = grading_plan.inspection_record(raw)
        stamp = identities.get((cid, record["specimen"])) if record else None
        result[cid] = record | {"scanned_at": stamp} if stamp is not None else None
    return result


def _handling_reason(row, settings):
    """Check the stored capture before suppressing uncertain grades or editing a display value."""
    if protection.held(row):
        return "This copy has protected images."
    if row.get("triage") == "submit" or row.get("kept_apart") == "yes" or miscut.held(row):
        return "This copy was flagged for separate handling."
    if prices.unconfirmed_price(row):
        return prices.CHECK_QUOTE
    threshold = settings.get("keep_value") or DEFAULT_SETTINGS["keep_value"]
    fee, minimum = settings["fee"], settings["min_gain"]
    raw = prices._price(row, "price_ungraded")
    if (raw >= threshold or prices.set_aside_reasons(row, fee, minimum, threshold)
            or (raw and (gain := prices.grading_gain(row, fee)) is not None and gain >= minimum)):
        return "Check this copy’s value or set-aside instructions."
    # A disputed estimate cannot justify a payout. It can still warn against
    # feeding an expensive card while its supporting scans are under review.
    for column in ("ai_grade", "scan_grade", "own_grade"):
        grade = str(row.get(column) or "").strip()
        if grade and grade.isascii() and grade.isdigit() and len(grade) <= 2 and int(grade) in prices.GRADED_FIELDS:
            quote = prices._price(row, prices.GRADED_FIELDS[int(grade)])
            if quote and quote - raw - fee >= minimum:
                return "A saved estimate has a high guide price. Check this copy’s value in hand."
    return ""


def handling_holds(library, rows, links=None, *, settings=None, selected=None, records=None, price_issues=None):
    """In-hand defects belong to a physical copy, even after re-identifying or rotating a scan."""
    if records is None:
        records = inspections(library)
    if not records and settings is None:
        return {}
    # Preflight must not allocate UUIDs and invalidate the operator's reviewed revision.
    owners = ({cid: link["original_card_id"] for cid, link in links.items()} if links is not None
              else {cid: row["card_id"] for cid, row in original_cards(rows).items()})
    wanted = {owners[cid] for cid in selected if cid in owners} if selected is not None else None
    if settings is not None and price_issues is None:
        relevant = rows if wanted is None else [row for row in rows if owners[row["card_id"]] in wanted]
        price_issues = prices.price_issues(library, relevant)
    reasons = {owners[cid]: protection.REUSE_ADVICE for cid in protection.shared(library, rows)
               if wanted is None or owners[cid] in wanted}
    for row in rows:
        cid, stamp = _key(row)
        root = owners[cid]
        if wanted is not None and root not in wanted:
            continue
        if settings is not None and root not in reasons:
            if reason := _handling_reason(prices.checked_quote(row, price_issues), settings):
                reasons[root] = reason
        if cid not in records:
            continue
        # An inspected scan can have been linked later. A reused box position is another capture.
        record = records[cid]
        if record is None:
            reasons[root] = "Recheck all six areas. The in-hand inspection is unreadable."
        elif stamp == record["scanned_at"] and "issue" in record["checks"].values():
            problems = ", ".join(k for k in grading_plan.CHECKS if record["checks"].get(k) == "issue")
            reasons[root] = f"In-hand inspection flagged {problems}."
    return {cid: reasons[root] for cid, root in owners.items() if root in reasons}


def enrich(library, rows, views, settings, *, price_issues=None):
    """Tell the views of cards which copy they show, and where it is with PSA."""
    links = registry(library, rows)
    latest = _sent(library, links) if links else {}
    selected = {v["card_id"] for v in views}
    holds = (handling_holds(library, rows, links, settings=settings, selected=selected, price_issues=price_issues)
             if links else {})
    for view in views:
        link = links[view["card_id"]]
        day, graded = latest.get(link["specimen_id"], ("", None))
        view.update(capture_id=link["capture_id"], specimen_id=link["specimen_id"],
                    grading_status="returned" if graded else "submitted" if day else "")
        if reason := holds.get(view["card_id"]):
            view["feeder_hold"] = reason
        if day:
            _not_raw(view, day, graded)


def _not_raw(view, day, graded):
    """Take back what a view says of a raw card in its box: this copy is at PSA, or came back with a grade."""
    place = "PSA " + graded["grade"] if graded else "At PSA"
    reason = (f"Certificate {graded['certificate']}, checked on {graded['verified_date']}." if graded
              else f"Sent on {day}. Record the returned grade in Card history.")
    view.update(worth_grading=False, long_shot=False, closer_look="",
                location=view["location"] | {"title": f"{place} · {view['location']['title']}"},
                review_summary=view["review_summary"] | {"recommendation": place, "reason": reason})
    if graded:
        view["set_aside"] = "; ".join(why for why in view["set_aside"].split("; ")
                                      if not why.removeprefix("could be ").startswith(
                                          ("worth grading: about ", "Check the physical card. The quote of ")))
    else:
        view.update(set_aside="", triage="" if view["triage"] == "submit" else view["triage"])


def face_hashes(library: Path, row: dict) -> dict[str, str]:
    """Read only the two faces referenced by the current library row."""
    result = {}
    root = library.resolve()
    for side in ("front", "back"):
        rel = Path(row.get(side + "_file") or "")
        p = root / rel
        if not rel.parts or rel.parts[0] != "images" or p.resolve() != p or not p.is_file():
            continue
        result[side] = hashlib.sha256(p.read_bytes()).hexdigest()
    return result


def _history(library, sid):
    items = []
    for key, submitted, snap, result, voided in catalogue.review_data(
            library, "SELECT id,submitted,snapshot,result,voided_at FROM grading_submissions "
                     "WHERE specimen_id=? ORDER BY rowid DESC", (sid,)):
        facts = json.loads(snap)
        record = {"id": key, "submitted": submitted, "status": "voided" if voided else
                  "returned" if result else "submitted", "voided_at": voided or ""}
        record.update({k: facts[k] for k in (*IDENTITY, "card_id", "reference", "ai_grade", "ai_model", "scan_grade")})
        if result:
            record.update(json.loads(result))
            if re.fullmatch(r"(?:10|[1-9])", facts["ai_grade"]):
                record["difference"] = f"{float(record['grade']) - int(facts['ai_grade']):+g}"
        items.append(record)
    return items


def _context(library, rows, cid):
    links = registry(library, rows)
    if cid not in links:
        raise ApiError("Card no longer in this library.", HTTPStatus.NOT_FOUND)
    link = links[cid]
    row = next(r for r in rows if r["card_id"] == cid)
    conflict = link["own_specimen_id"] != link["specimen_id"] and _history(library, link["own_specimen_id"])
    sid = link["own_specimen_id"] if conflict else link["specimen_id"]
    entries = _history(library, sid)
    hashes = face_hashes(library, row)
    block = ""
    others = {v["own_specimen_id"] for v in links.values() if v["specimen_id"] == sid} - {sid}
    if conflict:
        block = "This scan has a separate grading history. Review the rescan link first."
    elif others & submitted_ids(library):
        block = "A linked scan of this card has its own PSA record. Review the rescan link first."
    elif not duplicates.original(row) or (row.get("same_as") and not row.get("duplicate")):
        block = "Use the original card or resolve the copy decision first."
    elif not all(row.get(k) for k in IDENTITY):
        block = "Confirm the year, maker, number and player before recording a submission."
    elif len(hashes) != 2:
        block = "Both scans are needed to identify this copy."
    elif evidence_checks.problem(library, rows, cid):
        block = "Check the scan pair and original files before recording a submission."
    else:
        for cap, snapshot in catalogue.review_data(
                library, "SELECT capture_id,snapshot FROM grading_submissions "
                         "WHERE specimen_id=? AND result IS NULL AND voided_at IS NULL", (sid,)):
            saved = json.loads(snapshot)
            if (link["capture_id"] != cap or hashes != saved["hashes"]
                    or any(saved[k] != (row.get(k) or "") for k in (*IDENTITY, "dpi"))):
                block = "The scans or identification changed. Check the original submission before recording a grade."
    captures = [dict(card_id=i, capture_id=v["capture_id"]) for i, v in links.items() if v["specimen_id"] == sid]
    hold = evidence_checks.problem(library, rows, cid, grading=True)
    token = hashlib.sha256(json.dumps([activity.version(row), hashes, sid, entries, link, block, hold],
                                      sort_keys=True).encode()).hexdigest()
    from card_grading.app_cards import for_review, photo_groups

    projection = for_review(row | {"capture_source": "photo"} if cid in photo_groups(rows) else row, hold)
    return row, hashes, dict(specimen_id=sid, capture_id=link["capture_id"], original_card_id=link["original_card_id"],
                             card_id=cid, version=token, records=entries, captures=captures, blocked=block,
                             today=dt.date.today().isoformat(), ai_grade="" if block else str(
                                 prices.ai_grade(projection) or ""))


def detail(app, card_id):
    with app.lock:
        return _context(app.library, read_catalogue(app.library)[1], _safe_card_id(card_id))[2]


def _date(value):
    try:
        day = dt.date.fromisoformat(str(value))
    except ValueError as error:
        raise ApiError("Choose a valid date.") from error
    if day.isoformat() != value or day > dt.date.today():
        raise ApiError("Use a date no later than today.")
    return value


def _result(body, submitted):
    day = _date(body.get("verified_date"))
    if day < submitted:
        raise ApiError("The returned grade cannot predate submission.")
    source = body.get("evidence")
    if body.get("confirmed") is not True or source not in SOURCES:
        raise ApiError("Confirm the returned certificate and grade against this exact copy.")
    grade = str(body.get("grade", "")).strip()
    if not re.fullmatch(r"(?:10|[1-9]|[1-8]\.5)", grade):
        raise ApiError("Choose a numeric PSA grade from 1 to 10.")
    certificate = body.get("certificate")
    if (not isinstance(certificate, str) or not re.fullmatch(r"[0-9]{7,10}", certificate.strip())
            or not int(certificate)):
        raise ApiError("Enter the 7–10 digit PSA certificate number.")
    return dict(grade=grade, certificate=certificate.strip(), verified_date=day, evidence=source,
                verification="operator_confirmed", recorded_at=dt.datetime.now().astimezone().isoformat())


def record(app, body):
    """Save an immutable prediction before the result. Voids keep the audit trail and allow re-entry."""
    cid = _safe_card_id(body.get("card_id"))
    action = body.get("action")
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        row, hashes, info = _context(app.library, rows, cid)
        if info["version"] != body.get("version"):
            raise ApiError(STALE, HTTPStatus.CONFLICT)
        entries = info["records"]
        sid = info["specimen_id"]
        active = next((v for v in entries if v["status"] != "voided"), None)
        update = None
        now = dt.datetime.now().astimezone().isoformat()
        if action == "submit":
            if info["blocked"]:
                raise ApiError(info["blocked"])
            if active and active["status"] == "submitted":
                raise ApiError(AT_PSA, HTTPStatus.CONFLICT)
            day = _date(body.get("submitted"))
            if active and day < active["verified_date"]:
                raise ApiError("A resubmission must follow the previous return.")
            ref = body.get("reference", "")
            if not isinstance(ref, str) or len(ref) > 80 or (ref and not ref.isprintable()):
                raise ApiError("Use a submission reference of up to 80 characters.")
            from card_grading.app_cards import for_review, photo_groups

            projection = for_review(row | {"capture_source": "photo"} if cid in photo_groups(rows) else row,
                                    evidence_checks.problem(app.library, rows, cid, grading=True))
            snap = {k: row.get(k) or "" for k in SNAPSHOT}
            if not info["ai_grade"]:
                snap.update(ai_grade="", ai_expected="", ai_probs="", ai_model="")
            snap.update(reference=ref.strip(), hashes=hashes, recorded_at=now,
                        condition_grade=str(prices.condition_grade(projection) or ""),
                        scan_grade=str(prices.scan_grade(projection) or ""))
            if row.get("triage") == "submit":
                row["triage"] = ""
                update = (columns, rows)

            def save(db):
                db.execute("INSERT INTO grading_submissions(id,specimen_id,capture_id,submitted,snapshot) "
                           "VALUES(?,?,?,?,?)", (str(uuid.uuid4()), sid, info["capture_id"], day, json.dumps(snap)))
                activity.grading_event(db, row, "Submitted to PSA", {"submitted": day, "reference": ref.strip()})
        elif action in ("return", "void"):
            if (not active or body.get("submission_id") != active["id"] or
                    (action == "return" and active["status"] != "submitted")):
                raise ApiError(STALE, HTTPStatus.CONFLICT)
            if cid != active["card_id"]:
                raise ApiError("Open the original submitted scan to update this record.")
            if action == "return":
                if info["blocked"]:
                    raise ApiError(info["blocked"])
                result = _result(body, active["submitted"])

                def save(db):
                    key = "psa:" + result["certificate"].lstrip("0")
                    db.execute("UPDATE grading_submissions SET result=?, certificate_key=? WHERE id=?",
                               (json.dumps(result), key, active["id"]))
                    activity.grading_event(db, row, "Recorded PSA " + result["grade"],
                                           {k: result[k] for k in ("certificate", "verified_date", "evidence")})
            else:
                if body.get("confirmed") is not True:
                    raise ApiError("Confirm that this submission should be voided.")

                def save(db):
                    db.execute("UPDATE grading_submissions SET voided_at=? WHERE id=?", (now, active["id"]))
                    activity.grading_event(db, row, "Voided PSA submission", {"submitted": active["submitted"]})
        else:
            raise ApiError("Choose submit, return or void.")
        try:
            catalogue.commit_review(app.library, save, update)
        except sqlite3.IntegrityError as error:
            raise ApiError("This PSA certificate or open submission is already recorded.",
                           HTTPStatus.CONFLICT) from error
        return _context(app.library, rows, cid)[2]
