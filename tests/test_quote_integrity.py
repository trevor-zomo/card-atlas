"""A price is attached to one title, printing, set, and consistent set of amounts."""

from contextlib import closing
from decimal import Decimal

import pytest

from card_grading import app, app_cards, app_settings, grading_center, identify, pricedb, prices
from test_submission_evidence import exported, sample, saved


def named(title="ALEX SMITH", **extra):
    return sample("7", player=title, card_code=identify.card_code("1975", "TOPPS", "7", title),
                  price_product=f"price guide: {title} #7") | extra


def line(title="ALEX SMITH", raw="10", grade="150"):
    return dict(year="1975", brand="TOPPS", card_number="7", player=title, price_ungraded=raw,
                price_psa8=grade, source="Local list", as_of="")


def applied(row, *listings):
    return row | prices.guide_prices(row, list(listings))


@pytest.mark.parametrize("row,guide", [
    (named(), [line("ALEX SMITH (PORTRAIT)"), line("ALEX SMITH (BATTING)", "150", "160")]),
    (named("SMITH"), [line(), line("JON SMITH", "150", "160")]),
    (named("SMITH"), [line()]),
    (named("", card_code="1975-TOPPS-7-SMITH"), [line()]),
    (named(card_code="", read_front="ALEX SMITH", read_back="ALEX SMITH", read_number="7",
           read_source="reader", read_by="local"), [line()]),
    (named(), [line(), line(raw="50")]),
])
def test_saved_comparison_cannot_propose_a_printing_or_fund_a_submission(tmp_path, row, guide):
    original = applied(row, *guide)
    assert original["price_product"] and original["price_psa8"]
    with saved(tmp_path, [original]) as api:
        for _ in range(2):
            state = api.state()
            card, = state["cards"]
            assert card["price_unconfirmed"] and not card["submission_eligible"]
            assert not any(card[k] for k in ("worth_grading", "price_psa8", "judged_grade", "grading_gain", "worth"))
            assert card["review_summary"]["recommendation"] == "Check identity"
            assert state["submission"]["net"] == "-25.00"
            item, = exported(api)
            assert item["submission_note"] and not item["est_net_gain"]
            draft = grading_center.update(api, dict(action="open", library_key=state["home"]["source"]["key"]))
            assert not draft["plan"]["proposed"] and draft["items"][0]["gain"] is None
            assert app.read_catalogue(tmp_path)[1][0]["price_psa8"] == original["price_psa8"]
    with closing(app.CardApp(tmp_path, "", "")) as reopened:
        assert reopened.state()["submission"]["net"] == "-25.00"


@pytest.mark.parametrize("title,expected", [
    ("ALEX SMITH (BATTING)", "-15.00"), ("ALEX SMITH (PORTRAIT)", "115.00"), ("ALEX SMITH", "5.00"),
])
def test_exact_base_and_explicit_printings_keep_only_their_own_ladder(tmp_path, title, expected):
    row = applied(named(title), line("ALEX SMITH (PORTRAIT)"), line("ALEX SMITH (BATTING)", "150", "160"),
                  line(raw="70", grade="100"))
    assert not prices.unconfirmed_price(row) and len(row["price_binding"]) == 64
    with saved(tmp_path, [row]) as api:
        assert api.state()["submission"]["net"] == expected
        assert exported(api)[0]["est_net_gain"] == expected
        api.update_card("7", {"price_psa8": "125"})
        changed, = app.read_catalogue(tmp_path)[1]
        assert changed["price_product"] == prices.BY_HAND and not changed["price_binding"]
        assert changed["price_psa8"] == "125.00" and not changed["price_ungraded"]


@pytest.mark.parametrize("edits", [
    {"player": "JON SMITH"}, {"brand": "TOPPS MINI"}, {"card_number": "8"}, {"year": "1974"},
    {"card_code": ""}, {"price_psa8": "500"}, {"price_ungraded": "1"}, {"price_product": prices.BY_HAND},
    {"price_product": "price guide: OTHER PLAYER #4"}, {"price_product": ""}, {"price_note": "stale"},
])
def test_changed_product_identity_or_amounts_require_a_fresh_automatic_quote(edits):
    row = applied(named(), line())
    assert prices.submission_quote(row) == (8, 150)
    stale = row | edits
    assert prices.unconfirmed_price(stale)
    assert prices.submission_quote(stale) is None
    assert app_cards.submission([stale], 25)["net"] == "-25.00"


