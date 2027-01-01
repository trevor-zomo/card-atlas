"""The card detail summary shared by the browser and Apple clients.

Only use information already in the catalogue here. Inspecting image pixels is a
separate, on-demand operation. An upper bound never stands in for a prediction.
"""

from __future__ import annotations

from card_grading import confidence, duplicates, grading_plan, miscut, prices, protection


def _interval(prediction: int | None, probabilities: dict[int, float]) -> dict | None:
    """Shortest consecutive range containing the prediction and at least 80% of the model mass."""
    if prediction is None or not probabilities:
        return None
    total = sum(probabilities.values())
    ranges = []
    for low in range(1, prediction + 1):
        for high in range(prediction, 11):
            mass = sum(probabilities[g] for g in range(low, high + 1)) / total
            if mass >= 0.8 - 1e-9:
                ranges.append((high - low, -mass, low, high))
                break
    _, negative_mass, low, high = min(ranges)
    return {"low": low, "high": high, "share": round(-negative_mass, 4)}


def _comparison(card: dict, grade: int | None, fee: float) -> dict | None:
    """A single grade's proceeds and the sale price needed to match raw, before shipping."""
    if (protection.held(card) or miscut.held(card) or not duplicates.original(card) or not card.get("card_code")
            or prices.unconfirmed_price(card)):
        return None
    raw = grading_plan.quote(card, "price_ungraded")
    cost = grading_plan.cents(fee)
    return grading_plan.scenario(card, grade, raw, cost) | {
        "raw": raw, "fee": cost, "break_even": raw + cost if raw is not None else None,
    }


def _below_raw(card: dict, comparison: dict, interval: dict | None) -> bool:
    """A missing tail price must never justify submitting a card.

    We can still rule out a gain across the supported range if each grade from
    the low end of the model interval through the scan limit has a losing quote.
    """
    limit = card["grade_review"]["ceiling"]
    if not interval or limit is None or comparison["above_limit"] or comparison["break_even"] is None:
        return False
    for grade in range(interval["low"], limit + 1):
        price = grading_plan.quote(card, prices.GRADED_FIELDS[grade])
        if price is None or price >= comparison["break_even"]:
            return False
    return True


