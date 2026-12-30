"""Recover orientation from substantial common print on an unusually short second exposure.

The transform locates comparisons on disposable thumbnails only. No transformed
pixel, scale, inferred edge or new corner is returned to the measurement code.
"""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from card_grading.crossed_sides import _overlap_satisfies_bounds


def _thumbnail(image: Image.Image, turn: int) -> np.ndarray:
    width, height = image.size[::-1] if turn else image.size
    size = 416, round(416 * height / width)
    rgb = image.convert("RGB").resize(size[::-1] if turn else size)
    return np.ascontiguousarray(np.rot90(np.asarray(rgb), turn))


def _features(rgb: np.ndarray):
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    keys, desc = cv2.ORB_create(nfeatures=1400, edgeThreshold=15).detectAndCompute(grey, None)
    return grey, np.asarray([p.pt for p in keys]), desc


def _plausible(warp: np.ndarray) -> bool:
    # Nearly uniform scale and a small residual tilt. Rotation in whole
    # quarter turns is tested separately and reflections are never applied.
    if not np.isfinite(warp).all():
        return False
    (a, b, _), (c, d, _) = warp
    return .78 <= a <= 1.26 and abs(a - d) <= .015 and abs(b + c) <= .015 and abs(c) <= .08


def _match(full, features, part) -> bool:
    grey, p, d = features
    other, q, e = _features(part)
    if d is None or e is None:
        return False
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d, e)
    good = [(m.queryIdx, m.trainIdx) for m in matches if m.distance < 42]
    if len(good) < 8:
        return False
    i, j = np.asarray(good).T
    warp, hits = cv2.estimateAffinePartial2D(p[i], q[j], ransacReprojThreshold=2.)
    if warp is None or not _plausible(warp):
        return False
    pts = np.unique(q[j][hits.ravel() > 0], axis=0)
    if len(pts) < 8 or np.any(np.ptp(pts, axis=0) < .25 * np.asarray(other.shape[::-1])):
        return False

    # Keypoints can cluster on the same border of two different cards.
    # Require agreement on the entire common area, including ink colour
    # and local changes such as a different number on a checklist.
    try:
        corr, warp = cv2.findTransformECC(grey, other, warp.astype(np.float32), cv2.MOTION_AFFINE,
                                          (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 20, .00001))
    except cv2.error:
        return False
    if not (corr >= .98 and _plausible(warp)
            and _overlap_satisfies_bounds(*grey.shape, *other.shape, warp)):
        return False
    size = other.shape[::-1]
    mask = cv2.warpAffine(np.full(grey.shape, 255, np.uint8), warp, size)
    # Every interpolation tap, blur and local window must be inside observed pixels.
    valid = cv2.erode(mask, np.ones((19, 19), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) == 255
    if not np.any(valid):
        return False
    a = cv2.GaussianBlur(cv2.warpAffine(full, warp, size), (5, 5), 1)
    b = cv2.GaussianBlur(part, (5, 5), 1)
    errors = cv2.absdiff(a, b).max(axis=2)
    return errors[valid].mean() <= 4 and cv2.blur(errors, (11, 11))[valid].max() <= 18


def fragment_turns(reference: Image.Image, candidate: Image.Image) -> int | None:
    """Only for an otherwise unresolved portrait versus near-square fragment."""
    if min(*reference.size, *candidate.size) < 320:
        return None
    ratios = [max(im.size) / min(im.size) for im in (reference, candidate)]
    if not (1.28 <= max(ratios) <= 1.6 and min(ratios) <= 1.24):
        return None
    reverse = ratios[0] < ratios[1]
    first, clipped = (candidate, reference) if reverse else (reference, candidate)
    full_turn = int(first.width > first.height)
    part_turn = int(clipped.width < clipped.height)
    full = _thumbnail(first, full_turn)
    part = _thumbnail(clipped, part_turn)
    features = _features(full)
    supported = [k for k in (0, 2) if _match(full, features, np.ascontiguousarray(np.rot90(part, k)))]
    if len(supported) != 1:
        return None
    if any(_match(full, features, np.ascontiguousarray(flipped)) for flipped in (part[:, ::-1], part[::-1])):
        return None
    turns = part_turn + supported[0] - full_turn
    return (-turns if reverse else turns) % 4
