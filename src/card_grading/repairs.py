"""Preview and verify face replacements and complete exchanges from one feeder load."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tempfile
import uuid
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from PIL import Image

from card_grading import (
    activity,
    capture,
    capture_quality,
    copy_positions,
    dashboard,
    duplicates,
    evidence_checks,
    grader,
    identify,
    identity_drafts,
    identity_review,
    match_evidence,
    page_history,
    page_identity,
    pairing,
    prices,
    protection,
    scan_backing,
    scanner_evidence,
    scans,
    specimens,
)
from card_grading.app_cards import (
    MEASURE_COLUMNS,
    intact_originals,
    intact_sources,
    load_places,
    media_guard_state,
    reconcile_measurement_groups,
    remeasure_groups,
    same_card,
)
from card_grading.app_settings import READER_MODEL, READER_URL, ApiError, _safe_card_id, read_catalogue
from card_grading.loads import load_key

SIDES = ("front", "back")
CHANGED = "A scan or its review changed. Reopen Scan repair and check both sides again."


def _hold_reason(row, hold):
    if hold == "pair":
        return "Check the paired faces and linked copies before grading."
    if hold == "scale" or row.get(scan_backing.COLUMN) == "scale":
        return scan_backing.SCALE_ADVICE
    if hold == "missing":
        return "Restore the original files or check the scanner receipt and image scale."
    if row.get(scan_backing.COLUMN) == "alignment":
        return "Check the order and orientation of the linked scans."
    if row.get(scan_backing.COLUMN) == "print":
        return scan_backing.PRINT_ADVICE
    return ""


def queue(rows, identities, *, holds=None, shared=()):
    """Existing scans participate without reprocessing or changing any card to open Home."""
    conflicts = {item["card_id"]: item.get("pair_hint") for item in identities["items"] if item["check_pair"]}
    items = []
    for row in rows:
        if not duplicates.original(row):
            continue
        cid = row["card_id"]
        checks = [i for i in capture_quality.recorded(row) if i["code"] != "duplicate"]
        if cid in shared:
            kind, reason = "pair", activity.SHARED_SCAN
        elif cid in conflicts or capture_quality.pair_flagged(row):
            kind, reason = "pair", conflicts.get(cid) or "Check both sides"
        elif reason := _hold_reason(row, (holds or {}).get(cid)):
            kind = "pair" if (holds or {}).get(cid) == "pair" else "quality"
        elif scan_backing.moved_pair(row):
            kind, reason = "pair", scan_backing.POSITION_ADVICE
        elif not row.get("front_file") or not row.get("back_file"):
            kind, reason = "missing", "Missing " + ("front" if not row.get("front_file") else "back")
        elif checks:
            kind, reason = "quality", checks[0]["title"]
        else:
            continue
        items.append({"card_id": cid, "kind": kind, "reason": reason})
    return sorted(items, key=lambda item: (item["kind"] != "pair", not conflicts.get(item["card_id"])))


def _original(rows, cid) -> dict:
    row = next((r for r in rows if r["card_id"] == cid), None)
    if not row:
        raise ApiError("This card is no longer in the library.", HTTPStatus.NOT_FOUND)
    if not duplicates.original(row):
        raise ApiError("Open the original card or resolve this match in Rescan Center first.", HTTPStatus.CONFLICT)
    return row


def _version(library, row, records, rows=None) -> str:
    if rows is None:
        rows = read_catalogue(library)[1]
    return identity_review.comparison_version(library, rows, row["card_id"], records=records)


def describe(app, row, records, places, *, rows=None):
    draft = identity_drafts.current(app.library, row, records)
    reading = identity_review._reading(row, draft)
    place, total = places[row["card_id"]]
    problem = identity_review._pair_problem(reading, match_evidence.scan_size(app.library, row))
    if not problem:
        from card_grading import reader_images
        problem = reader_images.previous_pair_issue(app.library, row)
    if problem and problem != identity_review.SIZE_WARNING:
        problem = identity_review.checklist_conflict(app.guide_at_hand, reading) or problem
    return {"card_id": row["card_id"], "place": place if total else 0, "total": total,
            # Use the same stored declaration as the replacement crop. The
            # library view can show an inherited hold without a persisted mark.
            "protected": protection.held(row),
            "front_file": row.get("front_file") or "", "back_file": row.get("back_file") or "",
            "image_revision": row.get("image_revision") or "",
            "version": _version(app.library, row, records, rows), "manual": row.get("read_by") == identify.BY_HAND,
            "front_name": reading.get("read_front") or "", "back_name": reading.get("read_back") or "",
            "number": reading.get("read_number") or row.get("card_number") or "",
            "front_rotation": draft.get("front_rotation", 0), "back_rotation": draft.get("back_rotation", 0),
            "warning": problem}


def _working_path(library: Path, row: dict, side: str) -> Path | None:
    rel = row.get(side + "_file")
    if not rel:
        return None
    path = activity._path(library, rel)
    if not rel.startswith("images/"):
        raise ApiError("Only a scan in this library can be repaired.")
    return path


def _bytes(library: Path, row: dict, side: str) -> bytes:
    path = _working_path(library, row, side)
    return path.read_bytes() if path and path.is_file() else b""


def _require_recovery(library: Path, selected: list[dict]) -> None:
    if any(row.get("recovery_position") and not intact_originals(library, row) for row in selected):
        raise ApiError("Restore the original recovery evidence before changing the pair.", HTTPStatus.CONFLICT)


def _can_replace(library: Path, rows: list[dict], row: dict, side: str) -> bool:
    """Preflight a retake without decoding a disputed face or reserving a destination."""
    cid = row["card_id"]
    try:
        copy_positions.check_change(library, rows, {cid})
        _require_recovery(library, [row])
        destinations = _destinations(library, rows, [row], side)
        _check_ownership(library, rows, [row], {cid: None}, side, destinations)
        # A new photo cannot be an independent partner for a retained
        # page already paired elsewhere, even if the paths are different.
        opposite = "front" if side == "back" else "back"
        retained = row.get(opposite + "_input_sha256")
        if retained and retained in capture.known_pairs([r for r in rows if r["card_id"] != cid],
                                                        include_disputed=True):
            return False
        for face in SIDES:
            _working_path(library, row, face)
        if retained and page_identity.conflicting_repair(library, rows, [row], {cid: None}, side, None):
            return False
    except (ApiError, OSError, ValueError):
        return False
    return True


def _image(data: bytes) -> Image.Image | None:
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            return image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _suggest(app, rows, load, cid, records, places):
    if not all(load_key(next(r for r in load if r["card_id"] == cid))):
        return None
    # Never propose redistributing evidence for a card already sent to PSA or sharing a file.
    protected = (specimens.sent_in(app.library, rows) | activity.shared_images(app.library, rows)) & {
        r["card_id"] for r in load}
    result = pairing.suggest(app, load, cid, records, places, protected)
    if result and result["moves"]:
        lookup = {r["card_id"]: r for r in load}
        for move in result["moves"]:
            move["target"] = describe(app, lookup[move["target_id"]], records, places, rows=rows)
        result["key"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def detail(app, card_id, around="") -> dict:
    with app.lock:
        _, rows = read_catalogue(app.library)
        row = _original(rows, _safe_card_id(card_id))
        places = load_places(rows, app.library)
        records = identity_drafts.records(app.library)
        focus = describe(app, row, records, places, rows=rows)
        hold = evidence_checks.problem(app.library, rows, row["card_id"])
        conflicts = activity.image_conflicts(app.library, rows)
        notices = identity_review.review_notices(app.library, rows)
        notice = notices.get(row["card_id"])
        if notice:
            focus.update(notice.detail())
            focus["warning"] = notice.warning
        focus.update(activity.shared_detail(
            conflicts, row["card_id"], can_replace=lambda side: _can_replace(app.library, rows, row, side)))
        shared = focus.get("shared_image", False)
        reason = _hold_reason(row, hold)
        load = [r for r in rows if load_key(r) == load_key(row) and duplicates.original(r)]
        load.sort(key=lambda r: places[r["card_id"]][0])
        center = next((i for i, r in enumerate(load) if r["card_id"] == (around or row["card_id"])), None)
        if center is None:
            raise ApiError("Choose a card in this feeder load.")
        start, end = max(0, center - 2), min(len(load), center + 3)
        neighbors = [describe(app, r, records, places, rows=rows) for r in load[start:end] if r is not row]
        for neighbor in neighbors:
            if problem := notices.get(neighbor["card_id"]):
                neighbor.update(problem.detail())
                neighbor["warning"] = problem.warning
        # File ownership must be restored before a new pair inspection. Some
        # older albums can be compared but cannot safely be edited in place.
        issues = []
        if not shared:
            images = {side: _image(_bytes(app.library, row, side)) for side in SIDES}
            issues = capture_quality.inspect_pair(app.library, images, {}, [], second=True)
        # The original uncropped page can reveal problems lost when looking at the saved JPEG.
        saved = capture_quality.recorded(row)
        _merge_warnings(issues, saved)
        if capture.is_cut_off(row) and not any(i["code"] == "edge" for i in issues):
            issues.append(capture_quality.issue("edge", advice="Check the edge that entered the scanner first."))
        if shared:
            issues = [i for i in issues if i["code"] != "pair"]
            advice = notice.warning if notice else activity.SHARED_SCAN
            issues.insert(0, capture_quality.issue("pair", advice=advice))
        elif focus["warning"]:
            issues = [i for i in issues if i["code"] != "pair"]
            issues.insert(0, capture_quality.issue("pair", advice=focus["warning"]))
        elif reason:
            issues.insert(0, capture_quality.issue("pair" if hold == "pair" else "missing", advice=reason))
        elif scan_backing.moved_pair(row):
            issues.insert(0, capture_quality.issue("pair", advice=scan_backing.POSITION_ADVICE))
        can_dismiss = (not shared and any(i["code"] in capture_quality.PHOTO_CHECKS for i in saved)
                       and _can_review_photos(app.library, rows, row["card_id"]))
        suggestion = None
    if not shared and hold != "missing" and (focus["warning"] or any(i["code"] in ("pair", "missing") for i in issues)
                                             or not focus["back_file"]):
        # (without the lock: this may wait until the lists are made)
        suggestion = _suggest(app, rows, load, row["card_id"], records, places)
    return {"card": focus, "neighbors": neighbors, "issues": issues, "suggestion": suggestion,
            "can_dismiss": can_dismiss,
            "previous": load[max(0, start - 3)]["card_id"] if start else "",
            "next": load[min(len(load) - 1, end + 2)]["card_id"] if end < len(load) else ""}


def _merge_warnings(issues, saved):
    seen = {(i["code"], i["side"]) for i in issues}
    for item in saved:
        key = item["code"], item["side"]
        if key not in seen and item["code"] in capture_quality.PHOTO_CHECKS:
            issues.append(item)
            seen.add(key)


def _can_review_photos(library, rows, cid):
    """A local photo check never confirms which images belong to a disputed linked copy."""
    owners = duplicates.linked_owners(rows, {cid})
    if owners & activity.shared_images(library, rows) or identity_review.broken_reader_groups(
            library, rows, owners, allow_repeat=set()):
        return False
    if len(owners) == 1:
        # Acknowledging glare on a single pair must leave its separate pair warning intact.
        return True
    if copy_positions.Inventory(library, rows, owners).blocked:
        return False
    return not any(h in ("pair", "missing", scan_backing.POSITIONS) for h in
                   evidence_checks.holds(library, rows, owners).values())


def dismiss_quality(app, options: dict) -> dict:
    """Clear a reviewed photo reminder. Never resolve identity, missing sides or measurement evidence."""
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        cid = _safe_card_id(options.get("card_id"))
        row = _original(rows, cid)
        owners = duplicates.linked_owners(rows, {cid})
        files, intact = media_guard_state(app.library, rows, owners)
        if (options.get("version") != _version(app.library, row, identity_drafts.records(app.library), rows)
                or not _can_review_photos(app.library, rows, cid)):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        checks = capture_quality.recorded(row)
        remaining = [{"code": i["code"], "side": i["side"]} for i in checks
                     if i["code"] not in capture_quality.PHOTO_CHECKS]
        if len(remaining) == len(checks):
            raise ApiError("There are no photo reminders left on this card.", HTTPStatus.CONFLICT)
        row["capture_checks"] = json.dumps(remaining) if remaining else ""
        verify = identity_review.commit_guard(app.library, rows, owners, files=files, intact=intact, review_pages=True)
        event = activity.commit(app.library, "Checked photo quality", (columns, rows), kind="repair",
                                focus=cid, before_commit=verify)
        return {"activity_id": event, "card_ids": [cid], "manual": [], "needs_read": [], "reviewed": True}


@dataclass
class Proposal:
    side: str
    rows: list[dict]
    pictures: dict[str, dict[str, bytes]]
    records: dict
    checks: list[dict]
    note: str
    key: str
    sources: dict[str, dict | None]
    suggestions: dict[str, dict]
    replacement: bytes
    protected: bool


def _selection(app, options, rows, records):
    """A face replacement can dissolve a rescan link. Recheck every source and destination."""
    selected, sources, choices = _choices(app, options, rows, records)
    involved = {row["card_id"] for row in selected}
    involved.update(source["card_id"] for source in sources.values() if source)
    copy_positions.check_change(app.library, rows, involved)
    return selected, sources, choices


def _choices(app, options, rows, records):
    cid = _safe_card_id(options.get("card_id"))
    selected = [_original(rows, cid)]
    if "plan" in options:
        if (options.get("library_key") != dashboard.source(app.library)["key"] or options.get("side") != "back"
                or options.get("other_id")
                or options.get("version") != _version(app.library, selected[0], records, rows)):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        load = [r for r in rows if duplicates.original(r) and load_key(r) == load_key(selected[0])]
        suggestion = _suggest(app, rows, load, cid, records, load_places(rows, app.library))
        if not suggestion or not suggestion["moves"] or suggestion["key"] != options["plan"]:
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
        if bool(suggestion["missing_id"]) != bool(options.get("photo")):
            raise ApiError("Only a missing back needs a new photo.")
        choices = {item["target_id"]: item for item in suggestion["moves"]}
        lookup = {r["card_id"]: r for r in load}
        sources = {key: lookup.get(move["source_id"]) for key, move in choices.items()}
        return [lookup[key] for key in choices], sources, choices
    if options.get("other_id"):
        other = _original(rows, _safe_card_id(options["other_id"]))
        if (other is selected[0] or not all(load_key(other)) or load_key(other) != load_key(selected[0])):
            raise ApiError("Choose a different card from this same feeder load.")
        selected.append(other)
    for row, field in zip(selected, ("version", "other_version"), strict=False):
        if options.get(field) != _version(app.library, row, records, rows):
            raise ApiError(CHANGED, HTTPStatus.CONFLICT)
    sources = {cid: None}
    if len(selected) == 2:
        sources = {cid: selected[1], selected[1]["card_id"]: selected[0]}
    return selected, sources, {}


def _check_direct_exchange(library, selected, sources, side, *, previewed=None):
    """Check both before reading and inside the transaction that publishes the new pairs."""
    for row in selected:
        cid = row["card_id"]
        donor = sources[cid]
        if not donor or row.get("scan_pairing") != "direct":
            continue
        # Older local pairs have hashes but no archived pages. A working
        # JPEG, including the copy kept for undo, cannot replace that input.
        if not donor.get(side + "_original"):
            raise ApiError(f"There is no saved original for the {side} of {donor['card_id']}. "
                           "Keep the files and replace each incorrect side with a new photo.", HTTPStatus.CONFLICT)
        try:
            original = capture.photo_source(library, donor, side)
            valid = (original and scanner_evidence.matches(original, donor.get(side + "_input_sha256"))
                     and intact_sources(library, row))
        except (OSError, RuntimeError, ValueError):
            valid = False
        if not valid:
            raise ApiError("Restore the original files and saved scans before exchanging faces.", HTTPStatus.CONFLICT)
        if previewed is not None:
            # record_crop hashes the file on disk. Independently check that the
            # installed bytes are the ones the collector actually reviewed.
            expected = hashlib.sha256(previewed[cid][side]).hexdigest()
            if not scanner_evidence.matches(activity._path(library, row[side + "_file"]), expected):
                raise ApiError(CHANGED, HTTPStatus.CONFLICT)


def _check_partners(library, rows, selected, sources, side, replacement):
    """Confirm that the complete move will not give one exact page two different partners."""
    digest = hashlib.sha256(replacement).hexdigest() if replacement else ""
    if replacement:
        try:
            scanner_evidence.check_saved_pages(library, {digest})
        except capture.CaptureError as error:
            raise ApiError(str(error), HTTPStatus.CONFLICT) from error
        target = next(cid for cid, donor in sources.items() if donor is None)
        if (any(row.get("source_digest") and digest == row.get(face + "_crop_sha256")
                for row in rows for face in SIDES)
                or evidence_checks.historical_copies(library, ((target, side, digest),))):
            raise ApiError("Choose an independent photo instead of a saved crop.", HTTPStatus.CONFLICT)
    _require_recovery(library, selected)
    _check_direct_exchange(library, selected, sources, side)
    moved = set(sources)
    proposed = []
    for row in selected:
        donor = sources[row["card_id"]]
        incoming = (donor.get(side + "_input_sha256") or "") if donor else digest
        retained = row.get(("back" if side == "front" else "front") + "_input_sha256") or ""
        proposed.append((retained, incoming))
    others = [r for r in rows if r["card_id"] not in moved]
    if (any(a and a == b for a, b in proposed) or capture.conflicting_hashes(proposed, others)
            or page_identity.conflicting_repair(library, rows, selected, sources, side, replacement)):
        raise ApiError("This repair reuses a page on different sides or cards. Compare the physical cards and "
                       "choose an independent image of the correct side.", HTTPStatus.CONFLICT)


def _declared_retake(library: Path, row: dict, side: str, moved: set[str]) -> bool:
    """A manual card remains paused, but an exchanged hold follows only its own photo."""
    if row.get("protection") != protection.MANUAL:
        return False
    marked = page_identity.protected_inputs(row)
    if marked is None or not _verified_side(library, row, side):
        return True
    return row["card_id"] not in moved and row[side + "_input_sha256"] in marked


def _prepare(app, options) -> Proposal:
    side = options.get("side")
    if side not in SIDES or ("plan" not in options and bool(options.get("photo")) == bool(options.get("other_id"))):
        raise ApiError("Choose a side and either one replacement photo or one neighboring card.")
    data, note, replacement, protected = b"", "", b"", False
    if "plan" in options:
        app.await_guide()
    with app.lock:
        _, rows = read_catalogue(app.library)
        records = identity_drafts.records(app.library)
        selected, sources, suggestions = _selection(app, options, rows, records)
        if any(source and not scanner_evidence.intact_crop(app.library, source, side)
               for source in sources.values()):
            raise ApiError("A saved crop changed. Restore it before exchanging scans.", HTTPStatus.CONFLICT)
        if any(source and not source.get(side + "_file") for source in sources.values()):
            raise ApiError("Both cards need this side to exchange scans. Replace the missing photo first.")
        _check_direct_exchange(app.library, selected, sources, side)
        destinations = _destinations(app.library, rows, selected, side)
        _check_ownership(app.library, rows, selected, sources, side, destinations)
        photos = {r["card_id"]: {s: _bytes(app.library, r, s) for s in SIDES} for r in selected}
    if options.get("photo"):
        # Only an explicit manual hold declares the replacement photo protected
        # when it has no physical scale. Detected or reused marks belong to
        # existing faces, never to an independent loose retake.
        moved = {donor["card_id"] for donor in sources.values() if donor}
        declared = any(_declared_retake(app.library, row, side, moved)
                       for row in selected if sources[row["card_id"]] is None)
        replacement = capture_quality.decode_image(options["photo"], side, source=True)
        # A retired crop can still carry the scanner marker after its catalogue hash has changed.
        with Image.open(io.BytesIO(replacement)) as source:
            if scans.feed_edge(source):
                raise ApiError("Choose an independent photo instead of a saved crop.", HTTPStatus.CONFLICT)
        photo, note, protected = capture_quality.cropped_photo(replacement, declared=declared)
        data = capture_quality.jpeg(photo)
    _check_partners(app.library, rows, selected, sources, side, replacement)
    incoming = {key: photos[source["card_id"]][side] if source else data for key, source in sources.items()}
    for key, payload in incoming.items():
        if not payload:
            raise ApiError("Both cards need this side to exchange scans. Replace the missing photo first.")
        photos[key][side] = payload
    known = capture_quality.index(app.library, rows, photos, drafts=records)
    copied = evidence_checks.reused_photos(app.library, rows)
    checks = []
    digest = hashlib.sha256()
    digest.update(str(side).encode())
    digest.update(replacement)
    digest.update(str(options.get("plan", "")).encode())
    for row in selected:
        cid = row["card_id"]
        digest.update(cid.encode())
        digest.update(_version(app.library, row, records, rows).encode())
        images = {s: _image(raw) for s, raw in photos[cid].items()}
        if images[side] is None:
            raise ApiError("This scan cannot be read. Choose a replacement photo.")
        issues = capture_quality.inspect_pair(app.library, images, {side: "" if sources[cid] else note}, known)
        # If an advisory came from the original uncropped page, keep it with that face.
        _merge_warnings(issues, (i for i in capture_quality.recorded(row) if i["side"] != side))
        if other := sources[cid]:
            _merge_warnings(issues, (i for i in capture_quality.recorded(other) if i["side"] == side))
        # Older releases could save a retired crop as a new photo. Only a
        # replacement of that face resolves the conflict, including after an exchange.
        for face in SIDES:
            source = sources[cid] if face == side else row
            if source and (source["card_id"], face) in copied:
                issues.append(capture_quality.issue("reuse", face))
        evidence = _evidence(app.library, row, side, sources[cid], records)
        if _different_faces(evidence) and not any(i["code"] == "pair" for i in issues):
            issues.append(capture_quality.issue("pair", advice="The names still differ. Check the proposed pairing."))
        checks.append({"card_id": cid, "issues": issues})
        digest.update(hashlib.sha256(photos[cid][side]).digest())
    return Proposal(side, selected, photos, records, checks, note, digest.hexdigest(), sources, suggestions,
                    replacement, protected)


def preview(app, options) -> dict:
    proposal = _prepare(app, options)
    result = {"preview": proposal.key, "checks": proposal.checks}
    if replacement := next((cid for cid, source in proposal.sources.items() if not source), None):
        picture = _image(proposal.pictures[replacement][proposal.side])
        picture.thumbnail((640, 840))
        result["thumbnail"] = base64.b64encode(capture_quality.jpeg(picture)).decode("ascii")
    return result


def _evidence(library, row, side, donor, records):
    """Carry forward only face-specific text that belongs to the retained scan bytes."""
    evidence = {}
    for face in SIDES:
        if face == side and not donor:
            continue
        source = row if face != side else donor
        draft = identity_drafts.current(library, source, records)
        text = draft.get("reading") or source
        evidence["read_" + face] = text.get("read_" + face) or ""
        if face == "back":
            evidence["read_number"] = text.get("read_number") or ""
    return evidence


def _different_faces(evidence) -> bool:
    a, b = (identify._words(evidence.get("read_" + s) or "") for s in SIDES)
    return bool(a and b and a != b)


def _read(app, options, proposal: Proposal) -> dict:
    """Read proposed bytes outside the writer lock. Validate the two versions again at commit."""
    device = options.get("readings", {})
    if not isinstance(device, dict) or not all(k in proposal.pictures and isinstance(v, dict)
                                               for k, v in device.items()):
        raise ApiError("Check the readings for the selected cards.")
    readings = {}
    online = None
    for row in proposal.rows:
        cid = row["card_id"]
        if row.get("read_by") == identify.BY_HAND:
            continue
        if cid in device:
            readings[cid] = ("Apple Vision", device[cid], (0, 0))
            continue
        if online is None:
            online = app.reader_state(refresh=True).get("reachable")
        if online:
            settings, found = app.settings(), {}
            with tempfile.TemporaryDirectory(prefix="card-review-") as folder:
                candidate = {"card_id": cid, "_review_only": True}
                for face, data in proposal.pictures[cid].items():
                    if data:
                        candidate[face + "_file"] = face + ".jpg"
                        (Path(folder) / (face + ".jpg")).write_bytes(data)
                text, _, _ = identify._identify_row(candidate, Path(folder), settings[READER_URL],
                                                     settings[READER_MODEL], None, False, found=found)
            if text:
                angles = tuple((-(angle or 0)) % 360 for angle in found.get(cid, (0, 0)))
                readings[cid] = ("Card reader", text, angles)
                continue
        donor = proposal.sources[cid]
        evidence = _evidence(app.library, row, proposal.side, donor, proposal.records)
        if donor and (match := proposal.suggestions.get(cid)):
            # Carry over only observations from the same image bytes. No reader is needed
            # to recombine verified face text with the matching checklist entry.
            evidence.update(year=match["year"], brand=match["brand"], player=match["player"],
                            card_number=match["number"])
            angles = tuple(proposal.records.get(r["card_id"], {}).get(side + "_rotation", 0)
                           for r, side in ((row, "front"), (donor, "back")))
            readings[cid] = ("Matched scan text", evidence, angles)
            continue
        evidence.update(player=evidence.get("read_front") or "", card_number=evidence.get("read_number") or "",
                        identify_note="Check the new scans. Read again when a reader is available.")
        readings[cid] = ("Saved scan text", evidence, (0, 0))
    return readings


def _destinations(library: Path, rows, selected, side):
    paths = {}
    for row in selected:
        cid = row["card_id"]
        rel = row.get(side + "_file")
        if not rel:
            batch = row.get("batch") or ""
            try:
                capture.check_batch_name(batch)
            except capture.CaptureError as error:
                raise ApiError("Check the box name before adding a missing scan.") from error
            rel = f"images/{batch}/{cid}_{side}.jpg"
            if activity._path(library, rel).exists():
                raise ApiError("An image already occupies this position. Check the library.", HTTPStatus.CONFLICT)
        if any(r.get(s + "_file") == rel for r in rows for s in SIDES if r is not row or s != side):
            raise ApiError(activity.SHARED_SCAN, HTTPStatus.CONFLICT)
        if not rel.startswith("images/") or not rel.lower().endswith(".jpg"):
            raise ApiError("Choose a JPEG scan in this library.")
        paths[cid] = rel
    return paths


def _check_ownership(library: Path, rows: list[dict], selected: list[dict],
                     sources: dict[str, dict | None], side: str, destinations: dict[str, str]) -> None:
    """Reject repairs that touch another owner's file or leave a selected card sharing a file."""
    involved = {row["card_id"] for row in selected}
    involved.update(donor["card_id"] for donor in sources.values() if donor)
    key = side + "_original"
    projected = []
    for row in rows:
        cid = row["card_id"]
        if cid not in destinations:
            projected.append(row)
            continue
        updated = dict(row)
        updated[side + "_file"] = destinations[cid]
        donor = sources[cid]
        if donor is None:
            # Even an existing working JPEG needs a safe batch directory
            # for the untouched upload. Check it before asking for a retake.
            try:
                capture.check_batch_name(row.get("batch") or "")
            except capture.CaptureError as error:
                raise ApiError("Check the box name before replacing a scan.") from error
            # The untouched upload goes under the current batch, which
            # can differ from the folder that contains the working JPEG.
            folder = library / capture.ORIGINALS_DIR / row["batch"]
            if any(p.is_symlink() or (p.exists() and not p.is_dir()) for p in (folder.parent, folder)):
                raise ApiError("Check the originals folder for this box before replacing a scan.")
        if donor:
            if updated.get(key) or donor.get(key):
                updated[key] = donor.get(key) or ""
        else:
            # A retake stores its upload at a new unique path under originals/ (or clears it).
            updated[key] = ""
        projected.append(updated)
    paths = activity.image_paths([row for row in projected if row["card_id"] in destinations], [side])
    activity.require_editable(library, paths, rows, subjects=involved)
    activity.require_unshared(library, projected, involved)


