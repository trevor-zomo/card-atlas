"""Keep images taken through plastic useful for cataloguing and out of grading."""

from __future__ import annotations

import json

import cv2
import numpy as np

from card_grading import scans

DETECTED = "detected"
MANUAL = "manual"
REUSED = "reused"
REUSE_ADVICE = ("This image also appears in a protected capture. Check the original protection label before "
                "confirming loose paper. Keep holders out of the feeder.")
REASON = "A sleeve or holder can hide the card’s edges and make reflections look like wear."
ADVICE = "You can identify the card and check prices. Use clear images of the loose card for grading."
PAUSED = "Automatic grading is paused for protected cards."
PAIR_REVIEW = "Check this physical copy before linking. Images through plastic will be excluded from measurements."


def held(row: dict) -> bool:
    """Protection describes the images in this capture, independent of the card's identity or cut."""
    return bool(row.get("protection"))


def shared(library, rows: list[dict], *, index=None) -> dict[str, str]:
    """Map exact reuses to their declared or detected source, independent of name or physical copy."""
    if len(rows) < 2 or not any(held(r) and r["protection"] != REUSED for r in rows):
        from card_grading.page_history import deleted_owners
        if not rows or not (index.earlier.deleted if index else deleted_owners(library)):
            return {}
    from card_grading.page_identity import protected_copies
    copies = protected_copies(library, rows, index=index)
    return {cid: next(iter(matches.values())) for cid, matches in copies.items()}


def mark_repeats(library, rows: list[dict], changed: set[str]) -> set[str]:
    """Mark all affected copies and report which scans just stopped supplying evidence."""
    if len(rows) < 2 or not any(held(r) for r in rows):
        from card_grading.page_history import deleted_owners
        if not rows or not deleted_owners(library):
            return set()
    from card_grading.page_identity import protected_copies, protected_pair_key
    marked = set()
    copies = protected_copies(library, rows, include_repeats=True, prefer=changed)
    for row in rows:
        cid = row["card_id"]
        matches = copies.get(cid)
        if not matches or held(row) or (cid not in changed and changed.isdisjoint(matches.values())):
            continue
        row["protection"] = REUSED
        marked.add(cid)
        # A shared front does not turn a different back into a protected source.
        if len(matches) == 1:
            row["protected_input_sha256"] = next(iter(matches))
        elif len(matches) == 2 and set(matches) == {row.get("front_input_sha256"), row.get("back_input_sha256")}:
            if pair_key := protected_pair_key(row):
                row["protected_pair_sha256"] = pair_key
    return marked


def withdraw_measurements(rows: list[dict], changed: set[str]) -> None:
    """Clear derived grades in a reversible edit, keeping the protected face's source digest."""
    if not changed:
        return
    from card_grading import grader
    from card_grading.app_cards import MEASURE_COLUMNS

    fields = (*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS, "measurement_revision")
    for row in rows:
        if row["card_id"] in changed:
            for col in fields:
                if col in row:
                    row[col] = ""


def _has_measurement_or_grade(row: dict) -> bool:
    from card_grading import grader
    from card_grading.app_cards import MEASURE_COLUMNS

    return any(row.get(k) for k in (*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS, "measurement_revision"))


def _measurement_tokens_for(library, scan: dict, readings: dict, *, linked: bool) -> set[str]:
    from card_grading import grader

    source = grader.measurement_source(library, scan)
    if not source:
        return set()
    return {tok for tok in grader._measurement_tokens(source, scan, readings, linked=linked) if tok}


