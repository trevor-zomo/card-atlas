"""Tests for card_grading.vision_pro: universal centring, surface anomaly detection,
defect heatmaps, and photometric raking-light multi-angle sweep fusion.
"""

from __future__ import annotations

import io
import json
import math

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading.centering import Centering, measure_centering
from card_grading.vision_pro import (
    RakingLightResult,
    SurfaceAnalysis,
    UniversalCenteringResult,
    analyze_raking_light_sweep,
    detect_surface_anomalies,
    measure_universal_centering,
    render_defect_heatmap,
)

# ---------------------------------------------------------------------------
# Synthetic card generators (woodgrain, metallic chrome, multi-color gradient,
# curved/foil, lighting-gradient phone photo, richly patterned card)
# ---------------------------------------------------------------------------


def _draw_rich_picture(width: int, height: int, seed: int = 7) -> np.ndarray:
    """Create a realistic-looking inner card artwork (sky, field, jersey silhouette, geometric motifs)."""
    rng = np.random.default_rng(seed)
    yy, _ = np.mgrid[0:height, 0:width].astype(np.float32)
    yn = yy / max(1, height - 1)

    pic = np.zeros((height, width, 3), dtype=np.float32)
    # Soft blue sky fading into warm stadium backdrop and green outfield
    sky = yn < 0.58
    pic[sky, 0] = 75.0 + 45.0 * yn[sky]
    pic[sky, 1] = 125.0 + 55.0 * yn[sky]
    pic[sky, 2] = 205.0 - 25.0 * yn[sky]

    field = ~sky
    pic[field, 0] = 48.0 + 30.0 * (yn[field] - 0.58)
    pic[field, 1] = 125.0 - 35.0 * (yn[field] - 0.58)
    pic[field, 2] = 52.0 + 18.0 * (yn[field] - 0.58)

    # Smooth figure silhouette (player cap + shoulders) for authentic ORB keypoints
    img_u8 = np.clip(pic, 0, 255).astype(np.uint8)
    cx, cy = int(width * 0.50), int(height * 0.42)
    cv2.ellipse(img_u8, (cx, int(height * 0.72)), (int(width * 0.28), int(height * 0.24)), 0, 0, 360, (220, 45, 50), -1)
    cv2.circle(img_u8, (cx, cy), int(width * 0.14), (218, 178, 146), -1)
    cv2.ellipse(
        img_u8, (cx, int(cy - height * 0.06)), (int(width * 0.15), int(height * 0.06)), 0, 180, 360, (25, 45, 115), -1
    )
    # Crisp printed emblem / number so ORB has abundant corner descriptors
    cv2.rectangle(
        img_u8, (int(width * 0.12), int(height * 0.10)), (int(width * 0.34), int(height * 0.22)), (240, 200, 40), -1
    )
    cv2.putText(
        img_u8, "24", (int(width * 0.42), int(height * 0.75)),
        cv2.FONT_HERSHEY_DUPLEX, 1.4, (245, 245, 245), 3, cv2.LINE_AA,
    )
    cv2.putText(
        img_u8, "ALL-STAR", (int(width * 0.18), int(height * 0.90)),
        cv2.FONT_HERSHEY_SIMPLEX, 0.75, (248, 242, 220), 2, cv2.LINE_AA,
    )

    noise = rng.normal(0.0, 2.2, size=img_u8.shape)
    return np.clip(img_u8.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def _make_woodgrain_card(
    left: int, right: int, top: int, bottom: int, size: tuple[int, int] = (500, 700), seed: int = 1
) -> Image.Image:
    """1987 Topps-style textured woodgrain border (classic measure_centering returns None)."""
    w, h = size
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    grain = (
        np.sin(xx * 0.42 + np.sin(yy * 0.04) * 3.0) * 26.0
        + np.sin(xx * 0.95 + yy * 0.02) * 14.0
        + rng.normal(0.0, 14.0, size=(h, w))
    )
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:, :, 0] = 158.0 + grain
    arr[:, :, 1] = 104.0 + grain * 0.78
    arr[:, :, 2] = 56.0 + grain * 0.55
    arr_u8 = np.clip(arr, 0, 255).astype(np.uint8)

    pw, ph = w - left - right, h - top - bottom
    pic = _draw_rich_picture(pw, ph, seed=seed + 10)
    arr_u8[top : h - bottom, left : w - right] = pic
    # Thin 2px dark frame line around picture (classic 1987 Topps detail)
    cv2.rectangle(arr_u8, (left, top), (w - right - 1, h - bottom - 1), (20, 18, 16), 2)
    return Image.fromarray(arr_u8)


