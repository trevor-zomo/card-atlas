"""The ordinary price ladder, saved measurements and a safe automatic recommendation are separate."""

import json

import pytest

from card_grading import (
    app_cards,
    capture,
    condition,
    confidence,
    grade_explanation,
    grader,
    grading_plan,
    identify,
    identity_review,
    prices,
    protection,
)


def sample(**changes):
    return dict(card_id="one", folder_originals="yes", front_crop_sha256="a" * 64, back_crop_sha256="b" * 64,
                card_code="1976-TOPPS-303-HIMES", year="1976", brand="TOPPS",
                card_number="303", player="DICK HIMES", front_file="front.jpg", back_file="back.jpg",
                corners_seen="4", back_corners_seen="4", centering_worst="51", condition_grade="9",
                condition_note="back top-left corner worn back 0.11 mm", corner_wear="0.11", dpi="600",
                feed_edge_ceilings="[]", ai_grade="9", ai_probs=grader.format_probs({9: 1}),
                price_product="price guide: DICK HIMES #303", price_ungraded="12", price_psa8="110",
                price_psa9="180", price_psa10="500") | changes


@pytest.mark.parametrize("change", [
    {"ai_probs": ""}, {"ai_probs": "{"}, {"ai_probs": "[]"}, {"ai_probs": "[" * 1300},
    {"ai_expected": "1.00"}, {"ai_expected": "NaN"}, {"ai_expected": "inf"},
    {"ai_grade": "9", "ai_expected": "5.08", "ai_probs": grader.format_probs({9: .51, 1: .49})},
    {"ai_grade": "9", "ai_expected": "1.00", "ai_probs": grader.format_probs({1: 1})},
    {"ai_probs": '{"1":0,' + grader.format_probs({9: 1})[1:]},
])
@pytest.mark.parametrize("signed", [False, True])
def test_corrupt_estimate_is_preserved_but_cannot_support_a_sale(change, signed):
    row = sample(**change)
    if signed:
        row[grader.AI_EVIDENCE] = grader._evidence(row, result=True)
    saved = row.copy()
    assert not grader.current_estimate(row) and not grader.completed(row)
    grader.bind_legacy_estimate(row)
    assert row == saved
    shown = app_cards.card_view(row)
    assert not shown["ai_grade"] and not shown["ai_probs"] and not shown["grading_gain"]
    assert not shown["worth_grading"] and not shown["grade_review"]["ai_paused"]
    assert any("saved AI" in w for w in shown["grade_review"]["warnings"])
    assert decision(shown)["gain"] is None
    assert decision(shown)["group"] != "ready"
    assert row == saved


def test_old_corroborated_estimate_accepts_rounding_but_never_invents_a_probability():
    for expected in ("", "9", "9.00", "9.01"):
        row = sample(ai_expected=expected, ai_probs=grader.format_probs({9: .995, 10: .005}))
        assert grader.completed(row) and prices.ai_grade(row) == 9
        grader.bind_legacy_estimate(row)
        assert row.get(grader.AI_EVIDENCE) and grader.completed(row)
    assert not grader.completed(sample(ai_expected="9.01", ai_probs=grader.format_probs({9: 1})))


def decision(view):
    check = dict(stale=False, checks=dict.fromkeys(grading_plan.CHECKS, "ok"))
    return grading_plan.decision(view, None, check, None, 2500, 5000, True)


def check_provisional(row, *, disputed_guide=False):
    original = row.copy()
    view = app_cards.card_view(row)
    assert row == original
    assert view["review_summary"]["recommendation"] != "Consider grading"
    assert not view["worth_grading"] and not view["long_shot"] and view["ai_ev"] is None
    assert "worth grading" not in view["set_aside"]
    assert row["price_ungraded"] == "12" and row["price_psa9"] == "180"
    if disputed_guide:
        assert view["price_note"] == prices.PAIR_QUOTE and view["price_unconfirmed"]
        assert not view["price_ungraded"] and not view["price_psa9"] and not view["worth"]
        assert not any(r["price"] or r["net"] for r in view["ladder"])
    else:
        assert view["price_ungraded"] == "12" and view["price_psa9"] == "180"
    assert decision(view)["group"] != "ready" and decision(view)["gain"] is None
    return view["grade_review"]


