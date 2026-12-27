"""Offline image checks for the single-card FF-680W start-position experiment."""

from __future__ import annotations

import filecmp
import json
import os
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from card_grading import capture, card_driver, rgb, scans

DPI = 600
WINDOW = [1251, 0, 2592, 2362]
EARLY_CODES = (-50, -50)
# At 600 dpi the observed displacement was 29 rows. Allow at most the
# nominal 0.050 inch shift, never the whole area beyond the paper end.
ADVANCE_ROWS = round(-EARLY_CODES[0] * DPI / 1000)


def crosses_paper_end(image: Image.Image, end: int) -> bool:
    """Require one continuous card across PEN, then a verified strip of real backing."""
    stop = end + ADVANCE_ROWS
    if (image.mode != "RGB" or image.size != tuple(WINDOW[2:]) or end < image.height // 2
            or not card_driver._backing_after_end(image, stop)):
        return False
    # An earlier optical start can move the card through the marker while
    # the marker stays fixed. No fill or repeated JPEG block may pad the join.
    depth = round(DPI * capture.TIP_SPAN_MM / 25.4)
    if not card_driver.textured_rows(image.crop((0, end - depth, image.width, image.height))):
        return False
    page = capture.PageAnalysis(image)
    page.dpi = DPI  # The verified window is authoritative, regardless of the JPEG density tag.
    if page.backing is None or page.backing.padding_rows.any() or len(page.feeder_rectangles) != 1:
        return False
    top, _, right, left = scans.ordered_corners(page.feeder_rectangles[0])
    short, long = np.linalg.norm(right - left), np.linalg.norm(left - top)
    if (scans.card_size(short, long, DPI, capture.CARD_SIZE_TOLERANCE) != scans.STANDARD
            or not end <= max(left[1], right[1]) < stop):
        return False
    # Most of the card's width must already be present immediately before
    # the marker and continue across it. Reject a separate sheet or patch.
    band = page.pixels[end - depth:stop]
    mask = rgb.outside_mask(band, page.backing.colour, capture.BACKING_MIN_CONTRAST)
    if mask[:depth + 1].all(axis=0).sum() < short / 2:
        return False
    solid = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(solid)
    if count != 2:  # backing plus the single crossing
        return False
    x, y, width, height, _ = stats[1]
    return bool(y == 0 and depth < height < len(band) and x >= left[0] - depth
                and x + width <= right[0] + depth)


def stage_pages(folder: Path, stage: Path, codes: list[int], driver: dict) -> list[Path]:
    """Use verified JPEG data only. Never shrink a page or edit an original transfer."""
    expected = {f"page_{n:04d}.{ext}" for n in (1, 2) for ext in ("jpg", "tif")}
    if {p.name for p in folder.glob("page_*") if p.suffix in (".jpg", ".tif")} != expected:
        raise ValueError("Expected exactly one saved trial pair")
    pages = []
    for number, page in enumerate(driver["pages"], 1):
        source = folder / f"page_{number:04d}.tif"
        jpeg = source.with_suffix(".jpg")
        if (source.is_symlink() or jpeg.is_symlink() or not source.is_file() or not jpeg.is_file()
                or jpeg.stat().st_size != page["bytes"] or not 0 < page["bytes"] <= card_driver.MAX_BYTES):
            raise ValueError("Missing or changed trial images")
        target = stage / source.name
        end = page["expected_lines"]
        with Image.open(jpeg, formats=["JPEG"]) as image, Image.open(source, formats=["TIFF"]) as saved:
            if (image.mode != "RGB" or image.size != tuple(WINDOW[2:])
                    or image.quantization != card_driver._jpeg_tables(100)
                    or saved.mode != "RGB" or scans.stated_dpi(saved) != DPI
                    or saved.size != (image.width, page["received_lines"])
                    or not 0 < end <= saved.height or saved.height not in (end, image.height)
                    or saved.tobytes() != image.crop((0, 0, *saved.size)).tobytes()):
                raise ValueError("Original JPEG, TIFF and trial receipt disagree")
            # Recheck the pixels on replay as well. A full TIFF alone cannot prove a clear tail.
            crossing = (tuple(codes) == EARLY_CODES and end < image.height
                        and (saved.height == end or page.get("card_crosses_paper_end"))
                        and crosses_paper_end(image, end))
            if saved.height > end and not crossing and not card_driver._backing_after_end(image, end):
                raise ValueError("Unverified trial rows beyond the paper end")
            if crossing:
                page.update(received_lines=image.height, card_crosses_paper_end=True,
                            initial_lines=end, backing_checked_from=end + ADVANCE_ROWS)
            if crossing and saved.height == end:
                image.save(target, format="TIFF", compression="raw", dpi=(DPI, DPI))
            else:
                # Calibration only reads pages. Keep intact originals byte for byte.
                os.link(source, target)
        pages.append(target)
    (stage / "sane.json").write_text(json.dumps(driver, indent=2))
    return pages


def publish(stage: Path, folder: Path) -> None:
    """Replace only changed derivatives. Retain the previous set if a rename fails."""
    order = {"sane.json": 1, "report.json": 2, "comparison.json": 3}
    changed = []
    for source in sorted(stage.iterdir(), key=lambda p: order.get(p.name, 0)):
        dest = folder / source.name
        if dest.is_symlink() or (dest.exists() and not dest.is_file()):
            raise ValueError("Invalid trial output path")
        if not dest.exists() or (not source.samefile(dest) and not filecmp.cmp(source, dest, shallow=False)):
            changed.append((source, dest))
    # Hard links in the private staging directory cost no extra image-sized copies.
    previous = stage / "previous"
    previous.mkdir()
    applied = []
    try:
        for source, dest in changed:
            backup = previous / dest.name
            if dest.exists():
                os.link(dest, backup)
            source.replace(dest)
            applied.append((backup, dest))
    except BaseException:
        for backup, dest in reversed(applied):
            if backup.exists():
                backup.replace(dest)
            else:
                dest.unlink()
        raise
