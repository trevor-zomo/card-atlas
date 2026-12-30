"""Conservative two-sided artwork disagreement check for crossed front/back pairs.

Returns True only when both cross-side matches decisively beat both straight-side matches.
False means abstained or not decisively crossed and never establishes that two scans match
or belong to the same physical card.
"""

from __future__ import annotations

import math

import cv2
import numpy as np
from PIL import Image

TARGET_LONG = 160.0
CARD_WIDTH_IN = 2.5
CARD_HEIGHT_IN = 3.5
MIN_SIDE = 32
BLUR_SIGMA = 1.2
BORDER_TRIM = 0.08
NEAR_SQUARE_RATIO = 0.88

SUBTEMPLATE_WIDTH = 0.60
SUBTEMPLATE_HEIGHT = 0.50
MIN_SUBTEMPLATE_RMS = 1.0
OFFSET_DEDUP_PX = 2
MAX_OFFSETS = 2

ECC_MAX_ITERS = 40
ECC_EPS = 1e-4
ECC_GAUSS_FILTER = 5
MIN_ECC_CHANNEL_STD = 1e-3
MAX_AFFINE_DELTA = 0.16
MIN_SINGULAR_VALUE = 0.9
MAX_SINGULAR_VALUE = 1.1
MAX_CENTER_SHIFT = 12.0
# Looser intermediate bound for the half-resolution coarse ECC transfer; fine ECC
# enforces the exact limits above on every accepted warp.
_COARSE_AFFINE_DELTA = 0.24
_COARSE_MIN_SV = 0.85
_COARSE_MAX_SV = 1.18
_COARSE_CENTER_SHIFT = 18.0

MIN_OVERLAP_AREA = 0.45
MIN_OVERLAP_SIDE = 0.50
MIN_RMS_LAB = 3.0
MIN_CROSS_SCORE = 0.75
MIN_MARGIN = 0.10


def _rms_lab(pixels: np.ndarray) -> float:
    """RMS per-pixel CIE Lab contrast around the per-channel mean."""
    values = pixels.astype(np.float64)
    centered = values - values.mean(axis=0, keepdims=True)
    return math.sqrt(float(np.sum(centered * centered)) / len(values))


def _prepare(image: Image.Image | None) -> tuple[np.ndarray, float] | None:
    """Normalize upright, scale isotropically to 160 px per 3.5 in, convert to CIE Lab, blur, and trim."""
    if image is None:
        return None
    w, h = image.size
    if min(w, h) < MIN_SIDE:
        return None
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    if w > h:
        rgb = rgb.transpose(Image.Transpose.ROTATE_90)
        w, h = h, w
    ratio = w / h
    scale = (TARGET_LONG / CARD_HEIGHT_IN) / max(w / CARD_WIDTH_IN, h / CARD_HEIGHT_IN)
    new_w = round(w * scale)
    new_h = round(h * scale)
    if min(new_w, new_h) < MIN_SIDE:
        return None
    if (new_w, new_h) != (w, h):
        resample = Image.Resampling.BOX if scale < 1.0 else Image.Resampling.BILINEAR
        rgb = rgb.resize((new_w, new_h), resample)
    # float32 RGB in [0, 1] gives true CIE L* in [0, 100] and neutral a*, b* = 0.
    lab = cv2.cvtColor(np.asarray(rgb, dtype=np.float32) * (1.0 / 255.0), cv2.COLOR_RGB2Lab)
    lab = cv2.GaussianBlur(lab, (0, 0), BLUR_SIGMA)
    tx = round(new_w * BORDER_TRIM)
    ty = round(new_h * BORDER_TRIM)
    interior = np.ascontiguousarray(lab[ty : new_h - ty, tx : new_w - tx])
    # By variance decomposition, global RMS < 1.0 makes any >=45% overlap reaching RMS >= 3.0 impossible.
    if min(interior.shape[:2]) < 8 or _rms_lab(interior.reshape(-1, 3)) < MIN_SUBTEMPLATE_RMS:
        return None
    return interior, ratio


