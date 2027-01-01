"""Undo and older catalogues cannot resurrect a disputed price in a grading decision."""

import sqlite3
from contextlib import closing

import pytest

from card_grading import activity, app, grading_center, identify, pricedb, prices, rescan_center, sets
from test_api_product_conflicts import card, catalogue, held, second_set
from test_grading_center import act, inspect
from test_import_product_conflicts import source
from test_submission_evidence import exported, sample, saved


def ready(folder, **changes):
    sets.add_set(folder, "1996", "Topps", ["Alex Smith #250|10|||150"], "base")
    row = sample("test") | card() | {"price_product": "", "price_psa8": "", "price_ungraded": ""} | changes
    with saved(folder, [row]):
        assert prices.price_library(folder)[1] == 1
    return closing(app.CardApp(folder, "", ""))


def no_credit(api):
    state = api.state()
    current, = state["cards"]
    assert not current["grading_gain"] and not current["worth_grading"]
    assert current["edit_version"] == activity.version(catalogue(api.library)[0])
    assert state["submission"]["net"] == "-25.00" and state["totals"]["value"] == "0.00"
    decision, = exported(api)
    assert decision["submission_note"] and not decision["judged_price"] and not decision["est_net_gain"]
    return current


def test_undo_cannot_select_the_old_series_after_guide_import(tmp_path):
    with ready(tmp_path) as api:
        assert api.state()["submission"]["net"] == "115.00"
        pricedb.import_pricecharting_csv(tmp_path, source(tmp_path))
        event = activity.history(tmp_path)["items"][0]
        assert event["can_undo"] and event["kind"] == "prices"
        no_credit(api)
        activity.undo(api, {"id": event["id"]})
    with closing(app.CardApp(tmp_path, "", "")) as api:
        no_credit(api)
        held(catalogue(tmp_path)[0])
        api.update_card("test", {"brand": "TOPPS CHROME"})
        assert catalogue(tmp_path)[0]["read_by"] == identify.BY_HAND
        assert exported(api)[0]["judged_price"] == "160.00"


@pytest.mark.parametrize("source_changed", ["new_series", "unreadable"])
def test_saved_price_held_in_all_views_without_mutating_the_catalogue(tmp_path, monkeypatch, capsys, source_changed):
    with ready(tmp_path) as api:
        before = catalogue(tmp_path)
        if source_changed == "new_series":
            second_set(tmp_path)   # lists changed but the card has not been refreshed
        else:
            def unavailable(*args, **kwargs):
                raise sqlite3.OperationalError("temporarily unavailable")

            monkeypatch.setattr(prices, "_listing_issue", unavailable)
        current = no_credit(api)
        assert current["price_unconfirmed"] and current["price_note"]
        receipt = api._card_result(before[0], before)
        assert receipt["price_note"] == current["price_note"] and not receipt["grading_gain"]
        monkeypatch.setattr(prices, "price_library", lambda *a, **kw: (0, 0))
        prices.main(["--library", str(tmp_path)])
        assert "+$115" not in capsys.readouterr().out
        assert catalogue(tmp_path) == before
        api.update_card("test", {"price_ungraded": "20", "price_psa8": "95"})
        assert exported(api)[0]["est_net_gain"] == "50.00"


def test_explicit_set_remains_eligible_after_a_second_series_arrives(tmp_path):
    with ready(tmp_path, read_by=identify.BY_HAND) as api:
        second_set(tmp_path)
        assert exported(api)[0]["est_net_gain"] == "115.00"


