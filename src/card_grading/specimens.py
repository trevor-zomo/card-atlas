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
from typing import NamedTuple

from card_grading import (
    activity,
    capture,
    catalogue,
    duplicates,
    evidence_checks,
    grading_plan,
    miscut,
    pricedb,
    prices,
    protection,
    scan_backing,
    scanner_evidence,
)
from card_grading.app_settings import DEFAULT_SETTINGS, ApiError, _safe_card_id, read_catalogue

STALE = "This grading record changed. Reopen Card history before saving."
AT_PSA = "This copy is already at PSA."
RETURN_CONFLICT = ("The current scans or identification do not confirm this PSA return. "
                   "Check the physical copy against the original submission in Card history.")
LINK_CONFLICT = "Linked scans have separate PSA returns. Check the copy links and each card’s history."
PENDING_CONFLICT = ("The scans or identification changed. "
                    "Check the original submission in Card history before recording a grade.")
SOURCES = ("PSA holder", "PSA grade report")
IDENTITY = ("year", "brand", "card_number", "player")
SNAPSHOT = (*IDENTITY, "card_code", "dpi", "card_id", "scanned_at", "ai_grade", "ai_expected", "ai_probs",
            "ai_model", "condition_grade", "centering_left_right", "centering_top_bottom")


def _key(row):
    return row["card_id"], row.get("scanned_at") or ""


def registry(library, rows, *, allocate=True):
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
    if missing and not allocate:
        # An eligibility check must never mint IDs. Distinct in-memory keys
        # keep unrecorded roots separate, and cannot equal a stored UUID.
        keys.update((key, (None, key)) for key in missing)
    elif missing:
        def add(db):
            db.executemany("INSERT OR IGNORE INTO capture_identities VALUES(?,?,?,?)",
                           [(cid, stamp, str(uuid.uuid4()), str(uuid.uuid4())) for cid, stamp in missing])
            keys.update(index(db.execute(query)))
        with capture.catalogue_lock(library):
            catalogue.commit_review(library, add)
    originals = original_cards(rows)
    from card_grading import copy_positions

    conflicts = copy_positions.Positions(library, rows).blocked
    result = {}
    for row in rows:
        root = row if row["card_id"] in conflicts else originals[row["card_id"]]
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


def submitted_ids(library, *, pending=False):
    return {sid for sid, in catalogue.review_data(
        library, "SELECT DISTINCT specimen_id FROM grading_submissions WHERE voided_at IS NULL"
                 + (" AND result IS NULL" if pending else ""))}


def sent_in(library, rows, *, pending=False):
    """Physical handling restrictions survive a dispute about which scans support the result."""
    owners = submitted_ids(library, pending=pending)
    if not owners:
        return set()
    links = registry(library, rows)
    sent = {v["specimen_id"] for v in links.values() if v["own_specimen_id"] in owners}
    return {cid for cid, link in links.items() if link["specimen_id"] in sent}


def at_psa(library, rows):
    """The scans of every copy that was sent to PSA and is not back: nobody can pull it or send it in again."""
    return sent_in(library, rows, pending=True)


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
        price_issues = prices.price_issues(library, relevant, catalogue_rows=rows)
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


class _Projection(NamedTuple):
    day: str = ""
    graded: dict | None = None
    conflict: str = ""
    pending: bool = False

    @property
    def status(self):
        if self.pending:
            return "submitted"
        if self.conflict:
            return "conflict"
        return "returned" if self.graded else "submitted" if self.day else ""


def _turned(library, row, side, before, after):
    """Follow only exact same-face turns in the media journal, including successive turns and Undo.

    Rotating a JPEG changes its bytes. Neither a retained original nor a refreshed crop receipt
    proves what the working image became. A replacement, reversal or exchange is never a turn.
    """
    path = row[side + "_file"]
    ends = {before, after}
    for raw, in catalogue.review_data(
            library, "SELECT payload FROM activity WHERE card_id=? AND kind='edit' "
                     "AND title IN (?, 'Read card on device') ORDER BY seq DESC",
            (row["card_id"], f"Rotated {side}")):
        try:
            event = json.loads(raw)
            new = event["images"].get(path)
            old = event["originals"].get(path)
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
            return False
        if isinstance(old, str) and old and isinstance(new, str) and new in ends:
            ends.remove(new)
            ends.add(old)
            if len(ends) == 1:
                return True
    return False


