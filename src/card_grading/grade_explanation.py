"""Plain-language evidence for one saved grade. Never infer model deductions from scan findings."""

from __future__ import annotations

import re

from card_grading import condition, miscut, prices, protection, scan_backing

PAIR_ADVICE = "Compare both images with the physical card before relying on these measurements."
PAIR_SUPPORT = "The images may not show opposite sides of the same card. Treat this result as provisional."
PAIR_OUTLOOK = "Verify the pair first. Replacing just the incorrect side may be enough."


def _split(row):
    worst = float(row["centering_worst"])
    return f"{worst:g}/{100 - worst:g}"


def _centering(row, cap):
    if cap is None:
        if row.get("centering_worst") and scan_backing.review_advice(row):
            if inferred := row.get("centering_inferred"):
                return f"The {inferred} border width was inferred from the design. Check the original before grading."
            if cropped := row.get("centering_cropped"):
                return f"The {cropped} border may be clipped. Check the original before grading."
            return "The saved centering measurement is under review."
        return "The printed border on the front hasn’t been measured."
    split = _split(row)
    if inferred := row.get("centering_inferred"):
        return (f"The widest split is approximately {split}. The scan did not show the full {inferred} border. "
                "Its width was inferred from the design.")
    if cropped := row.get("centering_cropped"):
        return (f"The visible border gives a {split} split. The scan may have clipped the {cropped} border, "
                "so the true split is uncertain.")
    if cap == 10:
        threshold = prices.CENTRING_LIMITS[10]
        return f"The widest split is {split}, within the app’s {threshold}/{100 - threshold} threshold for 10."
    threshold = prices.CENTRING_LIMITS[cap + 1]
    return f"The widest split is {split}. Grade {cap + 1} needs {threshold}/{100 - threshold} or closer to even."


def _condition(first, cap, front, back, dpi, calibrated):
    """Use the highest-priority saved finding. Raw wear alone cannot reconstruct
    a cap because assess_looks considers the other corners and missing edges too.
    """
    side = "back" if first.startswith("back ") else "front"
    if cap is None:
        if front == 0:
            return "No front corners could be measured.", "corners", "front"
        return "The saved measurements don’t establish a condition limit.", "findings", ""
    if cap == 10:
        if front != 4 or back != 4:
            return "The saved ceiling leaves some corners unchecked.", "findings", ""
        return "No measured corner, border or back centering issue ruled out a 10.", "findings", ""
    if match := re.fullmatch(r"((?:front|back) [\w-]+ corner) worn back ([0-9.]+ mm)", first):
        location, value = match.groups()
        why = f"{value} of wear on the {location}" if calibrated else f"apparent wear on the {location}"
        return why, "corners", side
    if first.endswith(" corner discoloured"):
        return "discolouration on the " + first.removesuffix(" discoloured"), "corners", side
    if first.endswith(" border marked"):
        return "marks on the " + first.removesuffix(" marked"), "edges", side
    if first.startswith("back off centre"):
        return first, "findings", "back"
    if cap == 9 and "nothing found at " in first:
        return "limited image resolution", "findings", ""
    if cap == 9 and front is not None and front < 4:
        return f"only {front} of 4 front corners measured", "corners", "front"
    if cap == 9 and first == condition.NOTE_CUT_OFF:
        if back is not None and back < 4:
            return f"only {back} of 4 back corners measured", "corners", "back"
        return "incomplete corner coverage", "corners", ""
    if cap == 9 and (back is None or back < 4):
        return ("the back is missing" if back is None else f"only {back} of 4 back corners measured"), "corners", "back"
    if cap == 9 and calibrated and dpi < condition.FINE_DPI:
        return "limited image resolution", "findings", ""
    return "a saved condition limit without a recorded cause", "findings", ""


