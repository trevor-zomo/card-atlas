"""Backing disagreements must not disappear when the feeder or pass order changes."""

import json

import pytest
from PIL import ImageOps

from card_grading import app_cards, centering, condition, confidence, scan_backing, scans
from test_clipped_centering import paper
from test_feed_hypotheses import _wear_corner
from test_nested_surround import COOL_BACKING
from test_provisional_recovery import body


def source(cid):
    counts = dict(leading=14, trailing=14, left=14, right=14)
    recorded = json.dumps(dict(paired=True, dpi=300, cut=False, raw=counts, saved=counts,
                               overhang=dict(leading=0, trailing=0)))
    return {"card_id": cid, "front_backing": recorded, "back_backing": recorded}


@pytest.mark.parametrize("turn,corner", [
    (0, "top-right"), (90, "bottom-right"), (180, "bottom-left"), (270, "top-left"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_supported_clean_site_cannot_erase_a_possible_damage_hold(turn, corner, reverse):
    stock = body()
    disputed = ImageOps.expand(_wear_corner(stock, "top-right", 16, COOL_BACKING), 14, COOL_BACKING)
    strong = ImageOps.expand(stock, 14, COOL_BACKING)
    scans.mark_edge(strong, "top")
    back = paper(100, 100, reverse=True).resize(disputed.size)
    scans.mark_edge(back, "top")
    images = [(scans.rotated_card(front, turn), scans.rotated_card(back, turn), cut, 300)
              for front, cut in ((disputed, True), (strong, False))]
    sources = [source("a"), source("b")]
    if reverse:
        images.reverse()
        sources.reverse()
    row = app_cards.measure_images(images, 300, sources=sources)
    assert row[scan_backing.CONFLICT] == "front " + corner
    assert confidence.review(row | {"front_file": "f", "back_file": "b", "dpi": "300"}, 300, None)["ai_paused"]
    # The warning cannot add another measured tip or overwrite the supported reading.
    assert row["corners_seen"] == "4" and float(row["corner_wear"]) < .20


def test_matching_passes_do_not_trigger_a_spurious_conflict():
    first = ImageOps.expand(body(), 14, COOL_BACKING)
    second = first.copy()
    scans.mark_edge(second, "top")
    back = paper(100, 100, reverse=True).resize(first.size)
    scans.mark_edge(back, "top")
    row = app_cards.measure_images([(first, back, True, 300), (second, back, False, 300)], 300,
                                   sources=[source("a"), source("b")])
    assert not row.get(scan_backing.CONFLICT)


@pytest.mark.parametrize("field", ["corner_marks", "edge_marks"])
@pytest.mark.parametrize("reverse", [False, True])
def test_over_budget_marks_remain_diagnostic_and_rotate_with_the_image(monkeypatch, field, reverse):
    centre = centering.Centering(100, 100, 100, 100)
    sides = ("top", "right", "bottom", "left")
    for target in condition.CORNERS if field == "corner_marks" else sides:
        def options(ink, site=target):
            result = {}
            for edge in sides:
                tips = {name: .01 for name, pair in condition.CORNERS.items() if edge not in pair}
                corner_marks = {k: ink if field == "corner_marks" and k == site else 0. for k in tips}
                edge_marks = {k: ink if field == "edge_marks" and k == site else 0. for k in sides if k != edge}
                result[edge] = condition.Look(centre, edge, tips, corner_marks, edge_marks)
            return result

        marked, clean = options(.60), options(0.)

        def readings(scan, *args, marked=marked, clean=clean):
            choices = marked if scan[0] == 0 else clean
            return {"front": (centre, choices["left"], choices)}

        monkeypatch.setattr(condition, "_look_pair", readings)
        passes = [(i, None, True, centre) for i in range(6)]
        measured = condition.assess_scans(passes[::-1] if reverse else passes, 600)
        assert measured.grade is None and not measured.observed
        assert measured.marks == pytest.approx(.60)
