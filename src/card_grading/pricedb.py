"""Local SQLite price and checklist database, plus SportsCardsPro / PriceCharting CSV & API importers.

A library stores its indexed price guide and set checklists in ``<library>/prices.db``.
Any edits to ``price_guide.csv`` or ``checklist.csv`` are automatically synced into SQLite
per set (tracked by content hash), while bulk SportsCardsPro / PriceCharting CSV imports
and live API lookups write directly into SQLite so libraries with hundreds of thousands of
reference cards stay instant.

SportsCardsPro / PriceCharting column mapping for sports cards (used by both CSV downloads
and the REST API, where CSV values are in dollars and API values are in integer cents):

- ``loose-price`` (or ``ungraded-price``)   -> ``price_ungraded``
- ``grade-6-price`` (or ``psa-6-price``)    -> ``price_psa6`` (Grade 6)
- ``cib-price`` (or ``grade-7-price``)      -> ``price_psa7`` (Grade 7)
- ``new-price`` (or ``grade-8-price``)      -> ``price_psa8`` (Grade 8 / 8.5)
- ``graded-price`` (or ``grade-9-price``)   -> ``price_psa9`` (Grade 9)
- ``manual-only-price`` (or ``psa-10-price``) -> ``price_psa10`` (PSA 10)
"""

from __future__ import annotations

import collections
import contextlib
import csv
import datetime
import hashlib
import http.client
import io
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from card_grading.capture import CATALOGUE_FILE, catalogue_exists, catalogue_lock, read_catalogue
from card_grading.identify import _nearly_equal, _surname, _words

DB_FILE = "prices.db"
DB_TRANSIENT_SUFFIXES = ("-wal", "-shm", "-journal")
GUIDE_FILE = "price_guide.csv"
CHECKLIST_FILE = "checklist.csv"

PRICE_FIELDS = ("price_ungraded", "price_psa6", "price_psa7", "price_psa8", "price_psa9", "price_psa10")
PRICE_COLUMNS = [*PRICE_FIELDS, "price_dearest", "price_product", "price_note", "priced_at"]
GUIDE_COLUMNS = ["year", "brand", "card_number", "player", *PRICE_FIELDS, "source", "as_of"]
GUIDE_KEY_COLUMNS = ["year", "brand", "card_number"]
CHECKLIST_COLUMNS = ["year", "brand", "card_number", "player", "source", "as_of"]
BY_HAND = "entered by hand"

NAMES_SEPARATOR = " | "
ROOKIE_REMARK = "RC"
MAX_PSA10_FACTOR = 25
# A grade 9 price is not applied to a card when it is more than this many times what is usual in its
# set, as a multiple of the ungraded price (see ``grade9_multiple`` and ``prices.guide_prices``): one sale
# of a common card at a freak price would otherwise make every copy of it look worth grading.
# How many times ungraded a 9 sells for differs by set, so the measure is the set's own middle: in the
# owner's guide (10,417 lines with both prices) it is 22 times over all, from 12 (1981 Fleer) to 34
# (1975 Topps Mini), and 191 for 1971 Topps, whose black borders make a 9 truly scarce.
# At 10 times the set's middle, 108 of those lines are left out (1.0%; between none and 1.8% of a set).
# In 1975 Topps Mini that is 8 of 657: Cesar Cedeno #590 ($2.38 ungraded, $1,495 in grade 9: 628 times)
# and seven more commons from 355 to 645 times, while Hank Aaron #660 (181 times) and Nolan Ryan #500
# (116 times) keep their prices. 98 of the 108 have no PSA 8 price at all. The other ten are star cards
# whose grade 9 price may well be true (1975 Topps #500 Nolan Ryan at 479 times, 1971 Topps Munson and
# Rose): they lose their grade 9 price too, and keep the PSA 8 price that such a card is judged by.
# At 5 times, 381 lines would go (3.7%), and with them prices such as Aaron's; at 20 times, 36.
MAX_GRADE9_FACTOR = 10
# ... in a set of which the guide has at least this many lines with both prices: the middle of fewer says
# little (the smallest set of the owner's guide has 201)
GRADE9_MIN_LINES = 30

# A card title with number and optional bracketed remarks (variation, [RC]):
#   Reggie Jackson #650
#   Graig Nettles [Craig on Back] #87
#   Fernando Valenzuela #140 [RC]
#   1978 Rookie Pitchers #703 /8 [RC]
LIST_LINE = re.compile(
    r"(?P<name>[^\[]+?)\s*(?P<before>(?:\[[^\]]*\]\s*)*)#(?P<number>[A-Za-z]{0,3}-?\d+[A-Za-z]?)"
    r"(?:\s*/\d+)?\s*(?P<after>(?:\[[^\]]*\]\s*)*)$"
)

# PriceCharting / SportsCardsPro REST API
API_URL = "https://www.pricecharting.com/api/product"
TOKEN_VARIABLE = "PRICECHARTING_TOKEN"
REQUEST_TIMEOUT_SECONDS = 30
CSV_DOWNLOAD_TIMEOUT_SECONDS = 90
SECONDS_BETWEEN_CALLS = 1.1
API_SAVE_EVERY = 10

# Column aliases accepted in SportsCardsPro / PriceCharting CSV downloads and JSON API responses
CSV_PRICE_ALIASES: dict[str, tuple[str, ...]] = {
    "price_ungraded": ("loose-price", "ungraded-price", "ungraded", "price_ungraded"),
    "price_psa6": ("grade-6-price", "psa-6-price", "grade 6", "psa 6", "price_psa6"),
    "price_psa7": ("cib-price", "grade-7-price", "psa-7-price", "grade 7", "psa 7", "price_psa7"),
    "price_psa8": ("new-price", "grade-8-price", "psa-8-price", "grade 8", "psa 8", "price_psa8"),
    "price_psa9": ("graded-price", "grade-9-price", "psa-9-price", "grade 9", "psa 9", "price_psa9"),
    "price_psa10": ("manual-only-price", "psa-10-price", "grade-10-price", "psa 10", "price_psa10"),
}

