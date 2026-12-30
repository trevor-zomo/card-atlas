"""Measure how well the picture of a card is centred between its borders.

The image has to show one card, cropped to its edges (as ``card-grading-split-scan`` saves
them). The card needs a plain border of one colour around its picture, the two-colour border
of 1975 Topps with a white line around the picture (see ``measure_framed``), or the black
border of 1971 Topps with a white line around the picture (see ``measure_dark_framed``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from math import isclose

import numpy as np
from PIL import Image

from card_grading import boundary, rgb, scans, surround

# The border colour is not taken from the outermost part of the image: it holds the cut edge and
# the shadow of the card
EDGE_SKIP_FRACTION = 0.02
# The border colour is taken from a ring this wide, just inside that part
BORDER_SAMPLE_FRACTION = 0.02
# A scan may show this share of the card's width or height of shadow and backing before the card starts
MAX_SURROUND_FRACTION = 0.06
# A border is not looked for beyond this share of the card's width or height
MAX_BORDER_FRACTION = 0.25
# Both frame readers search this far into the scan for a printed rule.
FRAME_SEARCH_FRACTION = 0.30
# How different from the border colour (0-255) a pixel must be to count as part of the picture
COLOR_TOLERANCE = 28
# A line of pixels belongs to the picture when this share of it differs from the border colour
PICTURE_FRACTION = 0.5
# Minimum width for colour alone to establish a border. A narrow white strip
# needs a separately detected paper edge and at least MIN_BORDER_LINES.
MIN_BORDER_FRACTION = 0.012
MIN_BORDER_LINES = 3
# If more than this share of the sampled ring differs from its own colour, the card has no plain border
MAX_BORDER_NOISE = 0.25

# The front of 1975 Topps and its Mini: a border of two colours and a white line around the picture.
# The border is measured from the card's edge to that line. White is this light in every channel,
# with its channels this close together, and no bluer than this (the line is bare card, which has
# yellowed on some cards, and the scanner's backing is as light but blue); a line of pixels is the
# white line, or the card's edge, when this share of it is white, or card (coloured or dark: not
# the scanner's light backing)
WHITE_MIN, WHITE_SPREAD, WHITE_BLUE = 195, 40, 4
WHITE_LINE_FRACTION = 0.6
CARD_COLOUR, CARD_DARK, FILL_DARK = 40, 150, 25
# The proportions of that design, from 152 fronts of the Mini scanned at 600 dpi (88 of them one way
# round, 32 the other, so that each pair of borders was seen whole): the two side borders are
# together 6.94 mm and the top and bottom 19.3 mm, which is this ratio; and the top, which holds
# the team's name, is this share of top and bottom (0.64 to 0.68 for half of the cards)
FRAMED_SIDES_TO_ENDS = 0.36
FRAMED_TOP_SHARE = 0.66
# borders that are further than this from those proportions are not of that design
FRAMED_RATIO_FIT = (0.75, 1.2)
FRAMED_TOP_FIT = 0.13

# The front of 1971 Topps: a black border with a white line around the picture, and a taller top
# border holding the team, player and position (sometimes in white letters, so the white line across
# the ends is checked over a wider band at a stricter share than the sides). Measured from 35 bare
# fronts at 300 dpi: sides/ends is 0.24 and the top is 0.86 of top and bottom.
DARK_BORDER_MAX = 90
DARK_FILL_MAX = 3
DARK_BACKING_MIN = 100
DARK_WHITE_BLUE = 8
DARK_SIDE_WHITE_FRACTION = 0.75
DARK_END_WHITE_FRACTION = 0.85
DARK_FRAMED_SIDES_TO_ENDS = 0.24
DARK_FRAMED_TOP_SHARE = 0.86


@dataclass(frozen=True)
class VisibleBorders:
    """One exposure only. Each pair is the visible width and the picture line from that side.

    Both readings are in the same prepared raster, before adjusting for the
    design. Their difference locates the outside edge of the visible strip.
    """

    left: tuple[int, int]
    right: tuple[int, int]
    top: tuple[int, int]
    bottom: tuple[int, int]

    def clockwise(self) -> VisibleBorders:
        return VisibleBorders(self.bottom, self.top, self.left, self.right)

    def guides(self, size: tuple[int, int], plan: boundary.Alignment | None) -> dict:
        """Place the visible strips back on the original image, excluding backing and deskew guards."""
        width, height = plan.size if plan else size
        left, right, top, bottom = (line - span for span, line in (self.left, self.right, self.top, self.bottom))
        if plan:
            a, b, _, c, d, _ = plan.matrix
            x, y = plan.source_point(left, top)
            matrix = [a, c, b, d, x, y]
        else:
            matrix = [1, 0, 0, 1, left, top]
        result = {"left": self.left[0], "right": self.right[0], "top": self.top[0], "bottom": self.bottom[0]}
        if plan or left or top or right or bottom:
            result["alignment"] = {"width": width - left - right, "height": height - top - bottom,
                                   "matrix": matrix}
        return result


@dataclass(frozen=True)
class Centering:
    """The widths, in pixels, of the four borders of a card.

    The widths always name edges in the image. On a well-centred card ``top_share`` is the
    expected fraction of top and bottom at the top, and ``left_share`` likewise for the left.
    A printed header offsets just one of these axes, depending on the way the card lies.
    ``made_up`` names the side whose border the scan did not show whole (the scan begins there):
    its width is what the design leaves for it beside the other three.
    ``cropped`` marks a visible plain strip cut short at the feed edge. Its
    width is useful for inspection but cannot replace a complete observation.
    ``cropped_min`` retains a wider clipped strip seen on that same plain edge
    in another aligned pass so the ratios obey the stronger proven lower bound
    without replacing the first observed width.
    """

    left: float
    right: float
    top: float
    bottom: float
    top_share: float = 0.5
    made_up: str = ""
    left_share: float = 0.5
    # Retain the raw widths for inspecting wear. Conflicting landmarks cannot supply a ratio.
    landmark_conflict: bool = False
    cropped: str = ""
    cropped_min: float = 0.0
    # Never transfer this exposure's pixel coordinates to a scaled or combined estimate.
    visible: VisibleBorders | None = field(default=None, compare=False, repr=False)
    # Tied feed-edge candidates on an exposure so linked scans never average an uncertain edge into a complete one.
    tied_edges: frozenset[str] = field(default=frozenset(), compare=False, repr=False)

    # Alternative back header directions from tied feeds, in the aligned
    # image axes. They can contradict a different design without locating
    # any additional paper edge.
    header_options: frozenset[tuple[float, float]] = field(default_factory=frozenset, compare=False, repr=False)
    # Clearly dark neutral stock (True) vs light/coloured stock (False); None
    # when unmeasured or mid-tone so a dark-border plain fallback cannot merge
    # with a light plain border across linked passes.
    dark_border: bool | None = field(default=None, compare=False, repr=False)

    @property
    def border_model(self) -> tuple[float, float]:
        return round(self.top_share, 9), round(self.left_share, 9)

    @property
    def border_families(self) -> set[tuple[float, float]]:
        """Axis and size of a printed header, independent of which end it occupies."""
        return {(min(top, round(1 - top, 9)), min(left, round(1 - left, 9)))
                for top, left in self.header_options or {self.border_model}}

    def scaled(self, factor: float) -> Centering:
        """Keep fractional pixels so the choice of reference dpi cannot change the ratio."""
        return replace(self, left=self.left * factor, right=self.right * factor,
                       top=self.top * factor, bottom=self.bottom * factor,
                       cropped_min=self.cropped_min * factor, visible=None)

    @staticmethod
    def _shares(first: float, second: float) -> tuple[float, float]:
        total = first + second
        return (50.0, 50.0) if total == 0 else (100 * first / total, 100 * second / total)

    @staticmethod
    def _adjusted(first: float, second: float, share: float, side: float) -> tuple[float, float]:
        """Measure displacement from the design's intended position in units of a side border."""
        if share == 0.5:
            return first, second
        # Always measure from the shorter end. Use the calibrated percentages
        # (100 - 66 or 100 - 86) so flipping a frame cannot move a half-percent
        # tie across a grade boundary through floating-point cancellation.
        header_pct = 100 * max(share, 1 - share)
        shorter = (100 - header_pct) / 100 * (first + second)
        shift = shorter - second if share > 0.5 else first - shorter
        return max(0.0, side + shift), max(0.0, side - shift)

    def _cropped_axis(self, first: float, second: float, first_side: str, second_side: str) -> tuple[float, float]:
        """Apply a wider clipped strip on a plain axis only when it proves a larger departure from centre."""
        if self.framed or self.cropped_min <= 0 or self.cropped not in (first_side, second_side):
            return first, second
        bound = self.cropped_min
        if self.cropped == first_side:
            if bound > first and bound > second and bound * first >= second * second:
                return bound, second
        elif bound > second and bound > first and bound * second >= first * first:
            return first, bound
        return first, second

    def _sides(self) -> tuple[float, float]:
        left, right = self._cropped_axis(self.left, self.right, "left", "right")
        return self._adjusted(left, right, self.left_share, (self.top + self.bottom) / 2)

    def _ends(self) -> tuple[float, float]:
        top, bottom = self._cropped_axis(self.top, self.bottom, "top", "bottom")
        return self._adjusted(top, bottom, self.top_share, (self.left + self.right) / 2)

    @property
    def framed(self) -> bool:
        """Whether the borders were measured to a line around the picture, on a design with more at one end
        (see ``measure_framed``), and not as a plain border of one colour."""
        return self.top_share != 0.5 or self.left_share != 0.5

    @property
    def left_right(self) -> str:
        """The left and right borders as shares of their sum, for example ``'45/55'``."""
        return "{:.0f}/{:.0f}".format(*self._shares(*self._sides()))

    @property
    def top_bottom(self) -> str:
        return "{:.0f}/{:.0f}".format(*self._shares(*self._ends()))

    @property
    def worst(self) -> float:
        """The larger share of the more off-centre direction: 50 is perfectly centred, 100 has no border on one side."""
        return max(*self._shares(*self._sides()), *self._shares(*self._ends()))


