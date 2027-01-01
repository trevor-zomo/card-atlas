"""A contradiction on a supported scanline can only flag a site for review."""

from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import boundary, condition, edge_review

BED = (187, 193, 201)
LIGHT = (248, 242, 228)
BROWN = (142, 122, 106)
COOL = (182, 192, 202)


def stock(dpi, paper):
    s = dpi // 300
    image = Image.new("RGB", (778 * s, 1078 * s), BED)
    if paper == BROWN:
        # A gradual grey-to-brown transition without a sharp scanner edge.
        for i in range(1, 8 * s + 1):
            x = 10 * s + i
            colour = tuple(round(a + (b - a) * i / (8 * s)) for a, b in zip(BED, BROWN, strict=True))
            image.paste(colour, (x, x, image.width - x, image.height - x))
    else:
        image.paste(paper, (14 * s, 14 * s, 764 * s, 1064 * s))
    return image


@pytest.mark.parametrize("dpi", (300, 600))
@pytest.mark.parametrize("paper", (LIGHT, BROWN))
@pytest.mark.parametrize(
    "start, fill, kind",
    [
        (0, COOL, "backing_intrusion"),
        (0, (152, 162, 172), "backing_intrusion"),
        (5, (52, 52, 52), "obscured"),
        (5, (0, 0, 0), "obscured"),
    ],
)
def test_local_recess_or_mask(dpi, paper, start, fill, kind):
    s = dpi // 300
    image = stock(dpi, paper)
    if paper == BROWN:
        assert not boundary._backed_edges(np.asarray(image))
    image.paste(fill, (start * s, 350 * s, 32 * s, 402 * s))
    buf = BytesIO()
    image.save(buf, "JPEG", quality=95)
    with Image.open(buf) as compressed:
        for turn, edge in enumerate(("left", "top", "right", "bottom")):
            pixels = np.asarray(compressed.rotate(-90 * turn, expand=True))
            result = edge_review.inspect(pixels, dpi)
            assert [name for name, v in result.items() if v.get("findings")] == [edge]
            (finding,) = result[edge]["findings"]
            assert finding["kind"] == kind
            assert abs(finding["at_pct"] - (35 if turn in (0, 3) else 65)) <= 1
            assert edge_review.inspect(pixels, dpi, (edge,))[edge] == {"unseen": "excluded"}


@pytest.mark.parametrize("paper", (LIGHT, BROWN))
def test_local_backing_must_continue_through_the_cut(paper):
    image = stock(300, paper)
    for start, fill in [(0, COOL), (5, (0, 0, 0))]:
        for line in [(205, 205, 205), (140, 107, 62)]:
            copy = image.copy()
            copy.paste(fill, (start, 350, 32, 402))
            copy.paste(line, (14, 350, 15, 402))
            assert not edge_review.inspect(np.asarray(copy), 300)["left"].get("findings")

    image.paste(COOL, (0, 350, 32, 402))
    face = condition._measure_face(image, 300, "back", None, "")
    before = dict(face.outline.wear)
    edges, tips, _ = edge_review._readings(face.pixels, 300, (), {"top"}, outline=face.outline)
    assert edges["left"] == {"unseen": "unsupported"} and not tips
    assert face.outline.wear == before
    if paper == BROWN:
        # A partial fit cannot authorize the fallback. It also never authorizes a tip.
        assert edge_review.inspect(face.pixels[24:], 300)["left"] == {"unseen": "no_fit"}
        edges, tips, flanks = edge_review._readings(face.pixels, 300, (), {"left", "top-left"}, outline=face.outline)
        assert edges["left"]["findings"] and not tips
        assert flanks["top-left"]["left"] == {"unseen": "no_fit"}


def test_printed_ink_and_external_shadows_are_not_opaque_crossings():
    for colour in (LIGHT, (12, 12, 12), (48, 48, 48)):
        for start, end in ((5, 14), (14, 32), (17, 32)):
            image = stock(300, colour)
            shade = min(colour[0] + 5, 50)
            image.paste((shade,) * 3, (start, 350, end, 402))
            assert not edge_review.inspect(np.asarray(image), 300)["left"].get("findings")


def test_an_interrupted_side_preserves_a_worn_corner_reading():
    image = stock(300, LIGHT)
    ImageDraw.Draw(image).polygon([(14, 14), (35, 14), (14, 29)], fill=BED)
    image.paste(COOL, (0, 350, 32, 402))
    face = condition._measure_face(image, 300, "front", None, "")
    before = dict(face.outline.wear)
    assert len(before) == 4 and before["top-left"] > 0.45
    sites = set(condition.CORNERS).union(edge_review.EDGES)
    edges, tips, _ = edge_review._readings(face.pixels, 300, (), sites, outline=face.outline)
    assert edges["left"]["findings"] and not tips
    assert face.outline.wear == before
