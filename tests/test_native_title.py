"""Check resolved ink strokes without assuming a particular word, font or card design."""

import pytest
from PIL import Image, ImageOps

from card_grading import app, app_cards, centering, evidence_checks, grader, prices, scan_backing, scans
from test_centering_integrity import panel
from test_centering_paper_edge import _page as pale_backing
from test_centering_recovered_stock import _narrow as narrow_border
from test_detached_marks import _face as detached_marks
from test_export_backing import api as service_fixture
from test_review_receipt_migration import prior_receipt

service = service_fixture


def _face(style="title"):
    paper = (169, 171, 168)
    face = Image.new("RGB", (750, 1050), paper)
    ink = (49, 34, 84)
    # The coarse probe grid merges neighbours across the seven-pixel gap.
    for x in range(150, 550, 94):
        face.paste(ink, (x, 39, x + 55, 46))
        if style == "hollow":
            face.paste(ink, (x, 46, x + 7, 102))
            face.paste(ink, (x + 48, 46, x + 55, 102))
            face.paste(ink, (x, 95, x + 55, 102))
        elif style == "solid":
            face.paste(ink, (x, 46, x + 55, 102))
        else:
            face.paste(ink, (x + 22, 46, x + 31, 102))
        face.paste(ink, (x + 62, 39, x + 70, 82 if style == "unequal" else 102))
    face.paste((234, 232, 218), (42, 190, 704, 1015))
    face.paste((31, 122, 74), (50, 198, 696, 1007))
    return ImageOps.expand(face, 12, (162, 199, 222))


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_close_title_strokes_dispute_a_ratio_without_selecting_an_inner_margin(turn):
    image = scans.rotated_card(_face(), turn)
    candidate, _ = centering.measure_scan(image, for_review=True)
    assert candidate.landmark_conflict
    assert getattr(candidate, ("top", "right", "bottom", "left")[turn // 90]) == 39
    assert centering.measure_centering(image) is None


@pytest.mark.parametrize("style", ["solid", "hollow", "unequal"])
def test_panel_shapes_and_unrelated_marks_keep_their_outer_landmark(style):
    assert centering.measure_centering(_face(style)) == centering.Centering(42, 46, 39, 35)


@pytest.mark.parametrize("side", ["front", "back"])
def test_native_disagreement_preserves_condition_and_the_other_face(side):
    pair = (_face(), panel((30, 30, 215, 35), letters=False))
    front, back = pair if side == "front" else pair[::-1]
    row = app_cards.measure_images([(front, back, False, 300)], 300)
    assert row[scan_backing.PRINT_CONFLICT] == side
    assert row.get("centering_worst", "") == ("" if side == "front" else "50")
    assert row["condition_grade"] and row["corners_seen"] == row["back_corners_seen"] == "4"
    assert prices.scan_grade(row) is None and not grader.batch_eligible(row)


@pytest.mark.parametrize("style", ["title", "solid", "detached", "backing", "narrow"])
@pytest.mark.parametrize("version", ["stock-frame-v5:", "stock-frame-v6:", "stock-frame-v7:", "stock-frame-v8:"])
def test_old_frame_receipt_allows_only_a_quiet_recheck(service, style, version):
    lib = service.library
    (lib / "images").mkdir(parents=True, exist_ok=True)
    front = detached_marks() if style == "detached" else _face(style)
    if style == "backing":
        front = pale_backing()
    if style == "narrow":
        front = narrow_border()
    back = panel((30, 30, 215, 35), letters=False)
    row = dict(card_id="Box-0001", batch="Box", status="ok", dpi="300", card_size="standard",
               note="keep my observations", own_grade="6")
    for side, image in (("front", front), ("back", back)):
        path = lib / "images" / (side + ".jpg")
        image.save(path, quality=100, subsampling=0, dpi=(300, 300))
        row[side + "_file"] = str(path.relative_to(lib))
    raw = app_cards.measured_row(lib, row)
    if style in {"title", "detached", "backing", "narrow"}:
        assert raw.pop(scan_backing.PRINT_CONFLICT) == "front"
        raw.update(centering_left_right="48/52", centering_top_bottom="53/47", centering_worst="53")
        if style == "backing":
            raw.update(centering_left_right="26/74", centering_top_bottom="50/50", centering_worst="74")
        if style == "narrow":
            raw.update(centering_left_right="69/31", centering_top_bottom="25/75", centering_worst="75")
    row.update(raw)
    row[scan_backing.MEASURE_MEDIA] = prior_receipt(lib, row, version)
    app.write_catalogue(lib, list(row), [row])
    saved, = app.read_catalogue(lib)[1]
    assert grader.measurement_binding(lib, saved) == (row[scan_backing.MEASURE_MEDIA], True)
    issue = evidence_checks.problem(lib, [saved], saved["card_id"], grading=True)
    view = service._card_result(saved, [saved])
    if style in {"title", "detached", "backing", "narrow"}:
        assert scan_backing.FRAME_RECHECKS[issue] == {"front"}
        assert not view["centering_worst"] and not view["grading_gain"]
        assert view["grade_review"]["ai_paused"]
        if style in {"backing", "narrow"}:
            assert "scanner backing" in str(view) and not view["centering_left_right"]
    else:
        assert not issue and view["centering_worst"]
    assert view["note"] == row["note"] and view["own_grade"] == "6"
    assert app.read_catalogue(lib)[1] == [saved]
    assert grader.measurement_key(lib, saved | {"centering_worst": "91"}) != row[scan_backing.MEASURE_MEDIA]
