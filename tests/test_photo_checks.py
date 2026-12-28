"""What the check of a photo says about light on the print and about a missing corner."""

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import capture_quality

PAPER = (236, 233, 224)


def card():
    picture = Image.new("RGB", (400, 560), PAPER)
    blocks = np.random.default_rng(3).integers(15, 190, size=(18, 14, 3), dtype=np.uint8)
    picture.paste(Image.fromarray(blocks).resize((320, 480), Image.Resampling.NEAREST), (40, 40))
    return picture


def lamp(reach, wide=1.0, picture=None):
    """Light is added to the print. It is even in the middle and fades towards twice the reach."""
    y, x = np.mgrid[0:560, 0:400]
    light = 255 * np.clip(2 - np.hypot((x - 200) / wide, y - 280) / reach, 0, 1)
    return Image.fromarray(np.clip(np.asarray(picture or card()) + light[..., None], 0, 255).astype(np.uint8))


def lines():
    """White lines of the print that run through the middle of the card."""
    picture = card()
    for x in range(140, 280, 20):
        ImageDraw.Draw(picture).line((x, 60, x, 500), fill="white", width=4)
    return picture


def column():
    """The print of the card stands between wide light margins."""
    picture = card()
    for x in (0, 280):
        picture.paste(PAPER, (x, 0, x + 120, 560))
    return picture


def boxes(*colours):
    """Boxes inside each other, every one 9 pixels smaller than the one before."""
    picture = card()
    for i, colour in enumerate(colours):
        ImageDraw.Draw(picture).rectangle((90 + 9 * i, 160 + 9 * i, 310 - 9 * i, 400 - 9 * i), fill=colour)
    return picture


def sleeve():
    """A white uniform that tapers, with a shaded edge."""
    picture = card()
    outline = [(68, 257), (222, 153), (319, 221), (91, 292)]
    ImageDraw.Draw(picture).line([*outline, outline[0]], fill=(170, 170, 170), width=20, joint="curve")
    ImageDraw.Draw(picture).polygon(outline, fill="white")
    return picture


def codes(picture):
    return [issue["code"] for issue in capture_quality.visual(picture, "front")]


def test_a_card_in_even_light_needs_no_word():
    assert codes(card()) == codes(lines()) == codes(column()) == []


@pytest.mark.parametrize("picture", [
    pytest.param(lamp(60), id="small"),
    pytest.param(lamp(80), id="large"),
    pytest.param(lamp(65, wide=2.6), id="as wide as the card"),
    pytest.param(lamp(65, wide=2.6, picture=column()), id="across light margins"),
    pytest.param(lamp(60, picture=lines()), id="across white lines"),
])
def test_a_lamp_that_washes_out_the_print_is_glare(picture):
    assert codes(picture) == ["glare"]


@pytest.mark.parametrize("picture", [
    pytest.param(lamp(38), id="a ball"),
    pytest.param(boxes(PAPER, PAPER, PAPER, "black", "white"), id="a panel in a dark line on light paper"),
    pytest.param(boxes("black", PAPER, "white"), id="a panel with a margin in a dark frame"),
    pytest.param(boxes(PAPER, PAPER, PAPER, PAPER, "white"), id="a panel on light paper"),
    pytest.param(sleeve(), id="a shaded sleeve"),
])
def test_white_that_is_printed_is_no_glare(picture):
    assert codes(picture) == []


def test_a_sharp_reflection_is_still_glare():
    assert codes(boxes("white")) == ["glare"]


@pytest.mark.parametrize("share", [0.09, 0.15, 0.22])
@pytest.mark.parametrize("corner", [(0, 0), (399, 0), (0, 559), (399, 559)])
def test_a_missing_corner_is_noticed_whatever_its_size(share, corner):
    picture, (x, y), leg = card(), corner, 400 * share
    ImageDraw.Draw(picture).polygon([corner, (abs(x - leg), y), (x, abs(y - leg))], fill=(40, 36, 33))
    assert codes(picture) == ["corner"]
