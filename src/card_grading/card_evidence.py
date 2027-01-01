"""Compact, source-pixel evidence for the card detail screen.

The inspection engine owns every measurement and counterfactual. This projection
keeps locations and explanations, without shipping masks or auxiliary images.
"""

from __future__ import annotations

import hashlib
import math

_CORNERS = {"tl": "top-left", "tr": "top-right", "bl": "bottom-left", "br": "bottom-right"}
_CUES = {"rounding": "rounding", "ding": "a dent", "fraying": "loose fibers", "chipping": "chipping",
         "discoloration": "discoloration", "shadow": "a scanner shadow", "whitening": "whitening"}
_LINES = {
    "both": ("Possible crease", "A line appears on both sides. Check for a fold under angled light."),
    "fold_check": ("Possible crease", "Look for a fold under angled light. A scan cannot confirm the cause."),
    "scratch_check": ("Possible scratch", "The line differs from the other copy. Check for dust or a scratch."),
    "artwork": ("Possible print detail", "This line repeats on another copy and may belong to the artwork."),
    "tentative": ("Faint line", "There may be a match on the back. Check for a fold in hand."),
    "orientation_check": ("Line to check", "A back match depends on the scan orientation. Compare the two sides."),
}
_SURFACE = {
    "artwork": ("Possible print detail", "The same pattern appears on another copy."),
    "repeated": ("Possible print detail", "The same pattern appears on another copy."),
    "print_ring": ("Possible print mark", "A ring may come from printing. Check the ink up close."),
    "print_check": ("Possible print mark", "A ring may come from printing. Check the ink up close."),
    "possible_scratch": ("Possible scratch", "Check the streak under angled light. Dust can look similar."),
    "isolated_spot": ("Spot to check", "The spot differs from nearby ink. Check for dust or surface wear."),
    "both": ("Possible pressure mark", "Shading appears on both sides. Check for an indentation under angled light."),
}
_REVIEW_ONLY = "For visual review only. This cue does not lower the measured limit."


def _impact(ceiling: int | None, limits: list[str], trials: dict) -> str:
    if ceiling is None:
        return "Too little evidence for an overall scan limit."
    if not limits:
        return "This area does not set the current scan limit."
    names = {"wear": "wear", "marks": "corner marks", "edge": "edge marks"}
    cause = " and ".join(names[k] for k in limits).capitalize()
    text = f"{cause} {'set' if len(limits) > 1 or limits[0] != 'wear' else 'sets'} the scan limit at {ceiling}."
    if len(limits) == 1:
        trial = trials.get("without_wear" if limits[0] == "wear" else "without_marks")
        if trial is not None and trial > ceiling:
            change = "With a sharp tip here" if limits[0] == "wear" else "Without these marks"
            text += f" {change}, the limit would be {trial}."
        elif trial == ceiling:
            text += " Ignoring this finding alone leaves the limit unchanged."
    return text


