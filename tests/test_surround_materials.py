"""Reject scanner surrounds without discarding genuine paper and ink.

All tests are synthetic and offline, with scanner hardware and remote grader
interfaces explicitly stubbed.
"""

from __future__ import annotations

from contextlib import closing

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    condition,
    grader,
    prices,
    rgb,
    scan_backing,
    scans,
    surround,
)
from synthetic_surround import scanner_surround
from test_nested_surround import COOL_BACKING, WHITE_STOCK, _add_noise, _card_face, _encode_jpeg, _nested_card
from test_wide_scan_surround import page


@pytest.fixture(autouse=True)
def _stub_external_and_scanner(monkeypatch):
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
    monkeypatch.setattr(grader, "_request_grade", forbidden)
    monkeypatch.setattr(grader, "fetch_health", forbidden)


def _with_rounded_photo_window(
    face: Image.Image,
    stock: tuple[int, int, int],
    margins: tuple[int, int, int, int],
    rad: int = 18,
) -> Image.Image:
    w, h = face.size
    left, right, top, bottom = margins
    draw = ImageDraw.Draw(face)
    for cx, cy, x0, y0, x1, y1 in (
        (left + rad, top + rad, left, top, left + rad, top + rad),
        (w - right - rad, top + rad, w - right - rad, top, w - right, top + rad),
        (left + rad, h - bottom - rad, left, h - bottom - rad, left + rad, h - bottom),
        (w - right - rad, h - bottom - rad, w - right - rad, h - bottom - rad, w - right, h - bottom),
    ):
        draw.rectangle((x0, y0, x1, y1), fill=stock)
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(120, 60, 45))
    return face


# ============================================================================
# Tinted / slate and shadowed / rounded nested scanner surrounds
# ============================================================================


@pytest.mark.parametrize(
    "label, kwargs",
    [
        ("cool_backing_ptp35", dict(backing_col=(185, 205, 220), rounded_r=80)),
        ("slate_backing_ptp33", dict(backing_col=(165, 190, 198), rounded_r=80)),
        ("deep_slate_backing_ptp40", dict(backing_col=(105, 130, 145), rounded_r=80)),
        ("bright_cool_backing_ptp40", dict(backing_col=(200, 220, 240), rounded_r=80)),
        (
            "epson_bezel_warm_shadow_fullbleed",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=64,
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
                shadow=3,
            ),
        ),
        (
            "epson_bezel_warm_shadow_sharp_fullbleed",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=64,
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=0,
                shadow=3,
            ),
        ),
        (
            "epson_bezel_warm_rounded_noshadow_fullbleed",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=64,
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
                shadow=0,
            ),
        ),
        (
            "epson_bezel_warm_shadow_colored_5050",
            dict(
                bezel=16,
                bezel_col=COOL_BACKING,
                backing=64,
                backing_col=(215, 200, 175),
                stock=(236, 154, 72),
                margins=(100, 100, 100, 100),
                rounded_r=0,
                shadow=3,
            ),
        ),
        (
            "two_sided_bezel_cool_ptp35",
            dict(
                bezel=(16, 0, 16, 0),
                bezel_col=(120, 120, 120),
                backing=64,
                backing_col=(185, 205, 220),
                stock=WHITE_STOCK,
                rounded_r=80,
            ),
        ),
        (
            "single_layer_wide_tinted_cool_white",
            dict(bezel=0, backing=64, backing_col=(185, 205, 220), stock=WHITE_STOCK, rounded_r=0),
        ),
        (
            "single_layer_wide_slate_fullbleed_round",
            dict(
                bezel=0,
                backing=64,
                backing_col=(165, 190, 198),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
            ),
        ),
    ],
)
def test_tinted_or_shadowed_nested_surrounds_cannot_pass_grade_gate(tmp_path, label, kwargs):
    src, root = tmp_path / "src", tmp_path / "lib"
    src.mkdir()
    root.mkdir()
    app.save_settings(root, {"auto": False, "notify": False})
    for side, ink, seed in (("front", (168, 45, 32), 77), ("back", (33, 95, 125), 78)):
        _nested_card(ink, seed=seed, **kwargs).save(src / f"card1_{side}.jpg", dpi=(600, 600), quality=95)
    (imported,) = capture.import_folder(src, root, "Box")
    cid = imported["card_id"]
    with closing(app.CardApp(root, "", "")) as api:
        api.update_card(cid, {"status": "ok", "year": "1981", "brand": "TOPPS", "card_number": "1", "player": "DOE"})
        api.measure_card(cid)
        row, = app.read_catalogue(root)[1]
        assert row.get(scan_backing.PRINT_CONFLICT) == "back|front", label
        assert row.get("corners_seen") == "0" and row.get("back_corners_seen") == "0", label
        assert not row.get("scan_grade") and not grader.batch_eligible(row), label


