"""Review unassigned cards against the local checklist without changing saved identities."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path

from card_grading import (
    activity,
    capture,
    capture_quality,
    catalogue,
    checklist_search,
    dashboard,
    duplicates,
    grader,
    identify,
    identity_drafts,
    match_evidence,
    page_history,
    pricedb,
    prices,
    protection,
    reader_images,
    rescan_center,
    scanner_evidence,
    sets,
    specimens,
)
from card_grading.app_cards import (
    CODE_FIELDS,
    clean_field,
    intact_sources,
    measure_centering,
    measurement_groups,
    remeasure_groups,
    same_card,
)
from card_grading.app_settings import (
    MAX_FIELD_LENGTH,
    READER_MODEL,
    READER_URL,
    STEP_READ,
    ApiError,
    Job,
    _safe_card_id,
    read_catalogue,
)
from card_grading.checklist_search import checklist_key, name_key

CONFLICT = "This card changed. Refresh and check both sides before confirming."
SIZE_WARNING = match_evidence.SIZE_WARNING
READ_FIELDS = (*CODE_FIELDS, "team", "player_position", "identify_note", "read_front", "read_back", "read_number",
               "read_warning")


def linked_owners(rows: list[dict], card_ids: set[str]) -> set[str]:
    """Expand ``card_ids`` to include every scan confirmed as the same physical card."""
    if not card_ids:
        return set()
    originals = specimens.original_cards(rows)
    roots = {originals[cid]["card_id"] for cid in card_ids if cid in originals}
    return set(card_ids) | {cid for cid, root in originals.items() if root["card_id"] in roots}


def measured_targets(rows: list[dict], changed: set[str], shared_before: set[str]) -> set[str]:
    """Return cards whose measurements ``remeasure_groups`` actually refreshed."""
    if not changed:
        return set()
    groups = same_card(rows)
    affected = changed | {scan["card_id"] for cid in changed for scan in groups.get(cid, ())}
    measured_groups = measurement_groups(rows)
    measured = set()
    for row in rows:
        cid = row["card_id"]
        if (cid not in affected or cid in shared_before or not row.get("front_file")
                or protection.held(row) or capture.pair_flagged(row) or match_evidence.pair_hold(row)):
            continue
        measured.add(cid)
        for peer in measured_groups.get(cid, ()):
            if peer["card_id"] not in shared_before and not match_evidence.pair_hold(peer):
                measured.add(peer["card_id"])
    return measured


def commit_guard(library: Path, rows: list[dict], subjects: set[str], *,
                 observed: reader_images.ReadPair | None = None, edited=None,
                 reviewed: tuple[tuple[dict, str], ...] = ()):
    """Recheck shared ownership, edited media, and observed pair evidence right before SQLite commit."""
    guarded = set(subjects)
    paths = tuple(edited) if edited else ()
    if not guarded and not paths and observed is None and not reviewed:
        return None

    def verify() -> None:
        if guarded:
            activity.require_unshared(library, rows, guarded)
        if paths:
            activity.require_editable(library, paths, rows, subjects=guarded or None)
        # A working face can be replaced in place without acquiring a second
        # owner. Use the pre-edit fields, since confirming changes the identity.
        for row, expected in reviewed:
            if identity_drafts.signature(library, row) != expected:
                raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        if observed is not None:
            observed.recheck()

    return verify


def _eligible(library, row: dict, *, checklist=None) -> bool:
    return duplicates.original(row) and (
        not row.get("card_code") or capture_quality.pair_flagged(row)
        or bool(match_evidence.pair_hold(row)) or bool(_saved_conflict(library, row))
        or bool(row.get("inherited_set") and sets.product_warning(row, checklist or sets.load_checklist(library))))


def _saved_conflict(library, row: dict) -> str:
    """A code or a second reading cannot silently clear a dispute on the recorded faces."""
    if row.get("read_by") != identify.BY_HAND and row.get("card_code"):
        return _pair_problem(row) or reader_images.previous_pair_issue(library, row)
    return ""


def _pair_problem(reading: dict, size: str = "") -> str:
    """A conflict needs an explicit check even if a checklist entry fits one of the scans."""
    if size == "conflict" or reading.get("read_warning") == SIZE_WARNING:
        return SIZE_WARNING
    if capture_quality.pair_flagged(reading):
        return capture_quality.PAIR
    return match_evidence.pair_hold(reading)


def _warning(reading: dict) -> str:
    return _pair_problem(reading) or reading.get("read_warning") or reading.get("identify_note") or ""


def _reading(row: dict, record: dict) -> dict:
    # Staging a new text suggestion cannot silently dismiss an earlier pairing warning.
    return (record.get("reading") or row) | {"capture_checks": row.get("capture_checks") or "",
                                             "note": row.get("note") or ""}


def needs_pair_check(library, row: dict, *, records=None) -> bool:
    """Check before the first field edit, while staged evidence still matches the original row."""
    if _saved_conflict(library, row):
        return True
    if not _eligible(library, row) and not (row.get("duplicate") == duplicates.RESCAN and not row.get("card_code")):
        return False
    record = identity_drafts.current(library, row, identity_drafts.records(library) if records is None else records)
    return bool(_pair_problem(_reading(row, record), match_evidence.scan_size(library, row)))


def retain_pair_check(library, row: dict) -> None:
    """Turning or swapping the same two images expires a draft without resolving a disputed pair."""
    if capture_quality.pair_flagged(row) or not needs_pair_check(library, row):
        return
    checks = json.loads(row.get("capture_checks") or "[]")
    row["capture_checks"] = json.dumps([*checks, {"code": "pair", "side": ""}])
    prices.forget_prices(row)


def _item(library, row: dict, record: dict, size: str | None = None) -> dict:
    reading = _reading(row, record)
    # Staged readings already carry the size check. A collector can also search
    # and confirm a card manually before a reader has ever seen it.
    if size is None and not record.get("reading"):
        size = match_evidence.scan_size(library, row)
    status = "waiting"
    if record.get("later"):
        status = "later"
    elif (record.get("reading") or row.get("identify_note") or row.get("read_by") == identify.BY_HAND
          or match_evidence.pair_hold(row)):
        status = "suggested" if record.get("suggestions") and not _warning(reading) else "review"
    check = _saved_conflict(library, row)
    if check and status == "waiting":
        status = "review"
    return {"card_id": row["card_id"], "status": status, "version": identity_drafts.version(library, row, record),
            "check_pair": bool(check or _pair_problem(reading, size or "")),
            "read": bool(record.get("reading")), "can_read": row.get("read_by") != identify.BY_HAND}


def _hold_shared(item: dict) -> None:
    item.update(status="review", check_pair=True, pair_hint=activity.SHARED_SCAN, can_read=False, shared_image=True)


def queue(library, rows: list[dict], views: list[dict], *, guide=None, shared: set[str] | None = None) -> dict:
    saved = identity_drafts.records(library)
    shared = activity.shared_images(library, rows) if shared is None else shared
    items, confirmed = [], 0
    checklist = None
    for row, view in zip(rows, views, strict=True):
        # A later checklist can reveal a rival series even after a successful price lookup.
        if checklist is None and row.get("inherited_set") and row.get("card_code"):
            checklist = sets.load_checklist(library)
        if not _eligible(library, row, checklist=checklist):
            rec = saved.get(row["card_id"], {})
            if rec.get("confirmed") and rec["confirmed"] == row.get("card_code") and (
                    rec.get("stamp") == row.get("scanned_at") and duplicates.original(row)):
                confirmed += 1
            continue
        record = identity_drafts.current(library, row, saved)
        item = _item(library, row, record)
        if row["card_id"] in shared:
            _hold_shared(item)
        else:
            if item["status"] == "suggested":
                if checklist is None:
                    checklist = sets.load_checklist(library)
                if sets.product_warning(row | _reading(row, record), checklist):
                    item["status"] = "review"
            if guide and item["check_pair"]:
                if clue := checklist_conflict(guide, _reading(row, record)):
                    item["pair_hint"] = clue
            if issue := reader_images.previous_pair_issue(library, row):
                item["pair_hint"] = issue
                view["identify_note"] = issue
        items.append(item)
        if record or item["check_pair"]:
            view.update(unread=False, needs_look=True)
    return {"confirmed": confirmed, "items": items}


def _find(app, rows: list[dict], cid: str, *, version: str | None = None) -> tuple[dict, dict, str]:
    row = next((r for r in rows if r["card_id"] == cid and _eligible(app.library, r)), None)
    if not row:
        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    record = identity_drafts.records(app.library).get(cid, {})
    signature = identity_drafts.signature(app.library, row)
    if record.get("signature") != signature:
        record = {}
    if version is not None and version != identity_drafts.version_for(signature, record):
        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    return row, record, signature


def checklist_conflict(guide, reading: dict) -> str:
    """Prioritize exact, distinct entries in one set. Never infer a swap from this hint."""
    front, back = (name_key(reading.get("read_" + face) or "") for face in ("front", "back"))
    number = (reading.get("read_number") or "").strip().lstrip("#").lower()
    year, maker, _ = prices._key(reading)
    if not all((front, back, number, year, maker)) or front == back:
        return ""
    try:
        index = checklist_search.index(guide()[0])
    except (ApiError, OSError):
        return ""  # Comparing the scans still works when set lists are unavailable.
    match = index.get((year, maker, number, back))
    if not match:
        return ""
    alternatives = {key[2] for key in index.by_name.get(front, ()) if key[:2] == (year, maker)}
    if len(alternatives) != 1 or number in alternatives or "" in alternatives:
        return ""
    return (f"{year} {identify._title(match['brand'])} checklist · Front name matches "
            f"#{next(iter(alternatives)).upper()}. Back name and number match #{number.upper()}.")


def _reader_suggestions(app, reading: dict, size: str) -> list[dict]:
    """A connected reader supplies text, not a ranked list. Require an exact local match."""
    if _warning(reading) or not reading.get("read_front") or not reading.get("read_number"):
        return []
    year, brand, number, name = checklist_key(reading)
    guide = checklist_search.index(app.guide()[0])
    base = brand.removesuffix(sets.MINI_SET)
    mini = (year, base + sets.MINI_SET, number, name)
    if brand.endswith(sets.MINI_SET) and size != "mini":
        return []
    if (twins := match_evidence.size_listings(reading, sets.load_checklist(app.library))) and not twins.get(size):
        return []
    if mini in guide and not size:
        # A photograph cannot distinguish the standard set from its Mini edition.
        return []
    match = guide.get(mini if size == "mini" else (year, base, number, name))
    return [{field: match[field] for field in CODE_FIELDS}] if match else []


def cleanup_clue(app, rows: list[dict], row: dict, records: dict, *, shared: set[str] | None = None) -> dict | None:
    """Preview the same first option as Identify, only with a unique printed clue in the box's set.

    A misread statistic or team can trigger a pair check. Give the collector a number to look for,
    without favoring one side of a real conflict or preselecting anything for confirmation.
    """
    if row["card_id"] in (activity.shared_images(app.library, rows) if shared is None else shared):
        return None
    draft = identity_drafts.current(app.library, row, records)
    if not draft.get("reading") or capture_quality.pair_flagged(row):
        return None
    reading = _reading(row, draft)
    hint = match_evidence.box_hint(rows, row)
    if (not hint or reading.get("read_warning") == SIZE_WARNING
            or (reading.get("read_warning") or "").startswith(prices.NOTE_PRODUCT)):
        return None
    size = match_evidence.scan_size(app.library, row)
    if size == "conflict" or checklist_conflict(app.guide_at_hand, reading):
        return None
    try:
        index = checklist_search.index(app.guide_at_hand()[0])
        checklist = sets.load_checklist(app.library)
        if sets.product_warning(row | reading, checklist):
            return None
    except (ApiError, OSError, sets.SetError):
        return None
    options = checklist_search.candidates(index, row, draft, hint, size, "")
    if not options:
        return None
    best = options[0]
    key = checklist_key(best)
    year, maker, number, _ = key
    if key[:2] != prices._key(hint)[:2] or not number:
        return None
    if maker.endswith(sets.MINI_SET) != (size == "mini"):
        return None
    if (twins := match_evidence.size_listings(best, checklist)) and not twins.get(size):
        return None
    if not size and (year, maker + sets.MINI_SET, number, key[3]) in index:
        return None
    printed = (reading.get("read_number") or "").strip().lstrip("#").lower()
    names = [name_key(reading.get("read_" + face) or "") for face in ("front", "back")]
    # A team or rookie title can occur several times. A printed number can narrow
    # those choices, but must never override a name that points to a different card.
    faces = [{k for k in index.by_name.get(name, ()) if k[:2] == key[:2]} for name in names]
    if printed:
        if printed != number or any(face and key not in face for face in faces):
            return None
        matches = {k for k in index.by_number.get(printed, ()) if k[:2] == key[:2]}
    else:
        matches = set.union(*faces)
    if matches != {key}:
        return None
    return {field: best[field] for field in CODE_FIELDS}


def detail(app, card_id: str, query: str = "") -> dict:
    cid = _safe_card_id(card_id)
    _, rows = read_catalogue(app.library)
    row, record, _ = _find(app, rows, cid)
    return describe(app, rows, row, record, query)


def describe(app, rows, row, record, query: str = "", *, shared: set[str] | None = None) -> dict:
    """Rank one reading using the caller's snapshot of the whole library."""
    cid = row["card_id"]
    reading = _reading(row, record)
    shared = activity.shared_images(app.library, rows) if shared is None else shared
    is_shared = cid in shared
    hint, size = match_evidence.box_hint(rows, row), match_evidence.scan_size(app.library, row)
    options = ([] if is_shared and not query else checklist_search.candidates(
        checklist_search.index(app.guide()[0]), row, record, hint, size, query.strip()[:120]))
    warning = activity.SHARED_SCAN if is_shared else (
        reader_images.previous_pair_issue(app.library, row)
        or checklist_conflict(app.guide, reading) or _warning(reading))
    if not warning and (record.get("reading") or row.get("inherited_set")):
        warning = sets.product_warning(row | reading, sets.load_checklist(app.library))
    if not is_shared and size == "conflict":
        warning = SIZE_WARNING
    if not warning and not options and not query:
        warning = "No checklist match yet. Search by player or #number, or enter the identity."
    fields = {k: reading.get(k) or row.get(k) or "" for k in CODE_FIELDS}
    item = _item(app.library, row, record, size)
    if is_shared:
        _hold_shared(item)
        item.update(activity.shared_detail(activity.image_conflicts(app.library, rows), cid))
    if warning.startswith(prices.NOTE_PRODUCT) and item["status"] == "suggested":
        item["status"] = "review"
    quick = None
    if options and not query and not warning and item["status"] == "suggested" and not item["check_pair"]:
        # Only expose a one-tap confirmation when the leading choice also fits unique
        # printed evidence. Keep the normal editor available for all other readings.
        matches = _reader_suggestions(app, reading, size)
        if matches and checklist_key(matches[0]) == checklist_key(options[0]):
            _, _, number, player = checklist_key(matches[0])
            printed = (reading.get("read_number") or "").strip().lstrip("#").lower()
            if printed == number and player and name_key(reading.get("read_front") or "") == player:
                quick = matches[0]
    # The format-1 checklist can display a comparative quote for a shared number.
    # Preview the exact hand-confirmed choice for both search and Quick Review.
    if options:
        try:
            with pricedb.SqliteGuide(app.library) as guide:
                for option in options:
                    projected = option | {"read_by": identify.BY_HAND, "miscut": row.get("miscut"),
                                          "card_code": identify.card_code(*(option[k] for k in CODE_FIELDS))}
                    option["ungraded"] = (row.get("price_ungraded") or "" if row.get("price_product") == prices.BY_HAND
                                          else prices.guide_prices(projected, guide)["price_ungraded"])
        except pricedb.PriceDbError:
            for option in options:
                option["ungraded"] = ""
    clue = None
    if (not query and not is_shared and not warning.startswith(prices.NOTE_PRODUCT)
            and (item["check_pair"] or item["status"] == "review")):
        clue = cleanup_clue(app, rows, row, {cid: record}, shared=shared)
    return item | {"quick": quick, "clue": clue,
        "fields": fields, "candidates": options, "box_hint": hint or None, "size": size,
        "warning": warning or "", "source": record.get("source", ""), "facts": match_evidence.facts(reading),
        "front_rotation": record.get("front_rotation", 0), "back_rotation": record.get("back_rotation", 0)}


