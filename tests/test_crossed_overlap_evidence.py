"""Focused overlap-evidence, skew, crop-order, and refutation tests for crossed_sides (F75 #1-#5).

All tests are synthetic and offline, with scanner hardware and external reader/grader
hooks explicitly stubbed.
"""

from __future__ import annotations

import math

import cv2
import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import capture, defect_evidence, grader, identify
from card_grading import crossed_sides as cs
from card_grading.crossed_sides import crossed_sides
from test_asymmetric_crossed import (
    CREAM_RGB,
    _assert_full_link_refusal,
    _assert_link_allowed,
    _assert_symmetric,
    _checklist_face,
    _distinct_card,
    _equal_luma_faces,
    _keep_bottom,
    _sub_rms_pastel_pair,
    _tight_crop,
    _vibrant_card,
)


@pytest.fixture(autouse=True)
def _block_hardware_and_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware or external call during offline crossed-sides test")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in (
        "list_scanners",
        "find_scanner",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)


def _expand_surround(image: Image.Image, pct: float, fill: tuple[int, int, int]) -> Image.Image:
    w, h = image.size
    dx, dy = round(w * pct), round(h * pct)
    return ImageOps.expand(image, (dx, dy, dx, dy), fill)


def _rot(image: Image.Image, deg: float, fill: tuple[int, int, int]) -> Image.Image:
    return image.rotate(deg, resample=Image.Resampling.BILINEAR, fillcolor=fill)


