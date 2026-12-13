"""Second check for long reflective rails near the edge of a newly rendered photo."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2 as cv
import numpy as np
from v6_sources import read, save

cv.setNumThreads(1)

VISUAL = {
    "fc_WEEKLY4977811",
    "fc_WEEKLY4990383",
    "rea_2026_september_2616",
    "fc_BOV2_cf7f18ee-10f3-46cd-8baf-e0eda1722c32",
    "rea_2026_september_558",
    "rea_2026_june_2136",
}


def scores(work):
    return {
        q["id"]: max(q["front"] + q["back"])
        for folder in (work, work / "extra", work / "stock", work / "lines", work / "rerun", work / "contours")
        for path in sorted((folder / "rail").glob("*/*.jsonl"))
        for q in read(path)
    }


def flagged(i, lookup):
    return i in VISUAL or lookup[i] > 0.015


def rail(gray):
    short = min(gray.shape)
    depth = max(round(short * 0.069), 12)

    def score(a):
        width = a.shape[1]
        zone = a[:depth]
        offset = max(1, round(0.014 * width))
        end = max(offset + 2, round(0.045 * width))
        left = zone[:, offset:end].mean(1)
        right = zone[:, -end:-offset].mean(1)
        ends = np.maximum(left, right)
        mid = zone[:, round(0.15 * width) : round(0.85 * width)]
        line = mid.mean(1) - mid.std(1)
        # Compare the center of the clip against BOTH end gaps, requiring
        # a uniform line that is much brighter than both of the gaps.
        signal = np.minimum(line - ends, 165 - ends)
        # Require paper beyond the well at both ends and a line beginning
        # at the exterior. An interior stripe is often printed decoration.
        inside = np.maximum.accumulate(np.minimum(left, right)[::-1])[::-1]
        hits = np.flatnonzero((signal > 85) & (inside - ends > 45))
        if not len(hits) or hits[0] > 0.014 * short:
            return 0.0
        first = hits[0]
        hits = hits[(hits <= first + 0.029 * short) & (hits < 0.04 * short)]
        return round(float((hits[-1] + 0.5) / short), 5)

    return [score(a) for a in (gray, gray[::-1], gray.T, gray.T[::-1])]


def inspect(job):
    directory, r = job
    result = {"id": r["id"]}
    for k in ("front", "back"):
        face = cv.imread(str(directory / r["paths"][k]), cv.IMREAD_REDUCED_GRAYSCALE_2)
        result[k] = rail(face)
    return result


def run(work):
    with ThreadPoolExecutor(10) as pool:
        for folder in (work, work / "extra", work / "stock", work / "lines", work / "rerun", work / "contours"):
            for path in sorted((folder / "processed").glob("*/*.jsonl")):
                dest = folder / "rail" / path.parent.name / path.name
                if dest.is_file():
                    continue
                data = [(folder / "rendered", r) for r in read(path) if not r["reason"]]
                save(dest, pool.map(inspect, data))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("work", type=Path)
    run(p.parse_args().work)
