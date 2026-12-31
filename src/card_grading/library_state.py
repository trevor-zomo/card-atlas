"""Bounded read caches for the library display. Mutations always recheck the original records."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import stat
import sys
import threading
from pathlib import Path
from typing import NamedTuple

from card_grading import activity, capture, catalogue, confidence, dashboard, duplicates, evidence_checks, offline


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


def media_snapshot(library: Path, committed: str) -> tuple[str, bytes | None]:
    """Reuse one live walk for job invalidation and display verification when it covers all the files."""
    if committed and sys.platform == "darwin":
        from card_grading import mac_media

        paths, archives = evidence_checks._media_paths(library.resolve(), committed)
        # Ordinary images and originals are covered in their entirety. Archives
        # have extra recovery guards, receipts and companion rules of their own.
        if len(paths) >= 256 and not archives:
            if files := mac_media.tree(library, 5 * len(paths)):
                return files.hex(), files
    return evidence_checks.media_revision(library, committed), None


def projection_files(library: Path, rows: list[dict], files: bytes | None) -> bytes | None:
    """Require coverage of every stored path before reusing any evidence decision."""
    for row in rows:
        if row.get("recovery_position"):
            return None
        for name in ("front_file", "back_file", "front_original", "back_original"):
            rel = row.get(name)
            if rel and (not rel.startswith(("images/", "originals/")) or ".." in rel.split("/")):
                return None
    return files if files is not None else _tree(library, max(256, 20 * len(rows)))


def display_key(library: Path, revision: str, guide: str, settings: dict, rows: list[dict],
                *, files: bytes | None = None) -> DisplayKey | None:
    """Cache only regular libraries at a committed revision. Legacy paths get a fresh review."""
    if not rows or not guide or not (committed := catalogue.revision(library)):
        return None
    files = projection_files(library, rows, files)
    if files is None:
        return None
    # Include actual rows too. An external CSV import can occur between reading
    # the revision for the jobs poll and assembling the display.
    contents = _contents(settings, rows)
    return DisplayKey(revision, committed, dashboard.source(library)["key"], guide,
                      offline.signature(library), contents, files)


def queue_stamp(library: Path) -> tuple | None:
    """Polls skip reading rows only while both the database and its mirror are unchanged."""
    stamps = []
    for name in (catalogue.CATALOGUE_DB_FILE, catalogue.CATALOGUE_FILE, catalogue.CATALOGUE_DB_FILE + "-wal"):
        try:
            info = (library / name).lstat()
        except FileNotFoundError:
            if name == catalogue.CATALOGUE_DB_FILE:
                return None
            continue
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        if name.endswith("-wal") and not info.st_size:
            continue  # an idle SQLite reader may create an empty journal
        stamps.append((name, info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns))
    return tuple(stamps)


class QueuePreview(NamedTuple):
    """Only IDs and candidate positions for the progress display. Workers always select from real rows."""

    revision: str
    files: bytes
    stamp: tuple
    rows: list[dict]
    eligible: dict[str, tuple[int, ...]]

    def matches(self, library: Path, revision: str, files: bytes | None, stamp: tuple | None) -> bool:
        if self.revision != revision or stamp != self.stamp:
            return False
        if files is None:
            files = _tree(library, max(256, 20 * len(self.rows)))
        return files == self.files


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


def _card_hash(card: dict) -> bytes:
    return hashlib.sha256(json.dumps(card, separators=(",", ":")).encode()).digest()


def _nested(value):
    """Record just the mutable fields once. A typical card has over a hundred scalar fields."""
    if type(value) not in (list, dict):
        return None
    pairs = value.items() if type(value) is dict else enumerate(value)
    return tuple((k, _nested(v)) for k, v in pairs if type(v) not in (str, bool, int, float, type(None)))


def _detached(value, nested):
    if nested is None:
        return copy.deepcopy(value)
    result = value.copy()
    for key, children in nested:
        result[key] = _detached(value[key], children)
    return result


class _View(NamedTuple):
    card: dict
    nested: tuple
    digest: bytes

    @classmethod
    def create(cls, card):
        return cls(card, _nested(card), _card_hash(card))


class Review(NamedTuple):
    """Display values derived from the checked rows, media, settings, journal and price guide."""

    records: dict
    identities: dict
    rescans: list
    checks: list
    notices: dict
    holds: dict
    issues: dict
    shared: set
    eligible: dict[str, tuple[int, ...]]
    totals: dict
    submission: dict
    stale: dict
    sets: list | None


class _Display(NamedTuple):
    key: DisplayKey
    views: list[_View]
    details: Review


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
        if entry is None or entry.key != key:
            return None
        cards = [_detached(view.card, view.nested) for view in entry.views]
        return (cards, copy.deepcopy(entry.details)), [view.digest for view in entry.views]

    def store(self, key: DisplayKey, projection: tuple) -> list[bytes]:
        cards, details = copy.deepcopy(projection)
        entry = _Display(key, [_View.create(card) for card in cards], details)
        with self._lock:
            self._entry = entry
        return [view.digest for view in entry.views]

    def edited(self, app, rows: list[dict], before: dict, row: dict, event: str) -> dict | None:
        """Advance a verified display after a committed annotation. Never authorize a write from a cached card."""
        with self._lock:
            entry = self._entry
        if not entry or not event:
            return None
        key, views, details = entry
        cid = row["card_id"]
        changed = {name: row.get(name, "") for name in row.keys() | before.keys() if before.get(name) != row.get(name)}
        if not changed or changed.keys() - {"note", "category", "rarity"}:
            return None
        if (cid in details.notices or cid in details.shared or cid in details.holds or cid in details.issues
                or cid in details.records or cid in duplicates.copy_groups(rows) or duplicates.pending(row)):
            return None
        stamp = queue_stamp(app.library)
        current = _plain_edit(app.library, event, before, row, key.committed)
        if not current:
            return None
        positions = [i for i, item in enumerate(rows) if item["card_id"] == cid]
        if len(positions) != 1 or len(views) != len(rows):
            return None
        i = positions[0]
        view = views[i].card
        if (view["card_id"] != cid or view.get("edit_version") != activity.version(before)
                or view.get("grading_status") or view.get("position_conflict")):
            return None
        settings = app.settings()
        if _contents(settings, [*rows[:i], before, *rows[i+1:]]) != key.contents:
            return None
        revision, files = app._library_snapshot()
        fresh = display_key(app.library, revision, app.guide_version(), settings, rows, files=files)
        if (not fresh or fresh.committed != current or fresh != key._replace(
                committed=current, revision=fresh.revision, contents=fresh.contents)):
            return None
        updated = view | changed | {"edit_version": activity.version(row)}
        revised = [*views[:i], _View.create(updated), *views[i+1:]]
        with self._lock:
            if self._entry is not entry:
                return None
            self._entry = _Display(fresh, revised, details)
        app._remember_queue(fresh.revision, fresh.files, stamp, rows, details.eligible)
        return copy.deepcopy(updated)


class CardChanges:
    """Opt-in transport for the card list. Keep only hashes, never a previous user's card data."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last: tuple[str, str, dict[str, bytes]] | None = None

    def encode(self, state: dict, base: str, *, fingerprints: list[bytes] | None = None) -> dict:
        source = state["home"]["source"]["key"]
        cards = state["cards"]
        if not source or not (base == "v1" or base.startswith("v1-")):
            return state
        hashes: dict[str, bytes] = {}
        digest = hashlib.sha256(json.dumps((source, state["library"])).encode())
        for i, card in enumerate(cards):
            cid = card.get("card_id")
            if not cid or cid in hashes:
                return state
            hashes[cid] = fingerprints[i] if fingerprints is not None else _card_hash(card)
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
