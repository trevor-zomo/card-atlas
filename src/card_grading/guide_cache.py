"""Disposable, versioned indexes for large price guides. Never read code or Python objects from disk."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from card_grading import pricedb

# Increment when price selection, normalization, or the serialized layout changes.
SCHEMA = 1
MIN_BYTES = 8 * 1024 * 1024
MAX_BYTES = 256 * 1024 * 1024


class Guide(bytes):
    """The same wire bytes, carrying a private index location inside this process."""

    index_path: Path


def load(library: Path, signature: tuple) -> tuple[bytes, str]:
    from card_grading import offline

    location_key = location(library, signature, offline.FORMAT)
    cached = read(*location_key) if location_key else None
    if cached:
        data, version = cached
    else:
        export = offline.guide_export(library, sync=False)
        data, version = json.dumps(export, separators=(",", ":")).encode(), export["version"]
        if location_key and offline.signature(library) == signature:
            write(*location_key, version, data)
    if location_key:
        data = Guide(data)
        data.index_path = location_key[0].with_suffix(".index")
    return data, version


def _root() -> Path:
    if path := os.environ.get("CARD_ATLAS_CACHE"):
        return Path(path)
    base = Path.home() / "Library/Caches" if sys.platform == "darwin" else Path(
        os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "CardAtlas"


def location(library: Path, signature: tuple, version: int) -> tuple[Path, str] | None:
    """Keep a single replaceable entry per library and require a real database identity."""
    try:
        if not signature[-1] or (library / pricedb.DB_FILE).stat().st_size < MIN_BYTES:
            return None
        name = hashlib.sha256(os.fsencode(library.resolve())).hexdigest()
        key = hashlib.sha256(json.dumps([SCHEMA, version, signature]).encode()).hexdigest()
        return _root() / "guides" / (name + ".guide"), key
    except (OSError, RuntimeError):
        return None


def read(path: Path, key: str) -> tuple[bytes, str] | None:
    """A missing, truncated or stale file is a miss. Hash the metadata as well as the payload."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        with path.open("rb") as f:
            header = f.readline(256)
            if not header.endswith(b"\n"):
                return None
            source, version, digest = header.decode("ascii").strip().split(" ")
            if source != key or not version:
                return None
            size = os.fstat(f.fileno()).st_size
            if size > MAX_BYTES:
                return None
            payload = f.read(size + 1)
        if len(payload) <= MAX_BYTES and payload and _digest(key, version, payload) == digest:
            return payload, version
    except (OSError, ValueError):
        pass
    return None


def _digest(key: str, version: str, payload: bytes) -> str:
    digest = hashlib.sha256(f"{key} {version}\n".encode("ascii"))
    digest.update(payload)
    return digest.hexdigest()


def write(path: Path, key: str, version: str, payload: bytes) -> None:
    if not payload or len(payload) + 256 > MAX_BYTES:
        return
    temp = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(f"{key} {version} {_digest(key, version, payload)}\n".encode("ascii"))
            f.write(payload)
        os.replace(temp, path)
    except OSError:
        # Full disks and read-only cache directories must not prevent a guide lookup.
        if temp:
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)
