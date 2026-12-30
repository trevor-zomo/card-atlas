"""A duplex pass feeds one physical edge regardless of whether both sides carry ink."""

import pytest

from card_grading import app_cards, scan_backing
from test_blank_feed_conflict import (
    _assert_conflict_blocked,
    _assert_no_feed_conflict,
    _jpeg_bytes,
    _make_library,
    _textured_face,
    _uniform_face,
)


@pytest.mark.parametrize("dpi", [300, None])
@pytest.mark.parametrize("turn", [False, True])
def test_print_on_both_sides_never_excuses_disagreeing_physical_edges(tmp_path, dpi, turn):
    front, back = _textured_face(1), _textured_face(2)
    f1 = _jpeg_bytes(front, edge="top", dpi=dpi)
    b1 = _jpeg_bytes(back, edge="left", dpi=dpi)
    f2 = _jpeg_bytes(front.rotate(180) if turn else front, edge="top" if turn else "right", dpi=dpi)
    b2 = _jpeg_bytes(back.rotate(180) if turn else back, edge="left" if turn else "bottom", dpi=dpi)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_conflict_blocked(lib, rows)


@pytest.mark.parametrize("dpi", [300, None])
def test_single_disputed_pass_cannot_be_graded_without_rescans(tmp_path, dpi):
    front, back = _textured_face(1), _textured_face(2)
    f1 = _jpeg_bytes(front, edge="top", dpi=dpi)
    b1 = _jpeg_bytes(back, edge="left", dpi=dpi)
    lib, rows = _make_library(tmp_path, f1, b1, _jpeg_bytes(front), _jpeg_bytes(back))
    evidence = app_cards.measured_row(lib, rows[0])
    assert evidence == {scan_backing.COLUMN: "alignment"}


@pytest.mark.parametrize("back_dpi", [None, 300])
def test_missing_front_dpi_does_not_hide_blank_back_with_impossible_span(tmp_path, back_dpi):
    front = _textured_face(1)
    f1 = _jpeg_bytes(front, edge="top", dpi=None)
    b1 = _jpeg_bytes(_uniform_face(seed=3), edge="left", dpi=back_dpi)
    f2 = _jpeg_bytes(front, edge="right", dpi=None)
    b2 = _jpeg_bytes(_uniform_face(seed=9), edge="top", dpi=back_dpi)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_conflict_blocked(lib, rows)


@pytest.mark.parametrize("dpi", [300, None])
def test_legacy_quarter_turn_of_one_face_keeps_its_physical_feed_width(tmp_path, dpi):
    front, back = _textured_face(1), _textured_face(2)
    f1 = _jpeg_bytes(front, edge="top", dpi=dpi)
    b1 = _jpeg_bytes(back.rotate(90, expand=True), edge="left", dpi=dpi)
    f2 = _jpeg_bytes(front.rotate(180), edge="top", dpi=dpi)
    b2 = _jpeg_bytes(back.rotate(270, expand=True), edge="left", dpi=dpi)
    lib, rows = _make_library(tmp_path, f1, b1, f2, b2)
    _assert_no_feed_conflict(lib, rows)
