"""Import layout and nominal JPEG density cannot hide an interrupted edge."""

import csv
import hashlib
import io

import pytest

from card_grading import app, app_cards, capture, evidence_checks, grader, scan_backing
from synthetic_surround import textured_backing
from test_export_backing import api as service_fixture
from test_export_backing import page

service = service_fixture


def imported_pair(library, route, dpi=300, *, interrupted=True):
    scale = 1 if dpi < 450 else 2
    front = page(1, (768, 1078)).resize((768 * scale, 1078 * scale))
    if interrupted:
        front.paste(textured_backing((28 * scale, 52 * scale), 47), (0, 411 * scale))
    back = page(3017, (762, 1062)).resize((762 * scale, 1062 * scale))
    drop = (library if route == "internal" else library.parent) / "drop"
    drop.mkdir(parents=True)
    names = ("scan_0001.jpg", "scan_0002.jpg") if route == "alternating" else ("card.jpg", "card_b.jpg")
    paths = tuple(drop / name for name in names)
    for image, path in zip((front, back), paths, strict=True):
        image.save(path, quality=95, dpi=(dpi, dpi))
    if route in ("named", "alternating"):
        row, = capture.import_folder(drop, library, "Box", preserve_sides=True)
    else:
        row, = capture.import_cards([capture.CardScan(*paths)], library, "Box", preserve_sides=True)
    return row["card_id"]


@pytest.mark.parametrize("route,dpi", [
    ("internal", 300), ("named", 300), ("alternating", 300),
    ("direct", 299), ("direct", 301), ("direct", 304), ("direct", 599), ("direct", 601),
])
def test_interrupted_edge_holds_without_manufacturing_backing(service, route, dpi):
    cid = imported_pair(service.library, route, dpi)
    service.measure_card(cid)
    service.update_card(cid, {"triage": "submit"})
    _, rows = app.read_catalogue(service.library)
    saved, = rows
    assert saved["edge_review"] == "front left edge at 41% from top"
    assert saved["corners_seen"] == saved["back_corners_seen"] == "4"
    assert not saved.get("backing_sites") and not saved.get("front_backing")
    assert app_cards.intact_sources(service.library, saved)
    assert service._card_result(saved, rows)["grade_review"]["ai_paused"]
    with pytest.raises(app.ApiError):
        service.ai_grade_card(cid)
    line, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    assert not line["scan_grade"] and not line["judged_grade"]


@pytest.mark.parametrize("route", ["internal", "direct", "named"])
def test_estimate_receipt_cannot_substitute_for_missing_measurements(service, route):
    lib = service.library
    cid = imported_pair(lib, route, interrupted=False)
    service.measure_card(cid)
    columns, rows = app.read_catalogue(lib)
    row, = rows
    result = dict(grade=7, expected_grade=7, probs={7: 1.0})
    grader.apply_grade_to_row(row, result, media=grader.pair_digest(lib, row))
    receipt = row[scan_backing.MEASURE_MEDIA]
    assert receipt and row.get("scan_grade") and not evidence_checks.problem(lib, rows, cid, grading=True)
    row[scan_backing.MEASURE_MEDIA] = ""
    app.write_catalogue(lib, columns, rows)
    assert not evidence_checks.problem(lib, rows, cid)
    assert evidence_checks.problem(lib, rows, cid, grading=True) == scan_backing.RECHECK
    assert not service._card_result(row, rows)["scan_grade"]
    with pytest.raises(app.ApiError):
        service.ai_grade_card(cid)
    service.measure_card(cid)
    _, fresh = app.read_catalogue(lib)
    assert fresh[0][scan_backing.MEASURE_MEDIA] == receipt
    assert not evidence_checks.problem(lib, fresh, cid, grading=True)
    assert service._card_result(fresh[0], fresh)["scan_grade"] == row["scan_grade"]


@pytest.mark.parametrize("route,dpi,stale", [
    ("direct", 300, False), ("direct", 301, True), ("named", 300, True), ("internal", 300, True),
])
def test_only_newly_checked_layouts_need_to_refresh_an_existing_receipt(service, route, dpi, stale):
    lib = service.library
    cid = imported_pair(lib, route, dpi, interrupted=False)
    service.measure_card(cid)
    _, rows = app.read_catalogue(lib)
    row, = rows
    original = scan_backing.assessment_key(row, row | {scan_backing.MEASURE_MEDIA: ""})
    if route == "direct":
        original = "direct-perimeter-v2:" + original
    source = grader.measurement_source(lib, row)
    old = hashlib.sha256((source + original).encode()).hexdigest()
    assert row[scan_backing.MEASURE_MEDIA] == grader.measurement_key(lib, row)
    row[scan_backing.MEASURE_MEDIA] = old
    assert not evidence_checks.problem(lib, rows, cid)
    assert evidence_checks.problem(lib, rows, cid, grading=True) == (scan_backing.RECHECK if stale else "")
