"""Feed-edge sensitivity must use the same border checks as the primary reading."""

import json

import pytest

from card_grading import app_cards, centering, condition, confidence, prices, scan_backing, scans
from test_clipped_centering import paper
from test_framed_rotation import scan as framed_scan
from test_mixed_border_centering import _clip_top_with_sliver, _round_bottom_corners
from test_print_frame import card


def conflicting_pair(*, tight, damaged=False):
    whole = framed_scan("black", scale=2)
    inset = 20 if tight else 0
    framed = whole.crop((inset, 340, whole.width - inset, whole.height - inset))
    scans.mark_edge(framed, "top")
    plain = _clip_top_with_sliver(_round_bottom_corners(whole) if damaged else whole, 20, 350)
    return framed, plain


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("damaged", [True, False])
def test_contradictory_frame_with_no_corners_cannot_upgrade_a_partial_outline(reverse, damaged):
    framed, plain = conflicting_pair(tight=True, damaged=damaged)
    border, look = condition._look(framed, 600, "front", None, cut_off=True)
    assert border.framed and look is None
    back = paper(100, 100, clip="top", amount=20, reverse=True)
    order = (plain, framed) if reverse else (framed, plain)
    result = condition.assess_scans([(im, back, True, None) for im in order], dpi=600)
    assert result.landmark_conflicts == {"front"}
    assert result.corners_seen == result.back_corners_seen == 2
    assert result.grade == (4 if damaged else None)
    raw = app_cards.measure_images([(im, back, True, 600) for im in order], 600)
    assert raw[scan_backing.PRINT_CONFLICT] == "front"
    assert raw["corner_wear"] and raw["condition_grade"] == ("4" if damaged else "")
    assert prices.scan_grade(raw) is None


def test_tied_front_trials_cannot_restore_conflicting_back_landmarks():
    framed, plain = conflicting_pair(tight=False)
    tied = paper(100, 100)
    marked = paper(100, 100, clip="top", amount=20)
    assert len(centering.scan_start_candidates(tied)) > 1
    raw = app_cards.measure_images([(tied, framed, True, 600), (marked, plain, True, 600)], 600)
    assert raw[scan_backing.PRINT_CONFLICT] == "back"
    assert prices.scan_grade(raw) is None
    assert json.loads(raw[confidence.EDGE_COLUMN]) == [None]


def test_tied_back_never_overrides_an_unresolved_front_landmark():
    tied = paper(100, 100, reverse=True)
    front = paper(100, 100)
    scans.mark_edge(front, "top")
    centre = centering.Centering(100, 100, 100, 100, landmark_conflict=True)
    grades = confidence.check_edges([(front, tied, True, centre, 600)], 600, None)
    assert json.loads(grades) == [None]


def test_tied_back_never_overrides_conflicting_printed_header():
    front = card(margins=(34, 46, 82, 141))
    tied = paper(100, 100, reverse=True)
    raw = app_cards.measure_images([(front, tied, True, 600)], 600)
    assert raw[scan_backing.PRINT_CONFLICT] == "front"
    assert prices.scan_grade(raw) is None
    assert json.loads(raw[confidence.EDGE_COLUMN]) == [None]
