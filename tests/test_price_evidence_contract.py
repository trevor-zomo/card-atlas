"""A matching guide line, a quoted comparison and a supported submission are distinct."""
import pytest

from card_grading import app_cards, confidence, prices
from test_submission_evidence import sample

OFFER = dict(year="1975", brand="TOPPS", card_number="7", player="TEST PLAYER", price_ungraded="10.00",
             price_psa8="150.00", source="Local", as_of="")
EXACT = dict(OFFER, card_id="one", card_code="1975-TOPPS-7-PLAYER", own_grade="8", triage="submit",
             price_product=prices.BY_HAND)


def withheld(row):
    view = app_cards.card_view(row)
    assert not view["submission_eligible"] and not view["worth_grading"]
    assert not view["grading_gain"] and not view["long_gain"] and not view["long_shot"]
    comparison = view["review_summary"]["comparison"]
    assert comparison is None or comparison["gain"] is None
    assert view["review_summary"]["recommendation"] != "Consider grading"
    assert prices.submission_quote(row) is None and prices.grading_gain(row, 25) is None
    assert app_cards.submission([row], 25)["net"] == "-25.00"
    assert app_cards.submission([sample("1"), row], 25)["net"] == "90.00"
    return view


@pytest.mark.parametrize("code", [
    "1975-TOPPS-8-PLAYER", "1975-TOPPS-7-OTHER", "1976-TOPPS-7-PLAYER", "1975-FLEER-7-PLAYER", "KNOWN", " ",
])
def test_lookup_cannot_sign_a_conflicting_code(code):
    row = sample("7", card_code=code)
    quote = prices.guide_prices(row, [OFFER])
    assert quote["price_binding"] == "review"
    assert withheld(row | quote)["price_unconfirmed"]
    # An old writer could sign inconsistent inputs. Recalculating that signature is insufficient.
    old = row | {"price_binding": prices._binding(row)}
    assert withheld(old)["price_unconfirmed"]


@pytest.mark.parametrize("update", [
    dict(price_product=""), dict(price_product="  "), dict(price_note=prices.NOTE_BY_NUMBER),
    dict(price_note="2 variations of this card are listed. Prices are for the cheapest"),
    dict(identify_note=prices.NOTE_PRODUCT), dict(read_warning=prices.NOTE_PRODUCT),
])
def test_conflicting_or_unsourced_prices_do_not_total(update):
    row = sample("7") | update
    for signed in (False, True):
        if signed:
            row["price_binding"] = prices._binding(row)
        view = withheld(row)
        assert view["price_unconfirmed"] and not view["price_ungraded"] and not view["worth"]
        assert app_cards.worth(row | {"value": "4.25"}) == 4.25


@pytest.mark.parametrize("field", [
    "front_original", "back_original", "front_crop_sha256", "back_input_sha256", "dpi", "condition_note",
    "centering_left_right", "corner_wear", "ai_grade", "read_source", "read_media_sha256", "feed_edge_ceilings",
    "load_id", "scan_pairing", "card_size", "ai_evidence_sha256",
])
def test_a_partial_record_does_not_become_a_manual_comparison(field):
    row = EXACT | {field: {"dpi": "600", "ai_grade": "8", "feed_edge_ceilings": "[]"}.get(field, "1")}
    assert confidence.has_capture(row)
    withheld(row)


def test_only_a_manual_owner_quote_can_support_an_image_free_comparison():
    for row in (EXACT, EXACT | {"front_file": "", "back_file": ""}):
        assert prices.submission_quote(row) == (8, 150)
        assert app_cards.submission([row], 25)["net"] == "115.00"
        assert app_cards.card_view(row)["grading_gain"] == "115.00"
        assert prices.grading_gain(row, 25) == 115
        withheld(row | {"price_product": "price guide: TEST PLAYER #7"})
        withheld(row | {"price_psa8": "", "price_psa7": "125"})
        withheld(row | {"price_ungraded": ""})
        withheld(row | {"own_grade": ""})


def test_clean_binding_works_and_a_later_product_warning_still_stops_it():
    row = sample("7")
    row.update(prices.guide_prices(row, [OFFER]))
    assert row["price_binding"] != "review" and prices.submission_quote(row) == (8, 150)
    assert not prices.unconfirmed_price(row)
    assert withheld(row | {"identify_note": prices.NOTE_PRODUCT})["price_unconfirmed"]
