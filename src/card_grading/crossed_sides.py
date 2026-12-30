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
# Polar-decomposed skew bound used exclusively to confirm straight-side alignment
# before vetoing, preventing opposing duplex skew from falsely flagging genuine repeats.
MAX_STRAIGHT_SKEW_DEG = 15.0
_COARSE_STRAIGHT_SKEW_DEG = 22.0
_AFFINE_SKEW_THRESHOLD_DEG = 7.0

MIN_OVERLAP_AREA = 0.45
MIN_OVERLAP_SIDE = 0.50
MIN_RMS_LAB = 3.0
MIN_CROSS_SCORE = 0.75
MIN_MARGIN = 0.10

# Illumination-invariant structured-detail fallback used only when raw Lab contrast
# abstains (< MIN_RMS_LAB). Stricter match/margin floors plus 2D structure-tensor
# and spatial-autocorrelation gating reject smooth lamp gradients, vignettes, 1D CIS
# streaks, faint chroma ripple, and spatially incoherent white noise.
DETAIL_LOWPASS_SIGMA = 10.0
DETAIL_AUTOCORR_LAG = 4
MIN_DETAIL_RMS_LAB = 1.2
MIN_DETAIL_STRUCTURE = 0.20
MIN_DETAIL_AUTOCORR = 0.25
MIN_DETAIL_CROSS_SCORE = 0.85
MIN_DETAIL_MARGIN = 0.15

_Prepared = tuple[np.ndarray, float]
_Quad = tuple[_Prepared, _Prepared, _Prepared, _Prepared]


def _rms_lab(pixels: np.ndarray) -> float:
    """RMS per-pixel CIE Lab contrast around the per-channel mean."""
    values = pixels.astype(np.float64)
    centered = values - values.mean(axis=0, keepdims=True)
    return math.sqrt(float(np.sum(centered * centered)) / len(values))


def _standard_dims(width: int, height: int) -> tuple[int, int, float]:
    """Portrait-normalized target pixel dimensions and aspect ratio (<= 1.0)."""
    w, h = (height, width) if width > height else (width, height)
    ratio = w / h
    scale = (TARGET_LONG / CARD_HEIGHT_IN) / max(w / CARD_WIDTH_IN, h / CARD_HEIGHT_IN)
    return round(w * scale), round(h * scale), ratio


def _prepare_target(
    image: Image.Image | None,
    new_w: int,
    new_h: int,
    *,
    rotate_past_square: bool = False,
) -> np.ndarray | None:
    """Orient, resize to target dimensions, convert to CIE Lab, blur, and trim borders."""
    if image is None:
        return None
    w, h = image.size
    if min(w, h) < MIN_SIDE or min(new_w, new_h) < MIN_SIDE:
        return None
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    if w > h:
        rgb = rgb.transpose(Image.Transpose.ROTATE_90)
        w, h = h, w
    if rotate_past_square:
        rgb = rgb.transpose(Image.Transpose.ROTATE_90)
        w, h = h, w
    if (new_w, new_h) != (w, h):
        resample = Image.Resampling.BOX if new_w < w or new_h < h else Image.Resampling.BILINEAR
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
    return interior


def _prepare(image: Image.Image | None) -> _Prepared | None:
    """Normalize upright, scale isotropically to 160 px per 3.5 in, convert to CIE Lab, blur, and trim."""
    if image is None:
        return None
    w, h = image.size
    if min(w, h) < MIN_SIDE:
        return None
    new_w, new_h, ratio = _standard_dims(w, h)
    interior = _prepare_target(image, new_w, new_h)
    return None if interior is None else (interior, ratio)


def _highpass(arr: np.ndarray) -> np.ndarray:
    """Subtract smooth low-frequency illumination while preserving 2D printed detail."""
    return np.ascontiguousarray(arr - cv2.GaussianBlur(arr, (0, 0), DETAIL_LOWPASS_SIGMA))


