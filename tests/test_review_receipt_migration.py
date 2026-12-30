"""Previously sealed measurements remain evidence, not permission to bypass a newer review."""

import csv
import hashlib
import io

import pytest

from card_grading import app, app_cards, edge_review, evidence_checks, grader, scan_backing
from test_export_backing import api as service_fixture
from test_loose_scan_edges import imported_pair
from test_rim_holds import _archived_group

service = service_fixture


def prior_receipt(library, row, prefix):
    # Reproduce the stored format independently of the current receipt issuer.
    key = scan_backing.assessment_key(row, row | {scan_backing.MEASURE_MEDIA: ""})
    return hashlib.sha256((grader.measurement_source(library, row) + prefix + key).encode()).hexdigest()


def previous(service, route="direct", dpi=300, *, interrupted=False):
    lib = service.library
    cid = imported_pair(lib, route, dpi, interrupted=interrupted)
    service.measure_card(cid)
    columns, rows = app.read_catalogue(lib)
    row, = rows
    if interrupted:
        # An older assessment missed this edge. Retain the exact images and measurements.
        assert row["edge_review"]
        row["edge_review"] = ""
    prefix = "direct-perimeter-v2:" if route == "direct" and dpi == 300 else "loose-perimeter-v3:"
    row[scan_backing.MEASURE_MEDIA] = prior_receipt(lib, row, prefix)
    row["triage"] = "submit"
    grader.apply_grade_to_row(row, dict(grade=7, expected_grade=7, probs={7: 1.0}), media=grader.pair_digest(lib, row))
    app.write_catalogue(lib, columns, rows)
    saved, = app.read_catalogue(lib)[1]
    assert saved["ai_grade"] and saved["condition_grade"]
    return saved


@pytest.mark.parametrize("route,dpi", [
    ("direct", 300), ("direct", 314), ("direct", 629), ("named", 300), ("alternating", 300),
])
def test_old_estimate_and_scan_are_withheld_on_open_without_rewriting_the_receipts(service, route, dpi):
    row = previous(service, route, dpi, interrupted=True)
    lib, cid = service.library, row["card_id"]
    assert grader.measurement_key(lib, row) == row[scan_backing.MEASURE_MEDIA]
    assert not evidence_checks.problem(lib, [row], cid)
    assert evidence_checks.problem(lib, [row], cid, grading=True) == scan_backing.RECHECK
    view = service._card_result(row, [row])
    assert view["grade_review"]["ai_paused"] and not view["grade_review"].get("evidence_limit")
    assert not any(view.get(k) for k in ("ai_grade", "scan_grade", "condition_grade", "judged_grade", "grading_gain"))
    line, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    assert not line["scan_grade"] and not line["judged_grade"] and not line["est_net_gain"]
    with pytest.raises(app.ApiError):
        service.ai_grade_card(cid)
    assert app.read_catalogue(lib)[1] == [row]


@pytest.mark.parametrize("route", ["direct", "named"])
def test_quiet_prior_receipt_rechecks_once_per_file_state_until_remeasured(service, route, monkeypatch):
    row = previous(service, route)
    lib, cid = service.library, row["card_id"]
    previous_key = row[scan_backing.MEASURE_MEDIA]
    real, calls = app_cards.measure_images, []

    def count(*args, **kwargs):
        calls.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(app_cards, "measure_images", count)
    for i in range(5):
        assert not evidence_checks.problem(lib, [row | {"price_note": str(i)}], cid, grading=True)
    assert len(calls) == 1
    assert service._card_result(row, [row])["ai_grade"] == row["ai_grade"]
    assert app.read_catalogue(lib)[1] == [row]
    back = lib / row["back_file"]
    replacement = back.with_suffix(".copy")
    replacement.write_bytes(back.read_bytes())
    replacement.replace(back)
    assert not evidence_checks.problem(lib, [row], cid, grading=True)
    assert len(calls) == 2
    service.measure_card(cid)
    saved, = app.read_catalogue(lib)[1]
    assert saved[scan_backing.MEASURE_MEDIA] != previous_key
    assert saved[scan_backing.MEASURE_MEDIA] == grader.measurement_key(lib, saved)
    calls.clear()
    assert not evidence_checks.problem(lib, [saved], cid, grading=True)
    assert not calls


