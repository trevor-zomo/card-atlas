"""Pair a new scan with one piece of cardboard. Keep uncertainty out of the measurements."""

from __future__ import annotations

import io
import json
from collections import Counter, defaultdict
from functools import lru_cache
from http import HTTPStatus
from itertools import combinations
from pathlib import Path

from PIL import Image

from card_grading import (
    activity,
    capture,
    capture_quality,
    condition,
    copy_positions,
    defect_evidence,
    duplicates,
    evidence_checks,
    grade_explanation,
    grader,
    identify,
    identity_drafts,
    lateral_print,
    match_evidence,
    measurement_review,
    miscut,
    prices,
    protection,
    rescan_print,
    scan_backing,
    scanner_evidence,
    scans,
    specimens,
)
from card_grading.app_cards import (
    MEASURE_COLUMNS,
    borders_apart,
    cards_of,
    comparison_files,
    duplex_conflict,
    feed_change,
    open_comparison,
    remeasure_groups,
    same_card,
)
from card_grading.app_settings import ApiError, Job, _safe_card_id, read_catalogue, write_catalogue

TARGET_MISMATCH = "The identity does not match the selected original. Check the set and card number."
NO_ORIGINAL = "No original found. Check the identity or keep separately."
_FEED_SPAN_TOLERANCE = 0.15
_NEAR_SQUARE_RATIO = 0.88


def _corner_capture(library: Path, row: dict) -> dict:
    """Fresh sites in this JPEG pair's own axes. The client applies each face's half turn once."""
    paths = [library / row[side + "_file"] for side in ("front", "back")]
    with Image.open(paths[0]) as front, Image.open(paths[1]) as back:
        dpi = int(row["dpi"])
        seen = condition.assess_scans([(front, back, capture.is_cut_off(row), None, dpi)], dpi).pass_corners
        support = scan_backing.coverage([row], [(front, back)], seen)
    backed = set(support[scan_backing.COLUMN].split("|"))
    review = set(support[scan_backing.EXTRA].split("|"))
    result = {}
    for side in ("front", "back"):
        sites = {f"{side} {name}": "".join(p[0] for p in name.split("-")) for name in condition.CORNERS}
        result[side] = {
            "measured": [code for site, code in sites.items() if site in seen[0]],
            "backed": [code for site, code in sites.items() if site in backed],
            "review": [code for site, code in sites.items() if site in review],
            "extra_rows": scan_backing.read(row, side)["extra"],
            "image_sha256": row[side + "_crop_sha256"],
        }
    return result


def _corner_sources(library: Path, rows: list[dict], target: dict, scan: dict) -> dict:
    """Only positively linked, currently verified captures may attribute backing to a measured corner."""
    try:
        if (not duplicates.original(target) or scan.get("duplicate") != duplicates.RESCAN
                or scan.get("same_as") != target["card_id"]):
            return {}
        group = same_card(rows)[target["card_id"]]
        if (any(not row.get(scan_backing.ASSESSMENT) or not row.get(scan_backing.MEASURE_MEDIA)
                or row.get("feed_cut_before_edit") for row in group)
                or not evidence_checks.joint_measurement(library, group)
                or evidence_checks.holds(library, rows, {target["card_id"], scan["card_id"]}, grading=True)):
            return {}
        return {"version": 1, "target": _corner_capture(library, target), "scan": _corner_capture(library, scan)}
    except lateral_print._UNAVAILABLE:
        return {}


def alignment(app, card_id: str, target_id: str, *, corner_sources: bool = False) -> dict:
    """Display hint for the opposite-edge feeder pass. Each face can arrive a different way up."""
    ids = [_safe_card_id(value) for value in (target_id, card_id)]
    with app.lock:
        library = app.library
        _, rows = read_catalogue(library)
        pair = {row["card_id"]: row for row in rows if row["card_id"] in ids}
        if len(pair) != 2:
            raise ApiError("Choose two available scans to compare.", HTTPStatus.NOT_FOUND)
        target, scan = pair[ids[0]], pair[ids[1]]
        before = lateral_print.snapshot(library, rows, target, scan)
    result = _compare_sources(library, target, scan)
    # Keep this optional inspection out of group checks, pairing and measurement.
    if before and not result.get("unaligned") and not result.get("print_conflict"):
        if hint := lateral_print.opened(library, rows, target, scan, result["half_turn"]):
            sites = _corner_sources(library, rows, target, scan) if corner_sources else None
            with app.lock:
                if library == app.library and before == lateral_print.snapshot(library, rows, target, scan):
                    if sites:
                        result["corner_sources"] = sites
                    result["lateral_print"] = hint
                    result["lateral_versions"] = {"target": activity.version(target), "scan": activity.version(scan)}
    return result


def _leading_px(image: Image.Image, edge: str) -> int:
    return image.width if edge in ("top", "bottom") else image.height


def _feed_px(image: Image.Image, edge: str) -> int:
    return image.height if edge in ("top", "bottom") else image.width


def _near_square(image: Image.Image) -> bool:
    short, long = sorted(image.size)
    return not long or short / long >= _NEAR_SQUARE_RATIO


def _spans_compatible(first: float, second: float) -> bool:
    low, high = (first, second) if first <= second else (second, first)
    return low > 0 and high / low <= 1 + _FEED_SPAN_TOLERANCE


