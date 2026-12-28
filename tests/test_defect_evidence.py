"""Support for a cue must come from evidence independent of the cue being tested."""

from __future__ import annotations

import json
import random

import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import defect_evidence, defects, scans


def scan(*, radius=0, mark=None, variant=0, profile=False):
    image = Image.new("RGB", (778, 1078), (198, 207, 215))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((14, 14, 763, 1063), radius, (245, 242, 232))
    draw.rectangle((54, 54, 723, 1023), (150, 40, 40))
    draw.rectangle((172, 185, 308, 499), (245, 198, 16))
    draw.rectangle((333, 570, 620, 680), (80, 201, 241))
    draw.rectangle((370, 190, 561, 440), (22, 11, 82))
    if variant:
        draw.rectangle((390, 307, 440 + variant, 333), (63, 49, 103))
    if mark:
        a, b = mark
        draw.rectangle((a, b, a + 9, b + 9), (224, 181, 133))
    if profile:
        rng = random.Random(4)
        for x in (14, 762):
            for _ in range(32):
                y = rng.randrange(160, 890)
                image.paste((198, 207, 215), (x, y, x + 2, y + rng.randrange(3, 14)))
    return image


def inspect(image, *repeats, other=None):
    return defects.inspect(image, 600, "front", other=other,
                           rescans=[(v, 600, False) if v else None for v in repeats])


def test_matching_physical_shape_and_provisional_orientation_are_distinct():
    a = scan(radius=20, profile=True)
    b = ImageOps.mirror(a)
    view = inspect(a, other=b)
    report = view["defects"]
    assert report["duplex"]["status"] == "edges"
    for v in [view, defects.inspect(b, 600, "back", other=a)]:
        f, = v["defects"]["evidence"]["regions"]["tl"]
        assert (f["kind"], f["support"], f["opposite"]) == ("rounding", "corroborated", "agrees")
    for source in ("load", "ambiguous", "conflict"):
        report["duplex"]["status"] = source
        f, = defect_evidence.assess(view, [], 0)["regions"]["tl"]
        assert f["support"] == "suggestive" and f["opposite"] == "unknown"


def test_matched_shape_does_not_confirm_front_color_and_disagreement_is_visible():
    front = scan(mark=(25, 25), profile=True)
    report = inspect(front, other=ImageOps.mirror(scan(profile=True)))["defects"]
    color, = report["evidence"]["regions"]["tl"]
    assert color["kind"] == "discoloration"
    assert color["support"] == "suggestive" and color["opposite"] == "little_loss"
    assert report["evidence"]["review"][0]["reason"] == "surface"
    report = inspect(scan(radius=20, profile=True), other=ImageOps.mirror(scan(profile=True)))["defects"]
    assert report["evidence"]["regions"]["tl"][0]["support"] == "mixed"


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_repeat_requires_unique_pixels_aligned_print_and_consistent_measurement(turn):
    original = scan(radius=20)
    rotated = scan(radius=20, variant=1).rotate(turn, expand=True)
    view = inspect(original, rotated, rotated.copy(), original.rotate(180), None)
    evidence = view["defects"].pop("evidence")
    assert (evidence["linked"], evidence["aligned"]) == (4, 1)
    cue, = evidence["regions"]["tl"]
    assert cue["support"] == "corroborated" and cue["agrees"] == 1
    alone = defects.inspect(original, 600, "front")
    assert alone["defects"].pop("evidence")["regions"]["tl"][0]["support"] == "suggestive"
    assert view == alone


