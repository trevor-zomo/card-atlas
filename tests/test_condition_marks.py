"""The same plain paper and defects in front of different scanner backings."""

import io

import pytest
from PIL import Image, ImageDraw, ImageOps

pytest.importorskip("cv2")

from card_grading import condition, defects  # noqa: E402

PAPER = (245, 245, 238)
BLUE = (198, 207, 215)
GREY = (175, 180, 186)
STAIN = (211, 166, 119)


def _card():
    card = Image.new("RGB", (750, 1050), PAPER)
    card.paste((150, 40, 40), (40, 40, 710, 1010))
    return card


def _scan(card, backing, dpi):
    scan = ImageOps.expand(card, 10, fill=backing)
    scale = dpi // 300
    return scan.resize((scan.width * scale, scan.height * scale), Image.Resampling.NEAREST)


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("box, region, site", [
    ((4, 4, 15, 15), "corner", "tl"),   # 0.93 mm square
    ((5, 300, 13, 550), "edge", "left"),  # 21.17 mm of the long edge
])
def test_plain_marks_limit_both_the_assessment_and_inspector_on_either_backing(dpi, box, region, site):
    card = _card()
    card.paste(STAIN, box)
    for backing in (BLUE, GREY):
        scan = _scan(card, backing, dpi)
        result = condition.assess(scan, dpi=dpi)
        view = defects.inspect(scan, dpi, "front")
        report = view["defects"]
        hits = report[region + "s"][site]
        assert hits["count"] > 0
        assert hits["without_marks"] > 7
        assert result.grade == report["ceiling"] == report["without_shadows"] == 7
        assert result.corner_wear < .05
        assert view[region + "_marks_pct"][site] == round(100 * result.marks, 2)
        if region == "corner":
            assert hits["count"] == (11 * (dpi // 300)) ** 2
            assert result.marks == pytest.approx(.3735, abs=.001)
        else:
            assert .17 < result.marks < .20


@pytest.mark.parametrize("dpi", [300, 600])
def test_stain_survives_jpeg_and_rotation_on_neutral_backing(dpi):
    card = _card()
    card.paste(STAIN, (4, 4, 15, 15))
    scan = _scan(card, (182, 188, 194), dpi).transpose(Image.Transpose.ROTATE_90)
    data = io.BytesIO()
    scan.save(data, format="JPEG", quality=95)
    with Image.open(data) as jpeg:
        view = defects.inspect(jpeg, dpi, "front")
    assert view["corner_marks_pct"]["bl"] > 25
    assert view["defects"]["ceiling"] <= 7
    assert view["defects"]["corners"]["bl"]["shadow_count"] == 0


def test_neutral_backing_showing_through_a_worn_corner_and_notch_is_not_a_mark():
    card = _card()
    ImageDraw.Draw(card).polygon([(0, 0), (13, 0), (0, 13)], fill=GREY)
    card.paste(GREY, (0, 300, 16, 550))
    scan = _scan(card, GREY, 600)
    view = defects.inspect(scan, 600, "front")
    assert view["corners"]["tl"]["wear_mm"] > .7
    assert view["defects"]["ceiling"] <= 6
    assert view["defects"]["corners"]["tl"]["excluded"]
    assert view["corner_marks_pct"]["tl"] == view["edge_marks_pct"]["left"] == 0


def test_a_coloured_wedge_continuing_out_of_the_scan_cannot_be_called_a_stain():
    scan = _scan(_card(), GREY, 300)
    ImageDraw.Draw(scan).polygon([(0, 0), (33, 0), (0, 33)], fill=STAIN)
    view = condition.inspect_boundary(scan, 300, "front")
    assert view["corner_marks_pct"]["tl"] == 0
    assert view["corners"]["tl"]["wear_mm"] > .7


def test_a_neutral_fading_rim_does_not_supply_stains_or_hide_an_interior_patch():
    card = _card()
    for depth, drop in enumerate((68, 44)):
        card.paste(tuple(v - drop for v in PAPER), (0, 1049 - depth, 750, 1050 - depth))
    card.paste(STAIN, (4, 1033, 15, 1044))
    view = defects.inspect(_scan(card, GREY, 300), 300, "front")
    assert view["corner_marks_pct"]["br"] == view["edge_marks_pct"]["bottom"] == 0
    assert view["defects"]["corners"]["bl"]["count"] == 11 ** 2
    assert view["defects"]["ceiling"] == 7


def test_only_material_distinct_from_the_backing_and_deep_shadow_counts_inside_the_paper():
    card = _card()
    card.paste((214, 214, 207), (4, 4, 15, 15))  # the same hue as the paper, 31 levels darker
    card.paste(GREY, (735, 4, 746, 15))
    card.paste((0, 0, 0), (735, 1035, 746, 1046))
    view = condition.inspect_boundary(_scan(card, GREY, 300), 300, "front")
    assert view["corner_marks_pct"] == {"tl": 37.35, "tr": 0, "br": 0, "bl": 0}


def test_a_stain_can_reach_the_rim_but_a_protruding_printed_logo_is_not_a_stain():
    card = _card()
    # Same colour at both edges. Only the right patch continues into the picture.
    card.paste(STAIN, (0, 300, 13, 550))
    card.paste(STAIN, (700, 300, 745, 550))
    view = condition.inspect_boundary(_scan(card, GREY, 300), 300, "front")
    assert view["edge_marks_pct"]["left"] > 15
    assert view["edge_marks_pct"]["right"] == 0


@pytest.mark.parametrize("dpi", [300, 600])
def test_a_thin_tinted_transition_at_the_backing_does_not_supply_a_patch(dpi):
    card = _card()
    card.paste(STAIN, (0, 0, 16, 1))
    card.paste(STAIN, (735, 0, 750, 12))
    view = condition.inspect_boundary(_scan(card, GREY, dpi), dpi, "front")
    assert view["corner_marks_pct"]["tl"] == 0
    assert view["corner_marks_pct"]["tr"] > 40
    assert view["corners"]["tr"]["wear_mm"] > 1    # no relaxation of the physical setback


def test_a_clean_border_can_still_be_measured_at_the_minimum_rgb_separation():
    # Red differs by exactly twice the tolerance. The warmth contrast is only 19.
    scan = _scan(_card(), (189, 195, 201), 600)
    one = condition.assess(scan, dpi=600)
    assert one.corners_seen == 4 and one.marks == 0 and one.grade == 9
    back = _card()
    back.paste((72, 101, 81), (86, 89, 659, 971))
    result = condition.assess(scan, _scan(back, (189, 195, 201), 600), dpi=600)
    assert result.back_corners_seen == 4
    assert result.grade == 10 and result.corners_seen == 4 and result.marks == 0


def test_indistinguishable_backing_cannot_support_a_clean_reading():
    scan = _scan(_card(), (212, 216, 222), 600)
    result = condition.assess(scan, dpi=600)
    assert result.grade is result.marks is None
    assert result.corners_seen == 0
