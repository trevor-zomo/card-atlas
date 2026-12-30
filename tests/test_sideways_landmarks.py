"""A quarter turn cannot resolve a disagreement over which end carries the title."""

import json
from contextlib import closing

import pytest

from card_grading import app, app_cards, centering, confidence, defects, prices, print_frame, scan_backing, scans
from test_clipped_centering import paper
from test_framed_rotation import scan
from test_print_frame import card


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_header_conflict_is_retained_in_every_axis(tmp_path, turn):
    front = scans.rotated_card(card(margins=(34, 46, 82, 141)), turn)
    back = scans.rotated_card(paper(100, 100, reverse=True), turn)
    centre = centering.measure_centering(front)
    assert centre and confidence.disputed_front(front, centre, "")
    check = print_frame.check_front(front, None, (), centre)
    assert check["conflict"]
    # The report may use an upright view to reject the reading. Only the
    # original image's coordinates can be used to inspect that conflict.
    assert check["paths"] == print_frame.inspect(front)["paths"]
    for clipped in (False, True):
        result = app_cards.measure_images([(front, back, clipped, 600)], 600)
        assert result.get(scan_backing.PRINT_CONFLICT) == "front"
        assert prices.scan_grade(result) is None
        assert not any(json.loads(result.get(confidence.EDGE_COLUMN) or "[]"))
    detail = defects.inspect(front, 600, "front", other=back, with_severity=True, with_recovery=True)["defects"]
    assert detail["print_frame"]["conflict"]
    assert detail["precision"]["baseline"] is None
    (tmp_path / "images").mkdir()
    front.save(tmp_path / "images/f.jpg", dpi=(300, 300), quality=100, subsampling=0)
    app.write_catalogue(tmp_path, [], [dict(card_id="c1", batch="B", front_file="images/f.jpg", dpi="300")])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        view = api.inspect_card("c1")
        assert not view["measured"] and "left_right" not in view


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_valid_printed_headers_are_preserved_in_every_axis(turn):
    front = scans.rotated_card(card(), turn)
    centre = centering.measure_centering(front)
    assert centre and not confidence.disputed_front(front, centre, "")
    assert print_frame.check_front(front, None, (), centre) is None


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_split_at_mid_paper_conflicts_with_the_header_in_any_orientation(tmp_path, turn):
    # The original inspection fixture has its ink transition only 45%
    # through the photograph. It already failed the upright landmark check.
    original = scan("colour", 2)
    assert print_frame.review(original)["top_share"] == .34
    assert centering.measure_centering(original).top_share == .66
    image = scans.rotated_card(original, turn)
    (tmp_path / "images").mkdir()
    image.save(tmp_path / "images/test.png", dpi=(600, 600))
    row = dict(card_id="Box-0001", batch="Box", front_file="images/test.png", dpi="600")
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        details = api.inspect_card(row["card_id"])
        assert not details["measured"] and details["print_frame"]["conflict"]
        assert not any(k in details for k in ("left_ratio", "top_ratio", "inferred_edge"))
