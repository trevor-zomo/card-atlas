"""Screen both ends of each fitted edge for dark holder gaps and reflective clips."""

from __future__ import annotations

import argparse
import json
from multiprocessing import Pool
from pathlib import Path

import cv2 as cv
import numpy as np
from v6_sources import read, save

cv.setNumThreads(1)


def edges(face):
    gray = cv.cvtColor(face, cv.COLOR_BGR2GRAY)
    short = min(face.shape[:2])
    # Ignore the three-pixel guard. A rail typically ends before each
    # corner, leaving two dark patches and a bright line between them.
    stop = max(8, round(0.042 * short))
    start = max(1, round(0.007 * short))

    def value(a):
        width = a.shape[1]
        left = a[:stop, round(0.045 * width) : round(0.105 * width)].mean(axis=1)
        right = a[:stop, round(0.895 * width) : round(0.955 * width)].mean(axis=1)
        mid = a[:stop, round(0.33 * width) : round(0.67 * width)].mean(axis=1)
        ends = np.maximum(left, right)
        low = np.minimum(left, right)
        center = np.maximum(mid[1:], mid[:-1])
        outside = np.maximum(ends[1:], ends[:-1])
        inside = np.minimum(low[2:], low[1:-1])
        upper = min(len(outside) - 2, round(0.026 * short))
        idx = np.arange(start - 1, upper)
        level = outside[idx]
        line = center[idx] - level
        change = np.maximum.accumulate(inside[::-1])[::-1][idx] - level
        scores = np.minimum.reduce((line, change, 135 - level))
        j = int(scores.argmax())
        return round(float(scores[j]), 2)

    return [value(h) for h in (gray, gray[::-1], gray.T, gray.T[::-1])]


def one(args):
    root, i, paths = args
    result = {}
    for k in ("front", "back"):
        face = cv.imread(str(root / paths[k]), cv.IMREAD_REDUCED_COLOR_4)
        if face is None:
            raise ValueError(paths[k])
        result[k] = edges(face)
    return dict(id=i, clips=result)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--workers", type=int, default=10)
    a = p.parse_args()
    files = sorted((a.work / "parts/render").glob("*/*.jsonl")) + [
        a.work / "rescue" / (s + ".jsonl") for s in ("fc", "rea")
    ]
    jobs = [(a.work / "rendered", r["id"], r["paths"]) for f in files for r in read(f) if not r["reason"]]
    with Pool(a.workers) as pool:
        results = []
        for n, r in enumerate(pool.imap(one, jobs, chunksize=16), 1):
            results.append(r)
            if n % 10000 == 0:
                print(n, len(jobs), flush=True)
        save(a.work / "perimeter.jsonl", results)
        print(json.dumps({"checked": len(results)}))


if __name__ == "__main__":
    main()
