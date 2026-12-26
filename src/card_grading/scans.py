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
import struct
from pathlib import Path

import cv2
import numpy as np
from PIL import ExifTags, Image

SCAN_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp")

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
    """Max channel difference without allocating a full RGB float image for a 600 dpi feeder page."""
    distance = np.empty(scan.shape[:2], dtype=np.uint8)
    for first in range(0, len(scan), 256):
        block = scan[first:first + 256]
        distance[first:first + 256] = np.abs(block.astype(np.int16) - background).max(axis=2)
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


def extract_card(scan: np.ndarray, rectangle: tuple, margin: int = 0, *, portrait: bool = True) -> np.ndarray:
    """Straighten and extract a card. Scanner pages are turned to portrait by default.

    When ``margin`` is positive, each side that does not already touch the scan boundary is
    expanded outward by up to ``margin`` pixels (clamped to stay inside the scan) so the
    extracted image keeps a thin strip of scanner backing around the card's edges.
    """
    corners = cv2.boxPoints(rectangle)
    # Keep the four corners in cyclic clockwise order (screen coordinates: y down), starting from
    # top-left; sorting solely by sum/difference can pick the same corner twice near 45 degrees.
    edge1, edge2 = corners[1] - corners[0], corners[2] - corners[1]
    if edge1[0] * edge2[1] - edge1[1] * edge2[0] < 0:
        corners = corners[::-1]
    start = int(np.argmin(corners.sum(axis=1)))
    top_left, top_right, bottom_right, bottom_left = np.roll(corners, -start, axis=0)

    if margin > 0:
        scan_h, scan_w = scan.shape[:2]
        right_vec = top_right - top_left
        down_vec = bottom_left - top_left
        right_len = float(np.linalg.norm(right_vec))
        down_len = float(np.linalg.norm(down_vec))
        if right_len > 0 and down_len > 0:
            u = right_vec / right_len
            v = down_vec / down_len

            def _in_bounds(pts: list[np.ndarray]) -> bool:
                return all(0 <= p[0] <= scan_w - 1 and 0 <= p[1] <= scan_h - 1 for p in pts)

            def _max_step(p1: np.ndarray, p2: np.ndarray, direction: np.ndarray) -> float:
                for step in range(margin, 0, -1):
                    if _in_bounds([p1 + direction * step, p2 + direction * step]):
                        return float(step)
                return 0.0

            left_pad = _max_step(top_left, bottom_left, -u)
            right_pad = _max_step(top_right, bottom_right, u)
            top_pad = _max_step(top_left, top_right, -v)
            bottom_pad = _max_step(bottom_left, bottom_right, v)
            top_left = top_left - u * left_pad - v * top_pad
            top_right = top_right + u * right_pad - v * top_pad
            bottom_right = bottom_right + u * right_pad + v * bottom_pad
            bottom_left = bottom_left - u * left_pad + v * bottom_pad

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
    output_dir.mkdir(parents=True, exist_ok=True)
    for number, card in enumerate(cards, start=1):
        card.save(output_dir / f"{path.stem}_{number:02d}.jpg", quality=95,
                  **({"dpi": (dpi, dpi)} if dpi else {}))
    return len(cards), skipped


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Cut scans of several cards into one image per card")
    parser.add_argument("scans", type=Path, help="A scan, or a folder of scans")
    parser.add_argument("-o", "--output_dir", type=Path, required=True, help="Folder the card images are saved to")
    args = parser.parse_args(argv)

    if not args.scans.exists():
        raise SystemExit(f"Not found: {args.scans}")
    paths = ([args.scans] if args.scans.is_file()
             else sorted(path for path in args.scans.iterdir() if path.suffix.lower() in SCAN_SUFFIXES))
    if not paths:
        raise SystemExit(f"No scans found in {args.scans}")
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
