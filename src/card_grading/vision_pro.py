"""Advanced computer-vision inspection: universal set-agnostic centring, surface anomaly detection,
defect heatmaps, and photometric raking-light multi-angle surface sweep fusion.

Three core capabilities:

1. **Universal Set-Agnostic Centring** (``measure_universal_centering``):
   Handles patterned, woodgrain, metallic/chrome, gradient, curved/foil, and unevenly lit borders
   where plain-colour border detectors fail. Supports both reference-aligned homography projection
   (Strategy A) and standalone multi-cue gradient + LAB region-contrast frame detection (Strategy B).

2. **Surface Anomaly Detection & Defect Heatmaps** (``detect_surface_anomalies``, ``render_defect_heatmap``):
   Pinpoints creases/folds, stains/wax/print spots, scratches, paper loss, and edge chipping in
   either reference-comparison mode (ORB+RANSAC + local LAB illumination normalization + multi-scale
   patch L1/SSIM residuals) or standalone single-card CV mode, producing PSA-calibrated surface
   scores, grade caps, normalized defect bounding boxes, and translucent visual heatmap JPEGs.

3. **Photometric / Raking-Light Multi-Angle Surface Sweep Fusion** (``analyze_raking_light_sweep``):
   Rectifies and aligns 2–8 angle-bracketed photos of a card tilted under raking light, computes a
   specular highlight variance map and gloss uniformity score to reveal hairline scratches, dimples,
   creases, and scuffed patches, and renders a high-contrast photometric relief JPEG.
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image

from card_grading import scans
from card_grading.centering import Centering

# Working resolution caps (keeps 600 DPI scans fast while preserving ~1px precision)
CENTERING_WORK_MAX_DIM = 900
SURFACE_WORK_MAX_DIM = 840
SWEEP_WORK_MAX_DIM = 840
HEATMAP_OUT_MAX_DIM = 1200

# Universal centring search bounds as fraction of card width / height
MIN_BORDER_FRACTION = 0.018
PREFERRED_MIN_BORDER_FRACTION = 0.03
MAX_BORDER_FRACTION = 0.275
PREFERRED_MAX_BORDER_FRACTION = 0.26
MAX_SURROUND_FRACTION = 0.065

# Surface calibration bounds
MIN_GRADE_CAP = 4
MAX_GRADE_CAP = 10

__all__ = [
    "UniversalCenteringResult",
    "SurfaceAnalysis",
    "RakingLightResult",
    "measure_universal_centering",
    "detect_surface_anomalies",
    "render_defect_heatmap",
    "analyze_raking_light_sweep",
]


@dataclass(frozen=True)
class UniversalCenteringResult:
    """Result of universal set-agnostic centring measurement."""

    centering: Centering
    method: str
    confidence: float
    width: int
    height: int
    inner_box: tuple[int, int, int, int]

    def to_inspect_dict(self) -> dict[str, Any]:
        """Serialize to the ``/api/card/<id>/inspect`` JSON response schema."""
        left_ratio = round(Centering._shares(self.centering.left, self.centering.right)[0], 1)
        top_ratio = round(Centering._shares(*self.centering._ends())[0], 1)
        return {
            "measured": True,
            "width": int(self.width),
            "height": int(self.height),
            "left": int(self.centering.left),
            "right": int(self.centering.right),
            "top": int(self.centering.top),
            "bottom": int(self.centering.bottom),
            "left_ratio": float(left_ratio),
            "top_ratio": float(top_ratio),
            "method": self.method,
            "confidence": round(float(self.confidence), 3),
        }


@dataclass
class SurfaceAnalysis:
    """PSA-calibrated surface inspection result with normalized defect bounding boxes."""

    surface_score: float
    surface_grade_cap: int
    crease_score: float
    stain_score: float
    edge_chip_score: float
    mode: str
    defects: list[dict[str, Any]]
    summary: str
    heatmap: np.ndarray | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary excluding raw numpy arrays."""
        return {
            "surface_score": round(float(self.surface_score), 2),
            "surface_grade_cap": int(self.surface_grade_cap),
            "crease_score": round(float(self.crease_score), 3),
            "stain_score": round(float(self.stain_score), 3),
            "edge_chip_score": round(float(self.edge_chip_score), 3),
            "mode": self.mode,
            "defects": [
                {
                    "type": str(d["type"]),
                    "severity": str(d["severity"]),
                    "confidence": round(float(d["confidence"]), 3),
                    "bbox": [round(float(v), 4) for v in d["bbox"]],
                    "summary": str(d["summary"]),
                }
                for d in self.defects
            ],
            "summary": self.summary,
        }


class RakingLightResult(dict):
    """Dict result of ``analyze_raking_light_sweep`` with ``to_public_dict()`` helper."""

    def to_public_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable copy omitting raw ``relief_jpeg`` bytes."""
        return {key: value for key, value in self.items() if key != "relief_jpeg"}


# ---------------------------------------------------------------------------
# Shared image & geometry utilities
# ---------------------------------------------------------------------------


def _to_rgb_uint8(image: Image.Image) -> np.ndarray:
    """Convert any PIL image cleanly to contiguous uint8 RGB numpy array."""
    return np.ascontiguousarray(np.asarray(image.convert("RGB"), dtype=np.uint8))


def _resize_max_dim(rgb: np.ndarray, max_dim: int) -> tuple[np.ndarray, float]:
    """Resize ``rgb`` so its longest dimension is at most ``max_dim``. Returns ``(resized, scale)``."""
    h, w = rgb.shape[:2]
    longest = max(h, w)
    if longest <= max_dim:
        return rgb, 1.0
    scale = max_dim / float(longest)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resized = cv2.resize(rgb, (new_w, new_h), interpolation=cv2.INTER_AREA)
    return resized, scale


def _norm_bbox(x: float, y: float, w: float, h: float, width: int, height: int) -> list[float]:
    """Clamp and normalize a pixel bbox ``(x, y, w, h)`` to ``[0.0, 1.0]``."""
    nx = max(0.0, min(0.995, float(x) / max(1, width)))
    ny = max(0.0, min(0.995, float(y) / max(1, height)))
    nw = max(0.004, min(1.0 - nx, float(w) / max(1, width)))
    nh = max(0.004, min(1.0 - ny, float(h) / max(1, height)))
    return [round(nx, 4), round(ny, 4), round(nw, 4), round(nh, 4)]


def _quadrant_label(cx: float, cy: float) -> str:
    """Human-readable location label from normalized centre coordinates."""
    vert = "upper" if cy < 0.36 else ("lower" if cy > 0.64 else "mid")
    horiz = "left" if cx < 0.36 else ("right" if cx > 0.64 else "center")
    if vert == "mid" and horiz == "center":
        return "center"
    return f"{vert}-{horiz}"


def _severity_label(score: float) -> str:
    """Map a normalized defect intensity ``0..1`` to a severity label."""
    if score >= 0.72:
        return "high"
    if score >= 0.42:
        return "moderate"
    return "low"


def _detect_card_bounds(rgb: np.ndarray) -> tuple[int, int, int, int]:
    """Isolate the physical outer rectangle ``(x0, y0, x1, y1)`` of a card image.

    Handles both tightly cropped card scans (returns ``(0, 0, w, h)``) and scans or photos that
    carry a thin dark warp fill, scanner shadow, or light scanner backing strip (up to ~6.5% per
    edge), without clipping into dark/black or textured card borders.
    """
    h, w = rgb.shape[:2]
    if min(h, w) < 50:
        return (0, 0, w, h)

    # First check whether the frame has a large contrasting tabletop/background around a card
    # (e.g., an uncropped phone photo where the card occupies 25%..90% of the frame).
    if _looks_like_uncropped_photo(rgb):
        quad = _find_card_quad_points(rgb)
        if quad is not None:
            xs, ys = quad[:, 0], quad[:, 1]
            qx0, qx1 = int(round(float(xs.min()))), int(round(float(xs.max())))
            qy0, qy1 = int(round(float(ys.min()))), int(round(float(ys.max())))
            qw, qh = qx1 - qx0, qy1 - qy0
            if qw >= 0.45 * w and qh >= 0.45 * h and (qw * qh) < 0.94 * (w * h):
                return (max(0, qx0), max(0, qy0), min(w, qx1), min(h, qy1))

    # Thin surround trimming on cropped scans (pure-black warp fill, cool/neutral scanner backing
    # and adjacent edge shadow). Never compares across opposite sides so two-colour borders like
    # 1975 Topps are never mistaken for surround.
    brightest = rgb.max(axis=2)
    darkest = rgb.min(axis=2)
    chroma = (brightest.astype(np.int16) - darkest.astype(np.int16))
    warmth = rgb[:, :, 0].astype(np.int16) - rgb[:, :, 2].astype(np.int16)
    y_mid = slice(int(h * 0.2), int(h * 0.8))
    x_mid = slice(int(w * 0.2), int(w * 0.8))

    def _trim_side(
        strip_rgb: np.ndarray,
        strip_max: np.ndarray,
        strip_chroma: np.ndarray,
        strip_warmth: np.ndarray,
        dim: int,
    ) -> int:
        # Scanner backing slivers are typically 0.3%..3.0% of card width; never scan deeper than
        # 3.8% so narrow 4%..5% borders on off-centre or black-bordered cards are never eaten!
        max_trim = max(2, int(round(dim * 0.038)))
        depth = min(max_trim + 14, strip_rgb.shape[0])
        if depth < 8:
            return 0

        # 1. Pure-black warp fill / very dark sliver next to a non-black card border
        pure_black_share = (strip_max[:max_trim] <= 18).mean(axis=1)
        inside_bright = float(np.median(strip_max[max_trim : min(depth, max_trim + 10)]))
        if pure_black_share[0] >= 0.5 and inside_bright > 40.0:
            pos = 0
            while pos < max_trim and pure_black_share[pos] >= 0.45:
                pos += 1
            if pos > 0:
                return pos

        # 2. Scanner backing + shadow sliver: cool/neutral low-chroma outer edge (such as the grey
        #    backing [150..255] and its darker shadow [70..175]) transitioning cleanly into card stock
        #    (warm cream border, coloured border, textured woodgrain, or dark black card border).
        line_med_rgb = np.median(strip_rgb[: max_trim + 8], axis=1)  # (N, 3)
        line_chroma = np.median(strip_chroma[: max_trim + 8], axis=1)
        line_warmth = np.median(strip_warmth[: max_trim + 8], axis=1)
        line_max = np.median(strip_max[: max_trim + 8], axis=1)

        # Outermost pixel line must be uniform, neutral/cool, and mid-to-bright (scanner backing)
        outer_spread = float(np.median(np.abs(strip_rgb[0].astype(np.float32) - line_med_rgb[0])))
        if outer_spread > 14.0 or line_chroma[0] > 26.0 or line_warmth[0] > 8.0 or line_max[0] < 85.0:
            return 0

        # Advance line-by-line from pos=1..max_trim and stop at the VERY FIRST sustained transition
        # out of cool/neutral scanner backing/shadow into actual card stock!
        for pos in range(1, max_trim):
            tail_end = min(len(line_med_rgb), pos + 4)
            if tail_end - pos < 2:
                break
            med_w = float(np.median(line_warmth[pos:tail_end]))
            med_c = float(np.median(line_chroma[pos:tail_end]))
            med_m = float(np.median(line_max[pos:tail_end]))
            step_rgb = float(np.abs(np.median(line_med_rgb[pos:tail_end], axis=0) - line_med_rgb[0]).max())

            # Card stock signatures immediately after scanner backing/shadow:
            is_warm_card = (med_w >= 10.0 and (med_w - float(line_warmth[0])) >= 10.0 and med_m >= 175.0)
            is_colour_card = med_c >= 30.0
            # A real dark/black card border (e.g. 1971 Topps) stays dark past the thin ~6px scanner
            # edge shadow; a dark shadow sitting beside a white/cream card turns bright within ~10px.
            dark_stay_end = min(len(line_med_rgb), pos + max(8, int(round(dim * 0.015))))
            is_dark_card = (
                med_m <= 52.0
                and float(line_max[0]) >= 95.0
                and dark_stay_end - pos >= 6
                and float(np.max(line_max[pos:dark_stay_end])) <= 80.0
            )
            # Pure-white/grey backing -> dark shadow -> warm cream/white card (~220+)
            prev_was_shadow = pos >= 2 and float(np.min(line_max[1:pos])) <= float(line_max[0]) - 35.0
            is_after_shadow = prev_was_shadow and med_m >= 195.0 and med_w >= 5.0
            # Grey backing (~165) jumping up sharply to bright white/cream card (>= 225)
            is_bright_card = float(line_max[0]) <= 205.0 and med_m >= 225.0 and step_rgb >= 40.0

            if is_warm_card or is_colour_card or is_dark_card or is_after_shadow or is_bright_card:
                return pos
        return 0

    left_trim = _trim_side(
        rgb[y_mid, :].transpose(1, 0, 2), brightest[y_mid, :].T, chroma[y_mid, :].T, warmth[y_mid, :].T, w
    )
    right_trim = _trim_side(
        rgb[y_mid, ::-1].transpose(1, 0, 2), brightest[y_mid, ::-1].T, chroma[y_mid, ::-1].T, warmth[y_mid, ::-1].T, w
    )
    top_trim = _trim_side(rgb[:, x_mid], brightest[:, x_mid], chroma[:, x_mid], warmth[:, x_mid], h)
    bottom_trim = _trim_side(rgb[::-1, x_mid], brightest[::-1, x_mid], chroma[::-1, x_mid], warmth[::-1, x_mid], h)

    x0 = left_trim
    x1 = w - right_trim
    y0 = top_trim
    y1 = h - bottom_trim
    if x1 - x0 < int(w * 0.8) or y1 - y0 < int(h * 0.8):
        return (0, 0, w, h)
    return (x0, y0, x1, y1)


def _looks_like_uncropped_photo(rgb: np.ndarray) -> bool:
    """Heuristic check for whether an image contains a card surrounded by tabletop/background."""
    h, w = rgb.shape[:2]
    short, long_ = sorted((h, w))
    aspect = short / max(1.0, float(long_))
    # A tightly cropped card has aspect ~0.714 (2.5/3.5). If aspect is far from card aspect,
    # it may be an uncropped phone photo (e.g. 4:3 = 0.75 or 16:9 = 0.56 or square = 1.0).
    margin = max(3, int(min(h, w) * 0.02))
    frame = np.concatenate([
        rgb[:margin].reshape(-1, 3),
        rgb[-margin:].reshape(-1, 3),
        rgb[:, :margin].reshape(-1, 3),
        rgb[:, -margin:].reshape(-1, 3),
    ])
    bg = np.median(frame, axis=0)
    bg_noise = float((np.abs(frame.astype(np.float32) - bg).max(axis=1) > 30.0).mean())
    if bg_noise > 0.20:
        return False
    # Check whether the outer 2% ring is starkly different from the interior 12%..88%
    inner = rgb[int(h * 0.15) : int(h * 0.85), int(w * 0.15) : int(w * 0.85)]
    inner_diff = float((np.abs(inner.astype(np.float32) - bg).max(axis=2) > 35.0).mean())
    # If the image already has a standard card aspect ratio (~2.5 / 3.5 = 0.714), treat it as
    # already cropped to the card so dark/black-bordered cards (e.g. 1971 Topps) are never cropped
    # down to their inner picture!
    if abs(aspect - scans.CARD_ASPECT) <= 0.08:
        return False
    return inner_diff > 0.45


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    """Order 4 corner points clockwise starting from top-left: ``[TL, TR, BR, BL]``."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    # Sort by angle around centroid to guarantee proper cyclic ordering (handles arbitrary tilt)
    center = pts.mean(axis=0)
    angles = np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0])
    ordered = pts[np.argsort(angles)]
    # In screen coordinates (y down), atan2 increases clockwise: verify signed area > 0
    e1 = ordered[1] - ordered[0]
    e2 = ordered[2] - ordered[1]
    if e1[0] * e2[1] - e1[1] * e2[0] < 0:
        ordered = ordered[::-1]
    start = int(np.argmin(ordered.sum(axis=1)))
    return np.roll(ordered, -start, axis=0).astype(np.float32)


