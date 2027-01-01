"""Focused regression and adversarial tests for F90 #5 and #6 in crossed_sides.

Covers:
  - F90 #5: raw disagreement vs genuine raw abstention during detail straight-side
    refutation in check_refuted (preventing swapped scans from falsely linking while
    preserving genuine same-side low-contrast controls).
  - F90 #6: smooth non-linear gradient slivers below 50% interior support (525/1050
    = 45.2%, top/lateral slivers, JPEG, and +-4.5 deg) abstaining symmetrically
    while valid gradients at or above the floor remain detected.

All tests are offline and synthetic with scanner hardware and external reader/grader
hooks explicitly stubbed.
"""

from __future__ import annotations

import math
from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import (
    app,
    app_cards,
    capture,
    defect_evidence,
    duplicates,
    evidence_checks,
    grader,
    identify,
    rescan_center,
    scan_backing,
)
from card_grading import crossed_sides as cs
from card_grading.app_settings import ApiError, Job, read_catalogue, write_catalogue
from card_grading.crossed_sides import crossed_sides
from test_asymmetric_crossed import (
    CREAM_RGB,
    _assert_full_link_refusal,
    _assert_link_allowed,
    _assert_symmetric,
    _checklist_face,
    _jpeg_roundtrip,
    _keep_bottom,
    _tight_crop,
    _write_photo_pair,
)
from test_crossed_gradient_adverse import _semi180_low_rms_rot90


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