@pytest.mark.parametrize("side", ["front", "back"])
@pytest.mark.parametrize("count", ["", "0", "1", "2", "3", "5", "-1", "bad"])
def test_a_concentrated_estimate_cannot_fill_missing_tips(side, count):
    field = "corners_seen" if side == "front" else "back_corners_seen"
    row = sample(**{field: count})
    review = check_provisional(row)
    assert review["ai_paused"] and review["prediction"] is review["within_one"] is None
    if side == "front" and count not in ("1", "2", "3"):
        # A historical result may still say nine. Suppress it on every
        # current surface if it has no count of observed front corners.
        assert review["ceiling"] is None and not review.get("evidence_limit")
        assert row["condition_grade"] == "9"
        view = app_cards.card_view(row)
        assert not view["scan_grade"] and not view["condition_grade"]
        assert view["centring_grade"] == "10"
    else:
        assert review["ceiling"] == 9
    assert review["level"] == "low"
    if count in ("0", "1", "2", "3"):
        assert review[side + "_corners"] == int(count)
        assert any(f"{side} corners" in warning for warning in review["warnings"])
    else:
        assert review[side + "_corners"] is None and review["action"] == "measure"
    assert "All eight" not in review["explanation"]["support"]


def test_incomplete_evidence_does_not_erase_wear_or_invent_a_defect():
    worn = sample(corners_seen="0", condition_grade="6", corner_wear="0.34", ai_grade="", ai_probs="",
                  condition_note="back bottom-right corner worn back 0.34 mm; " + condition.NOTE_FRONT_UNSEEN)
    review = app_cards.card_view(worn)["grade_review"]
    assert review["prediction"] is None and review["ceiling"] == 6 and review["level"] == "low"
    assert "0.34 mm" in review["limiter"] and "ceiling" in review["explanation"]["basis"]
    factor = review["explanation"]["factors"][1]
    assert factor["side"] == "back" and factor["corner"] == "br" and factor["binding"]
    cropped = sample(corners_seen="2", dpi="300", condition_note=condition.NOTE_CUT_OFF, corner_wear="")
    factor = check_provisional(cropped)["explanation"]["factors"][1]
    assert factor["side"] == "front" and "2 of 4" in factor["detail"] and "wear" not in factor["detail"]


def test_a_linked_fine_scan_cannot_promote_tips_seen_only_coarsely():
    sites = [f"{side} {corner} corner" for side in ("front", "back") for corner in condition.CORNERS]
    row = sample(measured_sites="|".join([*sites, "front top-right corner (coarse)"]))
    review = check_provisional(row)
    assert review["level"] == "low" and review["action"] == "optional"
    assert "coarser" in review["explanation"]["support"]
    assert review["front_corners"] == review["back_corners"] == 4
    assert confidence.review(row | {"ai_grade": ""}, 600, {})["level"] == "moderate"
    complete = app_cards.card_view(row | {"measured_sites": "|".join(sites)})
    assert complete["grade_review"]["level"] == "high" and decision(complete)["group"] == "ready"


@pytest.mark.parametrize("fields", [
    {"corners_seen": "", "back_corners_seen": "", "feed_edge_ceilings": ""},
    {"condition_grade": ""}, {"centering_worst": ""}, {"condition_grade": "8"},
    {"feed_edge_ceilings": ""}, {"feed_edge_ceilings": "null"}, {"feed_edge_ceilings": "[9,7]"},
    {"capture_source": "photo"}, {"dpi": ""},
    {"dpi": "300", "condition_grade": "10", "ai_grade": "10", "ai_probs": grader.format_probs({10: 1})},
])
def test_a_saved_prediction_is_provisional_without_a_reliable_limit(fields):
    review = check_provisional(sample(**fields))
    assert review["level"] == "low" and review["advice"]


