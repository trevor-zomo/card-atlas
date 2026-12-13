"""Verify a printed grade independently using digit templates from barcode-identified serials.

Only certificate digits supply the templates. The source grade is never an input to
the reader. Reject weak results and require an exact title match downstream.
"""

from __future__ import annotations

from collections import Counter

import cv2 as cv
import numpy as np
from v6_sources import WORK, cache, read

TEMPLATES = WORK / "digits.npy"


def glyph(gray, box):
    x, y, w, h, _ = box
    patch = gray[y : y + h, x : x + w]
    resized = cv.resize(patch, (13, 19), interpolation=cv.INTER_LINEAR).astype(np.float32)
    centered = resized.mean() - resized
    return (centered / max(1, float(np.linalg.norm(centered)))).reshape(-1)


def segments(front):
    header = front[:236]
    # The PSA label has a light interior bounded by a red frame. Green separates the two.
    _, _, stats, _ = cv.connectedComponentsWithStats((header[:, :, 1] > 143).astype(np.uint8))
    candidates = [s for s in stats[1:] if 345 < s[2] < 585 and 67 < s[3] < 177 and 12 < s[1] < 105 and s[4] > 23000]
    if not candidates:
        return None
    x0, y0, w0, h0, _ = map(int, max(candidates, key=lambda s: s[4]))
    if not 250 < x0 + w0 / 2 < 410:
        return None
    g = cv.cvtColor(header[y0 : y0 + h0, x0 : x0 + w0], cv.COLOR_BGR2GRAY)
    threshold = np.clip(int(np.median(g[::3, ::3])) * 0.65, 93, 167)
    _, _, stats, _ = cv.connectedComponentsWithStats((g < threshold).astype(np.uint8))
    boxes = [
        tuple(map(int, s))
        for s in stats[1:]
        if 0.14 * h0 - 4 <= s[3] <= 0.25 * h0 and 2 <= s[2] <= 0.21 * h0 and s[0] > w0 * 0.57 and s[4] >= 17
    ]
    line = sorted(b for b in boxes if b[1] + b[3] * 0.5 > h0 * 0.72)
    if not 7 <= len(line) <= 10:
        return None
    X, Y, W, H, _ = line[-1]
    if X + W < w0 * 0.88 or max(abs(b[1] - Y) for b in line) > H * 0.42:
        return None
    centers = [x + w * 0.5 for x, _, w, _, _ in line]
    pitch = float(np.median(np.diff(centers)))
    if not 0.64 * H <= pitch <= 1.32 * H or max(abs(np.diff(centers) - pitch)) > pitch * 0.48:
        return None
    above = sorted(
        (
            b
            for b in boxes
            if -0.3 * H <= X + W - b[0] - b[2] < 0.61 * H and 0.88 * H <= Y - b[1] <= 3.60 * H and b[3] >= 0.62 * H
        ),
        key=lambda b: -b[1],
    )
    if not above:
        return None
    last = above[0]
    prev = [b for b in boxes if abs(b[1] - last[1]) <= 0.28 * H and 0.48 * pitch < last[0] - b[0] < 1.54 * pitch]
    return g, line, last, (max(prev) if prev else None), [x0, y0, w0, h0]


def build_templates():
    groups = [[] for _ in range(10)]
    for file in sorted((WORK / "parts" / "inventory" / "rea").glob("*.jsonl")):
        for row in read(file):
            if row["reason"]:
                continue
            serial = row["psa_cert"]
            parts = segments(cv.imread(str(cache(row["id"])))[:, :660])
            if parts is None:
                continue
            gray, line, *_ = parts
            if len(line) != max(8, len(serial)):
                continue
            for digit, box in zip(serial.zfill(8), line, strict=True):
                if len(groups[int(digit)]) < 160:
                    groups[int(digit)].append(glyph(gray, box))
            if all(len(g) == 160 for g in groups):
                # Compact font prototypes by iteratively choosing diverse, well-supported samples.
                clusters = []
                for examples in groups:
                    a = np.array(examples)
                    centers = a[np.arange(0, len(a), 10)]
                    for _ in range(8):
                        idx = (a @ centers.T).argmax(axis=1)
                        for k in range(len(centers)):
                            if np.any(idx == k):
                                centers[k] = a[idx == k].mean(axis=0)
                        centers /= np.maximum(1e-6, np.linalg.norm(centers, axis=1, keepdims=True))
                    clusters.append(centers)
                np.save(TEMPLATES, np.array(clusters))
                return
    raise ValueError("insufficient serial glyphs")


def printed(front, templates):
    parts = segments(front)
    if parts is None:
        return None
    gray, line, last, prev, bounds = parts
    digits = [*line, last]
    if prev:
        digits.append(prev)
    a = np.array([glyph(gray, b) for b in digits])
    scores = (a @ templates.reshape(-1, a.shape[1]).T).reshape(len(a), 10, -1).max(axis=2)
    idx = scores.argmax(axis=1)
    g = len(line)
    best = scores.max(axis=1)
    margins = best - np.partition(scores, -2, axis=1)[:, -2]
    grade = int(idx[g])
    if grade == 0:
        if not prev or idx[g + 1] != 1 or best[g + 1] < 0.51:
            return None
        grade = 10
    if prev and grade != 10 and best[-1] > 0.78 and margins[-1] > 0.1:
        return None
    return dict(
        grade=grade,
        similarity=round(float(best[g]), 4),
        margin=round(float(margins[g]), 4),
        serial="".join(str(x) for x in idx[:g]).lstrip("0"),
        bounds=bounds,
    )


def trial(src, n=400):
    refs = np.load(TEMPLATES)
    ct = Counter()
    seen = 0
    for f in sorted((WORK / "parts" / "inventory" / src).glob("*.jsonl")):
        for r in read(f):
            if r["reason"]:
                continue
            seen += 1
            m = printed(cv.imread(str(cache(r["id"])))[:, :660], refs)
            if not m:
                ct["unreadable"] += 1
            else:
                ct["serial"] += m["serial"] == r["psa_cert"]
                ct["match"] += m["grade"] == r["grade"]
                ct["wrong"] += m["grade"] != r["grade"]
                if m["similarity"] > 0.59 and m["margin"] > 0.045:
                    ct["kept"] += 1
                    ct["bad"] += m["grade"] != r["grade"]
                    if m["grade"] != r["grade"] and ct["bad"] < 3:
                        print(r["id"], r["grade"], m)
            if seen >= n:
                print(src, seen, ct)
                return
