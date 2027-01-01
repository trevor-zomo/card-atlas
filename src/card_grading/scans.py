"""Cut a scan of several cards into one straightened image per card.

USAGE:
    card-grading-split-scan ./scans --output_dir ./cards

Lay the cards on the scanner, or photograph them from straight above, on a plain background
that contrasts with the edges of the cards (black paper behind white-bordered cards, for
example) and leave a gap between the cards. Every card that is found is saved as
``<scan name>_<number>.jpg``, numbered row by row from the top left, turned upright
(portrait) and cropped to its edges.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import stat
import struct
import unicodedata
from pathlib import Path

import cv2
import numpy as np
from PIL import ExifTags, Image

from card_grading.scan_arguments import ScanSetting

SCAN_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp")

# Keep the feed direction with its own crop. It follows the image if faces
# are swapped, a rescan is paired or the original is restored.
_FEED_EDGES = ("top", "right", "bottom", "left")
_EDGE_COMMENTS = {edge: f"CardAtlas feed edge: {edge}".encode("ascii") for edge in _FEED_EDGES}


def feed_edge(image: Image.Image) -> str:
    """Only recognise the four exact markers written by the feeder cropper."""
    return next((edge for edge, data in _EDGE_COMMENTS.items() if image.info.get("comment") == data), "")


def mark_edge(image: Image.Image, edge: str) -> None:
    image.info["comment"] = _EDGE_COMMENTS[edge]


def rotated_card(image: Image.Image, clockwise: int) -> Image.Image:
    """Rotate the card and its recorded leading edge together."""
    turned = image.rotate(-clockwise, expand=True)
    if edge := feed_edge(image):
        mark_edge(turned, _FEED_EDGES[(_FEED_EDGES.index(edge) + clockwise // 90) % 4])
    return turned

# A standard card is 2.5 x 3.5 inches
CARD_SHORT_INCHES, CARD_LONG_INCHES = 2.5, 3.5
CARD_ASPECT = CARD_SHORT_INCHES / CARD_LONG_INCHES
# The sizes that cards come in, by name: the 1975 Topps Mini is the same card at nine tenths of the
# standard size, 2.25 x 3.125 inches
STANDARD, MINI = "standard", "mini"
CARD_SIZES_INCHES = {STANDARD: (CARD_SHORT_INCHES, CARD_LONG_INCHES), MINI: (2.25, 3.125)}
ASPECT_TOLERANCE = 0.10   # accepted difference between a region's short/long ratio and a card's
SIZE_TOLERANCE = 0.15     # accepted difference from the real card size, when the scan states its resolution

# Regions smaller than this share of the scan are dust or specks, not cards
MIN_CARD_AREA_FRACTION = 0.01
# A card fills the rectangle around it; lower values mean an odd shape (a torn or cut-off card)
MIN_RECTANGLE_FILL = 0.85
# Without a stated resolution: a region this many times larger than the typical card is several cards touching
MAX_AREA_RATIO = 1.6

# The background colour is taken from a frame this wide around the edge of the scan
BACKGROUND_FRAME_FRACTION = 0.02
# How different from the background (0-255) a pixel must be to count as part of a card
MIN_CONTRAST = 25
# Limit temporary colour arrays when several high-resolution pages are cropped at once.
STRIP_ROWS = 256


def card_size(short: float, long: float, dpi: float, tolerance: float, sides: int = 2) -> str | None:
    """The name of the card size that a region of ``short`` by ``long`` pixels best fits, or None.

    ``sides`` is how many of the two have to fit: both, or the long one only. When tolerances
    overlap between sizes (such as standard and mini), the closest fit wins.
    """
    best_name: str | None = None
    best_error = float("inf")
    for name, (short_inches, long_inches) in CARD_SIZES_INCHES.items():
        long_err = abs(long / (long_inches * dpi) - 1)
        short_err = abs(short / (short_inches * dpi) - 1)
        if long_err <= tolerance and (sides < 2 or short_err <= tolerance):
            error = max(long_err, short_err) if sides >= 2 else long_err
            if error < best_error:
                best_error = error
                best_name = name
    return best_name


def background_distance(scan: np.ndarray, background: np.ndarray) -> np.ndarray:
    """Max channel distance from a measured RGB background, one strip at a time.

    A median can fall halfway between two bytes. Truncate the absolute difference,
    just as for the final mask, rather than rounding the background colour.
    """
    levels = np.arange(256, dtype=np.int16)[:, None]
    table = np.abs(levels - background).astype(np.uint8).reshape(256, 1, 3)
    distance = np.empty(scan.shape[:2], dtype=np.uint8)
    for first in range(0, len(scan), STRIP_ROWS):
        block = scan[first:first + STRIP_ROWS]
        target = distance[first:first + STRIP_ROWS]
        if block.dtype != np.uint8 or not block.size:
            target[:] = np.abs(block.astype(np.int16) - background).max(axis=2)
            continue
        red, green, blue = cv2.split(cv2.LUT(block, table))
        cv2.max(red, green, dst=red)
        cv2.max(red, blue, dst=target)
    return distance


def card_mask(scan: np.ndarray) -> np.ndarray:
    """A mask (0/255) of the pixels of an RGB scan that do not look like its background."""
    height, width = scan.shape[:2]
    margin = max(2, int(min(height, width) * BACKGROUND_FRAME_FRACTION))
    frame = np.concatenate([scan[:margin].reshape(-1, 3), scan[-margin:].reshape(-1, 3),
                            scan[:, :margin].reshape(-1, 3), scan[:, -margin:].reshape(-1, 3)])
    background = np.median(frame, axis=0)

    distance = background_distance(scan, background)
    distance = cv2.GaussianBlur(distance, (5, 5), 0)
    threshold, _ = cv2.threshold(distance, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = (distance > max(threshold, MIN_CONTRAST)).astype(np.uint8) * 255

    # remove specks and thin bridges between cards
    size = max(3, int(min(height, width) * 0.005)) | 1
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (size, size)))


def find_cards(scan: np.ndarray, dpi: float | None = None, size_tolerance: float = SIZE_TOLERANCE,
               mask: np.ndarray | None = None) -> tuple[list[tuple], int]:
    """Find the cards on an RGB scan.

    Returns the rotated rectangles around the cards (as OpenCV gives them: centre, size, angle),
    row by row from the top left, and the number of card-sized regions that were left out
    because they are not shaped or sized like one card. ``mask`` (0/255) says which pixels belong
    to cards; by default ``card_mask`` works it out.
    """
    mask = card_mask(scan) if mask is None else mask
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    min_area = MIN_CARD_AREA_FRACTION * scan.shape[0] * scan.shape[1]

    candidates = []
    skipped = 0
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < min_area:
            continue
        rectangle = cv2.minAreaRect(contour)
        short, long = sorted(rectangle[1])
        card_shaped = (abs(short / long - CARD_ASPECT) <= ASPECT_TOLERANCE
                       and area / (short * long) >= MIN_RECTANGLE_FILL)
        if card_shaped and dpi:
            card_shaped = card_size(short, long, dpi, size_tolerance, sides=1) is not None
        if card_shaped:
            candidates.append(rectangle)
        else:
            skipped += 1

    if not dpi and candidates:
        # two cards side by side have nearly the proportions of one card, so compare the sizes
        typical_area = float(np.median([rect[1][0] * rect[1][1] for rect in candidates]))
        cards = [rect for rect in candidates if rect[1][0] * rect[1][1] <= MAX_AREA_RATIO * typical_area]
        skipped += len(candidates) - len(cards)
    else:
        cards = candidates
    return _in_reading_order(cards), skipped


def _in_reading_order(rectangles: list[tuple]) -> list[tuple]:
    """Sort rectangles row by row from the top, and from left to right within a row."""
    if not rectangles:
        return []
    row_height = float(np.median([max(rect[1]) for rect in rectangles]))
    rows: list[list[tuple]] = []
    for rect in sorted(rectangles, key=lambda rect: rect[0][1]):
        if rows and rect[0][1] - rows[-1][0][0][1] < row_height / 2:
            rows[-1].append(rect)
        else:
            rows.append([rect])
    return [rect for row in rows for rect in sorted(row, key=lambda rect: rect[0][0])]


def ordered_corners(rectangle: tuple) -> np.ndarray:
    """Clockwise in the original scan, starting at top left."""
    corners = cv2.boxPoints(rectangle)
    # Keep the four corners in cyclic clockwise order (screen coordinates: y down), starting from
    # top-left; sorting solely by sum/difference can pick the same corner twice near 45 degrees.
    edge1, edge2 = corners[1] - corners[0], corners[2] - corners[1]
    if edge1[0] * edge2[1] - edge1[1] * edge2[0] < 0:
        corners = corners[::-1]
    start = int(np.argmin(corners.sum(axis=1)))
    return np.roll(corners, -start, axis=0)


def _with_margin(corners: np.ndarray, width: int, height: int, margin: int) -> np.ndarray:
    """Expand the four sides in the card's axes, checking their *combined* displacement.

    A side enlarged in isolation may fit, yet push its shared tip off the page
    when the neighbouring side is enlarged too. Spend the available pixels on
    the sides first, then the leading and trailing edges at their new endpoints.
    """
    result = corners.copy()
    limit = np.array([width - 1, height - 1])
    right, down = corners[1] - corners[0], corners[3] - corners[0]
    for indices, vector in (([0, 3], -right), ([1, 2], right), ([0, 1], -down), ([3, 2], down)):
        length = np.linalg.norm(vector)
        if not length:
            continue
        direction = vector / length
        edge = result[indices]
        # A fitted tip can already lie past the first or last scanned row.
        # Keep the side backing beside it without reaching any farther out.
        # For a subpixel vertical displacement, extend along the same rows.
        lower, upper = np.minimum(edge, 0), np.maximum(edge, limit)
        for step in range(margin, 0, -1):
            expanded = edge + direction * step
            if (abs(direction[0]) > abs(direction[1]) and abs(direction[1] * step) <= 1
                    and (expanded[:, 1].min() < 0 or expanded[:, 1].max() > height - 1)):
                expanded[:, 1] = edge[:, 1]
            if (expanded >= lower - 0.001).all() and (expanded <= upper + 0.001).all():
                result[indices] = expanded
                break
    return result


def extract_card(scan: np.ndarray, rectangle: tuple, margin: int = 0, *, portrait: bool = True) -> np.ndarray:
    """Straighten a card with up to ``margin`` real pixels of backing. Turn to portrait by default."""
    corners = ordered_corners(rectangle)
    if margin > 0:
        corners = _with_margin(corners, scan.shape[1], scan.shape[0], margin)
    top_left, top_right, bottom_right, bottom_left = corners
    width = max(1, int(round(max(np.linalg.norm(top_right - top_left), np.linalg.norm(bottom_right - bottom_left)))))
    height = max(1, int(round(max(np.linalg.norm(bottom_left - top_left), np.linalg.norm(bottom_right - top_right)))))
    target = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    transform = cv2.getPerspectiveTransform(np.float32([top_left, top_right, bottom_right, bottom_left]), target)
    card = cv2.warpPerspective(scan, transform, (width, height), flags=cv2.INTER_CUBIC)
    return cv2.rotate(card, cv2.ROTATE_90_CLOCKWISE) if portrait and width > height else card


def _from_camera(image: Image.Image) -> bool:
    """Whether a camera took the image: only a camera notes how long it exposed it."""
    try:
        return ExifTags.Base.ExposureTime in image.getexif().get_ifd(ExifTags.IFD.Exif)
    except (OSError, SyntaxError, ValueError, KeyError, TypeError, struct.error):   # a note that cannot be read
        return False


def valid_dpi(value) -> float:
    """An implausible, nonfinite or malformed density must never set a physical scale."""
    try:
        dpi = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return dpi if 150 <= dpi <= 2400 else 0.0


def conflicting_dpi(image: Image.Image, declared: float = 0) -> bool:
    """Distinguish contradictory density tags from an uncalibrated camera or ordinary 72 dpi export."""
    raw = image.info.get("dpi")
    if not isinstance(raw, (tuple, list)) or len(raw) != 2 or _from_camera(image):
        return False
    x, y = map(valid_dpi, raw)
    if not x and not y:
        return False
    if (not x or not y or abs(y / x - 1) > .01
            or declared and any(abs(d / declared - 1) > .01 for d in (x, y))):
        return True
    # JPEG/JFIF and PNG density may coexist with a different EXIF scale.
    # Ignore print defaults, but never let a valid scanner density hide a
    # conflicting physical resolution that will be lost in the working JPEG.
    try:
        tags = image.getexif()
        factor = {2: 1., 3: 2.54}.get(tags.get(ExifTags.Base.ResolutionUnit))
        if factor and ExifTags.Base.XResolution in tags and ExifTags.Base.YResolution in tags:
            a, b = (valid_dpi(float(tags[k]) * factor) for k in (
                ExifTags.Base.XResolution, ExifTags.Base.YResolution))
            return bool((a or b) and (not a or not b or abs(b / a - 1) > .01
                                      or abs(a / x - 1) > .01 or abs(b / y - 1) > .01))
    except (OSError, SyntaxError, ValueError, KeyError, TypeError, OverflowError, struct.error):
        pass
    return False


def calibrated_size(image: Image.Image, dpi: float | None) -> str:
    """A tight two-axis fit can distinguish standard and Mini stock. Abstain on camera density."""
    stated = stated_dpi(image)
    if not dpi or not 200 <= dpi <= 2400 or not stated:
        return ""
    if any(abs(axis / dpi - 1) > 0.01 for axis in image.info["dpi"]):
        return ""
    return card_size(*sorted(image.size), dpi, tolerance=0.049) or ""


def scale_conflict(row: dict, *images: Image.Image | None) -> bool:
    """Check an unresized crop against both axes of its recorded physical size, in either orientation."""
    if row.get("capture_source") == "photo":
        return False
    declared = valid_dpi(row.get("dpi"))
    if not declared and row.get("dpi") not in (None, ""):
        return True
    inches = CARD_SIZES_INCHES.get(row.get("card_size"))
    size = row.get("card_size") if inches else ""
    for image in images:
        if image is None:
            continue
        # A replacement camera photo cannot inherit the scanner calibration of this row.
        if (declared and _from_camera(image)) or conflicting_dpi(image, declared):
            return True
        if observed := calibrated_size(image, declared):
            if size and observed != size:
                return True
            size = observed
        if inches and (dpi := declared or stated_dpi(image)):
            if any(abs(px / (length * dpi) - 1) > SIZE_TOLERANCE
                   for px, length in zip(sorted(image.size), inches, strict=True)):
                return True
    return False


def stated_dpi(image: Image.Image) -> float | None:
    """The resolution an image file states, or ``None`` when it states none that can be trusted.

    What a camera writes there (300 or 350 with many) is how to print the picture, not how large the card is.
    """
    raw = image.info.get("dpi")
    # Both axes must agree. A JPEG's default 72/96 dpi or a nonsquare pixel
    # density is not a calibration, even if one axis looks plausible.
    if not isinstance(raw, (tuple, list)) or len(raw) != 2:
        return None
    try:
        x, y = map(float, raw)
    except (ValueError, TypeError, OverflowError):
        return None
    trusted = 150 <= x <= 2400 and 150 <= y <= 2400 and abs(y / x - 1) <= 0.01
    return x if trusted and not _from_camera(image) else None


def split_scan(image: Image.Image) -> tuple[list[Image.Image], int]:
    """The cards on a scan as separate images, and the number of card-sized regions that were left out."""
    scan = np.asarray(image.convert("RGB"))
    rectangles, skipped = find_cards(scan, stated_dpi(image))
    return [Image.fromarray(extract_card(scan, rectangle)) for rectangle in rectangles], skipped


def split_scan_file(path: Path, output_dir: Path) -> tuple[int, int]:
    """Save every card on a scan into ``output_dir``. Returns the number saved and the number left out."""
    with Image.open(path) as image:
        dpi = stated_dpi(image)
        cards, skipped = split_scan(image)
    if output_dir.is_symlink():
        raise ValueError("Choose an output folder that is not a link.")
    output_dir.mkdir(parents=True, exist_ok=True)
    # Check every slot before saving the first crop. Repeating the same split
    # may reuse identical files, but must never write through to an original.
    pending = []
    for number, card in enumerate(cards, start=1):
        target = output_dir / f"{path.stem}_{number:02d}.jpg"
        encoded = io.BytesIO()
        card.save(encoded, format="JPEG", quality=95, **({"dpi": (dpi, dpi)} if dpi else {}))
        data = encoded.getvalue()
        try:
            info = target.lstat()
        except FileNotFoundError:
            pending.append((target, data))
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(data)
                or target.read_bytes() != data):
            raise ValueError(f"Cannot replace {target.name}. Choose another output folder.")
    for target, data in pending:
        created = None
        try:
            with target.open("xb") as stream:
                created = os.fstat(stream.fileno())
                stream.write(data)
        except OSError:
            # A full disk must not strand a partial JPEG in the next retry.
            with contextlib.suppress(OSError):
                if created and os.path.samestat(created, target.lstat()):
                    target.unlink()
            raise
    return len(cards), skipped


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Cut scans of several cards into one image per card")
    parser.add_argument("scans", action=ScanSetting, help="A scan, or a folder of scans")
    parser.add_argument("-o", "--output_dir", action=ScanSetting, required=True, help="Folder for the card images")
    args = parser.parse_args(argv)
    args.scans, args.output_dir = Path(args.scans), Path(args.output_dir)

    if not args.scans.exists():
        raise SystemExit(f"Not found: {args.scans}")
    paths = ([args.scans] if args.scans.is_file()
             else sorted(path for path in args.scans.iterdir() if path.suffix.lower() in SCAN_SUFFIXES))
    if not paths:
        raise SystemExit(f"No scans found in {args.scans}")
    if args.scans.is_dir() and args.output_dir.is_dir() and args.scans.samefile(args.output_dir):
        raise SystemExit("Keep numbered crops in a separate folder from the source scans.")
    # A saved transfer can contain both the TIFF and its raw JPEG. Both
    # would otherwise write to the same numbered output names.
    sources = {}
    for path in paths:
        key = unicodedata.normalize("NFC", path.stem).casefold()
        if key in sources:
            raise SystemExit(f"{sources[key]} and {path.name} would save to the same names. Choose one file per scan.")
        sources[key] = path.name
    total, unreadable = 0, []
    for path in paths:
        try:
            saved, skipped = split_scan_file(path, args.output_dir)
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            print(f"{path.name}: {error}")
            unreadable.append(path.name)
            continue
        total += saved
        note = (f" ({skipped} region(s) left out: not the shape or size of one card - "
                f"are cards touching or cut off?)" if skipped else "")
        print(f"{path.name}: {saved} card(s){note}")
    print(f"{total} card image(s) saved to {args.output_dir}")
    if unreadable:
        raise SystemExit(f"{len(unreadable)} scan(s) could not be cut: {', '.join(unreadable)}")


if __name__ == "__main__":
    main()
