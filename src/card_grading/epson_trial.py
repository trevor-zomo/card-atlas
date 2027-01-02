"""Offline image checks for the single-card FF-680W start-position experiment."""

from __future__ import annotations

import filecmp
import json
import os
import shutil
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageStat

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
    return _single_crossing(image, end)


def _single_crossing(image: Image.Image, end: int) -> bool:
    stop = end + ADVANCE_ROWS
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


def _persistent_line(image: Image.Image, x: int, start: int) -> bool:
    """Distinguish a fixed dark column from a short patch in the paper shadow."""
    radius = round(DPI * capture.TIP_DEPTH_MM / 25.4)
    rows = round(DPI * capture.TIP_SPAN_MM / 25.4)
    strip = np.asarray(image.crop((x - radius, start, x + radius + 1, image.height)).convert("L"))
    # Compare to the darker flank so the edge of a wide band cannot
    # establish a line. The shadow can change both flanks together.
    flank = np.minimum(np.median(strip[:, :radius], axis=1), np.median(strip[:, radius + 1:], axis=1))
    contrast = np.median(np.lib.stride_tricks.sliding_window_view(flank - strip[:, radius], rows), axis=1)
    # Use the same eight-level tolerance as the backing rail comparison.
    return bool(contrast.min() > 8 and np.ptp(contrast) <= 8)


def _review_streak(image: Image.Image, end: int) -> bool:
    """For manual review only, localize a dark mark beyond a verified card crossing.

    A narrow streak can trip the extrema check in the first millimetre.
    A longer one must stay in one column, including through the clean
    second half of the backing. Never erase the mark.
    """
    stop = end + ADVANCE_ROWS
    if image.mode != "RGB" or image.size != tuple(WINDOW[2:]) or end < image.height // 2:
        return False
    limit = stop + round(DPI / 25.4)
    extended = not card_driver._backing_after_end(image, limit)
    if extended:
        halfway = (stop + image.height) // 2
        if halfway <= limit or not card_driver._backing_after_end(image, halfway):
            return False
        limit = halfway
    width = image.width // 50
    rails = np.array([ImageStat.Stat(image.crop((x, 0, x + width, stop))).median
                      for x in (0, image.width - width)])
    band = rgb.pixels(image.crop((0, stop, image.width, limit)))
    mask = rgb.outside_mask(band, rails[0], capture.BACKING_MIN_CONTRAST)
    mask |= rgb.outside_mask(band, rails[1], capture.BACKING_MIN_CONTRAST)
    x, y, span, _ = cv2.boundingRect(mask)
    if not 0 < span < 3 or x < width or x + span > image.width - width or band.max() >= 250:
        return False
    marks = band[mask != 0]
    if (marks.min() < capture.FEEDER_BACKING_MIN or (marks >= rails.min(axis=0)).any()
            or np.ptp(marks, axis=1).max() > 28):
        return False
    if extended and (y != 0 or span != 1 or not _persistent_line(image, x, stop)):
        return False
    return _single_crossing(image, end)


def _verified_frames(folder: Path, codes: list[int], driver: dict):
    """Keep the two decoded originals open one at a time, after checking their receipts and saved pixels."""
    expected = {f"page_{n:04d}.{ext}" for n in (1, 2) for ext in ("jpg", "tif")}
    if {p.name for p in folder.glob("page_*") if p.suffix in (".jpg", ".tif")} != expected:
        raise ValueError("Expected exactly one saved trial pair")
    for number, page in enumerate(driver["pages"], 1):
        source = folder / f"page_{number:04d}.tif"
        jpeg = source.with_suffix(".jpg")
        if (source.is_symlink() or jpeg.is_symlink() or not source.is_file() or not jpeg.is_file()
                or jpeg.stat().st_size != page["bytes"] or not 0 < page["bytes"] <= card_driver.MAX_BYTES):
            raise ValueError("Missing or changed trial images")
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
            clear = end + ADVANCE_ROWS if crossing else card_driver.clear_from(image, end)
            if saved.height > end and clear is None:
                raise ValueError("Unverified trial rows beyond the paper end")
            yield source, image, page, crossing, clear


def review_frames(folder: Path, frames: Path, codes: list[int], driver: dict) -> list[int]:
    """Write independent copies to scratch space. Return channels that need manual review."""
    if tuple(codes) != EARLY_CODES:
        raise ValueError("Only an earlier-start trial can be reviewed in full frame")
    manual = []
    for n, (source, image, page, _, clear) in enumerate(_verified_frames(folder, codes, driver), 1):
        if page["received_lines"] < image.height and clear is None:
            if not _review_streak(image, page["expected_lines"]):
                raise ValueError("Could not verify the full frame for manual review")
            manual.append(n)
        with (frames / source.name).open("xb") as out:
            image.save(out, format="TIFF", compression="raw", dpi=(DPI, DPI))
    return manual


def stage_pages(folder: Path, stage: Path, codes: list[int], driver: dict) -> list[Path]:
    """Use verified JPEG data only. Never shrink a page or edit an original transfer."""
    pages = []
    for source, image, page, crossing, clear in _verified_frames(folder, codes, driver):
        target = stage / source.name
        end = page["expected_lines"]
        if clear is not None and page["received_lines"] == end:
            page.update({"card_crosses_paper_end": True} if crossing else {},
                        received_lines=image.height, initial_lines=end, backing_checked_from=clear)
            _preserve_original(source, stage)
            image.save(target, format="TIFF", compression="raw", dpi=(DPI, DPI))
        else:
            # Calibration only reads pages. Keep intact originals byte for byte.
            os.link(source, target)
        pages.append(target)
    if any(stage.glob("page_*.original")):  # The old measurements belong to the old page.
        for name in ("sane.json", "report.json", "comparison.json"):
            if (folder / name).exists():
                _preserve_original(folder / name, stage)
    (stage / "sane.json").write_text(json.dumps(driver, indent=2))
    return pages


def _preserve_original(source: Path, stage: Path) -> None:
    """Include the pre-repair file, with its date and permissions, in the same rollback-protected publication."""
    previous = source.with_name(source.name + ".original")
    if previous.is_symlink() or previous.exists() or source.is_symlink():
        raise ValueError("Cannot overwrite an archived scanner original")
    shutil.copy2(source, stage / previous.name)


def publish(stage: Path, folder: Path) -> None:
    """Replace only changed derivatives. Retain the previous set if a rename fails."""
    order = {"sane.json": 1, "report.json": 2, "comparison.json": 3}
    changed = []
    for source in sorted(stage.iterdir(), key=lambda p: order.get(p.name, -1 if p.suffix == ".original" else 0)):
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
            if source.suffix == ".original":
                os.link(source, dest)  # Archive first and never overwrite a previous original.
            else:
                if dest.exists():
                    os.link(dest, backup)
                    shutil.copymode(dest, source)  # A trial's files are private.
                source.replace(dest)
            applied.append((backup, dest))
    except BaseException:
        for backup, dest in reversed(applied):
            if backup.exists():
                backup.replace(dest)
            else:
                dest.unlink()
        raise
