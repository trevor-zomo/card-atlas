"""Read-only evidence for a provisional corner hold. Never adds a measurement."""

from math import ceil, sqrt

import numpy as np

from card_grading import boundary, centering, condition, edge_review, rgb


def _unsupported_tip(pixels, outline, name, dpi):
    """Check an existing fit in its aligned grid, using the same border sample as _outline."""
    if outline is None or name not in outline.wear or outline.points[name] is None:
        return None
    n = max(2, round(condition.CORNER_STAY_MM * dpi / 25.4))
    x, y = outline.points[name]
    tip = pixels
    if "right" in name:
        x, tip = pixels.shape[1] - 1 - x, tip[:, ::-1]
    if "bottom" in name:
        y, tip = pixels.shape[0] - 1 - y, tip[::-1]
    x, y = ceil(x), ceil(y)
    if x >= n and y >= n and tip[y - n:y, x - n:x].max() < condition.FILL_DARK:
        return "masked_apex"
    border = outline.border
    if (outline.border_kind != "plain" or min(border) < centering.WHITE_MIN
            or np.ptp(border) > centering.WHITE_SPREAD or border[2] - border[0] > centering.WHITE_BLUE):
        return None

    # Inspect only the apparently missing segment. Ink well inside the stock
    # cannot be used as evidence for or against this tip.
    extent = round(outline.wear[name] * dpi / 25.4 / sqrt(2))
    if extent >= n:
        step = np.arange(min(extent, tip.shape[0] - y, tip.shape[1] - x))
        dark = tip[y + step, x + step].max(axis=1) < centering.DARK_BORDER_MAX
        if len(step) >= n and np.lib.stride_tricks.sliding_window_view(dark, n).all(axis=1).any():
            return "dark_apex"

    # A rim at both independently fitted flanks can make the inner printed line
    # look like an exterior corner. One shaded side alone is inconclusive.
    for side, index, band in condition._corner_bands(name, *outline.points[name], outline.edges, dpi):
        axis = pixels if side in ("left", "right") else pixels.swapaxes(0, 1)
        if side in ("bottom", "right"):
            axis = axis[:, ::-1]
        edge = outline.edges[side]
        pos = edge["position"]
        rows = index[band & edge["visible"] & np.isfinite(pos) & (pos > n - 1)]
        if not len(rows):
            return None
        columns = np.ceil(pos[rows]).astype(int)[:, None] - np.arange(1, n + 1)
        dark = axis[rows[:, None], columns].max(axis=(1, 2)) < centering.DARK_BORDER_MAX
        if dark.sum() < .55 * band.sum():
            return None
    return "dark_flanks"


def review_tip(pixels, outline, name, dpi):
    """Return only a contradiction. The absence of a warning does not establish support."""
    reason = _unsupported_tip(pixels, outline, name, dpi)
    if reason in (None, "masked_apex"):
        return reason
    for side, index, band in condition._corner_bands(name, *outline.points[name], outline.edges, dpi):
        axis = pixels if side in ("left", "right") else pixels.swapaxes(0, 1)
        rows = index[band & outline.edges[side]["visible"]]
        outer = axis[rows, -1 if side in ("bottom", "right") else 0]
        light = (outer.min(axis=1) >= centering.DARK_BACKING_MIN) & (np.ptp(outer, axis=1) < centering.CARD_COLOUR)
        if not len(rows) or light.sum() < .55 * band.sum():
            return None
    return reason