def _pass_spans(front: Image.Image, front_edge: str, back: Image.Image, back_edge: str) -> tuple[float, float]:
    f_px, b_px = _leading_px(front, front_edge), _leading_px(back, back_edge)
    f_dpi, b_dpi = scans.stated_dpi(front), scans.stated_dpi(back)
    if f_dpi and b_dpi:
        return f_px / f_dpi, b_px / b_dpi
    return float(f_px), float(b_px)


def _pass_orthogonal_conflict(front: Image.Image, front_edge: str, back: Image.Image, back_edge: str) -> bool:
    """Detect a single calibrated duplex pass whose front and back claim perpendicular leading edges."""
    f_dpi, b_dpi = scans.stated_dpi(front), scans.stated_dpi(back)
    if not (f_dpi and b_dpi):
        return False
    lf, ff = _leading_px(front, front_edge) / f_dpi, _feed_px(front, front_edge) / f_dpi
    lb, fb = _leading_px(back, back_edge) / b_dpi, _feed_px(back, back_edge) / b_dpi
    if _spans_compatible(lf, lb):
        return False
    return _spans_compatible(lf, fb) or _spans_compatible(ff, lb)


def _same_file_digest(paths: tuple[Path, Path], stamps: tuple[tuple, tuple]) -> bool:
    if paths[0] == paths[1] and stamps[0] == stamps[1]:
        return True
    if len(stamps[0]) >= 3 and len(stamps[1]) >= 3 and stamps[0][2] != stamps[1][2]:
        return False
    first = scanner_evidence._digest_at(paths[0], stamps[0])
    return bool(first) and first == scanner_evidence._digest_at(paths[1], stamps[1])


def _unregistered_feed_conflict(files: tuple, pairs: dict, registered: dict[str, int]) -> bool:
    """Catch known physical feed contradictions when a blank/uniform face cannot register artwork.

    Never guess 0 versus 180 degrees for physically unknowable distinct uniform faces. Only enforce:
    - identical file digests on a marked face (zero rotation, zero feed change), and
    - impossible 90-degree relationships ruled out by crop orientation and leading-edge spans.
    """
    if len(pairs) < 2 or len(registered) == 2:
        return False
    edges = {side: (scans.feed_edge(a), scans.feed_edge(b)) for side, (a, b) in pairs.items()}
    if any(not ea or not eb for ea, eb in edges.values()):
        return False
    fa, fb = pairs["front"]
    ba, bb = pairs["back"]
    (ef1, ef2), (eb1, eb2) = edges["front"], edges["back"]
    if _pass_orthogonal_conflict(fa, ef1, ba, eb1) or _pass_orthogonal_conflict(fb, ef2, bb, eb2):
        return True
    lf1, lb1 = _pass_spans(fa, ef1, ba, eb1)
    lf2, lb2 = _pass_spans(fb, ef2, bb, eb2)
    cross_compatible = _spans_compatible(lf2 * lb1, lb2 * lf1)

    meta = {side: (paths, stamps) for side, paths, stamps in files}
    options = {}
    for side in ("front", "back"):
        if side in registered:
            options[side] = {registered[side]}
            continue
        a, b = pairs[side]
        ea, eb = edges[side]
        paths, stamps = meta[side]
        if ea == eb and _same_file_digest(paths, stamps):
            options[side] = {0}
            continue
        delta = (scan_backing.AXES.index(eb) - scan_backing.AXES.index(ea)) % 4
        even_shape = (a.width < a.height) == (b.width < b.height)
        # Leading-edge clipping past square can flip a portrait crop's orientation while preserving leading span.
        clipped_past_square = cross_compatible and (
            _feed_px(a, ea) < _leading_px(a, ea) or _feed_px(b, eb) < _leading_px(b, eb)
        )
        if _near_square(a) or _near_square(b) or clipped_past_square:
            options[side] = {0, 1, 2, 3}
        elif even_shape:
            options[side] = {delta, (delta + 2) % 4}
        else:
            options[side] = {(delta + 1) % 4, (delta + 3) % 4}
    return all((cf + cb) % 4 for cf in options["front"] for cb in options["back"])


@lru_cache(maxsize=4096)
def _compare_files(files):
    """Cache immutable verdicts for these file versions. Never retain card pixels."""
    turned, conflicts, unaligned, changes = [], [], [], []
    registered = {}
    with open_comparison(files) as pairs:
        for side, (a, b) in pairs.items():
            turns, failed = defect_evidence.artwork_registration(a, b)
            if failed and a != b:
                unaligned.append(side)
            if turns is None:
                continue
            aligned = scans.rotated_card(b, -90 * turns) if turns else b
            if (change := feed_change(a, aligned)) is not None:
                changes.append(change)
                registered[side] = change
            if turns == 2:
                turned.append(side)
            if rescan_print.conflicting_print(a, aligned):
                conflicts.append(side)
        if not conflicts and not unaligned and (
                duplex_conflict(pairs, changes) or _unregistered_feed_conflict(files, pairs, registered)):
            return (), (), ("front", "back")
    return tuple(turned), tuple(conflicts), tuple(unaligned)