def _border_darkness(colour: np.ndarray) -> bool | None:
    """Classify clearly dark neutral borders vs clearly light/coloured ones; abstain in between."""
    if colour.max() < DARK_BORDER_MAX and np.ptp(colour) < CARD_COLOUR:
        return True
    if colour.max() >= CARD_DARK:
        return False
    return None


def compatible_darkness(centrings: list[Centering]) -> bool:
    """Whether all passes agree on dark neutral vs light/coloured border stock when classified."""
    return len({c.dark_border for c in centrings if c.dark_border is not None}) <= 1


def same_border_model(first: Centering, other: Centering) -> bool:
    """Two aligned passes can combine only when they agree on the border design and header axis."""
    if first.dark_border is not None and other.dark_border is not None and first.dark_border != other.dark_border:
        return False
    return (isclose(first.top_share, other.top_share, rel_tol=0.0, abs_tol=1e-9)
            and isclose(first.left_share, other.left_share, rel_tol=0.0, abs_tol=1e-9))


def _side_bound(centring: Centering, side: str) -> float:
    """Proven lower bound on a plain border width carried by one observation."""
    observed = getattr(centring, side)
    if not centring.framed and centring.cropped == side and centring.cropped_min > observed:
        return float(centring.cropped_min)
    return float(observed)


def _worst_pair(pairs: list[tuple[float, float]]) -> tuple[float, float]:
    """Select the strictest observed plain border pair on a tied axis, order-invariantly."""
    return max(pairs, key=lambda pair: (
        round(max(Centering._shares(*pair)), 9),
        max(pair),
        pair,
    ))


