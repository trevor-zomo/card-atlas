"""Conflicting corner counts and locations must be explained the same way on every surface."""

from card_grading import app_cards, grader, prices


def test_a_full_count_cannot_hide_missing_corner_locations():
    row = dict(card_id="A-1", front_file="f.jpg", back_file="b.jpg", dpi="600", feed_edge_ceilings="[]",
               corners_seen="4", back_corners_seen="4", measured_sites="front top-left corner",
               centering_worst="51", condition_grade="8", price_ungraded="1", price_psa8="500")
    view = app_cards.card_view(row)
    review = view["grade_review"]
    assert review["ai_paused"] and not grader.batch_eligible(row)
    assert review["action"] == "measure" and review["level"] == "low"
    assert "disagree" in review["advice"] and review["advice"] == review["explanation"]["support"]
    assert review["ceiling"] == 8 and not view["grading_gain"]
    assert prices.condition_grade(row | {"condition_grade": "10"}) is None