def _compare_sources(library, original, scan):
    """A blank or missing face cannot excuse a conflict on the other."""
    files = comparison_files(library, original, scan)
    try:
        turned, conflicts, unaligned = _compare_files(files)
    except (OSError, ValueError, Image.DecompressionBombError):
        # A present, unreadable image cannot certify a link.
        return {"half_turn": [], "unaligned": [side for side, _, _ in files]}
    result = {"half_turn": list(turned)}
    if conflicts:
        result["print_conflict"] = list(conflicts)
    if unaligned:
        result["unaligned"] = list(unaligned)
    return result


def group_disagreement(library: Path, group: list[dict]) -> str:
    """Recheck old inventory links before showing a grade or confirming repeat evidence."""
    for first, other in combinations(group, 2):
        check = _compare_sources(library, first, other)
        if check.get("print_conflict"):
            return "print"
        if check.get("unaligned"):
            return "alignment"
    return ""


def check_closer(library: Path, options: dict, settings: dict) -> None:
    """A Closer look load can span boxes. Check every displayed copy without assigning scan partners."""
    ids = options["closer_ids"]
    if (options.get("second_look") is not True or options.get("rescan_target") or options.get("single_sided")
            or not isinstance(ids, list) or not ids or not all(isinstance(cid, str) and cid for cid in ids)
            or len(set(ids)) != len(ids)):
        raise ApiError("Review the complete Closer look list before confirming a duplex pass.")
    _, rows = read_catalogue(library)
    selected = set(ids)
    cards = [r for r in rows if r["card_id"] in selected and duplicates.original(r)]
    if (len(cards) != len(ids)
            or selected & specimens.handling_holds(library, rows, settings=settings, selected=selected).keys()
            or selected & specimens.sent_in(library, rows) or selected & capture.saved_targets(library, rows)
            or evidence_checks.holds(library, rows, selected)):
        raise ApiError("Keep this load out of the feeder. Check the Closer look list and use Photos or Folder.",
                       HTTPStatus.PRECONDITION_FAILED)


def prepare(library: Path, options: dict, *, feeder_settings: dict | None = None) -> dict | None:
    target = options.get("rescan_target")
    if options.get("rescan_step") and not target:
        raise ApiError("Select the current card in the session before scanning.")
    if not options.get("second_look"):
        if target:
            raise ApiError("A prepared card needs Second look enabled.")
        return None
    metadata = {"second_look": duplicates.SECOND_LOOK_WAITING}
    if not target:
        return metadata
    cid = _safe_card_id(target)
    _, rows = read_catalogue(library)
    row = next((r for r in rows if r["card_id"] == cid and duplicates.original(r)), None)
    if not row or row["batch"].casefold() != str(options["batch"]).strip().casefold():
        raise ApiError("That original is no longer available in this box. Select the card again.",
                       HTTPStatus.PRECONDITION_FAILED)
    if cid in specimens.sent_in(library, rows):
        raise ApiError("This card was submitted for grading. Keep holders out of the feeder. Use Photos or Import.",
                       HTTPStatus.PRECONDITION_FAILED)
    if protection.check_image(library, rows, row):
        raise ApiError("This card has protected images. Use loose-card images for a grading rescan.",
                       HTTPStatus.PRECONDITION_FAILED)
    if feeder_settings is not None:
        if options.get("single_sided"):
            raise ApiError("A targeted feeder rescan needs both sides of one loose card.")
        if reason := specimens.handling_holds(library, rows, settings=feeder_settings, selected={cid}).get(cid):
            raise ApiError(f"{reason} Keep this card out of the rollers. Use Photos or Import.",
                           HTTPStatus.PRECONDITION_FAILED)
        if cid in capture.saved_targets(library, rows):
            raise ApiError("A capture for this copy is waiting. Review Matches and saved scans before another pass.",
                           HTTPStatus.PRECONDITION_FAILED)
    if capture.pair_flagged(row):
        raise ApiError(capture_quality.PAIR, HTTPStatus.PRECONDITION_FAILED)
    if evidence_checks.problem(library, rows, cid):
        raise ApiError("Check the scan pair and original files before another pass.", HTTPStatus.PRECONDITION_FAILED)
    if (options.get("rescan_stamp") and options["rescan_stamp"] != row.get("scanned_at")
            or options.get("rescan_code") and options["rescan_code"] != row.get("card_code")):
        raise ApiError("The selected original changed. Check it before uploading again.",
                       HTTPStatus.PRECONDITION_FAILED)
    if options.get("rescan_step"):
        from card_grading import guided
        if options.get("single_sided"):
            raise ApiError("Include both sides of the card for this session.")
        metadata.update(guided.capture_options(library, rows, cid, options["rescan_step"]))
    return metadata | {"rescan_target": cid, "rescan_stamp": row.get("scanned_at") or "",
                       "rescan_code": row.get("card_code") or ""}


def _originals(rows: list[dict]) -> dict[str, list[dict]]:
    by_code = defaultdict(list)
    for row in rows:
        if duplicates.original(row) and row.get("card_code"):
            by_code[row["card_code"]].append(row)
    return by_code


def _candidates(row: dict, originals: dict[str, list[dict]]) -> list[str]:
    result = []
    for candidate in originals.get(row.get("card_code"), []):
        if row.get("rescan_target"):
            if candidate["card_id"] != row["rescan_target"]:
                continue
            if row.get("rescan_stamp") and candidate.get("scanned_at") != row["rescan_stamp"]:
                continue
        result.append(candidate["card_id"])
    return result


