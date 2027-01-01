"""Visual cues for the defect inspector. These hypotheses never enter condition grading."""

from __future__ import annotations

import math

import cv2
import numpy as np

from card_grading import condition

# Review thresholds, in physical units. Also require more than one pixel at the
# working resolution. A binary stock mask cannot resolve individual paper fibres.
PROFILE_MM = 2.0
PATCH_MM2 = 0.025
LOW_CONFIDENCE = {"partial_contour", "range_limit", "weak_fit", "feed_ambiguity"}


def _inward(a: np.ndarray, name: str) -> np.ndarray:
    """Orient the two outside edges at the top and left, without resampling."""
    if "bottom" in name:
        a = a[::-1]
    if "right" in name:
        a = a[:, ::-1]
    return a


def _profiles(outline: condition._Outline, name: str, px: float, paths: list):
    """Cross the paper along rows and columns near the tip, relative to the fitted edges.

    Use the same material field as diagonal wear. The edge-fitting field alone can
    mistake dark printing on the back for gaps. Don't bridge runs with no crossing.
    """
    field = _inward(outline.material, name)
    x, y = outline.points[name]
    if "right" in name:
        x = field.shape[1] - 1 - x
    if "bottom" in name:
        y = field.shape[0] - 1 - y
    for side, plane, u, v in zip(condition.CORNERS[name], (field, field.T), (x, y), (y, x), strict=True):
        start = max(0, math.floor(u - .35 * px))
        stop = math.ceil(u + (condition.CORNER_REACH_MM + condition.CORNER_STAY_MM) * px)
        i = math.ceil(v + .05 * px)
        strip = plane[i:math.ceil(v + PROFILE_MM * px), start:stop]
        along = np.arange(i, i + len(strip)) - v
        if strip.shape[1] < condition.RUN:
            yield side, along / px, np.full(len(strip), np.nan)
            continue
        cross = condition._first_card(strip)
        cross[cross <= 0] = np.nan
        # Keep the actual crossings for the optional loupe overlay, in the
        # same aligned pixel grid as the mark masks. Never draw across a gap.
        vertical = side in ("left", "right")
        cols, rows = start + cross, v + along
        if not vertical:
            cols, rows = rows, cols
        cols = field.shape[1] - .5 - cols if "right" in name else cols + .5
        rows = field.shape[0] - .5 - rows if "bottom" in name else rows + .5
        runs = np.flatnonzero(np.diff(np.r_[False, np.isfinite(cross), False]))
        for a, b in runs.reshape(-1, 2):
            if b - a > 1:
                paths.append(np.column_stack((cols[a:b], rows[a:b])).round(2).tolist())
        slope = outline.edges[side]["line"][0]
        if ("bottom" if vertical else "right") in name:
            slope = -slope
        yield side, along / px, (start + cross - u - along * slope) / px


def _rounded(along: np.ndarray, depth: np.ndarray, wear: float, px: float) -> bool:
    """A tangent quarter circle should explain each shoulder better than a straight cut."""
    radius = wear / (math.sqrt(2) - 1)
    use = (along < radius) & np.isfinite(depth)
    if use.sum() < 4:
        return False
    t = along[use]
    arc = radius - np.sqrt(np.maximum(0, radius**2 - (radius - t)**2))
    flat = np.maximum(0, math.sqrt(2) * wear - t)
    error = np.abs(depth[use] - arc)
    return (np.mean(error) < max(.045, .75 / px)
            and np.mean(error) < .85 * np.mean(np.abs(depth[use] - flat))
            and np.max(error) < max(.12, 1.6 / px))


def _excursions(depth: np.ndarray, threshold: float, px: float) -> list[tuple[int, int]]:
    """Short runs bounded on *both* sides by a return to the edge, with no missing samples."""
    ends = np.flatnonzero(np.diff(np.r_[False, depth >= threshold, False]))
    result = []
    for start, stop in ends.reshape(-1, 2):
        if not max(2, round(.06 * px)) <= stop - start <= round(.85 * px):
            continue
        if start < 2 or stop + 2 > len(depth):
            continue
        flanks = np.r_[depth[start - 2:start], depth[stop:stop + 2]]
        if np.all(np.abs(flanks) < threshold * .6):
            result.append((int(start), int(stop)))
    return result


def _shape(outline: condition._Outline, name: str, dpi: float, flags: list[str], paths: list) -> list[dict]:
    px = dpi / 25.4
    wear = outline.wear[name]
    profiles = list(_profiles(outline, name, px, paths))
    if wear >= condition.CORNER_REACH_MM - .25 / px:
        flags.append("range_limit")
    if any(len(d) < 6 or np.isfinite(d).mean() < .85 for _, _, d in profiles):
        flags.append("partial_contour")
    cues = []
    if not LOW_CONFIDENCE.intersection(flags):
        if wear >= max(.12, 3 / px) and all(_rounded(t, d, wear, px) for _, t, d in profiles):
            cues.append({"kind": "rounding"})
        for edge, along, depth in profiles:
            # Multiple separate projections past the fitted edge. A single pixel,
            # a notch and a continuous offset are all insufficient evidence.
            if dpi >= condition.FINE_DPI and "shading" not in flags:
                tufts = _excursions(-depth, max(.10, 2.25 / px), px)
                if len(tufts) >= 2:
                    cues.append({"kind": "fraying", "edge": edge, "projections": len(tufts)})
            dents = [(i, j) for i, j in _excursions(depth, max(.16, 2.5 / px), px)
                     if along[i] > wear and j - i >= max(2, round(.12 * px))]
            if dents:
                i, j = max(dents, key=lambda run: np.max(depth[slice(*run)]))
                cues.append({"kind": "ding", "edge": edge, "depth_mm": round(float(depth[i:j].max()), 3),
                             "distance_mm": round(float(along[i:j].mean()), 3)})
    if wear > condition.CORNER_LIMITS[10] and not any(c["kind"] == "rounding" for c in cues):
        cues.append({"kind": "tip_wear"})
    return cues


