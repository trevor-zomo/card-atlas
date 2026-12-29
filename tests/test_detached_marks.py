"""Check a plain border whose first supported row consists of separate open marks."""

import io

import pytest
from PIL import Image, ImageOps

from card_grading import app_cards, centering, grader, prices, scan_backing, scans
from test_centering_integrity import panel


def _face(style="varied"):
    paper = (211, 211, 211)
    ink = (88, 47, 24)
    image = Image.new("RGB", (750, 1050), paper)
    left = 130
    for i, width in enumerate((68, 56, 83, 70, 63, 79)):
        right = left + (70 if style == "tiles" else width)
        bottom = 94 if style == "uneven" and i == 3 else 104
        image.paste(ink, (left, 41, right, bottom))
        shape = i % (2 if style == "alternating" else 3)
        if style == "boxes":
            image.paste(paper, (left + 10, 51, right - 10, bottom - 10))
        elif style == "chips":
            image.paste(paper, (left + 12, bottom - 9, right - 12, bottom))
        elif shape == 0:
            image.paste(paper, (left + 10, 51, right - 10, bottom))
        elif shape == 1:
            image.paste(paper, (left + 10, 51, right, bottom - 10))
        else:
            image.paste(paper, (left + 12, 51, right, 67))
            image.paste(paper, (left + 12, 78, right, bottom - 10))
        left = right + 12
    if style == "joined":
        image.paste(ink, (130, 42, 614, 46))
    if style == "bar":
        image.paste(ink, (150, 40, 355, 104))
    # The rule is right at the stock tolerance. Its location changes on contrast trials.
    image.paste((239, 235, 228), (42, 190, 704, 1015))
    image.paste((21, 114, 56), (50, 198, 696, 1007))
    return ImageOps.expand(image, 12, (162, 199, 222))


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_open_ink_line_is_disputed_even_when_the_inner_rule_is_unstable(turn):
    image = scans.rotated_card(_face(), turn)
    observed, _ = centering.measure_scan(image, for_review=True)
    assert observed.landmark_conflict
    assert getattr(observed, ("top", "right", "bottom", "left")[turn // 90]) == 41
    assert centering.measure_centering(image) is None


@pytest.mark.parametrize("style", ["tiles", "uneven", "alternating", "boxes", "chips", "joined", "bar"])
def test_repeated_or_interrupted_panels_keep_their_reading(style):
    result = centering.measure_centering(_face(style))
    assert result == centering.Centering(50, 54, 41, 43)


@pytest.mark.parametrize("side", ["front", "back"])
def test_jpeg_mark_dispute_retains_condition_but_withholds_grading(side):
    data = io.BytesIO()
    _face().save(data, "JPEG", quality=90)
    data.seek(0)
    clear = panel((30, 30, 215, 35), letters=False)
    with Image.open(data) as disputed:
        pair = (disputed, clear) if side == "front" else (clear, disputed)
        row = app_cards.measure_images([(*pair, False, 300)], 300)
    assert row[scan_backing.PRINT_CONFLICT] == side
    assert row["corners_seen"] == row["back_corners_seen"] == "4"
    assert row.get("centering_worst", "") == ("" if side == "front" else "50")
    assert row["condition_grade"] and not grader.batch_eligible(row)
    assert prices.scan_grade(row) is None
