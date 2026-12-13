import base64
import io

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import boundary, grader

BACKING = (182, 190, 198)


def _card(colour, rim=32):
    card = Image.new("RGB", (450, 630), colour)
    card.paste((43, 102, 62), (rim, rim, 450 - rim, 630 - rim))
    # Distinct corner marks make reflections, clipping and rotations visible.
    card.paste((210, 78, 60), (1, 1, 15, 15))
    card.paste((93, 171, 212), (435, 615, 449, 629))
    return card


@pytest.mark.parametrize("colour", [(245, 242, 231), (5, 4, 6), (224, 52, 40)])
@pytest.mark.parametrize("landscape", [True, False])
def test_uneven_surround_preserves_every_card_pixel(colour, landscape):
    card = _card(colour)
    if landscape:
        card = card.transpose(Image.Transpose.ROTATE_90)
    scan = ImageOps.expand(card, (7, 12, 14, 8), fill=BACKING)
    result = boundary.grading_view(scan)
    assert result.size == card.size
    assert result.tobytes() == card.tobytes()


@pytest.mark.parametrize("colour", [(255, 255, 255), (242, 238, 219), (8, 8, 8)])
def test_tight_printed_border_is_not_a_matte(colour):
    card = _card(colour, rim=12)
    assert boundary.grading_view(card) is card


def test_slight_skew_is_straightened_and_corner_marks_survive():
    card = _card((242, 238, 225))
    tilted = ImageOps.expand(card, 16, fill=BACKING).rotate(
        1.5, resample=Image.Resampling.BICUBIC, fillcolor=BACKING
    )
    out = boundary.grading_view(tilted)
    assert abs(out.width - card.width) <= 4 and abs(out.height - card.height) <= 4
    assert out.getpixel((7, 7))[0] > 180 and out.getpixel((7, 7))[1] < 100
    assert out.getpixel((out.width - 7, out.height - 7))[2] > 190
    # The interior edge should now be parallel to the image edge.
    rows = np.asarray(out)[75:-75, :, 0]
    assert np.ptp((rows < 100).argmax(axis=1)) <= 2


@pytest.mark.parametrize("angle,colour", [(-7.7, (245, 242, 231)), (-1.2, (6, 5, 6)), (4.1, (224, 52, 40))])
@pytest.mark.parametrize("landscape", [True, False])
def test_deskew_is_a_rigid_rotation_with_measured_backing(angle, colour, landscape):
    card = _card(colour)
    if landscape:
        card = card.transpose(Image.Transpose.ROTATE_90)
    tilted = ImageOps.expand(card, 12, fill=BACKING).rotate(
        -angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=BACKING
    )
    encoded = io.BytesIO()
    tilted.save(encoded, format="JPEG", quality=95)
    scan = Image.open(encoded)
    original = scan.tobytes()
    plan = boundary.alignment(scan)
    assert plan.angle == pytest.approx(angle, abs=0.06)
    view = plan.apply(scan)
    # JPEG colour bleed moves a saturated edge by up to one pixel on each side.
    assert view.size == pytest.approx([n + 6 for n in card.size], abs=2)
    assert boundary.alignment(view) is None
    assert scan.tobytes() == original
    for i in (0, view.width - 1):
        for j in (0, view.height - 1):
            assert view.getpixel((i, j)) == pytest.approx(BACKING, abs=15)
    a, b, _, c, d, _ = plan.matrix
    assert a * d - b * c == pytest.approx(1)
    assert a * b + c * d == pytest.approx(0)


def test_deskew_refuses_clipped_tips_large_angles_and_a_skewed_print_with_square_edges():
    card = _card((245, 242, 231))
    scan = ImageOps.expand(card, 12, fill=BACKING)
    crooked_print = card.rotate(3, fillcolor=(245, 242, 231))
    for image in (scan.rotate(-4, fillcolor=BACKING),
                  scan.rotate(10, expand=True, fillcolor=BACKING),
                  scan.rotate(0.08, expand=True, fillcolor=BACKING),
                  ImageOps.expand(crooked_print, 8, fill=BACKING)):
        assert boundary.alignment(image) is None


def test_preview_only_angle_cannot_trigger_a_second_crop_in_the_ai_grader():
    card = _card((245, 242, 231))
    clipped = ImageOps.expand(card, 6, fill=BACKING).rotate(-1.1, Image.Resampling.BICUBIC, fillcolor=BACKING)
    angle, plan = boundary.detect_tilt(clipped)
    assert angle == pytest.approx(1.1, abs=0.05) and plan is None
    assert boundary.grading_view(clipped) is clipped


def test_brown_stock_survives_shadow_black_rotation_fill_and_jpeg_compression():
    # A dark shadow is stronger than the gradual transition to paper. The
    # backing above the black fill is still visible at the lower right.
    ramp = np.array([
        (174, 179, 185), (171, 176, 181), (169, 172, 177), (166, 168, 174),
        (163, 165, 170), (160, 161, 165), (157, 157, 161), (154, 153, 156),
        (151, 147, 146), (146, 138, 135), (139, 126, 119), (131, 110, 97),
        (132, 108, 90), (134, 107, 86),
    ], dtype=np.uint8)
    y, x = np.indices((968, 700))
    distance = np.minimum.reduce((x, 699 - x, y, 967 - y))
    pixels = ramp[np.minimum(distance, len(ramp) - 1)]
    pixels[-2:, 430:] = 0
    pixels[5:9, 20:-20] = (35, 35, 36)
    scan = Image.fromarray(pixels)
    encoded = io.BytesIO()
    scan.save(encoded, format="JPEG", quality=90)
    for image in (scan, Image.open(encoded)):
        view = boundary.grading_view(image)
        assert abs(view.width - 682) <= 3 and abs(view.height - 950) <= 3
        assert view.getpixel((300, 6))[0] > 100


def test_indeterminate_or_non_card_inputs_are_left_alone():
    for im in [
        Image.new("RGB", (80, 112)), Image.new("RGB", (450, 630), BACKING),
        ImageOps.expand(_card((230, 70, 10)), (15, 0, 0, 0), fill=BACKING),
        Image.new("RGB", (960, 540), BACKING),
        Image.fromarray(np.random.default_rng(14).integers(0, 256, (630, 450, 3), dtype=np.uint8)),
    ]:
        assert boundary.grading_view(im) is im


def test_grading_aligns_before_resizing_and_leaves_source_intact(tmp_path):
    card = _card((240, 230, 225))
    scan = ImageOps.expand(card, (10, 12, 8, 5), fill=BACKING)
    payloads = []
    for name, im in (("original", scan), ("dark", ImageOps.expand(scan, 6, fill=(45,) * 3)),
                     ("light", ImageOps.expand(scan, 6, fill=(220,) * 3))):
        path = tmp_path / f"{name}.png"
        im.save(path)
        original = path.read_bytes()
        payloads.append(grader._encode_side(path, max_side=320))
        assert path.read_bytes() == original
    assert len(set(payloads)) == 1
    with Image.open(io.BytesIO(base64.b64decode(payloads[0]))) as sent:
        assert sent.height == 320
