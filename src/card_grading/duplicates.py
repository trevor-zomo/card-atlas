"""Find the cards of a library that look like a card that is already in it.

A card that goes through the feeder twice becomes two cards of the catalogue. Two columns keep
track of that:

- ``same_as``: the earliest card of the catalogue that this card looks the same as. It is found
  from a fingerprint of the front when a card is added, and from the card's code once it has been
  identified (which is the more reliable of the two).
- ``duplicate``: what you decided about it: ``rescan`` (the same piece of cardboard, scanned
  again) or ``copy`` (another copy of the same card). Empty until you decide.

Whether a look-alike is a rescan or a second copy cannot be seen from a scan: two copies of one
card differ by less than two scans of one copy do.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

FINGERPRINT_COLUMN = "fingerprint"
SAME_AS_COLUMN = "same_as"
DUPLICATE_COLUMN = "duplicate"
DUPLICATE_COLUMNS = [FINGERPRINT_COLUMN, SAME_AS_COLUMN, DUPLICATE_COLUMN]
RESCAN, COPY = "rescan", "copy"

# A fingerprint has a bit for every pair of neighbours in a grid of FINGERPRINT_SIZE rows: whether
# the right one is the lighter of the two
FINGERPRINT_SIZE = 16
FINGERPRINT_BITS = FINGERPRINT_SIZE * FINGERPRINT_SIZE
# the share of each side that is left out: the border is the same on every card of a set, and a
# card that went through crooked has backing in its corners
FINGERPRINT_MARGIN = 0.1
# Fingerprints that differ in at most this many bits are of the same card. In a library of 191
# cards of one set, scans of the same card differed in 0 to 63 bits (but for one pair: 88) and
# scans of different cards in 89 or more
MAX_DISTANCE = 70
# an image with less contrast than this (the standard deviation of its grid) shows no picture to
# tell it by, and gets no fingerprint
MIN_CONTRAST = 8


def fingerprint(image: Image.Image) -> str:
    """A fingerprint of the picture on a card: 64 hexadecimal digits, or nothing for a blank image.

    It is the same for an image that lies on its side as for one that stands; an image that is
    upside down has another one (see ``distance``).
    """
    grey = image.convert("L")
    if grey.width > grey.height:
        grey = grey.rotate(90, expand=True)
    margin_x, margin_y = round(grey.width * FINGERPRINT_MARGIN), round(grey.height * FINGERPRINT_MARGIN)
    grey = grey.crop((margin_x, margin_y, grey.width - margin_x, grey.height - margin_y))
    cells = np.asarray(grey.resize((FINGERPRINT_SIZE + 1, FINGERPRINT_SIZE), Image.Resampling.LANCZOS), dtype=int)
    if cells.std() < MIN_CONTRAST:
        return ""
    bits = (cells[:, 1:] > cells[:, :-1]).ravel()
    return f"{int(''.join('1' if bit else '0' for bit in bits), 2):0{FINGERPRINT_BITS // 4}x}"


def _upside_down(print_: str) -> str:
    """The fingerprint of the same image turned by 180 degrees."""
    bits = f"{int(print_, 16):0{FINGERPRINT_BITS}b}"
    # turned, the grid is read from its end, and the lighter neighbour is at the other side
    return f"{int(''.join('0' if bit == '1' else '1' for bit in reversed(bits)), 2):0{FINGERPRINT_BITS // 4}x}"


def distance(first: str, second: str) -> int:
    """In how many bits two fingerprints differ, whichever way up the two images are."""
    return min(bin(int(first, 16) ^ int(other, 16)).count("1") for other in (second, _upside_down(second)))


def _is_fingerprint(text: str | None) -> bool:
    return bool(text) and len(text) == FINGERPRINT_BITS // 4 and all(c in "0123456789abcdef" for c in text)


def mark_look_alikes(library: Path, rows: list[dict]) -> int:
    """Give every row that has none a fingerprint, and note which earlier card it looks like.

    The rows are those of the whole catalogue, in its order. Rows that have a fingerprint already
    are left as they are. Returns the number of rows that were found to look like an earlier one.
    """
    known: list[tuple[str, dict]] = []
    found = 0
    for row in rows:
        print_ = row.get(FINGERPRINT_COLUMN)
        if not _is_fingerprint(print_) and row.get("front_file") and (library / row["front_file"]).is_file():
            with Image.open(library / row["front_file"]) as image:
                print_ = row[FINGERPRINT_COLUMN] = fingerprint(image)
            if print_ and not row.get(SAME_AS_COLUMN):
                nearest = min(known, key=lambda other: distance(print_, other[0]), default=None)
                if nearest and distance(print_, nearest[0]) <= MAX_DISTANCE:
                    row[SAME_AS_COLUMN] = nearest[1].get(SAME_AS_COLUMN) or nearest[1]["card_id"]
                    found += 1
        if _is_fingerprint(print_):
            known.append((print_, row))
    return found


def mark_same_codes(rows: list[dict]) -> None:
    """Note which earlier card every identified row is the same card as, from the cards' codes.

    What a card's code says goes before what its fingerprint said: a card that was read as another
    card than the one it looks like is no longer a look-alike. Cards that could not be read keep
    what their fingerprint said.
    """
    codes = {row["card_id"]: row.get("card_code") or "" for row in rows}
    first: dict[str, str] = {}
    for row in rows:
        code = codes[row["card_id"]]
        if not code:
            continue
        earliest = first.setdefault(code, row["card_id"])
        if earliest != row["card_id"]:
            row[SAME_AS_COLUMN] = earliest
        elif row.get(SAME_AS_COLUMN) and codes.get(row[SAME_AS_COLUMN]):
            row[SAME_AS_COLUMN] = ""
        if not row.get(SAME_AS_COLUMN):
            row[DUPLICATE_COLUMN] = ""
