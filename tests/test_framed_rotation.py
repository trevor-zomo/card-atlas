"""A quarter turn moves the design's header, physical borders and scan start together."""

import pytest
from PIL import Image, ImageOps

from card_grading import app_cards, centering, condition, prices, scans, severity

BACKING = (198, 207, 215)
DARK = (10, 10, 10)
ORANGE = (235, 120, 30)
MARGINS = {"black": (30, 30, 215, 35), "colour": (45, 45, 165, 85)}
READERS = {"black": centering.measure_dark_framed, "colour": centering.measure_framed}


def scan(style, scale=1, *, shift=(0, 0), margins=None, rule=6, ink=DARK, split=525):
    """A 2.5 by 3.5 inch front and the visible backing around it, without orientation metadata."""
    left, right, top, bottom = margins or MARGINS[style]
    dx, dy = shift
    card = Image.new("RGB", (750, 1050), ink if style == "black" else ORANGE)
    if style == "colour":
        card.paste((60, 120, 220), (0, split, 750, 1050))
    x, y, x2, y2 = left + dx, top + dy, 750 - right + dx, 1050 - bottom + dy
    card.paste((250, 250, 250), (x, y, x2, y2))
    card.paste((150, 40, 40), (x + rule, y + rule, x2 - rule, y2 - rule))
    image = ImageOps.expand(card, 10, BACKING)
    return image.resize((770 * scale, 1070 * scale), Image.Resampling.NEAREST) if scale != 1 else image


def widths(c):
    return c.left, c.right, c.top, c.bottom


@pytest.mark.parametrize("style", MARGINS)
@pytest.mark.parametrize("dpi, ceiling", [(300, 9), (600, 10)])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_centered_header_rotates_without_moving_the_print_guides_or_lowering_the_grade(style, dpi, ceiling, turn):
    scale = dpi // 300
    image = scans.rotated_card(scan(style, scale), turn)
    left, right, top, bottom = (width * scale for width in MARGINS[style])
    expected = {0: (left, right, top, bottom), 90: (bottom, top, left, right),
                180: (right, left, bottom, top), 270: (top, bottom, right, left)}[turn]
    view, outline, _, look = condition.measure_boundary(image, dpi, "front", False)
    c = outline.centring
    assert c and c.framed and widths(c) == expected
    assert READERS[style](image) == c
    assert c._sides() == c._ends() == (left, right)
    assert c.left_right == c.top_bottom == "50/50"
    assert c.worst == pytest.approx(50)
    # A centered header does not establish a perfect grade on its own.
    assert severity.scan_ceiling({"front": look}, c, dpi, False) == 9
    reverse = scan("black" if style == "colour" else "colour", scale)
    _, _, _, back = condition.measure_boundary(scans.rotated_card(reverse, turn), dpi, "back", False)
    assert severity.scan_ceiling({"front": look, "back": back}, c, dpi, False) == ceiling
    inset = 10 * scale
    assert view["print_path"][0] == pytest.approx([inset + expected[0], inset + expected[2]], abs=.5)
    assert view["print_path"][2] == pytest.approx(
        [image.width - inset - expected[1], image.height - inset - expected[3]], abs=.5)


@pytest.mark.parametrize("style, shift", [("black", (6, -12)), ("colour", (9, -18))])
@pytest.mark.parametrize("turn, horizontal, vertical", [
    (0, "60/40", "30/70"), (90, "70/30", "60/40"), (180, "40/60", "70/30"), (270, "30/70", "40/60"),
])
def test_off_center_print_keeps_both_signed_ratios_through_scaling_and_combination(style, shift, turn,
                                                                                  horizontal, vertical):
    image = scans.rotated_card(scan(style, shift=shift), turn)
    c = centering.measure_centering(image)
    assert c and c.framed
    assert (c.left_right, c.top_bottom) == (horizontal, vertical)
    assert c.worst == pytest.approx(70)
    second = scans.rotated_card(scan(style, 2, shift=shift), turn)
    columns = app_cards.measure_images([(image, None, False, 300), (second, None, False, 600)], 300)
    assert (columns["centering_left_right"], columns["centering_top_bottom"]) == (horizontal, vertical)
    assert columns["centering_worst"] == "70"
    assert prices.scan_grade(columns) == 8


@pytest.mark.parametrize("style, margins, worst, ceiling", [
    ("black", (30, 30, 204, 51), 75.5, 6), ("colour", (36, 36, 180, 54), 85.5, 4),
])
def test_turning_a_frame_cannot_change_which_way_a_half_percent_rounds(style, margins, worst, ceiling):
    image = scan(style, margins=margins)
    for turn in (0, 90, 180, 270):
        c = centering.measure_centering(scans.rotated_card(image, turn))
        assert c and c.framed and c.worst == worst
        assert prices.centring_grade({"centering_worst": f"{c.worst:.0f}"}) == ceiling


@pytest.mark.parametrize("style", MARGINS)
@pytest.mark.parametrize("cut, clockwise, counterclockwise", [
    ("left", "top", "bottom"), ("right", "bottom", "top"), ("top", "right", "left"), ("bottom", "left", "right"),
])
def test_only_the_rotated_feed_edge_can_be_reconstructed(style, cut, clockwise, counterclockwise):
    image = scan(style)
    # Remove the backing and 12 pixels of stock on one side, leaving the entire white rule.
    crop = {"left": (22, 0, 770, 1070), "right": (0, 0, 748, 1070),
            "top": (0, 22, 770, 1070), "bottom": (0, 0, 770, 1048)}[cut]
    clipped = image.crop(crop)
    scans.mark_edge(clipped, cut)
    for turn, edge in ((90, clockwise), (270, counterclockwise)):
        turned = scans.rotated_card(clipped, turn)
        assert centering.scan_start_candidates(turned) == (edge,)
        view, outline, _, _ = condition.measure_boundary(turned, 300, "front", True)
        c = outline.centring
        assert c and c.framed and c.made_up == edge
        assert c == READERS[style](turned, edge)
        assert c.left_right == c.top_bottom == "50/50"
        whole = scans.rotated_card(image, turn)
        full = centering.measure_centering(whole)
        assert widths(c) == widths(full)
        assert centering.combined([c, full]) == full
        if style == "black":  # The scanner still sees backing on the marked edge of the complete scan.
            assert READERS[style](whole, edge) == full
        assert view["cut_edge"] == edge and not view["edges"][edge]
        assert view["corners_seen"] == 2 and view["print_path"] is None


