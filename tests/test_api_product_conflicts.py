"""A single-product adapter cannot decide between two equally numbered series."""

import pytest

from card_grading import capture, identify, pricedb, prices, sets

TOPPS = {"console-name": "Baseball Cards 1996 Topps", "product-name": "Alex Smith #250",
         "loose-price": 1000, "new-price": 15000}
CHROME = TOPPS | {"console-name": "Baseball Cards 1996 Topps Chrome", "loose-price": 15000, "new-price": 16000}


def card(key="test", brand="TOPPS", **changes):
    return dict(batch="Box", card_id=key, year="1996", player="ALEX SMITH", card_number="250", brand=brand,
                card_code=f"1996-{brand.replace(' ', '')}-250-SMITH", read_by="Mac") | changes


def prepare(library, *rows):
    columns = list(dict.fromkeys(name for row in rows for name in row))
    capture.write_catalogue(library / "cards.csv", columns, list(rows))
    sets.add_set(library, "1996", "Topps", ["Alex Smith #250|10|||150"], "base")


def second_set(library):
    sets.add_set(library, "1996", "Topps Chrome", ["Alex Smith #250|150|||160"], "chrome")


def catalogue(library):
    return capture.read_catalogue(library / "cards.csv")[1]


def held(row):
    assert row["price_note"].startswith(prices.NOTE_PRODUCT) and "Topps Chrome" in row["price_note"]
    assert not any(row.get(k) for k in (*pricedb.PRICE_FIELDS, "price_binding", "price_product", "price_dearest"))


def test_cli_adapter_cannot_restore_the_quote_revoked_by_a_second_series(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, card())
    assert prices.price_library(tmp_path) == (1, 1)
    source = tmp_path / "second.csv"
    source.write_text("console-name,product-name,loose-price,new-price\n"
                      "Baseball Cards 1996 Topps Chrome,Alex Smith #250,150,160\n")
    args = ["--library", str(tmp_path)]
    prices.main([*args, "--import_csv", str(source)])
    held(catalogue(tmp_path)[0])
    before = pricedb.all_lines(tmp_path)
    calls = []
    monkeypatch.setattr(pricedb, "fetch_product", lambda query, _: calls.append(query) or TOPPS)
    prices.main([*args, "--api", "--token", "fixture"])
    assert not calls and "0 matched with prices" in capsys.readouterr().out
    held(catalogue(tmp_path)[0])
    assert pricedb.all_lines(tmp_path) == before


def test_existing_complete_automatic_quote_is_withdrawn_before_missing_price_filter(tmp_path):
    prepare(tmp_path, card())
    assert prices.price_library(tmp_path) == (1, 1)
    row, = catalogue(tmp_path)
    assert row["price_psa8"] == "150.00"
    second_set(tmp_path)
    assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: pytest.fail("disputed")) == (0, 0)
    held(catalogue(tmp_path)[0])


def test_explicit_base_and_chrome_do_not_resolve_a_different_copy(tmp_path):
    prepare(tmp_path, card(), card("base", read_by=identify.BY_HAND), card("chrome", "TOPPS CHROME"),
            card("manual", price_product=prices.BY_HAND, price_psa8="123.00"))
    second_set(tmp_path)

    def local(query, _):
        return CHROME if "Chrome" in query else TOPPS

    assert pricedb.sync_from_api(tmp_path, token="fixture", redo=True, fetch=local, pause=0) == (2, 2)
    disputed, base, chrome, manual = catalogue(tmp_path)
    held(disputed)
    assert (base["price_ungraded"], base["price_psa8"]) == ("10.00", "150.00")
    assert (chrome["price_ungraded"], chrome["price_psa8"]) == ("150.00", "160.00")
    assert manual["price_product"] == prices.BY_HAND and manual["price_psa8"] == "123.00"


@pytest.mark.parametrize("when", ["request", "publication"])
def test_a_new_series_during_an_adapter_refresh_cannot_gain_credit(tmp_path, when):
    prepare(tmp_path, card())

    def local(*_):
        if when == "request":
            second_set(tmp_path)
        return TOPPS

    def progress(_):
        if when == "publication":
            second_set(tmp_path)

    looked_up, found = pricedb.sync_from_api(tmp_path, token="fixture", fetch=local, say=progress)
    assert (looked_up, found) == (1, int(when == "publication"))
    held(catalogue(tmp_path)[0])
    if when == "request":
        assert not any(row["source"] == "PriceCharting API" for row in pricedb.all_lines(tmp_path)[1])


@pytest.mark.parametrize("changes", [
    {"product-name": "Alex Smith #431"}, {"product-name": "Sam Smith #250"}, CHROME,
    {"console-name": "Basketball Cards 1996 Topps"}, {"product-name": "Alex Smith #250 [GOLD]"},
])
def test_unambiguous_card_still_requires_the_matching_product(tmp_path, changes):
    prepare(tmp_path, card())
    assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: TOPPS | changes) == (1, 0)
    assert not catalogue(tmp_path)[0].get("price_product")
    assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: TOPPS) == (1, 1)
    assert catalogue(tmp_path)[0]["price_psa8"] == "150.00"


@pytest.mark.usefixtures("csv_mirror")
def test_a_second_series_in_the_guide_alone_also_stops_queries(tmp_path):
    prepare(tmp_path, card())
    (tmp_path / pricedb.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,source,as_of\n"
        "1996,Topps,250,ALEX SMITH,10,base,2026-10-01\n"
        "1996,Topps Chrome,250,ALEX SMITH,150,chrome,2026-10-01\n")
    assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: pytest.fail("disputed")) == (0, 0)
    held(catalogue(tmp_path)[0])
