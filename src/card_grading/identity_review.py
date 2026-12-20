"""Review unassigned cards against the local checklist without changing saved identities."""

from __future__ import annotations

import json
from collections import defaultdict
from functools import lru_cache
from http import HTTPStatus

from card_grading import (
    activity,
    capture,
    capture_quality,
    catalogue,
    duplicates,
    grader,
    identify,
    identity_drafts,
    match_evidence,
    miscut,
    prices,
    rescan_center,
    sets,
)
from card_grading.app_cards import CODE_FIELDS, clean_field, measure_centering, remeasure_groups
from card_grading.app_settings import (
    READER_MODEL,
    READER_URL,
    STEP_READ,
    ApiError,
    Job,
    _safe_card_id,
    read_catalogue,
)

CONFLICT = "This card changed. Refresh and check both sides before confirming."
SIZE_WARNING = "The two faces give different measurements. Check the card size."
READ_FIELDS = (*CODE_FIELDS, "team", "player_position", "identify_note", "read_front", "read_back", "read_number",
               "read_warning")


def _eligible(row: dict) -> bool:
    return duplicates.original(row) and (not row.get("card_code") or capture_quality.pair_flagged(row))


def _pair_problem(reading: dict, size: str = "") -> str:
    """A conflict needs an explicit check even if a checklist entry fits one of the scans."""
    if size == "conflict" or reading.get("read_warning") == SIZE_WARNING:
        return SIZE_WARNING
    if capture_quality.pair_flagged(reading):
        return capture_quality.PAIR
    return match_evidence.face_conflict(reading)


def _warning(reading: dict) -> str:
    return _pair_problem(reading) or reading.get("read_warning") or reading.get("identify_note") or ""


def _reading(row: dict, record: dict) -> dict:
    # Staging a new text suggestion cannot silently dismiss an earlier pairing warning.
    return (record.get("reading") or row) | {"capture_checks": row.get("capture_checks") or "",
                                             "note": row.get("note") or ""}


def needs_pair_check(library, row: dict) -> bool:
    """Check before the first field edit, while staged evidence still matches the original row."""
    if not _eligible(row):
        return False
    record = identity_drafts.current(library, row, identity_drafts.records(library))
    return bool(_pair_problem(_reading(row, record), match_evidence.scan_size(library, row)))


def _item(library, row: dict, record: dict, size: str | None = None) -> dict:
    reading = _reading(row, record)
    # Staged readings already carry the size check. A collector can also search
    # and confirm a card manually before a reader has ever seen it.
    if size is None and not record.get("reading"):
        size = match_evidence.scan_size(library, row)
    status = "waiting"
    if record.get("later"):
        status = "later"
    elif record.get("reading") or row.get("identify_note") or row.get("read_by") == identify.BY_HAND:
        status = "suggested" if record.get("suggestions") and not _warning(reading) else "review"
    return {"card_id": row["card_id"], "status": status, "version": identity_drafts.version(library, row, record),
            "check_pair": bool(_pair_problem(reading, size or "")),
            "read": bool(record.get("reading")), "can_read": row.get("read_by") != identify.BY_HAND}


def queue(library, rows: list[dict], views: list[dict], *, guide=None) -> dict:
    saved = identity_drafts.records(library)
    items, confirmed = [], 0
    for row, view in zip(rows, views, strict=True):
        if not _eligible(row):
            rec = saved.get(row["card_id"], {})
            if rec.get("confirmed") and rec["confirmed"] == row.get("card_code") and (
                    rec.get("stamp") == row.get("scanned_at") and duplicates.original(row)):
                confirmed += 1
            continue
        record = identity_drafts.current(library, row, saved)
        item = _item(library, row, record)
        if guide and item["check_pair"]:
            if clue := checklist_conflict(guide, _reading(row, record)):
                item["pair_hint"] = clue
        items.append(item)
        if record or item["check_pair"]:
            view.update(unread=False, needs_look=True)
    return {"confirmed": confirmed, "items": items}


def _find(app, rows: list[dict], cid: str, *, version: str | None = None) -> tuple[dict, dict]:
    row = next((r for r in rows if r["card_id"] == cid and _eligible(r)), None)
    if not row:
        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    record = identity_drafts.current(app.library, row, identity_drafts.records(app.library))
    if version is not None and version != identity_drafts.version(app.library, row, record):
        raise ApiError(CONFLICT, HTTPStatus.CONFLICT)
    return row, record


def _name(value: str) -> str:
    return " ".join(identify._words(value))


def _key(card: dict) -> tuple:
    return (*prices._key(card), _name(card["player"]))