def project(data: dict) -> dict:
    """Project one specific face. Some detector coordinates have already been deskewed back to source."""
    report, side = data["defects"], data["side"]
    width, height = data["width"], data["height"]
    a, b, tx, c, d, ty = report["matrix"]
    limits = report["limiters"]
    findings = []

    def source(point):
        x, y = point
        return [round(a * x + b * y + tx, 2), round(c * x + d * y + ty, 2)]

    def add(key, category, title, detail, point, *, location="", evidence=None, confidence=None, path=None):
        if not point or not (0 <= point[0] <= width and 0 <= point[1] <= height):
            return
        # Location, rather than the presentation order or a translated title, identifies a review.
        trace = path or []
        identity = f"{key}|{point}|{trace}"
        fid = hashlib.sha256(identity.encode()).hexdigest()[:24]
        if any(f["id"] == fid for f in findings):
            return
        which = [v["metric"] for v in limits if v["side"] == side and v["location"] == location
                 and v["metric"] in ("wear", "marks", "edge")] if location else []
        impact = _impact(report["ceiling"], which, evidence or {}) if location else _REVIEW_ONLY
        findings.append({"id": fid, "category": category, "title": title, "detail": detail, "impact": impact,
                         "confidence": confidence, "limited": bool(which), "point": point, "path": trace})

    for code, name in _CORNERS.items():
        corner = data["corners"].get(code, {})
        analysis = report["corner_analysis"].get(code, {})
        evidence = report["corners"].get(code, {})
        wear, marks = corner.get("wear_mm"), data["corner_marks_pct"].get(code)
        descriptions = []
        if corner.get("provisional"):
            descriptions.append("Possible feed edge. This tip is shown for review and does not count toward coverage.")
        if wear and wear > 0:
            qualifier = "at least " if "range_limit" in analysis.get("flags", []) else ""
            descriptions.append(f"The tip is {qualifier}{wear:g} mm short of the fitted corner.")
        if marks:
            descriptions.append(f"Marks cover {marks:g}% of the sampled corner.")
        cues = [_CUES[v["kind"]] for v in analysis.get("findings", []) if v["kind"] in _CUES]
        if cues:
            descriptions.append("Check for " + " and ".join(dict.fromkeys(cues)) + ".")
        if evidence.get("shadow_count"):
            descriptions.append("Some marks match a possible scanner shadow.")
        if descriptions:
            add("corner-" + code, "corners", name.capitalize() + " corner", " ".join(descriptions),
                corner.get("point"), location=name, evidence=evidence, confidence=analysis.get("confidence"))

    for edge, item in report["edges"].items():
        if item.get("focus") and item.get("count"):
            percent = data["edge_marks_pct"].get(edge)
            description = (f"Marks cover {percent:g}% of the sampled edge." if percent else
                           "A small cluster of marks was detected on this edge.")
            add("edge-" + edge, "edges", edge.capitalize() + " edge", description,
                source(item["focus"]), location=edge, evidence=item)

    ink = report.get("ink", {})
    for edge, info in ink.get("edges", {}).items():
        wear = info.get("wear") or {}
        for index, patch in enumerate(info.get("patches", [])):
            # One representative site per edge. The black-border test can
            # recognize ordinary cut texture even when raw chip thresholds fire.
            if index != (wear.get("primary") or 0) or wear.get("level") in ("texture", "unknown"):
                continue
            sites = wear.get("sites", [])
            kind = sites[index] if index < len(sites) else patch["kind"]
            if kind in ("texture", "print"):
                continue
            label = {"chip": "Possible chip", "whitening": "Possible whitening"}.get(kind, "Pale patch")
            add("ink-" + edge, "edges", f"{label} · {edge} edge",
                f"The pale area extends {patch['depth_mm']:.2f} mm into the ink. Check for exposed stock.",
                source(patch["focus"]))
        line = wear.get("line")
        if line:
            path = [source(line[k]) for k in ("start", "end")]
            add("ridge-" + edge, "surface", f"Possible crease · {edge} edge",
                "A line runs in from the edge. Check for a fold under angled light.", _middle(path), path=path)
    # Line paths and texture centers are native pixels. Ink samples and boxes are in aligned pixels.
    for line in report.get("lines", {}).get("findings", []):
        title, note = _LINES.get(line["assessment"], ("Line to check", "Compare with the printed design in hand."))
        add("line", "surface", title, f"A {line['length_mm']:.2f} mm line is visible. {note}",
            _middle(line["path"]), path=line["path"])
    for spot in ink.get("surface", {}).get("findings", []):
        title, note = _SURFACE.get(spot["assessment"], ("Surface spot", "Check this area under angled light."))
        x, y, w, h = spot["box"]
        box = [source(p) for p in ((x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y))]
        add("ink-spot", "surface", title, note, source(spot["focus"]), path=box)
    for spot in report.get("texture", {}).get("spots", []):
        title, note = _SURFACE.get(spot["assessment"], ("Texture change", "Check for print variation or an imprint."))
        add("texture", "surface", title, note, spot["focus"])

    findings.sort(key=lambda f: (not f["limited"], f["confidence"] is None))
    other = "back" if side == "front" else "front"
    return {"side": side, "width": width, "height": height, "image_sha256": data["image_sha256"],
            **{key: report[key] for key in ("edge_review", "corner_tip_review") if report.get(key)},
            "ceiling": report["ceiling"], "corners_seen": data.get("confirmed_corners_seen", data["corners_seen"]),
            "edges_seen": len(data["edge_marks_pct"]), "findings": findings,
            "other_limited": any(v["side"] == other for v in limits),
            "centering_limited": any(v["side"] == side and v["metric"] == "centering" for v in limits)}


def _middle(path: list) -> list:
    return [round(math.fsum(pair) / 2, 2) for pair in zip(*path, strict=True)]
