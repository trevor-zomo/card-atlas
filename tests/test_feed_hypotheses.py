"""Focused regression and control tests for tied feed-edge hypotheses across all four rotations.

Covers F74 material findings #3a (mixed backed/clipped warp fill), #3b (visible worn corners,
plain centering_cropped tie-breaking, and narrow plain borders), #3c (asymmetric tied header
conflicts), #4 (tied clipped framed backs), unambiguous controls, and linked multi-pass paths.
"""

from __future__ import annotations

import json
from contextlib import closing

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    confidence,
    defects,
    grader,
    identify,
    prices,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_framed_rotation import BACKING, scan
from test_nested_surround import COOL_BACKING, _card_face
from test_print_frame import card


@pytest.fixture(autouse=True)
def _stub_hardware(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Forbidden hardware/network/external call")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "scan_into_library"):
        if hasattr(capture, name):
            monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    monkeypatch.setattr(grader, "_request_grade", forbidden)
    monkeypatch.setattr(grader, "fetch_health", forbidden)


def _wear_corner(image: Image.Image, corner: str, size: int, bg: tuple[int, int, int]) -> Image.Image:
    arr = np.asarray(image).copy()
    h, w = arr.shape[:2]
    for dy in range(size):
        for dx in range(size - dy):
            y = dy if "top" in corner else h - 1 - dy
            x = dx if "left" in corner else w - 1 - dx
            arr[y, x] = bg
    return Image.fromarray(arr)


def _inspect_single_front(root, image: Image.Image, dpi: int, card_id: str, note: str = capture.NOTE_CUT_OFF) -> dict:
    (root / "images").mkdir(exist_ok=True)
    app.save_settings(root, {"auto": False, "notify": False})
    rel = f"images/{card_id}.jpg"
    image.save(root / rel, dpi=(dpi, dpi), quality=100, subsampling=0)
    app.write_catalogue(root, [], [dict(card_id=card_id, batch="B", front_file=rel, dpi=str(dpi), note=note)])
    with closing(app.CardApp(root, "", "")) as api:
        return api.inspect_card(card_id)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3a_mixed_fill_offcenter_framed_front_is_withheld_across_all_rotations(tmp_path, turn):
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    front_base = ImageOps.expand(whole.crop((0, 80, whole.width, whole.height)), (0, 12, 12, 0), 0)
    back_base = paper(100, 100, reverse=True).resize(front_base.size)

    front = scans.rotated_card(front_base, turn)
    back = scans.rotated_card(back_base, turn)
    assert len(centering.scan_start_candidates(front)) == 2

    res = app_cards.measure_images([(front, back, True, 600)], 600)
    assert prices.scan_grade(res) is None
    assert not res.get("centering_worst") and not res.get("centering_inferred")
    assert res["condition_grade"] == ""
    assert res["corners_seen"] == "1"
    assert res[confidence.EDGE_COLUMN] == "[null,5,7]"

    det = defects.inspect(front, 600, "front", cut_off=True, other=back, with_severity=True)["defects"]
    assert det["ceiling"] is None and det["without_shadows"] is None and det["limiters"] == []

    inspected = _inspect_single_front(tmp_path, front, 600, f"m{turn}")
    assert inspected["measured"] is False and inspected.get("uncertain_edge") is True
    assert not {"left_ratio", "top_ratio", "feed_edge", "inferred_edge"} & inspected.keys()

    rev = confidence.review({"card_id": "c1", "front_file": "f.jpg", "back_file": "b.jpg", "dpi": "600",
                             "note": capture.NOTE_CUT_OFF} | res, 600, {})
    assert rev["edge_status"] == "sensitive" and rev["ai_paused"]


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3a_mixed_fill_centered_and_dark_framed_fronts_stay_withheld_and_sensitive(tmp_path, turn):
    # Centered 1975 Topps mixed fill: never collapses [null,9] into stable [9].
    w75 = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    p75 = ImageOps.expand(w75.crop((0, 0, w75.width - 20, w75.height)), (0, 10, 10, 0), 0)
    b75 = paper(100, 100, reverse=True).resize(p75.size)
    res75 = app_cards.measure_images([(scans.rotated_card(p75, turn), scans.rotated_card(b75, turn), True, 300)], 300)
    assert prices.scan_grade(res75) is None and not res75.get("centering_worst")
    assert res75["condition_grade"] == "" and res75[confidence.EDGE_COLUMN] == "[null,9]"

    # 1971 Topps dark-framed mixed fill: top clipped + black fill, right backed + black fill.
    w71 = scan("black", scale=1, margins=(30, 30, 215, 35))
    p71 = ImageOps.expand(w71.crop((0, 40, w71.width, w71.height)), (0, 10, 10, 0), 0)
    b71 = paper(100, 100, reverse=True).resize(p71.size)
    f71 = scans.rotated_card(p71, turn)
    res71 = app_cards.measure_images([(f71, scans.rotated_card(b71, turn), True, 300)], 300)
    assert prices.scan_grade(res71) is None and not res71.get("centering_worst")
    assert json.loads(res71[confidence.EDGE_COLUMN])[0] is None
    inspected = _inspect_single_front(tmp_path, f71, 300, f"d{turn}")
    assert inspected["measured"] is False and inspected.get("uncertain_edge") is True


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3a_mixed_fill_with_real_worn_corner_preserves_damage_while_withholding_centering(turn):
    whole = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    body = whole.crop((20, 20, whole.width - 20, whole.height - 20))
    worn_body = _wear_corner(body, "bottom-left", 48, BACKING)
    rebacked = ImageOps.expand(worn_body, 20, BACKING)
    mixed = ImageOps.expand(rebacked.crop((0, 80, rebacked.width, rebacked.height)), (0, 12, 12, 0), 0)
    back = paper(100, 100, reverse=True).resize(mixed.size)

    res = app_cards.measure_images([(scans.rotated_card(mixed, turn), scans.rotated_card(back, turn), True, 600)], 600)
    assert not res.get("centering_worst") and prices.scan_grade(res) is None
    assert res["condition_grade"] == "4"
    assert float(res["corner_wear"]) > 1.0


@pytest.mark.parametrize("worn_corner,expected_grade,expected_edges", [
    ("top-left", 5, "[5,9]"),
    ("bottom-right", 5, "[5,9]"),
    # Every hypothesis sees this damaged corner. The only other tip
    # changes with the feed, so it cannot grant the one-corner allowance.
    ("bottom-left", 4, "[4,5]"),
    ("top-right", 9, "[9]"),  # Shared by both tied edges (right and top): excluded under every hypothesis.
])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3b_tied_framed_corners_keep_true_wear_and_rotation_invariance(
    worn_corner, expected_grade, expected_edges, turn
):
    whole = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    body = _wear_corner(whole.crop((10, 10, whole.width - 10, whole.height - 10)), worn_corner, 24, BACKING)
    framed = ImageOps.expand(body, (14, 3, 3, 14), BACKING)
    back = paper(100, 100, reverse=True).resize(framed.size)

    f, b = scans.rotated_card(framed, turn), scans.rotated_card(back, turn)
    res = app_cards.measure_images([(f, b, True, 300)], 300)
    assert res["condition_grade"] == str(expected_grade)
    assert prices.scan_grade(res) == expected_grade
    assert res[confidence.EDGE_COLUMN] == expected_edges
    if worn_corner == "bottom-left":
        assert res["corners_seen"] == "1"
        # If either direction is independently established, both tips are real.
        candidates = centering.scan_start_candidates(f)
        assert len(candidates) == 2
        for edge in candidates:
            fixed = f.copy()
            scans.mark_edge(fixed, edge)
            measured = app_cards.measure_images([(fixed, b, True, 300)], 300)
            assert measured["corners_seen"] == "2" and prices.scan_grade(measured) == 5
    if expected_grade in (4, 5):
        assert float(res["corner_wear"]) > 1.0
    else:
        assert float(res["corner_wear"]) < 0.1
    det = defects.inspect(f, 300, "front", cut_off=True, other=b)["defects"]
    assert det["ceiling"] == expected_grade


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3b_tied_plain_four_way_and_back_wear_and_no_arbitrary_cropped_side(turn):
    # Plain 2-way tie with worn corner on a tied edge: keeps wear, never guesses centering_cropped.
    plain_body = _wear_corner(
        _card_face((168, 45, 32), size=(750, 1050), margins=(50, 50, 50, 50), photo=True),
        "top-left", 24, COOL_BACKING,
    )
    plain_2tie = ImageOps.expand(plain_body, (14, 3, 3, 14), COOL_BACKING)
    bp = paper(100, 100, reverse=True).resize(plain_2tie.size)
    rp = app_cards.measure_images(
        [(scans.rotated_card(plain_2tie, turn), scans.rotated_card(bp, turn), True, 300)], 300
    )
    assert rp["condition_grade"] == "5" and prices.scan_grade(rp) == 5
    assert float(rp["corner_wear"]) > 1.0
    assert not rp.get("centering_cropped")
    assert rp[confidence.EDGE_COLUMN] == "[5,9]"

    # 4-way tie with equal backing on all 4 edges and 1 worn corner: never erases damage on 0/270 vs 90/180.
    plain_4tie = ImageOps.expand(plain_body, 14, COOL_BACKING)
    r4 = app_cards.measure_images(
        [(scans.rotated_card(plain_4tie, turn), scans.rotated_card(bp, turn), True, 300)], 300
    )
    assert r4["condition_grade"] == "5" and prices.scan_grade(r4) == 5
    assert float(r4["corner_wear"]) > 1.0
    assert not r4.get("centering_cropped") and r4[confidence.EDGE_COLUMN] == "[5,9]"

    # Tied BACK with 3px backing on 2 edges and worn corner on one tied edge, paired with 1-choice front.
    clean_front = paper(100, 100).resize(plain_2tie.size)
    scans.mark_edge(clean_front, "top")
    rb = app_cards.measure_images(
        [(scans.rotated_card(clean_front, turn), scans.rotated_card(plain_2tie, turn), True, 300)], 300
    )
    assert rb["condition_grade"] == "5" and prices.scan_grade(rb) == 5
    assert float(rb["corner_wear"]) > 1.0 and rb[confidence.EDGE_COLUMN] == "[5,9]"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3b_narrow_plain_border_on_tied_edge_is_withheld_across_all_rotations(tmp_path, turn):
    narrow = Image.new("RGB", (750, 1050), (246, 244, 236))
    narrow.paste((150, 40, 40), (50, 50, 750 - 8, 1050 - 50))
    im = ImageOps.expand(narrow, (14, 3, 3, 14), (198, 207, 215))

    f = scans.rotated_card(im, turn)
    res = app_cards.measure_images([(f, None, True, 300)], 300)
    assert not res.get("centering_worst") and prices.scan_grade(res) is None
    assert res[confidence.EDGE_COLUMN] == "[null,4]"

    inspected = _inspect_single_front(tmp_path, f, 300, f"n{turn}")
    assert inspected["measured"] is False and inspected.get("uncertain_edge") is True


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3b_tied_front_preserves_real_border_discolouration_across_all_rotations(turn):
    body = _card_face((245, 245, 238), size=(750, 1050), margins=(50, 50, 50, 50), photo=True)
    arr = np.asarray(body).copy()
    # Heavy warm toning across top-left corner inside the border (touches tied top edge).
    arr[2:22, 2:22] = (220, 185, 130)
    im = ImageOps.expand(Image.fromarray(arr), (14, 3, 3, 14), COOL_BACKING)
    back = paper(100, 100, reverse=True).resize(im.size)

    res = app_cards.measure_images([(scans.rotated_card(im, turn), scans.rotated_card(back, turn), True, 300)], 300)
    assert prices.scan_grade(res) == 6 and float(res["border_marks"]) > 0.25 and float(res["corner_wear"]) < 0.1
    assert res[confidence.EDGE_COLUMN] == "[6,9]"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f3c_asymmetric_tied_header_conflict_flags_all_surfaces_across_all_rotations(tmp_path, turn):
    base = card(margins=(45, 47, 135, 115))
    arr = np.asarray(base)
    diff = np.abs(arr.astype(int) - arr[0, 0].astype(int)).max(axis=2) > 15
    ys, xs = np.nonzero(diff)
    im = base.crop((0, int(ys.min()) + 36, int(xs.max()) - 2, base.height))
    b_im = paper(100, 100, reverse=True).resize(im.size)

    f, b = scans.rotated_card(im, turn), scans.rotated_card(b_im, turn)
    res = app_cards.measure_images([(f, b, True, 300)], 300)
    assert res.get(scan_backing.PRINT_CONFLICT) == "front"
    assert not res.get("centering_worst") and not res.get("centering_inferred")
    assert prices.scan_grade(res) is None
    assert res[confidence.EDGE_COLUMN] == "[null,5]"

    det_front = defects.inspect(f, 300, "front", cut_off=True, other=b, with_severity=True, with_recovery=True)[
        "defects"
    ]
    assert det_front["print_frame"]["conflict"] is True
    assert det_front["ceiling"] is None and det_front["without_shadows"] is None and det_front["limiters"] == []

    det_back = defects.inspect(b, 300, "back", cut_off=True, other=f)["defects"]
    assert det_back["ceiling"] is None and det_back["limiters"] == []

    inspected = _inspect_single_front(tmp_path, f, 300, f"h{turn}")
    assert inspected["measured"] is False
    assert inspected["print_frame"]["conflict"] is True
    assert not {"left_ratio", "top_ratio", "feed_edge", "inferred_edge"} & inspected.keys()


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f4_tied_clipped_framed_back_enforces_universal_grade8_limit_across_all_rotations(turn):
    bw = scan("colour", scale=1, margins=(10, 95, 165, 85), split=165 + 480)
    bc = bw.crop((0, 0, bw.width - 12, bw.height - 12))
    pf = paper(100, 100).resize(bc.size)
    scans.mark_edge(pf, "top")

    f, b = scans.rotated_card(pf, turn), scans.rotated_card(bc, turn)
    res = app_cards.measure_images([(f, b, True, 300)], 300)
    assert res["condition_grade"] == "8"
    assert prices.scan_grade(res) == 8
    assert res[confidence.EDGE_COLUMN] == "[8]"
    assert not res.get(scan_backing.PRINT_CONFLICT)

    det = defects.inspect(f, 300, "front", cut_off=True, other=b)["defects"]
    assert det["ceiling"] == 8
    assert {"side": "back", "metric": "centering", "location": ""} in det["limiters"]


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f4_tied_mixed_fill_and_header_flip_framed_backs_never_upgrade_grade8(turn):
    # Mixed-fill tied back: left clipped (reconstructed -> 89% cap 9), top backed (left=9/90 -> 90.9% cap 8).
    bw_mix = scan("colour", scale=1, margins=(11, 90, 185, 95), split=185 + 480)
    bc_mix = ImageOps.expand(bw_mix.crop((12, 0, bw_mix.width, bw_mix.height)), (12, 12, 0, 0), 0)
    cands_mix = centering.scan_start_candidates(bc_mix)
    assert len(cands_mix) == 2
    pf_mix = paper(100, 100).resize(bc_mix.size)
    scans.mark_edge(pf_mix, "top")

    r_mix = app_cards.measure_images(
        [(scans.rotated_card(pf_mix, turn), scans.rotated_card(bc_mix, turn), True, 300)], 300
    )
    assert r_mix["condition_grade"] == "8" and prices.scan_grade(r_mix) == 8
    assert r_mix[confidence.EDGE_COLUMN] == "[8,9]"

    # Tied clipped back where top clip flips header side between the two hypotheses, both capping at 8.
    bw_flip = scan("colour", scale=1, margins=(10, 93, 135, 130), split=135 + 480)
    bc_flip = bw_flip.crop((0, 38, bw_flip.width - 12, bw_flip.height))
    cands_flip = centering.scan_start_candidates(bc_flip)
    assert len(cands_flip) == 2
    ms_flip = [centering.measure_centering(bc_flip, e) for e in cands_flip]
    assert all(m is not None for m in ms_flip) and ms_flip[0].top_share != ms_flip[1].top_share
    pf_flip = paper(100, 100).resize(bc_flip.size)
    scans.mark_edge(pf_flip, "top")

    r_flip = app_cards.measure_images(
        [(scans.rotated_card(pf_flip, turn), scans.rotated_card(bc_flip, turn), True, 300)], 300
    )
    assert r_flip["condition_grade"] == "8" and prices.scan_grade(r_flip) == 8
    assert r_flip[confidence.EDGE_COLUMN] == "[8]"
    assert not r_flip.get(scan_backing.PRINT_CONFLICT)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_unambiguous_evidence_has_no_blanket_holds(turn):
    # Unambiguous single-edge clipped framed front keeps its inferred grade and empty feed_edge_ceilings.
    w75 = scan("colour", scale=1, margins=(45, 45, 195, 55), split=195 + 480)
    clipped = w75.crop((0, 40, w75.width, w75.height))
    scans.mark_edge(clipped, "top")
    back = paper(100, 100, reverse=True).resize(clipped.size)
    scans.mark_edge(back, "top")
    expected_edge = ("top", "right", "bottom", "left")[turn // 90]

    r_clip = app_cards.measure_images(
        [(scans.rotated_card(clipped, turn), scans.rotated_card(back, turn), True, 300)], 300
    )
    assert r_clip.get("centering_inferred") == expected_edge
    assert prices.scan_grade(r_clip) == 5
    assert r_clip[confidence.EDGE_COLUMN] == "[]"

    # Unambiguous intact card keeps full grade and no feed tie.
    intact_back = paper(100, 100, reverse=True).resize(w75.size)
    r_intact = app_cards.measure_images(
        [(scans.rotated_card(w75, turn), scans.rotated_card(intact_back, turn), False, 300)], 300
    )
    assert prices.scan_grade(r_intact) == 5
    assert not r_intact.get("centering_inferred") and r_intact[confidence.EDGE_COLUMN] == "[]"

    # Unambiguous single-edge clipped plain front retains centering_cropped.
    plain_clip = paper(100, 100, clip="top", amount=20)
    plain_back = paper(100, 100, clip="top", amount=20, reverse=True)
    r_plain = app_cards.measure_images(
        [(scans.rotated_card(plain_clip, turn), scans.rotated_card(plain_back, turn), True, 600)], 600
    )
    assert r_plain.get("centering_cropped") == expected_edge
    assert r_plain[confidence.EDGE_COLUMN] == "[]"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_linked_tied_sharp_pass_never_fabricates_fourth_corner_or_psa10_and_intact_resolves(turn):
    # Pass 1: 600 dpi exact 2-way tied sharp front (3px backing on right and top -> candidates=("right", "top")).
    body = _card_face((168, 45, 32), size=(1500, 2100), margins=(100, 100, 100, 100), photo=True)
    tied_front = ImageOps.expand(body, (28, 3, 3, 28), COOL_BACKING)
    assert len(centering.scan_start_candidates(tied_front)) == 2
    tied_back = paper(100, 100, reverse=True).resize(tied_front.size)
    scans.mark_edge(tied_back, "top")

    # Pass 2: 600 dpi unambiguous pass clipped on left (sees tr, br; excludes tl, bl).
    left_front = ImageOps.expand(body, (0, 28, 28, 28), COOL_BACKING)
    scans.mark_edge(left_front, "left")
    left_back = paper(100, 100, clip="bottom", amount=20, reverse=True).resize(left_front.size)
    scans.mark_edge(left_back, "bottom")

    f1, b1 = scans.rotated_card(tied_front, turn), scans.rotated_card(tied_back, turn)
    f2, b2 = scans.rotated_card(left_front, turn), scans.rotated_card(left_back, turn)
    joined_partial = app_cards.measure_images([(f1, b1, True, 600), (f2, b2, True, 600)], 600)
    # Hypothesis ("top", "left") leaves top-left unseen (3 corners -> grade 9). Never guess ("right", "left") -> 10.
    assert joined_partial["corners_seen"] == "3"
    assert joined_partial["condition_grade"] == "9"
    assert prices.scan_grade(joined_partial) == 9
    assert joined_partial[confidence.EDGE_COLUMN] == "[9,10]"

    # Control: when Pass 2 is completely intact (all 4 corners visible), no blanket hold -> PSA 10.
    intact_front = ImageOps.expand(body, 28, COOL_BACKING)
    intact_back = paper(100, 100, reverse=True).resize(intact_front.size)
    fi, bi = scans.rotated_card(intact_front, turn), scans.rotated_card(intact_back, turn)
    joined_intact = app_cards.measure_images([(f1, b1, True, 600), (fi, bi, False, 600)], 600)
    assert joined_intact["corners_seen"] == "4" and joined_intact["back_corners_seen"] == "4"
    assert joined_intact["condition_grade"] == "10" and prices.scan_grade(joined_intact) == 10
    assert joined_intact[confidence.EDGE_COLUMN] == "[10]"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_linked_tied_plain_mixed_fill_never_averages_clipped_fragment_into_complete_pass(turn):
    # True 70/30 plain card (top=140, bottom=60 -> grade 8).
    # Pass 1: top clipped 80px (visible 60/60 -> fake 50/50), right intact, black warp fill on both -> tied!
    full = paper(140, 60)
    p1 = ImageOps.expand(full.crop((0, 14 + 80, full.width, full.height)), (0, 12, 12, 0), 0)
    assert len(centering.scan_start_candidates(p1)) == 2
    # Pass 2: opposite-edge scan clipped on bottom (shows complete top=140, left/right=100).
    p2 = paper(140, 60, clip="bottom", amount=15)

    res = app_cards.measure_images(
        [(scans.rotated_card(p1, turn), None, True, 600), (scans.rotated_card(p2, turn), None, True, 600)], 600
    )
    assert res["centering_worst"] == "70"
    assert prices.centring_grade(res) == 8 and prices.scan_grade(res) == 8
    assert not res.get("centering_cropped")
    assert res[confidence.EDGE_COLUMN] == "[8,9]"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_linked_mixed_fill_worn_conflict_and_tied_back_paths(turn):
    # 1. Mixed-fill framed front + intact pass: intact pass supplies true 83/17 (grade 5) with no blanket hold.
    w75_off = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    p_mix = ImageOps.expand(w75_off.crop((0, 80, w75_off.width, w75_off.height)), (0, 12, 12, 0), 0)
    b_intact = paper(100, 100, reverse=True).resize(w75_off.size)
    b_mix = paper(100, 100, reverse=True).resize(p_mix.size)
    scans.mark_edge(b_mix, "top")
    r_mix = app_cards.measure_images([
        (scans.rotated_card(p_mix, turn), scans.rotated_card(b_mix, turn), True, 600),
        (scans.rotated_card(w75_off, turn), scans.rotated_card(b_intact, turn), False, 600),
    ], 600)
    assert r_mix["centering_worst"] == "83" and prices.scan_grade(r_mix) == 5

    # 2. Tied worn front + unambiguous pass that excludes the worn corner: true 1.49mm wear is kept.
    w75_c = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    worn_body = _wear_corner(w75_c.crop((10, 10, w75_c.width - 10, w75_c.height - 10)), "top-left", 24, BACKING)
    p_tied_worn = ImageOps.expand(worn_body, (14, 3, 3, 14), BACKING)
    p_top_clip = ImageOps.expand(worn_body, (14, 0, 14, 14), BACKING)
    scans.mark_edge(p_top_clip, "top")
    r_worn = app_cards.measure_images([
        (scans.rotated_card(p_tied_worn, turn), None, True, 300),
        (scans.rotated_card(p_top_clip, turn), None, True, 300),
    ], 300)
    assert r_worn["condition_grade"] == "5" and prices.scan_grade(r_worn) == 5
    assert float(r_worn["corner_wear"]) > 1.0

    # 3. Asymmetric tied header conflict + intact pass: conflict vetoes the group in every turn.
    base = card(margins=(45, 47, 135, 115))
    arr = np.asarray(base)
    diff = np.abs(arr.astype(int) - arr[0, 0].astype(int)).max(axis=2) > 15
    ys, xs = np.nonzero(diff)
    im3c = base.crop((0, int(ys.min()) + 36, int(xs.max()) - 2, base.height))
    r_conf = app_cards.measure_images([
        (scans.rotated_card(im3c, turn), None, True, 300),
        (scans.rotated_card(base, turn), None, False, 300),
    ], 300)
    assert r_conf.get(scan_backing.PRINT_CONFLICT) == "front" and prices.scan_grade(r_conf) is None

    # 4. Tied clipped framed back (with header-side flip across tied choices) + intact centered back:
    # intact back resolves the tied back without a false centering_conflict.
    bw_flip = scan("colour", scale=1, margins=(10, 93, 135, 130), split=135 + 480)
    bc_flip = bw_flip.crop((0, 38, bw_flip.width - 12, bw_flip.height))
    bw_clean = scan("colour", scale=1, margins=(45, 45, 165, 85), split=165 + 480)
    pf = paper(100, 100).resize(bc_flip.size)
    scans.mark_edge(pf, "top")
    pf2 = paper(100, 100).resize(bw_clean.size)
    r_back = app_cards.measure_images([
        (scans.rotated_card(pf, turn), scans.rotated_card(bc_flip, turn), True, 300),
        (scans.rotated_card(pf2, turn), scans.rotated_card(bw_clean, turn), False, 300),
    ], 300)
    assert not r_back.get(scan_backing.PRINT_CONFLICT)
    assert r_back["condition_grade"] == "9" and prices.scan_grade(r_back) == 9


def test_borders_apart_handles_tied_mixed_fill_without_comparing_hypothetical_edges(tmp_path):
    (tmp_path / "images").mkdir()
    w75_off = scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    p_mix = ImageOps.expand(w75_off.crop((0, 80, w75_off.width, w75_off.height)), (0, 12, 12, 0), 0)
    b = paper(100, 100, reverse=True).resize(w75_off.size)
    w75_off.save(tmp_path / "images/intact.jpg", dpi=(600, 600), quality=100, subsampling=0)
    b.save(tmp_path / "images/back.jpg", dpi=(600, 600), quality=100, subsampling=0)

    results = set()
    for turn in (0, 90, 180, 270):
        rot = scans.rotated_card(p_mix, turn)
        rot.save(tmp_path / f"images/mix{turn}.jpg", dpi=(600, 600), quality=100, subsampling=0)
        row_a = dict(card_id=f"a{turn}", front_file=f"images/mix{turn}.jpg", back_file="images/back.jpg",
                     dpi="600", note=capture.NOTE_CUT_OFF)
        row_b = dict(card_id="b", front_file="images/intact.jpg", back_file="images/back.jpg", dpi="600")
        results.add(app_cards.borders_apart(tmp_path, row_a, row_b))
    # Mixed-fill front has hypothetical made_up centering across tied edges; borders_apart must not
    # depend on rotation order (back still supplies 2+ non-tied axes or returns consistent distance).
    assert len(results) == 1
