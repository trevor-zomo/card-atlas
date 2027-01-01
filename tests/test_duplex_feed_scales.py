"""Physical feed evidence must agree across scales and survive catalogue reopen."""

from contextlib import closing

import pytest
from PIL import Image

from card_grading import app, app_cards, evidence_checks, grader, scan_backing, scans
from test_blank_feed_conflict import (
    _assert_conflict_blocked,
    _jpeg_bytes,
    _make_library,
    _textured_face,
    _uniform_face,
)
from test_clipped_centering import paper


@pytest.mark.parametrize("blank", [False, True])
@pytest.mark.parametrize("size, dpi", [((1500, 2100), None), ((1500, 2100), 72), ((536, 750), None)])
def test_perpendicular_unequal_scale_passes_cannot_link(tmp_path, blank, size, dpi):
    front = _textured_face(1, (750, 1050))
    back = _uniform_face(size, seed=7) if blank else _textured_face(2, size)
    lib, rows = _make_library(
        tmp_path, _jpeg_bytes(front, edge="top"), _jpeg_bytes(back, edge="left", dpi=dpi),
        _jpeg_bytes(front, edge="right"), _jpeg_bytes(back, edge="bottom", dpi=dpi),
        dpi1="", dpi2="",
    )
    _assert_conflict_blocked(lib, rows)


def test_camera_resolution_cannot_erase_a_feed_conflict():
    front, back = Image.new("RGB", (750, 1050)), Image.new("RGB", (1500, 2100))
    scans.mark_edge(front, "top")
    scans.mark_edge(back, "left")
    front.info["dpi"], back.info["dpi"] = (300, 300), (420, 420)
    back.getexif().get_ifd(0x8769)[0x829A] = 0.01  # ExposureTime
    assert not scans.stated_dpi(back)
    assert app_cards.contradictory_pass(front, back)
    scans.mark_edge(back, "top")
    assert not app_cards.contradictory_pass(front, back)


@pytest.mark.parametrize("dpi", [300, 600])
def test_calibrated_leading_width_survives_transport_clipping(dpi):
    front = Image.new("RGB", (750, 840))
    back = Image.new("RGB", (2 * dpi, 7 * dpi // 2))
    scans.mark_edge(front, "top")
    scans.mark_edge(back, "left")
    front.info["dpi"], back.info["dpi"] = (300, 300), (dpi, dpi)
    assert app_cards.contradictory_pass(front, back)
    assert app_cards.contradictory_pass(back, front)
    clipped = Image.new("RGB", (2 * dpi, 5 * dpi // 2))
    clipped.info.update(back.info)
    assert not app_cards.contradictory_pass(front, clipped)


@pytest.mark.parametrize("legacy", [False, True])
def test_reopened_single_measurement_cannot_grade_a_conflict(tmp_path, legacy):
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    (tmp_path / "images").mkdir()
    row = dict(card_id="s1", batch="Box", front_file="images/f.jpg", back_file="images/b.jpg",
               dpi="300", status="ok", centering_left_right="50/50", centering_top_bottom="50/50",
               centering_worst="50", corners_seen="4", back_corners_seen="4",
               condition_grade="9", scan_grade="9", feed_edge_ceilings="[]")
    for side, edge in (("front", "top"), ("back", "left")):
        image = paper(100, 100, reverse=side == "back").resize((750, 1050))
        (tmp_path / row[side + "_file"]).write_bytes(_jpeg_bytes(image, edge=edge))
    src = grader.measurement_source(tmp_path, row)
    row[scan_backing.MEASURE_MEDIA] = grader._measurement_tokens(src, row, row)[int(legacy)]
    app.write_catalogue(tmp_path, [], [row])
    rows = app.read_catalogue(tmp_path)[1]
    assert app_cards.measured_row(tmp_path, rows[0]) == {scan_backing.COLUMN: "alignment"}
    assert not evidence_checks.holds(tmp_path, rows)
    assert evidence_checks.holds(tmp_path, rows, grading=True) == {"s1": "alignment"}
    alias = tmp_path / "linked-root"
    alias.symlink_to(tmp_path, target_is_directory=True)
    assert evidence_checks.holds(alias, rows, grading=True) == {"s1": "alignment"}
    assert evidence_checks.holds(alias / "images" / "..", rows, grading=True) == {"s1": "alignment"}
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert not api.state()["cards"][0].get("scan_grade")
    assert app.read_catalogue(tmp_path)[1][0]["scan_grade"] == "9"
