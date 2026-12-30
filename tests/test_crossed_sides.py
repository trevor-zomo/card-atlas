"""Direct focused and adversarial tests for conservative crossed front/back artwork checks."""

from __future__ import annotations

import io
import math

import cv2
import numpy as np
import pytest
from PIL import Image, ImageFilter

from card_grading import crossed_sides as cs
from card_grading.crossed_sides import crossed_sides

CREAM_RGB = (242, 236, 218)
FRONT_PALETTE = {
    "frame": (180, 92, 78),
    "banner": (165, 96, 78),
    "logo_main": (190, 90, 68),
    "logo_accent": (145, 76, 56),
    "panel": (196, 108, 82),
    "subpanel": (168, 100, 78),
    "footer": (154, 88, 72),
}
BACK_PALETTE = {
    "frame": (72, 128, 182),
    "banner": (88, 136, 176),
    "logo_main": (68, 130, 186),
    "logo_accent": (56, 104, 156),
    "panel": (82, 144, 196),
    "subpanel": (66, 148, 142),
    "footer": (96, 110, 172),
}
TOP_STRIPES = [
    (215, 55, 55),
    (225, 145, 35),
    (55, 175, 65),
    (35, 155, 215),
    (130, 65, 205),
    (215, 65, 155),
]
FRONT_BLOCKS = [
    (460, 210, 640, 330, (215, 186, 176)),
    (110, 540, 340, 660, (218, 190, 178)),
]
BACK_BLOCKS = [
    (110, 210, 320, 300, (186, 206, 218)),
    (420, 510, 640, 620, (190, 208, 220)),
]
SAME_COLOR_FRONT_BLOCKS = [
    (450, 190, 655, 370, (206, 178, 168)),
    (100, 510, 350, 690, (210, 182, 172)),
]
SAME_COLOR_BACK_BLOCKS = [
    (100, 190, 340, 360, (206, 178, 168)),
    (400, 490, 650, 670, (210, 182, 172)),
]


def _card_face(
    seed: int,
    palette: dict[str, tuple[int, int, int]],
    blocks: list[tuple[int, int, int, int, tuple[int, int, int]]],
    *,
    top_stripes: list[tuple[int, int, int]] | None = None,
    back_accent: bool = False,
) -> Image.Image:
    """750x1050 (300 dpi) synthetic card sharing a common layout with distinct face artwork."""
    h, w = 1050, 750
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), CREAM_RGB, dtype=np.uint8)
    noise = rng.integers(-2, 3, size=(h, w, 3), dtype=np.int16)
    img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    cv2.rectangle(img, (55, 55), (695, 995), palette["frame"], 12)
    if top_stripes:
        stripe_w = (683 - 67) // len(top_stripes)
        for idx, col in enumerate(top_stripes):
            cv2.rectangle(img, (67 + idx * stripe_w, 67), (67 + (idx + 1) * stripe_w - 2, 145), col, -1)
    else:
        cv2.rectangle(img, (67, 67), (683, 145), palette["banner"], -1)
    cv2.circle(img, (270, 410), 100, palette["logo_main"], -1)
    cv2.circle(img, (270, 410), 60, CREAM_RGB, -1)
    cv2.rectangle(img, (220, 390), (460, 430), palette["logo_accent"], -1)
    cv2.rectangle(img, (370, 660), (630, 850), palette["panel"], -1)
    cv2.rectangle(img, (120, 750), (310, 910), palette["subpanel"], -1)
    cv2.rectangle(img, (110, 935), (640, 972), palette["footer"], -1)
    if back_accent:
        cv2.rectangle(img, (120, 670), (310, 730), (74, 158, 120), -1)
    for x1, y1, x2, y2, col in blocks:
        cv2.rectangle(img, (x1, y1), (x2, y2), col, -1)
    return Image.fromarray(img)


