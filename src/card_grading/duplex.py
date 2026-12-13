"""Match physical corners across duplex scans without using the wear being compared."""

from __future__ import annotations

import cv2
import numpy as np

from card_grading import condition

# Clockwise. Edge i starts at corner i. Looking through the paper reverses
# traversal, so for a reflection k, edge i maps to k-i and corner i to k+1-i.
EDGES = ("top", "right", "bottom", "left")
CORNERS = ("tl", "tr", "br", "bl")
# Linear maps from the level back crop into the level front crop, centred on
# the two fitted tips. Includes the two cases where just one face is sideways.
REFLECTIONS = (
    ("left_right", [-1, 0, 0, 1]),
    ("anti_diagonal", [0, -1, -1, 0]),
    ("top_bottom", [1, 0, 0, -1]),
    ("diagonal", [0, 1, 1, 0]),
)


def _trace(outline: condition._Outline, edge: int, dpi: float) -> np.ndarray | None:
    """Small variations along an edge in clockwise order, away from both tips."""
    e = outline.edges[EDGES[edge]]
    direction = 1 if edge < 2 else -1
    ok = condition._supported(e, dpi)[::direction]
    x = e["position"][::direction]
    px = dpi / 25.4
    # Discard at least 5 mm at each end *before* filtering or fitting the
    # signal. Corner shape and colour must not vote for their own match.
    trim = max(round(.08 * len(x)), round(5 * px))
    ok, x = ok[trim:-trim], x[trim:-trim]
    if len(x) < max(80, 18 * px) or ok.mean() < .75:
        return None
    filled = np.interp(np.arange(len(x)), np.flatnonzero(ok), x[ok])
    fine = cv2.GaussianBlur(filled[None, :], (0, 1), .06 * px)
    broad = cv2.GaussianBlur(filled[None, :], (0, 1), 1.3 * px)
    signal = np.where(ok, (fine - broad)[0], 0)
    return np.clip(signal, -2, 2).astype(np.float32)


def _similarity(a: np.ndarray | None, b: np.ndarray | None, dpi: float) -> float:
    """Match in physical scale with a small allowance for different scan margins."""
    if a is None or b is None:
        return 0.
    shift = round(1.4 * dpi / 25.4)
    half = min(len(a), len(b)) // 2 - shift - 1
    x, y = len(a) // 2, len(b) // 2
    f = a[x - half:x + half]
    r = b[::-1][y - half - shift:y + half + shift]
    if half < 32 or min(f.std(), r.std()) < .04:
        return 0.
    return float(cv2.matchTemplate(r[None, :], f[None, :], cv2.TM_CCOEFF_NORMED).max())


