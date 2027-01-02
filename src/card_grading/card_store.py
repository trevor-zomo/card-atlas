"""Write an ordered card snapshot within the caller's SQLite transaction.

The sequence is a sort key, not a card's identity. Keep existing keys across
deletions, appends and restores where possible. A reorder or ambiguous IDs
still have to round-trip exactly, including cards waiting for ID repair.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from functools import lru_cache

from card_grading import card_history

_encode = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False, default=str).encode
INDEXED = ("card_id", "batch", "player", "year", "brand", "card_number", "triage", "kept_apart", "ai_grade")
_FIELDS = (*INDEXED, "data_json")
INSERT = f"INSERT INTO cards (seq,{','.join(_FIELDS)}) VALUES ({','.join('?' for _ in range(1 + len(_FIELDS)))})"
UPDATE = f"UPDATE cards SET {','.join(f'{key}=?' for key in _FIELDS)} WHERE seq=?"


@dataclass
class Snapshot:
    """The pre-edit rows already read for Activity inside this transaction."""

    order: dict[int, str]
    cards: dict[str, dict]
    restored: dict[str, tuple[int, dict]] | None = None

    @classmethod
    def read(cls, db: sqlite3.Connection) -> Snapshot:
        order, cards = {}, {}
        for seq, cid, raw in db.execute("SELECT seq,card_id,data_json FROM cards ORDER BY seq"):
            order[seq] = cid
            cards[cid] = parse(raw)
        return cls(order, cards)


def normalize(row: dict, columns: list[str]) -> dict[str, str]:
    return {col: "" if (value := row.get(col, "")) is None else str(value) for col in columns}


def values(row: dict[str, str]) -> tuple[str, ...]:
    return (*(row.get(key, "") for key in INDEXED), _encode(row))


@lru_cache(maxsize=2048)
def _flat(raw: str) -> dict[str, str] | None:
    row = json.loads(raw)
    if type(row) is dict and all(type(value) is str for value in row.values()):
        return row
    return None


def parse(raw: str) -> dict[str, str]:
    """Reuse parsing by exact SQLite value only. Every read still observes the current transaction."""
    if isinstance(raw, str) and len(raw) <= 4096 and (card := _flat(raw)) is not None:
        return card.copy()
    # Never retain large fields or share a nested value from a nonstandard catalogue.
    return json.loads(raw)


def decode(raw: str, defaults: dict[str, str]) -> dict[str, str]:
    """Columns added since the last edit read as blank without rewriting the card."""
    row = parse(raw)
    return row if len(row) == len(defaults) else defaults | row


def _positions(previous: dict[int, str], rows: list[dict]) -> list[int]:
    """Reuse gaps left by removals. Fall back to ordinal order for a moved or repeated row."""
    by_id = {cid: seq for seq, cid in previous.items()}
    if len(by_id) != len(previous):
        return list(range(len(rows)))
    positions = []
    last = -1
    for row in rows:
        seq = by_id.get(row.get("card_id"), last + 1)
        if seq <= last:
            return list(range(len(rows)))
        positions.append(seq)
        last = seq
    return positions


def apply_snapshot(db: sqlite3.Connection, columns: list[str], rows: list[dict], before: Snapshot | None) -> None:
    """Compare with Activity's input, or use raw SQLite values to skip decoding untouched rows."""
    if before and len(before.cards) == len(before.order):
        order = before.order
        raw = None
    else:
        order, raw = {}, {}
        for seq, cid, data in db.execute("SELECT seq,card_id,data_json FROM cards ORDER BY seq"):
            order[seq], raw[seq] = cid, data

    def saved(seq):
        if raw is not None:
            return json.loads(raw[seq])
        return before.cards[order[seq]]

    positions = _positions(order, rows)
    removed = order.keys() - set(positions)
    changed = {seq: (saved(seq), None) for seq in removed}
    additions, updates = [], []
    defaults = dict.fromkeys(columns, "")
    for seq, row in zip(positions, rows, strict=True):
        if seq in order:
            if raw is not None and _encode(row) == raw[seq]:
                continue
            old = saved(seq)
            if row == old:
                continue
            new = normalize(row, columns)
            if defaults | old == new:
                continue
            updates.append((*values(new), seq))
        else:
            old, new = None, normalize(row, columns)
            additions.append((seq, *values(new)))
        changed[seq] = (old, new)
    card_history.record(db, changed, restored=before.restored if before else None)
    db.executemany("DELETE FROM cards WHERE seq=?", ((seq,) for seq in removed))
    db.executemany(UPDATE, updates)
    db.executemany(INSERT, additions)


def upsert(db: sqlite3.Connection, row: dict, columns: list[str]) -> dict[str, str]:
    """Merge one indexed row inside the caller's transaction without touching any other card."""
    card_id = str(row.get("card_id") or "")
    existing = db.execute("SELECT seq, data_json FROM cards WHERE card_id=? ORDER BY seq LIMIT 1",
                          (card_id,)).fetchone()
    if existing is None:
        seq, = db.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM cards").fetchone()
        old = None
    else:
        seq, data = existing
        old = json.loads(data)
    new = normalize((old or {}) | row, columns)
    if old is not None and dict.fromkeys(columns, "") | old == new:
        return new
    card_history.record(db, {seq: (old, new)})
    if old is None:
        db.execute(INSERT, (seq, *values(new)))
    else:
        db.execute(UPDATE, (*values(new), seq))
    return new