def test_legacy_quote_requires_exact_title_number_and_code():
    old = named(price_product="price guide: ALEX SMITH #7 (list, 2026-01-01)")
    assert prices.submission_quote(old) == (8, 150)
    for entry in ("OTHER #7", "ALEX SMITH #70", "ALEX SMITH (GOLD) #7", "JON SMITH #7", "ALEX SMITH #7x"):
        assert prices.submission_quote(old | {"price_product": "price guide: " + entry}) is None
    assert prices.submission_quote(old | {"year": "1974"}) is None
    assert prices.submission_quote(old | {"card_code": ""}) is None


def test_legacy_scan_with_empty_image_paths_still_has_measurement_limits():
    residual = named(front_file="", back_file="", measured_sites="", scan_grade="6", condition_grade="6",
                     corners_seen="2", back_corners_seen="2", price_product=prices.BY_HAND)
    assert prices.judged_grade(residual) is None
    assert app_cards.submission([named(), residual], 25)["net"] == "90.00"
    manual = {k: residual[k] for k in ("card_id", "price_product", "price_ungraded", "price_psa8",
                                       "own_grade", "front_file", "back_file", "triage")}
    assert app_cards.submission([manual], 25)["net"] == "115.00"


@pytest.mark.parametrize("raw,graded", [("$10.00", "$150.00"), ("10,00", "150,00")])
def test_clients_and_csv_get_numeric_legacy_amounts_without_editing_records(tmp_path, raw, graded):
    with saved(tmp_path, [sample("7", price_ungraded=raw, price_psa8=graded, own_grade="08")]) as api:
        card, = api.state()["cards"]
        assert (card["price_ungraded"], card["price_psa8"], card["own_grade"]) == ("10.00", "150.00", "8")
        assert card["grading_gain"] == "115.00" and exported(api)[0]["price_ungraded"] == "10.00"
        row, = app.read_catalogue(tmp_path)[1]
        assert (row["price_ungraded"], row["price_psa8"], row["own_grade"]) == (raw, graded, "08")


def test_money_settings_round_each_fee_once_before_queue_and_export(tmp_path):
    with saved(tmp_path, [sample("1"), sample("2")]) as api:
        settings = app_settings.save_settings(tmp_path, {"fee": 25.005})
        assert settings["fee"] == app_settings.load_settings(tmp_path)["fee"] == 25.01
        state = api.state()
        assert state["submission"]["fees"] == "50.02" and state["submission"]["net"] == "229.98"
        rows = exported(api)
        assert sum(Decimal(r["est_net_gain"]) for r in rows) == Decimal("229.98")
        with pytest.raises(app.ApiError):
            app_settings.save_settings(tmp_path, {"fee": 999999999.999})


def test_existing_price_adapter_cannot_mix_players_printings_or_copy_specific_quotes(tmp_path):
    rows = [named(), named("JON SMITH"), named("ALEX SMITH (GOLD)"), named()]
    for index, row in enumerate(rows):
        row.update(card_id=f"row-{index}", price_product="", price_ungraded=str(15 + index), price_psa8="")
    app.write_catalogue(tmp_path, [], rows)
    (tmp_path / pricedb.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,price_psa8,source,as_of\n"
        "1975,TOPPS,7,JON SMITH,30,45,List,2025-01-01\n")
    product = {"console-name": "Baseball Cards 1975 Topps", "product-name": "Alex Smith #7", "new-price": 15000}
    # The template initially points all four rows at the very same images.
    # Separate the physical copies before asking which printings match.
    assert pricedb.sync_from_api(tmp_path, token="fixture", pause=0,
                                 fetch=lambda *_: pytest.fail("shared pair")) == (0, 0)
    for row in rows:
        for side in ("front", "back"):
            row[side + "_file"] = f"images/{row['card_id']}_{side}.jpg"
    app.write_catalogue(tmp_path, [], rows)
    assert pricedb.sync_from_api(tmp_path, token="fixture", pause=0, fetch=lambda *_: product) == (1, 1)
    first, other, parallel, last = app.read_catalogue(tmp_path)[1]
    for matched in (first, last):
        assert not prices.unconfirmed_price(matched) and matched["price_psa8"] == "150.00"
        assert not matched["price_ungraded"]
    for untouched in (other, parallel):
        assert not untouched["price_product"] and not untouched["price_psa8"]
    entries = {pricedb.guide_label(row)[0][0]: row for row in pricedb.all_lines(tmp_path)[1]}
    assert entries["JON"]["price_ungraded"] == "30" and entries["ALEX"]["price_psa8"] == "150.00"
