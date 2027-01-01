"""Unresolved products are per-card decisions. A missing printing is a price question only."""

import pytest
from PIL import Image

from card_grading import app, capture, identify, identity_review, offline, prices, sets
from independent_faces import independent_faces

CARD = dict(year="1996", card_number="138", player="ALEX SMITH", brand="TOPPS")
PROOF = dict(front="Alex Smith", back="ALEX SMITH", number="138", sure=False, twin=False, warning="")


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for face in ("front", "back"):
        Image.new("RGB", (300, 420), "blue").save(tmp_path / f"{face}.jpg")
    sets.add_sets(tmp_path, [
        ("1996", "Topps Basketball", ["Alex Smith #138 [RC]|3|20|55"], "base"),
        ("1996", "Topps Chrome Basketball", ["Alex Smith #138 [RC]|50|110|700"], "parallel"),
        ("1996", "Topps", ["Club Leaders #167|1", "Alex Smith #167|2", "Alex Smith [Blackless] #172|80"], ""),
        ("1996", "Topps Football", ["Alex Smith #167|4|12|77"], ""),
    ])
    first = dict(card_id="a", batch="box", status="ok", front_file="front.jpg", back_file="back.jpg")
    second = independent_faces(tmp_path, first | {"card_id": "b"})
    app.write_catalogue(tmp_path, [], [first, second])
    api = app.CardApp(tmp_path)
    yield api
    api.close()


def rows(api):
    return app.read_catalogue(api.library)[1]


@pytest.mark.parametrize(("number", "brand", "logo", "expected"), [
    ("138", "TOPPS", "TOPPS CHROME", "50.00"),
    ("138", "TOPPS BASKETBALL", "TOPPS CHROME BASKETBALL", "50.00"),
    ("167", "TOPPS", "TOPPS FOOTBALL", "4.00"),
])
def test_publisher_is_a_draft_until_a_product_is_chosen(library, number, brand, logo, expected):
    api = library
    reading = CARD | dict(brand=brand, card_number=number, evidence=PROOF | {"number": number})
    before = rows(api)
    image = api.library / "front.jpg"
    saved = image.read_bytes()
    with pytest.raises(app.ApiError, match="sport and series") as err:
        api.device_read_card("a", reading | {"front_rotation": 90})
    assert err.value.status == 409 and rows(api) == before and saved == image.read_bytes()
    api.device_read_card("b", reading | {"brand": logo})
    api._check_sets()
    prices.price_library(api.library, redo=True)
    a, b = rows(api)
    assert not a.get("card_code") and not any(a.get(k) for k in prices.PRICE_FIELDS)
    assert b["card_code"] and b["price_ungraded"] == expected
    detail = identity_review.detail(api, "a")
    assert detail["status"] == "review" and not detail["quick"] and not detail["clue"] and not detail["check_pair"]
    assert detail["front_rotation"] == 90 and detail["fields"]["brand"] == brand
    assert len({c["brand"] for c in detail["candidates"]}) == 2
    hand = CARD | dict(card_number=number, brand="TOPPS BASKETBALL" if number == "138" else "TOPPS")
    identity_review.decide(api, dict(card_id="a", action="confirm", version=detail["version"], fields=hand))
    api._check_sets()
    prices.price_library(api.library, redo=True)
    a, b = rows(api)
    assert a["read_by"] == identify.BY_HAND and a["price_ungraded"] == ("3.00" if number == "138" else "2.00")
    assert b["price_ungraded"] == expected


def test_new_unpriced_series_disables_quick_review_and_invalidates_an_old_quote(library):
    api = library
    sets.add_set(api.library, "1996", "Topps", ["Alex Smith #250|2"], "base")
    card = CARD | dict(card_number="250")
    reading = card | dict(evidence=PROOF | {"number": "250"})
    api.device_read_card("a", reading)
    assert rows(api)[0]["price_ungraded"] == "2.00"
    version = identity_review.detail(api, "b")["version"]
    identity_review.decide(api, dict(card_id="b", action="stage", version=version,
                                     reading=reading, suggestions=[card]))
    assert identity_review.detail(api, "b")["quick"] == card
    sets.add_set(api.library, "1996", "Topps Chrome", ["Alex Smith #250"], "unpriced parallel")
    detail = identity_review.detail(api, "b")
    assert not detail["quick"] and detail["status"] == "review"
    prices.price_library(api.library)
    assert rows(api)[0]["card_code"] and not rows(api)[0]["price_product"]
    api._check_sets()
    prices.price_library(api.library)
    row = rows(api)[0]
    assert not row["card_code"] and not row["price_product"] and "series" in row["identify_note"]


