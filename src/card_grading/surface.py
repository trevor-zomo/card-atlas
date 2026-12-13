"""Surface cues in the inner print. A single view cannot confirm a physical scratch.

Use a common scale so a wider high-resolution image does not get more chances
to produce a thin line. Copies can veto repeated features, never corroborate
physical damage. This module has no access to the grading calculation.
"""

from __future__ import annotations

import base64

import cv2
import numpy as np

PX = 300 / 25.4
MIN_STREAK = round(4 * PX)
INSET = round(3.5 * PX)
MAX_CUES = 8


def _registration(reference, candidate):
    """Register the printed design, independent of the crop and quarter turns."""
    h, w = reference.shape
    small = cv2.resize(reference, (128, 128), interpolation=cv2.INTER_AREA)
    peer = cv2.resize(candidate, (128, 128), interpolation=cv2.INTER_AREA)
    center = small[24:-24, 24:-24]
    if min(center.std(), peer.std()) < 12:
        return None
    rotations = []
    for k in range(4):
        area = np.ascontiguousarray(np.rot90(peer, k)[14:-14, 14:-14])
        score = cv2.matchTemplate(area, center, cv2.TM_CCOEFF_NORMED).max()
        rotations.append((float(score), k))
    rotations.sort()
    best, turn = rotations[-1]
    if best < .72 or best - rotations[-2][0] < .12:
        return None
    other = np.ascontiguousarray(np.rot90(candidate, turn))
    if abs(other.shape[0] / other.shape[1] * w / h - 1) > .08:
        return None
    other = cv2.resize(other, (w, h), interpolation=cv2.INTER_AREA)
    if np.array_equal(reference, other):
        return None
    mask = np.zeros((h, w), np.uint8)
    mask[h // 8:-h // 8, w // 8:-w // 8] = 1
    features = cv2.goodFeaturesToTrack(reference, 140, .015, 15, mask=mask)
    if features is None or len(features) < 20:
        return None
    moved, ok, error = cv2.calcOpticalFlowPyrLK(reference, other, features, None, winSize=(25, 25))
    good = (ok.ravel() == 1) & (error.ravel() < 26)
    if good.sum() < 20:
        return None
    src = features.reshape(-1, 2)[good]
    affine, fit = cv2.estimateAffinePartial2D(moved.reshape(-1, 2)[good], src, ransacReprojThreshold=2.5)
    if (affine is None or fit.sum() < 20 or fit.mean() < .60
            or np.any(np.ptp(src[fit.ravel() == 1], axis=0) < [.4 * w, .4 * h])
            or abs(affine[0, 0] - 1) > .055 or abs(affine[1, 0]) > .06):
        return None
    warped = cv2.warpAffine(other, affine, (w, h))
    middle = np.s_[h // 6:-h // 6, w // 6:-w // 6]
    match = cv2.matchTemplate(warped[middle], reference[middle], cv2.TM_CCOEFF_NORMED)[0, 0]
    return (warped, turn, affine) if match > .85 else None


def _aligned(reference, candidate):
    registration = _registration(reference, candidate)
    return registration[0] if registration is not None else None


def aligned_color(reference, photo):
    """Apply exactly the same validated print transform to all three color channels."""
    registration = _registration(reference, np.asarray(photo.convert("L")))
    if registration is None:
        return None
    _, turn, affine = registration
    rgb = np.rot90(np.asarray(photo.convert("RGB")), turn)
    size = reference.shape[::-1]
    return cv2.warpAffine(cv2.resize(rgb, size, interpolation=cv2.INTER_AREA), affine, size)


def _spots(gray, hat):
    """Compact pale spots in quiet ink. A hollow center is a separate print-like cue."""
    binary = ((hat >= 48) & (gray >= 105)).astype(np.uint8)
    count, labels, stats, centers = cv2.connectedComponentsWithStats(binary)
    w, h, area = stats[:, 2:].T
    good = ((w >= 4) & (h >= 4) & (np.maximum(w, h) <= 11) & (np.minimum(w, h) >= .70 * np.maximum(w, h))
            & (area >= 10) & (area >= .28 * w * h))
    density = cv2.integral(binary)
    for k in np.flatnonzero(good):
        x, y = np.rint(centers[k]).astype(int)
        if min(x, y, gray.shape[1] - x, gray.shape[0] - y) <= INSET:
            continue
        # Exclude dense letters, logo detail and neighbouring highlights.
        r = 14
        patch_count = (density[y+r, x+r] - density[y-r, x+r] - density[y+r, x-r] + density[y-r, x-r])
        if patch_count > area[k] + 4:
            continue
        yy, xx = np.ogrid[-r:r, -r:r]
        disk = np.hypot(xx, yy)
        tile = np.s_[y-r:y+r, x-r:x+r]
        background = gray[tile][(disk > max(w[k], h[k]) * .7 + 1) & (disk < r)]
        if background.std() > 12:
            continue
        dy, dx = np.nonzero(labels[tile] == k)
        xs, ys = x - r + dx, y - r + dy
        contrast = float(np.median(gray[ys, xs]) - np.median(background))
        if contrast < 65 or contrast > 231:
            continue
        hollow = gray[y, x] <= np.median(background) + 25 and max(w[k], h[k]) >= 6
        yield {"kind": "ring" if hollow else "spot", "length_mm": round(float(max(w[k], h[k])) / PX, 2),
               "xy": (xs, ys), "contrast": round(contrast)}


def _segments(ridge):
    """Prefer a whole connected stroke over several short Hough detections."""
    binary = ridge.astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(binary)
    for k in np.flatnonzero(np.max(stats[:, 2:4], axis=1) >= MIN_STREAK * .70):
        if k == 0:
            continue
        x, y, w, h, count = stats[k]
        if count > max(w, h) * 4:
            continue
        yy, xx = np.nonzero(labels[y:y + h, x:x + w] == k)
        points = np.column_stack((xx + x, yy + y)).astype(np.float32)
        vx, vy, u, v = cv2.fitLine(points, cv2.DIST_L2, 0, .01, .01).ravel()
        offsets = points - [u, v]
        if np.percentile(np.abs(offsets @ [-vy, vx]), 95) <= 1.5:
            distance = offsets @ [vx, vy]
            yield (*points[distance.argmin()], *points[distance.argmax()])
    lines = cv2.HoughLinesP(binary, 1, np.pi / 360, 34, minLineLength=MIN_STREAK * .72, maxLineGap=3)
    if lines is not None:
        yield from lines.reshape(-1, 4)


def _streaks(gray, hat):
    """Require a narrow continuous light ridge with darker material on BOTH sides."""
    ridge = np.zeros_like(gray, dtype=bool)
    for dr, dc in ((3, 0), (0, 3), (2, 2), (-2, 2)):
        shoulder = np.maximum(np.roll(gray, (dr, dc), (0, 1)), np.roll(gray, (-dr, -dc), (0, 1)))
        ridge |= cv2.subtract(gray, shoulder) >= 32
    ridge &= (hat >= 34) & (gray >= 110)
    ridge[:INSET] = ridge[-INSET:] = ridge[:, :INSET] = ridge[:, -INSET:] = False
    taken = np.zeros_like(ridge)
    lines = sorted(_segments(ridge), key=lambda s: -np.hypot(s[2] - s[0], s[3] - s[1]))
    for x0, y0, x1, y1 in lines[:100]:
        length = float(np.hypot(x1 - x0, y1 - y0))
        if length < MIN_STREAK:
            continue
        offsets = np.arange(-5, 6)[:, None]
        n = round(length) + 1
        xs = np.rint(np.linspace(x0, x1, n) - (y1 - y0) / length * offsets).astype(int)
        ys = np.rint(np.linspace(y0, y1, n) + (x1 - x0) / length * offsets).astype(int)
        profile = gray[ys, xs].astype(float)
        left, right = np.median(profile[:3], axis=0), np.median(profile[-3:], axis=0)
        level = profile[4:7].max(axis=0)
        delta = level - np.maximum(left, right)
        good = (delta >= 32) & (np.abs(left - right) < 68) & (level >= 112)
        if good.mean() < .78 or taken[ys[5], xs[5]].mean() > .30:
            continue
        # Protect a printed rule or letter stem on a uniform field. A
        # candidate must cross real tone variation while staying lighter.
        ground = (left + right)[good] / 2
        varied = np.ptp(np.percentile(ground, [10, 90])) >= 40
        if np.mean(level[good] >= 241) > .70 or (
                not varied and not (length >= 5 * PX and good.mean() > .92 and np.std(level[good]) >= 9)):
            continue
        center = (np.abs(offsets) <= 1) & good & ridge[ys, xs]
        xx, yy = xs[center], ys[center]
        if not len(xx):
            continue
        taken[ys, xs] = True
        yield {"kind": "streak", "length_mm": round(length / PX, 2),
               "xy": (xx, yy), "contrast": round(float(np.median(delta[good])))}


def _compare(gray, warped, xy):
    """Check for the same stroke allowing up to half a mm of local print displacement."""
    xs, ys = xy
    # Compare the mark itself. Similar background artwork is insufficient.
    left, top = int(xs.min()) - 12, int(ys.min()) - 12
    region = np.s_[top:int(ys.max()) + 13, left:int(xs.max()) + 13]
    other = warped[region]
    if np.median(cv2.absdiff(gray[region], other)) > 20:
        return "unclear"
    hat = cv2.morphologyEx(other, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)))
    # Local contrast survives changes in ink density between print runs
    # better than absolute brightness. Use a single displacement for every
    # pixel of the feature, not separate nearest-neighbour matches.
    pattern = np.zeros_like(hat, dtype=np.uint8)
    pattern[ys - top, xs - left] = 1
    # A few grains of halftone can cover a small dot by chance. Require
    # a compact highlight with comparable brightness for those features.
    compact = max(np.ptp(xs), np.ptp(ys)) < MIN_STREAK / 2
    if compact:
        reference = (hat >= 36) & (other >= np.median(gray[ys, xs]) - 36)
        core = pattern[3:-3, 3:-3]
    else:
        reference = hat >= 18
        core = pattern[6:-6, 6:-6]
    scores = cv2.matchTemplate(reference.astype(np.uint8), core, cv2.TM_CCORR)
    overlap = float(scores.max() / core.sum())
    if overlap >= .65:
        return "repeated"
    if overlap <= .18 and (warped[ys, xs] < gray[ys, xs].astype(float) - 25).mean() > .70:
        return "different"
    return "unclear"


