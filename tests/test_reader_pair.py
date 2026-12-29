"""The local reader must not trust a second rendition of one numbered face."""

from io import BytesIO

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageOps

from card_grading.reader_pair import repeated_face


def _back(seed):
    image = np.full((672, 480), 230, np.uint8)
    cv2.rectangle(image, (18, 18), (462, 654), 69, 12)
    cv2.rectangle(image, (40, 40), (440, 118), 38, -1)
    cv2.putText(image, "NO. 86   SEASON RECORD", (52, 86), cv2.FONT_HERSHEY_SIMPLEX, .84, 240, 2)
    numbers = np.random.default_rng(seed)
    for y in range(145, 630, 30):
        cv2.line(image, (45, y), (435, y), 69, 2)
        text = "  ".join(str(n) for n in numbers.integers(100, 1000, 6))
        cv2.putText(image, text, (52, y + 23), cv2.FONT_HERSHEY_SIMPLEX, .64, 15, 2)
    return Image.fromarray(image)


@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_reader_holds_reencoded_rotated_and_cropped_repeats(turn):
    first = _back(3)
    original = first.tobytes()
    other = first.crop((19, 16, 458, 650)).resize((329, 474)).rotate(turn, expand=True)
    data = BytesIO()
    other.save(data, format="JPEG", quality=78)
    with Image.open(BytesIO(data.getvalue())) as second:
        assert repeated_face(first, second) and repeated_face(second, first)
    assert first.tobytes() == original


def test_reader_distinguishes_a_repeated_picture_from_a_printed_layout():
    first = _back(7)
    assert repeated_face(first, ImageOps.mirror(first))
    assert not repeated_face(first, _back(8))


@pytest.mark.parametrize("tone", [0, 12, 240])
def test_plain_or_dark_faces_do_not_establish_a_repeat(tone):
    a = Image.new("L", (450, 630), tone)
    b = Image.new("L", (450, 630), tone + 1)
    assert not repeated_face(a, b)
    for image in (a, b):
        ImageDraw.Draw(image).rectangle((35, 50, 415, 580), outline=120, width=18)
    ImageDraw.Draw(a).rectangle((90, 125, 250, 500), fill=tone + 12)
    ImageDraw.Draw(b).ellipse((110, 145, 410, 450), fill=tone + 12)
    assert not repeated_face(a, b)


def test_reader_abstains_without_reliable_registration(monkeypatch):
    def no_fit(*args, **kwargs):
        raise cv2.error("No reliable alignment.")

    first = _back(1)
    assert not repeated_face(first, Image.new("L", (1, 256)))
    monkeypatch.setattr(cv2, "findTransformECC", no_fit)
    assert not repeated_face(first, first.copy())