def _structure_min_grad(arr: np.ndarray, valid: np.ndarray) -> float:
    """Rotation-invariant smaller eigenvalue root of the 2x2 Lab gradient structure tensor."""
    if min(arr.shape[:2]) < 3:
        return 0.0
    inner = np.zeros_like(valid, dtype=bool)
    inner[1:-1, 1:-1] = (
        valid[1:-1, 1:-1] & valid[:-2, 1:-1] & valid[2:, 1:-1]
        & valid[1:-1, :-2] & valid[1:-1, 2:]
        & valid[:-2, :-2] & valid[:-2, 2:] & valid[2:, :-2] & valid[2:, 2:]
    )
    count = int(inner.sum())
    if count < 16:
        return 0.0
    gx = cv2.Sobel(arr, cv2.CV_32F, 1, 0, ksize=3) * (1.0 / 8.0)
    gy = cv2.Sobel(arr, cv2.CV_32F, 0, 1, ksize=3) * (1.0 / 8.0)
    gx_v, gy_v = gx[inner].astype(np.float64), gy[inner].astype(np.float64)
    a = float(np.sum(gx_v * gx_v)) / count
    c = float(np.sum(gy_v * gy_v)) / count
    b = float(np.sum(gx_v * gy_v)) / count
    return math.sqrt(max(0.0, 0.5 * ((a + c) - math.hypot(a - c, 2.0 * b))))


def _lag_autocorr(arr: np.ndarray, valid: np.ndarray | None = None, lag: int = DETAIL_AUTOCORR_LAG) -> float:
    """Mean horizontal/vertical lag spatial autocorrelation over valid pixels."""
    h, w = arr.shape[:2]
    if min(h, w) <= lag:
        return 0.0
    mask = np.ones((h, w), dtype=bool) if valid is None else valid
    mx, my = mask[:, :-lag] & mask[:, lag:], mask[:-lag, :] & mask[lag:, :]
    if int(mx.sum()) < 16 or int(my.sum()) < 16:
        return 0.0
    vals = arr.astype(np.float64)
    scores = []
    for p, q in ((vals[:, :-lag][mx], vals[:, lag:][mx]), (vals[:-lag, :][my], vals[lag:, :][my])):
        p0 = p - p.mean(axis=0, keepdims=True)
        q0 = q - q.mean(axis=0, keepdims=True)
        denom = math.sqrt(float(np.sum(p0 * p0) * np.sum(q0 * q0)))
        if denom <= 0.0:
            return 0.0
        corr = float(np.sum(p0 * q0)) / denom
        if not math.isfinite(corr):
            return 0.0
        scores.append(corr)
    return 0.5 * (scores[0] + scores[1])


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


def _valid_skew_affine(
    warp: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
    *,
    max_angle_deg: float = MAX_STRAIGHT_SKEW_DEG,
    min_sv: float = MIN_SINGULAR_VALUE,
    max_sv: float = MAX_SINGULAR_VALUE,
    max_shift: float = MAX_CENTER_SHIFT,
) -> bool:
    """Polar-decomposed affine check: positive orientation, bounded rotation, bounded stretch/shift."""
    if warp.shape != (2, 3) or not np.isfinite(warp).all():
        return False
    linear = warp[:, :2].astype(np.float64)
    if float(np.linalg.det(linear)) <= 0.0:
        return False
    u, sv, vt = np.linalg.svd(linear)
    if float(sv[-1]) < min_sv or float(sv[0]) > max_sv:
        return False
    rot = u @ vt
    if abs(math.degrees(math.atan2(float(rot[1, 0]), float(rot[0, 0])))) > max_angle_deg:
        return False
    center = np.array([cx, cy], dtype=np.float64)
    base = center + np.array([tx0, ty0], dtype=np.float64)
    mapped = linear @ center + warp[:, 2].astype(np.float64)
    return math.hypot(float(mapped[0] - base[0]), float(mapped[1] - base[1])) <= max_shift


def _score_warp(
    fixed: np.ndarray,
    moving: np.ndarray,
    warp: np.ndarray,
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
) -> float | None:
    """Joint per-channel mean-subtracted Lab cosine similarity over the valid overlapping interior."""
    rms_floor = MIN_RMS_LAB if min_rms is None else min_rms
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
    if math.sqrt(norm_p2 / area) < rms_floor or math.sqrt(norm_q2 / area) < rms_floor:
        return None
    if min_structure > 0.0 and (
        _structure_min_grad(fixed, valid) < min_structure or _structure_min_grad(warped, valid) < min_structure
    ):
        return None
    if min_autocorr > 0.0 and (
        _lag_autocorr(fixed, valid) < min_autocorr or _lag_autocorr(warped, valid) < min_autocorr
    ):
        return None
    score = float(np.sum(p0 * q0) / math.sqrt(norm_p2 * norm_q2))
    if not math.isfinite(score):
        return None
    return max(-1.0, min(1.0, score))


