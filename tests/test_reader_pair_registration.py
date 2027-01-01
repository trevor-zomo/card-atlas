"""Registered small print can repeat across two different scans of one card design."""

from io import BytesIO

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

from card_grading import reader_pair
from test_reader_pair import _back


def _jpeg(image):
    stream = BytesIO()
    image.save(stream, format="JPEG", quality=80)
    with Image.open(stream) as stored:
        return stored.convert("RGB")


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_repeated_print_survives_skew_and_reencoding(turn):
    front = _back(3)
    w, h = front.size
    corners = (0, 0, .012 * w, h, w, h, .95 * w, .025 * h)
    other = front.transform(front.size, Image.Transform.QUAD, corners, Image.Resampling.BILINEAR)
    back = _jpeg(other).rotate(turn, expand=True)
    assert reader_pair.repeated_face(front, back)
    assert reader_pair.repeated_face(back, front)


def test_changed_outer_border_does_not_disguise_repeated_print():
    front = _back(3)
    other = front.copy()
    ImageDraw.Draw(other).rectangle((10, 5, 470, 62), fill=227)
    back = _jpeg(other)
    assert reader_pair.repeated_face(front, back)
    assert reader_pair.repeated_face(back, front)


def test_soft_shared_layout_with_different_stats_stays_distinct():
    a, b = (_back(i).filter(ImageFilter.GaussianBlur(1.2)) for i in (2, 3))
    assert not reader_pair.repeated_face(a, b)
    assert not reader_pair.repeated_face(b, a)


@pytest.mark.parametrize("scale", [.6, 1.7])
def test_perspective_fit_needs_half_of_both_interiors(monkeypatch, scale):
    image = reader_pair._grey(_back(3))

    def partial_overlap(*args):
        return 1., np.diag([scale, scale, 1.])

    monkeypatch.setattr(cv2, "findTransformECC", partial_overlap)
    monkeypatch.setattr(cv2, "computeECC", lambda *args: pytest.fail("Too little overlap"))
    assert not reader_pair._print_match(image, image, np.eye(2, 3))
