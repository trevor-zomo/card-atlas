"""Conservative two-sided artwork disagreement check for crossed front/back pairs.

Returns True only when both cross-side matches decisively beat both straight-side matches.
False means abstained or not decisively crossed and never establishes that two scans match
or belong to the same physical card.
"""

from __future__ import annotations

import math
from functools import lru_cache
from itertools import product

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
# Isotropic rescaling hypothesis for uniformly tight-cropped (or loose-surround) passes.
# Combined with [MIN_SINGULAR_VALUE, MAX_SINGULAR_VALUE] = [0.9, 1.1], 0.86 overlaps
# 1.0 cleanly (<= 4.5% per side) and covers ~4%-12% per-side tight crops without upsampling.
TIGHT_CROP_SCALE = 0.86
# With one sensor clipped past square, the smaller pass can lose too
# much common area at 0.86. Keep it larger and enforce the same overlap,
# score and affine bounds in both matching directions.
CLIPPED_PASS_SCALE = 0.90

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


def _clip_polygon_box(
    poly: list[tuple[float, float]], x_lo: float, x_hi: float, y_lo: float, y_hi: float
) -> list[tuple[float, float]]:
    """Sutherland-Hodgman clip of a 2D convex polygon against [x_lo, x_hi] x [y_lo, y_hi]."""
    for axis, limit, keep_ge in (
        (0, x_lo, True),
        (0, x_hi, False),
        (1, y_lo, True),
        (1, y_hi, False),
    ):
        if len(poly) < 3:
            return []
        out: list[tuple[float, float]] = []
        prev = poly[-1]
        prev_in = prev[axis] >= limit if keep_ge else prev[axis] <= limit
        for curr in poly:
            curr_in = curr[axis] >= limit if keep_ge else curr[axis] <= limit
            if curr_in != prev_in:
                delta = curr[axis] - prev[axis]
                t = (limit - prev[axis]) / delta if delta != 0.0 else 0.0
                ix = prev[0] + t * (curr[0] - prev[0])
                iy = prev[1] + t * (curr[1] - prev[1])
                out.append((ix, iy))
            if curr_in:
                out.append(curr)
            prev, prev_in = curr, curr_in
        poly = out
    return poly


def _poly_covers_sides(
    pts: list[tuple[float, float]],
    area: float,
    width: int,
    height: int,
    cos_t: float,
    sin_t: float,
) -> bool:
    """Check mean overlap thickness along both frame axes and polar-rotated axes."""
    xs0 = [pt[0] for pt in pts]
    ys0 = [pt[1] for pt in pts]
    sx0 = max(xs0) - min(xs0)
    sy0 = max(ys0) - min(ys0)
    if (
        sx0 > 0.0
        and sy0 > 0.0
        and area >= MIN_OVERLAP_SIDE * height * sx0
        and area >= MIN_OVERLAP_SIDE * width * sy0
    ):
        return True
    xs1 = [cos_t * x - sin_t * y for x, y in pts]
    ys1 = [sin_t * x + cos_t * y for x, y in pts]
    sx1 = max(xs1) - min(xs1)
    sy1 = max(ys1) - min(ys1)
    return (
        sx1 > 0.0
        and sy1 > 0.0
        and area >= MIN_OVERLAP_SIDE * height * sx1
        and area >= MIN_OVERLAP_SIDE * width * sy1
    )


def _overlap_satisfies_bounds(hf: int, wf: int, hm: int, wm: int, warp: np.ndarray) -> bool:
    """Check exact continuous rectangle overlap in both fixed and moving coordinate frames."""
    a00, a01, tx = float(warp[0, 0]), float(warp[0, 1]), float(warp[0, 2])
    a10, a11, ty = float(warp[1, 0]), float(warp[1, 1]), float(warp[1, 2])
    det = a00 * a11 - a01 * a10
    if not math.isfinite(det) or det <= 0.0:
        return False
    # Map the moving image's pixel-cell rectangle [-0.5, wm-0.5] x [-0.5, hm-0.5] into fixed coords.
    inv = 1.0 / det
    corners_m = ((-0.5, -0.5), (wm - 0.5, -0.5), (wm - 0.5, hm - 0.5), (-0.5, hm - 0.5))
    poly_f = [
        ((a11 * (mx - tx) - a01 * (my - ty)) * inv, (-a10 * (mx - tx) + a00 * (my - ty)) * inv)
        for mx, my in corners_m
    ]
    clipped = _clip_polygon_box(poly_f, -0.5, wf - 0.5, -0.5, hf - 0.5)
    if len(clipped) < 3:
        return False
    area_f = 0.5 * abs(
        sum(
            clipped[i][0] * clipped[(i + 1) % len(clipped)][1]
            - clipped[(i + 1) % len(clipped)][0] * clipped[i][1]
            for i in range(len(clipped))
        )
    )
    area_m = area_f * det
    if area_f < MIN_OVERLAP_AREA * (hf * wf) or area_m < MIN_OVERLAP_AREA * (hm * wm):
        return False
    # Exact 2D polar rotation of the linear part prevents AABB span inflation under rotation
    # while remaining exact for rotated sub-rectangles and symmetric under frame inversion.
    rx, ry = a00 + a11, a10 - a01
    rnorm = math.hypot(rx, ry)
    if rnorm <= 0.0:
        return False
    cos_t, sin_t = rx / rnorm, ry / rnorm
    if not _poly_covers_sides(clipped, area_f, wf, hf, cos_t, sin_t):
        return False
    pts_m = [(a00 * x + a01 * y + tx, a10 * x + a11 * y + ty) for x, y in clipped]
    return _poly_covers_sides(pts_m, area_m, wm, hm, cos_t, -sin_t)


def _warp_raw_corr(fixed: np.ndarray, moving: np.ndarray, warp: np.ndarray) -> float | None:
    """Unconstrained Lab cosine correlation of a converged warp over its strict interior overlap."""
    if warp.shape != (2, 3) or not np.isfinite(warp).all():
        return None
    det = float(warp[0, 0]) * float(warp[1, 1]) - float(warp[0, 1]) * float(warp[1, 0])
    if not math.isfinite(det) or det <= 0.0:
        return None
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    flags = cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP
    ones = np.ones((hm, wm), dtype=np.float32)
    valid = (
        cv2.warpAffine(ones, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0) >= 0.999
    )
    area = int(valid.sum())
    min_area = 0.25 * min(hf * wf, hm * wm)
    if area < 16 or area < min_area or area * det < min_area:
        return None
    warped = cv2.warpAffine(
        moving, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=(0.0, 0.0, 0.0)
    )
    p = fixed[valid].astype(np.float64)
    q = warped[valid].astype(np.float64)
    p0 = p - p.mean(axis=0, keepdims=True)
    q0 = q - q.mean(axis=0, keepdims=True)
    denom = math.sqrt(float(np.sum(p0 * p0) * np.sum(q0 * q0)))
    if denom <= 0.0:
        return None
    score = float(np.sum(p0 * q0) / denom)
    return None if not math.isfinite(score) else max(-1.0, min(1.0, score))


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
    if warp.shape != (2, 3) or not np.isfinite(warp).all():
        return None
    rms_floor = MIN_RMS_LAB if min_rms is None else min_rms
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    # Enforce exact continuous area and side overlap in both fixed and moving coordinate frames
    # so scaled hypotheses cannot inflate overlap by mixing pixel scales or lose coverage to lattice phase.
    if not _overlap_satisfies_bounds(hf, wf, hm, wm, warp):
        return None

    flags = cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP
    ones = np.ones((hm, wm), dtype=np.float32)
    valid = (
        cv2.warpAffine(ones, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0) >= 0.999
    )
    area = int(valid.sum())
    if area < 16:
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
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Two-level coarse-to-fine affine ECC refinement returning (accepted_warp, raw_affine).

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
        return refined, refined
    # Only try rigid fallback if affine failed to converge or landed near the rotation boundary.
    if refined is not None and not _valid_skew_affine(refined, tx0, ty0, cx, cy, max_angle_deg=12.0):
        return None, refined
    rigid = _ecc_coarse_to_fine(fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_EUCLIDEAN, coarse_valid=coarse_ok)
    accepted = rigid if rigid is not None and _valid_affine(rigid, tx0, ty0, cx, cy) else None
    return accepted, refined


_SKEW_SEARCH_ANGLES = (-12.0, -6.0, 6.0, 12.0)
_OOB_SCALE_PROBES = (1.0 / 1.8, 1.0 / 1.45, 1.0 / 1.25, 1.0 / 1.16, 1.0 / 1.12, 1.12, 1.16, 1.25, 1.45, 1.8)
_MIN_NONPLANAR_RMS = 0.40
_MIN_NONPLANAR_CORR = 0.35
_LINEAR_DOMINATED_RATIO = 0.50


