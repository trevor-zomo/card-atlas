"""Card presentation, ROI/grading calculations, field cleaning, and measurement helpers."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import ExitStack, closing, contextmanager
from http import HTTPStatus
from itertools import combinations
from pathlib import Path

from PIL import Image

from card_grading import (
    acquisition_positions,
    activity,
    assess,
    capture,
    card_review,
    condition,
    confidence,
    crossed_sides,
    duplicates,
    edge_review,
    grader,
    identify,
    load_history,
    match_evidence,
    miscut,
    prices,
    protection,
    reader_images,
    rescan_print,
    rgb,
    scan_backing,
    scanner_evidence,
    scans,
    sets,
    storage,
)
from card_grading.app_settings import (
    DEFAULT_SETTINGS,
    KEPT_APART_COLUMN,
    MAX_FIELD_LENGTH,
    TRIAGE_COLUMN,
    ApiError,
    _app_attr,
)
from card_grading.centering import combined, same_border_model, scan_start_candidates
from card_grading.centering import measure_centering as measure_centering_of
from card_grading.defect_evidence import artwork_turns

GRADES = tuple(range(1, 11))
TRIAGE_VALUES = ("", "evaluate", "submit", "pass")
CORNER_CROP_FRACTION = 0.22
SUBMISSION_COLUMNS = [
    "card_id", "batch", "year", "brand", "card_number", "player", "scan_grade",
    "centering_left_right", "centering_top_bottom", "price_ungraded",
    "judged_grade", "judged_price", "est_fee", "est_net_gain", "note", "scan_limit", "judged_basis", "submission_note",
]
CODE_FIELDS = identify.CODE_FIELDS
EDITABLE_FIELDS = (*CODE_FIELDS, "team", "player_position", "status", "note", "own_grade", "value", "rarity",
                   "category", "miscut", "protection", KEPT_APART_COLUMN, TRIAGE_COLUMN, duplicates.DUPLICATE_COLUMN,
                   *prices.PRICE_FIELDS)


def is_unread(row: dict) -> bool:
    """Whether a card still needs its first automatic reading."""
    return identify.needs_read(row)


def load_places(rows: list[dict], library=None, *, groups=None) -> dict[str, tuple[int, int]]:
    """Return order and stack size. A zero size keeps the order for sorting only."""
    if groups is None:
        groups = load_history._groups(library, rows)
    places = {}
    for receipt, _, group in groups.values():
        ids = receipt.get("ids", [])
        order = {cid: i for i, cid in enumerate(ids, 1)}
        if len(order) == len(ids) and all(row["card_id"] in order for row in group):
            places.update({row["card_id"]: (order[row["card_id"]], len(ids)) for row in group})
        else:
            ordered = sorted(group, key=lambda r: int(r["position"]) if str(r.get("position") or "").isdigit() else 0)
            places.update({r["card_id"]: (n, len(ordered)) for n, r in enumerate(ordered, 1)})
    # A stopped pilot adds only its complete pairs. Locate those cards in the
    # reconciled stack while leaving the actual import receipt unchanged.
    for cid, position in acquisition_positions.recovery_positions(library, rows).items():
        if position.requested:
            places[cid] = position.ordinal, position.requested
        else:
            places[cid] = places.get(cid, (0, 0))[0], 0
    return places


def set_aside(row: dict, settings: dict) -> list[str]:
    """Why a card is to be kept apart from its box (see ``prices.set_aside_reasons``), by the library's settings."""
    return prices.set_aside_reasons(row, settings["fee"], settings["min_gain"], settings["keep_value"])


def money(amount: float | None) -> str:
    """An amount as the page gets it: two decimals, and nothing when there is none."""
    return "" if amount is None else f"{amount:.2f}"


def worth(row: dict) -> float:
    """What a card is worth as it is: the value that you gave it, else what it sells for ungraded."""
    return prices.raw_worth(row)


def needs_look(row: dict) -> bool:
    """Whether a card needs a look: its scan does, or it was read and what was read gives no code."""
    return (capture.pair_flagged(row) or row.get("miscut") == miscut.REVIEW
            or bool(row.get(scan_backing.COLUMN) and scan_backing.advice(row))
            or row.get("status") == capture.STATUS_REVIEW
            or (not row.get("card_code") and not is_unread(row)))


def ladder(row: dict, fee: float) -> list[dict]:
    """What a card sells for ungraded and in every grade, as the page shows it, the lowest first.

    ``net`` is what grading it earns in that grade: the price, less the ungraded price and the
    fee. ``mark`` says which grade grading it is judged by and which is its long shot (see
    ``prices.judged_grade`` and ``prices.long_shot``); ``ruled_out`` marks a grade that what was
    measured on its scans does not allow.
    """
    return _ladder(prices.GradingOutlook(row, fee))


def _ladder(outlook: prices.GradingOutlook) -> list[dict]:
    row, ungraded, fee = outlook.row, outlook.raw, outlook.fee
    judged, shot = outlook.judged, outlook.shot
    allowed = (10 if not confidence.scan_record(row) and (prices.own_grade(row) or prices.ai_grade(row))
               else prices.ruled_out_above(row))
    rungs = [{"grade": "raw", "price": money(ungraded or None), "net": "", "mark": "", "ruled_out": False}]
    for grade in prices.display_grades(row):
        price = prices._price(row, prices.GRADED_FIELDS[grade])
        mark = "judged" if judged and judged[0] == grade else "long" if shot and shot[0] == grade else ""
        rungs.append({"grade": str(grade), "price": money(price or None),
                      "net": money(price - ungraded - fee) if price and ungraded and grade <= allowed else "",
                      "mark": mark,
                      "ruled_out": grade > allowed})
    return rungs


def _dpi(row: dict) -> float:
    """The resolution that a card was scanned at; 0 when the catalogue does not say."""
    return scans.valid_dpi(row.get("dpi"))


def card_dpi(row: dict, image: Image.Image, other: Image.Image | None = None) -> tuple[float, bool]:
    """How many pixels an inch of the card takes in its image, and whether the catalogue or the file states it.

    When neither does (a phone photo, a scan that a program has saved again), the card is the ruler:
    its image is cropped to it, and its ``other`` side, which is as long, may be a scan that states
    its resolution. If not, how long a card is, is known. What the catalogue says of a card with a
    photo is of the side that was scanned.
    """
    def stated_of(side: Image.Image) -> float | None:
        return (row.get("capture_source") != "photo" and _dpi(row)) or scans.stated_dpi(side)

    if stated := stated_of(image):
        return stated, True
    if other is not None and (stated := stated_of(other)):
        return stated * max(image.size) / max(other.size), False
    mini = row.get(capture.SIZE_COLUMN) == scans.MINI or (row.get("brand") or "").upper().endswith(sets.MINI_BRAND)
    return max(image.size) / scans.CARD_SIZES_INCHES[scans.MINI if mini else scans.STANDARD][1], False


def finest_scans(rows: list[dict]) -> dict[str, float]:
    """For every card: the highest resolution (dpi) among its scans, those of a second look counted in."""
    groups = measurement_groups(rows)
    return {row["card_id"]: max(_dpi(scan) for scan in groups.get(row["card_id"], [row])) for row in rows}


def photo_groups(rows: list[dict]) -> set[str]:
    """A phone image can supply any of a copy’s measured corners, even after a later scanner pass."""
    photos = {r["card_id"] for r in rows if r.get("capture_source") == "photo"}
    if not photos:
        return set()
    groups = measurement_groups(rows)
    return photos | {r["card_id"] for cid in photos for r in groups.get(cid, ())}


def closer_look(row: dict, settings: dict, finest_dpi: float) -> str:
    """Why a card is to be scanned once more for a closer look, in a few words; empty when it is not.

    That is a card that grading could pay for (it is worth grading as it is judged, or as its
    long shot: see ``card_view``), whose scans leave that grade open and have not shown enough
    to rest it on: fewer than four corners of its front, or nothing at ``condition.FINE_DPI`` or
    more. A second look at 600 dpi with the opposite edge first can show the rest. The card is
    off the list once its scans show all four corners at such a resolution, or rule the grade
    out so that grading no longer pays. A rescan is no card of its own, and is never on it.
    """
    return _closer_look(prices.GradingOutlook(row, settings["fee"]), settings["min_gain"], finest_dpi)


