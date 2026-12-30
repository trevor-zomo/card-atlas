"""Focused offline regression and control tests for F78 findings #2, #3, #4, #5, and #7.

Covers:
  - #2: Tied backs where one hypothesis is None still enforce supported grade-8 back centering limits.
  - #3: Unresolved tied fronts preserve observed border marks without asserting unestablished geometry.
  - #4: Per-start surround state on BorderAnalysis prevents one hypothesis from poisoning another.
  - #5: Combined tied plain directional passes are order- and rotation-invariant and monotonic.
  - #7: >16 linked tied-pass combinations stay bounded in time, conservative, and rotation/order-invariant.
"""

from __future__ import annotations

import time
from contextlib import closing
from itertools import permutations

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    condition,
    confidence,
    defects,
    grader,
    identify,
    prices,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_condition import BACKING as COND_BACKING
from test_feed_hypotheses import _wear_corner
from test_framed_rotation import scan as framed_scan
from test_nested_surround import COOL_BACKING, _card_face


@pytest.fixture(autouse=True)
def _stub_external(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Forbidden external/hardware/network call")

    monkeypatch.setattr(capture, "scanner_installed", lambda: False)
    for name in ("list_scanners", "find_scanner", "inspect_scanner", "scan_pages", "scan_into_library"):
        if hasattr(capture, name):
            monkeypatch.setattr(capture, name, forbidden)
    monkeypatch.setattr(identify, "_ask", forbidden)
    monkeypatch.setattr(identify, "read_card", forbidden)
    monkeypatch.setattr(grader, "grade_for_model", forbidden)
    monkeypatch.setattr(grader, "_request_grade", forbidden)
    monkeypatch.setattr(grader, "fetch_health", forbidden)


def _inspect_single_front(root, image: Image.Image, dpi: int, card_id: str, note: str = capture.NOTE_CUT_OFF) -> dict:
    (root / "images").mkdir(exist_ok=True)
    app.save_settings(root, {"auto": False, "notify": False})
    rel = f"images/{card_id}.png"
    image.save(root / rel, dpi=(dpi, dpi))
    app.write_catalogue(root, [], [dict(card_id=card_id, batch="B", front_file=rel, dpi=str(dpi), note=note)])
    with closing(app.CardApp(root, "", "")) as api:
        return api.inspect_card(card_id)


# --- Finding #2: tied back with one None hypothesis keeps supported grade-8 limit ---


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f78_2_tied_plain_narrow_back_with_one_none_keeps_grade8_limit(turn):
    narrow_back = Image.new("RGB", (750, 1050), (246, 244, 236))
    narrow_back.paste((150, 40, 40), (95, 50, 750 - 8, 1050 - 50))
    narrow_back = ImageOps.expand(narrow_back, (14, 3, 3, 14), COOL_BACKING)
    clean_front = paper(100, 100).resize(narrow_back.size)
    scans.mark_edge(clean_front, "top")
    assert len(centering.scan_start_candidates(narrow_back)) == 4
    assert centering.measure_centering(narrow_back, "right") is None
    assert centering.measure_centering(narrow_back, "top").worst > 90.0

    f, b = scans.rotated_card(clean_front, turn), scans.rotated_card(narrow_back, turn)
    ctrl = app_cards.measure_images([(f, b, False, 300)], 300)
    tied = app_cards.measure_images([(f, b, True, 300)], 300)
    assert prices.scan_grade(ctrl) == 8
    assert tied["condition_grade"] == "8" and prices.scan_grade(tied) == 8
    assert tied["back_corners_seen"] == "0"
    assert tied[confidence.EDGE_COLUMN] == "[8,9]"
    assert not tied.get(scan_backing.PRINT_CONFLICT)

    det = defects.inspect(f, 300, "front", cut_off=True, other=b)["defects"]
    assert det["ceiling"] == 8
    assert {"side": "back", "metric": "centering", "location": ""} in det["limiters"]


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f78_2_tied_clipped_framed_back_with_one_none_keeps_grade8_and_links_cleanly(turn):
    bw_clip = framed_scan("colour", scale=1, margins=(10, 95, 165, 85), split=165 + 480)
    bc_mix = ImageOps.expand(bw_clip.crop((0, 80, bw_clip.width, bw_clip.height)), (0, 12, 12, 0), 0)
    pf_mix = paper(100, 100).resize(bc_mix.size)
    scans.mark_edge(pf_mix, "top")
    assert centering.scan_start_candidates(bc_mix) == ("right", "top")
    assert centering.measure_centering(bc_mix, "right") is None
    assert centering.measure_centering(bc_mix, "top").worst > 90.0

    f, b = scans.rotated_card(pf_mix, turn), scans.rotated_card(bc_mix, turn)
    tied = app_cards.measure_images([(f, b, True, 300)], 300)
    assert tied["condition_grade"] == "8" and prices.scan_grade(tied) == 8
    assert tied["back_corners_seen"] == "0"
    assert tied[confidence.EDGE_COLUMN] == "[8,9]"
    assert "the back could not be looked at" not in tied["condition_note"]
    assert not tied.get(scan_backing.PRINT_CONFLICT)

    det = defects.inspect(f, 300, "front", cut_off=True, other=b)["defects"]
    assert det["ceiling"] == 8
    assert {"side": "back", "metric": "centering", "location": ""} in det["limiters"]

    # Linking with an intact pass of another header orientation never raises a false back conflict.
    bw_other = framed_scan("colour", scale=1, margins=(45, 45, 85, 165), split=85 + 480)
    pf_other = paper(100, 100).resize(bw_other.size)
    linked = app_cards.measure_images([
        (f, b, True, 300),
        (scans.rotated_card(pf_other, turn), scans.rotated_card(bw_other, turn), False, 300),
    ], 300)
    assert not linked.get(scan_backing.PRINT_CONFLICT)


# --- Finding #3: preserve real border marks without asserting unestablished geometry ---


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f78_3_narrow_plain_front_preserves_stain_without_asserting_centering(tmp_path, turn):
    narrow_marked = Image.new("RGB", (750, 1050), (246, 244, 236))
    narrow_marked.paste((150, 40, 40), (50, 50, 750 - 8, 1050 - 50))
    arr = np.asarray(narrow_marked).copy()
    arr[1050 - 22:1050 - 2, 2:22] = (210, 165, 110)
    narrow_marked = ImageOps.expand(Image.fromarray(arr), (14, 3, 3, 14), COOL_BACKING)
    back_m = paper(100, 100, reverse=True).resize(narrow_marked.size)
    scans.mark_edge(back_m, "top")

    f, b = scans.rotated_card(narrow_marked, turn), scans.rotated_card(back_m, turn)
    res = app_cards.measure_images([(f, b, True, 300)], 300)
    assert res["condition_grade"] == "6"
    assert float(res["border_marks"]) > 0.5
    assert res["corners_seen"] == "0"
    assert not res.get("centering_worst") and prices.scan_grade(res) is None
    assert "provisional limit only" in res["condition_note"]

    # Inspection remains safe (no AttributeError on plain shadow analysis) and asserts no centering.
    det = defects.inspect(f, 300, "front", cut_off=True, other=b, with_severity=True, with_recovery=True)
    assert det["print_path"] is None
    assert max(det["corner_marks_pct"].values()) > 50.0
    assert det["defects"]["ceiling"] is None

    inspected = _inspect_single_front(tmp_path, f, 300, f"nm{turn}")
    assert inspected["measured"] is False and inspected.get("uncertain_edge") is True


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f78_3_mixed_fill_framed_front_keeps_confirmed_chip_and_blocks_linked_upgrade(turn):
    w75 = framed_scan("colour", scale=2, margins=(45, 45, 165, 85), split=165 + 480)
    w75_arr = np.asarray(w75).copy()
    h75 = w75_arr.shape[0]
    w75_arr[h75 - 20 - 38:h75 - 20, 20:20 + 38] = (195, 188, 178)
    w75_chipped = Image.fromarray(w75_arr)
    p1_mix = ImageOps.expand(w75_chipped.crop((0, 80, w75_chipped.width, w75_chipped.height)), (0, 12, 12, 0), 0)
    p2_bot = w75_chipped.crop((0, 0, w75_chipped.width, w75_chipped.height - 40))
    scans.mark_edge(p2_bot, "bottom")
    b75 = paper(100, 100, reverse=True).resize(w75_chipped.size)
    b75_1 = b75.resize(p1_mix.size)
    scans.mark_edge(b75_1, "top")
    b75_2 = b75.resize(p2_bot.size)
    scans.mark_edge(b75_2, "bottom")

    f1, b1 = scans.rotated_card(p1_mix, turn), scans.rotated_card(b75_1, turn)
    f2, b2 = scans.rotated_card(p2_bot, turn), scans.rotated_card(b75_2, turn)

    single = app_cards.measure_images([(f1, b1, True, 600)], 600)
    assert single["corners_seen"] == "1"
    assert single["condition_grade"] == "6"
    assert float(single["border_marks"]) > 0.5
    assert not single.get("centering_worst") and prices.scan_grade(single) is None
    assert condition.inspect_boundary(f1, 600, "front", True)["print_path"] is None

    for pair in ([(f1, b1, True, 600), (f2, b2, True, 600)], [(f2, b2, True, 600), (f1, b1, True, 600)]):
        linked = app_cards.measure_images(pair, 600)
        assert linked["condition_grade"] == "6" and prices.scan_grade(linked) == 6
        assert float(linked["border_marks"]) > 0.5
        assert linked["corners_seen"] == "3"
        assert linked[confidence.EDGE_COLUMN] == "[6]"


def test_f78_3_clean_unresolved_mixed_fill_stays_withheld_and_rotation_invariant():
    whole = framed_scan("colour", scale=2, margins=(45, 45, 195, 55), split=195 + 480)
    front_base = ImageOps.expand(whole.crop((0, 80, whole.width, whole.height)), (0, 12, 12, 0), 0)
    back_base = paper(100, 100, reverse=True).resize(front_base.size)
    scans.mark_edge(back_base, "top")
    sigs = set()
    for turn in (0, 90, 180, 270):
        r = app_cards.measure_images([
            (scans.rotated_card(front_base, turn), scans.rotated_card(back_base, turn), True, 600)
        ], 600)
        assert r["condition_grade"] == "" and prices.scan_grade(r) is None
        assert not r.get("centering_worst") and r["corners_seen"] == "1"
        sigs.add((r["condition_grade"], r["border_marks"], r["corners_seen"], r[confidence.EDGE_COLUMN]))
    assert len(sigs) == 1


# --- Finding #4: BorderAnalysis per-start surround isolation ---


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f78_4_shared_border_analysis_surround_does_not_poison_tied_framed_wear(turn):
    c_div = Image.new("RGB", (750, 1050), (155, 198, 205))
    c_div.paste((165, 202, 208), (0, 525, 750, 1050))
    c_div.paste((250, 250, 250), (45, 165, 705, 965))
    c_div.paste((60, 110, 70), (51, 171, 699, 959))
    c_div = _wear_corner(c_div, "bottom-left", 24, COND_BACKING)
    c_div_mix = ImageOps.expand(
        ImageOps.expand(c_div, 14, COND_BACKING).crop((0, 70, 778, 1078)),
        (0, 12, 12, 0), 0,
    )
    back = paper(100, 100, reverse=True).resize(c_div_mix.size)
    scans.mark_edge(back, "top")

    if turn == 0:
        shared = centering.BorderAnalysis(np.asarray(c_div_mix))
        assert shared.measure("right").landmark_conflict is True
        assert shared.surround_for("right") is True
        m_top = shared.measure("top")
        assert m_top is not None and m_top.framed and not m_top.landmark_conflict
        assert shared.surround_for("top") is None
        out_top = condition._outline(shared, 300, "front", m_top, "top")
        assert out_top is not None and out_top.wear["bottom-left"] > 1.4

    f, b = scans.rotated_card(c_div_mix, turn), scans.rotated_card(back, turn)
    res = app_cards.measure_images([(f, b, True, 300)], 300)
    assert res["condition_grade"] == "4"
    assert float(res["corner_wear"]) > 1.4
    assert res["corners_seen"] == "0"
    assert res.get(scan_backing.PRINT_CONFLICT) == "front"
    assert prices.scan_grade(res) is None
    assert res[confidence.EDGE_COLUMN] == "[null,4]"


def test_f78_4_false_surround_on_one_start_never_masks_none_on_another():
    arr = np.full((120, 120, 3), 240, dtype=np.uint8)
    face = centering.BorderAnalysis(arr)
    face._surround_by_start["right"] = False
    assert face.surround_for("right") is False
    assert face.surround_for("top") is None


# --- Finding #5: combined tied plain directional passes are order- and rotation-invariant ---


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_f78_5_combined_tied_plain_passes_are_order_and_rotation_invariant(turn):
    full70 = paper(140, 60)  # true 70/30 -> grade 8
    p_heavy = ImageOps.expand(full70.crop((0, 14 + 80, full70.width, full70.height)), (0, 12, 12, 0), 0)
    p_light = ImageOps.expand(full70.crop((0, 14 + 10, full70.width, full70.height)), (0, 12, 12, 0), 0)
    assert centering.scan_start_candidates(p_heavy) == ("right", "top")
    assert centering.scan_start_candidates(p_light) == ("right", "top")

    ph, pl = scans.rotated_card(p_heavy, turn), scans.rotated_card(p_light, turn)
    r_hl = app_cards.measure_images([(ph, None, True, 600), (pl, None, True, 600)], 600)
    r_lh = app_cards.measure_images([(pl, None, True, 600), (ph, None, True, 600)], 600)
    assert r_hl == r_lh
    assert r_hl["centering_worst"] == "68"
    assert prices.scan_grade(r_hl) == 8
    assert not r_hl.get("centering_cropped")
    assert r_hl[confidence.EDGE_COLUMN] == "[8,9]"


def test_f78_5_combined_tied_plain_monotonicity_four_way_and_associativity():
    # Centered 100/100 card: heavy clip 30/100 (grade 6) + light clip 90/100 (grade 10) never upgrades in either order.
    tied2 = frozenset({"right", "top"})
    heavy_c = centering.Centering(100, 100, 30, 100, tied_edges=tied2)
    light_c = centering.Centering(100, 100, 90, 100, tied_edges=tied2)
    hl, lh = centering.combined([heavy_c, light_c]), centering.combined([light_c, heavy_c])
    assert hl == lh
    assert hl.top_bottom == "23/77" and prices.centring_grade({"centering_worst": f"{hl.worst:.0f}"}) == 6

    # Exact departure tie (50/100 vs 200/100 -> 67/33 proven direction) in both orders.
    t_a = centering.Centering(100, 100, 50, 100, tied_edges=tied2)
    t_b = centering.Centering(100, 100, 200, 100, tied_edges=tied2)
    assert centering.combined([t_a, t_b]) == centering.combined([t_b, t_a])
    assert centering.combined([t_a, t_b]).top_bottom == "67/33"

    # 4-way tied passes (both sides of both axes clipped) stay order-invariant and keep 68/32.
    tied4 = frozenset({"left", "right", "top", "bottom"})
    p1 = centering.Centering(100, 100, 60, 60, tied_edges=tied4)
    p2 = centering.Centering(100, 100, 130, 60, tied_edges=tied4)
    p3 = centering.Centering(100, 100, 95, 60, tied_edges=tied4)
    results = {centering.combined(list(order)) for order in permutations([p1, p2, p3])}
    assert len(results) == 1
    merged = next(iter(results))
    assert merged.top_bottom == "68/32" and not merged.cropped
    # Associativity across incremental combinations.
    assert centering.combined([centering.combined([p1, p3]), p2]) == merged

    # Mixed DPI scaling invariance on tied plain passes.
    at_300 = centering.combined([p1.scaled(0.5), p2.scaled(0.5)])
    at_600 = centering.combined([p1, p2])
    assert at_300.worst == pytest.approx(at_600.worst) and at_300.top_bottom == at_600.top_bottom == "68/32"

    # Overlapping 2-way ties leaving one unique unresolved edge still set cropped and stay order-invariant.
    u1 = centering.Centering(100, 100, 60, 60, tied_edges=frozenset({"right", "top"}))
    u2 = centering.Centering(100, 100, 130, 60, tied_edges=frozenset({"left", "top"}))
    assert centering.combined([u1, u2]) == centering.combined([u2, u1])
    assert centering.combined([u1, u2]).cropped == "top"
    assert centering.combined([u1, u2]).top_bottom == "68/32"


# --- Finding #7: >16 linked tied combinations stay bounded, rotation- and order-invariant ---


def test_f78_7_budget_limit_not_enlarged_and_over_budget_passes_are_rotation_and_order_invariant():
    assert condition._MAX_TIED_COMBINATIONS == 16

    body_s = _card_face((168, 45, 32), size=(1500, 2100), margins=(100,) * 4, photo=True)
    p_2corners = ImageOps.expand(
        _wear_corner(_wear_corner(body_s, "top-left", 16, COOL_BACKING), "bottom-right", 16, COOL_BACKING),
        28, COOL_BACKING,
    )
    p_c = ImageOps.expand(body_s, 28, COOL_BACKING)
    p_2tie = ImageOps.expand(body_s, (28, 3, 3, 28), COOL_BACKING)
    b_clean = paper(100, 100, reverse=True).resize(p_c.size)
    scans.mark_edge(b_clean, "top")

    # 4 * 4 * 2 = 32 > _MAX_TIED_COMBINATIONS (16).
    sigs = set()
    for turn in (0, 90, 180, 270):
        base_imgs = [
            (scans.rotated_card(p_2corners, turn), scans.rotated_card(b_clean, turn), True, 600),
            (scans.rotated_card(p_c, turn), scans.rotated_card(b_clean, turn), True, 600),
            (scans.rotated_card(p_2tie, turn), scans.rotated_card(b_clean, turn), True, 600),
        ]
        orders = [base_imgs, list(reversed(base_imgs))] if turn == 0 else [base_imgs]
        for imgs in orders:
            r = app_cards.measure_images(imgs, 600)
            assert r["condition_grade"] == "6" and prices.scan_grade(r) == 6
            assert float(r["corner_wear"]) == pytest.approx(0.50, abs=0.02)
            assert r["corners_seen"] == "1"
            assert r[confidence.EDGE_COLUMN] == "null"
            sigs.add((r["condition_grade"], prices.scan_grade(r), r["corner_wear"], r["corners_seen"],
                      r[confidence.EDGE_COLUMN]))
    assert len(sigs) == 1


def test_f78_7_bounded_selector_scales_to_40_tied_passes_and_handles_two_corner_allowance():
    edge_corners = {
        "left": ("top-right", "bottom-right"),
        "right": ("top-left", "bottom-left"),
        "top": ("bottom-left", "bottom-right"),
        "bottom": ("top-left", "top-right"),
    }
    rot_edge = {"top": "right", "right": "bottom", "bottom": "left", "left": "top"}
    rot_corner = {
        "top-left": "top-right",
        "top-right": "bottom-right",
        "bottom-right": "bottom-left",
        "bottom-left": "top-left",
    }
    centre = centering.Centering(100, 100, 100, 100)

    # 40 4-way tied passes (4^40 combinations): two adjacent worn corners on pass 0 & pass 1 (raw grade 5),
    # 38 clean passes can omit both adjacent worn corners simultaneously -> grade 5 (no allowance relaxation!).
    def make_entries(rotations: int, *, reverse: bool = False):
        entries = []
        for i in range(40):
            wear_all = {c: 0.01 for c in condition.CORNERS}
            if i == 0:
                wear_all["top-left"] = 0.50
            elif i == 1:
                wear_all["top-right"] = 0.50
            opts = {}
            for edge, corners in edge_corners.items():
                e = edge
                cs = list(corners)
                for _ in range(rotations):
                    e = rot_edge[e]
                    cs = [rot_corner[c] for c in cs]
                w = {}
                for orig, turned in zip(corners, cs, strict=True):
                    w[turned] = wear_all[orig]
                opts[e] = condition.Look(centre, e, w, {}, {})
            ordered = {e: opts[e] for e in ("left", "right", "top", "bottom")}
            entries.append((i, ordered["left"], ordered, None))
        return list(reversed(entries)) if reverse else entries

    t0 = time.perf_counter()
    selected = condition._select_side_looks("front", make_entries(0), cut_off=True, mixed_model=False)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    merged = condition._together([look for _, look, _ in selected if look is not None])
    assert condition._look_rank("front", merged, True)[:4] == (5.0, -0.5, 0.0, 4)

    for k in (1, 2, 3):
        sel_rot = condition._select_side_looks("front", make_entries(k), cut_off=True, mixed_model=False)
        m_rot = condition._together([look for _, look, _ in sel_rot if look is not None])
        assert condition._look_rank("front", m_rot, True)[:4] == (5.0, -0.5, 0.0, 4)

    sel_rev = condition._select_side_looks("front", make_entries(0, reverse=True), cut_off=True, mixed_model=False)
    m_rev = condition._together([look for _, look, _ in sel_rev if look is not None])
    assert condition._look_rank("front", m_rev, True)[:4] == (5.0, -0.5, 0.0, 4)


def test_pooled_opposing_wear_cannot_get_a_one_corner_bonus():
    # Each pair is the bottom-right loss with left feed and top-left loss
    # with right feed, in mm. The other measured tip on either pass is clean.
    samples = [
        (.42863, .32111, {"bottom-right", "top-right"}),
        (.54101, .62663, {"bottom-left", "bottom-right", "top-left", "top-right"}),
        (.18111, .10754, {"bottom-left", "top-right"}),
        (.19918, .09348, {"bottom-left", "bottom-right", "top-left", "top-right"}),
        (.29063, .55756, set()),
        (.18729, .30057, {"bottom-left"}),
        (.58520, .51804, {"bottom-left", "top-left"}),
    ]
    c = centering.Centering(35, 35, 35, 35)
    entries = []
    for i, (br, tl, support) in enumerate(samples):
        left = condition.Look(c, "left", {"bottom-right": br, "top-right": .01}, {}, {})
        right = condition.Look(c, "right", {"top-left": tl, "bottom-left": .01}, {}, {})
        entries.append((i, left, {"left": left, "right": right}, support))
    for order in (entries, list(reversed(entries)), entries[3:] + entries[:3]):
        selected = condition._select_side_looks("back", order, cut_off=True, mixed_model=False)
        pooled = condition._together([look for _, look, _ in selected], [sup for _, _, sup in selected])
        # There is a real assignment for which *both* supported averages
        # exceed the .40 mm threshold. A single grade-5 corner can score 6.
        assert condition._look_rank("back", pooled, True)[:2] == (5.0, -.4286)
        assert pooled.wear["top-left"] > .40 and pooled.wear["bottom-right"] > .40


def test_incomplete_search_never_supplies_a_grade_or_invents_sites(monkeypatch):
    c = centering.Centering(35, 35, 35, 35)
    choices = {}
    for edge in ("top", "right", "bottom", "left"):
        choices[edge] = condition.Look(c, edge,
                                      {p: .01 if p != "top-left" else .5 for p in condition.CORNERS if edge not in p},
                                      {}, {})
    known = condition.Look(c, "left", {"top-right": .01, "bottom-right": .01}, {}, {})

    def options(scan, *_):
        if scan[0] == 0:
            return {"front": (c, known, {"left": known})}
        return {"front": (c, choices["top"], choices)}

    monkeypatch.setattr(condition, "_look_pair", options)
    scans_in = [(i, None, True, c) for i in range(8)]
    assessment = condition.assess_scans(scans_in, 600)
    assert assessment.grade is None and assessment.corners_seen == 2
    assert assessment.corner_wear == pytest.approx(.50)
    assert any("too many" in note.lower() for note in assessment.notes)
    assert not any("nothing found" in note.lower() for note in assessment.notes)
    assert assessment.pass_corners[0] == frozenset(("front top-right", "front bottom-right"))
    assert not any(assessment.pass_corners[1:])