def _valid_affine(
    warp: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
    *,
    max_delta: float = MAX_AFFINE_DELTA,
    min_sv: float = MIN_SINGULAR_VALUE,
    max_sv: float = MAX_SINGULAR_VALUE,
    max_shift: float = MAX_CENTER_SHIFT,
) -> bool:
    if warp.shape != (2, 3) or not np.isfinite(warp).all():
        return False
    linear = warp[:, :2].astype(np.float64)
    if float(np.max(np.abs(linear - np.eye(2)))) > max_delta:
        return False
    sv = np.linalg.svd(linear, compute_uv=False)
    if float(sv[-1]) < min_sv or float(sv[0]) > max_sv:
        return False
    center = np.array([cx, cy], dtype=np.float64)
    base = center + np.array([tx0, ty0], dtype=np.float64)
    mapped = linear @ center + warp[:, 2].astype(np.float64)
    return math.hypot(float(mapped[0] - base[0]), float(mapped[1] - base[1])) <= max_shift


def _score_warp(fixed: np.ndarray, moving: np.ndarray, warp: np.ndarray) -> float | None:
    """Joint per-channel mean-subtracted Lab cosine similarity over the valid overlapping interior."""
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    flags = cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP
    ones = np.ones((hm, wm), dtype=np.float32)
    valid = (
        cv2.warpAffine(ones, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0) >= 0.999
    )
    area = int(valid.sum())
    if area < MIN_OVERLAP_AREA * max(hf * wf, hm * wm):
        return None
    ys, xs = np.nonzero(valid)
    ov_w = int(xs.max() - xs.min() + 1)
    ov_h = int(ys.max() - ys.min() + 1)
    if ov_w < MIN_OVERLAP_SIDE * max(wf, wm) or ov_h < MIN_OVERLAP_SIDE * max(hf, hm):
        return None

    warped = cv2.warpAffine(
        moving, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=(0.0, 0.0, 0.0)
    )
    p = fixed[valid].astype(np.float64)
    q = warped[valid].astype(np.float64)
    p0 = p - p.mean(axis=0, keepdims=True)
    q0 = q - q.mean(axis=0, keepdims=True)
    norm_p2 = float(np.sum(p0 * p0))
    norm_q2 = float(np.sum(q0 * q0))
    if math.sqrt(norm_p2 / area) < MIN_RMS_LAB or math.sqrt(norm_q2 / area) < MIN_RMS_LAB:
        return None
    score = float(np.sum(p0 * q0) / math.sqrt(norm_p2 * norm_q2))
    if not math.isfinite(score):
        return None
    return max(-1.0, min(1.0, score))


