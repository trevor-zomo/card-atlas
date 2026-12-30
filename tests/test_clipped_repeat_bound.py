"""Same-edge plain clipped repeats enforce the strongest proven departure bound without upgrading grades."""

from dataclasses import replace
from itertools import permutations

import pytest
from PIL import Image

from card_grading import app_cards, centering, condition, confidence, grade_explanation, prices, scan_backing, scans
from test_clipped_centering import paper
from test_framed_rotation import scan as framed_scan


def _resized(image: Image.Image, scale: float) -> Image.Image:
    edge = scans.feed_edge(image)
    out = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
    if edge:
        scans.mark_edge(out, edge)
    return out


def test_f52_same_edge_repeats_enforce_proven_lower_bound_in_both_orders():
    heavy = paper(136, 64, clip="top", amount=84)
    light = paper(136, 64, clip="top", amount=10)
    c_heavy = centering.measure_centering(heavy, "top")
    c_light = centering.measure_centering(light, "top")
    assert c_heavy == centering.Centering(100, 100, 52, 64, cropped="top")
    assert c_light == centering.Centering(100, 100, 126, 64, cropped="top")

    alone_heavy = app_cards.measure_images([(heavy, None, True, 600)], 600)
    alone_light = app_cards.measure_images([(light, None, True, 600)], 600)
    assert alone_heavy["centering_top_bottom"] == "45/55" and prices.scan_grade(alone_heavy) == 9
    assert alone_light["centering_top_bottom"] == "66/34" and prices.scan_grade(alone_light) == 8

    expected_worst = 100 * 126 / (126 + 64)
    for first, second in ([c_heavy, c_light], [c_light, c_heavy]):
        merged = centering.combined([first, second])
        assert merged.top == first.top
        assert merged.cropped == "top" and not merged.made_up
        assert merged.top_bottom == "66/34" and merged.left_right == "50/50"
        assert merged.worst == pytest.approx(expected_worst)

    for pair in ([(heavy, None, True, 600), (light, None, True, 600)],
                 [(light, None, True, 600), (heavy, None, True, 600)]):
        raw = app_cards.measure_images(pair, 600)
        assert raw["centering_left_right"] == "50/50"
        assert raw["centering_top_bottom"] == "66/34"
        assert raw["centering_worst"] == "66"
        assert raw["centering_cropped"] == "top"
        assert not raw.get("centering_inferred")
        assert prices.centring_grade(raw) == 8
        assert prices.scan_grade(raw) == 8
        # Matches the Swift CardCentering consistency invariant (worst within 0.5 of widest axis split).
        assert abs(int(raw["centering_worst"]) - max(66, 34, 50)) <= 0.5
        review = confidence.review({"card_id": "c1", "front_file": "f.jpg", "dpi": "600"} | raw, 600, {})
        assert review["ai_paused"]
        assert any("provisional" in text for text in review["warnings"])
        limiter, factors = grade_explanation.limits(raw, 2, None, 8, 600)
        assert "66/34" in limiter and "clipped the top border" in factors[0]["detail"]


@pytest.mark.parametrize("rotate, expected_lr, expected_tb", [
    (0, "50/50", "66/34"),
    (1, "34/66", "50/50"),
    (2, "50/50", "34/66"),
    (3, "66/34", "50/50"),
])
def test_proven_bound_preserves_orientation_across_all_four_edges(rotate, expected_lr, expected_tb):
    edge = scan_backing.AXES[rotate]
    heavy = centering.measure_centering(paper(136, 64, clip="top", amount=84).rotate(-90 * rotate, expand=True), edge)
    light = centering.measure_centering(paper(136, 64, clip="top", amount=10).rotate(-90 * rotate, expand=True), edge)
    assert heavy and light and heavy.cropped == light.cropped == edge
    for first, second in ([heavy, light], [light, heavy]):
        merged = centering.combined([first, second])
        assert getattr(merged, edge) == getattr(first, edge)
        assert merged.cropped == edge and not merged.made_up
        assert (merged.left_right, merged.top_bottom) == (expected_lr, expected_tb)
        assert merged.worst == pytest.approx(100 * 126 / 190)