def _closer_look(outlook: prices.GradingOutlook, min_gain: float, finest_dpi: float) -> str:
    row = outlook.row
    if row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN or miscut.held(row):
        return ""
    if not any(earned is not None and earned >= min_gain for earned in (outlook.gain, outlook.long_gain)):
        # An incomplete inspection can justify another look without valuing the copy at a forecast grade.
        # An owner's grade can justify inspecting missing evidence, never credit a payout for it.
        own = prices.own_grade(row)
        cap = prices.scan_grade(row) or own
        if (not cap and not (row.get("corners_seen") or "").strip()
                and (prior := prices.recorded_condition(row)) and (center := prices.centring_grade(row))):
            # A historical limit can prioritize missing measurements, but
            # cannot supply a current condition estimate or grading gain.
            cap = min(center, prior)
        if (not outlook.raw or not cap or row.get("ai_grade") or confidence.capture_issue(row)
                or not any(grade <= min(cap, prices.ruled_out_above(row)) and (not own or grade == own)
                           and prices._price(row, column) >= outlook.raw + outlook.fee + min_gain
                           for grade, column in prices.GRADED_FIELDS.items())):
            return ""
    seen = (row.get("corners_seen") or "").strip()
    reasons = []
    if not seen.isdigit():
        reasons.append("not measured yet")
    elif int(seen) == 0:
        reasons.append("no corner of the front seen")
    elif int(seen) < len(condition.CORNERS):
        reasons.append(f"{seen} of {len(condition.CORNERS)} front corners seen")
    if finest_dpi < condition.FINE_DPI:
        reasons.append(f"scanned at {finest_dpi:.0f} dpi only" if finest_dpi else "resolution of its scan not known")
    else:
        sites = (row.get("measured_sites") or "").split("|")
        for side, count in (("front", seen), ("back", row.get("back_corners_seen") or "")):
            coarse = sum(site.startswith(side + " ") and site.endswith(SEEN_COARSELY) for site in sites)
            if coarse and str(count).isdigit():
                reasons.append(f"{int(count) - coarse} of {len(condition.CORNERS)} {side} corners seen at "
                               f"{condition.FINE_DPI} dpi or more")
                break
    return "; ".join(reasons)


def for_review(row: dict, hold: str = "") -> dict:
    """Hide superseded projections while retaining the original row for edits, undo and review."""
    if confidence.repeated_image(row) or confidence.capture_issue(row) == confidence.PAIR_ISSUE:
        hold = "pair"
    if not hold and scan_backing.issue(row):
        hold = "missing"
    if not hold and row.get(scan_backing.COLUMN) in scan_backing.HOLDS:
        hold = row[scan_backing.COLUMN]
    if "card_id" in row and "front_file" not in row and "back_file" not in row:
        row = row | {"front_file": "", "back_file": ""}
    if ((hold == "pair" or scan_backing.moved_pair(row))
            and row.get("price_product") and row["price_product"] != prices.BY_HAND):
        row = row | {"price_unconfirmed": True, "price_note": prices.PAIR_QUOTE}
    if not hold:
        return row
    if hold == "protected":
        return row | {"protection": protection.REUSED} | dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), "")
    if (hold in ("missing", "pair") and row.get("card_code") and row.get("read_by") != identify.BY_HAND
            and (row.get(reader_images.MEDIA) or row.get("read_source") in ("reader", "device")
                 or hold == "pair" and row.get("read_by") and row.get("front_input_sha256")
                 and row.get("back_input_sha256"))):
        # Keep the recorded identity and prices for history. A changed scan
        # cannot supply the current inventory, price, or submission decision.
        row = row | {"card_code": "", "identify_note": reader_images.REVIEW,
                     "status": "needs_review", "price_unconfirmed": True}
    if hold == scan_backing.RECHECK and row.get(scan_backing.MEASURE_MEDIA):
        # An unconfirmed receipt is not current evidence of four intact
        # corners. Keep measurements in history and out of active estimates.
        return row | dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), "") | {hold: "yes"}
    if hold == scan_backing.PROTECTED_PEER:
        # The loose pass can be measured again. Do not label its paper
        # protected or reuse readings that may come from a holder.
        return (row | dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), "")
                | {scan_backing.RECHECK: hold})
    if hold in scan_backing.UNBOUND_FRAME_RECHECKS:
        # Preserve the earlier report of wear as a warning. An unbound
        # reading cannot establish counts, a ratio or an intact corner.
        fields = dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), "")
        return row | fields | {scan_backing.RECHECK: hold, "corner_wear": row.get("corner_wear") or ""}
    if disputed := scan_backing.FRAME_RECHECKS.get(hold):
        # An outline that may be a scanner bed or a printed frame cannot
        # supply current corner counts, even if the old row recorded four.
        # Preserve the saved measurements, wear notes and source receipts.
        shown = row | {scan_backing.RECHECK: hold}
        for face in disputed:
            shown["corners_seen" if face == "front" else "back_corners_seen"] = ""
        for name in ("measured_sites", scan_backing.MERGED_TIPS, scan_backing.UNVERIFIED_TIPS,
                     scan_backing.COLUMN, scan_backing.EXTRA):
            if isinstance(value := row.get(name), str) and value:
                shown[name] = "|".join(site for site in value.split("|") if site.partition(" ")[0] not in disputed)
        return shown
    if hold in scan_backing.PROJECTION_HOLDS:
        return row | {hold: "yes"}
    fields = dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), "")
    fields[scan_backing.COLUMN] = hold
    return row | fields


