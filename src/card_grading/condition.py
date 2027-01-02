"""Estimate, from the scans of a card, the highest grade that nothing seen on them rules out.

What a scan from a sheet-fed scanner shows of a card's condition, besides its centring (see
``centering``):

- **Corners**: how far each corner is worn back from the point where its two edges meet. A sharp
  corner reaches that point; a rounded or frayed one stops short of it.
- **Marks** on the front: discolouration of the plain border at the corners and along the edges
  (toning, dirt, a stain, a crease), as the share of the border there that is not of its colour.
- The centring of the back, which may be further off than the front's.

On supported scanner captures a separate review can flag interrupted edges and obscured
corner tips. Print, shadows and real damage can look alike. These warnings never measure a dent.

Each of these allows a grade at most, and the estimate is the lowest of them. The limits are
this module's own reading of PSA's grading standards, which are in words, not in millimetres;
they are constants here, to be set against cards whose grade is known.

What a scan does not show decides between the highest grades: gloss, hairline scratches, print
quality inside the picture, and wear finer than a pixel or two. So an estimate of 10 says that
nothing was found, not that the card is one; and at 300 dpi a pixel is 0.085 mm, about the wear
that tells a 9 from an 8, where 600 dpi shows half of that. One side of a card is the edge at
which the scan begins, and shows no surround: wear at its corners can be hidden by up to a
tenth of a millimetre.

Nothing found is only worth saying of what was looked at. The corners of the front are what a
card's grade mostly rests on, so ``corners_seen`` says how many of the four a scan showed: a 10
takes all four, and a card of which none was measured gets no estimate at all, unless something
else that was measured (a worn corner of its back) already limits it (see ``assess_scans``).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import combinations, product

import cv2
import numpy as np
from PIL import Image

from card_grading import boundary, edge_review, rgb, scans, surround
from card_grading.centering import (
    COLOR_TOLERANCE,
    BorderAnalysis,
    Centering,
    combined,
    compatible_darkness,
    same_border_model,
    scan_start_candidates,
)

# How different from the border colour (0-255) a pixel may be and still be card (as in ``centering``)
TOLERANCE = float(COLOR_TOLERANCE)
# so many card pixels in a row end the surround
RUN = 4
# a side whose edge lies less than this many pixels inside the image shows no surround
MIN_SURROUND_PIXELS = 1.5
# the card's edge is looked for this far (mm) in from the image's edge
EDGE_DEPTH_MM = 4.0
# The border is told from the surround by how warm its colour is (red less blue) when the two
# differ by this much: a card's border is cream, the scanner's backing bluish grey. That holds
# for a toned or soiled corner, which a comparison with the border's own colour takes for surround
MIN_WARMTH_CONTRAST = 20.0
# a pixel this much darker than both border and backing is shadow (or the fill beyond the scan)
SHADOW_DARKER = 40.0
# the lines of the edges next to a corner are fitted to this stretch of each edge (mm from the corner)
CORNER_FIT_MM = (1.5, 12.0)
# a corner is looked at this far in (mm), in these directions beside the diagonal (degrees)
CORNER_REACH_MM = 2.5
CORNER_FAN = (-20, -10, 0, 10, 20)
# the card has to go on for this long (mm) to count as begun
CORNER_STAY_MM = 0.25
# the square at a corner (mm) in which discolouration is looked for, and the strip along an
# edge (from, to: mm in from the edge)
MARKS_CORNER_MM = 1.5
MARKS_STRIP_MM = (0.35, 1.2)

# The highest grade that a corner allows: worn back by at most so many mm (measured along the
# diagonal: a corner rounded with radius r is worn back 0.41 r). They are set so that a box of
# 343 cards of 1981, scanned at 600 dpi, spreads as raw cards of that age do: three in a hundred
# look like a 10, one in seven like a 9, two in three like an 8. With looser limits (0.20 mm for
# a 9) two thirds of them looked like a 9 or better, which says nothing.
CORNER_LIMITS = {10: 0.08, 9: 0.12, 8: 0.17, 7: 0.25, 6: 0.40, 5: 0.65}
# ... that discolouration at a corner allows (share of the border there), and along the edges
CORNER_MARK_LIMITS = {10: 0.05, 9: 0.12, 8: 0.25, 7: 0.50}
EDGE_MARK_LIMITS = {10: 0.02, 9: 0.05, 8: 0.12, 7: 0.25}
# Only the frame of an image is looked at, this wide (mm): the corners, the edges and the border
# are all in it, and the rest of a 600 dpi scan is two thirds of the work
FRAME_MM = 7.0
LOWEST_GRADE = 4
# the back may be further off centre than the front: PSA allows 75/25 for a 10 and 90/10 for a 9
BACK_CENTRING_LIMITS = {10: 75.0, 9: 90.0}
BACK_CENTERING_GRADE = "back_centering_grade"
# what a scan of less than this resolution cannot tell: a 10 from a 9
FINE_DPI = 500

CORNERS = {"top-left": ("left", "top"), "top-right": ("right", "top"),
           "bottom-left": ("left", "bottom"), "bottom-right": ("right", "bottom")}
# ``corners_seen``: how many of the front's four corners a scan showed (0 to 4); empty for a card that was
# not measured, or was measured before this was counted
CONDITION_COLUMNS = ["condition_grade", "condition_note", "corner_wear", "border_marks", "corners_seen",
                     "back_corners_seen"]
# what the condition note of a card says when its scan may not show the edge that went into the scanner
# first (see ``capture.NOTE_CUT_OFF``): nothing is said of that edge and its two corners
NOTE_CUT_OFF = "the edge that went into the scanner first was not seen: its two corners are left out"
# ... and when no corner of its front was measured at all
NOTE_FRONT_UNSEEN = "the front could not be looked at: its corners were not measured"
# The highest grade that a card can be given of which no corner of the front was measured: only a limit that
# was measured elsewhere says anything of it, and only when it is this low. In the owner's library 183 of
# the 241 cards that "looked like a 9" had not had their front looked at: the 9 was what is left when
# nothing is found, and nothing had been looked for
MAX_GRADE_FRONT_UNSEEN = 8
# A border that is not plain (the two colours of 1975 Topps): a pixel is card when its channels are
# this far apart, which the scanner's grey backing and its shadow are not. Card that has lost its
# colour (a chip shows the grey card) is not: it counts as a mark, unless it is as blue as the
# backing, which shows where a corner is worn back (its blue is this much more than its red)
COLOUR_MIN = 35.0
BACKING_BLUE = 6.0
FILL_DARK = 25.0
# ... and a pixel is card as well when it is darker than the first of these (a dark brown border has
# little colour), and not when it is lighter than the second: the shadow beside a card is lighter
DARK_CARD = (95.0, 135.0)
# A black/dark neutral border (such as 1971 Topps): its sampled border colour is dark and nearly
# grey, whereas chipped black ink exposes warm bare cardboard (red more than blue) and the scanner's
# backing is light and cool/neutral
DARK_BORDER_MAX = 45.0
DARK_BORDER_SPREAD = 15.0


@dataclass(frozen=True)
class Condition:
    """What the scans of a card say of its condition."""

    grade: int | None           # the highest grade that nothing seen rules out; None when too little was seen
    notes: tuple[str, ...]      # what limits the grade, the worst first; then what could not be looked at
    corner_wear: float | None   # mm that the most worn corner is worn back
    marks: float | None         # the largest share of the border at a corner or along an edge that is discoloured
    corners_seen: int = 0       # how many of the front's four corners a scan showed
    back_corners_seen: int | None = None  # None means that no back scan was available
    observed: tuple[str, ...] = ()  # Exact sites, so a lost limiting corner cannot masquerade as less wear.
    # Native pixels for each input, including a failed border fit. No image arrays survive the assessment.
    front_centrings: tuple[Centering | None, ...] = field(default=(), compare=False, repr=False)
    # Keep the actual observed sites per aligned pass. A union alone cannot prove
    # that a particular wear reading came from the face with adequate clearance.
    pass_corners: tuple[frozenset[str], ...] = field(default=(), compare=False, repr=False)
    conflicts: tuple[str, ...] = field(default=(), compare=False, repr=False)
    # Warnings are not measurements. The catalogue adds these after all sensitivity trials.
    reviews: dict[str, str] = field(default_factory=dict, compare=False, repr=False)
    landmark_conflicts: frozenset[str] = field(default_factory=frozenset, compare=False, repr=False)
    # Keep the independent limit even when wear sets the same or a lower overall grade.
    back_centering_grade: int | None = None

    def columns(self) -> dict:
        """The catalogue columns of the condition."""
        def number(value: float | None, digits: int) -> str:
            return "" if value is None else f"{value:.{digits}f}"
        columns = {"condition_grade": "" if self.grade is None else str(self.grade),
                   "condition_note": "; ".join(self.notes), "corner_wear": number(self.corner_wear, 2),
                   "border_marks": number(self.marks, 2), "corners_seen": str(self.corners_seen),
                   "back_corners_seen": "" if self.back_corners_seen is None else str(self.back_corners_seen)}
        if self.back_centering_grade is not None:
            columns[BACK_CENTERING_GRADE] = str(self.back_centering_grade)
        return columns


def _allowed(value: float, limits: dict[int, float]) -> int:
    """The highest grade whose limit a measure keeps within."""
    return next((grade for grade, limit in limits.items() if value <= limit), min(limits) - 1)


def _frame_width(height: int, width: int, dpi: float) -> int:
    return min(round(FRAME_MM / 25.4 * dpi), height // 2, width // 2)


def _difference(rgb: np.ndarray, border: np.ndarray, dpi: float) -> np.ndarray:
    """For every pixel of the image's frame: how far its colour is from the border's (0 inside the frame)."""
    height, width = rgb.shape[:2]
    frame = _frame_width(height, width, dpi)
    difference = np.zeros((height, width), np.float32)
    middle = slice(frame, height - frame)
    for area in ((slice(0, frame), slice(None)), (slice(height - frame, height), slice(None)),
                 (middle, slice(0, frame)), (middle, slice(width - frame, width))):
        red, green, blue = (np.abs(rgb[area][:, :, channel] - border[channel]) for channel in range(3))
        difference[area] = np.maximum(np.maximum(red, green), blue)
    return difference


def _backing_colour(pixels: np.ndarray, border: np.ndarray, dpi: float, *, dark: bool) -> np.ndarray | None:
    """Sample the outer half millimetre. Dark borders require a light backing in all channels."""
    frame = max(2, round(0.5 / 25.4 * dpi))
    outer = np.concatenate([pixels[:frame].reshape(-1, 3), pixels[-frame:].reshape(-1, 3),
                            pixels[:, :frame].reshape(-1, 3), pixels[:, -frame:].reshape(-1, 3)])
    light = rgb.minimum(outer) > 80 if dark else rgb.maximum(outer) > 60
    surround = outer[(rgb.maximum(np.abs(outer - border)) > TOLERANCE) & light]
    return np.median(surround, axis=0).astype(np.float32) if len(surround) >= 50 else None


def _enclosed(mask: np.ndarray) -> np.ndarray:
    """A 0/1 mask of patches that cannot reach any image edge, even on a diagonal."""
    # Padding joins all the exterior strips, including ones separated by a cut edge.
    padded = np.pad(mask.astype(np.uint8, copy=False), 1, constant_values=1)
    cv2.floodFill(padded, None, (0, 0), 0, flags=8)
    return padded[1:-1, 1:-1]


def _plain_mark_stock(face: BorderAnalysis, border: np.ndarray, backing: np.ndarray, dpi: float,
                      difference: np.ndarray) -> np.ndarray:
    """Recover discoloured paper when warmth alone cannot distinguish the stock from the backing."""
    # Label departures from the plain border. Exclude print continuing into the
    # unmeasured centre of _difference, even where a logo reaches into a sampling strip.
    regions = (difference > TOLERANCE).astype(np.uint8)
    frame = _frame_width(*regions.shape, dpi)
    if 0 < 2 * frame < min(regions.shape):
        regions[frame:-frame, frame:-frame] = 1
        cv2.floodFill(regions, None, (frame, frame), 0, flags=8)
    # A patch enclosed by paper can be a neutral mark. At the rim require colour
    # beyond that of either surface. Blending or darkening them cannot add that spread.
    distinct = (regions != 0) & (face.brightest >= min(border.max(), backing.max()) - SHADOW_DARKER)
    distinct &= rgb.outside_mask(face.pixels, backing, TOLERANCE) != 0
    patch = distinct & (_enclosed(regions) != 0)
    rim = distinct & ~patch & (face.spread > max(np.ptp(border), np.ptp(backing)) + TOLERANCE)
    # The tint itself must stop before the scan boundary. Require about the
    # same thickness as sustained paper on a wear ray to reject a thin fringe.
    span = 2 * max(1, round(CORNER_STAY_MM / 25.4 * dpi / 2)) + 1
    if span <= min(rim.shape) and rim.any():
        patch |= cv2.morphologyEx(_enclosed(rim), cv2.MORPH_OPEN, np.ones((span, span), np.uint8)) != 0
    stock = difference.copy()
    stock[patch] = 0.0
    return stock


def _stock_fields(face: BorderAnalysis, border: np.ndarray, dpi: float, difference: np.ndarray, *,
                  printed_back: bool) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    """Stock evidence for edge fitting, the material inside the tips and border marks, respectively.

    Up to ``TOLERANCE`` it is card, beyond it surround.

    Where the border is warmer than the scanner's backing, that tells them apart: 0 at the
    border's warmth, twice the tolerance at the backing's. Otherwise it is the difference from the
    border's colour, when the backing is clearly of another colour. Shadow and the fill beyond the
    scan are surround either way. ``None`` when the border cannot be told from the backing (a grey
    border in front of the grey backing), or no backing shows.
    """
    backing = _backing_colour(face.pixels, border, dpi, dark=False)
    if backing is None:
        return None, None, None
    contrast = (border[0] - border[2]) - (backing[0] - backing[2])
    if contrast < MIN_WARMTH_CONTRAST:
        if np.abs(backing - border).max() < 2 * TOLERANCE:
            return None, None, None
        # Keep the original physical crossings and wear. Using that same distance
        # for mark eligibility would exclude every pixel that could count as a mark.
        stock = difference if printed_back else _plain_mark_stock(face, border, backing, dpi, difference)
        return difference, difference, stock
    field = ((border[0] - border[2]) + face.blue) * (2 * TOLERANCE / contrast)
    shadow = face.brightest < min(border.max(), backing.max()) - SHADOW_DARKER
    material = field
    if printed_back:
        # A warm printed stripe can run right into a corner of a card back.
        # It can support paper along an inward ray, but must never move the
        # fitted edge or supply missing backing. Leave dark neutral fill out.
        ink = shadow & (face.brightest >= FILL_DARK) & (face.blue <= -2 * BACKING_BLUE)
        material = field.copy()
        material[shadow & ~ink] = 255.0
    field[shadow] = 255.0
    return field, material, field


def _is_dark_border(border: np.ndarray) -> bool:
    """Whether a sampled border colour is black/dark neutral (like 1971 Topps), not coloured."""
    return float(border.max()) <= DARK_BORDER_MAX and float(border.max() - border.min()) <= DARK_BORDER_SPREAD


def _colour_planes(face: BorderAnalysis):
    """Return brightness, spread and both positive halves of the signed blue cast."""
    if face.pixels.dtype != np.uint8 or not face.pixels.size:
        return face.brightest, face.spread, face.blue, -face.blue
    red, green, blue = cv2.split(face.pixels)
    bright = cv2.max(red, green)
    cv2.max(bright, blue, dst=bright)
    spread = cv2.min(red, green)
    cv2.min(spread, blue, dst=spread)
    cv2.subtract(bright, spread, dst=spread)
    # Unsigned OpenCV subtraction saturates. Positive casts matter to the
    # backing threshold, negative casts to the coolness ramp. Neither wraps.
    return bright, spread, cv2.subtract(blue, red), cv2.subtract(red, blue)


def _levels(values: np.ndarray, transform) -> np.ndarray:
    """Apply the same float32 curve to 256 levels instead of every RGB pixel."""
    if values.dtype == np.uint8 and values.size:
        return cv2.LUT(values, transform(np.arange(256, dtype=np.float32)))
    return transform(values.astype(np.float32))


def _light_and_cool(bright: np.ndarray, warmth: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Scale the two backing cues separately. A black frame and a coloured one combine them differently."""
    low, high = DARK_CARD
    warm_stock = 2.0 * BACKING_BLUE
    light = _levels(bright, lambda x: np.clip((x - low) / (high - low), 0, 1))
    cool = _levels(warmth, lambda x: np.clip((warm_stock - x) / warm_stock, 0, 1))
    return light, cool


