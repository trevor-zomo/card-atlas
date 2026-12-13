"""Fit a physical card quadrilateral independently in each upright 660 x 1100 holder preview."""

from __future__ import annotations

import re

import cv2 as cv
import numpy as np
from v6_sources import cache
from v6_verify import run

TOBACCO = re.compile(r"\b(?:T20[1567]|T213|T2[012]0|T2[2-4]\d|E9[0-9]|E10[0-9]|N28|N29|N172|N162|N184|tobacco)\b", re.I)


def profile(im, start, end):
    # Sample only the middle of an edge, avoiding rails and curved corners.
    band = im[start:end:3].astype(np.float32)
    diff = np.max(np.abs(band[:, 4:] - band[:, :-4]), axis=2)
    strength = cv.blur(np.minimum(diff, 140).mean(axis=0).reshape(1, -1), (3, 1)).ravel()
    # The outside should be relatively plain and a change should persist into the stock.
    means = band.mean(axis=0)
    sustained = np.max(np.abs(means[10:] - means[:-10]), axis=1)
    scores = 0.55 * np.pad(strength, (2, 2)) + 0.45 * np.pad(sustained, (5, 5))
    return scores


def peaks(values, a, b):
    vals = values[a:b].copy()
    pts = []
    for _ in range(12):
        k = int(vals.argmax())
        if vals[k] < 13:
            break
        pts.append((k + a, float(vals[k])))
        vals[max(0, k - 8) : k + 9] = 0
    return pts


def edges(lo, hi, ctr, nominal, spread):
    pairs = []
    for x, a in lo:
        for y, b in hi:
            size = y - x
            d = abs((x + y) * 0.5 - ctr)
            if d > 32 or size < nominal * 0.65 or size > nominal * 1.29:
                continue
            score = min(a, 125) + min(b, 125) + 0.65 * min(a, b, 90) - d * 2.45 - abs(size - nominal) * spread
            pairs.append((score, x, y))
    return sorted(pairs, reverse=True)[:10]


def locate(im, ratio, title):
    p = profile(im, 469, 830)
    q = profile(im.transpose(1, 0, 2), 229, 431)
    small = bool(TOBACCO.search(title))
    mini = bool(re.search(r"\bmini\b", title, re.I))
    x, y = (303, 547) if small else (493, 693) if mini else (542, 756)
    tall = re.search(r"\b(?:1969|1970|1976)\b.*topps.*(?:basketball|tall boy)", title, re.I)
    if tall:
        x, y = 377, 680
    # Nonstandard issues may use either a small well or a standard one.
    xp = edges(peaks(p, 27, 234), peaks(p, 426, 638), 330, x, 0.43)
    yp = edges(peaks(q, 251, 471), peaks(q, 809, 1067), 651, y, 0.36)
    choices = []
    for sx, x0, x1 in xp:
        for sy, y0, y1 in yp:
            ar = (x1 - x0) * ratio * 1100 / 660 / (y1 - y0)
            if not 0.415 < ar < 0.90:
                continue
            delta = min(abs(ar - 0.714), abs(ar - 0.555) if small or tall else 0.3)
            score = sx + sy - min(260, delta * 1080)
            choices.append((score, (x0, y0, x1, y1)))
    if not choices:
        return None
    return max(choices)[1]


def fit_edge(im, x, a, b):
    ys = np.linspace(a + 0.09 * (b - a), b - 0.09 * (b - a), 120).astype(int)
    strip = im[ys, x - 12 : x + 13].astype(np.float32)
    strengths = np.abs(strip[:, 3:] - strip[:, :-3]).max(axis=2)
    weights = 1 / (1 + ((np.arange(strengths.shape[1]) - 10.5) / 5) ** 2)
    best = (strengths * weights).argmax(axis=1)
    valid = strengths[np.arange(len(ys)), best] > 16
    t = (ys - a) / (b - a)
    pos = best - 10.5
    for _ in range(3):
        if valid.sum() < 50:
            return None
        vx = t[valid]
        vy = pos[valid]
        slope = float(np.dot(vx - vx.mean(), vy - vy.mean()) / (np.sum((vx - vx.mean()) ** 2) + 1e-9))
        base = float(vy.mean() - slope * vx.mean())
        valid = valid & (np.abs(pos - base - slope * t) < 2.8)
    if abs(slope) > 13 or valid.sum() < 50:
        return None
    return x + base, x + base + slope, round(float(valid.mean()), 3)


def quadrilateral(im, box):
    x, y, u, v = box
    trans = im.transpose(1, 0, 2)
    sides = [fit_edge(im, x, y, v), fit_edge(im, u, y, v), fit_edge(trans, y, x, u), fit_edge(trans, v, x, u)]
    if not all(sides):
        return None
    left, r, t, b = sides
    return [[round(a, 2), round(c, 2)] for a, c in ((left[0], t[0]), (r[0], t[1]), (r[1], b[1]), (left[1], b[0]))], min(
        e[2] for e in sides
    )


def backing_sides(im, coords):
    """Count insets with persistent neutral plastic instead of paper or printed art."""
    x, y, u, v = coords
    a = im[y:v, x:u]
    gray = cv.cvtColor(a, cv.COLOR_BGR2GRAY)
    count = 0
    for strip in (gray, gray[::-1], gray.T, gray.T[::-1]):
        w = strip.shape[1]
        inner = strip[11:24:2, w // 5 : w - w // 5 : 4]
        count += int(inner.mean() < 111 and inner.std() < 14)
    return count


def fit(r):
    if r["reason"]:
        return r
    pair = cv.imread(str(cache(r["id"])))
    if pair is None:
        raise RuntimeError(r["id"])
    dims = []
    sides = []
    for view, im in zip(("front", "back"), np.hsplit(pair, 2), strict=True):
        raw = r["scans"][view]
        coords = locate(im, raw["ratio"], r["item_name"])
        if coords is None:
            return dict(r, reason="edges_missing_" + view)
        shape = quadrilateral(im, coords)
        if not shape:
            return dict(r, reason="edge_fit_" + view)
        points, support = shape
        sides.append(backing_sides(im, coords))
        raw.update(quad=points, support=support)
        x, y, u, v = coords
        if min(j[1] for j in points) < 248:
            return dict(r, reason="header_proximity")
        dims.append(((u - x) * raw["ratio"] * 1100 / 660, v - y))
        if r["source"] == "hs" and view == "front":
            bottom = max({0: b / 1100, 1: a / 660, 2: 1 - b / 1100, 3: 1 - a / 660}[raw["turns"]] for a, b in points)
            if bottom > 0.887:
                return dict(r, reason="watermark_zone")
    if any(abs(a - b) > max(a, b) * 0.042 for a, b in zip(*dims, strict=True)):
        return dict(r, reason="inconsistent_face_dimensions")
    if min(sides) >= 1 and sum(sides) >= 3:
        return dict(r, reason="possible_holder_inset")
    r["card_aspect"] = round(dims[0][0] / dims[0][1], 5)
    return r


if __name__ == "__main__":
    run("geometry", "checked", fit)
