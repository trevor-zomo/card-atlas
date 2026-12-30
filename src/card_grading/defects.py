"""Read-only defect inspection for one capture. Never substitute a shadow trial for a grade."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

import numpy as np
from PIL import Image

from card_grading import (
    centering,
    condition,
    corner_analysis,
    corner_precision,
    defect_evidence,
    duplex,
    edge_recovery,
    edge_review,
    ink_analysis,
    prices,
    print_frame,
    scanner_bands,
    severity,
    surface,
)

# This is a diagnostic hypothesis for plain, light stock. The first five pixels at
# 600 dpi are also where real edge damage lives. Proximity alone is never sufficient.
RIM_MM = 0.21
CONTROL_MM = (2.5, 10.0)
PAPER_MM = (0.36, 0.65)


def _runs(mask: np.ndarray, x: int, y: int) -> list[list[int]]:
    """Lossless horizontal runs [x, y, length] in the same pixel grid used for grading."""
    rows, ends = np.nonzero(np.diff(np.pad(mask, ((0, 0), (1, 1))), axis=1))
    return np.column_stack((ends[::2] + x, rows[::2] + y, ends[1::2] - ends[::2])).tolist()


def _edge_details(coords: list[tuple[np.ndarray, np.ndarray]]) -> dict:
    """Point the magnifier at a real hit in the densest stretch, even for a fragmented edge."""
    if not coords:
        return {"runs": [], "focus": None, "count": 0}
    ys, xs = (np.concatenate(a) for a in zip(*coords, strict=True))
    x, y = int(xs.min()), int(ys.min())
    mask = np.zeros((int(ys.max()) - y + 1, int(xs.max()) - x + 1), bool)
    mask[ys - y, xs - x] = True
    along = xs if mask.shape[1] >= mask.shape[0] else ys
    block = np.bincount(along // 32).argmax()
    hits = np.flatnonzero(along // 32 == block)
    i = hits[len(hits) // 2]
    return {"runs": _runs(mask, x, y), "focus": [float(xs[i]) + .5, float(ys[i]) + .5], "count": len(xs)}


def _shadow(rgb: np.ndarray, outline: condition._Outline, side: str, along: int, direction: int,
            ys: np.ndarray, xs: np.ndarray, dpi: float, *, model: dict | None = None,
            selected: np.ndarray | None = None) -> np.ndarray:
    """Find *marked* corner pixels matching a reproducible dark-to-light transition along this edge.

    The control starts beyond the corner. Check both halves for measured backing and the same
    shadow, with clean lighter stock further in. Compare at matched depths from the fitted line.
    """
    none = np.zeros(len(xs), bool)
    edge = outline.edges[side]
    if not len(xs) or not edge["seen"] or edge["line"] is None or dpi < 300:
        return none
    px = dpi / 25.4
    band = round(RIM_MM * px)
    paper = np.arange(round(PAPER_MM[0] * px), round(PAPER_MM[1] * px))
    if not len(paper) or paper[-1] >= .8 * getattr(outline.centring, side):
        return none
    distances = np.arange(round(CONTROL_MM[0] * px), round(CONTROL_MM[1] * px))
    index = along + direction * distances
    supported = condition._supported(edge, dpi)
    if index.min() < 0 or index.max() >= len(supported):
        return none
    vertical = side in ("left", "right")
    size = rgb.shape[1 if vertical else 0]
    step = 1 if side in ("left", "top") else -1
    # Fit in distance from this corner. A whole-edge fit uses a slightly different
    # middle window after a half turn, enough to move the shadow by one pixel.
    good = supported[index]
    if good.mean() < .65:
        return none
    line = condition._line(distances[good], edge["position"][index[good]], round(len(index) * .55))
    if line is None:
        return none
    slope, offset = line

    def origin(t):
        # Start at the first pixel inside the crossing, in either orientation.
        inset = np.ceil(slope * (t - along) * direction + offset - 1e-6).astype(int)
        return inset if step == 1 else size - 1 - inset

    depths = np.r_[np.arange(band), paper]
    across = origin(index) + step * depths[:, None]
    if across.min() < 0 or across.max() >= size:
        return none
    ij = (index, across) if vertical else (across, index)
    stock = outline.stock[ij] <= condition.TOLERANCE
    marked = outline.marked[ij] > condition.TOLERANCE
    # Require a broad run, not a single streak or a dirty patch close to one tip.
    usable = good & ((stock[band:] & ~marked[band:]).mean(axis=0) > .8)
    repeat = stock[:band] & marked[:band] & usable
    for half in np.array_split(usable, 2):
        if half.mean() < .65:
            return none
    consistent = np.logical_and.reduce([part.mean(axis=1) >= .55 for part in np.array_split(repeat, 2, axis=1)])
    if consistent.sum() < 2:
        return none
    controls = rgb[ij]
    base = np.median(controls[band:, usable], axis=(0, 1))
    if base.min() < 145:
        return none
    colours = np.array([np.median(line[valid], axis=0) if valid.any() else base
                        for line, valid in zip(controls[:band], repeat, strict=True)])
    drop = base - colours
    consistent &= (drop.mean(axis=1) >= 20) & (np.ptp(drop, axis=1) <= 24)
    levels = drop.mean(axis=1)[consistent]
    if len(levels) < 2 or levels[0] - levels[-1] < 12 or np.any(np.diff(levels) > 10):
        return none

    depth = step * ((xs - origin(ys)) if vertical else (ys - origin(xs)))
    # One pixel of tolerance for a fractional line crossing. Keep different hues or
    # deeper marks, even when an adjacent pixel looks just like the control shadow.
    close = np.abs(depth[:, None] - np.arange(band)) <= 1
    colour_match = np.max(np.abs(rgb[ys, xs, None, :] - colours), axis=2) <= 16
    local = (depth >= 0) & (depth < band) & np.any(close & consistent & colour_match, axis=1)
    if model and selected is not None:
        selected |= local & scanner_bands.subset(model, depth, base - rgb[ys, xs])
    return local


def _corner(rgb: np.ndarray, outline: condition._Outline, area: tuple[slice, slice],
            name: str, dpi: float, *, compare_marks: bool, profile: dict | None = None) -> tuple[dict, list[dict]]:
    rows, cols = area
    x, y = cols.start, rows.start
    stock = outline.stock[area] <= condition.TOLERANCE
    marked = (outline.marked[area] > condition.TOLERANCE) & stock
    shadow = np.zeros_like(marked)
    matched = []
    if outline.border_kind == "plain":
        ys, xs = np.nonzero(marked)
        selected = np.zeros(len(xs), bool)
        u, v = outline.points[name]
        vertical, horizontal = condition.CORNERS[name]
        for edge, origin, direction in ((vertical, v, 1 if horizontal == "top" else -1),
                                        (horizontal, u, 1 if vertical == "left" else -1)):
            match = _shadow(rgb, outline, edge, round(origin), direction, ys + y, xs + x, dpi,
                            model=profile.get(edge) if profile else None, selected=selected)
            if match.any():
                shadow[ys[match], xs[match]] = True
                matched.append(edge)
    detail = {"box": [x, y, stock.shape[1], stock.shape[0]], "stock": int(stock.sum()),
              "count": int(marked.sum()), "shadow_count": int(shadow.sum()), "matching_edges": matched,
              "marks": _runs(marked & ~shadow, x, y), "shadow": _runs(shadow, x, y), "excluded": _runs(~stock, x, y)}
    patches = {} if compare_marks else None
    cues = corner_analysis.colour_cues(outline.border_kind, name, stock, marked, shadow, rgb[area], dpi, patches)
    if profile is not None and matched:
        # Retain the apex even when both adjacent edges match the profile.
        selected &= np.maximum(np.abs(xs + x - u), np.abs(ys + y - v)) > RIM_MM * dpi / 25.4
        mask = np.zeros_like(marked)
        mask[ys[selected], xs[selected]] = True
        detail["profile"] = _runs(mask, x, y)
    if patches:
        detail["patches"] = {k: _runs(mask, 0, 0) for k, mask in patches.items()}
    return detail, cues


def _limiters(ceiling: int | None, caps: dict, centre, looks: dict, dpi: float, cut_off: bool) -> list[dict]:
    """Include ties on both faces, even if removing a single finding has zero effect."""
    if ceiling is None or ceiling == 10:
        return []
    limits = [{"side": side, "metric": metric, "location": name}
              for side in ("front", "back") for (metric, name), grade in caps.get(side, {}).items()
              if grade == ceiling]
    if prices.centring_grade({"centering_worst": f"{centre.worst:.0f}"}) == ceiling:
        limits.append({"side": "front", "metric": "centering", "location": ""})
    if ceiling == 9:
        if dpi < condition.FINE_DPI:
            limits.append({"side": None, "metric": "resolution", "location": ""})
        for side in ("front", "back"):
            look = looks.get(side)
            if (look and len(look.wear) < len(condition.CORNERS)) or (not look and not limits):
                limits.append({"side": side, "metric": "coverage", "location": ""})
    return limits


def _measure(image: Image.Image, dpi: float, side: str, cut_off: bool, *, compare_marks: bool = False,
             profile: dict | None = None, copies: Iterable[tuple[str, Image.Image]] | None = None,
             recovery: dict | None = None, review: edge_review.Review | None = None):
    """Measure each face once, including color evidence on the front only."""
    samples = condition.MarkSamples()
    view, outline, plan, look = condition.measure_boundary(image, dpi, side, cut_off, samples, review=review)
    if recovery is not None:
        recovery[side] = edge_recovery.face(image, view, outline, plan)
    corners, analysis = {}, {}
    caps = condition.measurement_caps(side, look) if look else {}
    printed = (copies is not None and side == "front" and dpi >= ink_analysis.MIN_DPI and outline is not None
               and outline.border_kind in ("dark", "colour"))
    if samples.corners or printed:
        aligned = plan.apply(image) if plan else image
        rgb = np.asarray(aligned.convert("RGB"))
    for name in condition.CORNERS:
        code = "".join(p[0] for p in name.split("-"))
        colour = []
        if look and name in look.wear:
            corners[code] = {}
            if name in samples.corners:
                corners[code], colour = _corner(rgb, outline, samples.corners[name], name, dpi,
                                                compare_marks=compare_marks, profile=profile)
        analysis[code] = corner_analysis.describe(view, outline, name, code, colour, caps)
        if "profile" in corners.get(code, {}):
            protected = {"rounding", "fraying", "ding", "chipping", "discoloration"}
            if (analysis[code]["confidence"] == "low"
                    or any(f["kind"] in protected for f in analysis[code]["findings"])):
                corners[code]["profile"] = []
                corners[code]["profile_protected"] = True
    view["defects"] = {"corners": corners, "corner_analysis": analysis,
                       "border_kind": outline.border_kind if outline else None,
                       "matrix": list(plan.matrix) if plan else [1, 0, 0, 0, 1, 0]}
    if printed:
        edges = ink_analysis.edges(rgb, outline, dpi, view["cut_edge_candidates"])
        if outline.border_kind == "dark":
            ink_analysis.brightness_check(image, dpi, cut_off, edges)
        view["defects"]["ink"] = {
            "edges": edges,
            "surface": surface.inspect(rgb, dpi, copies),
        }
    return view, outline, look, samples, caps, plan


def inspect(image: Image.Image, dpi: float, side: str, cut_off: bool = False,
            other: Image.Image | None = None, *, missing_pair: bool = False, suspect_pair: bool = False,
            rescans: Iterable[tuple[Image.Image, float, bool] | None] | None = None,
            profile: dict | None = None, copies: Iterable[tuple[str, Image.Image]] = (),
            with_severity: bool = False, with_recovery: bool = False, limits_of: dict | None = None,
            projection_held: bool = False, review_source: dict | None = None) -> dict:
    """Explain a capture without changing grades or using rescans as the opposite face.

    ``limits_of`` is the report on the same faces at the scale that the saved limit is measured at, when that is
    another one than that of ``image``: the limits are taken from it. Pass ``review_source`` only
    after checking the capture and working files. Its saved locations also cover linked passes.
    """
    if side != "front" or missing_pair or suspect_pair:
        profile = None
    checked = side == "front" and other is not None and not missing_pair and not suspect_pair
    review = edge_review.Review(review_source) if review_source and not missing_pair and not suspect_pair else None
    recovery = {} if checked and with_recovery else None
    view, outline, look, samples, limits, plan = _measure(
        image, dpi, side, cut_off, compare_marks=rescans is not None, profile=profile,
        copies=() if missing_pair or suspect_pair else copies, recovery=recovery, review=review)
    opposite = "back" if side == "front" else "front"
    looks, caps = {side: look}, {side: limits}
    pairing = {"status": "missing_pair" if missing_pair else "single"}
    if other is not None:
        other_view, other_outline, looks[opposite], _, caps[opposite], other_plan = _measure(
            other, dpi, opposite, cut_off, recovery=recovery, review=review)
        if suspect_pair or missing_pair:
            pairing = {"status": "pair_warning"}
        else:
            pairing = duplex.compare({side: view, opposite: other_view}, {side: outline, opposite: other_outline})
    front = looks.get("front")
    centre = front.centring if front else None
    # A failed outline or ambiguous tied feed edge can still carry a front print-frame conflict.
    if centre is None and "front" in looks:
        front_view = view if side == "front" else other_view
        if not front or front_view.get("centering_conflict") == "front":
            source = image if side == "front" else other
            front_plan = plan if side == "front" else other_plan
            candidates = front_view["cut_edge_candidates"]
            start = candidates[0] if candidates else ""
            centre = centering.measure_scan(source, start, for_review=True)[0]
            if centre is None and len(candidates) > 1:
                for edge in candidates[1:]:
                    alt = centering.measure_scan(source, edge, for_review=True)[0]
                    if alt is None:
                        continue
                    if alt.landmark_conflict or (
                        alt.framed
                        and (alt_check := print_frame.check_front(source, front_plan, candidates, alt))
                        and alt_check.get("conflict")
                    ):
                        centre = alt
                        break

    check = None
    if centre is not None and (centre.framed or centre.landmark_conflict) or recovery is not None:
        # The same header disagreement applies to both sides and every hypothetical trial.
        if side == "front":
            check = print_frame.check_front(image, plan, view["cut_edge_candidates"], centre)
        elif other is not None:
            check = print_frame.check_front(other, other_plan, other_view["cut_edge_candidates"], centre)
    warnings = edge_review.columns([review] if review else [], limits_of, review_source)
    disputed = view.get("centering_conflict") or (other is not None and other_view.get("centering_conflict"))
    if missing_pair or suspect_pair or projection_held or warnings or disputed or (check and check.get("conflict")):
        centre, limits_of = None, None

    def ceiling(trial: condition.Look | None) -> int | None:
        return severity.scan_ceiling(looks | {side: trial}, centre, dpi, cut_off)

    baseline = ceiling(look)
    report = view["defects"]
    report.update(warnings)
    edges = {}
    shadow_trial = baseline
    if look is not None:
        revised = dict(look.corner_marks)
        retained = dict(look.corner_marks)
        for name in look.wear:
            code = "".join(p[0] for p in name.split("-"))
            entry = report["corners"][code]
            # Simulate a sharp tip, preserving coverage and reapplying the one-corner allowance.
            entry["without_wear"] = ceiling(replace(look, wear=look.wear | {name: 0.0}))
            if name in samples.corners:
                revised[name] = (entry["count"] - entry["shadow_count"]) / entry["stock"]
                if entry.get("profile"):
                    pixels = sum(run[2] for run in entry["profile"])
                    retained[name] = (entry["count"] - pixels) / entry["stock"]
                entry["without_marks"] = ceiling(replace(look, corner_marks=look.corner_marks | {name: 0.0}))
                if entry["shadow_count"]:
                    # Isolate just this corner's matching pixels. Preserve other
                    # marks here, all other corners and the full grading rules.
                    entry["without_shadow"] = ceiling(replace(look, corner_marks=look.corner_marks |
                                                              {name: revised[name]}))
        shadow_trial = ceiling(replace(look, corner_marks=revised))
        if profile is not None and report["border_kind"] == "plain":
            report["scanner_profile"] = {"edges": profile,
                                         "ceiling": ceiling(replace(look, corner_marks=retained))}
        for edge in look.edge_marks:
            info = _edge_details(samples.edges.get(edge, []))
            info["without_marks"] = ceiling(replace(look, edge_marks=look.edge_marks | {edge: 0.0}))
            edges[edge] = info
    report.update({
        "scope": "unavailable" if missing_pair else ("pair" if other else side),
        "ceiling": baseline, "without_shadows": shadow_trial,
        "limiters": _limiters(baseline, caps, centre, looks, dpi, cut_off),
        "edges": edges, "duplex": pairing,
    })
    if limits_of is not None:
        report.update({key: limits_of[key] for key in ("ceiling", "without_shadows", "limiters")})
        for part in ("corners", "edges"):
            for place, detail in report[part].items():
                trials = limits_of[part].get(place, {})
                detail.update({key: trials.get(key, report["ceiling"]) for key in detail if key.startswith("without_")})
    if checked and with_severity:
        report["severity"] = severity.explain(looks, centre, dpi, cut_off, pairing, baseline)
    if checked and (with_severity or with_recovery):
        report["precision"] = corner_precision.inspect(
            {side: view, opposite: other_view}, {side: outline, opposite: other_outline}, looks, centre, dpi, cut_off)
    if recovery is not None:
        report["recovery"] = edge_recovery.combine(recovery, report["precision"], looks, centre)
        if check and check.get("paths"):
            report["print_frame"] = check
    # Only the evidence assessment sees repeats. Do not fold them into the
    # capture's grade, duplex orientation, isolated trials or grade limiters.
    linked, repeats = 0, []
    if rescans is not None:
        seen = {defect_evidence.pixel_id(image)}
        for rescan in rescans:
            linked += 1
            if rescan is None:
                continue
            photo, resolution, cut = rescan
            aligned = defect_evidence.align(image, photo, dpi, resolution, seen)
            if aligned is not None:
                repeats.append(_measure(aligned, resolution, side, cut, compare_marks=True)[0])
    report["evidence"] = defect_evidence.assess(view, repeats, linked)
    for detail in report["corners"].values():
        detail.pop("patches", None)
    return view
