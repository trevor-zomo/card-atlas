"""Negative print evidence for two already oriented images of the same side."""

from __future__ import annotations

import hashlib
import math

import cv2
import numpy as np
from PIL import Image

from card_grading import crossed_sides as _cs
from card_grading import partial_artwork as _pa

_FULL_ASPECT_GAP = 1.025
_NATIVE_AREA = math.sqrt(320.0 * 448.0)
_NATIVE_MIN_ECC = 0.65
_ISO_AREA = 620.0
_ISO_MIN_ECC = 0.90
_ISO_MIN_CORROB = 0.86
_ISO_MIN_MARGIN = 0.08
_ISO_MIN_INK_CONTRAST = 35.0
_ISO_MAX_CLUSTER = 4


def _print_grey(image: Image.Image, *, upright: bool | None = None) -> np.ndarray:
    if upright is None:
        upright = image.width <= image.height
    size = (320, 448) if upright else (448, 320)
    grey = np.asarray(image.convert("L").resize(size))
    return grey if upright else np.ascontiguousarray(np.rot90(grey))


def _print_detail(grey: np.ndarray) -> np.ndarray:
    grey = grey.astype(np.float32)
    return cv2.GaussianBlur(grey, (0, 0), .9) - cv2.GaussianBlur(grey, (0, 0), 3)


def _projective(a: np.ndarray, b: np.ndarray) -> np.ndarray | None:
    """Follow stable image features to account for perspective between handheld views."""
    pts = cv2.goodFeaturesToTrack(a, 250, .015, 9)
    if pts is None or len(pts) < 24:
        return None
    other, valid, error = cv2.calcOpticalFlowPyrLK(a, b, pts, None, winSize=(17, 17), maxLevel=2)
    use = (valid.astype(bool) & (error < 25)).ravel()
    if use.sum() < 24:
        return None
    warp, mask = cv2.findHomography(pts[use], other[use], cv2.RANSAC, 2., maxIters=500)
    if warp is None or mask.sum() < 24:
        return None
    inliers = pts[use][mask.ravel().astype(bool)]
    corners = np.float32([[[0, 0], [319, 0], [319, 447], [0, 447]]])
    if (cv2.contourArea(cv2.convexHull(inliers)) >= 320 * 448 / 4
            and np.max(np.abs(cv2.perspectiveTransform(corners, warp) - corners)) <= 60):
        return warp
    return None


def _affine(a: np.ndarray, b: np.ndarray) -> np.ndarray | None:
    """Shared layouts with changed print may still have a reliable broad affine fit."""
    left, right = (cv2.resize(g.astype(np.float32), (80, 112), interpolation=cv2.INTER_AREA) for g in (a, b))
    warp = np.eye(2, 3, dtype=np.float32)
    left_blur, right_blur = (cv2.GaussianBlur(g, (0, 0), 1) for g in (left, right))
    found = cv2.matchTemplate(right_blur, left_blur[16:-16, 12:-12], cv2.TM_CCOEFF_NORMED)
    x, y = cv2.minMaxLoc(found)[3]
    warp[:, 2] = x - 12, y - 16
    quality, warp = cv2.findTransformECC(left, right, warp, cv2.MOTION_AFFINE,
                                         (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 50, 1e-5))
    if (quality >= .65 and np.max(np.abs(warp[:, :2] - np.eye(2))) <= .1
            and np.max(np.abs(warp[:, 2])) <= 12):
        warp[:, 2] *= 4
        return np.vstack((warp, [0, 0, 1]))
    return None


def _tile_mismatch(
    a_detail: np.ndarray,
    b_detail: np.ndarray,
    visible: np.ndarray,
    ys: list[int] | range,
    xs: list[int] | range,
    *,
    require_search_visible: bool = False,
) -> tuple[int, int]:
    """Count usable and disagreeing 48x48 non-overlapping tiles on aligned detail maps."""
    different = usable = 0
    for y in ys:
        for x in xs:
            box = np.s_[y - 24:y + 24, x - 24:x + 24]
            search = np.s_[y - 36:y + 36, x - 36:x + 36]
            detail = min(a_detail[box].std(), b_detail[box].std())
            vis_region = visible[search] if require_search_visible else visible[box]
            if not vis_region.all() or detail < 8:
                continue
            usable += 1
            # Closely spaced digits can correlate even when they differ. Demand strong detail on both sides.
            limit = .70 if detail >= 16 else .65
            if all(cv2.matchTemplate(u[search], v[box], cv2.TM_CCOEFF_NORMED).max() < limit
                   for u, v in ((a_detail, b_detail), (b_detail, a_detail))):
                different += 1
                if different == 8:
                    return different, usable
    return different, usable


def _print_mismatch_checked(a: np.ndarray, b: np.ndarray) -> tuple[bool | None, bool]:
    try:
        warp = _projective(a, b)
        if warp is None:
            warp = _affine(a, b)
    except cv2.error:
        return None, True
    if warp is None:
        return None, False
    # Warp the comparison grid only. Leave feed markers and measured corner sites intact.
    a_det = _print_detail(a)
    flags = cv2.WARP_INVERSE_MAP | cv2.INTER_LINEAR
    visible = cv2.warpPerspective(np.ones_like(b), warp, (320, 448), flags=flags)
    b_det = cv2.warpPerspective(_print_detail(b), warp, (320, 448), flags=flags)
    # Eight of 35 non-overlapping tiles must disagree across multiple rows and columns.
    different, usable = _tile_mismatch(a_det, b_det, visible, range(56, 393, 56), range(48, 273, 56))
    if different >= 8:
        return True, False
    return (False if usable >= 8 else None), False


def _print_mismatch(a: np.ndarray, b: np.ndarray) -> bool | None:
    return _print_mismatch_checked(a, b)[0]