def _identity(row):
    # The card code alone drops given names and printing qualifications.
    return pricedb.card_key(row), pricedb.printing_label(row.get("player") or "")


def _sources_match(library, row, saved, sources, graded=None):
    """A different original can yield the same crop. Older snapshots locked only the working hashes.

    For each source field use its value immediately before the first change after submission.
    Undo is a change at its own sequence number. Never infer ownership from another row's images.
    """
    if sources is None:
        return False
    if "sources" in saved:
        return sources == saved["sources"]
    cid = row["card_id"]
    changes, submitted = {}, None
    certificate = graded["certificate"] if graded else ""
    fields = {side + suffix for side in ("front", "back") for suffix in ("_original", "_input_sha256")}
    query = """SELECT a.seq,u.seq,a.kind,a.payload FROM activity_cards c JOIN activity a ON a.seq=c.seq
               LEFT JOIN activity u ON u.id=a.undone_by
               WHERE c.card_id=? AND (a.kind='grading' OR (a.kind IN ('edit','repair') AND
               (instr(a.payload,'_original"') OR instr(a.payload,'_input_sha256"')))) ORDER BY a.seq DESC"""
    for seq, undo, kind, raw in catalogue.review_data(library, query, (cid,)):
        try:
            values = json.loads(raw)["cards"][cid]["values"]
            if kind == "grading":
                # A later resubmission might have been voided. Find this return's own submission.
                if certificate:
                    if values.get("certificate", ["", ""])[1] == certificate:
                        certificate = ""
                elif submitted is None and "reference" in values:
                    submitted = seq
            elif keys := fields & values.keys():
                changes[seq] = {k: values[k][0] for k in keys}
                if undo:
                    changes[undo] = {k: values[k][1] for k in keys}
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
            return False
    if not changes:
        return True
    if submitted is None:
        return False
    previous = {}
    for seq in sorted(changes, reverse=True):
        if seq > submitted:
            previous.update(changes[seq])
    return all((row.get(k) or "") == value for k, value in previous.items())


def _supports_return(library, row, saved, graded):
    from card_grading.app_cards import intact_sources

    if (_key(row) != _key(saved) or not all(row.get(k) for k in IDENTITY) or _identity(row) != _identity(saved)
            or not intact_sources(library, row)):
        return False
    if not _sources_match(library, row, saved, _sources(library, row), graded):
        return False
    hashes = face_hashes(library, row)
    expected = saved.get("hashes") or {}
    return len(hashes) == 2 and all(expected.get(side) and (
        expected[side] == digest or _turned(library, row, side, expected[side], digest))
        for side, digest in hashes.items())


def _pending_matches(library, row, link, capture_id, saved, hashes, sources):
    """A card still away requires the unchanged submission, including both original pages."""
    return (link["capture_id"] == capture_id and _key(row) == _key(saved)
            and len(hashes) == 2 and hashes == saved.get("hashes")
            and all(saved.get(key) == (row.get(key) or "") for key in (*IDENTITY, "dpi"))
            and _sources_match(library, row, saved, sources))