def _candidate_offsets(
    fixed: np.ndarray,
    moving: np.ndarray,
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
) -> list[tuple[int, int, float]]:
    """Find top 2 integer translations from up to three 60%x50% subtemplates of the smaller interior."""
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    small_is_moving = hm * wm <= hf * wf
    small, large = (moving, fixed) if small_is_moving else (fixed, moving)
    hs, ws = small.shape[:2]
    hl, wl = large.shape[:2]
    sub_rms_floor = MIN_SUBTEMPLATE_RMS if min_rms is None else min(MIN_SUBTEMPLATE_RMS, min_rms * 0.5)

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
        if _rms_lab(tpl.reshape(-1, 3)) < sub_rms_floor:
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
        score0 = _score_warp(
            fixed, moving, warp0, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
        )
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


def _ecc_coarse_to_fine(
    fixed_ch: np.ndarray,
    moving_ch: np.ndarray,
    tx0: int,
    ty0: int,
    *,
    motion: int,
    coarse_valid,
    init_warp: np.ndarray | None = None,
) -> np.ndarray | None:
    """Two-level coarse-to-fine ECC refinement returning the raw converged warp (or None)."""
    hf, wf = fixed_ch.shape
    hm, wm = moving_ch.shape
    cwf, chf = wf // 2, hf // 2
    cwm, chm = wm // 2, hm // 2
    sxf, syf = cwf / wf, chf / hf
    sxm, sym = cwm / wm, chm / hm
    criteria = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, ECC_MAX_ITERS, ECC_EPS)

    if init_warp is not None:
        warp = init_warp.copy()
        coarse_ok = True
    else:
        fixed_c = cv2.resize(fixed_ch, (cwf, chf), interpolation=cv2.INTER_AREA)
        moving_c = cv2.resize(moving_ch, (cwm, chm), interpolation=cv2.INTER_AREA)
        if motion == cv2.MOTION_EUCLIDEAN:
            warp_c = np.array([[1.0, 0.0, sxm * tx0], [0.0, 1.0, sym * ty0]], dtype=np.float32)
        else:
            warp_c = np.array([[sxm / sxf, 0.0, sxm * tx0], [0.0, sym / syf, sym * ty0]], dtype=np.float32)
        try:
            _, warp_c = cv2.findTransformECC(fixed_c, moving_c, warp_c, motion, criteria, None, ECC_GAUSS_FILTER)
        except cv2.error:
            warp_c = None

        warp = np.array([[1.0, 0.0, float(tx0)], [0.0, 1.0, float(ty0)]], dtype=np.float32)
        coarse_ok = False
        if warp_c is not None and np.isfinite(warp_c).all():
            if motion == cv2.MOTION_EUCLIDEAN:
                candidate = np.array(
                    [[warp_c[0, 0], warp_c[0, 1], warp_c[0, 2] / sxm],
                     [warp_c[1, 0], warp_c[1, 1], warp_c[1, 2] / sym]],
                    dtype=np.float32,
                )
            else:
                candidate = np.array(
                    [[warp_c[0, 0] * sxf / sxm, warp_c[0, 1] * syf / sxm, warp_c[0, 2] / sxm],
                     [warp_c[1, 0] * sxf / sym, warp_c[1, 1] * syf / sym, warp_c[1, 2] / sym]],
                    dtype=np.float32,
                )
            if coarse_valid(candidate):
                warp = candidate
                coarse_ok = True

    try:
        _, refined = cv2.findTransformECC(fixed_ch, moving_ch, warp.copy(), motion, criteria, None, ECC_GAUSS_FILTER)
    except cv2.error:
        return warp if coarse_ok else None
    return refined