# Non-baseball categories to skip when importing a full multi-category PriceCharting CSV dump
_OTHER_CATEGORIES = (
    "basketball", "football", "hockey", "soccer", "racing", "golf", "wrestling", "ufc", "mma",
    "pokemon", "magic", "yugioh", "yu-gi-oh", "lorcana", "one piece", "digimon", "flesh and blood",
    "comic", "funko", "video game", "nintendo", "playstation", "xbox", "sega", "atari", "gameboy",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS csv_sets (
    kind TEXT NOT NULL,
    year TEXT NOT NULL,
    brand_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    PRIMARY KEY (kind, year, brand_key)
);

CREATE TABLE IF NOT EXISTS checklist (
    year TEXT NOT NULL,
    brand_key TEXT NOT NULL,
    number_key TEXT NOT NULL,
    brand TEXT NOT NULL,
    card_number TEXT NOT NULL,
    player TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    as_of TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'csv',
    PRIMARY KEY (year, brand_key, number_key)
);
CREATE INDEX IF NOT EXISTS idx_checklist_set ON checklist (year, brand_key);
CREATE INDEX IF NOT EXISTS idx_checklist_number ON checklist (number_key);

CREATE TABLE IF NOT EXISTS guide (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    year TEXT NOT NULL,
    brand_key TEXT NOT NULL,
    number_key TEXT NOT NULL,
    brand TEXT NOT NULL,
    card_number TEXT NOT NULL,
    player TEXT NOT NULL,
    price_ungraded TEXT NOT NULL DEFAULT '',
    price_psa6 TEXT NOT NULL DEFAULT '',
    price_psa7 TEXT NOT NULL DEFAULT '',
    price_psa8 TEXT NOT NULL DEFAULT '',
    price_psa9 TEXT NOT NULL DEFAULT '',
    price_psa10 TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    as_of TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'csv'
);
CREATE INDEX IF NOT EXISTS idx_guide_card ON guide (year, brand_key, number_key);
CREATE INDEX IF NOT EXISTS idx_guide_set ON guide (year, brand_key);
"""


class PriceDbError(Exception):
    """The price database could not be read, synced, or updated."""


def card_key(row: dict) -> tuple[str, str, str]:
    """Normalized ``(year, brand_key, number_key)`` lookup key for a card."""
    return (
        (row.get("year") or "").strip(),
        "".join(re.findall(r"[a-z0-9]+", (row.get("brand") or "").lower())),
        (row.get("card_number") or "").strip().lstrip("#").lower(),
    )


def parse_amount(text: str, allow_zero: bool = True) -> str:
    """Format a dollar amount as ``12.50``, or empty when blank/invalid."""
    text = text.strip().lstrip("$").strip()
    if re.fullmatch(r"(\d+|\d{1,3}(\.\d{3})+),\d{1,2}", text):   # decimal comma: 12,50 and 1.234,50
        text = text.replace(".", "").replace(",", ".")
    try:
        amount = float(text.replace(",", ""))
    except ValueError:
        return ""
    if not (0 <= amount < 1e9):
        return ""
    if not allow_zero and amount == 0:
        return ""
    return f"{amount:.2f}"


def grade9_multiple(entries: list[dict]) -> float | None:
    """What a card of a set usually sells for in grade 9, as a multiple of its ungraded price.

    It is the middle (median) of that multiple over the lines of the set that have both prices;
    ``None`` when fewer than ``GRADE9_MIN_LINES`` of them do.
    """
    multiples = []
    for entry in entries:
        ungraded, grade9 = (float(parse_amount(entry.get(column) or "") or 0)
                            for column in ("price_ungraded", "price_psa9"))
        if ungraded > 0 and grade9 > 0:
            multiples.append(grade9 / ungraded)
    if len(multiples) < GRADE9_MIN_LINES:
        return None
    multiples.sort()
    middle = len(multiples) // 2
    return multiples[middle] if len(multiples) % 2 else (multiples[middle - 1] + multiples[middle]) / 2


def parse_product_name(title: str) -> dict | None:
    """Extract card number, player name, variation, and rookie flag from a SportsCardsPro title."""
    match = LIST_LINE.match(title.strip())
    if not match:
        return None
    remarks = [
        " ".join(remark.upper().split())
        for remark in re.findall(r"\[([^\]]*)\]", match["before"] + match["after"])
    ]
    return {
        "card_number": match["number"].upper(),
        "name": " ".join(match["name"].upper().split()),
        "variation": ", ".join(remark for remark in remarks if remark and remark != ROOKIE_REMARK),
        "rookie": ROOKIE_REMARK in remarks,
    }


def parse_console_name(console_name: str, genre: str = "", sport: str = "baseball") -> tuple[str, str] | None:
    """Parse a PriceCharting/SportsCardsPro ``console-name`` into ``(year, BRAND)``, or None to skip.

    Examples:
        ``"Baseball Cards 1981 Fleer"`` -> ``("1981", "FLEER")``
        ``"Baseball Cards 1975 Topps Mini"`` -> ``("1975", "TOPPS MINI")``
        ``"1989 Upper Deck Baseball"`` -> ``("1989", "UPPER DECK")``
        ``"1981 Fleer"`` -> ``("1981", "FLEER")``
    """
    raw = " ".join(console_name.split())
    if not raw:
        return None
    lower = raw.lower()
    genre_lower = genre.strip().lower()
    sport_lower = (sport or "").strip().lower()

    if sport_lower and sport_lower != "all":
        if genre_lower:
            if sport_lower not in genre_lower and not (
                "sports" in genre_lower and sport_lower in lower
            ):
                return None
        for other in _OTHER_CATEGORIES:
            if other != sport_lower and (lower.startswith(other) or f" {other} " in f" {lower} "):
                return None

    # Strip leading/trailing sport label ("Baseball Cards 1981 Fleer", "1981 Fleer Baseball")
    cleaned = re.sub(r"^(?:baseball|sports)\s+cards?\s+", "", raw, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+(?:baseball|sports)(?:\s+cards?)?$", "", cleaned, flags=re.IGNORECASE).strip()

    year_match = re.search(r"\b((?:18|19|20)\d\d)\b", cleaned)
    if not year_match:
        return None
    year = year_match.group(1)
    # Remove the matched year (and any trailing "-YY" range like "1981-82" only if not a standalone year)
    before = cleaned[:year_match.start()].strip(" -/")
    after = cleaned[year_match.end():].strip(" -/")
    brand = " ".join(part for part in (before, after) if part).upper()
    if not brand:
        return None
    return year, brand


def _file_sig(path: Path) -> str:
    if not path.is_file():
        return ""
    st = path.stat()
    return f"{st.st_mtime_ns}:{st.st_size}"


def _set_hash(rows: list[dict], columns: list[str]) -> str:
    hasher = hashlib.sha256()
    for row in rows:
        hasher.update("\x1f".join((row.get(col) or "").strip() for col in columns).encode("utf-8"))
        hasher.update(b"\x1e")
    return hasher.hexdigest()


def _init_db(conn: sqlite3.Connection) -> None:
    """Create schema tables and idempotently migrate legacy ``guide`` tables."""
    conn.executescript(_SCHEMA)
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(guide)")}
    missing = [col for col in ("price_psa6", "price_psa7") if col not in existing]
    if missing:
        with conn:
            for col in missing:
                try:
                    conn.execute(f"ALTER TABLE guide ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
                except sqlite3.OperationalError as error:
                    if "duplicate column name" not in str(error).lower():
                        raise


def ensure_db(library: Path) -> Path:
    """Ensure ``<library>/prices.db`` exists and has the latest schema."""
    with contextlib.closing(_connect(library)):
        pass
    return library / DB_FILE


def _connect(library: Path, check_same_thread: bool = True) -> sqlite3.Connection:
    library.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(library / DB_FILE), timeout=30.0, check_same_thread=check_same_thread)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        _init_db(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _day(as_of: str) -> list[int]:
    """The date of a line, to compare it by: also as a spreadsheet saves 2026-07-05, which is 7/5/2026 or 7/5/26."""
    numbers = [int(number) for number in re.findall(r"\d{1,4}", as_of)[:3]]
    if len(numbers) == 3 and numbers[0] <= 31:
        month, day, year = numbers
        return [year + 2000 if year < 100 else year, *((day, month) if month > 12 else (month, day))]
    return numbers


def _printing(line: dict) -> tuple[str, set[str]]:
    """The surname that a line has, and its remarks on the printing: "NETTLES" and "CRAIG ON BACK"."""
    name = re.sub(r"#\S+", "", line["player"].upper())   # what was fetched is called "DON MATTINGLY #8 [RC]"
    remarks = {" ".join(remark.split()) for remark in re.findall(r"[(\[]([^)\]]*)[)\]]", name)}
    return _surname(re.sub(r"[(\[][^)\]]*[)\]]", " ", name)), remarks - {"ROOKIE CARD", ROOKIE_REMARK}


def _same_printing(line: dict, other: dict, *, alone: bool) -> bool:
    """Whether two lines of one card number are of the same player and the same printing.

    When each is the only line that its list has for the number (``alone``), a remark tells no printings apart: one
    list says "IN ACTION", or who is on the card, and the other does not.
    """
    (player, remarks), (other_player, other_remarks) = _printing(line), _printing(other)
    return ((alone or remarks == other_remarks)
            and (not player or not other_player or _nearly_equal(player, other_player)))


def keep_lower_prices(entry: dict, previous: dict) -> None:
    """Fill the grades 6 to 8 that a line has no price for from another line of the same printing."""
    if previous["price_psa8"] and not entry["price_psa8"]:
        source = previous["source"].rpartition("PSA 8: ")[2]
        if source not in entry["source"]:
            entry["source"] = f"{entry['source']}; PSA 8: {source}".strip("; ")
    for column in ("price_psa6", "price_psa7", "price_psa8"):
        entry[column] = entry[column] or previous[column]


def _newest_lines(lines: list[dict]) -> list[dict]:
    """Lines of the guide, without those that a newer list has as well.

    ``price_guide.csv`` and what was imported or fetched may both name a card. The two are no variations of it: the
    line with the later ``as_of`` counts, and that of ``price_guide.csv`` when both are of one day. What the other one
    knows of the lower grades is added, as an import does. Both stay in the database: an import cannot be read again,
    and it counts once more when its card is taken out of the file.
    """
    if len({line["origin"] for line in lines}) < 2:
        return lines
    numbers: dict[tuple, list[dict]] = {}
    for line in lines:
        numbers.setdefault((line["year"], line["brand_key"], line["number_key"]), []).append(line)
    older = set()
    for listed in numbers.values():
        of = collections.Counter(line["origin"] for line in listed)
        if len(of) < 2:
            continue
        listed = sorted(listed, reverse=True,
                        key=lambda line: (_day(line["as_of"]), line["origin"] == "csv", line["origin"] == "api"))
        for index, line in enumerate(listed):
            newer = next((other for other in listed[:index]
                          if other["origin"] != line["origin"] and other["id"] not in older and _same_printing(
                              line, other, alone=of[line["origin"]] == of[other["origin"]] == 1)), None)
            if newer is None:
                continue
            older.add(line["id"])
            keep_lower_prices(newer, line)
    return [line for line in lines if line["id"] not in older]


@contextlib.contextmanager
def _price_transaction(conn: sqlite3.Connection):
    """Version the guide and checklist in the same transaction as their edits."""
    with conn:
        before = conn.total_changes
        yield
        if conn.total_changes != before:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('revision', lower(hex(randomblob(16))))")


def revision(library: Path) -> tuple:
    """Read the last committed change without building a database or syncing any CSVs."""
    path = library / DB_FILE
    try:
        identity = path.stat().st_ino
        with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'revision'").fetchone()
            if row:
                return identity, row[0]
        # A database made by an older release has no token until its first write.
        return identity, _file_sig(path)
    except (OSError, sqlite3.Error):
        return ()


def _get_meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else ""


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


def _read_guide_csv(path: Path) -> list[dict]:
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            reader.fieldnames = [(name or "").strip() for name in reader.fieldnames or []]
            missing = [column for column in GUIDE_KEY_COLUMNS if column not in reader.fieldnames]
            if missing:
                raise PriceDbError(
                    f"{path} has no column {', '.join(missing)}: its first line has to be "
                    f"{','.join(GUIDE_COLUMNS)}"
                )
            return [{column: (row.get(column) or "").strip() for column in GUIDE_COLUMNS} for row in reader]
    except UnicodeDecodeError as error:
        raise PriceDbError(f"{path} cannot be read ({error}): save it as CSV in UTF-8") from error


def _read_checklist_csv(path: Path) -> list[dict]:
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            reader.fieldnames = [(name or "").strip() for name in reader.fieldnames or []]
            return [{column: (row.get(column) or "").strip() for column in CHECKLIST_COLUMNS} for row in reader]
    except UnicodeDecodeError as error:
        raise PriceDbError(f"{path} cannot be read ({error}): save it as CSV in UTF-8") from error


def _sync_guide_csv(conn: sqlite3.Connection, library: Path) -> None:
    path = library / GUIDE_FILE
    sig = _file_sig(path)
    if sig == _get_meta(conn, "guide_csv_sig"):
        return

    grouped: dict[tuple[str, str], list[dict]] = {}
    if path.is_file():
        for row in _read_guide_csv(path):
            key = card_key(row)
            if not key[0] or not key[1]:
                continue
            grouped.setdefault(key[:2], []).append(row)

    prev = {
        (row["year"], row["brand_key"]): row["content_hash"]
        for row in conn.execute("SELECT year, brand_key, content_hash FROM csv_sets WHERE kind = 'guide'")
    }
    curr = {set_key: _set_hash(rows, GUIDE_COLUMNS) for set_key, rows in grouped.items()}

    # Sets removed from the CSV (only remove rows that originated from CSV)
    for year, brand_key in set(prev) - set(curr):
        conn.execute(
            "DELETE FROM guide WHERE year = ? AND brand_key = ? AND origin = 'csv'",
            (year, brand_key),
        )
        conn.execute(
            "DELETE FROM csv_sets WHERE kind = 'guide' AND year = ? AND brand_key = ?",
            (year, brand_key),
        )

    # New or changed sets in the CSV replace only CSV-origin rows for that set (preserving API / SportsCardsPro imports)
    for set_key, digest in curr.items():
        if prev.get(set_key) == digest:
            continue
        year, brand_key = set_key
        conn.execute("DELETE FROM guide WHERE year = ? AND brand_key = ? AND origin = 'csv'", (year, brand_key))
        conn.executemany(
            """INSERT INTO guide (year, brand_key, number_key, brand, card_number, player,
                                  price_ungraded, price_psa6, price_psa7, price_psa8, price_psa9, price_psa10,
                                  source, as_of, origin)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'csv')""",
            [
                (
                    row["year"],
                    brand_key,
                    card_key(row)[2],
                    row["brand"].upper(),
                    row["card_number"],
                    row["player"],
                    row["price_ungraded"],
                    row["price_psa6"],
                    row["price_psa7"],
                    row["price_psa8"],
                    row["price_psa9"],
                    row["price_psa10"],
                    row["source"],
                    row["as_of"],
                )
                for row in grouped[set_key]
            ],
        )
        conn.execute(
            "INSERT OR REPLACE INTO csv_sets (kind, year, brand_key, content_hash) VALUES ('guide', ?, ?, ?)",
            (year, brand_key, digest),
        )
    _set_meta(conn, "guide_csv_sig", sig)


def _sync_checklist_csv(conn: sqlite3.Connection, library: Path) -> None:
    path = library / CHECKLIST_FILE
    sig = _file_sig(path)
    if sig == _get_meta(conn, "checklist_csv_sig"):
        return

    grouped: dict[tuple[str, str], list[dict]] = {}
    if path.is_file():
        for row in _read_checklist_csv(path):
            key = card_key(row)
            if not all(key):
                continue
            grouped.setdefault(key[:2], []).append(row)

    prev = {
        (row["year"], row["brand_key"]): row["content_hash"]
        for row in conn.execute("SELECT year, brand_key, content_hash FROM csv_sets WHERE kind = 'checklist'")
    }
    curr = {set_key: _set_hash(rows, CHECKLIST_COLUMNS) for set_key, rows in grouped.items()}

    for year, brand_key in set(prev) - set(curr):
        conn.execute(
            "DELETE FROM checklist WHERE year = ? AND brand_key = ? AND origin = 'csv'",
            (year, brand_key),
        )
        conn.execute(
            "DELETE FROM csv_sets WHERE kind = 'checklist' AND year = ? AND brand_key = ?",
            (year, brand_key),
        )

    for set_key, digest in curr.items():
        if prev.get(set_key) == digest:
            continue
        year, brand_key = set_key
        conn.execute("DELETE FROM checklist WHERE year = ? AND brand_key = ? AND origin = 'csv'", (year, brand_key))
        conn.executemany(
            """INSERT OR REPLACE INTO checklist
               (year, brand_key, number_key, brand, card_number, player, source, as_of, origin)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'csv')""",
            [
                (
                    row["year"],
                    brand_key,
                    card_key(row)[2],
                    row["brand"].upper(),
                    row["card_number"],
                    row["player"],
                    row["source"],
                    row["as_of"],
                )
                for row in grouped[set_key]
            ],
        )
        conn.execute(
            "INSERT OR REPLACE INTO csv_sets (kind, year, brand_key, content_hash) VALUES ('checklist', ?, ?, ?)",
            (year, brand_key, digest),
        )
    _set_meta(conn, "checklist_csv_sig", sig)


def ensure_synced(library: Path, sync_guide: bool = True, sync_checklist: bool = True) -> bool:
    """Bring ``prices.db`` up to date with any CSV changes. Returns False if neither DB nor CSVs exist."""
    db_path = library / DB_FILE
    has_guide = (library / GUIDE_FILE).is_file()
    has_checklist = (library / CHECKLIST_FILE).is_file()
    if not db_path.is_file() and not (has_guide and sync_guide) and not (has_checklist and sync_checklist):
        return False

    # Fast path without acquiring catalogue_lock when DB already matches current CSV signatures
    if db_path.is_file():
        with contextlib.closing(_connect(library)) as conn:
            guide_ok = (not sync_guide) or (_file_sig(library / GUIDE_FILE) == _get_meta(conn, "guide_csv_sig"))
            checklist_ok = (not sync_checklist) or (
                _file_sig(library / CHECKLIST_FILE) == _get_meta(conn, "checklist_csv_sig")
            )
            if guide_ok and checklist_ok:
                return True

    with catalogue_lock(library):
        with contextlib.closing(_connect(library)) as conn:
            with _price_transaction(conn):
                if sync_guide:
                    _sync_guide_csv(conn, library)
                if sync_checklist:
                    _sync_checklist_csv(conn, library)
    return True


def backup_database(source_db: Path, dest_db: Path) -> None:
    """Create a transactionally consistent copy of ``prices.db`` using SQLite's online backup API."""
    dest_db.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest_db.with_name(dest_db.name + ".tmp")
    try:
        with (
            contextlib.closing(sqlite3.connect(str(source_db), timeout=30.0)) as src,
            contextlib.closing(sqlite3.connect(str(temporary), timeout=30.0)) as dst,
        ):
            src.backup(dst)
        os.replace(temporary, dest_db)
    finally:
        temporary.unlink(missing_ok=True)


