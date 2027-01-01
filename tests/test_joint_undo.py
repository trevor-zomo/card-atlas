"""Undo can only restore aggregate wear and estimates from the scans that supplied them."""

from contextlib import closing

import pytest

from card_grading import (
    activity,
    app,
    app_cards,
    capture,
    duplicates,
    grader,
    measurement_review,
    protection,
    scan_backing,
)
from test_protection_activity_restore import (
    _ai_result,
    _catalogue_columns,
    _make_face,
    _make_row,
    _open_app,
    _slight_variant,
    _snapshot_library,
)
from test_protection_activity_restore import _block_physical_and_network as _block_physical_and_network


def pair(root):
    front, back = _make_face(51), _make_face(52)
    first = _make_row(root, "Box1-0001", front, back, pos="1")
    peer = _make_row(root, "Box1-0002", _slight_variant(front, (180, 90, 40)),
                     _slight_variant(back, (100, 80, 50)), load_id="load-2", pos="2",
                     same_as=first["card_id"], duplicate=duplicates.RESCAN)
    return [first, peer]


def snapshot(root):
    state = _snapshot_library(root)
    assert "|" not in state["rows"][0][scan_backing.MEASURE_MEDIA]
    return state


@pytest.mark.parametrize("edit", ["none", "rotate", "replace", "lost receipts", "old merged", "old missing"])
def test_activity_checks_contributing_media_even_when_the_recorded_ids_still_match(tmp_path, edit):
    first, peer = pair(tmp_path)
    cid = first["card_id"]
    capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, _catalogue_columns(), [first, peer])
    with closing(_open_app(tmp_path)) as api:
        _, rows = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, rows, {cid}, "Joint", preview=False)
        assert run["saved"] == 1
        cols, rows = app.read_catalogue(tmp_path)
        assert "|" in rows[0][scan_backing.MEASURE_MEDIA]
        assert rows[0]["measurement_revision"] == run["id"]
        if edit.startswith("old "):
            rows[0][scan_backing.MEASURE_MEDIA] = rows[0][scan_backing.ASSESSMENT] = ""
            rows[0]["measurement_revision"] = ""
            key = scan_backing.MERGED_TIPS if edit == "old merged" else scan_backing.UNVERIFIED_TIPS
            rows[0][key] = "front top-left"
        elif edit == "lost receipts":
            rows[0][scan_backing.MEASURE_MEDIA] = ""
        grader.apply_grade_to_row(rows[0], _ai_result(9), media=grader.pair_digest(tmp_path, rows[0]))
        capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, cols, rows)

        cols, rows = app.read_catalogue(tmp_path)
        protection.withdraw_measurements(rows, {cid})
        app_cards.measure_centering(tmp_path, [rows[0]], [])
        event = activity.commit(tmp_path, "Remeasured alone", (cols, rows), focus=cid)
        if edit == "rotate":
            api.rotate_card(peer["card_id"], "back", 90)
        elif edit == "replace":
            (tmp_path / peer["back_file"]).write_bytes((tmp_path / first["back_file"]).read_bytes())
        elif edit.startswith("old ") or edit == "lost receipts":
            api.update_card(peer["card_id"], {"protection": protection.MANUAL})
            api.update_card(peer["card_id"], {"duplicate": duplicates.COPY})
        if edit == "none":
            activity.undo(api, {"id": event})
            restored = app.read_catalogue(tmp_path)[1][0]
            assert restored["measurement_revision"] == run["id"]
            assert restored["ai_grade"] == "9"
            return
        state = snapshot(tmp_path)
        with pytest.raises(app.ApiError, match="linked|contribut") as error:
            activity.undo(api, {"id": event})
        assert error.value.status == 409
        assert _snapshot_library(tmp_path) == state


@pytest.mark.parametrize("still_linked", [False, True])
def test_review_cannot_restore_evidence_excluded_from_the_new_assessment(tmp_path, still_linked):
    first, peer = rows = pair(tmp_path)
    cid = first["card_id"]
    app_cards.measure_centering(tmp_path, rows, rows)
    assert "|" in first[scan_backing.MEASURE_MEDIA]
    peer["protection"] = protection.MANUAL
    protection.withdraw_measurements(rows, {peer["card_id"]})
    if not still_linked:
        peer.update(duplicate=duplicates.COPY, same_as="")
    capture.write_catalogue(tmp_path / capture.CATALOGUE_FILE, _catalogue_columns(), rows)
    with closing(_open_app(tmp_path)) as api:
        _, rows = app.read_catalogue(tmp_path)
        _, run = measurement_review.measure(api, rows, {cid}, "Refresh solo", preview=True)
        request = dict(run_id=run["id"], card_ids=[cid])
        measurement_review.decide(api, request | {"action": "apply"})
        state = snapshot(tmp_path)
        with pytest.raises(app.ApiError, match="linked|contribut") as error:
            measurement_review.decide(api, request | {"action": "undo"})
        assert error.value.status == 409
        assert _snapshot_library(tmp_path) == state
        assert measurement_review._load(tmp_path, run["id"])["changes"][0]["state"] == "saved"


def test_aggregate_backing_and_image_receipts_must_refer_to_the_same_scans(tmp_path):
    first, peer = pair(tmp_path)
    third = _make_row(tmp_path, "Box1-0003", _make_face(91), _make_face(92), load_id="load-3", pos="3",
                      same_as=first["card_id"], duplicate=duplicates.RESCAN)
    group = [first, peer, third]
    app_cards.measure_centering(tmp_path, [first, peer], [first, peer])

    def backing(*scans):
        return "|".join(sorted(scan_backing.assessment_key(scan, first) for scan in scans))

    first[scan_backing.ASSESSMENT] = backing(first, peer)
    assert not protection.missing_contributor(tmp_path, first, group)
    first[scan_backing.ASSESSMENT] = backing(first, third)
    assert protection.missing_contributor(tmp_path, first, group)
    third[scan_backing.MEASURE_MEDIA] = first[scan_backing.MEASURE_MEDIA]
    third.update({key: first[key] for key in app_cards.MEASURE_COLUMNS if key in first})
    third[scan_backing.ASSESSMENT] = ""
    assert protection.missing_contributor(tmp_path, third, group)


def test_legacy_unrecorded_input_must_recreate_the_exact_joint_receipt(tmp_path):
    from test_protected_peer_withdrawal import _setup_repair_env

    _, rows = _setup_repair_env(tmp_path, mode="detected_retake")
    group = [row for row in rows if row["card_id"] in {"mr1", "mr2"}]
    first, peer = group
    assert not peer["back_input_sha256"]
    assert not protection.missing_contributor(tmp_path, first, group)
    assert not peer["back_input_sha256"]
    path = tmp_path / peer["back_file"]
    path.write_bytes(path.read_bytes() + b"changed")
    assert protection.missing_contributor(tmp_path, first, group)
    assert not peer["back_input_sha256"]