def _verified_side(library: Path, row: dict, side: str) -> bool:
    digest = row.get(side + "_input_sha256") or ""
    return (bool(page_identity._HEX64.fullmatch(digest))
            and bool(page_identity._recorded(row, side) or page_identity._source(library, row, side)))


def _known_protected_inputs(library: Path, row: dict, *, persist: dict | None = None) -> set[str] | None:
    """Resolve the complete protected digest set of a held row when every source is verified."""
    scoped = page_identity.protected_inputs(row)
    if scoped is not None:
        return scoped
    if not protection.held(row):
        return set()
    if row.get("protected_input_sha256") or row.get("protected_pair_sha256"):
        return None
    current = set()
    for side in SIDES:
        if row.get(side + "_file") or row.get(side + "_input_sha256"):
            if not _verified_side(library, row, side):
                return None
            current.add(row[side + "_input_sha256"])
    if not current:
        return None
    try:
        stored = page_history.decode(row.get(page_history.COLUMN) or "")
    except page_history.CaptureError:
        return None
    retired = {face.raw for face in stored if face.retired}
    journal_faces = page_history._journal(library)[0].get(page_history._binding(row), ())
    extra_retired = [face for face in journal_faces
                     if face.retired and face.raw not in retired and face.raw not in current]
    if extra_retired:
        if persist is None:
            return None
        # Snapshot current faces first so page_history.snapshot's prior_pages
        # shortcut retains their crops, then carry journaled retired faces into
        # prior_pages so protected_inputs() stays self-contained.
        snap = dict(row)
        page_history.remember(library, snap, retiring=())
        known_faces = list(page_history.decode(snap.get(page_history.COLUMN) or ""))
        for face in extra_retired:
            if face not in known_faces:
                known_faces.append(face)
            retired.add(face.raw)
        persist[page_history.COLUMN] = json.dumps(known_faces, separators=(",", ":"))
    return current | retired


