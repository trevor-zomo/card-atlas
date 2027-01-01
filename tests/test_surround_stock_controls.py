"""Targeted offline controls for surround detection vs genuine stock evidence (F70-245-1..4).

All tests are synthetic and offline, with scanner hardware, AI reader, and
remote grader interfaces explicitly stubbed.
"""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    condition,
    evidence_checks,
    grader,
    identify,
    prices,
    scan_backing,
    scans,
    surround,
)
from prior_seal import prior_seal
from synthetic_surround import scanner_surround
from test_nested_surround import (
    COOL_BACKING,
    SHADOW,
    WHITE_STOCK,
    _add_noise,
    _card_face,
    _encode_jpeg,
    _nested_card,
    _textured_photo,
)
from test_wide_scan_surround import page


@pytest.fixture(autouse=True)
def _stub_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Unexpected hardware or network call during offline surround tests")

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
    monkeypatch.setattr(grader, "_request_grade", forbidden)
    monkeypatch.setattr(grader, "fetch_health", forbidden)


def _soiled_bare_card(
    stock: tuple[int, int, int],
    delta: int | tuple[int, int, int],
    *,
    size: tuple[int, int] = (750, 1050),
    margins: tuple[int, int, int, int] = (45, 55, 70, 30),
    rim: int = 8,
) -> Image.Image:
    face = _card_face(stock, size=size, margins=margins, photo=True)
    arr = np.array(face, dtype=np.int16)
    shifts = (delta, delta, delta) if isinstance(delta, int) else delta
    for ch, shift in enumerate(shifts):
        arr[:rim, :, ch] -= shift
        arr[-rim:, :, ch] -= shift
        arr[:, :rim, ch] -= shift
        arr[:, -rim:, ch] -= shift
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _rounded_window_card(
    ink: tuple[int, int, int] = (10, 191, 240),
    *,
    scale: float = 1.0,
    ink_width: int = 9,
    single_black_rule: bool = False,
    worn: bool = False,
) -> Image.Image:
    w, h = round(750 * scale), round(1050 * scale)
    card = Image.new("RGB", (w, h), (249, 245, 232))
    draw = ImageDraw.Draw(card)
    x0, y0 = round(35 * scale), round(41 * scale)
    x1, y1 = round(706 * scale), round(1015 * scale)
    rad = round(58 * scale)
    if single_black_rule:
        r_w = round(4 * scale)
        draw.rounded_rectangle((x0, y0, x1, y1), radius=rad, fill=(15, 15, 15))
        draw.rounded_rectangle((x0 + r_w, y0 + r_w, x1 - r_w, y1 - r_w), radius=rad - r_w, fill=(51, 66, 81))
    else:
        for inset, fill in (
            (0, (13, 14, 16)),
            (round(3 * scale), ink),
            (round((3 + ink_width) * scale), (16, 16, 16)),
            (round((6 + ink_width) * scale), (51, 66, 81)),
        ):
            draw.rounded_rectangle(
                (x0 + inset, y0 + inset, x1 - inset, y1 - inset),
                radius=rad - inset,
                fill=fill,
            )
    draw.ellipse(
        (round(180 * scale), round(610 * scale), round(520 * scale), round(884 * scale)),
        fill=(209, 75, 44),
    )
    if worn:
        wr = round(14 * scale)
        for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            draw.ellipse((cx - wr, cy - wr, cx + wr, cy + wr), fill=COOL_BACKING)
    return card


def _graduated_window_scan(
    card: Image.Image,
    *,
    pad_x: int = 18,
    pad_top: int = 12,
    pad_bottom: int = 8,
    both_sides: bool = True,
    dark_top: bool = True,
) -> Image.Image:
    w, h = card.size
    im = Image.new("RGB", (w + 2 * pad_x, h + pad_top + pad_bottom), COOL_BACKING)
    denom = max(1, pad_x - 1)
    for col in range(pad_x):
        grey = 195 - round(54 * (col / denom) ** 1.6)
        xs = (col, im.width - 1 - col) if both_sides else (col,)
        for x in xs:
            im.paste((grey - 8, grey, grey + 5), (x, 0, x + 1, im.height))
    if dark_top and pad_top > 0:
        im.paste((42, 43, 45), (0, 0, im.width, pad_top))
    im.paste(card, (pad_x, pad_top))
    return im


