import datetime as dt
import json

import pytest

from card_grading import activity, app, backup, catalogue, specimens
from card_grading.app_settings import ApiError


@pytest.fixture
def api(tmp_path):
    library = tmp_path / "library"
    (library / "images").mkdir(parents=True)
    rows = []
    for i in range(3):
        row = dict(card_id=f"c{i}", batch="box", position=str(i), scanned_at="2026-01-01", status="ok",
                   year="1975", brand="TOPPS MINI", card_number="228", player="TEST NAME", dpi="300",
                   own_grade="9", ai_grade="7", ai_model="frozen-1", triage="submit")
        for side in ("front", "back"):
            name = f"images/c{i}_{side}.jpg"
            (library / name).write_bytes(name.encode())
            row[side + "_file"] = name
        rows.append(row)
    rows[1].update(same_as="c0", duplicate="rescan", dpi="600")
    rows[2].update(same_as="c0", duplicate="copy")
    app.write_catalogue(library, list(rows[0]), rows)
    return app.CardApp(library, url="http://127.0.0.1:9")


def submit(api, cid="c0"):
    v = specimens.detail(api, cid)
    return specimens.record(api, dict(action="submit", submitted=v["today"], reference="Order 1",
                                      card_id=cid, version=v["version"]))


def returned(info, **values):
    return dict(action="return", grade="8", certificate="01234567", evidence="PSA holder", confirmed=True,
                verified_date=info["today"], card_id=info["card_id"], version=info["version"],
                submission_id=info["records"][0]["id"]) | values


def test_copy_rescan_reversibility_and_backup(api, tmp_path):
    rows = app.read_catalogue(api.library)[1]
    initial = specimens.registry(api.library, rows)
    assert initial["c1"]["specimen_id"] == initial["c0"]["specimen_id"] != initial["c2"]["specimen_id"]
    assert len({r["capture_id"] for r in initial.values()}) == 3
    rows[1]["duplicate"] = "copy"
    split = specimens.registry(api.library, rows)
    assert split["c1"]["specimen_id"] == initial["c1"]["own_specimen_id"] != initial["c0"]["specimen_id"]
    rows[1]["duplicate"] = "rescan"
    assert specimens.registry(api.library, rows) == initial
    with pytest.raises(ApiError):
        submit(api, "c1")
    value = submit(api)
    assert specimens.detail(api, "c1")["records"] == value["records"]
    assert specimens.detail(api, "c2")["records"] == []
    assert not app.read_catalogue(api.library)[1][0]["triage"]
    destination = tmp_path / "backup"
    destination.mkdir()
    backup.back_up(api.library, destination)
    restored = app.CardApp(destination / "library")
    assert specimens.detail(restored, "c0") == value


def test_evidence_stale_writes_frozen_prediction_and_corrections(api):
    v = submit(api)
    with pytest.raises(ApiError):
        submit(api)
    future = str(dt.date.today() + dt.timedelta(days=1))
    for override in (dict(confirmed=False), dict(grade="9.5"), dict(certificate="0"), dict(verified_date=future),
                     dict(verified_date="1990-01-01"), dict(evidence="AI"), dict(submission_id="other")):
        with pytest.raises(ApiError):
            specimens.record(api, returned(v, **override))
    catalogue.upsert_card(api.library, {"card_id": "c0", "ai_grade": "4", "ai_model": "changed"})
    with pytest.raises(ApiError, match="changed"):
        specimens.record(api, returned(v))
    v = specimens.detail(api, "c0")
    result = specimens.record(api, returned(v))
    entry = result["records"][0]
    assert (entry["ai_grade"], entry["ai_model"], entry["difference"]) == ("7", "frozen-1", "+1")
    assert app.read_catalogue(api.library)[1][0]["own_grade"] == "9"
    event = activity.history(api.library, card_id="c0")["items"][0]
    assert event["kind"] == "grading" and not event["can_undo"]
    with pytest.raises(ApiError):
        activity.undo(api, {"id": event["id"]})
    second = submit(api, "c2")
    with pytest.raises(ApiError, match="already recorded"):
        specimens.record(api, returned(second, certificate="1234567"))
    assert specimens.detail(api, "c2")["records"][0]["status"] == "submitted"
    voided = specimens.record(api, returned(result, action="void"))
    assert voided["records"][0]["status"] == "voided"
    assert specimens.record(api, returned(second))["records"][0]["status"] == "returned"
    snapshot = json.loads(catalogue.review_data(api.library, "SELECT snapshot FROM grading_submissions")[0][0])
    assert "grade" not in snapshot and snapshot["ai_grade"] == "7"
    assert len(snapshot["hashes"]) == 2