def limits(row, front, back, ceiling, dpi):
    """Explain the same minimum used by prices.scan_grade, including ties and partial evidence."""
    if miscut.held(row):
        return "A split design can make standard centering and grade estimates misleading.", [
            {"name": "Front centering", "limit": None, "binding": False, "area": "centering", "side": "front",
             "detail": "The visible border may include part of a neighboring card."},
            {"name": "Condition", "limit": None, "binding": False, "area": "edges", "side": "",
             "detail": "Check the physical edges before interpreting missing print as wear."},
        ]
    center, shape = prices.centring_grade(row), prices.condition_grade(row)
    calibrated = dpi > 0 and row.get("capture_source") != "photo"
    first = (row.get("condition_note") or "").split(";")[0]
    why, area, side = _condition(first, shape, front, back, dpi, calibrated)
    detail = why if shape is None or shape == 10 else why[0].upper() + why[1:] + "."
    factors = [
        {"name": "Front centering", "limit": center, "detail": _centering(row, center),
         "area": "centering", "side": "front"},
        {"name": "Condition", "limit": shape, "detail": detail, "area": area, "side": side},
    ]
    sites = [location for key in ("edge_review", "corner_tip_review")
             for location in str(row.get(key) or "").split("|") if location]
    if sites:
        linked = any("|" in str(row.get(key) or "") for key in (scan_backing.ASSESSMENT, scan_backing.MEASURE_MEDIA))
        orientation = ("Locations follow the first scan. Compare the linked images with the card in hand."
                       if linked else "Locations follow this scan. Compare the image with the card in hand.")
        observation = "Check the " + ", ".join(dict.fromkeys(sites)) + ". " + orientation
        factors[1]["detail"] = (detail + " " if shape and shape < 10 else "") + observation
        if not shape or shape == 10:
            factors[1].update(limit=None, area="edges" if row.get("edge_review") else "corners", side="")
    # Only link a specific tip named by the saved assessment. A merged
    # result and the open scan can have different worst or missing corners.
    if area == "corners" and side:
        for name in condition.CORNERS:
            if first.startswith(f"{side} {name} corner "):
                factors[1]["corner"] = "".join(word[0] for word in name.split("-"))
                break
    for factor in factors:
        factor["binding"] = ceiling is not None and ceiling < 10 and factor["limit"] == ceiling
    if advice := scan_backing.review_advice(row):
        return advice, factors
    if not row.get("front_file") and ceiling is None:
        return "Add a front image to check centering and condition.", factors
    if center is None and shape is None:
        return "Measure the saved images to check centering and condition.", factors
    if center is None:
        return f"Condition limits this card to {shape} at most. Front centering is still unknown.", factors
    if shape is None:
        return f"Front centering allows up to {center}. Condition is still unknown.", factors
    if ceiling == 10:
        if front != 4 or back != 4 or dpi < condition.FINE_DPI:
            return "The saved 10 is a ceiling. Check the corners and fine surface detail in hand.", factors
        return "No measured defect ruled out a 10. Check gloss and fine scratches in hand.", factors
    reasons = []
    if center == ceiling:
        reasons.append(f"centring at {_split(row)}")
    if shape == ceiling:
        reasons.append(why)
    return f"Limited to {ceiling} by " + " and ".join(reasons) + ".", factors


def _basis(row, review, probabilities):
    own, ai, limit = prices.own_grade(row), review["prediction"], review["ceiling"]
    if own is not None:
        text = f"You set {own}. Your grade takes priority in the price comparison."
        if limit is not None and own > limit:
            text += f" It exceeds the measured limit of {limit}."
        return text
    if ai is not None:
        text = f"The image model estimated {ai}."
        if ai in probabilities:
            text += f" It assigned {probabilities[ai]:.0%} of its probability to that grade."
        return text + " The model doesn’t report individual deductions."
    if limit is None:
        return "A scan limit needs both front centering and condition. There’s no AI estimate or personal grade yet."
    return (f"The scan sets a ceiling of {limit} from the areas measured. It doesn’t predict a grade. "
            "Wear elsewhere could lower the result.")


def _support(review):
    front, back = review["front_corners"], review["back_corners"]
    edge, dpi, within = review["edge_status"], review["dpi"], review["within_one"]
    if review["conflict"]:
        return "The AI estimate exceeds the measured limit. Inspect the limiting area before using it."
    if front is None and review["action"] == "rescan":
        return "A front image is needed to measure this card."
    if edge == "pending" or front is None:
        if front is None or dpi is None:
            return "The saved measurements don’t establish how much of the card was visible."
        if back is None:
            return "The saved measurements don’t cover the back or check which edge entered the scanner first."
        return "The saved measurements don’t check which edge entered the scanner first."
    if edge == "incomplete":
        return "There are too many possible feed edges to verify that the limit holds for all of them."
    if edge == "sensitive":
        return "The edge that entered the scanner first can hide wear. The result depends on which edge is ignored."
    if back is None:
        return "There are no saved corner measurements for the back."
    if front < 2 or back < 2:
        return "Too few corners were measurable. A missing measurement says nothing about wear at that tip."
    if review["ceiling"] is None:
        return "One or both measurements needed for a scan limit are missing."
    if within is not None and within < 0.8:
        return f"The model spreads its estimate across several grades. {within:.0%} falls within one grade."
    if front < 4 or back < 4:
        return "Some corners could not be measured. Check those tips in hand for wear."
    if dpi is None:
        return ""
    if dpi < condition.FINE_DPI:
        return f"All eight corners were measured, but {dpi:g} dpi can hide fine wear."
    if edge == "stable":
        return "The feed edge is uncertain, although every tested edge gave the same limit."
    if review["prediction"] is not None and within is None:
        return "The scan is detailed, but the model didn’t provide usable grade probabilities."
    return "All eight corners were measured at high resolution with no feed-edge ambiguity."


