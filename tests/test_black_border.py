"""Controls for the black-border preview. No physical damage labels are implied."""

import json

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import condition, defects, ink_analysis


def _card(kind, scale=1):
    a = np.full((740, 550, 3), (8, 9, 5), np.uint8)
    a[50:-50, 50:-50] = (110, 60, 50)
    paper = (208, 188, 153)
    if kind == "texture":
        a[100:105, :3] = paper
    elif kind == "minor":
        a[100:116, :4] = paper
    elif kind == "moderate":
        a[101:112, :8] = paper
    elif kind == "broad":
        a[101:165, :8] = paper
    elif kind == "distributed":
        for start in range(96, 600, 55):
            a[start:start + 9, :6] = paper
    elif kind == "print":
        a[245:550, :10] = (255, 255, 242)
    elif kind in ("line", "rule"):
        a[200:204, :8] = paper
        start = (2, 202) if kind == "line" else (20, 206)
        cv2.line(a, start, (114, 230), paper, 2)
    # Exposed stock has small brightness variations. Perfectly uniform
    # rectangles would be rejected earlier as possible frame artwork.
    a[::2][a[::2, :, 0] == 208] = (182, 161, 134)
    a = cv2.copyMakeBorder(a, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=(188, 194, 204))
    return Image.fromarray(np.repeat(np.repeat(a, scale, axis=0), scale, axis=1))


def _measure(image, dpi, exclude=()):
    _, outline, _, _ = condition.measure_boundary(image, dpi, "front", False)
    return ink_analysis.edges(np.asarray(image), outline, dpi, exclude)


@pytest.mark.parametrize(("kind", "level"), [
    ("empty", "texture"), ("texture", "texture"), ("minor", "minor"),
    ("moderate", "moderate"), ("broad", "severe"), ("distributed", "severe"),
])
def test_physical_scale_and_accumulated_wear(kind, level):
    a, b = [_measure(_card(kind, n), 300 * n)["left"]["wear"] for n in (1, 2)]
    assert a["level"] == b["level"] == level
    assert a["deep_mm"] == pytest.approx(b["deep_mm"], abs=.1)
    if kind == "distributed":
        assert a["deep_pct"] >= 7 and set(a["sites"]) == {"whitening"}
    if kind == "texture":
        assert a["sites"] == ["texture"] and a["deep_mm"] == 0


def test_print_and_missing_edges_cannot_establish_severity():
    card = _card("print")
    wear = _measure(card, 300)["left"]["wear"]
    assert wear["level"] == "unknown" and wear["reason"] == "print" and "deep_mm" not in wear
    assert _measure(card, 300, ("left",))["left"] == {"status": "cut"}


def test_crease_needs_continuation_from_the_actual_edge_in_all_four_directions():
    image = _card("line")
    for k, side in enumerate(("left", "bottom", "right", "top")):
        edge = _measure(image.rotate(90 * k, expand=True), 300)[side]
        line = edge["wear"]["line"]
        assert line["region"] == "interior" and line["inward_mm"] > 6
        x, y = line["start"]
        assert np.linalg.norm(np.subtract(edge["patches"][line["index"]]["focus"], (x, y))) < 10
        assert np.linalg.norm(np.subtract(line["end"], (x, y))) > 70
    assert "line" not in _measure(_card("rule"), 300)["left"]["wear"]


def test_brightness_repeats_include_boundary_failure_and_are_separate_from_grading(monkeypatch):
    image = _card("moderate")
    before = condition.assess(image)
    view = defects.inspect(image, 300, "front")
    assert json.dumps(view, allow_nan=False)
    edge = view["defects"]["ink"]["edges"]["left"]
    assert edge["wear"]["brightness"] == ["moderate", "moderate"]
    assert condition.assess(image) == before
    other = _measure(image, 300)
    monkeypatch.setattr(condition, "measure_boundary", lambda *args: ({}, None, None, None))
    ink_analysis.brightness_check(image, 300, False, other)
    assert other["left"]["wear"]["brightness"] == ["unknown", "unknown"]
    assert other["left"]["wear"]["level"] == "moderate"


def test_review_tiles_match_the_inspector_and_hide_unavailable_edges(tmp_path):
    from card_grading import black_border_review as review

    image = _card("line")
    rgb = np.asarray(image)
    _, outline, _, _ = condition.measure_boundary(image, 300, "front", False)
    result = _measure(image, 300, ("right",))
    row = dict(card_id="id01", dpi=300, player="</script><b>Example</b>")
    pair = dict(front_sha256="abc")
    records = [review._record(row, pair, key, value, outline, rgb) for key, value in result.items()]
    left = next(r for r in records if r["edge"] == "left")
    right = next(r for r in records if r["edge"] == "right")
    assert "tile" not in right and right["reason"] == "cut"
    assert left["trace"]["guide"][1][1] > left["trace"]["guide"][0][1]
    assert left["level"] == "moderate" and left["line"] == "interior"
    summary = review._write(tmp_path, records)
    assert summary["cards"] == 1 and summary["edges"]["unknown"] == 1
    text = (tmp_path / "review.html").read_text()
    assert "@@DATA@@" not in text and row["player"] not in text and left["trace"]["image"] in text
    assert "image" not in (tmp_path / "edges.csv").read_text()
    assert len((tmp_path / "review-first.csv").read_text().splitlines()) == 2