def card_view(row: dict, settings: dict | None = None, places: dict | None = None,
              finest: dict[str, float] | None = None, *, has_photo: bool = False, hold: str | None = None,
              price_issues: dict[str, str] | None = None) -> dict:
    """A card as the page gets it: its row, and what follows from it.

    That is the grade that grading it is judged by and the higher grade that it may still reach
    (see ``prices.judged_grade`` and ``prices.long_shot``), what grading it earns at the
    library's fee and whether that is enough (``worth_grading``, ``long_shot``), why it is to be
    set aside (the reasons, with "; " between them), why it is on the closer-look list
    (``finest`` says how fine the scans of every card are: see ``finest_scans``), and its place
    in its feeder load. All of it is worked out here, once: the page and the apps only show it.
    """
    version = activity.version(row)
    if price_issues is not None:
        row = prices.checked_quote(row, price_issues)
    # Only an explicit, current all-clear can supersede the former shared-DPI
    # check. Keep the saved result untouched and withhold its measurements.
    if (hold == "" and row.get(scan_backing.COLUMN) == "missing" and scan_backing._mixed_photo(row)
            and not protection.held(row) and not scan_backing.issue(row)):
        row = row | dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), "")
    row = for_review(row, hold or "")
    # the fingerprints are only of use to the duplicate check
    view = {column: value for column, value in row.items()
            if column not in storage.COLUMNS and column not in (duplicates.FINGERPRINT_COLUMN, confidence.EDGE_COLUMN,
                              "measured_sites", "measurement_revision", condition.BACK_CENTERING_GRADE,
                              "rescan_step", "rescan_run", "rescan_sites",
                              "front_input_sha256", "back_input_sha256", "source_digest", "manifest_sha256",
                              "front_page_pixels", "back_page_pixels", "protected_input_sha256",
                              "protected_pair_sha256", "prior_pages",
                              "front_crop_sha256", "back_crop_sha256", "front_backing_sha256", "back_backing_sha256",
                              scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA, reader_images.MEDIA,
                              "inherited_set", duplicates.MOVED_COLUMN)}
    if view.get(scan_backing.MERGED_TIPS) and not view.get(scan_backing.UNVERIFIED_TIPS):
        # Older rows labelled every gap in the first pair as supplied by a
        # rescan. Correct the display without changing the saved readings or seal.
        absent = set(view.pop(scan_backing.MERGED_TIPS).split("|"))
        view.update(scan_backing.linked_tips(absent, (row.get("measured_sites") or "").split("|")))
    view["location"] = storage.describe(row)
    view["edit_version"] = version
    if protection.held(row) or capture.pair_flagged(row):
        # Also guard imported catalogues that already contain stale estimates.
        # A personal grade belongs to the collector and remains labelled as such.
        view.update(dict.fromkeys((*MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS), ""))
    valuation = row | {"capture_source": "photo"} if has_photo else row
    view["price_unconfirmed"] = prices.unconfirmed_price(valuation)
    if view["price_unconfirmed"]:
        # Retain the listing's name and explanation. It belongs to an unconfirmed identity.
        view.update(dict.fromkeys((*prices.PRICE_FIELDS, "price_dearest"), ""))
        if not view.get("price_note"):
            view["price_note"] = prices.CHECK_QUOTE
    else:
        for column in (*prices.PRICE_FIELDS, "price_dearest"):
            if view.get(column):
                view[column] = prices.display_amount(view[column])
    if own := prices.own_grade(valuation):
        view["own_grade"] = str(own)
    if not prices.ai_grade(valuation):
        view.update(dict.fromkeys(grader.AI_GRADE_COLUMNS, ""))
    if not prices.condition_grade(valuation):
        view["condition_grade"] = ""
    if row.get(scan_backing.RECHECK) == scan_backing.PROTECTED_PEER:
        view[scan_backing.RECHECK] = "yes"
    if faces := scan_backing.FRAME_RECHECKS.get(row.get(scan_backing.RECHECK)):
        view[scan_backing.RECHECK] = "yes"
        if "front" in faces:
            view.update(dict.fromkeys(assess.CENTERING_COLUMNS, ""))
        if "back" in faces and view.get("condition_note"):
            # Only replace the generated back ratio, never the collector's note or observed wear.
            view["condition_note"] = "; ".join(
                "check the printed frame on the back" if re.fullmatch(r"back off centre \(\d+/\d+ or \d+/\d+\)", note)
                else note for note in view["condition_note"].split("; "))
    if miscut.held(row):
        # Keep the measurements available if review clears the flag. A standard
        # centering ratio or learned grade is misleading on a split design.
        view.update(dict.fromkeys((*assess.CENTERING_COLUMNS, "condition_grade", "condition_note",
                                   "corner_wear", "border_marks", *grader.AI_GRADE_COLUMNS), ""))
        prices.forget_prices(view)
        view["price_note"] = miscut.PRICE_NOTE
    # Older catalogues acquire these columns on the first relevant import or edit.
    # Give both clients the same shape even before that happens.
    for column in ("image_revision", "protection", "front_original", "back_original"):
        view[column] = row.get(column) or ""
    effective_settings = settings or DEFAULT_SETTINGS
    fee, min_gain = effective_settings["fee"], effective_settings["min_gain"]
    view["unread"], view["needs_look"] = is_unread(row), needs_look(row)
    outlook = prices.GradingOutlook(valuation, fee)
    reason = prices.submission_hold(valuation, outlook.judged)
    view["submission_eligible"] = not reason
    if reason and reason != prices.NEEDS_RAW and (valuation.get("card_id") or confidence.has_capture(valuation)):
        # The price ladder remains available, without treating a ceiling as a prediction.
        outlook.judged = outlook.shot = outlook.gain = outlook.long_gain = None
    view["worth"] = money(outlook.worth or None)
    judged, centring = outlook.judged, prices.centring_grade(row)
    # While a first measurement is pending, keep the exact quote next to
    # the owner's entry. It supplies no gain, recommendation or CSV projection.
    if (not judged and (own := prices.own_grade(valuation))
            and not any(valuation.get(k) for k in ("corners_seen", "back_corners_seen", "condition_grade",
                                                   "centering_worst", "scan_grade"))
            and not confidence.pair_issue(valuation)
            and (amount := prices._price(valuation, prices.GRADED_FIELDS[own]))):
        judged = (own, amount)
    view["judged_grade"], view["judged_price"] = (str(judged[0]), f"{judged[1]:.2f}") if judged else ("", "")
    view["centring_grade"] = "" if centring is None else str(centring)
    # the highest grade that nothing seen on the scans rules out: by the centring, the corners and the border
    scanned = prices.scan_grade(valuation)
    view["scan_grade"] = "" if scanned is None else str(scanned)
    shot = outlook.shot
    view["long_grade"], view["long_price"] = (str(shot[0]), f"{shot[1]:.2f}") if shot else ("", "")
    # what grading earns in the grade that the card is judged by, and in the higher one that it may reach
    gain, long_gain = outlook.gain, outlook.long_gain
    view["grading_gain"], view["long_gain"] = money(gain), money(long_gain)
    supported = outlook.supports_advice(min_gain)
    view["worth_grading"] = supported and gain is not None and gain >= min_gain
    view["long_shot"] = (long_gain is not None and long_gain >= min_gain and not view["worth_grading"]
                         and outlook.supports_advice(min_gain, higher=True))
    view["grading_note"] = (reason if reason and confidence.has_capture(valuation) else outlook.note())
    view["ladder"] = _ladder(outlook)
    if view["price_unconfirmed"]:
        view.update(ladder=[], grading_note="")
    view["set_aside"] = "; ".join(outlook.set_aside(min_gain, effective_settings["keep_value"]))
    # Keep the physical pull alert for a valuable copy already in the owner's queue.
    # A price at the owner's grade can justify separate handling without earning a gain.
    if (view.get(TRIAGE_COLUMN) == "submit" and gain is None and outlook.raw and scanned
            and (own := prices.own_grade(valuation)) and own <= scanned and not confidence.pair_issue(valuation)
            and confidence.ai_issue(valuation) and (column := prices.GRADED_FIELDS.get(own))
            and (quote := prices._price(valuation, column)) >= outlook.raw + fee + min_gain):
        notice = (f"Check the physical card. The quote of ${quote:,.2f} at your grade of {own} is hypothetical. "
                  "The incomplete scan cannot support a submission estimate.")
        view["set_aside"] = "; ".join(filter(None, (view["set_aside"], notice)))
    dpi = (finest or {}).get(row.get("card_id"), _dpi(row))
    view["closer_look"] = _closer_look(outlook, min_gain, dpi)
    order, size = (places or {}).get(row.get("card_id"), (0, 0))
    view["load_place"], view["load_size"] = (order, size) if size else ("", "")
    if order and not size:
        view["receipt_order"] = order
    # (a mark that is no longer one, from a catalogue of before: the closer-look list has taken its place)
    view[TRIAGE_COLUMN] = view.get(TRIAGE_COLUMN) if view.get(TRIAGE_COLUMN) in TRIAGE_VALUES else ""
    # how many of the front's four corners a scan showed; empty for a card that was not measured (or not since
    # that is counted)
    view.setdefault("corners_seen", "")
    ai_probs = grader.parse_probs(view.get("ai_probs"))
    view.setdefault("ai_grade", "")
    view.setdefault("ai_expected", "")
    view.setdefault("ai_probs", "")
    view.setdefault("ai_model", "")
    view["ai_prob_map"] = {str(grade): prob for grade, prob in sorted(ai_probs.items())} if ai_probs else {}
    view["ai_ev"] = outlook.model_average if ai_probs else None
    view["grade_review"] = confidence.review(row, dpi, ai_probs, has_photo=has_photo)
    view.pop(grader.AI_MEDIA, None)
    view.pop(grader.AI_EVIDENCE, None)
    # Use the complete record for site and edge evidence. These fields stay out of the response.
    # Suppressing stale model output must not erase the only trace of an earlier scan.
    view["review_summary"] = card_review.summary(valuation | view, effective_settings, ai_probs,
                                                 captured=confidence.has_capture(valuation))
    # Never echo a stored proof. A successful check can have an empty warning map.
    view.pop("price_authority", None)
    view.pop("same_files_as", None)
    view.pop("rescan_blocked", None)
    if isinstance(price_issues, prices.PriceIssues) and (proof := price_issues.authority(view)):
        view["price_authority"] = proof
    return view


def submission(rows: list[dict], fee: float, holds: dict[str, str] | None = None, *,
               photos: set[str] | None = None, conflicts: set[str] | None = None) -> dict:
    """What the cards that are marked to be sent in for grading come to (``triage`` says "submit").

    Count an increase over raw only when both prices are available. Otherwise the
    card contributes its known raw value on both sides and still costs its fee.
    ``net`` is what is left of that after the cards' ungraded prices and the fees.
    """
    photos = photo_groups(rows) if photos is None else photos
    cards = [for_review(row | {"capture_source": "photo"} if row.get("card_id") in photos else row,
                        (holds or {}).get(row.get("card_id"), "")) for row in rows
             if (row.get(TRIAGE_COLUMN) or "") == "submit"]
    raw = graded = 0.0
    for row in cards:
        ungraded = prices._price(row, "price_ungraded")
        raw += ungraded
        disputed = conflicts and row.get("card_id") in conflicts
        judged = prices.submission_quote(row) if ungraded and not disputed else None
        graded += judged[1] if judged else ungraded
    return {"cards": len(cards), "fees": money(len(cards) * fee), "raw_value": money(raw),
            "graded_value": money(graded), "net": money(graded - raw - len(cards) * fee)}


