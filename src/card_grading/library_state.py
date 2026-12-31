"""Bounded read caches for the library display. Mutations always recheck the original records."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import stat
import threading
from pathlib import Path
from typing import NamedTuple

from card_grading import activity, capture, catalogue, confidence, dashboard, duplicates, offline


class DisplayKey(NamedTuple):
    revision: str
    committed: str
    source: str
    guide: str
    prices: tuple
    contents: bytes
    files: bytes


def _tree(root: Path, limit: int) -> bytes | None:
    """Track edits and removals, including kept originals, old journal sources and new archive companions."""
    digest = hashlib.sha256()
    pending = [root / "images", root / "originals"]
    try:
        while pending:
            path = pending.pop()
            try:
                info = path.lstat()
            except FileNotFoundError:
                if path.parent != root:
                    return None
                digest.update(b"missing" + os.fsencode(path))
                continue
            if not stat.S_ISDIR(info.st_mode):
                return None
            with os.scandir(path) as entries:
                for entry in entries:
                    limit -= 1
                    if limit < 0:
                        return None
                    st = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        pending.append(Path(entry.path))
                    elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                        return None
                    digest.update(os.fsencode(entry.path) + b"\0")
                    digest.update(repr((st.st_dev, st.st_ino, st.st_mode, st.st_size,
                                        st.st_mtime_ns, st.st_ctime_ns)).encode())
    except OSError:
        return None
    return digest.digest()


def _contents(settings: dict, rows: list[dict]) -> bytes:
    return hashlib.sha256(json.dumps((settings, rows), separators=(",", ":")).encode()).digest()


def display_key(library: Path, revision: str, guide: str, settings: dict, rows: list[dict]) -> DisplayKey | None:
    """Cache only regular libraries at a committed revision. Legacy paths get a fresh review."""
    if not rows or not guide or not (committed := catalogue.revision(library)):
        return None
    for row in rows:
        if row.get("recovery_position"):
            return None
        for name in ("front_file", "back_file", "front_original", "back_original"):
            rel = row.get(name)
            if rel and (not rel.startswith(("images/", "originals/")) or ".." in rel.split("/")):
                return None
    # Include actual rows too. An external CSV import can occur between reading
    # the revision for the jobs poll and assembling the display.
    contents = _contents(settings, rows)
    files = _tree(library, max(256, 20 * len(rows)))
    if files is None:
        return None
    return DisplayKey(revision, committed, dashboard.source(library)["key"], guide,
                      offline.signature(library), contents, files)


def _plain_edit(library: Path, event: str, before: dict, row: dict, committed: str) -> str:
    """Require the exact next transaction to be a single edit without secondary review or file changes."""
    cid = row["card_id"]
    try:
        found = catalogue.review_data(library, """
            SELECT (SELECT value FROM meta WHERE key='previous_revision'),
                   (SELECT value FROM meta WHERE key='revision'), id, payload
            FROM activity ORDER BY seq DESC LIMIT 1""")
        if not found:
            return ""
        parent, current, last, raw = found[0]
        if parent != committed or last != event:
            return ""
        payload = json.loads(raw)
        if payload["originals"] or payload["images"] or set(payload["cards"]) != {cid}:
            return ""
        change = payload["cards"][cid]
        if set(change) != {"values", "expected"} or not set(change["values"]) <= {"note", "category", "rarity"}:
            return ""
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        return ""
    # Old intakes can encode evidence in editable notes. An ordinary note must
    # leave pairing, page ownership, capture warnings and the feed edge alone.
    for item in (before, row):
        if (capture.pair_flagged(item) or capture.REUSED_PAGE in (item.get("note") or "")
                or capture.reported_cut(item) or confidence.capture_issue(item)):
            return ""
    return current


class DisplayCache:
    """One immutable-by-ownership entry per app. No file, database or reader calls under this lock."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entry = None

    def get(self, key: tuple | None):
        if key is None:
            return None
        with self._lock:
            entry = self._entry
        if entry is not None and entry[0] == key:
            return copy.deepcopy(entry[1])
        return None

    def store(self, key: tuple, projection: tuple) -> None:
        entry = key, copy.deepcopy(projection)
        with self._lock:
            self._entry = entry

    def edited(self, app, rows: list[dict], before: dict, row: dict, event: str) -> dict | None:
        """Advance a verified display after a committed annotation. Never authorize a write from a cached card."""
        with self._lock:
            entry = self._entry
        if not entry or not event:
            return None
        key, projection = entry
        cid = row["card_id"]
        changed = {name: row.get(name, "") for name in row.keys() | before.keys() if before.get(name) != row.get(name)}
        if not changed or changed.keys() - {"note", "category", "rarity"}:
            return None
        cards, records, _, _, _, notices, holds, issues, shared = projection
        if (cid in notices or cid in shared or cid in holds or cid in issues or cid in records
                or cid in duplicates.copy_groups(rows) or duplicates.pending(row)):
            return None
        current = _plain_edit(app.library, event, before, row, key.committed)
        if not current:
            return None
        positions = [i for i, item in enumerate(rows) if item["card_id"] == cid]
        if len(positions) != 1 or len(cards) != len(rows):
            return None
        i = positions[0]
        view = cards[i]
        if (view["card_id"] != cid or view.get("edit_version") != activity.version(before)
                or view.get("grading_status") or view.get("position_conflict")):
            return None
        settings = app.settings()
        if _contents(settings, [*rows[:i], before, *rows[i+1:]]) != key.contents:
            return None
        fresh = display_key(app.library, app.library_revision(), app.guide_version(), settings, rows)
        if (not fresh or fresh.committed != current or fresh != key._replace(
                committed=current, revision=fresh.revision, contents=fresh.contents)):
            return None
        updated = view | changed | {"edit_version": activity.version(row)}
        revised = [*cards[:i], updated, *cards[i+1:]]
        with self._lock:
            if self._entry is not entry:
                return None
            self._entry = fresh, (revised, *projection[1:])
        return copy.deepcopy(updated)


class CardChanges:
    """Opt-in transport for the card list. Keep only hashes, never a previous user's card data."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last: tuple[str, str, dict[str, bytes]] | None = None

    def encode(self, state: dict, base: str) -> dict:
        source = state["home"]["source"]["key"]
        cards = state["cards"]
        if not source or not (base == "v1" or base.startswith("v1-")):
            return state
        hashes: dict[str, bytes] = {}
        digest = hashlib.sha256(json.dumps((source, state["library"])).encode())
        for card in cards:
            cid = card.get("card_id")
            if not cid or cid in hashes:
                return state
            hashes[cid] = hashlib.sha256(json.dumps(card, separators=(",", ":")).encode()).digest()
            digest.update(hashes[cid])
        token = "v1-" + digest.hexdigest()
        with self._lock:
            last = self._last
            self._last = source, token, hashes
        result = state | {"cards_token": token}
        if last is not None and last[:2] == (source, base):
            changed = [card for key, card in zip(hashes, cards, strict=True) if hashes[key] != last[2].get(key)]
            if len(changed) < len(cards):
                # The authoritative order encodes additions, removals and moves.
                del result["cards"]
                result["cards_delta"] = {"base": base, "order": list(hashes), "changed": changed}
        return result