def _make_metallic_chrome_card(
    left: int, right: int, top: int, bottom: int, size: tuple[int, int] = (500, 700), seed: int = 2
) -> Image.Image:
    """Metallic silver/chrome Prizm-style diagonal reflective border."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    diag = (xx / w + yy / h) * 0.5
    sheen = 150.0 + 70.0 * np.sin(diag * 7.5) + 22.0 * np.cos((xx / w - yy / h) * 11.0)
    arr = np.stack([sheen * 0.96, sheen * 0.99, np.minimum(255.0, sheen * 1.04)], axis=2)
    arr_u8 = np.clip(arr, 0, 255).astype(np.uint8)

    pw, ph = w - left - right, h - top - bottom
    arr_u8[top : h - bottom, left : w - right] = _draw_rich_picture(pw, ph, seed=seed + 20)
    return Image.fromarray(arr_u8)


def _make_gradient_border_card(
    left: int, right: int, top: int, bottom: int, size: tuple[int, int] = (500, 700), seed: int = 3
) -> Image.Image:
    """Multi-colour rainbow/two-tone smooth gradient border."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn, yn = xx / max(1, w - 1), yy / max(1, h - 1)
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:, :, 0] = 35.0 + 200.0 * yn
    arr[:, :, 1] = 70.0 + 135.0 * (1.0 - np.abs(2.0 * xn - 1.0))
    arr[:, :, 2] = 220.0 - 175.0 * yn
    arr_u8 = np.clip(arr, 0, 255).astype(np.uint8)

    pw, ph = w - left - right, h - top - bottom
    arr_u8[top : h - bottom, left : w - right] = _draw_rich_picture(pw, ph, seed=seed + 30)
    return Image.fromarray(arr_u8)


def _make_curved_foil_card(
    left: int, right: int, top: int, bottom: int, size: tuple[int, int] = (500, 700), seed: int = 4
) -> Image.Image:
    """Foil-speckled border with rounded inner picture frame corners."""
    w, h = size
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.stack([
        175.0 + 45.0 * np.sin(xx * 0.03 + yy * 0.02),
        140.0 + 50.0 * np.cos(xx * 0.02 - yy * 0.03),
        65.0 + 60.0 * np.sin(yy * 0.025),
    ], axis=2)
    # Add foil shimmer speckles across border
    sparkles = rng.random((h, w)) > 0.92
    base[sparkles] = 248.0
    arr_u8 = np.clip(base, 0, 255).astype(np.uint8)

    pw, ph = w - left - right, h - top - bottom
    pic = _draw_rich_picture(pw, ph, seed=seed + 40)
    # Create rounded-rectangle mask for the inner picture
    mask = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=28, fill=255)
    mask_bool = np.asarray(mask) > 128
    region = arr_u8[top : h - bottom, left : w - right]
    region[mask_bool] = pic[mask_bool]
    return Image.fromarray(arr_u8)


