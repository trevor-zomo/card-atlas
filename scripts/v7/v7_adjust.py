"""Re-evaluate large holder margins on the original images with independent paper edges."""

from __future__ import annotations

import argparse
import multiprocessing as mp
from collections import Counter
from pathlib import Path

from v6_sources import read, save
from v7_guard import rail

WORK = Path("build/v7")


def prepare(work, tail):
    from v7_guard import flagged, scores
    from v7_inventory import batches

    check = scores(work)
    jobs = {1: [], 2: []}
    # The first wave covered the first 94 catalog batches. Process all
    # remaining arrivals and the rotated stock cohort in a second wave.
    first = {r["id"] for j, r in enumerate(read(work / "new_catalog.jsonl")) if j < 94 * 96}
    for name, r, f, _ in batches(work, True):
        later = name.endswith("_contours") or (name.endswith("_new_catalog") and r["id"] not in first)
        if later != tail or r["reason"] or r["id"] not in check:
            continue
        margin = flagged(r["id"], check)
        dark = sum(m["backing_sides"] for m in f["measurement"].values()) >= 2
        if margin or (dark and not r.get("crop_method", "").startswith("v7_")):
            jobs[int(name[6])].append(dict(r, adjustment_reason="holder_margin" if margin else "dark_border"))
    for n, group in jobs.items():
        group.sort(key=lambda r: r["id"])
        section = "tail" if tail else "adjust"
        save(work / f"{section}{n}.jsonl", group)
        print(n, len(group), Counter(r["adjustment_reason"] for r in group))


def improve(row):
    import cv2 as cv
    import v6_render
    from v7_edges import geometry
    from v7_render import finalize
    from v7_stock import find

    v6_render.STAGING = WORK / "adjusted"
    for s in row["scans"].values():
        for k in ("clip_scores", "removed_outside_paper", "residual_clip_scores"):
            s.pop(k, None)
    updated = geometry(row)
    if updated["reason"]:
        updated = find(row)
    if updated is None or updated.get("reason"):
        return dict(row, reason="inconclusive")
    out = finalize(updated)
    if out["reason"]:
        return out
    for k in ("front", "back"):
        im = cv.imread(str(v6_render.STAGING / out["paths"][k]), cv.IMREAD_REDUCED_GRAYSCALE_2)
        if max(rail(im)) > 0.015:
            return dict(out, reason="residual_margin")
    out["crop_method"] += "_refit"
    return out


def apply(workers, tail):
    data = list(read(WORK / ("tail.jsonl" if tail else "adjust.jsonl")))
    counts = Counter()
    with mp.Pool(workers) as pool:
        for j in range(0, len(data), 96):
            path = WORK / ("processed/tail" if tail else "processed/adjusted") / f"{j // 96:04}.jsonl"
            if path.exists():
                continue
            result = pool.map(improve, data[j : j + 96], chunksize=2)
            save(path, result)
            counts.update(q["reason"] or "ok" for q in result)
            print(j + len(result), counts.most_common(), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--prepare", type=Path)
    p.add_argument("--workers", type=int, default=10)
    p.add_argument("--tail", action="store_true")
    a = p.parse_args()
    if a.prepare:
        prepare(a.prepare, a.tail)
    else:
        apply(a.workers, a.tail)
