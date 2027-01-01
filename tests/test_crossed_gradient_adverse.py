"""Adversarial smooth-gradient overlap, straight-scale refinement, and dual-track refutation tests.

All tests use offline synthetic fixtures with scanner hardware and external reader/grader
hooks explicitly stubbed.
"""

from __future__ import annotations

import math
from contextlib import closing

import cv2
import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import app, capture, defect_evidence, grader, identify, rescan_center
from card_grading import crossed_sides as cs
from card_grading.crossed_sides import crossed_sides
from test_asymmetric_crossed import (
    CREAM_RGB,
    _apply_wb,
    _assert_full_link_refusal,
    _assert_link_allowed,
    _assert_symmetric,
    _jpeg_roundtrip,
    _keep_bottom,
    _sub_rms_pastel_pair,
    _tight_crop,
    _vibrant_card,
    _write_photo_pair,
)
from test_crossed_overlap_evidence import _ortho_bars_card, _smooth_luma_chroma_card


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


def _add_real_wear(image: Image.Image) -> Image.Image:
    arr = np.asarray(image).copy()
    h, w = arr.shape[:2]
    cv2.line(arr, (40, 220), (w - 60, 560), (238, 234, 225), 7)
    cv2.circle(arr, (w - 30, h - 30), 45, (245, 240, 230), -1)
    cv2.rectangle(arr, (180, 620), (310, 690), (225, 218, 205), -1)
    return Image.fromarray(arr)


