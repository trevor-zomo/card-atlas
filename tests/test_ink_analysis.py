"""Independent controls for the ungraded inspection of printed card fronts."""

import base64
import hashlib
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import app_card_ops, condition, defects, ink_analysis, surface


def border(*, dark=False, chip=False, smooth=False, margin=12):
    ink = (8, 9, 5) if dark else (165, 20, 70)
    card = np.full((740, 550, 3), ink, dtype=np.uint8)
    if not dark:
        card[350:] = (42, 140, 185)
    card[50:-50, 50:-50] = (153, 93, 34)
    # A white rule and an isolated warm spot inside the print.
    card[250:335, 10:17] = (255, 255, 248)
    card[385:392, 6:12] = (224, 206, 189)
    if chip:
        cv2.fillPoly(card, [np.array([[0, 100], [4, 103], [7, 108], [3, 114], [0, 114]])], (210, 190, 160))
    if smooth:
        card[:, :4] = [(175, 165, 150), (162, 149, 136), (141, 125, 112), (106, 100, 92)]
    image = cv2.copyMakeBorder(card, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=(188, 194, 204))
    return Image.fromarray(image)


@pytest.mark.parametrize("dark", [False, True])
def test_local_chip_measured_in_physical_units_and_separate_from_grade(dark):
    im = border(dark=dark, chip=True)
    before = condition.assess(im, dpi=300)
    report = defects.inspect(im, 300, "front")["defects"]
    assert report["border_kind"] == ("dark" if dark else "colour")
    ink = report["ink"]
    assert json.dumps(ink, allow_nan=False)
    edge = ink["edges"]["left"]
    spot, = edge["patches"]
    assert spot["kind"] == "chip" and edge["confidence"] == "high"
    assert spot["length_mm"] == pytest.approx(15 * 25.4 / 300, abs=.09)
    assert spot["depth_mm"] == pytest.approx(8 * 25.4 / 300, abs=.09)
    assert 0 < spot["excess_mm"] < spot["depth_mm"]
    assert edge["window_mm"] == edge["length_mm"] == spot["length_mm"]
    assert all(110 <= y <= 128 for _, y, _ in spot["runs"])
    assert condition.assess(im, dpi=300) == before
    assert "ink" not in defects.inspect(im, 300, "back")["defects"]
    assert "ink" not in defects.inspect(im, 150, "front")["defects"]


@pytest.mark.parametrize("dark", [True, False])
@pytest.mark.parametrize("smooth", [True, False])
def test_continuous_transition_and_print_are_not_chips(dark, smooth):
    j = defects.inspect(border(dark=dark, smooth=smooth), 300, "front")["defects"]["ink"]
    assert j["edges"]["left"]["status"] == "measured"
    assert not any(t.get("patches") for t in j["edges"].values())


def test_edge_orientation_coverage_and_ambiguous_feed_are_independent():
    for turn, edge in enumerate(("left", "bottom", "right", "top")):
        image = border(dark=True, chip=True).rotate(90 * turn, expand=True)
        report = defects.inspect(image, 300, "front")["defects"]
        assert report["ink"]["edges"][edge]["patches"][0]["length_mm"] == 1.19
    image = border(dark=True, chip=True)
    rgb = np.asarray(image)
    _, outline, _, _ = condition.measure_boundary(image, 300, "front", False)
    outline.edges["left"]["visible"][120:] = False
    checks = ink_analysis.edges(rgb, outline, 300, ("right", "bottom"))
    assert checks["left"]["status"] == "weak" and "length_mm" not in checks["left"]
    assert checks["bottom"] == checks["right"] == {"status": "cut"}
    assert not checks["top"]["length_mm"]
    # Large exterior margins must not move a physical corner into the strip.
    wide = Image.new("RGB", (image.width, image.height + 22), (188, 194, 204))
    wide.paste(border(dark=True), (0, 22))
    wide.paste((201, 182, 149), (12, 36, 22, 50))
    assert not defects.inspect(wide, 300, "front")["defects"]["ink"]["edges"]["left"].get("patches")


