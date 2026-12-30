"""Tests for asymmetric past-square clipping and uniform tight-crop crossed-sides detection (F61 #6)."""

from __future__ import annotations

import io
from contextlib import closing
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageFilter, ImageOps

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
        pytest.fail("Unexpected scanner hardware access during offline crossed-sides test")

    for name in (
        "scanner_installed",
        "list_scanners",
        "find_scanner",
        "inspect_scanner",
        "scan_pages",
        "scan_into_library",
    ):
        monkeypatch.setattr(capture, name, forbidden)


def _vibrant_card(seed: int, *, warm: bool, size: tuple[int, int] = (750, 1050)) -> Image.Image:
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


def _distinct_card(seed: int, *, green: bool, size: tuple[int, int] = (750, 1050)) -> Image.Image:
    w, h = size
    sx, sy = w / 750.0, h / 1050.0
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), (235, 240, 232) if green else (238, 232, 242), dtype=np.uint8)
    img = np.clip(img.astype(np.int16) + rng.integers(-2, 3, img.shape), 0, 255).astype(np.uint8)
    pal = ((58, 146, 86), (92, 168, 104), (42, 110, 68)) if green else ((132, 74, 162), (168, 96, 178), (94, 52, 128))

    def pt(x: int, y: int) -> tuple[int, int]:
        return round(x * sx), round(y * sy)

    cv2.rectangle(img, pt(65, 65), pt(685, 985), pal[0], max(4, round(12 * sx)))
    cv2.fillPoly(img, [np.array([pt(375, 140), pt(620, 420), pt(130, 420)], dtype=np.int32)], pal[1])
    cv2.rectangle(img, pt(110, 490), pt(340, 880), pal[2], -1)
    cv2.circle(img, pt(520, 720), round(120 * sx), pal[0], -1)
    return Image.fromarray(img)


def _soft_pastel_pair() -> tuple[Image.Image, Image.Image]:
    """Low-contrast warm/cool pastel pair (matching F61 #6 geometry)."""
    h, w = 1050, 750
    f = np.full((h, w, 3), (234, 232, 224), dtype=np.uint8)
    b = np.full((h, w, 3), (226, 232, 238), dtype=np.uint8)
    for arr, col in ((f, (248, 222, 210)), (b, (210, 236, 248))):
        cv2.rectangle(arr, (80, 90), (670, 260), col, -1)
        cv2.circle(arr, (270, 520), 150, col, -1)
        cv2.rectangle(arr, (410, 700), (660, 930), col, -1)
    cv2.rectangle(f, (440, 320), (650, 560), (248, 220, 206), -1)
    cv2.rectangle(b, (90, 680), (310, 910), (206, 236, 248), -1)
    return Image.fromarray(f), Image.fromarray(b)


def _sub_rms_pastel_pair(delta: int = 18) -> tuple[Image.Image, Image.Image]:
    """Pastel front/back staying below MIN_RMS_LAB on raw Lab to exercise high-pass fallback."""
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


def _tight_crop(image: Image.Image, pct: float) -> Image.Image:
    w, h = image.size
    dx, dy = round(w * pct), round(h * pct)
    return image.crop((dx, dy, w - dx, h - dy))


def _keep_bottom(image: Image.Image, kept_h: int) -> Image.Image:
    w, h = image.size
    return image.crop((0, h - kept_h, w, h))


def _apply_wb(
    image: Image.Image,
    gains: tuple[float, float, float],
    bias: tuple[int, int, int] = (0, 0, 0),
) -> Image.Image:
    arr = np.asarray(image, dtype=np.float32) * np.array(gains, dtype=np.float32) + np.array(bias, dtype=np.float32)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _jpeg_roundtrip(image: Image.Image, quality: int = 80) -> Image.Image:
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=quality)
    buf.seek(0)
    with Image.open(buf) as decoded:
        return decoded.convert("RGB")


def _assert_symmetric(quad: tuple[Image.Image, Image.Image, Image.Image, Image.Image], expected: bool) -> None:
    fa, ba, fb, bb = quad
    assert crossed_sides(fa, ba, fb, bb) is expected
    assert crossed_sides(fb, bb, fa, ba) is expected
    assert crossed_sides(ba, fa, bb, fb) is expected