def _refine_ecc(
    fixed_ch: np.ndarray,
    moving_ch: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
) -> np.ndarray | None:
    """Two-level coarse-to-fine affine ECC refinement bounded against runaway warps.

    Falls back to strictly tighter 3-DOF rigid Euclidean ECC (validated by the same
    exact _valid_affine limits) when affine shear pushes a near-rigid rotation marginally
    past MAX_AFFINE_DELTA.
    """
    coarse_ok = lambda w: _valid_affine(  # noqa: E731
        w, tx0, ty0, cx, cy,
        max_delta=_COARSE_AFFINE_DELTA, min_sv=_COARSE_MIN_SV,
        max_sv=_COARSE_MAX_SV, max_shift=_COARSE_CENTER_SHIFT,
    )
    refined = _ecc_coarse_to_fine(fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok)
    if refined is not None and _valid_affine(refined, tx0, ty0, cx, cy):
        return refined
    # Only try rigid fallback if affine failed to converge or landed near the rotation boundary.
    if refined is not None and not _valid_skew_affine(refined, tx0, ty0, cx, cy, max_angle_deg=12.0):
        return None
    rigid = _ecc_coarse_to_fine(fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_EUCLIDEAN, coarse_valid=coarse_ok)
    return rigid if rigid is not None and _valid_affine(rigid, tx0, ty0, cx, cy) else None


def _refine_skew_warps(
    fixed_ch: np.ndarray,
    moving_ch: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
) -> list[np.ndarray]:
    """Straight-side-only bounded-skew refinement (rigid Euclidean + Euclidean-seeded affine)."""
    coarse_ok = lambda w: _valid_skew_affine(  # noqa: E731
        w, tx0, ty0, cx, cy,
        max_angle_deg=_COARSE_STRAIGHT_SKEW_DEG, min_sv=_COARSE_MIN_SV,
        max_sv=_COARSE_MAX_SV, max_shift=_COARSE_CENTER_SHIFT,
    )
    rigid = _ecc_coarse_to_fine(fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_EUCLIDEAN, coarse_valid=coarse_ok)
    if rigid is not None and _valid_skew_affine(rigid, tx0, ty0, cx, cy):
        warps = [rigid]
        angle = abs(math.degrees(math.atan2(float(rigid[1, 0]), float(rigid[0, 0]))))
        # Below 7 deg, any sv in [0.9, 1.1] already satisfies MAX_AFFINE_DELTA=0.16 in _refine_ecc.
        if angle > _AFFINE_SKEW_THRESHOLD_DEG:
            seeded = _ecc_coarse_to_fine(
                fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok, init_warp=rigid
            )
            if seeded is not None and _valid_skew_affine(seeded, tx0, ty0, cx, cy):
                warps.append(seeded)
        return warps
    affine = _ecc_coarse_to_fine(fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok)
    return [affine] if affine is not None and _valid_skew_affine(affine, tx0, ty0, cx, cy) else []


def _directed_turn(
    fixed: np.ndarray,
    moving_orig: np.ndarray,
    turns: int,
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
    allow_skew: bool = False,
) -> float | None:
    moving = np.ascontiguousarray(np.rot90(moving_orig, turns)) if turns else moving_orig
    if min_rms is None and min_structure == 0.0 and min_autocorr == 0.0:
        offsets = _candidate_offsets(fixed, moving)
    else:
        offsets = _candidate_offsets(
            fixed, moving, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
        )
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
            if allow_skew:
                warps = _refine_skew_warps(fixed_ch, moving_ch, tx0, ty0, cx, cy)
            else:
                warp = _refine_ecc(fixed_ch, moving_ch, tx0, ty0, cx, cy)
                warps = [warp] if warp is not None else []
            for warp in warps:
                refined_score = _score_warp(
                    fixed, moving, warp, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
                )
                if refined_score is not None and (best is None or refined_score > best):
                    best = refined_score
    return best


def _pair_similarity(
    a: _Prepared,
    b: _Prepared,
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
    allow_skew: bool = False,
) -> float | None:
    arr_a, ratio_a = a
    arr_b, ratio_b = b
    turns = (0, 1, 2, 3) if max(ratio_a, ratio_b) >= NEAR_SQUARE_RATIO else (0, 2)
    best: float | None = None
    for k in turns:
        s_ab = _directed_turn(
            arr_a, arr_b, k, min_rms=min_rms, min_structure=min_structure,
            min_autocorr=min_autocorr, allow_skew=allow_skew,
        )
        if s_ab is None:
            continue
        s_ba = _directed_turn(
            arr_b, arr_a, (-k) % 4, min_rms=min_rms, min_structure=min_structure,
            min_autocorr=min_autocorr, allow_skew=allow_skew,
        )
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


