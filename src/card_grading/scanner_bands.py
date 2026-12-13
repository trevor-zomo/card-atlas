"""Measure repeated shading away from the corners, in edge-relative coordinates.

An imported JPEG has lost its position on the scanner bed. Recovered quarter
turns refer to the first saved crop. Only calibration TIFFs retain page axes.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

from card_grading import centering, condition

EDGES = ("top", "right", "bottom", "left")
INDEX = "scanner-bands.json"
VERSION = 1
MIN_DESIGNS = 20
MIN_LOADS = 3
MIN_PER_LOAD = 5
MIN_RATE = .60
MAX_CHANNEL_ERROR = 24


def _section(drop: np.ndarray, stock: np.ndarray) -> tuple[int, np.ndarray]:
    """Width in pixels and median RGB darkening relative to the same lines of paper."""
    shade = (drop.mean(axis=2) >= 20) & (np.ptp(drop, axis=2) <= 24) & stock
    curve = np.median(drop, axis=0)
    levels = curve.mean(axis=1)
    sustained = (shade.mean(axis=0) >= .55) & (levels >= 20) & (np.ptp(curve, axis=1) <= 24)
    width = int(np.cumprod(sustained).sum())
    # A continuous stripe of printed ink or a lone transition pixel is not a fade.
    if width < 2 or width == len(curve) or levels[0] - levels[width - 1] < 12 or np.any(np.diff(levels[:width]) > 10):
        width = 0
    return width, curve


def edge_band(rgb: np.ndarray, outline: condition._Outline, edge: str, dpi: float) -> dict | None:
    """Test five disjoint sections of the middle 60% of an edge.

    Register each scanline to its own supported crossing. None denotes a lack
    of clean paper or backing, while width 0 is a measured negative control.
    """
    e = outline.edges[edge]
    if not e["seen"] or e["line"] is None or dpi < 300 or outline.border_kind != "plain":
        return None
    px = dpi / 25.4
    ref = slice(round(.40 * px), round(.70 * px))
    if outline.centring is not None and ref.stop > .8 * getattr(outline.centring, edge):
        return None
    count = len(e["position"])
    trim = max(count // 5, round(11 * px))
    if count - 2 * trim < max(50, round(10 * px)):
        return None
    idx = np.arange(trim, count - trim)
    crossing = e["position"][idx]
    origin = np.ceil(np.where(np.isfinite(crossing), crossing, 0)).astype(int)
    vertical = edge in ("left", "right")
    size = rgb.shape[int(vertical)]
    good = condition._supported(e, dpi)[idx] & (origin >= 1) & (origin + ref.stop <= size)
    if good.mean() < .36:
        return None
    across = np.where(good, origin, 0)[:, None] + np.arange(ref.stop)
    if edge in ("right", "bottom"):
        across = size - 1 - across
    ij = (idx[:, None], across) if vertical else (across, idx[:, None])
    sample = rgb[ij].astype(float)
    stock = outline.stock[ij] <= condition.TOLERANCE
    paper = np.median(sample[:, ref], axis=1)
    usable = (good & (paper.min(axis=1) >= 145) & (np.ptp(paper, axis=1) < 50)
              & (np.median(np.abs(sample[:, ref] - paper[:, None, :]), axis=(1, 2)) <= 9)
              & (stock[:, ref].mean(axis=1) >= .8))
    span = round(.30 * px) + 1
    drops = paper[:, None, :] - sample[:, :span]
    sections = []
    for block in np.array_split(np.arange(len(idx)), 5):
        keep = block[usable[block]]
        if len(keep) >= .60 * len(block):
            sections.append(_section(drops[keep], stock[keep, :span]))
    if len(sections) < 3:
        return None
    hits = [s for s in sections if s[0]]
    width = round(float(np.median([w for w, _ in hits]))) if len(hits) >= 3 else 0
    curve = np.median([c for _, c in (hits if width else sections)], axis=0)
    return {"width": width, "mm": round(width / px, 3), "curve": curve.round(1).tolist(),
            "sections": len(sections), "hits": len(hits)}


def measure(image: Image.Image, dpi: float, cut: bool, *, page_origin: tuple[int, int] | None = None) -> dict:
    """Read the front only. Never count unavailable coverage as a clean edge."""
    excluded = centering.scan_start_candidates(image) if cut and min(image.size) >= 100 else ()
    outline, plan, _ = condition._measure_face(image, dpi, "front", None, excluded[0] if excluded else "")
    result = {"border": outline.border_kind if outline else None, "excluded": list(excluded), "edges": {}}
    if outline and outline.border_kind == "plain":
        rgb = np.asarray((plan.apply(image) if plan else image).convert("RGB"))
        for edge in EDGES:
            if edge not in excluded:
                band = edge_band(rgb, outline, edge, dpi)
                if band is not None:
                    if page_origin is not None:
                        # Report the fitted edge at its midpoint in the unrotated TIFF.
                        # A normal catalogue crop cannot supply this coordinate.
                        e = outline.edges[edge]
                        mid = (len(e["position"]) - 1) / 2
                        inset = e["line"][0] * mid + e["line"][1]
                        vertical = edge in ("left", "right")
                        if edge in ("right", "bottom"):
                            inset = rgb.shape[int(vertical)] - 1 - inset
                        point = (inset, mid) if vertical else (mid, inset)
                        x, y = plan.source_point(*point) if plan else point
                        band["page_xy"] = [round(float(x) + page_origin[0], 2),
                                           round(float(y) + page_origin[1], 2)]
                    result["edges"][edge] = band
    return result


def compatible(a: dict, b: dict) -> bool:
    """Both bands must have a similar depth and RGB falloff at the same resolution."""
    depth = min(a["width"], b["width"])
    if depth < 2 or abs(a["width"] - b["width"]) > 1:
        return False
    difference = np.asarray(a["curve"][:depth]) - np.asarray(b["curve"][:depth])
    return bool(np.max(np.abs(difference)) <= MAX_CHANNEL_ERROR)


def template(samples: list[tuple[str, dict]]) -> dict | None:
    """One vote per distinct card design. Include measurable negatives in the denominator."""
    if len(samples) < MIN_DESIGNS:
        return None
    loads = {}
    positive = []
    for load, band in samples:
        loads.setdefault(load, []).append(bool(band["width"]))
        if band["width"]:
            positive.append(band)
    repeated = sum(len(flags) >= MIN_PER_LOAD and sum(flags) >= len(flags) / 2 for flags in loads.values())
    if repeated < MIN_LOADS or len(positive) < MIN_RATE * len(samples):
        return None
    width = round(float(np.median([b["width"] for b in positive])))
    curve = np.median([b["curve"][:width] for b in positive], axis=0)
    return {"width": width, "curve": curve.round(1).tolist(), "designs": len(samples),
            "positive": len(positive), "loads": len(loads), "repeated": repeated}


def subset(model: dict, depth: np.ndarray, drop: np.ndarray) -> np.ndarray:
    """Restrict the existing local shadow mask to the cross-load RGB and width envelope."""
    width = model["width"]
    # Allow one pixel of registration uncertainty, never widen the fitted band.
    nearby = np.abs(depth[:, None] - np.arange(width)) <= 1
    matches = np.abs(drop[:, None, :] - np.asarray(model["curve"])).max(axis=2) <= MAX_CHANNEL_ERROR
    return (depth >= 0) & (depth < width) & np.any(nearby & matches, axis=1)


def identity(row: dict) -> list:
    return [row.get(k, "") or "" for k in ("batch", "scanned_at", "dpi", "card_code", "card_size", "note",
                                          "year", "brand", "card_number")]


def lookup(library: Path, row: dict, digest: str) -> dict | None:
    """An optional index, bound to the actual front JPEG and import metadata."""
    path = library / INDEX
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data["cards"][row["card_id"]]
        if data["version"] != VERSION or entry["identity"] != identity(row) or entry["sha256"] != digest:
            return None
        models = entry["models"]
        if not isinstance(models, dict):
            return None
        for edge, model in models.items():
            if edge not in EDGES or any(type(model[k]) is not int for k in
                                       ("width", "designs", "positive", "loads", "repeated")):
                return None
            curve = np.asarray(model["curve"], dtype=float)
            if (not 2 <= model["width"] <= round(.30 * float(row["dpi"]) / 25.4)
                    or curve.shape != (model["width"], 3) or not np.isfinite(curve).all()
                    or np.abs(curve).max() > 255 or model["designs"] < MIN_DESIGNS
                    or not MIN_LOADS <= model["repeated"] <= model["loads"]
                    or not MIN_RATE * model["designs"] <= model["positive"] <= model["designs"]):
                return None
            model["curve"] = curve.tolist()
        return models
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        return None
