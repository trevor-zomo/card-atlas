import copy
import hashlib
import json
import math

import numpy as np
import pytest
from PIL import Image, ImageOps

from card_grading import capture, condition, corner_precision, defects, grade_calibration, line_review
from card_grading import precision_review as review
from card_grading.centering import Centering

CENTER = Centering(50, 50, 50, 50)


def scan(color=(144, 42, 64)):
    card = Image.new("RGB", (750, 1050), (245, 245, 238))
    card.paste(color, (40, 40, 710, 1010))
    return ImageOps.expand(card, 14, fill=(198, 207, 215))


@pytest.mark.parametrize("dpi", [300, 600])
def test_fractional_stock_crossings_on_all_four_tips(dpi):
    # Linear transition across a diagonal cut. Interpolation should resolve
    # shifts smaller than either a native pixel or one step along a ray.
    y, x = np.indices((180, 160))
    field = condition.TOLERANCE + 5 * (40.75 - x - y)
    points = np.array([[16.21, 15.35], [16.25, 15.35], [16.31, 15.35]])
    expected = (40.75 - points.sum(axis=1)) / (math.sqrt(2) * math.cos(math.radians(10))) * 25.4 / dpi
    for name in condition.CORNERS:
        p, f = points.copy(), field
        if "right" in name:
            f, p[:, 0] = f[:, ::-1], field.shape[1] - 1 - p[:, 0]
        if "bottom" in name:
            f, p[:, 1] = f[::-1], field.shape[0] - 1 - p[:, 1]
        actual = condition._setbacks(f, name, p, dpi)
        np.testing.assert_allclose(actual, expected, atol=1e-8)
        assert np.all(np.diff(actual) < 0)


def test_two_independent_bands_are_required_even_if_the_other_samples_are_plentiful():
    band = np.ones(120, dtype=bool)
    position = np.full(120, 12.125)
    edge = dict(position=position, visible=band.copy())
    assert len(corner_precision._fits(edge, band, 300)) == 8
    position[0:20] += .4
    assert np.ptp([line[1] for line in corner_precision._fits(edge, band, 300)]) > .05
    for k in (0, 40, 80):
        edge["visible"][k:k + 10] = False
    assert edge["visible"].mean() == .75
    assert corner_precision._fits(edge, band, 300) == []


def test_real_pipeline_preserves_grade_and_omits_unchecked_missing_or_suspect_pairs():
    a, b = scan(), scan((80, 88, 112))
    before = defects.inspect(a, 300, "front", other=b)
    after = defects.inspect(a, 300, "front", other=b, with_severity=True)
    data = after["defects"].pop("precision")
    after["defects"].pop("severity")
    assert after == before
    assert data["status"] == "stable" and data["baseline"] == data["low"] == data["high"] == 9
    assert data["tested"] == 8 and all(t["fits"] == 64 for t in data["corners"])
    for extra in (dict(other=b, suspect_pair=True), dict(missing_pair=True), dict(other=None)):
        assert "precision" not in defects.inspect(a, 300, "front", **extra, with_severity=True)["defects"]


def test_missing_weak_and_ambiguous_tips_do_not_gain_ranges():
    view, outline, _, _ = condition.measure_boundary(scan(), 300, "front", False)
    view["cut_edge_candidates"] = ["top", "left"]
    view["corner_support_pct"]["br"] = 55
    rows = list(corner_precision._readings("front", view, outline, 300))
    assert [r["reason"] for r in rows] == ["feed_ambiguity"] * 3 + ["weak_fit"]
    assert not any(r["fits"] for r in rows)
    view, outline, _, _ = condition.measure_boundary(scan().crop((14, 0, 778, 1078)), 300, "front", True)
    rows = list(corner_precision._readings("front", view, outline, 300))
    assert all(r["wear"] is None and not r["fits"] for r in rows if "left" in r["place"])


def reading(name, original, low, high, side="front"):
    return dict(side=side, place=name, wear=original, low=low, high=high, median=original, fits=64)


