"""Reversible measurement changes, grouped by physical card and bound to the exact scans."""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
import uuid
from collections import Counter
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path
from typing import NamedTuple

from card_grading import (
    activity,
    capture,
    catalogue,
    condition,
    confidence,
    duplicates,
    evidence_checks,
    grader,
    miscut,
    prices,
    protection,
    scan_backing,
    scanner_evidence,
    specimens,
)
from card_grading import scans as scan_images
from card_grading.app_cards import (
    MEASURE_COLUMNS,
    cards_of,
    finest_scans,
    intact_measure_media,
    intact_sources,
    is_stale,
    measure_centering,
    measurement_groups,
    media_guard_state,
    same_card,
)
from card_grading.app_settings import STEP_MEASURE, ApiError, Job, read_catalogue

REVISION = "measurement_revision"
FIELDS = (*MEASURE_COLUMNS, REVISION)
_OPTIONAL_DEFAULTS = dict.fromkeys((scan_backing.COLUMN, scan_backing.EXTRA, scan_backing.CONFLICT,
                                    scan_backing.ASSESSMENT, *scan_backing.OPTIONAL_READINGS), "")
_BINDING_FIELDS = (
    "scanned_at", "image_revision", "front_file", "back_file", "dpi", capture.SIZE_COLUMN,
    "front_crop_sha256", "back_crop_sha256", "front_input_sha256", "back_input_sha256",
    "front_original", "back_original", "front_backing", "back_backing",
    "source_digest", "manifest_sha256", "feed_cut_before_edit", *FIELDS,
)
_REQUEST_FIELDS = (
    "reason", "locations", "priority", "limit", "revision", "manual",
    "grading_hold", "hold_run", "image", "binding", "signature", "group",
)
_HIDDEN_CHANGE_FIELDS = ("signature", "before", "after", "_retired_request", "_retired_record", "_restored_request",
                         "_restrictions", "_undone_sources")
ACTIONS = {"apply": ("pending", "saved"), "undo": ("saved", "undone"), "dismiss": ("pending", "dismissed")}
STATES = ("pending", "protected", "saved", "undone", "dismissed")
REPAIR_LINK = ("Check both faces of every pass in Scan repair. Restore any missing originals or "
               "separate the incomplete pass before measuring again.")
KEEP_EARLIER = ("Check the originals before raising the earlier limit. The previous measurement could not "
                "be verified. Keeping this record leaves grading on hold.")
REMEASURE_CUT = ("The preview cannot verify the paper edges and printed borders with the current checks. "
                 "Measure again using the saved scans before applying this change.")
SITE = re.compile(r"((?:front|back) (?:top|bottom|left|right)(?:-left|-right)? (?:corner|border)) ")
BACK_CENTRING = re.compile(r"back off centre \((\d+)/(\d+) or (\d+)/(\d+)\)")
SCOPES = {"stale": "Older measurements", "waiting": "Waiting cards", "all": "All cards", "card": "One card"}


def _snapshot(row: dict) -> dict:
    return {k: row.get(k) or "" for k in FIELDS}


def row_binding(row: dict) -> str:
    """Digest of one row's scan sources, orientation and saved measurement state, excluding owner/price fields."""
    # Absent optional evidence must not invalidate a pending request from an older catalogue.
    values = [str(row.get(k) or "") for k in _BINDING_FIELDS if k != condition.BACK_CENTERING_GRADE or row.get(k)]
    values.append("1" if capture.is_cut_off(row) else "0")
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _hash_media(digest, library: Path, row: dict, *, cached: bool) -> None:
    root = library.resolve()
    for key in ("front_file", "back_file"):
        try:
            path = (library / (row.get(key) or "")).resolve()
            if path.is_relative_to(root) and path.is_file():
                # Reuse stamped evidence when listing past decisions. Verify fresh bytes before any write.
                stamp = scanner_evidence.file_stamp(path) if cached else ()
                if stamp and (value := scanner_evidence._digest_at(path, stamp)):
                    digest.update(bytes.fromhex(value))
                else:
                    digest.update(hashlib.sha256(path.read_bytes()).digest())
                continue
        except OSError:
            pass
        digest.update(b"missing")


def _signature(library: Path, scans: list[dict], *, cached: bool = False) -> str:
    """Ignore prices, triage and personal grades. A different scan, even at the same path, invalidates review."""
    digest = hashlib.sha256()
    for row in scans:
        info = [row.get(k) or "" for k in ("card_id", "scanned_at", "front_file", "back_file", "dpi", "card_code")]
        if capture.keeps_uploads(row) or any(row.get(k) for k in ("source_digest", "front_backing", "back_backing")):
            info.extend(row.get(k) or "" for k in ("source_digest", "front_original", "back_original",
                                                    "front_backing", "back_backing", "manifest_sha256",
                                                    "front_crop_sha256", "back_crop_sha256"))
            info.append(intact_sources(library, row))
        if row.get("feed_cut_before_edit"):
            info.extend(("feed_cut_before_edit", row["feed_cut_before_edit"]))
        digest.update(json.dumps([*info, capture.is_cut_off(row)]).encode())
        _hash_media(digest, library, row, cached=cached)
    return digest.hexdigest()


def _mini(row: dict) -> bool:
    return row.get(capture.SIZE_COLUMN) == scan_images.MINI or (row.get("brand") or "").upper().endswith(" MINI")


def _scan_signature(library: Path, scans: list[dict], *, cached: bool = False) -> str:
    """Bind queue holds and guided requests to exact scan bytes, orientation and backing."""
    digest = hashlib.sha256()
    for row in scans:
        mini = _mini(row)
        info = [row.get(k) or "" for k in ("card_id", "scanned_at", "image_revision",
                                           "front_file", "back_file", "dpi", capture.SIZE_COLUMN)]
        if capture.keeps_uploads(row) or any(row.get(k) for k in ("source_digest", "front_backing", "back_backing")):
            info.extend(row.get(k) or "" for k in ("source_digest", "front_original", "back_original",
                                                    "front_backing", "back_backing", "manifest_sha256",
                                                    "front_crop_sha256", "back_crop_sha256"))
            info.append(intact_sources(library, row))
        if row.get("feed_cut_before_edit"):
            info.extend(("feed_cut_before_edit", row["feed_cut_before_edit"]))
        digest.update(json.dumps([*info, capture.is_cut_off(row), mini]).encode())
        _hash_media(digest, library, row, cached=cached)
    return digest.hexdigest()


def _groups(rows: list[dict]) -> dict[str, list[dict]]:
    together = measurement_groups(rows)
    return {r["card_id"]: [r, *(s for s in together.get(r["card_id"], []) if s is not r)] for r in rows
            if r.get("duplicate") != duplicates.RESCAN and not protection.held(r) and not capture.pair_flagged(r)}


def restrictions(scans: list[dict]) -> dict:
    """Bind approvals to review flags on every contributing pass, without retiring a warning."""
    return {r["card_id"]: [r.get("status") == capture.STATUS_REVIEW, r.get("miscut") or ""] for r in scans
            if r.get("status") == capture.STATUS_REVIEW or miscut.held(r)}


def initial_sources(library: Path, rows: list[dict], ids: set[str]) -> dict[str, tuple]:
    """Bind background work to the same scan group and measurement revision it started with."""
    return {cid: (_signature(library, scans), [_snapshot(r) for r in scans], restrictions(scans))
            for cid, scans in _groups(rows).items() if cid in ids}


def _limit(row: dict) -> int | None:
    value = row.get("scan_grade") or ""
    return prices.scan_grade(row) or (int(value) if str(value) in {str(n) for n in range(1, 11)} else None)


def _site_findings(row: dict) -> dict[tuple[str, str], float]:
    """Keep every recorded site, including less prominent wear on a second corner."""
    findings = {}
    for note in (row.get("condition_note") or "").split(";"):
        if not (match := SITE.match(note.strip())):
            continue
        detail = match.string[match.end():]
        wear = re.fullmatch(r"worn back ([0-9]+(?:[.][0-9]+)?) mm", detail)
        key = match[1], "wear" if wear else detail
        findings[key] = max(findings.get(key, 0), float(wear[1]) if wear else 0)
    return findings


def _prior_limit(row: dict) -> int | None:
    """An ineligible 10 may hide a stricter measured centering limit in the old record."""
    if (limit := _limit(row)) is None and prices.recorded_condition(row) == 10:
        return prices.centring_grade(row)
    return limit


def _clear_prior_signals(row: dict) -> bool:
    """The excluded photo and the remaining scan must agree on an otherwise clear reading."""
    if (not confidence.fine_scale(row) or confidence.coarse_corners(row) or confidence.repeated_image(row)
            or confidence.linked_capture_issue(row) or confidence.capture_issue(row)
            or any(row.get(k) for k in (scan_backing.CONFLICT, scan_backing.EXTRA, scan_backing.UNVERIFIED_TIPS,
                                        "centering_inferred", "centering_cropped"))):
        return False
    if (sites := row.get(scan_backing.COLUMN)) and set(sites.split("|")) != scan_backing.SITES:
        return False
    if any(scan_backing.read(row, side).get("shadows") for side in ("front", "back")):
        return False
    status, _ = confidence._edge_results(row.get(confidence.EDGE_COLUMN), prices.centring_grade(row))
    return status in ("clear", "stable")


def _withdrawn_signals(library: Path, group: list[dict], after: dict, rows: list[dict] | None = None) -> str:
    """Retain small historical readings after excluding one protected pass.

    This is never an automatic change. There must be no earlier condition
    finding, both original receipts must still verify, the printed ratios
    must be unchanged and the loose assessment must be strictly less favorable.
    """
    if len(group) != 1:
        return ""
    old = group[0]
    new = old | after
    media = scan_backing.MEASURE_MEDIA
    if (old.get("condition_grade") != "10" or old.get("condition_note") != "seen in 2 scans"
            or len(scan_backing.receipt_parts(old.get(media))) != 2
            or not (0 < (_limit(new) or 0) <= (_prior_limit(old) or 0))
            or not (0 < (prices.recorded_condition(new) or 0) < 10)
            or not prices.centring_grade(old)
            or any(not old.get(k) or old[k] != new.get(k) for k in (
                "centering_left_right", "centering_top_bottom", "centering_worst"))
            or not capture.intake_cut(old) or not _lost_corners(old, new)
            or any(old.get(k) != "4" or (confidence._count(new.get(k)) or 0) < 2
                   for k in ("corners_seen", "back_corners_seen"))
            or old.get("capture_source") == "photo" or not confidence.ai_issue(new)):
        return ""
    # At two decimal places a value rounded *to* the boundary is ambiguous.
    # Only readings strictly below even the stricter edge limit can qualify.
    values = {}
    for name, boundary in (("corner_wear", condition.CORNER_LIMITS[10]),
                           ("border_marks", min(condition.CORNER_MARK_LIMITS[10], condition.EDGE_MARK_LIMITS[10]))):
        try:
            earlier, current = float(old.get(name)), float(after.get(name))
        except (TypeError, ValueError, OverflowError):
            return ""
        if not (0 <= earlier < boundary and 0 <= current < boundary):
            return ""
        values[name] = earlier
    if not _weaker_condition(old, new):
        return ""
    if rows is None:
        rows = read_catalogue(library)[1]
    peers = [r for r in rows if r.get("same_as") == old["card_id"] and r.get("duplicate") == duplicates.RESCAN]
    if (len(peers) != 1 or not protection.held(peers[0])
            or not all(_clear_prior_signals(r) and intact_sources(library, r) for r in (old, *peers))
            or not evidence_checks.joint_measurement(library, [old, *peers])
            or not evidence_checks.joint_measurement(library, [new])):
        return ""
    return (f"The earlier pair recorded {values['corner_wear']:.2f} mm of corner wear and "
            f"{values['border_marks']:.0%} border marks, both below the reporting limits. "
            "Those readings stay in history. Only the loose scan contributes to this correction.")


def _back_centring_worst(row: dict) -> int:
    """Largest whole-number back-centering percentage recorded in condition_note, or 0."""
    worst = 0
    for note in (row.get("condition_note") or "").split(";"):
        if match := BACK_CENTRING.fullmatch(note.strip()):
            worst = max(worst, int(match[1]), int(match[2]), int(match[3]), int(match[4]))
    return worst