def projections(library, rows, *, links=None, selected=None):
    """Project the last active submission, checking the capture that actually went to PSA.

    A confirmed rescan can share a view, never ownership of a record. An open submission takes
    precedence. Do not fall back to an older matching result or choose between different owners.
    """
    if not rows or selected is not None and not selected:
        return {}
    entries = catalogue.review_data(library, "SELECT specimen_id,capture_id,submitted,snapshot,result "
                                             "FROM grading_submissions WHERE voided_at IS NULL "
                                             "ORDER BY result IS NULL, rowid")
    if not entries:
        return {}
    if links is None:
        links = registry(library, rows, allocate=False)
    owners = {link["own_specimen_id"]: cid for cid, link in links.items()}
    wanted = {link["specimen_id"] for cid, link in links.items() if selected is None or cid in selected}
    latest, ambiguous = {}, set()
    for owner, cap, day, saved, result in entries:
        cid = owners.get(owner)
        if not cid or (sid := links[cid]["specimen_id"]) not in wanted:
            continue
        if sid in latest and latest[sid][0] != cid:
            ambiguous.add(sid)
        latest[sid] = cid, cap, day, saved, result
    owned = {cid for cid, *_ in latest.values()}
    holds = evidence_checks.holds(library, rows, owned) if owned else {}
    cards = {row["card_id"]: row for row in rows}
    current = {}
    for sid, (cid, cap, day, saved, result) in latest.items():
        if result is None:
            # Even a disputed pending record must keep the physical handling restrictions.
            row = cards[cid]
            if sid in ambiguous:
                problem = "Linked scans have separate PSA records. Check the copy links and Card history."
            elif holds.get(cid) or not _pending_matches(library, row, links[cid], cap, json.loads(saved),
                                                        face_hashes(library, row), _sources(library, row)):
                problem = PENDING_CONFLICT
            else:
                problem = ""
            current[sid] = _Projection(day, conflict=problem, pending=True)
        elif sid in ambiguous:
            current[sid] = _Projection(day, conflict=LINK_CONFLICT)
        else:
            graded = json.loads(result)
            if (cap != links[cid]["capture_id"] or holds.get(cid) in ("pair", "missing", scan_backing.POSITIONS)
                    or not _supports_return(library, cards[cid], json.loads(saved), graded)):
                current[sid] = _Projection(day, conflict=RETURN_CONFLICT)
            else:
                current[sid] = _Projection(day, graded)
    views = {}
    for cid, link in links.items():
        sid = link["specimen_id"]
        if sid not in current or selected is not None and cid not in selected:
            continue
        entry = current[sid]
        owner = latest[sid][0]
        if entry.graded and cid != owner and _identity(cards[cid]) != _identity(cards[owner]):
            entry = _Projection(entry.day, conflict=RETURN_CONFLICT)
        views[cid] = entry
    return views


def enrich(library, rows, views, settings, *, price_issues=None):
    """Tell the views of cards which copy they show, and where it is with PSA."""
    links = registry(library, rows)
    selected = {v["card_id"] for v in views}
    latest = projections(library, rows, links=links, selected=selected) if links else {}
    holds = (handling_holds(library, rows, links, settings=settings, selected=selected, price_issues=price_issues)
             if links else {})
    for view in views:
        link = links[view["card_id"]]
        entry = latest.get(view["card_id"], _Projection())
        view.update(capture_id=link["capture_id"], specimen_id=link["specimen_id"],
                    grading_status=entry.status, grading_conflict=entry.conflict)
        if reason := holds.get(view["card_id"]):
            view["feeder_hold"] = reason
        if entry.day:
            _not_raw(view, *entry)


def _not_raw(view, day, graded, conflict, pending):
    """Take back what a view says of a raw card in its box: this copy is at PSA, or came back with a grade."""
    if conflict:
        place, reason = ("At PSA · Check PSA history" if pending else "Check PSA history"), conflict
        view.update(submission_eligible=False, grading_note=reason, judged_grade="", judged_price="", ai_ev=None,
                    grading_gain="", long_grade="", long_price="", long_gain="")
        for rung in view.get("ladder", ()):
            rung["mark"] = rung["net"] = ""
        view["review_summary"].update(source="none", grade=None, interval=None, comparison=None)
    elif graded:
        place = "PSA " + graded["grade"]
        reason = f"Certificate {graded['certificate']}, checked on {graded['verified_date']}."
    else:
        place, reason = "At PSA", f"Sent on {day}. Record the returned grade in Card history."
    view.update(worth_grading=False, long_shot=False, closer_look="",
                location=view["location"] | {"title": f"{place} · {view['location']['title']}"},
                review_summary=view["review_summary"] | {"recommendation": place, "reason": reason})
    if graded or conflict:
        view["set_aside"] = "; ".join(why for why in view["set_aside"].split("; ")
                                      if not why.removeprefix("could be ").startswith(
                                          ("worth grading: about ", "Check the physical card. The quote of ")))
    if pending:
        view.update(set_aside="", triage="" if view["triage"] == "submit" else view["triage"])


def _digest(library, name, folder):
    root = library.resolve()
    try:
        rel = Path(name or "")
        path = root / rel
        if not rel.is_relative_to(folder) or ".." in rel.parts or path.resolve() != path:
            return ""
        stamp = scanner_evidence.file_stamp(path)
        digest = scanner_evidence._digest_at(path, stamp) if stamp else ""
        return digest if stamp == scanner_evidence.file_stamp(path) else ""
    except (OSError, RuntimeError, TypeError, ValueError):
        return ""