def _record(app, row: dict, reading: dict, source: str, suggestions: list | None, rotations: tuple = (0, 0), *,
            previous: dict | None = None) -> dict:
    fields = {k: " ".join(str(reading.get(k) or "").split())[:200] for k in READ_FIELDS}
    size = match_evidence.scan_size(app.library, row)
    if size == "conflict":
        fields["read_warning"] = SIZE_WARNING
    elif source == "Apple Vision" and reading.get("evidence"):
        proof = reading["evidence"]
        cleaned = {key: fields["read_" + key] for key in ("front", "back", "number", "warning")}
        conflict = match_evidence.device_conflict(row | fields, proof | cleaned, fields["identify_note"])
        if conflict:
            fields["read_warning"] = conflict
    elif reading.get("read_source") == "reader":
        if conflict := match_evidence.face_conflict(row | fields | {"read_source": "reader"}):
            fields["read_warning"] = conflict
    original = _reading(row, previous or {})
    if prior := _pair_problem(original):
        # A new dispute or a known gap can change the repair plan. Keep
        # those observations together. A matching suggestion alone cannot
        # replace the last independent evidence of a conflicting pair.
        conflict = _pair_problem(fields)
        new_pair = conflict and fields["read_front"] and (fields["read_back"] or fields["read_number"])
        missing = (capture.MISSING_PAGE in (row.get("note") or "") and fields["read_front"]
                   and not (fields["read_back"] or fields["read_number"]))
        fields["read_warning"] = conflict or prior
        if not new_pair and not missing and match_evidence.pair_hold(original):
            for key in ("read_front", "read_back", "read_number"):
                fields[key] = original.get(key) or ""
    if not _pair_problem(fields):
        checklist = sets.load_checklist(app.library)
        if warning := sets.product_warning(row | fields, checklist):
            fields["read_warning"] = warning
        elif identify.paired_name(fields) and (brand := sets.sport_match(row | fields, checklist)):
            fields["brand"] = brand
    if suggestions is None:
        suggestions = _reader_suggestions(app, fields, size)
    return {"signature": identity_drafts.signature(app.library, row), "reading": fields, "source": source,
            "suggestions": suggestions, "front_rotation": rotations[0], "back_rotation": rotations[1]}