def _find_card_quad_points(rgb: np.ndarray) -> np.ndarray | None:
    """Locate the 4 corners of a single card inside a photo/scan as ``(4, 2)`` float32 points.

    Combines ``scans.find_cards`` with a trapezoid/quad contour approximation so perspective-tilted
    raking-light iPhone photos are cleanly detected.
    """
    h, w = rgb.shape[:2]
    frame_area = float(h * w)
    if min(h, w) < 60:
        return None

    # 1. Try contour-based quad detection on scans.card_mask (handles perspective trapezoids!)
    mask = scans.card_mask(rgb)
    # Close tiny edge gaps along glossy edges
    k = max(3, int(min(h, w) * 0.01) | 1)
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    contours = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]

    best_quad: np.ndarray | None = None
    best_area = 0.0
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
        area = float(cv2.contourArea(contour))
        if not (0.14 * frame_area <= area <= 0.94 * frame_area):
            continue
        hull = cv2.convexHull(contour)
        hull_area = float(cv2.contourArea(hull))
        if hull_area <= 0 or area / hull_area < 0.85:
            continue
        peri = cv2.arcLength(hull, True)
        approx = None
        for eps in (0.02, 0.03, 0.045, 0.06):
            cand = cv2.approxPolyDP(hull, eps * peri, True)
            if len(cand) == 4 and cv2.isContourConvex(cand):
                approx = cand.reshape(4, 2).astype(np.float32)
                break
        if approx is None:
            rect = cv2.minAreaRect(hull)
            short, long_ = sorted(rect[1])
            if long_ > 0 and area / (short * long_) >= 0.82 and abs(short / long_ - scans.CARD_ASPECT) <= 0.18:
                approx = cv2.boxPoints(rect).astype(np.float32)
        if approx is not None:
            ordered = _order_quad_points(approx)
            top_w = float(np.linalg.norm(ordered[1] - ordered[0]))
            bot_w = float(np.linalg.norm(ordered[2] - ordered[3]))
            left_h = float(np.linalg.norm(ordered[3] - ordered[0]))
            right_h = float(np.linalg.norm(ordered[2] - ordered[1]))
            avg_w = 0.5 * (top_w + bot_w)
            avg_h = 0.5 * (left_h + right_h)
            if min(avg_w, avg_h) < 30:
                continue
            short_e, long_e = sorted((avg_w, avg_h))
            # Allow perspective foreshortening up to ±0.22 on aspect ratio
            if abs(short_e / long_e - scans.CARD_ASPECT) <= 0.22 and area > best_area:
                best_area = area
                best_quad = ordered

    if best_quad is not None:
        return best_quad

    # 2. Fallback to scans.find_cards directly
    rects, _ = scans.find_cards(rgb)
    if rects:
        rect = max(rects, key=lambda r: r[1][0] * r[1][1])
        area = float(rect[1][0] * rect[1][1])
        if 0.14 * frame_area <= area <= 0.94 * frame_area:
            return _order_quad_points(cv2.boxPoints(rect))
    return None


def _validate_homography(
    H: np.ndarray | None,
    src_shape: tuple[int, int],
    dst_shape: tuple[int, int],
    max_skew_ratio: float = 1.45,
) -> bool:
    """Validate that homography ``H`` represents a sane, non-degenerate planar card mapping."""
    if H is None or H.shape != (3, 3) or not np.all(np.isfinite(H)):
        return False
    if abs(float(H[2, 2])) < 1e-8:
        return False
    H = H / H[2, 2]
    det = float(H[0, 0] * H[1, 1] - H[0, 1] * H[1, 0])
    if det <= 0.05 or det >= 20.0:
        return False

    sh, sw = src_shape
    dh, dw = dst_shape
    corners = np.float32([[[0, 0]], [[sw - 1, 0]], [[sw - 1, sh - 1]], [[0, sh - 1]]])
    projected = cv2.perspectiveTransform(corners, H).reshape(4, 2)
    if not np.all(np.isfinite(projected)):
        return False

    # Check convexity via consistent cross-product signs
    signs = []
    for idx in range(4):
        p0 = projected[idx]
        p1 = projected[(idx + 1) % 4]
        p2 = projected[(idx + 2) % 4]
        e1, e2 = p1 - p0, p2 - p1
        signs.append(float(e1[0] * e2[1] - e1[1] * e2[0]))
    if not all(s > 0 for s in signs):
        return False

    top_w = float(np.linalg.norm(projected[1] - projected[0]))
    bot_w = float(np.linalg.norm(projected[2] - projected[3]))
    left_h = float(np.linalg.norm(projected[3] - projected[0]))
    right_h = float(np.linalg.norm(projected[2] - projected[1]))
    if min(top_w, bot_w, left_h, right_h) < min(dw, dh) * 0.35:
        return False
    if max(top_w, bot_w) / max(1.0, min(top_w, bot_w)) > max_skew_ratio:
        return False
    if max(left_h, right_h) / max(1.0, min(left_h, right_h)) > max_skew_ratio:
        return False
    # Check aspect preservation
    src_ratio = sw / max(1.0, float(sh))
    dst_ratio = (0.5 * (top_w + bot_w)) / max(1.0, 0.5 * (left_h + right_h))
    if not (0.72 <= dst_ratio / src_ratio <= 1.38):
        return False
    return True


