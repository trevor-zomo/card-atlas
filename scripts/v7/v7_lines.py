"""Final native recovery using distributed gradient votes on difficult edge colors."""

from __future__ import annotations

import argparse
import multiprocessing as mp
from collections import Counter

import cv2 as cv
import numpy as np
from v6_sources import SIDES, cache, read, save
from v7_edges import formats
from v7_render import WORK, finalize


def locate(strip, center, start, stop):
    # A witness must see the same crossing at the edge ends and across the middle.
    # Reject a strong inside rule if the area just outside it is already printed.
    t = np.array(
        [
            0.02,
            0.03,
            0.04,
            0.05,
            0.06,
            0.07,
            0.10,
            0.13,
            0.19,
            0.27,
            0.37,
            0.47,
            0.53,
            0.63,
            0.73,
            0.81,
            0.87,
            0.90,
            0.93,
            0.94,
            0.95,
            0.96,
            0.97,
            0.98,
        ]
    )
    pos = np.rint(start + t * (stop - start)).astype(int)
    cut = strip[center - 26 : center + 27, pos, :].astype(np.float32)
    before = (cut[0:-10] + cut[1:-9] + cut[2:-8]) / 3
    inner = (cut[7:-3] + cut[8:-2] + cut[9:-1]) / 3
    change = np.abs(inner - before).max(2)
    sharp = np.abs(cut[6:-4] - cut[3:-7]).max(2)
    out = before.mean(2)
    gradient = np.minimum(sharp, 110) * 0.6 + np.minimum(change, 110) * 0.4
    ends = (t < 0.076) | (t > 0.924)
    # Score support along a common line including shallow rotation.
    score = np.minimum(gradient, 64)
    score[:, ends] -= np.maximum(0, out[:, ends] - 55) * 0.54
    score[:, ends] -= np.maximum(0, np.ptp(before[:, ends], axis=2) - 32) * 0.35
    score[:, ends] *= 1.7
    center_ix = np.arange(-17, 18)[:, None, None]
    slopes = np.arange(-8, 9)[None, :, None]
    idx = (21 + center_ix + np.rint(slopes * (t - 0.5))).astype(int)
    support = score[idx, np.arange(len(t))]
    z = support.mean(2) - np.abs(center_ix[:, :, 0]) * 0.74 - np.abs(slopes[:, :, 0]) * 0.35
    m, n = np.unravel_index(z.argmax(), z.shape)
    u = idx[m, n]
    x = np.arange(len(t))
    sampled = sharp[u, x]
    inside = change[u, x]
    valid = (sampled >= 13) & (inside >= 13)
    if valid.mean() < 0.625:
        raise ValueError("insufficient_votes")
    for region in [t < 0.076, t > 0.924]:
        edge = valid[region] & (out[u, x][region] < 109)
        if edge.sum() < 3 or np.median(out[u, x][region]) > 85:
            raise ValueError("no_exterior")
        if np.median(np.ptp(before[u, x], axis=1)[region]) > 36:
            raise ValueError("colored_exterior")
    if valid[~ends].mean() < 0.5:
        raise ValueError("no_middle")
    mid = center + m - 17
    return (mid - (n - 8) / 2, mid + (n - 8) / 2, float(valid.mean()))


def face(im, ratio, size):
    w, h = size
    x, y = round(330 - w / 2), round(653 - h / 2)
    tx = im.transpose(1, 0, 2)
    west = locate(tx, x, y, y + h)
    east = locate(tx[::-1], 660 - x - w, y, y + h)
    top = locate(im, y, x, x + w)
    bottom = locate(im[::-1], 1100 - y - h, x, x + w)
    coords = np.array(
        [[west[0], top[0]], [659 - east[0], top[1]], [659 - east[1], 1099 - bottom[1]], [west[1], 1099 - bottom[0]]]
    )
    if coords[:, 1].min() < 252 or coords[:, 1].max() > 1064:
        raise ValueError("bounds")
    width = coords[1:3, 0].mean() - coords[[0, 3], 0].mean()
    height = coords[2:, 1].mean() - coords[:2, 1].mean()
    if abs(width - w) > 23 or abs(height - h) > 24:
        raise ValueError("size")
    if abs(west[1] - west[0] + east[1] - east[0]) > 4 or abs(top[1] - top[0] + bottom[1] - bottom[0]) > 4:
        raise ValueError("slope")
    if abs((west[1] - west[0]) * width / height + top[1] - top[0]) > 4:
        raise ValueError("angle")
    if abs(width * ratio / 0.6 / height - w * 0.986 / h) > 0.022:
        raise ValueError("aspect")
    return coords.tolist(), min(a[2] for a in (west, east, top, bottom)), (width * ratio / 0.6, height)


def recover(r):
    if r["source"] == "hs":
        return None
    data = cv.imread(str(cache(r["id"])))
    ims = np.hsplit(data, 2)
    for size in formats(r)[:2]:
        try:
            two = [face(im, r["scans"][k]["ratio"], size) for k, im in zip(SIDES, ims, strict=True)]
        except ValueError:
            continue
        if any(abs(a - b) > max(a, b) * 0.029 for a, b in zip(two[0][2], two[1][2], strict=True)):
            continue
        for k, (quad, s, _) in zip(SIDES, two, strict=True):
            info = r["scans"][k]
            info.update(quad=quad, support=s)
            for field in ("clip_scores", "removed_outside_paper", "residual_clip_scores"):
                info.pop(field, None)
        result = finalize(
            dict(
                r,
                reason=None,
                card_aspect=round(float(two[0][2][0] / two[0][2][1]), 5),
                crop_method="v7_distributed_edge_votes",
            )
        )
        if not result["reason"]:
            return result
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("n", type=int)
    p.add_argument("--workers", type=int, default=12)
    args = p.parse_args()
    counter = Counter()
    with mp.Pool(args.workers) as pool:
        for j in range(args.n):
            path = WORK / "processed/recovery" / f"{j:04}.jsonl"
            dest = WORK / "processed/lines" / path.name
            if dest.exists():
                continue
            stock = {r["id"] for r in read(WORK / "processed/stock" / path.name)}
            pending = [
                r
                for r in read(path)
                if r["id"] not in stock
                and r["reason"]
                in {
                    "weak_paper_transition",
                    "nonparallel_paper",
                    "weak_paper_line",
                    "unusual_paper_aspect",
                    "independent_dimensions_disagree",
                }
            ]
            done = [row for row in pool.map(recover, pending, chunksize=2) if row]
            save(dest, done)
            counter.update(r["source"] for r in done)
            print(j + 1, args.n, sum(counter.values()), dict(counter), flush=True)


if __name__ == "__main__":
    main()
