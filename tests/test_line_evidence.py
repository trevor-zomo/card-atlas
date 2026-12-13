"""Exercise the line detector independently of the frozen scan selection."""

import json

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import line_evidence as lines
from card_grading import line_tracks as tracks


def _design():
    rng = np.random.default_rng(504)
    texture = rng.integers(38, 160, (48, 36), dtype=np.uint8)
    return cv2.resize(texture, (480, 660), interpolation=cv2.INTER_CUBIC)


def _print(mark=True):
    g = _design()
    if mark:
        g[300:302, 100:354] += 57
    return Image.fromarray(g)


def _back(*places):
    g = np.full((660, 480), 140, np.uint8)
    for y in places:
        g[y:y+2, 126:380] -= 55
    return Image.fromarray(g)


def _report(status="feed", tips=2):
    face = {"matrix": [1, 0, 0, 0, 1, 0],
            "corners": {"tl": {"point": [0, 0]}, "tr": {"point": [479, 0] if tips == 2 else None}}}
    option = {"matrix": [-1, 0, 0, 1], "pairs": {"tl": {"back": "tr"}, "tr": {"back": "tl"}}}
    return {"duplex": {"status": status, "suggested": "left_right", "options": {"left_right": option},
                       "faces": {"front": face, "back": {**face, "corners": {"tl": {"point": [0, 0]},
                                                                             "tr": {"point": [479, 0]}}}}},
            "ceiling": 9}


@pytest.mark.parametrize("scale", [1, 2])
def test_thin_highlight_crosses_changing_photo_tones_at_native_resolution(scale):
    image = _print().resize((480 * scale, 660 * scale), Image.Resampling.NEAREST)
    finding = lines.inspect(image, None, 300 * scale, {})["findings"][0]
    assert finding["kind"] == "photo" and finding["assessment"] == "unresolved"
    assert finding["length_mm"] == pytest.approx(21.4, abs=.3)
    assert finding["path"][0][1] == pytest.approx(300 * scale, abs=3)
    assert not finding["review_before_grading"]
    assert not lines.inspect(image, None, 150, {})["findings"]


@pytest.mark.parametrize(("source", "tips", "grade_review"), [
    ("edges", 2, True), ("feed", 2, True), ("load", 2, False), ("edges", 1, False)
])
def test_independent_reverse_requires_reliable_orientation_and_tips(source, tips, grade_review):
    report = _report(source, tips)
    original = json.dumps(report)
    data = lines.inspect(_print(), _back(302), 300, report)
    mark = data["findings"][0]
    assert mark["reverse"]["matched"] and mark["reverse"]["polarity"] == "dark"
    assert mark["review_before_grading"] is grade_review
    assert mark["assessment"] == ("both" if grade_review else "tentative")
    assert json.dumps(report) == original
    assert json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("places", [(300, 322), (315,), ()])
def test_parallel_printed_lines_and_distant_marks_do_not_confirm(places):
    mark = lines.inspect(_print(), _back(*places), 300, _report())["findings"][0]
    assert not mark["reverse"]["matched"] and mark["assessment"] == "unresolved"


def test_aligned_print_overrides_reverse_and_unique_scratch_requires_a_reference():
    same = Image.fromarray(np.rot90(np.asarray(_print()) + 1))
    v = lines.inspect(_print(), _back(300), 300, _report(), [("copy", same)])["findings"][0]
    assert v["comparison"] == "repeated" and v["assessment"] == "artwork"
    assert not v["review_before_grading"]
    v = lines.inspect(_print(), _back(), 300, _report(), [("copy", _print(False))])["findings"][0]
    assert v["assessment"] == "scratch_check" and v["copy_id"] == "copy"


def test_follow_corner_seed_but_never_choose_orientation_from_a_visible_fold():
    g = np.full((660, 480), 110, np.uint8)
    cv2.line(g, (12, 135), (135, 12), 210, 2)
    report = _report("conflict")
    report["ink"] = {"edges": {"top": {"wear": {"line": {
        "start": [12, 135], "end": [61, 86], "region": "corner"}}}}}
    data = lines.inspect(Image.fromarray(g), Image.fromarray(np.fliplr(g)), 300, report)
    v = data["findings"][0]
    assert v["kind"] == "corner" and v["extended"] and v["length_mm"] > 14
    assert v["assessment"] == "orientation_check" and "back" not in v
    assert not data["registered"] and not v["review_before_grading"]
    assert v["alternatives"]["left_right"]["reverse"]["matched"]
    report["duplex"]["status"] = "edges"
    valid = lines.inspect(Image.fromarray(g), Image.fromarray(np.fliplr(g)), 300, report)["findings"][0]
    assert valid["assessment"] == "both"
    report["duplex"]["faces"]["back"]["corners"]["tr"]["point"][0] -= 25
    assert lines.register(report["duplex"], 300) is None


