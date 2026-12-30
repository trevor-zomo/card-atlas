"""Keep images taken through plastic useful for cataloguing and out of grading."""

from __future__ import annotations

import cv2
import numpy as np

from card_grading import scans

DETECTED = "detected"
MANUAL = "manual"
REUSED = "reused"
REUSE_ADVICE = ("This image also appears in a protected capture. Check the original protection label before "
                "confirming loose paper. Keep holders out of the feeder.")
REASON = "A sleeve or holder can hide the card’s edges and make reflections look like wear."
ADVICE = "You can identify the card and check prices. Use clear images of the loose card for grading."
PAUSED = "Automatic grading is paused for protected cards."
PAIR_REVIEW = "Check this physical copy before linking. Images through plastic will be excluded from measurements."


def held(row: dict) -> bool:
    """Protection describes the images in this capture, independent of the card's identity or cut."""
    return bool(row.get("protection"))


def shared(library, rows: list[dict], *, index=None) -> dict[str, str]:
    """Map exact reuses to their declared or detected source, independent of name or physical copy."""
    if len(rows) < 2 or not any(held(r) and r["protection"] != REUSED for r in rows):
        from card_grading.page_history import deleted_owners
        if not rows or not (index.earlier.deleted if index else deleted_owners(library)):
            return {}
    from card_grading.page_identity import protected_copies
    copies = protected_copies(library, rows, index=index)
    return {cid: next(iter(matches.values())) for cid, matches in copies.items()}


def mark_repeats(library, rows: list[dict], changed: set[str]) -> set[str]:
    """Mark all affected copies and report which scans just stopped supplying evidence."""
    if len(rows) < 2 or not any(held(r) for r in rows):
        from card_grading.page_history import deleted_owners
        if not rows or not deleted_owners(library):
            return set()
    from card_grading.page_identity import protected_copies
    marked = set()
    copies = protected_copies(library, rows, include_repeats=True)
    for row in rows:
        cid = row["card_id"]
        matches = copies.get(cid)
        if not matches or held(row) or (cid not in changed and changed.isdisjoint(matches.values())):
            continue
        row["protection"] = REUSED
        marked.add(cid)
        # A shared front does not turn a different back into a protected source.
        if len(matches) == 1:
            row["protected_input_sha256"] = next(iter(matches))
    return marked


def withdraw_measurements(rows: list[dict], changed: set[str]) -> None:
    """Clear derived grades in a reversible edit, keeping the protected face's source digest."""
    if not changed:
        return
    from card_grading import grader
    from card_grading.app_cards import MEASURE_COLUMNS

    for row in rows:
        if row["card_id"] in changed:
            grader.clear_grade_from_row(row)
            row.update(dict.fromkeys((*MEASURE_COLUMNS, "measurement_revision"), ""))


def check_image(library, rows: list[dict], row: dict) -> bool:
    """Also cover older catalogues which never copied the warning."""
    return held(row) or row["card_id"] in shared(library, rows)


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


def _side_support(pixels: np.ndarray, mask: np.ndarray, dpi: float | None) -> int:
    """Count 128 cross sections with *both* a distinct cool layer and a paper edge.

    A transparent layer may fall below the segmentation threshold or end partway
    down the page. A large contour alone is ambiguous with feeder shadow. Require
    two transitions per side at the same height and a plausible inner paper width.
    The measured points are only a reason to hold the image, never grading data.
    """
    if not dpi:
        return 0
    width, height = dpi * scans.CARD_SHORT_INCHES, dpi * scans.CARD_LONG_INCHES
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    # A sleeve edge can disconnect from the rest of the mask under JPEG
    # compression. Include fragments in the search extent only. Require one
    # dominant object and corroborate both edges against the original pixels.
    area = width * height
    pieces = [c for c in contours if cv2.contourArea(c) >= .01 * area]
    if sum(cv2.contourArea(c) >= .1 * area for c in pieces) != 1:
        return 0
    box = cv2.minAreaRect(np.concatenate(pieces))
    short, long = sorted(box[1])
    if not (1.04 <= short / width <= 1.32 and .965 <= long / height <= 1.32):
        return 0
    cx, cy = box[0]
    span_x, span_y = np.ptp(cv2.boxPoints(box), axis=0)
    if span_x > span_y:
        pixels = pixels.transpose(1, 0, 2)
        cx, cy = cy, cx
    mm = dpi / 25.4
    radius = max(1, round(.08 * mm))
    ys = np.rint(cy + height * np.linspace(-.4, .4, 128)).astype(int)
    offsets = width / 2 + np.arange(round(11 * mm), -round(5 * mm), -1)
    xs = np.rint(cx + np.array([[-1], [1]]) * offsets).astype(int)
    if (ys.min() < radius or ys.max() >= pixels.shape[0] - radius or
            xs.min() < 0 or xs.max() >= pixels.shape[1] or xs.shape[1] <= 2 * radius):
        return 0
    # Look inward on both sides. Average adjacent source lines to suppress noise.
    rows = ys[:, None] + np.arange(-radius, radius + 1)
    band = pixels[rows[None, :, :, None], xs[:, None, None, :]].mean(axis=2)
    before, after = band[:, :, :-2 * radius], band[:, :, 2 * radius:]
    step = (after - before).mean(axis=-1)
    paper = (step >= 32) & (before.mean(axis=-1) < 185) & (np.ptp(before, axis=-1) < 48)
    at = paper.argmax(axis=-1)
    span = xs[1, radius] - xs[0, radius] + 1
    inside = span - at.sum(axis=0)
    # Match the existing cool-rim photometric bounds on the darkening outer step.
    distance = (at[:, :, None] - np.arange(step.shape[-1])) / mm
    layer = ((distance >= .5) & (distance <= 8) & (step <= -12) &
             (after[..., 2] >= after[..., 0] + 4) &
             (after.min(axis=-1) >= 85) & (np.ptp(after, axis=-1) <= 65))
    outside = span - np.where(layer, -step, -1).argmax(axis=-1).sum(axis=0)
    # A streak can step back to the backing before the actual paper. Check
    # the near interior against the observed backing farther out on each side.
    far = band[:, :, :max(1, round(mm))].mean(axis=2)
    index = np.minimum(at + 2 * radius, after.shape[2] - 1)
    surface = np.take_along_axis(after, index[:, :, None, None], axis=2)[:, :, 0]
    distinct = np.max(np.abs(surface - far), axis=-1) >= 12
    pair = (paper.any(axis=-1) & layer.any(axis=-1) & distinct).all(axis=0)
    return int(np.count_nonzero(pair & (abs(inside / width - 1) <= .035) & (outside >= 1.025 * width)))


def suspect_layer(pixels: np.ndarray, mask: np.ndarray, dpi: float | None) -> bool:
    """Demand corroborating transitions on both sides across >=20% of samples."""
    return _side_support(pixels, mask, dpi) >= 26