def _skew_candidate_warps(
    fixed: np.ndarray,
    moving: np.ndarray,
    base_offsets: list[tuple[int, int, float]],
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
) -> list[tuple[int, int, float, np.ndarray | None]]:
    """Augment unrotated candidates with coarse-angle rotated template matches for skewed straight pairs."""
    candidates: list[tuple[float, int, int, np.ndarray | None]] = [
        (score0, tx0, ty0, None) for tx0, ty0, score0 in base_offsets
    ]
    if base_offsets and base_offsets[0][2] >= 0.85:
        return [(tx0, ty0, score0, None) for tx0, ty0, score0 in base_offsets]

    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    small_is_moving = hm * wm <= hf * wf
    small, large = (moving, fixed) if small_is_moving else (fixed, moving)
    hs, ws = small.shape[:2]
    hl, wl = large.shape[:2]
    sub_rms_floor = MIN_SUBTEMPLATE_RMS if min_rms is None else min(MIN_SUBTEMPLATE_RMS, min_rms * 0.5)

    # Collect top rotated template peaks at half resolution before full-res _score_warp.
    use_half = min(hs, ws, hl, wl) >= 32
    if use_half:
        hs_m, ws_m = hs // 2, ws // 2
        hl_m, wl_m = hl // 2, wl // 2
        sx_s, sy_s = ws_m / ws, hs_m / hs
        sx_l, sy_l = wl_m / wl, hl_m / hl
        small_m = cv2.resize(small, (ws_m, hs_m), interpolation=cv2.INTER_AREA)
        large_m = cv2.resize(large, (wl_m, hl_m), interpolation=cv2.INTER_AREA)
    else:
        hs_m, ws_m, hl_m, wl_m = hs, ws, hl, wl
        sx_s = sy_s = sx_l = sy_l = 1.0
        small_m, large_m = small, large

    tw = min(max(8, round(ws_m * 0.50)), wl_m)
    th = min(max(8, round(hs_m * 0.50)), hl_m)
    mid_x = (ws_m - tw) // 2
    mid_y = (hs_m - th) // 2
    inset_y = min(mid_y, round(0.10 * hs_m))
    positions = list(dict.fromkeys((
        (mid_x, mid_y),
        (mid_x, inset_y),
        (mid_x, max(0, hs_m - th - inset_y)),
    )))
    csx_m, csy_m = 0.5 * (ws_m - 1), 0.5 * (hs_m - 1)
    csx, csy = 0.5 * (ws - 1), 0.5 * (hs - 1)

    peaks: list[tuple[float, float, int, int, int, int]] = []
    for deg in _SKEW_SEARCH_ANGLES:
        rot_m = cv2.getRotationMatrix2D((csx_m, csy_m), deg, 1.0)
        rot_s = cv2.warpAffine(small_m, rot_m, (ws_m, hs_m), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        best_for_angle: tuple[float, float, int, int, int, int] | None = None
        for x0, y0 in positions:
            tpl = np.ascontiguousarray(rot_s[y0 : y0 + th, x0 : x0 + tw])
            if _rms_lab(tpl.reshape(-1, 3)) < sub_rms_floor:
                continue
            res = cv2.matchTemplate(large_m, tpl, cv2.TM_CCOEFF_NORMED)
            _, peak, _, (lx, ly) = cv2.minMaxLoc(res)
            if not math.isfinite(peak) or peak < 0.35:
                continue
            if best_for_angle is None or peak > best_for_angle[0]:
                best_for_angle = (float(peak), deg, x0, y0, int(lx), int(ly))
        if best_for_angle is not None:
            peaks.append(best_for_angle)

    peaks.sort(key=lambda item: item[0], reverse=True)
    for _, deg, x0, y0, lx, ly in peaks[:2]:
        rot_full = cv2.getRotationMatrix2D((csx, csy), deg, 1.0)
        lin = rot_full[:, :2].astype(np.float64)
        shift = rot_full[:, 2].astype(np.float64)
        p_rot = np.array([(x0 + 0.5 * tw) / sx_s - 0.5, (y0 + 0.5 * th) / sy_s - 0.5], dtype=np.float64)
        p_large = np.array([(lx + 0.5 * tw) / sx_l - 0.5, (ly + 0.5 * th) / sy_l - 0.5], dtype=np.float64)
        p_small = lin.T @ (p_rot - shift)
        if small_is_moving:
            w_lin = lin.T
            w_t = p_small - w_lin @ p_large
            tx_est, ty_est = round(float(p_small[0] - p_large[0])), round(float(p_small[1] - p_large[1]))
        else:
            w_lin = lin
            w_t = p_large - w_lin @ p_small
            tx_est, ty_est = round(float(p_large[0] - p_small[0])), round(float(p_large[1] - p_small[1]))
        warp_init = np.hstack([w_lin, w_t[:, None]]).astype(np.float32)
        score_init = _score_warp(
            fixed, moving, warp_init, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
        )
        if score_init is None:
            continue
        x_lo, x_hi = max(0, -tx_est), min(wf, wm - tx_est)
        y_lo, y_hi = max(0, -ty_est), min(hf, hm - ty_est)
        cx = 0.5 * (x_lo + x_hi - 1) if x_hi > x_lo else 0.5 * (wf - 1)
        cy = 0.5 * (y_lo + y_hi - 1) if y_hi > y_lo else 0.5 * (hf - 1)
        mapped = w_lin @ np.array([cx, cy], dtype=np.float64) + w_t
        tx0 = round(float(mapped[0] - cx))
        ty0 = round(float(mapped[1] - cy))
        candidates.append((score_init, tx0, ty0, warp_init))

    candidates.sort(key=lambda item: item[0], reverse=True)
    chosen: list[tuple[int, int, float, np.ndarray | None]] = []
    for score_c, tx0, ty0, warp_init in candidates:
        if any(abs(tx0 - ox) <= OFFSET_DEDUP_PX and abs(ty0 - oy) <= OFFSET_DEDUP_PX for ox, oy, _, _ in chosen):
            continue
        chosen.append((tx0, ty0, score_c, warp_init))
        if len(chosen) == MAX_OFFSETS:
            break
    return chosen


def _materially_better_corr(cand: float | None, score0: float) -> bool:
    if cand is None or cand <= score0:
        return False
    gap = 1.0 - score0
    return cand - score0 >= 0.02 or (gap > 0.0 and (cand - score0) >= 0.25 * gap)


def _materially_better_detrended(cand: float | None, score0: float) -> bool:
    if cand is None or cand <= score0:
        return False
    gap = 1.0 - score0
    if gap <= 0.0:
        return False
    diff = cand - score0
    return diff >= 0.25 * gap or (diff >= 0.02 and diff >= 0.10 * gap)


def _plane_detrend_metrics(
    fixed: np.ndarray,
    moving: np.ndarray,
    warp: np.ndarray,
) -> tuple[float, float, float, float, float] | None:
    """Return (raw_corr, nonplanar_corr, rms_p_nl, rms_q_nl, min_nl_ratio) over strict interior overlap."""
    if warp.shape != (2, 3) or not np.isfinite(warp).all():
        return None
    det = float(warp[0, 0]) * float(warp[1, 1]) - float(warp[0, 1]) * float(warp[1, 0])
    if not math.isfinite(det) or det <= 0.0:
        return None
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    flags = cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP
    ones = np.ones((hm, wm), dtype=np.float32)
    valid = (
        cv2.warpAffine(ones, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0) >= 0.999
    )
    area = int(valid.sum())
    min_area = 0.25 * min(hf * wf, hm * wm)
    if area < 16 or area < min_area or area * det < min_area:
        return None
    warped = cv2.warpAffine(
        moving, warp, (wf, hf), flags=flags, borderMode=cv2.BORDER_CONSTANT, borderValue=(0.0, 0.0, 0.0)
    )
    p = fixed[valid].astype(np.float64)
    q = warped[valid].astype(np.float64)
    p0 = p - p.mean(axis=0, keepdims=True)
    q0 = q - q.mean(axis=0, keepdims=True)
    np0_2 = float(np.sum(p0 * p0))
    nq0_2 = float(np.sum(q0 * q0))
    denom = math.sqrt(np0_2 * nq0_2)
    if denom <= 0.0:
        return None
    raw_corr = float(np.sum(p0 * q0)) / denom
    if not math.isfinite(raw_corr):
        return None
    raw_corr = max(-1.0, min(1.0, raw_corr))

    ys, xs = np.nonzero(valid)
    xs_f = xs.astype(np.float64)
    ys_f = ys.astype(np.float64)
    xs_f -= xs_f.mean()
    ys_f -= ys_f.mean()
    design = np.column_stack([np.ones(area, dtype=np.float64), xs_f, ys_f])
    gram = design.T @ design
    try:
        rp = p - design @ np.linalg.solve(gram, design.T @ p)
        rq = q - design @ np.linalg.solve(gram, design.T @ q)
    except np.linalg.LinAlgError:
        return None
    np_nl2 = float(np.sum(rp * rp))
    nq_nl2 = float(np.sum(rq * rq))
    rms_p_nl = math.sqrt(np_nl2 / area)
    rms_q_nl = math.sqrt(nq_nl2 / area)
    nl_denom = math.sqrt(np_nl2 * nq_nl2)
    nl_corr = float(np.sum(rp * rq)) / nl_denom if nl_denom > 0.0 else 0.0
    if not math.isfinite(nl_corr):
        nl_corr = 0.0
    else:
        nl_corr = max(-1.0, min(1.0, nl_corr))
    rms_p = math.sqrt(np0_2 / area)
    rms_q = math.sqrt(nq0_2 / area)
    min_ratio = min(rms_p_nl / rms_p, rms_q_nl / rms_q) if rms_p > 0.0 and rms_q > 0.0 else 0.0
    return raw_corr, nl_corr, rms_p_nl, rms_q_nl, min_ratio


def _scale_warp(sx: float, sy: float, cx: float, cy: float, tx0: int, ty0: int) -> np.ndarray:
    bx, by = cx + tx0, cy + ty0
    return np.array([[sx, 0.0, bx - sx * cx], [0.0, sy, by - sy * cy]], dtype=np.float32)


def _oob_subtemplate_warps(
    fixed: np.ndarray,
    moving: np.ndarray,
    *,
    sub_rms_floor: float = MIN_SUBTEMPLATE_RMS,
) -> list[tuple[int, int, np.ndarray]]:
    """Return raw subtemplate integer translations whose overlap violates bounds."""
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
    seen: set[tuple[int, int]] = set()
    warps: list[tuple[int, int, np.ndarray]] = []
    for px, py in positions:
        tpl = np.ascontiguousarray(small[py : py + th, px : px + tw])
        if _rms_lab(tpl.reshape(-1, 3)) < sub_rms_floor:
            continue
        res = cv2.matchTemplate(large, tpl, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (lx, ly) = cv2.minMaxLoc(res)
        if not math.isfinite(peak):
            continue
        ox, oy = (px - lx, py - ly) if small_is_moving else (lx - px, ly - py)
        if (ox, oy) in seen:
            continue
        seen.add((ox, oy))
        warp_o = np.array([[1.0, 0.0, float(ox)], [0.0, 1.0, float(oy)]], dtype=np.float32)
        if not _overlap_satisfies_bounds(hf, wf, hm, wm, warp_o):
            warps.append((ox, oy, warp_o))
    return warps


def _oob_subtemplate_beats(
    fixed: np.ndarray,
    moving: np.ndarray,
    cand_score: float,
    cand_warp: np.ndarray,
    cx: float,
    cy: float,
    *,
    oob_warps: list[tuple[int, int, np.ndarray]],
) -> float | None:
    """Return a materially better out-of-bounds subtemplate correlation, else None."""
    if not oob_warps:
        return None
    center = np.array([cx, cy], dtype=np.float64)
    mapped = cand_warp[:, :2].astype(np.float64) @ center + cand_warp[:, 2].astype(np.float64)
    cand_tx, cand_ty = float(mapped[0] - cx), float(mapped[1] - cy)
    for ox, oy, warp_o in oob_warps:
        if abs(ox - cand_tx) <= OFFSET_DEDUP_PX and abs(oy - cand_ty) <= OFFSET_DEDUP_PX:
            continue
        cand_o = _warp_raw_corr(fixed, moving, warp_o)
        if _materially_better_corr(cand_o, cand_score):
            return cand_o
    return None


def _out_of_bounds_beats_score0(
    fixed: np.ndarray,
    moving: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
    score0: float,
    raw_affine: np.ndarray | None,
    *,
    get_oob_warps=None,
) -> float | None:
    """Return a materially better out-of-bounds correlation when valid ECC fails, else None."""
    if raw_affine is not None:
        raw_c = _warp_raw_corr(fixed, moving, raw_affine)
        if _materially_better_corr(raw_c, score0):
            return raw_c
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    # Direct 3-channel out-of-bounds scale probes catch scale mismatches even when ECC's
    # single best channel is 1D/degenerate or fails to converge. Cache clamped boundary
    # warps so valid in-bounds scales (e.g. 1.08 <= MAX_SINGULAR_VALUE) are never rejected.
    bound_cache: dict[tuple[float, float], tuple[bool, float | None]] = {}

    def boundary_eval(sx: float, sy: float) -> tuple[bool, float | None]:
        bx = min(MAX_SINGULAR_VALUE, max(MIN_SINGULAR_VALUE, sx))
        by = min(MAX_SINGULAR_VALUE, max(MIN_SINGULAR_VALUE, sy))
        key = (bx, by)
        if key not in bound_cache:
            wb = _scale_warp(bx, by, cx, cy, tx0, ty0)
            ok = _overlap_satisfies_bounds(hf, wf, hm, wm, wb)
            bound_cache[key] = (ok, _warp_raw_corr(fixed, moving, wb))
        return bound_cache[key]

    # In-bounds scales that themselves violate overlap bounds reject an unrefined sliver match.
    for b_scale in (MIN_SINGULAR_VALUE, 1.0 / 1.05, 1.05, MAX_SINGULAR_VALUE):
        ok_b, corr_b = boundary_eval(b_scale, b_scale)
        if not ok_b and _materially_better_corr(corr_b, score0):
            return corr_b

    for scale in _OOB_SCALE_PROBES:
        for sx, sy in ((scale, scale), (scale, 1.0), (1.0, scale)):
            warp_s = _scale_warp(sx, sy, cx, cy, tx0, ty0)
            cand = _warp_raw_corr(fixed, moving, warp_s)
            if not _materially_better_corr(cand, score0):
                continue
            if abs(scale - 1.0) < 0.20:
                ok_b, corr_b = boundary_eval(sx, sy)
                if ok_b and corr_b is not None and cand <= corr_b:
                    continue
            return cand
    # Check whether a raw subtemplate translation outside overlap bounds beats score0
    # (e.g. a sub-50% smooth sliver whose center-aligned fallback stayed inside bounds).
    sub_warps = _oob_subtemplate_warps(fixed, moving) if get_oob_warps is None else get_oob_warps()
    warp0 = np.array([[1.0, 0.0, float(tx0)], [0.0, 1.0, float(ty0)]], dtype=np.float32)
    return _oob_subtemplate_beats(fixed, moving, score0, warp0, cx, cy, oob_warps=sub_warps)


_NONPLANAR_ROT_PROBES = (-9.0, -6.0, -3.0, 3.0, 6.0, 9.0)


def _nonplanar_match_verified(
    fixed: np.ndarray,
    moving: np.ndarray,
    cx: float,
    cy: float,
    cand_score: float,
    cand_warp: np.ndarray,
    *,
    get_oob_warps=None,
) -> bool:
    """Ensure a high-scoring raw cross match is localized by non-planar artwork, not a 2D plane."""
    metrics = _plane_detrend_metrics(fixed, moving, cand_warp)
    if metrics is None:
        return False
    _, nl_corr, rms_p_nl, rms_q_nl, min_ratio = metrics
    if min(rms_p_nl, rms_q_nl) < _MIN_NONPLANAR_RMS or nl_corr < _MIN_NONPLANAR_CORR:
        return False
    if min_ratio >= _LINEAR_DOMINATED_RATIO:
        return True
    # When a 2D linear ramp carries >75% of overlap variance, verify that out-of-bounds
    # translations or out-of-bounds scales (along cand_warp's rotation and any materially
    # better in-bounds rotation) do not materially improve raw or plane-detrended agreement.
    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    u_m, _, vt_m = np.linalg.svd(cand_warp[:, :2].astype(np.float64))
    rot_m = u_m @ vt_m
    center = np.array([cx, cy], dtype=np.float64)
    mapped = cand_warp[:, :2].astype(np.float64) @ center + cand_warp[:, 2].astype(np.float64)
    cand_tx, cand_ty = float(mapped[0] - cx), float(mapped[1] - cy)

    sub_warps = _oob_subtemplate_warps(fixed, moving) if get_oob_warps is None else get_oob_warps()
    for ox, oy, warp_o in sub_warps:
        if abs(ox - cand_tx) <= OFFSET_DEDUP_PX and abs(oy - cand_ty) <= OFFSET_DEDUP_PX:
            continue
        dm_o = _plane_detrend_metrics(fixed, moving, warp_o)
        if (
            dm_o is not None
            and dm_o[0] >= cand_score
            and (_materially_better_corr(dm_o[0], cand_score) or _materially_better_detrended(dm_o[1], nl_corr))
        ):
            return False

    # Check out-of-bounds isotropic scales at their optimal translation so clipped
    # scale-mismatched hypotheses (e.g. 1.8x sideways past-square vs partial under JPEG,
    # or 1.11x ps_partial vs ps on a <50% lateral sliver) cannot hide when scaling around
    # the overlap center shifts away from the true edge.
    opt_bound_cache: dict[float, tuple[bool, float | None, float | None]] = {}

    def opt_scale_eval(scale: float) -> tuple[bool, float | None, float | None]:
        rw, rh = round(wm / scale), round(hm / scale)
        if min(rw, rh) < 16:
            return True, None, None
        m_res = cv2.resize(moving, (rw, rh), interpolation=cv2.INTER_AREA if scale > 1.0 else cv2.INTER_LINEAR)
        small_is_m = rh * rw <= hf * wf
        small, large = (m_res, fixed) if small_is_m else (fixed, m_res)
        hs, ws_s = small.shape[:2]
        hl, wl = large.shape[:2]
        tw = min(max(8, round(ws_s * SUBTEMPLATE_WIDTH)), wl)
        th = min(max(8, round(hs * SUBTEMPLATE_WIDTH)), hl)
        x0, y0 = (ws_s - tw) // 2, (hs - th) // 2
        tpl = np.ascontiguousarray(small[y0 : y0 + th, x0 : x0 + tw])
        if _rms_lab(tpl.reshape(-1, 3)) < MIN_SUBTEMPLATE_RMS:
            return True, None, None
        res = cv2.matchTemplate(large, tpl, cv2.TM_CCOEFF_NORMED)
        _, peak, _, (lx, ly) = cv2.minMaxLoc(res)
        if not math.isfinite(peak):
            return True, None, None
        p_s_x, p_s_y = x0 + 0.5 * tw - 0.5, y0 + 0.5 * th - 0.5
        p_l_x, p_l_y = lx + 0.5 * tw - 0.5, ly + 0.5 * th - 0.5
        if small_is_m:
            pm_x, pm_y = (p_s_x + 0.5) * (wm / rw) - 0.5, (p_s_y + 0.5) * (hm / rh) - 0.5
            pf_x, pf_y = p_l_x, p_l_y
        else:
            pf_x, pf_y = p_s_x, p_s_y
            pm_x, pm_y = (p_l_x + 0.5) * (wm / rw) - 0.5, (p_l_y + 0.5) * (hm / rh) - 0.5
        warp_st = np.array(
            [[scale, 0.0, pm_x - scale * pf_x], [0.0, scale, pm_y - scale * pf_y]],
            dtype=np.float32,
        )
        ok_st = _overlap_satisfies_bounds(hf, wf, hm, wm, warp_st)
        dm_st = _plane_detrend_metrics(fixed, moving, warp_st)
        return ok_st, None if dm_st is None else dm_st[0], None if dm_st is None else dm_st[1]

    def opt_boundary_eval(scale: float) -> tuple[bool, float | None, float | None]:
        bs = min(MAX_SINGULAR_VALUE, max(MIN_SINGULAR_VALUE, scale))
        if bs not in opt_bound_cache:
            opt_bound_cache[bs] = opt_scale_eval(bs)
        return opt_bound_cache[bs]

    for bs in (MIN_SINGULAR_VALUE, MAX_SINGULAR_VALUE):
        ok_b, raw_b, nl_b = opt_boundary_eval(bs)
        if (
            not ok_b
            and raw_b is not None
            and raw_b >= cand_score
            and (_materially_better_corr(raw_b, cand_score) or _materially_better_detrended(nl_b, nl_corr))
        ):
            return False

    for scale in _OOB_SCALE_PROBES:
        _, raw_st, nl_st = opt_scale_eval(scale)
        if raw_st is None or raw_st < cand_score:
            continue
        raw_beats = _materially_better_corr(raw_st, cand_score)
        nl_beats = _materially_better_detrended(nl_st, nl_corr)
        if not (raw_beats or nl_beats):
            continue
        if abs(scale - 1.0) < 0.20:
            ok_b, raw_b, nl_b = opt_boundary_eval(scale)
            if ok_b:
                raw_beats = raw_beats and (raw_b is None or raw_st > raw_b)
                nl_beats = nl_beats and (nl_b is None or (nl_st is not None and nl_st > nl_b))
                if not (raw_beats or nl_beats):
                    continue
        return False

    def scales_ok(rot: np.ndarray, base_raw: float, base_nl: float) -> bool:
        def rot_scale_warp(sx: float, sy: float) -> np.ndarray:
            lin = rot @ np.diag([sx, sy])
            shift = mapped - lin @ center
            return np.hstack([lin, shift[:, None]]).astype(np.float32)

        bound_cache: dict[tuple[float, float], tuple[bool, float | None, float | None]] = {}

        def boundary_eval(sx: float, sy: float) -> tuple[bool, float | None, float | None]:
            bx = min(MAX_SINGULAR_VALUE, max(MIN_SINGULAR_VALUE, sx))
            by = min(MAX_SINGULAR_VALUE, max(MIN_SINGULAR_VALUE, sy))
            key = (bx, by)
            if key not in bound_cache:
                wb = rot_scale_warp(bx, by)
                ok = _overlap_satisfies_bounds(hf, wf, hm, wm, wb)
                dm = _plane_detrend_metrics(fixed, moving, wb)
                bound_cache[key] = (ok, None if dm is None else dm[0], None if dm is None else dm[1])
            return bound_cache[key]

        for bs in (MIN_SINGULAR_VALUE, 1.0 / 1.05, 1.05, MAX_SINGULAR_VALUE):
            ok_b, raw_b, nl_b = boundary_eval(bs, bs)
            if not ok_b and (
                _materially_better_corr(raw_b, base_raw) or _materially_better_detrended(nl_b, base_nl)
            ):
                return False

        for scale in _OOB_SCALE_PROBES:
            for sx, sy in ((scale, scale), (scale, 1.0), (1.0, scale)):
                ws = rot_scale_warp(sx, sy)
                dm = _plane_detrend_metrics(fixed, moving, ws)
                if dm is None:
                    continue
                raw_s, nl_s = dm[0], dm[1]
                raw_beats = _materially_better_corr(raw_s, base_raw)
                nl_beats = _materially_better_detrended(nl_s, base_nl)
                if not (raw_beats or nl_beats):
                    continue
                if abs(scale - 1.0) < 0.20:
                    ok_b, raw_b, nl_b = boundary_eval(sx, sy)
                    if ok_b:
                        raw_beats = raw_beats and (raw_b is None or raw_s > raw_b)
                        nl_beats = nl_beats and (nl_b is None or nl_s > nl_b)
                        if not (raw_beats or nl_beats):
                            continue
                return False
        return True

    if not scales_ok(rot_m, cand_score, nl_corr):
        return False

    # If cand_warp failed to capture an in-bounds rotation (e.g. unrefined fallback on
    # a 1D-dominated rotated smooth gradient), verify overlap and scale bounds at the best
    # in-bounds rotation too so wrong-scale rotated slivers cannot hide behind 0-deg error.
    theta0 = math.degrees(math.atan2(float(rot_m[1, 0]), float(rot_m[0, 0])))
    best_rot: tuple[float, float, np.ndarray, bool] | None = None
    for d_deg in _NONPLANAR_ROT_PROBES:
        ang = theta0 + d_deg
        if abs(ang) > 9.0:
            continue
        rad = math.radians(ang)
        rot_p = np.array([[math.cos(rad), -math.sin(rad)], [math.sin(rad), math.cos(rad)]], dtype=np.float64)
        shift_p = mapped - rot_p @ center
        wp = np.hstack([rot_p, shift_p[:, None]]).astype(np.float32)
        dm_p = _plane_detrend_metrics(fixed, moving, wp)
        if dm_p is None:
            continue
        if best_rot is None or dm_p[0] > best_rot[0]:
            best_rot = (dm_p[0], dm_p[1], rot_p, _overlap_satisfies_bounds(hf, wf, hm, wm, wp))
    if best_rot is not None:
        raw_p, nl_p, rot_p, ok_p = best_rot
        if _materially_better_corr(raw_p, cand_score) or _materially_better_detrended(nl_p, nl_corr):
            if not ok_p:
                return False
            if not scales_ok(rot_p, max(cand_score, raw_p), max(nl_corr, nl_p)):
                return False
    return True


def _refine_skew_warps(
    fixed_ch: np.ndarray,
    moving_ch: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
    *,
    init_warp: np.ndarray | None = None,
) -> list[np.ndarray]:
    """Straight-side-only bounded-skew refinement (rigid Euclidean + bounded affine)."""
    coarse_ok = lambda w: _valid_skew_affine(  # noqa: E731
        w, tx0, ty0, cx, cy,
        max_angle_deg=_COARSE_STRAIGHT_SKEW_DEG, min_sv=_COARSE_MIN_SV,
        max_sv=_COARSE_MAX_SV, max_shift=_COARSE_CENTER_SHIFT,
    )
    rigid = _ecc_coarse_to_fine(
        fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_EUCLIDEAN, coarse_valid=coarse_ok, init_warp=init_warp
    )
    if rigid is not None and _valid_skew_affine(rigid, tx0, ty0, cx, cy):
        warps = [rigid]
        angle = abs(math.degrees(math.atan2(float(rigid[1, 0]), float(rigid[0, 0]))))
        # Below 7 deg without a coarse angle seed, any sv in [0.9, 1.1] fits MAX_AFFINE_DELTA=0.16
        # unless rigid ECC was trapped at a low-score local minimum (handled by caller fallback).
        if init_warp is not None or angle > _AFFINE_SKEW_THRESHOLD_DEG:
            seeded = _ecc_coarse_to_fine(
                fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok, init_warp=rigid
            )
            if seeded is not None and _valid_skew_affine(seeded, tx0, ty0, cx, cy):
                warps.append(seeded)
            affine = _ecc_coarse_to_fine(
                fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok, init_warp=init_warp
            )
            if affine is not None and _valid_skew_affine(affine, tx0, ty0, cx, cy):
                warps.append(affine)
        return warps
    affine = _ecc_coarse_to_fine(
        fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok, init_warp=init_warp
    )
    return [affine] if affine is not None and _valid_skew_affine(affine, tx0, ty0, cx, cy) else []


def _refine_skew_affine_seeded(
    fixed_ch: np.ndarray,
    moving_ch: np.ndarray,
    tx0: int,
    ty0: int,
    cx: float,
    cy: float,
    seed: np.ndarray,
) -> np.ndarray | None:
    """Seeded affine skew refinement when rigid ECC stopped below 7 deg with a weak score."""
    coarse_ok = lambda w: _valid_skew_affine(  # noqa: E731
        w, tx0, ty0, cx, cy,
        max_angle_deg=_COARSE_STRAIGHT_SKEW_DEG, min_sv=_COARSE_MIN_SV,
        max_sv=_COARSE_MAX_SV, max_shift=_COARSE_CENTER_SHIFT,
    )
    aff = _ecc_coarse_to_fine(
        fixed_ch, moving_ch, tx0, ty0, motion=cv2.MOTION_AFFINE, coarse_valid=coarse_ok, init_warp=seed
    )
    return aff if aff is not None and _valid_skew_affine(aff, tx0, ty0, cx, cy) else None


def _directed_turn(
    fixed: np.ndarray,
    moving_orig: np.ndarray,
    turns: int,
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
    allow_skew: bool = False,
    verify_nonplanar: bool = False,
) -> float | None:
    moving = np.ascontiguousarray(np.rot90(moving_orig, turns)) if turns else moving_orig
    if min_rms is None and min_structure == 0.0 and min_autocorr == 0.0:
        offsets = _candidate_offsets(fixed, moving)
    else:
        offsets = _candidate_offsets(
            fixed, moving, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
        )
    if allow_skew:
        skew_entries = _skew_candidate_warps(
            fixed, moving, offsets, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
        )
        if not skew_entries:
            return None
    else:
        if not offsets:
            return None
        skew_entries = [(tx0, ty0, score0, None) for tx0, ty0, score0 in offsets]

    stds = [min(float(fixed[..., ch].std()), float(moving[..., ch].std())) for ch in range(3)]
    best_ch = int(np.argmax(stds))
    use_ecc = stds[best_ch] >= MIN_ECC_CHANNEL_STD
    fixed_ch = np.ascontiguousarray(fixed[..., best_ch]) if use_ecc else None
    moving_ch = np.ascontiguousarray(moving[..., best_ch]) if use_ecc else None

    hf, wf = fixed.shape[:2]
    hm, wm = moving.shape[:2]
    # Any directed score below 2*MIN_CROSS_SCORE - 1 cannot reach MIN_CROSS_SCORE when averaged.
    min_candidate = 2.0 * MIN_CROSS_SCORE - 1.0
    check_nonplanar = verify_nonplanar and not allow_skew and min_rms is None
    sub_rms_floor = MIN_SUBTEMPLATE_RMS if min_rms is None else min(MIN_SUBTEMPLATE_RMS, min_rms * 0.5)
    oob_sub_warps: list[tuple[int, int, np.ndarray]] | None = None

    def get_oob_sub_warps() -> list[tuple[int, int, np.ndarray]]:
        nonlocal oob_sub_warps
        if oob_sub_warps is None:
            oob_sub_warps = _oob_subtemplate_warps(fixed, moving, sub_rms_floor=sub_rms_floor)
        return oob_sub_warps

    best: float | None = None
    oob_best: float | None = None
    for tx0, ty0, score0, init_warp in skew_entries:
        x_lo, x_hi = max(0, -tx0), min(wf, wm - tx0)
        y_lo, y_hi = max(0, -ty0), min(hf, hm - ty0)
        cx = 0.5 * (x_lo + x_hi - 1) if x_hi > x_lo else 0.5 * (wf - 1)
        cy = 0.5 * (y_lo + y_hi - 1) if y_hi > y_lo else 0.5 * (hf - 1)
        warp0 = np.array([[1.0, 0.0, float(tx0)], [0.0, 1.0, float(ty0)]], dtype=np.float32)

        if allow_skew or not use_ecc:
            if not use_ecc:
                if check_nonplanar and score0 >= min_candidate and not _nonplanar_match_verified(
                    fixed, moving, cx, cy, score0, warp0, get_oob_warps=get_oob_sub_warps
                ):
                    continue
                if best is None or score0 > best:
                    best = score0
                continue
            if best is None or score0 > best:
                best = score0

        if allow_skew:
            warps = _refine_skew_warps(fixed_ch, moving_ch, tx0, ty0, cx, cy, init_warp=init_warp)
            local_best: float | None = None
            for warp in warps:
                refined_score = _score_warp(
                    fixed, moving, warp, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
                )
                if refined_score is not None:
                    if local_best is None or refined_score > local_best:
                        local_best = refined_score
                    if best is None or refined_score > best:
                        best = refined_score
            # If rigid ECC stopped below 7 deg with a weak-but-plausible score (e.g. scale+skew
            # trapping rigid), also try affine seeded from rigid before giving up on this candidate.
            if init_warp is None and len(warps) == 1 and local_best is not None and 0.25 <= local_best < 0.85:
                aff = _refine_skew_affine_seeded(fixed_ch, moving_ch, tx0, ty0, cx, cy, warps[0])
                if aff is not None:
                    refined_score = _score_warp(
                        fixed, moving, aff, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
                    )
                    if refined_score is not None and (best is None or refined_score > best):
                        best = refined_score
            continue

        warp, raw_affine = _refine_ecc(fixed_ch, moving_ch, tx0, ty0, cx, cy)

        if warp is not None:
            refined_score = _score_warp(
                fixed, moving, warp, min_rms=min_rms, min_structure=min_structure, min_autocorr=min_autocorr
            )
            if refined_score is not None:
                cand = max(score0, refined_score)
                cand_warp = warp if refined_score >= score0 else warp0
                if check_nonplanar and cand >= min_candidate and not _nonplanar_match_verified(
                    fixed, moving, cx, cy, cand, cand_warp, get_oob_warps=get_oob_sub_warps
                ):
                    continue
                if best is None or cand > best:
                    best = cand
                continue
            # Do not keep an unrefined translation when a strictly better valid alignment
            # fails overlap or contrast floors (e.g., an unscaled sliver stretched across frames).
            if score0 >= min_candidate:
                raw_corr = _warp_raw_corr(fixed, moving, warp)
                if raw_corr is not None and raw_corr > score0:
                    if oob_best is None or raw_corr > oob_best:
                        oob_best = raw_corr
                    continue

        # If affine/rigid ECC failed to confirm a valid warp, refuse unrefined score0 whenever
        # an out-of-bounds warp, scale probe, or clipped-sliver offset materially improves fit.
        if score0 >= min_candidate:
            oob_corr = _out_of_bounds_beats_score0(
                fixed, moving, tx0, ty0, cx, cy, score0, raw_affine, get_oob_warps=get_oob_sub_warps
            )
            if oob_corr is not None:
                if oob_best is None or oob_corr > oob_best:
                    oob_best = oob_corr
                continue
        if check_nonplanar and score0 >= min_candidate and not _nonplanar_match_verified(
            fixed, moving, cx, cy, score0, warp0, get_oob_warps=get_oob_sub_warps
        ):
            continue
        if best is None or score0 > best:
            best = score0
    if not allow_skew and best is not None and best >= min_candidate and _materially_better_corr(oob_best, best):
        return None
    return best


def _pair_similarity(
    a: _Prepared,
    b: _Prepared,
    *,
    min_rms: float | None = None,
    min_structure: float = 0.0,
    min_autocorr: float = 0.0,
    allow_skew: bool = False,
    min_score_floor: float | None = None,
    stop_score_floor: float | None = None,
    verify_nonplanar: bool = False,
) -> float | None:
    arr_a, ratio_a = a
    arr_b, ratio_b = b
    turns = (0, 1, 2, 3) if max(ratio_a, ratio_b) >= NEAR_SQUARE_RATIO else (0, 2)
    if stop_score_floor is None:
        stop_floor = min_score_floor
    elif min_score_floor is None:
        stop_floor = stop_score_floor
    else:
        stop_floor = max(min_score_floor, stop_score_floor)
    best: float | None = None
    for k in turns:
        s_ab = _directed_turn(
            arr_a, arr_b, k, min_rms=min_rms, min_structure=min_structure,
            min_autocorr=min_autocorr, allow_skew=allow_skew,
            verify_nonplanar=verify_nonplanar,
        )
        if s_ab is None:
            continue
        if min_score_floor is not None and 0.5 * (s_ab + 1.0) < min_score_floor:
            continue
        s_ba = _directed_turn(
            arr_b, arr_a, (-k) % 4, min_rms=min_rms, min_structure=min_structure,
            min_autocorr=min_autocorr, allow_skew=allow_skew,
            verify_nonplanar=verify_nonplanar,
        )
        if s_ba is None:
            continue
        score = 0.5 * (s_ab + s_ba)
        if best is None or score > best:
            best = score
        if stop_floor is not None and score >= stop_floor:
            return score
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


_Mode = tuple[str, str, str, str]
_STD_MODE: _Mode = ("std", "std", "std", "std")
_PAST_SQUARE_RATIO_DIFF = 0.04


def _unrefined_best_turn(first: np.ndarray, other: np.ndarray) -> tuple[float, int] | None:
    """Best unrefined integer-translation score and turn across 0 and 180 degrees."""
    best: tuple[float, int] | None = None
    for k in (0, 2):
        ab = _candidate_offsets(first, np.ascontiguousarray(np.rot90(other, k)))
        if not ab:
            continue
        ba = _candidate_offsets(other, np.ascontiguousarray(np.rot90(first, -k)))
        if not ba:
            continue
        score = 0.5 * (ab[0][2] + ba[0][2])
        if best is None or score > best[0]:
            best = (score, k)
    return best


def _pair_exceeds_raw(a: _Prepared, b: _Prepared, limit: float, first_turn: int = 0) -> bool:
    """True iff _pair_similarity(a, b) > limit, checking the most promising turn first."""
    arr_a, ratio_a = a
    arr_b, ratio_b = b
    base_turns = (0, 1, 2, 3) if max(ratio_a, ratio_b) >= NEAR_SQUARE_RATIO else (0, 2)
    turns = (first_turn, *(k for k in base_turns if k != first_turn)) if first_turn in base_turns else base_turns
    for k in turns:
        s_ab = _directed_turn(arr_a, arr_b, k)
        if s_ab is None or 0.5 * (s_ab + 1.0) <= limit:
            continue
        s_ba = _directed_turn(arr_b, arr_a, (-k) % 4)
        if s_ba is not None and 0.5 * (s_ab + s_ba) > limit:
            return True
    return False


_DEFAULT_PAIR_SIMILARITY = _pair_similarity


def _detail_rep(rep: _Prepared) -> _Prepared | None:
    """High-pass interior gated by whole-interior contrast, structure, and autocorrelation."""
    hp = _highpass(rep[0])
    if _rms_lab(hp.reshape(-1, 3)) < MIN_DETAIL_RMS_LAB * math.sqrt(MIN_OVERLAP_AREA):
        return None
    if _lag_autocorr(hp) < MIN_DETAIL_AUTOCORR * 0.6:
        return None
    if _structure_min_grad(hp, np.ones(hp.shape[:2], dtype=bool)) < MIN_DETAIL_STRUCTURE * 0.5:
        return None
    return (hp, rep[1])


def _detail_sim(u: _Prepared, v: _Prepared, *, allow_skew: bool = False) -> float | None:
    return _pair_similarity(
        u, v,
        min_rms=MIN_DETAIL_RMS_LAB,
        min_structure=MIN_DETAIL_STRUCTURE,
        min_autocorr=MIN_DETAIL_AUTOCORR,
        allow_skew=allow_skew,
    )


def _quad_cross_score(
    quad: _Quad,
    *,
    sim,
    skew_sim,
    min_cross_score: float,
    min_margin: float,
    cross_sim=None,
) -> float | None:
    """Return min(cross) when both cross-side matches decisively beat both straight sides."""
    fa, ba, fb, bb = quad
    c_sim = sim if cross_sim is None else cross_sim
    cross_ab = c_sim(fa, bb)
    if cross_ab is None or cross_ab < min_cross_score:
        return None
    cross_ba = c_sim(ba, fb)
    if cross_ba is None or cross_ba < min_cross_score:
        return None
    min_cross = min(cross_ab, cross_ba)

    straight_f = sim(fa, fb)
    if straight_f is None or min_cross - straight_f < min_margin:
        return None
    straight_b = sim(ba, bb)
    if straight_b is None or min_cross - straight_b < min_margin:
        return None

    skew_f = skew_sim(fa, fb)
    if skew_f is None or min_cross - skew_f < min_margin:
        return None
    skew_b = skew_sim(ba, bb)
    if skew_b is None or min_cross - skew_b < min_margin:
        return None
    return min_cross


@lru_cache(maxsize=32)
def _hypothesis_modes(past_square: tuple[bool, ...], distinct: bool) -> tuple[tuple[_Mode, ...], tuple[_Mode, ...]]:
    """Symmetric per-face past-square and tight-crop hypotheses filtered by diagonal balance.

    Balanced modes (m0 == m1 or m2 == m3) apply the same mode-pair multiset to cross and
    straight diagonals and cannot artificially favor either one. Same-side splits
    (m0 == m2 and m1 == m3, m0 != m1) only disfavor cross and are safe in cross_modes
    (handling e.g. one duplex sensor clipping past square on both passes), while
    straight_modes uses balanced modes exclusively so refutation can never scale one
    physical side of a swapped card across both passes to mimic the other side.
    """
    cross_modes: list[_Mode] = []
    straight_modes: list[_Mode] = []
    for mode in product(("std", "ps", "tight"), repeat=4):
        if mode == _STD_MODE or mode == ("tight", "tight", "tight", "tight"):
            continue
        if any(m == "ps" and not past_square[idx] for idx, m in enumerate(mode)):
            continue
        if mode == ("ps", "ps", "ps", "ps") and not distinct:
            continue
        m0, m1, m2, m3 = mode
        if any({u, v} == {"ps", "tight"} for u, v in ((m0, m3), (m1, m2), (m0, m2), (m1, m3))):
            continue
        if m0 == m1 or m2 == m3:
            cross_modes.append(mode)
            straight_modes.append(mode)
        elif m0 == m2 and m1 == m3:
            cross_modes.append(mode)
    # A border crop or wider field can affect an entire duplex pass while
    # one or both passes clip sensors past square. Apply the relative scale
    # uniformly to both faces of a pass so neither pairing gets a scaling advantage.
    for offset in (0, 2):
        for f, b in ((True, False), (False, True), (True, True)):
            if (f and not past_square[offset]) or (b and not past_square[offset + 1]):
                continue
            for ordinary, turned, other in (("std", "ps", "tight"), ("partial", "ps_partial", "std")):
                pair = (turned if f else ordinary, turned if b else ordinary)
                mode = (other, other, *pair) if offset else (*pair, other, other)
                cross_modes.append(mode)
                straight_modes.append(mode)
    # Both passes can clip past square (same sensor on both passes, 3-of-4 faces, or all 4)
    # alongside a pass-level scale difference. Balanced splits enter both lists; same-side
    # splits (m0 == m2, m1 == m3) only disfavor cross and are safe in cross_modes.
    for p0, p1, p2, p3 in product((False, True), repeat=4):
        if not ((p0 or p1) and (p2 or p3)):
            continue
        if any(p and not past_square[idx] for idx, p in enumerate((p0, p1, p2, p3))):
            continue
        if p0 and p1 and p2 and p3 and not distinct:
            continue
        balanced = p0 == p1 or p2 == p3
        same_side = not balanced and p0 == p2 and p1 == p3
        if not (balanced or same_side):
            continue
        for scale_a in (True, False):
            pair_a = ("ps_partial" if p0 else "partial", "ps_partial" if p1 else "partial") if scale_a else (
                "ps" if p0 else "std", "ps" if p1 else "std"
            )
            pair_b = ("ps" if p2 else "std", "ps" if p3 else "std") if scale_a else (
                "ps_partial" if p2 else "partial", "ps_partial" if p3 else "partial"
            )
            mode = (*pair_a, *pair_b)
            cross_modes.append(mode)
            if balanced:
                straight_modes.append(mode)
    # Try simpler hypotheses (1-face asymmetric, then pass-level) first so confirmed swaps exit fast.
    def complexity(mode):
        return sum(k != "std" for k in mode), sum(k in ("tight", "partial", "ps_partial") for k in mode)

    return tuple(sorted(cross_modes, key=complexity)), tuple(sorted(straight_modes, key=complexity))


def _redundant_pair(ma: str, mb: str, ra: float, rb: float) -> bool:
    """True when (ma, mb) has the same relative scale/orientation as ('std', 'std')."""
    if ma == mb and ma in ("std", "tight", "partial"):
        return True
    return ma == mb and ma in ("ps", "ps_partial") and abs(ra - rb) <= _PAST_SQUARE_RATIO_DIFF


def _best_straight_pair(u: _Prepared, v: _Prepared, *, sim, skew_sim, floor: float) -> float | None:
    """Highest straight-side score across standard and bounded-skew alignment."""
    score = sim(u, v)
    if score is not None and score >= floor:
        return score
    skew = skew_sim(u, v)
    if score is None:
        return skew
    return max(score, skew) if skew is not None else score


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
    images = (front_a, back_a, front_b, back_b)
    prepared = [_prepare(image) for image in images]
    if any(item is None for item in prepared):
        return False
    fa, ba, fb, bb = (item for item in prepared if item is not None)
    # Only skip hypothesis modes when BOTH standard straight pairs exceed 1 - MIN_MARGIN
    # (which mathematically refutes every hypothesis mode); a single face matching under
    # standard 90-deg orientation must not kill past-square hypotheses on the other face.
    if _straight_precludes_swap(fa[0], fb[0]) and _straight_precludes_swap(ba[0], bb[0]):
        return False

    std_quad: _Quad = (fa, ba, fb, bb)
    dims = [_standard_dims(*image.size) for image in images]
    ws = tuple(item[0] for item in dims)
    hs = tuple(item[1] for item in dims)
    ratios: tuple[float, float, float, float] = (dims[0][2], dims[1][2], dims[2][2], dims[3][2])
    std_short = round(TARGET_LONG * CARD_WIDTH_IN / CARD_HEIGHT_IN)

    rep_cache: dict[tuple[int, str, int], _Prepared | None] = {
        (idx, "std", 0): std_quad[idx] for idx in range(4)
    }
    rms_cache: dict[int, float] = {}
    hp_cache: dict[int, _Prepared | None] = {}
    raw_cache: dict[tuple[int, int, bool], float | None] = {}
    raw_cross_cache: dict[tuple[int, int], float | None] = {}
    detail_cache: dict[tuple[int, int, bool], float | None] = {}

    def get_rep(idx: int, kind: str, ref_w: int) -> _Prepared | None:
        if kind == "ps_partial":
            kind, ref_w = "ps", round(ref_w * CLIPPED_PASS_SCALE)
        key = (idx, kind, ref_w if kind == "ps" else 0)
        if key not in rep_cache:
            if kind == "ps":
                arr = _prepare_target(images[idx], ref_w, round(ref_w * ratios[idx]), rotate_past_square=True)
                rep_cache[key] = None if arr is None else (arr, 0.0)
            else:
                scale = CLIPPED_PASS_SCALE if kind == "partial" else TIGHT_CROP_SCALE
                arr = _prepare_target(images[idx], round(ws[idx] * scale), round(hs[idx] * scale))
                rep_cache[key] = None if arr is None else (arr, ratios[idx])
        return rep_cache[key]

    def get_rms(rep: _Prepared) -> float:
        key = id(rep[0])
        if key not in rms_cache:
            rms_cache[key] = _rms_lab(rep[0].reshape(-1, 3))
        return rms_cache[key]

    def get_detail(rep: _Prepared) -> _Prepared | None:
        key = id(rep[0])
        if key not in hp_cache:
            hp_cache[key] = _detail_rep(rep)
        return hp_cache[key]

    def detail_quad_if_needed(quad: _Quad) -> _Quad | None:
        if not any(get_rms(rep) < MIN_RMS_LAB for rep in quad):
            return None
        hp_items = [get_detail(rep) for rep in quad]
        if any(item is None for item in hp_items):
            return None
        return (hp_items[0], hp_items[1], hp_items[2], hp_items[3])  # type: ignore[return-value]

    def sim_raw(u: _Prepared, v: _Prepared) -> float | None:
        key = (id(u[0]), id(v[0]), False)
        if key not in raw_cache:
            raw_cache[key] = _pair_similarity(u, v)
        return raw_cache[key]

    def sim_raw_cross(u: _Prepared, v: _Prepared) -> float | None:
        if _pair_similarity is not _DEFAULT_PAIR_SIMILARITY:
            return sim_raw(u, v)
        key = (id(u[0]), id(v[0]))
        if key not in raw_cross_cache:
            raw_cross_cache[key] = _pair_similarity(u, v, verify_nonplanar=True)
        return raw_cross_cache[key]

    def skew_raw(u: _Prepared, v: _Prepared) -> float | None:
        key = (id(u[0]), id(v[0]), True)
        if key not in raw_cache:
            raw_cache[key] = _pair_similarity(u, v, allow_skew=True)
        return raw_cache[key]

    def sim_detail(u: _Prepared, v: _Prepared) -> float | None:
        key = (id(u[0]), id(v[0]), False)
        if key not in detail_cache:
            detail_cache[key] = _detail_sim(u, v)
        return detail_cache[key]

    def skew_detail(u: _Prepared, v: _Prepared) -> float | None:
        key = (id(u[0]), id(v[0]), True)
        if key not in detail_cache:
            detail_cache[key] = _detail_sim(u, v, allow_skew=True)
        return detail_cache[key]

    def _pair_reaches(
        u: _Prepared,
        v: _Prepared,
        floor: float,
        *,
        stop_floor: float,
        is_detail: bool,
        allow_skew: bool,
        cache: dict[tuple[int, int, bool], float | None],
        miss_cache: dict[tuple[int, int, bool], float],
    ) -> float | None:
        key = (id(u[0]), id(v[0]), allow_skew)
        if key in cache:
            val = cache[key]
            return val if val is not None and val >= floor else None
        if key in miss_cache and miss_cache[key] <= floor:
            return None
        if _pair_similarity is not _DEFAULT_PAIR_SIMILARITY:
            val = (sim_detail if not allow_skew else skew_detail)(u, v) if is_detail else (
                sim_raw if not allow_skew else skew_raw
            )(u, v)
            return val if val is not None and val >= floor else None
        if is_detail:
            val = _pair_similarity(
                u, v,
                min_rms=MIN_DETAIL_RMS_LAB,
                min_structure=MIN_DETAIL_STRUCTURE,
                min_autocorr=MIN_DETAIL_AUTOCORR,
                allow_skew=allow_skew,
                min_score_floor=floor,
                stop_score_floor=stop_floor,
            )
        else:
            val = _pair_similarity(
                u, v, allow_skew=allow_skew, min_score_floor=floor, stop_score_floor=stop_floor
            )
        if val is not None and val >= floor:
            # If we finished all turns without reaching stop_floor, val is the exact maximum
            # over all turns because every pruned turn had upper bound < floor <= val.
            if val < stop_floor:
                cache[key] = val
            return val
        prev_miss = miss_cache.get(key)
        miss_cache[key] = floor if prev_miss is None else min(prev_miss, floor)
        return None

    raw_miss_cache: dict[tuple[int, int, bool], float] = {}
    detail_miss_cache: dict[tuple[int, int, bool], float] = {}

    def straight_reaches(
        u: _Prepared,
        v: _Prepared,
        floor: float,
        *,
        is_detail: bool,
        stop_floor: float | None = None,
    ) -> float | None:
        strict_low = math.nextafter(floor, math.inf)
        strict_high = math.nextafter(floor if stop_floor is None else max(floor, stop_floor), math.inf)
        cache = detail_cache if is_detail else raw_cache
        miss = detail_miss_cache if is_detail else raw_miss_cache
        # Always evaluate allow_skew=False first so affine scale refinement is never skipped
        # on unskewed or mildly skewed straight-side hypotheses.
        plain = _pair_reaches(
            u, v, strict_low, stop_floor=strict_high, is_detail=is_detail, allow_skew=False,
            cache=cache, miss_cache=miss,
        )
        if plain is not None and plain >= strict_high:
            return plain
        skew_low = strict_low if plain is None else math.nextafter(plain, math.inf)
        skew = _pair_reaches(
            u, v, skew_low, stop_floor=strict_high, is_detail=is_detail, allow_skew=True,
            cache=cache, miss_cache=miss,
        )
        if plain is None:
            return skew
        return max(plain, skew) if skew is not None else plain

    def mode_ref_w(mode: _Mode) -> int:
        normal_ws = [ws[idx] for idx, kind in enumerate(mode) if kind == "std"]
        if not normal_ws:
            normal_ws = [ws[idx] for idx, kind in enumerate(mode) if kind not in ("ps", "ps_partial")]
        return max(normal_ws) if normal_ws else std_short

    def build_quad(mode: _Mode) -> _Quad | None:
        ref_w = mode_ref_w(mode)
        items = [get_rep(idx, kind, ref_w) for idx, kind in enumerate(mode)]
        if any(item is None for item in items):
            return None
        return (items[0], items[1], items[2], items[3])  # type: ignore[return-value]

    def fast_straight_precludes(quad: _Quad, *, sim, min_score: float, min_margin: float) -> bool:
        q_fa, q_ba, q_fb, q_bb = quad
        sf = sim(q_fa, q_fb)
        if sf is None or sf < min_score:
            return False
        sb = sim(q_ba, q_bb)
        if sb is None or sb < min_score:
            return False
        min_s = min(sf, sb)
        if min_s > 1.0 - min_margin:
            return True
        cab = sim(q_fa, q_bb)
        if cab is None or min_s - cab < min_margin:
            return False
        cba = sim(q_ba, q_fb)
        return cba is not None and min_s - cba >= min_margin

    raw_crossed: dict[_Mode, float] = {}
    det_crossed: dict[_Mode, float] = {}

    # Fast symmetric straight-alignment exit for ordinary skewed/slightly-cropped genuine pairs
    # that narrowly missed the unrefined translation cutoff (e.g., 3.5-5 deg skew or 2-4% crop).
    if _pair_similarity is _DEFAULT_PAIR_SIMILARITY and all(get_rms(rep) >= MIN_RMS_LAB for rep in std_quad):
        uf = _unrefined_best_turn(fa[0], fb[0])
        if uf is not None and uf[0] >= 0.70:
            ub = _unrefined_best_turn(ba[0], bb[0])
            if ub is not None and ub[0] >= 0.70:
                limit = 1.0 - MIN_MARGIN
                if _pair_exceeds_raw(fa, fb, limit, uf[1]) and _pair_exceeds_raw(ba, bb, limit, ub[1]):
                    return False

    # Only five yes/no decisions select the mode list. Never cache images,
    # scores or verdicts between different physical copies.
    cross_modes, straight_modes = _hypothesis_modes(
        tuple(r < 1.0 for r in ratios), max(ratios) - min(ratios) > _PAST_SQUARE_RATIO_DIFF,
    )
    hp_std: _Quad | None = None
    hp_std_done = False

    def get_hp_std() -> _Quad | None:
        nonlocal hp_std, hp_std_done
        if not hp_std_done:
            hp_std = detail_quad_if_needed(std_quad)
            hp_std_done = True
        return hp_std

    def check_refuted(
        raw_hits: dict[_Mode, float],
        det_hits: dict[_Mode, float],
    ) -> bool:
        best_raw = max(raw_hits.values()) if raw_hits else None
        best_det = max(det_hits.values()) if det_hits else None
        raw_refuted = best_raw is None
        det_refuted = best_det is None
        crossed_set = set(raw_hits) | set(det_hits)

        raw_bar = best_raw - MIN_MARGIN if best_raw is not None else None
        det_bar = best_det - MIN_DETAIL_MARGIN if best_det is not None else None
        raw_det_bar = (
            max(math.nextafter(MIN_DETAIL_CROSS_SCORE, -math.inf), raw_bar) if raw_bar is not None else None
        )
        std_raw_top = math.nextafter(
            max(v for v in (MIN_CROSS_SCORE, raw_bar, det_bar) if v is not None), math.inf
        )
        std_det_top = math.nextafter(
            max(v for v in (MIN_DETAIL_CROSS_SCORE, det_bar, raw_det_bar) if v is not None), math.inf
        )

        std_sf_raw: float | None = None
        std_sf_raw_done = False
        std_sb_raw: float | None = None
        std_sb_raw_done = False

        def std_raw_straight(pair_f: bool) -> float | None:
            nonlocal std_sf_raw, std_sf_raw_done, std_sb_raw, std_sb_raw_done
            if pair_f:
                if not std_sf_raw_done:
                    std_sf_raw = _best_straight_pair(fa, fb, sim=sim_raw, skew_sim=skew_raw, floor=std_raw_top)
                    std_sf_raw_done = True
                return std_sf_raw
            if not std_sb_raw_done:
                std_sb_raw = _best_straight_pair(ba, bb, sim=sim_raw, skew_sim=skew_raw, floor=std_raw_top)
                std_sb_raw_done = True
            return std_sb_raw

        def std_straight_ok(pair_f: bool, floor: float, *, is_detail: bool) -> bool:
            if is_detail:
                hp_s = get_hp_std()
                if hp_s is None:
                    return False
                u, v = (hp_s[0], hp_s[2]) if pair_f else (hp_s[1], hp_s[3])
                score = _best_straight_pair(u, v, sim=sim_detail, skew_sim=skew_detail, floor=std_det_top)
                return score is not None and score >= floor
            score = std_raw_straight(pair_f)
            return score is not None and score >= floor

        def raw_straight_disagrees(quad: _Quad, red_f: bool, red_b: bool, bar: float) -> bool:
            """True iff raw Lab measured at least one straight pair at <= bar (not abstention)."""
            if red_f:
                sf_std = std_raw_straight(True)
                if sf_std is not None and sf_std <= bar:
                    return True
            if red_b:
                sb_std = std_raw_straight(False)
                if sb_std is not None and sb_std <= bar:
                    return True
            strict_bar = math.nextafter(bar, math.inf)
            sf = _best_straight_pair(quad[0], quad[2], sim=sim_raw, skew_sim=skew_raw, floor=strict_bar)
            if sf is not None and sf <= bar:
                return True
            sb = _best_straight_pair(quad[1], quad[3], sim=sim_raw, skew_sim=skew_raw, floor=strict_bar)
            return sb is not None and sb <= bar

        def detail_can_refute_raw(quad: _Quad, hp_quad: _Quad, min_sd: float, bar: float) -> bool:
            """Confirm high-pass straight agreement is not masking a smooth-color front/back swap."""
            cab_d = sim_detail(hp_quad[0], hp_quad[3])
            cba_d = sim_detail(hp_quad[1], hp_quad[2])
            if cab_d is not None and cba_d is not None and min_sd - max(cab_d, cba_d) >= MIN_DETAIL_MARGIN:
                return True
            strict_bar = math.nextafter(bar, math.inf)
            sim_low = lambda u, v: _pair_similarity(u, v, min_rms=MIN_DETAIL_RMS_LAB)  # noqa: E731
            skew_low = lambda u, v: _pair_similarity(  # noqa: E731
                u, v, min_rms=MIN_DETAIL_RMS_LAB, allow_skew=True
            )
            sf_low = _best_straight_pair(quad[0], quad[2], sim=sim_low, skew_sim=skew_low, floor=strict_bar)
            if sf_low is None or sf_low <= bar:
                return False
            sb_low = _best_straight_pair(quad[1], quad[3], sim=sim_low, skew_sim=skew_low, floor=strict_bar)
            return sb_low is not None and sb_low > bar

        def straight_min(
            quad: _Quad,
            red_f: bool,
            red_b: bool,
            low_floor: float,
            high_floor: float,
            *,
            is_detail: bool,
            exact: bool = False,
            check_std_red: bool = True,
        ) -> float | None:
            if check_std_red:
                if red_f and not std_straight_ok(True, low_floor, is_detail=is_detail):
                    return None
                if red_b and not std_straight_ok(False, low_floor, is_detail=is_detail):
                    return None
            if exact:
                sim, skew = (sim_detail, skew_detail) if is_detail else (sim_raw, skew_raw)
                strict_high = math.nextafter(high_floor, math.inf)
                sf = _best_straight_pair(quad[0], quad[2], sim=sim, skew_sim=skew, floor=strict_high)
                if sf is None or sf < low_floor:
                    return None
                sb = _best_straight_pair(quad[1], quad[3], sim=sim, skew_sim=skew, floor=min(strict_high, sf))
                if sb is None or sb < low_floor:
                    return None
                return min(sf, sb)
            sf = straight_reaches(quad[0], quad[2], low_floor, stop_floor=high_floor, is_detail=is_detail)
            if sf is None:
                return None
            sb = straight_reaches(quad[1], quad[3], low_floor, stop_floor=min(high_floor, sf), is_detail=is_detail)
            if sb is None:
                return None
            return min(sf, sb)

        for mode in (_STD_MODE, *straight_modes):
            if raw_refuted and det_refuted:
                return True
            if mode in crossed_set:
                continue
            is_std = mode == _STD_MODE
            m0, m1, m2, m3 = mode
            red_f = not is_std and _redundant_pair(m0, m2, ratios[0], ratios[2])
            red_b = not is_std and _redundant_pair(m1, m3, ratios[1], ratios[3])

            active_raw_bars = [
                b for b, done in ((raw_bar, raw_refuted), (det_bar, det_refuted)) if b is not None and not done
            ]
            raw_low = min(MIN_CROSS_SCORE, *active_raw_bars) if is_std else min(active_raw_bars)
            raw_high = max(MIN_CROSS_SCORE, *active_raw_bars) if is_std else max(active_raw_bars)
            raw_possible = not (
                (red_f and not std_straight_ok(True, raw_low, is_detail=False))
                or (red_b and not std_straight_ok(False, raw_low, is_detail=False))
            )
            raw_std_disagreed = (
                raw_bar is not None
                and not raw_refuted
                and (
                    (red_f and (sf_std := std_raw_straight(True)) is not None and sf_std <= raw_bar)
                    or (red_b and (sb_std := std_raw_straight(False)) is not None and sb_std <= raw_bar)
                )
            )

            det_bars_pre = [
                b
                for b, done in (
                    (det_bar, det_refuted),
                    (raw_det_bar, raw_refuted or raw_std_disagreed),
                )
                if b is not None and not done
            ]
            det_low_pre = (
                min(MIN_DETAIL_CROSS_SCORE, *det_bars_pre) if is_std else (min(det_bars_pre) if det_bars_pre else None)
            )
            hp_std_available = get_hp_std() is not None
            det_red_blocks = (
                hp_std_available
                and det_low_pre is not None
                and (
                    (red_f and not std_straight_ok(True, det_low_pre, is_detail=True))
                    or (red_b and not std_straight_ok(False, det_low_pre, is_detail=True))
                )
            )
            det_possible = (is_std or bool(det_bars_pre)) and not det_red_blocks
            if not raw_possible and not det_possible:
                continue
            quad = std_quad if is_std else build_quad(mode)
            if quad is None:
                continue

            min_s: float | None = None
            if raw_possible:
                min_s = straight_min(quad, red_f, red_b, raw_low, raw_high, is_detail=False, exact=is_std)
                if min_s is not None:
                    if raw_bar is not None and min_s > raw_bar:
                        raw_refuted = True
                    if det_bar is not None and min_s > det_bar:
                        det_refuted = True
                    if is_std and min_s >= MIN_CROSS_SCORE:
                        cab = sim_raw(quad[0], quad[3])
                        cba = sim_raw(quad[1], quad[2])
                        if cab is not None and cba is not None and min_s - max(cab, cba) >= MIN_MARGIN:
                            return True
                    if raw_refuted and det_refuted:
                        return True

            if not det_possible:
                continue
            # Detail straight-side refutation applies whenever det_bar is still unrefuted,
            # on the standard quad, or when raw genuinely abstained on a low-contrast quad
            # without any raw straight disagreement.
            det_bars: list[float] = []
            if det_bar is not None and not det_refuted:
                det_bars.append(det_bar)
            if raw_det_bar is not None and not raw_refuted and not raw_std_disagreed and min_s is None:
                det_bars.append(raw_det_bar)
            if not is_std and not det_bars:
                continue
            hp_quad = get_hp_std() if is_std else detail_quad_if_needed(quad)
            if hp_quad is None:
                continue
            det_low = min(MIN_DETAIL_CROSS_SCORE, *det_bars) if is_std else min(det_bars)
            det_high = max(MIN_DETAIL_CROSS_SCORE, *det_bars) if is_std else max(det_bars)
            min_sd = straight_min(
                hp_quad,
                red_f,
                red_b,
                det_low,
                det_high,
                is_detail=True,
                exact=is_std,
                check_std_red=hp_std_available,
            )
            if min_sd is not None:
                if det_bar is not None and min_sd > det_bar:
                    det_refuted = True
                if (
                    raw_bar is not None
                    and not raw_refuted
                    and not raw_std_disagreed
                    and min_s is None
                    and min_sd >= MIN_DETAIL_CROSS_SCORE
                    and min_sd > raw_bar
                    and not raw_straight_disagrees(quad, red_f, red_b, raw_bar)
                    and detail_can_refute_raw(quad, hp_quad, min_sd, raw_bar)
                ):
                    raw_refuted = True
                if is_std and min_sd >= MIN_DETAIL_CROSS_SCORE:
                    cab_d = sim_detail(hp_quad[0], hp_quad[3])
                    cba_d = sim_detail(hp_quad[1], hp_quad[2])
                    if cab_d is not None and cba_d is not None and min_sd - max(cab_d, cba_d) >= MIN_DETAIL_MARGIN:
                        return True
                if raw_refuted and det_refuted:
                    return True

        return raw_refuted and det_refuted

    # Preserve exact threshold-injection contract on the standard quad first, while still
    # refuting standard cross hits against competing straight-side hypotheses.
    std_raw = _quad_cross_score(
        std_quad,
        sim=sim_raw,
        skew_sim=skew_raw,
        min_cross_score=MIN_CROSS_SCORE,
        min_margin=MIN_MARGIN,
        cross_sim=sim_raw_cross,
    )
    if std_raw is not None:
        raw_crossed[_STD_MODE] = std_raw
        if not check_refuted(raw_crossed, det_crossed):
            return True
    hp_std_quad = get_hp_std()
    if hp_std_quad is not None:
        std_det = _quad_cross_score(
            hp_std_quad,
            sim=sim_detail,
            skew_sim=skew_detail,
            min_cross_score=MIN_DETAIL_CROSS_SCORE,
            min_margin=MIN_DETAIL_MARGIN,
        )
        if std_det is not None:
            det_crossed[_STD_MODE] = std_det
            if not check_refuted(raw_crossed, det_crossed):
                return True
        if fast_straight_precludes(
            hp_std_quad, sim=sim_detail, min_score=MIN_DETAIL_CROSS_SCORE, min_margin=MIN_DETAIL_MARGIN
        ):
            return False

    std_raw_ab = sim_raw_cross(fa, bb)

    def std_cross_ok(pair_ab: bool, *, is_detail: bool) -> bool:
        if is_detail:
            hp_s = get_hp_std()
            if hp_s is None:
                return False
            u, v = (hp_s[0], hp_s[3]) if pair_ab else (hp_s[1], hp_s[2])
            score = sim_detail(u, v)
            return score is not None and score >= MIN_DETAIL_CROSS_SCORE
        score = std_raw_ab if pair_ab else sim_raw_cross(ba, fb)
        return score is not None and score >= MIN_CROSS_SCORE

    for mode in cross_modes:
        m0, m1, m2, m3 = mode
        red_ab = _redundant_pair(m0, m3, ratios[0], ratios[3])
        red_ba = _redundant_pair(m1, m2, ratios[1], ratios[2])
        ref_w = mode_ref_w(mode)
        r0 = get_rep(0, m0, ref_w)
        r3 = get_rep(3, m3, ref_w)
        if r0 is None or r3 is None:
            continue

        raw_ab_ok = (not red_ab or std_cross_ok(True, is_detail=False)) and (
            (s_ab := sim_raw_cross(r0, r3)) is not None and s_ab >= MIN_CROSS_SCORE
        )
        quad: _Quad | None = None
        if raw_ab_ok and (not red_ba or std_cross_ok(False, is_detail=False)):
            r1 = get_rep(1, m1, ref_w)
            r2 = get_rep(2, m2, ref_w)
            if r1 is None or r2 is None:
                continue
            quad = (r0, r1, r2, r3)
            score = _quad_cross_score(
                quad,
                sim=sim_raw,
                skew_sim=skew_raw,
                min_cross_score=MIN_CROSS_SCORE,
                min_margin=MIN_MARGIN,
                cross_sim=sim_raw_cross,
            )
            if score is not None:
                raw_crossed[mode] = score
                if not check_refuted(raw_crossed, det_crossed):
                    return True
                continue

        if quad is None:
            r1 = get_rep(1, m1, ref_w)
            r2 = get_rep(2, m2, ref_w)
            if r1 is None or r2 is None:
                continue
            quad = (r0, r1, r2, r3)
        hp_quad = detail_quad_if_needed(quad)
        if hp_quad is None:
            continue
        if (red_ab and not std_cross_ok(True, is_detail=True)) or (red_ba and not std_cross_ok(False, is_detail=True)):
            continue
        det_score = _quad_cross_score(
            hp_quad,
            sim=sim_detail,
            skew_sim=skew_detail,
            min_cross_score=MIN_DETAIL_CROSS_SCORE,
            min_margin=MIN_DETAIL_MARGIN,
        )
        if det_score is not None:
            det_crossed[mode] = det_score
            if not check_refuted(raw_crossed, det_crossed):
                return True

    return False
