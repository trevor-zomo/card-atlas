"""A repair may release a checked pair in an older library without relying on an unrelated edit."""

import hashlib
from contextlib import contextmanager
from shutil import copytree

import pytest

from card_grading import activity, app, capture, page_identity
from test_folder_integrity import local as local
from test_retired_pages import pictures, rows
from test_saved_partner_evidence import add, alternative, retake


@contextmanager
def legacy_library(local, turn):
    a, b, c, d, e = pictures()
    owner = add(local, (a, b))
    other = add(local, (c, alternative(b, turn)))
    assert capture.pair_flagged(other)
    columns, current = app.read_catalogue(local.library)
    current[1].update(capture_checks="", note="")
    old = local.library.parent / "from-export"
    for name in ("images", "originals"):
        copytree(local.library / name, old / name)
    app.write_catalogue(old, list(dict.fromkeys([*columns, *app.APP_COLUMNS])), current)
    service = app.CardApp(old, "", "")
    service.reader_state = service.grader_state = local.reader_state
    try:
        yield service, owner["card_id"], other["card_id"], d, e
    finally:
        service.close()


def note(api, cid):
    result = api.update_card(cid, {"note": "Check at home", "_version": activity.version(rows(api)[0])})
    activity.undo(api, {"id": result["activity_id"]})


@pytest.mark.parametrize("when", ["none", "before", "after"])
@pytest.mark.parametrize("turn", [True, False])
def test_existing_pair_survives_without_an_unrelated_note(local, when, turn):
    with legacy_library(local, turn) as (api, first, second, d, e):
        def disputed():
            return page_identity.disputed(api.library, rows(api))

        assert disputed() == {first, second}
        if when == "before":
            note(api, first)
        original = rows(api)[0].copy()
        event = retake(api, second, "back", d)
        if when == "after":
            note(api, first)
        saved = rows(api)[0]
        assert activity.version(saved) == activity.version(original)
        assert all(saved.get(k, "") == original.get(k, "") for k in saved.keys() | original.keys())
        assert not disputed()
        untouched = api.library / original["front_original"]
        image = untouched.read_bytes()
        untouched.write_bytes(e)
        assert disputed() == {first}
        untouched.write_bytes(image)
        assert not disputed()
        activity.undo(api, {"id": event["activity_id"]})
        assert disputed() == {first, second}
        retake(api, second, "back", e)
        assert not disputed()


def test_missing_original_cannot_gain_a_receipt_from_an_old_note(local):
    with legacy_library(local, False) as (api, first, second, d, _):
        note(api, first)
        other = api.library / rows(api)[0]["front_original"]
        data = other.read_bytes()
        other.unlink()
        retake(api, second, "back", d)
        other.write_bytes(data)
        assert page_identity.disputed(api.library, rows(api)) == {first}


@pytest.mark.parametrize("change", ["front", "acquisition", "position"])
def test_repair_receipt_belongs_only_to_the_pair_present_at_review(local, change):
    with legacy_library(local, True) as (api, first, second, d, e):
        retake(api, second, "back", d)
        current = rows(api)
        good = current[0]
        assert not page_identity.disputed(api.library, current)
        if change == "front":
            source = api.library / good["front_original"]
            source.write_bytes(e)
            good["front_input_sha256"] = hashlib.sha256(e).hexdigest()
        elif change == "acquisition":
            good["scanned_at"] = "2031-03-14T15:09:27+00:00"
        else:
            good["load_id"] = "f" * 32
        assert page_identity.disputed(api.library, current) == {first}
