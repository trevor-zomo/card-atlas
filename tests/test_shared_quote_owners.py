"""Quotes and in-hand warnings require a physical pair across the whole library."""

from contextlib import closing

import pytest

from card_grading import activity, app, evidence_checks, pricedb, prices, sets, specimens
from card_grading.app_settings import ApiError
from test_api_product_conflicts import TOPPS, card, catalogue, prepare
from test_guide_quote_recheck import edit_guide
from test_restored_quotes import ready


def collision(folder, *, linked=False):
    row, *existing = catalogue(folder)
    target = row["card_id"]
    rows = [row]
    if linked:
        target = "another-pass"
        rows.append(existing[0] if existing else second_pass(row))
    rows.append(card("other", batch="Later", back_file=rows[-1]["front_file"]))
    app.write_catalogue(folder, [], rows)
    current = catalogue(folder)
    assert activity.shared_images(folder, current) == {target, "other"}
    assert evidence_checks.holds(folder, current) == {r["card_id"]: "pair" for r in current}
    return current


def second_pass(row):
    return card("another-pass", duplicate="rescan", same_as=row["card_id"], front_file="images/pass.jpg")


def test_undo_refuses_a_changed_link_before_rechecking_quotes(tmp_path):
    with ready(tmp_path) as api:
        entry = api.update_card("test", {"price_ungraded": "7.77"})
        before = collision(tmp_path, linked=True)
        with pytest.raises(ApiError, match="scans changed"):
            activity.undo(api, {"id": entry["activity_id"]})
        assert catalogue(tmp_path) == before


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("mirror", [False, True])
def test_undo_rechecks_surviving_rows_before_restoring_guide_quote(tmp_path, linked, mirror, monkeypatch):
    if mirror:
        monkeypatch.setenv("CARD_GRADING_CSV_MIRROR", "1")
    with ready(tmp_path) as api:
        if linked:
            original, = catalogue(tmp_path)
            app.write_catalogue(tmp_path, [], [original, second_pass(original)])
        entry = api.update_card("test", {"price_ungraded": "7.77"})
        if mirror:
            edit_guide(tmp_path, price_ungraded="32")
        else:
            sets.add_set(tmp_path, "1996", "Topps", ["Alex Smith #250|32|||150"], "base")
        before = collision(tmp_path, linked=linked)
        activity.undo(api, {"id": entry["activity_id"]})
    row, *remaining = catalogue(tmp_path)
    assert remaining == before[1:]
    assert row["price_binding"] == "review" and row["price_note"] == prices.PAIR_QUOTE
    assert row["price_ungraded"] != "32.00"
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert api.state()["totals"]["value"] == "0.00"


@pytest.mark.parametrize("linked", [False, True])
def test_single_view_and_feeder_check_all_image_owners(tmp_path, linked):
    with ready(tmp_path, triage="", own_grade="", condition_grade="") as api:
        rows = collision(tmp_path, linked=linked)
        row = rows[0]
        projected = next(r for r in api.state()["cards"] if r["card_id"] == "test")
        assert projected["feeder_hold"] == prices.CHECK_QUOTE
        assert api._card_result(row, rows)["feeder_hold"] == prices.CHECK_QUOTE
        assert specimens.handling_holds(tmp_path, rows, settings=api.settings(),
                                        selected={"test"})["test"] == prices.CHECK_QUOTE
        assert prices.price_issues(tmp_path, rows)["test"] == prices.PAIR_QUOTE
        assert catalogue(tmp_path) == rows


def test_collision_on_confirmed_rescan_retires_original_price_only(tmp_path):
    with ready(tmp_path):
        rows = collision(tmp_path, linked=True)
        for row in rows:
            if row["card_id"] == "test":
                assert prices.price_row(row, tmp_path)
                assert not row["price_product"] and not row["price_ungraded"]
        assert prices.price_library(tmp_path, batch="Box") == (0, 0)
        original, rescan, other = catalogue(tmp_path)
        assert not original["price_product"] and not original["price_ungraded"]
        assert not rescan["price_product"] and other == rows[-1]


