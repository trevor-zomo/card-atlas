"""Corrected text and a deliberate choice of the printed series are separate decisions."""

import csv
from contextlib import closing

import pytest

from card_grading import activity, app, capture, catalogue, identify, identity_review, prices, sets
from test_submission_evidence import exported, sample, saved

CARD = dict(year="1995", brand="TOPPS FOOTBALL", card_number="148", player="CHRIS PARKER")
CHROME = "TOPPS CHROME FOOTBALL"
ALTERNATIVE = ("1995", CHROME, ["Chris Parker #148|62.50|180|310|160"], "Football annual")


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(app.CardApp, "reader_state", lambda *a, **kw: {"reachable": False})
    monkeypatch.setattr(app.CardApp, "grader_state", lambda *a, **kw: {"reachable": False})


def library(path, *, old=None, alternative=True):
    lists = [("1994", "Topps Football", ["Chris Parker #148|3|80|200|55"], "Football annual"),
             ("1995", "Topps Football", ["Chris Parker #148|4.25|130|240|75"], "Football annual")]
    if alternative:
        lists.append(ALTERNATIVE)
    sets.add_sets(path, lists, as_of="2024-02-29")
    fields = CARD | (old or {"year": "1994"})
    code = identify.card_code(*(fields[k] for k in identify.CODE_FIELDS))
    return saved(path, [sample("148", **fields, card_code=code, price_product="", price_ungraded="", price_psa8="")])


def held(api):
    view = api.state()
    card, = view["cards"]
    item, = exported(api)
    row, = app.read_catalogue(api.library)[1]
    assert row["read_by"] == identify.BY_HAND
    assert not any(row.get(k) for k in prices.PRICE_FIELDS)
    assert all(row[k] == v for k, v in CARD.items())
    assert not card["submission_eligible"] and view["totals"]["value"] == "0.00"
    assert not item["est_net_gain"] and not item["price_ungraded"] and not card["grading_gain"]
    assert view["identity_queue"]["items"][0]["status"] == "review"
    detail = identity_review.detail(api, "148")
    assert detail["warning"].startswith(prices.NOTE_PRODUCT) and not detail["quick"]
    assert detail["fields"] == CARD
    return detail


@pytest.mark.parametrize("old", [{"player": "KRIS PARKER"}, {"year": "1994"}, {"card_number": "418"}])
def test_partial_correction_waits_for_an_explicit_series_and_undo_restores_the_hold(tmp_path, old):
    with library(tmp_path, old=old) as api:
        edit = {k: CARD[k] for k in old}
        result = api.update_card("148", edit)
        assert not result["card_code"] and not result["price_ungraded"]
        held(api)
        api.update_card("148", {"player": CARD["player"]})
        prices.price_library(tmp_path, redo=True)
        held(api)
    with closing(app.CardApp(tmp_path, "", "")) as reopened:
        detail = held(reopened)
        choice = identity_review.decide(reopened, dict(card_id="148", action="confirm",
                                                      version=detail["version"], fields=CARD | {"brand": CHROME}))
        assert exported(reopened)[0]["price_ungraded"] == "62.50"
        activity.undo(reopened, {"id": choice["activity_id"]})
        held(reopened)
        assert reopened.update_card("148", CARD)["price_ungraded"] == "4.25"


def test_later_rival_reopens_review_for_an_inherited_series_only(tmp_path):
    with library(tmp_path, alternative=False) as api:
        corrected = api.update_card("148", {"year": "1995"})
        assert corrected["price_ungraded"] == "4.25"
        assert not api.state()["identity_queue"]["items"]
        sets.add_set(tmp_path, *ALTERNATIVE)
        assert not api.state()["cards"][0]["price_ungraded"]
        prices.price_library(tmp_path)
        held(api)
        assert api.update_card("148", {"brand": CARD["brand"]})["price_ungraded"] == "4.25"
        assert not api.state()["identity_queue"]["items"]
        assert api.update_card("148", {"player": CARD["player"]})["price_ungraded"] == "4.25"


@pytest.mark.usefixtures("csv_mirror")
def test_spreadsheet_cannot_drop_series_review(tmp_path):
    with library(tmp_path) as api:
        api.update_card("148", {"year": "1995"})
        held(api)
        sheet = tmp_path / "cards.csv"
        original = sheet.read_bytes()
        with sheet.open(newline="") as stream:
            row, = csv.DictReader(stream)
        del row["inherited_set"]
        with sheet.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, list(row))
            writer.writeheader()
            writer.writerow(row)
        with pytest.raises(catalogue.CatalogueChanged, match="Choose the set"):
            app.read_catalogue(tmp_path)
        sheet.write_bytes(original)
        held(api)
