"""A local list override or adapter console must not price a different sport."""

import json
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from card_grading import app, offline, pricedb, prices, sets
from test_submission_evidence import exported, sample, saved


def blank(**changes):
    return sample("7", price_product="", price_ungraded="", price_psa8="", **changes)


@pytest.mark.parametrize("brand, source, valid", [
    ("TOPPS", "My football guide", False), ("TOPPS FOOTBALL", "Baseball annual", False),
    ("TOPPS", "$12.45", False), ("TOPPS", "12.45", False), ("TOPPS", "12,45", False),
    ("TOPPS", "Baseball annual", True), ("TOPPS FOOTBALL", "My football guide", True),
    ("TOPPS", "2025 Football Guide", False), ("TOPPS", "Beckett Hockey", False),
    ("TOPPS", "Basketball cards", False), ("TOPPS", "Football guide (2025)", False),
    ("TOPPS", "Baseball and hockey", False), ("TOPPS FOOTBALL", "Football Monthly", True),
    ("TOPPS", "2025 Baseball Price Guide", True), ("TOPPS", "SportsCardsPro raw/9/10", True),
    ("TOPPS", "US$125.50", False), ("TOPPS", "USD 125.50", False), ("TOPPS", "125 USD", False),
    ("TOPPS", "-4.25", False), ("TOPPS", "0.0005", False), ("TOPPS", "$4.000", False),
    ("TOPPS", "Local list (PSA 8/9)", True), ("TOPPS", "", True),
])
def test_per_printing_source_override_rechecked_on_refresh_and_reopen(tmp_path, brand, source, valid):
    row = blank(brand=brand, card_code=f"1975-{brand.replace(' ', '')}-7-PLAYER")
    with saved(tmp_path, [row]):
        pass
    # The per-card credit overrides the list label. Omitting both leaves a supported date-only credit.
    sets.add_set(tmp_path, "1975", brand, [f"Test Player #7|10|||150|||{source}"], "List" if source else "",
                 as_of="2024-02-29")
    prices.price_library(tmp_path)
    before = app.read_catalogue(tmp_path)[1]
    with closing(app.CardApp(tmp_path, "", "")) as api:
        state = api.state()
        card, = state["cards"]
        assert card["submission_eligible"] == valid and card["price_unconfirmed"] != valid
        assert card["grading_gain"] == exported(api)[0]["est_net_gain"] == ("115.00" if valid else "")
        assert state["submission"]["net"] == ("115.00" if valid else "-25.00")
        assert bool(offline.guide_export(tmp_path)["sets"][0]["cards"][0].get("psa8")) == valid
        assert app.read_catalogue(tmp_path)[1] == before
        assert before[0]["price_psa8"] == "150.00" and before[0]["price_ungraded"] == "10.00"
        api.update_card("7", {"price_ungraded": "5", "price_psa8": "80"})
        assert exported(api)[0]["est_net_gain"] == "50.00"


@pytest.mark.parametrize("fill", [True, False])
@pytest.mark.parametrize("source, valid", [("My football guide", False), ("Sold listings", True)])
def test_carried_grades_retain_their_original_source(tmp_path, fill, source, valid):
    row = blank()
    if fill:
        sets.add_set(tmp_path, "1975", "Topps", ["Test Player #7|10"], "Baseball annual")
        sets.fill_prices(tmp_path, [("1975", "Topps", ["Test Player #7||||150"], source)])
    else:
        sets.add_set(tmp_path, "1975", "Topps", ["Test Player #7|10|||150"], source)
        sets.add_set(tmp_path, "1975", "Topps", ["Test Player #7|10"], "Baseball annual")
    prices.price_row(row, tmp_path)
    assert source in row["price_product"] and row["price_psa8"] == "150.00"
    assert prices.submission_quote(row) == ((8, 150) if valid else None)


def test_a_conflicting_valuation_for_an_alternate_edition_does_not_replace_a_valid_base(tmp_path):
    sets.add_set(tmp_path, "1975", "Topps",
                 ["Test Player #7|10|||150", "Test Player [Gold] #7|999||||||My football guide"], "Baseball annual")
    row = blank()
    prices.price_row(row, tmp_path)
    assert prices.submission_quote(row) == (8, 150) and not row["price_dearest"]
    assert "dearest" not in offline.guide_export(tmp_path)["sets"][0]["cards"][0]


