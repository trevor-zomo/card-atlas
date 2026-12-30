"""How well the scans support a grade, independently of prices and manual overrides."""

from __future__ import annotations

import json
from itertools import product
from math import prod
from typing import NamedTuple

from card_grading import (
    boundary,
    capture,
    centering,
    condition,
    duplicates,
    grade_explanation,
    miscut,
    prices,
    print_frame,
    protection,
    scan_backing,
    scans,
)

# A single duplex scan has at most four plausible feed edges per face. Avoid exponential
# work for repeated scans. Never label an incomplete search stable.
MAX_EDGE_COMBINATIONS = 16
EDGE_COLUMN = "feed_edge_ceilings"


class CaptureIssue(NamedTuple):
    action: str
    advice: str


SCALE_ISSUE = CaptureIssue("inspect", "Check the scan resolution before relying on the wear measurements.")
PAIR_ISSUE = CaptureIssue("verify", grade_explanation.PAIR_ADVICE)


def disputed_front(front, centre: centering.Centering, start: str) -> bool:
    """Apply the same front landmark check to the recorded and alternative feed edges."""
    if centre.landmark_conflict:
        return True
    if not centre.framed:
        return False
    _, plan = boundary.measurement_plan(front, bool(start))
    checked = print_frame.check_front(front, plan, (start,) if start else (), centre)
    return bool(checked and checked.get("conflict"))


def check_edges(scans: list[tuple], dpi: float, ceiling: int | None, *,
                support: list[dict[str, set[str]]] | None = None,
                skip_first: bool = True) -> str:
    """Replay only tied feed edges. Keep the primary result first, including a missing grade.

    An empty array means no tie. A JSON null means the combinations exceeded the budget.
    An empty catalogue field means these measurements predate the check.
    """
    choices = []
    for front, back, cut, _, _ in scans:
        for image in (front, back):
            choices.append(centering.scan_start_candidates(image)
                           if cut and image is not None and min(image.size) >= 100 else ("",))
    count = prod(map(len, choices))
    if count == 1:
        return "[]"
    if count > MAX_EDGE_COMBINATIONS:
        return "null"
    front_centres: dict[tuple[int, str], centering.Centering | None] = {}
    primary_withheld = not skip_first
    for i, (front, back, _, centre, _) in enumerate(scans):
        if len(choices[2 * i]) > 1 and (
            not skip_first or centre is None or centre.landmark_conflict or centre.tied_edges
        ):
            first = centering.measure_centering(front, choices[2 * i][0])
            front_centres[(i, choices[2 * i][0])] = first
            if first is not None or centre is None or not skip_first:
                primary_withheld = True
        if len(choices[2 * i + 1]) > 1 and back is not None and not primary_withheld:
            first_back = centering.measure_centering(back, choices[2 * i + 1][0])
            if first_back is not None and first_back.made_up:
                primary_withheld = True
    results = [ceiling]
    disputed = {}
    cases = product(*choices)
    if not primary_withheld:
        next(cases)  # The normal grader has already evaluated the first combination.
    for case in cases:
        pairs = list(zip(case[::2], case[1::2], strict=True))
        trial, borders, edges = [], [], []
        conflict = False
        for i, (front, back, cut, centre, resolution) in enumerate(scans):
            edge = pairs[i][0]
            key = (i, edge)
            if key in front_centres:
                centre = front_centres[key]
            elif edge != choices[2 * i][0]:
                centre = front_centres[key] = centering.measure_centering(front, edge)
            if centre is not None:
                if key not in disputed:
                    disputed[key] = disputed_front(front, centre, edge)
                conflict |= disputed[key]
                borders.append(centre.scaled(dpi / resolution))
                if support:
                    edges.append(support[i]["front"])
            trial.append((front, back, cut, centre, resolution))
        combined = centering.combined(borders, support=edges, for_assessment=True)
        evidence = {"support": support} if support else {}
        assessed = condition.assess_scans(trial, dpi, feed_edges=pairs, **evidence)
        measured = assessed.columns()
        if combined is not None:
            measured["centering_worst"] = f"{combined.worst:.0f}"
        grade = None if conflict or assessed.landmark_conflicts else prices.scan_grade(measured)
        if grade not in results:
            results.append(grade)
    if len(results) > 2:
        results[1:] = sorted(results[1:], key=lambda grade: (grade is not None, grade))
    return json.dumps(results, separators=(",", ":"))


