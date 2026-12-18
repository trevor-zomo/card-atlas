"""The same card is never counted twice, even when several tools could act on it."""

import pytest

from card_grading import activity, app, capture, catalogue, inbox, measurement_review


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    common = dict(batch="One", scanned_at="old", status="ok", front_file="a.jpg", back_file="b.jpg")
    rows = [
        dict(card_id="a", card_code="A"),
        dict(card_id="d", card_code="A", same_as="a"),
        dict(card_id="hidden", card_code="A", duplicate="rescan", same_as="a"),
        dict(card_id="new", second_look="review"),
        dict(card_id="pending", identify_note="Check year", same_as="a"),
        dict(card_id="repair", card_code="B", back_file=""),
        dict(card_id="pair", identify_note="Check name", same_as="a", capture_checks='[{"code":"pair","side":""}]'),
        dict(card_id="urgent", card_code="C"),
        dict(card_id="waiting", batch="Two"),
    ]
    app.write_catalogue(tmp_path, [], [common | row for row in rows])

    def queue(db):
        for cid in ("pair", "urgent", "d"):
            measurement_review.save_record(db, cid, dict(stamp="old", reason="Check corner", priority=0))

    catalogue.commit_review(tmp_path, queue)
    return app.CardApp(tmp_path)


def request(api, cid, action="later"):
    home = api.state()["home"]
    item = next(i for i in home["inbox"]["items"] if i["card_id"] == cid)
    return dict(library_key=home["source"]["key"], action=action, card_id=cid, version=item["version"])


def test_exclusive_order_and_defer_relaunch(api):
    state = api.state()
    before = state["home"]["inbox"]
    expected = [("pair", "pair"), ("new", "match"), ("pending", "identity"), ("d", "duplicate"),
                ("urgent", "rescan"), ("waiting", "waiting"), ("repair", "missing")]
    assert [(i["card_id"], i["kind"]) for i in before["items"]] == expected
    assert before["identified"] == 4
    for cid in ("pair", "urgent", "new", "d", "waiting"):
        req = request(api, cid)
        with pytest.raises(app.ApiError, match="library changed"):
            inbox.update(api, req | {"library_key": "elsewhere"})
        inbox.update(api, req)
        other = app.CardApp(api.library)
        assert next(i for i in other.state()["home"]["inbox"]["items"] if i["card_id"] == cid)["later"]
        with pytest.raises(app.ApiError, match="review changed"):
            inbox.update(api, req)
        inbox.update(other, request(other, cid, "resume"))
    assert [(i["card_id"], i["kind"]) for i in api.state()["home"]["inbox"]["items"]] == expected


def test_per_load_resume_is_shared_and_optimistic(api):
    home = api.state()["home"]
    key = next(load["id"] for load in home["loads"] if load["batch"] == "Two")
    req = dict(action="pause", load_id=key, library_key=home["source"]["key"], version=home["inbox"]["resume_version"])
    inbox.update(api, req)
    assert app.CardApp(api.library).state()["home"]["inbox"]["resume"] == key
    with pytest.raises(app.ApiError, match="review changed"):
        inbox.update(api, req | {"load_id": ""})
    api.delete_card("waiting")
    assert not api.state()["home"]["inbox"]["resume"]


def test_both_copies_are_checked_and_new_issue_surfaces_even_after_defer(api):
    inbox.update(api, request(api, "d"))
    state = api.state()
    cards = {r["card_id"]: r for r in state["cards"]}
    req = dict(card_ids=["d"], _versions={"d": cards["d"]["edit_version"]}, library_key=state["home"]["source"]["key"],
               duplicate="copy", comparison={"a": cards["a"]["edit_version"]})
    api.update_card("a", {"value": "50"})
    with pytest.raises(app.ApiError, match="changed"):
        api.confirm_duplicates(req)
    updated = api.state()["cards"][0]
    assert api.confirm_duplicates(req | {"comparison": {"a": updated["edit_version"]}}) == {"changed": 1}
    new = next(i for i in api.state()["home"]["inbox"]["items"] if i["card_id"] == "d")
    assert new["kind"] == "rescan" and not new["later"]
    event = activity.recent(api.library)["items"][0]
    activity.undo(api, {"id": event["id"]})
    assert next(i for i in api.state()["home"]["inbox"]["items"] if i["card_id"] == "d")["later"]