def test_wider_clipped_strip_never_upgrades_a_grade_or_relaxes_worst():
    # True 100/100 card: heavy clip leaves 30/100 (23/77, grade 6); light clip leaves 90/100 (47/53).
    # 90 <= 100 proves no off-centering bound above 50/50, so [heavy, light] must keep 23/77 (no upgrade).
    heavy = centering.Centering(100, 100, 30, 100, cropped="top")
    light = centering.Centering(100, 100, 90, 100, cropped="top")
    hl = centering.combined([heavy, light])
    lh = centering.combined([light, heavy])
    assert hl.top == 30 and hl.cropped == "top" and hl.top_bottom == "23/77"
    assert hl.worst == pytest.approx(100 * 100 / 130)
    assert prices.centring_grade({"centering_worst": f"{hl.worst:.0f}"}) == 6
    assert lh.top == 90 and lh.cropped == "top" and lh.top_bottom == "47/53"
    assert lh.worst == pytest.approx(100 * 100 / 190)

    # Heavy clip 25/100 (20/80, worst 80) + light clip 115/100 (53/47, proven bound 53.5 < 80).
    # Bound is weaker than first observed departure, so [heavy, light] must stay 20/80.
    deep = centering.Centering(100, 100, 25, 100, cropped="top")
    shallow = centering.Centering(100, 100, 115, 100, cropped="top")
    merged = centering.combined([deep, shallow])
    assert merged.top == 25 and merged.top_bottom == "20/80" and merged.worst == pytest.approx(80.0)
    rev = centering.combined([shallow, deep])
    assert rev.top == 115 and rev.top_bottom == "53/47" and rev.worst == pytest.approx(100 * 115 / 215)

    # Exact departure tie (50/100 = 33/67 vs 200/100 = 67/33): worst unchanged, adopts proven direction.
    tie_a = centering.Centering(100, 100, 50, 100, cropped="top")
    tie_b = centering.Centering(100, 100, 200, 100, cropped="top")
    tie_ab, tie_ba = centering.combined([tie_a, tie_b]), centering.combined([tie_b, tie_a])
    assert tie_ab.top == 50 and tie_ba.top == 200
    assert tie_ab.top_bottom == tie_ba.top_bottom == "67/33"
    assert tie_ab.worst == pytest.approx(tie_ba.worst)

    # Both wider than opposite (90/60 vs 150/60): both orders enforce 71/29 (grade 7).
    w_a = centering.Centering(100, 100, 90, 60, cropped="top")
    w_b = centering.Centering(100, 100, 150, 60, cropped="top")
    for pair in ([w_a, w_b], [w_b, w_a]):
        res = centering.combined(pair)
        assert res.top == pair[0].top and res.top_bottom == "71/29"
        assert prices.centring_grade({"centering_worst": f"{res.worst:.0f}"}) == 7


def test_monotonicity_across_grid_and_multi_pass_permutations():
    for first in (0, 20, 50, 64, 90, 126):
        for opposite in (0, 40, 64, 100):
            for other in (0, 20, 50, 64, 90, 126, 200):
                a = centering.Centering(100, 100, first, opposite, cropped="top")
                b = centering.Centering(100, 100, other, opposite, cropped="top")
                res = centering.combined([a, b])
                assert res.top == first and res.cropped == "top"
                # Never weaker than the first pass alone (monotonic non-relaxation).
                assert res.worst >= a.worst - 1e-12
                # Always at least the proven lower bound whenever max(first, other) > opposite.
                widest = max(first, other)
                if widest > opposite:
                    assert res.worst >= 100 * widest / (widest + opposite) - 1e-12

    passes = [
        centering.Centering(100, 100, 52, 64, cropped="top"),
        centering.Centering(100, 100, 90, 64, cropped="top"),
        centering.Centering(100, 100, 126, 64, cropped="top"),
    ]
    for order in permutations(passes):
        res = centering.combined(list(order))
        assert res.top == order[0].top and res.cropped == "top"
        assert res.top_bottom == "66/34" and res.worst == pytest.approx(100 * 126 / 190)

    # Associativity when combining an already-combined clipped result with another pass.
    nested = centering.combined([centering.combined([passes[0], passes[2]]), passes[1]])
    assert nested.top == 52 and nested.cropped == "top"
    assert nested.top_bottom == "66/34" and nested.worst == pytest.approx(100 * 126 / 190)


