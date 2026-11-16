"""Scan cards with a sheet-fed duplex scanner, or import its scans, into a card library.

A library is a folder that holds one image of the front and one of the back of every card,
and a catalogue with one row per card:

    <library>/cards.csv
    <library>/images/<batch>/<batch>-0001_front.jpg
    <library>/images/<batch>/<batch>-0001_back.jpg

USAGE:
    # scan the cards in the feeder (Linux and macOS, needs SANE's scanimage; the Epson
    # FastFoto FF-680W is supported over USB). Feed the cards sideways, long edge first.
    card-grading-scan --library ./my_cards --batch box01

    # or import what the scanner's own software saved to a folder
    card-grading-scan --library ./my_cards --batch box01 --from_folder ./fastfoto_output

Running the command again with the same batch name adds to it, so a box can be scanned one
feeder load at a time. Every image is cropped to the card and turned upright where the card can
be told apart from its surroundings; cards that need a look are marked in the catalogue.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import duplicates, scans

CATALOGUE_FILE = "cards.csv"
# where the images that were turned afterwards are kept as they were scanned
ORIGINALS_DIR = "originals"
CATALOGUE_COLUMNS = ["card_id", "batch", "position", "front_file", "back_file", "dpi", "status", "note", "scanned_at"]
STATUS_OK, STATUS_REVIEW = "ok", "needs_review"

# 300 dpi is the highest resolution at which the FF-680W feeds at its fast speed (about half a
# second per card, both sides); from 360 dpi on it feeds about four times slower
DEFAULT_RESOLUTION = 300
# the scanner's document feeder does not go above this resolution
MAX_FEEDER_RESOLUTION = 600
# The part of the feeder that is scanned, in mm, centred on the feeder: enough for a card fed
# sideways. Scanning the scanner's whole area instead takes several times as long. The height is
# more than a card needs because the epsonds driver returns blank pages at 240 and 300 dpi when it
# is as short as 72 mm.
DEFAULT_SCAN_AREA_MM = (110.0, 100.0)
# scanners that `scanimage -L` may list before the card scanner; the first of these is preferred
PREFERRED_BACKENDS = ("epsonds:",)

# Epson FastFoto saves the back of a photo with this suffix, and an enhanced copy of the front with the other
BACK_SUFFIX, ENHANCED_SUFFIX = "_b", "_a"

# How far an image may be from the real card size (when it states its resolution) or from the
# proportions of a card (when it does not) and still count as showing exactly one card
CARD_SIZE_TOLERANCE = 0.05
CARD_ASPECT_TOLERANCE = 0.04

# A sheet-fed scanner shows the card in front of its light backing, and fills the part of the scan
# area that the card did not reach with pure white
PADDING_MIN_VALUE = 250        # every colour channel of a padding pixel is at least this
PADDING_ROW_FRACTION = 0.98    # a row is padding when this share of its pixels is
BACKING_STRIP_FRACTION = 0.02  # the backing colour is taken from strips this wide at the left and right
# How different from the backing (0-255) a pixel must be to count as card. Well below the difference
# of a white card border (about 50) and above that of the shadow along the card's edges (about 25).
BACKING_MIN_CONTRAST = 35


class CaptureError(Exception):
    """The scan or import could not be carried out."""


@dataclass(frozen=True)
class CardScan:
    """The scans of one card, as files that still have to be imported."""

    front: Path
    back: Path | None


def _natural_key(path: Path) -> list:
    """Sort key that puts page2 before page10."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.name)]


def pair_scans(paths: list[Path], single_sided: bool = False) -> list[CardScan]:
    """Work out which files are the front and the back of the same card.

    Two layouts are understood: Epson FastFoto's, where the back of ``name.jpg`` is ``name_b.jpg``
    (and ``name_a.jpg`` is an enhanced copy that is not needed), and a plain sequence of pages
    in which fronts and backs alternate, as a duplex scan produces.
    """
    by_stem = {path.stem: path for path in paths}
    backs = {stem for stem in by_stem if stem.endswith(BACK_SUFFIX) and stem[:-len(BACK_SUFFIX)] in by_stem}
    enhanced = {stem for stem in by_stem
                if stem.endswith(ENHANCED_SUFFIX) and stem[:-len(ENHANCED_SUFFIX)] in by_stem}
    if backs or enhanced:
        fronts = sorted((path for stem, path in by_stem.items() if stem not in backs | enhanced), key=_natural_key)
        return [CardScan(front, by_stem.get(front.stem + BACK_SUFFIX)) for front in fronts]

    ordered = sorted(paths, key=_natural_key)
    if single_sided:
        return [CardScan(front, None) for front in ordered]
    return [CardScan(ordered[i], ordered[i + 1] if i + 1 < len(ordered) else None)
            for i in range(0, len(ordered), 2)]