def _checklist_face(seed: int, *, last_number: str) -> Image.Image:
    """Near-identical monochrome checklist layout differing only in one printed entry."""
    rng = np.random.default_rng(seed)
    ink = (50, 55, 65)
    img = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(img, (40, 45), (710, 1005), ink, 13)
    cv2.rectangle(img, (85, 100), (665, 245), ink, -1)
    cv2.putText(img, "CHECKLIST", (108, 195), cv2.FONT_HERSHEY_DUPLEX, 1.8, CREAM_RGB, 4)
    for row in range(11):
        nums = [str(n) for n in rng.integers(100, 999, 5)]
        if row == 9:
            nums[-1] = last_number
        cv2.putText(img, " ".join(nums), (98, 320 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.3, ink, 3)
    cv2.rectangle(img, (85, 905), (430, 965), (115, 120, 130), -1)
    return Image.fromarray(img)


def _apply_tint(
    image: Image.Image,
    gains: tuple[float, float, float],
    bias: tuple[int, int, int] = (0, 0, 0),
) -> Image.Image:
    arr = np.asarray(image, dtype=np.float32) * np.array(gains, dtype=np.float32) + np.array(bias, dtype=np.float32)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _jpeg_roundtrip(image: Image.Image, quality: int = 78) -> Image.Image:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    with Image.open(buf) as decoded:
        return decoded.convert("RGB")


def _inner_vertical_stretch(image: Image.Image, y_scale: float) -> Image.Image:
    arr = np.asarray(image)
    h, w = arr.shape[:2]
    matrix = np.array([[1.0, 0.0, 0.0], [0.0, y_scale, (1.0 - y_scale) * h / 2.0]], dtype=np.float32)
    return Image.fromarray(cv2.warpAffine(arr, matrix, (w, h), borderValue=CREAM_RGB))


def _isoluminant_faces() -> tuple[Image.Image, Image.Image]:
    """Constant-L* faces differing exclusively in CIE a*/b* chromaticity."""
    lab_f = np.full((700, 500, 3), [60.0, 0.0, 0.0], dtype=np.float32)
    lab_b = np.full((700, 500, 3), [60.0, 0.0, 0.0], dtype=np.float32)
    cv2.rectangle(lab_f, (70, 90), (430, 260), (60.0, 35.0, 20.0), -1)
    cv2.circle(lab_f, (200, 440), 100, (60.0, -30.0, 25.0), -1)
    cv2.rectangle(lab_b, (70, 90), (430, 260), (60.0, -30.0, -25.0), -1)
    cv2.circle(lab_b, (200, 440), 100, (60.0, 35.0, -20.0), -1)
    rgb_f = np.clip(cv2.cvtColor(lab_f, cv2.COLOR_Lab2RGB) * 255.0, 0, 255).astype(np.uint8)
    rgb_b = np.clip(cv2.cvtColor(lab_b, cv2.COLOR_Lab2RGB) * 255.0, 0, 255).astype(np.uint8)
    return Image.fromarray(rgb_f), Image.fromarray(rgb_b)


@pytest.mark.parametrize(
    "turn_b",
    [
        (None, None),
        (Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_180),
        (None, Image.Transpose.ROTATE_180),
        (Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270),
    ],
)
def test_native_and_rotated_genuine_vs_crossed(turn_b):
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)

    fb = front.transpose(turn_b[0]) if turn_b[0] is not None else front.copy()
    bb = back.transpose(turn_b[1]) if turn_b[1] is not None else back.copy()
    assert crossed_sides(front, back, fb, bb) is False
    assert crossed_sides(front, back, bb, fb) is True


def test_native_landscape_and_mixed_dpi_scale():
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    # 600 dpi vs 300 dpi, with pass A native landscape (2100x1500) and pass B portrait (750x1050).
    fa_land = front.resize((1500, 2100), Image.Resampling.LANCZOS).transpose(Image.Transpose.ROTATE_90)
    ba_land = back.resize((1500, 2100), Image.Resampling.LANCZOS).transpose(Image.Transpose.ROTATE_270)
    assert crossed_sides(fa_land, ba_land, front, back) is False
    assert crossed_sides(fa_land, ba_land, back, front) is True


@pytest.mark.parametrize("size", [(920, 1000), (1000, 1000)])
def test_near_square_quarter_turns_genuine_and_crossed(size):
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES).resize(size, Image.Resampling.LANCZOS)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True).resize(size, Image.Resampling.LANCZOS)
    f90 = front.transpose(Image.Transpose.ROTATE_90)
    b270 = back.transpose(Image.Transpose.ROTATE_270)
    assert crossed_sides(front, back, f90, b270) is False
    assert crossed_sides(front, back, b270, f90) is True