@pytest.mark.parametrize(("turn", "edge"), [(0, "top"), (90, "right"), (180, "bottom"), (270, "left")])
def test_aligned_evidence_keeps_its_own_feed_edge(turn, edge):
    first = scan()
    candidate = scan(variant=1).rotate(turn, expand=True)
    scans.mark_edge(candidate, "top")
    aligned = defect_evidence.align(first, candidate, 600, 600, set())
    assert scans.feed_edge(aligned) == edge
    assert scans.feed_edge(candidate) == "top"
    assert not scans.feed_edge(first)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_a_second_pass_that_was_cut_and_tilted_differently_is_lined_up_all_the_same(turn):
    """Lines of small print, as on a back, lie beside themselves after a shift of a millimetre."""
    first = Image.new("RGB", (778, 1078), (245, 242, 232))
    draw, rng = ImageDraw.Draw(first), random.Random(4)
    for y in range(90, 960, 26):
        x = 70
        while x < 640:
            word = rng.randrange(10, 60)
            draw.rectangle((x, y, x + word, y + 13), (70, 60, 60))
            x += word + 14
    again = first.rotate(2, Image.Resampling.BICUBIC, fillcolor=(245, 242, 232)).crop((26, 10, *first.size))
    again = again.resize((again.width // 2, again.height // 2))
    assert defect_evidence.artwork_turns(first, again.rotate(-turn, expand=True)) == turn // 90
    assert defect_evidence.artwork_turns(first, Image.new("RGB", first.size, (150, 40, 40))) is None


def test_what_only_the_limit_has_seen_is_nothing_to_look_at_in_the_picture():
    # The limit of a photo's back is taken at another scale than its picture, in which a corner can be out of sight
    limits = [{"metric": metric, "side": "back", "location": place}
              for metric, place in (("wear", "top-left"), ("edge", "left"))]
    view = {"side": "back", "defects": {"corner_analysis": {}, "corners": {}, "edges": {}, "limiters": limits}}
    assert defect_evidence.assess(view, [], 0)["review"] == []


def test_bad_or_mixed_repeats_never_supply_a_confident_match():
    original = scan(radius=20)
    repeat = scan(radius=20, variant=1)
    other = ImageOps.invert(scan())
    view = inspect(original, repeat, scan(variant=2), other, Image.new("RGB", original.size))
    ev = view["defects"]["evidence"]
    assert ev["aligned"] == 2
    cue, = ev["regions"]["tl"]
    assert (cue["support"], cue["agrees"], cue["differs"]) == ("mixed", 1, 1)
    assert not defect_evidence.align(original, repeat, 600, 300, set())
    assert not defect_evidence.align(original, repeat, 600, float("nan"), set())
    assert not defect_evidence.align(original, repeat, 600, 600, {defect_evidence.pixel_id(repeat)})


@pytest.mark.parametrize("mark,support", [((26, 25), "corroborated"), ((38, 38), "mixed"), (None, "mixed")])
def test_repeat_color_requires_overlap_on_stock_and_excludes_unrelated_pixels(mark, support):
    first = scan(mark=(25, 25))
    other = scan(mark=mark, variant=1).rotate(90, expand=True)
    d = inspect(first, other)["defects"]
    assert d["evidence"]["regions"]["tl"][0]["support"] == support
    assert all("patches" not in q for q in d["corners"].values())
    json.dumps(d, allow_nan=False)
    # No backing on this side of the rescan, so there is no contrary vote.
    hidden = scan(variant=1).crop((14, 0, 778, 1078))
    report = inspect(first, hidden)["defects"]["evidence"]
    assert report["aligned"] == 1
    assert report["regions"]["tl"][0]["support"] == "suggestive"


def test_weak_or_missing_tips_and_unrelated_notches_do_not_gain_support():
    a = scan(radius=20, profile=True)
    view = inspect(a, other=ImageOps.mirror(a))
    d = view["defects"]
    d["corner_analysis"]["tl"]["confidence"] = "low"
    assert defect_evidence.assess(view, [], 0)["regions"]["tl"][0]["support"] == "limited"
    d["corner_analysis"]["tl"]["confidence"] = "high"
    pair = d["duplex"]
    pair["options"]["left_right"]["pairs"]["tl"]["shared"] = ["ding"]
    ding = {"kind": "ding", "edge": "left", "distance_mm": .55}
    d["corner_analysis"]["tl"]["findings"] = [ding, ding | {"edge": "top"}]
    pair["faces"]["back"]["corners"]["tr"]["findings"] = [ding | {"edge": "right"}]
    f, g = defect_evidence.assess(view, [], 0)["regions"]["tl"]
    assert f["support"] == "corroborated" and g["support"] == "suggestive"
    assert f["metric"] is None and g["metric"] is None
    hidden = inspect(Image.new("RGB", (60, 80)))["defects"]["evidence"]
    assert hidden["regions"]["tl"] == [{"kind": "missing_evidence", "support": "unavailable"}]
    assert hidden["review"] == []
