"""Recover legible certificates and printed grades from higher-resolution label images.

Accept a missing side only after decoding its barcode independently. A grade
retry requires consensus across multiple renders before comparing the title.
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
from collections import Counter

import cv2 as cv
import numpy as np
import v6_grade
import v6_verify
from v6_sources import SIDES, cache, codes, read, save
from v7_prepare import WORK, refresh
from v7_render import build

TEMPLATES = np.load(v6_grade.TEMPLATES)


def header(r, k):
    info = r["scans"][k]
    im = cv.imread(r["original_image_paths"][k], cv.IMREAD_GRAYSCALE | cv.IMREAD_IGNORE_ORIENTATION)
    if im is None:
        raise ValueError("header_read")
    h, w = im.shape
    a, b, x, y = (round(v * bound) for v, bound in zip(info["frame"], [w, h, w, h], strict=True))
    data = np.rot90(im[b:y, a:x], info["turns"])
    return np.ascontiguousarray(data[: round(len(data) * 0.232)])


def decode(im):
    for view in (im, cv.resize(im, (1120, 436), interpolation=cv.INTER_AREA)):
        found = codes(view)
        if found:
            return found
        blur = cv.GaussianBlur(view, (0, 0), 2.2)
        found = codes(cv.addWeighted(view, 2.5, blur, -1.5, 0))
        if found:
            return found
    return codes(cv.adaptiveThreshold(view, 255, cv.ADAPTIVE_THRESH_GAUSSIAN_C, cv.THRESH_BINARY, 31, 5))


def grade_retry(r):
    src = header(r, "front")
    views = []
    for mode in [cv.INTER_LINEAR, cv.INTER_AREA, cv.INTER_CUBIC]:
        a = cv.resize(src, (660, 255), interpolation=mode)
        views.append(a)
    views.extend([cv.convertScaleAbs(views[1], alpha=alpha, beta=(1 - alpha) * 128) for alpha in (0.86, 1.18)])
    reads = []
    for g in views:
        result = v6_grade.printed(cv.cvtColor(g, cv.COLOR_GRAY2BGR), TEMPLATES)
        if result and result["similarity"] >= 0.59 and result["margin"] >= 0.045:
            reads.append((result, g))
    if len(reads) < 2 or len({(x["serial"], x["grade"]) for x, _ in reads}) != 1:
        raise ValueError("no_glyph_consensus")
    result, g = max(reads, key=lambda item: item[0]["margin"])
    if result["serial"] != r["psa_cert"] or result["grade"] != r["grade"]:
        raise ValueError("inconsistent_glyph_read")
    # Preserve the normalized image for locating the physical card. Replace
    # only the title strip with the sharper, independently chosen rendering.
    path = cache(r["id"])
    im = cv.imread(str(path))
    im[:238, :660] = cv.cvtColor(g[:238], cv.COLOR_GRAY2BGR)
    path.write_bytes(cv.imencode(".png", im)[1].tobytes())
    r["glyph_consensus"] = len(reads)


def recheck(r):
    try:
        if not r.get("scans") or r["scans"]["front"]["turns"] % 2 != r["scans"]["back"]["turns"] % 2:
            raise ValueError("unresolved_orientation")
        for k in SIDES:
            s = r["scans"][k]
            if not s["codes"]:
                s["codes"] = sorted(decode(header(r, k)))
                if len(s["codes"]) != 1:
                    raise ValueError("missing_unique_barcode")
                s["header_detected"] = True
        values = {r.get("supplied", "")} - {""}
        for k in SIDES:
            values.update(r["scans"][k]["codes"])
        if len(values) != 1:
            raise ValueError("different_certificate")
        r["psa_cert"] = next(iter(values))
        refresh(r)
        if r["recheck"] == "ambiguous_grade_glyph":
            grade_retry(r)
        checked = v6_verify.verify(r)
        return build(checked)
    except ValueError as e:
        return dict(r, reason=str(e))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--workers", type=int, default=8)
    args = p.parse_args()
    rows = list(read(WORK / "checks.jsonl"))
    counts = Counter()
    with mp.Pool(args.workers) as pool:
        for j in range(0, len(rows), 96):
            path = WORK / "processed" / "supplement" / f"{j // 96:04}.jsonl"
            if path.exists():
                continue
            results = pool.map(recheck, rows[j : j + 96], chunksize=2)
            save(path, results)
            counts.update(r["reason"] or "ok" for r in results)
            print(j + len(results), len(rows), counts.most_common(7), flush=True)


if __name__ == "__main__":
    main()