def test_crossed_color_only_and_same_color_common_templates():
    # Identical spatial layout differing only in warm vs cool color palette.
    color_front = _card_face(1, FRONT_PALETTE, [])
    color_back = _card_face(2, BACK_PALETTE, [])
    assert crossed_sides(color_front, color_back, color_front, color_back) is False
    assert crossed_sides(color_front, color_back, color_back, color_front) is True

    # Strictly isoluminant (constant L*) color-only common template.
    iso_front, iso_back = _isoluminant_faces()
    assert crossed_sides(iso_front, iso_back, iso_front, iso_back) is False
    assert crossed_sides(iso_front, iso_back, iso_back, iso_front) is True

    # Identical palette and layout differing only in light asymmetric interior blocks.
    block_front = _card_face(1, FRONT_PALETTE, SAME_COLOR_FRONT_BLOCKS)
    block_back = _card_face(2, FRONT_PALETTE, SAME_COLOR_BACK_BLOCKS)
    assert crossed_sides(block_front, block_back, block_front, block_back) is False
    assert crossed_sides(block_front, block_back, block_back, block_front) is True


def test_tint_white_balance_jpeg_and_color_modes():
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    tinted_f = _jpeg_roundtrip(_apply_tint(front, (0.85, 0.95, 1.15), (-15, 5, 18)))
    tinted_b = _jpeg_roundtrip(_apply_tint(back, (1.15, 0.95, 0.85), (15, -5, -18)))

    assert crossed_sides(front, back, tinted_f, tinted_b) is False
    assert crossed_sides(front, back, tinted_b, tinted_f) is True

    # Non-RGB PIL modes (RGBA, palette, grayscale) work cleanly without mutating callers' images.
    rgba_f = front.convert("RGBA")
    pal_b = back.convert("P")
    assert crossed_sides(rgba_f, pal_b, back.convert("RGBA"), front.convert("RGB")) is True
    assert rgba_f.mode == "RGBA" and pal_b.mode == "P"
    # Grayscale mode converts cleanly and catches crossed luminance-distinct layouts.
    grey_a = front.convert("L")
    grey_b = _checklist_face(42, last_number="111").convert("L")
    assert crossed_sides(grey_a, grey_b, grey_a, grey_b) is False
    assert crossed_sides(grey_a, grey_b, grey_b, grey_a) is True


def test_near_duplicate_opposite_duplex_skew_and_wb_drift_stay_false():
    side_a = _checklist_face(42, last_number="111")
    side_b = _checklist_face(42, last_number="999")

    # Opposite +-4 deg duplex skew (8 deg relative) + opposing WB drift + JPEG + blur.
    fa = _apply_tint(side_a, (1.08, 1.0, 0.92), (6, 0, -6)).rotate(4.0, fillcolor=CREAM_RGB)
    ba = _apply_tint(side_b, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.0, fillcolor=CREAM_RGB)
    fb = _jpeg_roundtrip(_apply_tint(side_a, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.0, fillcolor=CREAM_RGB))
    bb = _jpeg_roundtrip(
        _apply_tint(side_b, (1.08, 1.0, 0.92), (6, 0, -6))
        .rotate(4.0, fillcolor=CREAM_RGB)
        .filter(ImageFilter.GaussianBlur(1.2))
    )
    assert crossed_sides(fa, ba, fb, bb) is False


@pytest.mark.parametrize("mode", ["physical_crop_pm6", "inner_6pct", "inner_pm3_with_pm4deg"])
def test_near_duplicate_travel_variation_stays_false(mode):
    side_a = _checklist_face(42, last_number="111")
    side_b = _checklist_face(42, last_number="999")
    w, h = side_a.size

    if mode == "physical_crop_pm6":
        fa = side_a.resize((w, round(h * 1.06)), Image.Resampling.LANCZOS)
        ba = side_b.resize((w, round(h * 0.94)), Image.Resampling.LANCZOS)
        fb = side_a.resize((w, round(h * 0.94)), Image.Resampling.LANCZOS)
        bb = side_b.resize((w, round(h * 1.06)), Image.Resampling.LANCZOS)
    elif mode == "inner_6pct":
        fa = _inner_vertical_stretch(side_a, 1.06)
        ba = side_b.copy()
        fb = side_a.copy()
        bb = _inner_vertical_stretch(side_b, 1.06)
    else:
        fa = _inner_vertical_stretch(side_a, 1.03).rotate(4.0, fillcolor=CREAM_RGB)
        ba = _inner_vertical_stretch(side_b, 0.97).rotate(-4.0, fillcolor=CREAM_RGB)
        fb = _inner_vertical_stretch(side_a, 0.97).rotate(-4.0, fillcolor=CREAM_RGB)
        bb = _inner_vertical_stretch(side_b, 1.03).rotate(4.0, fillcolor=CREAM_RGB)

    assert crossed_sides(fa, ba, fb, bb) is False