def _protect_replacement(row: dict, side: str, incoming: bool, status: str, *,
                         previous: dict | None = None, exchange=False,
                         known: set[str] | None = None) -> None:
    """Pause the repaired card while transferring only the implicated source images."""
    before = previous if previous is not None else row.copy()
    marked = set(known) if known is not None else page_identity.protected_inputs(before)
    if incoming and (not protection.held(row) or status == protection.MANUAL
                     or row["protection"] == protection.REUSED):
        row["protection"] = status
    for field in ("protected_input_sha256", "protected_pair_sha256"):
        if row.get(field):
            row[field] = ""
    if not protection.held(row) or marked is None:
        return
    key = side + "_input_sha256"
    other = "back" if side == "front" else "front"
    if exchange and before.get(key) != row.get(other + "_input_sha256"):
        marked.discard(before.get(key))
    if incoming:
        if not row.get(key):
            return
        marked.add(row[key])
    current = {row.get(s + "_input_sha256") for s in ("front", "back")}
    if row["protection"] != protection.MANUAL:
        if len(marked) == 1:
            row["protected_input_sha256"] = next(iter(marked))
            return
        if marked and marked == current and (pair_key := page_identity.protected_pair_key(row)):
            row["protected_pair_sha256"] = pair_key
            return
        if not marked and (pair_key := page_identity.protected_pair_key(row, transferred=True)):
            # Neither input can spread this hold. A stale receipt or an older
            # reader will still conservatively treat both as protected.
            row["protected_pair_sha256"] = pair_key
            return
    if pair_key := page_identity.protected_pair_key(row, marked=marked):
        row["protected_input_sha256"] = "|".join(sorted(marked))
        row["protected_pair_sha256"] = pair_key