def _equal_luma_checklist(last_num: str) -> Image.Image:
    """Near-identical checklist with constant L*=72 so rescan callers isolate crossed_sides."""
    lab = np.full((1050, 750, 3), [72.0, 0.0, 0.0], dtype=np.float32)
    mask = np.zeros((1050, 750), dtype=np.uint8)
    rng = np.random.default_rng(42)
    cv2.rectangle(mask, (40, 45), (710, 1005), 255, 13)
    cv2.rectangle(mask, (85, 100), (665, 245), 255, -1)
    cv2.putText(mask, "CHECKLIST", (108, 195), cv2.FONT_HERSHEY_DUPLEX, 1.8, 0, 4)
    for row in range(11):
        nums = [str(n) for n in rng.integers(100, 999, 5)]
        if row == 9:
            nums[-1] = last_num
        cv2.putText(mask, " ".join(nums), (98, 320 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.3, 255, 3)
    lab[mask > 0] = (72.0, 38.0, 22.0)
    rgb = (np.clip(cv2.cvtColor(lab, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8)
    return Image.fromarray(rgb)


def _smooth_luma_chroma_card() -> tuple[Image.Image, Image.Image]:
    """Smooth L* ramp + distinct opposite a*/b* quadrant fields."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    l_pat = 55.0 + 25.0 * (yy / h - 0.5) + 15.0 * (xx / w - 0.5)
    f_lab = np.zeros((h, w, 3), dtype=np.float32)
    b_lab = np.zeros((h, w, 3), dtype=np.float32)
    f_lab[..., 0] = b_lab[..., 0] = l_pat
    f_lab[..., 1] = 15.0 * np.tanh((xx - w * 0.5) / 140.0)
    f_lab[..., 2] = 15.0 * np.tanh((yy - h * 0.5) / 180.0)
    b_lab[..., 1] = -f_lab[..., 1]
    b_lab[..., 2] = -f_lab[..., 2]
    f_im = Image.fromarray((np.clip(cv2.cvtColor(f_lab, cv2.COLOR_Lab2RGB), 0, 1) * 255).astype(np.uint8))
    b_im = Image.fromarray((np.clip(cv2.cvtColor(b_lab, cv2.COLOR_Lab2RGB), 0, 1) * 255).astype(np.uint8))
    return f_im, b_im


def _rot90_bottom_card() -> tuple[Image.Image, Image.Image]:
    """Distinct portrait Front and Back whose bottom 640x640 artwork is rotated 90 deg on Back."""
    f_rot = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    sq = np.full((640, 640, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(sq, (40, 40), (600, 160), (185, 65, 60), -1)
    cv2.circle(sq, (180, 360), 110, (55, 130, 185), -1)
    cv2.rectangle(sq, (350, 260), (580, 560), (65, 155, 85), -1)
    cv2.rectangle(sq, (60, 500), (290, 590), (195, 145, 45), -1)
    f_rot[410:1050, 55:695] = sq
    b_rot = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    b_rot[410:1050, 55:695] = np.rot90(sq, 1)
    cv2.rectangle(f_rot, (80, 80), (670, 240), (180, 60, 60), -1)
    cv2.rectangle(b_rot, (80, 80), (670, 240), (50, 110, 180), -1)
    return Image.fromarray(f_rot), Image.fromarray(b_rot)


def _ortho_bars_card() -> tuple[Image.Image, Image.Image]:
    """Horizontal-bar Front and vertical-bar Back."""
    f_o = np.full((1050, 750, 3), (235, 232, 225), dtype=np.uint8)
    b_o = np.full((1050, 750, 3), (235, 232, 225), dtype=np.uint8)
    for y in range(100, 960, 120):
        cv2.rectangle(f_o, (80, y), (670, y + 55), (50, 95, 165), -1)
    for x in range(70, 690, 90):
        cv2.rectangle(b_o, (x, 80), (x + 42, 970), (50, 95, 165), -1)
    return Image.fromarray(f_o), Image.fromarray(b_o)


# --- 1. F75 #1: Skewed genuine same-side dual past-square checklists stay unvetoed ---


@pytest.mark.parametrize("deg", [4.0, 4.5, 6.0])
def test_skewed_genuine_tight_dual_past_square_checklist_not_vetoed(deg):
    sa, sb = _checklist_face("111"), _checklist_face("999")
    fa = _tight_crop(sa, 0.08).rotate(deg, fillcolor=CREAM_RGB)
    ba = _tight_crop(sb, 0.08).rotate(-deg, fillcolor=CREAM_RGB)
    fb = _keep_bottom(sa, 640).rotate(-deg, fillcolor=CREAM_RGB)
    bb = _keep_bottom(sb, 680).rotate(deg, fillcolor=CREAM_RGB)
    assert crossed_sides(fa, ba, fb, bb) is False
    assert crossed_sides(fb, bb, fa, ba) is False


def test_skewed_genuine_checklist_heights_and_equal_luma_link_allowed(tmp_path):
    sa, sb = _checklist_face("111"), _checklist_face("999")
    for h1, h2 in ((620, 680), (640, 700)):
        fa = _tight_crop(sa, 0.08).rotate(4.5, fillcolor=CREAM_RGB)
        ba = _tight_crop(sb, 0.08).rotate(-4.5, fillcolor=CREAM_RGB)
        fb = _keep_bottom(sa, h1).rotate(-4.5, fillcolor=CREAM_RGB)
        bb = _keep_bottom(sb, h2).rotate(4.5, fillcolor=CREAM_RGB)
        assert crossed_sides(fa, ba, fb, bb) is False

    # End-to-end isolation via equal-luma checklist where artwork_registration abstains.
    ec1, ec2 = _equal_luma_checklist("111"), _equal_luma_checklist("999")
    bg = tuple(int(c) for c in ec1.getpixel((0, 0)))
    pass_a = (_tight_crop(ec1, 0.08).rotate(4.5, fillcolor=bg), _tight_crop(ec2, 0.08).rotate(-4.5, fillcolor=bg))
    pass_b = (_keep_bottom(ec1, 640).rotate(-4.5, fillcolor=bg), _keep_bottom(ec2, 680).rotate(4.5, fillcolor=bg))
    assert defect_evidence.artwork_registration(pass_a[0], pass_b[0]) == (None, False)
    assert defect_evidence.artwork_registration(pass_a[1], pass_b[1]) == (None, False)
    assert crossed_sides(*pass_a, *pass_b) is False
    _assert_link_allowed(tmp_path / "eq_checklist_skew", pass_a, pass_b)

    # Positive swapped control under opposing +-4.5 deg skew + tight8 + dual-ps stays refused.
    fe, be = _equal_luma_faces()
    sw_a = (
        _tight_crop(fe, 0.08).rotate(4.5, fillcolor=(228,) * 3),
        _tight_crop(be, 0.08).rotate(-4.5, fillcolor=(228,) * 3),
    )
    sw_b = (
        _keep_bottom(be, 640).rotate(-4.5, fillcolor=(228,) * 3),
        _keep_bottom(fe, 680).rotate(4.5, fillcolor=(228,) * 3),
    )
    assert crossed_sides(*sw_a, *sw_b) is True


# --- 2. F75 #2: Both passes clipped past square + pass-level scale & crop-order safeguards ---


def test_both_passes_past_square_with_pass_scale_detected_and_controls(tmp_path):
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    fe, be = _equal_luma_faces()
    sp_f, sp_b = _sub_rms_pastel_pair(18)

    # Same front sensor clipped past square on both passes + tight5 / loose6 / loose8 (physical area >= 45%).
    for f, b, bg in ((fv, bv, CREAM_RGB), (fe, be, (228,) * 3), (sp_f, sp_b, (231, 232, 229))):
        _assert_symmetric(
            (_tight_crop(_keep_bottom(f, 640), 0.05), _tight_crop(b, 0.05), _keep_bottom(b, 640), f),
            True,
        )
        assert crossed_sides(
            _tight_crop(_keep_bottom(f, 640), 0.05), _tight_crop(b, 0.05), _keep_bottom(f, 640), b
        ) is False
        assert crossed_sides(
            _expand_surround(_keep_bottom(f, 640), 0.08, bg), _expand_surround(b, 0.08, bg), _keep_bottom(b, 640), f
        ) is True
        assert crossed_sides(
            _expand_surround(_keep_bottom(f, 640), 0.08, bg), _expand_surround(b, 0.08, bg), _keep_bottom(f, 640), b
        ) is False

    assert crossed_sides(
        _expand_surround(_keep_bottom(fv, 640), 0.06, CREAM_RGB),
        _expand_surround(bv, 0.06, CREAM_RGB),
        _keep_bottom(bv, 640),
        fv,
    ) is True

    # All 4 faces clipped at distinct per-sensor heights (600, 720) + tight8 and loose8.
    _assert_symmetric(
        (
            _tight_crop(_keep_bottom(fv, 600), 0.08),
            _tight_crop(_keep_bottom(bv, 720), 0.08),
            _keep_bottom(bv, 600),
            _keep_bottom(fv, 720),
        ),
        True,
    )
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 600), 0.08),
        _tight_crop(_keep_bottom(bv, 720), 0.08),
        _keep_bottom(fv, 600),
        _keep_bottom(bv, 720),
    ) is False
    _assert_symmetric(
        (
            _expand_surround(_keep_bottom(fe, 600), 0.08, (228,) * 3),
            _expand_surround(_keep_bottom(be, 720), 0.08, (228,) * 3),
            _keep_bottom(be, 600),
            _keep_bottom(fe, 720),
        ),
        True,
    )

    # 3-of-4 faces clipped past square + pass-level scale when physical overlap >= 45%.
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 640), 0.05),
        _tight_crop(_keep_bottom(bv, 680), 0.05),
        _keep_bottom(bv, 640),
        fv,
    ) is True
    assert crossed_sides(
        _expand_surround(_keep_bottom(fv, 640), 0.08, CREAM_RGB),
        _expand_surround(_keep_bottom(bv, 680), 0.08, CREAM_RGB),
        _keep_bottom(bv, 640),
        fv,
    ) is True
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 680), 0.08),
        _tight_crop(_keep_bottom(bv, 680), 0.08),
        _keep_bottom(bv, 640),
        fv,
    ) is True

    # End-to-end wrong-pairing refusal on equal-luma (artwork_registration abstains).
    _assert_full_link_refusal(
        tmp_path / "both_front_tight5",
        (_tight_crop(_keep_bottom(fe, 640), 0.05), _tight_crop(be, 0.05)),
        (_keep_bottom(be, 640), fe),
    )
    _assert_full_link_refusal(
        tmp_path / "all4_600_720_loose8",
        (
            _expand_surround(_keep_bottom(fe, 600), 0.08, (228,) * 3),
            _expand_surround(_keep_bottom(be, 720), 0.08, (228,) * 3),
        ),
        (_keep_bottom(be, 600), _keep_bottom(fe, 720)),
    )


def test_crop_order_and_negative_controls_for_dual_clipped_pass_scales():
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    fe, be = _equal_luma_faces()
    f2, b2 = _distinct_card(3, green=True), _distinct_card(4, green=False)

    # Crop-order safeguard: tight8 AFTER keep_bottom(640) shrinks physical area to 0.84^2 * (640/1050) = 43.0% < 45%
    # and must abstain, whereas tight8 FIRST then clip to 600 (48.0% >= 45%) or tight8(680) (45.7% >= 45%) succeeds.
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 640), 0.08), _tight_crop(bv, 0.08), _keep_bottom(bv, 640), fv
    ) is False
    assert crossed_sides(
        _tight_crop(_keep_bottom(fe, 640), 0.08), _tight_crop(be, 0.08), _keep_bottom(be, 640), fe
    ) is False
    assert crossed_sides(
        _keep_bottom(_tight_crop(fv, 0.08), 600), _tight_crop(bv, 0.08), _keep_bottom(bv, 640), fv
    ) is True
    assert crossed_sides(
        _keep_bottom(_tight_crop(fv, 0.08), 600), _tight_crop(bv, 0.08), _keep_bottom(fv, 640), bv
    ) is False
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 680), 0.08), _tight_crop(bv, 0.08), _keep_bottom(bv, 680), fv
    ) is True

    # Negative controls: different cards, shared back, mirrored, and opposite-edge clips abstain.
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 600), 0.08), _tight_crop(_keep_bottom(bv, 720), 0.08),
        _keep_bottom(f2, 600), _keep_bottom(b2, 720),
    ) is False
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 640), 0.05), _tight_crop(bv, 0.05), _keep_bottom(f2, 640), bv
    ) is False
    assert crossed_sides(
        _tight_crop(_keep_bottom(fv, 600), 0.08), _tight_crop(_keep_bottom(bv, 720), 0.08),
        _keep_bottom(bv, 600).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        _keep_bottom(fv, 720).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
    ) is False
    assert crossed_sides(
        _tight_crop(fv.crop((0, 0, 750, 620)), 0.05), _tight_crop(bv.crop((0, 0, 750, 620)), 0.05),
        _keep_bottom(bv, 620), _keep_bottom(fv, 620),
    ) is False


# --- 3. F75 #3: Rotated sub-50% slivers cannot inflate past MIN_OVERLAP_SIDE ---


def test_overlap_satisfies_bounds_rotation_invariance_and_symmetry():
    def rot_warp(deg: float, cx: float, cy: float, dx: float, dy: float, scale: float = 1.0) -> np.ndarray:
        rad = math.radians(deg)
        lin = scale * np.array([[math.cos(rad), -math.sin(rad)], [math.sin(rad), math.cos(rad)]])
        t = np.array([cx + dx, cy + dy]) - lin @ np.array([cx, cy])
        return np.hstack([lin, t[:, None]]).astype(np.float32)

    def inv_warp(w: np.ndarray) -> np.ndarray:
        lin = w[:, :2].astype(np.float64)
        inv_l = np.linalg.inv(lin)
        inv_t = -inv_l @ w[:, 2].astype(np.float64)
        return np.hstack([inv_l, inv_t[:, None]]).astype(np.float32)

    # 96x64 overlap inside 96x134 (47.8% < 50% height): must fail at 0, 4, 8, 12 deg in both frames.
    for deg in (0.0, 4.0, 8.0, 12.0):
        w = rot_warp(deg, 48.0, 102.0, 0.0, -70.0)
        assert not cs._overlap_satisfies_bounds(134, 96, 70, 96, w)
        assert not cs._overlap_satisfies_bounds(70, 96, 134, 96, inv_warp(w))

    # Lateral 43x134 sliver inside 96x134 (44.8% < 50% width): fails at 0 and 6 deg.
    for deg in (0.0, 6.0):
        w = rot_warp(deg, 74.5, 67.0, -53.0, 0.0)
        assert not cs._overlap_satisfies_bounds(134, 96, 134, 47, w)
        assert not cs._overlap_satisfies_bounds(134, 47, 134, 96, inv_warp(w))

    # Valid rotated sub-rectangle (loose8 + 640: ~87.1% x 53.1%, area ~46.1%): passes at 0 and 8 deg symmetrically.
    for deg in (0.0, 8.0):
        w = rot_warp(deg, 48.0, 95.0, 43.5 - 48.0, 37.0 - 95.0, scale=1.04)
        assert cs._overlap_satisfies_bounds(134, 96, 74, 87, w)
        assert cs._overlap_satisfies_bounds(74, 87, 134, 96, inv_warp(w))


def test_rotated_sub_50_slivers_abstain_while_positive_controls_pass():
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    fe, be = _equal_luma_faces()
    sp_f, sp_b = _sub_rms_pastel_pair(18)

    # 550/1050 (47.8% interior height < 50%) under +-4.0 deg and 0/+8.0 deg across styles.
    assert crossed_sides(
        _rot(fv, 4.0, CREAM_RGB), _rot(bv, 4.0, CREAM_RGB),
        _rot(_keep_bottom(bv, 550), -4.0, CREAM_RGB), _rot(_keep_bottom(fv, 550), -4.0, CREAM_RGB),
    ) is False
    assert crossed_sides(
        fv, bv,
        _rot(_keep_bottom(bv, 550), 8.0, CREAM_RGB), _rot(_keep_bottom(fv, 550), 8.0, CREAM_RGB),
    ) is False
    assert crossed_sides(
        _rot(fe, 4.0, (228,) * 3), _rot(be, 4.0, (228,) * 3),
        _rot(_keep_bottom(be, 550), -4.0, (228,) * 3), _rot(fe, -4.0, (228,) * 3),
    ) is False
    assert crossed_sides(
        _rot(sp_f, 4.0, (231, 232, 229)), _rot(sp_b, 4.0, (231, 232, 229)),
        _rot(_keep_bottom(sp_b, 550), -4.0, (231, 232, 229)), _rot(sp_f, -4.0, (231, 232, 229)),
    ) is False

    # Lateral 375/750 sliver (<50% interior width) under +-3.0 deg must also abstain.
    assert crossed_sides(
        _rot(fv, 3.0, CREAM_RGB), _rot(bv, 3.0, CREAM_RGB),
        _rot(bv.crop((375, 0, 750, 1050)), -3.0, CREAM_RGB), _rot(fv, -3.0, CREAM_RGB),
    ) is False

    # Positive controls above 50% remain True swapped and False same-side.
    assert crossed_sides(fv, bv, _keep_bottom(bv, 575), _keep_bottom(fv, 575)) is True
    assert crossed_sides(
        _rot(fv, 4.0, CREAM_RGB), _rot(bv, 4.0, CREAM_RGB),
        _rot(_keep_bottom(bv, 620), -4.0, CREAM_RGB), _rot(_keep_bottom(fv, 620), -4.0, CREAM_RGB),
    ) is True
    assert crossed_sides(
        _rot(fv, 4.0, CREAM_RGB), _rot(bv, 4.0, CREAM_RGB),
        _rot(_keep_bottom(fv, 620), -4.0, CREAM_RGB), _rot(_keep_bottom(bv, 620), -4.0, CREAM_RGB),
    ) is False


# --- 4. F75 #4: Unrotated smooth-luma/chroma slivers below 45%/50% abstain ---


def test_smooth_luma_chroma_slivers_abstain_and_valid_overlaps_pass():
    sl_f, sl_b = _smooth_luma_chroma_card()

    for kept_h in (480, 525, 550):
        _assert_symmetric((sl_f, sl_b, _keep_bottom(sl_b, kept_h), sl_f), False)
        _assert_symmetric((sl_f, sl_b, _keep_bottom(sl_b, kept_h), _keep_bottom(sl_f, kept_h)), False)
        assert crossed_sides(sl_f, sl_b, _keep_bottom(sl_f, kept_h), _keep_bottom(sl_b, kept_h)) is False

    for kept_h in (575, 640, 1050):
        assert crossed_sides(sl_f, sl_b, _keep_bottom(sl_b, kept_h), sl_f) is True
        assert crossed_sides(sl_f, sl_b, _keep_bottom(sl_b, kept_h), _keep_bottom(sl_f, kept_h)) is True
        assert crossed_sides(sl_f, sl_b, _keep_bottom(sl_f, kept_h), _keep_bottom(sl_b, kept_h)) is False


# --- 5. F75 #5: Refuted standard-mode cross hits & symmetric _straight_precludes_swap ---


def test_std_refutation_and_single_face_preclusion_no_longer_invert_verdicts():
    fr, br = _rot90_bottom_card()
    assert crossed_sides(fr, br, fr, br) is False
    assert crossed_sides(fr, br, br, fr) is True

    # Ambiguous tight6 + dual-ps(650): standard mode and tight+ps tie at ~0.999 with opposite
    # verdicts, so both same-side and swapped must abstain (no false veto on genuine same-side).
    fa_r, ba_r = _tight_crop(fr, 0.06), _tight_crop(br, 0.06)
    _assert_symmetric((fa_r, ba_r, _keep_bottom(fr, 650), _keep_bottom(br, 650)), False)
    _assert_symmetric((fa_r, ba_r, _keep_bottom(br, 650), _keep_bottom(fr, 650)), False)

    # Non-ambiguous tight6 + single-ps(650, intact): swapped is detected and same-side stays False.
    _assert_symmetric((fa_r, ba_r, _keep_bottom(br, 650), fr), True)
    _assert_symmetric((fa_r, ba_r, _keep_bottom(fr, 650), br), False)

    # Ortho bars 580/1050 single past-square swap: pre_f=True, pre_b=False must not block hypothesis modes.
    of, ob = _ortho_bars_card()
    p_of, p_ob, p_fb, p_bb = (cs._prepare(x) for x in (of, ob, _keep_bottom(ob, 580), of))
    assert p_of is not None and p_ob is not None and p_fb is not None and p_bb is not None
    assert cs._straight_precludes_swap(p_of[0], p_fb[0]) is True
    assert cs._straight_precludes_swap(p_ob[0], p_bb[0]) is False
    _assert_symmetric((of, ob, _keep_bottom(ob, 580), of), True)
    _assert_symmetric((of, ob, _keep_bottom(of, 580), ob), False)


def test_admission_thresholds_unchanged():
    assert cs.BORDER_TRIM == 0.08
    assert cs.MIN_OVERLAP_AREA == 0.45
    assert cs.MIN_OVERLAP_SIDE == 0.50
    assert cs.MIN_RMS_LAB == 3.0
    assert cs.MIN_CROSS_SCORE == 0.75
    assert cs.MIN_MARGIN == 0.10
    assert cs.MAX_AFFINE_DELTA == 0.16
    assert cs.MIN_SINGULAR_VALUE == 0.9
    assert cs.MAX_SINGULAR_VALUE == 1.1
    assert cs.MAX_CENTER_SHIFT == 12.0
    assert cs.MAX_STRAIGHT_SKEW_DEG == 15.0
    assert cs.MIN_DETAIL_RMS_LAB == 1.2
    assert cs.MIN_DETAIL_STRUCTURE == 0.20
    assert cs.MIN_DETAIL_AUTOCORR == 0.25
    assert cs.MIN_DETAIL_CROSS_SCORE == 0.85
    assert cs.MIN_DETAIL_MARGIN == 0.15
