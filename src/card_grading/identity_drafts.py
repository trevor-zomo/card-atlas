"""Saved suggestions stay separate from the catalogue until a collector confirms a card."""

from __future__ import annotations

import hashlib
import json
import uuid
from functools import lru_cache
from pathlib import Path

from card_grading import catalogue

FIELDS = ("card_id", "scanned_at", "batch", "front_file", "back_file", "year", "brand", "card_number", "player",
          "team", "player_position", "card_code", "read_by", "identify_note", "card_size", "dpi", "second_look")


@lru_cache(maxsize=4096)
def _digest(path: Path, changes: tuple) -> str:
    """Stat keys invalidate the in-memory cache. Only the digest travels with a backup."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 512), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_digest(root: Path, relative: str | Path) -> str:
    """Read only regular files inside the resolved library, with the same cache as drafts."""
    try:
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            st = path.stat()
            return _digest(path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    except (OSError, RuntimeError, ValueError):
        pass
    return ""


def signature(library: Path, row: dict) -> str:
    fields = [str(row.get(k) or "") for k in FIELDS]
    if row.get("inherited_set"):
        fields.append(row["inherited_set"])
    root = library.resolve()
    for key in ("front_file", "back_file"):
        fields.append(file_digest(root, row.get(key) or ""))
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def records(library: Path, *, ids: list[str] | None = None) -> dict[str, dict]:
    query = "SELECT card_id, record FROM identity_reviews"
    if ids is not None and len(ids) < 500:
        if not ids:
            return {}
        query += " WHERE card_id IN (" + ",".join("?" for _ in ids) + ")"
        return {cid: json.loads(data) for cid, data in catalogue.review_data(library, query, tuple(ids))}
    return {cid: json.loads(data) for cid, data in catalogue.review_data(
        library, query)}


def current(library: Path, row: dict, saved: dict) -> dict:
    record = saved.get(row["card_id"])
    return record if record and record.get("signature") == signature(library, row) else {}


def held_ids(library: Path, rows: list[dict], *, settling: set[str] | frozenset = frozenset()) -> set[str]:
    """Background work must not rewrite cards in the collector's review queue.

    ``settling``: cards whose pair the caller is about to settle. A saved draft keeps those on hold too.
    """
    from card_grading import capture_quality, match_evidence

    saved = records(library)
    return {r["card_id"] for r in rows if capture_quality.pair_flagged(r)
            or (r["card_id"] not in settling and match_evidence.pair_hold(r))
            or (not r.get("card_code") and current(library, r, saved))}


def version(library: Path, row: dict, record: dict) -> str:
    return version_for(signature(library, row), record)


def version_for(checked_signature: str, record: dict) -> str:
    """Use the same observed image bytes for the version check and the eventual write."""
    return checked_signature + "-" + record.get("revision", "")


def store(db, cid: str, record: dict) -> None:
    data = record | {"revision": uuid.uuid4().hex}
    db.execute("INSERT OR REPLACE INTO identity_reviews VALUES (?, ?)", (cid, json.dumps(data)))
