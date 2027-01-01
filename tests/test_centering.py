import io

import numpy as np
import pytest
from PIL import Image

from card_grading.centering import Centering, combined, measure_centering

BORDER_COLOR = (245, 245, 238)


def make_card(left, right, top, bottom, size=(500, 700), picture=(180, 60, 50)):
    card = Image.new("RGB", size, BORDER_COLOR)
    card.paste(picture, (left, top, size[0] - right, size[1] - bottom))
    return card


def test_centred_card():
    centering = measure_centering(make_card(40, 40, 50, 50))
    assert centering == Centering(left=40, right=40, top=50, bottom=50)
    assert (centering.left_right, centering.top_bottom, centering.worst) == ("50/50", "50/50", 50.0)


@pytest.mark.parametrize("colour", [np.array([235.5, 255, 206.5]), np.array([0, 23, 44], dtype=np.uint8)])
def test_colour_thresholds_include_the_exact_boundary_even_near_black_and_white(colour):
    from card_grading import rgb

    pixels = np.random.default_rng(72).integers(0, 256, (123, 89, 3), dtype=np.uint8)
    pixels[0, 0] = (28, 23, 44)
    pixels[1, 0] = (29, 23, 44)
    expected = np.abs(pixels.astype(float) - colour).max(axis=2) > 28
    assert np.array_equal(rgb.outside_mask(pixels, colour, 28) != 0, expected)


def test_off_centre_card():
    centering = measure_centering(make_card(20, 60, 45, 55))
    assert (centering.left, centering.right, centering.top, centering.bottom) == (20, 60, 45, 55)
    assert (centering.left_right, centering.top_bottom) == ("25/75", "45/55")
    assert centering.worst == pytest.approx(75.0)


def test_measurement_survives_jpeg_compression_and_a_dark_edge():
    card = make_card(30, 50, 40, 40)
    card.paste((20, 20, 20), (0, 0, 2, 700))            # a sliver of scanner background along the left edge
    buffer = io.BytesIO()
    card.save(buffer, format="JPEG", quality=80)
    centering = measure_centering(Image.open(buffer))
    assert abs(centering.left - 30) <= 2 and abs(centering.right - 50) <= 2
    assert abs(centering.top - 40) <= 2 and abs(centering.bottom - 40) <= 2


def test_picture_with_patches_of_the_border_colour_is_still_measured():
    card = make_card(40, 40, 50, 50)
    card.paste(BORDER_COLOR, (200, 300, 300, 420))      # e.g. a white jersey in the photo
    assert measure_centering(card) == Centering(left=40, right=40, top=50, bottom=50)


def test_card_without_a_plain_border_cannot_be_measured():
    noise = np.random.default_rng(0).integers(0, 255, (700, 500, 3), dtype=np.uint8)
    assert measure_centering(Image.fromarray(noise)) is None
    assert measure_centering(Image.new("RGB", (500, 700), BORDER_COLOR)) is None   # no picture found
    assert measure_centering(Image.new("RGB", (20, 30), BORDER_COLOR)) is None     # too small


def test_the_shadow_and_backing_around_a_scanned_card_are_not_its_border():
    card = make_card(left=30, right=50, top=40, bottom=40)
    # as the feeder scans show a card: a grey shadow along two sides, and outside that a strip of white backing
    scan = Image.new("RGB", (card.width + 14, card.height + 14), (255, 255, 255))
    scan.paste((150, 150, 155), (4, 4, scan.width, scan.height))
    scan.paste(card, (0, 0))
    scan = scan.transpose(Image.Transpose.FLIP_LEFT_RIGHT)   # the shadow and the backing are now at the left
    centering = measure_centering(scan)
    assert (centering.left, centering.right) == (50, 30)
    assert (centering.top, centering.bottom) == (40, 40)


def _narrow_scan(scale=1, *, right=8, left=50, backing=14):
    # A white edge very close to the printed frame. Keep enough real backing
    # to distinguish it from a similar strip on the outside of a scan.
    card = make_card(left, right, 38, 25, size=(750, 1050))
    scan = Image.new("RGB", (750 + 2 * backing, 1050 + 2 * backing), (193, 203, 212))
    scan.paste(card, (backing, backing))
    return scan.resize((scale * scan.width, scale * scan.height), Image.Resampling.NEAREST)


@pytest.mark.parametrize("scale", [1, 2])
def test_one_narrow_white_border_has_a_fitted_paper_edge_in_both_passes(scale):
    scan = _narrow_scan(scale)
    assert measure_centering(scan, "top") == Centering(50 * scale, 8 * scale, 38 * scale, 25 * scale, cropped="top")
    turned = scan.transpose(Image.Transpose.ROTATE_180)
    assert measure_centering(turned, "bottom") == Centering(8 * scale, 50 * scale, 25 * scale, 38 * scale,
                                                          cropped="bottom")


def test_a_narrow_strip_cannot_establish_its_own_paper_edge():
    assert measure_centering(_narrow_scan(), "right") is None
    assert measure_centering(_narrow_scan(backing=0)) is None
    assert measure_centering(_narrow_scan(right=3)) is None
    assert measure_centering(_narrow_scan(left=8)) is None
    # A thin white strip beyond the shadow, with no white paper on this side.
    scan = _narrow_scan(right=0)
    scan.paste(BORDER_COLOR, (scan.width - 8, 0, scan.width, scan.height))
    assert measure_centering(scan, "top") is None


def test_mixed_resolutions_keep_fractional_widths_until_the_final_ratio():
    low, high = Centering(50, 9, 38, 24), Centering(102, 17, 76, 48)
    # Rounding 17 pixels to 8 at 300 dpi changes the reported ratio and the grade limit.
    first = combined([low, high.scaled(.5)])
    second = combined([high, low.scaled(2)])
    assert first == Centering(50.5, 8.75, 38, 24)
    assert first == second.scaled(.5)
    assert first.left_right == second.left_right == "85/15"
    assert first.worst == pytest.approx(second.worst)