def test_complete_edge_always_beats_clipped_repeats_and_clears_bound():
    heavy = centering.Centering(100, 100, 52, 64, cropped="top")
    light = centering.Centering(100, 100, 126, 64, cropped="top")
    complete = centering.Centering(100, 100, 136, 64)
    for order in permutations([heavy, light, complete]):
        res = centering.combined(list(order))
        assert res == complete
        assert not res.cropped and res.cropped_min == 0.0

    # Even if a noisy clipped strip were wider than a complete reading, complete still wins.
    complete_even = centering.Centering(100, 100, 100, 100)
    wider_clipped = centering.Centering(100, 100, 140, 100, cropped="top")
    for order in ([complete_even, wider_clipped], [wider_clipped, complete_even]):
        assert centering.combined(order) == complete_even

    # Combining a previously bounded clipped result with a complete scan clears cropped_min.
    bounded = centering.combined([heavy, light])
    assert bounded.cropped == "top" and bounded.cropped_min == 126.0
    assert centering.combined([bounded, complete]) == complete


def test_back_centering_same_edge_repeats_enforce_proven_bound_in_condition():
    # True back 360/36 (91/9 -> back centering cap 8). Heavy clip 320px leaves 40/36 (53/47 -> cap 10);
    # light clip 10px leaves 350/36 (91/9 -> cap 8).
    front = paper(100, 100, clip="top", amount=20)
    back_heavy = paper(360, 36, clip="top", amount=320, reverse=True)
    back_light = paper(360, 36, clip="top", amount=10, reverse=True)

    alone_heavy = condition.assess(front, back_heavy, dpi=600, cut_off=True)
    alone_light = condition.assess(front, back_light, dpi=600, cut_off=True)
    assert alone_heavy.grade == 9 and alone_heavy.notes == (condition.NOTE_CUT_OFF,)
    assert alone_light.grade == 8 and alone_light.notes[0] == "back off centre (50/50 or 91/9)"

    for pair in ([(front, back_heavy, True, None), (front, back_light, True, None)],
                 [(front, back_light, True, None), (front, back_heavy, True, None)]):
        assessed = condition.assess_scans(pair, dpi=600)
        assert assessed.grade == 8
        assert assessed.notes == ("back off centre (50/50 or 91/9)", condition.NOTE_CUT_OFF)

    for imgs in ([(front, back_heavy, True, 600), (front, back_light, True, 600)],
                 [(front, back_light, True, 600), (front, back_heavy, True, 600)]):
        raw = app_cards.measure_images(imgs, 600)
        assert raw["condition_grade"] == "8" and prices.scan_grade(raw) == 8
        assert "back off centre (50/50 or 91/9)" in raw["condition_note"]
        assert raw["centering_cropped"] == "top"


def test_measure_face_resets_stale_cropped_min_when_feed_edge_changes():
    img = paper(100, 100, clip="top", amount=20)
    stale = centering.Centering(100, 100, 52, 64, cropped="left", cropped_min=180.0)
    face = condition._measure_face(img, 600, "front", stale, "top")
    assert face.centring.cropped == "top" and face.centring.cropped_min == 0.0
    same = centering.Centering(100, 100, 52, 64, cropped="top", cropped_min=126.0)
    kept = condition._measure_face(img, 600, "front", same, "top")
    assert kept.centring.cropped == "top" and kept.centring.cropped_min == 126.0