# ---- Fast SQLite-backed read views for prices.py and sets.py ----


class _LazyMap:
    """Minimal mapping backed by a lookup callable (supports ``in``, ``get``, ``[]``)."""

    def __init__(self, getter, contains=None):
        self._get = getter
        self._contains = contains

    def __contains__(self, key) -> bool:
        if self._contains is not None:
            return bool(self._contains(key))
        return self._get(key) is not None

    def get(self, key, default=None):
        value = self._get(key)
        return default if value is None else value

    def __getitem__(self, key):
        value = self._get(key)
        if value is None:
            raise KeyError(key)
        return value


class _SqliteView:
    """One connection to ``prices.db`` that several threads may ask at once.

    The cards are read by several threads at a time (see ``identify.identify_library``), and each
    of them holds what it reads against the checklist. A connection of ``sqlite3`` is not to be
    used by two threads at the same moment: a scan of 26 cards ended with "InterfaceError: bad
    parameter or other API misuse" after 86 cards, when two threads asked for a card number at
    once. So everything that touches the connection, and what was looked up before, is done
    under the view's lock. Expose lazy maps as properties so their bound methods
    cannot keep the view and its connection alive in a reference cycle.
    """

    def __init__(self, library: Path):
        self.library = library
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    def _query(self, sql: str, parameters: tuple) -> list[dict]:
        """The rows that a query gives. Call it with the lock held."""
        if self._conn is None:
            self._conn = _connect(self.library, check_same_thread=False)
        return [dict(row) for row in self._conn.execute(sql, parameters).fetchall()]

    def close(self) -> None:
        lock = getattr(self, "_lock", None)
        if lock is None:   # it never got as far as having a connection
            return
        with lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()


