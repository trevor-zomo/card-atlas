"""A missing quote does not erase a known alternative printing."""

import pytest

from card_grading import identify, offline, pricedb, prices, sets

BASE = "CHRIS PARKER #148"
RED = "CHRIS PARKER [RED] #148"
LADDER = "|4.25|130|240|75"


def add(folder, *lines, source="Football annual"):
    return sets.add_set(folder, "1995", "Topps Football", list(lines), source, as_of="2024-02-29")


def lookup(folder, title="CHRIS PARKER"):
    row = dict(card_id="one", year="1995", brand="TOPPS FOOTBALL", card_number="148", player=title,
               read_by=identify.BY_HAND, card_code=identify.card_code("1995", "TOPPS FOOTBALL", "148", title))
    prices.price_row(row, folder)
    return row


@pytest.mark.parametrize("other", [BASE, RED])
def test_unpriced_alternative_prevents_implicit_subset_prices(tmp_path, other):
    subset = "CHRIS PARKER [BOYHOOD PHOTO] #148"
    add(tmp_path, subset + LADDER)
    old = lookup(tmp_path)
    assert old["price_ungraded"] == "4.25" and old["price_psa8"] == "75.00"
    assert add(tmp_path, other, subset + LADDER) == (1, 1)
    assert prices.price_issues(tmp_path, [old]) == {"one": prices.STALE_QUOTE}
    generic = lookup(tmp_path)
    assert not generic["price_product"] and not any(generic[k] for k in prices.PRICE_FIELDS)
    card, = offline.guide_export(tmp_path)["sets"][0]["cards"]
    assert "ungraded" not in card and "psa8" not in card
    explicit = lookup(tmp_path, "CHRIS PARKER (BOYHOOD PHOTO)")
    assert explicit["price_ungraded"] == "4.25" and explicit["price_psa8"] == "75.00"


@pytest.mark.parametrize("source", ["Football annual", "Football price guide #47"])
def test_unpriced_parallel_invalidates_an_old_single_printing_receipt(tmp_path, source):
    add(tmp_path, BASE + LADDER, source=source)
    old = lookup(tmp_path)
    raw = old | dict.fromkeys(prices.GRADED_FIELDS.values(), "") | {"price_binding": ""}
    add(tmp_path, BASE + LADDER, RED, source=source)
    for receipt in (old, raw):
        issues = prices.price_issues(tmp_path, [receipt])
        assert prices.unconfirmed_price(prices.checked_quote(receipt, issues))
    if source == "Football annual":
        base = lookup(tmp_path)
        assert "base card" in base["price_note"] and not prices.unconfirmed_price(base)
        assert base["price_ungraded"] == "4.25" and base["price_psa8"] == "75.00"
    else:
        fresh = lookup(tmp_path)
        issues = prices.price_issues(tmp_path, [fresh])
        assert prices.unconfirmed_price(prices.checked_quote(fresh, issues))


def test_repeated_blank_lines_do_not_reinstate_or_duplicate_quotes(tmp_path):
    add(tmp_path, RED + LADDER)
    assert add(tmp_path, RED, RED, BASE + " [RC]", BASE + LADDER, BASE, "OTHER PLAYER #149") == (2, 1)
    guide = prices.load_guide(tmp_path)
    assert [entry["player"] for entry in guide] == ["CHRIS PARKER", "CHRIS PARKER (RED)"]
    assert not any(guide[1][k] for k in prices.PRICE_FIELDS)
    assert lookup(tmp_path, "CHRIS PARKER [RED]")["price_note"] == prices.NOTE_NO_PRICES
    assert sets.fill_prices(tmp_path, [("1995", "Topps Football", [BASE, RED + "|61"], "Sale")]) == 1
    red = lookup(tmp_path, "CHRIS PARKER [RED]")
    assert red["price_ungraded"] == "61.00" and not red["price_psa8"]


def test_unpriced_player_cannot_validate_someone_elses_photo_credit(tmp_path):
    add(tmp_path, "CHRIS PARKER [Photo JACK WHITE] #148" + LADDER, "JACK WHITE #148")
    assert not lookup(tmp_path)["price_product"]


def import_csv(folder, *lines, date="2025-01-01"):
    source = folder / "guide.csv"
    source.write_text("product-name,loose-price,new-price\n" + "\n".join(lines))
    return pricedb.import_pricecharting_csv(folder, source, year="1995", brand="Topps Football",
                                           sport="football", source_label="Local CSV", as_of=date)


def test_unpriced_alternative_in_local_csv_blocks_a_sole_subset_without_counting_as_a_quote(tmp_path):
    import_csv(tmp_path, RED + ",10,140")
    subset = "CHRIS PARKER [IN ACTION] #148"
    result = import_csv(tmp_path, RED + ",,", subset + ",4.25,75", subset + ",,", "OTHER PLAYER #150,,")
    assert (result["checklist_rows"], result["guide_rows"], result["psa8_rows"]) == (2, 1, 1)
    assert not lookup(tmp_path)["price_product"]
    assert not lookup(tmp_path, "CHRIS PARKER [RED]")["price_product"]
    assert lookup(tmp_path, "CHRIS PARKER [IN ACTION]")["price_psa8"] == "75.00"


def test_unpriced_printing_in_an_older_csv_cannot_remove_a_newer_local_quote(tmp_path):
    add(tmp_path, RED + LADDER)
    import_csv(tmp_path, BASE + ",2,18", RED + ",,", date="2023-10-01")
    red = lookup(tmp_path, "CHRIS PARKER [RED]")
    assert red["price_ungraded"] == "4.25" and red["price_psa8"] == "75.00"
    base = lookup(tmp_path)
    assert base["price_ungraded"] == "2.00" and base["price_psa8"] == "18.00"
