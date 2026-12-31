"""Scan cards with a sheet-fed duplex scanner, or import its scans, into a card library.

A library is a folder that holds one image of the front and one of the back of every card,
and a catalogue with one row per card:

    <library>/cards.csv
    <library>/images/<batch>/<batch>-0001_front.jpg
    <library>/images/<batch>/<batch>-0001_back.jpg

USAGE:
    # Linux and macOS with SANE. The Epson FastFoto FF-680W supports USB and Wi-Fi.
    # Each confirmed pass feeds a fresh load of loose, inexpensive, flat, undamaged uncoated paper cards.
    # Use photos or existing files for cards in sleeves, top loaders or other protective covers.
    card-grading-scan --library ./my_cards --batch box01 --confirm-loose

    # Import saved images without feeding. Add --protected for images taken through plastic.
    card-grading-scan --library ./my_cards --batch box01 --from_folder ./fastfoto_output

Running the command again with the same batch name adds to it, so a box can be scanned one
feeder load at a time. Every image is cropped to the card and turned upright where the card can
be told apart from its surroundings; cards that need a look are marked in the catalogue.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import cv2
import numpy as np
from PIL import Image, ImageFilter, ImageOps

from card_grading import (
    backup_publication,
    boundary,
    card_driver,
    duplicates,
    miscut,
    page_history,
    page_identity,
    protection,
    rgb,
    sane_client,
    scan_backing,
    scanner_evidence,
    scanner_guard,
    scans,
)
from card_grading import catalogue as catalogue_store
from card_grading.import_publication import ImportSession, check_upload, publishing, recover_import
from card_grading.loads import load_key
from card_grading.scan_arguments import ScanSetting
from card_grading.scanner_evidence import CaptureError
from card_grading.scanner_guard import session as scanner_session

if TYPE_CHECKING:
    from card_grading.recovery_transfer import Reconciled

_REAL_SUBPROCESS_RUN = subprocess.run
_REAL_SUBPROCESS_POPEN = subprocess.Popen
_SCAN_STATE_LOCK = threading.Lock()
_ACTIVE_SCAN_COUNT = 0
_CACHED_SCANNERS: list[dict] = []

try:
    import fcntl
except ImportError:   # Windows: nothing keeps two programs apart there
    fcntl = None

CATALOGUE_FILE = "cards.csv"
# held while a program changes the catalogue, so that two programs do not overwrite each other's changes
LOCK_FILE = "cards.csv.lock"
# where the pages of a feeder load go that could not be imported, and pages that could not be read
FAILED_SCANS_DIR = "failed_scans"
# Pre-rotation crops and the uncropped source pages of protected cards.
ORIGINALS_DIR = "originals"
CATALOGUE_COLUMNS = ["card_id", "batch", "position", "front_file", "back_file", "dpi", "status", "note", "scanned_at"]
STATUS_OK, STATUS_REVIEW = "ok", "needs_review"

# 300 dpi is the highest resolution at which the FF-680W feeds at its fast speed (about half a
# second per card, both sides); from 360 dpi on it feeds about four times slower
DEFAULT_RESOLUTION = 300
# the scanner's document feeder does not go above this resolution
MAX_FEEDER_RESOLUTION = 600
# The centered window in mm fits a standard card in either orientation.
# Scanning the whole area instead takes several times as long. The height is
# more than a card needs because the epsonds driver returns blank pages at 240 and 300 dpi when it
# is as short as 72 mm.
DEFAULT_SCAN_AREA_MM = (110.0, 100.0)
# Telling the front of a card from its back (see ``picture_score``). The colours are looked at in
# an image of SIDE_COLOUR_SIZE pixels: how saturated and light (0-255) a pixel must be to count as
# coloured, and the number of hues that are told apart. The fine detail is looked at in an image
# of SIDE_DETAIL_SIZE pixels, as its difference from a copy blurred by SIDE_DETAIL_BLUR pixels.
SIDE_COLOUR_SIZE = 160
SIDE_MIN_COLOUR = 60
SIDE_HUES = 24
SIDE_DETAIL_SIZE = 320
SIDE_DETAIL_BLUR = 2
# what the share of the less common hues, and the fine detail, count for beside the variety of hues
SIDE_OTHER_HUES_WEIGHT = 4.0
SIDE_DETAIL_WEIGHT = 1 / 8
# How many colours a side shows: the colour cube is cut into SIDE_COLOUR_STEPS steps a channel, and
# a box of it counts when it holds this share of the pixels. Small type is taken out first with a
# median filter of SIDE_TYPE_SIZE pixels, so that the edges of the letters do not count as colours.
# The hues alone do not tell the sides of a 1975 Topps card apart (brown card, red and green ink:
# as many hues as the photograph and its two-coloured border), the number of colours does
SIDE_COLOUR_STEPS = 6
SIDE_COLOUR_SHARE = 0.002
SIDE_TYPE_SIZE = 5
SIDE_COLOURS_WEIGHT = 4.0
# Scores that differ by at least this much tell the sides of a card apart. In 343 cards of 1981
# Fleer the front scored 7.1 more than the back in the middle and at least 3.4 more for 98 in 100;
# in 123 cards of 1975 Topps 6.5 more and at least 2.7 more. Only a checklist, with a list on
# either side, did not differ clearly (0.3 the wrong way)
SIDE_CLEAR_MARGIN = 0.75
# what the catalogue's ``sides`` column says: the sides were told apart from the images, or by you
SIDES_COLUMN = "sides"
SIDES_CHECKED, SIDES_BY_HAND = "checked", "by hand"
SIDES_KNOWN = (SIDES_CHECKED, SIDES_BY_HAND)
MISSING_PAGE = "a page of this feeder load is missing"
# what the catalogue's ``card_size`` column says: the name of the card's size ("standard", "mini": see
# ``scans.CARD_SIZES_INCHES``), or nothing when its image does not tell. The same card in another
# size is a card of another set
SIZE_COLUMN = "card_size"
# scanners that `scanimage -L` may list before the card scanner; the first of these is preferred
PREFERRED_BACKENDS = ("epsonds:",)

# Epson FastFoto saves the back of a photo with this suffix, and an enhanced copy of the front with the other
BACK_SUFFIX, ENHANCED_SUFFIX = "_b", "_a"
# Pictures that a folder of scans may hold and that cannot be read (see ``scans.SCAN_SUFFIXES`` for those that can)
OTHER_PICTURE_SUFFIXES = (".heic", ".heif", ".webp", ".avif", ".gif", ".dng")

# How far an image may be from the real card size (when it states its resolution) or from the
# proportions of a card (when it does not) and still count as showing exactly one card
CARD_SIZE_TOLERANCE = 0.05
# ... and how far an image that was cropped to a card may be from the card size that it is nearest to
CROPPED_SIZE_TOLERANCE = 0.08
# (a card is 0.714 wide to high and the picture of a phone or a camera 0.75: that one shows a card on a table)
CARD_ASPECT_TOLERANCE = 0.03
# A card with narrow borders: seen against the scanner's backing, its picture alone can pass for a
# card. When the card as the feeder shows it is this much larger than what was found, that is the card
LARGER_CARD_FACTOR = 1.04

# A sheet-fed scanner shows the card in front of its light backing, and fills the part of the scan
# area that the card did not reach with pure white
PADDING_MIN_VALUE = 250        # every colour channel of a padding pixel is at least this
PADDING_ROW_FRACTION = 0.98    # a row is padding when this share of its pixels is
BACKING_STRIP_FRACTION = 0.02  # the backing colour is taken from strips this wide at the left and right
# How different from the backing (0-255) a pixel must be to count as card. Well below the difference
# of a white card border (about 50) and above that of the shadow along the card's edges (about 25).
BACKING_MIN_CONTRAST = 35
# Keep enough real backing for the corner fit after interpolation and JPEG compression.
# Half a millimetre is about 6 pixels at 300 dpi and 12 at 600 dpi.
EXTRACT_SURROUND_MM = 0.5
TRIMMED_SURROUND_MM = 0.35  # Already card-sized exports have less room to deskew.
# Light backing threshold: feeder scans sit on a bright neutral/bluish backing, unlike dark flatbed covers
FEEDER_BACKING_MIN = 100
# A cut-off partial card must still cover at least this share of a standard card (or of the scan)
MIN_VISIBLE_CARD_SHARE = 0.15
MIN_VISIBLE_SCAN_SHARE = 0.05
# Timeout for discovering SANE scanners via scanimage -f
SCANNER_LIST_TIMEOUT = 15.0
# Stderr phrases emitted by scanimage on normal end-of-feeder (not a jam or I/O failure)
_EMPTY_FEEDER_HINTS = ("out of documents", "no documents", "feeder empty")
# The scanner begins its page where it takes the card's leading edge to be, and with some cards that
# is at the edge or a little after it: the 1975 Topps Minis (thick brown card) came out so whichever
# way round they went in, with up to a millimetre or two missing on a crooked card, while 343 cards
# of 1981 Fleer (thin white card) all had the backing before them. Such a card fills the first
# millimetre of the page, over this share of its own width at least (a crooked card reaches the
# start of the page with one corner only). It is read and priced like any other; what is said of
# its condition leaves out the edge that the scan may not show
CUT_OFF_MIN_SHARE = 0.25
CUT_OFF_DEPTH_MM = 1.0
TIP_DEPTH_MM = 0.25
TIP_SPAN_MM = 0.5
NOTE_CUT_OFF = "the edge of the card that went into the scanner first is at the very start of the scan, or cut off"


ALREADY_ADDED = "The cards of this scan are in the library already"


class ReviewStopped(CaptureError):
    """The collector stopped a reviewed load before any cards were added."""


@dataclass(frozen=True)
class CardScan:
    """The scans of one card, as files that still have to be imported."""

    front: Path
    back: Path | None
    pairing: str = ""
    replacement: bool = False


def _natural_key(path: Path) -> list:
    """Sort key that puts page2 before page10, and Scan.jpeg before Scan 1.jpeg."""
    return [[int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.stem)],
            path.suffix.lower()]


def _said_side(path: Path) -> tuple[str, str] | None:
    """Which side of a card the name of a file says that it shows, and the rest of the name: that of the card."""
    said = re.fullmatch(r"(.*)(front|back)((?:side)?(?![a-z]).*)", path.stem.casefold())  # not Frontier or Backman
    return (said[2], said[1] + said[3]) if said else None


def _sides_by_name(ordered: list[Path]) -> list[tuple[Path | None, Path | None]] | None:
    """The front and the back of every card, going by names that say so (front1.jpg, back1.jpg).

    A card may have one of them alone. None when the names do not tell which two are of one card: some say no
    side, none says front (throwback_001.jpg: the name of the stack), or no card has both, which is so when they
    count the pages (scan1_front.jpg, scan2_back.jpg).
    """
    sides: dict[str, dict[str, Path]] = {"front": {}, "back": {}}
    for path in ordered:
        side, card = _said_side(path) or ("", "")
        if not side:
            return None
        if card in sides[side]:
            raise CaptureError(f"More than one {side} for {path.name}. Keep one file per side before pairing.")
        sides[side][card] = path
    fronts, backs = sides["front"], sides["back"]
    if not fronts or (backs and not fronts.keys() & backs.keys()):
        return None
    if fronts.keys() - backs.keys() and backs.keys() - fronts.keys():
        raise CaptureError("Mixed front and back names. Check the missing sides and page numbers before pairing.")
    cards = sorted(fronts | backs, key=lambda card: _natural_key(Path(f"{card}.jpg")))
    return [(fronts.get(card), backs.get(card)) for card in cards]


def pair_scans(paths: list[Path], single_sided: bool = False) -> list[CardScan]:
    """Work out which files are the front and the back of the same card.

    Three layouts are understood: Epson FastFoto's, where the back of ``name.jpg`` is ``name_b.jpg``
    (and ``name_a.jpg`` is an enhanced copy that is not needed), names that say front and back
    themselves, and a plain sequence of pages in which fronts and backs alternate, as a duplex scan produces.
    """
    return _pair_files(paths, single_sided)[0]


def _check_folder_sequence(paths: list[Path]) -> None:
    """Before publishing an alternating folder, verify explicit page ordinals in every format.

    A standalone sort can display an arbitrary subset. An import cannot infer which
    sides were removed, even when the remaining count is even.
    """
    labels = [_said_side(path) for path in paths]
    if any(labels) and not all(labels):
        raise CaptureError("Mixed named and unnamed sides. Separate the page sequences before pairing.")
    numbered = []
    for path in sorted(paths, key=_natural_key):
        stem = path.stem.casefold()
        label = _said_side(path)
        if label:
            stem = label[1].strip(" _-")
        match = re.fullmatch(r"((?:page|scan|capture|sheet)[ _-]?)?(\d+)", stem)
        if match:
            numbered.append(match)
    if numbered and (len({m[1] for m in numbered}) != 1
                     or [int(m[2]) for m in numbered] != list(range(1, len(paths) + 1))
                     or all(labels) and len({label[0] for label in labels}) == 1):
        raise CaptureError("Mixed or missing page numbers. Check the complete sequence before pairing.")


def _pair_files(paths: list[Path], single_sided: bool) -> tuple[list[CardScan], bool]:
    """Return the pairs and whether names, rather than page order, established the grouping."""
    ordered = sorted(paths, key=_natural_key)
    by_stem: dict[str, Path] = {}
    for path in ordered:
        stem = path.stem.casefold()
        if stem in by_stem:
            raise CaptureError(f"Ambiguous scans {by_stem[stem].name} and {path.name}. Keep one file per side.")
        by_stem[stem] = path
    numbered = [match for path in ordered if path.suffix.lower() in (".jpg", ".jpeg", ".tif", ".tiff")
                and (match := re.fullmatch(r"(page[-_])(\d+)", path.stem.casefold()))]
    if numbered and (len({m[1] for m in numbered}) != 1
                     or [int(m[2]) for m in numbered] != list(range(1, len(ordered) + 1))):
        raise CaptureError("Mixed or missing page numbers. Check the complete sequence before pairing.")
    roles = {stem: stem[:-len(suffix)] for stem in by_stem for suffix in (BACK_SUFFIX, ENHANCED_SUFFIX)
             if stem.endswith(suffix)}
    said = [side[0] if (side := _said_side(path)) else "" for path in ordered]
    if roles:
        if (any(base not in by_stem or base in roles for base in roles.values())
                or ("front" in said and "back" in said)):
            raise CaptureError("Ambiguous FastFoto sides. Keep each original with its own back and enhanced copy.")
        pairs = [CardScan(path, None if single_sided else by_stem.get(stem + BACK_SUFFIX))
                 for stem, path in by_stem.items() if stem not in roles]
        return pairs, True
    if "front" in said and "back" in said and "" in said:
        raise CaptureError("Mixed named and unnamed sides. Separate the page sequences before pairing.")
    known = "front" in said and "" not in said   # whether the names say which side each picture shows
    cards = _sides_by_name(ordered)
    if known and not cards:
        for i in range(0, len(ordered) - 1, 2):
            if said[i] == said[i + 1]:
                raise CaptureError(
                    f"{ordered[i].name} and {ordered[i + 1].name} would be put together as one card, "
                    f"and both names say {said[i]}. Add the picture that is missing, or give the two sides "
                    "of a card the same name (front1.jpg and back1.jpg). Nothing was added")
        # No shared card names. Only a single consecutive run such as scan_1_front, scan_2_back is safe.
        sequence = [re.fullmatch(r"(.*?)(\d+)(\D*)", _said_side(path)[1]) for path in ordered]
        if (not all(sequence) or len({(m[1], m[3]) for m in sequence}) != 1
                or any(a == b for a, b in itertools.pairwise(said))
                or any(int(b[2]) != int(a[2]) + 1 for a, b in itertools.pairwise(sequence))):
            raise CaptureError("The front and back names do not match. Check page numbers before pairing.")
    if single_sided:
        return [CardScan(path, None) for path, side in zip(ordered, said, strict=True)
                if side == "front" or not known], bool(cards)
    if cards:   # A back without its front is a card of its own.
        return [CardScan(front, back) if front else CardScan(back, None) for front, back in cards], True
    return [CardScan(ordered[i], ordered[i + 1] if i + 1 < len(ordered) else None)
            for i in range(0, len(ordered), 2)], False


def _is_one_card(width: int, height: int, dpi: float | None) -> bool:
    """Whether an image of this size shows exactly one card, edge to edge."""
    short, long = sorted((width, height))
    if dpi:
        return scans.card_size(short, long, dpi, CARD_SIZE_TOLERANCE) is not None
    return abs(short / long - scans.CARD_ASPECT) <= CARD_ASPECT_TOLERANCE


def size_of(card: Image.Image, dpi: float | None) -> str:
    """What the ``card_size`` column says of an image that shows one card: nothing when it does not tell.

    It is the size that the image is nearest to. An image that was cropped to a card holds a
    little of what lies around the card, so it may be ``CROPPED_SIZE_TOLERANCE`` from that size:
    three minis came out 60.0 by 82.3 mm, a hair over five in a hundred, and were taken for
    cards of no known size and priced as cards of the standard set.
    """
    if not dpi:
        return ""
    short, long = sorted(card.size)
    off = {name: max(abs(short / (short_inches * dpi) - 1), abs(long / (long_inches * dpi) - 1))
           for name, (short_inches, long_inches) in scans.CARD_SIZES_INCHES.items()}
    nearest = min(off, key=off.get)
    return nearest if off[nearest] <= CROPPED_SIZE_TOLERANCE else ""


class FeederBacking(NamedTuple):
    """One estimate for the unmodified page, shared by all feeder checks."""

    colour: np.ndarray
    padding_rows: np.ndarray


def _backing(scan: np.ndarray) -> FeederBacking | None:
    """The colour of the scanner's backing on a feeder page, and which rows are padding. None for an empty page."""
    white_pixels = cv2.inRange(scan, (PADDING_MIN_VALUE,) * 3, (255,) * 3)
    padding_rows = np.count_nonzero(white_pixels, axis=1) / scan.shape[1] >= PADDING_ROW_FRACTION
    if padding_rows.all():
        return None
    strip = max(2, int(scan.shape[1] * BACKING_STRIP_FRACTION))
    sides = np.concatenate([scan[~padding_rows, :strip], scan[~padding_rows, -strip:]], axis=1)
    backing = np.median(sides.reshape(-1, 3), axis=0)
    if padding_rows[-1] and backing.max() < PADDING_MIN_VALUE - 10:
        # The first rows of white filler on an Epson JPEG can have compression
        # noise across the card. Follow the transition at both outside strips
        # backwards from the tail, where no card can cover the backing.
        white = (scan[:, :strip].mean(axis=1).min(axis=1) >= PADDING_MIN_VALUE - 5) & (
            scan[:, -strip:].mean(axis=1).min(axis=1) >= PADDING_MIN_VALUE - 5)
        padding_rows |= np.logical_and.accumulate(white[::-1])[::-1]
    return FeederBacking(backing, padding_rows)


