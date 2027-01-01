"""Each choice and each preview belongs to the actual scan group that was displayed."""

import pytest
from PIL import Image

import test_quick_review
from card_grading import activity, app, capture, printed_clues, quick_review
from test_quick_review import request
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls

api = test_quick_review.api


def _view(api, group):
    item = next(i for i in group["items"] if i["card_id"] == "0")
    return dict(card_id="0", version=item["version"], library_key=app.dashboard.source(api.library)["key"])


def _link(api):
    columns, rows = app.read_catalogue(api.library)
    rows[3].update(duplicate="rescan", same_as="0")
    app.write_catalogue(api.library, columns, rows)


def _change(api, change):
    if change == "add":
        _link(api)
        return
    if change == "note":
        columns, rows = app.read_catalogue(api.library)
        rows[3]["note"] = "Inspect edge again"
        app.write_catalogue(api.library, columns, rows)
        return
    path = api.library / "images/3_back.jpg"
    if change == "kept":
        path = api.library / capture.ORIGINALS_DIR / "0_back.jpg"
        path.parent.mkdir(exist_ok=True)
    Image.new("RGB", (240, 320), "blue").save(path)


@pytest.mark.parametrize("stage", ["confirm", "show", "finish", "open"])
@pytest.mark.parametrize("change", ["add", "note", "kept", "peer"])
def test_a_changed_review_group_never_inherits_confirmation(api, monkeypatch, stage, change):
    if change != "add":
        _link(api)
    monkeypatch.setattr(printed_clues, "_ocr", lambda *_: [])
    group = request(api, "start", size=25)
    group = request(api, "mark", group, choice="confirm", card_id="1")
    options = _view(api, group)
    if stage in ("open", "finish"):
        group = request(api, "mark", group, choice="confirm", card_id="0")
    _change(api, change)
    before = app.read_catalogue(api.library), activity.history(api.library)
    if stage == "open":
        revised = request(api, "open")
        marks = {item["card_id"]: item["choice"] for item in revised["items"]}
        assert marks.get("0", "") == "" and marks["1"] == "confirm"
    else:
        with pytest.raises(app.ApiError) as error:
            if stage == "show":
                quick_review.scans(api, options)
            elif stage == "confirm":
                request(api, "mark", group, card_id="0", choice="confirm")
            else:
                request(api, "finish", group, choices={"0": "confirm", "1": "confirm"})
        assert error.value.status == 409
        assert quick_review._load(api.library) == group
    assert (app.read_catalogue(api.library), activity.history(api.library)) == before


def test_a_changed_face_cannot_enter_the_cache_under_an_old_version(api, monkeypatch):
    group = request(api, "start", size=10)
    options = _view(api, group)
    path = api.library / "images/0_front.jpg"
    saved = path.read_bytes()
    face = printed_clues.face
    called = []

    def switch(path, *args, **kwargs):
        if not called:
            called.append(True)
            Image.new("RGB", (240, 320), "red").save(path)
        return face(path, *args, **kwargs)

    monkeypatch.setattr(printed_clues, "_ocr", lambda *_: [])
    monkeypatch.setattr(printed_clues, "face", switch)
    with pytest.raises(app.ApiError) as error:
        quick_review.scans(api, options)
    assert called and error.value.status == 409
    path.write_bytes(saved)
    assert set(quick_review.scans(api, options)) == {"front", "back"}


def test_refresh_cannot_pass_a_later_implicit_original_to_commit(api, monkeypatch):
    _link(api)
    group = request(api, "start", size=10)
    group = request(api, "mark", group, card_id="0", choice="confirm")
    before = app.read_catalogue(api.library), activity.history(api.library)
    original = quick_review._items
    changed = []

    def replace_after_refresh(*args, **kwargs):
        result = original(*args, **kwargs)
        _change(api, "kept")
        changed.append(True)
        return result

    monkeypatch.setattr(quick_review, "_items", replace_after_refresh)
    with pytest.raises(app.ApiError) as error:
        request(api, "finish", group, choices={"0": "confirm"})
    assert changed and error.value.status == 409
    assert quick_review._load(api.library) == group
    assert (app.read_catalogue(api.library), activity.history(api.library)) == before
