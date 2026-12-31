"""Bounded read caches for the library display. Mutations always recheck the original records."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import threading
from pathlib import Path

from card_grading import catalogue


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


def display_key(library: Path, revision: str, guide: str, settings: dict, rows: list[dict]) -> tuple | None:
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
    contents = hashlib.sha256(json.dumps((settings, rows), separators=(",", ":")).encode()).digest()
    files = _tree(library, max(256, 20 * len(rows)))
    if files is None:
        return None
    return revision, committed, guide, contents, files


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