def test_only_a_qualified_printing_gets_its_quote(library):
    api = library
    reading = CARD | dict(card_number="172")
    api.device_read_card("a", reading | {"evidence": PROOF | {"number": "172"}})
    api.update_card("b", reading | {"player": "Alex Smith [Blackless]"})
    api._check_sets()
    prices.price_library(api.library, redo=True)
    a, b = rows(api)
    assert a["card_code"] and "BLACKLESS" in a["price_note"] and not a["price_product"]
    assert not any(a.get(k) for k in prices.PRICE_FIELDS)
    assert b["price_ungraded"] == "80.00"
    base = next(s for s in offline.guide_export(api.library)["sets"] if s["brand"] == "TOPPS")
    assert "ungraded" not in next(c for c in base["cards"] if c["number"] == "172")


def test_the_lowest_price_cannot_choose_a_parallel():
    def line(name, price):
        return CARD | dict(player=name, price_ungraded=price, source="", as_of="")

    base, red, blue = line("ALEX SMITH", "6"), line("ALEX SMITH (RED)", "3"), line("ALEX SMITH (BLUE)", "8")
    for reader in (identify.BY_HAND, "device"):
        row = CARD | dict(read_by=reader, card_code="known")
        quote = prices.guide_prices(row, [red, blue, base])
        assert (quote["price_ungraded"], quote["price_dearest"]) == ("6.00", "8.00")
        assert "base card" in quote["price_note"]
        for only in ([red], [red, blue]):
            assert not prices.guide_prices(row, only)["price_product"]
        assert prices.guide_prices(row | {"player": "Alex Smith (Red)"}, [red, blue, base])["price_ungraded"] == "3.00"


def test_product_evidence_uses_whole_words_and_cannot_be_supplied_by_the_box():
    def with_brands(*brands):
        return sets.Checklist([CARD | {"brand": brand} for brand in brands])

    read = CARD | dict(read_by="device", read_front="Alex Smith", read_back="Alex Smith", read_number="138")
    for maker, alternate in (("SP", "SPX"), ("TOPPS", "O-PEE-CHEE"), ("TOPPS", "TOPPS MINI")):
        assert not sets.product_warning(read | dict(brand=maker), with_brands(maker, alternate))
    for maker, brands in (("", ("TOPPS", "O-PEE-CHEE")), ("BOWMAN", ("BOWMAN", "BOWMAN CHROME")),
                          ("FLEER", ("FLEER FOOTBALL", "FLEER ULTRA FOOTBALL")),
                          ("UPPER DECK", ("UPPER DECK HOCKEY", "UPPER DECK BASKETBALL"))):
        checklist = with_brands(*brands)
        row = read | {"brand": maker}
        assert not sets.sport_match(row, checklist)
        result = sets.as_listed(row, checklist, ("1996", brands[0]))
        assert not result["card_code"] and "series" in result["identify_note"]


def test_sole_subset_titles_are_distinct_from_unknown_printings():
    def line(name):
        return CARD | dict(player=name, price_ungraded="4.50", source="", as_of="")

    row = CARD | dict(read_by="device", card_code="known")
    subset = line("ALEX SMITH (IN ACTION)")
    assert prices.guide_prices(row, [subset])["price_ungraded"] == "4.50"
    for unknown in ([subset, line("ALEX SMITH (BLUE)")], [line("ALEX SMITH (IN ACTION) (GOLD)")],
                    [line("ALEX SMITH (RED)"), line("RED SMITH")]):
        result = prices.guide_prices(row, unknown)
        assert not result["price_product"] and "printing" in result["price_note"]
