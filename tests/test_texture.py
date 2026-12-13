"""Independent checks for the surface inspector and software perturbation study."""

import json

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import texture
from card_grading import texture_review as review


def plain():
    return np.full((450, 380, 3), 120, np.uint8)


@pytest.mark.parametrize("kind", review.KINDS)
@pytest.mark.parametrize("scale", [1, 2])
def test_patch_recovers_physical_coordinates_at_different_resolutions(kind, scale):
    rgb = review._plant(plain(), 113, 157, kind)
    image = Image.fromarray(rgb).resize((380 * scale, 450 * scale), Image.Resampling.NEAREST)
    before = image.tobytes()
    result = texture.inspect(image, None, 300 * scale, {}, {})
    spot, = result["spots"]
    assert spot["kind"] == kind and spot["assessment"] == "uncertain"
    assert spot["focus"] == pytest.approx([113 * scale, 157 * scale], abs=6 * scale)
    assert spot["span_mm"] == pytest.approx(6.1, abs=.02)
    assert image.tobytes() == before
    review._stability(rgb, [spot])
    assert spot["stable"] and json.dumps(result, allow_nan=False)
    assert "grade" not in result and "ceiling" not in result


def test_conservative_coverage_flat_paper_rule_and_print_ring():
    g = plain()
    assert not texture.spots(g)
    cv2.line(g, (0, 153), (379, 153), (210, 210, 210), 3)
    assert not texture.spots(g)
    y, x = np.ogrid[-225:225, -190:190]
    g[(np.hypot(x, y) >= 4) & (np.hypot(x, y) <= 6)] = [232, 227, 214]
    img = Image.fromarray(g)
    ring, = texture.inspect(img, None, 300, {}, {})["spots"]
    assert ring["kind"] == "ring" and ring["assessment"] == "print_check"
    assert texture.inspect(img, None, 150, {}, {})["status"] == "low_resolution"
    assert texture.inspect(img, None, 1200, {}, {})["status"] == "low_resolution"


def test_separate_rotated_copies_and_repetition_veto():
    rng = np.random.default_rng(21)
    base = cv2.resize(rng.integers(30, 180, (70, 62, 3), dtype=np.uint8), (650, 760))
    base[210:350, 210:350] = (120, 120, 120)
    g = review._plant(base, 281, 271, "color")
    original = Image.fromarray(g)
    other = Image.fromarray(np.rot90(base))
    repeated = Image.fromarray(np.rot90(g + 1, 2))

    def cue(refs):
        report = texture.inspect(original, None, 300, {}, {}, refs)
        return next(m for m in report["spots"] if np.linalg.norm(np.subtract(m["focus"], [281, 271])) < 8)

    assert cue([("same", original)])["comparison"] == "single"
    assert cue([("different", other)])["assessment"] == "different"
    m = cue([("different", other), ("repeat", repeated)])
    assert m["copy_id"] == "repeat" and m["assessment"] == "repeated"
    assert m["comparisons"] == {"different": "different", "repeat": "repeated"}


def test_opposite_side_has_to_be_measurable_and_independently_registered():
    corners = {"tl": {"point": [0, 0]}, "tr": {"point": [379, 0]}}
    face = {"matrix": [1, 0, 0, 0, 1, 0], "corners": corners}
    option = {"matrix": [-1, 0, 0, 1], "pairs": {"tl": {"back": "tr"}, "tr": {"back": "tl"}}}
    pair = dict(status="edges", suggested="horizontal", faces=dict(front=face, back=face),
                options={"horizontal": option})
    g = review._plant(plain(), 113, 157, "pressure")

    def cue(rgb, status):
        return texture.inspect(Image.fromarray(g), Image.fromarray(rgb), 300, pair | {"status": status},
                               {})["spots"][0]

    assert cue(np.fliplr(g), "edges")["assessment"] == "both"
    for status in ("conflict", "load", "ambiguous"):
        mark = cue(np.fliplr(g), status)
        assert "back" not in mark and mark["reverse"] is None
    assert cue(plain(), "edges")["reverse"] is False
    busy = plain()
    busy[:, ::10] = 250
    assert cue(busy, "feed")["reverse"] is None


def test_line_support_excludes_trace_and_requires_matched_paper():
    g = np.full((270, 300), 75, np.uint8)
    path = np.array([[40, 100], [190, 100]])
    g[98:103, 40:191] = 230
    assert texture.beside_line(g, path)["flecks"] == 0
    assert texture.beside_line(g, path + [0, 400]) is None
    for x in range(50, 190, 10):
        g[106:109, x:x+3] = 185
    check = texture.beside_line(g, path)
    assert check["elevated"] and check["density_pct"] > check["control_pct"]
    g[118:121] = g[106:109]
    assert not texture.beside_line(g, path)["elevated"]


def test_synthetic_controls_are_repeatable_and_do_not_touch_the_original():
    rgb = plain()
    first = review._controls(rgb, "0" * 64)
    assert first == review._controls(rgb, "0" * 64)
    assert len(first) == 10 and all(not r["detected"] for r in first if r["pattern"] == "unchanged")
    assert np.array_equal(rgb, plain())
    assert not review._controls(rgb, "f" * 64)


def test_report_preserves_multiple_observations_and_excludes_artwork_from_adjacent_wear(tmp_path):
    import csv

    front = Image.fromarray(review._plant(plain(), 113, 157, "pressure"))
    near = dict(elevated=True, density_pct=8, control_pct=1)
    trace = dict(kind="corner", assessment="fold_check", comparison="different", length_mm=6,
                 path=[[20, 110], [100, 35]], span_mm=10, front="example")
    lines = [trace, trace | {"assessment": "artwork", "comparison": "repeated"}]
    data = texture.inspect(front, None, 300, {}, {})
    review._stability(np.asarray(front), data["spots"])
    data.update(controls=[], traces=lines, ceiling=7, source="conflict", orientation=None, lines=[near, near])
    pair = dict(card_id="example", dpi="300", year="1975", brand="Topps", number="217", scan_ceiling="7",
                front_sha256="a" * 64, back_sha256="b" * 64)
    summary = review._write(tmp_path, [(pair | {"player": "=player</script>"}, pair)], [data])
    assert summary["first"] == summary["spots"] == summary["line_texture"] == 1
    assert summary["repeated_lines_with_texture"] == 1 and not summary["scan_ceiling_differences"]
    assert "=player</script>" not in (tmp_path / "review.html").read_text()
    with (tmp_path / "review-first.csv").open(encoding="utf-8-sig") as f:
        top, = list(csv.DictReader(f))
    assert top["line"] == "1" and not top["site"] and top["player"].startswith("'=")
    with pytest.raises(ValueError, match="empty"):
        review.run(tmp_path, tmp_path / "no-sample", tmp_path)
