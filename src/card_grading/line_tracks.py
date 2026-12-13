"""Search for narrow scanner tracks in the original long-edge-first feed axes."""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

import cv2
import numpy as np

from card_grading.line_evidence import PX, gray


def profiles(image, dpi, turns):
    """Return None for unknown feed axes, [] for a checked face without candidates."""
    if turns is None or dpi < 300 or min(image.size) * 300 / dpi < 150:
        return None
    g = np.rot90(gray(image, dpi), -turns)
    h, w = g.shape
    if w >= h:
        return None
    band = g[:, round(w * .12):round(w * .88)].astype("f")
    p = cv2.GaussianBlur(band, (9, 1), 0)
    a = (np.roll(p, 3, axis=0) + np.roll(p, 4, axis=0)) / 2
    b = (np.roll(p, -3, axis=0) + np.roll(p, -4, axis=0)) / 2
    out = []
    margin = max(8, round(.07 * h))
    for sign in (-1, 1):
        ridge = np.minimum(sign * (p - a), sign * (p - b))
        signal = (ridge > 9) & (np.abs(a - b) < 25)
        rates = signal.mean(axis=1)
        for y in np.flatnonzero(rates >= .50):
            if not margin <= y < h - margin or np.argmax(rates[y - 3:y + 4]) != 3:
                continue
            if sum(part.mean() > .30 for part in np.array_split(signal[y], 10)) < 8:
                continue
            # A uniform printed rule often has high contrast but does not
            # follow changes in the underlying picture on both shoulders.
            base = np.array([np.median(t) for t in np.array_split((a[y] + b[y]) / 2, 10)])
            peak = np.array([np.median(t) for t in np.array_split(p[y], 10)])
            if (any(np.sort(v)[8] - np.sort(v)[1] < 40 for v in (base, peak))
                    or np.median(ridge[y]) > 72 or np.corrcoef(base, peak)[0, 1] < .82):
                continue
            out.append(dict(y=int(y), polarity="light" if sign == 1 else "dark",
                            coverage=round(float(rates[y]), 3), profile=base.round().astype(int).tolist()))
    return out


def repeats(records):
    """Require three independent designs and different local tones within 0.2 mm.

    Limit the entire group span, so a chain of near neighbours cannot turn
    a drifting line into evidence of a fixed scanner position.
    """
    groups = defaultdict(list)
    for record in records:
        key = tuple(record.get(k) for k in ("batch", "scanned_at", "dpi", "side", "polarity"))
        if all(key) and all(record["design"]):
            groups[key].append(record)
    flagged = set()
    for group in groups.values():
        order = sorted(group, key=lambda r: r["y"])
        for index, first in enumerate(order):
            neighbours = []
            for other in order[index + 1:]:
                if other["y"] - first["y"] > .2 * PX:
                    break
                neighbours.append(other)
            for b, c in combinations(neighbours, 2):
                trio = (first, b, c)
                if any(len({r[k] for r in trio}) < 3 for k in ("card_id", "design", "sha256")):
                    continue
                if all(np.abs(np.subtract(a["profile"], z["profile"])).mean() >= 12
                       for a, z in combinations(trio, 2)):
                    flagged.update((r["card_id"], r["side"], r["y"], r["polarity"]) for r in trio)
    return flagged
