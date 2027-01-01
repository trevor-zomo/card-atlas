"""A printed outline requires an independent rule on each side of its ink."""

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import app_cards, prices, scan_backing, scans, surround
from test_nested_surround import COOL_BACKING, _add_noise, _card_face, _encode_jpeg, _textured_photo
from test_surround_stock_controls import _graduated_window_scan


def _single_outline(colour, scale):
    mat = Image.new("RGB", (770 * scale, 1070 * scale), (246, 243, 232))
    pen = ImageDraw.Draw(mat)
    left, top, right, bottom = (v * scale for v in (50, 50, 720, 1020))
    radius = 58 * scale
    pen.rounded_rectangle((left, top, right, bottom), radius, fill=(15, 15, 15))
    inset = 3 * scale
    inside = (left + inset, top + inset, right - inset, bottom - inset)
    pen.rounded_rectangle(inside, radius - inset, fill=colour)
    photo = _textured_photo(inside[2] - inside[0], 320 * scale, seed=19)
    mask = Image.new("L", mat.size)
    ImageDraw.Draw(mask).rounded_rectangle(inside, radius - inset, fill=255)
    layer = mat.copy()
    layer.paste(photo, (inside[0], inside[3] - photo.height))
    return _graduated_window_scan(
        Image.composite(layer, mat, mask), pad_x=18 * scale, pad_top=12 * scale,
        pad_bottom=12 * scale, dark_top=False,
    )


def test_dark_chromatic_transition_cannot_both_start_and_end_a_stripe():
    outer = [[15, 15, 15]] * 3 + [[78, 31, 32]]
    field = [[220, 50, 50]] * 30
    ink = np.array(outer + field, dtype=np.float32)
    assert surround._outlined_ink_stripe(ink, 5) is None
    ink[12:15] = [12, 12, 12]
    np.testing.assert_array_equal(surround._outlined_ink_stripe(ink, 5), field[0])


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
@pytest.mark.parametrize("colour,dpi,quality", [
    ((220, 50, 50), 600, 95),
    ((40, 100, 210), 300, 85),
    ((230, 130, 35), 300, 75),
])
def test_compressed_single_outline_cannot_promote_mat_to_paper(colour, dpi, quality, turn):
    im = scans.rotated_card(_single_outline(colour, dpi // 300), turn)
    front = _encode_jpeg(im, dpi=dpi, quality=quality)
    result = app_cards.measure_images([(front, None, False, dpi)], dpi)
    assert result.get(scan_backing.PRINT_CONFLICT) == "front"
    assert result["corners_seen"] == "0"
    assert not result.get("centering_worst")
    assert prices.scan_grade(result) is None


@pytest.mark.parametrize("stock", [(110, 135, 165), (120, 145, 175), (130, 155, 175)])
def test_black_rule_on_steel_blue_stock_is_distinct_from_a_grey_shadow(stock):
    face = _card_face(stock, margins=(45,) * 4, photo=True, rule=((15, 15, 15), 3))
    raw = _add_noise(ImageOps.expand(face, 14, COOL_BACKING))
    for image in (raw, _encode_jpeg(raw, dpi=300)):
        measured = app_cards.measure_images([(image, None, False, 300)], 300)
        assert not measured.get(scan_backing.PRINT_CONFLICT)
        assert measured["corners_seen"] == "4"
        assert measured["centering_worst"] == "50"
