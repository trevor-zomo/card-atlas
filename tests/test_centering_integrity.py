"""Conflict between a visible white rule and a dark plain reading or inferred edge."""

import pytest
from PIL import Image, ImageOps

from card_grading import (
    app_card_ops,
    app_cards,
    app_settings,
    assess,
    centering,
    condition,
    defects,
    grader,
    prices,
    scan_backing,
    scans,
)


def panel(margins=(42, 46, 190, 35), *, letters=True, clipped=False):
    left, right, top, bottom = margins
    image = Image.new("RGB", (750, 1050), (8, 7, 8))
    if letters:
        for x in range(160, 580, 50):
            image.paste((166, 42, 36), (x, 43, x + 35, 85))
    image.paste((240, 238, 233), (left, top, 750 - right, 1050 - bottom))
    image.paste((32, 114, 77), (left + 8, top + 8, 742 - right, 1042 - bottom))
    image = ImageOps.expand(image, (12, 0 if clipped else 12, 12, 12), (189, 196, 204))
    if clipped:
        scans.mark_edge(image, "top")
    return image


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_letters_are_not_the_picture_and_a_side_header_cannot_create_a_long_missing_end(turn):
    image = scans.rotated_card(panel(), turn)
    assert centering.measure_centering(image) is None
    assert centering.measure_aligned(image) is None
    sideways = panel((40, 176, 44, 22), letters=False, clipped=True)
    image = scans.rotated_card(sideways, turn)
    start = centering.scan_start(image)
    assert centering.measure_dark_framed(image, start) is None
    assert centering.measure_scan(image, start)[0] is None


def test_an_uneven_cut_is_valid_when_the_landmarks_agree():
    uneven = panel((12, 70, 40, 40), letters=False)
    assert centering.measure_centering(uneven) == centering.Centering(12, 70, 40, 40)
    framed = centering.measure_centering(panel((18, 42, 208, 42)))
    assert framed.framed and framed.left_right == "30/70"


def test_any_disputed_pass_preserves_wear_and_withholds_joint_ratios_and_trials():
    front, back = panel(), panel((12, 70, 40, 40), letters=False)
    single = (front, back, False, 300)
    other = (panel(letters=False), back, False, 300)
    observed = condition.assess(front, back, 300).columns()
    assert observed["corners_seen"] == observed["back_corners_seen"] == "4"
    for group in ([single], [single, other], [other, single]):
        columns = app_cards.measure_images(group, 300)
        assert columns[scan_backing.PRINT_CONFLICT] == "front"
        assert all(not columns.get(key) for key in assess.CENTERING_COLUMNS)
        assert prices.scan_grade(columns) is None
        assert columns["corners_seen"] == columns["back_corners_seen"] == "4"
        if len(group) == 1:
            assert observed.items() <= columns.items()
    for side, face, other_face in (("front", front, back), ("back", back, front)):
        view = defects.inspect(face, 300, side, other=other_face, with_severity=True, with_recovery=True)
        assert not view["print_path"]
        detail = view["defects"]
        assert detail["ceiling"] is detail["without_shadows"] is None
        assert detail["limiters"] == [] and not detail.get("print_frame")
        if side == "front":
            assert detail["precision"]["baseline"] is None
            assert detail["severity"]["scores"] == [None]


def test_remeasurement_and_inspection_cannot_publish_the_old_plain_ratio(tmp_path):
    (tmp_path / "images").mkdir()
    row = dict(card_id="original", batch="Box", front_file="images/front.png", back_file="images/back.png",
               dpi="300", centering_worst="55", centering_left_right="48/52", centering_top_bottom="55/45",
               scan_grade="9", grade="9", price_psa9="150", value="10")
    panel().save(tmp_path / row["front_file"], dpi=(300, 300))
    panel((12, 70, 40, 40), letters=False).save(tmp_path / row["back_file"], dpi=(300, 300))
    assert assess.centering_row(tmp_path / row["front_file"]) == {}
    assert app_cards.measure_centering(tmp_path, [row]) == 0
    assert row[scan_backing.PRINT_CONFLICT] == "front" and not grader.batch_eligible(row)
    app_settings.write_catalogue(tmp_path, list(row), [row])
    _, [saved] = app_settings.read_catalogue(tmp_path)
    view = app_cards.card_view(saved)
    assert view["grade_review"]["ai_paused"] and not view["submission_eligible"]
    for key in (*assess.CENTERING_COLUMNS, "scan_grade", "judged_grade", "grading_gain"):
        assert not view.get(key)
    ops = app_card_ops.CardOpsMixin()
    ops.library = tmp_path
    detail = ops.inspect_card(saved["card_id"])
    assert not detail["measured"] and not {"left_ratio", "top_ratio", "print_frame"} & detail.keys()
    assert detail[scan_backing.PRINT_CONFLICT] == "front"


def test_dark_ink_that_also_passes_the_two_colour_model_still_uses_the_landmark_check():
    image = Image.new("RGB", (750, 1050), (39, 39, 39))
    image.paste((240, 238, 233), (24, 210, 726, 962))
    image.paste((32, 114, 77), (32, 218, 718, 954))
    image.paste((240, 238, 233), (215, 45, 535, 89))  # short title mistaken for a rule
    image = ImageOps.expand(image, 12, (189, 196, 204))
    assert centering.measure_framed(image) is None
    assert centering.measure_centering(image) is None


@pytest.mark.parametrize("bottom", [35, 14])
def test_disputed_back_cannot_set_a_ceiling_or_supply_a_ratio_in_the_notes(bottom):
    front, back = panel((30, 30, 215, 35), letters=False), panel((42, 46, 190, bottom))
    pair = (front, back, False, 300)
    row = app_cards.measure_images([pair], 300)
    assert row[scan_backing.PRINT_CONFLICT] == "back"
    assert row["centering_worst"] == "50"  # the genuine front stays readable
    assert "back off centre" not in row["condition_note"]
    assert prices.scan_grade(row) is None
    assert row["corners_seen"] == row["back_corners_seen"] == "4"
    for side, image, other in (("front", front, back), ("back", back, front)):
        detail = defects.inspect(image, 300, side, other=other, with_severity=True)["defects"]
        assert detail["ceiling"] is detail["without_shadows"] is None
        if side == "front":
            assert detail["severity"]["scores"] == [None]
            assert all(g["name"] != "Back centering" for g in detail["severity"]["groups"])


def test_two_sustained_stretches_of_the_rule_can_disagree_with_a_title():
    image = panel()
    image.paste((32, 114, 77), (274, 202, 500, 210))
    assert centering.measure_centering(image) is None
