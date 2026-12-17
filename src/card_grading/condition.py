"""Estimate, from the scans of a card, the highest grade that nothing seen on them rules out.

What a scan from a sheet-fed scanner shows of a card's condition, besides its centring (see
``centering``):

- **Corners**: how far each corner is worn back from the point where its two edges meet. A sharp
  corner reaches that point; a rounded or frayed one stops short of it.
- **Marks** on the front: discolouration of the plain border at the corners and along the edges
  (toning, dirt, a stain, a crease), as the share of the border there that is not of its colour.
- The centring of the back, which may be further off than the front's.

Dents in the edges are not looked at: on the scans of a sheet-fed scanner the streaks at the
edge where the scan begins, and print close to the edge of a back, measure as dents.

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

from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from card_grading import boundary, scans
from card_grading.centering import Centering, combined, measure_aligned, scan_start, scan_start_candidates

# How different from the border colour (0-255) a pixel may be and still be card (as in ``centering``)
TOLERANCE = 28.0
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

    def columns(self) -> dict:
        """The catalogue columns of the condition."""
        def number(value: float | None, digits: int) -> str:
            return "" if value is None else f"{value:.{digits}f}"
        return {"condition_grade": "" if self.grade is None else str(self.grade),
                "condition_note": "; ".join(self.notes), "corner_wear": number(self.corner_wear, 2),
                "border_marks": number(self.marks, 2), "corners_seen": str(self.corners_seen),
                "back_corners_seen": "" if self.back_corners_seen is None else str(self.back_corners_seen)}


def _allowed(value: float, limits: dict[int, float]) -> int:
    """The highest grade whose limit a measure keeps within."""
    return next((grade for grade, limit in limits.items() if value <= limit), min(limits) - 1)


def _border_colour(rgb: np.ndarray) -> tuple[np.ndarray, bool]:
    """The colour of the card's border (from a ring just inside its edge), and whether the border is plain."""
    height, width = rgb.shape[:2]
    skip_x, skip_y = max(1, round(width * 0.02)), max(1, round(height * 0.02))
    ring_x, ring_y = max(1, round(width * 0.02)), max(1, round(height * 0.02))
    inner = rgb[skip_y:height - skip_y, skip_x:width - skip_x]
    ring = np.concatenate([inner[:ring_y].reshape(-1, 3), inner[-ring_y:].reshape(-1, 3),
                           inner[:, :ring_x].reshape(-1, 3), inner[:, -ring_x:].reshape(-1, 3)])
    border = np.median(ring, axis=0)
    return border, bool((np.abs(ring - border).max(axis=1) > TOLERANCE).mean() <= 0.25)