def _make_lighting_gradient_photo_card(
    left: int, right: int, top: int, bottom: int, size: tuple[int, int] = (500, 700), seed: int = 5
) -> Image.Image:
    """Simulated iPhone photo with strong uneven lighting gradient across a cream border."""
    w, h = size
    card = np.full((h, w, 3), (236, 232, 220), dtype=np.float32)
    pw, ph = w - left - right, h - top - bottom
    card[top : h - bottom, left : w - right] = _draw_rich_picture(pw, ph, seed=seed + 50).astype(np.float32)

    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Strong diagonal lamp falloff (~95 intensity swing across the card -> defeats fixed-threshold plain detector)
    illum = 0.68 + 0.45 * (xx / w) - 0.18 * (yy / h)
    shaded = np.clip(card * illum[:, :, None], 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(shaded).save(buf, format="JPEG", quality=85)
    return Image.open(buf).convert("RGB")


def _make_clean_surface_card(
    size: tuple[int, int] = (600, 840), border_color: tuple[int, int, int] = (238, 234, 224)
) -> Image.Image:
    """Clean synthetic card with smooth uniform interior gradient for controlled surface tests."""
    w, h = size
    arr = np.full((h, w, 3), border_color, dtype=np.float32)
    left, right, top, bottom = 45, 45, 55, 55
    pw, ph = w - left - right, h - top - bottom
    yy, xx = np.mgrid[0:ph, 0:pw].astype(np.float32)
    pic = np.zeros((ph, pw, 3), dtype=np.float32)
    pic[:, :, 0] = 68.0 + 38.0 * (yy / ph)
    pic[:, :, 1] = 112.0 + 32.0 * (xx / pw)
    pic[:, :, 2] = 178.0 - 30.0 * (yy / ph)
    arr[top : h - bottom, left : w - right] = pic
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _bbox_overlaps(box_a: list[float], box_b: tuple[float, float, float, float]) -> bool:
    """Return True if normalized [x, y, w, h] boxes intersect."""
    ax0, ay0, aw, ah = box_a
    bx0, by0, bw, bh = box_b
    return not (ax0 + aw < bx0 or bx0 + bw < ax0 or ay0 + ah < by0 or by0 + bh < ay0)


# ---------------------------------------------------------------------------
# 1. Universal Set-Agnostic Centring Tests (Strategy B + Strategy A)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "factory_name,factory,borders",
    [
        ("woodgrain_50_50", _make_woodgrain_card, (40, 40, 50, 50)),
        ("woodgrain_65_35", _make_woodgrain_card, (52, 28, 65, 35)),
        ("metallic_50_50", _make_metallic_chrome_card, (42, 42, 48, 48)),
        ("metallic_65_35", _make_metallic_chrome_card, (28, 52, 36, 64)),
        ("gradient_50_50", _make_gradient_border_card, (38, 38, 46, 46)),
        ("gradient_65_35", _make_gradient_border_card, (52, 28, 58, 32)),
        ("curved_foil_50_50", _make_curved_foil_card, (40, 40, 50, 50)),
        ("lighting_gradient_65_35", _make_lighting_gradient_photo_card, (28, 52, 35, 65)),
    ],
)
def test_universal_centering_beats_classic_on_modern_and_textured_borders(factory_name, factory, borders):
    left, right, top, bottom = borders
    card = factory(left, right, top, bottom)

    # Confirm classic plain-border detector fails on all of these modern/textured/uneven designs
    assert measure_centering(card) is None, f"Expected classic measure_centering to return None for {factory_name}"

    result = measure_universal_centering(card)
    assert isinstance(result, UniversalCenteringResult)
    assert isinstance(result.centering, Centering)
    assert result.method == "universal_frame"
    assert 0.4 <= result.confidence <= 1.0
    assert (result.width, result.height) == card.size

    # Border widths accurate within ±3 pixels on every side
    assert abs(result.centering.left - left) <= 3, f"{factory_name} left={result.centering.left} vs {left}"
    assert abs(result.centering.right - right) <= 3, f"{factory_name} right={result.centering.right} vs {right}"
    assert abs(result.centering.top - top) <= 3, f"{factory_name} top={result.centering.top} vs {top}"
    assert abs(result.centering.bottom - bottom) <= 3, f"{factory_name} bottom={result.centering.bottom} vs {bottom}"

    # Verify inner_box aligns with measured borders
    ix0, iy0, ix1, iy1 = result.inner_box
    assert ix0 == result.centering.left
    assert iy0 == result.centering.top
    assert ix1 == card.width - result.centering.right
    assert iy1 == card.height - result.centering.bottom

    # Verify /api/card/<id>/inspect JSON schema
    inspect = result.to_inspect_dict()
    expected_keys = {
        "measured", "width", "height", "left", "right", "top", "bottom",
        "left_ratio", "top_ratio", "method", "confidence",
    }
    assert set(inspect.keys()) == expected_keys
    assert inspect["measured"] is True
    assert inspect["method"] == "universal_frame"
    expected_lr = 100.0 * left / (left + right)
    assert abs(inspect["left_ratio"] - expected_lr) <= 4.0
    # Must be cleanly JSON-serializable
    json.dumps(inspect)


