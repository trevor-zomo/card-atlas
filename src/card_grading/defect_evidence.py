"""Evidence for an observed cue, separate from its physical cause and the grade."""

from __future__ import annotations

import hashlib

import cv2
import numpy as np
from PIL import Image

from card_grading import duplex, partial_artwork, scans

COLOR = {"chipping", "discoloration", "scanner_shadow", "unclassified_marks"}
WEAR = {"tip_wear", "rounding"}
DIRECT = {"edges", "feed", "edges_and_feed"}


# two scans of a face are compared at this many pixels along the longer side of the first
ARTWORK_LONG = 160
# The middle of the print that is looked for in the other scan: this share of each side, so that
# the border and every tested corner stay out of it
ARTWORK_MIDDLE = .7
# Near-square crops have no reliable long axis for fast two-turn parity assumptions, and
# strongly aspect-mismatched crops can flip across square without a 90-degree turn.
_NEAR_SQUARE_RATIO = .88
_ASPECT_MISMATCH = 1.08


# Cross-axis interior trim for checking whether an opposite-parity past-square clip competes.
_CROSS_TRIM = .07


def _artwork(image: Image.Image, size: tuple[int, int]) -> np.ndarray:
    """A small grey copy, blurred a little: a tilt of two degrees moves fine print by more than its own height."""
    return cv2.GaussianBlur(np.asarray(image.convert("L").resize(size), dtype=np.float32), (0, 0), 1.5)


def _native_size(image: Image.Image) -> tuple[int, int]:
    return tuple(max(1, round(side * ARTWORK_LONG / max(image.size))) for side in image.size)


def _has_interior_detail(art: np.ndarray) -> bool:
    h, w = art.shape
    x, y = round(w * (1 - ARTWORK_MIDDLE) / 2), round(h * (1 - ARTWORK_MIDDLE) / 2)
    if x >= w - x or y >= h - y:
        return False
    return min(float(art.std()), float(art[y:h - y, x:w - x].std())) >= 4


def _fast_one_way(whole: np.ndarray, other: np.ndarray, parity: tuple[int, int]) -> tuple[int, float] | None:
    """One-directional fast template orientation check with margin and mirror guards."""
    h, w = whole.shape
    scores, reflected = [], []
    for turns in parity:
        rotated = np.rot90(other, turns)
        rh, rw = rotated.shape
        x, y = round(rw * (1 - ARTWORK_MIDDLE) / 2), round(rh * (1 - ARTWORK_MIDDLE) / 2)
        middle = rotated[y:rh - y, x:rw - x]
        if middle.shape[0] > h or middle.shape[1] > w or min(middle.shape) < 8 or middle.std() < 4:
            return None
        found = cv2.matchTemplate(whole, np.ascontiguousarray(middle), cv2.TM_CCOEFF_NORMED)
        scores.append((float(found.max()), turns))
        # A rotation can never mirror printed text. Compare the reflected
        # alternatives only to reject a false orientation on a shared frame.
        mirrored = cv2.matchTemplate(whole, np.ascontiguousarray(middle[:, ::-1]), cv2.TM_CCOEFF_NORMED)
        reflected.append(float(mirrored.max()))
    (second, _), (best, turns) = sorted(scores)
    if best >= .6 and best - second >= .1 and max(reflected) - best < .1:
        return turns, best
    return None


def _bilateral_fast(art_ref: np.ndarray, art_cand: np.ndarray, parity: tuple[int, int]) -> tuple[int, float] | None:
    """Require symmetric agreement in both (reference, candidate) and (candidate, reference) orders."""
    fwd = _fast_one_way(art_ref, art_cand, parity)
    if fwd is None:
        return None
    rev = _fast_one_way(art_cand, art_ref, parity)
    if rev is None or (fwd[0] + rev[0]) % 4 != 0:
        return None
    return fwd[0], min(fwd[1], rev[1])