def cards_of(number: int) -> str:
    """ "1 card", "2 cards": how the app says how many cards something is about."""
    return f"{number} card" if number == 1 else f"{number} cards"



def clean_field(field: str, value: object) -> str:
    """A value that was typed into the app, as the catalogue stores it. Raises ApiError when it is not valid."""
    text = " ".join(str(value if value is not None else "").split())
    if len(text) > MAX_FIELD_LENGTH:
        raise ApiError(f"{field}: at most {MAX_FIELD_LENGTH} characters")
    if not text:
        if field == "status":
            raise ApiError("status: ok or needs_review")
        return ""
    if field == "own_grade":
        if not text.isdigit() or int(text) not in GRADES:
            raise ApiError(f"own grade: a whole number from {GRADES[0]} to {GRADES[-1]}")
        return str(int(text))
    if field == "value" or field in prices.PRICE_FIELDS:
        amount = prices._amount(text)   # as the price guide's: "12,50" is 12.50, and "1,250" is 1250.00
        if not amount:
            raise ApiError(f"{field.replace('_', ' ')}: an amount such as 12.50")
        return amount
    if field == "year" and not re.fullmatch(r"(18|19|20)\d\d", text):
        raise ApiError("year: four digits, such as 1981")
    if field == "protection" and text != protection.MANUAL:
        raise ApiError("Choose a loose card or an image taken through a sleeve or holder.")
    if field == "miscut" and text not in (miscut.REVIEW, miscut.MARKED):
        raise ApiError("Choose review, marked or a standard cut.")
    if field == "status" and text not in (capture.STATUS_OK, capture.STATUS_REVIEW):
        raise ApiError("status: ok or needs_review")
    if field == duplicates.DUPLICATE_COLUMN and text not in (duplicates.RESCAN, duplicates.COPY):
        raise ApiError("duplicate: rescan, copy or nothing")
    if field == KEPT_APART_COLUMN and text != "yes":
        raise ApiError("kept apart: yes or nothing")
    if field == TRIAGE_COLUMN:
        lowered = text.lower()
        if lowered not in TRIAGE_VALUES:
            raise ApiError("triage: evaluate, submit, pass or nothing")
        return lowered
    if field == "card_number":   # "#371" and "No. 371" are 371
        text = re.sub(r"^(?:#|no\.|no(?=\s))\s*(?=\w)", "", text, flags=re.IGNORECASE)
    # a team and a position are kept in one form, however they are typed ("Cubs", "Shortstop")
    if field == "team":
        return identify.team_name(text)
    if field == "player_position":
        return identify.position_name(text) or text
    return text.upper() if field in ("player", "brand", "card_number") else text


# what is worked out from the images of a card about its condition, and the grade that all of it allows
# (what the page shows as "looks 8": see ``prices.scan_grade``)
MEASURE_COLUMNS = [*assess.CENTERING_COLUMNS, *condition.CONDITION_COLUMNS, confidence.EDGE_COLUMN, "measured_sites",
                   scan_backing.COLUMN, scan_backing.EXTRA, scan_backing.CONFLICT, scan_backing.ASSESSMENT,
                   *scan_backing.OPTIONAL_READINGS, prices.SCAN_GRADE_COLUMN]


def is_stale(row: dict) -> bool:
    """Whether a previously measured card still needs the corner and feed-edge checks."""
    if protection.held(row):
        return False
    return (not row.get("corners_seen") or not row.get(confidence.EDGE_COLUMN)) and any(
        row.get(column) for column in MEASURE_COLUMNS)


def measure_images(images: list[tuple[Image.Image, Image.Image | None, bool, float]], dpi: float,
                   *, sources: list[dict] | None = None, fine_faces: list[set[str]] | None = None) -> dict:
    """Shared measurement path for open duplex scans, including in-memory consistency trials."""
    support = scan_backing.support(sources, images)
    scans = [(front, back, cut, None, resolution) for front, back, cut, resolution in images]
    review = support or any(edge_review.loose_scan_pair(row) for row in sources or ())
    assessed = (condition.assess_scans(scans, dpi, support=support, review_sources=sources)
                if review else condition.assess_scans(scans, dpi))
    card_scans, centrings, edges, starts = [], [], [], []
    # One conflicting landmark invalidates the combined ratios. Keep the observed wear.
    print_conflicts = set(assessed.landmark_conflicts)
    for i, (pair, centring) in enumerate(zip(images, assessed.front_centrings, strict=True)):
        front, back, cut_off, resolution = pair
        if centring and "front" not in assessed.landmark_conflicts:
            candidates = scan_start_candidates(front) if cut_off and min(front.size) >= 50 else ("",)
            if (len(candidates) == 1 and "front" not in print_conflicts
                    and confidence.disputed_front(front, centring, candidates[0])):
                print_conflicts.add("front")
            # A hypothetical border belongs to its sensitivity trial. A tie
            # cannot name the clipped edge for the saved measurement.
            if len(candidates) == 1 or not centring.made_up:
                centrings.append(centring.scaled(dpi / resolution))
                starts.append(candidates[0] if len(candidates) == 1 else "")
                if support:
                    edges.append(support[i]["front"])
        card_scans.append((front, back, cut_off, centring, resolution))
    centring = combined(centrings, support=edges, for_assessment=True)
    columns = {} if centring is None else {
        "centering_left_right": centring.left_right, "centering_top_bottom": centring.top_bottom,
        "centering_worst": f"{centring.worst:.0f}"}
    if print_conflicts:
        columns[scan_backing.PRINT_CONFLICT] = "|".join(sorted(print_conflicts))
    if centring and centring.made_up:
        columns["centering_inferred"] = centring.made_up
    elif centring and centring.cropped:
        columns["centering_cropped"] = centring.cropped
    elif centring and not centring.framed and starts and starts[0] and len(set(starts)) == 1:
        # The visible plain border can end at the scanner boundary. Its true
        # width is unknown until an aligned scan shows that edge from the other end.
        columns["centering_cropped"] = starts[0]
    columns.update(assessed.columns())
    columns["measured_sites"] = "|".join(assessed.observed)
    if len(assessed.pass_corners) > 1:
        absent = scan_backing.SITES - assessed.pass_corners[0]
        columns.update(scan_backing.linked_tips(absent, assessed.observed))
    if sources:
        columns.update(scan_backing.coverage(sources, images, assessed.pass_corners))
    if support:
        conflicts = list(assessed.conflicts)
        previous = combined(centrings, for_assessment=True)
        prior_limit = prices.centring_grade({"centering_worst": f"{previous.worst:.0f}"}) if previous else None
        if prior_limit and prior_limit < (prices.centring_grade(columns) or 0):
            conflicts.append("front centering")
        columns[scan_backing.CONFLICT] = "|".join(conflicts)
    columns[confidence.EDGE_COLUMN] = confidence.check_edges(
        card_scans, dpi, prices.scan_grade(columns), support=support, skip_first=False)
    if fine_faces is not None:
        _without_coarse_ten(columns, assessed.pass_corners, fine_faces, support)
    # Keep raw ceilings and sensitivity results intact, then hold the numeric projection.
    columns.update(assessed.reviews)
    return columns


# Follows a corner in ``measured_sites`` that only the coarser of a card's scans showed.
SEEN_COARSELY = " (coarse)"


def _without_coarse_ten(columns: dict, observations: tuple, fine_faces: list[set[str]], support) -> None:
    """Tie resolution to the same face and pass that supplied a corner, including the reverse.

    Upsampling, a different corner at 600 dpi, or a finer scan rejected for inadequate
    backing at this site cannot establish additional detail in the retained measurement.
    """
    covered = set((columns.get(scan_backing.COLUMN) or "").split("|"))
    fine = set()
    for i, (seen, faces) in enumerate(zip(observations, fine_faces, strict=True)):
        for location in seen:
            side, corner = location.split()
            if side in faces and (location not in covered or corner in support[i][side]):
                fine.add(location + " corner")
    recorded = set(columns["measured_sites"].split("|")) - fine
    coarse = [site for side in ("front", "back") for name in condition.CORNERS
              if (site := f"{side} {name} corner") in recorded]
    if coarse and any(fine_faces):
        columns["measured_sites"] = "|".join([columns["measured_sites"], *(site + SEEN_COARSELY for site in coarse)])
    if coarse and prices.condition_grade(columns) == 10:
        what = (f"nothing found at the {' and the '.join(coarse)}, seen too coarsely to tell a 10 from a 9"
                if any(fine_faces)
                else "nothing found at a resolution that is not known, which cannot tell a 10 from a 9")
        columns["condition_grade"] = "9"
        columns["condition_note"] = "; ".join(filter(None, (
            what + ": scan at 600 dpi to look closer", columns["condition_note"])))
        if edges := json.loads(columns[confidence.EDGE_COLUMN]):
            columns[confidence.EDGE_COLUMN] = json.dumps(
                list(dict.fromkeys(grade and min(grade, 9) for grade in edges)), separators=(",", ":"))


