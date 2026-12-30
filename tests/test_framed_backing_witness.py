"""Backing must extend around the card. Ink on a clipped header is not backing."""

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import app_cards, centering, prices, scans
from test_clipped_centering import paper
from test_frame_edge_conflicts import _to_jpeg
from test_framed_rotation import scan


@pytest.mark.parametrize("colour", [(200, 202, 204), (205, 205, 205), (201, 201, 199)])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_back_clipped_does_not_rebuild_an_intact_miscut_front(colour, turn):
    whole = scan("colour", split=165 + 480)
    # The physical sheet ends 60 pixels early. Its intact perimeter, including
    # the pale scanner bed, is visible even when its reverse has been clipped.
    body = whole.crop((10, 70, whole.width - 10, whole.height - 10))
    front = ImageOps.expand(body, 12, colour)
    back = paper(100, 100, clip="top", amount=20, reverse=True).resize(front.size)
    for face in (front, back):
        scans.mark_edge(face, "top")
    pair = (scans.rotated_card(front, turn), scans.rotated_card(back, turn))
    for cut in (False, True):
        measured = app_cards.measure_images([(*pair, cut, 300)], 300)
        assert not measured.get("centering_inferred")
        assert prices.scan_grade(measured) is None


@pytest.mark.parametrize("start,stop", [(0.08, 0.72), (0.28, 0.92)])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_single_flank_print_directly_under_fill_is_not_a_backed_edge(start, stop, turn):
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    cut = whole.crop((0, 80, whole.width, whole.height))
    lettering = np.asarray(cut).copy()
    lettering[:8, int(cut.width * start):int(cut.width * stop)] = (175, 182, 188)
    rotated = scans.rotated_card(ImageOps.expand(Image.fromarray(lettering), (0, 12, 0, 0), 0), turn)
    edge = ("top", "right", "bottom", "left")[turn // 90]
    for page in (rotated, _to_jpeg(rotated, quality=95)):
        assert not centering.frame_backing(np.asarray(page), edge, 20)
        borders = centering.measure_centering(page, edge)
        assert borders is not None and borders.made_up == edge
        assert prices.centring_grade({"centering_worst": f"{borders.worst:.0f}"}) == 5
