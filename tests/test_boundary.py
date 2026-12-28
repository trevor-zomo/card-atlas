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


def test_grading_samples_the_same_canvas_only_once(monkeypatch):
    samples = []
    sample = boundary._strips

    def count(pixels, depth):
        samples.append(pixels.shape)
        return sample(pixels, depth)

    monkeypatch.setattr(boundary, "_strips", count)
    card = _card((224, 52, 40))
    assert boundary.grading_view(card) is card
    assert samples == [(630, 450, 3)]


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


def test_grading_aligns_before_resizing_and_leaves_source_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(grader, "MAX_SEND_SIDE", 320)
    card = _card((240, 230, 225))
    scan = ImageOps.expand(card, (10, 12, 8, 5), fill=BACKING)
    payloads = []
    for name, im in (("original", scan), ("dark", ImageOps.expand(scan, 6, fill=(45,) * 3)),
                     ("light", ImageOps.expand(scan, 6, fill=(220,) * 3))):
        path = tmp_path / f"{name}.png"
        im.save(path)
        original = path.read_bytes()
        payloads.append(grader.prepare_grade_images(path)["front_b64"])
        assert path.read_bytes() == original
    assert len(set(payloads)) == 1
    with Image.open(io.BytesIO(base64.b64decode(payloads[0]))) as sent:
        assert sent.height == 320


def _captured_scan():
    """Textured backing and ink, with a clipped lower edge as in a feeder scan."""
    rng = np.random.default_rng(19)
    bed = rng.integers(0, 10, (640, 474, 3), dtype=np.uint8) + np.array((164, 171, 180), dtype=np.uint8)
    image = Image.fromarray(bed)
    image.paste(_card((242, 235, 211)), (12, 14))
    return image


@pytest.mark.parametrize("fill", [(172, 179, 195), (20, 20, 20), (255, 255, 255), (117, 117, 117)])
def test_capture_frame_recovers_uneven_margins_without_interpolation(fill):
    from card_grading import centering, condition
    source = _captured_scan()
    framed = ImageOps.expand(source, (7, 16, 10, 12), fill=fill)
    assert boundary.scan_frame(source) is None
    plan = boundary.scan_frame(framed)
    assert plan.angle == 0 and plan.apply(framed).tobytes() == source.tobytes()
    assert plan.source_point(10.5, 12.5) == [17.5, 28.5]
    assert centering.scan_start_candidates(source) == centering.scan_start_candidates(framed) == ("bottom",)
    assert condition.assess(source, cut_off=True) == condition.assess(framed, cut_off=True)
    before = condition.inspect_boundary(source, 300, "front", True)
    after = condition.inspect_boundary(framed, 300, "front", True)
    assert after["width"] == framed.width and after["height"] == framed.height
    assert after["cut_edge"] == "bottom" and after["edges"]["bottom"] == [] and not after["deskewed"]
    assert after["corners"]["bl"]["reason"] == "leading_edge"
    x, y = before["corners"]["tl"]["point"]
    assert after["corners"]["tl"]["point"] == pytest.approx([x + 7, y + 16])


@pytest.mark.parametrize("tilt", [-1.6, 1.1])
def test_rotated_capture_keeps_the_clipping_warning_on_the_same_physical_side(tilt):
    from card_grading import centering, condition
    source = _captured_scan()
    rotated = source.rotate(-tilt, Image.Resampling.BICUBIC, expand=True, fillcolor=(195, 199, 211))
    plan = boundary.scan_frame(rotated)
    assert plan.size == source.size and plan.angle == pytest.approx(tilt, abs=.04)
    assert centering.scan_start_candidates(rotated) == ("bottom",)
    view = condition.inspect_boundary(rotated, 300, "front", True)
    assert view["cut_edge"] == "bottom" and not view["edges"]["bottom"]
    assert view["corners_seen"] == 2
    assert view["corners"]["tl"]["point"] == pytest.approx(plan.source_point(12, 14), abs=1)


def test_plain_print_or_single_backing_layer_is_never_removed_as_an_export_frame():
    for colour in ((248, 245, 235), (11, 10, 12), (175, 53, 144)):
        card = _card(colour)
        assert boundary.scan_frame(card) is None
        for angle in (0, 1.9):
            scan = ImageOps.expand(card, 14, fill=BACKING).rotate(
                angle, Image.Resampling.BICUBIC, expand=True, fillcolor=BACKING)
            assert boundary.scan_frame(scan) is None
    partial = ImageOps.expand(_captured_scan(), (4, 6, 4, 0), fill=BACKING)
    assert boundary.scan_frame(partial) is None


def test_added_frame_and_tilted_paper_share_one_source_mapping():
    from card_grading import centering, condition

    bed = np.random.default_rng(12).integers(0, 8, (712, 526, 3), dtype=np.uint8)
    capture = Image.fromarray(bed + np.array((168, 175, 183), dtype=np.uint8))
    # Tilt the paper within the scan, then add a separate export margin.
    stock = _card((245, 239, 223))
    mask = Image.new("L", stock.size, 255).rotate(2.4, expand=True)
    tilted = stock.rotate(2.4, expand=True)
    capture.paste(tilted, (25, 30), mask)
    padded = ImageOps.expand(capture, (12, 8, 7, 15), fill=(125, 129, 134))
    expected, first = centering.measure_scan(capture)
    found, second = centering.measure_scan(padded)
    assert expected is not None and found == expected
    assert first is not None and first.angle == pytest.approx(-2.4, abs=.08)
    assert second is not None and second.angle == first.angle
    assert first.apply(capture).tobytes() == second.apply(padded).tobytes()
    assert second.guard == first.guard
    a = condition.inspect_boundary(capture, 300, "front")
    b = condition.inspect_boundary(padded, 300, "front")
    assert a["corners_seen"] == b["corners_seen"] == 4
    for name, corner in a["corners"].items():
        x, y = corner["point"]
        assert b["corners"][name]["point"] == pytest.approx([x + 12, y + 8])