class _Index:
    def __init__(self, data: bytes):
        self.by_key = {}
        self.by_number = defaultdict(list)
        self.by_name = defaultdict(list)
        self.by_last = defaultdict(list)
        self.search = {}
        for entry in json.loads(data)["sets"]:
            for card in entry["cards"]:
                for name in card["player"].split(sets.NAMES_SEPARATOR):
                    row = {"year": entry["year"], "brand": entry["brand"], "card_number": card["number"],
                           "player": name, "ungraded": card.get("ungraded") or ""}
                    key = _key(row)
                    if not key[3]:
                        continue
                    self.by_key[key] = row
                    self.by_name[key[3]].append(key)
                    self.by_last[key[3].split()[-1]].append(key)
                    self.by_number[key[2]].append(key)
                    self.search[key] = _name(" ".join((name, row["year"], row["brand"], row["card_number"])))


@lru_cache(maxsize=2)
def _index(data: bytes) -> _Index:
    return _Index(data)


def checklist_conflict(guide, reading: dict) -> str:
    """Prioritize exact, distinct entries in one set. Never infer a swap from this hint."""
    front, back = (_name(reading.get("read_" + face) or "") for face in ("front", "back"))
    number = (reading.get("read_number") or "").strip().lstrip("#").lower()
    year, maker, _ = prices._key(reading)
    if not all((front, back, number, year, maker)) or front == back:
        return ""
    try:
        index = _index(guide()[0])
    except (ApiError, OSError):
        return ""  # Comparing the scans still works when set lists are unavailable.
    match = index.by_key.get((year, maker, number, back))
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
    year, brand, number, name = _key(reading)
    guide = _index(app.guide()[0]).by_key
    base = brand.removesuffix(sets.MINI_SET)
    mini = (year, base + sets.MINI_SET, number, name)
    if brand.endswith(sets.MINI_SET) and size != "mini":
        return []
    if mini in guide and not size:
        # A photograph cannot distinguish the standard set from its Mini edition.
        return []
    match = guide.get(mini if size == "mini" else (year, base, number, name))
    return [{field: match[field] for field in CODE_FIELDS}] if match else []


def _candidates(index: _Index, row: dict, record: dict, hint: dict, size: str, query: str) -> list[dict]:
    """A name and a printed number outweigh box context. Always return the source of the suggestion."""
    reading = record.get("reading") or row
    front = _name(reading.get("read_front") or "")
    back = _name(reading.get("read_back") or "")
    number = (reading.get("read_number") or "").strip().lstrip("#").lower()
    names = {front, back, *(_name(s) for s in sets._names_read(row)), _name(reading.get("player") or "")} - {""}
    numbers = {number, prices._key(row)[2], prices._key(reading)[2]} - {""}
    year, maker, _ = prices._key(reading)
    context = prices._key(hint)[:2]
    listed = {_key(s): i for i, s in enumerate(record.get("suggestions") or [])}
    is_list = _name(reading.get("player") or "") == "CHECKLIST" and not query
    printed = " ".join(identify.paired_name(reading)) if not query else ""
    possible = set()
    if query:
        terms = _name(query).split()
        exact = [q[1:].lower() for q in query.split() if q.startswith("#") and len(q) > 1]
        possible = {k for k, text in index.search.items()
                    if terms and all(t in text for t in terms) and (not exact or k[2] in exact)}
    else:
        possible.update(listed)
        for value in numbers:
            possible.update(index.by_number[value])
        for name in names:
            possible.update(index.by_name[name])
            if len(name.split()) > 1:
                possible.update(index.by_last[name.split()[-1]])
    ranked = []
    for key in possible:
        # A different sport can share the year, maker and number. Restrict
        # automatic suggestions when the two scans corroborate a full name.
        if printed and (key[3] != printed or key[2] != number):
            continue
        candidate = index.by_key.get(key)
        if not candidate:
            continue
        if is_list and ("CHECKLIST" not in key[3].split() or (listed and key not in listed)):
            # A previously saved name may be the first athlete printed in the list.
            continue
        points, reasons = 0, []
        if key[3] == front:
            points += 52
            reasons.append("Name on front")
        if key[3] == back:
            points += 17
            reasons.append("Name on back")
        if key[3] in names and key[3] not in (front, back) and not is_list:
            points += 38
            reasons.append("Name matches")
        if key[2] == number:
            points += 52
            reasons.append("Number on back")
        elif key[2] in numbers:
            points += 29
            reasons.append("Number matches")
        if key in listed:
            points += [29, 13, 9, 5, 3][min(listed[key], 4)]
            reasons.append("Checklist series" if is_list else "Reader suggestion")
        if not query and not points:
            if any(sets._same_card_name(name, key[3]) for name in names):
                points += 15
                reasons.append("Similar name")
            else:
                continue
        if year == key[0]:
            points += 12
            reasons.append("Year matches")
        if maker and maker.removesuffix("mini") == key[1].removesuffix("mini"):
            points += 6
            reasons.append("Maker matches")
        if key[:2] == context:
            points += 10
            reasons.append("Common set in this box")
        if size in ("mini", "standard"):
            if key[1].endswith("mini") != (size == "mini"):
                points -= 40
                reasons.append("Size differs")
            elif size == "mini" or (key[0], key[1] + "mini", key[2], key[3]) in index.by_key:
                points += 16 if size == "mini" else 0
                reasons.append("Measured size matches")
        if query:
            if key[3] == _name(query):
                points += 100
            if key[2] == query.lower().lstrip("#"):
                points += 60
        if miscut.held(row):
            candidate = candidate | {"ungraded": ""}
        ranked.append((-points, key, candidate | {"reasons": reasons or ["Checklist search"]}))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [result for _, _, result in ranked[:(16 if query else 4)]]