def _stage(app, options: dict, row: dict, previous: dict | None = None) -> dict:
    if row.get("read_by") == identify.BY_HAND:
        raise ApiError("Keep the hand-entered fields. Edit them directly to finish.", HTTPStatus.CONFLICT)
    reading = options.get("reading")
    suggestions = options.get("suggestions", [])
    if not isinstance(reading, dict) or not isinstance(suggestions, list) or len(suggestions) > 5:
        raise ApiError("Choose up to five checklist suggestions.")
    proof = reading.get("evidence") or {}
    if not isinstance(proof, dict):
        raise ApiError("Check the two face readings.")
    candidates = []
    for option in suggestions:
        if not isinstance(option, dict):
            raise ApiError("A checklist card was expected.")
        candidates.append({k: clean_field(k, option.get(k) or "") for k in CODE_FIELDS})
    angles = tuple(options.get(f"{s}_rotation", 0) for s in ("front", "back"))
    if any(n not in (0, 90, 180, 270) for n in angles):
        raise ApiError("Check the scan orientation.")
    observed = reading | {"read_front": proof.get("front"), "read_back": proof.get("back"),
                          "read_number": proof.get("number"), "read_warning": proof.get("warning")}
    return _record(app, row, observed, "Apple Vision", candidates, angles, previous=previous)