def _cross_axis_score(reference: Image.Image, candidate: Image.Image, odd: bool) -> float:
    """Best isotropic opposite-parity match, catching clips flipped past square across any DPI."""
    other_parity = (0, 2) if odd else (1, 3)
    best = -1.0
    for first, second in ((reference, candidate), (candidate, reference)):
        sa = _native_size(first)
        whole = _artwork(first, sa)
        for factor in (1.0, 0.88):
            scale = factor * min(sa) / max(second.size)
            sb = (max(1, round(second.width * scale)), max(1, round(second.height * scale)))
            if min(sb) < 12:
                continue
            other = _artwork(second, sb)
            for turns in other_parity:
                rotated = np.rot90(other, turns)
                rh, rw = rotated.shape
                tx, ty = round(rw * _CROSS_TRIM), round(rh * _CROSS_TRIM)
                patch = rotated[ty:rh - ty, tx:rw - tx]
                if (patch.shape[0] <= whole.shape[0] and patch.shape[1] <= whole.shape[1]
                        and min(patch.shape) >= 8 and patch.std() >= 4):
                    val = float(cv2.matchTemplate(whole, np.ascontiguousarray(patch), cv2.TM_CCOEFF_NORMED).max())
                    if val > best:
                        best = val
    return best


def _isotropic_fast_pairs(reference: Image.Image, candidate: Image.Image) -> list[tuple[np.ndarray, np.ndarray]]:
    """Shared isotropic grids (short-aligned and long-aligned), identical under pair swap and quarter turns."""
    sr, lr = sorted(reference.size)
    sc, lc = sorted(candidate.size)
    long_per_short = max(lr / sr, lc / sc)
    # Short-aligned (long-side clip) and long-aligned (short-side clip) isotropic scales.
    scales = (
        (ARTWORK_LONG / (long_per_short * sr), ARTWORK_LONG / (long_per_short * sc)),
        (ARTWORK_LONG / lr, ARTWORK_LONG / lc),
    )
    pairs = []
    for kr, kc in scales:
        size_r = (max(1, round(reference.width * kr)), max(1, round(reference.height * kr)))
        size_c = (max(1, round(candidate.width * kc)), max(1, round(candidate.height * kc)))
        pairs.append((_artwork(reference, size_r), _artwork(candidate, size_c)))
    return pairs


def _fast_turns(reference: Image.Image, candidate: Image.Image, *,
                aspect_gap: bool, fragments: bool) -> int | None:
    """Symmetric two-turn fast path guarded against opposite-parity past-square axis flips."""
    lies = [width > height for width, height in (reference.size, candidate.size)]
    odd = lies[0] != lies[1]
    parity = (1, 3) if odd else (0, 2)
    if not aspect_gap:
        sa, sb = _native_size(reference), _native_size(candidate)
        fwd = _fast_one_way(_artwork(reference, sa), _artwork(candidate, sa[::-1] if odd else sa), parity)
        if fwd is None:
            return None
        rev = _fast_one_way(_artwork(candidate, sb), _artwork(reference, sb[::-1] if odd else sb), parity)
        if rev is None or (fwd[0] + rev[0]) % 4 != 0:
            return None
        turn, best = fwd[0], min(fwd[1], rev[1])
    else:
        if not fragments:
            return None
        hits = [
            hit for art_r, art_c in _isotropic_fast_pairs(reference, candidate)
            if (hit := _bilateral_fast(art_r, art_c, parity)) is not None
        ]
        if not hits or len({t for t, _ in hits}) > 1:
            return None
        turn = hits[0][0]
        best = max(score for _, score in hits)
    if _cross_axis_score(reference, candidate, odd) >= best - .1:
        return None
    return turn


def pixel_id(image: Image.Image) -> bytes:
    return hashlib.sha256(image.convert("RGB").tobytes()).digest()


def artwork_turns(reference: Image.Image, candidate: Image.Image, *, fragments: bool = True) -> int | None:
    """Counterclockwise quarter turns that put the print of a face the same way up as in another scan of it.

    None when that is not clear. Never evidence of the same copy. No two passes of a card are cut
    and tilted alike, so the middle of the print is looked for around its place, not only at it.
    """
    return artwork_registration(reference, candidate, fragments=fragments)[0]