def _outlook(row, review, factors):
    action, limit = review["action"], review["ceiling"]
    if not row.get("front_file"):
        return "The front is missing. Add it before checking centering."
    if action == "measure":
        return "Check the images you already have first. This can fill in missing measurements without a new scan."
    if review["edge_status"] in ("sensitive", "incomplete"):
        return "Showing the full outline could settle which edge is missing and change the measured limit."
    if action == "inspect":
        return "Another scan is unlikely to help. Tilt the card under a light to check gloss, dents and fine scratches."
    if not row.get("back_file") and (review["back_corners"] is None or action == "rescan"):
        return "A back image would reveal wear and centering that the front alone can’t show."
    if review["dpi"] is None:
        return "A calibrated scan could tell whether the apparent wear is large enough to limit the grade."
    if factors[0]["binding"]:
        return f"Clearer corners could reveal more wear. With the same centering, the limit stays at {limit} or lower."
    if review["front_corners"] != 4 or review["back_corners"] != 4:
        return "A different feed edge could reveal hidden corners. The limit could move in either direction."
    return "Higher resolution could show finer wear. A clearer image alone won’t improve the card’s condition."


def explain(row, review, probabilities, factors, *, issue=None, coarse=False, missing_face=False):
    support = _support(review)
    outlook = _outlook(row, review, factors)
    if review["action"] == "verify":
        support, outlook = PAIR_SUPPORT, PAIR_OUTLOOK
    elif issue:
        support = issue.advice
        if review["action"] != "measure":
            outlook = "Check the saved images first. An image problem does not establish card damage."
    elif missing_face:
        support = "Both images are needed to verify the saved measurements."
    elif coarse and not review["conflict"]:
        support = "Some corners were visible only on a coarser scan. Fine wear there could have been missed."
    if review["dpi"] is None and row.get("front_file"):
        support = " ".join(filter(None, (support, "Wear is approximate without a verified image scale.")))
    return {"basis": _basis(row, review, probabilities), "support": support, "factors": factors,
            "outlook": outlook}


def requested_rescan(review, record):
    review.update(action="rescan", advice=record["reason"])
    review["explanation"]["outlook"] = ("A new scan could confirm areas the saved images leave unclear. "
                                        "Keep the original measurements until you compare both scans.")


def require_pair(view):
    """Conflicting scans take priority over suggestions to grade, price or rescan."""
    review = view["grade_review"]
    review.update(action="verify", level="low" if review["level"] != "unrated" else "unrated",
                  advice=PAIR_ADVICE, ai_paused=True, prediction=None, within_one=None, ceiling=None,
                  edge_status="pending", edge_ceilings=[], conflict=False, warnings=[], limiter=PAIR_SUPPORT,
                  front_corners=None, back_corners=None)
    review.pop("evidence_limit", None)
    review["explanation"].update(basis=PAIR_ADVICE, support=PAIR_SUPPORT, outlook=PAIR_OUTLOOK, factors=[])
    own = prices.own_grade(view)
    conflict = view.get("grading_conflict")
    if not conflict:
        view["review_summary"].update(recommendation="Check the scan pair", reason=review["advice"], comparison=None,
                                      source="owner" if own else "none", grade=own, interval=None)
    view.update(ai_grade="", ai_expected="", ai_probs="", ai_model="", ai_prob_map={},
                scan_grade="", condition_grade="", centring_grade="", submission_eligible=False,
                corners_seen="", back_corners_seen="")
    # A staged identity check can discover a conflict after the price view was built.
    view.update(worth_grading=False, long_shot=False, closer_look="", ai_ev=None, grading_gain="", long_gain="",
                judged_grade="", judged_price="", long_grade="", long_price="",
                grading_note=conflict or (protection.PAUSED if protection.held(view) else PAIR_ADVICE))
    if view.get("price_product") and view["price_product"] != prices.BY_HAND:
        # No automatic guide amount follows a disputed face. Rebuild the
        # watchlist and handling notes without repeating stale dollar values.
        view.update(dict.fromkeys((*prices.PRICE_FIELDS, "price_dearest", "worth"), ""))
        view.update(price_unconfirmed=True, price_note=prices.PAIR_QUOTE, ladder=[])
        view["set_aside"] = "; ".join(prices.set_aside_reasons(view))
        return
    for rung in view.get("ladder", ()):
        rung["mark"] = rung["net"] = ""
    view["set_aside"] = "; ".join(reason for reason in view.get("set_aside", "").split("; ")
                                  if not reason.removeprefix("could be ").startswith("worth grading: about "))
