"""Catalogue gains require a verified identity match and a selected, supported grade."""

import csv
import io
from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, app_cards, grader, prices, scan_backing, specimens


def sample(cid, **changes):
    row = dict(card_id=cid, batch="Box", year="1975", brand="TOPPS", card_number=cid, player="TEST PLAYER",
               card_code=f"1975-TOPPS-{cid}-PLAYER", scanned_at="2025-01-01", status="ok", dpi="600",
               front_file=f"images/{cid}_front.jpg", back_file=f"images/{cid}_back.jpg", centering_worst="55",
               condition_grade="9", feed_edge_ceilings="[]", corners_seen="4", back_corners_seen="4",
               measured_sites="|".join(s + " corner" for s in sorted(scan_backing.SITES)),
               own_grade="8", price_ungraded="10.00", price_psa8="150.00", triage="submit",
               price_product=f"price guide: TEST PLAYER #{cid}")
    return row | changes


def saved(folder, rows):
    (folder / "images").mkdir()
    for i, row in enumerate(rows):
        for side, value in (("front", 55), ("back", 190)):
            Image.new("RGB", (96, 124), (10 + i * 17, value, 30)).save(folder / row[side + "_file"])
        row[scan_backing.MEASURE_MEDIA] = grader.measurement_key(folder, row)
    app.write_catalogue(folder, list(dict.fromkeys(k for r in rows for k in r)), rows)
    app.save_settings(folder, {"auto": False, "notify": False})
    return closing(app.CardApp(folder, "", ""))


def exported(api):
    return list(csv.DictReader(io.StringIO(api.submission_csv().decode())))


@pytest.mark.parametrize("change", [
    {"feed_edge_ceilings": value} for value in ("", "bad", "[7,5]", "[9,7]", "null")
] + [{"measured_sites": "front top-left corner"}, {"own_grade": ""}, {"own_grade": "", "price_psa8": "",
        "price_psa7": "125.00"}, {"centering_inferred": "left"}, {"centering_cropped": "top"}])
def test_one_ineligible_copy_costs_only_its_fee_in_a_mixed_queue(tmp_path, change):
    with saved(tmp_path, [sample("1"), sample("2", **change)]) as api:
        state = api.state()
        good, held = state["cards"]
        assert good["submission_eligible"] and not held["submission_eligible"]
        assert good["grading_gain"] == "115.00" and not held["grading_gain"] and not held["worth_grading"]
        assert held["review_summary"]["recommendation"] != "Consider grading"
        assert held["review_summary"]["comparison"]["gain"] is None
        assert state["submission"] == {"cards": 2, "fees": "50.00", "raw_value": "20.00",
                                       "graded_value": "160.00", "net": "90.00"}
        first, other = exported(api)
        assert first["judged_basis"] == "Owner grade" and first["est_net_gain"] == "115.00"
        assert other["submission_note"] and not any(other[k] for k in (
            "judged_basis", "judged_price", "judged_grade", "est_net_gain"))
        if change.get("own_grade") == "":
            assert other["scan_grade"] == "9" and held["scan_grade"] == "9"
            assert any(r["price"] for r in held["ladder"][1:])


@pytest.mark.parametrize("extra", ["", "Two possible printings. "])
def test_number_only_price_cannot_fund_a_different_player_or_release_a_feeder_hold(tmp_path, extra):
    unknown = sample("1", year="1981", brand="FLEER", player="DAVE FROST", card_number="574", card_code="")
    match = prices.guide_prices(unknown, [{"year": "1981", "brand": "FLEER", "card_number": "574",
                                          "player": "RICKEY HENDERSON", "price_ungraded": "10",
                                          "price_psa8": "150", "source": "test", "as_of": ""}])
    assert match["price_note"] == prices.NOTE_BY_NUMBER
    unknown.update(match)
    unknown["price_note"] = extra + unknown["price_note"]
    with saved(tmp_path, [unknown]) as api:
        state = api.state()
        card, = state["cards"]
        row, = exported(api)
        assert card["price_unconfirmed"] and not card["submission_eligible"] and card["own_grade"] == "8"
        assert not any(card[k] for k in ("price_ungraded", "price_psa8", "grading_gain", "worth", "worth_grading"))
        assert not any(r["price"] for r in card["ladder"]) and "HENDERSON" in card["price_product"]
        assert state["totals"]["value"] == "0.00" and state["submission"]["net"] == "-25.00"
        assert row["submission_note"] and not any(row[k] for k in ("price_ungraded", "judged_grade", "est_net_gain"))
        stored, = app.read_catalogue(tmp_path)[1]
        assert stored["price_psa8"] == "150.00" and stored["player"] == "DAVE FROST"
        assert specimens._handling_reason(stored | {"triage": ""}, api.settings())
        assert app_cards.worth(stored | {"value": "4.50"}) == 4.5
        api.update_card("1", {"price_ungraded": "5", "price_psa8": "80"})
        assert exported(api)[0]["est_net_gain"] == "50.00"
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert not api.state()["cards"][0]["price_unconfirmed"]
        assert api.state()["submission"]["net"] == "50.00"


def test_high_quote_above_the_measured_limit_is_never_a_long_shot():
    row = sample("1", own_grade="9", price_psa9="35", price_psa10="500")
    result = app_cards.card_view(row)
    assert result["submission_eligible"] and result["grading_gain"] == "0.00"
    assert not result["long_shot"] and not result["long_gain"] and not prices.long_shot(row)
    rung = result["ladder"][-1]
    assert rung["ruled_out"] and rung["price"] == "500.00" and not rung["net"]
    assert app_cards.card_view(row | {"condition_grade": "10"})["long_gain"] == "465.00"


def test_a_valuable_guide_scenario_still_protects_against_feeder_handling():
    row = sample("1", triage="", own_grade="", price_ungraded="1", price_psa9="", price_psa8="150")
    assert not app_cards.card_view(row)["grading_gain"]
    assert specimens._handling_reason(row, app.DEFAULT_SETTINGS)