def flank(pixels: np.ndarray, outline, corner: str, side: str, fit: boundary.Edge, px: float) -> dict:
    """Look for a short excursion with intact shoulders and a continuous path to the backing."""
    # Orient each local view with the tip first and exterior at column zero.
    vertical = side in ("left", "right")
    axis = pixels if vertical else pixels.swapaxes(0, 1)
    if side in ("right", "bottom"):
        axis = axis[:, ::-1]
    x, y = outline.points[corner]
    at = y if vertical else x
    reverse = "bottom" in corner if vertical else "right" in corner
    tip = len(axis) - 1 - at if reverse else at
    # Allow centers through 1.5 mm beyond the first central-strip sample,
    # and read another 2 mm only to check for the return to intact paper.
    limit = 0.08 * len(axis) + 1.5 * px
    along = np.arange(ceil(tip), ceil(limit + 2 * px))
    idx = len(axis) - 1 - along if reverse else along
    edge = outline.edges[side]
    if not len(idx) or not edge["seen"] or edge["line"] is None:
        return {"unseen": "no_line"}
    slope, offset = edge["line"]
    # Stabilize exact half-pixel boundaries under quarter turns.
    predicted = np.round(slope * idx + offset, 8)
    if np.min(predicted) < condition.MIN_SURROUND_PIXELS:
        return {"unseen": "narrow_backing"}
    if np.max(np.abs(predicted - fit.at(idx / len(axis)))) > max(2.0, 0.12 * px):
        return {"unseen": "uncertain_line"}
    width = ceil(predicted.max() + 1.1 * px)
    strip = axis[idx, :width].astype(np.int16)
    mat = np.median(strip[:, :2], axis=(0, 1))
    if mat.min() < 65 or mat.max() > 230 or np.ptp(mat) > 28 or mat[0] - mat[2] > 8:
        return {"unseen": "unknown_backing"}
    guard = strip[:, :2]
    outside = (
        (rgb.minimum(guard) >= 65)
        & (rgb.maximum(guard) <= 230)
        & (np.ptp(guard, axis=2) <= 28)
        & (guard[:, :, 0] - guard[:, :, 2] <= 8)
    ).all(axis=1)
    seen = outside & edge["visible"][idx] & np.isfinite(edge["position"][idx])
    if seen.mean() < 0.55:
        return {"unseen": "irregular_backing"}

    delta = strip - mat.astype(np.float32)
    distance = rgb.maximum(np.abs(delta))
    # Refuse to jump even a single non-backing pixel, including a dark outer shadow.
    close = (distance <= 17) & (rgb.maximum(delta) - rgb.minimum(delta) <= 12)
    end = np.logical_and.accumulate(close, axis=1).sum(axis=1)
    crossing = edge["position"][idx] - predicted
    normal = np.arange(width) - predicted[:, None]
    # Use contiguous stock on each supporting scan line in addition to a
    # sustained run of such lines along the side.
    span = max(3, round(condition.CORNER_STAY_MM * px))
    cols = np.ceil(predicted + 0.15 * px).astype(int)[:, None] + np.arange(span)
    stock = (distance[np.arange(len(idx))[:, None], cols] >= 30).all(axis=1)
    shoulder = seen & (np.abs(crossing) <= max(1.0, 0.085 * px)) & stock
    support = np.convolve(shoulder.astype(int), np.ones(span, dtype=int), "valid") == span
    starts = np.flatnonzero(support)
    if not starts.size:
        return {"unseen": "no_shoulder"}

    findings = []
    for a, b in edge_review._runs(seen & (crossing >= 0.12 * px)):
        if b - a < span or np.max(crossing[a:b]) < 0.19 * px:
            continue
        midpoint = (along[a] + along[b - 1]) / 2
        if midpoint > limit:
            continue
        # Both shoulders must return to the line. An ordinary roundover or
        # diagonal cut has no tip-side shoulder preceding its excursion.
        before = starts[starts + span <= a]
        after = starts[starts >= b]
        if not len(before) or not len(after):
            continue
        left, right = before[-1], after[0]
        if max(a - (left + span), right - b) > 0.55 * px or not seen[left : right + span].all():
            continue
        # Compression blends ink into the exposed rim. Test the whole interior
        # under the central half of the excursion, independently of its mouth.
        middle = slice(a + (b - a) // 4, b - (b - a) // 4)
        inside = (normal[middle] >= 0.5) & (normal[middle] <= crossing[middle, None] * (2 / 3))
        if not inside.any():
            continue
        centre = np.median(delta[middle][inside], axis=0)
        exterior = np.median(delta[middle, :2], axis=(0, 1))
        if np.ptp(centre) > 4.5 or np.abs(centre).max() > 11 or abs((centre - exterior).mean()) > 4.5:
            continue
        # Require a contiguous core with actual backing colour inside the cut.
        reach = (end[a:b] - 0.5 - predicted[a:b]) >= max(1.5, 0.10 * px)
        for begin, stop in edge_review._runs(reach):
            if stop - begin < max(2, round(0.16 * px)):
                continue
            rows = slice(a + begin, a + stop)
            band = (normal[rows] >= 0.5) & (normal[rows] <= 0.18 * px)
            band &= np.arange(width) < end[rows, None]
            if band.sum() < 0.018 * px * px:
                continue
            colour = np.median(delta[rows][band], axis=0)
            if np.ptp(colour) > 4.5 or np.abs(colour).max() > 11:
                continue
            findings.append(
                {
                    "kind": "backing_intrusion",
                    "at_mm": round(float((midpoint - tip) / px), 2),
                    "span_mm": round(float((b - a) / px), 2),
                }
            )
            break
    return {"samples": len(idx), "visible": int(seen.sum()), "findings": findings}