class SqliteGuide(_SqliteView):
    """SQLite-backed price guide with the same ``.cards`` and ``.sets`` interface as ``prices._Guide``."""

    def __init__(self, library: Path):
        super().__init__(library)
        self._cache_cards: dict[tuple[str, str, str], list[dict]] = {}
        self._cache_sets: dict[tuple[str, str], bool] = {}
        self._cache_multiples: dict[tuple[str, str], float | None] = {}
        self._has_db = ensure_synced(library, sync_guide=True, sync_checklist=False)

    @property
    def cards(self) -> _LazyMap:
        return _LazyMap(self._get_card)

    @property
    def sets(self) -> _LazyMap:
        return _LazyMap(self._has_set, self._has_set)

    def grade9_multiple(self, set_key: tuple[str, str]) -> float | None:
        """What a card of a set usually sells for in grade 9, as a multiple of ungraded (see ``grade9_multiple``)."""
        if not self._has_db:
            return None
        with self._lock:
            if set_key not in self._cache_multiples:
                self._cache_multiples[set_key] = grade9_multiple(_newest_lines(self._query(
                    "SELECT * FROM guide WHERE year = ? AND brand_key = ?", set_key)))
            return self._cache_multiples[set_key]

    def _get_card(self, key: tuple[str, str, str]) -> list[dict] | None:
        if not self._has_db:
            return None
        with self._lock:
            if key not in self._cache_cards:
                self._cache_cards[key] = _newest_lines(self._query(
                    "SELECT * FROM guide WHERE year = ? AND brand_key = ? AND number_key = ? ORDER BY id", key))
            return self._cache_cards[key] or None

    def _has_set(self, set_key: tuple[str, str]) -> bool:
        if not self._has_db:
            return False
        with self._lock:
            if set_key not in self._cache_sets:
                self._cache_sets[set_key] = bool(self._query(
                    "SELECT 1 FROM guide WHERE year = ? AND brand_key = ? LIMIT 1",
                    set_key,
                ))
            return self._cache_sets[set_key]