class _Unaligned(Exception):
    """The two prints cannot establish a common corner orientation."""


class _PrintConflict(_Unaligned):
    """The scans have a common layout but contain conflicting printed detail."""


def _same_way_up(first: Image.Image, image: Image.Image) -> Image.Image:
    """A face in a later scan of a card, turned in memory to lie as it does in the first one.

    Turn the recorded feed edge with the print so the same physical corners stay excluded.
    """
    turns = 0 if image is first else artwork_turns(first, image)
    if turns is None:
        # A literal replay has no independent information, but comparing it in its
        # stored orientation is well-defined even on a completely blank design.
        if first == image and scans.feed_edge(first) == scans.feed_edge(image):
            return image
        raise _Unaligned
    return scans.rotated_card(image, -90 * turns) if turns else image


def _checked_face(previous: list[Image.Image], image: Image.Image) -> Image.Image:
    """Compare the same face at native resolution before doing any DPI normalization."""
    aligned = _same_way_up(previous[0], image) if previous else image
    # An indistinct first exposure cannot clear a conflict between two sharper ones.
    if any(rescan_print.conflicting_print(earlier, aligned) for earlier in previous):
        raise _PrintConflict
    previous.append(aligned)
    return aligned


_SPAN_TOLERANCE = 1.15


def compatible_spans(first: float, second: float) -> bool:
    """Retain the feeder's existing tolerance for differing working crops."""
    low, high = sorted((first, second))
    return low > 0 and high / low <= _SPAN_TOLERANCE


def feed_dimensions(image: Image.Image, edge: str) -> tuple[int, int]:
    """Leading span, then distance along the transport."""
    return image.size if edge in ("top", "bottom") else image.size[::-1]


FeedProfile = tuple[int, int, float | None]


def feed_profile(image: Image.Image) -> FeedProfile | None:
    """Record only native spans and trustworthy calibration, before resampling."""
    if edge := scans.feed_edge(image):
        return *feed_dimensions(image, edge), scans.stated_dpi(image)
    return None


def _perpendicular_widths(lf: float, ff: float, lb: float, fb: float, *, physical: bool = True) -> bool:
    """Check physical widths even when transport clipping has reversed the apparent aspect."""
    short, long = sorted((lf, lb))
    return (not compatible_spans(short, long) and ff <= lb * _SPAN_TOLERANCE and fb <= lf * _SPAN_TOLERANCE
            and any(compatible_spans(short * large, long * small)
                    and (not physical or compatible_spans(short, small) and compatible_spans(long, large))
                    for small, large in scans.CARD_SIZES_INCHES.values()))


def _double_width_issue(front: FeedProfile, back: FeedProfile) -> str | None:
    """Check a possible pair of same-axis crops at 1x and 2x with a lost density tag.

    Only the leading span survives transport clipping. For long-edge feed
    this is also the long side used by card_dpi. For short-edge feed the
    apparent long dimension can stop being a usable ruler on either face.
    This is a veto only. Never supply an inferred DPI to the grader.
    """
    (a, across_a, da), (b, across_b, db) = sorted((front, back), key=lambda span: span[0])
    if not compatible_spans(2 * a, b):
        return None
    dpi = da or (db / 2 if db else 300)
    for short, long in scans.CARD_SIZES_INCHES.values():
        if (compatible_spans(a, dpi * long) and compatible_spans(b, 2 * dpi * long)
                and across_a <= dpi * short * _SPAN_TOLERANCE and across_b <= 2 * dpi * short * _SPAN_TOLERANCE):
            return ""
        if (compatible_spans(a, dpi * short) and compatible_spans(b, 2 * dpi * short)
                and (across_a <= a or across_b <= b or not compatible_spans(across_a * b, across_b * a))):
            return "scale"
    return None


def feed_issue(front: FeedProfile | None, back: FeedProfile | None) -> str:
    """Veto conflicting feed markers separately from unresolved image scale."""
    if not front or not back:
        return ""
    lf, ff, fd = front
    lb, fb, bd = back
    if min(lf, ff, lb, fb) <= 0:
        return ""
    if fd and bd:
        lf, ff, lb, fb = lf / fd, ff / fd, lb / bd, fb / bd
        # Transport clipping can shorten both faces beyond the usual crop
        # tolerance. A wider leading edge paired with a shorter transport or
        # similarly clipped spans bounded by the perpendicular widths is
        # incompatible even if neither length matches the opposite width.
        if _perpendicular_widths(lf, ff, lb, fb) or not compatible_spans(lf, lb) and (
            ((lf - lb) * (ff - fb) < 0 and not compatible_spans(ff, fb))
            or (compatible_spans(ff, fb) and ff <= lb * _SPAN_TOLERANCE and fb <= lf * _SPAN_TOLERANCE)
        ):
            return "alignment"
    else:
        # Native 300/600 dpi geometries can expose a contradiction when
        # a JPEG has lost a tag. These hypotheses never calibrate a face.
        if any(_perpendicular_widths(lf / a, ff / a, lb / b, fb / b)
               for a in ((fd,) if fd else (300, 600)) for b in ((bd,) if bd else (300, 600))):
            return "alignment"
        if not fd and not bd and _perpendicular_widths(lf, ff, lb, fb, physical=False):
            # Even without a nominal 300/600 fit, orthogonal spans at a
            # common unknown resolution cannot confirm a duplex pairing.
            return "alignment"
        if (issue := _double_width_issue(front, back)) is not None:
            return issue
        if (lf - ff) * (lb - fb) < 0 and not compatible_spans(lf, ff) and not compatible_spans(lb, fb):
            # A severely clipped 2x pass can mimic a turn. Without both
            # tags, neither a turn nor an exact scale has been established.
            if (compatible_spans(min(lf, lb) * 2, max(lf, lb))
                    and ff * fb <= lf * lb * _SPAN_TOLERANCE):
                return "scale"
            if (compatible_spans(lf * lb, ff * fb)
                    or not compatible_spans(lf, lb) and ff * fb <= lf * lb * _SPAN_TOLERANCE):
                return "alignment"
    if compatible_spans(lf, lb):
        return ""
    return "alignment" if compatible_spans(lf, fb) or compatible_spans(ff, lb) else ""


def contradictory_feeds(front: FeedProfile | None, back: FeedProfile | None) -> bool:
    return feed_issue(front, back) == "alignment"


def pass_issue(front: Image.Image, back: Image.Image) -> str:
    return feed_issue(feed_profile(front), feed_profile(back))


def contradictory_pass(front: Image.Image, back: Image.Image) -> bool:
    return contradictory_feeds(feed_profile(front), feed_profile(back))


def _feed_orientation(front: Image.Image, back: Image.Image | None) -> int | None:
    """A physical turn moves the two aligned feed markers by equal angles in opposite directions.

    This can rule out a contradictory pair. Agreement alone never establishes a shared physical copy.
    """
    if back is not None and (a := scans.feed_edge(front)) and (b := scans.feed_edge(back)):
        return (scan_backing.AXES.index(a) + scan_backing.AXES.index(b)) % 4
    return None


def feed_change(first: Image.Image, aligned: Image.Image) -> int | None:
    """Quarter turns between known paper feed directions on the same face."""
    if (a := scans.feed_edge(first)) and (b := scans.feed_edge(aligned)):
        return (scan_backing.AXES.index(b) - scan_backing.AXES.index(a)) % 4
    return None


def duplex_conflict(pairs: dict, changes: list[int]) -> bool:
    """Veto contradictory transport or a decisive swap. Agreement never establishes a shared copy."""
    if len(changes) == 2 and sum(changes) % 4:
        return True
    if len(pairs) < 2:
        return False
    a, b = pairs["front"]
    c, d = pairs["back"]
    return contradictory_pass(a, c) or contradictory_pass(b, d) or crossed_sides.crossed_sides(a, c, b, d)