# ============================================================================
# F70-245-1: Genuine edge-soiled / darkened bare paper preserved
# ============================================================================


@pytest.mark.parametrize("stock", [(235, 235, 235), (228, 228, 228), WHITE_STOCK])
@pytest.mark.parametrize("delta", [10, 16, 22, (10, 14, 22)])
@pytest.mark.parametrize("mode", ["flat", "noisy", "jpeg"])
def test_bare_white_edge_soiling_preserved(stock, delta, mode):
    im = _soiled_bare_card(stock, delta)
    if mode == "noisy":
        im = _add_noise(im, 2, 77)
    elif mode == "jpeg":
        im = _encode_jpeg(im, dpi=300)
    res = app_cards.measure_images([(im, None, False, 300)], 300)
    assert res.get(scan_backing.PRINT_CONFLICT) is None
    assert res.get("centering_worst") in ("70", "69", "71")


@pytest.mark.parametrize(
    "dpi, size, margins, rim",
    [
        (300, (750, 1050), (45, 55, 70, 30), 8),
        (600, (1500, 2100), (90, 110, 140, 60), 16),
        (300, (675, 938), (40, 50, 63, 27), 7),  # Mini card geometry
    ],
)
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_bare_white_edge_soiling_preserved_across_sizes_and_rotations(dpi, size, margins, rim, turn):
    im = scans.rotated_card(_soiled_bare_card((235, 235, 235), 16, size=size, margins=margins, rim=rim), turn)
    res = app_cards.measure_images([(im, None, False, dpi)], dpi)
    assert res.get(scan_backing.PRINT_CONFLICT) is None
    assert res.get("centering_worst") == "70"


def test_smooth_illumination_vignette_on_bare_white_paper_preserved():
    face = _card_face((235, 235, 235), margins=(45, 55, 70, 30), photo=True)
    arr = np.array(face, dtype=np.float32)
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    dist = np.minimum(np.minimum(xx, w - 1 - xx), np.minimum(yy, h - 1 - yy))
    arr -= (np.clip((40.0 - dist) / 40.0, 0.0, 1.0) * 18.0)[..., None]
    im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    res = app_cards.measure_images([(im, None, False, 300)], 300)
    assert res.get(scan_backing.PRINT_CONFLICT) is None
    assert res.get("centering_worst") == "70"


def test_soiled_bare_white_paper_does_not_retire_legacy_stock_frame_v10(tmp_path):
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    _soiled_bare_card((235, 235, 235), 16).save(tmp_path / "images/f.jpg", dpi=(300, 300), quality=95)
    clean_back = _add_noise(
        ImageOps.expand(_card_face(size=(750, 1050), margins=(50, 50, 50, 50), photo=True), 14, COOL_BACKING),
        1,
        91,
    )
    clean_back.save(tmp_path / "images/b.jpg", dpi=(300, 300), quality=95)
    row = dict(
        card_id="c1",
        batch="Box",
        dpi="300",
        status="ok",
        front_file="images/f.jpg",
        back_file="images/b.jpg",
        corners_seen="0",
        back_corners_seen="4",
        scan_grade="8",
        condition_grade="8",
        centering_worst="70",
        centering_top_bottom="70/30",
        centering_left_right="45/55",
        corner_wear="0.05",
        feed_edge_ceilings="[]",
    )
    row[scan_backing.MEASURE_MEDIA] = prior_seal(grader.measurement_source(tmp_path, row), row, row, "stock-frame-v10")
    app.write_catalogue(tmp_path, [], [row])
    holds = evidence_checks.holds(tmp_path, app.read_catalogue(tmp_path)[1], grading=True)
    assert holds.get("c1") != "front_frame_recheck"


# ============================================================================
# F70-245-2: Rounded photo-window resilience & mat-spoof controls
# ============================================================================