def _equal_luma_faces():
    # Distinct coloured layouts with very little useful contrast in greyscale.
    front = np.full((1050, 750, 3), 228, dtype=np.uint8)
    back = front.copy()
    warm, cool = (255, 217, 214), (206, 233, 255)
    for face, ink in ((front, warm), (back, cool)):
        cv2.rectangle(face, (60, 60), (690, 990), ink, 16)
    cv2.rectangle(front, (90, 95), (660, 210), (205, 238, 234), -1)
    cv2.rectangle(back, (90, 810), (660, 945), (242, 225, 200), -1)
    for y in range(260, 880, 60):
        cv2.rectangle(front, (100, y), (360 if y % 120 else 640, y + 26), warm, -1)
    for x in range(110, 640, 75):
        cv2.rectangle(back, (x, 140), (x + 32, 740), cool, -1)
    cv2.circle(front, (520, 520), 110, (205, 238, 234), -1)
    cv2.circle(back, (240, 420), 100, (242, 225, 200), -1)
    return Image.fromarray(front), Image.fromarray(back)


@pytest.mark.parametrize("surround", [False, True])
def test_asymmetric_transport_and_whole_pass_scale_are_independent(tmp_path, surround):
    front, back = _equal_luma_faces()
    a = tuple(ImageOps.expand(f, (60, 84, 60, 84), (228,) * 3) if surround else _tight_crop(f, .08)
              for f in (front, back))
    swapped = (_keep_bottom(back, 640), _keep_bottom(front, 780))
    same = (_keep_bottom(front, 640), _keep_bottom(back, 780))
    _assert_symmetric((*a, *swapped), True)
    _assert_symmetric((*a, *same), False)
    _assert_full_link_refusal(tmp_path / "crossed", a, swapped)
    _assert_link_allowed(tmp_path / "straight", a, same)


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