def test_clipping_mixed_past_square_and_insufficient_overlap():
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    w, h = front.size

    # Mixed clipping: pass A bottom-clipped, pass B top-clipped and rotated 180 deg.
    fa_bot = front.crop((0, 0, w, h - 125))
    ba_bot = back.crop((0, 0, w, h - 125))
    fb_top = front.crop((0, 140, w, h)).transpose(Image.Transpose.ROTATE_180)
    bb_top = back.crop((0, 140, w, h)).transpose(Image.Transpose.ROTATE_180)
    assert crossed_sides(fa_bot, ba_bot, fb_top, bb_top) is False
    assert crossed_sides(fa_bot, ba_bot, bb_top, fb_top) is True

    # Clipped past square (750x700 -> ratio 0.933, rotates to portrait, recovered via quarter turns).
    fb_sq = front.crop((0, 350, w, h))
    bb_sq = back.crop((0, 350, w, h))
    assert crossed_sides(front, back, fb_sq, bb_sq) is False
    assert crossed_sides(front, back, bb_sq, fb_sq) is True

    # Insufficient overlap: pass A keeps top 68%, pass B keeps bottom 68% -> only ~36% overlap (<45%).
    fa_short = front.crop((0, 0, w, round(h * 0.68)))
    ba_short = back.crop((0, 0, w, round(h * 0.68)))
    fb_short = front.crop((0, round(h * 0.32), w, h))
    bb_short = back.crop((0, round(h * 0.32), w, h))
    assert crossed_sides(fa_short, ba_short, bb_short, fb_short) is False


def test_direction_symmetry_determinism_and_non_mutation():
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    w, h = front.size
    fa = front.crop((0, 0, w - 1, h - 111))  # deliberately odd dimensions
    ba = back.crop((0, 0, w - 1, h - 111))
    fb = back.crop((0, 137, w, h)).rotate(3.0, fillcolor=CREAM_RGB)
    bb = front.crop((0, 137, w, h)).rotate(-3.0, fillcolor=CREAM_RGB)
    snapshots = [im.tobytes() for im in (fa, ba, fb, bb)]

    verdict = crossed_sides(fa, ba, fb, bb)
    assert verdict is True
    assert crossed_sides(fb, bb, fa, ba) is verdict
    assert crossed_sides(ba, fa, bb, fb) is verdict
    assert crossed_sides(fa, ba, bb, fb) is False
    assert crossed_sides(fa, ba, fb, bb) is verdict

    # Exact float symmetry on pairwise similarity helper.
    pa, pb = cs._prepare(fa), cs._prepare(bb)
    assert pa is not None and pb is not None
    assert cs._pair_similarity(pa, pb) == cs._pair_similarity(pb, pa)
    assert [im.tobytes() for im in (fa, ba, fb, bb)] == snapshots