def _candidate_offsets(fixed: np.ndarray, moving: np.ndarray) -> list[tuple[int, int, float]]:
    """Find top 2 integer translations from up to three 60%x50% subtemplates of the smaller interior."""
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    small_is_moving = hm * wm <= hf * wf
    small, large = (moving, fixed) if small_is_moving else (fixed, moving)
    hs, ws = small.shape[:2]
    hl, wl = large.shape[:2]

    if hs >= ws:
        tw = min(max(8, round(ws * SUBTEMPLATE_WIDTH)), wl)
        th = min(max(8, round(hs * SUBTEMPLATE_HEIGHT)), hl)
        x0 = (ws - tw) // 2
        positions = [(x0, y0) for y0 in dict.fromkeys((0, (hs - th) // 2, hs - th))]
    else:
        tw = min(max(8, round(ws * SUBTEMPLATE_HEIGHT)), wl)
        th = min(max(8, round(hs * SUBTEMPLATE_WIDTH)), hl)
        y0 = (hs - th) // 2
        positions = [(x0, y0) for x0 in dict.fromkeys((0, (ws - tw) // 2, ws - tw))]

    raw_offsets: list[tuple[int, int]] = []
    for x0, y0 in positions:
        tpl = np.ascontiguousarray(small[y0 : y0 + th, x0 : x0 + tw])
        if _rms_lab(tpl.reshape(-1, 3)) < MIN_SUBTEMPLATE_RMS:
            continue
        res = cv2.matchTemplate(large, tpl, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (lx, ly) = cv2.minMaxLoc(res)
        if not math.isfinite(peak):
            continue
        tx0, ty0 = (x0 - lx, y0 - ly) if small_is_moving else (lx - x0, ly - y0)
        raw_offsets.append((int(tx0), int(ty0)))

    # Center-aligned translation guards against edge subtemplates sliding under duplex skew.
    raw_offsets.append((int((wm - wf) / 2), int((hm - hf) / 2)))

    # Rank candidate offsets on the same full-overlap objective before running ECC.
    scored: list[tuple[float, int, int]] = []
    for tx0, ty0 in dict.fromkeys(raw_offsets):
        warp0 = np.array([[1.0, 0.0, float(tx0)], [0.0, 1.0, float(ty0)]], dtype=np.float32)
        score0 = _score_warp(fixed, moving, warp0)
        if score0 is not None:
            scored.append((score0, tx0, ty0))

    scored.sort(key=lambda item: item[0], reverse=True)
    chosen: list[tuple[int, int, float]] = []
    for score0, tx0, ty0 in scored:
        if any(abs(tx0 - ox) <= OFFSET_DEDUP_PX and abs(ty0 - oy) <= OFFSET_DEDUP_PX for ox, oy, _ in chosen):
            continue
        chosen.append((tx0, ty0, score0))
        if len(chosen) == MAX_OFFSETS:
            break
    return chosen


def _refine_ecc(
    fixed_ch: np.ndarray,
    moving_ch: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
) -> np.ndarray | None:
    """Two-level coarse-to-fine affine ECC refinement bounded against runaway warps."""
    hf, wf = fixed_ch.shape
    hm, wm = moving_ch.shape
    cwf, chf = wf // 2, hf // 2
    cwm, chm = wm // 2, hm // 2
    sxf, syf = cwf / wf, chf / hf
    sxm, sym = cwm / wm, chm / hm

    fixed_c = cv2.resize(fixed_ch, (cwf, chf), interpolation=cv2.INTER_AREA)
    moving_c = cv2.resize(moving_ch, (cwm, chm), interpolation=cv2.INTER_AREA)
    warp_c = np.array([[sxm / sxf, 0.0, sxm * tx0], [0.0, sym / syf, sym * ty0]], dtype=np.float32)
    criteria = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, ECC_MAX_ITERS, ECC_EPS)
    try:
        _, warp_c = cv2.findTransformECC(
            fixed_c, moving_c, warp_c, cv2.MOTION_AFFINE, criteria, None, ECC_GAUSS_FILTER
        )
    except cv2.error:
        warp_c = None

    warp = np.array([[1.0, 0.0, float(tx0)], [0.0, 1.0, float(ty0)]], dtype=np.float32)
    coarse_ok = False
    if warp_c is not None and np.isfinite(warp_c).all():
        candidate = np.array(
            [
                [warp_c[0, 0] * sxf / sxm, warp_c[0, 1] * syf / sxm, warp_c[0, 2] / sxm],
                [warp_c[1, 0] * sxf / sym, warp_c[1, 1] * syf / sym, warp_c[1, 2] / sym],
            ],
            dtype=np.float32,
        )
        if _valid_affine(
            candidate,
            tx0,
            ty0,
            cx,
            cy,
            max_delta=_COARSE_AFFINE_DELTA,
            min_sv=_COARSE_MIN_SV,
            max_sv=_COARSE_MAX_SV,
            max_shift=_COARSE_CENTER_SHIFT,
        ):
            warp = candidate
            coarse_ok = True

    try:
        _, refined = cv2.findTransformECC(
            fixed_ch, moving_ch, warp.copy(), cv2.MOTION_AFFINE, criteria, None, ECC_GAUSS_FILTER
        )
    except cv2.error:
        if not coarse_ok:
            return None
        refined = warp
    return refined if _valid_affine(refined, tx0, ty0, cx, cy) else None


def _directed_turn(fixed: np.ndarray, moving_orig: np.ndarray, turns: int) -> float | None:
    moving = np.ascontiguousarray(np.rot90(moving_orig, turns)) if turns else moving_orig
    offsets = _candidate_offsets(fixed, moving)
    if not offsets:
        return None

    stds = [min(float(fixed[..., ch].std()), float(moving[..., ch].std())) for ch in range(3)]
    best_ch = int(np.argmax(stds))
    use_ecc = stds[best_ch] >= MIN_ECC_CHANNEL_STD
    fixed_ch = np.ascontiguousarray(fixed[..., best_ch]) if use_ecc else None
    moving_ch = np.ascontiguousarray(moving[..., best_ch]) if use_ecc else None

    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    best: float | None = None
    for tx0, ty0, score0 in offsets:
        if best is None or score0 > best:
            best = score0
        if use_ecc:
            x_lo, x_hi = max(0, -tx0), min(wf, wm - tx0)
            y_lo, y_hi = max(0, -ty0), min(hf, hm - ty0)
            cx = 0.5 * (x_lo + x_hi - 1) if x_hi > x_lo else 0.5 * (wf - 1)
            cy = 0.5 * (y_lo + y_hi - 1) if y_hi > y_lo else 0.5 * (hf - 1)
            warp = _refine_ecc(fixed_ch, moving_ch, tx0, ty0, cx, cy)
            if warp is not None:
                refined_score = _score_warp(fixed, moving, warp)
                if refined_score is not None and (best is None or refined_score > best):
                    best = refined_score
    return best


def _pair_similarity(a: tuple[np.ndarray, float], b: tuple[np.ndarray, float]) -> float | None:
    """Symmetric Lab cosine similarity over valid rotations (0/180, plus 90/270 when near-square)."""
    arr_a, ratio_a = a
    arr_b, ratio_b = b
    turns = (0, 1, 2, 3) if max(ratio_a, ratio_b) >= NEAR_SQUARE_RATIO else (0, 2)
    best: float | None = None
    for k in turns:
        s_ab = _directed_turn(arr_a, arr_b, k)
        if s_ab is None:
            continue
        s_ba = _directed_turn(arr_b, arr_a, (-k) % 4)
        if s_ba is None:
            continue
        score = 0.5 * (s_ab + s_ba)
        if best is None or score > best:
            best = score
    return best


def _straight_precludes_swap(first: np.ndarray, other: np.ndarray) -> bool:
    """Skip affine refinement only when even a perfect cross cannot win.

    Every valid translation is a lower bound on its directed score. The
    refinement keeps the best unrefined score, and both 0 and 180 degrees
    are always searched. Mirror the two directions of _pair_similarity.
    """
    limit = 1.0 - MIN_MARGIN
    for k in (0, 2):
        ab = _candidate_offsets(first, np.ascontiguousarray(np.rot90(other, k)))
        if not ab or (ab[0][2] + 1.0) * 0.5 <= limit:
            continue
        ba = _candidate_offsets(other, np.ascontiguousarray(np.rot90(first, -k)))
        if ba and (ab[0][2] + ba[0][2]) * 0.5 > limit:
            return True
    return False


def crossed_sides(
    front_a: Image.Image,
    back_a: Image.Image,
    front_b: Image.Image,
    back_b: Image.Image,
) -> bool:
    """Return True only when both cross-side matches decisively beat both straight-side matches.

    Requires all four pairwise scores to be valid over overlapping high-contrast interiors,
    min(cross) >= 0.75, and min(cross) - max(straight) >= 0.10.
    """
    prepared = [_prepare(image) for image in (front_a, back_a, front_b, back_b)]
    if any(item is None for item in prepared):
        return False
    fa, ba, fb, bb = (item for item in prepared if item is not None)
    if _straight_precludes_swap(fa[0], fb[0]):
        return False

    cross_ab = _pair_similarity(fa, bb)
    if cross_ab is None or cross_ab < MIN_CROSS_SCORE:
        return False
    cross_ba = _pair_similarity(ba, fb)
    if cross_ba is None or cross_ba < MIN_CROSS_SCORE:
        return False
    min_cross = min(cross_ab, cross_ba)

    straight_f = _pair_similarity(fa, fb)
    if straight_f is None or min_cross - straight_f < MIN_MARGIN:
        return False
    straight_b = _pair_similarity(ba, bb)
    if straight_b is None or min_cross - straight_b < MIN_MARGIN:
        return False
    return True