def _positions(library, rows, scope, originals):
    """Compare only the displayed or pending scans and their complete candidate groups."""
    ids = set()
    for row in scope:
        if duplicates.pending(row):
            options = _candidates(row, originals)
            if options:
                ids.add(row["card_id"])
                ids.update(options)
        elif row.get("same_as") and row.get("duplicate") != duplicates.COPY:
            ids.update((row["card_id"], row["same_as"]))
    return copy_positions.Positions(library, rows, ids)


def _possible(row, candidates, positions):
    """A rejected selection never transfers to a different copy on the user's behalf."""
    target = row.get("rescan_target") or row.get("rescan_suggestion")
    reasons = {cid: positions.pairing(row["card_id"], cid) for cid in candidates}
    possible = [cid for cid, reason in reasons.items() if not reason]
    return possible, reasons.get(target) or (next(iter(reasons.values()), "") if not possible else "")


def _link(row: dict, first: dict) -> None:
    """The two scans show one piece of cardboard: what was decided on the later one goes on with the card.

    It returns when the link ends (see ``duplicates.take_back``).
    """
    if capture.pair_flagged(row) or capture.pair_flagged(first):
        raise ApiError(capture_quality.PAIR, HTTPStatus.CONFLICT)
    if row.get("rescan_step") and (protection.held(row) or protection.held(first)):
        raise ApiError("A protected image cannot supply a guided grading measurement. Keep it separate "
                       "and review the card without feeding it.", HTTPStatus.CONFLICT)
    row.update(same_as=first["card_id"], duplicate=duplicates.RESCAN, second_look="",
               rescan_reason="", rescan_target="", rescan_stamp="", rescan_code="")
    moved = []
    for fields in copy_positions.owner_fields():
        if any(row.get(field) for field in fields) and not any(first.get(field) for field in fields):
            moved.append({field: row.get(field) or "" for field in fields})
            first.update(moved[-1])
            row.update(dict.fromkeys(fields, ""))
    row[duplicates.MOVED_COLUMN] = json.dumps([first["card_id"], moved]) if moved else ""


def commit_links(app, columns: list[str], rows: list[dict], ids: set[str]) -> dict:
    # An opposite-edge pass may be the first view of adjacent artwork. Only
    # a linked physical copy can inherit that evidence, never a matching code.
    from card_grading import identity_drafts, identity_review

    copy_positions.require(app.library, rows, ids)
    groups = same_card(rows)
    records = identity_drafts.records(app.library, ids=[r["card_id"] for cid in ids for r in groups.get(cid, ())])
    compared = set()
    for cid in ids:
        scans = groups.get(cid, ())
        # A protected image is excluded from measurement. A legacy photo may
        # have only one usable side. Check those records before saving a link too.
        current = next((r for r in scans if r["card_id"] == cid), None)
        if any(identity_review.needs_pair_check(app.library, r, records=records) for r in scans):
            raise ApiError("Check both scans in Identify cards before linking.", HTTPStatus.CONFLICT)
        for earlier in scans:
            pair = frozenset((cid, earlier["card_id"]))
            if not current or current is earlier or pair in compared:
                continue
            compared.add(pair)
            # A receipt authenticates a transfer. A partial archived record
            # may be missing its front and be skipped during measurement.
            comparison = _compare_sources(app.library, earlier, current)
            if comparison.get("print_conflict"):
                raise ApiError(scan_backing.PRINT_ADVICE, HTTPStatus.CONFLICT)
            if comparison.get("unaligned"):
                raise ApiError(scan_backing.ALIGNMENT_ADVICE, HTTPStatus.CONFLICT)
        if conflict := match_evidence.copy_conflict(app.library, scans):
            raise ApiError(conflict, HTTPStatus.CONFLICT)
        if any(miscut.held(row) for row in scans):
            status = (miscut.MARKED if any(row.get("miscut") == miscut.MARKED for row in scans)
                      else miscut.REVIEW)
            for row in scans:
                prices.set_cut(row, status, app.library)
    _, result = measurement_review.measure(app, rows, ids, "Combined scans", preview=False, linked=(columns, rows))
    return result


def _different_names(row: dict, other: dict) -> bool:
    # The catalogue code only contains the surname. A different first name warrants a look.
    return identify._words(row.get("player") or "") != identify._words(other.get("player") or "")


