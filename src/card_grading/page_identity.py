"""Exact scan reuse is a veto. An agreeing pair never establishes physical identity."""

from __future__ import annotations

import hashlib
import io
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from card_grading import scanner_evidence
from card_grading.scanner_guard import CaptureError

SIDES = ("front", "back")


def raster(image: Image.Image) -> str:
    """Use all decoded RGB samples without depending on metadata or a quarter-turn."""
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
    return f"{first[0][0]}x{first[0][1]}:{result}"


@lru_cache(maxsize=16384)
def _pixels(path: Path, stamp: tuple) -> str:
    """Bind the decoded colour samples independent of file comments and quarter turns."""
    try:
        with Image.open(path) as image:
            if getattr(image, "n_frames", 1) != 1:
                return ""
            key = raster(image)
        if scanner_evidence.file_stamp(path) == stamp:
            return key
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


def _recorded(row: dict, side: str) -> str:
    receipt = row.get(side + "_page_pixels")
    if isinstance(receipt, str):
        source, _, key = receipt.partition(":")
        if source == row.get(side + "_input_sha256") and re.fullmatch(r"[0-9]+x[0-9]+:[0-9a-f]{64}", key):
            return key
    return ""


def unarchived(rows: list[dict]) -> list[dict]:
    """Only older complete paper pairs without source paths or a recorded raster key."""
    from card_grading import capture, protection

    return [row for row in rows if row.get("load_id") and row.get("dpi")
            and not any(row.get(k) for k in ("scan_pairing", "source_digest", "capture_source", "folder_originals"))
            and all(row.get(s + "_file") and row.get(s + "_input_sha256") and not row.get(s + "_original")
                    and not row.get(s + "_page_pixels") for s in SIDES)
            and not protection.held(row) and not capture.pair_flagged(row)]