def _is_one_card(width: int, height: int, dpi: float | None) -> bool:
    """Whether an image of this size shows exactly one card, edge to edge."""
    short, long = sorted((width, height))
    if dpi:
        return (abs(short / (scans.CARD_SHORT_INCHES * dpi) - 1) <= CARD_SIZE_TOLERANCE
                and abs(long / (scans.CARD_LONG_INCHES * dpi) - 1) <= CARD_SIZE_TOLERANCE)
    return abs(short / long - scans.CARD_ASPECT) <= CARD_ASPECT_TOLERANCE


def feeder_card_mask(scan: np.ndarray) -> np.ndarray:
    """A mask (0/255) of the card on an RGB scan from a sheet-fed scanner.

    ``scans.card_mask`` expects a background that contrasts with the cards. Here the background is
    two things, the scanner's light backing and white padding, and a white-bordered card differs
    only a little from the backing: so the backing colour is measured at the sides of the scan,
    where no card is, and a fixed, low contrast to it counts as card.
    """
    height, width = scan.shape[:2]
    padding_rows = (scan.min(axis=2) >= PADDING_MIN_VALUE).mean(axis=1) >= PADDING_ROW_FRACTION
    if padding_rows.all():
        return np.zeros((height, width), np.uint8)
    strip = max(2, int(width * BACKING_STRIP_FRACTION))
    scanned = scan[~padding_rows]
    backing = np.median(np.concatenate([scanned[:, :strip].reshape(-1, 3), scanned[:, -strip:].reshape(-1, 3)]),
                        axis=0)
    distance = np.abs(scan.astype(np.int16) - backing).max(axis=2).astype(np.uint8)
    mask = (cv2.GaussianBlur(distance, (5, 5), 0) > BACKING_MIN_CONTRAST).astype(np.uint8) * 255
    mask[padding_rows] = 0

    # fill the parts of the card that happen to have the backing's colour, and drop specks
    size = max(3, int(min(height, width) * 0.01)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    return cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel), cv2.MORPH_OPEN, kernel)


def isolate_card(image: Image.Image) -> tuple[Image.Image, str]:
    """Crop an image to the card it shows and turn it upright.

    Returns the image and a note. The note is empty when the result shows exactly one card;
    otherwise the image is returned whole and the note says what needs a look.
    """
    dpi = scans.stated_dpi(image)
    image = image.convert("RGB")
    if _is_one_card(image.width, image.height, dpi):
        return (image.rotate(-90, expand=True) if image.width > image.height else image), ""

    scan = np.asarray(image)
    rectangles, _ = scans.find_cards(scan, dpi, size_tolerance=CARD_SIZE_TOLERANCE)
    if not rectangles:
        # the way a sheet-fed scanner shows a card
        rectangles, _ = scans.find_cards(scan, dpi, size_tolerance=CARD_SIZE_TOLERANCE, mask=feeder_card_mask(scan))
    if len(rectangles) == 1:
        return Image.fromarray(scans.extract_card(scan, rectangles[0])), ""
    if not rectangles:
        return image, "no card could be told apart from the background"
    return image, f"{len(rectangles)} cards in one image"


