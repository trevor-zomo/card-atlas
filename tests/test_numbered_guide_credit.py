"""Only the current local lists can distinguish a publication number from a second card."""

import json
import subprocess
from pathlib import Path

import pytest

from card_grading import app, app_cards, identify, pricedb, prices, sets
from test_submission_evidence import exported, sample, saved

ISSUE = "Football price guide #47"
REVISED = "Different issue #48 revised"
DATE = "2024-02-29"
TITLE = "price guide: TEST PLAYER #7"


def receipt(folder, source=ISSUE, date=DATE, *, raw="1.40", grade="80", extra=()):
    lines = [f"Test Player #7|{raw}|90|120|{grade}", *extra]
    sets.add_set(folder, "1975", "Topps Football", lines, source, as_of=date)
    return sample("7", brand="TOPPS FOOTBALL", card_code="1975-TOPPSFOOTBALL-7-PLAYER",
                  price_ungraded="1.40", price_psa8="", price_binding="",
                  price_product=f"{TITLE} ({source}, {date})")


def projected(folder, row):
    return app_cards.card_view(row, price_issues=prices.price_issues(folder, [row]))


def held(folder, row):
    view = projected(folder, row)
    assert view["price_unconfirmed"] and not view["price_ungraded"] and "price_authority" not in view


@pytest.mark.parametrize("source", [ISSUE, REVISED, "Regional sales (East) (Dec)"])
@pytest.mark.parametrize("credited", [False, True])
def test_legacy_raw_receipt_in_state_detail_and_csv_never_imports_the_graded_prices(tmp_path, source, credited):
    row = receipt(tmp_path, source)
    if not credited:
        row["price_product"] = TITLE
    with saved(tmp_path, [row]) as api:
        before = app.read_catalogue(tmp_path)[1]
        card, = api.state()["cards"]
        detail = api._card_result(before[0], before)
        item, = exported(api)
        assert card["price_ungraded"] == detail["price_ungraded"] == item["price_ungraded"] == "1.40"
        assert not any(card[k] for k in (*prices.GRADED_FIELDS.values(), "price_dearest", "grading_gain",
                                         "submission_eligible", "price_unconfirmed"))
        assert not item["est_net_gain"] and not item["judged_price"]
        if credited and "#" in source:
            assert card["price_authority"] == detail["price_authority"] == {
                "role": "exact_raw",
                "fields": ["caption-v1", "exact_raw", "7", prices._binding(card),
                           *(card[k] for k in prices._BOUND_FIELDS), source, DATE]}
        else:
            assert "price_authority" not in card
        assert app.read_catalogue(tmp_path)[1] == before


@pytest.mark.usefixtures("csv_mirror")
def test_raw_projection_needs_the_whole_current_decision(tmp_path):
    row = receipt(tmp_path)
    issues = prices.price_issues(tmp_path, [row])
    assert not issues and prices.unconfirmed_price(row)
    first = app_cards.card_view(row, price_issues=issues)
    first["price_authority"]["fields"][-1] = "2020-01-01"
    assert app_cards.card_view(row, price_issues=issues)["price_authority"]["fields"][-1] == DATE
    assert app_cards.card_view(row, price_issues=dict(issues))["price_unconfirmed"]
    assert app_cards.card_view(row | {"price_ungraded": "1.41"}, price_issues=issues)["price_unconfirmed"]
    assert app_cards.card_view(row, price_issues=prices.price_issues(tmp_path, [row], holds={"7": "pair"}))[
        "price_unconfirmed"]
    for change in ({"price_note": "comparison"}, {"price_dearest": "1.40"}, {"price_ungraded": "1.401"},
                   {"price_authority": first["price_authority"]}, {"card_code": "1975-TOPPSFOOTBALL-7-OTHER"},
                   {"price_binding": "review"}, {"read_warning": "Check pair"}, {"identify_note": prices.NOTE_PRODUCT},
                   {"identify_note": prices.NOTE_PRODUCT.rstrip(".")}, {"miscut": False}, {"unread": True},
                   {"submission_eligible": 0}, {"price_product": TITLE + " (credit #575)"}):
        held(tmp_path, row | change)
    for field in prices.GRADED_FIELDS.values():
        held(tmp_path, row | {field: "80.00"})
    with pricedb.SqliteGuide(tmp_path) as guide:
        bound = row | prices.guide_prices(row, guide)
    assert bound["price_psa8"] == "80.00"
    view = projected(tmp_path, bound)
    assert view["price_ungraded"] == "1.40" and not view["price_psa8"]
    for key in ("price_psa1", "price_psa8", "price_product", "price_note", "price_dearest"):
        edited = bound | {key: f"{TITLE} ({REVISED}, {DATE})" if key == "price_product" else "5.00"}
        held(tmp_path, edited | {"price_binding": prices._binding(edited)})
    missing = bound.copy()
    del missing["price_psa1"]
    held(tmp_path, missing)
    receipt(tmp_path, grade="40")
    held(tmp_path, bound)
    assert projected(tmp_path, row)["price_ungraded"] == "1.40"
    receipt(tmp_path, REVISED)
    held(tmp_path, row)
    assert projected(tmp_path, row | {"price_product": TITLE})["price_ungraded"] == "1.40"
    receipt(tmp_path, extra=["Test Player [Red] #7|1.40"])
    held(tmp_path, row)
    receipt(tmp_path, raw="1.41")
    held(tmp_path, row)
    receipt(tmp_path)
    (tmp_path / pricedb.CHECKLIST_FILE).unlink()
    held(tmp_path, row)