class SqliteChecklist(_SqliteView):
    """SQLite-backed checklist exposing the same ``.cards``, ``.sets``, and ``.numbered`` interface."""

    def __init__(self, library: Path):
        super().__init__(library)
        self._cache_sets: dict[tuple[str, str], list[dict]] = {}
        self._cache_cards: dict[tuple[str, str, str], dict | None] = {}
        self._cache_numbered: dict[str, list[dict]] = {}
        self._has_db = ensure_synced(library, sync_guide=False, sync_checklist=True)

    @property
    def cards(self) -> _LazyMap:
        return _LazyMap(self._get_card)

    @property
    def sets(self) -> _LazyMap:
        return _LazyMap(self._get_set, self._has_set)

    @property
    def numbered(self) -> _LazyMap:
        return _LazyMap(self._get_numbered)

    def knows(self, name: str) -> bool:
        """Whether any set has a card under this very name."""
        return self._has_db and bool(self._query("SELECT 1 AS found FROM checklist WHERE player = ? LIMIT 1", (name,)))

    def _get_set(self, set_key: tuple[str, str]) -> list[dict] | None:
        if not self._has_db:
            return None
        with self._lock:
            if set_key not in self._cache_sets:
                loaded = self._query(
                    """SELECT year, brand, card_number, player, source, as_of
                       FROM checklist WHERE year = ? AND brand_key = ?""",
                    set_key,
                )
                self._cache_sets[set_key] = loaded
                for entry in loaded:
                    self._cache_cards[card_key(entry)] = entry
            return self._cache_sets[set_key] or None

    def _has_set(self, set_key: tuple[str, str]) -> bool:
        return self._get_set(set_key) is not None

    def _get_card(self, key: tuple[str, str, str]) -> dict | None:
        if not self._has_db:
            return None
        with self._lock:
            if key not in self._cache_cards:
                # Loading the whole set populates cache for subsequent cards in the same set
                if key[:2] in self._cache_sets:
                    self._cache_cards[key] = None
                else:
                    rows = self._query(
                        """SELECT year, brand, card_number, player, source, as_of
                           FROM checklist WHERE year = ? AND brand_key = ? AND number_key = ?""",
                        key,
                    )
                    self._cache_cards[key] = rows[0] if rows else None
            return self._cache_cards[key]

    def _get_numbered(self, number_key: str) -> list[dict] | None:
        if not self._has_db:
            return None
        with self._lock:
            if number_key not in self._cache_numbered:
                self._cache_numbered[number_key] = self._query(
                    """SELECT year, brand, card_number, player, source, as_of
                       FROM checklist WHERE number_key = ?""",
                    (number_key,),
                )
            return self._cache_numbered[number_key] or None


def all_lines(library: Path, sync: bool = True) -> tuple[list[dict], list[dict]]:
    """Every line of the checklist and of the price guide, as ``prices.db`` holds them: for all sets at once.

    Both are empty for a library that has neither. The guide's lines come in the order in which
    a look-up of one card gets them (see ``SqliteGuide``). Without ``sync`` changed CSV files are not
    taken in, which needs the library's lock (see ``offline.guide_export``).
    """
    if not (ensure_synced(library) if sync else (library / DB_FILE).is_file()):
        return [], []
    with contextlib.closing(_connect(library)) as conn:
        checklist = [dict(row) for row in conn.execute(
            "SELECT year, brand, card_number, player FROM checklist ORDER BY year, brand_key, rowid")]
        guide = _newest_lines([dict(row) for row in conn.execute("SELECT * FROM guide ORDER BY id")])
    return checklist, guide


def stats(library: Path) -> dict:
    """Summary of the library's SQLite price & checklist database."""
    has_db = ensure_synced(library, sync_guide=True, sync_checklist=True)
    has_token = bool(os.environ.get(TOKEN_VARIABLE))
    if not has_db:
        return {"sets": 0, "guide_rows": 0, "checklist_rows": 0, "psa8_rows": 0, "has_token": has_token,
                "last_import": ""}
    with contextlib.closing(_connect(library)) as conn:
        # (two lists may name the same card)
        guide_rows, psa8_rows = (conn.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT year, brand_key, number_key FROM guide {those})").fetchone()[0]
            for those in ("", "WHERE price_psa8 != ''"))
        guide_sets = conn.execute("SELECT COUNT(*) FROM (SELECT DISTINCT year, brand_key FROM guide)").fetchone()[0]
        checklist_rows = conn.execute("SELECT COUNT(*) FROM checklist").fetchone()[0]
        checklist_sets = conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT year, brand_key FROM checklist)"
        ).fetchone()[0]
        last_import = _get_meta(conn, "last_import")
    return {
        "sets": max(guide_sets, checklist_sets),
        "guide_rows": guide_rows,
        "checklist_rows": checklist_rows,
        "psa8_rows": psa8_rows,
        "has_token": has_token,
        "last_import": last_import,
    }


def set_breakdown(library: Path) -> list[dict]:
    """Per-set counts (guide rows, PSA 8 coverage, checklist rows) in ``prices.db``."""
    if not ensure_synced(library, sync_guide=True, sync_checklist=True):
        return []
    with contextlib.closing(_connect(library)) as conn:
        guide = {
            (row["year"], row["brand_key"]): dict(row)
            for row in conn.execute(
                """SELECT year, brand_key, MAX(brand) AS brand, COUNT(DISTINCT number_key) AS guide_rows,
                          COUNT(DISTINCT CASE WHEN price_psa8 != '' THEN number_key END) AS psa8_rows
                   FROM guide GROUP BY year, brand_key"""
            )
        }
        checklist = {
            (row["year"], row["brand_key"]): dict(row)
            for row in conn.execute(
                """SELECT year, brand_key, MAX(brand) AS brand, COUNT(*) AS checklist_rows
                   FROM checklist GROUP BY year, brand_key"""
            )
        }
    rows = []
    for key in sorted(set(guide) | set(checklist)):
        g, c = guide.get(key, {}), checklist.get(key, {})
        rows.append({
            "year": key[0],
            "brand": g.get("brand") or c.get("brand") or key[1].upper(),
            "guide_rows": g.get("guide_rows", 0),
            "psa8_rows": g.get("psa8_rows", 0),
            "checklist_rows": c.get("checklist_rows", 0),
        })
    return rows


# ---- SportsCardsPro / PriceCharting CSV Importer ----


def _find_column(fieldnames: list[str], candidates: tuple[str, ...]) -> str | None:
    lowered = {name.strip().lower(): name for name in fieldnames if name}
    for candidate in candidates:
        if candidate in lowered:
            return lowered[candidate]
    return None