def request_links(library: Path, rows: list[dict], selected: list[dict]) -> set[str]:
    """Handle the legacy duplicate controls without turning a suggested copy into an implicit choice."""
    from card_grading import identity_drafts, identity_review

    records = identity_drafts.records(library, ids=[r["card_id"] for r in selected])
    by_id = {r["card_id"]: r for r in rows}
    originals = _originals(rows)
    selected_ids = {r["card_id"] for r in selected}
    # Becoming pending also removes a row from the inventory. Check every selected
    # position together before either linking or moving a copy into review.
    proposed = [(row["card_id"], row["same_as"]) for row in selected
                if row.get("same_as") and row.get("duplicate") != duplicates.RESCAN]
    copy_positions.require(library, rows, selected_ids, proposed=proposed)
    confirmed = {r.get("same_as") for r in rows if r.get("duplicate") == duplicates.RESCAN}
    suggested = Counter(r.get("same_as") for r in rows if duplicates.original(r))
    joined = set()
    for row in selected:
        cid = row["card_id"]
        if row.get("duplicate") == duplicates.RESCAN:
            continue
        target = row.get("same_as")
        other = by_id.get(target)
        if (not other or not duplicates.original(other) or target in selected_ids or cid in confirmed
                or duplicates.pending(row)):
            raise ApiError("Check the original and its existing links before combining scans.", HTTPStatus.CONFLICT)
        # Becoming a pending match also changes the draft signature. Check before either transition.
        if identity_review.needs_pair_check(library, row, records=records):
            raise ApiError("Check both scans in Identify cards before linking.", HTTPStatus.CONFLICT)
        code = row.get("card_code") or ""
        if code != (other.get("card_code") or ""):
            raise ApiError("Check both card identities before marking a rescan.", HTTPStatus.CONFLICT)
        # A single manually inspected fingerprint pair may predate identification. Multiple
        # possibilities still require an identity and a deliberate selection in the center.
        if protection.held(row) or protection.held(other):
            row["rescan_suggestion"] = target
            duplicates.hold(row, protection.PAIR_REVIEW)
        elif (len(originals.get(code, [])) > 2 or (not code and suggested[target] > 1)
                or _different_names(row, other)):
            row["rescan_suggestion"] = target
            duplicates.hold(row, "Compare the scans and choose the original physical card.")
        else:
            _link(row, other)
            joined.add(cid)
    return joined


def _replayed_bytes(root: Path, relative: str) -> bytes:
    """Recognize a single automatic orientation correction, never a stale saved original."""
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return b""
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as present:
        present.load()
        if not path.is_relative_to(root / "images"):
            return data
        kept = (root / capture.ORIGINALS_DIR / path.relative_to(root / "images")).resolve()
        if not kept.is_relative_to(root / capture.ORIGINALS_DIR) or not kept.is_file():
            return data
        previous = kept.read_bytes()
        with Image.open(io.BytesIO(previous)) as saved:
            dpi = saved.info.get("dpi")
            for degrees in (90, 180, 270):
                turned = scans.rotated_card(saved, degrees)
                if turned.size != present.size:
                    continue
                encoded = io.BytesIO()
                turned.save(encoded, format="JPEG", quality=95, comment=turned.info.get("comment", b""),
                            **({"dpi": dpi} if dpi else {}))
                if encoded.getvalue() == data:
                    return previous
    return data


def _exact_replay(library: Path, first: dict, again: dict) -> bool:
    """Only reuse identical files. Even two perfectly aligned prints can be different copies."""
    from card_grading.app_cards import intact_sources

    root = library.resolve()
    if (first.get("folder_originals") or "") != (again.get("folder_originals") or ""):
        return False
    if again.get("rescan_target") or again.get("rescan_step"):
        # A directed rescan always needs an explicit physical copy decision.
        return False
    for row in (first, again):
        if row.get("source_digest") or row.get("front_backing") or row.get("back_backing"):
            return False  # A physical acquisition always requires its own copy decision.
        if row.get("front_original") or row.get("back_original") or row.get("folder_originals"):
            # A deliberate replay of a pair of digital files can also have local archive
            # copies. Require both input digests and both actual files, never just the crops.
            if row.get("folder_originals") != "yes":
                return False
        if capture.pair_flagged(row) or not intact_sources(library, row):
            return False
    if first.get("front_input_sha256") == first.get("back_input_sha256"):
        return False  # Repeated versions of one face cannot prove an exact duplex replay.
    try:
        for key in ("front_file", "back_file"):
            # Lossy recoding can collapse two different inputs to the same crop.
            # The only automatic case is a replay of both original source files.
            digest = key.removesuffix("_file") + "_input_sha256"
            if not first.get(digest) or first[digest] != again.get(digest):
                return False
            if (root / first[key]).samefile(root / again[key]):
                return False  # A shared working file is not a second import.
            a, b = (_replayed_bytes(root, r[key]) for r in (first, again))
            if not a or a != b:
                return False
    except (KeyError, OSError, TypeError, ValueError, Image.DecompressionBombError):
        return False
    return True


