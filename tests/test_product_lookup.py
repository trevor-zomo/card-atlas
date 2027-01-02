"""Product review compares a number across series in the same year."""

from card_grading import identify, pricedb, prices, sets

CARD = dict(year="1996", brand="TOPPS BASKETBALL", card_number="138", player="ALEX SMITH", read_by="Mac")


def test_product_warning_queries_only_the_requested_year_and_number(tmp_path, monkeypatch):
    sets.add_sets(tmp_path, [
        ("1995", "Topps Basketball", ["Alex Smith #138"], "earlier"),
        ("1996", "Topps Basketball", ["Alex Smith #138", "Alex Smith #0138"], "base"),
        ("1996", "Topps Chrome Basketball", ["Alex Smith #138"], "other series"),
        ("1996", "Topps Football", ["Alex Smith #138"], "other sport"),
    ])
    with pricedb.SqliteChecklist(tmp_path) as checklist:
        query = checklist._query
        fetched = []

        def record(sql, parameters):
            rows = query(sql, parameters)
            fetched.append({(r["year"], r["card_number"], r["brand"]) for r in rows})
            return rows

        monkeypatch.setattr(checklist, "_query", record)
        warning = sets.product_warning(CARD, checklist)
        assert warning.startswith(prices.NOTE_PRODUCT) and "Chrome" in warning and "Football" not in warning
        assert set().union(*fetched) == {("1996", "138", brand) for brand in
                                       ("TOPPS BASKETBALL", "TOPPS CHROME BASKETBALL", "TOPPS FOOTBALL")}
        fetched.clear()
        assert sets.product_warning(CARD, checklist) == warning
        assert not fetched
        assert not sets.product_warning(CARD | {"year": "1995"}, checklist)
        assert not sets.product_warning(CARD | {"card_number": "0138"}, checklist)
        assert not sets.product_warning(CARD | {"year": "1994"}, checklist)
        fetched.clear()
        assert not sets.product_warning(CARD | {"year": "1994"}, checklist)
        assert not fetched
        # Other consumers still need every year. Warming either path must not narrow the other.
        all_years = checklist.numbered["138"]
        assert len(all_years) == 4 and {r["year"] for r in all_years} == {"1995", "1996"}
        assert sets.product_warning(CARD, checklist) == warning


def test_price_only_rival_still_blocks_an_automatic_quote(tmp_path, csv_mirror):
    sets.add_set(tmp_path, "1996", "Topps Basketball", ["Alex Smith #138|3"], "base")
    (tmp_path / prices.GUIDE_FILE).write_text(
        "year,brand,card_number,player,price_ungraded,source,as_of\n"
        "1996,Topps Basketball,138,ALEX SMITH,3,base,2026-10-01\n"
        "1996,Topps Chrome Basketball,138,ALEX SMITH,50,other,2026-10-01\n")
    with pricedb.SqliteChecklist(tmp_path) as checklist:
        assert len(checklist.numbered["138"]) == 1
        assert "Chrome" in sets.product_warning(CARD, checklist)
    row = CARD | {"card_code": identify.card_code("1996", "TOPPS BASKETBALL", "138", "ALEX SMITH")}
    prices.price_row(row, tmp_path)
    assert not row["price_ungraded"] and not row["price_product"]
    row["read_by"] = identify.BY_HAND
    prices.price_row(row, tmp_path)
    assert row["price_ungraded"] == "3.00"