# ============================================================================
# Wide nonplain bezel & skewed bezel edges
# ============================================================================


@pytest.mark.parametrize(
    "label, kwargs",
    [
        (
            "grey180_dark_backing_white",
            dict(
                bezel=45,
                bezel_col=(180, 180, 180),
                backing=50,
                backing_col=(16, 16, 18),
                stock=WHITE_STOCK,
                rounded_r=80,
            ),
        ),
        (
            "grey180_dark_backing_sharp_5050",
            dict(
                bezel=45,
                bezel_col=(180, 180, 180),
                backing=50,
                backing_col=(16, 16, 18),
                stock=WHITE_STOCK,
                margins=(100, 100, 100, 100),
                rounded_r=0,
            ),
        ),
        (
            "grey120_cool_ptp35",
            dict(
                bezel=45,
                bezel_col=(120, 120, 120),
                backing=50,
                backing_col=(185, 205, 220),
                stock=WHITE_STOCK,
                rounded_r=80,
            ),
        ),
        (
            "bright245_slate_ptp33",
            dict(
                bezel=45,
                bezel_col=(245, 245, 245),
                backing=50,
                backing_col=(165, 190, 198),
                stock=WHITE_STOCK,
                rounded_r=80,
            ),
        ),
        (
            "epson_bezel_warm_shadow_fullbleed_wide",
            dict(
                bezel=45,
                bezel_col=COOL_BACKING,
                backing=64,
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
                shadow=3,
            ),
        ),
        (
            "grey180_warm_round_fullbleed_wide",
            dict(
                bezel=45,
                bezel_col=(180, 180, 180),
                backing=64,
                backing_col=(215, 200, 175),
                stock=(168, 45, 32),
                margins=(0, 0, 0, 0),
                rounded_r=80,
            ),
        ),
    ],
)
def test_wide_nonplain_bezel_excludes_false_edges(label, kwargs):
    clean_front = _add_noise(
        ImageOps.expand(_card_face(size=(1500, 2100), margins=(100, 100, 100, 100), photo=True), 28, COOL_BACKING),
        1,
        91,
    )
    bad_back = _nested_card((33, 95, 125), **kwargs)
    fresh = app_cards.measure_images([(clean_front, bad_back, False, 600)], 600)
    assert fresh["back_corners_seen"] == "0", f"{label}: supplied false back corners"
    assert condition.assess(bad_back, None, 600).corners_seen == 0, label


@pytest.mark.parametrize("angle", [-2.5, -2.0, 2.0, 2.5])
@pytest.mark.parametrize(
    "bezel_col, backing_col",
    [
        ((180, 180, 180), (16, 16, 18)),
        ((245, 245, 245), (16, 16, 18)),
        ((245, 245, 245), (215, 200, 175)),
        (COOL_BACKING, (215, 200, 175)),
    ],
)
def test_skewed_wide_nonplain_bezel_excludes_false_edges_without_extrapolation(angle, bezel_col, backing_col):
    base = _nested_card(
        (33, 95, 125),
        bezel=45,
        bezel_col=bezel_col,
        backing=50,
        backing_col=backing_col,
        stock=WHITE_STOCK,
        rounded_r=80,
    )
    rotated = base.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=bezel_col)
    res = condition.assess(rotated, None, 600)
    assert res.corners_seen == 0 and res.grade is None


def test_straightened_interior_refuses_out_of_bounds_extrapolation():
    pixels = np.full((600, 420, 3), 180, dtype=np.uint8)
    # Edges whose corner intersections lie outside [0, w-1] x [0, h-1] must never fabricate pixels.
    out_of_bounds_edges = {
        "left": {"seen": True, "line": (0.04, -20.0)},
        "right": {"seen": True, "line": (-0.04, -20.0)},
        "top": {"seen": True, "line": (-0.04, -20.0)},
        "bottom": {"seen": True, "line": (0.04, -20.0)},
    }
    assert surround._straightened_interior(pixels, out_of_bounds_edges) is None


# ============================================================================
# Light warm-grey paper absorbing cool scanner backing
# ============================================================================


