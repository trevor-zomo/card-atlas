"""Reduce one fully decoded JPEG at a time without changing the repeated-face decision."""

from io import BytesIO
from struct import pack

import pytest
from PIL import Image, JpegImagePlugin

from card_grading import local_reader, reader_pair
from card_grading.app_settings import ApiError
from test_reader_pair import _back


def encode(image, fmt="JPEG"):
    out = BytesIO()
    image.save(out, fmt, quality=88)
    return out.getvalue()


def test_release_first_face_before_loading_second_with_exact_detector_pixels(monkeypatch):
    faces = [encode(_back(4).convert(mode)) for mode in ("RGB", "CMYK")]
    expected = []
    for blob in faces:
        with Image.open(BytesIO(blob)) as image:
            expected.append(reader_pair._grey(image))

    loaded = []
    original = JpegImagePlugin.JpegImageFile.load

    def load(image):
        if image.fp is not None and not any(previous is image for previous in loaded):
            if loaded:
                with pytest.raises(ValueError):
                    loaded[0].getpixel((0, 0))
            loaded.append(image)
        return original(image)

    observed = []

    def compare(*images):
        observed.extend(reader_pair._grey(image) for image in images)
        return False

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", load)
    monkeypatch.setattr(reader_pair, "repeated_face", compare)
    assert not local_reader._repeated(*faces)
    assert len(loaded) == len(observed) == 2
    for before, after in zip(expected, observed, strict=True):
        assert before.shape == after.shape and before.tobytes() == after.tobytes()


@pytest.mark.parametrize("side", ["first", "second", "both"])
@pytest.mark.parametrize("problem", ["format", "oversized", "truncated"])
def test_both_images_require_a_complete_bounded_jpeg(side, problem):
    image = _back(2)
    good = encode(image)
    error = ApiError
    if problem == "format":
        bad = encode(image, "PNG")
    elif problem == "oversized":
        start = good.index(b"\xff\xc0") + 5
        bad = good[:start] + pack(">HH", 4001, 8000) + good[start + 4:]
    else:
        bad = good[:-300]
        error = OSError
    with pytest.raises(error):
        local_reader._repeated(good if side == "second" else bad, good if side == "first" else bad)


@pytest.mark.parametrize("size", [(1, 16384), (16384, 1)])
def test_very_thin_jpeg_keeps_the_exact_byte_check(size):
    first, second = (encode(Image.new("L", size, shade)) for shade in (5, 70))
    assert local_reader._repeated(first, first)
    assert not local_reader._repeated(first, second)


def test_local_png_review_does_not_enable_sending_png_to_the_helper():
    first, second = _back(2), _back(3)
    a, b = encode(first, "PNG"), encode(second, "PNG")
    assert local_reader._repeated(a, a, saved=True)
    assert local_reader._repeated(a, encode(first), saved=True)
    assert not local_reader._repeated(a, b, saved=True)
    with pytest.raises(ApiError):
        local_reader._repeated(a, b)
    animation = BytesIO()
    first.save(animation, "PNG", save_all=True, append_images=[second])
    with pytest.raises(ApiError):
        local_reader._repeated(a, animation.getvalue(), saved=True)