def _recommendation(card: dict, settings: dict, own: int | None, comparison: dict | None,
                    interval: dict | None, captured: bool) -> tuple[str, str]:
    """Only suggest paying for grading with an exact owner quote or fully priced model result."""
    review, ev = card["grade_review"], card["ai_ev"]
    if miscut.held(card):
        if card["miscut"] == miscut.REVIEW:
            return "Check for a miscut", review["advice"]
        return "Marked as a miscut", miscut.PRICE_NOTE
    if not duplicates.original(card):
        return "Check the original", "Use the original physical copy for the grading decision."
    if not card.get("card_code"):
        return "Check identity", "Confirm the player, year, set and number before comparing prices."
    if prices.unconfirmed_price(card):
        return "Check identity", prices.CHECK_QUOTE
    if protection.held(card):
        return "Protected card", protection.ADVICE
    if card.get("card_id") and not captured and card.get("price_product") != prices.BY_HAND:
        return "Review the scan", "Add both images before relying on a guide price for grading."
    if own is not None and comparison and comparison["above_limit"]:
        return "Check the grade", (f"Your grade of {own} exceeds the scan limit of {review['ceiling']}. "
                                   "Inspect both sides before relying on that price.")
    if review["conflict"] and own is None:
        return "Check the grade", (f"The AI estimates {review['prediction']}, above the scan limit of "
                                   f"{review['ceiling']}. Check the marked areas before deciding.")
    if card.get("needs_look") or review["edge_status"] in ("sensitive", "incomplete"):
        return "Review the scan", "Check both sides and any cropped edges before relying on the grade."
    if hold := confidence.capture_issue(card):
        return "Review the scan", hold.advice
    if own and (problem := confidence.owner_issue(card)):
        return "Review the scan", problem
    if own and review["ai_paused"] and captured:
        return "Check saved scans", review["advice"]
    if own is None and review["action"] == "measure":
        return "Check saved scans", "Choose Measure scans to update the corner and edge checks using your saved images."
    if own is None and review["ai_paused"]:
        return "Review the scan", review["warnings"][0] if review["warnings"] else review["advice"]
    if own is None and review["prediction"] is not None and (
            review["front_corners"] != 4 or review["back_corners"] != 4 or not review["dpi"]):
        return "Review the scan", review["advice"]
    raw = prices._price(card, "price_ungraded")
    if not raw:
        return "Raw price needed", "Add an ungraded price to compare the card with its value after fees."
    fee = settings["fee"]
    if own is not None:
        if not comparison or comparison["gain"] is None:
            return "Graded price needed", f"There’s no price for your grade of {own}. Check sales at that grade."
        net = comparison["gain"] / 100
        basis = f"At your grade of {own}"
    elif not prices.best_grade(card):
        return "Graded prices needed", "Only the raw price is available. Check graded sales before deciding."
    elif review["prediction"] is None:
        if review["ceiling"] is None:
            return "Check condition", "Measure the scans or record your own grade to compare prices."
        return "Grade needed", "The scan sets an upper limit. Get an AI estimate or record your own grade."
    elif review["level"] in ("low", "unrated"):
        return "Check the grade", "The estimate has limited support. Inspect both sides before deciding."
    elif not comparison or comparison["price"] is None:
        return "Check graded prices", f"There’s no quote at grade {review['prediction']}. Check sales at that grade."
    elif not ev or ev.get("fully_quoted") is not True:
        if ev and _below_raw(card, comparison, interval):
            low, high = interval["low"], review["ceiling"]
            band = f"Grade {low} falls" if low == high else f"Grades {low}–{high} fall"
            return "Keep raw", (f"{band} short of the ${comparison['break_even'] / 100:,.2f} needed to match raw "
                                "after the fee. Some other grades have no quote.")
        return "Check graded prices", "Some likely grades lack a price. Review the price gaps before deciding."
    elif ev.get("above_limit"):
        return "Check the grade", ("The model includes grades above the scan limit. "
                                   "Check the measured areas before relying on an expected gain.")
    else:
        net = ev["expected_net"]
        basis = "Across the AI estimates"
    baseline = "your value" if own is None and prices._price(card, "value") else "raw"
    result = f"is ${abs(net):,.2f} {'above' if net > 0 else 'below'} {baseline}" if net else "breaks even"
    explanation = f"{basis}, the estimate {result} after the ${fee:,.2f} fee."
    if net <= 0:
        return "Keep raw", explanation
    if net < settings["min_gain"]:
        return "Below your target", explanation + f" Your target is ${settings['min_gain']:,.2f}."
    return "Consider grading", explanation + " Check the surface in hand first."


def summary(card: dict, settings: dict, probabilities: dict[int, float], *, captured: bool) -> dict:
    """Keep personal judgment, model estimates and measured limits explicitly distinct."""
    own = prices.own_grade(card)
    review = card["grade_review"]
    prediction, ceiling = review["prediction"], review["ceiling"]
    source = "owner" if own else "ai" if prediction else "scan" if ceiling else "none"
    interval = _interval(prediction, probabilities)
    comparison = _comparison(card, own or prediction, settings["fee"])
    if comparison and (
            (captured
             and (comparison["above_limit"] or review["ai_paused"] or (own and confidence.owner_issue(card))
                  or (not own and prediction and card.get("submission_eligible") is False)))
            or (card.get("card_id") and not captured
                and (not own or card.get("price_product") != prices.BY_HAND))):
        # Preserve the requested quote and the reason it cannot fund grading.
        comparison.update(gain=None, net=None)
    recommendation, reason = _recommendation(card, settings, own, comparison, interval, captured)
    return {"source": source, "grade": own or prediction or ceiling,
            "interval": interval, "comparison": comparison, "recommendation": recommendation, "reason": reason}