@pytest.mark.parametrize(
    "label, builder",
    [
        ("one_sided_shadow", lambda: _graduated_window_scan(_rounded_window_card(), both_sides=False, dark_top=False)),
        (
            "narrow_8px_grad",
            lambda: _graduated_window_scan(
                _rounded_window_card(), pad_x=8, pad_top=8, pad_bottom=8, dark_top=False
            ),
        ),
        ("navy_stripe", lambda: _graduated_window_scan(_rounded_window_card(ink=(35, 55, 85)))),
        ("forest_green_stripe", lambda: _graduated_window_scan(_rounded_window_card(ink=(30, 75, 45)))),
    ],
)
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_vintage_rounded_photo_window_variants_preserved_across_rotations_and_jpeg(label, builder, turn):
    rot = builder().rotate(turn, expand=True)
    for face in (rot, _encode_jpeg(rot, dpi=300)):
        res = app_cards.measure_images([(face, None, False, 300)], 300)
        assert res.get(scan_backing.PRINT_CONFLICT) is None, label
        assert res.get("corners_seen") == "4", label
        assert res.get("centering_worst") == "55", label


@pytest.mark.parametrize(
    "scale, dpi, ink",
    [
        (2.0, 600, (10, 191, 240)),
        (2.0, 600, (35, 55, 85)),
        (0.9, 300, (10, 191, 240)),
    ],
)
def test_vintage_rounded_photo_window_preserved_at_600dpi_and_mini_scale(scale, dpi, ink):
    im = _graduated_window_scan(
        _rounded_window_card(ink=ink, scale=scale),
        pad_x=round(18 * scale),
        pad_top=round(12 * scale),
        pad_bottom=round(8 * scale),
    )
    for face in (im, _encode_jpeg(im, dpi=dpi)):
        res = app_cards.measure_images([(face, None, False, dpi)], dpi)
        assert res.get(scan_backing.PRINT_CONFLICT) is None
        assert res.get("corners_seen") == "4"
        assert res.get("centering_worst") == "55"


@pytest.mark.parametrize("pad,width,blur", [(12, 15, 0), (36, 15, 0), (12, 12, 0.8), (36, 12, 1)])
def test_fleer_printed_rule_is_not_a_second_card_edge(pad, width, blur):
    # At 600 dpi the ink can fill the inner border probe. A softened black
    # rule can also register as a grey shadow at the edge of the picture.
    card = _rounded_window_card((240, 125, 10), scale=2, ink_width=width, worn=True)
    scan = _graduated_window_scan(card, pad_x=pad, pad_top=pad, pad_bottom=pad)
    if blur:
        scan = scan.filter(ImageFilter.GaussianBlur(blur))
    for face in (scan, _encode_jpeg(scan.rotate(90, expand=True), dpi=600)):
        result = app_cards.measure_images([(face, None, False, 600)], 600)
        assert not result.get(scan_backing.PRINT_CONFLICT)
        # A softened crossing can move by a pixel on either side.
        assert int(result["centering_worst"]) == pytest.approx(100 * 43 / 78, abs=1)
        assert result["corners_seen"] == "4"
        assert float(result["corner_wear"]) >= 0.8


def test_inner_band_needs_separate_scanner_shadow_and_matching_narrow_ink():
    card = _rounded_window_card(ink_width=15)
    broad = _rounded_window_card(ink_width=20)
    mismatched = card.copy()
    # Remove the dark rule *inside* the top stripe, leaving the ink band intact.
    mismatched.paste((220, 50, 50), (90, 59, 650, 80))
    for face in (
        ImageOps.expand(card, 18, COOL_BACKING),
        _graduated_window_scan(broad),
        _graduated_window_scan(mismatched),
    ):
        result = app_cards.measure_images([(face, None, False, 300)], 300)
        assert result.get(scan_backing.PRINT_CONFLICT) == "front"
        assert result["corners_seen"] == "0"


@pytest.mark.parametrize("clipped", [True, False])
@pytest.mark.parametrize("angle", [-1.5, 1.5])
def test_tilted_vintage_rounded_photo_window_preserved(clipped, angle):
    im = _graduated_window_scan(_rounded_window_card()).rotate(
        angle, resample=Image.Resampling.BICUBIC, fillcolor=COOL_BACKING
    )
    res = app_cards.measure_images([(im, None, clipped, 300)], 300)
    assert res.get(scan_backing.PRINT_CONFLICT) is None
    assert res.get("centering_worst") == "55"
    assert int(res.get("corners_seen") or "0") >= 1