def _device_pair(options: dict) -> dict:
    """This explicit review operation has no identity, price, link or image-edit controls."""
    allowed = {"review_only", "_version", "version", "device_review_version", "reading", "suggestions",
               "front_rotation", "back_rotation"}
    if options.get("review_only") is not True or options.keys() - allowed:
        raise ApiError("Choose review only to check the two scans.")
    reading = options.get("reading")
    required = {*CODE_FIELDS, "identify_note", "read_by", "evidence"}
    if (not isinstance(reading, dict) or not required <= reading.keys()
            or reading.keys() - required - {"team", "player_position"}):
        raise ApiError("Include the reading and evidence from both scans.")
    proof = reading["evidence"]
    fields = {"front", "back", "number", "warning"}
    if (not isinstance(proof, dict) or proof.keys() != fields | {"sure", "twin"}
            or not all(isinstance(proof[k], bool) for k in ("sure", "twin"))
            or not all(isinstance(v, str) and len(v) <= MAX_FIELD_LENGTH for v in
                       [*(reading[k] for k in reading if k != "evidence"), *(proof[k] for k in fields)])):
        raise ApiError("Check the front and back readings.")
    by = reading["read_by"].strip()
    if not by or by.lower() == identify.BY_HAND:
        raise ApiError("Include the device that read the scans.")
    suggestions = options.get("suggestions", [])
    if (not isinstance(suggestions, list) or len(suggestions) > 5
            or any(not isinstance(item, dict) or item.keys() != set(CODE_FIELDS)
                   or not all(isinstance(v, str) and v.strip() for v in item.values()) for item in suggestions)):
        raise ApiError("Include up to five checklist cards.")
    if any(type(options.get(side + "_rotation", 0)) is not int for side in ("front", "back")):
        raise ApiError("Check the scan orientation.")

    def printed(data, keys):
        values = {k: identify._printed(data, k) for k in keys}
        return {k: "" if text.strip(".") == "?" else text for k, text in values.items()}

    # An OCR placeholder must neither create a mismatch nor become a printed fact.
    return reading | printed(reading, CODE_FIELDS) | {
        "evidence": proof | printed(proof, ("front", "back", "number"))}