def comparison_files(library: Path, first: dict, second: dict) -> tuple:
    """Freeze the two face pairs together before comparing either one."""
    root = library.resolve()
    pairs = []
    for side in ("front", "back"):
        try:
            paths = tuple((root / (row.get(side + "_file") or "")).resolve() for row in (first, second))
            if not all(path.is_relative_to(root) for path in paths):
                continue
            stamps = tuple(scanner_evidence.file_stamp(path) for path in paths)
            if all(stamps):
                pairs.append((side, paths, stamps))
        except (OSError, ValueError):
            continue
    return tuple(pairs)


@contextmanager
def open_comparison(files: tuple):
    """Use one decode per image for both checks and discard all pixels before caching a verdict."""
    with ExitStack() as stack:
        yield {side: tuple(stack.enter_context(Image.open(path)) for path in paths)
               for side, paths, _ in files}
    for _, paths, stamps in files:
        if stamps != tuple(scanner_evidence.file_stamp(path) for path in paths):
            raise ApiError("A scan changed while comparing. Check both images again.", HTTPStatus.CONFLICT)


def _intact_legacy_ai_media(library: Path, row: dict) -> bool:
    """A mismatching legacy model receipt without a measurement seal cannot treat changed files as intact."""
    return not (not row.get(scan_backing.MEASURE_MEDIA) and row.get(grader.AI_MEDIA)
                and row[grader.AI_MEDIA] != grader.pair_digest(library, row))


def intact_measure_media(library: Path, row: dict) -> bool:
    """True unless a stored measurement or model media seal disagrees with the current working files."""
    if row.get(grader.AI_MEDIA) and row[grader.AI_MEDIA] != grader.pair_digest(library, row):
        return False
    seal = row.get(scan_backing.MEASURE_MEDIA)
    if not seal:
        return True
    if not isinstance(seal, str):
        return False
    parts = scan_backing.receipt_parts(seal)
    if not parts:
        return False
    key, _, _ = grader.measurement_receipt(library, row)
    if key and key in parts:
        return True
    if row.get("scan_pairing") == "direct":
        source = grader.measurement_source(library, row)
        if source:
            legacy_key = scan_backing.assessment_key(row, row | {scan_backing.MEASURE_MEDIA: ""})
            if hashlib.sha256((source + legacy_key).encode()).hexdigest() in parts:
                return True
    return False


def intact_sources(library: Path, row: dict) -> bool:
    """Verify the working images as well as the original pages backing those images."""
    return (reader_images.current(library, row)
            and _intact_legacy_ai_media(library, row)
            and all(scan_backing.intact_reading(row, side) for side in ("front", "back"))
            and intact_originals(library, row)
            and all(scanner_evidence.intact_crop(library, row, side) for side in ("front", "back")))


def media_guard_state(library: Path, rows: list[dict], subjects: set[str]):
    """Keep file snapshots and the original rows needed to recheck intact archives at commit."""
    files = reader_images.snapshot_files(library, rows, subjects)
    intact = tuple(r.copy() for r in rows if r["card_id"] in subjects and intact_sources(library, r))
    return files, intact


def intact_originals(library: Path, row: dict) -> bool:
    """Check the two page files for this card and the receipt they depend on, not other cards in the load."""
    if capture.unreadable_side(row):
        return False
    if row.get("recovery_position") or any(
            Path(row.get(side + "_original") or "").suffix == ".evidence" for side in ("front", "back")):
        from card_grading import recovery_reservations
        return recovery_reservations.intact(library, row)
    direct = row.get("scan_pairing") == "direct"
    if direct and (row.get("folder_originals") or not row.get("front_file")):
        return False
    if direct and not row.get("back_file"):
        # The marker belongs to one card in one upload. Never infer intent from an
        # editable note or release a damaged pair that still has evidence of a back.
        if (not row.get("load_id") or not row.get("card_id")
                or row.get("direct_front_only") != f"{row['load_id']}/{row['card_id']}"
                or any(row.get("back_" + key) for key in ("original", "input_sha256", "crop_sha256", "backing",
                                                           "backing_sha256", "fragment", "fragment_sha256"))):
            return False
    if capture.keeps_uploads(row) and row.get("source_digest"):
        return False

    def intact_retake(side):
        # A newly archived retake proves the bytes of that face only. It
        # cannot create or restore scanner evidence for a paper import.
        source = capture.photo_source(library, row, side)
        return bool(source and len(source.stem.rpartition("_source_")[2]) == 32
                    and row.get("capture_source") == "photo" and row.get("sides") == capture.SIDES_BY_HAND
                    and not row.get("dpi") and not row.get("card_size")
                    and not row.get(side + "_backing") and not row.get(side + "_backing_sha256")
                    and row.get(side + "_crop_sha256")
                    and scanner_evidence.matches(source, row.get(side + "_input_sha256")))

    if not row.get("source_digest"):
        if row.get("folder_originals") == "yes" or direct:
            # These are the bytes the client supplied. They do not establish a private Epson transfer.
            if (row.get("scan_pairing") not in ("named", "alternating", "split_odd", "fronts", "direct")
                    or (row.get("scan_pairing") == "fronts" and row.get("back_file")
                        and row.get("capture_source") != "photo")
                    or row.get("manifest_sha256")):
                return False
            for side in ("front", "back"):
                if scan_backing.read(row, side).get("paired"):
                    return False
                if not row.get(side + "_file"):
                    if row.get(side + "_original"):
                        return False
                    continue
                relative = Path(row.get(side + "_original") or "")
                if (relative.parent != Path(capture.ORIGINALS_DIR) / (row.get("batch") or "")
                        or scanner_evidence.archived_page(relative, row.get("load_id") or "")):
                    return False
                source = capture.archived_source(library, row, side)
                if (not source or (not direct and not row.get(side + "_crop_sha256"))
                        or not scanner_evidence.matches(source, row.get(side + "_input_sha256"))):
                    return False
                if (not row.get(side + "_backing") and row.get("capture_source") != "photo"
                        and not protection.held(row) and scanner_evidence.requires_backing(
                            source, scanner_evidence.file_stamp(source), copies_only=direct)):
                    return False
            return True
        if row.get("manifest_sha256"):
            return False
        for side in ("front", "back"):
            relative = Path(row.get(side + "_original") or "")
            if (scan_backing.read(row, side).get("paired")
                    or scanner_evidence.archived_page(relative, row.get("load_id") or "")):
                return False
            if row.get(side + "_crop_sha256") or re.search(r"_source_[0-9a-f]{32}$", relative.stem):
                if not intact_retake(side):
                    return False
        return True
    key = row.get("load_id") or ""
    names = set()
    for side in ("front", "back"):
        rel = row.get(side + "_original")
        if not rel:
            if scan_backing.read(row, side) or (row.get(side + "_file") and row.get("capture_source") != "photo"):
                return False
            continue
        if not scanner_evidence.archived_page(Path(rel), key):
            if intact_retake(side):
                continue
            return False
        if Path(rel).name in names:
            return False
        names.add(Path(rel).name)
    return scanner_evidence.intact_pages(library, key, row, names)


def _library_file(library: Path, relative: str | None) -> Path | None:
    """Use the named working file. A link cannot stand in for a missing face."""
    if not relative:
        return None
    try:
        root = library.resolve()
        name = Path(relative)
        path = root / name
        if name.is_absolute() or ".." in name.parts or path.resolve() != path:
            return None
        stamp = scanner_evidence.file_stamp(path)
        return path if stamp and stamp[2] else None
    except (OSError, ValueError, RuntimeError):
        return None


