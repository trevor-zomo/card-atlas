"""Only the selected second pass can be read. Reading it never authorizes a copy decision."""

import copy
import threading

import pytest

from card_grading import (
    activity,
    app,
    dashboard,
    duplicates,
    identity_drafts,
    prices,
    reader_pipe,
    rescan_center,
)
from test_device_review import READING, request, rows, snapshot
from test_device_review import api as fixture_api
from test_local_reader import PAIR, answer, plan, wait

service = fixture_api
JOIN = rescan_center.join
ROUTE = "/api/rescans/local/v1"


@pytest.fixture
def prepared(service, monkeypatch):
    service.mac_reader = service.library / "fixture-reader"
    monkeypatch.setattr(rescan_center, "join", JOIN)
    return service


def details(api):
    return next(i for i in api.state()["rescan_center"] if i["card_id"] == "C")


def body(api):
    item = details(api)
    assert item["target_id"] == "B"
    return {"batch": "C", "targets": [{"card_id": "C", "version": item["local_read_version"]}]}


def send(api, proposed, *, route=ROUTE):
    return request(api, route, proposed, key=dashboard.source(api.library)["key"])


def test_finishing_a_mac_read_does_not_unlock_an_old_card_list(prepared, monkeypatch):
    api = prepared
    entered, release = threading.Event(), threading.Event()

    def pause():
        entered.set()
        assert release.wait(10)

    original = rescan_center.center

    def finish_after_reading(*args, **kwargs):
        result = original(*args, **kwargs)
        if not release.is_set():
            release.set()
            assert wait(api).card_ids == ["C"]
        return result

    answer(monkeypatch, callback=pause)
    selected = body(api)
    try:
        assert send(api, selected)[0] == 200
        assert entered.wait(10)
        with monkeypatch.context() as step:
            step.setattr(rescan_center, "center", finish_after_reading)
            earlier = api.state()
    finally:
        release.set()
    later = api.state()
    before, after = (next(c for c in view["rescan_center"] if c["card_id"] == "C")
                     for view in (earlier, later))
    assert before["local_read_version"] == selected["targets"][0]["version"] and not before["candidates"]
    assert earlier["jobs"]["work"]["state"] == earlier["job"]["state"] == "running"
    assert not earlier["jobs"]["work"].get("card_ids")
    assert later["jobs"]["work"]["state"] == later["job"]["state"] == "done"
    assert later["jobs"]["work"]["card_ids"] == later["job"]["card_ids"] == ["C"]
    assert earlier["jobs"]["revision"] != later["jobs"]["revision"]
    assert after["candidates"] == ["B"] and not after.get("local_read_version")


def test_directed_rescan_gets_its_own_local_read_but_never_links(prepared, monkeypatch):
    api = prepared
    calls = []
    answer(monkeypatch, callback=lambda: calls.append(1))
    selected = body(api)
    assert "C" not in {t["card_id"] for t in plan(api)["targets"]}
    assert send(api, selected, route="/api/identities/local/v1")[0] == 409
    assert send(api, plan(api))[0] in (400, 409)
    assert not calls
    original = rows(api)[1]
    assert send(api, selected)[0] == 200
    job = wait(api)
    assert job.state == "done" and job.card_ids == ["C"] and calls == [1], (job.message, job.log)
    first, target, second = rows(api)
    # The CSV mirror gains empty columns when the first device read is saved.
    assert not first["card_code"] and activity.version(original) == activity.version(target)
    assert second["card_code"] == target["card_code"] and second["read_by"] == "Mac"
    assert duplicates.pending(second) and not second["duplicate"] and not second["same_as"]
    assert second["rescan_target"] == "B" and details(api)["candidates"] == ["B"]
    assert not details(api).get("local_read_version")
    assert send(api, selected)[0] == 409 and calls == [1]
    assert "confirm" in job.message.lower() and "copy" in job.message.lower()


