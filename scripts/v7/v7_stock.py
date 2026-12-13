"""Second pass for unusual stock sizes. Require a localized paper rectangle on both faces."""

from __future__ import annotations

import argparse
import multiprocessing as mp
import time
from collections import Counter

import cv2 as cv
import numpy as np
from v6_sources import SIDES, cache, read, save
from v7_edges import boundary
from v7_render import WORK, finalize


def shapes(im):
    # A rectangular region separated from the holder by a visible dark gap.
    small = cv.resize(im, (330, 550), interpolation=cv.INTER_AREA)
    intensity = small.max(axis=2)
    out = []
    for level in (47, 72, 32, 101):
        mask = cv.compare(intensity, level, cv.CMP_GT)
        contours, _ = cv.findContours(mask, cv.RETR_LIST, cv.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = [z * 2 for z in cv.boundingRect(contour)]
            if not (193 <= w <= 568 and 318 <= h <= 800 and 0.46 < w / h < 0.88):
                continue
            if y < 248 or abs(x + w * 0.5 - 330) > 23 or abs(y + h * 0.5 - 652) > 23:
                continue
            if cv.contourArea(contour) * 4 < w * h * 0.86:
                continue
            if any(abs(a - x) + abs(b - y) + abs(c - w) + abs(d - h) < 12 for a, b, c, d in out):
                continue
            out.append((x, y, w, h))
    return out


def refine(im, ratio, bounds):
    x, y, w, h = bounds
    tx = im.transpose(1, 0, 2)
    lo = boundary(tx, x, y, y + h, 10, 0.036)
    hi = boundary(tx[::-1], 660 - x - w, y, y + h, 10, 0.036)
    top = boundary(im, y, x, x + w, 10, 0.036)
    bot = boundary(im[::-1], 1100 - y - h, x, x + w, 10, 0.036)
    pts = np.asarray([[lo[0], top[0]], [659 - hi[0], top[1]], [659 - hi[1], 1099 - bot[1]], [lo[1], 1099 - bot[0]]])
    width = pts[1:3, 0].mean() - pts[[0, 3], 0].mean()
    height = pts[2:, 1].mean() - pts[:2, 1].mean()
    if min(pts[:, 1]) < 252 or max(pts[:, 1]) > 1065:
        raise ValueError("header")
    if abs(lo[1] - lo[0] + hi[1] - hi[0]) > 6 or abs(top[1] - top[0] + bot[1] - bot[0]) > 6:
        raise ValueError("perspective")
    if abs(width - w) > 15 or abs(height - h) > 15:
        raise ValueError("dimensions")
    return pts.round(2).tolist(), min(a[2] for a in (lo, hi, top, bot)), (width * ratio / 0.6, height)


def find(r):
    if r["source"] == "hs":
        return None
    images = np.hsplit(cv.imread(str(cache(r["id"]))), 2)
    candidates = []
    for im, k in zip(images, SIDES, strict=True):
        valid = []
        for box in shapes(im):
            try:
                valid.append(refine(im, r["scans"][k]["ratio"], box))
            except ValueError:
                continue
        if not valid:
            return None
        candidates.append(valid)
    for a in candidates[0]:
        for b in candidates[1]:
            if any(abs(x - y) > max(x, y) * 0.03 for x, y in zip(a[2], b[2], strict=True)):
                continue
            if not 0.45 < a[2][0] / a[2][1] < 0.86:
                continue
            for k, res in zip(SIDES, (a, b), strict=True):
                scan = r["scans"][k]
                scan.update(quad=res[0], support=res[1])
                for field in ("clip_scores", "removed_outside_paper", "residual_clip_scores"):
                    scan.pop(field, None)
            return dict(
                r, reason=None, crop_method="v7_two_paper_contours", card_aspect=round(float(a[2][0] / a[2][1]), 5)
            )
    return None


def recover(r):
    if not r["reason"] or r["reason"] not in {
        "nonparallel_paper",
        "weak_paper_transition",
        "unusual_paper_aspect",
        "weak_paper_line",
        "independent_dimensions_disagree",
        "paper_out_of_bounds",
    }:
        return None
    alt = find(r)
    if alt:
        result = finalize(alt)
        if not result["reason"]:
            return result
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("n", type=int)
    p.add_argument("--workers", type=int, default=5)
    args = p.parse_args()
    counts = Counter()
    with mp.Pool(args.workers) as pool:
        for i in range(args.n):
            f = WORK / "processed/recovery" / f"{i:04}.jsonl"
            dest = WORK / "processed/stock" / f.name
            if dest.exists():
                continue
            while not f.exists():
                time.sleep(3)
            items = list(read(f))
            batch = [r for r in pool.map(recover, items, chunksize=2) if r]
            save(dest, batch)
            counts.update(r["source"] for r in batch)
            print(i + 1, args.n, sum(counts.values()), dict(counts), flush=True)


if __name__ == "__main__":
    main()
