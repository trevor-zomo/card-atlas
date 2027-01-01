"""Mixed border-model passes must never fabricate hybrid ratios or pick a model by order."""

from dataclasses import replace
from itertools import permutations

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import (
    app_cards,
    centering,
    condition,
    confidence,
    grade_explanation,
    prices,
    scan_backing,
    scans,
)
from test_clipped_centering import paper
from test_framed_rotation import scan as framed_scan

BACKING = (198, 207, 215)


def _round_bottom_corners(image: Image.Image, radius: int = 28, inset: int = 20) -> Image.Image:
    out = image.copy()
    draw = ImageDraw.Draw(out)
    width, height = out.size
    draw.polygon([(inset, height - inset), (inset + radius, height - inset), (inset, height - inset - radius)],
                 fill=BACKING)
    draw.polygon([(width - inset, height - inset), (width - inset - radius, height - inset),
                  (width - inset, height - inset - radius)], fill=BACKING)
    return out


def _clip_top_with_sliver(image: Image.Image, inset: int, amount: int, sliver: int = 2) -> Image.Image:
    """Clip the top border and keep a thin backing sliver so _dark_framed falls back to plain."""
    clipped = image.crop((0, inset + amount, image.width, image.height))
    if sliver > 0:
        clipped = ImageOps.expand(clipped, (0, sliver, 0, 0), BACKING)
    scans.mark_edge(clipped, "top")
    return clipped


def _dim_top_rule(image: Image.Image, y_lo: int, y_hi: int, x_lo: int, x_hi: int) -> Image.Image:
    """Dull a stretch of the white rule below WHITE_MIN while remaining well above black stock."""
    arr = np.array(image)
    arr[y_lo:y_hi, x_lo:x_hi] = (170, 170, 170)
    return Image.fromarray(arr)


def test_f55_7a_mixed_framed_and_plain_withholds_centering_in_every_order():
    framed = centering.Centering(30, 30, 390, 64, top_share=0.86, made_up="top")
    plain_a = centering.Centering(30, 30, 52, 64, cropped="top")
    plain_b = centering.Centering(30, 30, 126, 64, cropped="top")

    assert framed.top_bottom == "49/51" and framed.worst == pytest.approx(50.733333, abs=1e-4)
    assert prices.centring_grade({"centering_worst": f"{framed.worst:.0f}"}) == 10

    for order in permutations([framed, plain_a, plain_b]):
        assert centering.combined(list(order)) is None

    for pair in ([framed, plain_a], [plain_a, framed], [framed, plain_b], [plain_b, framed]):
        assert centering.combined(pair) is None
        assert centering.combined(pair, support=[set(scan_backing.AXES)] * 2) is None

    # Support length validation still triggers even when models differ.
    with pytest.raises(ValueError):
        centering.combined([framed, plain_a], support=[set(scan_backing.AXES)])

    # A manually constructed chimeric framed+cropped object is rejected by combined(),
    # while _cropped_axis keeps its defense-in-depth no-op guard for framed objects.
    chimera = centering.Centering(30, 30, 52, 64, top_share=0.86, cropped="top")
    assert centering.combined([chimera]) is None
    manual = replace(framed, cropped_min=126.0)
    assert (manual.left_right, manual.top_bottom, manual.worst) == (framed.left_right, framed.top_bottom, framed.worst)


@pytest.mark.parametrize("a, b", [
    # 1971 Topps (0.86) vs 1975 Topps (0.66)
    (centering.Centering(35, 35, 190, 60, top_share=0.86),
     centering.Centering(35, 35, 190, 60, top_share=0.66)),
    # Inverted headers on the same axis
    (centering.Centering(30, 30, 215, 35, top_share=0.86),
     centering.Centering(30, 30, 35, 215, top_share=0.14)),
    (centering.Centering(45, 45, 165, 85, top_share=0.66),
     centering.Centering(45, 45, 85, 165, top_share=0.34)),
    # Sideways framed vs plain
    (centering.Centering(215, 35, 30, 30, left_share=0.86, made_up="left"),
     centering.Centering(52, 35, 30, 30, cropped="left")),
    (centering.Centering(35, 215, 30, 30, left_share=0.14, made_up="right"),
     centering.Centering(35, 52, 30, 30, cropped="right")),
    # Portrait framed vs sideways framed
    (centering.Centering(30, 30, 215, 35, top_share=0.86),
     centering.Centering(215, 35, 30, 30, left_share=0.86)),
    # Complete framed vs complete plain
    (centering.Centering(60, 60, 430, 70, top_share=0.86),
     centering.Centering(60, 60, 430, 70, top_share=0.5)),
    # Opposite-edge clipped mixed models
    (centering.Centering(60, 60, 430, 70, top_share=0.86, made_up="top"),
     centering.Centering(60, 60, 430, 40, top_share=0.5, cropped="bottom")),
])
def test_incompatible_border_models_return_none_symmetrically(a, b):
    assert centering.combined([a, b]) is None
    assert centering.combined([b, a]) is None