def _open_csv_source(source: str | Path) -> tuple[io.TextIOBase, str]:
    """Open a local CSV path or an http(s) CSV URL for streaming reads."""
    text = str(source).strip()
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme in ("http", "https"):
        request = urllib.request.Request(text, headers={"User-Agent": "card-grading/0.1"})
        try:
            response = urllib.request.urlopen(request, timeout=CSV_DOWNLOAD_TIMEOUT_SECONDS)
            raw = response.read()
            response.close()
        except (OSError, http.client.HTTPException) as error:
            raise PriceDbError(f"Could not download CSV ({_redact_url(str(error))})") from error
        try:
            decoded = raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise PriceDbError(f"Downloaded CSV is not UTF-8 ({error})") from error
        host = parsed.netloc or "sportscardspro.com"
        return io.StringIO(decoded, newline=""), host
    if parsed.scheme:
        raise PriceDbError(f"Unsupported CSV URL scheme: {parsed.scheme}")
    path = Path(text).expanduser()
    if not path.is_file():
        raise PriceDbError(f"CSV file not found: {path}")
    try:
        return open(path, newline="", encoding="utf-8-sig"), path.name
    except OSError as error:
        raise PriceDbError(f"Could not open {path}: {error}") from error


def import_pricecharting_csv(
    library: Path,
    source: str | Path,
    year: str | None = None,
    brand: str | None = None,
    source_label: str = "",
    sport: str = "baseball",
    as_of: str | None = None,
    cap_psa10: bool = True,
    say=lambda line: None,
) -> dict:
    """Import a SportsCardsPro / PriceCharting CSV (single set or full bulk catalog) into ``prices.db``.

    Populates both the ``guide`` table (ungraded, PSA 6, PSA 7, PSA 8, PSA 9, PSA 10) and the ``checklist``
    table for every imported set, replacing existing entries for those sets while keeping
    other sets untouched. A card of those sets that the file does not name keeps its entries: the file may
    have been cut off or filtered, and may lack a card that ``checklist.csv`` has.
    """
    stream, default_label = _open_csv_source(source)
    as_of = as_of or datetime.date.today().isoformat()
    label = source_label.strip() or f"SportsCardsPro CSV ({default_label})"
    override_year = (year or "").strip()
    override_brand = (brand or "").strip().upper()

    sets_guide: dict[tuple[str, str], list[dict]] = {}
    sets_names: dict[tuple[str, str], dict[str, list[str]]] = {}
    sets_display_brand: dict[tuple[str, str], str] = {}
    skipped_category = 0
    skipped_non_card = 0
    total_rows = 0

    try:
        with stream:
            reader = csv.DictReader(stream)
            raw_fields = [name.strip() for name in (reader.fieldnames or []) if name]
            reader.fieldnames = raw_fields
            if not raw_fields:
                raise PriceDbError("The CSV file is empty")

            product_col = _find_column(raw_fields, ("product-name", "product_name", "product", "player", "name"))
            console_col = _find_column(raw_fields, ("console-name", "console_name", "set", "set-name", "console"))
            genre_col = _find_column(raw_fields, ("genre", "category"))
            price_cols = {field: _find_column(raw_fields, aliases) for field, aliases in CSV_PRICE_ALIASES.items()}

            if not product_col:
                raise PriceDbError(
                    "CSV is missing a 'product-name' column (expected a SportsCardsPro / PriceCharting CSV export)"
                )
            if not console_col and not (override_year and override_brand):
                raise PriceDbError(
                    "CSV has no 'console-name' column: provide --year and --brand for a single-set CSV"
                )
            if not any(price_cols.values()):
                raise PriceDbError(
                    "CSV has no recognized price columns (expected loose-price, cib-price, new-price, graded-price, "
                    "manual-only-price, or ungraded/psa6/psa7/psa8/psa9/psa10 columns)"
                )

            for raw_row in reader:
                total_rows += 1
                if not console_col:
                    row_year, row_brand = override_year, override_brand
                else:
                    parsed_set = parse_console_name(
                        raw_row.get(console_col) or "",
                        raw_row.get(genre_col or "") or "",
                        sport=sport,
                    )
                    if parsed_set is None:
                        skipped_category += 1
                        continue
                    row_year, row_brand = parsed_set
                    if override_year and row_year != override_year:
                        skipped_category += 1
                        continue
                    if override_brand and card_key({"brand": row_brand})[1] != card_key({"brand": override_brand})[1]:
                        skipped_category += 1
                        continue

                parsed_card = parse_product_name(raw_row.get(product_col) or "")
                if parsed_card is None:
                    skipped_non_card += 1
                    continue

                ungraded = parse_amount(raw_row.get(price_cols["price_ungraded"] or "") or "", allow_zero=False)
                psa6 = parse_amount(raw_row.get(price_cols["price_psa6"] or "") or "", allow_zero=False)
                psa7 = parse_amount(raw_row.get(price_cols["price_psa7"] or "") or "", allow_zero=False)
                psa8 = parse_amount(raw_row.get(price_cols["price_psa8"] or "") or "", allow_zero=False)
                psa9 = parse_amount(raw_row.get(price_cols["price_psa9"] or "") or "", allow_zero=False)
                psa10 = parse_amount(raw_row.get(price_cols["price_psa10"] or "") or "", allow_zero=False)
                if cap_psa10 and psa10 and (not psa9 or float(psa10) > MAX_PSA10_FACTOR * float(psa9)):
                    psa10 = ""

                set_key = (row_year, card_key({"brand": row_brand})[1])
                sets_display_brand[set_key] = row_brand

                known = sets_names.setdefault(set_key, {}).setdefault(parsed_card["card_number"], [])
                name = parsed_card["name"]
                if not any(name == existing or existing.startswith(name) for existing in known):
                    known[:] = [existing for existing in known if not name.startswith(existing)] + [name]

                if ungraded or psa6 or psa7 or psa8 or psa9 or psa10:
                    display_player = (
                        name
                        + (f" ({parsed_card['variation']})" if parsed_card["variation"] else "")
                        + (" (ROOKIE CARD)" if parsed_card["rookie"] else "")
                    )
                    sets_guide.setdefault(set_key, []).append({
                        "year": row_year,
                        "brand": row_brand,
                        "card_number": parsed_card["card_number"],
                        "player": display_player,
                        "price_ungraded": ungraded,
                        "price_psa6": psa6,
                        "price_psa7": psa7,
                        "price_psa8": psa8,
                        "price_psa9": psa9,
                        "price_psa10": psa10,
                        "source": label,
                        "as_of": as_of,
                    })
    except UnicodeDecodeError as error:
        raise PriceDbError(f"CSV could not be decoded as UTF-8 ({error})") from error

    if not sets_names:
        raise PriceDbError(
            f"No matching cards found in CSV (read {total_rows} rows, {skipped_category} skipped by set/sport, "
            f"{skipped_non_card} without a card number)"
        )

    # Sync existing CSVs into prices.db first so older CSVs won't overwrite this fresher import later
    ensure_synced(library, sync_guide=True, sync_checklist=True)

    guide_inserted = 0
    checklist_inserted = 0
    psa8_inserted = 0

    with catalogue_lock(library):
        with contextlib.closing(_connect(library)) as conn:
            with _price_transaction(conn):
                for set_key, numbers in sets_names.items():
                    set_year, brand_key = set_key
                    display_brand = sets_display_brand[set_key]

                    # Preserve earlier mid-grade / PSA 8 prices if incoming import has none for a card
                    prior: dict[str, list[dict]] = {}
                    for row in _newest_lines([dict(row) for row in conn.execute(
                            "SELECT * FROM guide WHERE year = ? AND brand_key = ?", (set_year, brand_key))]):
                        prior.setdefault(row["number_key"], []).append(row)

                    checklist_batch = [
                        (
                            set_year,
                            brand_key,
                            number.strip().lstrip("#").lower(),
                            display_brand,
                            number,
                            NAMES_SEPARATOR.join(names),
                            label,
                            as_of,
                        )
                        for number, names in numbers.items()
                    ]
                    conn.executemany(
                        """INSERT OR REPLACE INTO checklist
                           (year, brand_key, number_key, brand, card_number, player, source, as_of, origin)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'sportscardspro')""",
                        checklist_batch,
                    )
                    checklist_inserted += len(checklist_batch)

                    conn.executemany("DELETE FROM guide WHERE year = ? AND brand_key = ? AND number_key = ?",
                                     [line[:3] for line in checklist_batch])
                    guide_batch = []
                    entries = [(entry["card_number"].strip().lstrip("#").lower(), entry)
                               for entry in sets_guide.get(set_key, [])]
                    lines_of = collections.Counter(num_key for num_key, _ in entries)
                    for num_key, entry in entries:
                        earlier = prior.get(num_key, [])
                        previous = next((row for row in earlier if _same_printing(
                            row, entry, alone=len(earlier) == lines_of[num_key] == 1)), None)
                        if previous:
                            keep_lower_prices(entry, previous)
                        if entry["price_psa8"]:
                            psa8_inserted += 1
                        guide_batch.append((
                            set_year,
                            brand_key,
                            num_key,
                            display_brand,
                            entry["card_number"],
                            entry["player"],
                            entry["price_ungraded"],
                            entry["price_psa6"],
                            entry["price_psa7"],
                            entry["price_psa8"],
                            entry["price_psa9"],
                            entry["price_psa10"],
                            entry["source"],
                            as_of,
                        ))
                    conn.executemany(
                        """INSERT INTO guide (year, brand_key, number_key, brand, card_number, player,
                                              price_ungraded, price_psa6, price_psa7, price_psa8,
                                              price_psa9, price_psa10, source, as_of, origin)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sportscardspro')""",
                        guide_batch,
                    )
                    guide_inserted += len(guide_batch)

                _set_meta(conn, "last_import", f"{label} ({as_of})")

    say(
        f"Imported {len(sets_names)} set(s): {checklist_inserted} checklist cards, "
        f"{guide_inserted} priced lines ({psa8_inserted} with PSA 8)"
    )
    return {
        "sets": len(sets_names),
        "checklist_rows": checklist_inserted,
        "guide_rows": guide_inserted,
        "psa8_rows": psa8_inserted,
        "skipped": skipped_category + skipped_non_card,
    }