def test_narrow_print_margin_uses_more_conservative_direction(monkeypatch):
    image = border(dark=True, chip=True)
    _, outline, _, _ = condition.measure_boundary(image, 300, "front", False)
    outline.centring = SimpleNamespace(left=10, right=40, top=40, bottom=40)
    reverse = SimpleNamespace(left=40, right=9, top=40, bottom=40)
    monkeypatch.setattr(ink_analysis.centering, "measure_aligned", lambda image, start: reverse)
    assert ink_analysis.edges(np.asarray(image), outline, 300, ())["left"] == {"status": "narrow"}


def art(*, line=False, seed=0, ring=False):
    rng = np.random.default_rng(seed)
    image = cv2.resize(rng.integers(28, 177, (25, 28), dtype=np.uint8), (640, 740))
    for x, y in rng.integers(30, 580, (80, 2)):
        cv2.rectangle(image, (x, y), (x + 8, y + 8), 80, -1)
    if line:
        cv2.line(image, (108, 307), (410, 310), 232, 1)
    if ring:
        image[50:195, 70:190] = 48
        cv2.circle(image, (120, 120), 4, 200, 2)
    return Image.fromarray(image)


def test_line_across_tones_needs_a_genuinely_different_copy_for_a_scratch_cue():
    image = art(line=True)
    rgb = np.asarray(image.convert("RGB"))
    same = Image.fromarray(np.array(image) + 1).transpose(Image.Transpose.ROTATE_90)
    alternate = art().transpose(Image.Transpose.ROTATE_180)
    single = surface.inspect(rgb, 300, [("exact", image), ("wrong", art(seed=19))])
    assert not single["references"] and len(single["findings"]) == 1
    cue, = single["findings"]
    assert cue["assessment"] == "unresolved" and cue["length_mm"] == pytest.approx(25.57, abs=.2)
    differs = surface.inspect(rgb, 300, [("other", alternate)])
    assert differs["references"] == ["other"] and differs["findings"][0]["assessment"] == "possible_scratch"
    result = surface.inspect(rgb, 300, [("other", alternate), ("match", same)])
    repeated, = result["findings"]
    assert repeated["assessment"] == "artwork" and repeated["reference"] == "match"
    assert len(repeated["thumbnails"]) == 2
    for data in repeated["thumbnails"]:
        assert base64.b64decode(data).startswith(b"\x89PNG")
    assert json.dumps(result, allow_nan=False)


def test_uniform_rule_and_print_ring_have_different_evidence():
    rule = np.full((500, 550, 3), 42, dtype=np.uint8)
    rule[150:152, 120:380] = 245
    assert not surface.inspect(rule, 300)["findings"]
    ring = np.asarray(art(ring=True).convert("RGB"))
    mark, = surface.inspect(ring, 300)["findings"]
    assert mark["assessment"] == "print_ring" and mark["kind"] == "ring"
    assert surface.inspect(ring[:50], 300)["status"] == "small"


def test_reference_images_require_direct_copy_decision_and_current_pair(tmp_path):
    class Reader(app_card_ops.CardOpsMixin):
        library = tmp_path

    (tmp_path / "images").mkdir()
    path = tmp_path / "images" / "copy.png"
    art().save(path)
    original = dict(card_id="box01-0001", status="ok", sides="checked", brand="TOPPS", card_number="42")
    peer = original | dict(card_id="box01-0002", same_as=original["card_id"], front_file="images/copy.png")

    def refs(**options):
        return list(Reader()._printed_copies([original, peer | options], original, "hash"))

    for sides in ("checked", "by hand"):
        assert refs(duplicate="copy", sides=sides)[0][0] == peer["card_id"]
    for changes in ({"duplicate": "rescan"}, {"card_number": "51"}, {"status": "review"}, {"sides": ""},
                    {"front_file": "images/../unavailable.png"}):
        assert not refs(**({"duplicate": "copy"} | changes))
    assert not refs()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert not list(Reader()._printed_copies([original, peer | {"duplicate": "copy"}], original, digest))
