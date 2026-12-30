"""A page dispute blocks manual identity, pricing and grading across suspended copies."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    dashboard,
    duplicates,
    evidence_checks,
    identify_media,
    inbox,
    miscut,
    prices,
)
from test_identify_ownership import _forbid_hardware
from test_identity_page_review import READING, SUBJECT, make_unread
from test_set_page_review import _by_id, _open_app
from test_suspended_prices import CLEAN, OWNER, PEER, suspended


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    _forbid_hardware(monkeypatch)
    monkeypatch.setattr(app, "measured_row", app_cards.measured_row)


def suspended_dispute(lib, *, delayed=False):
    saved = suspended(lib, delayed=delayed)
    columns, rows = app.read_catalogue(lib)
    next(row for row in rows if row["card_id"] == PEER)["second_look"] = duplicates.SECOND_LOOK_REVIEW
    app.write_catalogue(lib, columns, rows)
    return saved


@pytest.mark.parametrize("linked", [False, True])
def test_manual_identity_cannot_retire_a_page_dispute(tmp_path, linked):
    cid = OWNER if linked else SUBJECT
    path, _ = (suspended_dispute if linked else make_unread)(tmp_path)
    changes = {"player": "EDITED PLAYER"} if linked else READING
    with closing(_open_app(tmp_path)) as api:
        before = app.read_catalogue(tmp_path)
        assert cid in identify_media.disputed_pages(tmp_path, before[1])
        with pytest.raises(app.ApiError, match="original") as error:
            api.update_card(cid, changes)
        assert error.value.status == 409
        assert app.read_catalogue(tmp_path) == before
        if not linked:
            entry = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == cid)
            assert entry["page_dispute"] and not entry["can_read"]
        path.unlink()
        api.update_card(cid, changes)
        assert _by_id(tmp_path)[cid]["player"] == changes["player"]


@pytest.mark.parametrize("route", ["identity", "miscut"])
def test_new_page_dispute_rolls_back_local_guide_and_edit(tmp_path, monkeypatch, route):
    cid, seed = (OWNER, suspended_dispute) if route == "miscut" else (SUBJECT, make_unread)
    path, restored = seed(tmp_path, delayed=True)
    commit = activity.commit
    fired = []

    def change_pages(*args, **kwargs):
        path.write_bytes(restored)
        fired.append(True)
        return commit(*args, **kwargs)

    with closing(_open_app(tmp_path)) as api:
        if route == "miscut":
            api.update_card(cid, {"miscut": miscut.MARKED})
        before = app.read_catalogue(tmp_path)
        assert not _by_id(tmp_path)[cid]["price_ungraded"]
        monkeypatch.setattr(activity, "commit", change_pages)
        with pytest.raises(app.ApiError, match="original") as error:
            api.update_card(cid, {"miscut": ""} if route == "miscut" else READING)
        assert error.value.status == 409 and fired
        assert cid in identify_media.disputed_pages(tmp_path, before[1])
        assert app.read_catalogue(tmp_path) == before


@pytest.mark.parametrize("via", ["direct", "linked"])
def test_later_and_resume_do_not_confirm_disputed_identity(tmp_path, via):
    if via == "linked":
        suspended_dispute(tmp_path)
    else:
        make_unread(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        before = app.read_catalogue(tmp_path)
        for action in ("later", "resume"):
            item = next(i for i in api.state()["home"]["inbox"]["items"] if i["card_id"] == SUBJECT)
            assert item["later"] == (action == "resume")
            inbox.update(api, dict(action=action, card_id=SUBJECT, version=item["version"],
                                   library_key=dashboard.source(tmp_path)["key"]))
            assert app.read_catalogue(tmp_path) == before
            assert evidence_checks.problem(tmp_path, before[1], SUBJECT, grading=True) == "pair"


def test_suspended_owner_never_exports_a_disputed_price_or_grade(tmp_path):
    path, data = suspended_dispute(tmp_path, delayed=True)
    prices.price_library(tmp_path, redo=True)
    assert _by_id(tmp_path)[OWNER]["price_ungraded"] == "1.00"
    path.write_bytes(data)
    rows = app.read_catalogue(tmp_path)[1]
    for grading in (False, True):
        holds = evidence_checks.holds(tmp_path, rows, grading=grading)
        assert holds[OWNER] == holds[PEER] == "pair" and CLEAN not in holds
        assert evidence_checks.problem(tmp_path, rows, OWNER, grading=grading) == "pair"
    with closing(_open_app(tmp_path)) as api:
        # A non-identity change remains available and returns the same holds as the full state.
        result = api.update_card(OWNER, {"kept_apart": "yes"})
        owner = next(c for c in api.state()["cards"] if c["card_id"] == OWNER)
        for card in (result, owner):
            assert card["price_unconfirmed"] and not card.get("price_ungraded") and not card.get("scan_grade")
        before = app.read_catalogue(tmp_path)
        with pytest.raises(app.ApiError):
            api.measure_card(OWNER)
        assert app.read_catalogue(tmp_path) == before
        assert _by_id(tmp_path)[OWNER]["price_ungraded"] == "1.00"
        path.unlink()
        restored = api.update_card(OWNER, {"kept_apart": ""})
        assert restored["price_ungraded"] == "1.00" and not restored.get("price_unconfirmed")
        assert api.measure_card(OWNER)["scan_grade"]


def test_deferring_only_hides_the_current_page_dispute(tmp_path):
    path, _ = make_unread(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        def issue():
            return next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == SUBJECT)

        assert issue()["page_dispute"]
        inbox_item = next(i for i in api.state()["home"]["inbox"]["items"] if i["card_id"] == SUBJECT)
        inbox.update(api, dict(action="later", card_id=SUBJECT, version=inbox_item["version"],
                               library_key=dashboard.source(tmp_path)["key"]))
        assert issue()["status"] == "later" and not issue()["can_read"]
        path.unlink()
        assert not issue().get("page_dispute") and issue()["status"] != "later"
