"""Use rotated card contours for stock sizes outside the preset format list."""

from __future__ import annotations

import argparse
import multiprocessing as mp
from collections import Counter
from pathlib import Path

import cv2 as cv
import numpy as np
from v6_sources import SIDES, cache, read, save
from v7_render import WORK, finalize

PAPER = {
    "weak_paper_transition",
    "weak_paper_line",
    "unusual_paper_aspect",
    "nonparallel_paper",
    "independent_dimensions_disagree",
    "paper_out_of_bounds",
}


def prepare(work):
    for n in [1, 2]:
        passed = {
            r["id"]
            for k in ["stock", "lines"]
            for f in (work / k / "processed" / f"sparky{n}_{k}").glob("*.jsonl")
            for r in read(f)
        }
        group = [
            r
            for f in sorted((work / "processed" / f"sparky{n}_recovery").glob("*.jsonl"))
            for r in read(f)
            if r["reason"] in PAPER and r["source"] != "hs" and r["id"] not in passed
        ]
        group.sort(key=lambda r: (not (r["year"] >= 1990 and r["grade"] <= 3), r["id"]))
        save(work / f"contours{n}.jsonl", group)
        print(n, len(group))


def support(im, points):
    # Probe the actual rotated line at 80 positions. Require contrast along
    # the paper and a neutral exterior near both ends of every side.
    edge = np.roll(points, -1, axis=0) - points
    length = np.linalg.norm(edge, axis=1)
    normal = np.column_stack([-edge[:, 1], edge[:, 0]]) / length[:, None]
    steps = np.linspace(0.02, 0.98, 80)
    centers = points[:, None, :] + steps[None, :, None] * edge[:, None, :]
    samples = centers[:, :, None, :] + normal[:, None, None, :] * np.arange(-6, 7)[None, None, :, None]
    x, y = np.rint(samples).astype(int).transpose(3, 0, 1, 2)
    pixels = im[y, x].astype(np.float32)
    grad = (pixels[:, :, 4:10] - pixels[:, :, 1:7]).max(axis=(2, 3))
    outside = pixels[:, :, :4].mean(axis=2)
    inside = pixels[:, :, 9:].mean(axis=2)
    rise = (inside - outside).max(axis=2)
    valid = (grad >= 18) & (rise >= 16)
    if valid.mean(axis=1).min() < 0.68:
        return None
    for side in (slice(0, 6), slice(-6, None)):
        outer = outside[:, side]
        if np.median(outer.mean(axis=2), axis=1).max() > 95 or np.median(np.ptp(outer, axis=2), axis=1).max() > 34:
            return None
        if valid[:, side].sum(axis=1).min() < 3:
            return None
    return round(float(valid.mean(axis=1).min()), 4)


def candidates(im, ratio):
    small = cv.resize(im, (330, 550), interpolation=cv.INTER_AREA)
    level = small.max(axis=2)
    tried = set()
    for cutoff in (68, 46, 96, 124, 34):
        mask = cv.compare(level, cutoff, cv.CMP_GT)
        contours, _ = cv.findContours(mask, cv.RETR_LIST, cv.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, w, h = cv.boundingRect(contour)
            if not (89 <= w <= 298 and 145 <= h <= 412 and 0.425 <= w / h <= 0.91):
                continue
            if abs(x + w / 2 - 165) > 14 or abs(y + h / 2 - 326) > 16:
                continue
            rect = cv.minAreaRect(contour)
            if cv.contourArea(contour) < 0.91 * rect[1][0] * rect[1][1]:
                continue
            corners = cv.boxPoints(rect) * 2 + 0.5
            start = np.argmin(corners.sum(axis=1))
            pts = np.roll(corners, -start, axis=0)
            if abs(pts[0, 1] - pts[1, 1]) > 19 or pts[:, 1].min() < 253 or pts[:, 1].max() > 1062:
                continue
            if pts[:, 0].min() < 25 or pts[:, 0].max() > 635:
                continue
            width = np.linalg.norm(pts[1] - pts[0]) * ratio / 0.60
            height = np.linalg.norm(pts[3] - pts[0])
            if not 0.45 < width / height < 0.86 or not 290 < height < 810:
                continue
            code = tuple(np.round(pts.flatten() / 2))
            if code in tried:
                continue
            tried.add(code)
            score = support(im, pts)
            if score is not None:
                yield pts.round(2).tolist(), score, (float(width), float(height))


def recover(row):
    images = np.hsplit(cv.imread(str(cache(row["id"]))), 2)
    fronts = list(candidates(images[0], row["scans"]["front"]["ratio"]))
    if not fronts:
        return None
    backs = list(candidates(images[1], row["scans"]["back"]["ratio"]))
    options = []
    for f in fronts:
        for b in backs:
            error = max(abs(a - c) / max(a, c) for a, c in zip(f[2], b[2], strict=True))
            if error < 0.022:
                options.append((min(f[1], b[1]) - error * 3, f, b))
    if not options:
        return None
    _, f, b = max(options, key=lambda t: t[0])
    for k, v in zip(SIDES, [f, b], strict=True):
        s = row["scans"][k]
        s.update(quad=v[0], support=v[1])
        for field in ("clip_scores", "removed_outside_paper", "residual_clip_scores"):
            s.pop(field, None)
    out = finalize(dict(row, reason=None, crop_method="v7_rotated_stock", card_aspect=round(f[2][0] / f[2][1], 5)))
    if not out["reason"]:
        return out
    return None


def apply(workers):
    data = list(read(WORK / "contours.jsonl"))
    counts = Counter()
    with mp.Pool(workers) as pool:
        for j in range(0, len(data), 96):
            path = WORK / "processed/contours" / f"{j // 96:04}.jsonl"
            if path.exists():
                continue
            result = [r for r in pool.map(recover, data[j : j + 96], chunksize=2) if r]
            save(path, result)
            counts.update(r["source"] for r in result)
            print(j + 1, len(data), sum(counts.values()), counts, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--prepare", type=Path)
    p.add_argument("--workers", type=int, default=12)
    a = p.parse_args()
    if a.prepare:
        prepare(a.prepare)
    else:
        apply(a.workers)
