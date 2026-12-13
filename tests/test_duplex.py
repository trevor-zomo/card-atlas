"""Cross-face evidence must be independent of the corner being checked."""

import csv
import json
import random

import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading import capture, defects, duplex, duplex_index

PAPER = (245, 245, 238)
BACKING = (198, 207, 215)


def scan(*, rounded=False, seed=None):
    image = Image.new("RGB", (778, 1078), BACKING)
    ImageDraw.Draw(image).rounded_rectangle((14, 14, 763, 1063), radius=20 if rounded else 0, fill=PAPER)
    image.paste((150, 40, 40), (54, 54, 724, 1024))
    if seed is not None:
        # Two distinctive edges. No changes in or near the tip measurement windows.
        rng = random.Random(seed)
        for x in (14, 762):
            for _ in range(32):
                y = rng.randrange(160, 890)
                image.paste(BACKING, (x, y, x + 2, y + rng.randrange(3, 14)))
    return image


@pytest.mark.parametrize("angle, reflection, opposite", [
    (0, "left_right", "tr"), (90, "diagonal", "tl"),
    (180, "top_bottom", "bl"), (270, "anti_diagonal", "br"),
])
def test_two_edge_signatures_match_all_turns_and_both_directions(angle, reflection, opposite):
    front = scan(rounded=True, seed=4)
    back = ImageOps.mirror(front).rotate(angle, expand=True)
    f = defects.inspect(front, 600, "front", other=back)["defects"]
    b = defects.inspect(back, 600, "back", other=front)["defects"]
    assert f["ceiling"] == b["ceiling"] and f["limiters"] == b["limiters"]
    report = f["duplex"]
    assert report == b["duplex"]
    assert report["status"] == "edges" and report["suggested"] == reflection
    pairs = report["options"][reflection]["pairs"]
    assert len({v["back"] for v in pairs.values()}) == 4
    assert pairs["tl"]["back"] == opposite
    assert pairs["tl"]["shape"] == "similar_wear" and pairs["tl"]["shared"] == ["rounding"]
    assert pairs["tl"]["difference_mm"] == 0
    # The matrix used by the loupe brings the corresponding back tip to the front.
    def signs(code):
        return (-1 if code[1] == "l" else 1, -1 if code[0] == "t" else 1)

    a, c, b, d = report["options"][reflection]["matrix"]
    for key, match in pairs.items():
        x, y = signs(match["back"])
        assert (a * x + b * y, c * x + d * y) == signs(key)


def test_matching_tip_loss_or_unrelated_edges_do_not_decide_orientation():
    for front, back in [(scan(rounded=True), scan(rounded=True)), (scan(seed=4), scan(seed=42))]:
        report = defects.inspect(front, 600, "front", other=back)["defects"]["duplex"]
        assert report["status"] == "ambiguous" and report["suggested"] is None
        assert set(report["options"]) == {"left_right", "top_bottom"}


def test_opposing_feed_edges_show_the_other_two_corners_and_reject_ties():
    front = scan().crop((14, 0, 778, 1078))
    back = scan().crop((0, 0, 764, 1078))
    report = defects.inspect(front, 600, "front", cut_off=True, other=back)["defects"]["duplex"]
    assert report["status"] == "feed" and report["suggested"] == "left_right"
    pairs = report["options"]["left_right"]["pairs"]
    assert pairs["tl"]["shape"] == "missing" and pairs["tl"]["difference_mm"] is None
    assert pairs["tr"]["shape"] == "little_setback"
    tied = defects.inspect(scan(), 600, "front", cut_off=True, other=back)["defects"]["duplex"]
    assert tied["suggested"] is None


def test_one_sided_stain_is_separate_from_shape_and_different_wear_survives():
    front, back = scan(seed=4), ImageOps.mirror(scan(seed=4))
    front.paste((224, 181, 133), (22, 22, 38, 38))
    front.paste(BACKING, (740, 14, 764, 38))
    report = defects.inspect(front, 600, "front", other=back)["defects"]["duplex"]
    pairs = report["options"][report["suggested"]]["pairs"]
    assert pairs["tl"]["front_marks"] == ["discoloration"] and pairs["tl"]["shape"] == "little_setback"
    assert pairs["tr"]["shape"] == "different" and not pairs["tr"]["shared"]


def test_notches_must_share_a_physical_edge_and_location_and_have_good_support():
    def tip(edge, distance, level="high"):
        return {"wear_mm": .04, "confidence": level,
                "findings": [{"kind": "ding", "edge": edge, "distance_mm": distance}]}

    a = tip("left", .4)
    assert duplex._compare(a, tip("right", .41), 0, 600)["shared"] == ["ding"]
    for b in [tip("top", .4), tip("right", 1.1), tip("right", .4, "low")]:
        assert not duplex._compare(a, b, 0, 600)["shared"]


