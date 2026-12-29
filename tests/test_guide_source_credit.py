"""A credit can name a source. It cannot supply a second price-guide listing."""

from contextlib import closing

import pytest

from card_grading import app, prices
from test_quote_integrity import named
from test_submission_evidence import exported, saved


@pytest.mark.parametrize("title", ["ALEX SMITH", "TEAM CARD #1"])
@pytest.mark.parametrize("suffix, valid", [
    ("", True), (" (Catalogue #7)", True), (" (Local list (PSA 8/9), 2026-12-18)", True),
    (" (credit) #575", False), (" (credit) #575 (second)", False), (" #575", False),
    (" (credit) (second)", False), (" (credit #575)", False), (" (#575)", False),
    (" (credit", False), (" ()", False), (" ( )", False), (" (credit)\n", False),
    (" (price guide: OTHER #575)", False), ("/575", False), ("A", False),
])
def test_source_follows_the_last_printed_number(title, suffix, valid):
    row = named(title)
    row["price_product"] += suffix
    assert prices._legacy_match(row, row["price_product"]) == valid
    for quote in (row, row | {"price_binding": prices._binding(row)}):
        unchanged = quote.copy()
        assert prices.unconfirmed_price(quote) != valid
        assert prices.submission_quote(quote) == ((8, 150) if valid else None)
        assert quote == unchanged


@pytest.mark.parametrize("bound", [False, True])
def test_reopening_preserves_the_saved_quote_but_excludes_it_from_review_and_totals(tmp_path, bound):
    row = named(price_product="price guide: ALEX SMITH #7 (credit) #575 (other)", value="35.00")
    if bound:
        row["price_binding"] = prices._binding(row)
    with saved(tmp_path, [row]) as api:
        first = api.state()
    with closing(app.CardApp(tmp_path, "", "")) as api:
        for state in (first, api.state()):
            card, = state["cards"]
            assert card["price_unconfirmed"] and not card["submission_eligible"]
            assert not card["price_ungraded"] and not card["price_psa8"] and not card["grading_gain"]
            assert card["own_grade"] == "8" and card["value"] == "35.00"
            assert state["submission"]["net"] == "-25.00"
        assert not exported(api)[0]["est_net_gain"]
    stored, = app.read_catalogue(tmp_path)[1]
    assert all(stored[k] == row[k] for k in ("price_ungraded", "price_psa8", "own_grade", "price_product", "value"))