@pytest.mark.parametrize("fault", ["replacement", "intermittent", "bad_revision"])
@pytest.mark.usefixtures("csv_mirror")
def test_unavailable_guide_cannot_hide_a_competing_product(tmp_path, monkeypatch, fault):
    with ready(tmp_path) as api:
        guide = tmp_path / pricedb.GUIDE_FILE
        guide.write_text("year,brand,card_number,player,price_ungraded,source,as_of\n"
                         "1996,Topps,250,ALEX SMITH,10,base,2026-10-01\n"
                         "1996,Topps Chrome,250,ALEX SMITH,150,chrome,2026-10-01\n")
        assert pricedb.ensure_synced(tmp_path)
        rows = catalogue(tmp_path)
        assert "Chrome" in prices.price_issues(tmp_path, rows)["test"]
        data = guide.read_bytes()
        sync = pricedb.ensure_synced
        changes = []

        def interrupted(*args, **kwargs):
            if fault == "intermittent" and kwargs.get("sync_checklist") is False:
                raise pricedb.PriceDbError("temporary read error")
            success = sync(*args, **kwargs)
            if fault == "replacement" and not changes and not kwargs:
                guide.write_text("unfinished CSV\nmissing headers\n")
                changes.append(True)
            return success

        with monkeypatch.context() as patch:
            patch.setattr(pricedb, "ensure_synced", interrupted)
            if fault == "bad_revision":
                patch.setattr(pricedb, "revision", lambda _: ())
            assert prices.price_issues(tmp_path, rows) == {"test": prices.CHECK_QUOTE}
            no_credit(api)
            assert not api._card_result(rows[0], rows)["grading_gain"]
        if fault == "replacement":
            assert changes
            guide.write_bytes(data)
        assert "Chrome" in prices.price_issues(tmp_path, rows)["test"]
        assert catalogue(tmp_path) == rows


def test_old_inexpensive_quote_cannot_clear_a_disputed_copy_for_the_feeder(tmp_path):
    options = {"batch": "Box", "second_look": True, "rescan_target": "test"}
    with ready(tmp_path, triage="") as api:
        settings = api.settings() | {"keep_value": 500, "min_gain": 500}
        assert rescan_center.prepare(tmp_path, options, feeder_settings=settings)["second_look"]
        second_set(tmp_path)
        with pytest.raises(app.ApiError, match="out of the rollers"):
            rescan_center.prepare(tmp_path, options, feeder_settings=settings)
        with pytest.raises(app.ApiError, match="out of the feeder"):
            rescan_center.check_closer(tmp_path, {"closer_ids": ["test"], "second_look": True}, settings)
        assert rescan_center.prepare(tmp_path, options)["second_look"]  # unused images can still be imported


def test_price_refresh_cannot_consult_an_adapter_if_local_comparisons_fail(tmp_path, monkeypatch):
    with ready(tmp_path):
        saved_rows = catalogue(tmp_path)
        sync = pricedb.ensure_synced

        def intermittent(*args, **kwargs):
            if kwargs.get("sync_checklist") is False:
                raise pricedb.PriceDbError("intermittent guide failure")
            return sync(*args, **kwargs)

        monkeypatch.setattr(pricedb, "ensure_synced", intermittent)
        with pytest.raises(pricedb.PriceDbError, match="Check the local price guide"):
            pricedb.sync_from_api(tmp_path, token="fixture", only_missing=False,
                                  fetch=lambda *_: pytest.fail("no adapter call"))
        assert catalogue(tmp_path) == saved_rows


@pytest.mark.parametrize("when", ["before", "during"])
def test_changed_guide_invalidates_queue_even_after_confirming_the_draft(tmp_path, monkeypatch, when):
    with ready(tmp_path, triage="") as api:
        state = inspect(api, act(api), "test")
        state = act(api, state, "costs", budget=3000, shipping=0, insurance=0)
        draft = act(api, state, "propose", card_ids=["test"])
        assert draft["plan"]["can_queue"]
        old = catalogue(tmp_path)
        history = activity.history(tmp_path)
        record = activity._event

        def replace(*args, **kwargs):
            record(*args, **kwargs)
            second_set(tmp_path)

        if when == "before":
            second_set(tmp_path)
        else:
            monkeypatch.setattr(activity, "_event", replace)
        with pytest.raises(app.ApiError, match=grading_center.STALE):
            act(api, draft, "queue", card_ids=["test"], confirmed=True)
        assert catalogue(tmp_path) == old and not exported(api)
        assert activity.history(tmp_path) == history
        assert not act(api)["plan"]["can_queue"]