def join(app, job: Job, *, only: str = "") -> list[str]:
    """A fresh capture needs confirmation of the physical copy, even with a prepared target."""
    with app.lock:
        columns, rows = read_catalogue(app.library)
        waiting = [r for r in rows if r.get("second_look") == duplicates.SECOND_LOOK_WAITING and r.get("card_code")
                   and (not only or r["card_id"] == only)]
        if not waiting:
            return []
        job.say(f"Checking {cards_of(len(waiting))} against their original scans ...")
        originals = _originals(rows)
        counts = Counter(r.get("card_code") for r in rows if duplicates.pending(r))
        positions = _positions(app.library, rows, waiting, originals)
        # A prepared scan can only belong to the selected copy. Loading and comparing images
        # of every other copy would delay confirmation and cannot change that selection.
        unassigned = [r for r in waiting if not r.get("rescan_target") and not protection.held(r)]
        guesses = duplicates.join_second_looks(unassigned, [r for r in rows if not protection.held(r)],
                                               lambda r, other: borders_apart(app.library, r, other))
        # Check participants against the entire catalogue before moving any
        # decisions. One disputed replay must not abort the rest of the queue.
        # Measurement still rechecks the linked groups before the atomic write.
        participants = {cid for row in waiting for cid in (row["card_id"], *_candidates(row, originals))}
        held = evidence_checks.holds(app.library, rows, participants)
        joined = set()
        for row in waiting:
            cid = row["card_id"]
            candidates = _candidates(row, originals)
            code = row["card_code"]
            candidates, rejected = _possible(row, candidates, positions)
            if rejected:
                reason = rejected
            elif not candidates:
                reason = TARGET_MISMATCH if row.get("rescan_target") else NO_ORIGINAL
            elif protection.held(row) or any(protection.held(scan) for scan in originals[code]):
                reason = protection.PAIR_REVIEW
            elif row.get("rescan_code") and code != row["rescan_code"]:
                reason = "The original was edited after this scan was prepared. Confirm the identity."
            elif len(originals[code]) > 1 or counts[code] > 1:
                reason = "Several copies could match. Compare both sides and confirm the physical copy."
            elif capture.pair_flagged(row) or capture.pair_flagged(originals[code][0]):
                reason = capture_quality.PAIR
            elif any(not (app.library / (r.get(face) or "")).is_file()
                     for r in (row, originals[code][0]) for face in ("front_file", "back_file")):
                reason = "A scan is missing a side. Compare the available images and confirm the copy."
            elif warning := match_evidence.blocker(app.library, row, originals[code][0]):
                reason = warning
            elif _different_names(row, originals[code][0]) or any(_uncertain(r) for r in (row, originals[code][0])):
                reason = (row.get("identify_note") or "Check the scan and its identity before combining measurements.")
            elif cid in held or candidates[0] in held:
                rejected = reason = "Check the original files and paired faces before linking these scans."
            elif not _exact_replay(app.library, originals[code][0], row):
                row["rescan_suggestion"] = candidates[0]
                reason = ("The identity matches. Compare both faces, cuts and wear. Confirm the same physical "
                          "copy only if you kept track of it. Otherwise keep the scans separate.")
            else:
                _link(row, originals[code][0])
                joined.add(cid)
                continue
            if rejected or row.get("rescan_suggestion") not in candidates:
                row["rescan_suggestion"] = ""
            if not rejected and cid in guesses and guesses[cid][0] in candidates:
                row["rescan_suggestion"] = guesses[cid][0]
            duplicates.hold(row, reason)
        if joined:
            result = commit_links(app, columns, rows, joined)
            job.run_id = result["id"]
        else:
            write_catalogue(app.library, columns, rows)
            result = {}
    messages = [f"{len(joined)} of {cards_of(len(waiting))} of the second look joined to their first scans "
                "and measured on both"]
    if len(joined) < len(waiting):
        messages.append(f"{cards_of(len(waiting) - len(joined))} to confirm in Rescan Center")
    if result.get("pending"):
        messages.append("Review the changed limits in Measurement history")
    return messages


def _uncertain(row: dict) -> bool:
    # Team and position are optional on leader cards. Neither contributes to the identity code.
    optional = {"", "no player position could be read", "no team could be read"}
    return (row.get("status") == "needs_review" or not row.get("front_file")
            or any(note not in optional for note in (row.get("identify_note") or "").split("; ")))


def check_separate(library: Path, row: dict, rows: list[dict]) -> None:
    """Counting a second copy does not resolve conflicting front and back images."""
    if capture.pair_flagged(row):
        return
    originals = _originals(rows)
    candidates = set(_candidates(row, originals))
    # An intervening identity edit or a stale selection invalidates permission
    # to link. It cannot erase a visible contradiction in the intended pair.
    candidates.update(row.get(key) for key in ("rescan_target", "rescan_suggestion", "same_as") if row.get(key))
    if not candidates:
        return
    groups = same_card(rows)
    for cid in tuple(candidates):
        candidates.update(member["card_id"] for member in groups.get(cid, ()))
    for other in rows:
        if other is row or other["card_id"] not in candidates:
            continue
        check = _compare_sources(library, other, row)
        if check.get("print_conflict") or check.get("unaligned"):
            issues = json.loads(row.get("capture_checks") or "[]")
            issues.append({"code": "pair", "side": ""})
            row["capture_checks"] = json.dumps(issues)
            return


