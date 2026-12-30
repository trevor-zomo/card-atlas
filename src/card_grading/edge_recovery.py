"""Read-only recovery of the outer edge. Extrapolation alone never supplies wear."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from itertools import product
from math import ceil, dist, floor

import cv2
import numpy as np

from card_grading import condition

# Millimetres along the edge, measured from the end of the image.
HIDE_MM = 7
STYLES = ("white", "colour", "black")


ACTIONS = {
    "front": "Capture the complete front with backing visible on all four sides.",
    "resolution": "Repeat at 600 dpi with backing around the card. Compare the borderline tips.",
    "support": "Show more backing along the weak edges. Compare with the original scan.",
    "missing": "Check unseen tips with a different feed edge before relying on the ceiling.",
    "frame": "Check the front print frame in hand. Extra outer backing alone may not resolve centering.",
    "in_hand": "Inspect the borderline tips in hand. The scan already has fine resolution.",
    "none": "Lower rescan priority based on current corner evidence.",
}


@dataclass
class _Strip:
    index: np.ndarray
    position: np.ndarray
    style: np.ndarray
    backing: np.ndarray
    length: int


def _strip(pixels, scale, field):
    """Follow contiguous backing inward, independently for each short section of an edge."""
    length, width = pixels.shape[:2]
    step = max(1, round(.09 * scale))
    depth = min(width, max(8, round(4 * scale)))
    index = np.arange(0, length, step)
    rgb = cv2.blur(np.ascontiguousarray(pixels[:, :depth]), (1, 2 * step + 1))[index].astype(np.float32)
    r, g, b = rgb.transpose(2, 0, 1)
    light = (r + 2 * g + b) / 4
    chroma = np.ptp(rgb, axis=2)
    # A black crop/rotation fill is neither backing nor black ink. Never skip over stock
    # to find a more plausible transition inside the design.
    neutral = (chroma <= 27) & (r - b <= 8) & (light >= 88) & (light <= 231)
    start = (light > 10).argmax(axis=1)
    rows = np.arange(len(index))
    seed = rgb[rows, start]
    valid = neutral[rows, start] & (start < depth - 2)
    # Reconstruct the local backing colour along the side. Retain the slope of the
    # shadow across each strip, comparing colour after removing its brightness.
    bins, colours = [], []
    for group in np.array_split(rows, min(16, len(rows))):
        samples = seed[group[valid[group]]]
        if len(samples) >= 3:
            bins.append(group.mean())
            colours.append(np.median(samples, axis=0))
    if not bins:
        return _Strip(index, np.full(len(index), np.nan), np.zeros(len(index), int), seed, length)
    model = np.column_stack([np.interp(rows, bins, c) for c in np.array(colours).T])
    tint = np.ptp(rgb - model[:, None], axis=2)
    valid &= (tint[rows, start] < 20) & (np.abs(seed - model).max(axis=1) < 42)
    outside = light[rows, start][:, None]
    white = (light >= 218) & (light - outside > 20)
    colour = ((chroma >= 33) | (r - b >= 14)) & (tint >= 18)
    dark = (light < 68) & (outside - light >= 45)
    inside = np.arange(depth) >= start[:, None] + 1
    # A narrow dark band before coloured paper is often cast shadow. Require
    # sustained black ink, giving the chromatic or white transition precedence.
    run = max(2, round(.22 * scale))
    black = cv2.erode(dark.astype(np.uint8), np.ones((1, 2 * run + 1), np.uint8),
                      anchor=(0, 0), borderValue=0).astype(bool)
    stock = inside & (colour | white | black)
    first = stock.argmax(axis=1)
    valid &= stock.any(axis=1) & (first + run < depth)
    before = np.maximum(first - 1, 0)
    after = np.minimum(first + run, depth - 1)
    valid &= (colour | white | dark)[rows, after]
    style = np.where(white[rows, first], 0, np.where(colour[rows, first], 1, 2))
    # Half contrast between local backing and stock, in the channel that
    # distinguishes this border. A shadow over the backing need not be ink.
    signal = np.where(style[:, None] == 1, tint, np.where(style[:, None] == 0, light, -light))
    outer = signal[rows, before]
    target = (outer + signal[rows, after]) / 2
    crosses = (signal >= target[:, None]) & (np.arange(depth) >= first[:, None])
    k = np.maximum(crosses.argmax(axis=1), 1)
    low = signal[rows, k - 1]
    pos = k - 1 + np.clip((target - low) / np.maximum(signal[rows, k] - low, 1), 0, 1)
    valid &= crosses.any(axis=1) & (k <= after) & (signal[rows, after] - outer >= 9)
    # Setbacks use the paper-to-backing threshold, which can precede full ink
    # by several pixels. Use that same origin only when this independent colour
    # transition corroborates it. Reject remote artwork or deep scanner shadows.
    if field is not None:
        crossing = condition._first_card(field[index, :depth])
        tolerance = max(2., .32 * scale)
        missing = ((crossing <= start) & (pos - start >= .8) & (pos - start <= tolerance)
                   & (chroma[rows, start] <= 16))
        valid &= missing | ((crossing > start) & (np.abs(crossing - pos) <= tolerance))
        pos = np.where(missing, pos, crossing)
    # An exactly flat, synthetic perimeter is not evidence of scanner backing.
    if valid.any() and not np.ptp(seed[valid], axis=0).any():
        valid[:] = False
    return _Strip(index, np.where(valid, pos, np.nan), style, seed, length)


@dataclass
class _Fit:
    lines: list
    near: bool
    style: str
    support: int


def _fit(strip, reverse, scale):
    """Require two interleaved sets of 1 mm blocks to agree at the projected tip."""
    x, y = strip.index, strip.position
    origin = strip.length - 1 if reverse else 0
    along = np.abs(x - origin) / scale
    # Extend past the usual 16 mm only for a missing end. The masked
    # control exercises this same decision, with no access to the answer.
    close = (along >= 2.5) & (along < HIDE_MM)
    partial = (close & np.isfinite(y)).sum() < .1 * close.sum()
    band = (along >= (HIDE_MM if partial else 2.5)) & (along <= (21 if partial else 16))
    ok = band & np.isfinite(y)
    if ok.sum() < 16:
        return None
    line = condition._line(x[ok], y[ok], 12)
    slope, offset = line
    ok &= np.abs(y - slope * x - offset) <= max(1., .08 * scale)
    if ok.sum() < .42 * band.sum() or np.ptp(along[ok]) < 6 or along[ok].min() > 10:
        return None
    lines = [line]
    for parity in (0, 1):
        use = ok & (along.astype(int) % 2 == parity)
        if use.sum() < 7 or np.ptp(along[use]) < 5:
            return None
        lines.append(condition._line(x[use], y[use], 7))
    if max(abs(m) for m, _ in lines) > .095 or np.ptp([m * origin + b for m, b in lines]) > .11 * scale:
        return None
    local = (along >= 1.5) & (along <= 6)
    close_fit = local & np.isfinite(y) & (np.abs(y - slope * x - offset) <= max(1., .07 * scale))
    near = close_fit.sum() >= .55 * local.sum() and ok.sum() >= .55 * band.sum()
    style = STYLES[int(np.bincount(strip.style[ok]).argmax())]
    return _Fit(lines, bool(near), style, round(100 * ok.sum() / band.sum()))


def _intersection(strips, name, shape, scale):
    v, h = condition.CORNERS[name]
    a = _fit(strips[v], "bottom" in name, scale)
    b = _fit(strips[h], "right" in name, scale)
    if not a or not b:
        return None
    points = np.array([condition._meeting(i, j, name, shape) for i, j in product(a.lines, b.lines)])
    height, width = shape
    # Reject a printed frame on one axis and a physical edge on the other.
    x, y = points[0]
    dx = width - 1 - x if "right" in name else x
    dy = height - 1 - y if "bottom" in name else y
    sign = 1 if ("left" in name) == ("top" in name) else -1
    if min(dx, dy) < -scale or max(dx, dy) > 3.5 * scale or abs(a.lines[0][0] + sign * b.lines[0][0]) > .06:
        return None
    return points, a, b


def _observed(rgb, field, name, points, scale):
    """Check actual source pixels on both sides of both flanks, right up to the tip."""
    height, width = field.shape
    if (points < .9).any() or (points > [width - 1.9, height - 1.9]).any():
        return False
    sx, sy = (1 if "left" in name else -1), (1 if "top" in name else -1)
    x, y = points[0]
    # A tiny wedge of warp fill can sit exactly at the intersection while
    # both adjacent strips still appear well supported.
    corner = rgb[floor(y) if sy > 0 else ceil(y), floor(x) if sx > 0 else ceil(x)]
    if not 78 < corner.mean() < 235 or np.ptp(corner) >= 32:
        return False
    span = np.arange(0, 1.6 * scale)
    width_px = min(max(1.5, .09 * scale), x, width - 1 - x, y, height - 1 - y)
    for dx, dy in ((-width_px, span), (span, -width_px)):
        col = np.rint(x + sx * dx).astype(int)
        row = np.rint(y + sy * dy).astype(int)
        outside = rgb[row, col].astype(float)
        real = ((np.ptp(outside, axis=-1) < 32) & (outside[:, 0] - outside[:, 2] <= 10)
                & (outside.mean(axis=-1) > 78) & (outside.mean(axis=-1) < 235))
        if not real[0] or (real & (field[row, col] > condition.TOLERANCE)).mean() < .75:
            return False
        col = np.rint(x + sx * np.abs(dx)).astype(int)
        row = np.rint(y + sy * np.abs(dy)).astype(int)
        if (field[row, col][span >= .8 * scale] <= condition.TOLERANCE).mean() < .7:
            return False
    return True


def _strips(rgb, scale, field=None, hide=False):
    sides = {"left": rgb, "right": rgb[:, ::-1], "top": rgb.swapaxes(0, 1),
             "bottom": rgb[::-1].swapaxes(0, 1)}
    if hide:
        # Mask before smoothing and estimating the backing, including both ends.
        size = int(np.ceil(HIDE_MM * scale))
        for side, pixels in sides.items():
            part = pixels[:, :max(8, round(4 * scale))].copy()
            part[:size] = part[-size:] = 0
            sides[side] = part
    fields = {} if field is None else {"left": field, "right": field[:, ::-1], "top": field.T,
                                       "bottom": field[::-1].T}
    return {side: _strip(pixels, scale, fields.get(side)) for side, pixels in sides.items()}


def _segments(strip, side, shape, source):
    """Short independent runs, with no bridge through unsupported gaps."""
    selected = np.flatnonzero(np.isfinite(strip.position))
    paths = []
    for group in np.split(selected, np.flatnonzero(np.diff(selected) > 1) + 1):
        if len(group) < 5:
            continue
        path = []
        for i in np.unique(np.r_[group[::4], group[-1]]):
            d, pos = strip.index[i], strip.position[i]
            if side in ("right", "bottom"):
                pos = shape[int(side == "right")] - 1 - pos
            path.append(source(pos, d) if side in ("right", "left") else source(d, pos))
        paths.append(path)
    return paths


def face(image, view, outline, plan, *, controls=False):
    """Independent side fits in the level grid. All displayed locations use source pixels."""
    scale = view["dpi"] / 25.4
    aligned = plan.apply(image) if plan else image
    rgb = np.asarray(aligned.convert("RGB"))
    shape = rgb.shape[:2]
    usable = scale >= 4 and min(shape) >= max(100, 25 * scale)
    # Printed stripes on light backs can count as paper for a setback ray
    # without being an exterior edge. Use the dedicated stock mask there.
    field = None
    if outline:
        field = outline.stock if outline.border_kind == "plain" else outline.material
    strips = _strips(rgb, scale, field) if usable else {}
    hidden = _strips(rgb, scale, field, hide=True) if controls and usable else {}
    result = {"edges": {}, "corners": {}, "excluded_edge": view.get("cut_edge")}
    if len(view.get("cut_edge_candidates", ())) > 1:
        result.update(excluded_edge=None, cut_edge_candidates=view["cut_edge_candidates"])

    def source(x, y):
        x, y = float(x + .5), float(y + .5)
        return plan.source_point(x, y) if plan else [round(x, 2), round(y, 2)]

    for side, strip in strips.items():
        valid = np.isfinite(strip.position)
        edge = dict(support=round(100 * float(valid.mean())), style=None, backing=None)
        if valid.any():
            edge.update(style=STYLES[int(np.bincount(strip.style[valid]).argmax())],
                        backing=np.median(strip.backing[valid], axis=0).round().astype(int).tolist())
        if not controls:
            edge["paths"] = _segments(strip, side, shape, source)
        result["edges"][side] = edge
    for name, sides in condition.CORNERS.items():
        key = "".join(s[0] for s in name.split("-"))
        ref = view["corners"][key]
        measured = ref["wear_mm"] is not None and not ref.get("provisional")
        entry = dict(state="measured" if measured else "unknown", reason=ref["reason"],
                     point=None, wear_mm=None, styles=None, support=None)
        result["corners"][key] = entry
        if ref.get("provisional"):
            entry["reason"] = "feed_ambiguity"
            continue
        if measured and hidden:
            trial = _intersection(hidden, name, shape, scale)
            if trial:
                estimate = source(*trial[0][0])
                entry["hidden_error_mm"] = round(dist(estimate, ref["point"]) / scale, 4)
        found = _intersection(strips, name, shape, scale) if strips else None
        if not found:
            continue
        points, v, h = found
        point = source(*points[0])
        entry.update(point=point, styles=[v.style, h.style], support=min(v.support, h.support))
        if measured:
            if controls:
                entry["error_mm"] = round(dist(point, ref["point"]) / scale, 4)
        else:
            entry["state"] = "projected"
        if (not (v.near and h.near) or outline is None or ref["reason"] not in (None, "no_backing", "unstable")
                or set(sides).intersection(view["cut_edge_candidates"])
                or not _observed(rgb, outline.material, name, points, scale)):
            continue
        values = condition._setbacks(outline.material, name, points, view["dpi"])
        if np.ptp(values) > .075 or max(values) >= condition.CORNER_REACH_MM - .1:
            continue
        if measured:
            if controls:
                entry["wear_error_mm"] = round(abs(float(values[0]) - outline.wear[name]), 4)
        else:
            entry.update(state="candidate", wear_mm=round(float(values[0]), 3))
    return result


def _sensitive(looks, baseline):
    """Could a single unseen tip just beyond the grade-7 setback limit lower this ceiling?"""
    if baseline is None:
        return []

    def lowers_limit(side, original, name, source):
        value = max(source.get(name, 0.), condition.CORNER_LIMITS[7] + .01)
        trial = replace(original, wear=source | {name: value}, provisional=original.provisional - {name})
        caps = condition.measurement_caps(side, trial)
        return any(metric == "wear" and cap < baseline for (metric, _), cap in caps.items())

    affected = []
    for side, look in looks.items():
        missing = [name for name in condition.CORNERS if look is None or name not in look.confirmed_corners]
        if not missing:
            continue
        # Assess each location without erasing worse possible wear. Check
        # confirmed tips separately so clean provisional sites cannot grant a
        # one-corner allowance. These trials never become measurements.
        original = look or condition.Look(None, "", {}, {}, {})
        confirmed = {name: original.wear[name] for name in original.confirmed_corners}
        sources = (confirmed, original.wear) if original.provisional else (confirmed,)

        if any(lowers_limit(side, original, name, source) for name in missing for source in sources):
            affected.append(side)
    return affected


def combine(faces, precision, looks, centre):
    """Rank capture work by the specific uncertainty another scan could resolve."""
    counts = Counter(c["state"] for f in faces.values() for c in f["corners"].values())
    front = sum(c["state"] == "measured" for c in faces["front"]["corners"].values())
    status = precision["status"]
    sensitive = _sensitive(looks, precision["baseline"])
    if centre is None:
        # A better outer outline cannot manufacture the inner printed frame.
        priority, action = "inspect", "frame"
    elif status == "unavailable":
        priority, action = "first", "front"
    elif status == "borderline":
        priority, action = (("first", "resolution") if precision["action"] == "higher_dpi"
                            else ("inspect", "in_hand"))
    elif status == "limited":
        priority, action = ("first" if sensitive else "next"), "support"
    elif sensitive:
        priority, action = "next", "missing"
    else:
        priority, action = "defer", "none"
    excluded = [side + " " + f["excluded_edge"] for side, f in faces.items() if f["excluded_edge"]]
    advice = ACTIONS[action]
    if excluded and priority in ("first", "next"):
        advice += " Recheck the excluded " + " and ".join(excluded) + (" edges." if len(excluded) > 1 else " edge.")
    return dict(faces=faces, priority=priority, action=action, advice=advice, sensitive=sensitive,
                front_measured=front, projected=counts["projected"], candidates=counts["candidate"],
                unknown=counts["unknown"], measured=counts["measured"])
