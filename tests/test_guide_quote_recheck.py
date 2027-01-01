"""Guide changes cannot make a past quote current, including when Undo crosses a price refresh."""

import csv

import pytest

from card_grading import activity, app, identify, pricedb, prices
from test_api_product_conflicts import TOPPS, card, catalogue
from test_restored_quotes import no_credit, ready
from test_submission_evidence import exported


def edit_guide(folder, **changes):
    path = folder / pricedb.GUIDE_FILE
    with path.open() as stream:
        entry, = csv.DictReader(stream)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, pricedb.GUIDE_COLUMNS)
        writer.writeheader()
        if not changes.get("withdraw"):
            writer.writerow(entry | changes)


@pytest.mark.parametrize("reader", [identify.BY_HAND, "Mac"])
@pytest.mark.parametrize("change", [
    {"price_ungraded": "5.20", "price_psa8": "21.50"}, {"source": "List B (grade 8)"},
    {"price_psa3": "7.75"}, {"price_psa8": ""}, {"withdraw": True}, {"player": "ALEX SMITH (RED)"},
])
@pytest.mark.usefixtures("csv_mirror")
def test_old_listing_withheld_without_altering_the_saved_receipt(tmp_path, reader, change):
    with ready(tmp_path, read_by=reader) as api:
        before = catalogue(tmp_path)
        assert exported(api)[0]["est_net_gain"] == "115.00"
        edit_guide(tmp_path, **change)
        view = no_credit(api)
        assert view["price_unconfirmed"] and not view["price_ungraded"] and not view["price_psa8"]
        assert catalogue(tmp_path) == before
        assert not api._card_result(before[0], before)["judged_price"]


@pytest.mark.parametrize("change", [
    {"price_ungraded": "5.20", "price_psa8": "21.50"}, {"source": "List B (grade 8)"},
    {"price_psa8": ""}, {"withdraw": True}, {"player": "ALEX SMITH (RED)"},
])
@pytest.mark.usefixtures("csv_mirror")
def test_undo_refreshes_only_an_exact_printing_and_preserves_the_previous_undo(tmp_path, change):
    with ready(tmp_path, read_by=identify.BY_HAND) as api:
        note = api.update_card("test", {"note": "keep this separately"})
        event = api.update_card("test", {"price_ungraded": "7.77", "price_psa8": "107.77"})
        edit_guide(tmp_path, **change)
        assert exported(api)[0]["est_net_gain"] == "75.00"  # the amounts entered by the owner still apply
        prices.price_library(tmp_path, redo=True)
        activity.undo(api, {"id": event["activity_id"]})
        row, = catalogue(tmp_path)
        view, = api.state()["cards"]
        if "withdraw" in change or "player" in change:
            assert row["price_binding"] == "review" and row["price_note"] == prices.STALE_QUOTE
            assert not any(row[k] for k in prices.PRICE_FIELDS)
            assert view["price_unconfirmed"] and not view["grading_gain"]
        else:
            expected = row.copy()
            assert not prices.price_row(expected, tmp_path)
            assert row["price_binding"] == prices._binding(row)
            assert view["price_product"] == row["price_product"]
            if "source" in change:
                assert change["source"] in row["price_product"]
            else:
                assert view["grading_gain"] == ("-8.70" if change["price_psa8"] else "")
        assert row["note"] == "keep this separately" and row["own_grade"] == "8"
        activity.undo(api, {"id": note["activity_id"]})
        earlier, = catalogue(tmp_path)
        assert not earlier["note"]
        assert all(earlier[k] == row[k] for k in prices.PRICE_COLUMNS)


@pytest.mark.usefixtures("csv_mirror")
def test_pending_refresh_cannot_issue_a_current_price(tmp_path, monkeypatch):
    with ready(tmp_path) as api:
        old = catalogue(tmp_path)
        edit_guide(tmp_path, price_psa8="21.50")
        lookup = prices.guide_prices

        def changed(*args):
            answer = lookup(*args)
            edit_guide(tmp_path, price_psa8="25")
            return answer

        monkeypatch.setattr(prices, "guide_prices", changed)
        replacements = {}
        assert prices.price_issues(tmp_path, old, replacements=replacements) == {"test": prices.CHECK_QUOTE}
        assert not replacements and catalogue(tmp_path) == old
        assert not api.state()["cards"][0]["grading_gain"]


@pytest.mark.usefixtures("csv_mirror")
def test_other_set_prices_can_change_omission_without_changing_the_card_listing(tmp_path):
    def guide(ratio):
        with (tmp_path / pricedb.GUIDE_FILE).open("w", newline="") as stream:
            output = csv.DictWriter(stream, pricedb.GUIDE_COLUMNS)
            output.writeheader()
            entry = dict(year="1996", brand="TOPPS", card_number="250", player="ALEX SMITH", price_ungraded="1",
                         source="List", price_psa9="500", price_psa10="600")
            output.writerow(entry)
            for i in range(pricedb.GRADE9_MIN_LINES + 2):
                output.writerow(entry | dict(card_number=str(1000 + i), player=f"OTHER {i}", price_psa9=str(ratio)))

    with ready(tmp_path, read_by=identify.BY_HAND) as api:
        guide(5)
        prices.price_library(tmp_path)
        row, = catalogue(tmp_path)
        assert not row["price_psa9"] and not row["price_psa10"] and "left out" in row["price_note"]
        assert not prices.price_issues(tmp_path, [row])
        guide(10)
        assert prices.price_issues(tmp_path, [row]) == {"test": prices.STALE_QUOTE}
        assert api.state()["cards"][0]["price_unconfirmed"]
        guide(100)
        prices.price_library(tmp_path)
        assert api.state()["cards"][0]["price_psa9"] == "500.00"
        guide(5)
        assert api.state()["cards"][0]["price_unconfirmed"]


