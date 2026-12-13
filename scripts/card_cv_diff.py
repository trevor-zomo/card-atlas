#!/usr/bin/env python3
"""Pure NumPy + PIL computer-vision alignment and defect-diff engine for PSA grading pairs.

Consumes a ``comparison_pairs.jsonl`` manifest of same-card (high-grade ``ref`` vs. lower-grade
``target``) pairs, strips PSA slabs when needed, aligns ``target`` onto ``ref`` via FFT phase
correlation + scale refinement, normalizes scanner illumination/exposure, computes quantitative
corner/edge/surface/centering defect metrics, and writes ``cv_diffs.jsonl`` plus aligned crops
and visual comparison sheets.

Dependencies: Python 3.12 stdlib, ``numpy`` (>=1.26), and ``Pillow`` (>=10.2) only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PORTRAIT_CANVAS = (640, 896)  # (width, height)
LANDSCAPE_CANVAS = (896, 640)  # (width, height)
DEFECT_THRESHOLD = 0.14
SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


# ---------------------------------------------------------------------------
# Slab stripping & cropping (reusing verified geometry from build_all_sports_psa_dataset.py)
# ---------------------------------------------------------------------------


def trim_uniform_margin(rgb: np.ndarray) -> np.ndarray:
    """Trim pure-white or pure-black studio margin ONLY (never trims inside the slab)."""
    h, w = rgb.shape[:2]
    if h < 10 or w < 10:
        return rgb
    corners = np.array([rgb[2, 2], rgb[2, -3], rgb[-3, 2], rgb[-3, -3]], dtype=np.float32)
    if float(np.std(corners, axis=0).max()) > 15.0:
        return rgb
    bg = np.median(corners, axis=0)
    if not (float(bg.min()) > 235.0 or float(bg.max()) < 15.0):
        return rgb
    dist = np.abs(rgb.astype(np.float32) - bg[None, None, :]).max(axis=2)
    ys = np.where((dist > 20.0).any(axis=1))[0]
    xs = np.where((dist > 20.0).any(axis=0))[0]
    if ys.size < h * 0.4 or xs.size < w * 0.4:
        return rgb
    return rgb[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1]


def _red_strip_score(strip: np.ndarray) -> float:
    if strip.size == 0:
        return 0.0
    s = strip.astype(np.int16)
    r, g, b = s[..., 0], s[..., 1], s[..., 2]
    return float(((r > 120) & (r - g > 50) & (r - b > 50)).mean())


def _find_front_red_bottom(rgb: np.ndarray) -> float | None:
    h, w = rgb.shape[:2]
    top_h = max(1, int(h * 0.25))
    mid = rgb[:top_h, w // 4 : (3 * w) // 4].astype(np.int16)
    if mid.size == 0:
        return None
    r, g, b = mid[..., 0], mid[..., 1], mid[..., 2]
    rows = np.flatnonzero(((r > 110) & (r - g > 45) & (r - b > 45)).mean(axis=1) >= 0.45)
    if rows.size == 0:
        return None
    first = int(rows[0])
    cands = rows[(rows >= first + int(h * 0.08)) & (rows <= first + int(h * 0.22))]
    return float(cands[-1]) / h if cands.size else None


def refine_psa_well_border(rgb: np.ndarray, max_trim_frac: float = 0.06) -> np.ndarray:
    """Optionally trim dark/uniform inner PSA plastic well rails without eating into card borders.

    Only trims an outer band (up to ``max_trim_frac`` per side) when it is uniformly dark
    (typical PSA well shadow / black scanner bed behind clear rail) or near-pure-white outer
    background followed by a sharp transition to the physical card edge.
    """
    h, w = rgb.shape[:2]
    if h < 64 or w < 64:
        return rgb

    gray = (
        0.299 * rgb[..., 0].astype(np.float32)
        + 0.587 * rgb[..., 1].astype(np.float32)
        + 0.114 * rgb[..., 2].astype(np.float32)
    )

    def _side_trim(band: np.ndarray, max_px: int) -> int:
        # band shape: (max_px + 4, span), row 0 is outermost edge
        if max_px <= 1 or band.shape[0] < 4:
            return 0
        row_mean = band.mean(axis=1)
        row_std = band.std(axis=1)
        # Case 1: dark inner PSA well (mean < 45, std < 22) transitioning to card (> 65)
        if row_mean[0] < 45.0 and row_std[0] < 22.0:
            idx = 0
            while idx < max_px and row_mean[idx] < 48.0 and row_std[idx] < 24.0:
                idx += 1
            if 0 < idx <= max_px and row_mean[min(idx + 1, len(row_mean) - 1)] > 65.0:
                return idx
        # Case 2: uniform bright white scanner gap (> 244, std < 8) around darker card (< 210)
        if row_mean[0] > 244.0 and row_std[0] < 8.0:
            idx = 0
            while idx < max_px and row_mean[idx] > 242.0 and row_std[idx] < 10.0:
                idx += 1
            if 0 < idx <= max_px and row_mean[min(idx + 1, len(row_mean) - 1)] < 210.0:
                return idx
        return 0

    max_y = max(2, int(round(h * max_trim_frac)))
    max_x = max(2, int(round(w * max_trim_frac)))
    x_lo, x_hi = int(w * 0.20), int(w * 0.80)
    y_lo, y_hi = int(h * 0.20), int(h * 0.80)

    t_trim = _side_trim(gray[: max_y + 4, x_lo:x_hi], max_y)
    b_trim = _side_trim(gray[h - (max_y + 4) :][::-1, x_lo:x_hi], max_y)
    l_trim = _side_trim(gray[y_lo:y_hi, : max_x + 4].T, max_x)
    r_trim = _side_trim(gray[y_lo:y_hi, w - (max_x + 4) :][:, ::-1].T, max_x)

    nh = h - t_trim - b_trim
    nw = w - l_trim - r_trim
    if nh < h * 0.84 or nw < w * 0.84:
        return rgb
    return rgb[t_trim : h - b_trim, l_trim : w - r_trim]


def trim_light_studio_margin(rgb: np.ndarray, max_side_frac: float = 0.025) -> np.ndarray:
    """Lightly trim pure studio margins on already-cropped cards without eating physical card borders.

    - If the image has padded non-card aspect ratio (e.g. square white/black letterbox canvas),
      apply full ``trim_uniform_margin`` to remove the studio padding.
    - If it already has card aspect ratio (0.62..0.80), only trim thin pure-white (>=250) or
      pure-black (<=8) slivers up to ``max_side_frac`` per side so bright white or dark card
      borders are never stripped.
    """
    h, w = rgb.shape[:2]
    if h < 16 or w < 16:
        return rgb
    ar = min(w, h) / float(max(w, h))
    if ar > 0.80 or ar < 0.62:
        trimmed = trim_uniform_margin(rgb)
        th, tw = trimmed.shape[:2]
        t_ar = min(tw, th) / float(max(tw, th))
        if 0.58 <= t_ar <= 0.85:
            return trimmed
        return rgb

    corners = np.array([rgb[1, 1], rgb[1, -2], rgb[-2, 1], rgb[-2, -2]], dtype=np.float32)
    if float(np.std(corners, axis=0).max()) > 3.0:
        return rgb
    bg = np.median(corners, axis=0)
    if not (float(bg.min()) > 250.0 or float(bg.max()) < 8.0):
        return rgb

    dist = np.abs(rgb.astype(np.float32) - bg[None, None, :]).max(axis=2)
    ys = np.where((dist > 14.0).any(axis=1))[0]
    xs = np.where((dist > 14.0).any(axis=0))[0]
    if ys.size < h * 0.6 or xs.size < w * 0.6:
        return rgb

    y0, y1 = int(ys[0]), int(ys[-1]) + 1
    x0, x1 = int(xs[0]), int(xs[-1]) + 1
    max_y = int(round(h * max_side_frac))
    max_x = int(round(w * max_side_frac))

    # Only apply trim on sides where the uniform strip is thin (<= max_side_frac)
    if y0 > max_y:
        y0 = 0
    if (h - y1) > max_y:
        y1 = h
    if x0 > max_x:
        x0 = 0
    if (w - x1) > max_x:
        x1 = w
    return rgb[y0:y1, x0:x1]


def crop_card_image(
    im: Image.Image,
    *,
    already_cropped: bool = False,
    is_back: bool = False,
    refine_well: bool = True,
) -> tuple[Image.Image, str]:
    """Crop the physical card from a PSA slab scan or clean up an already-cropped scan.

    Handles:
      - ``already_cropped=True`` (skips slab stripping; only lightly trims uniform studio margins),
      - front-only cards (no back image required),
      - both portrait and landscape PSA slabs,
      - optional inner PSA well border refinement.
    """
    raw_rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"))
    if already_cropped:
        rgb = trim_light_studio_margin(raw_rgb)
        return Image.fromarray(rgb), "already_cropped"

    rgb = trim_uniform_margin(raw_rgb)
    h, w = rgb.shape[:2]

    ar = min(w, h) / max(float(max(w, h)), 1.0)

    if w > h:
        left_r = _red_strip_score(rgb[:, : max(1, int(w * 0.22))])
        right_r = _red_strip_score(rgb[:, min(w - 1, int(w * 0.78)) :])
        looks_like_slab = (0.50 <= ar <= 0.67) or (max(left_r, right_r) >= 0.04)
        if not looks_like_slab:
            return Image.fromarray(rgb), f"landscape_no_slab(ar={ar:.2f})"
        flip_on_right = right_r >= left_r
        if is_back:
            flip_on_right = not flip_on_right
        if flip_on_right:
            card = rgb[int(h * 0.095) : int(h * 0.905), int(w * 0.065) : int(w * 0.750)]
        else:
            card = rgb[int(h * 0.095) : int(h * 0.905), int(w * 0.250) : int(w * 0.935)]
        orient = f"landscape(right={flip_on_right})"
    else:
        red_bot = _find_front_red_bottom(rgb)
        looks_like_slab = (0.50 <= ar <= 0.67) or (red_bot is not None)
        if not looks_like_slab:
            return Image.fromarray(rgb), f"portrait_no_slab(ar={ar:.2f})"
        y0_frac = max(0.250, (red_bot + 0.045) if red_bot is not None else 0.250)
        if y0_frac > 0.31:
            y0_frac = 0.255
        card = rgb[int(h * y0_frac) : int(h * 0.935), int(w * 0.095) : int(w * 0.905)]
        orient = f"portrait(y0={y0_frac:.3f})"

    if card.shape[0] < 32 or card.shape[1] < 32:
        return Image.fromarray(rgb), "crop_fallback"

    if refine_well:
        card = refine_psa_well_border(card)

    return Image.fromarray(card), orient


# ---------------------------------------------------------------------------
# Pure-NumPy image processing primitives
# ---------------------------------------------------------------------------


def rgb_to_luma(rgb: np.ndarray) -> np.ndarray:
    """Convert float32/uint8 RGB array (H, W, 3) to float32 luminance (H, W)."""
    arr = rgb.astype(np.float32, copy=False)
    return 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]


def box_blur_2d(arr: np.ndarray, radius: int) -> np.ndarray:
    """Fast O(H*W) separable 2D box blur with edge replication padding."""
    if radius <= 0:
        return arr.astype(np.float32, copy=True)
    x = arr.astype(np.float32, copy=False)
    k = 2 * radius + 1

    # Horizontal pass
    xp = np.pad(x, ((0, 0), (radius, radius)), mode="edge")
    cs = np.empty((xp.shape[0], xp.shape[1] + 1), dtype=np.float64)
    cs[:, 0] = 0.0
    np.cumsum(xp, axis=1, out=cs[:, 1:])
    hx = ((cs[:, k:] - cs[:, :-k]) / float(k)).astype(np.float32)

    # Vertical pass
    yp = np.pad(hx, ((radius, radius), (0, 0)), mode="edge")
    cs2 = np.empty((yp.shape[0] + 1, yp.shape[1]), dtype=np.float64)
    cs2[0, :] = 0.0
    np.cumsum(yp, axis=0, out=cs2[1:, :])
    out = ((cs2[k:, :] - cs2[:-k, :]) / float(k)).astype(np.float32)
    return out


def smooth_2d(arr: np.ndarray, radius: int = 3) -> np.ndarray:
    """Two-pass box blur approximating a smooth Gaussian filter."""
    return box_blur_2d(box_blur_2d(arr, radius), radius)


def max_filter_2d(arr: np.ndarray, radius: int = 2) -> np.ndarray:
    """Separable 2D max filter (morphological dilation) in pure NumPy."""
    if radius <= 0:
        return arr.astype(np.float32, copy=True)
    x = arr.astype(np.float32, copy=False)
    h, w = x.shape
    # Horizontal
    xp = np.pad(x, ((0, 0), (radius, radius)), mode="edge")
    out_h = xp[:, :w].copy()
    for d in range(1, 2 * radius + 1):
        np.maximum(out_h, xp[:, d : d + w], out=out_h)
    # Vertical
    yp = np.pad(out_h, ((radius, radius), (0, 0)), mode="edge")
    out = yp[:h, :].copy()
    for d in range(1, 2 * radius + 1):
        np.maximum(out, yp[d : d + h, :], out=out)
    return out


def sobel_gradients(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute Sobel (gx, gy, magnitude) on a 2D float32 array with zero border."""
    g = gray.astype(np.float32, copy=False)
    h, w = g.shape
    gx = np.zeros((h, w), dtype=np.float32)
    gy = np.zeros((h, w), dtype=np.float32)
    if h >= 3 and w >= 3:
        gx[1:-1, 1:-1] = (
            -g[:-2, :-2]
            + g[:-2, 2:]
            - 2.0 * g[1:-1, :-2]
            + 2.0 * g[1:-1, 2:]
            - g[2:, :-2]
            + g[2:, 2:]
        )
        gy[1:-1, 1:-1] = (
            -g[:-2, :-2]
            - 2.0 * g[:-2, 1:-1]
            - g[:-2, 2:]
            + g[2:, :-2]
            + 2.0 * g[2:, 1:-1]
            + g[2:, 2:]
        )
    mag = np.hypot(gx, gy)
    return gx, gy, mag