def _repair_sources(library, selected, proposal):
    """Move the source reference with an exchanged face. Never silently opt a card back into grading."""
    writes = {}
    key = proposal.side + "_original"
    moved = {donor["card_id"] for donor in proposal.sources.values() if donor}
    pre_by_id = {r["card_id"]: r for r in proposal.rows}
    for row in selected:
        if proposal.side == "back" and row.get("direct_front_only"):
            row["direct_front_only"] = ""
        cid = row["card_id"]
        donor = proposal.sources[cid]
        outgoing_moved = cid in moved
        before = pre_by_id.get(cid, row) | {page_history.COLUMN: row.get(page_history.COLUMN, "")}
        for field in ("_backing", "_backing_sha256", "_page_pixels"):
            backing = proposal.side + field
            if row.get(backing) or (donor and donor.get(backing)):
                row[backing] = donor.get(backing, "") if donor else ""
        digest = proposal.side + "_input_sha256"
        if donor:
            if row.get(digest) or capture.keeps_uploads(row) or donor.get(digest):
                row[digest] = donor.get(digest, "")
            if row.get(key) or donor.get(key):
                row[key] = donor.get(key) or ""
            if protection.held(donor) or protection.held(row):
                if protection.held(donor):
                    donor_marked = page_identity.protected_inputs(donor)
                    incoming = (donor_marked is None or not _verified_side(library, donor, proposal.side)
                                or donor.get(digest) in donor_marked)
                else:
                    incoming = False
                if incoming or protection.held(row):
                    known = (_known_protected_inputs(library, before, persist=row)
                             if protection.held(before) and (not incoming or outgoing_moved) else None)
                    _protect_replacement(row, proposal.side, incoming, donor.get("protection") or row["protection"],
                                         previous=before, exchange=outgoing_moved, known=known)
        else:
            # A retake belongs to this library even if the original load did
            # not archive its pages. Keep the exact upload apart from the crop.
            row[digest] = hashlib.sha256(proposal.replacement).hexdigest()
            if proposal.protected or protection.held(row):
                known = (_known_protected_inputs(library, before, persist=row)
                         if protection.held(before) and (not proposal.protected or outgoing_moved) else None)
                _protect_replacement(row, proposal.side, proposal.protected, protection.DETECTED,
                                     previous=before, exchange=outgoing_moved, known=known)
            with Image.open(io.BytesIO(proposal.replacement)) as image:
                suffix = capture.SOURCE_EXTENSIONS[image.format]
                row[proposal.side + "_page_pixels"] = row[digest] + ":" + page_identity.raster(image)
            name = f"{row['card_id']}_source_{uuid.uuid4().hex}.{suffix}"
            rel = f"{capture.ORIGINALS_DIR}/{row['batch']}/{name}"
            if activity._path(library, rel).exists():
                raise ApiError("An original already exists for this replacement.")
            writes[rel] = proposal.replacement
            # A loose photo or recovery retake has no public source page. Its
            # raw upload still travels with the repair's media and undo history.
            photo_only = (row.get("capture_source") == "photo" and not row.get("source_digest")
                          and not any(row.get(s + "_original") for s in SIDES))
            if (protection.held(row) or capture.keeps_uploads(row)
                    or not (photo_only or row.get("recovery_position"))):
                row[key] = rel
            elif row.get(key):
                row[key] = ""
        # A legacy working JPEG alone does not establish which loose page
        # survived a repair. Only narrow propagation for a known source.
        scoped = page_identity.protected_inputs(row)
        if protection.held(row) and scoped is not None:
            for side in ("front", "back"):
                if row.get(side + "_input_sha256") in scoped or not row.get(side + "_file"):
                    continue
                if not (page_identity._recorded(row, side) or page_identity._source(library, row, side)):
                    row["protected_input_sha256"] = row["protected_pair_sha256"] = ""
                    break
    return writes


