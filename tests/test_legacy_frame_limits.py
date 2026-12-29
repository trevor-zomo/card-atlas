"""Even a visible-only limit must not depend on a newly disputed printed border."""

import csv
import io

import pytest

from card_grading import app, app_cards, assess, evidence_checks, grader, protection, scan_backing, scans
from test_centering_integrity import panel
from test_export_backing import api as service_fixture

service = service_fixture


def old_frame(service, *, paired=False, disputed=True):
    lib = service.library
    (lib / "images").mkdir(parents=True, exist_ok=True)
    row = dict(card_id="Box-0001", batch="Box", status="ok", dpi="300", card_size="standard", triage="submit")
    faces = {"front": panel() if disputed else panel((24, 46, 40, 40), letters=False)}
    if paired:
        faces["back"] = panel((30, 30, 215, 35), letters=False)
    for side, image in faces.items():
        path = lib / "images" / f"{side}.jpg"
        scans.mark_edge(image, "top")
        image.save(path, quality=99, dpi=(300, 300), comment=image.info["comment"])
        row[side + "_file"] = str(path.relative_to(lib))
    columns = app_cards.measured_row(lib, row)
    if disputed:
        assert columns.pop(scan_backing.PRINT_CONFLICT) == "front"
        # Ratios actually returned for this image by the earlier plain-border path.
        columns.update(centering_left_right="48/52", centering_top_bottom="55/45", centering_worst="55")
    if paired:
        columns[scan_backing.MEASURE_MEDIA] = "f" * 64
    row.update(columns)
    app.write_catalogue(lib, list(row), [row])
    saved, = app.read_catalogue(lib)[1]
    return saved


@pytest.mark.parametrize("paired", [False, True])
def test_withdraw_disputed_ratio_from_unsealed_front_or_broken_paired_receipt(service, paired):
    row = old_frame(service, paired=paired)
    lib, cid = service.library, row["card_id"]
    assert not evidence_checks.holds(lib, [row])
    if paired:
        assert grader.measurement_key(lib, row) != row[scan_backing.MEASURE_MEDIA]
    else:
        assert not row.get("back_file") and not row.get(scan_backing.MEASURE_MEDIA)
    hold = evidence_checks.problem(lib, [row], cid, grading=True)
    assert scan_backing.FRAME_RECHECKS[hold] == {"front"}
    view = service._card_result(row, [row])
    assert view["grade_review"]["ai_paused"] and not view["grade_review"].get("evidence_limit")
    assert not any(view.get(k) for k in (*assess.CENTERING_COLUMNS, "condition_grade", "scan_grade", "ai_grade"))
    assert not view.get("grading_gain") and view["corner_wear"] == row["corner_wear"]
    line, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    assert not any(line[k] for k in ("centering_left_right", "centering_top_bottom", "scan_limit", "judged_grade"))
    with pytest.raises(app.ApiError):
        service.ai_grade_card(cid)
    assert app.read_catalogue(lib)[1] == [row]


@pytest.mark.parametrize("stored", [False, True])
def test_unavailable_front_needs_scan_repair_and_returns_to_review_after_restore(service, stored, monkeypatch):
    from card_grading import measurement_review

    row = old_frame(service)
    lib, cid = service.library, row["card_id"]
    path = lib / row["front_file"]
    assert not app_cards.is_stale(row)
    outside = lib / "old.jpg"
    path.rename(outside)
    original = row
    if stored:
        row = row | {"front_file": outside.name}
    with monkeypatch.context() as local:
        local.setattr(app_cards, "measure_images", lambda *a, **kw: pytest.fail("No valid front to check"))
        holds = evidence_checks.holds(lib, [row], grading=True)
        assert holds == {cid: "missing"}
        assert not measurement_review.review_ids(lib, [row], {}, holds, waiting=True)
        view = service._card_result(row, [row])
        assert view["grade_review"]["ai_paused"]
        assert not view["scan_grade"] and not view.get("grading_gain") and not view["centering_worst"]
    outside.rename(path)
    holds = evidence_checks.holds(lib, [original], grading=True)
    assert scan_backing.FRAME_RECHECKS[holds[cid]] == {"front"}
    assert measurement_review.review_ids(lib, [original], {}, holds, waiting=True) == {cid}
    assert app.read_catalogue(lib)[1] == [original]


def test_quiet_recheck_cannot_validate_an_invalid_receipt(service):
    row = old_frame(service, paired=True, disputed=False)
    assert grader.measurement_key(service.library, row) != row[scan_backing.MEASURE_MEDIA]
    assert evidence_checks.problem(service.library, [row], row["card_id"], grading=True) == scan_backing.RECHECK
    assert not service._card_result(row, [row])["scan_grade"]


@pytest.mark.parametrize("issue", ["protected", "scale"])
def test_protection_and_bad_scale_take_priority_over_legacy_frame_checks(service, issue, monkeypatch):
    row = old_frame(service)
    row.update({"protection": protection.MANUAL} if issue == "protected" else {"dpi": "600"})
    lib, cid = service.library, row["card_id"]
    app.write_catalogue(lib, list(row), [row])
    monkeypatch.setattr(app_cards, "measure_images", lambda *a, **kw: pytest.fail("A held image was remeasured"))
    hold = evidence_checks.problem(lib, [row], cid, grading=True)
    assert hold == ("" if issue == "protected" else "scale")
    view = service._card_result(row, [row])
    assert not view["scan_grade"] and not view["condition_grade"] and not view["grading_gain"]
    with pytest.raises(app.ApiError):
        service.ai_grade_card(cid)
