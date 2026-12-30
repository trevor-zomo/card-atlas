"""Tied-feed limits may expose damage without supplying positive condition evidence."""

from contextlib import closing

import pytest
from PIL import Image, ImageOps

from card_grading import app, app_cards, capture, centering, condition, defects, grader, prices, scan_backing, scans
from test_clipped_centering import paper
from test_feed_hypotheses import _wear_corner
from test_framed_rotation import BACKING, scan
from test_nested_surround import COOL_BACKING
from test_print_frame import card
from test_provisional_recovery import body


def test_an_uncertain_tip_cannot_upgrade_confirmed_damage():
    centre = centering.Centering(100, 100, 100, 100)
    firm = {"bottom-left": 0.50}
    for other, tentative, expected in [({}, set(), 5), ({"top-left": 0.01}, {"top-left"}, 5),
                                       ({"top-left": 0.01}, set(), 6)]:
        look = condition.Look(centre, "right", firm | other, {}, {}, provisional=frozenset(tentative))
        result = condition.assess_looks({"front": look}, [300], True)
        assert result.grade == expected
        assert result.corners_seen == 1 + len(other) - len(tentative)
        assert condition.measurement_caps("front", look)["wear", "bottom-left"] == expected


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_clean_or_omitted_provisional_corner_does_not_raise_the_limit(turn):
    stock = body(2)
    back = ImageOps.expand(stock, (28, 0, 28, 28), COOL_BACKING)
    scans.mark_edge(back, "top")
    back = scans.rotated_card(back, turn)
    worn = _wear_corner(stock, "bottom-left", 14, COOL_BACKING)
    for extra in (False, True):
        face = _wear_corner(worn, "top-left", 14, COOL_BACKING) if extra else worn
        front = scans.rotated_card(ImageOps.expand(face, (28, 3, 3, 28), COOL_BACKING), turn)
        result = app_cards.measure_images([(front, back, True, 600)], 600)
        view = defects.inspect(front, 600, "front", cut_off=True, other=back, with_severity=True)
        assert view["confirmed_corners_seen"] == 1 and result["corners_seen"] == "1"
        (tentative,) = view["provisional_corners"]
        assert view["defects"]["ceiling"] == prices.scan_grade(result) == 5
        assert view["defects"]["corners"][tentative]["without_wear"] == 5
        assert result["condition_grade"] == "5"
        assert not any(t.get("wear_allowance") for t in view["defects"]["corner_analysis"].values())


def test_allowance_label_tracks_the_actual_wear_limit():
    stock = body()
    back = paper(100, 100, reverse=True).resize((767, 1067))
    scans.mark_edge(back, "top")
    for position, treated in (("top-left", True), ("bottom-left", False)):
        face = _wear_corner(stock, position, 10, COOL_BACKING)
        front = ImageOps.expand(face, (14, 3, 3, 14), COOL_BACKING)
        detail = defects.inspect(front, 300, "front", cut_off=True, other=back)["defects"]
        code = "tl" if position == "top-left" else "bl"
        assert detail["corner_analysis"][code]["wear_allowance"] is treated
        assert detail["corner_analysis"][code]["wear_cap"] == (6 if treated else 5)


@pytest.mark.parametrize("dpi,cap", [(600, 9), (300, 7)])
def test_unambiguous_frame_is_only_a_limit_when_no_tip_is_certain(tmp_path, dpi, cap):
    front = card() if dpi == 600 else ImageOps.expand(
        scan("colour", scale=1, margins=(72, 24, 165, 85), split=165 + 480).crop((10, 10, 760, 1060)), 14, BACKING)
    back = paper(100, 100, reverse=True).resize(front.size)
    scans.mark_edge(back, "top")
    measured = app_cards.measure_images([(front, back, True, dpi)], dpi)
    assert measured["corners_seen"] == "0" and prices.scan_grade(measured) == cap
    assert "provisional limit only" in measured["condition_note"]
    (tmp_path / "images").mkdir()
    for image, name in ((front, "f"), (back, "b")):
        image.save(tmp_path / f"images/{name}.png", dpi=(dpi, dpi))
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = dict(card_id="A", batch="B", front_file="images/f.png", back_file="images/b.png",
               dpi=str(dpi), status=capture.STATUS_OK, sides=capture.SIDES_CHECKED,
               note=capture.NOTE_CUT_OFF)
    assert not grader.batch_eligible(row | measured)
    # Copying numbers into the CSV supplies no measurement receipt.
    app.write_catalogue(tmp_path, [], [row | measured])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        assert api.inspect_boundary("A", "front", with_defects=True)["defects"]["ceiling"] is None
        for side in ("front", "back"):
            assert api.card_evidence("A", side)["ceiling"] is None
    # Measure from the actual two faces and verify the receipt on reopening.
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.measure_card("A")
    with closing(app.CardApp(tmp_path, "", "")) as api:
        view = api.inspect_boundary("A", "front", with_defects=True)
        assert view["defects"]["ceiling"] == cap
        for side in ("front", "back"):
            assert api.card_evidence("A", side)["ceiling"] == cap
        (saved,) = api.state()["cards"]
        assert not saved["submission_eligible"] and not saved["judged_grade"]
        assert saved["grade_review"]["action"] == "rescan"
        assert saved["scan_grade"] == str(cap) and not saved["worth_grading"]


def test_mismatching_reverse_landmarks_cannot_remove_a_tied_centering_limit():
    narrow = Image.new("RGB", (750, 1050), (246, 244, 236))
    narrow.paste((150, 40, 40), (95, 50, 742, 1000))
    narrow = ImageOps.expand(narrow, (14, 3, 3, 14), COOL_BACKING)
    front = paper(100, 100).resize(narrow.size)
    scans.mark_edge(front, "top")
    framed = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    other = paper(100, 100).resize(framed.size)
    first, second = (front, narrow, True, 300), (other, framed, False, 300)
    assert prices.scan_grade(app_cards.measure_images([first], 300)) == 8
    for order in ([first, second], [second, first]):
        result = app_cards.measure_images(order, 300)
        assert result[scan_backing.PRINT_CONFLICT] == "back"
        assert prices.scan_grade(result) is None
