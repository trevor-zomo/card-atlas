"""An unresolved tip can warn about wear, but cannot prove the stability of a limit."""

import pytest
from PIL import ImageOps

from card_grading import condition, defects, edge_recovery, scans
from test_clipped_centering import paper
from test_feed_hypotheses import _wear_corner
from test_nested_surround import COOL_BACKING, _card_face


def body(scale=1):
    return _card_face((168, 45, 32), size=(750 * scale, 1050 * scale), margins=(50 * scale,) * 4, photo=True)


def report(front, back, dpi):
    return defects.inspect(front, dpi, "front", cut_off=True, other=back, with_severity=True, with_recovery=True)


@pytest.mark.parametrize("pad,wear,count", [((3, 14, 3, 14), 24, 0), ((14, 3, 3, 14), 10, 1)])
def test_provisional_limit_is_not_stable(pad, wear, count):
    front = ImageOps.expand(_wear_corner(body(), "top-left", wear, COOL_BACKING), pad, COOL_BACKING)
    back = paper(100, 100, reverse=True).resize(front.size)
    scans.mark_edge(back, "top")
    view = report(front, back, 300)
    assert view["confirmed_corners_seen"] == count
    assert view["corners"]["tl"]["provisional"]
    data = view["defects"]
    assert data["ceiling"] is not None and data["ceiling"] <= (5 if wear == 24 else 6)
    assert any("provisional" in note.lower() for note in data["severity"]["constraints"])
    precision = data["precision"]
    assert (precision["status"], precision["action"]) == ("limited", "check_edges")
    assert precision["measured"] == count + 2
    assert precision["low"] is precision["high"] is precision["median"] is None
    recovery = data["recovery"]
    assert recovery["priority"] in ("first", "next") and recovery["action"] == "support"
    assert recovery["faces"]["front"]["excluded_edge"] is None
    assert recovery["faces"]["front"]["cut_edge_candidates"] == view["cut_edge_candidates"]


def test_sensitivity_does_not_replace_a_worn_location_with_a_sharper_one():
    corner = condition.CORNER_LIMITS[7] + .02
    for name in condition.CORNERS:
        other = next(c for c in condition.CORNERS if c != name)
        detail = condition.Look(None, "", {name: corner, other: 0.01}, {}, {}, provisional=frozenset({name}))
        assert edge_recovery._sensitive({"front": detail}, 7) == ["front"]
        assert detail.wear == {name: corner, other: 0.01}


def test_unconfirmed_clean_sites_cannot_hide_missing_corner_sensitivity():
    stock = body(2)
    front = ImageOps.expand(stock, (3, 28, 3, 28), COOL_BACKING)
    back = ImageOps.expand(_wear_corner(stock, "bottom-left", 10, COOL_BACKING), (28, 0, 28, 28), COOL_BACKING)
    scans.mark_edge(back, "top")
    data = report(front, back, 600)["defects"]
    assert data["ceiling"] == 7 and data["recovery"]["front_measured"] == 0
    assert set(data["recovery"]["sensitive"]) == {"front", "back"}


def test_rescan_priority_is_independent_of_the_order_of_uncertain_corners():
    stock = body(2)
    front = ImageOps.expand(_wear_corner(stock, "top-left", 10, COOL_BACKING), (28, 3, 3, 28), COOL_BACKING)
    back = ImageOps.expand(stock, (28, 0, 28, 28), COOL_BACKING)
    scans.mark_edge(back, "top")
    outcomes = set()
    for turn in (0, 90, 180, 270):
        data = report(scans.rotated_card(front, turn), scans.rotated_card(back, turn), 600)["defects"]
        recovery = data["recovery"]
        assert data["precision"]["status"] == "limited" and recovery["action"] == "support"
        assert recovery["priority"] in ("first", "next")
        if data["ceiling"] == 7:
            assert "front" in recovery["sensitive"]
        outcomes.add((data["ceiling"], recovery["priority"], tuple(recovery["sensitive"])))
    assert len(outcomes) == 1
