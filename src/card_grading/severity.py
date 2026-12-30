"""Replay the existing scan rules for sets of locations. No catalogue or model writes."""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from card_grading import condition, line_evidence, prices
from card_grading.centering import Centering

_CODES = {"".join(s[0] for s in name.split("-")): name for name in condition.CORNERS}
_FIELDS = {"wear": "wear", "marks": "corner_marks", "edge": "edge_marks"}


def _paired_tips(pair, dpi):
    """Only associate agreeing shapes under an independently supported reflection."""
    if pair.get("status") == "load":
        return {}
    transform = line_evidence.register(pair, dpi)
    if not transform or transform[2] < 2:
        return {}
    matches = pair["options"][pair["suggested"]]["pairs"]
    return {_CODES[m["back"]]: _CODES[key] for key, m in matches.items()
            if m["shape"] in ("similar_wear", "little_setback")}


def _groups(looks, centre, paired):
    sites = {}
    for side, look in looks.items():
        caps = condition.measurement_caps(side, look) if look else {}
        if side == "front" and centre:
            caps["centering", ""] = prices.centring_grade({"centering_worst": f"{centre.worst:.0f}"})
        for (metric, place), cap in caps.items():
            raw = cap
            if metric == "centering":
                value = (centre if side == "front" else look.centring).worst
            else:
                value = getattr(look, _FIELDS[metric])[place]
                if metric == "wear":
                    raw = condition._allowed(value, condition.CORNER_LIMITS)
                else:
                    value *= 100
            if raw >= 10:
                continue
            site = (side, place)
            if side == "back" and place in paired and ("front", paired[place]) in sites:
                site = ("front", paired[place])
            sites.setdefault(site, []).append(dict(side=side, metric=metric, place=place, cap=cap,
                                                   raw=raw, value=round(float(value), 4)))
    groups = []
    for (side, place), measures in sites.items():
        key = next((code for code, name in _CODES.items() if name == place), place)
        groups.append(dict(name=f"{side.title()} {place or 'centering'}", measures=measures,
                           key=key if side == "front" else "", cap=min(m["cap"] for m in measures)))
    return sorted(groups, key=lambda g: (g["cap"], g["name"]))


def _replay(looks, centre, dpi, cut_off, groups, mask):
    # Remove only measured values. Never fill in a missing corner, frame or face.
    trial = looks.copy()
    for i, group in enumerate(groups):
        if mask & (1 << i):
            for measure in group["measures"]:
                side, metric = measure["side"], measure["metric"]
                if metric == "centering" and side == "front":
                    centre = Centering(1, 1, 1, 1)
                elif metric == "centering":
                    trial[side] = replace(trial[side], centring=Centering(1, 1, 1, 1))
                else:
                    field = _FIELDS[metric]
                    values = getattr(trial[side], field) | {measure["place"]: 0.0}
                    trial[side] = replace(trial[side], **{field: values})
    return scan_ceiling(trial, centre, dpi, cut_off)


def scan_ceiling(looks, centre, dpi, cut_off):
    if centre is None:
        return None
    result = condition.assess_looks(looks, [dpi], cut_off)
    return prices.scan_grade(result.columns() | {"centering_worst": f"{centre.worst:.0f}"})


def _sensitivity(looks, centre, dpi, cut_off, baseline):
    """Perturb one measured setback at a time, including sharp tips near a cutoff."""
    changed = []
    for side, look in looks.items():
        if look is None:
            continue
        for place, wear in sorted(look.wear.items()):
            if place in look.provisional:
                continue
            trials = []
            for delta in (-25.4 / dpi, 25.4 / dpi):
                revised = replace(look, wear=look.wear | {place: max(0., wear + delta)})
                trials.append(scan_ceiling(looks | {side: revised}, centre, dpi, cut_off))
            if trials != [baseline, baseline]:
                changed.append(dict(side=side, place=place, less=trials[0], more=trials[1]))
    return changed


