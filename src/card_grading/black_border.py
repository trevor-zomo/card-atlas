"""Visual review of black borders. These rules never participate in grading.

The ordinary ink overlay includes shallow variation in the cut. Distinguish a
sustained loss of black ink from a single deep pixel, and check for narrow
lines separately. The units and thresholds describe appearance on a scan.
"""

from __future__ import annotations

import cv2
import numpy as np

# Depth of observed pale material *beyond* the usual transition. At 300 dpi
# these widths correspond to 2, 3, 4, 5 and 6 real pixels per scanline.
DEPTH_MM = (.16, .25, .33, .42, .50)
LEVELS = ("texture", "minor", "moderate", "severe")


def _pattern(span, area):
    """Length along one patch reaching each depth, in mm. Area is in mm²."""
    fine, light, deep, shoulder, core = span
    if deep >= 3.5 or core >= 1.5:
        return "broad"
    if (core >= .25 and area >= .16) or (deep >= 1 and shoulder >= .25):
        return "chip"
    if light >= .5 or fine >= 1.5:
        return "whitening"
    return "texture"


def _level(patterns, light, deep, tested):
    if "broad" in patterns or deep >= max(3.5, .07 * tested):
        return "severe"
    if "chip" in patterns:
        return "moderate"
    if "whitening" in patterns or light >= 1.5:
        return "minor"
    return "texture"


def _oriented(rgb, side):
    """Horizontal axis follows the edge. Vertical axis points into the card."""
    if side in ("left", "right"):
        rgb = rgb.swapaxes(0, 1)
    return rgb[::-1] if side in ("bottom", "right") else rgb


def _point(side, shape, along, inward):
    if side in ("right", "bottom"):
        inward = shape[int(side == "right")] - 1 - inward
    xy = [int(along), int(inward)]
    return xy[::-1] if side in ("left", "right") else xy


def _trace(rgb, side, px, along, origin, seeds):
    """Test straight paths from actual patches, allowing small gaps across ink.

    Look for a bright ridge with two darker shoulders in the black border
    first. Extend only along the same slope. A long ridge can also be a
    scratch, a scanner streak or a printed line. Keep one guide per edge.
    """
    image = _oriented(rgb, side)
    height, width = image.shape[:2]
    limit = round(8 * px)
    anchors = np.flatnonzero(seeds & (origin + limit <= height))
    if not len(anchors):
        return None
    # Bound the number of trials on high resolution scans. Read the pixels
    # at native resolution, sampling the paths at roughly 300 dpi.
    step = max(1, round(px * 25.4 / 300))
    anchors = anchors[::step]
    scale = px / step
    distance = np.arange(round(.45 * px), limit, step)
    gray = cv2.cvtColor(image[:int(origin[anchors].max()) + limit], cv2.COLOR_RGB2GRAY)
    pad = round(.34 * px)
    shoulder = np.maximum(np.roll(gray, pad, axis=1), np.roll(gray, -pad, axis=1))
    ridge = (cv2.subtract(gray, shoulder) >= 32) & (gray >= 50)
    ridge[:, :pad] = ridge[:, -pad:] = False
    kernel = np.ones((1, 2 * round(.10 * px) + 1), np.uint8)
    dark = cv2.dilate((ridge & (shoulder < 80)).astype(np.uint8), kernel)
    slopes = np.linspace(-1.65, 1.65, 81)
    offsets = np.rint(slopes[:, None] * distance).astype(int)
    n = round(1.65 * scale)
    x0, y0 = along[anchors], origin[anchors]
    near = dark[y0[:, None, None] + distance[:n], (x0[:, None, None] + offsets[:, :n]).clip(0, width - 1)]
    a, b = np.nonzero((near.mean(axis=2) >= .58) & (near[:, :, :round(.55 * scale)].mean(axis=2) >= .40))
    if not len(a):
        return None
    x = x0[a, None] + offsets[b]
    y = y0[a, None] + distance
    hit = cv2.dilate(ridge.astype(np.uint8), kernel)[y, x.clip(0, width - 1)].astype(bool)
    hit &= (x >= 0) & (x < width)
    hits = np.cumsum(hit, axis=1)
    # Require both an observed endpoint and evidence near it. Avoid
    # extrapolating across a white picture frame to unrelated detail.
    span = round(.85 * scale)
    good = (hit[:, span:] & (distance[span:] >= 3.25 * px)
            & (hits[:, span:] - hits[:, :-span] >= .5 * span)
            & (hits[:, span:] >= np.arange(span + 1, len(distance) + 1) * .62))
    paths, ends = np.nonzero(good)
    if not len(paths):
        return None
    ends += span
    choice = np.argmax(distance[ends] / step + hits[paths, ends] * .15 + near[a[paths], b[paths]].sum(axis=1) * .2)
    j, last = paths[choice], ends[choice]
    anchor = anchors[a[j]]
    start = _point(side, rgb.shape, along[anchor], origin[anchor])
    end = _point(side, rgb.shape, x[j, last], y[j, last])
    # Distinguish lines running toward an adjacent edge from lines
    # continuing into the print. Two sides may see the same corner line.
    towards_tip = min(x[j, last], width - 1 - x[j, last]) < 4 * px
    return {"start": start, "end": end, "inward_mm": round(float(distance[last] / px), 2),
            "region": "corner" if towards_tip else "interior", "anchor": int(anchor)}