def _back_centring_grade(row: dict) -> int | None:
    """Prefer the independently sealed limit. Older measurements only have a rounded note."""
    if limit := row.get(condition.BACK_CENTERING_GRADE):
        return int(limit) if limit in ("8", "9") else None
    worst = _back_centring_worst(row)
    if not worst:
        return 10
    # condition._limits only emits "back off centre" below grade 10, so a
    # rounded "75/25" note came from 75.0 < worst < 75.5 (grade 9, never 10).
    return min(condition._allowed(float(worst), condition.BACK_CENTRING_LIMITS), 9)


def _ambiguous_back(row: dict) -> bool:
    # A recorded 9 rules out a grade-8 back. A lower grade could come from unrelated wear.
    return (not row.get(condition.BACK_CENTERING_GRADE) and _back_centring_worst(row) == 90
            and prices.recorded_condition(row) != 9)


def _comparison_prior(library: Path, scan: dict, after: dict) -> dict:
    """Resolve a rounded 90/10 only by reproducing the complete original solo measurement."""
    cap = condition.BACK_CENTERING_GRADE
    if after.get(cap) != "9" or not _ambiguous_back(scan):
        return scan
    if (not prices.recorded_condition(scan) or not intact_sources(library, scan)
            or not evidence_checks.joint_measurement(library, [scan])):
        return scan
    fresh = scan.copy()
    measure_centering(library, [fresh], [fresh])
    # Keep the old receipts and snapshots in history. Only the comparison may
    # use the new field, and only if all other readings agree with the original.
    changed = {key for key in MEASURE_COLUMNS if (scan.get(key) or "") != (fresh.get(key) or "")}
    if (fresh.get(cap) == "9" and changed <= {cap, scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA}
            and evidence_checks.joint_measurement(library, [fresh])):
        return fresh
    return scan


def _weaker_condition(old: dict, new: dict, *, include_grade: bool = True) -> bool:
    """A tighter centering limit cannot compensate for discarded condition evidence."""
    for field in ("corner_wear", "border_marks", "condition_grade"):
        if not old.get(field) or (field == "condition_grade" and not include_grade):
            continue
        try:
            earlier = float(old[field])
            current = float(new.get(field) or 0)
        except (ValueError, OverflowError, TypeError):
            return True
        if not (math.isfinite(earlier) and math.isfinite(current)):
            return True
        if field == "condition_grade":
            if not 1 <= current <= earlier <= 10:
                return True
        elif current < earlier:
            return True
    old_bg, new_bg = _back_centring_grade(old), _back_centring_grade(new)
    if old_bg is None or new_bg is None or old_bg < new_bg:
        return True
    if new.get(condition.BACK_CENTERING_GRADE) == "9" and _ambiguous_back(old):
        return True
    if old_bg < 10 and (old_cg := prices.recorded_condition(old)) is not None:
        new_cg = prices.recorded_condition(new)
        if new_cg is None or new_cg > new_bg or (new_cg > old_cg and _ambiguous_back(old)):
            return True
    readings = _site_findings(new)
    return any(key not in readings or readings[key] < value for key, value in _site_findings(old).items())


def supported_sites(row: dict) -> set[str]:
    """A visible tip on a full scanner frame still needs its own backing evidence."""
    seen = set((row.get("measured_sites") or "").split("|"))
    if row.get(scan_backing.COLUMN):
        covered = set(row[scan_backing.COLUMN].split("|")) & scan_backing.SITES
        seen -= {site + " corner" for site in scan_backing.SITES - covered}
    return seen


def missing_sites(row: dict) -> list[str]:
    """Only name a specific corner when its absence was actually measured."""
    if not row.get("measured_sites"):
        return []
    seen = supported_sites(row)
    return [f"{side} {site} corner" for side in ("front", "back") for site in condition.CORNERS
            if f"{side} {site} corner" not in seen and (side == "front" or row.get("back_corners_seen"))]


def guided_missing(row: dict, requested: list[str]) -> list[str]:
    """Guided acceptance needs the requested areas and, on scanner frames, all eight backed tips."""
    seen = supported_sites(row)
    required = list(requested)
    if row.get(scan_backing.COLUMN):
        required.extend(f"{side} {corner} corner" for side in ("front", "back") for corner in condition.CORNERS)
    return list(dict.fromkeys(site for site in required if site and site not in seen))


def guided_required(library: Path, rows: list[dict], original: dict, scan: dict | None = None,
                    requested: list[str] | None = None, *, records: dict | None = None,
                    cached: bool = True, has_active_request: bool | None = None) -> list[str]:
    """Sites a guided pass must establish. Stale queue requests cannot mask currently missing corners."""
    sites = list(requested) if requested is not None else [
        s for s in ((scan.get("rescan_sites") if scan else "") or "").split("|") if s]
    cid = original.get("card_id") or ""
    if has_active_request is None:
        base_rows = [r for r in rows if scan is None or r["card_id"] != scan.get("card_id")]
        base_group = _groups(base_rows).get(cid, [original])
        queue = queue_records(library) if records is None else records
        has_active_request = active(original, queue.get(cid, {}), library=library, group=base_group, cached=cached)
    if not has_active_request:
        sites.extend(missing_sites(original))
    return list(dict.fromkeys(site for site in sites if site))


def backing_issue(before: dict, after: dict) -> str:
    """A held partial inspection can add detail or lower a limit, but cannot raise one."""
    sites = after.get(scan_backing.COLUMN)
    disputed = after.get(scan_backing.EXTRA) or after.get(scan_backing.CONFLICT)
    if not (sites or disputed or before.get(scan_backing.COLUMN)) or not (old := _limit(before)):
        return ""
    if not sites or sites in (*scan_backing.HOLDS, "unverified"):
        return "Scanner evidence is missing or disputed. Check the original scans and measure again."
    if (_limit(after) or 0) > old and (disputed or guided_missing(after, [])):
        return "There is too little verified backing to raise this limit. Measure the saved scans again."
    return ""


def _lost_corners(old: dict, new: dict) -> bool:
    return any((confidence._count(old.get(k)) or 0) > (confidence._count(new.get(k)) or 0)
               for k in ("corners_seen", "back_corners_seen"))


def _replayed_receipt(old: dict, new: dict) -> bool:
    # The files reproduce the receipt but the earlier counts disagree. Such
    # a discrepancy is not a missing receipt from an unrelated former peer.
    prior = old.get(scan_backing.MEASURE_MEDIA)
    return bool(prior and prior == new.get(scan_backing.MEASURE_MEDIA))


def _protect(old: dict, new: dict, review: dict, *, receipt_only: bool = False,
             unverified_prior: bool = False, verified_archive: bool = False,
             withdrawn: str = "") -> tuple[str, list[str]]:
    before, after = _prior_limit(old) if unverified_prior else _limit(old), _limit(new)
    coverage = set((new.get("measured_sites") or "").split("|"))
    lost = list(dict.fromkeys(site for site, _ in _site_findings(old) if site not in coverage))
    if new.get(scan_backing.COLUMN) == "scale":
        return scan_backing.SCALE_ADVICE, lost
    if new.get(scan_backing.COLUMN) == "print":
        return scan_backing.PRINT_ADVICE, lost
    if new.get(scan_backing.COLUMN) == "alignment":
        return scan_backing.ALIGNMENT_ADVICE, lost
    if not new.get("corners_seen"):
        return "The saved images could not be measured. Check the files or capture both faces again.", lost
    if before and (advice := scan_backing.review_advice(new)):
        return advice, lost
    if before and not after:
        return "The new scan cannot support a limit. The earlier measurement is preserved.", lost
    if before and lost:
        return "The earlier finding at the " + " and ".join(lost) + " is no longer measurable.", lost
    if issue := confidence.location_issue(new):
        return issue.advice, lost
    # A disputed count alone cannot veto a conservative replacement. The recorded
    # damage locations above, backing checks below and the old limit still stand.
    if before and unverified_prior and after > before:
        return KEEP_EARLIER, lost
    # Measured wear and marks are observations even when neither pass
    # supports a numeric ceiling. Never infer agreement from two blanks.
    if not withdrawn and _weaker_condition(old, new, include_grade=unverified_prior or before is None):
        return "The new reading would drop an earlier condition finding. Inspect the original scans.", lost
    if before and _lost_corners(old, new) and (not unverified_prior or _replayed_receipt(old, new)):
        return "Fewer corners are visible than before. Keep the earlier measurement.", lost
    # A brand-new card still gets its initial inspection, including an honest 'unrated' result.
    if (not receipt_only and review["action"] == "rescan"
            and (before or is_stale(old) or old.get("corners_seen"))):
        # Correcting a false count on a verified archive must leave its
        # missing backing visible and grading paused. This is a review of
        # the stored result, never approval of the capture or another feed.
        if not (unverified_prior and _lost_corners(old, new) and review["ai_paused"]
                and grader.archived_pair(new) and new.get(scan_backing.ASSESSMENT)
                and verified_archive and not new.get(scan_backing.CONFLICT)
                and all((confidence._count(new.get(k)) or 0) >= 2 for k in ("corners_seen", "back_corners_seen"))
                and scan_backing.advice(new) == ("rescan", review["advice"])):
            return review["advice"], lost
    if before and after > before and review["level"] in ("low", "unrated"):
        return "There is too little evidence to raise this limit.", lost
    return backing_issue(old, new), []


_UNSEALED_PROTECTED_HOLDS = ("missing", "scale", "alignment", "print")


def _protected_hold(change: dict) -> bool:
    """A protected missing/scale/alignment/print hold never issues a linked receipt."""
    if change.get("state") != "protected":
        return False
    after = change.get("after")
    if not isinstance(after, dict) or after.get(scan_backing.COLUMN) not in _UNSEALED_PROTECTED_HOLDS:
        return False
    if (change.get("new") is not None or change.get("front") or change.get("back")
            or change.get("level") != "unrated" or not change.get("reason")):
        return False
    return all(not value for key, value in after.items() if key != scan_backing.COLUMN)


def _unchanged_direct_replay(library: Path, row: dict, after: dict) -> bool:
    """Recognize the original direct-import receipt only after an exact, current replay.

    The receipt predates perimeter checks. It must never validate a saved grade or a
    linked proposal. Here it can avoid a redundant decision if no reading changed.
    """
    stamp = scan_backing.MEASURE_MEDIA
    if row.get("scan_pairing") != "direct" or any(
            (row.get(k) or "") != value for k, value in after.items() if k != stamp):
        return False
    source = grader.measurement_source(library, row)
    if not source:
        return False
    key = scan_backing.assessment_key(row, row | {stamp: ""})
    return row.get(stamp) == hashlib.sha256((source + key).encode()).hexdigest()


def _changed_legacy_pair(library: Path, group: list[dict]) -> bool:
    """A mismatching model receipt may be the only remaining record of the earlier images."""
    return any(row.get(grader.AI_MEDIA)
               and row[grader.AI_MEDIA] != grader.pair_digest(library, row) for row in group)


def _has_input_receipt(scan: dict) -> bool:
    return bool(scan.get(scan_backing.ASSESSMENT) or scan.get("source_digest") or scan.get("folder_originals")
                or any(scan.get(side + suffix) for side in ("front", "back") for suffix in (
                    "_input_sha256", "_crop_sha256", "_original")))


def _unbound_prior(library: Path, scan: dict, group: list[dict], after: dict) -> bool:
    """Check each contributor's previous evidence independently of the new corner count."""
    media = scan_backing.MEASURE_MEDIA
    if receipt := scan.get(media):
        if protection.receipts_within_group(library, scan, group, check_individual=True):
            # Separate individual readings cannot certify that the common
            # assessment already considered the worse of the two scans.
            parts = scan_backing.receipt_parts(receipt)
            if len(parts) == len(group) and all(row.get(media) == receipt for row in group):
                return False
            # An authenticated individual limit from an incomplete view
            # can change when the group supplies the missing corners. Never
            # raise a peer's stricter limit or average away an observed centering limit.
            peer_limit, owner_limit = _prior_limit(scan), _prior_limit(group[0])
            new = scan | after
            competing = (
                (prices.centring_grade(scan) or 10) < (prices.centring_grade(new) or 0)
                or (scan is not group[0] and peer_limit is not None
                    and (owner_limit is None or peer_limit < owner_limit))
            )
            return not (len(parts) == 1 and grader.measurement_binding(library, scan) == (receipt, False)
                        and not _lost_corners(scan, after) and _lost_corners(after, scan)
                        and not _weaker_condition(scan, new, include_grade=False)
                        and not (competing and _loses_prior_evidence([scan], after)))
        return len(group) != 1 or not _unchanged_direct_replay(library, scan, after)
    # An input receipt authenticates an upload, not a prior limit. Preserve
    # its existing site protections. Only a verified scanner archive may
    # correct the over-count on such a record without supplying new images.
    if _has_input_receipt(scan):
        if _lost_corners(scan, after):
            if scan is not group[0]:
                return True
            return bool(scan.get(scan_backing.ASSESSMENT) and _verified_archive(library, group, after)
                        and not evidence_checks.joint_measurement(library, group))
        return _loses_prior_evidence([scan], after)
    # A first assessment on an unmeasured scan needs no corrective approval.
    return bool(scan.get("front_file") and scan.get("back_file")
                and any(scan.get(k) for k in ("corners_seen", "back_corners_seen", "condition_grade",
                                               "corner_wear", "border_marks", "condition_note", "scan_grade",
                                               "centering_worst", "measured_sites")))


