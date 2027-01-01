"""Find the outside of one already isolated card on a scanner bed.

Measurements need the original pixels *outside* the edge to tell a worn corner
from a missing scan. Imports keep a guard of actual backing when straightening.
All distances are measured inward from the corresponding image edge.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import atan, cos, degrees, sin

import numpy as np
from PIL import Image, ImageChops

from card_grading import rgb

# Search only the outer strip. A picture frame farther in is never a crop candidate.
MAX_INSET = 0.05
MIN_SIDE = 128
SAMPLES = 160


@dataclass(frozen=True)
class Edge:
    """Distances from the image boundary at the two ends of a fitted side."""

    start: float
    end: float

    def at(self, fraction: float) -> float:
        return self.start + (self.end - self.start) * fraction


def _strips(rgb: np.ndarray, depth: int) -> list[np.ndarray]:
    """Samples running inward from left, top, right and bottom, skipping the corners."""
    h, w = rgb.shape[:2]
    x = np.linspace(0.08 * w, 0.92 * w, SAMPLES, endpoint=False, dtype=int)
    y = np.linspace(0.08 * h, 0.92 * h, SAMPLES, endpoint=False, dtype=int)
    return [s.astype(np.int16) for s in (
        rgb[y, :depth], rgb[:depth, x].transpose(1, 0, 2),
        rgb[y, -depth:][:, ::-1], rgb[-depth:, x].transpose(1, 0, 2)[:, ::-1],
    )]


def _fit(distance: np.ndarray, short: int, *, tilted: bool = False) -> Edge | None:
    """Require support along the edge, including both ends. Ignore isolated fibres and dents."""
    t = np.linspace(0.08, 0.92, SAMPLES, endpoint=False)
    valid = np.isfinite(distance)
    tolerance = max(1.0, short * 0.002)
    for _ in range(3):
        if valid.sum() < 0.58 * SAMPLES or not valid[t < 0.3].any() or not valid[t > 0.7].any():
            return None
        slope, offset = np.polyfit(t[valid], distance[valid], 1)
        residual = np.abs(distance - (offset + slope * t))
        valid = residual <= max(tolerance, 2.5 * float(np.median(residual[valid])))
    if (residual <= tolerance).sum() < 0.55 * SAMPLES:
        return None
    a, b = float(offset), float(offset + slope)
    # A tilted line can extend outside the source before meeting the adjacent
    # line. The deskew path checks the actual intersections and the guard below.
    if (not tilted and min(a, b) < -tolerance) or (a + b) / 2 > (0.14 if tilted else MAX_INSET) * short:
        return None
    return Edge(a, b)


def _matte(strips: list[np.ndarray], short: int) -> list[Edge] | None:
    """A flat neutral surround continuous around all four sides, including a digital frame."""
    outside = np.concatenate([s[:, 0] for s in strips])
    colour = np.median(outside, axis=0)
    noise = np.abs(outside - colour).max(axis=1)
    if np.ptp(colour) > 26 or (noise > 6).mean() > 0.03:
        return None
    # An exactly flat perimeter has a sharp pixel boundary even when the first
    # row of the photograph happens to be close to the backing colour.
    threshold = 0 if not noise.any() else max(6, float(np.percentile(noise, 98)) + 2)
    edges = []
    for strip in strips:
        inside = rgb.maximum(np.abs(strip - colour)) > threshold
        share = inside.mean(axis=0)
        changed = np.flatnonzero(share > 0.08)
        if changed.size and share[changed[0]] >= 0.32:
            offset = float(changed[0])
            if not 0 < offset <= MAX_INSET * short:
                return None
            edges.append(Edge(offset, offset))
            continue
        # Two consecutive pixels avoid a single noisy pixel on the backing.
        pair = inside[:, :-1] & inside[:, 1:]
        edge = _fit(np.where(pair.any(axis=1), pair.argmax(axis=1), np.nan), short)
        if edge is None:
            return None
        edges.append(edge)
    # A perfectly straight white, cream or black rim may itself be the printed
    # card border. Only peel it off if we can see scanner backing inside it.
    if (colour.min() < 22 or colour.max() > 230 or colour[0] - colour[2] > 8) and all(
        abs(e.start - e.end) < 1 for e in edges
    ):
        for strip, edge in zip(strips, edges, strict=True):
            row = strip[:, round(edge.start)]
            if ((np.ptp(row, axis=1) < 25) & (row.min(axis=1) > 60) & (row.max(axis=1) < 225)).mean() > 0.5:
                break
        else:
            return None
    return edges


def _scanner_edge(strip: np.ndarray, short: int, *, tilted: bool = False) -> Edge | None:
    """Find a sustained transition from neutral scanner backing or its shadow into stock.

    A sharp change entirely within a coloured or warm paper border belongs to the print.
    The backing can darken gradually in the shadow before the edge itself.
    """
    step = max(2, round(short * 0.003))
    outer, inner = strip[:, :-step], strip[:, step:]
    # The inner and outer windows overlap almost completely. Measure each pixel once.
    lo, hi = rgb.minimum(strip), rgb.maximum(strip)
    spread, warmth = hi - lo, strip[:, :, 0] - strip[:, :, 2]
    backing = (spread[:, :-step] <= 28) & (warmth[:, :-step] <= 8)
    # Don't take the inside of a white or black printed frame for an outside edge.
    backing &= (hi[:, :-step] >= 24) & (lo[:, :-step] <= 222)
    stock = ((spread[:, step:] >= 35) | (warmth[:, step:] >= 12)
             | (hi[:, step:] <= 55) | (lo[:, step:] >= 225))
    contrast = rgb.maximum(np.abs(inner - outer))
    candidates = backing & stock & (contrast >= 32)
    # A scan that starts on the card has no evidence of an edge on this side.
    candidates &= np.logical_and.accumulate(backing, axis=1)
    strength = np.where(candidates, contrast, 0)
    at = strength.argmax(axis=1)
    return _fit(np.where(strength.any(axis=1), at + (step + 1) / 2, np.nan), short, tilted=tilted)


def _backed_edges(pixels: np.ndarray, extra: int = 0) -> dict[str, tuple[Edge, np.ndarray]]:
    """Keep the scanlines beside each fit. Extra stock samples must not extend the edge search."""
    short = min(pixels.shape[:2])
    if short < MIN_SIDE:
        return {}
    depth = round(short * MAX_INSET) + 2
    strips = _strips(pixels, depth + extra)
    return {name: (edge, strip) for name, strip in zip(("left", "top", "right", "bottom"), strips, strict=True)
            if (edge := _scanner_edge(strip[:, :depth], short)) is not None}


def backed_inset(pixels: np.ndarray, side: str) -> float | None:
    """Confirm a paper edge independently of the print, allowing one missing feeder edge."""
    edges = _backed_edges(pixels)
    if side not in edges or len(edges) < 3:
        return None
    edge, _ = edges[side]
    if min(edge.start, edge.end) < 2:
        return None
    return edge.at(.5)


def paper_bands(pixels: np.ndarray, width: int) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """Paired exterior and stock samples along each independently located paper edge."""
    bands = {}
    along = np.linspace(.08, .92, SAMPLES, endpoint=False)
    # Leave the same tolerance as the line fit for interpolated transition pixels.
    start = max(1, round(min(pixels.shape[:2]) * .002))
    if width <= start:
        return {}
    offsets = np.arange(start, width)
    for name, (edge, strip) in _backed_edges(pixels, width).items():
        if min(edge.start, edge.end) < 2:
            continue
        at = np.rint(edge.at(along)).astype(int)[:, None] + offsets
        if at.max() < strip.shape[1]:
            bands[name] = strip[:, 0], strip[np.arange(SAMPLES)[:, None], at]
    return bands


@dataclass(frozen=True)
class Alignment:
    """One rigid rotation in source pixels. angle is the observed clockwise tilt in degrees."""

    angle: float
    size: tuple[int, int]
    matrix: tuple[float, ...]
    guard: int

    def apply(self, image: Image.Image) -> Image.Image:
        a, b, x, c, d, y = self.matrix
        if (a, b, c, d) == (1, 0, 0, 1) and x == int(x) and y == int(y):
            return image.crop((int(x), int(y), int(x) + self.size[0], int(y) + self.size[1]))
        return image.transform(self.size, Image.Transform.AFFINE, self.matrix, Image.Resampling.BICUBIC)

    def source_point(self, x: float, y: float) -> list[float]:
        """Map a point on the straightened view back to the original pixel grid."""
        a, b, u, c, d, v = self.matrix
        return [round(a * x + b * y + u, 2), round(c * x + d * y + v, 2)]

    def followed_by(self, inner: Alignment) -> Alignment:
        """Compose inverse pixel maps so the original is sampled just once."""
        a, b, x, c, d, y = self.matrix
        e, f, u, g, h, v = inner.matrix
        matrix = (a * e + b * g, a * f + b * h, a * u + b * v + x,
                  c * e + d * g, c * f + d * h, c * u + d * v + y)
        return Alignment(self.angle + inner.angle, inner.size, matrix, inner.guard)


def _captured_rim(strips: list[np.ndarray], starts: list[np.ndarray], short: int, fill: tuple) -> bool:
    """Distinguish a photographed surface from the single edge of a printed border."""
    textured = backing = cool = 0
    rows = np.arange(SAMPLES)
    for strip, at in zip(strips, starts, strict=True):
        rim = strip[rows, at]
        # Interpolation can ring for one or two pixels along a solid card.
        # Photographic variation must continue beyond that transition.
        inside = strip[rows, np.minimum(at + 3, strip.shape[1] - 1)]
        textured += (len(np.unique(rim, axis=0)) >= SAMPLES // 8
                     and len(np.unique(inside, axis=0)) >= SAMPLES // 8)
        neutral = ((np.ptp(rim, axis=1) <= 28) & (rim[:, 0] - rim[:, 2] <= 8)
                   & (rim.min(axis=1) > 65) & (rim.max(axis=1) < 232))
        cool += (neutral & (rim[:, 2] - rim[:, 0] > 4)).mean() > .35
        bed = neutral & (np.abs(inside - rim).max(axis=1) <= 8)
        if bed.mean() > .55:
            backing += _scanner_edge(strip[:, int(np.median(at)):], short) is not None
    # White and black are common printed borders. Require independent
    # backing evidence before treating such a border as an export canvas.
    print_like = min(fill) < 30 or max(fill) > 235 or fill[0] - fill[2] > 8
    return backing >= 2 or (textured >= 3 and (not print_like or cool > 0))


def scan_frame(image: Image.Image) -> Alignment | None:
    """Locate the captured raster inside a solid canvas, independently of the stock.

    Preserve physical backing and clipped edges. Accept an axis-aligned
    rectangle or four matching sloped seams around a textured scan.
    """
    w, h = image.size
    short = min(w, h)
    if short < MIN_SIDE or image.mode != "RGB" or not .55 <= short / max(w, h) <= .92:
        return None
    fill = image.getpixel((0, 0))
    corners = ((w - 1, 0), (0, h - 1), (w - 1, h - 1))
    if max(fill) - min(fill) > 30 or any(image.getpixel(p) != fill for p in corners):
        return None
    box = ImageChops.difference(image, Image.new("RGB", image.size, fill)).getbbox()
    if not box:
        return None
    x, y, right, bottom = box
    margins = (x, y, w - right, h - bottom)
    strips = _strips(np.asarray(image), round(short * .20))
    if min(margins) > 0 and max(margins) <= .14 * short and min(right - x, bottom - y) >= MIN_SIDE:
        # Use the exact bounding box, never a rounded fit. A black wedge of
        # scanner fill may coincide with the outer matte on part of one side.
        starts = [np.full(SAMPLES, margin) for margin in margins]
        supports = [np.any(strip[:, margin] != fill, axis=1).mean()
                    for strip, margin in zip(strips, margins, strict=True)]
        if sum(v >= .75 for v in supports) >= 3:
            if _captured_rim(strips, starts, short, fill):
                return Alignment(0, (right - x, bottom - y), (1, 0, x, 0, 1, y), 0)
            return None

    edges, starts = [], []
    for strip in strips:
        at = np.any(strip != fill, axis=2).argmax(axis=1)
        if np.mean(at > 0) < .97 or np.median(at) > .14 * short:
            return None
        edge = _fit(at.astype(float), short, tilted=True)
        if edge is None:
            return None
        expected = edge.at(np.linspace(.08, .92, SAMPLES, endpoint=False))
        if np.mean(np.abs(at - expected) <= .75) < .97:
            return None
        edges.append(edge)
        starts.append(at)
    if not _captured_rim(strips, starts, short, fill):
        return None
    left, top, right, bottom = edges
    slopes = [(left.start - left.end) / h, (top.end - top.start) / w,
              (right.end - right.start) / h, (bottom.start - bottom.end) / w]
    angle = atan(float(np.median(slopes)))
    if np.ptp(slopes) > .002 or not .18 <= abs(degrees(angle)) <= 8:
        return None
    c, s = cos(angle), sin(angle)
    width = round((w - left.at(.5) - right.at(.5)) * c)
    height = round((h - top.at(.5) - bottom.at(.5)) * c)
    if min(width, height) < MIN_SIDE or not .60 <= min(width, height) / max(width, height) <= .88:
        return None
    x = ((left.at(.5) - right.at(.5)) * c - width) / 2
    y = ((top.at(.5) - bottom.at(.5)) * c - height) / 2
    u, v = w / 2 + c * x - s * y, h / 2 + s * x + c * y
    # The fit locates pixel boundaries to within a fraction of a pixel.
    # Every output pixel centre must actually fall inside the source raster.
    if not all(0 <= u + c * i - s * j < w and 0 <= v + s * i + c * j < h
               for i in (.5, width - .5) for j in (.5, height - .5)):
        return None
    return Alignment(degrees(angle), (width, height), (c, -s, u, s, c, v), 0)


def measurement_plan(image: Image.Image, clipped: bool) -> tuple[float | None, Alignment | None]:
    """Keep actual backing for measurement, including when the physical card cannot be deskewed."""
    frame = scan_frame(image)
    if not frame:
        return (None, None) if clipped else detect_tilt(image)
    if clipped:
        return frame.angle or None, frame
    tilt, card = detect_tilt(frame.apply(image))
    if card:
        plan = frame.followed_by(card)
        return plan.angle, plan
    return frame.angle or tilt, frame


def detect_tilt(image: Image.Image, guard: int = 3) -> tuple[float | None, Alignment | None]:
    """Return the observed clockwise tilt and, when safe, a transform for measurements.

    Four independently fitted sides can support a full-canvas preview even when
    the card touches the frame. A crop also needs real backing on every side.
    """
    w, h = image.size
    short = min(w, h)
    if short < MIN_SIDE or not 0.60 <= short / max(w, h) <= 0.88:
        return None, None
    return _tilt_from_strips(_tilt_strips(image), image.size, guard)


def _tilt_strips(image: Image.Image) -> list[np.ndarray]:
    """Sample deeply enough to follow a rotated card past the usual crop inset."""
    return _strips(rgb.pixels(image), round(min(image.size) * .22))


def _tilt_from_strips(strips: list[np.ndarray], size: tuple[int, int],
                      guard: int) -> tuple[float | None, Alignment | None]:
    w, h = size
    short = min(size)
    edges = []
    for strip in strips:
        edge = _scanner_edge(strip, short, tilted=True)
        if edge is None:
            return None, None
        edges.append(edge)
    left, top, right, bottom = edges
    slopes = [(left.start - left.end) / h, (top.end - top.start) / w,
              (right.end - right.start) / h, (bottom.start - bottom.end) / w]
    angle = atan(float(np.median(slopes)))
    if np.ptp(slopes) > 0.006 or not 0.18 <= abs(degrees(angle)) <= 8:
        return None, None
    c, s = cos(angle), sin(angle)
    # Project edge midpoints onto the axes of the straightened card.
    x0, x1 = (left.at(.5) - w / 2) * c, (w / 2 - right.at(.5)) * c
    y0, y1 = (top.at(.5) - h / 2) * c, (h / 2 - bottom.at(.5)) * c
    a, b = sorted((x1 - x0, y1 - y0))
    if not 0.66 <= a / b <= 0.78:
        return None, None
    # Resampling mixes the outermost row with the stock. Keep at least three
    # rows for measurements, even if the ideal scanner margin will not fit.
    minimum = 3 if guard >= 3 else 2
    for pad in range(max(minimum, guard), minimum - 1, -1):
        width, height = round(x1 - x0) + 2 * pad, round(y1 - y0) + 2 * pad
        x, y = (x0 + x1 - width) / 2, (y0 + y1 - height) / 2
        u, v = w / 2 + c * x - s * y, h / 2 + s * x + c * y
        if all(0 <= u + c * i - s * j <= w and 0 <= v + s * i + c * j <= h
               for i in (0, width) for j in (0, height)):
            return degrees(angle), Alignment(degrees(angle), (width, height), (c, -s, u, s, c, v), pad)
    return degrees(angle), None


def alignment(image: Image.Image, guard: int = 3) -> Alignment | None:
    """Only return a plan that fits entirely within the source, without extrapolation."""
    return detect_tilt(image, guard)[1]


def _brown_stock_edge(strip: np.ndarray, short: int) -> Edge | None:
    """Follow the gradual change from grey backing into unbleached card stock.

    The shadow can be considerably sharper than the paper edge. Check for
    actual backing before the colour change, allowing black fill at the very
    outside of a previously rotated scan.
    """
    red, green, blue = strip.transpose(2, 0, 1)
    warmth = red - blue
    spread = rgb.maximum(strip) - rgb.minimum(strip)
    rim = np.logical_and.accumulate((spread <= 28) & (warmth < 20), axis=1)
    at = rim.sum(axis=1)
    backing = (rim & (green > 110) & (green < 222) & (warmth < 10)).any(axis=1)
    paper = ((warmth >= 25) & (warmth <= 95) & (red > 80) & (red < 215)
             & (red - green > 3) & (green - blue > 3))
    step = max(2, round(short * 0.004))
    indices = np.minimum(at[:, None] + np.arange(step, step * 2), strip.shape[1] - 1)
    sustained = np.take_along_axis(paper, indices, axis=1).mean(axis=1) >= 0.65
    return _fit(np.where(backing & (at + 2 * step <= strip.shape[1]) & sustained, at, np.nan), short)


def _align(image: Image.Image, edges: list[Edge | None], guard: int) -> Image.Image:
    """Keep an outer guard for imperfect scanner edges. Never extrapolate a missing side."""
    w, h = image.size
    if sum(e is not None for e in edges) < 2:
        return image
    left, top, right, bottom = (e or Edge(0, 0) for e in edges)
    # Only resample when all four lines agree on a genuine rotation.
    slopes = np.array([(left.start - left.end) / h, (top.end - top.start) / w,
                       (right.end - right.start) / h, (bottom.start - bottom.end) / w])
    if (all(edges) and abs(slopes.mean()) > 0.003 and np.ptp(slopes) < 0.006
            and all(min(e.start, e.end) >= guard for e in edges if e)):
        def corner(x: float, y: float) -> tuple[float, float]:
            u, v = w * x, h * y
            for _ in range(3):
                u = w - right.at(v / h) + guard if x else left.at(v / h) - guard
                v = h - bottom.at(u / w) + guard if y else top.at(u / w) - guard
            return u, v

        quad = corner(0, 0) + corner(0, 1) + corner(1, 1) + corner(1, 0)
        size = (round(w - left.at(0.5) - right.at(0.5) + 2 * guard),
                round(h - top.at(0.5) - bottom.at(0.5) + 2 * guard))
        return image.transform(size, Image.Transform.QUAD, quad, Image.Resampling.BICUBIC)

    inset = [max(0, round(min(e.start, e.end)) - guard) for e in (left, top, right, bottom)]
    x, y, right_pad, bottom_pad = inset
    return image.crop((x, y, w - right_pad, h - bottom_pad)) if any(inset) else image


def grading_view(image: Image.Image) -> Image.Image:
    """Return the aligned RGB input for inference, preserving the scan when uncertain."""
    short, long = sorted(image.size)
    if short < MIN_SIDE or not 0.63 <= short / long <= 0.81:
        return image
    strips = _tilt_strips(image)
    tilt, plan = _tilt_from_strips(strips, image.size, max(2, round(short * .002)))
    if plan:
        return plan.apply(image)
    if tilt is not None:
        # A supported angle without enough room for a guard is preview-only.
        return image
    # Reuse the outer samples until a crop changes the frame of reference.
    depth = round(short * MAX_INSET * 1.5) + 2
    strips = [strip[:, :depth] for strip in strips]
    matte = _matte(strips, short)
    if matte:
        # A perfectly flat export frame can sit outside a second, uniform
        # scanner bed. Avoid peeling off a second layer of the photo itself.
        flat = all(np.all(s[:, 0] == strips[0][0, 0]) for s in strips)
        image = _align(image, matte, guard=0)
        short = min(image.size)
        strips = _strips(rgb.pixels(image), round(short * MAX_INSET * 1.5) + 2)
        if (flat and all(e.start == e.end for e in matte)
                and all(np.all(s[:, 0] == strips[0][0, 0]) for s in strips)):
            inner = _matte(strips, short)
            if inner:
                return _align(image, inner, guard=0)
    depth = round(short * MAX_INSET) + 2
    strips = [strip[:, :depth] for strip in strips]
    # Require a substantial surround on three sides before trusting a brown
    # paper transition. A patch of printed brown artwork is insufficient.
    paper = [_brown_stock_edge(strip, short) for strip in strips]
    if sum(e is not None and e.at(0.5) > 0.008 * short for e in paper) < 3:
        paper = [None] * 4
    edges = [edge or _scanner_edge(strip, short) for edge, strip in zip(paper, strips, strict=True)]
    return _align(image, edges, guard=max(1, round(short * 0.002)))
