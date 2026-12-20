"""Optical clues in the original feed axes. These never authorize a grade or relax a crop."""

from __future__ import annotations

import numpy as np


def fit_overhang(corners: np.ndarray, rows: int) -> dict:
    """How far a fitted rectangle extends past the last real pixel centers.

    These are fitted coordinates, not estimates of missing paper. A skewed
    corner can extend beyond row zero even if another part of the edge has
    ample surround. Nearest source pixels cease to exist half a pixel out.
    """
    top, bottom = float(corners[:, 1].min()), float(corners[:, 1].max())
    return {"leading": max(0, round(-top)), "trailing": max(0, round(bottom - (rows - 1)))}


def edge_shadow(strip: np.ndarray, dpi: int) -> dict | None:
    """Look for a neutral dark ramp followed by a rebound going into a page.

    A shadow on the backing can reach row zero even when a paper edge is
    visible farther in. Printed borders can also be dark. Report the observed
    trough only, without turning it into clearance or extrapolating to a tip.
    """
    px = dpi / 25.4
    depth, width = min(len(strip), round(2 * px)), strip.shape[1]
    if dpi < 300 or width < 20 * px or depth < round(.6 * px):
        return None
    # Avoid the worn tips. Each location gets an independent 0.8 mm median
    # so a tilted edge need not hit the same row across the entire card.
    count = 21
    centers = np.linspace(1.5 * px, width - 1.5 * px - 1, count).round().astype(int)
    radius = round(.4 * px)
    sample = strip[:depth, centers[:, None] + np.arange(-radius, radius + 1)]
    profile = np.median(sample, axis=2)
    levels = profile.mean(axis=2)
    # Find the first dark section with a substantial recovery within 0.17 mm.
    span = max(2, round(.17 * px))
    ahead = np.lib.stride_tricks.sliding_window_view(levels[1:], span, axis=0).max(axis=-1)
    rebound = (levels[:-span] < 65) & (ahead - levels[:-span] >= 23)
    valid = rebound.any(axis=0)
    start = rebound.argmax(axis=0)
    cols = np.arange(count)
    valley = levels[start[:, None] + np.arange(span + 1), cols[:, None]]
    minimum = start + valley.argmin(axis=1)
    # Reject a single abrupt ink boundary, a colored band, and noisy changes
    # of direction. Thresholds are RGB levels on the incoming 8-bit page.
    drop = levels[0] - levels[minimum, cols]
    before = np.arange(depth - 1)[:, None] < minimum
    steps = np.where(before, -np.diff(levels, axis=0), 0)
    valid &= (drop >= 48) & (steps.max(axis=0) < drop * .70) & (steps.min(axis=0) >= -9)
    valid &= (steps >= 5).sum(axis=0) >= 3
    valid &= np.where(before, np.ptp(profile[:-1], axis=-1), 0).max(axis=0) <= 23
    if valid.sum() <= count // 2:
        return None
    return {"hits": int(valid.sum()), "sections": count,
            "trough_mm": round(float(np.median(minimum[valid])) / px, 3)}


def inspect(pixels: np.ndarray, corners: np.ndarray, dpi: int, tight_mm: dict) -> dict:
    """Only test the portions of a physical page with no measurable gap."""
    shadows = {}
    for edge, left, right in (("leading", 0, 1), ("trailing", 3, 2)):
        if tight_mm.get(edge) == 0:
            first, last = max(0, round(corners[left, 0])), min(pixels.shape[1], round(corners[right, 0]) + 1)
            strip = pixels[:, first:last]
            shadows[edge] = edge_shadow(strip if edge == "leading" else strip[::-1], dpi)
    # The midpoint needs half this much extra room to protect the nearer
    # tip. Use the fitted width of this card, including nonstandard sizes.
    rise = abs(float(corners[1, 1] - corners[0, 1])) * 25.4 / dpi
    return {"skew_span_mm": round(rise, 3), "fit_overhang_px": fit_overhang(corners, len(pixels)), "shadows": shadows}


def channels(pages: list[dict], target_mm: float) -> list[dict]:
    """Summarize first/second duplex images, independent of artwork or feed edge A/B.

    Older reports keep their original gap estimates. Missing measurements
    count as unknown, including earlier pages without the shadow diagnostic.
    """
    results = []
    for index in (1, 2):
        group = [p for p in pages if (p["number"] - 1) % 2 == index - 1]
        gaps = [p.get("tight_mm", {}) for p in group]
        result = {"channel": index, "pages": len(group), "target_mm": target_mm}
        for edge in ("leading", "trailing"):
            values = [g[edge] for g in gaps if g.get(edge) is not None]
            checks = [p["shadows"][edge] for p in group if edge in p.get("shadows", {})]
            result[edge] = {"contacts": values.count(0), "measured": len(values), "min_mm": min(values, default=None),
                            "shadow_checks": len(checks), "shadow_signs": sum(bool(item) for item in checks)}
        measured = [g for g in gaps if g.get("leading") is not None and g.get("trailing") is not None]
        result["both_measured"] = len(measured)
        result["both_clear"] = sum(min(g["leading"], g["trailing"]) >= target_mm for g in measured)
        results.append(result)
    return results