def test_reference_aligned_centering_accuracy():
    """Strategy A projects a same-set reference card's known inner frame via ORB+RANSAC."""
    # Create a master printed sheet (artwork + patterned woodgrain frame) and cut two copies:
    # copy 1 (reference) well-centred, copy 2 (target) miscut off-centre 65/35 left-right and 35/65 top-bottom!
    sheet_w, sheet_h = 620, 820
    full_sheet = np.asarray(_make_woodgrain_card(100, 100, 110, 110, size=(sheet_w, sheet_h), seed=19))
    # Sheet inner picture lives at x=[100..520], y=[110..710] (420x600 picture)

    # Reference card cut symmetrically: 40px left/right, 50px top/bottom -> 500x700 card
    ref_crop = full_sheet[60:760, 60:560]
    ref_img = Image.fromarray(ref_crop)
    ref_cent = Centering(left=40, right=40, top=50, bottom=50, top_share=0.5)

    # Target card cut shifted +12px right and -15px up -> left=52, right=28 (65/35), top=35, bottom=65 (35/65)
    target_crop = full_sheet[75:775, 48:548]
    target_img = Image.fromarray(target_crop)

    res = measure_universal_centering(target_img, reference=ref_img, reference_centering=ref_cent)
    assert res is not None
    assert res.method == "reference_aligned"
    assert res.confidence >= 0.60
    assert abs(res.centering.left - 52) <= 2
    assert abs(res.centering.right - 28) <= 2
    assert abs(res.centering.top - 35) <= 2
    assert abs(res.centering.bottom - 65) <= 2
    assert res.centering.worst == pytest.approx(65.0, abs=3.0)

    inspect = res.to_inspect_dict()
    assert inspect["method"] == "reference_aligned"
    assert abs(inspect["left_ratio"] - 65.0) <= 3.0
    assert abs(inspect["top_ratio"] - 35.0) <= 3.0


def test_reference_aligned_preserves_asymmetric_top_share():
    """Reference-aligned strategy retains design top_share (e.g. 1975 Topps header proportion)."""
    sheet = np.asarray(_make_metallic_chrome_card(100, 100, 140, 80, size=(620, 820), seed=31))
    ref_img = Image.fromarray(sheet[60:760, 60:560])
    ref_cent = Centering(left=40, right=40, top=80, bottom=20, top_share=0.80)
    target_img = Image.fromarray(sheet[60:760, 50:550])  # shifted 10px -> left=50, right=30

    res = measure_universal_centering(target_img, reference=ref_img, reference_centering=ref_cent)
    assert res is not None
    assert res.method == "reference_aligned"
    assert res.centering.top_share == pytest.approx(0.80)
    assert abs(res.centering.left - 50) <= 2
    assert abs(res.centering.right - 30) <= 2


def test_universal_centering_rejects_noise_blank_and_tiny_images():
    noise = np.random.default_rng(42).integers(0, 255, (700, 500, 3), dtype=np.uint8)
    assert measure_universal_centering(Image.fromarray(noise)) is None
    assert measure_universal_centering(Image.new("RGB", (500, 700), (235, 232, 225))) is None
    assert measure_universal_centering(Image.new("RGB", (40, 50), (235, 232, 225))) is None


# ---------------------------------------------------------------------------
# 2. Surface Anomaly Detection & Defect Heatmap Tests
# ---------------------------------------------------------------------------