@pytest.mark.parametrize("side", ["front", "back", "back|front"])
def test_old_receipt_cannot_supply_a_grade_after_a_new_landmark_conflict(service, monkeypatch, side):
    row = previous(service)
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: {scan_backing.PRINT_CONFLICT: side})
    hold = evidence_checks.problem(service.library, [row], row["card_id"], grading=True)
    assert scan_backing.FRAME_RECHECKS[hold] == set(side.split("|"))
    assert app_cards.for_review(row, hold)[scan_backing.RECHECK]


@pytest.mark.parametrize("fault", ["interrupted", "replaced"])
def test_inconclusive_refresh_does_not_cache_an_all_clear(service, monkeypatch, fault):
    row = previous(service)
    lib, cid = service.library, row["card_id"]

    def uncertain(*args, **kwargs):
        if fault == "interrupted":
            raise OSError("Cannot read the front")
        front = lib / row["front_file"]
        replacement = front.with_suffix(".copy")
        replacement.write_bytes(front.read_bytes())
        replacement.replace(front)
        return {}

    with monkeypatch.context() as patch:
        patch.setattr(app_cards, "measure_images", uncertain)
        assert evidence_checks.problem(lib, [row], cid, grading=True) == scan_backing.RECHECK
    assert not evidence_checks.problem(lib, [row], cid, grading=True)


def test_single_archived_scan_rechecks_without_replacing_its_backing_receipt(tmp_path):
    for i, row in enumerate(_archived_group(tmp_path, "middle", "front", False)):
        row.update(duplicate="", same_as="")
        columns = app_cards.measured_row(tmp_path, row)
        assert not columns.get(scan_backing.MEASURE_MEDIA)
        assert bool(columns.pop("edge_review", None)) == bool(i)
        scan_backing.bind_assessment([row], columns)
        row.update(columns)
        assert row[scan_backing.ASSESSMENT] and not scan_backing.issue(row)
        before = row.copy()
        assert not evidence_checks.problem(tmp_path, [row], row["card_id"])
        hold = evidence_checks.problem(tmp_path, [row], row["card_id"], grading=True)
        assert hold == (scan_backing.RECHECK if i else "")
        assert row == before


@pytest.mark.parametrize("route", ["named", "alternating"])
def test_unpaired_folder_backing_cannot_be_migrated_to_a_clearance(service, route):
    cid = imported_pair(service.library, route, 314)
    service.measure_card(cid)
    row, = app.read_catalogue(service.library)[1]
    assert row[scan_backing.COLUMN] == "unverified"
    assert not row.get(scan_backing.MEASURE_MEDIA)
    assert service._card_result(row, [row])["grade_review"]["ai_paused"]
    with pytest.raises(app.ApiError):
        service.ai_grade_card(cid)
    assert app.read_catalogue(service.library)[1] == [row]


@pytest.mark.parametrize("pattern", ["", "middle"])
def test_linked_old_receipt_checks_each_scan_before_projecting_the_shared_result(tmp_path, pattern):
    rows = _archived_group(tmp_path, pattern, "front", False, repeat_exposure=-1)
    columns = app_cards.measured_row(tmp_path, rows[0], (rows[1],))
    current = [row | columns for row in rows]
    assert evidence_checks.joint_measurement(tmp_path, current)
    current_hold = {row["card_id"]: scan_backing.RECHECK for row in rows} if pattern else {}
    assert evidence_checks.holds(tmp_path, current, grading=True) == current_hold
    assert bool(columns.pop("edge_review", None)) == bool(pattern)
    keys = sorted(prior_receipt(tmp_path, row | columns, "") for row in rows)
    columns[scan_backing.MEASURE_MEDIA] = "|".join(keys)
    scan_backing.bind_assessment(rows, columns)
    for row in rows:
        row.update(columns)
    assert not evidence_checks.holds(tmp_path, rows)
    assert all(grader.measurement_binding(tmp_path, row) == (prior_receipt(tmp_path, row, ""), True)
               for row in rows)
    assert any(edge_review.legacy_findings(tmp_path, row) for row in rows) == bool(pattern)
    # A clean rim alone cannot establish that both old passes described
    # the same printed frame. Preserve the seals and require a new reading.
    assert not evidence_checks.joint_measurement(tmp_path, rows)
    expected = {row["card_id"]: scan_backing.RECHECK for row in rows}
    assert evidence_checks.holds(tmp_path, rows, grading=True) == expected
    assert sorted(grader.measurement_key(tmp_path, row) for row in rows) == keys
