"""Linear tone for the FF-680W, with its usual look applied in software.

SANE loads a document curve into the scanner. It turns the darkest 38 levels
black and the brightest 46 white before the JPEG is made, so fine marks on a
black or white border are lost. A linear pass keeps them in the original JPEG.
The page that every other check reads gets the same curve and colors here.
"""

from __future__ import annotations

import ctypes

import cv2
import numpy as np
from PIL import Image

COLORS = ("red", "green", "blue")
# Bits of sane_epsonds_card_look_v1. The scanner reported these back as straight.
PARTS = {"red": 1, "green": 2, "blue": 4, "matrix": 8}
STEPS = 32  # The scanner's color matrix is in 1/32.
STRIP_ROWS = 256
# Levels. In 40 comparisons of saved standard passes, one card face differed by up
# to 3.8 between feeds. A curve applied twice or not at all differs by 13 or more.
MAX_DIFFERENCE = 6.0


def read_look(lib, handle) -> dict:
    """The active tone from the last verified pass, and the curve and matrix it replaced. No I/O."""
    query = lib.sane_epsonds_card_look_v1
    query.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    query.restype = ctypes.c_int
    tables, matrix = ((ctypes.c_ubyte * 256) * 3)(), (ctypes.c_int * 9)()
    parts = query(handle, tables, matrix)
    if parts < 0:
        raise RuntimeError("The FF-680W did not return its active tone")
    return {"applied_tone": [name for name, bit in PARTS.items() if parts & bit],
            "look": {**{color: bytes(table).hex() for color, table in zip(COLORS, tables, strict=True)},
                     "matrix": list(matrix)}}


class Look:
    """Color matrix first, then one curve per color, as the stock request sets them."""

    def __init__(self, look: dict):
        try:
            curves = [bytes.fromhex(look[color]) for color in COLORS]
            matrix = look["matrix"]
        except (KeyError, TypeError) as error:
            raise ValueError("Missing FF-680W curve or color matrix") from error
        if (any(len(curve) != 256 for curve in curves) or not isinstance(matrix, list) or len(matrix) != 9
                or any(type(n) is not int or abs(n) > 127 for n in matrix)):
            raise ValueError("Invalid FF-680W curve or color matrix")
        self._matrix = np.array(matrix, np.float32).reshape(3, 3)
        levels = np.arange(255 * STEPS + 1) / STEPS
        self._curves = [np.interp(levels, np.arange(256), np.frombuffer(curve, np.uint8)).round().astype(np.uint8)
                        for curve in curves]

    def apply(self, image: Image.Image) -> Image.Image:
        pixels = np.asarray(image.convert("RGB"))
        out = np.empty_like(pixels)
        for start in range(0, len(pixels), STRIP_ROWS):
            strip = pixels[start:start + STRIP_ROWS].astype(np.int16)
            levels = cv2.transform(strip, self._matrix).clip(0, 255 * STEPS)
            for i, curve in enumerate(self._curves):
                out[start:start + STRIP_ROWS, :, i] = curve[levels[..., i]]
        return Image.fromarray(out)


def used(driver: dict) -> Look | None:
    """What a linear pass got in software between its JPEG and its TIFF. Nothing for a standard pass."""
    linear = (driver.get("capture_options") or {}).get("tone") == "linear"
    return Look(driver.get("look")) if linear else None


def valid(report: dict) -> bool:
    """A receipt must say what the scanner confirmed and hold everything needed to redo the look."""
    applied = report.get("applied_tone")
    if not isinstance(applied, list) or any(part not in PARTS for part in applied):
        return False
    try:
        Look(report.get("look"))
    except ValueError:
        return False
    return True


def clipped(pixels: np.ndarray, corners: np.ndarray) -> dict:
    """Share of the card where at least one color is at its limit. No detail is left in that color."""
    mask = np.zeros(pixels.shape[:2], np.uint8)
    cv2.fillConvexPoly(mask, np.round(corners).astype(np.int32), 1)
    card = pixels[mask > 0]
    if not len(card):
        return {}
    return {name: round(float((card == level).any(axis=1).mean()), 4) for name, level in (("white", 255), ("black", 0))}


def difference(first: Image.Image, second: Image.Image) -> float:
    """Average gap between the tones of two scans of one face, for the color that differs most.

    Compare each color's sorted levels, so a card that lies a little differently
    hardly counts. This finds a wrong curve, not a slight change of color.
    """
    tones = []
    for image in (first, second):
        size = round(320 * image.width / image.height), 320
        small = image.convert("RGB").resize(size, Image.Resampling.BOX)
        inside = np.asarray(small)[16:-16, 16:-16].reshape(-1, 3)  # Leave out the backing and the card's rim.
        tones.append(np.percentile(inside, range(2, 99), axis=0))
    return round(float(np.abs(tones[0] - tones[1]).mean(axis=0).max()), 1)