def _detail_eligible(hp_quad: _Quad) -> bool:
    """Fast whole-interior pre-screen before running high-pass matching."""
    min_global_rms = MIN_DETAIL_RMS_LAB * math.sqrt(MIN_OVERLAP_AREA)
    min_global_struct = MIN_DETAIL_STRUCTURE * 0.5
    min_global_autocorr = MIN_DETAIL_AUTOCORR * 0.6
    for arr, _ in hp_quad:
        if _rms_lab(arr.reshape(-1, 3)) < min_global_rms:
            return False
        if _lag_autocorr(arr) < min_global_autocorr:
            return False
        if _structure_min_grad(arr, np.ones(arr.shape[:2], dtype=bool)) < min_global_struct:
            return False
    return True


def _quad_is_crossed_with(
    quad: _Quad,
    *,
    sim,
    min_cross_score: float,
    min_margin: float,
    skew_sim,
) -> tuple[bool, bool]:
    """Return (is_crossed, aligned_not_crossed) symmetrically across both sides."""
    fa, ba, fb, bb = quad
    cross_ab = sim(fa, bb)
    if cross_ab is None or cross_ab < min_cross_score:
        return False, False
    cross_ba = sim(ba, fb)
    if cross_ba is None or cross_ba < min_cross_score:
        return False, False
    min_cross = min(cross_ab, cross_ba)

    straight_f = sim(fa, fb)
    if straight_f is None:
        return False, False
    if min_cross - straight_f < min_margin:
        return False, True
    straight_b = sim(ba, bb)
    if straight_b is None:
        return False, False
    if min_cross - straight_b < min_margin:
        return False, True

    skew_f = skew_sim(fa, fb)
    if skew_f is None:
        return False, False
    if min_cross - skew_f < min_margin:
        return False, True
    skew_b = skew_sim(ba, bb)
    if skew_b is None:
        return False, False
    if min_cross - skew_b < min_margin:
        return False, True
    return True, False


def _quad_is_straight_with(
    quad: _Quad,
    *,
    sim,
    skew_sim,
    min_straight_score: float,
    min_margin: float,
) -> bool:
    """Return True when both straight-side matches decisively beat both cross-side matches."""
    fa, ba, fb, bb = quad
    straight_f = sim(fa, fb)
    if straight_f is None or straight_f < min_straight_score:
        straight_f = skew_sim(fa, fb)
    if straight_f is None or straight_f < min_straight_score:
        return False
    straight_b = sim(ba, bb)
    if straight_b is None or straight_b < min_straight_score:
        straight_b = skew_sim(ba, bb)
    if straight_b is None or straight_b < min_straight_score:
        return False
    min_straight = min(straight_f, straight_b)
    cross_ab = sim(fa, bb)
    if cross_ab is None or min_straight - cross_ab < min_margin:
        return False
    cross_ba = sim(ba, fb)
    if cross_ba is None or min_straight - cross_ba < min_margin:
        return False
    return True


def _detail_sim(u: _Prepared, v: _Prepared, *, allow_skew: bool = False) -> float | None:
    return _pair_similarity(
        u, v,
        min_rms=MIN_DETAIL_RMS_LAB,
        min_structure=MIN_DETAIL_STRUCTURE,
        min_autocorr=MIN_DETAIL_AUTOCORR,
        allow_skew=allow_skew,
    )


def _detail_quad_if_needed(quad: _Quad) -> _Quad | None:
    if not any(_rms_lab(arr.reshape(-1, 3)) < MIN_RMS_LAB for arr, _ in quad):
        return None
    hp_quad: _Quad = tuple((_highpass(arr), ratio) for arr, ratio in quad)  # type: ignore[assignment]
    return hp_quad if _detail_eligible(hp_quad) else None


def _straight_skew(a: _Prepared, b: _Prepared) -> float | None:
    """Extra alignment can prevent a false veto, but cannot establish a cross-match."""
    return _pair_similarity(a, b, allow_skew=True)


def _quad_crossed(quad: _Quad) -> tuple[bool, bool]:
    """Check raw Lab first; use structured 2D high-pass fallback symmetrically when contrast-limited."""
    crossed, aligned = _quad_is_crossed_with(
        quad, sim=_pair_similarity, min_cross_score=MIN_CROSS_SCORE, min_margin=MIN_MARGIN,
        skew_sim=_straight_skew,
    )
    if crossed:
        return True, False
    hp_quad = _detail_quad_if_needed(quad)
    if hp_quad is None:
        return False, aligned
    detail_crossed, detail_aligned = _quad_is_crossed_with(
        hp_quad,
        sim=_detail_sim,
        min_cross_score=MIN_DETAIL_CROSS_SCORE,
        min_margin=MIN_DETAIL_MARGIN,
        skew_sim=lambda u, v: _detail_sim(u, v, allow_skew=True),
    )
    return detail_crossed, aligned or detail_aligned


