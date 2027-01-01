"""Only the selected second pass can be read. Reading it never authorizes a copy decision."""

import copy
import io
import re
import threading
from pathlib import Path

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_card_ops,
    app_cards,
    capture,
    dashboard,
    duplicates,
    identity_drafts,
    prices,
    reader_pipe,
    rescan_center,
)
from test_device_review import READING, request, rows, snapshot
from test_device_review import api as fixture_api
from test_local_reader import KEEP_ORIGINAL, PAIR, answer, plan, post, wait
from test_review_archive_guards import _archive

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


def test_directed_read_preserves_client_version_contract(prepared, monkeypatch):
    # The browser and Apple app require exactly four hashes. The Apple button also
    # compares parts 0 and 2 with the displayed scan and original edit versions.
    api = prepared
    request_body = body(api)
    value = request_body["targets"][0]["version"]
    assert re.fullmatch(r"[a-f0-9]{64}(?:\.[a-f0-9]{64}){3}", value)
    cards = {row["card_id"]: row for row in api.state()["cards"]}
    assert value.split(".")[::2] == [cards[cid]["edit_version"] for cid in ("C", "B")]
    answer(monkeypatch, payload=PAIR | {"front_rotation": 0})
    assert send(api, request_body)[0] == 200
    assert wait(api).card_ids == ["C"]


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


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("change", ["working", "archive", "read-working", "read-archive", "none"])
def test_reader_keeps_the_whole_reviewed_copy_stable_through_commit(prepared, monkeypatch, pending, change):
    api, root = prepared, prepared.library
    columns, cards = app.read_catalogue(root)
    owner = cards[1 if pending else 0]
    if change.endswith("archive"):
        manifest, _ = _archive(root)
        peer = rows(api)[0]
        peer.update(card_code=owner.get("card_code", ""), player=owner.get("player", ""))
        assert app_cards.intact_sources(root, peer)
        path = manifest
    else:
        peer = dict(owner, card_id="R", batch="R", scanned_at="R",
                    front_file="images/R-front.jpg", back_file="images/R-back.jpg")
        path = root / peer["front_file"]
        Image.new("RGB", (180, 280), "maroon").save(path)
        Image.new("RGB", (180, 280), "aqua").save(root / peer["back_file"])
    peer.update(duplicate=duplicates.RESCAN, same_as=owner["card_id"])
    app.write_catalogue(root, columns, [*cards, peer])
    called = []
    event = activity._event
    image = io.BytesIO()
    Image.new("RGB", (180, 280), "teal").save(image, "JPEG")
    replacement = b"{}" if change.endswith("archive") else image.getvalue()

    def replace_peer(*args, **kwargs):
        event(*args, **kwargs)
        if not called:
            called.append(True)
            if change != "none":
                path.write_bytes(replacement)

    monkeypatch.setattr(capture, "keep_original", KEEP_ORIGINAL)
    monkeypatch.setattr(app_card_ops, "remeasure_groups", lambda *a, **kw: None)
    def replace_during_read():
        called.append(True)
        path.write_bytes(replacement)

    reading = change.startswith("read-")
    if not reading:
        monkeypatch.setattr(activity, "_event", replace_peer)
    answer(monkeypatch, payload=PAIR | {"front_rotation": 0 if pending else 90},
           callback=replace_during_read if reading else None)
    selected = body(api) if pending else plan(api)
    assert [t["card_id"] for t in selected["targets"]] == (["C"] if pending else ["A"])

    def reviewed():
        return (rows(api), identity_drafts.records(root), activity.recent(root),
                tuple((root / "images" / f"{cid}-{side}.jpg").read_bytes()
                      for cid in ("A", "B", "C") for side in ("front", "back")))

    before = reviewed()
    assert (send(api, selected) if pending else post(api, body=selected))[0] == 200
    job = wait(api)
    assert called
    if change == "none":
        assert job.card_ids == (["C"] if pending else ["A"])
    else:
        assert not job.card_ids
        assert reviewed() == before
        assert not (root / "originals/A-front.jpg").exists()
        assert path.read_bytes() == replacement