def test_blank_uniform_noise_tiny_partial_and_mirrored_abstain():
    front = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    back = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    blank = Image.new("RGB", front.size, CREAM_RGB)

    # Blank in any slot abstains.
    for quad in (
        (blank, back, back, blank),
        (front, blank, blank, front),
        (front, back, blank, front),
        (front, back, back, blank),
        (blank, blank, blank, blank),
    ):
        assert crossed_sides(*quad) is False

    # None or tiny (<32 px) or extreme sliver (downsampled min side <32) abstains.
    assert crossed_sides(None, back, back, front) is False  # type: ignore[arg-type]
    tiny = [im.resize((24, 34)) for im in (front, back, back, front)]
    assert crossed_sides(*tiny) is False
    sliver = [im.crop((0, 0, 100, 1050)) for im in (front, back, back, front)]
    assert crossed_sides(*sliver) is False

    # Minimum valid side (32x45) runs cleanly without error.
    min_quad = [im.resize((32, 45), Image.Resampling.LANCZOS) for im in (front, back, back, front)]
    assert isinstance(crossed_sides(*min_quad), bool)

    # Low contrast (<3 RMS Lab) abstains even if crossed.
    lc_f = np.full((700, 500, 3), 128, dtype=np.uint8)
    lc_b = np.full((700, 500, 3), 128, dtype=np.uint8)
    cv2.rectangle(lc_f, (80, 80), (420, 320), (132, 128, 124), -1)
    cv2.rectangle(lc_b, (80, 360), (420, 620), (124, 128, 132), -1)
    lc_a, lc_b_img = Image.fromarray(lc_f), Image.fromarray(lc_b)
    assert crossed_sides(lc_a, lc_b_img, lc_b_img, lc_a) is False

    # Independent noise and high-res crossed white noise abstain.
    rng = np.random.default_rng(7)
    n1 = Image.fromarray(rng.integers(0, 256, (1050, 750, 3), dtype=np.uint8))
    n2 = Image.fromarray(rng.integers(0, 256, (1050, 750, 3), dtype=np.uint8))
    n3 = Image.fromarray(rng.integers(0, 256, (1050, 750, 3), dtype=np.uint8))
    n4 = Image.fromarray(rng.integers(0, 256, (1050, 750, 3), dtype=np.uint8))
    assert crossed_sides(n1, n2, n3, n4) is False
    assert crossed_sides(n1, n2, n2.copy(), n1.copy()) is False

    # Partial cross (only one cross matches; other face is an unrelated third image) abstains.
    third = _card_face(99, FRONT_PALETTE, [(100, 260, 640, 780, (40, 150, 65))], top_stripes=TOP_STRIPES)
    assert crossed_sides(front, third, back, front) is False

    # Shared generic back with two different fronts abstains (not crossed).
    other_front = _card_face(
        7,
        FRONT_PALETTE,
        [(120, 220, 350, 360, (190, 90, 68)), (410, 480, 630, 620, (160, 70, 55))],
        top_stripes=TOP_STRIPES,
    )
    assert crossed_sides(front, back, other_front, back) is False

    # Identical faces on all four slots abstain.
    assert crossed_sides(front, front, front, front) is False

    # Mirrored artwork never matches as a valid physical rotation.
    assert crossed_sides(
        front,
        back,
        back.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        front.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
    ) is False