# ---- PriceCharting / SportsCardsPro REST API Client ----


def redact_url(text: str, token: str = "") -> str:
    """Remove any API token query parameter or literal token from URLs and error text."""
    redacted = re.sub(r"([?&]t=)[^&\s'\"]+", r"\1<redacted>", text)
    if token:
        redacted = redacted.replace(token, "<redacted>")
    return redacted


_redact_url = redact_url


def _cents_to_dollars(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)) and 0 < value < 1e11:
        return f"{value / 100:.2f}"
    return ""


def query_for(row: dict) -> str:
    """Search query sent to PriceCharting's ``/api/product`` endpoint."""
    number = f"#{row['card_number']}" if row.get("card_number") else ""
    return " ".join(
        part
        for part in (
            (row.get("year") or "").strip(),
            (row.get("brand") or "").strip().title(),
            (row.get("player") or "").strip().title(),
            number,
        )
        if part
    )


def is_api_match(row: dict, product: dict) -> bool:
    """Whether a PriceCharting API product matches the card we asked for."""
    set_name = str(product.get("console-name") or "")
    name = str(product.get("product-name") or "")
    set_words = [w.lower() for w in _words(set_name)]
    year = (row.get("year") or "").strip()
    brand_words = [w.lower() for w in _words(row.get("brand") or "")]
    if not year or year not in set_words or not brand_words or not all(w in set_words for w in brand_words):
        return False
    # A parallel set has the plain set's numbers and players at other prices: 1984 Topps Tiffany is not 1984 Topps
    named = {year, *brand_words, "baseball", "card", "cards", "mini", *_OTHER_CATEGORIES}
    if re.search("[A-Za-z]", row.get("card_number") or ""):   # 11T and U-5 are of the Traded and Update sets only
        named |= {"traded", "update"}
    if set(set_words) - named:
        return False
    # Prevent standard cards from matching Mini sets (and vice versa)
    wants_mini = "mini" in brand_words or (row.get("card_size") or "").strip().lower() == "mini"
    if wants_mini != ("mini" in set_words):
        return False
    number = (row.get("card_number") or "").strip().lstrip("#").lower()
    if number:
        found_numbers = [n.lower() for n in re.findall(r"#\s*([A-Za-z]{0,3}-?\d+[A-Za-z]?)", name)]
        if number not in found_numbers:
            return False
    player = (row.get("player") or "").strip()
    if player:
        surname = _surname(player)
        target_words = [re.sub(r"[^A-Z]", "", w) for w in _words(name + " " + set_name)]
        if surname and not any(_nearly_equal(surname, word) for word in target_words):
            return False
    return True


