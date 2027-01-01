"""Correspondence of the visible print can resolve rotation. It never establishes the physical copy."""

from contextlib import closing

import pytest
from PIL import ImageOps

from card_grading import app, app_cards, capture, defect_evidence, rescan_center, scan_backing, scans
from card_grading.app_settings import ApiError
from test_asymmetric_crossed import (
    CREAM_RGB,
    _checklist_face,
    _jpeg_roundtrip,
    _keep_bottom,
    _tight_crop,
    _vibrant_card,
    _write_photo_pair,
)


@pytest.fixture(autouse=True)
def no_scanner(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected physical capture during offline review")

    for name in ("find_scanner", "list_scanners", "inspect_scanner", "scan_pages", "scan_into_library"):
        monkeypatch.setattr(capture, name, forbidden)


def reference(image, mode):
    if mode == "surround":
        return ImageOps.expand(image, (60, 84), CREAM_RGB)
    return _tight_crop(image, .08) if mode == "trim" else image.copy()


@pytest.mark.parametrize("mode", ["surround", "whole", "trim"])
@pytest.mark.parametrize("turn", [0, 1, 2, 3])
def test_print_confirms_only_a_quarter_turn_even_when_the_crop_looks_landscape(mode, turn):
    for warm, kept in ((True, 640), (False, 680)):
        page = _vibrant_card(1 if warm else 2, warm=warm)
        first = _jpeg_roundtrip(reference(page, mode), quality=95)
        clipped = _jpeg_roundtrip(_keep_bottom(page, kept), quality=95)
        scans.mark_edge(clipped, "top")
        repeat = scans.rotated_card(clipped, turn * 90)
        assert defect_evidence.artwork_registration(first, repeat) == (turn, False)
        assert defect_evidence.artwork_registration(repeat, first) == ((-turn) % 4, False)
        assert defect_evidence.artwork_turns(first, repeat, fragments=False) is None
        assert defect_evidence.align(first, repeat, 600, 600, set()) is None
        restored = app_cards._same_way_up(first, repeat)
        assert scans.feed_edge(restored) == "top" and restored.tobytes() == clipped.tobytes()


@pytest.mark.parametrize("mode", ["surround", "whole", "trim"])
def test_same_face_can_be_confirmed_manually_but_a_crossed_photo_must_remain_held(tmp_path, mode):
    front, back = _vibrant_card(1, warm=True), _vibrant_card(2, warm=False)
    first = (reference(front, mode), reference(back, mode))
    second = (_keep_bottom(front, 640), _keep_bottom(back, 680))
    for crossed in (True, False):
        lib, rows = _write_photo_pair(tmp_path / str(crossed), first, second[::-1] if crossed else second)
        before = app.read_catalogue(lib)[1]
        with closing(app.CardApp(lib, "", "")) as api:
            panel = rescan_center.alignment(api, "c2", "c1")
            assert app.read_catalogue(lib)[1] == before
            measurement = app_cards.measured_row(lib, rows[0], (rows[1],))
            request = dict(card_id="c2", target_id="c1", decision="link", code="1981-TOPPS-10-DOE",
                           stamp="2026-01-02", target_stamp="2026-01-01")
            if crossed:
                assert panel.get("unaligned") or panel.get("conflicts")
                with pytest.raises(ApiError) as error:
                    rescan_center.resolve(api, request)
                assert error.value.status == 409
                assert app.read_catalogue(lib)[1] == before
            else:
                assert not panel.get("unaligned") and not panel.get("conflicts"), panel
                assert measurement.get(scan_backing.COLUMN) not in ("alignment", "print")
                assert not measurement.get("condition_grade")
                assert measurement["corners_seen"] == measurement["back_corners_seen"] == "0"
                assert rescan_center.resolve(api, request)["linked"]
                assert not any(c["submission_eligible"] for c in api.state()["cards"])


@pytest.mark.parametrize("problem", ["mirror", "short", "turn", "ink", "stretch"])
def test_no_recovery_from_weak_or_contradictory_registration(problem):
    first = _vibrant_card(1, warm=True)
    repeat = _keep_bottom(first, 640)
    if problem == "mirror":
        repeat = ImageOps.mirror(repeat)
    elif problem == "short":
        repeat = _keep_bottom(first, 455)
    elif problem == "turn":
        repeat = repeat.rotate(23, fillcolor=CREAM_RGB)
    elif problem == "ink":
        repeat = _keep_bottom(_vibrant_card(2, warm=False), 640)
    else:
        repeat = repeat.resize((750, 548))
    assert defect_evidence.artwork_registration(first, repeat) == (None, True)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_one_changed_digit_in_the_common_print_keeps_the_hold(turn):
    first = _jpeg_roundtrip(_checklist_face("101"), quality=95)
    for text in ("101", "109"):
        page = _keep_bottom(_checklist_face(text), 640)
        fragment = _jpeg_roundtrip(page, quality=92).rotate(-turn, expand=True)
        expected = (turn // 90, False) if text == "101" else (None, True)
        assert defect_evidence.artwork_registration(first, fragment) == expected


def test_keypoints_on_a_symmetric_pattern_cannot_choose_an_end():
    from card_grading import partial_artwork

    fragment = _keep_bottom(_checklist_face("101"), 640)
    fragment.paste(fragment.rotate(180).crop((0, 320, 750, 640)), (0, 320))
    first = ImageOps.expand(fragment, (0, 205), CREAM_RGB)
    assert partial_artwork.fragment_turns(first, fragment) is None