@pytest.mark.parametrize("single", [True, False])
def test_only_retained_original_collides_with_kept_copy(tmp_path, single):
    prepare(tmp_path, card(front_original="originals/shared.jpg"),
            card("other", front_file="images/shared.jpg"))
    rows = catalogue(tmp_path)
    assert activity.shared_images(tmp_path, rows) == {"test", "other"}
    if single:
        assert not prices.price_row(rows[0], tmp_path)
    else:
        assert prices.price_library(tmp_path) == (0, 0)
    assert all(not r.get("price_product") for r in catalogue(tmp_path))


@pytest.mark.parametrize("cid", ["test", "new"])
def test_price_row_checks_new_references_before_they_are_persisted(tmp_path, cid):
    prepare(tmp_path, card(front_file="images/first.jpg"), card("other", back_file="images/shared.jpg"))
    before = catalogue(tmp_path)
    candidate = card(cid, front_file="images/shared.jpg")
    assert not prices.price_row(candidate, tmp_path)
    assert not candidate.get("price_product") and catalogue(tmp_path) == before


def test_adapter_avoids_shared_lookup_and_preserves_hand_values(tmp_path):
    prepare(tmp_path, card(front_file="images/pass.jpg"), card("other", back_file="images/pass.jpg",
            price_product=prices.BY_HAND, price_ungraded="42.00"))
    assert pricedb.sync_from_api(tmp_path, token="fixture", redo=True,
                                 fetch=lambda *_: pytest.fail("shared pair")) == (0, 0)
    first, second = catalogue(tmp_path)
    assert not first.get("price_product") and second["price_ungraded"] == "42.00"


def test_adapter_withdraws_an_already_complete_automatic_quote_even_when_no_query_is_sent(tmp_path):
    with ready(tmp_path):
        rows = collision(tmp_path)
        assert rows[0]["price_psa8"] and rows[0]["price_product"]
        assert pricedb.sync_from_api(tmp_path, token="fixture", batch="Box",
                                     fetch=lambda *_: pytest.fail("disputed pair")) == (0, 0)
        first, second = catalogue(tmp_path)
        assert not first["price_product"] and not first["price_ungraded"] and not first["price_psa8"]
        assert second == rows[-1]


def test_unconfirmed_duplicate_does_not_transfer_an_unrelated_hold(tmp_path):
    with ready(tmp_path):
        row, = catalogue(tmp_path)
        rows = [row, card("candidate", duplicate="possible", same_as="test", front_file="images/pass.jpg"),
                card("unrelated", back_file="images/pass.jpg")]
        app.write_catalogue(tmp_path, [], rows)
        assert activity.shared_images(tmp_path, rows) == {"candidate", "unrelated"}
        assert "test" not in prices.price_issues(tmp_path, rows)
        assert not prices.price_row(row, tmp_path)
        assert row["price_ungraded"] == "10.00"


def test_undo_checks_another_filesystem_name_for_the_same_image(tmp_path):
    with ready(tmp_path) as api:
        entry = api.update_card("test", {"price_ungraded": "7.77"})
        row, = catalogue(tmp_path)
        alias = "images/independent-name.jpg"
        (tmp_path / alias).hardlink_to(tmp_path / row["front_file"])
        app.write_catalogue(tmp_path, [], [row, card("second", back_file=alias)])
        activity.undo(api, {"id": entry["activity_id"]})
        first, second = catalogue(tmp_path)
        assert first["price_binding"] == "review" and first["price_note"] == prices.PAIR_QUOTE
        assert not second["price_product"]


@pytest.mark.parametrize("late", [True, False])
def test_adapter_rechecks_each_copy_before_applying_results(tmp_path, late):
    prepare(tmp_path, card(front_file="images/pass.jpg"), card("independent", front_file="images/ok.jpg"),
            card("other", batch="Later", back_file="images/other.jpg" if late else "images/pass.jpg"))

    def fetch(*args):
        if late:
            rows = catalogue(tmp_path)
            rows[-1]["back_file"] = "images/pass.jpg"
            app.write_catalogue(tmp_path, [], rows)
        return TOPPS

    assert pricedb.sync_from_api(tmp_path, token="fixture", batch="Box", fetch=fetch) == (1, 1)
    first, independent, other = catalogue(tmp_path)
    assert independent["price_ungraded"] == "10.00" and not prices.unconfirmed_price(independent)
    assert not first.get("price_product") and not other.get("price_product")
