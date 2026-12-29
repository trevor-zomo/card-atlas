"""A new series in the price database can invalidate an automatic quote on an existing card."""

import pytest

from card_grading import identify, pricedb, prices
from test_api_product_conflicts import CHROME, card, catalogue, held, prepare


def source(library, player="Alex Smith", number="250"):
    path = library / "second.csv"
    path.write_text("console-name,product-name,loose-price,new-price\n"
                    f"Baseball Cards 1996 Topps Chrome,{player} #{number},150,160\n")
    return path


@pytest.mark.parametrize("exit_path", ["stats", "missing_token", "interrupted"])
def test_import_with_no_later_price_refresh_retires_only_the_disputed_automatic_quote(tmp_path, monkeypatch, exit_path):
    prepare(tmp_path, card(), card("selected", read_by=identify.BY_HAND),
            card("manual", price_product=prices.BY_HAND, price_psa8="123.00"))
    assert prices.price_library(tmp_path) == (1, 1)
    before = catalogue(tmp_path)
    assert before[0]["price_psa8"] == before[1]["price_psa8"] == "150.00"
    second = source(tmp_path)
    args = ["--library", str(tmp_path), "--import_csv", str(second)]
    if exit_path == "stats":
        prices.main([*args, "--db_stats"])
    elif exit_path == "missing_token":
        monkeypatch.delenv(pricedb.TOKEN_VARIABLE, raising=False)
        monkeypatch.setattr(pricedb, "fetch_product", lambda *_: pytest.fail("no requests"))
        with pytest.raises(SystemExit, match="token"):
            prices.main([*args, "--api"])
    else:
        def interrupted(_):
            raise RuntimeError("stopped after import")

        with pytest.raises(RuntimeError, match="stopped after import"):
            pricedb.import_pricecharting_csv(tmp_path, second, say=interrupted)
    after = catalogue(tmp_path)
    held(after[0])
    assert after[0]["card_code"] == before[0]["card_code"]
    assert after[1:] == before[1:]


@pytest.mark.parametrize("player,number", [("Sam Smith", "250"), ("Alex Smith", "251"), ("Alex Smith", "0250")])
def test_other_names_and_numbers_do_not_invalidate_the_existing_product(tmp_path, player, number):
    prepare(tmp_path, card())
    assert prices.price_library(tmp_path) == (1, 1)
    before = catalogue(tmp_path)
    pricedb.import_pricecharting_csv(tmp_path, source(tmp_path, player, number))
    assert catalogue(tmp_path) == before


def test_newly_cached_chrome_also_disputes_an_already_priced_bare_maker(tmp_path):
    prepare(tmp_path, card(), card("chrome", "TOPPS CHROME", read_by=identify.BY_HAND))
    assert prices.price_library(tmp_path) == (2, 1)
    assert catalogue(tmp_path)[0]["price_psa8"] == "150.00"
    assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: CHROME) == (1, 1)
    base, chrome = catalogue(tmp_path)
    held(base)
    assert chrome["price_psa8"] == "160.00" and chrome["price_ungraded"] == "150.00"
