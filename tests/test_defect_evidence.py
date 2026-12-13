"""Support for a cue must come from evidence independent of the cue being tested."""

from __future__ import annotations

import json
import random

import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import defect_evidence, defects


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