def cleanup_clue(app, rows: list[dict], row: dict, records: dict) -> dict | None:
    """Preview the same first option as Identify, only with a unique printed clue in the box's set.

    A misread statistic or team can trigger a pair check. Give the collector a number to look for,
    without favoring one side of a real conflict or preselecting anything for confirmation.
    """
    draft = identity_drafts.current(app.library, row, records)
    if not draft.get("reading") or capture_quality.pair_flagged(row):
        return None
    reading = _reading(row, draft)
    hint = match_evidence.box_hint(rows, row)
    if not hint or reading.get("read_warning") == SIZE_WARNING:
        return None
    size = match_evidence.scan_size(app.library, row)
    if size == "conflict" or checklist_conflict(app.guide, reading):
        return None
    try:
        index = _index(app.guide()[0])
    except (ApiError, OSError):
        return None
    options = _candidates(index, row, draft, hint, size, "")
    if not options:
        return None
    best = options[0]
    key = _key(best)
    year, maker, number, _ = key
    if key[:2] != prices._key(hint)[:2] or not number:
        return None
    if maker.endswith(sets.MINI_SET) != (size == "mini"):
        return None
    if not size and (year, maker + sets.MINI_SET, number, key[3]) in index.by_key:
        return None
    printed = (reading.get("read_number") or "").strip().lstrip("#").lower()
    names = [_name(reading.get("read_" + face) or "") for face in ("front", "back")]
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
    row, record = _find(app, rows, cid)
    return describe(app, rows, row, record, query)


def describe(app, rows, row, record, query: str = "") -> dict:
    """Rank one reading using the caller's snapshot of the whole library."""
    cid = row["card_id"]
    reading = _reading(row, record)
    hint, size = match_evidence.box_hint(rows, row), match_evidence.scan_size(app.library, row)
    options = _candidates(_index(app.guide()[0]), row, record, hint, size, query.strip()[:120])
    warning = checklist_conflict(app.guide, reading) or _warning(reading)
    if size == "conflict":
        warning = SIZE_WARNING
    if not warning and not options and not query:
        warning = "No checklist match yet. Search by player or #number, or enter the identity."
    fields = {k: reading.get(k) or row.get(k) or "" for k in CODE_FIELDS}
    item = _item(app.library, row, record, size)
    quick = None
    if options and not query and not warning and item["status"] == "suggested" and not item["check_pair"]:
        # Only expose a one-tap confirmation when the leading choice also fits unique
        # printed evidence. Keep the normal editor available for all other readings.
        matches = _reader_suggestions(app, reading, size)
        if matches and _key(matches[0]) == _key(options[0]):
            _, _, number, player = _key(matches[0])
            printed = (reading.get("read_number") or "").strip().lstrip("#").lower()
            if printed == number and player and _name(reading.get("read_front") or "") == player:
                quick = matches[0]
    clue = None
    if not query and (item["check_pair"] or item["status"] == "review"):
        clue = cleanup_clue(app, rows, row, {cid: record})
    return item | {"quick": quick, "clue": clue,
        "fields": fields, "candidates": options, "box_hint": hint or None, "size": size,
        "warning": warning or "", "source": record.get("source", ""), "facts": match_evidence.facts(reading),
        "front_rotation": record.get("front_rotation", 0), "back_rotation": record.get("back_rotation", 0)}


def _record(app, row: dict, reading: dict, source: str, suggestions: list | None, rotations: tuple = (0, 0)) -> dict:
    fields = {k: " ".join(str(reading.get(k) or "").split())[:200] for k in READ_FIELDS}
    size = match_evidence.scan_size(app.library, row)
    if size == "conflict":
        fields["read_warning"] = SIZE_WARNING
    elif identify.paired_name(fields):
        if brand := sets.football_match(row | fields, sets.load_checklist(app.library)):
            fields["brand"] = brand
    if suggestions is None:
        suggestions = _reader_suggestions(app, fields, size)
    return {"signature": identity_drafts.signature(app.library, row), "reading": fields, "source": source,
            "suggestions": suggestions, "front_rotation": rotations[0], "back_rotation": rotations[1]}


