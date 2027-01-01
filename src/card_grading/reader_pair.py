"""Check for a repeated picture before accepting a two-sided local read."""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

_MIN_POINTS = 24
_REFINE = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 20, 1e-5)


def _grey(image: Image.Image) -> np.ndarray:
    size = tuple(max(1, round(side * 256 / max(image.size))) for side in image.size)
    return np.asarray(image.convert("L").resize(size))


def _features(grey: np.ndarray) -> tuple | None:
    points, descriptors = cv2.ORB_create(nfeatures=800, edgeThreshold=15).detectAndCompute(grey, None)
    if len(points) < _MIN_POINTS:
        return None
    return grey, np.float32([p.pt for p in points]), descriptors


def _interior(grey: np.ndarray, margin: float = .1) -> np.ndarray:
    y, x = (int(side * margin) for side in grey.shape)
    mask = np.zeros_like(grey)
    mask[y:-y, x:-x] = 1
    return mask


def _affine_match(a: np.ndarray, b: np.ndarray, warp: np.ndarray) -> bool:
    # A one-pixel offset can misalign every digit on a small numbered back.
    try:
        _, warp = cv2.findTransformECC(a, b, warp.astype(np.float32), cv2.MOTION_AFFINE, _REFINE)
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


def _band_match(target: np.ndarray, aligned: np.ndarray, mask: np.ndarray, axis: int) -> bool:
    """A common heading must not outweigh a different body of text."""
    from card_grading.rescan_print import _print_detail

    occupied = np.flatnonzero(mask.any(axis=1 - axis))
    if len(occupied) < 3:
        return False
    detail = None
    for band in np.array_split(occupied, 3):
        region = np.zeros_like(mask)
        if axis == 0:
            region[band] = mask[band]
        else:
            region[:, band] = mask[:, band]
        if cv2.computeECC(target, aligned, region) >= .95:
            continue
        # Shading can change across a scan. The registered type itself
        # must agree where the broader luminance pattern does not.
        if detail is None:
            detail = _print_detail(target), _print_detail(aligned)
        if not cv2.computeECC(*detail, region) >= .95:
            return False
    return True


def _print_match(a: np.ndarray, b: np.ndarray, warp: np.ndarray, *, strip_axis: int | None = None) -> bool:
    """Realign dense print without a scanner edge or uneven backing pulling the fit."""
    initial = np.float32([*warp, [0, 0, 1]])
    try:
        _, transform = cv2.findTransformECC(a, b, initial, cv2.MOTION_HOMOGRAPHY, _REFINE, _interior(b))
    except cv2.error:
        return False
    # Warping softens small type. Compensate on the stationary image only.
    aligned = cv2.warpPerspective(a, transform, b.shape[::-1])
    target = cv2.GaussianBlur(b, (3, 3), .5)
    # Check the central print separately so a shared heading cannot outweigh different stats.
    # Perspective can change area across the page. Check overlap in both directions.
    for margin in (.1, .25):
        left, right = _interior(a, margin), _interior(b, margin)
        mask = cv2.warpPerspective(left, transform, b.shape[::-1], flags=cv2.INTER_NEAREST) & right
        other = cv2.warpPerspective(right, transform, a.shape[::-1], flags=cv2.WARP_INVERSE_MAP) & left
        if (2 * cv2.countNonZero(mask) < cv2.countNonZero(right)
                or 2 * cv2.countNonZero(other) < cv2.countNonZero(left)
                or not cv2.computeECC(target, aligned, mask) >= .95):
            return False
        if margin == .1 and strip_axis is not None and not _band_match(target, aligned, mask, strip_axis):
            return False
    return True


def _panel(grey: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Trim only perfectly uniform scanlines at the ends of either axis."""
    y = np.flatnonzero(np.ptp(grey, axis=1))
    x = np.flatnonzero(np.ptp(grey, axis=0))
    if not len(x) or not len(y):
        return grey, np.zeros(2)
    return grey[y[0]:y[-1] + 1, x[0]:x[-1] + 1], np.array([x[0], y[0]])


def _panel_match(a: np.ndarray, b: np.ndarray, warp: np.ndarray) -> bool:
    """Check a truncated face against the corresponding strip of the full print."""
    a, offset = _panel(a)
    b, other = _panel(b)
    # Transfer the existing feature fit into the two panel coordinates.
    # Compare the smaller panel to its projected area on the other image.
    warp = warp.copy()
    warp[:, 2] += warp[:, :2] @ offset - other
    if a.size * abs(np.linalg.det(warp[:, :2])) > b.size:
        a, b = b, a
        warp = cv2.invertAffineTransform(warp)
    h, w = a.shape
    corners = np.float32([[(0, 0), (w, 0), (w, h), (0, h)]])
    x, y, width, height = cv2.boundingRect(cv2.transform(corners, warp))
    # A strip crosses the full interior on just one axis. Reject a shared
    # logo or text block, and shifts that put part of the panel off the card.
    clipped = []
    for axis, (start, end, size) in enumerate(((y, y + height, b.shape[0]), (x, x + width, b.shape[1]))):
        if start < -.1 * size or end > 1.1 * size:
            return False
        if start > .1 * size or end < .9 * size:
            clipped.append(axis)
    if len(clipped) != 1:
        return False
    x0, y0 = max(x, 0), max(y, 0)
    panel = b[y0:y + height, x0:x + width]
    if min(*panel.shape, *a.shape) < 32:
        return False
    warp[:, 2] -= (x0, y0)
    # Avoid aliasing small type when the clipped picture is enlarged to
    # thumbnail size. Area-average first, accounting for pixel centres.
    scale = np.linalg.norm(warp[:, 0])
    if scale < 1:
        if min(a.shape) * scale < 32:
            return False
        a = cv2.resize(a, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        warp[:, 2] += warp[:, :2] @ np.full(2, (.5 / scale) - .5)
        warp[:, :2] /= scale
    return _print_match(a, panel, warp, strip_axis=clipped[0])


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
    if _affine_match(a, b, warp):
        return True
    # Only try the more flexible fit on dense matches. Count each target descriptor once.
    matched = j[valid.ravel() != 0]
    if len(np.unique(matched)) < 2 * _MIN_POINTS:
        return False
    return _print_match(a, b, warp) or _panel_match(a, b, warp)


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