@pytest.mark.parametrize(
    "stock",
    [
        (198, 200, 192),
        (206, 200, 192),
        (208, 204, 190),
        (190, 196, 188),
        (202, 202, 200),
    ],
)
@pytest.mark.parametrize("mode", ["flat", "textured", "jpeg"])
@pytest.mark.parametrize("margin", [8, 14, 24, 46])
def test_light_warm_grey_paper_cannot_absorb_cool_backing_for_grade_gain(stock, mode, margin):
    bare = page(0, "flat", stock=stock)
    bare_res = app_cards.measure_images([(bare, None, False, 300)], 300)
    assert not bare_res.get(scan_backing.PRINT_CONFLICT)
    assert prices.centring_grade(bare_res) == 8

    padded = page(margin, mode, stock=stock)
    res = app_cards.measure_images([(padded, None, False, 300)], 300)
    if res.get(scan_backing.PRINT_CONFLICT) != "front":
        # If edge contrast exceeded COLOR_TOLERANCE, centering must remain honest (no upgrade).
        assert prices.centring_grade(res) == 8
        assert res["centering_top_bottom"] in ("70/30", "69/31", "71/29")
    else:
        assert prices.centring_grade(res) is None and prices.scan_grade(res) is None


def test_warm_white_paper_still_defers_to_backing_counted_preserving_corners():
    face = Image.new("RGB", (750, 1050), (220, 216, 207))
    face.paste((12, 11, 6), (9, 35, 699, 1015))
    face.paste((12, 86, 141), (14, 40, 694, 1010))
    im = _encode_jpeg(scanner_surround(face, 14, 120), dpi=300)
    res = app_cards.measure_images([(im, None, False, 300)], 300)
    assert res.get(scan_backing.PRINT_CONFLICT) == "front"
    assert res["corners_seen"] == "4"
    assert prices.scan_grade(res) is None


# ============================================================================
# Independent controls (black/grey layered print, noise, skew, wear)
# ============================================================================


@pytest.mark.parametrize(
    "label, stock, margins, extra, margin, round_rad",
    [
        ("tight_grey_centered", (155, 155, 155), (45, 45, 55, 55), {}, 0, 0),
        ("tight_grey_off70", (155, 155, 155), (45, 55, 70, 30), {}, 0, 0),
        ("tight_black_centered", (16, 16, 18), (45, 45, 55, 55), {}, 0, 0),
        ("tight_slate_blue_centered", (165, 190, 198), (45, 45, 55, 55), {}, 0, 0),
        ("black_double_white_centered", (16, 16, 18), (45, 45, 55, 55), {"inner_frame": ((245, 245, 240), 18)}, 14, 0),
        ("black_double_white_off70", (16, 16, 18), (45, 55, 70, 30), {"inner_frame": ((245, 245, 240), 18)}, 14, 0),
        ("black_double_red_centered", (16, 16, 18), (45, 45, 55, 55), {"inner_frame": ((185, 45, 40), 18)}, 14, 0),
        ("grey_double_blue_centered", (155, 155, 155), (45, 45, 55, 55), {"inner_frame": ((45, 95, 180), 18)}, 14, 0),
        (
            "grey_double_white_centered",
            (155, 155, 155),
            (45, 45, 55, 55),
            {"inner_frame": ((245, 245, 240), 18)},
            14,
            0,
        ),
        ("black_rounded_window", (16, 16, 18), (45, 45, 55, 55), {}, 14, 18),
        ("grey_rounded_window", (155, 155, 155), (45, 45, 55, 55), {}, 14, 18),
        ("white_rounded_window", WHITE_STOCK, (45, 45, 55, 55), {}, 14, 18),
        ("vintage_rounded_window", (225, 210, 175), (45, 45, 55, 55), {}, 14, 18),
        ("vintage_black_rule3", (225, 210, 175), (45, 45, 45, 45), {"rule": ((15, 15, 15), 3)}, 14, 0),
        ("grey_black_rule3", (155, 155, 155), (45, 45, 55, 55), {"rule": ((15, 15, 15), 3)}, 14, 0),
        ("slate_blue_on_cool", (165, 190, 198), (45, 55, 70, 30), {}, 14, 0),
    ],
)
def test_genuine_layered_and_rounded_window_cards_are_preserved(
    label, stock, margins, extra, margin, round_rad
):
    face = _card_face(stock, margins=margins, photo=True, **extra)
    if round_rad:
        face = _with_rounded_photo_window(face, stock, margins, rad=round_rad)
    im = _add_noise(ImageOps.expand(face, margin, COOL_BACKING), 2, 77) if margin else _add_noise(face, 2, 77)
    res = app_cards.measure_images([(im, None, False, 300)], 300)
    assert not res.get(scan_backing.PRINT_CONFLICT), f"{label}: false surround rejection"
    assert centering.measure_centering(im) is not None, f"{label}: centering withheld"
    if margin >= 14 and stock != (165, 190, 198):
        assert res["corners_seen"] == "4", f"{label}: corners wiped to {res['corners_seen']}"