def measured_row(library: Path, row: dict, rescans: tuple[dict, ...] = ()) -> dict:
    """Measure a card from its images. A declared but unreadable face requires repair.

    A card whose scans may not show the edge that went into the scanner first (see
    ``capture.NOTE_CUT_OFF``) is measured without that edge: its border is made up from the
    others where the design is known, and its two corners are left out. ``rescans`` are other
    scans of the same card: they are measured with it, so that what one scan does not show is
    taken from another (see ``condition.assess_scans``), turned to lie as the card does in ``row``.
    """
    if (protection.held(row) or any(
            capture.pair_flagged(r) or confidence.repeated_image(r) or match_evidence.pair_hold(r)
            for r in (row, *rescans))):
        return {}
    if rescans and match_evidence.copy_conflict(library, [row, *rescans]):
        return {scan_backing.COLUMN: "pair"}
    # A combined reading must be traceable to the complete pair on every
    # participating pass, even when another pass has both sides.
    peers = tuple(scan for scan in rescans if not protection.held(scan))
    opened: list[Image.Image] = []
    try:
        images, fine_faces, sources, keys = [], [], [], []
        # The backing receipt authenticates the pages, but it cannot say which
        # clipped-border method produced this reading. Seal those passes too.
        seal_media = (bool(peers) or capture.intake_cut(row) or not grader.archived_pair(row)
                      or not (row.get("front_backing") or row.get("back_backing")))
        fronts, backs, duplex = [], [], []
        direction = None
        for scan in (row, *peers):
            if scan_backing.issue(scan) or not intact_sources(library, scan):
                return {scan_backing.COLUMN: "missing"}
            linked = bool(peers) or scan.get("duplicate") == duplicates.RESCAN
            cut_off = capture.intake_cut(scan) if linked else capture.is_cut_off(scan)
            front_path = _library_file(library, scan.get("front_file"))
            if not front_path:
                return {scan_backing.COLUMN: "missing"} if peers or scan.get("front_file") else {}
            back_path = _library_file(library, scan.get("back_file"))
            if (peers or scan.get("back_file")) and not back_path:
                return {scan_backing.COLUMN: "missing"}
            if seal_media:
                keys.append(grader.measurement_source(library, scan))
                if (peers or back_path) and not keys[-1]:
                    return {scan_backing.COLUMN: "missing"}
            front, back = Image.open(front_path), None
            opened.append(front)
            if back_path:
                back = Image.open(back_path)
                opened.append(back)
            # One filename must represent one fully decodable face. A
            # truncated JPEG can still supply apparently valid dimensions.
            for face in (front, back):
                if face is not None:
                    if getattr(face, "n_frames", 1) != 1:
                        return {scan_backing.COLUMN: "missing"}
                    face.load()
            if scans.scale_conflict(scan, front, back):
                return {scan_backing.COLUMN: "scale"}
            resolution, known = card_dpi(scan, front, back)
            fine = {"front"} if known and resolution >= condition.FINE_DPI else set()
            if back is not None:
                if issue := pass_issue(front, back):
                    return {scan_backing.COLUMN: issue}
                duplex.append((front, back))
                back_dpi, stated = card_dpi(scan, back, front)
                if stated and min(resolution, back_dpi) >= condition.FINE_DPI:
                    fine.add("back")
                back = _checked_face(backs, back)
                scale = resolution / back_dpi
                if abs(scale - 1) > .03:   # two photos, one taken from closer by, or a photo beside a scan
                    back = back.resize([round(side * scale) for side in back.size])
            front = _checked_face(fronts, front)
            orientation = _feed_orientation(front, back)
            if orientation is not None:
                if direction is not None and direction != orientation:
                    raise _Unaligned
                direction = orientation
            images.append((front, back, cut_off, resolution))
            sources.append(scan)
            fine_faces.append(fine)
        if rescans:
            from card_grading import copy_positions
            # Test native, unturned pixels across the entire group. Neither matching
            # templates nor an indistinct first exposure can excuse a swapped pair.
            if any(crossed_sides.crossed_sides(*a, *b) for a, b in combinations(duplex, 2)):
                raise _Unaligned
            if copy_positions.dispute(library, [row, *rescans]):
                return {scan_backing.COLUMN: scan_backing.POSITIONS}
        columns = measure_images(images, images[0][3], sources=sources, fine_faces=fine_faces)
        if keys and all(keys):
            if (len(sources) != len(peers) + 1
                    or keys != [grader.measurement_source(library, scan) for scan in sources]):
                return {scan_backing.COLUMN: "missing"}
            seals = (grader.measurement_seal(key, scan, columns, linked=len(sources) > 1)
                     for key, scan in zip(keys, sources, strict=True))
            columns[scan_backing.MEASURE_MEDIA] = "|".join(sorted(seals))
        scan_backing.bind_assessment(sources, columns)
        return columns
    except _PrintConflict:
        return {scan_backing.COLUMN: "print"}
    except _Unaligned:
        return {scan_backing.COLUMN: "alignment"}
    except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
        return {scan_backing.COLUMN: "missing"}
    finally:
        for image in opened:
            image.close()


def same_card(rows: list[dict]) -> dict[str, list[dict]]:
    """For every card that was scanned more than once: all its scans, by the id of each of them.

    A scan that was said to be a rescan belongs to the card that it is a rescan of.
    """
    groups: dict[str, list[dict]] = {}
    for row in rows:
        rescan = row.get(duplicates.DUPLICATE_COLUMN) == duplicates.RESCAN and row.get(duplicates.SAME_AS_COLUMN)
        groups.setdefault(row[duplicates.SAME_AS_COLUMN] if rescan else row["card_id"], []).append(row)
    return {row["card_id"]: group for group in groups.values() if len(group) > 1 for row in group}


def measurement_groups(rows: list[dict]) -> dict[str, list[dict]]:
    """Keep physical links for inventory, but never pool plastic with loose-card evidence."""
    return same_card([r for r in rows if not protection.held(r) and not capture.pair_flagged(r)])


def measurement_workers(library: Path, rows: list[dict]) -> int:
    """Reserve full-page scans and unknown sizes for serial assessment."""
    if len(rows) < 3 or capture.CROP_WORKERS < 2:
        return 1
    paths = (_library_file(library, row[field]) for row in rows
             for field in ("front_file", "back_file") if row.get(field))
    return min(len(rows), capture.CROP_WORKERS) if rgb.fits_batch(paths) else 1


def measure_centering(library: Path, rows: list[dict], catalogue: list[dict] | None = None,
                      stop=None, on_progress=None, *, shared: set[str] | None = None,
                      protected: set[str] | None = None) -> int:
    """Fill in the centring and the condition of the rows from their images. Returns how many could be centred.

    With the ``catalogue`` that the rows are of, a card that was scanned more than once is
    measured on all its scans together (see ``same_card``).
    """
    source_rows = catalogue or rows
    protected = set(protection.shared(library, source_rows)) if protected is None else protected
    groups = measurement_groups([r for r in catalogue if r["card_id"] not in protected]) if catalogue else {}
    shared = activity.shared_images(library, source_rows) if shared is None else shared
    together: dict[tuple, dict] = {}   # what the scans of a card show together is the same for each of them
    def evaluate(original):
        row = original.copy()
        if any(s["card_id"] in shared or match_evidence.pair_hold(s) for s in groups.get(row["card_id"], (row,))):
            return {}, False
        grader.bind_legacy_estimate(row)
        row.update(dict.fromkeys(MEASURE_COLUMNS, ""))
        centered = False
        if (row.get("front_file") and not protection.held(row) and row["card_id"] not in protected
                and not capture.pair_flagged(row)):
            others = tuple(other for other in groups.get(row["card_id"], []) if other["card_id"] != row["card_id"])
            fn = _app_attr("measured_row", measured_row)
            if others:
                scan_ids = tuple(sorted(scan["card_id"] for scan in (row, *others)))
                if scan_ids not in together:   # (as the card lies in its first scan, whichever was asked for)
                    group = sorted((row, *others), key=lambda scan: not duplicates.original(scan))
                    # A saved assessment describes the previous group and crop versions. Like
                    # the requested row, recheck peers from their original receipts and files.
                    # Do not mutate peers during a preview or before binding legacy estimates.
                    inputs = [scan | dict.fromkeys(MEASURE_COLUMNS, "") for scan in group]
                    together[scan_ids] = fn(library, inputs[0], tuple(inputs[1:]))
                row.update(together[scan_ids])
            else:
                row.update(fn(library, row))
            row[prices.SCAN_GRADE_COLUMN] = str(prices.scan_grade(row) or "")
            centered = bool(row["centering_worst"])
        return {k: v for k, v in row.items() if original.get(k) != v}, centered

    # Linked readings reuse the first assessment of their group. Keep these
    # serial, along with ambiguous, held and duplicate catalogue records.
    ids = {row["card_id"] for row in rows}
    independent = (len(ids) == len(rows) and ids.isdisjoint(groups) and ids.isdisjoint(shared)
                   and ids.isdisjoint(protected)
                   and all(not (protection.held(r) or capture.pair_flagged(r) or match_evidence.pair_hold(r))
                           for r in rows))
    workers = measurement_workers(library, rows) if independent else 1
    measured = 0
    with closing(rgb.ordered_cards(rows, evaluate, workers, stop)) as readings:
        for index, (updates, centered) in enumerate(readings, start=1):
            rows[index - 1].update(updates)
            measured += centered
            if on_progress is not None:
                on_progress(index, len(rows))
    return measured


