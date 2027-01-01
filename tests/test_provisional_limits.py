"""Tied-feed limits may expose damage without supplying positive condition evidence."""

from contextlib import closing

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    card_evidence,
    centering,
    condition,
    confidence,
    defects,
    grader,
    prices,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_feed_hypotheses import _wear_corner
from test_framed_rotation import BACKING, scan
from test_nested_surround import COOL_BACKING
from test_print_frame import card
from test_provisional_recovery import body
from test_set_page_review import _block_physical_and_network_calls as _block_physical_and_network_calls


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


@pytest.mark.parametrize("dpi,centring_cap,edge_ceilings", [(600, 10, "[null,9]"), (300, 7, "[null,7]")])
def test_unambiguous_frame_is_only_a_limit_when_no_tip_is_certain(tmp_path, dpi, centring_cap, edge_ceilings):
    front = card() if dpi == 600 else ImageOps.expand(
        scan("colour", scale=1, margins=(72, 24, 165, 85), split=165 + 480).crop((10, 10, 760, 1060)), 14, BACKING)
    back = paper(100, 100, reverse=True).resize(front.size)
    scans.mark_edge(back, "top")
    measured = app_cards.measure_images([(front, back, True, dpi)], dpi)
    assert measured["corners_seen"] == "0" and measured["condition_grade"] == ""
    assert prices.scan_grade(measured) is None
    assert prices.centring_grade(measured) == centring_cap
    assert prices.ruled_out_above(measured) == centring_cap
    assert measured[confidence.EDGE_COLUMN] == edge_ceilings
    (tmp_path / "images").mkdir()
    for image, name in ((front, "f"), (back, "b")):
        image.save(tmp_path / f"images/{name}.png", dpi=(dpi, dpi))
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    row = dict(card_id="A", batch="B", front_file="images/f.png", back_file="images/b.png",
               dpi=str(dpi), status=capture.STATUS_OK, sides=capture.SIDES_CHECKED,
               note=capture.NOTE_CUT_OFF)
    assert not grader.batch_eligible(row | measured)
    app.write_catalogue(tmp_path, [], [row])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.measure_card("A")
    with closing(app.CardApp(tmp_path, "", "")) as api:
        view = api.inspect_boundary("A", "front", with_defects=True)
        assert view["corners_seen"] == 0 and view["defects"]["ceiling"] is None
        for side in ("front", "back"):
            assert api.card_evidence("A", side)["ceiling"] is None
        (saved,) = api.state()["cards"]
        assert not saved["submission_eligible"] and not saved["judged_grade"] and not saved["worth_grading"]
        assert saved["scan_grade"] == "" and saved["condition_grade"] == ""
        assert saved["centring_grade"] == str(centring_cap)
        assert saved["grade_review"]["action"] == "rescan"
        assert saved["grade_review"]["edge_status"] == "sensitive"
        assert saved["grade_review"]["ceiling"] is None
        factors = saved["grade_review"]["explanation"]["factors"]
        assert factors[0]["limit"] == centring_cap and factors[1]["limit"] is None


@pytest.mark.parametrize("dpi,expected_scores", [(600, [5, None]), (300, [5, None, 5, None])])
def test_provisional_defect_on_zero_confirmed_frame_keeps_receipt_and_no_ceiling_without_wear(
    tmp_path, dpi, expected_scores
):
    if dpi == 600:
        base = card()
        bg = base.getpixel((0, 0))
        front = ImageOps.expand(
            _wear_corner(base.crop((12, 12, base.width - 12, base.height - 12)), "top-left", 48, bg), 28, bg
        )
    else:
        base = scan("colour", scale=1, margins=(72, 24, 165, 85), split=165 + 480)
        front = ImageOps.expand(
            _wear_corner(base.crop((10, 10, base.width - 10, base.height - 10)), "top-left", 24, BACKING), 14, BACKING
        )
    back = paper(100, 100, reverse=True).resize(front.size)
    scans.mark_edge(back, "top")
    measured = app_cards.measure_images([(front, back, True, dpi)], dpi)
    assert measured["corners_seen"] == "0" and measured["condition_grade"] == "5"
    assert prices.scan_grade(measured) == 5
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
        report = view["defects"]
        assert view["corners_seen"] == 0 and report["ceiling"] == 5
        assert report["corners"]["tl"]["without_wear"] is None
        assert report["severity"]["scores"] == expected_scores
        assert any("No front corners measured" in c for c in report["severity"]["constraints"])
        assert report["precision"]["status"] == "limited" and report["precision"]["low"] is None
        assert report["recovery"]["priority"] == "first" and report["recovery"]["front_measured"] == 0
        for side in ("front", "back"):
            ev = api.card_evidence("A", side)
            assert ev["ceiling"] == 5
        ev_front = card_evidence.project(view)
        tl_finding = next(f for f in ev_front["findings"] if "top-left" in f["title"].lower())
        assert "the limit would be" not in tl_finding["impact"]
        (saved,) = api.state()["cards"]
        assert not saved["submission_eligible"] and not saved["judged_grade"] and not saved["worth_grading"]
        assert saved["grade_review"]["action"] == "rescan"
        assert saved["scan_grade"] == "5"