def test_mixed_dpi_same_edge_repeats_preserve_exact_bound_on_front_and_back():
    # Pure scaling invariance across reference DPIs (300, 400, 600).
    low_heavy = centering.Centering(50, 50, 26, 32, cropped="top")
    high_light = centering.Centering(100, 100, 126, 64, cropped="top")
    at_300 = centering.combined([low_heavy, high_light.scaled(0.5)])
    at_600 = centering.combined([low_heavy.scaled(2.0), high_light])
    at_400 = centering.combined([low_heavy.scaled(4 / 3), high_light.scaled(2 / 3)])
    assert at_300.scaled(2.0) == at_600
    assert at_300.top_bottom == at_600.top_bottom == at_400.top_bottom == "66/34"
    assert at_300.worst == pytest.approx(at_600.worst)
    assert at_300.worst == pytest.approx(at_400.worst)

    # Real synthetic mixed-DPI front images (300 & 600 DPI in every order).
    heavy_600 = paper(136, 64, clip="top", amount=84)
    light_600 = paper(136, 64, clip="top", amount=10)
    heavy_300 = _resized(heavy_600, 0.5)
    light_300 = _resized(light_600, 0.5)
    for imgs, ref in (
        ([(heavy_300, None, True, 300), (light_600, None, True, 600)], 300),
        ([(light_600, None, True, 600), (heavy_300, None, True, 300)], 600),
        ([(heavy_600, None, True, 600), (light_300, None, True, 300)], 600),
        ([(light_300, None, True, 300), (heavy_600, None, True, 600)], 300),
    ):
        raw = app_cards.measure_images(imgs, ref)
        assert raw["centering_top_bottom"] == "66/34"
        assert raw["centering_worst"] == "66"
        assert raw["centering_cropped"] == "top"
        assert prices.scan_grade(raw) == 8

    # Mixed-DPI clipped backs (300 DPI heavy + 600 DPI light and reverse).
    front_600 = paper(100, 100, clip="top", amount=20)
    front_300 = _resized(front_600, 0.5)
    back_heavy_300 = _resized(paper(360, 36, clip="top", amount=320, reverse=True), 0.5)
    back_light_600 = paper(360, 36, clip="top", amount=10, reverse=True)
    for scans_in, ref in (
        ([(front_300, back_heavy_300, True, None, 300), (front_600, back_light_600, True, None, 600)], 300),
        ([(front_600, back_light_600, True, None, 600), (front_300, back_heavy_300, True, None, 300)], 600),
    ):
        assessed = condition.assess_scans(scans_in, dpi=ref)
        assert assessed.grade == 8
        assert assessed.notes[0] == "back off centre (50/50 or 91/9)"


@pytest.mark.parametrize("style", ["colour", "black"])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_framed_same_edge_repeats_keep_made_up_and_never_set_cropped_min(style, turn):
    shift = (9, -18) if style == "colour" else (6, -12)
    whole = framed_scan(style, scale=2, shift=shift)
    heavy = whole.crop((0, 64, whole.width, whole.height))
    light = whole.crop((0, 24, whole.width, whole.height))
    for img in (heavy, light):
        scans.mark_edge(img, "top")
    turned_heavy = scans.rotated_card(heavy, turn)
    turned_light = scans.rotated_card(light, turn)
    edge = scans.feed_edge(turned_heavy)
    c_heavy = centering.measure_centering(turned_heavy, edge)
    c_light = centering.measure_centering(turned_light, edge)
    assert c_heavy and c_light and c_heavy.framed and c_light.framed
    assert c_heavy.made_up == c_light.made_up == edge
    assert not c_heavy.cropped and not c_light.cropped
    ab, ba = centering.combined([c_heavy, c_light]), centering.combined([c_light, c_heavy])
    assert ab == ba
    assert ab.made_up == edge and not ab.cropped and ab.cropped_min == 0.0
    assert ab.worst == pytest.approx(70, abs=0.5)
    full = centering.measure_centering(scans.rotated_card(whole, turn))
    assert centering.combined([c_heavy, c_light, full]) == full


