"""The optional offline reader never owns a physical scan or replaces the user's decision."""

import contextlib
import copy
import csv
import json
import os
import re
import shlex
import sys
import threading
import time

import pytest
from PIL import Image

from card_grading import (
    activity,
    app,
    app_card_ops,
    app_cards,
    capture,
    catalogue,
    dashboard,
    identity_drafts,
    identity_review,
    local_reader,
    match_evidence,
    prices,
    reader_images,
    reader_pipe,
    sets,
)
from test_device_review import READING, ROSE, request, rows, snapshot
from test_device_review import api as fixture_api

service = fixture_api
KEEP_ORIGINAL = capture.keep_original
ROTATE = capture.rotate_saved
ROUTE = "/api/identities/local/v1"
READ = dict(ROSE, team="Reds", player_position="", read_by="Mac", identify_note="",
            evidence=dict(front="Pete Rose", back="Pete Rose", number="320", sure=True, twin=False, warning=""))
PAIR = dict(reading=READ, suggestions=[ROSE], front_rotation=0, back_rotation=0)
MINI = dict(ROSE, brand="TOPPS MINI")
SIZE_NOTE = "Read on Mac: The same card in two sizes: a photo does not show which one this is."


def plan(api, batch=""):
    return dict(batch=batch, targets=[dict(card_id=i["card_id"], version=i["version"])
                                     for i in api.state()["identity_queue"]["items"] if i.get("can_read_local")])


def post(api, *, body=None):
    return request(api, ROUTE, plan(api) if body is None else body, key=dashboard.source(api.library)["key"])


def wait(api):
    until = time.monotonic() + 8
    while api.running("work") and time.monotonic() < until:
        time.sleep(.01)
    job = api.jobs["work"]
    assert job and job.state != "running", job
    return job


@pytest.fixture
def enabled(service):
    service.mac_reader = service.library / "fixture-reader"
    return service


def answer(monkeypatch, decision="identify", payload=PAIR, callback=None):
    @contextlib.contextmanager
    def stub(executable, job, guide):
        assert json.loads(guide)["format"] == 1
        assert job.stoppable and job.kind == "identities"

        class Reader:
            def read(self, front, back):
                assert front != back and front.startswith(b"\xff\xd8") and back.startswith(b"\xff\xd8")
                if callback:
                    callback()
                return decision, copy.deepcopy(payload)

        yield Reader()

    monkeypatch.setattr(reader_pipe, "session", stub)


def helper(api, code):
    program = api.library / "fake.py"
    program.write_text("import sys,json,time\nassert sys.argv[1:] == ['--stdio-v1']\n" + code)
    api.mac_reader.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-I", str(program)]) + ' "$@"\n')
    api.mac_reader.chmod(0o700)


HEADER = """assert json.loads(input())["version"] == 1
print('{"version":1,"ready":true}', flush=True)
item=json.loads(input())
assert set(item)=={"id","front","back"} and item["front"]!=item["back"]
"""


def test_mac_reader_opt_in_and_missing_executable(service, tmp_path, monkeypatch):
    assert "local_reader" not in service.state()["identity_queue"]
    assert post(service, body={"batch": "", "targets": []})[0] == 503
    monkeypatch.setattr(reader_pipe.sys, "platform", "fixture")
    unused = tmp_path / "unused"
    with pytest.raises(app.ApiError, match="CardAtlasReader"):
        app.make_server(unused, port=0, mac_reader=True)
    assert not unused.exists()