def _recovered_capture(library: Path, row: dict, pictures: dict[str, bytes]) -> None:
    """Classify the two current faces independently of the cards they came from."""
    row.update(capture_source="photo", dpi="", card_size="")
    if not intact_sources(library, row):
        raise ApiError("Restore the saved images and their originals before exchanging faces.", HTTPStatus.CONFLICT)
    if not all(scanner_evidence.recovered_page(Path(row.get(s + "_original") or ""), row["load_id"]) for s in SIDES):
        return
    sizes = set()
    for side in SIDES:
        backing = scan_backing.read(row, side)
        with Image.open(io.BytesIO(pictures[side])) as image:
            if (backing.get("paired") is not True or backing.get("dpi") != 600 or not scans.feed_edge(image)
                    or scans.stated_dpi(image) != 600 or scans.conflicting_dpi(image, 600)):
                raise ApiError("Check the original scans and their resolution before exchanging faces.",
                               HTTPStatus.CONFLICT)
            if size := capture.size_of(image, 600):
                sizes.add(size)
    if len(sizes) > 1:
        raise ApiError("The scans show different card sizes. Check both faces.", HTTPStatus.CONFLICT)
    row.update(capture_source="scanner", dpi="600", card_size=next(iter(sizes), ""))


def _refresh(library, row, proposal, issues):
    # Hand-entered grades, value, identity and prices are collector data and survive a retake.
    manual = row.get("read_by") == identify.BY_HAND
    if not manual:
        row.update(dict.fromkeys([*identify.IDENTITY_COLUMNS, identify.ALERT_COLUMN], ""))
        if row.get("price_product") != prices.BY_HAND:
            prices.forget_prices(row)
    row.update(dict.fromkeys(["read_front", "read_back", "read_warning", "read_number", "read_source", "read_size",
                              "read_listed"], ""))
    if row.get("read_media_sha256"):
        row["read_media_sha256"] = ""
    grader.clear_grade_from_row(row)
    row.update(dict.fromkeys(MEASURE_COLUMNS, ""))
    row.update(measurement_revision=uuid.uuid4().hex, image_revision=uuid.uuid4().hex,
               sides=capture.SIDES_BY_HAND, fingerprint="")
    donor = proposal.sources[row["card_id"]]
    if row.get("recovery_position"):
        _recovered_capture(library, row, proposal.pictures[row["card_id"]])
    elif not donor or donor.get("capture_source") == "photo" or donor.get("dpi") != row.get("dpi"):
        row.update(capture_source="photo", dpi="", card_size="")
    if row.get("duplicate") != duplicates.COPY:
        row["same_as"] = ""
    notes = [s for s in (row.get("note") or "").split("; ") if s and not (
        s in (f"no {proposal.side} image", f"{proposal.side}: no card could be told apart from the background")
        or s.startswith(f"{proposal.side}: the scan could not be read (")
        or s.startswith(capture.MISSING_PAGE))]
    if not donor and row.get("recovery_position"):
        # A retained scanner face carries its own cut flag in its backing record.
        row["feed_cut_before_edit"] = ""
        notes = [s for s in notes if s != capture.NOTE_CUT_OFF]
    if not donor and proposal.note and proposal.note != capture.NOTE_CUT_OFF and proposal.note not in notes:
        notes.append(proposal.note)
    if row.get("note") and not notes and row.get("status") == capture.STATUS_REVIEW:
        row["status"] = capture.STATUS_OK
    row["note"] = "; ".join(notes)
    row["capture_checks"] = json.dumps([{"code": i["code"], "side": i["side"]} for i in issues]) if issues else ""