def test_cached_provider_quote_is_rechecked_without_another_request(tmp_path):
    app.write_catalogue(tmp_path, [], [card()])
    for amount in (15000, 12000):
        response = TOPPS | {"new-price": amount}
        assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_, reply=response: reply,
                                     only_missing=False, pause=0) == (1, 1)
        current = catalogue(tmp_path)
        assert not prices.price_issues(tmp_path, current)
        if amount == 15000:
            old = current
    assert prices.price_issues(tmp_path, old) == {"test": prices.STALE_QUOTE}


@pytest.mark.usefixtures("csv_mirror")
def test_price_guard_cannot_mask_a_new_edit_after_undo(tmp_path):
    with ready(tmp_path, read_by=identify.BY_HAND) as api:
        note = api.update_card("test", {"note": "earlier"})
        owner = api.update_card("test", {"price_ungraded": "12"})
        edit_guide(tmp_path, price_ungraded="4.50")
        activity.undo(api, {"id": owner["activity_id"]})
        columns, rows = app.read_catalogue(tmp_path)
        rows[0]["price_ungraded"] = "99.00"
        app.write_catalogue(tmp_path, columns, rows)
        with pytest.raises(app.ApiError, match="changed"):
            activity.undo(api, {"id": note["activity_id"]})
        assert catalogue(tmp_path) == rows


@pytest.mark.usefixtures("csv_mirror")
def test_withdrawn_csv_and_later_return_never_require_a_catalogue_write(tmp_path):
    with ready(tmp_path, read_by=identify.BY_HAND) as api:
        guide = tmp_path / pricedb.GUIDE_FILE
        known = catalogue(tmp_path)
        original = guide.read_bytes()
        guide.unlink()
        assert no_credit(api)["price_note"] == prices.STALE_QUOTE
        guide.write_bytes(original)
        assert exported(api)[0]["est_net_gain"] == "115.00"
        assert catalogue(tmp_path) == known


def test_adapter_outlier_keeps_only_the_verified_lower_prices(tmp_path):
    app.write_catalogue(tmp_path, [], [card()])
    (tmp_path / pricedb.GUIDE_FILE).write_text(",".join(pricedb.GUIDE_COLUMNS) + "\n" + "".join(
        f"1996,TOPPS,{n},PLAYER,1,,,,8,,list,2026-01-10\n" for n in range(100, 140)))
    reply = TOPPS | {"loose-price": 100, "graded-price": 40000, "psa-10-price": 90000}
    assert pricedb.sync_from_api(tmp_path, token="fixture", fetch=lambda *_: reply, pause=0) == (1, 1)
    row, = catalogue(tmp_path)
    assert "left out" in row["price_note"] and row["price_psa8"] == "150.00"
    assert not prices.price_issues(tmp_path, [row])
    copy = row | {"price_psa10": "900.00"}
    copy["price_binding"] = prices._binding(copy)
    assert prices.price_issues(tmp_path, [copy]) == {"test": prices.STALE_QUOTE}


@pytest.mark.parametrize("credit", [True, False])
@pytest.mark.usefixtures("csv_mirror")
def test_legacy_raw_quote_never_inherits_the_rest_of_the_ladder(tmp_path, credit):
    with ready(tmp_path) as api:
        columns, rows = app.read_catalogue(tmp_path)
        row, = rows
        product = "price guide: ALEX SMITH #250"
        assert row["price_product"].startswith(product + " (base, ")
        row.update(price_product=row["price_product"] if credit else product, price_psa8="", price_binding="")
        app.write_catalogue(tmp_path, columns, rows)
        assert not prices.price_issues(tmp_path, rows)
        view, = api.state()["cards"]
        assert view["price_ungraded"] == "10.00" and not view["price_psa8"]
        assert not view["grading_gain"] and not view["worth_grading"]
        assert catalogue(tmp_path) == rows
        for change in ({"price_ungraded": "9.99"}, {"price_product": product + " (other)"},
                       {"price_note": "different"}, {"price_dearest": "10.00"},
                       {"price_psa9": "50"}, {"price_psa9": "bad"}, {"price_binding": "review"}):
            other = row | change
            issues = prices.price_issues(tmp_path, [other])
            assert prices.unconfirmed_price(prices.checked_quote(other, issues))
        edit_guide(tmp_path, price_ungraded="9.99")
        assert prices.price_issues(tmp_path, rows) == {"test": prices.STALE_QUOTE}
        edit_guide(tmp_path, withdraw=True)
        assert prices.price_issues(tmp_path, rows) == {"test": prices.STALE_QUOTE}


@pytest.mark.usefixtures("csv_mirror")
def test_a_second_printing_requires_a_new_price_even_when_raw_matches(tmp_path):
    with ready(tmp_path):
        row, = catalogue(tmp_path)
        row.update(price_product="price guide: ALEX SMITH #250", price_psa8="", price_binding="")
        guide = tmp_path / pricedb.GUIDE_FILE
        with guide.open() as stream:
            entry, = csv.DictReader(stream)
        with guide.open("a", newline="") as stream:
            csv.DictWriter(stream, pricedb.GUIDE_COLUMNS).writerow(
                entry | {"player": "ALEX SMITH (RED)", "price_ungraded": "22"})
        assert prices.price_issues(tmp_path, [row])
