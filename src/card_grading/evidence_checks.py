"""Current evidence holds, independent of the collector's saved measurement history."""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image

from card_grading import (
    capture,
    catalogue,
    duplicates,
    identity_drafts,
    match_evidence,
    protection,
    recovery_archive,
    scan_backing,
    scanner_evidence,
    scans,
)


def _root(row):
    if row.get("duplicate") == duplicates.RESCAN and row.get("same_as"):
        return row["same_as"]
    return row["card_id"]


@lru_cache(maxsize=16384)
def _scale_reading(path: Path, stamp: tuple, dpi: str, card_size: str) -> tuple[bool, str]:
    """Read original header information only when this file or the recorded calibration changes."""
    if not stamp:
        return False, ""
    try:
        if path.resolve() != path:
            return False, ""
        with Image.open(path) as face:
            conflict = scans.scale_conflict({"dpi": dpi, "card_size": card_size}, face)
            return conflict, scans.calibrated_size(face, scans.valid_dpi(dpi))
    except (OSError, RuntimeError, ValueError, Image.DecompressionBombError):
        # File integrity and missing media have separate holds. They are not scale conflicts.
        return False, ""


def inconsistent_scale(library: Path, row: dict) -> bool:
    """A changed working image can invalidate older measurements even without a scanner receipt."""
    if row.get("capture_source") == "photo":
        return False
    if scans.scale_conflict(row):
        return True
    size = ""
    for side in ("front", "back"):
        relative = Path(row.get(side + "_file") or "")
        if relative.is_relative_to("images") and ".." not in relative.parts:
            path = library / relative
            conflict, observed = _scale_reading(path, scanner_evidence.file_stamp(path), row.get("dpi"),
                                                row.get("card_size"))
            if conflict or (size and observed and size != observed):
                return True
            size = observed
    return False


def joint_measurement(library: Path, members: list[dict]) -> bool:
    """Linking two single-pass results does not approve a combined measurement."""
    from card_grading import grader

    first = members[0]
    # An edit can call this before the current-evidence checks. Equal numbers of
    # participants do not establish that the approved group is still present.
    covered = False
    for field in (scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA):
        keys = first.get(field) or ""
        if any((row.get(field) or "") != keys for row in members[1:]):
            return False
        if keys:
            parts = keys.split("|")
            if len(parts) != len(members) or parts != sorted(set(parts)):
                return False
            current = (sorted(scan_backing.assessment_key(row, row) for row in members)
                       if field == scan_backing.ASSESSMENT else
                       sorted(grader.measurement_key(library, row) for row in members))
            if not current[0] or parts != current:
                return False
            covered = True
    return covered and len({scan_backing.assessment_key(first, row) for row in members}) == 1


def holds(library: Path, rows: list[dict], only: set[str] | None = None, *, grading: bool = False) -> dict[str, str]:
    """A disputed member cannot keep supplying grade evidence to another capture of the same card.

    The returned map is for this operation only. In particular, do not write its projection back
    to the catalogue. Restoring the original files must restore the saved readings and history.
    """
    from card_grading import app_cards, confidence, grader, identity_review, specimens

    originals = specimens.original_cards(rows)
    roots = {originals[cid]["card_id"] for cid in only if cid in originals} if only is not None else None
    unresolved = [r["card_id"] for r in rows if not r.get("card_code")
                  and (roots is None or originals[r["card_id"]]["card_id"] in roots)]
    records = identity_drafts.records(library, ids=unresolved)
    groups, blocked = {}, {}
    expected, present, members = {}, {}, {}
    for row in rows:
        root = originals[row["card_id"]]["card_id"]
        if roots is not None and root not in roots:
            continue
        members.setdefault(root, []).append(row)
        cid = row["card_id"]
        # Plastic rules out measuring a photo. A dispute about which faces belong
        # together still applies to every linked scan of the physical card.
        if (root != _root(row) or (root == cid and row.get("duplicate") == duplicates.RESCAN)
                or capture.pair_flagged(row) or confidence.repeated_image(row)
                or confidence.capture_issue(row) == confidence.PAIR_ISSUE
                or identity_review.needs_pair_check(library, row, records=records)):
            blocked[root] = "pair"
        if protection.held(row):
            continue
        groups[cid] = root
        if blocked.get(root) == "pair":
            continue
        if row.get(scan_backing.ASSESSMENT):
            expected.setdefault(root, set()).update(str(row[scan_backing.ASSESSMENT]).split("|"))
            present.setdefault(root, set()).add(scan_backing.assessment_key(row, row))
        if not app_cards.intact_sources(library, row):
            blocked.setdefault(root, "missing")
        elif (grading and not row.get(scan_backing.MEASURE_MEDIA) and row.get(grader.AI_MEDIA)
              and row[grader.AI_MEDIA] != grader.pair_digest(library, row)):
            blocked.setdefault(root, "missing")
        elif (not row.get("source_digest") and not row.get("folder_originals")
              and row.get("front_file") and row.get("back_file")
              and (row.get("corners_seen") or row.get("ai_grade"))
              and not grader.pair_digest(library, row)):
            blocked.setdefault(root, "missing")
        elif scan_backing.issue(row):
            blocked.setdefault(root, "missing")
        elif row.get(scan_backing.COLUMN) == "scale" or inconsistent_scale(library, row):
            blocked.setdefault(root, "scale")
    for root, group in members.items():
        if len(group) > 1 and match_evidence.copy_conflict(library, group):
            blocked[root] = "pair"
    for root, checksums in expected.items():
        if checksums != present[root]:
            blocked.setdefault(root, "missing")
    if grading:
        # Preserve measurements and do not prevent remeasurement, repairs or a professional return.
        from card_grading import measurement_review, rescan_center

        records = measurement_review.queue_records(library)
        measured, actual, linked = {}, {}, {}
        for row in rows:
            cid = row["card_id"]
            if cid not in groups:
                continue
            root = groups[cid]
            linked.setdefault(root, []).append(row)
            if (measurement_review.grading_hold(row, records.get(cid, {}))
                    or (cid != root and (confidence.linked_capture_issue(row) or scan_backing.review_advice(row)
                                         or row.get(scan_backing.CONFLICT)))):
                blocked.setdefault(root, scan_backing.RECHECK)
            if seal := row.get(scan_backing.MEASURE_MEDIA):
                measured.setdefault(root, set()).update(seal.split("|"))
                actual.setdefault(root, set()).add(grader.measurement_key(library, row))
            elif (not grader.archived_pair(row) and not row.get(grader.AI_MEDIA)
                  and not confidence.ai_issue(row)):
                # An old, unbound pair can be measured again without losing the saved grade or submission history.
                blocked.setdefault(root, scan_backing.RECHECK)
        for root, keys in measured.items():
            if keys != actual[root]:
                blocked.setdefault(root, scan_backing.RECHECK)
        for root, members in linked.items():
            if len(members) > 1 and root not in blocked:
                if issue := rescan_center.group_disagreement(library, members):
                    blocked[root] = issue
                elif not joint_measurement(library, members):
                    blocked[root] = scan_backing.RECHECK
    return {cid: blocked[root] for cid, root in groups.items() if root in blocked}


