"""The card detail summary shared by the browser and Apple clients.

Only use information already in the catalogue here. Inspecting image pixels is a
separate, on-demand operation. An upper bound never stands in for a prediction.
"""

from __future__ import annotations

from card_grading import miscut, prices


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


def _recommendation(card: dict, settings: dict, own: int | None) -> tuple[str, str]:
    """Use a quoted grade for a manual estimate or the model's weighted result with complete prices.

    A price at a lower grade is useful context in the ladder, but is not a quote for this grade.
    """
    review, ev = card["grade_review"], card["ai_ev"]
    if miscut.held(card):
        if card["miscut"] == miscut.REVIEW:
            return "Check for a miscut", review["advice"]
        return "Marked as a miscut", miscut.PRICE_NOTE
    if not card.get("card_code"):
        return "Check identity", "Confirm the player, year, set and number before comparing prices."
    if review["conflict"] and own is None:
        return "Check the grade", (f"The AI estimates {review['prediction']}, above the scan limit of "
                                   f"{review['ceiling']}. Check the marked areas before deciding.")
    if card.get("needs_look") or review["edge_status"] in ("sensitive", "incomplete"):
        return "Review the scan", "Check both sides and any cropped edges before relying on the grade."
    if own is None and review["action"] == "measure":
        return "Check saved scans", "Choose Measure scans to update the corner and edge checks using your saved images."
    raw = prices._price(card, "price_ungraded")
    if not raw:
        return "Raw price needed", "Add an ungraded price to compare the card with its value after fees."
    fee = settings["fee"]
    if own is not None:
        price = prices._price(card, prices.GRADED_FIELDS[own]) if own in prices.GRADED_FIELDS else 0
        if not price:
            return "Graded price needed", f"There’s no price for your grade of {own}. Check sales at that grade."
        net = round(price - raw - fee, 2)
        basis = f"At your grade of {own}"
    elif not prices.best_grade(card):
        return "Graded prices needed", "Only the raw price is available. Check graded sales before deciding."
    elif review["prediction"] is None:
        if review["ceiling"] is None:
            return "Check condition", "Measure the scans or record your own grade to compare prices."
        return "Grade needed", "The scan sets an upper limit. Get an AI estimate or record your own grade."
    elif review["level"] in ("low", "unrated"):
        return "Check the grade", "The estimate has limited support. Inspect both sides before deciding."
    elif not ev or ev["p_covered"] < 0.9995:
        return "Check graded prices", "Some likely grades lack a price. Review the price gaps before deciding."
    else:
        net = ev["expected_net"]
        basis = "Across the AI estimates"
    baseline = "your value" if own is None and prices._price(card, "value") else "raw"
    comparison = f"is ${abs(net):,.2f} {'above' if net > 0 else 'below'} {baseline}" if net else "breaks even"
    explanation = f"{basis}, the estimate {comparison} after the ${fee:,.2f} fee."
    if net <= 0:
        return "Keep raw", explanation
    if net < settings["min_gain"]:
        return "Below your target", explanation + f" Your target is ${settings['min_gain']:,.2f}."
    return "Consider grading", explanation + " Check the surface in hand first."


def summary(card: dict, settings: dict, probabilities: dict[int, float]) -> dict:
    """Keep personal judgment, model estimates and measured limits explicitly distinct."""
    own = prices.own_grade(card)
    review = card["grade_review"]
    prediction, ceiling = review["prediction"], review["ceiling"]
    source = "owner" if own else "ai" if prediction else "scan" if ceiling else "none"
    recommendation, reason = _recommendation(card, settings, own)
    return {"source": source, "grade": own or prediction or ceiling,
            "interval": _interval(prediction, probabilities), "recommendation": recommendation, "reason": reason}