def fetch_product(query: str, token: str) -> dict | None:
    """Query PriceCharting / SportsCardsPro ``/api/product`` for one card. Returns JSON dict or None."""
    url = f"{API_URL}?{urllib.parse.urlencode({'t': token, 'q': query})}"
    request = urllib.request.Request(url, headers={"User-Agent": "card-grading/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        try:
            message = json.load(error).get("error-message") or ""
        except ValueError:
            message = ""
        if error.code == 404 or "no product" in message.lower():
            return None
        raise PriceDbError(
            _redact_url(f"The PriceCharting API answered with HTTP {error.code} {message}".strip(), token)
        ) from None
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise PriceDbError(
            _redact_url(f"The PriceCharting API could not be reached ({error})", token)
        ) from None
    if not isinstance(answer, dict) or answer.get("status") != "success":
        return None
    return answer


def extract_api_prices(product: dict) -> dict[str, str]:
    """Extract ungraded and PSA 6-10 prices (dollars) from a PriceCharting API response."""
    extracted = {}
    for field, aliases in CSV_PRICE_ALIASES.items():
        value = ""
        for alias in aliases:
            if alias in product:
                value = _cents_to_dollars(product[alias])
                if value:
                    break
        extracted[field] = value
    return extracted


def _upsert_api_entry(library: Path, row: dict, product: dict, amounts: dict[str, str], as_of: str) -> None:
    """Cache one PriceCharting API result into ``prices.db`` for offline reuse."""
    year, brand_key, num_key = card_key(row)
    brand = (row.get("brand") or "").strip().upper()
    card_number = (row.get("card_number") or "").strip().lstrip("#").upper()
    player = (product.get("product-name") or row.get("player") or "").strip().upper()
    source = "PriceCharting API"
    with catalogue_lock(library):
        with contextlib.closing(_connect(library)) as conn:
            with _price_transaction(conn):
                conn.execute(
                    "DELETE FROM guide WHERE year = ? AND brand_key = ? AND number_key = ? AND origin = 'api'",
                    (year, brand_key, num_key),
                )
                # Also update existing rows for this exact card key with any newly filled mid-grade / PSA 8 prices
                existing = _newest_lines([dict(line) for line in conn.execute(
                    "SELECT * FROM guide WHERE year = ? AND brand_key = ? AND number_key = ?",
                    (year, brand_key, num_key))])
                if len(existing) == 1:
                    conn.execute(
                        """UPDATE guide
                           SET price_ungraded = ?, price_psa6 = ?, price_psa7 = ?,
                               price_psa8 = ?, price_psa9 = ?, price_psa10 = ?,
                               source = ?, as_of = ?, origin = 'api'
                           WHERE id = ?""",
                        (
                            amounts["price_ungraded"] or existing[0]["price_ungraded"],
                            amounts["price_psa6"] or existing[0]["price_psa6"],
                            amounts["price_psa7"] or existing[0]["price_psa7"],
                            amounts["price_psa8"] or existing[0]["price_psa8"],
                            amounts["price_psa9"] or existing[0]["price_psa9"],
                            amounts["price_psa10"] or existing[0]["price_psa10"],
                            source,
                            as_of,
                            existing[0]["id"],
                        ),
                    )
                elif not existing:
                    conn.execute(
                        """INSERT INTO guide (year, brand_key, number_key, brand, card_number, player,
                                              price_ungraded, price_psa6, price_psa7, price_psa8,
                                              price_psa9, price_psa10, source, as_of, origin)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'api')""",
                        (
                            year,
                            brand_key,
                            num_key,
                            brand,
                            card_number,
                            player,
                            amounts["price_ungraded"],
                            amounts["price_psa6"],
                            amounts["price_psa7"],
                            amounts["price_psa8"],
                            amounts["price_psa9"],
                            amounts["price_psa10"],
                            source,
                            as_of,
                        ),
                    )


def _leave_out_freak_sale(library: Path, set_key: tuple[str, str], amounts: dict[str, str]) -> str:
    """Hold a price that was fetched to the rule of the guide's own (see ``MAX_GRADE9_FACTOR``); the note, or empty."""
    ungraded, grade9 = (float(amounts[col] or 0) for col in ("price_ungraded", "price_psa9"))
    if not ungraded or not grade9:
        return ""
    with SqliteGuide(library) as guide:
        usual = guide.grade9_multiple(set_key)
    if not usual or grade9 / ungraded <= MAX_GRADE9_FACTOR * usual:
        return ""
    amounts["price_psa9"] = amounts["price_psa10"] = ""
    return (f"the grade 9 price of ${grade9:,.2f} is left out, and any PSA 10 price with it: it is "
            f"{grade9 / ungraded:,.0f} times the ungraded price (${ungraded:,.2f}), where a card of this set sells "
            f"for {usual:,.0f} times in the middle")


def sync_from_api(
    library: Path,
    token: str | None = None,
    batch: str | None = None,
    only_missing: bool = True,
    redo: bool = False,
    fetch=None,
    pause: float | None = None,
    say=lambda line: None,
    stop=lambda: False,
) -> tuple[int, int]:
    """Query the PriceCharting / SportsCardsPro API for distinct cards in the library.

    Writes every matched card into ``prices.db`` (including ``price_psa8`` from ``new-price``)
    and updates ``cards.csv`` incrementally. Respects hand-entered prices unless ``redo`` is set.
    Returns ``(looked_up, found)``.
    """
    fetch = fetch_product if fetch is None else fetch
    pause = SECONDS_BETWEEN_CALLS if pause is None else pause
    api_token = (token or os.environ.get(TOKEN_VARIABLE) or "").strip()
    if not api_token:
        raise PriceDbError(
            f"Give a PriceCharting / SportsCardsPro API token, or set {TOKEN_VARIABLE} in the environment"
        )
    catalogue_path = library / CATALOGUE_FILE
    if not catalogue_exists(library):
        raise PriceDbError(f"{library} has no catalogue: scan or import cards first")

    ensure_synced(library, sync_guide=True, sync_checklist=True)
    _, rows = read_catalogue(catalogue_path)

    by_key: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        if batch and row.get("batch") != batch:
            continue
        if row.get("price_product") == BY_HAND and not redo:
            continue
        key = card_key(row)
        if not all(key) or not row.get("card_code"):
            continue
        if not redo and only_missing:
            # Look up cards missing prices altogether OR missing PSA 8
            has_any = any(row.get(col) for col in PRICE_FIELDS)
            if has_any and row.get("price_psa8"):
                continue
        by_key.setdefault(key, []).append(row)

    todo = list(by_key.items())
    if not todo:
        return 0, 0

    as_of = datetime.date.today().isoformat()
    updates: dict[tuple[str, str, str], tuple[dict, dict]] = {}
    saved = ""   # the entry of this look-up in Activity
    looked_up = 0
    found = 0
    failure: Exception | None = None

    def flush() -> None:
        nonlocal saved
        if not updates:
            return
        with catalogue_lock(library):
            columns, current = read_catalogue(catalogue_path)
            changed = False
            for row in current:
                if row.get("price_product") == BY_HAND and not redo:
                    continue
                product, patch = updates.get(card_key(row), ({}, {}))
                # a misread number puts another player's card under the same key
                if patch and is_api_match(row, product):
                    row.update(patch)
                    changed = True
            if changed:
                from card_grading import activity
                saved = activity.commit(library, "Updated prices", (columns + PRICE_COLUMNS, current), kind="prices",
                                        after_record=activity.continues(saved)) or saved
        updates.clear()

    try:
        for index, (key, group) in enumerate(todo):
            if stop():
                break
            if index and pause > 0:
                time.sleep(pause)
            sample = group[0]
            try:
                product = fetch(query_for(sample), api_token)
            except PriceDbError as error:
                failure = error
                break
            looked_up += 1
            match = next((row for row in group if product is not None and is_api_match(row, product)), None)
            if match is not None:
                amounts = extract_api_prices(product)
                if any(amounts.values()):
                    found += 1
                    _upsert_api_entry(library, match, product, amounts, as_of)
                    label = f"PriceCharting API: {product.get('console-name', '')} — {product.get('product-name', '')}"
                    patch = {col: amounts[col] or ("" if redo else match.get(col, "")) for col in PRICE_FIELDS}
                    updates[key] = product, patch | {
                        "price_note": _leave_out_freak_sale(library, key[:2], patch),
                        "price_product": label.strip(" —"),
                        "priced_at": as_of,
                    }
                    say(
                        f"{looked_up} of {len(todo)}: {sample.get('card_code')} — "
                        + " / ".join(
                            f"{name} ${amounts[col]}"
                            for name, col in (
                                ("raw", "price_ungraded"),
                                ("PSA 6", "price_psa6"),
                                ("PSA 7", "price_psa7"),
                                ("PSA 8", "price_psa8"),
                                ("PSA 9", "price_psa9"),
                                ("PSA 10", "price_psa10"),
                            )
                            if amounts[col]
                        )
                    )
                else:
                    say(f"{looked_up} of {len(todo)}: {sample.get('card_code')} — found, no prices")
            else:
                say(f"{looked_up} of {len(todo)}: {sample.get('card_code')} — no match")

            if len(updates) >= API_SAVE_EVERY:
                flush()
    finally:
        flush()

    if failure is not None:
        raise PriceDbError(f"{failure} (after {looked_up} of {len(todo)} cards; fetched prices were saved)")
    return looked_up, found
