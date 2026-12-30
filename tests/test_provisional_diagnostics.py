"""Inspection and hypothetical repairs must honour the same confirmed sites as assessment."""

from contextlib import closing

import pytest
from PIL import ImageOps

from card_grading import app, app_cards, capture, condition, defects, prices, scans
from test_clipped_centering import paper
from test_feed_hypotheses import _wear_corner
from test_framed_rotation import scan as framed_scan
from test_nested_surround import COOL_BACKING, _card_face
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


def tied(margin, worn):
    body = _card_face((168, 45, 32), size=(750, 1050), margins=(50,) * 4, photo=True)
    if worn:
        body = _wear_corner(body, "top-left", 24, COOL_BACKING)
    first = ImageOps.expand(body, margin, COOL_BACKING)
    back = paper(100, 100, reverse=True).resize(first.size)
    scans.mark_edge(back, "top")
    return first, back


@pytest.mark.parametrize("margin", [(3, 14, 3, 14), (3,) * 4, (14,) * 4])
@pytest.mark.parametrize("worn", [False, True])
def test_uncertain_sites_cannot_support_a_high_grade_or_count_as_inspected(margin, worn):
    front, back = tied(margin, worn)
    row = app_cards.measure_images([(front, back, True, 300)], 300)
    view = defects.inspect(front, 300, "front", cut_off=True, other=back, with_severity=True, with_recovery=True)
    report = view["defects"]
    assert view["confirmed_corners_seen"] == int(row["corners_seen"]) == 0
    assert len(view["provisional_corners"]) == 2
    bound = 5 if worn else None
    assert report["ceiling"] == report["without_shadows"] == prices.scan_grade(row) == bound
    assert report["severity"]["baseline"] == report["precision"]["baseline"] == bound
    assert any("No front corners" in text for text in report["severity"]["constraints"])
    assert report["precision"]["measured"] == 2  # just the marked reverse
    assert report["recovery"]["front_measured"] == 0
    if worn:
        assert report["corners"]["tl"]["without_wear"] is None


def test_either_inspection_tab_keeps_the_same_hold_as_the_card(tmp_path):
    front, back = tied((3,) * 4, False)
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    front.save(tmp_path / "images/f.png", dpi=(300, 300))
    back.save(tmp_path / "images/b.png", dpi=(300, 300))
    app.write_catalogue(tmp_path, [], [dict(card_id="p", batch="B", front_file="images/f.png", back_file="images/b.png",
                                            dpi="300", status=capture.STATUS_OK, sides=capture.SIDES_CHECKED,
                                            note=capture.NOTE_CUT_OFF)])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        boundary = api.inspect_boundary("p", "front", with_defects=True)
        assert boundary["corners_seen"] == 0 and boundary["defects"]["ceiling"] is None
        for side in ("front", "back"):
            assert api.card_evidence("p", side)["ceiling"] is None


@pytest.mark.parametrize("padding,marked,cut,count", [
    ((14, 0, 14, 1), True, True, 0),
    ((14, 0, 14, 3), True, True, 2),
    ((14, 1, 1, 14), False, True, 1),
    ((1,) * 4, False, True, 0),
    ((1,) * 4, False, False, 0),
])
def test_a_single_neutral_row_around_a_coloured_border_is_unusable_in_any_rotation(padding, marked, cut, count):
    whole = framed_scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    body = whole.crop((10, 10, whole.width - 10, whole.height - 10))
    neutral = (180, 180, 180)
    if count == 1:
        body = _wear_corner(body, "bottom-right", 24, neutral)
    front = ImageOps.expand(body, padding, neutral)
    back = paper(100, 100, reverse=True).resize(front.size)
    if marked:
        scans.mark_edge(front, "top")
    scans.mark_edge(back, "top")
    grades = set()
    for angle in (0, 90, 180, 270):
        a, b = (scans.rotated_card(face, angle) for face in (front, back))
        view = condition.inspect_boundary(a, 300, "front", cut)
        row = app_cards.measure_images([(a, b, cut, 300)], 300)
        assert not view.get("provisional_corners")
        assert view["corners_seen"] == int(row["corners_seen"]) == count
        grades.add(prices.scan_grade(row))
    assert len(grades) == 1
    if not count:
        assert grades == {None}