def test_equal_setback_is_not_proof_of_a_specific_defect():
    a = {"wear_mm": .352, "confidence": "high", "findings": [{"kind": "tip_wear"}]}
    b = a | {"findings": [{"kind": "rounding"}]}
    comparison = duplex._compare(a, b, 0, 600)
    assert comparison["shape"] == "similar_wear" and comparison["shared"] == []


def test_pair_rejected_for_unavailable_unmeasurable_or_incompatible_images():
    front = scan()
    for other, kw, reason in [
        (None, {}, "single"), (None, {"missing_pair": True}, "missing_pair"),
        (scan(), {"suspect_pair": True}, "pair_warning"),
        (Image.new("RGB", front.size), {}, "no_evidence"),
        (scan().resize((500, 690)), {}, "incompatible"),
    ]:
        result = defects.inspect(front, 600, "front", other=other, **kw)
        assert result["defects"]["duplex"] == {"status": reason}


def test_load_hint_requires_unanimous_independent_anchors_and_current_files(tmp_path):
    row = {"card_id": "target", "batch": "stack", "scanned_at": "instant", "dpi": "600",
           "status": capture.STATUS_OK, "sides": capture.SIDES_CHECKED}
    group = duplex_index._group(row)
    anchors = [{"id": str(i), "group": group, "hashes": {"front": f"f{i}", "back": f"b{i}"},
                "turns": i % 4, "direct": duplex_index.NAMES[(2 - i) % 4]} for i in range(5)]
    hashes = {"front": "a", "back": "b"}
    target = {"id": "target", "hashes": hashes, "turns": 1, "direct": None, "group": group}
    hints = duplex_index._hints([*anchors, target])
    assert hints["target"]["suggested"] == "anti_diagonal"
    assert not duplex_index._hints([*anchors[:-1], anchors[0], target])
    reused = anchors[-1] | {"hashes": {"front": "b0", "back": "b4"}}
    assert not duplex_index._hints([*anchors[:-1], reused, target])
    assert not duplex_index._hints([*anchors, target | {"hashes": {"front": "b1", "back": "z"}}])
    assert not duplex_index._hints([*anchors, anchors[0] | {"turns": 2}, target])
    assert not duplex_index._hints([*anchors, target | {"group": ["stack", "later", "600"]}])
    (tmp_path / duplex_index.INDEX).write_text(json.dumps({"version": 1, "hints": hints}))
    initial = {"status": "ambiguous", "options": {"anti_diagonal": {}, "diagonal": {}}}
    report = initial.copy()
    duplex_index.apply_hint(tmp_path, row, hashes | {"front": "changed"}, report)
    assert report == initial
    duplex_index.apply_hint(tmp_path, row | {"sides": ""}, hashes, report)
    assert report == initial
    duplex_index.apply_hint(tmp_path, row, hashes, report)
    assert report["status"] == "load" and report["votes"] == 5
    conflict = initial | {"status": "conflict"}
    duplex_index.apply_hint(tmp_path, row, hashes, conflict)
    assert conflict["status"] == "conflict"


def test_index_uses_only_selected_checked_pairs_and_preserves_the_catalogue(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    rows = []
    for i in range(6):
        front = scan(seed=i if i else None)
        back = ImageOps.mirror(front)
        back.paste((30, 60, 90), (60, 60, 340, 630))
        row = {"card_id": str(i), "batch": "box", "scanned_at": "timestamp", "dpi": "600",
               "status": capture.STATUS_OK, "sides": capture.SIDES_CHECKED}
        for side, image in (("front", front), ("back", back)):
            path = images / f"{i}_{side}.png"
            image.save(path)
            row[side + "_file"] = str(path.relative_to(tmp_path))
        rows.append(row)
    catalogue = tmp_path / "cards.csv"
    with catalogue.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    before = catalogue.read_bytes()
    sample = tmp_path / "sample.csv"
    sample.write_text("card_id\n0\n1\n2\n3\n4\n")
    assert duplex_index.build(tmp_path, sample) == 0
    sample.write_text(sample.read_text() + "5\n")
    assert duplex_index.build(tmp_path, sample) == 1
    hints = json.loads((tmp_path / duplex_index.INDEX).read_text())["hints"]
    assert hints["0"]["suggested"] == "left_right" and hints["0"]["votes"] == 5
    assert catalogue.read_bytes() == before and not (tmp_path / "cards.db").exists()
    assert duplex_index._record(tmp_path, rows[1] | {"sides": ""}) is None


def test_rotation_recovery_rejects_symmetric_or_replaced_originals(tmp_path):
    path = tmp_path / "original.jpg"
    image = scan()
    image.paste((21, 211, 61), (45, 50, 320, 510))
    image.save(path, quality=95)
    assert duplex_index._turn(path, image.rotate(90, expand=True)) == 1
    assert duplex_index._turn(path, scan()) is None
    scan().save(path, quality=95)
    assert duplex_index._turn(path, scan()) is None