def test_vintage_rounded_photo_window_preserves_wear_and_clipped_corners():
    # Worn corners remain measured accurately on one-sided, narrow, and muted-ink variants.
    for im in (
        _graduated_window_scan(_rounded_window_card(worn=True), both_sides=False, dark_top=False),
        _graduated_window_scan(_rounded_window_card(worn=True), pad_x=8, pad_top=8, pad_bottom=8, dark_top=False),
        _graduated_window_scan(_rounded_window_card(ink=(35, 55, 85), worn=True)),
    ):
        res = app_cards.measure_images([(im, None, False, 300)], 300)
        assert res.get(scan_backing.PRINT_CONFLICT) is None
        assert res.get("corners_seen") == "4"
        assert float(res["corner_wear"]) >= 0.8 and int(res["condition_grade"]) <= 5

    # Clipped scans keep unclipped visible corners (top-clipped and left-clipped).
    full = _graduated_window_scan(_rounded_window_card())
    top_clip = full.crop((0, 20, full.width, full.height))
    res_tc = app_cards.measure_images([(top_clip, None, True, 300)], 300)
    assert res_tc.get(scan_backing.PRINT_CONFLICT) is None and res_tc["corners_seen"] == "2"

    left_clip = full.crop((20, 0, full.width, full.height))
    res_lc = app_cards.measure_images([(left_clip, None, True, 300)], 300)
    assert res_lc.get(scan_backing.PRINT_CONFLICT) is None and int(res_lc["corners_seen"]) >= 1


def test_rounded_window_rejects_flat_step_midgrey_shadow_wide_border_and_ambiguous_cases():
    # 1. Single sharp step between two flat outer mats is not a graduated scanner shadow.
    step_im = Image.new("RGB", (786, 1070), COOL_BACKING)
    for x in range(9, 18):
        step_im.paste((140, 148, 154), (x, 0, x + 1, 1070))
        step_im.paste((140, 148, 154), (785 - x, 0, 786 - x, 1070))
    step_im.paste(_rounded_window_card(), (18, 12))
    for face in (step_im, _encode_jpeg(step_im, dpi=300)):
        res = app_cards.measure_images([(face, None, False, 300)], 300)
        assert res.get(scan_backing.PRINT_CONFLICT) == "front" and res["corners_seen"] == "0"

    # 2. White mat with mid-grey card-edge shadow + red rim + inner rule must not pass.
    mat_grey = Image.new("RGB", (770, 1070), (246, 243, 232))
    dg = ImageDraw.Draw(mat_grey)
    for inset, fill in ((0, SHADOW), (3, (220, 50, 50)), (12, (20, 20, 20)), (15, (55, 65, 80))):
        dg.rounded_rectangle((50 + inset, 50 + inset, 720 - inset, 1020 - inset), radius=58 - inset, fill=fill)
    scan_mg = _graduated_window_scan(mat_grey, pad_bottom=12, dark_top=False)
    res_mg = app_cards.measure_images([(scan_mg, None, False, 300)], 300)
    assert res_mg.get(scan_backing.PRINT_CONFLICT) == "front" and res_mg["corners_seen"] == "0"

    # 3. White mat around a rounded card with a wide 24px colored border abutting a dark photo.
    mat_wide = Image.new("RGB", (770, 1070), (246, 243, 232))
    dw = ImageDraw.Draw(mat_wide)
    for inset, fill in ((0, (15, 15, 15)), (3, (220, 50, 50)), (27, (25, 25, 30))):
        dw.rounded_rectangle((50 + inset, 50 + inset, 720 - inset, 1020 - inset), radius=58 - inset, fill=fill)
    scan_mw = _graduated_window_scan(mat_wide, pad_bottom=12, dark_top=False)
    res_mw = app_cards.measure_images([(scan_mw, None, False, 300)], 300)
    assert res_mw.get(scan_backing.PRINT_CONFLICT) == "front" and res_mw["corners_seen"] == "0"

    # 4. Shadowless textured backing and single-black-rule remain held as ambiguous with mats.
    for ambiguous in (
        scanner_surround(_rounded_window_card(), 18, 42),
        _graduated_window_scan(_rounded_window_card(single_black_rule=True)),
    ):
        res_amb = app_cards.measure_images([(ambiguous, None, False, 300)], 300)
        assert res_amb.get(scan_backing.PRINT_CONFLICT) == "front" and res_amb["corners_seen"] == "0"