def feeder_card_mask(scan: np.ndarray, found: FeederBacking | None = None) -> np.ndarray:
    """A mask (0/255) of the card on an RGB scan from a sheet-fed scanner.

    ``scans.card_mask`` expects a background that contrasts with the cards. Here the background is
    two things, the scanner's light backing and white padding, and a white-bordered card differs
    only a little from the backing: so the backing colour is measured at the sides of the scan,
    where no card is, and a fixed, low contrast to it counts as card.
    """
    height, width = scan.shape[:2]
    if found is None:
        found = _backing(scan)
    if found is None:
        return np.zeros((height, width), np.uint8)
    backing, padding_rows = found
    distance = scans.background_distance(scan, backing)
    mask = (cv2.GaussianBlur(distance, (5, 5), 0) > BACKING_MIN_CONTRAST).astype(np.uint8) * 255
    mask[padding_rows] = 0

    # fill the parts of the card that happen to have the backing's colour, and drop specks
    size = max(3, int(min(height, width) * 0.01)) | 1
    # Closing at row zero otherwise fills a small real gap before a tilted
    # corner and pushes the fitted rectangle several pixels outside the page.
    radius = size // 2
    padded = cv2.copyMakeBorder(mask, radius, radius, radius, radius, cv2.BORDER_CONSTANT)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    closed = cv2.morphologyEx(padded, cv2.MORPH_CLOSE, kernel)
    return cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel)[radius:-radius, radius:-radius]


def _cut_off(scan: np.ndarray, mask: np.ndarray, dpi: float | None, found: FeederBacking | None = None) -> bool:
    """Whether the card of a feeder page (see ``feeder_card_mask``) is cut off at the start of the page.

    The page itself is looked at, not the mask, which is smoothed: a card that begins a few rows
    into the page is whole.
    """
    columns = np.flatnonzero(mask.any(axis=0))
    if not dpi or not columns.size:
        return False
    if found is None:
        found = _backing(scan)
    if found is None:
        return False
    if found.colour.min() >= FEEDER_BACKING_MIN and scan_backing.suspect_entry(scan, dpi):
        return True
    depth = max(2, round(CUT_OFF_DEPTH_MM / 25.4 * dpi))
    region = slice(columns[0], columns[-1] + 1)
    start = rgb.outside_mask(scan[:depth, region], found.colour, BACKING_MIN_CONTRAST) != 0
    card = start.all(axis=0)
    if card.sum() >= CUT_OFF_MIN_SHARE * card.size:
        return True
    # Worn paper within the first millimetre can resemble the backing.
    # Require raw contrast from row zero, then a continuous connection
    # through the detected card so detached dust cannot count as a tip.
    span = max(3, round(TIP_SPAN_MM * dpi / 25.4))
    tip = max(2, round(TIP_DEPTH_MM * dpi / 25.4))
    body = mask[:depth, region] != 0
    contact = (card & body[-1]) | (start[:tip].all(axis=0) & body.all(axis=0))
    return bool(len(contact) >= span and np.lib.stride_tricks.sliding_window_view(contact, span).all(axis=1).any())


def _sleeve_card_mask(scan: np.ndarray, found: FeederBacking) -> np.ndarray:
    """A stricter mask for a card inside a clear penny sleeve on a light feeder backing.

    Plastic sleeves produce bright cool/neutral glare and pale rims that fuse into the card under
    ``feeder_card_mask``. Suppressing bright low-saturation cool pixels isolates the card itself
    (dark borders, coloured print, and warm paper stock) inside the sleeve.
    """
    height, width = scan.shape[:2]
    backing, padding_rows = found
    mask = rgb.outside_mask(scan, backing, BACKING_MIN_CONTRAST)
    glare_floor = max(110, int(backing.min()) - 25)
    for first in range(0, height, scans.STRIP_ROWS):
        block = scan[first:first + scans.STRIP_ROWS]
        darkest = rgb.minimum(block)
        colour = rgb.maximum(block) - darkest
        warmth = np.subtract(block[:, :, 0], block[:, :, 2], dtype=np.int16)
        glare = (darkest >= glare_floor) & (colour < 35) & (warmth <= 6)
        mask[first:first + scans.STRIP_ROWS][glare] = 0
    mask[padding_rows] = 0
    size = max(3, int(min(height, width) * 0.004)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    return cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel), cv2.MORPH_OPEN, kernel)


def _page_crop(scan, rectangle, margin, portrait):
    card = Image.fromarray(scans.extract_card(scan, rectangle, margin=margin, portrait=False))
    turn = portrait and card.width > card.height
    if turn:
        card = card.transpose(Image.Transpose.ROTATE_270)
    if margin:
        scans.mark_edge(card, "right" if turn else "top")
    return card


def _visible_part(scan: np.ndarray, mask: np.ndarray, dpi: float | None = None,
                  margin: int = 0, *, portrait: bool = True) -> Image.Image | None:
    """What a feeder page shows of its card (see ``feeder_card_mask``), straightened; None when that is nothing."""
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    if not contours:
        return None
    largest = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(largest)
    min_area = (MIN_VISIBLE_CARD_SHARE * scans.CARD_SHORT_INCHES * scans.CARD_LONG_INCHES * dpi * dpi
                if dpi else MIN_VISIBLE_SCAN_SHARE * scan.shape[0] * scan.shape[1])
    if area < min_area:
        return None
    return _page_crop(scan, cv2.minAreaRect(largest), margin, portrait)


def is_cut_off(row: dict) -> bool:
    """Whether the scans of a card may not show the edge that went into the scanner first (see ``NOTE_CUT_OFF``)."""
    return row.get("feed_cut_before_edit") == "cut" or reported_cut(row)


def intake_cut(row: dict) -> bool:
    """The feed condition observed at intake, used for linked geometry and its receipt.

    A later note can pause grading. It cannot hide visible wear or change which
    measurement method was used when the operator approved a combined result.
    """
    if row.get("feed_cut_before_edit") == "clear":
        return is_cut_off(row | {"note": ""})
    return is_cut_off(row)


def reported_cut(row: dict) -> bool:
    """Current note and receipts, without discarding an earlier cut when the note is edited."""
    return NOTE_CUT_OFF in (row.get("note") or "") or any(
        scan_backing.read(row, side).get("cut") for side in ("front", "back"))


def _is_oversized_for_card(rectangle: tuple, dpi: float | None) -> bool:
    """Whether a detected rectangle is noticeably larger than any known card size (e.g., includes a penny sleeve)."""
    if not dpi:
        return False
    short, long = sorted(rectangle[1])
    best = min(
        max(abs(short / (si * dpi) - 1), abs(long / (li * dpi) - 1))
        for si, li in scans.CARD_SIZES_INCHES.values()
    )
    return best > 0.04


def isolate_card(image: Image.Image, *, portrait: bool = True) -> tuple[Image.Image, str]:
    """Crop an image to the card it shows. Keep a photo's orientation with portrait=False.

    Returns the image and a note. The note is empty when the result shows exactly one card;
    otherwise the note says what needs a look, and the image is returned whole, or cropped to
    what it shows of a card that is cut off.
    """
    return PageAnalysis(image).isolate(portrait=portrait)


class PageAnalysis:
    """Share measurements only within one unmodified scanner page and its original axes."""

    def __init__(self, image: Image.Image, *, declared: bool = False):
        self.image = image
        self.dpi = scans.stated_dpi(image)
        self.declared = declared

    @cached_property
    def pixels(self) -> np.ndarray:
        return rgb.pixels(self.image)

    @cached_property
    def backing(self) -> FeederBacking | None:
        return _backing(self.pixels)

    @cached_property
    def feeder_mask(self) -> np.ndarray:
        return feeder_card_mask(self.pixels, self.backing)

    @cached_property
    def feeder_rectangles(self) -> list[tuple]:
        """Feeder candidates used by both the raw margin report and production crop."""
        rectangles, _ = scans.find_cards(self.pixels, self.dpi, size_tolerance=CARD_SIZE_TOLERANCE,
                                          mask=self.feeder_mask)
        return rectangles

    @property
    def light_feeder(self) -> bool:
        return self.backing is not None and float(self.backing.colour.min()) >= FEEDER_BACKING_MIN

    @cached_property
    def protected(self) -> bool:
        if self.declared:
            return True
        if not _is_one_card(*self.image.size, self.dpi) and (
                self._candidates[2] or (self.light_feeder and protection.suspect_layer(
                    self.pixels, self.feeder_mask, self.dpi))):
            return True
        return self._possible_feeder_layer()

    def _possible_feeder_layer(self) -> bool:
        """A stripped or contradictory export may still show two independent boundaries.

        Test only frames that fit the 110 by 100 mm scanner window, allowing a cropped
        side margin. A nominal scale can veto grading. Never give it to the crop, the
        page metadata, a measured dimension, or the backing assessment.
        """
        short, long = sorted(self.image.size)
        for nominal in (300, 600):
            if self.dpi and abs(self.dpi - nominal) <= 1:
                continue
            if not (scans.CARD_LONG_INCHES * nominal * (1 - CARD_SIZE_TOLERANCE)
                    <= long <= (round(110 * nominal / 25.4) & ~7)
                    and scans.CARD_SHORT_INCHES * nominal <= short <= round(100 * nominal / 25.4)):
                continue
            # A rotated page may have unobstructed strips on only one axis.
            # No deskew, fill or interpolation is needed to inspect both.
            for pixels in (self.pixels, self.pixels.transpose(1, 0, 2)):
                backing = self.backing if pixels is self.pixels else _backing(pixels)
                if backing is None or backing.colour.min() < FEEDER_BACKING_MIN:
                    continue
                mask = self.feeder_mask if pixels is self.pixels else feeder_card_mask(pixels, backing)
                if protection.suspect_layer(pixels, mask, nominal):
                    return True
                rectangles, skipped = scans.find_cards(pixels, nominal, size_tolerance=CARD_SIZE_TOLERANCE)
                if (len(rectangles) == 1 and not skipped
                        and protection.nested(pixels, mask, rectangles[0], nominal, backing)):
                    return True
        return False

    def _enclosed(self, inner: tuple) -> bool:
        if not self.dpi and not self.declared:
            return False
        if self.light_feeder and protection.nested(self.pixels, self.feeder_mask, inner, self.dpi, self.backing,
                                                  declared=self.declared):
            return True
        # A sideways photo can fill the side strips with plastic. Check the
        # unobstructed margins above and below instead. The original axes,
        # clipping mask and feed direction must not change.
        corners = cv2.boxPoints(inner)
        width, height = np.ptp(corners, axis=0)
        strip = max(2, int(self.image.height * BACKING_STRIP_FRACTION))
        if width <= height or corners[:, 1].min() < strip or corners[:, 1].max() >= self.image.height - strip:
            return False
        # Epson pads the end of shorter feeds with white rows. They cannot
        # establish an alternate backing colour or a second physical edge.
        padding = self.backing.padding_rows
        if padding[:strip].any() or padding[-strip:].any():
            return False
        bands = np.concatenate((self.pixels[:strip], self.pixels[-strip:]))
        colour = np.median(bands.reshape(-1, 3), axis=0)
        if colour.min() < FEEDER_BACKING_MIN or np.max(abs(colour - self.backing.colour)) < 5:
            return False
        alternate = FeederBacking(colour, self.backing.padding_rows)
        return protection.nested(self.pixels, feeder_card_mask(self.pixels, alternate), inner, self.dpi,
                                 alternate, declared=self.declared)

    @cached_property
    def _candidates(self) -> tuple[list[tuple], np.ndarray | None, bool]:
        """Select the card outlines and retain clipping evidence only for a single feeder scan."""
        def area(rectangle: tuple) -> float:
            return rectangle[1][0] * rectangle[1][1]

        scan, dpi, light_feeder = self.pixels, self.dpi, self.light_feeder
        rectangles, skipped = scans.find_cards(scan, dpi, size_tolerance=CARD_SIZE_TOLERANCE)
        if self.backing is None or len(rectangles) > 1:
            return rectangles, None, False
        # On a light feeder the generic threshold can stop at the print,
        # leaving no clear backing beside a dark border after straightening.
        fed = self.feeder_rectangles
        # A holder can be too large for the feeder's size filter, or just small
        # enough to displace the true crop. Check the inner outline before that
        # substitution. Never treat an ordinary card's printed frame as plastic.

        def nested(rectangles, skipped):
            return len(fed) <= 1 and len(rectangles) == 1 and not skipped and self._enclosed(rectangles[0])

        if nested(rectangles, skipped):
            return rectangles, self.feeder_mask, True
        factor = 1.0 if light_feeder else LARGER_CARD_FACTOR
        if not rectangles or (len(fed) == 1 and area(fed[0]) >= factor * area(rectangles[0])):
            rectangles = fed

        # Sleeve-aware fallback: if a penny sleeve fused with the card (0 matches or oversized crop),
        # try isolating the card inside the sleeve by suppressing bright cool/neutral sleeve glare.
        if light_feeder and (not rectangles or (len(rectangles) == 1 and _is_oversized_for_card(rectangles[0], dpi))):
            sleeve_mask = _sleeve_card_mask(scan, self.backing)
            sleeved, skipped = scans.find_cards(scan, dpi, size_tolerance=CARD_SIZE_TOLERANCE, mask=sleeve_mask)
            if len(sleeved) == 1 and (not rectangles or area(sleeved[0]) < area(rectangles[0])):
                rectangles = sleeved
                if nested(rectangles, skipped):
                    return rectangles, self.feeder_mask, True
        return rectangles, self.feeder_mask, False

    def isolate(self, *, portrait: bool = True) -> tuple[Image.Image, str]:
        """Apply the normal crop rules, retaining only backing physically present on the page."""
        image, dpi = self.image, self.dpi
        if _is_one_card(image.width, image.height, dpi):
            # An already card-sized input can still be crooked. Preserve the
            # source and require a credible physical size after deskewing.
            image = image.convert("RGB")
            margin = max(3, round(TRIMMED_SURROUND_MM * (dpi or DEFAULT_RESOLUTION) / 25.4))
            plan = boundary.alignment(image, margin)
            if plan and _is_one_card(*plan.size, dpi):
                image = plan.apply(image)
            return (image.rotate(-90, expand=True) if portrait and image.width > image.height else image), ""

        scan, backing_info = self.pixels, self.backing
        light_feeder = self.light_feeder
        surround_margin = max(3, round(EXTRACT_SURROUND_MM / 25.4 * dpi)) if (light_feeder and dpi) else 0
        rectangles, fed_mask, enclosed = self._candidates
        cut_off = not enclosed and fed_mask is not None and _cut_off(scan, fed_mask, dpi, backing_info)
        if light_feeder and surround_margin and backing_info.colour.min() < PADDING_MIN_VALUE:
            # epsonds can append pure white rows after the physical scan. Never
            # enlarge a crop into those artificial rows, even on a full-area pass.
            stop = int(np.flatnonzero(~backing_info.padding_rows)[-1]) + 1
            scan = scan[:stop]
        if len(rectangles) == 1:
            return (_page_crop(scan, rectangles[0], surround_margin, portrait),
                    NOTE_CUT_OFF if cut_off else "")
        if not rectangles:
            if cut_off:
                visible = _visible_part(scan, fed_mask, dpi=dpi, margin=surround_margin, portrait=portrait)
                if visible is not None:
                    return visible, NOTE_CUT_OFF
            return image.convert("RGB"), "no card could be told apart from the background"
        return image.convert("RGB"), f"{len(rectangles)} cards in one image"

    def photo(self, *, portrait: bool = False) -> tuple[Image.Image, str, float | None]:
        card, note = self.isolate(portrait=portrait)
        dpi = self.dpi
        if note and dpi:
            plain = self.image.copy()
            del plain.info["dpi"]
            other, unclear = PageAnalysis(plain, declared=self.declared).isolate(portrait=portrait)
            if not unclear:
                card, note, dpi = other, "", None
        # The shared cropper can retain a margin on a photo, too. It has no feeder axis.
        if scans.feed_edge(card):
            card.info.pop("comment")
        return card, note, dpi


def isolate_photo(image: Image.Image, *, portrait: bool = False) -> tuple[Image.Image, str, float | None]:
    """Crop a photo to the card it shows. Returns what ``isolate_card`` does, and the resolution of the image.

    The resolution that a photo states mostly says how to print it. When it shows no card of the size that this
    makes, a card of any size is looked for, and the resolution is not that of the card.
    """
    return PageAnalysis(image).photo(portrait=portrait)


EPSONDS_CONF_CANDIDATES = (
    Path("/opt/homebrew/etc/sane.d/epsonds.conf"),
    Path("/usr/local/etc/sane.d/epsonds.conf"),
    Path("/etc/sane.d/epsonds.conf"),
)


def _configured_epsonds_ips(extra_ips: list[str] | None = None) -> list[str]:
    """Collect unique Wi-Fi IPv4/host targets for SANE's ``epsonds`` backend."""
    seen: list[str] = []

    def add(raw: str) -> None:
        host = raw.strip()
        if not host or host.lower() == "autodiscovery":
            return
        if re.fullmatch(r"[A-Za-z0-9._:-]+", host) and host not in seen:
            seen.append(host)

    for ip in extra_ips or ():
        add(ip)
    for part in os.environ.get("CARD_GRADING_SCANNER_IP", "").split(","):
        add(part)
    for conf_path in EPSONDS_CONF_CANDIDATES:
        if not conf_path.is_file():
            continue
        try:
            for line in conf_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.split("#", 1)[0].strip()
                if stripped.lower().startswith("net "):
                    add(stripped[4:])
        except OSError:
            continue
    return seen


