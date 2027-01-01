"""Recover orientation from substantial common print on partial or near-square exposures.

The transform locates comparisons on disposable thumbnails only. No transformed
pixel, scale, inferred edge or new corner is returned to the measurement code.
Orientation alone is never evidence of the same physical copy or authority to
link or grade.
"""

from __future__ import annotations

import hashlib
import math

import cv2
import numpy as np
from PIL import Image

from card_grading.crossed_sides import _lag_autocorr, _overlap_satisfies_bounds, _structure_min_grad

# Fixed-area isotropic thumbnail (geometric mean of sides) keeps pixel work,
# blur kernels and local windows invariant to quarter turns and aspect flips.
_TARGET_AREA_SIDE = 480.0
_MIN_SIDE_PX = 320

# Geometric acceptance bounds (symmetric under warp inversion).
# Under fixed-area normalization, 45% area overlap bounds scale by sqrt(1/0.45) = 1.491.
_MAX_SCALE = 1.50
_MAX_ANISOTROPY = 1.025
_MAX_ANGLE_DEG = 12.5
_MIN_ECC_CORR = 0.98
_MIN_UNCLIPPED_OVERLAP = 0.36

# Keypoint consensus bounds (deterministic and symmetric).
_MAX_HAMMING_DIST = 42
_MIN_INLIERS = 8
_MIN_INLIER_SPREAD = 0.25
_INLIER_REPROJ_PX = 2.5
_CONSENSUS_SEED_CAP = 64
_CONSENSUS_TIE_CAP = 120
_MIN_PAIR_BASELINE_PX = 20.0
_MAX_VOTE_BUCKETS = 32

# Symmetric 4-parameter modest exposure & white-balance drift bounds
# (three bounded multiplicative gains plus one neutral exposure offset).
_MAX_GAIN = 1.10
_MAX_WB_RATIO = 1.12
_MAX_OFFSET = 14.0
_MAX_MEAN_SHIFT = 20.0
_MAX_CHROMA_SHIFT = 22.0
_MAX_MEAN_ERR = 4.0
_MAX_LOCAL_ERR = 18.0
# Independent symmetric achromatic physical-capture extensions (never per-channel tinting).
_MIN_GAMMA = 0.75
_MAX_LAMP_RAMP = 25.0

# Independent interior 2D printed detail and non-repetition bounds.
_MIN_HP_RMS = 4.0
_MIN_STRUCTURE_HP = 1.5
_MIN_AUTOCORR = 0.20
_MAX_SECONDARY_PEAK = 0.88
# Low-contrast crisp 2D printed-shape corroboration bounds (corner-sparse pastel fallback).
_MIN_BLOCK_QUAD_RMS = 6.0
_MIN_BLOCK_EDGE_P99 = 2.5
_MIN_BLOCK_SMIN = 0.60
_MIN_BLOCK_ISOTROPY = 0.40
_MIN_BLOCK_AUTOCORR = 0.40
_MIN_BLOCK_INK_AMP = 12.0
_MIN_EDGE_CORR = 0.92
_MIN_COARSE_TEMPLATE = 0.70
_MIN_COARSE_ECC_CORR = 0.90


def _prepare_thumbnail(
    image: Image.Image, *, same_size: bool,
) -> tuple[np.ndarray, int, tuple[int, int, bytes]]:
    """Build an isotropic fixed-area thumbnail and a quarter-turn-invariant ordering key."""
    base_turn = int(image.width > image.height)
    oriented = image.transpose(Image.Transpose.ROTATE_90) if base_turn else image
    rgb_full = oriented if oriented.mode == "RGB" else oriented.convert("RGB")
    w, h = rgb_full.size
    # Different sizes settle the ordering without reading every channel into a
    # second full-frame array. PIL bins RGB channels in the same order as NumPy.
    digest = b""
    if same_size:
        counts = np.asarray(rgb_full.histogram(), dtype=np.int64)
        digest = hashlib.sha256(counts.tobytes()).digest()
    canon_key = (w, h, digest)
    scale = _TARGET_AREA_SIDE / math.sqrt(w * h)
    nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
    thumb = rgb_full.resize((nw, nh), Image.Resampling.BICUBIC)
    return np.ascontiguousarray(np.asarray(thumb)), base_turn, canon_key


def _print_key(rgb: np.ndarray) -> bytes:
    return min(hashlib.sha256(np.rot90(rgb, k).tobytes()).digest() for k in range(4))