def _retire_disputed_quote(row: dict, record: dict) -> bool:
    """Retire guide prices. Hide unattributed amounts until reconciled without erasing the saved values."""
    if row.get("price_product") == prices.BY_HAND or not prices.disputed_reading(record):
        return False
    if not row.get("price_product"):
        if not any(row.get(k) for k in (*prices.PRICE_FIELDS, "price_dearest")) or row.get("price_binding") == "review":
            return False
        row["price_binding"] = "review"
        return True
    prices.forget_prices(row)
    return True


def stage_device_pair(app, card_id: str, options: dict, library_key: str | None, *,
                      observed: reader_images.ReadPair | None = None) -> dict:
    """Stage a disputed pair with one undoable receipt, never using the ordinary adoption path."""
    cid = _safe_card_id(card_id)
    reading = _device_pair(options)
    with app.lock:
        app._require_idle_writer()
        if library_key != dashboard.source(app.library)["key"]:
            raise ApiError("Reconnect to the library before saving this review.", HTTPStatus.CONFLICT)
        columns, rows = read_catalogue(app.library)
        row = next((r for r in rows if r["card_id"] == cid), None)
        if (not row or row.get("card_code") or row.get("read_by") == identify.BY_HAND
                or row.get("duplicate") == duplicates.RESCAN or capture.pair_flagged(row)
                or match_evidence.pair_hold(row) or identity_drafts.current(
                    app.library, row, identity_drafts.records(app.library, ids=[cid]))):
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        activity.check_version(row, options.get("_version") or "")
        guarded = linked_owners(rows, {cid})
        activity.require_unshared(app.library, rows, guarded)
        pending = duplicates.pending(row)
        if pending:
            fresh = "version" not in options and options.get("device_review_version") == identity_drafts.signature(
                app.library, row)
        else:
            fresh = "device_review_version" not in options and options.get("version") == identity_drafts.version(
                app.library, row, {})
        root = app.library.resolve()
        images = [root / (row.get(side + "_file") or "") for side in ("front", "back")]
        if (not fresh or not intact_sources(app.library, row)
                or not all(p.is_relative_to(root) and p.resolve() == p and p.is_file() for p in images)
                or images[0].samefile(images[1])):
            raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
        if not match_evidence.review_conflict(reading):
            raise ApiError("The reading does not show a scan pair disagreement.")
        record = _stage(app, options | {"reading": reading}, row)
        fields = record["reading"]
        conflict = _pair_problem(fields)
        if not conflict:
            raise ApiError("Check the reading from each side before saving.")
        update = None
        if pending:
            # Matches reads facts from the capture. Do not adopt even a complete proposed player or number.
            row.update({k: fields[k] for k in ("read_front", "read_back", "read_number")})
            row.update(read_by=reading["read_by"].strip(), read_source="device", read_warning=conflict,
                       identify_note=conflict, read_size="")
            duplicates.hold(row, conflict)
            prices.forget_prices(row)
            record["signature"] = identity_drafts.signature(app.library, row)
            update = columns, rows
        elif _retire_disputed_quote(row, record):
            update = columns, rows
        change = activity.commit(app.library, "Check the scan pair", update, kind="identity", subjects=[cid],
                                 focus=cid, review=lambda db: identity_drafts.store(db, cid, record),
                                 before_commit=commit_guard(app.library, rows, guarded, observed=observed),
                                 after_record=observed.committed_images if observed else None)
        return {"card_id": cid, "review_only": True, "check_pair": True, "confirmed": False, "activity_id": change}