def test_mixed_framed_and_plain_never_borrows_inferred_width_or_upgrades_frame():
    framed = centering.Centering(30, 30, 390, 64, top_share=0.86, made_up="top")
    plain_a = centering.Centering(30, 30, 52, 64, cropped="top")
    plain_b = centering.Centering(30, 30, 126, 64, cropped="top")

    # A plain observation alone keeps its provisional ratio. Incompatible
    # framed and plain widths cannot support a combined ratio in either order.
    pf = centering.combined([plain_a])
    assert pf.cropped == "top" and pf.top == 52 and pf.cropped_min == 0.0
    assert pf.top_bottom == "45/55"
    assert centering.combined([plain_a, framed]) is None
    for order in permutations([framed, plain_a, plain_b]):
        assert centering.combined(list(order)) is None

    fpp = centering.combined([framed])
    assert fpp.framed and fpp.made_up == "top" and not fpp.cropped and fpp.cropped_min == 0.0
    # Even if constructed directly with cropped_min on a framed Centering, _cropped_axis is a no-op.
    manual = replace(fpp, cropped_min=126.0)
    assert (manual.left_right, manual.top_bottom, manual.worst) == (fpp.left_right, fpp.top_bottom, fpp.worst)


def test_support_prefers_backed_opposite_edge_while_applying_clipped_bound():
    # Pass 1 has backed bottom=64 and heavy-clipped top=52.
    # Pass 2 has unbacked/shadowed bottom=40 and light-clipped top=126.
    p1 = centering.Centering(100, 100, 52, 64, cropped="top")
    p2 = centering.Centering(100, 100, 126, 40, cropped="top")
    support = [{"left", "right", "bottom"}, {"left", "right"}]
    supported = centering.combined([p1, p2], support=support)
    unsupported = centering.combined([p1, p2])
    assert supported.top == 52 and supported.bottom == 64 and supported.cropped == "top"
    assert supported.top_bottom == "66/34" and supported.worst == pytest.approx(100 * 126 / 190)
    assert unsupported.bottom == 52 and unsupported.top_bottom == "71/29"
    assert prices.centring_grade({"centering_worst": f"{unsupported.worst:.0f}"}) == 7
    assert prices.centring_grade({"centering_worst": f"{supported.worst:.0f}"}) == 8


@pytest.mark.parametrize("turn", (0, 90, 180, 270))
def test_shorter_exposed_border_is_still_a_provisional_limit_when_it_arrives_second(turn):
    first = scans.rotated_card(paper(100, 100, clip="top", amount=70), turn)
    other = scans.rotated_card(paper(100, 100, clip="top", amount=10), turn)
    back = scans.rotated_card(paper(100, 100, clip="top", amount=10, reverse=True), turn)
    deep, shallow = (first, back, True, 600), (other, back, True, 600)
    original = app_cards.measure_images([deep], 600)
    assert prices.scan_grade(original) == 6
    assert prices.scan_grade(app_cards.measure_images([shallow], 600)) == 9
    for order in ([deep, shallow], [shallow, deep], [shallow, deep, shallow]):
        result = app_cards.measure_images(order, 600)
        for key in ("centering_top_bottom", "centering_left_right", "centering_cropped",
                    "centering_worst", "corners_seen", "back_corners_seen", "measured_sites"):
            assert result[key] == original[key]
        assert result["centering_worst"] == "77" and prices.scan_grade(result) == 6
        assert result["corners_seen"] == result["back_corners_seen"] == "2"
        assert not result.get("centering_inferred")
        view = confidence.review(dict(result, card_id="one", front_file="a", back_file="b", dpi="600"), 600, {})
        assert view["ai_paused"] and "uncertain" in view["explanation"]["factors"][0]["detail"]
    complete = tuple(scans.rotated_card(paper(100, 100, reverse=reverse), turn) for reverse in (False, True))
    for order in permutations([deep, shallow, (*complete, False, 600)]):
        result = app_cards.measure_images(list(order), 600)
        assert result["centering_worst"] == "50" and not result.get("centering_cropped")
        assert result["corners_seen"] == result["back_corners_seen"] == "4"


def test_shorter_back_border_can_limit_a_repeat_even_with_mixed_input_density():
    front = paper(100, 100, clip="top", amount=10)
    heavy = paper(200, 350, clip="top", amount=170, reverse=True)
    light = paper(200, 350, clip="top", amount=10, reverse=True)
    a, b = (front, heavy, True, 600), (_resized(front, 0.5), _resized(light, 0.5), True, 300)
    for sources in ([a, b], [b, a]):
        result = app_cards.measure_images(sources, 600)
        assert prices.scan_grade(result) == 8 and "back off centre" in result["condition_note"]
