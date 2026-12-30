"""Test how the measured corner setbacks depend on the nearby edge samples."""

from __future__ import annotations

from dataclasses import replace
from itertools import product

import numpy as np

from card_grading import condition, severity

BLOCKS = 6
# Two disjoint fits, plus one omission of each contiguous piece of the edge.
FITS = BLOCKS + 2
MIN_FITS = 6


def _fits(edge, band, dpi):
    """Keep local edge evidence spread along the band, including both disjoint halves."""
    positions = edge["position"]
    indices = np.flatnonzero(band)
    if len(indices) < 20:
        return []
    blocks = np.arange(len(indices)) * BLOCKS // len(indices)
    masks = [blocks % 2 == k for k in (0, 1)] + [blocks != k for k in range(BLOCKS)]
    usable = edge["visible"] & np.isfinite(positions)
    lines = []
    for number, mask in enumerate(masks):
        sample = indices[mask]
        selected = sample[usable[sample]]
        line = None
        if len(selected) >= .55 * len(sample):
            line = condition._line(selected, positions[selected], 10)
        if line is not None:
            residual = np.abs(positions[selected] - (line[0] * selected + line[1]))
            if np.median(residual) <= max(1., .1 * dpi / 25.4):
                lines.append(line)
                continue
        if number < 2:
            return []
    return lines if len(lines) >= MIN_FITS else []


def _refit(outline, name, dpi):
    """Refit both lines in the deskewed grid, using the same material and rays as the grader."""
    edges, field = outline.edges, outline.material
    v, h = condition.CORNERS[name]
    if not edges[v]["line"] or not edges[h]["line"]:
        return None
    x, y = condition._meeting(edges[v]["line"], edges[h]["line"], name, field.shape)
    vertical, horizontal = (_fits(edges[side], band, dpi) for side, _, band in
                            condition._corner_bands(name, x, y, edges, dpi))
    if not vertical or not horizontal:
        return None
    points = np.array([condition._meeting(a, b, name, field.shape, y) for a, b in product(vertical, horizontal)])
    height, width = field.shape
    if (not np.isfinite(points).all() or (points < .5).any() or (points > [width - 1.5, height - 1.5]).any()):
        return None
    return condition._setbacks(field, name, points, dpi)


def _readings(side, view, outline, dpi):
    for name in condition.CORNERS:
        key = "".join(part[0] for part in name.split("-"))
        corner = view["corners"][key]
        row = dict(side=side, place=name, key=key, reason=corner["reason"], wear=None,
                   low=None, high=None, median=None, fits=0)
        if corner.get("provisional"):
            row["reason"] = "feed_ambiguity"
        elif corner["point"] is not None:
            wear = outline.wear[name]
            row["wear"] = wear
            if len(view["cut_edge_candidates"]) > 1 and set(condition.CORNERS[name]) & set(view["cut_edge_candidates"]):
                row["reason"] = "feed_ambiguity"
            elif view["corner_support_pct"].get(key, 0) < 70:
                row["reason"] = "weak_fit"
            elif (values := _refit(outline, name, dpi)) is None:
                row["reason"] = "unstable"
            elif max(wear, values.max()) >= condition.CORNER_REACH_MM - .25 * 25.4 / dpi:
                row["reason"] = "range_limit"
            else:
                row.update(low=min(wear, float(values.min())), high=max(wear, float(values.max())),
                           median=float(np.median(values)), fits=len(values))
        yield row


def _trial(looks, readings, field, centre, dpi, cut_off):
    trial = {}
    for side, look in looks.items():
        changes = {r["place"]: r[field] for r in readings if r["side"] == side and r["fits"]}
        trial[side] = replace(look, wear=look.wear | changes) if changes else look
    return severity.scan_ceiling(trial, centre, dpi, cut_off)


def _summarize(looks, readings, centre, dpi, cut_off):
    """Preserve marks, centering, coverage, resolution and the one-corner allowance."""
    baseline = severity.scan_ceiling(looks, centre, dpi, cut_off)
    tested = [r for r in readings if r["fits"]]
    # A possible tip may still cap the assessment, even if it has no
    # independent fit. A tight interval for the other tips cannot bound it.
    provisional = any(look and look.provisional for look in looks.values())
    incomplete = provisional or any(r["wear"] is not None and not r["fits"] for r in readings)
    low = high = median = None
    if baseline is not None and tested:
        # A larger setback cannot loosen a wear limit. Re-score the endpoints
        # together to include ties and the changing allowance on each face.
        low = _trial(looks, tested, "high", centre, dpi, cut_off)
        high = _trial(looks, tested, "low", centre, dpi, cut_off)
        median = _trial(looks, tested, "median", centre, dpi, cut_off)
        for r in tested:
            r["less"] = _trial(looks, [r], "low", centre, dpi, cut_off)
            r["more"] = _trial(looks, [r], "high", centre, dpi, cut_off)
    if provisional:
        low = high = median = None
    if baseline is None:
        status = "unavailable"
    elif not tested or low is None or high is None or incomplete:
        status = "limited"
    elif low != high:
        status = "borderline"
    else:
        status = "stable"
    if status == "unavailable":
        action = "coverage"
    elif status == "limited":
        action = "check_edges"
    elif status == "borderline":
        action = "higher_dpi" if dpi < condition.FINE_DPI else "inspect"
    else:
        action = "none"
    return dict(baseline=baseline, status=status, action=action, low=low, high=high, median=median,
                measured=sum(r["wear"] is not None for r in readings), tested=len(tested), corners=readings)


def inspect(views, outlines, looks, centre, dpi, cut_off):
    """Read-only diagnostics for a checked pair. No missing tip can become a measured tip."""
    readings = [r for side in ("front", "back") for r in _readings(side, views[side], outlines[side], dpi)]
    summary = _summarize(looks, readings, centre, dpi, cut_off)
    for reading in readings:
        for name in ("low", "high", "median", "wear"):
            if reading[name] is not None:
                reading[name] = round(reading[name], 5)
    return summary
