"""An upper bound still needs its evidence when a row leaves the app."""

import pytest

from card_grading import app_cards, confidence, grader, prices


@pytest.mark.parametrize("stale", [False, True])
def test_a_reduced_scan_row_cannot_turn_into_a_guide_quote(stale):
    row = dict(card_id="Replay-0001", year="1975", condition_grade="8", scan_grade="8",
               centering_worst="69", price_ungraded="0.92", price_psa8="500", price_psa10="1000")
    if stale:
        row.update(condition_grade="10", centering_worst="50", scan_grade="10",
                   ai_grade="10", ai_probs=grader.format_probs({10: 1}))
    before = row.copy()
    assert confidence.scan_record(row)
    assert prices.scan_grade(row) == prices.condition_grade(row) == (None if stale else 8)
    assert prices.primary_grade(row) is prices.ai_grade(row) is prices.judged_grade(row) is None
    assert prices.long_shot(row) is prices.grading_gain(row, 25) is None
    assert grader.expected_grading_ev({10: 1}, row) is None
    assert prices.primary_grade(row | {"own_grade": "7"}) == 7
    assert row == before


def test_visible_ceiling_is_kept_for_review_without_promoting_it_to_a_grade():
    row = dict(card_id="Replay-0001", front_file="f.jpg", back_file="b.jpg", dpi="600",
               corners_seen="2", back_corners_seen="2", centering_worst="69", condition_grade="8",
               backing_sites="front top-left|front top-right", backing_review="back bottom-left|back bottom-right",
               feed_edge_ceilings="[]", price_ungraded=".92", price_psa8="500")
    review = app_cards.card_view(row)["grade_review"]
    assert review["ceiling"] == prices.scan_grade(row) == 8
    assert review["ai_paused"] and review["prediction"] is None
    assert prices.primary_grade(row) is prices.judged_grade(row) is None
    assert review["action"] == "rescan" and "2 of 8" in review["advice"]
