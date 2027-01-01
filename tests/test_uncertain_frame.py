"""Uncertain feed must not fabricate a frame border or replace an intact one."""

from contextlib import closing

import pytest
from PIL import ImageOps

from card_grading import app, app_cards, capture, centering, prices, print_frame, scans
from test_clipped_centering import paper
from test_framed_rotation import BACKING, scan


@pytest.mark.parametrize("style,loss", [("colour", 20), ("black", 15)])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_unknown_start_cannot_invent_an_inferred_border(tmp_path, style, loss, turn):
    image = scan(style)
    tight = scans.rotated_card(image.crop((10, 10, image.width - 10 - loss, image.height - 10)), turn)
    assert len(centering.scan_start_candidates(tight)) == 4
    result = app_cards.measure_images([(tight, None, True, 300)], 300)
    assert not result.get("centering_inferred") and not result.get("centering_worst")
    assert prices.scan_grade(result) is None
    (tmp_path / "images").mkdir()
    tight.save(tmp_path / "images/f.jpg", dpi=(300, 300), quality=100, subsampling=0)
    row = dict(card_id="c1", batch="B", front_file="images/f.jpg", dpi="300", note=capture.NOTE_CUT_OFF)
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        detail = api.inspect_card("c1")
    assert not detail["measured"] and detail["uncertain_edge"]
    assert not {"left_ratio", "top_ratio", "feed_edge", "inferred_edge"}.intersection(detail)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_back_cut_does_not_enlarge_a_visible_front_border(turn):
    whole = scan("colour")
    miscut = ImageOps.expand(whole.crop((0, 60, *whole.size)), (0, 10, 0, 0), BACKING)
    back = paper(100, 100, clip="top", amount=20, reverse=True).resize(miscut.size)
    for image in (miscut, back):
        scans.mark_edge(image, "top")
    pair = scans.rotated_card(miscut, turn), scans.rotated_card(back, turn)
    for clipped in (False, True):
        result = app_cards.measure_images([(*pair, clipped, 300)], 300)
        assert prices.centring_grade(result) is None and prices.scan_grade(result) is None
        assert not result.get("centering_inferred")


@pytest.mark.parametrize("style", ["colour", "black"])
def test_real_backing_keeps_the_observed_width_even_if_the_other_face_clips(style):
    whole = scan(style)
    scans.mark_edge(whole, "top")
    centre = centering.measure_centering(whole)
    assert centre and centre == centering.measure_centering(whole, "top")
    assert not centre.made_up
    assert not print_frame.inspect(whole, candidates=("top",)).get("inferred")