def test_matching_inverted_share_float_representation_still_combines():
    from_calc = centering.Centering(45, 45, 85, 165, top_share=1 - centering.FRAMED_TOP_SHARE, made_up="bottom")
    literal = centering.Centering(45, 45, 85, 165, top_share=0.34)
    for pair in ([from_calc, literal], [literal, from_calc]):
        merged = centering.combined(pair)
        assert merged is not None and merged.framed and not merged.made_up and not merged.cropped
        assert (merged.left, merged.right, merged.top, merged.bottom) == (45, 45, 85, 165)
        assert merged.top_share == pytest.approx(0.34)
        assert (merged.left_right, merged.top_bottom) == ("50/50", "50/50")


def test_realistic_indistinguishable_framed_and_plain_cards_never_cherry_pick_or_reinterpret():
    # Card X: genuine 1971 Topps 50/50 black-framed card (Grade 10).
    card_x = framed_scan("black", scale=1, margins=(30, 30, 215, 35))
    whole_x = centering.measure_centering(card_x)
    assert whole_x and whole_x.framed and whole_x.top_bottom == "50/50"

    # Card Z: genuine plain black-bordered off-center 71/29 card with white pinstripe (Grade 7).
    card_z = framed_scan("black", scale=1, margins=(30, 30, 85, 35))
    whole_z = centering.measure_centering(card_z)
    assert whole_z and not whole_z.framed and whole_z.top_bottom == "71/29"

    # Both cards produce identical [framed, plain_a, plain_b] pass readings when clipped at top.
    x_passes = [
        centering.measure_centering(_clip_top_with_sliver(card_x, 10, 180, sliver=0), "top"),
        centering.measure_centering(_clip_top_with_sliver(card_x, 10, 180, sliver=2), "top"),
        centering.measure_centering(_clip_top_with_sliver(card_x, 10, 140, sliver=2), "top"),
    ]
    z_passes = [
        centering.measure_centering(_clip_top_with_sliver(card_z, 10, 50, sliver=0), "top"),
        centering.measure_centering(_clip_top_with_sliver(card_z, 10, 50, sliver=2), "top"),
        centering.measure_centering(_clip_top_with_sliver(card_z, 10, 10, sliver=2), "top"),
    ]
    assert x_passes == z_passes
    assert x_passes[0].framed and x_passes[0].made_up == "top"
    assert not x_passes[1].framed and x_passes[1].cropped == "top"
    assert not x_passes[2].framed and x_passes[2].cropped == "top"

    for order in permutations(x_passes):
        assert centering.combined(list(order)) is None


def test_realistic_1971_topps_mixed_passes_preserve_wear_and_caps_while_withholding_centering():
    whole = framed_scan("black", scale=2)
    worn = _round_bottom_corners(whole, radius=28, inset=20)

    w_framed = _clip_top_with_sliver(worn, 20, 320, sliver=0)
    w_plain = _dim_top_rule(_clip_top_with_sliver(worn, 20, 300, sliver=0), 128, 144, 300, 600)
    scans.mark_edge(w_plain, "top")
    assert centering.measure_centering(w_framed, "top").framed
    assert not centering.measure_centering(w_plain, "top").framed

    back_clean = paper(100, 100, clip="top", amount=20, reverse=True)
    results = []
    for pair in ([(w_framed, back_clean, True, 600), (w_plain, back_clean, True, 600)],
                 [(w_plain, back_clean, True, 600), (w_framed, back_clean, True, 600)]):
        raw = app_cards.measure_images(pair, 600)
        results.append(raw)
        assert raw["centering_conflict"] == "front"
        assert not raw.get("centering_left_right")
        assert not raw.get("centering_top_bottom")
        assert not raw.get("centering_worst")
        assert not raw.get("centering_inferred")
        assert prices.centring_grade(raw) is None
        assert prices.scan_grade(raw) is None
        # Real corner wear and its condition cap are never erased.
        assert raw["corners_seen"] == "2" and raw["back_corners_seen"] == "2"
        assert float(raw["corner_wear"]) > 0.5
        assert int(raw["condition_grade"]) <= 8
        row = {"card_id": "c1", "front_file": "f.jpg", "back_file": "b.jpg", "dpi": "600"} | raw
        assert confidence.review(row, 600, {})["ai_paused"] is True
        limiter, factors = grade_explanation.limits(row, 2, 2, prices.scan_grade(row), 600)
        assert limiter == scan_backing.FRAME_ADVICE
        # The raw damage cap is retained above. A disputed frame withholds both
        # limits in the public review until the source issue is resolved.
        assert all(f["limit"] is None and not f["binding"] for f in factors)
        assert prices.condition_grade(row) is None
    assert results[0] == results[1]

    # Clean corners + off-center back: back centering cap 8 still stands, front centering withheld.
    c_framed = _clip_top_with_sliver(whole, 20, 320, sliver=0)
    c_plain = _clip_top_with_sliver(whole, 20, 350, sliver=2)
    back_off = paper(360, 36, clip="top", amount=10, reverse=True)
    for pair in ([(c_framed, back_off, True, 600), (c_plain, back_off, True, 600)],
                 [(c_plain, back_off, True, 600), (c_framed, back_off, True, 600)]):
        raw = app_cards.measure_images(pair, 600)
        assert not raw.get("centering_worst")
        assert raw["condition_grade"] == "8"
        assert "back off centre (50/50 or 91/9)" in raw["condition_note"]
        assert prices.scan_grade(raw) is None

    # Clean corners + clean back: conflicting front border cannot support a 9 or 10 condition grade.
    clean_raw = app_cards.measure_images([(c_framed, back_clean, True, 600), (c_plain, back_clean, True, 600)], 600)
    assert not clean_raw.get("centering_worst")
    assert clean_raw["condition_grade"] == ""
    assert clean_raw["corners_seen"] == "2" and clean_raw["corner_wear"]