def assess(rgb, side, dpi, strip, mask, patches, confidence):
    """Calibrate a dark edge using only measured pixels from the original mask."""
    px = dpi / 25.4
    valid, _, x, y, sample, _, ink = strip
    vertical = side in ("left", "right")
    along = (y if vertical else x)[:, 0]
    origin = (x if vertical else y)[:, 0]
    if side in ("right", "bottom"):
        origin = rgb.shape[int(vertical)] - 1 - origin
    # On a miscut sheet the bright inner frame, even a letter from the
    # next card, may be flush with the cut. Check the whole nearby strip
    # and exclude a suspect patch as a unit, including its darker fringe.
    close = sample[:, :round(.85 * px)]
    white = (close.min(axis=2) >= 220).sum(axis=1) >= max(2, round(.19 * px))
    reliable = valid & (ink.max(axis=1) <= 75) & ~white
    occupied = mask.any(axis=1)
    changes = np.flatnonzero(np.diff(np.r_[False, occupied, False])).reshape(-1, 2)
    # Patches are sorted by the original ink inspector. Retain those
    # indices so the overlay and calibrated result refer to the same pixels.
    centers = np.array([m["focus"][int(vertical)] for m in patches], dtype=int) - along[0]
    groups = changes[np.searchsorted(changes[:, 1], centers, side="right")]
    sites = []
    widths = mask.sum(axis=1) / px
    seeds = np.zeros_like(valid)
    for a, b in groups:
        color = sample[a:b][mask[a:b]]
        if ((~reliable[a:b]).mean() >= .18 or np.median(color.mean(axis=1)) >= 208
                or (color.min(axis=1) > 220).mean() >= .25):
            reliable[a:b] = False
            sites.append("print")
            continue
        depth = widths[a:b] * reliable[a:b]
        extent = (depth[:, None] >= DEPTH_MM).sum(axis=0) / px
        sites.append(_pattern(extent, depth.sum() / px))
        seeds[a:b] = reliable[a:b]
    tested = reliable.sum() / px
    info = {"tested_mm": round(float(tested), 2), "sites": sites}
    if confidence == "low" or valid.sum() < 10 * px:
        return info | {"level": "unknown", "reason": "coverage"}
    if reliable.mean() < .65 or tested < 10:
        return info | {"level": "unknown", "reason": "print"}
    # Leave room for a half-millimetre incursion after the first rim pixel.
    if mask.shape[1] - 1 < DEPTH_MM[-1] * px:
        return info | {"level": "unknown", "reason": "narrow"}
    real = widths * reliable
    light = float((real >= DEPTH_MM[1]).sum() / px)
    deep = float((real >= DEPTH_MM[2]).sum() / px)
    level = _level(sites, light, deep, tested)
    lower_bound = any(m["at_limit"] and s != "print" for m, s in zip(patches, sites, strict=True))
    info.update(level=level, lower_bound=lower_bound, light_mm=round(light, 2), deep_mm=round(deep, 2),
                deep_pct=round(100 * deep / tested, 1))
    # The viewer opens on the patch most representative of this level.
    rank = ("print", "texture", "whitening", "chip", "broad")

    def key(i):
        a, b = groups[i]
        return rank.index(sites[i]), int((real[a:b] >= DEPTH_MM[2]).sum()), real[a:b].sum()

    if sites and any(site != "print" for site in sites):
        info["primary"] = max(range(len(sites)), key=key)
    line = _trace(rgb, side, px, along, origin, seeds)
    if line:
        anchor = line.pop("anchor")
        line["index"] = next(i for i, (a, b) in enumerate(groups) if a <= anchor < b)
        info["line"] = line
    return info
