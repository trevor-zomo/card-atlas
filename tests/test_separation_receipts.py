"""Releasing a linked pass is never approval of a modified surviving image."""

from contextlib import closing

import pytest

from card_grading import activity, app, app_cards, duplicates, evidence_checks, protection, scan_backing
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