@contextlib.contextmanager
def _epsonds_sane_env(
    extra_ips: list[str] | None = None,
    *,
    discover_wifi: bool = False,
    filter_reachable: bool = False,
):
    """Build an isolated ``SANE_CONFIG_DIR`` containing only the ``epsonds`` backend.

    Homebrew's default ``dll.conf`` enables 70+ unrelated SANE backends (such as ``escl`` / ``pixma``)
    that can crash with SIGPIPE (exit 141) when probing unrelated network printers on the LAN,
    hiding a connected Epson FF-680W. Isolating ``epsonds`` avoids those crashes, runs ~10x faster,
    and allows explicit ``net <ip>`` Wi-Fi targets without modifying system files.
    """
    ips = _configured_epsonds_ips(extra_ips)
    if discover_wifi:
        for ip in sane_client.discover_epson_wifi_ips():
            if ip not in ips:
                ips.append(ip)
    if filter_reachable and ips:
        # On the fallback path a newly woken Wi-Fi feeder can take longer
        # than the quick check of known addresses. Keep the first probe fast.
        ips = sane_client.filter_reachable_tcp(ips, timeout=1.5 if discover_wifi else 0.35)
    with tempfile.TemporaryDirectory(prefix="card_grading_sane_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        (tmp_path / "dll.conf").write_text("epsonds\n", encoding="utf-8")
        conf_lines = ["usb"]
        for host in ips:
            conf_lines.append(f"net {host}")
        conf_lines.append("net autodiscovery")
        (tmp_path / "epsonds.conf").write_text("\n".join(conf_lines) + "\n", encoding="utf-8")
        env = os.environ.copy()
        env["SANE_CONFIG_DIR"] = tmp_dir
        yield env


def _parse_scanner_lines(stdout: str) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if "\t" in line:
            name, desc = (part.strip() for part in line.split("\t", 1))
        else:
            name, desc = line, ""
        if not name or name in seen:
            continue
        seen.add(name)
        if desc:
            transport = "Wi-Fi" if ":net:" in name else ("USB" if ":libusb:" in name else "")
            label = f"{desc} ({transport})" if transport else desc
        else:
            label = name
        items.append({"device": name, "label": label, "preferred": name.startswith(PREFERRED_BACKENDS)})
    items.sort(key=lambda item: not item["preferred"])
    return items


def scanner_installed() -> bool:
    """Can this computer enumerate scanners? This does not contact a feeder."""
    return shutil.which("scanimage") is not None or sane_client.find_libsane() is not None


def list_scanners(timeout: float = SCANNER_LIST_TIMEOUT, wifi_ips: list[str] | None = None) -> list[dict]:
    """Do not probe hardware during a pass started by a different process."""
    try:
        with scanner_session():
            return _discover_scanners(timeout, wifi_ips)
    except CaptureError:
        with _SCAN_STATE_LOCK:
            return [dict(item) for item in _CACHED_SCANNERS]


def _discover_scanners(timeout: float, wifi_ips: list[str] | None) -> list[dict]:
    """List available SANE scanners as dicts ``{device, label, preferred}``, preferred first."""
    use_real_subproc = subprocess.run is _REAL_SUBPROCESS_RUN
    if use_real_subproc:
        with _SCAN_STATE_LOCK:
            if _ACTIVE_SCAN_COUNT > 0:
                return [dict(item) for item in _CACHED_SCANNERS]

    def remember(found: list[dict]) -> list[dict]:
        if use_real_subproc:
            with _SCAN_STATE_LOCK:
                _CACHED_SCANNERS[:] = [dict(item) for item in found]
        return found

    cmd = ["scanimage", "-f", "%d\t%v %m%n"]
    items: list[dict] = []
    # 1. Probe Epson's epsonds backend via scanimage in isolation first (avoids SIGPIPE from unrelated LAN backends)
    try:
        with _epsonds_sane_env(extra_ips=wifi_ips, filter_reachable=use_real_subproc) as env:
            result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout, env=env)
        items = _parse_scanner_lines(result.stdout or "")
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        items = []
    if items:
        return remember(items)
    # 2. Direct libsane probe + Epson ENPC UDP discovery (handles Wi-Fi scanners on macOS where
    #    unbundled scanimage binaries cannot open LAN sockets while Python's process can)
    if use_real_subproc and sane_client.find_libsane():
        try:
            with _epsonds_sane_env(extra_ips=wifi_ips, discover_wifi=True, filter_reachable=True) as env:
                result = subprocess.run(
                    [sys.executable, "-m", "card_grading.sane_client", "list"],
                    capture_output=True, text=True, check=False, timeout=timeout, env=env,
                )
            items = _parse_scanner_lines(result.stdout or "")
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            items = []
        if items:
            return remember(items)
    # 3. Fall back to full system SANE config for non-Epson scanners
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return []
    return remember(_parse_scanner_lines(result.stdout or ""))


def find_scanner(preferred_only: bool = True) -> str | None:
    """Resolve one unambiguous scanner. Never let scanimage pick an unrelated device."""
    scanners = list_scanners()
    choices = {item["device"] for item in scanners if item["preferred"]}
    if not choices and not preferred_only:
        choices = {item["device"] for item in scanners}
    if len(choices) > 1:
        raise CaptureError("Select one scanner before confirming the load. No feed started.")
    return next(iter(choices), None)


@scanner_session()
def inspect_scanner(device: str) -> dict:
    """Run an isolated query against an explicitly selected Epson. Never fall back to a scan."""
    if not card_driver.selected_device(device) or not card_driver.PLUGIN.is_file():
        raise CaptureError("Select the FF-680W on a computer with the private card driver installed")
    global _ACTIVE_SCAN_COUNT
    with _SCAN_STATE_LOCK:
        if _ACTIVE_SCAN_COUNT:
            raise CaptureError("The scanner is busy")
        _ACTIVE_SCAN_COUNT += 1
    try:
        with _epsonds_sane_env() as env:
            command = [sys.executable, "-m", "card_grading.sane_client", "inspect", "--device", device]
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=25, check=False)
        if result.returncode:
            raise CaptureError(result.stderr.strip() or "The scanner inspection did not finish")
        report = json.loads(result.stdout)
        if not isinstance(report, dict) or report.get("model") != "FF-680W" or not report.get("positions"):
            raise CaptureError("Unexpected scanner response")
        return report
    except subprocess.TimeoutExpired as error:
        raise CaptureError("Scanner inspection timed out. No feed started. Check the connection. "
                           "A new pass needs fresh confirmation.") from error
    except (OSError, ValueError) as error:
        raise CaptureError("Could not read the FF-680W hardware report") from error
    finally:
        with _SCAN_STATE_LOCK:
            _ACTIVE_SCAN_COUNT -= 1


def pair_flagged(row: dict) -> bool:
    """A repair hold follows the capture through edits, jobs and catalogue reopens."""
    if MISSING_PAGE in (row.get("note") or "") or unreadable_side(row):
        return True
    try:
        checks = json.loads(row.get("capture_checks") or "[]")
    except (TypeError, ValueError):
        return True
    return not isinstance(checks, list) or any(
        not isinstance(item, dict) or item.get("code") in ("pair", "reuse") for item in checks)


def unreadable_side(row: dict) -> bool:
    return any(row.get(s + "_fragment") and not row.get(s + "_file") for s in ("front", "back"))


def reused_source(row: dict) -> bool:
    """Named sides can be grouped correctly while the same image is assigned to different cards."""
    try:
        checks = json.loads(row.get("capture_checks") or "[]")
    except (TypeError, ValueError):
        return False  # A malformed record is already blocked by pair_flagged.
    return isinstance(checks, list) and any(isinstance(i, dict) and i.get("code") == "reuse" for i in checks)


def _is_normal_feeder_end(returncode: int, stderr: str) -> bool:
    """Only SANE_STATUS_NO_DOCS can turn a nonzero scanimage exit into success."""
    text = stderr.lower()
    return (returncode == 7 and any(hint in text for hint in _EMPTY_FEEDER_HINTS)
            and not any(error in text for error in ("jam", "double feed", "cancel", "i/o error", "timed out",
                                                     "failed", "no space", "write error", "disconnected")))


def confirm_pass(operator_confirmed: bool | None) -> None:
    if operator_confirmed is not True:
        raise CaptureError("Confirm a fresh load of loose paper cards in the updated app. No feed started.")


def _direct_wifi(device: str | None) -> bool:
    return (bool(device and device.startswith("epsonds:net:"))
            and subprocess.run is _REAL_SUBPROCESS_RUN
            and subprocess.Popen is _REAL_SUBPROCESS_POPEN
            and sane_client.find_libsane() is not None)


def check_scanimage_output(folder: Path, device: str | None = None) -> None:
    """scanimage interprets the entire --batch path as a printf format, including directories."""
    if "%" in str(folder) and not _direct_wifi(device):
        raise CaptureError("scanimage uses % for page numbers. Choose a folder without %. No feed started.")


def check_recovery(library: Path) -> None:
    pending = library / "calibration" / "lead-trials" / "pending.json"
    if pending.exists() or pending.is_symlink():
        raise CaptureError("A scanner adjustment is still marked pending. Stop feeding cards until the "
                           "operator verifies recovery.")
    if (library / catalogue_store.CATALOGUE_DB_FILE).is_file():
        with catalogue_lock(library):
            recover_import(library)


@scanner_session()
def scan_pages(folder: Path, resolution: int = DEFAULT_RESOLUTION, device: str | None = None,
               duplex: bool = True, driver_crop: bool = False, extra_options: tuple[str, ...] = (),
               scan_area_mm: tuple[float, float] | None = DEFAULT_SCAN_AREA_MM,
               on_process: Callable[[subprocess.Popen | None], None] | None = None,
               stop_event: threading.Event | None = None,
               on_pages: Callable[[int], None] | None = None, *, calibration: bool = False,
               calibration_cards: int = 1, pilot_cards: int = 0, operator_confirmed: bool | None = None,
               card_mode: str | None = None, card_speed: str = "default",
               card_options: card_driver.Options = card_driver.DEFAULT_OPTIONS, one_card: bool = False,
               before_start: Callable[[], None] | None = None, spool_fd: int | None = None) -> list[Path]:
    """Scan everything in the scanner's feeder into ``folder`` with SANE's ``scanimage``. Returns the pages.

    With ``duplex`` the pages alternate between fronts and backs. ``scan_area_mm`` is the width and
    height that is scanned; None scans the scanner's whole area. ``on_process`` and ``stop_event``
    enable cooperative cancellation (used by the web app), and ``on_pages`` is told how many
    pages the feeder has given so far, as they come. Calibration is bounded to one or ten duplex pairs.
    """
    def check_stop():
        if stop_event is not None and stop_event.is_set():
            raise CaptureError("Stopped before starting the feeder.")

    check_stop()
    if one_card and (calibration or pilot_cards or not duplex or extra_options):
        raise CaptureError("A targeted rescan requires one duplex card without additional scanner commands.")
    if type(pilot_cards) is not int or pilot_cards not in (0, *card_driver.PILOT_COUNTS):
        raise CaptureError("Choose 1, 3, 4, 5 or 10 loose cards for the pilot.")
    if pilot_cards:
        if (calibration or calibration_cards != 1 or card_mode or card_speed != "default" or card_options
                or resolution != 600 or not duplex or not card_driver.selected_device(device)
                or scan_area_mm != DEFAULT_SCAN_AREA_MM or driver_crop or extra_options):
            raise CaptureError("Select one Epson and the fixed duplex 600 dpi pilot profile.")
        calibration, card_mode, card_options = True, "overscan-end", card_driver.Options(detail=True)
    if (type(calibration_cards) is not int or calibration_cards not in card_driver.CALIBRATION_COUNTS
            or (calibration_cards != 1 and (not calibration or not card_driver.selected_device(device)))):
        raise CaptureError("Choose one or ten test cards and select an Epson for stack calibration")
    if calibration and (not duplex or driver_crop or extra_options):
        raise CaptureError("Calibration needs a duplex scan with no driver crop or extra options")
    if card_speed != "default" and (card_mode is None or card_speed not in card_driver.SPEEDS):
        raise CaptureError("Speed selection requires a card calibration preset")
    if not isinstance(card_options, card_driver.Options) or (card_options and card_mode is None):
        raise CaptureError("Capture options require the FF-680W card calibration driver")
    if card_mode is not None:
        if (not calibration or card_mode not in card_driver.MODES or resolution not in (300, 600)
                or scan_area_mm != DEFAULT_SCAN_AREA_MM or not card_driver.selected_device(device)):
            raise CaptureError("Use the FF-680W card driver only for a selected scanner and a card calibration preset")
        if not card_driver.PLUGIN.is_file():
            raise CaptureError("The private FF-680W card driver has not been built on this computer")
    if not 1 <= resolution <= MAX_FEEDER_RESOLUTION:
        raise CaptureError(f"The document feeder scans at 1 to {MAX_FEEDER_RESOLUTION} dpi")
    confirm_pass(operator_confirmed)
    if len(extra_options) > 1 or any(option != "--depth=8" for option in extra_options):
        raise CaptureError("Only --depth=8 is supported as an extra scanner option. No feed started.")
    if device is None:
        if not (calibration or one_card):
            # Auto-selection could choose scanimage. Check before probing for scanners.
            check_scanimage_output(folder)
        device = find_scanner()
    if not device or not device.strip():
        raise CaptureError("The card scanner was not found. Select the intended device or use --from_folder.")
    check_stop()
    # A page count alone cannot cap how many physical cards leave the tray.
    # Bound both USB and Wi-Fi passes to the helper that verifies the source.
    use_direct_libsane = calibration or one_card or _direct_wifi(device)
    if card_mode or use_direct_libsane:
        command = [
            sys.executable, "-m", "card_grading.sane_client", "scan", "--confirm-loose",
            "--device", device,
            "--output-dir", str(folder),
            "--source", "ADF Duplex" if duplex else "ADF Front",
            "--mode", "Color",
            "--resolution", str(resolution),
        ]
        if scan_area_mm:
            command += ["--width-mm", f"{scan_area_mm[0]:g}", "--height-mm", f"{scan_area_mm[1]:g}"]
        if driver_crop:
            command.append("--driver-crop")
        if one_card:
            command.append("--one-card")
        if calibration or one_card:
            command.append(f"--batch-count={2 * (pilot_cards or calibration_cards)}")
        if calibration:
            command.append("--calibration")
            if pilot_cards:
                command += ["--pilot-cards", str(pilot_cards)]
            elif calibration_cards != 1:
                command += ["--calibration-cards", str(calibration_cards)]
        if card_mode:
            command += ["--card-driver", card_mode]
            if card_speed != "default":
                command += ["--card-speed", card_speed]
            if card_options.detail:
                command.append("--card-detail")
            if card_options.double_feed != "default":
                command += ["--double-feed", card_options.double_feed]
        for opt in extra_options:
            command.append(f"--extra-option={opt}")
    else:
        check_scanimage_output(folder)
        # uncompressed TIFF: compressing PNGs takes scanimage longer than the scanner needs for a card
        command = ["scanimage", "--source", "ADF Duplex" if duplex else "ADF Front", "--mode", "Color",
                   "--resolution", str(resolution), "--format=tiff", f"--batch={folder / 'page_%04d.tif'}"]
        command[1:1] = ["--device-name", device]
        if scan_area_mm:
            command += ["-x", f"{scan_area_mm[0]:g}", "-y", f"{scan_area_mm[1]:g}"]
        if driver_crop:
            # let the scanner driver straighten each card and crop to it
            command += ["--adf-skew=yes", "--adf-crp=yes"]
        command += list(extra_options)

    extra_ips: list[str] = []
    if device and device.startswith("epsonds:net:"):
        extra_ips.append(device[len("epsonds:net:"):])
    use_epsonds_env = bool(device and device.startswith(PREFERRED_BACKENDS))
    env_ctx = _epsonds_sane_env(extra_ips=extra_ips) if use_epsonds_env else contextlib.nullcontext(None)

    global _ACTIVE_SCAN_COUNT
    with _SCAN_STATE_LOCK:
        if _ACTIVE_SCAN_COUNT:
            raise CaptureError("The scanner is busy. Check the active job before confirming another load.")
        _ACTIVE_SCAN_COUNT += 1
    try:
        with scanner_session() as fd, env_ctx as run_env:
            # If the app exits abruptly, the writer must keep both the scanner
            # and its unfinished pages locked until the writer itself exits.
            env_kwargs = {"pass_fds": (fd,) if spool_fd is None else (fd, spool_fd)}
            if card_mode or use_direct_libsane:
                env_kwargs["env"] = dict(os.environ if run_env is None else run_env) | {scanner_guard.FD_ENV: str(fd)}
            elif run_env is not None:
                env_kwargs["env"] = run_env
            check_stop()
            if before_start:
                before_start()
            check_stop()
            scanner_guard.claim_launch()
            check_stop()
            if on_process is None and stop_event is None and on_pages is None:
                result = subprocess.run(command, capture_output=True, text=True, check=False, **env_kwargs)
                returncode, stderr = result.returncode, result.stderr or ""
            else:
                proc = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **env_kwargs
                )
                try:
                    if on_process is not None:
                        on_process(proc)
                    seen, looked = 0, 0.0
                    while proc.poll() is None:
                        if on_pages is not None and time.monotonic() - looked >= 0.5:
                            # (the page that is being written counts: its card has left the feeder)
                            looked, pages_now = time.monotonic(), sum(1 for _ in folder.glob("page_*.tif"))
                            if pages_now != seen:
                                seen = pages_now
                                on_pages(seen)
                        if stop_event is not None and stop_event.is_set():
                            raise CaptureError(sane_client.scan_failure("Scan was stopped."))
                        time.sleep(0.1)
                    _, stderr = proc.communicate()
                    returncode = proc.returncode
                except BaseException:
                    # A progress callback can fail while this process is still
                    # writing. Do not inventory, retire or retry a live spool.
                    if proc.poll() is None:
                        with contextlib.suppress(ProcessLookupError):
                            proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                    raise
                finally:
                    if on_process is not None:
                        on_process(None)
    except FileNotFoundError as error:
        raise CaptureError(
            "scanimage was not found. Direct scanning needs SANE (the sane-backends package on Linux and macOS). "
            "Use photos or import existing files with --from_folder.") from error
    finally:
        with _SCAN_STATE_LOCK:
            _ACTIVE_SCAN_COUNT = max(0, _ACTIVE_SCAN_COUNT - 1)
    pages = sorted(folder.glob("page_*.tif"), key=_natural_key)
    if card_mode and returncode != 0:
        detail = stderr.strip() or f"The FF-680W card driver exited with status {returncode}"
        raise CaptureError(sane_client.scan_failure(detail))
    if not pages:
        # scanimage also ends with an error when the feeder runs empty, so only this case is a failure
        print(f"[scan] no pages returned (rc={returncode}): {stderr.strip()}", file=sys.stderr, flush=True)
        detail = f"The scanner returned no pages. scanimage said: {stderr.strip() or 'nothing'}"
        raise CaptureError(sane_client.scan_failure(detail))
    if returncode != 0 and not _is_normal_feeder_end(returncode, stderr):
        print(f"[scan] error after {len(pages)} page(s) (rc={returncode}): {stderr.strip()}",
              file=sys.stderr, flush=True)
        reason = stderr.strip() or f"process exited with status {returncode}"
        raise CaptureError(sane_client.scan_failure(f"Scanner error after {len(pages)} page(s): {reason}"))
    return pages


