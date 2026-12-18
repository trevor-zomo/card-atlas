"""SQLite-backed card library catalogue with transparent ``cards.csv`` compatibility.

Every library stores its canonical rows in ``<library>/cards.db`` (SQLite WAL mode with
indexed lookup columns) while keeping ``<library>/cards.csv`` seamlessly in sync:

- Reading an existing ``cards.csv`` auto-migrates into ``cards.db`` on first access.
- If ``cards.csv`` is edited externally (e.g. in a spreadsheet or test), its ``(mtime_ns, size)``
  signature change is detected automatically and re-imported into ``cards.db``.
- Writing updates ``cards.db`` inside an atomic transaction and atomically mirrors ``cards.csv``
  (unless ``CARD_GRADING_NO_CSV_SYNC=1`` is set for very large libraries, in which case CSV export
  happens on demand via :func:`export_csv` and during backups).
- Provides O(1) indexed helpers (:func:`count_cards`, :func:`get_card`, :func:`upsert_card`,
  :func:`delete_card`) and safe online SQLite backups (:func:`backup_database`).

Which of the two files is believed:

- ``cards.csv`` is there and is not the file that the database last saw (another size or time): it was
  edited from outside, and is read into the database.
- ``cards.csv`` is there and is the file that the database last saw: the database. With
  ``CARD_GRADING_NO_CSV_SYNC=1`` that file is older than the database, and is known to be.
- ``cards.csv`` is not there: the database. Removing ``cards.csv`` alone therefore does not empty a
  library; remove ``cards.db`` as well (:func:`catalogue_exists` says whether either is there).

When the database cannot be written, a library that mirrors ``cards.csv`` goes on from that file (a
damaged database is set aside as ``cards.db.damaged-<time>`` and made anew). Where the database is the
only copy, :class:`CatalogueError` is raised instead of losing a change or showing an empty library.
"""

from __future__ import annotations

import contextlib
import csv
import datetime
import json
import logging
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

