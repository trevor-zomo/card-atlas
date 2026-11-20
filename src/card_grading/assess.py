"""Assess a folder of card images for border centring.

USAGE:
    card-grading-assess --images ./cards --output assessment.csv
    card-grading-assess --images ./my_cards/images --pattern "*_front.jpg" --output assessment.csv

Every image should show one card (see ``card-grading-split-scan``). The result is a
spreadsheet (CSV) with one row per image:

- ``centering_left_right`` / ``centering_top_bottom``: the borders as shares, e.g. ``45/55``
  (empty when the card has no measurable border), and ``centering_worst``, the larger
  share of the more off-centre direction (50 is perfectly centred)
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from card_grading.centering import measure_centering, scan_start

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
CENTERING_COLUMNS = ["centering_left_right", "centering_top_bottom", "centering_worst"]


def find_images(folder: Path, pattern: str = "*") -> list[Path]:
    """The image files in a folder and its subfolders whose names match the pattern, sorted by path."""
    return sorted(path for path in folder.rglob(pattern)
                  if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES)


def centering_row(path: Path, cut_off: bool = False) -> dict:
    """The centring columns of the image of a front. ``cut_off`` says that its scan may not show the
    edge that went into the scanner first (see ``centering.scan_start``)."""
    try:
        with Image.open(path) as image:
            centering = measure_centering(image, scan_start(image) if cut_off else "")
    except (UnidentifiedImageError, OSError):
        centering = None
    if centering is None:
        return {}
    return {"centering_left_right": centering.left_right, "centering_top_bottom": centering.top_bottom,
            "centering_worst": f"{centering.worst:.0f}"}


def assess(images_dir: Path, output: Path, pattern: str = "*") -> int:
    """Write the centring assessment of every matching image in ``images_dir`` to ``output``. Returns count."""
    paths = find_images(images_dir, pattern)
    rows = [{"file": str(path.relative_to(images_dir))} | centering_row(path) for path in paths]
    columns = ["file"] + CENTERING_COLUMNS
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, restval="")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Measure the centring of card images in a folder")
    parser.add_argument("-i", "--images", type=Path, required=True, help="Folder of card images, one card per image")
    parser.add_argument("-o", "--output", type=Path, required=True, help="CSV file to write")
    parser.add_argument("-p", "--pattern", default="*",
                        help="Only assess files whose name matches, e.g. '*_front.jpg' for the fronts in a library")
    args = parser.parse_args(argv)
    if not args.images.is_dir():
        raise SystemExit(f"Not a folder: {args.images}")
    count = assess(args.images, args.output, args.pattern)
    print(f"{count} image(s) assessed, results in {args.output}")


if __name__ == "__main__":
    main()
