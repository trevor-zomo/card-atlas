"""Inspect line-shaped marks on both sides of a scan. Never change a grade.

All geometric tests use the saved image axes at 300 dpi. The reflection must
come from the existing duplex check, independently of the lines under test.
"""

from __future__ import annotations

import base64
from collections.abc import Iterable

import cv2
import numpy as np
from PIL import Image

from card_grading import surface

PX = 300 / 25.4
MAX_LINES = 8


def gray(image, dpi):
    a = np.asarray(image.convert("L"))
    if dpi != 300:
        a = cv2.resize(a, None, fx=300 / dpi, fy=300 / dpi, interpolation=cv2.INTER_AREA)
    return a


def _ridge(g, axial, diagonal):
    ridge = np.zeros_like(g)
    for dx, dy in ((axial, 0), (0, axial), (diagonal, diagonal), (diagonal, -diagonal)):
        side = np.maximum(np.roll(g, (dy, dx), axis=(0, 1)), np.roll(g, (-dy, -dx), axis=(0, 1)))
        np.maximum(ridge, cv2.subtract(g, side), out=ridge)
    return ridge


def _segments(g):
    """Narrow highlights running across the design, including the border.

    Retain slanted strokes near corners, but require a longer path across
    changing tones inside the photo. A uniform rule is weak evidence.
    """
    h, w = g.shape
    binary = (_ridge(g, 3, 2) >= 23).astype(np.uint8)
    binary[:6] = binary[-6:] = binary[:, :6] = binary[:, -6:] = 0
    lines = cv2.HoughLinesP(binary, 1, np.pi / 360, 29, minLineLength=24, maxLineGap=4)
    if lines is None:
        return
    lines = lines.reshape(-1, 4)
    length = np.hypot(lines[:, 2] - lines[:, 0], lines[:, 3] - lines[:, 1])
    order = np.argsort(-length)[:110]
    x, y, u, v = lines[order].T
    size = length[order]
    dx, dy = (u - x) / size, (v - y) / size
    # One profile across the stroke at each of 64 positions along it.
    a, b = np.linspace(x, u, 64).T, np.linspace(y, v, 64).T
    normal = np.arange(-5, 6)[:, None, None]
    xx = np.rint(a - normal * dy[:, None]).astype(int)
    yy = np.rint(b + normal * dx[:, None]).astype(int)
    data = g[yy, xx]
    left, right = np.median(data[:3], axis=0), np.median(data[-3:], axis=0)
    peak = data[4:7].max(axis=0)
    good = (peak - np.maximum(left, right) >= 19) & (np.abs(left - right) < 85)
    near = np.minimum.reduce((a, w - a, b, h - b))
    for j in np.flatnonzero((good.mean(axis=1) >= .67) & (size >= 33)):
        loc = near[j]
        slant = min(abs(dx[j]), abs(dy[j]))
        edge = loc.min() < 3.2 * PX and np.ptp(loc) > 1.3 * PX and slant > .045
        hit = good[j]
        levels = peak[j, hit]
        background = (left[j, hit] + right[j, hit]) / 2
        # A long hairline can stay bright even as the underlying photo changes.
        # For that case require a continuous diagonal across contrasting tones.
        uniform = (levels >= 242).mean() > .65 or levels.std() < (9 if edge else 13)
        spread = np.ptp(np.percentile(background, [10, 90]))
        if loc.max() < 21:
            continue
        if uniform:
            if size[j] < 12 * PX or slant <= .07 or spread < 55:
                continue
            # Independent rounding of x and y can skip a one-pixel diagonal.
            x0, y0 = xx[5, j], yy[5, j]
            peak3 = np.maximum.reduce([g[y0 + dy, x0 + dx] for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
            if (peak3 - np.maximum(left[j], right[j]) >= 19).mean() < .90:
                continue
        if not edge and (loc.min() < 15 or size[j] < 5.8 * PX or hit.mean() < .76 or spread < 44):
            continue
        p = lines[order[j]].reshape(2, 2)
        # Each endpoint near a different edge suggests a fold across the tip.
        distances = np.column_stack((p, [w, h] - p))
        corner = edge and distances.min(axis=1).max() < 3.2 * PX and len(set(distances.argmin(axis=1))) == 2
        yield p, ("corner" if corner else "edge" if edge else "photo")


def _overlaps(p, q):
    """Suppress a second detection of the same path, including reversed endpoints."""
    u, v = sorted((p, q), key=lambda z: np.linalg.norm(z[1] - z[0]))
    direction = v[1] - v[0]
    direction = direction / np.linalg.norm(direction)
    along = (u - v[0]) @ direction
    normal = (u - v[0]) @ [-direction[1], direction[0]]
    return (np.max(np.abs(normal)) < 5 and along.max() >= 0
            and along.min() <= np.linalg.norm(v[1] - v[0]))


def _diagonals(g):
    """Relax the front contrast requirement only for a separate two-face test."""
    blur = cv2.GaussianBlur(g, (3, 3), .7)
    mask = (_ridge(blur, 4, 3) >= 17).astype(np.uint8)
    mask[:16] = mask[-16:] = mask[:, :16] = mask[:, -16:] = 0
    hough = cv2.HoughLinesP(mask, 1, np.pi / 360, 58, minLineLength=85, maxLineGap=14)
    if hough is None:
        return
    segments = hough.reshape(-1, 4)
    lengths = np.linalg.norm(segments[:, :2] - segments[:, 2:], axis=1)
    for j in np.argsort(-lengths)[:35]:
        p = segments[j].reshape(2, 2)
        dx, dy = (p[1] - p[0]) / lengths[j]
        if min(abs(dx), abs(dy)) < .11 or lengths[j] < 103:
            continue
        x, y = np.linspace(*p, round(lengths[j])).T
        offset = np.arange(-6, 7)[:, None]
        strip = blur[np.rint(y + offset * dx).astype(int), np.rint(x - offset * dy).astype(int)]
        peak = strip[5:8].max(axis=0)
        left, right = strip[:3].mean(axis=0), strip[-3:].mean(axis=0)
        good = (peak - np.maximum(left, right) >= 14) & (np.abs(left - right) < 90)
        if good.mean() >= .47 and all(t.mean() >= .24 for t in np.array_split(good, 4)):
            yield p.astype(float)


def _extend(g, a, b):
    """Follow a ridge beyond b across a short gap in the print, up to 32 mm."""
    dx, dy = (b - a) / np.linalg.norm(b - a)
    distance = np.arange(1, round(32 * PX) + 1)
    slope = np.linspace(-.105, .105, 15)[:, None]
    off = np.arange(-5, 6)[:, None, None] + distance * slope
    u = b[0] + distance * dx - dy * off
    v = b[1] + distance * dy + dx * off
    coords = [z.reshape(-1, len(distance)).astype("f") for z in (u, v)]
    data = cv2.remap(g, *coords, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).reshape(u.shape)
    mid = data[4:7].max(axis=0)
    left, right = np.median(data[:3], axis=0), np.median(data[-3:], axis=0)
    ok = ((mid - np.maximum(left, right) > 18) & (np.abs(left - right) < 95) & (mid > 48)
          & (u[5] >= 6) & (u[5] < g.shape[1] - 6) & (v[5] >= 6) & (v[5] < g.shape[0] - 6))
    cum = ok.cumsum(axis=1)
    # Stop a direction permanently at the first unsupported 2 mm window.
    stop = (cum[:, 24:] - cum[:, :-24] < 7).cumsum(axis=1) > 0
    paths, ends = np.nonzero(ok[:, 24:] & (cum[:, 24:] / distance[24:] >= .53) & ~stop)
    if not len(paths):
        return b
    ends += 24
    j = np.argmax(ends + cum[paths, ends] * .3)
    return np.array([u[5, paths[j], ends[j]], v[5, paths[j], ends[j]]])


def _paths(g, dpi, report):
    found = []
    # Include previously detected lines, even where a white printed frame
    # breaks the highlight in two. Their points use the deskewed grid.
    transform = np.asarray(report.get("matrix", [1, 0, 0, 0, 1, 0])).reshape(2, 3)
    for entry in report.get("ink", {}).get("edges", {}).values():
        line = entry.get("wear", {}).get("line")
        if line:
            p = np.asarray([line["start"], line["end"]])
            p = (p @ transform[:, :2].T + transform[:, 2]) * (300 / dpi)
            if not any(_overlaps(p, q) for q, *_ in found):
                found.append((p, "corner" if line["region"] == "corner" else "edge", line.get("sensitive", False)))
    for p, kind in _segments(g):
        if not any(_overlaps(p, q) for q, *_ in found):
            found.append((p.astype(float), kind, False))
    return sorted(found, key=lambda v: v[1] == "photo")[:MAX_LINES]


def _mapping(pair, dpi, name):
    option = pair["options"][name]
    matrix = np.asarray(option["matrix"], dtype=float).reshape(2, 2)
    f, b = (pair["faces"][k] for k in ("front", "back"))
    # Return the reflection to the original scan axes on each side.
    a, c = (np.asarray(face["matrix"]).reshape(2, 3)[:, :2] for face in (f, b))
    matrix = c @ matrix @ a.T
    offsets = []
    for key, match in option["pairs"].items():
        left, right = f["corners"][key], b["corners"][match["back"]]
        if left["point"] is not None and right["point"] is not None:
            offsets.append((right["point"] - matrix @ left["point"]) * (300 / dpi))
    if not offsets:
        return None
    offset = np.median(offsets, axis=0)
    if np.max(np.linalg.norm(offsets - offset, axis=1)) > .75 * PX:
        return None
    return matrix, offset, len(offsets)


def register(pair, dpi):
    """Map front to back using corresponding physical tips, never the strongest mark."""
    name = pair.get("suggested")
    if not name or name not in pair.get("options", {}) or pair.get("status") not in (
            "edges", "edges_and_feed", "feed", "load"):
        return None
    return _mapping(pair, dpi, name)


def _reverse_test(g, points):
    """Compare one fixed path to nearby parallel controls on the other face.

    Allow a single offset of up to 0.5 mm. Do not tune the angle or shift
    individual image samples to follow printed text.
    """
    a, b = points
    size = np.linalg.norm(b - a)
    if size < 30:
        return None
    dx, dy = (b - a) / size
    u, v = np.linspace(a, b, round(size)).T
    valid = (u >= 10) & (v >= 10) & (u < g.shape[1] - 10) & (v < g.shape[0] - 10)
    if valid.sum() < 28 or valid.mean() < .72:
        return None
    offsets = np.arange(-45, 46)[:, None]
    xx, yy = u[valid] - dy * offsets, v[valid] + dx * offsets
    field = cv2.remap(g, xx.astype("f"), yy.astype("f"), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    field = cv2.GaussianBlur(field.astype("f"), (5, 3), 0)
    left, right = field[3:-9], field[9:-3]
    center = field[6:-6]
    near = np.arange(-39, 40)
    supported = (xx[6:-6] >= 4) & (xx[6:-6] < g.shape[1] - 4) & (yy[6:-6] >= 4) & (yy[6:-6] < g.shape[0] - 4)
    controls = (np.abs(near) >= 15) & (supported.mean(axis=1) >= .85)
    if controls.sum() < 12:
        return None
    best = None
    for polarity, ridge in (("light", center - np.maximum(left, right)), ("dark", np.minimum(left, right) - center)):
        hits = (ridge >= 9) & supported
        scores = hits.mean(axis=1)
        index = int(np.argmax(np.where(np.abs(near) <= 6, scores, -1)))
        rate = scores[index]
        control = float(scores[controls].max())
        spans = min(part.mean() for part in np.array_split(hits[index], 3))
        matched = bool(rate >= .56 and rate - control >= .18 and spans >= .30)
        result = {"matched": matched, "support": round(float(rate), 3), "control": round(control, 3),
                  "offset_mm": round(int(near[index]) / PX, 2), "polarity": polarity}
        if best is None or (matched, rate) > (best["matched"], best["support"]):
            best = result
    return best


def _compare_copy(g, other, points):
    """Look for the highlight at the corresponding print location in a separate copy."""
    a, b = points
    length = np.linalg.norm(b - a)
    dx, dy = (b - a) / length
    u, v = np.linspace(a, b, round(length)).T
    keep = (u >= 14) & (v >= 14) & (u < g.shape[1] - 14) & (v < g.shape[0] - 14)
    if keep.sum() < 25:
        return "unclear"
    across = np.arange(-1, 2)[:, None]
    x = np.rint(u[keep] - dy * across).astype(int)
    y = np.rint(v[keep] + dx * across).astype(int)
    indices = g[y, x].argmax(axis=0), np.arange(x.shape[1])
    return surface._compare(g, other, (x[indices], y[indices]))


def _supplement(paths, candidates, reverse, transform):
    """Never expose a faint diagonal without an independently positioned reverse hit."""
    matrix, shift, _ = transform
    extra = []
    for p in candidates:
        if len(paths) + len(extra) >= MAX_LINES:
            break
        if any(_overlaps(p, q) for q, *_ in paths + extra):
            continue
        test = _reverse_test(reverse, p @ matrix.T + shift)
        if test and test["matched"]:
            extra.append((p, "photo", False))
    return extra


def _tile(g, midpoint, width, matrix):
    half = 90
    delta = np.asarray(matrix) * (width / (2 * half))
    affine = np.column_stack((delta, midpoint - delta @ [half, half]))
    tile = cv2.warpAffine(g, affine, (2 * half, 2 * half), flags=cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR,
                          borderValue=44)
    return base64.b64encode(cv2.imencode(".png", tile)[1]).decode("ascii")


def _reverse_crop(reverse, transform, path, width, dpi):
    matrix, shift, tips = transform
    mapped = path @ matrix.T + shift
    return {"back": _tile(reverse, mapped.mean(axis=0), width, matrix),
            "reverse": _reverse_test(reverse, mapped), "tips": tips,
            "back_path": (mapped * dpi / 300).round(2).tolist()}


def inspect(front: Image.Image, back: Image.Image | None, dpi: float, report: dict,
            copies: Iterable[tuple[str, Image.Image]] = ()) -> dict:
    """Measurements in source pixels and registered crops, independent of grade ceilings."""
    if dpi < 300 or min(front.size) * 300 / dpi < 150:
        return {"status": "low_resolution", "findings": []}
    g = gray(front, dpi)
    paths = _paths(g, dpi, report)
    pair = report.get("duplex", {})
    transform = register(pair, dpi) if back is not None else None
    result = {"status": pair.get("status", "single"), "registered": bool(transform), "findings": []}
    reverse = None
    original_count = len(paths)
    if transform:
        result.update(tips=transform[2], orientation=pair["suggested"])
        if transform[2] >= 2 and pair["status"] != "load":
            reverse = gray(back, dpi)
            paths.extend(_supplement(paths, _diagonals(g), reverse, transform))
    if not paths:
        return result
    refs = {}
    for key, candidate in copies:
        aligned = surface._aligned(g, np.asarray(candidate.convert("L")))
        if aligned is not None:
            refs[key] = aligned
    alternatives = {}
    if not transform and back is not None and pair.get("status") in ("ambiguous", "conflict"):
        # Display possible placements only. A visible line in an unverified
        # reflection must never select the orientation or corroborate a fold.
        for name in pair.get("options", {}):
            placement = _mapping(pair, dpi, name)
            if placement:
                alternatives[name] = placement
    if (transform or alternatives) and reverse is None:
        reverse = gray(back, dpi)
    for index, (points, kind, sensitive) in enumerate(paths):
        seed = points
        if kind != "photo":
            a, b = points
            points = np.array([_extend(g, b, a), _extend(g, a, b)])
        length = float(np.linalg.norm(points[1] - points[0]))
        mid = points.mean(axis=0)
        width = max(115, length * 1.38)
        item = {"kind": kind, "length_mm": round(length / PX, 2), "sensitive": sensitive,
                "paired_search": index >= original_count,
                "extended": not np.array_equal(seed, points),
                "path": (points * dpi / 300).round(2).tolist(), "span_mm": round(width / PX, 2),
                "front": _tile(g, mid, width, np.eye(2))}
        matches = {k: _compare_copy(g, v, points) for k, v in refs.items()}
        repeat = next((k for k, v in matches.items() if v == "repeated"), None)
        distinct = bool(matches) and all(v == "different" for v in matches.values())
        if refs:
            ref = repeat or next((k for k, v in matches.items() if v == "unclear"), next(iter(refs)))
            item.update(copy_id=ref, copy=_tile(refs[ref], mid, width, np.eye(2)), comparison=matches[ref])
        test = None
        verify = False
        if transform:
            item.update(_reverse_crop(reverse, transform, points, width, dpi))
            test = item["reverse"]
        elif alternatives and kind != "photo":
            item["alternatives"] = {name: _reverse_crop(reverse, placement, points, width, dpi)
                                    for name, placement in alternatives.items()}
            verify = any((opt["reverse"] or {}).get("matched") for opt in item["alternatives"].values())
        if repeat:
            label = "artwork"
        elif test and test["matched"]:
            reliable = pair["status"] != "load" and not sensitive and transform[2] >= 2 and not item["paired_search"]
            label = "both" if reliable else "tentative"
        elif verify:
            label = "orientation_check"
        elif kind != "photo":
            label = "fold_check"
        elif distinct:
            label = "scratch_check"
        else:
            label = "unresolved"
        item["assessment"] = label
        item["review_before_grading"] = label == "both"
        result["findings"].append(item)
    order = ("both", "tentative", "orientation_check", "scratch_check", "fold_check", "artwork", "unresolved")
    result["findings"].sort(key=lambda m: (order.index(m["assessment"]), -m["length_mm"]))
    return result