def problem(library: Path, rows: list[dict], cid: str, *, grading: bool = False) -> str:
    return holds(library, rows, {cid}, grading=grading).get(cid, "")


@lru_cache(maxsize=1)
def _media_paths(library: Path, revision: str) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Only rebuild the list on a catalogue change. Polling never hashes entire scans."""
    names, archives = set(), set()
    query = "SELECT data_json FROM cards"
    for (data,) in catalogue.review_data(library, query):
        row = json.loads(data)
        if not row.get("source_digest") and not row.get("folder_originals") and row.get("capture_source") == "photo":
            continue
        # The published position still depends on the archive after two retakes.
        if row.get("recovery_position") and re.fullmatch("[0-9a-f]{32}", row.get("load_id") or ""):
            archives.add(library / recovery_archive.RECOVERIES / row["load_id"] / "recovery.json")
        for side in ("front", "back"):
            crop = Path(row.get(side + "_file") or "")
            if crop.is_relative_to("images") and ".." not in crop.parts:
                names.add(library / crop)
            page = Path(row.get(side + "_original") or "")
            if scanner_evidence.recovered_page(page, row.get("load_id") or ""):
                archives.add(library / page.parent / "recovery.json")
            elif scanner_evidence.archived_page(page, row.get("load_id") or ""):
                archives.add(library / page.parent / "manifest.json")
                names.add(library / page)
            elif ((row.get("folder_originals") or row.get("recovery_position"))
                  and page.is_relative_to(capture.ORIGINALS_DIR) and ".." not in page.parts):
                names.add(library / page)
    return tuple(sorted(names)), tuple(sorted(archives))


@lru_cache(maxsize=4096)
def _companions(manifest: Path, stamp: tuple) -> tuple[Path, ...]:
    # A restored manifest may add receipts and scanner JPEGs without any catalogue
    # changes. Never freeze its initial (possibly missing) file list in _media_paths.
    try:
        if not stamp or manifest.resolve() != manifest:
            return ()
        files = scanner_evidence.read_object(manifest).get("files")
    except (OSError, RuntimeError, scanner_evidence.CaptureError):
        return ()
    if not isinstance(files, dict):
        return ()
    return tuple(manifest.parent / name for name in sorted(files)
                 if scanner_evidence.PAGE.fullmatch(name) or name in scanner_evidence.RECEIPTS)


def media_revision(library: Path, revision: str) -> str:
    """A vanished or replaced file must invalidate an open card and submission draft."""
    if not revision:
        return ""
    digest = hashlib.sha256()
    paths, manifests = _media_paths(library.resolve(), revision)
    for path in paths:
        digest.update(repr(scanner_evidence.file_stamp(path)).encode())
    for manifest in manifests:
        if manifest.name == "recovery.json":
            # Include fragments, request, confirmation and original input bytes.
            # Adding an unexpected file also invalidates an open decision.
            from card_grading import recovery_reservations
            try:
                guard = recovery_reservations._guard(library, manifest.parent.name)
                digest.update(repr(scanner_evidence.file_stamp(guard)).encode())
                identity = recovery_archive._snapshot(manifest.parent)
                digest.update(repr((*identity[:-1], sorted(identity[-1].items()))).encode())
            except (OSError, RuntimeError, scanner_evidence.CaptureError):
                digest.update(b"unreadable recovery archive")
            continue
        stamp = scanner_evidence.file_stamp(manifest)
        digest.update(repr(stamp).encode())
        for path in _companions(manifest, stamp):
            if path.suffix.lower() not in (".tif", ".tiff"):
                digest.update(repr(scanner_evidence.file_stamp(path)).encode())
    return digest.hexdigest()[:24]