def test_standalone_surface_clean_card_scores_high():
    clean = _make_clean_surface_card()
    analysis = detect_surface_anomalies(clean)

    assert isinstance(analysis, SurfaceAnalysis)
    assert analysis.mode == "standalone_cv"
    assert analysis.surface_score >= 8.5
    assert analysis.surface_grade_cap >= 9
    assert analysis.crease_score < 0.15
    assert analysis.stain_score < 0.15
    assert analysis.edge_chip_score < 0.15

    payload = analysis.to_dict()
    assert "heatmap" not in payload
    assert payload["mode"] == "standalone_cv"
    # Verify strict JSON serializability
    encoded = json.dumps(payload)
    assert "surface_score" in encoded


def test_standalone_surface_flags_crease_and_stain():
    card = _make_clean_surface_card()
    arr = np.asarray(card).copy()
    h, w = arr.shape[:2]

    # Inject a realistic bright paper-crack diagonal crease spanning upper-left to mid-center
    cv2.line(arr, (95, 130), (320, 320), (242, 240, 236), thickness=2, lineType=cv2.LINE_AA)

    # Inject a soft yellowish-brown wax stain blotch in lower-right interior
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dist = np.hypot((xx - 405.0) / 36.0, (yy - 595.0) / 28.0)
    stain_w = np.clip(1.0 - dist, 0.0, 1.0) ** 1.4
    arr_f = arr.astype(np.float32)
    arr_f[:, :, 0] = arr_f[:, :, 0] * (1.0 - 0.12 * stain_w) + 195.0 * (0.28 * stain_w)
    arr_f[:, :, 1] = arr_f[:, :, 1] * (1.0 - 0.18 * stain_w) + 145.0 * (0.22 * stain_w)
    arr_f[:, :, 2] = arr_f[:, :, 2] * (1.0 - 0.55 * stain_w)
    defective = Image.fromarray(np.clip(arr_f, 0, 255).astype(np.uint8))

    analysis = detect_surface_anomalies(defective)
    assert analysis.mode == "standalone_cv"
    assert analysis.crease_score >= 0.30
    assert analysis.stain_score >= 0.25
    assert analysis.surface_grade_cap <= 6
    assert analysis.surface_score < 7.0

    defect_types = {d["type"] for d in analysis.defects}
    assert "crease" in defect_types
    assert "stain" in defect_types

    # Validate normalized bboxes [x, y, w, h] in 0..1 and overlap with injected defects
    crease_gt = (95 / w, 130 / h, (320 - 95) / w, (320 - 130) / h)
    stain_gt = ((405 - 40) / w, (595 - 32) / h, 80 / w, 64 / h)
    for d in analysis.defects:
        nx, ny, nw, nh = d["bbox"]
        assert 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0
        assert 0.0 < nw <= 1.0 - nx + 1e-4
        assert 0.0 < nh <= 1.0 - ny + 1e-4
        assert 0.0 <= d["confidence"] <= 1.0
        assert d["severity"] in ("low", "moderate", "high", "severe")
        assert isinstance(d["summary"], str) and d["summary"]

    assert any(_bbox_overlaps(d["bbox"], crease_gt) for d in analysis.defects if d["type"] == "crease")
    assert any(_bbox_overlaps(d["bbox"], stain_gt) for d in analysis.defects if d["type"] == "stain")


def test_standalone_surface_detects_dark_border_edge_chipping():
    # Clean dark-bordered card vs same card with white cardboard edge chips along the left edge
    clean = _make_clean_surface_card(border_color=(24, 24, 28))
    clean_res = detect_surface_anomalies(clean)
    assert clean_res.edge_chip_score < 0.15

    chipped = np.asarray(clean).copy()
    # Add multiple bright cardboard chips along left physical edge
    chipped[220:310, 0:6] = (212, 204, 190)
    chipped[480:570, 0:7] = (218, 210, 196)
    chipped_res = detect_surface_anomalies(Image.fromarray(chipped))

    assert chipped_res.edge_chip_score > clean_res.edge_chip_score + 0.25
    assert any(d["type"] == "edge_chipping" for d in chipped_res.defects)
    assert chipped_res.surface_score < clean_res.surface_score


