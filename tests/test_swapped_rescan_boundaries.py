"""Boundary and adversarial tests for crossed_sides skew, pastel contrast, and past-square clipping."""

from __future__ import annotations

import io
import math
from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageFilter

from card_grading import (
    app,
    app_cards,
    capture,
    duplicates,
    evidence_checks,
    rescan_center,
    scan_backing,
)
from card_grading import crossed_sides as cs
from card_grading.app_settings import ApiError, read_catalogue, write_catalogue
from card_grading.crossed_sides import crossed_sides

CREAM_RGB = (242, 236, 218)


@pytest.fixture(autouse=True)
def _block_scanner(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected scanner hardware access during offline boundary test")

    for name in (
        "scanner_installed",
        "list_scanners",
        "find_scanner",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, name, forbidden)


def _apply_wb(
    image: Image.Image,
    gains: tuple[float, float, float],
    bias: tuple[int, int, int] = (0, 0, 0),
) -> Image.Image:
    arr = np.asarray(image, dtype=np.float32) * np.array(gains, dtype=np.float32) + np.array(bias, dtype=np.float32)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _add_lamp_gradient(image: Image.Image, amp: float) -> Image.Image:
    arr = np.asarray(image, dtype=np.float32)
    ramp = np.linspace(-amp, amp, arr.shape[0], dtype=np.float32)[:, None, None]
    return Image.fromarray(np.clip(arr + ramp, 0, 255).astype(np.uint8))


def _add_vignette(image: Image.Image, amp: float) -> Image.Image:
    arr = np.asarray(image, dtype=np.float32)
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    radius2 = ((yy - h / 2.0) / (h / 2.0)) ** 2 + ((xx - w / 2.0) / (w / 2.0)) ** 2
    return Image.fromarray(np.clip(arr - amp * radius2[..., None], 0, 255).astype(np.uint8))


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


def _checklist_face(last_number: str) -> Image.Image:
    ink = (50, 55, 65)
    rng = np.random.default_rng(42)
    img = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.rectangle(img, (40, 45), (710, 1005), ink, 13)
    cv2.rectangle(img, (85, 100), (665, 245), ink, -1)
    cv2.putText(img, "CHECKLIST", (108, 195), cv2.FONT_HERSHEY_DUPLEX, 1.8, CREAM_RGB, 4)
    for row in range(11):
        nums = [str(n) for n in rng.integers(100, 999, 5)]
        if row == 9:
            nums[-1] = last_number
        cv2.putText(img, " ".join(nums), (98, 320 + 54 * row), cv2.FONT_HERSHEY_DUPLEX, 1.3, ink, 3)
    return Image.fromarray(img)


def _full_height_card(seed: int, *, warm: bool, size: tuple[int, int] = (1500, 2100)) -> Image.Image:
    w, h = size
    sx, sy = w / 1500.0, h / 2100.0
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), CREAM_RGB, dtype=np.uint8)
    img = np.clip(img.astype(np.int16) + rng.integers(-2, 3, img.shape), 0, 255).astype(np.uint8)
    pal = ((180, 92, 78), (196, 108, 82), (168, 100, 78)) if warm else ((72, 128, 182), (82, 144, 196), (66, 148, 142))

    def pt(x: int, y: int) -> tuple[int, int]:
        return round(x * sx), round(y * sy)

    cv2.rectangle(img, pt(110, 110), pt(1390, 1990), pal[0], max(4, round(24 * sx)))
    cv2.rectangle(img, pt(134, 134), pt(1366, 290), pal[1], -1)
    cv2.circle(img, pt(540, 820), round(200 * sx), pal[0], -1)
    cv2.circle(img, pt(540, 820), round(120 * sx), CREAM_RGB, -1)
    cv2.rectangle(img, pt(740, 1320), pt(1260, 1700), pal[1], -1)
    cv2.rectangle(img, pt(240, 1500), pt(620, 1820), pal[2], -1)
    cv2.rectangle(img, pt(220, 1870), pt(1280, 1945), pal[0], -1)
    return Image.fromarray(img)