def before_metadata(source: bytes | Path) -> str:
    """Compare against a legacy *whole-file* receipt, never just the rendered card interior."""
    try:
        opened = source.open("rb") if isinstance(source, Path) else io.BytesIO(source)
        with opened as stream, Image.open(stream) as im:
            limit = stream.tell()
            if (im.format != "JPEG" or not 0 < limit <= 1 << 20 or len(im.applist) > 32
                    or sum(kind == "APP1" for kind, _ in im.applist) > 1 or im.getexif().get(274, 1) != 1):
                return ""
            if any(kind == "APP1" for kind, _ in im.applist) and not im.getexif():
                return ""
            from card_grading.app_settings import MAX_UPLOAD_BYTES
            if stream.seek(0, 2) > MAX_UPLOAD_BYTES:
                return ""
            # Only remove unique ancillary records already identified by Pillow.
            # Leave colour profiles, image data and all other segments unchanged.
            stream.seek(0)
            head = stream.read(limit)
            if len(head) != limit:
                return ""
            for kind, data in im.applist:
                if kind != "COM" and not (kind == "APP1" and data.startswith(b"Exif\0\0")):
                    continue
                marker = b"\xff\xfe" if kind == "COM" else b"\xff\xe1"
                record = marker + (len(data) + 2).to_bytes(2, "big") + data
                if head.count(record) != 1:
                    return ""
                head = head.replace(record, b"", 1)
            if len(head) < limit:
                digest = hashlib.sha256(head)
                while block := stream.read(1 << 20):
                    digest.update(block)
                return digest.hexdigest()
    except (OSError, RuntimeError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
        pass
    return ""


@lru_cache(maxsize=16384)
def _prior(path: Path, stamp: tuple) -> str:
    if not stamp:
        return ""
    key = before_metadata(path)
    return key if scanner_evidence.file_stamp(path) == stamp else ""


def _uploads(library: Path, rows: list[dict]):
    from card_grading import capture, protection

    for row in rows:
        if (row.get("capture_source") == "photo" or row.get("source_digest")
                or capture.unreadable_side(row) or capture.pair_flagged(row) or protection.held(row)
                or not all(row.get(s + "_file") and row.get(s + "_input_sha256") for s in SIDES)):
            continue
        if not row.get("scan_pairing"):
            # A library-owned direct input has no second archive. Never apply a
            # previous raster key after the corresponding face has changed.
            pair = tuple(_recorded(row, side) for side in SIDES)
            if all(pair):
                yield row, pair
            continue
        if row["scan_pairing"] not in ("direct", "named", "alternating"):
            continue
        try:
            paths = [capture.photo_source(library, row, side) for side in SIDES]
        except (OSError, RuntimeError, ValueError):
            continue
        if all(p and scanner_evidence.matches(p, row[side + "_input_sha256"])
               for side, p in zip(SIDES, paths, strict=True)):
            yield row, tuple(pixels(p) for p in paths)


def conflicts(library: Path, pairs: list[tuple[str, str]], rows: list[dict], decoded: dict[str, str]) -> set[int]:
    """Compare partners in one identity space. A new wrapper cannot add or remove a partner."""
    if not pairs:
        return set()
    aliases = decoded.copy()
    if aliases:
        for row, keys in _uploads(library, rows):
            for side, key in zip(SIDES, keys, strict=True):
                if key:
                    aliases.setdefault(row[side + "_input_sha256"], key)

    def normalized(a, b):
        return aliases.get(a) or a, aliases.get(b) or b

    # Keep the raw digest fallback for disputed, unavailable or unrelated sources.
    known = {row["card_id"]: normalized(*(row.get(s + "_input_sha256") for s in SIDES)) for row in rows}
    known.update({i: normalized(*pair) for i, pair in enumerate(pairs)})
    return set(range(len(pairs))).intersection(_ambiguous(known))


def incoming(library: Path, loaded: list, rows: list[dict]) -> set[int]:
    """Use the same evidence at operator review and final publication."""
    pairs, decoded = [], {}
    older = unarchived(rows)
    for sides in loaded:
        pairs.append(tuple(p.input_sha256 if p else "" for p in sides))
        if all(p and p.path and p.source and not p.protected and not p.camera for p in sides):
            for p in sides:
                key = pixels(p.source)
                if not scanner_evidence.matches(p.source, p.input_sha256):
                    raise CaptureError("The staged original changed. Keep all source files and try again.")
                if key:
                    decoded[p.input_sha256] = key
                    if older and (old := _prior(p.source, scanner_evidence.file_stamp(p.source))):
                        decoded[old] = key
    return conflicts(library, pairs, rows, decoded)


def _crops(root: Path, row: dict) -> tuple[str, str]:
    try:
        paths = [root / row[side + "_file"] for side in SIDES]
        if all(p.is_relative_to(root / "images") and p.resolve() == p
               and (not (receipt := row.get(side + "_crop_sha256")) or scanner_evidence.matches(p, receipt))
               for side, p in zip(SIDES, paths, strict=True)):
            return pixels(paths[0]), pixels(paths[1])
    except (OSError, RuntimeError, ValueError):
        pass
    return "", ""


def disputed(library: Path, rows: list[dict]) -> set[str]:
    """Recheck accepted pairs without discrediting a previous intact acquisition on a rejected import."""
    uploads = {row["card_id"]: (row, pair) for row, pair in _uploads(library, rows)}
    sources = {cid: pair for cid, (_, pair) in uploads.items()}
    if older := unarchived(rows):
        # A previous internal source can only be linked by its recorded whole
        # file digest. The other face may still lack an archived equivalent.
        aliases = {}
        for row, pair in uploads.values():
            for side, key in zip(SIDES, pair, strict=True):
                if key:
                    aliases[row[side + "_input_sha256"]] = key
                    if row.get("scan_pairing") and (name := row.get(side + "_original")):
                        path = library.resolve() / name
                        if old := _prior(path, scanner_evidence.file_stamp(path)):
                            aliases[old] = key
        for row in older:
            hashes = [row[side + "_input_sha256"] for side in SIDES]
            if any(h in aliases for h in hashes):
                sources[row["card_id"]] = tuple(aliases.get(h, h) for h in hashes)
    held = _ambiguous(sources)
    editable = {cid for cid, (row, _) in uploads.items()
                if row.get("scan_pairing") == "direct" and not all(row.get(s + "_crop_sha256") for s in SIDES)}
    if not editable:
        return held

    # An old working face has no independent crop receipt. Compare it to
    # *both* representations of other pages, but hold only unsealed owners.
    root = library.resolve()
    partners = defaultdict(list)
    legacy = []
    for cid, (row, source) in uploads.items():
        crop = _crops(root, row)
        faces = [frozenset((source[i], crop[i])) - {""} for i in (0, 1)]
        for i in (0, 1):
            for key in faces[i]:
                partners[key].append((cid, faces[1 - i]))
            if cid in editable and crop[i]:
                legacy.append((cid, crop[i], faces[1 - i]))
    for cid, key, opposite in legacy:
        if key in opposite or any(other != cid and opposite.isdisjoint(peer) for other, peer in partners[key]):
            held.add(cid)
    return held