def test_reference_diff_isolates_stain_and_scratch_on_patterned_card():
    """Reference-comparison mode pinpoints synthetic stain & scratch on an identical busy woodgrain card."""
    ref = _make_woodgrain_card(40, 40, 50, 50, size=(500, 700), seed=99)

    # First verify an illumination-shifted CLEAN copy scores high with 0 defects
    clean_shifted = np.clip(np.asarray(ref).astype(np.float32) * 1.08 + 6.0, 0, 255).astype(np.uint8)
    clean_res = detect_surface_anomalies(Image.fromarray(clean_shifted), reference=ref)
    assert clean_res.mode == "reference_diff"
    assert clean_res.surface_score >= 8.8
    assert len(clean_res.defects) == 0

    # Now add a localized ink/wax stain AND a sharp scratch directly over the busy artwork + woodgrain
    target = np.asarray(ref).copy()
    h, w = target.shape[:2]
    cv2.circle(target, (315, 290), 20, (120, 82, 32), -1, lineType=cv2.LINE_AA)
    cv2.line(target, (150, 460), (270, 520), (246, 246, 242), thickness=3, lineType=cv2.LINE_AA)
    # Also apply a mild illumination gradient to confirm local LAB illumination normalization works!
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    grad = 0.94 + 0.14 * (xx / w)
    target_lit = np.clip(target.astype(np.float32) * grad[:, :, None], 0, 255).astype(np.uint8)

    diff_res = detect_surface_anomalies(Image.fromarray(target_lit), reference=ref)
    assert diff_res.mode == "reference_diff"
    assert diff_res.surface_score < 7.5
    assert diff_res.surface_grade_cap <= 7
    assert len(diff_res.defects) >= 2

    stain_gt = ((315 - 24) / w, (290 - 24) / h, 48 / w, 48 / h)
    scratch_gt = (145 / w, 455 / h, 130 / w, 70 / h)
    assert any(_bbox_overlaps(d["bbox"], stain_gt) for d in diff_res.defects)
    assert any(_bbox_overlaps(d["bbox"], scratch_gt) for d in diff_res.defects)


def test_render_defect_heatmap_returns_valid_jpeg():
    card = _make_clean_surface_card()
    arr = np.asarray(card).copy()
    cv2.line(arr, (100, 140), (310, 310), (245, 245, 242), thickness=2, lineType=cv2.LINE_AA)
    defective = Image.fromarray(arr)

    analysis = detect_surface_anomalies(defective)
    jpeg_bytes = render_defect_heatmap(defective, analysis=analysis)

    assert isinstance(jpeg_bytes, bytes)
    assert jpeg_bytes[:2] == b"\xff\xd8"  # JPEG SOI marker
    with Image.open(io.BytesIO(jpeg_bytes)) as rendered:
        assert rendered.format == "JPEG"
        assert rendered.mode == "RGB"
        assert rendered.size == defective.size

    # Also verify auto-analysis path when analysis=None
    auto_bytes = render_defect_heatmap(defective)
    assert auto_bytes[:2] == b"\xff\xd8"


# ---------------------------------------------------------------------------
# 3. Photometric / Raking-Light Multi-Angle Sweep Fusion Tests
# ---------------------------------------------------------------------------


