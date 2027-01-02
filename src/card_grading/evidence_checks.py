"""Current evidence holds, independent of the collector's saved measurement history."""

from __future__ import annotations

import hashlib
import json
import re
import struct
from collections import Counter
from functools import lru_cache
from pathlib import Path

from PIL import Image

from card_grading import (
    capture,
    card_store,
    catalogue,
    duplicates,
    edge_review,
    identity_drafts,
    match_evidence,
    page_identity,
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
def _scale_reading(path: Path, stamp: tuple, dpi: str, card_size: str):
    """Read original header information only when this file or the recorded calibration changes."""
    from card_grading import app_cards

    if not stamp:
        return False, "", None
    try:
        if path.resolve() != path:
            return False, "", None
        with Image.open(path) as face:
            conflict = scans.scale_conflict({"dpi": dpi, "card_size": card_size}, face)
            return conflict, scans.calibrated_size(face, scans.valid_dpi(dpi)), app_cards.feed_profile(face)
    except (OSError, RuntimeError, ValueError, Image.DecompressionBombError):
        # File integrity and missing media have separate holds. They are not scale conflicts.
        return False, "", None


@lru_cache(maxsize=8192)
def _working_margin(path: Path, stamp: tuple, recorded_dpi: float = 0) -> str:
    """An edit can lose its density tag without changing the pixels along the border."""
    try:
        if not stamp or path.resolve() != path:
            return "missing"
        with Image.open(path) as image:
            dpi = scans.stated_dpi(image) or recorded_dpi
            hold = dpi and scan_backing.export_hold(image, dpi, working=True)
        if scanner_evidence.file_stamp(path) != stamp:
            return scan_backing.RECHECK
        if not hold:
            return ""
        return scan_backing.UNCLEAR_MARGIN if hold.get("issue") == "clearance" else scan_backing.REPEATED_MARGIN
    except (OSError, RuntimeError, ValueError, SyntaxError, Image.DecompressionBombError):
        return "missing"


def _editable_margin(library: Path, row: dict) -> str:
    """Direct imports can have archived inputs but still lack receipts for the editable crops."""
    direct = row.get("scan_pairing") == "direct"
    if (row.get("capture_source") or row.get("folder_originals") or row.get("source_digest")
            or (row.get("scan_pairing") and not direct)
            or any(bool(row.get(side + "_original")) != direct or row.get(side + "_backing")
                   or (not direct and row.get(side + "_crop_sha256"))
                   for side in ("front", "back"))):
        return ""
    # A partial measurement can retain its existing bound. A claim of all eight
    # visible corners must agree with the working perimeter on both faces.
    complete = all(str(row.get(k)) == "4" for k in ("corners_seen", "back_corners_seen"))
    clearance = ""
    for side in ("front", "back"):
        relative = Path(row.get(side + "_file") or "")
        if relative.is_relative_to("images") and ".." not in relative.parts:
            path = library.resolve() / relative
            issue = _working_margin(path, scanner_evidence.file_stamp(path), scans.valid_dpi(row.get("dpi")))
            if issue == scan_backing.UNCLEAR_MARGIN:
                if complete:
                    clearance = issue
            elif issue:
                return issue
    return clearance


def inconsistent_scale(library: Path, row: dict) -> bool:
    """A changed working image can invalidate older measurements even without a scanner receipt."""
    return _geometry_issue(library, row, check_feed=False) == "scale"


def inconsistent_feed(library: Path, row: dict) -> bool:
    """Contradictory duplex feed geometry on one pair, including before first measurement."""
    return _geometry_issue(library, row, check_feed=True, check_scale=False) == "alignment"


def _geometry_issue(library: Path, row: dict, *, check_feed: bool, check_scale: bool = True) -> str:
    from card_grading import app_cards

    photo = row.get("capture_source") == "photo"
    if photo and not check_feed:
        return ""
    if check_scale and scans.scale_conflict(row):
        return "scale"
    size = ""
    profiles = []
    root = library.resolve()
    for side in ("front", "back"):
        relative = Path(row.get(side + "_file") or "")
        if relative.is_relative_to("images") and ".." not in relative.parts:
            path = root / relative
            conflict, observed, feed = _scale_reading(path, scanner_evidence.file_stamp(path), row.get("dpi"),
                                                      row.get("card_size"))
            if check_scale and not photo and (conflict or (size and observed and size != observed)):
                return "scale"
            size = observed
            profiles.append(feed)
    if check_feed and len(profiles) == 2:
        return app_cards.feed_issue(*profiles)
    return ""


def _one_reading(members: list[dict]) -> bool:
    """Compare the readings on a common source, including any per-corner findings."""
    first = members[0]
    return len(members) == 1 or len({scan_backing.assessment_key(first, row) for row in members}) == 1


def joint_measurement(library: Path, members: list[dict]) -> bool:
    """Linking two single-pass results does not approve a combined measurement."""
    from card_grading import grader

    if not members:
        return False
    first = members[0]
    # Older linked results could pool incomplete margins and incompatible
    # printed frames. Keep the readings, but verify every contributing seal.
    for row in members:
        if (capture.intake_cut(row) or len(members) > 1) and (
                not row.get(scan_backing.MEASURE_MEDIA) or grader.measurement_binding(library, row)[1]):
            return False
    # An edit can call this before the current-evidence checks. Equal numbers of
    # participants do not establish that the approved group is still present.
    covered = False
    for field in (scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA):
        keys = first.get(field, "")
        if not isinstance(keys, str) or any(row.get(field, "") != keys for row in members[1:]):
            return False
        if keys:
            parts = list(scan_backing.receipt_parts(keys))
            if len(parts) != len(members):
                return False
            current = (sorted(scan_backing.assessment_key(row, row) for row in members)
                       if field == scan_backing.ASSESSMENT else
                       sorted(grader.measurement_key(library, row) for row in members))
            if not current[0] or parts != current:
                return False
            covered = True
    return covered and _one_reading(members)


def historical_copies(library: Path, photos: tuple[tuple[str, str, str], ...], *,
                      existing=False) -> frozenset[tuple[str, str]]:
    """A journaled source upload is not necessarily a crop. Check exact matches only."""
    if not photos:
        return frozenset()
    db = library / catalogue.CATALOGUE_DB_FILE
    stamps = tuple(scanner_evidence.file_stamp(db.with_name(db.name + suffix))
                   for suffix in ("", "-wal", "-journal"))
    return _historical_copies(library, stamps, photos, existing)


@lru_cache(maxsize=16)
def _historical_copies(library: Path, stamps: tuple, photos: tuple, existing: bool) -> frozenset[tuple[str, str]]:
    """Cache only the face decisions for this database snapshot, never the saved images."""
    found = set()
    candidates = tuple({digest for _, _, digest in photos})
    for start in range(0, len(candidates), 400):
        block = candidates[start:start + 400]
        query = "SELECT digest FROM activity_images WHERE digest IN (" + ",".join("?" for _ in block) + ")"
        found.update(digest for digest, in catalogue.review_data(library, query, block))
    if not found:
        return frozenset()

    # The first use as a working image determines whether this was a genuine
    # upload saved byte-for-byte or a crop of different source material.
    owners = {}
    search = next(iter(found)) if len(found) == 1 else '"images/'
    query = "SELECT payload FROM activity WHERE instr(payload, ?) ORDER BY seq"
    for (payload,) in catalogue.review_data(library, query, (search,)):
        try:
            event = json.loads(payload)
            if not event.get("images") and not event.get("originals"):
                continue
            for path, digest in event.get("originals", {}).items():
                if path.startswith("images/") and digest in found:
                    owners.setdefault(digest, set())
            crops = {digest for path, digest in event.get("images", {}).items()
                     if path.startswith("images/") and digest in found}
            before, after, uploaded = {}, {}, {}
            for cid, change in event.get("cards", {}).items():
                for side in ("front", "back"):
                    old, new = change["values"].get(side + "_input_sha256", ("", ""))
                    if old in found:
                        before[old] = (cid, side)
                    if new in found:
                        after[new] = (cid, side)
                        if change["values"].get(side + "_crop_sha256", ("", ""))[1] == new:
                            uploaded[new] = (cid, side)
            for digest in crops:
                owners.setdefault(digest, {uploaded[digest]} if digest in uploaded else set())
            # A verified exchange or reversal transfers the same raw input.
            # A later unrelated upload never grants ownership of an old crop.
            for digest in before.keys() & after.keys():
                if existing and before[digest] in owners.get(digest, ()):
                    owners[digest].add(after[digest])
        except (AttributeError, TypeError, ValueError, KeyError, IndexError, RecursionError):
            return frozenset((cid, side) for cid, side, raw in photos if raw in found)
    return frozenset((cid, side) for cid, side, raw in photos if raw in owners and (cid, side) not in owners[raw])


def reused_photos(library: Path, rows: list[dict]) -> set[tuple[str, str]]:
    """Find a retake made from another working crop, including a crop restored by Undo.

    Index each archived capture once. A photo can be byte-identical to its own
    working image. Its own crop and saved original never establish a second use.
    """
    photos = [(r["card_id"], side, r.get(side + "_input_sha256"))
              for r in rows if r.get("recovery_position") and r.get("capture_source") == "photo"
              for side in ("front", "back") if not r.get(side + "_backing")]
    if not photos:
        return set()
    crops = {digest for r in rows if r.get("source_digest") for side in ("front", "back")
             if (digest := r.get(side + "_crop_sha256")) and digest != r.get(side + "_input_sha256")}
    copied = {(cid, face) for cid, face, raw in photos if raw in crops}
    pending = tuple(item for item in photos if item[2] and item[2] not in crops)
    return copied | historical_copies(library, pending, existing=True)


def review_pages(library: Path, rows: list[dict]) -> tuple[set[str], dict[str, str]]:
    """One read of the current pages for the two projections of the same catalogue snapshot."""
    from card_grading import identify_media

    disputed, shared = page_identity.review(library, rows)
    copied = disputed | {cid for cid, _ in reused_photos(library, rows)}
    copied.update(identify_media.repeated_pages(library, rows))
    return copied, shared


def holds(library: Path, rows: list[dict], only: set[str] | None = None, *, grading: bool = False,
          identity_only: bool = False,
          shared_images: set[str] | None = None, retained: set[str] | None = None,
          pages: tuple[set[str], dict[str, str]] | None = None) -> dict[str, str]:
    """A disputed member cannot keep supplying grade evidence to another capture of the same card.

    The returned map is for this operation only. In particular, do not write its projection back
    to the catalogue. Restoring the original files must restore the saved readings and history.
    """
    from card_grading import (
        activity,
        app_cards,
        confidence,
        copy_positions,
        grader,
        identity_review,
        specimens,
    )

    originals = specimens.original_cards(rows)
    roots = {originals[cid]["card_id"] for cid in only if cid in originals} if only is not None else None
    unresolved = [r["card_id"] for r in rows if not r.get("card_code")
                  and (roots is None or originals[r["card_id"]]["card_id"] in roots)]
    records = identity_drafts.records(library, ids=unresolved)
    disputed, shared = pages if pages is not None else review_pages(library, rows)
    copied = disputed.copy()
    copied.update(activity.shared_images(library, rows) if shared_images is None else shared_images)
    # Suspending a link pauses the transfer. It cannot resolve which
    # physical copy owns a disputed page, even in a single-card query.
    copied = duplicates.linked_owners(rows, copied)
    groups, blocked = {}, {}
    expected, present, all_captures = {}, {}, {}
    for row in rows:
        root = originals[row["card_id"]]["card_id"]
        if roots is not None and root not in roots:
            continue
        all_captures.setdefault(root, []).append(row)
        cid = row["card_id"]
        # Plastic rules out measuring a photo. A dispute about which faces belong
        # together still applies to every linked scan of the physical card.
        if (root != _root(row) or (root == cid and row.get("duplicate") == duplicates.RESCAN)
                or cid in copied or capture.pair_flagged(row)
                or confidence.capture_issue(row) == confidence.PAIR_ISSUE
                or identity_review.needs_pair_check(library, row, records=records)):
            blocked[root] = "pair"
        if protection.held(row):
            continue
        groups[cid] = root
        if cid in shared and blocked.get(root) != "pair":
            blocked[root] = "protected"
        if blocked.get(root) == "pair":
            continue
        if row.get(scan_backing.ASSESSMENT):
            expected.setdefault(root, set()).update(scan_backing.receipt_parts(row[scan_backing.ASSESSMENT]))
            present.setdefault(root, set()).add(scan_backing.assessment_key(row, row))
        if not app_cards.intact_sources(library, row):
            blocked.setdefault(root, "missing")
        elif (not row.get("source_digest") and not row.get("folder_originals")
              and row.get("front_file") and row.get("back_file")
              and (row.get("corners_seen") or row.get("ai_grade"))
              and not grader.pair_digest(library, row)):
            blocked.setdefault(root, "missing")
        # A front-only import can have an intact original and a broken
        # working file. Check every supplied face, even before measurement.
        # Reuse the stamped pixel cache. Guided capture can still record a
        # repair result, never a grade, for a missing extra pass.
        elif ((row.get("front_file") or row.get("back_file"))
              and not row.get("source_digest") and not row.get("folder_originals")
              and (grading or not row.get("rescan_step"))
              and not all(page_identity.pixels(app_cards._library_file(library, row[side + "_file"]))
                          for side in ("front", "back") if row.get(side + "_file"))):
            blocked.setdefault(root, "missing")
        elif scan_backing.issue(row, identity_only=identity_only and not grading):
            blocked.setdefault(root, "missing")
        elif row.get(scan_backing.COLUMN) == "scale":
            blocked.setdefault(root, "scale")
        elif issue := _geometry_issue(library, row, check_feed=grading and bool(
                row.get(scan_backing.MEASURE_MEDIA) or row.get(grader.AI_MEDIA)
                or any(row.get(name) for name in (*app_cards.MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS)))):
            blocked.setdefault(root, issue)
    joined = {root for root, group in all_captures.items() if len(group) > 1}
    conflicts = copy_positions.Positions(library, rows, joined).blocked if joined else {}
    for root, group in all_captures.items():
        if len(group) > 1 and (any(scan_backing.moved_pair(r) for r in group)
                               or match_evidence.copy_conflict(library, group)):
            blocked[root] = "pair"
        elif root in conflicts:
            # The pair itself may still support its own identity and catalogue quote.
            # Never let a different member or a pooled grade stand in for this scan.
            blocked.setdefault(root, scan_backing.POSITIONS)
    for root, checksums in expected.items():
        if checksums != present[root]:
            blocked.setdefault(root, "missing")
    if grading:
        # Preserve measurements and do not prevent remeasurement, repairs or a professional return.
        from card_grading import measurement_review, rescan_center

        records = measurement_review.queue_records(library)
        # All captures count for custody. Only the loose passes below can
        # contribute to a joint measurement, even if more photos are linked.
        participants = Counter(groups.values())
        versions = {}
        measured, actual, linked, disputed = {}, {}, {}, {}
        pending_single: set[str] = set()
        unverified: set[str] = set()
        for row in rows:
            cid = row["card_id"]
            if cid not in groups:
                continue
            root = groups[cid]
            linked.setdefault(root, []).append(row)
            # A working image can also go missing by losing its reference.
            # Do not project an old front measurement onto a back-only card,
            # or let a single front claim measured back corners. A reviewed
            # group can supply a face from a different pass.
            if participants[root] == 1 and (
                (not row.get("front_file") and any(row.get(k) for k in (
                    "scan_grade", "condition_grade", "corners_seen", "back_corners_seen", "ai_grade",
                    "centering_left_right", "centering_top_bottom", "centering_worst")))
                or (not row.get("back_file") and row.get("back_corners_seen") not in (None, "", "0"))
            ):
                blocked.setdefault(root, "missing")
            record = records.get(cid, {})
            paused = measurement_review.grading_hold(row, record, library=library, group=all_captures.get(root))
            if cid != root and (confidence.linked_capture_issue(row) or scan_backing.review_advice(row)
                                or row.get(scan_backing.CONFLICT)):
                blocked.setdefault(root, scan_backing.RECHECK)
            # A single archived scan can have only a backing receipt.
            legacy = True
            if seal := row.get(scan_backing.MEASURE_MEDIA):
                parts = scan_backing.receipt_parts(seal)
                if len(parts) != participants[root]:
                    # Separate one-pass receipts do not bind a shared result.
                    unverified.add(root)
                    blocked.setdefault(root, scan_backing.RECHECK)
                measured.setdefault(root, set()).update(parts)
                key, legacy, version = grader.measurement_receipt(library, row)
                versions.setdefault(root, set()).add(version)
                # A current one-pass receipt still describes this scan
                # after a new peer joins. Keep the group on hold above,
                # without re-running its individual measurement as legacy.
                legacy = legacy or len(parts) not in (1, participants[root])
                if not key or key not in parts:
                    unverified.add(root)
                    blocked.setdefault(root, scan_backing.RECHECK)
                actual.setdefault(root, set()).add(key)
            elif edge_review.loose_scan_pair(row) and (row.get("corners_seen") or row.get(grader.AI_MEDIA)):
                # An estimate binds the image pair, not the measurements that informed it.
                blocked.setdefault(root, scan_backing.RECHECK)
            elif (not grader.archived_pair(row) and not row.get(grader.AI_MEDIA)
                  and not confidence.ai_issue(row)):
                # An old, unbound pair can be measured again without losing the saved grade or submission history.
                blocked.setdefault(root, scan_backing.RECHECK)
            # A disputed outline can spare the other face only when both
            # faces are bound. Some single archived scans have that binding
            # in the original crop and backing assessment receipts above.
            if not seal and (participants[root] > 1 or (
                row.get("back_file") and not (grader.archived_pair(row) and row.get(scan_backing.ASSESSMENT))
            )):
                unverified.add(root)
            # A previous measurement could treat the visible fragment as a
            # complete border, even with just one pass. Keep the history and
            # require a fresh reading before projecting a grade or ceiling.
            # Linked passes have their own receipt check below, after checking
            # for contradictory faces. Fresh intakes have no result to withhold.
            if (legacy and participants[root] == 1 and capture.intake_cut(row)
                    and (seal or any(row.get(name) for name in app_cards.MEASURE_COLUMNS)
                         or row.get("ai_grade") or row.get(grader.AI_MEDIA))):
                blocked.setdefault(root, scan_backing.RECHECK)
            if paused:
                # An unapplied proposal can leave one independently verified
                # reading intact. Still run every check on that saved pass.
                if (cid == root and len(all_captures[root]) == 1 and not legacy
                        and record.get("hold_run") and record.get("binding")
                        and record.get("signature") and record.get("group") == [cid]):
                    pending_single.add(cid)
                else:
                    blocked.setdefault(root, scan_backing.RECHECK)
            if legacy and blocked.get(root, scan_backing.RECHECK) == scan_backing.RECHECK:
                if findings := edge_review.legacy_findings(library, row, single_pass=participants[root] == 1):
                    if "missing" in findings:
                        # A recheck cannot recover absent or unrecognized working files.
                        # Show Scan repair instead of offering them as older measurements.
                        blocked[root] = "missing"
                        disputed.pop(root, None)
                        continue
                    blocked[root] = scan_backing.RECHECK
                    if faces := findings & {"front", "back"}:
                        disputed.setdefault(root, set()).update(faces)
        for root, keys in measured.items():
            # Two older seals may each match their own image pair while
            # contradicting one another about the readings they share.
            # A combined pass cannot have used two different generations.
            # Keep both faces on hold even if the saved numbers coincide.
            if keys != actual[root] or len(versions[root]) != 1 or not _one_reading(linked[root]):
                unverified.add(root)
                blocked.setdefault(root, scan_backing.RECHECK)
        # The receipt binds both faces. Narrow a hold to just the disputed
        # frame only if the rest of the saved assessment is still accounted for.
        for root, faces in disputed.items():
            if blocked.get(root) == scan_backing.RECHECK:
                reasons = scan_backing.UNBOUND_FRAME_RECHECKS if root in unverified else scan_backing.OUTLINE_RECHECKS
                blocked[root] = next(key for key, sides in reasons.items() if sides == faces)
        # A label that predates the current editor may have left a joint
        # result on the loose scan. Require the remaining evidence to stand
        # alone even before the operator separates or deletes the repeat.
        protected_groups = {r["card_id"]: captures for root, captures in all_captures.items()
                            if len(captures) > 1 and (root not in blocked
                                                      or blocked[root] in scan_backing.MEASUREMENT_RECHECKS)
                            for r in captures if protection.held(r)}
        if protected_groups:
            for member in protection.derived_peers(library, rows, set(protected_groups), groups=protected_groups):
                blocked[groups[member]] = scan_backing.PROTECTED_PEER
        for root, members in linked.items():
            # A stale measurement should never conceal a stronger reason
            # to separate faces. Keep custody and unreadable-file vetoes.
            if len(members) > 1 and (root not in blocked or blocked[root] in scan_backing.MEASUREMENT_RECHECKS):
                if issue := rescan_center.group_disagreement(library, members):
                    blocked[root] = issue
                elif root not in blocked:
                    if not joint_measurement(library, members):
                        blocked[root] = scan_backing.RECHECK
                elif (retained is not None and blocked[root] == scan_backing.RECHECK
                      and root not in unverified and len(all_captures[root]) == len(members)
                      and any(members[0].get(key) for key in scan_backing.REVIEW_SIGNALS)
                      and joint_measurement(library, members)):
                    # A warning shared by a verified group is itself a reason
                    # to pause. Preserve just the warning for inspection.
                    retained.update(row["card_id"] for row in members)
            if root not in blocked:
                for row in members:
                    if ((row.get(scan_backing.MEASURE_MEDIA) or row.get(grader.AI_MEDIA))
                            and (issue := _editable_margin(library, row))):
                        blocked[root] = issue
                        break
        # A return on the wrong copy must not silently start a new grading job.
        # The submission check only asks for non-grading evidence, so a disputed
        # result never blocks a scan repair, an identification or its own Undo.
        for cid, record in specimens.projections(library, rows, selected=set(groups)).items():
            if record.conflict:
                blocked.setdefault(groups[cid], scan_backing.RETURN_REVIEW)
        if retained is not None:
            retained.update(pending_single.difference(blocked))
        for root in pending_single:
            blocked.setdefault(root, scan_backing.RECHECK)
    result = {cid: blocked[root] for cid, root in groups.items() if root in blocked}
    # Plastic excludes measurement. It cannot make an unresolved pair
    # reliable for identification, pricing, or later removal of the label.
    for root, captures in all_captures.items():
        if blocked.get(root) in ("pair", scan_backing.POSITIONS):
            result.update((row["card_id"], blocked[root]) for row in captures)
    return result


def problem(library: Path, rows: list[dict], cid: str, *, grading: bool = False) -> str:
    return holds(library, rows, {cid}, grading=grading).get(cid, "")


@lru_cache(maxsize=1)
def _media_paths(library: Path, revision: str) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Only rebuild the list on a catalogue change. Polling never hashes entire scans."""
    names, archives = set(), set()
    # A photo with no model reading can still be the evidence for a professional return.
    submitted = set(catalogue.review_data(
        library, "SELECT c.card_id,c.scanned_at FROM capture_identities c JOIN grading_submissions s "
                 "ON c.capture_id=s.capture_id WHERE s.voided_at IS NULL"))
    query = "SELECT data_json FROM cards"
    for (data,) in catalogue.review_data(library, query):
        row = card_store.parse(data)
        recorded = (row["card_id"], row.get("scanned_at") or "") in submitted
        files, manifests = _card_paths(
            library, row.get("load_id") or "", bool(row.get("recovery_position")),
            bool(row.get("read_media_sha256")), capture.keeps_uploads(row), recorded,
            bool(row.get("source_digest")), row.get("capture_source") == "photo",
            tuple((row.get(side + "_file") or "", row.get(side + "_original") or "") for side in ("front", "back")))
        names.update(files)
        archives.update(manifests)
    return tuple(sorted(names, key=str)), tuple(sorted(archives, key=str))


@lru_cache(maxsize=16384)
def _card_paths(
    library: Path, load: str, recovery: bool, read: bool, uploads: bool, recorded: bool,
    sealed: bool, photo: bool, sides: tuple[tuple[str, str], ...],
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Reuse path construction across revisions. File existence, contents and metadata are always checked live."""
    if photo and not (sealed or read or uploads or recorded):
        return (), ()
    names, archives = [], []
    if recovery and re.fullmatch("[0-9a-f]{32}", load):
        archives.append(library / recovery_archive.RECOVERIES / load / "recovery.json")
    for working, original in sides:
        crop = Path(working)
        if crop.is_relative_to("images") and ".." not in crop.parts:
            names.append(library / crop)
            if read:
                names.append(library / capture.ORIGINALS_DIR / crop.relative_to("images"))
        page = Path(original)
        if scanner_evidence.recovered_page(page, load):
            archives.append(library / page.parent / "recovery.json")
        elif scanner_evidence.archived_page(page, load):
            archives.append(library / page.parent / "manifest.json")
            names.append(library / page)
        elif ((recorded or uploads or recovery) and page.is_relative_to(capture.ORIGINALS_DIR)
              and ".." not in page.parts):
            names.append(library / page)
    return tuple(names), tuple(archives)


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
                 if scanner_evidence.PAGE.fullmatch(name) or name in scanner_evidence.RECEIPTS
                 or scanner_evidence.DIAGNOSTIC.fullmatch(name))


_STAMP = struct.Struct("<QQQqq")


def _stamp_bytes(path: Path) -> bytes:
    """Retain every timestamp and file identity bit without formatting thousands of tuples per poll."""
    stamp = scanner_evidence.file_stamp(path)
    if not stamp:
        return b"\0"
    try:
        return b"\1" + _STAMP.pack(*stamp)
    except struct.error:  # E.g. a filesystem with wider inode numbers.
        return b"\2" + repr(stamp).encode()


def media_revision(library: Path, revision: str) -> str:
    """A vanished or replaced file must invalidate an open card and submission draft."""
    if not revision:
        return ""
    digest = hashlib.sha256()
    paths, manifests = _media_paths(library.resolve(), revision)
    for path in paths:
        digest.update(_stamp_bytes(path))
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
