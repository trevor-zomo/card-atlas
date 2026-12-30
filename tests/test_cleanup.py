"""Cleanup can change the order of review, never the contents of the collection."""

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    capture,
    catalogue,
    cleanup,
    guided,
    identity_review,
    measurement_review,
    specimens,
)
from independent_faces import independent_faces

FIELDS = dict(year="1971", brand="TOPPS", card_number="690", player="BOB MOOSE")


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    monkeypatch.setattr(capture, "scan_pages", lambda *a, **kw: pytest.fail("scanner called"))
    Image.new("RGB", (240, 336), (35, 50, 72)).save(tmp_path / "test.jpg")
    Image.new("RGB", (240, 336), (83, 72, 54)).save(tmp_path / "other.jpg")
    common = dict(front_file="test.jpg", back_file="other.jpg", scanned_at="old", batch="box", status="ok")
    rows = [
        dict(card_id="read", identify_note="Check name"),
        dict(card_id="both", identify_note="Check name", capture_checks='[{"code":"pair","side":""}]'),
        dict(card_id="corners", card_code="code"),
        dict(card_id="waiting"),
        dict(card_id="hidden", duplicate="rescan", same_as="read", identify_note="Old"),
        dict(card_id="match", second_look="review", identify_note="Check"),
    ]
    cards = [independent_faces(tmp_path, common | row) for row in rows]
    assert not activity.shared_images(tmp_path, cards)
    app.write_catalogue(tmp_path, [], cards)

    def queue(db):
        for cid in ("both", "corners", "hidden", "match"):
            measurement_review.save_record(db, cid, dict(stamp="old", reason="Check corner.", priority=0, manual=True))

    catalogue.commit_review(tmp_path, queue)
    return app.CardApp(tmp_path)


def view(api):
    return api.state()["home"]["cleanup"]


def act(api, state, action):
    return cleanup.update(api, dict(action=action, version=state["version"]))["cleanup"]


def test_a_card_that_was_sent_to_psa_is_no_step(library, monkeypatch):
    monkeypatch.setattr(specimens, "sent_in", lambda *_: {"corners"})
    state = act(library, view(library), "start")
    assert (state["total"], state["counts"]) == (2, dict(pair=1, identity=1, rescan=0))


def test_order_skip_resume_and_finish_only_save_progress(library):
    api = library
    state = view(api)
    before = (api.library / "cards.csv").read_bytes()
    revision = api.library_revision()
    assert state["remaining"] == state["total"] == 3 and not state["active"]
    assert state["counts"] == dict(pair=1, identity=1, rescan=1)
    state = act(api, state, "start")
    assert api.library_revision() != revision
    assert state["active"] and state["current"]["card_id"] == "both"
    second = act(api, state, "skip")
    assert second == view(app.CardApp(api.library))
    assert second["current"]["card_id"] == "read" and second["skipped"] == 1
    with pytest.raises(app.ApiError) as exc:
        act(api, state, "skip")
    assert exc.value.status == 409 and view(api) == second
    third = act(api, second, "skip")
    assert third["current"]["scan"]["card_id"] == "corners"
    assert third["current"]["kind"] == "rescan" and third["current"]["reason"] == "Check corner."
    last = act(api, third, "skip")
    assert last["remaining"] == 0 and last["skipped"] == 3 and not last["current"]
    again = act(api, last, "revisit")
    assert again["current"] == state["current"] and again["version"] != state["version"]
    assert act(api, again, "finish")["active"] is False
    assert view(api)["total"] == 3
    assert (api.library / "cards.csv").read_bytes() == before
    assert identity_review.detail(api, "both")["check_pair"]


def test_fix_only_clears_the_actual_problem_and_undo_reopens_it(library):
    api = library
    initial = act(api, view(api), "start")
    card = next(c for c in api.state()["cards"] if c["card_id"] == "both")
    assert card["grade_review"]["action"] == "verify"
    assert "Verify the pair first" in card["grade_review"]["explanation"]["outlook"]
    assert card["review_summary"]["recommendation"] == "Check the scan pair"
    assert api.update_card("both", {"note": "Compare in person"})["grade_review"]["action"] == "verify"
    original = view(api)
    assert initial["version"] != original["version"]
    item = identity_review.detail(api, "both")
    options = dict(action="confirm", card_id="both", version=item["version"], fields=FIELDS)
    with pytest.raises(app.ApiError, match="Check that"):
        identity_review.decide(api, options)
    assert view(api) == original
    fixed = identity_review.decide(api, options | {"checked_pair": True})
    state = view(api)
    assert state["current"]["card_id"] == "both" and state["current"]["kind"] == "rescan"
    assert state["counts"] == dict(pair=0, identity=1, rescan=2)
    with pytest.raises(app.ApiError) as exc:
        act(api, original, "skip")
    assert exc.value.status == 409
    activity.undo(api, {"id": fixed["activity_id"]})
    assert view(api)["current"] == original["current"]


def test_snapshot_ignores_reused_ids_and_new_work_and_tracks_deferred_cards(library):
    api = library
    shown = act(api, view(api), "start")
    item = identity_review.detail(api, "both")
    identity_review.decide(api, dict(action="later", card_id="both", version=item["version"]))
    assert view(api)["current"]["card_id"] == "read"
    columns, rows = app.read_catalogue(api.library)
    rows[0]["scanned_at"] = "new copy"
    rows[3]["identify_note"] = "newly uncertain"
    rows[2]["measurement_revision"] = "better corners"
    app.write_catalogue(api.library, columns, rows)
    state = view(api)
    assert state["total"] == 3 and not state["current"] and state["remaining"] == state["skipped"] == 0
    assert state["added"] == 2
    with pytest.raises(app.ApiError):
        act(api, shown, "finish")
    ready = act(api, state, "finish")
    assert ready["total"] == 2 and ready["current"]["card_id"] == "read"
    assert not ready["active"] and not ready["skipped"]


def test_empty_pass_and_invalid_actions_never_create_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    api = app.CardApp(tmp_path)
    empty = view(api)
    assert empty["total"] == 0
    for action in ("start", "skip", "confirm", "finish", "revisit"):
        with pytest.raises(app.ApiError):
            act(api, empty, action)
    assert view(api) == empty


def test_only_the_current_rescan_can_start_from_cleanup(library):
    api = library
    current = act(api, view(api), "start")
    current = act(api, act(api, current, "skip"), "skip")
    request = {"action": "start", "cleanup_version": current["version"], "card_ids": ["corners"]}
    with pytest.raises(app.ApiError, match="Cleanup changed"):
        guided.update(api, request | {"card_ids": ["both"]})
    last = act(api, current, "skip")
    with pytest.raises(app.ApiError, match="Cleanup changed"):
        guided.update(api, request)
    assert not api.state()["rescan_session"]
    again = act(api, last, "revisit")
    again = act(api, act(api, again, "skip"), "skip")
    session = guided.update(api, request | {"cleanup_version": again["version"]})["session"]
    assert session["total"] == 1 and session["current"]["card_id"] == "corners"
    assert view(api)["remaining"] == 1