_held = threading.local()
_thread_locks_guard = threading.Lock()
_thread_locks: dict[str, threading.RLock] = {}


def _library_thread_lock(key: str) -> threading.RLock:
    with _thread_locks_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = _thread_locks[key] = threading.RLock()
        return lock


@contextlib.contextmanager
def catalogue_lock(library: Path):
    """Keep other programs (and other threads) from changing a library's catalogue meanwhile.

    Whatever reads the catalogue, changes it and writes it back does so inside this: the app, a
    scan and Identify may all be at work on the same library. A step that takes long reads the
    catalogue again inside it and adds its results to that, instead of holding it all the while.
    It may be entered again by the thread that is inside it.
    """
    held = getattr(_held, "libraries", None)
    if held is None:
        held = _held.libraries = {}
    key = str(Path(library).resolve())
    with _library_thread_lock(key):
        if held.get(key) or fcntl is None:
            held[key] = held.get(key, 0) + 1
            try:
                if held[key] == 1:
                    backup_publication.recover(Path(key))
                yield
            finally:
                held[key] -= 1
            return
        Path(library).mkdir(parents=True, exist_ok=True)
        with open(Path(library) / LOCK_FILE, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            held[key] = 1
            try:
                backup_publication.recover(Path(key))
                yield
            finally:
                held[key] = 0
                fcntl.flock(lock, fcntl.LOCK_UN)


def catalogue_exists(library: Path) -> bool:
    """Whether a library has a catalogue yet: ``cards.csv``, or the database ``cards.db`` alone."""
    return catalogue_store.catalogue_exists(library)


def read_catalogue(path: Path) -> tuple[list[str], list[dict]]:
    """The columns and rows of a catalogue; both empty when there is none yet.

    Backed by SQLite ``cards.db`` (WAL mode) with transparent auto-migration and external-edit
    detection against ``cards.csv``. Cells beyond the last column, which a spreadsheet may leave
    behind, are dropped.
    """
    return catalogue_store.read_catalogue(path, lock_fn=catalogue_lock)


def write_catalogue(path: Path, columns: list[str], rows: list[dict], publishing: bool = False) -> None:
    """Replace a catalogue atomically in SQLite ``cards.db`` and ``cards.csv``.

    Columns that rows have and the catalogue does not yet are added to it.
    """
    if publishing:
        # A folder import must never publish rows via a CSV rename before the DB commit.
        catalogue_store.commit_review(path.parent, lambda db: catalogue_store.mark_import(db, path, rows=rows),
                                      (columns, rows), publishing=True)
    else:
        catalogue_store.write_catalogue(path, columns, rows, lock_fn=catalogue_lock)


def keep_original(library: Path, file: str) -> None:
    """Keep a copy of an image of the library as it was scanned, before it is changed.

    Turning an image saves it again, which costs a little of its detail every time. The first
    time, the image goes to ``<library>/originals`` under the same batch and name, and that copy
    is never written to again.
    """
    kept = library / ORIGINALS_DIR / Path(file).relative_to("images")
    if not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True)
        # copied beside itself first: a copy that was cut short (a full disk) must not pass for the original
        temporary = kept.with_name(kept.name + ".tmp")
        try:
            shutil.copy2(library / file, temporary)
            os.replace(temporary, kept)
        finally:
            temporary.unlink(missing_ok=True)


def check_batch_name(batch: str) -> None:
    """Batch names become folder and file names, so they are kept simple."""
    # Card IDs also contain the hyphen and position. Leave room in the app's 128-character ID.
    if len(batch) > 120:
        raise CaptureError("Use at most 120 characters for a batch name")
    if ".." in batch:
        raise CaptureError("Use single dots in a batch name")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", batch):
        raise CaptureError("A batch name may only hold letters, digits, dots, dashes and underscores")


def existing_batch(library: Path, batch: str, rows: list[dict]) -> str:
    """The batch of the library that ``batch`` names: "Box01" is the batch "box01" when there is one.

    On a disk that does not tell capitals from small letters (a Mac's), a batch that differs from
    an earlier one only in that would share its folder and overwrite its first images.
    """
    names = {row.get("batch") or "" for row in rows}
    for folder in ("images", ORIGINALS_DIR):
        if (library / folder).is_dir():
            names |= {path.name for path in (library / folder).iterdir() if path.is_dir()}
    if batch in names:
        return batch
    return next((name for name in sorted(names) if name.lower() == batch.lower()), batch)


def _next_position(library: Path, batch: str, rows: list[dict]) -> int:
    """The position of the next card of a batch: after its last card, and after every image that bears its name.

    Images may be left of cards that are no longer in the catalogue; a new card must not take their
    names, or it would overwrite them and take their kept originals for its own.
    """
    taken = [0]
    for row in rows:
        if row.get("batch") == batch and str(row.get("position") or "").strip().isdigit():
            taken.append(int(row["position"]))
    name = re.compile(re.escape(batch) + r"-(\d+)_", re.IGNORECASE)
    # Deleted scans may be restored to their original positions, even after the next load.
    reserved = catalogue_store.review_data(library, "SELECT card_id FROM activity_cards WHERE seq IN "
                                           "(SELECT seq FROM activity WHERE kind='delete' AND undone_by='')")
    taken.extend(int(m.group(1)) for (cid,) in reserved if (m := name.fullmatch(cid + "_")))
    for folder in ("images", ORIGINALS_DIR):
        if (library / folder / batch).is_dir():
            taken += [int(match.group(1)) for path in (library / folder / batch).iterdir()
                      if (match := name.match(path.name))]
    return max(taken) + 1


