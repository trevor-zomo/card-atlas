"""Nested bezel/backing surrounds, shadowed/tinted backings and non-white stock cannot leak grades."""

from __future__ import annotations

from contextlib import closing
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    condition,
    confidence,
    edge_review,
    grader,
    prices,
    scan_backing,
    scans,
)
from test_framed_rotation import scan as framed_scan

COOL_BACKING = (198, 207, 215)
WHITE_STOCK = (244, 241, 226)
SHADOW = (130, 136, 142)


def _textured_photo(width: int, height: int, seed: int = 42) -> Image.Image:
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:height, 0:width]
    arr = np.zeros((height, width, 3), dtype=np.int16)
    arr[..., 0] = (140 + 55 * np.sin(x / 55.0) + 35 * np.cos(y / 85.0)).astype(np.int16)
    arr[..., 1] = (75 + 45 * np.cos((x + y) / 65.0)).astype(np.int16)
    arr[..., 2] = (55 + 45 * np.sin((x - y) / 75.0)).astype(np.int16)
    arr += rng.integers(-18, 19, (height, width, 3), dtype=np.int16)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _card_face(stock: tuple[int, int, int] = WHITE_STOCK, *,
               size: tuple[int, int] = (750, 1050),
               margins: tuple[int, int, int, int] = (45, 55, 70, 30),
               ink: tuple[int, int, int] = (168, 45, 32),
               rounded_r: int = 0,
               corner_fill: tuple[int, int, int] = COOL_BACKING,
               photo: bool = False,
               inner_frame: tuple[tuple[int, int, int], int] | None = None,
               rule: tuple[tuple[int, int, int], int] | None = None,
               seed: int = 42) -> Image.Image:
    w, h = size
    left, right, top, bottom = margins
    face = Image.new("RGB", (w, h), stock)
    l2, r2, t2, b2 = left, right, top, bottom
    if inner_frame is not None:
        fc, fw = inner_frame
        face.paste(fc, (left, top, w - right, h - bottom))
        l2, r2, t2, b2 = left + fw, right + fw, top + fw, bottom + fw
    if rule is not None:
        rc, rw = rule
        face.paste(rc, (left, top, w - right, h - bottom))
        l2, r2, t2, b2 = max(l2, left + rw), max(r2, right + rw), max(t2, top + rw), max(b2, bottom + rw)
    if photo:
        face.paste(_textured_photo(w - l2 - r2, h - t2 - b2, seed), (l2, t2))
    else:
        face.paste(ink, (l2, t2, w - r2, h - b2))
        face.paste((17, 77, 28), (w // 4, h // 5, w * 3 // 5, h * 3 // 7))
    if rounded_r:
        draw = ImageDraw.Draw(face)
        for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            draw.ellipse((cx - rounded_r, cy - rounded_r, cx + rounded_r, cy + rounded_r), fill=corner_fill)
    return face


def _add_noise(image: Image.Image, amplitude: int = 2, seed: int = 77) -> Image.Image:
    if not amplitude:
        return image
    px = np.asarray(image, dtype=np.int16)
    noise = np.random.default_rng(seed).integers(-amplitude, amplitude + 1, px.shape, dtype=np.int16)
    return Image.fromarray(np.clip(px + noise, 0, 255).astype(np.uint8))


def _encode_jpeg(image: Image.Image, dpi: int = 600, quality: int = 95) -> Image.Image:
    buf = BytesIO()
    image.save(buf, format="JPEG", dpi=(dpi, dpi), quality=quality)
    buf.seek(0)
    with Image.open(buf) as saved:
        return saved.copy()


def _nested_card(ink: tuple[int, int, int] = (168, 45, 32), *,
                 bezel: int | tuple[int, int, int, int] = 16,
                 bezel_col: tuple[int, int, int] = (120, 120, 120),
                 backing: int | tuple[int, int, int, int] = 64,
                 backing_col: tuple[int, int, int] = COOL_BACKING,
                 stock: tuple[int, int, int] = WHITE_STOCK,
                 margins: tuple[int, int, int, int] = (90, 110, 140, 60),
                 rounded_r: int = 80,
                 shadow: int = 0,
                 mode: str = "noisy",
                 seed: int = 77) -> Image.Image:
    face = _card_face(stock, size=(1340, 1940), margins=margins, ink=ink,
                      rounded_r=rounded_r, corner_fill=backing_col, seed=seed)
    im = ImageOps.expand(face, shadow, SHADOW) if shadow else face
    im = ImageOps.expand(im, backing, backing_col)
    if bezel:
        im = ImageOps.expand(im, bezel, bezel_col)
    if mode == "noisy":
        return _add_noise(im, 2, seed)
    if mode == "jpeg":
        return _encode_jpeg(im, dpi=600)
    return im


def test_f61_2a_bezel_and_wide_backing_cannot_pass_grade_gate(tmp_path):
    src, root = tmp_path / "src", tmp_path / "lib"
    src.mkdir()
    root.mkdir()
    app.save_settings(root, {"auto": False, "notify": False})
    for side, ink, seed in (("front", (168, 45, 32), 77), ("back", (33, 95, 125), 78)):
        framed = _nested_card(ink, seed=seed)
        assert framed.size == (1500, 2100)
        framed.save(src / f"card1_{side}.jpg", dpi=(600, 600), quality=95)

    (imported,) = capture.import_folder(src, root, "Box")
    cid = imported["card_id"]
    assert edge_review.loose_scan_pair(imported) and app_cards.intact_sources(root, imported)
    with closing(app.CardApp(root, "", "")) as api:
        api.update_card(cid, {"status": "ok", "year": "1981", "brand": "TOPPS", "card_number": "1",
                              "player": "JOHN DOE"})
        api.measure_card(cid)
        _, rows = app.read_catalogue(root)
        row = rows[0]
        assert row[scan_backing.PRINT_CONFLICT] == "back|front"
        assert not row.get("centering_worst") and not row.get("scan_grade")
        assert row["corners_seen"] == "0" and row["back_corners_seen"] == "0"
        assert not row.get("corner_wear") and not row.get("condition_grade")
        assert confidence.ai_issue(row) is not None and grader.batch_eligible(row) is False
        view = api.state()["cards"][0]
        assert not view["scan_grade"] and not view["centring_grade"] and not view["condition_grade"]
        assert view["grade_review"]["ai_paused"] is True and view["grade_review"]["level"] != "high"
        insp = api.inspect_card(cid)
        assert not insp["measured"] and "left_ratio" not in insp


@pytest.mark.parametrize("mode", ["flat", "jpeg", "noisy"])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_nested_bezel_surround_is_rejected_across_modes_and_orientations(mode, turn):
    image = scans.rotated_card(_nested_card(mode=mode), turn)
    assert centering.measure_centering(image) is None
    raw = app_cards.measure_images([(image, None, False, 600)], 600)
    assert raw.get(scan_backing.PRINT_CONFLICT) == "front"
    assert raw["corners_seen"] == "0" and not raw.get("condition_grade")
    assert prices.centring_grade(raw) is None and prices.scan_grade(raw) is None
    boundary_view = condition.inspect_boundary(image, 600, "front")
    assert boundary_view["corners_seen"] == 0 and boundary_view["print_path"] is None
    assert all(tip["reason"] == "no_outline" for tip in boundary_view["corners"].values())


@pytest.mark.parametrize("bad_side", ["front", "back"])
def test_nested_surround_on_either_face_excludes_its_corners_and_blocks_grade(bad_side):
    good = _add_noise(ImageOps.expand(_card_face(size=(1500, 2100), margins=(100, 100, 100, 100)), 28, COOL_BACKING),
                      1, 91)
    bad = _nested_card()
    front, back = (bad, good) if bad_side == "front" else (good, bad)
    raw = app_cards.measure_images([(front, back, False, 600)], 600)
    assert raw[scan_backing.PRINT_CONFLICT] == bad_side
    assert prices.scan_grade(raw) is None
    if bad_side == "front":
        assert raw["corners_seen"] == "0" and raw["back_corners_seen"] == "4"
        assert not raw.get("centering_worst")
    else:
        assert raw["corners_seen"] == "4" and raw["back_corners_seen"] == "0"


@pytest.mark.parametrize("label, kwargs", [
    ("2px_shadow_white", dict(stock=WHITE_STOCK, rim=COOL_BACKING, shadow=2)),
    ("6px_shadow_white", dict(stock=WHITE_STOCK, rim=COOL_BACKING, shadow=6)),
    ("directional_shadow_white", dict(stock=WHITE_STOCK, rim=COOL_BACKING, shadow=(3, 3, 0, 0))),
    ("colored_border", dict(stock=(236, 154, 72), rim=COOL_BACKING)),
    ("yellowed_vintage", dict(stock=(225, 210, 175), rim=COOL_BACKING)),
    ("black_border", dict(stock=(18, 18, 18), rim=COOL_BACKING)),
    ("full_bleed_cool", dict(stock=(168, 45, 32), rim=COOL_BACKING)),
    ("dark_flatbed_white", dict(stock=WHITE_STOCK, rim=(16, 16, 18))),
    ("dark_flatbed_vintage", dict(stock=(225, 210, 175), rim=(16, 16, 18))),
    ("dark_flatbed_colored", dict(stock=(236, 154, 72), rim=(16, 16, 18))),
    ("warm_backing_white", dict(stock=WHITE_STOCK, rim=(215, 200, 175))),
    ("warm_backing_shadow_vintage", dict(stock=(225, 210, 175), rim=(215, 200, 175), shadow=2)),
    ("warm_backing_colored", dict(stock=(236, 154, 72), rim=(215, 200, 175))),
    ("warm_backing_black", dict(stock=(18, 18, 18), rim=(215, 200, 175))),
    ("bright_lid_shadow_white", dict(stock=WHITE_STOCK, rim=(248, 248, 248), shadow=2)),
    ("bright_lid_vintage", dict(stock=(225, 210, 175), rim=(248, 248, 248))),
    ("bright_lid_colored", dict(stock=(236, 154, 72), rim=(248, 248, 248))),
    ("bright_lid_black", dict(stock=(18, 18, 18), rim=(248, 248, 248))),
])
def test_f61_2b_single_layer_wide_surround_bypasses_are_withheld(label, kwargs):
    face = _card_face(kwargs["stock"])
    shadow = kwargs.get("shadow", 0)
    im = ImageOps.expand(face, shadow, SHADOW) if shadow else face
    im = _add_noise(ImageOps.expand(im, 50, kwargs["rim"]), 3, 151)
    assert centering.measure_centering(im) is None, label
    raw = app_cards.measure_images([(im, None, False, 300)], 300)
    assert raw.get(scan_backing.PRINT_CONFLICT) == "front", label
    assert not raw.get("centering_worst") and prices.centring_grade(raw) is None
    assert raw["corners_seen"] == "0" and prices.scan_grade(raw) is None


def test_f61_2b_two_pass_shadowed_surround_cannot_upgrade_grade():
    face = _card_face(WHITE_STOCK)
    normal = ImageOps.expand(face, 14, COOL_BACKING)
    shadowed_wide = _add_noise(ImageOps.expand(ImageOps.expand(face, 2, SHADOW), 50, COOL_BACKING), 3, 151)
    r1 = app_cards.measure_images([(normal, None, False, 300)], 300)
    assert prices.scan_grade(r1) == 8 and r1["centering_top_bottom"] == "70/30"
    for order in ([(normal, None, False, 300), (shadowed_wide, None, False, 300)],
                  [(shadowed_wide, None, False, 300), (normal, None, False, 300)]):
        r12 = app_cards.measure_images(order, 300)
        assert r12.get(scan_backing.PRINT_CONFLICT) == "front"
        assert not r12.get("centering_worst") and prices.scan_grade(r12) is None


@pytest.mark.parametrize("label, bezel, bezel_col, backing, backing_col, stock, rounded_r", [
    ("thin_3px_bezel_cool", 3, (120, 120, 120), 64, COOL_BACKING, WHITE_STOCK, 80),
    ("thin_8px_bezel_warm_fullbleed", 8, (120, 120, 120), 64, (215, 200, 175), (168, 45, 32), 80),
    ("thin_8px_bezel_bright_fullbleed", 8, (120, 120, 120), 64, (248, 248, 248), (168, 45, 32), 80),
    ("sharp_50_50_nested_cool", 16, (120, 120, 120), 64, COOL_BACKING, WHITE_STOCK, 0),
    ("asymmetric_bezel_and_backing", (12, 20, 18, 14), (120, 120, 120), (58, 66, 62, 54),
     COOL_BACKING, WHITE_STOCK, 80),
    ("three_sided_bezel", (16, 0, 16, 16), (120, 120, 120), 64, COOL_BACKING, WHITE_STOCK, 80),
    ("three_sided_wide_nonplain_bezel", (45, 0, 45, 45), (180, 180, 180), 50, (16, 16, 18), WHITE_STOCK, 80),
    ("bright_bezel_cool_backing", 16, (248, 248, 248), 64, COOL_BACKING, WHITE_STOCK, 80),
    ("dark_bezel_cool_backing", 16, (20, 20, 20), 64, COOL_BACKING, WHITE_STOCK, 80),
    ("light_bezel_dark_backing_white", 16, (180, 180, 180), 64, (16, 16, 18), WHITE_STOCK, 80),
    ("light_bezel_dark_backing_fullbleed", 16, (180, 180, 180), 64, (16, 16, 18), (168, 45, 32), 80),
    ("wide_nonplain_bezel_dark_backing", 45, (180, 180, 180), 50, (16, 16, 18), WHITE_STOCK, 80),
    ("wide_nonplain_bezel_warm_backing", 45, (120, 120, 120), 50, (218, 205, 185), WHITE_STOCK, 80),
    ("nested_cool_fullbleed_sharp", 16, (120, 120, 120), 64, COOL_BACKING, (168, 45, 32), 0),
    ("nested_epson_bezel_bright_colored", 16, COOL_BACKING, 64, (248, 248, 248), (236, 154, 72), 0),
])
def test_nested_bezel_variants_exclude_physical_corner_field(
    label, bezel, bezel_col, backing, backing_col, stock, rounded_r
):
    margins = (100, 100, 100, 100) if label == "sharp_50_50_nested_cool" else (90, 110, 140, 60)
    im = _nested_card(
        bezel=bezel, bezel_col=bezel_col, backing=backing, backing_col=backing_col,
        stock=stock, margins=margins, rounded_r=rounded_r,
    )
    assert centering.measure_centering(im) is None, label
    result = condition.assess(im, None, 600)
    assert result.corners_seen == 0 and result.grade is None and result.corner_wear is None, label
    # Even if a caller passes a precomputed plain Centering directly, physical corners remain excluded.
    direct = condition.assess(im, None, 600, centring=centering.Centering(64, 64, 64, 64))
    assert direct.corners_seen == 0 and direct.grade is None, label


@pytest.mark.parametrize("style", ["colour", "black"])
def test_framed_1971_and_1975_cards_hidden_inside_nested_bezel_cannot_leak_50_50(style):
    card = framed_scan(style).crop((10, 10, 760, 1060))
    nested = _add_noise(ImageOps.expand(ImageOps.expand(card, 64, COOL_BACKING), 16, (120, 120, 120)), 2, 77)
    assert centering.measure_centering(nested) is None
    raw = app_cards.measure_images([(nested, None, False, 300)], 300)
    assert raw.get(scan_backing.PRINT_CONFLICT) == "front"
    assert raw["corners_seen"] == "0" and prices.scan_grade(raw) is None


@pytest.mark.parametrize("label, stock, margins, extra, backing, backing_col, exp_corners", [
    ("white_ordinary_narrow", WHITE_STOCK, (45, 55, 70, 30), {}, 14, COOL_BACKING, 4),
    ("white_centered_22px", WHITE_STOCK, (45, 45, 55, 55), {}, 22, COOL_BACKING, 4),
    ("vintage_yellowed", (225, 210, 175), (45, 55, 70, 30), {}, 14, COOL_BACKING, 4),
    ("vintage_brown", (180, 135, 85), (45, 45, 55, 55), {}, 14, COOL_BACKING, 4),
    ("grey_stock_on_cool", (155, 155, 155), (45, 45, 55, 55), {}, 14, COOL_BACKING, 4),
    ("plain_black_clean", (12, 12, 12), (45, 45, 55, 55), {}, 14, COOL_BACKING, 4),
    ("plain_black_thin_white_rule", (12, 12, 12), (45, 45, 55, 55),
     {"rule": ((245, 245, 242), 6)}, 14, COOL_BACKING, 4),
    ("colored_orange", (236, 154, 72), (45, 55, 70, 30), {}, 14, COOL_BACKING, 4),
    ("colored_orange_inner_white", (236, 154, 72), (40, 40, 45, 45), {"inner_frame": ((245, 245, 240), 18)},
     14, COOL_BACKING, 4),
    ("double_border_white_50_50", WHITE_STOCK, (40, 40, 45, 45), {"inner_frame": ((30, 85, 175), 20)},
     14, COOL_BACKING, 4),
    ("double_border_white_70_30", WHITE_STOCK, (45, 55, 70, 30), {"inner_frame": ((236, 154, 72), 20)},
     14, COOL_BACKING, 4),
    ("double_border_tight_50_50", WHITE_STOCK, (40, 40, 40, 40), {"inner_frame": ((236, 154, 72), 20)},
     0, COOL_BACKING, 0),
    ("white_thin_black_rule", WHITE_STOCK, (45, 55, 70, 30), {"rule": ((15, 15, 15), 3)}, 14, COOL_BACKING, 4),
    ("white_on_narrow_dark_bed", WHITE_STOCK, (45, 55, 70, 30), {}, 14, (16, 16, 18), None),
])
def test_legitimate_cards_and_ordinary_narrow_backing_are_preserved(
    label, stock, margins, extra, backing, backing_col, exp_corners
):
    face = _card_face(stock, margins=margins, photo=True, **extra)
    im = _add_noise(ImageOps.expand(face, backing, backing_col), 2, 77) if backing else face
    reading = centering.measure_centering(im)
    assert reading is not None, label
    for side, expected in zip(("left", "right", "top", "bottom"), margins, strict=True):
        assert abs(getattr(reading, side) - expected) <= 2, f"{label} {side}: {reading}"
    res = condition.assess(im, None, 300)
    if exp_corners is not None:
        assert res.corners_seen == exp_corners, label


def test_legitimate_full_bleed_and_corner_wear_survive_on_narrow_backing():
    full_bleed = ImageOps.expand(_card_face((168, 45, 32), margins=(0, 0, 0, 0)), 14, COOL_BACKING)
    assert centering.measure_centering(full_bleed) is None
    fb_res = condition.assess(full_bleed, None, 300)
    assert fb_res.corners_seen == 4 and fb_res.corner_wear < 0.05

    worn_face = _card_face(WHITE_STOCK, margins=(45, 55, 70, 30), photo=True, rounded_r=12, corner_fill=COOL_BACKING)
    worn = ImageOps.expand(worn_face, 14, COOL_BACKING)
    reading = centering.measure_centering(worn)
    assert reading == centering.Centering(45, 55, 70, 30)
    res = condition.assess(worn, None, 300)
    assert res.corners_seen == 4 and res.corner_wear > 0.35 and res.grade <= 7


@pytest.mark.parametrize("side", ["front", "back"])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_partial_chromatic_artwork_is_not_an_inner_card(side, turn):
    from test_review_queue_freshness import _card_image

    # Three detected blue runs have different depths, but there is no
    # second physical edge, shadow, or complete inner border.
    image = _encode_jpeg(_card_image(side).rotate(turn, expand=True))
    assert centering.measure_centering(image) == centering.Centering(110, 110, 110, 110)
    reading = condition.assess(image, None, 600)
    assert reading.corners_seen == 4 and reading.corner_wear > 0


@pytest.mark.parametrize("mode", ["flat", "textured", "jpeg"])
@pytest.mark.parametrize("margin", [0, 8, 14, 24, 46])
@pytest.mark.parametrize("turn", [0, 90])
def test_cool_grey_paper_barely_distinct_from_scanner_backing(mode, margin, turn):
    from test_wide_scan_surround import page

    image = page(margin, mode, stock=(194, 209, 220), turn=turn)
    reading = centering.measure_centering(image)
    if not margin:
        expected = [30, 44, 54, 70] if mode == "jpeg" else [30, 45, 55, 70]
        assert reading and sorted([reading.left, reading.right, reading.top, reading.bottom]) == expected
        return
    assert reading is None
    checked = app_cards.measure_images([(image, None, False, 300)], 300)
    assert checked.get(scan_backing.PRINT_CONFLICT) == "front"
    assert not checked.get("centering_worst") and not checked.get("scan_grade")
    assert checked["corners_seen"] == "0"