def test_combined_setbacks_recompute_ties_and_keep_other_constraints():
    rows = [reading("top-left", .16, .14, .19), reading("top-right", .16, .14, .19)]
    look = condition.Look(CENTER, "", {t["place"]: t["wear"] for t in rows}, {}, {})
    before = copy.deepcopy(look)
    p = corner_precision._summarize({"front": look}, rows, CENTER, 300, False)
    assert p["status"] == "borderline" and p["action"] == "higher_dpi"
    assert (p["low"], p["baseline"], p["high"]) == (7, 8, 8)
    assert all(t["less"] == t["more"] == 8 for t in rows)
    assert look == before
    assert corner_precision._summarize({"front": look}, rows, CENTER, 600, False)["action"] == "inspect"
    look.corner_marks["top-left"] = .7
    p = corner_precision._summarize({"front": look}, rows, CENTER, 300, False)
    assert p["status"] == "stable" and p["low"] == p["high"] == 6


def test_last_visible_limit_can_disappear_and_unavailable_never_becomes_a_grade():
    rows = [reading("top-left", .18, .12, .20, side="back")]
    views = {"front": None, "back": condition.Look(None, "", {"top-left": .18}, {}, {})}
    p = corner_precision._summarize(views, rows, CENTER, 600, False)
    assert p["baseline"] == 7 and p["high"] is None and p["status"] == "limited"
    p = corner_precision._summarize(views, rows, None, 300, False)
    assert p["status"] == "unavailable" and p["low"] is p["high"] is None


def test_trial_summary_distinguishes_tips_and_missing_grades_and_counts_cards_once():
    cases = [dict(case=case, ceiling=cap, wear_only=wear, feed=feed, coverage=False, status="stable")
             for case, cap, wear, feed in (("repeat", 7, 7, False), ("softer", 6, 6, False), ("stronger", 6, 6, False),
                                           ("trim", None, None, True), ("half", 8, 7, False))]
    record = dict(card_id="1", player="", year="", brand="", number="", dpi=600, front_sha256="", back_sha256="",
                  precision=dict(corners=[], baseline=7, measured=0, tested=0, status="borderline", action="inspect"),
                  trials=cases)
    summary = review._summarize([record])[0]
    assert summary["same_tip_wear"]["borderline"] == dict(cards=1, changed_cards=1, trials=2, changed_trials=2)
    assert summary["cases"]["trim"]["outcomes"] == {"lost": 1}
    assert summary["cases"]["trim"]["wear_outcomes"] == {"coverage": 1}
    assert summary["simulated_300_to_original_600"]["stable"] == {"changed": 1}


def test_review_on_real_files_protects_holdouts_and_validates_inputs(tmp_path):
    lib = tmp_path / "library"
    (lib / "images").mkdir(parents=True)
    pair = dict(card_id="a", year="1980", brand="Example", number="3", dpi="300")
    row = dict(pair, status=capture.STATUS_OK, note="", sides=capture.SIDES_CHECKED, card_number="3",
               player="</script>Example")
    for side, im in (("front", scan()), ("back", scan((40, 94, 22)))):
        row[side + "_file"] = "images/" + side + ".png"
        path = lib / row[side + "_file"]
        im.save(path)
        pair[side + "_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    line_review._csv(lib / "cards.csv", [row], list(row))
    sample = tmp_path / "pairs.csv"
    line_review._csv(sample, [pair], list(pair))
    with pytest.raises(ValueError, match="No eligible"):
        review.run(lib, sample, tmp_path / "out", exclude=[sample])
    record = review._measure((lib, row, pair))
    assert all(t["case"] != "half" for t in record["trials"])
    assert next(t for t in record["trials"] if t["case"] == "repeat")["ceiling"] == 9
    out = tmp_path / "out"
    review._write(out, [record])
    assert len(grade_calibration._rows(out / "corners.csv")) == 8
    html = (out / "review.html").read_text()
    assert "</script>Example" not in html and "@@" not in html
    assert json.loads(html.split('id="payload">')[1].split("</script>")[0])[0] == record
    with pytest.raises(ValueError, match="empty output"):
        review.run(lib, sample, out)
    with pytest.raises(ValueError, match="Scan changed"):
        review._measure((lib, row, pair | {"front_sha256": "wrong"}))
