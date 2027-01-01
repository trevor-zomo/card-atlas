"""Near-rim evidence never identifies missing material or implies clearance."""

from __future__ import annotations

from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageDraw

from card_grading import condition
from card_grading.edge_review import near_corners as inspect

MAT = (188, 196, 205)
PALE = (246, 238, 222)
DARK = (17, 14, 11)
CORNERS = ("top-left", "top-right", "bottom-right", "bottom-left")
SIDES = ("left", "top", "right", "bottom")


def card(dpi, stock=PALE):
    s = dpi // 300
    im = Image.new("RGB", (770 * s, 1070 * s), MAT)
    im.paste(stock, (10 * s, 10 * s, 760 * s, 1060 * s))
    return im


def cut(im, dpi, at, radius, colour=MAT, vertical=True):
    d = dpi / 25.4
    margin = 10 * (dpi // 300)
    cx, cy = margin, margin + round(at * d)
    if not vertical:
        cx, cy = cy, cx
    r = round(radius * d)
    ImageDraw.Draw(im).ellipse((cx - r, cy - r, cx + r - 1, cy + r - 1), fill=colour)


def screen(im, dpi, excluded=(), obscured=()):
    f = condition._measure_face(im, dpi, "front", None, "")
    outline = f.outline
    assert outline is not None
    wear, points = dict(outline.wear), dict(outline.points)
    for e in outline.edges.values():
        e["visible"].flags.writeable = False
        e["position"].flags.writeable = False
    result = inspect(f.pixels, dpi, outline, excluded, obscured)
    assert wear == outline.wear and points == outline.points
    return result


def alerts(result):
    return [
        (name, side, info)
        for name, edges in result.items()
        for side, flank in edges.items()
        for info in flank.get("findings", ())
    ]


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("stock", [PALE, DARK])
@pytest.mark.parametrize("turn", range(4))
def test_localizes_each_flank_without_mutating_the_fit(dpi, stock, turn):
    im = card(dpi, stock)
    cut(im, dpi, 1.23, 0.53)
    cut(im, dpi, 3.36, 0.65, vertical=False)
    out = screen(im.rotate(-90 * turn, expand=True), dpi)
    findings = alerts(out)
    assert len(findings) == 2
    for name, side, info in findings:
        assert name == CORNERS[turn]
        assert side in (SIDES[turn], SIDES[(turn + 1) % 4])
        assert info["kind"] == "backing_intrusion"
        assert set(info) == {"kind", "at_mm", "span_mm"}
        assert abs(info["at_mm"] - (1.23 if side == SIDES[turn] else 3.36)) < 0.1


@pytest.mark.parametrize("dpi", [300, 600])
def test_overlap_and_two_separate_recesses(dpi):
    im = card(dpi)
    # The first central strip sample is 8 percent down the raster.
    overlap = (im.height * 0.08 - 10 * (dpi // 300)) * 25.4 / dpi + 0.7
    for at in (1.29, 3.18, overlap):
        cut(im, dpi, at, 0.46)
    values = alerts(screen(im, dpi))
    assert [(n, s) for n, s, _ in values] == [("top-left", "left")] * 3
    assert [f["at_mm"] for _, _, f in values] == pytest.approx([1.29, 3.18, overlap], abs=0.1)


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize(
    "family", ["round", "bevel", "partial", "outside", "print", "black_rule", "shadow", "masked", "white"]
)
def test_no_shoulder_or_no_exterior_path(dpi, family):
    im = card(dpi)
    s = dpi // 300
    p = 10 * s
    d = ImageDraw.Draw(im)
    if family == "round":
        d.rectangle((p, p, p + 25 * s, p + 25 * s), fill=MAT)
        d.ellipse((p, p, p + 50 * s, p + 50 * s), fill=PALE)
    elif family == "bevel":
        d.polygon([(p, p), (p + 12 * s, p), (p, p + 26 * s)], fill=MAT)
    elif family == "outside":
        cut(im, dpi, 11.9, 0.52)
    elif family == "partial":
        cut(im, dpi, 0.72, 0.67)
    else:
        cut(im, dpi, 1.65, 0.59)
        if family in ("print", "black_rule"):
            d.line([(p, p + 8 * s), (p, p + 31 * s)], fill=PALE if family == "print" else (0, 0, 0), width=1)
        elif family == "shadow":
            d.line([(p - 1, p + 8 * s), (p - 1, p + 31 * s)], fill=(80, 82, 89), width=1)
        else:
            value = 255 if family == "white" else 0
            d.rectangle((0, p + 8 * s, p + 12 * s, p + 31 * s), fill=(value, value, value))
    assert not alerts(screen(im, dpi))


@pytest.mark.parametrize("stock", [PALE, DARK])
@pytest.mark.parametrize("tilt", [1.67, -2.4])
def test_jpeg_does_not_turn_nearly_matching_ink_into_a_gap(stock, tilt):
    im = card(300, stock)
    # Only print on the stock. A light JPEG fringe may resemble exposed backing.
    im.paste((174, 187, 204), (10, 30, 18, 45))
    image = im.rotate(-tilt, Image.Resampling.BICUBIC, expand=True, fillcolor=MAT)
    out = BytesIO()
    image.save(out, "JPEG", quality=92, subsampling=2)
    out.seek(0)
    with Image.open(out) as encoded:
        assert not alerts(screen(encoded, 300))


def test_matching_ink_and_missing_paper_are_not_identifiable():
    gap = card(600)
    cut(gap, 600, 1.23, 0.52)
    ink = card(600)
    ink.paste(gap.crop((20, 20, 60, 90)), (20, 20))
    assert ink.tobytes() == gap.tobytes()
    assert alerts(screen(ink, 600)) == alerts(screen(gap, 600))
    assert len(alerts(screen(ink, 600))) == 1


def test_reject_unsupported_source_exclusions_and_obscured_tips():
    im = card(300)
    cut(im, 300, 1.23, 0.52)
    f = condition._measure_face(im, 300, "front", None, "")
    assert alerts(inspect(f.pixels, 300, f.outline))
    for dpi in (None, 0, float("nan"), 600, 304):
        assert inspect(f.pixels, dpi, f.outline)["top-left"]["left"] == {"unseen": "scale_or_format"}
    for pixels in (f.pixels[:, :, 0], f.pixels.astype(np.float32)):
        assert inspect(pixels, 300, f.outline)["top-left"]["left"] == {"unseen": "scale_or_format"}
    assert inspect(f.pixels[:-1], 300, f.outline)["top-left"]["left"] == {"unseen": "wrong_grid"}
    assert inspect(f.pixels, 300, None)["top-left"]["left"] == {"unseen": "no_outline"}
    for excluded in [("left",), ("top",), ("bottom", "left")]:
        x = inspect(f.pixels, 300, f.outline, excluded)
        assert x["top-left"]["left"] == {"unseen": "excluded"}
        assert not alerts(x)
    x = inspect(f.pixels, 300, f.outline, obscured={"top-left": "masked_apex"})
    assert x["top-left"]["left"] == {"unseen": "obscured"}
    assert not alerts(x)
    del f.outline.wear["top-left"]
    assert inspect(f.pixels, 300, f.outline)["top-left"]["left"] == {"unseen": "no_tip"}