def combined(centrings: list[Centering], *, support: list[set[str]] | None = None,
             for_assessment: bool = False) -> Centering | None:
    """The borders of a card from several scans of it, the same way up and at one resolution (see ``Centering.scaled``).

    Require all passes to agree on the border design and header orientation
    before combining widths. Average only complete observations of each edge,
    preferring those with recorded backing at both ends. Retain an incomplete
    width for inspection only when no scan supplies that edge, keeping its
    uncertainty attached and retaining any wider aligned clipped strip as a
    lower bound on the missing plain width. Inspection follows the first scan.
    Assessment retains the strictest visible split when every pass is clipped
    on the same side. Neither can establish the missing physical width.
    """
    if not centrings:
        return None
    if support and len(support) != len(centrings):
        raise ValueError("support must match centrings")
    if not compatible_darkness(centrings) or any(c.framed and c.cropped for c in centrings):
        return None
    if not set.intersection(*(c.border_families for c in centrings)):
        return None
    any_conflict = any(c.landmark_conflict for c in centrings)
    dark = next((c.dark_border for c in centrings if c.dark_border is not None), None)
    first = centrings[0]
    if any(c.header_options for c in centrings):
        # A tied back whose border model is uncertain must not invalidate or
        # dilute unambiguous passes whose established model agrees.
        firm = [(c, sites) for c, sites in zip(centrings, support or [None] * len(centrings), strict=True)
                if not c.header_options]
        if firm:
            if any(not same_border_model(firm[0][0], c) for c, _ in firm):
                return None
            centrings = [c for c, _ in firm]
            support = [sites for _, sites in firm] if support else None
            first = centrings[0]
        elif any(not same_border_model(first, c) for c in centrings):
            return None
    elif any(not same_border_model(first, c) for c in centrings):
        # A hypothetical tied-edge reconstruction on a back must not invalidate
        # an unambiguous pass whose complete borders establish the true model.
        firm = [(c, sites) for c, sites in zip(centrings, support or [None] * len(centrings), strict=True)
                if not (c.tied_edges and c.made_up)]
        if not firm or any(not same_border_model(firm[0][0], c) for c, _ in firm):
            return None
        centrings = [c for c, _ in firm]
        support = [sites for _, sites in firm] if support else None
        first = centrings[0]
    borders, made_up, cropped, cropped_min = {}, "", "", 0.0
    tied_remaining: set[str] = set()
    clipped_by_side: dict[str, list[Centering]] = {}
    for side in ("left", "right", "top", "bottom"):
        seen = [getattr(c, side) for c in centrings
                if side not in (c.made_up, c.cropped) and side not in c.tied_edges]
        if support:
            seen = [getattr(c, side) for c, sites in zip(centrings, support, strict=True)
                    if side not in (c.made_up, c.cropped) and side not in c.tied_edges and side in sites] or seen
        if seen:
            borders[side] = float(np.mean(sorted(seen)))
        elif clipped := [c for c in centrings if c.cropped == side or (not c.framed and side in c.tied_edges)]:
            clipped_by_side[side] = clipped
            borders[side] = getattr(clipped[0], side)
            if any(side in c.tied_edges for c in clipped):
                tied_remaining.add(side)
        else:
            if any(side in c.tied_edges for c in centrings):
                tied_remaining.add(side)
            if any(c.made_up == side for c in centrings):
                made_up = side
            borders[side] = float(np.mean(sorted(getattr(c, side) for c in centrings)))
    if len(clipped_by_side) == 1 and not tied_remaining:
        side, clipped = next(iter(clipped_by_side.items()))
        cropped = side
        if for_assessment and not first.framed:
            # The narrowest observed strip and widest established minimum
            # bound the possible observed splits. _cropped_axis compares both
            # without relying on the order of the exposures.
            borders[side] = min(getattr(c, side) for c in clipped)
        observed = borders[side]
        bound = max(_side_bound(c, side) for c in clipped)
        cropped_min = float(bound) if bound > observed and not first.framed else 0.0
    elif clipped_by_side and not first.framed:
        if len(clipped_by_side) == 1:
            cropped = next(iter(clipped_by_side))
        # Tied plain passes can leave multiple edges unresolved; enforce proven
        # lower bounds without guessing a single cropped side or depending on pass order.
        for first_side, second_side in (("left", "right"), ("top", "bottom")):
            first_clipped = first_side in clipped_by_side
            second_clipped = second_side in clipped_by_side
            if first_clipped and second_clipped:
                pairs = []
                for c in centrings:
                    a, b = float(getattr(c, first_side)), float(getattr(c, second_side))
                    pairs.append((a, b))
                    a_bound, b_bound = _side_bound(c, first_side), _side_bound(c, second_side)
                    if a_bound > a:
                        pairs.append((a_bound, b))
                    if b_bound > b:
                        pairs.append((a, b_bound))
                borders[first_side], borders[second_side] = _worst_pair(pairs)
            elif first_clipped or second_clipped:
                side = first_side if first_clipped else second_side
                opposite = float(borders[second_side if first_clipped else first_side])
                clipped = clipped_by_side[side]
                low = float(min(getattr(c, side) for c in clipped))
                high = float(max(_side_bound(c, side) for c in clipped))
                borders[side] = high if (high > opposite and high * low >= opposite * opposite) else low
    return replace(first, **borders, made_up=made_up, cropped=cropped, cropped_min=cropped_min,
                   tied_edges=frozenset(tied_remaining),
                   header_options=frozenset().union(*(c.header_options for c in centrings)),
                   dark_border=dark,
                   landmark_conflict=any_conflict, visible=None)


def _plain_border(profile: np.ndarray, inset: float | None = None) -> tuple[int, int] | None:
    """The width and first picture position in a profile of 'share of pixels that differ from the border colour'.

    The profile starts at the edge of the image. A scan shows shadow and backing around a card,
    and a thin strip of that may have the colour of the border, so the border is the first stretch
    of border colour that is wide enough to be one. It ends where the picture starts.
    """
    narrowest = max(MIN_BORDER_LINES, round(len(profile) * MIN_BORDER_FRACTION))
    limit = int(len(profile) * (MAX_SURROUND_FRACTION + MAX_BORDER_FRACTION))
    start = 0
    for position in range(limit):
        if profile[position] >= PICTURE_FRACTION:
            if position - start >= narrowest:
                return position - start, position
            if inset is not None:
                # Within the edge fit's pixel tolerance, require both a clean strip of
                # stock and a sustained change into the artwork. Use the observed width.
                tolerance = max(1, round(len(profile) * .002))
                if (position - start >= max(MIN_BORDER_LINES, narrowest - tolerance)
                        and abs(start - inset) <= tolerance and profile[start:position].mean() <= MAX_BORDER_NOISE
                        and (profile[position:position + MIN_BORDER_LINES] >= PICTURE_FRACTION).all()):
                    return position - start, position
            if position > len(profile) * MAX_SURROUND_FRACTION:
                return None   # the picture started before a border was seen
            start = position + 1
    return None