def _stage(app, options: dict, row: dict) -> dict:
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
    return _record(app, row, observed, "Apple Vision", candidates, angles)


def apply_identity(app, row, record, fields, *, checked_pair=False):
    """Change a validated row in memory. The caller reconciles copy links and commits once."""
    size = match_evidence.scan_size(app.library, row)
    if _pair_problem(_reading(row, record), size) and checked_pair is not True:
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
    row.update(cleaned, read_by=identify.BY_HAND, card_code=code, identify_note="")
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


def refresh_links(library, rows):
    if detached := duplicates.mark_same_codes(rows):
        remeasure_groups(library, rows, detached)


def decide(app, options: dict) -> dict:
    action = options.get("action")
    cid = _safe_card_id(options.get("card_id"))
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        row, record = _find(app, rows, cid, version=options.get("version") or "")
        update = None
        if action == "stage":
            record = _stage(app, options, row)
        elif action in ("later", "resume"):
            record = record | {"signature": identity_drafts.signature(app.library, row), "later": action == "later"}
        elif action == "confirm":
            record = apply_identity(app, row, record, options.get("fields"), checked_pair=options.get("checked_pair"))
            refresh_links(app.library, rows)
            update = columns, rows
        else:
            raise ApiError("Choose a suggestion, edit details or review later.")
        title = {"confirm": "Confirmed identity", "later": "Saved for later", "resume": "Resumed identification",
                 "stage": "Read scans on device"}[action]
        change = activity.commit(app.library, title, update, kind="identity", subjects=[cid], focus=cid,
                                 review=lambda db: identity_drafts.store(db, cid, record))
        return {"card_id": cid, "activity_id": change, "confirmed": bool(update),
                "price": row.get("price_ungraded") or "", "price_note": row.get("price_note") or ""}


def read_missing(app, options: dict) -> dict:
    """Generate drafts only. Recheck each identity, both scans and the collector's latest decision at commit."""
    batch = str(options.get("batch") or "").strip()
    cid = _safe_card_id(options["card_id"]) if options.get("card_id") else ""

    def work(job: Job) -> str:
        _, rows = read_catalogue(app.library)
        saved = identity_drafts.records(app.library)
        todo = []
        for row in rows:
            if ((cid and row["card_id"] != cid) or (batch and row["batch"] != batch)
                    or row.get("read_by") == identify.BY_HAND or row.get("card_code")):
                continue
            if not _eligible(row) and not (cid and duplicates.pending(row)):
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
            with app.lock:
                columns, latest = read_catalogue(app.library)
                now = next((r for r in latest if r["card_id"] == key), None)
                records = identity_drafts.records(app.library)
                current = identity_drafts.current(app.library, now, records) if now else {}
                if (not now or identity_drafts.version(app.library, now, current) != version
                        or now.get("card_code") or now.get("read_by") == identify.BY_HAND):
                    changed += 1
                elif duplicates.pending(now):
                    # A targeted second scan has its own comparison screen and stays out of inventory.
                    # The feeder's opposite edge can leave the new capture upside down.
                    # Turn only this scan, after checking it has not changed since the read.
                    turned = False
                    for side, angle in zip(("front", "back"), found.get(key, (0, 0)), strict=True):
                        if angle and now.get(side + "_file"):
                            identify._turn_file(app.library, now[side + "_file"], angle)
                            turned = True
                    if turned:
                        grader.clear_grade_from_row(now)
                        measure_centering(app.library, [now], latest)
                        with app._thumbnails_lock:
                            app._thumbnails.clear()
                    now.update(reading)
                    now.update(sets.check_identity(now, sets.load_checklist(app.library)))
                    if now.get("card_code"):
                        prices.price_row(now, app.library)
                    catalogue.commit_review(app.library, lambda db: None, (columns, latest))
                    rescan_center.join(app, job, only=key)
                    kept += 1
                else:
                    angles = tuple((-(angle or 0)) % 360 for angle in found.get(key, (0, 0)))
                    draft = _record(app, now, reading, "Card reader", None, angles)
                    activity.commit(app.library, "Read scans", kind="identity", subjects=[key],
                                    review=lambda db, k=key, d=draft: identity_drafts.store(db, k, d))
                    kept += 1
            job.at(STEP_READ, index + 1, len(todo))
        prefix = "Stopped. " if job.stop.is_set() else ""
        if cid and duplicates.pending(todo[0][0]):
            return prefix + ("Check the scan in Matches." if kept else "The scan changed. Check Matches.")
        skipped = f" {changed} changed cards skipped." if changed else ""
        return prefix + f"{kept} suggestions saved for review." + skipped

    return app.start("Identify missing cards", work, writes_catalogue=False, kind="identities")
