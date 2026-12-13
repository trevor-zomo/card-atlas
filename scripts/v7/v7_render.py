"""Produce six verified, independently rectified views in new v7 staging only."""

from __future__ import annotations

import argparse
import multiprocessing as mp
import time
from collections import Counter
from pathlib import Path

import cv2 as cv
import v6_geometry
import v6_render
import v6_sources
from v6_perimeter import edges
from v6_sources import read, save
from v7_edges import geometry

WORK = Path("build/v7")
v6_sources.WORK = WORK
v6_render.STAGING = WORK / "rendered"


def build(r):
    if r["reason"]:
        return r
    if "previous" not in r:
        # The original method remains usable for the new catalog when both
        # faces agree. Retry with independent end profiles on failures.
        native = v6_geometry.fit(r)
        if not native["reason"]:
            r = native
        else:
            r = geometry(r)
    else:
        r = geometry(r)
    return finalize(r)


def finalize(r):
    r = v6_render.render(r)
    if r["reason"]:
        return r
    for attempt in range(2):
        scores = {
            k: edges(cv.imread(str(v6_render.STAGING / r["paths"][k]), cv.IMREAD_REDUCED_COLOR_4))
            for k in ("front", "back")
        }
        if max(map(max, scores.values())) < 70:
            r["clip_scores"] = scores
            break
        if attempt:
            return dict(r, reason="unresolved_clip")
        for k, s in scores.items():
            r["scans"][k]["clip_scores"] = s
        r = v6_render.render(r)
        if r["reason"]:
            return r
        r["crop_method"] = r.get("crop_method", "independent_edges") + "_clip_refined"
    dims = [s["native_size"] for s in r["scans"].values()]
    if abs(min(dims[0]) / max(dims[0]) - min(dims[1]) / max(dims[1])) > 0.041:
        return dict(r, reason="inconsistent_rendered_dimensions")
    return r


def main():
    p = argparse.ArgumentParser()
    p.add_argument("name", choices=("recovery", "new_catalog", "supplement"))
    p.add_argument("--workers", type=int, default=12)
    args = p.parse_args()
    count = sum(1 for _ in read(WORK / (args.name + ".jsonl")))
    counts = Counter()
    with mp.Pool(args.workers) as pool:
        for j in range(0, count, 96):
            fn = WORK / "verified" / args.name / f"{j // 96:04}.jsonl"
            dest = WORK / "processed" / args.name / fn.name
            if dest.exists():
                continue
            while not fn.exists():
                time.sleep(3)
            rows = list(read(fn))
            if len(rows) != min(count - j, 96):
                raise ValueError(fn)
            result = pool.map(build, rows, chunksize=2)
            save(dest, result)
            counts.update(r["reason"] or "ok" for r in result)
            print(j + len(rows), count, counts.most_common(6), flush=True)


if __name__ == "__main__":
    main()
