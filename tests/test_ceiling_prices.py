"""A graded price alone does not establish a gain over raw."""

import pytest

from card_grading import app_cards, grader, prices


def test_a_personal_valuation_does_not_supply_a_missing_raw_quote():
    row = dict(value="30", price_psa8="150", own_grade="8", triage="submit")
    assert grader.expected_grading_ev({8: 1}, row) is None
    assert grader.expected_grading_ev({8: 1}, row | {"price_ungraded": "10"})["expected_net"] == 95
    guide = row | {"price_ungraded": "10", "price_psa8": "", "price_psa7": "125"}
    assert prices.judged_grade(guide) == (7, 125)
    assert prices.submission_quote(guide) is None
    assert app_cards.submission([guide], 25)["net"] == "-25.00"


def test_owner_can_check_an_exact_quote_while_the_pair_awaits_measurement():
    row = dict(card_id="B-1", card_code="KNOWN", front_file="f.jpg", back_file="b.jpg", dpi="300",
               price_ungraded="10", price_psa9="120", own_grade="9", triage="submit", price_product=prices.BY_HAND)
    view = app_cards.card_view(row)
    assert (view["judged_grade"], view["judged_price"]) == ("9", "120.00")
    assert not view["grading_gain"] and not view["worth_grading"] and view["grade_review"]["ai_paused"]
    assert app_cards.submission([row], 25)["net"] == "-25.00"
    assert not app_cards.card_view(row | {"protection": "manual"})["judged_grade"]
    assert not app_cards.card_view(row | {"back_file": ""})["judged_grade"]
    assert not app_cards.card_view(row | {"corners_seen": "2"})["judged_grade"]
    assert prices.own_grade({"own_grade": "²"}) is None


@pytest.mark.parametrize("raw", ["", "0", "unavailable"])
def test_submission_never_treats_a_missing_raw_quote_as_a_free_card(raw):
    row = dict(card_id="A-1", card_code="CODE", year="1975", front_file="f.jpg", back_file="b.jpg",
               dpi="600", feed_edge_ceilings="[]", corners_seen="4", back_corners_seen="4",
               centering_worst="51", condition_grade="9", own_grade="8", price_ungraded=raw, price_psa8="500",
               price_psa9="700", triage="submit", price_product=prices.BY_HAND)
    view = app_cards.card_view(row)
    assert view["judged_price"] == "500.00" and view["long_price"] == "700.00"
    assert not view["grading_gain"] and not view["long_gain"]
    assert prices.grading_gain(row, 25) is prices.long_shot_gain(row, 25) is None
    assert grader.expected_grading_ev({8: 1}, row) is None
    assert not app_cards.card_view(row | {"corners_seen": "2"})["closer_look"]
    assert app_cards.submission([row], 25)["net"] == "-25.00"
    known = row | {"card_id": "A-2", "price_ungraded": "10"}
    assert app_cards.submission([row, known], 25) == {
        "cards": 2, "raw_value": "10.00", "graded_value": "500.00", "fees": "50.00", "net": "440.00"}
    assert prices.grading_gain(known, 25) == 465 and prices.long_shot_gain(known, 25) == 665
