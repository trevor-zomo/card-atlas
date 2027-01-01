"""Retry the original upload, including after an interrupted job or undo."""

import base64
import io
import threading
import time

import pytest
from PIL import Image

pytest.importorskip("cv2")

from card_grading import activity, app, capture, catalogue  # noqa: E402


def face(color):
    stream = io.BytesIO()
    Image.new("RGB", (200, 280), color).save(stream, "PNG")
    return base64.b64encode(stream.getvalue()).decode()


@pytest.fixture
def payload():
    return {"batch": "Box", "upload_id": "camera.1", "cards": [{"front": face("red"), "back": face("blue")}]}


@pytest.fixture(autouse=True)
def no_background_work(monkeypatch):
    monkeypatch.setattr(app.CardApp, "_go_on", lambda self: None)


def finish(state, expected="done"):
    deadline = time.monotonic() + 5
    while state.running("scan"):
        assert time.monotonic() < deadline
        time.sleep(.005)
    assert state.job.state == expected, state.job.message


def refused(state, body, scans=False):
    with pytest.raises(app.ApiError) as error:
        state.upload_cards(body, scan_folder=scans)
    assert error.value.status == 412


def test_upload_matches_ordered_sources_and_settings_while_running_and_after_reopen(tmp_path, payload, monkeypatch):
    original = capture.import_folder
    entered, release = threading.Event(), threading.Event()

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(capture, "import_folder", paused)
    state = app.CardApp(tmp_path)
    pair, = payload["cards"]
    retry = payload | {"batch": "box", "cards": [pair | {"front": "data:image/png;base64," + pair["front"]}]}

    def refuse_changes():
        for change in ({"protected": True}, {"batch": "Other"}, {"preserve_sides": True},
                       {"cards": [pair | {"back": face("green")}]}, {"cards": [pair | {"front": face("green")}]},
                       {"cards": [{"front": pair["back"], "back": pair["front"]}]}, {"cards": [pair, pair]},
                       {"second_look": True, "rescan_target": "Box-0002"}):
            refused(state, payload | change)
        refused(state, payload | {"scan_pairing": "named"}, scans=True)
        with pytest.raises(app.ApiError, match="cards"):
            state.upload_cards(payload | {"cards": []})

    try:
        first = state.upload_cards(payload)
        assert entered.wait(5)
        assert state.upload_cards(retry)["number"] == first["number"]
        refuse_changes()
        with pytest.raises(app.ApiError, match="still running"):
            state.upload_cards(payload | {"upload_id": "another"})
    finally:
        release.set()
    finish(state)
    state.close()
    state = app.CardApp(tmp_path)
    refuse_changes()
    assert state.upload_cards(retry)["card_ids"] == ["Box-0001"]
    assert catalogue.count_cards(tmp_path) == 1
    assert not catalogue.upload_intent(tmp_path, "another")


def test_scan_upload_remembers_pairing_replacements_and_protection(tmp_path, payload):
    state = app.CardApp(tmp_path)
    body = payload | {"scan_pairing": "named", "protected": True}
    state.upload_cards(body, scan_folder=True)
    finish(state)
    assert state.upload_cards(body, scan_folder=True)["already_added"]
    for change in ({"scan_pairing": "alternating"}, {"protected": False},
                   {"cards": [body["cards"][0] | {"replacement": True}]}):
        refused(state, body | change, scans=True)
    refused(state, payload)
    row, = app.read_catalogue(tmp_path)[1]
    assert row["protection"] == "manual" and row["front_original"] and row["back_original"]