def test_lab_axes_affine_bounds_and_score_thresholds(monkeypatch):
    # Verify CIE Lab conversion yields true L* in [0, 100] and neutral a* = b* = 0 on grayscale.
    grey = np.tile(np.linspace(0, 255, 160, dtype=np.uint8)[:, None, None], (1, 114, 3))
    prepared = cs._prepare(Image.fromarray(grey))
    assert prepared is not None
    lab, _ = prepared
    assert 0.0 <= float(lab[..., 0].min()) < 20.0
    assert 80.0 < float(lab[..., 0].max()) <= 100.0
    assert float(np.max(np.abs(lab[..., 1:]))) < 0.2

    # Verify strict affine bounds: |A - I| <= 0.16, singular values in [0.9, 1.1], center shift <= 12.
    cx, cy = 48.0, 67.0
    assert cs._valid_affine(np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32), 0, 0, cx, cy)
    # 8-deg rotation: |sin 8| = 0.139 <= 0.16, sv = 1.0.
    rad = math.radians(8.0)
    rot8 = np.array(
        [[math.cos(rad), -math.sin(rad), 0.0], [math.sin(rad), math.cos(rad), 0.0]],
        dtype=np.float32,
    )
    rot8[:, 2] = np.array([cx, cy]) - rot8[:, :2] @ np.array([cx, cy])
    assert cs._valid_affine(rot8, 0, 0, cx, cy)
    # Exceeding |A - I| > 0.16 fails.
    assert not cs._valid_affine(np.array([[1.0, 0.17, 0.0], [-0.17, 1.0, 0.0]], dtype=np.float32), 0, 0, cx, cy)
    # Exceeding singular value 1.1 fails.
    assert not cs._valid_affine(np.array([[1.0, 0.0, 0.0], [0.0, 1.11, -0.11 * cy]], dtype=np.float32), 0, 0, cx, cy)
    # Below singular value 0.9 fails.
    assert not cs._valid_affine(np.array([[1.0, 0.0, 0.0], [0.0, 0.89, 0.11 * cy]], dtype=np.float32), 0, 0, cx, cy)
    # Exceeding center shift 12 px fails.
    assert not cs._valid_affine(np.array([[1.0, 0.0, 12.1], [0.0, 1.0, 0.0]], dtype=np.float32), 0, 0, cx, cy)
    # Reflection fails.
    assert not cs._valid_affine(np.array([[-1.0, 0.0, 2 * cx], [0.0, 1.0, 0.0]], dtype=np.float32), 0, 0, cx, cy)
    # Non-finite fails.
    assert not cs._valid_affine(np.array([[1.0, np.nan, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32), 0, 0, cx, cy)

    # Verify exact decision thresholds: require 4 valid scores, min(cross) >= 0.75, min(cross) - max(straight) >= 0.10.
    # This test injects scores in place of images. Exercise the complete comparison.
    monkeypatch.setattr(cs, "_straight_precludes_swap", lambda *_: False)
    dummy = Image.new("RGB", (64, 90), (0, 0, 0))
    cases = [
        ((0.75, 0.75, 0.649, 0.649), True),
        ((0.75, 0.75, 0.651, 0.651), False),
        ((0.749, 0.95, 0.20, 0.20), False),
        ((0.95, 0.749, 0.20, 0.20), False),
        ((0.80, 0.85, 0.701, 0.20), False),
        ((0.80, 0.85, 0.20, 0.701), False),
        ((0.90, 0.90, None, 0.20), False),
        ((0.90, 0.90, 0.20, None), False),
        ((None, 0.90, 0.20, 0.20), False),
        ((0.90, None, 0.20, 0.20), False),
    ]
    compare = cs._pair_similarity
    for (s_fb, s_bf, s_ff, s_bb), expected in cases:
        # Real matrix shapes let both the straight-skew check and the
        # low-contrast fallback run through the production decision path.
        tags = [np.zeros((90, 64, 3), dtype=np.float32) for _ in range(4)]
        ids = iter(tags)
        monkeypatch.setattr(cs, "_prepare", lambda _im, it=ids: (next(it), 0.71))
        lookup = {
            (id(tags[0]), id(tags[3])): s_fb,
            (id(tags[1]), id(tags[2])): s_bf,
            (id(tags[0]), id(tags[2])): s_ff,
            (id(tags[1]), id(tags[3])): s_bb,
        }

        def injected(u, v, scores=lookup, **kwargs):
            key = id(u[0]), id(v[0])
            return scores[key] if key in scores else compare(u, v, **kwargs)

        monkeypatch.setattr(cs, "_pair_similarity", injected)
        assert crossed_sides(dummy, dummy, dummy, dummy) is expected


@pytest.mark.parametrize("first,second,skip", [
    (1.0, 0.8, False), (0.8, 1.0, False), (0.90, 0.90, False),
    (0.74, 1.0, False), (0.95, 0.85, False), (0.95, 0.851, True),
    (0.96, None, False), (None, 0.96, False),
])
def test_unrefined_translation_can_only_rule_out_a_strictly_impossible_swap(monkeypatch, first, second, skip):
    a, b = np.zeros((40, 40, 3)), np.ones((40, 40, 3))

    def offsets(reference, moving):
        score = first if reference is a else second
        return [] if score is None else [(0, 0, score)]

    monkeypatch.setattr(cs, "_candidate_offsets", offsets)
    assert cs._straight_precludes_swap(a, b) is skip
    assert cs._straight_precludes_swap(b, a) is skip


def test_matching_front_avoids_refinement_and_preserves_complete_verdict(monkeypatch):
    f = _card_face(1, FRONT_PALETTE, FRONT_BLOCKS, top_stripes=TOP_STRIPES)
    b = _card_face(2, BACK_PALETTE, BACK_BLOCKS, back_accent=True)
    other = f.transpose(Image.Transpose.ROTATE_180)
    with monkeypatch.context() as patch:
        patch.setattr(cs, "_refine_ecc", lambda *_: pytest.fail("refined a decisive translation"))
        assert not crossed_sides(f, b, other, b)
    cases = [(f, b, other, b), (f, b, b, other), (b, other, f, b)]
    expected = [crossed_sides(*case) for case in cases]
    assert expected == [False, True, True]
    monkeypatch.setattr(cs, "_straight_precludes_swap", lambda *_: False)
    assert [crossed_sides(*case) for case in cases] == expected