def hold_device_read(app, row: dict, reading: dict, rotations: dict, conflict: str = "", *, snapshot,
                     observed: reader_images.ReadPair | None = None) -> None:
    """Remember rejected evidence on an unassigned card without adopting fields or rotating images.

    Caller holds the writer lock and has already protected manual entries and active drafts.
    """
    if row.get("card_code") or not _eligible(app.library, row):
        return
    cid = row["card_id"]
    record = _stage(app, {"reading": reading, **{key + "_rotation": n for key, n in rotations.items()}}, row)
    if conflict:
        record["reading"]["read_warning"] = conflict
    pair = conflict or _pair_problem(_reading(row, record))
    if pair or record["reading"]["read_warning"].startswith(prices.NOTE_PRODUCT):
        title = "Check the scan pair" if pair else "Check the set"
        update = snapshot if _retire_disputed_quote(row, record) else None
        rows = snapshot[1]
        guarded = linked_owners(rows, {cid})
        activity.commit(app.library, title, update, kind="identity", subjects=[cid], focus=cid,
                        review=lambda db: identity_drafts.store(db, cid, record),
                        before_commit=commit_guard(app.library, rows, guarded, observed=observed),
                        after_record=observed.committed_images if observed else None)


def apply_identity(app, row, record, fields, *, checked_pair=False):
    """Change a validated row in memory. The caller reconciles copy links and commits once."""
    size = match_evidence.scan_size(app.library, row)
    if issue := reader_images.working_pair_issue(app.library, row):
        raise ApiError(issue + " Correct the images in Scan repair before confirming.")
    if (_saved_conflict(app.library, row) or _pair_problem(_reading(row, record), size)) and checked_pair is not True:
        raise ApiError("Check that both scans belong to this physical card before confirming.")
    if not isinstance(fields, dict) or set(fields) != set(CODE_FIELDS):
        raise ApiError("Enter year, maker, number and player.")
    cleaned = {key: clean_field(key, fields[key]) for key in CODE_FIELDS}
    code = identify.card_code(*(cleaned[key] for key in CODE_FIELDS))
    if not code:
        raise ApiError("Enter year, maker, number and player.")
    keep_prices = row.get("price_product") == prices.BY_HAND and all(
        row.get(key) == value for key, value in cleaned.items())
    # A confirmed draft must retain its matching evidence for price refreshes.
    reading = record.get("reading") or {}
    if identify.paired_name(reading | cleaned):
        row.update({field: reading[field] for field in ("read_front", "read_back", "read_number")})
    row.update(cleaned, read_by=identify.BY_HAND, card_code=code, identify_note="", read_warning="")
    if row.get("inherited_set"):
        row["inherited_set"] = ""
    if capture.MISSING_PAGE in (row.get("note") or ""):
        row["note"] = "; ".join(part for part in row["note"].split("; ")
                                 if not part.startswith(capture.MISSING_PAGE))
    if row.get("capture_checks"):
        checks = [{"code": i["code"], "side": i["side"]} for i in capture_quality.recorded(row)
                  if i["code"] != "pair"]
        row["capture_checks"] = json.dumps(checks) if checks else ""
    if not keep_prices:
        prices.forget_prices(row)
        prices.price_row(row, app.library)
    row["alert"] = identify.alert_for(row, identify.load_watchlist(app.library))
    return {"confirmed": code, "stamp": row.get("scanned_at")}