@pytest.mark.parametrize("change", [
    {"second_look": ""}, {"second_look": duplicates.SECOND_LOOK_REVIEW},
    {"rescan_target": ""}, {"rescan_stamp": "old"}, {"rescan_code": "other"},
    {"card_code": "A"}, {"read_by": "hand"}, {"price_product": prices.BY_HAND},
    {"protection": "manual"}, {"capture_checks": '[{"code":"pair","side":""}]'},
    {"read_warning": "Check these scans"}, {"duplicate": duplicates.RESCAN},
])
def test_rescan_read_cannot_adopt_an_ineligible_or_changed_pair(prepared, change, monkeypatch):
    api = prepared
    monkeypatch.setattr(reader_pipe, "session", lambda *a: pytest.fail("must not read"))
    selected = body(api)
    columns, cards = app.read_catalogue(api.library)
    cards[2].update(change)
    app.write_catalogue(api.library, columns, cards)
    before = snapshot(api)
    assert not any(i.get("local_read_version") for i in api.state()["rescan_center"])
    assert send(api, selected)[0] == 409
    assert snapshot(api) == before


@pytest.mark.parametrize("what", ["target", "source", "owner", "retarget", "held", "separate", "removed"])
def test_local_rescan_rechecks_both_positions_around_reader(prepared, what, monkeypatch):
    api = prepared
    selected = body(api)
    after = []

    def change():
        columns, cards = app.read_catalogue(api.library)
        first, target, scan = cards
        if what in ("target", "source"):
            card = target if what == "target" else scan
            (api.library / card["back_file"]).write_bytes(b"replacement")
        elif what == "owner":
            first["front_file"] = target["back_file"]
        elif what == "retarget":
            scan.update(rescan_target="A", rescan_stamp="A")
        elif what == "held":
            target["protection"] = "manual"
        elif what == "separate":
            scan["second_look"] = ""
        else:
            cards.remove(target)
        app.write_catalogue(api.library, columns, cards)
        after.append(snapshot(api))

    answer(monkeypatch, callback=change)
    assert send(api, selected)[0] == 200
    job = wait(api)
    assert after and not job.card_ids and snapshot(api) == after[0]
    assert not rows(api)[-1]["card_code"]


@pytest.mark.parametrize("phase", ["read", "commit"])
def test_pending_local_reader_never_uses_a_new_target_image(prepared, phase, monkeypatch):
    api = prepared
    selected = body(api)
    path = api.library / rows(api)[1]["front_file"]
    before = snapshot(api)[:3]
    called = []
    event = activity._event

    def replace(*args, **kwargs):
        event(*args, **kwargs)
        path.write_bytes(b"new picture with same file name")
        called.append(1)

    if phase == "read":
        path.write_bytes(b"other")
        assert send(api, selected)[0] == 409
    else:
        answer(monkeypatch)
        monkeypatch.setattr(activity, "_event", replace)
        assert send(api, selected)[0] == 200
        job = wait(api)
        assert called and not job.card_ids
    assert snapshot(api)[:3] == before


def test_pending_unreadable_result_retains_the_comparison_for_manual_review(prepared, monkeypatch):
    api = prepared
    proposal = copy.deepcopy(PAIR)
    proposal["reading"]["evidence"]["sure"] = False
    answer(monkeypatch, "review", proposal)
    before = snapshot(api)
    assert send(api, body(api))[0] == 200
    job = wait(api)
    assert "manual" in job.message.lower() or "check" in job.message.lower()
    assert snapshot(api) == before
    assert duplicates.pending(rows(api)[2]) and not identity_drafts.records(api.library)


def test_pending_crossed_names_hold_the_pair_without_adopting_the_target(prepared, monkeypatch):
    api = prepared
    proposal = dict(PAIR, reading=READING, suggestions=[])
    answer(monkeypatch, "dispute", proposal)
    assert send(api, body(api))[0] == 200
    job = wait(api)
    scan = rows(api)[2]
    assert job.card_ids == ["C"] and duplicates.pending(scan), (job.message, job.log)
    assert not scan["card_code"] and not scan["price_ungraded"] and not scan["duplicate"]
    assert scan["read_warning"] and scan["rescan_target"] == "B"
    assert not details(api).get("local_read_version")