def _run_members(library, run_id: str, member: dict) -> tuple[set[str] | None, bool]:
    if not library or not run_id:
        return None, False
    from card_grading import catalogue, measurement_review

    found = catalogue.review_data(library, "SELECT changes FROM measurement_runs WHERE id=?", (run_id,))
    if not found:
        return None, False
    try:
        changes = json.loads(found[0][0])
    except (ValueError, TypeError, RecursionError):
        return None, False
    if not isinstance(changes, list):
        return None, False
    cid = member.get("card_id") or ""
    for change in changes:
        if not isinstance(change, dict):
            continue
        before = change.get("before")
        if isinstance(before, dict) and (change.get("card_id") == cid or cid in before):
            members = {key for key in before if isinstance(key, str)}
            after = change.get("after")
            matches_saved = (
                change.get("state") == "saved" and isinstance(after, dict)
                and measurement_review._snapshot(member)
                == (measurement_review._OPTIONAL_DEFAULTS | after | {measurement_review.REVISION: run_id})
            )
            return members, matches_saved
    return None, False


def _has_independent_legacy_hold(library, member: dict, blocked_ids: set[str]) -> bool:
    if not library:
        return False
    from card_grading import measurement_review

    cid = member.get("card_id") or ""
    if not cid:
        return False
    rec = measurement_review.queue_records(library).get(cid)
    if not rec or not rec.get("reason"):
        return False
    ctx = getattr(rec, "_context", None)
    if ctx is None:
        return False
    entry = measurement_review._request_run(ctx, cid, rec)
    if entry is None:
        return False
    _, change = entry
    before = change.get("before")
    if not isinstance(before, dict) or cid not in before or not blocked_ids.isdisjoint(before):
        return False
    expected = before.get(cid)
    return (isinstance(expected, dict)
            and measurement_review._snapshot(member) == (measurement_review._OPTIONAL_DEFAULTS | expected))


def receipts_within_group(library, row: dict, group: list[dict], *, check_individual: bool) -> bool:
    """Each recorded stamp must come from a distinct participating scan.

    A scan has multiple recognized historical algorithms. Two different
    versions of its stamp never stand in for two different scans.
    """
    from card_grading import scan_backing

    participants = None
    for field in (scan_backing.MEASURE_MEDIA, scan_backing.ASSESSMENT):
        value = row.get(field, "")
        if not isinstance(value, str):
            return False
        if not value:
            continue
        parts = value.split("|")
        linked = len(parts) > 1
        if not linked and not check_individual:
            continue
        if not parts[0] or parts != sorted(set(parts)) or len(parts) > len(group):
            return False
        # A review can contain earlier per-card readings or a shared
        # assessment. An individual reading must belong to this scan.
        remaining = set(parts)
        matched = set()
        for scan in group if linked else (row,):
            if field == scan_backing.MEASURE_MEDIA:
                candidates = _measurement_tokens_for(library, scan, row, linked=linked)
            else:
                candidates = {scan_backing.assessment_key(scan, row)}
            matches = remaining & candidates
            if len(matches) > 1:
                return False
            if matches:
                matched.add(scan.get("card_id"))
            remaining.difference_update(matches)
            if not remaining:
                break
        if remaining or len(matched) != len(parts) or row.get("card_id") not in matched:
            return False
        if participants is not None and matched != participants:
            return False
        participants = matched
    return True


def _legacy_raw_inputs(library, scan: dict) -> dict:
    """Try only a byte-for-byte original retained as the working file."""
    from card_grading import app_cards, scanner_evidence

    if (scan.get("source_digest") or scan.get("folder_originals") or scan.get("scan_pairing")
            or scan.get("capture_source") or scan.get("front_original") or scan.get("back_original")):
        return scan
    candidate = scan.copy()
    for side in ("front", "back"):
        key = side + "_input_sha256"
        if not scan.get(key) and (path := app_cards._library_file(library, scan.get(side + "_file") or "")):
            if not path.is_relative_to(library.resolve() / "images"):
                continue
            try:
                candidate[key] = scanner_evidence.digest(path)
            except OSError:
                return scan
    return candidate


