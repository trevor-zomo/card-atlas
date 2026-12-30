"""A feed hint cannot turn synthetic fill or an ambiguous print layout into measured stock."""

from contextlib import closing

import pytest
from PIL import ImageOps

from card_grading import app, app_cards, capture, centering, defects, prices, print_frame, scan_backing, scans
from test_clipped_centering import paper
from test_framed_rotation import scan
from test_print_frame import card
from test_set_page_review import _open_app


@pytest.mark.parametrize("fill", [0, 3, 12])
def test_black_fill_alone_cannot_upgrade_an_off_center_clipped_frame(fill):
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    reverse = paper(100, 100, reverse=True).resize(whole.size)
    intact = app_cards.measure_images([(whole, reverse, False, 600)], 600)
    assert intact["centering_top_bottom"] == "83/17" and prices.scan_grade(intact) == 5
    cut = whole.crop((0, 80, whole.width, whole.height))
    padded = ImageOps.expand(cut, (0, 12, 0, 0), (fill,) * 3)
    assert centering.scan_start_candidates(padded) == ("top",)
    back = paper(100, 100, clip="top", amount=20, reverse=True).resize(padded.size)
    result = app_cards.measure_images([(padded, back, True, 600)], 600)
    assert result["centering_inferred"] == "top"
    assert result["centering_top_bottom"] == intact["centering_top_bottom"]
    assert prices.centring_grade(result) == prices.scan_grade(result) == 5
    checked = print_frame.inspect(padded, candidates=("top",))
    if checked.get("status") == "provisional":
        assert checked["inferred"] == "top"
    opposite = whole.crop((0, 0, whole.width, whole.height - 30))
    back2 = paper(100, 100, clip="bottom", amount=20, reverse=True).resize(opposite.size)
    for image in (opposite, back2):
        scans.mark_edge(image, "bottom")
    linked = app_cards.measure_images([(padded, back, True, 600), (opposite, back2, True, 600)], 600)
    assert linked["centering_top_bottom"] == intact["centering_top_bottom"]
    assert prices.scan_grade(linked) == 5 and not linked.get("centering_inferred")


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_guide_distinguishes_black_fill_from_backing_adjacent_to_stock(tmp_path, turn):
    whole = scan("colour", scale=2, split=165 + 480)
    padded = ImageOps.expand(whole.crop((0, 80, whole.width, whole.height)), (0, 12, 0, 0), 0)
    true_edge = ImageOps.expand(whole, (0, 12, 0, 0), 0)
    (tmp_path / "images").mkdir()
    rows = []
    for cid, source in (("lost", padded), ("seen", true_edge)):
        img = scans.rotated_card(source, turn)
        img.save(tmp_path / f"images/{cid}.jpg", dpi=(600, 600), quality=100, subsampling=0)
        rows.append(dict(card_id=cid, batch="B", front_file=f"images/{cid}.jpg",
                         dpi="600", note=capture.NOTE_CUT_OFF))
    app.write_catalogue(tmp_path, [], rows)
    with closing(_open_app(tmp_path)) as api:
        lost = api.inspect_card("lost")
        seen = api.inspect_card("seen")
    assert lost["measured"] and lost["inferred_edge"] == ("top", "right", "bottom", "left")[turn // 90]
    assert seen["measured"] and not seen.get("inferred_edge")


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_tied_feed_does_not_mask_an_inverted_header(tmp_path, turn):
    front = scans.rotated_card(card(margins=(34, 46, 82, 141)), turn)
    back = scans.rotated_card(paper(100, 100, reverse=True), turn)
    assert len(centering.scan_start_candidates(front)) == 4
    assert app_cards.measure_images([(front, back, True, 600)], 600)[scan_backing.PRINT_CONFLICT] == "front"
    detail = defects.inspect(front, 600, "front", cut_off=True, other=back,
                             with_severity=True, with_recovery=True)["defects"]
    assert detail["print_frame"]["conflict"]
    assert detail.get("ceiling") is None
    (tmp_path / "images").mkdir()
    front.save(tmp_path / "images/f.jpg", dpi=(600, 600), quality=100, subsampling=0)
    app.write_catalogue(tmp_path, [], [dict(card_id="c1", batch="B", front_file="images/f.jpg",
                                           dpi="600", note=capture.NOTE_CUT_OFF)])
    with closing(_open_app(tmp_path)) as api:
        view = api.inspect_card("c1")
        assert not view["measured"] and "left_right" not in view and "top_bottom" not in view


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_black_frame_with_intact_backing_retains_minimum_width(turn):
    front = scan("black", margins=(4, 56, 215, 35))
    back = paper(100, 100, clip="left", amount=20, reverse=True).resize(front.size)
    for image in (front, back):
        scans.mark_edge(image, "left")
    a, b = scans.rotated_card(front, turn), scans.rotated_card(back, turn)
    assert centering.measure_centering(a) is None
    assert centering.measure_centering(a, scans.feed_edge(a)) is None
    assert prices.scan_grade(app_cards.measure_images([(a, b, True, 300)], 300)) is None


@pytest.mark.parametrize("style", ["colour", "black"])
def test_two_tied_clipped_sides_cannot_support_a_condition_grade(style):
    whole = scan(style, split=165 + 480) if style == "colour" else scan(style)
    front = whole.crop((0, 0, whole.width - 15, whole.height - 15))
    back = paper(100, 100, reverse=True).resize(front.size)
    assert centering.scan_start_candidates(front) == ("right", "bottom")
    result = app_cards.measure_images([(front, back, True, 300)], 300)
    assert result["corners_seen"] == "1" and not result.get("centering_worst")
    assert not result.get("condition_grade") and prices.scan_grade(result) is None