@pytest.mark.parametrize("source,date", [
    ("OTHER PLAYER #8", DATE), ("credit #8", DATE), ("price guide: OTHER #8", DATE), (ISSUE + " #8", DATE),
    (ISSUE + " (OTHER #8)", DATE), (ISSUE + " (RED)", DATE), ("Football price guide #0", DATE),
    (ISSUE, "2026-02-29"), (ISSUE, "2026-04-31"), (ISSUE, "2026-1-01"), (ISSUE, "20260101"),
    (ISSUE, "9999-01-01"), ("Baseball price guide #47", DATE), ("Hockey issue #898", DATE),
])
def test_even_the_current_listing_cannot_authorize_a_second_card_or_malformed_date(tmp_path, source, date):
    row = receipt(tmp_path, source, date)
    held(tmp_path, row)
    held(tmp_path, row | {"price_product": TITLE})


@pytest.mark.parametrize("brand,player,source,expected", [
    ("BOWMAN'S BEST FOOTBALL", "CASEY O'NEIL JR.", ISSUE, "4.25"),
    ("BOWMAN’S BEST FOOTBALL", "CASEY O'NEIL JR.", ISSUE, "4.25"),
    ("COLLECTOR'S CHOICE FOOTBALL", "CHRIS PARKER", ISSUE, "4.25"),
    ("BOWMAN''S BEST FOOTBALL", "CHRIS PARKER", ISSUE, ""),
    ("BOWMAN'S BEST FOOTBALL", "CHRIS P''ARKER", ISSUE, ""),
    ("BOWMAN'S BEST FOOTBALL", "CHRIS PARKER", "Baseball price guide #47", ""),
    ("TOPPS", "CHRIS PARKER", ISSUE, ""),
    ("TOPPS", "CHRIS PARKER", "Baseball price guide #47", "4.25"),
])
def test_printed_maker_and_source_must_match_even_with_a_line_override(tmp_path, brand, player, source, expected):
    sets.add_set(tmp_path, "1995", brand, [f"{player} #148|4.25|130|240|75|||{source}",
                                         "Taylor Mason #47|29.95"], "Annual", as_of=DATE)
    code = identify.card_code("1995", brand, "148", player)
    row = sample("148", year="1995", brand=brand, player=player, card_code=code, price_product="",
                 price_ungraded="", price_psa8="")
    with pricedb.SqliteGuide(tmp_path) as guide:
        row.update(prices.guide_prices(row, guide))
    assert source in row["price_product"] and row["price_psa8"] == "75.00"
    view = projected(tmp_path, row)
    assert view["price_ungraded"] == expected and not view["price_psa8"] and not view["grading_gain"]
    assert ("price_authority" in view) == bool(expected)


def test_a_publication_number_cannot_also_name_a_second_card(tmp_path):
    row = receipt(tmp_path, "Team issue #47", extra=["Team Issue #47|5.25"])
    held(tmp_path, row)
    held(tmp_path, row | {"price_product": TITLE})
    row = receipt(tmp_path, extra=["Other Player #47|5.25"])
    assert projected(tmp_path, row)["price_ungraded"] == "1.40"