def size_pair(api, *, standard=False, other="Pete Rose", dpi=300):
    """The helper only has pixels. The library has both independently calibrated scans."""
    sets.add_set(api.library, "1975", "Topps Mini", [f"{other} #320|7.50|11|20"], "fixture")
    columns, saved = app.read_catalogue(api.library)
    row = saved[0]
    row.update(dpi=str(dpi))
    w, h = (750, 1050) if standard else (680, 950)
    for face, color, size in (("front", "purple", (w, h)), ("back", "olive", (h, w))):
        Image.new("RGB", tuple(n * dpi // 300 for n in size), color).save(
            api.library / row[face + "_file"], dpi=(dpi, dpi))
    app.write_catalogue(api.library, columns, saved)
    payload = copy.deepcopy(PAIR)
    payload["reading"]["identify_note"] = SIZE_NOTE
    payload["reading"]["evidence"]["twin"] = True
    payload["suggestions"].append(MINI.copy())
    return payload


@pytest.mark.parametrize("standard,dpi", [(False, 300), (True, 600)])
def test_mac_uses_both_scans_to_select_and_price_the_measured_edition(enabled, monkeypatch, standard, dpi):
    payload = size_pair(enabled, standard=standard, dpi=dpi)
    if standard:
        payload["suggestions"].reverse()
        payload["reading"]["brand"] = MINI["brand"]
    answer(monkeypatch, "review", payload)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and not job.problem and "1 identified" in job.message, job.as_dict()
    card = rows(enabled)[0]
    assert card["brand"] == ("TOPPS" if standard else "TOPPS MINI")
    assert card["read_size"] == ("standard" if standard else "mini")
    assert card["card_code"] and card["price_ungraded"] == ("2.50" if standard else "7.50")
    assert not card.get("read_warning") and not card.get("identify_note")
    assert reader_images.current(enabled.library, card)
    assert not identity_drafts.records(enabled.library)


def test_size_only_resolution_does_not_turn_and_remeasure_an_assessed_pair(enabled, monkeypatch):
    payload = size_pair(enabled)
    columns, saved = app.read_catalogue(enabled.library)
    saved[0].update(corners_seen="3", back_corners_seen="2", corner_wear="0.26", condition_grade="7")
    app.write_catalogue(enabled.library, columns, saved)
    original = snapshot(enabled)
    answer(monkeypatch, "review", payload | {"back_rotation": 90})
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and not job.problem, job.as_dict()
    card = rows(enabled)[0]
    assert card["brand"] == MINI["brand"] and card["price_ungraded"] == "7.50"
    assert all(card.get(k, "") == original[0][0].get(k, "") for k in app_cards.MEASURE_COLUMNS)
    assert snapshot(enabled)[3] == original[3] and reader_images.current(enabled.library, card)


@pytest.mark.parametrize("verified", ["320", "321", None])
def test_only_an_independent_local_number_check_can_clear_a_nearby_year_for_twins(enabled, verified):
    payload = size_pair(enabled)
    sets.add_set(enabled.library, "1974", "Topps", ["Pete Rose #321|3.00"], "fixture")
    reply = dict(decision="review", payload=payload)
    if verified:
        reply["verified_number"] = verified
    helper(enabled, HEADER + f"print(json.dumps(dict({reply!r}, id=item['id'])),flush=True)\n")
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and not job.problem, job.as_dict()
    card = rows(enabled)[0]
    if verified == "320":
        assert card["brand"] == MINI["brand"] and card["price_ungraded"] == "7.50"
    else:
        assert not card.get("card_code") and not card.get("price_ungraded")
        detail = identity_review.detail(enabled, "A")
        assert detail["warning"] and not detail["quick"]
        if verified:
            assert detail["check_pair"] and detail["warning"] == match_evidence.WRONG_NUMBER


@pytest.mark.parametrize("issue", [
    "photo", "no-scale", "wrong-dpi", "different-sizes", "recorded-size", "missing-back-name",
    "unread-number", "wrong-number", "different-name", "warning", "note", "weak", "dispute",
    "not-twins", "one-option", "other-title", "other-maker", "other-year", "price-only", "sport",
])
@pytest.mark.usefixtures("csv_mirror")
def test_mac_size_cannot_settle_other_doubts(enabled, monkeypatch, issue):
    payload = size_pair(enabled, other="Joe Morgan" if issue == "other-title" else "Pete Rose")
    reading = payload["reading"]
    proof = reading["evidence"]
    library = enabled.library
    columns, saved = app.read_catalogue(library)
    if issue in ("photo", "recorded-size"):
        saved[0].update({"capture_source": "photo"} if issue == "photo" else {"card_size": "standard"})
        app.write_catalogue(library, columns, saved)
    elif issue in ("no-scale", "wrong-dpi", "different-sizes"):
        dpi = {"no-scale": 72, "wrong-dpi": 600, "different-sizes": 300}[issue]
        size = (750, 1050) if issue == "different-sizes" else (680, 950)
        Image.new("RGB", size, "olive").save(library / saved[0]["back_file"], dpi=(dpi, dpi))
    elif issue in ("missing-back-name", "different-name"):
        proof["back"] = "" if issue == "missing-back-name" else "Joe Morgan"
    elif issue in ("unread-number", "wrong-number"):
        proof["number"] = "" if issue == "unread-number" else "321"
    elif issue == "warning":
        proof["warning"] = "Check the year."
    elif issue == "note":
        reading["identify_note"] = "Check the printing."
    elif issue == "weak":
        proof["sure"] = False
    elif issue == "not-twins":
        payload["suggestions"][1]["year"] = "1976"
    elif issue == "one-option":
        payload["suggestions"].pop()
    elif issue == "other-maker":
        sets.add_set(library, "1975", "O-Pee-Chee", ["Pete Rose #320"], "fixture")
    elif issue == "other-year":
        sets.add_set(library, "1974", "Topps", ["Pete Rose #321"], "fixture")
    elif issue == "price-only":
        with (library / prices.GUIDE_FILE).open("a", newline="") as out:
            csv.DictWriter(out, fieldnames=prices.GUIDE_COLUMNS).writerow(
                dict(year="1976", brand="Topps", player="Pete Rose", card_number="320", price_ungraded="55"))
    elif issue == "sport":
        reading["player_position"] = "Goalie"
    answer(monkeypatch, "dispute" if issue == "dispute" else "review", payload)
    if issue in ("different-sizes", "recorded-size", "wrong-dpi"):
        assert not plan(enabled)["targets"]
    else:
        assert post(enabled)[0] == 200
        job = wait(enabled)
        assert job.state == "done" and not job.problem, job.as_dict()
        detail = identity_review.detail(enabled, "A")
        assert detail["warning"] and not detail["quick"]
        if issue in ("other-title", "not-twins", "one-option"):
            assert "Mini" in detail["warning"] and detail["fields"]["brand"] == ROSE["brand"]
        if issue in ("photo", "no-scale"):
            assert not detail["size"] and detail["fields"]["brand"] == ROSE["brand"]
    card = rows(enabled)[0]
    assert not card.get("card_code") and not card.get("price_ungraded")


def test_saved_mac_size_draft_shows_the_calibrated_set_for_confirmation(enabled):
    payload = size_pair(enabled)
    # Old drafts have no confidence flag. Never turn them into automatic reads.
    item = plan(enabled)["targets"][0]
    identity_review.decide(enabled, item | payload | {"action": "stage"})
    before = snapshot(enabled)
    detail = identity_review.detail(enabled, "A")
    assert detail["fields"]["brand"] == detail["candidates"][0]["brand"] == MINI["brand"]
    assert detail["status"] == "review" and detail["warning"] != SIZE_NOTE and not detail["quick"]
    assert not plan(enabled)["targets"] and snapshot(enabled) == before
    saved = identity_review.decide(enabled, dict(action="confirm", card_id="A", version=detail["version"],
                                                 fields=detail["fields"]))
    card = rows(enabled)[0]
    assert card["brand"] == MINI["brand"] and card["price_ungraded"] == saved["price"] == "7.50"
    assert not identity_drafts.current(enabled.library, card, identity_drafts.records(enabled.library))


def test_one_process_one_pair_saved_once_and_priced(enabled):
    api = enabled
    helper(api, HEADER + f"reply={dict(decision='identify', payload=PAIR)!r}\n"
           "print(json.dumps(dict(reply,id=item['id'])),flush=True)\nassert sys.stdin.read()==''\n")
    body = plan(api, "A")
    assert [i["card_id"] for i in body["targets"]] == ["A"]
    before = snapshot(api)
    assert post(api, body=body)[0] == 200
    job = wait(api)
    assert job.state == "done" and not job.problem and job.total == job.done == 1, job.as_dict()
    assert "1 identified" in job.message and "1 with raw prices" in job.message
    assert job.as_dict()["card_ids"] == ["A"]
    current = rows(api)
    assert current[0]["player"] == ROSE["player"] and current[0]["price_ungraded"] == "2.50"
    assert current[0]["read_by"] == "Mac" and current[0]["read_number"] == "320"
    assert not identity_drafts.records(api.library)
    changes = {(now["card_id"], k): (old.get(k), now.get(k))
               for now, old in zip(current[1:], before[0][1:], strict=True) for k in now.keys() | old.keys()
               if (now.get(k) or "") != (old.get(k) or "")}
    # A matching code adds a look-alike hint. Both physical originals and the existing pending target stay put.
    assert changes == {("B", "same_as"): ("", "A")}
    assert all(not row.get("duplicate") for row in current) and current[2]["rescan_target"] == "B"
    assert snapshot(api)[3] == before[3]
    assert post(api, body=body)[0] == 409 and not plan(api)["targets"]


@pytest.mark.parametrize("changed", ["front", "back", "pre-turn", "missing", "extra"])
def test_saved_mac_read_requires_the_observed_pair_on_reopen_and_price_refresh(enabled, monkeypatch, changed):
    monkeypatch.setattr(capture, "keep_original", KEEP_ORIGINAL)
    monkeypatch.setattr(app_card_ops, "remeasure_groups", lambda *a, **kw: None)
    answer(monkeypatch, payload=PAIR | {"front_rotation": 180 if changed == "pre-turn" else 0})
    assert post(enabled)[0] == 200 and not wait(enabled).problem
    row = rows(enabled)[0]
    assert row[reader_images.MEDIA] and reader_images.current(enabled.library, row)
    assert row["price_ungraded"] == "2.50"
    assert enabled.state()["totals"]["value"] == "5.00"
    root = enabled.library
    path = root / (row["back_file"] if changed == "back" else row["front_file"])
    if changed in ("pre-turn", "extra"):
        path = root / "originals" / path.name
        path.parent.mkdir(exist_ok=True)
    original = path.read_bytes() if path.is_file() else None
    assert (original is None) == (changed == "extra")
    revision = enabled.library_revision()
    if changed == "missing":
        path.unlink()
    else:
        Image.new("RGB", (180, 280), "teal").save(path)
    assert revision != enabled.library_revision()
    assert not reader_images.current(root, row)
    with contextlib.closing(app.CardApp(root, "", "")) as reopened:
        state = reopened.state()
        item = state["cards"][0]
        assert not item["card_code"] and item["identify_note"] == reader_images.REVIEW
        assert item["price_unconfirmed"] and not item.get("price_ungraded")
        assert not item["submission_eligible"] and state["totals"]["value"] == "2.50"
        assert item["edit_version"] == activity.version(row)
        assert reader_images.MEDIA not in item and rows(reopened)[0] == row
        assert any(i["card_id"] == "A" for i in state["scan_repairs"])
        with pytest.raises(app.ApiError):
            reopened.rotate_card("A", "front", 180)
        prices.price_library(root, redo=True)
        assert not rows(reopened)[0].get("price_ungraded")
        assert rows(reopened)[0][reader_images.MEDIA] == row[reader_images.MEDIA]
    if original is None:
        path.unlink()
    else:
        path.write_bytes(original)
    assert reader_images.current(root, rows(enabled)[0])
    prices.price_library(root, redo=True)
    assert enabled.state()["cards"][0]["price_ungraded"] == "2.50"


def test_intentional_turn_rebinds_mac_read_without_hiding_later_outside_changes(enabled, monkeypatch):
    monkeypatch.setattr(capture, "keep_original", KEEP_ORIGINAL)
    monkeypatch.setattr(capture, "rotate_saved", ROTATE)
    monkeypatch.setattr(app_card_ops, "remeasure_groups", lambda *a, **kw: None)
    answer(monkeypatch)
    assert post(enabled)[0] == 200 and not wait(enabled).problem
    previous = rows(enabled)[0][reader_images.MEDIA]
    turned = enabled.rotate_card("A", "back", 90)
    current = rows(enabled)[0]
    assert current[reader_images.MEDIA] != previous and reader_images.current(enabled.library, current)
    assert turned["price_ungraded"] == "2.50"
    activity.undo(enabled, {"id": turned["activity_id"]})
    restored = rows(enabled)[0]
    assert restored[reader_images.MEDIA] == previous and reader_images.current(enabled.library, restored)
    assert enabled.state()["cards"][0]["price_ungraded"] == "2.50"


@pytest.mark.parametrize("flag", ["protected", "staged", "hand-price", "pending", "manual", "absent", "single",
                                  "hardlink", "edited", "batch", "later"])
def test_worklist_requires_unread_original_both_sides_and_current_version(enabled, flag):
    api = enabled
    body = plan(api)
    columns, cards = app.read_catalogue(api.library)
    if flag == "protected":
        cards[0]["protection"] = "manual"
    if flag in ("staged", "later"):
        request_body = dict(PAIR, card_id="A", version=body["targets"][0]["version"],
                            action="stage" if flag == "staged" else "later")
        assert request(api, "/api/identities/decide", request_body)[0] == 200
    if flag == "hand-price":
        cards[0].update(price_product=prices.BY_HAND, price_ungraded="20")
    if flag in ("pending", "manual"):
        other = cards[2 if flag == "pending" else 1]
        body["targets"] = [dict(card_id=other["card_id"], version=identity_drafts.version(api.library, other, {}))]
    if flag == "single":
        cards[0]["back_file"] = ""
    if flag in ("absent", "hardlink", "edited"):
        path = api.library / cards[0]["back_file"]
        path.unlink()
        if flag == "hardlink":
            path.hardlink_to(api.library / cards[0]["front_file"])
        if flag == "edited":
            Image.new("RGB", (180, 280), "green").save(path)
    if flag == "batch":
        body["batch"] = "other"
    if flag in ("protected", "hand-price", "single"):
        app.write_catalogue(api.library, columns, cards)
    before = snapshot(api)
    assert post(api, body=body)[0] == 409
    assert snapshot(api) == before and not api.jobs["work"]


def test_request_selects_exact_unique_rows_in_current_library(enabled):
    body = plan(enabled)
    target, = body["targets"]
    assert request(enabled, ROUTE, body)[0] == 409
    assert request(enabled, ROUTE, body, key="other")[0] == 409
    for items in ([], 3, [target, target], ["A"], [{"card_id": "A"}], [target | {"version": False}],
                  [target | {"extra": "B"}], [target | {"card_id": " A"}], [target] * 501):
        assert post(enabled, body={"batch": "", "targets": items})[0] == 400
    assert post(enabled, body=body | {"executable": "ignored"})[0] == 400
    assert not enabled.jobs["work"]


@pytest.mark.parametrize("flag", ["review", "unsure", "wrong-number", "same-number", "draft", "price",
                                  "crossed", "unlisted", "twin", "wrong-brand", "suggestion"])
def test_uncertainty_never_writes_an_identity_or_uses_a_suggested_price(enabled, flag, monkeypatch):
    decision = "identify"
    reading = copy.deepcopy(READ)
    if flag in ("review", "draft"):
        decision = "review"
    if flag == "unsure":
        reading["evidence"]["sure"] = False
    if flag == "wrong-number":
        reading["evidence"]["number"] = "321"
    if flag == "same-number":
        sets.add_set(enabled.library, "1976", "Topps", ["Pete Rose #320|1"], "fixture")
    if flag == "price":
        def failed(*args, **kwargs):
            raise prices.PriceError("Price could not be loaded")
        monkeypatch.setattr(prices, "price_row", failed)
    if flag == "crossed":
        decision, reading = "dispute", READING
    if flag == "twin":
        reading["evidence"]["twin"] = True
    if flag == "unlisted":
        reading["year"] = "1974"
    if flag == "wrong-brand":
        reading["brand"] = "FLEER"
    if flag == "suggestion":
        reading["player"] = reading["evidence"]["front"] = "SOMEONE ELSE"
    payload = PAIR | {"reading": reading}
    answer(monkeypatch, decision, payload)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done", job.as_dict()
    assert not rows(enabled)[0].get("price_ungraded") and not rows(enabled)[0].get("card_code")
    record = identity_drafts.records(enabled.library)["A"]
    assert record["suggestions"] == [ROSE] and record["reading"]["read_number"]
    assert not plan(enabled)["targets"]
    if flag in ("crossed", "wrong-number"):
        assert enabled.state()["identity_queue"]["items"][0]["check_pair"]
    if flag == "price":
        assert "pricing" in job.problem


@pytest.mark.parametrize("mode", ["untagged", "reframed"])
def test_same_side_validation_cannot_grant_an_identity(enabled, monkeypatch, mode):
    # Test the admission path. Registered real and synthetic pairs exercise the detector separately.
    if mode == "untagged":
        front = enabled.library / "images/A-front.jpg"
        (enabled.library / "images/A-back.jpg").write_bytes(front.read_bytes())
    else:
        monkeypatch.setattr(local_reader.reader_pair, "repeated_face", lambda f, b: True)
    answer(monkeypatch, callback=lambda: pytest.fail("Do not run recognition on the repeated side"))
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and not job.problem, job.as_dict()
    draft = identity_drafts.records(enabled.library)["A"]
    assert draft["reading"]["read_warning"] == match_evidence.REPEATED_FACE
    assert draft["source"] == "Image check"
    assert activity.recent(enabled.library)["items"][0]["title"] == "Check repeated image"
    assert not rows(enabled)[0].get("card_code") and not draft["suggestions"]
    item, = enabled.state()["identity_queue"]["items"]
    assert item["check_pair"] and item["can_read_local"] is False


@pytest.mark.parametrize("bad", ["identifier", "duplicate-key", "bad-shape", "null", "extra", "oversized", "eof",
                                 "timeout", "bad-guide"])
def test_reader_protocol_errors_stop_without_committing_or_retrying(enabled, monkeypatch, bad):
    cases = {
        "identifier": """print('{"id":"not_the_pair","decision":"error"}')""",
        "duplicate-key": """print('{"id":"old","id":"'+item['id']+'","decision":"error"}')""",
        "bad-shape": """print(json.dumps({"id":item["id"], "decision":"identify", "payload":[]}))""",
        "null": "print('null')",
        "extra": """print(json.dumps({"id":item["id"],"decision":"error","extra":0}))""",
        "oversized": "print('X'*65537)",
        "eof": "sys.exit(0)",
        "timeout": "time.sleep(30)",
        "bad-guide": """print('{"version":1,"ready":false}')""",
    }
    code = ("" if bad == "bad-guide" else HEADER) + cases[bad] + "\n"
    helper(enabled, code)
    if bad == "timeout":
        monkeypatch.setattr(reader_pipe, "TIMEOUT", .4)
    before = snapshot(enabled)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "failed" and "reader" in job.message and job.done == 0, job.as_dict()
    assert job.process is None and snapshot(enabled) == before


@pytest.mark.parametrize("edit", ["image", "hand", "note", "guide", "stop"])
def test_slow_read_does_not_replace_later_evidence_or_a_decision(enabled, monkeypatch, edit):
    def change():
        if edit == "guide":
            sets.add_set(enabled.library, "1989", "Fleer", ["Pete Rose #4"], "fixture")
        elif edit == "stop":
            enabled.cancel("work")
        elif edit == "image":
            Image.new("RGB", (180, 280), "red").save(enabled.library / "images/A-back.jpg")
        else:
            columns, cards = app.read_catalogue(enabled.library)
            cards[0].update({"note": "Keep my note"} if edit == "note" else {"read_by": "hand", "player": "PLAYER"})
            app.write_catalogue(enabled.library, columns, cards)

    answer(monkeypatch, callback=change)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.problem or job.cancelled or job.state == "failed", job.as_dict()
    assert not rows(enabled)[0].get("card_code") and not identity_drafts.records(enabled.library)
    assert not rows(enabled)[0].get("price_ungraded")
    if edit == "note":
        assert rows(enabled)[0]["note"] == "Keep my note"
    if edit == "hand":
        assert rows(enabled)[0]["player"] == "PLAYER"


def test_mac_stop_requires_the_displayed_read_even_when_job_numbers_restart(enabled, monkeypatch):
    # Simulate a process restart at the same address, with the same library and selection.
    monkeypatch.setattr(app.Job, "_numbers", iter([1, 1]))
    original = snapshot(enabled)
    seen = []

    def stop():
        active = enabled.jobs["work"]
        current = dict(lane="work", number=1, request_id=active.request_id)
        assert re.fullmatch(r"mac:[0-9a-f]{32}", active.request_id)
        assert current not in seen
        assert current.items() <= request(enabled, "/api/jobs")[1]["work"].items()
        for stale in [*seen, {}, {"lane": "work"}, {"lane": "work", "number": 1},
                      {"lane": "work", "request_id": active.request_id}, current | {"number": True},
                      current | {"number": 2}, current | {"request_id": None}, current | {"request_id": "feed-123"}]:
            assert request(enabled, "/api/cancel", stale)[0] == 409
            assert not active.stop.is_set() and not active.cancelled
        status, reply = request(enabled, "/api/cancel", current)
        assert status == 200 and current.items() <= reply.items()
        seen.append(current)

    answer(monkeypatch, callback=stop)
    for _ in range(2):
        status, receipt = post(enabled)
        assert status == 200
        job = wait(enabled)
        assert job.cancelled and job.state == "done", job.as_dict()
        assert seen[-1].items() <= receipt.items() and seen[-1].items() <= job.as_dict().items()
        assert snapshot(enabled) == original
    assert len(seen) == 2


@pytest.mark.parametrize("kind", ["preview", "identities", "pipeline", "tool"])
def test_displayed_work_stop_survives_restart_and_reused_number(enabled, monkeypatch, kind):
    monkeypatch.setattr(app.Job, "_numbers", iter([1, 1]))
    receipts = []
    for run in range(2):
        finish = threading.Event()
        try:
            receipt = enabled.start("Same", lambda _, done=finish: done.wait(8) and "Finished",
                                    writes_catalogue=False, kind=kind, stoppable=True)
            active = enabled.jobs["work"]
            assert receipt["number"] == 1
            current = {key: receipt[key] for key in ("lane", "number", "request_id") if key in receipt}
            assert current.items() <= request(enabled, "/api/jobs")[1]["work"].items()
            if run:
                for stale in (receipts[0], {"lane": "work", "number": 1}, dict(current, number=True),
                              dict(current, request_id="mac:" + "a" * 32)):
                    assert request(enabled, "/api/cancel", stale)[0] == 409
                    assert not active.stop.is_set()
                assert current["request_id"] != receipts[0]["request_id"]
                assert request(enabled, "/api/cancel", current)[0] == 200
                assert active.stop.is_set()
            receipts.append(current)
        finally:
            finish.set()
            wait(enabled)


def test_read_stop_does_not_change_legacy_or_scan_lane_cancellation(enabled):
    scan = app.Job("Scan", False, lane="scan", kind="scan", request_id="test-pass-1")
    read = app.Job("Read", False, lane="work", kind="identities")
    scan.stoppable = read.stoppable = True
    enabled.jobs.update(scan=scan, work=read)
    stale = {"lane": "work", "number": read.number, "request_id": "mac:" + "a" * 32}
    assert request(enabled, "/api/cancel", stale)[0] == 409
    assert not scan.stop.is_set() and not read.stop.is_set()
    assert request(enabled, "/api/cancel", {"lane": "work", "number": read.number})[0] == 200
    assert read.stop.is_set() and not scan.stop.is_set()
    feed = {"lane": "scan", "number": scan.number, "request_id": scan.request_id}
    assert request(enabled, "/api/cancel", feed)[0] == 200
    assert scan.stop.is_set()


def test_stop_interrupts_the_reader_process_and_does_not_reset_the_queue(enabled):
    marker = enabled.library / "ready"
    helper(enabled, HEADER + f"open({str(marker)!r},'w').close()\ntime.sleep(30)\n")
    original = snapshot(enabled)
    assert post(enabled)[0] == 200
    until = time.monotonic() + 4
    while not marker.exists() and time.monotonic() < until:
        time.sleep(.01)
    assert marker.exists()
    active = enabled.jobs["work"]
    assert active.stoppable and active.process
    process = active.process
    assert post(enabled)[0] == 409
    stop = {"lane": "work", "number": active.number, "request_id": active.request_id}
    assert request(enabled, "/api/cancel", stop)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and job.cancelled and process.poll() is not None
    assert not job.done and snapshot(enabled) == original
    assert "card_ids" not in job.as_dict()


def test_partial_job_keeps_earlier_commits_and_later_rows_continue(enabled, monkeypatch):
    columns, cards = app.read_catalogue(enabled.library)
    for cid in ("D", "E"):
        card = dict(card_id=cid, batch=cid, scanned_at=cid, status="ok")
        for side, color in zip(("front", "back"), ("green", "blue") if cid == "D" else ("red", "gold"), strict=True):
            rel = f"images/{cid}-{side}.jpg"
            Image.new("RGB", (180, 280), color).save(enabled.library / rel)
            card[side + "_file"] = rel
        cards.append(card)
    app.write_catalogue(enabled.library, columns, cards)

    @contextlib.contextmanager
    def stub(*args):
        outcomes = iter([("identify", PAIR), ("unreadable", None), ("review", PAIR)])

        class Reader:
            def read(self, *args):
                return next(outcomes)

        yield Reader()

    monkeypatch.setattr(reader_pipe, "session", stub)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.done == job.total == 3 and job.problem and "1 skipped" in job.message
    assert job.as_dict()["card_ids"] == ["A", "E"]
    assert rows(enabled)[0]["price_ungraded"] == "2.50" and not rows(enabled)[3].get("card_code")
    assert set(identity_drafts.records(enabled.library)) == {"E"}
    assert [i["card_id"] for i in plan(enabled)["targets"]] == ["D"]


@pytest.mark.parametrize("decision", ["identify", "review", "dispute", "repeat"])
@pytest.mark.parametrize("when", ["store", "commit", "before_commit"])
def test_replaced_legacy_input_cannot_receive_a_reading_price_or_draft(enabled, monkeypatch, decision, when):
    """The file can also change after the slow call and the last selection/version check."""
    before = snapshot(enabled)
    point, method = {"store": (local_reader, "_store"), "commit": (activity, "_event"),
                     "before_commit": (catalogue, "_mark_changed")}[when]
    saved = getattr(point, method)
    back = enabled.library / "images/A-back.jpg"
    changed = []
    ready = False
    if when == "before_commit":
        original_check = reader_images.ReadPair.committed_images

        def checked(*args):
            nonlocal ready
            original_check(*args)
            ready = True

        monkeypatch.setattr(reader_images.ReadPair, "committed_images", checked)

    def replace(*args, **kwargs):
        if when != "store":
            result = saved(*args, **kwargs)
        if when == "before_commit":
            # Earlier job bookkeeping is a different transaction.
            if not ready or changed:
                return result
            assert args[0].in_transaction
        replacement = back.with_suffix(".new.jpg")
        Image.new("RGB", (180, 280), "silver").save(replacement)
        replacement.replace(back)
        changed.append(back.read_bytes())
        return result if when != "store" else saved(*args, **kwargs)

    monkeypatch.setattr(point, method, replace)
    if decision == "repeat":
        monkeypatch.setattr(local_reader.reader_pair, "repeated_face", lambda *_: True)
    payload = PAIR | {"reading": READING} if decision == "dispute" else PAIR
    answer(monkeypatch, decision, payload)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and job.problem and "1 skipped" in job.message, job.as_dict()
    assert "card_ids" not in job.as_dict()
    assert changed == [back.read_bytes()] and changed[0] != before[3][back.name][0]
    assert snapshot(enabled)[:3] == before[:3]
    assert [i["card_id"] for i in plan(enabled)["targets"]] == ["A"]


@pytest.mark.parametrize("case", ["ok", "preexisting", "price", "during-turn", "after-turn", "kept-original"])
def test_reader_rotation_keeps_originals_and_rolls_back_replaced_images(enabled, monkeypatch, case):
    monkeypatch.setattr(capture, "keep_original", KEEP_ORIGINAL)
    monkeypatch.setattr(app_card_ops, "remeasure_groups", lambda *a, **kw: None)
    original = snapshot(enabled)
    root = enabled.library
    front, back = root / "images/A-front.jpg", root / "images/A-back.jpg"
    kept = root / "originals/A-front.jpg"
    saved = reader_images.ReadPair.turn
    if case == "preexisting":
        kept.parent.mkdir(exist_ok=True)
        Image.new("RGB", (280, 180), "orange").save(kept)
    before = kept.read_bytes() if kept.exists() else front.read_bytes()
    if case == "price":
        def fail(*args, **kwargs):
            assert kept.read_bytes() == before
            assert front.read_bytes() != before
            raise prices.PriceError("Read only")
        monkeypatch.setattr(prices, "price_row", fail)

    def turn(pair, name, degrees):
        if name == "images/A-front.jpg" and case == "during-turn":
            front.write_bytes(back.read_bytes())
        saved(pair, name, degrees)
        if name == "images/A-front.jpg" and case in ("after-turn", "kept-original"):
            (front if case == "after-turn" else kept).write_bytes(back.read_bytes())

    monkeypatch.setattr(reader_images.ReadPair, "turn", turn)
    answer(monkeypatch, payload=PAIR | {"front_rotation": 90, "back_rotation": 270})
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done", job.as_dict()
    if case in ("ok", "preexisting"):
        assert job.as_dict()["card_ids"] == ["A"] and not job.problem, job.as_dict()
        assert rows(enabled)[0]["price_ungraded"] == "2.50"
        assert kept.read_bytes() == before
        assert (root / "originals/A-back.jpg").read_bytes() == original[3][back.name][0]
        for image in (front, back):
            with Image.open(image) as result:
                assert result.size == (280, 180) and result.format == "JPEG"
        return
    assert not kept.exists() and not (root / "originals/A-back.jpg").exists()
    assert all(file.read_bytes() == original[3][file.name][0] for file in (front, back))
    assert not rows(enabled)[0].get("card_code") and not rows(enabled)[0].get("price_ungraded")
    if case == "price":
        assert "pricing" in job.problem and job.as_dict()["card_ids"] == ["A"], job.as_dict()
        draft = identity_drafts.records(root)["A"]
        assert draft["front_rotation"] == 90 and draft["back_rotation"] == 270
        assert identity_drafts.current(root, rows(enabled)[0], {"A": draft}) == draft
    else:
        assert job.problem and "card_ids" not in job.as_dict()
        assert snapshot(enabled)[:3] == original[:3]


def test_stop_before_guide_finishes_keeps_the_entire_selection_unread(enabled, monkeypatch):
    body = plan(enabled)

    def guide():
        enabled.cancel("work")
        raise app.ApiError("Guide was changing")

    with monkeypatch.context() as active:
        active.setattr(enabled, "guide", guide)
        assert post(enabled, body=body)[0] == 200
        job = wait(enabled)
    assert job.cancelled and job.state == "done" and not job.done and "card_ids" not in job.as_dict()
    assert plan(enabled) == body


@pytest.mark.parametrize("position", ["Goaltender", "Goalie", "Defenseman", "Defenceman", "Left Wing", "Right Wing"])
def test_hockey_captions_do_not_match_baseball_or_football(position):
    for brand in ("Topps", "Topps Football", "Topps Basketball", "Sports Illustrated Football"):
        assert local_reader._wrong_sport({"brand": brand, "player_position": position})
    for brand in ("O-Pee-Chee Hockey", "Topps Soccer", "Fleer Multi-Sport", "Panini Multisport"):
        assert not local_reader._wrong_sport({"brand": brand, "player_position": position})


@pytest.mark.parametrize("position", ["Center", "Forward", "Guard", "Coach", "Played quarterback in school"])
def test_ambiguous_positions_and_captions_do_not_veto_a_set(position):
    assert not local_reader._wrong_sport({"brand": "Topps", "player_position": position})


@pytest.mark.parametrize("problem", ["hockey", "number", "publisher", "date"])
def test_mac_reader_keeps_conflicting_labels_for_review(enabled, monkeypatch, problem):
    reading = copy.deepcopy(READ)
    decision = "identify"
    if problem == "hockey":
        reading["player_position"] = "Goaltender"
        warning = match_evidence.SPORT_CONFLICT
    else:
        decision = "review"
        field, warning = {
            "number": ("card_number", "Different card numbers appear on this card. Check both faces."),
            "publisher": ("brand", "Different publishers appear on this card. Check both faces and the set."),
            "date": ("year", "Different publisher dates appear on this card. Check the issue year."),
        }[problem]
        reading[field] = ""
        reading["identify_note"] = warning
        reading["evidence"].update(warning=warning, sure=False)
        if problem == "number":
            reading["evidence"]["number"] = ""
    answer(monkeypatch, decision, PAIR | {"reading": reading})
    assert post(enabled)[0] == 200
    assert wait(enabled).state == "done"
    row = rows(enabled)[0]
    assert not row.get("card_code") and not row.get("price_ungraded")
    detail = identity_review.detail(enabled, "A")
    assert detail["status"] == "review" and detail["check_pair"] and not detail["quick"]
    assert detail["warning"] == warning


@pytest.mark.parametrize("mode", ["bare-name", "alias", "price-only", "other-year", "wrong-sport", "wrong-team",
                                  "disputed", "missing-back", "unknown-maker", "unrelated", "exact-team"])
@pytest.mark.usefixtures("csv_mirror")
def test_mac_reader_checks_other_issuers_both_face_names_and_the_sport(enabled, monkeypatch, mode):
    reading = copy.deepcopy(READ)
    if mode in ("bare-name", "alias"):
        lines = ["Pete Rose #320"]
        if mode == "alias":
            lines.insert(0, "Peter Rose #320")
        sets.add_set(enabled.library, "1975", "O-Pee-Chee", lines, "fixture")
    elif mode in ("price-only", "other-year", "unrelated"):
        year = "1976" if mode == "other-year" else "1975"
        title = "Johnny Bench" if mode == "unrelated" else "Peter Rose | Pete Rose"
        with (enabled.library / prices.GUIDE_FILE).open("a", newline="") as out:
            csv.DictWriter(out, fieldnames=prices.GUIDE_COLUMNS).writerow(
                dict(year=year, brand="O-Pee-Chee", player=title, card_number="320", price_ungraded="55"))
    elif mode in ("wrong-team", "exact-team"):
        sets.add_set(enabled.library, "1975", "Topps", ["Chicago Cubs #320|2.50"], "fixture")
        reading.update(player="CHICAGO CUBS", team="Cubs" if mode == "exact-team" else "Royals")
        reading["evidence"].update(front="Chicago Cubs", back="Chicago Cubs")
    elif mode == "missing-back":
        reading["evidence"]["back"] = ""
    elif mode == "wrong-sport":
        reading["player_position"] = "Defensive Tackle"
    elif mode == "unknown-maker":
        reading["brand"] = "Bowman"
    payload = PAIR | {"reading": reading, "suggestions": [{k: reading[k] for k in ROSE}]}
    answer(monkeypatch, "dispute" if mode == "disputed" else "identify", payload)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and not job.problem and job.as_dict()["card_ids"] == ["A"], job.as_dict()
    row = rows(enabled)[0]
    if mode in ("unrelated", "exact-team"):
        assert row["card_code"] and row["price_ungraded"] == "2.50"
        return
    assert not row.get("card_code") and not row.get("price_ungraded")
    detail = identity_review.detail(enabled, "A")
    assert detail["status"] == "review" and detail["warning"] and not detail["quick"], detail
    assert detail["check_pair"] == (mode in ("wrong-team", "wrong-sport", "disputed"))


@pytest.mark.parametrize("method", ["replace", "rewrite"])
@pytest.mark.parametrize("when", ["read", "commit"])
@pytest.mark.usefixtures("csv_mirror")
def test_guide_change_preserving_mtime_and_length_cannot_bind_an_older_reader_reply(enabled, monkeypatch, method, when):
    guide = enabled.library / prices.GUIDE_FILE
    old = guide.stat()

    def change():
        data = guide.read_bytes()
        assert b"2.50" in data
        path = guide.with_suffix(".new") if method == "replace" else guide
        path.write_bytes(data.replace(b"2.50", b"9.98"))
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        if method == "replace":
            path.replace(guide)
        assert (guide.stat().st_size, guide.stat().st_mtime_ns) == (old.st_size, old.st_mtime_ns)

    saved = activity._event

    def update(*args, **kwargs):
        saved(*args, **kwargs)
        change()

    with monkeypatch.context() as active:
        if when == "commit":
            active.setattr(activity, "_event", update)
        answer(active, callback=change if when == "read" else None)
        assert post(enabled)[0] == 200
        job = wait(enabled)
    assert job.state == ("failed" if when == "read" else "done") and "card_ids" not in job.as_dict()
    if when == "commit":
        assert "1 skipped" in job.problem and not activity.recent(enabled.library)["items"]
    assert not rows(enabled)[0].get("card_code") and not rows(enabled)[0].get("price_ungraded")
    assert not identity_drafts.records(enabled.library)
    answer(monkeypatch)
    assert post(enabled)[0] == 200
    assert wait(enabled).state == "done"
    assert rows(enabled)[0]["price_ungraded"] == "9.98"


def test_dispute_hides_an_unknown_source_without_deleting_the_saved_amount(enabled, monkeypatch):
    columns, cards = app.read_catalogue(enabled.library)
    cards[0].update(price_ungraded="14", price_psa9="250")
    app.write_catalogue(enabled.library, columns, cards)
    answer(monkeypatch, "dispute", PAIR | {"reading": READING})
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and "1 saved for review" in job.message
    row = rows(enabled)[0]
    assert row["price_ungraded"] == "14" and row["price_psa9"] == "250"
    current = next(r for r in enabled.state()["cards"] if r["card_id"] == "A")
    assert current["price_unconfirmed"] and not current["price_ungraded"] and not current["price_psa9"]
    assert not current["submission_eligible"]


@pytest.mark.parametrize("competitor", ["year", "publisher", "title", "alias", "price-only", "two-digits",
                                         "shorter", "same-number", "number", "wrong", "confirmed", "review"])
@pytest.mark.usefixtures("csv_mirror")
def test_number_with_a_nearby_year_needs_the_independent_read(enabled, competitor):
    other = {"two-digits": "331", "shorter": "32", "same-number": "320"}.get(competitor, "321")
    maker = "Topps Football" if competitor == "publisher" else "Topps"
    name = "Pete Smith" if competitor == "title" else "Pete Rose"
    lines = [f"{name} #{other}|7.50"]
    if competitor == "alias":
        lines.insert(0, f"Peter Rose #{other}|3.99")
    if competitor == "price-only":
        with (enabled.library / prices.GUIDE_FILE).open("a", newline="") as out:
            csv.DictWriter(out, fieldnames=prices.GUIDE_COLUMNS).writerow(
                dict(year="1974", brand="Topps", player=name, card_number=other, price_ungraded="7.50"))
    else:
        sets.add_set(enabled.library, "1974", maker, lines, "fixture")
    reply = dict(decision="review" if competitor == "review" else "identify", payload=PAIR)
    if competitor in ("confirmed", "same-number"):
        reply["verified_number"] = "320"
    if competitor in ("wrong", "number"):
        reply["verified_number"] = "321" if competitor == "wrong" else "32"
    helper(enabled, HEADER + f"print(json.dumps(dict({reply!r}, id=item['id'])),flush=True)\n")
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "done" and not job.problem, job.as_dict()
    card = rows(enabled)[0]
    if competitor in ("confirmed", "publisher", "two-digits", "shorter", "title"):
        assert card["card_code"] and card["price_ungraded"] == "2.50"
        return
    assert not card.get("card_code") and not card.get("price_ungraded")
    detail = identity_review.detail(enabled, "A")
    if competitor != "review":
        assert detail["status"] == "review" and detail["warning"] and not detail["quick"], detail
    if competitor in ("wrong", "number"):
        assert detail["check_pair"] and detail["warning"] == match_evidence.WRONG_NUMBER


@pytest.mark.parametrize("mode", ["review", "dispute", "embedded", "empty", "numeric", "non-ascii", "oversize",
                                  "blank", "null", "boolean"])
def test_extra_number_is_strictly_a_local_decimal_confirmation(enabled, mode):
    reply = dict(decision=mode if mode in ("review", "dispute") else "identify", payload=PAIR)
    if mode == "embedded":
        reply["payload"] = PAIR | {"verified_number": "320"}
    else:
        reply["verified_number"] = {"empty": "", "blank": " 3", "non-ascii": "３２０", "oversize": "0320",
                                    "numeric": 320, "null": None, "boolean": True}.get(mode, "320")
    helper(enabled, HEADER + f"print(json.dumps(dict({reply!r}, id=item['id'])),flush=True)\n")
    before = snapshot(enabled)
    assert post(enabled)[0] == 200
    job = wait(enabled)
    assert job.state == "failed" and job.done == 0 and snapshot(enabled) == before