def _lab_to_rgb_pair(fl: np.ndarray, bl: np.ndarray) -> tuple[Image.Image, Image.Image]:
    return (
        Image.fromarray((np.clip(cv2.cvtColor(fl, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8)),
        Image.fromarray((np.clip(cv2.cvtColor(bl, cv2.COLOR_Lab2RGB), 0.0, 1.0) * 255.0).astype(np.uint8)),
    )


def _rot(image: Image.Image, deg: float, fill: tuple[int, int, int]) -> Image.Image:
    return image.rotate(deg, resample=Image.Resampling.BILINEAR, fillcolor=fill)


def _f90_5_shared_luma_tanh_chroma_pair() -> tuple[Image.Image, Image.Image]:
    """Shared high-pass L* geometry + opposite smooth tanh a*/b* chroma near MIN_RMS_LAB."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    mask = np.zeros((h, w), dtype=np.uint8)
    for gy in range(140, 920, 130):
        for gx in range(120, 640, 130):
            cv2.rectangle(mask, (gx, gy), (gx + 48, gy + 48), 255, -1)
    cv2.circle(mask, (240, 320), 65, 255, -1)
    cv2.rectangle(mask, (420, 620), (590, 810), 255, -1)
    fl = np.full((h, w, 3), [75.0, 0.0, 0.0], dtype=np.float32)
    bl = np.full((h, w, 3), [75.0, 0.0, 0.0], dtype=np.float32)
    fl[..., 1] = 2.2 * np.tanh(xn / 0.15)
    fl[..., 2] = 2.2 * np.tanh(yn / 0.15)
    bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    fl[mask > 0, 0] -= 5.3
    bl[mask > 0, 0] -= 5.3
    return _lab_to_rgb_pair(fl, bl)


def _diamond_gaussian_chroma_pair() -> tuple[Image.Image, Image.Image]:
    """Independent F90 #5 variant: diamond/badge L* detail + opposite Gaussian chroma lobes."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    mask = np.zeros((h, w), dtype=np.uint8)
    for gy in range(180, 880, 130):
        for gx in range(150, 610, 130):
            pts = np.array([[gx, gy - 32], [gx + 32, gy], [gx, gy + 32], [gx - 32, gy]], dtype=np.int32)
            cv2.fillPoly(mask, [pts], 255)
    cv2.fillPoly(mask, [np.array([[220, 220], [330, 390], [120, 390]], dtype=np.int32)], 255)
    cv2.rectangle(mask, (410, 610), (610, 820), 255, -1)
    fl = np.full((h, w, 3), [74.0, 0.0, 0.0], dtype=np.float32)
    bl = np.full((h, w, 3), [74.0, 0.0, 0.0], dtype=np.float32)
    fl[..., 1] = 3.51 * (
        np.exp(-((xn - 0.18) ** 2 + (yn - 0.12) ** 2) / 0.12)
        - np.exp(-((xn + 0.15) ** 2 + (yn + 0.15) ** 2) / 0.12)
    )
    fl[..., 2] = 3.51 * (
        np.exp(-((xn + 0.16) ** 2 + (yn - 0.14) ** 2) / 0.12)
        - np.exp(-((xn - 0.14) ** 2 + (yn + 0.16) ** 2) / 0.12)
    )
    bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    fl[mask > 0, 0] -= 5.42
    bl[mask > 0, 0] -= 5.42
    return _lab_to_rgb_pair(fl, bl)


def _mid_ratio_lin_quad_pair() -> tuple[Image.Image, Image.Image]:
    """Exact F90 #6 smooth linear+quadratic Lab gradient pair."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    fl = np.zeros((h, w, 3), dtype=np.float32)
    bl = np.zeros((h, w, 3), dtype=np.float32)
    fl[..., 0] = bl[..., 0] = 60.0 + 18.0 * yn + 25.0 * (yn**2 - 0.1)
    fl[..., 1] = 16.0 * xn + 18.0 * (xn**2 - 0.1)
    fl[..., 2] = 16.0 * yn + 18.0 * (yn**2 - 0.1)
    bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    return _lab_to_rgb_pair(fl, bl)


def _lin_quad_v2_pair() -> tuple[Image.Image, Image.Image]:
    """Independent linear+quadratic gradient with stronger curvature ratio (~0.24)."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    fl = np.zeros((h, w, 3), dtype=np.float32)
    bl = np.zeros((h, w, 3), dtype=np.float32)
    fl[..., 0] = bl[..., 0] = 60.0 + 18.0 * yn + 22.0 * (yn**2 - 0.1)
    fl[..., 1] = 22.0 * xn + 24.0 * (xn**2 - 0.1)
    fl[..., 2] = 22.0 * yn + 24.0 * (yn**2 - 0.1)
    bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    return _lab_to_rgb_pair(fl, bl)


def _sin_quad_pair() -> tuple[Image.Image, Image.Image]:
    """Independent smooth sine+quadratic gradient pair."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    fl = np.zeros((h, w, 3), dtype=np.float32)
    bl = np.zeros((h, w, 3), dtype=np.float32)
    fl[..., 0] = bl[..., 0] = 58.0 + 20.0 * yn + 22.0 * (yn**2 - 0.1)
    fl[..., 1] = 16.0 * np.sin(math.pi * xn) + 14.0 * (xn**2 - 0.1)
    fl[..., 2] = 16.0 * np.sin(math.pi * yn) + 14.0 * (yn**2 - 0.1)
    bl[..., 1], bl[..., 2] = -fl[..., 1], -fl[..., 2]
    return _lab_to_rgb_pair(fl, bl)


def _eq_luma_lin_quad_pair() -> tuple[Image.Image, Image.Image]:
    """Constant-L* linear+quadratic chroma gradient isolating crossed_sides in E2E rescan_center."""
    h, w = 1050, 750
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn, xn = yy / h - 0.5, xx / w - 0.5
    fl = np.zeros((h, w, 3), dtype=np.float32)
    bl = np.zeros((h, w, 3), dtype=np.float32)
    fl[..., 0] = bl[..., 0] = 65.0
    fl[..., 1] = 16.0 * xn + 18.0 * (xn**2 - 0.1)
    fl[..., 2] = 16.0 * yn + 18.0 * (yn**2 - 0.1)
    bl[..., 1] = -fl[..., 1]
    bl[..., 2] = fl[..., 2]
    return _lab_to_rgb_pair(fl, bl)


def _write_png_pair(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> tuple[Path, list[dict]]:
    lib = tmp_path / "lib"
    (lib / "images/Box1").mkdir(parents=True)
    pass_a[0].save(lib / "images/Box1/c1_f.png")
    pass_a[1].save(lib / "images/Box1/c1_b.png")
    pass_b[0].save(lib / "images/Box1/c2_f.png")
    pass_b[1].save(lib / "images/Box1/c2_b.png")
    code = "1981-TOPPS-10-DOE"
    rows = [
        dict(
            card_id="c1",
            batch="Box1",
            card_code=code,
            player="JOHN DOE",
            front_file="images/Box1/c1_f.png",
            back_file="images/Box1/c1_b.png",
            capture_source="photo",
            scanned_at="2026-01-01",
            second_look="",
        ),
        dict(
            card_id="c2",
            batch="Box1",
            card_code=code,
            player="JOHN DOE",
            front_file="images/Box1/c2_f.png",
            back_file="images/Box1/c2_b.png",
            capture_source="photo",
            scanned_at="2026-01-02",
            second_look=duplicates.SECOND_LOOK_REVIEW,
            rescan_target="c1",
            rescan_stamp="2026-01-01",
            rescan_code=code,
        ),
    ]
    write_catalogue(lib, list(rows[0]), rows)
    return lib, read_catalogue(lib)[1]


def _assert_png_refusal(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    lib, rows = _write_png_pair(tmp_path, pass_a, pass_b)
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert panel.get("unaligned") == ["front", "back"]
        assert rescan_center.group_disagreement(lib, rows) == "alignment"
        before = read_catalogue(lib)[1]
        with pytest.raises(ApiError) as exc:
            rescan_center.resolve(
                api,
                dict(
                    card_id="c2",
                    target_id="c1",
                    decision="link",
                    code="1981-TOPPS-10-DOE",
                    stamp="2026-01-02",
                    target_stamp="2026-01-01",
                ),
            )
        assert exc.value.status == 409
        assert read_catalogue(lib)[1] == before
        assert app_cards.measured_row(lib, rows[0], (rows[1],)).get(scan_backing.COLUMN) == "alignment"
        linked = [
            rows[0].copy(),
            rows[1] | {"duplicate": duplicates.RESCAN, "same_as": "c1", "second_look": ""},
        ]
        assert evidence_checks.holds(lib, linked, grading=True).get("c1") == "alignment"
        sep = rescan_center.resolve(api, dict(card_id="c2", stamp="2026-01-02", decision="separate"))
        assert sep.get("check_pair") is True


def _assert_png_allowed(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    lib, _ = _write_png_pair(tmp_path, pass_a, pass_b)
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert not panel.get("unaligned")
        res = rescan_center.resolve(
            api,
            dict(
                card_id="c2",
                target_id="c1",
                decision="link",
                code="1981-TOPPS-10-DOE",
                stamp="2026-01-02",
                target_stamp="2026-01-01",
            ),
        )
        assert res["linked"] is True


# --- 1. F90 #5: Detail cannot negate genuine raw straight disagreement ---


def test_f90_5_detail_cannot_negate_raw_disagreement_symmetric_and_e2e(tmp_path):
    im_f, im_b = _f90_5_shared_luma_tanh_chroma_pair()
    fb, bb = _tight_crop(im_b, 0.04), _tight_crop(im_f, 0.04)

    # Confirm the boundary regime: std faces exceed MIN_RMS_LAB while tight pass A dips below it.
    p_f = cs._prepare(im_f)
    assert p_f is not None and cs._rms_lab(p_f[0].reshape(-1, 3)) >= cs.MIN_RMS_LAB
    d_f = cs._standard_dims(*im_f.size)
    tight_f = cs._prepare_target(im_f, round(d_f[0] * cs.TIGHT_CROP_SCALE), round(d_f[1] * cs.TIGHT_CROP_SCALE))
    assert tight_f is not None and cs._rms_lab(tight_f.reshape(-1, 3)) < cs.MIN_RMS_LAB

    # Uncropped, tight4, JPEG q95, and opposing +-4.5 deg skew: swapped detected symmetrically, same-side False.
    _assert_symmetric((im_f, im_b, im_b, im_f), True)
    _assert_symmetric((im_f, im_b, fb, bb), True)
    _assert_symmetric((im_f, im_b, bb, fb), False)
    _assert_symmetric(
        (_jpeg_roundtrip(im_f, 95), _jpeg_roundtrip(im_b, 95), _jpeg_roundtrip(fb, 95), _jpeg_roundtrip(bb, 95)),
        True,
    )
    _assert_symmetric(
        (_jpeg_roundtrip(im_f, 95), _jpeg_roundtrip(im_b, 95), _jpeg_roundtrip(bb, 95), _jpeg_roundtrip(fb, 95)),
        False,
    )
    bg = tuple(int(c) for c in im_f.getpixel((0, 0)))
    _assert_symmetric(
        (_rot(im_f, 4.5, bg), _rot(im_b, -4.5, bg), _rot(fb, -4.5, bg), _rot(bb, 4.5, bg)),
        True,
    )
    _assert_symmetric(
        (_rot(im_f, 4.5, bg), _rot(im_b, -4.5, bg), _rot(bb, -4.5, bg), _rot(fb, 4.5, bg)),
        False,
    )

    # End-to-end PNG refusal in both pass orders; genuine same-side link still allowed.
    _assert_png_refusal(tmp_path / "f90_5_swap_fwd", (im_f, im_b), (fb, bb))
    _assert_png_refusal(tmp_path / "f90_5_swap_rev", (fb, bb), (im_f, im_b))
    _assert_png_allowed(tmp_path / "f90_5_same_fwd", (im_f, im_b), (bb, fb))
    _assert_png_allowed(tmp_path / "f90_5_same_rev", (bb, fb), (im_f, im_b))


def test_f90_5_independent_variant_and_raw_abstention_same_side_controls(tmp_path):
    # Independent variant: diamond/triangle L* detail + antisymmetric Gaussian chroma lobes.
    fd, bd = _diamond_gaussian_chroma_pair()
    fb_d, bb_d = _tight_crop(bd, 0.04), _tight_crop(fd, 0.04)
    bg_d = tuple(int(c) for c in fd.getpixel((0, 0)))

    _assert_symmetric((fd, bd, fb_d, bb_d), True)
    _assert_symmetric((fd, bd, bb_d, fb_d), False)
    _assert_symmetric(
        (_jpeg_roundtrip(fd, 95), _jpeg_roundtrip(bd, 95), _jpeg_roundtrip(fb_d, 95), _jpeg_roundtrip(bb_d, 95)),
        True,
    )
    _assert_symmetric(
        (_rot(fd, 4.5, bg_d), _rot(bd, -4.5, bg_d), _rot(fb_d, -4.5, bg_d), _rot(bb_d, 4.5, bg_d)),
        True,
    )
    _assert_symmetric(
        (_rot(fd, 4.5, bg_d), _rot(bd, -4.5, bg_d), _rot(bb_d, -4.5, bg_d), _rot(fb_d, 4.5, bg_d)),
        False,
    )

    # Genuine lack of raw signal control (F81 #5b regime): resampled raw genuinely abstains
    # on a straight pair while detail confirms straight -> must remain False (link allowed).
    f5b, b5b = _semi180_low_rms_rot90(16, 16, 640)
    fa5b, ba5b = _tight_crop(f5b, 0.06), _tight_crop(b5b, 0.06)
    fb5b, bb5b = _keep_bottom(f5b, 650), _keep_bottom(b5b, 650)
    _assert_symmetric((fa5b, ba5b, fb5b, bb5b), False)
    _assert_symmetric((f5b, b5b, b5b, f5b), True)
    _assert_link_allowed(tmp_path / "f5b_same_ok", (f5b, b5b), (f5b, b5b))

    # Genuine same-side faded near-identical checklist with opposing +-4.5 deg skew stays False.
    sa_hi, sb_hi = _checklist_face("111"), _checklist_face("999")
    bg_arr = np.array(CREAM_RGB, dtype=np.float32)
    sa_low = Image.fromarray(np.clip(bg_arr + 0.16 * (np.asarray(sa_hi, np.float32) - bg_arr), 0, 255).astype(np.uint8))
    sb_low = Image.fromarray(np.clip(bg_arr + 0.16 * (np.asarray(sb_hi, np.float32) - bg_arr), 0, 255).astype(np.uint8))
    _assert_symmetric(
        (
            _tight_crop(sa_low, 0.08).rotate(4.5, fillcolor=CREAM_RGB),
            _tight_crop(sb_low, 0.08).rotate(-4.5, fillcolor=CREAM_RGB),
            _keep_bottom(sa_low, 640).rotate(-4.5, fillcolor=CREAM_RGB),
            _keep_bottom(sb_low, 680).rotate(4.5, fillcolor=CREAM_RGB),
        ),
        False,
    )


def test_f90_5_raw_disagreement_vs_true_raw_abstention_contract(monkeypatch):
    """Direct check_refuted contract: raw score <= bar blocks detail refutation; true abstention allows it."""
    im_f, im_b = _f90_5_shared_luma_tanh_chroma_pair()
    fb, bb = _tight_crop(im_b, 0.04), _tight_crop(im_f, 0.04)

    # Case A: On ('std', 'std', 'tight', 'tight'), force both raw straight pairs to abstain (None)
    # at MIN_RMS_LAB while detail still sees identical high-pass L* (det_str ~ det_cross ~ 0.95)
    # and raw at MIN_DETAIL_RMS_LAB disagrees (~0.75 <= raw_bar): swapped pair MUST still return True.
    real_pair_sim = cs._pair_similarity

    def abstain_tight_raw(u, v, **kwargs):
        if kwargs.get("min_rms") is None and u[0].shape != v[0].shape:
            # Simulate raw abstention (< MIN_RMS_LAB) on resampled cross-scale pairs only.
            if u[0].shape[0] < 130 or v[0].shape[0] < 130:
                return None
        return real_pair_sim(u, v, **kwargs)

    monkeypatch.setattr(cs, "_pair_similarity", abstain_tight_raw)
    assert crossed_sides(im_f, im_b, fb, bb) is True
    assert crossed_sides(fb, bb, im_f, im_b) is True
    assert crossed_sides(im_f, im_b, bb, fb) is False


# --- 2. F90 #6: Smooth non-linear slivers <50% abstain; >=50% gradients stay detected ---


def test_f90_6_mid_ratio_lin_quad_slivers_abstain_symmetric_jpeg_and_skew(tmp_path):
    fm, bm = _mid_ratio_lin_quad_pair()
    bg = tuple(int(c) for c in fm.getpixel((0, 0)))

    # Bottom 480, 525 (45.2% interior), and 550 (47.8%) slivers abstain symmetrically (single & dual).
    for kh in (480, 525, 550):
        _assert_symmetric((fm, bm, _keep_bottom(bm, kh), fm), False)
        _assert_symmetric((fm, bm, _keep_bottom(bm, kh), _keep_bottom(fm, kh)), False)
        assert crossed_sides(fm, bm, _keep_bottom(fm, kh), bm) is False

    # Top 525/1050 and lateral left/right 375/750 (<50% width) slivers also abstain symmetrically.
    _assert_symmetric((fm, bm, bm.crop((0, 0, 750, 525)), fm), False)
    _assert_symmetric((fm, bm, bm.crop((0, 0, 375, 1050)), fm), False)
    _assert_symmetric((fm, bm, bm.crop((375, 0, 750, 1050)), fm), False)

    # JPEG compression (q95, q80, q60) must not create false >=50% support on 525/1050.
    for quality in (95, 80, 60):
        _assert_symmetric(
            (
                _jpeg_roundtrip(fm, quality),
                _jpeg_roundtrip(bm, quality),
                _jpeg_roundtrip(_keep_bottom(bm, 525), quality),
                _jpeg_roundtrip(fm, quality),
            ),
            False,
        )

    # Opposing +-4.5 deg skew on 525/1050 and 550/1050 slivers abstains symmetrically.
    for kh in (525, 550):
        _assert_symmetric(
            (_rot(fm, 4.5, bg), _rot(bm, 4.5, bg), _rot(_keep_bottom(bm, kh), -4.5, bg), _rot(fm, -4.5, bg)),
            False,
        )

    # End-to-end: equal-luma linear+quadratic 525/1050 isolates crossed_sides (artwork_registration abstains),
    # produces no fabricated unaligned veto, and abstention never auto-links in join().
    fe, be = _eq_luma_lin_quad_pair()
    assert defect_evidence.artwork_registration(fe, _keep_bottom(be, 525)) == (None, False)
    _assert_symmetric((fe, be, _keep_bottom(be, 525), fe), False)
    lib, rows = _write_photo_pair(tmp_path / "f90_6_525_abstain", (fe, be), (_keep_bottom(be, 525), fe))
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert not panel.get("unaligned")
    rows[1]["second_look"] = duplicates.SECOND_LOOK_WAITING
    rows[1]["rescan_target"] = ""
    write_catalogue(lib, list(rows[0]), rows)
    with closing(app.CardApp(lib, "", "")) as api:
        rescan_center.join(api, Job("join", True))
        after = {r["card_id"]: r for r in read_catalogue(lib)[1]}
        assert duplicates.pending(after["c2"]) and after["c2"]["duplicate"] != duplicates.RESCAN
        assert after["c2"]["same_as"] == ""


def test_f90_6_gradients_at_or_above_floor_and_independent_variants(tmp_path):
    # mid_ratio_lin_quad at/above the 50% interior floor: 580, 600, 640, intact.
    fm, bm = _mid_ratio_lin_quad_pair()
    bg = tuple(int(c) for c in fm.getpixel((0, 0)))

    for kh in (580, 600, 640, 1050):
        _assert_symmetric((fm, bm, _keep_bottom(bm, kh), fm), True)
        _assert_symmetric((fm, bm, _keep_bottom(bm, kh), _keep_bottom(fm, kh)), True)
        _assert_symmetric((fm, bm, _keep_bottom(fm, kh), bm), False)

    # Valid >=50% gradients survive JPEG (q95, q80) and opposing +-4.5 deg skew cleanly.
    for quality in (95, 80):
        _assert_symmetric(
            (
                _jpeg_roundtrip(fm, quality),
                _jpeg_roundtrip(bm, quality),
                _jpeg_roundtrip(_keep_bottom(bm, 600), quality),
                _jpeg_roundtrip(fm, quality),
            ),
            True,
        )
        assert crossed_sides(
            _jpeg_roundtrip(fm, quality),
            _jpeg_roundtrip(bm, quality),
            _jpeg_roundtrip(_keep_bottom(fm, 600), quality),
            _jpeg_roundtrip(bm, quality),
        ) is False

    for kh in (600, 640):
        _assert_symmetric(
            (_rot(fm, 4.5, bg), _rot(bm, 4.5, bg), _rot(_keep_bottom(bm, kh), -4.5, bg), _rot(fm, -4.5, bg)),
            True,
        )
        _assert_symmetric(
            (_rot(fm, 4.5, bg), _rot(bm, 4.5, bg), _rot(_keep_bottom(fm, kh), -4.5, bg), _rot(bm, -4.5, bg)),
            False,
        )

    # End-to-end via equal-luma linear+quadratic gradient (isolating crossed_sides):
    # valid 600/1050 swapped refused with unaligned=['front', 'back']; genuine same-side allowed.
    fe, be = _eq_luma_lin_quad_pair()
    assert defect_evidence.artwork_registration(fe, _keep_bottom(be, 600)) == (None, False)
    _assert_full_link_refusal(tmp_path / "f90_6_600_swap", (fe, be), (_keep_bottom(be, 600), fe))
    _assert_link_allowed(tmp_path / "f90_6_600_same", (fe, be), (_keep_bottom(fe, 600), be))

    # Independent gradient variants: lin_quad_v2 and sin_quad (<50% abstain, >=50% detect).
    for make_fn in (_lin_quad_v2_pair, _sin_quad_pair):
        fi, bi = make_fn()
        _assert_symmetric((fi, bi, _keep_bottom(bi, 525), fi), False)
        _assert_symmetric((fi, bi, _keep_bottom(bi, 550), fi), False)
        _assert_symmetric((fi, bi, _keep_bottom(bi, 600), fi), True)
        _assert_symmetric((fi, bi, _keep_bottom(fi, 600), bi), False)

    # 600 dpi resolution-invariance check (1050/2100 = 45.2% abstains; 1200/2100 = 53.1% detects).
    f600 = fm.resize((1500, 2100), Image.Resampling.BILINEAR)
    b600 = bm.resize((1500, 2100), Image.Resampling.BILINEAR)
    _assert_symmetric((f600, b600, _keep_bottom(b600, 1050), f600), False)
    _assert_symmetric((f600, b600, _keep_bottom(b600, 1200), f600), True)
    _assert_symmetric((f600, b600, _keep_bottom(f600, 1200), b600), False)


def test_confidence_thresholds_and_bounds_unchanged():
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