def test_a_lower_estimate_still_needs_coverage_before_recommending_grading():
    review = check_provisional(sample(condition_grade="10", condition_note="", corners_seen="3"))
    assert review["level"] == "low" and review["prediction"] is review["ceiling"] is None
    assert review["ai_paused"] and any("3 of 4 front corners" in warning for warning in review["warnings"])
    # A genuine lower-resolution scan can support a lower estimate with all tips measured.
    assert decision(app_cards.card_view(sample(dpi="300")))["group"] == "ready"


def test_saved_notes_that_contradict_counts_require_review_without_rewriting_either():
    for note in (condition.NOTE_FRONT_UNSEEN, "the back could not be looked at", condition.NOTE_CUT_OFF):
        row = sample(condition_note="back top-left corner worn back 0.11 mm; " + note)
        review = check_provisional(row)
        assert review["level"] == "low" and review["action"] == "measure"
        assert review["front_corners"] == review["back_corners"] == 4
        assert "disagree" in review["advice"] and "0.11 mm" in review["limiter"]
    assert check_provisional(sample(status=capture.STATUS_REVIEW))["level"] == "low"
    old = sample(condition_note="nothing found at the front top-right corner, seen too coarsely to tell a 10 from a 9")
    assert check_provisional(old)["level"] == "low"


def test_a_ceiling_alone_can_prompt_a_closer_look_without_promising_the_grade():
    row = sample(ai_grade="", ai_probs="", corners_seen="2")
    view = app_cards.card_view(row)
    assert view["closer_look"] and "worth grading" not in view["set_aside"] and not view["grading_gain"]
    assert view["review_summary"]["source"] == "scan" and decision(view)["group"] == "inspect"
    assert decision(view)["gain"] is None


@pytest.mark.parametrize("dpi", ["72", "96", "149", "2401", "-600", "0", "inf", "-inf", "nan", "bad"])
def test_suspicious_scale_is_not_calibration_or_a_measurement_in_millimetres(dpi):
    row = sample(dpi=dpi)
    assert not grader.batch_eligible(row)
    review = check_provisional(row)
    assert review["level"] == "low" and review["dpi"] is None
    assert "resolution" in review["advice"] and " mm" not in str(review["explanation"]) + review["limiter"]
    assert "apparent wear" in review["limiter"]
    json.dumps(review, allow_nan=False)
    # Neither a bad linked scale nor a plausible maximum hides a suspect source.
    for raw, finest in ((row, 600), (sample(), float("inf")), (sample(), float("nan"))):
        linked = confidence.review(raw, finest, {9: 1})
        assert linked["dpi"] is None and linked["level"] == "low"
        json.dumps(linked, allow_nan=False)


@pytest.mark.parametrize("code", ["glare", "blur", "corner", "edge", "missing"])
def test_obscured_capture_is_for_review_and_does_not_prove_damage(code):
    row = sample(capture_checks=json.dumps([dict(code=code, side="back")]))
    assert not grader.batch_eligible(row)
    review = check_provisional(row)
    assert review["level"] == "low" and "back" in review["advice"]
    assert "Scan repair" in review["advice"] and "damage" in review["explanation"]["outlook"]
    assert review["ceiling"] == prices.scan_grade(row) == 9


@pytest.mark.parametrize("fields", [
    {"back_file": "front.jpg"},
    {"capture_checks": '[{"code":"glare","side":"front"},{"code":"pair"}]'},
    {"note": "Check the order; " + capture.MISSING_PAGE},
    {"read_front": "DICK HIMES", "read_back": "NEIL CLABO"},
    {"read_number": "46"},
    {"read_warning": identity_review.SIZE_WARNING},
])
@pytest.mark.parametrize("owner", [False, True])
def test_disputed_pairs_take_priority_over_model_prices_and_capture_issues(fields, owner):
    row = sample(**fields)
    if owner:
        row["price_product"] = prices.BY_HAND
    assert not grader.batch_eligible(row)
    review = check_provisional(row, disputed_guide=not owner)
    assert review["action"] == "verify" and review["level"] == "low"
    assert review["prediction"] is review["ceiling"] is review["within_one"] is None
    view = app_cards.card_view(row)
    assert not view["scan_grade"] and not view["ai_grade"] and not view["review_summary"]["grade"]
    assert "Verify the pair first" in review["explanation"]["outlook"]
    assert decision(app_cards.card_view(row))["group"] == "hold"


