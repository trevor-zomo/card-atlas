"""A broken panel and a line of upright title marks on light stock need different treatment."""

import pytest
from PIL import Image, ImageOps

from card_grading import app_cards, centering, grader, prices, scan_backing, scans
from test_centering_integrity import panel


def print_on_stock(stock, *, broken_panel=False, worn=False):
    tone = (stock,) * 3
    face = Image.new("RGB", (750, 1050), tone)
    ink = (166, 42, 36)
    if broken_panel:
        face.paste(ink, (112, 43, 638, 85))
        for x in (252, 428):
            face.paste(tone, (x, 43, x + 66, 85))
    elif not worn:
        # Inside the same central band as the plain-border measurement.
        for x in range(190, 525, 53):
            face.paste(ink, (x, 43, x + 35, 85))
    face.paste((240, 238, 233), (42, 190, 704, 1015))
    face.paste((32, 114, 77), (50, 198, 696, 1007))
    if worn:
        for x in (45, 134, 386, 458, 671):
            face.paste((222, 212, 201), (x, 0, x + 14, 6))
    return ImageOps.expand(face, 12, (162, 199, 222))


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_neutral_title_does_not_turn_into_a_favorable_centering_ratio(turn):
    front = scans.rotated_card(print_on_stock(155), turn)
    back = scans.rotated_card(panel((30, 30, 215, 35), letters=False), turn)
    assert centering.measure_centering(front) is None
    row = app_cards.measure_images([(front, back, False, 300)], 300)
    assert row[scan_backing.PRINT_CONFLICT] == "front"
    assert not row.get("centering_worst") and not grader.batch_eligible(row)
    assert prices.scan_grade(row) is None
    assert row["corners_seen"] == row["back_corners_seen"] == "4"


@pytest.mark.parametrize("stock", [155, 175, 215, 245])
def test_wide_panels_and_scuffed_edges_do_not_imply_a_disputed_title(stock):
    broken = centering.measure_centering(print_on_stock(stock, broken_panel=True))
    worn = centering.measure_centering(print_on_stock(stock, worn=True))
    assert broken and broken.top == 43
    assert worn and worn.top >= 190


def test_an_unreadable_corner_stays_unreadable_when_the_print_is_held():
    front = ImageOps.expand(print_on_stock(155).crop((12, 12, 762, 1062)), 12, (189, 196, 204))
    back = panel((30, 30, 215, 35), letters=False)
    row = app_cards.measure_images([(front, back, False, 300)], 300)
    assert row[scan_backing.PRINT_CONFLICT] == "front"
    assert row["corners_seen"] == "0" and row["back_corners_seen"] == "4"
