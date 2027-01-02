"""Relational history of the evidence behind each card, in the catalogue transaction.

The current scan owns the card's sort slot. A rescan or removal releases that
slot without deleting earlier evidence. Changing a label, measurement or grade
adds only a version of that result. A cleared result is an explicit empty version.
The original catalogue retains spreadsheet formatting and extension columns.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

VERSION = "2"

# The exact source identifiers matter. Neither a catalogue number nor a
# player identifies a physical copy, and the two faces can change independently.
_SCAN = (
    "card_id", "scanned_at", "load_id", "batch", "position", "capture_source", "dpi", "card_size",
    "sides", "image_revision", "scan_pairing", "manifest_sha256",
    *(f"{side}_{name}" for side in ("front", "back") for name in (
        "file", "original", "input_sha256", "crop_sha256", "backing_sha256", "fragment_sha256")),
)
_STAGES = {
    "card_measurements": (
        "centering_left_right", "centering_top_bottom", "centering_worst", "corner_wear", "border_marks",
        "corners_seen", "back_corners_seen", "condition_grade", "condition_note", "back_centering_grade",
        "centering_inferred", "centering_cropped", "centering_conflict", "edge_review", "measurement_media_sha256",
        "feed_edge_ceilings", "measured_sites", "backing_sites", "backing_review", "backing_conflicts",
        "backing_assessment_sha256", "corner_tip_review", "merged_corner_sites", "corner_sites_unverified",
        "measurement_revision",
    ),
    "card_identifications": (
        "card_code", "year", "brand", "card_number", "player", "team", "player_position", "read_by", "read_source",
        "read_number", "read_size", "read_front", "read_back", "read_warning", "identify_note", "read_media_sha256",
    ),
    "card_grades": (
        "scan_grade", "ai_grade", "ai_expected", "ai_probs", "ai_model", "ai_media_sha256", "ai_evidence_sha256",
        "own_grade",
    ),
}
_INTEGER = {"dpi", "corners_seen", "back_corners_seen"}
_REAL = {"centering_worst", "condition_grade", "back_centering_grade", "scan_grade", "ai_grade", "ai_expected",
         "own_grade"}
_RECORDED = "recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))"


def _columns(fields: tuple[str, ...]) -> str:
    def affinity(name):
        return "INTEGER" if name in _INTEGER else "REAL" if name in _REAL else "TEXT"
    return ", ".join(f"{name} {affinity(name)}" for name in fields)


def _insert(table, names):
    return f"INSERT INTO {table} ({','.join(names)}) VALUES ({','.join('?' for _ in names)})"


_NEW_SCAN = _insert("card_scans", ("card_seq", *_SCAN))
_RESULT = {table: _insert(table, ("scan_id", *fields)) for table, fields in _STAGES.items()}


def _values(row, fields):
    return tuple(row.get(key) or None for key in fields)


def _current_scan(db: sqlite3.Connection, seq: int) -> int:
    row = db.execute("SELECT scan_id FROM card_scans WHERE card_seq=?", (seq,)).fetchone()
    if row is None:
        raise sqlite3.IntegrityError(f"Missing scan history for catalogue row {seq}")
    return row[0]


def _record(db, seq, previous, current, scan_id=None):
    """Start a scan or append just the results that changed for an existing scan."""
    if previous is None:
        scan_id = db.execute(_NEW_SCAN, (seq, *_values(current, _SCAN))).lastrowid
    for table, fields in _STAGES.items():
        values = _values(current, fields)
        before = _values(previous, fields) if previous is not None else (None,) * len(fields)
        if values == before:
            continue
        if scan_id is None:
            scan_id = _current_scan(db, seq)
        db.execute(_RESULT[table], (scan_id, *values))


def install(db: sqlite3.Connection) -> None:
    """Migrate once. Only the current state of a legacy library is known at migration time."""
    def version():
        found = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return found[0] if found else ""

    if version() == VERSION:
        return
    db.execute("BEGIN IMMEDIATE")
    with db:
        current = version()
        if current == VERSION:
            return
        if current not in ("", "1"):
            raise sqlite3.DatabaseError(f"Unsupported catalogue schema {current}")
        db.execute(f"""CREATE TABLE IF NOT EXISTS card_scans (
            scan_id INTEGER PRIMARY KEY,
            card_seq INTEGER UNIQUE REFERENCES cards(seq) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED,
            {_RECORDED}, {_columns(_SCAN)})""")
        db.execute("CREATE INDEX IF NOT EXISTS scans_by_card ON card_scans(card_id, scanned_at, scan_id)")
        for table, fields in _STAGES.items():
            db.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES card_scans(scan_id),
                {_RECORDED}, {_columns(fields)})""")
            db.execute(f"CREATE INDEX IF NOT EXISTS {table}_by_scan ON {table}(scan_id, id)")
        # A prior client may have rewritten the flat catalogue since this schema was last used.
        db.execute("UPDATE card_scans SET card_seq=NULL WHERE card_seq IS NOT NULL")
        for seq, raw in db.execute("SELECT seq, data_json FROM cards ORDER BY seq"):
            _record(db, seq, None, json.loads(raw))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (VERSION,))


def record(db: sqlite3.Connection, changed: dict[int, tuple[dict | None, dict | None]], *,
           restored: dict[str, tuple[int, dict]] | None = None) -> None:
    """Move existing scans on reorder or undo. Reusing a card ID alone never restores a scan."""
    released = defaultdict(list)
    replaced = set()
    for seq, (old, new) in changed.items():
        if old is None:
            continue
        source = _values(old, _SCAN)
        if new is not None and source == _values(new, _SCAN):
            continue
        scan_id = _current_scan(db, seq)
        db.execute("UPDATE card_scans SET card_seq=NULL WHERE scan_id=?", (scan_id,))
        released[source].append((scan_id, old))
        replaced.add(seq)

    for seq, (old, new) in changed.items():
        if new is None:
            continue
        scan_id = None
        if old is None or seq in replaced:
            old = None
            if released and (matches := released.get(_values(new, _SCAN))):
                scan_id, old = matches.pop()
            elif restored and (prior := restored.get(new.get("card_id"))):
                if _values(prior[1], _SCAN) == _values(new, _SCAN):
                    scan_id, old = prior
            if scan_id is not None:
                linked = db.execute("UPDATE card_scans SET card_seq=? WHERE scan_id=? AND card_seq IS NULL "
                                    "AND card_id IS ?", (seq, scan_id, new.get("card_id") or None))
                if linked.rowcount != 1:
                    raise sqlite3.IntegrityError(f"Could not restore scan {scan_id}")
        _record(db, seq, old, new, scan_id)


def read(db: sqlite3.Connection, card_id: str) -> list[dict]:
    """Read one card's scans and stage versions in insertion order from a single snapshot."""
    def entries(sql, key):
        cursor = db.execute(sql, (key,))
        fields = [item[0] for item in cursor.description]
        return [dict(zip(fields, row, strict=True)) for row in cursor]

    scans = entries("SELECT * FROM card_scans WHERE card_id=? ORDER BY scan_id", card_id)
    for scan in scans:
        scan["current"] = scan.pop("card_seq") is not None
        for table in _STAGES:
            scan[table.removeprefix("card_")] = entries(
                f"SELECT * FROM {table} WHERE scan_id=? ORDER BY id", scan["scan_id"])
    return scans
