"""A disputed archive must never supply a replacement identity or a feeder-load inference."""

from contextlib import closing
from unittest import mock

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    catalogue,
    evidence_checks,
    identify,
    identify_media,
    measurement_review,
    page_identity,
    sets,
)
from test_identify_ownership import _fake_model, _forbid_hardware
from test_set_page_review import (
    _by_id,
    _make_card_row,
    _open_app,
    _same_row,
    _setup_disputed_load,
    _strip_new_queue_fields,
    _wait_preview,
)


@pytest.fixture(autouse=True)
def no_device(monkeypatch):
    _forbid_hardware(monkeypatch)


@pytest.mark.parametrize("kind", ["same-pixels", "suspended", "same-page", "same-archive", "same-file", "clean"])
def test_disputed_reader_target_is_held_without_requesting_identification(tmp_path, monkeypatch, kind):
    _setup_disputed_load(tmp_path, restore_midrun=kind not in ("same-pixels", "suspended"))
    columns, rows = app.read_catalogue(tmp_path)
    subject = "Box71-0005"
    for row in rows:
        if row["card_id"] != subject:
            row["read_by"] = identify.BY_HAND
            continue
        if kind == "same-page":
            row["back_input_sha256"] = row["front_input_sha256"]
        if kind == "same-archive":
            row["back_original"] = row["front_original"]
        if kind == "same-file":
            row["back_file"] = row["front_file"]
    if kind == "suspended":
        # Removing a draft or shared peer before building the index must
        # never make a real page dispute invisible to the reader.
        outsider = next(r for r in rows if r["card_id"] == "Box99-0001")
        outsider["front_file"] = rows[0]["back_file"]
    app.write_catalogue(tmp_path, columns, rows)
    before = _by_id(tmp_path)
    if kind in ("same-pixels", "suspended"):
        assert subject in page_identity.disputed(tmp_path, list(before.values()))
    if kind == "suspended":
        assert "Box99-0001" in activity.shared_images(tmp_path, rows)
    requests = _fake_model(monkeypatch)
    read, _ = identify.identify_library(tmp_path, batch="Box71", redo=True, workers=1, turn_images=False)
    if kind == "clean":
        assert requests and [item["card_id"] for item in read] == [subject]
        return
    assert not requests
    assert not read
    assert subject in identify_media.holds(tmp_path, rows)[1]
    assert _same_row(before[subject], _by_id(tmp_path)[subject])


@pytest.mark.parametrize("when", ["while-reading", "before-commit"])
def test_restoring_an_archived_peer_during_identification_blocks_the_result(tmp_path, monkeypatch, when):
    missing, page = _setup_disputed_load(tmp_path, restore_midrun=True)
    columns, rows = app.read_catalogue(tmp_path)
    subject = "Box71-0005"
    for row in rows:
        if row["card_id"] != subject:
            row["read_by"] = identify.BY_HAND
    app.write_catalogue(tmp_path, columns, rows)
    before = _by_id(tmp_path)
    assert subject not in page_identity.disputed(tmp_path, list(before.values()))
    if when == "before-commit":
        original = catalogue.commit_review

        def restore_at_commit(*args, **kwargs):
            if check := kwargs.get("before_commit"):
                def restore():
                    if not missing.exists():
                        missing.write_bytes(page)
                    check()
                kwargs["before_commit"] = restore
            return original(*args, **kwargs)

        monkeypatch.setattr(catalogue, "commit_review", restore_at_commit)
    requests = _fake_model(monkeypatch, on_ask=lambda prompt, asked: (
        missing.write_bytes(page) if when == "while-reading" and not missing.exists() else None
    ))
    read, _ = identify.identify_library(tmp_path, batch="Box71", redo=True, workers=1, turn_images=False)
    assert requests and missing.exists() and subject in page_identity.disputed(tmp_path, list(before.values()))
    assert _same_row(before[subject], _by_id(tmp_path)[subject])
    assert not read


def test_identity_correction_does_not_approve_a_legacy_measurement(tmp_path, monkeypatch):
    sets.add_set(tmp_path, "1981", "Fleer", ["Steve Nicosia #371|1.00|9|17"], "fixture")
    row = _make_card_row(tmp_path, "old", player="STEVE NICOSA", year="1981", brand="FLEER",
                         card_number="371", card_code="1981-FLEER-371-NICOSA", shade=10)
    app_cards.measure_centering(tmp_path, [row])
    app.write_catalogue(tmp_path, [], [row])
    with closing(_open_app(tmp_path)) as api, mock.patch.object(app, "measured_row", return_value={
        "corners_seen": "2", "back_corners_seen": "4", "scan_grade": "6", "condition_grade": "6",
    }):
        assert _wait_preview(api, scope="card", card_id="old")["protected"] == 1
    record = _strip_new_queue_fields(tmp_path, "old")
    assert measurement_review.active(_by_id(tmp_path)["old"], measurement_review.queue_records(tmp_path)["old"])
    requests = _fake_model(monkeypatch)
    read, _ = identify.identify_library(tmp_path, redo=True, workers=1, turn_images=False)
    assert requests and len(read) == 1
    after = _by_id(tmp_path)["old"]
    assert after["card_code"] != row["card_code"] and after["player"] == "STEVE NICOSIA"
    saved = measurement_review.queue_records(tmp_path)["old"]
    assert saved["reason"] == record["reason"]
    assert measurement_review.active(after, saved)
    assert evidence_checks.holds(tmp_path, [after], grading=True)["old"] == "measurement_hold"
