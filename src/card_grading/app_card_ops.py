"""Card image serving, inspection, single-card mutations, and bulk triage/duplicate actions."""

from __future__ import annotations

import csv
import datetime
import hashlib
import io
import uuid
from contextlib import ExitStack, suppress
from http import HTTPStatus
from pathlib import Path

from PIL import Image

from card_grading import (
    activity,
    boundary_reviews,
    capture,
    capture_quality,
    card_evidence,
    condition,
    confidence,
    copy_positions,
    dashboard,
    defects,
    duplex_index,
    duplicates,
    evidence_checks,
    finding_reviews,
    grade_explanation,
    grader,
    identify,
    identify_media,
    identity_drafts,
    identity_review,
    line_evidence,
    match_evidence,
    measurement_review,
    miscut,
    page_history,
    page_identity,
    prices,
    print_frame,
    protection,
    reader_images,
    repairs,
    rescan_center,
    scan_backing,
    scanner_bands,
    scanner_evidence,
    scans,
    sets,
    severity,
    specimens,
    storage,
    texture,
)
from card_grading.app_cards import (
    CODE_FIELDS,
    CORNER_CROP_FRACTION,
    EDITABLE_FIELDS,
    KEPT_APART_COLUMN,
    SUBMISSION_COLUMNS,
    TRIAGE_COLUMN,
    approved_turns,
    card_dpi,
    card_view,
    clean_field,
    finest_scans,
    for_review,
    intact_measure_media,
    intact_originals,
    intact_sources,
    load_places,
    measure_centering,
    measurement_group_ids,
    media_guard_state,
    pass_issue,
    photo_groups,
    reconcile_measurement_groups,
    remeasure_groups,
    same_card,
    sides_changed,
)
from card_grading.app_settings import (
    GRADER_URL,
    MAX_FIELD_LENGTH,
    THUMBNAIL_CACHE_SIZE,
    ApiError,
    Job,
    _safe_card_id,
    read_catalogue,
)
from card_grading.centering import Centering, measure_scan, scan_start_candidates


def _corner_size(image: Image.Image) -> int:
    """Native pixel extent shared by the corner JPEG and its inspection overlay."""
    short = min(image.size)
    return max(1, min(short, round(short * CORNER_CROP_FRACTION)))


def _overlay_conflict(row: dict, *faces: Image.Image | None) -> bool:
    """A legacy size inferred from a previous crop need not describe a replacement.

    Keep a read-only, flagged boundary overlay for these files. Actual assessment
    and evidence publication always require the complete scale check. Scanner
    records, unequal axes and explicit DPI conflicts have no such exception.
    """
    if not row.get("capture_source") and not row.get("source_digest"):
        row = row | {capture.SIZE_COLUMN: ""}
    return scans.scale_conflict(row, *faces)


def _guide_quote(row: dict) -> tuple[str, ...]:
    """Fingerprint an automatic guide quote so edits that publish one recheck ownership."""
    product = row.get("price_product") or ""
    if not product or product == prices.BY_HAND:
        return ()
    return tuple(row.get(col) or "" for col in prices.PRICE_COLUMNS)


def _withdraw_disputed_turn(rows: list[dict], owners: set[str], changed: set[str], approved) -> None:
    """A repeat's orientation cannot clear warnings expressed in the original's unchanged axes."""
    keep = set()
    originals = {r["card_id"] for r in rows if duplicates.original(r)}
    for group in approved:
        if not group & changed & originals and group <= owners:
            keep.update(group)
    warnings = {r["card_id"]: {k: r[k] for k in scan_backing.REVIEW_SIGNALS if r.get(k)}
                for r in rows if r["card_id"] in keep}
    protection.withdraw_measurements(rows, owners)
    for row in rows:
        if fields := warnings.get(row["card_id"]):
            row.update(fields)


def _remeasure_after_turn(library: Path, rows: list[dict], changed: set[str], owners: set[str], *,
                          turned_groups=frozenset()) -> bool:
    """Allow orientation repairs without adopting evidence from a disputed pair.

    Until the activity is committed a moved photo may still look like a
    duplicate of its own earlier face. Keep the repair reversible and leave
    the changed readings empty. If we did measure, check again at commit.
    """
    if owners & identify_media.disputed_pages(library, rows):
        _withdraw_disputed_turn(rows, owners, changed, turned_groups)
        return False
    remeasure_groups(library, rows, changed, turned_groups=turned_groups)
    return True


def _withdraw_disputed(library: Path, rows: list[dict], affected: set[str], disputed: set[str], *,
                       protected: set[str], derived: set[str]) -> set[str]:
    """Keep already-disputed cards out of remeasurement without retaining stale joint readings."""
    held = affected & disputed
    if held:
        candidates = [r for r in rows if r["card_id"] in held]
        kept = measurement_review.preserved_decisions(
            library, candidates, rows=rows, protected=protected, altered=derived)
        protection.withdraw_measurements(rows, held - kept)
    return affected - held


def _review_guard(library: Path, rows: list[dict], ids: set[str], *, grading_choice=False):
    """Keep a grading choice or annotation bound to the faces actually reviewed."""
    if not ids:
        return None
    owners = identity_review.linked_owners(rows, ids)
    copy_positions.check_change(library, rows, owners)
    files, intact = media_guard_state(library, rows, owners)
    if grading_choice and any(
            entry.conflict for entry in specimens.projections(library, rows, selected=owners).values()):
        raise ApiError(scan_backing.RETURN_ADVICE, HTTPStatus.CONFLICT)
    if "pair" in evidence_checks.holds(library, rows, owners, grading=True).values():
        raise ApiError("Check both sides and restore separate images before reviewing this card.",
                       HTTPStatus.CONFLICT)
    return identity_review.commit_guard(library, rows, owners, files=files, intact=intact, review_pages=True)


def _turn_with_receipt(library: Path, row: dict, rows: list[dict], side: str, clockwise: int,
                       saved: dict, files: dict) -> None:
    """Update only the two expected byte states produced by this edit."""
    rel = row[side + "_file"]
    original = str(Path(capture.ORIGINALS_DIR) / Path(rel).relative_to("images"))
    reader_images.verify_files(library, files)
    if (original not in saved or files.get(original) != (
            ("file", saved[original]) if saved[original] else ("missing", ""))):
        raise ApiError("The kept original changed while turning the card.", HTTPStatus.CONFLICT)
    # Retain the first copy through the regular journal. A newly created
    # original must match the actual pre-turn input; never refresh the journal.
    capture.keep_original(library, rel)
    expected = saved | {original: saved[original] or files[rel][1]}
    # The recognition engine reports counterclockwise turns. The editor uses clockwise.
    digest, kept_rel, kept = reader_images.turn_verified(
        library, rel, -clockwise, files[rel][1], expected, rows, row["card_id"])
    files[rel] = ("file", digest)
    files[kept_rel] = ("file", kept)


def _turned_sources(intact: tuple[dict, ...], row: dict) -> tuple[dict, ...]:
    """The relevant crop receipt changes on a turn. All other pass receipts stay fixed."""
    return tuple(row.copy() if prior["card_id"] == row["card_id"] else prior for prior in intact)