def test_zero_confirmed_fixed_frames_withhold_grade_nine_with_or_without_back():
    for im, dpi in ((card(), 600), (scan("black", scale=1, margins=(30, 30, 215, 35)), 300)):
        bk = paper(100, 100, reverse=True).resize(im.size)
        scans.mark_edge(bk, "top")
        for other in (bk, None):
            row = app_cards.measure_images([(im, other, True, dpi)], dpi)
            assert row["corners_seen"] == "0" and row["condition_grade"] == ""
            assert prices.scan_grade(row) is None and prices.centring_grade(row) == 10
            assert row[confidence.EDGE_COLUMN] == "[null,9]"
            det = defects.inspect(im, dpi, "front", cut_off=True, other=other,
                                  with_severity=other is not None, with_recovery=other is not None)
            assert det["confirmed_corners_seen"] == 0 and det["defects"]["ceiling"] is None


def test_zero_confirmed_adjacent_tie_with_destroyed_and_missing_corners_withholds_ceiling(tmp_path):
    w75_c = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    body75 = w75_c.crop((10, 10, w75_c.width - 10, w75_c.height - 10))
    f75_2tie = ImageOps.expand(_wear_corner(body75, "top-right", 36, BACKING), (14, 3, 3, 14), BACKING)
    arr75 = np.asarray(f75_2tie).copy()
    arr75[-14:, :160] = arr75[-20, 40]  # remove local backing in bottom-left corner fit band
    f75_0conf = Image.fromarray(arr75)
    bk75 = paper(100, 100, reverse=True).resize(f75_0conf.size)
    scans.mark_edge(bk75, "top")
    for turn in (0, 90, 180, 270):
        ft, bt = scans.rotated_card(f75_0conf, turn), scans.rotated_card(bk75, turn)
        r = app_cards.measure_images([(ft, bt, True, 300)], 300)
        d = defects.inspect(ft, 300, "front", cut_off=True, other=bt, with_severity=True, with_recovery=True)
        assert r["corners_seen"] == "0" and r["condition_grade"] == "" and prices.scan_grade(r) is None
        assert r[confidence.EDGE_COLUMN] == "[null,9]"
        assert d["confirmed_corners_seen"] == 0 and d["defects"]["ceiling"] is None
        assert d["defects"]["precision"]["status"] == "unavailable"
        assert (d["defects"]["recovery"]["priority"], d["defects"]["recovery"]["action"]) == ("first", "front")

    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    f75_0conf.save(tmp_path / "images/f.png", dpi=(300, 300))
    bk75.save(tmp_path / "images/b.png", dpi=(300, 300))
    app.write_catalogue(tmp_path, [], [dict(
        card_id="d0", batch="B", front_file="images/f.png", back_file="images/b.png",
        dpi="300", status=capture.STATUS_OK, sides=capture.SIDES_CHECKED, note=capture.NOTE_CUT_OFF,
    )])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.measure_card("d0")
        ib = api.inspect_boundary("d0", "front", with_defects=True)
        ev_f = api.card_evidence("d0", "front")
        ev_b = api.card_evidence("d0", "back")
        (st,) = api.state()["cards"]
        assert ib["corners_seen"] == 0 and ib["defects"]["ceiling"] is None
        assert ev_f["ceiling"] is None and ev_b["ceiling"] is None
        assert st["scan_grade"] == "" and st["condition_grade"] == ""
        assert st["grade_review"]["edge_status"] == "sensitive" and st["grade_review"]["ceiling"] is None


