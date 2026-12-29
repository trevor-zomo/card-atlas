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
    return _reversed(library, stamps) if stamps[0] else {}


@lru_cache(maxsize=16)
def _reversed(library: Path, stamps: tuple):
    """An undone card must recover its exact previous row, even when still earlier edits can be undone."""
    extra = defaultdict(list)
    for raw, in catalogue.review_data(library, "SELECT payload FROM activity WHERE kind='undo'"):
        try:
            for cid, (load, scanned, text) in json.loads(raw).get("retired_pages", {}).items():
                extra[cid, load, scanned].extend(decode(text))
        except (AttributeError, ValueError, TypeError, RecursionError, CaptureError):
            continue
    return {key: tuple(set(values)) for key, values in extra.items()}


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
        self.retired = set()
        self.invalid = set()
        undo = _journal(library)
        for row in rows:
            cid = row["card_id"]
            try:
                history = decode(row.get(COLUMN) or "")
                history += undo.get((cid, row.get("load_id") or "", row.get("scanned_at") or ""), ())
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
                if face.retired and key not in index.sources[cid]:
                    self.retired.add(key)

    def disputes(self, pair) -> bool:
        if any(key in self.crops for key in pair):
            return True
        return bool(all(pair) and any(key in self.retired and mate not in self.partners[key]
                                     for key, mate in (pair, pair[::-1])))