def _quotes(app, rows, selected, drafts):
    """Quote only exact matches. Keep estimates out of inventory until the identity is confirmed."""
    quotes = {}
    for row in selected:
        cid = row["card_id"]
        draft = drafts.get(cid)
        if not draft or draft.get("needs_read") or not draft.get("suggestions"):
            continue
        info = identity_review.describe(app, rows, row, draft)
        if info["quick"] and (raw := info["candidates"][0]["ungraded"]):
            quotes[cid] = raw
    return quotes


def _verify_file(library, rel, digest):
    if not scanner_evidence.matches(activity._path(library, rel), digest):
        raise ApiError(CHANGED, HTTPStatus.CONFLICT)


def apply(app, options) -> dict:
    if options.get("verified") is not True:
        raise ApiError("Compare both faces with the physical card before saving.")
    proposal = _prepare(app, options)
    if options.get("preview") != proposal.key:
        raise ApiError("Preview this exact replacement before saving.", HTTPStatus.CONFLICT)
    if proposal.suggestions and options.get("checked_ids") != list(proposal.pictures):
        raise ApiError("Check each proposed pair against the card in hand before saving.")
    readings = _read(app, options, proposal)
    side = proposal.side
    app.await_guide()
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        selected, current, _ = _selection(app, options, rows, identity_drafts.records(app.library))
        _check_partners(app.library, rows, selected, current, side, proposal.replacement)
        destinations = _destinations(app.library, rows, selected, side)
        _check_ownership(app.library, rows, selected, current, side, destinations)
        neighbors = page_history.surviving_pairs(app.library, rows, selected, current, side)
        moved = {donor["card_id"] for donor in current.values() if donor}
        for row in selected:
            if row["card_id"] not in moved:
                page_history.remember(app.library, row, retiring=(side,))
            row[side + "_file"] = destinations[row["card_id"]]
        before_groups = same_card(rows)
        was_protected = {r["card_id"] for r in selected if protection.held(r)}
        before_rows = {r["card_id"]: dict(r) for r in rows}
        drafts, retained = {}, []
        ids = list(destinations)
        sources = _repair_sources(app.library, selected, proposal)
        # The other face was part of the preview too. Never publish a new
        # pairing if that image changed while installing the replacement.
        other = "front" if side == "back" else "back"
        expected = {r[other + "_file"]: hashlib.sha256(data).hexdigest() for r in selected
                    if (data := proposal.pictures[r["card_id"]][other])}

        def install(rel, data):
            # Check against the reviewed bytes, never just a hash of whatever
            # reached disk. Verify once before use and again before publication.
            expected[rel] = hashlib.sha256(data).hexdigest()
            activity.write_image(activity._path(app.library, rel), data)
            _verify_file(app.library, rel, expected[rel])

        media = activity.image_paths(selected, [side]) | sources.keys()
        with activity.media(app.library, media, editing=rows) as saved:
            for rel, data in sources.items():
                install(rel, data)
            for row, checked in zip(selected, proposal.checks, strict=True):
                cid = row["card_id"]
                rel = destinations[cid]
                if saved[rel]:
                    capture.keep_original(app.library, rel)
                    kept = str(Path(capture.ORIGINALS_DIR) / Path(rel).relative_to("images"))
                    expected[kept] = saved[kept] or saved[rel]
                install(rel, proposal.pictures[cid][side])
                # The receipt follows the face. A local paper card may
                # exchange a verified retake for an older, unsealed scan.
                token = Path(row.get(side + "_original") or "").stem.rpartition("_source_")[2]
                if row.get("source_digest") or row.get("folder_originals"):
                    scanner_evidence.record_crop(app.library, row, side)
                    if row.get(side + "_crop_sha256") != expected[rel]:
                        raise ApiError(CHANGED, HTTPStatus.CONFLICT)
                elif row.get("scan_pairing") == "direct" or len(token) == 32:
                    row[side + "_crop_sha256"] = expected[rel]
                elif row.get(side + "_crop_sha256"):
                    row[side + "_crop_sha256"] = ""
                _refresh(app.library, row, proposal, checked["issues"])
                if row.get("read_by") == identify.BY_HAND:
                    retained.append(cid)
                    continue
                source, reading, angles = readings[cid]
                if source == "Apple Vision":
                    draft = identity_review._stage(app, reading, row)
                else:
                    draft = identity_review._record(app, row, reading, source, None, angles)
                if source == "Saved scan text":
                    draft["needs_read"] = True
                drafts[cid] = draft
            # Never measure against a linked scan that may now be of a different physical copy.
            affected = set(ids)
            repeated = protection.mark_repeats(app.library, rows, affected) or set()
            newly_protected = repeated | {r["card_id"] for r in selected
                                          if protection.held(r) and r["card_id"] not in was_protected}
            derived = protection.derived_peers(app.library, rows, newly_protected,
                                               groups=before_groups, prior=before_rows)
            protection.withdraw_measurements(rows, newly_protected | derived)
            affected.update(derived)
            for row in rows:
                if row.get("duplicate") == duplicates.RESCAN and row.get("same_as") in destinations:
                    row["rescan_target"] = row["same_as"]
                    duplicates.hold(row, "The original scan was repaired. Check the copy before linking again.")
                    affected.add(row["card_id"])
            duplicates.mark_look_alikes(app.library, rows)
            detached = duplicates.mark_same_codes(rows)
            affected.update(reconcile_measurement_groups(app.library, list(before_rows.values()), rows,
                                                         detached | affected))
            shared = activity.shared_images(app.library, rows)
            affected -= shared
            # A detached rescan can be measured independently here. Its
            # files can change during the repair just like the selected pair.
            related = (affected | identity_review.measured_targets(rows, affected, shared)) - set(ids)
            peers = [r for r in rows if r["card_id"] in related]
            before_measure = activity.image_versions(app.library, peers)
            remeasure_groups(app.library, rows, affected)

            quotes = _quotes(app, rows, selected, drafts)

            def save(db):
                for key, draft in drafts.items():
                    identity_drafts.store(db, key, draft)

            def verify_repair():
                _check_direct_exchange(app.library, selected, proposal.sources, side, previewed=proposal.pictures)
                for rel, digest in expected.items():
                    _verify_file(app.library, rel, digest)
                activity.require_unshared(app.library, rows, set(ids) | related)
                if activity.image_versions(app.library, peers) != before_measure:
                    raise ApiError(CHANGED, HTTPStatus.CONFLICT)

            title = f"Exchanged {side} scans" if len(ids) > 1 else f"Replaced {side} scan"
            if proposal.suggestions:
                title = f"Repaired {len(ids)} scan pairs"
            event = activity.commit(app.library, title, (columns, rows), review=save, kind="repair", subjects=ids,
                                    focus=ids[0], images=saved, retained_pairs=neighbors,
                                    before_commit=verify_repair)
        with app._thumbnails_lock:
            app._thumbnails.clear()
        return {"activity_id": event, "card_ids": ids, "manual": retained, "quotes": quotes,
                "image_revisions": {row["card_id"]: row["image_revision"] for row in selected},
                "needs_read": [cid for cid, draft in drafts.items() if draft.get("needs_read")]}