def _orb_homography(
    src_rgb: np.ndarray,
    dst_rgb: np.ndarray,
    nfeatures: int = 2800,
    ransac_thresh: float = 4.0,
) -> tuple[np.ndarray | None, int, float]:
    """Estimate homography mapping ``src_rgb`` -> ``dst_rgb`` via ORB + Lowe ratio + RANSAC.

    Returns ``(H, inlier_count, inlier_ratio)`` in the pixel coordinates of ``src_rgb`` and ``dst_rgb``.
    """
    src_work, src_scale = _resize_max_dim(src_rgb, 900)
    dst_work, dst_scale = _resize_max_dim(dst_rgb, 900)

    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    src_gray = clahe.apply(cv2.cvtColor(src_work, cv2.COLOR_RGB2GRAY))
    dst_gray = clahe.apply(cv2.cvtColor(dst_work, cv2.COLOR_RGB2GRAY))

    orb = cv2.ORB_create(nfeatures=nfeatures, scaleFactor=1.2, nlevels=8, fastThreshold=8)
    kp_src, des_src = orb.detectAndCompute(src_gray, None)
    kp_dst, des_dst = orb.detectAndCompute(dst_gray, None)
    if des_src is None or des_dst is None or len(kp_src) < 10 or len(kp_dst) < 10:
        return None, 0, 0.0

    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    raw_matches = matcher.knnMatch(des_src, des_dst, k=2)

    good = []
    for pair in raw_matches:
        if len(pair) == 2 and pair[0].distance < 0.78 * pair[1].distance:
            good.append(pair[0])
    if len(good) < 12:
        good = [pair[0] for pair in raw_matches if len(pair) == 2 and pair[0].distance < 0.86 * pair[1].distance]
    if len(good) < 10:
        return None, 0, 0.0

    src_pts = np.float32([kp_src[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst_pts = np.float32([kp_dst[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H_work, mask = cv2.findHomography(
        src_pts, dst_pts, cv2.RANSAC, ransacReprojThreshold=ransac_thresh, maxIters=3000, confidence=0.995
    )
    if H_work is None or mask is None:
        return None, 0, 0.0

    inliers = int(mask.ravel().sum())
    inlier_ratio = float(inliers) / max(1, len(good))
    if inliers < 10 or (inliers < 16 and inlier_ratio < 0.22):
        return None, inliers, inlier_ratio

    # Scale homography back to original coordinates: dst = S_dst^-1 @ H_work @ S_src @ src
    S_src = np.diag([src_scale, src_scale, 1.0])
    S_dst_inv = np.diag([1.0 / dst_scale, 1.0 / dst_scale, 1.0])
    H_full = S_dst_inv @ H_work @ S_src
    if not _validate_homography(H_full, src_rgb.shape[:2], dst_rgb.shape[:2]):
        return None, inliers, inlier_ratio
    return H_full.astype(np.float64), inliers, inlier_ratio


# ---------------------------------------------------------------------------
# Upgrade #3 Part 1: Universal Set-Agnostic Centring
# ---------------------------------------------------------------------------


def _measure_reference_aligned_centering(
    rgb: np.ndarray,
    card_bounds: tuple[int, int, int, int],
    reference_rgb: np.ndarray,
    reference_centering: Centering,
) -> UniversalCenteringResult | None:
    """Strategy A: map a same-set reference card's known inner picture frame via ORB+RANSAC."""
    h, w = rgb.shape[:2]
    ox0, oy0, ox1, oy1 = card_bounds
    card_w, card_h = ox1 - ox0, oy1 - oy0

    ref_h, ref_w = reference_rgb.shape[:2]
    rx0, ry0, rx1, ry1 = _detect_card_bounds(reference_rgb)
    ref_in_x0 = float(rx0 + reference_centering.left)
    ref_in_y0 = float(ry0 + reference_centering.top)
    ref_in_x1 = float(rx1 - reference_centering.right)
    ref_in_y1 = float(ry1 - reference_centering.bottom)
    if ref_in_x1 - ref_in_x0 < ref_w * 0.35 or ref_in_y1 - ref_in_y0 < ref_h * 0.35:
        return None

    H, inliers, inlier_ratio = _orb_homography(reference_rgb, rgb)
    if H is None:
        return None

    ref_corners = np.float32([
        [[ref_in_x0, ref_in_y0]],
        [[ref_in_x1, ref_in_y0]],
        [[ref_in_x1, ref_in_y1]],
        [[ref_in_x0, ref_in_y1]],
    ])
    dst_corners = cv2.perspectiveTransform(ref_corners, H).reshape(4, 2)
    tl, tr, br, bl = dst_corners

    # Verify projected inner box is upright, well-formed, and inside outer card bounds
    proj_left_x = 0.5 * (float(tl[0]) + float(bl[0]))
    proj_right_x = 0.5 * (float(tr[0]) + float(br[0]))
    proj_top_y = 0.5 * (float(tl[1]) + float(tr[1]))
    proj_bottom_y = 0.5 * (float(bl[1]) + float(br[1]))

    skew_x = max(abs(float(tl[0] - bl[0])), abs(float(tr[0] - br[0])))
    skew_y = max(abs(float(tl[1] - tr[1])), abs(float(bl[1] - br[1])))
    if skew_x > card_w * 0.10 or skew_y > card_h * 0.10:
        return None

    inner_w = proj_right_x - proj_left_x
    inner_h = proj_bottom_y - proj_top_y
    if not (0.35 * card_w <= inner_w <= 0.98 * card_w and 0.35 * card_h <= inner_h <= 0.98 * card_h):
        return None

    left = max(0, int(round(proj_left_x - ox0)))
    right = max(0, int(round(ox1 - proj_right_x)))
    top = max(0, int(round(proj_top_y - oy0)))
    bottom = max(0, int(round(oy1 - proj_bottom_y)))
    if left + right <= 0 or top + bottom <= 0:
        return None
    if left + right > card_w * 0.60 or top + bottom > card_h * 0.60:
        return None

    inner_box = (
        int(round(ox0 + left)),
        int(round(oy0 + top)),
        int(round(ox1 - right)),
        int(round(oy1 - bottom)),
    )
    inlier_conf = min(1.0, inliers / 80.0)
    skew_penalty = min(0.2, (skew_x / max(1, card_w) + skew_y / max(1, card_h)) * 1.2)
    confidence = float(np.clip(0.50 + 0.30 * inlier_conf + 0.20 * min(1.0, inlier_ratio / 0.65) - skew_penalty,
                               0.50, 0.99))
    centering = Centering(
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        top_share=reference_centering.top_share,
    )
    return UniversalCenteringResult(
        centering=centering,
        method="reference_aligned",
        confidence=confidence,
        width=w,
        height=h,
        inner_box=inner_box,
    )


def _side_candidate_profile(strip_lab: np.ndarray, dim: int) -> dict[str, Any]:
    """Compute multi-cue frame-line scores along one card side scanning inward.

    ``strip_lab`` has shape ``(depth, span, 3)`` where axis 0 runs inward from the physical card
    edge (`p = 0`) toward the centre, and axis 1 spans the middle ~60% along the edge (excluding
    corners and rounded-frame corner arcs).

    Position ``p`` corresponds to the exact boundary between border pixel ``p - 1`` and interior
    pixel ``p`` (zero off-by-one bias).
    """
    depth, span = strip_lab.shape[:2]
    min_p = max(4, int(round(dim * MIN_BORDER_FRACTION)))
    max_p = min(depth - 4, int(round(dim * MAX_BORDER_FRACTION)))
    if max_p <= min_p + 2 or span < 20:
        return {"scores": np.zeros(0, dtype=np.float32), "min_p": min_p, "max_p": max_p,
                "continuity": np.zeros(0, dtype=np.float32), "prominence": 0.0}

    # 1D smoothing ALONG the edge direction (axis 1) crushes woodgrain/foil/random noise while
    # preserving sharp frame transitions perpendicular to the edge (axis 0) at full strength!
    k_along = max(5, int(round(span * 0.025)) | 1)
    k_along = min(k_along, max(5, (span // 6) | 1))
    smoothed = cv2.GaussianBlur(strip_lab, (k_along, 1), 0)

    # Zero-bias boundary derivative between p - 1 and p across all 3 LAB channels (L, a, b),
    # weighted for perceptual colour contrast (chroma changes count strongly on colour borders).
    weights = np.array([1.0, 1.35, 1.35], dtype=np.float32)
    diff_inward = (smoothed[1:, :, :] - smoothed[:-1, :, :]) * weights
    edge_mag = np.linalg.norm(diff_inward, axis=2)  # shape (depth - 1, span); index p-1 is boundary p

    # Also compute orthogonal derivative along the edge (axis 1) to favour frame-parallel edges
    # over diagonal/random texture noise.
    diff_along = np.zeros_like(smoothed)
    diff_along[:, 1:-1, :] = 0.5 * (smoothed[:, 2:, :] - smoothed[:, :-2, :]) * weights
    orth_mag = np.linalg.norm(diff_along[1:, :, :], axis=2)
    dir_ratio = edge_mag / (edge_mag + 0.7 * orth_mag + 1e-3)
    dir_edge = edge_mag * np.clip(dir_ratio * 1.25, 0.25, 1.0)

    # Multi-scale Scharr-like 2-pixel inward gradient for slightly soft/blurred photo edges
    diff_wide = np.zeros_like(edge_mag)
    if depth >= 5:
        wide = (smoothed[2:-1, :, :] + smoothed[3:, :, :] - smoothed[1:-2, :, :] - smoothed[:-3, :, :]) * 0.5 * weights
        diff_wide[1:-1, :] = np.linalg.norm(wide, axis=2)
    sharp_edge = np.maximum(dir_edge, 0.75 * diff_wide)

    # Compute per-position cues for p in [min_p, max_p]
    num_cands = max_p - min_p + 1
    edge_profile = np.zeros(num_cands, dtype=np.float32)
    continuity = np.zeros(num_cands, dtype=np.float32)
    quarter_cov = np.zeros(num_cands, dtype=np.float32)
    step_contrast = np.zeros(num_cands, dtype=np.float32)
    coherence = np.zeros(num_cands, dtype=np.float32)

    # Adaptive per-pixel edge threshold grounded in robust background noise floor
    search_slice = sharp_edge[max(1, min_p - 2) : min(sharp_edge.shape[0], max_p + 2), :]
    noise_floor = float(np.percentile(search_slice, 55))
    edge_thresh = max(8.5, noise_floor * 2.2 + 3.0)

    # Window size for outward-vs-inward LAB region contrast (averages out woodgrain/foil texture!)
    win_d = max(5, min(14, int(round(dim * 0.018))))
    quarters = np.array_split(np.arange(span), 4)

    # Prefix sums along axis 0 for O(1) strip-mean lookups
    cumsum = np.zeros((depth + 1, span, 3), dtype=np.float32)
    cumsum[1:] = np.cumsum(strip_lab, axis=0)

    # Also compute a smooth-gradient second-difference reference so linear gradients don't look like steps
    for idx, p in enumerate(range(min_p, max_p + 1)):
        # Edge magnitude at boundary p (sharp_edge index p - 1), allowing ±1px jitter for continuity
        row_e = sharp_edge[p - 1]
        lo_e = max(0, p - 2)
        hi_e = min(sharp_edge.shape[0], p + 1)
        local_peak_e = sharp_edge[lo_e:hi_e].max(axis=0)

        # Trimmed mean of edge energy (ignores top 10% outlier specular glints)
        edge_profile[idx] = float(np.percentile(row_e, 65))
        hits = local_peak_e >= edge_thresh
        continuity[idx] = float(hits.mean())
        q_hits = [float(hits[q].mean()) for q in quarters]
        # Require sustained coverage across the span (rejects single-corner logos / short text!)
        quarter_cov[idx] = float(np.mean(sorted(q_hits)[:3]))

        # Outward strip [out0 : p] vs inward strip [p : in1]
        out0 = max(1, p - win_d)
        in1 = min(depth, p + win_d)
        out_mean = (cumsum[p] - cumsum[out0]) / max(1, p - out0)
        in_mean = (cumsum[in1] - cumsum[p]) / max(1, in1 - p)
        delta_io = (in_mean - out_mean) * weights

        # Subtract local linear gradient trend (handles metallic/rainbow smooth gradients!)
        out_prev0 = max(0, out0 - (p - out0))
        if out0 - out_prev0 >= 2:
            prev_mean = (cumsum[out0] - cumsum[out_prev0]) / (out0 - out_prev0)
            trend_out = (out_mean - prev_mean) * weights
            # Excess step above smooth border trend
            excess_vec = delta_io - 0.65 * trend_out
            step_mag = np.minimum(np.linalg.norm(delta_io, axis=1), np.linalg.norm(excess_vec, axis=1) + 4.0)
        else:
            step_mag = np.linalg.norm(delta_io, axis=1)

        # Median across span ignores text/logos covering < 50% of the edge!
        step_contrast[idx] = float(np.percentile(step_mag, 50))

        # Local along-edge directional coherence of the gradient vector (crushes random noise!)
        g_vec = diff_inward[p - 1]  # (span, 3)
        if span >= 8:
            g_norm = np.linalg.norm(g_vec, axis=1, keepdims=True) + 1e-4
            g_unit = g_vec / g_norm
            # Cosine similarity of adjacent pixels 3px apart along the edge
            adj_cos = (g_unit[:-3] * g_unit[3:]).sum(axis=1)
            coherence[idx] = float(np.clip(np.median(adj_cos), 0.0, 1.0))

    # Measure peak prominence over background baseline (rejects flat white noise & uniform images!)
    edge_base = float(np.median(edge_profile))
    step_base = float(np.median(step_contrast))
    edge_excess = np.maximum(0.0, edge_profile - edge_base * 0.85)
    step_excess = np.maximum(0.0, step_contrast - step_base * 0.70)

    # Normalize each cue smoothly into [0, 1] using perceptually calibrated scales
    e_norm = np.tanh(edge_excess / 26.0)
    s_norm = np.tanh(step_excess / 30.0)
    c_norm = np.clip(continuity, 0.0, 1.0)
    q_norm = np.clip(quarter_cov / 0.75, 0.0, 1.0)
    coh_norm = np.clip((coherence - 0.15) / 0.70, 0.0, 1.0)

    # Raw per-position score combining sharp edge peak, sustained continuity, quarter coverage,
    # interior-vs-border colour/texture contrast, and spatial coherence.
    raw = (0.34 * e_norm + 0.28 * s_norm + 0.22 * c_norm + 0.16 * q_norm) * (0.45 + 0.55 * coh_norm)

    # Gate out weak edges that have neither strong edge peak nor strong colour step
    # (prevents faint texture ripples inside woodgrain or noise from scoring high).
    gate = np.clip(np.maximum(edge_profile / 12.0, step_contrast / 16.0), 0.0, 1.0)
    raw *= gate

    # Gentle prior favouring preferred 3%..26% band while still allowing 1.8%..27.5%
    ps = np.arange(min_p, max_p + 1, dtype=np.float32) / float(dim)
    band_prior = np.ones_like(raw)
    band_prior = np.where(ps < PREFERRED_MIN_BORDER_FRACTION, 0.88 + 0.12 * (ps / PREFERRED_MIN_BORDER_FRACTION),
                          band_prior)
    band_prior = np.where(ps > PREFERRED_MAX_BORDER_FRACTION,
                          np.clip(1.0 - (ps - PREFERRED_MAX_BORDER_FRACTION) * 6.0, 0.75, 1.0), band_prior)
    raw *= band_prior

    # Penalize positions deep inside the picture AFTER an already unbroken, continuous frame line!
    # We leave a small grace zone (bezel_gap = ~2.2% of dim) so a double pinstripe/bevel isn't
    # penalized, and we NEVER let intermittent header lettering (e.g. team name text at continuity
    # ~0.65..0.75) suppress a genuinely unbroken inner frame line (continuity >= 0.85) further in.
    bezel_gap = max(5, int(round(dim * 0.022)))
    adjusted = raw.copy()
    strong_frame_seen = 0.0
    strong_frame_cont = 0.0
    for idx in range(num_cands):
        if idx >= bezel_gap:
            prev_idx = idx - bezel_gap
            if continuity[prev_idx] >= 0.82 and quarter_cov[prev_idx] >= 0.78 and raw[prev_idx] >= 0.42:
                if float(raw[prev_idx]) > strong_frame_seen:
                    strong_frame_seen = float(raw[prev_idx])
                    strong_frame_cont = float(continuity[prev_idx])
        if strong_frame_seen > 0.0 and float(continuity[idx]) <= strong_frame_cont + 0.06:
            adjusted[idx] *= max(0.50, 1.0 - 0.65 * strong_frame_seen)

    # Check peak-to-median prominence so pure random noise gets rejected cleanly
    med_raw = float(np.median(raw))
    peak_raw = float(np.max(raw)) if len(raw) else 0.0
    prominence = peak_raw - med_raw

    return {
        "scores": adjusted,
        "raw": raw,
        "min_p": min_p,
        "max_p": max_p,
        "continuity": continuity,
        "quarter_cov": quarter_cov,
        "step_contrast": step_contrast,
        "edge_profile": edge_profile,
        "prominence": prominence,
    }


def _select_axis_pair(
    first: dict[str, Any],
    second: dict[str, Any],
    dim: int,
    allow_asymmetric: bool,
) -> tuple[int, int, float] | None:
    """Pick the best opposing border pair ``(p1, p2)`` balancing edge evidence and geometry."""
    s1, s2 = first["scores"], second["scores"]
    if len(s1) == 0 or len(s2) == 0:
        return None
    if max(float(s1.max()), float(s2.max())) < 0.20:
        return None
    if min(float(first["raw"].max()), float(second["raw"].max())) < 0.22:
        return None
    # Reject flat noise profiles (no distinct frame peak above background)
    if first["prominence"] < 0.08 or second["prominence"] < 0.08:
        return None

    # Extract top local maxima per side (plus global best) to search pairs cleanly
    def _top_peaks(profile: dict[str, Any], max_k: int = 8) -> list[int]:
        scores = profile["scores"]
        min_p = profile["min_p"]
        peaks = []
        for idx in range(len(scores)):
            left_ok = idx == 0 or scores[idx] >= scores[idx - 1]
            right_ok = idx == len(scores) - 1 or scores[idx] >= scores[idx + 1]
            if left_ok and right_ok and scores[idx] >= float(scores.max()) * 0.45:
                peaks.append(idx)
        if not peaks:
            peaks = [int(np.argmax(scores))]
        peaks.sort(key=lambda i: float(scores[i]), reverse=True)
        # Keep well-separated peaks plus any close outer bezel candidate
        chosen: list[int] = []
        for idx in peaks:
            if len(chosen) >= max_k:
                break
            if all(abs(idx - prev) >= 3 for prev in chosen):
                chosen.append(idx)
        # Snap to the outermost edge of a thin double-line bezel (<= 1.4% of dim) if nearly as strong
        bezel_w = max(2, int(round(dim * 0.014)))
        refined = []
        for idx in chosen:
            best_outer = idx
            for back in range(max(0, idx - bezel_w), idx):
                if (scores[back] >= scores[idx] * 0.78
                        and profile["continuity"][back] >= 0.58
                        and profile["edge_profile"][back] >= profile["edge_profile"][idx] * 0.72):
                    best_outer = back
                    break
            if best_outer not in refined:
                refined.append(best_outer)
        return [min_p + idx for idx in refined]

    cands1 = _top_peaks(first)
    cands2 = _top_peaks(second)

    best_pair: tuple[int, int] | None = None
    best_total = -1.0
    best_pair_conf = 0.0

    for p1 in cands1:
        i1 = p1 - first["min_p"]
        sc1 = float(s1[i1])
        for p2 in cands2:
            i2 = p2 - second["min_p"]
            sc2 = float(s2[i2])
            if p1 + p2 >= dim * 0.56:
                continue

            # Symmetry / plausible border-width tie-breaker (gentle, so 65/35 and 75/25 work accurately,
            # AND asymmetric top-header designs like 1971/1975 Topps are not penalized when edges are sharp!)
            ratio = min(p1, p2) / max(1.0, float(max(p1, p2)))
            sym_bonus = 0.06 * ratio if not allow_asymmetric else 0.03 * ratio
            # Slight bonus when total border share is in typical card range (6%..32% of dim)
            total_frac = (p1 + p2) / float(dim)
            span_bonus = 0.03 if 0.055 <= total_frac <= 0.34 else 0.0

            # If one side is dramatically weaker AND far from the other side's width, prefer closer match
            weak_min = min(sc1, sc2)
            pair_score = 0.5 * (sc1 + sc2) + 0.15 * weak_min + sym_bonus + span_bonus
            if pair_score > best_total:
                best_total = pair_score
                best_pair = (p1, p2)
                c1 = min(1.0, float(first["raw"][i1]) * 1.15)
                c2 = min(1.0, float(second["raw"][i2]) * 1.15)
                prom_factor = min(1.0, min(first["prominence"], second["prominence"]) / 0.25)
                best_pair_conf = float(np.clip(0.55 * (0.5 * (c1 + c2)) + 0.25 * min(c1, c2) + 0.20 * prom_factor,
                                               0.0, 0.98))

    if best_pair is None or best_pair_conf < 0.28:
        return None
    return best_pair[0], best_pair[1], best_pair_conf


def _measure_universal_frame_centering(
    rgb: np.ndarray,
    card_bounds: tuple[int, int, int, int],
) -> UniversalCenteringResult | None:
    """Strategy B: standalone multi-cue gradient & LAB border-energy inner-frame detection."""
    full_h, full_w = rgb.shape[:2]
    ox0, oy0, ox1, oy1 = card_bounds
    card_rgb = rgb[oy0:oy1, ox0:ox1]
    card_h, card_w = card_rgb.shape[:2]
    if min(card_h, card_w) < 60:
        return None

    work_rgb, scale = _resize_max_dim(card_rgb, CENTERING_WORK_MAX_DIM)
    wh, ww = work_rgb.shape[:2]
    work_lab = cv2.cvtColor(work_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

    # Middle 60% span along each side skips corner wear, corner badges, and rounded inner-frame arcs
    y_span = slice(int(round(wh * 0.20)), int(round(wh * 0.80)))
    x_span = slice(int(round(ww * 0.20)), int(round(ww * 0.80)))

    depth_x = min(ww // 2, int(round(ww * (MAX_BORDER_FRACTION + 0.04))) + 16)
    depth_y = min(wh // 2, int(round(wh * (MAX_BORDER_FRACTION + 0.04))) + 16)

    left_strip = work_lab[y_span, :depth_x].transpose(1, 0, 2)
    right_strip = work_lab[y_span, ::-1][:, :depth_x].transpose(1, 0, 2)
    top_strip = work_lab[:depth_y, x_span]
    bottom_strip = work_lab[::-1, x_span][:depth_y]

    left_prof = _side_candidate_profile(left_strip, ww)
    right_prof = _side_candidate_profile(right_strip, ww)
    top_prof = _side_candidate_profile(top_strip, wh)
    bottom_prof = _side_candidate_profile(bottom_strip, wh)

    lr_res = _select_axis_pair(left_prof, right_prof, ww, allow_asymmetric=False)
    tb_res = _select_axis_pair(top_prof, bottom_prof, wh, allow_asymmetric=True)
    if lr_res is None or tb_res is None:
        return None

    w_left, w_right, lr_conf = lr_res
    w_top, w_bottom, tb_conf = tb_res

    # Final verification: check that the interior region genuinely differs from the border ring
    # or has crisp frame contrast (prevents hallucinating borders on pure noise / flat gradients).
    inner_crop = work_lab[w_top : wh - w_bottom, w_left : ww - w_right]
    if inner_crop.size == 0 or inner_crop.shape[0] < wh * 0.35 or inner_crop.shape[1] < ww * 0.35:
        return None

    # Check mean sustained continuity across all 4 detected frame sides
    cont_vals = [
        float(left_prof["continuity"][w_left - left_prof["min_p"]]),
        float(right_prof["continuity"][w_right - right_prof["min_p"]]),
        float(top_prof["continuity"][w_top - top_prof["min_p"]]),
        float(bottom_prof["continuity"][w_bottom - bottom_prof["min_p"]]),
    ]
    if float(np.mean(cont_vals)) < 0.34 or min(cont_vals) < 0.22:
        return None

    # Map back to full-res card pixels
    left = max(1, int(round(w_left / scale)))
    right = max(1, int(round(w_right / scale)))
    top = max(1, int(round(w_top / scale)))
    bottom = max(1, int(round(w_bottom / scale)))

    if left + right >= card_w * 0.60 or top + bottom >= card_h * 0.60:
        return None

    inner_box = (ox0 + left, oy0 + top, ox1 - right, oy1 - bottom)
    confidence = float(np.clip(0.5 * (lr_conf + tb_conf) * (0.7 + 0.3 * float(np.mean(cont_vals))), 0.0, 0.97))
    if confidence < 0.30:
        return None

    return UniversalCenteringResult(
        centering=Centering(left=left, right=right, top=top, bottom=bottom),
        method="universal_frame",
        confidence=confidence,
        width=full_w,
        height=full_h,
        inner_box=inner_box,
    )


def measure_universal_centering(
    image: Image.Image,
    reference: Image.Image | None = None,
    reference_centering: Centering | None = None,
) -> UniversalCenteringResult | None:
    """Measure card centring across plain, woodgrain, chrome, gradient, foil, and photo borders.

    - **Strategy A (Reference-Aligned):** When ``reference`` and ``reference_centering`` from the
      same set are supplied, aligns the reference card via ORB + RANSAC homography and projects its
      known inner picture frame onto ``image``.
    - **Strategy B (Universal Frame):** Standalone multi-cue directional edge energy + LAB region
      step-contrast + sustained span continuity detector that requires no reference template.
    """
    rgb = _to_rgb_uint8(image)
    h, w = rgb.shape[:2]
    if min(h, w) < 60:
        return None

    card_bounds = _detect_card_bounds(rgb)

    if reference is not None and reference_centering is not None:
        ref_rgb = _to_rgb_uint8(reference)
        if min(ref_rgb.shape[:2]) >= 60:
            aligned = _measure_reference_aligned_centering(rgb, card_bounds, ref_rgb, reference_centering)
            if aligned is not None:
                return aligned

    return _measure_universal_frame_centering(rgb, card_bounds)


# ---------------------------------------------------------------------------
# Upgrade #3 Part 2: Surface Anomaly Detection & Defect Heatmap Generator
# ---------------------------------------------------------------------------


def _local_illumination_match(
    img_lab: np.ndarray,
    ref_lab: np.ndarray,
    valid_mask: np.ndarray,
) -> np.ndarray:
    """Match smooth lighting/white-balance differences of ``img_lab`` to ``ref_lab``.

    Uses a coarse 6x8 grid of per-cell **median** LAB offsets so smooth scanner/lamp gradients and
    exposure shifts are removed without attenuating localized stains, scratches, or ink marks.
    """
    h, w = img_lab.shape[:2]
    diff = img_lab - ref_lab
    grid_y, grid_x = 6, 5
    cell_offsets = np.zeros((grid_y, grid_x, 3), dtype=np.float32)

    valid_bool = valid_mask > 0
    if int(valid_bool.sum()) < 100:
        return img_lab.copy()
    global_med = np.median(diff[valid_bool], axis=0).astype(np.float32)

    ys = np.linspace(0, h, grid_y + 1, dtype=int)
    xs = np.linspace(0, w, grid_x + 1, dtype=int)
    for gy in range(grid_y):
        for gx in range(grid_x):
            sub_mask = valid_bool[ys[gy] : ys[gy + 1], xs[gx] : xs[gx + 1]]
            if int(sub_mask.sum()) >= 40:
                sub_diff = diff[ys[gy] : ys[gy + 1], xs[gx] : xs[gx + 1]][sub_mask]
                cell_offsets[gy, gx] = np.median(sub_diff, axis=0)
            else:
                cell_offsets[gy, gx] = global_med

    offset_field = cv2.resize(cell_offsets, (w, h), interpolation=cv2.INTER_CUBIC)
    matched = img_lab - offset_field
    return matched.astype(np.float32)


def _compute_local_ssim_dissimilarity(L_a: np.ndarray, L_b: np.ndarray) -> np.ndarray:
    """Compute local structural dissimilarity ``1 - SSIM`` on luminance channels in ``[0, 1]``."""
    ksize = (11, 11)
    sigma = 1.8
    mu_a = cv2.GaussianBlur(L_a, ksize, sigma)
    mu_b = cv2.GaussianBlur(L_b, ksize, sigma)
    mu_a2 = mu_a * mu_a
    mu_b2 = mu_b * mu_b
    mu_ab = mu_a * mu_b

    var_a = np.maximum(0.0, cv2.GaussianBlur(L_a * L_a, ksize, sigma) - mu_a2)
    var_b = np.maximum(0.0, cv2.GaussianBlur(L_b * L_b, ksize, sigma) - mu_b2)
    cov_ab = cv2.GaussianBlur(L_a * L_b, ksize, sigma) - mu_ab

    c1 = (0.03 * 255.0) ** 2
    c2 = (0.06 * 255.0) ** 2
    num = (2.0 * mu_ab + c1) * (2.0 * cov_ab + c2)
    den = (mu_a2 + mu_b2 + c1) * (var_a + var_b + c2) + 1e-6
    ssim = np.clip(num / den, -1.0, 1.0)
    return np.clip((1.0 - ssim) * 0.5, 0.0, 1.0).astype(np.float32)


def _shift_tolerant_lab_residual(img_lab: np.ndarray, ref_lab: np.ndarray) -> np.ndarray:
    """Minimum perceptual LAB L1 residual over a 3x3 micro-shift to reject 1px registration jitter."""
    h, w = img_lab.shape[:2]
    weights = np.array([1.0, 1.35, 1.35], dtype=np.float32)
    best = np.full((h, w), np.inf, dtype=np.float32)
    padded = cv2.copyMakeBorder(ref_lab, 1, 1, 1, 1, cv2.BORDER_REPLICATE)
    for dy in range(3):
        for dx in range(3):
            shifted = padded[dy : dy + h, dx : dx + w]
            dist = np.abs(img_lab - shifted) * weights
            l1 = dist[:, :, 0] + 0.75 * (dist[:, :, 1] + dist[:, :, 2])
            best = np.minimum(best, l1)
    return best


def _align_reference_for_surface(
    work_rgb: np.ndarray,
    ref_rgb: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Align ``ref_rgb`` onto ``work_rgb`` and return ``(warped_ref_rgb, valid_mask)`` or ``None``."""
    wh, ww = work_rgb.shape[:2]
    H, inliers, _ = _orb_homography(ref_rgb, work_rgb, nfeatures=3000, ransac_thresh=3.5)
    if H is not None and inliers >= 10:
        warped = cv2.warpPerspective(ref_rgb, H, (ww, wh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        ref_mask = np.full(ref_rgb.shape[:2], 255, dtype=np.uint8)
        warped_mask = cv2.warpPerspective(ref_mask, H, (ww, wh), flags=cv2.INTER_NEAREST, borderValue=0)
        # Erode inward ~2% so cut-edge / centring differences between the two copies are excluded
        margin = max(6, int(round(min(wh, ww) * 0.022)))
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * margin + 1, 2 * margin + 1))
        valid_mask = cv2.erode(warped_mask, kernel)
        valid_mask[:margin, :] = 0
        valid_mask[-margin:, :] = 0
        valid_mask[:, :margin] = 0
        valid_mask[:, -margin:] = 0
        if float((valid_mask > 0).mean()) >= 0.55:
            return warped, valid_mask

    # Fallback for already-aligned low-keypoint synthetic cards: verify strong global correlation
    ref_resized = cv2.resize(ref_rgb, (ww, wh), interpolation=cv2.INTER_AREA)
    g1 = cv2.cvtColor(work_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    g2 = cv2.cvtColor(ref_resized, cv2.COLOR_RGB2GRAY).astype(np.float32)
    s1, s2 = float(g1.std()), float(g2.std())
    if s1 > 5.0 and s2 > 5.0:
        corr = float(np.mean((g1 - g1.mean()) * (g2 - g2.mean())) / (s1 * s2))
        if corr >= 0.72:
            margin = max(6, int(round(min(wh, ww) * 0.02)))
            valid_mask = np.zeros((wh, ww), dtype=np.uint8)
            valid_mask[margin : wh - margin, margin : ww - margin] = 255
            return ref_resized, valid_mask
    return None


def _detect_edge_chipping(
    rgb: np.ndarray,
    card_bounds: tuple[int, int, int, int],
    dpi: float,
) -> tuple[float, list[dict[str, Any]], np.ndarray]:
    """Inspect thin strips along all 4 physical card edges for localized chipping & whitening."""
    h, w = rgb.shape[:2]
    ox0, oy0, ox1, oy1 = card_bounds
    card = rgb[oy0:oy1, ox0:ox1]
    ch, cw = card.shape[:2]
    heatmap = np.zeros((h, w), dtype=np.float32)
    if min(ch, cw) < 60:
        return 0.0, [], heatmap

    lab = cv2.cvtColor(card, cv2.COLOR_RGB2LAB).astype(np.float32)
    chroma = np.hypot(lab[:, :, 1] - 128.0, lab[:, :, 2] - 128.0)

    # Inspect outermost ~0.6 mm physical edge strip (3..7 px at working resolution) vs adjacent
    # intact inward border strip (~0.6..1.6 mm), comparing medians so textured woodgrain/foil
    # borders cancel out while real edge chipping & exposed bare cardboard spike cleanly.
    strip_d = max(3, min(7, int(round(0.60 / 25.4 * dpi))))
    skip_end = max(8, int(round(min(ch, cw) * 0.06)))
    ref_gap = 2
    ref_d = max(6, strip_d + 2)

    defects: list[dict[str, Any]] = []
    side_scores: list[float] = []

    sides_spec = [
        ("left", True, False),
        ("right", True, True),
        ("top", False, False),
        ("bottom", False, True),
    ]

    for side, vertical, flip in sides_spec:
        if vertical:
            if cw < strip_d + ref_gap + ref_d + 10 or ch <= 2 * skip_end + 10:
                continue
            L_view = lab[skip_end : ch - skip_end, ::-1 if flip else 1, 0]
            C_view = chroma[skip_end : ch - skip_end, ::-1 if flip else 1]
            # Axis 0 is along-edge length, axis 1 is inward depth
        else:
            if ch < strip_d + ref_gap + ref_d + 10 or cw <= 2 * skip_end + 10:
                continue
            L_view = lab[::-1 if flip else 1, skip_end : cw - skip_end, 0].T
            C_view = chroma[::-1 if flip else 1, skip_end : cw - skip_end].T

        # Skip pixel 0 (1px cut-edge highlight/shadow seam on sheet-fed scans)
        edge_L = L_view[:, 1 : 1 + strip_d]
        inner_L = L_view[:, 1 + strip_d + ref_gap : 1 + strip_d + ref_gap + ref_d]
        edge_C = C_view[:, 1 : 1 + strip_d]
        inner_C = C_view[:, 1 + strip_d + ref_gap : 1 + strip_d + ref_gap + ref_d]
        if edge_L.size == 0 or inner_L.size == 0:
            continue

        # Compare physical edge median against adjacent inward border median at the SAME coordinate
        # along the edge (cancels woodgrain streaks, metallic gradients, and two-colour borders!).
        e_L = np.median(edge_L, axis=1)
        i_L = np.median(inner_L, axis=1)
        e_C = np.median(edge_C, axis=1)
        i_C = np.median(inner_C, axis=1)
        diff_L = e_L - i_L

        # Adaptive texture floor from the inner border's own inherent grain noise
        inner_noise = float(np.median(np.std(inner_L, axis=1)))
        base_thresh = max(16.0, 12.0 + 1.4 * inner_noise)

        # Exposed cardboard whitening only applies on dark or coloured borders (a bright white/cream
        # border cannot whiten; a uniform 100%-span lift there is scanner edge glare/backing!).
        is_dark_or_coloured = (float(np.median(i_L)) < 195.0) or (float(np.median(i_C)) > 22.0)
        if is_dark_or_coloured:
            whitening = np.maximum(0.0, diff_L - base_thresh) * np.where(e_C <= i_C + 12.0, 1.0, 0.45)
        else:
            whitening = np.zeros_like(diff_L)

        # Localized chipping spikes computed on diff_L relative to its along-edge median (so steady
        # woodgrain/gradient variation or uniform edge-wide glare does not register as chipping!)
        k_med = max(11, int(round(len(diff_L) * 0.08)) | 1)
        k_med = min(k_med, max(3, (len(diff_L) // 2) | 1))
        diff_shifted = np.clip(np.round(diff_L * 0.5 + 128.0), 0, 255).astype(np.uint8).reshape(-1, 1)
        diff_med = (cv2.medianBlur(diff_shifted, k_med).ravel().astype(np.float32) - 128.0) * 2.0
        local_spike = np.maximum(0.0, np.abs(diff_L - diff_med) - (base_thresh + 6.0))

        # Guard against scanning into the inner picture or uniform edge-wide scanner lip glare
        if float(np.median(np.abs(diff_L))) > 30.0 or float((whitening > 0).mean()) > 0.85:
            chip_signal = local_spike
        else:
            chip_signal = np.maximum(whitening, 0.85 * local_spike)

        chip_norm = np.clip(chip_signal / 42.0, 0.0, 1.0)
        chip_hits = chip_norm >= 0.35
        hit_fraction = float(chip_hits.mean())
        peak_val = float(chip_norm.max()) if len(chip_norm) else 0.0
        side_score = float(np.clip(hit_fraction * 2.2 + max(0.0, peak_val - 0.35) * 0.35 * (hit_fraction > 0.015),
                                   0.0, 1.0))
        side_scores.append(side_score)

        # Paint edge chipping energy onto heatmap and emit contiguous chipped segments
        if chip_hits.any():
            # Find contiguous runs of chipped edge positions
            padded = np.concatenate([[False], chip_hits, [False]])
            starts = np.flatnonzero(padded[1:] & ~padded[:-1])
            ends = np.flatnonzero(~padded[1:] & padded[:-1])
            # Merge nearby runs within 12 pixels along edge
            merged: list[tuple[int, int]] = []
            for st, en in zip(starts, ends, strict=True):
                if merged and st - merged[-1][1] <= 12:
                    merged[-1] = (merged[-1][0], int(en))
                else:
                    merged.append((int(st), int(en)))

            for st, en in merged:
                run_len = en - st
                if run_len < 4:
                    continue
                seg_peak = float(chip_norm[st:en].max())
                seg_mean = float(chip_norm[st:en].mean())
                if seg_mean < 0.38:
                    continue
                seg_energy = np.clip(chip_norm[st:en], 0.0, 1.0)
                if vertical:
                    y_a, y_b = oy0 + skip_end + st, oy0 + skip_end + en
                    x_a = ox0 if not flip else max(ox0, ox1 - strip_d - 2)
                    x_b = min(ox1, ox0 + strip_d + 2) if not flip else ox1
                    heatmap[y_a:y_b, x_a:x_b] = np.maximum(heatmap[y_a:y_b, x_a:x_b], seg_energy[:, None])
                    bbox = _norm_bbox(x_a, y_a, max(4, x_b - x_a), max(4, y_b - y_a), w, h)
                else:
                    x_a, x_b = ox0 + skip_end + st, ox0 + skip_end + en
                    y_a = oy0 if not flip else max(oy0, oy1 - strip_d - 2)
                    y_b = min(oy1, oy0 + strip_d + 2) if not flip else oy1
                    heatmap[y_a:y_b, x_a:x_b] = np.maximum(heatmap[y_a:y_b, x_a:x_b], seg_energy[None, :])
                    bbox = _norm_bbox(x_a, y_a, max(4, x_b - x_a), max(4, y_b - y_a), w, h)

                sev_val = float(np.clip(0.55 * seg_peak + 0.45 * min(1.0, run_len / (0.18 * len(e_L))), 0.0, 1.0))
                if sev_val >= 0.30 and (run_len >= max(6, int(0.018 * len(e_L))) or seg_peak >= 0.65):
                    span_pct = run_len / len(e_L) * 100.0
                    defects.append({
                        "type": "edge_chipping",
                        "severity": _severity_label(sev_val),
                        "confidence": round(float(np.clip(0.55 + 0.40 * seg_mean, 0.50, 0.95)), 3),
                        "bbox": bbox,
                        "summary": f"Edge chipping / whitening along {side} edge ({span_pct:.0f}% span)",
                        "_rank": sev_val,
                    })

    edge_chip_score = float(np.clip(max(side_scores, default=0.0), 0.0, 1.0))
    defects.sort(key=lambda d: d["_rank"], reverse=True)
    return edge_chip_score, defects[:4], heatmap


def _detect_creases_standalone(
    work_rgb: np.ndarray,
    inner_box_work: tuple[int, int, int, int] | None,
) -> tuple[float, list[dict[str, Any]], np.ndarray]:
    """Detect interior & corner-diagonal creases using CLAHE + thin-ridge morphology + HoughLinesP.

    Carefully rejects straight border frame lines, printed step edges, and short text strokes by
    verifying bilateral ridge polarity perpendicular to each candidate segment.
    """
    h, w = work_rgb.shape[:2]
    heatmap = np.zeros((h, w), dtype=np.float32)
    if min(h, w) < 60:
        return 0.0, [], heatmap

    # Light halftone-suppressing blur before luminance CLAHE
    smooth_rgb = cv2.GaussianBlur(work_rgb, (3, 3), 0.7)
    lab_smooth = cv2.cvtColor(smooth_rgb, cv2.COLOR_RGB2LAB)
    L_u8 = lab_smooth[:, :, 0]
    chroma_f = np.hypot(lab_smooth[:, :, 1].astype(np.float32) - 128.0, lab_smooth[:, :, 2].astype(np.float32) - 128.0)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    L_enh = clahe.apply(L_u8)
    L_f = L_enh.astype(np.float32)

    # Narrow morphological top-hat (bright paper-crack creases) & black-hat (dark fold lines).
    # Keeping kernel radius tight (5..7px) isolates genuine thin paper creases (1..4px wide)
    # without lighting up thicker photographic elements (bats, sleeves, jersey stripes, stadium beams).
    k_ridge = 5 if min(h, w) < 620 else 7
    struct = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_ridge, k_ridge))
    tophat = cv2.morphologyEx(L_enh, cv2.MORPH_TOPHAT, struct).astype(np.float32)
    blackhat = cv2.morphologyEx(L_enh, cv2.MORPH_BLACKHAT, struct).astype(np.float32)
    ridge = np.maximum(tophat, blackhat)

    # Mask out outer physical card edge (2.5%) and detected inner frame lines (±10px) so straight
    # printed border/frame pinstripes are never mistaken for creases.
    valid = np.ones((h, w), dtype=np.uint8)
    edge_m = max(6, int(round(min(h, w) * 0.025)))
    valid[:edge_m, :] = 0
    valid[-edge_m:, :] = 0
    valid[:, :edge_m] = 0
    valid[:, -edge_m:] = 0

    if inner_box_work is not None:
        ix0, iy0, ix1, iy1 = inner_box_work
        fm = max(8, int(round(min(h, w) * 0.016)))
        valid[max(0, iy0 - fm) : min(h, iy0 + fm + 1), max(0, ix0 - fm) : min(w, ix1 + fm + 1)] = 0
        valid[max(0, iy1 - fm) : min(h, iy1 + fm + 1), max(0, ix0 - fm) : min(w, ix1 + fm + 1)] = 0
        valid[max(0, iy0 - fm) : min(h, iy1 + fm + 1), max(0, ix0 - fm) : min(w, ix0 + fm + 1)] = 0
        valid[max(0, iy0 - fm) : min(h, iy1 + fm + 1), max(0, ix1 - fm) : min(w, ix1 + fm + 1)] = 0

    ridge_masked = ridge * valid
    positive_vals = ridge_masked[ridge_masked > 0]
    if positive_vals.size == 0:
        return 0.0, [], heatmap

    # Threshold ridge image cleanly for Hough line extraction
    med_r = float(np.median(positive_vals))
    mad_r = float(np.median(np.abs(positive_vals - med_r))) + 1e-3
    ridge_thresh = max(28.0, med_r + 5.5 * mad_r)
    binary = ((ridge_masked >= ridge_thresh).astype(np.uint8)) * 255
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2, 2)))

    min_len = max(48, int(round(min(h, w) * 0.145)))
    max_gap = max(5, int(round(min(h, w) * 0.018)))
    lines = cv2.HoughLinesP(binary, rho=1.0, theta=np.pi / 180.0, threshold=max(30, int(min_len * 0.62)),
                            minLineLength=min_len, maxLineGap=max_gap)
    if lines is None:
        return 0.0, [], heatmap

    # Verify each candidate line with a strict bilateral perpendicular ridge check!
    candidates: list[dict[str, Any]] = []
    perp_offset = max(3.5, min(6.0, min(h, w) * 0.0085))
    far_offset = perp_offset * 2.2

    for seg in lines.reshape(-1, 4):
        x1, y1, x2, y2 = (float(seg[0]), float(seg[1]), float(seg[2]), float(seg[3]))
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < min_len:
            continue

        angle_deg = abs(math.degrees(math.atan2(dy, dx))) % 180.0
        axis_dist = min(angle_deg, abs(90.0 - angle_deg), 180.0 - angle_deg)
        is_diagonal = axis_dist >= 6.0

        mx, my = 0.5 * (x1 + x2) / max(1, w), 0.5 * (y1 + y2) / max(1, h)
        if not is_diagonal:
            is_horiz = angle_deg <= 6.0 or angle_deg >= 174.0
            if is_horiz and not (0.24 <= my <= 0.76):
                continue
            if not is_horiz and not (0.20 <= mx <= 0.80):
                continue
            if length < min(h, w) * 0.30:
                continue

        n_samples = max(24, int(round(length / 2.0)))
        ts = np.linspace(0.0, 1.0, n_samples)
        xs = x1 + ts * dx
        ys = y1 + ts * dy
        nx, ny = -dy / length, dx / length  # unit perpendicular

        def _bilinear(arr: np.ndarray, px: np.ndarray, py: np.ndarray) -> np.ndarray:
            ix = np.clip(np.round(px).astype(int), 0, w - 1)
            iy = np.clip(np.round(py).astype(int), 0, h - 1)
            return arr[iy, ix]

        on_line = _bilinear(L_f, xs, ys)
        side_a = _bilinear(L_f, xs + nx * perp_offset, ys + ny * perp_offset)
        side_b = _bilinear(L_f, xs - nx * perp_offset, ys - ny * perp_offset)
        far_a = _bilinear(L_f, xs + nx * far_offset, ys + ny * far_offset)
        far_b = _bilinear(L_f, xs - nx * far_offset, ys - ny * far_offset)
        on_ridge = _bilinear(ridge_masked, xs, ys)
        on_chroma = _bilinear(chroma_f, xs, ys)

        bright_bilat = np.minimum(on_line - side_a, on_line - side_b)
        dark_bilat = np.minimum(side_a - on_line, side_b - on_line)

        bright_frac = float((bright_bilat >= 18.0).mean())
        dark_frac = float((dark_bilat >= 18.0).mean())
        is_bright_crease = bright_frac >= dark_frac
        best_frac = max(bright_frac, dark_frac)
        bilat_vals = bright_bilat if is_bright_crease else dark_bilat
        bilat_med = float(np.median(bilat_vals))
        ridge_frac = float((on_ridge >= ridge_thresh * 0.80).mean())

        min_frac = 0.68 if is_diagonal else 0.80
        min_bilat = 24.0 if is_diagonal else 28.0
        if best_frac < min_frac or bilat_med < min_bilat or ridge_frac < 0.68:
            continue

        # A real crease crack/fold cuts across consistent card surface: reject printed graphic
        # contours where the two sides differ wildly or where high-frequency busy photo edges sit
        # right next to the line.
        side_diff_med = float(np.median(np.abs(side_a - side_b)))
        max_side_diff = min(22.0, bilat_med * 0.65) if is_diagonal else min(12.0, bilat_med * 0.45)
        if side_diff_med > max_side_diff:
            continue
        # Reject busy photographic textures (bats/arms/collars/folds in jerseys have rapidly
        # fluctuating perpendicular surroundings along the line).
        surround_chaos = float(np.median(np.abs(side_a - far_a) + np.abs(side_b - far_b))) * 0.5
        if surround_chaos > max(16.0, bilat_med * 0.42):
            continue
        # Bright paper-crack creases expose neutral white/grey paper fibre, not vivid coloured ink!
        if is_bright_crease and float(np.median(on_chroma)) > 36.0:
            continue

        # Score crease strength from length, bilateral prominence, and continuity
        len_norm = min(1.0, length / (0.35 * min(h, w)))
        contrast_norm = min(1.0, bilat_med / 48.0)
        strength = float(np.clip(0.42 * len_norm + 0.38 * contrast_norm + 0.20 * best_frac, 0.0, 1.0))
        candidates.append({
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "length": length,
            "angle": angle_deg,
            "is_diagonal": is_diagonal,
            "strength": strength,
            "confidence": float(np.clip(0.55 + 0.30 * best_frac + 0.15 * contrast_norm, 0.55, 0.97)),
        })

    if not candidates:
        return 0.0, [], heatmap

    # Cluster nearby / collinear segments into unified creases
    candidates.sort(key=lambda c: c["strength"], reverse=True)
    merged_creases: list[dict[str, Any]] = []
    for cand in candidates:
        cx, cy = 0.5 * (cand["x1"] + cand["x2"]), 0.5 * (cand["y1"] + cand["y2"])
        absorbed = False
        for grp in merged_creases:
            angle_delta = abs(cand["angle"] - grp["angle"])
            angle_delta = min(angle_delta, 180.0 - angle_delta)
            gx = 0.5 * (grp["min_x"] + grp["max_x"])
            gy = 0.5 * (grp["min_y"] + grp["max_y"])
            if angle_delta <= 14.0 and math.hypot(cx - gx, cy - gy) <= min(h, w) * 0.20:
                grp["min_x"] = min(grp["min_x"], cand["x1"], cand["x2"])
                grp["max_x"] = max(grp["max_x"], cand["x1"], cand["x2"])
                grp["min_y"] = min(grp["min_y"], cand["y1"], cand["y2"])
                grp["max_y"] = max(grp["max_y"], cand["y1"], cand["y2"])
                grp["strength"] = max(grp["strength"], cand["strength"])
                grp["confidence"] = max(grp["confidence"], cand["confidence"])
                grp["segments"].append(cand)
                absorbed = True
                break
        if not absorbed:
            merged_creases.append({
                "min_x": min(cand["x1"], cand["x2"]),
                "max_x": max(cand["x1"], cand["x2"]),
                "min_y": min(cand["y1"], cand["y2"]),
                "max_y": max(cand["y1"], cand["y2"]),
                "angle": cand["angle"],
                "is_diagonal": cand["is_diagonal"],
                "strength": cand["strength"],
                "confidence": cand["confidence"],
                "segments": [cand],
            })

    defects: list[dict[str, Any]] = []
    thickness = max(4, int(round(min(h, w) * 0.012)))
    for grp in merged_creases[:5]:
        for seg in grp["segments"]:
            cv2.line(
                heatmap,
                (int(round(seg["x1"])), int(round(seg["y1"]))),
                (int(round(seg["x2"])), int(round(seg["y2"]))),
                color=float(min(1.0, grp["strength"] * 1.15)),
                thickness=thickness,
                lineType=cv2.LINE_AA,
            )
        pad = 6.0
        bx = grp["min_x"] - pad
        by = grp["min_y"] - pad
        bw = (grp["max_x"] - grp["min_x"]) + 2 * pad
        bh = (grp["max_y"] - grp["min_y"]) + 2 * pad
        span_pct = math.hypot(grp["max_x"] - grp["min_x"], grp["max_y"] - grp["min_y"]) / max(1, min(h, w)) * 100.0
        loc = _quadrant_label((bx + 0.5 * bw) / max(1, w), (by + 0.5 * bh) / max(1, h))
        kind_desc = "diagonal crease" if grp["is_diagonal"] else "interior crease/fold"
        defects.append({
            "type": "crease",
            "severity": _severity_label(grp["strength"]),
            "confidence": round(grp["confidence"], 3),
            "bbox": _norm_bbox(bx, by, bw, bh, w, h),
            "summary": f"Detected {kind_desc} in {loc} (~{span_pct:.0f}% card width)",
            "_rank": grp["strength"],
        })

    heatmap = cv2.GaussianBlur(heatmap, (0, 0), sigmaX=max(2.0, min(h, w) * 0.008))
    top_strength = max(g["strength"] for g in merged_creases)
    multi_bonus = min(0.25, 0.12 * (len(merged_creases) - 1))
    crease_score = float(np.clip(top_strength + multi_bonus, 0.0, 1.0))
    return crease_score, defects, np.clip(heatmap, 0.0, 1.0)


def _detect_stains_and_spots_standalone(
    work_rgb: np.ndarray,
    inner_box_work: tuple[int, int, int, int] | None,
) -> tuple[float, list[dict[str, Any]], np.ndarray]:
    """Detect localized wax stains, ink/dirt blotches, and print snow/fish-eyes on a single card.

    Uses LAB chromaticity (``a*``, ``b*``) and luminance ``L*`` minus multi-scale local median
    backgrounds, gated by an annular-surround smoothness check so normal printed graphics are not
    flagged as stains while true stains/spots on borders or smooth regions are cleanly isolated.
    """
    h, w = work_rgb.shape[:2]
    heatmap = np.zeros((h, w), dtype=np.float32)
    if min(h, w) < 60:
        return 0.0, [], heatmap

    smooth_rgb = cv2.GaussianBlur(work_rgb, (3, 3), 0.7)
    lab = cv2.cvtColor(smooth_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

    # Multi-scale local background median subtraction:
    # - Small scale (k=15): catches small print snow, fish-eyes, ink dots
    # - Large scale (downsampled 0.25x with k=19 -> effective ~75px): catches wax/dirt stain blotches
    lab_u8 = np.clip(lab, 0, 255).astype(np.uint8)
    med_small = cv2.medianBlur(lab_u8, 15).astype(np.float32)

    small_w, small_h = max(32, w // 4), max(32, h // 4)
    lab_ds = cv2.resize(lab_u8, (small_w, small_h), interpolation=cv2.INTER_AREA)
    k_large = min(25, max(13, (min(small_w, small_h) // 6) | 1))
    med_large_ds = cv2.medianBlur(lab_ds, k_large)
    med_large = cv2.resize(med_large_ds, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)

    # Exclude outermost 2.2% cut edge so shadow/backing slivers don't register as stains
    valid = np.ones((h, w), dtype=np.uint8)
    em = max(5, int(round(min(h, w) * 0.022)))
    valid[:em, :] = 0
    valid[-em:, :] = 0
    valid[:, :em] = 0
    valid[:, -em:] = 0

    # Also build border-region mask if inner_box was found
    border_mask = np.zeros((h, w), dtype=bool)
    if inner_box_work is not None:
        ix0, iy0, ix1, iy1 = inner_box_work
        pad_f = max(4, int(round(min(h, w) * 0.01)))
        border_mask[:] = True
        border_mask[max(0, iy0 - pad_f) : min(h, iy1 + pad_f), max(0, ix0 - pad_f) : min(w, ix1 + pad_f)] = False
        border_mask &= valid > 0

    defects: list[dict[str, Any]] = []
    area_total = float(h * w)

    # --- A. Larger stain / wax / ink blotch detection (large-scale median residual) ---
    dL_lg = lab[:, :, 0] - med_large[:, :, 0]
    da_lg = lab[:, :, 1] - med_large[:, :, 1]
    db_lg = lab[:, :, 2] - med_large[:, :, 2]
    chroma_lg = np.hypot(da_lg, db_lg)

    # Wax stain signature (yellowish-warm shift db > 0, mild darkening) OR dark ink/dirt blotch
    wax_score_px = np.maximum(0.0, db_lg - 10.0) * 1.35 + np.maximum(0.0, -dL_lg - 6.0) * 0.55
    dark_blotch_px = np.maximum(0.0, -dL_lg - 24.0) * 1.1 + 0.4 * chroma_lg
    stain_px = np.maximum(wax_score_px, dark_blotch_px) * valid

    # Smooth slightly to coalesce blotch cores
    stain_smooth = cv2.GaussianBlur(stain_px, (5, 5), 1.2)
    blotch_bin = ((stain_smooth >= 22.0).astype(np.uint8)) * 255
    blotch_bin = cv2.morphologyEx(blotch_bin, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    blotch_bin = cv2.morphologyEx(blotch_bin, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))

    # Local texture map to distinguish smooth surround (real stain on quiet surface) vs busy artwork
    L_blur = cv2.GaussianBlur(lab[:, :, 0], (9, 9), 2.0)
    local_tex = cv2.GaussianBlur(np.abs(lab[:, :, 0] - L_blur), (11, 11), 2.5)
    grad_x = cv2.Sobel(lab[:, :, 0], cv2.CV_32F, 1, 0, ksize=3)
    grad_y = cv2.Sobel(lab[:, :, 0], cv2.CV_32F, 0, 1, ksize=3)
    grad_mag = np.hypot(grad_x, grad_y)

    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(blotch_bin, connectivity=8)
    stain_strengths: list[float] = []

    for lbl in range(1, num_labels):
        bx = int(stats[lbl, cv2.CC_STAT_LEFT])
        by = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        area_frac = area / area_total
        # Ignore tiny specs (handled by print-spot pass) and huge regions (> 9% is printed graphic/photo)
        if area < max(45, int(0.00025 * area_total)) or area_frac > 0.09:
            continue
        aspect = max(bw, bh) / max(1.0, float(min(bw, bh)))
        if aspect > 5.0:
            continue  # Long straight graphic bar, not a blotch stain

        comp_mask = labels == lbl
        # Build surrounding annular ring (dilate by radius r_ring, subtract dilated core)
        r_ring = max(8, min(22, int(round(math.sqrt(area) * 0.45))))
        k_out = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_ring + 1, 2 * r_ring + 1))
        k_in = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        comp_u8 = comp_mask.astype(np.uint8)
        ring = (cv2.dilate(comp_u8, k_out) > 0) & ~(cv2.dilate(comp_u8, k_in) > 0) & (valid > 0)
        if int(ring.sum()) < 40:
            continue

        in_border = float(border_mask[comp_mask].mean()) >= 0.55 if inner_box_work is not None else False
        # Measure surround smoothness and true contrast of blob against its immediate ring
        ring_tex = float(np.median(local_tex[ring]))
        ring_L_std = float(np.std(lab[:, :, 0][ring]))
        ring_ab_std = float(np.hypot(np.std(lab[:, :, 1][ring]), np.std(lab[:, :, 2][ring])))

        blob_lab = np.median(lab[comp_mask], axis=0)
        ring_lab = np.median(lab[ring], axis=0)
        blob_dL = float(blob_lab[0] - ring_lab[0])
        blob_db = float(blob_lab[2] - ring_lab[2])
        blob_dist = float(np.linalg.norm((blob_lab - ring_lab) * np.array([1.0, 1.3, 1.3])))

        if blob_dist < 18.0:
            continue

        # Check perimeter edge crispness & internal uniformity: printed graphics/logos/text have
        # razor-sharp high-gradient ink edges and high internal texture, while translucent wax/water
        # stains or dirt blotches sit on smooth surroundings with softer edges or uniform interior.
        perim = (cv2.dilate(comp_u8, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))) > 0) & ~comp_mask
        perim_grad = float(np.median(grad_mag[perim])) if int(perim.sum()) > 5 else 99.0
        blob_internal_tex = float(np.median(local_tex[comp_mask]))
        blob_L_std = float(np.std(lab[:, :, 0][comp_mask]))
        edge_sharpness = perim_grad / max(10.0, blob_dist)

        is_wax = blob_db >= 12.0 and (-50.0 <= blob_dL <= 6.0)
        is_dark_dirt = blob_dL <= -24.0 and abs(float(blob_lab[1] - ring_lab[1])) <= 18.0

        if not in_border:
            # Inside a card photograph without a reference, reject crisp photographic subjects
            # (dark caps, gloves, jerseys, logos, player features) by requiring a very smooth
            # surrounding annulus AND stain-like translucent/uniform blob characteristics.
            if ring_tex > 5.5 or ring_L_std > 13.0 or ring_ab_std > 9.0:
                continue
            if not (is_wax or is_dark_dirt):
                continue
            if blob_internal_tex > 9.5 or blob_L_std > 26.0:
                continue
            # Wax stains have feathered edges or sit on ultra-smooth fields; dark dirt blotches
            # inside a photo require an ultra-quiet uniform surround (e.g. clean sky/panel).
            if is_wax:
                if edge_sharpness > 2.4 and ring_L_std > 6.0:
                    continue
            else:
                if ring_tex > 3.5 or ring_L_std > 7.5 or ring_ab_std > 5.5:
                    continue
                if edge_sharpness > 2.6:
                    continue
        else:
            # On the border band, reject crisp printed team headers, corner emblems & player text
            # (which have high edge sharpness and high internal texture/variance).
            if ring_tex > 12.0 or blob_internal_tex > 12.0 or blob_L_std > 28.0:
                continue
            if not (is_wax or is_dark_dirt):
                continue
            # Printed border text/badges usually have sharp ink edges (edge_sharpness > 2.5) and
            # very high dark contrast (-dL > 65); keep soft wax stains and localized border smudges.
            if edge_sharpness > 2.4 and blob_dL < -55.0 and not is_wax:
                continue

        # Valid stain/blotch!
        strength = float(np.clip((blob_dist - 14.0) / 48.0 * 0.65 + min(1.0, area_frac / 0.015) * 0.35, 0.25, 1.0))
        stain_strengths.append(strength)
        blob_heat = np.clip((stain_smooth * comp_mask) / 55.0, 0.0, 1.0)
        heatmap = np.maximum(heatmap, np.maximum(blob_heat, comp_mask.astype(np.float32) * strength * 0.85))

        cx, cy = float(centroids[lbl][0]) / w, float(centroids[lbl][1]) / h
        loc = _quadrant_label(cx, cy)
        stain_kind = "wax stain" if (blob_db >= 10.0 and blob_dL > -30.0) else "dark stain / ink blotch"
        where = f"{loc} border" if in_border else loc
        defects.append({
            "type": "stain",
            "severity": _severity_label(strength),
            "confidence": round(float(np.clip(0.58 + 0.35 * strength, 0.55, 0.96)), 3),
            "bbox": _norm_bbox(bx, by, bw, bh, w, h),
            "summary": f"Localized {stain_kind} in {where} ({area_frac * 100:.2f}% area)",
            "_rank": strength,
        })

    # --- B. Small print-spot / fish-eye / white print-snow detection (small-scale median residual) ---
    dL_sm = lab[:, :, 0] - med_small[:, :, 0]
    chroma_px = np.hypot(lab[:, :, 1] - 128.0, lab[:, :, 2] - 128.0)
    snow_mask = ((dL_sm >= 42.0) & (chroma_px <= 14.0) & (med_small[:, :, 0] <= 185.0) & (valid > 0)).astype(np.uint8)
    n_sp, sp_labels, sp_stats, _ = cv2.connectedComponentsWithStats(snow_mask, connectivity=8)
    spot_boxes: list[tuple[int, int, int, int, float]] = []
    for lbl in range(1, n_sp):
        area = int(sp_stats[lbl, cv2.CC_STAT_AREA])
        if not (12 <= area <= 140):
            continue
        bx = int(sp_stats[lbl, cv2.CC_STAT_LEFT])
        by = int(sp_stats[lbl, cv2.CC_STAT_TOP])
        bw = int(sp_stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(sp_stats[lbl, cv2.CC_STAT_HEIGHT])
        if max(bw, bh) / max(1.0, float(min(bw, bh))) > 1.65:
            continue
        # Print fish-eyes are compact circular dots (reject thin white text glyphs & stadium specs)
        fill = area / max(1.0, float(bw * bh))
        if fill < 0.58:
            continue
        # Must sit on an ultra-smooth local surround (not sparkling crowd/jersey highlights/text!)
        pad_s = 7
        y_lo, y_hi = max(0, by - pad_s), min(h, by + bh + pad_s)
        x_lo, x_hi = max(0, bx - pad_s), min(w, bx + bw + pad_s)
        patch_tex = local_tex[y_lo:y_hi, x_lo:x_hi]
        ring_L = lab[y_lo:y_hi, x_lo:x_hi, 0][sp_labels[y_lo:y_hi, x_lo:x_hi] != lbl]
        if patch_tex.size == 0 or ring_L.size < 20:
            continue
        if float(np.median(patch_tex)) > 4.2 or float(np.std(ring_L)) > 11.0:
            continue
        peak_dL = float(dL_sm[sp_labels == lbl].max())
        spot_boxes.append((bx, by, bw, bh, peak_dL))
        heatmap[sp_labels == lbl] = np.maximum(heatmap[sp_labels == lbl], min(0.75, peak_dL / 85.0))

    # Only report print snow/fish-eyes when notable (>= 4 spots or a clear prominent fish-eye);
    # keep PSA impact calibrated (minor print snow caps at PSA 7-8, not PSA 5).
    if len(spot_boxes) >= 4 or any(bw * bh >= 45 and p >= 55.0 for _, _, bw, bh, p in spot_boxes):
        spot_strength = float(np.clip(0.14 + 0.035 * len(spot_boxes), 0.18, 0.42))
        stain_strengths.append(spot_strength)
        spot_boxes.sort(key=lambda item: item[4], reverse=True)
        bx, by, bw, bh, _ = spot_boxes[0]
        defects.append({
            "type": "print_spot",
            "severity": _severity_label(spot_strength),
            "confidence": round(float(np.clip(0.55 + 0.04 * len(spot_boxes), 0.55, 0.88)), 3),
            "bbox": _norm_bbox(bx - 3, by - 3, bw + 6, bh + 6, w, h),
            "summary": f"Detected {len(spot_boxes)} localized print snow / fish-eye spot(s)",
            "_rank": spot_strength * 0.85,
        })

    heatmap = cv2.GaussianBlur(heatmap, (0, 0), sigmaX=max(2.0, min(h, w) * 0.008))
    defects.sort(key=lambda d: d["_rank"], reverse=True)
    if not stain_strengths:
        stain_score = 0.0
    else:
        stain_score = float(np.clip(max(stain_strengths) + min(0.25, 0.10 * (len(stain_strengths) - 1)), 0.0, 1.0))
    return stain_score, defects[:6], np.clip(heatmap, 0.0, 1.0)


def _reference_surface_analysis(
    work_rgb: np.ndarray,
    ref_rgb: np.ndarray,
    card_bounds_work: tuple[int, int, int, int],
    dpi_work: float,
) -> SurfaceAnalysis | None:
    """Reference-comparison PatchCore-inspired multi-scale L1 + SSIM residual surface analysis."""
    aligned = _align_reference_for_surface(work_rgb, ref_rgb)
    if aligned is None:
        return None
    ref_warped, valid_mask = aligned
    h, w = work_rgb.shape[:2]

    # Mild blur suppresses halftone dot phase differences between two scans
    img_smooth = cv2.GaussianBlur(work_rgb, (3, 3), 0.65)
    ref_smooth = cv2.GaussianBlur(ref_warped, (3, 3), 0.65)
    img_lab = cv2.cvtColor(img_smooth, cv2.COLOR_RGB2LAB).astype(np.float32)
    ref_lab = cv2.cvtColor(ref_smooth, cv2.COLOR_RGB2LAB).astype(np.float32)

    img_lab_norm = _local_illumination_match(img_lab, ref_lab, valid_mask)

    # Shift-tolerant perceptual LAB residual (kills 1px registration jitter while keeping scratches/stains!)
    res_fine = _shift_tolerant_lab_residual(img_lab_norm, ref_lab)
    res_med = cv2.GaussianBlur(res_fine, (11, 11), 2.5)
    res_coarse = cv2.GaussianBlur(res_fine, (23, 23), 5.5)
    multi_l1 = 0.50 * res_fine + 0.30 * res_med + 0.20 * res_coarse

    # Structural dissimilarity (1 - SSIM) on luminance (computed on mildly smoothed luminance)
    ssim_dissim = _compute_local_ssim_dissimilarity(img_lab_norm[:, :, 0], ref_lab[:, :, 0])
    # Suppress micro-registration SSIM flicker where shift-tolerant L1 is tiny
    ssim_gated = ssim_dissim * np.clip((res_fine - 5.0) / 14.0, 0.0, 1.0)

    valid_f = (valid_mask > 0).astype(np.float32)
    l1_norm = np.clip((multi_l1 - 9.0) / 42.0, 0.0, 1.0)
    anomaly_map = np.clip(0.70 * l1_norm + 0.45 * ssim_gated, 0.0, 1.0) * valid_f

    # Extract connected defect regions
    valid_vals = anomaly_map[valid_mask > 0]
    med_a = float(np.median(valid_vals)) if valid_vals.size else 0.0
    mad_a = float(np.median(np.abs(valid_vals - med_a))) if valid_vals.size else 0.0
    p90_a = float(np.percentile(valid_vals, 90)) if valid_vals.size else 0.0
    thresh = max(0.32, min(0.55, med_a + 6.0 * mad_a + 0.14))

    # If the reference copy disagrees globally (e.g., vintage print-plate / halftone / centering
    # registration shift between two separate press sheets), fall back cleanly to standalone CV
    # rather than emitting false creases and stains across the entire card.
    if p90_a > 0.14 or (valid_vals.size > 0 and float((valid_vals >= thresh).mean()) > 0.05):
        return None

    defect_bin = ((anomaly_map >= thresh).astype(np.uint8)) * 255
    defect_bin = cv2.morphologyEx(defect_bin, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))

    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(defect_bin, connectivity=8)
    defects: list[dict[str, Any]] = []
    crease_vals: list[float] = []
    stain_vals: list[float] = []
    area_total = float(h * w)

    for lbl in range(1, num_labels):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        bx = int(stats[lbl, cv2.CC_STAT_LEFT])
        by = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        if area < max(16, int(0.00010 * area_total)):
            continue

        comp = labels == lbl
        peak = float(anomaly_map[comp].max())
        mean_a = float(anomaly_map[comp].mean())
        if peak < 0.36:
            continue

        # Measure geometry via minAreaRect (handles diagonal scratches/creases cleanly!)
        ys_c, xs_c = np.nonzero(comp)
        pts = np.stack([xs_c, ys_c], axis=1).astype(np.float32)
        rect = cv2.minAreaRect(pts)
        short_s, long_s = sorted((float(rect[1][0]), float(rect[1][1])))
        elongation = long_s / max(1.0, short_s)

        delta_lab = img_lab_norm[comp] - ref_lab[comp]
        mean_dL = float(np.median(delta_lab[:, 0]))
        mean_db = float(np.median(delta_lab[:, 2]))
        area_frac = area / area_total

        loc = _quadrant_label(float(centroids[lbl][0]) / w, float(centroids[lbl][1]) / h)

        if elongation >= 3.8 and long_s >= min(h, w) * 0.055:
            if long_s >= min(h, w) * 0.16:
                dtype = "crease"
                desc = f"Linear crease/fold residual in {loc} (~{long_s / min(h, w) * 100:.0f}% span)"
            else:
                dtype = "scratch"
                desc = f"Surface scratch residual in {loc} (~{long_s / min(h, w) * 100:.0f}% span)"
            strength = float(np.clip(0.55 * peak + 0.25 * mean_a + 0.25 * min(1.0, long_s / (0.28 * min(h, w))),
                                     0.28, 1.0))
            crease_vals.append(strength)
        elif mean_dL >= 20.0 and area_frac <= 0.003:
            dtype = "print_spot"
            desc = f"Bright print spot / fish-eye in {loc}"
            strength = float(np.clip(0.65 * peak + 0.35 * mean_a, 0.25, 0.85))
            stain_vals.append(strength)
        elif mean_dL >= 22.0 and area_frac > 0.003:
            dtype = "paper_loss"
            desc = f"Possible paper loss / bright scuff in {loc} ({area_frac * 100:.2f}% area)"
            strength = float(np.clip(0.55 * peak + 0.45 * min(1.0, area_frac / 0.015), 0.35, 1.0))
            stain_vals.append(strength)
        elif mean_db >= 8.0 or mean_dL <= -14.0:
            dtype = "stain"
            desc = f"Stain / ink mark in {loc} ({area_frac * 100:.2f}% area)"
            strength = float(np.clip(0.55 * peak + 0.45 * min(1.0, area_frac / 0.012), 0.30, 1.0))
            stain_vals.append(strength)
        else:
            dtype = "surface_anomaly"
            desc = f"Localized surface anomaly in {loc} ({area_frac * 100:.2f}% area)"
            strength = float(np.clip(0.60 * peak + 0.40 * mean_a, 0.25, 0.95))
            stain_vals.append(strength)

        defects.append({
            "type": dtype,
            "severity": _severity_label(strength),
            "confidence": round(float(np.clip(0.60 + 0.36 * peak, 0.58, 0.98)), 3),
            "bbox": _norm_bbox(bx - 3, by - 3, bw + 6, bh + 6, w, h),
            "summary": desc,
            "_rank": strength,
        })

    edge_chip_score, edge_defects, edge_heat = _detect_edge_chipping(work_rgb, card_bounds_work, dpi_work)
    combined_heat = np.maximum(anomaly_map, edge_heat * 0.85)
    combined_heat = cv2.GaussianBlur(combined_heat, (0, 0), sigmaX=max(1.5, min(h, w) * 0.005))

    crease_score = float(np.clip(max(crease_vals, default=0.0) + min(0.20, 0.10 * max(0, len(crease_vals) - 1)),
                                 0.0, 1.0))
    stain_score = float(np.clip(max(stain_vals, default=0.0) + min(0.20, 0.08 * max(0, len(stain_vals) - 1)),
                                0.0, 1.0))
    all_defects = sorted(defects + edge_defects, key=lambda d: d["_rank"], reverse=True)[:8]
    clean_defects = [{k: v for k, v in d.items() if k != "_rank"} for d in all_defects]

    surface_score, grade_cap, summary = _calibrate_surface_scores(
        crease_score, stain_score, edge_chip_score, clean_defects, mode="reference_diff"
    )
    return SurfaceAnalysis(
        surface_score=surface_score,
        surface_grade_cap=grade_cap,
        crease_score=crease_score,
        stain_score=stain_score,
        edge_chip_score=edge_chip_score,
        mode="reference_diff",
        defects=clean_defects,
        summary=summary,
        heatmap=np.clip(combined_heat, 0.0, 1.0).astype(np.float32),
    )


def _calibrate_surface_scores(
    crease_score: float,
    stain_score: float,
    edge_chip_score: float,
    defects: list[dict[str, Any]],
    mode: str,
) -> tuple[float, int, str]:
    """Convert sub-scores into PSA-calibrated ``surface_score`` (1..10), ``grade_cap`` (4..10), summary."""
    # PSA-calibrated grade caps per defect family
    cap = MAX_GRADE_CAP

    # Creases are penalized most harshly by PSA (hairline crease <= 6, clear crease 4-5)
    if crease_score >= 0.72:
        cap = min(cap, 4)
    elif crease_score >= 0.45:
        cap = min(cap, 5)
    elif crease_score >= 0.25:
        cap = min(cap, 6)
    elif crease_score >= 0.12:
        cap = min(cap, 8)

    # Stains, wax marks, ink, scratches, paper loss
    if stain_score >= 0.72:
        cap = min(cap, 5)
    elif stain_score >= 0.45:
        cap = min(cap, 6)
    elif stain_score >= 0.25:
        cap = min(cap, 7)
    elif stain_score >= 0.12:
        cap = min(cap, 8)

    # Edge chipping / whitening
    if edge_chip_score >= 0.65:
        cap = min(cap, 5)
    elif edge_chip_score >= 0.42:
        cap = min(cap, 6)
    elif edge_chip_score >= 0.25:
        cap = min(cap, 7)
    elif edge_chip_score >= 0.14:
        cap = min(cap, 8)
    elif edge_chip_score >= 0.08:
        cap = min(cap, 9)

    # Continuous PSA-aligned score (1.0..10.0)
    penalty = 5.4 * crease_score + 4.0 * stain_score + 2.8 * edge_chip_score
    if len(defects) > 2:
        penalty += min(1.2, 0.25 * (len(defects) - 2))
    surface_score = float(np.clip(10.0 - penalty, 1.0, 10.0))

    # Keep grade cap consistent with continuous score
    cap = int(max(MIN_GRADE_CAP, min(cap, math.ceil(surface_score + 0.4))))

    if not defects and surface_score >= 8.8:
        mode_tag = "reference comparison" if mode == "reference_diff" else "standalone CV"
        summary = f"Clean surface ({mode_tag}) — no notable creases, stains, or edge chipping detected."
    else:
        counts: dict[str, int] = {}
        for d in defects:
            counts[d["type"]] = counts.get(d["type"], 0) + 1
        parts = [f"{cnt} {dtype.replace('_', ' ')}" + ("s" if cnt > 1 else "") for dtype, cnt in counts.items()]
        detail = ", ".join(parts) if parts else "minor surface wear"
        summary = f"Detected {detail} (surface {surface_score:.1f}/10, PSA cap {cap})."
    return round(surface_score, 2), cap, summary


def detect_surface_anomalies(
    image: Image.Image,
    reference: Image.Image | None = None,
    dpi: float = 300.0,
) -> SurfaceAnalysis:
    """Detect surface defects (creases, stains, scratches, print spots, edge chipping) on a card.

    Runs in **reference-comparison mode** (``mode="reference_diff"``) when ``reference`` aligns to
    ``image``, and always falls back cleanly to **standalone CV mode** (``mode="standalone_cv"``).
    """
    rgb = _to_rgb_uint8(image)
    h, w = rgb.shape[:2]
    if min(h, w) < 60:
        return SurfaceAnalysis(
            surface_score=9.0,
            surface_grade_cap=9,
            crease_score=0.0,
            stain_score=0.0,
            edge_chip_score=0.0,
            mode="standalone_cv",
            defects=[],
            summary="Image too small for detailed surface analysis.",
            heatmap=np.zeros((max(1, h), max(1, w)), dtype=np.float32),
        )

    work_rgb, scale = _resize_max_dim(rgb, SURFACE_WORK_MAX_DIM)
    dpi_work = float(dpi) * scale
    card_bounds_work = _detect_card_bounds(work_rgb)

    if reference is not None:
        ref_rgb = _to_rgb_uint8(reference)
        if min(ref_rgb.shape[:2]) >= 60:
            ref_result = _reference_surface_analysis(work_rgb, ref_rgb, card_bounds_work, dpi_work)
            if ref_result is not None:
                return ref_result

    # Standalone single-card CV mode
    cent = _measure_universal_frame_centering(work_rgb, card_bounds_work)
    inner_box_work = cent.inner_box if cent is not None else None

    crease_score, crease_defects, crease_heat = _detect_creases_standalone(work_rgb, inner_box_work)
    stain_score, stain_defects, stain_heat = _detect_stains_and_spots_standalone(work_rgb, inner_box_work)
    edge_chip_score, edge_defects, edge_heat = _detect_edge_chipping(work_rgb, card_bounds_work, dpi_work)

    combined_heat = np.maximum(np.maximum(crease_heat, stain_heat), edge_heat * 0.85)
    all_defects = sorted(crease_defects + stain_defects + edge_defects, key=lambda d: d["_rank"], reverse=True)[:8]
    clean_defects = [{k: v for k, v in d.items() if k != "_rank"} for d in all_defects]

    surface_score, grade_cap, summary = _calibrate_surface_scores(
        crease_score, stain_score, edge_chip_score, clean_defects, mode="standalone_cv"
    )
    return SurfaceAnalysis(
        surface_score=surface_score,
        surface_grade_cap=grade_cap,
        crease_score=crease_score,
        stain_score=stain_score,
        edge_chip_score=edge_chip_score,
        mode="standalone_cv",
        defects=clean_defects,
        summary=summary,
        heatmap=np.clip(combined_heat, 0.0, 1.0).astype(np.float32),
    )


def _draw_defect_callouts(canvas: np.ndarray, defects: list[dict[str, Any]]) -> np.ndarray:
    """Draw crisp bounding boxes and compact label pills for detected defects onto RGB ``canvas``."""
    h, w = canvas.shape[:2]
    out = canvas.copy()
    palette = {
        "high": (239, 68, 68),
        "severe": (239, 68, 68),
        "moderate": (245, 158, 11),
        "low": (250, 204, 21),
    }
    thickness = max(2, int(round(min(h, w) / 360.0)))
    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = max(0.40, min(0.65, min(h, w) / 1350.0))

    for defect in defects[:8]:
        bbox = defect.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        nx, ny, nw, nh = (float(v) for v in bbox)
        x0 = max(1, int(round(nx * w)))
        y0 = max(1, int(round(ny * h)))
        x1 = min(w - 2, max(x0 + 6, int(round((nx + nw) * w))))
        y1 = min(h - 2, max(y0 + 6, int(round((ny + nh) * h))))
        color = palette.get(str(defect.get("severity", "moderate")).lower(), (245, 158, 11))

        # Subtle dark halo behind rectangle for visibility on both light and dark card art
        cv2.rectangle(out, (x0, y0), (x1, y1), (15, 15, 20), thickness + 2, lineType=cv2.LINE_AA)
        cv2.rectangle(out, (x0, y0), (x1, y1), color, thickness, lineType=cv2.LINE_AA)

        dtype_txt = str(defect.get("type", "defect")).replace("_", " ").upper()
        conf_pct = int(round(float(defect.get("confidence", 0.5)) * 100))
        label = f"{dtype_txt} {conf_pct}%"
        (tw, th), baseline = cv2.getTextSize(label, font, font_scale, 1)
        pad_x, pad_y = 5, 4
        pill_h = th + baseline + 2 * pad_y
        pill_w = tw + 2 * pad_x
        ly0 = y0 - pill_h - 2 if y0 - pill_h - 2 >= 2 else min(h - pill_h - 2, y1 + 2)
        lx0 = min(max(2, x0), max(2, w - pill_w - 2))
        lx1, ly1 = min(w - 1, lx0 + pill_w), min(h - 1, ly0 + pill_h)

        # Semi-transparent dark backing pill
        roi = out[ly0:ly1, lx0:lx1]
        if roi.size > 0:
            pill_bg = np.array([18, 20, 26], dtype=np.float32) * 0.72
            out[ly0:ly1, lx0:lx1] = (roi.astype(np.float32) * 0.28 + pill_bg).astype(np.uint8)
            cv2.rectangle(out, (lx0, ly0), (lx1, ly1), color, 1, lineType=cv2.LINE_AA)
            cv2.putText(out, label, (lx0 + pad_x, ly0 + pad_y + th), font, font_scale, (250, 250, 252), 1, cv2.LINE_AA)
    return out


def render_defect_heatmap(
    image: Image.Image,
    analysis: SurfaceAnalysis | None = None,
    reference: Image.Image | None = None,
) -> bytes:
    """Render a crisp JPEG overlay showing the semi-transparent defect heatmap + bounding callouts."""
    if analysis is None:
        analysis = detect_surface_anomalies(image, reference=reference)

    rgb = _to_rgb_uint8(image)
    canvas, _ = _resize_max_dim(rgb, HEATMAP_OUT_MAX_DIM)
    ch, cw = canvas.shape[:2]

    if analysis.heatmap is not None and analysis.heatmap.size > 0:
        heat = cv2.resize(analysis.heatmap.astype(np.float32), (cw, ch), interpolation=cv2.INTER_LINEAR)
    else:
        heat = np.zeros((ch, cw), dtype=np.float32)
        for d in analysis.defects:
            nx, ny, nw, nh = d["bbox"]
            x0, y0 = int(round(nx * cw)), int(round(ny * ch))
            x1, y1 = int(round((nx + nw) * cw)), int(round((ny + nh) * ch))
            heat[max(0, y0) : min(ch, y1), max(0, x0) : min(cw, x1)] = 0.85
        if heat.max() > 0:
            heat = cv2.GaussianBlur(heat, (0, 0), sigmaX=max(3.0, min(ch, cw) * 0.012))

    heat = np.clip(heat, 0.0, 1.0)
    heat_u8 = (heat * 255.0).astype(np.uint8)
    colored_bgr = cv2.applyColorMap(heat_u8, cv2.COLORMAP_TURBO)
    colored_rgb = cv2.cvtColor(colored_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)

    # Adaptive alpha: clean areas stay 100% crisp & untinted; anomalies glow cleanly in amber/red
    alpha = np.clip((heat - 0.14) / 0.86, 0.0, 1.0) * 0.62
    blended = (canvas.astype(np.float32) * (1.0 - alpha[:, :, None]) + colored_rgb * alpha[:, :, None])
    overlay = np.clip(blended, 0, 255).astype(np.uint8)
    overlay = _draw_defect_callouts(overlay, analysis.defects)

    buf = io.BytesIO()
    Image.fromarray(overlay).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Upgrade #4 Backend: Photometric / Raking-Light Multi-Angle Sweep Fusion
# ---------------------------------------------------------------------------


def _warp_card_to_canonical(rgb: np.ndarray, target_size: tuple[int, int] | None = None) -> tuple[np.ndarray, bool]:
    """Detect and perspective-warp a card quad to a canonical upright rectangle if background exists."""
    quad = _find_card_quad_points(rgb)
    if quad is None:
        # Already cropped: orient upright if landscape? Keep original orientation when matching frame 0
        if target_size is not None:
            tw, th = target_size
            resized = cv2.resize(rgb, (tw, th), interpolation=cv2.INTER_AREA)
            return resized, False
        resized, _ = _resize_max_dim(rgb, SWEEP_WORK_MAX_DIM)
        return resized, False

    tl, tr, br, bl = quad
    est_w = 0.5 * (float(np.linalg.norm(tr - tl)) + float(np.linalg.norm(br - bl)))
    est_h = 0.5 * (float(np.linalg.norm(bl - tl)) + float(np.linalg.norm(br - tr)))
    if target_size is None:
        if est_w > est_h:
            # Rotate quad order to upright portrait
            quad = np.array([bl, tl, tr, br], dtype=np.float32)
            est_w, est_h = est_h, est_w
        out_h = min(SWEEP_WORK_MAX_DIM, max(350, int(round(est_h))))
        out_w = max(250, int(round(out_h * scans.CARD_ASPECT)))
    else:
        out_w, out_h = target_size
        if (est_w > est_h) != (out_w > out_h):
            quad = np.array([bl, tl, tr, br], dtype=np.float32)

    dst = np.float32([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]])
    M = cv2.getPerspectiveTransform(quad, dst)
    warped = cv2.warpPerspective(rgb, M, (out_w, out_h), flags=cv2.INTER_CUBIC)
    return warped, True


def _align_sweep_frames(frames: list[Image.Image]) -> tuple[list[np.ndarray], np.ndarray]:
    """Rectify and co-register 2–8 raking-light frames onto canonical frame 0."""
    raw_rgbs = [_to_rgb_uint8(frame) for frame in frames]
    # Rectify frame 0 to establish canonical upright size
    canon0, _ = _warp_card_to_canonical(raw_rgbs[0], target_size=None)
    ch, cw = canon0.shape[:2]

    aligned: list[np.ndarray] = [canon0]
    common_mask = np.full((ch, cw), 255, dtype=np.uint8)
    g0 = cv2.cvtColor(canon0, cv2.COLOR_RGB2GRAY).astype(np.float32)
    g0_std = float(g0.std())

    for raw in raw_rgbs[1:]:
        cand, _ = _warp_card_to_canonical(raw, target_size=(cw, ch))

        # Fine alignment onto canon0 via ORB + RANSAC homography (try both 0° and 180° in case flipped)
        best_H: np.ndarray | None = None
        best_inliers = 0
        best_src = cand
        for probe in (cand, cv2.rotate(cand, cv2.ROTATE_180)):
            H, inliers, _ = _orb_homography(probe, canon0, nfeatures=2500, ransac_thresh=4.0)
            if H is not None and inliers > best_inliers:
                best_H = H
                best_inliers = inliers
                best_src = probe
            if best_inliers >= 40:
                break

        if best_H is not None and best_inliers >= 10:
            warped = cv2.warpPerspective(best_src, best_H, (cw, ch), flags=cv2.INTER_LINEAR,
                                         borderMode=cv2.BORDER_REPLICATE)
            src_mask = np.full(best_src.shape[:2], 255, dtype=np.uint8)
            w_mask = cv2.warpPerspective(src_mask, best_H, (cw, ch), flags=cv2.INTER_NEAREST, borderValue=0)
            if float((w_mask > 0).mean()) >= 0.60:
                aligned.append(warped)
                common_mask &= w_mask
                continue

        # Fallback for already-cropped / low-texture frames: verify correlation with frame 0
        g_c = cv2.cvtColor(cand, cv2.COLOR_RGB2GRAY).astype(np.float32)
        g_c_std = float(g_c.std())
        if g0_std > 2.0 and g_c_std > 2.0:
            corr = float(np.mean((g0 - g0.mean()) * (g_c - g_c.mean())) / (g0_std * g_c_std))
        else:
            corr = 1.0 if float(np.mean(np.abs(g0 - g_c))) < 35.0 else 0.0
        if corr >= 0.55:
            aligned.append(cand)

    margin = max(4, int(round(min(ch, cw) * 0.015)))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2 * margin + 1, 2 * margin + 1))
    common_mask = cv2.erode(common_mask, kernel)
    common_mask[:margin, :] = 0
    common_mask[-margin:, :] = 0
    common_mask[:, :margin] = 0
    common_mask[:, -margin:] = 0
    return aligned, common_mask


def _render_photometric_relief(
    base_L: np.ndarray,
    specular_map: np.ndarray,
    defects: list[dict[str, Any]],
) -> bytes:
    """Render a high-contrast photometric relief map JPEG emphasizing surface topography & scratches."""
    h, w = base_L.shape[:2]

    # Embossed topography shading from base luminance so card layout stays subtly recognizable
    gx = cv2.Sobel(base_L, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(base_L, cv2.CV_32F, 0, 1, ksize=3)
    emboss = np.clip(0.5 + (0.6 * gx + 0.6 * gy) / 140.0, 0.0, 1.0)
    slate = np.clip(0.28 * (base_L / 255.0) + 0.28 * emboss, 0.0, 1.0)

    # Cool dark-slate background for optical-profilometer aesthetic
    bg = np.stack([
        slate * 105.0 + 14.0,
        slate * 122.0 + 18.0,
        slate * 148.0 + 26.0,
    ], axis=2)

    # Specular highlight variance glowing in INFERNO colormap (gold/orange/white scratches & creases)
    spec_boost = np.clip(np.power(np.clip(specular_map, 0.0, 1.0), 0.78), 0.0, 1.0)
    spec_u8 = (spec_boost * 255.0).astype(np.uint8)
    glow_bgr = cv2.applyColorMap(spec_u8, cv2.COLORMAP_INFERNO)
    glow_rgb = cv2.cvtColor(glow_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)

    alpha = np.clip((spec_boost - 0.10) / 0.90, 0.0, 1.0) * 0.92
    relief = np.clip(bg * (1.0 - alpha[:, :, None]) + glow_rgb * alpha[:, :, None], 0, 255).astype(np.uint8)
    relief = _draw_defect_callouts(relief, defects)

    buf = io.BytesIO()
    Image.fromarray(relief).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def analyze_raking_light_sweep(frames: list[Image.Image]) -> RakingLightResult:
    """Fuse 2–8 angle-bracketed raking-light photos into a photometric surface topography analysis.

    Detects hairline scratches, surface dimples/indentations, creases, and dull scuffed gloss
    patches that flash or drop out across illumination angles.

    Returns a ``RakingLightResult`` (``dict`` subclass) containing:
    ``frame_count``, ``aligned_count``, ``surface_score``, ``gloss_uniformity``, ``scratch_index``,
    ``crease_index``, ``defects``, ``summary``, ``relief_jpeg``, plus ``to_public_dict()``.
    """
    if len(frames) < 2:
        raise ValueError("analyze_raking_light_sweep requires at least 2 frames")

    # Limit to at most 8 evenly spaced frames if a larger burst is supplied
    if len(frames) > 8:
        idxs = np.linspace(0, len(frames) - 1, 8, dtype=int)
        selected = [frames[int(i)] for i in idxs]
    else:
        selected = list(frames)

    frame_count = len(selected)
    aligned, valid_mask = _align_sweep_frames(selected)
    aligned_count = len(aligned)
    h, w = aligned[0].shape[:2]
    valid_f = (valid_mask > 0).astype(np.float32)

    L_stack = np.stack(
        [cv2.cvtColor(img, cv2.COLOR_RGB2LAB)[:, :, 0].astype(np.float32) for img in aligned],
        axis=0,
    )
    base_L = np.median(L_stack, axis=0)

    if aligned_count < 2:
        relief_jpeg = _render_photometric_relief(base_L, np.zeros((h, w), dtype=np.float32), [])
        return RakingLightResult({
            "frame_count": frame_count,
            "aligned_count": aligned_count,
            "surface_score": 8.5,
            "gloss_uniformity": 1.0,
            "scratch_index": 0.0,
            "crease_index": 0.0,
            "defects": [],
            "summary": "Could not align multiple frames for raking-light fusion.",
            "relief_jpeg": relief_jpeg,
        })

    # Separate smooth global lighting tilt from localized specular micro-topography!
    # - ``broad_stack`` tracks smooth additive glare sweep across the card (for gloss uniformity).
    # - ``comp_stack`` compensates multiplicative + additive smooth lighting tilts in log-luminance
    #   so dark & bright printed ink cancel equally while localized scratches/dimples/creases pop!
    sigma_broad = max(18.0, min(h, w) * 0.075)
    broad_stack = np.zeros_like(L_stack)
    comp_stack = np.zeros_like(L_stack)
    log_base = np.log(base_L + 16.0)
    for i in range(aligned_count):
        diff_i = L_stack[i] - base_L
        broad_stack[i] = cv2.GaussianBlur(diff_i, (0, 0), sigmaX=sigma_broad)
        log_ratio = np.log(L_stack[i] + 16.0) - log_base
        smooth_gain = np.exp(cv2.GaussianBlur(log_ratio, (0, 0), sigmaX=sigma_broad))
        comp_stack[i] = np.clip((L_stack[i] + 16.0) / np.maximum(0.25, smooth_gain) - 16.0, 0.0, 255.0)

    # Shift-tolerant specular highlight variance across angles: compare each frame against the 3x3
    # morphological [min, max] envelope of the median surface so 1px homography jitter along crisp
    # printed artwork edges drops to zero while specular scratches, dimples, and creases stay bright!
    comp_med = np.median(comp_stack, axis=0)
    env_k = np.ones((3, 3), dtype=np.uint8)
    med_hi = cv2.dilate(comp_med, env_k)
    med_lo = cv2.erode(comp_med, env_k)

    flash_stack = np.maximum(0.0, comp_stack - med_hi[None, :, :])
    shadow_stack = np.maximum(0.0, med_lo[None, :, :] - comp_stack)
    signed_excess = flash_stack - shadow_stack

    spec_flash = np.max(flash_stack, axis=0)
    spec_shadow = np.max(shadow_stack, axis=0)
    spec_max_med = np.maximum(spec_flash, 0.70 * spec_shadow)
    spec_std = np.std(signed_excess, axis=0)

    raw_spec = 0.65 * spec_max_med + 0.95 * spec_std
    specular_map = np.clip((raw_spec - 7.0) / 36.0, 0.0, 1.0) * valid_f

    # --- Gloss Uniformity Score (0..1) ---
    # Detects dull/scuffed patches where broad specular sweep response drops relative to surrounding surface
    broad_range = (np.max(broad_stack, axis=0) - np.min(broad_stack, axis=0)) * valid_f
    valid_bool = valid_mask > 0
    dull_defects: list[dict[str, Any]] = []
    dull_penalty = 0.0

    if int(valid_bool.sum()) > 100:
        med_sweep = float(np.median(broad_range[valid_bool]))
        # Only evaluate gloss drop-offs when the sweep actually produced measurable broad reflection variation
        if med_sweep >= 10.0:
            rel_gloss = broad_range / max(1.0, med_sweep)
            dull_mask = ((rel_gloss < 0.45) & valid_bool).astype(np.uint8) * 255
            open_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
            dull_mask = cv2.morphologyEx(dull_mask, cv2.MORPH_OPEN, open_k)
            dull_frac = float((dull_mask > 0).mean())
            dull_penalty = min(0.55, dull_frac * 2.5)

            n_d, _, d_stats, d_cent = cv2.connectedComponentsWithStats(dull_mask, connectivity=8)
            for lbl in range(1, n_d):
                area = int(d_stats[lbl, cv2.CC_STAT_AREA])
                if area < max(120, int(0.004 * h * w)):
                    continue
                bx, by = int(d_stats[lbl, cv2.CC_STAT_LEFT]), int(d_stats[lbl, cv2.CC_STAT_TOP])
                bw, bh = int(d_stats[lbl, cv2.CC_STAT_WIDTH]), int(d_stats[lbl, cv2.CC_STAT_HEIGHT])
                area_pct = area / float(h * w) * 100.0
                loc = _quadrant_label(float(d_cent[lbl][0]) / w, float(d_cent[lbl][1]) / h)
                sev_v = float(np.clip(0.30 + area_pct / 15.0, 0.30, 0.85))
                dull_defects.append({
                    "type": "gloss_scuff",
                    "severity": _severity_label(sev_v),
                    "confidence": round(float(np.clip(0.60 + 0.30 * min(1.0, med_sweep / 25.0), 0.60, 0.92)), 3),
                    "bbox": _norm_bbox(bx, by, bw, bh, w, h),
                    "summary": f"Dull / scuffed low-gloss patch in {loc} ({area_pct:.1f}% area)",
                    "_rank": sev_v,
                })

    # Micro-specular scatter also degrades perceived gloss uniformity
    scatter_frac = float((specular_map[valid_bool] >= 0.35).mean()) if int(valid_bool.sum()) else 0.0
    scatter_penalty = min(0.45, scatter_frac * 3.5)
    gloss_uniformity = float(np.clip(1.0 - dull_penalty - scatter_penalty, 0.0, 1.0))

    # --- Extract Scratches, Creases, and Dimples from Specular Highlight Variance Map ---
    spec_bin = ((specular_map >= 0.34).astype(np.uint8)) * 255
    spec_bin = cv2.morphologyEx(spec_bin, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))

    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(spec_bin, connectivity=8)
    defects: list[dict[str, Any]] = list(dull_defects)
    scratch_scores: list[float] = []
    crease_scores: list[float] = []
    dimple_scores: list[float] = []

    for lbl in range(1, num_labels):
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if area < 12:
            continue
        bx, by = int(stats[lbl, cv2.CC_STAT_LEFT]), int(stats[lbl, cv2.CC_STAT_TOP])
        bw, bh = int(stats[lbl, cv2.CC_STAT_WIDTH]), int(stats[lbl, cv2.CC_STAT_HEIGHT])
        comp = labels == lbl
        peak = float(specular_map[comp].max())
        mean_v = float(specular_map[comp].mean())
        if peak < 0.40:
            continue

        ys_c, xs_c = np.nonzero(comp)
        pts = np.stack([xs_c, ys_c], axis=1).astype(np.float32)
        rect = cv2.minAreaRect(pts)
        short_s, long_s = sorted((float(rect[1][0]), float(rect[1][1])))
        elongation = long_s / max(1.0, short_s)
        loc = _quadrant_label(float(centroids[lbl][0]) / w, float(centroids[lbl][1]) / h)

        if elongation >= 3.2 and long_s >= min(h, w) * 0.05:
            # A raking-light crease exhibits a 3D topographic fold: BOTH a bright highlight AND an
            # adjacent dark raking shadow (dipole) or a broad elevated ridge, whereas a narrow
            # bright-only specular flash line is a hairline surface scratch.
            comp_dil = cv2.dilate(comp.astype(np.uint8), np.ones((7, 7), dtype=np.uint8)) > 0
            has_dipole = (
                float(np.percentile(spec_shadow[comp_dil], 85)) >= 16.0
                and float(np.percentile(spec_flash[comp_dil], 85)) >= 16.0
            )
            if long_s >= min(h, w) * 0.22 and (has_dipole or short_s >= 10.0):
                dtype = "crease"
                strength = float(np.clip(0.50 * peak + 0.50 * min(1.0, long_s / (0.35 * min(h, w))), 0.35, 1.0))
                crease_scores.append(strength)
                summary_text = f"Raking-light crease ridge in {loc} (~{long_s / min(h, w) * 100:.0f}% span)"
            else:
                dtype = "hairline_scratch"
                strength = float(np.clip(0.55 * peak + 0.45 * min(1.0, long_s / (0.25 * min(h, w))), 0.30, 1.0))
                scratch_scores.append(strength)
                summary_text = f"Specular hairline scratch in {loc} (~{long_s / min(h, w) * 100:.0f}% span)"
        else:
            dtype = "surface_dimple"
            strength = float(np.clip(0.60 * peak + 0.40 * mean_v, 0.25, 0.90))
            dimple_scores.append(strength)
            summary_text = f"Specular surface dimple / indentation in {loc}"

        defects.append({
            "type": dtype,
            "severity": _severity_label(strength),
            "confidence": round(float(np.clip(0.58 + 0.38 * peak, 0.58, 0.98)), 3),
            "bbox": _norm_bbox(bx - 3, by - 3, bw + 6, bh + 6, w, h),
            "summary": summary_text,
            "_rank": strength,
        })

    # Also check Hough lines on specular_map in case a faint scratch broke into dashes
    if not scratch_scores and not crease_scores and float(specular_map.max()) >= 0.42:
        min_hlen = max(30, int(round(min(h, w) * 0.08)))
        h_lines = cv2.HoughLinesP(spec_bin, 1.0, np.pi / 180.0, threshold=20,
                                  minLineLength=min_hlen, maxLineGap=14)
        if h_lines is not None:
            longest = max(h_lines.reshape(-1, 4), key=lambda s: math.hypot(s[2] - s[0], s[3] - s[1]))
            x1, y1, x2, y2 = (int(v) for v in longest)
            llen = math.hypot(x2 - x1, y2 - y1)
            strength = float(np.clip(0.45 * float(specular_map.max()) + 0.55 * min(1.0, llen / (0.25 * min(h, w))),
                                     0.30, 0.95))
            scratch_scores.append(strength)
            bx, by = min(x1, x2) - 4, min(y1, y2) - 4
            bw, bh = abs(x2 - x1) + 8, abs(y2 - y1) + 8
            loc = _quadrant_label((bx + 0.5 * bw) / w, (by + 0.5 * bh) / h)
            defects.append({
                "type": "hairline_scratch",
                "severity": _severity_label(strength),
                "confidence": round(float(np.clip(0.60 + 0.35 * float(specular_map.max()), 0.60, 0.95)), 3),
                "bbox": _norm_bbox(bx, by, bw, bh, w, h),
                "summary": f"Specular hairline scratch in {loc} (~{llen / min(h, w) * 100:.0f}% span)",
                "_rank": strength,
            })

    scratch_index = float(np.clip(
        max(scratch_scores, default=0.0) + min(0.25, 0.10 * max(0, len(scratch_scores) - 1))
        + 0.25 * max(dimple_scores, default=0.0),
        0.0, 1.0,
    ))
    crease_index = float(np.clip(
        max(crease_scores, default=0.0) + min(0.20, 0.10 * max(0, len(crease_scores) - 1)),
        0.0, 1.0,
    ))

    defects.sort(key=lambda d: d["_rank"], reverse=True)
    clean_defects = [{k: v for k, v in d.items() if k != "_rank"} for d in defects[:8]]

    penalty = 4.6 * crease_index + 3.4 * scratch_index + 2.8 * (1.0 - gloss_uniformity)
    surface_score = round(float(np.clip(10.0 - penalty, 1.0, 10.0)), 2)

    if not clean_defects and surface_score >= 8.8:
        summary = (f"Uniform gloss ({gloss_uniformity:.0%}) across {aligned_count}/{frame_count} raking-light "
                   f"frames — no hairline scratches or creases revealed.")
    else:
        counts: dict[str, int] = {}
        for d in clean_defects:
            counts[d["type"]] = counts.get(d["type"], 0) + 1
        parts = [f"{cnt} {dtype.replace('_', ' ')}" + ("s" if cnt > 1 else "") for dtype, cnt in counts.items()]
        detail = ", ".join(parts) if parts else "uneven gloss"
        summary = (f"Raking-light sweep ({aligned_count}/{frame_count} aligned) revealed {detail} "
                   f"(surface {surface_score:.1f}/10, gloss {gloss_uniformity:.0%}).")

    relief_jpeg = _render_photometric_relief(base_L, specular_map, clean_defects)

    return RakingLightResult({
        "frame_count": frame_count,
        "aligned_count": aligned_count,
        "surface_score": surface_score,
        "gloss_uniformity": round(gloss_uniformity, 3),
        "scratch_index": round(scratch_index, 3),
        "crease_index": round(crease_index, 3),
        "defects": clean_defects,
        "summary": summary,
        "relief_jpeg": relief_jpeg,
    })
