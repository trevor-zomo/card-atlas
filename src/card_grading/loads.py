"""Immutable intake groups. Moving a card never changes the load it came in with."""

from __future__ import annotations

import hashlib
import json


def load_key(row: dict) -> tuple[str, str]:
    """New loads can arrive in the same second. Old catalogues have only box and time."""
    return row.get("batch") or "", row.get("load_id") or row.get("scanned_at") or ""


def legacy_id(row: dict) -> str:
    return "legacy-" + hashlib.sha256(json.dumps(load_key(row)).encode()).hexdigest()[:24]