def _track(k, sign=1):
    g = np.tile(np.linspace(45, 158, 380, dtype=np.uint8), (530, 1)) + 16 * k
    g[250+k] = g[250+k].astype(float) + 32 * sign
    image = Image.fromarray(np.rot90(g, k))
    found, = tracks.profiles(image, 300, k)
    return dict(found, side="back", batch="b", scanned_at="now", dpi="300",
                sha256=str(k), card_id=str(k), design=("1971", "Topps", str(k)))


@pytest.mark.parametrize("sign", [-1, 1])
def test_scanner_position_survives_rotation_with_distinct_cards_and_loads(sign):
    rows = [_track(k, sign) for k in range(3)]
    assert len(tracks.repeats(rows)) == 3
    for key in ("design", "sha256", "profile", "card_id"):
        assert not tracks.repeats([*rows[:2], rows[2] | {key: rows[1][key]}])
    for key in ("dpi", "side", "polarity", "batch", "scanned_at"):
        assert not tracks.repeats([*rows[:2], rows[2] | {key: "other"}])
    assert not tracks.repeats([*rows[:2], rows[2] | {"y": 253}])


def test_uniform_printed_rule_and_unknown_feed_orientation():
    g = np.full((500, 300), 125, np.uint8)
    g[125] = 200
    assert tracks.profiles(Image.fromarray(g), 300, 0) == []
    assert tracks.profiles(Image.fromarray(g), 300, None) is None


def test_uniform_bright_diagonal_can_cross_a_photo_but_plain_frame_cannot():
    g = _design()
    cv2.line(g, (61, 188), (367, 342), 254, 1)
    result = lines.inspect(Image.fromarray(g), None, 300, {})
    assert result["findings"][0]["length_mm"] > 25
    g = _design()
    cv2.line(g, (61, 188), (367, 188), 254, 1)
    assert not lines.inspect(Image.fromarray(g), None, 300, {})["findings"]


def test_faint_path_requires_independent_back_evidence_even_for_preview():
    g = np.full((660, 480), 130, np.uint8)
    b = g.copy()
    cv2.line(g, (95, 125), (325, 306), 167, 2, cv2.LINE_AA)
    cv2.line(b, (384, 125), (154, 306), 70, 2, cv2.LINE_AA)
    f, back = Image.fromarray(g), Image.fromarray(b)
    for status in ("load", "conflict", "ambiguous"):
        assert not lines.inspect(f, back, 300, _report(status))["findings"]
    assert not lines.inspect(f, back, 300, _report(tips=1))["findings"]
    assert not lines.inspect(f, _back(), 300, _report())["findings"]
    mark, = lines.inspect(f, back, 300, _report())["findings"]
    assert mark["assessment"] == "tentative" and mark["paired_search"]
    assert not mark["review_before_grading"]


def test_control_does_not_edit_or_feed_into_scan_results():
    from card_grading import line_review

    a, b = Image.new("L", (480, 660), 100), Image.new("L", (480, 660), 140)
    trials = line_review._controls(a, b, 300, _report(), "f" * 64)
    assert not trials[0]["paired"] and all(t["paired"] for t in trials[1:])
    assert not any(t["shifted"] or t["original_back"] for t in trials)
    assert a.getextrema() == (100, 100) and b.getextrema() == (140, 140)
    assert not line_review._controls(a, b, 300, _report("load"), "f" * 64)


def test_portable_report_separates_hypotheses_escapes_names_and_handles_empty_queue(tmp_path):
    import csv

    from card_grading import line_review

    row = dict(player="=formula</script>", batch="one", scanned_at="sample")
    pair = dict(card_id="abc", year="1971", brand="Topps", number="46", dpi="300",
                front_sha256="a"*64, back_sha256="b"*64, scan_ceiling="9")
    position = {"diagonal": {"reverse": {"matched": True}, "back": "mock"}}
    result = dict(status="conflict", registered=False, ceiling=9, tracks=dict(front=[], back=None), controls=[],
                  findings=[dict(kind="edge", length_mm=5, extended=False, review_before_grading=False,
                                 assessment="orientation_check", alternatives=position)])
    summary = line_review._write(tmp_path, [(row, pair)], [result])
    assert summary["first"] == 1 and summary["faces_checked"] == 1 and summary["review_before_grading"] == 0
    assert "formula</script>" not in (tmp_path / "review.html").read_text()
    with (tmp_path / "findings.csv").open(encoding="utf-8-sig") as f:
        item, = list(csv.DictReader(f))
    assert item["player"].startswith("'=") and not item["back_matched"]
    assert json.loads(item["unverified_positions"])["diagonal"] == {"reverse": {"matched": True}}
    with pytest.raises(ValueError, match="empty"):
        line_review.run(tmp_path, tmp_path / "missing", tmp_path)
    result["findings"] = []
    empty = line_review._write(tmp_path / "other", [(row, pair)], [result])
    assert empty["first"] == 0 and empty["lines"] == 0
