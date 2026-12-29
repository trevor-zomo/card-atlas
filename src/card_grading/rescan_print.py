"""Negative print evidence for two already oriented images of the same side."""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image


def _print_grey(image: Image.Image) -> np.ndarray:
    upright = image.width <= image.height
    size = (320, 448) if upright else (448, 320)
    grey = np.asarray(image.convert("L").resize(size))
    return grey if upright else np.ascontiguousarray(np.rot90(grey))


def _print_detail(grey: np.ndarray) -> np.ndarray:
    grey = grey.astype(np.float32)
    return cv2.GaussianBlur(grey, (0, 0), .9) - cv2.GaussianBlur(grey, (0, 0), 3)


def _projective(a: np.ndarray, b: np.ndarray) -> np.ndarray | None:
    """Follow stable image features to account for perspective between handheld views."""
    pts = cv2.goodFeaturesToTrack(a, 250, .015, 9)
    if pts is None or len(pts) < 24:
        return None
    other, valid, error = cv2.calcOpticalFlowPyrLK(a, b, pts, None, winSize=(17, 17), maxLevel=2)
    use = (valid.astype(bool) & (error < 25)).ravel()
    if use.sum() < 24:
        return None
    warp, mask = cv2.findHomography(pts[use], other[use], cv2.RANSAC, 2., maxIters=500)
    if warp is None or mask.sum() < 24:
        return None
    inliers = pts[use][mask.ravel().astype(bool)]
    corners = np.float32([[[0, 0], [319, 0], [319, 447], [0, 447]]])
    if (cv2.contourArea(cv2.convexHull(inliers)) >= 320 * 448 / 4
            and np.max(np.abs(cv2.perspectiveTransform(corners, warp) - corners)) <= 60):
        return warp
    return None


def _affine(a: np.ndarray, b: np.ndarray) -> np.ndarray | None:
    """Shared layouts with changed print may still have a reliable broad affine fit."""
    left, right = (cv2.resize(g.astype(np.float32), (80, 112), interpolation=cv2.INTER_AREA) for g in (a, b))
    warp = np.eye(2, 3, dtype=np.float32)
    left_blur, right_blur = (cv2.GaussianBlur(g, (0, 0), 1) for g in (left, right))
    found = cv2.matchTemplate(right_blur, left_blur[16:-16, 12:-12], cv2.TM_CCOEFF_NORMED)
    x, y = cv2.minMaxLoc(found)[3]
    warp[:, 2] = x - 12, y - 16
    quality, warp = cv2.findTransformECC(left, right, warp, cv2.MOTION_AFFINE,
                                         (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 50, 1e-5))
    if (quality >= .65 and np.max(np.abs(warp[:, :2] - np.eye(2))) <= .1
            and np.max(np.abs(warp[:, 2])) <= 12):
        warp[:, 2] *= 4
        return np.vstack((warp, [0, 0, 1]))
    return None


def _print_mismatch(a: np.ndarray, b: np.ndarray) -> bool | None:
    try:
        warp = _projective(a, b)
        if warp is None:
            warp = _affine(a, b)
    except cv2.error:
        return None
    if warp is None:
        return None
    # Warp the comparison grid only. Leave feed markers and measured corner sites intact.
    a = _print_detail(a)
    flags = cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR
    visible = cv2.warpPerspective(np.ones_like(b), warp, (320, 448), flags=flags)
    b = cv2.warpPerspective(_print_detail(b), warp, (320, 448), flags=flags)
    different = usable = 0
    # Eight of 35 non-overlapping tiles must disagree across multiple rows and columns.
    for y in range(56, 393, 56):
        for x in range(48, 273, 56):
            box = np.s_[y - 24:y + 24, x - 24:x + 24]
            search = np.s_[y - 36:y + 36, x - 36:x + 36]
            detail = min(a[box].std(), b[box].std())
            if not visible[box].all() or detail < 8:
                continue
            usable += 1
            # Closely spaced digits can correlate even when they differ. Demand strong detail on both sides.
            limit = .70 if detail >= 16 else .65
            if all(cv2.matchTemplate(u[search], v[box], cv2.TM_CCOEFF_NORMED).max() < limit
                   for u, v in ((a, b), (b, a))):
                different += 1
                if different == 8:
                    return True
    return False if usable >= 8 else None


def print_disagreement(first: Image.Image, aligned: Image.Image) -> bool | None:
    """True calls for print review. None is inconclusive. No result establishes physical identity."""
    if min(*first.size, *aligned.size) < 320:
        return None
    a, b = _print_grey(first), _print_grey(aligned)
    if any(cv2.Laplacian(g[30:-30, 30:-30], cv2.CV_32F).std() < 8 for g in (a, b)):
        return None
    ab, ba = _print_mismatch(a, b), _print_mismatch(b, a)
    return ab if ab is ba else None


def conflicting_print(first: Image.Image, aligned: Image.Image) -> bool:
    return print_disagreement(first, aligned) is True
