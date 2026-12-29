"""Former source and crop identities can veto reuse. They never supply grading evidence."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from card_grading import catalogue, scanner_evidence
from card_grading import page_identity as pages
from card_grading.scanner_guard import CaptureError

COLUMN = "prior_pages"
DIGEST = re.compile(r"[0-9a-f]{64}")
KEY = re.compile(r"(?:[0-9]+x[0-9]+:)?[0-9a-f]{64}")


class Face(NamedTuple):
    raw: str
    source: str
    crop: str
    partner: str
    retired: bool


@lru_cache(maxsize=4096)
def decode(text: str) -> tuple[Face, ...]:
    if not text:
        return ()
    try:
        items = json.loads(text)
        if not isinstance(items, list):
            raise ValueError
        result = []
        for fields in items:
            if not isinstance(fields, list):
                raise ValueError
            face = Face(*fields)
            if (not DIGEST.fullmatch(face.raw) or not KEY.fullmatch(face.source)
                    or face.crop != "" and not KEY.fullmatch(face.crop)
                    or face.partner != "" and not KEY.fullmatch(face.partner)
                    or type(face.retired) is not bool):
                raise ValueError
            result.append(face)
        return tuple(result)
    except (ValueError, TypeError, RecursionError) as error:
        raise CaptureError("Restore this card’s saved page history before changing or reusing its scans.") from error


def remember(library: Path, row: dict, *, retiring=()) -> None:
    """Call before changing any paths, bytes or receipts. An exchange does not retire a source."""
    from card_grading import capture

    raw = [row.get(s + "_input_sha256") or "" for s in pages.SIDES]
    if not any(raw):
        return
    sources = [pages.pixels(pages._source(library, row, side)) or pages._recorded(row, side) or raw[i]
               for i, side in enumerate(pages.SIDES)]
    known = list(decode(row.get(COLUMN) or ""))
    root = library.resolve()
    for i, side in enumerate(pages.SIDES):
        if not DIGEST.fullmatch(raw[i]):
            continue
        partner = sources[1 - i] if not capture.pair_flagged(row) else ""
        face = Face(raw[i], sources[i], pages._crop(root, row, side), partner, side in retiring)
        if face not in known:
            known.append(face)
    if known:
        row[COLUMN] = json.dumps(known, separators=(",", ":"))


def _journal(library: Path):
    db = library / catalogue.CATALOGUE_DB_FILE
    stamps = tuple(scanner_evidence.file_stamp(db.with_name(db.name + suffix))
                   for suffix in ("", "-wal", "-journal"))
    return _read(library, stamps) if stamps[0] else ({}, {}, {}, {})


def deleted_owners(library: Path) -> dict:
    return _journal(library)[1]


def _binding(row):
    return (row.get("card_id"), row.get("load_id") or "", row.get("scanned_at") or "")


def _saved_pixels(library, digest, cache):
    """An old edit names its exact outgoing file. Never search nearby images for a likely card."""
    import hashlib
    import io

    from PIL import Image

    if not digest or not DIGEST.fullmatch(digest):
        return ""
    if digest not in cache:
        cache[digest] = ""
        for body, in catalogue.review_data(library, "SELECT body FROM activity_images WHERE digest=?", (digest,)):
            if not isinstance(body, bytes) or hashlib.sha256(body).hexdigest() != digest:
                continue
            try:
                with Image.open(io.BytesIO(body)) as image:
                    if getattr(image, "n_frames", 1) == 1:
                        cache[digest] = pages.raster(image)
            except (OSError, ValueError, OverflowError, SyntaxError, Image.DecompressionBombError):
                pass
    return cache[digest]


def _previous(library, row, files, retired, cache):
    """Read only authenticated source bytes, recorded full-page receipts and journaled working copies."""
    from card_grading import capture

    raw = [row.get(s + "_input_sha256") or "" for s in pages.SIDES]
    sources = []
    for side, digest in zip(pages.SIDES, raw, strict=True):
        key = pages._recorded(row, side)
        if not key and DIGEST.fullmatch(digest):
            key = pages.pixels(pages._source(library, row, side))
            if not key and files.get(row.get(side + "_original")) == digest:
                key = _saved_pixels(library, digest, cache)
        sources.append(key or digest)
    for i, side in enumerate(pages.SIDES):
        if not DIGEST.fullmatch(raw[i]):
            continue
        receipt = row.get(side + "_crop_sha256")
        saved = files.get(row.get(side + "_file"))
        crop = _saved_pixels(library, saved, cache) if saved and (not receipt or saved == receipt) else ""
        partner = sources[1 - i] if not capture.pair_flagged(row) else ""
        yield Face(raw[i], sources[i], crop, partner, raw[i] in retired)


def _edits(library: Path, extra):
    """Undo has its own point in time. Walk both sides of each image edit in reverse order."""
    query = """SELECT a.seq,u.seq,a.kind,a.payload FROM activity a LEFT JOIN activity u ON u.id=a.undone_by
               WHERE a.kind IN ('undo','delete') OR instr(a.payload,'"images/')"""
    changes = []
    for seq, undo, kind, raw in catalogue.review_data(library, query):
        try:
            event = json.loads(raw)
            if kind == "undo":
                for cid, (load, scanned, text) in event.get("retired_pages", {}).items():
                    extra[cid, load, scanned].extend(decode(text))
                continue
            if (not isinstance(event.get("originals"), dict) or not isinstance(event.get("images"), dict)
                    or not (kind == "delete" or event["images"] or event["originals"])):
                continue
            cards = {cid: item["values"] for cid, item in event["cards"].items()}
            if all(isinstance(value, list) and len(value) == 2 and all(isinstance(s, str) for s in value)
                   for values in cards.values() for value in values.values()):
                changes.append((seq, 0, cards, event["originals"], kind == "delete" and not undo))
                if undo:
                    changes.append((undo, 1, cards, event["images"], False))
        except (AttributeError, ValueError, TypeError, KeyError, RecursionError, CaptureError):
            continue
    return sorted(changes, key=lambda c: c[0], reverse=True)


@lru_cache(maxsize=16)
def _read(library: Path, stamps: tuple):
    """Rebuild older identities without editing old cards, media, review events or their Undo guards."""
    extra, deleted, cache = defaultdict(list), {}, {}
    changes = _edits(library, extra)
    ids = sorted({cid for _, _, cards, _, _ in changes for cid in cards})
    current = {}
    for start in range(0, len(ids), 400):
        group = ids[start:start + 400]
        query = "SELECT card_id,data_json FROM cards WHERE card_id IN (" + ",".join("?" for _ in group) + ")"
        for cid, raw in catalogue.review_data(library, query, tuple(group)):
            current[cid] = json.loads(raw)
    # A correction can release an existing intact pair that previously shared
    # one of these pages. Record the most recent change to either input and
    # the earliest retirement. A new import cannot inherit this exception.
    first_retired, last_change = {}, {}
    for seq, index, cards, files, removed in changes:
        inputs = [set(), set()]
        for values in cards.values():
            for name, both in values.items():
                if name in ("front_input_sha256", "back_input_sha256"):
                    for group, value in zip(inputs, both, strict=True):
                        if value:
                            group.add(value)
        retired = inputs[index] - inputs[1 - index]
        for digest in retired:
            # Deleting a card cannot verify a competing pair, even one already
            # present when the card disappeared. Only a repair can do that.
            first_retired[digest] = 0 if removed else min(seq, first_retired.get(digest, seq))
        for cid, values in cards.items():
            if values.keys() & {"front_input_sha256", "back_input_sha256", "load_id", "scanned_at"}:
                last_change.setdefault(cid, seq)
            if cid not in current and not removed:
                continue
            row = current.setdefault(cid, {})
            if any((row.get(k) or "") != pair[1 - index] for k, pair in values.items()
                   if k in ("load_id", "scanned_at", "front_input_sha256", "back_input_sha256")):
                continue
            row.update({k: pair[index] for k, pair in values.items()})
            if removed and values.get("card_id") == [cid, ""]:
                # Deletion also updates links on surviving rows. Only the
                # missing owner supplies history here, with or without plastic.
                deleted[cid] = dict(row)
            elif COLUMN in values:
                # New edits already carry a verified snapshot in the row or the undo event.
                continue
            if not row.get("card_id"):
                continue
            extra[_binding(row)].extend(_previous(library, row, files, retired, cache))
    seen = {}
    if first_retired:
        query = """SELECT c.card_id,COALESCE(MAX(CASE WHEN a.kind='add' THEN c.seq END),MIN(c.seq))
                   FROM activity_cards c JOIN activity a ON c.seq=a.seq GROUP BY c.card_id"""
        for cid, seq in catalogue.review_data(library, query):
            seen[cid] = max(seq, last_change.get(cid, 0))
    return {key: tuple(set(values)) for key, values in extra.items()}, deleted, first_retired, seen


class Earlier:
    """Keep former partners separate from the active pair graph.

    A replacement can dispose of one source while retaining the other. An exchange
    legitimately changes two partners. Never apply either history to the surviving
    pair, or let a rejected incoming pair discredit a genuine original.
    """

    def __init__(self, library, rows, index):
        self.owners = {}
        self.crops = set()
        self.partners = defaultdict(set)
        self.retired = {}
        self.invalid = set()
        undo, self.deleted, removed, self.seen = _journal(library)
        for row in (*rows, *self.deleted.values()):
            cid = row["card_id"]
            try:
                history = decode(row.get(COLUMN) or "")
                history += undo.get(_binding(row), ())
            except CaptureError:
                self.invalid.add(cid)
                continue
            self.owners[cid] = history
            for face in history:
                if face.crop and face.crop != face.source:
                    self.crops.add(face.crop)
                if not face.partner:
                    continue
                key, mate = index.resolve((face.source, face.partner))
                self.partners[key].add(mate)
                if face.retired and key not in index.sources.get(cid, ()):
                    at = removed.get(face.raw, 0)
                    self.retired[key] = min(self.retired.get(key, at), at)

    def disputes(self, pair, *, existing=None) -> bool:
        if any(key in self.crops for key in pair):
            return True
        if not all(pair):
            return False
        seen = self.seen.get(existing)
        for key, mate in (pair, pair[::-1]):
            if key in self.retired and mate not in self.partners[key]:
                if seen is None or seen >= self.retired[key]:
                    return True
        return False
