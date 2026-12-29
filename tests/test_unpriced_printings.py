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


@pytest.mark.parametrize("csv_priced", [False, True])
@pytest.mark.parametrize("priced_first", [False, True])
def test_unpriced_parallel_in_a_separate_source_blocks_sole_subset(tmp_path, csv_priced, priced_first):
    subset = "CHRIS PARKER [BOYHOOD PHOTO] #148"

    def load(quoted):
        if quoted == csv_priced:
            result = import_csv(tmp_path, subset + ",4.25,75" if quoted else RED + ",,")
            assert result["checklist_rows"] == 1
            assert result["guide_rows"] == result["psa8_rows"] == int(quoted)
        else:
            assert add(tmp_path, subset + LADDER if quoted else RED) == (1, int(quoted))

    load(priced_first)
    original = lookup(tmp_path)
    assert original["price_psa8"] == ("75.00" if priced_first else "")
    for summary in (pricedb.stats(tmp_path), *pricedb.set_breakdown(tmp_path)):
        assert summary["guide_rows"] == summary["psa8_rows"] == int(priced_first)
    load(not priced_first)
    if priced_first:
        assert prices.price_issues(tmp_path, [original]) == {"one": prices.STALE_QUOTE}
    assert not lookup(tmp_path)["price_product"]
    assert not lookup(tmp_path, "CHRIS PARKER [RED]")["price_product"]
    explicit = lookup(tmp_path, "CHRIS PARKER [BOYHOOD PHOTO]")
    assert explicit["price_ungraded"] == "4.25" and explicit["price_psa8"] == "75.00"
    card, = offline.guide_export(tmp_path)["sets"][0]["cards"]
    assert card == {"number": "148", "player": "CHRIS PARKER"}
    for summary in (pricedb.stats(tmp_path), *pricedb.set_breakdown(tmp_path)):
        assert summary["guide_rows"] == summary["psa8_rows"] == 1


def test_unpriced_caption_cannot_erase_a_priced_base_or_validate_a_photo_credit(tmp_path):
    add(tmp_path, BASE + LADDER)
    import_csv(tmp_path, "CHRIS PARKER [BOYHOOD PHOTO] #148,,")
    base = lookup(tmp_path)
    assert base["price_psa8"] == "75.00" and "base card" in base["price_note"]
    assert not lookup(tmp_path, "CHRIS PARKER [BOYHOOD PHOTO]")["price_product"]
    add(tmp_path, "CHRIS PARKER [PHOTO JACK WHITE] #148" + LADDER)
    import_csv(tmp_path, "JACK WHITE [BLUE] #148,,")
    assert not lookup(tmp_path)["price_product"]


@pytest.mark.parametrize("blank_in_set", [False, True])
@pytest.mark.parametrize("blank_first", [False, True])
def test_newest_exact_blank_withdraws_a_price_and_its_coverage(tmp_path, blank_in_set, blank_first):
    def load(blank):
        if blank == blank_in_set:
            add(tmp_path, RED if blank else RED + LADDER)
        else:
            import_csv(tmp_path, RED + ",," if blank else RED + ",4.25,75",
                       date="2025-01-01" if blank else "2023-01-01")
    load(blank_first)
    load(not blank_first)
    assert not lookup(tmp_path, "CHRIS PARKER [RED]")["price_product"]
    for summary in (pricedb.stats(tmp_path), *pricedb.set_breakdown(tmp_path)):
        assert summary["guide_rows"] == summary["psa8_rows"] == 0


@pytest.mark.parametrize("amount", ["$0,00", "0.003", "-0"])
def test_zero_is_not_a_new_quote_and_cannot_revive_an_old_grade(tmp_path, amount):
    add(tmp_path, RED + LADDER)
    assert add(tmp_path, RED + "|" + amount) == (1, 0)
    assert not lookup(tmp_path, "CHRIS PARKER [RED]")["price_product"]
    assert pricedb.stats(tmp_path)["guide_rows"] == 0
    assert sets.fill_prices(tmp_path, [("1995", "Topps Football", [RED + "|$1,25"], "Sale")]) == 1
    red = lookup(tmp_path, "CHRIS PARKER [RED]")
    assert red["price_ungraded"] == "1.25" and not red["price_psa8"]
    result = import_csv(tmp_path, f'{RED},"{amount}",')
    assert result["guide_rows"] == 0
    assert not lookup(tmp_path, "CHRIS PARKER [RED]")["price_product"]
