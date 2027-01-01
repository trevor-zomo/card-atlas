"""Dismissing an edge or glare reminder cannot bypass a changed or disputed comparison."""

import os
from contextlib import closing

import pytest

from card_grading import activity, app, duplicates, repairs
from test_copy_positions import position, positions
from test_late_shared_ownership import _make_library
from test_repairs import card
from test_set_page_review import _open_app

CHECKS = '[{"code":"edge","side":"front"}]'


@pytest.fixture
def linked(tmp_path, monkeypatch):
    root, rows = _make_library(tmp_path, monkeypatch)
    owner, peer = rows[:2]
    owner["capture_checks"] = CHECKS
    peer.update(duplicate=duplicates.RESCAN, same_as=owner["card_id"])
    positions(monkeypatch, **{owner["card_id"]: position(1, "first"), peer["card_id"]: position(1, "repeat")})
    app.write_catalogue(root, [], rows)
    with closing(_open_app(root)) as api:
        yield api, rows


def _dispute(api, monkeypatch, mode):
    cols, items = app.read_catalogue(api.library)
    owner, peer = items[:2]
    if mode == "position":
        positions(monkeypatch, **{owner["card_id"]: position(1, "first"), peer["card_id"]: position(2, "first")})
    elif mode == "pair":
        peer["capture_checks"] = '[{"code":"pair","side":""}]'
        app.write_catalogue(api.library, cols, items)
    elif mode == "missing":
        (api.library / peer["back_file"]).unlink()
    else:
        path = api.library / peer["back_file"]
        path.unlink()
        os.link(api.library / items[2]["front_file"], path)


@pytest.mark.parametrize("mode", ["position", "pair", "missing", "shared"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_cannot_dismiss_linked_hold(linked, monkeypatch, mode, when):
    api, rows = linked
    cid = rows[0]["card_id"]
    if when == "before":
        _dispute(api, monkeypatch, mode)
    scan = repairs.detail(api, cid)["card"]
    if when == "after":
        _dispute(api, monkeypatch, mode)
    before = app.read_catalogue(api.library), activity.history(api.library)
    with pytest.raises(app.ApiError) as exc:
        repairs.dismiss_quality(api, scan)
    assert exc.value.status == 409 and not repairs.detail(api, cid)["can_dismiss"]
    assert (app.read_catalogue(api.library), activity.history(api.library)) == before


@pytest.mark.parametrize("member", [0, 1])
@pytest.mark.parametrize("when", ["display", "commit"])
def test_review_cannot_outlive_a_face(linked, monkeypatch, member, when):
    api, rows = linked
    original = app.read_catalogue(api.library), activity.history(api.library)
    detail = repairs.detail(api, rows[0]["card_id"])
    assert detail["can_dismiss"]
    path = api.library / rows[member]["back_file"]
    changed = []

    def change():
        card(3074).save(path, quality=95)
        changed.append(True)

    if when == "display":
        change()
    else:
        event = activity._event

        def late(*args, **kwargs):
            result = event(*args, **kwargs)
            if not changed:
                change()
            return result

        monkeypatch.setattr(activity, "_event", late)

    with pytest.raises(app.ApiError) as exc:
        repairs.dismiss_quality(api, detail["card"])
    assert exc.value.status == 409 and changed
    assert (app.read_catalogue(api.library), activity.history(api.library)) == original


def test_unrelated_edit_still_allows_checked_linked_photo_and_undo(linked):
    api, rows = linked
    cid = rows[0]["card_id"]
    detail = repairs.detail(api, cid)
    assert detail["can_dismiss"]
    card(399).save(api.library / rows[2]["front_file"], quality=95)
    before = app.read_catalogue(api.library)[1]
    result = repairs.dismiss_quality(api, detail["card"])
    assert result["reviewed"] and not repairs.detail(api, cid)["can_dismiss"]
    assert app.read_catalogue(api.library)[1][1:] == before[1:]
    activity.undo(api, {"id": result["activity_id"]})
    assert app.read_catalogue(api.library)[1] == before
