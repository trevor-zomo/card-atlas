"""A pale surround can pass the colour test for warm paper, including across a shadow."""

from io import BytesIO

import pytest
from PIL import Image, ImageOps

from card_grading import app, app_cards, capture, centering, grader, prices, scan_backing, scans
from synthetic_surround import scanner_surround
from test_export_backing import api as service_fixture

service = service_fixture


def _page(stock=(220, 216, 207), *, shadow=False, clear=False):
    # Genuine paper width 9/51 (15/85). The 14 px of backing on either side
    # would yield 23/65 (26/74) if included. Neither width is a measurement hint.
    face = Image.new("RGB", (750, 1050), stock)
    face.paste((12, 11, 6), (9, 35, 699, 1015))
    face.paste((12, 86, 141), (14, 40, 694, 1010))
    face.paste((160, 125, 65), (237, 310, 429, 770))
    if clear:
        return ImageOps.expand(face, 14, (162, 199, 222))
    page = scanner_surround(face, 14, 120)
    if shadow:
        for x in (11, 764):
            page.paste((147, 158, 161), (x, 14, x + 3, 1064))
    return page


def _other():
    face = Image.new("RGB", (750, 1050), (8, 7, 8))
    face.paste((240, 238, 233), (30, 215, 720, 1015))
    face.paste((32, 114, 77), (38, 223, 712, 1007))
    return scanner_surround(face, 14, 4321)


def _working(image):
    data = BytesIO()
    image.save(data, "JPEG", quality=95, dpi=(300, 300))
    with Image.open(data) as saved:
        return saved.copy()


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("shadow", [False, True])
def test_opposing_backing_bands_dispute_the_first_paper_position(turn, shadow):
    page = scans.rotated_card(_working(_page(shadow=shadow)), turn)
    candidate, _ = centering.measure_scan(page, for_review=True)
    assert candidate.landmark_conflict
    assert centering.measure_centering(page) is None


@pytest.mark.parametrize("stock", [(227, 223, 214), (235, 230, 218), (246, 242, 231)])
@pytest.mark.parametrize("shadow", [False, True])
def test_distinct_paper_keeps_its_uneven_cut_despite_a_local_cool_mark(stock, shadow):
    page = _page(stock, shadow=shadow)
    page.paste((197, 206, 214), (14, 480, 19, 535))
    result = centering.measure_centering(_working(page))
    assert result and abs(result.left - 9) <= 1 and abs(result.right - 51) <= 1


@pytest.mark.parametrize("side", ["front", "back"])
def test_only_the_disputed_face_loses_its_ratio(side):
    pair = (_working(_page()), _working(_other()))
    front, back = pair if side == "front" else pair[::-1]
    row = app_cards.measure_images([(front, back, False, 300)], 300)
    assert row[scan_backing.PRINT_CONFLICT] == side
    assert bool(row.get("centering_worst")) == (side == "back")
    assert row["condition_grade"] and row["corners_seen"] == row["back_corners_seen"] == "4"
    assert prices.scan_grade(row) is None and not grader.batch_eligible(row)


@pytest.mark.parametrize("kind", ["clear", "texture", "shadow"])
def test_imported_working_jpeg_preserves_corner_evidence_and_pauses_a_false_gain(service, tmp_path, kind):
    front, back = tmp_path / "front.png", tmp_path / "back.png"
    _page(clear=kind == "clear", shadow=kind == "shadow").save(front, dpi=(300, 300))
    _other().save(back, dpi=(300, 300))
    row, = capture.import_cards([capture.CardScan(front, back)], service.library, "Box", preserve_sides=True, dpi=300)
    view = service.measure_card(row["card_id"])
    saved, = app.read_catalogue(service.library)[1]
    assert saved["corners_seen"] == saved["back_corners_seen"] == "4"
    if kind == "clear":
        assert view["centering_left_right"] == "15/85" and str(view["scan_grade"]) == "5"
        assert not view["grade_review"]["ai_paused"]
    else:
        assert saved[scan_backing.PRINT_CONFLICT] == "front" and not saved.get("centering_worst")
        assert not view["scan_grade"] and view["grade_review"]["ai_paused"]
        with pytest.raises(app.ApiError):
            service.ai_grade_card(row["card_id"])


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_one_side_can_count_backing_while_the_opposite_is_correct(turn):
    page = _page(clear=True)
    page.paste((199, 209, 220), (0, 0, 14, page.height))
    candidate, _ = centering.measure_scan(scans.rotated_card(_working(page), turn), for_review=True)
    assert candidate.landmark_conflict
    assert getattr(candidate, ("left", "top", "right", "bottom")[turn // 90]) == 23
    assert getattr(candidate, ("right", "bottom", "left", "top")[turn // 90]) == 51


def test_a_partial_cool_strip_and_local_mark_do_not_dispute_the_real_edge():
    page = _page(clear=True)
    page.paste((199, 209, 220), (0, 250, 14, 565))
    page.paste((75, 86, 99), (50, 14, 132, 18))
    result = centering.measure_centering(_working(page))
    assert result and (result.left, result.right) == (9, 51)
