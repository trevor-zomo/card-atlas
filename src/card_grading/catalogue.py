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

- ``cards.csv`` is there and is not the file that the database last saw (another size or time, and other
  contents): it was edited from outside, and is read into the database. The cards that it replaces go to
  Activity with it, where the edit can be undone. They stay in the order that the library has them in, however
  the file is sorted. A file that cannot be a finished list of the cards (no cards, no ``card_id`` column, cut
  off in a card) is refused, and nothing changes.
- ``cards.csv`` is there and is the file that the database last saw: the database. With
  ``CARD_GRADING_NO_CSV_SYNC=1`` that file is older than the database, and is known to be: also after the
  library was moved, which changes the time of the file and not its contents.
- ``cards.csv`` is not there: the database. Removing ``cards.csv`` alone therefore does not empty a
  library; remove ``cards.db`` as well (:func:`catalogue_exists` says whether either is there).

When the database cannot be written, a library that mirrors ``cards.csv`` goes on from that file (a
damaged database is set aside as ``cards.db.damaged-<time>`` and made anew, but not one that is being
copied back from a backup just then). Where the database is the only copy, :class:`CatalogueError` is
raised instead of losing a change or showing an empty library.

A program that saves ``cards.csv`` does not know of the library's lock. Rows that were read before such a
save are not written over it: :class:`CatalogueChanged` is raised, and the change is made again on top of it.
"""

from __future__ import annotations

import contextlib
import csv
import datetime
import hashlib
import io
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from card_grading import backup_publication

log = logging.getLogger(__name__)

CATALOGUE_FILE = "cards.csv"
CATALOGUE_DB_FILE = "cards.db"
DB_TRANSIENT_SUFFIXES = ("-wal", "-shm", "-journal")
SCHEMA_VERSION = "1"
COPYING_SECONDS = 60   # a copy that nothing was written to for this long was cut off

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_publications (
    slot TEXT PRIMARY KEY,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_acks (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT UNIQUE NOT NULL,
    load_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_recoveries (
    load_id TEXT PRIMARY KEY,
    digest TEXT UNIQUE NOT NULL,
    revision TEXT NOT NULL,
    requested INTEGER NOT NULL,
    pairs INTEGER NOT NULL,
    pages TEXT NOT NULL,
    published TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS upload_intents (
    upload_id TEXT PRIMARY KEY,
    request_sha256 TEXT NOT NULL,
    rescan TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upload_receipts (
    upload_id TEXT PRIMARY KEY,
    batch TEXT NOT NULL,
    card_ids TEXT NOT NULL,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS upload_media (
    upload_id TEXT PRIMARY KEY,
    load_id TEXT NOT NULL,
    files TEXT NOT NULL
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
-- Keep the flat recovery map readable by older clients. Its optional
-- companion must expire in the same transaction even on an older client.
CREATE TRIGGER IF NOT EXISTS clear_image_recovery_modes
AFTER DELETE ON image_recovery BEGIN
    DELETE FROM meta WHERE key='image_recovery_readonly';
END;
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


class CatalogueChanged(CatalogueError):
    """Another program saved ``cards.csv`` after the rows that were to be written had been read."""


# The ``cards.csv`` files as this program itself last wrote or read them. The database notes the same, but it
# falls behind while it cannot be written: this program's own save is not to be taken for one from outside then
_own_csv: dict[str, tuple[int, int]] = {}
_reviews = threading.local()


def recover_backup(library: Path) -> None:
    """A staged CSV must never be imported as an external edit before the DB rename."""
    if backup_publication.pending(library):
        from card_grading.capture import catalogue_lock

        reader = getattr(_reviews, "reader", None)
        if reader is not None and reader.db.parent == library:
            reader.close()
        with catalogue_lock(library):
            pass  # only the outer lock holder may settle an interrupted backup


def catalogue_exists(library: Path) -> bool:
    """Whether a library has a catalogue: ``cards.csv``, or ``cards.db`` alone (see the module's notes)."""
    recover_backup(Path(library))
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
    recover_backup(db_path.parent)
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


def _being_copied(db_path: Path) -> bool:
    """Whether a database is on its way into the library, as one of a backup is that is copied back over it: its
    first page is there and says how long it is, its end is not there yet, and it was written to just now.
    """
    with open(db_path, "rb") as file:
        first, state = file.read(100), os.fstat(file.fileno())
        if not first.startswith(b"SQLite format 3") or time.time() - state.st_mtime >= COPYING_SECONDS:
            return False
        page = int.from_bytes(first[16:18], "big")
        page = 65536 if page == 1 else page
        end = max(int.from_bytes(first[28:32], "big"), 1) * page
        if state.st_size < end:   # (a damaged file may name any length, and Linux refuses to go to a place that far)
            return True
        # some programs give the file its length first, and fill it in after that
        file.seek(end - page)
        return not any(file.read(page))


def _set_aside(db_path: Path) -> None:
    """Move a damaged database, and what belongs to it, out of the way under a name with the time."""
    stamp = f"{datetime.datetime.now():%Y%m%d-%H%M%S}"
    for suffix in ("", *DB_TRANSIENT_SUFFIXES):
        part = db_path.with_name(db_path.name + suffix)
        if part.is_file():
            os.replace(part, db_path.with_name(f"{db_path.name}.damaged-{stamp}{suffix}"))


def _made_anew(db_path: Path, error: sqlite3.Error) -> bool:
    """Set a damaged database aside and make it anew from the mirrored ``cards.csv``, when that can be done.

    The cards are in that file as they are. Activity and the reviews were in the database alone: they stay in the
    file that was set aside, and Activity says so. ``False`` when the error has to be dealt with otherwise.
    """
    csv_path = db_path.with_name(CATALOGUE_FILE)
    if not (_is_damaged(error) and _csv_sync_enabled(None) and csv_path.is_file()):
        return False
    from card_grading import activity, capture  # those modules build on this one
    with capture.catalogue_lock(db_path.parent):
        try:
            with contextlib.closing(_connect(db_path)) as conn:
                whole = conn.execute("PRAGMA quick_check(1)").fetchall() == [("ok",)]
        except sqlite3.Error:
            whole = False
        if not whole and _being_copied(db_path):
            return False
        if not whole:   # (another request may have seen to it meanwhile)
            try:
                _read_csv_raw(csv_path)
            except CatalogueError as unreadable:
                raise CatalogueError(f"{db_path} is damaged ({error}), and {CATALOGUE_FILE} cannot take its place: "
                                     f"{unreadable}. Restore the library from a backup") from error
            _set_aside(db_path)
            rows = read_catalogue(csv_path)[1]
            log.error("%s was damaged (%s): it was set aside and made anew from %s", db_path, error, CATALOGUE_FILE)
            activity.notice(db_path.parent, "Rebuilt the damaged card database", [r["card_id"] for r in rows])
    return True


def _store_in_db(
    db_path: Path,
    columns: list[str],
    rows: list[dict],
    csv_sig: tuple[int, int] | None,
    *,
    csv_holds_them: bool,
    digest: str | None = None,
) -> None:
    """Replace the database's rows. ``csv_holds_them``: ``cards.csv`` was just written with the same rows.

    A damaged database is set aside and made anew. If the rows still cannot be stored and ``cards.csv``
    holds them, that is left at a warning: the database no longer matches the file, so the next read
    takes the file. Otherwise the database is the only copy, and the failure is raised.
    """
    try:
        with contextlib.closing(_connect(db_path)) as conn:
            _replace_db_contents(conn, columns, rows, csv_sig, digest=digest,
                                 review=(lambda db: db.execute("DELETE FROM meta WHERE key='unexported_loads'"))
                                 if csv_holds_them else None)
        return
    except (OSError, sqlite3.Error) as first:
        error: Exception = first
    if isinstance(error, sqlite3.Error) and _is_damaged(error) and not _being_copied(db_path):
        try:
            _set_aside(db_path)
            with contextlib.closing(_connect(db_path)) as conn:
                _replace_db_contents(conn, columns, rows, csv_sig, digest=digest)
            log.warning("%s was damaged (%s): it was set aside and made anew", db_path, error)
            return
        except (OSError, sqlite3.Error) as second:
            error = second
    if not csv_holds_them:
        raise CatalogueError(f"The catalogue database {db_path} could not be written: {error}") from error
    log.warning("%s could not be written (%s): the cards are in %s, and are read from there",
                db_path, error, CATALOGUE_FILE)


def _read_csv_raw(csv_path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """The cards of a ``cards.csv``, also as a spreadsheet saves it: with a mark before the first column's name,
    or with semicolons where the comma is the decimal sign. Raises CatalogueError for a file that is no such list.
    """
    if not csv_path.is_file():
        return [], []
    try:
        text = csv_path.read_bytes().decode("utf-8-sig")
        header = text.partition("\n")[0]
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=max(",;\t", key=header.count))
        reader.fieldnames = [(name or "").strip() for name in reader.fieldnames or []]
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as error:
        raise CatalogueError(f"{csv_path} is no CSV file in UTF-8 ({error})") from error
    columns = [column for column in reader.fieldnames or [] if column]
    if columns and "card_id" not in columns:
        raise CatalogueError(f"{csv_path} does not name the column card_id in its first line")
    if rows and None in rows[-1].values() and not text.endswith("\n"):
        raise CatalogueError(f"{csv_path} ends in the middle of a card: it is still being written, or was cut off")
    for row in rows:
        row.pop(None, None)
    return columns, [row for row in rows if any(row.values())]


def _mirror_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def _write_csv_atomic(csv_path: Path, columns: list[str], rows: list[dict],
                      expected: str | None = None) -> tuple[tuple[int, int], str]:
    """Write ``cards.csv``. Returns its signature and the hash of its contents."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(columns)
    # Database rows already have the mirror's column order. Preserve DictWriter's
    # exact missing/extra-field semantics for partial and externally edited rows.
    writer.writerows(row.values() if type(row) is dict and list(row) == columns else
                     (row.get(name, "") for name in columns) for row in rows)
    data = text.getvalue().encode()
    with tempfile.NamedTemporaryFile(dir=csv_path.parent, prefix=".cards-", suffix=".tmp", delete=False) as f:
        temporary = Path(f.name)
        try:
            if f.write(data) != len(data):
                raise CatalogueError("The spreadsheet could not be saved in full.")
            f.flush()
            os.fsync(f.fileno())
            f.close()
            if expected is not None and _mirror_hash(csv_path) != expected:
                raise CatalogueChanged("cards.csv changed during export. Keep both copies and check the library.")
            os.replace(temporary, csv_path)
        finally:
            temporary.unlink(missing_ok=True)
    sig = _csv_signature(csv_path)
    assert sig is not None
    _own_csv[os.path.abspath(csv_path)] = sig
    return sig, hashlib.sha256(data).hexdigest()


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


def _seen_sha256(meta: dict[str, str]) -> str:
    """The hash of the ``cards.csv`` that the database last saw. Nothing is known of it when that was an earlier
    version, which notes the time and size of the file alone and leaves the hash of one before it standing.
    """
    of, _, digest = meta.get("csv_sha256", "").rpartition(" ")
    return digest if of == f"{meta.get('csv_mtime_ns')} {meta.get('csv_size')}" else ""


def _note_csv(conn: sqlite3.Connection, csv_sig: tuple[int, int] | None, digest: str | None = None) -> None:
    """Note which ``cards.csv`` the database has seen: its time and size, and the hash of what it holds.

    Without a ``digest`` that stays what was noted, if the file is still the one that it was noted of.
    """
    mtime, size = ("", "") if csv_sig is None else (str(csv_sig[0]), str(csv_sig[1]))
    if digest is None:
        meta = _get_meta(conn)
        digest = _seen_sha256(meta) if (meta.get("csv_mtime_ns"), meta.get("csv_size")) == (mtime, size) else ""
    conn.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                     [("csv_mtime_ns", mtime), ("csv_size", size), ("csv_sha256", f"{mtime} {size} {digest}")])


def _mark_changed(conn: sqlite3.Connection) -> None:
    # This token must commit (or roll back) in the same transaction as the change.
    conn.execute("INSERT OR REPLACE INTO meta SELECT 'previous_revision', value FROM meta WHERE key='revision'")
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
    digest: str | None = None,
    receipt: tuple[str, str, list[str], str] | None = None,
    review: Callable[[sqlite3.Connection], None] | None = None,
    before_commit: Callable[[], None] | None = None,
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
        # Keep ordering, duplicate IDs, the CSV mirror and review callbacks under
        # one transaction. An edit need only dirty the affected rows and indexes.
        conn.execute("DELETE FROM cards WHERE seq < 0 OR seq >= ?", (len(norm_rows),))
        conn.executemany(
            """
            INSERT INTO cards (
                seq, card_id, batch, player, year, brand, card_number,
                triage, kept_apart, ai_grade, data_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(seq) DO UPDATE SET
                card_id=excluded.card_id, batch=excluded.batch, player=excluded.player,
                year=excluded.year, brand=excluded.brand, card_number=excluded.card_number,
                triage=excluded.triage, kept_apart=excluded.kept_apart,
                ai_grade=excluded.ai_grade, data_json=excluded.data_json
            WHERE (cards.card_id, cards.batch, cards.player, cards.year, cards.brand, cards.card_number,
                   cards.triage, cards.kept_apart, cards.ai_grade, cards.data_json)
               IS NOT (excluded.card_id, excluded.batch, excluded.player, excluded.year, excluded.brand,
                       excluded.card_number, excluded.triage, excluded.kept_apart,
                       excluded.ai_grade, excluded.data_json)
            """,
            (_row_tuple(i, row) for i, row in enumerate(norm_rows)),
        )
        conn.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                         [("schema_version", SCHEMA_VERSION),
                          ("columns_json", json.dumps(columns, ensure_ascii=False))])
        _note_csv(conn, csv_sig, digest)
        _mark_changed(conn)
        if before_commit is not None:
            before_commit()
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


@lru_cache(maxsize=2048)
def _flat_card(raw: str) -> dict[str, str] | None:
    row = json.loads(raw)
    if type(row) is dict and all(type(value) is str for value in row.values()):
        return row
    return None


def decode_card(raw: str) -> dict[str, str]:
    """Reuse parsing by exact SQLite value only. Every read still observes the current transaction."""
    if isinstance(raw, str) and len(raw) <= 4096 and (card := _flat_card(raw)) is not None:
        return card.copy()
    # Never retain large fields or share a nested value from a nonstandard catalogue.
    return json.loads(raw)


def _read_db_rows(conn: sqlite3.Connection, meta: dict[str, str]) -> tuple[list[str], list[dict[str, str]]]:
    columns = json.loads(meta.get("columns_json") or "[]")
    rows = [decode_card(raw) for (raw,) in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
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


def _import_csv(csv_path: Path, columns: list[str], rows: list[dict], sig: tuple[int, int], digest: str) -> None:
    """Put the rows of an edited ``cards.csv`` in the place of the cards, which go to Activity in the same transaction.

    There the edit shows what it changed, card by card, and can be undone like any other.
    """
    with contextlib.closing(_connect(db_path_for(csv_path))) as conn:
        held = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        if not held:
            _replace_db_contents(conn, columns, rows, sig, digest=digest)
            return
        if not rows:
            raise CatalogueError(f"{csv_path} has no cards, and the library has {held}")
        # The spreadsheet may have been edited between a load's SQLite commit and
        # the next successful export. The old sheet could never show those new cards.
        meta = _get_meta(conn)
        unexported = set(json.loads(meta.get("unexported_loads", "[]")))
        if unexported:
            saved_columns, saved_rows = _read_db_rows(conn, meta)
            by_id = {row.get("card_id"): row for row in rows}
            for saved in saved_rows:
                if saved.get("load_id") not in unexported:
                    continue
                other = by_id.get(saved["card_id"])
                if other is None:
                    rows.append(saved)
                elif _normalize_row(other, saved_columns) != saved:
                    raise CatalogueChanged("A new card conflicts with an edit in cards.csv. "
                                           "Keep both versions and check the library.")
            columns = list(dict.fromkeys([*columns, *saved_columns]))
        place = dict(conn.execute("SELECT card_id, seq FROM cards"))
        known = [place[row["card_id"]] for row in rows if row.get("card_id") in place]
        if known != sorted(known):   # sorted in a spreadsheet. (If not, a card that comes back stands in its place)
            rows.sort(key=lambda row: place.get(row.get("card_id"), float("inf")))   # new cards go last
        from card_grading import activity  # that module builds on this one
        activity.commit(csv_path.parent, f"Edited {CATALOGUE_FILE} outside the app", (columns, rows),
                        store=lambda library, save, update: _replace_db_contents(
                            conn, columns, rows, sig, digest=digest, review=save))


def _require_seen(conn: sqlite3.Connection, csv_path: Path) -> None:
    """Refuse to write over a ``cards.csv`` that another program saved after the rows had been read."""
    sig, meta = _csv_signature(csv_path), _get_meta(conn)
    if ("columns_json" in meta and not _db_matches_csv(meta, sig)
            and sig != _own_csv.get(os.path.abspath(csv_path))
            and hashlib.sha256(csv_path.read_bytes()).hexdigest() != _seen_sha256(meta)):
        raise CatalogueChanged(f"{csv_path.name} was changed by another program in the meantime. "
                               "This change was not saved: try again")


def _ensure_db_synced(
    csv_path: Path,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> tuple[Path, bool]:
    """Import a new or externally edited CSV only after checking the current DB under the lock."""
    def up_to_date() -> bool:
        return meta is not None and _db_matches_csv(meta, sig) and (sig is None or bool(_seen_sha256(meta)))

    recover_backup(csv_path.parent)
    db = db_path_for(csv_path)
    sig = _csv_signature(csv_path)
    meta = _checked_meta(db)
    if up_to_date():
        return db, True
    if sig is None and not db.is_file():
        return db, False
    with lock_fn(csv_path.parent) if lock_fn else contextlib.nullcontext():
        sig = _csv_signature(csv_path)
        meta = _checked_meta(db)
        if up_to_date():
            return db, True
        if sig is None:
            if db.is_file():
                raise CatalogueError(f"The catalogue database {db} could not be read")
            return db, False
        digest = hashlib.sha256(csv_path.read_bytes()).hexdigest()
        known = meta is not None and "columns_json" in meta
        if known and (_db_matches_csv(meta, sig) or _seen_sha256(meta) == digest):
            # no edit: the file that an earlier version saw last, which noted no hash of it, or the one that was
            # seen last with another time (the library was moved or copied)
            with contextlib.suppress(sqlite3.Error), contextlib.closing(_connect(db)) as conn:
                if _csv_signature(csv_path) == sig:
                    _note_csv(conn, sig, digest)
            return db, True
        try:
            columns, rows = _read_csv_raw(csv_path)
            if _csv_signature(csv_path) != sig:
                raise CatalogueChanged(f"{csv_path.name} is being changed by another program: try again")
            _import_csv(csv_path, columns, rows, sig, digest)
        except CatalogueChanged:
            raise
        except CatalogueError as error:
            if not known:
                raise
            raise CatalogueError(f"{error}. Nothing was changed: put the file right, or delete it to go on with the "
                                 f"cards of {CATALOGUE_DB_FILE}") from error
        except (OSError, sqlite3.Error) as error:
            with contextlib.suppress(OSError):
                if isinstance(error, sqlite3.Error) and _made_anew(db, error):
                    return db, True
            # A proven external edit or the first migration may be on a read-only disk.
            _own_csv[os.path.abspath(csv_path)] = sig
            return db, False
        return db, True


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
        if _made_anew(db, error):
            return _read_csv_raw(path)
        raise CatalogueError(f"The catalogue database {db} could not be read: {error}") from error


def upload_intent(library: Path, upload_id: str) -> tuple[str, dict | None] | None:
    """The accepted request survives cancellation. Only an upload_receipt proves a commit."""
    rows = review_data(library, "SELECT request_sha256, rescan FROM upload_intents WHERE upload_id=?", (upload_id,))
    return (rows[0][0], json.loads(rows[0][1])) if rows else None


def reserve_upload(library: Path, upload_id: str, request_sha256: str, rescan: dict | None) -> None:
    """Caller holds the library lock. Bind this ID before starting a worker, even on the first upload."""
    if not catalogue_exists(library):
        write_catalogue(library / CATALOGUE_FILE, [], [], sync_csv=False)
    commit_review(library, lambda db: db.execute("INSERT INTO upload_intents VALUES (?, ?, ?)",
                                                (upload_id, request_sha256, json.dumps(rescan))))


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


def begin_import(library: Path, record: dict) -> None:
    """Reserve the sole media publication slot before exposing a single image. Caller holds the lock."""
    if not catalogue_exists(library):
        write_catalogue(library / CATALOGUE_FILE, [], [], sync_csv=False)

    def reserve(db):
        path = library / CATALOGUE_FILE
        _require_seen(db, path)
        previous = _mirror_hash(path)
        if previous and previous != _seen_sha256(_get_meta(db)):
            raise CatalogueChanged("cards.csv changed before import. Check the spreadsheet and try again.")
        value = record | {"mirror": _csv_sync_enabled(None), "previous": previous}
        db.execute("INSERT INTO import_publications VALUES ('pending', ?)", (json.dumps(value),))

    commit_review(library, reserve)


def staged_import(library: Path, stamps: dict, sizes: dict) -> None:
    """Bind every destination to the particular file we staged before exposing any of them."""
    def save(db):
        raw, = db.execute("SELECT record FROM import_publications WHERE slot='pending'").fetchone()
        record = json.loads(raw) | {"stamps": stamps, "copy_sizes": sizes}
        db.execute("UPDATE import_publications SET record=? WHERE slot='pending'", (json.dumps(record),))
    commit_review(library, save)


def mark_import(db: sqlite3.Connection, path: Path, upload_id: str = "", *, rows: list[dict] | None = None) -> None:
    """The load, Activity, images and optional upload receipt become visible together."""
    from card_grading import activity, import_publication

    pending = db.execute("SELECT record FROM import_publications WHERE slot='pending'").fetchone()
    if not pending:
        raise CatalogueError("The pending import changed. Check the library before retrying.")
    record = json.loads(pending[0])
    if _mirror_hash(path) != record["previous"]:
        raise CatalogueChanged("cards.csv changed during import. Check the spreadsheet and try again.")
    if upload_id or record.get("scope"):
        import_publication.finalize_bindings(record, rows or [])
    if record.get("activity"):
        activity.record_added(db, record["added"])
    if upload_id:
        db.execute("INSERT INTO upload_media VALUES (?, ?, ?)",
                   (upload_id, record["load_id"], json.dumps({k: record[k] for k in ("files", "cards")})))
    unexported = json.loads(_get_meta(db).get("unexported_loads", "[]"))
    db.execute("INSERT OR REPLACE INTO meta VALUES ('unexported_loads', ?)",
               (json.dumps([*unexported, record["load_id"]]),))
    db.execute("UPDATE import_publications SET slot='committed', record=? WHERE slot='pending'",
               (json.dumps(record),))


def recover_mirror(library: Path, record: dict) -> None:
    """Only regenerate the old mirror we observed. Spreadsheet edits keep the usual Activity history."""
    if not record.get("mirror") or not _csv_sync_enabled(None):
        return
    path = library / CATALOGUE_FILE
    digest = _mirror_hash(path)
    if not digest or digest == record.get("previous"):
        export_csv(library, expected=digest)
        return
    refresh_mirror(library)


def refresh_mirror(library: Path) -> None:
    """Detect an external edit even when the editor restored both length and mtime."""
    recover_backup(library)
    path = library / CATALOGUE_FILE
    sig = _csv_signature(path)
    if sig is None:
        return
    digest = _mirror_hash(path)
    meta = _checked_meta(db_path_for(path)) or {}
    if sig and _db_matches_csv(meta, sig) and digest != _seen_sha256(meta):
        columns, rows = _read_csv_raw(path)
        if _csv_signature(path) != sig or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise CatalogueChanged("cards.csv changed during recovery. Try again.")
        _import_csv(path, columns, rows, sig, digest)
    else:
        read_catalogue(path)


def commit_upload(path: Path, columns: list[str], rows: list[dict], upload_id: str, added: list[dict],
                  *, publishing: bool = False, review: Callable[[sqlite3.Connection], None] | None = None) -> None:
    """Publish the mirror after receipt, optional review changes and new rows commit together."""
    def publish(db):
        if publishing:
            mark_import(db, path, upload_id, rows=added)
        if review:
            review(db)

    columns = list(dict.fromkeys([*columns, *(k for row in rows for k in row if k)]))
    receipt = (upload_id, added[0]["batch"], [row["card_id"] for row in added], added[0]["scanned_at"])
    with contextlib.closing(_connect(db_path_for(path))) as conn:
        _require_seen(conn, path)
        previous = _seen_sha256(_get_meta(conn)) if publishing else None
        _replace_db_contents(conn, columns, rows, _csv_signature(path), receipt=receipt,
                             review=publish if publishing or review else None)
    if _csv_sync_enabled(None):
        export_csv(path.parent, previous)


def commit_review(library: Path, review: Callable[[sqlite3.Connection], None],
                  catalogue: tuple[list[str], list[dict]] | None = None, *, publishing: bool = False,
                  before_commit: Callable[[], None] | None = None) -> None:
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
                if before_commit is not None:
                    before_commit()
            return
        columns, rows = catalogue
        columns = list(dict.fromkeys([*columns, *(key for row in rows for key in row if key)]))
        _require_seen(conn, path)
        _replace_db_contents(conn, columns, rows, _csv_signature(path), review=review, before_commit=before_commit)
        previous = _seen_sha256(_get_meta(conn)) if publishing else None
    if _csv_sync_enabled(None):
        export_csv(library, previous)


class _ReviewReader:
    """One connection for a sequence of autocommit reads on the current request thread."""

    def __init__(self, db: Path):
        self.db = db
        self.wal = db.with_name(db.name + "-wal")
        self.connection: sqlite3.Connection | None = None
        self.stamp = None

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def fetch(self, query: str, args: tuple) -> list[tuple]:
        # A restore can replace the file while the old handle is still readable.
        # Also release the reader when another connection has written a WAL.
        # Keeping the last reader open could otherwise retain the old journal
        # across a restore. Busy libraries take the ordinary per-read path.
        st = self.db.stat()
        stamp = st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        try:
            busy = self.wal.stat().st_size > 0
        except FileNotFoundError:
            busy = False
        except OSError:
            busy = True
        if busy:
            self.close()
            with contextlib.closing(_connect(self.db)) as conn:
                return conn.execute(query, args).fetchall()
        if self.connection is None or self.stamp != stamp:
            self.close()
            self.connection = _connect(self.db)
            self.stamp = stamp
        try:
            return self.connection.execute(query, args).fetchall()
        except sqlite3.Error:
            self.close()  # recovery may need to set this database aside
            raise


@contextlib.contextmanager
def review_reads(library: Path):
    """Share only the connection, never results or a transaction, during view assembly."""
    previous = getattr(_reviews, "reader", None)
    reader = _reviews.reader = _ReviewReader(library / CATALOGUE_DB_FILE)
    try:
        yield
    finally:
        _reviews.reader = previous
        reader.close()


def review_data(library: Path, query: str, args: tuple = ()) -> list[tuple]:
    """Read a snapshot of the review tables, including libraries created before review history."""
    db = library / CATALOGUE_DB_FILE
    reader = getattr(_reviews, "reader", None)
    if reader is not None and reader.db != db:
        reader = None
    recover_backup(library)
    if not db.is_file():
        if reader is not None:
            reader.close()
        return []

    def fetch() -> list[tuple]:
        if reader is not None:
            return reader.fetch(query, args)
        with contextlib.closing(_connect(db)) as conn:
            return conn.execute(query, args).fetchall()

    try:
        return fetch()
    except sqlite3.Error as error:
        if not _made_anew(db, error):
            # Recovery can read the review journal before read_catalogue.
            # Name a damaged sole copy on this path as well. Readers with
            # a CSV mirror still distinguish a database being copied in.
            if _is_damaged(error) and not (library / CATALOGUE_FILE).is_file():
                raise CatalogueError(f"The catalogue database {db} could not be read: {error}") from error
            raise
        return fetch()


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
    recover_backup(path.parent)
    merged_columns = list(dict.fromkeys([*columns, *(column for row in rows for column in row if column)]))
    do_csv = _csv_sync_enabled(sync_csv)
    db_path = db_path_for(path)

    ctx = lock_fn(path.parent) if lock_fn is not None else contextlib.nullcontext()
    with ctx:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Without a CSV of its own to write, the database notes the ``cards.csv`` that lies there (if any):
        # that file is then known to be older than the database, and only a change to it is taken for an
        # edit from outside. Noting nothing would have the next read take the old file for such an edit
        if db_path.is_file():
            with contextlib.suppress(sqlite3.Error), contextlib.closing(_connect(db_path)) as conn:
                _require_seen(conn, path)
        csv_sig, digest = (_write_csv_atomic(path, merged_columns, rows) if do_csv
                           else (_csv_signature(path), None))
        _store_in_db(db_path, merged_columns, rows, csv_sig, csv_holds_them=do_csv, digest=digest)


def export_csv(
    library: Path,
    expected: str | None = None,
    *,
    lock_fn: Callable[[Path], contextlib.AbstractContextManager] | None = None,
) -> Path:
    """Export the current SQLite catalogue to ``<library>/cards.csv`` and record its signature."""
    csv_path = Path(library) / CATALOGUE_FILE
    db_path = db_path_for(csv_path)
    ctx = lock_fn(Path(library)) if lock_fn is not None else contextlib.nullcontext()
    with ctx:
        if expected is not None and _mirror_hash(csv_path) != expected:
            raise CatalogueChanged("cards.csv changed after the cards were saved. Check both versions.")
        columns, rows = read_catalogue(csv_path)
        written = _write_csv_atomic(csv_path, columns, rows, expected)
        if db_path.is_file():
            with contextlib.closing(_connect(db_path)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                _note_csv(conn, *written)
                conn.execute("DELETE FROM meta WHERE key='unexported_loads'")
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
                return decode_card(hit[0]) if hit else None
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
                        [(json.dumps(_normalize_row(decode_card(raw), new_cols), separators=(",", ":"),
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
                all_rows = [decode_card(raw) for (raw,) in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
                written = _write_csv_atomic(csv_path, new_cols, all_rows)
                conn.execute("BEGIN IMMEDIATE")
                _note_csv(conn, *written)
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
                all_rows = [decode_card(raw) for (raw,) in conn.execute("SELECT data_json FROM cards ORDER BY seq")]
                written = _write_csv_atomic(csv_path, cols, all_rows)
                conn.execute("BEGIN IMMEDIATE")
                _note_csv(conn, *written)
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
