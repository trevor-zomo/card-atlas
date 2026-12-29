"""Regression checks for conservative diagnostic flags on fitted, visible sites."""

from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from card_grading import centering, condition, edge_review, scans

BACKING = (181, 191, 201)
PAPER = (247, 241, 229)
NAMES = ("top-left", "top-right", "bottom-right", "bottom-left")
SIDES = ("left", "top", "right", "bottom")


def card(dpi, stock=PAPER):
    s = dpi // 300
    image = Image.new("RGB", (767 * s, 1077 * s), BACKING)
    image.paste(stock, (9 * s, 14 * s, 759 * s, 1064 * s))
    image.paste((110, 167, 149), (59 * s, 62 * s, 719 * s, 1012 * s))
    return image


def review(image, dpi, cut=False):
    excluded = centering.scan_start_candidates(image) if cut else ()
    start = excluded[0] if excluded else ""
    face = condition._measure_face(image, dpi, "front", None, start)
    outline = face.outline
    before = dict(outline.wear) if outline else {}
    sites = set(NAMES + SIDES)
    sides, tips, _ = edge_review._readings(face.pixels, dpi, excluded, sites, outline=outline)
    assert not outline or outline.wear == before
    return before, tips, sides


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("turn", range(4))
def test_uneven_cut_and_dark_mask_have_different_evidence(dpi, turn):
    s = dpi // 300
    cut = card(dpi)
    ImageDraw.Draw(cut).polygon([(9 * s, 14 * s), (26 * s, 14 * s), (9 * s, 23 * s)], fill=BACKING)
    a, tips, _ = review(scans.rotated_card(cut, 90 * turn), dpi)
    assert not tips and a[NAMES[turn]] > 0.45
    masked = card(dpi)
    ImageDraw.Draw(masked).polygon([(0, 0), (38 * s, 0), (0, 38 * s)], fill=(0, 0, 0))
    b, tips, _ = review(scans.rotated_card(masked, 90 * turn), dpi)
    assert tips == {NAMES[turn]: "masked_apex"}
    assert len(a) == len(b) == 4


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("turn", range(4))
def test_mask_on_excluded_source_never_adds_a_reading(dpi, turn):
    s = dpi // 300
    masked = card(dpi)
    ImageDraw.Draw(masked).polygon([(0, 0), (38 * s, 0), (0, 38 * s)], fill=(0, 0, 0))
    masked.paste((0, 0, 0), (0, 411 * s, 28 * s, 463 * s))
    scans.mark_edge(masked, "left")
    before, tips, sides = review(scans.rotated_card(masked, 90 * turn), dpi, cut=True)
    assert NAMES[turn] not in before and NAMES[turn] not in tips
    assert sides[SIDES[turn]] == {"unseen": "excluded"}


@pytest.mark.parametrize("dpi", [300, 600])
def test_black_wedge_can_stop_outside_intact_paper(dpi):
    s = dpi // 300
    image = card(dpi)
    paper = 9 * s, 14 * s, 759 * s, 1064 * s
    original = image.crop(paper).tobytes()
    ImageDraw.Draw(image).polygon([(0, 0), (23 * s - 1, 0), (0, 23 * s - 1)], fill=(0, 0, 0))
    assert image.crop(paper).tobytes() == original
    # A visual contradiction can warrant inspection even though the paper is complete.
    _, tips, _ = review(image, dpi)
    assert tips.get("top-left") == "masked_apex"


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("turn", range(4))
def test_asymmetric_mid_edge_interruptions_are_local_and_do_not_erase_corners(dpi, turn):
    s = dpi // 300
    image = card(dpi)
    ImageDraw.Draw(image).polygon([(9 * s, 400 * s), (24 * s, 419 * s), (9 * s, 456 * s)], fill=BACKING)
    buf = BytesIO()
    image.save(buf, "JPEG", quality=88)
    buf.seek(0)
    with Image.open(buf) as jpeg:
        before, tips, sides = review(scans.rotated_card(jpeg, 90 * turn), dpi)
    assert len(before) == 4 and not tips
    assert [s for s, v in sides.items() if v.get("findings")] == [SIDES[turn]]
    (found,) = sides[SIDES[turn]]["findings"]
    assert found["kind"] == "backing_intrusion"
    assert abs(found["at_pct"] - (40 if turn in [0, 3] else 60)) <= 2


@pytest.mark.parametrize("dpi", [300, 600])
def test_dark_diagonal_inside_the_measured_gap_differs_from_inset_ink(dpi):
    s = dpi // 300
    for gap in [False, True]:
        image = card(dpi)
        x, y = (9 if gap else 19) * s, (14 if gap else 24) * s
        image.paste((55, 55, 55), (x, y, x + 7*s, y + 7*s))
        before, tips, _ = review(image, dpi)
        assert "top-left" in before
        assert tips == ({"top-left": "dark_apex"} if gap else {})


@pytest.mark.parametrize("dpi", [300, 600])
def test_dark_flanks_require_both_edges_and_light_backing(dpi):
    s = dpi // 300
    image = card(dpi)
    image.paste((55, 55, 55), (9*s, 14*s, 15*s, 159*s))
    _, tips, _ = review(image, dpi)
    assert not tips
    image.paste((55, 55, 55), (9*s, 14*s, 157*s, 20*s))
    _, tips, _ = review(image, dpi)
    assert tips == {"top-left": "dark_flanks"}
    image.paste((55, 55, 55), (0, 0, 2*s, 159*s))
    _, tips, _ = review(image, dpi)
    assert not tips