def missing_contributor(library, row: dict, group: list[dict]) -> bool:
    """A joint result needs the same participating scans with the same images."""
    from card_grading import capture, scan_backing

    members, saved = _run_members(library, row.get("measurement_revision") or "", row)
    media = row.get(scan_backing.MEASURE_MEDIA, "")
    backing = row.get(scan_backing.ASSESSMENT, "")
    if not isinstance(media, str) or not isinstance(backing, str):
        return True
    if not (members and len(members) > 1 or "|" in media or "|" in backing
            or row.get(scan_backing.MERGED_TIPS) or row.get(scan_backing.UNVERIFIED_TIPS)):
        return False

    # A group ID survives rotations and replacements. Legacy merged-site
    # notes and backing metadata cannot establish the working image bytes.
    if "|" not in media or backing and backing.count("|") != media.count("|"):
        return True
    eligible = [scan for scan in group if not held(scan) and not capture.pair_flagged(scan)]
    if members:
        eligible = [scan for scan in eligible if scan["card_id"] in members]
        if (members != {scan["card_id"] for scan in eligible}
                or len(members) != len(media.split("|"))):
            return True
    if receipts_within_group(library, row, eligible, check_individual=True):
        return False
    # A legacy row can have lost one input digest while retaining the
    # unchanged original as its working file. Never infer changed pixels,
    # write a replacement receipt or waive the complete joint seal.
    if not saved or backing:
        return True
    prior = [_legacy_raw_inputs(library, scan) for scan in eligible]
    return not receipts_within_group(library, row, prior, check_individual=True)


def _intact_linked_input(library, member: dict, token: str) -> bool:
    """A single remaining linked stamp can verify its own images, never the shared grade."""
    from card_grading import app_cards, grader, scan_backing

    if not app_cards.intact_sources(library, member):
        return False
    if member.get(grader.AI_MEDIA) and member[grader.AI_MEDIA] != grader.pair_digest(library, member):
        return False
    backing = member.get(scan_backing.ASSESSMENT)
    if backing and backing != scan_backing.assessment_key(member, member):
        return False
    source = grader.measurement_source(library, member)
    return bool(source and token == grader.measurement_seal(source, member, member, linked=True))


def _derived_from_blocked(library, member: dict, blocked_prior: list[dict],
                          surviving: list[dict], blocked_ids: set[str], *,
                          preserve_tampered_own: bool = False) -> bool:
    from card_grading import scan_backing

    rev = member.get("measurement_revision") or ""
    rev_excludes_blocked = False
    surviving_ids = {r["card_id"] for r in surviving}
    run_before = None
    if rev:
        if any((s.get("measurement_revision") or "") == rev for s in blocked_prior):
            return True
        run_before, matches_saved = _run_members(library, rev, member)
        if run_before is not None:
            if blocked_ids & run_before:
                return True
            rev_excludes_blocked = matches_saved and run_before <= surviving_ids

    raw_media = member.get(scan_backing.MEASURE_MEDIA, "")
    raw_backing = member.get(scan_backing.ASSESSMENT, "")
    if not isinstance(raw_media, str) or not isinstance(raw_backing, str):
        return True
    media = scan_backing.receipt_parts(raw_media)
    backing = scan_backing.receipt_parts(raw_backing)
    if (raw_media and not media) or (raw_backing and not backing):
        return True

    # Linked rows may carry a copy of the same reading. Establish ownership
    # from the bound inputs of each participant. Mere equality with a field
    # on a protected row cannot identify a contributor or clear a media hold.
    if media:
        linked = len(media) > 1
        if any(tok in media for s in blocked_prior
               for tok in _measurement_tokens_for(library, s, member, linked=linked)):
            return True

    if backing:
        if any(scan_backing.assessment_key(s, member) in backing for s in blocked_prior):
            return True

    valid = receipts_within_group(library, member, surviving, check_individual=True)
    # A broken receipt is not authority to measure the file now on disk.
    # When the loose scans could account for the recorded passes but their
    # bytes no longer match, retain the old evidence for explicit review.
    # The source and history checks above still retire a proven contributor.
    if (preserve_tampered_own and not valid and media
            and max(len(media), len(backing)) <= len(surviving)):
        # A linked stamp with a missing contributor cannot serve as a solo
        # receipt. Retire the merged findings only if this input still matches.
        combined = member.get(scan_backing.MERGED_TIPS) or member.get(scan_backing.UNVERIFIED_TIPS)
        return bool(len(media) == 1 and combined and _intact_linked_input(library, member, media[0]))

    # An unresolved history entry cannot disambiguate a shared receipt.
    if rev and not rev_excludes_blocked and any(
        (media and s.get(scan_backing.MEASURE_MEDIA) == raw_media)
        or (backing and s.get(scan_backing.ASSESSMENT) == raw_backing) for s in blocked_prior
    ):
        return True

    if (len(backing) > 1 or member.get(scan_backing.MERGED_TIPS) or member.get(scan_backing.UNVERIFIED_TIPS)):
        if len(media) < 2:
            return True

    # Match the actual remaining participants, not a pool of every
    # historical stamp each of them could have earned. The backing and
    # working receipts must describe the same set of contributors.
    if not valid:
        # When a protected peer departs, do not mistake a tampered working file
        # on an independently sealed scan for a grade derived from that peer;
        # withdrawing and remeasuring it would silently reaffirm the altered file.
        if (preserve_tampered_own and rev_excludes_blocked and (not media or len(media) == len(run_before))
                and (not backing or len(backing) == len(run_before))):
            return False
        return True

    if media or backing or rev_excludes_blocked:
        return False
    if any(_has_measurement_or_grade(s) for s in blocked_prior):
        return True
    return not _has_independent_legacy_hold(library, member, blocked_ids)