def _canonical_native_pair(
    first: Image.Image, aligned: Image.Image, *, max_area: float = _ISO_AREA,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Native-aspect greyscale pair with order- and quarter-turn-invariant canonicalization."""
    raw1, raw2 = np.asarray(first.convert("L")), np.asarray(aligned.convert("L"))
    if raw1.shape == raw2.shape and np.array_equal(raw1, raw2):
        return None
    k1 = (sorted(raw1.shape), np.bincount(raw1.ravel(), minlength=256).tobytes())
    k2 = (sorted(raw2.shape), np.bincount(raw2.ravel(), minlength=256).tobytes())
    if k1 == k2:
        swapped = (
            min(hashlib.sha256(np.ascontiguousarray(np.rot90(raw1, k))).digest() for k in range(4))
            < min(hashlib.sha256(np.ascontiguousarray(np.rot90(raw2, k))).digest() for k in range(4))
        )
    else:
        swapped = k1 < k2
    a, b = (raw2, raw1) if swapped else (raw1, raw2)
    best_k = min(
        range(4),
        key=lambda k: (
            a.shape if k % 2 == 0 else a.shape[::-1],
            hashlib.sha256(np.ascontiguousarray(np.rot90(a, k))).digest(),
            hashlib.sha256(np.ascontiguousarray(np.rot90(b, k))).digest(),
        ),
    )
    if best_k:
        a, b = np.ascontiguousarray(np.rot90(a, best_k)), np.ascontiguousarray(np.rot90(b, best_k))
    # Fixed-area isotropic downscale capped at <= 1.0: never upsamples or fabricates pixels.
    area1, area2 = math.sqrt(a.shape[0] * a.shape[1]), math.sqrt(b.shape[0] * b.shape[1])
    target = min(area1, area2, max_area)
    out = []
    for g, area in ((a, area1), (b, area2)):
        scale = target / area
        out.append(
            g if scale >= 0.999 else cv2.resize(
                g, (max(1, round(g.shape[1] * scale)), max(1, round(g.shape[0] * scale))),
                interpolation=cv2.INTER_AREA,
            )
        )
    return out[0], out[1]


def _sharp_native(g: np.ndarray) -> bool:
    return min(g.shape) >= 80 and float(cv2.Laplacian(g[30:-30, 30:-30], cv2.CV_32F).std()) >= 8.0


def _tile_centers(lo: int, hi: int, pad: int = 40, step: int = 56) -> list[int]:
    span = (hi - lo) - 2 * pad
    if span < 0:
        return []
    n = span // step + 1
    start = lo + (hi - lo - (n - 1) * step) // 2
    return [start + i * step for i in range(n)]


def _ecc_step(src: np.ndarray, dst: np.ndarray, init: np.ndarray, iters: int, eps: float, floor: float):
    angle = _pa._plausible(init)
    if angle is None:
        return None
    mask = cv2.bitwise_and(
        cv2.warpAffine(_pa._unclipped_mask(*src.shape, angle), init, dst.shape[::-1], flags=cv2.INTER_NEAREST),
        _pa._unclipped_mask(*dst.shape, angle),
    )
    if not np.any(mask):
        return None
    try:
        corr, warp = cv2.findTransformECC(
            src, dst, init.copy(), cv2.MOTION_AFFINE,
            (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, iters, eps), inputMask=mask,
        )
    except cv2.error:
        return None
    return warp if corr >= floor else None


def _refine_native_ecc(src: np.ndarray, dst: np.ndarray, init_warp: np.ndarray) -> np.ndarray | None:
    hs, ws, hd, wd = src.shape[0] // 2, src.shape[1] // 2, dst.shape[0] // 2, dst.shape[1] // 2
    if min(hs, ws, hd, wd) < 32:
        return None
    wh = init_warp.copy()
    wh[:, 2] *= 0.5
    wh = _ecc_step(
        cv2.resize(src, (ws, hs), interpolation=cv2.INTER_AREA),
        cv2.resize(dst, (wd, hd), interpolation=cv2.INTER_AREA),
        wh, 25, 1e-4, _ISO_MIN_ECC - 0.05,
    )
    if wh is None:
        return None
    wh[:, 2] *= 2.0
    return _ecc_step(src, dst, wh, 20, 1e-5, _ISO_MIN_ECC)


def _align_native_overlap(
    ga: np.ndarray, gb: np.ndarray, *, min_ecc: float = _ISO_MIN_ECC, allow_init_fallback: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Align native-aspect grey images within strict similarity and overlap bounds on the coarser grid."""
    orb = cv2.ORB_create(nfeatures=1400, edgeThreshold=15)
    ka, da = orb.detectAndCompute(ga, None)
    kb, db = orb.detectAndCompute(gb, None)
    if da is None or db is None or len(ka) < _pa._MIN_INLIERS or len(kb) < _pa._MIN_INLIERS:
        return None
    pa_pts = np.asarray([k.pt for k in ka], dtype=np.float32)
    pb_pts = np.asarray([k.pt for k in kb], dtype=np.float32)
    good = [
        (m.queryIdx, m.trainIdx, m.distance)
        for m in cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(da, db)
        if m.distance < _pa._MAX_HAMMING_DIST
    ]
    if len(good) < _pa._MIN_INLIERS:
        return None
    init_warp = _pa._deterministic_similarity(
        pa_pts[[g[0] for g in good]],
        pb_pts[[g[1] for g in good]],
        np.asarray([g[2] for g in good], dtype=np.float32),
    )
    if init_warp is None:
        return None
    if allow_init_fallback:
        gaf, gbf = ga.astype(np.float32), gb.astype(np.float32)
        warp = _ecc_step(gaf, gbf, init_warp, 40, 1e-5, min_ecc)
        if warp is None:
            rev = _ecc_step(gbf, gaf, cv2.invertAffineTransform(init_warp), 40, 1e-5, min_ecc)
            if rev is not None:
                warp = cv2.invertAffineTransform(rev)
        if warp is None or _pa._plausible(warp) is None:
            ang0 = _pa._plausible(init_warp)
            if ang0 is None:
                return None
            m0 = cv2.bitwise_and(
                cv2.warpAffine(
                    _pa._unclipped_mask(*ga.shape, ang0), init_warp, gb.shape[::-1], flags=cv2.INTER_NEAREST,
                ),
                _pa._unclipped_mask(*gb.shape, ang0),
            )
            if not np.any(m0):
                return None
            warped0 = cv2.warpAffine(gaf, init_warp, gb.shape[::-1], flags=cv2.INTER_LINEAR)
            if cv2.computeECC(gbf, warped0, m0) < min_ecc:
                return None
            warp = init_warp
    else:
        warp = _refine_native_ecc(ga, gb, init_warp)
        if warp is None:
            rev = _refine_native_ecc(gb, ga, cv2.invertAffineTransform(init_warp))
            if rev is None:
                return None
            warp = cv2.invertAffineTransform(rev)
    angle = _pa._plausible(warp)
    if angle is None:
        return None
    inv_warp = cv2.invertAffineTransform(warp)
    if _pa._plausible(inv_warp) is None or not _cs._overlap_satisfies_bounds(*ga.shape, *gb.shape, warp):
        return None
    ma, mb = _pa._unclipped_mask(*ga.shape, angle), _pa._unclipped_mask(*gb.shape, angle)
    comb_b = cv2.bitwise_and(cv2.warpAffine(ma, warp, gb.shape[::-1], flags=cv2.INTER_NEAREST), mb)
    comb_a = cv2.bitwise_and(cv2.warpAffine(mb, inv_warp, ga.shape[::-1], flags=cv2.INTER_NEAREST), ma)
    if (np.count_nonzero(comb_b) < _pa._MIN_UNCLIPPED_OVERLAP * gb.size
            or np.count_nonzero(comb_a) < _pa._MIN_UNCLIPPED_OVERLAP * ga.size):
        return None
    erode_k = np.ones((19, 19), np.uint8)
    valid_a = cv2.erode(comb_a, erode_k, borderType=cv2.BORDER_CONSTANT, borderValue=0) == 255
    valid_b = cv2.erode(comb_b, erode_k, borderType=cv2.BORDER_CONSTANT, borderValue=0) == 255
    if (not np.any(valid_a) or not np.any(valid_b)
            or not _pa._corroborated_keypoints(pa_pts, da, pb_pts, db, warp, inv_warp, valid_a, valid_b)):
        return None
    # Warp the finer image down onto the coarser frame so neither side is ever upsampled.
    if float(np.linalg.det(warp[:, :2])) >= 1.0:
        return (
            ga.astype(np.float32),
            cv2.warpAffine(gb.astype(np.float32), inv_warp, ga.shape[::-1], flags=cv2.INTER_LINEAR),
            comb_a > 0,
            valid_a,
        )
    return (
        cv2.warpAffine(ga.astype(np.float32), warp, gb.shape[::-1], flags=cv2.INTER_LINEAR),
        gb.astype(np.float32),
        comb_b > 0,
        valid_b,
    )


def _native_print_mismatch_status(
    first: Image.Image, aligned: Image.Image, *, pair: tuple[np.ndarray, np.ndarray] | None = None,
) -> bool | None:
    """Isotropic native-aspect multi-tile check without aspect stretch. Never certifies clipped scans."""
    if pair is None:
        try:
            pair = _canonical_native_pair(first, aligned, max_area=_NATIVE_AREA)
        except cv2.error:
            return None
        if pair is None:
            return False
    ga, gb = pair
    if not (_sharp_native(ga) and _sharp_native(gb)):
        return None
    try:
        aligned_res = _align_native_overlap(ga, gb, min_ecc=_NATIVE_MIN_ECC, allow_init_fallback=True)
        if aligned_res is None:
            return None
        ua, ub, sup, _ = aligned_res
        ys_s, xs_s = np.where(sup)
        if ys_s.size == 0:
            return None
        y0, y1, x0, x1 = int(ys_s.min()), int(ys_s.max()) + 1, int(xs_s.min()), int(xs_s.max()) + 1
        different, usable = _tile_mismatch(
            _print_detail(ua), _print_detail(ub), sup,
            _tile_centers(y0, y1), _tile_centers(x0, x1),
            require_search_visible=True,
        )
    except cv2.error:
        return None
    if different >= 8:
        return True
    return False if usable >= 8 and different == 0 else None


def _shift_diff(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    k = np.ones((3, 3), np.uint8)
    da = np.maximum(0.0, np.maximum(a - cv2.dilate(b, k), cv2.erode(b, k) - a))
    db = np.maximum(0.0, np.maximum(b - cv2.dilate(a, k), cv2.erode(a, k) - b))
    return np.maximum(da, db)


def _ncc(u: np.ndarray, v: np.ndarray) -> float:
    u0 = u.astype(np.float64) - float(u.mean())
    v0 = v.astype(np.float64) - float(v.mean())
    den = math.sqrt(float(np.sum(u0 * u0) * np.sum(v0 * v0)))
    val = float(np.sum(u0 * v0) / den) if den > 1e-9 else 0.0
    return val if math.isfinite(val) else 0.0


def _subpix_rigid_max(
    tpl_raw: np.ndarray, same_n: np.ndarray, lx: int, ly: int, t_pad: int,
) -> float:
    """Peak pixel residual against a same-image corroborated glyph over +-1px half-pixel rigid shifts."""
    th, tw = tpl_raw.shape
    h, w = same_n.shape
    tc = tpl_raw - float(tpl_raw.mean())
    inner = np.s_[t_pad:th - t_pad, t_pad:tw - t_pad]
    pad = 2
    y0, x0, y1, x1 = ly - pad, lx - pad, ly + th + pad, lx + tw + pad
    if y0 < 0 or x0 < 0 or y1 > h or x1 > w:
        nl = same_n[ly:ly + th, lx:lx + tw]
        return float(np.max(np.abs(tc - (nl - float(nl.mean())))[inner]))
    patch = same_n[y0:y1, x0:x1].astype(np.float32)
    up = cv2.resize(patch, (patch.shape[1] * 2 - 1, patch.shape[0] * 2 - 1), interpolation=cv2.INTER_LINEAR)
    best_rms = float("inf")
    best_max = float("inf")
    base_o = pad * 2
    for dy2 in range(-2, 3):
        sy = base_o + dy2
        for dx2 in range(-2, 3):
            sx = base_o + dx2
            cand = up[sy:sy + 2 * th:2, sx:sx + 2 * tw:2]
            dd = np.abs(tc - (cand - float(cand.mean())))[inner]
            rms = float(np.mean(dd * dd))
            if rms < best_rms:
                best_rms = rms
                best_max = float(dd.max())
    return best_max


def _touching_ink_boxes(
    ink: np.ndarray, c_loc: np.ndarray, wx0: int, wy0: int,
) -> list[tuple[int, int, int, int]] | None:
    """Return complete ink component bboxes touching or enclosing c_loc without boundary clips."""
    n_i, lbl_i, st_i, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    if n_i <= 1:
        return None
    n_sub, lbl_sub = cv2.connectedComponents(c_loc.astype(np.uint8), connectivity=8)
    hit_ids: set[int] = set()
    k3 = np.ones((3, 3), np.uint8)
    for sid in range(1, n_sub):
        sub = lbl_sub == sid
        hits = [i for i in range(1, n_i) if np.any((lbl_i == i) & sub)]
        if not hits:
            sub_tight = cv2.dilate(sub.astype(np.uint8), k3) > 0
            hits = [i for i in range(1, n_i) if np.any((lbl_i == i) & sub_tight)]
        if not hits:
            ys, xs = np.where(sub)
            cy0, cy1, cx0, cx1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            hits = [
                i for i in range(1, n_i)
                if st_i[i, 0] <= cx0 and st_i[i, 1] <= cy0
                and st_i[i, 0] + st_i[i, 2] >= cx1 and st_i[i, 1] + st_i[i, 3] >= cy1
            ]
        hit_ids.update(hits)
    if not hit_ids or len(hit_ids) > _ISO_MAX_CLUSTER:
        return None
    boxes: list[tuple[int, int, int, int]] = []
    for idx in sorted(hit_ids):
        x0, y0, gw, gh, area = (int(v) for v in st_i[idx])
        if area < 12 or x0 <= 1 or y0 <= 1 or x0 + gw >= ink.shape[1] - 1 or y0 + gh >= ink.shape[0] - 1:
            return None
        boxes.append((wx0 + x0, wy0 + y0, wx0 + x0 + gw, wy0 + y0 + gh))
    return boxes


def _extract_glyph_pairs(
    ink_a: np.ndarray, ink_b: np.ndarray, c_loc: np.ndarray, wx0: int, wy0: int,
    c_mask: np.ndarray, min_glyph: int, max_glyph: int,
) -> list[tuple[int, int, int, int]] | None:
    """Pair 1.._ISO_MAX_CLUSTER adjacent complete changed glyphs 1-to-1 between sides A and B."""
    boxes_a = _touching_ink_boxes(ink_a, c_loc, wx0, wy0)
    boxes_b = _touching_ink_boxes(ink_b, c_loc, wx0, wy0)
    if boxes_a is None or boxes_b is None or len(boxes_a) != len(boxes_b):
        return None
    used_b: set[int] = set()
    glyph_boxes: list[tuple[int, int, int, int]] = []
    for ba in boxes_a:
        wa_g, ha_g = ba[2] - ba[0], ba[3] - ba[1]
        best_j, best_score = -1, -1.0
        for j, bb in enumerate(boxes_b):
            if j in used_b:
                continue
            ix0, iy0 = max(ba[0], bb[0]), max(ba[1], bb[1])
            ix1, iy1 = min(ba[2], bb[2]), min(ba[3], bb[3])
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inter = (ix1 - ix0) * (iy1 - iy0)
            wb_g, hb_g = bb[2] - bb[0], bb[3] - bb[1]
            overlap = inter / max(1, min(wa_g * ha_g, wb_g * hb_g))
            dx = 0.5 * (ba[0] + ba[2] - bb[0] - bb[2])
            dy = 0.5 * (ba[1] + ba[3] - bb[1] - bb[3])
            if overlap >= 0.35 and math.hypot(dx, dy) <= 0.50 * max(wa_g, ha_g, wb_g, hb_g) and overlap > best_score:
                best_j, best_score = j, overlap
        if best_j < 0:
            return None
        used_b.add(best_j)
        bb = boxes_b[best_j]
        wb_g, hb_g = bb[2] - bb[0], bb[3] - bb[1]
        long_a, long_b = max(wa_g, ha_g), max(wb_g, hb_g)
        if (min(long_a, long_b) < min_glyph or min(wa_g, ha_g, wb_g, hb_g) < max(4, min_glyph // 2)
                or min(long_a, long_b) / max(long_a, long_b) < 0.70):
            return None
        gx0, gy0 = min(ba[0], bb[0]), min(ba[1], bb[1])
        gx1, gy1 = max(ba[2], bb[2]), max(ba[3], bb[3])
        if len(boxes_a) == 1:
            ys_c, xs_c = np.where(c_loc)
            gx0, gy0 = min(gx0, wx0 + int(xs_c.min())), min(gy0, wy0 + int(ys_c.min()))
            gx1, gy1 = max(gx1, wx0 + int(xs_c.max()) + 1), max(gy1, wy0 + int(ys_c.max()) + 1)
        gw, gh = gx1 - gx0, gy1 - gy0
        if max(gw, gh) > max_glyph or min(gw, gh) / max(gw, gh) < 0.30:
            return None
        # Each paired slot must actually carry strong difference pixels.
        pad_c = 1
        py0, px0 = max(0, gy0 - pad_c), max(0, gx0 - pad_c)
        py1, px1 = min(c_mask.shape[0], gy1 + pad_c), min(c_mask.shape[1], gx1 + pad_c)
        if int(c_mask[py0:py1, px0:px1].sum()) < 3:
            return None
        glyph_boxes.append((gx0, gy0, gx1, gy1))
    if len(glyph_boxes) >= 2:
        # Multi-glyph clusters must be non-overlapping, same-scale, and collinear along one text axis.
        longs = [max(b[2] - b[0], b[3] - b[1]) for b in glyph_boxes]
        if min(longs) / max(longs) < 0.65:
            return None
        med_long = float(np.median(longs))
        cxs = [0.5 * (b[0] + b[2]) for b in glyph_boxes]
        cys = [0.5 * (b[1] + b[3]) for b in glyph_boxes]
        if min(max(cxs) - min(cxs), max(cys) - min(cys)) > 0.40 * med_long:
            return None
        for i in range(len(glyph_boxes)):
            for j in range(i + 1, len(glyph_boxes)):
                a_b, b_b = glyph_boxes[i], glyph_boxes[j]
                if min(a_b[2], b_b[2]) > max(a_b[0], b_b[0]) and min(a_b[3], b_b[3]) > max(a_b[1], b_b[1]):
                    return None
        # Every strong pixel in c_mask must fall inside (or 1px beside) the paired glyph boxes.
        covered = np.zeros_like(c_mask, dtype=bool)
        for gx0, gy0, gx1, gy1 in glyph_boxes:
            covered[max(0, gy0 - 1):min(c_mask.shape[0], gy1 + 1), max(0, gx0 - 1):min(c_mask.shape[1], gx1 + 1)] = True
        if np.any(c_mask & ~covered):
            return None
    return glyph_boxes


def _corroborated_glyph(
    tpl: np.ndarray, tpl_raw: np.ndarray, fa: np.ndarray, fb: np.ndarray,
    na: np.ndarray, nb: np.ndarray, raw_u: np.ndarray, same_n: np.ndarray,
    eligible: np.ndarray, c_core_t: np.ndarray, sign: float, src_ink_amp: float, amp: float,
    res_conflict: float, res_conflict_max: float, t_pad: int,
) -> tuple[float, int, int] | None:
    """Confirm a complete matching glyph of the same polarity and amplitude elsewhere on both cards."""
    th, tw = tpl.shape
    h, w = fa.shape
    std_src = float(tpl.std())
    tpl_c = tpl_raw - float(tpl_raw.mean())
    score_map = np.minimum(
        cv2.matchTemplate(fa, tpl, cv2.TM_CCOEFF_NORMED),
        cv2.matchTemplate(fb, tpl, cv2.TM_CCOEFF_NORMED),
    )
    score_map[~eligible] = -1.0
    g_inner = np.s_[t_pad:th - t_pad, t_pad:tw - t_pad]
    for _ in range(5):
        _, val, _, (lx, ly) = cv2.minMaxLoc(score_map)
        if val < _ISO_MIN_CORROB:
            return None
        score_map[max(0, ly - th // 2):ly + th // 2 + 1, max(0, lx - tw // 2):lx + tw // 2 + 1] = -1.0
        pa_l, pb_l = fa[ly:ly + th, lx:lx + tw], fb[ly:ly + th, lx:lx + tw]
        if (_ncc(pa_l, pb_l) < 0.90
                or not (0.65 * std_src <= float(pa_l.std()) <= 1.55 * std_src
                        and 0.65 * std_src <= float(pb_l.std()) <= 1.55 * std_src)):
            continue
        na_l, nb_l = na[ly:ly + th, lx:lx + tw], nb[ly:ly + th, lx:lx + tw]
        da_l = _shift_diff(tpl_c, na_l - float(na_l.mean()))
        db_l = _shift_diff(tpl_c, nb_l - float(nb_l.mean()))
        if max(float(np.mean(da_l[c_core_t])), float(np.mean(db_l[c_core_t]))) > 0.18 * res_conflict:
            continue
        if max(float(np.percentile(da_l[g_inner], 98)), float(np.percentile(db_l[g_inner], 98))) > min(
            0.20 * amp, 0.30 * res_conflict_max
        ):
            continue
        if max(float(np.max(da_l[g_inner])), float(np.max(db_l[g_inner]))) > min(
            0.35 * amp, 0.45 * res_conflict_max
        ):
            continue
        if _subpix_rigid_max(tpl_raw, same_n, lx, ly, t_pad) > 0.75 * amp:
            continue
        # Matched site must hold a standalone complete glyph of the same ink polarity and contrast.
        lpad, bg_pad = max(12, max(tw, th)), max(6, round(0.35 * max(tw, th)))
        lx0, ly0, lx1, ly1 = max(0, lx - lpad), max(0, ly - lpad), min(w, lx + tw + lpad), min(h, ly + th + lpad)
        lbg = float(np.median(raw_u[max(0, ly - bg_pad):min(h, ly + th + bg_pad),
                                    max(0, lx - bg_pad):min(w, lx + tw + bg_pad)]))
        ldev = sign * (raw_u[ly0:ly1, lx0:lx1] - lbg)
        lmax = float(ldev[ly - ly0:ly - ly0 + th, lx - lx0:lx - lx0 + tw].max())
        if lmax < _ISO_MIN_INK_CONTRAST or not (0.65 * src_ink_amp <= lmax <= 1.55 * src_ink_amp):
            continue
        n_l, lbl_l, st_l, _ = cv2.connectedComponentsWithStats((ldev >= 0.40 * lmax).astype(np.uint8), connectivity=8)
        inner = np.zeros_like(lbl_l, dtype=bool)
        inner[ly - ly0 + t_pad:ly - ly0 + th - t_pad, lx - lx0 + t_pad:lx - lx0 + tw - t_pad] = True
        lhits = [i for i in range(1, n_l) if np.any((lbl_l == i) & inner)]
        if len(lhits) != 1:
            continue
        bx0, by0, bw, bh_l, _ = (int(v) for v in st_l[lhits[0]])
        if (bx0 < lx - lx0 - 2 or by0 < ly - ly0 - 2
                or bx0 + bw > lx - lx0 + tw + 2 or by0 + bh_l > ly - ly0 + th + 2):
            continue
        return float(val), lx, ly
    return None


def _excused_ring_dust(
    ring: np.ndarray, fx0: int, fy0: int, fx1: int, fy1: int, g_ref: int,
    ua: np.ndarray, ub: np.ndarray, active: np.ndarray,
) -> np.ndarray | None:
    """Return a mask of up to 2 tiny detached one-sided background dust specks touching ring, or None."""
    h, w = active.shape
    ring_act = active[fy0:fy1, fx0:fx1] & ring
    max_dim = max(7, round(0.45 * g_ref))
    max_area = max(36, round(0.20 * g_ref * g_ref))
    max_total = max(48, round(0.28 * g_ref * g_ref))
    # Expand past ring's outer border so specks straddling f_pad are measured whole (never truncated).
    ext = max_dim + 3
    ex0, ey0, ex1, ey1 = max(0, fx0 - ext), max(0, fy0 - ext), min(w, fx1 + ext), min(h, fy1 + ext)
    _, lbl_ext, st_ext, _ = cv2.connectedComponentsWithStats(
        active[ey0:ey1, ex0:ex1].astype(np.uint8), connectivity=8,
    )
    ring_ext = np.zeros((ey1 - ey0, ex1 - ex0), dtype=bool)
    ring_ext[fy0 - ey0:fy1 - ey0, fx0 - ex0:fx1 - ex0] = ring
    inner_cut = np.zeros_like(ring_ext)
    inner_cut[fy0 - ey0:fy1 - ey0, fx0 - ex0:fx1 - ex0] = ~ring
    comp_ids = sorted(int(c) for c in np.unique(lbl_ext[ring_ext]) if c > 0)
    if not comp_ids or len(comp_ids) > 2:
        return None
    total_area = sum(int(st_ext[c, 4]) for c in comp_ids)
    if total_area > max_total or int(ring_act.sum()) > max_total:
        return None
    dust_ring = np.zeros_like(ring, dtype=bool)
    d_pad = max(10, round(0.60 * g_ref))
    max_ink_dim = max(8, round(0.50 * g_ref))
    max_ink_area = max(44, round(0.24 * g_ref * g_ref))
    for cid in comp_ids:
        x0, y0, kw, kh, area = (int(v) for v in st_ext[cid])
        if max(kw, kh) > max_dim or area > max_area:
            return None
        if x0 <= 0 or y0 <= 0 or x0 + kw >= ex1 - ex0 or y0 + kh >= ey1 - ey0:
            return None
        comp_ext = lbl_ext == cid
        if np.any(comp_ext & inner_cut):
            return None
        # Check one-sided clean local background and isolated speck (never a chopped/partial glyph).
        gx0, gy0, gx1, gy1 = ex0 + x0, ey0 + y0, ex0 + x0 + kw, ey0 + y0 + kh
        lx0, ly0 = max(0, gx0 - d_pad), max(0, gy0 - d_pad)
        lx1, ly1 = min(w, gx1 + d_pad), min(h, gy1 + d_pad)
        loc_mask = np.zeros((ly1 - ly0, lx1 - lx0), dtype=np.uint8)
        loc_mask[gy0 - ly0:gy1 - ly0, gx0 - lx0:gx1 - lx0] = comp_ext[y0:y0 + kh, x0:x0 + kw].astype(np.uint8)
        bg_m = cv2.dilate(loc_mask, np.ones((5, 5), np.uint8)) == 0
        if int(bg_m.sum()) < 24:
            return None
        pa_w, pb_w = ua[ly0:ly1, lx0:lx1], ub[ly0:ly1, lx0:lx1]
        lbg_a, lbg_b = float(np.median(pa_w[bg_m])), float(np.median(pb_w[bg_m]))
        k_bool = loc_mask > 0
        da_k = float(np.max(np.abs(pa_w[k_bool] - lbg_a)))
        db_k = float(np.max(np.abs(pb_w[k_bool] - lbg_b)))
        lo_k, hi_k = min(da_k, db_k), max(da_k, db_k)
        if hi_k < 15.0 or lo_k > max(28.0, 0.25 * hi_k):
            return None
        dusty_w, dusty_bg = (pa_w, lbg_a) if da_k >= db_k else (pb_w, lbg_b)
        fg = (np.abs(dusty_w - dusty_bg) >= 0.40 * hi_k).astype(np.uint8)
        n_f, lbl_f, st_f, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
        hits = [j for j in range(1, n_f) if np.any((lbl_f == j) & k_bool)]
        if not hits:
            return None
        ix0 = min(int(st_f[j, 0]) for j in hits)
        iy0 = min(int(st_f[j, 1]) for j in hits)
        ix1 = max(int(st_f[j, 0] + st_f[j, 2]) for j in hits)
        iy1 = max(int(st_f[j, 1] + st_f[j, 3]) for j in hits)
        iarea = sum(int(st_f[j, 4]) for j in hits)
        if (ix0 <= 0 or iy0 <= 0 or ix1 >= fg.shape[1] or iy1 >= fg.shape[0]
                or max(ix1 - ix0, iy1 - iy0) > max_ink_dim or iarea > max_ink_area):
            return None
        dust_ring |= comp_ext[fy0 - ey0:fy1 - ey0, fx0 - ex0:fx1 - ex0] & ring
    return dust_ring


def _shared_rule(a: np.ndarray, b: np.ndarray, weak: np.ndarray, amp: float, glyph: int) -> bool:
    """Check a thin printed line along a row of changed numbers, in both aligned views."""
    yy, xx = np.where(weak)
    if len(xx) < 6:
        return False
    if np.ptp(xx) > np.ptp(yy):
        a, b, weak, yy, xx = a.T, b.T, weak.T, xx, yy
    if np.ptp(xx) > 1 or np.ptp(yy) < 0.7 * glyph:
        return False
    # Reject a short streak, shifted shadow, or a mark on just one pass.
    # On an angled line subpixel sampling can redistribute the ink across
    # neighboring pixels. Both passes must carry it along the entire band.
    lo, hi = int(xx.min()) - 2, int(xx.max()) + 3
    if lo < 0 or hi > a.shape[1]:
        return False
    # Measure contrast against the two adjacent paper samples in the
    # same row. Absolute brightness can change with the printing stock.
    contrasts = []
    for panel in (a, b):
        stripe = panel[:, lo:hi]
        contrasts.append(stripe - stripe[:, [0, -1]].mean(axis=1, keepdims=True))
    threshold = max(0.28 * amp, 0.70)
    if not any(all(np.percentile(np.max(sign * contrast, axis=1), 5) >= threshold
                   for contrast in contrasts) for sign in (-1, 1)):
        return False
    smoothed = [cv2.GaussianBlur(panel, (3, 3), 0) for panel in (a, b)]
    if _ncc(*(panel[:, lo:hi] for panel in smoothed)) < 0.95:
        return False
    return bool(np.all(_shift_diff(*smoothed)[weak] < threshold))


def _flank_clean(
    gx0: int, gy0: int, gx1: int, gy1: int, g_ref: int, bg_a: float, bg_b: float, amp: float,
    ua: np.ndarray, ub: np.ndarray, na: np.ndarray, nb: np.ndarray,
    fa: np.ndarray, fb: np.ndarray, raw_res: np.ndarray,
    valid: np.ndarray, strong: np.ndarray, active: np.ndarray, *, multiple: bool = False,
) -> bool:
    """Confirm flanking isolation (excusing tiny detached dust), background continuity, and agreeing context."""
    h, w = valid.shape
    e_pad, f_pad = 3, max(14, round(0.9 * g_ref))
    fx0, fy0, fx1, fy1 = gx0 - f_pad, gy0 - f_pad, gx1 + f_pad, gy1 + f_pad
    if fx0 < 0 or fy0 < 0 or fx1 > w or fy1 > h or not valid[fy0:fy1, fx0:fx1].all():
        return False
    ring = np.ones((fy1 - fy0, fx1 - fx0), dtype=bool)
    ring[max(0, gy0 - e_pad - fy0):min(fy1 - fy0, gy1 + e_pad - fy0),
         max(0, gx0 - e_pad - fx0):min(fx1 - fx0, gx1 + e_pad - fx0)] = False
    dust_ring = None
    if strong[fy0:fy1, fx0:fx1][ring].any() or int(active[fy0:fy1, fx0:fx1][ring].sum()) > 2:
        dust_ring = _excused_ring_dust(ring, fx0, fy0, fx1, fy1, g_ref, ua, ub, active)
        if dust_ring is None:
            box = np.s_[fy0:fy1, fx0:fx1]
            if not multiple or strong[box][ring].any() or not _shared_rule(
                na[box], nb[box], active[box] & ring, amp, g_ref,
            ):
                return False
    c_pad = max(26, round(2.0 * g_ref))
    qx0, qy0, qx1, qy1 = max(0, gx0 - c_pad), max(0, gy0 - c_pad), min(w, gx1 + c_pad), min(h, gy1 + c_pad)
    q_valid = valid[qy0:qy1, qx0:qx1]
    dust_q = np.zeros_like(q_valid)
    if dust_ring is not None:
        dust_dil = cv2.dilate(dust_ring.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        dust_q[fy0 - qy0:fy1 - qy0, fx0 - qx0:fx1 - qx0] = dust_dil
    same_tone = (np.abs(ua[qy0:qy1, qx0:qx1] - bg_a) <= 25.0) | (np.abs(ub[qy0:qy1, qx0:qx1] - bg_b) <= 25.0)
    bg_pix = (
        q_valid & ~dust_q & same_tone
        & (np.abs(na[qy0:qy1, qx0:qx1]) < 0.35 * amp)
        & (np.abs(nb[qy0:qy1, qx0:qx1]) < 0.35 * amp)
    )
    n_pad = max(5, round(0.30 * g_ref))
    near_m = np.zeros_like(q_valid)
    near_m[max(0, gy0 - n_pad - qy0):min(qy1 - qy0, gy1 + n_pad - qy0),
           max(0, gx0 - n_pad - qx0):min(qx1 - qx0, gx1 + n_pad - qx0)] = True
    near_m[max(0, gy0 - 1 - qy0):min(qy1 - qy0, gy1 + 1 - qy0),
           max(0, gx0 - 1 - qx0):min(qx1 - qx0, gx1 + 1 - qx0)] = False
    outer_m = np.ones_like(q_valid)
    outer_m[max(0, fy0 - qy0):min(qy1 - qy0, fy1 - qy0), max(0, fx0 - qx0):min(qx1 - qx0, fx1 - qx0)] = False
    bg_near, bg_outer = bg_pix & near_m, bg_pix & outer_m
    q_res = raw_res[qy0:qy1, qx0:qx1]
    if int(bg_near.sum()) >= 16 and int(bg_outer.sum()) >= 40:
        res_out = q_res[bg_outer]
        med_out = float(np.median(res_out))
        mad_out = float(np.median(np.abs(res_out - med_out)))
        p95_out = float(np.percentile(np.abs(res_out - med_out), 95))
        if abs(float(np.median(q_res[bg_near])) - med_out) > max(8.0, 2.5 * mad_out):
            return False
        ring_bg = bg_pix[fy0 - qy0:fy1 - qy0, fx0 - qx0:fx1 - qx0] & ring
        if int(ring_bg.sum()) >= 20:
            p95_ring = float(np.percentile(np.abs(raw_res[fy0:fy1, fx0:fx1][ring_bg] - med_out), 95))
            if p95_ring > max(12.0, 2.5 * p95_out):
                return False
    ctx = q_valid & ~dust_q
    ctx[max(0, gy0 - e_pad - qy0):min(qy1 - qy0, gy1 + e_pad - qy0),
        max(0, gx0 - e_pad - qx0):min(qx1 - qx0, gx1 + e_pad - qx0)] = False
    return (
        int(ctx.sum()) >= 200
        and min(float(fa[qy0:qy1, qx0:qx1][ctx].std()), float(fb[qy0:qy1, qx0:qx1][ctx].std())) >= 0.35
        and _ncc(fa[qy0:qy1, qx0:qx1][ctx], fb[qy0:qy1, qx0:qx1][ctx]) >= 0.90
    )


def _glyph_groups(active: np.ndarray, strong: np.ndarray, base: int):
    """Propose single regions, then adjacent runs. Never expand the measured difference pixels."""
    seeds = active.astype(np.uint8)
    _, labels = cv2.connectedComponents(cv2.dilate(seeds, np.ones((5, 5), np.uint8)))
    counts = np.bincount(labels[strong])
    groups = np.flatnonzero(counts >= 3)[:15]
    for cid in groups:
        yield (labels == cid) & strong, False
    if len(groups) < 2:
        return

    # Two separate digits can contaminate each other's clean flanks. Look along
    # either text axis, then require complete, individually corroborated slots.
    span = 2 * max(6, round(0.018 * base)) + 1
    seen = set()
    for shape in ((5, span), (span, 5)):
        _, runs = cv2.connectedComponents(cv2.dilate(seeds, np.ones(shape, np.uint8)))
        by_run: dict[int, list[int]] = {}
        for group in groups:
            index = int(np.flatnonzero((labels == group) & strong)[0])
            by_run.setdefault(int(runs.flat[index]), []).append(int(group))
        for parts in by_run.values():
            key = tuple(parts)
            if not 2 <= len(key) <= _ISO_MAX_CLUSTER or key in seen:
                continue
            seen.add(key)
            yield np.isin(labels, key) & strong, True


def _isolated_glyph_conflict(first: Image.Image, aligned: Image.Image) -> bool:
    """Negative-only check for 1..4 isolated printed glyphs corroborated elsewhere on both cards."""
    try:
        pair = _canonical_native_pair(first, aligned)
        if pair is None:
            return False
        aligned_res = _align_native_overlap(*pair)
    except cv2.error:
        return False
    if aligned_res is None:
        return False
    ua, ub, support, valid = aligned_res
    h, w = ua.shape
    base = min(h, w)
    if int(valid.sum()) < 4096:
        return False

    # Normalized-convolution local background removal strictly inside the shared overlap (no border bleed).
    sigma_bg = max(16.0, round(0.04 * base))
    m_sup = support.astype(np.float32)
    den = cv2.GaussianBlur(m_sup, (0, 0), sigma_bg)
    safe = np.maximum(den, 1e-4)
    ha = ua - np.where(den > 1e-4, cv2.GaussianBlur(ua * m_sup, (0, 0), sigma_bg) / safe, ua)
    hb = ub - np.where(den > 1e-4, cv2.GaussianBlur(ub * m_sup, (0, 0), sigma_bg) / safe, ub)
    sa, sb = float(ha[valid].std()), float(hb[valid].std())
    if min(sa, sb) < 6.0 or max(sa / sb, sb / sa) > 2.5:
        return False
    na, nb = ha / sa, hb / sb
    if _ncc(na[valid], nb[valid]) < 0.85:
        return False

    d_map = _shift_diff(na, nb)
    d_map[~valid] = 0.0
    fa, fb = cv2.GaussianBlur(na, (3, 3), 0.5), cv2.GaussianBlur(nb, (3, 3), 0.5)
    ua_v, ub_v = ua[valid].astype(np.float64), ub[valid].astype(np.float64)
    std_ua, std_ub = float(ua_v.std()), float(ub_v.std())
    if min(std_ua, std_ub) < 6.0:
        return False
    gain = std_ua / std_ub
    raw_res = (ub - float(ub_v.mean())) * gain + float(ua_v.mean()) - ua

    amp = min(float(np.percentile(np.abs(na[valid]), 99)), float(np.percentile(np.abs(nb[valid]), 99)))
    if amp < 1.5:
        return False
    strong = valid & (d_map >= max(0.55 * amp, 1.35))
    active = valid & (d_map >= max(0.28 * amp, 0.70))
    if int(active.sum()) > 0.06 * int(valid.sum()) or int(strong.sum()) < 3:
        return False

    # A stroke can leave disconnected high-contrast islands. Use the
    # lower-contrast support only to group them. All pixels counted below
    # still have to pass the strong test within corroborated glyphs.
    valid_f, active_f = valid.astype(np.float32), active.astype(np.float32)
    max_glyph, min_glyph = max(28, round(0.13 * base)), max(7, round(0.015 * base))
    max_cluster = max(96, round(0.35 * base))

    for c_mask, joined in _glyph_groups(active, strong, base):
        ys_c, xs_c = np.where(c_mask)
        cx0, cy0, cx1, cy1 = int(xs_c.min()), int(ys_c.min()), int(xs_c.max()) + 1, int(ys_c.max()) + 1
        if min(cx1 - cx0, cy1 - cy0) > max_glyph or max(cx1 - cx0, cy1 - cy0) > max_cluster:
            continue
        wpad = max(24, round(0.08 * base))
        wx0, wy0, wx1, wy1 = max(0, cx0 - wpad), max(0, cy0 - wpad), min(w, cx1 + wpad), min(h, cy1 + wpad)
        bg_pad = max(14, round(0.03 * base))
        bg_a = float(np.median(ua[max(wy0, cy0 - bg_pad):min(wy1, cy1 + bg_pad),
                                  max(wx0, cx0 - bg_pad):min(wx1, cx1 + bg_pad)]))
        bg_b = float(np.median(ub[max(wy0, cy0 - bg_pad):min(wy1, cy1 + bg_pad),
                                  max(wx0, cx0 - bg_pad):min(wx1, cx1 + bg_pad)]))
        c_loc = c_mask[wy0:wy1, wx0:wx1]
        dev_a, dev_b = ua[wy0:wy1, wx0:wx1] - bg_a, ub[wy0:wy1, wx0:wx1] - bg_b
        c_near = cv2.dilate(c_loc.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0

        polarities = []
        for sign in (-1.0, 1.0):
            pa_max, pb_max = float(np.max(sign * dev_a[c_near])), float(np.max(sign * dev_b[c_near]))
            if (min(pa_max, pb_max) >= _ISO_MIN_INK_CONTRAST
                    and min(pa_max, pb_max * gain) / max(pa_max, pb_max * gain) >= 0.65):
                polarities.append((min(pa_max, pb_max), sign, pa_max, pb_max))
        extracted = None
        for _, sign, pa_max, pb_max in sorted(polarities, reverse=True):
            glyph_boxes = _extract_glyph_pairs(
                (sign * dev_a >= 0.40 * pa_max).astype(np.uint8),
                (sign * dev_b >= 0.40 * pb_max).astype(np.uint8),
                c_loc, wx0, wy0, c_mask, min_glyph, max_glyph,
            )
            if glyph_boxes is None:
                # A faint bridge between adjacent heavy characters can merge
                # the two ink components. Require both cores to separate at
                # higher contrast and corroborate both on the original rasters.
                cores = _extract_glyph_pairs(
                    (sign * dev_a >= 0.55 * pa_max).astype(np.uint8),
                    (sign * dev_b >= 0.55 * pb_max).astype(np.uint8),
                    c_loc, wx0, wy0, c_mask, min_glyph, max_glyph,
                )
                if cores and len(cores) >= 2:
                    glyph_boxes = cores
            if glyph_boxes and (not joined or len(glyph_boxes) >= 2):
                extracted = (sign, pa_max, pb_max, glyph_boxes)
                break
        if extracted is None:
            continue
        sign, pa_max, pb_max, glyph_boxes = extracted
        ux0 = min(b[0] for b in glyph_boxes)
        uy0 = min(b[1] for b in glyph_boxes)
        ux1 = max(b[2] for b in glyph_boxes)
        uy1 = max(b[3] for b in glyph_boxes)
        g_ref = max(max(b[2] - b[0], b[3] - b[1]) for b in glyph_boxes)
        if not _flank_clean(
            ux0, uy0, ux1, uy1, g_ref, bg_a, bg_b, amp, ua, ub, na, nb, fa, fb, raw_res, valid, strong, active,
            multiple=len(glyph_boxes) > 1,
        ):
            continue

        t_pad = 2
        slot_floor = 0.04 if len(glyph_boxes) >= 2 and not joined else _ISO_MIN_MARGIN
        max_margin = -1.0
        all_corroborated = True
        for gx0, gy0, gx1, gy1 in glyph_boxes:
            gw, gh = gx1 - gx0, gy1 - gy0
            tx0, ty0, tx1, ty1 = gx0 - t_pad, gy0 - t_pad, gx1 + t_pad, gy1 + t_pad
            if tx0 < 2 or ty0 < 2 or tx1 > w - 2 or ty1 > h - 2:
                all_corroborated = False
                break
            tw, th = tx1 - tx0, ty1 - ty0
            ta, tb = fa[ty0:ty1, tx0:tx1], fb[ty0:ty1, tx0:tx1]
            ta_r, tb_r = na[ty0:ty1, tx0:tx1], nb[ty0:ty1, tx0:tx1]
            if min(float(ta.std()), float(tb.std())) < 0.35 * amp:
                all_corroborated = False
                break
            loc = np.s_[ty0 - 2:ty1 + 2, tx0 - 2:tx1 + 2]
            s_self = max(
                float(cv2.matchTemplate(fb[loc], ta, cv2.TM_CCOEFF_NORMED).max()),
                float(cv2.matchTemplate(fa[loc], tb, cv2.TM_CCOEFF_NORMED).max()),
            )
            box_valid = cv2.boxFilter(valid_f, -1, (tw, th), anchor=(0, 0), normalize=False)[:h - th + 1, :w - tw + 1]
            box_act = cv2.boxFilter(active_f, -1, (tw, th), anchor=(0, 0), normalize=False)[:h - th + 1, :w - tw + 1]
            eligible = (box_valid >= tw * th - 0.5) & (box_act < 0.5)
            eligible[max(0, ty0 - gh):ty0 + gh + 1, max(0, tx0 - gw):tx0 + gw + 1] = False

            c_sub = c_mask[ty0:ty1, tx0:tx1]
            if not np.any(c_sub):
                all_corroborated = False
                break
            c_core_t = cv2.dilate(c_sub.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
            diff_t = _shift_diff(ta_r, tb_r)
            res_conflict = float(np.mean(diff_t[c_core_t]))
            res_conflict_max = float(np.max(diff_t[t_pad:th - t_pad, t_pad:tw - t_pad]))

            ca = _corroborated_glyph(
                ta, ta_r, fa, fb, na, nb, ua, na, eligible, c_core_t, sign, pa_max, amp,
                res_conflict, res_conflict_max, t_pad,
            )
            if ca is None:
                all_corroborated = False
                break
            cb = _corroborated_glyph(
                tb, tb_r, fa, fb, na, nb, ub, nb, eligible, c_core_t, sign, pb_max, amp,
                res_conflict, res_conflict_max, t_pad,
            )
            if cb is None:
                all_corroborated = False
                break
            s_a, lxa, lya = ca
            s_b, lxb, lyb = cb
            s_cross = max(
                s_self,
                _ncc(ta, fa[lyb:lyb + th, lxb:lxb + tw]),
                _ncc(ta, fb[lyb:lyb + th, lxb:lxb + tw]),
                _ncc(tb, fa[lya:lya + th, lxa:lxa + tw]),
                _ncc(tb, fb[lya:lya + th, lxa:lxa + tw]),
            )
            margin = min(s_a, s_b) - s_cross
            if margin < slot_floor:
                all_corroborated = False
                break
            max_margin = max(max_margin, margin)
        if all_corroborated and max_margin >= _ISO_MIN_MARGIN:
            return True
    return False


def print_disagreement(first: Image.Image, aligned: Image.Image) -> bool | None:
    """True calls for print review. None is inconclusive. No result establishes physical identity."""
    if min(*first.size, *aligned.size) < 320:
        return None
    r1 = first.width / first.height
    r2 = aligned.width / aligned.height
    aspect_gap = max(r1, r2) / min(r1, r2)
    if aspect_gap <= _FULL_ASPECT_GAP:
        upright = (first.width + aligned.width) <= (first.height + aligned.height)
        a, b = _print_grey(first, upright=upright), _print_grey(aligned, upright=upright)
        if any(cv2.Laplacian(g[30:-30, 30:-30], cv2.CV_32F).std() < 8 for g in (a, b)):
            return None
        ab, err_ab = _print_mismatch_checked(a, b)
        ba, err_ba = _print_mismatch_checked(b, a)
        base = ab if ab is ba else None
        if base is True:
            if _native_print_mismatch_status(first, aligned) is not False:
                return True
            base = None
        elif base is None and not (err_ab or err_ba):
            if _native_print_mismatch_status(first, aligned) is True:
                return True
    else:
        try:
            pair = _canonical_native_pair(first, aligned, max_area=_NATIVE_AREA)
        except cv2.error:
            return None
        if pair is None or not (_sharp_native(pair[0]) and _sharp_native(pair[1])):
            return None
        base = None
        if _native_print_mismatch_status(first, aligned, pair=pair) is True:
            return True
    if _isolated_glyph_conflict(first, aligned):
        return True
    return base


def conflicting_print(first: Image.Image, aligned: Image.Image) -> bool:
    return print_disagreement(first, aligned) is True
