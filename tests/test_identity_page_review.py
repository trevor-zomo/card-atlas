"""The device, local reader, queue and manual approval see the same disputed source pages."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    identify_media,
    identity_drafts,
    identity_review,
    local_reader,
    page_identity,
)
from test_identify_ownership import _forbid_hardware
from test_rim_holds import _archived_group
from test_set_page_review import _open_app, _setup_disputed_load

SUBJECT = "Box71-0005"
READING = dict(player="PLAYER 5", year="1971", brand="TOPPS", card_number="5")


@pytest.fixture(autouse=True)
def no_device(monkeypatch):
    _forbid_hardware(monkeypatch)


def make_unread(lib, *, delayed=False):
    path, saved = _setup_disputed_load(lib, restore_midrun=delayed)
    columns, rows = app.read_catalogue(lib)
    row = next(r for r in rows if r["card_id"] == SUBJECT)
    for key in (*app_cards.CODE_FIELDS, "card_code", "read_by", "price_product", "inherited_set",
                "read_warning", "read_front", "read_back", "price_ungraded"):
        row[key] = ""
    app.write_catalogue(lib, columns, rows)
    assert not activity.shared_images(lib, rows)
    assert (SUBJECT in identify_media.disputed_pages(lib, rows)) != delayed
    return path, saved


def item(api):
    return next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == SUBJECT)


@pytest.mark.parametrize("shared", [False, True])
def test_single_card_edits_keep_the_ownership_notice_from_the_full_library(tmp_path, shared):
    make_unread(tmp_path, delayed=shared)
    if shared:
        columns, rows = app.read_catalogue(tmp_path)
        target = next(r for r in rows if r["card_id"] == SUBJECT)
        other = next(r for r in rows if r["card_id"] != SUBJECT and r.get("front_file"))
        target["front_file"] = other["front_file"]
        app.write_catalogue(tmp_path, columns, rows)
    with closing(_open_app(tmp_path)) as api:
        def current():
            return next(r for r in api.state()["cards"] if r["card_id"] == SUBJECT)

        initial = current()
        assert initial["shared_image"]
        assert initial.get("shared_faces") if shared else initial.get("page_dispute")
        for fields in (dict(note="Check ownership"), dict(protection="manual")):
            if shared and fields.get("protection"):
                before = app.read_catalogue(tmp_path)
                with pytest.raises(app.ApiError) as err:
                    api.update_card(SUBJECT, fields)
                assert err.value.status == 409 and "Restore the saved scan" in str(err.value)
                assert app.read_catalogue(tmp_path) == before
                assert current()["shared_image"]
                continue
            saved = api.update_card(SUBJECT, fields)
            expected = current()
            assert expected["shared_image"]
            assert saved.get("shared_image") and all(saved.get(k) == expected.get(k)
                                                     for k in ("shared_faces", "page_dispute"))
            for key in ("grade_review", "review_summary", "unread", "needs_look"):
                assert saved.get(key) == expected.get(key), key


def test_rewrapped_source_has_no_read_or_quick_confirm_action(tmp_path):
    make_unread(tmp_path)
    before = app.read_catalogue(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        entry = item(api)
        assert entry["status"] == "review" and entry["check_pair"]
        assert entry["page_dispute"] and not entry["can_read"]
        assert "original" in entry["pair_hint"].lower()
        for search in ("", "#5"):
            info = identity_review.detail(api, SUBJECT, search)
            assert info["page_dispute"] and not info["can_read"]
            assert info["warning"] == entry["pair_hint"]
            assert not info["quick"] and not info["clue"] and not info["candidates"]
        with pytest.raises(app.ApiError):
            local_reader._current(api, "", {SUBJECT: entry["version"]})
        with pytest.raises(app.ApiError, match="original"):
            identity_review.read_missing(api, {"card_id": SUBJECT})
    assert app.read_catalogue(tmp_path) == before


@pytest.mark.parametrize("route", ["stage", "confirm", "device", "redo"])
def test_rewrapped_page_cannot_adopt_or_stage_an_identity(tmp_path, route):
    path, saved = make_unread(tmp_path, delayed=True)
    with closing(_open_app(tmp_path)) as api:
        shown = item(api)
        assert shown["can_read"] and not shown.get("page_dispute")
        path.write_bytes(saved)
        before = app.read_catalogue(tmp_path)
        record = identity_drafts.records(tmp_path)
        assert SUBJECT in page_identity.disputed(tmp_path, before[1])
        with pytest.raises(app.ApiError, match="original"):
            if route == "device":
                api.device_read_card(SUBJECT, READING | dict(read_by="Apple Vision"))
            elif route == "redo":
                api.device_read_card("Box99-0001", READING | dict(read_by="Apple Vision"))
            else:
                identity_review.decide(api, dict(action=route, card_id=SUBJECT, version=shown["version"],
                                                 reading=READING, fields=READING, checked_pair=True))
        assert app.read_catalogue(tmp_path) == before
        assert identity_drafts.records(tmp_path) == record


def test_archived_partner_appears_inside_commit_window(tmp_path, monkeypatch):
    path, saved = make_unread(tmp_path, delayed=True)
    original = activity.commit
    seen = []

    def change_partner(*args, **kwargs):
        seen.append(True)
        path.write_bytes(saved)
        return original(*args, **kwargs)

    monkeypatch.setattr(activity, "commit", change_partner)
    with closing(_open_app(tmp_path)) as api:
        before = app.read_catalogue(tmp_path)
        with pytest.raises(app.ApiError, match="original"):
            api.device_read_card(SUBJECT, READING | dict(read_by="Apple Vision"))
        assert seen and app.read_catalogue(tmp_path) == before
        assert SUBJECT not in identity_drafts.records(tmp_path)


def test_independent_read_remains_available(tmp_path):
    make_unread(tmp_path, delayed=True)
    with closing(_open_app(tmp_path)) as api:
        old = item(api)
        assert old["can_read"] and not old.get("page_dispute")
        api.device_read_card(SUBJECT, READING | dict(read_by="Apple Vision"))
        updated = next(r for r in app.read_catalogue(tmp_path)[1] if r["card_id"] == SUBJECT)
        assert updated["player"] == "PLAYER 5" and updated["read_by"] == "Apple Vision"


def test_linked_device_turn_refuses_reused_back_without_changing_crops(tmp_path):
    rows = _archived_group(tmp_path, "middle", "front", False)
    for row in rows:
        row["card_code"] = "1991-TOPPS-1-PLAYER"
    assert app_cards.measure_centering(tmp_path, rows, rows) == 2
    app.write_catalogue(tmp_path, list(rows[0]), rows)
    before = app.read_catalogue(tmp_path)
    assert page_identity.disputed(tmp_path, rows) == {r["card_id"] for r in rows}
    with closing(_open_app(tmp_path)) as api:
        fields = {key: rows[1][key] for key in app_cards.CODE_FIELDS}
        with pytest.raises(app.ApiError, match="original"):
            api.device_read_card(rows[1]["card_id"], fields | dict(front_rotation=180, read_by="Apple Vision"))
    assert app.read_catalogue(tmp_path) == before
    assert all(app_cards.intact_sources(tmp_path, r) for r in rows)
