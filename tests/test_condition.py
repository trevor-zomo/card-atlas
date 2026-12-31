import math
import threading

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

pytest.importorskip("cv2")

from card_grading import app, centering, condition, defects, prices, rgb, scans  # noqa: E402

BACKING = (198, 207, 215)
BORDER = (245, 245, 238)


def scan_of(card, margin=14):
    """A card as the feeder scans it: in front of the scanner's bluish backing, which shows around it."""
    scan = Image.new("RGB", (card.width + 2 * margin, card.height + 2 * margin), BACKING)
    scan.paste(card, (margin, margin))
    return scan


def make_card(border=BORDER, size=(750, 1050)):
    card = Image.new("RGB", size, border)
    card.paste((150, 40, 40), (40, 40, size[0] - 40, size[1] - 40))
    return card


def test_duplex_work_stays_serial_for_large_or_shared_images(monkeypatch):
    front, back = make_card(), make_card()
    owner = threading.get_ident()

    def identify_thread(side, image):
        return threading.get_ident()

    assert rgb.process_sides(front, None, identify_thread) == {"front": owner}
    assert rgb.process_sides(front, front, identify_thread) == {"front": owner, "back": owner}
    result = rgb.process_sides(front, back, identify_thread)
    assert list(result) == ["front", "back"] and result["front"] == owner and result["back"] != owner
    monkeypatch.setattr(rgb, "MAX_PARALLEL_PIXELS", front.width * front.height - 1)
    assert rgb.process_sides(front, back, identify_thread) == {"front": owner, "back": owner}


def test_duplex_assessment_preserves_mixed_resolution_evidence_and_order(monkeypatch):
    front, back = scan_of(make_card()), scan_of(make_card(border=(180, 135, 85)))
    scans = [(front, None, True, None, 300), (front.resize((1556, 2156)), back.resize((1556, 2156)), True, None, 600),
             (front, back, True, None, 300)]
    edges = [("top", ""), ("bottom", "top"), ("top", "bottom")]
    parallel = condition.assess_scans(scans, feed_edges=edges)
    monkeypatch.setattr(rgb, "MAX_PARALLEL_PIXELS", 0)
    serial = condition.assess_scans(scans, feed_edges=edges)
    assert parallel == serial and parallel.front_centrings == serial.front_centrings
    assert len(parallel.front_centrings) == 3 and parallel.back_corners_seen is not None


def rounded(scan, corners, radius, margin=14):
    """The scan of a card whose corners are rounded with a radius (pixels): the backing shows where card was."""
    draw = ImageDraw.Draw(scan)
    width, height = scan.size
    for corner in corners:
        left, top = "left" in corner, "top" in corner
        x, y = (margin if left else width - margin - radius), (margin if top else height - margin - radius)
        cut = Image.new("L", (radius, radius), 255)
        centre = (radius if left else 0, radius if top else 0)
        ImageDraw.Draw(cut).ellipse((centre[0] - radius, centre[1] - radius, centre[0] + radius - 1,
                                     centre[1] + radius - 1), fill=0)
        scan.paste(BACKING, (x, y), cut)
    del draw
    return scan


def test_a_card_with_nothing_wrong_looks_like_a_ten_as_far_as_the_scan_shows():
    found = condition.assess(scan_of(make_card()), scan_of(make_card()), dpi=600)
    assert found.grade == 10 and found.corner_wear < 0.05 and found.notes == () and found.corners_seen == 4
    assert found.columns()["condition_grade"] == "10" and float(found.columns()["corner_wear"]) < 0.05
    assert found.columns()["corners_seen"] == "4" and list(found.columns()) == condition.CONDITION_COLUMNS
    # ... which a scan of 300 dpi cannot tell from a 9
    coarse = condition.assess(scan_of(make_card()), None, dpi=300)
    assert coarse.grade == 9 and "cannot tell a 10 from a 9" in coarse.notes[-1]


def test_worn_corners_limit_the_grade():
    # a corner rounded with a radius of 0.68 mm (8 pixels) is worn back 0.41 times that
    one = condition.assess(rounded(scan_of(make_card()), ["top-left"], 8), None, dpi=300)
    assert one.corner_wear == pytest.approx(0.28, abs=0.05)
    assert one.notes[0].startswith("front top-left corner worn back 0.")
    # one corner may be a step worse than the others; two worn corners are what they are
    two = condition.assess(rounded(scan_of(make_card()), ["top-left", "bottom-right"], 8), None, dpi=300)
    assert (one.grade, two.grade) == (7, 6)
    # the back counts as the front does
    back = condition.assess(scan_of(make_card()), rounded(scan_of(make_card()), ["top-left", "top-right"], 8), 300)
    assert back.grade == 6 and back.notes[0].startswith("back top-")
    # a corner that is gone is a low grade, however good the rest
    gone = condition.assess(rounded(scan_of(make_card()), ["bottom-left", "top-right"], 40), None, dpi=300)
    assert gone.grade == condition.LOWEST_GRADE


def test_a_discoloured_corner_is_not_a_worn_one():
    scan = scan_of(make_card())
    scan.paste((222, 190, 150), (scan.width - 14 - 16, scan.height - 14 - 16, scan.width - 14, scan.height - 14))
    found = condition.assess(scan, None, dpi=300)
    assert found.corner_wear < 0.05                                             # the card is all there
    assert found.grade < 10 and "front bottom-right corner discoloured" in found.notes


def test_a_card_whose_outline_cannot_be_told_gets_no_estimate():
    # a border of the backing's colour, and a card that fills its image: nothing shows where the card ends
    for image in (scan_of(make_card(border=(200, 206, 214))), make_card()):
        found = condition.assess(image, None, dpi=300)
        assert found.grade is None and found.columns()["condition_grade"] == ""
        assert found.columns()["corners_seen"] == "0"                          # it was measured: none was seen
    # a back that cannot be looked at leaves the front's estimate standing, and says so
    found = condition.assess(scan_of(make_card()), make_card(), dpi=600)
    assert found.grade == 9 and found.notes == ("the back could not be looked at",)
    assert condition.assess(scan_of(make_card()), make_card(), dpi=300).grade == 9


def test_the_condition_goes_into_what_grading_is_judged_by(tmp_path):
    card = {"price_ungraded": "2.00", "price_psa8": "9.00", "price_psa9": "19.00", "price_psa10": "148.00",
            "centering_worst": "52", "condition_grade": "10"}
    assert prices.scan_grade(card) == 10 and prices.long_shot(card) == (10, 148.0)
    worn = card | {"condition_grade": "8"}
    assert prices.scan_grade(worn) == 8 and prices.judged_grade(worn) == (8, 9.0) and prices.long_shot(worn) is None
    assert prices.scan_grade(card | {"condition_grade": "10", "centering_worst": "68"}) == 8   # the centring counts too
    assert prices.scan_grade({}) is None

    # the app measures it with the centring, and tells the page what the card looks like
    (tmp_path / "images").mkdir()
    rounded(scan_of(make_card()), ["top-left", "top-right"], 10).save(tmp_path / "images" / "front.jpg", quality=95)
    row = {"card_id": "box01-0001", "front_file": "images/front.jpg", "back_file": "", "dpi": "300"}
    app.measure_centering(tmp_path, [row])
    # (saved as a JPEG the corners read a little softer than drawn)
    assert row["centering_worst"] and row["condition_grade"] in ("6", "7")
    assert "corner worn back" in row["condition_note"]
    assert app.card_view(row)["scan_grade"] == row["condition_grade"]