def _assert_full_link_refusal(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    lib, rows = _write_photo_pair(tmp_path, pass_a, pass_b)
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

        measured = app_cards.measured_row(lib, rows[0], (rows[1],))
        assert measured.get(scan_backing.COLUMN) == "alignment"

        linked = [
            rows[0].copy(),
            rows[1] | {"duplicate": duplicates.RESCAN, "same_as": "c1", "second_look": ""},
        ]
        assert evidence_checks.holds(lib, linked, grading=True).get("c1") == "alignment"

        separated = rescan_center.resolve(api, dict(card_id="c2", stamp="2026-01-02", decision="separate"))
        assert separated.get("check_pair") is True


def _assert_link_allowed(
    tmp_path: Path,
    pass_a: tuple[Image.Image, Image.Image],
    pass_b: tuple[Image.Image, Image.Image],
) -> None:
    lib, _ = _write_photo_pair(tmp_path, pass_a, pass_b)
    with closing(app.CardApp(lib, "", "")) as api:
        panel = rescan_center.alignment(api, "c2", "c1")
        assert not panel.get("unaligned"), f"Unexpected unaligned hold on genuine control: {panel}"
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


# --- 1. Asymmetric past-square clipping (portrait, landscape, pastel, vibrant, multi-face) ---


@pytest.mark.parametrize("other_h", [780, 1050])
def test_asymmetric_past_square_pastel_and_vibrant_swapped_and_same_side(other_h):
    for front, back in (_soft_pastel_pair(), (_vibrant_card(1, warm=True), _vibrant_card(2, warm=False))):
        fb_ps = _keep_bottom(back, 640)
        bb_other = _keep_bottom(front, other_h)
        _assert_symmetric((front, back, fb_ps, bb_other), True)
        _assert_symmetric((front, back, _keep_bottom(front, 640), _keep_bottom(back, other_h)), False)

        # Reversed asymmetry: front_b less clipped/intact, back_b past square.
        _assert_symmetric((front, back, _keep_bottom(back, other_h), _keep_bottom(front, 640)), True)
        _assert_symmetric((front, back, _keep_bottom(front, other_h), _keep_bottom(back, 640)), False)


def test_asymmetric_past_square_sub_rms_pastel_and_mixed_contrast():
    pf, pb = _sub_rms_pastel_pair(18)
    prep_f = cs._prepare(pf)
    assert prep_f is not None and cs._rms_lab(prep_f[0].reshape(-1, 3)) < cs.MIN_RMS_LAB

    # Sub-MIN_RMS_LAB pastel with one face past square and the other portrait or intact.
    _assert_symmetric((pf, pb, _keep_bottom(pb, 640), _keep_bottom(pf, 780)), True)
    _assert_symmetric((pf, pb, _keep_bottom(pb, 640), pf), True)
    _assert_symmetric((pf, pb, _keep_bottom(pf, 640), _keep_bottom(pb, 780)), False)

    # Mixed contrast: vibrant front + sub-RMS pastel back with asymmetric past-square clipping.
    vf = _vibrant_card(1, warm=True)
    _assert_symmetric((vf, pb, _keep_bottom(pb, 640), _keep_bottom(vf, 780)), True)
    _assert_symmetric((vf, pb, _keep_bottom(vf, 640), _keep_bottom(pb, 780)), False)


def test_asymmetric_past_square_landscape_mixed_dpi_and_multi_face():
    front = _vibrant_card(1, warm=True, size=(1500, 2100))
    back = _vibrant_card(2, warm=False, size=(1500, 2100))

    # Pass A native landscape at 600 dpi; Pass B 300 dpi, rotated 90/180, one face past square (640x750 on disk).
    fa_land = front.transpose(Image.Transpose.ROTATE_90)
    ba_land = back.transpose(Image.Transpose.ROTATE_270)
    f300 = front.resize((750, 1050), Image.Resampling.LANCZOS)
    b300 = back.resize((750, 1050), Image.Resampling.LANCZOS)
    fb_land_ps = _keep_bottom(b300, 640).transpose(Image.Transpose.ROTATE_90)
    bb_land_port = _keep_bottom(f300, 780).transpose(Image.Transpose.ROTATE_270)
    _assert_symmetric((fa_land, ba_land, fb_land_ps, bb_land_port), True)
    _assert_symmetric(
        (
            fa_land,
            ba_land,
            _keep_bottom(f300, 640).transpose(Image.Transpose.ROTATE_90),
            _keep_bottom(b300, 780).transpose(Image.Transpose.ROTATE_270),
        ),
        False,
    )

    # Same duplex sensor clipped past square on both passes (1010 split) vs 3-of-4 faces past square.
    _assert_symmetric((_keep_bottom(f300, 640), b300, _keep_bottom(b300, 640), f300), True)
    _assert_symmetric((_keep_bottom(f300, 640), b300, _keep_bottom(f300, 640), b300), False)
    _assert_symmetric(
        (_keep_bottom(f300, 700), _keep_bottom(b300, 660), _keep_bottom(b300, 580), _keep_bottom(f300, 820)),
        True,
    )
    _assert_symmetric(
        (_keep_bottom(f300, 700), _keep_bottom(b300, 660), _keep_bottom(f300, 580), _keep_bottom(b300, 820)),
        False,
    )

    # Symmetric past-square control and opposite-edge insufficient-overlap abstention.
    _assert_symmetric((f300, b300, _keep_bottom(b300, 640), _keep_bottom(f300, 640)), True)
    fa_top = f300.crop((0, 0, 750, 660))
    ba_top = b300.crop((0, 0, 750, 660))
    fb_bot = _keep_bottom(b300, 660)
    bb_bot = _keep_bottom(f300, 780)
    _assert_symmetric((fa_top, ba_top, fb_bot, bb_bot), False)


# --- 2. Uniform tight crops, single-face tight crops, loose surrounds, and overlap limits ---


@pytest.mark.parametrize(
    "pct,expected",
    [(0.04, True), (0.05, True), (0.06, True), (0.08, True), (0.10, True), (0.18, False)],
)
def test_uniform_tight_crop_sweep_and_overlap_abstention(pct, expected):
    front = _vibrant_card(1, warm=True)
    back = _vibrant_card(2, warm=False)
    fb_t, bb_t = _tight_crop(back, pct), _tight_crop(front, pct)
    if pct in (0.05, 0.10, 0.18):
        _assert_symmetric((front, back, fb_t, bb_t), expected)
        _assert_symmetric((front, back, bb_t, fb_t), False)
    else:
        assert crossed_sides(front, back, fb_t, bb_t) is expected
        assert crossed_sides(front, back, bb_t, fb_t) is False


def test_tight_crop_pastel_landscape_asymmetric_surround_and_degraded():
    # Sub-RMS pastel with 5% and 8% uniform tight crop.
    pf, pb = _sub_rms_pastel_pair(18)
    for pct in (0.05, 0.08):
        _assert_symmetric((pf, pb, _tight_crop(pb, pct), _tight_crop(pf, pct)), True)
        _assert_symmetric((pf, pb, _tight_crop(pf, pct), _tight_crop(pb, pct)), False)

    # Native landscape + mixed 300/600 dpi + 180 deg turn + 5% tight crop + 3 deg skew + WB + JPEG.
    vf600 = _vibrant_card(1, warm=True, size=(1500, 2100))
    vb600 = _vibrant_card(2, warm=False, size=(1500, 2100))
    fa_land = vf600.transpose(Image.Transpose.ROTATE_90)
    ba_land = vb600.transpose(Image.Transpose.ROTATE_270)
    vf300 = vf600.resize((750, 1050), Image.Resampling.LANCZOS)
    vb300 = vb600.resize((750, 1050), Image.Resampling.LANCZOS)
    fb_deg = _jpeg_roundtrip(
        _apply_wb(_tight_crop(vb300, 0.05), (0.95, 1.0, 1.05), (-4, 0, 4))
        .rotate(3.0, fillcolor=CREAM_RGB)
        .transpose(Image.Transpose.ROTATE_90)
    )
    bb_deg = _jpeg_roundtrip(
        _apply_wb(_tight_crop(vf300, 0.05), (1.05, 1.0, 0.95), (4, 0, -4))
        .rotate(-3.0, fillcolor=CREAM_RGB)
        .transpose(Image.Transpose.ROTATE_270)
    )
    _assert_symmetric((fa_land, ba_land, fb_deg, bb_deg), True)
    _assert_symmetric((fa_land, ba_land, bb_deg, fb_deg), False)

    # Single-face tight crop (5% on one face, intact on the other) and combined past-square + 5% tight crop.
    _assert_symmetric((vf300, vb300, _tight_crop(vb300, 0.05), vf300), True)
    _assert_symmetric((vf300, vb300, _tight_crop(vf300, 0.05), vb300), False)
    _assert_symmetric((vf300, vb300, _keep_bottom(vb300, 640), _tight_crop(vf300, 0.05)), True)
    _assert_symmetric((vf300, vb300, _keep_bottom(vf300, 640), _tight_crop(vb300, 0.05)), False)

    # Loose surround (+6% neutral border on Pass A vs intact Pass B).
    fa_loose = ImageOps.expand(vf300, border=(45, 63, 45, 63), fill=(198, 207, 215))
    ba_loose = ImageOps.expand(vb300, border=(45, 63, 45, 63), fill=(198, 207, 215))
    _assert_symmetric((fa_loose, ba_loose, vb300, vf300), True)
    _assert_symmetric((fa_loose, ba_loose, vf300, vb300), False)

    # Off-center non-uniform tight crop (8% left, 2% right, 6% top, 4% bottom) + non-RGB/non-mutation check.
    fb_off = vb300.crop((60, 63, 750 - 15, 1050 - 42)).convert("RGBA")
    bb_off = vf300.crop((60, 63, 750 - 15, 1050 - 42)).convert("RGBA")
    snap = (fb_off.tobytes(), bb_off.tobytes())
    _assert_symmetric((vf300, vb300, fb_off, bb_off), True)
    assert fb_off.mode == "RGBA" and (fb_off.tobytes(), bb_off.tobytes()) == snap


# --- 3. End-to-end link refusals and genuine link approvals ---


def test_end_to_end_link_refusals_and_genuine_approvals(tmp_path):
    # F61 #6 asymmetric past-square pastel: swapped refused end-to-end, genuine allowed.
    fi, bi = _soft_pastel_pair()
    _assert_full_link_refusal(tmp_path / "asym_pastel_780", (fi, bi), (_keep_bottom(bi, 640), _keep_bottom(fi, 780)))
    _assert_full_link_refusal(tmp_path / "asym_pastel_intact", (fi, bi), (_keep_bottom(bi, 640), fi))
    _assert_link_allowed(tmp_path / "asym_pastel_genuine", (fi, bi), (_keep_bottom(fi, 640), _keep_bottom(bi, 780)))

    # Native landscape asymmetric past-square pastel: swapped refused end-to-end.
    _assert_full_link_refusal(
        tmp_path / "asym_landscape",
        (fi.transpose(Image.Transpose.ROTATE_90), bi.transpose(Image.Transpose.ROTATE_270)),
        (
            _keep_bottom(bi, 640).transpose(Image.Transpose.ROTATE_90),
            _keep_bottom(fi, 780).transpose(Image.Transpose.ROTATE_270),
        ),
    )

    # F61 #6 5% uniform tight crop (vibrant + sub-RMS pastel + landscape): swapped refused, genuine allowed.
    vf, vb = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    _assert_full_link_refusal(tmp_path / "tight5_vibrant", (vf, vb), (_tight_crop(vb, 0.05), _tight_crop(vf, 0.05)))
    _assert_link_allowed(tmp_path / "tight5_vibrant_ok", (vf, vb), (_tight_crop(vf, 0.05), _tight_crop(vb, 0.05)))
    _assert_full_link_refusal(
        tmp_path / "tight5_landscape",
        (vf.transpose(Image.Transpose.ROTATE_90), vb.transpose(Image.Transpose.ROTATE_270)),
        (
            _tight_crop(vb, 0.05).transpose(Image.Transpose.ROTATE_90),
            _tight_crop(vf, 0.05).transpose(Image.Transpose.ROTATE_270),
        ),
    )

    pf, pb = _sub_rms_pastel_pair(18)
    _assert_full_link_refusal(tmp_path / "tight5_pastel", (pf, pb), (_tight_crop(pb, 0.05), _tight_crop(pf, 0.05)))
    _assert_link_allowed(tmp_path / "tight5_pastel_ok", (pf, pb), (_tight_crop(pf, 0.05), _tight_crop(pb, 0.05)))


# --- 4. Same-side near-identical checklists, different cards, abstention guards, and threshold invariants ---


def test_near_identical_checklist_genuine_controls_stay_false():
    side_a, side_b = _checklist_face("111"), _checklist_face("999")

    # Asymmetric past-square with opposing +-4.5 deg skew.
    for other_h in (780, 1050):
        fa = side_a.rotate(4.5, fillcolor=CREAM_RGB)
        ba = side_b.rotate(-4.5, fillcolor=CREAM_RGB)
        fb = _keep_bottom(side_a, 640).rotate(-4.5, fillcolor=CREAM_RGB)
        bb = _keep_bottom(side_b, other_h).rotate(4.5, fillcolor=CREAM_RGB)
        _assert_symmetric((fa, ba, fb, bb), False)

    # Uniform 5%, 8%, 10% tight crop with opposing +-4.5 deg skew, WB drift, JPEG, and blur.
    for pct in (0.05, 0.08, 0.10):
        fa = _apply_wb(side_a, (1.08, 1.0, 0.92), (6, 0, -6)).rotate(4.5, fillcolor=CREAM_RGB)
        ba = _apply_wb(side_b, (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.5, fillcolor=CREAM_RGB)
        fb = _jpeg_roundtrip(
            _apply_wb(_tight_crop(side_a, pct), (0.92, 1.0, 1.08), (-6, 0, 6)).rotate(-4.5, fillcolor=CREAM_RGB)
        )
        bb = _jpeg_roundtrip(
            _apply_wb(_tight_crop(side_b, pct), (1.08, 1.0, 0.92), (6, 0, -6))
            .rotate(4.5, fillcolor=CREAM_RGB)
            .filter(ImageFilter.GaussianBlur(1.2))
        )
        _assert_symmetric((fa, ba, fb, bb), False)


def test_different_cards_shared_back_partial_cross_and_abstention_controls():
    f1, b1 = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    f2, b2 = _distinct_card(3, green=True), _distinct_card(4, green=False)

    # Completely different cards under asymmetric past-square and 5%/8% tight crops (portrait & landscape).
    _assert_symmetric((f1, b1, _keep_bottom(f2, 640), _keep_bottom(b2, 780)), False)
    _assert_symmetric((f1, b1, _keep_bottom(b2, 640), _keep_bottom(f2, 1050)), False)
    _assert_symmetric((f1, b1, _tight_crop(f2, 0.05), _tight_crop(b2, 0.05)), False)
    _assert_symmetric((f1, b1, _tight_crop(b2, 0.08), _tight_crop(f2, 0.08)), False)
    _assert_symmetric(
        (
            f1.transpose(Image.Transpose.ROTATE_90),
            b1.transpose(Image.Transpose.ROTATE_270),
            _tight_crop(f2, 0.05).transpose(Image.Transpose.ROTATE_90),
            _tight_crop(b2, 0.05).transpose(Image.Transpose.ROTATE_270),
        ),
        False,
    )

    # Shared generic back with two different fronts under asymmetric past-square and 5% tight crop.
    _assert_symmetric((f1, b1, _keep_bottom(f2, 640), _keep_bottom(b1, 780)), False)
    _assert_symmetric((f1, b1, _tight_crop(f2, 0.05), _tight_crop(b1, 0.05)), False)

    # Partial cross (one cross matches, other is a third card) and identical 4-slot abstention.
    _assert_symmetric((f1, f2, _keep_bottom(b1, 640), _keep_bottom(f1, 780)), False)
    _assert_symmetric((f1, f2, _tight_crop(b1, 0.05), _tight_crop(f1, 0.05)), False)
    _assert_symmetric((f1, f1, _keep_bottom(f1, 640), _keep_bottom(f1, 780)), False)
    _assert_symmetric((f1, f1, _tight_crop(f1, 0.05), _tight_crop(f1, 0.05)), False)

    # Mirrored, ultra-faint pastel (delta=8), and 1D CIS streaks abstain under asymmetric clipping & tight crop.
    _assert_symmetric(
        (
            f1,
            b1,
            _keep_bottom(b1, 640).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
            _keep_bottom(f1, 780).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        ),
        False,
    )
    _assert_symmetric(
        (
            f1,
            b1,
            _tight_crop(b1, 0.05).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
            _tight_crop(f1, 0.05).transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        ),
        False,
    )
    f8, b8 = _sub_rms_pastel_pair(8)
    _assert_symmetric((f8, b8, _keep_bottom(b8, 640), _keep_bottom(f8, 780)), False)
    _assert_symmetric((f8, b8, _tight_crop(b8, 0.05), _tight_crop(f8, 0.05)), False)

    s1 = np.full((1050, 750, 3), (240, 235, 222), dtype=np.int16)
    s2 = np.full((1050, 750, 3), (240, 235, 222), dtype=np.int16)
    s1[:, 200:230] -= 20
    s2[:, 480:510] -= 20
    i1 = Image.fromarray(np.clip(s1, 0, 255).astype(np.uint8))
    i2 = Image.fromarray(np.clip(s2, 0, 255).astype(np.uint8))
    _assert_symmetric((i1, i2, _keep_bottom(i2, 640), _keep_bottom(i1, 780)), False)
    _assert_symmetric((i1, i2, _tight_crop(i2, 0.05), _tight_crop(i1, 0.05)), False)


def test_decision_thresholds_and_warp_bounds_unchanged():
    assert cs.MIN_CROSS_SCORE == 0.75
    assert cs.MIN_MARGIN == 0.10
    assert cs.MIN_OVERLAP_AREA == 0.45
    assert cs.MIN_OVERLAP_SIDE == 0.50
    assert cs.MIN_RMS_LAB == 3.0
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