def _joint_proposal(library: Path, group: list[dict], after: dict) -> bool:
    """The joint stamp binds side checksums. Each underlying side record must match them too."""
    members = [scan | after for scan in group]
    return (not any(scan_backing.issue(member) for member in members)
            and evidence_checks.joint_measurement(library, members))


def _corrective_measurement(library: Path, group: list[dict], after: dict) -> bool:
    """Require review of an unverified prior even when coverage and the overall grade look unchanged."""
    row = group[0]
    updated = after.get(scan_backing.MEASURE_MEDIA)
    if not any(_unbound_prior(library, scan, group, after) for scan in group):
        return False
    if len(group) > 1:
        return _joint_proposal(library, group, after)
    new = row | after
    if updated:
        return grader.measurement_binding(library, new) == (updated, False)
    return bool(grader.archived_pair(new) and not capture.intake_cut(new)
                and (new.get("front_backing") or new.get("back_backing"))
                and intact_sources(library, new) and not scan_backing.issue(new)
                and after.get(scan_backing.ASSESSMENT) == scan_backing.assessment_key(new, new))


def _verified_archive(library: Path, scans: list[dict], after: dict) -> bool:
    """Every page and side must reproduce the proposed backing and media receipts."""
    if not after.get(scan_backing.ASSESSMENT):
        return False
    members = [scan | after for scan in scans]
    return bool(all(grader.archived_pair(row) and intact_sources(library, row)
                    and not scan_backing.issue(row) for row in members)
                and evidence_checks.joint_measurement(library, members))


def _loses_prior_evidence(group: list[dict], after: dict, *, withdrawn: str = "") -> bool:
    """A shared change replaces the findings on every contributing scan."""
    for scan in group:
        # The preview stores only measurement fields. Validate them against
        # this participant's backing, image receipts and capture flags.
        new = scan | after
        if old := _prior_limit(scan):
            current = _limit(new)
            if not current or current > old:
                return True
        if (not withdrawn and _weaker_condition(scan, new)) or backing_issue(scan, new):
            return True
    return False


def _loses_linked_corners(library: Path, group: list[dict], after: dict, *, corrective: bool) -> bool:
    """Allow manual correction of an unsupported legacy count only on a verified joint reading."""
    if len(group) < 2:
        return False
    # A dispute on one pass cannot invalidate an authenticated count on another.
    lost = [scan for scan in group if _lost_corners(scan, after)]
    if not lost:
        return False
    if not corrective:
        return True
    for scan in lost:
        if (_replayed_receipt(scan, after)
                or (scan.get(scan_backing.MEASURE_MEDIA) and intact_measure_media(library, scan))
                or (scan.get(scan_backing.ASSESSMENT) and evidence_checks.joint_measurement(library, [scan]))):
            return True
    if _verified_archive(library, group, after):
        return False
    # The grade and recorded damage on every contributor are checked separately.
    # An unsupported count alone must not overrule the newly verified pair.
    return any(_has_input_receipt(scan) or scan.get("measured_sites") or scan.get(scan_backing.COLUMN)
               or not _prior_limit(scan) for scan in lost)


_PRIOR_LIMIT = "Retained the earlier condition limit"


def _carry_condition_limit(library: Path, old: dict, fresh: dict, *, disputed: bool) -> str:
    """Keep a lower historical ceiling on a fully measured, independently stricter single pass.

    Only a fresh, verified reading can carry the limit. Never copy an earlier physical
    measurement, rehabilitate lost wear, reduce an insufficient grade to make it pass,
    or turn a repeat into an independent measurement.
    """
    prior = old.get("condition_grade") or ""
    if (not disputed and _PRIOR_LIMIT not in (old.get("condition_note") or "")
            or not re.fullmatch("[1-9]", prior)
            or fresh.get("corners_seen") != "4" or fresh.get("back_corners_seen") != "4"
            or not fresh.get(scan_backing.MEASURE_MEDIA) or "|" in fresh[scan_backing.MEASURE_MEDIA]):
        return ""
    current, limit = prices.condition_grade(fresh), prices.scan_grade(fresh)
    if (not current or not limit or not limit <= int(prior) < current
            or not _limit(old) or limit > _limit(old)
            or _weaker_condition(old, fresh | {"condition_grade": prior})):
        return ""
    source = grader.measurement_source(library, fresh)
    if not source or grader.measurement_seal(source, fresh, fresh) != fresh[scan_backing.MEASURE_MEDIA]:
        return ""
    note = f"{_PRIOR_LIMIT} of {prior} despite a new visible condition reading of {current}."
    fresh["condition_grade"] = prior
    fresh["condition_note"] = "; ".join(filter(None, (fresh.get("condition_note"), note)))
    fresh[scan_backing.MEASURE_MEDIA] = grader.measurement_seal(source, fresh, fresh)
    scan_backing.bind_assessment([fresh], fresh)
    return note


def _change(library: Path, scans: list[dict], dpi: float, guided: dict | None = None, *,
            reconfirm: bool = False, rows: list[dict] | None = None, records: dict | None = None) -> dict | None:
    row = scans[0]
    signature = _signature(library, scans)
    copies = [s.copy() for s in scans]
    measure_centering(library, [copies[0]], copies)
    new = copies[0]
    after = {k: new.get(k) or "" for k in MEASURE_COLUMNS}
    hold_outcome = (
        after.get(scan_backing.COLUMN) in ("scale", "print", "alignment", "pair", scan_backing.POSITIONS)
        and all(not value for key, value in after.items() if key != scan_backing.COLUMN)
    )
    repair = len(scans) > 1 and not hold_outcome and not _joint_proposal(library, scans, after)
    if repair:
        after = dict.fromkeys(MEASURE_COLUMNS, "") | {scan_backing.COLUMN: "missing"}
        new = new | after
    # New location metadata alone does not require a decision on a previously measured card.
    # A previously protected recheck needs an explicit confirmation, even if the original readings return.
    if not repair and not guided and not reconfirm and all(
            all((s.get(k) or "") == v for k, v in after.items() if k != "measured_sites") for s in scans):
        return None
    unverified_prior = _corrective_measurement(library, scans, after)
    retained = ""
    if len(scans) == 1 and not guided:
        retained = _carry_condition_limit(library, row, new, disputed=unverified_prior)
        if retained:
            after = {k: new.get(k) or "" for k in MEASURE_COLUMNS}
            if not reconfirm and all((row.get(k) or "") == value for k, value in after.items()):
                return None
    # A personal grade or model estimate does not strengthen or weaken physical evidence.
    has_photo = any(scan.get("capture_source") == "photo" for scan in scans)
    previous = confidence.review(row | {"ai_grade": ""}, dpi, {}, has_photo=has_photo)
    linked_issue = next((issue for peer in scans[1:] if (issue := confidence.linked_capture_issue(peer))), None)
    review = confidence.review(new | {"ai_grade": ""}, dpi, {}, has_photo=has_photo, linked_issue=linked_issue)
    # Only an exact replay of a verified archived pass can update a
    # retired receipt without changing a single measurement or rescan need.
    receipt_only = (
        len(scans) == 1 and not guided and not reconfirm and capture.intake_cut(row)
        and grader.archived_pair(row) and bool(after.get(scan_backing.MEASURE_MEDIA))
        and row.get(scan_backing.ASSESSMENT) == scan_backing.assessment_key(row, row)
        and (not (token := row.get(scan_backing.MEASURE_MEDIA))
             or grader.measurement_binding(library, row) == (token, True))
        and all((row.get(k) or "") == v for k, v in after.items()
                if k not in (scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA))
    )
    # A cut page and every linked result carry a media receipt in addition to
    # the backing assessment. Require the exact participating archives, not an
    # absent receipt, before offering a lower, still incomplete count.
    verified_archive = (unverified_prior and review["action"] == "rescan"
                        and _verified_archive(library, scans, after))
    withdrawn = _withdrawn_signals(library, scans, after, rows) if unverified_prior else ""
    prior, *peers = [_comparison_prior(library, scan, after) for scan in scans]
    blocked, lost = _protect(prior, new, review, receipt_only=bool(receipt_only), unverified_prior=unverified_prior,
                             verified_archive=verified_archive, withdrawn=withdrawn)
    if not blocked and ((unverified_prior and _loses_prior_evidence(peers, after))
                        or any(_weaker_condition(s, s | after, include_grade=_limit(s) is None) for s in peers)):
        blocked = "Another pass recorded a stricter limit or more damage. Keep its earlier measurement."
    if not blocked and _loses_linked_corners(library, scans, after, corrective=unverified_prior):
        blocked = "Fewer corners are visible than before. Keep the earlier measurement."
    sites = lost or missing_sites(new)
    hold = (after.get(scan_backing.COLUMN) in _UNSEALED_PROTECTED_HOLDS
            and all(not value for key, value in after.items() if key != scan_backing.COLUMN)
            and bool(blocked or repair))
    if guided:
        required = guided_required(library, scans if rows is None else rows, row, guided,
                                   records=records, cached=False)
        if hold:
            sites = required
        else:
            missing = guided_missing(after, required)
            if missing:
                sites = missing
                blocked = ("Check the extra rows of the original Epson JPEG before handling this card again. "
                           "The requested corners still lack verified backing." if after.get(scan_backing.EXTRA)
                           else "The new scan still misses a requested area or its backing. Keep the saved assessment.")
            elif not all((library / (guided.get(f) or "")).is_file() for f in ("front_file", "back_file")):
                blocked = "The new scan needs both sides. Keep the saved assessment."
            elif not _limit(new):
                blocked = blocked or "There is still too little evidence for a scan limit."
    if repair:
        blocked = REPAIR_LINK
    if (_changed_legacy_pair(library, scans)
            or any(not intact_measure_media(library, s) and (guided or not _prior_limit(s)) for s in scans)):
        blocked = ("The saved images no longer match the earlier grading record. "
                   "Check both original files in Scan repair before measuring again.")
    reason = linked_issue.advice if linked_issue else review["limiter"]
    if retained:
        reason = retained + " " + reason
    if withdrawn:
        reason = withdrawn + " " + reason
    if unverified_prior:
        reason = ("The earlier result could not be verified. Compare the saved images "
                  "before accepting this measurement. " + reason)
        if review["action"] == "rescan" and not blocked:
            reason += " This correction still needs a rescan. " + review["advice"]
    return {"card_id": row["card_id"], "batch": row.get("batch") or "", "player": row.get("player") or "",
            "old": _limit(row), "new": _limit(new),
            "reason": blocked or reason, "unverified_prior": unverified_prior,
            "previous_reason": previous["limiter"], "previous_level": previous["level"],
            "old_front": row.get("corners_seen") or "", "old_back": row.get("back_corners_seen") or "",
            "front": new.get("corners_seen") or "", "back": new.get("back_corners_seen") or "",
            "level": review["level"], "locations": sites, "state": "protected" if blocked else "pending",
            "before": {s["card_id"]: _snapshot(s) for s in scans}, "after": after, "signature": signature,
            "_restrictions": restrictions(scans)}


