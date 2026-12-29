"""Distinguish a title followed by bare stock and a complete picture from other ink."""

import csv
import io

import pytest
from PIL import Image, ImageOps

from card_grading import app, app_cards, capture, centering, grader, prices, scan_backing, scans
from test_centering_integrity import panel
from test_export_backing import api as offline_fixture

service = offline_fixture


def titled(*, stock=8, light=240, stroke=8, top=190, broken=False):
    face = Image.new("RGB", (750, 1050), (stock,) * 3)
    for x in range(160, 580, 50):
        face.paste((166, 42, 36), (x, 43, x + 35, 85))
    face.paste((light, light - 2, light - 7), (42, top, 704, 1015))
    ink = (32, 114, 77)
    face.paste(ink, (42 + stroke, top + stroke, 704 - stroke, 1015 - stroke))
    if broken:
        face.paste(ink, (187, top, 563, top + stroke))
    return ImageOps.expand(face, 12, (189, 196, 204))


@pytest.mark.parametrize("change", [
    {"light": 145}, {"stroke": 1}, {"stroke": 2}, {"broken": True}, {"top": 95}, {"stock": 98},
])
def test_the_early_title_cannot_supply_a_good_ratio(change):
    image = titled(**change)
    candidate, _ = centering.measure_scan(image, for_review=True)
    assert candidate.top == 43 and candidate.landmark_conflict
    assert centering.measure_centering(image) is None


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_disputed_back_stops_grading_with_the_front_and_wear_still_visible(turn):
    back = scans.rotated_card(titled(stroke=1), turn)
    front = scans.rotated_card(panel((30, 30, 215, 35), letters=False), turn)
    row = app_cards.measure_images([(front, back, False, 300)], 300)
    assert row[scan_backing.PRINT_CONFLICT] == "back"
    assert row["centering_worst"] == "50"
    assert row["corners_seen"] == row["back_corners_seen"] == "4"
    assert prices.scan_grade(row) is None


def test_a_solid_outer_panel_is_a_landmark_and_a_partial_inner_panel_is_inconclusive():
    outer = titled(light=145)
    outer.paste((166, 42, 36), (140, 55, 636, 97))
    inner = titled(light=145)
    inner.paste((8, 8, 8), (54, 402, 155, 641))
    for image in (outer, inner):
        assert centering.measure_centering(image) == centering.Centering(42, 46, 43, 35)
    uneven = panel((12, 70, 40, 40), letters=False)
    assert centering.measure_centering(uneven) == centering.Centering(12, 70, 40, 40)


def test_direct_remeasurement_stops_before_model_lookup_and_withholds_submission_estimates(service, tmp_path):
    paths = tmp_path / "a.png", tmp_path / "b.png"
    for image, path in zip((titled(light=145), panel((30, 30, 215, 35), letters=False)), paths, strict=True):
        image.save(path, dpi=(300, 300))
    row, = capture.import_cards([capture.CardScan(*paths)], service.library, "Box", preserve_sides=True)
    cid = row["card_id"]
    service.update_card(cid, {"price_ungraded": "4", "price_psa9": "100", "triage": "submit"})
    view = service.measure_card(cid)
    saved, = app.read_catalogue(service.library)[1]
    assert saved[scan_backing.PRINT_CONFLICT] == "front"
    assert saved["corners_seen"] == saved["back_corners_seen"] == "4"
    assert not grader.batch_eligible(saved)
    assert view["grade_review"]["ai_paused"] and not view["submission_eligible"]
    assert not service.inspect_card(cid)["measured"]
    with pytest.raises(app.ApiError, match="printed header"):
        service.ai_grade_card(cid)
    line, = csv.DictReader(io.StringIO(service.submission_csv().decode()))
    assert not any(line[k] for k in ("centering_top_bottom", "scan_grade", "judged_grade", "est_net_gain"))