def refresh_links(library, rows) -> set[str]:
    if detached := duplicates.mark_same_codes(rows):
        remeasure_groups(library, rows, detached)
    return detached


def decide(app, options: dict, *, observed: reader_images.ReadPair | None = None, repeated=False) -> dict:
    action = options.get("action")
    cid = _safe_card_id(options.get("card_id"))
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        row, record, signature = _find(app, rows, cid, version=options.get("version") or "")
        reviewed = ((row.copy(), signature),)
        if action in ("stage", "confirm"):
            guarded = linked_owners(rows, {cid})
            activity.require_unshared(app.library, rows, guarded)
        elif action in ("later", "resume"):
            guarded = {cid}
            activity.require_unshared(app.library, rows, guarded)
        update = None
        if action == "stage":
            record = _stage(app, options, row, record)
            if repeated:
                record["source"] = "Image check"
            if _retire_disputed_quote(row, record):
                update = columns, rows
        elif action in ("later", "resume"):
            record = record | {"signature": identity_drafts.signature(app.library, row), "later": action == "later"}
        elif action == "confirm":
            from card_grading import copy_positions

            copy_positions.check_change(app.library, rows, {cid})
            record = apply_identity(app, row, record, options.get("fields"), checked_pair=options.get("checked_pair"))
            shared_before = activity.shared_images(app.library, rows)
            detached = refresh_links(app.library, rows)
            measured = measured_targets(rows, detached, shared_before)
            guarded |= linked_owners(rows, {cid} | measured)
            update = columns, rows
        else:
            raise ApiError("Choose a suggestion, edit details or review later.")
        title = {"confirm": "Confirmed identity", "later": "Saved for later", "resume": "Resumed identification",
                 "stage": "Check repeated image" if repeated else "Read scans on device"}[action]
        change = activity.commit(app.library, title, update, kind="identity", subjects=[cid], focus=cid,
                                 review=lambda db: identity_drafts.store(db, cid, record),
                                 before_commit=commit_guard(app.library, rows, guarded, observed=observed,
                                                            reviewed=reviewed),
                                 after_record=observed.committed_images if observed else None)
        return {"card_id": cid, "activity_id": change, "confirmed": action == "confirm",
                "price": row.get("price_ungraded") or "", "price_note": row.get("price_note") or ""}