def _new_run(label: str, total: int, changes: list[dict]) -> dict:
    return {"id": uuid.uuid4().hex, "label": label, "total": total, "unchanged": total - len(changes),
            "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "changes": changes}


def _summary(run: dict) -> dict:
    counts = Counter(c["state"] for c in run["changes"])
    return {k: v for k, v in run.items() if k != "changes"} | {state: counts[state] for state in STATES}


def _store(run: dict, db) -> None:
    db.execute("INSERT INTO measurement_runs VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
               "SET summary=excluded.summary, changes=excluded.changes",
               (run["id"], json.dumps(_summary(run)), json.dumps(run["changes"])))


def _load(library: Path, run_id: str) -> dict:
    rows = catalogue.review_data(library, "SELECT summary, changes FROM measurement_runs WHERE id=?", (run_id,))
    if not rows:
        raise ApiError("No such measurement review.", HTTPStatus.NOT_FOUND)
    summary, changes = rows[0]
    return json.loads(summary) | {"changes": json.loads(changes)}


def _valid_readings(values, fields) -> bool:
    # Missing readings in either snapshot would mix the old and proposed
    # measurements on apply or undo. Only declared migration fields may default.
    return (isinstance(values, dict) and set(_OPTIONAL_DEFAULTS | values) == set(fields)
            and all(isinstance(value, str) for value in values.values()))


def _valid_change(change: dict) -> bool:
    """Undo can only restore the recorded measurement fields of the original participants."""
    before = change.get("before")
    return (isinstance(change.get("signature"), str) and bool(re.fullmatch(r"[0-9a-f]{64}", change["signature"]))
            and isinstance(change.get("card_id"), str)
            and _valid_readings(change.get("after"), MEASURE_COLUMNS)
            and isinstance(before, dict) and change.get("card_id") in before
            and all(isinstance(cid, str) and _valid_readings(values, FIELDS) for cid, values in before.items()))


def _cut_preview_outdated(library: Path, change: dict, group: list[dict]) -> bool:
    """Reject stale perimeter measurements before projecting or applying a proposal."""
    if not _valid_change(change):
        return True
    if not group or _protected_hold(change):
        return False
    if change.get("state") == "pending" and (
            _changed_legacy_pair(library, group)
            or any(not intact_measure_media(library, s) and not _prior_limit(s) for s in group)):
        return True
    # The old proposal must supply its own receipts. Never borrow an omitted
    # column from a later measurement that is already in the catalogue.
    proposed = dict.fromkeys(MEASURE_COLUMNS, "") | change["after"]
    # Older previews may predate the correction flag. Check the saved
    # evidence and all participating rows again before display and apply.
    if change.get("state") == "pending":
        if not proposed[condition.BACK_CENTERING_GRADE] and (
                _back_centring_worst(proposed) == 90
                or (_back_centring_grade(proposed) == 9 and any(_ambiguous_back(s) for s in group))):
            return True  # Remeasure old proposals before accepting an ambiguous rounded limit.
        corrective = _corrective_measurement(library, group, proposed)
        priors = [_comparison_prior(library, scan, proposed) for scan in group]
        if change.get("unverified_prior") or corrective:
            withdrawn = _withdrawn_signals(library, group, proposed)
            if _loses_prior_evidence(priors, proposed, withdrawn=withdrawn):
                return True
        elif any(_weaker_condition(s, s | proposed, include_grade=_limit(s) is None) for s in priors):
            return True
        if _loses_linked_corners(library, group, proposed, corrective=corrective):
            return True
    if len(group) == 1 and _replayed_receipt(group[0], proposed) and _lost_corners(group[0], proposed):
        return True
    # The grade limit is derived and is not one of the sealed physical
    # readings. Check it before displaying or copying a saved proposal.
    if proposed["scan_grade"] != str(prices.scan_grade(group[0] | proposed) or ""):
        return True
    if len(group) == 1:
        # A dismissal or undo only retires the method actually reviewed.
        row = group[0] | proposed
        if not row.get("back_file"):
            # Front-only captures have no pair receipt. Reproduce every
            # reading from the one available image, without prior grades.
            current = group[0] | dict.fromkeys(MEASURE_COLUMNS, "")
            measure_centering(library, [current], [current])
            return any((current.get(key) or "") != proposed[key] for key in MEASURE_COLUMNS)
        if not proposed.get(scan_backing.MEASURE_MEDIA) and (
            grader.archived_pair(row) and not capture.intake_cut(row)
            and (row.get("front_backing") or row.get("back_backing"))
        ):
            # The backing receipt alone does not establish which version
            # of the perimeter detector produced an archived proposal.
            if proposed[scan_backing.ASSESSMENT] != scan_backing.assessment_key(row, proposed):
                return True
            current = group[0] | dict.fromkeys(MEASURE_COLUMNS, "")
            measure_centering(library, [current], [current])
            return any((current.get(key) or "") != proposed[key] for key in MEASURE_COLUMNS)
        token = proposed.get(scan_backing.MEASURE_MEDIA) or ""
        if (not token and _OPTIONAL_DEFAULTS.keys().isdisjoint(change["after"])
                and not capture.intake_cut(row)):
            # Very old snapshots predate all optional fields. They can
            # still be applied and undone when a full replay agrees with
            # every reading and adds no warning. Never infer an absent
            # field from the current catalogue or waive a lost modern seal.
            current = group[0].copy()
            measure_centering(library, [current], [current])
            return (not current.get(scan_backing.MEASURE_MEDIA)
                    or grader.measurement_binding(library, current)[1]
                    or any((current.get(key) or "") != proposed[key] for key in MEASURE_COLUMNS
                           if key != scan_backing.MEASURE_MEDIA))
        return not token or "|" in token or grader.measurement_binding(library, row) != (token, False)
    return not _joint_proposal(library, group, proposed)


def _withheld_increase(library: Path, change: dict, group: list[dict]) -> bool:
    """Recheck the receipts even for previews written before the keep-only action existed."""
    if change.get("keep_only"):
        return True
    if len(group) != 1 or not _valid_change(change):
        return False
    row = group[0]
    old = _limit(row)
    proposed = row | _OPTIONAL_DEFAULTS | change["after"]
    prior = row.get(scan_backing.MEASURE_MEDIA)
    return bool(old and (_limit(proposed) or 0) > old and prior
                and grader.measurement_key(library, row) not in scan_backing.receipt_parts(prior))


def history(library: Path, run_id: str = "") -> dict:
    if not run_id:
        rows = catalogue.review_data(library, "SELECT summary FROM measurement_runs ORDER BY rowid DESC")
        return {"runs": [json.loads(row[0]) for row in rows]}
    run = _load(library, run_id)
    groups = None
    for change in run["changes"]:
        if change["state"] != "pending" and not change.get("keep_only"):
            continue
        if groups is None:
            groups = _groups(read_catalogue(library)[1])
        group = groups.get(change["card_id"], [])
        if _withheld_increase(library, change, group):
            # Older clients recognize remeasure and will also suppress Apply.
            change.update(keep_only=True, remeasure=True, new=None, reason=KEEP_EARLIER,
                          level="unrated", front="", back="")
        elif _cut_preview_outdated(library, change, group):
            # Only project the hold. The archived proposal stays intact and
            # dismissible, and a new measurement can be taken from the files.
            change.update(remeasure=True, new=None, reason=REMEASURE_CUT, level="unrated", front="", back="")
    return _summary(run) | {"changes": [{k: v for k, v in c.items() if k not in _HIDDEN_CHANGE_FIELDS}
                                        for c in run["changes"]]}


class _QueueContext(NamedTuple):
    library: Path
    runs_by_id: dict[tuple[str, str], tuple[int, dict]]
    latest_saved: dict[str, int]
    legacy_protected: dict[str, list[tuple[int, dict]]]


class _QueueRecord(dict):
    """A JSON-compatible rescan_queue record carrying read-only library validation context."""

    __slots__ = ("_context",)

    def __init__(self, data: dict, context: _QueueContext | None = None) -> None:
        super().__init__(data)
        self._context = context


def _queue_context(library: Path, parsed: dict[str, dict], *, db=None) -> _QueueContext:
    def read(query, args=()):
        return db.execute(query, args) if db is not None else catalogue.review_data(library, query, args)

    request_ids = {cid for cid, rec in parsed.items() if rec.get("reason")}
    runs_by_id: dict[tuple[str, str], tuple[int, dict]] = {}
    latest_saved: dict[str, int] = {}
    legacy_protected: dict[str, list[tuple[int, dict]]] = {}
    if not request_ids:
        return _QueueContext(library, runs_by_id, latest_saved, legacy_protected)

    hold_runs = {rec["hold_run"] for cid, rec in parsed.items()
                 if cid in request_ids and isinstance(rec.get("hold_run"), str) and rec["hold_run"]}
    legacy_no_hold = {cid for cid in request_ids
                      if not parsed[cid].get("hold_run") and not parsed[cid].get("manual")}
    needed_ids: list[str] = []
    # Once we reach the oldest referenced run, no earlier save could have
    # superseded a current request. Unanchored records need the full history.
    unanchored = any(not parsed[cid].get("hold_run") for cid in request_ids)
    remaining = hold_runs.copy()
    for run_id, summary_raw in read("SELECT id, summary FROM measurement_runs ORDER BY rowid DESC"):
        if not remaining and not unanchored:
            break
        if not run_id:
            continue
        remaining.discard(run_id)
        summary = _decision_data(summary_raw, dict)
        if (run_id in hold_runs or summary.get("saved")
                or (legacy_no_hold and summary.get("protected"))):
            needed_ids.append(run_id)

    for offset in range(0, len(needed_ids), 16):
        batch = tuple(needed_ids[offset:offset + 16])
        placeholders = ",".join("?" for _ in batch)
        query = (f"SELECT rowid, id, changes FROM measurement_runs "
                 f"WHERE id IN ({placeholders}) ORDER BY rowid DESC")
        for rowid, run_id, changes_raw in read(query, batch):
            for change in _decision_data(changes_raw, list):
                if not isinstance(change, dict):
                    continue
                cid = change.get("card_id")
                if not isinstance(cid, str) or cid not in request_ids:
                    continue
                state = change.get("state")
                if run_id in hold_runs and state == "protected":
                    runs_by_id[(run_id, cid)] = (rowid, change)
                if state == "saved" and rowid > latest_saved.get(cid, 0):
                    latest_saved[cid] = rowid
                if cid in legacy_no_hold and state == "protected":
                    legacy_protected.setdefault(cid, []).append((rowid, change))

    return _QueueContext(library, runs_by_id, latest_saved, legacy_protected)


def _resolve_group_scans(library: Path | None, row: dict, expected_ids: list[str],
                         group: list[dict] | None) -> list[dict] | None:
    """Resolve the scans a warning used. A pending additional pass cannot dismiss the warning."""
    cid = row.get("card_id") or ""
    if (not cid or not expected_ids or expected_ids[0] != cid
            or not all(isinstance(key, str) and key for key in expected_ids)
            or len(set(expected_ids)) != len(expected_ids)
            or protection.held(row) or capture.pair_flagged(row)):
        return None
    if len(expected_ids) == 1:
        return [row]
    peer_ids = expected_ids[1:]
    if group is None:
        if library is None:
            return None
        placeholders = ",".join("?" for _ in peer_ids)
        peer_rows = catalogue.review_data(
            library, f"SELECT card_id, data_json FROM cards WHERE card_id IN ({placeholders})", tuple(peer_ids))
        group = [row, *(_decision_data(raw, dict) for _, raw in peer_rows)]
    by_id = {s.get("card_id"): s for s in group}
    if len(by_id) != len(group) or cid not in by_id:
        return None
    scans = [row]
    for peer_id in peer_ids:
        peer = by_id.get(peer_id, {})
        if (peer.get("duplicate") != duplicates.RESCAN or peer.get("same_as") != cid
                or protection.held(peer) or capture.pair_flagged(peer)):
            return None
        scans.append(peer)
    return scans


def _matches_run(library: Path | None, change: dict, row: dict, group: list[dict] | None, *,
                 cached: bool = True) -> bool:
    before = change.get("before")
    signature = change.get("signature")
    cid = row.get("card_id") or ""
    if not isinstance(before, dict) or cid not in before or not isinstance(signature, str) or not signature:
        return False
    scans = _resolve_group_scans(library, row, list(before), group)
    if scans is None:
        return False
    for scan in scans:
        expected = before.get(scan["card_id"])
        if not isinstance(expected, dict) or _snapshot(scan) != (_OPTIONAL_DEFAULTS | expected):
            return False
    if library is not None and _signature(library, scans, cached=cached) != signature:
        return False
    return True


def _request_run(ctx: _QueueContext, cid: str, record: dict):
    if record.get("hold_run"):
        return ctx.runs_by_id.get((record["hold_run"], cid))
    if not record.get("manual"):
        for rowid, change in ctx.legacy_protected.get(cid, ()):
            if (change.get("reason") == record.get("reason")
                    and change.get("locations", []) == record.get("locations", [])
                    and change.get("old") == record.get("limit")):
                return rowid, change
    return None


def active(row: dict, record: dict, *, library: Path | None = None,
           group: list[dict] | None = None, cached: bool = True) -> bool:
    """Old requests follow only their original card and evidence, disappearing after edits or better measurements."""
    if not record or protection.held(row) or not record.get("reason"):
        return False
    if record.get("stamp") != row.get("scanned_at"):
        return False
    if record.get("revision", "") != (row.get(REVISION) or ""):
        return False
    if "image" in record and record["image"] != (row.get("image_revision") or ""):
        return False
    if "binding" in record and record["binding"] != row_binding(row):
        return False

    ctx = getattr(record, "_context", None)
    cid = row.get("card_id") or ""
    if ctx is None and library is not None and cid:
        ctx = _queue_context(library, {cid: record})
    elif library is None and ctx is not None:
        library = ctx.library

    resolved_scans = None
    if "group" in record:
        expected_ids = record["group"]
        if not isinstance(expected_ids, list) or not expected_ids:
            return False
        resolved_scans = _resolve_group_scans(library, row, expected_ids, group)
        if resolved_scans is None:
            return False
        if "signature" in record and library is not None:
            if _scan_signature(library, resolved_scans, cached=cached) != record["signature"]:
                return False

    if ctx is not None and cid:
        entry = _request_run(ctx, cid, record)
        if entry is None:
            if record.get("hold_run") or (not (row.get(REVISION) or "") and ctx.latest_saved.get(cid, 0)):
                return False
            return "image" in record or not (row.get("image_revision") or "")
        run_rowid, change = entry
        if ctx.latest_saved.get(cid, 0) > run_rowid:
            return False
        if "binding" not in record:
            if not _matches_run(library, change, row, group, cached=cached):
                return False
        elif resolved_scans and len(resolved_scans) > 1:
            before = change.get("before")
            if not isinstance(before, dict):
                return False
            for peer in resolved_scans[1:]:
                expected = before.get(peer["card_id"])
                if not isinstance(expected, dict) or _snapshot(peer) != (_OPTIONAL_DEFAULTS | expected):
                    return False
    elif "hold_run" not in record and "image" not in record and (row.get("image_revision") or ""):
        return False

    return True


def grading_hold(row: dict, record: dict, *, library: Path | None = None,
                 group: list[dict] | None = None, cached: bool = True) -> bool:
    """Only a current protected recheck against this measurement state pauses a projection."""
    return active(row, record, library=library, group=group, cached=cached) and bool(record.get("grading_hold") or (
        not record.get("manual") and record.get("limit") and record.get("priority") == 0))


def _hold_id(row: dict, records: dict, *, library: Path | None = None,
             group: list[dict] | None = None, cached: bool = True) -> str:
    """A protected check can supersede a preview even when no grade existed to pause."""
    record = records.get(row["card_id"], {})
    if not active(row, record, library=library, group=group, cached=cached):
        return ""
    if record.get("hold_run"):
        return record["hold_run"]
    return "legacy" if record.get("grading_hold") or not record.get("manual") else ""


def queue_records(library: Path) -> dict[str, dict]:
    parsed = {cid: json.loads(data) for cid, data in catalogue.review_data(library, "SELECT card_id, record "
                                                                                    "FROM rescan_queue")}
    ctx = _queue_context(library, parsed)
    return {cid: _QueueRecord(record, ctx) for cid, record in parsed.items()}


def requests(library: Path, rows: list[dict]) -> dict[str, dict]:
    """The records that ask for a card to be scanned: not of one at PSA, or back in a holder that no scanner takes."""
    sent = set(specimens.sent_in(library, rows)) | capture.saved_targets(library, rows)
    records = queue_records(library)
    by_id = {row["card_id"]: row for row in rows}
    groups = _groups(rows) if any(r.get("reason") for r in records.values()) else {}
    return {
        cid: record for cid, record in records.items()
        if cid not in sent and cid in by_id
        and active(by_id[cid], record, library=library, group=groups.get(cid))
    }


def _undone_first(library: Path, groups: dict[str, list[dict]], wanted: set[str], records: dict, *,
                  cached: bool = True) -> set[str]:
    """Cards whose current unmeasured scans already had a first measurement undone."""
    remaining = {cid for cid in wanted if cid in groups
                 and not any(groups[cid][0].get(k) for k in MEASURE_COLUMNS)}
    if not remaining:
        return set()
    paused = set()
    for _, _, change in _kept_decisions(library, remaining, states=("undone",), cached=cached):
        cid = change["card_id"]
        if cid not in remaining:
            continue
        try:
            _check(library, change, groups[cid], records=records, listing=cached)
        except ApiError:
            continue
        paused.add(cid)
        remaining.remove(cid)
        if not remaining:
            break
    return paused


def pending_checks(library: Path, rows: list[dict], wanted: set[str], *, cached: bool = True) -> set[str]:
    """Automatic measurements must not clear an operator's open request or repeat an undone first measurement."""
    if not wanted:
        return set()
    records = queue_records(library)
    groups = _groups(rows)
    paused = {cid for cid in wanted if cid in groups and records.get(cid, {}).get("reason")
              and active(groups[cid][0], records[cid], library=library, group=groups[cid], cached=cached)}
    paused.update(_undone_first(library, groups, wanted - paused, records, cached=cached))
    return paused


def save_record(db, cid: str, record: dict) -> None:
    db.execute("INSERT OR REPLACE INTO rescan_queue VALUES (?, ?)", (cid, json.dumps(record)))


def _request_members(ctx: _QueueContext, cid: str, record: dict):
    """Recover the contributing IDs from a legacy decision before assuming all peers supplied it."""
    if "group" in record:
        return record["group"]
    entry = _request_run(ctx, cid, record)
    source = entry[1].get("before") if entry else None
    if isinstance(source, dict) and cid in source:
        return list(source)
    if record.get("manual") and not record.get("hold_run"):
        return [cid]
    return None


def _unchanged_scans(old_scans: list[dict], new_scans: list[dict]) -> bool:
    if not old_scans or len(old_scans) != len(new_scans):
        return False
    if [s["card_id"] for s in old_scans] != [s["card_id"] for s in new_scans]:
        return False
    if not duplicates.original(old_scans[0]) or not duplicates.original(new_scans[0]):
        return False
    if restrictions(old_scans) != restrictions(new_scans):
        return False
    return all(
        not protection.held(old_s) and not protection.held(new_s)
        and not capture.pair_flagged(old_s) and not capture.pair_flagged(new_s)
        and row_binding(old_s) == row_binding(new_s)
        for old_s, new_s in zip(old_scans, new_scans, strict=True)
    )


def _prior_by_id(library: Path, prior: list[dict] | dict[str, dict] | None) -> dict[str, dict]:
    if prior is None:
        return {
            cid: row for cid, raw in catalogue.review_data(library, "SELECT card_id, data_json FROM cards ORDER BY seq")
            if isinstance(cid, str) and cid and (row := _decision_data(raw, dict))
        }
    if isinstance(prior, dict):
        return prior
    return {row["card_id"]: row for row in prior if row.get("card_id")}


def unverified_inputs(library, candidates: list[dict], rows: list[dict], prior) -> set[str]:
    """An unrelated edit must not authorize new readings from changed working files.

    Check every affected input, including single cards and peers that remain linked.
    Retain the binding alone if a withdrawal has already removed the estimate.
    """
    if not candidates:
        return set()
    previous = _prior_by_id(library, prior)
    earlier_groups = same_card(list(previous.values()))
    current_groups = same_card(rows)
    held = set()
    for row in candidates:
        cid = row["card_id"]
        old = previous.get(cid)
        if not old or protection.held(row) or protection.held(old):
            continue
        seal = old.get(scan_backing.MEASURE_MEDIA)
        current = row.get(scan_backing.MEASURE_MEDIA)
        if current and seal != current:
            continue
        # A deliberate change of face, rotation or scale can require a new
        # measurement. Keep the normal alignment checks for intact groups.
        if any((row.get(k) or "") != (old.get(k) or "")
               for k in ("front_file", "back_file", "dpi", "image_revision")):
            continue
        # Some earlier readings predate measurement receipts, and a withdrawn
        # joint measurement may also leave a mismatching model receipt behind.
        # Keep that digest so reopening still requires an explicit review.
        if (digest := old.get(grader.AI_MEDIA)) and digest != grader.pair_digest(library, old):
            row[grader.AI_MEDIA] = digest
            held.add(cid)
        if not seal:
            continue
        earlier = earlier_groups.get(cid, (old,))
        staying = {peer["card_id"]: peer for peer in current_groups.get(cid, (row,))}
        parts = scan_backing.receipt_parts(seal)
        if grader.measurement_key(library, old) in parts:
            continue
        # A damaged list can still identify exactly one input after the
        # joint reading was withdrawn. Recompute the linked stamp from the
        # surviving bytes and old readings. Never accept the list as proof
        # of joint coverage or restore anything from the withdrawn result.
        if (not current and old.get(scan_backing.MERGED_TIPS) and not row.get(scan_backing.MERGED_TIPS)
                and isinstance(seal, str) and not any(other != cid and not protection.held(member)
                                                      for other, member in staying.items())):
            own = grader.measurement_seal(grader.measurement_source(library, old), old, old, linked=True)
            if own and set(seal.split("|")) - {""} == {own}:
                continue
        # Older catalogues copied a joint result onto an extra pass. Only
        # exclude this pass from the old result if every entry is independently
        # accounted for by a distinct, still matching source in that group.
        if 1 < len(parts) < len(earlier):
            others = {grader.measurement_key(library, peer) for peer in earlier
                      if peer["card_id"] != cid and peer.get(scan_backing.MEASURE_MEDIA) == seal
                      and not protection.held(peer)}
            if others.issuperset(parts):
                continue
        # Withdrawal clears the old grade before this check, including the
        # seal. Keep that seal as a mismatch so reopening still requires an
        # explicit review. Never restore the withdrawn measurements.
        row[scan_backing.MEASURE_MEDIA] = seal
        held.add(cid)
    return held


def _independent_review_members(library: Path, row: dict, current: dict | None = None, *, records=None,
                                group: list[dict] | None = None, current_group: list[dict] | None = None,
                                protected: set[str] | None = None) -> list[str]:
    """Return all member IDs of an active, untouched independent review, or [] if none applies."""
    cid = row.get("card_id") or ""
    if not cid or not duplicates.original(row) or protection.held(row) or capture.pair_flagged(row):
        return []
    record = (queue_records(library) if records is None else records).get(cid)
    if not record or not record.get("reason"):
        return []
    # A collector's existing rescan reason can acquire an independent
    # grading hold. Only a manual note with no review can be ignored.
    if record.get("manual") and not (record.get("hold_run") or record.get("grading_hold")):
        return []
    ctx = getattr(record, "_context", None)
    if ctx is None:
        return []
    members = _request_members(ctx, cid, record)
    if not isinstance(members, list) or not members or members[0] != cid:
        return []
    if current is not None and current_group is None and len(members) > 1:
        return []
    if protected and not protected.isdisjoint(members):
        return []
    old_scans = _resolve_group_scans(library, row, members, group)
    if old_scans is None:
        return []
    if current is not None:
        new_scans = _resolve_group_scans(library, current, members, current_group or [current])
        if new_scans is None or not _unchanged_scans(old_scans, new_scans):
            return []
    else:
        new_scans = old_scans
    if not all(protection.receipts_within_group(library, s, new_scans, check_individual=True) for s in new_scans):
        return []
    if not active(row, record, library=library, group=old_scans, cached=False):
        return []
    return list(members)


def independent_review(library: Path, row: dict, current: dict | None = None, *, records=None,
                       group: list[dict] | None = None, current_group: list[dict] | None = None) -> bool:
    """A peer edit cannot approve a pending check on the untouched original."""
    return bool(_independent_review_members(
        library, row, current, records=records, group=group, current_group=current_group,
    ))


def preserved_decisions(library: Path, selected: list[dict], *, rows: list[dict] | None = None,
                        prior: list[dict] | dict[str, dict] | None = None,
                        protected: set[str] | None = None, altered=()) -> set[str]:
    """Check expanded measurement groups after a peer edit before replacing untouched decisions."""
    source_rows = selected if rows is None else rows
    blocked = set(protection.shared(library, source_rows)) if protected is None else set(protected)
    post_groups = _groups([r for r in source_rows if r["card_id"] not in blocked])
    by_id = {r["card_id"]: r for r in source_rows if r.get("card_id")}
    selected_ids = {r["card_id"] for r in selected if r.get("card_id")}
    roots = {}
    for cid in selected_ids:
        row = by_id.get(cid)
        if not row or protection.held(row) or capture.pair_flagged(row) or cid in blocked:
            continue
        root = row.get("same_as") if row.get("duplicate") == duplicates.RESCAN else cid
        if root and root in post_groups and duplicates.original(post_groups[root][0]):
            roots[root] = post_groups[root]
    if not roots:
        return set()

    records = queue_records(library)
    if not records and not catalogue.review_data(library, "SELECT 1 FROM measurement_runs LIMIT 1"):
        return set()
    old_by_id = _prior_by_id(library, prior)
    has_prior = prior is not None or bool(old_by_id)
    old_blocked = set(protection.shared(library, list(old_by_id.values()))) if old_by_id else set()
    prior_groups = _groups([r for r in old_by_id.values() if r["card_id"] not in old_blocked]) if old_by_id else {}
    excluded = blocked | old_blocked | set(altered)

    kept: set[str] = set()
    unmeasured_roots: dict[str, list[dict]] = {}

    for root, new_group in roots.items():
        if root in excluded:
            continue
        if has_prior:
            old_row = old_by_id.get(root)
            if old_row is None:
                continue
            members = _independent_review_members(
                library, old_row, new_group[0], records=records,
                group=prior_groups.get(root), current_group=new_group,
                protected=excluded,
            )
        else:
            members = _independent_review_members(
                library, new_group[0], records=records, group=new_group, protected=excluded,
            )
        if members:
            kept.update(members)
            continue
        if not any(new_group[0].get(k) for k in MEASURE_COLUMNS):
            unmeasured_roots[root] = new_group

    if unmeasured_roots:
        remaining = set(unmeasured_roots)
        for _, _, change in _kept_decisions(library, remaining, states=("undone", "pending"), cached=False):
            cid = change["card_id"]
            if cid not in remaining:
                continue
            members = list(change["before"])
            if not members or members[0] != cid or not excluded.isdisjoint(members):
                continue
            new_group = unmeasured_roots[cid]
            new_scans = _resolve_group_scans(library, new_group[0], members, new_group)
            if new_scans is None:
                continue
            if has_prior:
                old_row = old_by_id.get(cid)
                prior_group = prior_groups.get(cid)
                if old_row is None:
                    continue
                old_scans = _resolve_group_scans(library, old_row, members, prior_group)
                if old_scans is None or not _unchanged_scans(old_scans, new_scans):
                    continue
            else:
                old_scans = new_scans
                prior_group = None
            if change.get("state") == "pending" and _cut_preview_outdated(library, change, old_scans):
                continue
            try:
                _check(library, change, old_scans, records=records, listing=False)
            except ApiError:
                continue
            if (prior_group and [s["card_id"] for s in prior_group] != members
                    and _hold_id(prior_group[0], records, library=library,
                                 group=prior_group, cached=False) != change.get("hold_run", "")):
                continue
            kept.update(members)
            remaining.remove(cid)
            if not remaining:
                break
    return kept


def carry_undos(library: Path, db, old: dict, new: dict, changed) -> None:
    """Migrate a still-current first undo before its legacy label binding is lost."""
    wanted = set()
    for cid in changed:
        if cid not in old or cid not in new:
            continue
        row = old[cid]
        if row.get("card_code") == new[cid].get("card_code") and _mini(row) == _mini(new[cid]):
            continue
        owner = row.get("same_as") if row.get("duplicate") == duplicates.RESCAN else cid
        if owner in old and owner in new and not any(old[owner].get(k) for k in MEASURE_COLUMNS):
            wanted.add(owner)
    if not wanted:
        return

    updates = {}
    previous = current = records = None
    for rid, index, change in _kept_decisions(library, wanted, states=("undone",), cached=False):
        cid = change["card_id"]
        if previous is None:
            old_rows, new_rows = list(old.values()), list(new.values())
            old_blocked = set(protection.shared(library, old_rows))
            new_blocked = set(protection.shared(library, new_rows))
            previous = _groups([r for r in old_rows if r["card_id"] not in old_blocked])
            current = _groups([r for r in new_rows if r["card_id"] not in new_blocked])
            records = queue_records(library)
        after = current.get(cid)
        prior_group = previous.get(cid)
        if not after or not prior_group:
            continue
        before = _resolve_group_scans(library, old[cid], [r["card_id"] for r in after], prior_group)
        if not before or not _unchanged_scans(before, after):
            continue
        if all(a.get("card_code") == b.get("card_code") and _mini(a) == _mini(b)
               for a, b in zip(before, after, strict=True)):
            continue
        if change.get("_undone_sources") and all(_mini(a) == _mini(b) for a, b in zip(before, after, strict=True)):
            continue
        if ([r["card_id"] for r in prior_group] != [r["card_id"] for r in before]
                and _hold_id(prior_group[0], records, library=library,
                             group=prior_group, cached=False) != change.get("hold_run", "")):
            continue
        signature = _scan_signature(library, after)
        try:
            _check(library, change, before, records=records)
        except ApiError:
            continue
        if signature == _scan_signature(library, after):
            updates.setdefault(rid, {})[index] = signature
            wanted.remove(cid)
            if not wanted:
                break
    for rid, signatures in updates.items():
        raw, = db.execute("SELECT changes FROM measurement_runs WHERE id=?", (rid,)).fetchone()
        changes = json.loads(raw)
        for index, signature in signatures.items():
            changes[index]["_undone_sources"] = signature
        db.execute("UPDATE measurement_runs SET changes=? WHERE id=?", (json.dumps(changes), rid))


def edited_requests(library: Path, db, old: dict, new: dict, deltas: dict) -> dict[str, dict | None]:
    """Plan queue changes against the pre-edit catalogue. Activity saves their exact undo records."""
    def original(row):
        return row.get("same_as") if row.get("duplicate") == duplicates.RESCAN else None

    protected = {}
    separated = False
    detached = set()
    relabelled = set()
    for cid, fields in deltas.items():
        if cid not in old:
            continue
        parent = original(old[cid])
        if parent and parent != original(new.get(cid, {})):
            separated = True
            if not protection.held(old[cid]):
                detached.add(parent)
        if cid not in new:
            continue
        if "protection" in fields:
            for subject in (cid, parent, original(new[cid])):
                if subject:
                    protected.setdefault(subject, set()).add(cid)
        elif "card_code" in fields or _mini(old[cid]) != _mini(new[cid]):
            relabelled.add(parent or cid)
    changes = {}
    # A reader can separate a repeat when its printed identity changes.
    # Retire the old group binding in the same transaction as the edit,
    # keeping the collector's own request and its exact undo record.
    if separated and db.execute("SELECT 1 FROM rescan_queue LIMIT 1").fetchone():
        before, after = list(old.values()), list(new.values())
        groups = same_card(before)
        derived, departed = protection.separated_derived_peers(library, before, after, groups, same_card(after))
        changes = protection.stale_request_updates(library, groups, departed, derived, db=db, clear_protected=False)
    affected = protected.keys() | detached | relabelled
    if not affected:
        return changes
    carry_undos(library, db, old, new, deltas)
    records = {cid: _decision_data(raw, dict) for cid, raw in db.execute("SELECT card_id, record FROM rescan_queue")
               if cid in affected and cid in old and cid in new}
    ctx = _queue_context(library, records, db=db)
    for cid, rec in records.items():
        if cid in changes or not rec.get("reason"):
            continue
        members = _request_members(ctx, cid, rec)
        # An unbound older request cannot show which loose peers supplied
        # the measurement. A previously protected one cannot have done so.
        if cid in protected:
            touched = protected[cid]
            contributors = ({key for key in members if isinstance(key, str)} if isinstance(members, list)
                            else {key for key in touched if not protection.held(old[key])})
            if cid in touched or not touched.isdisjoint(contributors):
                changes[cid] = None
        if cid in detached and not members and not rec.get("hold_run"):
            changes[cid] = None
    candidates = {cid: rec for cid, rec in records.items()
                  if cid in relabelled and cid not in changes and rec.get("reason")}
    if not candidates:
        return changes
    old_rows, new_rows = list(old.values()), list(new.values())
    old_blocked = set(protection.shared(library, old_rows))
    new_blocked = set(protection.shared(library, new_rows))
    previous = _groups([r for r in old_rows if r["card_id"] not in old_blocked])
    current = _groups([r for r in new_rows if r["card_id"] not in new_blocked])
    for cid, rec in candidates.items():
        entry = _request_run(ctx, cid, rec)
        if not entry or cid not in previous or cid not in current:
            continue
        # Legacy signatures included the printed code. Modern ones also
        # include the MINI size hint. Neither is a new physical observation.
        source = entry[1].get("before")
        members = rec.get("group", list(source) if isinstance(source, dict) else None)
        if not isinstance(members, list):
            continue
        before = _resolve_group_scans(library, old[cid], members, previous[cid])
        after = _resolve_group_scans(library, new[cid], members, current[cid])
        if not before or not after or any(row_binding(a) != row_binding(b) for a, b in zip(before, after, strict=True)):
            continue
        if "binding" in rec and all(_mini(a) == _mini(b) for a, b in zip(before, after, strict=True)):
            continue
        signature = _scan_signature(library, after)
        if (active(old[cid], _QueueRecord(rec, ctx), group=previous[cid], cached=False)
                and signature == _scan_signature(library, after)):
            changes[cid] = rec | {"binding": row_binding(new[cid]), "image": new[cid].get("image_revision") or "",
                                  "group": members, "signature": signature}
    return changes


def update_requests(library: Path, db, snapshot: list[dict], current: list[dict]) -> None:
    """Migrate surviving holds during an ordered, non-Activity identity rewrite inside its transaction."""
    if (not db.execute("SELECT 1 FROM rescan_queue LIMIT 1").fetchone()
            and not db.execute("SELECT 1 FROM measurement_runs LIMIT 1").fetchone()):
        return
    old = {cid: json.loads(raw)
           for raw_cid, raw in db.execute("SELECT card_id, data_json FROM cards ORDER BY seq")
           if (cid := (raw_cid or "").strip())}
    counts = Counter((row.get("card_id") or "").strip() for row in current)
    new = {cid: row for row in current if (cid := (row.get("card_id") or "").strip())}
    deltas: dict[str, dict[str, list[str]]] = {}
    for before, after in zip(snapshot, current, strict=True):
        cid = (before.get("card_id") or "").strip()
        if not cid or cid != (after.get("card_id") or "").strip() or counts[cid] != 1:
            continue
        a, b = activity._sparse(old.get(cid, {})), activity._sparse(new.get(cid, {}))
        if a != b:
            deltas[cid] = {k: [a.get(k, ""), b.get(k, "")] for k in sorted(a.keys() | b.keys())
                           if a.get(k) != b.get(k)}
    requests = edited_requests(library, db, old, new, deltas)
    for cid, record in requests.items():
        if record is None:
            clear_requests(db, [cid])
        else:
            save_record(db, cid, record)


def clear_requests(db, card_ids) -> None:
    """Remove outdated scan requests as part of the same reversible card edit."""
    for cid in set(card_ids):
        _clear_request(db, cid)


def _clear_request(db, cid: str, *, retiring: dict | None = None) -> None:
    """Retire just the measurement request, keeping the card's physical pull-list state."""
    row = db.execute("SELECT record FROM rescan_queue WHERE card_id=?", (cid,)).fetchone()
    if not row:
        return
    record = _decision_data(row[0], dict)
    retired = {k: record.pop(k) for k in _REQUEST_FIELDS if k in record}
    if not retired:
        return
    if "stamp" in record:
        retired["stamp"] = record["stamp"]
    if retiring is not None:
        # Earlier activity guards hash the original serialized record, including
        # key order. Keep it privately so undo can restore an unchanged record exactly.
        retiring["_retired_record"] = row[0]
        retiring["_retired_request"] = retired
    if record.keys() - {"stamp"}:
        save_record(db, cid, record)
    else:
        db.execute("DELETE FROM rescan_queue WHERE card_id=?", (cid,))


def _retire_request(db, change: dict, was_active: bool) -> None:
    """Leave inactive records bound to their original image edit and its undo guard."""
    if was_active:
        _clear_request(db, change["card_id"], retiring=change)


def _restore_retired_request(db, change: dict) -> None:
    """Restore a queue request retired when this measurement review was applied."""
    retired = change.pop("_retired_request", None)
    original = change.pop("_retired_record", None)
    if not isinstance(retired, dict) or not retired:
        return
    cid = change["card_id"]
    row = db.execute("SELECT record FROM rescan_queue WHERE card_id=?", (cid,)).fetchone()
    current = _decision_data(row[0], dict) if row else {}
    stamp = retired.get("stamp")
    if current.get("reason") or (stamp and current.get("stamp") and current["stamp"] != stamp):
        raise ApiError("A newer scan request changed this review. Check the rescan list.", HTTPStatus.CONFLICT)
    restored = current | retired
    if original and _decision_data(original, dict) == restored:
        db.execute("INSERT OR REPLACE INTO rescan_queue VALUES (?, ?)", (cid, original))
    else:
        # An intervening change of physical storage takes precedence.
        save_record(db, cid, restored)
    change["_restored_request"] = True


def _record_protected(db, run: dict, groups: dict, *, library: Path | None = None,
                      records: dict | None = None) -> None:
    for c in run["changes"]:
        if c["state"] != "protected":
            continue
        cid = c["card_id"]
        group = groups[cid]
        row = group[0]
        existing = db.execute("SELECT record FROM rescan_queue WHERE card_id=?", (cid,)).fetchone()
        record = json.loads(existing[0]) if existing else {}
        if record.get("stamp") != row.get("scanned_at"):
            record = {"stamp": row.get("scanned_at")}
        prior = (records or {}).get(cid, record)
        keep_manual = bool(record.get("manual")) and active(row, prior, library=library, group=group, cached=False)
        record.update(
            grading_hold=bool(c["old"]),
            hold_run=run["id"],
            revision=row.get(REVISION) or "",
            image=row.get("image_revision") or "",
            binding=row_binding(row),
            group=[s["card_id"] for s in group],
        )
        if library is not None:
            record["signature"] = _scan_signature(library, group, cached=False)
        else:
            record.pop("signature", None)
        if keep_manual:
            save_record(db, cid, record)
            continue
        record.pop("manual", None)
        record.update(reason=c["reason"], locations=c["locations"], priority=0 if c["old"] and not c["new"] else 2,
                      limit=c["old"])
        save_record(db, cid, record)


def _check(library: Path, change: dict, group: list[dict], undo_id: str = "", *, records=None, listing=False) -> None:
    expected = change["before"]
    if undo_id:
        expected = dict.fromkeys(expected, change["after"] | {REVISION: undo_id})
    # Reviews saved before per-corner backing was recorded have these
    # columns implicitly empty. A new nonempty observation still invalidates them.
    expected = {cid: _OPTIONAL_DEFAULTS | values for cid, values in expected.items()}
    # A later protected attempt can leave every saved measurement unchanged.
    # Neither an old preview nor undo can clear that newer warning.
    if group:
        records = queue_records(library) if records is None else records
        if undo_id:
            changed = active(group[0], records.get(change["card_id"], {}), library=library, group=group, cached=listing)
        else:
            changed = (_hold_id(group[0], records, library=library, group=group, cached=listing)
                       != change.get("hold_run", ""))
        if changed:
            raise ApiError("A newer measurement check changed this review. Preview it again.", HTTPStatus.CONFLICT)
    # The pause follows the physical evidence, even after a spelling or set
    # correction. A pending approval or Undo still requires its full identity.
    paused = change.get("_undone_sources") if change.get("state") == "undone" and not undo_id else None
    if (restrictions(group) != change.get("_restrictions", {})
            or {r["card_id"]: _snapshot(r) for r in group} != expected
            or (_scan_signature(library, group, cached=listing) != paused if paused
                else _signature(library, group, cached=listing) != change["signature"])):
        raise ApiError(f"{change['card_id']} changed since this review. No changes applied. Preview it again.",
                       HTTPStatus.CONFLICT)


def _assign(change: dict, group: list[dict], run_id: str, undo: bool = False) -> None:
    for row in group:
        grader.bind_legacy_estimate(row)
        if undo:
            row.update(_OPTIONAL_DEFAULTS | change["before"][row["card_id"]])
        else:
            row.update(_OPTIONAL_DEFAULTS | change["after"], measurement_revision=run_id)
    change["state"] = "undone" if undo else "saved"


def _save_guard(library: Path, rows: list[dict], subjects: set[str], files: dict, intact: tuple):
    """A review and the link it accepts must still describe the same files at SQLite commit."""
    from card_grading import identity_review

    # Keep custody checks on all owners, including excluded repeats. An
    # already protected reuse cannot contribute to the loose measurement.
    loose = {r["card_id"] for r in rows if r["card_id"] in subjects and not protection.held(r)}

    def check_protection():
        if loose & protection.shared(library, rows).keys():
            raise ApiError(protection.PAUSED, HTTPStatus.CONFLICT)

    return identity_review.commit_guard(library, rows, subjects, files=files, intact=intact, review_pages=True,
                                        extra=check_protection if subjects else None)


def _excluded_archive(library: Path, rows: list[dict], group: list[dict], change: dict) -> bool:
    """A protected repeat may explain a missing member of an earlier, intact backing record.

    Prove that exact group from the original receipts. Recheck the new loose-only
    assessment separately, without clearing any hold or restoring the old contribution.
    """
    if not group or not change.get("unverified_prior"):
        return False
    first = group[0]
    excluded = [r for r in rows if r.get("same_as") == first["card_id"]
                and r.get("duplicate") == duplicates.RESCAN and protection.held(r)]
    previous = group + excluded
    if not excluded or not _verified_archive(library, group, change["after"]):
        return False
    for field in (scan_backing.MEASURE_MEDIA, scan_backing.ASSESSMENT):
        receipt = first.get(field) or ""
        if len(scan_backing.receipt_parts(receipt)) != len(previous) or any(
                row.get(field) != receipt for row in previous):
            return False
    # A private scanner archive cannot also declare a folder pairing route.
    return all(not (row.get("source_digest") and row.get("scan_pairing"))
               and grader.archived_pair(row) and intact_sources(library, row) and not scan_backing.issue(row)
               and protection.receipts_within_group(library, row, previous, check_individual=True)
               for row in previous)


def _evidence_changed(library: Path, rows: list[dict], restoring: set[str], groups: dict,
                      chosen: list[dict], action: str) -> bool:
    held = evidence_checks.holds(library, rows, restoring)
    if not held:
        return False
    if action != "apply" or set(held.values()) != {"missing"}:
        return True
    proposed = {}
    for change in chosen:
        cid = change["card_id"]
        if cid in held:
            group = groups.get(cid, [])
            if not _excluded_archive(library, rows, group, change):
                return True
            proposed.update(dict.fromkeys((r["card_id"] for r in group), change["after"]))
    if held.keys() - proposed.keys():
        return True
    reviewed = [r | proposed.get(r["card_id"], {}) for r in rows]
    return bool(evidence_checks.holds(library, reviewed, restoring))


def decide(app, options: dict, *, on_commit=None) -> dict:
    """All selected changes succeed together. The client cannot supply grades, findings or undo values."""
    action, ids = options.get("action"), options.get("card_ids")
    if not isinstance(action, str) or action not in ACTIONS:
        raise ApiError("Choose apply, dismiss or undo.")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        raise ApiError("Choose at least one card to review.")
    with app.lock:
        app._require_idle_writer()
        run = _load(app.library, str(options.get("run_id") or ""))
        src, dst = ACTIONS[action]
        wanted = set(ids)
        chosen = [c for c in run["changes"] if c["card_id"] in wanted and c["state"] == src]
        if len(chosen) != len(ids):
            raise ApiError("The selection changed or includes a protected measurement. Refresh the review.",
                           HTTPStatus.CONFLICT)
        update = None
        verify = None
        was_active: dict[str, bool] = {}
        if action == "dismiss":
            for c in chosen:
                c["state"] = dst
        else:
            if not all(_valid_change(change) for change in chosen):
                raise ApiError("This saved measurement review is incomplete. Measure again using the original files.",
                               HTTPStatus.CONFLICT)
            columns, rows = read_catalogue(app.library)
            if action == "undo":
                from card_grading import copy_positions
                copy_positions.require(app.library, rows, wanted)
            # An undo can reintroduce an older grade just as an approval can.
            # Do allow removal of a first measurement without reviving findings.
            restoring = wanted if action == "apply" else {
                c["card_id"] for c in chosen
                if any(record.get(k) for record in c["before"].values() for k in MEASURE_COLUMNS)
            }
            groups = _groups(rows)
            if restoring and _evidence_changed(app.library, rows, restoring, groups, chosen, action):
                raise ApiError("The evidence changed since this review. Check both sides and the original files.",
                               HTTPStatus.CONFLICT)
            subjects = duplicates.linked_owners(rows, wanted)
            files, intact = media_guard_state(app.library, rows, subjects)
            verify = _save_guard(app.library, rows, subjects, files, intact)
            records = queue_records(app.library)
            for c in chosen:
                group = groups.get(c["card_id"], [])
                _check(app.library, c, group, run["id"] if action == "undo" else "", records=records)
                # Pending proposals can predate the checks used by a new preview.
                if action == "apply":
                    if _withheld_increase(app.library, c, group):
                        raise ApiError(KEEP_EARLIER, HTTPStatus.CONFLICT)
                    if issue := confidence.location_issue(c["after"]):
                        raise ApiError(issue.advice, HTTPStatus.CONFLICT)
                    # The linked scan retains its original request after the guided session ends.
                    for scan in group:
                        if scan.get("rescan_run") == run["id"]:
                            required = guided_required(app.library, rows, group[0], scan,
                                                       records=records, cached=False)
                            if guided_missing(c["after"], required):
                                raise ApiError("A requested area or its backing is still missing.", HTTPStatus.CONFLICT)
                    if reason := backing_issue(group[0], c["after"]):
                        raise ApiError(reason, HTTPStatus.CONFLICT)
                    if _cut_preview_outdated(app.library, c, group):
                        raise ApiError(REMEASURE_CUT, HTTPStatus.CONFLICT)
                    was_active[c["card_id"]] = active(group[0], records.get(c["card_id"], {}),
                                                      library=app.library, group=group, cached=False)
                _assign(c, group, run["id"], action == "undo")
                if action == "undo" and any(protection.missing_contributor(app.library, scan, group)
                                            for scan in group):
                    raise ApiError("The previous measurement used contributing scans that have changed or are "
                                   "no longer eligible. Check the linked scans before restoring it.",
                                   HTTPStatus.CONFLICT)
                if action == "undo" and not any(group[0].get(k) for k in MEASURE_COLUMNS):
                    c["_undone_sources"] = _scan_signature(app.library, group)
            update = columns, rows
        def persist(db):
            if action == "apply":
                for c in chosen:
                    _retire_request(db, c, was_active.get(c["card_id"], False))
            elif action == "undo":
                for c in chosen:
                    _restore_retired_request(db, c)
            _store(run, db)
            if on_commit:
                on_commit(db)

        title = {"apply": "Applied measurements", "undo": "Undid measurements",
                 "dismiss": "Dismissed measurements"}[action]
        activity.commit(app.library, title, update, review=persist, kind="measure", run_id=run["id"], subjects=ids,
                        before_commit=verify)
        return _summary(run)


def measure(app, rows: list[dict], wanted: set[str], label: str, job: Job | None = None, *,
            preview: bool = True, linked: tuple[list[str], list[dict]] | None = None) -> tuple[int, dict]:
    """Measure copies only. Re-read the live rows under lock so edits made during a long job survive.

    Legacy callers can populate a new scan. Replacing an existing limit needs an explicit decision.
    A physical rescan link is committed with its review, never halfway through a join.
    """
    held = evidence_checks.holds(app.library, rows, wanted)
    if linked and held:
        raise ApiError("Check the original files and paired faces before linking these scans.", HTTPStatus.CONFLICT)
    groups = [g for g in _groups(rows).values() if any(s["card_id"] in wanted for s in g)
              and held.get(g[0]["card_id"]) not in ("pair", "protected", scan_backing.POSITIONS)]
    targets = {scan["card_id"] for group in groups for scan in group}
    if linked:
        targets.update(wanted)
    subjects = duplicates.linked_owners(rows, targets)
    files, intact = media_guard_state(app.library, rows, subjects)
    dpi = finest_scans(rows)
    changes, centred = [], 0
    records = queue_records(app.library)
    guided = {s["same_as"]: s for s in rows if linked and s["card_id"] in wanted and s.get("rescan_step")}
    if job:
        job.at(STEP_MEASURE, 0, len(groups))
    for i, group in enumerate(groups, 1):
        if job and job.stop.is_set():
            return 0, {}
        cid = group[0]["card_id"]
        change = _change(app.library, group, dpi[cid], guided.get(cid),
                         reconfirm=grading_hold(group[0], records.get(cid, {}),
                                                library=app.library, group=group, cached=False),
                         rows=rows, records=records)
        outcome = (change["after"] if change else group[0]).get(scan_backing.COLUMN)
        if linked and outcome == "print":
            raise ApiError(scan_backing.PRINT_ADVICE, HTTPStatus.CONFLICT)
        if linked and outcome == "alignment" and any(r.get("source_digest") for r in group):
            raise ApiError(scan_backing.ALIGNMENT_ADVICE, HTTPStatus.CONFLICT)
        if change:
            # A collector can acknowledge an otherwise complete recheck and stop
            # repeated reminders. It can never raise an unverified earlier limit.
            # Keep incomplete and guided results protected as before.
            if (preview and not linked and not held.get(cid) and change.get("unverified_prior")
                    and change["reason"] == KEEP_EARLIER and change["front"] == change["back"] == "4"
                    and change["after"].get("measured_sites") and not missing_sites(change["after"])
                    and not backing_issue(group[0], change["after"])):
                change.update(state="pending", keep_only=True)
            change["hold_run"] = _hold_id(group[0], records, library=app.library, group=group, cached=False)
            changes.append(change)
        centred += bool((change["after"] if change else group[0]).get("centering_worst"))
        if job:
            job.at(STEP_MEASURE, i, len(groups))
    if set(guided) - {change["card_id"] for change in changes}:
        raise ApiError("Both faces of this copy must be available for a guided comparison. "
                       "Check the images and keep protected cards out of the feeder.", HTTPStatus.CONFLICT)
    run = _new_run(label, len(groups), changes)
    for scan in guided.values():
        scan["rescan_run"] = run["id"]
    with app.lock:
        if job and job.stop.is_set():
            return 0, {}
        columns, current = linked or read_catalogue(app.library)
        fresh = _groups(current)
        if evidence_checks.holds(app.library, current, wanted) != held:
            raise ApiError("The scan evidence changed while measuring. Check the saved scans.", HTTPStatus.CONFLICT)
        if subjects != duplicates.linked_owners(current, targets):
            raise ApiError("The linked scans changed while measuring. Check both sides again.", HTTPStatus.CONFLICT)
        verify = _save_guard(app.library, current, subjects, files, intact)
        update = linked
        current_records = queue_records(app.library)
        undone_first = (_undone_first(
            app.library, fresh,
            {c["card_id"] for c in changes if c["card_id"] not in guided and c["state"] == "pending"
             and not any(c["before"][c["card_id"]].values())},
            current_records, cached=False,
        ) if not preview else set())
        was_active: dict[str, bool] = {}
        for change in changes:
            group = fresh.get(change["card_id"], [])
            _check(app.library, change, group, records=current_records)
            if (not preview and change["card_id"] not in guided and change["state"] == "pending"
                    and not change.get("unverified_prior") and change["card_id"] not in undone_first
                    and not _cut_preview_outdated(app.library, change, group)
                    and all(_prior_limit(s) in (None, change["new"]) for s in group[1:])
                    and (change["old"] == change["new"] or not any(change["before"][change["card_id"]].values())
                         or (linked and change["old"] is None))):
                was_active[change["card_id"]] = active(group[0], current_records.get(change["card_id"], {}),
                                                       library=app.library, group=group, cached=False)
                _assign(change, group, run["id"])
                update = columns, current

        def persist(db):
            for change in changes:
                if change["state"] == "saved":
                    _retire_request(db, change, was_active.get(change["card_id"], False))
            _store(run, db)
            _record_protected(db, run, fresh, library=app.library, records=current_records)

        reply = _summary(run)
        if linked:
            originals = {r["same_as"] for r in current if r["card_id"] in wanted and r.get("same_as")}
            reply["activity_id"] = activity.commit(
                app.library, "Linked rescans", update, review=persist, subjects=wanted | originals,
                kind="link", focus=min(wanted), run_id=run["id"], before_commit=verify)
        elif update:
            activity.commit(app.library, "Measured scans", update, review=persist, kind="measure", run_id=run["id"],
                            before_commit=verify)
        else:
            catalogue.commit_review(app.library, persist, before_commit=verify)
        if job:
            job.run_id = run["id"]
        return centred, reply


def _decision_data(raw, kind):
    # An unreadable decision cannot suppress a new suggestion or break the
    # collection view. Leave the original run intact for investigation.
    try:
        value = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return kind()
    return value if isinstance(value, kind) else kind()


def _legacy_first_undo(before: dict[str, dict], run_id: str) -> dict[str, dict] | None:
    """Match rows already stamped with ``undone-<run>`` by an earlier version."""
    stamped = {}
    changed = False
    for cid, values in before.items():
        if not any(values.get(k) for k in MEASURE_COLUMNS):
            stamped[cid] = values | {REVISION: "undone-" + run_id}
            changed = True
        else:
            stamped[cid] = values
    return stamped if changed else None


def _saved_cards(library: Path, batch: tuple[str, ...]) -> frozenset[str]:
    query = "SELECT id, changes FROM measurement_runs WHERE id IN (" + ",".join("?" for _ in batch) + ")"
    return frozenset(change["card_id"] for _, raw in catalogue.review_data(library, query, batch)
                     for change in _decision_data(raw, list)
                     if isinstance(change, dict) and change.get("state") == "saved"
                     and isinstance(change.get("card_id"), str))


@lru_cache(maxsize=8)
def _saved_for_listing(library: Path, batch: tuple[str, ...], stamps: tuple) -> frozenset[str]:
    """Keep only card IDs, never the underlying readings. Writes read the history directly."""
    return _saved_cards(library, batch)


def _decision_order(library: Path, wanted: set[str]) -> dict[str, dict[str, int]]:
    """Last committed decision for each card in a run, including out-of-order approvals."""
    order: dict[str, dict[str, int]] = {}
    cards = sorted(wanted)
    for offset in range(0, len(cards), 400):
        part = cards[offset:offset + 400]
        query = ("SELECT c.card_id, a.run_id, MAX(a.seq) FROM activity_cards c JOIN activity a ON c.seq=a.seq "
                 "WHERE a.kind IN ('measure','link') AND a.run_id<>'' AND c.card_id IN ("
                 + ",".join("?" for _ in part) + ") GROUP BY c.card_id,a.run_id")
        for cid, run_id, seq in catalogue.review_data(library, query, tuple(part)):
            order.setdefault(cid, {})[run_id] = seq
    return order


def _kept_decisions(library: Path, wanted: set[str], *, states: tuple[str, ...] = ("dismissed", "undone"),
                    cached: bool = True):
    """Yield (run, offset, decision) in card decision order, or run order without Activity."""
    newer: dict[str, int] = {}
    saved = []
    for run_id, data in catalogue.review_data(library, "SELECT id, summary FROM measurement_runs ORDER BY rowid DESC"):
        run = _decision_data(data, dict)
        if not run_id or run.get("id") != run_id:
            continue
        if any(run.get(state) for state in states):
            newer[run_id] = len(saved)
        if run.get("saved"):
            saved.append(run_id)
    ids = list(newer)
    db = library / catalogue.CATALOGUE_DB_FILE
    stamps = tuple(scanner_evidence.file_stamp(db.with_name(db.name + suffix))
                   for suffix in ("", "-wal", "-journal")) if cached and ids else ()
    positions = {rid: i for i, rid in enumerate(saved)}
    order = _decision_order(library, wanted) if ids and saved else {}

    @lru_cache(maxsize=16)
    def affected(runs):
        found = (_saved_for_listing(library, runs, stamps) if stamps and stamps[0] else _saved_cards(library, runs))
        return found & wanted

    def superseded(cid, decision):
        # Do not move a whole run to the time of its last edit. The operator
        # may approve different cards from the same preview days apart.
        end = newer[decision]
        events = order.get(cid, {})
        later = saved[:end]
        if decision in events:
            when = events[decision]
            later = [rid for rid in later if rid not in events or events[rid] > when]
            later.extend(rid for rid, seq in events.items() if seq > when and positions.get(rid, -1) >= end)
        return any(cid in affected(tuple(later[i:i + 16])) for i in range(0, len(later), 16))

    # Read only runs with decisions, in small batches since a single run can cover the whole collection.
    for offset in range(0, len(ids), 16):
        batch = tuple(ids[offset:offset + 16])
        query = ("SELECT id, changes FROM measurement_runs WHERE id IN ("
                 + ",".join("?" for _ in batch) + ") ORDER BY rowid DESC")
        for run_id, data in catalogue.review_data(library, query, batch):
            for index, change in enumerate(_decision_data(data, list)):
                if not isinstance(change, dict):
                    continue
                cid = change.get("card_id")
                if not isinstance(cid, str) or cid not in wanted:
                    continue
                state = change.get("state")
                if (state not in states or not change.get("signature") or not isinstance(change.get("before"), dict)
                        or not change["before"] or not all(isinstance(v, dict) for v in change["before"].values())
                        or superseded(cid, run_id)):
                    continue
                yield run_id, index, change
                if (cid in wanted and state == "undone" and not change.get("_restored_request")
                        and (legacy := _legacy_first_undo(change["before"], run_id))):
                    yield run_id, index, change | {"before": legacy}


def review_ids(library: Path, rows: list[dict], records: dict, holds: dict, *,
               waiting: bool = False, batch: str = "") -> set[str]:
    """Collector-requested checks include older unbound readings. Never add them to the automatic queue."""
    wanted = set()
    groups = _groups(rows) if any(r.get("reason") for r in records.values()) else None
    for row in rows:
        cid = row["card_id"]
        if ((batch and row.get("batch") != batch) or not duplicates.original(row) or protection.held(row)
                or capture.pair_flagged(row) or holds.get(cid) in ("pair", "protected", scan_backing.POSITIONS)
                or active(row, records.get(cid, {}), library=library,
                          group=groups.get(cid) if groups is not None else None)):
            continue
        if (is_stale(row) or (waiting and not row.get("corners_seen"))
                or (holds.get(cid) in scan_backing.MEASUREMENT_RECHECKS and any(row.get(k) for k in MEASURE_COLUMNS))):
            wanted.add(cid)
    if not wanted:
        return wanted
    for _, _, change in _kept_decisions(library, wanted):
        if groups is None:
            groups = _groups(rows)
        cid = change["card_id"]
        try:
            _check(library, change, groups[cid], records=records, listing=True)
        except ApiError:
            continue  # The scans or readings changed since the decision.
        # Dismissing or undoing a pre-upgrade result is not a decision on
        # today's measured border. Preserve access to the saved-file recheck.
        if (holds.get(cid) in scan_backing.MEASUREMENT_RECHECKS
                and _cut_preview_outdated(library, change, groups[cid])):
            continue
        wanted.remove(cid)
        if not wanted:
            break
    return wanted


def preview(app, options: dict) -> dict:
    scope = options.get("scope")
    batch = str(options.get("batch") or "").strip()
    cid = str(options.get("card_id") or "")
    if not isinstance(scope, str) or scope not in SCOPES or (scope == "card" and not cid):
        raise ApiError("Choose older measurements, waiting cards, all cards or a single card.")
    label = SCOPES[scope] + (" · " + (cid or batch) if cid or batch else "")

    def work(job: Job) -> str:
        job.stoppable = True
        _, rows = read_catalogue(app.library)

        def eligible(row):
            if capture.pair_flagged(row):
                if scope == "card" and row["card_id"] == cid:
                    raise ApiError("Check both sides in Scan repair before measuring this card.")
                return False
            if protection.held(row):
                if scope == "card" and row["card_id"] == cid:
                    raise ApiError(protection.PAUSED)
                return False
            if scope == "card":
                return row["card_id"] == cid
            return duplicates.original(row)

        if scope in ("stale", "waiting"):
            holds = evidence_checks.holds(app.library, rows, grading=True)
            wanted = review_ids(app.library, rows, queue_records(app.library), holds,
                                waiting=scope == "waiting", batch=batch)
        else:
            wanted = {r["card_id"] for r in rows if (not batch or r["batch"] == batch) and eligible(r)}
        if scope == "card" and not wanted:
            raise ApiError("This card is no longer in the library.")
        _, result = measure(app, rows, wanted, label, job)
        job.at("")
        if not result:
            return "Preview cancelled. No measurements changed."
        return (f"Checked {cards_of(result['total'])}. {result['pending']} to review, "
                f"{result['protected']} protected, {result['unchanged']} unchanged.")

    return app.start("Preview measurements", work, writes_catalogue=False, kind="preview")