def _count(raw: str | None) -> int | None:
    return int(raw) if str(raw) in ("0", "1", "2", "3", "4") else None


def _dpi(value) -> float:
    """Use the same plausible density range as scans.stated_dpi, including for old CSVs."""
    return scans.valid_dpi(value)


def _suspect_scale(row: dict) -> bool:
    return row.get("capture_source") != "photo" and row.get("dpi") not in (None, "") and not _dpi(row["dpi"])


def _visual_issue(row: dict) -> CaptureIssue | None:
    """A known feed contact is checked per corner on the aligned scans."""
    if row.get("feed_cut_before_edit"):
        return CaptureIssue("inspect", "The feed-edge note changed. Check the original scan before grading.")
    if row.get("capture_checks"):
        from card_grading import capture_quality

        for check in capture_quality.recorded(row):
            if check["code"] == "edge" and scan_backing.read(row, check["side"]).get("cut"):
                continue
            if check["code"] in ("blur", "glare", "corner", "edge", "missing"):
                side = check["side"] if check["side"] in ("front", "back") else "card"
                advice = f"{check['title']}. Check the {side} in Scan repair before relying on the grade."
                return CaptureIssue("inspect", advice)
    return None


def linked_capture_issue(row: dict) -> CaptureIssue | None:
    """A rescan contributes to the measurement even if only the original goes to the model."""
    if issue := _visual_issue(row):
        return issue
    if row.get("status") == capture.STATUS_REVIEW or miscut.held(row):
        return CaptureIssue("inspect", "Check the linked scan marked for review before relying on this grade.")
    return None


def capture_issue(row: dict) -> CaptureIssue | None:
    """Check intake evidence without opening files or confusing an ordinary feed edge with damage."""
    # Intake and identity modules also load app_settings, which registers our catalogue columns.
    from card_grading import match_evidence

    if match_evidence.pair_hold(row):
        return PAIR_ISSUE
    if row.get("capture_checks") or row.get("note") or row.get("feed_cut_before_edit") or capture.unreadable_side(row):
        from card_grading import capture_quality

        if capture_quality.pair_flagged(row):
            return PAIR_ISSUE
        if scan_backing.unverified(row) and (hold := scan_backing.advice(row)):
            return CaptureIssue(*hold)
        if issue := _visual_issue(row):
            return issue
    if hold := scan_backing.advice(row):
        return CaptureIssue(*hold)
    if advice := scan_backing.review_advice(row):
        return CaptureIssue("inspect", advice)
    return SCALE_ISSUE if _suspect_scale(row) else None


def repeated_image(row: dict) -> bool:
    return any(row.get("front_" + key) and row.get("back_" + key) == row["front_" + key]
               for key in ("file", "crop_sha256", "input_sha256"))


def location_issue(row: dict) -> CaptureIssue | None:
    """Check distinct named tips on each face. Older measurements can lack location metadata."""
    sites = row.get("measured_sites")
    if sites in (None, ""):
        return None
    issue = CaptureIssue("measure", "The corner counts and measured locations disagree. Measure both images again.")
    if not isinstance(sites, str):
        return issue
    names = set(sites.split("|"))
    for face, key in (("front", "corners_seen"), ("back", "back_corners_seen")):
        count = sum(f"{face} {corner} corner" in names for corner in condition.CORNERS)
        if (count or row.get(key) not in (None, "")) and _count(row.get(key)) != count:
            return issue
    return None


def _measurement_issue(row: dict) -> CaptureIssue | None:
    """Check the context of a saved assessment without changing its counts or wear."""
    if not row.get("front_file") or not row.get("back_file"):
        return None  # Ask for the missing image before comparing counts.
    notes = row.get("condition_note") or ""
    front, back = _count(row.get("corners_seen")), _count(row.get("back_corners_seen"))
    if ((front and condition.NOTE_FRONT_UNSEEN in notes)
            or (back and "the back could not be looked at" in notes)
            or (front == back == 4 and condition.NOTE_CUT_OFF in notes)):
        return CaptureIssue("measure", "The saved notes and corner counts disagree. Measure the saved scans again.")
    if issue := location_issue(row):
        return issue
    if row.get("status") == capture.STATUS_REVIEW and front and back:
        return CaptureIssue("inspect", "This scan is marked for review. Check both images before relying on the grade.")
    return None


