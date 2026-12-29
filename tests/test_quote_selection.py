"""Use a confirmed identity or printing to select a single coherent guide ladder."""

import pytest

from card_grading import identify, prices

CARD = dict(year="1982", brand="TEST", card_number="100", card_code="known", read_by=identify.BY_HAND)


def entry(player, raw, nine=""):
    return CARD | dict(player=player, price_ungraded=raw, price_psa9=nine, source="local", as_of="")


@pytest.mark.parametrize("name", ["Alex Smith (Blackless)", "ALEX SMITH [BLACKLESS]"])
@pytest.mark.parametrize("paired", [False, True])
def test_explicit_printing_cannot_inherit_a_base_grade_quote(name, paired):
    base = entry("ALEX SMITH", "2", "120")
    rare = entry("ALEX SMITH (BLACKLESS)", "400")
    card = CARD | dict(player=name, own_grade="9")
    if paired:
        card.update(read_front=name, read_back=name, read_number="100", read_by="device")
    for listings in ([base, rare], [rare, base]):
        quote, dearest = prices.guide_lookup(card, listings)
        assert quote["price_ungraded"] == "400.00"
        assert not quote["price_psa9"] and not quote["price_dearest"] and dearest is None
        assert prices.grading_gain(card | quote, 25) is None
        assert "ALEX SMITH (BLACKLESS)" in quote["price_product"]


def test_an_unqualified_name_keeps_the_cheapest_printing_and_the_variation_warning():
    quote = prices.guide_prices(CARD | dict(player="Alex Smith"),
                                [entry("ALEX SMITH (RED)", "6"), entry("ALEX SMITH", "2")])
    assert (quote["price_ungraded"], quote["price_dearest"]) == ("2.00", "6.00")
    assert "2 variations" in quote["price_note"]


@pytest.mark.parametrize("name", ["Alex Smith (Gold)", "Alex Smith [Blue 1/1]", "Casey Smith (Blue)"])
def test_unknown_printing_cannot_fall_back_to_base_or_a_similar_annotation(name):
    quote = prices.guide_prices(CARD | dict(player=name),
                                [entry("ALEX SMITH", "2"), entry("ALEX SMITH (BLUE)", "6"),
                                 entry("ALEX SMITH (BLUE 11)", "8")])
    assert not quote["price_product"] and not any(quote[k] for k in prices.PRICE_FIELDS)


@pytest.mark.parametrize("name", ["Team leaders (A. Smith / L. Jones)", "Alex (Sandy) Smith"])
@pytest.mark.parametrize("code", ["", "known"])
def test_literal_parenthetical_titles_match_both_readings(name, code):
    card = CARD | dict(player=name, read_front=name, read_back=name, read_number="100", read_by="device",
                       card_code=code)
    quote = prices.guide_prices(card, [entry(name.upper(), "4")])
    assert quote["price_ungraded"] == "4.00" and not quote["price_note"]


@pytest.mark.parametrize(("typed", "listed"), [
    ("Rob Jones", "Bob Jones"),
    ("Lee Stevens", "Kevin Stevens"),
    ("Howard Stevens", "David Howard"),
    ("George Brunet", "Jeff George"),
    ("Pat Harris Jr.", "Pat Harris Sr."),
    ("Pat Harris", "Frank Peterson (PHOTO PAT HARRIS)"),
])
def test_owner_confirmation_requires_the_complete_name_even_with_stale_device_text(typed, listed):
    card = CARD | dict(player=typed, read_front=listed, read_number="99", read_source="device")
    quote = prices.guide_prices(card, [entry(listed, "3", "100")])
    assert not quote["price_product"] and not quote["price_psa9"] and not quote["price_ungraded"]


def test_owner_name_tolerates_case_accents_and_punctuation_without_losing_suffix():
    card = CARD | dict(player="José O’Neil Jr.")
    quote = prices.guide_prices(card, [entry("JOSE O'NEIL JR (ROOKIE CARD)", "7"), entry("JOSE O'NEIL SR", "1")])
    assert quote["price_ungraded"] == "7.00" and not quote["price_dearest"]


@pytest.mark.parametrize(("typed", "listed"), [
    ("Rob Jones", "Bob Jones"),
    ("Howard Stevens", "David Howard"),
    ("George Brunet", "Jeff George"),
    ("Lee Stevens", "Kevin Stevens"),
    ("Pat Harris Jr.", "Pat Harris Sr."),
])
def test_legacy_coded_rows_cannot_match_only_a_surname(typed, listed):
    quote = prices.guide_prices(CARD | dict(player=typed, read_by=""), [entry(listed, "8")])
    assert not quote["price_product"]


def test_legacy_spelling_does_not_lose_a_surname_with_two_words():
    quote = prices.guide_prices(CARD | dict(player="Doug De Cinces", read_by=""), [entry("DOUG DECINCES", "6")])
    assert quote["price_ungraded"] == "6.00"


def test_number_only_fallback_cannot_override_owner_or_printing():
    card = CARD | dict(card_code="")
    listings = [entry("ALEX SMITH", "2"), entry("ALEX SMITH (RED)", "8")]
    assert not prices.guide_prices(card | dict(player="Aaron Smith"), listings)["price_product"]
    assert not prices.guide_prices(card | dict(player="Alex Smith [BLUE]", read_by=""), listings)["price_product"]
    exact = prices.guide_prices(card | dict(player="Alex Smith (Red)"), listings)
    assert exact["price_ungraded"] == "8.00" and exact["price_note"] == prices.NOTE_BY_NUMBER


def test_legacy_typo_cannot_choose_between_two_similar_surnames():
    card = CARD | dict(player="Tom Seaver", read_by="")
    rows = [entry("TOM SEAVER", "7"), entry("TOM SEAVES", "1")]
    assert prices.guide_prices(card, rows)["price_ungraded"] == "7.00"
    assert not prices.guide_prices(card | dict(player="Tom Seave"), rows)["price_product"]
