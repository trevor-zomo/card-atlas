"""One page conflict must reach every screen, even after a previous warning was deferred."""

import json
from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, cleanup, dashboard, duplicates, identity_review, inbox, repairs
from test_disputed_manual_edits import OWNER, PEER, suspended_dispute
from test_identify_ownership import _forbid_hardware
from test_set_page_review import _open_app


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    _forbid_hardware(monkeypatch)


def item(rows, cid=OWNER):
    return next(r for r in rows if r["card_id"] == cid)


def tile(api):
    return item(api.state()["home"]["inbox"]["items"])


def defer(api):
    shown = tile(api)
    inbox.update(api, dict(action="later", card_id=OWNER, version=shown["version"],
                           library_key=dashboard.source(api.library)["key"]))
    later = tile(api)
    assert later["later"]
    return later


def linked_problem(lib, *, identified):
    path, data = suspended_dispute(lib, delayed=True)
    cols, rows = app.read_catalogue(lib)
    if not identified:
        item(rows).update(card_code="", player="", year="", brand="", card_number="", read_by="")
    for i, name in enumerate(("rf", "rb", "xf", "yf", "yb")):
        Image.new("RGB", (300, 420), (40 + 10 * i, 125, 130)).save(lib / f"images/{name}.jpg")
    defaults = dict(batch="Box1", status="ok", sides="checked", dpi="600")
    rows.extend([
        dict(defaults, card_id="R1", front_file="images/rf.jpg", back_file="images/rb.jpg",
             duplicate=duplicates.RESCAN, same_as=OWNER),
        dict(defaults, card_id="X1", front_file="images/xf.jpg", back_file="images/rb.jpg"),
        dict(defaults, card_id="Y1", front_file="images/yf.jpg", back_file="images/yb.jpg"),
    ])
    app.write_catalogue(lib, cols, rows)
    return path, data


def test_disputed_original_reaches_confirmed_card_inbox_cleanup_and_repair(tmp_path):
    suspended_dispute(tmp_path)
    with closing(_open_app(tmp_path)) as api:
        state = api.state()
        assert OWNER not in {r["card_id"] for r in state["identity_queue"]["items"]}
        detail = repairs.detail(api, OWNER)
        current = state["home"]["cleanup"]["current"]
        assert current["card_id"] == OWNER
        for record in (item(state["cards"]), item(state["cards"], PEER),
                       tile(api), current["scan"], detail["card"]):
            assert record["page_dispute"] and record["shared_image"]
            assert not record.get("shared_retake")
        assert detail["suggestion"] is None


def test_identified_owner_reopens_when_another_face_of_the_rescan_becomes_shared(tmp_path):
    linked_problem(tmp_path, identified=True)
    with closing(_open_app(tmp_path)) as api:
        state = api.state()
        detail = repairs.detail(api, OWNER)
        for record in (item(state["cards"]), item(state["cards"], "R1"), tile(api), detail["card"]):
            assert record["shared_image"] and "R1 back" in record["shared_faces"]
            assert not record.get("page_dispute")
        assert not item(state["cards"], "Y1").get("shared_image")
        old = defer(api)
        cols, rows = app.read_catalogue(tmp_path)
        item(rows, "Y1")["front_file"] = "images/rf.jpg"
        app.write_catalogue(tmp_path, cols, rows)
        now = tile(api)
        assert not now["later"] and now["version"] != old["version"]
        assert "R1 front" in now["shared_faces"]


def test_dispute_supersedes_linked_image_deferral_without_losing_either_warning(tmp_path):
    path, data = linked_problem(tmp_path, identified=False)
    with closing(_open_app(tmp_path)) as api:
        defer(api)
        assert identity_review.detail(api, OWNER)["status"] == "later"
        path.write_bytes(data)
        state = api.state()
        assert not item(state["home"]["inbox"]["items"])["later"]
        for record in (item(state["identity_queue"]["items"]), identity_review.detail(api, OWNER)):
            assert record["status"] == "review" and record["page_dispute"]
            assert record["shared_image"] and "R1 back" in record["shared_faces"]
            assert not record["can_read"]
        defer(api)
        assert identity_review.detail(api, OWNER)["status"] == "later"
        path.unlink()
        assert not tile(api)["later"]
        assert not identity_review.detail(api, OWNER).get("page_dispute")


def test_restored_dispute_invalidates_cleanup_skip(tmp_path):
    path, data = suspended_dispute(tmp_path, delayed=True)
    cols, rows = app.read_catalogue(tmp_path)
    item(rows)["capture_checks"] = json.dumps([{"code": "pair", "side": ""}])
    app.write_catalogue(tmp_path, cols, rows)
    with closing(_open_app(tmp_path)) as api:
        before = api.state()["home"]["cleanup"]
        cleanup.update(api, dict(action="start", version=before["version"]))
        started = api.state()["home"]["cleanup"]
        assert started["current"]["card_id"] == OWNER
        cleanup.update(api, dict(action="skip", version=started["version"]))
        skipped = api.state()["home"]["cleanup"]
        assert skipped["skipped"] == 1
        path.write_bytes(data)
        current = api.state()["home"]["cleanup"]
        assert current["skipped"] == 0
        assert current["current"]["scan"]["page_dispute"]
        assert current["current"]["card_id"] == OWNER
        with pytest.raises(app.ApiError):
            cleanup.update(api, dict(action="skip", version=skipped["version"]))