def scan_record(row: dict) -> bool:
    """A saved measurement still belongs to its scan after image columns are omitted."""
    return ("front_file" in row or "back_file" in row or bool(row.get("capture_source"))
            or bool(row.get("card_id") and has_capture(row)))


def pair_issue(row: dict, *, has_photo: bool = False) -> CaptureIssue | None:
    """Reject incomplete or disputed inputs before checking measurement coverage."""
    if protection.held(row):
        return CaptureIssue("inspect", protection.REUSE_ADVICE if row["protection"] == protection.REUSED
                            else protection.ADVICE)
    if miscut.held(row):
        return CaptureIssue("inspect", "Standard AI grades are paused for a possible miscut.")
    if not duplicates.original(row):
        return CaptureIssue("inspect", "Check the original physical copy before grading.")
    if repeated_image(row):
        return PAIR_ISSUE
    if issue := capture_issue(row) or _measurement_issue(row):
        return issue
    if not all((row.get(side + "_file") or "").strip() for side in ("front", "back")):
        return CaptureIssue("rescan", "Add both images before grading.")
    if has_photo or row.get("capture_source") == "photo" or not _dpi(row.get("dpi")):
        return SCALE_ISSUE
    if row.get("status") == capture.STATUS_REVIEW:
        return CaptureIssue("inspect", "Check the marked scan before grading.")
    if row.get(scan_backing.CONFLICT) or row.get(scan_backing.EXTRA):
        return CaptureIssue("inspect", "Resolve the conflicting or unverified scanner evidence before grading.")
    if any(scan_backing.read(row, side).get("shadows") for side in ("front", "back")):
        return CaptureIssue("inspect", "Check the shadow at the paper edge before grading.")
    if (row.get(scan_backing.MERGED_TIPS) or row.get(scan_backing.UNVERIFIED_TIPS)
            or not scan_backing.pair_supported(row)):
        return CaptureIssue("inspect", "Check all eight corners on the two images being graded.")
    if capture.is_cut_off(row) or row.get("centering_inferred") or row.get("centering_cropped"):
        return CaptureIssue("inspect", "Check the full printed border and all four edges of each image before grading.")
    return None


def ai_issue(row: dict, *, has_photo: bool = False) -> CaptureIssue | None:
    """Validate the actual pair sent to the model independently of any prediction or owner grade."""
    if issue := pair_issue(row, has_photo=has_photo):
        return issue
    counts = [_count(row.get(k)) for k in ("corners_seen", "back_corners_seen")]
    if None in counts:
        return CaptureIssue("measure", "Measure both images before grading.")
    if counts != [4, 4] or coarse_corners(row):
        return CaptureIssue("inspect", "Check all four corners on each face before grading.")
    center, shape = prices.centring_grade(row), prices.recorded_condition(row)
    if center is None or shape is None:
        return CaptureIssue("measure", "Check centering and condition on both images before grading.")
    if shape == 10 and not fine_scale(row):
        return SCALE_ISSUE
    if _edge_results(row.get(EDGE_COLUMN), min(center, shape))[0] not in ("clear", "stable"):
        return CaptureIssue("measure", "Check the saved feed-edge measurements before grading.")
    return None


def fine_scale(row: dict) -> bool:
    return _dpi(row.get("dpi")) >= condition.FINE_DPI and row.get("capture_source") != "photo"


_SCAN_TRACES = (
    "corners_seen", "back_corners_seen", "scan_grade", "condition_grade", "centering_worst", "scan_limit",
    "centering_left_right", "centering_top_bottom", "condition_note", "corner_wear", "border_marks",
    "load_id", "dpi", "card_size", "read_source", "read_media_sha256", "scan_pairing", "manifest_sha256",
    "ai_grade", "ai_expected", "ai_probs", "ai_model", "ai_media_sha256", "ai_evidence_sha256",
    EDGE_COLUMN, scan_backing.COLUMN, scan_backing.MEASURE_MEDIA, scan_backing.ASSESSMENT,
    scan_backing.MERGED_TIPS, scan_backing.UNVERIFIED_TIPS,
    *(side + "_" + key for side in ("front", "back")
      for key in ("original", "crop_sha256", "input_sha256", "backing_sha256", "fragment", "fragment_sha256")),
)


