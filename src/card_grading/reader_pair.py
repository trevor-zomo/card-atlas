"""Check for a repeated picture before accepting a two-sided local read."""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

_MIN_POINTS = 24


def _grey(image: Image.Image) -> np.ndarray:
    size = tuple(max(1, round(side * 256 / max(image.size))) for side in image.size)
    return np.asarray(image.convert("L").resize(size))


def _features(grey: np.ndarray) -> tuple | None:
    points, descriptors = cv2.ORB_create(nfeatures=800, edgeThreshold=15).detectAndCompute(grey, None)
    if len(points) < _MIN_POINTS:
        return None
    return grey, np.float32([p.pt for p in points]), descriptors


def _interior(grey: np.ndarray) -> np.ndarray:
    y, x = (side // 10 for side in grey.shape)
    mask = np.zeros_like(grey)
    mask[y:-y, x:-x] = 1
    return mask


def _matches(first: tuple, second: tuple) -> bool:
    a, points, desc = first
    b, other, target = second
    # A common number, logo or border can match well. Require agreement across the actual overlap.
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(desc, target, k=2)
    good = [(m.queryIdx, m.trainIdx) for m, n in pairs if m.distance < .7 * n.distance]
    if len(good) < _MIN_POINTS:
        return False
    i, j = np.int32(good).T
    warp, valid = cv2.estimateAffinePartial2D(points[i], other[j], ransacReprojThreshold=2.)
    if warp is None or cv2.countNonZero(valid) < _MIN_POINTS:
        return False
    # A one-pixel offset can misalign every digit on a small numbered back.
    try:
        _, warp = cv2.findTransformECC(a, b, warp.astype(np.float32), cv2.MOTION_AFFINE,
                                       (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 20, 1e-5))
    except cv2.error:
        return False
    # Compare the print, excluding common borders. At least half of each interior must overlap.
    left, right = _interior(a), _interior(b)
    size = b.shape[::-1]
    mask = cv2.warpAffine(left, warp, size) & right
    area = cv2.countNonZero(left) * abs(np.linalg.det(warp[:, :2]))
    if 2 * cv2.countNonZero(mask) < max(cv2.countNonZero(right), area):
        return False
    return cv2.computeECC(b, cv2.warpAffine(a, warp, size), mask) >= .95


def repeated_face(front: Image.Image, back: Image.Image) -> bool:
    """A positive result calls for pair review. A negative result never authenticates a pair."""
    a, b = _grey(front), _grey(back)
    if min(*a.shape, *b.shape) < 32 or (first := _features(a)) is None:
        return False
    for candidate in (b, cv2.flip(b, 1)):
        second = _features(candidate)
        if second and (_matches(first, second) or _matches(second, first)):
            return True
    return False