def approved_turns(library: Path, rows: list[dict], turning: set[str]) -> frozenset[frozenset[str]]:
    """Verify approvals before a turn alters the working bytes and their measurement keys."""
    from card_grading import evidence_checks

    if not turning:
        return frozenset()
    groups = measurement_groups(rows)
    return frozenset(frozenset(scan["card_id"] for scan in group)
                     for cid, group in groups.items() if cid == group[0]["card_id"]
                     and any(scan["card_id"] in turning for scan in group)
                     and evidence_checks.joint_measurement(library, group))


def _measurement_group_map(library: Path, rows: list[dict], *,
                           protected: set[str] | None = None) -> dict[str, list[dict]]:
    blocked = set(protection.shared(library, rows)) if protected is None else protected
    return measurement_groups([r for r in rows if r["card_id"] not in blocked])


def measurement_group_ids(library: Path, rows: list[dict], *,
                          protected: set[str] | None = None) -> dict[str, list[str]]:
    """Map each linked non-protected scan ID to its measurement group member IDs."""
    return {cid: [s["card_id"] for s in group]
            for cid, group in _measurement_group_map(library, rows, protected=protected).items()}


def reconcile_measurement_groups(library: Path, before: list[dict], after: list[dict],
                                 candidates: set[str] | None = None) -> set[str]:
    """Withdraw readings from departed protected passes and return the loose scans to remeasure.

    Correcting a name or number can separate a confirmed repeat. A protected
    repeat was already excluded from the loose measurement set, so comparing
    that set alone can release an old joint result when the link disappears.
    """
    if candidates is not None and not candidates:
        return set()
    m_before = measurement_group_ids(library, before)
    m_after = measurement_group_ids(library, after)
    ids = candidates if candidates is not None else {r["card_id"] for r in before} | {r["card_id"] for r in after}
    changed = {cid for cid in ids if m_before.get(cid, []) != m_after.get(cid, [])}
    derived, _ = protection.separated_derived_peers(library, before, after, same_card(before), same_card(after))
    protection.withdraw_measurements(after, derived)
    return changed | derived


def remeasure_groups(library: Path, rows: list[dict], changed: set[str], *,
                     turned_groups: frozenset[frozenset[str]] = frozenset(), preserve=(),
                     prior: list[dict] | dict[str, dict] | None = None, altered=(),
                     protected: set[str] | None = None) -> None:
    """Replace findings for changed scans and every scan still confirmed as the same physical card."""
    from card_grading import evidence_checks, measurement_review

    protected_shared = set(protection.shared(library, rows)) if protected is None else protected
    groups = _measurement_group_map(library, rows, protected=protected_shared)
    affected = changed | {s["card_id"] for cid in changed for s in groups.get(cid, ())}
    candidates = [r for r in rows if r["card_id"] in affected]
    # The caller may have changed only a peer. Expansion can add an original
    # (or loose multi-pass group) whose inspection is still awaiting review or was explicitly undone.
    kept = measurement_review.preserved_decisions(
        library, candidates, rows=rows, prior=prior, protected=protected_shared, altered=altered,
    )
    unverified = measurement_review.unverified_inputs(library, candidates, rows, prior)
    if unverified:
        # Contradictory feed directions can invalidate an earlier reading
        # even when the replacement images cannot establish a new one.
        conflict = {r["card_id"] for r in candidates if r["card_id"] in unverified
                    and evidence_checks.inconsistent_feed(library, r)}
        for group in turned_groups:
            if group & conflict:
                conflict.update(group)
        for row in candidates:
            if row["card_id"] in conflict and row["card_id"] not in preserve:
                for key in (*MEASURE_COLUMNS, *grader.AI_OUTPUTS, grader.AI_EVIDENCE):
                    if key != scan_backing.MEASURE_MEDIA:
                        row[key] = ""
                row[scan_backing.COLUMN] = "alignment"
        kept.update(unverified | conflict)
    selected = [r for r in candidates if r["card_id"] not in preserve and r["card_id"] not in kept]
    if not selected:
        return
    # An edit may refresh an approved assessment. For a pending, dismissed or
    # undone proposal, measure each scan separately until the collector accepts
    # the combined result in Measurement history.
    together = measurement_groups([r for r in selected if r["card_id"] not in protected_shared])
    approved = []
    for row in selected:
        group = together.get(row["card_id"])
        if not group or row is not group[0]:
            continue
        if (frozenset(member["card_id"] for member in group) in turned_groups
                or evidence_checks.joint_measurement(library, group)):
            approved.extend(group)
    measure_centering(library, selected, approved, shared=activity.shared_images(library, rows),
                      protected=protected_shared)


def borders_apart(library: Path, row: dict, earlier: dict) -> float | None:
    """How far apart the borders of two scans are (millimetres): of two scans of one card, hardly at all.

    The borders that both scans show are compared, on the front and on the back: not the one at
    which a scan began, when it may not show that edge. None when fewer than two can be compared.
    """
    found, changes = [], []
    try:
        with open_comparison(comparison_files(library, row, earlier)) as pairs:
            for image, other in pairs.values():
                if scans.scale_conflict(row, image) or scans.scale_conflict(earlier, other):
                    return None
                aligned = _checked_face([image], other)
                if (change := feed_change(image, aligned)) is not None:
                    changes.append(change)
                seen = []
                for scan, dpi, face in ((row, card_dpi(row, image)[0], image),
                                        (earlier, card_dpi(earlier, other)[0], aligned)):
                    candidates = scan_start_candidates(face) if capture.is_cut_off(scan) else ()
                    if len(candidates) > 1:
                        measures = [measure_centering_of(face, edge) for edge in candidates]
                        first_m = measures[0]
                        measured = (first_m if first_m is not None and all(
                            m is not None and not m.made_up and same_border_model(first_m, m)
                            and (m.left, m.right, m.top, m.bottom) == (
                                first_m.left, first_m.right, first_m.top, first_m.bottom)
                            for m in measures
                        ) else None)
                        excluded = set(candidates)
                    else:
                        start = candidates[0] if candidates else ""
                        measured = measure_centering_of(face, start)
                        excluded = {start} if start else set()
                    seen.append((measured, excluded, dpi))
                (first, first_excluded, first_dpi), (second, second_excluded, second_dpi) = seen
                if first is not None and second is not None:
                    found += [abs(getattr(first, name) / first_dpi - getattr(second, name) / second_dpi) * 25.4
                              for name in scan_backing.AXES
                              if name not in first_excluded and name not in second_excluded]
            if len(found) < 2 or duplex_conflict(pairs, changes):
                return None
    except (ApiError, OSError, ValueError, Image.DecompressionBombError, _Unaligned):
        return None
    return float(sum(found) / len(found))


def sides_changed(row: dict, read_again: bool) -> None:
    """Forget what was worked out from the images of a card whose front and back have changed places.

    ``read_again`` also forgets what the model read on the card, so that it is read once more.
    """
    row.update(dict.fromkeys([duplicates.FINGERPRINT_COLUMN, duplicates.SAME_AS_COLUMN, duplicates.DUPLICATE_COLUMN,
                              *MEASURE_COLUMNS, *grader.AI_GRADE_COLUMNS], ""))
    if read_again and (row.get("card_code") or row.get("identify_note")):
        row.update(dict.fromkeys([*identify.IDENTITY_COLUMNS, identify.ALERT_COLUMN], ""))
        if row.get(reader_images.MEDIA):
            row[reader_images.MEDIA] = ""
        prices.forget_prices(row)


def fix_sides(library: Path, rows: list[dict], *, owners: list[dict] | None = None) -> int:
    """Put the cards whose images are the wrong way round right (see ``capture.fix_sides``). Returns how many.

    Their centring is left to be measured again. When it fails halfway, the rows of the cards whose
    images did change places are still put in order: what was worked out from those images is of
    the wrong side.
    """
    swapped: list[dict] = []
    try:
        capture.fix_sides(library, rows, swapped, owners=owners)
    finally:
        for row in swapped:
            sides_changed(row, read_again=True)
    if swapped:
        before = [r.copy() for r in rows]
        duplicates.mark_look_alikes(library, rows, again=True)
        if detached := duplicates.mark_same_codes(rows):
            # This low-level repair leaves changed readings for the next assessment.
            protection.withdraw_measurements(rows, reconcile_measurement_groups(library, before, rows, detached))
    return len(swapped)
