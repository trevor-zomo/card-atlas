"""Keep images taken through plastic useful for cataloguing and out of grading."""

from __future__ import annotations

import cv2
import numpy as np

from card_grading import scans

DETECTED = "detected"
MANUAL = "manual"
REASON = "A sleeve or holder can hide the card’s edges and make reflections look like wear."
ADVICE = "You can identify the card and check prices. Use clear images of the loose card for grading."
PAUSED = "Automatic grading is paused for protected cards."
PAIR_REVIEW = "Check this physical copy before linking. Images through plastic will be excluded from measurements."


def held(row: dict) -> bool:
    """Protection describes the images in this capture, independent of the card's identity or cut."""
    return bool(row.get("protection"))


def nested(pixels: np.ndarray, mask: np.ndarray, inner: tuple, dpi: float | None,
           backing: tuple[np.ndarray, np.ndarray], *, declared: bool = False) -> bool:
    """Require a standard card inside a separate, oversized, cool-toned rim.

    An illustration inside white paper can look like a card inside a sleeve.
    Require both *physical* dimensions of the inner card, an enclosing contour
    larger than standard stock, and evidence along all four sides. A fitted
    outer rectangle alone could also enclose missing corners or two objects.
    """
    # Only an explicit declaration can use proportions without a physical
    # scale. This selects a crop, never a measured size or an automatic flag.
    if not dpi and declared:
        dpi = max(inner[1]) / scans.CARD_LONG_INCHES
    if not dpi or scans.card_size(*sorted(inner[1]), dpi, .035) != scans.STANDARD:
        return False
    corners = scans.ordered_corners(inner)
    gap = .6 * dpi / 25.4
    colour, padding = backing
    pale = True
    solid = True
    for start, end in zip(corners, np.roll(corners, -1, axis=0), strict=True):
        dx, dy = end - start
        outward = np.array([dy, -dx]) / np.hypot(dx, dy)
        line = start + (end - start) * np.linspace(.15, .85, 64)[:, None]
        # Sample a narrow band. On a JPEG a single row of glare or block
        # noise can obscure the boundary, especially after a half turn.
        band = line[None, :, :] + gap * np.array([1., 1.5, 2.])[:, None, None] * outward
        x, y = np.rint(band).astype(int).transpose(2, 0, 1)
        if (x.min() < 0 or y.min() < 0 or x.max() >= mask.shape[1] or y.max() >= mask.shape[0]):
            return False
        rim = pixels[y, x].astype(np.int16)
        cool = (rim[..., 2] >= rim[..., 0] + 4) & (rim.min(axis=2) >= 85) & (np.ptp(rim, axis=2) <= 65)
        pale &= (cool & (np.min(rim - colour, axis=2) >= 9)).any(axis=0).mean() >= .7
        solid &= (cool & (mask[y, x] != 0)).any(axis=0).mean() >= .7
        if not (pale or solid):
            return False

    if pale and not solid:
        # A clear sleeve can be brighter than the backing but below the normal
        # paper threshold. Relax that threshold only for this enclosure check.
        # Never change the feeder mask used for clipping or calibration.
        bright = cv2.inRange(pixels, tuple(float(v) + 9 for v in colour), (255, 255, 255))
        bright[padding] = 0
        mask = cv2.bitwise_or(mask, bright)
    area = inner[1][0] * inner[1][1]
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    outlines = [c for c in contours if cv2.contourArea(c) >= .1 * area]
    if len(outlines) != 1:
        return False
    outer = outlines[0]
    short, long = sorted(cv2.minAreaRect(outer)[1])
    if not (1.05 <= short / (dpi * scans.CARD_SHORT_INCHES) <= 1.32
            and 1.02 <= long / (dpi * scans.CARD_LONG_INCHES) <= 1.32
            and cv2.contourArea(outer) >= .93 * short * long):
        return False
    if any(cv2.pointPolygonTest(outer, (float(x), float(y)), True) < gap for x, y in corners):
        return False
    return True