def derived_peers(library, rows: list[dict], newly_protected: set[str], *,
                  groups: dict[str, list[dict]] | None = None,
                  prior: dict[str, dict] | None = None) -> set[str]:
    """Find surviving linked scans whose saved measurements or grades may derive from a newly protected pass."""
    if not newly_protected:
        return set()
    from card_grading.app_cards import same_card

    by_id = {r["card_id"]: r for r in rows}
    all_groups = same_card(rows) if groups is None else groups
    seen_groups: set[tuple[str, ...]] = set()
    derived: set[str] = set()
    for pid in newly_protected:
        group = all_groups.get(pid)
        if not group:
            continue
        key = tuple(sorted(s["card_id"] for s in group if s["card_id"] in by_id))
        if not key or key in seen_groups:
            continue
        seen_groups.add(key)
        members = [by_id[cid] for cid in key]
        blocked = [r for r in members if r["card_id"] in newly_protected]
        surviving = [r for r in members if r["card_id"] not in newly_protected and not held(r)]
        if not blocked or not surviving:
            continue
        blocked_prior = [prior.get(r["card_id"], r) if prior else r for r in blocked]
        blocked_ids = {r["card_id"] for r in blocked}
        for member in surviving:
            if not _has_measurement_or_grade(member):
                continue
            if _derived_from_blocked(library, member, blocked_prior, surviving, blocked_ids,
                                     preserve_tampered_own=True):
                derived.add(member["card_id"])
    return derived