def _colour_count(small: Image.Image) -> int:
    """Count common colours after removing fine print with a per-channel median."""
    # medianBlur extends the nearest edge pixel, as Pillow's median filter does.
    smooth = cv2.medianBlur(np.asarray(small), SIDE_TYPE_SIZE)
    steps = SIDE_COLOUR_STEPS
    red, green, blue = (smooth.astype(np.int16) * steps // 256).transpose(2, 0, 1)
    box = (red * steps + green) * steps + blue
    boxes = np.bincount(box.ravel(), minlength=steps ** 3)
    return int((boxes >= SIDE_COLOUR_SHARE * boxes.sum()).sum())


def picture_score(image: Image.Image) -> float:
    """How much an image looks like the front of a card rather than its back.

    The front shows a photograph: many colours and hues, and little fine detail. The back is print:
    one or two inks on the bare card, and a lot of small type. The score is the variety of the hues
    of the coloured pixels (their entropy in bits), plus the share of them that is not of the two
    most common hues, plus the number of colours (as its logarithm), less the amount of fine
    detail. Only the difference between the two sides of a card says something.
    """
    if image.mode != "RGB":
        image = image.convert("RGB")
    small = image.copy()
    small.thumbnail((SIDE_COLOUR_SIZE, SIDE_COLOUR_SIZE))
    colours = _colour_count(small)
    hue, saturation, value = (np.asarray(band, dtype=int) for band in small.convert("HSV").split())
    coloured = (saturation > SIDE_MIN_COLOUR) & (value > SIDE_MIN_COLOUR)
    counts = np.bincount(hue[coloured] * SIDE_HUES // 256, minlength=SIDE_HUES)
    total = max(1, counts.sum())
    shares = counts[counts > 0] / total
    variety = float(-(shares * np.log2(shares)).sum())
    other_hues = 1 - np.sort(counts)[-2:].sum() / total if counts.sum() else 0.0

    grey = image.convert("L")
    grey.thumbnail((SIDE_DETAIL_SIZE, SIDE_DETAIL_SIZE))
    blurred = grey.filter(ImageFilter.GaussianBlur(SIDE_DETAIL_BLUR))
    detail = float(np.abs(np.asarray(grey, dtype=float) - np.asarray(blurred, dtype=float)).mean())
    return (variety + SIDE_OTHER_HUES_WEIGHT * float(other_hues) + SIDE_COLOURS_WEIGHT * float(np.log2(colours + 1))
            - SIDE_DETAIL_WEIGHT * detail)


def backs_first(margins: list[float | None]) -> list[bool]:
    """For every card of a feeder load: whether its first image is its back.

    ``margins`` holds, per card, how much more its second image looks like a front than its first
    (the difference of their ``picture_score``), or ``None`` for a card with one image. Every card
    is told by itself. Only a card whose sides do not clearly differ, as a checklist's, is taken
    to lie as most cards of the load do.
    """
    clear = [margin > 0 for margin in margins if margin is not None and abs(margin) >= SIDE_CLEAR_MARGIN]
    most = sum(clear) * 2 > len(clear)
    return [margin is not None and (margin > 0 if abs(margin) >= SIDE_CLEAR_MARGIN else most) for margin in margins]


def render_turn(source: Path | io.BytesIO, destination: Path | io.BytesIO, clockwise: int) -> Image.Image:
    """Keep the input format for an in-memory turn and preserve JPEG feed and density metadata."""
    with Image.open(source) as image:
        image_format = image.format if isinstance(destination, io.BytesIO) else None
        dpi = image.info.get("dpi")
        turned = scans.rotated_card(image, clockwise)
    turned.save(destination, format=image_format, quality=95, comment=turned.info.get("comment", b""),
                **({"dpi": dpi} if dpi else {}))
    return turned


def rotate_saved(path: Path, clockwise: int) -> Image.Image:
    """Rotate an existing card JPEG after the caller has kept the original."""
    return render_turn(path, path, clockwise)


def _turn_upside_down(library: Path, file: str) -> None:
    """Turn an image of the library by 180 degrees. The image as it was is kept (see ``keep_original``)."""
    keep_original(library, file)
    rotate_saved(library / file, 180)


def swap_sides(library: Path, row: dict) -> None:
    """Make the back image of a card its front image and the other way round.

    The files change names, so nothing of the images is lost; the copies in ``originals`` change
    names with them.
    """
    if not (row.get("front_file") and row.get("back_file")):
        raise CaptureError(f"Card {row.get('card_id')} has no two images to swap")
    files = [Path(row[f"{side}_file"]) for side in ("front", "back")]
    originals = [library / ORIGINALS_DIR / file.relative_to("images") for file in files]
    pairs = [[library / file for file in files], originals]
    spares = [front.with_name(front.name + ".swap") for front, _ in pairs]
    # A spare file is left of a swap that was interrupted (the app was closed, the disk was full).
    # That swap is finished and not begun again: the pairs before it have been swapped already
    interrupted = next((i for i, spare in enumerate(spares) if spare.is_file()), None)
    if interrupted is None:
        for side, path in zip(("front", "back"), pairs[0], strict=True):
            scanner_evidence.require_crop(library, row, side)
            if not scanner_evidence.file_stamp(path):
                raise CaptureError(f"Restore the saved {side} image before swapping sides.")
    for i, ((front, back), spare) in enumerate(zip(pairs, spares, strict=True)):
        if interrupted is not None and i < interrupted:
            continue
        if interrupted == i:
            if back.is_file() and not front.is_file():
                os.replace(back, front)
            os.replace(spare, back)
        else:
            if front.is_file():
                os.replace(front, spare)
            if back.is_file():
                os.replace(back, front)
            if spare.is_file():
                os.replace(spare, back)
        for path in (front, back):
            if path.is_file():
                os.utime(path)   # so that what shows the images sees that they changed
    # Source pages are immutable and numbered in import order. Only the
    # references change when a reader or collector corrects the sides.
    for field in ("original", "input_sha256", "page_pixels", "crop_sha256", "backing", "backing_sha256"):
        front, back = "front_" + field, "back_" + field
        if row.get(front) or row.get(back):
            row[front], row[back] = row.get(back, ""), row.get(front, "")


def fix_sides(library: Path, rows: list[dict], swapped: list[dict] | None = None,
              *, owners: list[dict] | None = None) -> list[dict]:
    """Put the cards of a catalogue whose images are the wrong way round right. Returns their rows.

    The rows are added to ``swapped`` as their files change, so that whoever calls this knows
    which cards were changed when it fails halfway.

    Cards that were added before the sides were told apart (their ``sides`` column is empty) are
    looked at, one feeder load at a time, as ``import_cards`` looks at new cards. The front of a
    card that was the wrong way round is turned upside down, as the fronts of a load are when it
    is scanned.
    """
    loads: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if not row.get(SIDES_COLUMN):
            loads.setdefault(load_key(row), []).append(row)
    swapped = [] if swapped is None else swapped
    for load in loads.values():
        margins: list[float | None] = []
        for row in load:
            files = [library / row[f"{side}_file"] if row.get(f"{side}_file") else None for side in ("front", "back")]
            margin = None
            if all(file is not None and file.is_file() for file in files):
                try:
                    with Image.open(files[0]) as front, Image.open(files[1]) as back:
                        margin = picture_score(back) - picture_score(front)
                except OSError:
                    pass   # an image that cannot be read: the card is left as it is
            margins.append(margin)
        for row, back_first in zip(load, backs_first(margins), strict=True):
            if back_first:
                from card_grading import activity

                activity.require_editable(library, activity.image_paths([row]), rows if owners is None else owners)
                page_history.remember(library, row)
                swap_sides(library, row)
                swapped.append(row)
                row[SIDES_COLUMN] = SIDES_CHECKED
                scanner_evidence.require_crop(library, row, "front")
                _turn_upside_down(library, row["front_file"])
                scanner_evidence.record_crop(library, row, "front")
            row[SIDES_COLUMN] = SIDES_CHECKED
    return swapped


def _two_alike(scores: list[tuple[float | None, float | None]]) -> dict[int, bool]:
    """The pairs of a load that are two fronts (True) or two backs (False), going by the sides of its other cards."""
    told = [pair for pair in scores if None not in pair and abs(pair[0] - pair[1]) >= SIDE_CLEAR_MARGIN]
    if len(told) < 3:
        return {}
    front, back = (float(np.median([side(pair) for pair in told])) for side in (max, min))
    if front - back < 2 * SIDE_CLEAR_MARGIN:
        return {}
    middle = (front + back) / 2
    return {index: pair[0] > middle for index, pair in enumerate(scores)
            if None not in pair and (pair[0] > middle) == (pair[1] > middle)
            and abs(pair[0] - pair[1]) < (front - back) / 2}


def _mispaired_from(scores: list[tuple[float | None, float | None]], *, odd: bool = True) -> int | None:
    """The first card of a load whose front and back may be of different cards because a page is missing, or None.

    ``scores`` are the ``picture_score`` of the two pages of every card. When a page is missing in the
    middle of a load, every card after it is paired with a side of its neighbour, and those cards look as if
    they lay the other way up than the cards before (see ``backs_first``). Where that begins, the last page of a
    load, which is alone, is the other side than the first pages of the cards.

    With ``odd`` false the load has a second page to every card: none is missing, or two are. A complete load
    may have cards that lie the other way, one or a whole pile, and nothing is said of that. When two
    pages are missing, a pair of two fronts or of two backs mostly stands where the cards begin to look turned:
    then all of the load is in doubt. (Two that leave no such pair behind cannot be told from a pile that was turned.)
    """
    alike = _two_alike(scores)
    ways = [(index, pair[1] > pair[0]) for index, pair in enumerate(scores)
            if None not in pair and abs(pair[1] - pair[0]) >= SIDE_CLEAR_MARGIN and index not in alike]
    turns = [(last, first, way) for (last, before), (first, way) in itertools.pairwise(ways) if way != before]
    if not odd:
        # the missing back of a card leaves its front with the next one's, and the backs come first from there on
        return 0 if any(alike.get(index) is way for last, first, way in turns
                        for index in range(last + 1, first)) else None


    def doubtful(last: int, first: int) -> int:
        # The cards between the last one that lies as the first and the one that does not are in doubt too. With none
        # between them, that last one may itself be two fronts that happen to differ as a front and a back do
        return last + 1 if first > last + 1 else last

    if turns:
        return doubtful(*turns[0][:2])
    if ways and scores[-1][0] is not None and scores[-1][1] is None:
        pairs = [pair for pair in scores[:-1] if None not in pair]
        front, back = (abs(scores[-1][0] - float(np.mean([side(pair) for pair in pairs]))) for side in (max, min))
        back_first = ways[0][1]
        if back_first and back + SIDE_CLEAR_MARGIN <= front:
            return 0    # the first page of the load is missing
        if (front if back_first else back) + SIDE_CLEAR_MARGIN <= (back if back_first else front):
            return doubtful(ways[-1][0], len(scores) - 1)
    return None


def _keep_page(library: Path, page: CroppedPage, row: dict, side: str, publish) -> None:
    """An unreadable page still belongs to this card. Keep exactly the bytes seen before review."""
    directory = library / FAILED_SCANS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    source = page.source
    if not source or not scanner_evidence.matches(source, page.input_sha256):
        raise CaptureError("A damaged page changed during review. Keep the original files and retry.")
    name = f"{row['card_id']}_{side}"
    target = directory / (name + source.suffix.lower())
    if target.exists() or target.is_symlink():
        target = directory / f"{name}_{uuid.uuid4().hex}{source.suffix.lower()}"
    publish(source, target, page.input_sha256)
    row[side + "_fragment"] = target.relative_to(library).as_posix()
    row[side + "_fragment_sha256"] = page.input_sha256


FAILED_META_FILE = scanner_evidence.FAILED_META_FILE
# In the folder of a scan for as long as it runs, and locked: without the lock, what is there was left behind
RUNNING_SCAN_FILE = ".scanning"
# How many pages of a load are cropped at a time. Cropping is what a scan still has to do once the feeder
# is empty, and it leaves the interpreter free for most of its work, so several pages go at once
CROP_WORKERS = max(1, min(4, os.cpu_count() or 1))


def _save_failed_meta(library: Path, folder_name: str, meta: dict | None) -> None:
    """Record scan metadata (dpi, turned_sides, single_sided) for a saved ``failed_scans`` load; None forgets it."""
    path = library / FAILED_META_FILE
    with catalogue_lock(library):
        stored = scanner_evidence.read_object(path) if path.exists() else {}
        stored.pop(folder_name, None)
        if meta is not None:
            stored[folder_name] = meta
        if stored:
            scanner_evidence.atomic_json(path, stored)
        else:
            path.unlink(missing_ok=True)


def _load_id_of(folder: Path) -> str:
    """Legacy spools have only their original folder name to identify them."""
    return uuid.uuid5(uuid.NAMESPACE_URL, folder.name).hex


SET_ASIDE = Path(ORIGINALS_DIR) / "set-aside"


def set_aside_saved_scan(library: Path, folder: Path, meta: dict, revision: str) -> None:
    """Remove an operator-selected load from the queue without deleting its only copy."""
    with catalogue_lock(library):
        if (folder.is_symlink() or folder.resolve().parent != library.resolve() / FAILED_SCANS_DIR
                or not is_saved_scan(folder)
                or not scanner_evidence.same_settings(meta, _load_failed_meta(library, folder))
                or scanner_evidence.saved_revision(library, folder, meta) != revision):
            raise CaptureError("The saved scan changed. Check the pages before setting them aside.")
        root = library / SET_ASIDE
        if root.resolve() != library.resolve() / SET_ASIDE:
            raise CaptureError("Keep the set-aside pages in this library.")
        target = root / uuid.uuid4().hex
        target.mkdir(parents=True)
        scanner_evidence.atomic_json(target / "recovery.json", {
            "version": 1, "name": folder.name, "revision": revision, "settings": meta,
        })
        # Any failure before this one rename leaves every page in the queue.
        folder.rename(target / "pages")
        _save_failed_meta(library, folder.name, None)


def retained_folders(library: Path) -> list[Path]:
    """Whole transfers in Originals. Ordinary card images may also use a batch called set-aside."""
    root = library / SET_ASIDE
    if root.resolve() != library.resolve() / SET_ASIDE:
        raise CaptureError("Keep the set-aside pages in this library.")
    entries = []
    for entry in root.glob("*"):
        if not re.fullmatch("[a-f0-9]{32}", entry.name):
            continue
        if entry.is_symlink() or (entry / "pages").is_symlink():
            raise CaptureError("Check the original set-aside folder. Linked pages cannot be restored.")
        if (entry / "pages").is_dir():
            entries.append(entry)
    return entries


def _retained_receipt(library: Path, entry: Path) -> dict:
    """Check every retained file against the decision, including the original folder name and settings."""
    info = scanner_evidence.read_object(entry / "recovery.json")
    name, meta = info.get("name"), info.get("settings")
    if (not isinstance(name, str) or not name or name != name.strip() or name.startswith(".")
            or Path(name).name != name or "\\" in name or not isinstance(meta, dict)
            or type(info.get("version")) is not int or info["version"] != 1
            or set(info) != {"version", "name", "revision", "settings"}):
        raise CaptureError("Check the set-aside load receipt in Originals.")
    source = entry / "pages"
    if "load_id" not in meta:
        _legacy_scan_settings(meta)
    if (not is_saved_scan(source) or ("load_id" in meta) != (source / scanner_evidence.ACQUISITION).is_file()
            or scanner_evidence.saved_revision(library, source, meta, original_name=name) != info["revision"]):
        raise CaptureError("The retained pages or receipt changed. Keep the files in Originals for review.")
    return info


def set_aside_scans(library: Path) -> list[dict]:
    """List recoverable items separately. They do not represent any new pass or catalogue row."""
    try:
        entries = retained_folders(library)
    except (CaptureError, OSError, ValueError):
        return [{"name": "Set-aside folder", "review_required": True}]
    result = []
    for entry in entries:
        try:
            info = _retained_receipt(library, entry)
            result.append({"name": info["name"], "id": entry.name, "revision": info["revision"],
                           "pages": scanner_evidence.page_count(entry / "pages")})
        except (CaptureError, OSError, ValueError):
            result.append({"name": entry.name, "review_required": True})
    return sorted(result, key=lambda row: (row["name"], row.get("id", "")), reverse=True)


def restore_saved_scan(library: Path, key: str, revision: str) -> str:
    """Return a verified set-aside load to the file queue. Never import it or touch the scanner."""
    with catalogue_lock(library):
        entry = next((p for p in retained_folders(library) if p.name == key), None)
        if entry is None:
            raise CaptureError("The set-aside load is no longer available. Refresh the saved pages.")
        info = _retained_receipt(library, entry)
        if info["revision"] != revision:
            raise CaptureError("The set-aside load changed. Refresh the saved pages.")
        target = library / FAILED_SCANS_DIR / info["name"]
        if target.parent.is_symlink() or target.is_symlink() or target.exists():
            raise CaptureError("A saved load already uses that name. Check both copies before continuing.")
        path = library / FAILED_META_FILE
        stored = scanner_evidence.read_object(path) if path.exists() or path.is_symlink() else {}
        if target.name in stored and not scanner_evidence.same_settings(stored[target.name], info["settings"]):
            raise CaptureError("The recorded settings have changed. Keep both copies for review.")
        target.parent.mkdir(exist_ok=True)
        # Write any legacy settings first. A crash on either side of the rename leaves
        # one complete directory. A leftover receipt by itself never requeues pages.
        if info["settings"]:
            _save_failed_meta(library, target.name, info["settings"])
        (entry / "pages").rename(target)
        return target.name


def _spool_snapshot(folder: Path) -> tuple[tuple, dict]:
    """Only these regular files in this directory may be retired once verified."""
    if folder.is_symlink():
        raise CaptureError("Cannot retire a linked saved scan.")
    info = folder.lstat()
    files = {p.name: scanner_evidence.file_stamp(p) for p in folder.iterdir()}
    if not all(files.values()):
        raise CaptureError("Unexpected files in the saved scan. Keep all pages for review.")
    return (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0)), files


def discard_saved_scan(library: Path, folder: Path, expected: tuple | None = None) -> None:
    """Remove the pages of a scan in ``failed_scans``, and what was noted of it."""
    # out of sight first: what is left of a folder that is half removed would pass for a scan with other pages
    if folder.is_symlink() or folder.resolve().parent != library.resolve() / FAILED_SCANS_DIR:
        raise CaptureError("Cannot discard files outside this library's saved scans.")
    current = _spool_snapshot(folder)
    if expected is not None and current != expected:
        raise CaptureError("The saved scan changed during retirement. Keep the new files for review.")
    removed = folder.with_name(f".{folder.name}-{uuid.uuid4().hex}")
    folder.rename(removed)
    try:
        if _spool_snapshot(removed) != current:
            raise CaptureError("The saved scan was replaced during retirement. Keep both copies.")
    except (CaptureError, OSError):
        # A different folder may have arrived even between the final check and rename.
        if not folder.exists() and not folder.is_symlink():
            removed.rename(folder)
        else:
            removed.rename(folder.with_name(f"review-{uuid.uuid4().hex}"))
        raise
    # Never recursively remove new files that arrived after the verified inventory.
    try:
        for name, stamp in current[1].items():
            page = removed / name
            if scanner_evidence.file_stamp(page) != stamp:
                raise CaptureError(f"The saved scan changed during retirement. Keep the files in {removed}.")
            page.unlink()
        removed.rmdir()
    except (CaptureError, OSError) as error:
        # An open directory handle can still deliver bytes after the rename. Preserve them
        # outside the queue so a partially retired load cannot be offered for pairing.
        keep = library / ORIGINALS_DIR / "interrupted-removals"
        if (keep.resolve() != library.resolve() / ORIGINALS_DIR / keep.name
                or removed.is_symlink() or not removed.is_dir()):
            raise
        keep.mkdir(parents=True, exist_ok=True)
        retained = removed.rename(keep / removed.name[1:])
        raise CaptureError(f"Retirement interrupted. Review the retained files in {retained}.") from error
    # A previous version used a leading dot as its deletion marker. Only
    # finish those removals when every remaining item belongs to that scan.
    for old in folder.parent.glob(".*"):
        if (not old.is_symlink() and old.is_dir()
                and re.fullmatch(r"\.[a-zA-Z0-9][a-zA-Z0-9_.-]*-\d{8}-\d{6}(?:-\d{6})?(?:-[a-f0-9]{32})?", old.name)
                and all(scanner_evidence.PAGE.fullmatch(p.name) and p.is_file() for p in old.iterdir())):
            # The old naming convention alone cannot prove every page was abandoned.
            # Keep those bytes outside the recovery queue, never erase an unrelated folder.
            legacy = library / ORIGINALS_DIR / "interrupted-removals"
            if legacy.resolve() == library.resolve() / ORIGINALS_DIR / legacy.name:
                legacy.mkdir(parents=True, exist_ok=True)
                old.rename(legacy / f"{old.name[1:]}-{uuid.uuid4().hex}")
    with contextlib.suppress(OSError):
        folder.parent.rmdir()   # (when it was the only one)
    _save_failed_meta(library, folder.name, None)


@contextlib.contextmanager
def _running_scan(folder: Path):
    """Give the scanner worker the same open file description as the parent."""
    marker = folder / RUNNING_SCAN_FILE
    held = marker.open("x")
    opened = os.fstat(held.fileno())
    try:
        with held:
            if fcntl is not None:
                fcntl.flock(held, fcntl.LOCK_EX)
            yield held.fileno()
    finally:
        if (scanner_evidence.file_stamp(marker)[:2] == (opened.st_dev, opened.st_ino)
                and is_saved_scan(folder)):
            marker.unlink(missing_ok=True)


def is_saved_scan(folder: Path) -> bool:
    """Whether a folder of ``failed_scans`` is a scan to retry: not one that still runs, or that is being removed."""
    if folder.name.startswith("."):
        return False
    try:
        with open(folder / RUNNING_SCAN_FILE) as marker:
            if fcntl is not None:
                fcntl.flock(marker, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except FileNotFoundError:
        return True
    except OSError:   # active writer or unreadable lease
        return False
    return True


def failed_batch(name: str) -> str:
    """Saved loads now include microseconds, so rapid retries never share a directory."""
    return re.sub(r"-\d{8}-\d{6}(?:-\d{6})?$", "", name)


def saved_targets(library: Path, rows: list[dict]) -> set[str]:
    """A stopped load awaiting recovery can already contain the requested rescan."""
    saved = []
    for folder in library.glob(f"{FAILED_SCANS_DIR}/*"):
        try:
            if folder.is_symlink() or not folder.is_dir() or not is_saved_scan(folder):
                continue
            meta = _load_failed_meta(library, folder)
            if meta.get("rescan_target") and any(scanner_evidence.page_inventory(folder)):
                saved.append(meta)
        except (OSError, CaptureError):
            continue  # An unreadable receipt cannot establish which physical card is here.
    return duplicates.waiting_targets(rows, saved)


def _load_failed_meta(library: Path, folder: Path) -> dict:
    """Follow a portable receipt first. Only legacy saved scans use a folder name for lookup."""
    saved = folder.resolve().parent == library.resolve() / FAILED_SCANS_DIR
    meta = scanner_evidence.acquisition_settings(library, folder)
    if not saved and not meta:
        return {}
    if folder.is_symlink():
        raise CaptureError("Select the original scan folder. Links cannot identify a saved scan.")
    if meta:
        check_batch_name(meta["batch"])
        original = library / FAILED_SCANS_DIR / meta["spool"]
        if original != folder and original.is_dir() and not is_saved_scan(original):
            raise CaptureError("This acquisition is still in progress. Wait for the saved pages.")
        return meta
    path = library / FAILED_META_FILE
    stored = scanner_evidence.read_object(path) if path.exists() or path.is_symlink() else {}
    return _legacy_scan_settings(stored.get(folder.name, {}))


def _rescan_settings(meta: dict) -> dict | None:
    selected = {k: meta[k] for k in scanner_evidence.RESCAN_FIELDS if k in meta}
    if selected and (selected.get("second_look") != duplicates.SECOND_LOOK_WAITING
                     or any(not isinstance(value, str) for value in selected.values())):
        raise CaptureError("Unexpected rescan settings. Check the original selection.")
    return selected or None


def _legacy_scan_settings(value: dict) -> dict:
    if (not isinstance(value, dict)
            or set(value) - {*scanner_evidence.CAPTURE_FIELDS, *scanner_evidence.RESCAN_FIELDS, "request_id"}
            or ("request_id" in value and not isinstance(value["request_id"], str))
            or ("single_sided" in value and type(value["single_sided"]) is not bool)
            or ("dpi" in value and (type(value["dpi"]) is not int or not 1 <= value["dpi"] <= MAX_FEEDER_RESOLUTION))
            or ("pilot_cards" in value and (type(value["pilot_cards"]) is not int
                                            or value["pilot_cards"] not in card_driver.PILOT_COUNTS))
            or ("turned_sides" in value and value["turned_sides"] not in ([], ["front"], ["back"]))):
        raise CaptureError("The saved scan metadata is unreadable. Keep the pages for review.")
    return value


def _recovery_intent(library: Path, folder: Path, *, saved: bool, numbered: bool) -> tuple[str, dict, bool]:
    """Return the archive key, settings and whether the library confirms this specific physical pass."""
    meta = _load_failed_meta(library, folder)
    if "load_id" in meta:
        return meta["load_id"], meta, True
    if saved:
        key = _load_id_of(folder)
    elif numbered and (folder / "manifest.json").is_file():
        # A pre-portable archive carries an ID. Only a matching local receipt establishes a confirmed pass.
        original = scanner_evidence.read_object(folder / "manifest.json")
        key, meta = original.get("load_id"), original.get("settings")
    else:
        return "", {}, False
    intent = scanner_evidence.intent_path(library, key)
    if intent.exists() or intent.is_symlink():
        if not scanner_evidence.same_settings(scanner_evidence.read_object(intent), meta):
            raise CaptureError("This saved scan lost its settings or they changed. Check the original load receipt.")
        return key, _legacy_scan_settings(meta), True
    if not saved:
        return "", {}, False
    if any(k in meta for k in scanner_evidence.RESCAN_FIELDS):
        raise CaptureError("Cannot restore a rescan target without its original confirmation in this library.")
    return key, meta, False


def import_cards(card_scans: list[CardScan], library: Path, batch: str, dpi: float | None = None,
                 turned_sides: tuple[str, ...] = (), odd_pages: bool = False,
                 stop_event: threading.Event | None = None,
                 on_progress: Callable[[int, int, str], None] | None = None, *, upload_id: str = "",
                 preserve_sides: bool = False, rescan: dict | None = None, photo: bool = False,
                 on_check: Callable | None = None, by_order: bool = False, load_id: str = "",
                 protected: bool = False, transfer: scanner_evidence.Load | None = None,
                 upload_sha256: str | None = None, receipt: ImportSession | None = None) -> list[dict]:
    """Add scanned cards to a library. Returns the catalogue rows that were added.

    ``dpi`` is the resolution of images that do not state their own. The sides in ``turned_sides``
    ("front", "back") are turned by 180 degrees once they are cropped to the card.

    The feeder may be loaded face up or down (see ``backs_first``). Pass ``preserve_sides``
    to keep the order and orientation of explicitly paired photos. A page that cannot be read (a jam cuts the last one
    short) costs its card that side, not the load. ``odd_pages`` says that the load has an odd
    number of pages although its cards have two sides: a page is missing (see ``_mispaired_from``).
    ``by_order`` says that nothing but the order of the files tells which are of one card, so that two pages
    may be missing without a trace. (The scanner's feeder always gives both sides of a card.)
    ``load_id`` names a load that may have been added before: then nothing is, and there are no rows.
    ``protected`` declares that all the images show cards through plastic. Otherwise a nested
    outline on either face protects just that pair.

    A batch that is typed with other capitals than an earlier one is that batch (see
    ``existing_batch``): the rows say which batch the cards went into.
    """
    check_batch_name(batch)
    if not card_scans:
        raise CaptureError("No cards to import")
    session = receipt or ImportSession(library, "pages", card_scans[0].front.parent)
    with tempfile.TemporaryDirectory(prefix="card_grading_crops_") as crops:
        rows = _import_cards(card_scans, library, batch, dpi, turned_sides, odd_pages, stop_event, on_progress,
                             Path(crops), upload_id, preserve_sides, rescan, photo, on_check, by_order, load_id,
                             protected, transfer, upload_sha256, session)
    if receipt is None:
        with catalogue_lock(library):
            session.acknowledge()
    return rows


def turn_as_held(image: Image.Image) -> None:
    """Turn a picture the way the camera was held, which is noted beside it. A note that is damaged says nothing."""
    with contextlib.suppress(SyntaxError, TypeError, ValueError, KeyError, AttributeError, struct.error):
        ImageOps.exif_transpose(image, in_place=True)


class _PageProbe(NamedTuple):
    width: int
    height: int
    turns: int
    row_digest: bytes


class PrefixPage(NamedTuple):
    """Use the staged path at import, or the current pair's immutable upload bytes during preflight."""

    source: Path | bytes
    probes: tuple[_PageProbe, ...]
    input_sha256: str = ""

    def verify(self) -> None:
        if isinstance(self.source, Path) and not scanner_evidence.matches(self.source, self.input_sha256):
            raise CaptureError("An original image changed. Check the pages before pairing.")


class CroppedPage(NamedTuple):
    path: Path | None
    note: str
    dpi_or_source: float | Path | None
    score: float | None
    size: str
    feed_edge: str
    outer_ink: str
    source: Path | None = None
    protected: bool = False
    source_stamp: tuple = ()
    input_sha256: str = ""
    thumbnail: bytes = b""
    warnings: tuple[str, ...] = ()
    surround: dict | None = None
    pairing: str = ""
    camera: bool = False
    prefix_probes: tuple[_PageProbe, ...] = ()


def known_pairs(rows: list[dict], *, include_disputed: bool = False) -> dict[str, set[str]]:
    """Exact source bytes can refute a proposed pair across old loads, never establish a physical copy."""
    result: dict[str, set[str]] = {}
    for row in rows:
        a, b = (row.get(side + "_input_sha256") for side in ("front", "back"))
        if a and b and (include_disputed or not pair_flagged(row)):
            result.setdefault(a, set()).add(b)
            result.setdefault(b, set()).add(a)
    return result


def conflicting_pairs(loaded: list[list[CroppedPage | None]], rows: list[dict]) -> set[int]:
    """One exact scanner page with different partners needs review, even within the same load.

    The order of the sides is irrelevant. Repeated *complete* pairs still represent
    separate acquisitions until an operator identifies the physical copies.
    """
    return conflicting_hashes([(a.input_sha256 if a else "", b.input_sha256 if b else "") for a, b in loaded], rows)


def conflicting_hashes(pairs: list[tuple[str, str]], rows: list[dict]) -> set[int]:
    """Use the same pairing veto at preview, review and final publication."""
    partners = known_pairs(rows, include_disputed=True)
    candidates = {i: (a, b) for i, (a, b) in enumerate(pairs) if a and b}
    for a, b in candidates.values():
        partners.setdefault(a, set()).add(b)
        partners.setdefault(b, set()).add(a)
    return {index for index, pair in candidates.items() if any(len(partners[face]) > 1 for face in pair)}


def folder_conflicts(library, loaded, rows, mispaired):
    """A run held for a missing page cannot establish contradictory partners for earlier, intact pairs."""
    return page_identity.incoming(library, loaded[:mispaired], rows)


REUSED_PAGE = "A scanner page has different partners. Check both faces against the physical cards."
REPEATED_PREFIX = "The shorter scan repeats the same face. Check the duplex pair."


def _page_rows(image: Image.Image, turns: int, start: int, stop: int) -> bytes:
    """Read rows as if rotated by quarter turns, without rotating the full page."""
    w, h = image.size
    box = ((0, start, w, stop), (w - stop, 0, w - start, h),
           (0, h - stop, w, h - start), (start, 0, stop, h))[turns]
    strip = image.crop(box)
    if turns:
        strip = strip.rotate(turns * 90, expand=True)
    return (strip if strip.mode == "RGB" else strip.convert("RGB")).tobytes()


def prefix_probes(image: Image.Image, thumb: Image.Image | None = None) -> tuple[_PageProbe, ...]:
    """An interior scanline shared by possible shorter exports. A match alone proves nothing."""
    if min(image.size) < boundary.MIN_SIDE or max(image.size) > card_driver.MAX_EDGE:
        return ()
    # Blank backing or a common header cannot establish a repeated face.
    if thumb is None:
        thumb = image.resize((48, 48), Image.Resampling.BOX).convert("RGB")
    if max(hi - lo for lo, hi in thumb.crop((12, 12, 36, 36)).getextrema()) < BACKING_MIN_CONTRAST:
        return ()
    probes = []
    for turns in range(4):
        width, height = image.size[::-1] if turns % 2 else image.size
        # Ignore narrow fragments that could contain only a scanner header.
        if height >= width // 2:
            row = width // 4  # Independent of the number of trailing rows retained.
            sample = _page_rows(image, turns, row, row + 1)
            probes.append(_PageProbe(width, height, turns, hashlib.sha256(sample).digest()))
    return tuple(probes)


def _prefix_digest(page: PrefixPage, turns: int, height: int) -> bytes:
    """Only re-open strong candidates. Decode one original at a time, in its original axes."""
    page.verify()
    digest = hashlib.sha256()
    try:
        with Image.open(io.BytesIO(page.source) if isinstance(page.source, bytes) else page.source) as image:
            image.load()
            for start in range(0, height, 128):
                digest.update(_page_rows(image, turns, start, min(start + 128, height)))
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise CaptureError("Could not recheck the original images before pairing.") from error
    page.verify()
    return digest.digest()


def repeated_prefix(a: PrefixPage, b: PrefixPage) -> bool:
    """A stopped TIFF may contain exactly the first rows of the decoded scanner JPEG."""
    for first, second in itertools.product(a.probes, b.probes):
        if first.width != second.width or first.height == second.height or first.row_digest != second.row_digest:
            continue
        height = min(first.height, second.height)
        if _prefix_digest(a, first.turns, height) == _prefix_digest(b, second.turns, height):
            return True
    return False


def pair_warning(pages: list[CroppedPage | None], known: dict[str, set[str]]) -> str:
    front, back = pages
    if not front or not back or not front.thumbnail or not back.thumbnail:
        return ""
    a, b = front.input_sha256, back.input_sha256
    if a in known and b in known and b not in known[a]:
        return "These pages belong to different saved pairs. Verify the original cards."
    # Compare colours, including 90, 180 and 270 degree rotations. The tolerance
    # covers rounding when a resized box straddles two source pixels.
    x, y = (np.frombuffer(p.thumbnail, np.uint8).reshape(48, 48, 3) for p in pages)
    if a == b or any(cv2.norm(x, np.rot90(y, k), cv2.NORM_L1) / x.size < 1.5 for k in range(4)):
        return "Both images look like the same face. Check the duplex pair."
    if front.source and back.source and repeated_prefix(PrefixPage(front.source, front.prefix_probes, a),
                                                        PrefixPage(back.source, back.prefix_probes, b)):
        return REPEATED_PREFIX
    return ""


def possible_miscut(pages: list[CroppedPage | None]) -> bool:
    first, second = pages
    return (first is not None and second is not None
            and all(p.path and not p.protected and p.note in ("", NOTE_CUT_OFF) for p in (first, second))
            and miscut.possible(first.outer_ink, second.outer_ink))


def _source_stamp(path: Path) -> tuple:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


def _save_crop_jpeg(card: Image.Image, path: Path, dpi: float | None) -> None:
    # Preserve our exact feed marker. Never copy a camera comment to the crop.
    marker = card.info["comment"] if scans.feed_edge(card) else b""
    card.save(path, quality=95, comment=marker, **({"dpi": (dpi, dpi)} if dpi else {}))


def _crop_page(source: Path, fallback_dpi: float | None, kept: Path,
               stop_event: threading.Event | None, *, portrait: bool = True, photo: bool = False,
               protected: bool = False, original_digest: str = "", check_page: bool = False,
               archive: bool = False) -> CroppedPage:
    """Crop a page to its card, and keep the card in the file ``kept`` until the load is added.

    Returns the file, a note on the scan, its resolution, how much the card looks like a front
    (see ``picture_score``), size, feed edge and any outer band of print. For a page that cannot be read
    the file is None, and in place of the resolution stands the page.

    The cards are kept in files, not in memory: a load of two hundred cards at 600 dpi is
    several gigabytes of pictures, more than a small server has.
    """
    if stop_event is not None and stop_event.is_set():
        raise CaptureError("Import was stopped")
    try:
        stamp = _source_stamp(source)
        original_digest = original_digest or scanner_evidence.digest(source)
    except OSError as error:
        raise CaptureError("Cannot preserve a source file. Keep the folder and check the original images.") from error
    try:
        with Image.open(source) as image:
            if getattr(image, "n_frames", 1) != 1:
                raise CaptureError("A file contains multiple images. Keep the original and export one file "
                                   "per side in page order before pairing. Nothing was added.")
            # A camera can output 1296 x 972 or 2592 x 1944. Its exposure
            # metadata distinguishes a photo from a sideways scanner page.
            # A fallback scale or a crop's feed marker cannot override evidence of exposure.
            camera = scans._from_camera(image)
            photo = photo or camera
            dpi = stated = scans.stated_dpi(image)
            # Save a contradiction before fallback or JPEG export can erase the original axes.
            invalid_scale = not photo and scans.conflicting_dpi(image)
            frame = scan_backing.window(image.size) or scan_backing.window(image.size[::-1])
            oriented = False
            if frame:
                # Some decoders apply the TIFF orientation during load. Neither display
                # orientation nor re-exporting a sideways page can establish feeder axes.
                try:
                    oriented = image.getexif().get(274, 1) != 1
                except (OSError, ValueError, TypeError, SyntaxError, struct.error):
                    oriented = True
            image.load()
            # Match rotations on incoming pixels, before independent edge fitting
            # and JPEG encoding can make identical sides appear different.
            thumb = image.resize((48, 48), Image.Resampling.BOX).convert("RGB")
            probes = () if photo or protected else prefix_probes(image, thumb)
            turn_as_held(image)
            if not dpi and fallback_dpi and not camera:
                dpi = fallback_dpi
                image.info["dpi"] = (dpi, dpi)
            analysis = PageAnalysis(image, declared=protected)
            if photo:
                card, note, dpi = analysis.photo(portrait=portrait)
            else:
                card, note = analysis.isolate(portrait=portrait)
            protected = analysis.protected
            surround = None
            if invalid_scale and not protected:
                surround = {"issue": "dpi"}
            elif not photo and not protected and frame:
                # A renamed page must not evade the DPI, padding and backing checks.
                # Only a verified companion can positively establish supported sites.
                if not stated or abs(stated - frame) > 1:
                    surround = {"issue": "dpi"}
                elif oriented or not scan_backing.window(image.size):
                    surround = {"issue": "orientation", "dpi": frame}
                else:
                    surround = scan_backing.incoming(analysis, frame, stated, note == NOTE_CUT_OFF)
            elif not photo and not protected:
                surround = scan_backing.export_hold(image, dpi, copies_only=not archive)
            del analysis
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        frozen = kept.with_suffix(".unreadable" + source.suffix.lower())
        shutil.copy2(source, frozen)
        if _source_stamp(source) != stamp or not scanner_evidence.matches(frozen, original_digest):
            raise CaptureError("The damaged scan changed or could not be saved. Keep the source folder.") from error
        return CroppedPage(None, f"the scan could not be read ({error})", source, None, "", "", "",
                           source=frozen, source_stamp=stamp, input_sha256=original_digest)
    if _source_stamp(source) != stamp:
        raise CaptureError("The source image changed during import. Check the original pages.")
    warnings = []
    if check_page:
        # Optional interactive review must not be the only route to a quality hold.
        from card_grading import capture_quality
        warnings = [w["code"] for w in capture_quality.visual(card, "", note)]
    elif min(card.size) < 170 or all(hi - lo < 4 for lo, hi in thumb.getextrema()):
        warnings.append("blur")
    score, size = picture_score(card), size_of(card, dpi)
    if kept.suffix == ".jpg":
        _save_crop_jpeg(card, kept, dpi)
    else:
        card.save(kept)
    return CroppedPage(kept, note, dpi, score, size, scans.feed_edge(card),
                       "" if protected else miscut.edge_band(card, dpi), source, protected, stamp,
                       original_digest, thumb.tobytes(), tuple(warnings), surround, camera=camera,
                       prefix_probes=() if protected else probes)


SOURCE_EXTENSIONS = {"JPEG": "jpg", "TIFF": "tif", "PNG": "png", "BMP": "bmp", "WEBP": "webp"}


def keeps_uploads(row: dict) -> bool:
    """Source files associated with ordinary folder and direct imports, including later retakes."""
    return bool(row.get("folder_originals") or row.get("scan_pairing") == "direct")


def archived_source(library: Path, row: dict, side: str) -> Path | None:
    """A current source may have followed a face from another card in the same load during repair."""
    relative = Path(row.get(side + "_original") or "")
    if row.get("recovery_position") or relative.suffix == ".evidence":
        from card_grading import recovery_reservations
        try:
            return recovery_reservations.original(library, row, side)
        except (CaptureError, OSError, RuntimeError, TypeError, ValueError, KeyError):
            return None
    if scanner_evidence.archived_page(relative, row.get("load_id") or ""):
        path = library.resolve() / relative
        if path.resolve() == path and path.is_file() and scanner_evidence.original_intact(path, row["load_id"]):
            return path
        return None
    return photo_source(library, row, side)


def photo_source(library: Path, row: dict, side: str) -> Path | None:
    """Only saved uploads and retakes in this batch, never a scanner archive."""
    relative = Path(row.get(side + "_original") or "")
    batch = row.get("batch") or ""
    if (not batch or Path(batch).name != batch or batch in (".", "..")
            or relative.parent != Path(ORIGINALS_DIR) / batch
            or not re.fullmatch(re.escape(batch) + r"-\d{4,}_source_(?:[12]|[0-9a-f]{32})", relative.stem)
            or relative.suffix[1:] not in SOURCE_EXTENSIONS.values()):
        return None
    path = library.resolve() / relative
    return path if path.resolve() == path and path.is_file() else None


def _stage_sources(pages: list[CroppedPage | None]) -> None:
    """Freeze both original pages before the user can pause at the review screen."""
    for i, page in enumerate(pages):
        if page is None or not page.path or not page.source:
            continue
        with Image.open(page.source) as image:
            suffix = SOURCE_EXTENSIONS.get(image.format)
        if not suffix:
            raise CaptureError("Cannot archive this image format. Save the pages as JPEG, PNG or TIFF.")
        staged = page.path.with_suffix(f".source.{suffix}")
        shutil.copyfile(page.source, staged)
        # The copy is private to the importing account. Honour a read-only
        # source and any stricter creation mask before publishing the inode.
        owner = 0o400 | (page.source.stat().st_mode & 0o200)
        staged.chmod(staged.stat().st_mode & owner)
        if (_source_stamp(page.source) != page.source_stamp
                or not scanner_evidence.matches(staged, page.input_sha256)):
            raise CaptureError("An original image changed during import. Check the folder and try again.")
        pages[i] = page._replace(source=staged)


def _keep_sources(library: Path, row: dict, pages: list[CroppedPage | None], swapped: bool, publish) -> None:
    """Keep the surround and original orientation. Never overwrite a previous import."""
    directory = library / ORIGINALS_DIR / row["batch"]
    if directory.resolve() != library.resolve() / ORIGINALS_DIR / row["batch"]:
        raise CaptureError("Cannot save original pages outside the library.")
    directory.mkdir(parents=True, exist_ok=True)
    sides = ("back", "front") if swapped else ("front", "back")
    for number, (side, page) in enumerate(zip(sides, pages, strict=True), 1):
        if page is None or not page.path or not page.source:
            continue
        if not scanner_evidence.matches(page.source, page.input_sha256):
            raise CaptureError("The staged original changed during review. Keep all source files and try again.")
        target = directory / f"{row['card_id']}_source_{number}{page.source.suffix}"
        if target.exists() or target.is_symlink():
            raise CaptureError("This original page is already saved. Check the library.")
        publish(page.source, target, page.input_sha256)
        row[f"{side}_original"] = target.relative_to(library).as_posix()


def _stage_images(ordered: list[list[CroppedPage | None]], turned_sides: tuple[str, ...],
                  stop_event: threading.Event | None, *,
                  rotations: dict[Path, int] | None = None) -> dict[Path, tuple[Path, str]]:
    """Finish the reviewed crops in temporary storage before reserving catalogue positions."""
    def prepare(item: tuple[str, CroppedPage]):
        side, page = item
        if stop_event is not None and stop_event.is_set():
            raise CaptureError("Import was stopped")
        jpeg = page.path.with_suffix(".jpg")
        if page.path != jpeg:
            with Image.open(page.path) as card:
                if page.feed_edge:
                    scans.mark_edge(card, page.feed_edge)
                angle = rotations[page.source] if rotations is not None else (180 if side in turned_sides else 0)
                if angle and page.note in ("", NOTE_CUT_OFF):
                    card = scans.rotated_card(card, angle)
                _save_crop_jpeg(card, jpeg, page.dpi_or_source)
            page.path.unlink()  # Release the temporary TIFF as soon as the JPEG is ready.
        fingerprint = ""
        if side == "front" or page.surround:
            # Fingerprinting and edge checks must see exactly the bytes going into the library.
            with Image.open(jpeg) as saved:
                if side == "front":
                    fingerprint = duplicates.fingerprint(saved)
                if page.surround:
                    scan_backing.finish(page.surround, saved)
        return page.path, (jpeg, fingerprint)

    pages = ((side, page) for pair in ordered for side, page in zip(("front", "back"), pair, strict=True)
             if page and page.path)
    with ThreadPoolExecutor(max_workers=CROP_WORKERS) as pool:
        return dict(pool.map(prepare, pages))


def _import_cards(card_scans: list[CardScan], library: Path, batch: str, fallback_dpi: float | None,
                  turned_sides: tuple[str, ...], odd_pages: bool, stop_event: threading.Event | None,
                  on_progress: Callable[[int, int, str], None] | None, crops: Path, upload_id: str = "",
                  preserve_sides: bool = False, rescan: dict | None = None, photo: bool = False,
                  on_check: Callable | None = None, by_order: bool = False, load_id: str = "",
                  protected: bool = False, transfer: scanner_evidence.Load | None = None,
                  upload_sha256: str | None = None, receipt: ImportSession | None = None,
                  *, recovery: Reconciled | None = None) -> list[dict]:
    """What ``import_cards`` does, with the folder that the cropped cards are kept in meanwhile."""
    if recovery is not None and (
            library != recovery.library or not load_id or load_id != recovery.package.load_id
            or card_scans != recovery.cards() or not preserve_sides or fallback_dpi != 600 or transfer
            or upload_id or upload_sha256 or rescan is not None or photo or protected or on_check
            or turned_sides or odd_pages or by_order or not receipt or receipt.channel != "recovery"
            or receipt.folder != recovery.root):
        raise CaptureError("Use the reviewed loose-card pairs from the saved pilot.")

    def replay(rows):
        if recovery is not None:
            recovery.check(rows)
            return False
        if transfer is None:
            return any(row.get("load_id") == load_id for row in rows)
        if not protected and transfer.protected_import(library, False):
            raise CaptureError("These pages were marked protected during import. Retry the saved images.")
        added = transfer.already_added(library, rows)
        if added and protected and any(r.get("source_digest") == transfer.record["source_digest"]
                                       and not protection.held(r) for r in rows):
            raise CaptureError("These pages are already in the catalogue. Mark their cards as protected "
                               "before closing the saved load.")
        if added:
            receipt.load_id = transfer.key  # Acknowledge an interrupted numbered folder delivery too.
        return added

    # Plain pages have no numbered receipt to look up. Keep review and crop
    # preparation outside the write lock. publishing() always rechecks the
    # session and recovers interrupted writes under that lock before adding.
    receipt.check()
    if load_id:
        with catalogue_lock(library):
            receipt.check()
            recover_import(library)
            if replay(read_catalogue(library / CATALOGUE_FILE)[1]):
                return []   # Check again after review under the catalogue lock.
    # the pages are read and cropped first: that takes the longest, and needs nothing of the catalogue
    total = len(card_scans)
    pages = [(index, side, source) for index, card_scan in enumerate(card_scans)
             for side, source in enumerate((card_scan.front, card_scan.back))]
    loaded: list[list[CroppedPage | None]] = [[None, None] for _ in card_scans]
    # Only final crops can go straight to JPEG. Keep lossless working pixels
    # through review, position reconciliation and any side-dependent turns.
    suffix = "tif" if on_check or recovery is not None or turned_sides else "jpg"
    pool = ThreadPoolExecutor(max_workers=CROP_WORKERS)
    try:
        cropped = pool.map(lambda page: None if page[2] is None else _crop_page(
            page[2], fallback_dpi, crops / f"card_{page[0]:05d}_{page[1]}.{suffix}", stop_event,
            portrait=not preserve_sides, photo=photo or card_scans[page[0]].replacement, protected=protected,
            original_digest=transfer.record["files"][page[2].name] if transfer else "",
            check_page=bool((transfer or recovery) and not on_check),
            archive=bool(transfer or recovery or card_scans[page[0]].pairing)), pages)
        for (index, side, _), result in zip(pages, cropped, strict=True):
            loaded[index][side] = result._replace(pairing=card_scans[index].pairing) if result else None
            if side == 1 and on_progress is not None:
                on_progress(index + 1, total, "")
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

    if recovery:
        recovery.check_crops(loaded)
    if receipt.uploaded and receipt.uploaded != {
            path: loaded[i][side].input_sha256 for i, side, path in pages if path}:
        raise CaptureError("The uploaded pages changed before processing. Keep the originals and try again.")

    # the cards may have been loaded face down: then the first image of a card is its back
    scores: list[tuple[float | None, float | None]] = [
        (first.score if first else None, second.score if second else None) for first, second in loaded
    ]
    margins = [s1 - s0 if s0 is not None and s1 is not None else None for s0, s1 in scores]
    mispaired = _mispaired_from(scores, odd=odd_pages) if odd_pages or by_order else None
    # A missing page may precede a network chunk boundary. No individual part
    # can establish which pairs are safe, so hold them all for physical review.
    split_odd = bool(card_scans and card_scans[0].pairing == "split_odd")
    if split_odd:
        mispaired = 0
    swaps = [False] * len(loaded) if preserve_sides else backs_first(margins)
    archived = recovery is not None or bool(load_id and card_scans and all(
        page.parent == library / scanner_evidence.ARCHIVES / load_id for _, _, page in pages if page))
    folder_upload = any(card.pairing for card in card_scans)
    # A loose upload is independent of scanner receipts and folder replay. Freeze the
    # whole submission before review when either input belongs to an external caller.
    direct, direct_pairs = set(), set()
    # The app owns these temporary inputs only until the upload returns. Keep
    # both submitted files even when protection is discovered or declared later.
    # This is a photo archive, never evidence of a physical scanner transfer.
    photo_upload = photo and receipt.channel == "photo-upload"
    if photo_upload:
        direct.update(range(len(loaded)))
    elif receipt.channel == "pages" and not (archived or transfer or folder_upload or photo or protected):
        root = library.resolve()
        for i, scan in enumerate(card_scans):
            sides = loaded[i]
            if scan.replacement or any(p and p.protected for p in sides):
                continue
            # Exposure metadata excludes a pair from paper comparisons.
            # Keep both original pages if either belongs to an external caller.
            if scan.back and all(p and p.path and not p.camera for p in sides):
                direct_pairs.add(i)
            # Unreadable sides are already frozen fragments. Determine ownership
            # from the submitted paths, never the temporary fragment locations.
            if any(path and not path.resolve().is_relative_to(root) for path in (scan.front, scan.back)):
                direct.add(i)
        # Complete paper pairs in this load can exchange either face. A local
        # input hash alone cannot supply a direct recipient's original later.
        if direct:
            direct.update(direct_pairs)
    if not archived:
        # Each pair owns its private staging filenames. The review must wait
        # for all copies and their checksums, even if one worker fails.
        to_freeze = [sides for index, sides in enumerate(loaded)
                     if folder_upload or index in direct or protected or any(p and p.protected for p in sides)]
        scanner_evidence._map_files(_stage_sources, to_freeze, minimum=4, workers=CROP_WORKERS)
    if on_check:
        stamps = {p.path: _source_stamp(p.path) for pair in loaded for p in pair if p and p.path}
        checks = on_check(loaded, swaps, mispaired)
        if any(_source_stamp(path) != stamp for path, stamp in stamps.items()):
            raise CaptureError("A working image changed during review. Check the saved pages.")
    else:
        checks = {}
    ordered = [sides[::-1] if swapped else sides for sides, swapped in zip(loaded, swaps, strict=True)]
    staged = (_stage_images(ordered, turned_sides, stop_event, rotations=recovery.rotations())
              if recovery else _stage_images(ordered, turned_sides, stop_event))
    if transfer:
        transfer.verify()
        manifest_digest = scanner_evidence.digest(transfer.pages[0].parent / "manifest.json")
    paired = bool(recovery or transfer and transfer.supports_margins())
    if recovery:
        boundaries = recovery.boundaries()
    elif paired:
        sane = scanner_evidence.read_object(transfer.pages[0].parent / "sane.json")
        boundaries = {path.name: {"paper_end": page.get("expected_lines"), "retained": page["received_lines"],
                                  "extra": page.get("jpeg_lines", page["received_lines"]) - page["received_lines"]}
                      for path, page in zip(transfer.pages, sane["pages"], strict=True)}

    if not transfer and not upload_id and not recovery:
        inputs = [(str(path.resolve()) if receipt.folder else "", loaded[i][side].input_sha256)
                  for i, side, path in pages if path]
        decisions = [(scan.pairing, scan.replacement, bool(scan.back)) for scan in card_scans]
        receipt.bind(inputs, [batch.casefold(), protected, photo, preserve_sides, rescan, turned_sides,
                              fallback_dpi, odd_pages, by_order, bool(on_check), decisions])

    with catalogue_lock(library), publishing(library, transfer, receipt) as (publish, flush, verify):
        if stop_event is not None and stop_event.is_set():
            raise CaptureError("Import was stopped")
        catalogue_path = library / CATALOGUE_FILE
        columns, existing = read_catalogue(catalogue_path)
        if load_id and replay(existing):
            return []
        if receipt.replay(existing):
            return []
        if upload_id:
            intent = (upload_sha256, rescan) if upload_sha256 else None
            if catalogue_store.upload_intent(library, upload_id) != intent:
                raise CaptureError("The original upload request changed. Check the library before retrying.")
            if uploaded := catalogue_store.upload_receipt(library, upload_id):
                check_upload(library, uploaded, existing)
                return []
        # Ordinary folder retries check their full inventory in ImportSession.replay().
        # Named and unnamed uploads and direct page imports must obey the same ownership rule.
        if not transfer and not recovery and not (receipt.inventory and receipt.folder_inputs):
            scanner_evidence.check_saved_pages(library, {p.input_sha256 for pair in loaded for p in pair if p})
        if transfer:
            scanner_evidence.recover_publication(library, transfer, existing)
        expired_request = False
        if rescan and rescan.get("rescan_step"):
            # Re-check under the catalogue lock, after the feeder and crop work. A queued
            # upload or a second device may have filled this slot in the meantime.
            states = catalogue_store.review_data(library, "SELECT record FROM rescan_session")
            session = json.loads(states[0][0]) if states else {}
            if (session.get("step") != rescan["rescan_step"]
                    or any(r.get("rescan_step") == rescan["rescan_step"] for r in existing)):
                if (not transfer or transfer.source.resolve().parent != library.resolve() / FAILED_SCANS_DIR
                        or not is_saved_scan(transfer.source)
                        or _rescan_settings(transfer.record["settings"]) != rescan):
                    raise CaptureError("This session moved on. Check the saved capture before trying again.")
                # A saved transfer can outlive its guided step. Keep the original intent in the archive
                # and require a new copy decision. Never reuse or replace the active step.
                expired_request = True
                rescan = {k: v for k, v in rescan.items() if k not in ("rescan_step", "rescan_sites")}
        batch = existing_batch(library, batch, existing)
        position = _next_position(library, batch, existing)
        image_dir = library / "images" / batch
        image_dir.mkdir(parents=True, exist_ok=True)
        scanned_at = datetime.datetime.now().isoformat(timespec="seconds")
        load_id = load_id or uuid.uuid4().hex

        rows, fingerprints = [], {}
        previous_pairs = known_pairs(existing)
        if transfer or recovery:
            contested = conflicting_pairs(ordered, existing)
        elif folder_upload:
            contested = folder_conflicts(library, ordered, existing, mispaired)
        elif direct_pairs:
            # Keep positions aligned while excluding fragments and photos.
            candidates = [pair if i in direct_pairs else [None, None] for i, pair in enumerate(ordered)]
            contested = folder_conflicts(library, candidates, existing, mispaired)
        else:
            contested = set()
        for index, sides in enumerate(ordered):
            card_id = f"{batch}-{position + index:04d}"
            row = {"card_id": card_id, "batch": batch, "position": position + index, "front_file": "",
                   "back_file": "", "load_id": load_id, "scanned_at": scanned_at, "dpi": "", SIZE_COLUMN: ""}
            if protected or any(p and p.protected for p in sides):
                row["protection"] = protection.MANUAL if protected else protection.DETECTED
            if not archived and (folder_upload or index in direct or row.get("protection")):
                _keep_sources(library, row, loaded[index], swaps[index], publish)
                if folder_upload:
                    row["folder_originals"] = "yes"
                elif index in direct:
                    row["scan_pairing"] = "direct"
                    if card_scans[index].back is None and not (odd_pages or by_order):
                        # A missing back on a previously complete pair is never an intentional single.
                        row["direct_front_only"] = f"{load_id}/{card_id}"
            if transfer:
                row["source_digest"] = transfer.record["source_digest"]
                row["manifest_sha256"] = manifest_digest
            if recovery:
                row.update(source_digest=recovery.package.source_revision, manifest_sha256=recovery.package.digest,
                           recovery_position=str(index + 1))
            if archived:
                row["capture_source"] = "scanner"
                sources = (card_scans[index].front, card_scans[index].back)
                if swaps[index]:
                    sources = sources[::-1]
                for face, original in zip(("front", "back"), sources, strict=True):
                    if original:
                        row[f"{face}_original"] = original.relative_to(library).as_posix()
            notes, cut_off = [], False
            for side, scanned in zip(("front", "back"), sides, strict=True):
                if scanned is None:
                    notes.append(f"no {side} image")
                    continue
                kept, note, size = scanned.path, scanned.note, scanned.size
                if kept is None:
                    notes.append(f"{side}: {note}")
                    _keep_page(library, scanned, row, side, publish)
                    continue
                file_name = f"{card_id}_{side}.jpg"
                jpeg, fingerprint = staged[kept]
                checksum = scanner_evidence.digest(jpeg)
                publish(jpeg, image_dir / file_name, checksum)
                if side == "front":
                    fingerprints[card_id] = fingerprint
                row[f"{side}_file"] = f"images/{batch}/{file_name}"
                row[f"{side}_input_sha256"] = scanned.input_sha256
                # Keep the decoded identity of app photos and unarchived pages.
                # A crop alone cannot identify a rewrapped original after a correction.
                if (not archived and (photo_upload or not row.get(f"{side}_original"))
                        and (key := page_identity.pixels(scanned.source))):
                    row[f"{side}_page_pixels"] = scanned.input_sha256 + ":" + key
                if transfer or recovery or folder_upload or index in direct:
                    row[f"{side}_crop_sha256"] = checksum
                if scanned.surround:
                    recorded = scanned.surround | {"paired": paired}
                    if paired:
                        recorded.update(boundaries[scanned.source.name])
                    row[f"{side}_backing"] = json.dumps(recorded, separators=(",", ":"))
                    row[f"{side}_backing_sha256"] = scan_backing.page_checksum(row, side)
                    if recorded.get("issue") == "dpi":
                        notes.append(f"{side}: scanner frame and DPI disagree")
                if not note or note == NOTE_CUT_OFF:
                    row[SIZE_COLUMN] = row[SIZE_COLUMN] or size
                if note == NOTE_CUT_OFF:
                    cut_off = True
                elif note:
                    notes.append(f"{side}: {note}")
            if row.get("protection") == protection.DETECTED:
                detected = list(dict.fromkeys(p.input_sha256 for p in sides if p and p.protected and p.input_sha256))
                if len(detected) == 1:
                    # The whole pair pauses, but only the observed side can
                    # carry this detection to a different capture.
                    row["protected_input_sha256"] = detected[0]
                elif len(detected) == 2 and (pair_key := page_identity.protected_pair_key(row)):
                    row["protected_pair_sha256"] = pair_key
            # (a scan with a photo as its other side has no one resolution: see ``app_cards.card_dpi``)
            stated = {round(side[2]) if side[2] else "" for side in sides if side is not None and side[0] is not None}
            row["dpi"] = stated.pop() if len(stated) == 1 else ""
            if not split_odd and mispaired is not None and index >= mispaired:
                notes.append(f"{MISSING_PAGE}: from this card on, the front and the back "
                             "may be of different cards")
            # a card whose leading edge the scan may not show is no card to look at: it is read like any other
            row["status"] = STATUS_REVIEW if notes else STATUS_OK
            row["note"] = "; ".join([*notes, *([NOTE_CUT_OFF] if cut_off else [])])
            row[SIDES_COLUMN] = SIDES_CHECKED
            issues = list(checks.get(index + 1) or [])
            for side, page in zip(("front", "back"), sides, strict=True):
                warnings = page.warnings if page and page.path else ("missing",) if transfer or recovery or page else ()
                issues.extend({"code": code, "side": side} for code in warnings)
            reused = index in contested and (index in direct_pairs or card_scans[index].pairing == "named")
            if reused and not any(w["code"] == "reuse" for w in issues):
                issues.append({"code": "reuse", "side": ""})
            # Complete paper pairs already used the normalized partner comparison.
            prior = {} if folder_upload or index in direct_pairs else previous_pairs
            warning = pair_warning(sides, prior) or (REUSED_PAGE if index in contested and not reused else "")
            if warning and (transfer or recovery or folder_upload):
                # A persistent pair hold blocks identification and grading until repair.
                row["note"] = "; ".join(filter(None, (row["note"], warning)))
            if ((warning or (mispaired is not None and index >= mispaired))
                    and not any(w["code"] == "pair" for w in issues)):
                issues = [*issues, {"code": "pair", "side": ""}]
            # Cut review has a reversible field of its own. A dismissed flag
            # must not survive as an unrelated scan repair.
            issues = [w for w in issues if w["code"] != "miscut"]
            if issues:
                row["capture_checks"] = json.dumps([{"code": w["code"], "side": w["side"]} for w in issues])
                if any(w["code"] in ("pair", "reuse") for w in issues):
                    row["identify_note"] = "Check that both scans belong to the same card before identifying it."
                    row["status"] = STATUS_REVIEW
            # A feeder-start warning alone says nothing about how the sheet was cut.
            is_photo = photo or card_scans[index].replacement or any(p and p.camera for p in sides)
            if (not notes and not is_photo
                    and not any(w["code"] in ("pair", "reuse") for w in issues)
                    and possible_miscut(sides)):
                row["miscut"] = miscut.REVIEW
            if pairing := card_scans[index].pairing:
                row.update(capture_source="scanner", scan_pairing=pairing)
            if is_photo:
                # A camera's JPEG resolution is a print preference, not a physical measurement.
                row.update(capture_source="photo", card_size="")
            if rescan:
                # Save the intended physical card in the same transaction as the scan and upload receipt.
                row.update(rescan)
                if expired_request:
                    duplicates.hold(row, "The session moved on. Check both saved faces and confirm the physical copy.")
                elif rescan.get("rescan_target") and len(loaded) != 1:
                    duplicates.hold(row, "Several scans arrived for one card. Confirm each copy separately.")
            rows.append(row)

        # the whole catalogue is written again: the look-alikes may add columns to it, and a catalogue
        # that other commands have added columns to keeps those
        flush(rows)
        catalogue = existing + rows
        fresh_ids = {r["card_id"] for r in rows}
        repeated = protection.mark_repeats(library, catalogue, fresh_ids) or set()
        existing_protected = repeated - fresh_ids
        withdraw = None
        if existing_protected:
            from card_grading.app_cards import same_card

            groups = same_card(existing)
            derived = protection.derived_peers(library, catalogue, existing_protected, groups=groups)
            protection.withdraw_measurements(existing, existing_protected | derived)

            def withdraw(db):
                protection.clear_stale_requests(library, db, groups, existing_protected, derived)

        duplicates.mark_look_alikes(library, catalogue, prepared=fingerprints)
        columns = columns or list(CATALOGUE_COLUMNS)
        columns += [column for column in (*CATALOGUE_COLUMNS, SIDES_COLUMN, SIZE_COLUMN, "load_id",
                                          *duplicates.DUPLICATE_COLUMNS) if column not in columns]
        if rescan:
            columns += [k for k in (*rescan, "rescan_reason") if k not in columns]
        if transfer:
            transfer.verify()
            if not scanner_evidence.matches(transfer.pages[0].parent / "manifest.json", manifest_digest):
                raise CaptureError("The saved manifest changed. Keep the original transfer and check the archive.")
        verify()
        if recovery:
            if stop_event is not None and stop_event.is_set():
                raise CaptureError("Import was stopped")
            recovery.check(existing, final=True)
            recovery.commit(columns, catalogue, rows)
        elif upload_id:
            catalogue_store.commit_upload(catalogue_path, columns, catalogue, upload_id, rows,
                                          publishing=True, review=withdraw)
        elif withdraw:
            def publish_import(db):
                catalogue_store.mark_import(db, catalogue_path, rows=catalogue)
                withdraw(db)

            catalogue_store.commit_review(library, publish_import, (columns, catalogue), publishing=True)
        else:
            write_catalogue(catalogue_path, columns, catalogue, True)
    return rows


def _folder_images(folder: Path) -> list[Path]:
    # (a Mac puts a file "._name" beside every file on a disk of another system: that is no picture)
    files = [path for path in folder.iterdir() if path.is_file() and not path.name.startswith(".")]
    paths = [path for path in files if path.suffix.lower() in scans.SCAN_SUFFIXES]
    # (a phone, a camera or a conversion may keep a picture in both forms: IMG_1.HEIC beside IMG_1.JPG)
    readable = {path.stem.lower() for path in paths}
    unreadable = sorted(path.name for path in files
                        if path.suffix.lower() in OTHER_PICTURE_SUFFIXES and path.stem.lower() not in readable)
    if unreadable:
        raise CaptureError(
            f"{len(unreadable)} picture(s) in {folder} are in a format that cannot be read here: "
            f"{', '.join(unreadable[:5])}{' ...' if len(unreadable) > 5 else ''}. Save them as JPEG first. Nothing was "
            "added: without them, fronts and backs of different cards would be put together")
    if any(path.is_symlink() for path in paths):
        raise CaptureError("Import regular image files only. Remove links from the source folder.")
    if not paths:
        raise CaptureError(f"No scans found in {folder}")
    return paths


def import_folder(folder: Path, library: Path, batch: str, single_sided: bool = False,
                  stop_event: threading.Event | None = None,
                  on_progress: Callable[[int, int, str], None] | None = None, *, upload_id: str = "",
                  preserve_sides: bool = False, rescan: dict | None = None, photo: bool = False,
                  on_check: Callable | None = None, protected: bool = False,
                  upload_sha256: str | None = None, receipt: ImportSession | None = None,
                  selection: str = "") -> list[dict]:
    """Import the scans that scanner software saved to a folder (or a saved ``failed_scans`` load)."""
    check_batch_name(batch)
    if not receipt and not library.is_dir():
        # Report an empty or invalid source before creating a destination. A
        # valid import still needs a fresh listing after pinning both folders.
        _folder_images(folder)
    delivery = receipt or ImportSession(library, "folder", folder)
    delivery.check()
    paths = _folder_images(folder)
    # Restore saved scan metadata (dpi, turned_sides, single_sided) when retrying a failed_scans folder
    dpi: float | None = None
    turned_sides: tuple[str, ...] = ()
    saved = folder.resolve().parent == library.resolve() / FAILED_SCANS_DIR
    if saved and (folder.is_symlink() or not is_saved_scan(folder)):
        raise CaptureError("This scan is still in progress. Wait for the saved pages.")
    numbered = scanner_evidence.numbered(paths)
    load_id, meta, confirmed = _recovery_intent(library, folder, saved=saved, numbered=numbered)
    if not confirmed and rescan and (saved or (folder / scanner_evidence.ACQUISITION).exists()
                                     or rescan.get("rescan_target") and (folder / "manifest.json").exists()):
        raise CaptureError("Cannot restore a rescan target without its original confirmation in this library.")
    if confirmed:
        batch = meta.get("batch", batch)
        intended = _rescan_settings(meta)
        if rescan and rescan != intended:
            raise CaptureError("The rescan target differs from the original request. Check the saved load.")
        rescan = intended
    if meta:
        dpi = meta.get("dpi")
        turned_sides = tuple(meta.get("turned_sides") or ())
        single_sided = bool(meta.get("single_sided"))
        if meta.get("single_sided") is not None:
            photo, preserve_sides = False, False
    transfer = None
    if (saved or confirmed or numbered
            or any((folder / name).exists() for name in ("sane.json", scanner_evidence.ACQUISITION))):
        if not saved and not confirmed:
            if single_sided and not (folder / "sane.json").exists():
                meta = {"single_sided": True}
            if protected:
                meta["protected"] = True
            if photo:
                meta["photo"] = True
        # An interrupted physical acquisition has its own durable key. Equal input bytes
        # from a different confirmed load must not consume this load or its rescan target.
        transfer = scanner_evidence.archive(folder, library, meta, load_id, retry=saved and not confirmed,
                                            selection=selection,
                                            catalogue_rows=lambda: read_catalogue(library / CATALOGUE_FILE)[1],
                                            on_snapshot=None if saved or confirmed else delivery.bind_numbered)
        paths, load_id, dpi = list(transfer.pages), transfer.key, transfer.dpi
        settings = transfer.record["settings"]
        protected = transfer.protected_import(library, protected or settings.get("protected", False))
        if protected and rescan:
            raise CaptureError("Import protected scans separately from grading rescans.")
        single_sided = settings.get("single_sided", single_sided)
        turned_sides = tuple(settings.get("turned_sides", turned_sides))
        photo |= settings.get("photo", False)
        if transfer.private:
            single_sided = False
            photo, preserve_sides = False, False
    # FastFoto's names say which images belong together; pages that only alternate must come in twos
    pairs, named = _pair_files(paths, single_sided)
    if not transfer and delivery.folder:
        delivery.inventory = tuple(sorted(paths))
    if not photo and not named and not single_sided:
        _check_folder_sequence(paths)
    # Folder imports and uploads have identical evidence requirements, regardless of extension.
    if not photo and not transfer:
        pairing = "fronts" if single_sided else "named" if named else "alternating"
        pairs = [CardScan(pair.front, pair.back, pairing) for pair in pairs]
    rows = import_cards(pairs, library, batch, dpi=dpi, turned_sides=turned_sides,
                        odd_pages=not single_sided and not named and len(paths) % 2 == 1,
                        by_order=not single_sided and not named and not (transfer and transfer.verified_transfer),
                        stop_event=stop_event, on_progress=on_progress, upload_id=upload_id,
                        preserve_sides=preserve_sides, rescan=rescan, photo=photo, on_check=on_check,
                        protected=protected, load_id=load_id, transfer=transfer, upload_sha256=upload_sha256,
                        receipt=delivery)
    if receipt is None:
        with catalogue_lock(library):
            delivery.acknowledge()
    if not rows and confirmed:
        with catalogue_lock(library):
            scanner_evidence.confirm_publication(library, transfer.record, read_catalogue(library / CATALOGUE_FILE)[1])
    return rows


def retire_saved_scan(library: Path, folder: Path, *, selection: str = "") -> None:
    """Delete a temporary spool only after verifying the archive and the current source again."""
    with catalogue_lock(library):
        if folder.is_symlink() or folder.resolve().parent != library.resolve() / FAILED_SCANS_DIR:
            raise CaptureError("Cannot retire files outside this library's saved scans.")
        expected = _spool_snapshot(folder)
        key, meta, confirmed = _recovery_intent(library, folder, saved=True, numbered=True)
        manifest = scanner_evidence.verify_before_removal(folder, library, key)
        if selection and scanner_evidence.saved_selection(folder.name, meta, manifest["files"]) != selection:
            raise CaptureError("The selected saved scan changed. Keep the current pages for review.")
        if confirmed:
            if not scanner_evidence.same_settings(meta, manifest.get("settings")):
                raise CaptureError("The saved settings and archived scan disagree. Keep the original pages.")
            scanner_evidence.confirm_publication(library, manifest, read_catalogue(library / CATALOGUE_FILE)[1])
        discard_saved_scan(library, folder, expected)
        if "load_id" in meta and meta["spool"] != folder.name and not (folder.parent / meta["spool"]).exists():
            _save_failed_meta(library, meta["spool"], None)


@scanner_session()
def scan_into_library(library: Path, batch: str, resolution: int = DEFAULT_RESOLUTION, device: str | None = None,
                      single_sided: bool = False, driver_crop: bool = False,
                      extra_options: tuple[str, ...] = (),
                      scan_area_mm: tuple[float, float] | None = DEFAULT_SCAN_AREA_MM,
                      flip: bool = False,
                      on_process: Callable[[subprocess.Popen | None], None] | None = None,
                      stop_event: threading.Event | None = None,
                      on_progress: Callable[[int, int, str], None] | None = None,
                      on_pages: Callable[[int], None] | None = None, rescan: dict | None = None,
                      on_check: Callable | None = None, on_saved: Callable[[str], None] | None = None, *,
                      pilot_cards: int = 0, operator_confirmed: bool | None = None, request_id: str = "",
                      before_feed: Callable[[], None] | None = None, reservation: Path | None = None,
                      receipt: ImportSession | None = None) -> list[dict]:
    """Scan the cards in the feeder and add them to a library.

    A card that is fed sideways has its top at one side of the scan of its front and at the other
    side of the scan of its back, so turning both the same way leaves one of them upside down:
    the front, unless ``flip`` says that the cards were loaded the other way round.

    The pages go to a folder of their own in ``failed_scans``, which is removed once the cards are in the
    library. When that goes wrong, they are there still, also when the app is closed or the power goes in the
    middle of it: the cards have been through the scanner and need not be fed again.
    """
    check_batch_name(batch)   # before the scan, so that a typo does not cost a feeder load
    confirm_pass(operator_confirmed)
    if type(resolution) is not int or not 1 <= resolution <= MAX_FEEDER_RESOLUTION:
        raise CaptureError(f"The document feeder scans at 1 to {MAX_FEEDER_RESOLUTION} dpi")
    if type(single_sided) is not bool or type(flip) is not bool:
        raise CaptureError("Check the side count and orientation before starting a scan.")
    if (type(pilot_cards) is not int or pilot_cards not in (0, *card_driver.PILOT_COUNTS)
            or pilot_cards and (resolution != 600 or single_sided or driver_crop or extra_options
                                or scan_area_mm != DEFAULT_SCAN_AREA_MM or rescan and pilot_cards != 1)):
        raise CaptureError("Use the fixed duplex 600 dpi pilot profile and a supported card count.")
    if rescan and (not isinstance(rescan, dict) or set(rescan) - set(scanner_evidence.RESCAN_FIELDS)):
        raise CaptureError("Unexpected rescan settings. Check the original selection before feeding.")
    rescan = _rescan_settings(rescan or {})
    if stop_event is not None and stop_event.is_set():
        raise CaptureError("Stopped before starting the feeder.")
    check_recovery(library)
    targeted = bool(rescan and rescan.get("rescan_target"))
    if targeted and (single_sided or pilot_cards not in (0, 1)):
        raise CaptureError("Scan exactly one loose card in duplex for a targeted second look.")
    if not (targeted or pilot_cards):
        check_scanimage_output(library, device)
    if request_id or reservation is not None:
        scanner_evidence.claim_feed(library, request_id, batch, device, reservation, pilot=bool(pilot_cards))
    scanner_evidence.storage_ready(library, batch, pilot_cards)
    turned_sides = ("back",) if flip else ("front",)
    folder = library / FAILED_SCANS_DIR / f"{batch}-{datetime.datetime.now():%Y%m%d-%H%M%S-%f}"
    folder.mkdir(parents=True)
    original_dir = _spool_snapshot(folder)[0]
    load_id = uuid.uuid4().hex
    meta = {"load_id": load_id, "batch": batch, "spool": folder.name, "dpi": resolution,
            "turned_sides": list(turned_sides), "single_sided": single_sided, **(rescan or {})}
    if pilot_cards:
        meta["pilot_cards"] = pilot_cards
    if request_id:
        meta["request_id"] = request_id
    pages = rows = None
    with _running_scan(folder) as spool_fd:
        try:
            if stop_event is not None and stop_event.is_set():
                raise CaptureError("Stopped before starting the feeder.")
            with catalogue_lock(library):
                meta = scanner_evidence.start_acquisition(library, folder, meta)
                _save_failed_meta(library, folder.name, meta)
            if pilot_cards:
                scanner_evidence.atomic_json(folder / "request.json", scanner_evidence.pilot_request(meta))
            if before_feed:
                before_feed()
            if (not scanner_evidence.same_settings(_load_failed_meta(library, folder), meta)
                    or pilot_cards and not scanner_evidence.same_settings(
                        scanner_evidence.read_object(folder / "request.json"), scanner_evidence.pilot_request(meta))):
                raise CaptureError("The saved acquisition settings changed. No feed started.")
            pages = scan_pages(folder, resolution, device, duplex=not single_sided,
                               driver_crop=driver_crop, extra_options=extra_options, scan_area_mm=scan_area_mm,
                               on_process=on_process, stop_event=stop_event,
                               pilot_cards=pilot_cards, operator_confirmed=operator_confirmed,
                               before_start=before_feed, one_card=targeted and not pilot_cards, spool_fd=spool_fd,
                               **({"on_pages": on_pages} if on_pages is not None else {}))
            scanner_evidence.record_transfer(library, folder, meta, pages)
            transfer = scanner_evidence.archive(folder, library, meta, load_id)
            if [p.name for p in pages] != [p.name for p in transfer.pages]:
                raise CaptureError("Unexpected pages in the feeder load. Check the transfer before pairing.")
            rows = import_cards(pair_scans(list(transfer.pages), single_sided), library, batch, dpi=resolution,
                                turned_sides=turned_sides,
                                odd_pages=not single_sided and len(pages) % 2 == 1,
                                by_order=not single_sided and not transfer.verified_transfer,
                                stop_event=stop_event, on_progress=on_progress, rescan=rescan, on_check=on_check,
                                load_id=load_id, transfer=transfer, receipt=receipt)
        except Exception as error:
            count, incomplete, unassigned, missing = scanner_evidence.saved_inventory(library, folder, meta)
            if not count and not unassigned:
                raise
            if pages is None:
                with contextlib.suppress(OSError, CaptureError):
                    scanner_evidence.record_transfer(library, folder, meta, None)
            if on_saved:
                on_saved(folder.name)
            if unassigned or incomplete or missing:
                detail = (f"{str(error).rstrip('.')}. The scanner returned {count} assigned page(s), "
                          f"{incomplete} incomplete, {missing} missing, "
                          f"and {unassigned} unassigned fragment(s). Files were kept in {folder}. "
                          "Keep the files for inspection.")
                raise CaptureError(sane_client.scan_failure(detail)) from error
            if pages is None:
                detail = f"{str(error).rstrip('.')}. The {count} page(s) scanned so far were kept in {folder}."
                raise CaptureError(sane_client.scan_failure(detail)) from error
            if isinstance(error, ReviewStopped):
                raise ReviewStopped("Stopped before adding cards. Scanned pages saved for retry from files only. "
                                    "Check the saved originals. Do not reload.") from error
            raise CaptureError(
                f"The {count} scanned page(s) could not be added to the library ({type(error).__name__}: {error}). "
                f"They were kept in {folder}. Check the saved originals. Once the issue is resolved, "
                "import from that folder only. Do not reload.") from error
        finally:
            if rows is not None:
                try:
                    if _spool_snapshot(folder)[0] != original_dir:
                        raise CaptureError("The scan folder was replaced. Keep both copies.")
                    retire_saved_scan(library, folder)
                except (OSError, CaptureError) as error:
                    if on_saved:
                        on_saved(folder.name)
                    raise CaptureError(f"Cards were added. The transfer changed or could not be removed ({error}). "
                                       "Reconcile the saved scan without feeding again.") from error
            else:
                with contextlib.suppress(OSError, CaptureError):
                    empty = _spool_snapshot(folder)
                    allowed = {RUNNING_SCAN_FILE, "request.json", scanner_evidence.ACQUISITION,
                               scanner_evidence.SPOOL_ORIGIN}
                    if empty[0] == original_dir and empty[1].keys() <= allowed:
                        discard_saved_scan(library, folder, empty)
    return rows


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Scan cards, or import scans, into a card library", allow_abbrev=False)
    parser.add_argument("-l", "--library", action=ScanSetting, required=True, help="Folder of the card library")
    parser.add_argument("-b", "--batch", action=ScanSetting, required=True,
                        help="Name of the batch to add to. A confirmed saved scan keeps its original batch.")
    parser.add_argument("--from_folder", action=ScanSetting, default=None,
                        help="Import the scans in this folder instead of driving the scanner")
    parser.add_argument("--protected", action="store_true",
                        help="Keep originals and pause grading for all images in --from_folder taken through plastic")
    parser.add_argument("--single_sided", action="store_true", help="The scans show fronts only")
    parser.add_argument("--resolution", action=ScanSetting, type=int, default=DEFAULT_RESOLUTION,
                        help=f"Scan resolution in dpi when driving the scanner (default: {DEFAULT_RESOLUTION}, the "
                             "highest at which the FF-680W feeds at its fast speed)")
    parser.add_argument("--device", action=ScanSetting, default=None,
                        help="SANE device name for this load. Automatic selection needs exactly one Epson.")
    area = parser.add_mutually_exclusive_group()
    area.add_argument("--scan_area", action=ScanSetting, type=float, nargs=2, metavar=("WIDTH", "HEIGHT"),
                      default=DEFAULT_SCAN_AREA_MM,
                      help="Width and height in mm of the area that is scanned, centred on the feeder "
                           "(default: %(default)s, a card fed sideways)")
    area.add_argument("--full_area", action="store_true",
                      help="Scan the scanner's whole area instead of --scan_area (much slower)")
    parser.add_argument("--flip", action="store_true",
                        help="The cards were loaded the other way round: use this when the fronts come out "
                             "upside down")
    parser.add_argument("--driver_crop", action="store_true",
                        help="Ask the scanner driver to straighten and crop the cards")
    parser.add_argument("--confirm-loose", action="store_true",
                        help="Confirm one pass of inexpensive, flat, undamaged loose cards on plain uncoated paper. "
                             "Never feed sleeves, top loaders, other covers, plastic, valuable or damaged cards "
                             "or unknown stock.")
    parser.add_argument("--scanimage_option", action=ScanSetting, nargs=1, default=[],
                        help="Optional color depth setting. Only --scanimage_option=--depth=8 is accepted.")
    args = parser.parse_args(argv)
    # Path("") means the current directory. Validate the original argument first.
    args.library = Path(args.library)
    if args.from_folder is not None:
        args.from_folder = Path(args.from_folder)
    if args.protected and args.from_folder is None:
        parser.error("--protected requires --from_folder with saved images")
    if args.from_folder is None and not args.confirm_loose:
        parser.error("Check the load before using --confirm-loose. Keep valuable or protected cards out of the feeder.")

    try:
        if args.from_folder is not None:
            rows = import_folder(args.from_folder, args.library, args.batch, args.single_sided,
                                 protected=args.protected)
        else:
            rows = scan_into_library(args.library, args.batch, args.resolution, args.device, args.single_sided,
                                     args.driver_crop, tuple(args.scanimage_option),
                                     None if args.full_area else tuple(args.scan_area), args.flip,
                                     operator_confirmed=True, request_id=uuid.uuid4().hex)
    except (CaptureError, OSError) as error:
        raise SystemExit(str(error)) from error

    if not rows:
        raise SystemExit(ALREADY_ADDED if args.from_folder is not None else "No cards were scanned")
    to_review = [row for row in rows if row["status"] == STATUS_REVIEW]
    print(f"{len(rows)} card(s) added to batch {rows[0]['batch']}: {rows[0]['card_id']} to {rows[-1]['card_id']}")
    if count := sum(map(protection.held, rows)):
        print(f"{count} protected. Original pages saved. {protection.PAUSED}")
    if to_review:
        print(f"{len(to_review)} need a look (see the note column of {args.library / CATALOGUE_FILE}), "
              f"for example {to_review[0]['card_id']}: {to_review[0]['note']}")


if __name__ == "__main__":
    main()
