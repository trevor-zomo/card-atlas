"""Releasing a linked pass is never approval of a modified surviving image."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    duplicates,
    evidence_checks,
    grader,
    protection,
    scan_backing,
)
from test_changed_measurement_sources import _alter
from test_clipped_centering import _plain_passes
from test_independent_decisions import CODE, FIELDS, OWNER, PEER
from test_protection_activity_restore import _open_app
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls
from test_set_page_review import _by_id

MEDIA = scan_backing.MEASURE_MEDIA


def _pair(root, operation):
    app.save_settings(root, {"auto": False, "notify": False})
    first, other = _plain_passes(root, clipped=False)
    for card, cid in zip((first, other), (OWNER, PEER), strict=True):
        card.update(card_id=cid, batch="Box1", status="ok", read_by="hand", card_code=CODE, **FIELDS)
    other.update(same_as=OWNER, duplicate=duplicates.RESCAN)
    scans = [first] if operation == "mark_unmeasured" else [first, other]
    app_cards.measure_centering(root, scans, scans)
    seal = first[MEDIA]
    assert len(scan_backing.receipt_parts(seal)) == len(scans)
    if not operation.startswith("mark"):
        other["protection"] = protection.MANUAL
    app.write_catalogue(root, [], [first, other])
    activity.added(root, [first])
    return first, seal


def _separate(service, op):
    if op == "delete":
        service.delete_card(PEER)
    elif op == "split":
        service.update_card(PEER, {"duplicate": duplicates.COPY})
    elif op == "bulk":
        service.decide_duplicates({"card_ids": [PEER], "duplicate": duplicates.COPY})
    elif op == "swap":
        service.swap_card(PEER)
    else:
        service.update_card(PEER, {"protection": protection.MANUAL})


@pytest.mark.parametrize("operation", ["delete", "split", "bulk", "swap", "mark", "mark_unmeasured"])
@pytest.mark.parametrize("side", ["front", "back"])
def test_changed_pixels_do_not_receive_a_new_receipt_when_another_pass_is_withdrawn(tmp_path, operation, side):
    first, seal = _pair(tmp_path, operation)
    image = tmp_path / first[side + "_file"]
    _alter(image)
    pixels = image.read_bytes()
    with closing(_open_app(tmp_path)) as service:
        _separate(service, operation)
    with closing(_open_app(tmp_path)) as service:
        saved = _by_id(tmp_path)[OWNER]
        assert saved[MEDIA] == seal
        assert image.read_bytes() == pixels
        rows = app.read_catalogue(tmp_path)[1]
        assert evidence_checks.problem(tmp_path, rows, OWNER, grading=True) in scan_backing.MEASUREMENT_RECHECKS
        for card in (next(c for c in service.state()["cards"] if c["card_id"] == OWNER),
                     service._card_result(saved, rows)):
            assert card.get("measurement_hold")
            assert not any(card.get(key) for key in ("corners_seen", "back_corners_seen", "scan_grade",
                                                      "condition_grade", "ai_grade", "grading_gain"))


@pytest.mark.parametrize("operation", ["delete", "mark", "mark_unmeasured"])
def test_unchanged_survivor_still_gets_its_independent_measurement(tmp_path, operation):
    _, seal = _pair(tmp_path, operation)
    with closing(_open_app(tmp_path)) as service:
        _separate(service, operation)
    saved = _by_id(tmp_path)[OWNER]
    assert len(scan_backing.receipt_parts(saved[MEDIA])) == 1
    assert operation == "mark_unmeasured" or saved[MEDIA] != seal
    assert saved["scan_grade"] and not evidence_checks.problem(
        tmp_path, app.read_catalogue(tmp_path)[1], OWNER, grading=True)


@pytest.mark.parametrize("operation", ["single", "peer", "ai_delete", "ai_single"])
@pytest.mark.parametrize("side", ["front", "back"])
@pytest.mark.parametrize("changed", [True, False])
def test_note_edits_and_peer_removal_do_not_approve_changed_pixels(tmp_path, operation, side, changed):
    first, stamp = _pair(tmp_path, "mark")
    columns, rows = app.read_catalogue(tmp_path)
    owner = rows[0]
    if operation in ("single", "ai_single"):
        rows = [owner]
        app_cards.measure_centering(tmp_path, rows, rows)
        stamp = owner[MEDIA]
    if operation.startswith("ai_"):
        if operation == "ai_delete":
            rows[1]["protection"] = protection.MANUAL
        owner[MEDIA] = ""
        stamp = grader.pair_digest(tmp_path, owner)
        owner.update(ai_media_sha256=stamp, ai_grade="9", ai_expected="9.00",
                     ai_model="previous", ai_probs=grader.format_probs({9: 1.0}))
        owner[grader.AI_EVIDENCE] = grader._evidence(owner, result=True)
    app.write_catalogue(tmp_path, columns, rows)
    image = tmp_path / first[side + "_file"]
    if changed:
        _alter(image)
    pixels = image.read_bytes()

    with closing(_open_app(tmp_path)) as service:
        if operation == "peer":
            service.update_card(PEER, {"note": capture.NOTE_CUT_OFF})
            if changed:
                assert _by_id(tmp_path)[OWNER][MEDIA] == stamp
        if operation in ("peer", "ai_delete"):
            service.delete_card(PEER)
        else:
            service.update_card(OWNER, {"note": capture.NOTE_CUT_OFF})
            service.update_card(OWNER, {"note": ""})

    with closing(_open_app(tmp_path)) as service:
        current = app.read_catalogue(tmp_path)[1]
        saved, = current
        shown, = service.state()["cards"]
        assert image.read_bytes() == pixels
        issue = evidence_checks.problem(tmp_path, current, OWNER, grading=True)
        if changed:
            key = grader.AI_MEDIA if operation.startswith("ai_") else MEDIA
            assert saved[key] == stamp and not saved.get("protection")
            assert issue and shown["grade_review"]["ai_paused"]
            assert not shown.get("ai_grade") and not shown.get("scan_grade") and not shown.get("corners_seen")
            assert not shown.get("submission_eligible")
            assert not service.waiting(current)[app.STEP_MEASURE]
            assert service._measure_waiting(app.Job("Measure", False)) == 0
            assert app.read_catalogue(tmp_path)[1] == current
        else:
            assert not issue and shown["scan_grade"]
            assert saved[MEDIA] and grader.measurement_binding(tmp_path, saved) == (saved[MEDIA], False)
