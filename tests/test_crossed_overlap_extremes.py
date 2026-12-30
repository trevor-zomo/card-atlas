"""Overlap-extreme, scale-inflation, and dual past-square tests for crossed_sides (F69 #5-#6).

All tests are synthetic and offline, with scanner hardware and remote grader/reader
hooks explicitly stubbed.
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageFilter, ImageOps

from card_grading import capture, grader, identify
from card_grading import crossed_sides as cs
from card_grading.crossed_sides import crossed_sides
from test_asymmetric_crossed import (
    CREAM_RGB,
    _apply_wb,
    _assert_full_link_refusal,
    _assert_link_allowed,
    _assert_symmetric,
    _checklist_face,
    _distinct_card,
    _equal_luma_faces,
    _jpeg_roundtrip,
    _keep_bottom,
    _soft_pastel_pair,
    _sub_rms_pastel_pair,
    _tight_crop,
    _vibrant_card,
)
from test_swapped_rescan_boundaries import _full_height_card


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


# --- 1. F69 #5: Same-scale short slivers must abstain without scale-hypothesis inflation ---


def test_same_scale_single_and_dual_short_slivers_abstain():
    fe, be = _equal_luma_faces()
    fp, bp = _soft_pastel_pair()
    sp_f, sp_b = _sub_rms_pastel_pair(18)
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    f600, b600 = _full_height_card(1, warm=True), _full_height_card(2, warm=False)

    # Exact F69 #5 reproductions: single short slivers (1100/2100 & 1050/2100 equivalent) at same scale.
    _assert_symmetric((fe, be, _keep_bottom(be, 550), _keep_bottom(fe, 1050)), False)
    _assert_symmetric((fe, be, _keep_bottom(be, 525), _keep_bottom(fe, 1050)), False)
    _assert_symmetric((fp, bp, _keep_bottom(bp, 525), _keep_bottom(fp, 780)), False)
    # Same-side controls remain False.
    assert crossed_sides(fe, be, _keep_bottom(fe, 550), _keep_bottom(be, 1050)) is False
    assert crossed_sides(fp, bp, _keep_bottom(fp, 525), _keep_bottom(bp, 780)) is False

    # Dual short slivers at same scale must also abstain even with dual past-square scale modes present.
    _assert_symmetric((fe, be, _keep_bottom(be, 550), _keep_bottom(fe, 550)), False)
    assert crossed_sides(fe, be, _keep_bottom(be, 525), _keep_bottom(fe, 525)) is False
    assert crossed_sides(fp, bp, _keep_bottom(bp, 525), _keep_bottom(fp, 525)) is False

    # Cross-style coverage: vibrant, sub-RMS pastel high-pass, native 600 dpi, and blurred low-frequency cards.
    assert crossed_sides(fv, bv, _keep_bottom(bv, 550), fv) is False
    assert crossed_sides(fv, bv, _keep_bottom(bv, 550), _keep_bottom(fv, 550)) is False
    assert crossed_sides(sp_f, sp_b, _keep_bottom(sp_b, 550), sp_f) is False
    assert crossed_sides(sp_f, sp_b, _keep_bottom(sp_b, 550), _keep_bottom(sp_f, 550)) is False
    assert crossed_sides(f600, b600, _keep_bottom(b600, 1100), f600) is False
    assert crossed_sides(f600, b600, _keep_bottom(b600, 1100), _keep_bottom(f600, 1100)) is False
    assert crossed_sides(f600, b600, _keep_bottom(b600, 1050), f600) is False
    blur_f, blur_b = fe.filter(ImageFilter.GaussianBlur(18)), be.filter(ImageFilter.GaussianBlur(18))
    assert crossed_sides(blur_f, blur_b, _keep_bottom(blur_b, 525), blur_f) is False
    # Top-clipped and mildly rotated same-scale 550/1050 slivers also abstain.
    assert (
        crossed_sides(
            fe,
            be,
            be.crop((0, 0, 750, 550)).rotate(3.0, fillcolor=(228,) * 3),
            fe.rotate(-3.0, fillcolor=(228,) * 3),
        )
        is False
    )

    # Positive boundary control right above the 50% side floor (1150/2100 = 575/1050) remains True swapped.
    _assert_symmetric((fe, be, _keep_bottom(be, 575), fe), True)
    _assert_symmetric((fe, be, _keep_bottom(be, 575), _keep_bottom(fe, 575)), True)
    assert crossed_sides(fe, be, _keep_bottom(fe, 575), _keep_bottom(be, 575)) is False


def test_under_threshold_slivers_abstain_across_tight_and_loose_scales():
    """Slivers whose true physical overlap falls below 45% area or 50% side must abstain at every scale."""
    fe, be = _equal_luma_faces()

    # Tight crops (-1%..-3%, -8%) with 550/1050 sliver: true height overlap is ~47.4%-47.7% (< 50%).
    for pct in (0.01, 0.02, 0.03, 0.08):
        fa, ba = _tight_crop(fe, pct), _tight_crop(be, pct)
        assert crossed_sides(fa, ba, _keep_bottom(be, 550), fe) is False
    assert (
        crossed_sides(_tight_crop(fe, 0.08), _tight_crop(be, 0.08), _keep_bottom(be, 550), _keep_bottom(fe, 550))
        is False
    )

    # Loose surrounds (+4%, +6%, +8%, +10%) with slivers below 45% physical area or 50% side.
    for pct, h1, h2 in (
        (0.04, 550, 1050),   # true area ~44.5% < 45%, height ~48.0% < 50%
        (0.06, 575, 1050),   # true area ~43.7% < 45%, height ~48.9% < 50%
        (0.08, 525, 1050),   # true area ~37.1% < 45%, height ~43.1% < 50%
        (0.08, 575, 1050),   # true area ~40.7% < 45%, height ~47.2% < 50%
        (0.08, 620, 1050),   # true area ~43.9% < 45%
        (0.08, 620, 620),    # dual below 45% area
        (0.08, 630, 630),    # dual at ~44.6% area (< 45%)
        (0.10, 640, 640),    # true area ~42.3% < 45%
    ):
        fa, ba = _expand_surround(fe, pct, (228,) * 3), _expand_surround(be, pct, (228,) * 3)
        assert crossed_sides(fa, ba, _keep_bottom(be, h1), _keep_bottom(fe, h2)) is False

    # Simultaneous opposite extremes (loose8 vs tight8+640): ~32% area, ~44% height, 1.38x scale -> abstain.
    assert (
        crossed_sides(
            _expand_surround(fe, 0.08, (228,) * 3),
            _expand_surround(be, 0.08, (228,) * 3),
            _tight_crop(_keep_bottom(be, 640), 0.08),
            _tight_crop(_keep_bottom(fe, 640), 0.08),
        )
        is False
    )


# --- 2. F69 #6: Dual past-square swapped passes across tight and loose scales ---


def test_dual_past_square_across_tight_and_loose_scales_detected_and_symmetric(tmp_path):
    fe, be = _equal_luma_faces()
    a_loose = (_expand_surround(fe, 0.08, (228,) * 3), _expand_surround(be, 0.08, (228,) * 3))
    a_tight = (_tight_crop(fe, 0.08), _tight_crop(be, 0.08))

    # Exact F69 #6 cases: loose8 (640,680), loose8 (640,640), tight8 (640,640), plus tight8 (640,680).
    for label, a_pair, h1, h2 in (
        ("loose8_640_680", a_loose, 640, 680),
        ("loose8_640_640", a_loose, 640, 640),
        ("tight8_640_640", a_tight, 640, 640),
        ("tight8_640_680", a_tight, 640, 680),
    ):
        swapped = (_keep_bottom(be, h1), _keep_bottom(fe, h2))
        same = (_keep_bottom(fe, h1), _keep_bottom(be, h2))
        _assert_symmetric((*a_pair, *swapped), True)
        _assert_symmetric((*a_pair, *same), False)
        if label != "tight8_640_680":
            _assert_full_link_refusal(tmp_path / f"{label}_swap", a_pair, swapped)
            _assert_link_allowed(tmp_path / f"{label}_same", a_pair, same)


def test_dual_past_square_scale_styles_landscape_highpass_and_tall_boy():
    fv, bv = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    fp, bp = _soft_pastel_pair()
    sp_f, sp_b = _sub_rms_pastel_pair(18)

    # Vibrant, pastel, and sub-RMS pastel (high-pass detail fallback) under loose8 and tight8.
    for f, b, bg, loose_h2, same_is_loose in (
        (fv, bv, CREAM_RGB, 680, True),
        (fp, bp, (230, 232, 231), 640, False),
        (sp_f, sp_b, (231, 232, 229), 680, False),
    ):
        al = (_expand_surround(f, 0.08, bg), _expand_surround(b, 0.08, bg))
        at = (_tight_crop(f, 0.08), _tight_crop(b, 0.08))
        assert crossed_sides(*al, _keep_bottom(b, 640), _keep_bottom(f, loose_h2)) is True
        assert crossed_sides(*at, _keep_bottom(b, 640), _keep_bottom(f, 640)) is True
        same_a = al if same_is_loose else at
        assert crossed_sides(*same_a, _keep_bottom(f, 640), _keep_bottom(b, 640)) is False

    # Native landscape + mixed 300/600 dpi + 180-deg turn + WB drift + JPEG on tight8 + dual past-square.
    f600, b600 = _vibrant_card(1, warm=True, size=(1500, 2100)), _vibrant_card(2, warm=False, size=(1500, 2100))
    fa_land = _tight_crop(f600, 0.08).transpose(Image.Transpose.ROTATE_90)
    ba_land = _tight_crop(b600, 0.08).transpose(Image.Transpose.ROTATE_270)
    fb_deg = _jpeg_roundtrip(
        _apply_wb(_keep_bottom(bv, 640), (0.95, 1.0, 1.05), (-4, 0, 4)).transpose(Image.Transpose.ROTATE_180)
    )
    bb_deg = _jpeg_roundtrip(
        _apply_wb(_keep_bottom(fv, 680), (1.05, 1.0, 0.95), (4, 0, -4)).transpose(Image.Transpose.ROTATE_90)
    )
    _assert_symmetric((fa_land, ba_land, fb_deg, bb_deg), True)
    assert crossed_sides(fa_land, ba_land, bb_deg, fb_deg) is False

    # Non-standard narrow tall aspect (750x1200 -> ws=100 < std_short=114) with tight8 + dual past-square
    # (720/1200 = 60% height, past square and >50% interior overlap), while 750x1406 clipped past square
    # to 740/1406 = 52.6% has <50% interior overlap (~47.8%) and must abstain.
    tf = fv.resize((750, 1200), Image.Resampling.LANCZOS)
    tb = bv.resize((750, 1200), Image.Resampling.LANCZOS)
    t_tight = (_tight_crop(tf, 0.08), _tight_crop(tb, 0.08))
    assert crossed_sides(*t_tight, _keep_bottom(tb, 720), _keep_bottom(tf, 720)) is True
    assert crossed_sides(*t_tight, _keep_bottom(tf, 720), _keep_bottom(tb, 720)) is False
    tall_f = fv.resize((750, 1406), Image.Resampling.LANCZOS)
    tall_b = bv.resize((750, 1406), Image.Resampling.LANCZOS)
    assert (
        crossed_sides(
            _tight_crop(tall_f, 0.08),
            _tight_crop(tall_b, 0.08),
            _keep_bottom(tall_b, 740),
            _keep_bottom(tall_f, 740),
        )
        is False
    )


# --- 3. Negative controls & abstentions on the new dual-past-square scale modes ---


def test_dual_past_square_scale_negative_controls_and_checklists():
    fe, be = _equal_luma_faces()
    a_loose = (_expand_surround(fe, 0.08, (228,) * 3), _expand_surround(be, 0.08, (228,) * 3))
    a_tight = (_tight_crop(fe, 0.08), _tight_crop(be, 0.08))

    # Near-identical checklists with opposing +-4.5 deg skew across loose8 and tight8 dual past-square.
    sa, sb = _checklist_face("111"), _checklist_face("999")
    assert crossed_sides(
        _expand_surround(sa, 0.08, CREAM_RGB).rotate(4.5, fillcolor=CREAM_RGB),
        _expand_surround(sb, 0.08, CREAM_RGB).rotate(-4.5, fillcolor=CREAM_RGB),
        _keep_bottom(sa, 640).rotate(-4.5, fillcolor=CREAM_RGB),
        _keep_bottom(sb, 680).rotate(4.5, fillcolor=CREAM_RGB),
    ) is False
    assert crossed_sides(
        _tight_crop(sa, 0.08).rotate(4.5, fillcolor=CREAM_RGB),
        _tight_crop(sb, 0.08).rotate(-4.5, fillcolor=CREAM_RGB),
        _keep_bottom(sa, 640).rotate(-4.5, fillcolor=CREAM_RGB),
        _keep_bottom(sb, 640).rotate(4.5, fillcolor=CREAM_RGB),
    ) is False

    # Different cards, shared generic back, partial cross, mirrored, opposite-edge, and ultra-faint delta=8.
    f2, b2 = _distinct_card(3, green=True), _distinct_card(4, green=False)
    assert crossed_sides(*a_loose, _keep_bottom(f2, 640), _keep_bottom(b2, 680)) is False
    assert crossed_sides(*a_loose, _keep_bottom(b2, 640), _keep_bottom(f2, 640)) is False
    assert crossed_sides(*a_tight, _keep_bottom(f2, 640), _keep_bottom(b2, 640)) is False
    assert crossed_sides(*a_loose, _keep_bottom(f2, 640), _keep_bottom(be, 680)) is False
    assert (
        crossed_sides(a_loose[0], _expand_surround(f2, 0.08, (228,) * 3), _keep_bottom(be, 640), _keep_bottom(fe, 680))
        is False
    )
    assert crossed_sides(
        *a_tight,
        _keep_bottom(be, 640).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        _keep_bottom(fe, 640).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
    ) is False
    # Opposite-edge dual past-square (top 640 vs bottom 640 -> insufficient interior overlap).
    assert crossed_sides(
        _tight_crop(fe.crop((0, 0, 750, 660)), 0.04),
        _tight_crop(be.crop((0, 0, 750, 660)), 0.04),
        _keep_bottom(be, 640),
        _keep_bottom(fe, 640),
    ) is False
    f8, b8 = _sub_rms_pastel_pair(8)
    assert crossed_sides(
        _tight_crop(f8, 0.08), _tight_crop(b8, 0.08), _keep_bottom(b8, 640), _keep_bottom(f8, 640)
    ) is False


# --- 4. Direct invariants on dual-frame overlap, directional symmetry, and untouched thresholds ---


def test_score_warp_dual_frame_overlap_and_exact_symmetry():
    # A warp with sv < 1.0 can satisfy fixed-frame overlap while failing moving-frame physical overlap.
    rng = np.random.default_rng(7)
    fixed = rng.uniform(20.0, 80.0, (70, 96, 3)).astype(np.float32)
    moving = rng.uniform(20.0, 80.0, (116, 82, 3)).astype(np.float32)
    # Scale fixed->moving by 0.90: fixed height 60 maps to 54 in moving (54/116 = 0.466 < 0.50),
    # even though 60/116 = 0.517 would have falsely passed fixed/moving mixed-unit checking.
    warp_shrink = np.array([[0.90, 0.0, 0.0], [0.0, 0.90, 0.0]], dtype=np.float32)
    assert not cs._overlap_satisfies_bounds(60, 82, 116, 82, warp_shrink)
    assert cs._score_warp(fixed[:60, :82], moving, warp_shrink) is None
    # Exact inverse check: same physical rectangle at 1/0.90 in reverse direction must also fail.
    warp_grow = np.array([[1.0 / 0.90, 0.0, 0.0], [0.0, 1.0 / 0.90, 0.0]], dtype=np.float32)
    assert not cs._overlap_satisfies_bounds(116, 82, 60, 82, warp_grow)

    # Exact float symmetry on _pair_similarity for loose8 + past-square pair.
    fe, _ = _equal_luma_faces()
    fa = _expand_surround(fe, 0.08, (228,) * 3)
    bb = _keep_bottom(fe, 640)
    pa = cs._prepare(fa)
    rw = round(114 * cs.CLIPPED_PASS_SCALE)
    r = cs._standard_dims(*bb.size)[2]
    pb = (cs._prepare_target(bb, rw, round(rw * r), rotate_past_square=True), 0.0)
    assert pa is not None and pb[0] is not None
    assert cs._pair_similarity(pa, pb) == cs._pair_similarity(pb, pa)


def test_standards_and_thresholds_not_relaxed():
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