def separated_derived_peers(library, before_rows: list[dict], surviving_rows: list[dict],
                            before_groups: dict[str, list[dict]], after_groups: dict[str, list[dict]], *,
                            protected_before: set[str] | None = None) -> tuple[set[str], set[str]]:
    """Find surviving loose scans whose measurements or grades may derive from a departed protected peer.

    Returns ``(derived_ids, departed_protected_ids)``.
    """
    if not before_groups:
        return set(), set()
    shared_before = set(shared(library, before_rows)) if protected_before is None else set(protected_before)
    blocked_before = shared_before | {r["card_id"] for r in before_rows if held(r)}
    if not blocked_before:
        return set(), set()
    by_id = {r["card_id"]: r for r in before_rows}
    surviving_by_id = {r["card_id"]: r for r in surviving_rows}
    derived: set[str] = set()
    departed_protected: set[str] = set()
    for cid, row in surviving_by_id.items():
        if cid in blocked_before or cid not in before_groups or cid not in by_id:
            continue
        before_ids = {s["card_id"] for s in before_groups[cid] if s["card_id"] in by_id}
        after_ids = {s["card_id"] for s in after_groups.get(cid, (row,))}
        left_protected = (before_ids - after_ids) & blocked_before
        if not left_protected:
            continue
        departed_protected.update(left_protected)
        if not _has_measurement_or_grade(row):
            continue
        remaining_loose = [by_id[mid] for mid in sorted(after_ids & before_ids)
                           if mid in by_id and mid not in blocked_before]
        if not remaining_loose:
            remaining_loose = [by_id[cid]]
        all_group_blocked = before_ids & blocked_before
        blocked = [by_id[mid] for mid in sorted(all_group_blocked)]
        if _derived_from_blocked(library, by_id[cid], blocked, remaining_loose, all_group_blocked,
                                 preserve_tampered_own=True):
            derived.add(cid)
    return derived, departed_protected


_DERIVED_REQUEST_FIELDS = ("grading_hold", "hold_run", "group", "binding", "signature", "revision", "image")


def _stale_request_updates(library, queued: dict[str, dict], newly_protected: set[str],
                           derived: set[str], *, db=None, clear_protected: bool = True) -> dict[str, dict | None]:
    from card_grading import measurement_review

    if not queued:
        return {}
    ctx = measurement_review._queue_context(library, queued, db=db)
    updates: dict[str, dict | None] = {}
    for cid, rec in queued.items():
        if not rec.get("reason"):
            continue
        if cid in newly_protected:
            if clear_protected:
                updates[cid] = None
            continue
        members = measurement_review._request_members(ctx, cid, rec)
        if cid not in derived and (not isinstance(members, list) or
                                   not any(isinstance(x, str) and x in newly_protected for x in members)):
            continue
        if rec.get("manual"):
            # A collector's own request remains useful without a grade binding.
            updated = {k: v for k, v in rec.items() if k not in _DERIVED_REQUEST_FIELDS}
            if updated != rec:
                updates[cid] = updated
        else:
            updates[cid] = None
    return updates


def stale_request_updates(library, groups, newly_protected: set[str], derived: set[str], *,
                          db=None, exclude=(), clear_protected: bool = True) -> dict[str, dict | None]:
    """Plan dependent queue edits with the exact group and review records before the change."""
    from card_grading import catalogue, measurement_review

    touched = set(derived)
    for cid in newly_protected:
        touched.update(member["card_id"] for member in groups.get(cid, ()))
    if clear_protected:
        touched.update(newly_protected)
    else:
        touched.difference_update(newly_protected)
    touched.difference_update(exclude)
    if not touched:
        return {}
    select = "SELECT card_id, record FROM rescan_queue"
    rows = db.execute(select) if db is not None else catalogue.review_data(library, select)
    queued = {cid: measurement_review._decision_data(raw, dict) for cid, raw in rows if cid in touched}
    return _stale_request_updates(library, queued, newly_protected, derived, db=db, clear_protected=clear_protected)


def stale_request_targets(library, groups, newly_protected: set[str], derived: set[str], *,
                          exclude=(), clear_protected: bool = True) -> set[str]:
    """Identify cards whose rescan_queue records will be updated by ``clear_stale_requests``."""
    return set(stale_request_updates(library, groups, newly_protected, derived, exclude=exclude,
                                     clear_protected=clear_protected))


