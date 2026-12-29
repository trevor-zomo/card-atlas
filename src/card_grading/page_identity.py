"""Exact scan reuse is a veto. An agreeing pair never establishes physical identity."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from card_grading import scanner_evidence

SIDES = ("front", "back")


@lru_cache(maxsize=16384)
def _pixels(path: Path, stamp: tuple) -> str:
    """Bind the decoded colour samples independent of file comments and quarter turns."""
    try:
        with Image.open(path) as image:
            if getattr(image, "n_frames", 1) != 1:
                return ""
            data = np.asarray(image.convert("RGB"))
        # A sparse orientation key just orders candidates. Hash every pixel in a
        # winning orientation, including every tied candidate on uniform stock.
        choices = []
        for k in range(4):
            view = np.rot90(data, k)
            height, width, _ = view.shape
            sample = view[::max(1, height // 16), ::max(1, width // 16)]
            choices.append((view.shape, sample.tobytes()))
        first = min(choices)
        result = min(hashlib.sha256(np.ascontiguousarray(np.rot90(data, k))).hexdigest()
                     for k, key in enumerate(choices) if key == first)
        if scanner_evidence.file_stamp(path) == stamp:
            return f"{first[0][0]}x{first[0][1]}:{result}"
    except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
        pass
    return ""


def pixels(path: Path | None) -> str:
    if path and (stamp := scanner_evidence.file_stamp(path)):
        return _pixels(path, stamp)
    return ""


def _ambiguous(pairs):
    partners = defaultdict(set)
    for a, b in pairs.values():
        if a and b:
            partners[a].add(b)
            partners[b].add(a)
    return {cid for cid, (a, b) in pairs.items()
            if a and b and (a == b or len(partners[a]) > 1 or len(partners[b]) > 1)}


def _uploads(library: Path, rows: list[dict]):
    from card_grading import capture, protection

    for row in rows:
        if (row.get("scan_pairing") not in ("direct", "named")
                or row.get("capture_source") == "photo" or row.get("source_digest")
                or capture.unreadable_side(row) or capture.pair_flagged(row) or protection.held(row)
                or not all(row.get(side + "_original") and row.get(side + "_file") for side in SIDES)):
            continue
        try:
            paths = [capture.photo_source(library, row, side) for side in SIDES]
        except (OSError, RuntimeError, ValueError):
            continue
        if all(p and scanner_evidence.matches(p, row.get(side + "_input_sha256"))
               for side, p in zip(SIDES, paths, strict=True)):
            yield row, tuple(pixels(p) for p in paths)


def incoming(library: Path, loaded: list, rows: list[dict]) -> set[int]:
    """Compare submitted paper scans as well as the exact-byte checks used at publication."""
    pairs = {}
    for i, sides in enumerate(loaded):
        if all(page and page.path and page.source and not page.protected and not page.camera for page in sides):
            pairs[i] = tuple(pixels(page.source) for page in sides)
    if not pairs:
        return set()
    prior = {row["card_id"]: pair for row, pair in _uploads(library, rows)}
    return set(pairs).intersection(_ambiguous(prior | pairs))


def disputed(library: Path, rows: list[dict]) -> set[str]:
    """Recheck older accepted pairs. A subsequent rejected import does not discredit its predecessor."""
    sources, editable = {}, {}
    for row, pair in _uploads(library, rows):
        cid = row["card_id"]
        sources[cid] = pair
        # Current uploads have independent crop receipts. An outside edit invalidates
        # that one crop and must not withdraw an intact copy on another card.
        if row.get("scan_pairing") == "direct" and not all(row.get(s + "_crop_sha256") for s in SIDES):
            root = library.resolve()
            paths = [root / (row.get(side + "_file") or "") for side in SIDES]
            try:
                if all(p.is_relative_to(root / "images") and p.resolve() == p for p in paths):
                    editable[cid] = tuple(pixels(p) for p in paths)
            except (OSError, RuntimeError, ValueError):
                continue
    return _ambiguous(sources) | _ambiguous(editable)
