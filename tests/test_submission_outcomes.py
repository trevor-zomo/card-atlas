"""Only supported price outcomes can count toward a purchase or a grading submission."""

from contextlib import closing

import pytest

from card_grading import app, grader, prices
from test_grading_center import act, inspect, item
from test_submission_evidence import exported, sample, saved


def estimate(library, tail, *, limit="10", price10=""):
    row = sample("1", condition_grade=limit, own_grade="", price_product=prices.BY_HAND,
                 price_psa9="5000", price_psa10=price10)
    with saved(library, [row]):
        columns, (record,) = app.read_catalogue(library)
        grader.apply_grade_to_row(record, {"grade": 8, "expected_grade": 8 + 2 * tail, "model": "frozen",
                                           "probs": {8: 1 - tail, 10: tail}}, media=grader.pair_digest(library, record))
        app.write_catalogue(library, [*columns, *grader.AI_GRADE_COLUMNS], [record])
    return closing(app.CardApp(library, "", ""))


def held(api, capsys, message):
    state = api.state()
    view, = state["cards"]
    assert view["ai_grade"] == "8" and view["ai_ev"]
    assert not any(view[k] for k in ("grading_gain", "worth_grading", "long_shot", "long_gain", "submission_eligible"))
    assert "worth grading" not in view["set_aside"]
    assert message in view["grading_note"]
    assert state["submission"]["net"] == "-25.00"
    quote = view["review_summary"]["comparison"]
    assert quote["price"] == 15000 and quote["gain"] is None and quote["net"] is None
    rung = next(r for r in view["ladder"] if r["grade"] == "8")
    assert rung["price"] == "150.00" and not rung["mark"]
    result, = exported(api)
    assert message in result["submission_note"]
    assert not any(result[k] for k in ("judged_price", "judged_grade", "est_net_gain", "judged_basis"))
    stored = app.read_catalogue(api.library)[1][0]
    assert prices.grading_gain(stored, 25) is None and prices.long_shot_gain(stored, 25) is None
    prices.main(["--library", str(api.library)])
    assert "+$" not in capsys.readouterr().out


@pytest.mark.parametrize("tail", [.0005, .00001, 1e-20])
def test_direct_queue_cannot_spend_an_unquoted_outcome(tmp_path, capsys, tail):
    with estimate(tmp_path, tail) as api:
        held(api, capsys, "unquoted")
        api.update_card("1", {"own_grade": "8"})
        assert exported(api)[0]["est_net_gain"] == "115.00"
        assert exported(api)[0]["judged_basis"] == "Owner grade"
        api.update_card("1", {"own_grade": ""})
        held(api, capsys, "unquoted")
        api.update_card("1", {"price_psa10": "200"})
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert api.state()["cards"][0]["ai_ev"]["fully_quoted"]
        assert api.state()["submission"]["net"] == "115.00"
        assert exported(api)[0]["judged_basis"] == "AI estimate"


def test_even_a_quoted_outcome_cannot_exceed_the_measurement_limit(tmp_path, capsys):
    with estimate(tmp_path, .0005, limit="9", price10="500") as api:
        held(api, capsys, "above the measured limit")
        assert api.state()["cards"][0]["ai_ev"]["above_limit"]


@pytest.mark.parametrize("condition", ["9", "10"])
def test_planner_uses_complete_site_evidence_without_sending_it_to_the_client(tmp_path, condition):
    with saved(tmp_path, [sample("58", condition_grade=condition, triage="")]) as api:
        view = api.state()["cards"][0]
        assert view["submission_eligible"] and "measured_sites" not in view and "feed_edge_ceilings" not in view
        checks = inspect(api, act(api), "58")
        assert item(checks, "58")["group"] == "ready"
        costs = act(api, checks, "costs", budget=3000, shipping=0, insurance=0)
        draft = act(api, costs, "propose", card_ids=["58"])
        act(api, draft, "queue", card_ids=["58"], confirmed=True)
        assert exported(api)[0]["est_net_gain"] == "115.00"


@pytest.mark.parametrize("change", [{"feed_edge_ceilings": ""}, {"measured_sites": "front top-left corner"},
                                    {"back_corners_seen": "3"}, {"protection": "manual"}])
def test_private_measurement_gaps_still_block_an_owner_submission(tmp_path, change):
    with saved(tmp_path, [sample("58", condition_grade="10", triage="", **change)]) as api:
        assert not api.state()["cards"][0]["submission_eligible"]
        checks = inspect(api, act(api), "58")
        assert item(checks, "58")["group"] != "ready"
        assert not checks["plan"]["proposed"]


def test_image_free_manual_comparison_never_claims_scanned_centering(tmp_path, capsys):
    row = dict(card_id="hand", batch="Box", own_grade="8", price_ungraded="10", price_psa9="250",
               price_product=prices.BY_HAND, price_psa8="")
    app.write_catalogue(tmp_path, list(row), [row])
    prices.main(["--library", str(tmp_path)])
    assert "+$" not in capsys.readouterr().out
    row["price_psa8"] = "20"
    app.write_catalogue(tmp_path, list(row), [row])
    prices.main(["--library", str(tmp_path)])
    report = capsys.readouterr().out
    assert "Hypothetical" in report and "+$215" in report
    assert "centring" not in report and "centering" not in report and "scan" not in report