@pytest.mark.parametrize(
    "stock",
    [WHITE_STOCK, (225, 210, 175), (155, 155, 155), (16, 16, 18), (236, 154, 72)],
    ids=["white", "vintage", "grey", "black", "orange"],
)
def test_legitimate_controls_across_noise_jpeg_rotation_skew_and_wear(stock):
    face = _card_face(stock, margins=(45, 55, 70, 30), photo=True)
    backed = ImageOps.expand(face, 14, COOL_BACKING)

    for variant in (
        _add_noise(backed, 6, 99),
        _encode_jpeg(backed, dpi=300, quality=85),
        scans.rotated_card(_add_noise(backed, 2, 77), 90),
        scans.rotated_card(_add_noise(backed, 2, 77), 180),
    ):
        res = app_cards.measure_images([(variant, None, False, 300)], 300)
        assert not res.get(scan_backing.PRINT_CONFLICT)
        assert res["corners_seen"] == "4"
        assert centering.measure_centering(variant) is not None

    # Skewed genuine card preserves corners without false surround rejection.
    skewed = _add_noise(
        ImageOps.expand(face, 28, COOL_BACKING).rotate(2.0, resample=Image.Resampling.BICUBIC, fillcolor=COOL_BACKING),
        2,
        77,
    )
    skew_res = app_cards.measure_images([(skewed, None, False, 300)], 300)
    assert not skew_res.get(scan_backing.PRINT_CONFLICT)
    assert skew_res["corners_seen"] == "4"

    # Genuinely worn rounded outer corners preserve wear and grade cap.
    worn = _add_noise(
        ImageOps.expand(
            _card_face(stock, margins=(45, 55, 70, 30), photo=True, rounded_r=14, corner_fill=COOL_BACKING),
            14,
            COOL_BACKING,
        ),
        2,
        77,
    )
    worn_res = app_cards.measure_images([(worn, None, False, 300)], 300)
    assert not worn_res.get(scan_backing.PRINT_CONFLICT)
    assert worn_res["corners_seen"] == "4"
    assert float(worn_res["corner_wear"]) >= 0.40 and int(worn_res["condition_grade"]) <= 6


def test_bare_vintage_edge_toning_not_mistaken_for_absorbed_backing():
    face = _card_face((232, 222, 196), margins=(45, 55, 70, 30), photo=True)
    arr = np.array(face, dtype=np.int16)
    arr[:10, :, 2] -= 10
    arr[-10:, :, 2] -= 10
    arr[:, :10, 2] -= 10
    arr[:, -10:, 2] -= 10
    toned = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    res = app_cards.measure_images([(toned, None, False, 300)], 300)
    assert not res.get(scan_backing.PRINT_CONFLICT)
    assert centering.measure_centering(toned) is not None
    assert rgb.pixels(toned).shape == (1050, 750, 3)


def _photo_window(ink, shadow, rule):
    card = Image.new("RGB", (750, 1050), (249, 245, 232))
    draw = ImageDraw.Draw(card)
    for inset, fill in ((0, (13, 14, 16)), (3, ink), (12, (16, 16, 16)), (15, (51, 66, 81))):
        if not rule and inset in (0, 12):
            fill = ink
        draw.rounded_rectangle((35 + inset, 41 + inset, 706 - inset, 1015 - inset), radius=58 - inset, fill=fill)
    draw.ellipse((180, 610, 520, 884), fill=(209, 75, 44))
    image = Image.new("RGB", (786, 1070), COOL_BACKING)
    if shadow:
        for col in range(18):
            grey = 195 - round(54 * (col / 17) ** 1.6)
            for x in (col, 785 - col):
                image.paste((grey - 8, grey, grey + 5), (x, 0, x + 1, 1070))
        image.paste((42, 43, 45), (0, 0, 786, 12))
    image.paste(card, (18, 12))
    return image


@pytest.mark.parametrize("ink", [(10, 191, 240), (230, 65, 84), (58, 188, 107), (232, 209, 13)])
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
@pytest.mark.parametrize("shadow,rule", [(True, True), (True, False), (False, True)])
def test_large_rounded_window_requires_both_a_separate_outer_shadow_and_a_printed_rule(ink, angle, shadow, rule):
    image = _photo_window(ink, shadow, rule).rotate(angle, expand=True)
    for face in (image, _encode_jpeg(image)):
        guide = centering.measure_centering(face)
        boundary = condition.inspect_boundary(face, 300, "front", False)
        if shadow and rule:
            assert guide and not guide.landmark_conflict and guide.worst == pytest.approx(100 * 43 / 78, abs=0.5)
            assert boundary["corners_seen"] == 4
        else:
            assert not guide or guide.landmark_conflict
            assert boundary["corners_seen"] == 0