@pytest.mark.parametrize("style", MARGINS)
def test_design_inference_is_disclosed_until_a_real_border_is_visible(style):
    whole = scan(style)
    clipped = whole.crop((22, 0, *whole.size))
    scans.mark_edge(clipped, "left")
    first = (clipped, None, True, 300)
    alone = app_cards.measure_images([first], 300)
    assert alone["centering_inferred"] == "left" and not alone.get("centering_cropped")
    review = app_cards.card_view({"card_id": "one", "front_file": "a.jpg", "dpi": "300"} | alone)["grade_review"]
    assert "inferred" in review["explanation"]["factors"][0]["detail"]
    assert review["ai_paused"]
    if alone.get("centering_conflict"):
        assert review["ceiling"] is None and review["explanation"]["factors"][0]["limit"] is None
        assert review["limiter"] == review["advice"]
    assert any("provisional" in text for text in review["warnings"])
    combined = app_cards.measure_images([first, (whole, None, False, 300)], 300)
    assert not combined.get("centering_inferred") and not combined.get("centering_cropped")


def test_tied_feed_edges_remain_distinct_after_turning_a_clipped_frame():
    # Both black sides touch the image, and no marker says which went into the feeder first.
    turned = scans.rotated_card(scan("black").crop((22, 0, 760, 1070)), 90)
    assert centering.scan_start_candidates(turned) == ("top", "bottom")
    first = centering.measure_centering(turned, "top")
    other = centering.measure_centering(turned, "bottom")
    assert (first.made_up, first.top_bottom) == ("top", "50/50")
    assert (other.made_up, other.top_bottom) == ("bottom", "30/70")
    assert first.left_right == other.left_right == "50/50"


def test_dark_ink_keeps_priority_when_both_designs_fit_the_geometry():
    # Lighter black ink also passes the colour detector's minimum brightness.
    image = scan("black", margins=(35, 35, 190, 60), ink=(45, 45, 45))
    for turn in (0, 90, 180, 270):
        turned = scans.rotated_card(image, turn)
        black = centering.measure_dark_framed(turned)
        colour = centering.measure_framed(turned)
        assert black and colour and black != colour
        assert centering.measure_centering(turned) == black


@pytest.mark.parametrize("turn", [90, 270])
def test_no_design_offset_without_supported_artwork_and_proportions(turn):
    for style in MARGINS:
        missing = scans.rotated_card(scan(style, rule=0), turn)
        assert READERS[style](missing) is None
        measured = centering.measure_centering(missing)
        assert measured is None or not measured.framed
        # A known feed side cannot restore a white line cropped out of the scan.
        clipped = scan(style).crop((10 + MARGINS[style][0] + 6, 0, 770, 1070))
        scans.mark_edge(clipped, "left")
        turned = scans.rotated_card(clipped, turn)
        assert centering.measure_centering(turned, centering.scan_start(turned)) is None
    # Four lines, but no distinct header. The wide black sides also require a sustained rule.
    symmetric = scans.rotated_card(scan("colour", margins=(45, 45, 125, 125)), turn)
    assert centering.measure_centering(symmetric) is None
    weak = scans.rotated_card(scan("black", margins=(37, 37, 215, 35), rule=1), turn)
    assert centering.measure_dark_framed(weak) is None


def test_plain_stock_does_not_acquire_a_design_offset_from_the_border_dimensions():
    card = Image.new("RGB", (750, 1050), (245, 245, 238))
    card.paste((150, 40, 40), (45, 165, 705, 965))
    image = ImageOps.expand(card, 10, BACKING)
    assert centering.measure_centering(image) == centering.Centering(45, 45, 165, 85)
    turned = centering.measure_centering(scans.rotated_card(image, 90))
    assert turned == centering.Centering(85, 165, 45, 45)
    assert turned.left_right == "34/66" and turned.worst == 66


@pytest.mark.parametrize("style", MARGINS)
@pytest.mark.parametrize("turn", [90, 270])
def test_inspection_exposes_real_widths_and_design_corrected_ratios(tmp_path, turn, style):
    from card_grading import app

    (tmp_path / "images").mkdir()
    # A consistent header runs through 60% of the 800-pixel picture.
    # The mid-paper split at 525 independently indicates the opposite end.
    image = scans.rotated_card(scan(style, 2, split=165 + 480), turn)
    image.save(tmp_path / "images/test.png", dpi=(600, 600))
    row = dict(card_id="Box-0001", batch="Box", front_file="images/test.png", dpi="600")
    app.write_catalogue(tmp_path, [], [row])
    api = app.CardApp(tmp_path, "", "")
    try:
        details = api.inspect_card(row["card_id"])
        assert details["measured"] and details["framed"] and "inferred_edge" not in details
        assert details["left_ratio"] == details["top_ratio"] == 50
        ends = [v * 2 for v in MARGINS[style][2:]]
        assert [details["left"], details["right"]] == (ends[::-1] if turn == 90 else ends)
    finally:
        api.close()