def _thumbnail(image, x, y):
    # Same scale, same coordinates. Do not rescale the two crops independently.
    tile = image[y - 36:y + 37, x - 36:x + 37]
    return base64.b64encode(cv2.imencode(".png", tile)[1]).decode("ascii")


def inspect(rgb, dpi, copies=()):
    """Return geometric cues only. Printed content and scanner streaks remain plausible."""
    scale = 300 / dpi
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    if scale != 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    if min(gray.shape) <= 2 * INSET + MIN_STREAK:
        return {"findings": [], "references": [], "status": "small"}
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    hat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
    findings = [*_streaks(gray, hat), *_spots(gray, hat)]
    refs = {}
    if findings:
        for card_id, photo in copies:
            aligned = _aligned(gray, np.asarray(photo.convert("L")))
            if aligned is not None:
                refs[card_id] = aligned
    for finding in findings:
        xy = finding.pop("xy")
        matches = {key: _compare(gray, image, xy) for key, image in refs.items()}
        # One matching design is enough to withhold an apparent defect.
        # A difference must survive every usable comparison.
        peer = next((k for k, v in matches.items() if v == "repeated"), None)
        if peer is None:
            peer = next((k for k, v in matches.items() if v == "unclear"), next(iter(matches), None))
        finding["comparison"] = matches.get(peer, "single")
        x, y = xy
        finding["focus"] = [round((float(v.mean()) + .5) / scale, 2) for v in (x, y)]
        finding["box"] = [round(v / scale, 2) for v in
                          (int(x.min()), int(y.min()), int(np.ptp(x)) + 1, int(np.ptp(y)) + 1)]
        if peer:
            cx, cy = round(float(x.mean())), round(float(y.mean()))
            finding.update(reference=peer, thumbnails=[_thumbnail(m, cx, cy) for m in (gray, refs[peer])])
        comparison = finding["comparison"]
        if comparison == "repeated":
            finding["assessment"] = "artwork"
        elif finding["kind"] == "ring":
            finding["assessment"] = "print_ring"
        elif comparison == "different":
            finding["assessment"] = "possible_scratch" if finding["kind"] == "streak" else "isolated_spot"
        else:
            finding["assessment"] = "unresolved"
    findings.sort(key=lambda mark: (mark["assessment"] == "unresolved", mark["comparison"] == "repeated",
                                    mark["kind"] != "streak", -mark["length_mm"], -mark["contrast"]))
    return {"findings": findings[:MAX_CUES], "count": len(findings), "references": list(refs), "status": "measured"}
