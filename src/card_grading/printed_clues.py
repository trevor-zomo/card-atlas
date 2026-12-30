"""Locate already corroborated text for display. OCR boxes never decide identity or grade."""

from __future__ import annotations

import base64
import hashlib
import io
import re
import shutil
import subprocess
import threading
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from card_grading.app_settings import ApiError

_WORKERS = threading.BoundedSemaphore(2)


def _ocr(image, single=False):
    executable = shutil.which("tesseract") or next(
        (p for p in ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract") if Path(p).is_file()), None)
    if not executable:
        return []
    data = io.BytesIO()
    image.save(data, "PNG")
    try:
        with _WORKERS:
            result = subprocess.run([executable, "stdin", "stdout", "--psm", "7" if single else "11", "tsv"],
                                    input=data.getvalue(), capture_output=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    words = []
    for line in result.stdout.decode(errors="replace").splitlines()[1:]:
        fields = line.split("\t", 11)
        if len(fields) != 12 or fields[0] != "5":
            continue
        try:
            left, top, width, height = map(int, fields[6:10])
            if float(fields[10]) >= 35 and width > 0 and height > 0:
                words.append((fields[2:5], fields[11], left, top, left + width, top + height))
        except ValueError:
            continue
    return words


def _tokens(text):
    return re.findall(r"[A-Z0-9]+", text.upper())


def _locate(words, expected):
    tokens = _tokens(expected)
    matches = []
    for i, (line, _, *_) in enumerate(words):
        if not tokens:
            break
        found, boxes = [], []
        for group, word, *box in words[i:]:
            if group != line or not _tokens(word):
                break
            found.extend(_tokens(word))
            boxes.append(box)
            if found == tokens:
                matches.append([op(values) for op, values in zip((min, min, max, max), zip(*boxes, strict=True),
                                                              strict=True)])
                break
            if found != tokens[:len(found)]:
                break
    return matches[0] if len(matches) == 1 else None


def _topps_number(image, expected):
    """Isolate the dark digits in a 1971 Topps number panel before OCR, including offset scans."""
    w, h = image.size
    left = int(.017 * w)
    panel = image.convert("L").crop((left, 0, int(.168 * w), int(.132 * h)))
    # A bright strip of scanner bed can make Otsu separate the whole card from the bed.
    # Cap highlights at the panel's median so the dark ink still separates from the stock.
    pixels = np.asarray(panel)
    ink = np.minimum(pixels, int(np.median(pixels)))
    _, bw = cv2.threshold(ink, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(bw)
    digits = [i for i, (x, _, width, height, _) in enumerate(stats)
              if i and .22 * panel.height < height < .48 * panel.height
              and width < panel.width * .45 and 0 < x < panel.width - width - 1]
    if not digits:
        return None
    mask = Image.fromarray(np.isin(labels, digits).astype("uint8") * 255)
    a, b, c, d = mask.getbbox()
    crop = ImageOps.expand(ImageOps.invert(mask.crop((a, b, c, d))), 12, fill=255)
    if _locate(_ocr(crop, single=True), expected):
        return {"x": (a + left) / w, "y": b / h, "width": (c - a) / w, "height": (d - b) / h}
    return None


def _highlight(image, expected, side, series):
    if not expected or min(image.size) < 90:
        return None
    # The small black number in the upper left of a 1971 Topps back is often lost in the stats.
    # Restrict recognition to its field, but still require the exact printed token.
    w, h = image.size
    channel = image.getchannel("R")
    regions = []
    if side == "back" and series == ("1971", "TOPPS") and w > h:
        if box := _topps_number(image, expected):
            return box
        regions.append((.03, .02, .15, .09, True))
    if side == "front":
        regions.append((0, 0, 1, .32, False))
        if series == ("1971", "TOPPS") and w < h:
            # Retry the single line of coloured type between the team heading and photo.
            regions.append((.025, .105, .95, .18, True))
        regions.append((0, .68, 1, 1, False))
    else:
        regions.append((0, 0, 1, .32, False))
    for x1, y1, x2, y2, single in regions:
        left, top = int(x1 * w), int(y1 * h)
        crop = channel.crop((left, top, int(x2 * w), int(y2 * h)))
        pad = 8 if single else 0
        if pad:
            crop = ImageOps.expand(crop, pad, fill=255)
        match = _locate(_ocr(crop, single), expected)
        if match:
            x0, y0, x_end, y_end = match
            x, y = max(0, (x0 + left - pad) / w - .008), max(0, (y0 + top - pad) / h - .008)
            right, bottom = min(1, (x_end + left - pad) / w + .008), min(1, (y_end + top - pad) / h + .008)
            if x < right and y < bottom:
                return {"x": x, "y": y, "width": right - x, "height": bottom - y}
    return None


@lru_cache(maxsize=16)
def face(path, revision, side, angle, expected, series, digest):
    """Cache upright previews by content version. Never modify the stored scans."""
    try:
        # The lock is released while rendering. Only decode the exact
        # bytes reviewed, even if the file changes before the cache miss.
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ApiError("The scan changed. Reload the review group.", HTTPStatus.CONFLICT)
        with Image.open(io.BytesIO(raw)) as source:
            source.thumbnail((1400, 1400))
            image = source.convert("RGB").rotate(-angle, expand=True)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise ApiError("A scan could not be opened. Check this card in Scan repair.") from error
    box = _highlight(image, expected, side, series)
    image.thumbnail((1024, 1024))
    data = io.BytesIO()
    image.save(data, "JPEG", quality=90)
    return {"jpeg": base64.b64encode(data.getvalue()).decode("ascii"), "box": box}