# ============================================================================
# F70-245-3: Asymmetric/deep-slate surrounds, 300 dpi skewed bezel, absorbed backing
# ============================================================================


@pytest.mark.parametrize(
    "label, kwargs",
    [
        (
            "asym_epson_warm_shadow_fb",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=(50, 74, 64, 64),
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=0,
                shadow=3,
            ),
        ),
        (
            "asym_epson_deepslate_shadow_fb",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=(50, 74, 64, 64),
                backing_col=(105, 130, 145),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=0,
                shadow=3,
            ),
        ),
        (
            "epson_deepslate_uniform_color5050",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=64,
                backing_col=(105, 130, 145),
                stock=(236, 154, 72),
                margins=(100, 100, 100, 100),
                rounded_r=0,
                shadow=0,
            ),
        ),
        (
            "asym_single_cool_round_fb",
            dict(
                bezel=0,
                backing=(50, 74, 64, 64),
                backing_col=(185, 205, 220),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
                shadow=3,
            ),
        ),
        (
            "asym_single_cool_round_noshadow",
            dict(
                bezel=0,
                backing=(50, 74, 64, 64),
                backing_col=(185, 205, 220),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
                shadow=0,
            ),
        ),
        (
            "asym_epson_warm_shadow_colored",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=(50, 74, 64, 64),
                backing_col=(215, 200, 175),
                stock=(236, 154, 72),
                margins=(100, 100, 100, 100),
                rounded_r=0,
                shadow=3,
            ),
        ),
        (
            "asym_single_warm_sharp_shadow",
            dict(
                bezel=0,
                backing=(50, 74, 64, 64),
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=0,
                shadow=3,
            ),
        ),
    ],
)
@pytest.mark.parametrize("mode", ["noisy", "jpeg"])
@pytest.mark.parametrize("turn", [0, 90])
def test_asymmetric_and_deepslate_surrounds_cannot_leak_corners_or_grade(label, kwargs, mode, turn):
    im = scans.rotated_card(_nested_card((168, 45, 32), mode=mode, **kwargs), turn)
    res = app_cards.measure_images([(im, None, False, 600)], 600)
    assert res.get(scan_backing.PRINT_CONFLICT) == "front", label
    assert res.get("corners_seen") == "0", label
    assert not res.get("centering_worst") and prices.scan_grade(res) is None, label


@pytest.mark.parametrize("backing_col", [(215, 200, 175), (105, 130, 145), (185, 205, 220)])
@pytest.mark.parametrize("mode", ["noisy", "jpeg"])
def test_300dpi_textured_photo_fullbleed_on_asymmetric_shadowed_surround_rejected(backing_col, mode):
    photo = _textured_photo(670, 970, seed=77)
    im = ImageOps.expand(
        ImageOps.expand(ImageOps.expand(photo, 2, SHADOW), (25, 37, 32, 32), backing_col),
        8,
        COOL_BACKING,
    )
    im = _add_noise(im, 2, 77) if mode == "noisy" else _encode_jpeg(im, dpi=300)
    res = app_cards.measure_images([(im, None, False, 300)], 300)
    assert res.get(scan_backing.PRINT_CONFLICT) == "front"
    assert res.get("corners_seen") == "0"
    assert prices.scan_grade(res) is None


@pytest.mark.parametrize("angle", [-3.0, -2.5, -2.0, 2.0, 2.5, 3.0])
@pytest.mark.parametrize(
    "bezel_col, backing_col",
    [
        ((180, 180, 180), (16, 16, 18)),
        ((245, 245, 245), (16, 16, 18)),
        ((245, 245, 245), (215, 200, 175)),
        (COOL_BACKING, (215, 200, 175)),
    ],
)
def test_300dpi_skewed_wide_bezel_excludes_false_corners_without_extrapolation(angle, bezel_col, backing_col):
    base = _nested_card(
        (33, 95, 125),
        bezel=45,
        bezel_col=bezel_col,
        backing=50,
        backing_col=backing_col,
        stock=WHITE_STOCK,
        rounded_r=80,
    ).resize((750, 1050))
    rotated = base.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=bezel_col)
    res = condition.assess(rotated, None, 300)
    assert res.corners_seen == 0 and res.grade is None


