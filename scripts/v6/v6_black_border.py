"""Retry previously rejected 1971 Topps baseball edges using the black border and green reverse."""

from __future__ import annotations

import argparse
import multiprocessing as mp
from collections import Counter

import cv2 as cv
import numpy as np
from v6_geometry import quadrilateral
from v6_render import render
from v6_sources import WORK, cache, read, save

REASONS = {
    "inconsistent_face_dimensions",
    "possible_holder_inset",
    "edge_fit_front",
    "edge_fit_back",
    "edges_missing_front",
    "edges_missing_back",
}


def eligible(r):
    return (
        r["reason"] in REASONS
        and r["year"] == 1971
        and r["sport"] in ("Sports", "Baseball")
        and "topps" in r["item_name"].lower()
        and r["source"] in ("rea", "fc")
    )


def locate_border(strip, center, front):
    # Look for an edge followed by sustained stock color, excluding the
    # high-contrast border of the portrait located farther into the image.
    start = center - 26
    band = strip[start : center + 46, ::3].astype(np.float32)
    b, g, red = np.median(band, axis=1).T
    if front:
        color = (np.maximum.reduce([b, g, red]) < 64) & (np.abs(g - red) < 15)
    else:
        color = (g - b > 15) & (red - b > 5) & (g > 43)
    boundary = np.median(np.abs(band[2:] - band[:-2]).max(axis=2), axis=1)
    choices = []
    for j in range(2, 51):
        if not color[j + 3 : j + 12].sum() >= 7 or boundary[j - 1] < 14:
            continue
        score = min(boundary[j - 1], 95) + 33 * (1 - color[j - 2 : j].mean()) - 1.8 * abs(j - 26)
        choices.append((score, start + j))
    if not choices:
        raise ValueError("ambiguous_stock_boundary")
    return max(choices)[1]


def geometry(r):
    data = cv.imread(str(cache(r["id"])))
    if data is None:
        raise RuntimeError(r["id"])
    dimensions = []
    for side, im in zip(("front", "back"), np.hsplit(data, 2), strict=True):
        f = side == "front"
        y = im[:, 180:480]
        x = im[452:857].transpose(1, 0, 2)
        box = (
            locate_border(x, 68, f),
            locate_border(y, 287, f),
            660 - locate_border(x[::-1], 68, f),
            1100 - locate_border(y[::-1], 82, f),
        )
        fit = quadrilateral(im, box)
        if not fit or fit[1] < 0.54:
            raise ValueError("weak_boundary")
        points, support = fit
        scan = r["scans"][side]
        p = np.asarray(points)
        if p[:, 1].min() < 253 or p[:, 1].max() > 1057:
            raise ValueError("outside_holder")
        width = (p[1:3, 0].mean() - p[[0, 3], 0].mean()) * scan["ratio"] * 1100 / 660
        height = p[2:, 1].mean() - p[:2, 1].mean()
        if not 0.692 <= width / height <= 0.738 or not 697 < height < 775:
            raise ValueError("unexpected_dimensions")
        scan.update(quad=points, support=support)
        dimensions.append((width, height))
    if any(abs(a - b) > max(a, b) * 0.025 for a, b in zip(*dimensions, strict=True)):
        raise ValueError("inconsistent_dimensions")
    w, h = dimensions[0]
    return dict(r, card_aspect=round(float(w / h), 5), reason=None, crop_method="paired_stock_color")


def retry(r):
    try:
        return render(geometry(r))
    except ValueError as e:
        return dict(r, reason=str(e))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", choices=("rea", "fc"))
    a = p.parse_args()
    root = WORK / "parts/geometry" / a.source
    total = {"rea": 246, "fc": 315}[a.source]
    rows = [r for j in range(total) for r in read(root / f"{j:05d}.jsonl") if eligible(r)]
    with mp.Pool(5) as pool:
        results = pool.map(retry, rows, chunksize=2)
    print(a.source, len(rows), Counter(r["reason"] for r in results))
    save(WORK / "rescue" / (a.source + ".jsonl"), results)


if __name__ == "__main__":
    main()