def _quad_straight(quad: _Quad) -> bool:
    """Check whether a geometric hypothesis decisively confirms straight-side agreement."""
    if _quad_is_straight_with(
        quad, sim=_pair_similarity, skew_sim=_straight_skew,
        min_straight_score=MIN_CROSS_SCORE, min_margin=MIN_MARGIN,
    ):
        return True
    hp_quad = _detail_quad_if_needed(quad)
    if hp_quad is None:
        return False
    return _quad_is_straight_with(
        hp_quad,
        sim=_detail_sim,
        skew_sim=lambda u, v: _detail_sim(u, v, allow_skew=True),
        min_straight_score=MIN_DETAIL_CROSS_SCORE,
        min_margin=MIN_DETAIL_MARGIN,
    )


def _past_square_quads(
    front_a: Image.Image,
    back_a: Image.Image,
    front_b: Image.Image,
    back_b: Image.Image,
    std_quad: _Quad,
) -> list[_Quad]:
    """Build physically consistent past-square-clipped rescaling hypotheses without inventing pixels."""
    wa_f, _, ra_f = _standard_dims(*front_a.size)
    wa_b, _, ra_b = _standard_dims(*back_a.size)
    wb_f, _, rb_f = _standard_dims(*front_b.size)
    wb_b, _, rb_b = _standard_dims(*back_b.size)
    fa_std, ba_std, fb_std, bb_std = std_quad

    def clipped_pair(
        first: Image.Image, second: Image.Image, r1: float, r2: float, ref_w: int
    ) -> tuple[_Prepared, _Prepared] | None:
        if r1 >= 1.0 and r2 >= 1.0:
            return None
        p1 = _prepare_target(first, ref_w, round(ref_w * r1), rotate_past_square=True)
        if p1 is None:
            return None
        p2 = _prepare_target(second, ref_w, round(ref_w * r2), rotate_past_square=True)
        if p2 is None:
            return None
        return (p1, 1.0 if r1 >= 1.0 else 0.0), (p2, 1.0 if r2 >= 1.0 else 0.0)

    quads: list[_Quad] = []
    ref_w_a = round(0.5 * (wa_f + wa_b))
    if (b_ps := clipped_pair(front_b, back_b, rb_f, rb_b, ref_w_a)) is not None:
        quads.append((fa_std, ba_std, b_ps[0], b_ps[1]))
    ref_w_b = round(0.5 * (wb_f + wb_b))
    if (a_ps := clipped_pair(front_a, back_a, ra_f, ra_b, ref_w_b)) is not None:
        quads.append((a_ps[0], a_ps[1], fb_std, bb_std))
    if abs(0.5 * (ra_f + ra_b) - 0.5 * (rb_f + rb_b)) > 0.04:
        std_short = round(TARGET_LONG * CARD_WIDTH_IN / CARD_HEIGHT_IN)
        if (
            (a_both := clipped_pair(front_a, back_a, ra_f, ra_b, std_short)) is not None
            and (b_both := clipped_pair(front_b, back_b, rb_f, rb_b, std_short)) is not None
        ):
            quads.append((a_both[0], a_both[1], b_both[0], b_both[1]))
    return quads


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
    if _straight_precludes_swap(fa[0], fb[0]) or _straight_precludes_swap(ba[0], bb[0]):
        return False

    # Preserve exact threshold-injection contract when tests substitute synthetic tokens.
    std_quad: _Quad = (fa, ba, fb, bb)
    std_crossed, std_aligned = _quad_crossed(std_quad)
    if std_crossed:
        return True
    if std_aligned and max(fa[1], ba[1], fb[1], bb[1]) < NEAR_SQUARE_RATIO:
        return False

    hyp_quads = _past_square_quads(front_a, back_a, front_b, back_b, std_quad)
    crossed_idx = [idx for idx, hyp in enumerate(hyp_quads) if _quad_crossed(hyp)[0]]
    if not crossed_idx:
        return False
    if _quad_straight(std_quad):
        return False
    for idx, hyp in enumerate(hyp_quads):
        if idx not in crossed_idx and _quad_straight(hyp):
            return False
    return True