def has_capture(row: dict) -> bool:
    """Empty image columns also occur on manual price comparisons without any scans."""
    if any(row.get(key) for key in ("front_file", "back_file", "capture_source", "source_digest",
                                    "folder_originals", "front_backing", "back_backing", "measured_sites")):
        return True
    # Omitting the images of a measured copy cannot turn it into an unbounded manual comparison.
    return bool(row.get("card_id") and any(row.get(k) not in (None, "") for k in _SCAN_TRACES))


def owner_issue(row: dict) -> str:
    """An in-hand opinion stays visible, even when the pictures cannot support a payout."""
    if not has_capture(row):
        return ""
    if issue := pair_issue(row):
        return issue.advice
    if any(_count(row.get(k)) != 4 for k in ("corners_seen", "back_corners_seen")) or coarse_corners(row):
        return "Check all four corners on each face before comparing gains."
    limit = prices.scan_grade(row)
    if limit is None:
        return "Check centering and condition on both images before comparing gains."
    if (own := prices.own_grade(row)) and own > limit:
        return f"Your grade of {own} is above the measured limit of {limit}."
    if _edge_results(row.get(EDGE_COLUMN), limit)[0] in ("sensitive", "incomplete"):
        return "Check the feed edge before comparing gains."
    return ""


def projection_issue(row: dict) -> str:
    """Do not let a saved prediction earn a payout from missing evidence."""
    if issue := ai_issue(row):
        return issue.advice
    prediction = prices.ai_grade(row)
    if prediction is None and (row.get("ai_grade") or row.get("ai_probs")):
        return "Check the saved AI result against these scans before comparing gains."
    ceiling = prices.scan_grade(row)
    if ceiling is None:
        return "Check the centering and condition measurements before comparing gains."
    if prediction is not None and prediction > ceiling:
        return "The AI estimate exceeds the scan ceiling. Check the grade before comparing gains."
    if prediction is not None:
        from card_grading import grader

        probabilities = grader.parse_probs(row.get("ai_probs"))
        if probabilities and _within_one(probabilities, prediction) < 0.5:
            return "The model assigns less than half its probability within one grade. Review before comparing gains."
    return ""


def _within_one(probabilities: dict, predicted: int) -> float:
    return min(1.0, round(sum(p for g, p in probabilities.items() if abs(g - predicted) <= 1), 4))


def coarse_corners(row: dict) -> bool:
    """A finer linked scan need not have shown every corner of this copy."""
    return (" corner (coarse)" in (row.get("measured_sites") or "")
            or "seen too coarsely to tell a 10 from a 9" in (row.get("condition_note") or ""))


def _edge_results(raw: str | None, ceiling: int | None) -> tuple[str, list]:
    """Reject stale, inconsistent or malformed evidence without making an old library unreadable."""
    try:
        options = json.loads(raw or "")
    except (TypeError, ValueError):
        return "pending", []
    if options is None:
        return "incomplete", []
    if (not isinstance(options, list) or (options and options[0] != ceiling)
            or any(g is not None and (type(g) is not int or not 1 <= g <= 10) for g in options)):
        return "pending", []
    if not options:
        return "clear", []
    return ("sensitive" if len(set(options)) > 1 else "stable"), options