def _features(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    keys, desc = cv2.ORB_create(nfeatures=1400, edgeThreshold=15).detectAndCompute(grey, None)
    pts = np.asarray([k.pt for k in keys], dtype=np.float32) if keys else np.empty((0, 2), dtype=np.float32)
    return grey, pts, desc


def _plausible(warp: np.ndarray | None) -> float | None:
    """Return signed rotation angle (rad) if warp is a positive-orientation bounded similarity."""
    if warp is None or warp.shape != (2, 3) or not np.isfinite(warp).all():
        return None
    linear = warp[:, :2].astype(np.float64)
    if float(np.linalg.det(linear)) <= 0.0:
        return None
    u, sv, vt = np.linalg.svd(linear)
    s_max, s_min = float(sv[0]), float(sv[1])
    if s_min <= 0.0 or s_min < 1.0 / _MAX_SCALE or s_max > _MAX_SCALE:
        return None
    if s_max / s_min > _MAX_ANISOTROPY:
        return None
    rot = u @ vt
    angle_rad = math.atan2(float(rot[1, 0]), float(rot[0, 0]))
    if abs(math.degrees(angle_rad)) > _MAX_ANGLE_DEG:
        return None
    return angle_rad


def _unclipped_mask(h: int, w: int, angle_rad: float) -> np.ndarray:
    """Pixels guaranteed inside the canvas under any mild rotation by up to +-angle_rad."""
    a = abs(angle_rad)
    if a < 1e-3:
        return np.full((h, w), 255, np.uint8)
    c, s = math.cos(a), math.sin(a)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    hx, hy = (w - 1) * 0.5, (h - 1) * 0.5
    dx = np.abs(xx - hx)
    dy = np.abs(yy - hy)
    inside = (c * dx + s * dy <= hx) & (s * dx + c * dy <= hy)
    return inside.astype(np.uint8) * 255


def _masked_ncc(u: np.ndarray, v: np.ndarray, mask: np.ndarray) -> float:
    p = u[mask].astype(np.float64)
    q = v[mask].astype(np.float64)
    p0 = p - p.mean()
    q0 = q - q.mean()
    denom = math.sqrt(float(np.sum(p0 * p0) * np.sum(q0 * q0)))
    if denom <= 0.0:
        return 0.0
    val = float(np.sum(p0 * q0) / denom)
    return val if math.isfinite(val) else 0.0


def _deterministic_similarity(p_m: np.ndarray, q_m: np.ndarray, dists: np.ndarray) -> np.ndarray | None:
    """Deterministic, symmetric 2-point similarity consensus with complex Umeyama refinement."""
    n = len(p_m)
    if n < _MIN_INLIERS:
        return None
    sorted_d = np.sort(dists)
    if n > _CONSENSUS_SEED_CAP:
        cutoff = float(sorted_d[_CONSENSUS_SEED_CAP - 1])
        seed_idx = np.flatnonzero(dists <= cutoff)
        if len(seed_idx) > _CONSENSUS_TIE_CAP:
            seed_idx = np.argsort(dists, kind="mergesort")[:_CONSENSUS_TIE_CAP]
    else:
        seed_idx = np.arange(n, dtype=np.int32)

    pz_all = p_m[:, 0].astype(np.float64) + 1j * p_m[:, 1].astype(np.float64)
    qz_all = q_m[:, 0].astype(np.float64) + 1j * q_m[:, 1].astype(np.float64)
    pz = pz_all[seed_idx]
    qz = qz_all[seed_idx]
    ii, jj = np.triu_indices(len(seed_idx), k=1)
    dp = pz[jj] - pz[ii]
    dq = qz[jj] - qz[ii]
    baseline_ok = (np.abs(dp) >= _MIN_PAIR_BASELINE_PX) & (np.abs(dq) >= _MIN_PAIR_BASELINE_PX)
    if not np.any(baseline_ok):
        return None
    ii, dp, dq = ii[baseline_ok], dp[baseline_ok], dq[baseline_ok]
    z_cand = dq / dp
    scales = np.abs(z_cand)
    angles_deg = np.degrees(np.angle(z_cand))
    plausible = (scales >= 1.0 / _MAX_SCALE) & (scales <= _MAX_SCALE) & (np.abs(angles_deg) <= _MAX_ANGLE_DEG + 1.5)
    if not np.any(plausible):
        return None
    ii, z_cand, scales, angles_deg = ii[plausible], z_cand[plausible], scales[plausible], angles_deg[plausible]
    t_cand = qz[ii] - z_cand * pz[ii]

    if len(z_cand) > _MAX_VOTE_BUCKETS:
        # Quantize using symmetric mid-scale translation so (p, q) and (q, p) bin identically.
        mid = t_cand / np.sqrt(z_cand)
        keys = np.column_stack([
            np.round(np.log(scales) * 25.0),
            np.round(angles_deg * 0.5),
            np.round(mid.real / 6.0),
            np.round(mid.imag / 6.0),
        ]).astype(np.int32)
        _, inv_idx, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
        order_b = np.argsort(-counts, kind="mergesort")
        top_b = order_b[:_MAX_VOTE_BUCKETS]
        if len(order_b) > _MAX_VOTE_BUCKETS:
            min_vote = counts[top_b[-1]]
            top_b = order_b[counts[order_b] >= min_vote][: _MAX_VOTE_BUCKETS * 2]
        z_eval = np.empty(len(top_b), dtype=np.complex128)
        t_eval = np.empty(len(top_b), dtype=np.complex128)
        for slot, b_id in enumerate(top_b):
            members = inv_idx == b_id
            z_mean = complex(np.mean(z_cand[members]))
            if abs(z_mean) <= 1e-6:
                z_mean = complex(z_cand[members][0])
            z_eval[slot] = z_mean
            t_eval[slot] = complex(np.mean(t_cand[members]))
    else:
        z_eval, t_eval = z_cand, t_cand

    inv_z = 1.0 / z_eval
    ef = np.abs(z_eval[:, None] * pz_all[None, :] + t_eval[:, None] - qz_all[None, :])
    eb = np.abs((qz_all[None, :] - t_eval[:, None]) * inv_z[:, None] - pz_all[None, :])
    inl = (ef <= _INLIER_REPROJ_PX) & (eb <= _INLIER_REPROJ_PX)
    counts_h = inl.sum(axis=1)
    top_count = int(counts_h.max())
    if top_count < _MIN_INLIERS:
        return None
    best_mask = None
    best_err = float("inf")
    for idx in np.flatnonzero(counts_h == top_count):
        m_row = inl[idx]
        err_sum = float(np.sum(ef[idx, m_row] ** 2 + eb[idx, m_row] ** 2))
        if err_sum < best_err:
            best_err = err_sum
            best_mask = m_row
    if best_mask is None:
        return None

    # Exact symmetric Umeyama similarity refit on consensus inliers.
    pi, qi = pz_all[best_mask], qz_all[best_mask]
    pm_c, qm_c = pi.mean(), qi.mean()
    dp_i, dq_i = pi - pm_c, qi - qm_c
    num_p = float(np.sum(np.abs(dp_i) ** 2))
    num_q = float(np.sum(np.abs(dq_i) ** 2))
    cross = np.sum(dq_i * np.conj(dp_i))
    if num_p <= 1e-6 or num_q <= 1e-6 or abs(cross) <= 1e-6:
        return None
    s_opt = math.sqrt(num_q / num_p)
    z_opt = s_opt * (cross / abs(cross))
    t_opt = qm_c - z_opt * pm_c
    a, b = float(z_opt.real), float(z_opt.imag)
    warp = np.array([[a, -b, float(t_opt.real)], [b, a, float(t_opt.imag)]], dtype=np.float32)
    return warp if _plausible(warp) is not None else None


def _frame_detail_and_uniqueness(grey: np.ndarray, valid: np.ndarray) -> bool:
    """Require real 2D interior printed detail and reject smooth, 1D, noisy or periodic patterns."""
    ys, xs = np.where(valid)
    if ys.size < 256:
        return False
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    bh, bw = y1 - y0, x1 - x0
    if min(bh, bw) < 64:
        return False
    # Trim inward from the overlap boundary so a shared outer border around a smooth interior cannot pass.
    ty, tx = max(6, round(bh * 0.10)), max(6, round(bw * 0.10))
    if bh - 2 * ty < 40 or bw - 2 * tx < 40:
        return False
    inner = np.zeros_like(valid, dtype=bool)
    inner[y0 + ty : y1 - ty, x0 + tx : x1 - tx] = True
    inner &= valid
    if int(inner.sum()) < 256:
        return False
    gf = grey.astype(np.float32)
    hp = gf - cv2.GaussianBlur(gf, (0, 0), 10.0)
    if float(hp[inner].std()) < _MIN_HP_RMS:
        return False
    if _structure_min_grad(hp[..., None], inner) < _MIN_STRUCTURE_HP:
        return False
    if _lag_autocorr(hp[..., None], inner, lag=4) < _MIN_AUTOCORR:
        return False
    return _inner_non_periodic(gf, y0, y1, x0, x1, ty, tx)


def _project_log_gains(log_g: np.ndarray) -> np.ndarray:
    lim = math.log(_MAX_GAIN)
    out = np.clip(log_g, -lim, lim)
    max_spread = math.log(_MAX_WB_RATIO)
    lo, hi = float(out.min()), float(out.max())
    spread = hi - lo
    if spread > max_spread:
        mid = 0.5 * (lo + hi)
        out = mid + (out - mid) * (max_spread / spread)
    return out


def _fit_symmetric_photometric(u: np.ndarray, v: np.ndarray, valid: np.ndarray) -> tuple[np.ndarray, float] | None:
    """Fit bounded modest WB/exposure drift symmetrically under u <-> v."""
    n_valid = int(valid.sum())
    min_unsat = max(64, int(0.10 * n_valid))
    dmu = np.zeros(3, dtype=np.float64)
    stats: list[tuple[float, float, float, float, float]] = []
    for c in range(3):
        uc_all = u[:, :, c][valid].astype(np.float64)
        vc_all = v[:, :, c][valid].astype(np.float64)
        dmu[c] = float(uc_all.mean() - vc_all.mean())
        unsat = valid & (u[:, :, c] > 3.0) & (u[:, :, c] < 252.0) & (v[:, :, c] > 3.0) & (v[:, :, c] < 252.0)
        if int(unsat.sum()) >= min_unsat:
            uc = u[:, :, c][unsat].astype(np.float64)
            vc = v[:, :, c][unsat].astype(np.float64)
        else:
            uc, vc = uc_all, vc_all
        stats.append((
            float(np.dot(uc, uc)),
            float(np.dot(vc, vc)),
            float(np.sum(uc)),
            float(np.sum(vc)),
            float(uc.size),
        ))
    if not (np.all(np.abs(dmu) <= _MAX_MEAN_SHIFT) and float(dmu.max() - dmu.min()) <= _MAX_CHROMA_SHIFT):
        return None

    log_g = np.zeros(3, dtype=np.float64)
    o0 = 0.0
    lim_t = 0.5 * math.log(_MAX_GAIN)
    den_o = max(1.0, sum(nc for _, _, _, _, nc in stats))
    for _ in range(6):
        s = np.exp(0.5 * log_g)
        num_o = sum(su / s[c] - s[c] * sv for c, (_, _, su, sv, _) in enumerate(stats))
        o0 = max(-_MAX_OFFSET, min(_MAX_OFFSET, num_o / den_o))
        new_log_g = np.zeros(3, dtype=np.float64)
        for c, (suu, svv, su, sv, _) in enumerate(stats):
            t = 0.5 * log_g[c]
            for _ in range(4):
                em2, ep2 = math.exp(-2.0 * t), math.exp(2.0 * t)
                em1, ep1 = math.exp(-t), math.exp(t)
                d1 = -2.0 * suu * em2 + 2.0 * svv * ep2 + 2.0 * o0 * su * em1 + 2.0 * o0 * sv * ep1
                d2 = 4.0 * suu * em2 + 4.0 * svv * ep2 - 2.0 * o0 * su * em1 + 2.0 * o0 * sv * ep1
                if d2 <= 1e-6:
                    break
                step = d1 / d2
                if not math.isfinite(step):
                    break
                t = max(-lim_t, min(lim_t, t - step))
            new_log_g[c] = 2.0 * t
        log_g = _project_log_gains(new_log_g)
    s = np.exp(0.5 * log_g)
    num_o = sum(su / s[c] - s[c] * sv for c, (_, _, su, sv, _) in enumerate(stats))
    o0 = max(-_MAX_OFFSET, min(_MAX_OFFSET, num_o / den_o))
    return np.exp(log_g), o0


def _gamma_residual_ok(
    u: np.ndarray,
    v: np.ndarray,
    valid: np.ndarray,
    *,
    max_mean: float,
    max_local: float,
) -> bool:
    """Symmetric 1-DOF achromatic gamma curve (identical across R, G, B; no free offset or tint)."""
    mid = valid[..., None] & (u > 10.0) & (u < 245.0) & (v > 10.0) & (v < 245.0)
    if int(mid.sum()) < max(192, int(0.15 * 3 * int(valid.sum()))):
        return False
    lu = np.log(u[mid].astype(np.float64) / 255.0)
    lv = np.log(v[mid].astype(np.float64) / 255.0)
    den = float(np.dot(lv, lv))
    if den <= 1e-9:
        return False
    gam = math.sqrt(float(np.dot(lu, lu)) / den)
    if not (math.isfinite(gam) and _MIN_GAMMA <= gam <= 1.0 / _MIN_GAMMA):
        return False
    sg = math.sqrt(gam)
    u_mid = 255.0 * np.power(np.clip(u / 255.0, 0.0, 1.0), 1.0 / sg)
    v_mid = 255.0 * np.power(np.clip(v / 255.0, 0.0, 1.0), sg)
    err = np.abs(u_mid - v_mid).max(axis=2).astype(np.float32)
    return float(err[valid].mean()) <= max_mean and float(cv2.blur(err, (11, 11))[valid].max()) <= max_local


def _lamp_plane_residual_ok(
    u: np.ndarray,
    v: np.ndarray,
    valid: np.ndarray,
    g: np.ndarray,
    o0: float,
    *,
    max_mean: float,
    max_local: float,
) -> bool:
    """Symmetric zero-mean achromatic linear illumination plane on top of bounded (g, o0)."""
    ys, xs = np.where(valid)
    if ys.size < 256:
        return False
    sg = np.sqrt(g.astype(np.float32))
    # Antisymmetric channel residual under u <-> v; average across channels keeps lamp strictly neutral.
    r_ach = (u / sg - (v * sg + float(o0))).mean(axis=2)
    xc, yc = float(xs.mean()), float(ys.mean())
    dx = (xs - xc).astype(np.float64)
    dy = (ys - yc).astype(np.float64)
    coef, *_ = np.linalg.lstsq(np.column_stack([dx, dy]), r_ach[valid].astype(np.float64), rcond=None)
    if not np.isfinite(coef).all():
        return False
    yy, xx = np.mgrid[0 : u.shape[0], 0 : u.shape[1]].astype(np.float32)
    plane = (coef[0] * (xx - xc) + coef[1] * (yy - yc)).astype(np.float32)
    if float(np.abs(plane[valid]).max()) > _MAX_LAMP_RAMP:
        return False
    pred_u = np.clip((v * sg + float(o0) + plane[..., None]) * sg, 0.0, 255.0)
    pred_v = np.clip((u / sg - float(o0) - plane[..., None]) / sg, 0.0, 255.0)
    err = (0.5 * (np.abs(u - pred_u) / sg + np.abs(v - pred_v) * sg)).max(axis=2)
    return float(err[valid].mean()) <= max_mean and float(cv2.blur(err, (11, 11))[valid].max()) <= max_local


def _photometric_and_residual(
    a_blur: np.ndarray,
    b_blur: np.ndarray,
    valid: np.ndarray,
    *,
    max_mean: float = _MAX_MEAN_ERR,
    max_local: float = _MAX_LOCAL_ERR,
) -> bool:
    """Require strict agreement on ink colour and local printed details after bounded drift fit."""
    u = a_blur.astype(np.float32)
    v = b_blur.astype(np.float32)
    fit = _fit_symmetric_photometric(u, v, valid)
    if fit is None:
        return False
    g, o0 = fit
    gf = g.astype(np.float32)
    sg = np.sqrt(gf)
    of = (sg * float(o0)).astype(np.float32)
    pred_u = np.clip(v * gf + of, 0.0, 255.0)
    pred_v = np.clip((u - of) / gf, 0.0, 255.0)
    err = (0.5 * (np.abs(u - pred_u) / sg + np.abs(v - pred_v) * sg)).max(axis=2)
    if float(err[valid].mean()) <= max_mean and float(cv2.blur(err, (11, 11))[valid].max()) <= max_local:
        return True
    if _gamma_residual_ok(u, v, valid, max_mean=max_mean, max_local=max_local):
        return True
    return _lamp_plane_residual_ok(u, v, valid, g, o0, max_mean=max_mean, max_local=max_local)


def _verify_frame(
    src_rgb: np.ndarray,
    dst_rgb: np.ndarray,
    src_grey: np.ndarray,
    dst_grey: np.ndarray,
    warp: np.ndarray,
    angle_rad: float,
) -> tuple[bool, np.ndarray | None]:
    h_s, w_s = src_grey.shape
    h_d, w_d = dst_grey.shape
    ms = _unclipped_mask(h_s, w_s, angle_rad)
    md = _unclipped_mask(h_d, w_d, angle_rad)
    ms_in_d = cv2.warpAffine(ms, warp, (w_d, h_d), flags=cv2.INTER_NEAREST)
    combined = cv2.bitwise_and(ms_in_d, md)
    if float(np.count_nonzero(combined)) < _MIN_UNCLIPPED_OVERLAP * (h_d * w_d):
        return False, None
    # Every interpolation tap, blur and local window must remain inside observed pixels.
    valid = cv2.erode(combined, np.ones((19, 19), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) == 255
    if not np.any(valid):
        return False, None
    warped_grey = cv2.warpAffine(src_grey, warp, (w_d, h_d))
    if _masked_ncc(warped_grey, dst_grey, valid) < _MIN_ECC_CORR:
        return False, None
    if not _frame_detail_and_uniqueness(dst_grey, valid):
        return False, None
    a_blur = cv2.GaussianBlur(cv2.warpAffine(src_rgb, warp, (w_d, h_d)), (5, 5), 1)
    b_blur = cv2.GaussianBlur(dst_rgb, (5, 5), 1)
    if not _photometric_and_residual(a_blur, b_blur, valid):
        return False, None
    return True, valid


def _inliers_well_spread(pts: np.ndarray, valid: np.ndarray) -> bool:
    ys, xs = np.where(valid)
    if ys.size == 0 or len(pts) < _MIN_INLIERS:
        return False
    y0, y1 = int(ys.min()), int(ys.max())
    x0, x1 = int(xs.min()), int(xs.max())
    bh, bw = max(1, y1 - y0), max(1, x1 - x0)
    uniq = np.unique(np.round(pts, 1), axis=0)
    if len(uniq) < _MIN_INLIERS:
        return False
    span = np.ptp(uniq, axis=0)
    return float(span[0]) >= _MIN_INLIER_SPREAD * bw and float(span[1]) >= _MIN_INLIER_SPREAD * bh


def _refine_ecc(ga: np.ndarray, gb: np.ndarray, init_warp: np.ndarray) -> np.ndarray | None:
    angle_rad = _plausible(init_warp)
    if angle_rad is None:
        return None
    ma = _unclipped_mask(*ga.shape, angle_rad)
    mb = _unclipped_mask(*gb.shape, angle_rad)
    ecc_mask = cv2.bitwise_and(cv2.warpAffine(ma, init_warp, gb.shape[::-1], flags=cv2.INTER_NEAREST), mb)
    if not np.any(ecc_mask):
        return None
    try:
        corr, warp = cv2.findTransformECC(
            ga,
            gb,
            init_warp.copy(),
            cv2.MOTION_AFFINE,
            (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 1e-5),
            inputMask=ecc_mask,
        )
    except cv2.error:
        return None
    return warp if corr >= _MIN_ECC_CORR else None


def _corroborated_keypoints(
    p: np.ndarray,
    da: np.ndarray,
    q: np.ndarray,
    db: np.ndarray,
    warp: np.ndarray,
    inv_warp: np.ndarray,
    valid_a: np.ndarray,
    valid_b: np.ndarray,
) -> bool:
    """Confirm well-spread ORB keypoints inside valid overlap corroborate the final warp."""
    ha, wa = valid_a.shape
    hb, wb = valid_b.shape
    pi = np.round(p).astype(np.int32)
    qi = np.round(q).astype(np.int32)
    in_a = (pi[:, 0] >= 0) & (pi[:, 0] < wa) & (pi[:, 1] >= 0) & (pi[:, 1] < ha)
    in_a[in_a] &= valid_a[pi[in_a, 1], pi[in_a, 0]]
    in_b = (qi[:, 0] >= 0) & (qi[:, 0] < wb) & (qi[:, 1] >= 0) & (qi[:, 1] < hb)
    in_b[in_b] &= valid_b[qi[in_b, 1], qi[in_b, 0]]
    if int(in_a.sum()) < _MIN_INLIERS or int(in_b.sum()) < _MIN_INLIERS:
        return False
    pv, dav = p[in_a], da[in_a]
    qv, dbv = q[in_b], db[in_b]
    p_proj = (pv @ warp[:, :2].T) + warp[:, 2]
    q_proj = (qv @ inv_warp[:, :2].T) + inv_warp[:, 2]
    thresh2 = _INLIER_REPROJ_PX * _INLIER_REPROJ_PX
    d_b2 = (p_proj[:, 0:1] - qv[:, 0:1].T) ** 2 + (p_proj[:, 1:2] - qv[:, 1:2].T) ** 2
    d_a2 = (pv[:, 0:1] - q_proj[:, 0:1].T) ** 2 + (pv[:, 1:2] - q_proj[:, 1:2].T) ** 2
    gi, gj = np.where((d_b2 <= thresh2) & (d_a2 <= thresh2))
    if gi.size < _MIN_INLIERS:
        return False
    ham = np.unpackbits(np.bitwise_xor(dav[gi], dbv[gj]), axis=1).sum(axis=1)
    ok = ham < _MAX_HAMMING_DIST
    if int(ok.sum()) < _MIN_INLIERS:
        return False
    return _inliers_well_spread(pv[gi[ok]], valid_a) and _inliers_well_spread(qv[gj[ok]], valid_b)


def _match(
    rgb_a: np.ndarray,
    feat_a: tuple[np.ndarray, np.ndarray, np.ndarray | None],
    rgb_b: np.ndarray,
    feat_b: tuple[np.ndarray, np.ndarray, np.ndarray | None],
) -> bool:
    ga, pa, da = feat_a
    gb, pb, db = feat_b
    if da is None or db is None:
        return False
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da, db)
    good = [(m.queryIdx, m.trainIdx, m.distance) for m in matches if m.distance < _MAX_HAMMING_DIST]
    if len(good) < _MIN_INLIERS:
        return False
    idx_a = np.asarray([g[0] for g in good], dtype=np.int32)
    idx_b = np.asarray([g[1] for g in good], dtype=np.int32)
    dists = np.asarray([g[2] for g in good], dtype=np.float32)
    p_m, q_m = pa[idx_a], pb[idx_b]

    init_warp = _deterministic_similarity(p_m, q_m, dists)
    if init_warp is None:
        return False

    # Refine with masked ECC; try inverse direction only if forward ECC fails to converge.
    warp = _refine_ecc(ga, gb, init_warp)
    if warp is None:
        rev_warp = _refine_ecc(gb, ga, cv2.invertAffineTransform(init_warp))
        if rev_warp is None:
            return False
        warp = cv2.invertAffineTransform(rev_warp)

    angle_rad = _plausible(warp)
    if angle_rad is None:
        return False
    if not _overlap_satisfies_bounds(*ga.shape, *gb.shape, warp):
        return False
    inv_warp = cv2.invertAffineTransform(warp)
    if _plausible(inv_warp) is None:
        return False

    # Independent symmetric verification in both coordinate frames.
    ok_b, valid_b = _verify_frame(rgb_a, rgb_b, ga, gb, warp, angle_rad)
    if not ok_b or valid_b is None:
        return False
    ok_a, valid_a = _verify_frame(rgb_b, rgb_a, gb, ga, inv_warp, -angle_rad)
    if not ok_a or valid_a is None:
        return False

    # Confirm well-spread inlier keypoints inside valid overlap against the final refined warp.
    return _corroborated_keypoints(pa, da, pb, db, warp, inv_warp, valid_a, valid_b)


def _inner_non_periodic(gf: np.ndarray, y0: int, y1: int, x0: int, x1: int, ty: int, tx: int) -> bool:
    """Reject translationally repeated patterns with strong secondary correlation peaks."""
    sub = gf[y0 + ty : y1 - ty, x0 + tx : x1 - tx]
    sh, sw = sub.shape
    my, mx = max(12, round(sh * 0.22)), max(12, round(sw * 0.22))
    if sh - 2 * my < 32 or sw - 2 * mx < 32:
        return False
    tpl = sub[my : sh - my, mx : sw - mx]
    if float(tpl.std()) < 4.0:
        return False
    res = cv2.matchTemplate(sub, tpl, cv2.TM_CCOEFF_NORMED)
    dil = cv2.dilate(res, np.ones((9, 9), np.uint8))
    ry, rx = np.mgrid[0 : res.shape[0], 0 : res.shape[1]]
    far = ((ry - my) ** 2 + (rx - mx) ** 2) >= (16**2)
    peaks = res[(res == dil) & far]
    return not (peaks.size and float(peaks.max()) >= _MAX_SECONDARY_PEAK)


def _low_contrast_block_detail(grey: np.ndarray, valid: np.ndarray) -> tuple[bool, float]:
    """Independent positive proof of crisp, non-planar, non-periodic 2D printed shapes."""
    ys, xs = np.where(valid)
    if ys.size < 256:
        return False, 0.0
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    bh, bw = y1 - y0, x1 - x0
    if min(bh, bw) < 64:
        return False, 0.0
    ty, tx = max(6, round(bh * 0.10)), max(6, round(bw * 0.10))
    if bh - 2 * ty < 40 or bw - 2 * tx < 40:
        return False, 0.0
    inner = np.zeros_like(valid, dtype=bool)
    inner[y0 + ty : y1 - ty, x0 + tx : x1 - tx] = True
    inner &= valid
    if int(inner.sum()) < 256:
        return False, 0.0
    gf = grey.astype(np.float32)
    iy, ix = np.where(inner)
    yn = (iy - 0.5 * (y0 + y1)) / max(1.0, float(bh))
    xn = (ix - 0.5 * (x0 + x1)) / max(1.0, float(bw))
    basis = np.column_stack([np.ones_like(xn), xn, yn, xn * xn, xn * yn, yn * yn])
    vals = gf[inner].astype(np.float64)
    coef, *_ = np.linalg.lstsq(basis, vals, rcond=None)
    if float((vals - basis @ coef).std()) < _MIN_BLOCK_QUAD_RMS:
        return False, 0.0
    gx = cv2.Sobel(gf, cv2.CV_32F, 1, 0, ksize=3) * (1.0 / 8.0)
    gy = cv2.Sobel(gf, cv2.CV_32F, 0, 1, ksize=3) * (1.0 / 8.0)
    inner3 = np.zeros_like(inner)
    inner3[1:-1, 1:-1] = (
        inner[1:-1, 1:-1] & inner[:-2, 1:-1] & inner[2:, 1:-1] & inner[1:-1, :-2] & inner[1:-1, 2:]
    )
    if int(inner3.sum()) < 256:
        return False, 0.0
    gxv, gyv = gx[inner3].astype(np.float64), gy[inner3].astype(np.float64)
    if (float(np.percentile(np.abs(gxv), 99)) < _MIN_BLOCK_EDGE_P99
            or float(np.percentile(np.abs(gyv), 99)) < _MIN_BLOCK_EDGE_P99):
        return False, 0.0
    a_t, c_t, b_t = float(np.mean(gxv * gxv)), float(np.mean(gyv * gyv)), float(np.mean(gxv * gyv))
    disc = math.hypot(a_t - c_t, 2.0 * b_t)
    smin = math.sqrt(max(0.0, 0.5 * ((a_t + c_t) - disc)))
    smax = math.sqrt(max(0.0, 0.5 * ((a_t + c_t) + disc)))
    if smin < _MIN_BLOCK_SMIN or smax <= 0.0 or smin / smax < _MIN_BLOCK_ISOTROPY:
        return False, 0.0
    hp = gf - cv2.GaussianBlur(gf, (0, 0), 10.0)
    if _lag_autocorr(hp[..., None], inner, lag=4) < _MIN_BLOCK_AUTOCORR:
        return False, 0.0
    if not _inner_non_periodic(gf, y0, y1, x0, x1, ty, tx):
        return False, 0.0
    ink_amp = float(np.percentile(vals, 98) - np.percentile(vals, 2))
    return ink_amp >= _MIN_BLOCK_INK_AMP, ink_amp


def _is_low_contrast_pair(ga: np.ndarray, gb: np.ndarray) -> bool:
    """Gate low-contrast block fallback strictly to images below standard high-pass RMS with crisp shapes."""
    for g in (ga, gb):
        h, w = g.shape
        ty, tx = max(6, round(h * 0.10)), max(6, round(w * 0.10))
        if h - 2 * ty < 40 or w - 2 * tx < 40:
            return False
        gf = g.astype(np.float32)
        hp = gf - cv2.GaussianBlur(gf, (0, 0), 10.0)
        if float(hp[ty : h - ty, tx : w - tx].std()) >= _MIN_HP_RMS:
            return False
        if not _low_contrast_block_detail(g, np.ones((h, w), dtype=bool))[0]:
            return False
    return True


def _direct_coarse_init(ga: np.ndarray, gb: np.ndarray) -> np.ndarray | None:
    """Multi-scale coarse template search to initialize ECC for corner-sparse pastel shapes."""
    ha, wa = ga.shape
    hb, wb = gb.shape
    sf = 0.25
    ca_sz = (max(16, round(wa * sf)), max(16, round(ha * sf)))
    cb_sz = (max(16, round(wb * sf)), max(16, round(hb * sf)))
    ca = cv2.resize(ga, ca_sz, interpolation=cv2.INTER_AREA).astype(np.float32)
    cb = cv2.resize(gb, cb_sz, interpolation=cv2.INTER_AREA).astype(np.float32)
    raw_scales = (
        1.0, wb / wa, hb / ha,
        1.08, 1.18, 1.29, 1.41,
        1.0 / 1.08, 1.0 / 1.18, 1.0 / 1.29, 1.0 / 1.41,
    )
    scales = sorted({round(s, 4) for s in raw_scales if 1.0 / _MAX_SCALE <= s <= _MAX_SCALE})
    best_score = -1.0
    best_warp = None
    for s in scales:
        sw_a, sh_a = max(12, round(ca.shape[1] * s)), max(12, round(ca.shape[0] * s))
        ca_s = cv2.resize(ca, (sw_a, sh_a), interpolation=cv2.INTER_LINEAR)
        for trim in (0.15, 0.25):
            tx0, ty0 = round(sw_a * trim), round(sh_a * trim)
            tw, th = sw_a - 2 * tx0, sh_a - 2 * ty0
            if 12 <= tw <= cb.shape[1] and 12 <= th <= cb.shape[0]:
                tpl = ca_s[ty0 : ty0 + th, tx0 : tx0 + tw]
                if float(tpl.std()) >= 2.0:
                    _, mx, _, (lx, ly) = cv2.minMaxLoc(cv2.matchTemplate(cb, tpl, cv2.TM_CCOEFF_NORMED))
                    if mx > best_score:
                        best_score = mx
                        best_warp = np.array(
                            [[s, 0.0, (lx - tx0) / sf], [0.0, s, (ly - ty0) / sf]], dtype=np.float32
                        )
            bx0, by0 = round(cb.shape[1] * trim), round(cb.shape[0] * trim)
            bw_p, bh_p = cb.shape[1] - 2 * bx0, cb.shape[0] - 2 * by0
            if 12 <= bw_p <= sw_a and 12 <= bh_p <= sh_a:
                tpl = cb[by0 : by0 + bh_p, bx0 : bx0 + bw_p]
                if float(tpl.std()) >= 2.0:
                    _, mx, _, (lx, ly) = cv2.minMaxLoc(cv2.matchTemplate(ca_s, tpl, cv2.TM_CCOEFF_NORMED))
                    if mx > best_score:
                        best_score = mx
                        best_warp = np.array(
                            [[s, 0.0, (bx0 - lx) / sf], [0.0, s, (by0 - ly) / sf]], dtype=np.float32
                        )
    if best_warp is None or best_score < _MIN_COARSE_TEMPLATE:
        return None
    return best_warp


def _refine_coarse_to_fine_ecc(ga: np.ndarray, gb: np.ndarray, init_warp: np.ndarray) -> np.ndarray | None:
    """Half-resolution ECC pre-refinement followed by strict full-resolution ECC."""
    ha, wa = ga.shape[0] // 2, ga.shape[1] // 2
    hb, wb = gb.shape[0] // 2, gb.shape[1] // 2
    if min(ha, wa, hb, wb) < 32:
        return None
    wh = init_warp.copy()
    wh[:, 2] *= 0.5
    ang = _plausible(wh)
    if ang is None:
        return None
    ga_h = cv2.GaussianBlur(cv2.resize(ga, (wa, ha), interpolation=cv2.INTER_AREA), (0, 0), 2.5)
    gb_h = cv2.GaussianBlur(cv2.resize(gb, (wb, hb), interpolation=cv2.INTER_AREA), (0, 0), 2.5)
    ma = _unclipped_mask(ha, wa, ang)
    mb = _unclipped_mask(hb, wb, ang)
    mask_h = cv2.bitwise_and(cv2.warpAffine(ma, wh, (wb, hb), flags=cv2.INTER_NEAREST), mb)
    if not np.any(mask_h):
        return None
    try:
        corr_h, wh = cv2.findTransformECC(
            ga_h, gb_h, wh, cv2.MOTION_AFFINE,
            (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 35, 1e-4), inputMask=mask_h,
        )
    except cv2.error:
        return None
    if corr_h < _MIN_COARSE_ECC_CORR:
        return None
    # Project coarse affine seed back to isotropic similarity around the frame center before strict full-res ECC.
    lin = wh[:, :2].astype(np.float64)
    if float(np.linalg.det(lin)) <= 0.0:
        return None
    u_m, sv, vt = np.linalg.svd(lin)
    s_iso = math.sqrt(float(sv[0] * sv[1]))
    sim = (s_iso * (u_m @ vt)).astype(np.float32)
    center = np.array([wa * 0.5, ha * 0.5], dtype=np.float32)
    mapped = wh[:, :2] @ center + wh[:, 2]
    seed = np.empty((2, 3), dtype=np.float32)
    seed[:, :2] = sim
    seed[:, 2] = 2.0 * (mapped - sim @ center)
    return _refine_ecc(ga, gb, seed)


def _edge_corroborated(src_grey: np.ndarray, dst_grey: np.ndarray, warp: np.ndarray, valid: np.ndarray) -> bool:
    """Independent 2D gradient-vector and spatial-spread corroboration inside valid overlap."""
    h_d, w_d = dst_grey.shape
    w_src = cv2.warpAffine(src_grey.astype(np.float32), warp, (w_d, h_d))
    dst_f = dst_grey.astype(np.float32)
    gx_s = cv2.Sobel(w_src, cv2.CV_32F, 1, 0, ksize=3) * (1.0 / 8.0)
    gy_s = cv2.Sobel(w_src, cv2.CV_32F, 0, 1, ksize=3) * (1.0 / 8.0)
    gx_d = cv2.Sobel(dst_f, cv2.CV_32F, 1, 0, ksize=3) * (1.0 / 8.0)
    gy_d = cv2.Sobel(dst_f, cv2.CV_32F, 0, 1, ksize=3) * (1.0 / 8.0)
    if _masked_ncc(gx_s, gx_d, valid) < _MIN_EDGE_CORR or _masked_ncc(gy_s, gy_d, valid) < _MIN_EDGE_CORR:
        return False
    ys, xs = np.where(valid)
    bh, bw = max(1, int(ys.max()) - int(ys.min())), max(1, int(xs.max()) - int(xs.min()))
    strong_e = valid & (np.hypot(gx_d, gy_d) >= _MIN_BLOCK_EDGE_P99) & (np.hypot(gx_s, gy_s) >= _MIN_BLOCK_EDGE_P99)
    ey, ex = np.where(strong_e)
    if ey.size < 64:
        return False
    return (
        (int(ex.max()) - int(ex.min())) >= _MIN_INLIER_SPREAD * bw
        and (int(ey.max()) - int(ey.min())) >= _MIN_INLIER_SPREAD * bh
    )


def _match_low_contrast(rgb_a: np.ndarray, ga: np.ndarray, rgb_b: np.ndarray, gb: np.ndarray) -> bool:
    """Direct coarse-to-fine ECC and 2D edge-corroborated verification for clean low-contrast blocks."""
    init_warp = _direct_coarse_init(ga, gb)
    if init_warp is None:
        return False
    warp = _refine_coarse_to_fine_ecc(ga, gb, init_warp)
    if warp is None:
        rev_warp = _refine_coarse_to_fine_ecc(gb, ga, cv2.invertAffineTransform(init_warp))
        if rev_warp is None:
            return False
        warp = cv2.invertAffineTransform(rev_warp)
    angle_rad = _plausible(warp)
    if angle_rad is None or not _overlap_satisfies_bounds(*ga.shape, *gb.shape, warp):
        return False
    inv_warp = cv2.invertAffineTransform(warp)
    if _plausible(inv_warp) is None:
        return False
    for s_rgb, d_rgb, s_g, d_g, w_mat, a_rad in (
        (rgb_a, rgb_b, ga, gb, warp, angle_rad),
        (rgb_b, rgb_a, gb, ga, inv_warp, -angle_rad),
    ):
        h_d, w_d = d_g.shape
        ms = _unclipped_mask(*s_g.shape, a_rad)
        md = _unclipped_mask(h_d, w_d, a_rad)
        comb = cv2.bitwise_and(cv2.warpAffine(ms, w_mat, (w_d, h_d), flags=cv2.INTER_NEAREST), md)
        if float(np.count_nonzero(comb)) < _MIN_UNCLIPPED_OVERLAP * (h_d * w_d):
            return False
        valid = cv2.erode(comb, np.ones((19, 19), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0) == 255
        if not np.any(valid):
            return False
        if _masked_ncc(cv2.warpAffine(s_g, w_mat, (w_d, h_d)), d_g, valid) < _MIN_ECC_CORR:
            return False
        ok_detail, ink_amp = _low_contrast_block_detail(d_g, valid)
        if not ok_detail:
            return False
        if not _edge_corroborated(s_g, d_g, w_mat, valid):
            return False
        a_blur = cv2.GaussianBlur(cv2.warpAffine(s_rgb, w_mat, (w_d, h_d)), (5, 5), 1)
        b_blur = cv2.GaussianBlur(d_rgb, (5, 5), 1)
        # Scale residual limits proportionally to low ink contrast so recolored or missing blocks cannot slip under 18.
        if not _photometric_and_residual(
            a_blur,
            b_blur,
            valid,
            max_mean=min(_MAX_MEAN_ERR, 0.20 * ink_amp),
            max_local=min(_MAX_LOCAL_ERR, 0.45 * ink_amp),
        ):
            return False
    return True


def _resolve_dihedral(rgb_a: np.ndarray, rgb_b: np.ndarray, matcher) -> int | None:
    """Require exactly one supported rotation and zero supported reflections."""
    supported: list[int] = []
    for k in (0, 1, 2, 3):
        cand_view = np.ascontiguousarray(np.rot90(rgb_b, k))
        if matcher(cand_view):
            supported.append(k)
            if len(supported) > 1:
                return None
    if not supported:
        return None
    flipped = rgb_b[:, ::-1]
    for k in (0, 1, 2, 3):
        refl_view = np.ascontiguousarray(np.rot90(flipped, k))
        if matcher(refl_view):
            return None
    return supported[0]


def fragment_turns(reference: Image.Image, candidate: Image.Image) -> int | None:
    """Resolve quarter-turn orientation from strong common print, invariant to order and turns."""
    if min(*reference.size, *candidate.size) < _MIN_SIDE_PX:
        return None
    same_size = sorted(reference.size) == sorted(candidate.size)
    rgb_ref, turn_ref, key_ref = _prepare_thumbnail(reference, same_size=same_size)
    rgb_cand, turn_cand, key_cand = _prepare_thumbnail(candidate, same_size=same_size)
    # Canonicalize pair order using a quarter-turn-invariant image key so (A, B) and (B, A)
    # follow the exact same verification path.
    swapped = key_ref < key_cand
    if key_ref == key_cand:
        # Equal colour counts do not imply equal printing. Break rare ties
        # with the actual thumbnail, invariant to a quarter turn.
        swapped = _print_key(rgb_ref) < _print_key(rgb_cand)
    if swapped:
        rgb_a, turn_a, rgb_b, turn_b = rgb_cand, turn_cand, rgb_ref, turn_ref
    else:
        rgb_a, turn_a, rgb_b, turn_b = rgb_ref, turn_ref, rgb_cand, turn_cand

    feat_a = _features(rgb_a)
    matched_k = (
        _resolve_dihedral(rgb_a, rgb_b, lambda view: _match(rgb_a, feat_a, view, _features(view)))
        if feat_a[2] is not None
        else None
    )
    if matched_k is None:
        ga = feat_a[0]
        gb = cv2.cvtColor(rgb_b, cv2.COLOR_RGB2GRAY)
        if _is_low_contrast_pair(ga, gb):
            matched_k = _resolve_dihedral(
                rgb_a, rgb_b, lambda view: _match_low_contrast(rgb_a, ga, view, cv2.cvtColor(view, cv2.COLOR_RGB2GRAY)),
            )
    if matched_k is None:
        return None

    turns = turn_b + matched_k - turn_a
    return (-turns if swapped else turns) % 4
