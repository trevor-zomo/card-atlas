"""Detect wide or nested surrounds mistaken for a card border or physical edge.

A large backing margin or an outer bezel around a backing can fill the border
sampling ring so the card's outer edge looks like the first ink line and a
bezel-to-backing seam looks like four sharp corners. Withhold the ratio and
exclude the physical corner field when that happens; never strip, fill or
invent replacement measurements.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import atan, ceil, cos, hypot, sin

import numpy as np
from PIL import Image

from card_grading import boundary, rgb

SIDES = ("left", "top", "right", "bottom")
_COLOR_TOLERANCE = 28
_MAX_BORDER_NOISE = 0.25
_PICTURE_FRACTION = 0.5
_MIN_BORDER_FRACTION = 0.012
_MIN_BORDER_LINES = 3
_MAX_SURROUND_FRACTION = 0.06
_MAX_BORDER_FRACTION = 0.25


@dataclass(frozen=True)
class _InnerBorder:
    colour: np.ndarray
    widths: dict[str, int]
    shadow_sides: int
    worst: float | None
    lr_asymmetry: float | None
    sides_share: float | None
    ends_share: float | None


def _neutral_bed(colour: np.ndarray) -> bool:
    """Cool or mid-grey scanner backing range (matches boundary._scanner_edge)."""
    return (float(np.ptp(colour)) <= 28.0 and float(colour[0] - colour[2]) <= 8.0
            and float(colour.max()) >= 24.0 and float(colour.min()) <= 222.0)


def _dark_bed(colour: np.ndarray) -> bool:
    """Dark neutral flatbed cover or matte."""
    return float(np.ptp(colour)) <= 28.0 and float(colour.max()) < 60.0


def _bright_bed(colour: np.ndarray) -> bool:
    """Bright neutral white flatbed cover."""
    return float(np.ptp(colour)) <= 28.0 and float(colour.min()) > 222.0


def _warm_bed(colour: np.ndarray) -> bool:
    """Warm neutral, cream or beige backing (monotonically warm, low-to-moderate chroma)."""
    return (float(np.ptp(colour)) <= 55.0 and float(colour[0] - colour[2]) > 8.0
            and float(colour[0]) >= float(colour[1]) - 4.0 and float(colour[1]) >= float(colour[2]) - 4.0)


def _cool_bed(colour: np.ndarray) -> bool:
    """Cool-tinted or slate scanner backing with moderate chroma beyond _neutral_bed."""
    lo, hi = float(colour.min()), float(colour.max())
    spread = float(np.ptp(colour))
    blue_cast = float(colour[2] - colour[0])
    return blue_cast >= 4.0 and spread <= 65.0 and lo >= 90.0 and hi <= 245.0


def _surround_colour(colour: np.ndarray) -> bool:
    return (_neutral_bed(colour) or _dark_bed(colour) or _bright_bed(colour)
            or _warm_bed(colour) or _cool_bed(colour))


def _cool_scanner_backing(colour: np.ndarray) -> bool:
    """Cool-cast scanner backing (blue > red by at least 4 levels)."""
    lo, hi = float(colour.min()), float(colour.max())
    return (float(colour[2] - colour[0]) >= 4.0 and float(np.ptp(colour)) <= 65.0
            and lo >= 120.0 and hi <= 230.0)


def _scanner_backing_colour(colour: np.ndarray) -> bool:
    """Light cool-neutral scanner backing outside a real card stock edge."""
    if _cool_scanner_backing(colour):
        return True
    lo, hi = float(colour.min()), float(colour.max())
    return (float(np.ptp(colour)) <= 28.0 and float(colour[0] - colour[2]) <= 4.0
            and lo >= 150.0 and hi <= 225.0)


def _light_surround_colour(colour: np.ndarray) -> bool:
    """Light flatbed cover, warm backing or neutral scanner surround."""
    return float(colour.min()) >= 150.0 and _surround_colour(colour)


def _paper_like(colour: np.ndarray) -> bool:
    """White or aged/yellowed vintage paper stock."""
    lo, hi = float(colour.min()), float(colour.max())
    spread = float(np.ptp(colour))
    if lo >= 195.0 and spread <= 40.0 and float(colour[2] - colour[0]) <= 4.0:
        return True
    return (lo >= 150.0 and hi >= 195.0 and spread <= 60.0 and float(colour[0] - colour[2]) >= 4.0
            and float(colour[0]) >= float(colour[1]) - 4.0 and float(colour[1]) >= float(colour[2]) - 4.0)


def _axis_worst(widths: dict[str, int]) -> float:
    worst = 50.0
    for first, second in (("left", "right"), ("top", "bottom")):
        if first in widths and second in widths:
            total = widths[first] + widths[second]
            if total > 0:
                worst = max(worst, 100.0 * max(widths[first], widths[second]) / total)
    return worst


def _find_band(profile: np.ndarray, axis_len: int, max_start: int) -> tuple[int, int] | None:
    """First clean plain strip starting within ``max_start`` pixels of the inner boundary."""
    narrowest = max(_MIN_BORDER_LINES, round(axis_len * _MIN_BORDER_FRACTION))
    limit = min(len(profile), int(axis_len * (_MAX_SURROUND_FRACTION + _MAX_BORDER_FRACTION)))
    start = 0
    for pos in range(limit):
        if profile[pos] >= _PICTURE_FRACTION:
            if pos - start >= narrowest and start <= max_start:
                if float(profile[start:pos].mean()) <= _MAX_BORDER_NOISE:
                    return pos - start, pos
            if pos > max_start:
                return None
            start = pos + 1
    return None


def _inner_border(inner: np.ndarray, outer_colour: np.ndarray) -> tuple[_InnerBorder | None, bool]:
    """Check whether the region inside a measured plain border begins with another full border.

    Skips a narrow card-edge shadow (up to 1.5% of the inner short side) when
    sampling the inner border colour, which also skips thin printed pinstripes.
    Returns ``(inner_border, sampled_plain)``.
    """
    ih, iw = inner.shape[:2]
    ishort = min(ih, iw)
    depth = min(ishort // 2, round(max(ih, iw) * (_MAX_SURROUND_FRACTION + _MAX_BORDER_FRACTION)))
    skip = max(2, round(ishort * 0.015))
    band = max(4, round(ishort * 0.015))
    if depth <= skip + band:
        return None, False
    # Probe only the shallow inner ring first so photographic interiors exit in <0.1 ms.
    probe_strips = boundary._strips(inner, skip + band)
    ring = np.concatenate([s[:, skip:skip + band].reshape(-1, 3) for s in probe_strips])
    inner_colour = np.median(ring, axis=0).astype(np.float32)
    if float((rgb.maximum(np.abs(ring - inner_colour)) > _COLOR_TOLERANCE).mean()) > _MAX_BORDER_NOISE:
        return None, False

    strips = boundary._strips(inner, depth)
    same_tone = float(np.abs(inner_colour - outer_colour).max()) <= _COLOR_TOLERANCE
    max_start = max(4, round(ishort * 0.02))
    widths: dict[str, int] = {}
    shadow_sides = 0
    for side, strip in zip(SIDES, strips, strict=True):
        axis_len = iw if side in ("left", "right") else ih
        limit = min(strip.shape[1], int(axis_len * (_MAX_SURROUND_FRACTION + _MAX_BORDER_FRACTION)))
        profile = (rgb.maximum(np.abs(strip[:, :limit] - inner_colour)) > _COLOR_TOLERANCE).mean(axis=0)
        found = _find_band(profile, axis_len, max_start)
        if not found:
            continue
        width, end = found
        in_start = end - width
        if in_start >= 1:
            gap = strip[:, :in_start]
            gap_med = np.median(gap.reshape(-1, 3), axis=0)
            if (float(gap_med.max()) <= min(float(outer_colour.max()), float(inner_colour.max())) - 18.0
                    and float(np.ptp(gap_med)) <= 35.0):
                shadow_sides += 1
        elif same_tone:
            continue
        widths[side] = width

    if len(widths) < 3 or (same_tone and shadow_sides < 3):
        return None, True
    if float(np.median(list(widths.values()))) < max(_MIN_BORDER_LINES, round(ishort * 0.018)):
        return None, True

    sides_share = (widths["left"] + widths["right"]) / iw if "left" in widths and "right" in widths else None
    ends_share = (widths["top"] + widths["bottom"]) / ih if "top" in widths and "bottom" in widths else None
    lr_asym = None
    if "left" in widths and "right" in widths and widths["left"] + widths["right"] > 0:
        lr_asym = abs(widths["left"] - widths["right"]) / (widths["left"] + widths["right"])
    worst = _axis_worst(widths) if (sides_share is not None or ends_share is not None) else None
    return _InnerBorder(inner_colour, widths, shadow_sides, worst, lr_asym, sides_share, ends_share), True


def _inner_framed(inner: np.ndarray) -> bool:
    """Detect a 1971 or 1975 Topps framed card hidden inside a wide or nested surround."""
    from card_grading import centering

    ih, iw = inner.shape[:2]
    ishort = min(ih, iw)
    if ishort < 50:
        return False
    # Fast single-side pre-screen: both framed designs require a sustained white rule on all four sides.
    depth = min(ishort // 2, round(iw * centering.FRAME_SEARCH_FRACTION))
    if depth < _MIN_BORDER_LINES:
        return False
    rows = np.linspace(0.08 * ih, 0.92 * ih, boundary.SAMPLES, endpoint=False, dtype=int)
    strip = inner[rows, :depth].astype(np.int16)
    lo, hi = rgb.minimum(strip), rgb.maximum(strip)
    white = ((lo >= centering.WHITE_MIN) & (hi - lo <= centering.WHITE_SPREAD)
             & (strip[:, :, 2] - strip[:, :, 0] <= centering.DARK_WHITE_BLUE))
    if float(white.mean(axis=0).max()) < 0.5:
        return False
    face = centering.BorderAnalysis(inner)
    return centering._measure_frame(face, "", centering._dark_framed, centering._framed) is not None


def _outer_bezel_colour(pixels: np.ndarray, starts: dict[str, int]) -> np.ndarray | None:
    """Sample the exterior band outside ``start`` on sides that show an outer rim."""
    sides = [side for side, st in starts.items() if st >= 2]
    if len(sides) < 2:
        return None
    depth = max(starts[s] for s in sides)
    strips = dict(zip(SIDES, boundary._strips(pixels, depth), strict=True))
    samples = []
    for side in sides:
        st = starts[side]
        # Avoid any thin shadow directly adjacent to the card or backing edge.
        take = max(1, st - min(3, st // 2))
        samples.append(strips[side][:, :take].reshape(-1, 3))
    ring = np.concatenate(samples)
    colour = np.median(ring, axis=0).astype(np.float32)
    if float((rgb.maximum(np.abs(ring - colour)) > _COLOR_TOLERANCE).mean()) > _MAX_BORDER_NOISE:
        return None
    return colour


def _rounded_inner_corners(pixels: np.ndarray, marks: dict[str, tuple[int, int]], colour: np.ndarray,
                           *, frac: float = 0.008) -> bool:
    """Check whether >=3 inner rectangle corners remain filled with the outer surround colour."""
    h, w = pixels.shape[:2]
    r = max(3, round(min(h, w) * frac))
    left, right = marks["left"][1], marks["right"][1]
    top, bottom = marks["top"][1], marks["bottom"][1]
    if h - top - bottom <= 4 * r or w - left - right <= 4 * r:
        return False
    corners = (
        pixels[top:top + r, left:left + r],
        pixels[top:top + r, w - right - r:w - right],
        pixels[h - bottom - r:h - bottom, left:left + r],
        pixels[h - bottom - r:h - bottom, w - right - r:w - right],
    )
    hits = 0
    for patch in corners:
        match = rgb.outside_mask(patch, colour, _COLOR_TOLERANCE) == 0
        if float(match.mean()) >= 0.75:
            hits += 1
    return hits >= 3


def _has_graduated_shadow(outer_prof: np.ndarray, span: int) -> bool:
    """Return True for a multi-pixel monotonic darkening in scanner backing outside the paper."""
    if len(outer_prof) < max(6, span + 1):
        return False
    # Exclude the final pixel touching the paper edge where interpolation blends into bright stock.
    shade = outer_prof[:-1].mean(axis=1)
    edge_k = max(2, min(span, len(shade) // 3))
    outside = np.median(outer_prof[:edge_k], axis=0)
    if not _scanner_backing_colour(outside):
        return False
    drop = float(shade[:edge_k].mean() - shade[-edge_k:].mean())
    if drop < 15.0:
        return False
    diffs = np.diff(shade)
    needed = min(span, max(4, len(diffs) - 2))
    dec = diffs < -1.0
    if int(np.count_nonzero(dec)) < needed:
        return False
    # A single sharp step between two flat nested mats is not a graduated shadow.
    return float((-diffs[dec]).sum() - (-diffs).max()) >= 10.0


def _aligned_window_profiles(strip: np.ndarray, paper_colour: np.ndarray,
                             start: int, width: int, span: int
                             ) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Align scanlines to local paper boundaries so small tilt does not smear narrow rules or shadows."""
    end = start + width
    depth = strip.shape[1]
    ink_len = span * 6
    if end + ink_len > depth:
        return None, None
    # Stay inside the central 67% of the 0.08..0.92 strip to avoid large corner radii.
    n = strip.shape[0]
    mid_slice = strip[n // 6:n - n // 6]
    is_paper = rgb.maximum(np.abs(mid_slice - paper_colour)) <= _COLOR_TOLERANCE
    mid = start + width // 2
    if mid <= 0 or mid >= depth - 1:
        return None, None
    in_rows = is_paper[:, mid]
    min_rows = max(12, len(mid_slice) // 4)
    if int(in_rows.sum()) < min_rows:
        return None, None
    sub = mid_slice[in_rows]
    sub_paper = is_paper[in_rows]
    out_non = ~sub_paper[:, mid::-1]
    p_start = np.where(out_non.any(axis=1), mid - out_non.argmax(axis=1) + 1, 0)
    in_non = ~sub_paper[:, mid:]
    has_in = in_non.any(axis=1)
    p_end = mid + in_non.argmax(axis=1)
    tol = max(6, round(0.30 * width))
    valid = has_in & (np.abs((p_end - p_start) - width) <= tol)
    if int(valid.sum()) < min_rows:
        return None, None
    sub = sub[valid]
    p_start = p_start[valid]
    p_end = p_end[valid]

    outer_prof: np.ndarray | None = None
    s_med = int(np.median(p_start))
    if s_med >= 2:
        have_out = p_start >= s_med
        if int(have_out.sum()) >= max(8, len(sub) // 4):
            rows_out = sub[have_out]
            starts_out = p_start[have_out]
            idx = starts_out[:, None] - s_med + np.arange(s_med)[None, :]
            outer_prof = np.median(rows_out[np.arange(len(rows_out))[:, None], idx], axis=0)

    ink_prof: np.ndarray | None = None
    have_in = p_end + ink_len <= depth
    if int(have_in.sum()) >= max(8, len(sub) // 4):
        rows_in = sub[have_in]
        ends_in = p_end[have_in]
        idx = ends_in[:, None] + np.arange(ink_len)[None, :]
        ink_prof = np.median(rows_in[np.arange(len(rows_in))[:, None], idx], axis=0)
    return outer_prof, ink_prof


def _outlined_ink_stripe(ink: np.ndarray, span: int) -> np.ndarray | None:
    """Find a narrow chromatic ink stripe flanked closely by two darker printed rules."""
    chroma = np.ptp(ink, axis=1)
    runs = np.lib.stride_tricks.sliding_window_view(chroma[:span * 4], span).min(axis=1)
    best: tuple[float, np.ndarray] | None = None
    for lo in range(1, len(runs)):
        if runs[lo] < 35.0:
            continue
        hi = lo + span
        colour = np.median(ink[lo:hi], axis=0)
        limit = min(95.0, float(colour.max()) * 0.7)
        if float(ink[:lo].max(axis=1).min()) >= limit:
            continue
        # Require a narrow stripe so a wide colored card border abutting a dark
        # photograph cannot masquerade as an outlined printed photo window.
        same = rgb.maximum(np.abs(ink[lo:] - colour)) <= _COLOR_TOLERANCE
        ends = np.flatnonzero(~same)
        # A JPEG transition can be both dark and chromatic. Keep searching
        # until at least a full span agrees with the stripe colour. Otherwise
        # the outer transition itself can be counted as the second rule.
        if not ends.size or not span <= int(ends[0]) <= span * 3:
            continue
        hi_end = lo + int(ends[0])
        inner_window = ink[hi_end:min(len(ink), hi_end + span * 2)]
        if len(inner_window) and float(inner_window.max(axis=1).min()) < limit:
            score = float(runs[lo])
            if best is None or score > best[0]:
                best = (score, colour)
    return None if best is None else best[1]


def _printed_photo_window(pixels: np.ndarray, paper_colour: np.ndarray,
                          marks: dict[str, tuple[int, int]], span: int, *,
                          inner: _InnerBorder | None = None, shadow: bool = False) -> bool:
    """Distinguish a rounded ink frame from a second physical perimeter.

    Look for a graduated scanner shadow *outside* the paper (paired with
    scanner backing, another shadow, or a clipped edge opposite it). A
    repeated short band of matching chromatic ink inside the paper must also
    be separated from both the paper and the picture by darker printed rules.
    A colour, a radius or a dark line alone is never sufficient.
    """
    short = min(pixels.shape[:2])
    # A full inner band has a separate width estimate. Do not let a short
    # slice from the middle of a broad coloured border pass as a pinstripe.
    if inner is not None and max(inner.widths.values()) > round(0.02 * short):
        return False
    tilt_pad = round(short * 0.03)
    depth = min(short // 2, max(end for _, end in marks.values()) + span * 6 + tilt_pad)
    if depth <= max(end for _, end in marks.values()) + span * 6:
        depth = max(end for _, end in marks.values()) + span * 6
        if short < 2 * depth:
            return False
    shadows, backing_sides, stripes = set(), set(), []
    for side, strip in zip(SIDES, boundary._strips(pixels, depth), strict=True):
        width, end = marks[side]
        start = end - width
        outer_prof, ink = _aligned_window_profiles(strip, paper_colour, start, width, span)
        if outer_prof is not None:
            if _has_graduated_shadow(outer_prof, span):
                shadows.add(side)
            edge_k = max(1, min(span, len(outer_prof)))
            if _scanner_backing_colour(np.median(outer_prof[:edge_k], axis=0)):
                backing_sides.add(side)
        if ink is not None:
            stripe = _outlined_ink_stripe(ink, span)
            if stripe is not None:
                stripes.append(stripe)
    opposites = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
    if not any(
        opposites[s] in shadows or opposites[s] in backing_sides
        or (marks[opposites[s]][1] - marks[opposites[s]][0]) <= 1
        for s in shadows
    ):
        return False
    # Overruling a second perimeter or an apparent edge shadow requires
    # the same outlined ink on all four sides, including the suspect band.
    if inner is not None:
        return len(stripes) == 4 and all(np.abs(s - inner.colour).max() <= _COLOR_TOLERANCE for s in stripes)
    required = 4 if shadow else 3
    return any(sum(np.abs(s - ref).max() <= _COLOR_TOLERANCE for s in stripes) >= required for ref in stripes)


def _card_edge_shadow(pixels: np.ndarray, marks: dict[str, tuple[int, int]], colour: np.ndarray,
                      *, bright_outer: bool) -> bool:
    """Detect a thin neutral shadow at the inner edge of a surround on >=3 sides."""
    h, w = pixels.shape[:2]
    short = min(h, w)
    max_shadow = max(4, round(short * 0.012))
    probe = max(3, round(short * 0.006))
    depth = min(short // 2, max(end for _, end in marks.values()) + max_shadow + probe + 1)
    strips = dict(zip(SIDES, boundary._strips(pixels, depth), strict=True))
    hits = 0
    for side in SIDES:
        width, line = marks[side]
        if line + max_shadow + probe > depth:
            continue
        strip = strips[side]
        shadow_band = strip[:, line:line + max_shadow]
        after = np.median(strip[:, line + max_shadow:line + max_shadow + probe].reshape(-1, 3), axis=0)
        col_med = np.median(shadow_band, axis=0)
        col_luma = col_med.mean(axis=1)
        colour_luma = float(colour.mean())
        after_luma = float(after.mean())
        darker = ((col_med.max(axis=1) <= min(float(colour.max()), float(after.max())) - 20.0)
                  & (np.ptp(col_med, axis=1) <= 30.0))
        # A real card-edge shadow can also sit brighter than a dark full-bleed
        # print: require >=2 consecutive columns on a flat luma shelf (allowing
        # 2x2 JPEG chroma bleed on the pixel touching saturated artwork) distinct
        # from both the outer surround and the inner print so a blur/JPEG ramp never fires.
        step = ((col_med.max(axis=1) <= float(colour.max()) - 25.0)
                & (np.ptp(col_med, axis=1) <= 30.0)
                & (np.abs(col_med - colour).max(axis=1) >= 35.0)
                & (np.abs(col_med - after).max(axis=1) >= 35.0))
        step_shelf = ((col_luma <= colour_luma - 25.0)
                      & (np.abs(col_luma - after_luma) >= 25.0)
                      & (np.ptp(col_med, axis=1) <= 55.0)
                      & (np.abs(col_med - colour).max(axis=1) >= 35.0)
                      & (np.abs(col_med - after).max(axis=1) >= 35.0))
        if bright_outer:
            # Exclude a deep-black printed border rule on light/mid paper stock.
            darker &= col_med.min(axis=1) >= 65.0
            step &= col_med.min(axis=1) >= 65.0
            step_shelf &= col_luma >= 65.0
        has_trough = bool(darker.any() and not darker[-1])
        step_pair = ((step[:-1] & step[1:] & (np.abs(col_med[:-1] - col_med[1:]).max(axis=1) <= 15.0))
                     | (step[:-1] & step_shelf[1:] & (np.abs(col_luma[:-1] - col_luma[1:]) <= 10.0)))
        has_step = len(step) >= 2 and not step[-1] and not step_shelf[-1] and bool(step_pair.any())
        has_absorbed_seam = False
        if not (has_trough or has_step) and width >= max_shadow + probe + 2 and float(colour.min()) >= 60.0:
            # A card-edge shadow within _COLOR_TOLERANCE of a slate/cool surround can be
            # absorbed into the final columns of marks (or straddle ``line`` under JPEG).
            before_med = np.median(strip[:, line - max_shadow - probe:line - max_shadow].reshape(-1, 3), axis=0)
            if float(np.abs(before_med - colour).max()) <= 8.0:
                seam_med = np.median(strip[:, line - max_shadow:line + max_shadow], axis=0)
                seam_luma = seam_med.mean(axis=1)
                seam_ptp = np.ptp(seam_med, axis=1)
                seam = ((seam_ptp <= 25.0)
                        & (np.abs(seam_med - colour).max(axis=1) >= 16.0)
                        & (np.abs(seam_med - after).max(axis=1) >= 35.0)
                        & ((seam_med.max(axis=1) <= float(colour.max()) - 16.0)
                           | (float(np.ptp(colour)) - seam_ptp >= 15.0)))
                seam_shelf = ((seam_ptp <= 55.0)
                              & (np.abs(seam_med - colour).max(axis=1) >= 16.0)
                              & (np.abs(seam_med - after).max(axis=1) >= 35.0)
                              & (np.abs(seam_luma - after_luma) >= 25.0))
                if bright_outer:
                    seam &= seam_med.min(axis=1) >= 65.0
                    seam_shelf &= seam_luma >= 65.0
                pair = ((seam[:-1] & seam[1:] & (np.abs(seam_med[:-1] - seam_med[1:]).max(axis=1) <= 18.0))
                        | (seam[:-1] & seam_shelf[1:] & (np.abs(seam_luma[:-1] - seam_luma[1:]) <= 10.0)))
                near_edge = pair[max(0, max_shadow - 4):min(len(pair), max_shadow + 2)]
                has_absorbed_seam = (
                    not bool(seam[0]) and not bool(seam[-1])
                    and not bool(seam_shelf[-1]) and bool(near_edge.any())
                )
        if has_trough or has_step or has_absorbed_seam:
            hits += 1
    return hits >= 3


def _warm_white_handled(colour: np.ndarray, outer: np.ndarray) -> bool:
    """Defer narrow backing on warm white paper to centering._backing_counted so physical corners survive."""
    return (float(colour.min()) >= 195.0 and float(np.ptp(colour)) <= 40.0
            and float(colour[2] - colour[0]) <= 4.0
            and float((colour[0] - colour[2]) - (outer[0] - outer[2])) >= 22.0)


def _step_outer_depth(strip: np.ndarray, end: int, outer: np.ndarray, inner: np.ndarray, span: int) -> int:
    """Return the outer plateau width when ``strip[:, :end]`` has a sharp step from ``outer`` to ``inner``."""
    col_med = np.median(strip[:, :end], axis=0)
    step_mag = float(np.abs(outer - inner).max())
    if step_mag < 6.0 or end < 2 * span:
        return 0
    d_outer = np.abs(col_med - outer).max(axis=1)
    d_inner = np.abs(col_med - inner).max(axis=1)
    closer_outer = d_outer < d_inner
    if not closer_outer[1]:
        return 0
    after_run = np.flatnonzero(~closer_outer[1:])
    if not after_run.size:
        return 0
    boundary_pos = 1 + int(after_run[0])
    if boundary_pos < span + 1 or boundary_pos + span >= end:
        return 0
    if float(np.median(d_outer[1:boundary_pos])) > 0.35 * step_mag:
        return 0
    lo_idx = max(1, boundary_pos - max(2, span // 2))
    hi_idx = min(end - 1, boundary_pos + max(2, span // 2))
    local_jump = float(np.abs(col_med[lo_idx] - col_med[hi_idx]).max())
    return boundary_pos if local_jump >= 0.6 * step_mag else 0


def _consistent_shift(items: list[np.ndarray], min_mag: float, tol: float) -> bool:
    if len(items) < 3:
        return False
    shift = np.median(items, axis=0)
    return (float(np.max(np.abs(shift))) >= min_mag
            and sum(float(np.max(np.abs(change - shift))) <= tol for change in items) >= 3)


def _similar_backing(pixels: np.ndarray, colour: np.ndarray, marks: dict[str, tuple[int, int]], span: int,
                     *, outer_count: int = 0, outer_colour: np.ndarray | None = None) -> bool:
    """Veto a consistent tone change inside an apparently solid border that absorbed scanner backing.

    Scanner backing (cool grey, bright white flatbed lid, or warm backing) may
    differ from light paper by less than ``_COLOR_TOLERANCE``, causing the outer
    backing strip to merge into the measured border. Preserve thin neutral edge
    darkening or handling grime on bare white paper while rejecting absorbed
    cool backing, brighter exterior backing, and wide sharp-stepped darker
    backing. These samples cannot give us a physical edge location or a
    replacement measurement.
    """
    short = min(pixels.shape[:2])
    depth = max(end for _, end in marks.values())
    wide_step_min = round(0.020 * short)
    cool_or_grey_changes: list[np.ndarray] = []
    cool_colour_shifts: list[np.ndarray] = []
    brighter_changes: list[np.ndarray] = []
    brighter_colour_shifts: list[np.ndarray] = []
    wide_darker_changes: list[np.ndarray] = []
    partial_candidates: list[tuple[np.ndarray, np.ndarray]] = []
    for side, strip in zip(SIDES, boundary._strips(pixels, depth), strict=True):
        width, end = marks[side]
        if end - width > 1 or width < 2 * span:
            continue
        outer = np.median(strip[:, 1:1 + span], axis=(0, 1))
        is_cool = _cool_scanner_backing(outer)
        is_scanner = _scanner_backing_colour(outer)
        is_light_bed = _light_surround_colour(outer)
        if not (is_scanner or is_light_bed):
            continue
        if is_scanner and _warm_white_handled(colour, outer):
            continue
        partial_candidates.append((outer, outer - colour))
        if is_cool:
            cool_colour_shifts.append(outer - colour)
        elif is_light_bed:
            c_shift = outer - colour
            if float(c_shift.mean()) >= 6.0 and float(c_shift.min()) >= -2.0:
                brighter_colour_shifts.append(c_shift)
        if width < 4 * span:
            continue
        inner = np.median(strip[:, end - 2 * span:end - span], axis=(0, 1))
        change = outer - inner
        partial_candidates.append((outer, change))
        if is_cool or (is_scanner and _scanner_backing_colour(inner)):
            cool_or_grey_changes.append(change)
        elif is_light_bed:
            if float(change.mean()) >= 6.0 and float(change.min()) >= -2.0:
                brighter_changes.append(change)
            elif (float(np.max(np.abs(change))) >= 6.0
                  and _step_outer_depth(strip, end, outer, inner, span) >= wide_step_min):
                wide_darker_changes.append(change)
    if outer_count in (2, 3) and outer_colour is not None:
        oc_scanner = _scanner_backing_colour(outer_colour)
        oc_light = _light_surround_colour(outer_colour)
        if oc_scanner or oc_light:
            min_change = 4.0 if oc_scanner else 6.0
            for outer, change in partial_candidates:
                if float(np.max(np.abs(outer - outer_colour))) <= 6.0 and float(np.max(np.abs(change))) >= min_change:
                    return True
    if _consistent_shift(cool_or_grey_changes, 4.0, 2.0):
        return True
    if _consistent_shift(brighter_changes, 6.0, 3.0):
        return True
    if _consistent_shift(wide_darker_changes, 6.0, 3.0):
        return True
    if outer_count <= 1 and _consistent_shift(cool_colour_shifts, 8.0, 3.0):
        return True
    if outer_count <= 1 and _consistent_shift(brighter_colour_shifts, 8.0, 3.0):
        return True
    return False


def is_surround_border(pixels: np.ndarray, colour: np.ndarray, marks: dict[str, tuple[int, int]],
                       *, _outer_hint: tuple[int, np.ndarray | None] | None = None) -> bool:
    """Return True when ``marks`` measures a wide or nested surround instead of the card border."""
    h, w = pixels.shape[:2]
    short = min(h, w)
    if short < boundary.MIN_SIDE or len(marks) != 4:
        return False

    span = max(_MIN_BORDER_LINES, round(0.006 * short))
    widths = {side: width for side, (width, _) in marks.items()}
    starts = {side: end - width for side, (width, end) in marks.items()}
    if sum(width >= 2 * span for width in widths.values()) < 3:
        return False

    outer_count = _outer_hint[0] if _outer_hint is not None else sum(st >= 2 for st in starts.values())
    no_outer = outer_count <= 1
    has_outer = outer_count >= 2
    outer_sampled = False
    outer_colour: np.ndarray | None = None
    outer_is_scanner = False

    def load_outer() -> tuple[np.ndarray | None, bool]:
        nonlocal outer_sampled, outer_colour, outer_is_scanner
        if not outer_sampled:
            outer_colour = _outer_hint[1] if _outer_hint is not None else _outer_bezel_colour(pixels, starts)
            outer_is_scanner = outer_colour is not None and _scanner_backing_colour(outer_colour)
            outer_sampled = True
        return outer_colour, outer_is_scanner

    if _outer_hint is None:
        if no_outer and _similar_backing(pixels, colour, marks, span, outer_count=outer_count):
            return True
        if outer_count in (2, 3):
            oc, _ = load_outer()
            if oc is not None and _similar_backing(
                pixels, colour, marks, span, outer_count=outer_count, outer_colour=oc
            ):
                return True
    if not _surround_colour(colour):
        return False

    outer_worst = _axis_worst(widths)
    width_values = list(widths.values())
    uniform_band = (min(width_values) >= round(0.03 * short)
                    and max(width_values) - min(width_values) <= max(4, round(0.008 * short)))
    uniform_wide = (min(width_values) >= round(0.04 * short)
                    and max(width_values) - min(width_values) <= max(4, round(0.008 * short)))
    near_centered_band = (uniform_band
                          or (outer_worst <= 60.0 and min(width_values) >= round(0.025 * short)))

    top, bottom = marks["top"][1], marks["bottom"][1]
    left, right = marks["left"][1], marks["right"][1]
    ih, iw = h - top - bottom, w - left - right
    if min(ih, iw) >= max(boundary.MIN_SIDE, round(0.35 * short)):
        inner = pixels[top:h - bottom, left:w - right]
        inner_border, sampled_plain = _inner_border(inner, colour)
        if inner_border is not None:
            oc, scanner_outer = load_outer()
            bluer_bed = ((_neutral_bed(colour) or _cool_bed(colour)) and oc is not None
                         and float(colour[2] - colour[0]) > float(oc[2] - oc[0]) + 4.0)
            if (_neutral_bed(colour) or _dark_bed(colour) or _cool_bed(colour)) and (not scanner_outer or bluer_bed):
                return True
            # Preserve genuine double-bordered cards on ordinary scanner backing
            # while rejecting flatbed/bezel surrounds and nested paper frames.
            if _paper_like(inner_border.colour):
                paper_card_frame = ((inner_border.sides_share or 0.0) >= 0.08
                                    and (inner_border.ends_share or 0.0) >= 0.06)
                if (no_outer or not scanner_outer or inner_border.shadow_sides >= 3
                        or uniform_band or paper_card_frame
                        or (inner_border.worst is not None and inner_border.worst >= outer_worst + 5.0)):
                    return True
            if has_outer and oc is not None and not scanner_outer:
                return True
            # On some vintage cards (e.g. 1981 Fleer), the outlined ink is
            # wide enough to fill the inner probe. Check it before interpreting
            # the rules, small width differences or rounded picture as stock.
            if (has_outer and _outer_hint is None and _paper_like(colour)
                    and not _paper_like(inner_border.colour) and _rounded_inner_corners(pixels, marks, colour)
                    and _printed_photo_window(pixels, colour, marks, span, inner=inner_border)):
                return False
            if (near_centered_band and inner_border.shadow_sides >= 3
                    and _card_edge_shadow(pixels, marks, colour, bright_outer=scanner_outer or _bright_bed(colour))):
                return True
            # Three runs of colour inside the artwork can be isolated
            # printed shapes. On stock with genuine scanner backing, require
            # opposing spans on both axes or another physical cue before
            # treating that asymmetry as a second card.
            use_asymmetry = (len(inner_border.widths) == 4 or not scanner_outer
                             or inner_border.shadow_sides >= 2 or _surround_colour(inner_border.colour))
            if (use_asymmetry and inner_border.worst is not None and outer_worst <= 56.0
                    and inner_border.worst >= max(58.0, outer_worst + 5.0)):
                return True
            if (use_asymmetry and inner_border.lr_asymmetry is not None and inner_border.lr_asymmetry >= 0.06
                    and outer_worst <= 56.0):
                return True
            if no_outer and uniform_wide and (
                _dark_bed(inner_border.colour)
                or (not _paper_like(colour)
                    and (inner_border.sides_share or 0.0) >= 0.05
                    and (inner_border.ends_share or 0.0) >= 0.04)
            ):
                return True
            if _rounded_inner_corners(pixels, marks, colour, frac=0.015 if scanner_outer else 0.008):
                return True
        elif not sampled_plain and (_neutral_bed(colour) or _dark_bed(colour) or _cool_bed(colour) or uniform_band):
            if _inner_framed(inner):
                return True

    # No separate inner border (for example, a borderless full-bleed card inside a surround).
    if no_outer:
        if _neutral_bed(colour) and min(width_values) >= round(0.03 * short):
            if (uniform_band
                    or (_cool_bed(colour) and outer_worst <= 60.0)
                    or _rounded_inner_corners(pixels, marks, colour)
                    or _card_edge_shadow(pixels, marks, colour, bright_outer=False)):
                return True
        if _dark_bed(colour):
            if ((outer_worst <= 60.0 and _rounded_inner_corners(pixels, marks, colour))
                    or _card_edge_shadow(pixels, marks, colour, bright_outer=False)):
                return True
        if uniform_wide and _scanner_backing_colour(colour):
            return True
        if ((_bright_bed(colour) or _warm_bed(colour) or _cool_bed(colour))
                and min(width_values) >= round(0.03 * short)
                and (uniform_band or outer_worst <= 60.0)):
            if (_rounded_inner_corners(pixels, marks, colour, frac=0.015 if _paper_like(colour) else 0.008)
                    or _card_edge_shadow(pixels, marks, colour,
                                         bright_outer=_bright_bed(colour) or _paper_like(colour))):
                return True
        return False

    if has_outer:
        oc, scanner_outer = load_outer()
        if not scanner_outer:
            if _neutral_bed(colour) and min(width_values) >= round(0.025 * short):
                return True
            if _cool_bed(colour) and oc is not None and not _dark_bed(oc):
                if uniform_band or (min(width_values) >= round(0.025 * short) and (
                    _rounded_inner_corners(pixels, marks, colour)
                    or _card_edge_shadow(pixels, marks, colour, bright_outer=False)
                )):
                    return True
            if _dark_bed(colour):
                if ((outer_worst <= 60.0 and _rounded_inner_corners(pixels, marks, colour))
                        or _card_edge_shadow(pixels, marks, colour, bright_outer=False)):
                    return True
            radius = 0.008 if oc is not None else 0.015
            probe_shadow = near_centered_band
            bright_outer = _bright_bed(colour) or oc is None
        else:
            # Preserve small rounded photo windows and black printed rules
            # on ordinary narrow scanner backing.
            neutral = _neutral_bed(colour) and min(width_values) >= round(0.025 * short)
            if neutral and oc is not None and float(colour[2] - colour[0]) > float(oc[2] - oc[0]) + 4.0:
                return True
            radius = 0.015
            probe_shadow = near_centered_band or neutral
            bright_outer = not _dark_bed(colour)
        rounded = outer_worst <= 60.0 and _rounded_inner_corners(pixels, marks, colour, frac=radius)
        shadow = probe_shadow and _card_edge_shadow(pixels, marks, colour, bright_outer=bright_outer)
        if not rounded:
            return shadow
        # A softened black rule can itself look like an inner shadow.
        return not ((scanner_outer or oc is None) and _outer_hint is None and _paper_like(colour)
                    and _printed_photo_window(pixels, colour, marks, span, shadow=shadow))

    return False


def _meet(vert: tuple[float, float], horiz: tuple[float, float],
          shape: tuple[int, int], *, is_left: bool, is_top: bool) -> tuple[float, float]:
    h, w = shape
    row = 0.0 if is_top else h - 1.0
    col = 0.0 if is_left else w - 1.0
    for _ in range(4):
        from_side = vert[0] * row + vert[1]
        col = from_side if is_left else (w - 1.0) - from_side
        from_end = horiz[0] * col + horiz[1]
        row = from_end if is_top else (h - 1.0) - from_end
    return col, row


def _sloped_outer_colour(pixels: np.ndarray, edges: dict[str, dict]) -> np.ndarray | None:
    """Sample the exterior bezel outside sloped fitted edges using only real source pixels."""
    h, w = pixels.shape[:2]
    samples = []
    for side in SIDES:
        edge = edges.get(side)
        if not edge or not edge.get("seen") or edge.get("line") is None:
            continue
        slope, intercept = edge["line"]
        length = h if side in ("left", "right") else w
        depth_max = w if side in ("left", "right") else h
        coords = np.linspace(0.2 * length, 0.8 * length, 80, endpoint=False, dtype=int)
        for pos in coords:
            at = round(slope * float(pos) + intercept)
            if at < 4 or at >= depth_max // 4:
                continue
            take = max(1, at - min(3, at // 2))
            if side == "left":
                samples.append(pixels[pos, :take])
            elif side == "right":
                samples.append(pixels[pos, w - take:w])
            elif side == "top":
                samples.append(pixels[:take, pos])
            else:
                samples.append(pixels[h - take:h, pos])
    if not samples:
        return None
    ring = np.concatenate(samples).astype(np.float32)
    colour = np.median(ring, axis=0).astype(np.float32)
    if float((rgb.maximum(np.abs(ring - colour)) > _COLOR_TOLERANCE).mean()) > _MAX_BORDER_NOISE:
        return None
    return colour


def _straightened_interior(pixels: np.ndarray, edges: dict[str, dict]
                           ) -> tuple[np.ndarray, np.ndarray | None] | None:
    """Straighten the strictly inscribed interior of four coherently sloped edges without extrapolation."""
    h, w = pixels.shape[:2]
    short = min(h, w)
    lines = {}
    for side in SIDES:
        edge = edges.get(side)
        if not edge or edge.get("line") is None:
            return None
        slope, intercept = edge["line"]
        length = h if side in ("left", "right") else w
        if slope * (length / 2.0) + intercept < 0.0:
            return None
        lines[side] = (slope, intercept)
    signed = [lines["left"][0], -lines["right"][0], -lines["top"][0], lines["bottom"][0]]
    if np.ptp(signed) > 0.015:
        return None
    angle = atan(float(np.median(signed)))
    if not 0.005 <= abs(angle) <= 0.16:
        return None
    tl = _meet(lines["left"], lines["top"], (h, w), is_left=True, is_top=True)
    tr = _meet(lines["right"], lines["top"], (h, w), is_left=False, is_top=True)
    bl = _meet(lines["left"], lines["bottom"], (h, w), is_left=True, is_top=False)
    width = round(hypot(tr[0] - tl[0], tr[1] - tl[1]))
    height = round(hypot(bl[0] - tl[0], bl[1] - tl[1]))
    c, s = cos(angle), sin(angle)
    u, v = tl
    # If diagonal corners of a skewed surround clip slightly past the raster
    # boundary while all four edges lie inside, trim inward by the minimum
    # integer pixels needed so every output pixel still samples real pixels.
    max_trim = max(4, round(short * 0.02))
    dl = dr = dt = db = 0
    for _ in range(4):
        w_now = width - dl - dr
        h_now = height - dt - db
        if min(w_now, h_now) < max(boundary.MIN_SIDE, round(short * 0.5)):
            return None
        u_now = u + c * dl + s * dt
        v_now = v - s * dl + c * dt
        pts = [(u_now + c * i + s * j, v_now - s * i + c * j)
               for i in (0.5, w_now - 0.5) for j in (0.5, h_now - 0.5)]
        if all(0.0 <= cx <= w - 1.0 and 0.0 <= cy <= h - 1.0 for cx, cy in pts):
            break
        left_min_x = min(pts[0][0], pts[1][0])
        right_max_x = max(pts[2][0], pts[3][0])
        top_min_y = min(pts[0][1], pts[2][1])
        bot_max_y = max(pts[1][1], pts[3][1])
        if left_min_x < 0.0:
            dl += ceil(-left_min_x / c)
        if right_max_x > w - 1.0:
            dr += ceil((right_max_x - (w - 1.0)) / c)
        if top_min_y < 0.0:
            dt += ceil(-top_min_y / c)
        if bot_max_y > h - 1.0:
            db += ceil((bot_max_y - (h - 1.0)) / c)
        if max(dl, dr, dt, db) > max_trim:
            return None
    width -= dl + dr
    height -= dt + db
    if min(width, height) < max(boundary.MIN_SIDE, round(short * 0.5)) or width > w or height > h:
        return None
    u = u + c * dl + s * dt
    v = v - s * dl + c * dt
    # Require every output pixel centre to sample strictly inside the real source raster.
    if not all(0.0 <= u + c * i + s * j <= w - 1.0 and 0.0 <= v - s * i + c * j <= h - 1.0
               for i in (0.5, width - 0.5) for j in (0.5, height - 0.5)):
        return None
    rect = np.asarray(
        Image.fromarray(pixels).transform(
            (width, height), Image.Transform.AFFINE, (c, s, u, -s, c, v), Image.Resampling.BILINEAR
        )
    )
    return rect, _sloped_outer_colour(pixels, edges)


def fitted_edges_on_surround(pixels: np.ndarray, edges: dict[str, dict]) -> bool:
    """Fallback exclusion for ``condition._outline`` when plain centering did not run.

    Catches a nested bezel-to-backing seam (for example, when a wide bezel
    straddles the border sampling ring so ``BorderAnalysis.sample`` is non-plain)
    without affecting genuine full-bleed, two-colour or heavy-print cards.
    """
    h, w = pixels.shape[:2]
    short = min(h, w)
    if short < boundary.MIN_SIDE:
        return False
    offsets: dict[str, int] = {}
    seen_count = 0
    max_shift = 0.0
    for side in SIDES:
        edge = edges.get(side)
        if edge and edge.get("seen") and edge.get("line") is not None:
            slope, intercept = edge["line"]
            length = h if side in ("left", "right") else w
            mid = length / 2.0
            at = round(slope * mid + intercept)
            if at >= short // 4:
                return False
            if at >= 2:
                seen_count += 1
                offsets[side] = at
                max_shift = max(max_shift, abs(slope) * length)
                continue
        offsets[side] = 0
    if seen_count < 2:
        return False

    work = pixels
    outer_hint: tuple[int, np.ndarray | None] | None = None
    if max_shift > 2.0:
        straight = _straightened_interior(pixels, edges)
        if straight is not None:
            work, oc = straight
            h, w = work.shape[:2]
            short = min(h, w)
            offsets = dict.fromkeys(SIDES, 0)
            outer_hint = (seen_count, oc)

    skip = max(2, round(short * 0.004))
    band = max(4, round(short * 0.012))
    probe_depth = max(offsets.values()) + skip + band
    depth = min(short // 2, max(offsets.values()) + round(max(h, w) * (_MAX_SURROUND_FRACTION + _MAX_BORDER_FRACTION)))
    if depth <= probe_depth:
        return False
    probe_strips = dict(zip(SIDES, boundary._strips(work, probe_depth), strict=True))
    samples = [probe_strips[s][:, offsets[s] + skip:offsets[s] + skip + band].reshape(-1, 3) for s in SIDES]
    ring = np.concatenate(samples)
    band_colour = np.median(ring, axis=0).astype(np.float32)
    if (not _surround_colour(band_colour)
            or float((rgb.maximum(np.abs(ring - band_colour)) > _COLOR_TOLERANCE).mean()) > _MAX_BORDER_NOISE):
        return False

    strips = dict(zip(SIDES, boundary._strips(work, depth), strict=True))

    marks: dict[str, tuple[int, int]] = {}
    for side in SIDES:
        axis_len = w if side in ("left", "right") else h
        start = offsets[side]
        strip = strips[side]
        limit = min(strip.shape[1], start + int(axis_len * _MAX_BORDER_FRACTION))
        profile = (rgb.maximum(np.abs(strip[:, start:limit] - band_colour)) > _COLOR_TOLERANCE).mean(axis=0)
        found = _find_band(profile, axis_len, max(3, skip))
        if not found:
            return False
        width, rel_end = found
        marks[side] = (width, start + rel_end)
    return is_surround_border(work, band_colour, marks, _outer_hint=outer_hint)