def review(row: dict, dpi: float, probabilities: dict[int, float], *, has_photo: bool = False,
           linked_issue: CaptureIssue | None = None) -> dict:
    """Qualitative evidence strength, not an empirical chance of receiving a particular grade.

    Only the AI supplies a prediction. Missing measurements, an unstable ceiling or a prediction
    above that ceiling outweigh model concentration. A lower prediction is consistent with a cap.
    """
    # Phone images can contain a nominal export DPI unrelated to the physical card.
    photo = has_photo or row.get("capture_source") == "photo"
    invalid_scale = not photo and (row.get(scan_backing.COLUMN) == "scale" or _suspect_scale(row)
                                   or (dpi not in (0, None, "") and not _dpi(dpi)))
    dpi = 0 if photo or invalid_scale else _dpi(dpi)
    if has_photo:
        row = row | {"capture_source": "photo"}
    paused = ai_issue(row) or linked_issue
    predicted = None if paused else prices.ai_grade(row)
    ceiling = prices.scan_grade(row)
    front, back = _count(row.get("corners_seen")), _count(row.get("back_corners_seen"))
    if protection.held(row):
        advice = protection.REUSE_ADVICE if row["protection"] == protection.REUSED else protection.ADVICE
        return {"level": "unrated", "ai_paused": True, "prediction": None, "ceiling": None, "within_one": None,
                "limiter": protection.REASON, "warnings": [], "action": "inspect", "advice": advice,
                "edge_status": "pending", "edge_ceilings": [], "conflict": False,
                "front_corners": None, "back_corners": None, "dpi": dpi or None,
                "explanation": {"basis": protection.REASON, "support": "Protected card", "factors": [],
                                "outlook": protection.PAUSED}}
    if miscut.held(row):
        advice = "Inspect the physical edges and look for part of another design on both faces."
        basis, factors = grade_explanation.limits(row, front, back, ceiling, dpi)
        return {"level": "unrated", "ai_paused": True, "prediction": None, "ceiling": None, "within_one": None,
                "limiter": basis, "warnings": [], "action": "inspect", "advice": advice,
                "edge_status": "pending", "edge_ceilings": [], "conflict": False,
                "front_corners": front, "back_corners": back, "dpi": dpi or None,
                "explanation": {"basis": basis, "support": "Cut review", "factors": factors,
                                "outlook": "A scan alone cannot establish whether a cut is original."}}
    issue = capture_issue(row) or linked_issue or (SCALE_ISSUE if invalid_scale else _measurement_issue(row))
    edge, options = _edge_results(row.get(EDGE_COLUMN), ceiling)
    within = None
    if predicted is not None and probabilities:
        within = _within_one(probabilities, predicted)
    conflict = predicted is not None and ceiling is not None and predicted > ceiling
    stale_estimate = not paused and predicted is None and bool(row.get("ai_grade") or row.get("ai_probs"))
    pending = edge == "pending" or front is None
    unstable = edge in ("sensitive", "incomplete")
    scarce = (front or 0) < 2 or not back
    # Standalone measurement records may have counts but no image-path columns.
    missing_face = not row.get("front_file") or (not row.get("back_file")
                                                and ("back_file" in row or row.get("ai_grade")))
    # A single image can still carry measurements. It cannot independently confirm two faces.
    repeated = repeated_image(row)
    coarse = coarse_corners(row)
    partial = front != 4 or back != 4
    complete = (not partial and not coarse and not repeated and not row.get("centering_inferred")
                and not row.get("centering_cropped")
                and dpi >= condition.FINE_DPI and edge == "clear")
    warnings = []
    if stale_estimate:
        warnings.append("The saved AI result could not be confirmed. Check both scans and request a fresh estimate.")
    if issue:
        warnings.append(issue.advice)
    if repeated:
        warnings.append("The same image is listed for both sides.")
    if missing_face and (front is not None or back is not None):
        warnings.append("The front image is missing." if not row.get("front_file") else "The back image is missing.")
    for side, count in (("front", front), ("back", back)):
        if count is not None and count < 4:
            warnings.append(f"Only {count} of 4 {side} corners were measured." if count else
                            f"No {side} corners could be measured.")
    if coarse:
        warnings.append("Some corners were measured only on a lower-resolution scan.")
    if inferred := row.get("centering_inferred"):
        warnings.append(f"Front centering is provisional. The {inferred} border width was inferred from the design.")
    elif cropped := row.get("centering_cropped"):
        warnings.append(f"Front centering is provisional. The {cropped} border may continue past the scan.")
    if edge == "sensitive":
        values = [str(g) if g is not None else "no estimate" for g in options]
        choices = " or ".join(values) if len(values) == 2 else ", ".join(values[:-1]) + ", or " + values[-1]
        warnings.append(f"Changing the excluded feed edge gives {choices}.")
    elif edge == "incomplete":
        warnings.append("Too many tied feed edges across rescans to verify every combination.")
    elif edge == "stable":
        warnings.append("The feed edge is ambiguous. All tested choices give the same result.")
    if conflict:
        warnings.append(f"AI grade {predicted} exceeds the scan ceiling of {ceiling}.")
    if front is None and row.get("front_file") and (ceiling is not None or predicted is not None):
        warnings.append("The saved front corner count is missing or invalid.")
    if front is not None and back is None and row.get("back_file"):
        warnings.append("The back hasn’t been measured.")
    if not paused and predicted is None and row.get("ai_grade"):
        warnings.append("The saved AI result is not verified for these measurements. Request a fresh estimate.")
    if predicted is not None and within is None:
        warnings.append("Model probabilities are unavailable.")
    elif within is not None and within < 0.5:
        warnings.append("The model puts less than half its probability within one grade of its prediction.")

    # A partial inspection can set a limit. An estimate right at that limit has no
    # margin for any wear on the unchecked tips. A 10 also needs fine detail.
    uncertain = predicted is not None and (not dpi or coarse or repeated or (predicted == ceiling and partial)
                                            or (predicted == 10 and dpi < condition.FINE_DPI))
    if row.get(scan_backing.COLUMN) == "pair":
        # A pair dispute is low confidence even when all numeric projections were withheld.
        level = "low"
    elif paused and row.get("ai_grade") and not scan_backing.unverified(row):
        level = "low"
    elif predicted is None and ceiling is None:
        level = "unrated"
    elif (issue or missing_face or pending or unstable or scarce or conflict or ceiling is None
          or uncertain or (within is not None and within < 0.5)):
        level = "low"
    elif (complete and not paused and not stale_estimate
          and (predicted is None or (within is not None and within >= 0.8))):
        level = "high"
    else:
        level = "moderate"

    if repeated:
        action, advice = PAIR_ISSUE
    elif issue:
        action, advice = issue
    elif not row.get("front_file"):
        action, advice = "rescan", "Capture the front and back before grading."
    elif missing_face and (front is not None or back is not None or predicted is not None):
        action, advice = "rescan", "Add a clear image of the back to check the saved measurements."
    elif pending:
        action, advice = "measure", "Re-measure the saved scans to check both faces and possible feed edges."
    elif unstable:
        action, advice = ("rescan", "Check the saved originals. Look for 600 dpi images of both sides "
                                    "with backing around all four edges.")
    elif back is None:
        action, advice = (("measure", "Measure both saved images to check the back.") if row.get("back_file")
                          else ("rescan", "Add a clear image of the back to check for wear."))
    elif scarce or (ceiling is None and front < 4):
        action, advice = ("rescan", "Check the saved originals. Look for 600 dpi images of both sides "
                                    "with all corners visible.")
    elif partial or coarse or dpi < condition.FINE_DPI:
        action, advice = "optional", "A 600 dpi scan with all edges visible could clarify wear."
    elif ceiling is None:
        action, advice = "measure", "Check the saved images for missing centering or condition measurements."
    else:
        action, advice = "inspect", "Check the card in hand. Another scan is unlikely to add detail."
    limiter, factors = grade_explanation.limits(row, front, back, ceiling, dpi)
    if paused and paused.advice != advice and paused.advice not in warnings:
        warnings.append(paused.advice)
    result = {"level": level, "ai_paused": bool(paused), "prediction": predicted, "ceiling": ceiling,
              "within_one": within, "limiter": limiter, "warnings": warnings, "action": action, "advice": advice,
              "edge_status": edge, "edge_ceilings": options, "conflict": conflict,
              "front_corners": front, "back_corners": back, "dpi": dpi or None}
    # A partial limit can explain visible wear in the evidence panel. Older responses
    # without this field must not cause a paused prediction to reappear as a grade.
    if (paused and ceiling and ceiling < 10 and dpi and front and back and not photo
            and not (missing_face or repeated or invalid_scale or linked_issue or _measurement_issue(row))
            and action in ("rescan", "optional", "inspect") and not scan_backing.unverified(row)
            and not scan_backing.issue(row) and not row.get(scan_backing.CONFLICT)
            and not (issue and issue.action == "verify")):
        result["evidence_limit"] = ceiling
    result["explanation"] = grade_explanation.explain(row, result, probabilities, factors, issue=issue,
                                                       coarse=coarse, missing_face=missing_face)
    return result