def test_cancelled_protected_upload_can_only_retry_as_accepted(tmp_path, payload, monkeypatch):
    state = app.CardApp(tmp_path)
    body = payload | {"protected": True}
    entered, release = threading.Event(), threading.Event()
    original = capture.import_folder

    def paused(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(capture, "import_folder", paused)
        try:
            state.upload_cards(body)
            assert entered.wait(5)
            state.cancel("scan")
        finally:
            release.set()
        finish(state, "failed")
    state.close()
    assert not catalogue.upload_receipt(tmp_path, body["upload_id"]) and not app.known_uploads(tmp_path)
    assert catalogue.count_cards(tmp_path) == 0
    reopened = app.CardApp(tmp_path)
    refused(reopened, payload)
    assert not reopened.upload_cards(body).get("already_added")
    finish(reopened)
    row, = app.read_catalogue(tmp_path)[1]
    assert row["protection"] == "manual" and row["front_original"] and row["back_original"]


@pytest.mark.usefixtures("csv_mirror")
def test_commit_survives_missing_csv_history_and_deleted_rows(tmp_path, payload, monkeypatch):
    state = app.CardApp(tmp_path)
    body = payload | {"protected": True}

    def fail_mirror(*args):
        raise OSError("lost CSV mirror after commit")

    with monkeypatch.context() as patch:
        patch.setattr(catalogue, "export_csv", fail_mirror)
        state.upload_cards(body)
        finish(state, "failed")
    state.close()
    assert not app.known_uploads(tmp_path)
    reopened = app.CardApp(tmp_path)
    assert reopened.upload_cards(body)["already_added"]
    refused(reopened, payload)
    row, = app.read_catalogue(tmp_path)[1]
    assert (tmp_path / row["front_original"]).read_bytes() == base64.b64decode(body["cards"][0]["front"])
    deleted = reopened.delete_card(row["card_id"], activity.version(row))
    assert catalogue.count_cards(tmp_path) == 0
    assert reopened.upload_cards(body)["card_ids"] == [row["card_id"]]
    refused(reopened, payload)
    assert catalogue.count_cards(tmp_path) == 0
    activity.undo(reopened, {"id": deleted["activity_id"]})
    assert reopened.upload_cards(body)["already_added"] and catalogue.count_cards(tmp_path) == 1
    refused(reopened, payload)


@pytest.mark.usefixtures("csv_mirror")
def test_legacy_receipt_requires_review_and_new_history_survives_db_loss(tmp_path, payload):
    app.remember_upload(tmp_path, payload["upload_id"], payload["batch"], 1)
    state = app.CardApp(tmp_path)
    # A previous receipt has no digest. A client must keep the draft until the owner can compare.
    refused(state, payload)
    refused(state, payload | {"cards": [{"front": face("green"), "back": face("blue")}]})
    assert not state.job
    for change in ({"protected": True}, {"batch": "Other"}, {"cards": payload["cards"] * 2},
                   {"second_look": True, "rescan_target": "Box-0001"}):
        refused(state, payload | change)

    body = payload | {"upload_id": "new", "protected": True}
    state.upload_cards(body)
    finish(state)
    state.close()
    (tmp_path / "cards.db").unlink()
    reopened = app.CardApp(tmp_path)
    assert reopened.upload_cards(body)["already_added"]
    refused(reopened, body | {"protected": False})
    assert catalogue.count_cards(tmp_path) == 1


def test_reopened_targeted_receipt_survives_target_deletion_but_rejects_redirection(tmp_path, payload):
    state = app.CardApp(tmp_path)
    state.upload_cards(payload)
    finish(state)
    row, = app.read_catalogue(tmp_path)[1]
    second = payload | {"upload_id": "targeted", "second_look": True, "rescan_target": row["card_id"],
                        "rescan_stamp": row["scanned_at"]}
    state.upload_cards(second)
    finish(state)
    state.delete_card(row["card_id"])
    state.close()
    reopened = app.CardApp(tmp_path)
    assert reopened.upload_cards(second)["card_ids"] == ["Box-0002"]
    for change in ({"rescan_target": "Box-0002"}, {"rescan_code": "changed"}, {"rescan_stamp": "later"},
                   {"rescan_step": "new"}, {"second_look": False, "rescan_target": ""}):
        refused(reopened, second | change)
    assert catalogue.count_cards(tmp_path) == 1


def test_two_apps_cannot_downgrade_pending_upload_or_duplicate_it(tmp_path, payload, monkeypatch):
    a, b = app.CardApp(tmp_path), app.CardApp(tmp_path)
    original = capture.import_folder
    barrier = threading.Barrier(2)

    def both(*args, **kwargs):
        barrier.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(capture, "import_folder", both)
    body = payload | {"protected": True}
    a.upload_cards(body)
    refused(b, payload)
    b.upload_cards(body)
    finish(a)
    finish(b)
    row, = app.read_catalogue(tmp_path)[1]
    assert row["protection"] == "manual" and row["front_original"]
    assert b.upload_cards(body)["card_ids"] == a.upload_cards(body)["card_ids"] == [row["card_id"]]


def test_invalid_or_incomplete_settings_cannot_reserve_an_id(tmp_path, payload):
    state = app.CardApp(tmp_path)
    for change in ({"protected": "false"}, {"cards": [payload["cards"][0] | {"protected": True}]},
                   {"single_sided": 0}, {"check_before_add": "false"}, {"second_look": 1},
                   {"rescan_target": []}, {"rescan_step": 1}, {"preserve_sides": "true"},
                   {"single_sided": True}, {"upload_id": False}, {"second_look": True, "rescan_target": "missing"}):
        with pytest.raises(app.ApiError):
            state.upload_cards(payload | change)
    assert not state.job and not catalogue.upload_intent(tmp_path, payload["upload_id"])
    state.upload_cards(payload | {"upload_id": ""})
    finish(state)
    state.upload_cards({"batch": "Box", "cards": payload["cards"]})
    finish(state)
    assert catalogue.count_cards(tmp_path) == 2


def test_interrupted_targeted_upload_cannot_follow_a_reused_card_id(tmp_path, payload, monkeypatch):
    state = app.CardApp(tmp_path)
    state.upload_cards(payload)
    finish(state)
    columns, rows = app.read_catalogue(tmp_path)
    target, = rows
    body = payload | {"upload_id": "pending", "second_look": True, "rescan_target": target["card_id"]}

    def interrupt(*args, **kwargs):
        raise OSError("interrupted before job launch")

    monkeypatch.setattr(state, "start", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        state.upload_cards(body)
    state.close()
    assert not catalogue.upload_receipt(tmp_path, "pending")
    target.update(scanned_at="later", card_code="different")
    app.write_catalogue(tmp_path, columns, rows)
    reopened = app.CardApp(tmp_path)
    refused(reopened, body)
    assert not reopened.job and catalogue.count_cards(tmp_path) == 1