def reopen(app, options: dict) -> dict:
    """Separate one complete, proven conflict. No individual capture, owner or history is discarded."""
    ids = options.get("card_ids")
    if not isinstance(ids, list) or not ids:
        raise ApiError("Select all the scans from one copy review.")
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        app._check_selection(rows, ids, options)
        selected = set(ids)
        copies = copy_positions.Inventory(app.library, rows, selected)
        plan = copies.plans.get(ids[0])
        changed = "The copy review changed. Refresh and check the original positions again."
        if not plan or plan["members"] != sorted(ids) or plan != options.get("position_review"):
            raise ApiError(changed, HTTPStatus.CONFLICT)
        if copies.invalid:
            raise ApiError(copy_positions.OWNER_REVIEW, HTTPStatus.CONFLICT)
        originals = [r for r in rows if r["card_id"] in selected]

        def media():
            return [(grader.grade_revision(app.library, row), specimens._sources(app.library, row))
                    for row in originals]

        before = media()
        for row in copies.rows:
            if row["card_id"] in selected:
                # The former group may have informed every projected grade. Activity
                # retains the superseded values, independent PSA records stay in place.
                grader.clear_grade_from_row(row)
                row.update(dict.fromkeys((*MEASURE_COLUMNS, "measurement_revision"), ""))
        remeasure_groups(app.library, copies.rows, selected)
        _, current = read_catalogue(app.library)
        app._check_selection(current, ids, options)
        if current != rows:
            raise ApiError(changed, HTTPStatus.CONFLICT)

        def verify():
            # The catalogue lock cannot prevent a file being replaced outside the app.
            fresh = copy_positions.Inventory(app.library, rows, selected)
            if fresh.plans.get(ids[0]) != plan or fresh.invalid or before != media():
                raise ApiError(changed, HTTPStatus.CONFLICT)

        receipt = activity.commit(app.library, "Separated cards from one feeder pass", (columns, copies.rows),
                                  kind="positions", focus=plan["counted"][0], subjects=selected,
                                  review=lambda db: measurement_review.clear_requests(db, selected),
                                  before_commit=verify)
        return dict(counted=plan["counted"], unassigned=plan["unassigned"], activity_id=receipt)


def resolve(app, options: dict) -> dict:
    cid, decision = _safe_card_id(options.get("card_id")), options.get("decision")
    with app.lock:
        app._require_idle_writer()
        columns, rows = read_catalogue(app.library)
        row = next((r for r in rows if r["card_id"] == cid and duplicates.pending(r)), None)
        if row is None or options.get("stamp") != (row.get("scanned_at") or ""):
            raise ApiError("This scan changed or was already reviewed. Refresh the list.", HTTPStatus.CONFLICT)
        if "_versions" in options:
            targets = [cid, _safe_card_id(options.get("target_id"))] if decision == "link" else [cid]
            app._check_selection(rows, targets, options)
        if decision == "separate":
            check_separate(app.library, row, rows)
            # Moving a disputed scan into Identify must preserve its display angles and checklist choices.
            draft = identity_drafts.current(app.library, row, identity_drafts.records(app.library, ids=[cid]))
            row.update(second_look="", duplicate="", same_as="", rescan_target="", rescan_stamp="", rescan_code="",
                       rescan_reason="", rescan_suggestion="")
            detached = duplicates.mark_same_codes(rows)
            if detached:
                remeasure_groups(app.library, rows, detached)
            if row.get("same_as"):
                row["duplicate"] = duplicates.COPY

            def keep_draft(db):
                if draft and match_evidence.pair_hold(row):
                    draft["signature"] = identity_drafts.signature(app.library, row)
                    identity_drafts.store(db, cid, draft)
                if detached:
                    measurement_review.clear_requests(db, detached)

            receipt = activity.commit(app.library, "Kept scans separate", (columns, rows), focus=cid,
                                      subjects=({cid} | detached) if detached else (), review=keep_draft)
            response = {"card_id": cid, "linked": False, "activity_id": receipt}
            if capture.pair_flagged(row) or match_evidence.pair_hold(row):
                response["check_pair"] = True
            return response
        if decision != "link":
            raise ApiError("Choose the same physical card or keep the scans separate.")
        target = _safe_card_id(options.get("target_id"))
        if target not in _candidates(row, _originals(rows)) or options.get("code") != row.get("card_code"):
            raise ApiError("The original and new scan must have the same verified identity.", HTTPStatus.CONFLICT)
        earlier = next(r for r in rows if r["card_id"] == target)
        if options.get("target_stamp") != earlier.get("scanned_at", ""):
            raise ApiError("The original changed. Compare the scans again.", HTTPStatus.CONFLICT)
        copy_positions.require(app.library, rows, {cid}, proposed=[(cid, target)])
        row["second_look"] = ""
        duplicates.take_back(rows)   # what moved with a link that came into question goes along with this one
        _link(row, earlier)
        row["rescan_suggestion"] = ""
        result = commit_links(app, columns, rows, {cid})
        return {"card_id": target, "linked": True, "run_id": result["id"], "activity_id": result["activity_id"]}


def pull_record(library: Path, row: dict, pulled: bool) -> dict:
    """Record the physical pull independently of a card's grade and identification."""
    existing = measurement_review.queue_records(library).get(row["card_id"], {})
    if existing.get("stamp") != row.get("scanned_at"):
        existing = {"stamp": row.get("scanned_at")}
    existing.pop("returned_for", None)
    return existing | {"pulled": pulled, "pulled_revision": row.get("measurement_revision") or ""}


def pull(app, options: dict) -> dict:
    cid, pulled = _safe_card_id(options.get("card_id")), options.get("pulled")
    if not isinstance(pulled, bool):
        raise ApiError("Choose pulled or still in the box.")
    with app.lock:
        _, rows = read_catalogue(app.library)
        row = next((r for r in rows if r["card_id"] == cid and duplicates.original(r)), None)
        if not row or options.get("stamp") != (row.get("scanned_at") or ""):
            raise ApiError("The card changed. Refresh the list.", HTTPStatus.CONFLICT)
        existing = pull_record(app.library, row, pulled)
        activity.commit(app.library, "Pulled card" if pulled else "Returned card to box", subjects=[cid],
                        review=lambda db: measurement_review.save_record(db, cid, existing))
    return {"card_id": cid, "pulled": pulled}