def scan_start(image: Image.Image) -> str:
    """The side excluded by the grader. Preserve the existing order when evidence ties."""
    return scan_start_candidates(image)[0]


def scan_start_candidates(image: Image.Image) -> tuple[str, ...]:
    """Edges equally consistent with the scan starting there, in the grader's tie-break order.

    For a card whose scan may not show the edge that went into the scanner first (see
    ``capture.NOTE_CUT_OFF``). Where the card went in crooked, the crop reaches past the scan there
    and is black; otherwise it is the side along which the least of the scanner's backing shows.
    """
    if edge := scans.feed_edge(image):
        return (edge,)

    def tied(scores: dict[str, float], first: str) -> tuple[str, ...]:
        return (first, *(s for s in scores if s != first and scores[s] == scores[first]))

    frame = boundary.scan_frame(image)
    if frame:
        image = frame.apply(image)
    pixels = rgb.pixels(image)
    height, width = pixels.shape[:2]
    # Check the outermost pixel row/column for pure-black warp fill first so tightly cropped black
    # borders (max ~4..20) do not override a real (0, 0, 0) warp-fill edge.
    outer = {"left": pixels[height // 5:4 * height // 5, :1], "right": pixels[height // 5:4 * height // 5, -1:],
             "top": pixels[:1, width // 5:4 * width // 5], "bottom": pixels[-1:, width // 5:4 * width // 5]}
    pure_fill = {side: float((strip.max(axis=2) <= DARK_FILL_MAX).mean()) for side, strip in outer.items()}
    if max(pure_fill.values()) >= 0.1:
        return tied(pure_fill, max(pure_fill, key=pure_fill.get))
    fill = {side: float((strip.max(axis=2) < FILL_DARK).mean()) for side, strip in outer.items()}
    if max(fill.values()) >= 0.1 and min(fill.values()) < 0.1:
        return tied(fill, max(fill, key=fill.get))
    strips = {"left": pixels[height // 5:4 * height // 5, :4], "right": pixels[height // 5:4 * height // 5, -4:],
              "top": pixels[:4, width // 5:4 * width // 5], "bottom": pixels[-4:, width // 5:4 * width // 5]}
    backing = {side: float(((strip.max(axis=2) - strip.min(axis=2) < CARD_COLOUR)
                            & (strip.min(axis=2) >= CARD_DARK)).mean()) for side, strip in strips.items()}
    # White card stock and the backing can both pass the light, neutral test.
    # Break that tie only if three edges show the scanner's blue cast and one
    # is clearly different. A colour cast shared by all sides says nothing.
    if min(backing.values()) > 0.85:
        blue = {side: float((np.subtract(strip[:, :, 2], strip[:, :, 0], dtype=np.int16) > WHITE_BLUE).mean())
                for side, strip in outer.items()}
        first, second, *_ = sorted(blue, key=blue.get)
        if blue[first] < 0.15 and blue[second] > 0.5:
            return (first,)
    return tied(backing, min(backing, key=backing.get))


class BorderAnalysis:
    """Per-face RGB pixels and the border sample shared with condition assessment."""

    def __init__(self, pixels: np.ndarray):
        self.pixels = pixels
        self._surround_by_start: dict[str, bool] = {}

    def surround_for(self, start: str) -> bool | None:
        """Whether plain-border measurement for this feed-edge hypothesis found a surround-as-border."""
        return self._surround_by_start.get(start)

    @cached_property
    def brightest(self) -> np.ndarray:
        return rgb.maximum(self.pixels)

    @cached_property
    def darkest(self) -> np.ndarray:
        return rgb.minimum(self.pixels)

    @cached_property
    def spread(self) -> np.ndarray:
        return self.brightest - self.darkest

    @cached_property
    def blue(self) -> np.ndarray:
        """Signed blue minus red. Warm stock is negative, cool scanner backing positive."""
        return np.subtract(self.pixels[:, :, 2], self.pixels[:, :, 0], dtype=np.int16)

    def white(self, blue_limit: int) -> np.ndarray:
        return (self.darkest >= WHITE_MIN) & (self.spread <= WHITE_SPREAD) & (self.blue <= blue_limit)

    @cached_property
    def sample(self) -> tuple[np.ndarray, bool]:
        """Median of a ring just inside the stock and whether it is a plain border."""
        height, width = self.pixels.shape[:2]
        x, y = max(1, round(width * EDGE_SKIP_FRACTION)), max(1, round(height * EDGE_SKIP_FRACTION))
        dx, dy = max(1, round(width * BORDER_SAMPLE_FRACTION)), max(1, round(height * BORDER_SAMPLE_FRACTION))
        inner = self.pixels[y:height - y, x:width - x]
        ring = np.concatenate([inner[:dy].reshape(-1, 3), inner[-dy:].reshape(-1, 3),
                               inner[:, :dx].reshape(-1, 3), inner[:, -dx:].reshape(-1, 3)])
        colour = np.median(ring, axis=0).astype(np.float32)
        noise = rgb.maximum(np.abs(ring - colour)) > COLOR_TOLERANCE
        return colour, bool(noise.mean() <= MAX_BORDER_NOISE)

    @cached_property
    def _white_sides(self) -> set[str]:
        """A narrow white margin may put both scanner shadow and artwork in the fixed ring."""
        colour, _ = self.sample
        if colour.min() < WHITE_MIN or np.ptp(colour) > WHITE_SPREAD or colour[2] - colour[0] > WHITE_BLUE:
            return set()
        width = max(MIN_BORDER_LINES, round(min(self.pixels.shape[:2]) * MIN_BORDER_FRACTION))
        sides = set()
        for side, (outside, inside) in boundary.paper_bands(self.pixels, width).items():
            backdrop = rgb.maximum(np.abs(outside - colour)) > COLOR_TOLERANCE
            paper = (rgb.maximum(np.abs(inside - colour)) <= COLOR_TOLERANCE).all(axis=1)
            if (backdrop & paper).mean() >= 1 - MAX_BORDER_NOISE:
                sides.add(side)
        return sides

    def border(self, start: str) -> tuple[np.ndarray, bool]:
        """Require the same stock immediately inside every edge except an excluded feed edge."""
        colour, plain = self.sample
        if not plain:
            plain = all(side == start or side in self._white_sides for side in ("left", "right", "top", "bottom"))
        return colour, plain

    def measure(self, start: str) -> Centering | None:
        """Try the black frame first so frayed black edges cannot mimic a two-colour frame."""
        self._surround_by_start.pop(start, None)
        height, width = self.pixels.shape[:2]
        if min(height, width) < 50:
            return None
        if borders := _measure_frame(self, start, _dark_framed, _framed):
            return self.check_landmarks(borders)
        colour, plain = self.border(start)
        return _measure_plain(self, colour, start) if plain else None

    def check_landmarks(self, borders: Centering | None) -> Centering | None:
        """Hold a disputed print even if another border model produced a ratio."""
        if borders is None:
            return None
        colour, _ = self.sample
        if np.ptp(colour) >= CARD_COLOUR:
            return borders
        from card_grading import print_frame

        if ((colour.max() < DARK_BORDER_MAX and print_frame.black_landmark_conflict(self.pixels, borders))
                or (not borders.framed and print_frame.stock_landmark_conflict(self.pixels, borders, colour))):
            return replace(borders, landmark_conflict=True)
        return borders


def portrait_edge(edge: str) -> str:
    """Map a sideways scan's feed edge through the frame readers' counterclockwise quarter turn."""
    return {"left": "bottom", "right": "top", "top": "left", "bottom": "right", "": ""}[edge]


def _measure_frame(face: BorderAnalysis, start: str,
                   *readers: Callable[[BorderAnalysis, str], Centering | None]) -> Centering | None:
    """Apply the same frame tests in the design's axes, then report widths in the image's axes."""
    sideways = face.pixels.shape[1] > face.pixels.shape[0]
    feed = start
    if sideways:
        # A counterclockwise quarter turn is a view of the original samples. Both
        # detectors already recognise either end as the header from the print.
        face = BorderAnalysis(np.rot90(face.pixels))
        feed = portrait_edge(start)
    for read in readers:
        if borders := read(face, feed):
            if not sideways:
                return borders
            return Centering(borders.bottom, borders.top, borders.left, borders.right,
                             left_share=1 - borders.top_share, made_up=start if borders.made_up else "",
                             visible=borders.visible.clockwise() if borders.visible else None,
                             dark_border=borders.dark_border)
    return None


def _profiles(down: slice, across: slice, *masks: np.ndarray) -> Iterator[tuple[str, tuple[np.ndarray, ...]]]:
    """Read opposite borders from the same profile, starting at the outside of each edge."""
    columns = tuple(mask[down].mean(axis=0) for mask in masks)
    yield "left", columns
    yield "right", tuple(column[::-1] for column in columns)
    rows = tuple(mask[:, across].mean(axis=1) for mask in masks)
    yield "top", rows
    yield "bottom", tuple(row[::-1] for row in rows)


def measure_framed(image: Image.Image, start: str = "") -> Centering | None:
    """Measure the borders of a front of 1975 Topps: from the card's edge to the white line around its picture.

    ``start`` is the side at which the scan began, when it may not show that edge of the card
    (see ``scan_start``): its border is what the design leaves for it beside the other three.
    Returns ``None`` when there is no such line, or the borders do not have the proportions of
    that design. The header may be at any of the four edges.
    """
    if min(image.size) < 50:
        return None
    face = BorderAnalysis(rgb.pixels(image))
    borders = face.check_landmarks(_measure_frame(face, start, _framed))
    return None if borders and borders.landmark_conflict else borders


def _backing_mask(strip: np.ndarray) -> np.ndarray:
    """Light, neutral-to-cool scanner backing, excluding bare or printed white/cream card ink."""
    low, high = strip.min(axis=2), strip.max(axis=2)
    spread = high - low
    blue = np.subtract(strip[:, :, 2], strip[:, :, 0], dtype=np.int16)
    white = (high >= WHITE_MIN) & (spread <= WHITE_SPREAD) & (blue <= WHITE_BLUE)
    return (low >= DARK_BACKING_MIN) & (low < 250) & (spread < CARD_COLOUR) & ~white


def _continued_bed(lines: np.ndarray, band: np.ndarray) -> np.ndarray | None:
    """A pale neutral can also be lettering. Check the margins beyond the header."""
    width = lines.shape[1]
    mid = band[:, 3 * width // 10:7 * width // 10]
    if not mid.size:
        return None
    colour = np.median(mid.reshape(-1, 3), axis=0)
    if not surround._scanner_backing_colour(colour):
        return None
    # Require the same tone along the two perpendicular outside margins.
    # A white header or a narrow light strip alone cannot establish a bed.
    sides = lines[lines.shape[0] // 4:3 * lines.shape[0] // 4]
    for edge in (sides[:, :3], sides[:, -3:]):
        if not edge.size or (np.abs(edge - colour).max(axis=2) <= 8).mean() < 0.8:
            return None
    return np.abs(band - colour).max(axis=2) <= 8


def frame_backing(pixels: np.ndarray, side: str, inset: int) -> bool:
    """Distinguish backing just outside the paper from black rotation fill or edge lettering.

    This check only determines whether a clipped width needs to be marked
    inferred. It does not award a corner, a margin or a scanner receipt.
    """
    if inset <= 0:
        return False
    # Inspect the strip immediately outside the detected card edge across both
    # the centre and outer flanks. Real scanner backing continues past the
    # header lettering zone, whereas printed lettering sits between coloured or
    # dark border flanks and never matches a straight physical card edge.
    lines = pixels if side in ("top", "bottom") else pixels.transpose(1, 0, 2)
    if side in ("right", "bottom"):
        lines = lines[::-1]
    width = lines.shape[1]
    band = lines[max(0, inset - 3):inset]
    if not band.size:
        return False
    backing = _backing_mask(band)
    c0, c1 = 3 * width // 10, 7 * width // 10
    if backing.size and not backing.all() and (continued := _continued_bed(lines, band)) is not None:
        backing |= continued
    center = backing[:, c0:c1]
    if not center.size or center.mean() < 0.5:
        return False
    f0, f1 = int(width * 0.08), int(width * 0.92)
    left_back, right_back = backing[:, f0:c0], backing[:, c1:f1]
    if not left_back.size or not right_back.size or max(left_back.mean(), right_back.mean()) < 0.5:
        return False
    low, high = band.min(axis=2), band.max(axis=2)
    card_ink = (((high - low) >= CARD_COLOUR) | (high < DARK_BORDER_MAX)) & (high >= FILL_DARK)
    flanks = card_ink[:, f0:c0].mean(), card_ink[:, c1:f1].mean()
    if min(flanks) >= 0.15:
        return False
    if max(flanks) >= 0.5:
        # A tilted genuine sheet can cross one flank. It still has a
        # continuous strip of backing above that ink. Solid rotation fill
        # directly followed by lettering supplies no such evidence.
        outside = _backing_mask(lines[:inset, f0:f1])
        if not np.any(outside.mean(axis=1) >= 0.9):
            return False
    return True


def _framed_edge(card: np.ndarray, side: str,
                 card_share: np.ndarray, white_share: np.ndarray, surround: int) -> tuple[int | None, int | None]:
    """Locate the card onset and solid-border start, stepping back across flanked edge lettering."""
    border_start = next((at for at in range(surround) if card_share[at] >= 0.5), None)
    if border_start is None:
        return None, None
    lines = card if side in ("top", "bottom") else card.T
    if side in ("right", "bottom"):
        lines = lines[::-1]
    span = lines.shape[1]
    c0, c1 = (3 * span // 10, 7 * span // 10) if side in ("top", "bottom") else (span // 4, 3 * span // 4)
    f0, f1 = int(span * 0.08), int(span * 0.92)
    edge = border_start
    if c0 > f0 and f1 > c1:
        left_flank = lines[:border_start, f0:c0].mean(axis=1)
        right_flank = lines[:border_start, c1:f1].mean(axis=1)
        while (edge > 0 and card_share[edge - 1] + white_share[edge - 1] >= 0.5
               and left_flank[edge - 1] >= 0.2 and right_flank[edge - 1] >= 0.2):
            edge -= 1
    return edge, border_start


def _framed(frame: BorderAnalysis, start: str) -> Centering | None:
    height, width = frame.brightest.shape
    white = frame.white(WHITE_BLUE)
    card = ((frame.spread > CARD_COLOUR) | (frame.brightest < CARD_DARK)) & (frame.brightest >= FILL_DARK)
    across, down = slice(int(width * 0.3), int(width * 0.7)), slice(int(height * 0.25), int(height * 0.75))
    borders, marks = {}, {}
    made_up = ""
    for side, (white_share, card_share) in _profiles(down, across, white, card):
        surround, limit = int(len(card_share) * MAX_SURROUND_FRACTION), int(len(card_share) * FRAME_SEARCH_FRACTION)
        edge, border_start = _framed_edge(card, side, card_share, white_share, surround)
        line = None if border_start is None else next(
            (at for at in range(border_start, limit) if white_share[at] >= WHITE_LINE_FRACTION), None)
        # (the border at which the scan began may be all but gone, on a card that is off centre that way:
        # what the scan did not show of it is made up below)
        clipped = side == start and edge is not None and not frame_backing(frame.pixels, side, edge)
        if clipped:
            made_up = side
        narrowest = 0 if clipped else max(MIN_BORDER_LINES, round(len(card_share) * MIN_BORDER_FRACTION))
        if line is None or line - edge < narrowest:
            return None
        marks[side] = (line - edge, line)
        borders[side] = float(line - edge)

    sides, ends = borders["left"] + borders["right"], borders["top"] + borders["bottom"]
    if made_up in ("left", "right"):
        borders[made_up] += max(0.0, FRAMED_SIDES_TO_ENDS * ends - sides)
    elif made_up in ("top", "bottom"):
        borders[made_up] += max(0.0, sides / FRAMED_SIDES_TO_ENDS - ends)
    sides, ends = borders["left"] + borders["right"], borders["top"] + borders["bottom"]
    upside_down = borders["bottom"] > borders["top"]
    top_share = 1 - FRAMED_TOP_SHARE if upside_down else FRAMED_TOP_SHARE
    if (not FRAMED_RATIO_FIT[0] <= sides / ends / FRAMED_SIDES_TO_ENDS <= FRAMED_RATIO_FIT[1]
            or abs(borders["top"] / ends - top_share) > FRAMED_TOP_FIT):
        return None
    dark = None if _border_darkness(frame.sample[0]) is True else False
    return Centering(*(round(borders[side]) for side in ("left", "right", "top", "bottom")),
                     top_share=top_share, made_up=made_up, visible=VisibleBorders(**marks),
                     dark_border=dark)


def _sloping_frame(white: np.ndarray, dark: np.ndarray, edge: int, limit: int) -> int | None:
    """Look along a measured dark edge when a narrow white rule crosses several rows.

    A long side and a short end can have slightly different slopes after
    deskewing. Fit the outer edge independently of the print, then require
    the same white coverage as a horizontal frame on two consecutive lines.
    """
    width = white.shape[1]
    rim = dark[:int(len(dark) * MAX_SURROUND_FRACTION)]
    if not edge or not len(rim) or width < 50:
        return None
    first = rim.argmax(axis=0)
    x = np.arange(width) - (width - 1) / 2
    visible = (first > 0) & (abs(first - edge) <= width * .025)
    if visible.mean() < .8:
        return None
    slope, offset = np.polyfit(x[visible], first[visible], 1)
    supported = visible & (abs(first - (offset + slope * x)) <= max(1.5, width * .003))
    if supported.mean() < .8 or not 1 / width <= abs(slope) <= .04:
        return None
    shift = np.rint(slope * x).astype(int)
    start = max(edge, -shift.min())
    rows = np.arange(start, limit - shift.max())
    if len(rows) < 2:
        return None
    aligned = white[rows[:, None] + shift, np.arange(width)]
    rule = aligned.mean(axis=1) >= DARK_END_WHITE_FRACTION
    lines = np.flatnonzero(rule[:-1] & rule[1:])
    return int(rows[lines[0]]) if lines.size else None


def measure_dark_framed(image: Image.Image, start: str = "") -> Centering | None:
    """Measure the borders of a front of 1971 Topps: from the black card edge to the white picture frame.

    ``start`` is the side at which the scan began, when it may not show that edge of the card
    (see ``scan_start``): if no backing shows on that side, its border is made up from the other
    three. Returns ``None`` when there is no such dark border and white frame, or the borders do
    not have the proportions of that design. The header may be at any of the four edges.
    """
    if min(image.size) < 50:
        return None
    face = BorderAnalysis(rgb.pixels(image))
    borders = face.check_landmarks(_measure_frame(face, start, _dark_framed))
    return None if borders and borders.landmark_conflict else borders


def _dark_framed(frame: BorderAnalysis, start: str) -> Centering | None:
    height, width = frame.brightest.shape
    white = frame.white(DARK_WHITE_BLUE)
    dark = (frame.brightest < DARK_BORDER_MAX) & (frame.spread < CARD_COLOUR)
    fill = frame.brightest < FILL_DARK
    backing = (frame.spread < CARD_COLOUR) & (frame.darkest >= DARK_BACKING_MIN) & ~white
    down, across = slice(int(height * 0.25), int(height * 0.80)), slice(int(width * 0.15), int(width * 0.85))
    profiles = _profiles(down, across, white, dark, fill, backing)
    borders, marks = {}, {}
    strong_frame = True
    for side, (white_share, dark_share, fill_share, backing_share) in profiles:
        white_threshold = DARK_SIDE_WHITE_FRACTION if side in ("left", "right") else DARK_END_WHITE_FRACTION
        surround, limit = int(len(dark_share) * MAX_SURROUND_FRACTION), int(len(dark_share) * FRAME_SEARCH_FRACTION)
        scan_from = 0
        # A crooked leading edge can have dark warp fill (including JPEG-ringed
        # black fill) outside the scanner's backing: step past both when a real
        # strip of backing separates the warp fill from the black border before
        # any white picture rule.
        if fill_share[0] >= 0.3:
            # Stop before a real printed white frame rule (>= 2 consecutive rows),
            # without letting a single JPEG chroma-subsampled fringe row at the
            # fill-to-backing boundary block stepping past genuine backing.
            rule = white_share[:surround] >= white_threshold
            pair = np.flatnonzero(rule[:-1] & rule[1:]) if len(rule) >= 2 else np.empty(0, int)
            first_rule = int(pair[0]) if pair.size else surround
            first_backing = next((at for at in range(first_rule) if backing_share[at] >= 0.5), None)
            if first_backing is not None:
                end_backing = next((at for at in range(first_backing, first_rule) if backing_share[at] < 0.5),
                                   first_rule)
                if frame_backing(frame.pixels, side, end_backing):
                    scan_from = end_backing
        edge = next((at for at in range(scan_from, surround) if dark_share[at] >= 0.5), None)
        if edge is None and side == start and white_share[0] >= white_threshold:
            edge = 0
        if edge is None:
            return None
        line = next((at for at in range(edge, limit) if white_share[at] >= white_threshold), None)
        if line is None and side in ("top", "bottom"):
            step = 1 if side == "top" else -1
            line = _sloping_frame(white[::step, across], dark[::step, across], edge, limit)
        clipped = side == start and edge == 0
        narrowest = 0 if clipped else max(MIN_BORDER_LINES, round(len(dark_share) * MIN_BORDER_FRACTION))
        if line is None or line - edge < narrowest:
            return None
        if side in ("left", "right") and line > edge and dark_share[max(edge, line - 10):line].mean() < 0.4:
            return None
        # Four sustained dark-to-white transitions distinguish this design
        # from white lettering in the header of a two-colour card.
        span = max(2, round(width * .004))
        strong_frame &= (line >= 2 * span and dark_share[line - 2 * span:line].mean() >= .65
                         and white_share[line:line + span].mean() >= .95)
        marks[side] = (line - edge, line)
        borders[side] = float(line - edge)

    # Only reconstruct the scan-start border when the card actually touched the edge of the image
    made_up = start if start and marks[start][0] == marks[start][1] else ""
    sides, ends = borders["left"] + borders["right"], borders["top"] + borders["bottom"]
    if made_up in ("left", "right"):
        borders[made_up] += max(0.0, DARK_FRAMED_SIDES_TO_ENDS * ends - sides)
    elif made_up in ("top", "bottom"):
        borders[made_up] += max(0.0, sides / DARK_FRAMED_SIDES_TO_ENDS - ends)
    sides, ends = borders["left"] + borders["right"], borders["top"] + borders["bottom"]
    if ends == 0:
        return None
    upside_down = borders["bottom"] > borders["top"]
    top_share = 1 - DARK_FRAMED_TOP_SHARE if upside_down else DARK_FRAMED_TOP_SHARE
    # Allow the same 25% variation on either side of the nominal ratio only
    # for a complete, clearly printed frame. Keep the stricter upper bound
    # for partial frames or reconstructed edges.
    upper = 2 - FRAMED_RATIO_FIT[0] if strong_frame and not made_up else FRAMED_RATIO_FIT[1]
    if (not FRAMED_RATIO_FIT[0] <= sides / ends / DARK_FRAMED_SIDES_TO_ENDS <= upper
            or abs(borders["top"] / ends - top_share) > FRAMED_TOP_FIT):
        return None
    return Centering(*(round(borders[side]) for side in ("left", "right", "top", "bottom")),
                     top_share=top_share, made_up=made_up, visible=VisibleBorders(**marks),
                     dark_border=True)


def measure_centering(image: Image.Image, start: str = "") -> Centering | None:
    """Measure the borders of a card. Returns ``None`` if the card has no border that can be measured.

    ``start`` is the side of the image at which the scan began, when it may not show that edge of
    the card (see ``scan_start``).
    """
    return measure_scan(image, start)[0]


def measure_scan(image: Image.Image, start: str = "", *, for_review: bool = False
                 ) -> tuple[Centering | None, boundary.Alignment | None]:
    """Retain the transform for overlays. Only inspection needs a rejected candidate."""
    _, plan = boundary.measurement_plan(image, bool(start))
    return measure_aligned(plan.apply(image) if plan else image, start, for_review=for_review), plan


def measure_aligned(image: Image.Image, start: str = "", *, for_review: bool = False) -> Centering | None:
    """Measure a prepared face without doing another alignment pass."""
    measured = BorderAnalysis(rgb.pixels(image)).measure(start)
    return None if measured and measured.landmark_conflict and not for_review else measured


def _backing_counted(pixels: np.ndarray, colour: np.ndarray, marks: dict) -> bool:
    """A cool surround can be within the colour tolerance of warm paper."""
    from card_grading import condition

    short = min(pixels.shape[:2])
    if (short < boundary.MIN_SIDE or min(colour) < WHITE_MIN or np.ptp(colour) > WHITE_SPREAD
            or colour[2] - colour[0] > WHITE_BLUE):
        return False
    tolerance = max(MIN_BORDER_LINES, round(short * .002))
    if all(end - width >= tolerance for width, end in marks.values()):
        return False

    # Ask where sustained paper starts independently of the picture. Use the
    # same signed warmth contrast as the corner check, never the fitted width
    # as a replacement border or evidence of visible stock.
    depth = round(short * boundary.MAX_INSET) + condition.RUN
    sides = ("left", "top", "right", "bottom")
    confirmed, disputed = set(), set()
    for side, strip in zip(sides, boundary._strips(pixels, depth), strict=True):
        width, end = marks[side]
        start = end - width
        probe = start if start < tolerance else 0
        cool = strip[:, :, 2] - strip[:, :, 0] - (colour[2] - colour[0])
        contrast = np.median(cool[:, probe:probe + MIN_BORDER_LINES])
        if contrast < condition.MIN_WARMTH_CONTRAST:
            continue
        paper = (cool < contrast / 2) & (rgb.maximum(np.abs(strip - colour)) <= COLOR_TOLERANCE)
        run = np.logical_and.reduce([paper[:, i:i + depth - condition.RUN + 1] for i in range(condition.RUN)])
        edge = boundary._fit(np.where(run.any(axis=1), run.argmax(axis=1), np.nan), short)
        if edge is None:
            continue
        if start < tolerance and min(edge.start, edge.end) >= start + tolerance:
            disputed.add(side)
        elif start >= tolerance and max(abs(edge.start - start), abs(edge.end - start)) <= tolerance:
            confirmed.add(side)
    # The opposite edge must independently show the backing too. It may
    # already have been measured correctly when the surround varies across a scan.
    return any(pair <= confirmed | disputed and pair & disputed for pair in ({"left", "right"}, {"top", "bottom"}))


def _surround_as_border(pixels: np.ndarray, colour: np.ndarray, marks: dict) -> bool:
    """Reject a wide or nested surround when it is mistaken for the card's border."""
    return surround.is_surround_border(pixels, colour, marks)


def _measure_plain(face: BorderAnalysis, border_color: np.ndarray, start: str) -> Centering | None:
    """Measure a plain border of one colour around the picture."""
    pixels = face.pixels
    height, width = pixels.shape[:2]
    differs = rgb.outside_mask(pixels, border_color, COLOR_TOLERANCE) != 0
    # the middle of each side is used, so that rounded or worn corners do not count
    columns = differs[int(height * 0.2):int(height * 0.8)].mean(axis=0)
    rows = differs[:, int(width * 0.2):int(width * 0.8)].mean(axis=1)
    profiles = {"left": columns, "right": columns[::-1], "top": rows, "bottom": rows[::-1]}
    marks = {side: _plain_border(profile) for side, profile in profiles.items()}
    missing = [side for side, mark in marks.items() if not mark]
    if missing:
        # A white border can land just below the width cutoff after deskewing.
        # Only reconsider a single side, away from the uncertain leading edge.
        if (len(missing) != 1 or start in missing or min(border_color) < WHITE_MIN
                or np.ptp(border_color) > WHITE_SPREAD or border_color[2] - border_color[0] > WHITE_BLUE):
            return None
        side = missing[0]
        inset = boundary.backed_inset(pixels, side)
        if inset is None:
            return None
        marks[side] = _plain_border(profiles[side], inset)
        if not marks[side]:
            return None

    # Recovering one narrow strip says nothing about backing or print on the other sides.
    result = Centering(**{side: mark[0] for side, mark in marks.items()}, cropped=start,
                       visible=VisibleBorders(**marks), dark_border=_border_darkness(border_color))
    is_surround = _surround_as_border(pixels, border_color, marks)
    face._surround_by_start[start] = is_surround
    if is_surround or _backing_counted(pixels, border_color, marks):
        return replace(result, landmark_conflict=True)
    # On light stock, skip the full frame check unless the picture gives
    # way to another band of paper inside the existing frame search.
    if border_color.max() < CARD_DARK or any(
        (p[marks[s][1] + MIN_BORDER_LINES:int(len(p) * FRAME_SEARCH_FRACTION)] <= MAX_BORDER_NOISE).any()
        for s, p in profiles.items()
    ):
        return face.check_landmarks(result)
    return result