class CardOpsMixin:
    """Mixin for image serving, card inspection, and single/bulk card edits on ``CardApp``."""

    def original_image(self, card_id: str, side: str) -> bytes:
        """Show the whole source page for one card without exposing a filesystem or photo metadata."""
        cid = _safe_card_id(card_id)
        _, rows = read_catalogue(self.library)
        row = next((r for r in rows if r["card_id"] == cid), None)
        if row and side in ("front", "back"):
            paired = scan_backing.read(row, side).get("paired") is True
            if (paired or row.get("recovery_position") or capture.keeps_uploads(row)) and not intact_originals(
                    self.library, row):
                raise ApiError("The original transfer changed. Check the saved files.", HTTPStatus.CONFLICT)
            if path := capture.archived_source(self.library, row, side):
                if paired:
                    try:
                        if row.get("recovery_position"):
                            from card_grading import recovery_reservations
                            path = recovery_reservations.original(self.library, row, side, jpeg=True)
                        else:
                            path = scanner_evidence.companion(path, row["load_id"])
                    except capture.CaptureError as exc:
                        raise ApiError(str(exc), HTTPStatus.CONFLICT) from exc
                with Image.open(path) as image:
                    # A verified Epson JFIF with no private metadata needs no
                    # re-encoding. Show every received row, including the unused
                    # tail, without changing what was accepted into the TIFF.
                    if (paired and image.format == "JPEG" and image.info.get("jfif")
                            and all(tag == "APP0" and len(data) == 14 for tag, data in image.applist)):
                        return path.read_bytes()
                    capture.turn_as_held(image)
                    return capture_quality.jpeg(image.convert("RGB"))
        raise ApiError("No original page for this side.", HTTPStatus.NOT_FOUND)

    def image(self, relative: str, width: int | None) -> tuple[bytes, str]:
        """An image of the library (made ``width`` pixels wide at most), and a tag that changes when the file does."""
        images = (self.library / "images").resolve()
        path = (self.library / relative).resolve()
        if not path.is_relative_to(images) or path.suffix.lower() != ".jpg" or not path.is_file():
            raise ApiError("No such image", HTTPStatus.NOT_FOUND)
        modified = path.stat().st_mtime_ns
        source_tag = f'"{modified}-0"'
        if not width:
            return path.read_bytes(), source_tag
        tag = f'"{modified}-{width}"'
        key = (str(path), tag)
        with self._thumbnails_lock:
            cached = self._thumbnails.get(key)
        if cached is not None:
            return cached, tag
        with path.open("rb") as source, Image.open(source) as image:
            # The reader asks for at most 1600 px. A second JPEG encoding of
            # a scan that already fits can erase digits in the small print.
            if image.format == "JPEG" and image.width <= width and image.height <= width * 3:
                source.seek(0)
                return source.read(), source_tag
            image = image.convert("RGB")
            image.thumbnail((width, width * 3))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=85)
        data = buffer.getvalue()
        with self._thumbnails_lock:
            if len(self._thumbnails) >= THUMBNAIL_CACHE_SIZE:
                self._thumbnails.clear()
            self._thumbnails[key] = data
        return data, tag

    def corner_image(self, card_id: str, side: str, corner: str) -> tuple[bytes, str]:
        """A crisp 22% square corner loupe crop from a card's full-res image, ETag-cached."""
        if side not in ("front", "back"):
            raise ApiError("side: front or back")
        if corner not in ("tl", "tr", "bl", "br"):
            raise ApiError("corner: tl, tr, bl or br")
        _, rows = read_catalogue(self.library)
        row = next((other for other in rows if other["card_id"] == card_id), None)
        if row is None:
            raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
        relative = row.get(f"{side}_file") or ""
        if not relative:
            raise ApiError(f"Card {card_id} has no {side} image", HTTPStatus.NOT_FOUND)
        images = (self.library / "images").resolve()
        path = (self.library / relative).resolve()
        if not path.is_relative_to(images) or not path.is_file():
            raise ApiError("No such image", HTTPStatus.NOT_FOUND)
        tag = f'"{path.stat().st_mtime_ns}-corner-{corner}"'
        key = (str(path), tag)
        with self._thumbnails_lock:
            cached = self._thumbnails.get(key)
        if cached is not None:
            return cached, tag
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            w, h = rgb.size
            size = _corner_size(rgb)
            boxes = {
                "tl": (0, 0, size, size),
                "tr": (w - size, 0, w, size),
                "bl": (0, h - size, size, h),
                "br": (w - size, h - size, w, h),
            }
            crop = rgb.crop(boxes[corner])
            buffer = io.BytesIO()
            crop.save(buffer, "JPEG", quality=92)
        data = buffer.getvalue()
        with self._thumbnails_lock:
            if len(self._thumbnails) >= THUMBNAIL_CACHE_SIZE:
                self._thumbnails.clear()
            self._thumbnails[key] = data
        return data, tag

    def _resolve_card_image(self, rows: list[dict], card_id: str, side: str) -> tuple[dict, Path]:
        safe_id = _safe_card_id(card_id)
        if side not in ("front", "back"):
            raise ApiError("side: front or back")
        row = next((other for other in rows if other["card_id"] == safe_id), None)
        if row is None:
            raise ApiError(f"No card {safe_id}", HTTPStatus.NOT_FOUND)
        relative = row.get(f"{side}_file") or ""
        if not relative:
            raise ApiError(f"Card {safe_id} has no {side} image", HTTPStatus.NOT_FOUND)
        images = (self.library / "images").resolve()
        path = (self.library / relative).resolve()
        if not path.is_relative_to(images) or not path.is_file():
            raise ApiError("No such image", HTTPStatus.NOT_FOUND)
        return row, path

    def _rescan_images(self, group: list[dict], row: dict, side: str):
        """Read an explicitly linked rescan one face at a time, inside the library."""
        for peer in group:
            if peer is row or protection.held(peer):
                continue
            item = None
            if (peer.get("status") == capture.STATUS_OK and not capture.pair_flagged(peer)
                    and "may be of different cards" not in (peer.get("note") or "")
                    and not scan_backing.issue(peer) and intact_sources(self.library, peer)):
                with suppress(ApiError, OSError, ValueError):
                    _, path = self._resolve_card_image(group, peer["card_id"], side)
                    with Image.open(path) as photo:
                        dpi, known = card_dpi(peer, photo)
                        if known and not _overlay_conflict(peer, photo) and photo.getexif().get(274, 1) == 1:
                            item = photo.convert("RGB"), dpi, capture.is_cut_off(peer)
            yield item

    def _printed_copies(self, rows: list[dict], row: dict, digest: str):
        """Only a confirmed separate copy can be a reference for printed artwork."""
        def usable(r):
            return (not protection.held(r) and not capture.pair_flagged(r) and r.get("status") == capture.STATUS_OK
                    and r.get("sides") in capture.SIDES_KNOWN
                    and duplicates.original(r)
                    and "may be of different cards" not in (r.get("note") or ""))

        def copy_of(a, b):
            return a.get("duplicate") == duplicates.COPY and a.get("same_as") == b["card_id"]

        if not usable(row):
            return
        seen = {digest}
        for peer in rows:
            if (not usable(peer) or not (copy_of(peer, row) or copy_of(row, peer))
                    or any(row.get(k) and peer.get(k) and row[k] != peer[k]
                           for k in ("year", "brand", "card_number", "card_size"))):
                continue
            if (scan_backing.issue(peer) or not intact_sources(self.library, peer)
                    or rescan_center.group_disagreement(self.library, [row, peer])):
                continue
            with suppress(ApiError, OSError, ValueError):
                _, path = self._resolve_card_image(rows, peer["card_id"], "front")
                source = path.read_bytes()
                key = hashlib.sha256(source).hexdigest()
                if key not in seen:
                    with Image.open(io.BytesIO(source)) as photo:
                        if photo.getexif().get(274, 1) == 1:
                            seen.add(key)
                            yield peer["card_id"], photo.convert("RGB")
            if len(seen) >= 4:
                break

    def inspect_boundary(self, card_id: str, side: str, *, with_defects: bool = False) -> dict:
        """Keep ordinary overlays single-sided. Only the defect inspector needs the opposing face."""
        _, rows = read_catalogue(self.library)
        row, path = self._resolve_card_image(rows, card_id, side)
        if protection.check_image(self.library, rows, row):
            raise ApiError(protection.PAUSED)
        if scan_backing.issue(row) or not intact_sources(self.library, row):
            raise ApiError("Check the original pages and scanner resolution before measuring.", HTTPStatus.CONFLICT)
        source = path.read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        opposite = "back" if side == "front" else "front"
        with ExitStack() as faces, Image.open(io.BytesIO(source)) as image:
            beside = None   # (not read: its size and its resolution say how large the card is on this face)
            with suppress(ApiError, OSError):
                beside = faces.enter_context(Image.open(self._resolve_card_image(rows, card_id, opposite)[1]))
            if _overlay_conflict(row, image, beside if with_defects else None):
                raise ApiError(scan_backing.SCALE_ADVICE, HTTPStatus.CONFLICT)
            provisional = scans.scale_conflict(row, image, beside)
            dpi, known = card_dpi(row, image, beside)
            problem = ""
            if with_defects:
                paired = bool(row.get(f"{opposite}_file"))
                other = candidate = None
                with ExitStack() as stack:
                    if paired:
                        with suppress(ApiError, OSError):
                            _, opposite_path = self._resolve_card_image(rows, card_id, opposite)
                            other_source = opposite_path.read_bytes()
                            candidate = stack.enter_context(Image.open(io.BytesIO(other_source)))
                            candidate.load()
                            other = candidate
                            # at the scale of the face on screen, as measured_row has the back at that of the front
                            resolution, stated = card_dpi(row, candidate, image)
                            if side == "back":
                                known = stated
                            if abs((scale := dpi / resolution) - 1) > .03:
                                other = candidate.resize([round(length * scale) for length in candidate.size])
                    problem = evidence_checks.problem(self.library, rows, card_id, grading=True)
                    # Check native feed metadata before resampling so an unmeasured
                    # conflicting pair cannot emit a review limit or cross-side pairing.
                    feed_problem = pass_issue(image, candidate) if other is not None else ""
                    problem = problem or feed_problem
                    feed_conflict = bool(feed_problem)
                    provisional = provisional or feed_problem == "scale"
                    suspect = (feed_conflict or problem in ("pair", "alignment", scan_backing.POSITIONS)
                               or capture.pair_flagged(row) or "may be of different cards" in (row.get("note") or ""))
                    if other is not None:
                        suspect = suspect or source == other_source
                    at_front = None
                    if side == "back" and other is not None and other is not candidate and not suspect:
                        # (the saved limit has the back at the scale of the front, whichever is on screen)
                        at_front = defects.inspect(
                            image.resize([round(length * (resolution / dpi)) for length in image.size]), resolution,
                            side, capture.is_cut_off(row), candidate, suspect_pair=suspect)["defects"]
                    # same_card follows explicit rescan decisions only. A shared
                    # code, fingerprint or separate copy is never a repeat.
                    group = same_card(rows).get(card_id, [])
                    rescans = None
                    if (group and not suspect and row.get("status") == capture.STATUS_OK
                            and any(r.get("duplicate") != duplicates.RESCAN for r in group)):
                        peers = [r for r in group if not protection.held(r)]
                        if disagreement := rescan_center.group_disagreement(self.library, peers):
                            rescans = [None] * (len(peers) - 1)
                            problem = problem or disagreement
                            if disagreement == "alignment":
                                suspect = True
                        else:
                            rescans = self._rescan_images(group, row, side)
                    profile = None
                    if (side == "front" and other is not None and not suspect and not group
                            and row.get("status") == capture.STATUS_OK and row.get("sides") == capture.SIDES_CHECKED):
                        profile = scanner_bands.lookup(self.library, row, digest)
                    checked = (side == "front" and not suspect and (not paired or other is not None)
                               and row.get("status") == capture.STATUS_OK and row.get("sides") in capture.SIDES_KNOWN)
                    copies = list(self._printed_copies(rows, row, digest)) if checked else []
                    held = (provisional or duplicates.pending(row) or miscut.held(row)
                            or confidence.capture_issue(row) or problem)
                    result = defects.inspect(image, dpi, side, capture.is_cut_off(row), other,
                                             missing_pair=paired and other is None, suspect_pair=suspect,
                                             rescans=rescans, profile=profile, copies=copies,
                                             with_severity=checked, with_recovery=checked, limits_of=at_front,
                                             projection_held=bool(held), review_source=row)
                    if not known and result["defects"]["ceiling"] == 10:
                        # The saved limit is a 9 as well: see ``app_cards.measured_row``.
                        result["defects"].update(ceiling=9, limiters=[
                            {"side": None, "metric": "resolution", "location": ""}])
                    pair = result["defects"]["duplex"]
                    # Recovery shows native back crops even when there is too little
                    # evidence to register the two faces against each other.
                    if other is not None and ("options" in pair or "recovery" in result["defects"]):
                        pair["other_sha256"] = hashlib.sha256(other_source).hexdigest()
                    if other is not None and "options" in pair:
                        hashes = {side: digest, opposite: pair["other_sha256"]}
                        duplex_index.apply_hint(self.library, row, hashes, pair)
                    if checked:
                        report = result["defects"]
                        report["lines"] = line_evidence.inspect(image, other, dpi, report, copies)
                        report["texture"] = texture.inspect(image, other, dpi, pair, report["lines"], copies)
                        if "severity" in report:
                            report["severity"]["sites"] = severity.review_sites(report["lines"], report["texture"], dpi)
            else:
                result = condition.inspect_boundary(image, dpi, side, capture.is_cut_off(row))
            if "confirmed_corners_seen" in result:
                result["corners_seen"] = result["confirmed_corners_seen"]
            if provisional:
                result["scale_warning"] = scan_backing.SCALE_ADVICE
            elif known and result.get("cut_edge") and digest == row.get(side + "_crop_sha256"):
                note = scan_backing.held_edge_note(row, side, scans.feed_edge(image), result)
                if note and not with_defects:
                    problem = evidence_checks.problem(self.library, rows, card_id, grading=True)
                    if not problem and beside is not None:
                        problem = pass_issue(image, beside)
                if note and not problem:
                    result["feed_review"] = note
            review = boundary_reviews.load(self.library, card_id, side, digest, image.size)
            return result | {"corner_size": _corner_size(image), "image_sha256": digest,
                             "review": review,
                             "comparison": boundary_reviews.compare(review, result) if review else None}

    def card_evidence(self, card_id: str, side: str) -> dict:
        """Only build the extended evidence when a collector asks to inspect a face."""
        context = identity_review.comparison_version(self.library, read_catalogue(self.library)[1], card_id)
        view = self.inspect_boundary(card_id, side, with_defects=True)
        if warning := view.get("scale_warning"):
            raise ApiError(warning, HTTPStatus.CONFLICT)
        report = card_evidence.project(view)
        saved = finding_reviews.load(self.library, card_id, side, report["image_sha256"])
        _, current = read_catalogue(self.library)
        if context != identity_review.comparison_version(self.library, current, card_id):
            raise ApiError("The scans changed during inspection. Reload the findings.", HTTPStatus.CONFLICT)
        return finding_reviews.present(report, saved, context)

    def review_finding(self, card_id: str, body: dict) -> dict:
        finding_reviews.validate(body)
        # Verify the location outside the lock. A subsequent rotate/swap must
        # invalidate the review before it can be written to the new image.
        context = identity_review.comparison_version(self.library, read_catalogue(self.library)[1], card_id)
        report = self.card_evidence(card_id, body["side"])
        with self.lock:
            _, rows = read_catalogue(self.library)
            if context != identity_review.comparison_version(self.library, rows, card_id):
                raise ApiError("The scans changed. Reload the findings before reviewing.", HTTPStatus.CONFLICT)
            _, path = self._resolve_card_image(rows, card_id, body["side"])
            verify = _review_guard(self.library, rows, {card_id})
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            return finding_reviews.save(self.library, card_id, digest, report, body, before_save=verify)

    def save_boundary_review(self, card_id: str, body: dict) -> dict:
        side = body.get("side")
        with self.lock:
            _, rows = read_catalogue(self.library)
            row, path = self._resolve_card_image(rows, card_id, side)
            if protection.check_image(self.library, rows, row):
                raise ApiError(protection.PAUSED)
            verify = _review_guard(self.library, rows, {card_id})
            source = path.read_bytes()
            with Image.open(io.BytesIO(source)) as image:
                return boundary_reviews.save(self.library, card_id, side, source, image.size, body, before_save=verify)

    def inspect_card(self, card_id: str) -> dict:
        """Measure pixel border geometry and centering ratios on a card's front image."""
        _, rows = read_catalogue(self.library)
        row, path = self._resolve_card_image(rows, card_id, "front")
        with Image.open(path) as front:
            width, height = front.size
            if protection.check_image(self.library, rows, row):
                return {"measured": False, "width": width, "height": height,
                        "protection": row.get("protection") or protection.REUSED}
            if miscut.held(row):
                return {"measured": False, "width": width, "height": height, "miscut": row["miscut"]}
            if scan_backing.issue(row) or not intact_sources(self.library, row):
                raise ApiError("Check the original pages and scanner resolution before measuring.", HTTPStatus.CONFLICT)
            if scans.scale_conflict(row, front) or evidence_checks.inconsistent_scale(self.library, row):
                raise ApiError(scan_backing.SCALE_ADVICE, HTTPStatus.CONFLICT)
            # A saved combined ratio can be in another pass's orientation. A
            # legacy warning prompts a fresh check, never a copied edge label.
            clipped = capture.is_cut_off(row) or row.get("centering_cropped") or row.get("centering_inferred")
            candidates = scan_start_candidates(front) if clipped else ()
            start = candidates[0] if candidates else ""
            if len(candidates) > 1:
                measured, plan, check = condition.resolve_tied_front(front, candidates, include_review=True)
            else:
                measured, plan = measure_scan(front, start, for_review=True)
                check = print_frame.check_front(front, plan, candidates, measured)
            # An unresolved landmark can invalidate a saved ratio even when
            # there is no trustworthy outline to draw over the image.
            extra = {"print_frame": check} if check and (check.get("paths") or check.get("conflict")) else {}
            if (check and check.get("conflict") and not check.get("paths")
                    and "front" in (row.get(scan_backing.PRINT_CONFLICT) or "").split("|")):
                # Keep a known hold explicit without publishing an empty guide
                # as a frame. A newly found conflict must still reach old clients.
                extra = {scan_backing.PRINT_CONFLICT: "front"}
            if len(candidates) > 1 and (measured is None or measured.landmark_conflict
                                        or (check and check.get("conflict"))):
                result = {"measured": False, "width": width, "height": height, "uncertain_edge": True}
                return result | extra
            if (measured is not None and measured.visible and not measured.landmark_conflict
                    and not (check and check.get("conflict"))):
                left_ratio = round(Centering._shares(*measured._sides())[0], 1)
                top_ratio = round(Centering._shares(*measured._ends())[0], 1)
                result = {
                    "measured": True,
                    "width": width,
                    "height": height,
                    "observed_borders": True,
                    **measured.visible.guides(front.size, plan),
                    "left_right": measured.left_right,
                    "top_bottom": measured.top_bottom,
                    "left_ratio": left_ratio,
                    "top_ratio": top_ratio,
                }
                if len(candidates) > 1:
                    result["uncertain_edge"] = True
                elif start:
                    result["feed_edge"] = start
                    if measured.made_up:
                        result["inferred_edge"] = measured.made_up
                    elif measured.cropped:
                        result["cropped_edge"] = measured.cropped
                if measured.framed:
                    result["framed"] = True
                return result | extra
        return {"measured": False, "width": width, "height": height, **extra}

    def submission_csv(self) -> bytes:
        """Export all non-rescan cards triaged as ``submit`` as a PSA submission CSV."""
        _, rows = read_catalogue(self.library)
        holds = evidence_checks.holds(self.library, rows, grading=True)
        queued = {r["card_id"] for r in rows if r.get(TRIAGE_COLUMN) == "submit"}
        copies = copy_positions.Inventory(self.library, rows, queued)
        queued.update(r["card_id"] for r in copies.rows if r.get(TRIAGE_COLUMN) == "submit")
        records = specimens.projections(self.library, rows, selected=queued)
        price_issues = prices.price_issues(self.library, rows, holds=holds)
        photos = photo_groups(rows)
        fee = self.settings()["fee"]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=SUBMISSION_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for row in copies.rows:
            if not duplicates.original(row):
                continue
            record = records.get(row["card_id"])
            if row.get(TRIAGE_COLUMN) != "submit" or (record and record.status == "submitted"):
                continue
            row = for_review(prices.checked_quote(row, price_issues), holds.get(row["card_id"], ""))
            if row["card_id"] in photos:
                row = row | {"capture_source": "photo"}
            scanned = prices.scan_grade(row)
            limit = f"At most {scanned} from visible areas." if scanned is not None else ""
            if limit and (issue := confidence.ai_issue(row)):
                # A bare number in a spreadsheet could be read as a grade on an incomplete scan.
                limit += f" AI grading paused. {issue.advice}"
                scanned = None
            paused = (miscut.held(row) or protection.held(row)
                      or "front" in scan_backing.FRAME_RECHECKS.get(row.get(scan_backing.RECHECK), ()))
            judged = prices.judged_grade(row)
            reason = prices.submission_hold(row, judged)
            if row["card_id"] in copies.blocked:
                scanned, limit, reason = None, "", copies.blocked[row["card_id"]]
            if record and record.conflict:
                scanned, limit, reason = None, "", record.conflict
            if reason:
                judged = None
            elif not prices._price(row, "price_ungraded"):
                reason = "An ungraded price is needed to compare the gain after fees."
            gain = prices._quoted_gain(row, judged, fee)
            basis = ""
            if judged:
                basis = "Owner grade" if prices.own_grade(row) else "AI estimate"
            writer.writerow({
                "card_id": row.get("card_id", ""),
                "batch": row.get("batch", ""),
                "year": row.get("year", ""),
                "brand": row.get("brand", ""),
                "card_number": row.get("card_number", ""),
                "player": row.get("player", ""),
                "scan_grade": "" if scanned is None else str(scanned),
                "scan_limit": limit,
                "judged_basis": basis,
                "centering_left_right": "" if paused else row.get("centering_left_right", ""),
                "centering_top_bottom": "" if paused else row.get("centering_top_bottom", ""),
                "price_ungraded": (prices.display_amount(row["price_ungraded"])
                                   if prices._price(row, "price_ungraded") else ""),
                "submission_note": reason,
                "judged_grade": str(judged[0]) if judged else "",
                "judged_price": f"{judged[1]:.2f}" if judged else "",
                "est_fee": f"{fee:.2f}",
                "est_net_gain": f"{gain:.2f}" if gain is not None else "",
                "note": row.get("note", ""),
            })
        return output.getvalue().encode("utf-8")

    # ---- changes to one card

    def _review_details(self, rows, cards, copies, holds, shared, notices, *, catalogue_rows=None, retained=None):
        """Apply the same holds and actions to a complete snapshot or one replacement card."""
        records = measurement_review.queue_records(self.library)
        identities = identity_review.queue(self.library, rows, cards, guide=getattr(self, "guide_at_hand", None),
                                           shared=shared, notices=notices, catalogue_rows=catalogue_rows)
        for view in cards:
            if notice := notices.get(view["card_id"]):
                view.update(notice.detail())
        rescans = rescan_center.center(rows, cards, records, library=self.library, catalogue_rows=catalogue_rows)
        for saved, view in zip(rows, cards, strict=True):
            copies.explain(view, saved)
        checks = repairs.queue(rows, identities, holds=holds, shared=shared)
        flagged = {item["card_id"] for item in checks if item["kind"] == "pair"}
        for view in cards:
            if view["card_id"] in flagged:
                grade_explanation.require_pair(view)
        if retained:
            # Show the previously saved observations only after the grade,
            # price, and rescan decisions have been made on the held view.
            for saved, view in zip(rows, cards, strict=True):
                cid = saved["card_id"]
                if (cid in retained and cid == view["card_id"] and cid not in flagged
                        and holds.get(cid) == scan_backing.RECHECK and not miscut.held(saved)
                        and not view.get("position_conflict") and not view.get("protection")):
                    if len(scan_backing.receipt_parts(saved.get(scan_backing.MEASURE_MEDIA))) > 1:
                        # Only a current joint receipt can retain shared warnings.
                        # The held grade, measurements and prices remain unchanged.
                        for key in scan_backing.REVIEW_SIGNALS:
                            if saved.get(key):
                                view[key] = saved[key]
                        if (advice := scan_backing.review_advice(saved)) and view.get("grade_review"):
                            view["grade_review"]["limiter"] = advice
                    else:
                        view["measurement_history_only"] = True
                        for key in ("corners_seen", "back_corners_seen", "centering_worst"):
                            view[key] = saved.get(key, "")
        return cards, records, identities, rescans, checks

    def _card_result(self, row: dict, rows: list[dict]) -> dict:
        """Keep the copy label and any protected findings when the UI replaces a single row."""
        settings = self.settings()
        cid = row["card_id"]
        direct = activity.shared_issues(self.library, rows)
        shared = set(direct)
        pages = evidence_checks.review_pages(self.library, rows)
        unique = len({r["card_id"] for r in rows}) == len(rows)
        disputed = duplicates.linked_owners(rows, pages[0]) if unique else None
        notices = identity_review.review_notices(self.library, rows, direct=direct, disputed=disputed)
        # A repeated-file hint needs the first matching scan and every exclusion
        # in catalogue order. Ordinary edits only need grades for the edited card.
        compare = row.get("same_as") and not row.get("duplicate") and not duplicates.pending(row)
        retained = set()
        owners = duplicates.linked_owners(rows, {cid})
        holds = evidence_checks.holds(self.library, rows, None if compare else owners, grading=True,
                                     shared_images=shared, retained=retained, pages=pages)
        hold = holds.get(cid, "")
        copies = copy_positions.Inventory(self.library, rows, {cid})
        current = next((r for r in copies.rows if r["card_id"] == cid), row) if copies.plans else row
        # The feeder warning also depends on quotes on other passes of this physical copy.
        # Use the same dispute checks for both projections as the full catalogue.
        relevant = [r for r in rows if r["card_id"] in owners]
        issues = prices.price_issues(self.library, relevant, holds=holds, catalogue_rows=rows)
        view = card_view(current, settings, load_places(rows, self.library), finest_scans(copies.rows),
                         has_photo=cid in photo_groups(copies.rows),
                         price_issues=issues, hold=hold)
        specimens.enrich(self.library, rows, [view], settings, price_issues=issues)
        self._review_details([row], [view], copies, holds, shared, notices, catalogue_rows=rows, retained=retained)
        if compare and (other := duplicates.file_comparisons(rows, holds=holds).get(cid)):
            view["same_files_as"] = other
        return view

    def _edit(self, card_id: str, change, new_code: bool = False, request_link: bool = False,
              *, title="Edited card", version=None, separate=False, mark_protected=False,
              identity_edit=False, mark_both=False, grading_choice=False) -> dict:
        """Apply ``change`` to the row of a card and save the catalogue. Returns the row.

        ``new_code`` says that the card's code may have changed, and with it which cards are the same.
        """
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((row for row in rows if row["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            activity.check_version(row, version, lambda: self._card_result(row, rows))
            check_review = (_review_guard(self.library, rows, {card_id}, grading_choice=True)
                            if grading_choice else None)
            owners = set()
            if identity_edit:
                owners = identity_review.linked_owners(rows, {card_id})
                activity.require_unshared(self.library, rows, owners)
                identity_review.require_reader_pages(self.library, rows, owners)
                if any(peer["card_id"] != card_id and peer["card_id"] in owners and (
                        capture.pair_flagged(peer) or match_evidence.pair_hold(peer)
                        or identity_review.needs_pair_check(self.library, peer)) for peer in rows):
                    raise ApiError("Check the linked scan pair in Identify cards before editing this identity.",
                                   HTTPStatus.CONFLICT)
            if not mark_protected:
                copy_positions.check_change(self.library, rows, {card_id})
            was_triage = row.get(TRIAGE_COLUMN)
            before = same_card(rows)
            protected_before = set(protection.shared(self.library, rows)) if before else set()
            m_before = measurement_group_ids(self.library, rows, protected=protected_before) if before else {}
            before_rows = [dict(r) for r in rows] if before else []
            prior = {s["card_id"]: dict(s) for s in before.get(card_id, ()) if duplicates.original(s)}
            before_quotes = {other["card_id"]: _guide_quote(other) for other in before.get(card_id, [row])}
            was_cut = capture.is_cut_off(row)
            was_disputed = capture.pair_flagged(row)
            previous_cut = row.get("miscut", "")
            was_protected = protection.held(row)
            previous_protection = row.get("protection")
            row_before = dict(row)
            shared_before: set[str] | None = None
            distinct = set()
            if separate and row.get("same_as"):
                shared_before = activity.shared_images(self.library, rows)
                distinct = identity_review.linked_owners(rows, {card_id}) - shared_before
                rescan_center.check_separate(self.library, row, rows)
            change(row)
            protection_changed = was_protected != protection.held(row)
            # An exchanged photo can be the only protected face on a
            # manually held card. An unrelated edit must keep that scope.
            broadened = mark_both and bool(row.get("protected_input_sha256") or row.get("protected_pair_sha256"))
            protection_updated = protection.held(row) and (row["protection"] != previous_protection or broadened)
            if (protection_changed or protection_updated) and (
                not intact_sources(self.library, row_before) or not intact_measure_media(self.library, row_before)
            ):
                raise ApiError("Restore the saved scan before changing protection.", HTTPStatus.CONFLICT)
            if protection_changed or protection_updated:
                for field in ("protected_input_sha256", "protected_pair_sha256"):
                    if row.get(field):
                        row[field] = ""
            repeated = set()
            if protection_updated:
                repeated = protection.mark_repeats(self.library, rows, {card_id}) or set()
            elif previous_protection == protection.REUSED and not protection.held(row):
                if owner := protection.shared(self.library, rows).get(card_id):
                    raise ApiError(f"Check the protected image on {owner} before marking this copy loose.",
                                   HTTPStatus.CONFLICT)
            newly_protected = repeated | ({card_id} if protection_changed and protection.held(row) else set())
            derived = protection.derived_peers(self.library, rows, newly_protected, groups=before)
            protection.withdraw_measurements(
                rows, newly_protected | derived | ({card_id} if protection_changed or protection_updated else set()))
            queued = row.get(TRIAGE_COLUMN) == "submit" != was_triage
            duplicates.take_back(rows)
            if new_code:
                duplicates.mark_same_codes(rows)
            after = same_card(rows)
            sep_derived, departed_protected = protection.separated_derived_peers(
                self.library, before_rows, rows, before, after, protected_before=protected_before)
            if sep_derived:
                protection.withdraw_measurements(rows, sep_derived)
                derived |= sep_derived
            if row.get("miscut", "") != previous_cut:
                for other in after.get(card_id, []):
                    if other is not row:
                        prices.set_cut(other, row["miscut"], self.library)
            if request_link:
                joined = rescan_center.request_links(self.library, rows, [row])
                if joined:
                    run = rescan_center.commit_links(self, columns, rows, joined)
                    return self._card_result(row, rows) | {"measurement_run": run, "activity_id": run["activity_id"]}
            recheck = set(derived)
            unprotected = protection_changed and not protection.held(row)
            if (not protection.held(row) and (was_cut != capture.is_cut_off(row)
                    or (was_disputed != capture.pair_flagged(row) and card_id in after))):
                recheck.update(scan["card_id"] for scan in after.get(card_id, [row]))
            protected_after = (set(protection.shared(self.library, rows))
                               if (protection_changed or protection_updated) else set(protected_before))
            m_after = measurement_group_ids(self.library, rows, protected=protected_after) if after else {}
            changed_groups = [
                other for other in rows
                if other["card_id"] in recheck
                or ([scan["card_id"] for scan in before.get(other["card_id"], [])]
                    != [scan["card_id"] for scan in after.get(other["card_id"], [])]
                    and m_before.get(other["card_id"], []) != m_after.get(other["card_id"], []))
            ]
            measured = set()
            disputed_after = set()
            pre_files, intact_rows = None, ()
            if changed_groups or unprotected or distinct:
                if shared_before is None:
                    shared_before = activity.shared_images(self.library, rows)
                changed_ids = {r["card_id"] for r in changed_groups}
                # A collector may report a clipped edge on a repeat even
                # when a disputed original rules out a new assessment.
                if (not was_cut and capture.is_cut_off(row) and not protection_changed and not derived
                        and row.get("duplicate") == duplicates.RESCAN and card_id in changed_ids
                        and card_id in identify_media.disputed_pages(self.library, rows)):
                    affected = identity_review.linked_owners(rows, {card_id})
                    _withdraw_disputed_turn(rows, affected, {card_id}, approved_turns(self.library, rows, {card_id}))
                    changed_ids -= affected
                if (separate or newly_protected) and (changed_ids or distinct):
                    disputed_after = identify_media.disputed_pages(self.library, rows)
                    if changed_ids and disputed_after:
                        changed_ids = _withdraw_disputed(
                            self.library, rows, changed_ids, disputed_after,
                            protected=protected_after, derived=derived)
                snapshot_targets = (
                    distinct | identity_review.linked_owners(rows, changed_ids | ({card_id} if unprotected else set()))
                ) - shared_before
                pre_files, intact_rows = media_guard_state(self.library, rows, snapshot_targets)
                if changed_ids:
                    by_id = {r["card_id"]: r for r in rows}
                    # Preserve an independent first-pass review. Never reinstate
                    # measurements that used a newly protected face.
                    keep = {cid for cid in changed_ids
                            if (old := prior.get(cid)) and cid not in shared_before
                            and cid not in derived
                            and measurement_review.independent_review(self.library, old, by_id[cid])}
                    remeasure_groups(
                        self.library, rows, changed_ids, preserve=keep,
                        protected=protected_after, altered=derived)
                    measured = identity_review.measured_targets(rows, changed_ids, shared_before) - protected_after
                if unprotected and card_id not in measured and card_id not in changed_ids:
                    # A protection correction may stand on its own. A
                    # disputed pairing must not trigger a fresh grade.
                    if (card_id not in protected_after
                            and card_id not in identify_media.disputed_pages(self.library, rows)):
                        measure_centering(self.library, [row], [], shared=shared_before, protected=protected_after)
                        if (card_id not in shared_before and row.get("front_file")
                                and not capture.pair_flagged(row) and not match_evidence.pair_hold(row)):
                            measured.add(card_id)
            repriced = {
                other["card_id"] for other in after.get(card_id, [row])
                if (quote := _guide_quote(other)) and quote != before_quotes.get(other["card_id"], ())
            }
            guarded = set(owners)
            if measured:
                # measure_centering excludes pre-existing shared files. A
                # note or protection repair can refresh the independent
                # first pass without certifying the shared rescan.
                guarded.update(identity_review.linked_owners(rows, measured) - shared_before)
            if separate and distinct:
                guarded.update(distinct - disputed_after)
            if identity_edit:
                guarded.update(identity_review.linked_owners(rows, {card_id}))
            if repriced:
                guarded.update(identity_review.linked_owners(rows, repriced))
            verify = identity_review.commit_guard(
                self.library, rows, guarded, review_pages=True, distinct=distinct,
                files=pre_files, intact=intact_rows, extra=check_review)
            stale_subjects = (
                protection.stale_request_targets(
                    self.library, before, departed_protected, sep_derived, clear_protected=False)
                if (departed_protected or sep_derived) else set()
            )
            review_cb = None
            if queued or departed_protected or sep_derived:
                def review_cb(db):
                    if queued:
                        storage.queued_again({card_id})(db)
                    if departed_protected or sep_derived:
                        protection.clear_stale_requests(
                            self.library, db, before, departed_protected, sep_derived, clear_protected=False)
            change_id = activity.commit(self.library, title, (columns, rows), focus=card_id,
                                        subjects=sorted(stale_subjects),
                                        review=review_cb,
                                        before_commit=verify)
            # Offline review uses these edits without maintaining a web display.
            display = getattr(self, "_display", None)
            updated = display.edited(self, rows, row_before, row, change_id) if display is not None else None
            return (updated or self._card_result(row, rows)) | {"activity_id": change_id}

    def update_card(self, card_id: str, changes: dict) -> dict:
        changes = dict(changes)
        version = changes.pop("_version", None)
        unknown = set(changes) - set(EDITABLE_FIELDS)
        if unknown or not changes:
            raise ApiError(f"Cannot change: {', '.join(sorted(unknown)) or 'nothing given'}")
        cleaned = {field: clean_field(field, value) for field, value in changes.items()}
        identity_edit = any(k in cleaned for k in (*CODE_FIELDS, "team", "player_position"))
        request_link = cleaned.get("duplicate") == duplicates.RESCAN
        if request_link:
            del cleaned["duplicate"]
            if any(field in cleaned for field in CODE_FIELDS):
                raise ApiError("Save the corrected identity before marking this as a rescan.")

        def change(row: dict) -> None:
            if "duplicate" in changes and duplicates.pending(row):
                raise ApiError("Confirm this scan in Rescan Center.", HTTPStatus.CONFLICT)
            if cleaned.get(TRIAGE_COLUMN) == "submit" and card_id in specimens.at_psa(
                    self.library, read_catalogue(self.library)[1]):
                raise ApiError(specimens.AT_PSA, HTTPStatus.CONFLICT)
            # Even a single identity edit changes the draft signature. Check the saved
            # evidence first, before losing either the warning or the collector's draft.
            if identity_edit and (
                    match_evidence.pair_hold(row) or identity_review.needs_pair_check(self.library, row)):
                raise ApiError("Check both scans in Identify cards before saving these details.",
                               HTTPStatus.UNPROCESSABLE_ENTITY)
            if "note" in cleaned:
                capture_quality.retain_pair_warning(row)
                # A later note is not an observation from the scanner. Remember the
                # original feed condition until the collector restores it.
                initial = row.get("feed_cut_before_edit") or ("cut" if capture.is_cut_off(row) else "clear")
                if (initial == "cut") != capture.reported_cut(row | cleaned):
                    row["feed_cut_before_edit"] = initial
                elif row.get("feed_cut_before_edit"):
                    row["feed_cut_before_edit"] = ""
            editing_prices = any(field in cleaned for field in prices.PRICE_FIELDS)
            if "miscut" in cleaned:
                # Clearing a flag and entering a price in one edit must not
                # turn newly retrieved guide quotes into hand-entered prices.
                prices.set_cut(row, cleaned["miscut"], self.library, refresh_prices=not editing_prices)
            if editing_prices:
                # The catalogue records one source per ladder. Only keep prior hand entries
                # when a collector starts a manual quote, even during an identity correction.
                prices.forget_prices(row)
            row.update(cleaned)
            if editing_prices:
                entered = any(row.get(field) for field in prices.PRICE_FIELDS)
                row.update(price_product=prices.BY_HAND if entered else "", price_note="", price_binding="",
                           priced_at=datetime.date.today().isoformat() if entered else "")
            if any(field in cleaned for field in CODE_FIELDS):
                # it is another card now: the prices that were looked up were of the card it was taken for
                prices.forget_prices(row)
                # Both editors send only changed fields. Correcting a name or number
                # protects it from future reads without selecting the reader's set.
                if "brand" not in cleaned and row.get("brand") and not sets.chosen_set(row):
                    row["inherited_set"] = "yes"
                elif row.get("inherited_set"):
                    row["inherited_set"] = ""
                # ... and reading the cards again leaves alone what you put right
                row[identify.READ_BY_COLUMN] = identify.BY_HAND
                if row.get(reader_images.MEDIA):
                    row[reader_images.MEDIA] = ""
                row["card_code"] = identify.card_code(*(row.get(field) or "" for field in CODE_FIELDS))
                # the card has been looked at: what the model could not read no longer needs a look
                row["identify_note"] = "" if row["card_code"] else "year, maker, card number or player is missing"
                if (row.get("read_warning") or "").startswith(prices.NOTE_PRODUCT):
                    row["read_warning"] = ""
                if row["card_code"] and row.get("inherited_set"):
                    if warning := sets.product_warning(row, sets.load_checklist(self.library)):
                        row.update(card_code="", identify_note=warning)
                row[identify.ALERT_COLUMN] = (identify.alert_for(row, identify.load_watchlist(self.library))
                                              if row.get("player") else "")
                # Immediately look up the corrected card in the local price guide if present
                if row["card_code"] and not editing_prices:
                    prices.price_row(row, self.library)
        new_code = any(field in cleaned for field in CODE_FIELDS)
        title = ("Updated card protection" if "protection" in changes else
                 "Corrected identity" if new_code else "Changed copy decision" if "duplicate" in changes else
                 "Edited prices" if set(cleaned) & {*prices.PRICE_FIELDS, "value"} else "Edited card")
        mark_only = changes.keys() == {"protection"} and protection.held(cleaned)
        return self._edit(card_id, change, new_code=new_code, request_link=request_link, title=title, version=version,
                          separate="duplicate" in cleaned, mark_protected=mark_only, identity_edit=identity_edit,
                          mark_both=cleaned.get("protection") == protection.MANUAL,
                          grading_choice=bool(cleaned.get("own_grade")) or cleaned.get(TRIAGE_COLUMN) == "submit")

    def device_read_card(self, card_id: str, reading: dict, *, library_key: str | None = None,
                         observed: reader_images.ReadPair | None = None) -> dict:
        """Save an on-device (iPhone/Mac) fallback read for one card.

        Unlike ``update_card``, this marks ``read_by`` with the device name (never ``"hand"``),
        preserves an optional ``identify_note`` for uncertain matches, never overwrites a card
        already corrected by hand, and optionally turns scans upright in one atomic step.
        """
        if "review_only" in reading:
            return identity_review.stage_device_pair(self, card_id, reading, library_key, observed=observed)
        allowed = (*CODE_FIELDS, "team", "player_position", "identify_note", "read_by", "evidence",
                   "front_rotation", "back_rotation", "_version")
        unknown = set(reading) - set(allowed)
        if unknown or not set(reading) - {"_version"}:
            raise ApiError(f"Cannot apply device read: {', '.join(sorted(unknown)) or 'nothing given'}")
        if "_version" in reading and (not isinstance(reading["_version"], str) or not reading["_version"]):
            raise ApiError("Refresh the card before saving this reading.", HTTPStatus.CONFLICT)

        cleaned: dict[str, str] = {}
        for field in (*CODE_FIELDS, "team", "player_position"):
            if field in reading:
                cleaned[field] = clean_field(field, reading[field])
        proof = reading.get("evidence", {})
        if not isinstance(proof, dict) or (proof and (
                not all(isinstance(proof.get(k), str) and len(proof[k]) <= MAX_FIELD_LENGTH
                        for k in ("front", "back", "number", "warning"))
                or not all(isinstance(proof.get(k), bool) for k in ("sure", "twin"))
                or not all(cleaned.get(k) for k in CODE_FIELDS))):
            raise ApiError("Check the front and back readings.")
        raw_note = reading.get("identify_note")
        note = ""
        if raw_note is not None:
            if not isinstance(raw_note, str):
                raise ApiError("identify_note: a text is expected")
            note = " ".join(raw_note.split())
            if len(note) > MAX_FIELD_LENGTH:
                raise ApiError(f"identify_note: at most {MAX_FIELD_LENGTH} characters")

        raw_by = reading.get("read_by")
        if raw_by is None or raw_by == "":
            read_by = "device"
        elif not isinstance(raw_by, str):
            raise ApiError("read_by: a text is expected")
        else:
            read_by = " ".join(raw_by.split())[:40] or "device"
        if read_by.lower() == identify.BY_HAND:
            read_by = "device"

        rotations: dict[str, int] = {}
        for side in ("front", "back"):
            key = f"{side}_rotation"
            if key in reading and reading[key] not in (None, "", 0, "0"):
                try:
                    deg = int(reading[key])
                except (TypeError, ValueError) as error:
                    raise ApiError(f"{key}: 0, 90, 180 or 270") from error
                if deg not in (0, 90, 180, 270):
                    raise ApiError(f"{key}: 0, 90, 180 or 270")
                if deg:
                    rotations[side] = deg

        rotated = False
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            activity.check_version(row, reading.get("_version"), lambda: self._card_result(row, rows))
            scope = identity_review.reader_scope(rows, row)
            identity_review.check_reader_positions(self.library, rows, row)
            owners = identity_review.linked_owners(rows, scope)
            activity.require_unshared(self.library, rows, owners)
            identity_review.require_reader_pages(self.library, rows, owners)
            if observed:
                observed.check()
            if row.get(identify.READ_BY_COLUMN) == identify.BY_HAND:
                return self._card_result(row, rows)
            if capture.pair_flagged(row):
                raise ApiError(capture_quality.PAIR, HTTPStatus.CONFLICT)
            if issue := identity_review.reader_group_issue(self.library, rows, row):
                raise ApiError(issue, HTTPStatus.CONFLICT)
            if identity_review.broken_reader_groups(self.library, rows, scope, allow_repeat={card_id}):
                raise ApiError("Check the images and originals for every linked scan before saving this reading.",
                               HTTPStatus.CONFLICT)
            if not intact_sources(self.library, row) or not intact_measure_media(self.library, row):
                raise ApiError("Restore both original images before saving this reading.", HTTPStatus.CONFLICT)
            if card_id in identity_drafts.held_ids(self.library, [row]):
                raise ApiError("This card is in Identification. Confirm or edit the suggestion there.",
                               HTTPStatus.CONFLICT)

            # A ReadPair tracks its own images through turns. Front-only and
            # legacy reads need the same commit checks as the other passes.
            guarded_files = owners - {card_id} if observed or reader_images.managed_pair(row) else owners
            peer_files, peer_archives = media_guard_state(self.library, rows, guarded_files)
            if card_id in guarded_files and not any(r["card_id"] == card_id for r in peer_archives):
                raise ApiError("Restore the saved scan before reading it.", HTTPStatus.CONFLICT)

            def verify_device_group() -> None:
                identity_review.check_reader_positions(self.library, rows, row)
                if issue := identity_review.reader_group_issue(self.library, rows, row):
                    raise ApiError(issue, HTTPStatus.CONFLICT)

            def retire_unsupported_quote() -> None:
                # A repeat cannot validate an old quote when the guide has gained a competing edition.
                # Check the saved evidence independently of the incoming suggestion.
                if row.get("card_code") and row.get("price_product") and row["price_product"] != prices.BY_HAND:
                    checked = row.copy()
                    if prices.price_row(checked, self.library) and not checked.get("price_product"):
                        row.update(checked)
                        guarded = owners | identity_review.linked_owners(rows, scope)
                        activity.commit(
                            self.library, "Updated prices", (columns, rows), kind="prices", focus=card_id,
                            before_commit=identity_review.commit_guard(
                                self.library, rows, guarded, review_pages=True, observed=observed,
                                files=peer_files, intact=peer_archives, extra=verify_device_group),
                            after_record=observed.committed_images if observed else None)

            # Work on a copy until both faces and any local checklist agree with the proposed identity.
            candidate = row | cleaned | {"read_by": read_by, "identify_note": note}
            files = {key: row.get(key) for key in ("front_file", "back_file")}
            conflict = match_evidence.device_conflict(files | cleaned, proof, note)
            if not observed and reader_images.managed_pair(row):
                observed, repeated = reader_images.device_pair(self.library, row)
                if repeated:
                    conflict = match_evidence.REPEATED_FACE
            if (not conflict and proof and not proof["number"] and not proof["sure"] and not proof["warning"]
                    and not proof["twin"] and row.get("card_code")
                    and all(row.get(key) == cleaned.get(key) for key in CODE_FIELDS)):
                # A repeat proposing the exact saved identity without reading
                # the number has no new evidence, including about the size.
                retire_unsupported_quote()
                return self._card_result(row, rows)
            if proof:
                candidate["read_source"] = "device"
                note = match_evidence.apply_device(self.library, candidate, proof, note)
                candidate["identify_note"] = note
            elif not conflict and match_evidence.size_listings(candidate, sets.load_checklist(self.library)):
                conflict = match_evidence.SIZE_UNCONFIRMED
            new_code = identify.card_code(*(candidate.get(field) or "" for field in CODE_FIELDS))
            candidate["card_code"] = new_code
            if proof and not conflict:
                conflict = match_evidence.pair_hold(candidate)
                if not conflict and all(files.values()) and (proof["number"] or not row.get("card_code")):
                    checklist = sets.load_checklist(self.library)
                    listed = sets.as_listed(candidate, checklist)
                    conflict = match_evidence.pair_hold(candidate | listed)
                    # The device could read a year but explicitly had no list to verify the printing.
                    if (not proof["sure"] and "(not in set lists)" in (note or proof["warning"])
                            and not listed.get("card_code")):
                        conflict = conflict or match_evidence.SET_UNCONFIRMED
            if conflict:
                if duplicates.pending(row):
                    # This scan belongs to the copy comparison, outside the identification queue.
                    row.update(candidate, card_code="", read_warning=conflict, identify_note=note or conflict)
                    duplicates.hold(row, conflict)
                    prices.forget_prices(row)
                    guarded = owners | identity_review.linked_owners(rows, scope)
                    change = activity.commit(
                        self.library, "Check the scan pair", (columns, rows), focus=card_id,
                        before_commit=identity_review.commit_guard(
                            self.library, rows, guarded, review_pages=True, observed=observed,
                            files=peer_files, intact=peer_archives, extra=verify_device_group),
                        after_record=observed.committed_images if observed else None)
                    return self._card_result(row, rows) | {"activity_id": change}
                if row.get("card_code"):
                    retire_unsupported_quote()
                else:
                    identity_review.hold_device_read(self, row, reading, rotations, conflict,
                                                     snapshot=(columns, rows), observed=observed)
                raise ApiError(conflict + " Review this card in Identify cards.", HTTPStatus.CONFLICT)
            # Pair warnings above can still be recorded. Never adopt a reading,
            # rotate a face or price a directed scan against a different original.
            if duplicates.pending(row) and not identity_review._pending_target_valid(row, rows):
                raise ApiError("The selected original changed. Review both scans in Matches before reading.",
                               HTTPStatus.CONFLICT)
            if sets.weaker_printing(row, row | cleaned):
                retire_unsupported_quote()
                raise ApiError("This reading omits the saved series or printing. Correct the card by hand if needed.",
                               HTTPStatus.CONFLICT)
            if warning := sets.product_warning(row | cleaned, sets.load_checklist(self.library)):
                if row.get("card_code"):
                    retire_unsupported_quote()
                else:
                    identity_review.hold_device_read(self, row, reading, rotations,
                                                     snapshot=(columns, rows), observed=observed)
                raise ApiError(warning + " Review this card in Identify cards.", HTTPStatus.CONFLICT)

            known = row.get("card_code") or ""
            if proof and known and not proof["number"] and known != new_code:
                retire_unsupported_quote()
                raise ApiError("The card number could not be read on the back, so this card was not changed. "
                               "Correct it by hand, or add a clearer picture of the back.", HTTPStatus.CONFLICT)
            corroborated = any(row.get(k) for k in ("read_source", "read_front", "read_back", "read_number"))
            if known and ((not proof and corroborated)
                          or (proof and (match_evidence.weaker_read(row, candidate) or not proof["sure"]))):
                retire_unsupported_quote()
                return self._card_result(row, rows)

            approvals = approved_turns(self.library, rows, {card_id} if rotations else set())
            with activity.media(self.library, activity.image_paths([row], rotations), editing=rows) as saved:
                if rotations:
                    # Record the unturned pair on the candidate so row.update cannot overwrite its history.
                    page_history.remember(self.library, candidate)
                if observed:
                    observed.will_turn(saved, rotations, row)
                before_rows = [r.copy() for r in rows]
                previous_quote = prices.quote_identity(row)
                row.update(candidate)
                for side, deg in rotations.items():
                    rel = row.get(f"{side}_file") or ""
                    if not rel:
                        continue
                    path = self.library / rel
                    if not path.is_file():
                        continue
                    if not scanner_evidence.intact_crop(self.library, row, side):
                        raise ApiError("Restore the saved scan before turning it.", HTTPStatus.CONFLICT)
                    if observed:
                        capture.keep_original(self.library, rel)
                        observed.turn(rel, deg)
                    else:
                        _turn_with_receipt(self.library, row, rows, side, deg, saved, peer_files)
                    scanner_evidence.record_crop(self.library, row, side)
                    rotated = True

                row.update(identify.tidy(row))
                if observed and (new_code or (row.get(reader_images.MEDIA) and rotated)):
                    observed.record(row)
                elif row.get(reader_images.MEDIA) and rotated:
                    reader_images.bind(self.library, row)
                missing_msg = "year, maker, card number or player is missing"
                row["identify_note"] = note if note else ("" if new_code else missing_msg)
                row[identify.ALERT_COLUMN] = (identify.alert_for(row, identify.load_watchlist(self.library))
                                              if row.get("player") else "")
                if prices.quote_identity(row) != previous_quote:
                    prices.forget_prices(row)
                    if new_code:
                        prices.price_row(row, self.library)
                if observed and duplicates.pending(row):
                    # This was a local read of one selected second pass. Even an
                    # identical file pair cannot confirm which copy was handled.
                    duplicates.hold(row, "Compare both faces and wear. Confirm the physical copy before linking.")
                duplicates.mark_same_codes(rows)
                to_measure = reconcile_measurement_groups(self.library, before_rows, rows)
                if rotated:
                    m_after = measurement_group_ids(self.library, rows)
                    row["image_revision"] = uuid.uuid4().hex
                    grader.clear_grade_from_row(row)
                    if not observed:
                        peer_archives = _turned_sources(peer_archives, row)
                    to_measure.update(m_after.get(card_id, [card_id]) if not protection.held(row) else (card_id,))
                measured = set()
                if to_measure:
                    shared_before = activity.shared_images(self.library, rows)
                    additional = identity_review.measured_targets(rows, to_measure, shared_before) - owners
                    if additional:
                        extra_files, intact = media_guard_state(self.library, rows, additional)
                        peer_files.update(extra_files)
                        peer_archives += intact
                    remeasure_groups(self.library, rows, to_measure, turned_groups=approvals, prior=before_rows)
                    measured = identity_review.measured_targets(rows, to_measure, shared_before)
                guarded = owners | identity_review.linked_owners(rows, scope | measured)
                activity.commit(self.library, "Read card on device", (columns, rows), focus=card_id,
                                subjects=[card_id], images=saved,
                                before_commit=identity_review.commit_guard(
                                    self.library, rows, guarded, review_pages=True, observed=observed, edited=saved,
                                    files=peer_files, intact=peer_archives, extra=verify_device_group),
                                after_record=observed.committed_images if observed else None)
            if rotated:
                with self._thumbnails_lock:
                    self._thumbnails.clear()
            if proof and duplicates.pending(row) and new_code and not observed:
                rescan_center.join(self, Job("Check device read", False), only=card_id)
                _, rows = read_catalogue(self.library)
                row = next(r for r in rows if r["card_id"] == card_id)
            result = self._card_result(row, rows)
        self._wake.set()
        return result

    def rotate_card(self, card_id: str, side: str, degrees: int, version=None) -> dict:
        """Turn an image of a card clockwise by a quarter, half or three-quarter turn."""
        if side not in ("front", "back") or degrees not in (90, 180, 270):
            raise ApiError("side: front or back; degrees: 90, 180 or 270")

        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((row for row in rows if row["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            activity.check_version(row, version)
            copy_positions.check_change(self.library, rows, {card_id})
            # A turn rebinds the reader and remeasures both faces.
            guarded = identity_review.linked_owners(rows, {card_id})
            activity.require_unshared(self.library, rows, guarded)
            if not row.get(f"{side}_file"):
                raise ApiError(f"The card has no {side} image")
            files, intact = media_guard_state(self.library, rows, guarded)
            if (not any(r["card_id"] == card_id for r in intact) or not intact_measure_media(self.library, row)
                    or (not protection.held(row) and any(
                        not intact_measure_media(self.library, r)
                        for r in rows if r["card_id"] in guarded and not protection.held(r)))):
                raise ApiError("Restore the saved scan before turning it.", HTTPStatus.CONFLICT)
            identity_review.retain_pair_check(self.library, row)
            approvals = approved_turns(self.library, rows, {card_id})
            with activity.media(self.library, activity.image_paths([row], [side]), editing=rows) as saved:
                page_history.remember(self.library, row)
                _turn_with_receipt(self.library, row, rows, side, degrees, saved, files)
                scanner_evidence.record_crop(self.library, row, side)
                if row.get(reader_images.MEDIA):
                    reader_images.bind(self.library, row)
                # re-measure the card together with any rescans of it
                row["image_revision"] = uuid.uuid4().hex
                grader.clear_grade_from_row(row)
                intact = _turned_sources(intact, row)
                measured = _remeasure_after_turn(self.library, rows, {card_id}, guarded, turned_groups=approvals)
                receipt = activity.commit(
                    self.library, f"Rotated {side}", (columns, rows), focus=card_id, subjects=[card_id], images=saved,
                    before_commit=identity_review.commit_guard(
                        self.library, rows, guarded, edited=saved, review_pages=measured,
                        files=files, intact=intact))
            return self._card_result(row, rows) | {"activity_id": receipt}

    def swap_card(self, card_id: str, version=None) -> dict:
        """Make the back image of a card its front image and the other way round."""
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            activity.check_version(row, version)
            copy_positions.check_change(self.library, rows, {card_id})
            before_owners = identity_review.linked_owners(rows, {card_id})
            activity.require_unshared(self.library, rows, before_owners)
            if (not intact_sources(self.library, row) or not intact_measure_media(self.library, row)
                    or not grader.pair_digest(self.library, row)
                    or (not protection.held(row) and any(
                        not intact_measure_media(self.library, r)
                        for r in rows if r["card_id"] in before_owners and not protection.held(r)))):
                raise ApiError("Restore both saved scans before swapping them.", HTTPStatus.CONFLICT)
            identity_review.retain_pair_check(self.library, row)
            before = same_card(rows)
            protected_before = set(protection.shared(self.library, rows)) if before else set()
            m_before = measurement_group_ids(self.library, rows, protected=protected_before) if before else {}
            derived: set[str] = set()
            departed_protected: set[str] = set()
            if (before and row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN
                    and row.get(duplicates.SAME_AS_COLUMN)):
                # Evaluate derived peers while the rescan's pre-swap images and
                # receipts are still on disk, before swap_sides exchanges them.
                before_rows = [dict(r) for r in rows]
                simulated_after = same_card([r for r in before_rows if r["card_id"] != card_id])
                derived, departed_protected = protection.separated_derived_peers(
                    self.library, before_rows, before_rows, before, simulated_after,
                    protected_before=protected_before)
                derived.discard(card_id)
            with activity.media(self.library, activity.image_paths([row]), editing=rows) as saved:
                activity.require_editable(self.library, saved, rows, subjects={card_id})
                try:
                    capture.swap_sides(self.library, row)
                except capture.CaptureError as error:
                    raise ApiError(str(error)) from error
                sides_changed(row, read_again=False)
                if row.get(reader_images.MEDIA):
                    reader_images.bind(self.library, row)
                row["image_revision"] = uuid.uuid4().hex
                row[capture.SIDES_COLUMN] = capture.SIDES_BY_HAND
                duplicates.mark_look_alikes(self.library, rows, again=True)
                duplicates.mark_same_codes(rows)
                if derived:
                    protection.withdraw_measurements(rows, derived)
                protected_after = set(protection.shared(self.library, rows))
                m_after = measurement_group_ids(self.library, rows, protected=protected_after)
                to_measure = {row["card_id"], *m_before.get(card_id, ()), *m_after.get(card_id, ()), *derived}
                after_owners = identity_review.linked_owners(rows, to_measure)
                distinct = before_owners | after_owners
                disputed_after = identify_media.disputed_pages(self.library, rows)
                healthy_targets = _withdraw_disputed(
                    self.library, rows, to_measure, disputed_after,
                    protected=protected_after, derived=derived)
                snapshot_targets = distinct | identity_review.linked_owners(rows, healthy_targets)
                pre_files, intact_rows = media_guard_state(self.library, rows, snapshot_targets)
                measured_cards = set()
                if healthy_targets:
                    remeasure_groups(
                        self.library, rows, healthy_targets,
                        protected=protected_after, altered=derived)
                    measured_cards = identity_review.measured_targets(rows, healthy_targets, set()) - protected_after
                review_guarded = (distinct | identity_review.linked_owners(rows, measured_cards)) - disputed_after
                verify = identity_review.commit_guard(
                    self.library, rows, review_guarded,
                    review_pages=bool(review_guarded),
                    distinct=distinct,
                    files=pre_files,
                    intact=intact_rows,
                    extra=lambda: activity.require_editable(self.library, saved, rows, subjects={card_id}),
                )
                stale_subjects = (
                    protection.stale_request_targets(
                        self.library, before, departed_protected, derived, clear_protected=False)
                    if (departed_protected or derived) else set()
                )
                review_cb = (
                    (lambda db: protection.clear_stale_requests(
                        self.library, db, before, departed_protected, derived, clear_protected=False))
                    if (departed_protected or derived) else None
                )
                receipt = activity.commit(
                    self.library, "Swapped front and back", (columns, rows), focus=card_id,
                    subjects=sorted({card_id} | stale_subjects), images=saved,
                    review=review_cb,
                    before_commit=verify)
            return self._card_result(row, rows) | {"activity_id": receipt}

    def measure_card(self, card_id: str) -> dict:
        """Re-measure the centring and condition of one card (together with any rescans of it)."""
        with self.lock:
            self._require_idle_writer()
            _, rows = read_catalogue(self.library)
            card = next((r for r in rows if r["card_id"] == card_id), None)
            if card is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            if protection.check_image(self.library, rows, card):
                raise ApiError(protection.PAUSED)
            copy_positions.require(self.library, rows, {card_id})
            if capture.pair_flagged(card) or evidence_checks.problem(self.library, rows, card_id) == "pair":
                raise ApiError(capture_quality.PAIR, HTTPStatus.CONFLICT)
            _, run = measurement_review.measure(self, rows, {card_id}, f"One card · {card_id}", preview=False)
            _, rows = read_catalogue(self.library)
            row = next(r for r in rows if r["card_id"] == card_id)
            return self._card_result(row, rows) | {"measurement_run": run}

    def ai_grade_card(self, card_id: str) -> dict:
        """Bind one AI estimate to a checked duplex pair through dispatch and publication."""
        self.require_external_services()

        def checked(previous=None):
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            row = next((other for other in rows if other["card_id"] == card_id), None)
            if row is None:
                raise ApiError(f"No card {card_id}", HTTPStatus.NOT_FOUND)
            if protection.check_image(self.library, rows, row):
                raise ApiError(protection.PAUSED)
            if capture.pair_flagged(row):
                raise ApiError(capture_quality.PAIR, HTTPStatus.CONFLICT)
            if miscut.held(row):
                raise ApiError("Standard AI grades are paused for a possible miscut.")
            if issue := confidence.ai_issue(row, has_photo=card_id in photo_groups(rows)):
                raise ApiError(issue.advice, HTTPStatus.CONFLICT)
            if previous and grader._evidence(row) != previous[1]:
                raise ApiError("The measurements changed during grading. Check both images again.", HTTPStatus.CONFLICT)
            if problem := evidence_checks.problem(self.library, rows, card_id, grading=True):
                if problem == scan_backing.RETURN_REVIEW:
                    raise ApiError(scan_backing.RETURN_ADVICE, HTTPStatus.CONFLICT)
                if problem == scan_backing.POSITIONS:
                    raise ApiError(scan_backing.POSITIONS_ADVICE, HTTPStatus.CONFLICT)
                if problem == scan_backing.UNCLEAR_MARGIN:
                    raise ApiError(scan_backing.CLEARANCE_ADVICE, HTTPStatus.CONFLICT)
                if problem == scan_backing.REPEATED_MARGIN:
                    raise ApiError(scan_backing.REPEATED_ADVICE, HTTPStatus.CONFLICT)
                if problem in scan_backing.MEASUREMENT_RECHECKS:
                    raise ApiError(scan_backing.RECHECK_ADVICE, HTTPStatus.CONFLICT)
                if problem == "pair":
                    raise ApiError(capture_quality.PAIR, HTTPStatus.CONFLICT)
                raise ApiError("Check the original scanner transfer before grading.", HTTPStatus.CONFLICT)
            current = grader.grade_revision(self.library, row)
            if not current[2]:
                raise ApiError("Check that both images are available and distinct.", HTTPStatus.CONFLICT)
            return columns, rows, row, current

        with self.lock:
            _, _, _, revision = checked()
            grader_url = self.settings()[GRADER_URL]
        try:
            requested = self.grader_state()
            with self.lock:
                _, _, row, current = checked(revision)
                if (current != revision or self.settings()[GRADER_URL] != grader_url
                        or requested["url"] != grader_url):
                    raise ApiError("Card images or grader changed. Grade the card again.", HTTPStatus.CONFLICT)
                front_path = self.library / row["front_file"]
                back_path = self.library / row["back_file"]
            result = grader.grade_for_model(front_path, back_path, requested)
        except grader.GraderError as error:
            raise ApiError(str(error), HTTPStatus.BAD_GATEWAY) from error
        with self.lock:
            columns, rows, row, current = checked(revision)
            if current != revision or self.settings()[GRADER_URL] != grader_url:
                raise ApiError("Card images or grader changed. Grade the card again.", HTTPStatus.CONFLICT)
            grader.apply_grade_to_row(row, result, media=revision[2])
            guarded = identity_review.linked_owners(rows, {card_id})
            activity.commit(self.library, "Saved AI estimate", (columns, rows), focus=card_id,
                            before_commit=identity_review.commit_guard(self.library, rows, guarded, review_pages=True))
            return self._card_result(row, rows)

    def _check_selection(self, rows: list[dict], ids: list, options: dict) -> None:
        """Check every displayed version under the same library lock as the mutation."""
        versions = options.get("_versions")
        if (not isinstance(versions, dict) or not ids or not all(isinstance(i, str) and i for i in ids)
                or set(ids) != versions.keys() or len(ids) != len(versions)
                or not all(isinstance(v, str) and v for v in versions.values())):
            raise ApiError("Select the cards again to confirm their current versions.")
        if options.get("library_key") != dashboard.source(self.library)["key"]:
            raise ApiError("The library changed. Select the cards again.", HTTPStatus.CONFLICT)
        current = {r["card_id"]: r for r in rows if r["card_id"] in versions}
        if current.keys() != versions.keys():
            raise ApiError("A selected card is no longer in the library. Refresh and try again.", HTTPStatus.CONFLICT)
        for cid, version in versions.items():
            activity.check_version(current[cid], version)

    def delete_card(self, card_id: str, version=None) -> dict:
        receipt = self._delete([card_id], version=version)
        return {"deleted": card_id} | ({"activity_id": receipt} if version is not None else {})

    def delete_cards(self, options: dict) -> dict:
        ids = options.get("card_ids")
        if not isinstance(ids, list) or not ids:
            raise ApiError("Select the cards to delete.")
        receipt = self._delete(ids, selection=options)
        return {"deleted": len(ids), "activity_id": receipt}

    def _delete(self, ids: list[str], *, version=None, selection=None) -> str:
        """Delete one confirmed selection in a single recoverable Activity entry."""
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            if selection is not None:
                self._check_selection(rows, ids, selection)
            else:
                row = next((r for r in rows if r["card_id"] == ids[0]), None)
                if row is None:
                    raise ApiError(f"No card {ids[0]}", HTTPStatus.NOT_FOUND)
                activity.check_version(row, version)
            wanted = set(ids)
            copy_positions.check_change(self.library, rows, wanted)
            before = same_card(rows)
            before_linked = identity_review.linked_owners(rows, wanted) - wanted
            protected = set(protection.shared(self.library, rows)) if before else set()
            m_before = measurement_group_ids(self.library, rows, protected=protected) if before else {}
            before_rows = [dict(r) for r in rows] if before else []
            removed = [r for r in rows if r["card_id"] in wanted]
            remaining = [r for r in rows if r["card_id"] not in wanted]
            for other in remaining:
                if other.get(duplicates.SAME_AS_COLUMN) in wanted:
                    other[duplicates.SAME_AS_COLUMN] = ""
                    other[duplicates.DUPLICATE_COLUMN] = ""
            duplicates.take_back(remaining, removed)
            duplicates.mark_same_codes(remaining)
            after = same_card(remaining)
            derived, departed_protected = protection.separated_derived_peers(
                self.library, before_rows, remaining, before, after, protected_before=protected)
            if derived:
                protection.withdraw_measurements(remaining, derived)
            # A removed owner becomes historical only at commit. Keep
            # every protected reuse excluded throughout this transition.
            if after:
                protected.update(protection.shared(self.library, remaining))
            m_after = measurement_group_ids(self.library, remaining, protected=protected) if after else {}
            affected_ids = {
                other["card_id"] for other in remaining
                if other["card_id"] in derived
                or ([scan["card_id"] for scan in before.get(other["card_id"], [])]
                    != [scan["card_id"] for scan in after.get(other["card_id"], [])]
                    and m_before.get(other["card_id"], []) != m_after.get(other["card_id"], []))
            }
            shared_before = (
                activity.shared_images(self.library, remaining) if (affected_ids or before_linked) else set()
            )
            disputed_before = set()
            if affected_ids or before_linked:
                remaining_ids = {r["card_id"] for r in remaining}
                disputed_before = identify_media.disputed_pages(self.library, remaining)
                direct_disputed = page_identity.disputed(self.library, rows) & remaining_ids
                if direct_disputed:
                    disputed_before |= identity_review.linked_owners(remaining, direct_disputed)
            healthy_affected = _withdraw_disputed(
                self.library, remaining, affected_ids, disputed_before,
                protected=protected, derived=derived)
            distinct = before_linked - shared_before
            snapshot_targets = (distinct | identity_review.linked_owners(remaining, healthy_affected)) - shared_before
            pre_files, intact_rows = media_guard_state(self.library, remaining, snapshot_targets)
            measured = set()
            if healthy_affected:
                remeasure_groups(self.library, remaining, healthy_affected, protected=protected, altered=derived)
                measured = identity_review.measured_targets(remaining, healthy_affected, shared_before) - protected
            guarded = (
                (identity_review.linked_owners(remaining, measured) | distinct) - shared_before - disputed_before
            )
            verify = identity_review.commit_guard(
                self.library, remaining, guarded, review_pages=bool(guarded),
                distinct=distinct, files=pre_files, intact=intact_rows)
            stale_subjects = (
                protection.stale_request_targets(
                    self.library, before, departed_protected, derived, exclude=wanted, clear_protected=False)
                if (departed_protected or derived) else set()
            )
            paths = set()
            for row in removed:
                sides = [side for side in ("front", "back")
                         if Path(row.get(side + "_file") or "").parts[:1] == ("images",)]
                paths.update(activity.image_paths([row], sides))
                for side in ("front", "back"):
                    rel = row.get(side + "_original")
                    # An archive belongs to its entire load and stays intact when deleting one catalogue row.
                    if (rel
                            and not capture.scanner_evidence.archived_page(Path(rel), row.get("load_id") or "")
                            and not capture.scanner_evidence.recovered_page(Path(rel), row.get("load_id") or "")
                            and capture.archived_source(self.library, row, side)):
                        paths.add(rel)

            def forget(db):
                for table in activity.REVIEWS:
                    db.executemany(f"DELETE FROM {table} WHERE card_id=?", [(cid,) for cid in ids])
                if departed_protected or derived:
                    protection.clear_stale_requests(
                        self.library, db, before, departed_protected, derived, clear_protected=False)

            # A surviving card can use any one of these files under a different
            # spelling or role. Keep those files and guard their bytes on Undo.
            shared = activity.media_references(self.library, paths, remaining)
            with activity.media(self.library, paths) as saved:
                for rel in saved:
                    if rel not in shared:
                        (self.library / rel).unlink(missing_ok=True)
                title = "Deleted card" if len(ids) == 1 else f"Deleted {len(ids)} cards"
                receipt = activity.commit(self.library, title, (columns, remaining), focus=ids[0],
                                          subjects=sorted(stale_subjects),
                                          review=forget, images=saved, kind="delete",
                                          before_commit=verify)
            with self._thumbnails_lock:
                self._thumbnails.clear()
        return receipt

    def confirm_duplicates(self, options: dict) -> dict:
        if "_versions" not in options:
            raise ApiError("Select the cards again to confirm their current versions.")
        return self.decide_duplicates(options)

    def decide_duplicates(self, options: dict) -> dict:
        """Say of several look-alikes at once that they are rescans, other copies, or undecided."""
        decision = clean_field(duplicates.DUPLICATE_COLUMN, options.get("duplicate"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to decide")
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            if "_versions" in options:
                self._check_selection(rows, wanted, options)
            if "comparison" in options:
                comparison = options["comparison"]
                if (not isinstance(comparison, dict) or len(wanted) != 1 or "_versions" not in options
                        or not (selected := next((r for r in rows if r["card_id"] == wanted[0]), None))
                        or selected.get("duplicate") or not selected.get("same_as")):
                    raise ApiError("This comparison changed. Open the two copies again.", HTTPStatus.CONFLICT)
                self._check_selection(rows, [selected["same_as"]], options | {"_versions": comparison})
            wanted_ids = set(map(str, wanted))
            copy_positions.check_change(self.library, rows, wanted_ids)
            changed = [row for row in rows if row["card_id"] in wanted_ids
                       and row.get(duplicates.SAME_AS_COLUMN)]
            # a rescan is measured together with the card that it is a scan of, and no longer when it is not one
            if any(duplicates.pending(row) for row in rows if row["card_id"] in wanted):
                raise ApiError("Review pending matches in Rescan Center first.", HTTPStatus.CONFLICT)
            waiting = 0
            if decision == duplicates.RESCAN:
                joined = rescan_center.request_links(self.library, rows, changed)
                if joined:
                    receipt = rescan_center.commit_links(self, columns, rows, joined)["activity_id"]
                else:
                    receipt = activity.commit(self.library, "Requested rescan match", (columns, rows))
                waiting = sum(duplicates.pending(row) for row in changed)
            else:
                before = same_card(rows)
                protected_before = set(protection.shared(self.library, rows)) if before else set()
                m_before = measurement_group_ids(self.library, rows, protected=protected_before) if before else {}
                before_rows = [dict(r) for r in rows] if before else []
                shared_before = activity.shared_images(self.library, rows)
                distinct = identity_review.linked_owners(rows, {r["card_id"] for r in changed}) - shared_before
                for row in changed:
                    rescan_center.check_separate(self.library, row, rows)
                for row in changed:
                    row[duplicates.DUPLICATE_COLUMN] = decision
                duplicates.take_back(rows)
                after = same_card(rows)
                derived, departed_protected = protection.separated_derived_peers(
                    self.library, before_rows, rows, before, after, protected_before=protected_before)
                if derived:
                    protection.withdraw_measurements(rows, derived)
                m_after = measurement_group_ids(self.library, rows, protected=protected_before) if after else {}
                again_ids = {
                    row["card_id"] for row in rows
                    if row["card_id"] in derived
                    or ([other["card_id"] for other in before.get(row["card_id"], [])]
                        != [other["card_id"] for other in after.get(row["card_id"], [])]
                        and m_before.get(row["card_id"], []) != m_after.get(row["card_id"], []))
                }
                disputed_after = identify_media.disputed_pages(self.library, rows) if (again_ids or distinct) else set()
                healthy_again = _withdraw_disputed(
                    self.library, rows, again_ids, disputed_after,
                    protected=protected_before, derived=derived)
                snapshot_targets = (distinct | identity_review.linked_owners(rows, healthy_again)) - shared_before
                pre_files, intact_rows = media_guard_state(self.library, rows, snapshot_targets)
                measured = set()
                if healthy_again:
                    remeasure_groups(self.library, rows, healthy_again, protected=protected_before, altered=derived)
                    measured = identity_review.measured_targets(rows, healthy_again, shared_before) - protected_before
                guarded = ((identity_review.linked_owners(rows, measured) | distinct) - shared_before) - disputed_after
                stale_subjects = (
                    protection.stale_request_targets(
                        self.library, before, departed_protected, derived, clear_protected=False)
                    if (departed_protected or derived) else set()
                )
                review_cb = (
                    (lambda db: protection.clear_stale_requests(
                        self.library, db, before, departed_protected, derived, clear_protected=False))
                    if (departed_protected or derived) else None
                )
                receipt = activity.commit(self.library, "Changed copy decision", (columns, rows),
                                          subjects=sorted(stale_subjects),
                                          review=review_cb,
                                          before_commit=identity_review.commit_guard(
                                              self.library, rows, guarded, review_pages=bool(guarded),
                                              distinct=distinct, files=pre_files, intact=intact_rows))
        reply = {"changed": len(changed) - waiting}
        if waiting:
            reply["to_confirm"] = waiting
        if "_versions" in options and receipt:
            reply["activity_id"] = receipt
        return reply

    def set_kept_apart(self, options: dict) -> dict:
        """Mark several cards at once as kept apart from their box (or clear that mark)."""
        value = clean_field(KEPT_APART_COLUMN, options.get("kept_apart"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to update")
        wanted_set = set(map(str, wanted))
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            copy_positions.check_change(self.library, rows, wanted_set)
            changed = 0
            for row in rows:
                if row["card_id"] in wanted_set and (row.get(KEPT_APART_COLUMN) or "") != value:
                    row[KEPT_APART_COLUMN] = value
                    changed += 1
            if changed:
                activity.commit(self.library, "Updated set-aside list", (columns, rows))
        return {"changed": changed}

    def set_triage(self, options: dict) -> dict:
        """Update the triage status of several cards at once (or clear it)."""
        value = clean_field(TRIAGE_COLUMN, options.get("triage"))
        wanted = options.get("card_ids")
        if not isinstance(wanted, list) or not wanted:
            raise ApiError("card_ids: the cards to update")
        wanted_set = set(map(str, wanted))
        with self.lock:
            self._require_idle_writer()
            columns, rows = read_catalogue(self.library)
            copy_positions.check_change(self.library, rows, wanted_set)
            away = wanted_set & specimens.at_psa(self.library, rows) if value == "submit" else set()
            if away == wanted_set:
                raise ApiError(specimens.AT_PSA, HTTPStatus.CONFLICT)
            result = {"at_psa": len(away)} if away else {}
            changed = set()
            for row in rows:
                if row["card_id"] in wanted_set - away and (row.get(TRIAGE_COLUMN) or "") != value:
                    row[TRIAGE_COLUMN] = value
                    changed.add(row["card_id"])
            if changed:
                verify = (_review_guard(self.library, rows, changed, grading_choice=True)
                          if value == "submit" else None)
                receipt = activity.commit(self.library, "Updated grading queue", (columns, rows),
                                          before_commit=verify,
                                          review=storage.queued_again(changed) if value == "submit" else None)
                if options.get("receipt"):
                    result["activity_id"] = receipt
        return {"changed": len(changed)} | result