def center(rows: list[dict], views: list[dict], records: dict[str, dict], *, catalogue_rows=None,
           library: Path | None = None) -> list[dict]:
    all_rows = catalogue_rows if catalogue_rows is not None else rows
    originals = _originals(all_rows)
    positions = _positions(library, all_rows, rows, originals) if library is not None else None
    waiting = capture.saved_targets(library, all_rows) if library is not None else duplicates.waiting_targets(all_rows)
    by_id = {r["card_id"]: r for group in originals.values() for r in group}
    copies = {r["card_id"]: (i, len(group)) for group in originals.values() for i, r in enumerate(group, 1)}
    pending = [r["card_id"] for r in rows if duplicates.pending(r) and r.get("read_warning")]
    drafts = identity_drafts.records(library, ids=pending) if pending and library is not None else {}
    groups = measurement_review._groups(all_rows) if any(r.get("reason") for r in records.values()) else {}
    items = []
    for row, view in zip(rows, views, strict=True):
        cid = row["card_id"]
        view.pop("rescan_blocked", None)
        if positions and cid in positions.blocked:
            view["rescan_blocked"] = positions.blocked[cid]
        elif positions and row.get("same_as") and not row.get("duplicate") and not duplicates.pending(row):
            if problem := positions.pairing(cid, row["same_as"]):
                view["rescan_blocked"] = problem
        if cid in copies:
            view["copy_number"], view["copy_count"] = copies[cid]
        if row.get("duplicate") == duplicates.RESCAN:
            continue
        item = {"card_id": cid, "kind": "capture", "pulled": False, "locations": [], "target_id": "",
                "candidates": [], "requested": False}
        if duplicates.pending(row):
            if library is not None:
                # Pending scans have no Identify item. Bind reviews to both images, even on older photos.
                view["device_review_version"] = identity_drafts.signature(library, row)
                draft = drafts.get(cid, {})
                if draft.get("signature") == view["device_review_version"]:
                    item.update(front_rotation=draft.get("front_rotation", 0),
                                back_rotation=draft.get("back_rotation", 0))
            candidates = _candidates(row, originals)
            target = row.get("rescan_target") or row.get("rescan_suggestion") or ""
            reason = row.get("rescan_reason") or "Confirm the original before combining scans."
            if not row.get("card_code"):
                reason = match_evidence.pair_hold(row) or "Identify this new scan before linking it to an original."
            elif not candidates:
                selected = by_id.get(row.get("rescan_target"))
                if selected and any(row.get(k) != selected.get(k) for k in ("year", "brand")):
                    reason = "The sets differ. Check the year, maker and card size before linking these scans."
                elif selected and row.get("card_number") != selected.get("card_number"):
                    reason = "The card numbers differ. Check both backs before linking these scans."
                else:
                    reason = "No matching original. Check the set and number, or keep this scan separately."
            elif reason in (TARGET_MISMATCH, NO_ORIGINAL):
                reason = "The set and number now match. Compare both sides before confirming the copy."
            if positions and candidates:
                candidates, rejected = _possible(row, candidates, positions)
                if target and target not in candidates:
                    target = ""
                if rejected:
                    reason = rejected
                    if not candidates:
                        view["rescan_blocked"] = rejected
            items.append(item | {"kind": "match", "priority": -1, "target_id": target,
                                 "reason": reason, "candidates": candidates, "facts": match_evidence.facts(row)})
            continue
        if cid in waiting or view.get("grading_status"):
            continue
        review = view["grade_review"]
        record = records.get(cid, {})
        if record.get("stamp") == row.get("scanned_at"):
            item["pulled"] = bool(record.get("pulled"))
        if (miscut.held(row) or protection.held(row) or capture.pair_flagged(row)
                or view.get(scan_backing.COLUMN) in scan_backing.HOLDS):
            continue
        group = groups.get(cid)
        if measurement_review.active(row, record, library=library, group=group):
            # The protected recheck can describe different sites from the saved findings.
            if not record.get("manual") and (
                    record.get("hold_run")
                    or measurement_review.grading_hold(row, record, library=library, group=group)):
                record = record | {"reason": "Latest check (not applied) — " + record["reason"]}
            item.update(priority=record["priority"], reason=record["reason"], locations=record.get("locations", []),
                        requested=True)
            grade_explanation.requested_rescan(review, record)
            view["review_summary"].update(recommendation="Rescan recommended", reason=record["reason"])
        elif (review["action"] == "rescan" or (review["action"] == "optional" and view["closer_look"])
              or (review["action"] != "measure" and any(
                  count is not None and count < 4 for count in (review["front_corners"], review["back_corners"])))):
            urgent = review["edge_status"] in ("sensitive", "incomplete") or not review["front_corners"]
            item.update(priority=2 if urgent else 3 if review["conflict"] or view["closer_look"] else 5,
                        reason=review["advice"], locations=measurement_review.missing_sites(row))
        else:
            continue
        items.append(item)
    return sorted(items, key=lambda item: item["priority"])
