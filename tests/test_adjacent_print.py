"""Separate neighboring printed characters without interpreting scattered damage as text."""

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import rescan_print
from test_asymmetric_crossed import _checklist_face, _jpeg_roundtrip, _keep_bottom


@pytest.mark.parametrize("a,b", [("287", "263"), ("450", "881"), ("441", "119"),
                                 ("954", "888"), ("444", "838"), ("392", "578")])
def test_disjoint_differences_and_touching_heavy_strokes_must_each_be_corroborated(a, b):
    first, second = _checklist_face(a), _checklist_face(b)
    for x, y in (
        (first, second),
        (_keep_bottom(first, 934), _keep_bottom(second, 966)),
        (_jpeg_roundtrip(first, 89), _jpeg_roundtrip(second, 82)),
        (first.transpose(Image.Transpose.ROTATE_90), second.transpose(Image.Transpose.ROTATE_90)),
    ):
        assert rescan_print.print_disagreement(x, y) is True
        assert rescan_print.print_disagreement(y, x) is True


@pytest.mark.parametrize("kind", ["line", "chips", "dust", "flat ink", "seam", "scuffs"])
def test_lined_up_damage_cannot_supply_a_row_of_independent_glyphs(kind):
    face = _checklist_face("444")
    changed = face.copy()
    pen = ImageDraw.Draw(changed)
    paper = face.getpixel((1, 1))
    ink = (50, 55, 65)
    for x in (503, 529, 555):
        if kind == "line":
            pen.line((x, 767, x, 815), ink, 2)
        elif kind == "chips":
            pen.ellipse((x - 4, 789, x + 5, 802), paper)
        elif kind == "dust":
            pen.ellipse((x + 1, 777, x + 6, 783), ink)
        elif kind == "flat ink":
            pen.rectangle((x - 3, 779, x + 6, 801), ink)
        elif kind == "scuffs":
            pen.line((x - 4, 774, x + 7, 807), (168, 153, 120), 3)
        else:
            changed.paste(_checklist_face("838").crop((487, 769, 577, 816)), (487, 769))
            pen.rectangle((487, 769, 576, 815), outline=(145, 137, 135), width=3)
            break
    for a, b in ((face, changed), (_jpeg_roundtrip(face, 90), _jpeg_roundtrip(changed, 85))):
        assert not rescan_print.conflicting_print(a, b)
        assert not rescan_print.conflicting_print(b, a)


def test_neighbor_proposal_uses_only_the_observed_strong_pixels():
    support = np.zeros((200, 200), dtype=np.uint8)
    support[30:34, 22:25] = 1
    support[30:34, 34:37] = 1
    strong = support.astype(bool)
    active = cv2.dilate(support, np.ones((3, 3), np.uint8)).astype(bool)
    groups = list(rescan_print._glyph_groups(active, strong, 500))
    runs = [mask for mask, joined in groups if joined]
    assert len(runs) == 1 and np.array_equal(runs[0], strong)
    assert sum(not joined for mask, joined in groups) == 2
    assert all(not np.any(mask & ~strong) for mask, _ in groups)