def explain(looks, centre, dpi, cut_off, pair, baseline):
    """Index by omitted-site bit mask, at most eight tips, four edges and two frames."""
    groups = _groups(looks, centre, _paired_tips(pair, dpi))
    scores = [baseline]
    minimum = []
    if baseline is not None:
        for mask in range(1, 1 << len(groups)):
            value = _replay(looks, centre, dpi, cut_off, groups, mask)
            scores.append(value)
            if value is None or value <= baseline:
                continue
            if not minimum or mask.bit_count() < minimum[0].bit_count():
                minimum = [mask]
            elif mask.bit_count() == minimum[0].bit_count():
                minimum.append(mask)
    constraints = []
    front = looks.get("front")
    if not centre:
        constraints.append("The front print frame could not be measured.")
    if not front or not front.confirmed_corners:
        constraints.append("No front corners measured. Removing the last firm limit can leave no ceiling.")
    if dpi < condition.FINE_DPI:
        constraints.append(f"{dpi:g} dpi cannot distinguish a 10 from a 9.")
    for side, look in looks.items():
        if look and look.provisional:
            constraints.append(f"Possible {side} corner wear is provisional. Check the original before relying on it.")
        if look and (side == "front" or cut_off) and 0 < len(look.confirmed_corners) < len(condition.CORNERS):
            constraints.append(f"Only {len(look.confirmed_corners)} of 4 {side} corners measured.")
    sensitive = _sensitivity(looks, centre, dpi, cut_off, baseline) if baseline is not None else []
    # The allowance can only relax a raw wear cap. Reimposing the tightest raw
    # cap leaves all other constraints intact, including a missing ceiling.
    raw = min((m["raw"] for g in groups for m in g["measures"] if m["metric"] == "wear"), default=10)
    return dict(baseline=baseline, groups=groups, scores=scores, minimum=minimum, constraints=constraints,
                sensitive=sensitive, pixel_mm=round(25.4 / dpi, 4),
                without_allowance=min(raw, baseline) if baseline is not None else None)


def _distance(point, path):
    a, b = np.asarray(path, dtype=float)
    v = b - a
    offset = point - a
    return np.linalg.norm(offset - v * np.clip(offset @ v / max(v @ v, 1.e-9), 0, 1))


def review_sites(lines, texture, dpi):
    """Bundle nearby cues around a fixed trace. Never infer severity from their count."""
    sites = []
    traces = lines["findings"]
    for i, trace in enumerate(traces):
        detail = texture["lines"][i] if i < len(texture["lines"]) else None
        label = trace["assessment"]
        sites.append(dict(line=i, spots=[], repeat=label == "artwork", assessment=label,
                          flecks=bool(detail and detail["elevated"]), different=trace.get("comparison") == "different"))
    for i, spot in enumerate(texture["spots"]):
        label = spot["assessment"]
        repeat = label in ("repeated", "print_check")
        # One assignment, even at an intersection. Keep printing controls separate.
        nearby = [(_distance(spot["focus"], t["path"]) * 25.4 / dpi, j)
                  for j, t in enumerate(traces) if sites[j]["repeat"] == repeat]
        if nearby and min(nearby)[0] <= spot["radius_mm"] + .35:
            site = sites[min(nearby)[1]]
            site["spots"].append(i)
            site["different"] |= spot["comparison"] == "different"
            if label == "both":
                site["assessment"] = "both"
        else:
            sites.append(dict(line=None, spots=[i], repeat=repeat, assessment=label, flecks=False,
                              different=spot["comparison"] == "different"))
    for site in sites:
        if site["repeat"]:
            site["priority"] = "print"
        elif site["assessment"] == "both":
            site["priority"] = "both"
        elif site["different"] or site["flecks"]:
            site["priority"] = "check"
        else:
            site["priority"] = "uncertain"
    return sorted(sites, key=lambda s: ("both", "check", "uncertain", "print").index(s["priority"]))