def _pastel_pair(delta: int) -> tuple[Image.Image, Image.Image]:
    """Low-contrast pastel front/back sharing grayscale geometry with asymmetric accents."""
    h, w = 1050, 750
    pf = np.full((h, w, 3), (236, 232, 220), dtype=np.uint8)
    pb = np.full((h, w, 3), (226, 232, 238), dtype=np.uint8)
    for arr, base in ((pf, (236, 232, 220)), (pb, (226, 232, 238))):
        col = tuple(c - delta for c in base)
        cv2.rectangle(arr, (90, 90), (660, 260), col, -1)
        cv2.circle(arr, (280, 520), 140, col, -1)
        cv2.rectangle(arr, (420, 700), (650, 920), col, -1)
    half = max(1, delta // 2)
    accent = max(1, delta - 1)
    cv2.rectangle(pf, (460, 320), (640, 540), (236 - half, 232 - accent, 220 - accent), -1)
    cv2.rectangle(pb, (100, 680), (290, 900), (226 - accent, 232 - accent, 238 - half), -1)
    return Image.fromarray(pf), Image.fromarray(pb)


def _near_identical_pastel_pair(delta: int) -> tuple[Image.Image, Image.Image]:
    h, w = 1050, 750
    base = (236, 232, 220)
    col = tuple(c - delta for c in base)
    f = np.full((h, w, 3), base, dtype=np.uint8)
    b = np.full((h, w, 3), base, dtype=np.uint8)
    for arr in (f, b):
        cv2.rectangle(arr, (90, 90), (660, 260), col, -1)
        cv2.circle(arr, (280, 520), 140, col, -1)
        cv2.rectangle(arr, (420, 700), (650, 920), col, -1)
    cv2.rectangle(f, (460, 320), (540, 390), col, -1)
    cv2.rectangle(b, (460, 400), (540, 470), col, -1)
    return Image.fromarray(f), Image.fromarray(b)


def _assert_symmetric(quad: tuple[Image.Image, Image.Image, Image.Image, Image.Image], expected: bool) -> None:
    fa, ba, fb, bb = quad
    assert crossed_sides(fa, ba, fb, bb) is expected
    assert crossed_sides(fb, bb, fa, ba) is expected
    assert crossed_sides(ba, fa, bb, fb) is expected


def _write_photo_pair(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
    *,
    code: str = "1981-TOPPS-10-DOE",
    player: str = "JOHN DOE",
) -> tuple[Path, list[dict]]:
    lib = tmp_path / "lib"
    (lib / "images/Box1").mkdir(parents=True)
    pass_a[0].save(lib / "images/Box1/c1_f.jpg", quality=95)
    pass_a[1].save(lib / "images/Box1/c1_b.jpg", quality=95)
    pass_b[0].save(lib / "images/Box1/c2_f.jpg", quality=95)
    pass_b[1].save(lib / "images/Box1/c2_b.jpg", quality=95)
    rows = [
        dict(
            card_id="c1",
            batch="Box1",
            card_code=code,
            player=player,
            front_file="images/Box1/c1_f.jpg",
            back_file="images/Box1/c1_b.jpg",
            capture_source="photo",
            scanned_at="2026-01-01",
            second_look="",
        ),
        dict(
            card_id="c2",
            batch="Box1",
            card_code=code,
            player=player,
            front_file="images/Box1/c2_f.jpg",
            back_file="images/Box1/c2_b.jpg",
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


# --- 1. Opposing skew boundaries on same-template genuine repeats & swapped controls ---


@pytest.mark.parametrize("deg", [4.5, 5.0, 6.0])
def test_opposing_skew_near_identical_genuine_stays_false(deg):
    side_a, side_b = _checklist_face("111"), _checklist_face("999")
    fa = side_a.rotate(deg, fillcolor=CREAM_RGB)
    ba = side_b.rotate(-deg, fillcolor=CREAM_RGB)
    fb = side_a.rotate(-deg, fillcolor=CREAM_RGB)
    bb = side_b.rotate(deg, fillcolor=CREAM_RGB)
    _assert_symmetric((fa, ba, fb, bb), False)


def test_opposing_45_deg_skew_with_wb_jpeg_blur_and_travel_stretch_stays_false():
    side_a, side_b = _checklist_face("111"), _checklist_face("999")
    fa = _apply_wb(side_a, (1.08, 1.0, 0.92), (6, 0, -6)).rotate(4.5, fillcolor=CREAM_RGB)
    ba = _apply_wb(side_b, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.5, fillcolor=CREAM_RGB)
    fb = _jpeg_roundtrip(_apply_wb(side_a, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.5, fillcolor=CREAM_RGB))
    bb = _jpeg_roundtrip(
        _apply_wb(side_b, (1.08, 1.0, 0.92), (6, 0, -6))
        .rotate(4.5, fillcolor=CREAM_RGB)
        .filter(ImageFilter.GaussianBlur(1.2))
    )
    _assert_symmetric((fa, ba, fb, bb), False)

    fa_s = _inner_vertical_stretch(side_a, 1.03).rotate(4.5, fillcolor=CREAM_RGB)
    ba_s = _inner_vertical_stretch(side_b, 0.97).rotate(-4.5, fillcolor=CREAM_RGB)
    fb_s = _inner_vertical_stretch(side_a, 0.97).rotate(-4.5, fillcolor=CREAM_RGB)
    bb_s = _inner_vertical_stretch(side_b, 1.03).rotate(4.5, fillcolor=CREAM_RGB)
    _assert_symmetric((fa_s, ba_s, fb_s, bb_s), False)


def test_opposing_45_deg_skew_end_to_end_allows_link(tmp_path):
    side_a, side_b = _checklist_face("111"), _checklist_face("999")
    lib, _ = _write_photo_pair(
        tmp_path,
        (side_a.rotate(4.5, fillcolor=CREAM_RGB), side_b.rotate(-4.5, fillcolor=CREAM_RGB)),
        (side_a.rotate(-4.5, fillcolor=CREAM_RGB), side_b.rotate(4.5, fillcolor=CREAM_RGB)),
        code="1981-TOPPS-99-CHECKLIST",
        player="CHECKLIST",
    )
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert not panel.get("unaligned"), f"False unaligned hold on genuine +-4.5 deg pair: {panel}"
        result = rescan_center.resolve(
            api,
            dict(
                card_id="c2",
                target_id="c1",
                decision="link",
                code="1981-TOPPS-99-CHECKLIST",
                stamp="2026-01-02",
                target_stamp="2026-01-01",
            ),
        )
        assert result["linked"] is True


def test_swapped_pairs_under_opposing_and_same_side_45_deg_skew_still_rejected():
    front = _full_height_card(1, warm=True, size=(750, 1050))
    back = _full_height_card(2, warm=False, size=(750, 1050))
    # Opposing skew on swapped pair (0 deg relative on cross, 9 deg relative on straight).
    _assert_symmetric(
        (
            front.rotate(4.5, fillcolor=CREAM_RGB),
            back.rotate(-4.5, fillcolor=CREAM_RGB),
            back.rotate(-4.5, fillcolor=CREAM_RGB),
            front.rotate(4.5, fillcolor=CREAM_RGB),
        ),
        True,
    )
    # Same-side skew on swapped pair (9 deg relative on cross, 0 deg relative on straight).
    _assert_symmetric(
        (
            front.rotate(4.5, fillcolor=CREAM_RGB),
            back.rotate(-4.5, fillcolor=CREAM_RGB),
            back.rotate(4.5, fillcolor=CREAM_RGB),
            front.rotate(-4.5, fillcolor=CREAM_RGB),
        ),
        True,
    )


def test_polar_skew_bounds_remain_strict():
    cx, cy = 48.0, 67.0

    def rot(deg: float, scale_y: float = 1.0) -> np.ndarray:
        rad = math.radians(deg)
        lin = np.array([[math.cos(rad), -math.sin(rad)], [math.sin(rad), math.cos(rad)]]) @ np.diag([1.0, scale_y])
        t = np.array([cx, cy]) - lin @ np.array([cx, cy])
        return np.hstack([lin, t[:, None]]).astype(np.float32)

    assert cs._valid_skew_affine(rot(14.9), 0, 0, cx, cy)
    assert cs._valid_skew_affine(rot(12.0, 1.06), 0, 0, cx, cy)
    assert not cs._valid_skew_affine(rot(15.5), 0, 0, cx, cy)
    assert not cs._valid_skew_affine(rot(10.0, 1.11), 0, 0, cx, cy)
    assert not cs._valid_skew_affine(rot(10.0, 0.89), 0, 0, cx, cy)
    # Reflection must never be accepted.
    reflect = np.array([[-1.0, 0.0, 2.0 * cx], [0.0, 1.0, 0.0]], dtype=np.float32)
    assert not cs._valid_skew_affine(reflect, 0, 0, cx, cy)


# --- 2. Pastel low-contrast & sparse-ink swapped detection vs shading/streak/noise controls ---


@pytest.mark.parametrize("delta", [15, 18])
def test_pastel_swapped_rejected_end_to_end_and_genuine_allowed(tmp_path, delta):
    pf, pb = _pastel_pair(delta)
    # Confirm raw Lab RMS stays below MIN_RMS_LAB on at least one face (the exact boundary condition).
    prep_f = cs._prepare(pf)
    assert prep_f is not None and cs._rms_lab(prep_f[0].reshape(-1, 3)) < cs.MIN_RMS_LAB

    _assert_symmetric((pf, pb, pb, pf), True)
    _assert_symmetric((pf, pb, pf, pb), False)

    # Swapped end-to-end: alignment blocks link, measured_row & grading holds flag alignment, separate flags pair.
    lib_swap, rows_swap = _write_photo_pair(tmp_path / "swap", (pf, pb), (pb, pf))
    with closing(app.CardApp(lib_swap, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert panel.get("unaligned") == ["front", "back"]
        before = read_catalogue(lib_swap)[1]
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
        assert read_catalogue(lib_swap)[1] == before

        measured = app_cards.measured_row(lib_swap, rows_swap[0], (rows_swap[1],))
        assert measured.get(scan_backing.COLUMN) == "alignment"
        linked = [
            rows_swap[0].copy(),
            rows_swap[1] | {"duplicate": duplicates.RESCAN, "same_as": "c1", "second_look": ""},
        ]
        assert evidence_checks.holds(lib_swap, linked, grading=True).get("c1") == "alignment"

        sep = rescan_center.resolve(api, dict(card_id="c2", stamp="2026-01-02", decision="separate"))
        assert sep.get("check_pair") is True

    # Genuine end-to-end: link succeeds cleanly.
    lib_ok, _ = _write_photo_pair(tmp_path / "genuine", (pf, pb), (pf, pb))
    with closing(app.CardApp(lib_ok, "", "")) as api:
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


def test_pastel_variants_color_only_degraded_sparse_ink_and_mixed_contrast():
    # Degraded swapped pastel (delta=15, 180 deg turn, slight WB tint, JPEG, 2 deg skew).
    pf, pb = _pastel_pair(15)
    fb_deg = _jpeg_roundtrip(
        _apply_wb(pb, (0.96, 1.0, 1.04), (-3, 0, 3))
        .rotate(2.0, fillcolor=(226, 232, 238))
        .transpose(Image.Transpose.ROTATE_180)
    )
    bb_deg = _jpeg_roundtrip(
        _apply_wb(pf, (1.04, 1.0, 0.96), (3, 0, -3))
        .rotate(-2.0, fillcolor=(236, 232, 220))
        .transpose(Image.Transpose.ROTATE_180)
    )
    _assert_symmetric((pf, pb, fb_deg, bb_deg), True)
    _assert_symmetric((pf, pb, bb_deg, fb_deg), False)

    # Identical pastel geometry differing only in warm vs cool pastel tint (both < 3.0 raw Lab RMS).
    pco_f = np.full((1050, 750, 3), (236, 232, 220), dtype=np.uint8)
    pco_b = np.full((1050, 750, 3), (226, 232, 238), dtype=np.uint8)
    for arr, col in ((pco_f, (236, 218, 206)), (pco_b, (212, 225, 238))):
        cv2.rectangle(arr, (90, 90), (660, 260), col, -1)
        cv2.circle(arr, (280, 520), 140, col, -1)
        cv2.rectangle(arr, (420, 700), (650, 920), col, -1)
    f_col, b_col = Image.fromarray(pco_f), Image.fromarray(pco_b)
    _assert_symmetric((f_col, b_col, b_col, f_col), True)
    _assert_symmetric((f_col, b_col, f_col, b_col), False)

    # Sparse dark text on cream paper (global raw RMS < 3.0, high 2D detail).
    si_f = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    si_b = np.full((1050, 750, 3), CREAM_RGB, dtype=np.uint8)
    cv2.putText(si_f, "TOPPS #12", (180, 320), cv2.FONT_HERSHEY_DUPLEX, 1.5, (140, 120, 110), 4)
    cv2.putText(si_b, "STATS 1981", (160, 720), cv2.FONT_HERSHEY_DUPLEX, 1.5, (110, 125, 145), 4)
    si_fi, si_bi = Image.fromarray(si_f), Image.fromarray(si_b)
    _assert_symmetric((si_fi, si_bi, si_bi, si_fi), True)

    # Mixed-contrast real card: vibrant color front + pastel low-contrast back.
    vibrant = _full_height_card(1, warm=True, size=(750, 1050))
    _assert_symmetric((vibrant, pb, pb, vibrant), True)
    _assert_symmetric((vibrant, pb, vibrant, pb), False)


def test_low_contrast_shading_streaks_noise_and_genuine_degraded_pastel_controls_abstain():
    # Genuine near-identical pastel under opposing +-12 RGB lamp shading and highlight-clipping WB + skew.
    for delta in (12, 18):
        nf, nb = _near_identical_pastel_pair(delta)
        _assert_symmetric(
            (
                _add_lamp_gradient(nf, 12),
                _add_lamp_gradient(nb, -12),
                _add_lamp_gradient(nf, -12),
                _add_lamp_gradient(nb, 12),
            ),
            False,
        )
        fa = _apply_wb(nf, (1.08, 1.0, 0.92), (6, 0, -6)).rotate(4.5, fillcolor=(255, 232, 196))
        ba = _apply_wb(nb, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.5, fillcolor=(211, 232, 244))
        fb = _jpeg_roundtrip(_apply_wb(nf, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.5, fillcolor=(211, 232, 244)))
        bb = _jpeg_roundtrip(
            _apply_wb(nb, (1.08, 1.0, 0.92), (6, 0, -6))
            .rotate(4.5, fillcolor=(255, 232, 196))
            .filter(ImageFilter.GaussianBlur(1.2))
        )
        _assert_symmetric((fa, ba, fb, bb), False)

    # Blank card with asymmetric lamp ramp vs vignette must abstain.
    blank = Image.new("RGB", (750, 1050), (240, 235, 222))
    grad = _add_lamp_gradient(blank, 15)
    vig = _add_vignette(blank, 18)
    _assert_symmetric((grad, vig, vig, grad), False)

    # 1D CIS scanner streaks (vertical and rotated 45 deg) must abstain.
    s1 = np.full((1050, 750, 3), (240, 235, 222), dtype=np.int16)
    s2 = np.full((1050, 750, 3), (240, 235, 222), dtype=np.int16)
    s1[:, 200:230] -= 20
    s2[:, 480:510] -= 20
    i1 = Image.fromarray(np.clip(s1, 0, 255).astype(np.uint8))
    i2 = Image.fromarray(np.clip(s2, 0, 255).astype(np.uint8))
    _assert_symmetric((i1, i2, i2, i1), False)
    _assert_symmetric(
        (
            i1.rotate(45, fillcolor=(240, 235, 222)),
            i2.rotate(45, fillcolor=(240, 235, 222)),
            i2.rotate(45, fillcolor=(240, 235, 222)),
            i1.rotate(45, fillcolor=(240, 235, 222)),
        ),
        False,
    )

    # Vibrant front paired with lamp-shaded blank back must abstain.
    vibrant = _full_height_card(1, warm=True, size=(750, 1050))
    _assert_symmetric((vibrant, grad, grad, vibrant), False)

    # Ultra-faint pastel below MIN_DETAIL_RMS_LAB (delta=8) and high-res crossed white noise must abstain.
    f8, b8 = _pastel_pair(8)
    _assert_symmetric((f8, b8, b8, f8), False)
    rng = np.random.default_rng(123)
    n1 = Image.fromarray(rng.integers(0, 256, (1050, 750, 3), dtype=np.uint8))
    n2 = Image.fromarray(rng.integers(0, 256, (1050, 750, 3), dtype=np.uint8))
    _assert_symmetric((n1, n2, n2.copy(), n1.copy()), False)


# --- 3. Severely clipped past-square aspect ratios & overlap limits ---


@pytest.mark.parametrize(
    "kept_h,expected_swapped",
    [(1400, True), (1320, True), (1300, True), (1200, True), (1150, True), (1100, False), (1000, False)],
)
def test_past_square_clipped_aspect_ratios_and_overlap_boundary(kept_h, expected_swapped):
    front = _full_height_card(1, warm=True)
    back = _full_height_card(2, warm=False)
    fc = front.crop((0, 2100 - kept_h, 1500, 2100))
    bc = back.crop((0, 2100 - kept_h, 1500, 2100))
    if kept_h == 1300:
        _assert_symmetric((front, back, bc, fc), expected_swapped)
        _assert_symmetric((front, back, fc, bc), False)
    else:
        assert crossed_sides(front, back, bc, fc) is expected_swapped
        assert crossed_sides(front, back, fc, bc) is False


def test_past_square_mixed_dpi_landscape_nonstandard_pastel_and_skewed_controls():
    front = _full_height_card(1, warm=True)
    back = _full_height_card(2, warm=False)

    # Mixed 300-vs-600 dpi + native landscape + 180 deg turn + past-square clipped (59.5% visible).
    f_land = front.resize((750, 1050), Image.Resampling.LANCZOS).transpose(Image.Transpose.ROTATE_90)
    b_land = back.resize((750, 1050), Image.Resampling.LANCZOS).transpose(Image.Transpose.ROTATE_270)
    fc_1250 = front.crop((0, 2100 - 1250, 1500, 2100)).transpose(Image.Transpose.ROTATE_180)
    bc_1250 = back.crop((0, 2100 - 1250, 1500, 2100)).transpose(Image.Transpose.ROTATE_180)
    _assert_symmetric((f_land, b_land, bc_1250, fc_1250), True)
    _assert_symmetric((f_land, b_land, fc_1250, bc_1250), False)

    # Non-standard aspect ratio (1948 Bowman 2.0625 x 2.5 -> 620x750) clipped to 60% height.
    bow_f = front.resize((620, 750), Image.Resampling.LANCZOS)
    bow_b = back.resize((620, 750), Image.Resampling.LANCZOS)
    bow_fc = bow_f.crop((0, 300, 620, 750))
    bow_bc = bow_b.crop((0, 300, 620, 750))
    _assert_symmetric((bow_f, bow_b, bow_bc, bow_fc), True)
    _assert_symmetric((bow_f, bow_b, bow_fc, bow_bc), False)

    # Combined pastel low-contrast + past-square clipped (61.9% height).
    pf, pb = _pastel_pair(18)
    pfc = pf.crop((0, 1050 - 650, 750, 1050))
    pbc = pb.crop((0, 1050 - 650, 750, 1050))
    _assert_symmetric((pf, pb, pbc, pfc), True)
    _assert_symmetric((pf, pb, pfc, pbc), False)

    # Genuine near-identical checklist clipped past square with opposing +-4.5 deg skew stays False.
    side_a, side_b = _checklist_face("111"), _checklist_face("999")
    fa_chk = side_a.rotate(4.5, fillcolor=CREAM_RGB)
    ba_chk = side_b.rotate(-4.5, fillcolor=CREAM_RGB)
    fb_chk = side_a.crop((0, 1050 - 650, 750, 1050)).rotate(-4.5, fillcolor=CREAM_RGB)
    bb_chk = side_b.crop((0, 1050 - 650, 750, 1050)).rotate(4.5, fillcolor=CREAM_RGB)
    _assert_symmetric((fa_chk, ba_chk, fb_chk, bb_chk), False)


def test_dual_past_square_different_heights_end_to_end_and_opposite_edge_abstain(tmp_path):
    front = _full_height_card(1, warm=True, size=(750, 1050))
    back = _full_height_card(2, warm=False, size=(750, 1050))
    # Both passes clipped past square along the same edge to different remaining heights (69% vs 55%).
    fa_hi, ba_hi = front.crop((0, 1050 - 725, 750, 1050)), back.crop((0, 1050 - 725, 750, 1050))
    fb_lo, bb_lo = front.crop((0, 1050 - 575, 750, 1050)), back.crop((0, 1050 - 575, 750, 1050))
    _assert_symmetric((fa_hi, ba_hi, bb_lo, fb_lo), True)
    _assert_symmetric((fa_hi, ba_hi, fb_lo, bb_lo), False)

    # Opposite-edge dual past-square (top 65% vs bottom 65% -> <45% interior overlap) must abstain.
    fa_top, ba_top = front.crop((0, 0, 750, 682)), back.crop((0, 0, 750, 682))
    fb_bot, bb_bot = front.crop((0, 1050 - 682, 750, 1050)), back.crop((0, 1050 - 682, 750, 1050))
    _assert_symmetric((fa_top, ba_top, bb_bot, fb_bot), False)

    # End-to-end rescan_center rejects swapped dual past-square pair when both have landscape aspect.
    lib, _ = _write_photo_pair(tmp_path, (fa_hi, ba_hi), (bb_lo, fb_lo))
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert panel.get("unaligned")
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
