"""Measure margins relative to paper edges, excluding only the protective crop guard in the measurement."""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import time
from pathlib import Path

import cv2 as cv
import numpy as np
from extract_card_cv_features import CENTERING_MIN_CONFIDENCE
from v6_features import TOTAL

cv.setNumThreads(1)


def margin(strip, guard):
    # Samples run inward from one side of the saved face. Find the transition
    # nearest the expected guard, preserving the full image for the networks.
    h = len(strip)
    outer = strip[: round(h * 0.27)].astype(np.float32)
    reach = max(5, round(guard + h * 0.009))
    diff = np.max(np.abs(outer[2 : reach + 2] - outer[:reach]), axis=2)
    profile = np.median(diff, axis=1)
    idx = np.arange(1, len(profile) + 1)
    edge = int(np.argmax(profile / (1 + ((idx - guard) / max(2, h * 0.004)) ** 2))) + 1
    has_edge = profile[edge - 1] >= 14
    offset = edge if has_edge else max(1, round(guard))
    # A neutral, smooth surround extending well inside the fitted edge
    # suggests that the fitter may have found the holder instead of the card.
    patch = outer[round(h * 0.012) : round(h * 0.029)]
    neutral = bool(patch.mean() < 118 and patch.std() < 15 and np.ptp(patch.mean(axis=(0, 1))) < 22)
    first = offset + max(2, round(h * 0.004))
    last = offset + max(6, round(h * 0.013))
    stock = outer[first:last]
    baseline = np.median(stock, axis=(0, 1))
    distance = np.abs(outer - baseline).max(axis=2)
    change = (distance > 24).mean(axis=1)
    smooth = 1 - float(change[first:last].mean())
    empty = (None, 0.0, neutral, offset)
    if smooth < 0.8:
        return empty
    run = max(3, round(0.006 * h))
    candidates = np.flatnonzero(np.convolve(change[last:] > 0.57, np.ones(run), mode="valid") == run)
    if not len(candidates):
        return empty
    mark = last + int(candidates[0])
    if mark - offset > 0.23 * h or mark - first < run:
        return empty
    inside = 1 - float(change[first:mark].mean())
    outside = float(change[mark : mark + run].mean())
    confidence = min(smooth, inside, outside, 1.0 if has_edge else 0.49)
    if confidence < CENTERING_MIN_CONFIDENCE:
        return empty
    return (mark - offset, confidence, neutral, offset)


def measure(im, info):
    h, w = im.shape[:2]
    scale = 760 / max(h, w)
    rgb = cv.resize(im, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA)
    h, w = rgb.shape[:2]
    p = np.asarray(info["quad"])
    sx, sy = abs(p[1][0] - p[0][0]), abs(p[3][1] - p[0][1])
    if info["turns"] % 2:
        sx, sy = sy, sx
    dx, dy = 3 * w / (sx + 6), 3 * h / (sy + 6)
    vertical = rgb[h // 4 : 3 * h // 4 : 3].transpose(1, 0, 2)
    horizontal = rgb[:, w // 4 : 3 * w // 4 : 3]
    out = [margin(a, g) for a, g in ((vertical, dx), (vertical[::-1], dx), (horizontal, dy), (horizontal[::-1], dy))]
    widths = [a[0] for a in out]
    trusted = all(widths)

    def ratio(a, b):
        return max(a, b) / (a + b) if a and b else None

    lr, tb = ratio(*widths[:2]), ratio(*widths[2:])
    conf = min(a[1] for a in out)
    return dict(
        valid=trusted,
        confidence=round(conf, 5),
        lr=lr,
        tb=tb,
        worst_ratio=max(lr, tb) if trusted else None,
        margins=widths,
        measured_size=[w, h],
        offsets=[int(a[3]) for a in out],
        backing_sides=sum(a[2] for a in out),
    )


def corrected(item, measurements):
    for k, m in measurements.items():
        valid = m["valid"]
        limits = (0.55, 0.60, 0.65, 0.70) if k == "front" else (0.75, 0.90)
        cap = 10 - sum(m["worst_ratio"] > t for t in limits) if valid else 10
        values = {
            k + "_lr_ratio": m["lr"] if valid else 0.5,
            k + "_tb_ratio": m["tb"] if valid else 0.5,
            k + "_max_offcenter": m["worst_ratio"] if valid else 0.5,
            "psa_centering_cap_" + k: float(cap),
        }
        item["features"].update(values)
        item["features"][k + "_centering_conf"] = m["confidence"]
        item["feature_validity"].update(dict.fromkeys(values, valid))
    item["centering"] = measurements
    item["feature_extraction_version"] = "v6.2"
    return item


def task(args):
    root, r = args
    values = {}
    for k in ("front", "back"):
        current = cv.imread(str(root / r["paths"][k]), cv.IMREAD_REDUCED_COLOR_2)
        values[k] = measure(current, r["scans"][k])
    return {"id": r["id"], "centering": values}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--follow", action="store_true")
    a = parser.parse_args()
    base = a.work / "parts"
    total = sum((n + 255) // 256 for n in TOTAL.values())
    with mp.Pool(a.workers) as pool:
        while True:
            files = sorted((base / "render").glob("*/*.jsonl"))
            for f in files:
                dest = base / "measure" / f.parent.name / f.name
                if dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with f.open() as fh:
                    tasks = [(a.work / "rendered", r) for r in map(json.loads, fh) if not r["reason"]]
                rows = pool.map(task, tasks, chunksize=3)
                tmp = dest.with_suffix(".new")
                with tmp.open("w") as out:
                    for r in rows:
                        print(json.dumps(r, sort_keys=True, separators=(",", ":"), allow_nan=False), file=out)
                os.replace(tmp, dest)
                print(f.parent.name, f.name, len(rows), sum(r["centering"]["front"]["valid"] for r in rows), flush=True)
            if len(files) == total or not a.follow:
                return
            time.sleep(3)


if __name__ == "__main__":
    main()