CATALOGUE_FILE = "cards.csv"
CATALOGUE_DB_FILE = "cards.db"
DB_TRANSIENT_SUFFIXES = ("-wal", "-shm", "-journal")
SCHEMA_VERSION = "1"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upload_receipts (
    upload_id TEXT PRIMARY KEY,
    batch TEXT NOT NULL,
    card_ids TEXT NOT NULL,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS measurement_runs (
    id TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    changes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rescan_queue (
    card_id TEXT PRIMARY KEY,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rescan_session (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inbox_later (
    card_id TEXT PRIMARY KEY,
    issue TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cleanup_session (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identity_reviews (
    card_id TEXT PRIMARY KEY,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grading_checks (
    card_id TEXT PRIMARY KEY,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS capture_identities (
    card_id TEXT NOT NULL, scanned_at TEXT NOT NULL,
    capture_id TEXT UNIQUE NOT NULL, specimen_id TEXT UNIQUE NOT NULL,
    PRIMARY KEY(card_id, scanned_at)
);
CREATE TABLE IF NOT EXISTS grading_submissions (
    id TEXT PRIMARY KEY, specimen_id TEXT NOT NULL, capture_id TEXT NOT NULL,
    submitted TEXT NOT NULL, snapshot TEXT NOT NULL,
    result TEXT, certificate_key TEXT, voided_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS grading_open ON grading_submissions(specimen_id)
    WHERE result IS NULL AND voided_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS grading_certificate ON grading_submissions(certificate_key)
    WHERE voided_at IS NULL;
CREATE TABLE IF NOT EXISTS activity (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT UNIQUE NOT NULL,
    created TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    card_id TEXT NOT NULL,
    player TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    run_id TEXT NOT NULL,
    undone_by TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity_cards (
    seq INTEGER NOT NULL,
    card_id TEXT NOT NULL,
    PRIMARY KEY (card_id, seq)
);
CREATE TABLE IF NOT EXISTS activity_images (
    digest TEXT PRIMARY KEY,
    body BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS image_recovery (
    slot INTEGER PRIMARY KEY CHECK(slot=1),
    files TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (
    seq INTEGER PRIMARY KEY,
    card_id TEXT NOT NULL DEFAULT '',
    batch TEXT NOT NULL DEFAULT '',
    player TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    brand TEXT NOT NULL DEFAULT '',
    card_number TEXT NOT NULL DEFAULT '',
    triage TEXT NOT NULL DEFAULT '',
    kept_apart TEXT NOT NULL DEFAULT '',
    ai_grade TEXT NOT NULL DEFAULT '',
    data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cards_card_id ON cards(card_id);
CREATE INDEX IF NOT EXISTS idx_cards_batch ON cards(batch);
CREATE INDEX IF NOT EXISTS idx_cards_player ON cards(player);
CREATE INDEX IF NOT EXISTS idx_cards_triage ON cards(triage);
"""


class CatalogueError(OSError):
    """The catalogue's database is the only copy and could not be read or written; the message says why.

    An ``OSError``, as a catalogue file that cannot be written is: whatever handles those handles this.
    """


def catalogue_exists(library: Path) -> bool:
    """Whether a library has a catalogue: ``cards.csv``, or ``cards.db`` alone (see the module's notes)."""
    return (Path(library) / CATALOGUE_FILE).is_file() or (Path(library) / CATALOGUE_DB_FILE).is_file()


def db_path_for(csv_path: Path) -> Path:
    """Return the companion SQLite database path for a catalogue CSV path."""
    path = Path(csv_path)
    if path.name == CATALOGUE_FILE:
        return path.with_name(CATALOGUE_DB_FILE)
    return path.with_suffix(".db")


def _csv_sync_enabled(sync_csv: bool | None) -> bool:
    if sync_csv is not None:
        return sync_csv
    return os.environ.get("CARD_GRADING_NO_CSV_SYNC", "").strip().lower() not in ("1", "true", "yes")


def _csv_signature(csv_path: Path) -> tuple[int, int] | None:
    try:
        st = csv_path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.executescript(_SCHEMA_SQL)
    except BaseException:
        conn.close()
        raise
    return conn


def _is_damaged(error: sqlite3.Error) -> bool:
    """Whether a database error says that the file itself is no good, not that it is busy or cannot be reached."""
    code = getattr(error, "sqlite_errorcode", None)   # (Python 3.11 and later)
    if code is not None:
        return code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
    return "malformed" in str(error) or "not a database" in str(error)


def _set_aside(db_path: Path) -> None:
    """Move a damaged database, and what belongs to it, out of the way under a name with the time."""
    stamp = f"{datetime.datetime.now():%Y%m%d-%H%M%S}"
    for suffix in ("", *DB_TRANSIENT_SUFFIXES):
        part = db_path.with_name(db_path.name + suffix)
        if part.is_file():
            os.replace(part, db_path.with_name(f"{db_path.name}.damaged-{stamp}{suffix}"))


def _store_in_db(
    db_path: Path,
    columns: list[str],
    rows: list[dict],
    csv_sig: tuple[int, int] | None,
    *,
    csv_holds_them: bool,
) -> None:
    """Replace the database's rows. ``csv_holds_them``: ``cards.csv`` was just written with the same rows.

    A damaged database is set aside and made anew. If the rows still cannot be stored and ``cards.csv``
    holds them, that is left at a warning: the database no longer matches the file, so the next read
    takes the file. Otherwise the database is the only copy, and the failure is raised.
    """
    try:
        with contextlib.closing(_connect(db_path)) as conn:
            _replace_db_contents(conn, columns, rows, csv_sig)
        return
    except (OSError, sqlite3.Error) as first:
        error: Exception = first
    if isinstance(error, sqlite3.Error) and _is_damaged(error):
        try:
            _set_aside(db_path)
            with contextlib.closing(_connect(db_path)) as conn:
                _replace_db_contents(conn, columns, rows, csv_sig)
            log.warning("%s was damaged (%s): it was set aside and made anew", db_path, error)
            return
        except (OSError, sqlite3.Error) as second:
            error = second
    if not csv_holds_them:
        raise CatalogueError(f"The catalogue database {db_path} could not be written: {error}") from error
    log.warning("%s could not be written (%s): the cards are in %s, and are read from there",
                db_path, error, CATALOGUE_FILE)


def _read_csv_raw(csv_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if not csv_path.is_file():
        return [], []
    with open(csv_path, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    for row in rows:
        row.pop(None, None)
    columns = [column for column in (reader.fieldnames or []) if column]
    return columns, rows


def _write_csv_atomic(csv_path: Path, columns: list[str], rows: list[dict]) -> tuple[int, int]:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = csv_path.with_suffix(".csv.tmp")
    with open(temporary, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, restval="", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, csv_path)
    sig = _csv_signature(csv_path)
    assert sig is not None
    return sig


def _normalize_row(row: dict, columns: list[str]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for col in columns:
        val = row.get(col, "")
        normalized[col] = "" if val is None else str(val)
    return normalized


def _row_tuple(seq: int, row: dict[str, str]) -> tuple:
    return (
        seq,
        str(row.get("card_id") or ""),
        str(row.get("batch") or ""),
        str(row.get("player") or ""),
        str(row.get("year") or ""),
        str(row.get("brand") or ""),
        str(row.get("card_number") or ""),
        str(row.get("triage") or ""),
        str(row.get("kept_apart") or ""),
        str(row.get("ai_grade") or ""),
        json.dumps(row, separators=(",", ":"), ensure_ascii=False),
    )


def _get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {k: v for k, v in conn.execute("SELECT key, value FROM meta")}


def _mark_changed(conn: sqlite3.Connection) -> None:
    # This token must commit (or roll back) in the same transaction as the change.
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('revision', lower(hex(randomblob(16))))")


def revision(library: Path) -> str:
    """A cheap change token, including review-only and database-only writes."""
    try:
        found = review_data(library, "SELECT value FROM meta WHERE key='revision'")
    except sqlite3.Error:
        # Let the normal catalogue read handle damaged databases and CSV recovery.
        return ""
    return found[0][0] if found else ""


def _replace_db_contents(
    conn: sqlite3.Connection,
    columns: list[str],
    rows: list[dict],
    csv_sig: tuple[int, int] | None,
    *,
    receipt: tuple[str, str, list[str], str] | None = None,
    review: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    norm_rows = [_normalize_row(row, columns) for row in rows]
    conn.execute("BEGIN IMMEDIATE")
    try:
        if receipt is not None:
            upload_id, batch, ids, added_at = receipt
            conn.execute("INSERT INTO upload_receipts VALUES (?, ?, ?, ?)",
                         (upload_id, batch, json.dumps(ids), added_at))
        if review is not None:
            review(conn)
        conn.execute("DELETE FROM cards")
        conn.executemany(
            """
            INSERT INTO cards (
                seq, card_id, batch, player, year, brand, card_number,
                triage, kept_apart, ai_grade, data_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [_row_tuple(i, row) for i, row in enumerate(norm_rows)],
        )
        meta_items = [
            ("schema_version", SCHEMA_VERSION),
            ("columns_json", json.dumps(columns, ensure_ascii=False)),
            ("csv_mtime_ns", "" if csv_sig is None else str(csv_sig[0])),
            ("csv_size", "" if csv_sig is None else str(csv_sig[1])),
        ]
        conn.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", meta_items)
        _mark_changed(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _db_matches_csv(meta: dict[str, str], csv_sig: tuple[int, int] | None) -> bool:
    if "columns_json" not in meta:
        return False
    if csv_sig is None:
        return True
    return meta.get("csv_mtime_ns") == str(csv_sig[0]) and meta.get("csv_size") == str(csv_sig[1])


def _read_db_rows(conn: sqlite3.Connection, meta: dict[str, str]) -> tuple[list[str], list[dict[str, str]]]:
    columns = json.loads(meta.get("columns_json") or "[]")
    rows = [json.loads(raw) for (raw,) in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
    return columns, rows


def _checked_meta(db: Path) -> dict[str, str] | None:
    """Retry a transient read once. An unavailable DB is never evidence of a CSV edit."""
    if not db.is_file():
        return None
    for attempt in range(2):
        try:
            with contextlib.closing(_connect(db)) as conn:
                return _get_meta(conn)
        except sqlite3.Error as error:
            if _is_damaged(error) and _csv_sync_enabled(None):
                return None  # legacy recovery from a mirrored CSV only
            if attempt or _is_damaged(error):
                raise CatalogueError(f"The catalogue database {db} could not be read: {error}") from error
    raise AssertionError("unreachable")


def _ensure_db_synced(
    csv_path: Path,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> tuple[Path, bool]:
    """Import a new or externally edited CSV only after checking the current DB under the lock."""
    db = db_path_for(csv_path)
    sig = _csv_signature(csv_path)
    meta = _checked_meta(db)
    if meta is not None and _db_matches_csv(meta, sig):
        return db, True
    if sig is None and not db.is_file():
        return db, False
    with lock_fn(csv_path.parent) if lock_fn else contextlib.nullcontext():
        sig = _csv_signature(csv_path)
        meta = _checked_meta(db)
        if meta is not None and _db_matches_csv(meta, sig):
            return db, True
        if sig is None:
            if db.is_file():
                raise CatalogueError(f"The catalogue database {db} could not be read")
            return db, False
        columns, rows = _read_csv_raw(csv_path)
        if _csv_signature(csv_path) != sig:
            raise CatalogueError("The catalogue changed during import. Retry the read.")
        try:
            with contextlib.closing(_connect(db)) as conn:
                _replace_db_contents(conn, columns, rows, sig)
            return db, True
        except (OSError, sqlite3.Error):
            # A proven external edit or the first migration may be on a read-only disk.
            return db, False


def read_catalogue(
    csv_path: Path,
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Use a consistent SQLite snapshot and fall back only for a confirmed CSV import."""
    path = Path(csv_path)
    db, ready = _ensure_db_synced(path, lock_fn)
    if not ready:
        return _read_csv_raw(path)
    try:
        with contextlib.closing(_connect(db)) as conn:
            conn.execute("BEGIN")
            return _read_db_rows(conn, _get_meta(conn))
    except sqlite3.Error as error:
        raise CatalogueError(f"The catalogue database {db} could not be read: {error}") from error


def upload_receipt(library: Path, upload_id: str) -> dict | None:
    db = library / CATALOGUE_DB_FILE
    if not upload_id or not db.is_file():
        return None
    with contextlib.closing(_connect(db)) as conn:
        row = conn.execute("SELECT batch, card_ids, added_at FROM upload_receipts WHERE upload_id=?",
                           (upload_id,)).fetchone()
    if row is None:
        return None
    ids = json.loads(row[1])
    return dict(id=upload_id, batch=row[0], cards=len(ids), card_ids=ids, added_at=row[2])


def commit_upload(path: Path, columns: list[str], rows: list[dict], upload_id: str, added: list[dict]) -> None:
    """Caller holds the library lock. Publish the CSV mirror only after the receipt and rows commit."""
    columns = list(dict.fromkeys([*columns, *(k for row in rows for k in row if k)]))
    receipt = (upload_id, added[0]["batch"], [row["card_id"] for row in added], added[0]["scanned_at"])
    with contextlib.closing(_connect(db_path_for(path))) as conn:
        _replace_db_contents(conn, columns, rows, _csv_signature(path), receipt=receipt)
    if _csv_sync_enabled(None):
        export_csv(path.parent)


def commit_review(library: Path, review: Callable[[sqlite3.Connection], None],
                  catalogue: tuple[list[str], list[dict]] | None = None) -> None:
    """Commit review metadata and any corresponding card changes as one locked transaction.

    Like commit_upload, the caller holds the library lock. A preview never rewrites the CSV.
    """
    path = library / CATALOGUE_FILE
    with contextlib.closing(_connect(db_path_for(path))) as conn:
        if catalogue is None:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                before = conn.total_changes
                review(conn)
                if conn.total_changes > before:
                    _mark_changed(conn)
            return
        columns, rows = catalogue
        columns = list(dict.fromkeys([*columns, *(key for row in rows for key in row if key)]))
        _replace_db_contents(conn, columns, rows, _csv_signature(path), review=review)
    if _csv_sync_enabled(None):
        export_csv(library)


def review_data(library: Path, query: str, args: tuple = ()) -> list[tuple]:
    """Read a snapshot of the review tables, including libraries created before review history."""
    db = library / CATALOGUE_DB_FILE
    if not db.is_file():
        return []
    with contextlib.closing(_connect(db)) as conn:
        return conn.execute(query, args).fetchall()


def write_catalogue(
    csv_path: Path,
    columns: list[str],
    rows: list[dict],
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
    sync_csv: bool | None = None,
) -> None:
    """Atomically write the catalogue to SQLite ``cards.db`` and (by default) mirror ``cards.csv``."""
    path = Path(csv_path)
    merged_columns = list(dict.fromkeys([*columns, *(column for row in rows for column in row if column)]))
    do_csv = _csv_sync_enabled(sync_csv)
    db_path = db_path_for(path)

    ctx = lock_fn(path.parent) if lock_fn is not None else contextlib.nullcontext()
    with ctx:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Without a CSV of its own to write, the database notes the ``cards.csv`` that lies there (if any):
        # that file is then known to be older than the database, and only a change to it is taken for an
        # edit from outside. Noting nothing would have the next read take the old file for such an edit
        csv_sig = _write_csv_atomic(path, merged_columns, rows) if do_csv else _csv_signature(path)
        _store_in_db(db_path, merged_columns, rows, csv_sig, csv_holds_them=do_csv)


def export_csv(
    library: Path,
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> Path:
    """Export the current SQLite catalogue to ``<library>/cards.csv`` and record its signature."""
    csv_path = Path(library) / CATALOGUE_FILE
    db_path = db_path_for(csv_path)
    ctx = lock_fn(Path(library)) if lock_fn is not None else contextlib.nullcontext()
    with ctx:
        columns, rows = read_catalogue(csv_path)
        sig = _write_csv_atomic(csv_path, columns, rows)
        if db_path.is_file():
            with contextlib.closing(_connect(db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    [("csv_mtime_ns", str(sig[0])), ("csv_size", str(sig[1]))],
                )
                conn.execute("COMMIT")
    return csv_path


def count_cards(
    library: Path,
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> int:
    """Return the total number of cards in ``library`` via O(1) SQLite ``COUNT(*)``."""
    csv_path = Path(library) / CATALOGUE_FILE
    db_path, ready = _ensure_db_synced(csv_path, lock_fn=lock_fn)
    if ready and db_path.is_file():
        try:
            with contextlib.closing(_connect(db_path)) as conn:
                row = conn.execute("SELECT COUNT(*) FROM cards").fetchone()
                return int(row[0]) if row else 0
        except sqlite3.Error:
            pass
    return len(read_catalogue(csv_path, lock_fn=lock_fn)[1])


def get_card(
    library: Path,
    card_id: str,
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> dict[str, str] | None:
    """Fetch a single card row by ``card_id`` using the SQLite ``card_id`` index."""
    csv_path = Path(library) / CATALOGUE_FILE
    db_path, ready = _ensure_db_synced(csv_path, lock_fn=lock_fn)
    if ready and db_path.is_file():
        try:
            with contextlib.closing(_connect(db_path)) as conn:
                hit = conn.execute("SELECT data_json FROM cards WHERE card_id = ? LIMIT 1", (card_id,)).fetchone()
                return json.loads(hit[0]) if hit else None
        except sqlite3.Error:
            pass
    for row in read_catalogue(csv_path, lock_fn=lock_fn)[1]:
        if row.get("card_id") == card_id:
            return row
    return None


def upsert_card(
    library: Path,
    row: dict,
    *,
    columns: list[str] | None = None,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
    sync_csv: bool | None = None,
) -> dict[str, str]:
    """Update an existing card row in place (by ``card_id``) or append a new one atomically.

    A card that is there keeps the columns that ``row`` does not name. A column that the catalogue does
    not have yet is added to it, empty for the other cards.
    """
    csv_path = Path(library) / CATALOGUE_FILE
    db_path = db_path_for(csv_path)
    do_csv = _csv_sync_enabled(sync_csv)
    card_id = str(row.get("card_id") or "")

    ctx = lock_fn(Path(library)) if lock_fn is not None else contextlib.nullcontext()
    with ctx:
        _ensure_db_synced(csv_path)
        with contextlib.closing(_connect(db_path)) as conn:
            meta = _get_meta(conn)
            existing_cols: list[str] = json.loads(meta.get("columns_json") or "[]")
            new_cols = list(dict.fromkeys([
                *existing_cols,
                *(columns or []),
                *(col for col in row if col),
            ]))
            existing = conn.execute(
                "SELECT seq, data_json FROM cards WHERE card_id = ? LIMIT 1", (card_id,)).fetchone()
            named = {col: val for col, val in row.items() if col}
            norm = _normalize_row({**json.loads(existing[1]), **named} if existing is not None else named, new_cols)
            conn.execute("BEGIN IMMEDIATE")
            try:
                if new_cols != existing_cols:
                    # every row has every column: the rest of the app reads them without asking
                    others = conn.execute("SELECT seq, data_json FROM cards").fetchall()
                    conn.executemany(
                        "UPDATE cards SET data_json=? WHERE seq=?",
                        [(json.dumps(_normalize_row(json.loads(raw), new_cols), separators=(",", ":"),
                                     ensure_ascii=False), seq)
                         for seq, raw in others],
                    )
                if existing is not None:
                    seq = int(existing[0])
                    conn.execute(
                        """
                        UPDATE cards SET
                            card_id=?, batch=?, player=?, year=?, brand=?, card_number=?,
                            triage=?, kept_apart=?, ai_grade=?, data_json=?
                        WHERE seq=?
                        """,
                        (*_row_tuple(seq, norm)[1:], seq),
                    )
                else:
                    max_seq = conn.execute("SELECT COALESCE(MAX(seq), -1) FROM cards").fetchone()[0]
                    seq = int(max_seq) + 1
                    conn.execute(
                        """
                        INSERT INTO cards (
                            seq, card_id, batch, player, year, brand, card_number,
                            triage, kept_apart, ai_grade, data_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        _row_tuple(seq, norm),
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    ("columns_json", json.dumps(new_cols, ensure_ascii=False)),
                )
                _mark_changed(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

            if do_csv:
                all_rows = [json.loads(raw) for (raw,) in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
                sig = _write_csv_atomic(csv_path, new_cols, all_rows)
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    [("csv_mtime_ns", str(sig[0])), ("csv_size", str(sig[1]))],
                )
                conn.execute("COMMIT")
            return norm


def delete_card(
    library: Path,
    card_id: str,
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
    sync_csv: bool | None = None,
) -> bool:
    """Delete a card row by ``card_id``. Returns ``True`` if a row was removed."""
    csv_path = Path(library) / CATALOGUE_FILE
    db_path = db_path_for(csv_path)
    do_csv = _csv_sync_enabled(sync_csv)

    ctx = lock_fn(Path(library)) if lock_fn is not None else contextlib.nullcontext()
    with ctx:
        _ensure_db_synced(csv_path)
        if not db_path.is_file():
            return False
        with contextlib.closing(_connect(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute("DELETE FROM cards WHERE card_id = ?", (card_id,))
                deleted = cur.rowcount > 0
                if deleted:
                    _mark_changed(conn)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            if deleted and do_csv:
                meta = _get_meta(conn)
                cols = json.loads(meta.get("columns_json") or "[]")
                all_rows = [json.loads(raw) for (raw,) in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
                sig = _write_csv_atomic(csv_path, cols, all_rows)
                conn.execute("BEGIN IMMEDIATE")
                conn.executemany(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                    [("csv_mtime_ns", str(sig[0])), ("csv_size", str(sig[1]))],
                )
                conn.execute("COMMIT")
            return deleted


def backup_database(source: Path, destination: Path) -> None:
    """Safely back up a live WAL SQLite catalogue database using SQLite's online backup API."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix(".db.tmp")
    if tmp.exists():
        tmp.unlink()
    try:
        with contextlib.closing(sqlite3.connect(str(source), timeout=10.0)) as src_conn:
            with contextlib.closing(sqlite3.connect(str(tmp))) as dst_conn:
                src_conn.backup(dst_conn)
        os.replace(tmp, destination)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