@pytest.mark.parametrize("change", ["target-kept", "peer-kept", "peer-face", "peer-record", "unrelated"])
@pytest.mark.parametrize("stage", ["comparison", "directed-start", "bulk-start"])
def test_local_read_preserves_the_displayed_comparison_and_queued_owners(prepared, monkeypatch, stage, change):
    api, root = prepared, prepared.library
    pending = stage != "bulk-start"
    columns, cards = app.read_catalogue(root)
    owner = cards[1 if pending else 0]
    peer = dict(owner, card_id="R", batch="R", scanned_at="R", duplicate=duplicates.RESCAN, note="",
                same_as=owner["card_id"], front_file="images/R-front.jpg", back_file="images/R-back.jpg")
    Image.new("RGB", (180, 280), "maroon").save(root / peer["front_file"])
    Image.new("RGB", (180, 280), "aqua").save(root / peer["back_file"])
    app.write_catalogue(root, columns, [*cards, peer])
    path = root / peer["front_file"]
    if change in {"target-kept", "peer-kept", "unrelated"}:
        other = cards[0 if pending else 1]
        subject = {"target-kept": owner, "peer-kept": peer, "unrelated": other}[change]
        path = root / "originals" / Path(subject["front_file"]).name
        path.parent.mkdir(exist_ok=True)
        Image.new("RGB", (180, 280), "steelblue").save(path)

    def change_source():
        if change == "peer-record":
            cols, now = app.read_catalogue(root)
            next(r for r in now if r["card_id"] == "R")["note"] = "Check this scan in person"
            app.write_catalogue(root, cols, now)
        else:
            Image.new("RGB", (180, 280), "red").save(path)

    readings = []
    remeasured = []
    monkeypatch.setattr(app_card_ops, "remeasure_groups", lambda *a, **kw: remeasured.append(True))
    proposal = body(api) if pending else plan(api)
    cid = "C" if pending else "A"
    assert [i["card_id"] for i in proposal["targets"]] == [cid]
    answer(monkeypatch, payload=PAIR | {"front_rotation": 0}, callback=lambda: readings.append(cid))
    if stage == "comparison":
        change_source()
        if change != "unrelated":
            assert body(api) != proposal
            assert send(api, proposal)[0] == 409
            assert not readings
            return
        assert body(api) == proposal
    else:
        original = reader_pipe.session

        def start_reader(*args, **kwargs):
            # Selection is already accepted. Simulate an outside edit before the first read.
            change_source()
            return original(*args, **kwargs)

        monkeypatch.setattr(reader_pipe, "session", start_reader)

    prior = next(r for r in rows(api) if r["card_id"] == cid)
    assert (send(api, proposal) if pending else post(api, body=proposal))[0] == 200
    job = wait(api)
    if change == "unrelated":
        assert readings == job.card_ids == [cid]
    else:
        assert not readings and not job.card_ids and not remeasured
        assert next(r for r in rows(api) if r["card_id"] == cid) == prior
        assert not identity_drafts.records(root)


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


@pytest.mark.parametrize("alias", ["none", "hardlink", "symlink"])
@pytest.mark.parametrize("review", [False, True])
def test_rescan_rechecks_new_owners_at_commit(prepared, monkeypatch, alias, review):
    api, root = prepared, prepared.library
    selected = body(api)
    prior = rows(api)
    target = next(row for row in prior if row["card_id"] == "B")
    source = root / target["front_file"]
    before = source.read_bytes()
    event = activity._event
    added, checked = [], []

    def add_during_recognition():
        columns, current = app.read_catalogue(root)
        other = dict(card_id="D", batch="D", scanned_at="D", status="ok")
        for side, color in (("front", "teal"), ("back", "orange")):
            relative = f"images/D-{side}.jpg"
            Image.new("RGB", (180, 280), color).save(root / relative)
            other[side + "_file"] = relative
        app.write_catalogue(root, columns, [*current, other])
        added.append(root / other["front_file"])

    def change_ownership(*args, **kwargs):
        result = event(*args, **kwargs)
        if added and not checked:
            checked.append(True)
            if alias != "none":
                added[0].unlink()
                if alias == "hardlink":
                    added[0].hardlink_to(source)
                else:
                    added[0].symlink_to(source)
        return result

    monkeypatch.setattr(activity, "_event", change_ownership)
    answer(monkeypatch, decision="dispute" if review else "identify",
           payload=PAIR | ({"reading": READING, "suggestions": []} if review else {}),
           callback=add_during_recognition)
    assert send(api, selected)[0] == 200
    job = wait(api)
    assert len(added) == 1 and checked == [True]
    assert source.read_bytes() == before
    current = rows(api)
    assert current[-1]["card_id"] == "D"
    if alias == "none":
        assert job.card_ids == ["C"]
        assert bool(current[2].get("read_warning")) == review
        assert bool(current[2].get("card_code")) != review
        return
    assert activity.shared_images(root, current) == {"B", "D"}
    assert not job.card_ids
    assert not identity_drafts.records(root)
    assert current[:3] == prior
