"""Tied back border-model combinations must preserve every stricter bound and hold incompatible designs."""

from __future__ import annotations

from contextlib import closing
from itertools import permutations

import pytest
from PIL import Image, ImageOps

from card_grading import (
    app,
    app_cards,
    capture,
    centering,
    condition,
    confidence,
    duplicates,
    grader,
    identify,
    prices,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_framed_rotation import BACKING as FR_BACKING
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


def _make_front(size: tuple[int, int], *, cut: bool = False, scale: int = 1) -> Image.Image:
    if not cut:
        body = _card_face((168, 45, 32), size=(750 * scale, 1050 * scale), margins=(50 * scale,) * 4, photo=True)
        return ImageOps.expand(body, 14 * scale, COOL_BACKING).resize(size)
    im = paper(100, 100).resize(size)
    scans.mark_edge(im, "top")
    return im


def _core_columns(row: dict) -> dict:
    """Exclude first-pass-relative corner attribution columns when asserting pass-order invariance."""
    return {k: v for k, v in row.items() if k not in (scan_backing.MERGED_TIPS, scan_backing.UNVERIFIED_TIPS)}


def _resized(image: Image.Image, scale: float) -> Image.Image:
    edge = scans.feed_edge(image)
    out = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
    if edge:
        scans.mark_edge(out, edge)
    return out


# --- F91 #2A-NEW-1: same physical 1975 colour-framed grade-8 back scanned twice ---


@pytest.mark.parametrize("scale", [2, 1])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_2a_new_1_same_physical_1975_back_with_tied_empty_made_up_retains_grade8(scale, turn):
    dpi = 300 * scale
    card_back = framed_scan("colour", scale=scale, margins=(10, 91, 146, 125), split=146 + 480)
    b1 = ImageOps.expand(card_back.crop((0, 46 * scale, card_back.width, card_back.height)),
                         (0, 12 * scale, 12 * scale, 0), 0)
    f1 = _make_front(b1.size, cut=True, scale=scale)
    f2 = _make_front(card_back.size, cut=False, scale=scale)

    p1 = (scans.rotated_card(f1, turn), scans.rotated_card(b1, turn), True, dpi)
    p2 = (scans.rotated_card(f2, turn), scans.rotated_card(card_back, turn), False, dpi)
    if turn == 0:
        assert prices.scan_grade(app_cards.measure_images([p1], dpi)) == 8
        assert prices.scan_grade(app_cards.measure_images([p2], dpi)) == 8

    r12 = app_cards.measure_images([p1, p2], dpi)
    r21 = app_cards.measure_images([p2, p1], dpi)
    assert _core_columns(r12) == _core_columns(r21)
    assert r12["condition_grade"] == "8" and prices.scan_grade(r12) == 8
    assert not r12.get(scan_backing.PRINT_CONFLICT)
    assert "back off centre" in r12["condition_note"]
    assert r12["corners_seen"] == "4" and r12["back_corners_seen"] == "4"
    assert r12[confidence.EDGE_COLUMN] == "[8,null]"


def test_2a_new_1_end_to_end_cardapp_and_mixed_dpi_retain_grade8(tmp_path):
    (tmp_path / "images").mkdir()
    app.save_settings(tmp_path, {"auto": False, "notify": False})
    card_back300 = ImageOps.expand(
        framed_scan("colour", scale=1, margins=(10, 91, 146, 125), split=146 + 480), 4, FR_BACKING
    )
    f_art = _make_front(card_back300.size, cut=False, scale=1).copy()
    f_art.paste((40, 180, 90), (200, 300, 450, 500))
    f_art.paste((240, 210, 40), (150, 650, 375, 775))
    f_art_clip = f_art.crop((0, 50, f_art.width, f_art.height))
    scans.mark_edge(f_art_clip, "top")
    b_art = card_back300.copy()
    b_art.paste((40, 180, 90), (200, 300, 450, 500))
    b_art.paste((240, 210, 40), (150, 650, 375, 775))
    b_art_clip = ImageOps.expand(b_art.crop((0, 50, b_art.width, b_art.height)), (0, 12, 12, 0), 0)
    f_art_clip.save(tmp_path / "images/c1_f.png", dpi=(300, 300))
    b_art_clip.save(tmp_path / "images/c1_b.png", dpi=(300, 300))
    f_art.save(tmp_path / "images/c2_f.png", dpi=(300, 300))
    b_art.save(tmp_path / "images/c2_b.png", dpi=(300, 300))
    row1 = dict(card_id="c1", batch="B1", status="ok", read_by="hand", dpi="300",
                front_file="images/c1_f.png", back_file="images/c1_b.png", note=capture.NOTE_CUT_OFF,
                card_code="1975-TOPPS-1-AARON", year="1975", brand="TOPPS", card_number="1", player="HANK AARON")
    row2 = dict(row1, card_id="c2", front_file="images/c2_f.png", back_file="images/c2_b.png",
                note="", same_as="c1", duplicate=duplicates.RESCAN)
    app.write_catalogue(tmp_path, [], [row1, row2])
    with closing(app.CardApp(tmp_path, "", "")) as api:
        api.measure_card("c1")
        cat = app.read_catalogue(tmp_path)[1][0]
        assert cat["condition_grade"] == "8" and cat["scan_grade"] == "8"
        assert not cat.get(scan_backing.PRINT_CONFLICT)
        assert cat[confidence.EDGE_COLUMN] == "[8,null]"
        assert "back off centre" in cat["condition_note"]
        view = app_cards.card_view(cat)
        assert view["condition_grade"] == "8" and view["scan_grade"] == "8"
        assert view["grade_review"]["ceiling"] == 8

    # Mixed 300 dpi tied pass + 600 dpi intact pass in both orders.
    card_back600 = framed_scan("colour", scale=2, margins=(10, 91, 146, 125), split=146 + 480)
    b1_300 = _resized(
        ImageOps.expand(card_back600.crop((0, 92, card_back600.width, card_back600.height)), (0, 24, 24, 0), 0), 0.5
    )
    f1_300 = _make_front(b1_300.size, cut=True, scale=1)
    f2_600 = _make_front(card_back600.size, cut=False, scale=2)
    p300, p600 = (f1_300, b1_300, True, 300), (f2_600, card_back600, False, 600)
    for order, ref in (([p300, p600], 600), ([p600, p300], 600), ([p300, p600], 300), ([p600, p300], 300)):
        res = app_cards.measure_images(order, ref)
        assert not res.get(scan_backing.PRINT_CONFLICT)
        assert res["condition_grade"] == "8" and prices.scan_grade(res) == 8
        assert "back off centre" in res["condition_note"]


# --- F91 #2A-NEW-2: ambiguous tied 1975 back + single-edge clipped grade-8 1975 back ---


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_2a_new_2_ambiguous_1975_back_plus_clipped_grade8_preserves_limit(turn):
    w75_a = framed_scan("colour", scale=2, margins=(44, 45, 127, 110), split=127 + 480)
    b1 = ImageOps.expand(w75_a.crop((0, 80, w75_a.width, w75_a.height)), (0, 24, 24, 0), 0)
    b2_whole = framed_scan("colour", scale=2, margins=(10, 118, 200, 100), split=200 + 480)
    b2 = b2_whole.crop((0, 80, b2_whole.width, b2_whole.height))
    scans.mark_edge(b2, "top")
    f1, f2 = _make_front(b1.size, cut=True, scale=2), _make_front(b2.size, cut=True, scale=2)

    p1 = (scans.rotated_card(f1, turn), scans.rotated_card(b1, turn), True, 600)
    p2 = (scans.rotated_card(f2, turn), scans.rotated_card(b2, turn), True, 600)
    if turn == 0:
        assert prices.scan_grade(app_cards.measure_images([p1], 600)) == 9
        assert prices.scan_grade(app_cards.measure_images([p2], 600)) == 8

    r12 = app_cards.measure_images([p1, p2], 600)
    r21 = app_cards.measure_images([p2, p1], 600)
    assert _core_columns(r12) == _core_columns(r21)
    assert r12["condition_grade"] == "8" and prices.scan_grade(r12) == 8
    assert not r12.get(scan_backing.PRINT_CONFLICT)
    assert "back off centre" in r12["condition_note"]


# --- F91 #2A-NEW-3a & #2A-NEW-3b: 1971 dark-framed heterogeneous tied options ---


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_2a_new_3a_incompatible_1971_dark_and_plain_white_backs_are_held(turn):
    w71_g8 = framed_scan("black", scale=2, margins=(33, 33, 240, 20))
    b1 = ImageOps.expand(w71_g8.crop((0, 130, w71_g8.width, w71_g8.height)), (0, 24, 24, 0), 0)
    f1 = _make_front(b1.size, cut=True, scale=2)
    b_plain = paper(100, 100, reverse=True)
    f_plain = _make_front(b_plain.size, cut=False, scale=2)

    p1 = (scans.rotated_card(f1, turn), scans.rotated_card(b1, turn), True, 600)
    p2 = (scans.rotated_card(f_plain, turn), scans.rotated_card(b_plain, turn), False, 600)
    if turn == 0:
        assert prices.scan_grade(app_cards.measure_images([p1], 600)) == 8

    r12 = app_cards.measure_images([p1, p2], 600)
    r21 = app_cards.measure_images([p2, p1], 600)
    assert _core_columns(r12) == _core_columns(r21)
    assert r12.get(scan_backing.PRINT_CONFLICT) == "back"
    assert prices.scan_grade(r12) is None and prices.condition_grade(r12) is None
    assert confidence.ai_issue(r12)
    assert r12[confidence.EDGE_COLUMN] == "[null]"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_2a_new_3a_same_dark_stock_heterogeneous_options_never_erase_grade8(turn):
    w71_g8 = framed_scan("black", scale=2, margins=(33, 33, 240, 20))
    b1 = ImageOps.expand(w71_g8.crop((0, 130, w71_g8.width, w71_g8.height)), (0, 24, 24, 0), 0)
    f1 = _make_front(b1.size, cut=True, scale=2)
    plain_black = framed_scan("black", scale=2, margins=(30, 30, 35, 35))
    f2 = _make_front(plain_black.size, cut=False, scale=2)

    p1 = (scans.rotated_card(f1, turn), scans.rotated_card(b1, turn), True, 600)
    p2 = (scans.rotated_card(f2, turn), scans.rotated_card(plain_black, turn), False, 600)
    r12 = app_cards.measure_images([p1, p2], 600)
    r21 = app_cards.measure_images([p2, p1], 600)
    assert _core_columns(r12) == _core_columns(r21)
    assert not r12.get(scan_backing.PRINT_CONFLICT)
    assert r12["condition_grade"] == "8" and prices.scan_grade(r12) == 8
    assert "back off centre" in r12["condition_note"]


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_2a_new_3b_1971_dark_heterogeneous_tied_plus_complete_grade8_retains_grade8(turn):
    w71_c = framed_scan("black", scale=2, margins=(30, 30, 215, 35))
    b1 = ImageOps.expand(w71_c.crop((0, 200, w71_c.width, w71_c.height)), (0, 24, 24, 0), 0)
    b2 = framed_scan("black", scale=2, margins=(9, 85, 285, 47))
    f1, f2 = _make_front(b1.size, cut=True, scale=2), _make_front(b2.size, cut=False, scale=2)

    p1 = (scans.rotated_card(f1, turn), scans.rotated_card(b1, turn), True, 600)
    p2 = (scans.rotated_card(f2, turn), scans.rotated_card(b2, turn), False, 600)
    if turn == 0:
        assert prices.scan_grade(app_cards.measure_images([p1], 600)) == 9
        assert prices.scan_grade(app_cards.measure_images([p2], 600)) == 8

    r12 = app_cards.measure_images([p1, p2], 600)
    r21 = app_cards.measure_images([p2, p1], 600)
    assert _core_columns(r12) == _core_columns(r21)
    assert not r12.get(scan_backing.PRINT_CONFLICT)
    assert r12["condition_grade"] == "8" and prices.scan_grade(r12) == 8
    assert "back off centre" in r12["condition_note"]
    assert r12["corners_seen"] == "4" and r12["back_corners_seen"] == "4"


def test_dark_controls_preserve_compatible_cards_and_hold_clean_dark_vs_white():
    w71_c = framed_scan("black", scale=2, margins=(30, 30, 215, 35))
    b1 = ImageOps.expand(w71_c.crop((0, 200, w71_c.width, w71_c.height)), (0, 24, 24, 0), 0)
    f1, f_intact = _make_front(b1.size, cut=True, scale=2), _make_front(w71_c.size, cut=False, scale=2)

    # Clean dark clipped + plain white must still be held (no Grade 9/10 leak).
    b_plain = paper(100, 100, reverse=True)
    f_plain = _make_front(b_plain.size, cut=False, scale=2)
    for order in ([(f1, b1, True, 600), (f_plain, b_plain, False, 600)],
                  [(f_plain, b_plain, False, 600), (f1, b1, True, 600)]):
        held = app_cards.measure_images(order, 600)
        assert held.get(scan_backing.PRINT_CONFLICT) == "back" and prices.scan_grade(held) is None

    # Compatible same physical 1971 dark 50/50 card: no false PRINT_CONFLICT, keeps conservative cap.
    for order in ([(f1, b1, True, 600), (f_intact, w71_c, False, 600)],
                  [(f_intact, w71_c, False, 600), (f1, b1, True, 600)]):
        same_dark = app_cards.measure_images(order, 600)
        assert not same_dark.get(scan_backing.PRINT_CONFLICT) and prices.scan_grade(same_dark) == 9

    # Compatible same physical plain black 50/50 card: no false PRINT_CONFLICT, keeps PSA 10.
    plain_black = framed_scan("black", scale=2, margins=(30, 30, 35, 35))
    pb_clip = ImageOps.expand(plain_black.crop((0, 40, plain_black.width, plain_black.height)), (0, 24, 24, 0), 0)
    f_pbc, f_pb = _make_front(pb_clip.size, cut=True, scale=2), _make_front(plain_black.size, cut=False, scale=2)
    for order in ([(f_pbc, pb_clip, True, 600), (f_pb, plain_black, False, 600)],
                  [(f_pb, plain_black, False, 600), (f_pbc, pb_clip, True, 600)]):
        same_pb = app_cards.measure_images(order, 600)
        assert not same_pb.get(scan_backing.PRINT_CONFLICT) and prices.scan_grade(same_pb) == 10


# --- Direct unit tests on centering.combined and condition._together ---


def _look(centring: centering.Centering, start: str = "") -> condition.Look:
    return condition.Look(centring, start, {c: 0.01 for c in condition.CORNERS}, {}, {})


def test_combined_and_together_direct_invariants_and_incompatibility_guards():
    opts75 = frozenset({(0.34, 0.5), (0.66, 0.5)})
    tied = centering.Centering(20, 182, 220, 250, top_share=0.34, tied_edges=frozenset({"right", "top"}),
                               header_options=opts75, dark_border=False)
    complete = centering.Centering(20, 182, 292, 250, top_share=0.66, dark_border=False)

    # Tied empty made_up + matching complete retains complete in both orders and preserves support.
    sup = [{"left", "bottom"}, {"left", "right", "top", "bottom"}]
    assert centering.combined([tied, complete], support=sup, for_assessment=True) == complete
    assert centering.combined([complete, tied], support=sup[::-1], for_assessment=True) == complete
    assert condition._together([_look(tied, "right"), _look(complete)]).centring == complete
    assert condition._together([_look(complete), _look(tied, "right")]).centring == complete

    # Even if the tied pass happened to resolve to the same (0.66, 0.5) model as a clipped grade-8 pass,
    # it must not dilute the clipped pass's stricter limit.
    tied_same_model = centering.Centering(88, 90, 274, 220, top_share=0.66,
                                          tied_edges=frozenset({"right", "top"}),
                                          header_options=opts75, dark_border=False)
    clipped_g8 = centering.Centering(20, 236, 511, 200, top_share=0.66, made_up="top", dark_border=False)
    for pair in ([tied_same_model, clipped_g8], [clipped_g8, tied_same_model]):
        assert centering.combined(pair, for_assessment=True) == clipped_g8
        merged = condition._together([_look(c) for c in pair]).centring
        assert merged == clipped_g8 and merged.worst > 90.0

    # Tied pass with header_options (grade 9) + firm tied pass without header_options (grade 8) preserves grade 8.
    firm_tied_g8 = centering.Centering(18, 240, 511, 200, top_share=0.66, made_up="top",
                                       tied_edges=frozenset({"left", "top"}), dark_border=False)
    for pair in ([tied_same_model, firm_tied_g8], [firm_tied_g8, tied_same_model]):
        assert centering.combined(pair, for_assessment=True) == firm_tied_g8
        assert condition._together([_look(c) for c in pair]).centring == firm_tied_g8

    # Structurally incompatible pairs return None in BOTH combined() and _together():
    # (a) disjoint border families (1975 colour vs plain / 1971 dark / sideways)
    plain = centering.Centering(100, 100, 100, 100, top_share=0.5, dark_border=False)
    dark71 = centering.Centering(30, 30, 215, 35, top_share=0.86, dark_border=True)
    sideways75 = centering.Centering(165, 85, 45, 45, left_share=0.66, dark_border=False)
    for other in (plain, dark71, sideways75):
        for pair in ([tied, other], [other, tied]):
            assert centering.combined(pair, for_assessment=True) is None
            assert condition._together([_look(c) for c in pair]).centring is None

    # (b) incompatible dark vs light border darkness on heterogeneous plain+dark options
    het_dark = centering.Centering(66, 24, 394, 40, top_share=0.5, tied_edges=frozenset({"right", "top"}),
                                   header_options=frozenset({(0.5, 0.5), (0.86, 0.5)}), dark_border=True)
    for pair in ([het_dark, plain], [plain, het_dark]):
        assert centering.combined(pair, for_assessment=True) is None
        assert condition._together([_look(c) for c in pair]).centring is None

    # (c) two conflicting firm orientations + one tied pass -> still None in every permutation
    inv75 = centering.Centering(45, 45, 85, 165, top_share=0.34, dark_border=False)
    for perm in permutations([tied, complete, inv75]):
        assert centering.combined(list(perm), for_assessment=True) is None
        assert condition._together([_look(c) for c in perm]).centring is None

    # (d) chimeric framed+cropped object rejected even beside a tied pass
    chimera = centering.Centering(45, 45, 165, 85, top_share=0.66, cropped="top", dark_border=False)
    for pair in ([tied, chimera], [chimera, tied]):
        assert centering.combined(pair, for_assessment=True) is None
        assert condition._together([_look(c) for c in pair]).centring is None

    # (e) unclassified/mid-tone dark_border=None abstains from darkness conflicts while keeping stricter cap
    mid_plain = centering.Centering(100, 100, 100, 100, top_share=0.5, dark_border=None)
    for pair in ([het_dark, mid_plain], [mid_plain, het_dark]):
        assert centering.combined(pair, for_assessment=True) == mid_plain
        merged = condition._together([_look(c) for c in pair]).centring
        assert merged == het_dark and merged.worst > 90.0

    # (f) landmark_conflict on an uncertain pass is never silently dropped by combined()
    conflicted = centering.Centering(20, 182, 220, 250, top_share=0.34,
                                     tied_edges=frozenset({"right", "top"}),
                                     header_options=opts75, landmark_conflict=True, dark_border=False)
    for pair in ([conflicted, complete], [complete, conflicted]):
        assert centering.combined(pair, for_assessment=True).landmark_conflict is True