def _smooth_card(kind: str) -> tuple[Image.Image, Image.Image]:
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    fl = np.zeros((h, w, 3), dtype=np.float32)
    bl = np.zeros((h, w, 3), dtype=np.float32)
    if kind == "lin_L_lin_ab":
        fl[..., 0] = bl[..., 0] = 55.0 + 25.0 * yn + 15.0 * xn
        fl[..., 1], fl[..., 2] = 15.0 * xn, 15.0 * yn
        bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    elif kind == "lin_L_quad_ab":
        fl[..., 0] = bl[..., 0] = 55.0 + 25.0 * yn + 15.0 * xn
        fl[..., 1], fl[..., 2] = 15.0 * (xn**2 - 0.1), 15.0 * yn
        bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    elif kind == "strong_L_mod_ab":
        fl[..., 0] = bl[..., 0] = 58.0 + 38.0 * yn + 22.0 * xn
        fl[..., 1], fl[..., 2] = 12.0 * np.sin(math.pi * xn), 12.0 * np.cos(math.pi * yn)
        bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    elif kind == "eq_luma_smooth":
        fl[..., 0] = bl[..., 0] = 70.0
        fl[..., 1] = 20.0 * xn + 12.0 * yn
        fl[..., 2] = 18.0 * yn - 10.0 * xn
        bl[..., 1] = -20.0 * xn + 12.0 * yn
        bl[..., 2] = -18.0 * yn - 10.0 * xn
    elif kind == "cubic_xy":
        fl[..., 0] = bl[..., 0] = 55.0 + 25.0 * yn + 15.0 * xn
        fl[..., 1], fl[..., 2] = 60.0 * (xn**3), 60.0 * (yn**3)
        bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    elif kind == "weak_tanh":
        fl[..., 0] = bl[..., 0] = 55.0 + 35.0 * yn + 20.0 * xn
        fl[..., 1], fl[..., 2] = 8.0 * np.tanh(xn / 0.25), 8.0 * np.tanh(yn / 0.25)
        bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    else:
        raise ValueError(kind)
    return (
        Image.fromarray((np.clip(cv2.cvtColor(fl, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8)),
        Image.fromarray((np.clip(cv2.cvtColor(bl, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8)),
    )


def _dense_rot90_checklist() -> tuple[Image.Image, Image.Image]:
    """Distinct portrait cards whose bottom 640x640 dense checklist panel rotates 90 deg on Back."""
    f_rot = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    sq = np.full((640, 640, 3), CREAM_RGB, dtype=np.uint8)
    ink = (45, 50, 60)
    rng = np.random.default_rng(77)
    cv2.rectangle(sq, (14, 14), (626, 626), ink, 8)
    for row in range(13):
        nums = " ".join(str(n) for n in rng.integers(100, 999, 5))
        cv2.putText(sq, nums, (28, 56 + 44 * row), cv2.FONT_HERSHEY_DUPLEX, 0.92, ink, 2)
    f_rot[410:1050, 55:695] = sq
    b_rot = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    b_rot[410:1050, 55:695] = np.rot90(sq, 1)
    cv2.rectangle(f_rot, (80, 80), (670, 240), (180, 60, 60), -1)
    cv2.rectangle(b_rot, (80, 80), (670, 240), (50, 110, 180), -1)
    return Image.fromarray(f_rot), Image.fromarray(b_rot)


def _semi180_low_rms_rot90(delta: int, asym: int, sq_size: int) -> tuple[Image.Image, Image.Image]:
    """Low-contrast near-MIN_RMS_LAB pair with 180-deg semi-symmetric bottom artwork rotated 90 deg on Back."""
    f = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    sq = np.full((sq_size, sq_size, 3), CREAM_RGB, dtype=np.uint8)
    c1 = tuple(c - delta for c in CREAM_RGB)
    c2 = (CREAM_RGB[0] - delta, CREAM_RGB[1] - delta // 2, CREAM_RGB[2])
    if sq_size == 600:
        ca = (CREAM_RGB[0] - asym, CREAM_RGB[1] - asym, CREAM_RGB[2] - delta // 2)
        cv2.rectangle(sq, (20, 20), (580, 580), c1, 16)
        cv2.rectangle(sq, (60, 60), (540, 195), c2, -1)
        cv2.rectangle(sq, (60, 405), (540, 540), c2, -1)
        cv2.circle(sq, (300, 300), 90, c1, -1)
        cv2.rectangle(sq, (65, 220), (185, 380), ca, -1)
        y0, x0 = 450, 75
    else:
        ca640 = (CREAM_RGB[0] - delta // 2, CREAM_RGB[1] - asym, CREAM_RGB[2] - asym)
        cv2.rectangle(sq, (30, 30), (610, 610), c1, 16)
        cv2.rectangle(sq, (70, 70), (570, 210), c2, -1)
        cv2.rectangle(sq, (70, 430), (570, 570), c2, -1)
        cv2.circle(sq, (320, 320), 95, c1, -1)
        cv2.rectangle(sq, (80, 240), (200, 400), ca640, -1)
        y0, x0 = 410, 55
    f[y0 : y0 + sq_size, x0 : x0 + sq_size] = sq
    b = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    b[y0 : y0 + sq_size, x0 : x0 + sq_size] = np.rot90(sq, 1)
    return Image.fromarray(f), Image.fromarray(b)


# --- 1. Finding 3: Smooth-gradient slivers below 45% area / 50% side abstain ---


def test_pure_linear_gradient_slivers_abstain_clean_jpeg_and_rotated(tmp_path):
    f_ll, b_ll = _smooth_card("lin_L_lin_ab")
    for kh in (350, 400, 480, 525, 550):
        assert crossed_sides(f_ll, b_ll, _keep_bottom(b_ll, kh), f_ll) is False
    _assert_symmetric((f_ll, b_ll, _keep_bottom(b_ll, 350), f_ll), False)
    _assert_symmetric((f_ll, b_ll, _keep_bottom(b_ll, 480), _keep_bottom(f_ll, 480)), False)
    assert crossed_sides(f_ll, b_ll, _keep_bottom(f_ll, 480), _keep_bottom(b_ll, 480)) is False
    assert crossed_sides(f_ll, b_ll, b_ll.crop((0, 0, 750, 480)), f_ll) is False
    assert crossed_sides(f_ll, b_ll, b_ll.crop((375, 0, 750, 1050)), f_ll) is False

    # JPEG quantization noise must not create spurious non-planar agreement on linear planes.
    for quality in (95, 60):
        assert crossed_sides(
            _jpeg_roundtrip(f_ll, quality),
            _jpeg_roundtrip(b_ll, quality),
            _jpeg_roundtrip(_keep_bottom(b_ll, 480), quality),
            _jpeg_roundtrip(f_ll, quality),
        ) is False

    bg = tuple(int(c) for c in f_ll.getpixel((0, 0)))
    assert crossed_sides(
        _rot(f_ll, 3.0, bg),
        _rot(b_ll, 3.0, bg),
        _rot(_keep_bottom(b_ll, 480), -3.0, bg),
        _rot(f_ll, -3.0, bg),
    ) is False

    # Equal-luma linear smooth gradient 525/1050 (<50% interior height) abstains directly & end-to-end.
    f_el, b_el = _smooth_card("eq_luma_smooth")
    assert defect_evidence.artwork_registration(f_el, _keep_bottom(b_el, 525)) == (None, False)
    _assert_symmetric((f_el, b_el, _keep_bottom(b_el, 525), f_el), False)
    assert crossed_sides(f_el, b_el, _keep_bottom(b_el, 550), _keep_bottom(f_el, 550)) is False
    lib, _ = _write_photo_pair(tmp_path / "eq_smooth_525", (f_el, b_el), (_keep_bottom(b_el, 525), f_el))
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert not panel.get("unaligned")


def test_nonlinear_smooth_gradient_slivers_in_scale_blind_spot_abstain():
    f_lq, b_lq = _smooth_card("lin_L_quad_ab")
    for kh in (480, 525, 550):
        _assert_symmetric((f_lq, b_lq, _keep_bottom(b_lq, kh), f_lq), False)
    assert crossed_sides(f_lq, b_lq, _keep_bottom(f_lq, 480), b_lq) is False
    assert crossed_sides(
        _jpeg_roundtrip(f_lq, 95),
        _jpeg_roundtrip(b_lq, 95),
        _jpeg_roundtrip(_keep_bottom(b_lq, 480), 95),
        _jpeg_roundtrip(_keep_bottom(f_lq, 480), 95),
    ) is False

    f_sm, b_sm = _smooth_card("strong_L_mod_ab")
    _assert_symmetric((f_sm, b_sm, _keep_bottom(b_sm, 550), f_sm), False)
    _assert_symmetric((f_sm, b_sm, _keep_bottom(b_sm, 550), _keep_bottom(f_sm, 550)), False)
    assert crossed_sides(f_sm, b_sm, _keep_bottom(f_sm, 550), _keep_bottom(b_sm, 550)) is False
    bg_sm = tuple(int(c) for c in f_sm.getpixel((0, 0)))
    assert crossed_sides(
        _expand_surround(f_sm, 0.08, bg_sm),
        _expand_surround(b_sm, 0.08, bg_sm),
        _keep_bottom(b_sm, 600),
        f_sm,
    ) is False
    assert crossed_sides(
        _rot(f_sm, 3.0, bg_sm),
        _rot(b_sm, 3.0, bg_sm),
        _rot(_keep_bottom(b_sm, 550), -3.0, bg_sm),
        _rot(f_sm, -3.0, bg_sm),
    ) is False

    # Additional nonlinear smooth gradients (cubic & weak tanh) below 50% side abstain too.
    f_cu, b_cu = _smooth_card("cubic_xy")
    assert crossed_sides(f_cu, b_cu, _keep_bottom(b_cu, 525), f_cu) is False
    assert crossed_sides(f_cu, b_cu, _keep_bottom(b_cu, 550), f_cu) is False
    assert crossed_sides(f_cu, b_cu, _keep_bottom(b_cu, 550), _keep_bottom(f_cu, 550)) is False
    f_wt, b_wt = _smooth_card("weak_tanh")
    assert crossed_sides(f_wt, b_wt, _keep_bottom(b_wt, 550), f_wt) is False


def test_valid_smooth_worn_bars_and_shared_ramp_cards_still_detected():
    # Valid >=50% overlaps on smooth cards remain True swapped and False same-side.
    sl_f, sl_b = _smooth_luma_chroma_card()
    assert crossed_sides(sl_f, sl_b, _keep_bottom(sl_b, 575), sl_f) is True
    assert crossed_sides(sl_f, sl_b, _keep_bottom(_add_real_wear(sl_b), 640), _add_real_wear(sl_f)) is True
    bg_sl = tuple(int(c) for c in sl_f.getpixel((0, 0)))
    assert crossed_sides(
        _expand_surround(sl_f, 0.08, bg_sl),
        _expand_surround(sl_b, 0.08, bg_sl),
        _keep_bottom(sl_b, 640),
        sl_f,
    ) is True

    f_sm, b_sm = _smooth_card("strong_L_mod_ab")
    bg_sm = tuple(int(c) for c in f_sm.getpixel((0, 0)))
    assert crossed_sides(f_sm, b_sm, _keep_bottom(b_sm, 575), f_sm) is True
    assert crossed_sides(
        _expand_surround(f_sm, 0.08, bg_sm),
        _expand_surround(b_sm, 0.08, bg_sm),
        _keep_bottom(b_sm, 640),
        f_sm,
    ) is True
    f_cu, b_cu = _smooth_card("cubic_xy")
    assert crossed_sides(f_cu, b_cu, _keep_bottom(b_cu, 575), f_cu) is True

    # Valid in-bounds scale (tight4 = 1.087 <= 1.10) on 1D periodic bars must not be falsely rejected.
    of, ob = _ortho_bars_card()
    _assert_symmetric((of, ob, _tight_crop(ob, 0.04), _tight_crop(of, 0.04)), True)
    _assert_symmetric((of, ob, _tight_crop(of, 0.04), _tight_crop(ob, 0.04)), False)
    assert crossed_sides(of, ob, _keep_bottom(ob, 580), of) is True

    # Shared strong linear ramp + distinct front/back logos: straight disagreement must stay valid.
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    fl_lg = np.zeros((h, w, 3), dtype=np.float32)
    bl_lg = np.zeros((h, w, 3), dtype=np.float32)
    fl_lg[..., 0] = bl_lg[..., 0] = 55.0 + 35.0 * yn + 20.0 * xn
    fl_lg[..., 1] = bl_lg[..., 1] = 10.0 * xn
    cv2.circle(fl_lg, (375, 700), 160, (45.0, 40.0, 30.0), -1)
    cv2.rectangle(bl_lg, (200, 560), (550, 860), (45.0, -35.0, -30.0), -1)
    f_lg = Image.fromarray((np.clip(cv2.cvtColor(fl_lg, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8))
    b_lg = Image.fromarray((np.clip(cv2.cvtColor(bl_lg, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8))
    _assert_symmetric((f_lg, b_lg, b_lg, f_lg), True)
    _assert_symmetric((f_lg, b_lg, f_lg, b_lg), False)
    assert crossed_sides(f_lg, b_lg, _keep_bottom(b_lg, 640), f_lg) is True

    # Real wear + opposing WB + JPEG + 3 deg skew on vibrant cards stays detected.
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    fb_w = _jpeg_roundtrip(
        _apply_wb(_add_real_wear(bv), (0.85, 0.95, 1.15), (-15, 5, 18)).rotate(3.0, fillcolor=CREAM_RGB), 78
    )
    bb_w = _jpeg_roundtrip(
        _apply_wb(_add_real_wear(fv), (1.15, 0.95, 0.85), (15, -5, -18)).rotate(-3.0, fillcolor=CREAM_RGB), 78
    )
    _assert_symmetric((fv, bv, fb_w, bb_w), True)
    _assert_symmetric((fv, bv, bb_w, fb_w), False)


# --- 2. Finding 4: straight_reaches runs allow_skew=False affine scale refinement ---


def test_straight_reaches_affine_scale_refinement_prevents_false_veto_and_inversion():
    dr_f, dr_b = _dense_rot90_checklist()
    fa, ba = _tight_crop(dr_f, 0.10), _tight_crop(dr_b, 0.10)
    fb, bb = _keep_bottom(dr_f, 640), _keep_bottom(dr_b, 640)

    # Genuine same-side must not be vetoed, and ambiguous swapped must also abstain (no inversion).
    _assert_symmetric((fa, ba, fb, bb), False)
    _assert_symmetric((fa, ba, bb, fb), False)

    # Unambiguous inversion: single clipped face + intact other face still detects genuine swap.
    _assert_symmetric((fa, ba, bb, dr_f), True)
    _assert_symmetric((fa, ba, fb, dr_b), False)


# --- 3. Finding 5: Dual-track stop_score_floor & detail refutation of raw hits ---


def test_pair_similarity_stop_floor_does_not_return_low_turn_over_high_turn(monkeypatch):
    a = (np.zeros((40, 40, 3), dtype=np.float32), 0.71)
    b = (np.zeros((40, 40, 3), dtype=np.float32), 0.71)
    turn_scores = {0: 0.83, 2: 0.98}

    def fake_directed(_fixed, _moving, turns, **_kw):
        return turn_scores[turns]

    monkeypatch.setattr(cs, "_directed_turn", fake_directed)
    # Single floor early-returns the first qualifying turn; distinct stop_score_floor continues to turn 2.
    assert cs._pair_similarity(a, b, min_score_floor=0.825) == pytest.approx(0.83)
    assert cs._pair_similarity(a, b, min_score_floor=0.825, stop_score_floor=0.90) == pytest.approx(0.98)
    # If no turn reaches stop_score_floor, the best turn >= min_score_floor is still returned.
    assert cs._pair_similarity(a, b, min_score_floor=0.825, stop_score_floor=0.99) == pytest.approx(0.98)


def test_dual_track_floor_and_detail_refutation_prevent_false_vetoes(tmp_path):
    # 5a: Dual raw+detail tracks must not let a low k=0 turn hide a high k=2 straight refutation.
    f5a, b5a = _semi180_low_rms_rot90(18, 14, 600)
    fa5a, ba5a = _tight_crop(f5a, 0.06), _tight_crop(b5a, 0.06)
    fb5a, bb5a = _keep_bottom(f5a, 650), _keep_bottom(b5a, 650)
    p_fa5a = cs._prepare(fa5a)
    assert p_fa5a is not None and cs._rms_lab(p_fa5a[0].reshape(-1, 3)) < cs.MIN_RMS_LAB
    _assert_symmetric((fa5a, ba5a, fb5a, bb5a), False)
    _assert_symmetric((fa5a, ba5a, bb5a, fb5a), False)
    # Opposing +-4.5 deg skew exercises allow_skew=True path with dual-track stop_score_floor.
    assert crossed_sides(
        fa5a.rotate(4.5, fillcolor=CREAM_RGB),
        ba5a.rotate(-4.5, fillcolor=CREAM_RGB),
        fb5a.rotate(-4.5, fillcolor=CREAM_RGB),
        bb5a.rotate(4.5, fillcolor=CREAM_RGB),
    ) is False
    # Intact swapped inversion stays True.
    _assert_symmetric((f5a, b5a, b5a, f5a), True)
    _assert_symmetric((f5a, b5a, f5a, b5a), False)

    # 5b: Strong straight detail refutation rescues genuine same-side when resampled raw dips < MIN_RMS_LAB.
    f5b, b5b = _semi180_low_rms_rot90(16, 16, 640)
    fa5b, ba5b = _tight_crop(f5b, 0.06), _tight_crop(b5b, 0.06)
    fb5b, bb5b = _keep_bottom(f5b, 650), _keep_bottom(b5b, 650)
    _assert_symmetric((fa5b, ba5b, fb5b, bb5b), False)
    _assert_symmetric((fa5b, ba5b, bb5b, fb5b), False)
    _assert_symmetric((f5b, b5b, b5b, f5b), True)
    _assert_symmetric((f5b, b5b, f5b, b5b), False)

    # Conservative swapped-side rejection inversions: genuine swapped low-contrast pastel & mixed contrast.
    pf, pb = _sub_rms_pastel_pair(18)
    _assert_symmetric(
        (_tight_crop(pf, 0.06), _tight_crop(pb, 0.06), _keep_bottom(pb, 650), _keep_bottom(pf, 650)), True
    )
    _assert_symmetric(
        (_tight_crop(pf, 0.06), _tight_crop(pb, 0.06), _keep_bottom(pf, 650), _keep_bottom(pb, 650)), False
    )
    fv = _vibrant_card(1, warm=True)
    _assert_symmetric(
        (_tight_crop(fv, 0.06), _tight_crop(pb, 0.06), _keep_bottom(pb, 650), _keep_bottom(fv, 650)), True
    )
    _assert_symmetric(
        (_tight_crop(fv, 0.06), _tight_crop(pb, 0.06), _keep_bottom(fv, 650), _keep_bottom(pb, 650)), False
    )

    # End-to-end confirmation that genuine intact swapped pastel remains refused and genuine link allowed.
    _assert_full_link_refusal(tmp_path / "f5b_intact_swap", (f5b, b5b), (b5b, f5b))
    _assert_link_allowed(tmp_path / "f5b_intact_same", (f5b, b5b), (f5b, b5b))


def test_existing_thresholds_and_bounds_preserved():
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
