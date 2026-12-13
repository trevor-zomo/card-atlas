"""Read-only evidence on printed fronts. Locations use the grader's deskewed grid.

An ink change, a change in shape and a loss of scan coverage are distinct.
Never use a light pixel alone to infer that the coating is missing.
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from card_grading import black_border, centering, condition

EDGES = ("top", "right", "bottom", "left")
MIN_DPI = 300
MIN_COVERAGE = .40
WINDOW_MM = 5


def _runs(x: np.ndarray, y: np.ndarray) -> list[list[int]]:
    """Horizontal pixel runs in the same format as the defect inspector."""
    order = np.lexsort((x, y))
    x, y = x[order], y[order]
    starts = np.flatnonzero(np.r_[True, (np.diff(x) != 1) | (np.diff(y) != 0)])
    return np.column_stack((x[starts], y[starts], np.diff(np.r_[starts, len(x)]))).tolist()


def _stretches(mask: np.ndarray):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


def _supported(e, dpi):
    """Keep crossings that also survive the same robust fit in reverse order."""
    position = e["position"][::-1]
    index = np.arange(len(position))
    middle = (index >= len(index) * .2) & (index < len(index) * .8) & np.isfinite(position)
    line = condition._line(index[middle], position[middle], round(len(index) * .3))
    reverse = {"position": position, "line": line, "visible": e["visible"][::-1]}
    return condition._supported(e, dpi) & condition._supported(reverse, dpi)[::-1]


def _strip(rgb, outline, edge, dpi, margin):
    """Sample inward from observed stock crossings, never from an extrapolated crop edge."""
    e = outline.edges[edge]
    px = dpi / 25.4
    vertical = edge in ("left", "right")
    size = rgb.shape[int(vertical)]
    trim = round(condition.CORNER_REACH_MM * px)
    # The image may include several millimetres of backing. Start beyond
    # the physical tip, even when the perpendicular edge cannot be fitted.
    def inset(side):
        other = outline.edges[side]
        if other["line"] is None:
            return 0
        index = 0 if edge in ("left", "top") else len(other["position"]) - 1
        return max(0, round(other["line"][0] * index + other["line"][1]))

    first, last = ("top", "bottom") if vertical else ("left", "right")
    along = np.arange(trim + inset(first), len(e["position"]) - trim - inset(last))
    # Leave room for art inside a narrow frame. Reference the local ink on
    # the same scanline so a two-colour design can switch halfway down.
    reach = min(round(1.75 * px), int(.85 * margin)) if margin else round(1.75 * px)
    ref = max(3, round(.38 * px))
    if reach < ref + max(4, round(.35 * px)) or len(along) < 5 * px or reach >= size:
        return None
    origin = np.ceil(np.nan_to_num(e["position"][along])).astype(int)
    supported = _supported(e, dpi)
    positions = np.flatnonzero(supported)
    if not len(positions):
        return None
    valid = supported[along] & (origin >= 1) & (origin + reach <= size)
    valid &= (along >= positions[0] + trim) & (along <= positions[-1] - trim)
    across = origin.clip(0, size - reach)[:, None] + np.arange(reach)
    if edge in ("right", "bottom"):
        across = size - 1 - across
    y, x = (along[:, None], across) if vertical else (across, along[:, None])
    y, x = np.broadcast_arrays(y, x)
    sample = rgb[y, x].astype(np.float32)
    stock = outline.stock[y, x] <= condition.TOLERANCE
    paper = sample[:, -ref:]
    ink = np.median(paper, axis=1)
    dark = ink.max(axis=1) <= 75
    uniform = (np.max(np.abs(paper - ink[:, None]), axis=2) <= 24).mean(axis=1) >= .75
    valid &= uniform & (dark | (np.ptp(ink, axis=1) >= 55)) & stock[:, -ref:].all(axis=1)
    # Require actual light scanner backing and usable local ink-to-backing contrast.
    # The first outer pixel can be slightly tinted by JPEG compression.
    exterior = {"left": rgb[:, 0], "right": rgb[:, -1], "top": rgb[0], "bottom": rgb[-1]}[edge]
    outside = exterior[along].astype(np.float32)
    contrast = np.abs(ink - outside).max(axis=1)
    valid &= (outside.min(axis=1) >= 70) & (np.ptp(outside, axis=1) < 56) & (contrast >= 50)
    return valid, contrast, x[:, :-ref], y[:, :-ref], sample[:, :-ref], stock[:, :-ref], ink


def _patches(sample, stock, ink, valid, px):
    """Find local incursions beyond the typical light-to-ink transition.

    A light area must connect to the edge AND protrude into the ink. A
    continuous bright rule, an isolated white logo and a one-pixel fringe
    do not meet those conditions. Measure only the excess over the fringe.
    """
    bright = sample.mean(axis=2)
    chroma = np.ptp(sample, axis=2)
    warm = sample[:, :, 0] - sample[:, :, 2]
    pale = ((bright >= 106) & (warm >= 4) & (chroma <= 64)
            & (bright - ink.mean(axis=1)[:, None] >= 32)
            & (sample.min(axis=2) - ink.min(axis=1)[:, None] >= 46))
    pale &= valid[:, None] & stock
    # Bridge a single interrupted pixel only for testing continuity. Never
    # count interpolated pixels or let the bridge join adjacent scanlines.
    linked = pale.copy()
    linked[:, 1:-1] |= pale[:, :-2] & pale[:, 2:]
    start = max(1, round(.10 * px))
    linked[:, :start] |= linked[:, start, None] & stock[:, :start]
    depth = np.cumprod(linked, axis=1).sum(axis=1)
    base = np.full(len(depth), sample.shape[1], dtype=int)
    excess = np.zeros_like(bright)
    # Compare like-coloured sections. A red-to-grey scanner transition
    # can be both warm and pale along the entire edge of a red panel.
    remaining = valid.copy()
    for _ in range(6):
        if not remaining.any():
            break
        # Start with the dominant colour, independent of scan direction.
        colors, counts = np.unique((ink[remaining] // 32).astype(int), axis=0, return_counts=True)
        color = colors[counts.argmax()] * 32 + 16
        part = remaining & (np.abs(ink - color).max(axis=1) <= 48)
        remaining[part] = False
        if part.sum() >= round(2 * px):
            base[part] = max(1, int(np.median(depth[part])))
            excess[part] = bright[part] - np.median(bright[part], axis=0)
    at = np.arange(sample.shape[1])
    mask = pale & (at >= base[:, None]) & (at < depth[:, None])
    # A typical isolated chip spans several adjacent samples. Thin bright
    # rails continuing for centimetres are inconclusive, as is a flat,
    # rectangular, nearly uniform patch that may be part of a printed frame.
    for a, b in _stretches(mask.any(axis=1)):
        row = mask[a:b]
        pixels = sample[a:b][row]
        distinct = row & (excess[a:b] >= 30) & (bright[a:b] >= 135) & (sample[a:b, :, 0] >= sample[a:b, :, 1] - 5)
        if (b - a < max(3, round(.22 * px)) or b - a > 12 * px
                or len(pixels) < max(6, round(.04 * px**2))
                or row.sum(axis=1).max() < max(2, round(.15 * px))
                or distinct.sum() < max(3, .25 * len(pixels))
                or (np.ptp(depth[a:b]) <= 1 and pixels.std(axis=0).max() <= 5)):
            row[:] = False
    return mask, base


def _edge(rgb, outline, edge, dpi, margin):
    px = dpi / 25.4
    e = outline.edges[edge]
    if not e["seen"] or e["line"] is None:
        return {"status": "unseen"}
    strip = _strip(rgb, outline, edge, dpi, margin)
    if strip is None:
        return {"status": "narrow"}
    valid, contrast, x, y, sample, stock, ink = strip
    coverage = float(valid.mean())
    out = {"coverage": round(100 * coverage, 1), "tested_mm": round(float(valid.sum()) / px, 2)}
    if coverage < MIN_COVERAGE:
        return out | {"status": "weak"}
    strong = (contrast[valid] >= 80).mean() >= .85
    confidence = "high" if strong and coverage >= .85 else "moderate" if strong and coverage >= .65 else "low"
    mask, base = _patches(sample, stock, ink, valid, px)
    occupied = mask.any(axis=1)
    width = round(WINDOW_MM * px)
    windows = np.convolve(occupied.astype(int), np.ones(width, int), "valid")
    best = int(windows.argmax())
    patches = []
    for a, b in _stretches(occupied):
        rows, cols = np.nonzero(mask[a:b])
        rows += a
        xs, ys = x[rows, cols], y[rows, cols]
        middle = int(np.argmin((xs - xs.mean())**2 + (ys - ys.mean())**2))
        # Reserve a chip cue for a local protrusion into stable ink. A long
        # or shallow pale rim may be the cut stock or the scanner response.
        depth = (cols.max() + 1) / px
        excess = (cols + 1 - base[rows]) / px
        chip = (confidence != "low" and depth >= .32 and (b - a) / px <= 5
                and np.unique(rows[excess >= .22]).size >= max(2, round(.16 * px)))
        patches.append({"kind": "chip" if chip else "rim", "length_mm": round(float(b - a) / px, 2),
                        "depth_mm": round(float(depth), 2), "excess_mm": round(float(excess.max()), 2),
                        "at_limit": bool(cols.max() == mask.shape[1] - 1),
                        "focus": [int(xs[middle]), int(ys[middle])], "runs": _runs(xs, ys)})
    patches.sort(key=lambda k: (k["kind"] != "chip", -k["excess_mm"], -k["length_mm"]))
    if outline.border_kind == "dark":
        out["wear"] = black_border.assess(rgb, edge, dpi, strip, mask, patches, confidence)
    return out | {"status": "measured", "confidence": confidence,
                  "contrast": round(float(np.median(contrast[valid]))),
                  "length_mm": round(float(occupied.sum()) / px, 2),
                  "window_mm": round(float(windows[best]) / px, 2),
                  "window_tested_mm": round(float(valid[best:best + width].sum()) / px, 2),
                  "patches": patches}


def edges(rgb, outline, dpi, excluded):
    # A one-pixel rounding difference in a narrow print frame can move
    # the reference sample onto artwork. Use the tighter measured bound.
    # The dark frame fitter needs portrait axes, including on a sideways
    # scan. Only rotate the margin measurement, never the pixel overlays.
    sideways = outline.border_kind == "dark" and rgb.shape[1] > rgb.shape[0]
    frames = []
    for turn in ((1, 3) if sideways else (0, 2)):
        sides = {s: EDGES[j - turn] for j, s in enumerate(EDGES)}
        frame = outline.centring if not turn else centering.measure_aligned(
            Image.fromarray(np.rot90(rgb, turn)), sides[excluded[0]] if excluded else "")
        if frame is not None:
            frames.append({s: getattr(frame, sides[s]) for s in EDGES})
    result = {}
    for edge in EDGES:
        if edge in excluded:
            result[edge] = {"status": "cut"}
            continue
        bounds = [f[edge] for f in frames]
        result[edge] = _edge(rgb, outline, edge, dpi, min(bounds, default=None))
    return result


def brightness_check(image, dpi, cut_off, results):
    """Repeat the whole edge measurement, including boundary detection, at two nearby exposures."""
    targets = {s: e["wear"] for s, e in results.items() if "wear" in e}
    if not targets:
        return
    for gain in (.95, 1.05):
        trial = image.convert("RGB").point(lambda value, gain=gain: value * gain)
        view, outline, plan, _ = condition.measure_boundary(trial, dpi, "front", cut_off)
        other = {}
        if outline and outline.border_kind == "dark":
            other = edges(np.asarray(plan.apply(trial) if plan else trial), outline, dpi, view["cut_edge_candidates"])
        for side, wear in targets.items():
            peer = other.get(side, {}).get("wear", {})
            wear.setdefault("brightness", []).append(peer.get("level", "unknown"))
            if "line" in wear:
                line = wear["line"]
                match = peer.get("line")
                nearby = (match and match["region"] == line["region"]
                          and np.linalg.norm(np.subtract(match["start"], line["start"])) <= dpi / 25.4)
                if not nearby:
                    line["sensitive"] = True