@pytest.mark.parametrize("owner", [False, True])
def test_late_pair_warning_preserves_owner_values_and_retracts_guide_and_grading(owner):
    row = sample(alert="Favorite player")
    if owner:
        row["price_product"] = prices.BY_HAND
    view = app_cards.card_view(row)
    assert decision(view)["group"] == "ready" and view["worth_grading"] and view["ai_ev"]
    assert view["submission_eligible"] and view["corners_seen"] == view["back_corners_seen"] == "4"
    view["grade_review"]["evidence_limit"] = 9
    grade_explanation.require_pair(view)
    assert view["grade_review"]["action"] == "verify" and decision(view)["group"] == "hold"
    assert not view["submission_eligible"] and not view["corners_seen"] and not view["back_corners_seen"]
    assert "evidence_limit" not in view["grade_review"] and not view["grade_review"]["explanation"]["factors"]
    assert view["review_summary"]["comparison"] is None
    assert not any(view[k] for k in ("grading_gain", "long_gain", "ai_ev", "worth_grading", "long_shot"))
    assert "worth grading" not in view["set_aside"] and "Favorite player" in view["set_aside"]
    assert view["scan_grade"] == view["ai_grade"] == "" and row["price_psa9"] == "180"
    if owner:
        assert view["price_psa9"] == "180" and view["price_ungraded"] == "12"
        assert not any(r["net"] for r in view["ladder"])
    else:
        assert view["price_unconfirmed"] and view["price_note"] == prices.PAIR_QUOTE
        assert not any(view.get(k) for k in (*prices.PRICE_FIELDS, "price_dearest", "worth", "ladder"))
        assert "$" not in view["set_aside"]
    assert view["grade_review"]["ai_paused"]


@pytest.mark.parametrize("side", ["front", "back"])
def test_saved_counts_cannot_substitute_for_an_explicitly_missing_image(side):
    row = sample()
    del row[side + "_file"]
    for candidate in (row, row | {side + "_file": ""}):
        review = check_provisional(candidate)
        assert review["level"] == "low" and review["action"] == "rescan"
        assert review["front_corners"] == review["back_corners"] == 4
        assert "Both images" in review["explanation"]["support"]


def test_provisional_single_sided_model_input_does_not_establish_a_grading_opportunity():
    row = sample(back_file="", corners_seen="", back_corners_seen="", condition_grade="",
                 centering_worst="", condition_note="", feed_edge_ceilings="")
    assert not grader.batch_eligible(row)
    assert check_provisional(row)["ceiling"] is None
    assert not grader.batch_eligible(row | {"back_file": row["front_file"], "ai_grade": ""})
    for field in ({"capture_source": "photo"}, {"dpi": ""}):
        assert check_provisional(row | {"back_file": "back.jpg"} | field)["dpi"] is None


def test_protection_keeps_priority_and_cannot_project_even_a_stale_model_result():
    for status in (protection.MANUAL, protection.DETECTED):
        row = sample(protection=status, capture_checks='[{"code":"glare"}]', own_grade="8")
        assert not grader.batch_eligible(row) and grader.expected_grading_ev({9: 1}, row) is None
        review = check_provisional(row)
        assert review["level"] == "unrated" and review["action"] == "inspect"
        assert review["advice"] == protection.ADVICE and review["ceiling"] is review["prediction"] is None
        assert prices.primary_grade(row) == 8
        view = app_cards.card_view(row)
        grade_explanation.require_pair(view)
        assert view["grading_note"] == protection.PAUSED and decision(view)["group"] == "hold"


def test_confirmed_identity_and_duplicate_reminder_do_not_block_a_sound_copy():
    row = sample(read_by=identify.BY_HAND, read_front="DICK HIMES", read_back="NEIL CLABO",
                 capture_checks='[{"code":"duplicate"}]')
    assert grader.batch_eligible(row)
    view = app_cards.card_view(row)
    assert view["grade_review"]["level"] == "high" and decision(view)["group"] == "ready"
    assert not grader.batch_eligible(row | {"capture_checks": '[{"code":"pair"}]'})