def test_raking_light_sweep_detects_specular_scratch_and_renders_relief():
    """3 aligned synthetic frames where frame 2 flashes a specular scratch -> detected + valid relief JPEG."""
    base = np.asarray(_make_woodgrain_card(40, 40, 50, 50, size=(500, 700), seed=55)).astype(np.float32)
    h, w = base.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    # Frame 0: gentle lighting from left
    f0 = np.clip(base * (0.94 + 0.14 * (1.0 - xx / w))[:, :, None], 0, 255).astype(np.uint8)
    # Frame 1: centered lighting
    f1 = np.clip(base * (0.98 + 0.06 * np.sin(math.pi * xx / w))[:, :, None], 0, 255).astype(np.uint8)
    # Frame 2: lighting from right + bright specular hairline scratch flashing across upper-right interior!
    f2_f = base * (0.94 + 0.14 * (xx / w))[:, :, None]
    f2 = np.clip(f2_f, 0, 255).astype(np.uint8)
    cv2.line(f2, (165, 210), (365, 345), (252, 252, 250), thickness=3, lineType=cv2.LINE_AA)

    res = analyze_raking_light_sweep([Image.fromarray(f0), Image.fromarray(f1), Image.fromarray(f2)])
    assert isinstance(res, dict)
    assert isinstance(res, RakingLightResult)
    assert res["frame_count"] == 3
    assert res["aligned_count"] == 3
    assert res["scratch_index"] >= 0.30
    assert res["surface_score"] < 8.8
    assert any(d["type"] in ("hairline_scratch", "crease") for d in res["defects"])

    scratch_gt = (160 / w, 205 / h, 210 / w, 145 / h)
    assert any(_bbox_overlaps(d["bbox"], scratch_gt) for d in res["defects"])

    # Validate relief_jpeg bytes
    relief_bytes = res["relief_jpeg"]
    assert isinstance(relief_bytes, bytes)
    assert relief_bytes[:2] == b"\xff\xd8"
    with Image.open(io.BytesIO(relief_bytes)) as relief_img:
        assert relief_img.format == "JPEG"
        assert relief_img.mode == "RGB"
        assert relief_img.width >= 200 and relief_img.height >= 200

    # Validate to_public_dict excludes binary JPEG and is JSON-serializable
    public = res.to_public_dict()
    assert "relief_jpeg" not in public
    assert set(public.keys()) == {
        "frame_count", "aligned_count", "surface_score", "gloss_uniformity",
        "scratch_index", "crease_index", "defects", "summary",
    }
    json.dumps(public)


def test_raking_light_sweep_clean_frames_score_high():
    base = np.asarray(_make_woodgrain_card(40, 40, 50, 50, size=(500, 700), seed=77)).astype(np.float32)
    h, w = base.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    frames = [
        Image.fromarray(np.clip(base * (0.93 + 0.14 * (xx / w))[:, :, None], 0, 255).astype(np.uint8)),
        Image.fromarray(np.clip(base * (0.95 + 0.10 * (yy / h))[:, :, None], 0, 255).astype(np.uint8)),
        Image.fromarray(np.clip(base * (0.93 + 0.14 * (1.0 - xx / w))[:, :, None], 0, 255).astype(np.uint8)),
    ]
    res = analyze_raking_light_sweep(frames)
    assert res["aligned_count"] == 3
    assert res["scratch_index"] < 0.15
    assert res["crease_index"] < 0.15
    assert res["gloss_uniformity"] >= 0.85
    assert res["surface_score"] >= 8.8
    assert res["relief_jpeg"][:2] == b"\xff\xd8"


def test_raking_light_sweep_handles_perspective_tilted_uncropped_frames():
    """Frames showing a tilted card trapezoid on a dark tabletop are rectified and fused cleanly."""
    card = np.asarray(_make_woodgrain_card(40, 40, 50, 50, size=(400, 560), seed=88))
    cw, ch = card.shape[1], card.shape[0]
    src_quad = np.float32([[0, 0], [cw - 1, 0], [cw - 1, ch - 1], [0, ch - 1]])

    # Two tilted angles + one angle with a bright specular scratch across the card face
    card_scratched = card.copy()
    cv2.line(card_scratched, (110, 180), (290, 310), (255, 255, 255), thickness=4, lineType=cv2.LINE_AA)

    canvas_w, canvas_h = 640, 820
    tilted_quads = [
        np.float32([[120, 120], [520, 120], [520, 680], [120, 680]]),
        np.float32([[135, 130], [505, 115], [530, 685], [110, 670]]),
        np.float32([[115, 115], [525, 135], [505, 675], [130, 690]]),
    ]
    raw_cards = [card, card, card_scratched]
    frames: list[Image.Image] = []
    for src_img, dst_quad in zip(raw_cards, tilted_quads, strict=True):
        M = cv2.getPerspectiveTransform(src_quad, dst_quad)
        bg = np.full((canvas_h, canvas_w, 3), (18, 20, 24), dtype=np.uint8)
        warped = cv2.warpPerspective(src_img, M, (canvas_w, canvas_h), dst=bg, borderMode=cv2.BORDER_TRANSPARENT)
        frames.append(Image.fromarray(warped))

    res = analyze_raking_light_sweep(frames)
    assert res["frame_count"] == 3
    assert res["aligned_count"] == 3
    assert res["scratch_index"] >= 0.25
    assert any(d["type"] in ("hairline_scratch", "crease") for d in res["defects"])
    assert res["relief_jpeg"][:2] == b"\xff\xd8"


