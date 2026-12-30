"""A Mac or device read needs the other passes in hand before it can change a link."""

import pytest
from PIL import Image

from card_grading import app, duplicates, reader_pipe
from test_device_review import api as fixture_api
from test_device_review import rows
from test_local_reader import plan, post
from test_local_rescan_reader import body, details, send
from test_local_rescan_reader import prepared as fixture_prepared
from test_repairs import AARON, ROSE
from test_review_archive_guards import _archive

service = fixture_api
prepared = fixture_prepared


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
    old, csv = rows(api), (api.library / "cards.csv").read_bytes()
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
    assert rows(api) == old and (api.library / "cards.csv").read_bytes() == csv
    path.write_bytes(original)
    if route == "pending":
        assert body(api)["targets"]
    elif route == "mac":
        assert plan(api)["targets"]