def warp_scale_translate(
    img: np.ndarray,
    scale: float,
    dx: float,
    dy: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Bilinearly warp a 2D or 3D image by uniform ``scale`` around center and translation ``(dx, dy)``.

    Output pixel ``(x, y)`` samples source coordinate:
        ``src_x = (x - cx - dx) / scale + cx``
        ``src_y = (y - cy - dy) / scale + cy``
    Returns ``(warped_float32, valid_mask_bool)`` with edge-replicated borders.
    """
    h, w = img.shape[:2]
    cx = (w - 1) * 0.5
    cy = (h - 1) * 0.5
    inv_s = 1.0 / max(scale, 1e-4)

    xs = (np.arange(w, dtype=np.float32) - cx - dx) * inv_s + cx
    ys = (np.arange(h, dtype=np.float32) - cy - dy) * inv_s + cy

    valid_x = (xs >= 0.0) & (xs <= float(w - 1))
    valid_y = (ys >= 0.0) & (ys <= float(h - 1))
    valid_mask = np.outer(valid_y, valid_x)

    xs_c = np.clip(xs, 0.0, float(w - 1))
    ys_c = np.clip(ys, 0.0, float(h - 1))

    x0 = np.floor(xs_c).astype(np.int32)
    y0 = np.floor(ys_c).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)

    wx = (xs_c - x0).astype(np.float32)
    wy = (ys_c - y0).astype(np.float32)

    arr = img.astype(np.float32, copy=False)
    if arr.ndim == 2:
        w00 = (1.0 - wy)[:, None] * (1.0 - wx)[None, :]
        w01 = (1.0 - wy)[:, None] * wx[None, :]
        w10 = wy[:, None] * (1.0 - wx)[None, :]
        w11 = wy[:, None] * wx[None, :]
        out = (
            w00 * arr[y0[:, None], x0[None, :]]
            + w01 * arr[y0[:, None], x1[None, :]]
            + w10 * arr[y1[:, None], x0[None, :]]
            + w11 * arr[y1[:, None], x1[None, :]]
        )
        return out.astype(np.float32), valid_mask

    # Separable bilinear for 3D RGB (faster & lower memory)
    row_top = arr[y0, :, :] * (1.0 - wy)[:, None, None] + arr[y1, :, :] * wy[:, None, None]
    out = row_top[:, x0, :] * (1.0 - wx)[None, :, None] + row_top[:, x1, :] * wx[None, :, None]
    return out.astype(np.float32), valid_mask


def compute_ssim_map(a: np.ndarray, b: np.ndarray, radius: int = 4) -> np.ndarray:
    """Compute local SSIM map in [0, 1] for two [0, 1] float32 2D arrays."""
    c1 = 0.01**2
    c2 = 0.03**2
    x = a.astype(np.float32, copy=False)
    y = b.astype(np.float32, copy=False)

    mu_x = smooth_2d(x, radius)
    mu_y = smooth_2d(y, radius)
    mu_x2 = mu_x * mu_x
    mu_y2 = mu_y * mu_y
    mu_xy = mu_x * mu_y

    sig_x2 = np.maximum(smooth_2d(x * x, radius) - mu_x2, 0.0)
    sig_y2 = np.maximum(smooth_2d(y * y, radius) - mu_y2, 0.0)
    sig_xy = smooth_2d(x * y, radius) - mu_xy

    num = (2.0 * mu_xy + c1) * (2.0 * sig_xy + c2)
    den = (mu_x2 + mu_y2 + c1) * (sig_x2 + sig_y2 + c2)
    return np.clip(num / np.maximum(den, 1e-10), 0.0, 1.0).astype(np.float32)


# ---------------------------------------------------------------------------
# Illumination & exposure normalization
# ---------------------------------------------------------------------------


def _robust_stretch_01(gray: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    """Stretch a 2D array to [0, 1] using 2nd-98th percentiles."""
    vals = gray[mask] if (mask is not None and mask.any()) else gray.ravel()
    lo, hi = np.percentile(vals, [2.0, 98.0])
    span = max(float(hi - lo), 1e-3 if hi <= 1.5 else 10.0)
    return np.clip((gray.astype(np.float32) - float(lo)) / span, 0.0, 1.0)


def normalize_pair_illumination(
    ref_rgb: np.ndarray,
    tgt_rgb: np.ndarray,
    valid_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Normalize luminance/contrast and color balance on the matching interior region.

    Applies:
      1. Robust 2nd-98th percentile luminance stretching on the interior overlap region.
      2. Gray-world per-channel balance on the interior overlap region.
      3. Gentle median-luminance gamma alignment of target to ref so scanner gamma curves
         (REA, H&S, Fanatics) do not masquerade as surface wear.

    Returns ``(ref_norm, tgt_norm)`` as float32 arrays in ``[0.0, 1.0]``.
    """
    h, w = ref_rgb.shape[:2]
    y0, y1 = int(round(h * 0.10)), int(round(h * 0.90))
    x0, x1 = int(round(w * 0.10)), int(round(w * 0.90))
    interior = np.zeros((h, w), dtype=bool)
    interior[y0:y1, x0:x1] = True
    if valid_mask is not None:
        overlap = interior & valid_mask
        mask = overlap if int(overlap.sum()) >= 256 else interior
    else:
        mask = interior

    def _norm_one(rgb: np.ndarray) -> np.ndarray:
        arr = rgb.astype(np.float32)
        luma = rgb_to_luma(arr)
        lo, hi = np.percentile(luma[mask], [2.0, 98.0])
        span = max(float(hi - lo), 10.0)
        stretched = np.clip((arr - float(lo)) / span, 0.0, 1.0)

        # Gray-world channel balance computed strictly on the matching interior region
        ch_means = np.array([float(stretched[..., c][mask].mean()) for c in range(3)], dtype=np.float32)
        gray_mean = float(ch_means.mean())
        if gray_mean > 0.02:
            gains = np.clip(gray_mean / np.maximum(ch_means, 0.02), 0.75, 1.35)
            stretched = np.clip(stretched * gains[None, None, :], 0.0, 1.0)
        return stretched.astype(np.float32)

    ref_n = _norm_one(ref_rgb)
    tgt_n = _norm_one(tgt_rgb)

    # Gentle gamma match on interior median luminance to remove scanner tone-curve shifts
    ref_med = float(np.median(rgb_to_luma(ref_n)[mask]))
    tgt_med = float(np.median(rgb_to_luma(tgt_n)[mask]))
    if 0.08 < ref_med < 0.92 and 0.08 < tgt_med < 0.92:
        gamma = float(np.clip(math.log(ref_med) / math.log(tgt_med), 0.65, 1.55))
        if abs(gamma - 1.0) > 0.01:
            tgt_n = np.clip(np.power(np.maximum(tgt_n, 0.0), gamma), 0.0, 1.0).astype(np.float32)

    # Fine per-channel affine alignment of target to ref using robust interior percentiles (5-95)
    # so mild scanner tint or highlight compression differences don't pollute diff metrics
    for c in range(3):
        r_p5, r_p95 = np.percentile(ref_n[..., c][mask], [5.0, 95.0])
        t_p5, t_p95 = np.percentile(tgt_n[..., c][mask], [5.0, 95.0])
        r_span = float(r_p95 - r_p5)
        t_span = float(t_p95 - t_p5)
        if r_span > 0.05 and t_span > 0.05:
            scale = float(np.clip(r_span / t_span, 0.75, 1.35))
            offset = float(r_p5) - scale * float(t_p5)
            offset = float(np.clip(offset, -0.20, 0.20))
            tgt_n[..., c] = np.clip(tgt_n[..., c] * scale + offset, 0.0, 1.0)

    return ref_n, tgt_n


# ---------------------------------------------------------------------------
# FFT phase correlation & scale-refined card alignment
# ---------------------------------------------------------------------------


def _phase_correlate_2d(
    ref_grad: np.ndarray,
    tgt_grad: np.ndarray,
    max_shift_frac: float = 0.18,
) -> tuple[float, float]:
    """Sub-pixel 2D translation (dx, dy) aligning ``tgt_grad`` onto ``ref_grad`` via FFT phase correlation."""
    h, w = ref_grad.shape
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)

    a = (ref_grad - float(ref_grad.mean())) * win
    b = (tgt_grad - float(tgt_grad.mean())) * win

    fa = np.fft.fft2(a)
    fb = np.fft.fft2(b)
    cps = fa * np.conj(fb)
    cps /= np.maximum(np.abs(cps), 1e-8)
    corr = np.fft.ifft2(cps).real

    # Restrict plausible peak search to +/- max_shift_frac around origin
    max_dy = max(2, int(round(h * max_shift_frac)))
    max_dx = max(2, int(round(w * max_shift_frac)))

    ys = np.arange(h)
    xs = np.arange(w)
    sy = np.where(ys <= h // 2, ys, ys - h)
    sx = np.where(xs <= w // 2, xs, xs - w)
    allowed = np.outer(np.abs(sy) <= max_dy, np.abs(sx) <= max_dx)

    masked_corr = np.where(allowed, corr, -1e9)
    peak_idx = int(np.argmax(masked_corr))
    py, px = divmod(peak_idx, w)

    # 3-point parabolic sub-pixel refinement (modular wrap-safe)
    def _subpix(c_prev: float, c_mid: float, c_next: float) -> float:
        denom = c_prev - 2.0 * c_mid + c_next
        if abs(denom) < 1e-12:
            return 0.0
        return float(np.clip(0.5 * (c_prev - c_next) / denom, -0.5, 0.5))

    sub_y = _subpix(float(corr[(py - 1) % h, px]), float(corr[py, px]), float(corr[(py + 1) % h, px]))
    sub_x = _subpix(float(corr[py, (px - 1) % w]), float(corr[py, px]), float(corr[py, (px + 1) % w]))

    dy = float(sy[py]) + sub_y
    dx = float(sx[px]) + sub_x
    return dx, dy


def _interior_gradient_ncc(
    ref_g: np.ndarray,
    tgt_g: np.ndarray,
    valid_mask: np.ndarray | None = None,
    margin_frac: float = 0.10,
) -> float:
    """Normalized cross-correlation (Pearson r) on interior gradient magnitude maps."""
    h, w = ref_g.shape
    y0, y1 = int(round(h * margin_frac)), int(round(h * (1.0 - margin_frac)))
    x0, x1 = int(round(w * margin_frac)), int(round(w * (1.0 - margin_frac)))
    mask = np.zeros((h, w), dtype=bool)
    mask[y0:y1, x0:x1] = True
    if valid_mask is not None:
        mask = mask & valid_mask
    if int(mask.sum()) < 64:
        return 0.0

    a = ref_g[mask].astype(np.float64)
    b = tgt_g[mask].astype(np.float64)
    a = a - a.mean()
    b = b - b.mean()
    denom = math.sqrt(float(np.dot(a, a) * np.dot(b, b)))
    if denom < 1e-12:
        return 0.0
    return float(np.clip(np.dot(a, b) / denom, -1.0, 1.0))


def _prep_grad_for_align(rgb: np.ndarray) -> np.ndarray:
    """Normalized, lightly smoothed Sobel gradient magnitude for robust alignment."""
    luma = _robust_stretch_01(rgb_to_luma(rgb))
    luma_s = box_blur_2d(luma, radius=1)
    _, _, mag = sobel_gradients(luma_s)
    # Suppress outer 3% border so outer frame edges don't dominate artwork alignment
    h, w = mag.shape
    my, mx = max(2, int(round(h * 0.03))), max(2, int(round(w * 0.03)))
    mag[:my, :] = 0.0
    mag[-my:, :] = 0.0
    mag[:, :mx] = 0.0
    mag[:, -mx:] = 0.0
    return mag


def align_target_to_ref(
    ref_crop: Image.Image,
    tgt_crop: Image.Image,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, float]]:
    """Resize both cards to common canvas and align ``target`` onto ``ref``.

    Uses FFT phase correlation on windowed Sobel gradient magnitudes combined with
    scale refinement over ``[0.96, 1.04]`` maximizing interior gradient NCC.

    Returns ``(ref_rgb_u8, tgt_aligned_rgb_u8, valid_mask, align_info)``.
    """
    rw, rh = ref_crop.size
    canvas_w, canvas_h = PORTRAIT_CANVAS if rh >= rw else LANDSCAPE_CANVAS

    ref_im = ref_crop.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)
    tgt_im = tgt_crop.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)

    ref_u8 = np.asarray(ref_im, dtype=np.uint8)
    tgt_u8 = np.asarray(tgt_im, dtype=np.uint8)

    # Coarse 2x downsampled scale search over [0.96, 1.04]
    sw, sh = canvas_w // 2, canvas_h // 2
    ref_small = np.asarray(ref_im.resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
    tgt_small = np.asarray(tgt_im.resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
    ref_g_small = _prep_grad_for_align(ref_small)
    ref_g_small_sm = box_blur_2d(ref_g_small, radius=1)

    def _eval_scale_coarse(s: float) -> tuple[float, float, float]:
        if abs(s - 1.0) < 1e-6:
            scaled_rgb = tgt_small
        else:
            scaled_rgb, _ = warp_scale_translate(tgt_small, scale=s, dx=0.0, dy=0.0)
        tgt_g = _prep_grad_for_align(scaled_rgb)
        dx_s, dy_s = _phase_correlate_2d(ref_g_small, tgt_g)
        warped_g, vmask = warp_scale_translate(tgt_g, scale=1.0, dx=dx_s, dy=dy_s)
        ncc = _interior_gradient_ncc(ref_g_small_sm, box_blur_2d(warped_g, radius=1), vmask)
        return ncc, dx_s, dy_s

    best_s = 1.0
    best_ncc = -2.0
    for s in (0.96, 0.97, 0.98, 0.99, 1.00, 1.01, 1.02, 1.03, 1.04):
        ncc, _, _ = _eval_scale_coarse(s)
        if ncc > best_ncc:
            best_ncc = ncc
            best_s = s

    # Fine scale polish (+/- 0.005)
    for ds in (-0.005, 0.005):
        s_cand = float(np.clip(best_s + ds, 0.96, 1.04))
        ncc, _, _ = _eval_scale_coarse(s_cand)
        if ncc > best_ncc:
            best_ncc = ncc
            best_s = s_cand

    # Full-resolution FFT phase correlation at best scale
    ref_g_full = _prep_grad_for_align(ref_u8.astype(np.float32))
    if abs(best_s - 1.0) < 1e-6:
        tgt_scaled_f = tgt_u8.astype(np.float32)
    else:
        tgt_scaled_f, _ = warp_scale_translate(tgt_u8.astype(np.float32), scale=best_s, dx=0.0, dy=0.0)
    tgt_g_scaled = _prep_grad_for_align(tgt_scaled_f)
    dx_full, dy_full = _phase_correlate_2d(ref_g_full, tgt_g_scaled)

    # Single-pass full warp of original target image with (best_s, dx_full, dy_full)
    tgt_aligned_f, valid_mask = warp_scale_translate(
        tgt_u8.astype(np.float32),
        scale=best_s,
        dx=dx_full,
        dy=dy_full,
    )
    tgt_aligned_u8 = np.clip(np.rint(tgt_aligned_f), 0, 255).astype(np.uint8)

    # Final full-res interior gradient NCC
    tgt_g_final = _prep_grad_for_align(tgt_aligned_f)
    final_corr = _interior_gradient_ncc(
        box_blur_2d(ref_g_full, radius=1),
        box_blur_2d(tgt_g_final, radius=1),
        valid_mask,
    )

    info = {
        "alignment_corr": round(float(final_corr), 4),
        "shift_dx": round(float(dx_full), 2),
        "shift_dy": round(float(dy_full), 2),
        "scale": round(float(best_s), 4),
    }
    return ref_u8, tgt_aligned_u8, valid_mask, info


# ---------------------------------------------------------------------------
# Pure-NumPy border-profile centering estimation
# ---------------------------------------------------------------------------


def _estimate_side_border_px(strip_rgb: np.ndarray, min_px: int, max_px: int) -> int | None:
    """Estimate border thickness in pixels from a strip oriented with axis 0 = inward distance."""
    depth, span = strip_rgb.shape[:2]
    if depth <= max_px + 2 or span < 8:
        return None
    f = strip_rgb.astype(np.float32)
    gray = 0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]

    # Reference border color sampled just inside outer edge (avoiding 1-2px edge wear)
    ref_lo = max(1, min(min_px // 2, 4))
    ref_hi = max(ref_lo + 2, min(min_px + 2, max_px // 2))
    bg_rgb = np.median(f[ref_lo:ref_hi, :, :], axis=(0, 1))

    # Color distance from border color along inward axis (median across orthogonal span)
    color_dist = np.median(np.abs(f[: max_px + 3] - bg_rgb[None, None, :]).mean(axis=2), axis=1)

    # Orthogonal texture (std across span)
    row_std = np.std(gray[: max_px + 3], axis=1)
    base_std = float(np.median(row_std[ref_lo:ref_hi]))

    # Inward gradient magnitude (mean across span)
    grad = np.zeros(max_px + 3, dtype=np.float32)
    grad[1:-1] = np.mean(np.abs(gray[2 : max_px + 3] - gray[: max_px + 1]), axis=1) * 0.5
    # Light 3-tap smoothing
    grad_sm = grad.copy()
    grad_sm[1:-1] = 0.25 * grad[:-2] + 0.5 * grad[1:-1] + 0.25 * grad[2:]

    search_grad = grad_sm[min_px : max_px + 1]
    if search_grad.size == 0:
        return None
    max_g = float(search_grad.max())

    # Scan inward for the first real border-to-artwork boundary
    grad_thresh = max(7.0, 0.35 * max_g)
    for d in range(min_px, max_px):
        is_local_peak = grad_sm[d] >= grad_sm[d - 1] and grad_sm[d] >= grad_sm[d + 1]
        if is_local_peak and grad_sm[d] >= grad_thresh:
            # Confirm color or texture shifts past this line (not an isolated border speck)
            ahead_d = float(color_dist[d + 1 : min(d + 6, len(color_dist))].mean())
            ahead_s = float(row_std[d + 1 : min(d + 6, len(row_std))].mean())
            if ahead_d > 10.0 or (ahead_s - base_std) > 6.0 or grad_sm[d] >= max(16.0, 0.65 * max_g):
                return d
        if color_dist[d] > 22.0 and color_dist[min(d + 1, max_px)] > 22.0 and color_dist[min(d + 2, max_px)] > 22.0:
            return d

    if max_g >= 6.0:
        return int(min_px + int(np.argmax(search_grad)))
    return None


def estimate_centering(card_img: Image.Image | np.ndarray) -> tuple[str, str]:
    """Estimate left/right and top/bottom centering ratios (e.g., ``'58/42'``) via border profiles."""
    if isinstance(card_img, Image.Image):
        rgb = np.asarray(card_img.convert("RGB"), dtype=np.uint8)
    else:
        rgb = card_img
    h, w = rgb.shape[:2]
    if h < 40 or w < 40:
        return "50/50", "50/50"

    # Middle 60% orthogonal spans avoid corner wear & perpendicular borders
    y0, y1 = int(round(h * 0.20)), int(round(h * 0.80))
    x0, x1 = int(round(w * 0.20)), int(round(w * 0.80))

    min_x, max_x = max(3, int(round(w * 0.015))), max(8, int(round(w * 0.22)))
    min_y, max_y = max(3, int(round(h * 0.015))), max(8, int(round(h * 0.22)))

    left_strip = np.transpose(rgb[y0:y1, : max_x + 4, :], (1, 0, 2))
    right_strip = np.transpose(rgb[y0:y1, w - (max_x + 4) :, :][:, ::-1, :], (1, 0, 2))
    top_strip = rgb[: max_y + 4, x0:x1, :]
    bot_strip = rgb[h - (max_y + 4) :, x0:x1, :][::-1, :, :]

    bl = _estimate_side_border_px(left_strip, min_x, max_x)
    br = _estimate_side_border_px(right_strip, min_x, max_x)
    bt = _estimate_side_border_px(top_strip, min_y, max_y)
    bb = _estimate_side_border_px(bot_strip, min_y, max_y)

    def _fmt(a: int | None, b: int | None) -> str:
        if a is None or b is None or (a + b) <= 0:
            return "50/50"
        p1 = int(round(100.0 * a / float(a + b)))
        p1 = max(10, min(90, p1))
        return f"{p1}/{100 - p1}"

    return _fmt(bl, br), _fmt(bt, bb)


# ---------------------------------------------------------------------------
# Quantitative defect metrics
# ---------------------------------------------------------------------------


def compute_cv_metrics(
    ref_norm: np.ndarray,
    tgt_norm: np.ndarray,
    valid_mask: np.ndarray,
    align_info: dict[str, float],
    ref_centering: tuple[str, str],
    tgt_centering: tuple[str, str],
) -> tuple[dict[str, Any], np.ndarray]:
    """Compute per-corner, per-edge, interior surface/crease, and centering CV metrics.

    Returns ``(cv_metrics_dict, defect_map_float32_01)``.
    """
    h, w = ref_norm.shape[:2]

    ref_luma = rgb_to_luma(ref_norm)
    tgt_luma = rgb_to_luma(tgt_norm)

    # Pixelwise color L1 difference and local structural similarity
    rgb_l1 = np.mean(np.abs(tgt_norm - ref_norm), axis=2).astype(np.float32)
    ssim_map = compute_ssim_map(ref_luma, tgt_luma, radius=4)
    ssim_drop = (1.0 - ssim_map).astype(np.float32)

    # Sobel gradients on normalized luminance
    gx_r, gy_r, mag_r = sobel_gradients(ref_luma)
    gx_t, gy_t, mag_t = sobel_gradients(tgt_luma)

    # Normalized gradient magnitude maps in [0, 1] for gradient-SSIM
    g_scale = max(float(np.percentile(mag_r, 99.0)), 0.25)
    mag_r_n = np.clip(mag_r / g_scale, 0.0, 1.0)
    mag_t_n = np.clip(mag_t / g_scale, 0.0, 1.0)
    grad_ssim_map = compute_ssim_map(mag_r_n, mag_t_n, radius=3)

    # Vector gradient difference magnitude (normalized to [0, 1])
    grad_diff_raw = np.clip(np.hypot(gx_t - gx_r, gy_t - gy_r) / 4.0, 0.0, 1.0).astype(np.float32)
    grad_diff_clean = box_blur_2d(grad_diff_raw, radius=1)

    # Unified defect intensity map in [0, 1] (used for both surface metrics and heatmap visualization)
    defect_map = np.clip(
        0.45 * rgb_l1 + 0.35 * ssim_drop + 0.50 * grad_diff_clean,
        0.0,
        1.0,
    ).astype(np.float32)
    # Zero out invalid warped border pixels so shift gaps never look like defects
    defect_map = np.where(valid_mask, defect_map, 0.0).astype(np.float32)

    # --- 1. Corner metrics (20% corner patches) ---
    ch = max(8, int(round(h * 0.20)))
    cw = max(8, int(round(w * 0.20)))
    th = max(4, int(round(h * 0.08)))
    tw = max(4, int(round(w * 0.08)))

    corner_boxes = {
        "tl": ((0, ch, 0, cw), (0, th, 0, tw)),
        "tr": ((0, ch, w - cw, w), (0, th, w - tw, w)),
        "bl": ((h - ch, h, 0, cw), (h - th, h, 0, tw)),
        "br": ((h - ch, h, w - cw, w), (h - th, h, w - tw, w)),
    }

    corner_scores: dict[str, float] = {}
    for name, ((py0, py1, px0, px1), (ty0, ty1, tx0, tx1)) in corner_boxes.items():
        vm_p = valid_mask[py0:py1, px0:px1]
        vm_t = valid_mask[ty0:ty1, tx0:tx1]
        p_l1 = float(rgb_l1[py0:py1, px0:px1][vm_p].mean()) if vm_p.any() else 0.0
        p_gdrop = float((1.0 - grad_ssim_map[py0:py1, px0:px1])[vm_p].mean()) if vm_p.any() else 0.0

        if vm_t.any():
            tip_vals = rgb_l1[ty0:ty1, tx0:tx1][vm_t]
            t_l1 = float(tip_vals.mean())
            t_p90 = float(np.percentile(tip_vals, 90.0))
            t_gdrop = float((1.0 - grad_ssim_map[ty0:ty1, tx0:tx1])[vm_t].mean())
        else:
            t_l1 = t_p90 = t_gdrop = 0.0

        # Weighted combination emphasizing corner-tip rounding/blunting + gradient-SSIM drop
        gdrop = 0.35 * p_gdrop + 0.65 * t_gdrop
        raw_wear = (
            0.40 * max(0.0, gdrop - 0.02)
            + 1.40 * max(0.0, p_l1 - 0.01)
            + 1.80 * max(0.0, t_l1 - 0.01)
            + 0.45 * max(0.0, t_p90 - 0.04)
        )
        corner_scores[name] = round(float(np.clip(raw_wear, 0.0, 1.0)), 4)

    corner_scores["mean_wear"] = round(
        float(np.mean([corner_scores["tl"], corner_scores["tr"], corner_scores["bl"], corner_scores["br"]])),
        4,
    )

    # --- 2. Edge metrics (8% border strips excluding 8% corner boxes) ---
    eh = max(4, int(round(h * 0.08)))
    ew = max(4, int(round(w * 0.08)))
    edge_slices = {
        "top": (slice(0, eh), slice(ew, w - ew)),
        "bottom": (slice(h - eh, h), slice(ew, w - ew)),
        "left": (slice(eh, h - eh), slice(0, ew)),
        "right": (slice(eh, h - eh), slice(w - ew, w)),
    }

    edge_scores: dict[str, float] = {}
    for name, (ys, xs) in edge_slices.items():
        vm = valid_mask[ys, xs]
        if vm.any():
            vals = rgb_l1[ys, xs][vm]
            s_l1 = float(vals.mean())
            s_p99 = float(np.percentile(vals, 99.0))
            chip_frac = float((vals > 0.14).mean())
            s_drop = float(ssim_drop[ys, xs][vm].mean())
        else:
            s_l1 = s_p99 = chip_frac = s_drop = 0.0

        raw_edge = (
            1.50 * max(0.0, s_l1 - 0.01)
            + 0.45 * max(0.0, s_p99 - 0.06)
            + 1.50 * chip_frac
            + 0.30 * max(0.0, s_drop - 0.02)
        )
        edge_scores[name] = round(float(np.clip(raw_edge, 0.0, 1.0)), 4)

    edge_scores["mean_wear"] = round(
        float(np.mean([edge_scores["top"], edge_scores["bottom"], edge_scores["left"], edge_scores["right"]])),
        4,
    )

    # --- 3. Interior surface & crease metrics (inner 84% box) ---
    iy0, iy1 = eh, h - eh
    ix0, ix1 = ew, w - ew
    int_mask = np.zeros((h, w), dtype=bool)
    int_mask[iy0:iy1, ix0:ix1] = True
    int_mask = int_mask & valid_mask

    if int_mask.any():
        interior_ssim = float(np.clip(ssim_map[int_mask].mean(), 0.0, 1.0))
        # Denoise 1px jitter then expand coherent linear ridges so narrow creases hit 99.5th pct
        crease_field = max_filter_2d(grad_diff_clean, radius=2)
        crease_peak = float(np.clip(np.percentile(crease_field[int_mask], 99.5), 0.0, 1.0))
        defect_area_pct = float(100.0 * (defect_map[int_mask] > DEFECT_THRESHOLD).mean())
    else:
        interior_ssim = 0.0
        crease_peak = 0.0
        defect_area_pct = 0.0

    # Worst interior quadrant (tl | tr | bl | br)
    my, mx = h // 2, w // 2
    quad_slices = {
        "tl": (slice(iy0, my), slice(ix0, mx)),
        "tr": (slice(iy0, my), slice(mx, ix1)),
        "bl": (slice(my, iy1), slice(ix0, mx)),
        "br": (slice(my, iy1), slice(mx, ix1)),
    }
    quad_scores: dict[str, float] = {}
    for qname, (ys, xs) in quad_slices.items():
        qvm = valid_mask[ys, xs]
        if qvm.any():
            qd = defect_map[ys, xs][qvm]
            quad_scores[qname] = float(np.mean(np.square(np.maximum(qd - 0.04, 0.0))))
        else:
            quad_scores[qname] = 0.0
    worst_quadrant = max(quad_scores.keys(), key=lambda k: quad_scores[k])

    metrics: dict[str, Any] = {
        "alignment_corr": align_info["alignment_corr"],
        "shift_dx": align_info["shift_dx"],
        "shift_dy": align_info["shift_dy"],
        "scale": align_info["scale"],
        "corners": corner_scores,
        "edges": edge_scores,
        "surface": {
            "interior_ssim": round(interior_ssim, 4),
            "crease_peak": round(crease_peak, 4),
            "defect_area_pct": round(defect_area_pct, 3),
            "worst_quadrant": worst_quadrant,
        },
        "centering": {
            "target_lr": tgt_centering[0],
            "target_tb": tgt_centering[1],
            "ref_lr": ref_centering[0],
            "ref_tb": ref_centering[1],
        },
    }
    return metrics, defect_map


# ---------------------------------------------------------------------------
# Visual artifact rendering (pure NumPy + PIL)
# ---------------------------------------------------------------------------


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _defect_colormap_overlay(base_rgb_u8: np.ndarray, defect_map: np.ndarray) -> Image.Image:
    """Render an inferno-inspired defect heatmap blended over a dimmed target card."""
    # Piecewise-linear hot/inferno colormap: dark blue -> purple -> orange -> yellow -> white
    t = np.clip((defect_map - 0.04) / 0.45, 0.0, 1.0).astype(np.float32)
    knots = np.array([0.0, 0.25, 0.55, 0.80, 1.0], dtype=np.float32)
    r_k = np.array([25.0, 145.0, 235.0, 255.0, 255.0], dtype=np.float32)
    g_k = np.array([20.0, 30.0, 105.0, 215.0, 255.0], dtype=np.float32)
    b_k = np.array([70.0, 130.0, 25.0, 45.0, 220.0], dtype=np.float32)

    heat = np.empty((*t.shape, 3), dtype=np.float32)
    heat[..., 0] = np.interp(t, knots, r_k)
    heat[..., 1] = np.interp(t, knots, g_k)
    heat[..., 2] = np.interp(t, knots, b_k)

    # Dim grayscale base so bright defect regions pop immediately
    luma = rgb_to_luma(base_rgb_u8) * 0.72
    base = np.stack([luma, luma, luma], axis=-1)

    alpha = np.clip(t * 0.90, 0.0, 0.88)[..., None]
    blended = base * (1.0 - alpha) + heat * alpha
    return Image.fromarray(np.clip(np.rint(blended), 0, 255).astype(np.uint8))


def _wear_color(score: float) -> tuple[int, int, int]:
    if score < 0.12:
        return (110, 220, 130)
    if score < 0.30:
        return (245, 195, 70)
    return (245, 95, 95)


def _truncate_text_to_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    ellipsis: str = "...",
) -> str:
    """Truncate ``text`` with ``ellipsis`` so its rendered right edge fits within ``max_width``."""
    if max_width <= 0 or not text:
        return ""
    if math.ceil(draw.textbbox((0, 0), text, font=font)[2]) <= max_width:
        return text
    if math.ceil(draw.textbbox((0, 0), ellipsis, font=font)[2]) > max_width:
        return ""

    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        cand = text[:mid].rstrip() + ellipsis
        if math.ceil(draw.textbbox((0, 0), cand, font=font)[2]) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    while lo > 0 and math.ceil(draw.textbbox((0, 0), text[:lo].rstrip() + ellipsis, font=font)[2]) > max_width:
        lo -= 1
    return text[:lo].rstrip() + ellipsis


def _fit_middle_segment_to_width(
    draw: ImageDraw.ImageDraw,
    prefix: str,
    middle: str,
    suffix: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    ellipsis: str = "...",
) -> str:
    """Fit ``prefix + middle + suffix`` within ``max_width``, truncating ``middle`` first."""
    full = f"{prefix}{middle}{suffix}"
    if max_width <= 0:
        return ""
    if math.ceil(draw.textbbox((0, 0), full, font=font)[2]) <= max_width:
        return full

    if middle and math.ceil(draw.textbbox((0, 0), f"{prefix}{ellipsis}{suffix}", font=font)[2]) <= max_width:
        lo, hi = 0, len(middle)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            cand = f"{prefix}{middle[:mid].rstrip()}{ellipsis}{suffix}"
            if math.ceil(draw.textbbox((0, 0), cand, font=font)[2]) <= max_width:
                lo = mid
            else:
                hi = mid - 1
        while (
            lo > 0
            and math.ceil(draw.textbbox((0, 0), f"{prefix}{middle[:lo].rstrip()}{ellipsis}{suffix}", font=font)[2])
            > max_width
        ):
            lo -= 1
        if lo > 0 and middle[:lo].rstrip():
            return f"{prefix}{middle[:lo].rstrip()}{ellipsis}{suffix}"

    return _truncate_text_to_width(draw, full, font, max_width, ellipsis=ellipsis)


def render_comparison_sheet(
    ref_u8: np.ndarray,
    tgt_u8: np.ndarray,
    defect_map: np.ndarray,
    pair: dict[str, Any],
    alignment_ok: bool,
    metrics: dict[str, Any],
) -> Image.Image:
    """Create a 3-panel comparison sheet: Ref | Target Aligned | Defect Heatmap with grade/score header."""
    panel_h, panel_w = ref_u8.shape[:2]
    pad = 16
    header_h = 78
    sub_h = 28

    total_w = 3 * panel_w + 4 * pad
    total_h = header_h + sub_h + panel_h + 2 * pad
    canvas = Image.new("RGB", (total_w, total_h), (22, 24, 30))
    draw = ImageDraw.Draw(canvas)

    f_title = _load_font(18)
    f_meta = _load_font(14)
    f_sub = _load_font(14)

    ref_info = pair.get("ref") or {}
    tgt_info = pair.get("target") or {}
    ref_grade = ref_info.get("grade", "?")
    tgt_grade = tgt_info.get("grade", "?")
    delta = pair.get("grade_delta", "?")
    pair_id_txt = str(pair.get("pair_id", ""))
    title_txt = str(ref_info.get("title") or pair.get("card_key") or pair_id_txt or "")

    align_tag = "ALIGN OK" if alignment_ok else "ALIGN FAIL"
    align_col = (100, 225, 130) if alignment_ok else (245, 90, 90)
    badge_txt = f"{align_tag}  corr={metrics['alignment_corr']:.3f}"
    badge_bbox = draw.textbbox((0, 0), badge_txt, font=f_title)
    badge_x = max(pad, total_w - pad - math.ceil(badge_bbox[2]))
    badge_left = min(badge_x, badge_x + math.floor(badge_bbox[0]))
    max_title_w = max(0, badge_left - 24 - pad)

    line1 = _fit_middle_segment_to_width(
        draw,
        prefix=f"{pair_id_txt}  |  ",
        middle=title_txt,
        suffix=f"  |  REF PSA {ref_grade} vs TARGET PSA {tgt_grade} (d={delta})",
        font=f_title,
        max_width=max_title_w,
    )
    draw.text((pad, 12), line1, fill=(240, 242, 248), font=f_title)
    draw.text((badge_x, 12), badge_txt, fill=align_col, font=f_title)

    c = metrics["corners"]
    e = metrics["edges"]
    s = metrics["surface"]
    ctr = metrics["centering"]
    line2 = _truncate_text_to_width(
        draw,
        (
            f"Corners: {c['mean_wear']:.2f} (TL:{c['tl']:.2f} TR:{c['tr']:.2f} BL:{c['bl']:.2f} BR:{c['br']:.2f})  |  "
            f"Edges: {e['mean_wear']:.2f} (T:{e['top']:.2f} B:{e['bottom']:.2f} "
            f"L:{e['left']:.2f} R:{e['right']:.2f})  |  "
            f"SSIM: {s['interior_ssim']:.3f}  Crease: {s['crease_peak']:.2f}  "
            f"Defect: {s['defect_area_pct']:.1f}% ({s['worst_quadrant'].upper()})  |  "
            f"Ctr T:{ctr['target_lr']}/{ctr['target_tb']} R:{ctr['ref_lr']}/{ctr['ref_tb']}"
        ),
        f_meta,
        total_w - 2 * pad,
    )
    draw.text((pad, 44), line2, fill=(195, 202, 216), font=f_meta)

    heat_im = _defect_colormap_overlay(tgt_u8, defect_map)
    panels = [
        (f"REF  (PSA {ref_grade})", Image.fromarray(ref_u8)),
        (
            f"TARGET ALIGNED  (PSA {tgt_grade}, dx={metrics['shift_dx']:+.1f}, dy={metrics['shift_dy']:+.1f})",
            Image.fromarray(tgt_u8),
        ),
        (f"DEFECT DIFF HEATMAP  (worst: {s['worst_quadrant'].upper()})", heat_im),
    ]

    y_sub = header_h
    y_img = header_h + sub_h
    for idx, (label, pim) in enumerate(panels):
        x = pad + idx * (panel_w + pad)
        draw.text(
            (x, y_sub + 4), _truncate_text_to_width(draw, label, f_sub, panel_w), fill=(220, 224, 232), font=f_sub
        )
        canvas.paste(pim, (x, y_img))
        draw.rectangle([x - 1, y_img - 1, x + panel_w, y_img + panel_h], outline=(64, 68, 82), width=1)

    return canvas


def render_corners_sheet(
    ref_u8: np.ndarray,
    tgt_u8: np.ndarray,
    pair: dict[str, Any],
    metrics: dict[str, Any],
    loupe_size: int = 256,
) -> Image.Image:
    """Create a 4-corner magnified loupe comparison grid (TL/TR/BL/BR Ref vs Target side-by-side)."""
    h, w = ref_u8.shape[:2]
    ch = max(8, int(round(h * 0.20)))
    cw = max(8, int(round(w * 0.20)))
    # Use a square crop of min(ch, cw) or full 20% box resized to loupe_size
    side = max(8, min(ch, cw))

    boxes = {
        "tl": (0, 0, side, side),
        "tr": (w - side, 0, w, side),
        "bl": (0, h - side, side, h),
        "br": (w - side, h - side, w, h),
    }

    ref_im = Image.fromarray(ref_u8)
    tgt_im = Image.fromarray(tgt_u8)

    pad = 16
    inner_gap = 8
    header_h = 46
    cell_hdr_h = 26
    cell_w = 2 * loupe_size + inner_gap
    cell_h = cell_hdr_h + loupe_size

    total_w = 2 * cell_w + 3 * pad
    total_h = header_h + 2 * cell_h + 3 * pad
    canvas = Image.new("RGB", (total_w, total_h), (22, 24, 30))
    draw = ImageDraw.Draw(canvas)

    f_title = _load_font(16)
    f_lbl = _load_font(14)

    ref_grade = (pair.get("ref") or {}).get("grade", "?")
    tgt_grade = (pair.get("target") or {}).get("grade", "?")
    c_scores = metrics["corners"]
    corners_hdr = _fit_middle_segment_to_width(
        draw,
        prefix="4-Corner Loupes  |  ",
        middle=str(pair.get("pair_id", "")),
        suffix=(
            f"  |  REF PSA {ref_grade} (left) vs TARGET PSA {tgt_grade} (right)  |  "
            f"Mean wear: {c_scores['mean_wear']:.2f}"
        ),
        font=f_title,
        max_width=total_w - 2 * pad,
    )
    draw.text(
        (pad, 14),
        corners_hdr,
        fill=(238, 240, 246),
        font=f_title,
    )

    grid_pos = {
        "tl": (0, 0),
        "tr": (0, 1),
        "bl": (1, 0),
        "br": (1, 1),
    }
    for key, (row, col) in grid_pos.items():
        x0 = pad + col * (cell_w + pad)
        y0 = header_h + pad + row * (cell_h + pad)
        score = float(c_scores[key])

        draw.text(
            (x0, y0 + 4),
            f"{key.upper()}  wear={score:.2f}   [REF | TARGET]",
            fill=_wear_color(score),
            font=f_lbl,
        )

        box = boxes[key]
        r_loupe = ref_im.crop(box).resize((loupe_size, loupe_size), Image.Resampling.LANCZOS)
        t_loupe = tgt_im.crop(box).resize((loupe_size, loupe_size), Image.Resampling.LANCZOS)

        y_img = y0 + cell_hdr_h
        canvas.paste(r_loupe, (x0, y_img))
        canvas.paste(t_loupe, (x0 + loupe_size + inner_gap, y_img))
        draw.rectangle([x0 - 1, y_img - 1, x0 + loupe_size, y_img + loupe_size], outline=(70, 76, 92), width=1)
        draw.rectangle(
            [
                x0 + loupe_size + inner_gap - 1,
                y_img - 1,
                x0 + 2 * loupe_size + inner_gap,
                y_img + loupe_size,
            ],
            outline=_wear_color(score),
            width=2,
        )

    return canvas


# ---------------------------------------------------------------------------
# Pair processing pipeline
# ---------------------------------------------------------------------------


def _resolve_image_path(path_str: str, base_dir: Path | None) -> Path:
    p = Path(path_str)
    if p.is_absolute() or p.is_file() or base_dir is None:
        return p
    cand = base_dir / p
    return cand if cand.is_file() else p


def _safe_pair_dirname(pair_id: str) -> str:
    cleaned = SAFE_ID_RE.sub("_", str(pair_id).strip()).strip("._")
    return cleaned or "pair"


def process_pair(
    pair: dict[str, Any],
    out_dir: Path,
    *,
    min_corr: float = 0.35,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Run full CV alignment, normalization, metric computation, and artifact rendering for one pair."""
    pair_id = str(pair["pair_id"])
    ref_meta = pair["ref"]
    tgt_meta = pair["target"]

    ref_front_path = _resolve_image_path(str(ref_meta["front_path"]), base_dir)
    tgt_front_path = _resolve_image_path(str(tgt_meta["front_path"]), base_dir)

    with Image.open(ref_front_path) as im:
        im.load()
        ref_crop, _ = crop_card_image(
            im,
            already_cropped=bool(ref_meta.get("already_cropped", False)),
            is_back=False,
        )

    with Image.open(tgt_front_path) as im:
        im.load()
        tgt_crop, _ = crop_card_image(
            im,
            already_cropped=bool(tgt_meta.get("already_cropped", False)),
            is_back=False,
        )

    # Estimate each card's physical centering before alignment warps target onto ref
    ref_centering = estimate_centering(ref_crop)
    tgt_centering = estimate_centering(tgt_crop)

    # Align target onto reference canvas
    ref_u8, tgt_u8, valid_mask, align_info = align_target_to_ref(ref_crop, tgt_crop)
    alignment_ok = bool(align_info["alignment_corr"] >= min_corr)

    # Normalize scanner illumination & exposure on the matching interior overlap
    ref_norm, tgt_norm = normalize_pair_illumination(ref_u8, tgt_u8, valid_mask)

    # Quantitative CV metrics + unified defect heatmap
    cv_metrics, defect_map = compute_cv_metrics(
        ref_norm,
        tgt_norm,
        valid_mask,
        align_info,
        ref_centering,
        tgt_centering,
    )

    # Save visual artifacts
    pair_dir = out_dir / "pairs" / _safe_pair_dirname(pair_id)
    pair_dir.mkdir(parents=True, exist_ok=True)

    ref_aligned_path = pair_dir / "ref_aligned.jpg"
    tgt_aligned_path = pair_dir / "target_aligned.jpg"
    sheet_png_path = pair_dir / "comparison_sheet.png"
    corners_png_path = pair_dir / "corners_sheet.png"

    Image.fromarray(ref_u8).save(ref_aligned_path, format="JPEG", quality=92)
    Image.fromarray(tgt_u8).save(tgt_aligned_path, format="JPEG", quality=92)

    sheet_im = render_comparison_sheet(ref_u8, tgt_u8, defect_map, pair, alignment_ok, cv_metrics)
    sheet_im.save(sheet_png_path, format="PNG")

    corners_im = render_corners_sheet(ref_u8, tgt_u8, pair, cv_metrics)
    corners_im.save(corners_png_path, format="PNG")

    record: dict[str, Any] = {
        "pair_id": pair_id,
        "card_key": pair.get("card_key"),
        "split": pair.get("split"),
        "pair_type": pair.get("pair_type"),
        "grade_delta": pair.get("grade_delta"),
        "ref": ref_meta,
        "target": tgt_meta,
        "alignment_ok": alignment_ok,
        "cv_metrics": cv_metrics,
        "artifacts": {
            "ref_aligned": str(ref_aligned_path),
            "target_aligned": str(tgt_aligned_path),
            "sheet_png": str(sheet_png_path),
            "corners_png": str(corners_png_path),
        },
    }
    return record


def run_batch(
    pairs_path: Path,
    out_dir: Path,
    *,
    workers: int = 4,
    max_pairs: int = 0,
    min_corr: float = 0.35,
    skip_existing: bool = True,
) -> dict[str, int]:
    """Process a ``comparison_pairs.jsonl`` file into ``cv_diffs.jsonl`` and visual artifacts."""
    out_dir.mkdir(parents=True, exist_ok=True)
    diffs_path = out_dir / "cv_diffs.jsonl"

    done_ids: set[str] = set()
    if skip_existing and diffs_path.is_file():
        with diffs_path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    if "pair_id" in row:
                        done_ids.add(str(row["pair_id"]))
                except json.JSONDecodeError:
                    continue
    elif not skip_existing and diffs_path.is_file():
        diffs_path.unlink()

    all_pairs: list[dict[str, Any]] = []
    with pairs_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            all_pairs.append(json.loads(line))
            if max_pairs > 0 and len(all_pairs) >= max_pairs:
                break

    todo = [p for p in all_pairs if str(p.get("pair_id", "")) not in done_ids]
    stats = {
        "total_input": len(all_pairs),
        "skipped_existing": len(all_pairs) - len(todo),
        "processed": 0,
        "alignment_ok": 0,
        "alignment_failed": 0,
        "errors": 0,
    }

    if not todo:
        return stats

    base_dir = pairs_path.parent
    write_lock = threading.Lock()
    t0 = time.time()

    def _worker(pair: dict[str, Any]) -> None:
        try:
            rec = process_pair(pair, out_dir, min_corr=min_corr, base_dir=base_dir)
        except Exception as exc:
            with write_lock:
                stats["errors"] += 1
                print(f"[ERROR] pair_id={pair.get('pair_id')}: {exc}", flush=True)
            return

        with write_lock:
            with diffs_path.open("a", encoding="utf-8") as out_f:
                out_f.write(json.dumps(rec) + "\n")
                out_f.flush()
            stats["processed"] += 1
            if rec["alignment_ok"]:
                stats["alignment_ok"] += 1
            else:
                stats["alignment_failed"] += 1
            if stats["processed"] % 50 == 0:
                elapsed = max(time.time() - t0, 1e-3)
                rate = stats["processed"] / elapsed
                print(
                    f"[{stats['processed']}/{len(todo)} | {rate:.2f} pairs/s] "
                    f"ok={stats['alignment_ok']} fail={stats['alignment_failed']} err={stats['errors']}",
                    flush=True,
                )

    max_workers = max(1, int(workers))
    if max_workers == 1:
        for p in todo:
            _worker(p)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            list(ex.map(_worker, todo))

    return stats


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pure NumPy + PIL CV alignment & defect-diff engine for PSA comparison pairs."
    )
    parser.add_argument("--pairs", type=Path, required=True, help="Path to comparison_pairs.jsonl")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for cv_diffs.jsonl & visuals")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent worker threads (default: 4)")
    parser.add_argument("--max-pairs", type=int, default=0, help="Max pairs to process (0 = all)")
    parser.add_argument("--min-corr", type=float, default=0.35, help="Min interior gradient NCC for alignment_ok")
    parser.add_argument(
        "--skip-existing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Skip pair_ids already written to cv_diffs.jsonl (default: True)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    t0 = time.time()
    stats = run_batch(
        args.pairs,
        args.out_dir,
        workers=args.workers,
        max_pairs=args.max_pairs,
        min_corr=args.min_corr,
        skip_existing=args.skip_existing,
    )
    elapsed = time.time() - t0
    print(f"Done in {elapsed:.2f}s | {json.dumps(stats)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