def test_realistic_off_center_1971_topps_never_collapses_or_upgrades_via_plain_fallback():
    off71 = framed_scan("black", scale=2, shift=(6, -12))
    whole = centering.measure_centering(off71)
    assert whole and whole.framed and whole.top_bottom == "30/70" and whole.left_right == "60/40"

    p_framed = _clip_top_with_sliver(off71, 20, 300, sliver=0)
    p_plain_a = _clip_top_with_sliver(off71, 20, 320, sliver=2)
    p_plain_b = _clip_top_with_sliver(off71, 20, 260, sliver=2)
    assert centering.measure_centering(p_framed, "top").top_bottom == "30/70"
    assert centering.measure_centering(p_plain_a, "top").top_bottom == "48/52"
    assert centering.measure_centering(p_plain_b, "top").top_bottom == "61/39"

    for order in ([(p_framed, None, True, 600), (p_plain_a, None, True, 600), (p_plain_b, None, True, 600)],
                  [(p_plain_a, None, True, 600), (p_plain_b, None, True, 600), (p_framed, None, True, 600)]):
        raw = app_cards.measure_images(order, 600)
        assert not raw.get("centering_worst")
        assert prices.centring_grade(raw) is None
        assert prices.scan_grade(raw) is None


def test_realistic_complete_and_clipped_model_disagreements_are_symmetric():
    # Plain symmetric black card with white pinstripe: clipped pass false-positives as framed,
    # unclipped pass reads plain 50/50. Must not turn 50/50 into 8/92 when clipped comes first.
    plain_black = framed_scan("black", scale=1, margins=(30, 30, 35, 35))
    c_whole = centering.measure_centering(plain_black)
    c_clip = centering.measure_centering(_clip_top_with_sliver(plain_black, 10, 20, sliver=0), "top")
    assert c_whole and not c_whole.framed and c_whole.top_bottom == "50/50"
    assert c_clip and c_clip.framed and c_clip.made_up == "top"
    assert centering.combined([c_clip, c_whole]) is None
    assert centering.combined([c_whole, c_clip]) is None

    # True 1971 Topps card: unclipped pass with dimmed white rule reads plain 86/14,
    # clipped pass reads framed 50/50. Must not silently pick 86/14 or 50/50 by order.
    topps71 = framed_scan("black", scale=2)
    c_dim = centering.measure_centering(_dim_top_rule(topps71, 448, 464, 300, 600))
    c_framed = centering.measure_centering(_clip_top_with_sliver(topps71, 20, 320, sliver=0), "top")
    assert c_dim and not c_dim.framed and c_dim.top_bottom == "86/14"
    assert c_framed and c_framed.framed and c_framed.top_bottom == "50/50"
    assert centering.combined([c_dim, c_framed]) is None
    assert centering.combined([c_framed, c_dim]) is None


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_realistic_rotated_mixed_framed_and_plain_withholds_centering(turn):
    whole = framed_scan("black", scale=1)
    p_framed = scans.rotated_card(_clip_top_with_sliver(whole, 10, 150, sliver=0), turn)
    p_plain = scans.rotated_card(_clip_top_with_sliver(whole, 10, 150, sliver=2), turn)
    edge = scans.feed_edge(p_framed)
    assert edge == scans.feed_edge(p_plain)
    c_framed = centering.measure_centering(p_framed, edge)
    c_plain = centering.measure_centering(p_plain, edge)
    assert c_framed and c_framed.framed and c_framed.made_up == edge
    assert c_plain and not c_plain.framed and c_plain.cropped == edge
    assert centering.combined([c_framed, c_plain]) is None
    assert centering.combined([c_plain, c_framed]) is None


