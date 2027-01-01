"""A recovered narrow white edge cannot validate the other three margins."""

import pytest
from PIL import Image

from card_grading import app, app_cards, capture, centering, grader, prices, scan_backing, scans
from synthetic_surround import scanner_surround
from test_centering_paper_edge import _other, _working
from test_export_backing import api as offline_fixture

service = offline_fixture


def _narrow(*, pale=True, stock=(221, 216, 203), narrow=8):
    # All coordinates are on the card. At 300 dpi the 8 px right border
    # needs independent backing evidence. The top is 27 px, never 41 px.
    face = Image.new("RGB", (750, 1050), stock)
    face.paste((20, 21, 32), (18, 27, 750 - narrow, 925))
    face.paste((44, 98, 115), (22, 31, 746 - narrow, 921))
    image = scanner_surround(face, 14, 100)
    shadow = (164, 175, 188)
    image.paste(shadow, (0, 0, 14, 1078))
    image.paste(shadow, (764, 0, 778, 1078))
    image.paste(shadow, (0, 1064, 778, 1078))
    if not pale:
        image.paste(shadow, (0, 0, 778, 14))
    return image


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("stock", [(221, 216, 203), (220, 216, 207)])
def test_narrow_edge_recovery_still_checks_the_other_axis(turn, stock):
    image = scans.rotated_card(_working(_narrow(stock=stock)), turn)
    candidate, _ = centering.measure_scan(image, for_review=True)
    assert getattr(candidate, ("right", "bottom", "left", "top")[turn // 90]) == 8
    assert getattr(candidate, ("top", "right", "bottom", "left")[turn // 90]) == 41
    assert candidate.landmark_conflict
    assert centering.measure_centering(image) is None


@pytest.mark.parametrize("narrow", [8, 10, 15])
def test_true_narrow_and_uneven_margins_remain_measurable(narrow):
    image = _working(_narrow(pale=False, narrow=narrow))
    assert centering.measure_centering(image) == centering.Centering(18, narrow, 27, 125)
    result = app_cards.measure_images([(image, _other(), False, 300)], 300)
    assert prices.scan_grade(result) == 5


def test_a_recovered_edge_does_not_clear_a_misplaced_border_after_import(service, tmp_path):
    front, back = tmp_path / "front.png", tmp_path / "back.png"
    _narrow().save(front, dpi=(300, 300))
    _other().save(back, dpi=(300, 300))
    row, = capture.import_cards([capture.CardScan(front, back)], service.library, "Box", preserve_sides=True, dpi=300)
    view = service.measure_card(row["card_id"])
    saved, = app.read_catalogue(service.library)[1]
    assert saved["corners_seen"] == saved["back_corners_seen"] == "4"
    assert saved["condition_grade"] and saved["corner_wear"]
    assert saved[scan_backing.PRINT_CONFLICT] == "front"
    assert not saved.get("centering_worst") and not grader.batch_eligible(saved)
    assert not view["scan_grade"] and view["grade_review"]["ai_paused"]
    with pytest.raises(app.ApiError):
        service.ai_grade_card(row["card_id"])