def framed_card(shift=0, size=(750, 1050)):
    """A front as 1975 Topps has it: a border of two colours and a white line around the picture, with more of
    the border above the picture than below it. ``shift`` moves the picture to the right (pixels)."""
    card = Image.new("RGB", size, (235, 120, 30))
    card.paste((60, 120, 220), (0, size[1] // 2, size[0], size[1]))
    left, top, right, bottom = 45 + shift, 165, size[0] - 45 + shift, size[1] - 85
    card.paste((250, 250, 250), (left, top, right, bottom))
    card.paste((60, 110, 70), (left + 6, top + 6, right - 6, bottom - 6))
    return card


def test_a_border_of_two_colours_is_measured_to_the_white_line_around_the_picture():
    from card_grading import centering
    centred = centering.measure_centering(scan_of(framed_card()))
    # more above the picture than below it is how the design is: that is no fault of the centring
    assert (centred.left_right, centred.top_bottom, round(centred.worst)) == ("50/50", "50/50", 50)
    assert centering.measure_centering(scan_of(framed_card(shift=10))).left_right == "61/39"
    # a border of two colours without such a line is not measured
    plain = Image.new("RGB", (750, 1050), (235, 120, 30))
    plain.paste((60, 120, 220), (0, 525, 750, 1050))
    assert centering.measure_centering(scan_of(plain)) is None

    # the scan began 12 pixels into the card: the border on that side is what the design leaves for it
    scan = scan_of(framed_card())
    begun_late = scan.crop((14 + 12, 0, scan.width, scan.height))
    assert centering.scan_start(begun_late) == "left"
    assert centering.measure_centering(begun_late).left_right == "42/58"                    # as it is seen
    made_up = centering.measure_centering(begun_late, "left")
    assert (made_up.left_right, made_up.made_up) == ("50/50", "left")


def test_a_card_with_a_border_of_two_colours_is_looked_at_by_its_colour():
    clean = condition.assess(scan_of(framed_card()), scan_of(make_card()), dpi=600)
    assert clean.grade == 10 and clean.corner_wear < 0.05
    worn = condition.assess(rounded(scan_of(framed_card()), ["top-right"], 8), None, dpi=300)
    assert worn.corner_wear == pytest.approx(0.28, abs=0.06) and "front top-right corner worn back" in worn.notes[0]
    # where the colour is gone and the grey card shows, the corner is discoloured, not worn
    chipped = scan_of(framed_card())
    chipped.paste((190, 186, 180), (14 + 4, 14 + 4, 14 + 16, 14 + 16))
    found = condition.assess(chipped, None, dpi=300)
    assert any("top-left corner discoloured" in note for note in found.notes) and found.corner_wear < 0.1

    # a card whose scan did not show the edge that went in first: that edge's corners are left out, however
    # worn, and with two corners unseen the card is no 10
    scan = rounded(scan_of(framed_card()), ["top-left", "bottom-left"], 12)
    begun_late = scan.crop((14 + 12, 0, scan.width, scan.height))
    seen = condition.assess(begun_late, None, dpi=600, cut_off=True)
    assert seen.grade == 9 and seen.notes == (condition.NOTE_CUT_OFF,)


def test_no_estimate_without_the_centring_of_the_front():
    assert prices.scan_grade({"condition_grade": "10"}) is None
    assert prices.scan_grade({"condition_grade": "10", "centering_worst": "52"}) == 10


def test_two_scans_of_a_card_show_what_one_does_not():
    from card_grading import centering
    # a card with a worn corner at its left, which went in left edge first, and then once more the other way round
    scan = rounded(scan_of(framed_card(shift=6)), ["top-left"], 10)
    first = scan.crop((14 + 12, 0, scan.width, scan.height))
    second = scan.crop((0, 0, scan.width - 14 - 12, scan.height))
    alone = condition.assess(first, None, dpi=600, cut_off=True)
    assert alone.grade == 9 and alone.notes == (condition.NOTE_CUT_OFF,)             # the worn corner was not seen
    both = condition.assess_scans([(first, None, True, None), (second, None, True, None)], dpi=600)
    assert both.grade < 9 and "front top-left corner worn back" in both.notes[0]
    assert both.notes[-1] == "seen in 2 scans" and condition.NOTE_CUT_OFF not in both.notes
    # ... and the borders are as they are seen, each in the scan that shows it: nothing is made up
    borders = centering.combined([centering.measure_centering(image, centering.scan_start(image))
                                  for image in (first, second)])
    assert (borders.left_right, borders.made_up) == ("57/43", "")
    # the same way round twice shows no more than once
    assert condition.assess_scans([(first, None, True, None)] * 2, dpi=600).notes == (condition.NOTE_CUT_OFF,)
    # a second look at half the resolution counts as well: its borders are brought to the pixels of the first
    half = second.resize((second.width // 2, second.height // 2))
    mixed = condition.assess_scans([(first, None, True, None), (half, None, True, None, 300)], dpi=600)
    assert "front top-left corner worn back" in mixed.notes[0] and condition.NOTE_CUT_OFF not in mixed.notes
    assert abs(centering.measure_centering(half, "right").scaled(2).top
               - centering.measure_centering(second, "right").top) <= 2


def test_a_side_beyond_which_nothing_shows_is_not_looked_at():
    from card_grading import centering
    # the crop ends at the card's right edge: its right corners would be the image's own, however they look
    scan = rounded(scan_of(framed_card()), ["top-right"], 12)
    tight = scan.crop((0, 0, scan.width - 14, scan.height))
    found = condition.assess(tight, None, dpi=600)
    # the left corners, which are sharp: nothing is found, and with two corners unseen the card is no 10
    assert (found.grade, found.corners_seen) == (9, 2)
    assert found.notes == ("only 2 of the front's 4 corners were seen",)
    assert condition.assess(scan, None, dpi=600).grade < 9                           # with the backing beyond it: worn
    # two colours that are much alike are still a border of two colours, when the design is the framed one
    alike = framed_card()
    alike.paste((60, 190, 40), (0, 0, 750, 525))
    alike.paste((80, 170, 30), (0, 525, 750, 1050))
    alike.paste((250, 250, 250), (45, 165, 705, 965))
    alike.paste((60, 110, 70), (51, 171, 699, 959))
    assert centering.measure_centering(scan_of(alike)).framed
    assert condition.assess(rounded(scan_of(alike), ["top-left"], 10), None, dpi=600).notes[0].startswith(
        "front top-left corner worn back")


def test_a_border_that_the_scan_all_but_missed_is_made_up_from_the_others():
    from card_grading import centering
    # the picture sits far to the left, and the scan began where the border ends: nothing of it is seen
    scan = scan_of(framed_card(shift=-30))
    begun_late = scan.crop((14 + 14, 0, scan.width, scan.height))
    assert centering.measure_centering(begun_late) is None                           # no border on that side
    made_up = centering.measure_centering(begun_late, "left")
    assert (made_up.left_right, made_up.made_up) == ("17/83", "left")
    # the white line around the picture is bare card, which has yellowed on some cards: it is still that line
    yellowed = framed_card()
    yellowed.paste((228, 222, 200), (45, 165, 705, 965))
    yellowed.paste((60, 110, 70), (51, 171, 699, 959))
    assert centering.measure_centering(scan_of(yellowed)).left_right == "50/50"


def test_no_estimate_without_a_corner():
    assert prices.scan_grade({"centering_worst": "52"}) is None
    assert prices.scan_grade({"centering_worst": "52", "condition_grade": "9"}) == 9


def test_shared_colour_measurements_keep_signed_cast_and_backing_threshold():
    from card_grading.centering import BorderAnalysis

    pixels = np.array([[[255, 0, 0], [0, 0, 255], [160, 160, 167], [161, 161, 167], [0, 0, 0]]], dtype=np.uint8)
    face = BorderAnalysis(pixels)
    assert face.blue.tolist() == [[-255, 255, 7, 6, 0]]
    field, marks, surround = condition._colour_fields(face)
    assert all(array.dtype == np.float32 for array in (field, marks, surround))
    # A neutral cast just over the threshold is backing. At the threshold it is a mark.
    assert marks.tolist() == [[0, 0, 0, 2 * condition.TOLERANCE, 0]]
    assert surround.tolist() == [[0, 0, 255, 0, 255]]
    assert field[0, 0] == field[0, 1] == 0 and field[0, -1] == 255


def test_colour_lookup_preserves_float32_fields_and_does_not_write_through_a_rotated_view():
    red, blue = np.indices((256, 256), dtype=np.uint8)
    pixels = np.rot90(np.stack((red, np.minimum(red, blue), blue), axis=-1))
    initial = pixels.copy()
    fast = centering.BorderAnalysis(pixels)
    # Wide samples go through the independent per-pixel arithmetic.
    direct = centering.BorderAnalysis(pixels.astype(np.int16))
    for calculate in (condition._colour_fields, lambda face: condition._dark_ink_fields(face, 63.5)):
        for actual, expected in zip(calculate(fast), calculate(direct), strict=True):
            assert actual.dtype == expected.dtype == np.float32
            assert actual.shape == pixels.shape[:2]
            assert actual.tobytes() == expected.tobytes()
    np.testing.assert_array_equal(pixels, initial)


def test_measure_each_face_once_even_when_the_front_has_no_measurable_border(monkeypatch):
    from card_grading import app_cards, boundary, centering

    front = Image.new("RGB", (500, 700), "black")
    back = scan_of(make_card(size=(500, 700)))
    alignment = boundary.measurement_plan
    measure = centering.BorderAnalysis.measure
    aligned, measured = [], []

    def count_plan(image, clipped):
        aligned.append(image)
        return alignment(image, clipped)

    def count_border(face, start):
        measured.append(face.pixels.shape)
        return measure(face, start)

    monkeypatch.setattr(boundary, "measurement_plan", count_plan)
    monkeypatch.setattr(centering.BorderAnalysis, "measure", count_border)
    row = app_cards.measure_images([(front, back, False, 300)], 300)
    # The two faces can start in either order, but each must be processed exactly once.
    assert sorted(map(id, aligned)) == sorted((id(front), id(back)))
    assert sorted(measured) == [(700, 500, 3), (728, 528, 3)]
    assert "centering_worst" not in row and row["corners_seen"] == "0"


def test_printed_borders_survive_missing_stock_and_remain_in_each_scans_native_pixels():
    from card_grading import app_cards, centering

    first = make_card(size=(500, 700))
    fine = first.resize((1000, 1400), Image.Resampling.NEAREST)
    blank = Image.new("RGB", (500, 700), "black")
    scans = [(first, None, False, None, 300), (blank, None, False, None, 300), (fine, None, False, None, 600)]
    assessed = condition.assess_scans(scans, 300)
    assert assessed.front_centrings == (centering.Centering(40, 40, 40, 40), None,
                                       centering.Centering(80, 80, 80, 80))
    assert assessed.grade is None and assessed.corners_seen == 0
    row = app_cards.measure_images([(front, back, cut, dpi) for front, back, cut, _, dpi in scans], 300)
    assert row["centering_worst"] == "50" and not row["condition_grade"]


def test_edge_support_is_local_to_each_corner():
    # The top edge crosses the scan boundary. Its left corner is visible and
    # its right corner is cut off even though they share a fitted line.
    tilted = scan_of(make_card(), 20).rotate(1, Image.Resampling.BICUBIC, fillcolor=BACKING)
    scan = tilted.crop((0, 20, tilted.width, tilted.height))
    _, look = condition._look(scan, 300, "front", None)
    assert set(look.wear) == {"top-left", "bottom-left", "bottom-right"}
    view = condition.inspect_boundary(scan, 300, "front")
    assert view["corners_seen"] == 3
    assert view["corners"]["tr"] == {"point": None, "wear_mm": None, "reason": "no_backing"}
    # Stop the line at the visible end of the sloping edge.
    assert view["edges"]["top"][0][0] == view["corners"]["tl"]["point"]
    assert view["edges"]["top"][-1][-1][0] < scan.width / 2
    assert condition.assess(scan, dpi=600).grade <= 9
    flipped = scan.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    _, look = condition._look(flipped, 300, "front", None)
    assert set(look.wear) == {"top-right", "bottom-left", "bottom-right"}


def test_boundary_view_uses_the_condition_measurements_in_original_image_coordinates():
    scan = rounded(scan_of(make_card()), ["top-left"], 8)
    view = condition.inspect_boundary(scan, 300, "front")
    assert (view["width"], view["height"]) == scan.size
    assert view["corners_seen"] == 4 and view["cut_edge"] is None
    assert view["cut_edge_candidates"] == []
    assert view["corners"]["tl"]["wear_mm"] == pytest.approx(condition.assess(scan, dpi=300).corner_wear, abs=0.0005)
    assert view["corners"]["tl"]["point"] == pytest.approx([14, 14], abs=0.1)
    assert view["corners"]["br"]["point"] == pytest.approx([764, 1064], abs=0.1)
    for edge, first, last in (("top", "tl", "tr"), ("bottom", "bl", "br"),
                              ("left", "tl", "bl"), ("right", "tr", "br")):
        path, = view["edges"][edge]
        assert path[0] == view["corners"][first]["point"]
        assert path[-1] == view["corners"][last]["point"]


@pytest.mark.parametrize("angle", [-4.1, 5.8])
def test_deskew_reprojects_corners_edges_and_frame_onto_the_original(angle):
    card = make_card()
    scan = scan_of(card).rotate(-angle, Image.Resampling.BICUBIC, expand=True, fillcolor=BACKING)
    view = condition.inspect_boundary(scan, 300, "front")
    assert (view["width"], view["height"]) == scan.size
    assert view["deskewed"] and view["tilt_deg"] == pytest.approx(angle, abs=0.05)
    assert view["corners_seen"] == condition.assess(scan).corners_seen == 4
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def expected(x, y):
        return scan.width / 2 + x * c - y * s, scan.height / 2 + x * s + y * c

    tl = view["corners"]["tl"]["point"]
    assert tl == pytest.approx(expected(-375, -525), abs=0.6)
    assert view["edges"]["top"][0][0] == view["edges"]["left"][0][0] == tl
    assert view["print_path"][0] == pytest.approx(expected(-335, -485), abs=0.8)
    assert view["print_path"][2] == pytest.approx(expected(335, 485), abs=0.8)
    assert view["print_path"][-1] == view["print_path"][0]
    flagged = condition.inspect_boundary(scan, 300, "front", cut_off=True)
    assert flagged["tilt_deg"] is None and flagged["corners_seen"] <= 2
    assert not flagged["edges"][flagged["cut_edge"]]


def test_measurable_tilt_with_too_little_backing_is_preview_only():
    scan = scan_of(make_card(), 10).rotate(-0.8, Image.Resampling.BICUBIC, fillcolor=BACKING)
    view = condition.inspect_boundary(scan, 300, "front")
    assert view["tilt_deg"] == pytest.approx(0.8, abs=0.05)
    assert not view["deskewed"] and view["corners_seen"] == 4
    assert view["corners"]["tl"]["point"] == pytest.approx([17.36, 4.82], abs=0.5)


def test_boundary_view_follows_the_feed_edge_when_the_scan_turns():
    scan = scan_of(make_card())
    cut = scan.crop((14, 0, scan.width, scan.height))
    rotated = cut.transpose(Image.Transpose.ROTATE_270)
    for image, edge, tips in [(cut, "left", ("tl", "bl")), (rotated, "top", ("tl", "tr"))]:
        view = condition.inspect_boundary(image, 300, "back", cut_off=True)
        assert view["cut_edge"] == edge and view["edges"][edge] == []
        assert view["cut_edge_candidates"] == [edge]
        assert view["corners_seen"] == 2
        for tip in tips:
            assert view["corners"][tip] == {"point": None, "wear_mm": None, "reason": "leading_edge"}


@pytest.mark.parametrize("color", [(0, 0, 0), (18, 18, 18), (205, 30, 90)])
def test_feed_edge_ties_are_visible_without_changing_the_edge_used_for_grading(color):
    from card_grading import centering
    # Both ends of this crop have identical evidence, whether it is black fill,
    # dark fill or saturated stock. The existing grader breaks the tie by order.
    scan = scan_of(make_card(border=color))
    tight = scan.crop((14, 0, scan.width - 14, scan.height))
    for image, pair in ((tight, ["left", "right"]),
                        (tight.transpose(Image.Transpose.ROTATE_90), ["top", "bottom"])):
        view = condition.inspect_boundary(image, 300, "front", cut_off=True)
        assert view["cut_edge_candidates"] == pair
        assert view["cut_edge"] == centering.scan_start(image) == pair[0]
        assert view["edges"][pair[0]] == []
        assert condition.inspect_boundary(image, 300, "front")["cut_edge_candidates"] == []


def test_boundary_view_does_not_treat_the_scan_frame_as_the_card():
    for scan, reason in [(make_card(), "no_outline"), (Image.new("RGB", (50, 50)), "too_small")]:
        view = condition.inspect_boundary(scan, 300, "front")
        assert view["corners_seen"] == 0 and not any(view["edges"].values())
        assert all(tip == {"point": None, "wear_mm": None, "reason": reason} for tip in view["corners"].values())


def _narrow_paper_front(scale=1, *, top=0):
    # The feeder shadow occupies more of the crop on the sides than on the
    # bottom. The fixed colour sample crosses the printed rule at the ends.
    card = Image.new("RGB", (750, 1050), (254, 254, 251))
    card.paste((31, 24, 18), (22, 17, 720, 1022))
    card.paste((247, 142, 53), (25, 20, 717, 1019))
    scan = ImageOps.expand(card, (16, top, 18, 9), fill=(183, 188, 194))
    scan = scan.resize((scan.width * scale, scan.height * scale), Image.Resampling.NEAREST)
    scans.mark_edge(scan, "top")
    return scan


@pytest.mark.parametrize("scale", [1, 2])
def test_white_stock_beside_a_printed_rule_uses_the_paper_not_the_ink(scale):
    scan = _narrow_paper_front(scale)
    dpi = 300 * scale
    view, outline, _, look = condition.measure_boundary(scan, dpi, "front", True)
    assert outline.border_kind == "plain"
    assert look.centring == centering.Centering(22 * scale, 30 * scale, 17 * scale, 28 * scale, cropped="top")
    assert centering.measure_centering(scan, "top") == look.centring
    assert view["corners_seen"] == 2
    for name in ("tl", "tr"):
        assert view["corners"][name]["reason"] == "leading_edge"
    for name, x in (("bl", 16), ("br", 766)):
        assert view["corners"][name]["point"] == pytest.approx([x * scale, 1050 * scale], abs=0.6)
        assert view["corners"][name]["wear_mm"] < .05
    assert condition.assess(scan, dpi=dpi, cut_off=True).corners_seen == 2


def test_white_stock_requires_actual_backing_on_each_nonexcluded_side():
    scan = _narrow_paper_front()
    # Nothing at row zero can validate a missing side without a known feed edge.
    assert centering.measure_centering(scan) is None
    assert centering.measure_centering(scan, "left") is None
    # A white stripe inside a coloured border is not the outside of the paper.
    ink = scan.copy()
    ink.paste((225, 42, 24), (16, 0, 24, 1050))
    assert centering.measure_centering(ink, "top") is None
    tight = scan.crop((16, 0, scan.width, scan.height))
    for image in (tight, ImageOps.expand(tight, (16, 0, 0, 0), fill="black")):
        assert centering.measure_centering(image, "top") is None


def test_narrow_white_stock_preserves_wear_and_rotation_of_the_excluded_edge():
    full = _narrow_paper_front(top=9)
    ImageDraw.Draw(full).polygon([(16, 1058), (16, 1048), (26, 1058)], fill=(183, 188, 194))
    view = condition.inspect_boundary(full, 300, "front")
    assert view["corners_seen"] == 4
    assert view["corners"]["bl"]["wear_mm"] > .6
    assert view["corners"]["br"]["wear_mm"] < .05

    # The same side of the paper is still unobserved after the image is turned upright.
    turned = scans.rotated_card(_narrow_paper_front(), 180)
    reverse = condition.inspect_boundary(turned, 300, "front", cut_off=True)
    assert reverse["cut_edge"] == "bottom" and reverse["corners_seen"] == 2
    assert all(reverse["corners"][tip]["reason"] == "leading_edge" for tip in ("bl", "br"))
    assert reverse["corners"]["tl"]["point"] == pytest.approx([18, 9], abs=.6)
    assert reverse["corners"]["tr"]["point"] == pytest.approx([768, 9], abs=.6)


def test_corner_shape_survives_missing_printed_frame_without_claiming_a_clean_grade():
    # Two colours, no white picture frame to measure centering against.
    card = Image.new("RGB", (500, 700), (235, 50, 35))
    card.paste((245, 185, 2), (0, 350, 500, 700))
    full = scan_of(card)
    clean = condition.assess(full, dpi=600)
    assert clean.corners_seen == 4 and clean.grade is None and clean.marks is None
    assert "printed border" in clean.notes[0]
    damaged = condition.assess(rounded(full, ["top-left"], 10), dpi=300)
    assert damaged.corners_seen == 4 and damaged.grade <= 7
    assert damaged.corner_wear == pytest.approx(0.35, abs=0.07)
    assert damaged.marks is None
    assert condition.assess(card, dpi=600).corners_seen == 0


def test_tinted_backing_is_not_a_missing_corner():
    scan = scan_of(framed_card())
    # The final row of backing picks up the colour of the adjacent ink.
    scan = scan.crop((0, 12, scan.width, scan.height))
    scan.paste((197, 198, 192), (14, 1, scan.width - 14, 2))
    found = condition.assess(scan, dpi=300)
    assert found.corners_seen == 4
    # No backing at all means the top corners are unknown.
    tight = scan.crop((0, 2, scan.width, scan.height))
    assert condition.assess(tight, dpi=300).corners_seen == 2


def test_two_colour_mini_recovers_tips_only_where_narrow_tinted_backing_is_supported():
    card = Image.new("RGB", (675, 938), (240, 48, 140))
    card.paste((253, 235, 35), (0, 469, 675, 938))
    scan = ImageOps.expand(card, (3, 6, 3, 6), fill=(161, 146, 141))
    view = condition.inspect_boundary(scan, 300, "front")
    assert set(view["recovered"]) == {"tl", "tr", "bl", "br"}
    tip = defects.inspect(scan, 300, "front")["defects"]["corner_analysis"]["tl"]
    assert "recovered" in tip["flags"] and "no_color" in tip["flags"] and tip["confidence"] != "high"
    assert view["corners"]["tl"]["point"] == pytest.approx([3, 6], abs=0.2)
    assert view["corners"]["br"]["point"] == pytest.approx([678, 944], abs=0.2)
    assert min(view["edge_support_pct"].values()) > 90 and min(view["corner_support_pct"].values()) > 90
    assert condition.assess(scan).corners_seen == 4
    # A wrong physical size, a cut through the paper, or black warp fill cannot
    # justify extending the edge through unobserved pixels.
    assert not condition.inspect_boundary(scan, 600, "front")["recovered"]
    cropped = scan.crop((3, 0, scan.width, scan.height))
    for clipped in (cropped, ImageOps.expand(cropped, (3, 0, 0, 0))):
        view = condition.inspect_boundary(clipped, 300, "front")
        assert set(view["recovered"]) == {"tr", "br"}
        assert all(view["corners"][code]["point"] is None for code in ("tl", "bl"))
    flagged = condition.inspect_boundary(scan, 300, "front", cut_off=True)
    assert len(flagged["recovered"]) == 2 and flagged["corners_seen"] == 2
    # The same two local left tips now conflict with the edge across the body.
    # A convincing colour change alone must not unlock these measurements.
    broken = scan.copy()
    broken.paste(BACKING, (0, 180, 11, 790))
    view = condition.inspect_boundary(broken, 300, "front")
    assert set(view["recovered"]) == {"tr", "br"}
    assert view["corners"]["tl"]["reason"] == view["corners"]["bl"]["reason"] == "unstable"
    assert condition.assess(broken).corners_seen == 2


def black_framed_card(shift=0, vertical_shift=0, white_header=False, size=(750, 1050)):
    """A front as 1971 Topps has it: a black border with a taller top header and a white inner frame."""
    card = Image.new("RGB", size, (4, 4, 6))
    left, right = 30 + shift, size[0] - 30 + shift
    top, bottom = 215 + vertical_shift, size[1] - 35 + vertical_shift
    if white_header:
        # Simulated white team letters ("CARDS" / "BREWERS") covering ~60% of the middle of the top header
        for x in range(180, 560, 75):
            card.paste((248, 248, 246), (x, 50, x + 52, 120))
    card.paste((250, 250, 248), (left, top, right, bottom))
    card.paste((60, 110, 70), (left + 8, top + 8, right - 8, bottom - 8))
    return card


def test_a_black_border_with_a_white_frame_is_measured_like_1971_topps():
    from card_grading import centering
    centred = centering.measure_centering(scan_of(black_framed_card()))
    assert centred is not None and centred.framed
    assert (centred.left_right, centred.top_bottom, round(centred.worst)) == ("50/50", "50/50", 50)
    # white header text (e.g. "CARDS") does not trigger the top white frame early
    with_text = centering.measure_centering(scan_of(black_framed_card(white_header=True)))
    assert (with_text.left_right, with_text.top_bottom) == ("50/50", "50/50")
    assert centering.measure_centering(scan_of(black_framed_card(shift=9))).left_right == "65/35"
    assert centering.measure_centering(scan_of(black_framed_card(vertical_shift=-15))).top_bottom == "25/75"
    # upside-down front still measures with its flipped top share
    upside_down = centering.measure_centering(scan_of(black_framed_card()).rotate(180))
    assert (upside_down.left_right, upside_down.top_bottom) == ("50/50", "50/50")
    # pure-black warp fill outside the backing on one edge is skipped rather than inflating that border
    with_fill = scan_of(black_framed_card(), margin=16)
    with_fill.paste((0, 0, 0), (0, with_fill.height - 6, with_fill.width, with_fill.height))
    assert centering.scan_start(with_fill) == "bottom"
    measured = centering.measure_centering(with_fill, "bottom")
    assert (measured.left_right, measured.top_bottom, measured.made_up) == ("50/50", "50/50", "")
    # a cut-off edge (no backing showing) is identified by scan_start and reconstructed from the other three
    scan = scan_of(black_framed_card())
    begun_late = scan.crop((14 + 10, 0, scan.width, scan.height))
    assert centering.scan_start(begun_late) == "left"
    made_up = centering.measure_centering(begun_late, "left")
    assert (made_up.left_right, made_up.made_up) == ("50/50", "left")
    # a tight 2 px crop on three sides does not fool scan_start into picking a non-cut-off black edge
    tight = scan_of(black_framed_card(), margin=2)
    tight.paste((0, 0, 0), (0, tight.height - 1, tight.width, tight.height))
    assert centering.scan_start(tight) == "bottom"


@pytest.mark.parametrize("slope", [-.023, .023])
def test_a_tilted_white_rule_can_be_measured_only_with_support_from_the_outer_edge(slope):
    import numpy as np

    from card_grading import centering

    straight = np.asarray(scan_of(black_framed_card(shift=-12, white_header=True), margin=18))
    h, w = straight.shape[:2]
    y, x = np.indices((h, w))
    displacement = np.rint((x - w / 2) * slope).astype(int)
    tilted = straight[(y - displacement) % h, x]
    found = centering.measure_dark_framed(Image.fromarray(tilted), "top")
    assert found and found.left_right == "30/70" and found.top_bottom == "50/50"
    assert not found.made_up

    # Erase most of the white rule, or the independent physical edge used
    # to establish its slope. The header and partial stripe are insufficient.
    broken = tilted.copy()
    broken[h - 80:h - 28, w // 4:3 * w // 4] = (62, 86, 43)
    assert centering.measure_dark_framed(Image.fromarray(broken)) is None
    unbacked = tilted.copy()
    unbacked[h - 28:] = (6, 5, 6)
    assert centering.measure_dark_framed(Image.fromarray(unbacked)) is None


def test_wide_dark_sides_need_a_sustained_white_frame_on_all_four_edges():
    from card_grading import centering

    def example(side, thickness):
        card = Image.new("RGB", (750, 1050), (5, 5, 5))
        card.paste((245, 245, 237), (side, 215, 750 - side, 1015))
        card.paste((72, 138, 100), (side + thickness, 215 + thickness, 750 - side - thickness, 1015 - thickness))
        return scan_of(card)

    measured = centering.measure_dark_framed(example(37, 8))
    assert measured is not None and measured.top_share == centering.DARK_FRAMED_TOP_SHARE
    assert centering.measure_dark_framed(example(37, 1)) is None
    assert centering.measure_dark_framed(example(45, 8)) is None


def test_a_black_bordered_card_tells_chipped_corners_from_missing_ones():
    clean = condition.assess(scan_of(black_framed_card()), scan_of(make_card()), dpi=600)
    assert clean.grade == 10 and clean.corner_wear < 0.05
    # physically rounded corner revealing the bluish backing counts as corner wear
    worn = condition.assess(rounded(scan_of(black_framed_card()), ["top-right"], 8), None, dpi=300)
    assert worn.corner_wear == pytest.approx(0.28, abs=0.06) and "front top-right corner worn back" in worn.notes[0]
    # chipped black ink exposing warm tan cardboard counts as discolouration, not missing cardboard
    chipped = scan_of(black_framed_card())
    chipped.paste((185, 162, 138), (14 + 2, 14 + 2, 14 + 14, 14 + 14))
    found = condition.assess(chipped, None, dpi=300)
    assert any("top-left corner discoloured" in note for note in found.notes) and found.corner_wear < 0.1
    # cut-off leading edge leaves its two corners out
    scan = rounded(scan_of(black_framed_card()), ["top-left", "bottom-left"], 12)
    begun_late = scan.crop((14 + 10, 0, scan.width, scan.height))
    seen = condition.assess(begun_late, None, dpi=600, cut_off=True)
    assert seen.grade == 9 and seen.notes == (condition.NOTE_CUT_OFF,)
    # a black-bordered card filling its image (no backing) gets no condition estimate
    assert condition.assess(black_framed_card(), None, dpi=300).grade is None


def test_1975_chipped_corner_tip_counts_as_discoloured_not_missing():
    # a chip touching the corner tip (14, 14) on a 1975 two-tone border is exposed warm cardboard, not missing card
    chipped = scan_of(framed_card())
    chipped.paste((190, 186, 180), (14, 14, 14 + 14, 14 + 14))
    found = condition.assess(chipped, None, dpi=300)
    assert found.corner_wear < 0.1
    assert any("top-left corner discoloured" in note for note in found.notes)


def test_600_dpi_second_look_unlocks_grade_ten_and_uncentred_backs_still_measure_corners():
    # a 300 dpi first scan combined with a 600 dpi rescan is no longer capped at grade 9
    front300 = scan_of(make_card())
    front600 = scan_of(make_card(size=(1500, 2100)), margin=28)
    back600 = scan_of(make_card((246, 241, 217), size=(1500, 2100)), margin=28)
    combined = condition.assess_scans([(front300, None, False, None, 300),
                                       (front600, back600, False, None, 600)], dpi=300)
    assert combined.grade == 10
    # a back without a measurable border (e.g. heavy print right to the edge) still measures worn corners
    back = Image.new("RGB", (750, 1050), (235, 225, 200))
    for y in range(6, 1044, 10):
        back.paste((35, 35, 35), (6, y, 744, y + 4))
    worn_back = rounded(scan_of(back), ["top-left", "top-right"], 10)
    found = condition.assess(scan_of(make_card()), worn_back, dpi=600)
    assert found.grade < 8 and any("back top-" in note for note in found.notes)


def test_a_card_whose_front_was_not_seen_is_not_graded_by_what_was_not_found():
    """183 of the 241 cards that "looked like a 9" had the note that their front could not be looked at."""
    unseen = make_card()                    # the card fills its image: nothing shows where it ends
    # a clean back says nothing of the front: no grade, at whatever resolution
    for dpi in (300, 600):
        found = condition.assess(unseen, scan_of(make_card()), dpi=dpi)
        assert (found.grade, found.corners_seen) == (None, 0)
        assert found.notes == (condition.NOTE_FRONT_UNSEEN,) and "corners were not measured" in found.notes[0]
        assert found.columns() | {"corner_wear": ""} == {
            "condition_grade": "", "condition_note": condition.NOTE_FRONT_UNSEEN, "corner_wear": "",
            "border_marks": "", "corners_seen": "0", "back_corners_seen": "4"}
    # ... but what was measured stands: a back corner worn back 0.3 mm rules the high grades out all the same
    worn = condition.assess(unseen, rounded(scan_of(make_card()), ["top-left", "top-right"], 8), dpi=300)
    assert worn.grade == 6 and worn.corners_seen == 0
    assert worn.notes[0].startswith("back top-") and worn.notes[-1] == condition.NOTE_FRONT_UNSEEN
    # a limit above 8 is no grade for a card whose front was not seen: a 9 would rest on nothing found there
    back = rounded(scan_of(make_card(size=(1500, 2100)), margin=28), ["top-left", "top-right"], 6, margin=28)
    slight = condition.assess(unseen, back, dpi=600)
    assert slight.corner_wear == pytest.approx(0.10, abs=0.03) and slight.grade is None
    assert "back top-left corner worn back" in slight.notes[0]

    # the grade that the page shows follows: nothing, and what grading is judged by is ruled out by nothing
    row = {"centering_worst": "52"} | found.columns()
    assert prices.scan_grade(row) is None and prices.ruled_out_above(row) == 10
    assert prices.scan_grade({"centering_worst": "52"} | worn.columns()) == 6


def _shaded_card(dpi=600, *, short=False, flat=False):
    border = (246, 241, 217)
    card = make_card(border)
    drops = (92, 68, 49, 36, 16) if dpi == 600 else (68, 44)
    for depth, drop in enumerate(drops):
        y = card.height - 1 - depth
        colour = tuple(v - (60 if flat else drop) for v in border)
        card.paste(colour, (0, y, 36 if short else card.width, y + 1))
    return card


def _pixels(runs):
    return {(x + step, y) for x, y, length in runs for step in range(length)}


@pytest.mark.parametrize("dpi", [300, 600])
def test_repeating_shadow_is_a_separate_trial_and_tracks_the_same_edge_after_rotation(dpi):
    scan = scan_of(_shaded_card(dpi))
    before = condition.assess(scan, dpi=dpi)
    views = [defects.inspect(scan.transpose(turn) if turn is not None else scan, dpi, "front",
                             other=scan_of(make_card()))
             for turn in (None, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_90)]
    counts = []
    for view, code, side in zip(views, ["bl", "tr", "br"], ["bottom", "top", "right"], strict=True):
        detail = view["defects"]
        tip = detail["corners"][code]
        assert tip["matching_edges"] == [side]
        assert tip["count"] == tip["shadow_count"] > 0 and not tip["marks"]
        assert len(_pixels(tip["shadow"])) == tip["count"]
        assert round(100 * tip["count"] / tip["stock"], 2) == view["corner_marks_pct"][code]
        assert detail["ceiling"] == before.grade == 9
        # The opposite corner still limits the scan. The combined preview also respects the DPI cap.
        assert tip["without_marks"] == 9
        assert tip["without_shadow"] == 9
        assert len(detail["evidence"]["review"]) == 2
        assert all(r["reason"] == "shadow" for r in detail["evidence"]["review"])
        assert detail["without_shadows"] == (10 if dpi == 600 else 9)
        info = detail["corner_analysis"][code]
        assert info["marks_cap"] == 9 and "shading" in info["flags"]
        assert info["findings"] == [{"kind": "scanner_shadow", "pixels": tip["count"]}]
        expected = ["marks", "marks"] + (["resolution"] if dpi == 300 else [])
        assert [cap["metric"] for cap in detail["limiters"]] == expected
        counts.append(tip["count"])
    assert counts[0] == counts[1] == counts[2]
    assert condition.assess(scan, dpi=dpi) == before


@pytest.mark.parametrize("options", [{"short": True}, {"flat": True}])
def test_an_isolated_mark_or_uniform_dark_line_does_not_pass_as_a_shadow(options):
    detail = defects.inspect(scan_of(_shaded_card(**options)), 600, "front")["defects"]
    tip = detail["corners"]["bl"]
    assert tip["count"] > 0 and not tip["shadow"] and not tip["matching_edges"]
    assert detail["ceiling"] == detail["without_shadows"] < 10


def test_an_interior_stain_survives_a_matching_rim_and_excluded_backing_is_never_counted():
    card = _shaded_card()
    card.paste((224, 181, 133), (1, card.height - 18, 20, card.height - 1))
    view = defects.inspect(scan_of(card), 600, "front")
    report = view["defects"]
    tip = report["corners"]["bl"]
    marks, shadow, excluded = [_pixels(tip[key]) for key in ("marks", "shadow", "excluded")]
    assert marks and shadow and not (marks & shadow or marks & excluded or excluded & shadow)
    assert len(marks | shadow) == tip["count"]
    assert tip["stock"] + len(excluded) == tip["box"][2] * tip["box"][3]
    assert (20, 14 + card.height - 14) in marks
    assert report["ceiling"] == report["without_shadows"] < tip["without_marks"]
    assert tip["without_shadow"] == report["ceiling"]
    assert {f["kind"] for f in report["evidence"]["regions"]["bl"]} == {"scanner_shadow", "discoloration"}
    findings = report["corner_analysis"]["bl"]["findings"]
    assert {f["kind"] for f in findings} == {"scanner_shadow", "discoloration"}
    assert next(f["area_mm2"] for f in findings if f["kind"] == "discoloration") == pytest.approx(
        len(marks) * (25.4 / 600) ** 2, abs=.001)


@pytest.mark.parametrize("design, kind, colour", [
    (framed_card, "colour", (190, 186, 180)), (black_framed_card, "dark", (224, 181, 133)),
])
def test_coloured_and_black_borders_keep_exposed_stock(design, kind, colour):
    card = design()
    card.paste(colour, (1, card.height - 18, 20, card.height - 1))
    report = defects.inspect(scan_of(card), 300, "front")["defects"]
    assert report["border_kind"] == kind
    assert report["corners"]["bl"]["count"] > 0
    assert not any(tip["shadow_count"] for tip in report["corners"].values())
    assert report["ceiling"] == report["without_shadows"]


def test_the_other_face_and_missing_edges_constrain_the_preview():
    scan = scan_of(_shaded_card())
    back = rounded(scan_of(make_card()), ["top-left", "top-right"], 18)
    front_view = defects.inspect(scan, 600, "front", other=back)["defects"]
    back_view = defects.inspect(back, 600, "back", other=scan)["defects"]
    assert front_view["scope"] == "pair"
    assert front_view["ceiling"] == front_view["without_shadows"] == back_view["ceiling"] < 9
    assert front_view["limiters"] == back_view["limiters"]
    assert {cap["side"] for cap in front_view["limiters"]} == {"back"}
    assert not back_view["edges"] and all("marks" not in tip for tip in back_view["corners"].values())
    # the limits may be those of another scale, where the tips measure a little less or more
    limiters = [{"side": side, "metric": "wear", "location": name}
                for side, name in (("back", "top-left"), ("back", "top-right"), ("front", "top-left"))]
    limits = {"ceiling": 5, "without_shadows": 5, "limiters": limiters, "edges": {},
              "corners": {"tl": {"without_wear": 7}, "tr": {"without_wear": 6}}}
    there = defects.inspect(back.crop((14, 0, back.width, back.height)), 600, "back", True, scan, limits_of=limits)
    report = there["defects"]
    assert {key: report[key] for key in ("ceiling", "without_shadows", "limiters")} == {
        key: limits[key] for key in ("ceiling", "without_shadows", "limiters")}
    assert {code: tip["without_wear"] for code, tip in report["corners"].items()} == {"tr": 6, "br": 5}
    assert there["corners"]["tr"] == defects.inspect(
        back.crop((14, 0, back.width, back.height)), 600, "back", True, scan)["corners"]["tr"]
    assert [(entry["region"], entry["without"]) for entry in report["evidence"]["review"]] == [("tr", 6)]
    clipped = defects.inspect(scan.crop((14, 0, scan.width, scan.height)), 600, "front", cut_off=True)
    assert clipped["cut_edge"] == "left"
    assert not ({"tl", "bl"} & clipped["defects"]["corners"].keys())
    assert "left" not in clipped["defects"]["edges"]
    assert defects.inspect(scan, 600, "front", missing_pair=True)["defects"]["ceiling"] is None
    blank = defects.inspect(Image.new("RGB", (60, 80)), 300, "front")["defects"]
    assert blank["ceiling"] is None and blank["corners"] == blank["edges"] == {}
    assert len(blank["corner_analysis"]) == 4
    assert all(c["confidence"] == "unmeasured" and c["flags"] == ["too_small"]
               for c in blank["corner_analysis"].values())


def test_edge_marks_map_to_the_original_after_straightening():
    card = make_card((246, 241, 217))
    card.paste((224, 181, 133), (250, 5, 420, 12))
    scan = scan_of(card, 40).rotate(-2.5, Image.Resampling.BICUBIC, expand=True, fillcolor=BACKING)
    view = defects.inspect(scan, 300, "front")
    assert view["deskewed"]
    detail = view["defects"]
    edge = detail["edges"]["top"]
    assert edge["count"] > 800 and len(_pixels(edge["runs"])) == edge["count"]
    assert edge["without_marks"] > detail["ceiling"]
    assert detail["evidence"]["regions"]["top"][0]["support"] == "limited"
    assert {"region": "top", "metric": "edge", "reason": "limited",
            "without": edge["without_marks"]} in detail["evidence"]["review"]
    a, b, x, c, d, y = detail["matrix"]
    u, v = edge["focus"]
    assert (int(u), int(v)) in _pixels(edge["runs"])
    # The magnifier target must be on the actual stain in the *unrotated canvas source*.
    red, green, blue = scan.getpixel((int(a*u + b*v + x), int(c*u + d*v + y)))
    assert red - blue > 60 and green < 220


def test_dark_warm_ink_on_the_back_is_paper_but_a_rounded_tip_still_loses_material():
    card = make_card((151, 140, 133))
    card.paste((66, 49, 30), (4, 0, 18, card.height))
    good = scan_of(card)
    tip = condition.inspect_boundary(good, 600, "back")["corners"]["tl"]
    assert tip["wear_mm"] < .05
    worn = rounded(good.copy(), ["top-left"], 18)
    tip = condition.inspect_boundary(worn, 600, "back")["corners"]["tl"]
    assert tip["wear_mm"] == pytest.approx(.31, abs=.05)


def test_black_fill_does_not_turn_an_unseen_corner_into_visible_backing():
    scan = scan_of(make_card())
    # First the fill is outside the backing. Then the image is cut at the
    # paper. In the latter case both left corners must remain unmeasurable.
    for skipped, expected in [(0, 4), (14, 2)]:
        image = ImageOps.expand(scan.crop((skipped, 0, scan.width, scan.height)), (9, 0, 0, 0), fill=(0, 0, 0))
        view = condition.inspect_boundary(image, 300, "back")
        assert view["corners_seen"] == expected
        if skipped:
            assert view["corners"]["tl"]["reason"] == view["corners"]["bl"]["reason"] == "no_backing"
            assert not view["edges"]["left"]


def test_frame_preserves_corner_loupe_coordinates_on_the_original_and_missing_edges():
    from card_grading import centering
    scan = rounded(scan_of(make_card()), ["top-right"], 8)
    framed = ImageOps.expand(scan, (11, 16, 12, 14), fill=(151, 156, 160))
    assert centering.measure_centering(framed) == centering.measure_centering(scan)
    before = defects.inspect(scan, 300, "front")
    after = defects.inspect(framed, 300, "front")
    assert after["defects"]["matrix"] == [1, 0, 11, 0, 1, 16]
    assert after["defects"]["ceiling"] == before["defects"]["ceiling"]
    assert after["defects"]["corners"] == before["defects"]["corners"]
    assert after["defects"]["corner_analysis"] == before["defects"]["corner_analysis"]
    x, y = before["print_path"][0]
    assert after["print_path"][0] == pytest.approx([x + 11, y + 16])
    assert after["corners"]["tr"]["wear_mm"] == before["corners"]["tr"]["wear_mm"]


def test_corner_analysis_distinguishes_arc_from_straight_loss_and_preserves_allowance():
    scan = rounded(scan_of(make_card()), ["top-left"], 16)
    report = defects.inspect(scan, 600, "front", other=scan_of(make_card()))["defects"]
    tl = report["corner_analysis"]["tl"]
    assert tl["findings"] == [{"kind": "rounding"}] and tl["confidence"] == "high"
    assert tl["wear_cap"] == report["ceiling"] == 7  # 6 plus the one-corner allowance
    assert report["limiters"] == [{"side": "front", "metric": "wear", "location": "top-left"}]
    assert report["corners"]["tl"]["without_wear"] == 10
    assert not report["corner_analysis"]["br"]["findings"]
    rounded(scan, ["bottom-right"], 16)
    pair = defects.inspect(scan, 600, "front")["defects"]
    assert pair["ceiling"] == 6 and {cap["location"] for cap in pair["limiters"]} == {"top-left", "bottom-right"}
    assert pair["corner_analysis"]["br"]["findings"] == tl["findings"]
    straight = scan_of(make_card())
    ImageDraw.Draw(straight).polygon([(14, 14), (14, 27), (27, 14)], fill=BACKING)
    tl = defects.inspect(straight, 600, "front")["defects"]["corner_analysis"]["tl"]
    assert tl["findings"] == [{"kind": "tip_wear"}]


@pytest.mark.parametrize("design, paper", [(framed_card, (190, 186, 180)), (black_framed_card, (185, 162, 138))])
def test_chip_requires_retained_stock_and_a_patch_not_just_a_light_rim(design, paper):
    scan = scan_of(design())
    scan.paste(paper, (15, 15, 28, 28))
    scan.paste(paper, (scan.width - 30, 14, scan.width - 14, 15))
    rounded(scan, ["bottom-right"], 20)
    report = defects.inspect(scan, 300, "front")["defects"]
    a = report["corner_analysis"]
    assert a["tl"]["wear_cap"] == 10 and a["tl"]["marks_cap"] < 10
    assert [f["kind"] for f in a["tl"]["findings"]] == ["chipping"]
    assert a["tl"]["confidence"] == "moderate" and "resolution" in a["tl"]["flags"]
    assert "chipping" not in {f["kind"] for f in a["tr"]["findings"]}
    assert a["br"]["findings"] == [{"kind": "rounding"}]


def test_wrapped_chip_has_thickness_even_when_it_stops_short_of_the_diagonal():
    for width, expected in ((1, "unclassified_marks"), (3, "chipping")):
        scan = scan_of(black_framed_card())
        for box in [(14, 14, 14 + width, 28), (14, 14, 28, 14 + width)]:
            scan.paste((191, 170, 136), box)
        for image, code in [(scan, "tl"), (scan.transpose(Image.Transpose.ROTATE_180), "br")]:
            analysis = defects.inspect(image, 300, "front")["defects"]["corner_analysis"][code]
            assert [f["kind"] for f in analysis["findings"]] == [expected]


def test_local_notch_follows_the_corner_and_contour_without_changing_the_grade():
    scan = scan_of(make_card())
    scan.paste(BACKING, (14, 22, 20, 28))
    for turn, key, side in [(None, "tl", "left"), (Image.Transpose.ROTATE_180, "br", "right"),
                            (Image.Transpose.ROTATE_90, "bl", "bottom")]:
        image = scan.transpose(turn) if turn is not None else scan
        report = defects.inspect(image, 600, "front", other=scan_of(make_card()))["defects"]
        analysis = report["corner_analysis"][key]
        cue, = analysis["findings"]
        assert cue["kind"] == "ding" and cue["edge"] == side and cue["depth_mm"] == pytest.approx(.254, abs=.01)
        assert report["ceiling"] == 10 and report["limiters"] == []
        # The row crossing lands inside the notch in the displayed orientation.
        points = [pt for path in analysis["contour"] for pt in path]
        assert min(math.dist(p, {"tl": (20, 24.5), "br": (image.width - 20, image.height - 24.5),
                                 "bl": (24.5, image.height - 20)}[key]) for p in points) < .6


def test_fraying_requires_multiple_resolved_projections_with_a_return_to_the_edge():
    scan = scan_of(make_card())
    for y in (19, 25, 31):
        scan.paste(BORDER, (11, y, 15, y + 2))
    scan.paste(BORDER, (scan.width - 15, 19, scan.width - 11, 21))
    a = defects.inspect(scan, 600, "front")["defects"]["corner_analysis"]
    assert a["tl"]["findings"] == [{"kind": "fraying", "edge": "left", "projections": 3}]
    assert not a["tr"]["findings"]
    coarse = defects.inspect(scan, 300, "front")["defects"]["corner_analysis"]["tl"]
    assert not coarse["findings"] and "resolution" in coarse["flags"]


def test_missing_and_ambiguous_feed_evidence_never_implies_clean_corners():
    scan = scan_of(make_card())
    report = defects.inspect(scan, 600, "front", cut_off=True)["defects"]
    assert report["ceiling"] is None
    # A recorded feed edge leaves two certain tips, enough for a limited estimate.
    marked = scan.copy()
    scans.mark_edge(marked, "left")
    supported = defects.inspect(marked, 600, "front", cut_off=True)["defects"]
    assert supported["ceiling"] == 9
    assert supported["limiters"] == [{"side": "front", "metric": "coverage", "location": ""}]
    for code, tip in report["corner_analysis"].items():
        if code.endswith("l"):
            assert tip["confidence"] == "unmeasured" and tip["flags"] == ["leading_edge"]
            assert tip["wear_cap"] is tip["marks_cap"] is None and not tip["contour"]
            assert tip["findings"] == [{"kind": "missing_evidence"}]
        else:
            assert tip["confidence"] == "low" and "feed_ambiguity" in tip["flags"]
    clipped = scan_of(make_card())
    clipped.paste(BACKING, (14, 14, 82, 82))
    tl = defects.inspect(clipped, 600, "front")["defects"]["corner_analysis"]["tl"]
    assert "range_limit" in tl["flags"] and tl["confidence"] == "low"
    assert tl["findings"] == [{"kind": "tip_wear"}]


def test_front_alone_keeps_visible_measurements_and_never_establishes_a_perfect_card():
    front = scan_of(make_card())
    missing = condition.assess(front, dpi=600)
    assert missing.grade == 9 and missing.corners_seen == 4 and missing.back_corners_seen is None
    assert "the back is missing" in missing.notes
    clean = scan_of(make_card((246, 241, 217)))
    assert condition.assess(front, clean, dpi=600).grade == 10
    clipped = clean.crop((0, 14, *clean.size))
    incomplete = condition.assess(front, clipped, dpi=600)
    assert incomplete.grade == 9 and incomplete.corners_seen == 4 and incomplete.back_corners_seen == 2
    assert "only 2 of the back's 4 corners were seen" in incomplete.notes