def test_straightened_interior_refuses_excessive_overhang_extrapolation():
    pixels = np.full((600, 420, 3), 180, dtype=np.uint8)
    # Edges whose midpoints sit inside but whose corners overhang far past the 2% trim cap must return None.
    excessive = {
        "left": {"seen": True, "line": (0.12, -25.0)},
        "right": {"seen": True, "line": (-0.12, 40.0)},
        "top": {"seen": True, "line": (-0.12, 30.0)},
        "bottom": {"seen": True, "line": (0.12, 10.0)},
    }
    assert surround._straightened_interior(pixels, excessive) is None


@pytest.mark.parametrize(
    "stock, rim, margins",
    [
        ((236, 232, 222), (248, 248, 248), (8, 14, 24, 46)),
        ((215, 208, 194), (225, 218, 204), (8, 14, 24, 46)),
        ((235, 235, 235), (219, 219, 219), (24, 46)),
        ((225, 218, 204), (215, 208, 194), (24, 46)),
    ],
)
@pytest.mark.parametrize("mode", ["flat", "textured", "jpeg"])
@pytest.mark.parametrize("turn", [0, 90])
def test_absorbed_bright_warm_and_wide_darker_backing_cannot_inflate_centering(stock, rim, margins, mode, turn):
    for margin in margins:
        im = page(margin, mode, stock=stock, rim=rim, turn=turn)
        res = app_cards.measure_images([(im, None, False, 300)], 300)
        if res.get(scan_backing.PRINT_CONFLICT) != "front":
            assert prices.centring_grade(res) == 8
            axis = "centering_top_bottom" if turn == 0 else "centering_left_right"
            assert res[axis] in ("70/30", "69/31", "71/29")
        else:
            assert prices.centring_grade(res) is None and prices.scan_grade(res) is None


# ============================================================================
# F70-245-4: Grey rule ambiguity vs off-center, black, and colored rules
# ============================================================================


@pytest.mark.parametrize("stock", [WHITE_STOCK, (225, 210, 175)])
def test_grey_border_rule_holds_ambiguous_centered_and_preserves_offcenter_black_and_colored(stock):
    # Centered 50/50 white/cream + 4px mid-grey rule is pixel-indistinguishable from a
    # sharp full-bleed card casting a 4px grey edge shadow on a 50/50 mat; keep held.
    ambiguous = _add_noise(
        ImageOps.expand(
            _card_face(stock, margins=(45, 45, 45, 45), photo=True, rule=((110, 110, 110), 4)),
            14,
            COOL_BACKING,
        ),
        2,
        77,
    )
    res_amb = app_cards.measure_images([(ambiguous, None, False, 300)], 300)
    assert res_amb.get(scan_backing.PRINT_CONFLICT) == "front" and res_amb["corners_seen"] == "0"

    # Off-center genuine card (>60/40) with a 4px grey rule remains measurable.
    offcenter = _add_noise(
        ImageOps.expand(
            _card_face(stock, margins=(45, 55, 70, 30), photo=True, rule=((110, 110, 110), 4)),
            14,
            COOL_BACKING,
        ),
        2,
        77,
    )
    res_off = app_cards.measure_images([(offcenter, None, False, 300)], 300)
    assert res_off.get(scan_backing.PRINT_CONFLICT) is None
    assert res_off["corners_seen"] == "4" and res_off["centering_worst"] == "70"

    # Well-centered 50/50 card with a deep-black rule or colored rule survives (noisy & JPEG q85).
    for rule in (((15, 15, 15), 3), ((30, 90, 175), 4)):
        face = ImageOps.expand(_card_face(stock, margins=(45, 45, 45, 45), photo=True, rule=rule), 14, COOL_BACKING)
        for variant in (_add_noise(face, 2, 77), _encode_jpeg(face, dpi=300, quality=85)):
            res_ok = app_cards.measure_images([(variant, None, False, 300)], 300)
            assert res_ok.get(scan_backing.PRINT_CONFLICT) is None
            assert res_ok["corners_seen"] == "4" and res_ok["centering_worst"] == "50"
            assert centering.measure_centering(variant) is not None
