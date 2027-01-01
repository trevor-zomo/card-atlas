"""A thin rule near the printed number can alias differently on a slightly rotated scan."""

import random

import cv2
import numpy as np
import pytest
from PIL import Image, ImageEnhance

from card_grading import rescan_print
from test_asymmetric_crossed import _jpeg_roundtrip


def _table(number):
    rng = random.Random(31231)
    paper, ink = (231, 218, 183), (30, 35, 47)
    face = np.full((1050, 750, 3), paper, np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    cv2.rectangle(face, (31, 41), (714, 1015), ink, 3)
    cv2.rectangle(face, (58, 60), (681, 153), ink, -1)
    cv2.putText(face, "STANDINGS", (120, 130), font, 1.72, paper, 2)
    cv2.putText(face, "No.     W       L       T       Yr", (76, 202), font, .96, ink, 2)
    for row in range(12):
        if row in (1, 4, 7, 11):
            cv2.line(face, (65, 234 + row * 57), (678, 234 + row * 57), ink, 1)
        for column in range(5):
            field = str(rng.randrange(100, 1000))
            if row == 7 and column == 3:
                field = number
            cv2.putText(face, field, (77 + column * 125, 276 + row * 57), font, 1.5, ink, 3, cv2.LINE_AA)
    return Image.fromarray(face)


def _oblique(face):
    dimmer = ImageEnhance.Brightness(face).enhance(.94)
    return _jpeg_roundtrip(dimmer.rotate(1.25, resample=Image.Resampling.BICUBIC, fillcolor=(21, 22, 22)), 93)


def test_an_aligned_rule_does_not_hide_a_verified_number_change():
    source = _table("674")
    for changed in (False, True):
        other = _oblique(_table("031") if changed else source)
        for left, right in ((source, other), (other, source)):
            assert rescan_print.conflicting_print(left, right) is changed


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("axis", ["row", "column"])
@pytest.mark.parametrize("cause", ["both", "one", "short", "broad", "moved", "reverse", "faint", "two"])
def test_register_the_same_thin_line_on_both_faces_or_abstain(reverse, axis, cause):
    a = np.zeros((50, 64), np.float32)
    b = a.copy()
    a[:, 15] = -2
    b[:, 15] = -1.2
    weak = np.abs(a - b) > .7
    if cause == "one":
        b[:] = 0
    if cause == "short":
        b[:25] = 0
        weak[:25] = False
    if cause == "broad":
        weak[:, 15:18] = True
    if cause == "moved":
        b = np.roll(b, 1, axis=1)
    if cause == "reverse":
        b *= -1
    if cause == "faint":
        b *= .25
    if cause == "two":
        weak[10:20, 29] = True
    if reverse:
        a, b = -b, -a
    if axis == "row":
        a, b, weak = a.T, b.T, weak.T
    assert rescan_print._shared_rule(a, b, weak, 2., 17) is (cause == "both")
