"""Locate the paper on both faces independently, using the exposed ends of each edge.

A bright holder clip often occupies the middle of the edge. Score the paper
transition near both ends, then check the line along its length. Never copy
the location of an edge from the opposite face.
"""

from __future__ import annotations

import re

import cv2 as cv
import numpy as np
import v6_sources
from v6_geometry import TOBACCO


def formats(r):
    title = r["item_name"].lower()
    year = r["year"]
    if TOBACCO.search(title):
        return [(306, 550)]
    if "bowman" in title and 1951 <= year <= 1952:
        return [(434, 623)]
    if "bowman" in title and 1948 <= year <= 1950:
        return [(432, 519)]
    if 1952 <= year <= 1956 and "topps" in title or 1953 <= year <= 1955 and "bowman" in title:
        return [(551, 770), (525, 731)]
    if 1933 <= year <= 1941 and ("goudey" in title or "play ball" in title or "r3" in title):
        return [(492, 600), (513, 625)]
    if "leaf" in title and 1948 <= year <= 1950:
        return [(497, 605)]
    if re.search(r"\bmini\b", title):
        return [(478, 667), (523, 730)]
    if year >= 1957 and r["sport"] not in ("Soccer", "Sports"):
        return [(523, 727)]
    return [(523, 727), (442, 624), (375, 528), (304, 550), (480, 602), (554, 771), (399, 573), (339, 476)]


def boundary(strip, center, lo, hi, window, fraction):
    # Coordinates run from the holder toward the inside of the card.
    # Use a chromatic transition as well as a change in brightness.
    length = hi - lo
    delta = max(7, round(length * fraction))
    a = lo + delta
    b = hi - delta
    start = max(5, center - window)
    stop = min(len(strip) - 7, center + window)
    if a < 1 or b > strip.shape[1] - 1 or stop - start < 6:
        raise ValueError("search_window")
    half = max(4, round(length * 0.017))
    line = strip[start - 5 : stop + 6]
    profiles = np.stack([line[:, z - half : z + half].mean(axis=1, dtype=np.float32) for z in (a, b)])
    # Before/after samples skip the blurred one-pixel transition.
    before = (profiles[:, :-11] + profiles[:, 1:-10] + profiles[:, 2:-9]) / 3
    after = (profiles[:, 7:-4] + profiles[:, 8:-3] + profiles[:, 9:-2] + profiles[:, 10:-1]) / 4
    jump = (profiles[:, 6:-5] - profiles[:, 3:-8]).max(2)
    change = (after - before).max(2)
    floor = before.mean(2)
    score = 0.68 * np.minimum(jump, 130) + 0.32 * np.minimum(change, 135) - 0.62 * np.maximum(0, floor - 62)
    score -= np.abs(np.arange(start, stop) - center) * 0.75
    # A credible line needs support at both ends and a plausible rotation.
    idx = np.arange(stop - start)
    m = score[0, :, None] + score[1, None, :]
    gap = np.abs(idx[:, None] - idx[None, :])
    m -= gap * 2.4
    m[gap > 10] = -1e3
    j, k = np.unravel_index(m.argmax(), m.shape)
    if min(jump[0, j], jump[1, k]) < 13 or min(change[0, j], change[1, k]) < 10 or max(floor[0, j], floor[1, k]) > 127:
        raise ValueError("weak_paper_transition")
    ends = np.array([j, k]) + start
    slope = (k - j) / (b - a)
    # Independent gradient support at 100 positions along the predicted line.
    pos = np.linspace(a, b, 100).astype(int)
    x = np.rint(ends[0] + slope * (pos - a)).astype(int)
    test = x[None, :] + np.arange(-2, 3)[:, None]
    g = strip[test + 2, pos].astype(np.int16) - strip[test - 2, pos]
    support = float((np.abs(g).max(axis=(0, 2)) >= 17).mean())
    if support < 0.55:
        raise ValueError("weak_paper_line")
    return float(ends[0] - slope * delta), float(ends[1] + slope * delta), round(support, 3)


def fit(im, ratio, size, fraction):
    w, h = size
    left = round(330 - w / 2)
    top = round(653 - h / 2)
    right, bottom = left, 1100 - (top + h)
    tx = im.transpose(1, 0, 2)
    for radius, end in ((28, fraction), (10, fraction)):
        west = boundary(tx, left, top, 1100 - bottom, radius, end)
        east = boundary(tx[::-1], right, top, 1100 - bottom, radius, end)
        north = boundary(im, top, left, 660 - right, radius, end)
        south = boundary(im[::-1], bottom, left, 660 - right, radius, end)
        left, right, top, bottom = (round(sum(s[:2]) / 2) for s in (west, east, north, south))
    pts = np.array(
        [[west[0], north[0]], [659 - east[0], north[1]], [659 - east[1], 1099 - south[1]], [west[1], 1099 - south[0]]]
    )
    if pts[:, 1].min() < 252 or pts[:, 1].max() > 1065:
        raise ValueError("paper_out_of_bounds")
    width = pts[1:3, 0].mean() - pts[[0, 3], 0].mean()
    height = pts[2:, 1].mean() - pts[:2, 1].mean()
    if (
        max(abs(width - w), abs(height - h)) > 42
        or abs(left - right) > 27
        or abs(top - bottom - 206) > 32
        or abs(west[1] - west[0] + east[1] - east[0]) > 7
        or abs(north[1] - north[0] + south[1] - south[0]) > 7
    ):
        raise ValueError("nonparallel_paper")
    physical = width * ratio / 0.60
    if abs(physical / height - (w * 0.986 / h)) > 0.032:
        raise ValueError("unusual_paper_aspect")
    return pts.round(2).tolist(), min(e[2] for e in (west, east, north, south)), (physical, height)


def face(im, ratio, size):
    try:
        return fit(im, ratio, size, 0.032)
    except ValueError:
        return fit(im, ratio, size, 0.046)


def geometry(r):
    data = cv.imread(str(v6_sources.cache(r["id"])))
    if data is None:
        raise FileNotFoundError(r["id"])
    images = np.hsplit(data, 2)
    last = "no_supported_format"
    for size in formats(r):
        try:
            a, b = [face(im, r["scans"][k]["ratio"], size) for im, k in zip(images, v6_sources.SIDES, strict=True)]
            if any(abs(x - y) > max(x, y) * 0.035 for x, y in zip(a[2], b[2], strict=True)):
                raise ValueError("independent_dimensions_disagree")
            if r["source"] == "hs":
                side = r["scans"]["front"]
                if (
                    max({0: y / 1100, 1: x / 660, 2: 1 - y / 1100, 3: 1 - x / 660}[side["turns"]] for x, y in a[0])
                    > 0.887
                ):
                    raise ValueError("watermark_zone")
            for k, fit in zip(v6_sources.SIDES, (a, b), strict=True):
                r["scans"][k].update(quad=fit[0], support=fit[1])
            r.update(
                card_aspect=round(float(a[2][0] / a[2][1]), 5), reason=None, crop_method="v7_independent_paper_edges"
            )
            return r
        except ValueError as exc:
            last = str(exc)
    return dict(r, reason=last)
