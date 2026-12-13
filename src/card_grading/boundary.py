"""Find the outside of one already isolated card on a scanner bed.

Measurements need the original pixels *outside* the edge to tell a worn corner
from a missing scan. Only the copy sent to the neural grader is straightened.
All distances are measured inward from the corresponding image edge.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image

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


def _fit(distance: np.ndarray, short: int) -> Edge | None:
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
    if min(a, b) < -tolerance or (a + b) / 2 > MAX_INSET * short:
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
        inside = np.abs(strip - colour).max(axis=2) > threshold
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


def _scanner_edge(strip: np.ndarray, short: int) -> Edge | None:
    """Find a sustained transition from neutral scanner backing or its shadow into stock.

    A sharp change entirely within a coloured or warm paper border belongs to the print.
    The backing can darken gradually in the shadow before the edge itself.
    """
    step = max(2, round(short * 0.003))
    outer, inner = strip[:, :-step], strip[:, step:]
    lo, hi = outer.min(axis=2), outer.max(axis=2)
    backing = (hi - lo <= 28) & (outer[:, :, 0] - outer[:, :, 2] <= 8)
    # Don't take the inside of a white or black printed frame for an outside edge.
    backing &= (hi >= 24) & (lo <= 222)
    stock = ((np.ptp(inner, axis=2) >= 35) | (inner[:, :, 0] - inner[:, :, 2] >= 12)
             | (inner.max(axis=2) <= 55) | (inner.min(axis=2) >= 225))
    contrast = np.abs(inner - outer).max(axis=2)
    candidates = backing & stock & (contrast >= 32)
    # A scan that starts on the card has no evidence of an edge on this side.
    candidates &= np.logical_and.accumulate(backing, axis=1)
    strength = np.where(candidates, contrast, 0)
    at = strength.argmax(axis=1)
    return _fit(np.where(strength.any(axis=1), at + (step + 1) / 2, np.nan), short)


def _brown_stock_edge(strip: np.ndarray, short: int) -> Edge | None:
    """Follow the gradual change from grey backing into unbleached card stock.

    The shadow can be considerably sharper than the paper edge. Check for
    actual backing before the colour change, allowing black fill at the very
    outside of a previously rotated scan.
    """
    red, green, blue = strip.transpose(2, 0, 1)
    warmth = red - blue
    rim = np.logical_and.accumulate((np.ptp(strip, axis=2) <= 28) & (warmth < 20), axis=1)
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
    # Allow a tilted line to extend past the search limit at one end.
    strips = _strips(np.asarray(image), round(short * MAX_INSET * 1.5) + 2)
    matte = _matte(strips, short)
    if matte:
        # A perfectly flat export frame can sit outside a second, uniform
        # scanner bed. Avoid peeling off a second layer of the photo itself.
        flat = all(np.all(s[:, 0] == strips[0][0, 0]) for s in strips)
        image = _align(image, matte, guard=0)
        short = min(image.size)
        strips = _strips(np.asarray(image), round(short * MAX_INSET * 1.5) + 2)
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
