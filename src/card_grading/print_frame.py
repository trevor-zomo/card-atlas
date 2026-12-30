"""Read-only detection of printed frames. Keep artwork, physical edges and design assumptions separate."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image, ImageEnhance

from card_grading import centering, condition
from card_grading.rgb import outside_mask

SIDES = ("left", "right", "top", "bottom")


@dataclass(frozen=True)
class _Stroke:
    slope: float
    intercept: float
    support: float
    span: float
    runs: tuple

    def at(self, position):
        return self.slope * position + self.intercept


def _stroke(rows, changes, scale):
    """Vote for a long straight transition. Ignore short runs through lettering and portraits."""
    row, depth = np.nonzero(changes)
    if len(row) < .28 * len(rows):
        return None
    x = rows[row]
    mid = rows.mean()
    radius = max(1, round(1.6 * scale))
    # Allow the printed image to slope relative to the cut even on a deskewed card.
    best = 0
    for slope in np.linspace(-.045, .045, 13):
        projected = np.rint(depth - slope * (x - mid)).astype(int)
        base = projected.min()
        counts = np.bincount(projected - base)
        votes = np.convolve(counts, np.ones(2 * radius + 1), mode="full")
        peak = votes.argmax()
        if votes[peak] > best:
            best = votes[peak]
            use = np.abs(projected - (peak + base - radius)) <= radius
    if best < .28 * len(rows):
        return None
    for _ in range(2):
        if len(np.unique(row[use])) < .25 * len(rows):
            return None
        m, b = condition._line(x[use], depth[use], 10)
        error = np.abs(depth - (m * x + b))
        # A scan line may vote at most once, even across closely spaced stripes.
        nearest = np.full(len(rows), np.inf)
        np.minimum.at(nearest, row, error)
        use = (error == nearest[row]) & (error <= max(1.5, 2 * scale))
    if abs(m) > .05 or not use.any():
        return None
    hits = np.unique(row[use])
    groups = np.split(hits, np.flatnonzero(np.diff(hits) > 4) + 1)
    runs = tuple((int(rows[g[0]]), int(rows[g[-1]])) for g in groups if len(g) >= 6)
    return _Stroke(m, b, len(hits) / len(rows), float(np.ptp(x[use]) / np.ptp(rows)), runs)


def _strips(rgb):
    depth = min(rgb.shape[:2])
    scale = depth / 700
    crops = {}
    for side, pixels in zip(SIDES, (rgb, rgb[:, ::-1], rgb.swapaxes(0, 1), rgb[::-1].swapaxes(0, 1)), strict=True):
        length, width = pixels.shape[:2]
        rows = np.linspace(.12 * length, .88 * length, 161, dtype=int)
        crops[side] = rows, pixels[rows, :round(.33 * width)].astype(np.int16)
    return crops, scale


def _style(strips, scale):
    # Vote near the stock, outside the frame. Exclude the center of the design.
    ring = np.concatenate([v[:, round(21 * scale):round(31 * scale)].reshape(-1, 3)
                           for _, v in strips.values()])
    if ((ring.max(axis=1) <= 90) & (np.ptp(ring, axis=1) < 17)).mean() > .42:
        return "black"
    if ((ring.min(axis=1) >= 175) & (np.ptp(ring, axis=1) < 43)).mean() > .65:
        return "plain"
    return "color"


def _profile(rows, rgb, scale, kind):
    hi, lo = rgb.max(axis=2), rgb.min(axis=2)
    chroma = hi - lo
    if kind == "plain":
        stock = np.median(rgb[:, round(20 * scale):round(30 * scale)], axis=(0, 1))
        paper = np.abs(rgb - stock).max(axis=2) <= centering.COLOR_TOLERANCE
        target = ~paper
        border = paper
    else:
        if kind == "black":
            paper = (hi < centering.DARK_BORDER_MAX) & (chroma < centering.CARD_COLOUR)
            border = paper
        else:
            paper = ((chroma > centering.CARD_COLOUR) | (hi < centering.CARD_DARK)) & (hi >= centering.FILL_DARK)
            # Burgundy ink can be darker than the fill cutoff.
            paper |= (hi < 90) & (chroma > 13)
            border = (hi < 140) | (chroma > 30)
        # The bright ink can be aged or locally shaded. Require a neutral stroke
        # just inside a darker or saturated border, with more than one bright pixel.
        neutral = (chroma < 50) & (rgb[:, :, 2] - rgb[:, :, 0] < 13)
        level = np.clip(np.percentile(lo, 96) - 30, 163, 195)
        target = neutral & (lo >= level)

    step = max(1, round(1.2 * scale))
    prior = max(3, round(5 * scale))

    # Measure the outside separately. A white letter near a title must not move the cut.
    cap = round(55 * scale)
    start = paper[:, :cap].mean(axis=0) >= .5
    # A black wedge (including JPEG-ringed black fill) followed by a visible
    # neutral band before the white rule is warp fill. Otherwise a black border
    # touching the scan and fill can be indistinguishable.
    if kind == "black" and (hi[:, 0] < centering.FILL_DARK).mean() >= .3:
        backing = (lo[:, :cap] >= centering.DARK_BACKING_MIN) & (chroma[:, :cap] < centering.CARD_COLOUR)
        clean = backing & ~target[:, :cap]
        visible = (clean.mean(axis=0) >= .5) & (
            np.maximum(clean[:30].mean(axis=0), clean[-30:].mean(axis=0)) >= .5
        )
        rule_mask = target[:, :cap].mean(axis=0) >= centering.DARK_SIDE_WHITE_FRACTION
        rule = np.flatnonzero(rule_mask[:-1] & rule_mask[1:]) if len(rule_mask) >= 2 else np.empty(0, int)
        visible[min(round(20 * scale), int(rule[0])) if rule.size else round(20 * scale):] = False
        if visible.any():
            start[:visible.argmax() + 1] = False
    edge = int(start.argmax()) if start.any() else None
    if kind == "color" and edge:
        # Step back contiguously across white/cream header lettering flanked by coloured border.
        flanked = (
            ((paper | target)[:, :edge].mean(axis=0) >= .5)
            & (paper[:30, :edge].mean(axis=0) >= .2)
            & (paper[-30:, :edge].mean(axis=0) >= .2)
        )
        while edge > 0 and flanked[edge - 1]:
            edge -= 1
    # Ignore bright scanner backing near the outer edge and look past the
    # narrow white strip of another card on a severely shifted print.
    def fit(mask, outside):
        change = mask & np.roll(mask, -step, axis=1) & ~np.roll(mask, 1, axis=1)
        change &= outside
        change[:, :max(2 * prior, (edge or 0) + round((3 if kind == "black" else 14) * scale))] = False
        change[:, -step:] = False
        return _stroke(rows, change, scale)

    line = fit(target, np.roll(border, prior, axis=1) | np.roll(border, 2 * prior, axis=1))
    if kind == "color" and (not line or line.support < .65):
        # Some lines are yellow, or separate the border from a pastel checklist.
        # Require a real color step across the boundary and broad agreement.
        pastel = (lo > 158) & (hi >= 200) & (chroma < 85)
        yellow = (rgb[:, :, 0] > 190) & (rgb[:, :, 1] > 182) & (rgb[:, :, 2] < 155)
        contrast = np.abs(rgb - np.roll(rgb, prior, axis=1)).max(axis=2)
        alternate = fit(pastel | yellow, contrast > 55)
        if alternate and alternate.support >= .55 and (not line or alternate.support > line.support):
            line = alternate
    return line, edge


def _detect(rgb, stock=False):
    strips, scale = _strips(rgb)
    kind = "plain" if stock else _style(strips, scale)
    profiles = {s: _profile(*strip, scale, kind) for s, strip in strips.items()}
    return kind, profiles


def _ink_split(rgb, lines, edges):
    """Locate the two-color seam relative to the picture, independent of the cut.

    On the portrait design the header ink continues past the middle of the
    photograph. The wider outside margin can be the wrong end on a miscut.
    """
    h, w = rgb.shape[:2]
    positions = []
    for side, axis in (("left", rgb), ("right", rgb[:, ::-1])):
        edge, frame = edges[side], lines[side].at(h / 2)
        if frame - edge < 7:
            continue
        lo, hi = (round(edge + (frame - edge) * p) for p in (.35, .70))
        strip = np.median(axis[:, lo:hi], axis=1)
        a, b = [np.median(strip[int(h * (p - .04)):int(h * (p + .04))], axis=0) for p in (.15, .85)]
        if np.max(np.abs(a - b)) < 45:
            continue
        da, db = (np.max(np.abs(strip - c), axis=1) for c in (a, b))
        if (np.minimum(da, db) < 45).mean() < .74:
            continue
        # Find the single split minimizing the number of out-of-place rows.
        first = da < db
        seam = int(np.argmin(np.cumsum(~first) - np.cumsum(first))) + 1
        if first[:seam].sum() + (~first[seam:]).sum() >= .88 * h:
            top = lines["top"].at(w / 2)
            positions.append((seam - top) / (h - lines["bottom"].at(w / 2) - top))
    if not positions or np.ptp(positions) > .055:
        return None
    return float(np.median(positions))


def _layout(rgb, kind, lines, edges, widths):
    """Only assign an intended offset to a design with a known reference."""
    h, w = rgb.shape[:2]
    sides = (widths["left"] + widths["right"]) / w
    ends = (widths["top"] + widths["bottom"]) / h
    if kind == "plain":
        if .055 <= sides <= .15 and .035 <= ends <= .115:
            return "plain", .5
        return "other", None
    if w > h:
        # Both horizontal strokes break at the central gutter of a paired portrait.
        split = all(any(a < .35 * w < b < .49 * w for a, b in lines[s].runs) and
                    any(.51 * w < a < .65 * w < b for a, b in lines[s].runs) for s in ("top", "bottom"))
        return ("panels" if split else "landscape"), None
    if kind == "black":
        if .053 <= sides <= .086 and .195 <= ends <= .252:
            share = centering.DARK_FRAMED_TOP_SHARE
            if max(widths["top"], widths["bottom"]) >= .72 * ends * h:
                return "black", share if widths["top"] > widths["bottom"] else 1 - share
        return "other", None
    if .09 <= sides <= .14 and .211 <= ends <= .266:
        seam = _ink_split(rgb, lines, edges)
        if seam is not None and .54 <= seam <= .70:
            return "color", centering.FRAMED_TOP_SHARE
        if seam is not None and .30 <= seam <= .46:
            return "color", 1 - centering.FRAMED_TOP_SHARE
    return "other", None


def _estimate(widths, layout, share, start):
    """Use the same one-edge reconstruction and asymmetric ratios as the grader."""
    values = widths.copy()
    inferred = ""
    if start and layout in ("color", "black"):
        sides, ends = values["left"] + values["right"], values["top"] + values["bottom"]
        ratio = centering.FRAMED_SIDES_TO_ENDS if layout == "color" else centering.DARK_FRAMED_SIDES_TO_ENDS
        extra = ratio * ends - sides if start in ("left", "right") else sides / ratio - ends
        if extra > 0:
            inferred = start
            values[start] += extra
    return centering.Centering(*(round(values[s]) for s in SIDES), top_share=share, made_up=inferred)


def _paths(lines, size, plan):
    """Map only supported stretches of each stroke back to source pixel coordinates."""
    w, h = size
    paths = {}
    for side, line in lines.items():
        def point(along, side=side, line=line):
            depth = line.at(along)
            if side in ("right", "bottom"):
                depth = (w if side == "right" else h) - depth
            x, y = (depth, along + .5) if side in ("left", "right") else (along + .5, depth)
            return plan.source_point(x, y) if plan else [round(x, 2), round(y, 2)]
        paths[side] = [[point(a), point(b)] for a, b in line.runs]
    return paths


def _frame_size(w, h):
    return min(w, h) >= 240 and .58 <= min(w, h) / max(w, h) <= .89


def inspect(image, plan=None, candidates=()):
    """Find a coherent printed rectangle without consulting the catalogue or original ratios."""
    aligned = plan.apply(image) if plan else image
    if not _frame_size(*aligned.size):
        return {"status": "unresolved", "reason": "size"}
    return _inspect(np.asarray(aligned.convert("RGB")), plan, candidates)


def _inspect(rgb, plan, candidates, *, stock=False):
    h, w = rgb.shape[:2]
    kind, profiles = _detect(rgb, stock)
    # A plain ink transition is less specific than a printed rule. Require
    # broad support on every stroke when using it to question a plain border.
    support = 1 - centering.MAX_BORDER_NOISE if stock else .4
    lines = {s: line for s, (line, _) in profiles.items() if line and line.support >= support
             and line.span >= .55 and line.runs}
    edges = {s: edge for s, (_, edge) in profiles.items()}
    result = dict(status="unresolved", reason="incomplete", kind=kind,
                  support={s: round(100 * line.support) for s, line in lines.items()})
    if len(lines) < 4:
        return result
    # Measured in inward distances, the slopes have opposite signs on opposing edges.
    a, b, c, d = (lines[s].slope for s in SIDES)
    if np.ptp([a, -b, -c, d]) > .021:
        return result | {"reason": "skew"}
    positions = {s: line.at((h if s in ("left", "right") else w) / 2) for s, line in lines.items()}
    if not (.65 * w < w - positions["left"] - positions["right"] < .965 * w and
            .65 * h < h - positions["top"] - positions["bottom"] < .965 * h):
        return result | {"reason": "extent"}
    widths = {s: positions[s] - edge for s, edge in edges.items() if edge is not None}
    if len(widths) < 4 or min(widths.values()) <= 0:
        return result | {"reason": "stock"}
    layout, share = _layout(rgb, kind, lines, edges, widths)
    uncertain = [s for s in SIDES if edges[s] < 1 or s in candidates]
    result.update(layout=layout, paths=_paths(lines, (w, h), plan), uncertain=uncertain,
                  positions={s: round(p, 2) for s, p in positions.items()},
                  margins={s: round(v, 2) for s, v in widths.items()},
                  status="frame", reason="design", inferred=None)
    if share is None:
        return result
    if len(candidates) > 1:
        return result | {"reason": "feed"}
    start = candidates[0] if candidates else ""
    if layout in ("black", "color") and start and centering.frame_backing(rgb, start, edges[start]):
        start = ""
    estimate = _estimate(widths, layout, share, start)
    result.update(status="provisional", reason=None, inferred=estimate.made_up or None,
                  borders=[getattr(estimate, side) for side in SIDES],
                  left_right=estimate.left_right, top_bottom=estimate.top_bottom,
                  worst=round(estimate.worst, 3), top_share=round(share, 3))
    return result


_OPPOSITE = dict(left="right", right="left", top="bottom", bottom="top")


def _variants(image, candidates):
    for name, factor in (("softer", .95), ("stronger", 1.05)):
        yield name, ImageEnhance.Contrast(image).enhance(factor), candidates
    smaller = tuple(round(n * .9) for n in image.size)
    yield "reduced", image.resize(smaller, Image.Resampling.LANCZOS), candidates
    yield "inverted", image.transpose(Image.Transpose.ROTATE_180), tuple(_OPPOSITE[s] for s in candidates)


def _compare(original, trial, size, changed, invert):
    """Check signed axes separately. A flipped offset can have the same worst share."""
    if "paths" not in trial:
        return {"frame": False, "centering": False}
    delta = []
    for side in SIDES:
        axis = 0 if side in SIDES[:2] else 1
        other = _OPPOSITE[side] if invert else side
        scale = size[axis] / changed[axis]
        delta.append(abs(original["positions"][side] - trial["positions"][other] * scale))
    frame = max(delta) <= .006 * min(size) and trial["kind"] == original["kind"]
    result = dict(frame=frame, centering=False, max_px=round(max(delta), 2))
    if frame and original["status"] == trial["status"] == "provisional" and original["layout"] == trial["layout"]:
        shifts = []
        for key in ("left_right", "top_bottom"):
            ref = int(original[key].split("/")[0])
            value = int(trial[key].split("/")[int(invert)])
            shifts.append(abs(ref - value))
        result.update(centering=max(shifts) <= 3, shift=max(shifts))
    return result


def review(image, plan=None, candidates=()):
    """Validate new frame candidates before displaying them. Never replace measured ratios."""
    return _review(image, plan, candidates, inspect(image, plan, candidates))


def _review(image, plan, candidates, initial, *, stock=False):
    if "paths" not in initial:
        return initial
    aligned = (plan.apply(image) if plan else image).convert("RGB")
    checks = {}
    for name, variant, feed in _variants(aligned, candidates):
        trial = _inspect(np.asarray(variant), None, feed, stock=stock) if _frame_size(*variant.size) else {}
        checks[name] = _compare(initial, trial, aligned.size, variant.size, name == "inverted")
    if not all(c["frame"] for c in checks.values()):
        return dict(status="unresolved", kind=initial["kind"], reason="unstable", checks=checks,
                    support=initial["support"])
    initial["checks"] = checks
    if initial["status"] == "provisional" and not all(c["centering"] for c in checks.values()):
        for key in ("left_right", "top_bottom", "top_share", "worst", "borders"):
            initial.pop(key)
        initial.update(status="frame", reason="variation", inferred=None)
    return initial


def black_landmark_conflict(rgb, reference):
    """Check the visible rule in the original aligned pixels. Never supply an alternate ratio."""
    h, w = rgb.shape[:2]
    if not _frame_size(w, h):
        return False
    check = _inspect(rgb, None, ())
    if check.get("kind") != "black" or "margins" not in check:
        return False
    for side, width in check["margins"].items():
        extent = w if side in ("left", "right") else h
        measured = getattr(reference, side)
        # A clipped edge may really be wider. Only question a reconstruction when
        # its rule lies beyond the entire search for a frame on this axis.
        if side == reference.made_up and measured <= centering.FRAME_SEARCH_FRACTION * extent:
            continue
        # Even a severe miscut can agree with the print. Require a gap larger than
        # the entire search for the stock edge and four stable strokes.
        if abs(measured - width) > centering.MAX_SURROUND_FRACTION * extent:
            return "margins" in _review(Image.fromarray(rgb), None, (), check)
    return False


def _native_strokes(rgb, colour, side, start, end, scale):
    """Check ink missed when wide spacing between probes merges distinct marks."""
    along = rgb if side in ("left", "right") else rgb.swapaxes(0, 1)
    if side in ("right", "bottom"):
        along = along[:, ::-1]
    # Use every sample from the same central band as the plain border reader.
    lo, hi = int(.2 * len(along)), int(.8 * len(along))
    rows = np.arange(lo, hi)
    ink = outside_mask(along[lo:hi, start:end], colour, centering.COLOR_TOLERANCE) != 0
    span = centering.MIN_BORDER_LINES
    first = ink[:, :span]
    if not centering.MAX_BORDER_NOISE < (~first).mean(axis=0).min() <= 1 - centering.PICTURE_FRACTION:
        return False
    title = _stroke(rows, first, scale)
    if not title:
        return False
    depth = np.logical_and.accumulate(ink[:, span - 1:], axis=1).sum(axis=1)
    # A flanked upright and a separate cap that narrows to one stem must
    # end on the same baseline. Ignore fragments touching the sampling limits.
    uprights, stems = [], []
    for i, (a, b) in enumerate(title.runs):
        if a <= lo or b >= hi - 1:
            continue
        section = depth[a - lo:b - lo + 1]
        tall = np.flatnonzero(section > b - a)
        if len(tall) == len(section) and 0 < i < len(title.runs) - 1:
            uprights.append(np.median(section))
        elif len(tall) >= span and np.median(section) < b - a and tall[-1] - tall[0] + 1 == len(tall):
            stems.append(np.median(section[tall]))
    return any(abs(a - b) <= span for a in uprights for b in stems)


def _crossings(shape):
    """Count distinct ink runs across a shape near its midpoint."""
    span = centering.MIN_BORDER_LINES
    mid = (len(shape) - span) // 2
    across = shape[mid:mid + span]
    tracks = (across[:, 0] != 0) + (across[:, 1:] > across[:, :-1]).sum(axis=1)
    return int(np.median(tracks))


def _open_marks(pixels, colour, border, end):
    """Check whether a row of detached, open shapes accounts for the measured picture onset."""
    span = centering.MIN_BORDER_LINES
    width = pixels.shape[1]
    middle = slice(int(.2 * width), int(.8 * width))
    ink = outside_mask(pixels, colour, centering.COLOR_TOLERANCE)
    mark = centering._plain_border((ink[:, middle] != 0).mean(axis=1))
    tolerance = .006 * min(pixels.shape[:2])  # Same registration tolerance as _compare.
    if not mark or abs(mark[0] - border) > tolerance or mark[1] >= end:
        return False
    start = mark[1]
    remaining = ink[start].copy()
    # Fill enclosed holes so that hollow boxes count as closed panels.
    contours, _ = cv2.findContours(ink[:end], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    marks = []
    sections = set()
    depth = max(span, round(len(pixels) * centering.MIN_BORDER_FRACTION))
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (x >= middle.stop or x + w <= middle.start or not y <= start < y + h
                or x == 0 or x + w == width or y < span or y + h + span > end
                or min(w, h) < depth):
            continue
        # Require an opening larger than the allowed noise fraction of the outline.
        hull = cv2.contourArea(cv2.convexHull(contour))
        if cv2.contourArea(contour) >= hull * (1 - centering.MAX_BORDER_NOISE):
            continue
        shape = np.zeros((h, w), np.uint8)
        cv2.drawContours(shape, [contour], -1, 255, cv2.FILLED, offset=(-x, -y))
        lo, hi = max(x, middle.start), min(x + w, middle.stop)
        line = shape[start - y, lo - x:hi - x]
        if not (line & ink[start, lo:hi]).any():
            continue
        remaining[lo:hi] &= ~line
        sections.add((_crossings(shape), _crossings(shape.T)))
        marks.append((y, y + h, w))
    # Require three distinct open shapes. Alternating trim can have two.
    if len(sections) < 3 or not any(1 in section for section in sections):
        return False
    # Require aligned marks whose widths differ beyond registration noise.
    tops, bottoms, widths = zip(*marks, strict=True)
    if np.ptp(tops) > span or np.ptp(bottoms) > span or np.ptp(widths) <= tolerance:
        return False
    before, after = min(tops), max(bottoms)
    if ((ink[before - span:before, middle] != 0).mean(axis=1).max() > centering.MAX_BORDER_NOISE
            or (ink[after:after + span, middle] != 0).mean(axis=1).max() > centering.MAX_BORDER_NOISE):
        return False
    # With those marks excluded, even the chosen row must look like stock.
    return bool((remaining[middle] != 0).mean() <= centering.MAX_BORDER_NOISE)


def _detached_line(rgb, colour, side, border, end):
    """Check the marks themselves for stability, without selecting a deeper frame."""
    pixels = rgb if side in ("top", "bottom") else rgb.swapaxes(0, 1)
    if side in ("right", "bottom"):
        pixels = pixels[::-1]
    if not _open_marks(pixels, colour, border, end):
        return False
    for name, trial, _ in _variants(Image.fromarray(pixels), ()):
        values = np.asarray(trial)
        if name == "inverted":
            values = values[::-1]
        factor = len(values) / len(pixels)
        sample, plain = centering.BorderAnalysis(values).sample
        if not plain or not _open_marks(values, sample, border * factor, round(end * factor)):
            return False
    return True


def stock_landmark_conflict(rgb, reference, colour):
    """Check a plain reading against long ink transitions, including fine or dim rules."""
    h, w = rgb.shape[:2]
    if not _frame_size(w, h):
        return False
    check = _inspect(rgb, None, (), stock=True)
    if "margins" not in check:
        return False

    # Require one displaced side of an otherwise matching rectangle. A wide or
    # uneven margin alone gives no reason to dispute the measured picture.
    displaced = {}
    for side, margin in check["margins"].items():
        axis = w if side in ("left", "right") else h
        delta = margin - getattr(reference, side)
        if abs(delta) >= max(centering.MIN_BORDER_LINES, round(axis * centering.MIN_BORDER_FRACTION)):
            displaced[side] = delta
    if len(displaced) != 1:
        return False
    side, delta = displaced.popitem()
    if delta <= 0:
        return False

    # A title can cross the picture threshold, then give way to the same
    # stock again before the actual frame. Check for both changes in order.
    strips, scale = _strips(rgb)
    rows, strip = strips[side]
    ink = np.abs(strip - colour).max(axis=2) > centering.COLOR_TOLERANCE
    paper = (~ink).mean(axis=0)
    end = round(check["positions"][side])
    start = round(end - delta)
    span = centering.MIN_BORDER_LINES
    returned = paper[start + span:end] >= 1 - centering.MAX_BORDER_NOISE
    if len(returned) < span or np.convolve(returned, np.ones(span), mode="valid").max() < span:
        return False
    # An uninterrupted outer line may be the genuine edge of a multi-panel design.
    onset = paper[start:start + span].min()
    if colour.max() >= centering.CARD_DARK:
        # An unstable inner rectangle cannot supply a ratio. Independently
        # check if detached ink alone accounts for the original border.
        if _detached_line(rgb, colour, side, getattr(reference, side), end):
            return True
        # On pale stock the top of a multi-panel design may have gaps.
        # Look for an upright mark flanked by distinct ink on both sides.
        length = h if side in ("left", "right") else w
        middle = (rows >= .2 * length) & (rows < .8 * length)
        first = ink[:, start:start + span]
        onset = (~first[middle]).mean(axis=0).min()
        title = _stroke(rows, first, scale)
        depth = np.logical_and.accumulate(ink[:, start + span - 1:end], axis=1).sum(axis=1)
        tall = title and any(depth[(rows >= a) & (rows <= b)].max() > b - a for a, b in title.runs[1:-1])
        if not tall or not centering.MAX_BORDER_NOISE < onset <= 1 - centering.PICTURE_FRACTION:
            if not _native_strokes(rgb, colour, side, start, end, scale):
                return False
    elif not centering.MAX_BORDER_NOISE < onset <= 1 - centering.PICTURE_FRACTION:
        return False
    return "margins" in _review(Image.fromarray(rgb), None, (), check, stock=True)


def check_front(image, plan, candidates, reference):
    """Keep established measurements. Flag conflicting header orientation for inspection."""
    if reference is None:
        return review(image, plan, candidates)
    if reference.landmark_conflict:
        return {"status": "unresolved", "reason": "landmark", "conflict": True}
    offset = centering.FRAMED_TOP_SHARE - .5
    if np.isclose(abs(reference.top_share - .5), offset):
        return _header_conflict(image, plan, candidates, reference.top_share)
    if not np.isclose(abs(reference.left_share - .5), offset):
        return None
    # Match the design axes used by _measure_frame without treating every
    # landscape design (for example, two portraits) as an upright header.
    aligned = plan.apply(image) if plan else image
    portrait = aligned.transpose(Image.Transpose.ROTATE_90)
    edges = tuple(centering.portrait_edge(edge) for edge in candidates)
    if not _header_conflict(portrait, None, edges, 1 - reference.left_share):
        return None
    # The portrait check can veto a measurement. Its paths and ratios must
    # never be displayed over the sideways source.
    original = inspect(image, plan, candidates)
    return original | {"status": "unresolved", "reason": "landmark", "conflict": True}


def _header_conflict(image, plan, candidates, expected):
    # A feed tie prevents inferring an edge. It does not prevent checking
    # which end of the printed frame contains the header. Use the latter
    # only to veto a conflicting reading, never to supply a replacement.
    trial = () if len(candidates) > 1 else candidates
    check = inspect(image, plan, trial)
    if (check.get("layout") != "color"
            or (check.get("top_share", expected) > .5) == (expected > .5)):
        return None
    checked = _review(image, plan, trial, check)
    if checked["status"] == "provisional" and (expected > .5) != (checked["top_share"] > .5):
        if len(candidates) > 1:
            return inspect(image, plan, candidates) | {"status": "unresolved", "reason": "landmark", "conflict": True}
        checked["conflict"] = True
        return checked
    return None
