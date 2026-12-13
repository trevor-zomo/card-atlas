"""Re-extract suspect edges from the native images, using the stock visible beyond each clip."""

from __future__ import annotations

import argparse
import multiprocessing as mp
from collections import Counter
from pathlib import Path

import cv2 as cv
import numpy as np
import v6_render
from v6_perimeter import edges
from v6_sources import WORK, read, save

THRESHOLD = 70


def depth(a, short, score):
    # A continuous step from the black well to paper at both ends of a
    # bright clip supplies an independent edge. Never extrapolate a missing end.
    count, width = a.shape
    limit = min(count, round(short * 0.057))
    start = max(1, round(short * 0.0015))
    guard = max(1, round(short * 0.0018))
    strip = a[:limit]
    left = np.median(strip[:, round(0.046 * width) : round(0.101 * width) : 3], axis=1)
    right = np.median(strip[:, round(0.899 * width) : round(0.954 * width) : 3], axis=1)
    center = np.median(strip[:, round(0.35 * width) : round(0.65 * width) : 7], axis=1)
    dark = np.maximum(left, right)
    candidates = np.flatnonzero((center - dark > 28) & (dark < 98))
    candidates = candidates[candidates < round(0.033 * short)]
    if not len(candidates):
        return 0
    first = int(candidates[0])
    if first > round(0.017 * short) and score < 60:
        return 0

    def cut(profile):
        base = float(np.median(profile[first : first + start]))
        ideal = base + max(31, min(75, (np.percentile(profile[first:], 88) - base) * 0.47))
        on = profile[first:] > ideal
        run = max(2, round(short * 0.0035))
        ok = np.flatnonzero(np.convolve(on, np.ones(run), mode="valid") == run)
        return first + int(ok[0]) if len(ok) else 0

    x, y = cut(left), cut(right)
    if min(x, y) < start or abs(x - y) > max(5, short * 0.012) or max(x, y) > short * 0.046:
        return 0
    d = min(x, y)
    if first > max(3, 0.75 * d) and score < 50:
        return 0
    return max(0, d - guard)


def refine(image, scores):
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY)
    h, w = gray.shape
    sides = (gray, gray[::-1], gray.T, gray.T[::-1])
    offsets = [depth(a, min(w, h), s) for a, s in zip(sides, scores, strict=True)]
    top, bot, left, right = offsets
    return image[top : h - bot, left : w - right], offsets


def prepare(work):
    scores = {r["id"]: r["clips"] for r in read(work / "perimeter.jsonl")}
    files = sorted((work / "parts/render").glob("*/*.jsonl")) + [
        work / "rescue" / (s + ".jsonl") for s in ("fc", "rea")
    ]
    jobs = {"fc": [], "archive": []}
    for file in files:
        for r in read(file):
            if r["reason"]:
                continue
            value = scores.pop(r["id"])
            if max(map(max, value.values())) < THRESHOLD:
                continue
            for k, s in value.items():
                r["scans"][k]["clip_scores"] = s
            r["prior_image_hashes"] = r["image_hashes"]
            jobs["fc" if r["source"] == "fc" else "archive"].append(r)
    if scores:
        raise ValueError("unknown perimeter records")
    for name, group in jobs.items():
        save(work / "refine" / (name + ".jsonl"), group)
        print(name, len(group), flush=True)


def apply(r):
    v6_render.STAGING = WORK / "refined"
    r = v6_render.render(r)
    if r["reason"]:
        return r
    size = [s["native_size"] for s in r["scans"].values()]
    ratios = [min(w, h) / max(w, h) for w, h in size]
    if abs(ratios[0] - ratios[1]) > 0.041:
        return dict(r, reason="inconsistent_refined_dimensions")
    for k in ("front", "back"):
        face = cv.imread(str(v6_render.STAGING / r["paths"][k]), cv.IMREAD_REDUCED_COLOR_4)
        r["scans"][k]["residual_clip_scores"] = edges(face)
        if max(r["scans"][k]["residual_clip_scores"]) >= THRESHOLD:
            return dict(r, reason="unresolved_clip")
    r["crop_method"] = "verified_clip_boundary"
    return r


def execute(name, workers):
    folder = WORK / "refine"
    jobs = list(read(folder / (name + ".jsonl")))
    with mp.Pool(workers) as pool:
        for i in range(0, len(jobs), 128):
            out = folder / name / f"{i // 128:05d}.jsonl"
            if out.exists():
                continue
            results = pool.map(apply, jobs[i : i + 128], chunksize=2)
            save(out, results)
            print(name, i + len(results), len(jobs), Counter(r["reason"] for r in results), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, default=WORK)
    p.add_argument("--process", choices=("fc", "archive"))
    p.add_argument("--workers", type=int, default=14)
    a = p.parse_args()
    if a.process:
        execute(a.process, a.workers)
    else:
        prepare(a.work)