@pytest.mark.parametrize("cut_off", [False, True])
def test_direct_assess_looks_never_exceeds_front_unseen_cap_without_confirmed_front_corners(cut_off):
    c_fr = centering.Centering(45, 45, 165, 85, top_share=0.66)
    prov = frozenset({"top-left", "bottom-left"})
    bk_clean = condition.Look(centering.Centering(100, 100, 100, 100), "",
                              {k: 0.01 for k in condition.CORNERS}, {}, {})
    # Clean provisional front corners never grant 10 or 9.
    lk_clean = condition.Look(c_fr, "right", {"top-left": 0.01, "bottom-left": 0.01}, {}, {}, provisional=prov)
    res_clean = condition.assess_looks({"front": lk_clean, "back": bk_clean}, [600], cut_off=cut_off)
    assert res_clean.grade is None and res_clean.corners_seen == 0

    # Grade-9 limits (> MAX_GRADE_FRONT_UNSEEN) never grant a grade without a confirmed front corner.
    lk_wear9 = condition.Look(c_fr, "right", {"top-left": 0.10, "bottom-left": 0.10}, {}, {}, provisional=prov)
    lk_cmark9 = condition.Look(c_fr, "right", {"top-left": 0.01, "bottom-left": 0.01}, {"top-left": 0.08}, {},
                               provisional=prov)
    lk_emark9 = condition.Look(c_fr, "right", {"top-left": 0.01, "bottom-left": 0.01}, {}, {"bottom": 0.03},
                               provisional=prov)
    bk_wear9 = condition.Look(centering.Centering(100, 100, 100, 100), "",
                              {k: 0.10 for k in condition.CORNERS}, {}, {})
    bk_cent9 = condition.Look(centering.Centering(85, 15, 100, 100), "",
                              {k: 0.01 for k in condition.CORNERS}, {}, {})
    for front_look, back_look in (
        (lk_wear9, bk_clean), (lk_cmark9, bk_clean), (lk_emark9, bk_clean),
        (lk_clean, bk_wear9), (lk_clean, bk_cent9),
    ):
        res = condition.assess_looks({"front": front_look, "back": back_look}, [600], cut_off=cut_off)
        assert res.grade is None and res.corners_seen == 0

    # Real limits at or below MAX_GRADE_FRONT_UNSEEN (8) still stand.
    lk_wear8 = condition.Look(c_fr, "right", {"top-left": 0.15, "bottom-left": 0.15}, {}, {}, provisional=prov)
    bk_cent8 = condition.Look(centering.Centering(91, 9, 100, 100), "",
                              {k: 0.01 for k in condition.CORNERS}, {}, {})
    for front_look, back_look in ((lk_wear8, bk_clean), (lk_clean, bk_cent8)):
        res = condition.assess_looks({"front": front_look, "back": back_look}, [600], cut_off=cut_off)
        assert res.grade == condition.MAX_GRADE_FRONT_UNSEEN and res.corners_seen == 0


def test_multipass_zero_confirmed_fixed_frames_and_confirmed_controls():
    f_tied = card()
    b_intact = paper(100, 100, reverse=True).resize(f_tied.size)
    b_marked = b_intact.copy()
    scans.mark_edge(b_marked, "top")

    # Stacking two zero-confirmed tied fixed-frame passes cannot invent a grade 9.
    r_two_zero = app_cards.measure_images([(f_tied, b_marked, True, 600), (f_tied, b_marked, True, 600)], 600)
    assert r_two_zero["corners_seen"] == "0" and r_two_zero["condition_grade"] == ""
    assert prices.scan_grade(r_two_zero) is None

    # Positive control: adding one single-edge marked pass confirms 2 front corners -> grade 9.
    f_marked = f_tied.copy()
    scans.mark_edge(f_marked, "top")
    r_two_conf = app_cards.measure_images([(f_tied, b_marked, True, 600), (f_marked, b_marked, True, 600)], 600)
    assert r_two_conf["corners_seen"] == "2" and r_two_conf["condition_grade"] == "9"
    assert prices.scan_grade(r_two_conf) == 9

    # Positive control: adding an intact pass at 600 dpi confirms all 8 corners -> PSA 10.
    r_full = app_cards.measure_images([(f_tied, b_marked, True, 600), (f_tied, b_intact, False, 600)], 600)
    assert r_full["corners_seen"] == "4" and r_full["back_corners_seen"] == "4"
    assert r_full["condition_grade"] == "10" and prices.scan_grade(r_full) == 10

    # Positive control: 1 confirmed clean corner on a 2-way tied framed pass still allows grade 9.
    w75 = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    body75 = w75.crop((10, 10, w75.width - 10, w75.height - 10))
    f_one_conf = ImageOps.expand(_wear_corner(body75, "top-right", 36, BACKING), (14, 3, 3, 14), BACKING)
    b_one = paper(100, 100, reverse=True).resize(f_one_conf.size)
    scans.mark_edge(b_one, "top")
    r_one = app_cards.measure_images([(f_one_conf, b_one, True, 300)], 300)
    assert r_one["corners_seen"] == "1" and r_one["condition_grade"] == "9" and prices.scan_grade(r_one) == 9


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