def artwork_registration(reference: Image.Image, candidate: Image.Image, *,
                         fragments: bool = True) -> tuple[int | None, bool]:
    """Return the turn, or distinguish a failed print match from insufficient interior detail."""
    # A uniform centre with a contrasting border cannot contradict a different scan.
    if not (_has_interior_detail(_artwork(reference, _native_size(reference)))
            and _has_interior_detail(_artwork(candidate, _native_size(candidate)))):
        return None, False
    ratios = [min(im.size) / max(im.size) for im in (reference, candidate)]
    near_square = max(ratios) >= _NEAR_SQUARE_RATIO
    aspect_gap = max(ratios) / min(ratios) > _ASPECT_MISMATCH
    if fragments and (near_square or aspect_gap):
        # Near-square or strongly clipped pairs must check all four turns without aspect stretch.
        if (turn := partial_artwork.fragment_turns(reference, candidate)) is not None:
            return turn, False
    if not near_square:
        if (turn := _fast_turns(reference, candidate, aspect_gap=aspect_gap, fragments=fragments)) is not None:
            return turn, False
        if fragments and not aspect_gap:
            if (turn := partial_artwork.fragment_turns(reference, candidate)) is not None:
                return turn, False
    return None, True


def align(reference: Image.Image, candidate: Image.Image, dpi: float, other_dpi: float,
          seen: set[bytes]) -> Image.Image | None:
    """Only for already confirmed same-card rescans. Resolve turns without using defects."""
    if not (150 <= other_dpi <= 4800 and 150 <= dpi <= 4800):
        return None
    turns = artwork_turns(reference, candidate, fragments=False)
    if turns is None:
        return None
    size = candidate.size[::-1] if turns % 2 else candidate.size
    if any(abs(x / dpi - y / other_dpi) > .08 * x / dpi
           for x, y in zip(reference.size, size, strict=True)):
        return None
    aligned = scans.rotated_card(candidate, -90 * turns) if turns else candidate
    digest = pixel_id(aligned)
    if digest in seen:
        return None
    seen.add(digest)
    return aligned


def _patch(detail: dict, kind: str, dpi: float) -> np.ndarray:
    """A fixed physical grid measured inwards from the corner at 0.05 mm per cell."""
    mask = np.zeros((32, 32), np.uint8)
    step = 20 * 25.4 / dpi
    for x, y, length in detail.get("patches", {}).get(kind, []):
        mask[round(y * step):round((y + 1) * step), round(x * step):round((x + length) * step)] = 1
    return mask


def _repeat_color(view: dict, repeat: dict, code: str, kind: str) -> str:
    first, other = (s["defects"]["corners"][code] for s in (view, repeat))
    if ("stock" not in other or view["defects"]["border_kind"] != repeat["defects"]["border_kind"]
            or kind == "unclassified_marks"):
        return "unknown"
    if kind == "scanner_shadow":
        # Repeating a shading pattern supports the observation only. The same
        # scanner can reproduce an artifact on every pass.
        if not other["matching_edges"]:
            return "unknown"
        return "agrees" if set(first["matching_edges"]).intersection(other["matching_edges"]) else "differs"
    a, b = (_patch(d, kind, v["dpi"]) for d, v in ((first, view), (other, repeat)))
    if not a.any():
        return "unknown"
    if not b.any():
        # An absent detection is not a negative vote. Require visible,
        # unmarked paper at the original patch at equal or better resolution.
        if repeat["dpi"] >= view["dpi"]:
            clear = _patch(other, "clear", repeat["dpi"])
            if (a & clear).sum() >= .9 * a.sum():
                return "differs"
        return "unknown"
    # Require overlap in BOTH directions. An isolated spot inside a large patch
    # or two different patches on the same corner cannot corroborate each other.
    kernel = np.ones((5, 5), np.uint8)
    overlap = min((x & cv2.dilate(y, kernel)).sum() / x.sum() for x, y in ((a, b), (b, a)))
    return "agrees" if overlap >= .6 else "differs" if overlap < .2 else "unknown"


def _repeat(view: dict, repeat: dict, code: str, cue: dict) -> str:
    tip = repeat["defects"]["corner_analysis"][code]
    if tip["confidence"] not in ("high", "moderate"):
        return "unknown"
    kind = cue["kind"]
    if kind in COLOR:
        return _repeat_color(view, repeat, code, kind)
    dpi = min(view["dpi"], repeat["dpi"])
    tolerance = duplex.tolerance_mm(dpi)
    if kind in WEAR:
        a, b = (v["corners"][code]["wear_mm"] for v in (view, repeat))
        if abs(a - b) > tolerance:
            return "differs"
        if min(a, b) <= duplex.minimum_mm(dpi):
            return "unknown"
        if kind == "tip_wear" or any(f["kind"] == kind for f in tip["findings"]):
            return "agrees"
    if kind == "ding":
        for other in tip["findings"]:
            if other["kind"] == kind and other["edge"] == cue["edge"]:
                if abs(other["distance_mm"] - cue["distance_mm"]) <= tolerance:
                    return "agrees"
    return "unknown"


