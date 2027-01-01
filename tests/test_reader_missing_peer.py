"""A Mac or device read needs the other passes in hand before it can change a link."""

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    catalogue,
    dashboard,
    duplicates,
    identity_drafts,
    identity_review,
    protection,
    reader_pipe,
)
from test_device_review import api as fixture_api
from test_device_review import payload, rows
from test_local_reader import plan, post
from test_local_rescan_reader import body, details, send
from test_local_rescan_reader import prepared as fixture_prepared
from test_repairs import AARON, ROSE
from test_review_archive_guards import _archive

service = fixture_api
prepared = fixture_prepared


def snapshot(api):
    root = api.library
    return (rows(api), identity_drafts.records(root), activity.recent(root), catalogue._mirror_hash(root / "cards.csv"),
            {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (root / "images").rglob("*") if p.is_file()})


def _linked(api, route, issue):
    root = api.library
    columns, cards = app.read_catalogue(root)
    owner = cards[1 if route == "pending" else 0]
    if route == "device":
        owner.update(ROSE, card_code="1975-TOPPS-320-ROSE", read_by="Mac")
    if issue == "archive":
        path, _ = _archive(root)
        peer = rows(api)[0]
        peer.update(card_code=owner.get("card_code", ""), player=owner.get("player", ""))
    else:
        peer = dict(owner, card_id="R", batch="R", scanned_at="R", front_file="images/R-front.jpg",
                    back_file="images/R-back.jpg")
        path = root / peer["back_file"]
        Image.new("RGB", (180, 280), "sienna").save(root / peer["front_file"])
        Image.new("RGB", (180, 280), "turquoise").save(path)
    peer.update(duplicate=duplicates.RESCAN, same_as=owner["card_id"], rescan_step="step-1")
    app.write_catalogue(root, columns, [*cards, peer])
    return path


@pytest.mark.parametrize("route", ["pending", "mac", "device"])
@pytest.mark.parametrize("issue", ["missing", "empty", "invalid", "archive"])
def test_broken_peer_before_request_is_not_an_acceptable_snapshot(prepared, monkeypatch, route, issue):
    api = prepared
    path = _linked(api, route, issue)
    request = body(api) if route == "pending" else plan(api) if route == "mac" else {}
    if route != "device":
        assert len(request["targets"]) == 1
    original = path.read_bytes()
    if issue == "missing":
        path.unlink()
    else:
        path.write_bytes(b"" if issue == "empty" else b"not the reviewed scan")
    old, csv = rows(api), catalogue._mirror_hash(api.library / "cards.csv")
    monkeypatch.setattr(reader_pipe, "session", lambda *a, **kw: pytest.fail("A broken peer must stop a read"))
    if route == "device":
        proof = dict(front="HANK AARON", back="HANK AARON", number="1", warning="", sure=True, twin=False)
        with pytest.raises(app.ApiError) as err:
            api.device_read_card("A", AARON | dict(read_by="Mac", evidence=proof))
        assert err.value.status == 409
    elif route == "pending":
        assert not details(api).get("local_read_version")
        assert send(api, request)[0] == 409
    else:
        assert not plan(api)["targets"]
        assert post(api, body=request)[0] == 409
    assert rows(api) == old and catalogue._mirror_hash(api.library / "cards.csv") == csv
    path.write_bytes(original)
    if route == "pending":
        assert body(api)["targets"]
    elif route == "mac":
        assert plan(api)["targets"]


@pytest.mark.parametrize("route", ["pending", "mac", "device", "review"])
@pytest.mark.parametrize("case", ["empty", "corrupt", "manual", "no-files", "legacy-back"])
def test_a_linked_reader_checks_pixels_even_on_an_ungraded_pass(prepared, route, case):
    api = prepared
    root = api.library
    _linked(api, route, "empty")
    columns, cards = app.read_catalogue(root)
    peer = next(r for r in cards if r["card_id"] == "R")
    if case == "legacy-back":
        back = root / "old-back.jpg"
        (root / peer["back_file"]).rename(back)
        peer["back_file"] = back.name
        change = back
    else:
        peer["back_file"] = ""
        change = root / peer["front_file"]
    if case == "manual":
        peer.update(protection=protection.MANUAL, rescan_step="")
    app.write_catalogue(root, columns, cards)
    group = {peer["same_as"], "R"}
    assert not identity_review.broken_reader_groups(root, cards, group)
    if route == "pending":
        assert body(api)["targets"]
    elif route == "mac":
        assert plan(api)["targets"]
    request = payload(api) if route == "review" else AARON | dict(
        read_by="Mac", evidence=dict(front="HANK AARON", back="HANK AARON", number="1",
                                     warning="", sure=True, twin=False))
    if case == "no-files":
        peer["front_file"] = ""
        app.write_catalogue(root, columns, cards)
    else:
        change.write_bytes(b"" if case == "empty" else b"not a photograph")
    before = snapshot(api)
    if route == "pending":
        assert not details(api).get("local_read_version")
    elif route == "mac":
        assert not plan(api)["targets"]
    else:
        with pytest.raises(app.ApiError) as err:
            api.device_read_card("A", request, library_key=dashboard.source(root)["key"])
        assert err.value.status == 409
    assert snapshot(api) == before
    assert identity_review.broken_reader_groups(root, cards, {peer["same_as"]}) == group


@pytest.mark.parametrize("issue", ["missing", "archive"])
def test_a_review_draft_does_not_adopt_an_already_broken_peer(prepared, issue):
    api = prepared
    path = _linked(api, "review", issue)
    data = payload(api)
    item = next(i for i in api.state()["identity_queue"]["items"] if i["card_id"] == "A")
    source = dashboard.source(api.library)["key"]
    with pytest.raises(app.ApiError) as err:
        api.device_read_card("A", data, library_key=source)
    assert err.value.status == 409
    data["version"] = item["version"]
    original = path.read_bytes()
    path.unlink()
    before = snapshot(api)
    with pytest.raises(app.ApiError) as err:
        api.device_read_card("A", data, library_key=source)
    assert err.value.status == 409
    assert snapshot(api) == before
    path.write_bytes(original)
    assert api.device_read_card("A", data, library_key=source)["review_only"]