def test_raking_light_sweep_detects_dull_scuffed_gloss_patch():
    """A dull/scuffed patch that fails to reflect a sweeping specular highlight lowers gloss_uniformity."""
    base = np.asarray(_make_woodgrain_card(40, 40, 50, 50, size=(500, 700), seed=61)).astype(np.float32)
    h, w = base.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    # Scuffed matte patch in centre-lower area (reflects only 10% of the sweeping specular glare)
    scuff_mask = np.hypot((xx - 250.0) / 75.0, (yy - 430.0) / 75.0) <= 1.0
    gloss_gain = np.where(scuff_mask, 0.08, 1.0)

    frames = []
    for glare_amp in (-18.0, 2.0, 28.0):
        lit = np.clip(base + glare_amp * gloss_gain[:, :, None], 0, 255).astype(np.uint8)
        frames.append(Image.fromarray(lit))

    res = analyze_raking_light_sweep(frames)
    assert res["aligned_count"] == 3
    assert res["gloss_uniformity"] < 0.88
    assert any(d["type"] == "gloss_scuff" for d in res["defects"])


def test_raking_light_sweep_requires_at_least_two_frames():
    single = _make_clean_surface_card()
    with pytest.raises(ValueError, match="at least 2 frames"):
        analyze_raking_light_sweep([single])


def test_raking_light_sweep_detects_crease_dipole():
    """A 3D crease flashing bright on one side and casting an adjacent dark shadow raises crease_index."""
    base = np.asarray(_make_woodgrain_card(40, 40, 50, 50, size=(500, 700), seed=101))
    f0 = base.copy()
    f1 = base.copy()
    f2 = base.copy()
    # Adjacent bright ridge + dark shadow dipole spanning >30% of card width
    cv2.line(f2, (110, 240), (350, 400), (252, 252, 248), thickness=3, lineType=cv2.LINE_AA)
    cv2.line(f2, (114, 236), (354, 396), (12, 12, 14), thickness=3, lineType=cv2.LINE_AA)

    res = analyze_raking_light_sweep([Image.fromarray(f0), Image.fromarray(f1), Image.fromarray(f2)])
    assert res["aligned_count"] == 3
    assert res["crease_index"] >= 0.35
    assert any(d["type"] == "crease" for d in res["defects"])
    assert res["surface_score"] < 8.5


def test_universal_centering_handles_scanner_shadow_and_backing_surround():
    card = _make_woodgrain_card(30, 50, 40, 40, size=(500, 700), seed=12)
    scan = Image.new("RGB", (card.width + 14, card.height + 14), (255, 255, 255))
    scan.paste((150, 150, 155), (4, 4, scan.width, scan.height))
    scan.paste(card, (0, 0))
    scan = scan.transpose(Image.Transpose.FLIP_LEFT_RIGHT)  # backing & shadow on left

    res = measure_universal_centering(scan)
    assert res is not None
    assert abs(res.centering.left - 50) <= 3
    assert abs(res.centering.right - 30) <= 3
    assert abs(res.centering.top - 40) <= 3
    assert abs(res.centering.bottom - 40) <= 3


def test_unrelated_reference_falls_back_cleanly():
    card = _make_woodgrain_card(40, 40, 50, 50, size=(500, 700), seed=14)
    unrelated = Image.fromarray(np.random.default_rng(999).integers(0, 255, (700, 500, 3), dtype=np.uint8))

    cent = measure_universal_centering(card, reference=unrelated, reference_centering=Centering(40, 40, 50, 50))
    assert cent is not None
    assert cent.method == "universal_frame"

    surf = detect_surface_anomalies(_make_clean_surface_card(), reference=unrelated)
    assert surf.mode == "standalone_cv"
    assert surf.surface_score >= 8.5