def _feed(view: dict, outline: condition._Outline) -> int | None:
    """Check the proposed feed edge against backing observed on the opposite edge."""
    if len(view["cut_edge_candidates"]) != 1:
        return None
    i = EDGES.index(view["cut_edge"])

    def backing(j):
        e = outline.edges[EDGES[j % 4]]
        length = len(e["position"])
        mid = slice(length // 5, length - length // 5)
        pos = e["position"][mid]
        visible = e["visible"][mid] & np.isfinite(pos)
        # Black warp-fill pixels are not evidence of captured backing.
        return float(np.median(np.where(visible, pos, 0)))

    return i if backing(i + 2) - backing(i) >= max(1, .08 * view["dpi"] / 25.4) else None


def _orientation(views: dict, outlines: dict, choices: tuple[int, int]) -> tuple[int | None, str]:
    """Suggest a reflection only with independent evidence. Never optimise agreement of defects."""
    dpi = views["front"]["dpi"]
    traces = {}
    for side, outline in outlines.items():
        excluded = views[side]["cut_edge_candidates"]
        traces[side] = [None if name in excluded else _trace(outline, j, dpi) for j, name in enumerate(EDGES)]

    def score(k):
        sims = [_similarity(a, traces["back"][(k - i) % 4], dpi) for i, a in enumerate(traces["front"])]
        return sorted(sims, reverse=True)[:2]

    scores = {k: score(k) for k in choices}
    best, other = sorted(choices, key=lambda k: sum(scores[k]), reverse=True)
    # Require two independently supported sides and separation from the other
    # reflection. Coarser scans have fewer samples and higher chance matches.
    peak, second, margin = (.28, .19, .19) if dpi >= condition.FINE_DPI else (.40, .27, .26)
    first, next_best = scores[best]
    strong = first >= peak and next_best >= second and sum(scores[best]) - sum(scores[other]) >= margin
    front, back = (_feed(views[s], outlines[s]) for s in ("front", "back"))
    if front is not None and back is not None:
        feed = (front + back) % 4
        if feed not in choices or (strong and feed != best):
            return None, "conflict"
        return feed, "edges_and_feed" if strong else "feed"
    return (best, "edges") if strong else (None, "ambiguous")


def _summary(view: dict) -> dict:
    """Only the data needed for a registered crop and a comparison. No image bytes."""
    report = view["defects"]
    corners = {}
    for key, tip in view["corners"].items():
        a = report["corner_analysis"][key]
        corners[key] = tip | {"confidence": a["confidence"], "findings": a["findings"], "flags": a["flags"]}
    return {"matrix": report["matrix"], "corners": corners, "width": view["width"], "height": view["height"]}


def minimum_mm(dpi: float) -> float:
    """Smallest tip loss worth comparing at this scan resolution."""
    return max(condition.CORNER_LIMITS[10], 1.5 * 25.4 / dpi)


def tolerance_mm(dpi: float) -> float:
    return max(.08, 2 * 25.4 / dpi)


def same_ding(left: dict, right: dict, k: int, dpi: float) -> bool:
    return (left["kind"] == right["kind"] == "ding"
            and EDGES[(k - EDGES.index(left["edge"])) % 4] == right["edge"]
            and abs(left["distance_mm"] - right["distance_mm"]) <= tolerance_mm(dpi))


def _compare(front: dict, back: dict, k: int, dpi: float) -> dict:
    """Compare independently visible shape. Color sampling is front-only throughout the grader."""
    a, b = front["wear_mm"], back["wear_mm"]
    # Preserve simultaneous shading and retained-stock marks. A back cannot
    # clear or confirm a front-only color measurement.
    color = [cue["kind"] for cue in front["findings"]
             if cue["kind"] in {"chipping", "discoloration", "scanner_shadow", "unclassified_marks"}]
    result = {"front_marks": color, "shared": [], "difference_mm": None}
    if a is None or b is None:
        return result | {"shape": "missing"}
    delta = abs(a - b)
    result["difference_mm"] = round(delta, 3)
    if "low" in (front["confidence"], back["confidence"]):
        return result | {"shape": "uncertain"}

    # These are review tolerances, never grade allowances. One or two pixels
    # can account for an apparent difference even on otherwise good scans.
    minimum = minimum_mm(dpi)
    if delta > tolerance_mm(dpi):
        return result | {"shape": "different"}
    for left in front["findings"]:
        for right in back["findings"]:
            kind = left["kind"]
            if kind != right["kind"]:
                continue
            if kind == "rounding" and min(a, b) > minimum:
                result["shared"].append(kind)
            if same_ding(left, right, k, dpi):
                result["shared"].append(kind)
    if result["shared"] or min(a, b) > minimum:
        shape = "similar_wear"
    elif max(a, b) > minimum or any(f["kind"] in {"ding", "fraying", "rounding"}
                                  for tip in (front, back) for f in tip["findings"]):
        shape = "inconclusive"
    else:
        shape = "little_setback"
    return result | {"shape": shape, "shared": sorted(set(result["shared"]))}


def compare(views: dict, outlines: dict) -> dict:
    """Both allowed mappings in front coordinates, with a nullable inspection suggestion."""
    if not all(outlines.values()) or not all(view["corners_seen"] for view in views.values()):
        return {"status": "no_evidence"}
    f, b = (outlines[s].material.shape for s in ("front", "back"))
    if (min(max(f) / min(f), max(b) / min(b)) < 1.1
            or any(max(x, y) > 1.09 * min(x, y) for x, y in zip(sorted(f), sorted(b), strict=True))):
        return {"status": "incompatible"}
    choices = (0, 2) if (f[0] > f[1]) == (b[0] > b[1]) else (1, 3)
    preferred, status = _orientation(views, outlines, choices)
    faces = {s: _summary(v) for s, v in views.items()}
    options = {}
    for k in choices:
        name, matrix = REFLECTIONS[k]
        pairs = {}
        for i, key in enumerate(CORNERS):
            opposite = CORNERS[(k + 1 - i) % 4]
            result = _compare(faces["front"]["corners"][key], faces["back"]["corners"][opposite],
                              k, views["front"]["dpi"])
            pairs[key] = {"back": opposite, **result}
        options[name] = {"matrix": matrix, "pairs": pairs}
    return {"status": status, "suggested": REFLECTIONS[preferred][0] if preferred is not None else None,
            "faces": faces, "options": options}
