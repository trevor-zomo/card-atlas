"""Read-only, scale-normalized checks for local changes in printed surfaces.

A single scan records reflected light, not surface height. Paired shadows are
review cues only. Neither this module nor its caller should assign a grade.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Iterable

import cv2
import numpy as np
from PIL import Image

from card_grading import line_evidence, surface

PX = 300 / 25.4
MAX_SPOTS = 6
INSET = round(3 * PX)


def normalized(image: Image.Image, dpi: float) -> np.ndarray:
    rgb = np.asarray(image.convert("RGB"))
    if dpi == 300:
        return rgb
    return cv2.resize(rgb, None, fx=300 / dpi, fy=300 / dpi, interpolation=cv2.INTER_AREA)


def _ring(a, radius):
    """Fast square annulus for the initial search at half resolution."""
    def total(r):
        return cv2.boxFilter(a, -1, (2 * r + 1, 2 * r + 1), normalize=False)

    return (total(radius + 4) - total(radius)) / ((2 * radius + 9)**2 - (2 * radius + 1)**2)


def _seeds(ycc):
    small = cv2.resize(ycc, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    a = cv2.GaussianBlur(small.astype("f"), (3, 3), .65)
    y = a[:, :, 0]
    for r in (4, 7):
        mean = _ring(a, r)
        noise = np.sqrt(np.maximum(0, _ring(y * y, r) - mean[:, :, 0]**2))
        delta = a - mean
        contrast = np.maximum(np.abs(delta[:, :, 0]), 2.3 * np.hypot(delta[:, :, 1], delta[:, :, 2]))
        score = contrast / (noise + 6)
        score[noise > 10] = 0
        m = (INSET + 1) // 2
        score[:m] = score[-m:] = score[:, :m] = score[:, -m:] = 0
        peaks = cv2.dilate(score, np.ones((11, 11), np.uint8))
        ys, xs = np.where((score >= 2.45) & (score == peaks))
        for j in np.argsort(-score[ys, xs])[:28]:
            yield int(2 * xs[j] + 1), int(2 * ys[j] + 1), 2 * r


def _window(a, x, y, r):
    half = r + 7
    tile = a[y - half:y + half + 1, x - half:x + half + 1]
    smooth = cv2.GaussianBlur(tile, (5, 5), 1).astype("f")
    v, u = np.mgrid[-half:half + 1, -half:half + 1]
    d = np.hypot(u, v)
    core = d <= r
    annulus = (d >= r + 1) & (d <= half)
    bg = np.median(smooth[annulus], axis=0)
    return tile, smooth, bg, u, v, core, annulus


def _clusters(ycc):
    """Center a patch on a group of light grains instead of its brightest pixel."""
    gray = ycc[:, :, 0]
    detail = cv2.subtract(gray, cv2.GaussianBlur(gray, (5, 5), 1))
    bright = ((detail >= 18) & (cv2.subtract(gray, cv2.blur(gray, (19, 19))) >= 24)).astype("f")
    inside = cv2.boxFilter(bright, -1, (15, 15), normalize=False)
    surround = cv2.boxFilter(bright, -1, (31, 31), normalize=False) - inside
    score = inside - surround * .6
    score[(inside > 48) | (inside < 10)] = 0
    peaks = cv2.dilate(score, np.ones((15, 15), np.uint8))
    ys, xs = np.where((score >= 9) & (score == peaks))
    seen = set()
    for j in np.argsort(-score[ys, xs])[:100]:
        x, y = int(xs[j]), int(ys[j])
        if min(x, y, gray.shape[1] - x, gray.shape[0] - y) < INSET + 7:
            continue
        v, u = np.nonzero(bright[y-7:y+8, x-7:x+8])
        center = x + round(float(u.mean())) - 7, y + round(float(v.mean())) - 7
        if center not in seen:
            seen.add(center)
            yield center
        if len(seen) >= 24:
            break


def _hollow(tile, bg, core, u, v):
    """Look for a closed halo with an unchanged center, common in printed dots."""
    difference = np.linalg.norm(tile.astype(float) - bg, axis=2)
    weights = np.maximum(0, difference - 18) * core
    if weights.sum() < 240:
        return False
    x, y = (np.average(a, weights=weights) for a in (u, v))
    if max(abs(x), abs(y)) + 9 > tile.shape[0] // 2:
        return False
    angles = np.arange(16) * (np.pi / 8)
    radii = np.arange(10)[:, None]
    xx = np.rint(tile.shape[1] // 2 + x + radii * np.cos(angles)).astype(int)
    yy = np.rint(tile.shape[0] // 2 + y + radii * np.sin(angles)).astype(int)
    radial = difference[yy, xx]
    level = np.percentile(radial, 25, axis=1)
    peak = 3 + int(level[3:-1].argmax())
    return bool(level[peak] >= 24 and np.median(radial[:2]) < level[peak] * .52
                and np.median(radial[-1]) < level[peak] * .60)


def _measure(ycc, x, y, r):
    """Measure grain, paired lobes and color in a disk against its own local surround."""
    tile, sm, bg, u, v, core, ann = _window(ycc, x, y, r)
    lum = sm[:, :, 0] - bg[0]
    chroma = np.linalg.norm(sm[:, :, 1:] - bg[1:], axis=2)
    noise = lum[ann].std()
    if noise > 8 or chroma[ann].mean() > 6:
        return None
    changed = (np.abs(lum) > max(10, noise * 2.7)) | (chroma > 9)
    mark = changed & core
    if not 8 <= mark.sum() <= core.sum() * .73 or changed[ann].mean() > .085:
        return None
    # Reject a passing edge or a rule continuing well beyond this window.
    a, b = u[mark], v[mark]
    axes = np.linalg.eigvalsh(np.cov(a, b))
    if axes[0] < .06 * axes[1] or np.hypot(a.mean(), b.mean()) > r * .69:
        return None
    hi, lo = np.percentile(lum[core], [95, 5])
    color = np.percentile(chroma[core], 90)
    residual = tile[:, :, 0].astype(float) - sm[:, :, 0]
    grain, baseline = residual[core].std(), residual[ann].std()
    positive = (lum >= max(8, hi * .55)) & core
    negative = (lum <= min(-8, lo * .55)) & core
    gap = 0
    if positive.sum() >= 7 and negative.sum() >= 7:
        gap = np.hypot(u[positive].mean() - u[negative].mean(), v[positive].mean() - v[negative].mean())
    # A cluster of separated pale grains is stronger evidence of disturbed
    # texture than a smooth white dot, text or a single sharp print transition.
    flecks = (residual >= max(14, baseline * 3)) & core & (lum >= 8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(flecks.astype("uint8"))
    pieces = stats[1:, 4]
    scattered = int(np.count_nonzero((pieces >= 2) & (pieces <= 20)))
    bright = sm[positive]
    neutral = len(bright) and np.median(np.linalg.norm(bright[:, 1:] - 128, axis=1)) < 19
    if min(hi, -lo) > max(10, noise * 2.3) and gap > r * .48 and color < 9:
        kind = "pressure"
    elif (hi > 18 and hi > -2 * lo and grain > max(7, baseline * (1.45 if scattered >= 5 else 2)) and scattered >= 3
          and flecks.sum() < .20 * core.sum() and max(pieces, default=0) <= 23):
        kind = "abrasion"
    elif (hi > 42 and hi > -2 * lo and neutral and 9 <= positive.sum() <= .29 * core.sum()
          and bg[0] < 185 and (bg[0] + hi > 130 or hi > 70) and hi < 192):
        kind = "ink"
    elif (color > 16 and color > 4 * chroma[ann].mean() and chroma[core].max() < 54
          and max(abs(lo), hi) < 62 and (chroma[core] >= 12).sum() >= 26):
        kind = "color"
    else:
        return None
    if kind != "pressure" and _hollow(tile, bg, core, u, v):
        kind = "ring"
    return dict(x=x, y=y, radius=r, kind=kind, light=round(float(hi), 1), dark=round(float(lo), 1),
                color_shift=round(float(color), 1), grain=round(float(grain), 1), nearby=round(float(baseline), 1),
                area_mm2=round(float(mark.sum()) / PX**2, 3), separation_mm=round(float(gap) / PX, 2),
                flecks=scattered, contrast=round(float(max(hi, -lo, color * 2) / (noise + 5)), 2))


def spots(rgb):
    ycc = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    candidates = []
    for x, y, r in _seeds(ycc):
        observation = _measure(ycc, x, y, r)
        if observation:
            candidates.append(observation)
    for x, y in _clusters(ycc):
        observation = _measure(ycc, x, y, 8)
        if observation and observation["kind"] in ("abrasion", "ring"):
            candidates.append(observation)
    selected = []
    for item in sorted(candidates, key=lambda q: (q["kind"] != "pressure", -q["contrast"])):
        if not any(math.hypot(item["x"] - t["x"], item["y"] - t["y"]) < max(item["radius"], t["radius"])
                   for t in selected):
            selected.append(item)
    return selected


def _compare(original, copy, x, y, r):
    """Require similar surroundings before comparing local, background-subtracted colors.

    Reject a missing comparison when the other copy has a nearby displaced
    feature. A single translation applies to the whole patch.
    """
    half = r + 7
    margin = 5
    source, peer = [cv2.GaussianBlur(a[y - half - margin:y + half + margin + 1,
                                        x - half - margin:x + half + margin + 1], (5, 5), 1).astype("f")
                    for a in (original, copy)]
    source = source[margin:-margin, margin:-margin]
    d = np.hypot(*np.mgrid[-half:half + 1, -half:half + 1])
    ring = (d >= r + 1) & (d <= half)
    bg = np.median(source[ring], axis=0)
    other = np.median(peer[margin:-margin, margin:-margin][ring], axis=0)
    if np.max(abs(bg - other)) > 23:
        return "unclear"
    delta = source - bg
    signal = np.linalg.norm(delta, axis=2)
    region = (d <= r) & (signal > 13)
    if region.sum() < 8:
        return "unclear"
    core = np.where(region[:, :, None], delta, 0)
    # A relief pattern must reproduce both lobes, not merely the average color.
    other_delta = peer - other
    corr = cv2.matchTemplate(other_delta, core, cv2.TM_CCORR_NORMED)
    amplitude = cv2.matchTemplate(other_delta, core, cv2.TM_CCORR) / float((core * core).sum())
    valid = (amplitude > .48) & (amplitude < 1.85)
    if np.any(valid & (corr >= .65)):
        return "repeated"
    quiet = np.linalg.norm(other_delta[margin:-margin, margin:-margin], axis=2)
    if (np.percentile(quiet[ring], 90) < 20 and np.percentile(quiet[d <= r + 2], 96) <
            min(23, np.percentile(signal[region], 80) * .47) and amplitude.max() < .35):
        return "different"
    return "unclear"


def _tile(rgb, center, span, matrix=None):
    step = (np.eye(2) if matrix is None else matrix) * (span / 180)
    affine = np.column_stack((step, center - step @ [90, 90]))
    crop = cv2.warpAffine(rgb, affine, (180, 180), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderValue=(37, 41, 46))
    png = cv2.imencode(".png", cv2.cvtColor(crop, cv2.COLOR_RGB2BGR))[1]
    return base64.b64encode(png).decode("ascii")


def beside_line(gray, path):
    """Count small pale flecks away from the ridge, against parallel controls.

    Both samples in each comparison must be in bounds and on similar ink.
    Exclude the central +/-4 pixels so a clear line cannot support itself.
    """
    a, b = path
    length = np.linalg.norm(b - a)
    if length < 25:
        return None
    dx, dy = (b - a) / length
    n = round(length)
    u, v = np.linspace(a, b, n).T
    offsets = np.arange(-27, 28)[:, None]
    x, y = u - dy * offsets, v + dx * offsets
    valid = (x >= 5) & (x < gray.shape[1] - 5) & (y >= 5) & (y < gray.shape[0] - 5)
    strip = cv2.remap(gray, x.astype("f"), y.astype("f"), cv2.INTER_LINEAR)
    base = cv2.morphologyEx(strip, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
    near, far = np.r_[15:23, 32:40], np.r_[3:11, 44:52]
    good = valid[near] & valid[far] & (base[near] < 170) & (np.abs(base[near].astype(float) - base[far]) <= 17)
    if good.mean() < .34 or good.sum() < 225:
        return None

    def flecks(rows):
        mask = (cv2.subtract(strip[rows], base[rows]) > 23) & good
        isolated = np.vstack([mask[:8], np.zeros((2, n), bool), mask[8:]])
        _, _, stats, _ = cv2.connectedComponentsWithStats(isolated.astype("uint8"))
        areas = stats[1:, 4]
        small = (areas >= 2) & (areas <= 18)
        return float(areas[small].sum() / good.sum()), int(small.sum()), float(mask.sum() / good.sum())

    density, pieces, busy = flecks(near)
    control, _, other_busy = flecks(far)
    if max(busy, other_busy) > .16:
        return None
    return dict(density_pct=round(100 * density, 2), control_pct=round(100 * control, 2),
                flecks=pieces, pairs=int(good.sum()),
                elevated=pieces >= 3 and density > 2 * control and density - control > .015)


def _back_pressure(rgb, x, y, radius):
    """Require a second light/shadow pair near the projected center on quiet paper."""
    ycc = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
    if min(x, y, rgb.shape[1] - x, rgb.shape[0] - y) < INSET:
        return None
    usable = False
    for dx in (0, 3, -3):
        for dy in (0, 3, -3):
            _, sm, bg, _, _, _, ann = _window(ycc, x + dx, y + dy, radius)
            if (sm[ann, 0] - bg[0]).std() > 8 or np.linalg.norm(sm[ann, 1:] - bg[1:], axis=1).mean() > 6:
                continue
            usable = True
            hit = _measure(ycc, x + dx, y + dy, radius)
            if hit and hit["kind"] == "pressure":
                return True
    return False if usable else None


def inspect(front: Image.Image, back: Image.Image | None, dpi: float, pair: dict, lines: dict,
            copies: Iterable[tuple[str, Image.Image]] = ()) -> dict:
    """Return independent color patches and tests keyed to the existing line order."""
    result = {"spots": [], "lines": [], "references": [], "status": "checked"}
    if not math.isfinite(dpi) or dpi < 300 or min(front.size) * 300 / dpi < 150:
        return result | {"status": "low_resolution"}
    rgb = normalized(front, dpi)
    gray = line_evidence.gray(front, dpi)
    for trace in lines.get("findings", []):
        path = np.asarray(trace["path"]) * (300 / dpi)
        result["lines"].append(beside_line(gray, path))
    candidates = spots(rgb)
    if not candidates:
        return result
    references = {}
    for key, candidate in copies:
        aligned = surface.aligned_color(gray, candidate)
        if aligned is not None:
            references[key] = aligned
        if len(references) >= 3:
            break
    result["references"] = list(references)
    transform = line_evidence.register(pair, dpi) if back is not None else None
    reverse = None
    for item in candidates:
        x, y, r = item["x"], item["y"], item["radius"]
        center = np.array([x, y])
        matches = {k: _compare(rgb, other, x, y, r) for k, other in references.items()}
        # Repetition on one copy vetoes an apparent difference on any others.
        ref = min(matches, key=lambda k: ("repeated", "unclear", "different").index(matches[k]), default=None)
        item.update(comparison=matches.get(ref, "single"), comparisons=matches, reverse=None)
        if item["kind"] == "pressure" and transform and transform[2] >= 2 and pair.get("status") != "load":
            if reverse is None:
                reverse = normalized(back, dpi)
            matrix, shift, _ = transform
            mapped = matrix @ center + shift
            item["reverse"] = _back_pressure(reverse, *np.rint(mapped).astype(int), r)
        item["focus"] = (center * dpi / 300).round(2).tolist()
        item["radius_mm"] = round(r / PX, 2)
        item["span_mm"] = round(72 / PX, 2)
        item["front"] = _tile(rgb, center, 72)
        if ref is not None:
            item.update(copy_id=ref, copy=_tile(references[ref], center, 72))
        if item["kind"] == "pressure" and reverse is not None:
            item["back"] = _tile(reverse, mapped, 72, matrix)
        if item["comparison"] == "repeated":
            label = "repeated"
        elif item["kind"] == "ring":
            label = "print_check"
        elif item["reverse"]:
            label = "both"
        elif item["comparison"] == "different":
            label = "different"
        else:
            label = "uncertain"
        item["assessment"] = label
    priority = ("both", "different", "uncertain", "print_check", "repeated")
    candidates.sort(key=lambda m: (priority.index(m["assessment"]), m["kind"] != "pressure", -m["contrast"]))
    result.update(spots=candidates[:MAX_SPOTS], total=len(candidates))
    return result
