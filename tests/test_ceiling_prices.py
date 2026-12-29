"""A graded price alone does not establish a gain over raw."""

import pytest

from card_grading import app_cards, grader, prices


@pytest.mark.parametrize("raw", ["", "0", "unavailable"])
def test_submission_never_treats_a_missing_raw_quote_as_a_free_card(raw):
    row = dict(card_id="A-1", card_code="CODE", year="1975", front_file="f.jpg", back_file="b.jpg",
               dpi="600", feed_edge_ceilings="[]", corners_seen="4", back_corners_seen="4",
               centering_worst="51", condition_grade="9", price_ungraded=raw, price_psa8="500",
               price_psa9="700", triage="submit")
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