def test_web_rechecks_the_server_receipt_and_all_blanks(tmp_path, js_runtime):
    row = receipt(tmp_path, REVISED)
    card = projected(tmp_path, row)
    assert card["price_authority"]["role"] == "exact_raw"
    core = (Path(__file__).parents[1] / "src/card_grading/app_static/js/core.js").read_text()
    helpers = core[core.index("const awaitingMatch ="):core.index("function aboveScanLimit(")]
    subprocess.run([js_runtime, "-"], check=True, text=True, input=helpers + "const card = " + json.dumps(card) + """
const assert = require("node:assert/strict");
assert.equal(rawQuote(card), 1.4);
assert.equal(priceAt(card, 8), null);
const held = c => assert.ok(priceUnconfirmed(c) && rawQuote(c) === null && priceAt(c, 8) === null);
for (const key of ["card_id", "price_binding", ...QUOTE_FIELDS, "unread", "price_unconfirmed",
                   "submission_eligible", "price_authority"]) {
  const copy = {...card}; delete copy[key]; held(copy);
}
for (const value of [null, 0, 1, "false", true]) held({...card, submission_eligible:value});
held({...card, miscut:false});
held({...card, identify_note:"Check the sport and series before choosing the set"});
function rebound(change, source = "Different issue #48 revised", date = "2024-02-29", role = "exact_raw") {
  const copy = {...card, price_product:"price guide: TEST PLAYER #7 (" + source + ", " + date + ")", ...change};
  const terms = QUOTE_FIELDS.map(key => copy[key]);
  copy.price_binding = quoteSHA256(JSON.stringify(terms));
  copy.price_authority = {role,fields:["caption-v1",role,copy.card_id,copy.price_binding,...terms,source,date]};
  return copy;
}
const maker = {brand:"BOWMAN'S BEST FOOTBALL", card_code:"1975-BOWMAN'SBESTFOOTBALL-7-PLAYER"};
const quoted = rebound(maker);
assert.equal(rawQuote(quoted), 1.4);
assert.equal(priceAt(quoted, 8), null);
quoted.brand = "BOWMANS BEST FOOTBALL";
held(quoted);
for (const name of ["O'NEIL JR.", "O''NEIL JR."]) {
  const copy = rebound({...maker, player:"TEST " + name, card_code:"1975-BOWMAN'SBESTFOOTBALL-7-ONEIL",
                        price_product:card.price_product.replace("PLAYER", name)});
  if (name.includes("''")) held(copy);
  else assert.equal(rawQuote(copy), 1.4);
}
for (const brand of ["'BOWMANS", "BOWMANS'", "BOWMAN''S", "BOWMAN'1", "BOW'MAN'S"])
  held(rebound({brand, card_code:"1975-" + brand + "-7-PLAYER"}));
for (const edit of [{brand:"BOWMANS BEST FOOTBALL"}, {brand:"BOWMAN' S BEST FOOTBALL"},
                    {card_code:"1975-BOWMAN'SBESTFOOTBALL-7-PLA'YER"},
                    {card_code:"1975-BOWMAN'SBESTFOOTBALL-8-PLAYER"}, {price_psa8:"80.00"},
                    {price_product:card.price_product.replace("PLAYER", "PLAYER (RED)")}])
  held(rebound({...maker, ...edit}));
const graded = rebound({...maker, price_psa8:"80.00", price_product:"price guide: TEST PLAYER (HIGHLIGHT) #7 (annual)"},
                       "", "", "single_caption");
graded.price_authority.fields.splice(-2);
held(graded);
for (const key of PRICE_FIELDS.slice(1)) held(rebound({[key]:"80.00"}));
held(rebound({}, "Other player #575"));
held(rebound({}, "Football price guide #47", "2026-02-29"));
held(rebound({}, "Football price guide #47", "9999-01-01"));
held(rebound({}, "Baseball price guide #47"));
held(rebound({}, "Hockey issue #8"));
held(rebound({brand:"TOPPS", card_code:"1975-TOPPS-7-PLAYER"}, "Football price guide #47"));
assert.equal(rawQuote(rebound({brand:"TOPPS", card_code:"1975-TOPPS-7-PLAYER"}, "Baseball price guide #47")), 1.4);
held(rebound({}, "Football price guide #47", "2024-02-29", "unknown"));
held(rebound({price_product:card.price_product}, "Football price guide #47"));
""")