def face_hashes(library: Path, row: dict) -> dict[str, str]:
    """Read only the two faces referenced by the current library row."""
    return {side: digest for side in ("front", "back")
            if (digest := _digest(library, row.get(side + "_file"), "images"))}


def _sources(library, row):
    """Bind declared input receipts and any archived originals independently of the working crops."""
    result = {}
    for side in ("front", "back"):
        name = row.get(side + "_original") or ""
        raw = row.get(side + "_input_sha256") or ""
        digest = _digest(library, name, capture.ORIGINALS_DIR) if name else ""
        if name and (not digest or raw and raw != digest):
            return None
        if name or raw:
            result[side] = [name, raw, digest]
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
    sources = _sources(library, row)
    block = ""
    others = {v["own_specimen_id"] for v in links.values() if v["specimen_id"] == sid} - {sid}
    linked_records = others and others & submitted_ids(library)
    if conflict:
        block = "This scan has a separate grading history. Review the rescan link first."
    elif linked_records:
        block = "A linked scan of this card has its own PSA record. Review the rescan link first."
    elif not duplicates.original(row) or (row.get("same_as") and not row.get("duplicate")):
        block = "Use the original card or resolve the copy decision first."
    elif not all(row.get(k) for k in IDENTITY):
        block = "Confirm the year, maker, number and player before recording a submission."
    elif len(hashes) != 2:
        block = "Both scans are needed to identify this copy."
    elif sources is None or evidence_checks.problem(library, rows, cid):
        if any(entry["status"] == "submitted" for entry in entries):
            block = "Check the scan pair and original files against the original submission in Card history."
        else:
            block = "Check the scan pair and original files before recording a submission."
    else:
        for cap, snapshot in catalogue.review_data(
                library, "SELECT capture_id,snapshot FROM grading_submissions "
                         "WHERE specimen_id=? AND result IS NULL AND voided_at IS NULL", (sid,)):
            saved = json.loads(snapshot)
            if not _pending_matches(library, row, link, cap, saved, hashes, sources):
                block = PENDING_CONFLICT
    if linked_records or any(entry["status"] == "returned" for entry in entries):
        current = projections(library, rows, links=links, selected={cid}).get(cid)
        if current and current.conflict:
            block = current.conflict
    captures = [dict(card_id=i, capture_id=v["capture_id"]) for i, v in links.items() if v["specimen_id"] == sid]
    hold = evidence_checks.problem(library, rows, cid, grading=True)
    token = hashlib.sha256(json.dumps([activity.version(row), hashes, sources, sid, entries, link, block, hold],
                                      sort_keys=True).encode()).hexdigest()
    from card_grading.app_cards import for_review, photo_groups

    projection = for_review(row | {"capture_source": "photo"} if cid in photo_groups(rows) else row, hold)
    info = dict(specimen_id=sid, capture_id=link["capture_id"], original_card_id=link["original_card_id"],
                card_id=cid, version=token, records=entries, captures=captures, blocked=block,
                today=dt.date.today().isoformat(), ai_grade="" if block else str(prices.ai_grade(projection) or ""))
    return row, hashes, sources, info


def detail(app, card_id):
    with app.lock:
        return _context(app.library, read_catalogue(app.library)[1], _safe_card_id(card_id))[-1]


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
        row, hashes, sources, info = _context(app.library, rows, cid)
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
            snap.update(reference=ref.strip(), hashes=hashes, sources=sources, recorded_at=now,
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

        def recheck():
            # The catalogue lock cannot stop a file being replaced outside CardAtlas.
            if face_hashes(app.library, row) != hashes or _sources(app.library, row) != sources:
                raise ApiError(STALE, HTTPStatus.CONFLICT)

        try:
            catalogue.commit_review(app.library, save, update, before_commit=None if action == "void" else recheck)
        except sqlite3.IntegrityError as error:
            raise ApiError("This PSA certificate or open submission is already recorded.",
                           HTTPStatus.CONFLICT) from error
        return _context(app.library, rows, cid)[-1]
