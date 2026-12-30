"""Detect wide or nested surrounds mistaken for a card border or physical edge.

A large backing margin or an outer bezel around a backing can fill the border
sampling ring so the card's outer edge looks like the first ink line and a
bezel-to-backing seam looks like four sharp corners. Withhold the ratio and
exclude the physical corner field when that happens; never strip, fill or
invent replacement measurements.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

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


def _surround_colour(colour: np.ndarray) -> bool:
    return _neutral_bed(colour) or _dark_bed(colour) or _bright_bed(colour) or _warm_bed(colour)


def _scanner_backing_colour(colour: np.ndarray) -> bool:
    """Light cool-neutral scanner backing outside a real card stock edge."""
    lo, hi = float(colour.min()), float(colour.max())
    spread = float(np.ptp(colour))
    blue_cast = float(colour[2] - colour[0])
    if blue_cast >= 4.0 and spread <= 65.0 and lo >= 120.0 and hi <= 230.0:
        return True
    return spread <= 28.0 and float(colour[0] - colour[2]) <= 4.0 and lo >= 150.0 and hi <= 225.0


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


def _rounded_inner_corners(pixels: np.ndarray, marks: dict[str, tuple[int, int]], colour: np.ndarray) -> bool:
    """Check whether >=3 inner rectangle corners remain filled with the outer surround colour."""
    h, w = pixels.shape[:2]
    r = max(3, round(min(h, w) * 0.008))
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
        _, line = marks[side]
        if line + max_shadow + probe > depth:
            continue
        strip = strips[side]
        shadow_band = strip[:, line:line + max_shadow]
        after = np.median(strip[:, line + max_shadow:line + max_shadow + probe].reshape(-1, 3), axis=0)
        col_med = np.median(shadow_band, axis=0)
        darker = ((col_med.max(axis=1) <= min(float(colour.max()), float(after.max())) - 20.0)
                  & (np.ptp(col_med, axis=1) <= 30.0))
        if bright_outer:
            # Exclude a deep-black printed border rule on white paper stock.
            darker &= col_med.min(axis=1) >= 65.0
        if darker.any() and not darker[-1]:
            hits += 1
    return hits >= 3


def _similar_backing(pixels: np.ndarray, marks: dict[str, tuple[int, int]], span: int) -> bool:
    """Veto a consistent tone change inside an apparently solid cool-grey border.

    Scanner backing may differ from grey paper by only a few channel values.
    Compare two bands away from the JPEG transition into the ink. Require
    the same shift on at least three sides. These samples cannot give us a
    physical edge location or a replacement measurement.
    """
    depth = max(end for _, end in marks.values())
    changes = []
    for side, strip in zip(SIDES, boundary._strips(pixels, depth), strict=True):
        width, end = marks[side]
        if end - width > 1 or width < 4 * span:
            continue
        outer = np.median(strip[:, 1:1 + span], axis=(0, 1))
        inner = np.median(strip[:, end - 2 * span:end - span], axis=(0, 1))
        if _scanner_backing_colour(outer) and _scanner_backing_colour(inner):
            changes.append(outer - inner)
    if len(changes) < 3:
        return False
    shift = np.median(changes, axis=0)
    return (float(np.max(np.abs(shift))) >= 4
            and sum(float(np.max(np.abs(change - shift))) <= 2 for change in changes) >= 3)


def is_surround_border(pixels: np.ndarray, colour: np.ndarray, marks: dict[str, tuple[int, int]]) -> bool:
    """Return True when ``marks`` measures a wide or nested surround instead of the card border."""
    h, w = pixels.shape[:2]
    short = min(h, w)
    if short < boundary.MIN_SIDE or len(marks) != 4 or not _surround_colour(colour):
        return False

    span = max(_MIN_BORDER_LINES, round(0.006 * short))
    widths = {side: width for side, (width, _) in marks.items()}
    starts = {side: end - width for side, (width, end) in marks.items()}
    if sum(width >= 2 * span for width in widths.values()) < 3:
        return False

    outer_count = sum(st >= 2 for st in starts.values())
    no_outer = outer_count <= 1
    has_outer = outer_count >= 3
    if no_outer and _scanner_backing_colour(colour) and _similar_backing(pixels, marks, span):
        return True
    outer_sampled = False
    outer_colour: np.ndarray | None = None
    outer_is_scanner = False

    def load_outer() -> tuple[np.ndarray | None, bool]:
        nonlocal outer_sampled, outer_colour, outer_is_scanner
        if not outer_sampled:
            outer_colour = _outer_bezel_colour(pixels, starts)
            outer_is_scanner = outer_colour is not None and _scanner_backing_colour(outer_colour)
            outer_sampled = True
        return outer_colour, outer_is_scanner

    outer_worst = _axis_worst(widths)
    width_values = list(widths.values())
    uniform_wide = (min(width_values) >= round(0.04 * short)
                    and max(width_values) - min(width_values) <= max(4, round(0.008 * short)))

    top, bottom = marks["top"][1], marks["bottom"][1]
    left, right = marks["left"][1], marks["right"][1]
    ih, iw = h - top - bottom, w - left - right
    if min(ih, iw) >= max(boundary.MIN_SIDE, round(0.35 * short)):
        inner = pixels[top:h - bottom, left:w - right]
        inner_border, sampled_plain = _inner_border(inner, colour)
        if inner_border is not None:
            if _neutral_bed(colour) or _dark_bed(colour):
                return True
            oc, scanner_outer = load_outer()
            # Bright white or warm backing: preserve genuine double-bordered white
            # cards on ordinary scanner backing while rejecting flatbed/bezel surrounds.
            if _paper_like(inner_border.colour):
                if (no_outer or not scanner_outer or inner_border.shadow_sides >= 3
                        or uniform_wide
                        or (inner_border.worst is not None and inner_border.worst >= outer_worst + 5.0)):
                    return True
            if has_outer and oc is not None and not scanner_outer:
                return True
            # Three runs of colour inside the artwork can be isolated
            # printed shapes. On white or cream stock with genuine scanner
            # backing, require opposing spans on both axes or another
            # physical cue before treating that asymmetry as a second card.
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
            if _rounded_inner_corners(pixels, marks, colour):
                return True
        elif not sampled_plain and (_neutral_bed(colour) or _dark_bed(colour) or (no_outer and uniform_wide)):
            if _inner_framed(inner):
                return True

    # No separate inner border (for example, a borderless full-bleed card inside a surround).
    if _neutral_bed(colour):
        if no_outer and min(width_values) >= round(0.03 * short):
            if (outer_worst <= 60.0
                    or _rounded_inner_corners(pixels, marks, colour)
                    or _card_edge_shadow(pixels, marks, colour, bright_outer=False)):
                return True
        if has_outer and min(width_values) >= round(0.025 * short):
            oc, scanner_outer = load_outer()
            bluer_than_outer = (oc is not None
                                and float(colour[2] - colour[0]) > float(oc[2] - oc[0]) + 4.0)
            if (not scanner_outer or bluer_than_outer
                    or _rounded_inner_corners(pixels, marks, colour)
                    or _card_edge_shadow(pixels, marks, colour, bright_outer=False)):
                return True

    if _dark_bed(colour):
        if (outer_worst <= 60.0 and _rounded_inner_corners(pixels, marks, colour)
                or _card_edge_shadow(pixels, marks, colour, bright_outer=False)):
            return True

    if has_outer:
        if outer_worst <= 60.0 and _rounded_inner_corners(pixels, marks, colour):
            oc, scanner_outer = load_outer()
            if oc is not None and not scanner_outer:
                return True
        if uniform_wide and _card_edge_shadow(pixels, marks, colour, bright_outer=_bright_bed(colour)):
            oc, scanner_outer = load_outer()
            if oc is not None and not scanner_outer:
                return True

    if no_outer and uniform_wide and (_bright_bed(colour) or _warm_bed(colour)):
        if (_rounded_inner_corners(pixels, marks, colour)
                or _card_edge_shadow(pixels, marks, colour, bright_outer=_bright_bed(colour))):
            return True

    return False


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
    for side in SIDES:
        edge = edges.get(side)
        if edge and edge.get("seen") and edge.get("line") is not None:
            slope, intercept = edge["line"]
            mid = (h if side in ("left", "right") else w) / 2.0
            at = round(slope * mid + intercept)
            if at >= short // 4:
                return False
            if at >= 2:
                seen_count += 1
                offsets[side] = at
                continue
        offsets[side] = 0
    if seen_count < 2:
        return False

    skip = max(2, round(short * 0.004))
    band = max(4, round(short * 0.012))
    probe_depth = max(offsets.values()) + skip + band
    depth = min(short // 2, max(offsets.values()) + round(max(h, w) * (_MAX_SURROUND_FRACTION + _MAX_BORDER_FRACTION)))
    if depth <= probe_depth:
        return False
    probe_strips = dict(zip(SIDES, boundary._strips(pixels, probe_depth), strict=True))
    samples = [probe_strips[s][:, offsets[s] + skip:offsets[s] + skip + band].reshape(-1, 3) for s in SIDES]
    ring = np.concatenate(samples)
    band_colour = np.median(ring, axis=0).astype(np.float32)
    if (not _surround_colour(band_colour)
            or float((rgb.maximum(np.abs(ring - band_colour)) > _COLOR_TOLERANCE).mean()) > _MAX_BORDER_NOISE):
        return False

    strips = dict(zip(SIDES, boundary._strips(pixels, depth), strict=True))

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
    return is_surround_border(pixels, band_colour, marks)
