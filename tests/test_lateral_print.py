"""Synthetic geometry controls for the optional lateral print comparison."""
import math
import random

import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading.lateral_print import _frame, compare_lateral_print

BED = (195, 206, 216)
WHITE = (243, 239, 224)
INK = (18, 33, 40)
BASE = dict(first_axis="short", second_axis="short", first_dpi=300, second_dpi=300, turns=0)


def _measure(a, b, **kwargs):
    options = BASE | kwargs
    return compare_lateral_print(_frame(a, options["first_dpi"], options["first_axis"]),
                                 _frame(b, options["second_dpi"], options["second_axis"]), options["turns"])


def original(*, shift=0, dx=0, dy=0, dpi=300, style="ordinary", left=34, right=34, seed=716, turned=False):
    # The picture and physical card move separately. All dimensions are at a reference 300 dpi.
    scale = dpi // 300
    stock = Image.new("RGB", (750, 1050), WHITE)
    marks = ImageDraw.Draw(stock)
    marks.rectangle((left, 42, 749-right, 1007), fill=INK)
    marks.rectangle((left+4, 46, 745-right, 1003), fill=WHITE)
    rng = random.Random(seed)
    if style != "blank":
        for _ in range(390):
            x, y = rng.randrange(102, 643) + shift, rng.randrange(130, 905)
            w, h = rng.randrange(3, 15), rng.randrange(3, 12)
            col = tuple(rng.randrange(8, 180) for _ in range(3))
            marks.rectangle((x, y, x+w, y+h), fill=col)
    if style == "wear":
        for x in (0, 749):
            for y in (0, 1049):
                marks.ellipse((x-4, y-6, x+4, y+6), fill=BED)
        for y in range(61, 968, 57):
            marks.rectangle((0, y, 2, y+1), fill=BED)
    page = Image.new("RGB", (1296, 1181), BED)
    x, y = 273+dx, 13+dy
    if style != "flat":
        # A diffuse neutral scanner shadow, separate from any abrupt rail or print.
        for u in range(80):
            tone = tuple(round(c * (1 - .30 * math.exp(-u / 12))) for c in BED)
            for start in (x - 1 - u, x + 750 + u):
                page.paste(tone, (start, 0, start + 1, page.height))
    if turned:
        stock = stock.transpose(Image.Transpose.ROTATE_180)
    page.paste(stock, (x, y))
    if style in ("shadow", "dark-shadow", "reverse-shadow"):
        for sign, start in ((-1, x-1), (1, x+750)):
            w = 13 if (sign == -1) != (style == "reverse-shadow") else 5
            for k in range(w):
                val = 44 if style == "dark-shadow" else round(111 + k * 77 / w)
                page.paste((val, val+2, val+4), (start+sign*k, y, start+sign*k+1, y+1050))
    if style == "dust":
        for _ in range(280):
            u, v = rng.randrange(page.width-3), rng.randrange(page.height-3)
            page.paste(INK, (u, v, u+2, v+2))
        page.paste((165, 172, 175), (711, 0, 713, 1181))
    if style == "left-obscured":
        page.paste(BED, (x-15, 0, x+95, page.height))
    if style == "right-obscured":
        page.paste(BED, (x+750-27, 0, x+750+28, page.height))
    if style == "partial-obstruction":
        page.paste(BED, (x-10, 255, x+49, 610))
    if style == "missing-backing":
        page.paste(WHITE, (0, 0, x+22, 1181))
    if scale != 1:
        page = page.resize((page.width*scale, page.height*scale), Image.Resampling.BICUBIC)
    page.info["dpi"] = (dpi, dpi)
    return page


@pytest.mark.parametrize("delta", [-13, 0, 11])
@pytest.mark.parametrize("turn", [0, 2])
def test_signed_shift_uses_stock_and_print_independently(delta, turn):
    a, b = original(), original(shift=delta, dx=21, dy=-21, dpi=600, turned=bool(turn))
    out = _measure(a, b, turns=turn, second_dpi=600)
    assert out is not None and out.occupied_cells >= 12
    assert out.offset_mm == pytest.approx(delta*25.4/300, abs=.08)
    reverse = _measure(b, a, turns=turn, first_dpi=600)
    assert reverse.offset_mm == pytest.approx(out.offset_mm if turn else -out.offset_mm, abs=.08)


@pytest.mark.parametrize("style", ["ordinary", "shadow", "reverse-shadow", "dust", "wear"])
def test_shifted_sheet_and_nuisances_keep_paper_relative_position(style):
    out = _measure(original(), original(dx=-22, dy=19, style=style))
    assert out is not None and abs(out.offset_mm) < .08


@pytest.mark.parametrize("style", ["left-obscured", "right-obscured", "partial-obstruction", "missing-backing",
                                   "dark-shadow", "blank"])
def test_missing_side_or_unreliable_stock_does_not_report_a_number(style):
    assert _measure(original(), original(style=style)) is None


def test_swapping_printed_border_widths_does_not_move_the_picture():
    out = _measure(original(left=18, right=51), original(left=51, right=18))
    assert out is not None and abs(out.offset_mm) < .08


def test_repeated_clipping_and_different_scanner_placement_do_not_move_picture_relative_to_paper():
    page = original()
    shifted = page.crop((21, 23, page.width-62, page.height-72))
    out = _measure(page, shifted)
    assert out is not None and abs(out.offset_mm) < .08
    assert _measure(page, page.crop((269, 13, 1032, 1063))) is None


@pytest.mark.parametrize("options", [{"turns": 1}, {"turns": 3}, {"turns": 2}, {"turns": None}, {"turns": False},
                                      {"first_axis": "long"}, {"second_axis": "unknown"}, {"first_dpi": 599},
                                      {"first_dpi": 600}, {"second_dpi": 0}])
def test_unsupported_axis_scale_and_bad_registration_abstain(options):
    assert _measure(original(), original(), **options) is None


def test_other_picture_or_mirror_cannot_substitute_for_verified_alignment():
    original_face = original()
    assert _measure(original_face, original(seed=19)) is None
    assert _measure(original_face, ImageOps.mirror(original_face)) is None
    assert _measure(original_face, original_face.convert("L")) is None


def test_user_rotation_of_complete_raster_with_large_trailing_gutter_abstains():
    # A reoriented raw file changes the paper origin. It is not an original opposite-feed frame.
    first = original()
    assert _measure(first, first.transpose(Image.Transpose.ROTATE_180), turns=2) is None


@pytest.mark.parametrize("colour", [(42, 43, 46), (0, 0, 0), (98, 97, 81), (202, 210, 217), (172, 172, 172)])
@pytest.mark.parametrize("inside", [False, True])
def test_alternating_colour_or_shadow_strips_cannot_mimic_a_large_shift(colour, inside):
    a, b = original(), original()
    a.paste(colour, (273, 13, 285, 1063) if inside else (261, 13, 273, 1063))
    b.paste(colour, (1011, 13, 1023, 1063) if inside else (1023, 13, 1035, 1063))
    result = _measure(a, b)
    assert result is None or abs(result.offset_mm) < .08


def test_no_independent_exterior_darkening_means_no_quantitative_result():
    assert _measure(original(style="flat"), original(style="flat", shift=12)) is None