def _difference(rgb: np.ndarray, border: np.ndarray, dpi: float) -> np.ndarray:
    """For every pixel of the image's frame: how far its colour is from the border's (0 inside the frame)."""
    height, width = rgb.shape[:2]
    frame = min(round(FRAME_MM / 25.4 * dpi), height // 2, width // 2)
    difference = np.zeros((height, width), np.float32)
    middle = slice(frame, height - frame)
    for area in ((slice(0, frame), slice(None)), (slice(height - frame, height), slice(None)),
                 (middle, slice(0, frame)), (middle, slice(width - frame, width))):
        red, green, blue = (np.abs(rgb[area][:, :, channel] - border[channel]) for channel in range(3))
        difference[area] = np.maximum(np.maximum(red, green), blue)
    return difference


def _stock_fields(rgb: np.ndarray, border: np.ndarray, dpi: float, difference: np.ndarray, *,
                  printed_back: bool) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Stock evidence for edge fitting and for the material inside the tips.

    Up to ``TOLERANCE`` it is card, beyond it surround.

    Where the border is warmer than the scanner's backing, that tells them apart: 0 at the
    border's warmth, twice the tolerance at the backing's. Otherwise it is the difference from the
    border's colour, when the backing is clearly of another colour. Shadow and the fill beyond the
    scan are surround either way. ``None`` when the border cannot be told from the backing (a grey
    border in front of the grey backing), or no backing shows.
    """
    frame = max(2, round(0.5 / 25.4 * dpi))
    outer = np.concatenate([rgb[:frame].reshape(-1, 3), rgb[-frame:].reshape(-1, 3),
                            rgb[:, :frame].reshape(-1, 3), rgb[:, -frame:].reshape(-1, 3)])
    surround = outer[(np.abs(outer - border).max(axis=1) > TOLERANCE) & (outer.max(axis=1) > 60)]
    if len(surround) < 50:
        return None, None
    backing = np.median(surround, axis=0)
    contrast = (border[0] - border[2]) - (backing[0] - backing[2])
    if contrast < MIN_WARMTH_CONTRAST:
        field = difference if np.abs(backing - border).max() >= 2 * TOLERANCE else None
        return field, field
    # (only the frame matters, but these are cheap over the whole image; inside the frame all is card)
    warmth = rgb[:, :, 0] - rgb[:, :, 2]
    field = ((border[0] - border[2]) - warmth) * (2 * TOLERANCE / contrast)
    brightest = np.maximum(np.maximum(rgb[:, :, 0], rgb[:, :, 1]), rgb[:, :, 2])
    shadow = brightest < min(border.max(), backing.max()) - SHADOW_DARKER
    material = field
    if printed_back:
        # A warm printed stripe can run right into a corner of a card back.
        # It can support paper along an inward ray, but must never move the
        # fitted edge or supply missing backing. Leave dark neutral fill out.
        ink = shadow & (brightest >= FILL_DARK) & (warmth >= 2 * BACKING_BLUE)
        material = field.copy()
        material[shadow & ~ink] = 255.0
    field[shadow] = 255.0
    return field, material


def _is_dark_border(border: np.ndarray) -> bool:
    """Whether a sampled border colour is black/dark neutral (like 1971 Topps), not coloured."""
    return float(border.max()) <= DARK_BORDER_MAX and float(border.max() - border.min()) <= DARK_BORDER_SPREAD


def _dark_border_fields(rgb: np.ndarray, border: np.ndarray,
                        dpi: float) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """For a card with a black border (such as 1971 Topps): the stock, mark and surround fields.

    The scanner's backing is light and cool/neutral, while the card is either dark ink or warm
    bare cardboard exposed where the black ink has chipped off. A chipped corner therefore counts
    as discoloured card stock rather than missing cardboard, while a physically rounded corner
    reveals the backing and counts as corner wear. ``None`` when no light backing shows.
    """
    frame = max(2, round(0.5 / 25.4 * dpi))
    outer = np.concatenate([rgb[:frame].reshape(-1, 3), rgb[-frame:].reshape(-1, 3),
                            rgb[:, :frame].reshape(-1, 3), rgb[:, -frame:].reshape(-1, 3)])
    surround = outer[(np.abs(outer - border).max(axis=1) > TOLERANCE) & (outer.min(axis=1) > 80)]
    if len(surround) < 50:
        return None
    backing = np.median(surround, axis=0)
    if np.abs(backing - border).max() < 2 * TOLERANCE:
        return None
    brightest = np.maximum(np.maximum(rgb[:, :, 0], rgb[:, :, 1]), rgb[:, :, 2])
    colour = brightest - np.minimum(np.minimum(rgb[:, :, 0], rgb[:, :, 1]), rgb[:, :, 2])
    light = np.clip((brightest - DARK_CARD[0]) / (DARK_CARD[1] - DARK_CARD[0]), 0.0, 1.0)
    warm_stock = 2.0 * BACKING_BLUE
    not_warm = np.clip((warm_stock - (rgb[:, :, 0] - rgb[:, :, 2])) / warm_stock, 0.0, 1.0)
    uncoloured = np.clip((2.0 * COLOUR_MIN - colour) / COLOUR_MIN, 0.0, 1.0)
    field = (2.0 * TOLERANCE * light * not_warm * uncoloured).astype(np.float32)
    mark_floor = max(float(border.max()) + TOLERANCE, 60.0)
    marked = np.where(brightest >= mark_floor, 2.0 * TOLERANCE, 0.0).astype(np.float32)
    return field, marked, field


def _colour_fields(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For a card whose border is not plain: the fields that ``_stock_fields`` and ``_difference`` give for one that is.

    How unlike card every pixel is (by how little colour it has, how light it is, and whether it is
    cool/neutral like scanner backing rather than warm chipped cardboard: up to ``TOLERANCE`` it is
    card), how unlike the border (a mark is card without colour), and the same field with only the
    backing and what lies beyond the scan as surround, which is what the marks are counted on.
    """
    brightest = np.maximum(np.maximum(rgb[:, :, 0], rgb[:, :, 1]), rgb[:, :, 2])
    colour = brightest - np.minimum(np.minimum(rgb[:, :, 0], rgb[:, :, 1]), rgb[:, :, 2])
    fill = brightest < FILL_DARK
    light = np.clip((brightest - DARK_CARD[0]) / (DARK_CARD[1] - DARK_CARD[0]), 0, 1)
    warm_stock = 2.0 * BACKING_BLUE
    not_warm = np.clip((warm_stock - (rgb[:, :, 0] - rgb[:, :, 2])) / warm_stock, 0, 1)
    uncoloured = np.clip(1 - colour / (2 * COLOUR_MIN), 0, 1)
    field = (2 * TOLERANCE * np.minimum(uncoloured, light * not_warm)).astype(np.float32)
    field[fill] = 255.0
    backing = (colour < COLOUR_MIN) & (rgb[:, :, 2] - rgb[:, :, 0] > BACKING_BLUE) & (brightest >= DARK_CARD[1])
    marked = np.where((colour < COLOUR_MIN) & (brightest >= DARK_CARD[1]) & ~backing, 2 * TOLERANCE, 0.0)
    return field, marked.astype(np.float32), np.where(backing | fill, 255.0, 0.0).astype(np.float32)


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
            # On saturated borders a scanner can tint the last row of backing.
            # Accept a narrow strip only when that row is neutral and the ink
            # just inside it is distinct. Keep the measured crossing unaltered.
            outside = axis[:, 0]
            ink = axis[:, min(depth - 1, round(0.5 / 25.4 * dpi), axis.shape[1] - 1)]
            neutral = ((np.ptp(outside, axis=1) <= TOLERANCE)
                       & (outside[:, 0] - outside[:, 2] <= 10) & (outside.max(axis=1) > 85))
            visible = neutral & (visible | ((position > 0) & (np.ptp(ink, axis=1) >= 2 * COLOUR_MIN)))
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
        if edge["line"] is None or end - start < 2:
            continue
        index = np.arange(len(edge["position"]))
        apart = round(CORNER_REACH_MM / 25.4 * dpi)
        index = index[apart:len(index) - apart]
        from_side = edge["line"][0] * index + edge["line"][1]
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


def _outline(image: Image.Image, dpi: float, side: str, centring: Centering | None, start: str) -> _Outline | None:
    """Locate the stock and measure the tips in the original scan's coordinates."""
    if min(image.size) < 100:
        return None
    rgb = np.asarray(image.convert("RGB")).astype(np.float32)
    border, plain = _border_colour(rgb)
    centring = centring or measure_aligned(image, start)
    # (two colours that are much alike pass for one plain border: the design says which it is;
    # a black border must not route through _colour_fields where dark pixels count as warp fill)
    coloured = False
    material = None
    border_kind = "colour"
    if _is_dark_border(border):
        border_kind = "dark"
        fields = _dark_border_fields(rgb, border, dpi)
        field, marked, stock = fields if fields is not None else (None, None, None)
    elif plain and not (centring and centring.framed):
        border_kind = "plain"
        marked = _difference(rgb, border, dpi)
        field, material = _stock_fields(rgb, border, dpi, marked, printed_back=side == "back")
        stock = field
    elif centring is None and side == "back":
        # Back without measurable centering: try stock warmth/contrast first, fall back to colour field
        marked = _difference(rgb, border, dpi)
        field, material = _stock_fields(rgb, border, dpi, marked, printed_back=True)
        stock = field
        if field is None:
            field, marked, stock = _colour_fields(rgb)
    else:
        field, marked, stock = _colour_fields(rgb)
        coloured = True
    if field is None:
        return None   # the card cannot be told from what lies behind it
    edges = _edges(field, dpi, rgb, coloured=coloured)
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
        revised = _edges(field, dpi, rgb, coloured=True, fringe=True)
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
    return _Outline(centring, edges, points, reasons, wear, marked, stock, material, recovered, border_kind)


def _measure_face(image: Image.Image, dpi: float, side: str, centring: Centering | None,
                  start: str) -> tuple[_Outline | None, boundary.Alignment | None, float | None]:
    """Use the same scale-preserving deskew for inspection and condition measurements."""
    tilt, plan = boundary.measurement_plan(image, bool(start))
    if plan:
        # Old centering measurements were made in the source grid. Refit the print
        # on the level view before comparing it to the physical edges.
        return _outline(plan.apply(image), dpi, side, None, start), plan, tilt
    return _outline(image, dpi, side, centring, start), None, tilt


def _look(image: Image.Image, dpi: float, side: str, centring: Centering | None, cut_off: bool = False,
          *, start: str | None = None) -> Look | None:
    """Assess one side, excluding the edge that entered the scanner first if capture flagged it."""
    if start is None:
        start = scan_start(image) if cut_off and min(image.size) >= 100 else ""
    outline, _, _ = _measure_face(image, dpi, side, centring, start)
    if not outline or not outline.wear:
        return None
    corner_marks, edge_marks = _border_marks(outline, start, side, dpi)
    return Look(outline.centring, start, outline.wear, corner_marks, edge_marks)


def _border_marks(outline: _Outline, start: str, side: str, dpi: float,
                  samples: MarkSamples | None = None) -> tuple[dict, dict]:
    centring = outline.centring
    if side == "front" and centring is not None:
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


def inspect_boundary(image: Image.Image, dpi: float, side: str, cut_off: bool = False) -> dict:
    """Read-only evidence for this face alone, even when no corner can be measured."""
    return measure_boundary(image, dpi, side, cut_off)[0]


def measure_boundary(image: Image.Image, dpi: float, side: str, cut_off: bool,
                     samples: MarkSamples | None = None
                     ) -> tuple[dict, _Outline | None, boundary.Alignment | None, Look | None]:
    """Return the view and its underlying measurements together so diagnostic overlays never refit the edges."""
    candidates = scan_start_candidates(image) if cut_off and min(image.size) >= 100 else ()
    start = candidates[0] if candidates else ""
    outline, plan, tilt = _measure_face(image, dpi, side, None, start)
    size = plan.size if plan else image.size
    edges = {edge: _edge_paths(outline, edge, size, dpi) if outline and edge != start else []
             for edge in ("top", "right", "bottom", "left")}
    supported = {s: _supported(e, dpi) for s, e in outline.edges.items() if s != start} if outline else {}
    edge_support = {s: round(100 * float(mask.mean())) for s, mask in supported.items()}
    look = None
    corner_marks, edge_marks = {}, {}
    if outline and outline.wear:
        corner_marks, edge_marks = _border_marks(outline, start, side, dpi, samples)
        look = Look(outline.centring, start, outline.wear, corner_marks, edge_marks)
    frame = None
    if (outline and side == "front" and outline.centring and not outline.centring.made_up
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
    return view, outline, plan, look


def _together(looks: list[Look]) -> Look:
    """What several scans of one side of a card show together: every corner and edge as the mean of
    the scans that showed it, and the borders likewise (see ``centering.combined``)."""
    def mean(measures: list[dict[str, float]]) -> dict[str, float]:
        return {name: float(np.mean([measure[name] for measure in measures if name in measure]))
                for name in dict.fromkeys(name for measure in measures for name in measure)}
    if len(looks) == 1:
        return looks[0]
    starts = {look.start for look in looks}
    centrings = [look.centring for look in looks if look.centring is not None]
    return Look(combined(centrings), starts.pop() if len(starts) == 1 else "",
                mean([look.wear for look in looks]), mean([look.corner_marks for look in looks]),
                mean([look.edge_marks for look in looks]))


def measurement_caps(side: str, look: Look) -> dict[tuple[str, str], int]:
    """Caps by measurement and location, shared by grading and the read-only inspector."""
    caps = {}
    # One corner may be a step worse than the rest: PSA's standards speak of "one or two corners",
    # and one corner of a scan reads a little high by itself (the one in the scanner's shadow)
    grades = sorted((_allowed(value, CORNER_LIMITS), value, name) for name, value in look.wear.items())
    for place, (grade, _, name) in enumerate(grades):
        if place == 0 and len(grades) > 1:
            grade = min(grade + 1, grades[1][0])
        caps["wear", name] = grade
    for name, value in look.corner_marks.items():
        caps["marks", name] = _allowed(value, CORNER_MARK_LIMITS)
    for name, value in look.edge_marks.items():
        caps["edge", name] = _allowed(value, EDGE_MARK_LIMITS)
    if side == "back" and look.centring is not None:
        caps["centering", ""] = _allowed(look.centring.worst, BACK_CENTRING_LIMITS)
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


def assess_scans(scans: list[tuple], dpi: float = 300.0, *,
                 feed_edges: list[tuple[str, str]] | None = None) -> Condition:
    """What several scans of one card say of its condition together (see ``assess``, which is this for one scan).

    Each scan is its front, its back if it has one, whether it may not show the edge that went
    into the scanner first, the centring of its front when that has been measured and, when it
    is not ``dpi``, its resolution. A card that went in the other way round the second time shows
    the corners that its first scan did not: a corner counts as it is seen, in whichever scan
    that is. The images of a side have to be the same way up. For a sensitivity check,
    feed_edges fixes the excluded front and back edges of each scan, in the same order.

    The grade is the lowest that anything measured allows, and 10 when nothing was found: but
    only of a card whose front was looked at. A 10 takes all four corners of the front, seen at
    ``FINE_DPI`` or more; with fewer, or coarser, it is a 9 at most. With no corner of the front
    measured there is no grade (see ``MAX_GRADE_FRONT_UNSEEN``), unless something that was
    measured limits the card to an 8 or lower: such a limit stands, whatever was not seen.
    """
    looked: dict[str, Look | None] = {}
    resolutions = [scan[4] if len(scan) > 4 and scan[4] else dpi for scan in scans]
    for side, place in (("front", 0), ("back", 1)):
        images = [(scan[place], scan[2], scan[3] if place == 0 else None, resolutions[i],
                   feed_edges[i][place] if feed_edges is not None else None)
                  for i, scan in enumerate(scans) if scan[place] is not None]
        if images:
            looks = []
            base_resolution = images[0][3]
            for image, cut_off, centring, resolution, edge in images:
                look = _look(image, resolution, side, centring, cut_off, start=edge)
                if look is not None:   # (the borders of every scan in the pixels of the first)
                    scaled_centring = (look.centring if look.centring is None or resolution == base_resolution
                                       else look.centring.scaled(base_resolution / resolution))
                    looks.append(look if scaled_centring is look.centring else Look(
                        scaled_centring, look.start, look.wear, look.corner_marks, look.edge_marks))
            looked[side] = _together(looks) if looks else None
    return assess_looks(looked, resolutions, any(scan[2] for scan in scans))


def assess_looks(looked: dict[str, Look | None], resolutions: list[float], cut_off: bool) -> Condition:
    """Apply the same condition rules to combined measurements and isolated inspection trials."""
    seen = {side: look for side, look in looked.items() if look is not None}
    limits = [limit for side, look in seen.items() for limit in _limits(side, look)]
    back_count = len(seen["back"].wear) if "back" in seen else (0 if "back" in looked else None)
    if not seen:
        return Condition(None, ("the card's outline could not be told from what lies around it",), None, None,
                         back_corners_seen=back_count)

    def worst(measures: list[dict[str, float]]) -> float | None:
        return max((value for measure in measures for value in measure.values()), default=None)

    limits.sort(key=lambda limit: limit[0])
    corners_seen = len(seen["front"].wear) if "front" in seen else 0
    notes = [why for _, why in limits[:4]] + ([f"and {len(limits) - 4} more"] if len(limits) > 4 else [])
    notes += [NOTE_FRONT_UNSEEN if side == "front" else f"the {side} could not be looked at"
              for side, look in looked.items() if look is None]
    grade: int | None
    if not corners_seen or seen["front"].centring is None:
        # With no measurable picture border, corner shape can still rule out
        # high grades. Missing border evidence cannot support a high estimate.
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
    if cut_off and any(len(look.wear) < len(CORNERS) for look in seen.values()):
        # (the scans began at their edge)
        grade = None if grade is None else min(grade, 9)
        notes.append(NOTE_CUT_OFF)
    else:
        if 0 < corners_seen < len(CORNERS):   # (the image ends at the card's edge there: see ``_look``)
            grade = None if grade is None else min(grade, 9)
            notes.append(f"only {corners_seen} of the front's {len(CORNERS)} corners were seen")
        if len(resolutions) > 1:
            notes.append(f"seen in {len(resolutions)} scans")
    observed = tuple(f"{side} {site} {kind}" for side, look in seen.items()
                     for kind, readings in (("corner", look.wear), ("border", look.edge_marks))
                     for site in sorted(readings))
    return Condition(grade, tuple(notes), worst([look.wear for look in seen.values()]),
                     worst([look.corner_marks | {"edge " + name: value for name, value in look.edge_marks.items()}
                            for look in seen.values()]), corners_seen, back_count, observed)
