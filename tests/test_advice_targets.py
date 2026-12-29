"""A price at one grade and a model-weighted recommendation have different evidence requirements."""

import sys

import pytest

from card_grading import app, app_cards, grader, prices, sets
from test_price_evidence_contract import EXACT
from test_submission_evidence import exported, sample, saved


def model_card(lower="0.10", **fields):
    row = sample("3", condition_grade="10", own_grade="", price_product=prices.BY_HAND,
                 price_psa7=lower, price_psa9="500.00")
    row.update(fields)
    return row


def apply_prediction(api):
    columns, (stored,) = app.read_catalogue(api.library)
    result = {"grade": 8, "expected_grade": 7.51, "probs": {7: .49, 8: .51}, "model": "fixed"}
    grader.apply_grade_to_row(stored, result, media=grader.pair_digest(api.library, stored))
    app.write_catalogue(api.library, [*columns, *grader.AI_GRADE_COLUMNS], [stored])
    return app.read_catalogue(api.library)[1][0]


@pytest.mark.parametrize("lower,personal,net,meets", [
    ("0.10", "", 41.55, False), ("17.33", "", 49.99, False), ("17.34", "", 50, True),
    ("20.00", "", 51.30, True), ("20.00", "12.50", 48.80, False), ("20.00", "74", -12.70, False),
])
def test_grade_specific_gain_cannot_override_the_estimate(tmp_path, lower, personal, net, meets):
    with saved(tmp_path, [model_card(lower, value=personal)]) as api:
        row = apply_prediction(api)
        state = api.state()
        view, = state["cards"]
        assert view["submission_eligible"] and view["judged_grade"] == "8"
        assert view["grading_gain"] == exported(api)[0]["est_net_gain"] == "115.00"
        assert state["submission"]["net"] == "115.00"
        assert view["ai_ev"]["fully_quoted"] and view["ai_ev"]["expected_net"] == net
        assert (view["review_summary"]["recommendation"] == "Consider grading") == meets
        assert view["worth_grading"] == meets and not view["long_shot"]
        assert ("worth grading" in view["set_aside"]) == meets
        assert ("worth grading" in " ".join(prices.set_aside_reasons(row))) == meets
        assert "sells for about" in view["set_aside"]
        assert app.read_catalogue(api.library)[1] == [row]


def test_owner_choice_is_separate_from_a_low_model_average(tmp_path):
    with saved(tmp_path, [model_card()]) as api:
        stored = apply_prediction(api)
        current = app_cards.card_view(stored | {"own_grade": "8"})
        assert current["worth_grading"] and current["grading_gain"] == "115.00"
        assert current["review_summary"]["source"] == "owner"
        assert "worth grading" in current["set_aside"]


def test_manual_queue_without_any_images_is_a_comparison_only():
    view = app_cards.card_view(EXACT)
    assert view["grading_gain"] == "115.00"
    assert not view["worth_grading"] and not view["long_shot"] and "worth grading" not in view["set_aside"]
    assert not any("worth grading" in s for s in prices.set_aside_reasons(EXACT))


def test_cli_keeps_selected_grade_separate_from_an_average_below_target(tmp_path, monkeypatch, capsys):
    with saved(tmp_path, [model_card()]) as api:
        apply_prediction(api)
        sets.add_set(tmp_path, "1975", "Topps", ["TEST PLAYER #3|10|||150"], "local")
        monkeypatch.setattr(sys, "argv", ["card-grading-prices", "--library", str(tmp_path), "--min_gain", "50"])
        prices.main()
        text = capsys.readouterr().out
        assert "PSA 8 $150" in text and "+$115" in text
        assert "average" in text.lower() and "$41.55" in text and "below" in text.lower()