def clear_stale_requests(library, db, groups, newly_protected: set[str], derived: set[str], *,
                         clear_protected: bool = True) -> None:
    """Retire dependent reviews in the same transaction as the protected import."""
    from card_grading import measurement_review

    edits = stale_request_updates(library, groups, newly_protected, derived, db=db, clear_protected=clear_protected)
    for cid, updated in edits.items():
        if updated is None:
            measurement_review.clear_requests(db, [cid])
        else:
            measurement_review.save_record(db, cid, updated)


def check_image(library, rows: list[dict], row: dict) -> bool:
    """Also cover older catalogues which never copied the warning."""
    return held(row) or row["card_id"] in shared(library, rows)


def nested(pixels: np.ndarray, mask: np.ndarray, inner: tuple, dpi: float | None,
           backing: tuple[np.ndarray, np.ndarray], *, declared: bool = False) -> bool:
    """Require a standard card inside a separate, oversized, cool-toned rim.

    An illustration inside white paper can look like a card inside a sleeve.
    Require both *physical* dimensions of the inner card, an enclosing contour
    larger than standard stock, and evidence along all four sides. A fitted
    outer rectangle alone could also enclose missing corners or two objects.
    """
    # Only an explicit declaration can use proportions without a physical
    # scale. This selects a crop, never a measured size or an automatic flag.
    if not dpi and declared:
        dpi = max(inner[1]) / scans.CARD_LONG_INCHES
    if not dpi or scans.card_size(*sorted(inner[1]), dpi, .035) != scans.STANDARD:
        return False
    corners = scans.ordered_corners(inner)
    gap = .6 * dpi / 25.4
    colour, padding = backing
    pale = True
    solid = True
    for start, end in zip(corners, np.roll(corners, -1, axis=0), strict=True):
        dx, dy = end - start
        outward = np.array([dy, -dx]) / np.hypot(dx, dy)
        line = start + (end - start) * np.linspace(.15, .85, 64)[:, None]
        # Sample a narrow band. On a JPEG a single row of glare or block
        # noise can obscure the boundary, especially after a half turn.
        band = line[None, :, :] + gap * np.array([1., 1.5, 2.])[:, None, None] * outward
        x, y = np.rint(band).astype(int).transpose(2, 0, 1)
        if (x.min() < 0 or y.min() < 0 or x.max() >= mask.shape[1] or y.max() >= mask.shape[0]):
            return False
        rim = pixels[y, x].astype(np.int16)
        cool = (rim[..., 2] >= rim[..., 0] + 4) & (rim.min(axis=2) >= 85) & (np.ptp(rim, axis=2) <= 65)
        pale &= (cool & (np.min(rim - colour, axis=2) >= 9)).any(axis=0).mean() >= .7
        solid &= (cool & (mask[y, x] != 0)).any(axis=0).mean() >= .7
        if not (pale or solid):
            return False

    if pale and not solid:
        # A clear sleeve can be brighter than the backing but below the normal
        # paper threshold. Relax that threshold only for this enclosure check.
        # Never change the feeder mask used for clipping or calibration.
        bright = cv2.inRange(pixels, tuple(float(v) + 9 for v in colour), (255, 255, 255))
        bright[padding] = 0
        mask = cv2.bitwise_or(mask, bright)
    area = inner[1][0] * inner[1][1]
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    outlines = [c for c in contours if cv2.contourArea(c) >= .1 * area]
    if len(outlines) != 1:
        return False
    outer = outlines[0]
    short, long = sorted(cv2.minAreaRect(outer)[1])
    if not (1.05 <= short / (dpi * scans.CARD_SHORT_INCHES) <= 1.32
            and 1.02 <= long / (dpi * scans.CARD_LONG_INCHES) <= 1.32
            and cv2.contourArea(outer) >= .93 * short * long):
        return False
    if any(cv2.pointPolygonTest(outer, (float(x), float(y)), True) < gap for x, y in corners):
        return False
    return True