def read_missing(app, options: dict) -> dict:
    """Generate drafts only. Recheck each identity, both scans and the collector's latest decision at commit."""
    app.require_external_services()
    batch = str(options.get("batch") or "").strip()
    cid = _safe_card_id(options["card_id"]) if options.get("card_id") else ""

    def work(job: Job) -> str:
        _, rows = read_catalogue(app.library)
        saved = identity_drafts.records(app.library)
        todo = []
        shared = linked_owners(rows, activity.shared_images(app.library, rows))
        if cid in shared:
            raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
        for row in rows:
            if (row["card_id"] in shared or (cid and row["card_id"] != cid) or (batch and row["batch"] != batch)
                    or row.get("read_by") == identify.BY_HAND or row.get("card_code")):
                continue
            if not _eligible(app.library, row) and not (
                    cid and duplicates.pending(row) and not match_evidence.pair_hold(row)):
                continue
            record = identity_drafts.current(app.library, row, saved)
            if not cid and (record or row.get("identify_note")) and not record.get("needs_read"):
                continue
            todo.append((row, identity_drafts.version(app.library, row, record)))
        if not todo:
            return "No missing identities to read here."
        if not app.reader_state(refresh=True)["reachable"]:
            raise ApiError("The reader is offline. Search the checklist or read on a connected Apple device.")
        settings = app.settings()
        job.stoppable = True
        job.at(STEP_READ, 0, len(todo))
        kept = changed = 0
        for index, (row, version) in enumerate(todo):
            if job.stop.is_set():
                break
            found = {}
            reading, _, problem = identify._identify_row(row | {"_review_only": True}, app.library,
                                                         settings[READER_URL], settings[READER_MODEL], None, False,
                                                         found=found)
            if reading is None:
                job.went_wrong(problem or "The reader did not answer.")
                break
            key = row["card_id"]
            app.await_guide()
            with app.lock:
                columns, latest = read_catalogue(app.library)
                now = next((r for r in latest if r["card_id"] == key), None)
                records = identity_drafts.records(app.library)
                current = identity_drafts.current(app.library, now, records) if now else {}
                if (not now or bool(linked_owners(latest, {key}) & activity.shared_images(app.library, latest))
                        or identity_drafts.version(app.library, now, current) != version
                        or now.get("card_code") or now.get("read_by") == identify.BY_HAND):
                    changed += 1
                elif duplicates.pending(now):
                    # A targeted second scan has its own comparison screen and stays out of inventory.
                    # The feeder's opposite edge can leave the new capture upside down.
                    # Turn only this scan, after checking it has not changed since the read.
                    angles = {side: angle for side, angle in zip(("front", "back"), found.get(key, (0, 0)), strict=True)
                              if angle and now.get(side + "_file")}
                    reading.update(sets.as_listed(now | reading, sets.load_checklist(app.library)))
                    if conflict := match_evidence.pair_hold(now | reading):
                        duplicates.hold(now, conflict)
                        prices.forget_prices(now)
                        angles = {}
                    with activity.media(app.library, activity.image_paths([now], angles),
                                        keep=False, editing=latest) as saved:
                        if angles:
                            page_history.remember(app.library, now)
                        for side, angle in angles.items():
                            if not scanner_evidence.intact_crop(app.library, now, side):
                                raise ApiError("Restore the saved scan before turning it.", HTTPStatus.CONFLICT)
                            activity.require_editable(app.library, [now[side + "_file"]], latest, subjects={key})
                            identify._turn_file(app.library, now[side + "_file"], angle)
                            scanner_evidence.record_crop(app.library, now, side)
                        if angles:
                            grader.clear_grade_from_row(now)
                            measure_centering(app.library, [now], latest)
                        prices.forget_prices(now)
                        now.update(reading)
                        if now.get("card_code"):
                            prices.price_row(now, app.library)
                        guarded = linked_owners(latest, {key})
                        catalogue.commit_review(
                            app.library, lambda db: db.execute("DELETE FROM image_recovery"), (columns, latest),
                            before_commit=commit_guard(app.library, latest, guarded, edited=saved))
                    if angles:
                        with app._thumbnails_lock:
                            app._thumbnails.clear()
                    rescan_center.join(app, job, only=key)
                    kept += 1
                else:
                    angles = tuple((-(angle or 0)) % 360 for angle in found.get(key, (0, 0)))
                    draft = _record(app, now, reading, "Card reader", None, angles, previous=current)
                    update = (columns, latest) if _retire_disputed_quote(now, draft) else None
                    guarded = linked_owners(latest, {key})
                    activity.commit(app.library, "Read scans", update, kind="identity", subjects=[key],
                                    review=lambda db, k=key, d=draft: identity_drafts.store(db, k, d),
                                    before_commit=commit_guard(app.library, latest, guarded))
                    kept += 1
            job.at(STEP_READ, index + 1, len(todo))
        prefix = "Stopped. " if job.stop.is_set() else ""
        if cid and duplicates.pending(todo[0][0]):
            return prefix + ("Check the scan in Matches." if kept else "The scan changed. Check Matches.")
        skipped = f" {changed} changed cards skipped." if changed else ""
        return prefix + f"{kept} suggestions saved for review." + skipped

    return app.start("Identify missing cards", work, writes_catalogue=False, kind="identities")
