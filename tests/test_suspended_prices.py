"""Guide amounts must follow unresolved ownership even after a rescan is suspended."""

import json
from contextlib import closing

import pytest

from card_grading import app, evidence_checks, identify, identify_media, prices
from test_identify_ownership import _forbid_hardware
from test_set_page_review import _by_id, _open_app, _setup_disputed_load

OWNER = "Box71-0001"
PEER = "Box71-0005"
CLEAN = "Box71-0002"


@pytest.fixture(autouse=True)
def no_device(monkeypatch):
    _forbid_hardware(monkeypatch)


def suspended(lib, *, delayed=False, manual=False):
    path, data = _setup_disputed_load(lib, restore_midrun=delayed)
    columns, rows = app.read_catalogue(lib)
    cards = {r["card_id"]: r for r in rows}
    for cid in [OWNER, CLEAN]:
        prices.forget_prices(cards[cid])
    if manual:
        cards[OWNER].update(price_product=prices.BY_HAND, price_ungraded="12.34")
    cards[PEER].update(rescan_moved=json.dumps([OWNER, [{"own_grade": "9"}]]), rescan_target=OWNER)
    app.write_catalogue(lib, columns, rows)
    assert (OWNER in identify_media.disputed_pages(lib, rows)) != delayed
    return path, data


@pytest.mark.parametrize("manual", [False, True])
def test_suspended_owner_cannot_get_a_guide_price_through_a_disputed_peer(tmp_path, manual):
    suspended(tmp_path, manual=manual)
    rows = _by_id(tmp_path)
    assert OWNER in prices._disputed_pairs(tmp_path, list(rows.values()))
    assert not prices.price_row(rows[OWNER], tmp_path, redo=True)
    prices.price_library(tmp_path, redo=True)
    after = _by_id(tmp_path)
    assert after[OWNER].get("price_ungraded", "") == ("12.34" if manual else "")
    assert after[CLEAN]["price_ungraded"] == "1.00"


def test_physical_confirmation_does_not_release_a_suspended_owners_disputed_page(tmp_path):
    suspended(tmp_path)
    owner = _by_id(tmp_path)[OWNER] | {"read_by": identify.BY_HAND, "read_warning": ""}
    assert not prices.price_row(owner, tmp_path, checked_pair=True)
    assert not owner.get("price_ungraded")
    assert not _by_id(tmp_path)[OWNER].get("price_ungraded")


def test_suspended_owner_projection_rechecks_pages_without_overwriting_good_amounts(tmp_path):
    path, data = suspended(tmp_path, delayed=True)
    prices.price_library(tmp_path, redo=True)
    rows = app.read_catalogue(tmp_path)[1]
    assert _by_id(tmp_path)[OWNER]["price_ungraded"] == "1.00"
    path.write_bytes(data)
    held = evidence_checks.holds(tmp_path, rows, grading=True)
    for prechecked in [None, held]:
        assert prices.price_issues(tmp_path, rows, holds=prechecked)[OWNER] == prices.PAIR_QUOTE
    with closing(_open_app(tmp_path)) as api:
        shown = {v["card_id"]: v for v in api.state()["cards"]}
        assert shown[OWNER]["price_unconfirmed"] and not shown[OWNER].get("price_ungraded")
        assert shown[CLEAN]["price_ungraded"] == "1.00"
        assert app.read_catalogue(tmp_path)[1] == rows
        path.unlink()
        restored = {v["card_id"]: v for v in api.state()["cards"]}
        assert restored[OWNER]["price_ungraded"] == "1.00"
        assert app.read_catalogue(tmp_path)[1] == rows


def test_dispute_at_commit_cannot_write_a_price(tmp_path, monkeypatch):
    from card_grading import activity

    path, data = suspended(tmp_path, delayed=True)
    before = app.read_catalogue(tmp_path)
    original = activity.commit

    def change(*args, **kwargs):
        path.write_bytes(data)
        return original(*args, **kwargs)

    monkeypatch.setattr(activity, "commit", change)
    with pytest.raises(prices.PriceError, match="changed"):
        prices.price_library(tmp_path, redo=True)
    assert app.read_catalogue(tmp_path) == before