def _side_support(pixels: np.ndarray, mask: np.ndarray, dpi: float | None) -> int:
    """Count 128 cross sections with *both* a distinct cool layer and a paper edge.

    A transparent layer may fall below the segmentation threshold or end partway
    down the page. A large contour alone is ambiguous with feeder shadow. Require
    two transitions per side at the same height and a plausible inner paper width.
    The measured points are only a reason to hold the image, never grading data.
    """
    if not dpi:
        return 0
    width, height = dpi * scans.CARD_SHORT_INCHES, dpi * scans.CARD_LONG_INCHES
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    # A sleeve edge can disconnect from the rest of the mask under JPEG
    # compression. Include fragments in the search extent only. Require one
    # dominant object and corroborate both edges against the original pixels.
    area = width * height
    pieces = [c for c in contours if cv2.contourArea(c) >= .01 * area]
    if sum(cv2.contourArea(c) >= .1 * area for c in pieces) != 1:
        return 0
    box = cv2.minAreaRect(np.concatenate(pieces))
    short, long = sorted(box[1])
    if not (1.04 <= short / width <= 1.32 and .965 <= long / height <= 1.32):
        return 0
    cx, cy = box[0]
    span_x, span_y = np.ptp(cv2.boxPoints(box), axis=0)
    if span_x > span_y:
        pixels = pixels.transpose(1, 0, 2)
        cx, cy = cy, cx
    mm = dpi / 25.4
    radius = max(1, round(.08 * mm))
    ys = np.rint(cy + height * np.linspace(-.4, .4, 128)).astype(int)
    offsets = width / 2 + np.arange(round(11 * mm), -round(5 * mm), -1)
    xs = np.rint(cx + np.array([[-1], [1]]) * offsets).astype(int)
    if (ys.min() < radius or ys.max() >= pixels.shape[0] - radius or
            xs.min() < 0 or xs.max() >= pixels.shape[1] or xs.shape[1] <= 2 * radius):
        return 0
    # Look inward on both sides. Average adjacent source lines to suppress noise.
    rows = ys[:, None] + np.arange(-radius, radius + 1)
    band = pixels[rows[None, :, :, None], xs[:, None, None, :]].mean(axis=2)
    before, after = band[:, :, :-2 * radius], band[:, :, 2 * radius:]
    step = (after - before).mean(axis=-1)
    paper = (step >= 32) & (before.mean(axis=-1) < 185) & (np.ptp(before, axis=-1) < 48)
    at = paper.argmax(axis=-1)
    span = xs[1, radius] - xs[0, radius] + 1
    inside = span - at.sum(axis=0)
    # Match the existing cool-rim photometric bounds on the darkening outer step.
    distance = (at[:, :, None] - np.arange(step.shape[-1])) / mm
    layer = ((distance >= .5) & (distance <= 8) & (step <= -12) &
             (after[..., 2] >= after[..., 0] + 4) &
             (after.min(axis=-1) >= 85) & (np.ptp(after, axis=-1) <= 65))
    outside = span - np.where(layer, -step, -1).argmax(axis=-1).sum(axis=0)
    # A streak can step back to the backing before the actual paper. Check
    # the near interior against the observed backing farther out on each side.
    far = band[:, :, :max(1, round(mm))].mean(axis=2)
    index = np.minimum(at + 2 * radius, after.shape[2] - 1)
    surface = np.take_along_axis(after, index[:, :, None, None], axis=2)[:, :, 0]
    distinct = np.max(np.abs(surface - far), axis=-1) >= 12
    pair = (paper.any(axis=-1) & layer.any(axis=-1) & distinct).all(axis=0)
    return int(np.count_nonzero(pair & (abs(inside / width - 1) <= .035) & (outside >= 1.025 * width)))


def suspect_layer(pixels: np.ndarray, mask: np.ndarray, dpi: float | None) -> bool:
    """Demand corroborating transitions on both sides across >=20% of samples."""
    return _side_support(pixels, mask, dpi) >= 26
