"""Mid-edge screening is independent of marks, corner wear, and clearance."""

from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import boundary, edge_review, rgb

MAT = (198, 207, 215)
WHITE = (245, 245, 238)


def _card(dpi, stock=WHITE, mat=MAT):
    s = dpi // 300
    image = Image.new("RGB", (770 * s, 1070 * s), mat)
    image.paste(stock, (10 * s, 10 * s, 760 * s, 1060 * s))
    return image


def _screen(image, dpi, jpeg=False, excluded=()):
    if jpeg:
        buf = BytesIO()
        image.save(buf, format="JPEG", quality=95)
        image = Image.open(buf)
    _, plan = boundary.measurement_plan(image, False)
    pixels = rgb.pixels(plan.apply(image) if plan else image)
    return edge_review.inspect(pixels, dpi, excluded)


@pytest.mark.parametrize("dpi", (300, 600))
@pytest.mark.parametrize("jpeg", (False, True))
@pytest.mark.parametrize("turn, side", list(enumerate(("left", "top", "right", "bottom"))))
def test_local_break_or_mask(dpi, jpeg, turn, side):
    s = dpi // 300
    for colour, expected in ((MAT, "backing_intrusion"), ((0, 0, 0), "obscured")):
        image = _card(dpi)
        image.paste(colour, (0, 370 * s, 25 * s, 411 * s))
        result = _screen(image.rotate(-90 * turn, expand=True), dpi, jpeg)
        assert [name for name, info in result.items() if info.get("findings")] == [side]
        finding, = result[side]["findings"]
        assert finding["kind"] == expected
        assert abs(finding["at_pct"] - (36.5 if turn in (0, 3) else 63.5)) <= 1
        assert 1.5 <= finding["span_mm"] <= 3.5


@pytest.mark.parametrize("stock", (WHITE, (246, 241, 217), (10, 10, 10), (235, 120, 30)))
def test_tapered_gap_with_backing(stock):
    image = _card(600, stock)
    ImageDraw.Draw(image).polygon(((20, 740), (49, 781), (20, 821)), fill=MAT)
    assert _screen(image, 600)["left"]["findings"][0]["kind"] == "backing_intrusion"


@pytest.mark.parametrize("mat", (MAT, (175, 180, 186), (175, 175, 175)))
def test_shadows_stain_dark_print_and_inset_rule(mat):
    for start, colour in ((20, (187, 187, 180)), (20, (175, 175, 168)), (20, (211, 166, 119)),
                          (20, (0, 0, 0)), (21, mat)):
        image = _card(600, mat=mat)
        image.paste(colour, (start, 740, 50, 822))
        assert _screen(image, 600)["left"]["findings"] == []


def test_unknown_resolution_crop_and_excluded_edge_cannot_supply_support():
    image = _card(600)
    image.paste(MAT, (20, 740, 50, 822))
    pixels = rgb.pixels(image)
    for scale in (None, 0, 100, 300, float("inf"), float("nan")):
        assert all(v["unseen"] == "scale_or_format" for v in edge_review.inspect(pixels, scale).values())
    assert edge_review.inspect(pixels, 600, ("left",))["left"] == {"unseen": "excluded"}
    assert edge_review.inspect(pixels[:, 20:], 600)["left"] == {"unseen": "no_fit"}
    assert all("unseen" in v for v in edge_review.inspect(np.zeros_like(pixels), 600).values())


def test_padded_miniature_does_not_establish_standard_scale():
    pixels = np.empty((1000, 736, 3), dtype=np.uint8)
    pixels[:] = MAT
    pixels[31:969, 31:706] = WHITE
    assert all(v["unseen"] == "stock_size" for v in edge_review.inspect(pixels, 300).values())


def test_matching_ink_cannot_be_distinguished_from_backing_in_one_image():
    image = _card(600)
    # A printed patch reaching the cut may have exactly the colour of the backing.
    image.paste(MAT, (20, 740, 50, 822))
    finding, = _screen(image, 600)["left"]["findings"]
    assert set(finding) == {"kind", "at_pct", "span_mm"}
    assert finding["kind"] == "backing_intrusion"


@pytest.mark.parametrize("dpi", (300, 600))
def test_dark_stripe_outside_and_backing_like_gap_need_review(dpi):
    s = dpi // 300
    image = _card(dpi)
    image.paste((60, 60, 60), (9 * s, 370 * s, 10 * s, 411 * s))
    assert _screen(image, dpi)["left"]["findings"] == []
    image.paste(MAT, (10 * s, 370 * s, 25 * s, 411 * s))
    finding, = _screen(image, dpi)["left"]["findings"]
    assert finding["kind"] == "obscured"


@pytest.mark.parametrize("dpi", (300, 600))
def test_do_not_bridge_a_printed_line_inside_the_edge(dpi):
    s = dpi // 300
    image = _card(dpi)
    image.paste(MAT, (10 * s, 370 * s, 25 * s, 411 * s))
    image.paste((0, 0, 0), (10 * s, 370 * s, 10 * s + 1, 411 * s))
    assert _screen(image, dpi)["left"]["findings"] == []