def find_scanner() -> str | None:
    """The SANE name of the card scanner, or None to leave the choice to ``scanimage``.

    ``scanimage`` uses the first scanner it finds, which may be a network printer.
    """
    try:
        result = subprocess.run(["scanimage", "-f", "%d%n"], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return None   # scan_pages reports this
    devices = (result.stdout or "").split()
    return next((name for name in devices if name.startswith(PREFERRED_BACKENDS)), None)


def scan_pages(folder: Path, resolution: int = DEFAULT_RESOLUTION, device: str | None = None,
               duplex: bool = True, driver_crop: bool = False, extra_options: tuple[str, ...] = (),
               scan_area_mm: tuple[float, float] | None = DEFAULT_SCAN_AREA_MM) -> list[Path]:
    """Scan everything in the scanner's feeder into ``folder`` with SANE's ``scanimage``. Returns the pages.

    With ``duplex`` the pages alternate between fronts and backs. ``scan_area_mm`` is the width and
    height that is scanned; None scans the scanner's whole area.
    """
    if resolution > MAX_FEEDER_RESOLUTION:
        raise CaptureError(f"The document feeder scans at {MAX_FEEDER_RESOLUTION} dpi at most")
    device = device or find_scanner()
    # uncompressed TIFF: compressing PNGs takes scanimage longer than the scanner needs for a card
    command = ["scanimage", "--source", "ADF Duplex" if duplex else "ADF Front", "--mode", "Color",
               "--resolution", str(resolution), "--format=tiff", f"--batch={folder / 'page_%04d.tif'}"]
    if device:
        command[1:1] = ["--device-name", device]
    if scan_area_mm:
        command += ["-x", f"{scan_area_mm[0]:g}", "-y", f"{scan_area_mm[1]:g}"]
    if driver_crop:
        # let the scanner driver straighten each card and crop to it
        command += ["--adf-skew=yes", "--adf-crp=yes"]
    command += list(extra_options)
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except FileNotFoundError as error:
        raise CaptureError(
            "scanimage was not found. Direct scanning needs SANE (the sane-backends package on Linux and macOS). "
            "Otherwise scan with the scanner's own software and import its folder with --from_folder.") from error
    pages = sorted(folder.glob("page_*.tif"), key=_natural_key)
    if not pages:
        # scanimage also ends with an error when the feeder runs empty, so only this case is a failure
        raise CaptureError(f"The scanner returned no pages. scanimage said: {result.stderr.strip() or 'nothing'}")
    return pages


def _read_catalogue(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def write_catalogue(path: Path, columns: list[str], rows: list[dict]) -> None:
    """Replace a catalogue. It is written beside itself first, so that it is never half written."""
    temporary = path.with_suffix(".csv.tmp")
    with open(temporary, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, restval="")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(temporary, path)


def keep_original(library: Path, file: str) -> None:
    """Keep a copy of an image of the library as it was scanned, before it is changed.

    Turning an image saves it again, which costs a little of its detail every time. The first
    time, the image goes to ``<library>/originals`` under the same batch and name, and that copy
    is never written to again.
    """
    kept = library / ORIGINALS_DIR / Path(file).relative_to("images")
    if not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(library / file, kept)


def check_batch_name(batch: str) -> None:
    """Batch names become folder and file names, so they are kept simple."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", batch):
        raise CaptureError("A batch name may only hold letters, digits, dots, dashes and underscores")


def import_cards(card_scans: list[CardScan], library: Path, batch: str, dpi: float | None = None,
                 turned_sides: tuple[str, ...] = ()) -> list[dict]:
    """Add scanned cards to a library. Returns the catalogue rows that were added.

    ``dpi`` is the resolution of images that do not state their own. The sides in ``turned_sides``
    ("front", "back") are turned by 180 degrees once they are cropped to the card.
    """
    fallback_dpi = dpi
    check_batch_name(batch)
    catalogue_path = library / CATALOGUE_FILE
    existing = _read_catalogue(catalogue_path)
    position = max((int(row["position"]) for row in existing if row["batch"] == batch), default=0)
    image_dir = library / "images" / batch
    image_dir.mkdir(parents=True, exist_ok=True)
    scanned_at = datetime.datetime.now().isoformat(timespec="seconds")

    rows = []
    for card_scan in card_scans:
        position += 1
        card_id = f"{batch}-{position:04d}"
        row = {"card_id": card_id, "batch": batch, "position": position, "scanned_at": scanned_at}
        notes = []
        for side, source in (("front", card_scan.front), ("back", card_scan.back)):
            if source is None:
                notes.append(f"no {side} image")
                continue
            with Image.open(source) as image:
                dpi = scans.stated_dpi(image)
                if not dpi and fallback_dpi:
                    dpi = fallback_dpi
                    image.info["dpi"] = (dpi, dpi)
                card, note = isolate_card(image)
            if side in turned_sides and not note:
                card = card.rotate(180)
            file_name = f"{card_id}_{side}.jpg"
            card.save(image_dir / file_name, quality=95, **({"dpi": (dpi, dpi)} if dpi else {}))
            row[f"{side}_file"] = f"images/{batch}/{file_name}"
            row["dpi"] = round(dpi) if dpi else ""
            if note:
                notes.append(f"{side}: {note}")
        row["status"] = STATUS_REVIEW if notes else STATUS_OK
        row["note"] = "; ".join(notes)
        rows.append(row)

    # the whole catalogue is written again: the look-alikes may add columns to it, and a catalogue
    # that other commands have added columns to keeps those
    catalogue = existing + rows
    duplicates.mark_look_alikes(library, catalogue)
    columns = list(existing[0]) if existing else list(CATALOGUE_COLUMNS)
    columns += [column for column in duplicates.DUPLICATE_COLUMNS if column not in columns]
    write_catalogue(catalogue_path, columns, catalogue)
    return rows


def import_folder(folder: Path, library: Path, batch: str, single_sided: bool = False) -> list[dict]:
    """Import the scans that scanner software saved to a folder."""
    check_batch_name(batch)
    paths = [path for path in folder.iterdir() if path.suffix.lower() in scans.SCAN_SUFFIXES]
    if not paths:
        raise CaptureError(f"No scans found in {folder}")
    return import_cards(pair_scans(paths, single_sided), library, batch)


def scan_into_library(library: Path, batch: str, resolution: int = DEFAULT_RESOLUTION, device: str | None = None,
                      single_sided: bool = False, driver_crop: bool = False,
                      extra_options: tuple[str, ...] = (),
                      scan_area_mm: tuple[float, float] | None = DEFAULT_SCAN_AREA_MM,
                      flip: bool = False) -> list[dict]:
    """Scan the cards in the feeder and add them to a library.

    A card that is fed sideways has its top at one side of the scan of its front and at the other
    side of the scan of its back, so turning both the same way leaves one of them upside down:
    the front, unless ``flip`` says that the cards were loaded the other way round.
    """
    check_batch_name(batch)   # before the scan, so that a typo does not cost a feeder load
    with tempfile.TemporaryDirectory() as temporary:
        pages = scan_pages(Path(temporary), resolution, device, duplex=not single_sided,
                           driver_crop=driver_crop, extra_options=extra_options, scan_area_mm=scan_area_mm)
        return import_cards(pair_scans(pages, single_sided), library, batch, dpi=resolution,
                            turned_sides=("back",) if flip else ("front",))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Scan cards, or import scans, into a card library")
    parser.add_argument("-l", "--library", type=Path, required=True, help="Folder of the card library")
    parser.add_argument("-b", "--batch", required=True,
                        help="Name for this group of cards, e.g. the box they are in; an existing batch is added to")
    parser.add_argument("--from_folder", type=Path, default=None,
                        help="Import the scans in this folder instead of driving the scanner")
    parser.add_argument("--single_sided", action="store_true", help="The scans show fronts only")
    parser.add_argument("--resolution", type=int, default=DEFAULT_RESOLUTION,
                        help=f"Scan resolution in dpi when driving the scanner (default: {DEFAULT_RESOLUTION}, the "
                             "highest at which the FF-680W feeds at its fast speed)")
    parser.add_argument("--device", default=None,
                        help="SANE device name of the scanner (see: scanimage -L); default: the first Epson "
                             "document scanner, else the first scanner found")
    parser.add_argument("--scan_area", type=float, nargs=2, metavar=("WIDTH", "HEIGHT"),
                        default=DEFAULT_SCAN_AREA_MM,
                        help="Width and height in mm of the area that is scanned, centred on the feeder "
                             "(default: %(default)s, a card fed sideways)")
    parser.add_argument("--full_area", action="store_true",
                        help="Scan the scanner's whole area instead of --scan_area (much slower)")
    parser.add_argument("--flip", action="store_true",
                        help="The cards were loaded the other way round: use this when the fronts come out "
                             "upside down")
    parser.add_argument("--driver_crop", action="store_true",
                        help="Ask the scanner driver to straighten and crop the cards")
    parser.add_argument("--scanimage_option", action="append", default=[],
                        help="Extra option passed on to scanimage, e.g. --scanimage_option=--depth=8 (repeatable)")
    args = parser.parse_args(argv)

    try:
        if args.from_folder is not None:
            rows = import_folder(args.from_folder, args.library, args.batch, args.single_sided)
        else:
            rows = scan_into_library(args.library, args.batch, args.resolution, args.device, args.single_sided,
                                     args.driver_crop, tuple(args.scanimage_option),
                                     None if args.full_area else tuple(args.scan_area), args.flip)
    except CaptureError as error:
        raise SystemExit(str(error)) from error

    if not rows:
        raise SystemExit("No cards were scanned")
    to_review = [row for row in rows if row["status"] == STATUS_REVIEW]
    print(f"{len(rows)} card(s) added to batch {args.batch}: {rows[0]['card_id']} to {rows[-1]['card_id']}")
    if to_review:
        print(f"{len(to_review)} need a look (see the note column of {args.library / CATALOGUE_FILE}), "
              f"for example {to_review[0]['card_id']}: {to_review[0]['note']}")


if __name__ == "__main__":
    main()