def _opposite(view: dict, code: str, cue: dict) -> str:
    """A load hint or a manual preview can never upgrade a finding."""
    pair = view["defects"]["duplex"]
    if pair["status"] not in DIRECT:
        return "unknown"
    mode = pair["suggested"]
    pairs = pair["options"][mode]["pairs"]
    front = view["side"] == "front"
    f = code if front else next(k for k, v in pairs.items() if v["back"] == code)
    result = pairs[f]
    shape, kind = result["shape"], cue["kind"]
    if shape in ("missing", "uncertain"):
        return shape
    if kind in COLOR:
        return "little_loss" if shape == "little_setback" else "shape_only"
    if kind in WEAR and shape == "different":
        return "differs"
    if shape != "similar_wear":
        return "unknown"
    tips = [pair["faces"][s]["corners"][c] for s, c in (("front", f), ("back", result["back"]))]
    if kind == "tip_wear" and min(t["wear_mm"] for t in tips) > duplex.minimum_mm(view["dpi"]):
        return "agrees"
    if kind == "rounding":
        return "agrees" if kind in result["shared"] else "loss_only"
    if kind == "ding" and kind in result["shared"]:
        # A corner can contain a separate notch on each of its two edges.
        k = next(i for i, (name, _) in enumerate(duplex.REFLECTIONS) if name == mode)
        if any(duplex.same_ding(cue, other, k, view["dpi"]) for other in tips[1 if front else 0]["findings"]):
            return "agrees"
    return "unknown"


def _finding(view: dict, code: str, cue: dict, repeats: list[dict]) -> dict:
    kind = cue["kind"]
    result = {"kind": kind}
    if "edge" in cue:
        result["edge"] = cue["edge"]
    if kind == "missing_evidence":
        return result | {"support": "unavailable"}
    metric = "wear" if kind in WEAR else "marks" if kind in COLOR else None
    opposite = _opposite(view, code, cue)
    observations = [_repeat(view, other, code, cue) for other in repeats]
    weak = view["defects"]["corner_analysis"][code]["confidence"] == "low"
    if kind == "tip_wear" and view["corners"][code]["wear_mm"] <= duplex.minimum_mm(view["dpi"]):
        weak = True
    if weak or kind == "unclassified_marks":
        support = "limited"
    elif "differs" in observations or opposite == "differs":
        support = "mixed"
    elif "agrees" in observations or opposite == "agrees":
        support = "corroborated"
    else:
        support = "suggestive"
    return result | {"metric": metric, "support": support, "opposite": opposite,
                     "agrees": observations.count("agrees"), "differs": observations.count("differs")}


def assess(view: dict, repeats: list[dict], linked: int) -> dict:
    """One record per cue, one review item per limiting measurement, including ties."""
    report = view["defects"]
    regions = {code: [_finding(view, code, cue, repeats) for cue in tip["findings"]]
               for code, tip in report["corner_analysis"].items()}
    for edge, detail in report["edges"].items():
        if detail["count"]:
            regions[edge] = [{"kind": "edge_marks", "support": "limited", "metric": "edge"}]
    review = []
    for limit in report["limiters"]:
        metric, name = limit["metric"], limit["location"]
        if limit["side"] != view["side"] or metric not in ("wear", "marks", "edge"):
            continue
        code = name if metric == "edge" else "".join(s[0] for s in name.split("-"))
        detail = report["edges" if metric == "edge" else "corners"].get(code)
        if detail is None:   # (seen at the scale of the limit only)
            continue
        entries = [r for r in regions[code] if r.get("metric") == metric]
        without = detail["without_wear" if metric == "wear" else "without_marks"]
        reasons = {r["support"] for r in entries}
        if metric == "marks" and detail["shadow_count"]:
            reason = "shadow"
        elif "mixed" in reasons:
            reason = "mixed"
        elif not entries or "limited" in reasons:
            reason = "limited"
        elif any(r.get("opposite") == "little_loss" for r in entries):
            reason = "surface"
        elif "suggestive" in reasons:
            reason = "suggestive"
        else:
            reason = "corroborated"
        review.append({"region": code, "metric": metric, "reason": reason, "without": without})
    return {"linked": linked, "aligned": len(repeats), "regions": regions, "review": review}