def test_controls_preserve_f52_cut_repeats_alternate_directions_rotations_and_true_framed():
    # 1. Prior F52 safeguard: 45/55 + 66/34 plain clipped repeats -> 66/34 (Grade 8) in both orders.
    heavy = paper(136, 64, clip="top", amount=84)
    light = paper(136, 64, clip="top", amount=10)
    for pair in ([(heavy, None, True, 600), (light, None, True, 600)],
                 [(light, None, True, 600), (heavy, None, True, 600)]):
        raw = app_cards.measure_images(pair, 600)
        assert raw["centering_top_bottom"] == "66/34"
        assert raw["centering_worst"] == "66"
        assert raw["centering_cropped"] == "top"
        assert prices.centring_grade(raw) == 8
        assert prices.scan_grade(raw) == 8

    # 2. Alternate directions on plain clipped repeats -> complete 70/30.
    top_cut = paper(140, 60, clip="top", amount=60)
    bot_cut = paper(140, 60, clip="bottom", amount=15)
    alt = app_cards.measure_images([(top_cut, None, True, 600), (bot_cut, None, True, 600)], 600)
    assert alt["centering_top_bottom"] == "70/30"
    assert not alt.get("centering_cropped") and not alt.get("centering_inferred")
    assert prices.centring_grade(alt) == 8

    # 3. Rotation safeguard on plain F52 repeats across all four edges.
    for rotate, expected_lr, expected_tb in ((0, "50/50", "66/34"), (1, "34/66", "50/50"),
                                             (2, "50/50", "34/66"), (3, "66/34", "50/50")):
        edge = scan_backing.AXES[rotate]
        c_h = centering.measure_centering(heavy.rotate(-90 * rotate, expand=True), edge)
        c_l = centering.measure_centering(light.rotate(-90 * rotate, expand=True), edge)
        for pair in ([c_h, c_l], [c_l, c_h]):
            merged = centering.combined(pair)
            assert merged and merged.cropped == edge
            assert (merged.left_right, merged.top_bottom) == (expected_lr, expected_tb)

    # 4. Back centering F52 cut repeats cap preserved.
    front = paper(100, 100, clip="top", amount=20)
    back_heavy = paper(360, 36, clip="top", amount=320, reverse=True)
    back_light = paper(360, 36, clip="top", amount=10, reverse=True)
    for pair in ([(front, back_heavy, True, None), (front, back_light, True, None)],
                 [(front, back_light, True, None), (front, back_heavy, True, None)]):
        assessed = condition.assess_scans(pair, dpi=600)
        assert assessed.grade == 8
        assert assessed.notes[0] == "back off centre (50/50 or 91/9)"

    # 5. True framed cases (1971 black and 1975 two-colour): same-edge repeats, opposite edges,
    # complete+clipped, and rotated frames all keep their framed semantics.
    for style, shift in (("black", (6, -12)), ("colour", (9, -18))):
        whole = framed_scan(style, scale=2, shift=shift)
        for turn in (0, 90, 180, 270):
            h_img = scans.rotated_card(_clip_top_with_sliver(whole, 20, 44, sliver=0), turn)
            l_img = scans.rotated_card(_clip_top_with_sliver(whole, 20, 4, sliver=0), turn)
            edge = scans.feed_edge(h_img)
            ch = centering.measure_centering(h_img, edge)
            cl = centering.measure_centering(l_img, edge)
            full = centering.measure_centering(scans.rotated_card(whole, turn))
            assert ch and cl and full and ch.framed and cl.framed and full.framed
            merged = centering.combined([ch, cl])
            assert merged == centering.combined([cl, ch])
            assert merged.framed and merged.made_up == edge and not merged.cropped and merged.cropped_min == 0.0
            assert merged.worst == pytest.approx(70, abs=0.5)
            assert centering.combined([ch, cl, full]) == full
        # Alternate clipped edges on a true framed card reconstruct the complete borders.
        bot_clip = whole.crop((0, 0, whole.width, whole.height - 20 - 16))
        scans.mark_edge(bot_clip, "bottom")
        top_c = centering.measure_centering(_clip_top_with_sliver(whole, 20, 44, sliver=0), "top")
        bot_c = centering.measure_centering(bot_clip, "bottom")
        assert top_c and bot_c and top_c.made_up == "top" and bot_c.made_up == "bottom"
        opp = centering.combined([top_c, bot_c])
        assert opp == centering.combined([bot_c, top_c])
        assert opp and opp.framed and not opp.made_up and not opp.cropped
        assert opp.worst == pytest.approx(70, abs=0.5)