def _dark_border_fields(face: BorderAnalysis, border: np.ndarray,
                        dpi: float) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """For a card with a black border (such as 1971 Topps): the stock, mark and surround fields.

    The scanner's backing is light and cool/neutral, while the card is either dark ink or warm
    bare cardboard exposed where the black ink has chipped off. A chipped corner therefore counts
    as discoloured card stock rather than missing cardboard, while a physically rounded corner
    reveals the backing and counts as corner wear. ``None`` when no light backing shows.
    """
    backing = _backing_colour(face.pixels, border, dpi, dark=True)
    if backing is None or np.abs(backing - border).max() < 2 * TOLERANCE:
        return None
    return _dark_ink_fields(face, max(float(border.max()) + TOLERANCE, 60.0))


def _dark_ink_fields(face: BorderAnalysis, mark_floor: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Map a verified dark border to stock and mark fields. The backing gate stays with the caller."""
    bright, spread, _, warmth = _colour_planes(face)
    field, cool = _light_and_cool(bright, warmth)
    field *= 2.0 * TOLERANCE
    field *= cool
    field *= _levels(spread, lambda x: np.clip((2.0 * COLOUR_MIN - x) / COLOUR_MIN, 0, 1))
    marked = _levels(bright, lambda x: (x >= mark_floor).astype(np.float32) * (2.0 * TOLERANCE))
    return field, marked, field


def _colour_fields(face: BorderAnalysis) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For a card whose border is not plain: the fields that ``_stock_fields`` and ``_difference`` give for one that is.

    How unlike card every pixel is (by how little colour it has, how light it is, and whether it is
    cool/neutral like scanner backing rather than warm chipped cardboard: up to ``TOLERANCE`` it is
    card), how unlike the border (a mark is card without colour), and the same field with only the
    backing and what lies beyond the scan as surround, which is what the marks are counted on.
    """
    bright, spread, blue, warmth = _colour_planes(face)
    field, cool = _light_and_cool(bright, warmth)
    uncoloured = _levels(spread, lambda x: np.clip(1 - x / (2 * COLOUR_MIN), 0, 1))
    field *= cool
    np.minimum(uncoloured, field, out=field)
    field *= 2 * TOLERANCE
    fill = bright < FILL_DARK
    field[fill] = 255.0
    neutral = (spread < COLOUR_MIN) & (bright >= DARK_CARD[1])
    backing = neutral & (blue > BACKING_BLUE)
    marked = (neutral & ~backing).astype(np.float32) * (2 * TOLERANCE)
    return field, marked, (backing | fill).astype(np.float32) * 255.0


def _first_card(strip: np.ndarray) -> np.ndarray:
    """Per scanline of a strip running in from an edge of the image: where the card begins; NaN if nowhere."""
    like = strip <= TOLERANCE
    lines, depth = like.shape
    begins = np.ones((lines, depth - RUN + 1), bool)
    for offset in range(RUN):
        begins &= like[:, offset:depth - RUN + 1 + offset]
    first = np.where(begins.any(axis=1), begins.argmax(axis=1), -1).astype(float)
    at = first.astype(int)
    inside = np.nonzero(at > 0)[0]
    before, there = strip[inside, at[inside] - 1], strip[inside, at[inside]]
    crosses = (before > TOLERANCE) & (before != there)
    first[inside[crosses]] -= (TOLERANCE - there[crosses]) / (before[crosses] - there[crosses])
    first[first < 0] = np.nan
    return first


def _line(index: np.ndarray, position: np.ndarray, least: int) -> tuple[float, float] | None:
    """A straight line (slope, offset) through positions, past the ones that stand out (a dent, a fibre)."""
    if len(index) < least:
        return None
    for _ in range(3):
        slope, offset = np.polyfit(index, position, 1)
        residual = np.abs(position - (slope * index + offset))
        fits = residual <= max(0.7, 2.5 * np.median(residual))
        if fits.sum() < least:
            break
        index, position = index[fits], position[fits]
    return float(slope), float(offset)


def _fringe(axis: np.ndarray, strip: np.ndarray, dpi: float, visible: np.ndarray) -> np.ndarray:
    """Recover narrow backing tinted by adjacent ink on two-colour cards.

    Measure the ink on each scanline, so the two ends can have completely different colours.
    Require real, nearly grey exterior pixels, a sustained transition and a stable ink sample.
    Keep the revised field for the wear measurement as well as the edge fit.
    """
    reach = max(5, round(0.55 * dpi / 25.4))
    # Signed differences are needed only in this narrow fringe of the RGB scan.
    axis = axis[:, :reach + RUN].astype(np.float32)
    sample = axis[:, reach:reach + RUN]
    if sample.shape[1] < RUN:
        return np.zeros(len(axis), dtype=bool)
    ink = np.median(sample, axis=1)
    colour = np.ptp(ink, axis=1)
    outer = axis[:, 0]
    candidates = (~visible & (colour >= 85) & (np.ptp(sample, axis=1).max(axis=1) < 45)
                  & (outer.min(axis=1) >= 85) & (outer.max(axis=1) <= 222)
                  & (np.ptp(outer, axis=1) <= np.minimum(45, colour * 0.25))
                  & (np.abs(outer - ink).max(axis=1) >= 55))
    idx = np.flatnonzero(candidates)
    if not len(idx):
        return candidates
    # Compare local ink saturation and brightness with the first sample. JPEG
    # chroma bleed can start a few pixels before the luminance transition.
    band = axis[idx, :reach]
    distance = np.abs(ink[idx] - outer[idx]).max(axis=1)
    change = np.abs(band - outer[idx, None]).max(axis=2) / distance[:, None]
    saturation = np.ptp(band, axis=2) / colour[idx, None]
    progress = np.maximum(change, saturation)
    ramp = np.maximum.accumulate(progress, axis=1)
    corrected = np.maximum(strip[idx, :reach], 2 * TOLERANCE * (1 - ramp))
    crossing = _first_card(np.concatenate([corrected, strip[idx, reach:reach + RUN]], axis=1))
    keep = (crossing >= MIN_SURROUND_PIXELS) & (crossing < reach - 0.5)
    strip[idx[keep], :reach] = corrected[keep]
    candidates[idx] = keep
    return candidates


def _edges(field: np.ndarray, dpi: float, source: np.ndarray, *,
           coloured: bool, fringe: bool = False) -> dict[str, dict]:
    """For every side: where the card's edge is, per scanline, as its distance from that side of the image.

    ``line`` is that distance as (slope, offset) over the scanline's index (rows from the top
    for left and right, columns from the left for top and bottom), fitted to the middle of the
    side; ``seen`` says whether the side shows surround at all.
    """
    depth = max(RUN + 1, round(EDGE_DEPTH_MM / 25.4 * dpi))
    strips = {"left": field[:, :depth], "right": field[:, ::-1][:, :depth],
              "top": field[:depth].T, "bottom": field[::-1][:depth].T}
    edges = {}
    for side, strip in strips.items():
        position = _first_card(strip)
        index = np.arange(len(position))
        visible = position >= MIN_SURROUND_PIXELS
        axis = source if side in ("left", "right") else source.transpose(1, 0, 2)
        if side in ("right", "bottom"):
            axis = axis[:, ::-1]
        if coloured:
            # A saturated print can tint the second sample enough to move the
            # interpolated crossing slightly inward. Require two distinct
            # neutral exterior samples before accepting that narrow strip.
            outside = axis[:, 0].astype(np.float32)
            neutral = ((np.ptp(outside, axis=1) <= TOLERANCE)
                       & (outside[:, 0] - outside[:, 2] <= 10) & (outside.max(axis=1) > 85))
            if axis.shape[1] > 2:
                second = axis[:, 1].astype(np.float32)
                tinted = ((np.ptp(second, axis=1) <= TOLERANCE)
                          & (second[:, 0] - second[:, 2] <= 10) & (second.max(axis=1) > 85))
                ink = axis[:, min(depth - 1, round(0.5 / 25.4 * dpi), axis.shape[1] - 1)]
                visible |= (position > 1) & tinted & (np.ptp(ink, axis=1) >= 2 * COLOUR_MIN)
            visible &= neutral
            if fringe:
                recovered = _fringe(axis, strip, dpi, visible)
                if recovered.any():
                    position[recovered] = _first_card(strip[recovered])
                    visible |= recovered
        else:
            # A wedge of black warp fill may end directly on the paper.
            # Only the captured pixels between the fill and stock are backing.
            fill = (axis[:, 0].max(axis=1) < FILL_DARK) & visible
            if fill.any():
                dark = axis[fill, :depth].max(axis=2) < FILL_DARK
                prefix = np.logical_and.accumulate(dark, axis=1).sum(axis=1)
                visible[fill] = position[fill] - prefix >= MIN_SURROUND_PIXELS
        middle = (index >= len(index) * 0.2) & (index < len(index) * 0.8) & ~np.isnan(position)
        line = _line(index[middle], position[middle], round(len(index) * 0.3))
        edges[side] = {"position": position, "line": line, "visible": visible,
                       "seen": (line is not None and bool(visible[middle].any())
                                and float(np.median(position[middle])) >= MIN_SURROUND_PIXELS)}
    return edges


def _meeting(vertical: tuple[float, float], horizontal: tuple[float, float], name: str,
             shape: tuple[int, int], row: float | None = None) -> tuple[float, float]:
    """The column and row at which the lines of a vertical and a horizontal edge meet."""
    height, width = shape
    row = (0.0 if "top" in name else height - 1.0) if row is None else row
    for _ in range(3):
        from_side = vertical[0] * row + vertical[1]
        column = from_side if "left" in name else (width - 1) - from_side
        from_end = horizontal[0] * column + horizontal[1]
        row = from_end if "top" in name else (height - 1) - from_end
    return column, row


def _corner_bands(name: str, column: float, row: float, edges: dict, dpi: float):
    """Sample both adjacent edges at physical distances from their fitted intersection."""
    near, far = (bound / 25.4 * dpi for bound in CORNER_FIT_MM)
    vertical, horizontal = CORNERS[name]
    for side, at, inward in ((vertical, row, 1 if "top" in name else -1),
                             (horizontal, column, 1 if "left" in name else -1)):
        index = np.arange(len(edges[side]["position"]))
        along = (index - at) * inward
        yield side, index, (along >= near) & (along <= far)


def _corner_points(edges: dict, shape: tuple[int, int], dpi: float,
                   reasons: dict[str, str] | None = None, *,
                   check_fringe: bool = False) -> dict[str, tuple[float, float] | None]:
    """The column and row of every corner: where the two edges next to it meet. None when it is not in the image.

    The edges are fitted next to the corner, not over their whole length: an edge is not quite
    straight (the card bows a little as it is fed), and a line through its middle is off at its ends.
    """
    height, width = shape
    if reasons is None:
        reasons = {}
    points = {}
    for name, (vertical, horizontal) in CORNERS.items():
        points[name] = None
        if edges[vertical]["line"] is None or edges[horizontal]["line"] is None:
            reasons[name] = "no_fit"
            continue
        column, row = _meeting(edges[vertical]["line"], edges[horizontal]["line"], name, shape)
        lines = []
        for side, index, next_to in _corner_bands(name, column, row, edges, dpi):
            position = edges[side]["position"]
            # A sloping edge may show backing at one end only. Require a
            # sustained strip of real surround next to this particular corner.
            visible = next_to & edges[side]["visible"]
            if visible.sum() < 0.55 * next_to.sum():
                reasons[name] = "no_backing"
                break
            # A short transition in coloured ink can look straight in isolation.
            # Require both recovered segments to follow the longer physical edges.
            if check_fringe and _supported(edges[side], dpi)[next_to].sum() < 0.55 * next_to.sum():
                reasons[name] = "unstable"
                break
            sample = next_to & np.isfinite(position)
            line = _line(index[sample], position[sample], 10)
            if line is None:
                reasons[name] = "no_fit"
                break
            error = np.abs(position[sample] - (line[0] * index[sample] + line[1]))
            if np.median(error) > max(1.0, 0.1 / 25.4 * dpi):
                reasons[name] = "unstable"
                break
            lines.append(line)
        if len(lines) < 2:
            continue
        column, row = _meeting(lines[0], lines[1], name, shape, row)
        if min(column, row, width - 1 - column, height - 1 - row) >= 0.5:
            points[name] = (column, row)
        else:
            reasons[name] = "outside"
    return points


def _sample(field: np.ndarray, columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """A field at fractional positions (between its pixels); beyond the image it is surround."""
    height, width = field.shape
    left, top = np.floor(columns).astype(int), np.floor(rows).astype(int)
    right_share, bottom_share = columns - left, rows - top

    def at(row: np.ndarray, column: np.ndarray) -> np.ndarray:
        inside = (row >= 0) & (row < height) & (column >= 0) & (column < width)
        values = np.full(columns.shape, 255.0)
        values[inside] = field[row[inside], column[inside]]
        return values

    upper = at(top, left) * (1 - right_share) + at(top, left + 1) * right_share
    lower = at(top + 1, left) * (1 - right_share) + at(top + 1, left + 1) * right_share
    return upper * (1 - bottom_share) + lower * bottom_share


def _setbacks(field: np.ndarray, name: str, points: np.ndarray, dpi: float) -> np.ndarray:
    """Measure the same five inward rays from each fractional intersection, in mm."""
    step = 0.2
    steps = np.arange(0, CORNER_REACH_MM / 25.4 * dpi, step)
    stay = max(3, round(CORNER_STAY_MM / 25.4 * dpi / step))
    if len(steps) < stay:
        return np.full(len(points), steps[-1] / dpi * 25.4)
    diagonal = np.degrees(np.arctan2(1 if "top" in name else -1, 1 if "left" in name else -1))
    angles = np.radians(diagonal + np.asarray(CORNER_FAN))[:, None]
    x = points[:, 0, None, None] + np.cos(angles) * steps
    y = points[:, 1, None, None] + np.sin(angles) * steps
    profiles = _sample(field, x, y).reshape(-1, len(steps))
    # First sustained stock on each ray. Interpolate the threshold crossing,
    # retaining the search limit when a ray never reaches the card.
    total = np.zeros((len(profiles), len(steps) + 1), dtype=np.int32)
    np.cumsum(profiles <= TOLERANCE, axis=1, out=total[:, 1:])
    sustained = total[:, stay:] - total[:, :-stay] == stay
    first = np.where(sustained.any(axis=1), sustained.argmax(axis=1), len(steps) - 1)
    starts = first.astype(float)
    idx = np.flatnonzero((first > 0) & sustained.any(axis=1))
    before, there = profiles[idx, first[idx] - 1], profiles[idx, first[idx]]
    crossing = (before > TOLERANCE) & (there <= TOLERANCE)
    starts[idx[crossing]] -= (TOLERANCE - there[crossing]) / (before[crossing] - there[crossing])
    return np.median((starts * step).reshape(len(points), -1), axis=1) / dpi * 25.4


def _corner_wear(field: np.ndarray, points: dict, dpi: float) -> dict[str, float | None]:
    """Distance from the fitted intersection to sustained stock along the corner fan."""
    return {name: None if point is None else float(_setbacks(field, name, np.asarray([point]), dpi)[0])
            for name, point in points.items()}


@dataclass
class MarkSamples:
    """Optional record of the actual sampling windows and hits, in the measurement grid."""

    corners: dict[str, tuple[slice, slice]] = field(default_factory=dict)
    edges: dict[str, list[tuple[np.ndarray, np.ndarray]]] = field(default_factory=dict)


def _marks(difference: np.ndarray, field: np.ndarray, edges: dict, points: dict,
           widths: dict[str, float], dpi: float,
           samples: MarkSamples | None = None) -> tuple[dict[str, float], dict[str, float]]:
    """The share of the border that is not of the border's colour: at every corner, and along every edge.

    Only card stock counts (not the surround that shows where a corner is worn back), and only
    the border: ``widths`` is how wide it is on every side.
    """
    height, width = field.shape
    stock = field <= TOLERANCE
    discoloured = (difference > TOLERANCE) & stock
    corners, along = {}, {}
    for name, point in points.items():
        vertical, horizontal = CORNERS[name]
        reach = min(MARKS_CORNER_MM / 25.4 * dpi, widths[vertical] * 0.8, widths[horizontal] * 0.8)
        if point is None or reach < 4:
            continue
        columns = sorted((round(point[0]), round(point[0] + (reach if "left" in name else -reach))))
        rows = sorted((round(point[1]), round(point[1] + (reach if "top" in name else -reach))))
        area = (slice(max(0, rows[0]), min(height, rows[1] + 1)), slice(max(0, columns[0]), min(width, columns[1] + 1)))
        if stock[area].sum() >= 16:
            corners[name] = float(discoloured[area].sum() / stock[area].sum())
            if samples is not None:
                samples.corners[name] = area
    for side, edge in edges.items():
        start, end = (bound / 25.4 * dpi for bound in MARKS_STRIP_MM)
        end = min(end, widths[side] * 0.7)
        line = edge.get("mark_line", edge["line"])
        if line is None or end - start < 2:
            continue
        index = np.arange(len(edge["position"]))
        apart = round(CORNER_REACH_MM / 25.4 * dpi)
        index = index[apart:len(index) - apart]
        from_side = line[0] * index + line[1]
        hits = total = 0
        for depth in np.arange(start, end):
            inward = np.round(from_side + depth).astype(int)
            if side in ("left", "right"):
                column = inward if side == "left" else width - 1 - inward
                inside = (column >= 0) & (column < width)
                coords = index[inside], column[inside]
            else:
                row = inward if side == "top" else height - 1 - inward
                inside = (row >= 0) & (row < height)
                coords = row[inside], index[inside]
            picked = discoloured[coords]
            hits += int(picked.sum())
            total += int(stock[coords].sum())
            if samples is not None and picked.any():
                samples.edges.setdefault(side, []).append((coords[0][picked], coords[1][picked]))
        if total:
            along[side] = hits / total
    return corners, along


@dataclass(frozen=True)
class Look:
    """What one image of one side of a card shows: its borders, the side at which its scan began (when
    the scan may not show that edge), and per corner and edge how worn and how marked it is."""

    centring: Centering | None
    start: str
    wear: dict[str, float]
    corner_marks: dict[str, float]
    edge_marks: dict[str, float]
    provisional: frozenset[str] = frozenset()

    @property
    def confirmed_corners(self) -> set[str]:
        """Possible wear can constrain a grade without proving a measured site."""
        return self.wear.keys() - self.provisional


@dataclass
class _Outline:
    """Intermediate measurements shared by the condition check and the inspection view."""

    centring: Centering | None
    edges: dict
    points: dict[str, tuple[float, float] | None]
    reasons: dict[str, str]
    wear: dict[str, float]
    marked: np.ndarray
    stock: np.ndarray
    material: np.ndarray  # same paper/ink field as the tip measurement, including printed backs
    recovered: set[str]
    border_kind: str
    border: np.ndarray  # Original sample for checking a dark interruption at an apparently pale tip.
    mark_centring: Centering | None = None  # Per-hypothesis observed border widths for _border_marks only.


def _outline(face: BorderAnalysis, dpi: float, side: str, centring: Centering | None, start: str) -> _Outline | None:
    """Locate the stock and measure the tips in the same coordinates as the printed border."""
    surround_border = face.surround_for(start)
    if min(face.pixels.shape[:2]) < 100 or surround_border is True:
        return None
    border, plain = face.border(start)
    # (two colours that are much alike pass for one plain border: the design says which it is;
    # a black border must not route through _colour_fields where dark pixels count as warp fill)
    coloured = False
    material = None
    border_kind = "colour"
    if _is_dark_border(border):
        border_kind = "dark"
        fields = _dark_border_fields(face, border, dpi)
        field, marked, stock = fields if fields is not None else (None, None, None)
    elif plain and not (centring and centring.framed):
        border_kind = "plain"
        marked = _difference(face.pixels, border, dpi)
        field, material, stock = _stock_fields(face, border, dpi, marked, printed_back=side == "back")
    elif centring is None and side == "back":
        # Back without measurable centering: try stock warmth/contrast first, fall back to colour field
        marked = _difference(face.pixels, border, dpi)
        field, material, stock = _stock_fields(face, border, dpi, marked, printed_back=True)
        if field is None:
            field, marked, stock = _colour_fields(face)
    else:
        field, marked, stock = _colour_fields(face)
        coloured = True
    if field is None:
        return None   # the card cannot be told from what lies behind it
    edges = _edges(field, dpi, face.pixels, coloured=coloured)
    if surround_border is None and not (centring and centring.framed) and surround.fitted_edges_on_surround(
        face.pixels, edges
    ):
        return None
    if border_kind == "plain" and stock is not field:
        # A long stain touching the edge can pull the colour crossing into the
        # paper. Register just the mark strip to the retained stock in that case.
        # Keep all physical crossings, corner fits and wear measurements intact.
        for name, edge in _edges(stock, dpi, face.pixels, coloured=False).items():
            if edge["seen"]:
                edges[name]["mark_line"] = edge["line"]
    reasons: dict[str, str] = {}
    points = _corner_points(edges, field.shape, dpi, reasons)
    points = {name: None if start in CORNERS[name] else point for name, point in points.items()}
    material = material if material is not None else field
    measures = _corner_wear(material, points, dpi)
    wear = {name: value for name, value in measures.items() if value is not None}
    # A second fit is only for missing local backing. It cannot overrule an
    # excluded feed edge, an out-of-frame tip or an existing wear measurement.
    retry = {name for name, why in reasons.items() if why == "no_backing" and start not in CORNERS[name]}
    recovered = set()
    if coloured and retry and scans.card_size(*sorted(field.shape), dpi, tolerance=0.045):
        revised = _edges(field, dpi, face.pixels, coloured=True, fringe=True)
        rejected = {}
        extra = _corner_points(revised, field.shape, dpi, rejected, check_fringe=True)
        for name in retry:
            if rejected.get(name) == "unstable":
                reasons[name] = "unstable"
        recovered = {name for name in retry if extra[name] is not None}
        if recovered:
            edges = revised
            values = _corner_wear(field, {name: extra[name] for name in recovered}, dpi)
            for name in recovered:
                points[name], wear[name] = extra[name], values[name]
                del reasons[name]
    mark_centring = None if (centring is None or centring.landmark_conflict) else centring
    return _Outline(centring, edges, points, reasons, wear, marked, stock, material, recovered,
                    border_kind, border, mark_centring)


@dataclass
class _Face:
    """Keep the print measurement even when the physical outline cannot be recovered."""

    pixels: np.ndarray  # Aligned samples for the scanner band diagnostics.
    centring: Centering | None
    outline: _Outline | None
    plan: boundary.Alignment | None
    tilt: float | None
    start: str = ""
    tied_looks: dict[str, Look | None] = field(default_factory=dict)


# Preserve at least the original 16 combinations for linked passes on one face.
_MAX_TIED_COMBINATIONS = 16


def _back_centring_key(centring: Centering) -> tuple[float, float]:
    """Rotation-invariant severity of a back centering estimate (larger is stricter)."""
    sides = max(Centering._shares(*centring._sides()))
    ends = max(Centering._shares(*centring._ends()))
    return round(max(sides, ends), 6), round(min(sides, ends), 6)


def _back_tie_key(centring: Centering) -> tuple:
    """Order-invariant tie-breaker on equal back-centering severity, preferring firm complete evidence."""
    return (
        *_back_centring_key(centring),
        not centring.header_options,
        not centring.made_up,
        not centring.cropped,
        centring.border_model,
        centring.left_right,
        centring.top_bottom,
    )


def _shared_darkness(centrings: list[Centering]) -> bool | None:
    """Common border darkness across tied hypotheses of one face, or None if mixed/unclassified."""
    kinds = {c.dark_border for c in centrings if c.dark_border is not None}
    return next(iter(kinds)) if len(kinds) == 1 else None


def _look_rank(side: str, look: Look | None, cut_off: bool) -> tuple:
    """Rank tied hypotheses strictly (smaller tuple is stricter) using rotation-invariant scalars."""
    caps = measurement_caps(side, look) if look and look.wear else {}
    min_cap = min(caps.values(), default=10)
    if min_cap <= MAX_GRADE_FRONT_UNSEEN:
        rank_grade = float(min_cap)
    elif not look or not look.wear or (side == "front" and look.centring is None):
        rank_grade = MAX_GRADE_FRONT_UNSEEN + 0.5
    else:
        rank_grade = float(min(min_cap, 9 if cut_off and len(look.wear) < len(CORNERS) else 10))
    wears = tuple(-round(value, 4) for value in sorted(look.wear.values(), reverse=True)) if look else ()
    marks = (tuple(-round(value, 4) for value in sorted((*look.corner_marks.values(), *look.edge_marks.values()),
                                                        reverse=True))
             if look else ())
    worst_wear = wears[0] if wears else 0.0
    worst_marks = marks[0] if marks else 0.0
    seen = len(wears)
    back_key = (tuple(-value for value in _back_centring_key(look.centring))
                if side == "back" and look and look.centring is not None else (0.0, 0.0))
    no_marks = 0 if marks else 1
    return rank_grade, worst_wear, worst_marks, seen, back_key, no_marks, wears, marks


def _build_look(outline: _Outline | None, start: str, side: str, dpi: float,
                samples: MarkSamples | None = None) -> Look | None:
    if not outline or not outline.wear:
        return None
    corner_marks, edge_marks = _border_marks(outline, start, side, dpi, samples)
    return Look(outline.centring, start, outline.wear, corner_marks, edge_marks)


def _resolve_tied_centering(
    image: Image.Image,
    plan: boundary.Alignment | None,
    side: str,
    candidates: tuple[str, ...],
    measures: dict[str, Centering | None],
    *,
    include_review: bool = False,
) -> tuple[Centering | None, dict | None, set[str]]:
    """Resolve centering and landmark/header conflicts symmetrically across all tied feed edges."""
    conflicts: list[tuple[str, Centering, dict | None]] = []
    for edge in candidates:
        probe = measures[edge]
        if probe is None:
            continue
        if probe.landmark_conflict:
            check = None
            if side == "front":
                from card_grading import print_frame

                check = print_frame.check_front(image, plan, candidates, probe)
            conflicts.append((edge, probe, check))
        elif side == "front" and probe.framed:
            from card_grading import print_frame

            checked = print_frame.check_front(image, plan, candidates, probe)
            if checked and checked.get("conflict"):
                conflicts.append((edge, replace(probe, landmark_conflict=True), checked))
    conflicted = {edge for edge, _, _ in conflicts}
    if conflicts:
        _, probe, check = max(
            conflicts,
            key=lambda item: (bool(item[2] and item[2].get("conflict")), bool(item[2] and item[2].get("paths"))),
        )
        return probe, check, conflicted
    values = [measures[edge] for edge in candidates]
    valid = [m for m in values if m is not None]
    if any(m is None for m in values):
        if side == "back" and valid:
            # Never discard a supported back centering limit just because another
            # tied hypothesis failed to fit a border.
            strictest = max(valid, key=_back_centring_key)
            return replace(strictest, cropped="", cropped_min=0.0, tied_edges=frozenset(candidates),
                           dark_border=_shared_darkness(valid)), None, conflicted
        check = None
        if include_review and side == "front" and not valid:
            from card_grading import print_frame

            check = print_frame.check_front(image, plan, candidates, None)
        return None, check, conflicted
    first = values[0]
    same_model = all(same_border_model(first, m) for m in values[1:])
    if (same_model and not any(m.made_up for m in values)
            and all((m.left, m.right, m.top, m.bottom) == (first.left, first.right, first.top, first.bottom)
                    for m in values[1:])):
        if not first.framed:
            return replace(first, cropped="", cropped_min=0.0, tied_edges=frozenset(candidates),
                           dark_border=_shared_darkness(values)), None, conflicted
        return replace(first, dark_border=_shared_darkness(values)), None, conflicted
    if side == "back":
        # Never discard a back centering limit shared across every valid tied hypothesis
        # and upgrade primary condition_grade above every candidate.
        strictest = max(values, key=_back_centring_key)
        return replace(strictest, cropped="", cropped_min=0.0, tied_edges=frozenset(candidates),
                       dark_border=_shared_darkness(values)), None, conflicted
    return None, None, conflicted


def resolve_tied_front(
    image: Image.Image,
    candidates: tuple[str, ...],
    *,
    plan: boundary.Alignment | None = None,
    include_review: bool = False,
) -> tuple[Centering | None, boundary.Alignment | None, dict | None]:
    """Shared front tied-edge resolution for inspection views without duplicating face alignment."""
    if plan is None:
        _, plan = boundary.measurement_plan(image, True)
    face = BorderAnalysis(rgb.pixels(plan.apply(image) if plan else image))
    measures = {edge: face.measure(edge) for edge in candidates}
    centring, check, _ = _resolve_tied_centering(image, plan, "front", candidates, measures,
                                                 include_review=include_review)
    return centring, plan, check


def _measure_face(image: Image.Image, dpi: float, side: str, centring: Centering | None, start: str,
                  *, ambiguous: bool = False, candidates: tuple[str, ...] = ()) -> _Face:
    """Align once and share the same RGB pixels between centring and condition."""
    ambiguous = ambiguous or len(candidates) > 1
    tilt, plan = boundary.measurement_plan(image, bool(start))
    face = BorderAnalysis(rgb.pixels(plan.apply(image) if plan else image))
    if len(candidates) > 1:
        measures = {edge: face.measure(edge) for edge in candidates}
        resolved, _, conflicted = _resolve_tied_centering(image, plan, side, candidates, measures)
        outline_centring = None if (resolved is None or resolved.landmark_conflict) else resolved
        # A tied back whose hypotheses are partial or disagree on header side can still carry
        # a centering cap without asserting a fixed border model against linked passes.
        measured_vals = [m for m in measures.values() if m is not None]
        back_uncertain_model = (
            side == "back" and resolved is not None and not resolved.landmark_conflict
            and ((len(measured_vals) < len(candidates) and (resolved.made_up or resolved.framed))
                 or (len(measured_vals) > 1
                     and any(not same_border_model(measured_vals[0], m) for m in measured_vals[1:])))
        )
        if back_uncertain_model:
            resolved = replace(resolved, header_options=frozenset(m.border_model for m in measured_vals))
            outline_centring = resolved
        face_centring = resolved
        outlines: dict[str, _Outline | None] = {}
        tied_looks: dict[str, Look | None] = {}
        for edge in candidates:
            out = _outline(face, dpi, side, measures[edge], edge)
            if out is not None:
                if edge in conflicted:
                    out.mark_centring = None
                out.centring = outline_centring
            outlines[edge] = out
            tied_looks[edge] = _build_look(out, edge, side, dpi)
        # Candidate-only locations may expose damage. They cannot act as
        # corroborating clean tips when ranking or combining the passes.
        common = _common_sites(tied_looks, "wear")
        for edge, option in tied_looks.items():
            if option:
                tied_looks[edge] = replace(option, provisional=frozenset(option.wear) - common)
        chosen = min(candidates, key=lambda edge: _look_rank(side, tied_looks[edge], True))
        return _Face(face.pixels, face_centring, outlines[chosen], plan, tilt, chosen, tied_looks)
    if plan or centring is None:
        # An older centring supplied by a caller may have been in the source grid.
        centring = face.measure(start)
    elif start and not centring.framed and not centring.made_up:
        centring = replace(centring, cropped=start,
                           cropped_min=centring.cropped_min if centring.cropped == start else 0.0)
    outline = _outline(face, dpi, side, centring, start)
    if ambiguous and (centring is None or (centring.made_up and not centring.landmark_conflict)):
        # Check for a front header-inversion conflict before discarding a
        # hypothetical design width. Preserve the physical fits and wear, and
        # never let a hypothetical border support a condition estimate.
        conflict = None
        if side == "front" and centring is not None:
            edges = (start, "")
            if centring.landmark_conflict:
                conflict = centring
            elif centring.framed:
                from card_grading import print_frame

                checked = print_frame.check_front(image, plan, edges, centring)
                if checked and checked.get("conflict"):
                    conflict = replace(centring, landmark_conflict=True)
        centring = conflict
        if outline:
            if conflict is not None:
                outline.mark_centring = None
            outline.centring = None
    return _Face(face.pixels, centring, outline, plan, tilt, start)


def _look_options(image: Image.Image, dpi: float, side: str, centring: Centering | None, cut_off: bool = False,
                  *, start: str | None = None, review: edge_review.Review | None = None
                  ) -> tuple[Centering | None, Look | None, dict[str, Look | None]]:
    """Assess one side, returning per-edge look hypotheses when feed-edge evidence ties."""
    candidates = ()
    if start is None:
        # A front can have measurable print below the minimum size for corner wear.
        minimum = 50 if side == "front" else 100
        candidates = scan_start_candidates(image) if cut_off and min(image.size) >= minimum else ()
        start = candidates[0] if candidates else ""
    face = _measure_face(image, dpi, side, centring, start, candidates=candidates)
    if review is not None:
        review.observe(image, side, dpi, face, candidates)
    if face.tied_looks:
        return face.centring, face.tied_looks[face.start], face.tied_looks
    look = _build_look(face.outline, face.start, side, dpi)
    return face.centring, look, {face.start: look}


def _look(image: Image.Image, dpi: float, side: str, centring: Centering | None, cut_off: bool = False,
          *, start: str | None = None, review: edge_review.Review | None = None
          ) -> tuple[Centering | None, Look | None]:
    """Assess one side, excluding the edge that entered the scanner first if capture flagged it."""
    centring_out, look, _ = _look_options(image, dpi, side, centring, cut_off, start=start, review=review)
    return centring_out, look


def _border_marks(outline: _Outline, start: str, side: str, dpi: float,
                  samples: MarkSamples | None = None) -> tuple[dict, dict]:
    centring = outline.centring if outline.centring is not None else outline.mark_centring
    if side == "front" and centring is not None and not centring.landmark_conflict:
        widths = {"left": centring.left, "right": centring.right, "top": centring.top, "bottom": centring.bottom}
        edges = {name: edge for name, edge in outline.edges.items() if name != start and edge["seen"]}
        return _marks(outline.marked, outline.stock, edges, outline.points, widths, dpi, samples)
    return {}, {}


def _supported(edge: dict, dpi: float) -> np.ndarray:
    """Rows or columns with visible backing and a crossing close to the fitted edge."""
    if edge["line"] is None:
        return np.zeros_like(edge["visible"])
    slope, offset = edge["line"]
    pos = edge["position"]
    residual = np.abs(pos - (slope * np.arange(len(pos)) + offset))
    return edge["visible"] & (residual <= max(2, dpi * 0.3 / 25.4))


def _edge_paths(outline: _Outline, side: str, size: tuple[int, int], dpi: float) -> list:
    """Compact the measured crossings into short runs, leaving gaps where the backing disappears."""
    edge = outline.edges[side]
    if edge["line"] is None:
        return []
    vertical = side in ("left", "right")
    width, height = size
    positions = edge["position"]
    index = np.arange(len(positions))
    # Ignore fibres and the curved tips. Each sample summarises about 1.5 mm.
    supported = _supported(edge, dpi)
    step = max(4, round(1.5 * dpi / 25.4))
    paths, run = [], None
    for first in range(0, len(index), step):
        sel = index[first:first + step]
        hits = sel[supported[sel]]
        if len(hits) < len(sel) * 0.55:
            run = None
            continue
        along, inset = float(np.median(hits)), float(np.median(positions[hits]))
        if side in ("right", "bottom"):
            inset = (width if vertical else height) - 1 - inset
        if run is None:
            run = []
            paths.append(run)
        run.append((inset, along) if vertical else (along, inset))
    if not paths:
        return []
    # End each supported line at the same local intersection used for wear.
    ends = [outline.points[name] for name, sides in CORNERS.items() if side in sides]
    axis = 1 if vertical else 0
    for point, path, end in ((ends[0], paths[0], 0), (ends[1], paths[-1], -1)):
        if point is None:
            continue
        gap = (path[end][axis] - point[axis]) * (1 if end == 0 else -1)
        if gap <= step / 2:
            path[end] = point
        elif gap <= 2 * step:
            path.insert(0 if end == 0 else len(path), point)
    # The SVG origin is the outer corner of the first pixel. Index zero is its centre.
    return [[[round(x + 0.5, 2), round(y + 0.5, 2)] for x, y in path] for path in paths if len(path) >= 2]


def _common_sites(options: dict[str, Look | None], metric: str) -> set[str]:
    """A possible feed direction may rule out a site. It cannot establish coverage by itself."""
    return set.intersection(*(set(getattr(look, metric)) if look else set() for look in options.values()))


def inspect_boundary(image: Image.Image, dpi: float, side: str, cut_off: bool = False) -> dict:
    """Read-only evidence for this face alone, even when no corner can be measured."""
    return measure_boundary(image, dpi, side, cut_off)[0]


def measure_boundary(image: Image.Image, dpi: float, side: str, cut_off: bool,
                     samples: MarkSamples | None = None, *, review: edge_review.Review | None = None
                     ) -> tuple[dict, _Outline | None, boundary.Alignment | None, Look | None]:
    """Return the view and its underlying measurements together so diagnostic overlays never refit the edges."""
    candidates = scan_start_candidates(image) if cut_off and min(image.size) >= 100 else ()
    start = candidates[0] if candidates else ""
    face = _measure_face(image, dpi, side, None, start, candidates=candidates)
    start = face.start
    if review is not None:
        review.observe(image, side, dpi, face, candidates)
    outline, plan, tilt = face.outline, face.plan, face.tilt
    size = plan.size if plan else image.size
    edges = {edge: _edge_paths(outline, edge, size, dpi) if outline and edge != start else []
             for edge in ("top", "right", "bottom", "left")}
    supported = {s: _supported(e, dpi) for s, e in outline.edges.items() if s != start} if outline else {}
    edge_support = {s: round(100 * float(mask.mean())) for s, mask in supported.items()}
    look = None
    corner_marks, edge_marks = {}, {}
    if outline and outline.wear:
        # Plain shadow analysis reads outline.centring directly; keep mark values without
        # exposing plain pixel samples when the front geometry itself is unestablished.
        mark_samples = samples if (outline.centring is not None or outline.border_kind != "plain") else None
        corner_marks, edge_marks = _border_marks(outline, start, side, dpi, mark_samples)
        look = Look(outline.centring, start, outline.wear, corner_marks, edge_marks)
    frame = None
    if (outline and side == "front" and outline.centring and not outline.centring.made_up
            and not outline.centring.landmark_conflict
            and all(s in supported and supported[s].any() for s in edges)):
        # Offset each fitted edge by its measured print margin. Even a preview-only
        # scan can have a slope, so the guides must follow it in source coordinates.
        inner = {}
        for s in edges:
            slope, offset = outline.edges[s]["line"]
            inner[s] = slope, offset + getattr(outline.centring, s)
        frame = []
        for name in ("top-left", "top-right", "bottom-right", "bottom-left"):
            vertical, horizontal = CORNERS[name]
            point = _meeting(inner[vertical], inner[horizontal], name, size[::-1])
            frame.append([round(value + 0.5, 2) for value in point])
        frame.append(frame[0])
    corners, corner_support, recovered = {}, {}, []
    for name, sides in CORNERS.items():
        point = outline.points[name] if outline else None
        code = "".join(part[0] for part in name.split("-"))
        if outline and name in outline.recovered:
            recovered.append(code)
        if outline and all(s in supported and outline.edges[s]["line"] is not None for s in sides):
            v, h = (outline.edges[s]["line"] for s in sides)
            x, y = _meeting(v, h, name, size[::-1])
            bands = [supported[s][band] for s, _, band in _corner_bands(name, x, y, outline.edges, dpi)]
            if all(len(b) for b in bands):
                corner_support[code] = round(100 * min(float(b.mean()) for b in bands))
        if point is not None:
            corners[code] = {"point": [round(value + 0.5, 2) for value in point],
                             "wear_mm": round(outline.wear[name], 3), "reason": None}
        else:
            reason = outline.reasons.get(name, "no_fit") if outline else "no_outline"
            if start in sides:
                reason = "leading_edge"
            elif min(image.size) < 100:
                reason = "too_small"
            corners[code] = {"point": None, "wear_mm": None, "reason": reason}
    if plan:
        # The loupe, full-resolution canvas and human labels all use source pixels.
        edges = {s: [[plan.source_point(*p) for p in path] for path in runs] for s, runs in edges.items()}
        if frame:
            frame = [plan.source_point(*p) for p in frame]
        for corner in corners.values():
            if corner["point"] is not None:
                corner["point"] = plan.source_point(*corner["point"])
    view = {"width": image.width, "height": image.height, "side": side, "dpi": dpi, "cut_edge": start or None,
            "cut_edge_candidates": list(candidates),
            "tilt_deg": round(tilt, 3) if tilt is not None else None, "deskewed": bool(plan and plan.angle),
            "edge_support_pct": edge_support, "corner_support_pct": corner_support, "recovered": recovered,
            "print_path": frame, "edge_marks_pct": {s: round(100 * v, 2) for s, v in edge_marks.items()},
            "corner_marks_pct": {"".join(p[0] for p in n.split("-")): round(100 * v, 2)
                                 for n, v in corner_marks.items()},
            "edges": edges, "corners": corners, "corners_seen": len(outline.wear) if outline else 0}
    if face.tied_looks:
        # Keep the actual pixels available for inspecting possible wear, but
        # exclude any point unavailable under another plausible feed edge.
        confirmed = _common_sites(face.tied_looks, "wear")
        view["provisional_corners"] = [
            "".join(part[0] for part in name.split("-"))
            for name in (look.wear if look else ()) if name not in confirmed
        ]
        # Raw diagnostics count extracted points, including candidate locations.
        # Only a confirmed point can contribute to the operator's coverage.
        view["confirmed_corners_seen"] = len(confirmed)
        if look:
            look = replace(look, provisional=frozenset(look.wear) - confirmed)
        for code in view["provisional_corners"]:
            corners[code]["provisional"] = True
    if face.centring and face.centring.landmark_conflict:
        view["centering_conflict"] = side
        if side == "back" and look:
            look = replace(look, centring=None)  # No disputed back ratio in severity trials.
    return view, outline, plan, look


def _together(looks: list[Look], support: list[set[str]] | None = None) -> Look:
    """Use supported measurements at each site. An unsupported-only site stays provisional.

    The separate clearance report prevents a provisional corner from approving
    an assessment. Keep its visible wear for inspection, including older scans.
    """
    def mean(measures: list[dict[str, float]]) -> dict[str, float]:
        result = {}
        for name in dict.fromkeys(name for measure in measures for name in measure):
            preferred = [m[name] for m, sites in zip(measures, support, strict=True)
                         if name in m and name in sites] if support else []
            result[name] = float(np.mean(sorted(preferred or [m[name] for m in measures if name in m])))
        return result
    if len(looks) == 1:
        return looks[0]
    starts = {look.start for look in looks}
    centrings = [look.centring for look in looks if look.centring is not None]
    edges = [s for look, s in zip(looks, support, strict=True) if look.centring is not None] if support else None
    wear = mean([look.wear for look in looks])
    provisional = frozenset(wear).difference(*(look.confirmed_corners for look in looks))
    merged = combined(centrings, support=edges, for_assessment=True)
    if any(c.header_options for c in centrings):
        # Never resurrect a centering estimate from structurally incompatible passes.
        compatible = (
            merged is not None
            or (compatible_darkness(centrings)
                and not any(c.framed and c.cropped for c in centrings)
                and bool(set.intersection(*(c.border_families for c in centrings)))
                and all(c.header_options for c in centrings))
        )
        if compatible:
            # Averaging two different guesses can lose both limits. Only a
            # complete observation of a single matching border family resolves
            # header-direction uncertainty; heterogeneous family options keep
            # every stricter supported bound.
            complete = {c.border_model for c in centrings
                        if not (c.header_options or c.tied_edges or c.made_up or c.cropped)}
            unresolved = [c for c in centrings
                          if c.header_options
                          and (len(c.border_families) > 1 or c.header_options.isdisjoint(complete))]
            if unresolved:
                if merged:
                    unresolved.append(merged)
                merged = max(unresolved, key=_back_tie_key)
    return Look(merged, starts.pop() if len(starts) == 1 else "",
                wear, mean([look.corner_marks for look in looks]), mean([look.edge_marks for look in looks]),
                provisional=provisional)


def _back_limit(look: Look | None) -> int | None:
    if look is None or look.centring is None:
        return None
    return _allowed(look.centring.worst, BACK_CENTRING_LIMITS)


def measurement_caps(side: str, look: Look) -> dict[tuple[str, str], int]:
    """Caps by measurement and location, shared by grading and the read-only inspector."""
    caps = {}
    # One corner may be a step worse than the rest: PSA's standards speak of "one or two corners",
    # and one corner of a scan reads a little high by itself (the one in the scanner's shadow)
    grades = sorted((_allowed(value, CORNER_LIMITS), value, name) for name, value in look.wear.items())
    for place, (grade, _, name) in enumerate(grades):
        # A hypothetical sharp tip must never improve the cap from a
        # confirmed worn one. Preserve the separate worst-case wear trial
        # when the damage itself is provisional.
        if place == 0 and len(grades) > 1 and (name in look.provisional or len(look.confirmed_corners) > 1):
            grade = min(grade + 1, grades[1][0])
        caps["wear", name] = grade
    for name, value in look.corner_marks.items():
        caps["marks", name] = _allowed(value, CORNER_MARK_LIMITS)
    for name, value in look.edge_marks.items():
        caps["edge", name] = _allowed(value, EDGE_MARK_LIMITS)
    if side == "back" and (limit := _back_limit(look)) is not None:
        caps["centering", ""] = limit
    return {key: max(grade, LOWEST_GRADE) for key, grade in caps.items()}


def _limits(side: str, look: Look) -> list[tuple[int, str]]:
    """(grade, why) for everything that a side of a card shows and that limits its grade."""
    limits = []
    for (metric, name), grade in measurement_caps(side, look).items():
        if grade >= 10:
            continue
        if metric == "wear":
            why = f"{side} {name} corner worn back {look.wear[name]:.2f} mm"
        elif metric == "marks":
            why = f"{side} {name} corner discoloured"
        elif metric == "edge":
            why = f"{side} {name} border marked"
        elif look.centring.landmark_conflict:
            why = "check the printed frame on the back"
        else:
            why = f"back off centre ({look.centring.left_right} or {look.centring.top_bottom})"
        limits.append((grade, why))
    return limits


def assess(front: Image.Image, back: Image.Image | None = None, dpi: float = 300.0,
           centring: Centering | None = None, cut_off: bool = False) -> Condition:
    """What the scans of a card say of its condition (not counting the centring of its front).

    ``centring`` is that of the front when it has been measured already. ``cut_off`` says that
    the scans may not show the edge that went into the scanner first (see ``NOTE_CUT_OFF``).
    """
    return assess_scans([(front, back, cut_off, centring)], dpi)


def _look_pair(scan: tuple, resolution: float, edges: tuple[str, str] | None,
               reviews: dict[str, edge_review.Review] | None = None):
    def measure(side: str, image: Image.Image):
        front = side == "front"
        edge = edges[0 if front else 1] if edges is not None else None
        return _look_options(image, resolution, side, scan[3] if front else None, scan[2], start=edge,
                             review=reviews[side] if reviews else None)

    return rgb.process_sides(scan[0], scan[1], measure)


# Only combine previously sampled numeric readings here. The separate limit
# for actually processing full-size images in confidence.check_edges stays 16.
_MAX_POOLED_READINGS = 16_384


def _too_many_choices(entries) -> bool:
    count = 1
    limit = max(_MAX_TIED_COMBINATIONS, _MAX_POOLED_READINGS // max(1, len(entries)))
    for _, _, options, _ in entries:
        count *= len(options)
        if count > limit:
            return True
    return False


def _strongest_site(ordered, metric, site):
    """One feasible selection showing the largest pooled reading at this location."""
    # Each pass can supply at most one reading. Include all unavoidable
    # readings, then only optional ones that would increase the mean.
    selected = []
    optional = []
    required = []
    for index, options in enumerate(ordered):
        present = [(getattr(look, metric)[site], look) for look in options
                   if look is not None and site in getattr(look, metric)]
        if not present:
            selected.append(options[0])
            continue
        value, best = max(present, key=lambda pair: pair[0])
        if len(present) == len(options):
            selected.append(best)
            required.append(value)
        else:
            selected.append(next(look for look in options if look is None or site not in getattr(look, metric)))
            optional.append((value, index, best))
    total, count = sum(sorted(required)), len(required)
    for value, index, best in sorted(optional, key=lambda entry: -entry[0]):
        if count and value * count <= total:
            break
        selected[index] = best
        total += value
        count += 1
    return tuple(selected)


def _diagnostic_choices(side: str, choices, cut_off: bool):
    """Show examples of possible damage, never a grade from an incomplete search.

    Retain one real reading per pass. Include both conspicuous individual
    defects and cases where two worn tips rule out the one-corner allowance.
    Never combine mutually exclusive readings from the same pass.
    """
    ordered = [sorted(options, key=lambda look: _look_rank(side, look, cut_off)) for options in choices]
    yield tuple(options[0] for options in ordered)
    for metric in ("wear", "corner_marks", "edge_marks"):
        sites = {site for options in ordered for look in options if look for site in getattr(look, metric)}
        for site in sorted(sites):
            yield _strongest_site(ordered, metric, site)
    for pair in combinations(CORNERS, 2):
        for threshold in CORNER_LIMITS.values():
            def excess(look, sites=pair, limit=threshold):
                if look is None:
                    return 0.0
                return sum(look.wear[site] - limit for site in sites if site in look.wear)

            yield tuple(max(options, key=excess) for options in ordered)


def _backing_conflicts(side: str, merged: Look, looks: list[Look]) -> set[str]:
    """Flag damage that would set a stricter limit without the margin requirement."""
    caps = measurement_caps(side, merged)
    all_readings = measurement_caps(side, _together(looks))
    return {f"{side} {key[1] or 'centering'}" for key, limit in all_readings.items()
            if limit < caps.get(key, 10)}


def _select_side_looks(
    side: str,
    entries: list[tuple[int, Look | None, dict[str, Look | None], set[str] | None]],
    *,
    cut_off: bool,
    mixed_model: bool,
    conflicts: set[str] | None = None,
) -> list[tuple[int, Look | None, set[str] | None]]:
    """Rank pooled readings exactly for grading or return diagnostic examples for review."""
    if not any(len(opts) > 1 for _, _, opts, _ in entries):
        return [(idx, chosen, sup) for idx, chosen, _, sup in entries]
    if len(entries) == 1:
        idx, chosen, _, sup = entries[0]
        return [(idx, chosen, sup)]
    choices = [list(opts.values()) for _, _, opts, _ in entries]
    best_rank = None
    best_combo = None
    candidates = _diagnostic_choices(side, choices, cut_off) if _too_many_choices(entries) else product(*choices)
    for combo in candidates:
        combo_looks = [look for look in combo if look is not None]
        combo_support = ([sup for look, (_, _, _, sup) in zip(combo, entries, strict=True) if look is not None]
                         if entries[0][3] is not None else None)
        merged = _together(combo_looks, combo_support) if combo_looks else None
        if merged is not None and combo_support and conflicts is not None and len(combo_looks) > 1:
            # Two feed hypotheses can give identical supported measurements
            # while only one exposes a chip on an unsupported edge. Keep the
            # warning without treating that chip as a verified measurement.
            conflicts.update(_backing_conflicts(side, merged, combo_looks))
        if merged is not None and mixed_model:
            merged = replace(merged, centring=None)
        rank = _look_rank(side, merged, cut_off)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_combo = combo
    return [(idx, look, sup) for (idx, _, _, sup), look in zip(entries, best_combo, strict=True)]


def assess_scans(scans: list[tuple], dpi: float = 300.0, *,
                 feed_edges: list[tuple[str, str]] | None = None,
                 support: list[dict[str, set[str]]] | None = None,
                 review_sources: list[dict] | None = None) -> Condition:
    """What several scans of one card say of its condition together (see ``assess``, which is this for one scan).

    Each scan is its front, its back if it has one, whether it may not show the edge that went
    into the scanner first, the centring of its front when that has been measured and, when it
    is not ``dpi``, its resolution. A card that went in the other way round the second time shows
    the corners that its first scan did not: a corner counts as it is seen, in whichever scan
    that is. The images of a side have to be the same way up. For a sensitivity check,
    feed_edges fixes the excluded front and back edges of each scan, in the same order.

    The grade is the lowest that anything measured allows, and 10 when nothing was found: but
    only of a card whose front was looked at. A 10 takes all four corners of both faces, seen at
    ``FINE_DPI`` or more; with fewer, or coarser, it is a 9 at most. With no corner of the front
    measured there is no grade (see ``MAX_GRADE_FRONT_UNSEEN``), unless something that was
    measured limits the card to an 8 or lower: such a limit stands, whatever was not seen.
    """
    resolutions = [scan[4] if len(scan) > 4 and scan[4] else dpi for scan in scans]
    fronts: list[Centering | None] = []
    side_entries: dict[str, list[tuple[int, Look | None, dict[str, Look | None], set[str] | None]]] = {
        "front": [], "back": [],
    }
    bases: dict[str, float] = {}
    reviews = []
    landmark_conflicts = set()
    mixed_models = set()
    models: dict[str, Centering] = {}
    border_darkness: dict[str, set[bool]] = {}
    back_families: set[tuple[float, float]] | None = None
    for i, (scan, resolution) in enumerate(zip(scans, resolutions, strict=True)):
        # Use a separate result per face. A hypothetical feed edge is never another observation.
        checks = None
        if review_sources and feed_edges is None:
            checks = {side: edge_review.Review(review_sources[i], support[i][side] if support else None)
                      for side in side_entries}
            reviews.extend(checks.values())
        pair = _look_pair(scan, resolution, feed_edges[i] if feed_edges is not None else None, checks)
        fronts.append(pair["front"][0] if "front" in pair else None)
        for side, (centring, look, options) in pair.items():
            if centring and centring.dark_border is not None:
                seen_dark = border_darkness.setdefault(side, set())
                seen_dark.add(centring.dark_border)
                if len(seen_dark) > 1:
                    mixed_models.add(side)
            if centring and side == "back":
                possible = centring.border_families
                back_families = possible if back_families is None else back_families & possible
                if not back_families:
                    mixed_models.add(side)
            if (centring and not centring.header_options
                    and not same_border_model(models.setdefault(side, centring), centring)):
                mixed_models.add(side)
            if centring and (centring.landmark_conflict or side in mixed_models):
                landmark_conflicts.add(side)
            base = bases.setdefault(side, resolution)
            if resolution != base:
                factor = base / resolution
                if look is not None and look.centring is not None:
                    look = replace(look, centring=look.centring.scaled(factor))
                options = {
                    edge: (replace(opt, centring=opt.centring.scaled(factor))
                           if opt is not None and opt.centring is not None else opt)
                    for edge, opt in options.items()
                }
            side_entries[side].append((i, look, options, support[i][side] if support else None))
    any_cut_off = any(scan[2] for scan in scans)
    looks: dict[str, list[Look]] = {"front": [], "back": []}
    supported: dict[str, list[set[str]]] = {"front": [], "back": []}
    pass_sites: list[set[str]] = [set() for _ in scans]
    borders: set[str] = set()
    conflicts: set[str] = set()
    ambiguous = False
    for side in ("front", "back"):
        if side not in bases:
            continue
        selected = _select_side_looks(side, side_entries[side], cut_off=any_cut_off,
                                      mixed_model=side in mixed_models, conflicts=conflicts)
        for (idx, look, sup), (_, _, options, _) in zip(selected, side_entries[side], strict=True):
            if len(options) > 1:
                ambiguous = True
            # Intersect within a pass first. Only then can a complementary
            # observation of this physical copy fill a missing location.
            pass_sites[idx].update(f"{side} {corner}" for corner in _common_sites(options, "wear"))
            borders.update(f"{side} {edge} border" for edge in _common_sites(options, "edge_marks"))
            if look is not None:
                looks[side].append(look)
                if sup is not None:
                    supported[side].append(sup)
    pass_corners = [frozenset(sites) for sites in pass_sites]
    # Preserve the distinction between an absent face and an image with no measurable outline.
    looked = {side: _together(found, supported[side]) if found else None
              for side, found in looks.items() if side in bases}
    # A face without a usable outline can still contradict the border model.
    # Keep the measured wear, even when only one pass contributes corners.
    # An isolated landmark warning still allows a separate condition reading.
    agreed = {side: replace(look, centring=None) if look is not None and side in mixed_models else look
              for side, look in looked.items()}
    result = assess_looks(agreed, resolutions, any_cut_off)
    if ambiguous:
        sites = set().union(*pass_sites)
        front_count = sum(site.startswith("front ") for site in sites)
        back_count = sum(site.startswith("back ") for site in sites) if "back" in bases else None
        grade = result.grade
        notes = tuple(n for n in result.notes if n != NOTE_CUT_OFF)
        # Confirmed front centering does not confirm front corners. Without a
        # confirmed front tip, only a measured defect at or below
        # MAX_GRADE_FRONT_UNSEEN can set a condition ceiling.
        if not front_count and grade and grade > MAX_GRADE_FRONT_UNSEEN:
            grade = None
            notes = tuple(n for n in notes if not n.startswith("nothing found"))
        if grade == 10 and (front_count < 4 or back_count != 4):
            grade = 9
        actual = borders | {f"{site} corner" for site in sites}
        note = ("A possible feed edge crosses the measured area. Only corners visible in every plausible "
                "orientation count. Check possible wear against the original.")
        if not front_count and grade:
            note += " This is a provisional limit only. No front tip is confirmed."
        if any(_too_many_choices(entries) for entries in side_entries.values()):
            grade = None
            notes = tuple(n for n in notes if not n.startswith("nothing found"))
            note = ("Too many possible feed directions to verify a condition estimate. "
                    "Only confirmed corners count. Check possible wear against the original scans.")
        notes += (note,)
        result = replace(result, grade=grade, notes=notes, corners_seen=front_count, back_corners_seen=back_count,
                         observed=tuple(site for site in result.observed if site in actual))
    if support and len(scans) > 1:
        for side, merged in looked.items():
            if merged is not None and len(looks[side]) > 1:
                conflicts.update(_backing_conflicts(side, merged, looks[side]))
    return replace(result, front_centrings=tuple(fronts), pass_corners=tuple(pass_corners),
                   landmark_conflicts=frozenset(landmark_conflicts),
                   conflicts=tuple(sorted(conflicts)), reviews=edge_review.columns(reviews))


def assess_looks(looked: dict[str, Look | None], resolutions: list[float], cut_off: bool) -> Condition:
    """Apply the same condition rules to combined measurements and isolated inspection trials."""
    seen = {side: look for side, look in looked.items() if look is not None}
    limits = [limit for side, look in seen.items() for limit in _limits(side, look)]
    back_count = len(seen["back"].confirmed_corners) if "back" in seen else (0 if "back" in looked else None)
    if not seen:
        return Condition(None, ("the card's outline could not be told from what lies around it",), None, None,
                         back_corners_seen=back_count)

    def worst(measures: list[dict[str, float]]) -> float | None:
        return max((value for measure in measures for value in measure.values()), default=None)

    limits.sort(key=lambda limit: limit[0])
    corners_seen = len(seen["front"].confirmed_corners) if "front" in seen else 0
    # A complementary pass can add several findings ahead of an earlier
    # one in this order. Keep every site in the sealed record so review
    # can tell a displaced note from a lost observation.
    notes = [why for _, why in limits]
    notes += [NOTE_FRONT_UNSEEN if side == "front" else f"the {side} could not be looked at"
              for side, look in looked.items() if look is None]
    grade: int | None
    front = seen.get("front")
    if not front or front.centring is None or not corners_seen:
        # With no confirmed front corners or no measurable picture border,
        # measured defects can still rule out high grades, but missing front
        # evidence cannot support a ceiling above MAX_GRADE_FRONT_UNSEEN.
        if corners_seen:
            notes.append("front corner shape only, the printed border could not be measured")
        grade = limits[0][0] if limits and limits[0][0] <= MAX_GRADE_FRONT_UNSEEN else None
    else:
        grade = limits[0][0] if limits else 10
        if grade == 10 and max(resolutions) < FINE_DPI:
            grade = 9
            notes.append(f"nothing found at {max(resolutions):.0f} dpi, which cannot tell a 10 from a 9: "
                         "scan at 600 dpi to look closer")
    # corners that no scan showed: a 10 has four sharp corners
    if cut_off and any(len(look.confirmed_corners) < len(CORNERS) for look in seen.values()):
        # (the scans began at their edge)
        grade = None if grade is None else min(grade, 9)
        notes.append(NOTE_CUT_OFF)
    else:
        if 0 < corners_seen < len(CORNERS):   # (the image ends at the card's edge there: see ``_look``)
            grade = None if grade is None else min(grade, 9)
            notes.append(f"only {corners_seen} of the front's {len(CORNERS)} corners were seen")
        if len(resolutions) > 1:
            notes.append(f"seen in {len(resolutions)} scans")
    # Preserve the front measurements, including real wear. A missing reverse is not evidence of a clean one.
    if grade == 10 and back_count != len(CORNERS):
        grade = 9
        if "back" not in looked:
            notes.append("the back is missing")
        elif back_count:
            notes.append(f"only {back_count} of the back's {len(CORNERS)} corners were seen")
    observed = tuple(f"{side} {site} {kind}" for side, look in seen.items()
                     for kind, readings in (("corner", look.confirmed_corners), ("border", look.edge_marks))
                     for site in sorted(readings))
    # Only a measured, limiting back border gets a receipt field. Display percentages
    # are rounded and can be identical on opposite sides of a grade boundary.
    back = seen.get("back")
    limit = _back_limit(back) if back and back.centring and not back.centring.landmark_conflict else None
    return Condition(grade, tuple(notes), worst([look.wear for look in seen.values()]),
                     worst([look.corner_marks | {"edge " + name: value for name, value in look.edge_marks.items()}
                            for look in seen.values()]), corners_seen, back_count, observed,
                     back_centering_grade=limit if limit and limit < 10 else None)