def colour_cues(kind: str, name: str, stock: np.ndarray, marks: np.ndarray, shadow: np.ndarray,
                rgb: np.ndarray, dpi: float, patches: dict | None = None) -> list[dict]:
    """Look for substantial connected patches on remaining stock, outside the shadow mask."""
    px = dpi / 25.4
    cues = []
    if patches is not None:
        patches["clear"] = _inward(stock & ~marks, name)
    if shadow.any():
        cues.append({"kind": "scanner_shadow", "pixels": int(shadow.sum())})
    patch = _inward(marks & ~shadow & stock, name)
    if not patch.any():
        return cues
    # Exclude thin transition lines. On an inked border require light paper
    # near a physical edge. A dark-ink transition alone can trigger the mark mask.
    colour = _inward(rgb, name).astype(float)
    if kind != "plain":
        patch &= (colour.mean(axis=2) >= 115) & (colour[:, :, 0] - colour[:, :, 2] >= 5)
    paper = _inward(stock, name)
    rim = max(3, round(.18 * px))
    near = np.zeros_like(paper)
    near[:rim + 1] = near[:, :rim + 1] = True
    near |= cv2.dilate((~paper).astype(np.uint8), np.ones((2 * rim + 1,) * 2, np.uint8)).astype(bool)
    # A few pixels past the shadow can still be part of the same gradient.
    # Require a patch extending well into the paper with distinct tone or hue.
    inside = np.minimum(*np.indices(patch.shape)) >= round(.32 * px)
    clean = _inward(stock & ~marks, name)
    if kind == "plain" and clean.any():
        delta = np.median(colour[clean], axis=0) - colour
        inside &= (np.ptp(delta, axis=2) >= 22) | (delta.mean(axis=2) >= 32)
    # A patch can wrap around both edges without reaching the diagonal.
    # Check its thickness anywhere on the stock, independent of window size.
    mask = patch.astype(np.uint8)
    width = max(3, round(.22 * px))
    core = cv2.erode(mask, np.ones((width, width), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    areas = {}
    for k in range(1, count):
        _, _, w, h, size = stats[k]
        if size < max(5, PATCH_MM2 * px**2) or min(w, h) < max(2, round(.10 * px)):
            continue
        blob = labels == k
        if kind != "plain" and (blob & near).any():
            if not (blob & core).any():
                continue
            cue = "chipping"
        elif (blob & inside & ~near).sum() >= max(4, .016 * px**2):
            cue = "discoloration"
        else:
            continue
        areas[cue] = areas.get(cue, 0) + int(size)
        if patches is not None:
            # Save only the pixels that actually passed this test. Rescans
            # must agree on the location, even when two cues share a corner.
            if cue not in patches:
                patches[cue] = np.zeros_like(blob)
            patches[cue] |= blob
    cues.extend({"kind": cue, "area_mm2": round(area / px**2, 3)} for cue, area in areas.items())
    if not areas and (marks & ~shadow).sum() > stock.sum() * condition.CORNER_MARK_LIMITS[10]:
        cues.append({"kind": "unclassified_marks"})
    return cues


def describe(view: dict, outline: condition._Outline | None, name: str, code: str,
             colour: list[dict], caps: dict) -> dict:
    """Confidence describes measurement evidence, never the probability of a physical cause."""
    corner = view["corners"][code]
    if corner["point"] is None:
        return {"confidence": "unmeasured", "flags": [corner["reason"]], "wear_cap": None, "marks_cap": None,
                "findings": [{"kind": "missing_evidence"}], "contour": []}
    flags = []
    support = view["corner_support_pct"].get(code, 0)
    if support < 70:
        flags.append("weak_fit")
    elif support < 90:
        flags.append("limited_fit")
    if code in view["recovered"]:
        flags.append("recovered")
    if view["dpi"] < condition.FINE_DPI:
        flags.append("resolution")
    if len(view["cut_edge_candidates"]) > 1 and set(condition.CORNERS[name]).intersection(view["cut_edge_candidates"]):
        flags.append("feed_ambiguity")
    if view["side"] == "front" and code not in view["corner_marks_pct"]:
        flags.append("no_color")
    if any(c["kind"] == "scanner_shadow" for c in colour):
        flags.append("shading")
    contour = []
    shape = _shape(outline, name, view["dpi"], flags, contour)
    if LOW_CONFIDENCE.intersection(flags):
        confidence = "low"
    else:
        confidence = "moderate" if flags else "high"
    raw = condition._allowed(outline.wear[name], condition.CORNER_LIMITS)
    return {"confidence": confidence, "flags": flags, "wear_cap": caps["wear", name],
            "wear_allowance": caps["wear", name] > raw,
            "marks_cap": caps.get(("marks", name)), "findings": shape + colour, "contour": contour}
