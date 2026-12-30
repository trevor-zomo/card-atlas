"""A tied header can leave the axis known even when its direction is uncertain."""

import pytest
from PIL import ImageOps

from card_grading import app_cards, confidence, prices, scan_backing, scans
from test_clipped_centering import paper
from test_framed_rotation import scan as framed
from test_nested_surround import COOL_BACKING, _card_face


def _pair(kind, turn, scale=1):
    cut = True
    if kind in ("top", "bottom"):
        top, bottom = (135, 130) if kind == "top" else (130, 135)
        back = framed("colour", scale=scale, margins=(10, 93, top, bottom), split=top + 480)
        start = 38 * scale if kind == "top" else 0
        end = 38 * scale - start
        back = back.crop((0, start, back.width - 12 * scale, back.height - end))
    elif kind == "partial":
        image = framed("colour", scale=scale, margins=(10, 95, 165, 85), split=165 + 480)
        back = ImageOps.expand(image.crop((0, 80 * scale, image.width, image.height)),
                               (0, 12 * scale, 12 * scale, 0), 0)
    else:
        cut = False
        if kind == "plain":
            back = paper(100, 100, reverse=True)
        elif kind == "dark":
            back = framed("black", scale=scale, margins=(30, 30, 215, 35))
        else:
            top, bottom = (165, 85) if kind == "colour" else (85, 165)
            back = framed("colour", scale=scale, margins=(45, 45, top, bottom), split=top + 480)
    if kind == "plain":
        body = _card_face((168, 45, 32), size=(1500, 2100), margins=(100,) * 4, photo=True)
        front = ImageOps.expand(body, 28, COOL_BACKING)
        if scale == 1:
            front = front.resize((778, 1078))
        back = back.resize(front.size)
    else:
        front = paper(100, 100).resize(back.size)
    if cut:
        scans.mark_edge(front, "top")
    return scans.rotated_card(front, turn), scans.rotated_card(back, turn), cut, 300 * scale


@pytest.mark.parametrize("turn", (0, 90, 180, 270))
@pytest.mark.parametrize("source,other,scale", [
    ("partial", "plain", 1), ("partial", "dark", 1), ("top", "plain", 2),
])
def test_partial_back_cannot_disappear_behind_a_different_border_design(turn, source, other, scale):
    first, second = _pair(source, turn, scale), _pair(other, turn, scale)
    dpi = 300 * scale
    assert prices.scan_grade(app_cards.measure_images([first], dpi)) == 8
    for order in ([first, second], [second, first]):
        linked = app_cards.measure_images(order, dpi)
        assert linked.get(scan_backing.PRINT_CONFLICT) == "back"
        assert prices.scan_grade(linked) is None
        assert confidence.ai_issue(linked)


@pytest.mark.parametrize("turn", (0, 90, 180, 270))
def test_opposite_header_guesses_do_not_erase_two_independent_limits(turn):
    first, second = _pair("top", turn), _pair("bottom", turn)
    for pair in (first, second):
        assert prices.scan_grade(app_cards.measure_images([pair], 300)) == 8
    for order in ([first, second], [second, first]):
        linked = app_cards.measure_images(order, 300)
        assert not linked.get(scan_backing.PRINT_CONFLICT)
        assert linked["condition_grade"] == "8" and prices.scan_grade(linked) == 8
        assert "back off centre" in linked["condition_note"]


@pytest.mark.parametrize("turn", (0, 90, 180, 270))
@pytest.mark.parametrize("source,other,expected", [("top", "colour", 9), ("partial", "inverted", 8)])
def test_only_a_complete_matching_header_can_resolve_the_earlier_limit(turn, source, other, expected):
    first, second = _pair(source, turn), _pair(other, turn)
    for order in ([first, second], [second, first]):
        linked = app_cards.measure_images(order, 300)
        assert not linked.get(scan_backing.PRINT_CONFLICT)
        assert prices.scan_grade(linked) == expected