def test_a_conflicting_printing_cannot_hide_another_supported_variation(tmp_path):
    sets.add_set(tmp_path, "1975", "Topps", [
        "Test Player #7|10|||150",
        "Test Player [Gold] #7|999||||||My football guide",
        "Test Player [Silver] #7|60",
    ], "Baseball annual")
    row = blank()
    prices.price_row(row, tmp_path)
    assert prices.submission_quote(row) == (8, 150)
    assert row["price_dearest"] == "60.00"
    assert offline.guide_export(tmp_path)["sets"][0]["cards"][0]["dearest"] == "60.00"


@pytest.mark.parametrize("label", ["Annual #78", "Football price guide #78", "TEST PLAYER #78"])
def test_offline_guide_cannot_drop_the_numbered_source_to_release_a_price(tmp_path, label):
    sets.add_set(tmp_path, "1975", "Topps Football", [
        "Test Player #7|10|||150", "Other Player #8|4|||25", "Next Player #9|3|||30",
    ], label, as_of="2024-02-29")
    listing = offline.guide_export(tmp_path)["sets"][0]["cards"]
    assert {c["number"] for c in listing} == {"7", "8", "9"}
    assert all(set(c) == {"number", "player"} for c in listing)
    sets.add_set(tmp_path, "1975", "Topps Football", ["Test Player #7|10|||150"],
                 "Football price guide", as_of="2024-02-29")
    corrected = offline.guide_export(tmp_path)["sets"][0]["cards"][0]
    assert corrected["ungraded"] == "10.00" and corrected["psa8"] == "150.00"


@pytest.mark.parametrize("sport", ["Soccer", "Golf", "Racing", "Football", "Baseball"])
def test_adapter_does_not_store_another_category_as_baseball(tmp_path, sport):
    product = {"console-name": f"{sport} Cards 1975 Topps", "product-name": "Test Player #7",
               "loose-price": 1000, "new-price": 15000}
    valid = sport == "Baseball"
    with saved(tmp_path, [blank()]) as api:
        assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: product, pause=0) == (1, int(valid))
        assert pricedb.stats(tmp_path)["guide_rows"] == int(valid)
        assert exported(api)[0]["est_net_gain"] == ("115.00" if valid else "")


def test_cached_list_and_adapter_receipts_without_local_files(js_runtime):
    # Earlier versions saved these same complete receipts. An offline cache can still carry the old all-clear.
    cases = []
    for product, valid in [
        ("price guide: TEST PLAYER #7 (My football guide, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (2025 Football Guide, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (List; PSA 8: Pro Hockey Monthly, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (USD 125.50, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (125 USD, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (-4.25, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (2025 Baseball Guide, 2024-02-29)", True),
        ("price guide: TEST PLAYER #7 ($12.45, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (List; PSA 8: Hockey issue, 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (List · PSA 8 (My football guide, 2024-02-29), 2024-02-29)", False),
        ("price guide: TEST PLAYER #7 (List · PSA 8 (Sold listings, 2024-02-29), 2024-02-29)", True),
        ("price guide: TEST PLAYER #7 (2024-02-29)", True), ("price guide: TEST PLAYER #7", True),
        ("PriceCharting API: Soccer Cards 1975 Topps — Test Player #7", False),
        ("PriceCharting API: Baseball Cards 1975 Topps — Test Player #7", True), ("$12.45", False),
    ]:
        row = sample("7", price_product=product, price_unconfirmed=False)
        row["price_binding"] = prices._binding(row)
        assert prices.submission_quote(row) == ((8, 150) if valid else None)
        cases.append((row, valid))
    core = (Path(__file__).parents[1] / "src/card_grading/app_static/js/core.js").read_text()
    helpers = core[core.index("const awaitingMatch ="):core.index("function aboveScanLimit(")]
    subprocess.run([js_runtime, "-"], check=True, text=True, input=helpers + "const cases = " + json.dumps(cases) + """
const assert = require("node:assert/strict");
for (const [card, valid] of cases) {
  assert.equal(rawQuote(card), valid ? 10 : null);
  assert.equal(priceAt(card, 8), valid ? 150 : null);
}
""")
