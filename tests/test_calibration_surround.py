"""Native surround diagnostics must leave the original images and grading criteria alone."""

import io
import json
import math

import cv2
import numpy as np
import pytest
from PIL import Image

from card_grading import calibration, capture, scans
from test_calibration import page

BACKING = np.array([190, 195, 200])
SESSION, RUN = "7" * 32, "8" * 32


def texture(height, width):
    variation = np.random.default_rng(13).integers(-8, 9, (height, width, 1))
    return (variation + BACKING).astype(np.uint8)


@pytest.mark.parametrize("dpi, target", [(300, 119), (600, 237)])
def test_surround_uses_the_tighter_of_tip_and_raw_gap_and_preserves_unknowns(dpi, target):
    image = texture(2 * target + 117, 2 * target + 100)
    x, y = image.shape[1] - 1 - target, image.shape[0] - 1 - target
    corners = np.float32([[target, target - .1], [x, target + 1], [x, y], [target, y]])
    readings = {"leading": {"tight_px": target + 1}, "trailing": {"tight_px": target},
                "left": None, "right": {"tight_px": target - 1}}
    info = calibration._surround(image, corners, dpi, BACKING, readings)
    assert info["target_mm"] == 10 and info["target_px"] == target
    assert info["available_px"] == dict(leading=target - 1, trailing=target, left=None, right=target - 1)
    assert info["edges"] == dict(leading="short", trailing="textured", left="unknown", right="short")
    corners[0, 1] = -1
    assert calibration._surround(image, corners, dpi, BACKING, readings)["available_px"]["leading"] == 0


def test_backing_needs_a_full_uninterrupted_strip_and_texture_through_the_join():
    band = texture(130, 85)

    def valid(image):
        return calibration._textured_strip(image, BACKING, 119, 300)

    assert valid(band) and valid(band[:119]) and not valid(band[:118])
    # A shadow may use only the surplus room nearest the card.
    shadow = band.copy()
    shadow[119, 40] = 130
    assert valid(shadow)
    shadow[118, 40] = 130
    assert not valid(shadow)
    for value in (0, 255):
        saturated = band.copy()
        saturated[-1, 10] = value
        assert not valid(saturated)
    flat = band.copy()
    flat[-6:, 40:46] = BACKING
    assert not valid(flat)
    copied = band.copy()
    copied[-1] = band[0]
    assert not valid(copied)


def test_real_pixels_only_in_both_source_views_and_corner_boxes(tmp_path):
    folder = tmp_path / "calibration" / SESSION / RUN
    folder.mkdir(parents=True)
    first = page(folder / "page_0001.tif", gap=12, angle=1.5)
    page(folder / "page_0002.tif", gap=14, seed=12)
    faces = calibration.analyse_pair(folder, 300)
    assert faces[1]["status"] == "clear" and faces[1]["corners"] == 4
    assert faces[1]["surround"]["edges"]["leading"] == "short"
    assert faces[1]["surround"]["edges"]["left"] == "unknown"  # Flat synthetic surround.
    assert faces[0]["surround"]["edges"]["trailing"] == "short"  # White filler never adds backing.
    # Replay an older report with no surround metadata and one unavailable margin.
    expected = faces[0].pop("corner_views"), faces[0].pop("surround")
    faces[1]["tight_mm"]["trailing"] = None
    (folder / "report.json").write_text(json.dumps(dict(session=SESSION, id=RUN, pages=faces, dpi=300)))
    before = {p: p.read_bytes() for p in folder.iterdir()}
    review = calibration.review_edges(tmp_path, SESSION, RUN)
    one, two = review["pages"]
    assert (one["corner_views"], one["surround"]) == expected
    assert two["surround"]["edges"]["trailing"] == "unknown"
    assert two["surround"]["available_px"]["trailing"] is None
    assert two["status"] == faces[1]["status"] and two["corners"] == faces[1]["corners"]
    with Image.open(first) as original:
        analysis = capture.PageAnalysis(original)
        pixels = analysis.pixels
        stop = np.flatnonzero(~analysis.backing.padding_rows)[-1] + 1
        corners = scans.ordered_corners(analysis.feeder_rectangles[0])
    x, y, width, height = cv2.boundingRect(corners)
    boxes = one["corner_views"]
    assert boxes["size"] == 142 and set(boxes["origins"]) == {"tl", "tr", "br", "bl"}
    assert stop < len(pixels)
    for expanded, margin in ((False, round(2 * 300 / 25.4)), (True, math.ceil(10 * 300 / 25.4))):
        encoded = calibration.source_view(tmp_path, SESSION, RUN, 1, surround=expanded)
        with Image.open(io.BytesIO(encoded)) as view:
            left, top = max(0, x - margin), max(0, y - margin)
            expected = pixels[top:min(stop, y + height + margin), left:x + width + margin]
            assert np.array_equal(view, expected)
            if not expanded:
                assert view.size == (boxes["width"], boxes["height"])
                for name, (cx, cy) in zip(("tl", "tr", "br", "bl"), corners, strict=True):
                    u, v = boxes["origins"][name]
                    assert 0 <= u <= cx - left < u + boxes["size"] <= view.width
                    assert 0 <= v <= cy - top < v + boxes["size"] <= view.height
    assert before == {p: p.read_bytes() for p in folder.iterdir()}
